"""The benchmark run: `record` asks a tool only what the store lacks, and `report` scores only what the store
holds, so a report can always be rebuilt from the recorded answers with no call to any service."""

import functools
import json
import os
import statistics
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import anyio
from mcp import StdioServerParameters

from engineering_corpus.bench.score import labels, score, unjudged_share
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import (
    OURS,
    Answer,
    McpTool,
    ours_request,
    parse_ours,
    scope_of,
    track_a,
    track_b,
)
from engineering_corpus.evaluate import SeedQuery, load_queries

# tiktoken's o200k_base: offline and reproducible once its file is cached; it counts Claude's tokens only roughly
# (`anthropics/skills@ca45fc4 skills/claude-api/shared/token-counting.md:7-10` says 15-20% low), so reports name it.
TOKENIZER = "o200k_base"


@functools.cache
def _encoding() -> object:
    import tiktoken  # the `bench` extra

    return tiktoken.get_encoding(TOKENIZER)


def o200k_tokens(text: str) -> int:
    """`text`'s length in o200k_base tokens; special-token text counts as ordinary text."""
    return len(_encoding().encode(text, disallowed_special=()))  # type: ignore[attr-defined]


class Tool(Protocol):
    async def call(self, arguments: Mapping[str, object]) -> dict[str, object]: ...


def pending(
    requests: Sequence[Mapping[str, object]],
    store: Store,
    parse: Callable[[Mapping[str, object]], Answer],
    *,
    refresh: bool = False,
) -> list[Mapping[str, object]]:
    """The requests to ask: those the store lacks or holds only as an error (a timeout, a repo not indexed yet), or
    all of them with `refresh`. A damaged entry raises ReplayError here, before any session opens, instead of being
    written over unseen."""
    if refresh:
        return list(requests)
    todo: list[Mapping[str, object]] = []
    for request in requests:
        try:
            raw = store.get(request)
        except ReplayError as exc:
            if exc.kind != "missing":
                raise
            todo.append(request)
            continue
        if not isinstance(raw, Mapping) or parse(raw).status == "error":
            todo.append(request)
    return todo


async def record(
    tool: Tool,
    requests: Sequence[Mapping[str, object]],
    store: Store,
    *,
    now: Callable[[], str],
) -> int:
    """Ask `tool` each request, one at a time, store each answer, and return how many were asked."""
    asked = 0
    for request in requests:
        arguments = request["args"]
        if not isinstance(arguments, Mapping):
            raise ValueError(f"request {request.get('query_id')!r} has no arguments")
        store.put(request, await tool.call(arguments), now=now())
        asked += 1
    return asked


UNLABELLED = "unlabelled"


@dataclass(frozen=True, slots=True)
class StratumScore:
    """One query family's share of a tool's report; `metrics` is None when none of its queries was answered."""

    queries: int
    answered: int
    metrics: dict[str, float] | None


@dataclass(frozen=True, slots=True)
class ToolReport:
    tool: str
    queries: int
    # Queries the tool answered, with hits or without; errors are counted apart and never scored as zero.
    answered: int
    errors: int
    # Mean metrics over the answered queries; None when it answered none.
    metrics: dict[str, float] | None
    unjudged_at_10: float
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    # Ids of the queries that ended in an error.
    failed: tuple[str, ...]
    # Answer size as an agent reads it, in TOKENIZER tokens; None when no tokenizer was given.
    answer_tokens_mean: float | None = None
    # The cost measure: all answered queries' tokens over the relevant files they put in their top 10.
    tokens_per_relevant_hit: float | None = None
    # The same metrics by query family (a query with no stratum is "unlabelled"); no family may hide in the mean.
    strata: dict[str, StratumScore] = field(default_factory=dict)


def _percentiles(values: Sequence[float]) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    if len(values) == 1:
        return values[0], values[0]
    cuts = statistics.quantiles(values, n=100, method="inclusive")
    return cuts[49], cuts[94]


def report(
    tool: str,
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    requests: Sequence[Mapping[str, object]],
    store: Store,
    parse: Callable[[Mapping[str, object]], Answer],
    scope: Callable[[SeedQuery], Collection[str]] | None = None,
    tokens: Callable[[str], int] | None = None,
) -> ToolReport:
    """Score `tool`'s recorded answers to `requests`; a missing or damaged answer is a ReplayError. `scope` limits the
    judged labels to the repos each query was asked in (track A); `tokens` counts each answer's text."""
    by_id = {q.id: q for q in queries}
    answers: dict[str, Answer] = {}
    latencies: list[float] = []
    for request in requests:
        raw = store.get(request)
        if not isinstance(raw, Mapping):
            raise ReplayError("corrupt", str(request.get("query_id")))
        answers[str(request["query_id"])] = parse(raw)
        latency = raw.get("latency_ms")
        if isinstance(latency, int | float) and not isinstance(latency, bool):
            latencies.append(float(latency))
    answered = {qid: answer.files for qid, answer in answers.items() if answer.status != "error"}
    relevant = labels([by_id[qid] for qid in answers], judged, scope)
    p50, p95 = _percentiles(latencies)
    mean_tokens = per_hit = None
    if tokens is not None and answered:
        counts = [tokens(answers[qid].text) for qid in answered]
        found = sum(len(set(list(dict.fromkeys(answered[qid]))[:10]) & relevant[qid]) for qid in answered)
        mean_tokens = sum(counts) / len(counts)
        per_hit = sum(counts) / found if found else None
    return ToolReport(
        tool=tool,
        queries=len(answers),
        answered=len(answered),
        errors=len(answers) - len(answered),
        metrics=score(answered, relevant) if answered else None,
        unjudged_at_10=unjudged_share(answered, queries, judged),
        latency_p50_ms=p50,
        latency_p95_ms=p95,
        failed=tuple(qid for qid, answer in answers.items() if answer.status == "error"),
        answer_tokens_mean=mean_tokens,
        tokens_per_relevant_hit=per_hit,
        strata=_by_stratum(answers, answered, by_id, relevant),
    )


def _by_stratum(
    answers: Mapping[str, Answer],
    answered: Mapping[str, Sequence[str]],
    by_id: Mapping[str, SeedQuery],
    relevant: Mapping[str, set[str]],
) -> dict[str, StratumScore]:
    names = sorted({by_id[qid].stratum or UNLABELLED for qid in answers})
    strata: dict[str, StratumScore] = {}
    for name in names:
        asked = [qid for qid in answers if (by_id[qid].stratum or UNLABELLED) == name]
        got = {qid: answered[qid] for qid in asked if qid in answered}
        strata[name] = StratumScore(len(asked), len(got), score(got, relevant) if got else None)
    return strata


def load_judged(path: Path | None) -> dict[str, dict[str, int]]:
    """The judge's grades, `{query id: {file: 0-3}}` (`data/bakeoff/judge/qrels.json`); none without a path."""
    if path is None:
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    valid = isinstance(data, dict) and all(
        isinstance(grades, dict)
        and all(isinstance(doc, str) and isinstance(g, int) and not isinstance(g, bool) for doc, g in grades.items())
        for grades in data.values()
    )
    if not valid:
        raise ValueError(f"{path}: expected {{query id: {{file: grade}}}}")
    return data


def merged_queries(paths: Sequence[Path]) -> list[SeedQuery]:
    """The queries of every file, in the first file's order; a later file's query replaces the one with its id."""
    merged: dict[str, SeedQuery] = {}
    for path in paths:
        for query in load_queries(path):
            merged[query.id] = query
    return list(merged.values())


SERVER_PYTHON_ENV = "CORPUS_BENCH_SERVER_PYTHON"


def server_parameters(data_dir: Path) -> StdioServerParameters:
    """Our server over stdio on `data_dir`. It runs under this Python unless `CORPUS_BENCH_SERVER_PYTHON` names another,
    so the benchmark can ask the server of an installed wheel (a release build) while the harness stays in this
    environment; a name that is not a file is refused, never replaced by this Python."""
    given = os.environ.get(SERVER_PYTHON_ENV)
    if given and not Path(given).is_file():
        raise ValueError(f"{SERVER_PYTHON_ENV}={given}: no such file")
    return StdioServerParameters(
        command=given or sys.executable, args=["-m", "engineering_corpus.cli", "serve", "--data-dir", str(data_dir)]
    )


def run_ours(
    queries_paths: Sequence[Path],
    judged_path: Path | None,
    store_dir: Path,
    data_dir: Path,
    *,
    record_missing: bool,
    refresh: bool,
    track: str = "A",
    scoped: bool = True,
) -> ToolReport:
    """Our server over stdio on `data_dir`: record what is missing when asked to, then report. Track A asks
    each query in its one repo; track B asks a query that spans repos once, in all of them, as our server searches
    several repos at once (the other tools are asked per repo and merged, `tools.MergedTool`). With `scoped=False` the
    queries are asked with no repo filter (`bench.unscoped`); the labels stay the track's, so a judged file in a repo
    the query was not written for is still not counted."""
    if track not in ("A", "B"):
        raise ValueError(f"unknown track {track!r}")
    queries = track_a(merged_queries(queries_paths)) if track == "A" else track_b(merged_queries(queries_paths))
    judged = load_judged(judged_path)
    store = Store(store_dir)
    requests = [ours_request(q, scoped=scoped) for q in queries]
    if record_missing or refresh:
        todo = pending(requests, store, parse_ours, refresh=refresh)
        server = server_parameters(data_dir)
        print(f"server: {server.command}", file=sys.stderr)

        async def ask() -> int:
            async with McpTool(server, "corpus_search") as tool:
                return await record(tool, todo, store, now=_now)

        asked = anyio.run(ask) if todo else 0
        print(f"asked {OURS} {asked} of {len(requests)} queries", file=sys.stderr)
    label = OURS if track == "A" else f"{OURS} (track B, native)"
    if not scoped:
        label = f"{OURS} (unscoped)" if track == "A" else f"{OURS} (track B, unscoped)"
    return report(label, queries, judged, requests, store, parse_ours, scope_of, o200k_tokens)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def describe(result: ToolReport) -> str:
    """One line for a terminal."""
    metrics = (
        ", ".join(f"{name} {value:.3f}" for name, value in result.metrics.items()) if result.metrics else "no answers"
    )
    latency = (
        f"p50 {result.latency_p50_ms:.0f} ms, p95 {result.latency_p95_ms:.0f} ms"
        if result.latency_p50_ms is not None and result.latency_p95_ms is not None
        else "no latency"
    )
    if result.answer_tokens_mean is None:
        cost = f"{TOKENIZER} tokens n/a (no agent-facing answer)"
    elif result.tokens_per_relevant_hit is None:
        cost = f"no relevant hit to count {TOKENIZER} tokens by"
    else:
        cost = f"{result.tokens_per_relevant_hit:,.0f} {TOKENIZER} tokens per relevant hit"
    return (
        f"{result.tool}: {result.answered}/{result.queries} answered, {result.errors} errors; {metrics}; "
        f"unjudged@10 {result.unjudged_at_10:.2f}; {latency}; {cost}"
    )

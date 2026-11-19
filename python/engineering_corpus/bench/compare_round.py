"""The corpus_compare judge round: design problems the multi-repo corpus (`eval/compare.toml`) answers in
several ways, the files our server proposes for each, and the run reports `bakeoff/judge.py pool` turns into pairs for
the relevance judge.

    record: ask our server (search, comparison and explore map) each problem, and the explore map of each no-answer
            control, in one model load; keeps the explore profiles; needs the model, so it needs the heavy slot
    pool:   turn the recorded answers into the judge's run reports and export (no model)
    --list: the problems

Then, from the engine folder:
    .venv/bin/python -I bakeoff/judge.py --out data/compare-judge pool data/bakeoff/compare-runs
    .venv/bin/python -I bakeoff/judge.py --out data/compare-judge batches sonnet

A pair is (problem, file); the judge grades 0-3 whether the excerpt implements an approach to the problem. Our search
proposes its first DEPTH files and our comparison its representative hit per repo; a hit with no snippet (a file whose
licence class allows location only) cannot be read by a judge and is counted, not pooled. The excerpt is the hit's own
snippet, so no clone is read.
"""

import argparse
import json
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engineering_corpus.bench.explore_round import (
    DEFAULT_CONTROLS,
    DEFAULT_PROFILES,
    Expecting,
    ProfileRecorder,
    controls,
    explore_request,
    questions,
)
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.server import ExploreOptionsFn

SEARCH = "engineering-corpus"
COMPARE = "engineering-corpus-compare"
K = 20
DEPTH = 10
EXPORT_NAME = "compare-export"
DEFAULT_PROBLEMS = Path("eval/compare_queries.toml")
DEFAULT_STORE = Path("data/compare-judge/answers")
DEFAULT_RUNS = Path("data/bakeoff/compare-runs")
DEFAULT_EXPORT = Path("data/bakeoff") / EXPORT_NAME


@dataclass(frozen=True, slots=True)
class Problem:
    id: str
    query: str
    topic: str
    # How many of the corpus's repos hold the topic (a read-only grep when the problem was chosen).
    coverage: int


def problems(path: Path) -> list[Problem]:
    entries = tomllib.loads(path.read_text(encoding="utf-8"))["queries"]
    return [Problem(e["id"], e["query"], e["topic"], int(e["coverage"])) for e in entries]


def search_request(problem: Problem) -> dict[str, object]:
    """Our search for the problem, in every indexed repo."""
    return {"tool": SEARCH, "query_id": problem.id, "form": "query", "args": {"query": problem.query, "k": K}}


def compare_request(problem: Problem) -> dict[str, object]:
    """Our comparison of approaches to the problem, in every indexed repo."""
    return {"tool": COMPARE, "query_id": problem.id, "form": "problem", "args": {"problem": problem.query}}


def hits_of(tool: str, raw: Mapping[str, object]) -> list[dict[str, Any]]:
    """The hits of a recorded answer in the order the server gave them: the search's list, or every comparison group's
    representative hits. An errored answer has none."""
    structured = raw.get("structured")
    if raw.get("is_error") is True or not isinstance(structured, dict):
        return []
    if tool == SEARCH:
        hits = structured.get("hits")
        return [h for h in hits if isinstance(h, dict)] if isinstance(hits, list) else []
    groups = structured.get("approaches")
    if not isinstance(groups, list):
        return []
    return [h for group in groups if isinstance(group, dict) for h in group.get("hits", []) if isinstance(h, dict)]


@dataclass(frozen=True, slots=True)
class RoundSummary:
    problems: int
    # Problems whose recorded answer (search or comparison) is an error, and those the store holds no answer for.
    failed: tuple[str, ...]
    unasked: tuple[str, ...]
    # Pooled files per arm, counting a file once per problem.
    files: dict[str, int]
    # Hits left out because they have no snippet.
    location_only: int


def export_round(store: Store, found: Sequence[Problem], *, depth: int, runs: Path, export: Path) -> RoundSummary:
    """Write `runs/compare-round-{search,compare}.json` (run reports for `judge.py pool`) and `export/chunks.jsonl`
    (the chunks they point at), from the recorded answers. A problem with an errored or missing answer is named and
    left out of both runs, never pooled as empty."""
    chunks: list[dict[str, Any]] = []
    index: dict[tuple[str, str, int, int], int] = {}
    arms: dict[str, dict[str, list[list[object]]]] = {"search": {}, "compare": {}}
    failed: list[str] = []
    unasked: list[str] = []
    location_only = 0
    for problem in found:
        answers: dict[str, Mapping[str, object]] = {}
        for tool, request in ((SEARCH, search_request(problem)), (COMPARE, compare_request(problem))):
            try:
                raw = store.get(request)
            except ReplayError as exc:
                if exc.kind != "missing":
                    raise
                unasked.append(problem.id)
                break
            if not isinstance(raw, Mapping):
                raise ReplayError("corrupt", problem.id)
            answers[tool] = raw
        else:
            if any(raw.get("is_error") is True for raw in answers.values()):
                failed.append(problem.id)
                continue
            for arm, tool in (("search", SEARCH), ("compare", COMPARE)):
                picked: list[list[object]] = []
                seen: set[str] = set()
                for found_hit in hits_of(tool, answers[tool]):
                    doc = f"{found_hit['repo']}/{found_hit['path']}"
                    if doc in seen:
                        continue
                    if not found_hit.get("snippet"):
                        location_only += 1
                        continue
                    seen.add(doc)
                    key = (
                        str(found_hit["repo"]),
                        str(found_hit["path"]),
                        int(found_hit["start_line"]),
                        int(found_hit["end_line"]),
                    )
                    if key not in index:
                        index[key] = len(chunks)
                        chunks.append(
                            {
                                "repo": key[0],
                                "path": key[1],
                                "start_line": key[2],
                                "end_line": key[3],
                                "text": str(found_hit["snippet"]),
                            }
                        )
                    picked.append([doc, index[key]])
                    if arm == "search" and len(picked) == depth:
                        break
                arms[arm][problem.id] = picked
    export.mkdir(parents=True, exist_ok=True)
    runs.mkdir(parents=True, exist_ok=True)
    (export / "chunks.jsonl").write_text(
        "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in chunks), encoding="utf-8"
    )
    for arm, top_files in arms.items():
        report = {"arm": f"compare-round:{arm}", "export": EXPORT_NAME, "top_files": top_files}
        (runs / f"compare-round-{arm}.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    files = {arm: sum(len(v) for v in top_files.values()) for arm, top_files in arms.items()}
    return RoundSummary(len(found), tuple(failed), tuple(dict.fromkeys(unasked)), files, location_only)


@dataclass(frozen=True, slots=True)
class RecordSummary:
    """What a record run found: requests asked this run and in all, the answers that are errors (tool, problem id and
    the error's first words), and how many problems have explore profiles."""

    asked: int
    total: int
    errors: tuple[tuple[str, str, str], ...]
    profiles: int


ERROR_CHARS = 160


def record(
    found: Sequence[Problem],
    store: Store,
    data_dir: Path,
    *,
    profiles: Path = DEFAULT_PROFILES,
    no_answer: Path = DEFAULT_CONTROLS,
    serve: Callable[[Path, ExploreOptionsFn], Any] | None = None,
) -> RecordSummary:
    """Ask our server everything the round needs, in one in-process session (one model load): the search and the
    comparison of each problem, and the explore map of each problem and of each no-answer control. The server's explore
    grouping is a recorder (`explore_round`) that keeps the profiles per problem and groups nothing. Answers the store
    already holds are not asked again; an errored one is. Needs the model and the index, so it needs the heavy slot."""
    import anyio

    from engineering_corpus.bench.run import _now
    from engineering_corpus.bench.run import record as record_requests
    from engineering_corpus.bench.tools import McpTool

    asked_questions = [(p.id, p.query) for p in found] + controls(no_answer)
    by_question = questions(asked_questions)
    recorder = ProfileRecorder(profiles)
    make = serve if serve is not None else _engine_server

    explore_requests = [explore_request(pid, question) for pid, question in asked_questions]

    async def ask() -> int:
        asked = 0
        async with McpTool(make(data_dir, recorder), "corpus_search") as session:
            plan = (
                (session.named("corpus_search"), [search_request(p) for p in found]),
                (session.named("corpus_compare"), [compare_request(p) for p in found]),
                (Expecting(session.named("corpus_explore"), recorder, by_question), explore_requests),
            )
            for tool, requests in plan:
                if todo := [r for r in requests if _missing(store, r)]:
                    asked += await record_requests(tool, todo, store, now=_now)
        return asked

    asked = anyio.run(ask)
    asked_all = (
        ("corpus_search", [search_request(p) for p in found]),
        ("corpus_compare", [compare_request(p) for p in found]),
        ("corpus_explore", explore_requests),
    )
    errors = tuple(
        (tool, str(request["query_id"]), _first_words(raw))
        for tool, requests in asked_all
        for request in requests
        if (raw := store.get(request)) and isinstance(raw, Mapping) and raw.get("is_error") is True
    )
    return RecordSummary(asked, sum(len(requests) for _, requests in asked_all), errors, len(recorder.kept()))


def _first_words(raw: Mapping[str, object]) -> str:
    text = raw.get("text")
    words = " ".join(str(part) for part in text) if isinstance(text, list) else ""
    return " ".join(words.split())[:ERROR_CHARS] or "no error text"


def _engine_server(data_dir: Path, explore_options: ExploreOptionsFn) -> Any:
    from engineering_corpus.server import engine_server

    return engine_server(data_dir, explore_options=explore_options)


def _missing(store: Store, request: Mapping[str, object]) -> bool:
    try:
        raw = store.get(request)
    except ReplayError as exc:
        if exc.kind != "missing":
            raise
        return True
    return not isinstance(raw, Mapping) or raw.get("is_error") is True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.compare_round",
        description="the corpus_compare judge round: record our answers to the problems, then pool them",
    )
    parser.add_argument("action", nargs="?", choices=["record", "pool"])
    parser.add_argument("--problems", type=Path, default=DEFAULT_PROBLEMS)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE)
    parser.add_argument("--data-dir", type=Path, default=Path("data/compare"), help="the multi-repo index")
    parser.add_argument("--depth", type=int, default=DEPTH, help="files per problem from the search")
    parser.add_argument("--runs", type=Path, default=DEFAULT_RUNS, help="where the run reports go")
    parser.add_argument("--export", type=Path, default=DEFAULT_EXPORT, help="where the export of pooled chunks goes")
    parser.add_argument("--profiles", type=Path, default=DEFAULT_PROFILES, help="where the explore profiles are kept")
    parser.add_argument("--controls", type=Path, default=DEFAULT_CONTROLS, help="the no-answer questions")
    parser.add_argument("--list", action="store_true", help="print the problems and stop")
    args = parser.parse_args(argv)
    found = problems(args.problems)
    if args.list:
        for problem in found:
            print(f"{problem.id}: {problem.query} ({problem.topic}; {problem.coverage} repos)")
        print(f"{len(found)} problems")
        return 0
    if args.action is None:
        parser.error("say record or pool (or --list)")
    store = Store(args.store)
    if args.action == "record":
        done = record(found, store, args.data_dir, profiles=args.profiles, no_answer=args.controls)
        print(f"asked {done.asked} requests of {done.total}", file=sys.stderr)
        for tool, problem_id, words in done.errors:
            print(f"error: {tool} {problem_id}: {words}", file=sys.stderr)
        print(f"{done.profiles} problems have explore profiles in {args.profiles}", file=sys.stderr)
        return 1 if done.errors else 0
    try:
        summary = export_round(store, found, depth=args.depth, runs=args.runs, export=args.export)
    except ReplayError as exc:
        print(f"corpus: {exc}; record it with `record`, or delete that entry", file=sys.stderr)
        return 1
    print(
        f"{summary.problems} problems: search {summary.files['search']} files, comparison {summary.files['compare']} "
        f"files, {summary.location_only} hits without a snippet; failed {list(summary.failed) or 'none'}, "
        f"unasked {list(summary.unasked) or 'none'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

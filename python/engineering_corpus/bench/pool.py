"""Pooling for the judge: every tool's top files become a run report that `bakeoff/judge.py pool`
reads beside the bake-off's own arms, so competitors' files get graded by the judge of the round (Sonnet
alone for the benchmark's new pairs; the bake-off's earlier labels are Sonnet's grades, Haiku's where only Haiku
graded a pair, with no Opus round), and earlier grades stay (a pair's id is a hash of its query and file).

Each file goes with one chunk of the bake-off export (`data/bakeoff/export/chunks.jsonl`, the pinned commits): the
chunk holding the most of the query's words, the earliest on a tie. The same rule serves every tool, so no tool's
files are judged by a weaker excerpt, such as a long file's licence header.
"""

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from engineering_corpus.bench.forms import STOPWORDS
from engineering_corpus.bench.public import GITHUB, SEARCHCODE, SOURCEGRAPH, pins_from, track_plan
from engineering_corpus.bench.run import merged_queries
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import OURS, ours_request, parse_ours, track_a, track_b
from engineering_corpus.evaluate import SeedQuery

# Words, with identifiers split at underscores and case changes: verify_signature and verifySignature both count.
_WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+")
# Each tool's first ten files per query go to the judge, as the bake-off's own arms were pooled at 10
# (`bakeoff/score.py` POOL_DEPTH). The gate's metrics look at 20: a file ranked 11 to 20 that no round
# graded stays unjudged and counts as not relevant, so its score can move either way if it is graded.
POOL_DEPTH = 10
# Every tool and query form the benchmark records; our server answers the query as written only.
ARMS = (
    (SOURCEGRAPH, "keywords"),
    (SOURCEGRAPH, "query"),
    (SEARCHCODE, "keywords"),
    (SEARCHCODE, "query"),
    (GITHUB, "keywords"),
    (GITHUB, "query"),
    (OURS, "query"),
)
DEFAULT_QUERIES = (Path("eval/bakeoff_gate.toml"), Path("eval/bakeoff_turkish_en.toml"))


def _words(text: str) -> set[str]:
    return {word.lower() for word in _WORD.findall(text)} - STOPWORDS


def judge_run(
    tool: str,
    rankings: Mapping[str, Sequence[str]],
    queries: Mapping[str, str],
    chunks: Sequence[Mapping[str, object]],
    *,
    export: str = "export",
    k: int = POOL_DEPTH,
) -> tuple[dict[str, object], list[tuple[str, str]]]:
    """The run report for `tool`'s rankings, and the (query id, file) pairs the export has no chunk for."""
    by_file: dict[str, list[int]] = {}
    for index, item in enumerate(chunks):
        by_file.setdefault(f"{item['repo']}/{item['path']}", []).append(index)
    top_files: dict[str, list[list[object]]] = {}
    missing: list[tuple[str, str]] = []
    for qid, files in rankings.items():
        wanted = _words(queries[qid])
        row: list[list[object]] = []
        for doc in list(dict.fromkeys(files))[:k]:
            indexes = by_file.get(doc)
            if not indexes:
                missing.append((qid, doc))
                continue
            best = max(indexes, key=lambda i: (len(wanted & _words(str(chunks[i]["text"]))), -i))
            row.append([doc, best])
        top_files[qid] = row
    return {"arm": f"bench:{tool}", "export": export, "top_files": top_files}, missing


@dataclass(frozen=True, slots=True)
class PoolSummary:
    arm: str
    # Queries whose recorded answer was pooled (an empty answer counts: it pools no files).
    pooled: int
    # Queries whose recorded answer is an error: left out, never read as zero hits.
    errors: tuple[str, ...]
    # Queries the store holds no answer for.
    unasked: int
    # Files pooled, each with an export chunk.
    files: int
    # (query id, file) pairs in the top files that the export has no chunk for, so no judge can read them.
    missing: tuple[tuple[str, str], ...]


def export_pool(
    store: Store,
    queries: Sequence[SeedQuery],
    pins: Mapping[str, str],
    chunks: Sequence[Mapping[str, object]],
    out: Path,
    *,
    arms: Sequence[tuple[str, str]] = ARMS,
    k: int = POOL_DEPTH,
    track: str = "A",
    export: str = "export",
) -> list[PoolSummary]:
    """One run report per arm with recorded answers, written to `out/bench-<tool>-<form>.json` for
    `bakeoff/judge.py pool`; reads only the store, so no tool is asked anything. A damaged entry is a ReplayError.
    Track B (queries across repos) is read the way each tool was asked (`public.track_plan`: native, or one request
    per repo merged by rank) and its reports end in `-b`, so they cannot overwrite track A's. `export` names the chunk
    export the reports index into (`data/bakeoff/<export>/chunks.jsonl`, which `bakeoff/judge.py pool` reads)."""
    if track not in ("A", "B"):
        raise ValueError(f"unknown track {track!r}")
    suffix = "" if track == "A" else "-b"
    texts = {q.id: q.query for q in queries}
    summaries: list[PoolSummary] = []
    for tool, form in arms:
        if tool == OURS:
            requests, parse = [ours_request(q, form) for q in queries], parse_ours
        else:
            build, parse = track_plan(tool, track)
            requests = build(tool, queries, form, pins)
        rankings: dict[str, list[str]] = {}
        errors: list[str] = []
        unasked = 0
        for query, request in zip(queries, requests, strict=True):
            try:
                raw = store.get(request)
            except ReplayError as exc:
                if exc.kind != "missing":
                    raise
                unasked += 1
                continue
            if not isinstance(raw, Mapping):
                raise ReplayError("corrupt", str(request["query_id"]))
            answer = parse(raw)
            if answer.status == "error":
                errors.append(query.id)
            else:
                rankings[query.id] = list(answer.files)
        files, missing = 0, []
        if rankings:
            report, missing = judge_run(f"{tool}-{form}{suffix}", rankings, texts, chunks, export=export, k=k)
            top_files = cast("dict[str, list[list[object]]]", report["top_files"])
            files = sum(len(row) for row in top_files.values())
            out.mkdir(parents=True, exist_ok=True)
            (out / f"bench-{tool}-{form}{suffix}.json").write_text(
                json.dumps(report, ensure_ascii=False), encoding="utf-8"
            )
        summaries.append(PoolSummary(f"{tool} ({form})", len(rankings), tuple(errors), unasked, files, tuple(missing)))
    return summaries


def describe(summary: PoolSummary) -> str:
    """One line for a terminal."""
    return (
        f"{summary.arm}: {summary.pooled} queries pooled, {len(summary.errors)} errors, {summary.unasked} unasked, "
        f"{summary.files} files, {len(summary.missing)} without a chunk"
    )


# The forms of our arm: as served, and as its own two lists (`bench.list_arms`); the public tools' are in ARMS.
OUR_FORMS = ("query", "semantic", "keyword")


def parse_arms(given: Sequence[str] | None) -> tuple[tuple[str, str], ...]:
    """The `--arm tool:form` options as arms; every arm when none is given. An arm that does not exist is refused."""
    if not given:
        return ARMS
    known = {(tool, form) for tool, form in ARMS if tool != OURS} | {(OURS, form) for form in OUR_FORMS}
    arms = []
    for text in given:
        tool, _, form = text.partition(":")
        if (tool, form) not in known:
            raise ValueError(f"no such arm {text!r}; the arms are {', '.join(f'{t}:{f}' for t, f in sorted(known))}")
        arms.append((tool, form))
    return tuple(dict.fromkeys(arms))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.pool",
        description="export every recorded tool's top files as run reports for bakeoff/judge.py pool",
    )
    parser.add_argument("--store", type=Path, required=True, help="the recorded answers (corpus bench --store)")
    parser.add_argument("--queries", type=Path, action="append", help="query files, as corpus bench reads them")
    parser.add_argument("--pins", type=Path, default=Path("bakeoff/corpus.toml"), help="pinned commits")
    parser.add_argument(
        "--export", default="export", help="the chunk export's name under data/bakeoff (default export)"
    )
    parser.add_argument("--chunks", type=Path, help="the export's chunks (default data/bakeoff/<export>/chunks.jsonl)")
    parser.add_argument(
        "--track", choices=["A", "B"], default="A", help="single-repo queries (A) or cross-repo ones (B)"
    )
    parser.add_argument("--out", type=Path, required=True, help="where the run reports go")
    parser.add_argument("--depth", type=int, default=POOL_DEPTH, help=f"files per query (default {POOL_DEPTH})")
    parser.add_argument(
        "--arm",
        action="append",
        metavar="TOOL:FORM",
        help="pool only these arms (repeatable), for example engineering-corpus:semantic; default: every arm",
    )
    args = parser.parse_args(argv)
    try:
        arms = parse_arms(args.arm)
    except ValueError as exc:
        print(f"corpus: {exc}", file=sys.stderr)
        return 2
    merged = merged_queries(args.queries or DEFAULT_QUERIES)
    queries = track_a(merged) if args.track == "A" else track_b(merged)
    chunks_path = args.chunks or Path("data/bakeoff") / args.export / "chunks.jsonl"
    chunks = [json.loads(line) for line in chunks_path.read_text(encoding="utf-8").splitlines()]
    try:
        summaries = export_pool(
            Store(args.store),
            queries,
            pins_from(args.pins),
            chunks,
            args.out,
            arms=arms,
            k=args.depth,
            track=args.track,
            export=args.export,
        )
    except ReplayError as exc:
        print(f"corpus: {exc}; delete that entry from the store and record it again", file=sys.stderr)
        return 1
    for summary in summaries:
        print(describe(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

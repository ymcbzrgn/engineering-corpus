"""Track B of the benchmark: the queries whose relevant files live in more than one repo.

A tool that searches one repo at a time (Sourcegraph, searchcode, GitHub) is asked once per repo of the query and its
lists are merged round-robin by rank: every repo's first file, then every repo's second, each file once. Our server
searches several repos at once, so it is asked once with all of them. The answers are recorded and scored as track
A's are (`corpus bench` is track A; this command is track B, `--list` shows what it will ask):

    python -m engineering_corpus.bench.track_b --tool github --form keywords --record --store data/bench/answers

The recording obeys the tools' paces and stops on a block exactly as track A does; the GitHub token is read from
GH_TOKEN or GITHUB_TOKEN and never printed.
"""

import argparse
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from engineering_corpus.bench.pool import DEFAULT_QUERIES
from engineering_corpus.bench.public import GITHUB, SEARCHCODE, SOURCEGRAPH, TRACK_B_METHOD, run_public
from engineering_corpus.bench.run import describe, merged_queries, run_ours
from engineering_corpus.bench.store import ReplayError
from engineering_corpus.bench.tools import OURS, scope_of, track_b

FORMS = ("keywords", "query")
# A token is printable ASCII with no spaces; anything else would break the header or leak into an error message.
_TOKEN = re.compile(r"[\x21-\x7e]+")


def _token() -> str | None:
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        if value := os.environ.get(name):
            if not _TOKEN.fullmatch(value):
                raise ValueError(f"{name} holds characters a token cannot have; fix or unset it")
            return value
    return None


def _list(queries_paths: Sequence[Path]) -> int:
    queries = track_b(merged_queries(queries_paths))
    for query in queries:
        print(f"{query.id} ({query.stratum or 'unlabelled'}): {', '.join(scope_of(query))}")
    requests = sum(len(scope_of(query)) for query in queries)
    print(f"{len(queries)} queries, {requests} requests per tool and form (one per repo; ours is asked once per query)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.track_b",
        description="the cross-repo queries (track B): record one tool's answers and score them from the store",
    )
    parser.add_argument("--tool", choices=[OURS, SOURCEGRAPH, SEARCHCODE, GITHUB])
    parser.add_argument("--form", choices=FORMS, default="query", help="lexical tools also take the keyword form")
    parser.add_argument(
        "--method",
        choices=["native", "round-robin"],
        help="one request in all the repos, or one per repo merged by rank (default: the tool's own, "
        f"{', '.join(f'{tool} {how}' for tool, how in TRACK_B_METHOD.items())}; ours is always native)",
    )
    parser.add_argument("--queries", type=Path, action="append", help="query files, as corpus bench reads them")
    parser.add_argument("--pins", type=Path, default=Path("bakeoff/corpus.toml"), help="pinned commits (Sourcegraph)")
    parser.add_argument("--judged", type=Path, help="the judge's grades, {query id: {file: 0-3}}")
    parser.add_argument("--store", type=Path, help="the recorded answers (shared with track A: the keys differ)")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="our server's index (ours only)")
    parser.add_argument("--record", action="store_true", help="ask for the answers the store lacks")
    parser.add_argument("--refresh", action="store_true", help="ask everything again")
    parser.add_argument("--out", type=Path, help="write the report as JSON")
    parser.add_argument("--list", action="store_true", help="print the track B queries and the requests, then stop")
    args = parser.parse_args(argv)
    paths = args.queries or DEFAULT_QUERIES
    if args.list:
        return _list(paths)
    if args.tool is None or args.store is None:
        parser.error("--tool and --store are required (or --list)")
    if args.tool == OURS and args.method == "round-robin":
        parser.error("our server searches several repos at once: it has no round-robin method")
    try:
        if args.tool == OURS:
            result = run_ours(
                paths,
                args.judged,
                args.store,
                args.data_dir,
                record_missing=args.record,
                refresh=args.refresh,
                track="B",
            )
        else:
            result = run_public(
                args.tool,
                paths,
                args.judged,
                args.store,
                form=args.form,
                pins_path=args.pins,
                record_missing=args.record,
                refresh=args.refresh,
                token=_token() if args.tool == GITHUB else None,
                track="B",
                method=args.method,
            )
    except ReplayError as exc:
        way_out = (
            "record it with --record"
            if exc.kind == "missing"
            else "delete that entry from the store, or ask everything again with --refresh"
        )
        print(f"corpus: {exc}; {way_out}", file=sys.stderr)
        return 1
    print(describe(result))
    if args.out is not None:
        args.out.write_text(json.dumps({"tools": [asdict(result)]}, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

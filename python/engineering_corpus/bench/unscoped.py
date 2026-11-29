"""Our server asked without a repo filter: the track A queries, every indexed repo searched together, so an
approximate-index path of the store can be compared with the exact one on real data. The gate itself stays scoped; this
is a second, separate store and report on the same labelled queries:

    .venv/bin/python -m engineering_corpus.bench.unscoped --record --store data/bench/answers-unscoped \\
        --data-dir data --judged eval/benchmark/labels.json --out data/bench/reports/unscoped.json

The recording needs the heavy slot (it loads the model; run it under `bakeoff/guard.sh`). The report file has the shape
`corpus bench --out` writes, so `o37_track_a_gate.py OLD.json NEW.json` compares two builds overall and per stratum. The
labels are the gate's: a judged file in a repo the query was not written for is not counted, so a build is compared with
another on one set of labels, not scored on a new one."""

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from engineering_corpus.bench.pool import DEFAULT_QUERIES
from engineering_corpus.bench.run import describe, run_ours
from engineering_corpus.bench.store import ReplayError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.unscoped",
        description="our server on track A with no repo filter: record the answers and score them from the store",
    )
    parser.add_argument("--queries", type=Path, action="append", help="query files, as corpus bench reads them")
    parser.add_argument("--judged", type=Path, help="the judge's grades, {query id: {file: 0-3}} (files 2-3 count)")
    parser.add_argument("--store", type=Path, required=True, help="the recorded answers; keep it apart from the gate's")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="our server's index")
    parser.add_argument("--record", action="store_true", help="ask our server (over stdio) for answers the store lacks")
    parser.add_argument("--refresh", action="store_true", help="ask again for every answer")
    parser.add_argument("--out", type=Path, help="write the report as JSON")
    args = parser.parse_args(argv)
    try:
        result = run_ours(
            args.queries or DEFAULT_QUERIES,
            args.judged,
            args.store,
            args.data_dir,
            record_missing=args.record,
            refresh=args.refresh,
            scoped=False,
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

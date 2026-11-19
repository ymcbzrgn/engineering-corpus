"""Our own engine's two lists, made into arms of a held-out set: the semantic list alone and the keyword list alone.

The server fuses a dense (semantic) list and a keyword list and returns the first 100 chunks of the fusion, each with
its rank in either list (`bench.misses record`). Two arms come from those chunks, by a rule fixed before any recording:
the semantic arm orders the files by the best dense rank of any of their chunks, the keyword arm by the best keyword
rank; a file none of whose chunks has a rank in a list is not in that list. Each arm is stored beside the server's own
answer under its own form (`semantic`, `keyword`), in the shape `parse_ours` reads, so the pool and the scoring treat it
as one more arm. One limit: a chunk high in one list but outside the fused 100 is not seen here.

    python -m engineering_corpus.bench.list_arms --hits <misses output> --queries <queries.toml> --store <answers>

Prints the files each arm holds per query and checks that the recorded chunks reproduce the answer the server gave (the
hybrid list must equal it), and exits 1 when they do not.
"""

import argparse
import json
import statistics
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from engineering_corpus.bench.misses import file_table
from engineering_corpus.bench.run import merged_queries
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import ours_request, parse_ours
from engineering_corpus.evaluate import SeedQuery

ARMS = ("semantic", "keyword")
_RANK = {"semantic": "dense_rank", "keyword": "keyword_rank"}
_DERIVED = (
    "the first 100 chunks the server returns for the query, "
    "their files ordered by the best {rank} of any of a file's chunks"
)


class ListArmsError(ValueError):
    """A recording that cannot make the arms."""


def _ordered(hits: Sequence[Mapping[str, Any]], rank: str | None) -> list[tuple[str, str]]:
    """The files of the hits as (repo, path): in the server's own file order (`misses.file_table`: a file's best chunk
    plus 0.2 of its second), or, for `rank`, by the best rank in that list any of a file's chunks has."""
    rows = file_table(hits)
    if rank is not None:
        rows = sorted((row for row in rows if getattr(row, rank) is not None), key=lambda row: getattr(row, rank))
    return [("/".join(row.doc.split("/")[:3]), row.doc.split("/", 3)[3]) for row in rows]


def file_lists(hits: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """The three file lists of one query's recorded chunks: `query` (the fused order), `semantic` and `keyword`."""
    lists = {"query": [f"{repo}/{path}" for repo, path in _ordered(hits, None)]}
    for arm, rank in _RANK.items():
        lists[arm] = [f"{repo}/{path}" for repo, path in _ordered(hits, rank)]
    return lists


def _entry(query: SeedQuery, recorded: Mapping[str, Any]) -> Sequence[Mapping[str, Any]]:
    entry = recorded.get(query.id)
    hits = entry.get("hits") if isinstance(entry, Mapping) else None
    if not isinstance(hits, list) or not hits:
        raise ListArmsError(f"{query.id}: no recorded hits, so no arm can be made from it")
    return hits


def record_arms(store: Store, queries: Sequence[SeedQuery], recorded: Mapping[str, Any], *, now: str) -> int:
    """Store each query's semantic and keyword answers; the number written. A query without recorded hits stops it."""
    written = 0
    for query in queries:
        hits = _entry(query, recorded)
        for arm, rank in _RANK.items():
            files = [{"repo": repo, "path": path} for repo, path in _ordered(hits, rank)]
            response = {
                "is_error": False,
                "text": [],
                "structured": {"status": "ok", "hits": files},
                "latency_ms": 0.0,
                "derived": _DERIVED.format(rank=rank.replace("_", " ")),
            }
            store.put(ours_request(query, arm), response, now=now)
            written += 1
    return written


def parity(store: Store, queries: Sequence[SeedQuery], recorded: Mapping[str, Any]) -> list[str]:
    """The queries whose recorded chunks do not reproduce the server's own answer (its files, in order); a query with
    no stored answer to compare with is listed too."""
    different = []
    for query in queries:
        try:
            raw = store.get(ours_request(query))
        except ReplayError:
            different.append(query.id)
            continue
        served = list(parse_ours(raw).files) if isinstance(raw, Mapping) else []
        if not served or file_lists(_entry(query, recorded))["query"][: len(served)] != served:
            different.append(query.id)
    return different


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="make the semantic-only and keyword-only arms from a recording")
    parser.add_argument("--hits", type=Path, required=True, help="the output of `bench.misses record`")
    parser.add_argument("--queries", type=Path, action="append", required=True, help="query files")
    parser.add_argument("--store", type=Path, required=True, help="the recorded answers (corpus bench --store)")
    args = parser.parse_args(argv)
    queries = merged_queries(args.queries)
    recorded = json.loads(args.hits.read_text(encoding="utf-8"))
    if not isinstance(recorded, dict):
        raise ListArmsError(f"{args.hits}: expected {{query id: {{hits: [...]}}}}")
    store = Store(args.store)
    off = parity(store, queries, recorded)
    written = record_arms(store, queries, recorded, now=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
    for arm in ARMS:
        sizes = [len(file_lists(_entry(q, recorded))[arm]) for q in queries]
        print(
            f"{arm}: {len(sizes)} queries, files per query min {min(sizes)} median {statistics.median(sizes):.0f}; "
            f"{sum(size < 10 for size in sizes)} queries with fewer than 10 files"
        )
    print(
        f"{written} arm answers stored; the chunks reproduce the served answer "
        f"for {len(queries) - len(off)} of {len(queries)}"
    )
    if off:
        print(f"differs or has no served answer: {', '.join(off)}", file=sys.stderr)
    return 1 if off else 0


if __name__ == "__main__":
    raise SystemExit(main())

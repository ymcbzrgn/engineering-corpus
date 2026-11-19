"""Store arm: LanceDB's own vector and full-text search against score.py's exact search.

Usage: uv run --no-sync --with lancedb==0.41.0 python -I bakeoff/store_lancedb.py ARM --qrels FILE [--out DIR]
Builds a LanceDB table in a temp dir with each chunk's vector and its identifier-split terms (score.py's `terms`,
joined by spaces) under a whitespace full-text index, so LanceDB's BM25 sees the terms score.py's BM25 sees. Reports
the overlap of each query's top FUSION_DEPTH lists with score.py's, the CC fusion's metrics when LanceDB supplies both
lists, each search's latency, whether a repo filter returns exactly the filtered top k, and the table's disk size.
"""

import argparse
import json
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

import lancedb
import numpy as np
import pyarrow as pa

HERE = Path(__file__).resolve().parent
# python -I leaves the script's own directory off sys.path; score.py sits next to this file.
sys.path.insert(0, str(HERE))
from score import (  # noqa: E402
    BM25,
    CC_ALPHA,
    FUSION_DEPTH,
    NOANSWER,
    ROOT,
    dense_ranker,
    evaluate_ranker,
    gate_queries,
    sha256,
    terms,
    top,
)

FILTER_K = 10


def percentiles(samples: list[float]) -> dict[str, float]:
    return {"p50": round(float(np.percentile(samples, 50)), 2), "p95": round(float(np.percentile(samples, 95)), 2)}


def disk_bytes(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def fused(lists: tuple[dict[int, float], dict[int, float]], n_chunks: int) -> np.ndarray:
    """score.py's convex combination over two (chunk -> score) lists, each min-max normalised."""
    scores = np.zeros(n_chunks, dtype=np.float32)
    for weight, found in zip((CC_ALPHA, 1 - CC_ALPHA), lists, strict=True):
        if not found:
            continue
        ids = np.fromiter(found, dtype=int)
        values = np.fromiter(found.values(), dtype=np.float32)
        low, high = values.min(), values.max()
        if high > low:
            scores[ids] += weight * (values - low) / (high - low)
    return scores


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("arm")
    parser.add_argument("--qrels", type=Path, required=True, help="judge.py qrels.json")
    parser.add_argument("--export", type=Path, default=ROOT / "data" / "bakeoff" / "export")
    parser.add_argument("--vectors", type=Path, default=ROOT / "data" / "bakeoff" / "vectors")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "bakeoff" / "store")
    args = parser.parse_args()

    gate, labels = gate_queries(args.qrels)
    path = args.export / "chunks.jsonl"
    chunks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    keys = [(c["repo"], c["path"]) for c in chunks]
    dense, _ = dense_ranker(args.vectors / args.arm, len(chunks), sha256(path))
    lexical = BM25([c["embed_text"] for c in chunks])
    vectors = np.load(args.vectors / args.arm / "vectors.npy").astype(np.float32)
    meta = json.loads((args.vectors / args.arm / "queries.json").read_text(encoding="utf-8"))
    query_vectors = dict(
        zip((q["query"] for q in meta["queries"]), np.load(args.vectors / args.arm / "queries.npy"), strict=True)
    )

    with tempfile.TemporaryDirectory() as tmp:
        db = lancedb.connect(tmp)
        started = time.perf_counter()
        table = db.create_table(
            "chunks",
            pa.table(
                {
                    "id": pa.array(range(len(chunks)), pa.int32()),
                    "repo": [c["repo"] for c in chunks],
                    "terms": [" ".join(terms(c["embed_text"])) for c in chunks],
                    "vector": pa.FixedSizeListArray.from_arrays(pa.array(vectors.ravel()), vectors.shape[1]),
                }
            ),
        )
        load_seconds = time.perf_counter() - started
        started = time.perf_counter()
        # Terms are split and lowercased already; anything LanceDB did to them would make its BM25 differ.
        table.create_fts_index(
            "terms",
            base_tokenizer="whitespace",
            lower_case=False,
            stem=False,
            remove_stop_words=False,
            ascii_folding=False,
            max_token_length=None,
        )
        fts_seconds = time.perf_counter() - started

        overlap_dense, overlap_lexical, dense_ms, lexical_ms = [], [], [], []
        lists: dict[str, tuple[dict[int, float], dict[int, float]]] = {}
        # evaluate_ranker also ranks the no-answer queries, for abstention.
        noanswer = [q["query"] for q in tomllib.loads(NOANSWER.read_text(encoding="utf-8"))["queries"]]
        for query in [q.query for q in gate] + noanswer:
            vector = query_vectors[query].astype(np.float32)
            started = time.perf_counter()
            rows = table.search(vector).distance_type("dot").limit(FUSION_DEPTH).select(["id", "_distance"]).to_list()
            dense_ms.append((time.perf_counter() - started) * 1000)
            found_dense = {int(r["id"]): 1 - float(r["_distance"]) for r in rows}
            # score.py's BM25 counts each query term once.
            text = " ".join(dict.fromkeys(terms(query)))
            started = time.perf_counter()
            search = table.search(text, query_type="fts", fts_columns="terms")
            rows = search.limit(FUSION_DEPTH).select(["id", "_score"]).to_list()
            lexical_ms.append((time.perf_counter() - started) * 1000)
            found_lexical = {int(r["id"]): float(r["_score"]) for r in rows}
            exact_dense = set(top(dense(query), FUSION_DEPTH).tolist())
            scores = lexical(query)
            exact_lexical = {int(i) for i in top(scores, FUSION_DEPTH) if scores[i] > 0}
            overlap_dense.append(len(exact_dense & found_dense.keys()) / len(exact_dense))
            if exact_lexical:
                overlap_lexical.append(len(exact_lexical & found_lexical.keys()) / len(exact_lexical))
            lists[query] = (found_dense, found_lexical)

        # A repo filter applied before the search must return the filtered top k exactly.
        filter_misses = 0
        for q in gate:
            repo = keys[int(top(dense(q.query), 1)[0])][0]
            rows = (
                table.search(query_vectors[q.query].astype(np.float32))
                .distance_type("dot")
                .where(f"repo = '{repo}'", prefilter=True)
                .limit(FILTER_K)
                .select(["id", "repo", "_distance"])
                .to_list()
            )
            scores = dense(q.query)
            members = np.array([k[0] == repo for k in keys])
            expected = top(np.where(members, scores, -np.inf), FILTER_K).tolist()
            if [int(r["id"]) for r in rows] != expected or any(r["repo"] != repo for r in rows):
                filter_misses += 1
        size = disk_bytes(Path(tmp))
        version = lancedb.__version__

    report: dict[str, Any] = {
        "store": "lancedb",
        "version": version,
        "arm": args.arm,
        "labels": labels,
        "chunks": len(chunks),
        "load_seconds": round(load_seconds, 2),
        "fts_index_seconds": round(fts_seconds, 2),
        "disk_bytes": size,
        "dense_top100_overlap": round(float(np.mean(overlap_dense)), 4),
        "bm25_top100_overlap": round(float(np.mean(overlap_lexical)), 4),
        "dense_latency_ms": percentiles(dense_ms),
        "fts_latency_ms": percentiles(lexical_ms),
        "filter_misses": filter_misses,
        "filter_queries": len(gate),
        "cc_from_store": evaluate_ranker(lambda query: fused(lists[query], len(chunks)), keys, gate)["metrics"],
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"lancedb-{args.arm}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

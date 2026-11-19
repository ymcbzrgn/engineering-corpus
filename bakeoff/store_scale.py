"""Store arm at scale: LanceDB's ANN index at about 1M chunks.

Usage: bakeoff/guard.sh 9000 data/bakeoff/logs/store-scale uv run --no-sync --with lancedb==0.41.0 python -I \
  bakeoff/store_scale.py ARM [--rows 1000000] [--index IVF_PQ] [--partitions N] [--sub-vectors N]
The bake-off export has 12k real chunks, so the other rows are synthetic: each real vector plus noisy copies of it
(Gaussian noise of norm NOISE, renormalised, so a copy keeps a cosine of about 0.86 to its source). That keeps the
real topics and adds dense clusters of near-duplicates, the hard case for an ANN index. Each row gets a repo label,
its source chunk's repo times a copy bucket (about 300 repos of 3k rows at 1M rows), so a repo filter is as selective
as one repo among hundreds. Exact top-10s, with and without each query's filter, come from a brute-force pass over
the same rows. The table and its index live in a temporary directory under data/bakeoff, removed at the end.
Writes data/bakeoff/store/scale-<arm>-<index>.json: write and index time, disk size, and for a few nprobes and
refine settings the recall@10 against exact search and the latency p50/p95, plain and repo-filtered, plus the
process's peak RSS. A selective filter's rows sit in every partition, so the ANN index probes few of them; the filtered
queries also run exactly over the filter's rows (`bypass_vector_index`), with and without a bitmap index on `repo`.
The queries are the arm's embedded gate, no-answer and training queries.
"""

import argparse
import json
import math
import resource
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import lancedb
import numpy as np
import pyarrow as pa
from lancedb.query import LanceVectorQueryBuilder

ROOT = Path(__file__).resolve().parents[1]
K = 10
NOISE = 0.6
REPO_BUCKETS = 25
WRITE_ROWS = 100_000
SEED = 20261030
SETTINGS = ((10, None), (20, None), (50, None), (20, 5), (50, 5))  # (nprobes, refine factor)


def unit(rows: np.ndarray) -> np.ndarray:
    return rows / np.linalg.norm(rows, axis=1, keepdims=True)


def synthetic(real: np.ndarray, rows: int, rng: np.random.Generator) -> Iterator[tuple[np.ndarray, np.ndarray, int]]:
    """(row ids, vectors, copy number) blocks: the real vectors first, then noisy copies, until `rows` rows."""
    produced = copy = 0
    dim = real.shape[1]
    while produced < rows:
        take = min(len(real), rows - produced)
        block = real[:take]
        if copy:
            block = unit(block + rng.standard_normal(block.shape, dtype=np.float32) * (NOISE / math.sqrt(dim)))
        yield np.arange(produced, produced + take), block.astype(np.float32), copy
        produced += take
        copy += 1


def merge_top(
    best: tuple[np.ndarray, np.ndarray], scores: np.ndarray, ids: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Each query's running top K: the K highest of the best so far and a new block's scores."""
    all_scores = np.concatenate([best[0], scores], axis=1)
    all_ids = np.concatenate([best[1], np.broadcast_to(ids, scores.shape)], axis=1)
    order = np.argpartition(-all_scores, K - 1, axis=1)[:, :K]
    rows = np.arange(len(all_scores))[:, None]
    return all_scores[rows, order], all_ids[rows, order]


def percentiles(samples: list[float]) -> dict[str, float]:
    return {"p50": round(float(np.percentile(samples, 50)), 2), "p95": round(float(np.percentile(samples, 95)), 2)}


def timed_ids(query: LanceVectorQueryBuilder) -> tuple[set[int], float]:
    started = time.perf_counter()
    found = query.to_arrow()["id"].to_numpy()
    return {int(i) for i in found}, (time.perf_counter() - started) * 1000


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("arm")
    parser.add_argument("--rows", type=int, default=1_000_000)
    parser.add_argument("--index", default="IVF_PQ", choices=["IVF_PQ", "IVF_HNSW_SQ", "IVF_RQ"])
    parser.add_argument("--partitions", type=int, help="IVF partitions (default: about the square root of --rows)")
    parser.add_argument("--sub-vectors", type=int, help="IVF_PQ sub-vectors (default: dimensions / 8)")
    parser.add_argument("--vectors", type=Path, default=ROOT / "data" / "bakeoff" / "vectors")
    parser.add_argument("--export", type=Path, default=ROOT / "data" / "bakeoff" / "export")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "bakeoff" / "store")
    args = parser.parse_args()

    arm_dir = args.vectors / args.arm
    real = unit(np.load(arm_dir / "vectors.npy").astype(np.float32))
    queries = unit(np.load(arm_dir / "queries.npy").astype(np.float32))
    chunk_repos = [json.loads(line)["repo"] for line in (args.export / "chunks.jsonl").read_text("utf-8").splitlines()]
    if len(chunk_repos) != len(real):
        sys.exit(f"{len(real)} vectors for {len(chunk_repos)} exported chunks")
    names = sorted(set(chunk_repos))
    repo_of = np.array([names.index(r) for r in chunk_repos])
    dim = real.shape[1]
    rng = np.random.default_rng(SEED)
    # Each query's filter: one label among (repo, bucket), drawn from a random real chunk so every label exists.
    filters = repo_of[rng.integers(len(real), size=len(queries))] * REPO_BUCKETS + rng.integers(
        REPO_BUCKETS, size=len(queries)
    )
    label = [f"{names[code // REPO_BUCKETS]}#{code % REPO_BUCKETS}" for code in range(len(names) * REPO_BUCKETS)]

    empty = (np.full((len(queries), K), -np.inf, dtype=np.float32), np.full((len(queries), K), -1, dtype=np.int64))
    exact, exact_filtered = empty, empty
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent, prefix="store-scale-") as tmp:
        db = lancedb.connect(tmp)
        table = None
        pending: list[pa.Table] = []
        started = time.perf_counter()
        for ids, block, copy in synthetic(real, args.rows, rng):
            codes = repo_of[: len(ids)] * REPO_BUCKETS + copy % REPO_BUCKETS
            scores = queries @ block.T
            exact = merge_top(exact, scores, ids)
            exact_filtered = merge_top(
                exact_filtered, np.where(codes[None, :] == filters[:, None], scores, -np.inf), ids
            )
            pending.append(
                pa.table(
                    {
                        "id": pa.array(ids),
                        "repo": pa.array([label[c] for c in codes]),
                        "vector": pa.FixedSizeListArray.from_arrays(pa.array(block.ravel()), dim),
                    }
                )
            )
            if sum(t.num_rows for t in pending) >= WRITE_ROWS or ids[-1] == args.rows - 1:
                data = pa.concat_tables(pending)
                pending = []
                if table is None:
                    table = db.create_table("chunks", data)
                else:
                    table.add(data)
        if table is None:
            sys.exit("--rows must be at least 1")
        write_seconds = time.perf_counter() - started

        options: dict[str, object] = {
            "metric": "cosine",
            "index_type": args.index,
            "num_partitions": args.partitions or max(1, round(math.sqrt(args.rows))),
        }
        if args.index == "IVF_PQ":
            options["num_sub_vectors"] = args.sub_vectors or dim // 8
        started = time.perf_counter()
        table.create_index(**options)
        index_seconds = time.perf_counter() - started
        disk = sum(f.stat().st_size for f in Path(tmp).rglob("*") if f.is_file())

        _, first_ms = timed_ids(table.search(queries[0].tolist()).distance_type("cosine").limit(K).select(["id"]))
        # Rows outside the filter score -inf, so only finite scores are real filtered neighbours.
        expected = [
            {int(x) for x, s in zip(exact_filtered[1][i], exact_filtered[0][i], strict=True) if s > -np.inf}
            for i in range(len(queries))
        ]
        settings = []
        for nprobes, refine in SETTINGS:
            latency, recall, f_latency, f_recall = [], [], [], []
            for i, vector in enumerate(queries):
                plain = table.search(vector.tolist()).distance_type("cosine").nprobes(nprobes).limit(K).select(["id"])
                filtered = (
                    table.search(vector.tolist())
                    .distance_type("cosine")
                    .where(f"repo = '{label[filters[i]]}'", prefilter=True)
                    .nprobes(nprobes)
                    .limit(K)
                    .select(["id"])
                )
                if refine:
                    plain, filtered = plain.refine_factor(refine), filtered.refine_factor(refine)
                found, ms = timed_ids(plain)
                latency.append(ms)
                recall.append(len(found & {int(x) for x in exact[1][i]}) / K)
                found, ms = timed_ids(filtered)
                f_latency.append(ms)
                f_recall.append(len(found & expected[i]) / len(expected[i]))
            settings.append(
                {
                    "nprobes": nprobes,
                    "refine_factor": refine,
                    "recall@10": round(float(np.mean(recall)), 4),
                    "latency_ms": percentiles(latency),
                    "filtered_recall@10": round(float(np.mean(f_recall)), 4),
                    "filtered_latency_ms": percentiles(f_latency),
                }
            )
            print(json.dumps(settings[-1]), flush=True)
        flat: dict[str, dict[str, object]] = {}
        for scan in ("column scan", "bitmap index"):
            if scan == "bitmap index":
                table.create_scalar_index("repo", index_type="BITMAP")
            latency, recall = [], []
            for i, vector in enumerate(queries):
                query = (
                    table.search(vector.tolist())
                    .distance_type("cosine")
                    .where(f"repo = '{label[filters[i]]}'", prefilter=True)
                    .bypass_vector_index()
                    .limit(K)
                    .select(["id"])
                )
                found, ms = timed_ids(query)
                latency.append(ms)
                recall.append(len(found & expected[i]) / len(expected[i]))
            flat[scan] = {"recall@10": round(float(np.mean(recall)), 4), "latency_ms": percentiles(latency)}
            print(json.dumps({"exact filtered": scan, **flat[scan]}), flush=True)

    report = {
        "arm": args.arm,
        "rows": args.rows,
        "real_rows": len(real),
        "noise": NOISE,
        "repos": len(label),
        "queries": len(queries),
        "lancedb": lancedb.__version__,
        "index": options,
        "write_seconds": round(write_seconds, 1),
        "index_seconds": round(index_seconds, 1),
        "disk_bytes": disk,
        "first_query_ms": round(first_ms, 2),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20),  # bytes on macOS
        "settings": settings,
        "exact_filtered": flat,
    }
    out = args.out / f"scale-{args.arm}-{args.index}.json"
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "settings"}, indent=1))


if __name__ == "__main__":
    main()

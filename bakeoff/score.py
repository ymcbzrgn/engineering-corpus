"""Score bake-off arms: exact search over each arm's chunk vectors, ranked files and ranx metrics.

Runs in the engine's environment, so arms are scored by the same code as `corpus eval`:
  uv run --no-sync python -I bakeoff/score.py ARM... [--fusion] [--export DIR] [--vectors DIR] [--out DIR]
  [--queries eval/bakeoff_train.toml]
Each arm needs vectors.npy and manifest.json (embed.py --chunks), plus queries.npy and queries.json
(embed.py --queries). --fusion adds a BM25 arm over identifier-split terms, and each dense arm fused with it by
RRF (k = 60) and by a convex combination (alpha = 0.5); nothing is tuned on the gate. Writes one JSON report per row
and prints a summary table.
"""

import argparse
import hashlib
import json
import math
import re
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from engineering_corpus.evaluate import (
    CHUNKS_PER_QUERY,
    METRICS,
    SeedQuery,
    abstention_auc,
    evaluate_queries,
    load_queries,
)

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "eval" / "bakeoff_gate.toml"
NOANSWER = ROOT / "eval" / "bakeoff_noanswer.toml"
REPORT_METRICS = (*METRICS, "hit_rate@3", "ndcg@5")
# BM25 as in Lucene and tantivy; RRF's constant from Cormack et al. (2009), as LanceDB's hybrid query uses.
K1, B = 1.2, 0.75
RRF_K = 60
CC_ALPHA = 0.5
FUSION_DEPTH = 400
POOL_DEPTH = 10
WORD = re.compile(r"\w+")
PART = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

Ranker = Callable[[str], np.ndarray]


@dataclass(frozen=True, slots=True)
class Hit:
    repo: str
    path: str
    score: float


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def terms(text: str) -> list[str]:
    """Lowercased terms with identifiers split (getUserName, URLSafe, sc_screen), keeping each whole identifier too."""
    out: list[str] = []
    for word in WORD.findall(text):
        parts = [p.lower() for piece in word.split("_") for p in PART.findall(piece)]
        out += parts
        whole = word.lower()
        if parts != [whole]:
            out.append(whole)
    return out


class BM25:
    def __init__(self, docs: list[str]) -> None:
        postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        lengths = np.zeros(len(docs), dtype=np.float32)
        for i, doc in enumerate(docs):
            counts = Counter(terms(doc))
            lengths[i] = sum(counts.values())
            for term, count in counts.items():
                postings[term].append((i, count))
        norm = K1 * (1 - B + B * lengths / lengths.mean())
        self.n = len(docs)
        self.index: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for term, entries in postings.items():
            ids = np.array([i for i, _ in entries])
            tf = np.array([c for _, c in entries], dtype=np.float32)
            idf = math.log(1 + (self.n - len(ids) + 0.5) / (len(ids) + 0.5))
            self.index[term] = (ids, idf * tf * (K1 + 1) / (tf + norm[ids]))

    def __call__(self, query: str) -> np.ndarray:
        scores = np.zeros(self.n, dtype=np.float32)
        for term in set(terms(query)):
            if term in self.index:
                ids, weights = self.index[term]
                scores[ids] += weights
        return scores


def dense_ranker(
    arm_dir: Path, n_chunks: int, chunks_sha: str, labelled: Sequence[Path] = (GATE,)
) -> tuple[Ranker, dict[str, Any]]:
    """Exact search over the arm's vectors. Its query vectors must cover the `labelled` files and the no-answers."""
    manifest = json.loads((arm_dir / "manifest.json").read_text(encoding="utf-8"))
    if manifest["chunks_sha256"] != chunks_sha:
        sys.exit(f"{arm_dir.name}: its vectors come from another chunk export")
    meta = json.loads((arm_dir / "queries.json").read_text(encoding="utf-8"))
    needed = {path.name: sha256(path) for path in (*labelled, NOANSWER)}
    if not needed.items() <= meta["sources"].items():
        sys.exit(f"{arm_dir.name}: its query vectors come from other query files; rerun embed.py --queries")
    vectors = np.load(arm_dir / "vectors.npy").astype(np.float32)
    if len(vectors) != n_chunks:
        sys.exit(f"{arm_dir.name}: {len(vectors)} vectors for {n_chunks} chunks")
    query_vectors = np.load(arm_dir / "queries.npy")
    by_text = {q["query"]: query_vectors[i] for i, q in enumerate(meta["queries"])}
    if len(by_text) != len(meta["queries"]):
        sys.exit(f"{arm_dir.name}: two queries share a text")
    complete = manifest["chunks_this_run"] == manifest["chunks"]
    info = {
        "model": manifest["model"],
        "revision": manifest["revision"],
        "dim": manifest["dim"],
        "chunks_per_second": round(manifest["chunks"] / manifest["seconds_this_run"], 2) if complete else None,
        "embed_device": manifest["device"],
        "query_latency_ms": meta["latency_ms"],
        "query_device": meta["device"],
    }
    return (lambda query: vectors @ by_text[query]), info


def top(scores: np.ndarray, k: int) -> np.ndarray:
    """Indices of the k best scores, best first; ties go to the earlier chunk, so every run ranks the same way."""
    k = min(k, len(scores))
    best = np.argpartition(-scores, k - 1)[:k]
    return best[np.lexsort((best, -scores[best]))]


def rrf(dense: Ranker, lexical: Ranker) -> Ranker:
    def ranker(query: str) -> np.ndarray:
        fused = np.zeros_like(dense(query))
        for scores in (dense(query), lexical(query)):
            fused[top(scores, FUSION_DEPTH)] += 1 / (RRF_K + np.arange(1, FUSION_DEPTH + 1))
        return fused

    return ranker


def convex(dense: Ranker, lexical: Ranker) -> Ranker:
    """alpha * dense + (1 - alpha) * lexical, each min-max normalised over its own top FUSION_DEPTH (others count 0)."""

    def ranker(query: str) -> np.ndarray:
        fused = np.zeros_like(dense(query))
        for weight, scores in ((CC_ALPHA, dense(query)), (1 - CC_ALPHA, lexical(query))):
            best = top(scores, FUSION_DEPTH)
            low, high = scores[best].min(), scores[best].max()
            if high > low:
                fused[best] += weight * (scores[best] - low) / (high - low)
        return fused

    return ranker


def reranked(path: Path, n_chunks: int, query_ids: dict[str, str]) -> tuple[Ranker, dict[str, Any]]:
    """Scores from rerank.py: each query's candidates score, every other chunk is out (-inf)."""
    report = json.loads(path.read_text(encoding="utf-8"))
    by_query = {qid: np.array(pairs) for qid, pairs in report["scores"].items()}

    def ranker(query: str) -> np.ndarray:
        scores = np.full(n_chunks, -np.inf, dtype=np.float32)
        pairs = by_query[query_ids[query]]
        scores[pairs[:, 0].astype(int)] = pairs[:, 1]
        return scores

    info = {
        "model": report["reranker"]["model"],
        "revision": report["reranker"]["revision"],
        "rerank_device": report["device"],
        "rerank_pairs_per_second": report["pairs_per_second"],
        "rerank_latency_ms": report["latency_ms"],
        "candidates": report["candidates"],
    }
    return ranker, info


def write_candidates(path: Path, depth: int, chunks_sha: str, lists: dict[str, list[int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"chunks_sha256": chunks_sha, "depth": depth, "queries": lists}
    path.write_text(json.dumps(body) + "\n", encoding="utf-8")


def evaluate_ranker(ranker: Ranker, keys: list[tuple[str, str]], gate: list[SeedQuery]) -> dict[str, Any]:
    def search(query: str, k: int, repos: list[str] | None) -> list[Hit]:
        scores = ranker(query)
        return [Hit(keys[i][0], keys[i][1], float(scores[i])) for i in top(scores, k) if np.isfinite(scores[i])]

    overall = evaluate_queries(gate, search, REPORT_METRICS)
    strata = sorted({q.stratum or "none" for q in gate})
    by_stratum = {
        s: evaluate_queries([q for q in gate if (q.stratum or "none") == s], search, REPORT_METRICS).metrics
        for s in strata
    }
    noanswer = {q["id"]: q["query"] for q in tomllib.loads(NOANSWER.read_text(encoding="utf-8"))["queries"]}
    top_answerable = [float(ranker(q.query).max()) for q in gate]
    top_noanswer = {qid: float(ranker(text).max()) for qid, text in noanswer.items()}
    # The judge pool (judge.py): each query's first POOL_DEPTH files, with the best chunk of each.
    top_files: dict[str, list[list[Any]]] = {}
    for qid, text in {**{q.id: q.query for q in gate}, **noanswer}.items():
        scores = ranker(text)
        picked: dict[str, int] = {}
        for i in top(scores, CHUNKS_PER_QUERY):
            if not np.isfinite(scores[i]) or len(picked) == POOL_DEPTH:
                break
            picked.setdefault(f"{keys[i][0]}/{keys[i][1]}", int(i))
        top_files[qid] = [[doc, i] for doc, i in picked.items()]
    return {
        "chunks_per_query": CHUNKS_PER_QUERY,
        "metrics": overall.metrics,
        "by_stratum": by_stratum,
        "abstention_auc": abstention_auc(top_answerable, list(top_noanswer.values())),
        "top_score_answerable_median": float(np.median(top_answerable)),
        "top_score_noanswer": top_noanswer,
        "first_relevant_rank": overall.first_relevant_rank,
        "top_files": top_files,
    }


def print_table(reports: list[dict[str, Any]]) -> None:
    strata = sorted({s for r in reports for s in r["by_stratum"]})
    head = ["arm", "dim", *REPORT_METRICS, *(f"{s} ndcg@10" for s in strata), "abstain auc", "chunks/s", "q p50 ms"]
    print(" | ".join(head))
    for r in reports:
        latency = r.get("query_latency_ms")
        cells = [
            str(r["arm"]),
            str(r.get("dim", "-")),
            *(f"{r['metrics'][m]:.3f}" for m in REPORT_METRICS),
            *(f"{r['by_stratum'][s]['ndcg@10']:.3f}" if s in r["by_stratum"] else "-" for s in strata),
            f"{r['abstention_auc']:.2f}",
            str(r.get("chunks_per_second", "-")),
            str(latency["p50"]) if latency else "-",
        ]
        print(" | ".join(cells))


def gate_queries(qrels: Path | None, labelled: Path = GATE) -> tuple[list[SeedQuery], str]:
    """The labelled queries (the gate unless told otherwise) and where their labels come from: the proofs, plus files
    judged 2 or 3 when qrels are given."""
    gate = load_queries(labelled)
    if qrels is None:
        return gate, "proof"
    judged = json.loads(qrels.read_text(encoding="utf-8"))
    gate = [
        replace(q, relevant=tuple(sorted({*q.relevant, *(f for f, g in judged.get(q.id, {}).items() if g >= 2)})))
        for q in gate
    ]
    noanswer_ids = {q["id"] for q in tomllib.loads(NOANSWER.read_text(encoding="utf-8"))["queries"]}
    for qid in sorted(noanswer_ids & judged.keys()):
        found = [f for f, g in judged[qid].items() if g >= 2]
        if found:
            print(f"warning: no-answer query {qid} has judged-relevant files: {', '.join(found[:3])}", file=sys.stderr)
    return gate, f"proof + {qrels.name} (median grade >= 2)"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("arms", nargs="*")
    parser.add_argument("--fusion", action="store_true", help="add BM25 and each arm fused with it")
    parser.add_argument("--candidates", type=int, metavar="N", help="write each row's top N chunks per query")
    parser.add_argument("--rerank", type=Path, nargs="+", default=[], help="rerank.py outputs to score")
    parser.add_argument("--qrels", type=Path, help="judge.py qrels.json: files graded 2 or 3 count as relevant too")
    parser.add_argument("--export", type=Path, default=ROOT / "data" / "bakeoff" / "export")
    parser.add_argument("--vectors", type=Path, default=ROOT / "data" / "bakeoff" / "vectors")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "bakeoff" / "runs")
    parser.add_argument(
        "--queries", type=Path, default=GATE, help="labelled queries: the gate, or eval/bakeoff_train.toml"
    )
    args = parser.parse_args()
    if not args.arms and not args.fusion and not args.rerank:
        parser.error("name at least one arm, or pass --fusion or --rerank")

    gate, labels = gate_queries(args.qrels, args.queries)
    path = args.export / "chunks.jsonl"
    chunks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    keys = [(c["repo"], c["path"]) for c in chunks]
    lexical = BM25([c["embed_text"] for c in chunks]) if args.fusion else None
    rows: list[tuple[str, Ranker, dict[str, Any]]] = []
    if lexical is not None:
        rows.append(("bm25", lexical, {}))
    for arm in args.arms:
        dense, info = dense_ranker(args.vectors / arm, len(chunks), sha256(path), (args.queries,))
        rows.append((arm, dense, info))
        if lexical is not None:
            rows.append((f"{arm}+bm25-rrf", rrf(dense, lexical), {}))
            rows.append((f"{arm}+bm25-cc", convex(dense, lexical), {}))

    noanswer = {q["id"]: q["query"] for q in tomllib.loads(NOANSWER.read_text(encoding="utf-8"))["queries"]}
    queries = {**{q.id: q.query for q in gate}, **noanswer}
    query_ids = {text: qid for qid, text in queries.items()}
    if args.candidates:
        # Candidates for another labelled set are kept apart, so the gate's, which rerank.py reads, stay as they are.
        folder = args.export.name if args.queries == GATE else f"{args.export.name}-{args.queries.stem}"
        where = args.out.parent / "candidates" / folder
        dense_rows = [(name, ranker) for name, ranker, _ in rows if "+" not in name]
        for name, ranker in dense_rows:
            lists = {qid: top(ranker(text), args.candidates).tolist() for qid, text in queries.items()}
            write_candidates(where / f"{name}.json", args.candidates, sha256(path), lists)
            if lexical is not None and name != "bm25":
                union = {
                    qid: list(dict.fromkeys([*lists[qid], *top(lexical(text), args.candidates).tolist()]))
                    for qid, text in queries.items()
                }
                write_candidates(where / f"{name}+bm25-union.json", args.candidates, sha256(path), union)
    for result in args.rerank:
        ranker, info = reranked(result, len(chunks), query_ids)
        rows.append((result.stem, ranker, info))

    args.out.mkdir(parents=True, exist_ok=True)
    reports = []
    for name, ranker, info in rows:
        report = {
            "arm": name,
            "export": args.export.name,
            "labels": labels,
            **info,
            **evaluate_ranker(ranker, keys, gate),
        }
        (args.out / f"{name}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        reports.append(report)
    print_table(reports)


if __name__ == "__main__":
    main()

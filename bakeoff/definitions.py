"""Phase 5 lever (2026-10-30): definition-aware lexical search, BM25 over the names a chunk defines.

`crates/corpus-core/examples/export_definitions.rs` tags every exported file with the engine's own tagger; a chunk's
definitions are those whose name line falls inside it. Three fusions, their weights fixed before any result was
seen, are scored on the gate with the merged judge labels against CC (dense 0.5 + BM25 0.5, what the engine ships):
  cc3       dense 0.5 + body BM25 0.3 + definitions BM25 0.2
  cc3-even  dense 0.5 + body BM25 0.25 + definitions BM25 0.25
  bm25f     the definition names added twice to each chunk's text, then CC with dense (a field boost without fields)
Run from the engine root: `uv run --no-sync python bakeoff/definitions.py DEFINITIONS.jsonl [arm]`.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import score

ROOT = Path(__file__).resolve().parents[1]


def fused(rankers):
    """sum of weight * scores, each min-max normalised over its own top FUSION_DEPTH, as score.convex does for two."""

    def ranker(query):
        out = None
        for weight, rank in rankers:
            scores = rank(query)
            out = np.zeros_like(scores) if out is None else out
            best = score.top(scores, score.FUSION_DEPTH)
            low, high = scores[best].min(), scores[best].max()
            if high > low:
                out[best] += weight * (scores[best] - low) / (high - low)
        return out

    return ranker


def main() -> None:
    definitions_path = Path(sys.argv[1])
    arm = sys.argv[2] if len(sys.argv) > 2 else "granite-r2"
    gate, labels = score.gate_queries(ROOT / "data" / "bakeoff" / "judge" / "qrels.json")
    path = ROOT / "data" / "bakeoff" / "export" / "chunks.jsonl"
    chunks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    keys = [(c["repo"], c["path"]) for c in chunks]
    by_file = defaultdict(list)
    for line in definitions_path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        by_file[(record["repo"], record["path"])] = record["definitions"]
    names = [
        [
            name
            for name, _kind, name_line, _start, _end in by_file[(c["repo"], c["path"])]
            if c["start_line"] <= name_line <= c["end_line"]
        ]
        for c in chunks
    ]
    print(f"arm {arm} · labels: {labels} · {sum(1 for n in names if n)} of {len(chunks)} chunks define something")
    dense, _ = score.dense_ranker(ROOT / "data" / "bakeoff" / "vectors" / arm, len(chunks), score.sha256(path))
    body = score.BM25([c["embed_text"] for c in chunks])
    defs = score.BM25([" ".join(n) for n in names])
    boosted = score.BM25([c["embed_text"] + "\n" + " ".join(n + n) for c, n in zip(chunks, names, strict=True)])
    rows = {
        "cc (ships)": score.convex(dense, body),
        "cc3": fused([(0.5, dense), (0.3, body), (0.2, defs)]),
        "cc3-even": fused([(0.5, dense), (0.25, body), (0.25, defs)]),
        "bm25f": score.convex(dense, boosted),
    }
    metrics = ("recall@20", "ndcg@10", "mrr", "hit_rate@3")
    strata = sorted({q.stratum or "none" for q in gate})
    for name, ranker in rows.items():

        def search(query, k, repos, ranker=ranker):
            scores = ranker(query)
            return [
                score.Hit(keys[i][0], keys[i][1], float(scores[i]))
                for i in score.top(scores, k)
                if np.isfinite(scores[i])
            ]

        overall = score.evaluate_queries(gate, search, metrics).metrics
        per = {
            s: score.evaluate_queries([q for q in gate if (q.stratum or "none") == s], search, ("ndcg@10",)).metrics[
                "ndcg@10"
            ]
            for s in strata
        }
        print(
            f"{name:11s} "
            + " ".join(f"{m} {overall[m]:.3f}" for m in metrics)
            + " | "
            + " ".join(f"{s} {v:.3f}" for s, v in per.items())
        )


if __name__ == "__main__":
    main()

"""Phase 5 lever (2026-10-30): a router that sends BM25 only the queries that need it.

The rule is fixed before looking at any result: a query is "identifier-bearing" when it holds camelCase, snake_case,
a dotted name, `::`, `(`, a backtick or a file extension; those get CC fusion (dense + BM25), the rest dense alone.
Scored on the gate with the merged judge labels, overall and per stratum, against dense alone and CC for all.
Run from the engine root: `uv run --no-sync python bakeoff/router.py [arm]` (default granite-r2).
Result (2026-10-30): rejected; it lowers Recall@20 and nDCG@10 for both candidate embedders (m1-bake-off.md, Phase 5).
"""

import json
import re
import sys
from pathlib import Path

import numpy as np
import score

ROOT = Path(__file__).resolve().parents[1]

IDENTIFIER = re.compile(r"[a-z][A-Z]|\w_\w|\w\.\w|::|\(|`|\.(py|ts|js|rs|go|toml|json|ya?ml|md)\b")


def identifier_bearing(query: str) -> bool:
    return bool(IDENTIFIER.search(query))


def search_with(ranker, keys):
    def search(query, k, repos):
        scores = ranker(query)
        return [
            score.Hit(keys[i][0], keys[i][1], float(scores[i])) for i in score.top(scores, k) if np.isfinite(scores[i])
        ]

    return search


def main() -> None:
    qrels = ROOT / "data" / "bakeoff" / "judge" / "qrels.json"
    gate, labels = score.gate_queries(qrels)
    path = ROOT / "data" / "bakeoff" / "export" / "chunks.jsonl"
    chunks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    keys = [(c["repo"], c["path"]) for c in chunks]
    lexical = score.BM25([c["embed_text"] for c in chunks])
    arm = sys.argv[1] if len(sys.argv) > 1 else "granite-r2"
    dense, _ = score.dense_ranker(ROOT / "data" / "bakeoff" / "vectors" / arm, len(chunks), score.sha256(path))
    cc = score.convex(dense, lexical)
    router = lambda q: cc(q) if identifier_bearing(q) else dense(q)  # noqa: E731
    rows = {"dense": dense, "cc (ships)": cc, "router": router}
    metrics = ("recall@20", "ndcg@10", "mrr", "hit_rate@3")
    bearing = sum(identifier_bearing(q.query) for q in gate)
    print(f"arm {arm} · labels: {labels} · {len(gate)} gate queries · identifier-bearing: {bearing}")
    strata = sorted({q.stratum or "none" for q in gate})
    for name, ranker in rows.items():
        search = search_with(ranker, keys)
        overall = score.evaluate_queries(gate, search, metrics).metrics
        per = {
            s: score.evaluate_queries([q for q in gate if (q.stratum or "none") == s], search, ("ndcg@10",)).metrics[
                "ndcg@10"
            ]
            for s in strata
        }
        print(
            f"{name:12s} "
            + " ".join(f"{m} {overall[m]:.3f}" for m in metrics)
            + " | "
            + " ".join(f"{s} {v:.3f}" for s, v in per.items())
        )
    by_stratum = {}
    for q in gate:
        by_stratum.setdefault(q.stratum or "none", [0, 0])
        by_stratum[q.stratum or "none"][0] += 1
        by_stratum[q.stratum or "none"][1] += identifier_bearing(q.query)
    print("identifier-bearing share per stratum:", {s: f"{b}/{n}" for s, (n, b) in sorted(by_stratum.items())})


if __name__ == "__main__":
    main()

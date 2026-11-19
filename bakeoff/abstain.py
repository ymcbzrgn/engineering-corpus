"""Calibrates the no_strong_match threshold on the training set and reports it once on the gate.

Usage: uv run --no-sync python -I bakeoff/abstain.py ARM [--max-false 0.05] [--vectors DIR] [--out DIR]
The signal is a query's best cosine similarity in the dense list, which separated answerable from no-answer queries
best in Phase 3 (abstention AUC 0.95 for granite-r2). The threshold is the highest one that flags at most --max-false
of the answerable training queries: telling an agent "no strong match" for a query the corpus can answer costs more
than returning weak hits it can judge itself. The gate's queries never set it.
"""

import argparse
import json
import sys
import tomllib
from pathlib import Path
from typing import Any

import numpy as np

from engineering_corpus.evaluate import abstention_auc, load_queries

HERE = Path(__file__).resolve().parent
# python -I leaves the script's own directory off sys.path; score.py sits next to this file.
sys.path.insert(0, str(HERE))
from score import GATE, NOANSWER, ROOT, dense_ranker, sha256  # noqa: E402

TRAIN = ROOT / "eval" / "bakeoff_train.toml"
TRAIN_NOANSWER = ROOT / "eval" / "bakeoff_train_noanswer.toml"


def no_answer_queries(path: Path) -> list[str]:
    return [q["query"] for q in tomllib.loads(path.read_text(encoding="utf-8"))["queries"]]


def flagged(scores: list[float], threshold: float) -> float:
    return round(sum(s < threshold for s in scores) / len(scores), 4)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("arm")
    parser.add_argument("--max-false", type=float, default=0.05, help="share of answerable training queries flagged")
    parser.add_argument("--export", type=Path, default=ROOT / "data" / "bakeoff" / "export")
    parser.add_argument("--vectors", type=Path, default=ROOT / "data" / "bakeoff" / "vectors")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "bakeoff" / "abstain")
    args = parser.parse_args()
    if not 0 <= args.max_false < 1:
        parser.error("--max-false must be at least 0 and below 1")

    path = args.export / "chunks.jsonl"
    n_chunks = sum(1 for _ in path.open(encoding="utf-8"))
    labelled = (GATE, TRAIN, TRAIN_NOANSWER)
    dense, _ = dense_ranker(args.vectors / args.arm, n_chunks, sha256(path), labelled)

    def best(texts: list[str]) -> list[float]:
        return [float(dense(text).max()) for text in texts]

    train_yes = best([q.query for q in load_queries(TRAIN)])
    train_no = best(no_answer_queries(TRAIN_NOANSWER))
    gate_yes = best([q.query for q in load_queries(GATE)])
    gate_no = best(no_answer_queries(NOANSWER))
    # Flag below the threshold; the max_false quantile of the answerable scores keeps that share flagged at most.
    threshold = float(np.quantile(train_yes, args.max_false, method="lower"))
    report: dict[str, Any] = {
        "arm": args.arm,
        "signal": "best dense cosine",
        "max_false": args.max_false,
        "threshold": round(threshold, 4),
        "train": {
            "answerable": len(train_yes),
            "no_answer": len(train_no),
            "auc": round(abstention_auc(train_yes, train_no), 4),
            "answerable_flagged": flagged(train_yes, threshold),
            "no_answer_flagged": flagged(train_no, threshold),
        },
        "gate": {
            "answerable": len(gate_yes),
            "no_answer": len(gate_no),
            "auc": round(abstention_auc(gate_yes, gate_no), 4),
            "answerable_flagged": flagged(gate_yes, threshold),
            "no_answer_flagged": flagged(gate_no, threshold),
        },
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{args.arm}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

"""Cross-validated weights for a linear ranker over dense, BM25 and reranker scores plus file-role offsets.

Usage: uv run --no-sync python -I bakeoff/tune.py ARM --qrels FILE [--rerank FILE] [--folds 5 | --fit-on FILE]
Each query's candidates are the union of the dense and BM25 top FUSION_DEPTH chunks (plus any reranked ones). Each
score is min-max normalised over its own top list, as score.py's convex combination does, and a chunk's score is
  alpha * dense + (1 - alpha) * bm25 + beta * reranker + the offset of its file's role,
with the test and docs offsets dropped when the query asks for tests or docs. Weights are picked on the training folds
only and scored on the held-out fold, so the gate is never tuned on (bake-off plan, Phase 5). As the eval gate
does, the pick maximises nDCG@10 among the weights that keep the training folds' Recall@20. The baseline is
score.py's convex combination (alpha 0.5, no reranker, no offsets). A paired bootstrap over the gate queries gives
a 95% interval for the held-out change. The output keeps the best weights' top files per query, as score.py's runs
do, so `judge.py pool` can add them to the judge pool.
With --fit-on eval/bakeoff_train.toml, the weights are picked on those queries instead, and the gate is scored
once with them.
"""

import argparse
import itertools
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from engineering_corpus.evaluate import CHUNKS_PER_QUERY, SECOND_CHUNK_WEIGHT, SeedQuery
from engineering_corpus.roles import kind_of

HERE = Path(__file__).resolve().parent
# python -I leaves the script's own directory off sys.path; score.py sits next to this file.
sys.path.insert(0, str(HERE))
from score import BM25, FUSION_DEPTH, GATE, POOL_DEPTH, ROOT, dense_ranker, gate_queries, sha256, terms, top  # noqa: E402

ALPHAS = (0.5, 0.3, 0.4, 0.6, 0.7)
BETAS = (0.0, 0.25, 0.5, 1.0, 2.0)
TEST_OFFSETS = (0.0, -0.05, -0.1, -0.2, -0.3)
DOCS_OFFSETS = (0.0, -0.05, -0.1, -0.2, -0.3)
OTHER_OFFSETS = (0.0, -0.1)
# A query with one of these words asks for tests or docs, so their offset does not apply to it.
TEST_WORDS = frozenset({"test", "tests", "testing", "spec", "specs", "fixture", "fixtures", "mock", "mocks"})
DOCS_WORDS = frozenset({"doc", "docs", "documentation", "readme", "guide", "tutorial", "changelog"})
ROLES = ("implementation", "test", "docs", "other")
BOOTSTRAP = 10_000
SEED = 20261029


@dataclass(frozen=True, slots=True)
class Config:
    alpha: float
    beta: float
    test: float
    docs: float
    other: float


@dataclass(slots=True)
class Candidates:
    chunks: np.ndarray  # chunk ids
    features: np.ndarray  # (n, 3): dense, bm25, reranker; each min-max normalised, 0 outside its top list
    roles: np.ndarray  # index into ROLES
    files: np.ndarray  # file ids
    relevant: frozenset[int]
    judged: frozenset[int]  # the relevant files plus every file the judges graded for this query
    asks_tests: bool
    asks_docs: bool


def normalised(scores: np.ndarray) -> dict[int, float]:
    best = top(scores, FUSION_DEPTH)
    low, high = scores[best].min(), scores[best].max()
    if high <= low:
        return {}
    return {int(i): float((scores[i] - low) / (high - low)) for i in best}


def role_index(path: str) -> int:
    kind = kind_of(path)
    return ROLES.index(kind) if kind in ROLES else ROLES.index("other")


def chunk_scores(cands: Candidates, config: Config) -> np.ndarray:
    offsets = np.array(
        [0.0, 0.0 if cands.asks_tests else config.test, 0.0 if cands.asks_docs else config.docs, config.other]
    )
    weights = np.array([config.alpha, 1 - config.alpha, config.beta])
    return cands.features @ weights + offsets[cands.roles]


def ranking(cands: Candidates, config: Config) -> np.ndarray:
    """Positions of the query's best CHUNKS_PER_QUERY candidates under `config`, best first."""
    return np.lexsort((cands.chunks, -chunk_scores(cands, config)))[:CHUNKS_PER_QUERY]


def file_order(cands: Candidates, config: Config, second_weight: float) -> list[int]:
    """The query's files, best first: each file's best chunk plus `second_weight` times its second, over the best
    CHUNKS_PER_QUERY chunks. With 0 a file ranks by its best chunk alone (the order of first appearance); the engine
    uses SECOND_CHUNK_WEIGHT (`evaluate.file_score`). Ties keep the order of first appearance."""
    scores = chunk_scores(cands, config)
    per_file: dict[int, list[float]] = {}
    for position in ranking(cands, config):
        per_file.setdefault(int(cands.files[position]), []).append(float(scores[position]))
    combined = {f: v[0] + (second_weight * v[1] if len(v) > 1 else 0.0) for f, v in per_file.items()}
    return sorted(combined, key=lambda f: -combined[f])


def pooled_files(cands: Candidates, config: Config, docs: list[str], second_weight: float = 0.0) -> list[list[Any]]:
    """The first POOL_DEPTH files with each one's best chunk, in score.py's `top_files` form."""
    best: dict[int, int] = {}
    for position in ranking(cands, config):
        best.setdefault(int(cands.files[position]), int(cands.chunks[position]))
    return [[docs[f], best[f]] for f in file_order(cands, config, second_weight)[:POOL_DEPTH]]


def query_metrics(cands: Candidates, config: Config, second_weight: float = 0.0) -> tuple[float, float, float, float]:
    """nDCG@10, Recall@20 and hit rate@3 of one query's file ranking, as `corpus eval` computes them, and the share
    of its top 10 files that were judged: an unjudged file counts as not relevant, so a low share means the metrics
    undercount."""
    ranked = file_order(cands, config, second_weight)
    gains = [1.0 if f in cands.relevant else 0.0 for f in ranked[:20]]
    dcg = sum(g / math.log2(i + 2) for i, g in enumerate(gains[:10]))
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(cands.relevant), 10)))
    judged = sum(1 for f in ranked[:10] if f in cands.judged) / min(10, len(ranked))
    return dcg / ideal, sum(gains) / len(cands.relevant), float(any(gains[:3])), judged


def pick(metrics: np.ndarray) -> int:
    """The config with the best mean nDCG@10 among those whose mean Recall@20 is at least the baseline's (row 0)."""
    means = metrics.mean(axis=1)
    allowed = means[:, 1] >= means[0, 1] - 1e-9
    return int(np.argmax(np.where(allowed, means[:, 0], -np.inf)))


def folds_by_stratum(strata: list[str], n_folds: int, rng: np.random.Generator) -> np.ndarray:
    """A fold number per query, dealing each stratum's shuffled queries round-robin."""
    fold = np.zeros(len(strata), dtype=int)
    for stratum in sorted(set(strata)):
        members = [i for i, s in enumerate(strata) if s == stratum]
        for position, i in enumerate(rng.permutation(members)):
            fold[i] = position % n_folds
    return fold


def interval(diffs: np.ndarray, rng: np.random.Generator) -> list[float]:
    means = diffs[rng.integers(0, len(diffs), size=(BOOTSTRAP, len(diffs)))].mean(axis=1)
    return [round(float(np.percentile(means, 2.5)), 4), round(float(np.percentile(means, 97.5)), 4)]


def by_stratum(
    strata: list[str], baseline: np.ndarray, held_out: np.ndarray, rng: np.random.Generator
) -> dict[str, Any]:
    """Each stratum's own mean nDCG@10 and Recall@20 before and after, and the 95% interval of the held-out gain over
    that stratum's queries alone (a small stratum has a wide one). `baseline` and `held_out` are (queries, 4)."""
    out: dict[str, Any] = {}
    for stratum in sorted(set(strata)):
        rows = np.array([i for i, s in enumerate(strata) if s == stratum])
        out[stratum] = {"queries": len(rows)}
        for column, name in ((0, "ndcg@10"), (1, "recall@20")):
            gain = held_out[rows, column] - baseline[rows, column]
            out[stratum][name] = {
                "baseline": round(float(baseline[rows, column].mean()), 4),
                "held_out": round(float(held_out[rows, column].mean()), 4),
                "gain": round(float(gain.mean()), 4),
                "gain_95ci": interval(gain, rng),
            }
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("arm")
    parser.add_argument("--qrels", type=Path, required=True, help="judge.py qrels.json")
    parser.add_argument("--rerank", type=Path, help="a rerank.py output over this arm's candidates")
    parser.add_argument("--folds", type=int, default=5)
    parser.add_argument("--seed", type=int, default=SEED, help="deals the folds and draws the bootstrap")
    parser.add_argument(
        "--file-score",
        choices=["best", "best+second"],
        default="best",
        help="rank a file by its best chunk (the first runs) or by the engine's best + 0.2 x second chunk",
    )
    parser.add_argument("--fit-on", type=Path, help="pick the weights on these labelled queries, then score the gate")
    parser.add_argument("--export", type=Path, default=ROOT / "data" / "bakeoff" / "export")
    parser.add_argument("--vectors", type=Path, default=ROOT / "data" / "bakeoff" / "vectors")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "bakeoff" / "tune")
    args = parser.parse_args()
    if args.folds < 2:
        parser.error("--folds must be at least 2")

    second = SECOND_CHUNK_WEIGHT if args.file_score == "best+second" else 0.0
    gate, labels = gate_queries(args.qrels)
    fit = gate_queries(args.qrels, args.fit_on)[0] if args.fit_on else []
    graded: dict[str, dict[str, int]] = json.loads(args.qrels.read_text(encoding="utf-8"))
    path = args.export / "chunks.jsonl"
    chunks = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    labelled = (GATE, args.fit_on) if args.fit_on else (GATE,)
    dense, _ = dense_ranker(args.vectors / args.arm, len(chunks), sha256(path), labelled)
    lexical = BM25([c["embed_text"] for c in chunks])
    reranked: dict[str, dict[int, float]] = {}
    if args.rerank:
        report = json.loads(args.rerank.read_text(encoding="utf-8"))
        if report["candidates"] != f"{args.arm}+bm25-union":
            sys.exit(f"{args.rerank.name} reranks {report['candidates']}, not {args.arm}+bm25-union")
        for qid, pairs in report["scores"].items():
            scores = np.array([s for _, s in pairs], dtype=np.float32)
            low, high = scores.min(), scores.max()
            reranked[qid] = {int(i): float((s - low) / (high - low)) if high > low else 0.0 for i, s in pairs}
    file_ids: dict[str, int] = {}
    doc_of = [file_ids.setdefault(f"{c['repo']}/{c['path']}", len(file_ids)) for c in chunks]
    roles_of = [role_index(c["path"]) for c in chunks]

    def candidates(labelled: list[SeedQuery]) -> list[Candidates]:
        out = []
        for q in labelled:
            if args.rerank and q.id not in reranked:
                sys.exit(f"{args.rerank.name} has no scores for {q.id}; rerank that query set's candidates first")
            d, lx, r = normalised(dense(q.query)), normalised(lexical(q.query)), reranked.get(q.id, {})
            ids = np.array(sorted({*d, *lx, *r}))
            words = set(terms(q.query))
            out.append(
                Candidates(
                    chunks=ids,
                    features=np.array([[d.get(i, 0.0), lx.get(i, 0.0), r.get(i, 0.0)] for i in ids.tolist()]),
                    roles=np.array([roles_of[i] for i in ids.tolist()]),
                    files=np.array([doc_of[i] for i in ids.tolist()]),
                    relevant=frozenset(file_ids[f] for f in q.relevant if f in file_ids),
                    judged=frozenset(file_ids[f] for f in {*q.relevant, *graded.get(q.id, {})} if f in file_ids),
                    asks_tests=bool(words & TEST_WORDS),
                    asks_docs=bool(words & DOCS_WORDS),
                )
            )
        missing = [q.id for q, c in zip(labelled, out, strict=True) if len(c.relevant) != len(q.relevant)]
        if missing:
            sys.exit(f"relevant files missing from the export for {', '.join(missing)}")
        return out

    queries = candidates(gate)
    betas = BETAS if args.rerank else (0.0,)
    grid = [Config(*values) for values in itertools.product(ALPHAS, betas, TEST_OFFSETS, DOCS_OFFSETS, OTHER_OFFSETS)]
    # grid[0] is the baseline: ALPHAS and every offset list start with it.
    metrics = np.array(
        [[query_metrics(c, config, second) for c in queries] for config in grid]
    )  # (configs, queries, 4)
    names = ("ndcg@10", "recall@20", "hit_rate@3", "judged@10")
    docs = list(file_ids)
    args.out.mkdir(parents=True, exist_ok=True)
    name = f"{args.arm}+{args.rerank.stem.split('@')[0]}" if args.rerank else args.arm
    if args.fit_on:
        fitted = candidates(fit)
        fit_metrics = np.array([[query_metrics(c, config, second) for c in fitted] for config in grid])
        best = pick(fit_metrics)
        rng = np.random.default_rng(args.seed)
        result: dict[str, Any] = {
            "arm": args.arm,
            "export": args.export.name,
            "rerank": args.rerank.name if args.rerank else None,
            "file_score": args.file_score,
            "labels": labels,
            "fit_on": args.fit_on.name,
            "fit_queries": len(fit),
            "gate_queries": len(gate),
            "grid_size": len(grid),
            "chosen": asdict(grid[best]),
            "fit": {
                which: {n: round(float(fit_metrics[row, :, i].mean()), 4) for i, n in enumerate(names)}
                for which, row in (("baseline", 0), ("chosen", best))
            },
            "gate": {
                which: {n: round(float(metrics[row, :, i].mean()), 4) for i, n in enumerate(names)}
                for which, row in (("baseline", 0), ("chosen", best))
            },
            "gate_gain_95ci": {
                n: interval(metrics[best, :, i] - metrics[0, :, i], rng) for i, n in enumerate(names[:3])
            },
            "top_files": {
                q.id: pooled_files(c, grid[best], docs, second)
                for q, c in [*zip(gate, queries, strict=True), *zip(fit, fitted, strict=True)]
            },
        }
        (args.out / f"{name}-fit.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in result.items() if k != "top_files"}, indent=2))
        return

    rng = np.random.default_rng(args.seed)
    fold = folds_by_stratum([q.stratum or "none" for q in gate], args.folds, rng)
    held_out = np.zeros((len(gate), 4))
    chosen = []
    for k in range(args.folds):
        train, test = fold != k, fold == k
        best = pick(metrics[:, train])
        held_out[test] = metrics[best, test]
        chosen.append(grid[best])
    baseline = metrics[0]
    in_sample = pick(metrics)
    result = {
        "arm": args.arm,
        "export": args.export.name,
        "rerank": args.rerank.name if args.rerank else None,
        "file_score": args.file_score,
        "labels": labels,
        "queries": len(gate),
        "folds": args.folds,
        "seed": args.seed,
        "grid_size": len(grid),
        "baseline": {n: round(float(baseline[:, i].mean()), 4) for i, n in enumerate(names)},
        "held_out": {n: round(float(held_out[:, i].mean()), 4) for i, n in enumerate(names)},
        "held_out_gain_95ci": {n: interval(held_out[:, i] - baseline[:, i], rng) for i, n in enumerate(names[:3])},
        "per_stratum": by_stratum([q.stratum or "none" for q in gate], baseline, held_out, rng),
        "chosen_per_fold": [asdict(c) for c in chosen],
        "in_sample_best": {
            "config": asdict(grid[in_sample]),
            **{n: round(float(metrics[in_sample, :, i].mean()), 4) for i, n in enumerate(names)},
        },
        "top_files": {q.id: pooled_files(c, grid[in_sample], docs, second) for q, c in zip(gate, queries, strict=True)},
    }
    (args.out / f"{name}.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "top_files"}, indent=2))


if __name__ == "__main__":
    main()

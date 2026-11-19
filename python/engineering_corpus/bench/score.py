"""Benchmark scoring: each tool's ranked files scored with ranx at file level, as `corpus eval` scores ours.

Relevant means what the bake-off's judged numbers mean (`bakeoff/score.py` `gate_queries`): the proof files plus
every file a judge graded 2 or 3 (Sonnet's grade, Haiku's where only Haiku graded a pair, for the bake-off's pairs:
no Opus round; one judge, Sonnet, for the benchmark's new ones). A file a tool returns that
nobody has judged is not wrong but unknown; `unjudged_share` counts those, and they are judged before any number is
published (the pool).

Every number ranx gives is held to a plain computation of the same metric (`reference_scores`): a difference raises
ScoreMismatch instead of reaching a report (2026-11-12: one run gave Recall@20 0.047 for rankings that score 0.25).
"""

import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence

from engineering_corpus.evaluate import METRICS, SeedQuery

# Judged grade from which a file counts as relevant (0-3 scale).
RELEVANT_GRADE = 2
# Stands in for an empty answer, so a query with no hits scores zero instead of breaking ranx.
_NO_HITS = "<no hits>"
# How far ranx's number may sit from the plain computation of the same metric before the run stops.
TOLERANCE = 1e-9
_AT = re.compile(r"(recall|ndcg)@([1-9][0-9]*)")


class ScoreMismatch(ValueError):
    """ranx and the plain computation of the same metric disagree: a scoring fault, so the number is not trusted."""


def labels(
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    scope: Callable[[SeedQuery], Collection[str]] | None = None,
) -> dict[str, set[str]]:
    """Each query's relevant files: its proofs (`relevant` in the gate) plus the files judged 2 or 3. With `scope`,
    judged files outside the repos it names for a query are left out: no tool asked only those repos can find them."""

    def wanted(q: SeedQuery, doc: str) -> bool:
        return scope is None or "/".join(doc.split("/")[:3]) in scope(q)

    return {
        q.id: {*q.relevant, *(f for f, g in judged.get(q.id, {}).items() if g >= RELEVANT_GRADE and wanted(q, f))}
        for q in queries
    }


def _ranked(files: Sequence[str]) -> dict[str, float]:
    """A ranked list as a ranx run: each file once, at its first rank, the first highest."""
    unique = list(dict.fromkeys(files))
    return {doc: float(len(unique) - i) for i, doc in enumerate(unique)} or {_NO_HITS: 0.0}


def reference_scores(
    rankings: Mapping[str, Sequence[str]], relevant: Mapping[str, set[str]], metrics: Sequence[str]
) -> dict[str, float]:
    """`recall@k`, `ndcg@k` and `mrr` in plain Python, as the textbooks define them for binary relevance: a file counts
    once at its first rank, nDCG discounts by log2(rank + 1) against the ideal list, and each metric is the mean over
    the queries in `rankings`. The check `score` holds ranx to; a metric it does not define is refused."""
    parsed: list[tuple[str, str, int]] = []
    for metric in metrics:
        if metric == "mrr":
            parsed.append((metric, "mrr", 0))
        elif match := _AT.fullmatch(metric):
            parsed.append((metric, match.group(1), int(match.group(2))))
        else:
            raise ValueError(f"no reference for metric {metric!r}")
    totals = dict.fromkeys(metrics, 0.0)
    for qid, files in rankings.items():
        ranked = list(dict.fromkeys(files))
        wanted = relevant[qid]
        for metric, kind, k in parsed:
            if kind == "recall":
                totals[metric] += len(set(ranked[:k]) & wanted) / len(wanted)
            elif kind == "ndcg":
                gain = sum(1 / math.log2(rank + 1) for rank, f in enumerate(ranked[:k], start=1) if f in wanted)
                ideal = sum(1 / math.log2(rank + 1) for rank in range(1, min(len(wanted), k) + 1))
                totals[metric] += gain / ideal
            else:
                first = next((rank for rank, f in enumerate(ranked, start=1) if f in wanted), None)
                totals[metric] += 1 / first if first else 0.0
    return {metric: totals[metric] / len(rankings) for metric in metrics}


def score(
    rankings: Mapping[str, Sequence[str]], relevant: Mapping[str, set[str]], metrics: Sequence[str] = METRICS
) -> dict[str, float]:
    """Mean metrics over the queries in `rankings`, each of which must have labels. Every number ranx gives is held to
    the plain computation of the same metric (`reference_scores`): a difference stops the run with ScoreMismatch."""
    # ranx pulls in numba, which is slow to import, so it loads only when scores are computed.
    from ranx import Qrels, Run, evaluate  # type: ignore[import-untyped]  # ranx ships no type information

    if not rankings:
        raise ValueError("nothing to score")
    unknown = sorted(qid for qid in rankings if not relevant.get(qid))
    if unknown:
        raise ValueError(f"no labels for {unknown}")
    # Always wrap both sides: raw dicts are paired by insertion order (ranx issue #84).
    qrels = Qrels({qid: dict.fromkeys(relevant[qid], 1) for qid in rankings}, name="labels")
    run = Run({qid: _ranked(files) for qid, files in rankings.items()}, name="tool")
    scores = evaluate(qrels, run, list(metrics))
    # ranx returns a bare float when only one metric is asked for.
    by_metric = scores if isinstance(scores, dict) else {metrics[0]: scores}
    result = {m: float(by_metric[m]) for m in metrics}
    expected = reference_scores(rankings, relevant, metrics)
    for metric in metrics:
        if abs(result[metric] - expected[metric]) > TOLERANCE:
            raise ScoreMismatch(
                f"{metric}: ranx gives {result[metric]:.6f} but the plain computation gives {expected[metric]:.6f}; "
                "a scoring fault, so this run's numbers are not trusted (score it again, and report it if it repeats)"
            )
    return result


def unjudged_share(
    rankings: Mapping[str, Sequence[str]],
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    k: int = 10,
) -> float:
    """The share of top-`k` files, over all queries, that carry neither a grade nor a proof."""
    proofs = {q.id: set(q.relevant) for q in queries}
    top = [(qid, doc) for qid, files in rankings.items() for doc in list(dict.fromkeys(files))[:k]]
    if not top:
        return 0.0
    unknown = sum(1 for qid, doc in top if doc not in judged.get(qid, {}) and doc not in proofs.get(qid, set()))
    return unknown / len(top)

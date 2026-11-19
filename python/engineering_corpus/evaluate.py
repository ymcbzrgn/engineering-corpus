"""Retrieval eval: run the seed queries and score the ranked files with ranx (recall@20, ndcg@10, mrr)."""

import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

METRICS = ("recall@20", "ndcg@10", "mrr")
# Chunks fetched per query, by the eval and by corpus_search alike; they collapse to fewer distinct files, which are
# then ranked. Fewer lose files: on the bake-off gate 20 chunks hold under 5 files for 9 of 133 queries, with Recall@20
# 0.762 against 0.893, and at 50 deep search lost 2 of the CI gate's 100 labels. no_strong_match also needs the best
# cosine among them, whatever a reranker did to its rank.
CHUNKS_PER_QUERY = 100
# A second good chunk is evidence for its file.
SECOND_CHUNK_WEIGHT = 0.2
# Stands in for an empty result, so a query with no hits scores zero instead of breaking the run.
_NO_HITS = "<no hits>"


class EvalError(ValueError):
    """Invalid seed query file; the message names the problem."""


@dataclass(frozen=True, slots=True)
class SeedQuery:
    id: str
    query: str
    relevant: tuple[str, ...]
    # The query family that metrics are split by (eval/bakeoff_gate.toml); the seed set has none.
    stratum: str | None = None
    # The files read and proved by hand, when `relevant` also holds judged ones (eval/ci_queries.toml).
    proof: tuple[str, ...] = ()


_REQUIRED_KEYS = frozenset({"id", "query", "relevant"})
_OPTIONAL_KEYS = frozenset({"stratum", "proof"})


class ChunkHit(Protocol):
    @property
    def repo(self) -> str: ...
    @property
    def path(self) -> str: ...
    @property
    def score(self) -> float: ...


SearchFn = Callable[[str, int, list[str] | None], Sequence[ChunkHit]]


@dataclass(frozen=True, slots=True)
class EvalReport:
    metrics: dict[str, float]
    # Query id -> 1-based rank of the first relevant file, or None when no relevant file was retrieved.
    first_relevant_rank: dict[str, int | None]
    # The same metrics over the proofs alone, for information: None when no query carries one.
    proof_metrics: dict[str, float] | None = None


def load_queries(path: Path) -> list[SeedQuery]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise EvalError(f"{path}: {exc}") from exc
    raw = data.get("queries")
    if set(data) != {"queries"} or not isinstance(raw, list) or not raw:
        raise EvalError(f"{path}: expected a non-empty [[queries]] array and nothing else")
    queries: list[SeedQuery] = []
    for i, entry in enumerate(raw, start=1):
        where = f"{path}: queries[{i}]"
        if not isinstance(entry, dict) or not _REQUIRED_KEYS <= set(entry) <= _REQUIRED_KEYS | _OPTIONAL_KEYS:
            raise EvalError(f"{where}: needs id, query and relevant, and optionally stratum and proof")
        qid, text, relevant, stratum = entry["id"], entry["query"], entry["relevant"], entry.get("stratum")
        if not isinstance(qid, str) or not qid or not isinstance(text, str) or not text.strip():
            raise EvalError(f"{where}: id and query must be non-empty strings")
        if not isinstance(relevant, list) or not relevant or not all(isinstance(d, str) and d for d in relevant):
            raise EvalError(f"{where}: relevant must be a non-empty list of file ids")
        if stratum is not None and (not isinstance(stratum, str) or not stratum.strip()):
            raise EvalError(f"{where}: stratum must be a non-empty string")
        proof = entry.get("proof", [])
        if not isinstance(proof, list) or not all(isinstance(d, str) and d for d in proof):
            raise EvalError(f"{where}: proof must be a list of file ids")
        queries.append(SeedQuery(qid, text, tuple(relevant), stratum, tuple(proof)))
    ids = [q.id for q in queries]
    if len(set(ids)) != len(ids):
        raise EvalError(f"{path}: duplicate query ids")
    return queries


def file_score(scores: Sequence[float]) -> float:
    """A file's score from its chunks' scores, best first: its best chunk plus a share of the second."""
    return scores[0] + (SECOND_CHUNK_WEIGHT * scores[1] if len(scores) > 1 else 0.0)


def file_ranking(hits: Sequence[ChunkHit]) -> dict[str, float]:
    """Collapse chunk hits to files (`<repo>/<path>`), each with its `file_score`."""
    scores: dict[str, list[float]] = {}
    for hit in hits:
        scores.setdefault(f"{hit.repo}/{hit.path}", []).append(float(hit.score))
    return {doc: file_score(sorted(values, reverse=True)) for doc, values in scores.items()}


def abstention_auc(answerable: Sequence[float], unanswerable: Sequence[float]) -> float:
    """How well a threshold on the top hit's score separates answerable queries from no-answer ones.

    It is the chance that a random answerable query's top score beats a random no-answer query's, ties counting
    half: 1.0 means some threshold separates them perfectly, 0.5 means the score says nothing.
    """
    if not answerable or not unanswerable:
        raise ValueError("abstention_auc needs scores on both sides")
    wins = sum((a > u) + 0.5 * (a == u) for a in answerable for u in unanswerable)
    return wins / (len(answerable) * len(unanswerable))


def evaluate_queries(
    queries: Sequence[SeedQuery],
    search: SearchFn,
    metrics: Sequence[str] = METRICS,
) -> EvalReport:
    # ranx pulls in numba, which is slow to import, so it loads only when an eval runs.
    from ranx import Qrels, Run, evaluate  # type: ignore[import-untyped]  # ranx ships no type information

    rankings = {q.id: file_ranking(search(q.query, CHUNKS_PER_QUERY, None)) for q in queries}
    first_relevant: dict[str, int | None] = {}
    for q in queries:
        ordered = sorted(rankings[q.id], key=lambda doc: -rankings[q.id][doc])
        first_relevant[q.id] = next((i for i, doc in enumerate(ordered, start=1) if doc in q.relevant), None)

    def score(labels: dict[str, tuple[str, ...]]) -> dict[str, float]:
        # Always wrap both sides: raw dicts are paired by insertion order (ranx issue #84).
        qrels = Qrels({qid: dict.fromkeys(docs, 1) for qid, docs in labels.items()}, name="seed")
        run = Run({qid: rankings[qid] or {_NO_HITS: 0.0} for qid in labels}, name="slice")
        scores = evaluate(qrels, run, list(metrics))
        # ranx returns a bare float when only one metric is asked for.
        by_metric = scores if isinstance(scores, dict) else {metrics[0]: scores}
        return {m: float(by_metric[m]) for m in metrics}

    proofs = {q.id: q.proof for q in queries if q.proof}
    return EvalReport(
        metrics=score({q.id: q.relevant for q in queries}),
        first_relevant_rank=first_relevant,
        proof_metrics=score(proofs) if proofs else None,
    )

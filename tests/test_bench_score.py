"""Benchmark scoring: ranked file lists scored on the bake-off's labels, as `bakeoff/score.py` reads them
(the proofs plus every file the judges graded 2 or 3), with the share of hits nobody has judged yet."""

import math

import numpy as np
import pytest

from engineering_corpus.bench.score import ScoreMismatch, labels, reference_scores, score, unjudged_share
from engineering_corpus.evaluate import SeedQuery

SIGNER = "github.com/pallets/itsdangerous/src/itsdangerous/signer.py"
TIMED = "github.com/pallets/itsdangerous/src/itsdangerous/timed.py"
DOCS = "github.com/pallets/itsdangerous/docs/signer.rst"
TEST = "github.com/pallets/itsdangerous/tests/test_signer.py"
OTHER = "github.com/pallets/itsdangerous/src/itsdangerous/encoding.py"

QUERIES = [
    SeedQuery("sign", "sign a value with HMAC", (SIGNER,)),
    SeedQuery("max-age", "reject an expired signature", (TIMED,)),
]
JUDGED = {"sign": {DOCS: 3, TEST: 1, OTHER: 0}, "max-age": {SIGNER: 2}}


def test_labels_are_the_proofs_plus_files_judged_two_or_three() -> None:
    assert labels(QUERIES, JUDGED) == {"sign": {SIGNER, DOCS}, "max-age": {TIMED, SIGNER}}
    # Without judgments the proofs alone count.
    assert labels(QUERIES, {}) == {"sign": {SIGNER}, "max-age": {TIMED}}


def test_a_scope_leaves_out_judged_files_in_repos_not_asked() -> None:
    # Track A asks each query in its own repo, so a relevant file elsewhere is out of every tool's reach.
    elsewhere = "github.com/burntsushi/walkdir/src/lib.rs"
    judged = {"sign": {DOCS: 3, elsewhere: 3}, "max-age": {}}
    assert labels(QUERIES, judged, lambda q: ["github.com/pallets/itsdangerous"]) == {
        "sign": {SIGNER, DOCS},
        "max-age": {TIMED},
    }
    assert elsewhere in labels(QUERIES, judged)["sign"]


def test_a_perfect_ranking_scores_one_and_order_matters() -> None:
    relevant = labels(QUERIES, JUDGED)
    best = score({"sign": [SIGNER, DOCS], "max-age": [TIMED, SIGNER]}, relevant)
    assert best == pytest.approx({"recall@20": 1.0, "ndcg@10": 1.0, "mrr": 1.0})
    late = score({"sign": [OTHER, TEST, SIGNER, DOCS], "max-age": [OTHER, TIMED]}, relevant)
    assert late["recall@20"] == pytest.approx(0.75)
    assert late["mrr"] == pytest.approx((1 / 3 + 1 / 2) / 2)
    assert late["ndcg@10"] < 1.0


def test_a_file_repeated_in_a_list_counts_once_at_its_first_rank() -> None:
    relevant = labels(QUERIES, JUDGED)
    once = score({"sign": [OTHER, SIGNER], "max-age": [TIMED]}, relevant)
    repeated = score({"sign": [OTHER, OTHER, SIGNER, SIGNER], "max-age": [TIMED, TIMED]}, relevant)
    assert repeated == pytest.approx(once)


def test_an_empty_answer_scores_zero_and_unknown_queries_are_refused() -> None:
    relevant = labels(QUERIES, JUDGED)
    assert score({"sign": [], "max-age": []}, relevant) == pytest.approx({"recall@20": 0, "ndcg@10": 0, "mrr": 0})
    with pytest.raises(ValueError, match="no labels"):
        score({"elsewhere": [SIGNER]}, relevant)
    with pytest.raises(ValueError, match="nothing to score"):
        score({}, relevant)


def test_the_unjudged_share_counts_top_hits_with_neither_a_grade_nor_a_proof() -> None:
    # A competitor's file outside the judged pool is not wrong, only unknown: it must be judged before publishing.
    rankings = {"sign": [SIGNER, OTHER, "github.com/x/y/new.py", TEST], "max-age": ["github.com/x/y/z.py", TIMED]}
    share = unjudged_share(rankings, QUERIES, JUDGED, k=10)
    assert share == pytest.approx(2 / 6)
    assert unjudged_share({"sign": [], "max-age": []}, QUERIES, JUDGED, k=10) == 0.0


def test_the_reference_scores_are_the_textbook_ones_on_a_hand_computed_ranking() -> None:
    # Relevant a and b; ranking x, a, y, b: recall 1, MRR 1/2, nDCG@10 = (1/log2(3) + 1/log2(5)) / (1 + 1/log2(3)).
    got = reference_scores({"q": ["x", "a", "y", "b"]}, {"q": {"a", "b"}}, ["recall@20", "ndcg@10", "mrr"])
    assert got["recall@20"] == 1.0 and got["mrr"] == 0.5
    assert got["ndcg@10"] == pytest.approx((1 / math.log2(3) + 1 / math.log2(5)) / (1 + 1 / math.log2(3)))
    # A cutoff counts: b at rank 4 is outside the top 3; a file is counted once at its first rank.
    cut = reference_scores({"q": ["x", "a", "a", "y", "b"]}, {"q": {"a", "b"}}, ["recall@3", "ndcg@3", "mrr"])
    assert cut["recall@3"] == 0.5 and cut["mrr"] == 0.5
    assert cut["ndcg@3"] == pytest.approx((1 / math.log2(3)) / (1 + 1 / math.log2(3)))  # b is at rank 4, outside
    # The mean is over the queries, and an empty answer scores zero.
    two = reference_scores({"q": ["a"], "r": []}, {"q": {"a"}, "r": {"z"}}, ["recall@20", "mrr"])
    assert two == {"recall@20": 0.5, "mrr": 0.5}


def test_the_reference_refuses_a_metric_it_does_not_define() -> None:
    with pytest.raises(ValueError, match="no reference for metric 'precision@5'"):
        reference_scores({"q": ["a"]}, {"q": {"a"}}, ["precision@5"])
    with pytest.raises(ValueError, match="no reference for metric 'recall@0'"):
        reference_scores({"q": ["a"]}, {"q": {"a"}}, ["recall@0"])


def test_score_is_checked_against_the_reference_and_a_disagreement_stops_the_run(monkeypatch) -> None:
    """A transient wrong ranx result once gave Recall@20 0.047 for rankings that score 0.25 (2026-11-12): a number
    that differs from the plain computation must never reach a report."""
    import ranx

    relevant = labels(QUERIES, JUDGED)
    rankings = {"sign": [SIGNER, DOCS], "max-age": [OTHER, TIMED]}
    honest = ranx.evaluate

    def wrong(qrels, run, metrics, *args, **kwargs):
        values = honest(qrels, run, metrics, *args, **kwargs)
        return {**values, "recall@20": values["recall@20"] / 5} if isinstance(values, dict) else values / 5

    monkeypatch.setattr(ranx, "evaluate", wrong)
    with pytest.raises(ScoreMismatch, match=r"recall@20.*ranx"):
        score(rankings, relevant)
    with pytest.raises(ScoreMismatch):
        score(rankings, relevant, ["recall@20"])  # a single metric comes back bare from ranx
    monkeypatch.setattr(ranx, "evaluate", honest)
    assert score(rankings, relevant)["recall@20"] == pytest.approx(0.75)  # sign finds both, max-age one of two


def test_ranx_and_the_reference_agree_on_random_rankings_at_several_cutoffs() -> None:
    rng = np.random.default_rng(20261112)
    files = [f"github.com/a/b/f{i}.py" for i in range(40)]
    metrics = ["recall@20", "ndcg@10", "mrr", "recall@5", "ndcg@5", "recall@10"]

    def some(low: int, high: int) -> list[str]:
        return [files[i] for i in rng.permutation(len(files))[: int(rng.integers(low, high + 1))]]

    for _ in range(40):
        relevant = {f"q{i}": set(some(1, 8)) for i in range(int(rng.integers(1, 13)))}
        rankings = {q: [*some(0, 30), *some(3, 3)] for q in relevant}
        got = score(rankings, relevant, metrics)  # raises ScoreMismatch when ranx and the reference differ
        assert got == pytest.approx(reference_scores(rankings, relevant, metrics), abs=1e-9)

"""The learned-fusion tuner: the engine ranks files by their best chunk plus a share of their second
(`evaluate.file_score`), so the tuner must be able to rank the same way; otherwise its baseline is not the
first stage the engine ships and its gains cannot be compared with it."""

import importlib.util
from pathlib import Path

import numpy as np

from engineering_corpus.evaluate import SECOND_CHUNK_WEIGHT

SCRIPT = Path(__file__).resolve().parents[1] / "bakeoff" / "tune.py"
spec = importlib.util.spec_from_file_location("tune", SCRIPT)
assert spec and spec.loader
tune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tune)

# File 0 has two good chunks (0.80 and 0.79), file 1 one slightly better chunk (0.82), file 2 a weak one.
CANDIDATES = tune.Candidates(
    chunks=np.array([10, 11, 12, 13]),
    features=np.array([[0.80, 0.0, 0.0], [0.79, 0.0, 0.0], [0.82, 0.0, 0.0], [0.30, 0.0, 0.0]]),
    roles=np.array([0, 0, 0, 0]),
    files=np.array([0, 0, 1, 2]),
    relevant=frozenset({0}),
    judged=frozenset({0, 1, 2}),
    asks_tests=False,
    asks_docs=False,
)
DENSE_ONLY = tune.Config(alpha=1.0, beta=0.0, test=0.0, docs=0.0, other=0.0)


def test_by_default_a_file_ranks_by_its_best_chunk_alone() -> None:
    assert tune.file_order(CANDIDATES, DENSE_ONLY, 0.0) == [1, 0, 2]


def test_a_second_good_chunk_lifts_its_file_as_the_engine_does() -> None:
    # 0.80 + 0.2 * 0.79 = 0.958 beats 0.82: the same rule as `evaluate.file_score`.
    assert SECOND_CHUNK_WEIGHT == 0.2
    assert tune.file_order(CANDIDATES, DENSE_ONLY, SECOND_CHUNK_WEIGHT) == [0, 1, 2]


def test_the_metrics_follow_the_file_order_they_are_given() -> None:
    plain = tune.query_metrics(CANDIDATES, DENSE_ONLY, 0.0)
    boosted = tune.query_metrics(CANDIDATES, DENSE_ONLY, SECOND_CHUNK_WEIGHT)
    # The only relevant file is file 0: rank 2 gives nDCG 1/log2(3), rank 1 gives 1.
    assert abs(plain[0] - 1 / np.log2(3)) < 1e-9 and boosted[0] == 1.0
    assert plain[1] == boosted[1] == 1.0  # Recall@20 does not care about the order inside the top 20


def test_the_pooled_files_keep_the_same_order_and_the_best_chunk_of_each_file() -> None:
    docs = ["repo/a.py", "repo/b.py", "repo/c.py"]
    assert tune.pooled_files(CANDIDATES, DENSE_ONLY, docs, SECOND_CHUNK_WEIGHT) == [
        ["repo/a.py", 10],
        ["repo/b.py", 12],
        ["repo/c.py", 13],
    ]


def test_the_fold_seed_changes_the_assignment_but_every_stratum_stays_balanced() -> None:
    strata = ["a"] * 10 + ["b"] * 5
    first = tune.folds_by_stratum(strata, 5, np.random.default_rng(1))
    second = tune.folds_by_stratum(strata, 5, np.random.default_rng(2))
    assert not np.array_equal(first, second)
    for folds in (first, second):
        assert [int((folds[:10] == k).sum()) for k in range(5)] == [2] * 5
        assert [int((folds[10:] == k).sum()) for k in range(5)] == [1] * 5


def test_each_stratum_reports_its_own_gain_and_interval_over_its_own_queries() -> None:
    # Per query: nDCG@10, Recall@20, hit@3, judged@10.
    baseline = np.array([[0.5, 0.8, 1.0, 0.9], [0.6, 0.8, 1.0, 0.9], [0.7, 0.9, 1.0, 0.9]])
    held_out = np.array([[0.6, 0.8, 1.0, 0.9], [0.8, 0.9, 1.0, 0.9], [0.4, 0.9, 1.0, 0.9]])
    result = tune.by_stratum(["a", "a", "b"], baseline, held_out, np.random.default_rng(0))
    assert list(result) == ["a", "b"] and result["a"]["queries"] == 2 and result["b"]["queries"] == 1
    a = result["a"]["ndcg@10"]
    assert (a["baseline"], a["held_out"], round(a["gain"], 9)) == (0.55, 0.7, 0.15)
    assert a["gain_95ci"][0] <= a["gain"] <= a["gain_95ci"][1]
    assert round(result["b"]["ndcg@10"]["gain"], 9) == -0.3
    assert round(result["a"]["recall@20"]["gain"], 9) == 0.05

import math
from dataclasses import dataclass
from pathlib import Path

import pytest

from engineering_corpus.evaluate import (
    EvalError,
    SeedQuery,
    abstention_auc,
    evaluate_queries,
    file_ranking,
    load_queries,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SLICE_REPOS = ("github.com/sindresorhus/ky/", "github.com/pallets/itsdangerous/", "github.com/burntsushi/walkdir/")


@dataclass(frozen=True)
class Hit:
    repo: str
    path: str
    score: float


def _search(query: str, k: int, repos: list[str] | None) -> list[Hit]:
    if query == "sign":
        return [
            Hit("github.com/a/b", "signer.py", 0.9),
            Hit("github.com/a/b", "signer.py", 0.8),
            Hit("github.com/a/b", "x.py", 0.5),
        ]
    if query == "walk":
        return [Hit("github.com/c/d", "other.rs", 0.9), Hit("github.com/c/d", "lib.rs", 0.7)]
    return []


def test_two_query_fixture_gives_the_expected_metrics() -> None:
    queries = [
        SeedQuery("q1", "sign", ("github.com/a/b/signer.py",)),
        SeedQuery("q2", "walk", ("github.com/c/d/lib.rs",)),
    ]
    report = evaluate_queries(queries, _search)
    assert report.first_relevant_rank == {"q1": 1, "q2": 2}
    assert report.metrics["recall@20"] == pytest.approx(1.0)
    assert report.metrics["mrr"] == pytest.approx(0.75)
    assert report.metrics["ndcg@10"] == pytest.approx((1 + 1 / math.log2(3)) / 2)


@pytest.mark.parametrize(
    ("metrics", "expected"),
    [
        (("precision@3", "ndcg@5"), {"precision@3": 1 / 3, "ndcg@5": (1 + 1 / math.log2(3)) / 2}),
        (("mrr",), {"mrr": 0.75}),
    ],
)
def test_report_metrics_can_be_chosen(metrics: tuple[str, ...], expected: dict[str, float]) -> None:
    queries = [
        SeedQuery("q1", "sign", ("github.com/a/b/signer.py",)),
        SeedQuery("q2", "walk", ("github.com/c/d/lib.rs",)),
    ]
    assert evaluate_queries(queries, _search, metrics=metrics).metrics == pytest.approx(expected)


def test_abstention_auc_counts_the_pairs_where_the_answerable_query_scores_higher() -> None:
    assert abstention_auc([0.9, 0.8], [0.1, 0.2]) == 1.0
    assert abstention_auc([0.9, 0.3], [0.5]) == 0.5
    assert abstention_auc([0.5], [0.5]) == 0.5
    assert abstention_auc([0.2], [0.9]) == 0.0


def test_abstention_auc_needs_scores_on_both_sides() -> None:
    with pytest.raises(ValueError, match="both sides"):
        abstention_auc([], [0.1])


def test_a_query_without_hits_scores_zero() -> None:
    report = evaluate_queries([SeedQuery("q1", "nothing", ("github.com/a/b/x.py",))], _search)
    assert report.first_relevant_rank == {"q1": None}
    assert report.metrics == {"recall@20": 0.0, "ndcg@10": 0.0, "mrr": 0.0}


def test_chunks_collapse_to_files_scored_by_the_best_and_a_share_of_the_second() -> None:
    hits = [
        Hit("github.com/a/b", "signer.py", 0.5),
        Hit("github.com/a/b", "signer.py", 0.9),
        Hit("github.com/a/b", "signer.py", 0.1),
        Hit("github.com/a/b", "x.py", 0.4),
    ]
    assert file_ranking(hits) == pytest.approx({"github.com/a/b/signer.py": 1.0, "github.com/a/b/x.py": 0.4})


def test_the_committed_seed_queries_are_valid() -> None:
    queries = load_queries(REPO_ROOT / "eval" / "seed_queries.toml")
    assert len(queries) == 20
    for q in queries:
        assert all(doc.startswith(SLICE_REPOS) for doc in q.relevant), q.id


def test_the_committed_ci_queries_add_judged_labels_to_their_proofs() -> None:
    seeds = {q.id: q for q in load_queries(REPO_ROOT / "eval" / "seed_queries.toml")}
    queries = load_queries(REPO_ROOT / "eval" / "ci_queries.toml")
    assert [q.id for q in queries] == list(seeds)
    for q in queries:
        assert (q.query, q.proof) == (seeds[q.id].query, seeds[q.id].relevant)
        assert set(q.proof) < set(q.relevant) or set(q.proof) == set(q.relevant)
        assert all(doc.startswith(SLICE_REPOS) for doc in q.relevant), q.id
    assert sum(len(q.relevant) for q in queries) > sum(len(q.proof) for q in queries)


def test_proof_labels_are_scored_beside_the_gate_labels() -> None:
    both = ("github.com/a/b/signer.py", "github.com/a/b/x.py")
    report = evaluate_queries([SeedQuery("one", "sign", both, proof=both[1:])], _search, ("mrr",))
    # The gate's labels count the file ranked first; the proof names only the one after it.
    assert report.metrics == {"mrr": 1.0}
    assert report.proof_metrics == {"mrr": 0.5}


def test_queries_without_proof_labels_get_no_second_score() -> None:
    report = evaluate_queries([SeedQuery("one", "sign", ("github.com/a/b/x.py",))], _search, ("mrr",))
    assert report.proof_metrics is None


def test_the_committed_bakeoff_gate_covers_every_stratum() -> None:
    queries = load_queries(REPO_ROOT / "eval" / "bakeoff_gate.toml")
    assert len(queries) >= 100
    assert {q.stratum for q in queries} == {"how-to", "identifier", "cross-repo", "config-docs", "turkish"}


def test_a_stratum_is_optional_and_kept(tmp_path: Path) -> None:
    path = tmp_path / "q.toml"
    path.write_text(
        '[[queries]]\nid = "a"\nquery = "x"\nrelevant = ["r"]\nstratum = "turkish"\n'
        '[[queries]]\nid = "b"\nquery = "y"\nrelevant = ["r"]\n',
        encoding="utf-8",
    )
    assert [q.stratum for q in load_queries(path)] == ["turkish", None]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "queries = []\n",
        '[[queries]]\nid = "a"\nquery = "x"\n',
        '[[queries]]\nid = "a"\nquery = "x"\nrelevant = []\n',
        '[[queries]]\nid = "a"\nquery = " "\nrelevant = ["r"]\n',
        '[[queries]]\nid = "a"\nquery = "x"\nrelevant = ["r"]\n[[queries]]\nid = "a"\nquery = "y"\nrelevant = ["r"]\n',
        'extra = 1\n[[queries]]\nid = "a"\nquery = "x"\nrelevant = ["r"]\n',
        '[[queries]]\nid = "a"\nquery = "x"\nrelevant = ["r"]\nstratum = ""\n',
        '[[queries]]\nid = "a"\nquery = "x"\nrelevant = ["r"]\nstratum = 3\n',
    ],
)
def test_invalid_seed_files_are_rejected(tmp_path: Path, text: str) -> None:
    path = tmp_path / "q.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(EvalError):
        load_queries(path)

"""Scoring the corpus_compare judge round: the relevance grades against what our search and comparison
showed, and the replayed explore maps against the mechanism labels."""

import json
from pathlib import Path
from typing import Any

import pytest

from engineering_corpus.bench.compare_score import (
    GradeError,
    check_grades,
    core_grouping,
    load_grades,
    main,
    score_arms,
    score_explore,
)
from engineering_corpus.bench.explore_eval import load_labels
from engineering_corpus.bench.explore_round import Recorded

A = "github.com/o1/a"
B = "github.com/o2/b"
C = "github.com/o3/c"


def pair(pair_id: str, problem: str, doc: str) -> dict[str, Any]:
    return {"pair": pair_id, "query_id": problem, "file": doc, "rows": 1, "excerpts": []}


def write_runs(folder: Path, search: dict[str, list[str]], compare: dict[str, list[str]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for arm, top in (("search", search), ("compare", compare)):
        report = {
            "arm": f"compare-round:{arm}",
            "export": "x",
            "top_files": {p: [[d, i] for i, d in enumerate(ds)] for p, ds in top.items()},
        }
        (folder / f"compare-round-{arm}.json").write_text(json.dumps(report), encoding="utf-8")


PAIRS = [
    pair("p1", "q1", f"{A}/x.py"),
    pair("p2", "q1", f"{A}/y.py"),
    pair("p3", "q1", f"{B}/z.py"),
    pair("p4", "q1", f"{C}/w.py"),
]
GRADES = {"p1": 3, "p2": 0, "p3": 2, "p4": 3}


def test_a_search_arm_scores_precision_mean_grade_and_ndcg_against_the_pools_own_best(tmp_path: Path):
    # The search showed x(3), y(0), z(2); the comparison also showed w(3), so the best order is 3, 3, 2, 0.
    write_runs(tmp_path, {"q1": [f"{A}/x.py", f"{A}/y.py", f"{B}/z.py"]}, {"q1": [f"{A}/x.py", f"{C}/w.py"]})
    rows = score_arms(tmp_path, PAIRS, GRADES, depth=10)
    search = next(r for r in rows if r.arm == "search")
    assert (search.files, search.relevant) == (3, 2)
    assert search.precision == pytest.approx(2 / 3)
    assert search.mean_grade == pytest.approx(5 / 3)
    dcg = 3 + 0 / 1.5849625 + 2 / 2
    ideal = 3 + 3 / 1.5849625 + 2 / 2 + 0 / 2.3219281
    assert search.ndcg == pytest.approx(dcg / ideal)


def test_the_comparison_arm_is_read_for_its_representatives_and_has_no_ndcg(tmp_path: Path):
    write_runs(tmp_path, {"q1": [f"{A}/x.py"]}, {"q1": [f"{A}/x.py", f"{C}/w.py", f"{A}/y.py"]})
    rows = score_arms(tmp_path, PAIRS, GRADES, depth=10)
    compare = next(r for r in rows if r.arm == "compare")
    assert (compare.files, compare.relevant, compare.repos) == (3, 2, 2)
    assert compare.ndcg is None


def test_repos_and_the_leading_repos_share_show_how_far_one_repo_fills_the_list(tmp_path: Path):
    write_runs(tmp_path, {"q1": [f"{A}/x.py", f"{A}/y.py", f"{B}/z.py", f"{A}/y.py"]}, {"q1": []})
    search = next(r for r in score_arms(tmp_path, PAIRS, GRADES, depth=10) if r.arm == "search")
    assert search.files == 3, "a file the run lists twice counts once"
    assert search.repos == 2
    assert search.top_repo_share == pytest.approx(2 / 3)


def test_the_search_arm_stops_at_the_pool_depth(tmp_path: Path):
    write_runs(tmp_path, {"q1": [f"{A}/x.py", f"{A}/y.py", f"{B}/z.py"]}, {"q1": []})
    search = next(r for r in score_arms(tmp_path, PAIRS, GRADES, depth=2) if r.arm == "search")
    assert search.files == 2


def test_a_pooled_file_with_no_pair_or_no_grade_is_an_error_not_a_zero(tmp_path: Path):
    write_runs(tmp_path, {"q1": [f"{A}/missing.py"]}, {"q1": []})
    with pytest.raises(GradeError, match=r"q1.*missing\.py"):
        score_arms(tmp_path, PAIRS, GRADES, depth=10)
    write_runs(tmp_path, {"q1": [f"{A}/x.py"]}, {"q1": []})
    with pytest.raises(GradeError, match="p1"):
        score_arms(tmp_path, PAIRS, {"p2": 1}, depth=10)


def test_grades_load_from_every_matching_file_and_refuse_a_bad_value_or_a_conflict(tmp_path: Path):
    (tmp_path / "cmp-b001.tsv").write_text("p1\t3\np2\t0\n\n", encoding="utf-8")
    (tmp_path / "cmp-b002.tsv").write_text("p3\t2\n", encoding="utf-8")
    (tmp_path / "r01-b001.tsv").write_text("p9\t1\n", encoding="utf-8")
    assert load_grades(tmp_path, "cmp-b") == {"p1": 3, "p2": 0, "p3": 2}
    (tmp_path / "cmp-b003.tsv").write_text("p4\t4\n", encoding="utf-8")
    with pytest.raises(GradeError, match=r"cmp-b003\.tsv"):
        load_grades(tmp_path, "cmp-b")
    (tmp_path / "cmp-b003.tsv").write_text("p1\t2\n", encoding="utf-8")
    with pytest.raises(GradeError, match="p1"):
        load_grades(tmp_path, "cmp-b")


def test_the_grades_must_cover_every_pair_and_name_no_other(tmp_path: Path):
    check_grades(PAIRS, GRADES)
    with pytest.raises(GradeError, match="p4"):
        check_grades(PAIRS, {"p1": 1, "p2": 1, "p3": 1})
    with pytest.raises(GradeError, match="p9"):
        check_grades(PAIRS, {**GRADES, "p9": 1})


def recorded(*names: str) -> Recorded:
    return Recorded(
        "q1", tuple(names), tuple((1.0, [[1.0]], [], [""]) for _ in names), tuple(n.split("/")[1] for n in names)
    )


LABELS = {
    "q1": {
        "mechanisms": {"queue": "a queue", "poll": "polling"},
        "repos": {A: "queue", B: "queue", C: "poll", "github.com/o4/d": "poll"},
    }
}


def labels_file(tmp_path: Path) -> Path:
    path = tmp_path / "labels.json"
    path.write_text(json.dumps(LABELS), encoding="utf-8")
    return path


def test_an_explore_map_is_replayed_through_the_grouping_and_scored_against_the_labels(tmp_path: Path):
    labels = load_labels(labels_file(tmp_path), {"q1"})
    names = (A, B, C, "github.com/o4/d")

    def grouping(profiles, kept, lineages):
        return [([0, 1], ["x"], []), ([2, 3], ["y"], [])], []

    result = score_explore({"q1": recorded(*names)}, labels, grouping)
    assert [r.problem for r in result.rows] == ["q1"]
    assert result.rows[0].covered == ("poll", "queue")
    assert result.summary["all"]["coverage"] == 1.0
    assert result.summary["all"]["purity"] == 1.0
    assert result.controls == []


def test_a_labelled_problem_with_no_recorded_profiles_is_named_not_skipped(tmp_path: Path):
    labels = load_labels(labels_file(tmp_path), {"q1"})
    with pytest.raises(GradeError, match="q1"):
        score_explore({}, labels, lambda *_: ([], []))


def test_profiles_with_no_labels_are_the_controls_that_did_not_abstain_and_show_what_map_they_got(tmp_path: Path):
    labels = load_labels(labels_file(tmp_path), {"q1"})
    names = (A, B, C, "github.com/o4/d")
    control = Recorded("none-x", names, recorded(*names).profiles, recorded(*names).lineages)

    def grouping(profiles, kept, lineages):
        return [([0, 1], ["x"], []), ([2, 3], ["y"], [])], []

    result = score_explore({"q1": recorded(*names), "none-x": control}, labels, grouping)
    assert [r.problem for r in result.rows] == ["q1"], "a control is not scored as a problem"
    assert [(c.problem, c.status, c.options) for c in result.controls] == [("none-x", "ok", 2)]


def test_main_scores_a_round_end_to_end_and_writes_the_report(tmp_path: Path):
    runs = tmp_path / "runs"
    write_runs(runs, {"q1": [f"{A}/x.py", f"{B}/z.py"]}, {"q1": [f"{A}/x.py", f"{C}/w.py"]})
    (tmp_path / "pairs.jsonl").write_text("".join(json.dumps(p) + "\n" for p in PAIRS), encoding="utf-8")
    grades = tmp_path / "grades"
    grades.mkdir()
    (grades / "cmp-b001.tsv").write_text("".join(f"{k}\t{v}\n" for k, v in GRADES.items()), encoding="utf-8")
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    names = [A, B, C, "github.com/o4/d"]
    (profiles / "q1.json").write_text(
        json.dumps(
            {
                "problem": "q1",
                "names": names,
                "lineages": [n.split("/")[1] for n in names],
                "profiles": [{"relevance": 1.0, "vectors": [[1.0]], "packages": [], "texts": [""]} for _ in names],
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    code = main(
        [
            "--runs", str(runs), "--pairs", str(tmp_path / "pairs.jsonl"), "--grades", str(grades),
            "--profiles", str(profiles), "--labels", str(labels_file(tmp_path)), "--out", str(out),
        ],
        grouping=lambda *_: ([([0, 1], ["x"], []), ([2, 3], ["y"], [])], []),
    )  # fmt: skip
    assert code == 0
    report = json.loads((out / "compare-score.json").read_text(encoding="utf-8"))
    assert set(report) >= {"relevance", "explore", "grades"}
    assert report["relevance"]["search"]["problems"] == 1
    assert report["explore"]["all"]["coverage"] == 1.0
    assert (out / "compare-score.md").read_text(encoding="utf-8").startswith("# ")


def test_the_shipped_grouping_takes_its_knobs_from_the_caller_and_defaults_to_the_shipped_ones():
    near = (1.0, [[1.0, 0.0]], [], ["retry loop"])
    far = (0.9, [[0.0, 1.0]], [], ["circuit breaker"])
    profiles = [near, near, far]
    lineages = ["o1", "o2", "o3"]
    shipped, _ = core_grouping()(profiles, ["a", "b", "c"], lineages)
    assert [sorted(members) for members, _, _ in shipped] == [[0, 1]], "two backers make the option; one does not"
    wide, _ = core_grouping(min_backing=1)(profiles, ["a", "b", "c"], lineages)
    assert len(wide) == 2, "a single backer is an option once the minimum is one"
    none, leads = core_grouping(min_backing=3)(profiles, ["a", "b", "c"], lineages)
    assert none == [] and sorted(m for group in leads for m in group) == [0, 1, 2]


def test_a_labelled_problem_the_server_answered_with_no_map_is_scored_as_an_empty_map_when_asked(tmp_path: Path):
    labels = load_labels(labels_file(tmp_path), {"q1"})
    result = score_explore({}, labels, lambda *_: ([], []), unrecorded="no_strong_match")
    row = result.rows[0]
    assert (row.problem, row.status, row.expected_status) == ("q1", "no_strong_match", "ok")
    assert row.covered == () and row.members == 0 and row.options == 0
    assert result.summary["all"]["coverage"] == 0.0
    with pytest.raises(GradeError, match="q1"):
        score_explore({}, labels, lambda *_: ([], []))

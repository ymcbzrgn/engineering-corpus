"""Choosing corpus_explore's grouping cut without fitting it to the problems that measure it: the objective, the
pick, the leave-one-problem-out loop that never lets a problem choose its own cut, and the bootstrap."""

import json
from pathlib import Path
from typing import Any

import pytest

from engineering_corpus.bench.explore_cut import (
    GRID,
    SHIPPED_CUT,
    Interval,
    bootstrap,
    leave_one_out,
    main,
    objective,
    pick_cut,
    recommend,
)
from engineering_corpus.bench.explore_eval import ProblemScore


def row(problem: str, *, references: int = 2, covered: int = 0, members: int = 4, pure: int = 0) -> ProblemScore:
    return ProblemScore(
        problem=problem,
        status="ok",
        expected_status="ok",
        references=tuple(f"m{i}" for i in range(references)),
        covered=tuple(f"m{i}" for i in range(covered)),
        options=1,
        split_options=0,
        options_cut=0,
        members=members,
        pure_members=pure,
        unlabelled_members=0,
        off_topic_members=0,
        leads=0,
        leads_missed=0,
        unlabelled_leads=0,
        leads_cut=0,
        violations=(),
    )


def test_the_objective_is_the_harmonic_mean_of_coverage_and_purity():
    rows = [row("a", references=2, covered=1, members=4, pure=2), row("b", references=2, covered=2, members=4, pure=3)]
    coverage, purity = (0.5 + 1.0) / 2, 5 / 8
    assert objective(rows) == pytest.approx(2 * coverage * purity / (coverage + purity))


def test_the_objective_is_zero_when_either_part_is_zero_or_missing():
    assert objective([row("a", covered=0, pure=3)]) == 0.0
    assert objective([row("a", covered=1, members=0, pure=0)]) == 0.0
    assert objective([row("a", references=0, covered=0, members=3, pure=0)]) == 0.0
    assert objective([]) == 0.0


def table(**by_cut: dict[str, ProblemScore]) -> dict[float, dict[str, ProblemScore]]:
    return {float(cut.removeprefix("c").replace("_", ".")): rows for cut, rows in by_cut.items()}


def test_the_pick_is_the_cut_with_the_best_objective_over_the_problems_it_is_given():
    by_cut = table(
        c0_3={"a": row("a", covered=1, pure=2), "b": row("b", covered=1, pure=2)},
        c0_5={"a": row("a", covered=2, pure=4), "b": row("b", covered=2, pure=4)},
    )
    assert pick_cut(by_cut, ["a", "b"], shipped=0.4) == 0.5


def test_a_tie_goes_to_the_cut_nearest_the_shipped_one_then_to_the_lower():
    same = {"a": row("a", covered=1, pure=2)}
    by_cut = table(c0_2=same, c0_3=same, c0_5=same, c0_6=same)
    assert pick_cut(by_cut, ["a"], shipped=0.4) == 0.3, "0.3 and 0.5 are equally near 0.4: the lower"
    assert pick_cut(by_cut, ["a"], shipped=0.6) == 0.6


def test_a_held_out_problem_never_chooses_its_own_cut():
    # Problem a alone would pick 0.3; the other three problems pick 0.5 together. The held-out a must use 0.5.
    by_cut = table(
        c0_3={
            "a": row("a", covered=2, pure=4),
            "b": row("b", covered=0, pure=0),
            "c": row("c", covered=0, pure=0),
            "d": row("d", covered=0, pure=0),
        },
        c0_4={p: row(p, covered=0, pure=0) for p in "abcd"},
        c0_5={
            "a": row("a", covered=0, pure=0),
            "b": row("b", covered=2, pure=4),
            "c": row("c", covered=2, pure=4),
            "d": row("d", covered=2, pure=4),
        },
    )
    result = leave_one_out(by_cut, shipped=0.4)
    assert result.picks == {"a": 0.5, "b": 0.5, "c": 0.5, "d": 0.5}
    held_a = next(r for r in result.held_out if r.problem == "a")
    assert held_a.covered == (), "a is scored at 0.5, where it covers nothing, not at its own best 0.3"
    assert [r.problem for r in result.held_out] == ["a", "b", "c", "d"]


def test_the_shipped_rows_are_the_same_problems_at_the_shipped_cut():
    by_cut = table(
        c0_4={"a": row("a", covered=1, pure=2), "b": row("b", covered=2, pure=4)}, c0_5={"a": row("a"), "b": row("b")}
    )
    result = leave_one_out(by_cut, shipped=0.4)
    assert [(r.problem, len(r.covered)) for r in result.shipped_rows] == [("a", 1), ("b", 2)]


def test_a_shipped_cut_missing_from_the_grid_is_an_error():
    with pytest.raises(ValueError, match=r"0\.4"):
        leave_one_out(table(c0_5={"a": row("a")}), shipped=0.4)


def test_the_bootstrap_is_repeatable_and_a_change_of_nothing_has_a_zero_interval():
    rows = [row(p, covered=1, pure=2) for p in "abcdef"]
    first = bootstrap(rows, rows, draws=200, seed=7)
    again = bootstrap(rows, rows, draws=200, seed=7)
    assert first == again
    assert first["objective"].change == 0.0
    assert (first["objective"].low, first["objective"].high) == (0.0, 0.0)
    assert set(first) == {"coverage", "purity", "objective"}


def test_the_bootstrap_reads_a_clear_gain_as_an_interval_above_zero():
    held = [row(p, covered=2, pure=4) for p in "abcdefgh"]
    shipped = [row(p, covered=0, pure=1) for p in "abcdefgh"]
    result = bootstrap(held, shipped, draws=300, seed=1)
    assert result["coverage"].low > 0 and result["objective"].low > 0
    assert result["coverage"].held_out == 1.0 and result["coverage"].shipped == 0.0


def intervals(**spec: tuple[float, float]) -> dict[str, Any]:
    return {
        k: Interval(
            held_out=0.5, held_out_low=0.4, held_out_high=0.6, shipped=0.4, change=(lo + hi) / 2, low=lo, high=hi
        )
        for k, (lo, hi) in spec.items()
    }


def test_it_recommends_a_change_only_when_the_gain_is_clear_and_nothing_clearly_falls():
    chosen = 0.5
    gain = intervals(coverage=(0.1, 0.4), purity=(-0.05, 0.1), objective=(0.05, 0.3))
    assert recommend(chosen, gain, shipped=0.4)[0] == 0.5
    noisy = intervals(coverage=(0.1, 0.4), purity=(-0.05, 0.1), objective=(-0.02, 0.3))
    assert recommend(chosen, noisy, shipped=0.4)[0] == 0.4, "an interval that reaches zero is no evidence"
    drops = intervals(coverage=(0.1, 0.4), purity=(-0.2, -0.03), objective=(0.05, 0.3))
    cut, reason = recommend(chosen, drops, shipped=0.4)
    assert cut == 0.4 and "purity" in reason, "a purity interval wholly below zero blocks it"


def test_the_grid_holds_the_shipped_cut():
    assert SHIPPED_CUT in GRID and min(GRID) > 0 and max(GRID) < 1


def test_main_chooses_on_the_other_problems_and_writes_the_report(tmp_path: Path):
    names = ["github.com/o1/a", "github.com/o2/b", "github.com/o3/c", "github.com/o4/d"]
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    labels: dict[str, Any] = {}
    for problem in ("p1", "p2", "p3"):
        (profiles / f"{problem}.json").write_text(
            json.dumps(
                {
                    "problem": problem,
                    "names": names,
                    "lineages": ["o1", "o2", "o3", "o4"],
                    "profiles": [{"relevance": 1.0, "vectors": [[1.0]], "packages": [], "texts": [""]} for _ in names],
                }
            ),
            encoding="utf-8",
        )
        labels[problem] = {
            "mechanisms": {"queue": "q", "poll": "p"},
            "repos": {names[0]: "queue", names[1]: "queue", names[2]: "poll", names[3]: "poll"},
        }
    (tmp_path / "labels.json").write_text(json.dumps(labels), encoding="utf-8")
    (tmp_path / "pairs.jsonl").write_text("".join(json.dumps({"query_id": p}) + "\n" for p in labels), encoding="utf-8")

    def grouping_for(cut: float):
        def grouping(profiles_, names_, lineages_):
            if cut >= 0.5:
                return [([0, 1], ["x"], []), ([2, 3], ["y"], [])], []
            return [([0, 1, 2, 3], ["x"], [])], []

        return grouping

    out = tmp_path / "out"
    arguments = [
        *("--profiles", str(profiles), "--labels", str(tmp_path / "labels.json")),
        *("--pairs", str(tmp_path / "pairs.jsonl"), "--out", str(out), "--draws", "100"),
    ]
    code = main(arguments, grouping_for=grouping_for)
    assert code == 0
    report = json.loads((out / "explore-cut.json").read_text(encoding="utf-8"))
    assert report["picks"] == {"p1": 0.5, "p2": 0.5, "p3": 0.5}
    assert report["held_out"]["objective"]["held_out"] > report["held_out"]["objective"]["shipped"]
    assert report["recommended_cut"] in GRID
    assert "leave-one-problem-out" in (out / "explore-cut.md").read_text(encoding="utf-8")

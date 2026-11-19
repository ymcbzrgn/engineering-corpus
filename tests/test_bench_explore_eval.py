"""corpus_explore's eval stratum: the labels the judge round writes, and the scores of a recorded
answer against them. Every answer here is built with the server's own result models, so a change to the shape breaks
a test instead of scoring as zero."""

import json
from pathlib import Path
from typing import Any

import pytest

from engineering_corpus.bench.explore_eval import (
    Labels,
    LabelsError,
    MapView,
    OptionView,
    ProblemScore,
    abstained,
    explore_of,
    load_labels,
    score_answer,
    score_problem,
    summary,
)
from engineering_corpus.server import (
    EXPLORE_MAX_OPTIONS,
    Coverage,
    ExploreResult,
    Option,
    TradeOffs,
)

A1, A2, A3 = "github.com/a/one", "github.com/b/two", "github.com/c/three"
B1, B2 = "github.com/d/four", "github.com/e/five"
LONE = "github.com/f/six"
OFF = "github.com/g/seven"
SAME_OWNER_1, SAME_OWNER_2 = "github.com/h/eight", "github.com/h/nine"


def option(*repos: str, backing: int | None = None) -> Option:
    owners = {repo.split("/")[1] for repo in repos}
    return Option(
        repos=list(repos),
        backing=len(owners) if backing is None else backing,
        hits=[],
        packages=[],
        distinctive_terms=[],
        distinctive_packages=[],
        trade_offs=TradeOffs(median_lines=0, repos_with_tests=0, licence_mix={}, newest_push=None, archived_repos=0),
    )


def result(
    *options: Option,
    leads: tuple[str, ...] = (),
    status: str | None = None,
    total: int | None = None,
    total_leads: int | None = None,
) -> ExploreResult:
    total = len(options) if total is None else total
    return ExploreResult(
        question="q",
        status=status or ("ok" if total >= 2 else "few_options"),
        coverage=Coverage(repos_searched=14, repos_matched=len(options)),
        not_indexed=[],
        options=list(options),
        total_options=total,
        common_packages=[],
        leads=list(leads),
        total_leads=len(leads) if total_leads is None else total_leads,
    )


def answer(*args: Option, **kwargs: Any) -> dict[str, object]:
    """What a recorded `corpus_explore` call stores (`bench/store.py`): the raw answer with its structured content."""
    return {"is_error": False, "text": ["map"], "structured": result(*args, **kwargs).model_dump(mode="json")}


LABELS = Labels(
    mechanisms={"queue": "a job queue with workers", "cron": "a timer that fires jobs", "sync": "inline calls"},
    repos={A1: "queue", A2: "queue", A3: "queue", B1: "cron", B2: "cron", LONE: "sync", OFF: None},
)


def test_a_perfect_map_covers_every_approach_with_pure_options():
    got = score_problem("p", result(option(A1, A2, A3), option(B1, B2), leads=(LONE,)), LABELS)
    assert got.references == ("cron", "queue")
    assert got.covered == ("cron", "queue")
    assert (got.options, got.split_options) == (2, 0)
    assert (got.members, got.pure_members) == (5, 5)
    assert (got.leads, got.leads_missed) == (1, 0)
    assert got.violations == ()
    assert got.status_ok


def test_one_blob_covers_only_the_approach_that_leads_it_and_is_impure():
    got = score_problem("p", result(option(A1, A2, A3, B1, B2), option(OFF, LONE)), LABELS)
    assert got.covered == ("queue",)
    assert (got.members, got.pure_members) == (7, 3)


def test_an_approach_needs_two_independent_repos_in_the_option_that_leads_with_it():
    # One queue repo among two cron repos: the option is a cron option, and queue is not covered by it.
    got = score_problem("p", result(option(A1, B1, B2), option(A2, A3)), LABELS)
    assert got.covered == ("cron", "queue")
    got = score_problem("p", result(option(A1, B1, B2), option(OFF, LONE)), LABELS)
    assert got.covered == ("cron",)


def test_one_repo_of_an_approach_does_not_cover_it_even_when_it_leads_its_option():
    got = score_problem("p", result(option(A1, OFF), option(B1, B2)), LABELS)
    assert got.covered == ("cron",)
    assert got.pure_members == 3


def test_a_tie_goes_to_the_mechanism_named_first_so_it_credits_one_approach_not_both():
    got = score_problem("p", result(option(A1, A2, B1, B2), option(LONE, OFF)), LABELS)
    assert got.covered == ("cron",)
    assert got.pure_members == 2


def test_an_approach_split_over_two_options_is_counted_as_split_and_still_covered():
    got = score_problem("p", result(option(A1, A2), option(A3, OFF), option(B1, B2)), LABELS)
    assert got.covered == ("cron", "queue")
    assert got.split_options == 1


def test_unlabelled_and_off_topic_members_are_impure_and_counted_apart():
    unseen = "github.com/z/unseen"
    got = score_problem("p", result(option(A1, A2, unseen, OFF), option(B1, B2)), LABELS)
    assert (got.members, got.pure_members) == (6, 4)
    assert (got.unlabelled_members, got.off_topic_members) == (1, 1)


def test_a_lead_whose_mechanism_two_repos_share_is_a_miss_and_a_loner_is_not():
    got = score_problem("p", result(option(A1, A2), option(B1, B2), leads=(A3, LONE, OFF)), LABELS)
    assert got.leads == 3
    assert got.leads_missed == 1
    assert got.unlabelled_leads == 0
    got = score_problem("p", result(option(A1, A2), option(B1, B2), leads=("github.com/z/unseen",)), LABELS)
    assert (got.leads_missed, got.unlabelled_leads) == (0, 1)


def test_the_expected_status_follows_the_labels():
    two = score_problem("p", result(option(A1, A2), option(B1, B2)), LABELS)
    assert two.expected_status == "ok"
    narrow = Labels(mechanisms={"queue": "q"}, repos={A1: "queue", A2: "queue"})
    one = score_problem("p", result(option(A1, A2)), narrow)
    assert (one.expected_status, one.status, one.status_ok) == ("few_options", "few_options", True)
    invented = score_problem("p", result(option(A1, A2), option(B1, B2)), narrow)
    assert (invented.expected_status, invented.status, invented.status_ok) == ("few_options", "ok", False)


def test_a_status_that_misses_the_labels_is_not_ok():
    silent = score_problem("p", result(status="no_strong_match"), LABELS)
    assert (silent.expected_status, silent.status, silent.status_ok) == ("ok", "no_strong_match", False)
    assert silent.covered == ()


def test_a_single_owner_option_and_a_miscounted_backing_are_violations():
    one_repo = score_problem("p", result(option(A1), option(B1, B2)), LABELS)
    assert any("fewer than two backers" in v for v in one_repo.violations)
    same = Labels(mechanisms={"queue": "q"}, repos={SAME_OWNER_1: "queue", SAME_OWNER_2: "queue"})
    forks = score_problem("p", result(option(SAME_OWNER_1, SAME_OWNER_2, backing=2), option(A1, A2)), same)
    assert any("fewer than two backers" in v for v in forks.violations)
    assert any("backing 2" in v for v in forks.violations)


def test_repos_of_one_lineage_are_one_backer_in_the_labels_and_in_an_option():
    lineage = {A2: "a"}  # a fork under owner b of a repo owned by a
    got = score_problem("p", result(option(A1, A2, A3), option(B1, B2)), LABELS, lineage=lineage)
    assert got.covered == ("cron", "queue")  # a and c are still two backers of queue
    fork_only = score_problem("p", result(option(A1, A2), option(B1, B2)), LABELS, lineage=lineage)
    assert fork_only.covered == ("cron",)
    assert any("fewer than two backers" in v for v in fork_only.violations)
    assert any("backing 2" in v for v in fork_only.violations)
    narrow = Labels(mechanisms={"queue": "q"}, repos={A1: "queue", A2: "queue"})
    one_backer = score_problem("p", result(option(A1, A2)), narrow, lineage=lineage)
    assert (one_backer.references, one_backer.expected_status) == ((), "few_options")
    errored = score_answer("p", {"is_error": True, "text": [], "structured": None}, narrow, lineage=lineage)
    assert errored.references == ()


def test_the_shape_rules_are_checked_on_every_answer():
    overlap = score_problem("p", result(option(A1, A2), option(A2, B1, B2), leads=(A1,)), LABELS)
    assert any("two options" in v for v in overlap.violations)
    assert any("lead" in v and "option" in v for v in overlap.violations)
    short = score_problem("p", result(option(A1, A2), option(B1, B2), total=1, status="ok"), LABELS)
    assert any("total_options" in v for v in short.violations)
    few = score_problem("p", result(option(A1, A2), option(B1, B2), status="few_options"), LABELS)
    assert any("status" in v for v in few.violations)
    many = [option(f"github.com/o{i}/r{i}", f"github.com/p{i}/s{i}") for i in range(EXPLORE_MAX_OPTIONS + 1)]
    assert any("options" in v for v in score_problem("p", result(*many), LABELS).violations)


def test_leads_and_options_cut_from_the_answer_are_counted_not_hidden():
    cut = score_problem("p", result(option(A1, A2), option(B1, B2), total=5, total_leads=4, leads=(LONE,)), LABELS)
    assert (cut.options, cut.options_cut) == (2, 3)
    assert (cut.leads, cut.leads_cut) == (1, 3)
    assert cut.violations == ()
    short = score_problem("p", result(option(A1, A2), option(B1, B2), leads=(LONE,), total_leads=0), LABELS)
    assert any("total_leads" in v for v in short.violations)


def test_a_status_that_says_nothing_matched_must_come_with_no_options_or_leads():
    got = score_problem("p", result(option(A1, A2), status="no_strong_match"), LABELS)
    assert any("no_strong_match" in v for v in got.violations)
    assert not score_problem("p", result(status="no_strong_match"), LABELS).violations


def test_a_clean_answer_has_no_violations_and_a_repeated_lead_is_one():
    clean = score_problem("p", result(option(A1, A2), option(B1, B2), leads=(LONE,)), LABELS)
    assert clean.violations == ()
    twice = score_problem("p", result(option(A1, A2), option(B1, B2), leads=(LONE, LONE)), LABELS)
    assert any("repeats" in v for v in twice.violations)


def test_a_replayed_map_scores_as_the_served_answer_with_the_same_fields_does():
    served = result(option(A1, A2, A3), option(B1, B2), leads=(LONE,), total=4, total_leads=3)
    replayed = MapView(
        status="ok",
        options=(OptionView((A1, A2, A3), 3), OptionView((B1, B2), 2)),
        total_options=4,
        leads=(LONE,),
        total_leads=3,
    )
    assert score_problem("p", replayed, LABELS) == score_problem("p", served, LABELS)
    bad = MapView("ok", (OptionView((A1,), 1),), 1, (), 0)
    assert any("fewer than two backers" in v for v in score_problem("p", bad, LABELS).violations)


def test_a_recorded_answer_is_read_through_the_servers_model_and_an_error_scores_as_no_answer():
    raw = answer(option(A1, A2, A3), option(B1, B2))
    assert explore_of(raw) == result(option(A1, A2, A3), option(B1, B2))
    assert explore_of({"is_error": True, "text": ["boom"], "structured": None}) is None
    assert explore_of({"is_error": False, "text": [], "structured": None}) is None
    with pytest.raises(ValueError, match="corpus_explore"):
        explore_of({"is_error": False, "text": [], "structured": {"status": "ok"}})
    errored = score_answer("p", {"is_error": True, "text": ["boom"], "structured": None}, LABELS)
    assert (errored.status, errored.status_ok, errored.covered, errored.options) == ("error", False, (), 0)
    assert errored.references == ("cron", "queue")
    scored = score_answer("p", raw, LABELS)
    assert scored == score_problem("p", result(option(A1, A2, A3), option(B1, B2)), LABELS)


def test_a_no_answer_control_passes_only_when_the_tool_says_nothing_matched():
    assert abstained(answer(status="no_strong_match"))
    assert abstained(answer(status="no_hits"))
    assert not abstained(answer(option(A1, A2), option(B1, B2)))
    assert not abstained(answer(status="not_indexed"))
    assert not abstained({"is_error": True, "text": ["boom"], "structured": None})


def row(**changes: Any) -> ProblemScore:
    base = {
        "problem": "p",
        "status": "ok",
        "expected_status": "ok",
        "references": ("a", "b"),
        "covered": ("a",),
        "options": 2,
        "split_options": 0,
        "options_cut": 0,
        "members": 4,
        "pure_members": 3,
        "unlabelled_members": 0,
        "off_topic_members": 1,
        "leads": 1,
        "leads_missed": 0,
        "unlabelled_leads": 0,
        "leads_cut": 0,
        "violations": (),
    }
    return ProblemScore(**{**base, **changes})


def test_the_summary_averages_coverage_per_problem_and_purity_over_members():
    rows = [
        row(problem="p1", references=("a", "b"), covered=("a",), members=4, pure_members=3),
        row(problem="p2", references=("a", "b", "c", "d"), covered=("a", "b", "c", "d"), members=6, pure_members=6),
        row(problem="narrow", references=(), covered=(), expected_status="few_options", status="few_options"),
    ]
    got = summary(rows)["all"]
    assert got["problems"] == 3
    assert got["coverage"] == pytest.approx((0.5 + 1.0) / 2)  # a problem with no reference approach has no coverage
    assert got["purity"] == pytest.approx((3 + 6 + 3) / (4 + 6 + 4))
    assert got["status_ok"] == 3
    assert got["violations"] == 0


def test_the_summary_reports_each_stratum_and_counts_violations_and_misses():
    rows = [
        row(problem="p1", covered=("a", "b"), violations=("p1: x",), leads_missed=2),
        row(problem="p2", covered=(), status="no_strong_match", expected_status="ok"),
    ]
    got = summary(rows, {"p1": "broad", "p2": "narrow"})
    assert set(got) == {"all", "broad", "narrow"}
    assert got["broad"]["coverage"] == 1.0
    assert got["narrow"]["coverage"] == 0.0
    assert got["all"]["violations"] == 1
    assert got["all"]["leads_missed"] == 2
    assert got["narrow"]["status_ok"] == 0


def test_a_summary_of_nothing_says_so_instead_of_dividing_by_zero():
    assert summary([]) == {}
    only_narrow = summary([row(references=(), covered=(), members=0, pure_members=0)])["all"]
    assert only_narrow["coverage"] is None
    assert only_narrow["purity"] is None


def write(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "labels.json"
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    return path


GOOD = {
    "cmp-retry": {
        "mechanisms": {"backoff": "wait longer after each failure", "fixed": "wait the same time"},
        "repos": {A1: "backoff", A2: "backoff", B1: "fixed", OFF: None},
    }
}


def test_labels_load_per_problem_with_off_topic_repos_as_none(tmp_path: Path):
    got = load_labels(write(tmp_path, GOOD), {"cmp-retry", "cmp-other"})
    assert set(got) == {"cmp-retry"}
    assert got["cmp-retry"].repos[OFF] is None
    assert got["cmp-retry"].mechanisms["fixed"] == "wait the same time"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update({"cmp-nope": d["cmp-retry"]}), "cmp-nope"),
        (lambda d: d["cmp-retry"]["repos"].update({A3: "jitter"}), "jitter"),
        (lambda d: d["cmp-retry"]["repos"].update({"Github.com/X/Y": "fixed"}), "Github.com/X/Y"),
        (lambda d: d["cmp-retry"]["mechanisms"].update({"Not A Slug": "x"}), "Not A Slug"),
        (lambda d: d["cmp-retry"]["mechanisms"].update({"fixed": " "}), "fixed"),
        (lambda d: d["cmp-retry"].pop("repos"), "repos"),
        (lambda d: d["cmp-retry"].update({"extra": 1}), "extra"),
        (lambda d: d["cmp-retry"].update({"repos": {}}), "no repos"),
        (lambda d: d["cmp-retry"]["repos"].update({A3: 3}), A3),
    ],
)
def test_labels_that_break_the_contract_are_refused_and_named(tmp_path: Path, change, message):
    data = json.loads(json.dumps(GOOD))
    change(data)
    with pytest.raises(LabelsError, match=message):
        load_labels(write(tmp_path, data), {"cmp-retry"})


def test_a_labels_file_that_is_not_json_or_not_an_object_is_refused(tmp_path: Path):
    with pytest.raises(LabelsError, match=r"labels\.json"):
        load_labels(write(tmp_path, "{not json"), {"cmp-retry"})
    with pytest.raises(LabelsError, match=r"labels\.json"):
        load_labels(write(tmp_path, []), {"cmp-retry"})
    with pytest.raises(LabelsError, match=r"absent\.json"):
        load_labels(tmp_path / "absent.json", {"cmp-retry"})

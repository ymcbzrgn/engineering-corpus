"""The second-judge round of the first held-out set: reading a judge's reply, choosing the pairs Opus must
grade, the median of three, and the agreement figures."""

import random

import pytest

from engineering_corpus.bench.judge_agreement import (
    JudgeError,
    agreement,
    analyse,
    in_audit,
    line_intervals,
    lines,
    median_grades,
    opus_wanted,
    pair_id,
    parse_grades,
)

IDS = ["p25ccd440f6", "pc59d3aebe3", "p0a7e93de5a"]


def test_a_reply_of_tab_separated_lines_is_read_in_any_order() -> None:
    reply = "p0a7e93de5a\t2\np25ccd440f6\t1\npc59d3aebe3\t0\n"
    assert parse_grades(reply, IDS) == {"p25ccd440f6": 1, "pc59d3aebe3": 0, "p0a7e93de5a": 2}


def test_code_fences_blank_lines_and_prose_around_the_lines_are_ignored() -> None:
    reply = (
        "Batch r01-b001 is graded (3 pairs). The grades, in batch order:\n\n```\n"
        "p25ccd440f6\t1\npc59d3aebe3\t1\np0a7e93de5a\t2\n```\n\nI did not write a file.\n"
    )
    assert parse_grades(reply, IDS) == {"p25ccd440f6": 1, "pc59d3aebe3": 1, "p0a7e93de5a": 2}


def test_spaces_between_the_id_and_the_grade_are_read_like_a_tab() -> None:
    assert parse_grades("p25ccd440f6  3\npc59d3aebe3 0\np0a7e93de5a\t1", IDS)["p25ccd440f6"] == 3


@pytest.mark.parametrize(
    ("reply", "words"),
    [
        ("p25ccd440f6\t1\npc59d3aebe3\t1\n", "1 pair"),  # one missing
        ("p25ccd440f6\t1\npc59d3aebe3\t1\np0a7e93de5a\t2\npdeadbeef01\t1\n", "not in the batch"),
        ("p25ccd440f6\t1\np25ccd440f6\t1\npc59d3aebe3\t1\np0a7e93de5a\t2\n", "twice"),
        ("p25ccd440f6\t4\npc59d3aebe3\t1\np0a7e93de5a\t2\n", "p25ccd440f6"),  # a grade above 3
        ("p25ccd440f6\tmaybe\npc59d3aebe3\t1\np0a7e93de5a\t2\n", "p25ccd440f6"),  # not a number
        ("p25ccd440f6\t2.5\npc59d3aebe3\t1\np0a7e93de5a\t2\n", "p25ccd440f6"),  # not a whole grade
        ("", "no grade"),
        ("I could not read the batch.\n", "no grade"),
    ],
)
def test_a_reply_that_is_not_exactly_one_grade_per_pair_is_refused_with_the_reason(reply: str, words: str) -> None:
    with pytest.raises(JudgeError, match=words):
        parse_grades(reply, IDS)


def test_a_line_that_only_looks_like_an_id_in_prose_is_not_a_grade() -> None:
    reply = "Pair p25ccd440f6 deserves a 3 in my view.\np25ccd440f6\t1\npc59d3aebe3\t1\np0a7e93de5a\t2\n"
    assert parse_grades(reply, IDS)["p25ccd440f6"] == 1


# ---------------------------------------------------------------- the agreement figures

A_GRADES = [0, 0, 1, 1, 2, 2, 3, 3, 2, 0]
B_GRADES = [0, 1, 1, 2, 2, 3, 3, 2, 0, 0]
TEN = [f"p00000000{n:02x}" for n in range(0x11, 0x1B)]  # ids 17 to 26: none is in the audit tenth (id % 100 >= 10)


def graded(grades: list[int]) -> dict[str, int]:
    return dict(zip(TEN, grades, strict=True))


def test_agreement_counts_grades_and_the_relevance_line_and_gives_cohens_kappa_and_the_weighted_kappa() -> None:
    result = agreement(graded(A_GRADES), graded(B_GRADES), TEN)
    assert result["pairs"] == 10
    assert result["grade_table"] == [[2, 1, 0, 0], [0, 1, 1, 0], [1, 0, 1, 1], [0, 0, 1, 1]]  # rows: first judge
    assert result["line_table"] == [[4, 1], [1, 4]]  # rows and columns: not relevant, relevant (grade 2 or more)
    assert result["raw"] == pytest.approx(0.5) and result["raw_line"] == pytest.approx(0.8)
    assert result["kappa_line"] == pytest.approx(0.6)  # (0.8 - 0.5) / (1 - 0.5)
    assert result["qwk"] == pytest.approx(21 / 31)  # 1 - 0.0889 / 0.2756, worked by hand


def test_identical_judges_agree_perfectly_and_a_judge_with_one_answer_has_no_kappa() -> None:
    same = agreement(graded(A_GRADES), graded(A_GRADES), TEN)
    assert same["raw"] == same["raw_line"] == same["kappa_line"] == same["qwk"] == 1
    flat = agreement(graded([0] * 10), graded([0] * 10), TEN)
    assert flat["raw"] == 1 and flat["kappa_line"] is None and flat["qwk"] is None  # chance agreement is total


def test_agreement_refuses_a_pair_one_judge_did_not_grade() -> None:
    with pytest.raises(JudgeError, match=TEN[0]):
        agreement({k: v for k, v in graded(A_GRADES).items() if k != TEN[0]}, graded(B_GRADES), TEN)


CROSS, SAME_SIDE, AGREE, AUDITED, PLAIN = "p0000000011", "p0000000012", "p0000000013", "p0000000005", "p0000000014"
HAIKU = {CROSS: 1, SAME_SIDE: 2, AGREE: 0, AUDITED: 1, PLAIN: 3}
SONNET = {CROSS: 2, SAME_SIDE: 3, AGREE: 0, AUDITED: 1, PLAIN: 3}


def test_the_audit_tenth_is_the_pairs_whose_id_modulo_100_is_below_10() -> None:
    assert in_audit("p0000000005") and in_audit("p0000000009") and not in_audit("p000000000a")  # 5, 9 and 10
    assert in_audit("p0000000064") and in_audit("p000000006d") and not in_audit("p000000006e")  # 100, 109 and 110


def test_opus_grades_the_cross_line_disagreements_and_the_fixed_tenth_and_nothing_else() -> None:
    assert opus_wanted(HAIKU, SONNET, HAIKU) == {CROSS, AUDITED}  # a 2-against-3 pair cannot move the line: not sent


def test_opus_wanted_refuses_a_pair_without_both_grades() -> None:
    with pytest.raises(JudgeError, match=PLAIN):
        opus_wanted({k: v for k, v in HAIKU.items() if k != PLAIN}, SONNET, SONNET)


@pytest.mark.parametrize(
    ("haiku", "sonnet", "opus", "median"), [(1, 2, 2, 2), (1, 2, 0, 1), (1, 3, 2, 2), (0, 3, 3, 3)]
)
def test_the_median_of_three_is_the_middle_grade(haiku: int, sonnet: int, opus: int, median: int) -> None:
    pair = "p0000000011"
    assert median_grades({pair: haiku}, {pair: sonnet}, {pair: opus}, [pair]) == {pair: median}


def test_without_opus_agreeing_judges_keep_their_grade_and_a_same_side_difference_keeps_sonnets() -> None:
    median = median_grades(HAIKU, SONNET, {CROSS: 2, AUDITED: 1}, HAIKU)
    assert (
        median[AGREE] == 0 and median[PLAIN] == 3 and median[SAME_SIDE] == 3
    )  # 2 against 3: Sonnet's, the published one
    assert median[CROSS] == 2 and median[AUDITED] == 1


def test_a_cross_line_pair_without_an_opus_grade_cannot_get_a_median() -> None:
    with pytest.raises(JudgeError, match=f"{CROSS}.*needs Opus"):
        median_grades(HAIKU, SONNET, {AUDITED: 1}, HAIKU)


def test_the_analysis_reports_the_pair_wise_agreement_opus_on_the_tenth_and_which_judge_opus_sided_with() -> None:
    opus = {
        CROSS: 2,
        AUDITED: 0,
    }  # sides with Sonnet on the cross-line pair; differs from both judges on the audited one
    result = analyse(HAIKU, SONNET, opus, HAIKU)
    assert result["pairs"] == 5
    assert result["haiku_vs_sonnet"]["line_table"] == [
        [2, 1],
        [0, 2],
    ]  # rows Haiku, columns Sonnet: the cross pair is [0][1]
    assert result["opus_audit"]["pairs"] == 1 and result["opus_audit"]["vs_sonnet"]["raw"] == 0
    assert result["opus_cross_line"] == {"pairs": 1, "sided_with_sonnet": 1, "sided_with_haiku": 0}
    assert result["relevant"] == {"haiku": 2, "sonnet": 3, "median": 3}  # median grades: 2, 3, 0, 1, 3


def test_a_grade_file_has_one_line_per_pair_in_the_batch_order() -> None:
    grades = parse_grades("pc59d3aebe3\t0\np0a7e93de5a\t2\np25ccd440f6\t1", IDS)
    assert lines(grades, IDS) == "p25ccd440f6\t1\npc59d3aebe3\t0\np0a7e93de5a\t2\n"


def test_a_pair_id_is_p_and_ten_hex_digits_of_the_sha256_of_the_query_id_tab_file() -> None:
    # two real pairs of the first held-out set; the ids are the ones the judge batches carry
    assert pair_id("ag-doctor", "github.com/panniantong/agent-reach/CONTRIBUTING.md") == "p25ccd440f6"
    assert pair_id("ag-doctor", "github.com/panniantong/agent-reach/agent_reach/channels/base.py") == "pc59d3aebe3"


def _sample(agreeing: int, differing: int) -> tuple[dict[str, int], dict[str, int], list[str]]:
    ids = [f"p{i:010x}" for i in range(agreeing + differing)]
    first = {p: 2 for p in ids}
    second = {p: 2 if i < agreeing else 0 for i, p in enumerate(ids)}
    return first, second, ids


def test_an_interval_where_every_draw_agrees_is_that_one_value() -> None:
    first, second, ids = _sample(8, 0)
    assert line_intervals(first, second, ids)["raw_line"] == (1.0, 1.0)


def test_an_interval_is_the_percentile_range_of_the_resampled_figure_and_holds_the_estimate() -> None:
    first, second, ids = _sample(15, 5)
    found = line_intervals(first, second, ids)
    low, high = found["raw_line"]
    assert 0.5 < low < 0.75 < high < 1.0
    assert found == line_intervals(first, second, ids), "the seed makes a rerun print the same numbers"
    assert found == line_intervals(first, second, ids, draws=2000, seed=7), "2,000 draws, seed 7: the defaults"


def test_the_draws_are_the_pairs_chosen_again_one_by_one_from_the_seeded_generator() -> None:
    # three pairs, two on each side of the line: hand-drawn with the same generator, the first resample's raw agreement
    first = {"p0000000000": 2, "p0000000001": 2, "p0000000002": 0}
    second = {"p0000000000": 2, "p0000000001": 0, "p0000000002": 0}
    ids = list(first)
    rng = random.Random(7)  # noqa: S311  (the generator the intervals draw from, seeded)
    expected = []
    for _ in range(40):
        picks = [rng.choice(ids) for _ in ids]
        expected.append(sum((first[p] >= 2) == (second[p] >= 2) for p in picks) / 3)
    expected.sort()
    found = line_intervals(first, second, ids, draws=40)["raw_line"]
    assert found == (expected[int(0.025 * 40)], expected[int(0.975 * 40)])


def test_a_figure_no_draw_defines_has_no_interval() -> None:
    first = {f"p{i:010x}": 3 for i in range(6)}  # every pair relevant to both: kappa has no chance-corrected value
    found = line_intervals(first, dict(first), list(first))
    assert found["kappa_line"] is None and found["raw_line"] == (1.0, 1.0)

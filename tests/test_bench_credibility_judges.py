"""The kit's headline for the first held-out set's three judges: it says who graded what, how the sample for Opus was
chosen and that no person graded a pair; every count its caveat quotes is the one the label files give; every figure is
one row of the source the module builds; and the held-out headline no longer says it has one judge."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench.held_out_judges import build, kit_rows, summary

ROOT = Path(__file__).resolve().parents[1]
KIT = json.loads((ROOT / "eval/benchmark/credibility.json").read_text(encoding="utf-8"))
SITE = json.loads((ROOT / "eval/benchmark/credibility-site.json").read_text(encoding="utf-8"))
JUDGES = json.loads((ROOT / "eval/benchmark/held-out/judges.json").read_text(encoding="utf-8"))
HEADLINE = next(h for h in KIT["headlines"] if h["id"] == "held-out-judges")
HELD_OUT = next(h for h in KIT["headlines"] if h["id"] == "held-out")


def test_the_judges_headline_follows_the_held_out_one_is_final_and_has_no_model_behind_it() -> None:
    ids = [h["id"] for h in KIT["headlines"]]
    assert ids.index("held-out-judges") == ids.index("held-out") + 1
    assert HEADLINE["status"] == "final" and HEADLINE["model"] is None and "waiting_on" not in HEADLINE
    assert HEADLINE["title"] == "Held-out: how three judges agree, and the headline under each judge's labels"
    assert HEADLINE["date"] == JUDGES["provenance"]["graded"] == "2026-11-26"
    assert "recordedOn" not in SITE["headlines"]["held-out-judges"], "the set's own days stay on the held-out headline"


def test_the_caveat_says_who_graded_how_opus_was_chosen_and_that_the_judges_are_one_family() -> None:
    caveat = HEADLINE["caveat"]
    for words in (
        "Claude models, not by people",
        "no person graded a pair",
        "fixed tenth",
        "so that disagreement did not choose them",
        "Cohen's kappa",
        "95% bootstrap intervals",
        "2,000 draws, seed 7",
        "stay Sonnet's",
        "does not show a bias they share",
        "chosen because they differ",
        "the shares and kappas that involve Opus are computed on that tenth",
    ):
        assert words in caveat, words
    assert "one judge" not in caveat and "lower bound" not in caveat


def test_the_counts_the_caveat_quotes_are_the_ones_the_label_files_give() -> None:
    caveat = HEADLINE["caveat"]
    opus = JUDGES["opus_fixed_tenth"]

    def apart(other: str) -> int:
        """The files of the fixed tenth that Opus and the other judge put on different sides of the line."""
        table = opus[other]["line_table"]
        return table[0][1] + table[1][0]

    quoted = [
        f"The first held-out set has {JUDGES['judges']['sonnet']} query-file pairs",
        f"Opus graded {JUDGES['judges']['opus']}",
        f"the {JUDGES['opus_cross_line']['pairs']} pairs that Haiku and Sonnet put on different sides",
        f"a fixed tenth of all pairs, {opus['pairs']},",
        f"Opus puts {apart('vs_sonnet')} of its {opus['pairs']} pairs on a different side of the line from Sonnet "
        f"and {apart('vs_haiku')} from Haiku",
        f"{opus['relevant']['opus']} to {opus['relevant']['haiku']} relevant pairs by judge",
        f"({JUDGES['relevant']['haiku']} against {JUDGES['relevant']['sonnet']} "
        f"of {JUDGES['haiku_vs_sonnet']['pairs']})",
        f"Opus sided with Sonnet in {JUDGES['opus_cross_line']['sided_with_sonnet']} and with Haiku in "
        f"{JUDGES['opus_cross_line']['sided_with_haiku']}",
        f"makes {JUDGES['median']['became_relevant']} pairs relevant and {JUDGES['median']['stopped_being_relevant']} "
        f"not relevant, net +{JUDGES['relevant']['median'] - JUDGES['relevant']['sonnet']}",
    ]
    for words in quoted:
        assert words in caveat, words


def test_the_lead_and_order_the_caveat_claims_hold_under_all_three_labels() -> None:
    assert "by at least 0.48 on Recall@20 and on nDCG@10" in HEADLINE["caveat"]
    for labels, scored in JUDGES["headline"].items():
        for metric in ("recall@20", "ndcg@10"):
            ours, github, searchcode = (scored[t][metric] for t in ("engineering-corpus", "github", "searchcode"))
            assert ours - github >= 0.48 and github > searchcode, (labels, metric)


def test_the_site_file_holds_one_number_per_figure_each_with_the_caveat_and_the_round_day() -> None:
    expected = {row["key"] for row in kit_rows(build(ROOT, JUDGES["provenance"]))}
    keys = {k.split("/", 1)[1] for k in SITE["numbers"] if k.startswith("held-out-judges/")}
    assert keys == expected, sorted(keys ^ expected)
    for key in expected:
        number = SITE["numbers"][f"held-out-judges/{key}"]
        assert number["status"] == "final" and number["label"] is None and number["model"] is None, key
        assert number["caveat"].strip() and number["shown"] and number["date"] == "2026-11-26", key


def test_opus_reviewed_pair_count_is_sourced_from_the_judges() -> None:
    assert site("opus-reviewed-pairs") == JUDGES["judges"]["opus"]


def test_the_tracked_kit_source_is_the_one_the_module_builds() -> None:
    tracked = json.loads((ROOT / "eval/benchmark/sources/held-out-judges.json").read_text(encoding="utf-8"))
    assert tracked == json.loads(json.dumps(summary(ROOT)[0]))


def test_the_held_out_caveat_names_the_other_judges_and_no_longer_says_it_has_one() -> None:
    caveat = HELD_OUT["caveat"]
    assert "Haiku graded all of those files again and Opus graded 214 of them" in caveat
    assert "Haiku and Opus graded the same files" not in caveat, "Opus graded 214 of the 916, not all of them"
    assert "keeps Sonnet's labels" in caveat and "held-out-judges headline" in caveat
    assert "The judge is one model" not in caveat
    assert "The judges are Claude models, not people (no person graded a file)" in caveat


def site(key: str) -> float:
    return SITE["numbers"][f"held-out-judges/{key}"]["value"]


def test_each_count_sits_under_the_label_that_says_which_judge_called_it_what() -> None:
    # rows Haiku, columns Sonnet in the figures; a swap of the two off-diagonal counts is the slip to catch
    assert site("haiku-and-sonnet-both-call-the-file-not-relevant") == 566
    assert site("haiku-and-sonnet-sonnet-calls-it-relevant-haiku-does-not") == 11
    assert site("haiku-and-sonnet-haiku-calls-it-relevant-sonnet-does-not") == 111
    assert site("haiku-and-sonnet-both-call-the-file-relevant") == 228
    assert (site("haiku-files-called-relevant"), site("sonnet-files-called-relevant")) == (339, 239)
    assert site("haiku-and-sonnet-pairs") == 916 and site("opus-fixed-tenth-pairs") == 103
    assert (site("opus-fixed-tenth-files-called-relevant"), site("sonnet-fixed-tenth-files-called-relevant")) == (
        14,
        19,
    )
    assert site("haiku-fixed-tenth-files-called-relevant") == 26
    assert site("opus-sided-with-sonnet-where-haiku-and-sonnet-differ") == 95
    assert site("opus-sided-with-haiku-where-haiku-and-sonnet-differ") == 27
    assert site("haiku-and-sonnet-differ-on-the-line-pairs") == 122
    assert (site("median-of-three-files-called-relevant"), site("median-of-three-files-that-become-relevant")) == (
        244,
        16,
    )
    assert site("median-of-three-files-that-stop-being-relevant") == 11


def test_the_interval_rows_put_the_low_end_below_the_estimate_and_the_high_end_above_it() -> None:
    expected = {
        "haiku-and-sonnet": ((0.867, 0.844, 0.889), (0.696, 0.646, 0.743)),
        "opus-and-sonnet": ((0.932, 0.874, 0.981), (0.749, 0.536, 0.912)),
        "opus-and-haiku": ((0.883, 0.816, 0.942), (0.636, 0.429, 0.807)),
    }
    for pair, (raw, kappa) in expected.items():
        for estimate, low, high, keys in (
            (
                *raw,
                (
                    "same-side-of-the-relevance-line",
                    "same-side-of-the-line-interval-low-end",
                    "same-side-of-the-line-interval-high-end",
                ),
            ),
            (
                *kappa,
                (
                    "cohen-s-kappa-on-the-line",
                    "kappa-on-the-line-interval-low-end",
                    "kappa-on-the-line-interval-high-end",
                ),
            ),
        ):
            got = [site(f"{pair}-{k}") for k in keys]
            assert got == [pytest.approx(v, abs=6e-4) for v in (estimate, low, high)], (pair, keys)
            assert got[1] < got[0] < got[2]


def test_the_lead_rows_are_ours_minus_the_other_tool_under_each_judges_labels() -> None:
    expected = {
        ("github-keywords", "sonnet", "ndcg-10"): 0.495,
        ("github-keywords", "sonnet", "recall-20"): 0.491,
        ("github-keywords", "haiku", "ndcg-10"): 0.484,
        ("github-keywords", "haiku", "recall-20"): 0.482,
        ("github-keywords", "median-of-three", "ndcg-10"): 0.484,
        ("github-keywords", "median-of-three", "recall-20"): 0.481,
        ("searchcode-keywords", "sonnet", "ndcg-10"): 0.518,
        ("searchcode-keywords", "sonnet", "recall-20"): 0.525,
        ("searchcode-keywords", "haiku", "ndcg-10"): 0.520,
        ("searchcode-keywords", "haiku", "recall-20"): 0.511,
        ("searchcode-keywords", "median-of-three", "ndcg-10"): 0.516,
        ("searchcode-keywords", "median-of-three", "recall-20"): 0.518,
    }
    for (tool, labels, metric), lead in expected.items():
        assert site(f"ours-minus-{tool}-under-{labels}-labels-{metric}") == pytest.approx(lead, abs=6e-4), (
            tool,
            labels,
        )
        ours = site(f"ours-under-{labels}-labels-{metric}")
        other = site(f"{tool}-under-{labels}-labels-{metric}")
        assert ours - other == pytest.approx(site(f"ours-minus-{tool}-under-{labels}-labels-{metric}"), abs=1e-12)

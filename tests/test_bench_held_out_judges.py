"""The second-judge round of the first held-out set, recomputed from tracked files alone: Haiku's and Opus's grades sit
beside Sonnet's published labels, and every agreement figure, every score under another judge's labels and `judges.json`
itself come from those three files. The tests read the real files; the refusals copy them to a temp folder first."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from engineering_corpus.bench.credibility import format_value
from engineering_corpus.bench.held_out import GITHUB, OURS, SEARCHCODE, SET_1, HeldOutError, load, score_tool
from engineering_corpus.bench.held_out_judges import (
    JUDGES,
    build,
    check,
    load_round,
    main,
    summary,
    write,
)
from engineering_corpus.bench.judge_agreement import in_audit, opus_wanted, pair_id

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "eval" / "benchmark" / "held-out"


def approx(value: float) -> Any:
    return pytest.approx(value, abs=6e-4)


@pytest.fixture(scope="module")
def figures() -> dict[str, Any]:
    """The round's figures from the real tracked files, built once: scoring the headline is the slow part."""
    return build(ROOT, provenance={})


def copy_tracked(tmp_path: Path) -> Path:
    """A root holding the first set's tracked inputs, to change one of them."""
    for name in ("eval/heldout_queries.toml", "eval/heldout_sources.json"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    folder = tmp_path / SET_1.folder
    folder.mkdir(parents=True)
    for source in FOLDER.glob("*.json"):
        if source.name != "manifest.json":
            shutil.copy(source, folder / source.name)
    return tmp_path


def edit(path: Path, change: Any) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def test_the_three_label_files_cover_the_pairs_each_judge_graded() -> None:
    result = load_round(ROOT)
    assert (len(result.sonnet), len(result.haiku), len(result.opus)) == (916, 916, 214)
    assert set(result.haiku) == set(result.sonnet), "Haiku graded the pairs Sonnet graded"
    assert {p: g for p, g in result.sonnet.items()} == {
        pair_id(q, f): g for q, files in load(ROOT).labels.items() for f, g in files.items()
    }, "Sonnet's grades are the published labels"


def test_the_opus_pairs_are_exactly_the_ones_the_rule_asks_for() -> None:
    result = load_round(ROOT)
    pairs = sorted(result.sonnet)
    assert set(result.opus) == opus_wanted(result.haiku, result.sonnet, pairs)
    audit = [p for p in pairs if in_audit(p)]
    cross = [p for p in pairs if (result.haiku[p] >= 2) != (result.sonnet[p] >= 2)]
    assert (len(cross), len(audit), len(set(cross) & set(audit)), len(result.opus)) == (122, 103, 11, 214)


def test_the_agreement_figures_are_the_ones_the_round_found(figures: dict[str, Any]) -> None:
    hs = figures["haiku_vs_sonnet"]
    assert hs["pairs"] == 916
    assert hs["line_table"] == [[566, 11], [111, 228]], "rows Haiku, columns Sonnet: not relevant, relevant"
    assert hs["grade_table"] == [[135, 3, 0, 0], [135, 293, 11, 0], [1, 108, 167, 20], [0, 2, 25, 16]]
    assert (approx(hs["raw_line"]), approx(hs["kappa_line"]), approx(hs["qwk"]), approx(hs["raw"])) == (
        0.867,
        0.696,
        0.743,
        0.667,
    )
    assert [approx(x) for x in hs["interval"]["kappa_line"]] == [0.646, 0.743]
    assert [approx(x) for x in hs["interval"]["raw_line"]] == [0.844, 0.889]
    assert {k: (v["pairs"], approx(v["kappa_line"])) for k, v in hs["by_source"].items()} == {
        "issue": (421, 0.698),
        "layout": (412, 0.699),
        "docs-index": (83, 0.648),
    }
    tenth = figures["opus_fixed_tenth"]
    assert tenth["pairs"] == 103
    assert tenth["vs_sonnet"]["line_table"] == [[83, 6], [1, 13]]
    assert tenth["vs_haiku"]["line_table"] == [[77, 12], [0, 14]]
    assert (approx(tenth["vs_sonnet"]["kappa_line"]), approx(tenth["vs_haiku"]["kappa_line"])) == (0.749, 0.636)
    assert [approx(x) for x in tenth["vs_sonnet"]["interval"]["kappa_line"]] == [0.536, 0.912]
    assert [approx(x) for x in tenth["vs_haiku"]["interval"]["kappa_line"]] == [0.429, 0.807]
    assert tenth["relevant"] == {"opus": 14, "sonnet": 19, "haiku": 26}
    assert figures["opus_cross_line"] == {"pairs": 122, "sided_with_sonnet": 95, "sided_with_haiku": 27}
    assert figures["relevant"] == {"haiku": 339, "sonnet": 239, "median": 244}
    assert figures["median"] == {"became_relevant": 16, "stopped_being_relevant": 11}


def test_the_published_headline_is_sonnets_and_under_the_other_labels_it_keeps_its_lead_and_order(
    figures: dict[str, Any],
) -> None:
    headline = figures["headline"]
    data = load(ROOT)
    for tool in (OURS, GITHUB, SEARCHCODE):
        published = score_tool(data, tool)["metrics"]
        assert headline["sonnet"][tool]["recall@20"] == published["recall@20"]
        assert headline["sonnet"][tool]["ndcg@10"] == published["ndcg@10"]
    assert (approx(headline["sonnet"][OURS]["recall@20"]), approx(headline["sonnet"][OURS]["ndcg@10"])) == (
        0.8933,
        0.7995,
    )
    assert (
        approx(headline["sonnet"][GITHUB]["ndcg@10"]) == 0.3050
        and approx(headline["sonnet"][SEARCHCODE]["ndcg@10"]) == 0.2817
    )
    assert (approx(headline["haiku"][OURS]["recall@20"]), approx(headline["haiku"][OURS]["ndcg@10"])) == (
        0.8805,
        0.8154,
    )
    assert (approx(headline["median"][OURS]["recall@20"]), approx(headline["median"][OURS]["ndcg@10"])) == (
        0.8890,
        0.7916,
    )
    assert approx(headline["haiku"][GITHUB]["ndcg@10"]) == 0.3312
    assert approx(headline["median"][SEARCHCODE]["ndcg@10"]) == 0.2756
    # the pre-registered rules: the lead over GitHub code search never below +0.20, the order of the three unchanged
    for labels in ("sonnet", "haiku", "median"):
        for metric in ("recall@20", "ndcg@10"):
            ranked = sorted((OURS, GITHUB, SEARCHCODE), key=lambda t, m=metric, k=labels: -headline[k][t][m])
            assert ranked == [OURS, GITHUB, SEARCHCODE], f"{labels} {metric}"
            assert headline[labels][OURS][metric] - headline[labels][GITHUB][metric] >= 0.20


def test_the_tracked_judges_file_is_what_the_label_files_give_and_carries_where_the_tokens_came_from() -> None:
    tracked = json.loads((FOLDER / JUDGES).read_text(encoding="utf-8"))
    assert tracked == build(ROOT, provenance=tracked["provenance"])
    provenance = tracked["provenance"]
    assert provenance["graded"] == "2026-11-26"
    assert set(provenance["judges"]) == {"haiku", "opus"}
    for judge in provenance["judges"].values():
        assert {"model", "runs", "pairs", "minutes", "input_tokens", "output_tokens"} <= set(judge)
    assert "not recomputable" in provenance["note"]


def test_the_command_checks_the_tracked_file_and_prints_the_tables(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check", "--root", str(ROOT)]) == 0
    assert "judges.json matches the three label files" in capsys.readouterr().out
    assert main(["--root", str(ROOT)]) == 0
    out = capsys.readouterr().out
    assert "Haiku against Sonnet" in out and "kappa on the line 0.696" in out


def test_a_changed_grade_makes_the_judges_file_stale_and_the_message_says_how_to_regenerate(tmp_path: Path) -> None:
    root = copy_tracked(tmp_path)
    first = next(iter(json.loads((FOLDER / "labels-haiku.json").read_text(encoding="utf-8")).items()))
    query, files = first
    file = next(iter(files))
    # 0 <-> 1 and 2 <-> 3: the grade moves and stays on its side of the line, so the pairs Opus must grade do not change
    edit(root / SET_1.folder / "labels-haiku.json", lambda d: d[query].__setitem__(file, d[query][file] ^ 1))
    problems = check(root)
    assert problems and JUDGES in problems[0]
    assert "python -m engineering_corpus.bench.held_out_judges write" in problems[-1]


def test_write_keeps_the_provenance_and_refuses_a_first_write_without_one(tmp_path: Path) -> None:
    root = copy_tracked(tmp_path)
    before = (root / SET_1.folder / JUDGES).read_text(encoding="utf-8")
    write(root)
    assert (root / SET_1.folder / JUDGES).read_text(encoding="utf-8") == before
    (root / SET_1.folder / JUDGES).unlink()
    with pytest.raises(HeldOutError, match="provenance"):
        write(root)


@pytest.mark.parametrize(
    ("name", "change", "words"),
    [
        ("labels-haiku.json", lambda d: d.pop(next(iter(d))), "Haiku"),  # a query's grades gone: pairs missing
        ("labels-haiku.json", lambda d: d.__setitem__("no-such-query", {"f": 1}), "unknown quer"),
        ("labels-haiku.json", lambda d: d[next(iter(d))].__setitem__("x/y.py", 2), "not graded by Sonnet"),
        ("labels-haiku.json", lambda d: d[next(iter(d))].__setitem__(next(iter(d[next(iter(d))])), 4), "0 to 3"),
        ("labels-opus.json", lambda d: d.pop(next(iter(d))), "Opus"),  # pairs the rule asks for have no grade
    ],
)
def test_a_label_file_that_does_not_fit_the_round_is_refused(
    tmp_path: Path, name: str, change: Any, words: str
) -> None:
    root = copy_tracked(tmp_path)
    edit(root / SET_1.folder / name, change)
    with pytest.raises(HeldOutError, match=words):
        load_round(root)


def test_opus_grades_for_pairs_the_rule_did_not_ask_for_are_refused(tmp_path: Path) -> None:
    root = copy_tracked(tmp_path)
    result = load_round(root)
    extra = next(p for p in sorted(result.sonnet) if p not in result.opus)
    query, file = result.pair_of[extra]
    edit(root / SET_1.folder / "labels-opus.json", lambda d: d.setdefault(query, {}).__setitem__(file, 2))
    with pytest.raises(HeldOutError, match="the rule did not ask for"):
        load_round(root)


def test_the_kit_source_holds_one_distinct_key_per_figure_and_every_unit_has_a_format() -> None:
    document, day = summary(ROOT)
    assert day == "2026-11-26" and document["schema"] == 1 and document["derived"] == []
    rows = document["figures"]
    keys = [row["key"] for row in rows]
    assert len(keys) == len(set(keys)) and all(keys)
    for row in rows:
        format_value(row["value"], row["unit"])
    by_key = {row["key"]: row["value"] for row in rows}
    assert by_key["haiku-and-sonnet-pairs"] == 916
    assert approx(by_key["haiku-and-sonnet-cohen-s-kappa-on-the-line"]) == 0.696
    assert by_key["opus-sided-with-sonnet-where-haiku-and-sonnet-differ"] == 95
    # the Sonnet rows of the headline are the published figures, not a second computation of them
    published = {
        row["key"]: row["value"]
        for row in json.loads((ROOT / "eval/benchmark/sources/held-out-score.json").read_text(encoding="utf-8"))[
            "figures"
        ]
    }
    assert by_key["ours-under-sonnet-labels-recall-20"] == published["ours-recall-20"]
    assert by_key["github-keywords-under-sonnet-labels-ndcg-10"] == published["github-keywords-ndcg-10"]
    assert by_key["searchcode-keywords-under-sonnet-labels-recall-20"] == published["searchcode-keywords-recall-20"]

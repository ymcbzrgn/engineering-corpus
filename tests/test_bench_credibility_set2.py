"""The second held-out set's way into the credibility kit: nothing is published until its tracked folder is there, then
one command publishes it, and the kit's check passes with no further edit."""

import hashlib
import json
import re
from pathlib import Path

import pytest

from engineering_corpus.bench import credibility
from engineering_corpus.bench.credibility import (
    SOURCE_DIR,
    TableSpec,
    _held_out2_summary,
    default_sources,
    default_specs,
    main,
    second_set_spec,
)
from engineering_corpus.bench.held_out import SET_2, HeldOutError, load, summary
from test_bench_held_out2 import recorded_set, second_set, write

ROOT = Path(__file__).resolve().parents[1]
KIT = "eval/benchmark/credibility.json"
META = "eval/benchmark/held-out2/meta.json"
JUDGE = "one Sonnet model, one grade 0 to 3 per file; a file graded 2 or 3 is relevant"


def edit_meta(root: Path, **changes: object) -> Path:
    """The fixture set with some meta fields changed."""
    meta = json.loads((root / META).read_text(encoding="utf-8"))
    write(root / META, {**meta, **changes})
    return root


def test_nothing_is_published_for_the_second_set_until_its_folder_is_tracked(tmp_path: Path) -> None:
    assert [s.id for s in default_specs(tmp_path)] == [s.id for s in default_specs()]
    assert "held-out-2" not in [s.id for s in default_specs()]
    assert [s.name for s in default_sources(tmp_path)] == [s.name for s in credibility.SOURCES]
    root = second_set(tmp_path)
    assert [s.id for s in default_specs(root)] == [*(s.id for s in default_specs()), "held-out-2"]
    assert [s.name for s in default_sources(root)] == [*(s.name for s in credibility.SOURCES), "held-out2-score.json"]


def test_the_second_sets_headline_is_final_reads_the_table_source_and_dates_itself_from_the_meta(
    tmp_path: Path,
) -> None:
    spec = second_set_spec(second_set(tmp_path))
    assert spec.id == "held-out-2" and spec.status == "final" and spec.model == ""
    assert spec.tables == (TableSpec(f"{SOURCE_DIR}/held-out2-score.json"),)
    assert (spec.recorded_on, spec.graded_on) == ("2026-11-16", "2026-11-17")
    assert spec.title == "Held-out, second set: 2 queries, answers recorded 2026-11-16 before any change made from them"


def test_its_caveat_says_how_the_queries_were_made_the_spent_first_set_and_the_five_arms_and_never_who_wrote_them(
    tmp_path: Path,
) -> None:
    caveat = second_set_spec(second_set(tmp_path)).caveat
    for words in (
        "one for each of 1 public issue and 1 documentation page drawn at random from the indexed projects",
        "Each query was written from its item alone",
        "recorded on 2026-11-16 and graded on 2026-11-17, before any change made from these queries",
        "first held-out set",
        "spent for tuning",
        JUDGE,
        "semantic list alone",
        "keyword list alone",
        "thirty-two combinations",
        "upstream HEAD",
        "pinned commit",
        "unjudged@20",
        "either way",
        "small samples, not rates",
    ):
        assert words in caveat, words
    # The rule of the launch text: how the queries were made, never who wrote them; and no claim the set cannot back.
    assert not re.search(r"\b(wrote|written by|human|agent|claude|author)", caveat, re.IGNORECASE)
    for banned in ("never tuned", "never used", "lower bound", "\u2014", "\u2013"):
        assert banned not in caveat, banned


def test_a_dropped_query_and_a_second_recording_day_are_said_plainly(tmp_path: Path) -> None:
    root = edit_meta(second_set(tmp_path), dropped=["q2"], recorded=["2026-11-16", "2026-11-17"])
    spec = second_set_spec(root)
    assert spec.recorded_on == "2026-11-17", "the day by which every answer was recorded"
    assert "answers recorded 2026-11-16 to 2026-11-17 before any change" in spec.title
    assert "recorded on 2026-11-16 and 2026-11-17 and graded on 2026-11-17" in spec.caveat
    assert "One query's proof is gone at the upstream HEAD, so every score is also given on the 1 query" in spec.caveat
    clean = second_set_spec(second_set(tmp_path / "again")).caveat
    assert "is gone at the upstream HEAD" not in clean and "Every proof is still at the upstream HEAD" in clean


def test_a_meta_without_a_judge_or_with_a_bad_recording_day_is_refused(tmp_path: Path) -> None:
    root = second_set(tmp_path)
    meta = json.loads((root / META).read_text(encoding="utf-8"))
    write(root / META, {key: value for key, value in meta.items() if key != "judge"})
    with pytest.raises(HeldOutError, match="judge"):
        load(root, SET_2)
    for index, bad in enumerate((["16 Nov"], [], "2026-11-16")):
        other = edit_meta(second_set(tmp_path / f"bad{index}"), recorded=bad)
        with pytest.raises(HeldOutError, match="recorded"):
            load(other, SET_2)


def test_one_command_publishes_the_second_set_and_the_check_passes_with_no_further_edit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = second_set(tmp_path)
    (root / "README.md").write_text("# Benchmark\n", encoding="utf-8")
    monkeypatch.setattr(credibility, "SOURCES", ())
    monkeypatch.setattr(credibility, "_launch_specs", lambda: ())
    monkeypatch.setattr(credibility, "README_BLOCKS", ())
    monkeypatch.setattr(credibility, "README_ROWS", {})
    argv = ["--root", str(root), "--out", KIT, "--readme", "README.md"]
    assert main(argv) == 0
    assert "1 headlines" in capsys.readouterr().out
    assert main([*argv, "--check"]) == 0
    kit = json.loads((root / KIT).read_text(encoding="utf-8"))
    held = kit["headlines"][0]
    assert (held["id"], held["status"]) == ("held-out-2", "final")
    assert (held["recordedOn"], held["gradedOn"]) == ("2026-11-16", "2026-11-17")
    keys = {m["key"] for m in held["metrics"]}
    for key in ("ours-recall-20", "semantic-list-alone-ndcg-10", "keyword-list-alone-mrr", "worlds"):
        assert key in keys, key
    assert {m["source"]["date"] for m in held["metrics"]} == {"2026-11-17"}, "one day for every number of the headline"
    site = json.loads((root / "eval/benchmark/credibility-site.json").read_text(encoding="utf-8"))
    assert site["headlines"]["held-out-2"]["gradedOn"] == "2026-11-17"
    assert "held-out-2/ours-recall-20" in site["numbers"]
    published = root / SOURCE_DIR / "held-out2-score.json"
    assert json.loads(published.read_text(encoding="utf-8")) == summary(root, SET_2)[0]


def test_the_folder_of_the_second_set_and_its_published_source_come_together_and_agree() -> None:
    """The kit's check re-reads the tracked copy only, so this is the net under a grade changed after publishing: the
    copy must be what the folder computes. Until the set is tracked, neither exists."""
    folder, copy = ROOT / "eval/benchmark/held-out2", ROOT / SOURCE_DIR / "held-out2-score.json"
    assert folder.is_dir() == copy.is_file(), "a tracked folder with no published source, or a source with no folder"
    if copy.is_file():
        assert json.loads(copy.read_text(encoding="utf-8")) == _held_out2_summary(ROOT)[0]


DIGEST = re.compile(r"sha256 is ([0-9a-f]{64})")


def test_a_recorded_set_is_published_as_counts_with_its_title_saying_the_grades_come_after_launch(
    tmp_path: Path,
) -> None:
    root = recorded_set(tmp_path)
    assert [s.id for s in default_specs(root)][-1] == "held-out-2"
    assert [s.name for s in default_sources(root)][-1] == "held-out2-score.json"
    spec = second_set_spec(root)
    assert (
        spec.status == "final"
        and spec.model == ""
        and spec.tables == (TableSpec(f"{SOURCE_DIR}/held-out2-score.json"),)
    )
    assert spec.title == "Held-out, second set: 2 queries, answers recorded 2026-11-19, graded after launch"
    assert (spec.recorded_on, spec.graded_on) == ("2026-11-19", ""), "no grading day exists yet"
    document, day = _held_out2_summary(root)
    assert day == "2026-11-19" and any(row["key"] == "ours-queries-answered" for row in document["figures"])


def test_the_recorded_caveat_gives_the_digest_of_the_frozen_answers_and_says_no_score_exists(tmp_path: Path) -> None:
    root = recorded_set(tmp_path)
    caveat = second_set_spec(root).caveat
    digest = DIGEST.search(caveat)
    assert digest is not None
    answers = (root / "eval" / "benchmark" / "held-out2" / "answers.json").read_bytes()
    assert digest[1] == hashlib.sha256(answers).hexdigest()
    for words in (
        "one for each of 1 public issue and 1 documentation page drawn at random from the indexed projects",
        "Each query was written from its item alone",
        "recorded on 2026-11-19",
        "before any change made from these queries",
        "semantic list alone",
        "keyword list alone",
        "Nothing is graded yet and no score is shown",
        "after the launch",
        "the scores will be published here whichever way they fall",
        "first held-out set",
        "spent for tuning",
    ):
        assert words in caveat, words
    assert not re.search(r"\b(wrote|written by|human|agent|claude|author)", caveat, re.IGNORECASE)
    for banned in ("never tuned", "never used", "lower bound", "\u2014", "\u2013"):
        assert banned not in caveat, banned


def test_a_recorded_set_publishes_by_one_command_and_a_changed_answer_breaks_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = recorded_set(tmp_path)
    (root / "README.md").write_text("# Benchmark\n", encoding="utf-8")
    monkeypatch.setattr(credibility, "SOURCES", ())
    monkeypatch.setattr(credibility, "_launch_specs", lambda: ())
    monkeypatch.setattr(credibility, "README_BLOCKS", ())
    monkeypatch.setattr(credibility, "README_ROWS", {})
    argv = ["--root", str(root), "--out", KIT, "--readme", "README.md"]
    assert main(argv) == 0
    assert main([*argv, "--check"]) == 0
    kit = json.loads((root / KIT).read_text(encoding="utf-8"))
    held = kit["headlines"][0]
    assert (held["id"], held["status"], held["recordedOn"]) == ("held-out-2", "final", "2026-11-19")
    assert "gradedOn" not in held
    keys = {m["key"] for m in held["metrics"]}
    assert {"ours-queries-answered", "github-keywords-files-in-the-first-ten", "queries-total"} <= keys
    assert not any(word in key for key in keys for word in ("recall", "ndcg", "mrr", "unjudged", "worlds"))
    site = json.loads((root / "eval/benchmark/credibility-site.json").read_text(encoding="utf-8"))
    assert site["headlines"]["held-out-2"]["recordedOn"] == "2026-11-19"
    assert "gradedOn" not in site["headlines"]["held-out-2"]
    answers = root / "eval/benchmark/held-out2/answers.json"
    changed = json.loads(answers.read_text(encoding="utf-8"))
    changed["engineering-corpus"]["q1"] = list(reversed(changed["engineering-corpus"]["q1"]))
    write(answers, changed)
    assert main([*argv, "--check"]) == 1, "a frozen answer that changed is a drift the check names"
    assert "is not what the specs build" in capsys.readouterr().err

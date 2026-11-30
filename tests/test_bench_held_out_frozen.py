"""The held-out sets are frozen like the gate's queries are: each set's folder holds a manifest of what its numbers
rest on (queries, sources, pins, every tool's answers, the grades), hashed as parsed content, and a check that fails
when one moves without the manifest being regenerated on purpose. The tests copy the tracked inputs to a temp folder
to change one at a time; the last ones check the real files."""

import json
import re
import shutil
from pathlib import Path

import pytest

from engineering_corpus.bench import frozen
from engineering_corpus.bench.held_out import SET_1, SET_2
from engineering_corpus.bench.held_out_frozen import (
    REGENERATE,
    check,
    inputs,
    main,
    manifest_digest,
    write,
)

ROOT = Path(__file__).resolve().parents[1]
DAY = "2026-11-26"
INPUTS = (
    "eval/heldout_queries.toml",
    "eval/heldout_sources.json",
    "eval/heldout2_queries.toml",
    "eval/heldout2_sources.json",
    "eval/heldout2/frame.json",
)


def copy_inputs(tmp_path: Path) -> Path:
    """A root with the tracked inputs of both sets (and no manifest), to change one of them."""
    for name in INPUTS:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    for spec in (SET_1, SET_2):
        folder = tmp_path / spec.folder
        folder.mkdir(parents=True)
        for source in (ROOT / spec.folder).glob("*.json"):
            if source.name != "manifest.json":
                shutil.copy(source, folder / source.name)
    return tmp_path


def frozen_copy(tmp_path: Path) -> Path:
    root = copy_inputs(tmp_path)
    for spec in (SET_1, SET_2):
        write(root, spec, frozen_on=DAY)
    return root


def edit_json(path: Path, change) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def test_a_fresh_freeze_of_each_set_checks_clean(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    for spec in (SET_1, SET_2):
        assert check(root, spec) == [], spec.folder
        assert isinstance(manifest_digest(root, spec), str)


def test_the_first_set_is_final_and_the_second_is_recorded_until_its_grades_exist(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    first = json.loads((root / SET_1.folder / "manifest.json").read_text(encoding="utf-8"))
    second = json.loads((root / SET_2.folder / "manifest.json").read_text(encoding="utf-8"))
    assert (first["status"], second["status"]) == ("final", "recorded")
    assert first["components"]["labels"]["grades"] == 916 and first["components"]["labels"]["queries"] == 58
    assert second["components"]["labels"] is None and second["components"]["post-pin"] is None
    assert first["frozen_on"] == second["frozen_on"] == DAY and first["set"] == 1 and second["set"] == 2


def test_the_manifest_holds_counts_pins_and_digests_and_no_text(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    parts = json.loads((root / SET_1.folder / "manifest.json").read_text(encoding="utf-8"))["components"]
    assert parts["queries"]["count"] == 58 and parts["queries"]["kinds"] == {"docs-index": 5, "issue": 24, "layout": 29}
    assert parts["sources"]["count"] == 58 and len(parts["pins"]["commits"]) == 13
    assert parts["answers"]["tools"]["engineering-corpus"] == {"queries": 58, "files": 1160}
    assert all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in parts["pins"]["commits"].values())
    assert all(re.fullmatch(r"[0-9a-f]{64}", part["sha256"]) for part in parts.values() if part)
    text = (root / SET_1.folder / "manifest.json").read_text(encoding="utf-8")
    assert "github.com/" not in text, "no file path of a third party's repository belongs in the manifest"


def test_the_first_set_freezes_the_second_judges_grades_and_the_judges_file_and_the_second_set_has_none(
    tmp_path: Path,
) -> None:
    root = frozen_copy(tmp_path)
    first = json.loads((root / SET_1.folder / "manifest.json").read_text(encoding="utf-8"))["components"]
    second = json.loads((root / SET_2.folder / "manifest.json").read_text(encoding="utf-8"))["components"]
    assert (first["labels-haiku"]["grades"], first["labels-haiku"]["queries"]) == (916, 58)
    assert (first["labels-opus"]["grades"], first["labels-opus"]["queries"]) == (214, 57)
    assert first["judges"]["file"] == "eval/benchmark/held-out/judges.json"
    assert all(
        re.fullmatch(r"[0-9a-f]{64}", first[name]["sha256"]) for name in ("labels-haiku", "labels-opus", "judges")
    )
    assert not {"labels-haiku", "labels-opus", "judges"} & set(second), "a set without them keeps the digest it had"


def regrade_first(data: dict) -> None:
    """The first file of the first query gets another grade (0 and 1, 2 and 3 swap)."""
    by_file = data[sorted(data)[0]]
    name = sorted(by_file)[0]
    by_file[name] ^= 1


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("labels-haiku", regrade_first),
        ("labels-opus", regrade_first),
        ("judges", lambda d: d["haiku_vs_sonnet"].__setitem__("pairs", 915)),
    ],
)
def test_a_changed_second_judge_grade_or_judges_file_is_refused(tmp_path: Path, name: str, change) -> None:
    root = frozen_copy(tmp_path)
    edit_json(root / SET_1.folder / f"{name}.json", change)
    problems = check(root, SET_1)
    assert any(line.startswith(f"{name}:") for line in problems) and problems[-1] == REGENERATE
    assert check(root, SET_2) == [], "the other set is untouched"


def test_the_second_sets_pins_come_from_its_frame(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    parts = json.loads((root / SET_2.folder / "manifest.json").read_text(encoding="utf-8"))["components"]
    frame = json.loads((root / "eval/heldout2/frame.json").read_text(encoding="utf-8"))["repos"]
    assert parts["pins"]["commits"] == {repo: info["pin"] for repo, info in sorted(frame.items())}
    assert parts["queries"]["count"] == 40 and parts["answers"]["tools"]["github"]["queries"] == 40


def test_a_changed_grade_is_refused_and_the_message_ends_with_the_way_out(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)

    def regrade(data: dict) -> None:
        by_file = data[sorted(data)[0]]
        name = sorted(by_file)[0]
        by_file[name] = 3 - by_file[name]

    edit_json(root / SET_1.folder / "labels.json", regrade)
    problems = check(root, SET_1)
    assert any(line.startswith("labels:") for line in problems) and problems[-1] == REGENERATE
    assert check(root, SET_2) == [], "the other set is untouched"


def test_a_reordered_or_changed_answer_is_refused(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    edit_json(root / SET_1.folder / "answers.json", lambda d: d["github"]["ag-doctor"].reverse())
    assert any(line.startswith("answers:") for line in check(root, SET_1))
    root2 = frozen_copy(tmp_path / "again")
    edit_json(root2 / SET_2.folder / "answers.json", lambda d: d["searchcode"].popitem())
    assert any(line.startswith("answers:") for line in check(root2, SET_2))


def test_a_changed_query_proof_or_text_is_refused_but_a_comment_is_not(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    path = root / SET_1.queries
    original = path.read_text(encoding="utf-8")
    path.write_text("# a new comment\n\n" + original + "\n# another\n", encoding="utf-8")
    assert check(root, SET_1) == [], "a comment or a blank line moves nothing"
    path.write_text(
        original.replace("rotate through a list of proxies", "cycle through some proxies", 1), encoding="utf-8"
    )
    assert any(line.startswith("queries:") for line in check(root, SET_1))
    path.write_text(original.replace("proxy_rotation.py", "proxy_rotator.py", 1), encoding="utf-8")
    assert any(line.startswith("queries:") for line in check(root, SET_1))


def test_a_changed_pin_or_source_is_refused(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    path = root / SET_1.queries
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("bytedance/deer-flow@35656d6a", "bytedance/deer-flow@45656d6a", 1), encoding="utf-8")
    assert any(line.startswith("pins:") for line in check(root, SET_1))
    path.write_text(text, encoding="utf-8")
    edit_json(root / SET_1.sources, lambda d: d["sc-proxy-rotate"].update(source="issue d4vinci/scrapling#216"))
    assert any(line.startswith("sources:") for line in check(root, SET_1))
    root2 = frozen_copy(tmp_path / "again")
    edit_json(root2 / "eval/heldout2/frame.json", lambda d: d["repos"]["bytedance/deer-flow"].update(pin="0" * 40))
    assert any(line.startswith("pins:") for line in check(root2, SET_2))


def test_a_changed_meta_is_refused(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    edit_json(root / SET_1.folder / "meta.json", lambda d: d.update(graded="2026-11-14"))
    assert any(line.startswith("meta:") for line in check(root, SET_1))


def test_a_hand_edited_digest_or_status_is_refused(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    manifest = root / SET_1.folder / "manifest.json"
    edit_json(manifest, lambda d: d.update(digest="0" * 64))
    assert any("digest" in line and "components" in line for line in check(root, SET_1))
    root2 = frozen_copy(tmp_path / "again")
    edit_json(root2 / SET_2.folder / "manifest.json", lambda d: d.update(status="final"))
    assert any("status" in line for line in check(root2, SET_2))


def test_grades_appearing_in_a_recorded_set_move_it_to_a_new_freeze_on_purpose(tmp_path: Path) -> None:
    root = frozen_copy(tmp_path)
    shutil.copy(root / SET_1.folder / "labels.json", root / SET_2.folder / "labels.json")
    problems = check(root, SET_2)
    assert problems and problems[-1] == REGENERATE
    assert any("labels" in line for line in problems)


def test_a_missing_manifest_or_input_is_said_and_never_passes(tmp_path: Path) -> None:
    root = copy_inputs(tmp_path)
    problems = check(root, SET_1)
    assert "no manifest" in problems[0] and problems[-1] == REGENERATE
    write(root, SET_1, frozen_on=DAY)
    (root / SET_1.folder / "answers.json").unlink()
    with pytest.raises(Exception, match=r"answers\.json"):
        check(root, SET_1)


def test_a_set_with_no_pins_in_its_header_is_refused(tmp_path: Path) -> None:
    root = copy_inputs(tmp_path)
    path = root / SET_1.queries
    path.write_text(re.sub(r"(?m)^#\s+\S+/\S+@[0-9a-f]{40}\n", "", path.read_text(encoding="utf-8")), encoding="utf-8")
    with pytest.raises(Exception, match="pinned"):
        write(root, SET_1, frozen_on=DAY)


def test_freezing_a_held_out_set_never_touches_the_gates_manifest_or_labels(tmp_path: Path) -> None:
    root = copy_inputs(tmp_path)
    gate = root / "eval" / "benchmark"
    gate.mkdir(parents=True, exist_ok=True)
    for name in ("manifest.json", "labels.json", "keywords.json"):
        (gate / name).write_text('{"sentinel": 1}\n', encoding="utf-8")
    for spec in (SET_1, SET_2):
        write(root, spec, frozen_on=DAY)
    for name in ("manifest.json", "labels.json", "keywords.json"):
        assert (gate / name).read_text(encoding="utf-8") == '{"sentinel": 1}\n'


def test_the_command_checks_both_sets_by_default_and_exits_one_on_drift(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = copy_inputs(tmp_path)
    assert main(["write", "--root", str(root), "--frozen-on", DAY]) == 0
    capsys.readouterr()
    assert main(["check", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "held-out set 1" in out and "held-out set 2" in out and "match" in out
    edit_json(root / SET_1.folder / "labels.json", lambda d: d.pop(sorted(d)[0]))
    assert main(["check", "--root", str(root)]) == 1
    assert REGENERATE in capsys.readouterr().err
    assert main(["check", "--root", str(root), "--set", "2"]) == 0


def test_the_inputs_function_is_deterministic_and_set_specific(tmp_path: Path) -> None:
    root = copy_inputs(tmp_path)
    assert inputs(root, SET_1) == inputs(root, SET_1)
    assert inputs(root, SET_1)["queries"]["sha256"] != inputs(root, SET_2)["queries"]["sha256"]


def test_the_tracked_manifests_match_the_tracked_inputs() -> None:
    for spec in (SET_1, SET_2):
        assert (ROOT / spec.folder / "manifest.json").is_file(), f"{spec.folder}/manifest.json is not tracked"
        assert check(ROOT, spec) == [], f"{spec.folder}: run `python -m engineering_corpus.bench.held_out_frozen check`"


def test_the_gates_digest_stays_what_the_published_reports_name() -> None:
    # The held-out freeze is separate on purpose: the gate manifest's digest is in every published report, so adding
    # a component to it would make every one stale. If the gate is regenerated on purpose, update this with it.
    assert frozen.manifest_digest(ROOT) == "e93991adb2d96cf29da651010f43d4a5321f91e0b974f7fd843f42209057704b"

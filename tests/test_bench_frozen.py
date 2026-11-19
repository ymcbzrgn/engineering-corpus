"""The benchmark is checkably reproducible: its inputs are frozen in a manifest, and a test
fails when one changes without the manifest being regenerated on purpose. The mini repos here are written to a temp
folder; the last tests check the real files."""

import json
import re
from pathlib import Path

import pytest

from engineering_corpus.bench import forms, public
from engineering_corpus.bench import frozen as frozen_module
from engineering_corpus.bench.frozen import REGENERATE, check, inputs, main, manifest_digest, write

ROOT = Path(__file__).resolve().parents[1]
PIN_A = "a" * 40
PIN_B = "b" * 40

GATE = """\
# the gate
[[queries]]
id = "q-a1"
query = "verify the signature of a signed value"
relevant = ["github.com/a/one/src/sign.py"]
stratum = "how-to"

[[queries]]
id = "q-b1"
query = "walk a directory tree recursively"
relevant = ["github.com/b/two/src/walk.rs", "github.com/b/two/src/lib.rs"]
stratum = "identifier"

[[queries]]
id = "q-cross"
query = "sign values and walk a tree"
relevant = ["github.com/a/one/src/sign.py", "github.com/b/two/src/walk.rs"]
stratum = "cross-repo"
"""
TURKISH = """\
[[queries]]
id = "q-tr"
query = "how to load a configuration file"
relevant = ["github.com/a/one/src/config.py"]
stratum = "turkish"
"""
PINS = f"""\
[[repos]]
url = "https://github.com/a/one"
default_branch = "main"
licence = "MIT"
commit = "{PIN_A}"

[[repos]]
url = "https://github.com/b/two"
default_branch = "main"
licence = "MIT"
commit = "{PIN_B}"
"""
LABELS = {"q-a1": {"github.com/a/one/src/sign.py": 3, "github.com/a/one/src/other.py": 1}}


@pytest.fixture
def mini(tmp_path: Path) -> Path:
    (tmp_path / "eval").mkdir()
    (tmp_path / "bakeoff").mkdir()
    (tmp_path / "eval" / "bakeoff_gate.toml").write_text(GATE, encoding="utf-8")
    (tmp_path / "eval" / "bakeoff_turkish_en.toml").write_text(TURKISH, encoding="utf-8")
    (tmp_path / "bakeoff" / "corpus.toml").write_text(PINS, encoding="utf-8")
    return tmp_path


@pytest.fixture
def frozen_mini(mini: Path) -> Path:
    write(mini, frozen_on="2026-11-12")
    return mini


def test_a_fresh_freeze_checks_clean_and_records_what_it_froze(frozen_mini: Path):
    assert check(frozen_mini) == []
    manifest = json.loads((frozen_mini / "eval" / "benchmark" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "provisional"
    assert manifest["frozen_on"] == "2026-11-12"
    queries = manifest["components"]["queries"]
    assert (queries["count"], queries["track_a"], queries["track_b"]) == (4, 3, 1)
    assert queries["strata"] == {"cross-repo": 1, "how-to": 1, "identifier": 1, "turkish": 1}
    assert manifest["components"]["pins"]["commits"] == {"github.com/a/one": PIN_A, "github.com/b/two": PIN_B}
    keywords = json.loads((frozen_mini / "eval" / "benchmark" / "keywords.json").read_text(encoding="utf-8"))
    assert keywords["q-a1"] == forms.keywords("verify the signature of a signed value")
    assert set(keywords) == {"q-a1", "q-b1", "q-cross", "q-tr"}
    assert manifest["components"]["labels"] is None


def test_the_request_sets_of_every_tool_form_and_track_are_frozen(frozen_mini: Path):
    manifest = json.loads((frozen_mini / "eval" / "benchmark" / "manifest.json").read_text(encoding="utf-8"))
    requests = manifest["components"]["requests"]
    assert set(requests) == {
        "A/engineering-corpus/query",
        "A/sourcegraph/keywords",
        "A/sourcegraph/query",
        "A/searchcode/keywords",
        "A/searchcode/query",
        "A/github/keywords",
        "A/github/query",
        "B/engineering-corpus/query",
        "B/sourcegraph/keywords",
        "B/sourcegraph/query",
        "B/searchcode/keywords",
        "B/searchcode/query",
        "B/github/keywords",
        "B/github/query",
    }
    assert requests["A/github/query"]["requests"] == 3
    assert requests["B/github/query"]["requests"] == 1
    assert requests["B/searchcode/query"]["method"] == "round-robin"
    assert requests["B/sourcegraph/query"]["method"] == "native"


def test_a_comment_or_a_blank_line_does_not_trip_the_check_but_a_changed_relevant_list_does(frozen_mini: Path):
    gate = frozen_mini / "eval" / "bakeoff_gate.toml"
    gate.write_text("# a new comment\n\n" + GATE.replace("# the gate\n", ""), encoding="utf-8")
    assert check(frozen_mini) == []
    gate.write_text(
        GATE.replace(
            '"github.com/a/one/src/sign.py"]\nstratum = "how-to"', '"github.com/a/one/src/x.py"]\nstratum = "how-to"'
        ),
        encoding="utf-8",
    )
    problems = check(frozen_mini)
    assert any("queries" in line for line in problems)


def test_a_changed_query_text_a_pin_or_a_stratum_is_named(frozen_mini: Path):
    gate = frozen_mini / "eval" / "bakeoff_gate.toml"
    gate.write_text(GATE.replace("verify the signature", "check the signature"), encoding="utf-8")
    assert any("queries" in line for line in check(frozen_mini))
    gate.write_text(GATE, encoding="utf-8")
    assert check(frozen_mini) == []
    pins = frozen_mini / "bakeoff" / "corpus.toml"
    pins.write_text(PINS.replace(PIN_A, "c" * 40), encoding="utf-8")
    assert any("pins" in line for line in check(frozen_mini))
    pins.write_text(PINS, encoding="utf-8")
    gate.write_text(GATE.replace('stratum = "how-to"', 'stratum = "config-docs"'), encoding="utf-8")
    assert any("queries" in line for line in check(frozen_mini))


def test_a_changed_track_count_is_named(frozen_mini: Path):
    gate = frozen_mini / "eval" / "bakeoff_gate.toml"
    extra = GATE + '\n[[queries]]\nid = "q-new"\nquery = "another one"\nrelevant = ["github.com/a/one/src/n.py"]\n'
    gate.write_text(extra, encoding="utf-8")
    problems = check(frozen_mini)
    assert any("queries" in line and "5" in line for line in problems)


def test_a_keyword_form_edited_by_hand_or_a_changed_keyword_rule_is_caught(
    frozen_mini: Path, monkeypatch: pytest.MonkeyPatch
):
    keywords = frozen_mini / "eval" / "benchmark" / "keywords.json"
    data = json.loads(keywords.read_text(encoding="utf-8"))
    data["q-a1"] = "hand tuned words"
    keywords.write_text(json.dumps(data), encoding="utf-8")
    assert any("keywords" in line for line in check(frozen_mini))
    write(frozen_mini, frozen_on="2026-11-12")
    assert check(frozen_mini) == []
    monkeypatch.setattr(forms, "MAX_TERMS", 2)
    assert any("keywords" in line for line in check(frozen_mini))


def test_a_changed_request_builder_is_caught_because_the_requests_are_frozen_not_just_the_files(
    frozen_mini: Path, monkeypatch: pytest.MonkeyPatch
):
    original = public.github_request

    def changed(query, form, *, repo=None):
        request = original(query, form, repo=repo)
        return {**request, "args": {**request["args"], "perPage": 5}}

    monkeypatch.setattr(public, "github_request", changed)
    problems = check(frozen_mini)
    assert any("requests" in line and "github" in line for line in problems)
    assert not any("sourcegraph" in line for line in problems)
    # It names which request sets moved, not their digests.
    assert "requests: A/github/query changed" in problems


def test_the_failure_names_the_command_that_regenerates_and_says_published_numbers_go_stale(frozen_mini: Path):
    (frozen_mini / "eval" / "bakeoff_gate.toml").write_text(
        GATE.replace("walk a directory", "walk a folder"), encoding="utf-8"
    )
    problems = check(frozen_mini)
    assert problems[-1] == REGENERATE
    assert "python -m engineering_corpus.bench.frozen write" in REGENERATE
    assert "stale" in REGENERATE


def test_the_labels_are_frozen_once_given_and_the_manifest_stays_provisional_until_said_final(
    mini: Path, tmp_path_factory
):
    source = tmp_path_factory.mktemp("qrels") / "qrels.json"
    source.write_text(json.dumps(LABELS), encoding="utf-8")
    write(mini, labels=source, frozen_on="2026-11-12")
    assert check(mini) == []
    manifest = json.loads((mini / "eval" / "benchmark" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "provisional"
    assert manifest["components"]["labels"]["queries"] == 1
    assert manifest["components"]["labels"]["grades"] == 2
    labels = mini / "eval" / "benchmark" / "labels.json"
    assert json.loads(labels.read_text(encoding="utf-8")) == LABELS
    changed = {**LABELS, "q-a1": {"github.com/a/one/src/sign.py": 2}}
    labels.write_text(json.dumps(changed), encoding="utf-8")
    assert any("labels" in line for line in check(mini))
    write(mini, labels=source, status="final", frozen_on="2026-11-13")
    manifest = json.loads((mini / "eval" / "benchmark" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "final"
    with pytest.raises(ValueError, match="status"):
        write(mini, status="draft", frozen_on="2026-11-13")


def edit_manifest(root: Path, **changes: object) -> None:
    path = root / "eval" / "benchmark" / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.update(changes)
    path.write_text(json.dumps(manifest), encoding="utf-8")


def test_a_changed_scoring_rule_is_caught(frozen_mini: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(frozen_module, "RELEVANT_GRADE", 3)
    assert any(line.startswith("scoring:") for line in check(frozen_mini))


def test_a_manifest_edited_by_hand_is_caught_even_when_its_components_still_match(frozen_mini: Path):
    """The digest goes into every report, so a hand-edited one would let a number name inputs it never had."""
    edit_manifest(frozen_mini, digest="0" * 64)
    problems = check(frozen_mini)
    assert any("digest" in line for line in problems)
    assert problems[-1] == REGENERATE
    assert manifest_digest(frozen_mini) == "0" * 64  # what a report would carry: the reason the check matters


def test_the_status_must_be_known_and_final_needs_frozen_labels(frozen_mini: Path):
    edit_manifest(frozen_mini, status="final")
    assert any("status" in line and "labels" in line for line in check(frozen_mini))
    edit_manifest(frozen_mini, status="draft")
    assert any("status" in line and "draft" in line for line in check(frozen_mini))


def test_a_manifest_without_components_is_not_a_freeze(frozen_mini: Path):
    path = frozen_mini / "eval" / "benchmark" / "manifest.json"
    path.write_text(json.dumps({"schema": 1}), encoding="utf-8")
    problems = check(frozen_mini)
    assert any("no components" in line for line in problems)
    assert problems[-1] == REGENERATE


def test_labels_that_are_not_grades_are_refused(mini: Path, tmp_path: Path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"q-a1": {"github.com/a/one/src/sign.py": "high"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="labels"):
        write(mini, labels=bad, frozen_on="2026-11-12")


def test_the_manifest_digest_follows_the_frozen_inputs_and_is_none_without_a_manifest(mini: Path):
    assert manifest_digest(mini) is None
    write(mini, frozen_on="2026-11-12")
    first = manifest_digest(mini)
    assert re.fullmatch(r"[0-9a-f]{64}", first or "")
    write(mini, frozen_on="2026-11-20")
    assert manifest_digest(mini) == first  # the date is not an input
    (mini / "eval" / "bakeoff_gate.toml").write_text(
        GATE.replace("walk a directory", "walk a folder"), encoding="utf-8"
    )
    write(mini, frozen_on="2026-11-20")
    assert manifest_digest(mini) != first


def test_inputs_hold_what_the_manifest_records(mini: Path):
    parts = inputs(mini)
    assert set(parts) == {"queries", "keywords", "pins", "requests", "labels", "scoring"}
    assert parts["scoring"]["tokenizer"] == "o200k_base"
    assert parts["scoring"]["metrics"] == ["recall@20", "ndcg@10", "mrr"]
    assert parts["scoring"]["judge_depth"] == 10


def test_the_commands_check_and_write_and_say_what_moved(mini: Path, capsys: pytest.CaptureFixture[str]):
    assert main(["check", "--root", str(mini)]) == 1
    assert "no manifest" in capsys.readouterr().err
    assert main(["write", "--root", str(mini)]) == 0
    assert "provisional" in capsys.readouterr().out
    assert main(["check", "--root", str(mini)]) == 0
    assert "4 queries" in capsys.readouterr().out
    (mini / "eval" / "bakeoff_gate.toml").write_text(
        GATE.replace("walk a directory", "walk a folder"), encoding="utf-8"
    )
    assert main(["check", "--root", str(mini)]) == 1
    err = capsys.readouterr().err
    assert "queries" in err
    assert "stale" in err
    labels = mini / "labels-in.json"
    labels.write_text(json.dumps(LABELS), encoding="utf-8")
    assert main(["write", "--root", str(mini), "--labels", str(labels), "--status", "final"]) == 0
    assert "final" in capsys.readouterr().out
    assert main(["write", "--root", str(mini), "--labels", str(mini / "absent.json")]) == 1
    assert "labels" in capsys.readouterr().err


def test_the_real_frozen_files_match_their_manifest():
    """The one that fails when a query file, keyword form, pin, request builder or label changes silently."""
    assert check(ROOT) == [], "\n".join(check(ROOT))


def test_the_real_manifest_and_the_frozen_folder_hold_no_secret_path_or_machine_detail():
    folder = ROOT / "eval" / "benchmark"
    assert folder.is_dir()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        text = path.read_text(encoding="utf-8")
        assert not public._SECRET.search(text), path
        for needle in ("/Users/", "find-generic-password", "guard.sh", "caffeinate", "GH_TOKEN=gh"):
            assert needle not in text, (path, needle)

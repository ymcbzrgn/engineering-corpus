"""The second held-out set's proof rule (eval/heldout2/PROOF-RULE.md, applied by eval/heldout2_proofs.py): which commit
is an issue's fix, which of its files count, what a page names, and that the rule gives nothing when it cannot."""

import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "eval" / "heldout2"


def proofs():
    spec = importlib.util.spec_from_file_location("heldout2_proofs", ROOT / "eval" / "heldout2_proofs.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_fix_is_the_commit_of_the_closed_event_or_else_the_earliest_merged_pull_request_that_says_it_fixes() -> (
    None
):
    mod = proofs()
    assert mod.closing_commit([{"event": "labeled"}, {"event": "closed", "commit_id": "abc"}]) == "abc"
    assert mod.closing_commit([{"event": "closed", "commit_id": None}]) is None
    cross = [
        {
            "event": "cross-referenced",
            "source": {
                "issue": {"number": 9, "title": "Fixes #5", "body": "", "pull_request": {"merged_at": "2025-02-01"}}
            },
        },
        {
            "event": "cross-referenced",
            "source": {
                "issue": {
                    "number": 7,
                    "title": "x",
                    "body": "closes #5 too",
                    "pull_request": {"merged_at": "2025-01-01"},
                }
            },
        },
        {
            "event": "cross-referenced",
            "source": {
                "issue": {"number": 8, "title": "see #5", "body": "", "pull_request": {"merged_at": "2025-01-05"}}
            },
        },
        {
            "event": "cross-referenced",
            "source": {"issue": {"number": 6, "title": "fixes #5", "body": "", "pull_request": {"merged_at": None}}},
        },
        {
            "event": "cross-referenced",
            "source": {
                "issue": {"number": 4, "title": "fixes #55", "body": "", "pull_request": {"merged_at": "2025-01-02"}}
            },
        },
    ]
    assert mod.fixing_pulls(cross, 5) == [7, 9]  # earliest merged first; not a mention, not unmerged, not #55


def test_a_fix_gives_its_files_that_exist_at_the_pin_without_lock_changelog_translation_or_deleted_files() -> None:
    mod = proofs()
    files = [
        {"filename": "src/a.py", "status": "modified", "patch": "@@ -1,3 +1,4 @@ def run(self):\n x"},
        {"filename": "src/b.py", "status": "added"},  # not at the pin
        {"filename": "CHANGELOG.md", "status": "modified"},
        {"filename": "uv.lock", "status": "modified"},
        {"filename": "docs/locales/de/x.md", "status": "modified"},
        {"filename": "src/old.py", "status": "removed"},
        {"filename": "src/new_name.py", "previous_filename": "src/old_name.py", "status": "renamed"},
    ]
    sizes = {"src/a.py": 100, "CHANGELOG.md": 10, "uv.lock": 10, "docs/locales/de/x.md": 10, "src/old_name.py": 50}
    texts = {"src/a.py": "def run(self):\n    pass\n"}
    result = mod.apply_to_fix(files, sizes.get, texts.get)
    assert result["gives"] and [f["path"] for f in result["files"]] == ["src/a.py", "src/old_name.py"]
    assert result["files"][0]["pattern"] == "def run(self):" and result["files"][1]["pattern"] is None


def test_the_rule_gives_nothing_for_no_surviving_file_a_broad_fix_or_a_symbol_the_pin_does_not_hold() -> None:
    mod = proofs()
    assert not mod.apply_to_fix([{"filename": "x.py", "status": "added"}], {}.get, {}.get)["gives"]
    many = [{"filename": f"f{n}.py", "status": "modified"} for n in range(7)]
    broad = mod.apply_to_fix(many, lambda p: 10, lambda p: "")
    assert not broad["gives"] and "7 files" in broad["reason"]
    stale = [{"filename": "a.py", "status": "modified", "patch": "@@ -1 +1 @@ def gone():\n"}]
    assert not mod.apply_to_fix(stale, lambda p: 10, lambda p: "def other(): ...")["gives"]


def test_a_page_names_the_code_files_it_points_to_in_order_at_most_three_and_resolved_from_its_folder() -> None:
    mod = proofs()
    text = (
        "See `src/loop.py`, `./helper.ts` and ../src/loop.py, then pkg/run.go, then lib/a.rs and lib/b.rs "
        "and the word dist/foo.exe."
    )
    present = {"src/loop.py", "docs/helper.ts", "pkg/run.go", "lib/a.rs", "lib/b.rs"}
    assert mod.named_code_files(text, "docs/guide.md", present.__contains__) == [
        "src/loop.py",
        "docs/helper.ts",
        "pkg/run.go",
    ]
    assert mod.first_heading("intro\n## Retry on failure ##\ntext") == "Retry on failure"
    assert mod.first_heading("no heading here") is None
    assert (
        mod.hunk_symbol("@@ -10,6 +10,7 @@ class Router:\n") == "class Router:"
        and mod.hunk_symbol("@@ -1 +1 @@\n") is None
    )


def test_the_tracked_proofs_name_the_rule_and_the_sample_they_were_made_from_and_pass_their_checks() -> None:
    path = FOLDER / "proofs.json"
    if not path.is_file():
        import pytest

        pytest.skip("the proofs are not built yet")
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["rule_sha256"] == hashlib.sha256((FOLDER / "PROOF-RULE.md").read_bytes()).hexdigest()
    assert document["sample_sha256"] == hashlib.sha256((FOLDER / "sample.json").read_bytes()).hexdigest()
    assert len(document["items"]) == 46
    for entry in document["items"]:
        assert entry["gives"] == bool(entry["files"]) or not entry["gives"], entry["item"]
        assert all(f["basis"] in {"rule", "judgement"} for f in entry["files"]), entry["item"]
    if (ROOT / "data" / "compare" / "repos").is_dir():
        assert proofs().check(document) == []


def test_a_proof_whose_check_fails_is_dropped_and_listed_and_an_item_left_with_none_gives_nothing(
    tmp_path: Path,
) -> None:
    mod = proofs()
    frame = tmp_path / "frame.json"
    frame.write_text(json.dumps({"repos": {"o/r": {"pin": "p"}}}), encoding="utf-8")
    mod.FRAME = frame
    mod.text_at = lambda repo, pin, path: {"a.py": "def run(): ...", "b.md": "# Title"}.get(path)
    document = {
        "items": [
            {
                "item": "o/r:docs.md",
                "gives": True,
                "files": [
                    {"path": "b.md", "pattern": "Title", "basis": "rule"},
                    {"path": "a.py", "pattern": "a.py", "basis": "rule"},  # its own name is not in its text
                    {"path": "gone.py", "pattern": None, "basis": "rule"},  # not at the pin
                ],
            },
            {"item": "o/r#7", "gives": True, "files": [{"path": "a.py", "pattern": "missing", "basis": "rule"}]},
        ]
    }
    dropped = mod.prune(document)
    first, second = document["items"]
    assert [f["path"] for f in first["files"]] == ["b.md"] and first["gives"]
    assert [d["path"] for d in first["dropped_proofs"]] == ["a.py", "gone.py"]
    assert second["files"] == [] and not second["gives"] and "failed" in second["reason"]
    assert len(dropped) == 3


def _judged(files):
    return {"items": [{"item": "o/r#7", "files": files}]}


def _document():
    return {
        "items": [
            {"item": "o/r#7", "gives": False, "reason": "the fix changed 11 files", "files": []},
            {
                "item": "o/r#8",
                "gives": True,
                "reason": "",
                "files": [{"path": "a.py", "pattern": None, "basis": "rule"}],
            },
        ]
    }


def test_a_judgement_fills_an_item_the_rule_gave_nothing_for_and_marks_every_file_as_a_judgement() -> None:
    mod = proofs()
    document = _document()
    file = {"path": "a.py", "pattern": "def run", "lines": "10-12", "reason": "the function the query names"}
    mod.apply_judgements(document, _judged([file]))
    first, second = document["items"]
    assert first["files"] == [{**file, "basis": "judgement"}]
    assert first["gives"] is False and first["reason"] == "the fix changed 11 files"  # what the rule said stays
    assert [f["basis"] for f in second["files"]] == ["rule"]


def test_a_judgement_is_refused_for_an_unknown_item_a_rule_proof_a_missing_reason_or_more_than_two_files() -> None:
    import pytest

    mod = proofs()
    good = {"path": "a.py", "pattern": "def run", "lines": "1", "reason": "r"}
    with pytest.raises(ValueError, match="not a sampled item"):
        mod.apply_judgements(_document(), {"items": [{"item": "o/r#99", "files": [good]}]})
    with pytest.raises(ValueError, match="the rule gave"):
        mod.apply_judgements(_document(), {"items": [{"item": "o/r#8", "files": [good]}]})
    for broken in ({**good, "reason": ""}, {**good, "pattern": ""}, {**good, "lines": " "}):
        with pytest.raises(ValueError, match="needs a path, a pattern, lines and a reason"):
            mod.apply_judgements(_document(), _judged([broken]))
    with pytest.raises(ValueError, match="one or two files"):
        mod.apply_judgements(_document(), _judged([good, {**good, "path": "b.py"}, {**good, "path": "c.py"}]))
    with pytest.raises(ValueError, match="one or two files"):
        mod.apply_judgements(_document(), _judged([]))


def test_the_query_file_renders_one_toml_entry_per_query_with_an_id_made_from_the_item_alone() -> None:
    import tomllib

    mod = proofs()
    document = {
        "items": [
            {"item": "Owner/Repo-X#7", "gives": True, "files": [{"path": "a/b.py", "basis": "rule"}]},
            {
                "item": "owner/repo-x:docs/Setup Guide.md",
                "gives": True,
                "files": [{"path": "docs/Setup Guide.md", "basis": "judgement"}, {"path": "c.py", "basis": "rule"}],
            },
        ]
    }
    rows = [("issue", "owner/repo-x#7", 'say "hi" \\ now'), ("docs-page", "owner/repo-x:docs/Setup Guide.md", "set up")]
    document["items"][0]["item"] = "owner/repo-x#7"
    entries = mod.render_queries(document, rows)
    parsed = tomllib.loads(entries[0])["queries"]
    assert [q["id"] for q in parsed] == ["repo-x-i7", "repo-x-p-setup-guide"]
    assert parsed[0]["query"] == 'say "hi" \\ now' and parsed[0]["stratum"] == "issue"
    assert parsed[1]["relevant"] == ["github.com/owner/repo-x/docs/Setup Guide.md", "github.com/owner/repo-x/c.py"]
    sources = json.loads(entries[1])
    assert sources["repo-x-i7"] == {"kind": "issue", "source": "issue owner/repo-x#7", "basis": "rule"}
    assert sources["repo-x-p-setup-guide"]["basis"] == "judgement"


def test_a_query_whose_item_has_no_proof_stops_the_render_and_two_items_may_not_share_an_id() -> None:
    import pytest

    mod = proofs()
    empty = {"items": [{"item": "o/r#7", "gives": False, "files": []}]}
    with pytest.raises(ValueError, match="no proof"):
        mod.render_queries(empty, [("issue", "o/r#7", "q")])
    twice = {
        "items": [
            {"item": "a/r:docs/x.md", "gives": True, "files": [{"path": "p", "basis": "rule"}]},
            {"item": "b/r:docs/x.md", "gives": True, "files": [{"path": "p", "basis": "rule"}]},
        ]
    }
    with pytest.raises(ValueError, match="share the id"):
        mod.render_queries(twice, [("docs-page", "a/r:docs/x.md", "q"), ("docs-page", "b/r:docs/x.md", "q")])


def test_the_tracked_judgements_fill_exactly_the_queried_items_the_rule_gave_nothing_for() -> None:
    path = FOLDER / "judgements.json"
    if not path.is_file():
        import pytest

        pytest.skip("the judgements are not written yet")
    judgements = json.loads(path.read_text(encoding="utf-8"))
    document = json.loads((FOLDER / "proofs.json").read_text(encoding="utf-8"))
    queried = {
        line.split("\t")[0].split(":", 1)[1] for line in (FOLDER / "queries.tsv").read_text().splitlines() if line
    }
    rule_gave_nothing = {e["item"] for e in document["items"] if e["item"] in queried and not e["gives"]}
    assert {j["item"] for j in judgements["items"]} == rule_gave_nothing
    assert len(rule_gave_nothing) == 19
    for entry in document["items"]:
        if entry["item"] in queried:
            assert entry["files"], entry["item"]
            assert all(f["basis"] == "judgement" for f in entry["files"]) == (not entry["gives"]), entry["item"]


def test_the_tracked_query_files_are_the_render_of_the_tracked_proofs_and_queries_and_count_the_bases() -> None:
    import collections

    path = ROOT / "eval" / "heldout2_queries.toml"
    if not path.is_file():
        import pytest

        pytest.skip("the queries are not rendered yet")
    mod = proofs()
    document = json.loads((FOLDER / "proofs.json").read_text(encoding="utf-8"))
    pairs = [line.split("\t", 1) for line in (FOLDER / "queries.tsv").read_text(encoding="utf-8").splitlines() if line]
    rows = [(head.split(":", 1)[0], head.split(":", 1)[1], query) for head, query in pairs]
    toml_text, sources_text = mod.render_queries(document, rows)
    assert path.read_text(encoding="utf-8") == toml_text
    assert (ROOT / "eval" / "heldout2_sources.json").read_text(encoding="utf-8") == sources_text
    kinds = collections.Counter((s["kind"], s["basis"]) for s in json.loads(sources_text).values())
    assert kinds == {("issue", "judgement"): 19, ("issue", "rule"): 7, ("docs-page", "rule"): 14}

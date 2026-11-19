"""Drift between the revision a tool searched and our pin: each query's relevant files are
mapped from the pin to that revision with `git diff -M`, and the queries whose files were renamed, deleted or rewritten
are reported apart, never dropped."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from engineering_corpus.bench.drift import (
    Change,
    FileDrift,
    RepoDrift,
    classify,
    diff_name_status,
    drift_report,
    heads_from_store,
    main,
    parse_name_status,
)
from engineering_corpus.bench.public import searchcode_request
from engineering_corpus.bench.store import Store
from engineering_corpus.evaluate import SeedQuery

GIT = shutil.which("git")
REPO = "github.com/pallets/itsdangerous"
OTHER = "github.com/sindresorhus/ky"
NOW = "2026-11-11T21:00:00Z"
pytestmark = pytest.mark.skipif(GIT is None, reason="git is not installed")


def git(directory: Path, *args: str) -> str:
    assert GIT is not None
    done = subprocess.run(  # noqa: S603
        [GIT, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(directory), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def commit_all(directory: Path, message: str) -> str:
    git(directory, "add", "-A")
    git(directory, "commit", "-q", "-m", message)
    return git(directory, "rev-parse", "HEAD")


BODY = "\n".join(f"line {i} of a file that is long enough for rename detection" for i in range(30))


def make_repo(tmp_path: Path, name: str = "work") -> tuple[Path, str, str]:
    """A repo with a pin and a later head: a.py renamed to b.py, c.py deleted, d.py rewritten, e.py untouched."""
    work = tmp_path / name
    work.mkdir()
    git(work, "init", "-q")
    for file in ("a.py", "c.py", "d.py", "e.py"):
        (work / file).write_text(f"# {file}\n{BODY}\n", encoding="utf-8")
    pin = commit_all(work, "pin")
    git(work, "mv", "a.py", "b.py")
    git(work, "rm", "-q", "c.py")
    (work / "d.py").write_text("something else entirely\n", encoding="utf-8")
    (work / "new name with spaces.py").write_text("added\n", encoding="utf-8")
    head = commit_all(work, "head")
    return work / ".git", pin, head


def test_name_status_output_parses_renames_deletes_and_changes() -> None:
    out = "R087\0old name.py\0new.py\0D\0gone.py\0M\0kept.py\0A\0added.py\0T\0typed\0"
    assert parse_name_status(out) == {
        "old name.py": Change("R", "new.py"),
        "gone.py": Change("D", None),
        "kept.py": Change("M", None),
        "typed": Change("T", None),
    }


def test_each_relevant_file_is_unchanged_renamed_deleted_or_rewritten() -> None:
    changes = {"a.py": Change("R", "b.py"), "c.py": Change("D", None), "d.py": Change("M", None)}
    drift = classify({"a.py", "c.py", "d.py", "e.py"}, changes)
    assert drift == (
        FileDrift("a.py", "renamed", "b.py"),
        FileDrift("c.py", "deleted", None),
        FileDrift("d.py", "modified", None),
    )


def test_a_real_git_diff_finds_the_rename_the_delete_and_the_rewrite(tmp_path: Path) -> None:
    git_dir, pin, head = make_repo(tmp_path)
    changes = parse_name_status(diff_name_status(git_dir, pin, head))
    assert changes["a.py"] == Change("R", "b.py")
    assert changes["c.py"] == Change("D", None)
    assert changes["d.py"].status == "M"
    assert "e.py" not in changes and "new name with spaces.py" not in changes  # added files have no pin-side path


def raw_answer(sha: str, *files: str, error: bool = False) -> dict[str, object]:
    body = json.dumps({"repository": f"https://{REPO}", "commit_sha": sha, "results": [{"file": f} for f in files]})
    return {"is_error": error, "text": [body if not error else "boom"], "repository": f"https://{REPO}"}


QUERIES = [
    SeedQuery("rename", "sign a value", (f"{REPO}/a.py", f"{REPO}/e.py")),
    SeedQuery("same", "unsign a value", (f"{REPO}/e.py",)),
    SeedQuery("ky", "retry a request", (f"{OTHER}/source/retry.ts",)),
]


def test_the_revision_a_tool_searched_comes_from_its_recorded_answers(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    store.put(searchcode_request(QUERIES[0], "keywords"), raw_answer("a" * 40, "a.py"), now=NOW)
    store.put(searchcode_request(QUERIES[1], "keywords"), raw_answer("a" * 40), now=NOW)
    # An error answer names no revision and is ignored; so is a query nobody asked.
    other = SeedQuery("err", "x", (f"{REPO}/e.py",))
    store.put(searchcode_request(other, "keywords"), raw_answer("", error=True), now=NOW)
    assert heads_from_store(store, [*QUERIES[:2], other, QUERIES[2]], "keywords") == {REPO: "a" * 40}


def test_two_revisions_for_one_repo_are_an_error_not_a_guess(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    store.put(searchcode_request(QUERIES[0], "keywords"), raw_answer("a" * 40), now=NOW)
    store.put(searchcode_request(QUERIES[1], "keywords"), raw_answer("b" * 40), now=NOW)
    with pytest.raises(ValueError, match="two revisions"):
        heads_from_store(store, QUERIES[:2], "keywords")


def test_the_report_maps_drifted_repos_and_says_why_it_cannot_map_the_others(tmp_path: Path) -> None:
    git_dir, pin, head = make_repo(tmp_path)
    clones = tmp_path / "clones"
    (clones / REPO.rsplit("/", 2)[0] / "pallets").mkdir(parents=True)
    shutil.move(str(git_dir), str(clones / f"{REPO}.git"))
    heads = {REPO: head, OTHER: "c" * 40}
    pins = {REPO: pin, OTHER: "d" * 40}
    report = drift_report(QUERIES, {}, pins, heads, [clones])
    by_repo = {r.repo: r for r in report}
    mapped = by_repo[REPO]
    assert (mapped.status, mapped.pin, mapped.head) == ("mapped", pin, head)
    # Only queries with a renamed, deleted or rewritten relevant file are listed; "same" touches only e.py.
    assert [(q.query_id, q.relevant, q.changed) for q in mapped.queries] == [
        ("rename", 2, (FileDrift("a.py", "renamed", "b.py"),))
    ]
    assert by_repo[OTHER] == RepoDrift(OTHER, "d" * 40, "c" * 40, "head-not-in-clone", ())


def test_a_repo_searched_at_our_pin_has_no_drift_and_no_git_call(tmp_path: Path) -> None:
    report = drift_report(QUERIES[:1], {}, {REPO: "e" * 40}, {REPO: "e" * 40}, [tmp_path / "no-clones-needed"])
    assert report == [RepoDrift(REPO, "e" * 40, "e" * 40, "at-pin", ())]


def test_a_repo_the_tool_never_named_a_revision_for_is_reported_as_such(tmp_path: Path) -> None:
    report = drift_report(QUERIES[:1], {}, {REPO: "e" * 40}, {}, [tmp_path])
    assert report == [RepoDrift(REPO, "e" * 40, None, "no-head", ())]


def test_the_command_writes_the_report_and_prints_a_line_per_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git_dir, pin, head = make_repo(tmp_path)
    clones = tmp_path / "clones" / "github.com" / "pallets"
    clones.mkdir(parents=True)
    shutil.move(str(git_dir), str(clones / "itsdangerous.git"))
    store = Store(tmp_path / "answers")
    store.put(searchcode_request(QUERIES[0], "keywords"), raw_answer(head, "b.py"), now=NOW)
    gate = tmp_path / "gate.toml"
    gate.write_text(
        f'[[queries]]\nid = "rename"\nquery = "{QUERIES[0].query}"\nrelevant = ["{REPO}/a.py", "{REPO}/e.py"]\n',
        encoding="utf-8",
    )
    pins = tmp_path / "corpus.toml"
    pins.write_text(f'[[repos]]\nurl = "https://{REPO}"\ndefault_branch = "main"\ncommit = "{pin}"\n', encoding="utf-8")
    out = tmp_path / "drift.json"
    argv = ["--store", str(store.root), "--queries", str(gate), "--pins", str(pins)]
    assert main([*argv, "--clones", str(tmp_path / "clones"), "--out", str(out)]) == 0
    assert f"{REPO}: pin {pin[:8]} -> head {head[:8]}: mapped, 1 queries with a moved, deleted or rewritten file" in (
        capsys.readouterr().out
    )
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["repos"][0]["queries"][0]["changed"][0] == {"path": "a.py", "kind": "renamed", "new_path": "b.py"}


def test_the_first_folder_that_holds_both_commits_is_used(tmp_path: Path) -> None:
    git_dir, pin, head = make_repo(tmp_path)
    scratch, engine = tmp_path / "scratch", tmp_path / "engine"
    (engine / "github.com" / "pallets").mkdir(parents=True)
    (scratch / "github.com" / "pallets").mkdir(parents=True)
    shutil.move(str(git_dir), str(engine / "github.com" / "pallets" / "itsdangerous.git"))
    # The scratch folder has no such repo, so the search falls through to the engine's clone.
    report = drift_report(QUERIES[:1], {}, {REPO: pin}, {REPO: head}, [scratch, engine])
    assert [r.status for r in report] == ["mapped"]

import os
import re
import sqlite3
from pathlib import Path

import pytest

from engineering_corpus.licence import LicenceClass
from engineering_corpus.registry import (
    Repo,
    SecretScan,
    clear_indexed,
    has_indexed_repo,
    list_repos,
    open_registry,
    remove_repo,
    set_head_commit,
    set_labels,
    set_upstream,
    upsert_repo,
)

T0 = "2026-10-29T00:00:00+00:00"
T1 = "2026-10-30T00:00:00+00:00"
T2 = "2026-10-31T00:00:00+00:00"


def _repo(**changes: object) -> Repo:
    fields: dict[str, object] = {
        "canonical_id": "github.com/pallets/itsdangerous",
        "url": "https://github.com/pallets/itsdangerous",
        "owner": "pallets",
        "default_branch": "main",
        "licence_spdx": "BSD-3-Clause",
        "licence_class": LicenceClass.P,
        "licence_source": "config",
    }
    fields.update(changes)
    return Repo(**fields)  # type: ignore[arg-type]


def test_upsert_then_list_returns_the_stored_row(tmp_path: Path) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(), now=T0)
        assert list_repos(conn) == [_repo(added_at=T0)]


def test_upsert_updates_fields_but_keeps_added_at_and_head_commit(tmp_path: Path) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(), now=T0)
        conn.execute("UPDATE repos SET head_commit = 'abc123' WHERE canonical_id = ?", (_repo().canonical_id,))
        upsert_repo(conn, _repo(default_branch="stable"), now=T1)
        assert list_repos(conn) == [_repo(default_branch="stable", head_commit="abc123", added_at=T0)]


def test_list_repos_is_sorted_by_canonical_id(tmp_path: Path) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(canonical_id="github.com/b/b", owner="b"), now=T0)
        upsert_repo(conn, _repo(canonical_id="github.com/a/a", owner="a"), now=T0)
        assert [r.canonical_id for r in list_repos(conn)] == ["github.com/a/a", "github.com/b/b"]


def test_registry_persists_across_reopen(tmp_path: Path) -> None:
    path = tmp_path / "registry.sqlite"
    with open_registry(path) as conn:
        upsert_repo(conn, _repo(), now=T0)
    with open_registry(path) as conn:
        assert [r.canonical_id for r in list_repos(conn)] == [_repo().canonical_id]


@pytest.mark.parametrize(
    "statement",
    [
        # Private repos never enter the corpus, even if the intake filter is bypassed.
        "INSERT INTO repos (canonical_id, url, owner, default_branch, licence_class, licence_source, private, added_at)"
        " VALUES ('github.com/x/y', 'u', 'x', 'main', 'P', 'config', 1, 't')",
        "INSERT INTO repos (canonical_id, url, owner, default_branch, licence_class, licence_source, private, added_at)"
        " VALUES ('github.com/x/y', 'u', 'x', 'main', 'X', 'config', 0, 't')",
        "INSERT INTO repos (canonical_id, url, owner, default_branch, licence_class, licence_source, added_at,"
        " secret_scan) VALUES ('github.com/x/y', 'u', 'x', 'main', 'P', 'config', 't', 'maybe')",
    ],
)
def test_schema_rejects_private_rows_and_unknown_classes(tmp_path: Path, statement: str) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(statement)


def test_set_head_commit_updates_a_registered_repo(tmp_path: Path) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(), now=T0)
        set_head_commit(conn, _repo().canonical_id, "abc123", SecretScan.BETTERLEAKS)
        assert list_repos(conn)[0].head_commit == "abc123"


def test_set_head_commit_rejects_an_unknown_repo(tmp_path: Path) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn, pytest.raises(KeyError):
        set_head_commit(conn, "github.com/nobody/nothing", "abc123", SecretScan.BETTERLEAKS)


def test_set_head_commit_records_the_secret_scan_and_upsert_keeps_it(tmp_path: Path) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(), now=T0)
        assert list_repos(conn)[0].secret_scan is None
        set_head_commit(conn, _repo().canonical_id, "abc123", SecretScan.UNSCANNED)
        upsert_repo(conn, _repo(default_branch="stable"), now=T1)
        assert list_repos(conn)[0].secret_scan is SecretScan.UNSCANNED


# The schema before the secret_scan column, as registries written before 2026-10-30 hold it.
_OLD_SCHEMA = """
CREATE TABLE repos (
    canonical_id   TEXT PRIMARY KEY,
    url            TEXT NOT NULL,
    owner          TEXT NOT NULL,
    default_branch TEXT NOT NULL,
    head_commit    TEXT,
    licence_spdx   TEXT,
    licence_class  TEXT NOT NULL CHECK (licence_class IN ('P', 'B', 'W', 'C', 'R', 'U')),
    licence_source TEXT NOT NULL,
    private        INTEGER NOT NULL DEFAULT 0 CHECK (private = 0),
    added_at       TEXT NOT NULL
) STRICT;
INSERT INTO repos (canonical_id, url, owner, default_branch, head_commit, licence_class, licence_source, added_at)
VALUES ('github.com/pallets/itsdangerous', 'u', 'pallets', 'main', 'abc123', 'P', 'config', 't');
"""


def test_an_older_registry_gains_the_secret_scan_column(tmp_path: Path) -> None:
    path = tmp_path / "registry.sqlite"
    old = sqlite3.connect(path)
    old.executescript(_OLD_SCHEMA)
    old.close()
    with open_registry(path) as conn:
        [repo] = list_repos(conn)
        assert (repo.head_commit, repo.secret_scan, repo.head_commit_date, repo.newest_tag) == (
            "abc123",
            None,
            None,
            None,
        )
        set_head_commit(conn, repo.canonical_id, "def456", SecretScan.PRESCANNED, commit_date=T0)
        set_upstream(conn, repo.canonical_id, ("v1.0.0", "def456"), checked_at=T1)
        assert (repo.archived, repo.fork, repo.fork_source) == (None, None, None)
        set_labels(
            conn,
            repo.canonical_id,
            archived=True,
            pushed_at=T0,
            checked_at=T1,
            fork=True,
            fork_source="github.com/pallets/click",
        )
    with open_registry(path) as conn:
        [repo] = list_repos(conn)
        assert (repo.secret_scan, repo.head_commit_date, repo.newest_tag) == (SecretScan.PRESCANNED, T0, "v1.0.0")
        assert (repo.archived, repo.pushed_at, repo.labels_checked_at) == (True, T0, T1)
        assert (repo.fork, repo.fork_source) == (True, "github.com/pallets/click")


def test_the_commit_date_and_the_newest_tag_are_stored(tmp_path: Path) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(), now=T0)
        set_head_commit(conn, _repo().canonical_id, "abc123", SecretScan.BETTERLEAKS, commit_date=T0)
        set_upstream(conn, _repo().canonical_id, ("v2.2.0", "def456"), checked_at=T1)
        repo = list_repos(conn)[0]
        assert (repo.head_commit_date, repo.newest_tag, repo.newest_tag_commit, repo.upstream_checked_at) == (
            T0,
            "v2.2.0",
            "def456",
            T1,
        )
        # A later check that finds no version tag clears the tag and keeps the time of the check.
        set_upstream(conn, _repo().canonical_id, None, checked_at=T2)
        repo = list_repos(conn)[0]
        assert (repo.newest_tag, repo.newest_tag_commit, repo.upstream_checked_at) == (None, None, T2)
        with pytest.raises(KeyError):
            set_upstream(conn, "github.com/nobody/nothing", None, checked_at=T2)


def test_trust_labels_are_stored_and_survive_an_upsert(tmp_path: Path) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(), now=T0)
        set_labels(conn, _repo().canonical_id, archived=True, pushed_at="2026-10-28T09:00:00Z", checked_at=T1)
        upsert_repo(conn, _repo(default_branch="stable"), now=T2)
        repo = list_repos(conn)[0]
        assert (repo.archived, repo.pushed_at, repo.labels_checked_at) == (True, "2026-10-28T09:00:00Z", T1)
        set_labels(conn, _repo().canonical_id, archived=False, pushed_at=None, checked_at=T2)
        assert list_repos(conn)[0].archived is False
        with pytest.raises(KeyError):
            set_labels(conn, "github.com/nobody/nothing", archived=False, pushed_at=None, checked_at=T2)


def test_whether_a_repo_is_a_fork_and_of_what_is_stored_with_the_trust_labels(tmp_path: Path) -> None:
    name = _repo().canonical_id
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(), now=T0)
        assert (list_repos(conn)[0].fork, list_repos(conn)[0].fork_source) == (None, None)
        set_labels(conn, name, archived=False, pushed_at=None, checked_at=T1, fork=True, fork_source="github.com/a/b")
        upsert_repo(conn, _repo(default_branch="stable"), now=T2)
        assert (list_repos(conn)[0].fork, list_repos(conn)[0].fork_source) == (True, "github.com/a/b")
        # A later read that says it is no fork clears the root; one that does not say leaves both unknown.
        set_labels(conn, name, archived=False, pushed_at=None, checked_at=T2, fork=False)
        assert (list_repos(conn)[0].fork, list_repos(conn)[0].fork_source) == (False, None)
        set_labels(conn, name, archived=False, pushed_at=None, checked_at=T2)
        assert (list_repos(conn)[0].fork, list_repos(conn)[0].fork_source) == (None, None)


def test_remove_repo_deletes_one_row_and_says_whether_it_was_there(tmp_path: Path) -> None:
    click = _repo(canonical_id="github.com/pallets/click", url="https://github.com/pallets/click")
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(), now=T0)
        upsert_repo(conn, click, now=T0)
        assert remove_repo(conn, "github.com/pallets/itsdangerous") is True
        assert [repo.canonical_id for repo in list_repos(conn)] == ["github.com/pallets/click"]
        assert remove_repo(conn, "github.com/pallets/itsdangerous") is False
        assert remove_repo(conn, "github.com/pallets/%") is False
        assert [repo.canonical_id for repo in list_repos(conn)] == ["github.com/pallets/click"]


def test_clear_indexed_forgets_what_the_index_held_but_keeps_what_github_said(tmp_path: Path) -> None:
    with open_registry(tmp_path / "registry.sqlite") as conn:
        upsert_repo(conn, _repo(), now=T0)
        set_head_commit(conn, "github.com/pallets/itsdangerous", "a" * 40, SecretScan.BETTERLEAKS, commit_date=T1)
        set_upstream(conn, "github.com/pallets/itsdangerous", ("2.2.0", "b" * 40), checked_at=T1)
        set_labels(conn, "github.com/pallets/itsdangerous", archived=True, pushed_at=T1, checked_at=T2)
        assert clear_indexed(conn) == 1
        [repo] = list_repos(conn)
        assert (repo.head_commit, repo.secret_scan, repo.head_commit_date) == (None, None, None)
        assert (repo.newest_tag, repo.newest_tag_commit, repo.upstream_checked_at) == (None, None, None)
        assert (repo.archived, repo.pushed_at, repo.labels_checked_at) == (True, T1, T2)
        assert (repo.licence_class, repo.added_at) == (LicenceClass.P, T0)
        assert clear_indexed(conn) == 1


def test_has_indexed_repo_reads_the_registry_without_creating_or_changing_anything(tmp_path: Path) -> None:
    path = tmp_path / "data" / "registry.sqlite"
    assert has_indexed_repo(path) is False
    assert not path.parent.exists()  # a folder that has no registry is not made one
    with open_registry(path) as conn:
        upsert_repo(conn, _repo(), now=T0)
    assert has_indexed_repo(path) is False  # registered, never indexed
    with open_registry(path) as conn:
        set_head_commit(conn, "github.com/pallets/itsdangerous", "a" * 40, SecretScan.BETTERLEAKS)
    before = path.read_bytes()
    assert has_indexed_repo(path) is True
    assert path.read_bytes() == before
    with open_registry(path) as conn:
        clear_indexed(conn)
    assert has_indexed_repo(path) is False  # a rebuild dropped what was indexed


def test_has_indexed_repo_names_a_file_that_is_not_a_database_instead_of_saying_nothing_is_indexed(
    tmp_path: Path,
) -> None:
    path = tmp_path / "registry.sqlite"
    path.write_text("not a database", encoding="utf-8")
    with pytest.raises(RuntimeError, match=rf"the registry at {re.escape(str(path))} cannot be read: .*not a database"):
        has_indexed_repo(path)
    assert path.read_text(encoding="utf-8") == "not a database"  # read-only: nothing was repaired or overwritten


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_has_indexed_repo_names_a_registry_it_may_not_read(tmp_path: Path) -> None:
    path = tmp_path / "registry.sqlite"
    with open_registry(path) as conn:
        upsert_repo(conn, _repo(), now=T0)
    path.chmod(0)
    try:
        with pytest.raises(RuntimeError, match=rf"the registry at {re.escape(str(path))} cannot be read: "):
            has_indexed_repo(path)
    finally:
        path.chmod(0o644)


def test_has_indexed_repo_is_false_for_a_database_that_has_no_repos_table(tmp_path: Path) -> None:
    path = tmp_path / "registry.sqlite"
    sqlite3.connect(path).close()
    assert has_indexed_repo(path) is False

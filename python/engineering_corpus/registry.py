"""The repo registry: one SQLite file, written only by `corpus index` and `corpus remove`."""

import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from engineering_corpus.licence import LicenceClass

log = logging.getLogger("engineering_corpus.registry")

# Columns added after the table's first version. They come last, in this order, because registries written before
# them gain them by ALTER TABLE, which appends.
_SCAN_COLUMN = "secret_scan TEXT CHECK (secret_scan IN ('betterleaks', 'prescanned', 'unscanned'))"
_LATER_COLUMNS = (
    ("secret_scan", _SCAN_COLUMN),
    ("head_commit_date", "head_commit_date TEXT"),
    ("newest_tag", "newest_tag TEXT"),
    ("newest_tag_commit", "newest_tag_commit TEXT"),
    ("upstream_checked_at", "upstream_checked_at TEXT"),
    ("archived", "archived INTEGER CHECK (archived IN (0, 1))"),
    ("pushed_at", "pushed_at TEXT"),
    ("labels_checked_at", "labels_checked_at TEXT"),
    ("fork", "fork INTEGER CHECK (fork IN (0, 1))"),
    ("fork_source", "fork_source TEXT"),
    ("hosted_location_only", "hosted_location_only TEXT"),
)
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS repos (
    canonical_id   TEXT PRIMARY KEY,
    url            TEXT NOT NULL,
    owner          TEXT NOT NULL,
    default_branch TEXT NOT NULL,
    head_commit    TEXT,
    licence_spdx   TEXT,
    licence_class  TEXT NOT NULL CHECK (licence_class IN ('P', 'B', 'W', 'C', 'R', 'U')),
    licence_source TEXT NOT NULL,
    -- Private repos never enter the corpus: intake drops them, and this guards the table.
    private        INTEGER NOT NULL DEFAULT 0 CHECK (private = 0),
    added_at       TEXT NOT NULL,
    -- How the indexed text was checked for secrets. NULL until indexed, and for indexes built before masking.
    {_SCAN_COLUMN},
    -- Freshness: the indexed commit's committer date, and the newest version tag upstream with its commit,
    -- as found at upstream_checked_at. NULL until known.
    head_commit_date      TEXT,
    newest_tag        TEXT,
    newest_tag_commit TEXT,
    upstream_checked_at   TEXT,
    -- Trust labels from GitHub's repo endpoint, as read at labels_checked_at. NULL until read.
    archived              INTEGER CHECK (archived IN (0, 1)),
    pushed_at             TEXT,
    labels_checked_at     TEXT,
    -- Whether the repo is a fork and, for a fork, the canonical id of the root of its fork network. NULL until read.
    fork                  INTEGER CHECK (fork IN (0, 1)),
    fork_source           TEXT,
    -- A serving restriction independent of the indexed files' licence verdicts.
    hosted_location_only  TEXT
) STRICT;
"""


class SecretScan(StrEnum):
    """How an index's text was checked for secrets before it was embedded."""

    # Betterleaks ran at index time and every finding was masked.
    BETTERLEAKS = "betterleaks"
    # The pinned commit was scanned clean when it was pinned, as the demo repos were.
    PRESCANNED = "prescanned"
    # Indexed with --allow-unscanned: the text may hold live secrets.
    UNSCANNED = "unscanned"


@dataclass(frozen=True, slots=True)
class Repo:
    canonical_id: str
    url: str
    owner: str
    default_branch: str
    licence_spdx: str | None
    licence_class: LicenceClass
    licence_source: str
    # Stored state: set by the registry and the clone step, ignored by upsert_repo.
    head_commit: str | None = None
    added_at: str | None = None
    secret_scan: SecretScan | None = None
    head_commit_date: str | None = None
    newest_tag: str | None = None
    newest_tag_commit: str | None = None
    upstream_checked_at: str | None = None
    archived: bool | None = None
    pushed_at: str | None = None
    labels_checked_at: str | None = None
    fork: bool | None = None
    fork_source: str | None = None
    hosted_location_only: str | None = None


@contextmanager
def open_registry(path: Path) -> Iterator[sqlite3.Connection]:
    """Open the registry, creating it if needed. Commits on success, rolls back on error, always closes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(_SCHEMA)
        _add_later_columns(conn)
        with conn:
            yield conn
    finally:
        conn.close()


def _columns(conn: sqlite3.Connection) -> set[str]:
    return {row[1] for row in conn.execute("PRAGMA table_info(repos)")}


def _add_later_columns(conn: sqlite3.Connection) -> None:
    """Add the columns a registry written before them lacks."""
    for name, definition in _LATER_COLUMNS:
        if name in _columns(conn):
            continue
        try:
            conn.execute(f"ALTER TABLE repos ADD COLUMN {definition}")
        except sqlite3.OperationalError:
            # Another process opening the same registry may have added it first.
            if name not in _columns(conn):
                raise


def upsert_repo(conn: sqlite3.Connection, repo: Repo, *, now: str | None = None) -> None:
    """Insert a repo, or update an existing row while keeping its stored state: `added_at`, the head commit, its
    secret scan and its freshness."""
    conn.execute(
        """
        INSERT INTO repos (
            canonical_id, url, owner, default_branch, licence_spdx, licence_class, licence_source, added_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (canonical_id) DO UPDATE SET
            url = excluded.url,
            owner = excluded.owner,
            default_branch = excluded.default_branch,
            licence_spdx = excluded.licence_spdx,
            licence_class = excluded.licence_class,
            licence_source = excluded.licence_source
        """,
        (
            repo.canonical_id,
            repo.url,
            repo.owner,
            repo.default_branch,
            repo.licence_spdx,
            repo.licence_class.value,
            repo.licence_source,
            now or datetime.now(UTC).isoformat(timespec="seconds"),
        ),
    )


def remove_repo(conn: sqlite3.Connection, canonical_id: str) -> bool:
    """Delete a repo's row; True when it was registered. Its index rows and its clone are the engine's to remove."""
    return conn.execute("DELETE FROM repos WHERE canonical_id = ?", (canonical_id,)).rowcount == 1


def clear_indexed(conn: sqlite3.Connection) -> int:
    """Forget what the index held for every registered repo, once the index itself is dropped: the commit and its
    date, the secret-scan mode, and the upstream tag. What GitHub said (the trust labels) and the licence stay. Returns
    the number of repos."""
    return conn.execute(
        """
        UPDATE repos SET head_commit = NULL, secret_scan = NULL, head_commit_date = NULL,
                         newest_tag = NULL, newest_tag_commit = NULL, upstream_checked_at = NULL
        """
    ).rowcount


def list_repos(conn: sqlite3.Connection) -> list[Repo]:
    rows = conn.execute(
        """
        SELECT canonical_id, url, owner, default_branch, licence_spdx, licence_class, licence_source,
               head_commit, added_at, secret_scan,
               head_commit_date, newest_tag, newest_tag_commit, upstream_checked_at,
               archived, pushed_at, labels_checked_at, fork, fork_source, hosted_location_only
        FROM repos
        ORDER BY canonical_id
        """
    ).fetchall()
    return [
        Repo(
            canonical_id=row[0],
            url=row[1],
            owner=row[2],
            default_branch=row[3],
            licence_spdx=row[4],
            licence_class=LicenceClass(row[5]),
            licence_source=row[6],
            head_commit=row[7],
            added_at=row[8],
            secret_scan=SecretScan(row[9]) if row[9] is not None else None,
            head_commit_date=row[10],
            newest_tag=row[11],
            newest_tag_commit=row[12],
            upstream_checked_at=row[13],
            archived=bool(row[14]) if row[14] is not None else None,
            pushed_at=row[15],
            labels_checked_at=row[16],
            fork=bool(row[17]) if row[17] is not None else None,
            fork_source=row[18],
            hosted_location_only=row[19],
        )
        for row in rows
    ]


def set_head_commit(
    conn: sqlite3.Connection,
    canonical_id: str,
    head_commit: str,
    secret_scan: SecretScan,
    *,
    commit_date: str | None = None,
) -> None:
    """Record the commit the index was built from, its committer date and how its text was checked for secrets; the
    repo must already be registered."""
    cursor = conn.execute(
        "UPDATE repos SET head_commit = ?, secret_scan = ?, head_commit_date = ? WHERE canonical_id = ?",
        (head_commit, secret_scan.value, commit_date, canonical_id),
    )
    if cursor.rowcount != 1:
        raise KeyError(f"repo not registered: {canonical_id}")


def set_upstream(conn: sqlite3.Connection, canonical_id: str, tag: tuple[str, str] | None, *, checked_at: str) -> None:
    """Record the newest version tag upstream and its commit, as `(tag, commit)`, found at `checked_at`; None when
    upstream had no version tag then. The repo must already be registered."""
    name, commit = tag if tag is not None else (None, None)
    cursor = conn.execute(
        "UPDATE repos SET newest_tag = ?, newest_tag_commit = ?, upstream_checked_at = ? WHERE canonical_id = ?",
        (name, commit, checked_at, canonical_id),
    )
    if cursor.rowcount != 1:
        raise KeyError(f"repo not registered: {canonical_id}")


def set_hosted_location_only(conn: sqlite3.Connection, canonical_id: str, source: str | None) -> None:
    """Set or clear a hosted serving restriction without changing any licence verdict."""
    cursor = conn.execute("UPDATE repos SET hosted_location_only = ? WHERE canonical_id = ?", (source, canonical_id))
    if cursor.rowcount != 1:
        raise KeyError(f"repo not registered: {canonical_id}")


def set_labels(
    conn: sqlite3.Connection,
    canonical_id: str,
    *,
    archived: bool,
    pushed_at: str | None,
    checked_at: str,
    fork: bool | None = None,
    fork_source: str | None = None,
) -> None:
    """Record the repo's trust labels as GitHub reported them at `checked_at`: whether it is archived, its last push,
    and whether it is a fork and of what (None when not said). The repo must already be registered."""
    cursor = conn.execute(
        """
        UPDATE repos SET archived = ?, pushed_at = ?, labels_checked_at = ?, fork = ?, fork_source = ?
        WHERE canonical_id = ?
        """,
        (int(archived), pushed_at, checked_at, None if fork is None else int(fork), fork_source, canonical_id),
    )
    if cursor.rowcount != 1:
        raise KeyError(f"repo not registered: {canonical_id}")


def has_indexed_repo(path: Path) -> bool:
    """Whether the registry at `path` holds a repo that has been indexed; reads as `count_indexed_repos` does."""
    return count_indexed_repos(path) > 0


def count_indexed_repos(path: Path) -> int:
    """How many repos the registry at `path` has indexed (a head commit recorded), the count `corpus_status` gives.
    Reads only: a folder with no registry is not made one, a registry is not migrated, and one whose tables are not
    there yet says none. One that cannot be read (a file that is not a database, no permission) is an error that names
    it: "nothing is indexed" would be untrue, and the file is what to fix.
    """
    if not path.is_file():
        return 0
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM repos WHERE head_commit IS NOT NULL").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return 0
        raise _unreadable(path, exc) from exc
    except sqlite3.Error as exc:
        raise _unreadable(path, exc) from exc


def _unreadable(path: Path, exc: sqlite3.Error) -> RuntimeError:
    return RuntimeError(
        f"the registry at {path} cannot be read: {exc}. Check that the file is readable and was written by "
        "`corpus index`, or index into a fresh folder with `corpus index CONFIG --data-dir FOLDER`"
    )


MAX_PLANNED = 100_000
_MAX_LIBRARY_BYTES = 1024


def read_planned(data_dir: Path) -> int | None:
    """How many repos the operator means the library in `data_dir` to hold once it is built: `planned` in its
    `library.json`, written by whatever fills the library. None when there is no file. The file is read as a stranger's:
    a file that is not a small UTF-8 JSON object with an integer `planned` from 0 to `MAX_PLANNED` is ignored, with one
    warning that says the rule and does not repeat the file."""
    try:
        with (data_dir / "library.json").open("rb") as handle:
            raw = handle.read(_MAX_LIBRARY_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        raw = b""
    try:
        content = json.loads(raw.decode("utf-8")) if len(raw) <= _MAX_LIBRARY_BYTES else None
    except (ValueError, RecursionError):
        content = None
    planned = content.get("planned") if isinstance(content, dict) else None
    if type(planned) is int and 0 <= planned <= MAX_PLANNED:
        return planned
    log.warning("library.json ignored: it must be a JSON object with an integer `planned` from 0 to 100,000")
    return None

import io
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from engineering_corpus import cli
from engineering_corpus.github import RATE_LIMITED, RepoLabels, StarredRepo, fetch_repo_labels
from engineering_corpus.intake import load_slice_config
from engineering_corpus.licence import LicenceClass
from engineering_corpus.registry import Repo, SecretScan, list_repos, open_registry, set_head_commit, upsert_repo

ROOT = Path(__file__).resolve().parents[1]


class FakeEngine:
    """Stands in for the Rust engine, so CLI tests need neither the model nor the network."""

    last: "FakeEngine | None" = None
    failing: frozenset[str] = frozenset()
    # The repos whose removal the engine fails.
    failing_removal: frozenset[str] = frozenset()
    # A data folder this engine refuses to read: what `Engine(data_dir)` raises, unless told to rebuild.
    refuse: str | None = None
    # Whether the index answers through the full-text list too; False stands for one built before it existed.
    ready = True
    # Chunks the engine reports as unchanged since the last index.
    reused = 0
    # Dependency facts and the dependency files not parsed, as `(path, reason)`.
    dependencies = 0
    not_parsed: tuple[tuple[str, str], ...] = ()
    # The indexed commit's date, the newest tag upstream as (tag, commit), and why the tags could not be read.
    head_commit_date: str | None = "2026-10-28T09:00:00+02:00"
    newest_tag: tuple[str, str] | None = None
    upstream_error: str | None = None
    unmatched_overrides: Sequence[str] = ()
    # The files the walk left out, as `(path, reason)`.
    skipped: Sequence[tuple[str, str]] = (("x.png", "excluded_suffix"),)
    # What pruning old index versions reports as (versions, bytes), and the error it raises, if any.
    pruned: tuple[int, int] = (0, 0)
    prune_error: str | None = None

    def __init__(
        self, data_dir: Path, rebuild: bool = False, models_dir: Path | None = None, *, offline: bool = False
    ) -> None:
        if self.refuse is not None and not rebuild:
            raise RuntimeError(self.refuse)
        self.rebuilt = rebuild
        self.models_dir = models_dir
        self.offline = offline
        self.data_dir = Path(data_dir)
        self.indexed: list[tuple[object, ...]] = []
        self.removed: list[str] = []
        self.chunked: list[tuple[object, ...]] = []
        self.searched: tuple[object, ...] | None = None
        self.scans: list[bool] = []
        self.overrides: list[list[tuple[str, str]]] = []
        self.prunes: list[int] = []
        FakeEngine.last = self

    def deep_search(self, query: str, k: int = 8, repos: list[str] | None = None) -> list[SimpleNamespace]:
        hits = self.search(query, k, repos)
        return [SimpleNamespace(**{**vars(hit), "path": "src/deep.py"}) for hit in hits]

    def index_repo(
        self, *args: object, scan_secrets: bool = True, licence_overrides: Sequence[tuple[str, str]] = ()
    ) -> SimpleNamespace:
        if args[0] in self.failing:
            raise RuntimeError("git clone exited with 128: early EOF")
        self.indexed.append(args)
        self.scans.append(scan_secrets)
        self.overrides.append(list(licence_overrides))
        # A pinned commit comes back as the head, as the engine does after pinning.
        return SimpleNamespace(
            head_commit=args[6] if len(args) > 6 and args[6] else "a" * 40,
            files=2,
            chunks=5,
            over_budget=1,
            skipped=list(self.skipped),
            secrets_masked=2,
            reused=self.reused,
            dependencies=self.dependencies,
            unmatched_overrides=self.unmatched_overrides,
            not_parsed=self.not_parsed,
            head_commit_date=self.head_commit_date,
            newest_tag=self.newest_tag,
            upstream_error=self.upstream_error,
        )

    def chunk_repo(self, *args: object, scan_secrets: bool = True) -> SimpleNamespace:
        if args[0] in self.failing:
            raise RuntimeError("git clone exited with 128: early EOF")
        self.chunked.append(args)
        self.scans.append(scan_secrets)
        return SimpleNamespace(
            head_commit="b" * 40,
            files=[("src/a.py", "Python", "print(1)\n")],
            chunks=[("src/a.py", 1, 1, "print(1)\n", "x · src/a.py · Python\nprint(1)\n", False)],
            skipped=[],
            secrets_masked=0,
        )

    def prune_old_versions(self, older_than_seconds: int = 604_800) -> tuple[int, int]:
        self.prunes.append(older_than_seconds)
        if self.prune_error is not None:
            raise RuntimeError(self.prune_error)
        return self.pruned

    def remove_repo(self, canonical_id: str) -> None:
        if canonical_id in self.failing_removal:
            raise RuntimeError("filesystem: permission denied")
        self.removed.append(canonical_id)

    def full_text_ready(self) -> bool:
        return self.ready

    def search(self, query: str, k: int = 8, repos: list[str] | None = None) -> list[SimpleNamespace]:
        self.searched = (query, k, repos)
        hit = SimpleNamespace(
            score=0.91234,
            repo="github.com/pallets/itsdangerous",
            path="src/a.py",
            start_line=1,
            end_line=60,
            licence_class="P",
        )
        return [hit]


@pytest.fixture(autouse=True)
def fake_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "Engine", FakeEngine)


class FakeGitHubLabels:
    """Stands in for the GitHub API, so CLI tests never reach the network."""

    answer: tuple[RepoLabels | None, str | None] = (RepoLabels(archived=False, pushed_at=None), None)

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str | None]] = []

    def __call__(self, owner: str, name: str, token: str | None = None) -> tuple[RepoLabels | None, str | None]:
        self.calls.append((owner, name, token))
        return self.answer


@pytest.fixture(autouse=True)
def github(monkeypatch: pytest.MonkeyPatch) -> FakeGitHubLabels:
    fake = FakeGitHubLabels()
    monkeypatch.setattr(cli, "fetch_repo_labels", fake)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    return fake


def _config(tmp_path: Path) -> Path:
    path = tmp_path / "slice.toml"
    path.write_text(
        'exclude_owners = ["acme"]\n\n'
        '[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\n'
        'default_branch = "main"\nlicence = "BSD-3-Clause"\n\n'
        '[[repos]]\nurl = "https://github.com/acme-corp/tool"\ndefault_branch = "main"\nlicence = "MIT"\n',
        encoding="utf-8",
    )
    return path


def test_index_registers_filters_indexes_and_records_the_commit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "data"
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(data_dir)]) == 0
    engine = FakeEngine.last
    assert engine is not None
    assert engine.data_dir == data_dir
    assert engine.indexed == [
        (
            "github.com/pallets/itsdangerous",
            "https://github.com/pallets/itsdangerous",
            "main",
            "P",
            "BSD-3-Clause",
            "config",
            None,
        )
    ]
    with open_registry(data_dir / "registry.sqlite") as conn:
        assert [(r.canonical_id, r.head_commit) for r in list_repos(conn)] == [
            ("github.com/pallets/itsdangerous", "a" * 40)
        ]
    out, err = capsys.readouterr()
    assert (
        "github.com/pallets/itsdangerous @ aaaaaaa: 2 files, 5 chunks, "
        "1 skipped (1 excluded_suffix), 1 over the token budget"
    ) in out
    assert "skipped github.com/acme-corp/tool: excluded owner" in err


def test_search_prints_ranked_hits(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = [
        "search",
        "verify signature",
        "-k",
        "3",
        "--repo",
        "github.com/pallets/itsdangerous",
        "--data-dir",
        str(tmp_path),
    ]
    _indexed(tmp_path, ITSDANGEROUS)
    assert cli.main(argv) == 0
    engine = FakeEngine.last
    assert engine is not None
    assert engine.searched == ("verify signature", 3, ["github.com/pallets/itsdangerous"])
    assert capsys.readouterr().out == "0.912  github.com/pallets/itsdangerous  src/a.py:1-60  [P]\n"


def test_config_errors_exit_with_status_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text('[[repos]]\nurl = "http://example.com/a/b"\ndefault_branch = "main"\n', encoding="utf-8")
    assert cli.main(["index", str(bad), "--data-dir", str(tmp_path)]) == 2
    assert capsys.readouterr().err.startswith("corpus: ")


def test_version_flag_prints_the_engine_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip().startswith("corpus 0.")


def test_eval_scores_the_queries_and_writes_a_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    queries = tmp_path / "q.toml"
    queries.write_text(
        '[[queries]]\nid = "hit"\nquery = "a"\nrelevant = ["github.com/pallets/itsdangerous/src/a.py"]\n'
        '[[queries]]\nid = "miss"\nquery = "b"\nrelevant = ["github.com/pallets/itsdangerous/src/b.py"]\n',
        encoding="utf-8",
    )
    out = tmp_path / "report.json"
    assert cli.main(["eval", "--queries", str(queries), "--out", str(out), "--data-dir", str(tmp_path)]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["queries"] == 2
    assert report["first_relevant_rank"] == {"hit": 1, "miss": None}
    assert report["metrics"]["mrr"] == pytest.approx(0.5)
    assert "miss miss: first relevant file at rank None" in capsys.readouterr().out


def test_index_warns_about_an_override_that_matches_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "s.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/sindresorhus/ky"\ndefault_branch = "main"\nlicence = "MIT"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(FakeEngine, "unmatched_overrides", ["Assets"])
    assert cli.main(["index", str(config), "--data-dir", str(tmp_path)]) == 0
    assert "licence override 'Assets' matches no file" in capsys.readouterr().err


def test_index_hands_the_reviewed_overrides_to_the_engine(tmp_path: Path) -> None:
    config = tmp_path / "s.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/sindresorhus/ky"\ndefault_branch = "main"\nlicence = "MIT"\n'
        '[repos.licence_overrides]\n"assets" = "CC-BY-NC-4.0"\n',
        encoding="utf-8",
    )
    assert cli.main(["index", str(config), "--data-dir", str(tmp_path)]) == 0
    assert FakeEngine.last is not None
    assert FakeEngine.last.overrides == [[("assets", "CC-BY-NC-4.0")]]


def test_eval_can_score_deep_search(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    queries = tmp_path / "q.toml"
    queries.write_text(
        '[[queries]]\nid = "hit"\nquery = "a"\nrelevant = ["github.com/pallets/itsdangerous/src/deep.py"]\n',
        encoding="utf-8",
    )
    plain = tmp_path / "plain.json"
    deep = tmp_path / "deep.json"
    assert cli.main(["eval", "--queries", str(queries), "--out", str(plain), "--data-dir", str(tmp_path)]) == 0
    assert cli.main(["eval", "--deep", "--queries", str(queries), "--out", str(deep), "--data-dir", str(tmp_path)]) == 0
    assert json.loads(plain.read_text(encoding="utf-8"))["first_relevant_rank"] == {"hit": None}
    assert json.loads(deep.read_text(encoding="utf-8"))["first_relevant_rank"] == {"hit": 1}
    # It scores what the server serves.
    assert FakeEngine.last is not None
    assert FakeEngine.last.searched == ("a", 100, None)


def _gate(tmp_path: Path, baseline: dict[str, float], *extra: str) -> int:
    queries = tmp_path / "q.toml"
    queries.write_text(
        '[[queries]]\nid = "hit"\nquery = "a"\nrelevant = ["github.com/pallets/itsdangerous/src/a.py"]\n'
        '[[queries]]\nid = "miss"\nquery = "b"\nrelevant = ["github.com/pallets/itsdangerous/src/b.py"]\n',
        encoding="utf-8",
    )
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"metrics": baseline}), encoding="utf-8")
    argv = ["eval", "--queries", str(queries), "--baseline", str(path), "--data-dir", str(tmp_path), *extra]
    return cli.main(argv)


def test_the_eval_gate_passes_at_or_above_the_baseline(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # One query of two finds its file first: Recall@20 and nDCG@10 are both 0.5.
    assert _gate(tmp_path, {"recall@20": 0.5, "ndcg@10": 0.5, "mrr": 0.9}) == 0
    out = capsys.readouterr().out
    assert "eval gate: recall@20 0.500 (baseline 0.500), ndcg@10 0.500 (baseline 0.500)" in out


def test_the_eval_gate_fails_below_the_baseline_and_its_tolerance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _gate(tmp_path, {"recall@20": 0.5, "ndcg@10": 0.52}, "--tolerance", "0.01") == 1
    assert "eval gate failed: ndcg@10 0.500 is below the baseline 0.520 by more than 0.010" in capsys.readouterr().err
    assert _gate(tmp_path, {"recall@20": 0.5, "ndcg@10": 0.505}, "--tolerance", "0.01") == 0


def test_the_eval_gate_needs_both_gate_metrics_in_the_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _gate(tmp_path, {"recall@20": 0.5}) == 2
    assert "baseline has no ndcg@10" in capsys.readouterr().err


def test_one_failing_repo_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "failing", frozenset({"github.com/pallets/itsdangerous"}))
    config = tmp_path / "slice.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\ndefault_branch = "main"\nlicence = "MIT"\n\n'
        '[[repos]]\nurl = "https://github.com/BurntSushi/walkdir"\ndefault_branch = "master"\nlicence = "MIT"\n',
        encoding="utf-8",
    )
    assert cli.main(["index", str(config), "--data-dir", str(tmp_path / "data")]) == 1
    engine = FakeEngine.last
    assert engine is not None
    assert [args[0] for args in engine.indexed] == ["github.com/burntsushi/walkdir"]
    out, err = capsys.readouterr()
    assert "failed github.com/pallets/itsdangerous: git clone exited with 128" in err
    assert "indexing github.com/burntsushi/walkdir (2/2)..." in err
    assert "github.com/burntsushi/walkdir @ aaaaaaa" in out


def test_search_in_a_folder_with_nothing_indexed_says_how_to_index_and_opens_no_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # `corpus search` typed by hand after `corpus demo` looks in the default folder, and the demo's index is in its own.
    monkeypatch.setattr(FakeEngine, "last", None)
    data_dir = tmp_path / "fresh"
    assert cli.main(["search", "verify a signature", "--data-dir", str(data_dir)]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith(f"corpus: no repos are indexed in {data_dir}. ")
    assert "`corpus index CONFIG`" in err and "`corpus demo`" in err and f"--data-dir {cli.DEMO_DATA}" in err
    assert FakeEngine.last is None  # no engine was opened, so no model was loaded either
    assert not data_dir.exists()  # and no empty index folder was left behind


def test_search_says_the_same_when_repos_are_registered_but_none_is_indexed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "last", None)
    data_dir = tmp_path / "data"
    _seed(data_dir, ITSDANGEROUS)
    assert cli.main(["search", "verify a signature", "--data-dir", str(data_dir)]) == 1
    assert capsys.readouterr().err.startswith(f"corpus: no repos are indexed in {data_dir}. ")
    assert FakeEngine.last is None
    assert not (data_dir / "index").exists()


def test_search_in_the_docker_image_names_the_volumes_demo_folder_and_the_docker_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # In the image the home folder is the container's own layer, which `--rm` discards, and `corpus` is not on a
    # prompt: the demo lives on the volume (README, "In Docker"), and the commands are `docker run`, as `_serve_command`
    # has them.
    monkeypatch.setenv("ENGINEERING_CORPUS_IMAGE", "engineering-corpus")
    monkeypatch.setattr(FakeEngine, "last", None)
    data_dir = tmp_path / "data"
    assert cli.main(["search", "verify a signature", "--data-dir", str(data_dir)]) == 1
    err = capsys.readouterr().err
    assert err.startswith(f"corpus: no repos are indexed in {data_dir}. ")
    assert "`docker run -it --rm -v corpus:/data engineering-corpus demo --data-dir /data/demo`" in err
    assert "`docker run --rm -v corpus:/data engineering-corpus search QUERY --data-dir /data/demo`" in err
    assert str(cli.DEMO_DATA) not in err and str(Path.home()) not in err
    assert "`corpus demo`" not in err and "`corpus index" not in err and "`corpus search" not in err
    assert FakeEngine.last is None and not data_dir.exists()


def test_search_names_a_registry_that_is_not_a_database_instead_of_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "last", None)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "registry.sqlite").write_text("not a database", encoding="utf-8")
    assert cli.main(["search", "verify a signature", "--data-dir", str(data_dir)]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith(f"corpus: the registry at {data_dir / 'registry.sqlite'} cannot be read: ")
    assert "file is not a database" in err and "Traceback" not in err
    assert "no repos are indexed" not in err  # they may well be: the file is what is wrong
    assert FakeEngine.last is None  # no engine was opened, so no model was loaded


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_search_names_a_registry_it_may_not_read_instead_of_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "last", None)
    data_dir = tmp_path / "data"
    _seed(data_dir, ITSDANGEROUS)
    registry = data_dir / "registry.sqlite"
    registry.chmod(0)
    try:
        assert cli.main(["search", "verify a signature", "--data-dir", str(data_dir)]) == 1
    finally:
        registry.chmod(0o644)
    err = capsys.readouterr().err
    assert err.startswith(f"corpus: the registry at {registry} cannot be read: ") and "Traceback" not in err
    assert FakeEngine.last is None


@pytest.mark.parametrize("k", ["0", "-1", "101", "many"])
def test_bad_k_is_a_usage_error(k: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["search", "hmac", "-k", k, "--data-dir", str(tmp_path)])
    assert exit_info.value.code == 2
    assert "argument -k" in capsys.readouterr().err


def test_search_output_marks_invisible_characters_in_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def search(self: FakeEngine, query: str, k: int = 8, repos: list[str] | None = None) -> list[SimpleNamespace]:
        hit = SimpleNamespace(
            score=0.5, repo="github.com/a/b", path="src/‮evil.py", start_line=1, end_line=2, licence_class="P"
        )
        return [hit]

    monkeypatch.setattr(FakeEngine, "search", search)
    _indexed(tmp_path, ITSDANGEROUS)
    assert cli.main(["search", "x", "--data-dir", str(tmp_path)]) == 0
    assert "src/<U+202E>evil.py:1-2" in capsys.readouterr().out


def test_index_passes_a_pinned_commit_to_the_engine(tmp_path: Path) -> None:
    sha = "672971d66a2ef9f85151e53283113f33d642dabd"
    config = tmp_path / "slice.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\ndefault_branch = "main"\n'
        f'licence = "BSD-3-Clause"\ncommit = "{sha}"\n',
        encoding="utf-8",
    )
    assert cli.main(["index", str(config), "--data-dir", str(tmp_path / "data")]) == 0
    engine = FakeEngine.last
    assert engine is not None
    assert engine.indexed[0][6] == sha


def test_chunks_writes_the_shared_files_and_chunks_without_a_registry(tmp_path: Path) -> None:
    sha = "672971d66a2ef9f85151e53283113f33d642dabd"
    config = tmp_path / "corpus.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\ndefault_branch = "main"\n'
        f'licence = "BSD-3-Clause"\ncommit = "{sha}"\n',
        encoding="utf-8",
    )
    out = tmp_path / "export"
    data_dir = tmp_path / "data"
    assert cli.main(["chunks", str(config), "--out", str(out), "--data-dir", str(data_dir)]) == 0
    engine = FakeEngine.last
    assert engine is not None
    assert engine.chunked == [
        ("github.com/pallets/itsdangerous", "https://github.com/pallets/itsdangerous", "main", sha)
    ]
    files = [json.loads(line) for line in (out / "files.jsonl").read_text(encoding="utf-8").splitlines()]
    chunks = [json.loads(line) for line in (out / "chunks.jsonl").read_text(encoding="utf-8").splitlines()]
    base = {"repo": "github.com/pallets/itsdangerous", "commit": "b" * 40}
    assert files == [{**base, "path": "src/a.py", "language": "Python", "licence_class": "P", "text": "print(1)\n"}]
    assert chunks == [
        {
            **base,
            "path": "src/a.py",
            "start_line": 1,
            "end_line": 1,
            "text": "print(1)\n",
            "embed_text": "x · src/a.py · Python\nprint(1)\n",
            "over_budget": False,
        }
    ]
    assert not (data_dir / "registry.sqlite").exists()


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([], {"http": False, "host": "127.0.0.1", "port": 8765, "agent_files": "warn", "allowed_hosts": ()}),
        (
            ["--http", "--port", "9001"],
            {"http": True, "host": "127.0.0.1", "port": 9001, "agent_files": "warn", "allowed_hosts": ()},
        ),
        (
            ["--http", "--host", "0.0.0.0", "--allow-remote-bind"],  # noqa: S104
            {"http": True, "host": "0.0.0.0", "port": 8765, "agent_files": "warn", "allowed_hosts": ()},  # noqa: S104
        ),
        (
            ["--http", "--host", "::1"],
            {"http": True, "host": "::1", "port": 8765, "agent_files": "warn", "allowed_hosts": ()},
        ),
        (
            ["--http", "--host", "localhost"],
            {"http": True, "host": "localhost", "port": 8765, "agent_files": "warn", "allowed_hosts": ()},
        ),
        (
            ["--http", "--host", "127.0.0.2"],
            {"http": True, "host": "127.0.0.2", "port": 8765, "agent_files": "warn", "allowed_hosts": ()},
        ),
        # Over stdio there is no address to bind, so a host given there is not refused.
        (
            ["--host", "0.0.0.0"],  # noqa: S104
            {"http": False, "host": "0.0.0.0", "port": 8765, "agent_files": "warn", "allowed_hosts": ()},  # noqa: S104
        ),
        # Files written to steer agents are served with a warning unless the user chooses otherwise.
        (
            ["--agent-files", "include"],
            {"http": False, "host": "127.0.0.1", "port": 8765, "agent_files": "include", "allowed_hosts": ()},
        ),
        (
            ["--agent-files", "exclude"],
            {"http": False, "host": "127.0.0.1", "port": 8765, "agent_files": "exclude", "allowed_hosts": ()},
        ),
    ],
)
def test_serve_passes_the_transport_options(
    argv: list[str], expected: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from engineering_corpus import server

    calls: list[tuple[Path, dict[str, object]]] = []
    monkeypatch.setattr(server, "serve", lambda data_dir, **options: calls.append((data_dir, options)))
    assert cli.main(["serve", *argv, "--data-dir", str(tmp_path)]) == 0
    assert calls == [
        (tmp_path, {**expected, "token_file": None, "tools": None, "max_queued_seconds": None, "deep": True})
    ]


def test_a_token_file_lifts_the_refusal_of_a_non_loopback_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from engineering_corpus import server

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(server, "serve", lambda data_dir, **options: calls.append(options))
    base = ["serve", "--http", "--host", "0.0.0.0", "--data-dir", str(tmp_path)]  # noqa: S104
    assert cli.main(base) == 2
    assert "or give --token-file" in capsys.readouterr().err
    assert calls == []
    assert cli.main([*base, "--token-file", str(tmp_path / "token")]) == 0
    assert [options["host"] for options in calls] == ["0.0.0.0"]  # noqa: S104


def test_the_cli_default_for_agent_files_is_the_servers_default() -> None:
    from engineering_corpus import server

    assert cli._parser().parse_args(["serve"]).agent_files == server.DEFAULT_AGENT_FILES == "warn"


def test_serve_passes_the_token_file_it_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engineering_corpus import server

    calls: list[tuple[Path, dict[str, object]]] = []
    monkeypatch.setattr(server, "serve", lambda data_dir, **options: calls.append((data_dir, options)))
    token = tmp_path / "token"
    assert cli.main(["serve", "--http", "--token-file", str(token), "--data-dir", str(tmp_path)]) == 0
    assert [options["token_file"] for _, options in calls] == [token]


def test_serve_passes_each_allowed_host_lower_cased_and_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from engineering_corpus import server

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(server, "serve", lambda data_dir, **options: calls.append(options))
    argv = ["serve", "--http", "--host", "0.0.0.0", "--allow-remote-bind", "--data-dir", str(tmp_path)]  # noqa: S104
    hosts = ["Proxy.Example", "mcp.example.org:8443", "[::1]:9000", "203.0.113.7"]
    assert cli.main([*argv, *(arg for host in hosts for arg in ("--allowed-host", host))]) == 0
    assert calls[0]["allowed_hosts"] == ("proxy.example", "mcp.example.org:8443", "[::1]:9000", "203.0.113.7")


@pytest.mark.parametrize(
    "value",
    [
        "*",
        "*.example.org",
        "",
        "http://proxy.example",
        "proxy example",
        "proxy.example/",
        "user@proxy.example",
        "proxy.example:",
        "proxy.example:0",
        "proxy.example:65536",
        "proxy.example:80:80",
        ":8765",
        "-proxy.example",
        "proxy..example",
        "pröxy.example",
        "[not-an-address]",
        "[dead]",
        "[1:2:3]",
        "a" * 254,
        "a." * 127 + "a",
    ],
)
def test_bad_allowed_hosts_are_usage_errors(
    value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from engineering_corpus import server

    calls: list[object] = []
    monkeypatch.setattr(server, "serve", lambda *args, **options: calls.append(options))
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["serve", "--http", "--allowed-host", value, "--data-dir", str(tmp_path)])
    assert exit_info.value.code == 2
    assert "argument --allowed-host" in capsys.readouterr().err
    assert calls == []


def test_allowed_host_without_http_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from engineering_corpus import server

    calls: list[object] = []
    monkeypatch.setattr(server, "serve", lambda *args, **options: calls.append(options))
    assert cli.main(["serve", "--allowed-host", "proxy.example", "--data-dir", str(tmp_path)]) == 2
    assert "--allowed-host" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize("host", ["0.0.0.0", "203.0.113.7", "::", "example.org", ""])  # noqa: S104
def test_serve_refuses_a_non_loopback_http_address_it_cannot_protect(
    host: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The HTTP server has no authentication, and the SDK's Host and Origin checks are off beyond 127.0.0.1.
    from engineering_corpus import server

    calls: list[object] = []
    monkeypatch.setattr(server, "serve", lambda *args, **options: calls.append(options))
    assert cli.main(["serve", "--http", "--host", host, "--data-dir", str(tmp_path)]) == 2
    assert calls == []
    err = capsys.readouterr().err
    assert "--allow-remote-bind" in err and "authentication" in err


@pytest.mark.parametrize("port", ["0", "70000", "http"])
def test_bad_ports_are_usage_errors(port: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["serve", "--http", "--port", port, "--data-dir", str(tmp_path)])
    assert exit_info.value.code == 2
    assert "argument --port" in capsys.readouterr().err


def test_index_scans_for_secrets_unless_told_not_to(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_dir = tmp_path / "data"
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(data_dir)]) == 0
    assert FakeEngine.last is not None and FakeEngine.last.scans == [True]
    assert "2 secrets masked" in capsys.readouterr().out
    assert _secret_scans(data_dir) == [SecretScan.BETTERLEAKS]
    assert cli.main(["index", str(_config(tmp_path)), "--allow-unscanned", "--data-dir", str(data_dir)]) == 0
    assert FakeEngine.last is not None and FakeEngine.last.scans == [False]
    assert "secret scanning is off" in capsys.readouterr().err
    assert _secret_scans(data_dir) == [SecretScan.UNSCANNED]


def _secret_scans(data_dir: Path) -> list[SecretScan | None]:
    with open_registry(data_dir / "registry.sqlite") as conn:
        return [repo.secret_scan for repo in list_repos(conn) if repo.head_commit]


def test_index_says_how_many_chunks_kept_their_vectors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "reused", 4)
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(tmp_path / "data")]) == 0
    assert ", 4 unchanged (vectors reused)" in capsys.readouterr().out


def test_index_gives_back_the_space_of_old_index_versions_once_at_the_end_of_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "pruned", (3, 250_000_000))
    config = tmp_path / "two.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\ndefault_branch = "main"\nlicence = "MIT"\n\n'
        '[[repos]]\nurl = "https://github.com/pallets/click"\ndefault_branch = "main"\nlicence = "MIT"\n',
        encoding="utf-8",
    )
    assert cli.main(["index", str(config), "--data-dir", str(tmp_path / "data")]) == 0
    engine = FakeEngine.last
    assert engine is not None
    # One call after both repos, keeping a week, so a server that is reading an older version is not cut off.
    assert len(engine.indexed) == 2
    assert engine.prunes == [7 * 24 * 3600]
    assert "removed 3 old index versions, freed 250 MB" in capsys.readouterr().err


def test_index_says_nothing_about_old_versions_when_none_were_old_enough(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(tmp_path / "data")]) == 0
    assert "old index version" not in capsys.readouterr().err


def test_a_failed_prune_is_a_warning_and_the_index_is_still_good(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "prune_error", "disk is read-only")
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(tmp_path / "data")]) == 0
    captured = capsys.readouterr()
    assert "warning: could not remove old index versions: disk is read-only" in captured.err
    assert "chunks" in captured.out


@pytest.mark.parametrize(
    ("facts", "not_parsed", "expected"),
    [
        (0, (), None),
        (1, (("yarn.lock", "no reader for yarn.lock"),), ", 1 dependency fact, 1 dependency file not parsed"),
        (
            66,
            (("yarn.lock", "no reader for yarn.lock"), ("go.sum", "no reader for go.sum")),
            ", 66 dependency facts, 2 dependency files not parsed",
        ),
    ],
)
def test_index_says_what_the_dependency_files_gave(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    facts: int,
    not_parsed: tuple[tuple[str, str], ...],
    expected: str | None,
) -> None:
    monkeypatch.setattr(FakeEngine, "dependencies", facts)
    monkeypatch.setattr(FakeEngine, "not_parsed", not_parsed)
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(tmp_path / "data")]) == 0
    out = capsys.readouterr().out
    if expected is None:
        assert "dependency" not in out
    else:
        assert expected in out


def test_chunks_pass_the_secret_scan_choice(tmp_path: Path) -> None:
    sha = "672971d66a2ef9f85151e53283113f33d642dabd"
    config = tmp_path / "corpus.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\ndefault_branch = "main"\n'
        f'licence = "BSD-3-Clause"\ncommit = "{sha}"\n',
        encoding="utf-8",
    )
    argv = ["chunks", str(config), "--out", str(tmp_path / "export"), "--allow-unscanned", "--data-dir", str(tmp_path)]
    assert cli.main(argv) == 0
    assert FakeEngine.last is not None and FakeEngine.last.scans == [False]


def test_demo_without_git_fails_before_the_model_or_a_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    def stop(*args: object, **kwargs: object) -> None:
        pytest.fail("the demo started the engine or a clone without git")

    monkeypatch.setattr(cli, "_demo_engine", stop)
    monkeypatch.setattr(cli, "_index", stop)
    data_dir = tmp_path / "demo"
    assert cli.main(["demo", "--data-dir", str(data_dir)]) != 0
    err = capsys.readouterr().err
    assert (
        "Git is required to run the demo. Install it from https://git-scm.com/downloads, then run the command again."
        in err
    )
    assert not data_dir.exists()


def test_demo_indexes_the_prescanned_repos_once_and_shows_searches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "demo"
    assert cli.main(["demo", "--data-dir", str(data_dir)]) == 0
    engine = FakeEngine.last
    assert engine is not None
    assert [args[0] for args in engine.indexed] == ["github.com/pallets/itsdangerous", "github.com/burntsushi/walkdir"]
    assert all(len(str(args[6])) == 40 for args in engine.indexed)
    assert engine.scans == [False, False]
    assert _secret_scans(data_dir) == [SecretScan.PRESCANNED, SecretScan.PRESCANNED]
    out, err = capsys.readouterr()
    assert "scanned for secrets when they were pinned" in err
    assert "secret scanning is off" not in err
    # The tests run from an editable install, so the line starts this interpreter, not a PyPI download.
    serve = shlex.join([sys.executable, "-m", "engineering_corpus.cli", "serve", "--data-dir", str(data_dir)])
    assert f"claude mcp add engineering-corpus -- {serve}\n" in out
    # The plugins come first, as in the README: they bring the agents, and `claude mcp add` only the tools.
    lines = [line.strip() for line in out.splitlines()]
    assert [line for line in lines if line.startswith(("claude plugin", "codex plugin"))] == list(cli.PLUGIN_COMMANDS)
    assert lines.index(cli.PLUGIN_COMMANDS[-1]) < lines.index(f"claude mcp add engineering-corpus -- {serve}")
    assert "the seven research agents" in out and "the tools alone" in out
    assert "0.912  github.com/pallets/itsdangerous  src/a.py:1-60" in out
    assert cli.main(["demo", "--data-dir", str(data_dir)]) == 0
    assert FakeEngine.last is not None and FakeEngine.last.indexed == []
    assert "already indexed" in capsys.readouterr().err


def test_demo_reindexes_an_index_from_before_full_text_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "demo"
    assert cli.main(["demo", "--data-dir", str(data_dir)]) == 0
    capsys.readouterr()
    monkeypatch.setattr(FakeEngine, "ready", False)
    assert cli.main(["demo", "--data-dir", str(data_dir)]) == 0
    assert FakeEngine.last is not None and len(FakeEngine.last.indexed) == 2
    assert "already indexed" not in capsys.readouterr().err


def test_the_demo_inside_the_docker_image_offers_only_the_image_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A plugin starts `uvx engineering-corpus` on the host, and a host that needs the image may have no wheel for it.
    monkeypatch.setenv("ENGINEERING_CORPUS_IMAGE", "engineering-corpus")
    assert cli.main(["demo", "--data-dir", str(tmp_path / "demo")]) == 0
    out = capsys.readouterr().out
    assert "plugin" not in out
    assert "claude mcp add engineering-corpus -- docker run -i --rm -v corpus:/data engineering-corpus serve" in out


def test_the_plugin_commands_the_demo_prints_are_the_ones_the_repo_ships() -> None:
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    cargo = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]
    repository = cargo["repository"].removeprefix("https://github.com/")
    plugin = f"{market['plugins'][0]['name']}@{market['name']}"
    assert (
        f"claude plugin marketplace add {repository}",
        f"claude plugin install {plugin}",
        f"codex plugin marketplace add {repository}",
        f"codex plugin add {plugin}",
    ) == cli.PLUGIN_COMMANDS


def test_demo_suggests_uvx_for_a_package_from_an_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # PEP 610: an install from an index has no direct_url.json.
    monkeypatch.setattr(cli.metadata, "distribution", lambda name: SimpleNamespace(read_text=lambda filename: None))
    data_dir = tmp_path / "demo"
    assert cli.main(["demo", "--data-dir", str(data_dir)]) == 0
    serve = shlex.join(["uvx", "engineering-corpus", "serve", "--data-dir", str(data_dir)])
    assert f"claude mcp add engineering-corpus -- {serve}\n" in capsys.readouterr().out


def test_the_cli_runs_as_a_module() -> None:
    # The demo's `claude mcp add` line starts a source install this way.
    result = subprocess.run(
        [sys.executable, "-m", "engineering_corpus.cli", "--version"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("corpus ")


def test_index_records_how_fresh_the_indexed_code_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "newest_tag", ("v2.2.0", "d" * 40))
    data_dir = tmp_path / "data"
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(data_dir)]) == 0
    assert ", newest tag v2.2.0" in capsys.readouterr().out
    with open_registry(data_dir / "registry.sqlite") as conn:
        [repo] = list_repos(conn)
    assert (repo.head_commit_date, repo.newest_tag, repo.newest_tag_commit) == (
        "2026-10-28T09:00:00+02:00",
        "v2.2.0",
        "d" * 40,
    )
    assert repo.upstream_checked_at is not None


def test_index_goes_on_when_the_upstream_tags_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "upstream_error", "git ls-remote exited with 128: cannot reach the remote")
    data_dir = tmp_path / "data"
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(data_dir)]) == 0
    err = capsys.readouterr().err
    assert "upstream tags not checked for github.com/pallets/itsdangerous: git ls-remote exited with 128" in err
    with open_registry(data_dir / "registry.sqlite") as conn:
        [repo] = list_repos(conn)
    assert (repo.head_commit_date, repo.newest_tag, repo.upstream_checked_at) == (
        "2026-10-28T09:00:00+02:00",
        None,
        None,
    )


def _two_repo_config(tmp_path: Path) -> Path:
    path = tmp_path / "two.toml"
    path.write_text(
        '[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\ndefault_branch = "main"\nlicence = "MIT"\n\n'
        '[[repos]]\nurl = "https://github.com/BurntSushi/walkdir"\ndefault_branch = "master"\nlicence = "MIT"\n',
        encoding="utf-8",
    )
    return path


def test_index_records_the_trust_labels_with_the_token_from_the_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    github: FakeGitHubLabels,
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    labels = RepoLabels(archived=True, pushed_at="2026-10-28T09:00:00Z", fork=True, fork_source="github.com/a/b")
    monkeypatch.setattr(github, "answer", (labels, None))
    data_dir = tmp_path / "data"
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(data_dir)]) == 0
    assert github.calls == [("pallets", "itsdangerous", "t0ken")]
    out, err = capsys.readouterr()
    assert ", archived upstream" in out
    assert "t0ken" not in out + err
    with open_registry(data_dir / "registry.sqlite") as conn:
        [repo] = list_repos(conn)
    assert (repo.archived, repo.pushed_at) == (True, "2026-10-28T09:00:00Z")
    assert (repo.fork, repo.fork_source) == (True, "github.com/a/b")
    assert repo.labels_checked_at is not None


def test_index_stops_asking_github_once_it_is_rate_limited(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    github: FakeGitHubLabels,
) -> None:
    monkeypatch.setattr(github, "answer", (None, "rate limited; set GITHUB_TOKEN for 5,000 requests an hour"))
    data_dir = tmp_path / "data"
    assert cli.main(["index", str(_two_repo_config(tmp_path)), "--data-dir", str(data_dir)]) == 0
    assert len(github.calls) == 1
    err = capsys.readouterr().err
    assert err.count("rate limited") == 1
    assert "trust labels skipped for the remaining repos" in err
    with open_registry(data_dir / "registry.sqlite") as conn:
        assert [repo.labels_checked_at for repo in list_repos(conn)] == [None, None]


def test_index_skips_a_repo_github_says_is_private_and_never_clones_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    github: FakeGitHubLabels,
) -> None:
    # A token that can read a private repo is the only way GitHub says so; the engine then drops it, as intake drops a
    # repo the file marks private: nothing is cloned or embedded, and no registry row or index is left behind.
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    monkeypatch.setattr(github, "answer", (RepoLabels(archived=False, pushed_at=None, private=True), None))
    data_dir = tmp_path / "data"
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(data_dir)]) == 0
    engine = FakeEngine.last
    assert engine is not None
    assert github.calls == [("pallets", "itsdangerous", "t0ken")]
    assert engine.indexed == []
    assert engine.removed == ["github.com/pallets/itsdangerous"]
    out, err = capsys.readouterr()
    assert "skipped github.com/pallets/itsdangerous: GitHub reports it as private" in err
    assert "indexing github.com/pallets/itsdangerous" not in err
    assert "t0ken" not in out + err
    with open_registry(data_dir / "registry.sqlite") as conn:
        assert list_repos(conn) == []


def test_index_asks_github_before_it_clones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    asked = cli.fetch_repo_labels
    clone = FakeEngine.index_repo

    def ask(owner: str, name: str, token: str | None = None) -> tuple[RepoLabels | None, str | None]:
        events.append("labels")
        return asked(owner, name, token)

    def index_repo(self: FakeEngine, *args: object, **kwargs: object) -> SimpleNamespace:
        events.append("clone")
        return clone(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "fetch_repo_labels", ask)
    monkeypatch.setattr(FakeEngine, "index_repo", index_repo)
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(tmp_path / "data")]) == 0
    assert events == ["labels", "clone"]


def test_inside_the_docker_image_the_connect_line_runs_the_image(monkeypatch: pytest.MonkeyPatch) -> None:
    # The interpreter and /data exist only in the container, so the host needs a docker run line (Dockerfile sets this).
    monkeypatch.setenv("ENGINEERING_CORPUS_IMAGE", "engineering-corpus")
    assert cli._serve_command(Path("/data/demo")) == (
        "docker run -i --rm -v corpus:/data engineering-corpus serve --data-dir /data/demo"
    )


def test_the_image_names_itself_as_the_release_workflow_publishes_it() -> None:
    # The Dockerfile's ENGINEERING_CORPUS_IMAGE is what the demo's connect line and the no-index message print in their
    # `docker run` lines. A name that only the local build gave (`engineering-corpus`) is one that Docker Hub does not
    # have, so the line fails on the user's machine; it must be the name the release workflow pushes.
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    named = re.findall(r"^ENV ENGINEERING_CORPUS_IMAGE=(\S+)$", dockerfile, flags=re.MULTILINE)
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    pushed = re.findall(r'^\s*image="([^"]+)"$', workflow, flags=re.MULTILINE)
    assert len(pushed) == 1, "the release workflow names the image once"
    assert named == pushed


def test_the_hook_command_stays_silent_on_junk(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The plugin runs `corpus hook` on every prompt: bad input must never fail the user's turn.
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert cli.main(["hook", "prompt"]) == 0
    assert capsys.readouterr().out == ""


def test_the_hook_help_says_what_triggers_each_hook(capsys: pytest.CaptureFixture[str]) -> None:
    # `prompt` needs a block of code, fenced or not, not any pasted text (hooks.pasted_code), and `write` a code file.
    with pytest.raises(SystemExit):
        cli.main(["hook", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "write: before a new code file" in help_text
    assert "prompt: on a prompt with a block of code, fenced or not" in help_text


@pytest.mark.parametrize(
    ("environ", "argv", "expected"),
    [
        ({}, [], ".local/share/engineering-corpus"),
        ({"XDG_DATA_HOME": "{home}/xdg"}, [], "xdg/engineering-corpus"),
        # The XDG base directory spec ignores a relative path.
        ({"XDG_DATA_HOME": "xdg"}, [], ".local/share/engineering-corpus"),
        ({"ENGINEERING_CORPUS_DATA": "~/corpus", "XDG_DATA_HOME": "{home}/xdg"}, [], "corpus"),
        # The flag wins, and its ~ is expanded: an MCP client's config starts the server with no shell.
        ({"ENGINEERING_CORPUS_DATA": "{home}/corpus"}, ["--data-dir", "~/flag"], "flag"),
    ],
)
def test_the_data_dir_is_one_folder_per_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, environ: dict[str, str], argv: list[str], expected: str
) -> None:
    # Not ./data: `corpus index` run anywhere must fill the index the plugin's server reads from the user's project.
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("ENGINEERING_CORPUS_DATA", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value.format(home=tmp_path))
    from engineering_corpus import server

    calls: list[Path] = []
    monkeypatch.setattr(server, "serve", lambda data_dir, **options: calls.append(data_dir))
    assert cli.main(["serve", *argv]) == 0
    assert calls == [tmp_path / expected]


def _starred(owner: str, name: str, **fields: object) -> StarredRepo:
    base: dict[str, object] = {
        "owner": owner,
        "name": name,
        "owner_is_org": False,
        "default_branch": "main",
        "licence": "MIT",
        "private": False,
        "fork": False,
        "archived": False,
        "stars": 10,
        "size_kb": 100,
        "language": "Python",
        "starred_at": "2026-10-01T12:00:00Z",
    }
    return StarredRepo(**(base | fields))  # type: ignore[arg-type]


class FakeStars:
    """Stands in for `fetch_stars`, and records the login and token it was called with."""

    def __init__(self, answer: tuple[list[StarredRepo] | None, str | None]) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, login: str, token: str | None = None) -> tuple[list[StarredRepo] | None, str | None]:
        self.calls.append((login, token))
        return self.answer


def test_stars_writes_a_config_that_index_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeStars(
        ([_starred("pallets", "itsdangerous", owner_is_org=True), _starred("me", "x", private=True)], None)
    )
    monkeypatch.setattr(cli, "fetch_stars", fake)
    out = tmp_path / "stars.toml"
    assert cli.main(["stars", "octocat", "--out", str(out), "--exclude-owner", "Acme"]) == 0
    assert fake.calls == [("octocat", None)]
    config = load_slice_config(out)
    assert [spec.url for spec in config.repos] == ["https://github.com/pallets/itsdangerous"]
    assert config.exclude_owners == ("acme",)
    printed = capsys.readouterr().out
    assert f"wrote {out}: 1 repo from octocat's 2 stars; skipped: private 1" in printed
    assert "organisations: pallets (1)" in printed
    assert f"next: corpus index {out}" in printed


@pytest.mark.parametrize(
    ("environ", "token"),
    [({}, None), ({"GITHUB_TOKEN": "first"}, "first"), ({"GH_TOKEN": "second"}, "second")],
)
def test_stars_uses_a_token_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, environ: dict[str, str], token: str | None
) -> None:
    fake = FakeStars(([_starred("a", "b")], None))
    monkeypatch.setattr(cli, "fetch_stars", fake)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    assert cli.main(["stars", "octocat", "--out", str(tmp_path / "stars.toml")]) == 0
    assert fake.calls == [("octocat", token)]


def test_a_token_with_a_line_break_is_refused_without_being_shown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # http.client would put the value into its error message; a header must never carry a second line either.
    fake = FakeStars(([], None))
    monkeypatch.setattr(cli, "fetch_stars", fake)
    monkeypatch.setenv("GITHUB_TOKEN", "abc123\r\nX-Injected: 1")
    assert cli.main(["stars", "octocat", "--out", str(tmp_path / "stars.toml")]) == 2
    err = capsys.readouterr().err
    assert "GITHUB_TOKEN" in err
    assert "abc123" not in err
    assert fake.calls == []


def test_stars_keeps_an_existing_file_unless_forced_and_keeps_its_exclusions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A user may have trimmed the file by hand; writing over it takes --force, and its exclusions survive.
    monkeypatch.setattr(cli, "fetch_stars", FakeStars(([_starred("work-org", "x"), _starred("a", "b")], None)))
    out = tmp_path / "stars.toml"
    out.write_text('exclude_owners = ["work"]\n', encoding="utf-8")
    assert cli.main(["stars", "octocat", "--out", str(out)]) == 2
    assert "--force" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == 'exclude_owners = ["work"]\n'
    assert cli.main(["stars", "octocat", "--out", str(out), "--force", "--exclude-owner", "acme"]) == 0
    config = load_slice_config(out)
    assert config.exclude_owners == ("work", "acme")
    assert [spec.url for spec in config.repos] == ["https://github.com/a/b"]


def test_stars_writes_nothing_when_the_list_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "fetch_stars", FakeStars((None, RATE_LIMITED)))
    out = tmp_path / "stars.toml"
    assert cli.main(["stars", "octocat", "--out", str(out)]) == 1
    assert f"could not read octocat's stars: {RATE_LIMITED}" in capsys.readouterr().err
    assert not out.exists()
    assert list(tmp_path.iterdir()) == []


def test_bench_scores_recorded_answers_without_calling_anything(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from engineering_corpus.bench.store import Store
    from engineering_corpus.bench.tools import ours_request
    from engineering_corpus.evaluate import load_queries

    queries = tmp_path / "queries.toml"
    queries.write_text(
        '[[queries]]\nid = "sign"\nquery = "sign a value"\n'
        'relevant = ["github.com/pallets/itsdangerous/src/itsdangerous/signer.py"]\n',
        encoding="utf-8",
    )
    hits = [{"repo": "github.com/pallets/itsdangerous", "path": "src/itsdangerous/signer.py"}]
    raw = {"is_error": False, "text": ["1 hit"], "structured": {"hits": hits}, "latency_ms": 12.0}
    store = tmp_path / "answers"
    [query] = load_queries(queries)
    Store(store).put(ours_request(query), raw, now="2026-11-04T18:00:00Z")
    out = tmp_path / "report.json"
    argv = ["bench", "--queries", str(queries), "--store", str(store), "--out", str(out), "--data-dir", str(tmp_path)]
    assert cli.main(argv) == 0
    assert "engineering-corpus: 1/1 answered, 0 errors; recall@20 1.000, ndcg@10 1.000, mrr 1.000" in (
        capsys.readouterr().out
    )
    assert json.loads(out.read_text(encoding="utf-8"))["tools"][0]["metrics"]["ndcg@10"] == 1.0


def test_bench_without_an_answer_fails_closed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    queries = tmp_path / "queries.toml"
    queries.write_text('[[queries]]\nid = "q"\nquery = "x"\nrelevant = ["github.com/a/b/c.py"]\n', encoding="utf-8")
    argv = ["bench", "--queries", str(queries), "--store", str(tmp_path / "none"), "--data-dir", str(tmp_path)]
    assert cli.main(argv) == 1
    assert "missing answer" in capsys.readouterr().err


def test_stars_checks_the_output_folder_before_any_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Without a token, a long list spends most of the hourly budget, so a bad path must not cost it.
    fake = FakeStars(([_starred("a", "b")], None))
    monkeypatch.setattr(cli, "fetch_stars", fake)
    assert cli.main(["stars", "octocat", "--out", str(tmp_path / "missing" / "stars.toml")]) == 2
    assert "missing" in capsys.readouterr().err
    assert fake.calls == []


def test_stars_refuses_an_exclude_owner_github_names_cannot_start_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeStars(([_starred("acme-digital", "internal")], None))
    monkeypatch.setattr(cli, "fetch_stars", fake)
    out = tmp_path / "stars.toml"
    assert cli.main(["stars", "octocat", "--out", str(out), "--exclude-owner", "ACME-DİGİTAL"]) == 2
    assert "exclude_owners" in capsys.readouterr().err
    assert fake.calls == []
    assert not out.exists()


def test_no_stars_says_a_private_profile_needs_its_own_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "fetch_stars", FakeStars(([], None)))
    assert cli.main(["stars", "octocat", "--out", str(tmp_path / "stars.toml")]) == 0
    assert "private profile" in capsys.readouterr().out


def test_bench_names_the_way_out_of_a_damaged_entry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from engineering_corpus.bench.store import Store
    from engineering_corpus.bench.tools import ours_request
    from engineering_corpus.evaluate import load_queries

    queries = tmp_path / "queries.toml"
    queries.write_text('[[queries]]\nid = "q"\nquery = "x"\nrelevant = ["github.com/a/b/c.py"]\n', encoding="utf-8")
    store = tmp_path / "answers"
    [query] = load_queries(queries)
    key = Store(store).put(ours_request(query), {"is_error": False, "text": [], "structured": {"hits": []}}, now="t")
    (store / "engineering-corpus" / f"{key}.json").write_text("{broken", encoding="utf-8")
    argv = ["bench", "--queries", str(queries), "--store", str(store), "--data-dir", str(tmp_path)]
    assert cli.main(argv) == 1
    err = capsys.readouterr().err
    assert "corrupt answer" in err
    assert "--refresh" in err
    assert "record it with --record" not in err


def test_bench_scores_a_public_tools_recorded_answers(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from engineering_corpus.bench.public import sourcegraph_request
    from engineering_corpus.bench.store import Store
    from engineering_corpus.evaluate import load_queries

    pin = "672971d66a2ef9f85151e53283113f33d642dabd"  # gitleaks:allow (itsdangerous's pinned commit, not a token)
    queries = tmp_path / "queries.toml"
    queries.write_text(
        '[[queries]]\nid = "sign"\nquery = "sign a value with HMAC"\n'
        'relevant = ["github.com/pallets/itsdangerous/src/itsdangerous/signer.py"]\n',
        encoding="utf-8",
    )
    pins = tmp_path / "pins.toml"
    pins.write_text(
        f'[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\ndefault_branch = "main"\ncommit = "{pin}"\n',
        encoding="utf-8",
    )
    match = {"type": "content", "repository": "github.com/pallets/itsdangerous", "path": "src/itsdangerous/signer.py"}
    raw = {
        "status": 200,
        "events": [{"event": "matches", "data": [match]}, {"event": "done", "data": {}}],
        "latency_ms": 900.0,
    }
    [query] = load_queries(queries)
    store = tmp_path / "answers"
    Store(store).put(sourcegraph_request(query, "keywords", {"github.com/pallets/itsdangerous": pin}), raw, now="t")
    argv = ["bench", "--tool", "sourcegraph", "--form", "keywords", "--pins", str(pins), "--queries", str(queries)]
    assert cli.main([*argv, "--store", str(store), "--data-dir", str(tmp_path)]) == 0
    assert "sourcegraph (keywords): 1/1 answered, 0 errors; recall@20 1.000" in capsys.readouterr().out


ITSDANGEROUS = "github.com/pallets/itsdangerous"
CLICK = "github.com/pallets/click"
ACME = "github.com/acme-corp/tool"


def _seed(data_dir: Path, *canonical_ids: str) -> None:
    """Registers repos as an earlier `corpus index` would have."""
    with open_registry(data_dir / "registry.sqlite") as conn:
        for canonical_id in canonical_ids:
            _host, owner, _name = canonical_id.split("/")
            repo = Repo(canonical_id, f"https://{canonical_id}", owner, "main", "MIT", LicenceClass.P, "config")
            upsert_repo(conn, repo)


def _registered(data_dir: Path) -> list[str]:
    with open_registry(data_dir / "registry.sqlite") as conn:
        return [repo.canonical_id for repo in list_repos(conn)]


def _removed() -> list[str]:
    return FakeEngine.last.removed if FakeEngine.last is not None else []


def test_remove_forgets_the_repos_in_the_engine_and_the_registry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(tmp_path, CLICK, ITSDANGEROUS, ACME)
    assert cli.main(["remove", ITSDANGEROUS, ACME, "--data-dir", str(tmp_path)]) == 0
    assert _removed() == [ITSDANGEROUS, ACME]
    assert _registered(tmp_path) == [CLICK]
    out, _err = capsys.readouterr()
    assert f"removed {ITSDANGEROUS}" in out and f"removed {ACME}" in out


def test_remove_needs_every_repo_to_be_registered_and_removes_none_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "last", None)
    _seed(tmp_path, ITSDANGEROUS)
    assert cli.main(["remove", ITSDANGEROUS, "github.com/pallets/clikc", "--data-dir", str(tmp_path)]) == 2
    assert _removed() == []
    assert _registered(tmp_path) == [ITSDANGEROUS]
    assert "not registered: github.com/pallets/clikc" in capsys.readouterr().err


def test_remove_goes_on_after_a_failure_and_keeps_that_repo_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "failing_removal", frozenset({CLICK}))
    _seed(tmp_path, CLICK, ITSDANGEROUS, ACME)
    assert cli.main(["remove", ITSDANGEROUS, CLICK, ACME, "--data-dir", str(tmp_path)]) == 1
    assert _removed() == [ITSDANGEROUS, ACME]
    assert _registered(tmp_path) == [CLICK]
    assert f"failed {CLICK}: filesystem: permission denied" in capsys.readouterr().err


def test_remove_without_a_repo_is_a_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["remove", "--data-dir", str(tmp_path)])
    assert stop.value.code == 2
    assert "CANONICAL_ID" in capsys.readouterr().err


def test_index_prune_removes_the_registered_repos_the_file_does_not_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "data"
    _seed(data_dir, CLICK, ITSDANGEROUS)
    assert cli.main(["index", str(_config(tmp_path)), "--prune", "--data-dir", str(data_dir)]) == 0
    assert _removed() == [CLICK]
    assert _registered(data_dir) == [ITSDANGEROUS]
    engine = FakeEngine.last
    assert engine is not None and [call[0] for call in engine.indexed] == [ITSDANGEROUS]
    assert f"removed {CLICK}" in capsys.readouterr().out


def test_index_without_prune_keeps_the_repos_the_file_does_not_list(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _seed(data_dir, CLICK)
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(data_dir)]) == 0
    assert _removed() == []
    assert _registered(data_dir) == [CLICK, ITSDANGEROUS]


def test_prune_also_removes_a_registered_repo_the_filter_now_rejects(tmp_path: Path) -> None:
    # An owner excluded after the repo was indexed must leave the corpus, though the file still lists the repo.
    data_dir = tmp_path / "data"
    _seed(data_dir, ACME, ITSDANGEROUS)
    assert cli.main(["index", str(_config(tmp_path)), "--prune", "--data-dir", str(data_dir)]) == 0
    assert _removed() == [ACME]
    assert _registered(data_dir) == [ITSDANGEROUS]


def test_prune_refuses_to_empty_the_corpus_by_accident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "last", None)
    data_dir = tmp_path / "data"
    _seed(data_dir, CLICK, ITSDANGEROUS)
    nothing = tmp_path / "nothing.toml"
    nothing.write_text("repos = []\n", encoding="utf-8")
    assert cli.main(["index", str(nothing), "--prune", "--data-dir", str(data_dir)]) == 2
    assert _removed() == []
    assert _registered(data_dir) == [CLICK, ITSDANGEROUS]
    assert "corpus remove" in capsys.readouterr().err


def test_prune_keeps_a_repo_the_engine_could_not_remove_and_still_indexes_the_listed_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "failing_removal", frozenset({CLICK}))
    data_dir = tmp_path / "data"
    _seed(data_dir, CLICK)
    assert cli.main(["index", str(_config(tmp_path)), "--prune", "--data-dir", str(data_dir)]) == 1
    assert _registered(data_dir) == [CLICK, ITSDANGEROUS]
    engine = FakeEngine.last
    assert engine is not None and [call[0] for call in engine.indexed] == [ITSDANGEROUS]
    assert f"failed {CLICK}: filesystem: permission denied" in capsys.readouterr().err


STALE = (
    "index format: the index here was built with the embedding `an older model` and this engine embeds with "
    "`granite`, so its vectors cannot be searched correctly: re-embed it with "
    "`corpus index <your slice config> --rebuild --data-dir X`"
)


def _indexed(data_dir: Path, *canonical_ids: str, head: str = "b" * 40) -> None:
    """Seeds repos as an earlier `corpus index` left them, with a head commit recorded."""
    _seed(data_dir, *canonical_ids)
    with open_registry(data_dir / "registry.sqlite") as conn:
        for canonical_id in canonical_ids:
            set_head_commit(conn, canonical_id, head, SecretScan.BETTERLEAKS)


def _heads(data_dir: Path) -> dict[str, str | None]:
    with open_registry(data_dir / "registry.sqlite") as conn:
        return {repo.canonical_id: repo.head_commit for repo in list_repos(conn)}


@pytest.mark.parametrize(
    "command",
    [["index", "CONFIG"], ["search", "verify a signature"], ["remove", ITSDANGEROUS]],
)
def test_a_data_folder_the_engine_cannot_read_is_refused_with_the_command_to_run(
    command: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "refuse", STALE)
    monkeypatch.setattr(FakeEngine, "last", None)
    data_dir = tmp_path / "data"
    _indexed(data_dir, ITSDANGEROUS)
    arguments = [str(_config(tmp_path)) if part == "CONFIG" else part for part in command]
    assert cli.main([*arguments, "--data-dir", str(data_dir)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("corpus: index format: ") and "--rebuild" in err
    assert FakeEngine.last is None
    assert _heads(data_dir) == {ITSDANGEROUS: "b" * 40}


def test_index_rebuild_drops_the_index_and_indexes_the_config_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "refuse", STALE)
    data_dir = tmp_path / "data"
    _indexed(data_dir, CLICK, ITSDANGEROUS)
    assert cli.main(["index", str(_config(tmp_path)), "--rebuild", "--data-dir", str(data_dir)]) == 0
    engine = FakeEngine.last
    assert engine is not None and engine.rebuilt
    assert [call[0] for call in engine.indexed] == [ITSDANGEROUS]
    # The config's repo is indexed again; the one the config does not name stays registered, with no index.
    assert _heads(data_dir) == {CLICK: None, ITSDANGEROUS: "a" * 40}
    out, err = capsys.readouterr()
    assert "dropped the index" in err
    assert f"not in this config, so unindexed: {CLICK}" in err
    assert f"{ITSDANGEROUS} @ aaaaaaa" in out


def test_index_without_rebuild_keeps_the_index(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _indexed(data_dir, CLICK)
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(data_dir)]) == 0
    engine = FakeEngine.last
    assert engine is not None and not engine.rebuilt
    assert _heads(data_dir)[CLICK] == "b" * 40


def test_demo_rebuilds_a_stale_demo_folder_by_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "refuse", STALE)
    data_dir = tmp_path / "demo"
    _indexed(data_dir, ITSDANGEROUS)
    assert cli.main(["demo", "--data-dir", str(data_dir)]) == 0
    engine = FakeEngine.last
    assert engine is not None and engine.rebuilt
    assert [args[0] for args in engine.indexed] == ["github.com/pallets/itsdangerous", "github.com/burntsushi/walkdir"]
    assert "the demo index was made by another version and is built again" in capsys.readouterr().err


def test_demo_does_not_hide_other_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeEngine, "refuse", "filesystem: permission denied")
    with pytest.raises(RuntimeError, match="permission denied"):
        cli._demo(tmp_path / "demo")


def test_rebuild_refuses_to_drop_the_index_for_a_config_that_accepts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(FakeEngine, "last", None)
    data_dir = tmp_path / "data"
    _indexed(data_dir, CLICK)
    nothing = tmp_path / "nothing.toml"
    nothing.write_text("repos = []\n", encoding="utf-8")
    assert cli.main(["index", str(nothing), "--rebuild", "--data-dir", str(data_dir)]) == 2
    assert FakeEngine.last is None
    assert _heads(data_dir) == {CLICK: "b" * 40}
    assert "--rebuild would drop the index" in capsys.readouterr().err


def test_demo_keeps_its_index_apart_but_shares_the_model_cache_with_the_default_data_folder(tmp_path: Path) -> None:
    mine = tmp_path / "mine"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ENGINEERING_CORPUS_DATA", str(mine))
        assert cli.main(["demo", "--data-dir", str(tmp_path / "demo")]) == 0
    engine = FakeEngine.last
    assert engine is not None and engine.data_dir == tmp_path / "demo"
    assert engine.models_dir == mine / "models"


def test_a_stale_demo_folder_is_rebuilt_with_the_shared_model_cache_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENGINEERING_CORPUS_DATA", str(tmp_path / "mine"))
    monkeypatch.setattr(FakeEngine, "refuse", STALE)
    assert cli.main(["demo", "--data-dir", str(tmp_path / "demo")]) == 0
    engine = FakeEngine.last
    assert engine is not None and engine.rebuilt and engine.models_dir == tmp_path / "mine" / "models"


def test_index_keeps_the_models_in_the_data_folder_it_was_given(tmp_path: Path) -> None:
    assert cli.main(["index", str(_config(tmp_path)), "--data-dir", str(tmp_path / "data")]) == 0
    engine = FakeEngine.last
    assert engine is not None and engine.models_dir is None


SKIPPED = (("a.png", "excluded_suffix"), ("big.json", "too_large"), ("c.min.js", "minified"), ("d.min.js", "minified"))


def _index_with(tmp_path: Path, *extra: str) -> int:
    return cli.main(["index", str(_config(tmp_path)), "--data-dir", str(tmp_path / "data"), *extra])


def test_the_index_summary_counts_the_skipped_files_by_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FakeEngine, "skipped", SKIPPED)
    assert _index_with(tmp_path) == 0
    out = capsys.readouterr().out
    # Most files first, ties by name; the figures after it keep their place.
    assert (
        "github.com/pallets/itsdangerous @ aaaaaaa: 2 files, 5 chunks, "
        "4 skipped (2 minified, 1 excluded_suffix, 1 too_large), 1 over the token budget"
    ) in out
    assert "minified: c.min.js" not in out, "the list is printed only when it is asked for"


def test_nothing_skipped_adds_no_breakdown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FakeEngine, "skipped", ())
    assert _index_with(tmp_path) == 0
    assert "5 chunks, 0 skipped, 1 over the token budget" in capsys.readouterr().out


def test_list_skipped_prints_the_named_reasons_under_the_summary_line_in_path_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FakeEngine, "skipped", SKIPPED)
    assert _index_with(tmp_path, "--list-skipped", "too_large,minified") == 0
    lines = capsys.readouterr().out.splitlines()
    summary = next(i for i, line in enumerate(lines) if "4 skipped" in line)
    assert lines[summary + 1 : summary + 4] == ["  too_large: big.json", "  minified: c.min.js", "  minified: d.min.js"]
    assert not any("excluded_suffix:" in line for line in lines)


def test_list_skipped_all_prints_every_skipped_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FakeEngine, "skipped", SKIPPED)
    assert _index_with(tmp_path, "--list-skipped", "all") == 0
    lines = capsys.readouterr().out.splitlines()
    summary = next(i for i, line in enumerate(lines) if "4 skipped" in line)
    assert lines[summary + 1 : summary + 5] == [
        "  excluded_suffix: a.png",
        "  too_large: big.json",
        "  minified: c.min.js",
        "  minified: d.min.js",
    ]


@pytest.mark.parametrize("value", ["too-large", "too_large,", ",minified", "", "All", "too_large minified"])
def test_a_skip_reason_the_engine_does_not_have_is_refused_and_the_known_ones_are_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    with pytest.raises(SystemExit) as stopped:
        _index_with(tmp_path, "--list-skipped", value)
    assert stopped.value.code == 2
    err = capsys.readouterr().err
    assert "unknown skip reason" in err
    assert "all" in err and "too_large" in err and "translation" in err
    assert not (tmp_path / "data" / "registry.sqlite").exists()


def test_a_skipped_path_cannot_move_the_cursor_or_reorder_the_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = ("a\x1b[2Jb.js", "c\N{RIGHT-TO-LEFT OVERRIDE}d.js", "e\nf.js", "g\x9bh.js")
    monkeypatch.setattr(FakeEngine, "skipped", tuple((path, "minified") for path in paths))
    assert _index_with(tmp_path, "--list-skipped", "minified") == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\N{RIGHT-TO-LEFT OVERRIDE}" not in out and "\x9b" not in out
    assert "  minified: a<U+001B>[2Jb.js" in out
    assert "  minified: c<U+202E>d.js" in out
    assert "  minified: e<U+000A>f.js" in out
    assert "  minified: g<U+009B>h.js" in out


def test_the_skip_reasons_are_the_names_the_walk_gives_its_skips() -> None:
    walk = Path(__file__).resolve().parents[1] / "crates" / "corpus-core" / "src" / "walk.rs"
    body = walk.read_text(encoding="utf-8").split("pub fn as_str(self)", 1)[1].split("\n    }\n", 1)[0]
    in_the_engine = re.findall(r'Self::\w+ => "([a-z0-9_]+)"', body)
    assert in_the_engine, "walk.rs no longer has the SkipReason::as_str table this test reads"
    assert sorted(cli.SKIP_REASONS) == sorted(in_the_engine)


def test_offline_index_registers_a_local_git_source_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def network_attempt(*args: object, **kwargs: object) -> None:
        pytest.fail("offline index attempted a network request")

    monkeypatch.setattr(socket.socket, "connect", network_attempt)
    monkeypatch.setattr(socket.socket, "connect_ex", network_attempt)
    monkeypatch.setattr(socket, "getaddrinfo", network_attempt)
    monkeypatch.setattr(cli, "fetch_repo_labels", network_attempt)

    source = tmp_path / "Local Repo"
    source.mkdir()
    data = tmp_path / "data"
    assert cli.main(["index", str(source), "--data-dir", str(data), "--offline"]) == 0
    engine = FakeEngine.last
    assert engine is not None
    assert engine.offline
    assert len(engine.indexed) == 1
    repo_id, path, *_ = engine.indexed[0]
    assert isinstance(repo_id, str) and repo_id.startswith("local/git/")
    assert path == str(source)
    with open_registry(data / "registry.sqlite") as conn:
        (repo,) = list_repos(conn)
    assert repo.canonical_id == repo_id
    assert repo.url == source.as_uri()
    assert repo.head_commit == "a" * 40
    assert repo.upstream_checked_at is None
    assert repo.labels_checked_at is None


@pytest.mark.parametrize(
    "labels",
    [
        RepoLabels(archived=False, pushed_at=None, owner_type="Organization", public_confirmed=True),
        RepoLabels(archived=False, pushed_at=None, owner_type="User", private=True),
        RepoLabels(archived=False, pushed_at=None),
        None,
    ],
)
def test_hosted_index_refuses_unverified_or_nonpublic_personal_repos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, labels: RepoLabels | None
) -> None:
    config = tmp_path / "slice.toml"
    config.write_text('[[repos]]\nurl = "https://github.com/fixture/demo"\ndefault_branch = "main"\n')
    monkeypatch.setattr(cli, "fetch_repo_labels", lambda *args: (labels, None))
    data = tmp_path / "data"
    assert cli.main(["index", str(config), "--data-dir", str(data), "--hosted"]) == 1
    engine = FakeEngine.last
    assert engine is not None and not engine.indexed
    with open_registry(data / "registry.sqlite") as conn:
        assert list_repos(conn) == []


@pytest.mark.parametrize(
    ("labels", "why", "removed"),
    [
        (RepoLabels(archived=False, pushed_at=None, owner_type="Organization", public_confirmed=True), None, True),
        (RepoLabels(archived=False, pushed_at=None, owner_type="User", private=True), None, True),
        (None, "offline: timed out", False),
        (RepoLabels(archived=False, pushed_at=None, public_confirmed=True), None, False),
    ],
)
def test_hosted_index_evicts_only_repos_confirmed_ineligible(
    tmp_path: Path, github: FakeGitHubLabels, labels: RepoLabels | None, why: str | None, removed: bool
) -> None:
    data = tmp_path / "data"
    _indexed(data, ITSDANGEROUS, CLICK)
    github.answer = (labels, why)

    assert _index_with(tmp_path, "--hosted") == 1
    assert _removed() == ([ITSDANGEROUS] if removed else [])
    assert _heads(data) == ({CLICK: "b" * 40} if removed else {CLICK: "b" * 40, ITSDANGEROUS: "b" * 40})
    engine = FakeEngine.last
    assert engine is not None and not engine.indexed


@pytest.mark.parametrize(
    ("status", "hosted", "removed"),
    [(404, True, True), (451, True, True), (503, True, False), (404, False, False)],
)
def test_index_handles_unavailable_github_repo_by_hosted_policy(
    tmp_path: Path, github: FakeGitHubLabels, status: int, hosted: bool, removed: bool
) -> None:
    data = tmp_path / "data"
    _indexed(data, ITSDANGEROUS, CLICK)
    github.answer = fetch_repo_labels("pallets", "itsdangerous", fetch=lambda url, headers: (status, {}, b""))

    assert _index_with(tmp_path, *(["--hosted"] if hosted else [])) == (1 if hosted else 0)
    assert _removed() == ([ITSDANGEROUS] if removed else [])
    expected = {CLICK: "b" * 40}
    if not removed:
        expected[ITSDANGEROUS] = ("b" if hosted else "a") * 40
    assert _heads(data) == expected
    engine = FakeEngine.last
    assert engine is not None
    assert [args[0] for args in engine.indexed] == ([] if hosted else [ITSDANGEROUS])


@pytest.mark.parametrize("flag", ["--prune", "--rebuild"])
@pytest.mark.parametrize("temporary", [False, True])
def test_hosted_index_evicts_confirmed_repos_even_when_bulk_removal_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str, temporary: bool
) -> None:
    data = tmp_path / "data"
    _indexed(data, ITSDANGEROUS, CLICK, ACME)
    config = _config(tmp_path)
    with config.open("a", encoding="utf-8") as file:
        file.write('\n[[repos]]\nurl = "https://github.com/pallets/click"\ndefault_branch = "main"\n')
    labels = RepoLabels(archived=False, pushed_at=None, owner_type="User", public_confirmed=True)
    private = RepoLabels(archived=False, pushed_at=None, owner_type="User", private=True)
    answers = {
        "itsdangerous": (private, None),
        "click": (None, "HTTP 401") if temporary else (labels, None),
    }
    monkeypatch.setattr(cli, "fetch_repo_labels", lambda owner, name, token: answers[name])

    assert cli.main(["index", str(config), "--data-dir", str(data), "--hosted", flag]) == (2 if temporary else 1)
    assert ITSDANGEROUS in _removed()
    assert ITSDANGEROUS not in _heads(data)
    if temporary:
        assert _heads(data) == {CLICK: "b" * 40, ACME: "b" * 40}
        engine = FakeEngine.last
        assert engine is not None and not engine.rebuilt and not engine.indexed
    else:
        assert _heads(data) == ({CLICK: "a" * 40} if flag == "--prune" else {CLICK: "a" * 40, ACME: None})


@pytest.mark.parametrize("flag", ["--prune", "--rebuild"])
def test_hosted_index_with_only_ineligible_candidates_preserves_other_repos(
    tmp_path: Path, github: FakeGitHubLabels, flag: str
) -> None:
    data = tmp_path / "data"
    _indexed(data, ITSDANGEROUS, CLICK)
    github.answer = (RepoLabels(archived=False, pushed_at=None, private=True), None)

    assert _index_with(tmp_path, "--hosted", flag) == 2
    assert _removed() == [ITSDANGEROUS]
    assert _heads(data) == {CLICK: "b" * 40}


def test_hosted_index_refuses_a_local_source_without_opening_the_engine(tmp_path: Path) -> None:
    data = tmp_path / "data"
    assert cli.main(["index", str(tmp_path), "--data-dir", str(data), "--hosted"]) == 2
    assert not data.exists()


def test_hosted_index_accepts_a_verified_public_personal_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "slice.toml"
    config.write_text('[[repos]]\nurl = "https://github.com/fixture/demo"\ndefault_branch = "main"\n')
    labels = RepoLabels(archived=False, pushed_at=None, owner_type="User", public_confirmed=True)
    monkeypatch.setattr(cli, "fetch_repo_labels", lambda *args: (labels, None))
    data = tmp_path / "data"
    assert cli.main(["index", str(config), "--data-dir", str(data), "--hosted"]) == 0
    engine = FakeEngine.last
    assert engine is not None
    assert [args[0] for args in engine.indexed] == ["github.com/fixture/demo"]

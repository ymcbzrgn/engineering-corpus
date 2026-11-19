"""Where the embedding model is looked for.

`corpus demo` keeps its index apart but downloads the model into the default data folder's `models/` (one download
shared with `corpus index`). The connect line it prints is `serve --data-dir <demo folder>`, and `corpus search` and
`corpus eval` take the same folder, so they must find that model instead of downloading it again (about 600 MB, inside
an agent's first tool call). `models_for` is the one rule: the data folder's own `models/` when it holds the model,
else the default data folder's, else the data folder's own (where the engine downloads it).
"""

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from engineering_corpus import _core, cli, server
from engineering_corpus.licence import LicenceClass
from engineering_corpus.registry import Repo, SecretScan, open_registry, set_head_commit, upsert_repo

REAL_ENGINE = _core.Engine  # the compiled class, before a test replaces the name


CACHE_NAME = "models--Teradata--granite-embedding-english-r2"  # as the downloader names it (embed.rs, MODEL_REPO)


def _holding(folder: Path) -> Path:
    """A `models/` folder as the downloader leaves it (hf-hub's cache layout) under `folder`: a snapshot with a file."""
    models = folder / "models"
    snapshot = models / CACHE_NAME / "snapshots" / ("a" * 40)
    snapshot.mkdir(parents=True)
    (snapshot / "model.onnx").write_bytes(b"onnx")
    return models


def _indexed(folder: Path) -> None:
    """One repo indexed in `folder`, as `corpus index` leaves the registry (a search refuses a folder with nothing)."""
    repo = Repo(
        canonical_id="github.com/pallets/itsdangerous",
        url="https://github.com/pallets/itsdangerous",
        owner="pallets",
        default_branch="main",
        licence_spdx="BSD-3-Clause",
        licence_class=LicenceClass.P,
        licence_source="config",
    )
    with open_registry(folder / "registry.sqlite") as conn:
        upsert_repo(conn, repo, now="2026-10-29T00:00:00+00:00")
        set_head_commit(conn, repo.canonical_id, "b" * 40, SecretScan.BETTERLEAKS)


class Recorder:
    """An engine that records the folders it was opened with and answers nothing."""

    last: ClassVar["Recorder | None"] = None

    def __init__(self, data_dir: Path, rebuild: bool = False, models_dir: Path | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.models_dir = models_dir
        Recorder.last = self

    def search(self, query: str, k: int = 8, repos: list[str] | None = None) -> list[Any]:
        return []

    deep_search = search

    def __getattr__(self, name: str) -> Any:
        """The server only wires the engine's methods up, so any other one is a function that does nothing."""
        return lambda *args, **kwargs: None


@pytest.fixture
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The default data folder (`mine`, as ENGINEERING_CORPUS_DATA names it) and a demo folder inside the temp dir."""
    mine = tmp_path / "mine"
    mine.mkdir()
    monkeypatch.setenv("ENGINEERING_CORPUS_DATA", str(mine))
    monkeypatch.setattr(Recorder, "last", None)
    monkeypatch.setattr(cli, "Engine", Recorder)
    monkeypatch.setattr(_core, "Engine", Recorder)
    return SimpleNamespace(mine=mine, demo=tmp_path / "demo", tmp=tmp_path)


def test_the_default_folders_models_are_used_when_the_data_folder_has_none_of_its_own(folders: SimpleNamespace) -> None:
    shared = _holding(folders.mine)
    assert cli.models_for(folders.demo) == shared


def test_a_data_folder_with_its_own_models_keeps_them_even_when_the_default_folder_has_some(
    folders: SimpleNamespace,
) -> None:
    _holding(folders.mine)
    own = _holding(folders.demo)
    assert cli.models_for(folders.demo) == own


def test_the_data_folders_own_models_are_where_a_download_goes_when_nobody_has_them(folders: SimpleNamespace) -> None:
    assert cli.models_for(folders.demo) == folders.demo / "models"


def test_an_empty_models_folder_holds_nothing(folders: SimpleNamespace) -> None:
    (folders.demo / "models").mkdir(parents=True)
    shared = _holding(folders.mine)
    assert cli.models_for(folders.demo) == shared
    (shared / CACHE_NAME / "snapshots" / ("a" * 40) / "model.onnx").unlink()
    assert cli.models_for(folders.demo) == folders.demo / "models"  # a snapshot with nothing in it is not the model


def test_a_stray_file_does_not_make_a_models_folder_hold_the_model(folders: SimpleNamespace) -> None:
    # Finder leaves a `.DS_Store` in any folder it has opened; it must not win over a complete model and cost 600 MB.
    shared = _holding(folders.mine)
    own = folders.demo / "models"
    own.mkdir(parents=True)
    (own / ".DS_Store").write_bytes(b"\x00")
    assert cli.models_for(folders.demo) == shared


def test_a_half_finished_download_does_not_hold_the_model(folders: SimpleNamespace) -> None:
    # hf-hub writes a file into `blobs/` as `<hash>.part` and links it into `snapshots/` only when it is whole; the demo
    # folder of a 0.1.0.dev1 install keeps such a part.
    shared = _holding(folders.mine)
    blobs = folders.demo / "models" / CACHE_NAME / "blobs"
    blobs.mkdir(parents=True)
    (blobs / ("b" * 64 + ".part")).write_bytes(b"half")
    assert cli.models_for(folders.demo) == shared
    snapshot = folders.demo / "models" / CACHE_NAME / "snapshots" / ("a" * 40)
    snapshot.mkdir(parents=True)
    (snapshot / "model.onnx").symlink_to(blobs / ("b" * 64))  # linked to a blob that is not there (yet)
    assert cli.models_for(folders.demo) == shared


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any folder")
@pytest.mark.parametrize("unreadable", ["models", "snapshot"])
def test_an_unreadable_models_folder_holds_nothing_instead_of_failing(
    folders: SimpleNamespace, unreadable: str
) -> None:
    shared = _holding(folders.mine)
    own = _holding(folders.demo)
    folder = own if unreadable == "models" else own / CACHE_NAME / "snapshots" / ("a" * 40)
    folder.chmod(0)
    try:
        assert cli.models_for(folders.demo) == shared
    finally:
        folder.chmod(0o755)


def test_the_default_folder_itself_resolves_to_its_own_models(folders: SimpleNamespace) -> None:
    shared = _holding(folders.mine)
    assert cli.models_for(folders.mine) == shared


def test_the_docker_volume_layout_finds_the_demos_model(folders: SimpleNamespace) -> None:
    # The image sets ENGINEERING_CORPUS_DATA=/data and bakes in no model: `demo --data-dir /data/demo` downloads into
    # /data/models, and `serve --data-dir /data/demo` (the connect line) and `serve --data-dir /data` both read it.
    volume = folders.tmp / "data"
    volume.mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ENGINEERING_CORPUS_DATA", str(volume))
        models = _holding(volume)
        assert cli.models_for(volume / "demo") == models
        assert cli.models_for(volume) == models


def test_search_opens_the_engine_with_the_resolved_models(folders: SimpleNamespace) -> None:
    shared = _holding(folders.mine)
    _indexed(folders.demo)
    assert cli.main(["search", "verify a signature", "--data-dir", str(folders.demo)]) == 0
    assert Recorder.last is not None and Recorder.last.data_dir == folders.demo
    assert Recorder.last.models_dir == shared


def test_search_keeps_the_models_of_a_data_folder_that_has_its_own(folders: SimpleNamespace) -> None:
    _holding(folders.mine)
    own = _holding(folders.demo)
    _indexed(folders.demo)
    assert cli.main(["search", "verify a signature", "--data-dir", str(folders.demo)]) == 0
    assert Recorder.last is not None and Recorder.last.models_dir == own


def test_eval_opens_the_engine_with_the_resolved_models(folders: SimpleNamespace) -> None:
    shared = _holding(folders.mine)
    queries = folders.tmp / "q.toml"
    queries.write_text(
        '[[queries]]\nid = "hit"\nquery = "a"\nrelevant = ["github.com/pallets/itsdangerous/src/a.py"]\n',
        encoding="utf-8",
    )
    out = folders.tmp / "report.json"
    assert cli.main(["eval", "--queries", str(queries), "--out", str(out), "--data-dir", str(folders.demo)]) == 0
    assert Recorder.last is not None and Recorder.last.models_dir == shared


def test_serve_opens_the_engine_with_the_resolved_models(
    folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = _holding(folders.mine)
    monkeypatch.setattr(server, "build_server", lambda *args, **kwargs: "the server")
    assert server.engine_server(folders.demo) == "the server"
    assert Recorder.last is not None and Recorder.last.data_dir == folders.demo
    assert Recorder.last.models_dir == shared


def test_the_real_engine_takes_the_resolved_folder_without_touching_the_network(folders: SimpleNamespace) -> None:
    # Opening an engine downloads nothing: the model is fetched when the first text is embedded, from the folder named.
    shared = _holding(folders.mine)
    engine = REAL_ENGINE(folders.demo, models_dir=cli.models_for(folders.demo))
    assert Path(engine.models_dir) == shared

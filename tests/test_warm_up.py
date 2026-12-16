"""The HTTP server warms the engine before it opens its port. The embedder loads on the first search and the no-match
line is calibrated on the first search after any write, so a server that skipped this would make its first caller wait
for the model. A readiness probe watches the port, so a server that is not warm is not ready."""

import logging
from pathlib import Path
from typing import Any

import pytest

from engineering_corpus import _core
from engineering_corpus import server as server_module
from engineering_corpus.licence import LicenceClass
from engineering_corpus.registry import Repo, SecretScan, open_registry, set_head_commit, upsert_repo

EVENTS: list[Any] = []


class FakeEngine:
    """Stands in for the compiled engine: it notes the two calls that warm it and answers anything else with None."""

    fail: Exception | None = None

    def __init__(self, data_dir: Path, models_dir: Path | None = None) -> None:
        EVENTS.append("engine built")

    def search(self, query: str, k: int, repos: list[str] | None = None) -> list[Any]:
        EVENTS.append(("search", query, k, repos))
        if FakeEngine.fail is not None:
            raise FakeEngine.fail
        return []

    def no_match_below(self) -> float:
        EVENTS.append("calibrated")
        return 0.8

    def __getattr__(self, name: str) -> Any:
        return lambda *args, **kwargs: None


def register(data_dir: Path, *, indexed: bool) -> None:
    repo = Repo(
        canonical_id="github.com/example/one",
        url="https://github.com/example/one",
        owner="example",
        default_branch="main",
        licence_spdx="MIT",
        licence_class=LicenceClass.P,
        licence_source="test",
    )
    with open_registry(data_dir / "registry.sqlite") as conn:
        upsert_repo(conn, repo)
        if indexed:
            set_head_commit(conn, repo.canonical_id, "0" * 40, SecretScan.BETTERLEAKS)


@pytest.fixture(autouse=True)
def fake_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    EVENTS.clear()
    FakeEngine.fail = None
    monkeypatch.setattr(_core, "Engine", FakeEngine)
    monkeypatch.setattr(server_module, "build_server", lambda *args, **kwargs: "the server")


def test_a_warm_engine_server_runs_one_small_search_and_calibrates_before_it_returns(tmp_path: Path) -> None:
    register(tmp_path, indexed=True)
    assert server_module.engine_server(tmp_path, warm_up=True) == "the server"
    assert EVENTS == ["engine built", ("search", "warm up", 1, None), "calibrated"]


def test_warm_up_logs_cold_first_search_duration(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    register(tmp_path, indexed=True)
    with caplog.at_level(logging.INFO, logger="engineering_corpus.server"):
        assert server_module.engine_server(tmp_path, warm_up=True) == "the server"
    assert "cold first search (warm-up) took " in caplog.text


def test_a_cold_engine_server_does_neither(tmp_path: Path) -> None:
    register(tmp_path, indexed=True)
    server_module.engine_server(tmp_path)
    assert EVENTS == ["engine built"]


@pytest.mark.parametrize("indexed", [None, False])
def test_nothing_is_warmed_when_nothing_is_indexed_so_no_model_is_downloaded_for_it(
    tmp_path: Path, indexed: bool | None
) -> None:
    # The engine loads the embedding model, downloading it when it is missing, before it looks at the index.
    if indexed is not None:
        register(tmp_path, indexed=indexed)  # registered, never indexed
    assert server_module.engine_server(tmp_path, warm_up=True) == "the server"
    assert EVENTS == ["engine built"]


def test_a_registry_that_cannot_be_read_is_logged_and_the_server_still_starts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "registry.sqlite").write_bytes(b"not a database" * 100)
    with caplog.at_level(logging.WARNING):
        assert server_module.engine_server(tmp_path, warm_up=True) == "the server"
    assert "warm-up failed" in caplog.text and "registry.sqlite" in caplog.text
    assert EVENTS == ["engine built"]


def test_a_failed_warm_up_is_logged_with_its_reason_and_the_server_still_starts(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    register(tmp_path, indexed=True)
    FakeEngine.fail = RuntimeError("the embedding model is missing: run `corpus index` once")
    with caplog.at_level(logging.WARNING):
        assert server_module.engine_server(tmp_path, warm_up=True) == "the server"
    assert "warm-up failed" in caplog.text
    assert "the embedding model is missing" in caplog.text
    assert "calibrated" not in EVENTS  # one failure ends the warm-up: the next real call will say it again


def test_http_serves_warm_and_stdio_does_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    seen: list[tuple[str, Any]] = []

    class Built:
        def run(self) -> None:
            seen.append(("stdio run", None))

    def engine_server(data_dir: Path, **options: Any) -> Built:
        seen.append(("engine_server", options["warm_up"]))
        return Built()

    monkeypatch.setattr(server_module, "engine_server", engine_server)
    monkeypatch.setattr(server_module, "build_chatgpt_server", lambda built: built)
    monkeypatch.setattr(server_module, "http_app", lambda *args, **kwargs: "the app")
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: seen.append(("port opened", app)))
    server_module.serve(tmp_path)
    server_module.serve(tmp_path, http=True)
    assert seen == [
        ("engine_server", False),
        ("stdio run", None),
        ("engine_server", True),
        ("port opened", "the app"),
    ]


def test_the_architecture_page_and_the_changelog_say_the_http_server_warms_before_it_opens_its_port() -> None:
    root = Path(__file__).resolve().parent.parent
    architecture = " ".join((root / "ARCHITECTURE.md").read_text(encoding="utf-8").split())
    unreleased = (
        (root / "CHANGELOG.md").read_text(encoding="utf-8").split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
    )
    for page in (architecture, " ".join(unreleased.split())):
        assert "before it opens its port" in page and "no-match line" in page

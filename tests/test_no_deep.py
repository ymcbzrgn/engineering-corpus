"""`corpus serve --no-deep`: a server that never loads the 1.4 GB reranker or spends about ten seconds of every core on
one search. `deep=true` is then a tool error that says so, and a plain search is unchanged."""

from pathlib import Path
from typing import Any

import pytest

from engineering_corpus import cli
from engineering_corpus import server as server_module


def test_the_cli_serves_with_deep_search_unless_told_not_to(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(server_module, "serve", lambda data_dir, **options: calls.append(options))
    assert cli.main(["serve", "--data-dir", str(tmp_path)]) == 0
    assert cli.main(["serve", "--no-deep", "--data-dir", str(tmp_path)]) == 0
    assert [options["deep"] for options in calls] == [True, False]


def test_serve_hands_the_choice_to_the_engine_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def built(data_dir: Path, **options: Any) -> Any:
        seen.append(options)
        raise SystemExit  # the server is not run: only what it was given matters

    monkeypatch.setattr(server_module, "engine_server", built)
    for deep in (True, False):
        with pytest.raises(SystemExit):
            server_module.serve(tmp_path, deep=deep)
    assert [options["deep"] for options in seen] == [True, False]


def test_engine_server_wires_no_deep_search_when_told_not_to(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def build(*args: object, **kwargs: Any) -> str:
        seen.append(kwargs)
        return "the server"

    monkeypatch.setattr(server_module, "build_server", build)
    server_module.engine_server(tmp_path)
    server_module.engine_server(tmp_path, deep=False)
    assert callable(seen[0]["deep_search"])
    assert seen[1]["deep_search"] is None


def test_the_changelog_says_what_no_deep_does() -> None:
    root = Path(__file__).resolve().parent.parent
    unreleased = (
        (root / "CHANGELOG.md").read_text(encoding="utf-8").split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
    )
    text = " ".join(unreleased.split())
    assert "`corpus serve --no-deep`" in text and "never loaded" in text

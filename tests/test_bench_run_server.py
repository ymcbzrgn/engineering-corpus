"""Which Python runs the server the benchmark asks: this one, or the one of an installed wheel."""

import sys
from pathlib import Path

import pytest

from engineering_corpus.bench.run import SERVER_PYTHON_ENV, server_parameters

ARGS = ["-m", "engineering_corpus.cli", "serve", "--data-dir", "data"]


def test_the_server_runs_under_this_python_unless_the_environment_names_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(SERVER_PYTHON_ENV, raising=False)
    parameters = server_parameters(Path("data"))
    assert parameters.command == sys.executable and parameters.args == ARGS


def test_the_server_runs_under_the_python_the_environment_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    wheel_python = tmp_path / "python"
    wheel_python.write_text("", encoding="utf-8")
    monkeypatch.setenv(SERVER_PYTHON_ENV, str(wheel_python))
    parameters = server_parameters(Path("data"))
    assert parameters.command == str(wheel_python) and parameters.args == ARGS


def test_a_server_python_that_does_not_exist_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(SERVER_PYTHON_ENV, str(tmp_path / "missing"))
    with pytest.raises(ValueError, match=SERVER_PYTHON_ENV):
        server_parameters(Path("data"))

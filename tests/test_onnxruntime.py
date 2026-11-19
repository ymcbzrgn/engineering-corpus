"""The engine loads ONNX Runtime at run time from the `onnxruntime` wheel: finding that library."""

import os
from pathlib import Path

import pytest

from engineering_corpus import _onnxruntime


def package(tmp_path: Path, *names: str) -> Path:
    capi = tmp_path / "onnxruntime" / "capi"
    capi.mkdir(parents=True)
    for name in names:
        (capi / name).write_bytes(b"")
    return capi.parent


@pytest.mark.parametrize(
    "name",
    ["libonnxruntime.so.1.31.1", "libonnxruntime.so", "libonnxruntime.1.31.1.dylib", "onnxruntime.dll"],
)
def test_finds_the_library_under_each_platform_name(tmp_path: Path, name: str) -> None:
    found = _onnxruntime.library(package(tmp_path, name, "onnxruntime_pybind11_state.so"))
    assert found is not None
    assert found.name == name


def test_ignores_provider_libraries_and_the_python_bindings(tmp_path: Path) -> None:
    root = package(tmp_path, "libonnxruntime_providers_shared.so", "onnxruntime_pybind11_state.pyd", "notes.txt")
    assert _onnxruntime.library(root) is None


def test_finds_nothing_without_the_capi_folder(tmp_path: Path) -> None:
    (tmp_path / "onnxruntime").mkdir()
    assert _onnxruntime.library(tmp_path / "onnxruntime") is None


def test_finds_the_installed_package_without_importing_it() -> None:
    found = _onnxruntime.library()
    assert found is not None
    assert found.is_file()
    assert found.parent.name == "capi"


def test_a_path_already_set_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ORT_DYLIB_PATH", "/opt/onnxruntime/libonnxruntime.so")
    monkeypatch.setattr(_onnxruntime, "library", lambda: tmp_path / "other.so")
    _onnxruntime.configure()
    assert os.environ["ORT_DYLIB_PATH"] == "/opt/onnxruntime/libonnxruntime.so"


def test_points_the_engine_at_the_installed_library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ORT_DYLIB_PATH", raising=False)
    monkeypatch.setattr(_onnxruntime, "library", lambda: tmp_path / "libonnxruntime.so.1.31.1")
    _onnxruntime.configure()
    assert os.environ["ORT_DYLIB_PATH"] == str(tmp_path / "libonnxruntime.so.1.31.1")


def test_leaves_the_variable_unset_when_nothing_is_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORT_DYLIB_PATH", raising=False)
    monkeypatch.setattr(_onnxruntime, "library", lambda: None)
    _onnxruntime.configure()
    assert "ORT_DYLIB_PATH" not in os.environ


def test_the_package_sets_the_path_when_it_is_imported() -> None:
    assert os.environ.get("ORT_DYLIB_PATH")

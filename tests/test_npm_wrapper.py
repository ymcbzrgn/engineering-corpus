"""The npm wrapper: `npx engineering-corpus` runs `uvx engineering-corpus@<same version>` with the caller's
arguments, and only the child's bytes reach stdout, since the command is an MCP stdio server. The tests run the real
script under Node with a stand-in `uvx` first on PATH."""

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

import engineering_corpus

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "npm" / "package.json"
SCRIPT = ROOT / "npm" / "bin" / "engineering-corpus.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")


def _uvx(folder: Path, body: str) -> Path:
    """A stand-in `uvx` that records its arguments in `args.txt` beside it, then runs `body`."""
    uvx = folder / "uvx"
    uvx.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{folder}/args.txt"\n{body}\n', encoding="utf-8")
    uvx.chmod(uvx.stat().st_mode | stat.S_IEXEC)
    return uvx


def _run(folder: Path, *args: str, stdin: bytes = b"", path: str | None = None) -> subprocess.CompletedProcess[bytes]:
    assert NODE is not None
    env = {**os.environ, "PATH": path if path is not None else f"{folder}{os.pathsep}{os.environ['PATH']}"}
    # The arguments are paths and flags this file wrote.
    return subprocess.run([NODE, str(SCRIPT), *args], input=stdin, capture_output=True, env=env, check=False)  # noqa: S603


def test_the_arguments_go_to_uvx_after_the_package_pinned_to_its_own_version(tmp_path: Path) -> None:
    _uvx(tmp_path, "exit 0")
    result = _run(tmp_path, "serve", "--data-dir", "some folder")
    assert result.returncode == 0
    version = json.loads(PACKAGE.read_text(encoding="utf-8"))["version"]
    assert (tmp_path / "args.txt").read_text(encoding="utf-8").splitlines() == [
        f"engineering-corpus@{version}",
        "serve",
        "--data-dir",
        "some folder",
    ]


def test_the_package_is_the_engine_version_and_the_registry_entrys(tmp_path: Path) -> None:
    # A release bumps one version, and the three places that name it cannot disagree.
    package = json.loads(PACKAGE.read_text(encoding="utf-8"))
    entry = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    assert package["version"] == engineering_corpus.__version__ == entry["version"]


def test_stdin_and_stdout_pass_through_untouched(tmp_path: Path) -> None:
    _uvx(tmp_path, "cat")
    message = b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
    result = _run(tmp_path, "serve", stdin=message)
    assert result.stdout == message
    assert result.stderr == b""


def test_the_childs_exit_code_is_the_wrappers(tmp_path: Path) -> None:
    _uvx(tmp_path, "echo 'broken index' >&2\nexit 3")
    result = _run(tmp_path, "serve")
    assert result.returncode == 3
    assert b"broken index" in result.stderr


def test_a_missing_uvx_says_what_to_install_and_prints_nothing_on_stdout(tmp_path: Path) -> None:
    # Node is started by absolute path, so its PATH can be an empty directory.
    result = _run(tmp_path, "serve", path=str(tmp_path))
    assert result.returncode == 127
    assert result.stdout == b""
    assert b"uv" in result.stderr and b"https://docs.astral.sh/uv/" in result.stderr


def test_the_package_ships_only_the_script_and_asks_for_nothing_at_run_time() -> None:
    package = json.loads(PACKAGE.read_text(encoding="utf-8"))
    assert package["name"] == "engineering-corpus"
    assert package["bin"] == {"engineering-corpus": "bin/engineering-corpus.js"}
    assert (PACKAGE.parent / package["bin"]["engineering-corpus"]).is_file()
    assert package["license"] == "MIT"
    assert "dependencies" not in package and "scripts" not in package
    assert set(package["files"]) <= {"bin", "README.md", "LICENSE"}
    assert "https://github.com/ymcbzrgn/engineering-corpus" in package["repository"]["url"]
    assert SCRIPT.read_text(encoding="utf-8").startswith("#!/usr/bin/env node\n")

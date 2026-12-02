"""Exercise the native Git and model paths with outbound system calls traced on Linux."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def offline_native_command(tmp_path: Path) -> tuple[list[str], list[str], str]:
    """Start the native offline engine against a Git folder and local tokenizer."""

    source = tmp_path / "Repo with spaces"
    source.mkdir()
    (source / "README.md").write_text("# Committed snapshot\n")
    commands = (
        ["init", "-q"],
        ["add", "README.md"],
        [
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "first",
        ],
        ["remote", "add", "origin", "https://offline.invalid/repo.git"],
    )
    git = shutil.which("git")
    assert git is not None
    for args in commands:
        subprocess.run([git, *args], cwd=source, check=True)  # noqa: S603
    pinned = subprocess.run([git, "rev-parse", "HEAD"], cwd=source, check=True, capture_output=True, text=True)  # noqa: S603
    (source / "README.md").write_text("# Uncommitted\n")

    model = tmp_path / "models"
    model.mkdir()
    (model / "tokenizer.json").write_text(
        json.dumps(
            {
                "version": "1.0",
                "truncation": None,
                "padding": None,
                "added_tokens": [],
                "normalizer": None,
                "pre_tokenizer": {"type": "Whitespace"},
                "post_processor": None,
                "decoder": None,
                "model": {"type": "WordLevel", "vocab": {"[UNK]": 0}, "unk_token": "[UNK]"},
            }
        )
    )

    script = r"""
import sys
from engineering_corpus._core import Engine

source, data, model = sys.argv[1:]
engine = Engine(data, models_dir=model, offline=True)
rows = engine.export_missing_chunks("local/git/test", source, "HEAD", scan_secrets=False)
assert len(rows) == 1 and "# Committed snapshot" in rows[0][1], rows
assert "Uncommitted" not in rows[0][1]
try:
    engine.embedder_backend()
except RuntimeError as exc:
    assert "missing model artifact" in str(exc) and "model-fp32.onnx" in str(exc), str(exc)
else:
    raise AssertionError("the model should be missing")
"""
    data = tmp_path / "data"
    command = [sys.executable, "-c", script, str(source), str(data), str(model)]
    snapshot = data / "repos" / "local" / "git" / "test.git"
    return command, [git, "--git-dir", str(snapshot), "rev-parse", "HEAD"], pinned.stdout


def test_native_offline_uses_local_git_and_models(offline_native_command: tuple[list[str], list[str], str]) -> None:
    command, inspect_head, pinned = offline_native_command
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)  # noqa: S603
    assert result.returncode == 0, result.stderr
    snap_head = subprocess.run(inspect_head, check=True, capture_output=True, text=True)  # noqa: S603
    assert snap_head.stdout == pinned


@pytest.fixture
def strace_path() -> str:
    if not sys.platform.startswith("linux"):
        pytest.skip("native network syscall tracing requires Linux")
    strace = shutil.which("strace")
    if strace is None:
        pytest.skip("native network syscall tracing requires strace")
    return strace


def test_native_offline_never_attempts_network(
    strace_path: str,
    offline_native_command: tuple[list[str], list[str], str],
    tmp_path: Path,
) -> None:
    command, _, _ = offline_native_command
    trace = tmp_path / "network.trace"
    traced = [strace_path, "-f", "-qq", "-e", "trace=network", "-o", str(trace), *command]
    result = subprocess.run(traced, capture_output=True, text=True, timeout=30, check=False)  # noqa: S603
    blocked = re.search(
        r"^strace: .*ptrace.*(?:Operation not permitted|Permission denied|Function not implemented)",
        result.stderr,
        re.I | re.M,
    )
    if result.returncode != 0 and blocked:
        pytest.skip("native network syscall tracing is blocked by the runner's ptrace policy")
    assert result.returncode == 0, result.stderr
    network = trace.read_text()
    assert not re.search(r"\b(?:socket|connect|sendto|sendmsg|sendmmsg)\(.*\bAF_INET6?\b", network), network

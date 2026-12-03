"""Exercise the node-side shard sync without a network or a GPU."""

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

TRANSFER = Path(__file__).resolve().parents[1] / "scripts/gpu-node-transfer.sh"
SHARD = "shard-0000.ecvec"
TEMP_SHARD = "shard-0001.ecvec.tmp"
PAYLOAD = b"ECVEC01\0finished shard"
SHA = hashlib.sha256(PAYLOAD).hexdigest()
FAKE_COMMAND = """#!/usr/bin/env python3
import json, os, shutil, subprocess, sys
from pathlib import Path
root = Path(os.environ["SYNC_TEST_ROOT"])
kind = Path(sys.argv[0]).name
args = sys.argv[1:]
with (root / "calls").open("a") as log:
    print(json.dumps([kind, *args]), file=log)
if kind == "ssh":
    if "-M" in args or "-O" in args:
        sys.exit(0)
    if os.environ["SYNC_TEST_MODE"] == "sync":
        assert any(arg.startswith("ControlPath=") for arg in args), args
        assert "ProxyCommand=false" in args, args
    sys.exit(subprocess.run(["bash", "-c", args[-1]], check=False).returncode)
if kind == "sleep":
    if args[-1] == "1":
        (root / "remote" / ".READY").touch()
    sys.exit(0)
if kind == "rsync":
    rsh = args[args.index("-e") + 1]
    if os.environ["SYNC_TEST_MODE"] == "sync":
        assert "ControlPath=" in rsh and "ProxyCommand=false" in rsh, rsh
    source = Path(args[-2].split(":", 1)[1])
    dest = Path(args[-1])
    flag = root / "corrupt-transfer"
    if source.is_dir():
        import fnmatch
        includes = [arg.split("=", 1)[1] for arg in args if arg.startswith("--include=")]
        for candidate in source.iterdir():
            if any(fnmatch.fnmatch(candidate.name, pattern) for pattern in includes):
                shutil.copyfile(candidate, dest / candidate.name)
        sys.exit(0)
else:
    assert kind == "cp"
    source = Path(args[-2])
    dest = Path(args[-1])
    flag = root / "corrupt-mirror"
if flag.exists() and source.name == "shard-0000.ecvec":
    flag.unlink()
    dest.write_bytes(b"corrupt")
else:
    shutil.copyfile(source, dest)
"""


@pytest.fixture
def transfer(tmp_path: Path):
    for directory in ("remote", "bin", "tmp"):
        (tmp_path / directory).mkdir()
    fake = tmp_path / "bin" / "fake"
    fake.write_text(FAKE_COMMAND)
    fake.chmod(0o700)
    for command in ("ssh", "rsync", "sleep", "cp"):
        (tmp_path / "bin" / command).symlink_to(fake)
    remote = tmp_path / "remote"
    (remote / SHARD).write_bytes(PAYLOAD)
    (remote / TEMP_SHARD).write_bytes(b"unfinished")
    manifest = remote / "manifest.json"
    manifest.write_text(json.dumps({"shards": ["shard-0000.jsonl"]}))
    manifest_sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    (remote / "SHA256SUMS").write_text(f"{manifest_sha}  manifest.json\n{SHA}  {SHARD}\n")

    def run(*extra: str, mode: str = "sync") -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "TMPDIR": str(tmp_path / "tmp"),
            "SYNC_TEST_ROOT": str(tmp_path),
            "SYNC_TEST_MODE": mode,
        }
        return subprocess.run(  # noqa: S603
            [
                "/bin/bash",
                str(TRANSFER),
                mode,
                "--host",
                "fixture",
                "--port",
                "22",
                "--remote-dir",
                str(remote),
                "--out-dir",
                str(tmp_path / "out"),
                *(("--mirror-dir", str(tmp_path / "mirror"), "--poll-seconds", "1") if mode == "sync" else ()),
                *extra,
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )

    return run


def _calls(root: Path) -> list[list[str]]:
    return [json.loads(line) for line in (root / "calls").read_text().splitlines()]


def _downloads(root: Path) -> list[str]:
    return [Path(call[-2].split(":", 1)[1]).name for call in _calls(root) if call[0] == "rsync"]


def test_sync_retries_corrupt_shard_and_ignores_partial(tmp_path: Path, transfer) -> None:
    (tmp_path / "corrupt-transfer").touch()
    result = transfer()
    assert result.returncode == 0, result.stdout + result.stderr
    assert _downloads(tmp_path) == [SHARD, SHARD, "manifest.json", "SHA256SUMS"]
    assert sum("-M" in call for call in _calls(tmp_path) if call[0] == "ssh") == 1
    for directory in ("out", "mirror"):
        assert (tmp_path / directory / SHARD).read_bytes() == PAYLOAD
        assert not (tmp_path / directory / TEMP_SHARD).exists()
    assert (tmp_path / "out" / "SYNCED.sha256").read_text() == f"{SHA}  {SHARD}\n"
    assert (tmp_path / "remote" / ".PULLED").is_file()


def test_sync_checks_mirror_and_does_not_redownload_on_restart(tmp_path: Path, transfer) -> None:
    (tmp_path / "corrupt-mirror").touch()
    result = transfer("--no-signal-pulled")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _downloads(tmp_path).count(SHARD) == 1
    mirror = tmp_path / "mirror" / SHARD
    assert mirror.read_bytes() == PAYLOAD
    # On restart, repair the mirror using the verified primary.
    mirror.write_bytes(b"damaged later")
    (tmp_path / "calls").unlink()
    result = transfer()
    assert result.returncode == 0, result.stdout + result.stderr
    assert _downloads(tmp_path) == ["manifest.json", "SHA256SUMS"]
    assert mirror.read_bytes() == PAYLOAD
    assert (tmp_path / "out" / "SYNCED.sha256").read_text() == f"{SHA}  {SHARD}\n"
    assert any(call[0] == "sleep" and int(call[-1]) > 1 for call in _calls(tmp_path))
    assert (tmp_path / "remote" / ".PULLED").is_file()


def test_sync_checks_complete_manifest_before_pulled(tmp_path: Path, transfer) -> None:
    remote = tmp_path / "remote"
    checksums = remote / "SHA256SUMS"
    checksums.write_text(checksums.read_text().splitlines()[0] + "\n")
    result = transfer()
    assert result.returncode != 0
    assert "SHA256SUMS does not match manifest.json" in result.stderr
    assert not (remote / ".PULLED").exists()


def test_pull_still_verifies_and_signals(tmp_path: Path, transfer) -> None:
    result = transfer(mode="pull")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "out" / SHARD).read_bytes() == PAYLOAD
    assert not (tmp_path / "out" / TEMP_SHARD).exists()
    assert (tmp_path / "remote" / ".PULLED").is_file()

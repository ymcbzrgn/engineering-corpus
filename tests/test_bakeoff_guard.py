"""bakeoff/guard.sh runs a command under a memory and disk limit. It writes the command's exit line to its `.mem` file
and exits with the command's own exit code, so a script or a person that runs it can read `$?` instead of parsing the
file, and `guard.sh ... && next` runs `next` only when the command succeeded. The command is a tree: the memory limit
counts every descendant, and a kill takes the whole tree (its process group and every descendant, also one that
started a session of its own)."""

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

BASH = shutil.which("bash") or "/bin/bash"
GUARD = Path(__file__).resolve().parent.parent / "bakeoff" / "guard.sh"
# SIGKILL's status as a shell reports it: the guard kills a command that passes its limit, and exits with that status.
KILLED = 137
# A command that stays alive long enough for the guard's first look at it, and holds a few MB, so a limit of 0 MB is
# passed at once.
SLEEPER = (sys.executable, "-c", "import time; time.sleep(60)")


def run_guard(tmp_path: Path, limit_mb: int, *command: str, env: dict[str, str] | None = None):
    """The guard's result, the lines of its `.mem` file and the text of its `.log` file."""
    done = subprocess.run(  # noqa: S603  (the arguments are literals and temporary paths)
        [BASH, str(GUARD), str(limit_mb), str(tmp_path / "run"), *command],
        cwd=tmp_path,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    mem = (tmp_path / "run.mem").read_text(encoding="utf-8").splitlines()
    return done, mem, (tmp_path / "run.log").read_text(encoding="utf-8")


def test_a_command_that_succeeds_makes_the_guard_exit_zero(tmp_path: Path):
    done, mem, log = run_guard(tmp_path, 4096, "sh", "-c", "echo hello")
    assert done.returncode == 0
    assert log == "hello\n"
    assert mem[-1].startswith("exit: 0 (pid ")


def test_the_commands_own_exit_code_is_the_guards(tmp_path: Path):
    done, mem, _ = run_guard(tmp_path, 4096, "sh", "-c", "exit 7")
    assert done.returncode == 7
    assert mem[-1].startswith("exit: 7 (pid ")


def test_a_chain_after_the_guard_runs_only_when_the_command_succeeded(tmp_path: Path):
    chain = f'bash {GUARD} 4096 {tmp_path / "run"} sh -c "exit 3" && echo next'
    done = subprocess.run([BASH, "-c", chain], cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False)  # noqa: S603
    assert done.returncode == 3
    assert "next" not in done.stdout


def test_a_command_over_the_memory_limit_is_killed_and_the_guard_exits_with_the_kill(tmp_path: Path):
    done, mem, _ = run_guard(tmp_path, 0, *SLEEPER)
    assert done.returncode == KILLED
    assert any(line.startswith("GUARD: killed pid ") and "footprint" in line for line in mem)
    assert mem[-1].startswith(f"exit: {KILLED} (pid ")


def test_a_command_on_a_disk_below_the_floor_is_killed_and_the_guard_exits_with_the_kill(tmp_path: Path):
    # No disk has this much free, so the first look at the disk finds it below the floor.
    done, mem, _ = run_guard(tmp_path, 100_000, *SLEEPER, env={"GUARD_MIN_FREE_MB": str(2**40)})
    assert done.returncode == KILLED
    assert any(line.startswith("GUARD: killed pid ") and "free disk" in line for line in mem)
    assert mem[-1].startswith(f"exit: {KILLED} (pid ")


# ---------------------------------------------------------------- the whole process group (2026-11-26)
# `cargo test` is a tree: cargo starts rustc and the linker, which are what fill a disk. A guard that signals only the
# command it started leaves the children writing, so the command runs in its own process group and a limit takes the
# whole group: TERM first, KILL after a short grace for what ignored it.

# A command that starts a grandchild in the background, writes its pid to the file named by its first argument, and
# then stays alive. `ignore_term` makes the grandchild ignore SIGTERM, as a stuck linker might.
TREE = """
import subprocess, sys, time
quiet = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(300)"
plain = "import time; time.sleep(300)"
grandchild = subprocess.Popen(
    [sys.executable, "-c", quiet if sys.argv[2] == "ignore" else plain], start_new_session=sys.argv[2] == "session"
)
open(sys.argv[1], "w").write(str(grandchild.pid))
if len(sys.argv) > 3:
    # Only now does the test's fake disk report no space, or the memory grow: the grandchild is already there.
    open(sys.argv[3], "w").write("go")
    junk = b"x" * (400 * 2**20) if len(sys.argv) > 4 else b""
time.sleep(300)
"""


def tree(tmp_path: Path, *extra: str, term: str = "default") -> tuple[str, ...]:
    return (sys.executable, "-c", TREE, str(tmp_path / "grandchild.pid"), term, *extra)


def pid_of_grandchild(tmp_path: Path) -> int:
    return int((tmp_path / "grandchild.pid").read_text())


def gone(pid: int, seconds: float = 30.0) -> bool:
    """True once no process has this pid (an orphan is reaped by init within moments). The budget is long: on a busy
    machine the guard has needed many seconds for what it does in two."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def fake_df(tmp_path: Path, marker: Path) -> dict[str, str]:
    """A `df` that reports plenty of space until `marker` exists and none after: the disk 'fills' at a moment the test
    chooses, so the guard cannot stop the command before its grandchild exists."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    fake = bin_dir / "df"
    fake.write_text(
        "#!/bin/sh\n"
        "echo 'Filesystem 1048576-blocks Used Available Capacity Mounted on'\n"
        f'if [ -e "{marker}" ]; then echo "/dev/fake 100 100 0 100% /"; '
        'else echo "/dev/fake 999999 1 999998 1% /"; fi\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GUARD_MIN_FREE_MB": "1000"}


def test_the_command_runs_in_its_own_process_group(tmp_path: Path):
    code = "import os, sys; open(sys.argv[1], 'w').write(f'{os.getpid()} {os.getpgid(0)} {os.getppid()}')"
    done, _, _ = run_guard(tmp_path, 4096, sys.executable, "-c", code, str(tmp_path / "ids"))
    pid, group, _ = (int(part) for part in (tmp_path / "ids").read_text().split())
    assert done.returncode == 0
    assert group == pid  # a group of its own, led by the command
    assert group != os.getpgid(0)


def test_a_grandchild_dies_with_the_command_when_the_memory_limit_kills_it(tmp_path: Path):
    # The command writes the grandchild's pid first and only then grows past the limit.
    done, mem, _ = run_guard(tmp_path, 150, *tree(tmp_path, str(tmp_path / "go"), "grow"))
    assert done.returncode == KILLED and any("footprint" in line for line in mem)
    assert any(line.startswith("GUARD: signalled the process group ") for line in mem)
    assert gone(pid_of_grandchild(tmp_path))


def test_a_grandchild_dies_with_the_command_when_the_disk_floor_kills_it(tmp_path: Path):
    marker = tmp_path / "go"
    done, mem, _ = run_guard(tmp_path, 100_000, *tree(tmp_path, str(marker)), env=fake_df(tmp_path, marker))
    assert done.returncode == KILLED and any("free disk" in line for line in mem)
    assert gone(pid_of_grandchild(tmp_path))


def test_a_grandchild_that_ignores_term_is_killed_after_the_grace(tmp_path: Path):
    marker = tmp_path / "go"
    env = {**fake_df(tmp_path, marker), "GUARD_GRACE_SECONDS": "1"}
    started = time.monotonic()
    done, mem, _ = run_guard(tmp_path, 100_000, *tree(tmp_path, str(marker), term="ignore"), env=env)
    assert done.returncode == KILLED and time.monotonic() - started < 30
    assert gone(pid_of_grandchild(tmp_path))
    assert any("KILL after 1 s" in line and "still alive after TERM" in line for line in mem)


def test_a_grandchild_that_obeys_term_is_not_waited_for_the_whole_grace(tmp_path: Path):
    marker = tmp_path / "go"
    env = {**fake_df(tmp_path, marker), "GUARD_GRACE_SECONDS": "60"}
    started = time.monotonic()
    done, mem, _ = run_guard(tmp_path, 100_000, *tree(tmp_path, str(marker)), env=env)
    assert done.returncode == KILLED and time.monotonic() - started < 30
    assert not any("still alive after TERM" in line for line in mem)
    assert gone(pid_of_grandchild(tmp_path))


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_to_the_guard_takes_the_command_and_its_grandchild_with_it(tmp_path: Path, sent: signal.Signals):
    guard = subprocess.Popen(  # noqa: S603  (literals and temporary paths)
        [BASH, str(GUARD), "4096", str(tmp_path / "run"), *tree(tmp_path)],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not (tmp_path / "grandchild.pid").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        grandchild = pid_of_grandchild(tmp_path)
        guard.send_signal(sent)
        # bash runs a trap only when its foreground command ends, and the guard's poll loop starts ps, top, df and date
        # each round: on a loaded machine (the 0.1.1 rehearsal's full run, 131 s) the stop took longer than 30 s.
        assert guard.wait(timeout=120) == 128 + sent
    finally:
        if guard.poll() is None:
            guard.kill()
    assert gone(grandchild)
    assert any(
        line.startswith(f"GUARD: stopped by {sent.name}") for line in (tmp_path / "run.mem").read_text().splitlines()
    )


def test_a_command_that_does_not_exist_exits_127_with_the_reason_in_its_log(tmp_path: Path):
    done, mem, log = run_guard(tmp_path, 4096, "no-such-command-for-the-guard")
    assert done.returncode == 127
    assert "no-such-command-for-the-guard" in log
    assert mem[-1].startswith("exit: 127 (pid ")


def test_a_descendant_in_a_session_of_its_own_dies_with_the_command(tmp_path: Path):
    # The MCP client starts a stdio server with start_new_session, so the server is in no group of the command's.
    marker = tmp_path / "go"
    done, mem, _ = run_guard(
        tmp_path, 100_000, *tree(tmp_path, str(marker), term="session"), env=fake_df(tmp_path, marker)
    )
    assert done.returncode == KILLED and any("free disk" in line for line in mem)
    assert gone(pid_of_grandchild(tmp_path))


# ---------------------------------------------------------------- the memory of the whole tree

# A light command that starts a child holding about 400 MB: the memory is in the child, as `corpus serve`'s is in the
# child of the benchmark runner. The child touches every page of it again and again: an idle child's pages are the
# first the machine compresses or swaps when it is short of memory (a loaded machine, a cargo build beside it), and
# the guard reads the resident size, so a child that went quiet could slip under the limit and the full suite saw exit
# 0 instead of 137 (2026-11-26, load average 8 to 11). The command ends by itself after 60 seconds, far later than the
# guard needs, so a guard that does not look at the child lets it finish (exit 0) instead of killing it (137).
LIMIT_MB = 100
HOLDER = """
import subprocess, sys, time
CHILD = '''
import time
junk = bytearray(400 * 2**20)
while True:
    for page in range(0, len(junk), 4096):
        junk[page] = 1
    time.sleep(0.2)
'''
child = subprocess.Popen([sys.executable, "-c", CHILD], start_new_session=sys.argv[2] == "session")
open(sys.argv[1], "w").write(str(child.pid))
time.sleep(60)
"""


def test_the_memory_limit_counts_the_commands_children_in_the_group_or_out_of_it(tmp_path: Path):
    for mode in ("group", "session"):
        work = tmp_path / mode
        work.mkdir()
        pids = work / "child.pid"
        try:
            done, mem, _ = run_guard(work, LIMIT_MB, sys.executable, "-c", HOLDER, str(pids), mode)
            assert done.returncode == KILLED, mode
            killed = [line for line in mem if line.startswith("GUARD: killed pid ")]
            assert killed and "footprint" in killed[0], mode
            # The sum is what passed the limit: the command alone is a few MB.
            assert int(killed[0].split("rss=")[1].split("MB")[0]) > LIMIT_MB, mode
            assert gone(int(pids.read_text())), mode
        finally:
            if pids.exists():
                with contextlib.suppress(ProcessLookupError):
                    os.kill(int(pids.read_text()), signal.SIGKILL)

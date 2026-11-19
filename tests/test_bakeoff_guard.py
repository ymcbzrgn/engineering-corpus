"""bakeoff/guard.sh runs a command under a memory and disk limit. It writes the command's exit line to its `.mem` file
and exits with the command's own exit code, so a script or a person that runs it can read `$?` instead of parsing the
file, and `guard.sh ... && next` runs `next` only when the command succeeded."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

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

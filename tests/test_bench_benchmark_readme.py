"""`eval/benchmark/README.md` tells outsiders how to rerun the benchmark, so every command it
shows must still be one the code accepts: a renamed flag, a dropped subcommand or a forgotten required flag fails here,
not on a stranger's machine. The commands are read out of the README's code blocks and checked against each command's
own `--help`."""

import re
import shlex
from collections.abc import Callable, Sequence
from itertools import pairwise
from pathlib import Path

import pytest

from engineering_corpus import cli
from engineering_corpus.bench import (
    drift,
    frozen,
    held_out_frozen,
    held_out_judges,
    public,
    report,
    rerun,
    track_b,
    validity,
)

README = Path(__file__).resolve().parents[1] / "eval" / "benchmark" / "README.md"
MODULES: dict[str, Callable[[Sequence[str]], int]] = {
    "frozen": frozen.main,
    "held_out_frozen": held_out_frozen.main,
    "held_out_judges": held_out_judges.main,
    "rerun": rerun.main,
    "track_b": track_b.main,
    "report": report.main,
    "drift": drift.main,
    "validity": validity.main,
}
_MODULE = re.compile(r"python -m engineering_corpus\.bench\.(\w+)")


def commands(text: str) -> list[list[str]]:
    """Each command in the README's fenced blocks, backslash continuations joined, as the words a shell would split."""
    out = []
    for block in re.findall(r"```\n(.*?)```", text, flags=re.DOTALL):
        for line in block.replace("\\\n", " ").splitlines():
            if line.strip() and not line.startswith("export "):
                out.append(shlex.split(line))
    return out


def help_of(main: Callable[[Sequence[str]], int], argv: Sequence[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as stopped:
        main([*argv, "--help"])
    assert stopped.value.code == 0
    return capsys.readouterr().out


def required_flags(helptext: str) -> set[str]:
    """The options argparse's usage line shows without brackets."""
    usage = helptext.split("\n\n", 1)[0]
    usage = " ".join(usage.split())
    while (shorter := re.sub(r"\[[^\[\]]*\]", "", usage)) != usage:
        usage = shorter
    return set(re.findall(r"--[a-z][a-z-]*", usage))


def check_one(words: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    """Check one command against its `--help`; returns what it is, as `corpus bench` or `rerun verify`."""
    if words[0] == "corpus":
        main, argv, name = cli.main, [words[1]], f"corpus {words[1]}"
        rest = words[2:]
    else:
        assert words[:2] == ["python", "-m"], words
        module = _MODULE.fullmatch(" ".join(words[:3]))
        assert module, words
        name = module.group(1)
        assert name in MODULES, f"the README runs a module that is not checked here: {name}"
        main, argv, rest = MODULES[name], [], words[3:]
    if name in {"rerun", "frozen", "held_out_frozen", "held_out_judges"}:
        assert rest, f"{name}: the README shows it with no subcommand"
        subcommand = rest[0]
        argv, name, rest = [subcommand], f"{name} {subcommand}", rest[1:]
        # The subcommands are positional choices of one parser: its help names them.
        assert subcommand in help_of(main, [], capsys), words
    helptext = help_of(main, argv, capsys)
    flags = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", helptext))
    used = [word for word in rest if word.startswith("--")]
    for flag in used:
        assert flag in flags, f"{name}: the README uses {flag}, which `{name} --help` does not list"
    missing = sorted(required_flags(helptext) - set(used))
    assert not missing, f"{name}: the README leaves out {missing}, which it requires"
    for flag, value in pairwise(rest):
        choices = re.search(rf"{re.escape(flag)} \{{([^}}]*)\}}", helptext)
        if flag.startswith("--") and choices:
            assert value in choices.group(1).split(","), f"{name}: {flag} {value} is not one of {choices.group(1)}"
    return name


def test_every_command_in_the_readme_is_one_the_code_accepts(capsys: pytest.CaptureFixture[str]):
    seen = {check_one(words, capsys) for words in commands(README.read_text(encoding="utf-8"))}
    # Every tool and every step the README promises is shown at least once, so extracting nothing cannot pass.
    assert seen >= {
        "corpus index",
        "corpus bench",
        "track_b",
        "rerun rankings",
        "rerun verify",
        "rerun compare",
        "report",
        "drift",
        "frozen check",
        "held_out_frozen check",
        "held_out_judges check",
    }


def test_the_readme_runs_every_tool_on_both_tracks():
    """`--tool` defaults to our server, so a command without it is ours."""
    everyone = {"engineering-corpus", "sourcegraph", "searchcode", "github"}
    track_a = ["corpus", "bench"]
    track_b = ["python", "-m", "engineering_corpus.bench.track_b"]
    for track, start in (("A", track_a), ("B", track_b)):
        tools = {
            w[w.index("--tool") + 1] if "--tool" in w else "engineering-corpus"
            for w in commands(README.read_text(encoding="utf-8"))
            if w[: len(start)] == start
        }
        assert tools == everyone, f"track {track}: {sorted(everyone - tools)} missing"


def test_the_readme_gives_a_token_only_through_the_environment_and_holds_no_machine_detail():
    text = README.read_text(encoding="utf-8")
    assert "export GH_TOKEN=<token with public read access>" in text
    assert not public._SECRET.search(text)
    assert not re.search(r"GH_TOKEN=(?!<)", text)
    for needle in ("/Users/", "~/", "find-generic-password", "guard.sh", "caffeinate", "uv run", "@gmail"):
        assert needle not in text, needle

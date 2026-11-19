"""The abstention probes are constants in the Rust core, calibrated on the bake-off index. They have to stay
questions from the bake-off's training no-answer set, so the gate's controls remain a held-out test of the line, and
the compare problems stay answerable ones."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _probes() -> list[str]:
    source = (ROOT / "crates/corpus-core/src/abstain.rs").read_text(encoding="utf-8")
    block = re.search(r"pub const PROBES: \[&str; (\d+)\] = \[(.*?)\];", source, re.S)
    assert block is not None, "abstain.rs no longer declares PROBES as an array of strings"
    probes = re.findall(r'"((?:[^"\\]|\\.)*)"', block.group(2))
    assert len(probes) == int(block.group(1))
    return probes


def _queries(name: str) -> set[str]:
    return {q["query"] for q in tomllib.loads((ROOT / "eval" / name).read_text(encoding="utf-8"))["queries"]}


def test_the_probes_are_training_no_answer_queries() -> None:
    assert set(_probes()) <= _queries("bakeoff_train_noanswer.toml")
    assert len(set(_probes())) == len(_probes())


def test_no_probe_is_a_control_a_gate_query_or_a_compare_problem() -> None:
    held_out = _queries("bakeoff_noanswer.toml") | _queries("bakeoff_gate.toml") | _queries("compare_queries.toml")
    assert not set(_probes()) & held_out

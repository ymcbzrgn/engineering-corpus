from pathlib import Path
from typing import get_args

import pytest

from engineering_corpus.roles import DocKind, HitKind, is_agent_instructions, kind_of

# The paths both rules (this module's and `doc_kind::is_agent_instructions` in the Rust core) must agree on.
PATHS = (
    Path(__file__).resolve().parents[1] / "crates" / "corpus-core" / "tests" / "data" / "agent_instructions_paths.tsv"
)


def _fixture() -> list[tuple[bool, str]]:
    rows = [line.split("\t") for line in PATHS.read_text().splitlines() if line and not line.startswith("#")]
    return [(expected == "agent", path) for expected, path in rows]


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("src/itsdangerous/signer.py", "implementation"),
        ("source/core/Ky.ts", "implementation"),
        ("tests/test_signer.py", "test"),
        ("test/http-error.ts", "test"),
        ("src/__tests__/a.test.tsx", "test"),
        ("pkg/server/server_test.go", "test"),
        ("lib/a_spec.rb", "test"),
        ("Tests/ContainerResourceTests/ConfigTests.swift", "test"),
        ("elixir/test/symphony_elixir/core_test.exs", "test"),
        ("README.md", "docs"),
        ("docs/architecture/dns.md", "docs"),
        ("doc/api.rst", "docs"),
        ("CHANGELOG.md", "docs"),
        ("pyproject.toml", "config"),
        (".github/workflows/ci.yml", "config"),
        ("package.json", "config"),
        ("examples/basic/main.go", "example"),
        ("AGENTS.md", "agent-instructions"),
        ("elixir/AGENTS.md", "agent-instructions"),
        ("CLAUDE.md", "agent-instructions"),
        (".cursorrules", "agent-instructions"),
        (".cursor/rules/style.mdc", "agent-instructions"),
        (".github/copilot-instructions.md", "agent-instructions"),
        (".codex/skills/commit/SKILL.md", "agent-instructions"),
        ("prompts/review.prompt.md", "agent-instructions"),
    ],
)
def test_paths_get_a_kind(path: str, kind: str) -> None:
    assert kind_of(path) == kind


def test_agent_instructions_win_over_docs() -> None:
    assert is_agent_instructions("docs/CLAUDE.md")
    assert not is_agent_instructions("docs/claude-api.md")


@pytest.mark.parametrize(("expected", "path"), _fixture())
def test_the_path_rule_agrees_with_the_shared_fixture(expected: bool, path: str) -> None:
    assert is_agent_instructions(path) is expected
    assert (kind_of(path) == "agent-instructions") is expected


def test_the_fixture_holds_both_answers_and_every_kind_of_rule() -> None:
    rows = _fixture()
    assert sum(1 for expected, _ in rows if expected) > 40
    assert sum(1 for expected, _ in rows if not expected) > 25


def test_agent_instructions_is_a_kind_a_search_can_ask_for() -> None:
    assert get_args(DocKind) == ("decision", "changelog", "agent-instructions")
    assert set(get_args(DocKind)) <= set(get_args(HitKind))

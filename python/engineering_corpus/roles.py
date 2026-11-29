"""What kind of file a hit comes from, judged from its path alone.

It gives each hit a kind and the server its agent-instruction modes; it reads the path and nothing else.
Vendored and generated files never reach the index: the walk skips them.
"""

import re
from pathlib import PurePosixPath
from typing import Literal

Kind = Literal["implementation", "test", "docs", "config", "example", "agent-instructions"]

# The kinds a search can ask for. The index tags each file with one when it reads it: `decision` and `changelog` from
# the path and the first lines, which this module's path-only rules cannot do (so a hit says one of them only when the
# search asked for it); `agent-instructions` from the path, so it is also a `Kind` and the two path rules must agree,
# and, for a Markdown file the path misses, from front matter that names an agent (the core only: a hit says so
# through its stored tag, and `kind_of` stays path-only).
DocKind = Literal["decision", "changelog", "agent-instructions"]
HitKind = Literal["implementation", "test", "docs", "config", "example", "agent-instructions", "decision", "changelog"]

# Files written to steer AI coding agents. Corpus text is untrusted, and these files are the likeliest to carry
# instructions aimed at whichever agent reads them. The same rule is `doc_kind::is_agent_instructions` in the Rust
# core, which tags them at index time; crates/corpus-core/tests/data/agent_instructions_paths.tsv pins the two equal.
_AGENT_NAMES = frozenset(
    {
        "agents.md",
        "claude.md",
        "gemini.md",
        "skill.md",
        "copilot-instructions.md",
        ".cursorrules",
        ".windsurfrules",
        ".clinerules",
    }
)
_AGENT_DIRS = frozenset({".claude", ".codex", ".cursor", ".windsurf", ".clinerules", ".roo", ".kiro", ".gemini"})
_AGENT_SUFFIXES = (".prompt.md", ".instructions.md", ".chatmode.md", ".agent.md", ".mdc", ".prompty")
# Plugin and repo layouts keep agent definitions, slash commands and prompts in folders of these names, outside any
# tool folder (`plugins/x/agents/y.md`, `.archon/commands/z.md`, `prompts/system.md`). Only text files count: the same
# folder names hold code (`src/agents/runner.py`), and docs sites, tests and evals hold pages and inputs about them.
_AGENT_LAYOUT_DIRS = frozenset({"agents", "subagents", "commands", "prompts"})
_LAYOUT_TEXT_SUFFIXES = (".md", ".txt")
_LAYOUT_NOT_UNDER = frozenset(
    {"test", "tests", "__tests__", "spec", "specs", "testdata", "fixtures", "docs", "doc", "documentation"}
    | {"eval", "evals", "benchmark", "benchmarks"}
)
_LAYOUT_INDEX_STEMS = frozenset({"readme", "index", "_index", "changelog", "contributing", "license"})

_TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "specs", "testdata", "fixtures"})
_EXAMPLE_DIRS = frozenset({"example", "examples", "sample", "samples", "demo", "demos"})
_DOC_DIRS = frozenset({"doc", "docs", "documentation", "man"})
_CONFIG_NAMES = frozenset(
    {"makefile", "dockerfile", "justfile", "requirements.txt", "cmakelists.txt", ".gitignore", ".gitattributes"}
)
_CONFIG_SUFFIXES = (".toml", ".yaml", ".yml", ".json", ".ini", ".cfg", ".conf", ".properties", ".editorconfig")
_DOC_SUFFIXES = (".md", ".mdx", ".rst", ".adoc", ".txt")
# test_x.py, x_test.go, x.test.ts, x.spec.js, x_spec.rb; FooTest.java and FooTests.swift keep their capital T.
_TEST_NAME = re.compile(r"^test_.+\.py$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$|_spec\.[a-z]+$")
_TEST_CLASS = re.compile(r"[a-z0-9]Tests?\.(java|kt|swift|cs|scala|groovy)$")


def is_agent_instructions(path: str) -> bool:
    parts = PurePosixPath(path.lower()).parts
    name, dirs = (parts[-1], parts[:-1]) if parts else ("", ())
    if name in _AGENT_NAMES or name.endswith(_AGENT_SUFFIXES) or any(part in _AGENT_DIRS for part in dirs):
        return True
    return (
        name.endswith(_LAYOUT_TEXT_SUFFIXES)
        and name.rsplit(".", 1)[0] not in _LAYOUT_INDEX_STEMS
        and any(part in _AGENT_LAYOUT_DIRS for part in dirs)
        and not any(part in _LAYOUT_NOT_UNDER for part in dirs)
    )


def kind_of(path: str) -> Kind:
    if is_agent_instructions(path):
        return "agent-instructions"
    parts = PurePosixPath(path.lower()).parts
    dirs, name = parts[:-1], parts[-1] if parts else ""
    original_name = PurePosixPath(path).name
    if any(d in _TEST_DIRS for d in dirs) or _TEST_NAME.search(name) or _TEST_CLASS.search(original_name):
        return "test"
    if any(d in _EXAMPLE_DIRS for d in dirs):
        return "example"
    if name in _CONFIG_NAMES or name.endswith(_CONFIG_SUFFIXES):
        return "config"
    if any(d in _DOC_DIRS for d in dirs) or name.endswith(_DOC_SUFFIXES):
        return "docs"
    return "implementation"

"""The pages a reader opens before reading code: README, ARCHITECTURE, LICENSING and SECURITY. Their links must
resolve, what they say about which files get code text must match the serving policy, the tool count must match the
registered tools, and every file they cite must exist in this repo (`docs/sources/` lists, for ARCHITECTURE and
LICENSING, where each claim lives in the code by `path:line`)."""

import json
import re
import tomllib
from pathlib import Path

import pytest

from engineering_corpus.licence import LicenceClass

ROOT = Path(__file__).resolve().parents[1]
PAGES = ("README.md", "ARCHITECTURE.md", "LICENSING.md", "SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md")
NUMBER_WORDS = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
)
LINK = re.compile(r"\]\(([^)\s#]+)(?:#[^)\s]*)?\)")
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:")  # https:, mailto:, the clients' cursor: install link
CITE = re.compile(r"`([A-Za-z0-9_./-]+\.[A-Za-z0-9]+):(\d+)`")


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _prose(name: str) -> str:
    return " ".join(_text(name).split())  # one line per paragraph: a sentence may wrap anywhere


def test_the_readme_points_at_the_two_pages_and_both_exist() -> None:
    # Absolute links: a relative one is a 404 where PyPI renders the README.
    repository = tomllib.loads(_text("Cargo.toml"))["workspace"]["package"]["repository"]
    prose = _prose("README.md")
    for page in ("ARCHITECTURE.md", "LICENSING.md"):
        assert (ROOT / page).is_file(), f"{page} is missing"
        assert f"[{page}]({repository}/blob/main/{page})" in prose, f"the README does not link {page}"


def test_the_readme_links_the_contribution_pages_and_both_exist() -> None:
    # Absolute links, like the one to SECURITY.md: a relative link breaks where PyPI renders the README.
    cargo = tomllib.loads(_text("Cargo.toml"))["workspace"]["package"]
    prose = _prose("README.md")
    for page in ("CONTRIBUTING.md", "CODE_OF_CONDUCT.md"):
        assert (ROOT / page).is_file(), f"{page} is missing"
        assert f"[{page}]({cargo['repository']}/blob/main/{page})" in prose, f"the README does not link {page}"
    assert "there is no CLA" in prose


def test_the_contributing_page_matches_what_the_repo_enforces() -> None:
    text, prose = _text("CONTRIBUTING.md"), _prose("CONTRIBUTING.md")
    assert "There is no CLA" in prose
    cargo = tomllib.loads(_text("Cargo.toml"))["workspace"]["package"]
    assert f"stable, {cargo['rust-version']} or newer" in prose
    # The commands a pull request needs green are the ones CI and the pull request template run.
    ci, template = _text(".github/workflows/ci.yml"), _text(".github/PULL_REQUEST_TEMPLATE.md")
    for command in (
        "cargo fmt --all --check",
        "cargo clippy --workspace --all-targets --locked -- -D warnings",
        "cargo test --workspace --locked --exclude engineering-corpus-py",
        "--tolerance 0.01",
    ):
        assert command in text and command in ci, command
    for command in ("uvx ruff@0.17.3 check python tests", "uvx ruff@0.17.3 format --check python tests"):
        assert command in text and command in template, command
    named = set(re.findall(r"\beval/[\w.-]+\.(?:toml|json)\b", text))
    assert {"eval/ci.toml", "eval/ci_queries.toml", "eval/ci_baseline.json"} <= named
    assert [path for path in sorted(named) if not (ROOT / path).is_file()] == []
    assert "## Measurements" in template and "Measurements section" in prose


def test_the_code_of_conduct_is_the_covenant_and_names_only_the_published_contact() -> None:
    text = _text("CODE_OF_CONDUCT.md")
    assert text.startswith("# Contributor Covenant Code of Conduct")
    assert "version 2.1" in text and "https://www.contributor-covenant.org/version/2/1/code_of_conduct.html" in text
    assert "enforcement at hello@engineeringcorpus.com" in _prose("CODE_OF_CONDUCT.md")
    assert set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text)) == {"hello@engineeringcorpus.com"}
    assert "Contributor Covenant, version 2.1" in _prose("CONTRIBUTING.md")


@pytest.mark.parametrize("page", PAGES)
def test_every_link_to_a_file_of_this_repo_on_github_points_at_a_file(page: str) -> None:
    # The README uses absolute links (a relative one breaks on PyPI), so the file behind each must exist at that path.
    cargo = tomllib.loads(_text("Cargo.toml"))["workspace"]["package"]
    prefix = f"{cargo['repository']}/blob/main/"
    targets = [target.removeprefix(prefix) for target in LINK.findall(_text(page)) if target.startswith(prefix)]
    assert [target for target in targets if not (ROOT / target).is_file()] == []


def test_the_readme_links_the_example_brief_which_quotes_the_agents_page_whole() -> None:
    cargo = tomllib.loads(_text("Cargo.toml"))["workspace"]["package"]
    assert f"]({cargo['repository']}/blob/main/docs/example-brief.md)" in _prose("README.md")
    brief = _text("docs/example-brief.md")
    assert "<!--" not in brief
    headings = re.findall(r"^## (.+)$", brief, flags=re.MULTILINE)
    assert headings == ["The run", "The question", "The page", "What was checked"]
    page = brief.split("## The page\n", 1)[1].split("\n## What was checked", 1)[0]
    lines = [line for line in page.splitlines() if line.strip()]
    assert lines[0].startswith("The agent's final report follows")
    quoted = lines[1:]
    assert quoted and all(line.startswith(">") for line in quoted), "the agent's page is quoted whole, line by line"
    # The agent pack's rules show in the page: a receipt for each source and the license verdict's disclaimer.
    assert "pattern only" in page or "copied with notice" in page
    assert "not legal advice" in page


@pytest.mark.parametrize("page", PAGES)
def test_every_relative_link_in_the_page_resolves(page: str) -> None:
    broken = [
        target
        for target in LINK.findall(_text(page))
        if not SCHEME.match(target) and not (ROOT / page).parent.joinpath(target).exists()
    ]
    assert broken == []


def test_the_pages_name_the_classes_that_get_code_text() -> None:
    letters = [licence_class.value for licence_class in LicenceClass if licence_class.allows_snippet]
    phrase = f"classes {', '.join(letters[:-1])} and {letters[-1]}"
    for page in ("README.md", "SECURITY.md"):
        assert phrase in _prose(page), f"{page} does not say code text is returned for {phrase}"
    assert "only for permissively licensed files" not in _prose("SECURITY.md")


def test_the_pages_count_the_tools_the_server_registers() -> None:
    # docs/tools.json also lists the `search` and `fetch` aliases that ChatGPT's connector protocol needs.
    registered = sum(tool["name"].startswith("corpus_") for tool in json.loads(_text("docs/tools.json"))["tools"])
    word = NUMBER_WORDS[registered]
    assert f"{word} read-only tools" in _prose("README.md")
    assert f"registers {word} read-only tools" in _prose("ARCHITECTURE.md")


@pytest.mark.parametrize("page", ["ARCHITECTURE.md", "LICENSING.md"])
def test_every_file_the_page_cites_is_in_this_repo(page: str) -> None:
    cites = CITE.findall(_text(f"docs/sources/{page}"))
    assert len(cites) > 20, "the page's list of sources is gone"
    problems = []
    for name, line in cites:
        path = ROOT / name
        if not path.is_file():
            problems.append(f"{name}: not a file in this repo")
        elif int(line) > len(path.read_text(encoding="utf-8", errors="ignore").splitlines()):
            problems.append(f"{name}:{line}: past the end of the file")
    assert problems == []


def test_the_walk_step_states_every_size_and_line_limit_the_walk_sets() -> None:
    # The limits are constants in walk.rs; the page's walk step quotes each number, so changing one without the page
    # (as the document cap and the line ceiling once were) fails here.
    walk = _text("crates/corpus-core/src/walk.rs")
    step = _prose("ARCHITECTURE.md").split("3. Walk (`walk.rs`)", 1)[1].split(" 4. Licenses.", 1)[0]
    for name in ("MAX_FILE_BYTES", "MAX_SOURCE_FILE_BYTES", "MAX_DOC_LINES"):
        match = re.search(rf"pub const {name}: \w+ = ([\d_]+);", walk)
        assert match, f"walk.rs no longer defines {name}"
        assert f"{int(match.group(1).replace('_', '')):,}" in step, f"the walk step does not state {name}"
    # The page gives the Markdown and reStructuredText cap as the source cap's number, which only holds while the one
    # constant is the other by name: a number of its own would pass the loop above unseen.
    assert "pub const MAX_DOC_FILE_BYTES: u64 = MAX_SOURCE_FILE_BYTES;" in walk


def test_the_pages_say_the_engine_clones_with_no_credentials_and_do_not_claim_it_ignores_visibility() -> None:
    # `git()` in the core starts every git command with an empty credential helper and a failing askpass, and `corpus
    # index` skips a repo GitHub reports as private: a page that says the engine does not check visibility, or says
    # nothing about credentials, is wrong.
    assert "credential.helper=" in _text("crates/corpus-core/src/git.rs")
    for page in ("README.md", "ARCHITECTURE.md"):
        prose = _prose(page)
        assert "does not check visibility" not in prose, page
        assert "no credentials" in prose, page


def test_the_architecture_page_gives_the_reranker_memory_the_core_states() -> None:
    # rerank.rs:5 measured the shipped one-pair-at-a-time mode at 1.4 GB (3.3 GB in batches of 16).
    stated = re.search(r"(\d\.\d) GB", _text("crates/corpus-core/src/rerank.rs").splitlines()[4])
    assert stated is not None, "rerank.rs:5 no longer states the memory"
    assert f"The reranker takes about {stated.group(1)} GB of memory on first use" in _prose("ARCHITECTURE.md")
    assert "crates/corpus-core/src/rerank.rs:5" in _text("docs/sources/ARCHITECTURE.md")


@pytest.mark.parametrize("page", ["README.md", "SECURITY.md", "CHANGELOG.md", ".github/PULL_REQUEST_TEMPLATE.md"])
def test_the_prose_says_license_and_keeps_licence_only_in_the_engines_own_names(page: str) -> None:
    # The pages and the site say "license" (the engine's keys, such as `licence` and `licence_verdicts`, are code font).
    prose = re.sub(r"```.*?```", "", _text(page), flags=re.DOTALL)
    prose = re.sub(r"`[^`\n]*`|\]\([^)]*\)", "", prose)
    assert not re.findall(r"^.*\blicences?\b.*$", prose, flags=re.IGNORECASE | re.MULTILINE)

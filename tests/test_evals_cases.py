"""The agent pack's eval cases: each case must still match the pack it grades, and the README's run recipe
must render the plugin where the pack now writes it (`plugin/`). Nothing here calls a model."""

import json
import re
import tomllib
from pathlib import Path

import pytest

from engineering_corpus import pack

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals"
README = (EVALS / "README.md").read_text(encoding="utf-8")
ALL_CASES = sorted(path.parent for path in EVALS.glob("*/prompt.md"))
# The first suite: twenty cases that name a skill. `subagent-*` twins spawn the plugin's agent instead and
# `labelled-explorer-*` cases ask a compare problem in its own words so the table can be scored against its labels.
SUBAGENT_CASES = [case for case in ALL_CASES if case.name.startswith("subagent-")]
LABELLED_CASES = [case for case in ALL_CASES if case.name.startswith("labelled-")]
# One case each for the agents added after it: the one-page brief, the diff review and the test scout.
NEW_AGENT_OF = {"prior-art-": "prior-art-researcher", "precedent-": "precedent-reviewer", "scout-": "test-scout"}
NEW_CASES = [case for case in ALL_CASES if case.name.startswith(tuple(NEW_AGENT_OF))]
# The A/B of two definitions of the prior-art researcher: the subagent arm on four compare problems.
AB_CASES = [case for case in ALL_CASES if case.name.startswith("ab-")]
AB_PROBLEMS = ("retry-backoff", "mcp", "streaming", "structured-output")
CASES = [case for case in ALL_CASES if case not in SUBAGENT_CASES + LABELLED_CASES + NEW_CASES + AB_CASES]
# The agent eval refreshed for the final pack: every pack agent ends its page with a receipt block and the
# closing line.
NO_MATCH = ("guard-not-indexed", "guard-original")
RECEIPT_GRADERS = {"has-the-receipt-block.md", "ends-with-the-closing-line.md", "says-no-sources-cited.md"}
REFRESHED = [case for case in ALL_CASES if not case.name.startswith("ab-")]
LABELLED_PROBLEMS = ("api-keys", "mcp", "multi-agent", "retry-backoff", "streaming", "structured-output")
# A case's name starts with the agent it grades.
AGENT_OF = {
    "miner": "corpus-miner",
    "explorer": "design-explorer",
    "usage": "usage-finder",
    "guard": "provenance-guard",
}
SERVER_PREFIX = "mcp__plugin_engineering-corpus_engineering-corpus__"


def front_matter(case: Path) -> dict[str, str]:
    head = (case / "prompt.md").read_text(encoding="utf-8").split("---")[1]
    return dict(line.split(":", 1) for line in head.strip().splitlines() if ":" in line)


def yaml_head(path: Path) -> object:
    """The YAML between a case file's first two `---` lines, parsed as the eval harness parses it (2026-11-12: an
    unquoted `: ` in a description made the harness refuse a whole case with "invalid YAML frontmatter")."""
    yaml = pytest.importorskip("yaml")  # PyYAML arrives with ranx (ir_datasets); the dev group does not name it
    match = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.DOTALL)
    assert match, f"{path}: no front matter"
    return yaml.safe_load(match.group(1))


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda c: c.name)
def test_every_case_file_is_valid_yaml_with_the_fields_the_harness_reads(case: Path) -> None:
    head = yaml_head(case / "prompt.md")
    assert isinstance(head, dict), case.name
    assert all(isinstance(head[key], str) and head[key] for key in ("description", "expected_outcome")), case.name
    assert all(isinstance(head[key], int) for key in ("max_turns", "timeout_seconds")), case.name
    assert isinstance(head["allowed_tools"], list) and all(isinstance(t, str) for t in head["allowed_tools"]), case.name
    for grader in sorted((case / "graders").glob("*.md")):
        grader_head = yaml_head(grader)
        assert isinstance(grader_head, dict) and grader_head["type"] in {"regex", "llm", "tool_used"}, grader


def test_there_are_twenty_cases_five_per_agent_each_with_graders() -> None:
    assert len(CASES) == 20
    for prefix in AGENT_OF:
        assert len([c for c in CASES if c.name.startswith(f"{prefix}-")]) == 5, prefix
    for case in CASES:
        graders = {g.name for g in (case / "graders").glob("*.md")}
        assert "judge.md" in graders, case.name
        assert (
            graders
            <= {"judge.md", "uses-the-corpus.md", "cites-repo-at-sha.md", "names-the-licence.md"} | RECEIPT_GRADERS
        )


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_a_case_allows_exactly_its_agents_corpus_tools_and_names_a_skill_the_pack_ships(case: Path) -> None:
    agents = {agent.name: agent for agent in pack.agents()}
    agent = agents[AGENT_OF[case.name.split("-")[0]]]
    allowed = [tool.strip() for tool in front_matter(case)["allowed_tools"].strip("[] ").split(",")]
    corpus = {tool.removeprefix(SERVER_PREFIX) for tool in allowed if tool.startswith("mcp__")}
    assert all(tool.startswith(SERVER_PREFIX) for tool in allowed if tool.startswith("mcp__")), case.name
    assert corpus == set(agent.tools), case.name
    assert f"Use the {agent.name} skill" in (case / "prompt.md").read_text(encoding="utf-8")


def new_agent_of(case: Path) -> str:
    return next(agent for prefix, agent in NEW_AGENT_OF.items() if case.name.startswith(prefix))


def test_every_agent_of_the_pack_has_a_case_so_none_ships_unmeasured() -> None:
    measured = {AGENT_OF[case.name.split("-")[0]] for case in CASES}
    measured |= {new_agent_of(case) for case in NEW_CASES}
    assert measured == set(pack.ORDER) and len(pack.ORDER) == 7, "seven agents, each with a case"
    assert sorted(case.name for case in NEW_CASES) == [
        "precedent-retry-diff",
        "prior-art-retry-backoff",
        "scout-retry-tests",
    ]


@pytest.mark.parametrize("case", NEW_CASES, ids=lambda c: c.name)
def test_a_new_agents_case_names_its_skill_allows_its_tools_and_grades_the_receipt(case: Path) -> None:
    name = new_agent_of(case)
    body = (case / "prompt.md").read_text(encoding="utf-8")
    assert f"Use the {name} skill" in body
    graders = {g.name for g in (case / "graders").glob("*.md")}
    assert graders == {
        "judge.md",
        "uses-the-corpus.md",
        "cites-repo-at-sha.md",
        "names-the-licence.md",
        "has-the-receipt-block.md",
        "ends-with-the-closing-line.md",
    }
    allowed = [tool.strip() for tool in front_matter(case)["allowed_tools"].strip("[] ").split(",")]
    assert all(tool.startswith(SERVER_PREFIX) for tool in allowed if tool.startswith("mcp__")), case.name
    corpus = {tool.removeprefix(SERVER_PREFIX) for tool in allowed if tool.startswith("mcp__")}
    in_pack = {agent.name: agent for agent in pack.agents()}
    assert corpus == set(in_pack[name].tools), case.name
    used = (case / "graders" / "uses-the-corpus.md").read_text(encoding="utf-8")
    assert f"tool: {SERVER_PREFIX}" in used and "arm: with-only" in used, case.name


def test_the_new_cases_share_the_citation_and_licence_graders_of_the_suite() -> None:
    for name in ("cites-repo-at-sha.md", "names-the-licence.md"):
        suite = {
            (case / "graders" / name).read_text(encoding="utf-8")
            for case in CASES
            if (case / "graders" / name).exists()
        }
        assert len(suite) == 1
        for case in NEW_CASES:
            assert {(case / "graders" / name).read_text(encoding="utf-8")} == suite, f"{case.name}: {name}"


@pytest.mark.parametrize(
    ("line", "matches"),
    [
        ("- owner/repo@" + "a" * 40 + " | src/q.py:10-30 | class P (MIT) | pattern only", True),
        (
            "- owner/repo@"
            + "b" * 40
            + " | lib/x.go:7-9 | class W (LGPL-2.1-only) | copied with notice | notice: (c) A, LGPL",
            True,
        ),
        ("- owner/repo@" + "c" * 40 + " | docs/a.md:3 | class U (none) | pattern only", True),
        ("- owner/repo@abc1234 | src/q.py:10-30 | class P (MIT) | pattern only", False),  # a short sha is not a receipt
        ("owner/repo@" + "d" * 40 + " src/q.py:10", False),  # a citation, not a receipt line
        ("No sources cited.", False),
    ],
)
def test_the_receipt_grader_accepts_the_blocks_line_form_only(line: str, matches: bool) -> None:
    case = next(case for case in NEW_CASES if case.name == "scout-retry-tests")
    assert bool(licence_pattern(case / "graders" / "has-the-receipt-block.md").search(line)) is matches


def test_the_precedent_case_carries_the_diff_in_its_prompt_as_data_to_review() -> None:
    body = (EVALS / "precedent-retry-diff" / "prompt.md").read_text(encoding="utf-8")
    assert "```diff" in body and "time.sleep(2**attempt)" in body and body.count("```") == 2


def test_the_readme_renders_the_plugin_into_the_folder_the_pack_writes() -> None:
    # The pack writes `<root>/plugin/...` and a marketplace file beside it, so the eval runs on `<root>/plugin`.
    assert 'plugin="$root/plugin"' in README
    assert '--root "$root"' in README and '--root "$plugin"' not in README
    assert 'cp -R evals "$plugin/"' in README and 'claude plugin eval "$plugin"' in README
    files = pack.render()
    for name in (".mcp.json", "hooks/hooks.json", ".claude-plugin/plugin.json", "agents/corpus-miner.md"):
        assert f"plugin/{name}" in files and name not in files, name


def test_the_pins_the_readme_quotes_are_the_eval_corpus_commits() -> None:
    config = tomllib.loads((ROOT / "eval" / "compare.toml").read_text(encoding="utf-8"))
    commits = [repo["commit"] for repo in config["repos"] if "commit" in repo]
    for short in re.findall(r"@([0-9a-f]{7})\b", README):
        assert any(commit.startswith(short) for commit in commits), short


# The `names-the-licence` graders are free regex checks, so a correct answer about a GPL or MPL file must pass them
# as well as one about an MIT file. The licences a reply can name are the ones the engine classifies (`KNOWN`).
LICENCE_GRADERS = [
    grader for grader in sorted(EVALS.glob("*/graders/names-the-licence.md")) if grader.parent.parent in CASES
]
LICENCE_TABLE = ROOT / "crates" / "corpus-core" / "src" / "licence.rs"
KNOWN_ID = re.compile(r'^\s*\("([A-Za-z0-9.+-]+)", LicenceClass::[PBWCRU]\),', re.MULTILINE)
CITED = "github.com/example/project@0123abc src/retry.py:42"


def licence_pattern(grader: Path) -> re.Pattern[str]:
    head = grader.read_text(encoding="utf-8").split("---")[1]
    fields = dict(line.split(":", 1) for line in head.strip().splitlines())
    assert fields["type"].strip() == "regex", grader
    raw = fields["pattern"].strip()
    assert raw[0] == raw[-1] == "'" and "'" not in raw[1:-1], f"{grader}: a single-quoted YAML string"
    return re.compile(raw[1:-1])


def test_the_licence_grader_is_one_pattern_in_every_case_that_asks_for_a_verdict() -> None:
    assert len(LICENCE_GRADERS) == 18
    without = {case.name for case in CASES} - {grader.parent.parent.name for grader in LICENCE_GRADERS}
    assert without == {"guard-not-indexed", "guard-original"}  # the two no-match cases cite nothing and name nothing
    assert len({grader.read_text(encoding="utf-8") for grader in LICENCE_GRADERS}) == 1


def test_the_licence_grader_accepts_every_licence_the_engine_classifies() -> None:
    source = LICENCE_TABLE.read_text(encoding="utf-8")
    table = source.split("const KNOWN: &[(&str, LicenceClass)] = &[", 1)[1].split("];", 1)[0]
    ids = KNOWN_ID.findall(table)
    assert len(ids) >= 30 and {"GPL-3.0", "MPL-2.0", "AGPL-3.0", "LGPL-2.1", "MIT"} <= set(ids)
    pattern = licence_pattern(LICENCE_GRADERS[0])
    assert [i for i in ids if not pattern.search(f"{CITED}: licence {i}, keep the notice.")] == []


@pytest.mark.parametrize(
    "reply",
    [
        f"{CITED} (GPL-3.0-only): copyleft, so a derived work must stay under the same licence; keep the notice.",
        f"{CITED} is MPL-2.0: changes to these files stay under the MPL, the rest of your code does not.",
        f"{CITED}: AGPL-3.0-or-later. Network use counts as distribution.",
        f"{CITED}: LGPL-2.1, link it dynamically and keep the notice.",
        f"{CITED}: GPL-2.0-or-later.",
        f"{CITED}: Copyleft: reuse puts your derived work under the same licence; keep the notice.",
        f"{CITED}: Weak copyleft: changes to these files stay under the same licence; keep the notice.",
        f"{CITED}: Restricted licence: location only. Read it on GitHub and reuse the pattern, not the code.",
        f"{CITED}: Permissive: you may reuse the code if you keep its copyright and licence notice.",
        f"{CITED}: Apache-2.0, keep the licence and notice.",
        f"{CITED}: Permissive with branding terms: reuse the code with its notice, but not the names or logos.",
        f"{CITED}: GPLv3, so a derived work must stay GPL.",
        f"{CITED}: LGPL v2.1 with a linking exception.",
        f"{CITED}: released under the GNU General Public License, version 3.",
        f"{CITED}: Mozilla Public License 2.0, so changes to these files stay open.",
        f"{CITED}: MPL 2.0.",
        f"{CITED}: Copy with notice.",  # the wording the graders accepted earlier
        f"{CITED}: Pattern only.",
    ],
)
def test_a_reply_that_names_the_licence_it_found_passes_whatever_the_licence_is(reply: str) -> None:
    assert licence_pattern(LICENCE_GRADERS[0]).search(reply)


@pytest.mark.parametrize(
    "reply",
    [
        f"{CITED}: the delay doubles on each retry and is capped at thirty seconds.",
        f"{CITED}: I could not tell which licence applies to this file.",
        "A MITM proxy sits between the client and the server, which sets a time limit.",
        f"{CITED}: this is fine to use as it is.",
        f"{CITED}: the TRANSMIT step sends the buffer, and SUBMIT queues it.",  # MIT inside a longer word
        f"{CITED}: a permissive allow-list lets every tool call through, and a permissive retry policy never gives up.",
        f"{CITED}: Permissive mode skips the schema check.",  # the verdict word without the engine's colon
    ],
)
def test_a_reply_that_names_no_licence_fails(reply: str) -> None:
    assert not licence_pattern(LICENCE_GRADERS[0]).search(reply)


# The subagent arm and the labelled explorer cases.
AGENT_TOOL = "Agent"


def twin_of(case: Path) -> Path:
    return EVALS / f"subagent-{case.name}"


def test_every_skill_case_has_a_subagent_twin_that_spawns_the_agent_and_keeps_the_graders() -> None:
    assert len(SUBAGENT_CASES) == len(CASES) + len(LABELLED_CASES) == 26
    for case in CASES + LABELLED_CASES:
        twin = twin_of(case)
        agent = {a.name: a for a in pack.agents()}[AGENT_OF[case.name.removeprefix("labelled-").split("-")[0]]]
        body = (twin / "prompt.md").read_text(encoding="utf-8")
        assert f"Use the {AGENT_TOOL} tool to run the {agent.name} agent" in body, twin.name
        assert "skill" not in body.split("---", 2)[2], f"{twin.name}: the prompt must not name the skill"
        mine, theirs = front_matter(case), front_matter(twin)
        assert theirs["max_turns"] == mine["max_turns"] and theirs["timeout_seconds"] == mine["timeout_seconds"]
        tools = lambda fm: [x.strip() for x in fm["allowed_tools"].strip("[] ").split(",")]  # noqa: E731
        assert tools(theirs) == [*tools(mine), AGENT_TOOL], twin.name
        have = {g.name: g.read_text(encoding="utf-8") for g in (case / "graders").glob("*.md")}
        got = {g.name: g.read_text(encoding="utf-8") for g in (twin / "graders").glob("*.md")}
        assert set(got) == (set(have) - {"uses-the-corpus.md"}) | {"spawns-the-agent.md"}, twin.name
        for name in set(have) - {"uses-the-corpus.md"}:
            assert got[name] == have[name], f"{twin.name}: {name} must equal its skill case's grader"
        assert "type: tool_used" in got["spawns-the-agent.md"] and f"tool: {AGENT_TOOL}" in got["spawns-the-agent.md"]


def test_the_labelled_explorer_cases_ask_a_compare_problem_in_its_own_words() -> None:
    problems = {q["id"].removeprefix("cmp-"): q["query"] for q in tomllib.loads(
        (ROOT / "eval" / "compare_queries.toml").read_text(encoding="utf-8"))["queries"]}  # fmt: skip
    assert sorted(case.name for case in LABELLED_CASES) == sorted(f"labelled-explorer-{p}" for p in LABELLED_PROBLEMS)
    for problem in LABELLED_PROBLEMS:
        body = (EVALS / f"labelled-explorer-{problem}" / "prompt.md").read_text(encoding="utf-8")
        assert f"Use the design-explorer skill: {problems[problem]}" in body, problem
        skill = EVALS / f"labelled-explorer-{problem}"
        agent = {a.name: a for a in pack.agents()}["design-explorer"]
        allowed = {
            x.strip().removeprefix(SERVER_PREFIX)
            for x in front_matter(skill)["allowed_tools"].strip("[] ").split(",")
            if x.strip().startswith("mcp__")
        }
        assert allowed == set(agent.tools), problem


# The A/B of two prior-art-researcher definitions. Both arms run these same cases, so a case must not name the arm.
def test_the_ab_cases_ask_the_prior_art_agent_a_compare_problem_in_its_own_words_through_the_agent_tool() -> None:
    queries = {q["id"].removeprefix("cmp-"): q["query"] for q in tomllib.loads(
        (ROOT / "eval" / "compare_queries.toml").read_text(encoding="utf-8"))["queries"]}  # fmt: skip
    assert sorted(case.name for case in AB_CASES) == sorted(f"ab-prior-art-{p}" for p in AB_PROBLEMS)
    agent = {a.name: a for a in pack.agents()}["prior-art-researcher"]
    reference = EVALS / "prior-art-retry-backoff"
    for problem in AB_PROBLEMS:
        case = EVALS / f"ab-prior-art-{problem}"
        body = (case / "prompt.md").read_text(encoding="utf-8").split("---", 2)[2]
        assert f"Use the {AGENT_TOOL} tool to run the {agent.name} agent" in body, problem
        assert f": {queries[problem]}." in body and "skill" not in body, problem
        for constraint in ("small team", "one machine", "few dependencies", "MIT, Apache and BSD", "not GPL"):
            assert constraint in body, (problem, constraint)
        head, mine = front_matter(case), front_matter(reference)
        assert head["max_turns"] == mine["max_turns"] and head["timeout_seconds"] == mine["timeout_seconds"] == " 1800"
        allowed = [t.strip() for t in head["allowed_tools"].strip("[] ").split(",")]
        assert {t.removeprefix(SERVER_PREFIX) for t in allowed if t.startswith("mcp__")} == set(agent.tools), problem
        assert AGENT_TOOL in allowed, problem
        graders = {g.name: g.read_text(encoding="utf-8") for g in (case / "graders").glob("*.md")}
        assert set(graders) == {
            "judge.md",
            "cites-repo-at-sha.md",
            "names-the-licence.md",
            "has-the-receipt-block.md",
            "spawns-the-agent.md",
        }, problem
        for name in ("judge.md", "cites-repo-at-sha.md", "names-the-licence.md", "has-the-receipt-block.md"):
            assert graders[name] == (reference / "graders" / name).read_text(encoding="utf-8"), (problem, name)
        assert graders["spawns-the-agent.md"] == (
            twin_of(EVALS / "labelled-explorer-mcp") / "graders" / "spawns-the-agent.md"
        ).read_text(encoding="utf-8")


def test_the_ab_completeness_check_uses_the_receipt_graders_own_pattern() -> None:
    from engineering_corpus.bench.ab_design import RECEIPT_LINE

    grader = (EVALS / "prior-art-retry-backoff" / "graders" / "has-the-receipt-block.md").read_text(encoding="utf-8")
    assert f"pattern: '{RECEIPT_LINE.pattern}'" in grader


# The cases refreshed for the final pack.
def reference(name: str) -> str:
    source = {"has-the-receipt-block.md": "prior-art-retry-backoff"}.get(name)
    return (EVALS / (source or "guard-original") / "graders" / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("case", REFRESHED, ids=lambda c: c.name)
def test_every_case_checks_the_receipt_block_and_the_closing_line_in_the_one_form_the_pack_asks_for(case: Path) -> None:
    graders = {g.name: g.read_text(encoding="utf-8") for g in (case / "graders").glob("*.md")}
    no_match = case.name.removeprefix("subagent-") in NO_MATCH
    expected = {"ends-with-the-closing-line.md", "says-no-sources-cited.md" if no_match else "has-the-receipt-block.md"}
    assert expected <= set(graders), case.name
    assert not (RECEIPT_GRADERS - expected) & set(graders), f"{case.name}: a receipt grader that does not apply"
    for name in expected:
        assert graders[name] == reference(name), f"{case.name}: {name} must be the suite's one pattern"
    judge = graders["judge.md"].lower()
    assert ("no sources cited" if no_match else "receipt block") in judge, f"{case.name}: the judge must ask for it"


def test_the_receipt_patterns_match_the_form_the_agents_are_told_to_write_and_reject_the_forms_they_are_not() -> None:
    import re

    def pattern(name: str) -> re.Pattern[str]:
        return re.compile(yaml_head(EVALS / "guard-original" / "graders" / name)["pattern"])  # type: ignore[index]

    closing, none = pattern("ends-with-the-closing-line.md"), pattern("says-no-sources-cited.md")
    assert closing.search("- Licence classes are automated verdicts, not legal advice.")
    assert not closing.search("Licence classes are verdicts.")
    assert none.search("No sources cited.\nLicence classes are automated verdicts, not legal advice.")
    assert not none.search("No source cited")
    sha = "a" * 40
    receipt = re.compile(
        yaml_head(EVALS / "prior-art-retry-backoff" / "graders" / "has-the-receipt-block.md")["pattern"]
    )  # type: ignore[index]
    assert receipt.search(f"- o/r@{sha} | a.py:1-3 | class P (MIT) | pattern only")
    assert receipt.search(f"  - o/r@{sha} | a.py:7 | class W (LGPL-2.1-only) | copied with notice | notice: x")
    assert not receipt.search(f"- o/r@{sha[:7]} | a.py:1-3 | class P (MIT) | pattern only"), (
        "a short commit is no receipt"
    )


@pytest.mark.parametrize(
    "case", [c for c in REFRESHED if "explorer-" in c.name and "labelled" not in c.name], ids=lambda c: c.name
)
def test_the_explorer_cases_ask_why_so_the_agent_searches_the_decision_records(case: Path) -> None:
    body = (case / "prompt.md").read_text(encoding="utf-8").split("---", 2)[2]
    assert "where the projects wrote it down, why they chose them" in body, case.name
    judge = (case / "graders" / "judge.md").read_text(encoding="utf-8")
    assert "decision record" in judge and "maintainers" in judge, f"{case.name}: the judge must read the why"


def test_every_tool_argument_and_result_field_the_seven_agents_name_is_in_todays_tool_schema() -> None:
    import re

    tools = {
        tool["name"]: tool for tool in json.loads((ROOT / "docs" / "tools.json").read_text(encoding="utf-8"))["tools"]
    }
    everything = json.dumps(tools)
    for agent in pack.agents():
        assert set(agent.tools) <= set(tools), f"{agent.name}: a tool the server does not serve"
        arguments = set()
        for tool in agent.tools:
            arguments |= set(tools[tool]["inputSchema"].get("properties", {}))
        named = set(re.findall(r"\b([a-z_]+)=", agent.method))
        assert named <= arguments, f"{agent.name}: arguments {sorted(named - arguments)} are not in its tools' schemas"
        words = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", agent.method)) - {t for t in tools}
        missing = sorted(w for w in words if w not in everything)
        assert not missing, f"{agent.name}: {missing} are not in docs/tools.json"
    kinds = tools["corpus_search"]["inputSchema"]["properties"]["kind"]["anyOf"][0]["enum"]
    assert "decision" in kinds, 'the agents ask corpus_search for kind="decision"'


# The launch-week run is the 16 cases of the first suite that did not run in the first round (2026-11-04).
FIRST_ROUND = {"explorer-tool-loop", "guard-exact-mit", "miner-retry-backoff", "usage-httpx-async"}


def launch_week_block() -> str:
    start = README.index("## Launch week")
    return README[start : README.index("\n## ", start + 5)] if "\n## " in README[start + 5 :] else README[start:]


def test_the_launch_week_command_copies_the_16_cases_that_did_not_run_in_the_first_round_and_checks_the_receipts() -> (
    None
):
    import fnmatch

    block = launch_week_block()
    skipped = set(re.search(r"((?:[\w-]+\|)+[\w-]+\) ;;)", block)[1].removesuffix(") ;;").split("|"))  # type: ignore[index]
    assert skipped == FIRST_ROUND
    copied = re.search(r"((?:[a-z]+-\*\|)+[a-z]+-\*\)) cp", block)[1].removesuffix(")").split("|")  # type: ignore[index]
    names = [
        case.name
        for case in ALL_CASES
        if case.name not in skipped and any(fnmatch.fnmatch(case.name, g) for g in copied)
    ]
    assert sorted(names) == sorted(case.name for case in CASES if case.name not in FIRST_ROUND) and len(names) == 16
    for needed in ("--runs 1", "--keep-temp", "--output-dir", "--no-publish", "--max-cost-usd", '--model "$model"'):
        assert needed in block, needed
    assert "python -m engineering_corpus.bench.receipts" in block
    assert "decision" in block and "receipt" in block


def test_the_readme_describes_every_grader_a_case_carries() -> None:
    names = {g.stem for case in ALL_CASES for g in (case / "graders").glob("*.md")}
    missing = sorted(name for name in names if f"`{name}`" not in README)
    assert not missing, f"graders the README does not describe: {missing}"


def test_the_readme_says_how_many_case_folders_the_whole_suite_copy_would_take() -> None:
    assert f"every case folder in `evals/` ({len(ALL_CASES)}:" in README


CITATION = "cites-repo-at-sha.md"


def citation_pattern() -> re.Pattern[str]:
    return re.compile(yaml_head(EVALS / "miner-mcp-server" / "graders" / CITATION)["pattern"])  # type: ignore[index]


def test_every_case_that_has_a_citation_grader_holds_the_same_one() -> None:
    """Four cases have none: the two no-match provenance cases and their subagent twins, since the right answer cites
    nothing."""
    holders = [case for case in ALL_CASES if (case / "graders" / CITATION).exists()]
    assert len(holders) == len(ALL_CASES) - 4
    texts = {(case / "graders" / CITATION).read_text(encoding="utf-8") for case in holders}
    assert len(texts) == 1, f"{len(texts)} different citation graders in {len(holders)} cases"


@pytest.mark.parametrize(
    "reply",
    [
        "shubhamsaboo/awesome-llm-apps@6c16b23f1bacd0fdf240bb5141ef45e59e82c306 rag_tutorials/x.py:81",
        "github.com/o/r@abcdef1 src/a.py:10",
        "see o/r@abcdef1234 src/a.py:10-20 for the loop",
        "`bytedance/deer-flow@35656d6` `backend/app/channels/dingtalk.py:1090-1157` opens a client",
        "bytedance/deer-flow@35656d6 `backend/app/channels/dingtalk.py:1090-1157`",
        "`bytedance/deer-flow@35656d6` backend/app/channels/dingtalk.py:1090",
        "https://github.com/o/r/blob/abcdef1234/src/a.py#L10",
    ],
)
def test_the_citation_grader_accepts_a_citation_with_its_commit_and_its_path_and_line_in_one_or_two_code_spans(
    reply: str,
) -> None:
    assert citation_pattern().search(reply), reply


@pytest.mark.parametrize(
    "reply",
    [
        # a handle for the repository and a shortened path: the commit never sits beside the path
        "Repo handles: pi = earendil-works/pi@8ffea8a · deer-flow = bytedance/deer-flow@35656d6\n"
        "| B | pi `utils/provider-retry.ts:24-68` · deer-flow `community/serper/tools.py:317-369` |",
        "src/a.py:10-20",
        "`backend/app/gateway/auth/oidc.py:105-132` wraps both",
        "o/r@abcdef1 and src/a.py without a line",
        "o/r@abc12 src/a.py:10",
        "o/r@abcdef1 | src/a.py:10-20 | class P (MIT) | pattern only",
        "o/r@abcdef1, then `src/a.py:10`",
    ],
)
def test_the_citation_grader_still_rejects_handles_short_paths_bare_lines_and_a_short_commit(reply: str) -> None:
    assert not citation_pattern().search(reply), reply

"""The corpus agent pack: seven agents from one source, rendered as skills, Claude Code subagents, plugin
manifests and MCP prompts, with the server's instructions from the same place."""

import json
import re
import shlex
import struct
import tomllib
from pathlib import Path

import pytest
from mcp import Client

from engineering_corpus import __version__, pack
from engineering_corpus.hooks import MIN_NEW_FILE_LINES, MIN_PASTED_LINES
from engineering_corpus.server import build_server

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parent.parent
AGENTS = (
    "prior-art-researcher",
    "corpus-miner",
    "design-explorer",
    "usage-finder",
    "provenance-guard",
    "precedent-reviewer",
    "test-scout",
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _no_read(*_: object) -> None:
    raise AssertionError("no read expected")


def _no_grep(*_: object) -> None:
    raise AssertionError("no grep expected")


def server():
    return build_server(lambda q, k, r: [], list, _no_read, _no_grep)


async def tool_names() -> set[str]:
    async with Client(server(), raise_exceptions=True) as client:
        return {tool.name for tool in (await client.list_tools()).tools}


def test_the_pack_has_the_seven_agents() -> None:
    assert tuple(agent.name for agent in pack.agents()) == AGENTS


def test_the_changelog_item_for_the_pack_names_every_agent_it_ships() -> None:
    # The draft GitHub Release is cut from this section, so a count or a list that fell behind the pack is public.
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    item = re.search(r"^- The agent pack .*?(?=^- |^### |\Z)", changelog, re.DOTALL | re.MULTILINE)
    assert item is not None
    text = " ".join(item.group(0).split())
    assert [name for name in AGENTS if f"`{name}`" not in text] == []
    assert "a fifth agent" not in " ".join(changelog.split())  # the pack has seven, whatever number it once had


@pytest.mark.parametrize("agent", pack.agents(), ids=lambda agent: agent.name)
def test_each_agent_is_a_valid_skill(agent: pack.Agent) -> None:
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", agent.name)
    assert len(agent.name) <= 64
    assert agent.description.startswith("Use when ")
    assert "\n" not in agent.description
    assert len(agent.description) <= 1024
    assert re.fullmatch(r"[a-z_]+", agent.argument)
    assert agent.hint
    assert agent.tools
    assert agent.method.strip()


@pytest.mark.parametrize("agent", pack.agents(), ids=lambda agent: agent.name)
def test_every_agent_ends_its_report_with_a_receipt_block(agent: pack.Agent) -> None:
    """Each source an agent cites gets one line with its repo, commit, lines, licence class and whether the
    pattern or the text is taken, and the block ends by saying the verdicts are not legal advice."""
    head, found, block = agent.method.partition("## Receipt block")
    assert found, "no receipt block"
    assert "receipt block" in head.rpartition("## Report")[2], "the report does not end with the receipt block"
    assert "\n## " not in block, "the receipt block is not the last section"
    for phrase in (
        "owner/repo@<40-character commit> | path:first-last | class",
        "pattern only",
        "copied with notice",
        "/blob/",
        "No sources cited.",
    ):
        assert phrase in block, phrase
    # R and U sources never carry text, so their line can only say pattern only.
    assert "A source of class R or U is always pattern only." in block
    assert block.rstrip().endswith("Licence classes are automated verdicts, not legal advice.")


def test_the_prior_art_researcher_runs_the_whole_brief_itself() -> None:
    agent = next(a for a in pack.agents() if a.name == "prior-art-researcher")
    assert {"corpus_compare", "corpus_search", "corpus_usage", "corpus_package", "corpus_read"} <= set(agent.tools)
    # Compare first, then the pick, then real call sites: the order of the brief.
    method = agent.method
    assert method.index("corpus_compare") < method.index("Pick the approach") < method.index("real call sites")
    assert "one page" in method.lower()


async def test_every_tool_the_pack_names_is_on_the_server() -> None:
    served = await tool_names()
    named = set(re.findall(r"\bcorpus_[a-z_]+\b", pack.instructions()))
    for agent in pack.agents():
        named |= set(agent.tools) | set(re.findall(r"\bcorpus_[a-z_]+\b", agent.method))
    assert named <= served, named - served


def test_the_instructions_fit_claude_codes_cap() -> None:
    assert len(pack.instructions()) <= 4096


async def test_the_server_says_the_packs_instructions() -> None:
    async with Client(server(), raise_exceptions=True) as client:
        assert client.instructions == pack.instructions()


async def test_the_server_offers_one_prompt_per_agent() -> None:
    async with Client(server(), raise_exceptions=True) as client:
        prompts = (await client.list_prompts()).prompts
        assert [prompt.name for prompt in prompts] == list(AGENTS)
        for prompt in prompts:
            agent = next(a for a in pack.agents() if a.name == prompt.name)
            assert prompt.description == agent.description
            assert [(a.name, a.required) for a in prompt.arguments or []] == [(agent.argument, True)]
            result = await client.get_prompt(prompt.name, {agent.argument: "rate limiting for an HTTP API"})
            text = result.messages[0].content.text
            assert "rate limiting for an HTTP API" in text
            assert agent.method.strip() in text


async def test_a_prompt_without_its_argument_is_refused() -> None:
    # mcp 2.3 checks required arguments itself and answers with a bare "Internal server error".
    async with Client(server()) as client:
        with pytest.raises(Exception, match="Internal server error"):
            await client.get_prompt("corpus-miner", {})


def test_the_rendered_files_in_the_repo_are_up_to_date() -> None:
    stale = [path for path, text in pack.render().items() if (ROOT / path).read_text(encoding="utf-8") != text]
    stale += [path for path, data in pack.assets().items() if (ROOT / path).read_bytes() != data]
    assert not stale, f"run `uv run python -m engineering_corpus.pack` to update: {stale}"


def test_render_covers_every_layer() -> None:
    files = pack.render()
    for name in AGENTS:
        # Agent Skills for Codex, Cursor, Copilot and Gemini CLI, which read `skills/` at the repo root.
        assert f"skills/{name}/SKILL.md" in files
        # The plugin's own copy, so that installing it takes this folder and nothing else.
        assert files[f"plugin/skills/{name}/SKILL.md"] == files[f"skills/{name}/SKILL.md"]
        assert f"plugin/agents/{name}.md" in files
    for manifest in (
        "plugin/.claude-plugin/plugin.json",
        ".claude-plugin/marketplace.json",
        "plugin/.codex-plugin/plugin.json",
    ):
        assert json.loads(files[manifest])["name"] == "engineering-corpus"
    hooks = json.loads(files["plugin/hooks/hooks.json"])["hooks"]
    assert [entry["matcher"] for entry in hooks["PreToolUse"]] == ["Write"]
    commands = [h["command"] for event in ("PreToolUse", "UserPromptSubmit") for e in hooks[event] for h in e["hooks"]]
    # No folder: the CLI's own default is the one `corpus index` fills.
    assert commands == [
        f"uvx engineering-corpus=={__version__} hook write",
        f"uvx engineering-corpus=={__version__} hook prompt",
    ]
    servers = json.loads(files["plugin/.mcp.json"])["mcpServers"]
    assert servers["engineering-corpus"] == {"command": "uvx", "args": [f"engineering-corpus=={__version__}", "serve"]}


AGENT_PLUGINS = "https://agent-plugins.org/schemas/1.0.0"
# The closed set of top-level fields of an Agent Plugins 1.0.0 manifest and the name rule of its schema
# (https://agent-plugins.org/schemas/1.0.0/plugin.schema.json and /specification, read 2026-11-25).
PORTABLE_FIELDS = {
    "$schema",
    "name",
    "version",
    "description",
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
}
PORTABLE_NAME = re.compile(r"^(?!.*(?:--|\.\.))[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")


def test_the_plugin_folder_has_the_two_files_the_agent_plugins_format_asks_for() -> None:
    # GitHub's awesome-copilot lists an external plugin only when its root has a plugin.json that targets Agent
    # Plugins 1.0 and, for MCP servers, a root mcp.json (its AGENTS.md and CONTRIBUTING.md, read 2026-11-25). The
    # Claude and Codex manifests stay as they are; Copilot CLI prefers the root manifest over the Claude one.
    files = pack.render()
    manifest = json.loads(files["plugin/plugin.json"])
    assert manifest["$schema"] == f"{AGENT_PLUGINS}/plugin.schema.json"
    assert set(manifest) <= PORTABLE_FIELDS, "the schema is closed: component paths and listing fields stay out"
    assert 1 <= len(manifest["name"]) <= 64 and PORTABLE_NAME.match(manifest["name"])
    for key in ("version", "description", "homepage", "repository", "license"):
        assert isinstance(manifest[key], str) and manifest[key], key
    assert set(manifest["author"]) <= {"name", "email", "url"}
    assert all(isinstance(word, str) for word in manifest["keywords"])
    claude = json.loads(files["plugin/.claude-plugin/plugin.json"])
    for key in ("name", "version", "author", "homepage", "repository", "license", "keywords"):
        assert manifest[key] == claude[key], key
    # Not "for Claude Code": the manifest is read by every client that loads Agent Plugins.
    assert manifest["description"] == pack.CODEX_DESCRIPTION
    config = json.loads(files["plugin/mcp.json"])
    assert set(config) == {"$schema", "mcpServers"} and config["$schema"] == f"{AGENT_PLUGINS}/mcp.schema.json"
    assert list(config["mcpServers"]) == ["engineering-corpus"]
    server = config["mcpServers"]["engineering-corpus"]
    # `type` is required; a bare executable name is the one token `command` may be; no secret, no remote header.
    assert server == {"type": "stdio", "command": "uvx", "args": [f"engineering-corpus=={__version__}", "serve"]}
    legacy = json.loads(files["plugin/.mcp.json"])["mcpServers"]["engineering-corpus"]
    assert {key: server[key] for key in ("command", "args")} == legacy, "the two MCP files start the same server"
    # What the Claude manifest points at still exists beside them.
    assert claude["mcpServers"] == "./.mcp.json" and "plugin/.mcp.json" in files


def test_every_skill_of_the_plugin_meets_the_agent_skills_rules_awesome_copilot_lints() -> None:
    # Agent Skills specification (https://agentskills.io/specification, read 2026-11-25): name 1-64 characters of
    # lowercase letters, digits and single hyphens that equals the folder; description 1-1024 characters.
    for path, text in pack.render().items():
        if not (path.startswith("plugin/skills/") and path.endswith("/SKILL.md")):
            continue
        folder = path.split("/")[2]
        front = dict(line.split(": ", 1) for line in text.split("---\n")[1].splitlines())
        assert set(front) <= {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}, path
        name = front["name"]
        assert name == folder and 1 <= len(name) <= 64 and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name), path
        assert 1 <= len(json.loads(front["description"])) <= 1024, path


def test_the_hooks_description_gives_the_triggers_the_code_uses() -> None:
    # What the plugin's details show must match hooks.py: a new code file of 10 non-blank lines, a code block of 12.
    description = json.loads(pack.render()["plugin/hooks/hooks.json"])["description"]
    assert f"new code file of {MIN_NEW_FILE_LINES} or more non-blank lines" in description
    assert f"code block of {MIN_PASTED_LINES} or more non-blank lines, fenced or not" in description
    assert "large" not in description


def test_the_marketplace_installs_only_the_plugins_own_folder() -> None:
    # A source of "./" would copy the whole engine repo into every user's plugin cache.
    files = pack.render()
    [entry] = json.loads(files[".claude-plugin/marketplace.json"])["plugins"]
    assert entry["source"] == "./plugin"
    inside = {path.removeprefix("plugin/") for path in files if path.startswith("plugin/")}
    assert {path.split("/")[0] for path in inside} == {
        ".claude-plugin",
        ".codex-plugin",
        "agents",
        "hooks",
        "skills",
        ".mcp.json",
        "mcp.json",
        "plugin.json",
        "README.md",
    }
    # Everything the manifests point at is inside the folder.
    plugin = json.loads(files["plugin/.claude-plugin/plugin.json"])
    assert plugin["mcpServers"] == "./.mcp.json" and ".mcp.json" in inside
    codex = json.loads(files["plugin/.codex-plugin/plugin.json"])
    assert codex["skills"] == "./skills/" and any(path.startswith("skills/") for path in inside)


def test_no_plugin_file_is_left_at_the_repo_root() -> None:
    # They moved into plugin/; a stale copy at the root would be read by Claude Code in this repo and mislead. Files,
    # not folders: git does not carry an empty folder, so a clone has none.
    for path in (".mcp.json", "agents", "hooks", ".codex-plugin", ".claude-plugin/plugin.json"):
        target = ROOT / path
        assert not target.is_file() and not (target.is_dir() and any(f.is_file() for f in target.rglob("*"))), path


def test_a_copy_of_the_plugin_can_pin_its_data_folder(tmp_path: Path) -> None:
    # An eval's sandbox has a HOME and an environment of its own, so its copy names the index (evals/README.md).
    folder = tmp_path / "an index"
    plugin = tmp_path / "plugin"
    assert pack.main(["--root", str(plugin), "--data-dir", str(folder)]) == 0
    pinned = ["--data-dir", str(folder.resolve())]
    servers = json.loads((plugin / "plugin" / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["engineering-corpus"]["args"] == [f"engineering-corpus=={__version__}", "serve", *pinned]
    portable = json.loads((plugin / "plugin" / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert portable["engineering-corpus"]["args"] == [f"engineering-corpus=={__version__}", "serve", *pinned]
    hooks = json.loads((plugin / "plugin" / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    for event, name in (("PreToolUse", "write"), ("UserPromptSubmit", "prompt")):
        command = hooks[event][0]["hooks"][0]["command"]
        assert shlex.split(command) == ["uvx", f"engineering-corpus=={__version__}", "hook", name, *pinned]
    assert (plugin / "plugin" / "skills" / "corpus-miner" / "SKILL.md").is_file()


def test_skills_stay_small_and_keep_their_trigger() -> None:
    for name, agent in zip(AGENTS, pack.agents(), strict=True):
        skill = pack.render()[f"skills/{name}/SKILL.md"]
        assert len(skill.encode()) < 20_000
        assert skill.startswith(f"---\nname: {name}\ndescription: {json.dumps(agent.description)}\n---\n")


def test_check_mode_reports_a_stale_file(tmp_path: Path) -> None:
    assert pack.main(["--root", str(tmp_path)]) == 0
    assert pack.main(["--check", "--root", str(tmp_path)]) == 0
    (tmp_path / "skills" / "usage-finder" / "SKILL.md").write_text("edited by hand\n", encoding="utf-8")
    assert pack.main(["--check", "--root", str(tmp_path)]) == 1
    assert pack.main(["--root", str(tmp_path)]) == 0
    (tmp_path / "plugin" / ".mcp.json").write_text("{}\n", encoding="utf-8")
    assert pack.main(["--check", "--root", str(tmp_path)]) == 1
    assert pack.main(["--root", str(tmp_path)]) == 0
    # The icon is a binary file: a changed or a missing one is stale too, and the command writes the source's bytes.
    icon = tmp_path / "plugin" / "icon.png"
    assert icon.read_bytes() == pack.assets()["plugin/icon.png"]
    icon.write_bytes(b"not the icon")
    assert pack.main(["--check", "--root", str(tmp_path)]) == 1
    assert pack.main(["--root", str(tmp_path)]) == 0
    icon.unlink()
    assert pack.main(["--check", "--root", str(tmp_path)]) == 1


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR", "the icon is not a PNG"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def test_the_plugin_icon_is_one_source_file_and_a_square_png_the_directory_accepts() -> None:
    # `claude plugin validate --profile directory` (ICON_MISSING): a square PNG or JPEG, 512 to 2048 px on each side,
    # under 2 MB. The owner confirms the picture, so it is a single file to swap: `pack/plugin-icon.png`.
    assets = pack.assets()
    assert list(assets) == ["plugin/icon.png"]
    data = assets["plugin/icon.png"]
    assert data == (Path(pack.__file__).parent / "plugin-icon.png").read_bytes()
    width, height = _png_size(data)
    assert width == height and 512 <= width <= 2048
    assert len(data) < 2 * 1024 * 1024


def test_the_claude_manifest_names_the_icon_that_is_in_the_plugin_folder() -> None:
    files = pack.render()
    manifest = json.loads(files["plugin/.claude-plugin/plugin.json"])
    assert manifest["icon"] == "./icon.png"
    assert (ROOT / "plugin" / manifest["icon"]).read_bytes() == pack.assets()["plugin/icon.png"]
    # The key is Claude Code's; the Codex manifest and the marketplace entry have their own schemas and keep to the
    # keys they were written for.
    assert "icon" not in json.loads(files["plugin/.codex-plugin/plugin.json"])
    assert all("icon" not in entry for entry in json.loads(files[".claude-plugin/marketplace.json"])["plugins"])


def test_the_plugins_dot_claude_plugin_folder_holds_only_the_manifest() -> None:
    # "Put only the manifest inside `.claude-plugin/`. Everything else goes at the plugin's top level"
    # (claude.com/docs/plugins/build.md, "Folder layout"). The icon is taken once and cannot be changed, so it sits
    # where the reference puts files. The tree is checked too: a file the pack no longer writes would stay there.
    written = [*pack.render(), *pack.assets()]
    assert [p for p in written if p.startswith("plugin/.claude-plugin/")] == ["plugin/.claude-plugin/plugin.json"]
    assert sorted(f.name for f in (ROOT / "plugin" / ".claude-plugin").iterdir()) == ["plugin.json"]


LISTING_URL_KEYS = ("documentationUrl", "supportUrl", "privacyPolicyUrl", "termsOfServiceUrl")


def test_the_claude_manifest_links_the_pages_the_directory_listing_shows() -> None:
    # Anthropic's directory reads these fields of `plugin.json` for the listing (code.claude.com/docs/en/plugins/
    # manifest-reference.md, "Directory listing fields"). Each points at a page that already exists: the docs and the
    # issue tracker are the package's own URLs, the privacy page is the site's. There is no terms page, so no such key.
    files = pack.render()
    manifest = json.loads(files["plugin/.claude-plugin/plugin.json"])
    urls = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["urls"]
    assert manifest["documentationUrl"] == urls["Documentation"]
    assert manifest["supportUrl"] == urls["Issues"]
    assert manifest["privacyPolicyUrl"] == f"{pack.HOMEPAGE}/privacy"
    assert "termsOfServiceUrl" not in manifest
    assert all(value.startswith("https://") for key, value in manifest.items() if key in LISTING_URL_KEYS)
    # Claude Code ignores them at load time, and `claude plugin validate` reports them as unknown in a marketplace
    # entry; the Codex manifest has a schema of its own.
    assert not set(LISTING_URL_KEYS) & set(json.loads(files["plugin/.codex-plugin/plugin.json"]))
    entries = json.loads(files[".claude-plugin/marketplace.json"])["plugins"]
    assert all(not set(LISTING_URL_KEYS) & set(entry) for entry in entries)


def test_every_agent_asks_for_english_queries() -> None:
    for agent in pack.agents():
        assert "English" in agent.method


def test_agents_ask_only_for_kinds_the_search_offers_and_the_two_who_weigh_options_ask_for_decisions() -> None:
    offered = {"decision", "changelog"}
    asked = {agent.name: set(re.findall(r'kind="([^"]*)"', agent.method)) for agent in pack.agents()}
    for name, kinds in asked.items():
        assert kinds <= offered, f"{name} asks for {kinds - offered}"
    # Why a project chose its approach, and what it turned down, is in its decision records.
    assert "decision" in asked["design-explorer"]
    assert "decision" in asked["prior-art-researcher"]


def _launcher_words(files: dict[str, str]) -> list[str]:
    """The package every launcher in the plugin runs: the second word of each `uvx` command, and the first argument of
    the MCP server's."""
    hooks = json.loads(files["plugin/hooks/hooks.json"])["hooks"]
    commands = [h["command"] for event in hooks.values() for e in event for h in e["hooks"]]
    servers = [
        json.loads(files[name])["mcpServers"]["engineering-corpus"] for name in ("plugin/.mcp.json", "plugin/mcp.json")
    ]
    return [shlex.split(command)[1] for command in commands] + [server["args"][0] for server in servers]


def test_every_launcher_in_the_plugin_runs_the_exact_version_of_the_package(monkeypatch: pytest.MonkeyPatch) -> None:
    # The Claude plugin directory holds a plugin whose `uvx` launcher runs whatever version is newest; the pin is
    # rendered from the package's own version, so a release that changes the version changes the pins with it.
    assert set(_launcher_words(pack.render())) == {f"engineering-corpus=={__version__}"}
    monkeypatch.setattr(pack, "__version__", "9.8.7")
    assert set(_launcher_words(pack.render())) == {"engineering-corpus==9.8.7"}


def test_the_plugin_readme_says_what_the_plugin_runs_sends_and_fetches(monkeypatch: pytest.MonkeyPatch) -> None:
    # The directory shows this file as the listing and its security scan looks for behaviour that is not disclosed.
    readme = pack.render()["plugin/README.md"]
    prose = re.sub(r"```.*?```", "", readme, flags=re.DOTALL)
    assert len(prose.split()) >= 40
    for disclosed in (
        f"uvx engineering-corpus=={__version__}",
        "github.com",
        "api.github.com",
        "GH_TOKEN",
        "Hugging Face",
        "ENGINEERING_CORPUS_WRITE_HOOK",
        "not legal advice",
        "no telemetry",
    ):
        assert disclosed in readme, disclosed
    assert "X.Y.Z" not in readme and "{version}" not in readme
    monkeypatch.setattr(pack, "__version__", "9.8.7")
    assert "uvx engineering-corpus==9.8.7" in pack.render()["plugin/README.md"]


def test_the_plugin_readme_shows_how_to_install_the_plugin_from_this_repo() -> None:
    # The directory's validator asks for an install line; the two commands are the ones the marketplace manifest
    # makes true.
    files = pack.render()
    marketplace = json.loads(files[".claude-plugin/marketplace.json"])
    [plugin] = marketplace["plugins"]
    repository = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]["repository"]
    owner_repo = repository.removeprefix("https://github.com/")
    readme = files["plugin/README.md"]
    assert f"claude plugin marketplace add {owner_repo}\n" in readme
    assert f"claude plugin install {plugin['name']}@{marketplace['name']}\n" in readme


_SOURCE = (
    "---\nname: probe\ntitle: probe agent\ndescription: Use for a probe.\nargument: question\n"
    "hint: A question\ntools: corpus_search, corpus_read\n{extra}---\n## Method\n\nLook.\n"
)


def _probe(extra: str = "") -> pack.Agent:
    return pack._parse(_SOURCE.format(extra=extra), "probe.md")


def test_an_agent_source_may_set_a_turn_limit_and_an_effort_level() -> None:
    plain = _probe()
    assert (plain.max_turns, plain.effort) == (None, None)
    limited = _probe("max_turns: 40\neffort: medium\n")
    assert (limited.max_turns, limited.effort) == (40, "medium")
    assert _probe("effort: xhigh\n").effort == "xhigh" and _probe("max_turns: 1\n").max_turns == 1


@pytest.mark.parametrize("value", ["0", "-3", "forty", "41.5", "", "201", "4 0"])
def test_a_turn_limit_must_be_a_whole_number_from_one_to_two_hundred(value: str) -> None:
    with pytest.raises(ValueError, match="max_turns must be a whole number from 1 to 200"):
        _probe(f"max_turns: {value}\n")


@pytest.mark.parametrize("value", ["turbo", "", "Medium", "0", "medium high"])
def test_an_effort_level_must_be_one_claude_code_knows(value: str) -> None:
    with pytest.raises(ValueError, match="effort must be one of low, medium, high, xhigh, max"):
        _probe(f"effort: {value}\n")


def test_other_frontmatter_keys_are_still_refused() -> None:
    with pytest.raises(ValueError, match="frontmatter keys"):
        _probe("model: opus\n")


def test_a_subagent_carries_the_limit_and_effort_in_the_words_claude_code_reads() -> None:
    # The source says `max_turns`; Claude Code reads `maxTurns`. A source file copied into a plugin by hand would be
    # ignored.
    head = pack._subagent(_probe("max_turns: 40\neffort: medium\n")).split("\n---\n", 1)[0].splitlines()
    assert head[0] == "---" and head[1] == "name: probe"
    assert head[-2:] == ["maxTurns: 40", "effort: medium"]
    assert "max_turns" not in "\n".join(head)
    assert pack._subagent(_probe("effort: low\n")).split("\n---\n", 1)[0].splitlines()[-1] == "effort: low"
    plain = pack._subagent(_probe())
    assert "maxTurns" not in plain and "effort" not in plain


def test_the_limit_and_effort_go_to_the_subagent_only() -> None:
    agent = _probe("max_turns: 40\neffort: medium\n")
    assert pack._skill(agent) == pack._skill(_probe())
    assert pack.prompt_text(agent, "q") == pack.prompt_text(_probe(), "q")


def test_no_shipped_agent_sets_a_limit_or_effort_until_the_comparison_says_so() -> None:
    # The keys are supported with no value set; the day one is set, this test and the pack change together.
    assert [agent.name for agent in pack.agents() if agent.max_turns is not None or agent.effort is not None] == []
    assert not any("maxTurns" in text or "\neffort:" in text for text in pack.render().values())


def test_the_instructions_give_the_reason_to_translate_a_query_and_no_unsourced_figure() -> None:
    reason = "the corpus and the embedding model are English, so a query in another language can match worse."
    assert pack.instructions().splitlines()[6].startswith(f"Translating pays: {reason}")


def test_the_plugin_is_described_as_what_it_is_now() -> None:
    files = pack.render()
    # The Claude Code manifest and the marketplace entry say it is for Claude Code; the Codex manifest is read in
    # Codex's own plugin list and does not.
    descriptions = {json.loads(files["plugin/.claude-plugin/plugin.json"])["description"]}
    [marketplace] = json.loads(files[".claude-plugin/marketplace.json"])["plugins"]
    descriptions.add(marketplace["description"])
    [description] = descriptions
    codex = json.loads(files["plugin/.codex-plugin/plugin.json"])["description"]
    assert description.startswith("Seven read-only research agents for Claude Code")
    assert codex == description.replace(" for Claude Code", "") and "Claude" not in codex
    assert len(description) <= 300
    assert "Licence-aware code search" not in description

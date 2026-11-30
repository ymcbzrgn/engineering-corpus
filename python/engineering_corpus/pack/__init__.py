"""The corpus agent pack: seven read-only agents and the server's instructions, kept here in one place.

`render()` turns them into every layer a client reads: Agent Skills (`skills/<name>/SKILL.md`) at the repo root, and
the plugin folder `plugin/` with its own skills, the Claude Code subagents (`agents/<name>.md`), the Claude Code and
Codex manifests, the hooks and `.mcp.json`; the marketplace file at the repo root points at that folder, so an
install copies only the plugin's files. `corpus serve` reads the same files for its instructions and its prompts.
`python -m engineering_corpus.pack` writes the rendered files at the repo root; `--check` exits 1 when one is stale,
and a test does the same. `--data-dir` pins a data folder into a copy of the plugin, as an eval needs.
"""

import argparse
import json
import shlex
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from engineering_corpus import __version__

NAME = "engineering-corpus"
# The folder the marketplace entry installs: the plugin and nothing else of this repo.
PLUGIN = "plugin"
# The listing icon: one source file in this folder, copied into the plugin. Swap the file and run the pack to change it.
# The directory takes a square PNG or JPEG of 512 to 2048 px a side under 2 MB, and uses it as the listing's icon only
# the first time the plugin is saved or submitted there.
ICON_SOURCE = "plugin-icon.png"
# At the plugin's top level: the plugin folder reference allows only the manifest inside `.claude-plugin/`.
ICON = "icon.png"
DESCRIPTION = (
    "Seven read-only research agents for Claude Code that study how open-source projects solved your problem and "
    "cite every source: repo, commit, lines and license class."
)
# The Codex manifest is read in Codex's own plugin list, so it does not say "for Claude Code".
CODEX_DESCRIPTION = (
    "Seven read-only research agents that study how open-source projects solved your problem and "
    "cite every source: repo, commit, lines and license class."
)
# The portable format Copilot CLI, VS Code and the awesome-copilot list read: a root `plugin.json` and `mcp.json` that
# name this schema version (https://agent-plugins.org/specification, 1.0.0). Their schemas are closed; the Claude and
# Codex manifests are kept.
AGENT_PLUGINS_SCHEMAS = "https://agent-plugins.org/schemas/1.0.0"
HOMEPAGE = "https://engineeringcorpus.com"
REPOSITORY = "https://github.com/ymcbzrgn/engineering-corpus"
# The pages the directory listing links to (its `plugin.json` fields): the package's own documentation and issue
# tracker URLs (pyproject.toml), and the site's privacy page. There is no terms page, so no terms field.
DOCUMENTATION_URL = f"{HOMEPAGE}/docs/"
SUPPORT_URL = f"{REPOSITORY}/issues"
PRIVACY_URL = f"{HOMEPAGE}/privacy"
KEYWORDS = [
    "code-search",
    "mcp",
    "mcp-server",
    "ai-agents",
    "claude-code",
    "codex",
    "rag",
    "license",
    "prior-art",
    "open-source",
]
# Read-only local tools a subagent may use beside the corpus tools.
LOCAL_TOOLS = ("Read", "Grep", "Glob")
# The two optional frontmatter keys of an agent source, which only a Claude Code subagent carries: a cap on the
# turns it may take, and the thinking effort it runs at whatever the user's session uses. Neither is set by a shipped
# agent until a measured comparison says which value keeps the page's quality.
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MAX_TURNS = 200


@dataclass(frozen=True)
class Agent:
    name: str
    title: str
    description: str
    argument: str
    hint: str
    tools: tuple[str, ...]
    method: str
    max_turns: int | None = None
    effort: str | None = None


def _source() -> resources.abc.Traversable:
    return resources.files(__package__)


def _parse(text: str, origin: str) -> Agent:
    head, sep, body = text.removeprefix("---\n").partition("\n---\n")
    if not text.startswith("---\n") or not sep:
        raise ValueError(f"{origin}: expected frontmatter between --- lines")
    fields: dict[str, str] = {}
    for line in head.splitlines():
        key, colon, value = line.partition(":")
        if not colon:
            raise ValueError(f"{origin}: not a 'key: value' line: {line!r}")
        fields[key.strip()] = value.strip()
    required = {"name", "title", "description", "argument", "hint", "tools"}
    optional = {"max_turns", "effort"}
    if not required <= set(fields) <= required | optional:
        raise ValueError(
            f"{origin}: frontmatter keys must be {sorted(required)}, and may add {sorted(optional)}; "
            f"got {sorted(fields)}"
        )
    tools = tuple(tool.strip() for tool in fields["tools"].split(",") if tool.strip())
    return Agent(
        name=fields["name"],
        title=fields["title"],
        description=fields["description"],
        argument=fields["argument"],
        hint=fields["hint"],
        tools=tools,
        method=body.strip() + "\n",
        max_turns=_turn_limit(fields.get("max_turns"), origin),
        effort=_effort(fields.get("effort"), origin),
    )


def _turn_limit(value: str | None, origin: str) -> int | None:
    """The source's `max_turns`: plain ASCII digits, from 1 to MAX_TURNS, so a typo cannot lift the cap."""
    if value is None:
        return None
    if not (value.isascii() and value.isdigit()) or not 1 <= int(value) <= MAX_TURNS:
        raise ValueError(f"{origin}: max_turns must be a whole number from 1 to {MAX_TURNS}, got {value!r}")
    return int(value)


def _effort(value: str | None, origin: str) -> str | None:
    if value is not None and value not in EFFORTS:
        raise ValueError(f"{origin}: effort must be one of {', '.join(EFFORTS)}, got {value!r}")
    return value


# The order agents are listed in: prompts, skills and the plugin follow it.
ORDER = (
    "prior-art-researcher",
    "corpus-miner",
    "design-explorer",
    "usage-finder",
    "provenance-guard",
    "precedent-reviewer",
    "test-scout",
)


def agents() -> tuple[Agent, ...]:
    """The pack's agents, in ORDER."""
    folder = _source() / "agents"
    found = {}
    for entry in folder.iterdir():
        if entry.name.endswith(".md"):
            agent = _parse(entry.read_text(encoding="utf-8"), f"pack/agents/{entry.name}")
            found[agent.name] = agent
    if set(found) != set(ORDER):
        raise ValueError(f"pack/agents must hold exactly {ORDER}, found {sorted(found)}")
    return tuple(found[name] for name in ORDER)


def instructions() -> str:
    """The server's instructions, sent to every client at connection (Claude Code keeps 4,096 characters)."""
    return (_source() / "instructions.md").read_text(encoding="utf-8").strip()


def prompt_text(agent: Agent, value: str) -> str:
    """What the agent's MCP prompt says, with the user's `value` for its one argument."""
    return f"Act as the Engineering Corpus {agent.title}.\n\n{agent.hint}: {value}\n\n{agent.method}"


def _skill(agent: Agent) -> str:
    return (
        f"---\nname: {agent.name}\ndescription: {json.dumps(agent.description)}\n---\n\n"
        f"# {agent.title}\n\n"
        "Needs the Engineering Corpus MCP server, whose tools are named `corpus_*` "
        "(`uvx engineering-corpus serve`).\n\n"
        f"{agent.method}"
    )


def _subagent(agent: Agent) -> str:
    # A tool reaches a subagent as mcp__<server>__<tool> when the user added the server, and as
    # mcp__plugin_<plugin>_<server>__<tool> when this plugin started it; list both so either works.
    names = [*LOCAL_TOOLS]
    for tool in agent.tools:
        names += [f"mcp__{NAME}__{tool}", f"mcp__plugin_{NAME}_{NAME}__{tool}"]
    # Claude Code reads `maxTurns` and `effort` from a subagent's frontmatter; `max_turns` is only the source's word.
    limits = "".join(
        [
            f"maxTurns: {agent.max_turns}\n" if agent.max_turns is not None else "",
            f"effort: {agent.effort}\n" if agent.effort is not None else "",
        ]
    )
    return (
        f"---\nname: {agent.name}\ndescription: {json.dumps(agent.description)}\ntools: {', '.join(names)}\n"
        f"{limits}---\n\n"
        f"You are the Engineering Corpus {agent.title}. You only read: never edit files or run commands.\n\n"
        f"{agent.method}"
    )


def _json(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def _launcher() -> str:
    """What `uvx` runs: this package at exactly this version. The Claude plugin directory holds a plugin whose launcher
    takes whatever version is newest, and a pin that is rendered from the version moves with each release."""
    return f"{NAME}=={__version__}"


def _plugin_readme() -> str:
    """The README the directory shows as the plugin's listing: what the plugin runs, sends and fetches."""
    return (_source() / "plugin-readme.md").read_text(encoding="utf-8").replace("X.Y.Z", __version__)


def _hook(event: str, pinned: list[str]) -> dict[str, object]:
    # The engine loads its model only when the trigger fires; the timeout covers that load on a slow machine.
    return {"type": "command", "command": shlex.join(["uvx", _launcher(), "hook", event, *pinned]), "timeout": 30}


def assets() -> dict[str, bytes]:
    """The binary files the pack writes beside `render()`'s text, by their path from the repo root."""
    return {f"{PLUGIN}/{ICON}": (_source() / ICON_SOURCE).read_bytes()}


def render(data_dir: Path | None = None) -> dict[str, str]:
    """Every rendered file, by its path from the repo root.

    The server and the hooks use the CLI's data folder, the one `corpus index` fills, unless `data_dir` pins another:
    an eval's sandbox has a HOME and an environment of its own (evals/README.md).
    """
    pinned = ["--data-dir", str(data_dir)] if data_dir else []
    pack = agents()
    author = {"name": "Engineering Corpus", "url": HOMEPAGE}
    plugin = {
        "name": NAME,
        "version": __version__,
        "description": DESCRIPTION,
        "author": author,
        "homepage": HOMEPAGE,
        "repository": REPOSITORY,
        "license": "MIT",
        "keywords": KEYWORDS,
        "mcpServers": "./.mcp.json",
    }
    # Agent Skills for the agents that read `skills/` at the repo root (Codex, Cursor, Copilot, Gemini CLI).
    files = {f"skills/{a.name}/SKILL.md": _skill(a) for a in pack}
    # The plugin is its own folder: a marketplace entry copies its whole `source` into every user's plugin cache, so
    # "./" would copy the engine repo. Everything the plugin needs is rendered here, inside `plugin/`.
    files |= {f"{PLUGIN}/skills/{a.name}/SKILL.md": _skill(a) for a in pack}
    files |= {f"{PLUGIN}/agents/{a.name}.md": _subagent(a) for a in pack}
    listing = {
        "icon": f"./{ICON}",
        "documentationUrl": DOCUMENTATION_URL,
        "supportUrl": SUPPORT_URL,
        "privacyPolicyUrl": PRIVACY_URL,
    }
    files[f"{PLUGIN}/.claude-plugin/plugin.json"] = _json({**plugin, **listing})
    files[".claude-plugin/marketplace.json"] = _json(
        {
            "$schema": "https://code.claude.com/schemas/marketplace.json",
            "name": NAME,
            "description": DESCRIPTION,
            "owner": author,
            "plugins": [
                {**{k: plugin[k] for k in ("name", "description", "license", "keywords")}, "source": f"./{PLUGIN}"}
            ],
        }
    )
    files[f"{PLUGIN}/.codex-plugin/plugin.json"] = _json(
        {**plugin, "description": CODEX_DESCRIPTION, "skills": "./skills/"}
    )
    # The portable manifest names no client, so its description is the Codex one. Component locations are fixed by the
    # format (`skills/`, `mcp.json`), so it carries no path field; a root manifest of this kind takes precedence over
    # `.claude-plugin/plugin.json` in Copilot CLI, and Claude Code keeps reading its own.
    files[f"{PLUGIN}/plugin.json"] = _json(
        {
            "$schema": f"{AGENT_PLUGINS_SCHEMAS}/plugin.schema.json",
            **{key: plugin[key] for key in ("name", "version")},
            "description": CODEX_DESCRIPTION,
            **{key: plugin[key] for key in ("author", "homepage", "repository", "license", "keywords")},
        }
    )
    files[f"{PLUGIN}/hooks/hooks.json"] = _json(
        {
            "description": (
                "Engineering Corpus hooks: a provenance note when a prompt holds a code block of 12 or more "
                "non-blank lines, fenced or not, and, only with ENGINEERING_CORPUS_WRITE_HOOK=on, prior art when "
                "Claude Code writes a new code file of 10 or more non-blank lines. Each speaks at most 3 times a "
                "session; ENGINEERING_CORPUS_HOOKS=off silences both."
            ),
            "hooks": {
                "PreToolUse": [{"matcher": "Write", "hooks": [_hook("write", pinned)]}],
                "UserPromptSubmit": [{"hooks": [_hook("prompt", pinned)]}],
            },
        }
    )
    server = {"command": "uvx", "args": [_launcher(), "serve", *pinned]}
    files[f"{PLUGIN}/.mcp.json"] = _json({"mcpServers": {NAME: server}})
    files[f"{PLUGIN}/mcp.json"] = _json(
        {"$schema": f"{AGENT_PLUGINS_SCHEMAS}/mcp.schema.json", "mcpServers": {NAME: {"type": "stdio", **server}}}
    )
    files[f"{PLUGIN}/README.md"] = _plugin_readme()
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engineering_corpus.pack", description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path("."), help="the repo root (default: .)")
    parser.add_argument("--check", action="store_true", help="exit 1 if a rendered file is missing or stale")
    parser.add_argument(
        "--data-dir",
        type=lambda value: Path(value).expanduser().resolve(),
        help="pin this data folder into the server's and the hooks' commands (a copy for an eval)",
    )
    args = parser.parse_args(argv)
    stale = []
    for path, text in render(args.data_dir).items():
        target = args.root / path
        current = target.read_text(encoding="utf-8") if target.is_file() else None
        if current == text:
            continue
        stale.append(path)
        if not args.check:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
    for path, data in assets().items():
        target = args.root / path
        if target.is_file() and target.read_bytes() == data:
            continue
        stale.append(path)
        if not args.check:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    if args.check and stale:
        print("stale: " + ", ".join(stale) + " (run `python -m engineering_corpus.pack`)")
        return 1
    for path in stale:
        print(f"wrote {path}")
    return 0

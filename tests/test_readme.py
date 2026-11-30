"""The README is the page most people read first, so what it says has to stay true: every command it shows parses,
every install channel names something this repo ships, the platform statement matches the wheels the release builds, and
the list of places the engine reaches the network cannot go stale. (The links that carry the clients' install links, the
registry's ownership marker and the Docker port are pinned by `test_install_links`, `test_mcp_registry` and
`test_public_repo`.)"""

import json
import re
import shlex
import tomllib
from pathlib import Path

import pytest

from engineering_corpus import cli, install_links

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
PROSE = " ".join(README.split())  # one line per paragraph: a sentence may wrap anywhere
WORKFLOW = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
CARGO = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
SUBCOMMANDS = "index|remove|search|serve|demo|eval|bench|chunks|hook|stars"
# How a reader starts the engine: the package runners, the checkout's `uv run`, the installed `corpus`, the image.
# What follows is read up to the end of the line, a closing backtick, a pipe or a comment.
RUNNER = r"(?:uvx engineering-corpus(?:@\S+)?|npx -y engineering-corpus|uv run corpus|(?<![\w/.-])corpus|ghcr\.io/\S+)"
COMMAND = re.compile(rf"{RUNNER}\s+({SUBCOMMANDS})\b([^\n`|#]*)")


def _commands() -> list[tuple[str, list[str]]]:
    return [(found.group(1), shlex.split(found.group(2))) for found in COMMAND.finditer(README)]


def test_every_command_the_readme_shows_is_one_the_cli_accepts() -> None:
    commands = _commands()
    assert len(commands) >= 15, "the pattern no longer finds the README's commands"
    for subcommand, arguments in commands:
        if not arguments:  # a bare mention in prose (`corpus index`, `corpus search`): the subcommand must exist
            assert subcommand in SUBCOMMANDS.split("|")
            continue
        try:
            cli._parser().parse_args([subcommand, *arguments])
        except SystemExit:
            pytest.fail(f"the CLI refuses the README's `{subcommand} {shlex.join(arguments)}`")


def test_the_readme_shows_each_command_of_the_quickstart() -> None:
    shown = {subcommand for subcommand, _ in _commands()}
    assert {"demo", "search", "stars", "index", "serve", "remove"} <= shown


def test_every_flag_the_readme_names_in_prose_is_one_the_cli_has() -> None:
    parser = cli._parser()
    subparsers = next(action for action in parser._actions if action.choices).choices
    known = {option for sub in subparsers.values() for action in sub._actions for option in action.option_strings}
    named = set(re.findall(r"`(--[a-z][a-z-]*)`", README))
    assert named, "the README names no flags in code spans any more"
    assert named <= known, sorted(named - known)


def test_the_install_table_names_what_the_repo_ships() -> None:
    # v0.1's table shows the four channels the release proves: uv, the two plugins and Docker. npm and Homebrew
    # are shipped but left out of the README on purpose, so they must not come back unproven.
    assert "`uvx engineering-corpus serve`" in README and "`uv tool install engineering-corpus`" in README
    # The one `brew install` the page may carry is Betterleaks': the engine's own install line for the scanner it needs.
    assert "npx" not in README and "brew install" not in README.replace("brew install betterleaks", "")
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    image = next(p["identifier"] for p in server["packages"] if p["registryType"] == "oci").rsplit(":", 1)[0]
    assert f"docker pull {image}" in README and f'image="{image}"' in WORKFLOW
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    repository = CARGO["repository"].removeprefix("https://github.com/")
    plugin = f"{market['plugins'][0]['name']}@{market['name']}"
    assert f"claude plugin marketplace add {repository}" in README and f"claude plugin install {plugin}" in README
    assert f"codex plugin marketplace add {repository}" in README and f"codex plugin add {plugin}" in README
    # The Homebrew formula still ships (the release attaches it), though the README does not name it: `brew install
    # <user>/tap/<formula>` reads the repository `<user>/homebrew-tap`, and the formula is ours.
    formula = ROOT / "packaging" / "homebrew"
    assert "ymcbzrgn/homebrew-tap" in (formula / "render.py").read_text(encoding="utf-8")
    assert (formula / "engineering-corpus.rb.in").is_file()


# (chunks, seconds) of the five public repos timed on 2026-11-13: an Apple M2 with 16 GB, CPU only, one `corpus index`
# run each into a fresh data folder, the clone already made. itsdangerous, markitdown, fmt, MoneyPrinterTurbo, rtk.
TIMED = ((85, 51), (583, 410), (1122, 915), (2298, 1990), (5448, 4147))


def test_the_first_run_paragraph_states_figures_that_follow_from_the_timed_repos() -> None:
    found = re.search(r"Expect minutes for a small repo.*?(?=\n\n)", README, re.DOTALL)
    assert found, "the README has no paragraph on how long the first index takes"
    paragraph = " ".join(found.group(0).split())
    large = [(chunks, seconds) for chunks, seconds in TIMED if chunks > 500]
    rate = sum(chunks for chunks, _ in large) / sum(seconds for _, seconds in large)
    assert "On a 16 GB Apple M2 Mac" in paragraph and "for a repo of more than 500 chunks" in paragraph
    assert f"about {rate:.2f} chunks a second" in paragraph
    assert f"1,000 chunks take about {1000 / rate / 60:.0f} minutes" in paragraph
    assert f"10,000 chunks take about {10000 / rate / 3600:.1f} hours" in paragraph
    chunks, seconds = max(TIMED)
    assert f"the largest repo timed had {chunks:,} chunks and took {seconds / 60:.0f} minutes" in paragraph
    # The 10,000-chunk figure is arithmetic on the rate, and the page says so.
    assert "calculated from the rate" in paragraph
    assert "https://engineeringcorpus.com/docs/faq#how-long-does-the-first-index-take" in paragraph
    index_block = README.index("uvx engineering-corpus index corpus.toml")
    assert (
        index_block < README.index("Expect minutes for a small repo") < README.index("To start from your stars instead")
    )


def test_every_link_in_the_readme_is_absolute_because_pypi_shows_this_file_away_from_the_repo() -> None:
    # A relative link such as `](LICENSING.md)` is a 404 on PyPI, which renders this file as the package's page.
    targets = re.findall(r"\]\(([^)\s]+)\)", README)
    assert len(targets) >= 15, "the pattern no longer finds the README's links"
    assert [target for target in targets if not re.match(r"(?:[a-z][a-z0-9+.-]*:|#)", target, re.IGNORECASE)] == []


def test_the_cursor_link_has_a_plain_command_beside_it_because_pypi_drops_that_link() -> None:
    # PyPI's sanitizer removes `cursor://` links, so "Add to Cursor" is plain text there.
    (line,) = [line for line in README.splitlines() if "[Add to Cursor](cursor://" in line]
    assert "`uvx engineering-corpus serve`" in line
    assert "MCP settings" in line


def test_the_python_the_readme_asks_for_is_the_packages() -> None:
    minimum = PROJECT["requires-python"].removeprefix(">=")
    assert f"Python {minimum} or newer" in PROSE


def test_the_platform_statement_matches_the_wheels_the_release_builds() -> None:
    for platform in ("linux-x86_64", "linux-aarch64", "macos-arm64", "windows-x64"):
        assert f'"name":"{platform}"' in WORKFLOW
    assert "Linux x86_64 and aarch64" in PROSE and "macOS on Apple silicon and Windows x64" in PROSE
    # No Intel Mac wheel in v0.1, and the Quickstart says an Intel Mac gets no wheel: the day one is built, this
    # fails until the README says otherwise.
    assert "x86_64-apple-darwin" not in WORKFLOW


def _quickstart() -> str:
    return README[README.index("## Quickstart") : README.index("## Install")]


def test_the_quickstart_names_the_machines_and_sends_every_other_to_docker() -> None:
    prose = " ".join(_quickstart().split())
    assert "an Apple silicon Mac, Linux on x86_64 or aarch64 with glibc 2.28 or newer, or Windows x64" in prose
    assert "On any other machine, use the [Docker image](#docker)." in prose
    assert "\n### Docker\n" in README


def test_the_quickstart_names_what_a_clean_machine_needs_before_the_first_index() -> None:
    prose = " ".join(_quickstart().split())
    # The demo clones with the system git (git.rs runs `git`), and `corpus index` stops without Betterleaks on the PATH
    # (secrets.rs): a stranger meets both on a clean machine, so the page says so before the command that fails.
    assert "You need [uv](https://docs.astral.sh/uv/), `git` on your `PATH`, and one of three kinds of machine" in prose
    assert "Indexing needs [Betterleaks](https://github.com/betterleaks/betterleaks) 1.x on your `PATH`" in prose
    assert "(on macOS, `brew install betterleaks`)" in prose
    assert prose.index("Indexing needs") < prose.index("uvx engineering-corpus index corpus.toml")
    secrets = (ROOT / "crates" / "corpus-core" / "src" / "secrets.rs").read_text(encoding="utf-8")
    assert "secret scanning needs Betterleaks 1.x" in secrets and "brew install" in secrets
    assert "https://engineeringcorpus.com/docs/limits" in README


def test_the_message_an_unsupported_machine_gets_follows_from_a_release_of_wheels_only() -> None:
    # The Quickstart quotes what uv and pip print on an Intel Mac, on Alpine (musl) and on Windows on Arm. That
    # holds while the release publishes wheels with these four tags and no source distribution: a machine with no
    # wheel then gets the resolver's refusal, not a build attempt. (Found by resolving `engineering-corpus` against
    # wheels of exactly these tags with uv 0.13.6 and pip 26.1, for the platforms the paragraph names.)
    # It also holds only while PyPI's 0.0.1 placeholder (a py3-none-any wheel and an sdist that print "version 0.1 is
    # not out yet") is yanked: unyanked, a machine with no wheel resolves the placeholder, and the message is that one
    # (reproduced with uv 0.13.6 and pip 26.1.1 on a local index). The release-day check is
    # `.github/scripts/check-placeholder-yanked.py`, pinned by tests/test_placeholder_yanked.py.
    checker = (ROOT / ".github" / "scripts" / "check-dist.sh").read_text(encoding="utf-8")
    assert "platforms=(manylinux_2_28_x86_64 manylinux_2_28_aarch64 macosx_11_0_arm64 win_amd64)" in checker
    assert "sdist" not in WORKFLOW and "sdist" not in checker
    prose = " ".join(_quickstart().split())
    assert "`has no wheels with a matching platform tag` (uv)" in prose
    assert "`No matching distribution found for engineering-corpus` (pip)" in prose
    for machine in ("an Intel Mac", "Alpine Linux", "Windows on Arm"):
        assert machine in prose


def test_the_quickstart_gives_the_plugin_commands_before_the_line_that_brings_the_tools_alone() -> None:
    # The plugins bring the seven agents; `claude mcp add` brings the tools and no agents.
    quickstart = _quickstart()
    claude, codex = quickstart.index("claude plugin install"), quickstart.index("codex plugin add")
    tools_only = quickstart.index("claude mcp add")
    assert claude < codex < tools_only
    assert "with no agents" in " ".join(quickstart.split())


def test_the_readme_and_architecture_list_every_place_the_engine_reaches_the_network() -> None:
    python = ROOT / "python" / "engineering_corpus"
    network = re.compile(
        r"^\s*(?:import|from)\s+(?:urllib\.request|urllib\.error|http\.client|httpx2?|requests|socket|aiohttp)", re.M
    )
    callers = {
        path.relative_to(python).as_posix() for path in python.rglob("*.py") if network.search(path.read_text("utf-8"))
    }
    # A new module that talks to the network has to be added here, and so to ARCHITECTURE.md's list, on purpose.
    # `bench/public.py` and `bench/tool_comparison.py` are the dev-only benchmarks of other tools, outside what a
    # user's engine does.
    assert callers == {"github.py", "bench/public.py", "bench/tool_comparison.py"}
    core = ROOT / "crates" / "corpus-core" / "src"
    reaching = {p.name for p in core.glob("*.rs") if re.search(r'hf_hub|Command::new\("git"\)', p.read_text("utf-8"))}
    assert reaching == {"embed.rs", "rerank.rs", "git.rs"}
    # The README's Network section lists the cases for a reader; ARCHITECTURE.md has the same list for the code.
    architecture = " ".join((ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8").split())
    section = architecture[architecture.index("The engine reaches the network in three places") :]
    section = section[: section.index(" ## ")]
    for named in ("git", "GitHub REST API", "`api.github.com`", "Hugging Face"):
        assert named in section, named
    # The README counts four cases; the benchmark's other tools are the fourth, and the page says so too.
    assert "`corpus bench`" in section and "`--tool`" in section
    assert "`bench/tool_comparison.py`" in section  # the by-hand comparison script names its own network use
    section = README[README.index("It reaches the network in four cases") :]
    section = section[: section.index("\n\n## ")]
    for named in ("GitHub API", "`api.github.com`", "`git`", "Hugging Face", "embedding model", "reranker"):
        assert named in section, named
    # `corpus bench`'s public tools are the fourth case: each choice of --tool but our own is named.
    tools = re.search(r'"--tool",\s*choices=\[([^\]]*)\]', (python / "cli.py").read_text("utf-8"))
    assert tools is not None
    for tool in re.findall(r'"([a-z-]+)"', tools.group(1)):
        if tool != "engineering-corpus":
            assert tool in section, tool
    # The token and the other hosts, each stated where a reader looks: `bench --tool github` sends the token to GitHub's
    # MCP host, and a `uvx` start makes uv ask PyPI (the engine itself never does).
    assert "api.githubcopilot.com" in (python / "bench" / "public.py").read_text("utf-8")
    for named in ("`api.githubcopilot.com`", "`pypi.org`", "`uvx`"):
        assert named in section, named
        assert named in architecture, named
    assert "never checks for updates over the network" in PROSE


def test_the_pages_name_every_place_the_github_token_is_read_and_every_host_it_goes_to() -> None:
    python = ROOT / "python" / "engineering_corpus"
    # A module reads the token when it names the variable alone, as a string; a message that mentions it does not count.
    reading = re.compile(r'"(?:GH|GITHUB)_TOKEN"')
    readers = {p.relative_to(python).as_posix() for p in python.rglob("*.py") if reading.search(p.read_text("utf-8"))}
    # A new reader has to be added here, and so to the Network section, on purpose.
    assert readers == {"cli.py", "bench/track_b.py"}
    # cli.py hands the token to three commands: `corpus stars`, the archive check of `corpus index` and
    # `corpus bench --tool github`.
    cli_text = (python / "cli.py").read_text("utf-8")
    assert len(re.findall(r"= _github_token\(\)", cli_text)) == 3
    hosts = {
        "github.py": re.search(r'^API = "https://([^/"]+)', (python / "github.py").read_text("utf-8"), re.MULTILINE),
        "bench/public.py": re.search(
            r'^GITHUB_URL = "https://([^/"]+)', (python / "bench" / "public.py").read_text("utf-8"), re.MULTILINE
        ),
    }
    assert {name: found.group(1) for name, found in hosts.items() if found} == {
        "github.py": "api.github.com",
        "bench/public.py": "api.githubcopilot.com",
    }
    section = README[README.index("It reaches the network in four cases") :]
    section = section[: section.index("\n\n## ")]
    bullets = [" ".join(bullet.split()) for bullet in section.split("\n- ")]
    # The bullet that scopes the token to the two API commands also says where else it goes.
    [scoped] = [bullet for bullet in bullets if "`corpus stars`" in bullet and "`GH_TOKEN`" in bullet]
    assert "`api.github.com`" in scoped and "`--tool github`" in scoped
    # The bullet for the benchmark's tools names the other host, and the recorder that reads the token too.
    [bench] = [bullet for bullet in bullets if "`corpus bench`" in bullet]
    assert "`api.githubcopilot.com`" in bench and "`GITHUB_TOKEN`" in bench
    for reader in sorted(readers - {"cli.py"}):
        assert "engineering_corpus." + reader.removesuffix(".py").replace("/", ".") in bench, reader
    # No page that names the token stops at one host: the plugin's README and ARCHITECTURE.md say both.
    for page in ("README.md", "ARCHITECTURE.md", "plugin/README.md", "python/engineering_corpus/pack/plugin-readme.md"):
        text = " ".join((ROOT / page).read_text(encoding="utf-8").split())
        if "GH_TOKEN" in text:
            assert "api.github.com" in text and "api.githubcopilot.com" in text, page


def test_the_first_screen_has_the_one_command_that_tries_the_product() -> None:
    # A visitor decides in the first screen: the intro, the links, then the command, before the example brief.
    first_screen = PROSE.split("## One brief", 1)[0]
    assert "```sh uvx engineering-corpus demo ```" in first_screen  # PROSE joins a fence's lines with spaces
    assert "needs no account and no key" in first_screen and "about 600 MB" in first_screen
    assert "[Quickstart](#quickstart)" in first_screen


def test_the_first_screen_runs_title_marker_badges_one_picture_the_claim_and_the_example_in_that_order() -> None:
    # Line 1 is the title and line 3 the registry's marker. Then the badges, one line each: the license, the package,
    # and the listing on Glama once it is live. Then one picture, the card the site shares, as a markdown image because
    # the picture test below fails on any `<img` outside a `<picture>`; its alt is short, like the other pictures'.
    # Then the claim in the owner's words, and the one example that shows it.
    lines = README.splitlines()
    assert lines[0] == "# Engineering Corpus" and lines[2].startswith("<!-- mcp-name: "), lines[:3]
    _title, _marker, badges, picture, claim, example, *_ = README.split("\n\n")
    repo = PROJECT["urls"]["Source"]
    glama = f"https://glama.ai/mcp/servers/{repo.removeprefix('https://github.com/')}"
    expected = [
        (f"https://img.shields.io/badge/license-{PROJECT['license']}-blue.svg", f"{repo}/blob/main/LICENSE"),
        (f"https://img.shields.io/pypi/v/{PROJECT['name']}.svg", f"https://pypi.org/project/{PROJECT['name']}/"),
        (f"{glama}/badges/score.svg", glama),
    ]
    found = [re.fullmatch(r"\[!\[[^\]]+\]\((\S+)\)\]\((\S+)\)", line) for line in badges.split("\n")]
    assert all(found), f"the badges are one linked image to a line, in the paragraph after the marker: {badges!r}"
    assert [(match.group(1), match.group(2)) for match in found if match] == expected[: len(found)]
    assert len(found) in (2, 3), "the licence and the package badges, then the Glama one only once it is live"
    card = re.fullmatch(r"\[!\[([^\]]+)\]\((\S+)\)\]\((\S+)\)", picture)
    assert card, f"the picture after the badges is one linked markdown image: {picture!r}"
    alt, image, target = card.groups()
    assert (image, target) == ("https://engineeringcorpus.com/og-en.png", "https://engineeringcorpus.com")
    assert 150 <= len(alt) <= 250 and len(re.findall(r"[.!?](?:\s|$)", alt)) <= 2, alt
    assert claim.startswith("Research agents that cite their sources. ")
    assert "inside the coding agent you already use" in claim and "The engine is MIT and runs on your machine" in claim
    assert example.startswith("On one question, the agent's page shows that deer-flow accepts")


def test_the_example_brief_says_which_index_it_ran_on_and_what_price_its_cost_is_at() -> None:
    # What a reader asks of one example: which index, and whose price is that. docs/example-brief.md says both. The 14
    # repos are the set the project tests comparisons on, 13 of them the repos of the held-out queries, so the README
    # must not call them a different set from the benchmark's.
    assert "against an index of 14 public repos, the set the project uses to test comparisons." in PROSE
    assert "a different set from the repos of the benchmark" not in PROSE
    assert "The run cost $3.68 at list prices." in PROSE
    assert "list price" in (ROOT / "docs" / "example-brief.md").read_text(encoding="utf-8")


def test_the_first_screen_does_not_say_memory_holds_nothing_about_real_projects() -> None:
    # A model's memory does hold some of what projects do; the claim is that it holds the general advice.
    assert "Memory holds nothing" not in PROSE
    assert "Memory holds the general advice. What each project chose is in its code, and the projects differ." in PROSE


def test_the_security_paragraph_states_the_defaults_the_code_has() -> None:
    defaults = cli._parser().parse_args(["serve"])
    assert (defaults.agent_files, defaults.host) == ("warn", "127.0.0.1")
    paragraph = PROSE[PROSE.index("## Security") : PROSE.index("## Limits")]
    assert (
        "follow `--agent-files`: `warn` serves them with a warning (the default), `include` serves them as they are, "
        "`exclude` hides them." in paragraph
    )
    for value in ("include", "warn", "exclude"):
        assert cli._parser().parse_args(["serve", "--agent-files", value]).agent_files == value
        assert f"`{value}`" in paragraph
    assert (
        "The HTTP server listens on 127.0.0.1, has no authentication unless you start it with `--token-file`, and "
        "refuses a non-loopback `--host` without `--token-file` or `--allow-remote-bind`" in paragraph
    )


def test_the_hosted_version_is_called_planned_in_the_limits_and_not_built_twice() -> None:
    assert "It does not exist yet" not in PROSE
    assert "If you insist on paying me, a hosted version is planned." in PROSE


def test_the_readme_says_what_stays_free_beside_the_hosted_version() -> None:
    sentence = (
        "Everything of ours that runs on your machine, the engine, the agents and every tool, stays MIT and free, "
        "and no feature moves to a paid tier; "
        "the hosted version would charge only for hosting and a ready-made large index."
    )
    assert f"If you insist on paying me, a hosted version is planned. {sentence}" in PROSE
    assert PROJECT["license"] == "MIT"


def test_a_reader_with_an_older_python_is_told_to_ask_uv_for_one_and_the_command_is_the_demo() -> None:
    # On a Python below the package's, uv finds no wheel to install (the 0.0.1 placeholder is yanked) and stops with
    # "No solution found when resolving tool dependencies"; `--python` makes uv use or download a newer one.
    minimum = PROJECT["requires-python"].removeprefix(">=")
    prose = " ".join(_quickstart().split())
    assert "No solution found when resolving tool dependencies" in prose and "only found `cp311` wheels" in prose
    assert f"your Python is older than {minimum}" in prose
    match = re.search(r"uvx --python (\d+\.\d+) engineering-corpus (demo)\n", _quickstart())
    assert match is not None
    assert tuple(map(int, match.group(1).split("."))) >= tuple(map(int, minimum.split(".")))
    assert cli._parser().parse_args([match.group(2)]).command == "demo"


def test_a_reader_with_an_older_python_is_told_the_same_flag_for_the_line_the_client_starts() -> None:
    # The client runs `uvx engineering-corpus serve`, which fails on an older Python as the demo does, and the client
    # shows only "Failed to connect": so each place that names that line says where `--python` goes.
    version = re.search(r"uvx --python (\d+\.\d+) engineering-corpus demo\n", _quickstart())
    assert version is not None
    clause = f"(on an older Python, put `--python {version.group(1)}` after `uvx`)"
    assert PROSE.count(clause) == 2
    assert f"`claude mcp add engineering-corpus -- uvx engineering-corpus serve` {clause}" in PROSE
    assert f"Each client starts the same command, `uvx engineering-corpus serve` {clause}:" in PROSE


def test_the_docker_section_shows_indexing_your_own_repos_into_the_volume_that_serve_reads() -> None:
    # The Docker image is the way in on the machines where `uvx ... index` cannot run, so the section has to show how
    # the slice file gets in: mounted into the working directory, and the index lands in the data folder's volume.
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    workdir = re.search(r"^WORKDIR (\S+)$", dockerfile, flags=re.MULTILINE)
    data = re.search(r"^ENV ENGINEERING_CORPUS_DATA=(\S+)$", dockerfile, flags=re.MULTILINE)
    assert workdir is not None and data is not None
    section = README[README.index("### Docker") : README.index("## The agents")]
    shape = r'^docker run -it --rm -v corpus:(\S+) -v "\$PWD/(\S+):(\S+):ro" ghcr\.io/\S+ index (\S+)$'
    line = re.search(shape, section, flags=re.MULTILINE)
    assert line is not None
    volume, host_file, mounted, argument = line.groups()
    assert volume == data.group(1) == "/data"  # the volume the demo and `serve --data-dir /data` use
    assert mounted == f"{workdir.group(1)}/{argument}" and host_file == argument  # the relative name the CLI is given
    assert "`/data/demo`" in section  # the demo keeps its own index apart, so the section names where it is


def _install_row(channel: str) -> str:
    return next(line for line in README.splitlines() if line.startswith(f"| {channel} |"))


def test_the_update_column_says_what_each_channel_needs_after_the_update() -> None:
    # `uvx ...@latest serve` would sit waiting for a client, so uv's cell refreshes with `--version`, which ends, and
    # says that the client starts the server again. `claude plugin update` says "restart required to apply". `codex
    # plugin marketplace upgrade` refreshes the marketplace's Git snapshots ("Refresh configured Git marketplace
    # snapshots"); nothing is known about an installed plugin following, so the cell says nothing about it.
    uv, claude, codex = _install_row("uv"), _install_row("Claude Code plugin"), _install_row("Codex plugin")
    with pytest.raises(SystemExit) as shown:
        cli.main(["--version"])
    assert shown.value.code == 0
    assert "`uvx engineering-corpus@latest --version`" in uv and "@latest serve" not in uv
    assert "restart your client" in uv and "uv tool upgrade engineering-corpus" in uv
    assert claude.endswith("`claude plugin update engineering-corpus`, then restart Claude Code |")
    assert codex.endswith("| `codex plugin marketplace upgrade` refreshes the marketplace's snapshot |")


def test_the_docker_advice_names_the_platform_the_image_is_built_for_and_sends_no_arm_machine_to_it() -> None:
    # The image installs the x86_64 wheel and the x64 Betterleaks, so it is linux/amd64 only. Docker Desktop on an Intel
    # Mac runs it as it is; whether an arm64 host runs it under emulation has not been run, so the README does not say.
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "_linux_x64.tar.gz" in dockerfile and "aarch64" not in dockerfile and "arm64" not in dockerfile
    prose = " ".join(_quickstart().split())
    assert "It is a linux/amd64 image" in prose
    sentences = [sentence for sentence in prose.split(". ") if "run the Docker image" in sentence]
    assert len(sentences) == 1 and "Intel Mac" in sentences[0]
    assert "Arm" not in sentences[0] and "arm64" not in sentences[0]
    assert "Windows on Arm and Alpine Linux on arm64 have neither a wheel nor an arm64 image" in prose


def test_where_the_python_flag_cannot_go_the_readme_says_so() -> None:
    # The plugins start `uvx engineering-corpus==<version> serve` themselves (plugin/.mcp.json), so the flag has no
    # place in what a user does; and the Cursor and VS Code links create an entry whose `args` begin with the package
    # name, so the flag goes in front of it.
    manifest = json.loads((ROOT / "plugin" / ".mcp.json").read_text(encoding="utf-8"))
    server = manifest["mcpServers"]["engineering-corpus"]
    assert server["command"] == "uvx" and server["args"][0].startswith("engineering-corpus==")
    assert install_links.server()["args"][0] == "engineering-corpus"
    version = re.search(r"uvx --python (\d+\.\d+) engineering-corpus demo\n", _quickstart())
    assert version is not None
    minimum = PROJECT["requires-python"].removeprefix(">=")
    plugins = (
        "The plugins start `uvx` themselves, so no flag can be added to them: "
        f"on a Python older than {minimum}, install a newer one first."
    )
    assert plugins in PROSE
    assert f'start its `args` with `"--python", "{version.group(1)}"`' in PROSE


def test_the_hand_search_names_the_demos_folder_and_the_default_one_as_the_cli_has_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The demo's own output is not what a reader gets by typing `corpus search` with no folder: the demo keeps its index
    # apart. The README and the CLI's "no repos are indexed" line (cli._searchable) must name the same folders.
    for name in ("ENGINEERING_CORPUS_DATA", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    home = str(Path.home())
    tilde = lambda folder: str(folder).replace(home, "~", 1)  # noqa: E731
    default, demo = tilde(cli.default_data_dir()), tilde(cli.DEMO_DATA)
    assert default == "~/.local/share/engineering-corpus" and demo == "~/.cache/engineering-corpus/demo"
    quickstart = " ".join(_quickstart().split())
    assert f"`search` reads your own data folder, `{default}`" in quickstart
    command = f"uvx engineering-corpus search 'verify an HMAC signature' --data-dir {demo}\n"
    assert command in _quickstart()
    arguments = cli._parser().parse_args(["search", "verify an HMAC signature", "--data-dir", str(cli.DEMO_DATA)])
    assert arguments.k == 8 and "It prints eight hits by default." in quickstart


DIAGRAMS = "https://engineeringcorpus.com/diagrams"
# The first `<source>` that matches wins: the phone pair, then the medium pair, then the wide pair, dark before light in
# each.
SOURCES = (
    ("(max-width: 560px) and (prefers-color-scheme: dark)", "{name}-phone-dark.svg"),
    ("(max-width: 560px) and (prefers-color-scheme: light)", "{name}-phone-light.svg"),
    ("(max-width: 860px) and (prefers-color-scheme: dark)", "{name}-medium-dark.svg"),
    ("(max-width: 860px) and (prefers-color-scheme: light)", "{name}-medium-light.svg"),
    ("(prefers-color-scheme: dark)", "{name}-dark.svg"),
    ("(prefers-color-scheme: light)", "{name}-light.svg"),
)


def test_the_pictures_come_in_three_widths_and_two_schemes_with_a_short_alt_and_a_text_version() -> None:
    # The first screen holds one picture, what an agent hands back; the section on how it works holds the other two, in
    # the order index, search. A viewer that follows the reader's colour scheme and width takes the matching `<source>`.
    # PyPI drops every `<source>` and shows the `<img>`, so that names the light file, for its white page. The `alt` is
    # short (150 to 250 characters, two sentences at most) and the same picture as text sits under each one in a
    # collapsed block, so a screen reader can move through it as a numbered list.
    first_screen = README[: README.index("## One brief")]
    how_it_works = README[README.index("## How it works") : README.index("## Quickstart")]
    units = re.findall(r"<picture>(.*?)</picture>(.*?</details>)", first_screen, re.DOTALL)
    assert len(units) == 1
    units += re.findall(r"<picture>(.*?)</picture>(.*?</details>)", how_it_works, re.DOTALL)
    assert len(units) == 3
    for name, (block, after) in zip(("rag-return", "rag-index", "rag-search"), units, strict=True):
        sources = re.findall(r"<source ([^>]*)>", block)
        assert sources == [f'media="{media}" srcset="{DIAGRAMS}/{file.format(name=name)}"' for media, file in SOURCES]
        (image,) = re.findall(r"<img [^>]*>", block)
        # PyPI drops every <source>: its fallback is the MEDIUM light file (a wide picture would shrink the type below
        # 9 px in PyPI's column).
        assert f'src="{DIAGRAMS}/{name}-medium-light.svg"' in image
        assert 'width="100%"' in image  # a wide picture is as wide as its column, on a phone as on a desktop
        alt = re.search(r' alt="([^"]*)"', image)
        assert alt is not None and 100 <= len(alt.group(1)) <= 300, alt
        details = re.match(
            r"\n\n<details>\n<summary>Text version</summary>\n\n(1\. .*?)\n\n</details>", after, re.DOTALL
        )
        assert details is not None, (
            f"{name}: the text version does not follow the picture as <details> with a blank line on each side of "
            "the list"
        )
        steps = details.group(1)
        # A child bullet of "10." needs 4 spaces, or it is not a child: the list falls apart into several lists
        # (checked with readme-renderer 46.0).
        assert not re.search(r"(?m)^ {1,3}[-*] ", steps), f"{name}: a child bullet is indented less than 4 spaces"
        assert len(re.findall(r"(?m)^\d+\. ", steps)) >= 6
        assert not re.search(r"(?m)^\d+\. (?:Beside the steps|Published figures)", steps), (
            f"{name}: the asides and the figures are bullets after the list, not numbered steps"
        )
        numbers = [int(n) for n in re.findall(r"(?m)^(\d+)\. ", steps)]
        assert numbers == list(range(1, len(numbers) + 1)), (
            f"{name}: only the steps are numbered, in order; asides and figures come after the list as bullets"
        )
    assert "<img" not in re.sub(r"<picture>.*?</picture>", "", README, flags=re.DOTALL)
    assert README.count("<details>") == 3 and README.count("</details>") == 3


def test_the_readme_names_the_core_tool_profile_with_the_costs_the_changelog_gives() -> None:
    section = PROSE[PROSE.index("## The tools") :]
    sentence = (
        "`corpus serve --tools core` serves only `corpus_search`, `corpus_read`, `corpus_grep` and `corpus_context`: "
        "their definitions cost about 3,200 tokens in a conversation, against about 9,200 for all twelve, and "
        "`--tools core,corpus_compare` adds a tool by name."
    )
    assert sentence in section
    assert all(f"`{name}`" in sentence for name in cli.CORE_TOOLS)
    unreleased = " ".join((ROOT / "CHANGELOG.md").read_text(encoding="utf-8").split())
    assert "about 3,200 tokens" in unreleased and "about 9,200 for all twelve" in unreleased  # the numbers are its own

"""Errors that say what to do (from the troubleshooting page): each failure prints what happened and the
command or value that fixes it, and a hint is only ever built from text that was validated first."""

from pathlib import Path
from typing import Any

import pytest

from engineering_corpus import cli
from engineering_corpus.intake import canonical_guess
from test_cli import ACME, CLICK, ITSDANGEROUS, _seed
from test_hostile_inputs import HEADERS, LISTING, call, http, said

pytestmark = pytest.mark.anyio

CANONICAL = "github.com/pallets/itsdangerous"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# What was typed, and the id it most likely meant.
GUESSES = {
    "owner and name": ("pallets/itsdangerous", CANONICAL),
    "capitals": ("github.com/Pallets/ItsDangerous", CANONICAL),
    "a URL": ("https://github.com/pallets/itsdangerous", CANONICAL),
    "a URL with capitals and .git": ("https://github.com/Pallets/ItsDangerous.git", CANONICAL),
    "a URL with www and a slash": ("http://www.github.com/pallets/itsdangerous/", CANONICAL),
    "a URL to a branch": ("https://github.com/pallets/itsdangerous/tree/main", CANONICAL),
    "a trailing slash": ("github.com/pallets/itsdangerous/", CANONICAL),
    "spaces around it": ("  pallets/itsdangerous ", CANONICAL),
}


@pytest.mark.parametrize("typed, meant", GUESSES.values(), ids=GUESSES)
def test_a_mistyped_repo_id_is_corrected_when_one_reading_makes_a_canonical_id(typed: str, meant: str) -> None:
    assert canonical_guess(typed) == meant


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "itsdangerous",
        CANONICAL,  # already canonical: nothing to correct
        "github.com/pallets",
        "https://gitlab.com/pallets/itsdangerous",
        "../../etc/passwd",
        "pallets/itsdangerous; rm -rf /",
        "pallets/" + "x" * 101,
        "-pallets/itsdangerous",
        "pallets/..",
    ],
)
def test_no_guess_is_made_where_none_reading_fits(typed: str) -> None:
    assert canonical_guess(typed) is None


TOOLS = {
    "corpus_search": lambda r: {"query": "q", "repos": [r]},
    "corpus_compare": lambda r: {"problem": "p", "repos": [r]},
    "corpus_explore": lambda r: {"question": "q", "repos": [r]},
    "corpus_read": lambda r: {"repo": r, "path": "a.py"},
    "corpus_grep": lambda r: {"repo": r, "pattern": "a"},
    "corpus_symbols": lambda r: {"name": "n", "repos": [r]},
    "corpus_references": lambda r: {"name": "n", "repos": [r]},
    "corpus_context": lambda r: {"name": "n", "repo": r},
    "corpus_package": lambda r: {"package": "serde", "repos": [r]},
    "corpus_usage": lambda r: {"package": "serde", "api": "get", "repos": [r]},
}


@pytest.mark.parametrize("typed", ["pallets/itsdangerous", "https://github.com/Pallets/ItsDangerous.git"])
@pytest.mark.parametrize("tool", TOOLS)
async def test_every_tool_names_the_id_a_mistyped_one_probably_meant(tool: str, typed: str) -> None:
    result, reached = await call(tool, TOOLS[tool](typed))
    assert result.is_error
    assert reached == []
    assert f"invalid repo id: {typed!r}; expected github.com/<owner>/<name>, lowercase" in said(result)
    assert f"did you mean {CANONICAL!r}?" in said(result)


@pytest.mark.parametrize("tool", TOOLS)
async def test_an_id_with_no_reading_gets_the_form_and_no_guess(tool: str) -> None:
    result, _ = await call(tool, TOOLS[tool]("itsdangerous"))
    assert "invalid repo id: 'itsdangerous'; expected github.com/<owner>/<name>, lowercase" in said(result)
    assert "did you mean" not in said(result)


# `corpus remove` takes only registered ids; a wrong one names the right one, or what is registered.
def remove(tmp_path: Path, *ids: str) -> int:
    return cli.main(["remove", *ids, "--data-dir", str(tmp_path)])


def test_remove_offers_the_registered_id_a_typo_was_close_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(tmp_path, CLICK, ITSDANGEROUS)
    assert remove(tmp_path, "github.com/pallets/clikc") == 2
    err = capsys.readouterr().err
    assert "not registered: github.com/pallets/clikc" in err
    assert "did you mean github.com/pallets/click for github.com/pallets/clikc?" in err


def test_remove_reads_a_url_or_capitals_as_the_registered_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(tmp_path, CLICK)
    assert remove(tmp_path, "https://github.com/Pallets/Click.git") == 2
    assert "did you mean github.com/pallets/click for https://github.com/Pallets/Click.git?" in capsys.readouterr().err


def test_remove_lists_the_registered_ids_when_none_is_close(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _seed(tmp_path, CLICK, ITSDANGEROUS)
    assert remove(tmp_path, ACME) == 2
    err = capsys.readouterr().err
    assert f"not registered: {ACME}" in err
    assert f"registered: {CLICK}, {ITSDANGEROUS}" in err
    assert "did you mean" not in err


def test_remove_lists_all_eight_registered_ids_but_not_nine(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ids = [f"github.com/owner{n}/repo{n}" for n in range(8)]
    _seed(tmp_path, *ids)
    assert remove(tmp_path, ACME) == 2
    assert f"registered: {', '.join(ids)}" in capsys.readouterr().err


def test_remove_counts_a_long_registry_and_says_where_to_list_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(tmp_path, *(f"github.com/owner{n}/repo{n}" for n in range(9)))
    assert remove(tmp_path, ACME) == 2
    err = capsys.readouterr().err
    assert "9 repos are registered" in err
    assert "corpus_repos" in err
    assert "github.com/owner0/repo0" not in err


def test_remove_on_an_empty_registry_says_to_index_first(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert remove(tmp_path, ACME) == 2
    assert "nothing is registered yet: run `corpus index <slice config>`" in capsys.readouterr().err


# The messages of `corpus stars` give the command that fixes each.
def test_a_missing_folder_comes_with_the_command_that_makes_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "my stars"
    assert cli.main(["stars", "octocat", "--out", str(target / "stars.toml")]) == 2
    err = capsys.readouterr().err
    assert f"{target} does not exist" in err
    assert f"mkdir -p '{target}'" in err
    assert "--out" in err


@pytest.mark.parametrize("name", ["GH_TOKEN", "GITHUB_TOKEN"])
def test_a_bad_token_names_the_variable_and_the_command_that_clears_it(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv(name, "has a space")
    assert cli.main(["stars", "octocat", "--out", str(tmp_path / "stars.toml")]) == 2
    err = capsys.readouterr().err
    assert f"{name} holds characters a token cannot have" in err
    assert f"`unset {name}`" in err
    assert "has a space" not in err


def test_a_bad_exclude_owner_says_how_to_write_one(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["stars", "octocat", "--out", str(tmp_path / "stars.toml"), "--exclude-owner", "İ"]) == 2
    err = capsys.readouterr().err
    assert "exclude_owners entry 'İ': GitHub names use only ASCII letters, digits and hyphens, at most 39" in err
    assert "github.com/<owner>" in err


# The HTTP server's refusals (421 and 403) say which names it answers and the flag that adds one.
def refusal(path: str = "/mcp", allowed: tuple[str, ...] = (), **headers: str) -> Any:
    client, engine = http(allowed)
    with client:
        reply = client.post(path, json=LISTING, headers={**HEADERS, **headers})
    assert engine.reached == []
    return reply


@pytest.mark.parametrize("path", ["/mcp", "/chatgpt/mcp"])
def test_a_refused_host_names_the_hosts_it_answers_and_the_flag_to_add_one(path: str) -> None:
    reply = refusal(path, ("proxy.example",), host="mcp.example.org:8443")
    assert reply.status_code == 421
    assert "Invalid Host header 'mcp.example.org:8443'" in reply.text
    assert "answers localhost, 127.0.0.1, [::1] and proxy.example only" in reply.text
    assert "`corpus serve --http --allowed-host mcp.example.org:8443`" in reply.text


@pytest.mark.parametrize("path", ["/mcp", "/chatgpt/mcp"])
def test_a_refused_origin_names_the_page_host_and_the_flag(path: str) -> None:
    reply = refusal(path, (), origin="https://page.example:8080")
    assert reply.status_code == 403
    assert "Invalid Origin header 'https://page.example:8080'" in reply.text
    assert "`corpus serve --http --allowed-host page.example:8080`" in reply.text


@pytest.mark.parametrize("host", ["evil;$(reboot)", "a b", "x" * 10_000, "*", "[x]", "a" * 80 + ".example"])
def test_a_hostile_host_is_never_turned_into_a_command_or_echoed_whole(host: str) -> None:
    reply = refusal(host=host)
    assert reply.status_code == 421
    assert "--allowed-host " + host not in reply.text
    assert "--allowed-host NAME" in reply.text
    assert len(reply.text) < 600
    assert "‮" not in reply.text


def test_a_hostile_origin_is_not_turned_into_a_command_either() -> None:
    reply = refusal(origin="https://evil.example/$(reboot)?a=b c")
    assert reply.status_code == 403
    assert "--allowed-host NAME" in reply.text
    assert "--allowed-host evil.example" not in reply.text
    assert len(reply.text) < 600

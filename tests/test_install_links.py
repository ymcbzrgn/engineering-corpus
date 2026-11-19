"""The one-click install links: Cursor, VS Code and Claude Code all start the same server, `uvx
engineering-corpus serve`. Each link is decoded back here and compared with the server's own description, so a link
that opens an installer with the wrong command cannot ship. The VS Code format is the one VS Code documents
(code.visualstudio.com/api/extension-guides/ai/mcp, read 2026-11-12); that no installer has been seen opening one of
these links in VS Code stays an owner check."""

import base64
import json
import shlex
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from engineering_corpus import install_links

ROOT = Path(__file__).resolve().parents[1]
COMMAND = {"command": "uvx", "args": ["engineering-corpus", "serve"]}


def test_every_link_starts_the_command_the_registry_entry_describes() -> None:
    entry = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    [pypi] = [package for package in entry["packages"] if package["registryType"] == "pypi"]
    arguments = [argument["value"] for argument in pypi["packageArguments"]]
    assert install_links.server() == {"command": pypi["runtimeHint"], "args": [pypi["identifier"], *arguments]}
    assert install_links.server() == COMMAND


def test_the_cursor_link_carries_the_name_and_the_base64_of_the_json_config() -> None:
    link = urlsplit(install_links.cursor())
    assert (link.scheme, link.netloc, link.path) == ("cursor", "anysphere.cursor-deeplink", "/mcp/install")
    query = parse_qs(link.query)
    assert query["name"] == ["engineering-corpus"]
    assert json.loads(base64.b64decode(query["config"][0])) == COMMAND
    # Base64 has + / and =, which a URL query must not carry raw.
    assert not set("+/=") & set(link.query.split("config=")[1])


def test_the_vscode_links_wrap_the_documented_install_url_with_the_name_in_the_json() -> None:
    # code.visualstudio.com/api/extension-guides/ai/mcp, read 2026-11-12: `vscode:mcp/install?{json}` with the JSON
    # stringified and URL-encoded and `name` inside it, and `https://vscode.dev/redirect?url=<url-encoded URL>`.
    for link, scheme in ((install_links.vscode(), "vscode"), (install_links.vscode_insiders(), "vscode-insiders")):
        outer = urlsplit(link)
        assert (outer.scheme, outer.netloc, outer.path) == ("https", "vscode.dev", "/redirect")
        [inner_url] = parse_qs(outer.query)["url"]
        inner = urlsplit(inner_url)
        assert (inner.scheme, inner.path) == (scheme, "mcp/install")
        assert json.loads(unquote(inner.query)) == {"name": "engineering-corpus", "type": "stdio", **COMMAND}
        # Encoded twice, once for the JSON and once for the URL that holds it, so nothing raw is left to break a link.
        assert not set('{}" :/?&') & set(outer.query.removeprefix("url="))


def test_the_claude_code_command_adds_the_server_under_its_name() -> None:
    assert shlex.split(install_links.claude_code()) == [
        "claude",
        "mcp",
        "add",
        "engineering-corpus",
        "--",
        "uvx",
        "engineering-corpus",
        "serve",
    ]


def test_there_is_one_link_per_client_and_the_module_prints_them_as_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert install_links.links().keys() == {"cursor", "vscode", "vscode_insiders", "claude_code"}
    assert install_links.main() == 0
    assert json.loads(capsys.readouterr().out) == install_links.links()


def test_the_readme_carries_the_links_this_module_builds() -> None:
    # The README is where a reader finds them first, so it cannot hold a stale copy.
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for link in install_links.links().values():
        assert link in readme

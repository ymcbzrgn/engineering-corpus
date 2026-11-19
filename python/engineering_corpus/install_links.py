"""One-click install links for the MCP clients, built from one description of the server.

Each client starts `uvx engineering-corpus serve`. `tests/test_install_links.py` decodes every link and compares it with
`server.json`, so the site and the README, which copy these strings, cannot open an installer with another command.

  uv run python -m engineering_corpus.install_links      # the links, as JSON
"""

import base64
import json
import shlex
import sys
from urllib.parse import quote

NAME = "engineering-corpus"
_ARGUMENTS = ["engineering-corpus", "serve"]


def server() -> dict[str, object]:
    """What a client runs: uvx fetches the package from PyPI on the first start and updates it on `@latest`."""
    return {"command": "uvx", "args": list(_ARGUMENTS)}


def _json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


def cursor() -> str:
    """Cursor's deeplink: the name and the base64 of the JSON config, the base64 URL-encoded."""
    config = base64.b64encode(_json(server()).encode()).decode()
    return f"cursor://anysphere.cursor-deeplink/mcp/install?name={quote(NAME)}&config={quote(config, safe='')}"


def _vscode(scheme: str) -> str:
    """VS Code's documented install URL (code.visualstudio.com/api/extension-guides/ai/mcp, read 2026-11-12): the
    scheme, `mcp/install?` and the URL-encoded JSON of the server, its name inside the JSON. GitHub's markdown cannot
    link to a `vscode:` URL, so the page's own https wrapper, `https://vscode.dev/redirect?url=<the URL, URL-encoded>`,
    opens it."""
    config = quote(_json({"name": NAME, "type": "stdio", **server()}), safe="")
    return f"https://vscode.dev/redirect?url={quote(f'{scheme}:mcp/install?{config}', safe='')}"


def vscode() -> str:
    return _vscode("vscode")


def vscode_insiders() -> str:
    return _vscode("vscode-insiders")


def claude_code() -> str:
    return shlex.join(["claude", "mcp", "add", NAME, "--", "uvx", *_ARGUMENTS])


def links() -> dict[str, str]:
    return {"cursor": cursor(), "vscode": vscode(), "vscode_insiders": vscode_insiders(), "claude_code": claude_code()}


def main() -> int:
    print(json.dumps(links(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

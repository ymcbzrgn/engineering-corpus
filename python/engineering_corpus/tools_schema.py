"""The tools reference as data: every tool of both servers with its schemas, and one recorded call each.

`docs/tools.json` holds it. The site and the user docs render their tables from a copy of that file, so a table cannot
drift from the server: `tests/test_tools_schema.py` fails when the file no longer matches the live servers.

What comes from where:
- names, titles, descriptions, annotations and the schemas: the servers, built in process. The schemas are the complete
  ones (`CorpusServer.full_tools`); `tools/list` itself leaves out the generated argument titles and the result
  schemas' titles and descriptions, which cost a client's context;
- examples: recorded by hand against a real index (one call and its result each). They are the only input, and the file
  keeps them, so regenerating changes only what the server changed.

  uv run python -m engineering_corpus.tools_schema --write docs/tools.json    # regenerate
  uv run python -m engineering_corpus.tools_schema --check docs/tools.json    # exit 1 when it is stale
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import anyio

from engineering_corpus.server import build_chatgpt_server, build_server


async def _listed() -> list[dict[str, Any]]:
    """Every tool, the main server's first, as `tools/list` gives it, tagged with the server it belongs to."""
    corpus = build_server(lambda *a, **k: [], lambda: [], lambda *a, **k: ("", ""), lambda *a, **k: None)
    listed: list[dict[str, Any]] = []
    for label, server in (("mcp", corpus), ("chatgpt", build_chatgpt_server(corpus))):
        # The complete schemas: the served list leaves out the titles and the result descriptions, which the
        # reference documents.
        for tool in await server.full_tools():
            listed.append({**tool.model_dump(mode="json", exclude_none=True, by_alias=True), "server": label})
    return listed


def document(examples: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The reference: each tool with its recorded example, when `examples` has one. An example for a tool the servers no
    longer have is an error, so a removed tool leaves nothing behind."""
    tools = anyio.run(_listed)
    unknown = sorted(set(examples) - {tool["name"] for tool in tools})
    if unknown:
        raise ValueError(f"examples for tools the servers do not have: {', '.join(unknown)}")
    return {
        "tools": [
            {**tool, **({"example": examples[tool["name"]]} if tool["name"] in examples else {})} for tool in tools
        ]
    }


def read_examples(path: Path) -> dict[str, Mapping[str, Any]]:
    """The recorded examples of an earlier file, by tool name; none when there is no file yet."""
    if not path.is_file():
        return {}
    try:
        tools = json.loads(path.read_text(encoding="utf-8"))["tools"]
        return {tool["name"]: tool["example"] for tool in tools if "example" in tool}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{path}: not a tools reference ({exc!r}); fix it or delete it to start over") from exc


def _text(reference: Mapping[str, Any]) -> str:
    return json.dumps(reference, indent=2, ensure_ascii=False) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engineering_corpus.tools_schema", description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", type=Path, metavar="FILE", help="write the reference, keeping its recorded examples")
    mode.add_argument("--check", type=Path, metavar="FILE", help="exit 1 unless FILE is what the servers say")
    args = parser.parse_args(argv)
    path: Path = args.write or args.check
    try:
        reference = document(read_examples(path))
    except ValueError as exc:
        print(f"tools_schema: {exc}", file=sys.stderr)
        return 1
    if args.write:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_text(reference), encoding="utf-8")
        return 0
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"tools_schema: {path} cannot be read ({exc}); regenerate it with --write", file=sys.stderr)
        return 1
    if current != reference:
        print(f"tools_schema: {path} is stale; regenerate it with --write", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

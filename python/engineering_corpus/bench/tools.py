"""Benchmark tools: each tool's raw answer is recorded as it came, then parsed into one envelope.

- The envelope says ok, empty or error, with the ranked files; a failed call is an error, never zero hits
  (`Panniantong/Agent-Reach@7a38047 agent_reach/runtime/result.py:64-142`, MIT).
- MCP tools go through `mcp.client.Client`, one session per tool for a whole run. The raw answer keeps the text blocks
  an agent reads, for token counts, and the structured content, for parsing; parsing again needs no new calls.
"""

import copy
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from typing import Any, Literal

from mcp import Client
from mcp.shared.exceptions import MCPError

from engineering_corpus.evaluate import SeedQuery

# Recall@20 needs 20 files, and corpus_search returns one hit per file.
K = 20
OURS = "engineering-corpus"
MALFORMED = "malformed answer"
# Kept of an error's text in the envelope; the raw answer keeps all of it.
ERROR_CHARS = 300


class Throttled(Exception):
    """A tool is blocking requests (a 429 or a 5xx twice in a row, or, for an MCP tool that hides the status, an error
    twice in a row): the run stops, so no request goes out into the block. `status` is None when the tool's answer
    carried none; `retry_after_seconds` is the wait the tool asked for, None when it sent no Retry-After; `detail` is
    what the tool said, already cleaned."""

    def __init__(self, tool: str, status: int | None, retry_after_seconds: float | None, detail: str = "") -> None:
        wait = "it sent no Retry-After" if retry_after_seconds is None else f"wait at least {retry_after_seconds:.0f} s"
        where = "" if status is None else f" (HTTP {status})"
        said = f": {detail}" if detail else ""
        super().__init__(f"{tool} is blocking requests{where}; {wait} before asking again{said}")
        self.tool = tool
        self.status = status
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True, slots=True)
class Answer:
    status: Literal["ok", "empty", "error"]
    # `<repo>/<path>`, best first, each once.
    files: tuple[str, ...]
    # What an agent reads, for token counts.
    text: str
    error: str | None = None


def scope_of(query: SeedQuery) -> list[str]:
    """Track A: the repos the query's proof files live in, as canonical ids."""
    return sorted({"/".join(doc.split("/")[:3]) for doc in query.relevant})


def track_a(queries: Sequence[SeedQuery]) -> list[SeedQuery]:
    """The queries asked in one repo; those spanning repos wait for track B, so every tool answers the same set."""
    return [q for q in queries if len(scope_of(q)) == 1]


def track_b(queries: Sequence[SeedQuery]) -> list[SeedQuery]:
    """The queries whose relevant files live in more than one repo (track B)."""
    return [q for q in queries if len(scope_of(q)) > 1]


def round_robin(lists: Sequence[Sequence[str]]) -> tuple[str, ...]:
    """The lists' files merged by rank: every list's first file, then every list's second, and so on, each file once
    (its first place). Per-repo lists hold disjoint files, so no list outranks another and no score is compared."""
    return tuple(dict.fromkeys(file for rank in zip_longest(*lists) for file in rank if file is not None))


def ours_request(query: SeedQuery, form: str = "query", *, scoped: bool = True) -> dict[str, object]:
    """Our server's request for `query`: the query as written, in its repos. `form` is `query` for the answer the server
    gives; `semantic` and `keyword` name the arms made from the server's own two lists (`bench.list_arms`), which are
    stored beside it under the same request and a form of their own. With `scoped=False` the request names no repos, so
    the server searches every indexed repo; its arguments differ, so the store keys it apart from the scoped one."""
    args: dict[str, object] = {"query": query.query, "k": K}
    if scoped:
        args["repos"] = scope_of(query)
    return {"tool": OURS, "query_id": query.id, "form": form, "args": args}


class McpTool:
    """One MCP session for a whole run (a stdio server loads its model once); `call` returns the raw answer."""

    def __init__(self, server: Any, tool: str, *, timeout_seconds: float = 120.0) -> None:
        self._client = Client(server, read_timeout_seconds=timeout_seconds)
        self.tool = tool

    async def __aenter__(self) -> "McpTool":
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._client.__aexit__(*exc_info)

    @property
    def server_version(self) -> str | None:
        """The version the server announced when the session opened (inside `async with`), None if it announced none."""
        info = self._client.server_info
        return info.version if info is not None else None

    def named(self, tool: str) -> "McpTool":
        """The same session asking another tool, so one model load serves a whole round. Enter and leave the session
        through the tool it was made for, not through this view."""
        other = copy.copy(self)
        other.tool = tool
        return other

    async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
        start = time.perf_counter()
        try:
            result = await self._client.call_tool(self.tool, dict(arguments))
        except (MCPError, OSError, TimeoutError) as exc:
            # A protocol error, a dead server or a timeout is that tool's error for this query, recorded as such.
            return {"is_error": True, "text": [repr(exc)], "structured": None, "latency_ms": _since(start)}
        return {
            "is_error": bool(result.is_error),
            "text": [block.text for block in result.content if getattr(block, "type", None) == "text"],
            "structured": result.structured_content,
            "latency_ms": _since(start),
        }


class MergedTool:
    """A tool that searches one repo at a time, asked once per repo of a track B query: `call` takes `{"parts": [the
    arguments for each repo]}`, asks each part in turn, and returns every raw answer with the latency the caller waited
    in all. A stop (Throttled) in any part ends the call, so no later repo is asked into a block."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def __aenter__(self) -> "MergedTool":
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return await self._inner.__aexit__(*exc_info)

    async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
        parts = arguments.get("parts")
        if not isinstance(parts, list) or not parts:
            raise ValueError("a merged request needs a list of parts")
        raws = [await self._inner.call(part) for part in parts]
        return {"parts": raws, "latency_ms": sum(float(raw.get("latency_ms") or 0.0) for raw in raws)}


def parse_merged(parse: Callable[[Mapping[str, object]], Answer]) -> Callable[[Mapping[str, object]], Answer]:
    """A parser for a merged raw answer: each repo's part parsed by `parse`, the lists merged round-robin. One repo's
    error is the query's error (a ranking missing a repo is not a worse ranking), never a score."""

    def merged(raw: Mapping[str, object]) -> Answer:
        parts = raw.get("parts")
        if not isinstance(parts, list) or not parts or not all(isinstance(part, Mapping) for part in parts):
            return Answer("error", (), "", error=MALFORMED)
        answers = [parse(part) for part in parts]
        text = "\n".join(answer.text for answer in answers)
        failed = [answer for answer in answers if answer.status == "error"]
        if failed:
            return Answer("error", (), text, error=failed[0].error)
        files = round_robin([answer.files for answer in answers])
        return Answer("ok" if files else "empty", files, text)

    return merged


def _since(start: float) -> float:
    return (time.perf_counter() - start) * 1000


def _texts(raw: Mapping[str, object]) -> list[str]:
    blocks = raw.get("text")
    return [block for block in blocks if isinstance(block, str)] if isinstance(blocks, list) else []


def parse_ours(raw: Mapping[str, object]) -> Answer:
    """`corpus_search`'s structured answer as ranked files."""
    texts = _texts(raw)
    text = "\n".join(texts)
    if raw.get("is_error") is True:
        return Answer("error", (), text, error=(texts[0] if texts else "tool error")[:ERROR_CHARS])
    structured = raw.get("structured")
    hits = structured.get("hits") if isinstance(structured, dict) else None
    if raw.get("is_error") is not False or not isinstance(hits, list):
        return Answer("error", (), text, error=MALFORMED)
    # A repo in scope that is not indexed was not searched: an error, asked again once it is, never zero hits.
    missing = structured.get("not_indexed") if isinstance(structured, dict) else None
    if structured.get("status") == "not_indexed" or (isinstance(missing, list) and missing):
        named = ", ".join(str(repo) for repo in missing) if isinstance(missing, list) else ""
        return Answer("error", (), text, error=f"not indexed: {named}"[:ERROR_CHARS])
    files: list[str] = []
    for hit in hits:
        if not isinstance(hit, dict) or not isinstance(hit.get("repo"), str) or not isinstance(hit.get("path"), str):
            return Answer("error", (), text, error=MALFORMED)
        files.append(f"{hit['repo']}/{hit['path']}")
    unique = tuple(dict.fromkeys(files))
    return Answer("ok" if unique else "empty", unique, text)

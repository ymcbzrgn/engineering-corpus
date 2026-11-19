"""Public code search tools for the benchmark, asked one request at a time in the query's own repo (track A).

The shapes come from `deep-researcher`'s live probes of 2026-11-04:
- Sourcegraph: `GET https://sourcegraph.com/.api/search/stream`, anonymous, server-sent events. Keyword search must be
  asked for (`t=keyword`; the default reads the query as one phrase). `count:` counts match ranges, not files, so
  `count:500` cut common terms short of 20 files (audit, 2026-11-04): the request selects files and takes all of them
  (`select:file count:all`; ky's "response HTTP status" then gave all 39 files in 30 s, 21 KB). A pinned commit goes in
  the repo filter (`repo:^...$@<sha>`). An `alert`, a stream with no `done`, and a `progress` that says results were
  skipped (a limit, a timeout, a backend down) are errors, asked again later, never a short list scored as complete.
- searchcode: the MCP server at `https://api.searchcode.com/v1/mcp`, tool `code_search`, one repo per call by its Git
  URL, at HEAD; its answer is one text block of JSON with no structured content.
- GitHub: the MCP server's `search_code`, which wraps REST code search: file level, default branch only, a token and
  at most 10 requests a minute; its answer is JSON text, with structured content only on the newest protocol.
"""

import json
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard
from urllib.parse import urlsplit

import anyio
import httpx2
from mcp.client.streamable_http import streamable_http_client

from engineering_corpus import __version__
from engineering_corpus.bench.forms import keywords
from engineering_corpus.bench.tools import (
    ERROR_CHARS,
    MALFORMED,
    Answer,
    McpTool,
    MergedTool,
    Throttled,
    parse_merged,
    scope_of,
    track_a,
    track_b,
)
from engineering_corpus.evaluate import SeedQuery
from engineering_corpus.intake import load_slice_config

if TYPE_CHECKING:
    from engineering_corpus.bench.run import ToolReport

K = 20
SOURCEGRAPH = "sourcegraph"
SOURCEGRAPH_URL = "https://sourcegraph.com/.api/search/stream"
# Skipped results that leave an answer complete: our repos are neither forks nor archives.
_BENIGN_SKIPS = frozenset({"excluded-fork", "excluded-archive"})
SEARCHCODE = "searchcode"
SEARCHCODE_URL = "https://api.searchcode.com/v1/mcp"
GITHUB = "github"
# Only the read-only repos toolset, which holds search_code.
GITHUB_URL = "https://api.githubcopilot.com/mcp/x/repos/readonly"
# Seconds between two requests to one tool: GitHub allows 10 code searches a minute; Sourcegraph's Cloudflare layer
# answered with a 429 after 112 requests in 23 minutes (2026-11-11), so it gets 10 s.
PACE = {SOURCEGRAPH: 10.0, SEARCHCODE: 1.0, GITHUB: 6.5}


def _text(query: SeedQuery, form: str) -> str:
    if form == "query":
        return query.query
    if form == "keywords":
        return keywords(query.query)
    raise ValueError(f"unknown query form {form!r}")


def _request(tool: str, query: SeedQuery, form: str, args: dict[str, object]) -> dict[str, object]:
    return {"tool": tool, "query_id": query.id, "form": form, "args": args}


def _repo_of(query: SeedQuery, repo: str | None) -> str:
    """The repo a request is for: the query's only one (track A), or `repo`, one of its repos (track B)."""
    scope = scope_of(query)
    if repo is None:
        [only] = scope
        return only
    if repo not in scope:
        raise ValueError(f"{repo} is not in the query's repos {scope}")
    return repo


def sourcegraph_request(
    query: SeedQuery, form: str, pins: Mapping[str, str], *, repo: str | None = None
) -> dict[str, object]:
    """Keyword search in the query's repo at the commit our index holds."""
    repo = _repo_of(query, repo)
    q = f"repo:^{re.escape(repo)}$@{pins[repo]} {_text(query, form)} select:file count:all"
    return _request(SOURCEGRAPH, query, form, {"q": q, "v": "V3", "t": "keyword"})


def searchcode_request(query: SeedQuery, form: str, *, repo: str | None = None) -> dict[str, object]:
    repo = _repo_of(query, repo)
    return _request(
        SEARCHCODE, query, form, {"repository": f"https://{repo}", "query": _text(query, form), "max_results": K}
    )


def github_request(query: SeedQuery, form: str, *, repo: str | None = None) -> dict[str, object]:
    repo = _repo_of(query, repo)
    owner_name = repo.removeprefix("github.com/")
    return _request(GITHUB, query, form, {"query": f"{_text(query, form)} repo:{owner_name}", "perPage": K})


class _Paced:
    """One request at a time, with a pause between two (the tools' terms and rate limits)."""

    def __init__(self, delay_seconds: float) -> None:
        self._delay = delay_seconds
        self._calls = 0

    async def _wait(self) -> None:
        if self._calls and self._delay:
            await anyio.sleep(self._delay)
        self._calls += 1


def _since(start: float) -> float:
    return (time.perf_counter() - start) * 1000


def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None:
    """A Retry-After header as seconds: its whole number, or the time until its HTTP date (0 once past); else None."""
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())


def _blocking(status: object) -> TypeGuard[int]:
    """A 429 or a 5xx: the service is refusing or failing, not answering this query."""
    return isinstance(status, int) and (status == 429 or status >= 500)


async def _read_events(response: httpx2.Response) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    name: str | None = None
    data: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            name = line[len("event:") :].strip()
        elif line.startswith("data:"):
            data.append(line[len("data:") :].lstrip())
        elif not line and name is not None:
            events.append({"event": name, "data": json.loads("\n".join(data)) if data else None})
            name, data = None, []
    return events


class Sourcegraph(_Paced):
    """Sourcegraph's anonymous streaming search; `call` returns every event it sent, with the status and latency.

    A 429 or a 5xx is waited out once (its Retry-After, else `backoff_seconds`) and the request asked again; a second
    one in a row, or a Retry-After longer than `max_wait_seconds`, raises Throttled, so the run stops instead of
    sending more requests into the block (2026-11-11: Cloudflare's challenge answered 136 in a row with a 429)."""

    def __init__(
        self,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        delay_seconds: float = PACE[SOURCEGRAPH],
        timeout_seconds: float = 60.0,
        backoff_seconds: float = 30.0,
        max_wait_seconds: float = 120.0,
    ) -> None:
        super().__init__(delay_seconds)
        self._transport = transport
        self._timeout = timeout_seconds
        self._backoff = backoff_seconds
        self._max_wait = max_wait_seconds

    async def __aenter__(self) -> "Sourcegraph":
        self._client = httpx2.AsyncClient(
            transport=self._transport,
            timeout=self._timeout,
            headers={"User-Agent": f"engineering-corpus/{__version__} (benchmark)"},
        )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._client.aclose()

    async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
        params = {key: str(value) for key, value in arguments.items()}
        await self._wait()
        raw, retry_after = await self._ask(params)
        status = raw["status"]
        if not _blocking(status):
            return {**raw, "attempts": 1}
        wait = retry_after_seconds(retry_after)
        if wait is not None and wait > self._max_wait:
            raise Throttled(SOURCEGRAPH, status, wait)
        await anyio.sleep(self._backoff if wait is None else wait)
        await self._wait()
        raw, retry_after = await self._ask(params)
        status = raw["status"]
        if _blocking(status):
            raise Throttled(SOURCEGRAPH, status, retry_after_seconds(retry_after))
        return {**raw, "attempts": 2}

    async def _ask(self, params: Mapping[str, str]) -> tuple[dict[str, object], str | None]:
        """One request: its raw answer (latency is this request's alone) and its Retry-After header, if any."""
        start = time.perf_counter()
        try:
            async with self._client.stream(
                "GET", SOURCEGRAPH_URL, params=params, headers={"Accept": "text/event-stream"}
            ) as response:
                if response.status_code != 200:
                    body = (await response.aread())[:ERROR_CHARS].decode("utf-8", "replace")
                    raw = {"status": response.status_code, "events": [], "body": body, "latency_ms": _since(start)}
                    return raw, response.headers.get("retry-after")
                events = await _read_events(response)
        except (httpx2.HTTPError, OSError, ValueError) as exc:
            # ValueError: an event whose data is not JSON.
            return {"status": None, "events": [], "error": repr(exc), "latency_ms": _since(start)}, None
        return {"status": 200, "events": events, "latency_ms": _since(start)}, None


# The status an MCP tool's error text names: the protocol hides the HTTP status, so it is read from what the tool said.
_STATUS = re.compile(r"\b(403|429|5\d\d)\b")
# A bearer value or a GitHub token, which an error text must never carry into a log.
_SECRET = re.compile(r"(?i)bearer\s+\S+|\bgh[pousr]_\w+|\bgithub_pat_\w+")
DETAIL_CHARS = 160
# An answer that says the query itself is malformed (2026-11-12: GitHub's parser rejected `func (c *Client) Send ...`):
# asking again cannot help, and it says nothing about a block, so it is that query's error and the run goes on.
_QUERY_ERROR = re.compile(r"QUERY_PARSING|unable to parse query|Validation Failed", re.IGNORECASE)


def _text_of(raw: Mapping[str, object]) -> str:
    blocks = raw.get("text")
    return " ".join(block for block in blocks if isinstance(block, str)) if isinstance(blocks, list) else ""


def _said(raw: Mapping[str, object]) -> tuple[int | None, str]:
    """The status an errored MCP answer names, if any, and its text cleaned of tokens and cut short."""
    text = _text_of(raw)
    match = _STATUS.search(text)
    return (int(match.group(1)) if match else None), _SECRET.sub("[removed]", text)[:DETAIL_CHARS]


class _PacedMcp(_Paced):
    """An MCP tool, one request at a time. An errored answer is waited out once and asked again; a second one in a row
    raises Throttled, so the run stops instead of sending the rest into a rate limit (the protocol hides the HTTP
    status, so any error counts, as a 429 or 5xx does for Sourcegraph)."""

    def __init__(
        self, server: Any, tool: str, delay_seconds: float, *, label: str, backoff_seconds: float = 60.0
    ) -> None:
        super().__init__(delay_seconds)
        self._tool = McpTool(server, tool)
        self._label = label
        self._backoff = backoff_seconds

    async def __aenter__(self) -> "_PacedMcp":
        await self._tool.__aenter__()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._tool.__aexit__(*exc_info)

    async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
        await self._wait()
        raw = await self._tool.call(arguments)
        if not raw["is_error"] or _QUERY_ERROR.search(_text_of(raw)):
            return raw
        await anyio.sleep(self._backoff)
        await self._wait()
        raw = await self._tool.call(arguments)
        if raw["is_error"]:
            status, detail = _said(raw)
            raise Throttled(self._label, status, None, detail)
        return {**raw, "attempts": 2}


class Searchcode(_PacedMcp):
    """searchcode's `code_search`; the raw answer also keeps the repo asked, since its text may not name it."""

    def __init__(self, server: Any = SEARCHCODE_URL, delay_seconds: float = PACE[SEARCHCODE]) -> None:
        super().__init__(server, "code_search", delay_seconds, label=SEARCHCODE)

    async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
        return {**await super().call(arguments), "repository": arguments.get("repository")}


class GitHub(_PacedMcp):
    """GitHub's `search_code` over its remote MCP server, with the user's token in the header only."""

    def __init__(self, token: str, delay_seconds: float = PACE[GITHUB]) -> None:
        client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60.0)
        super().__init__(
            streamable_http_client(GITHUB_URL, http_client=client), "search_code", delay_seconds, label=GITHUB
        )


def parse_sourcegraph(raw: Mapping[str, object]) -> Answer:
    """Files in stream order, each once; the text is the matches as the API sent them."""
    if raw.get("error"):
        return Answer("error", (), "", error=str(raw["error"])[:ERROR_CHARS])
    if raw.get("status") != 200:
        return Answer("error", (), "", error=f"HTTP {raw.get('status')}")
    events = raw.get("events")
    if not isinstance(events, list):
        return Answer("error", (), "", error=MALFORMED)
    matches: list[object] = []
    done = False
    incomplete: str | None = None
    for event in events:
        if not isinstance(event, dict):
            return Answer("error", (), "", error=MALFORMED)
        name, data = event.get("event"), event.get("data")
        if name in ("alert", "error"):
            message = (data.get("title") or data.get("message")) if isinstance(data, dict) else None
            return Answer("error", (), "", error=str(message or name)[:ERROR_CHARS])
        if name == "matches":
            if not isinstance(data, list):
                return Answer("error", (), "", error=MALFORMED)
            matches.extend(data)
        elif name == "progress" and isinstance(data, dict):
            for skipped in data.get("skipped") or []:
                reason = skipped.get("reason") if isinstance(skipped, dict) else None
                if isinstance(reason, str) and reason not in _BENIGN_SKIPS:
                    incomplete = incomplete or reason
        elif name == "done":
            done = True
    if not done:
        return Answer("error", (), "", error="stream ended before done")
    if incomplete:
        return Answer("error", (), "", error=f"incomplete: {incomplete}"[:ERROR_CHARS])
    files: list[str] = []
    for match in matches:
        if (
            not isinstance(match, dict)
            or not isinstance(match.get("repository"), str)
            or not isinstance(match.get("path"), str)
        ):
            return Answer("error", (), "", error=MALFORMED)
        files.append(f"{match['repository'].lower()}/{match['path']}")
    text = json.dumps(matches, separators=(",", ":"), ensure_ascii=False) if matches else ""
    unique = tuple(dict.fromkeys(files))
    return Answer("ok" if unique else "empty", unique, text)


def _json_text(raw: Mapping[str, object]) -> tuple[str, object | None, Answer | None]:
    """The answer's text, its JSON, or the error envelope when it is an error or not JSON."""
    blocks = raw.get("text")
    texts = [block for block in blocks if isinstance(block, str)] if isinstance(blocks, list) else []
    text = "\n".join(texts)
    if raw.get("is_error") is True:
        return text, None, Answer("error", (), text, error=(texts[0] if texts else "tool error")[:ERROR_CHARS])
    if raw.get("is_error") is not False or not texts:
        return text, None, Answer("error", (), text, error=MALFORMED)
    try:
        return text, json.loads(texts[0]), None
    except ValueError:
        return text, None, Answer("error", (), text, error=MALFORMED)


def parse_searchcode(raw: Mapping[str, object]) -> Answer:
    text, data, failed = _json_text(raw)
    if failed:
        return failed
    url = raw.get("repository")
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(url, str) or not isinstance(results, list):
        return Answer("error", (), text, error=MALFORMED)
    parts = urlsplit(url)
    repo = f"{parts.netloc}{parts.path.removesuffix('.git')}".lower()
    files: list[str] = []
    for result in results:
        if not isinstance(result, dict) or not isinstance(result.get("file"), str):
            return Answer("error", (), text, error=MALFORMED)
        files.append(f"{repo}/{result['file']}")
    unique = tuple(dict.fromkeys(files))
    return Answer("ok" if unique else "empty", unique, text)


def parse_github(raw: Mapping[str, object]) -> Answer:
    text, data, failed = _json_text(raw)
    if failed:
        return failed
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return Answer("error", (), text, error=MALFORMED)
    files: list[str] = []
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("repository"), str)
            or not isinstance(item.get("path"), str)
        ):
            return Answer("error", (), text, error=MALFORMED)
        files.append(f"github.com/{item['repository'].lower()}/{item['path']}")
    unique = tuple(dict.fromkeys(files))
    return Answer("ok" if unique else "empty", unique, text)


def pins_from(path: Path) -> dict[str, str]:
    """Canonical id to pinned commit, from a slice config such as `bakeoff/corpus.toml`."""
    pins = {spec.canonical_id: spec.commit for spec in load_slice_config(path).repos if spec.commit}
    if not pins:
        raise ValueError(f"{path}: no repo has a pinned commit")
    return pins


def requests_for(
    tool: str, queries: Sequence[SeedQuery], form: str, pins: Mapping[str, str]
) -> list[dict[str, object]]:
    """Every query's request to `tool`; Sourcegraph needs each repo's pin."""
    if tool == SOURCEGRAPH:
        missing = sorted({repo for q in queries for repo in scope_of(q)} - set(pins))
        if missing:
            raise ValueError(f"no pinned commit for {missing}")
        return [sourcegraph_request(q, form, pins) for q in queries]
    if tool == SEARCHCODE:
        return [searchcode_request(q, form) for q in queries]
    if tool == GITHUB:
        return [github_request(q, form) for q in queries]
    raise ValueError(f"unknown tool {tool!r}")


def merged_requests_for(
    tool: str, queries: Sequence[SeedQuery], form: str, pins: Mapping[str, str]
) -> list[dict[str, object]]:
    """Track B: one request per query, holding a request for each of the query's repos, because `tool` searches one
    repo at a time; `MergedTool` asks them in turn and `parse_merged` merges the answers round-robin by rank."""
    builders = {
        SOURCEGRAPH: lambda q, repo: sourcegraph_request(q, form, pins, repo=repo),
        SEARCHCODE: lambda q, repo: searchcode_request(q, form, repo=repo),
        GITHUB: lambda q, repo: github_request(q, form, repo=repo),
    }
    if tool not in builders:
        raise ValueError(f"unknown tool {tool!r}")
    if tool == SOURCEGRAPH:
        missing = sorted({repo for q in queries for repo in scope_of(q)} - set(pins))
        if missing:
            raise ValueError(f"no pinned commit for {missing}")
    return [
        {
            "tool": tool,
            "query_id": q.id,
            "form": form,
            "track": "B",
            "args": {"parts": [builders[tool](q, repo)["args"] for repo in scope_of(q)]},
        }
        for q in queries
    ]


# How each tool takes a track B query (PM, 2026-11-12): one request in all the query's repos where the tool can do that
# ("native"), one request per repo with the lists merged round-robin by rank where it cannot. `--method` overrides it,
# as the fallback when a tool rejects its native form.
TRACK_B_METHOD = {SOURCEGRAPH: "native", GITHUB: "native", SEARCHCODE: "round-robin"}


def native_requests_for(
    tool: str, queries: Sequence[SeedQuery], form: str, pins: Mapping[str, str]
) -> list[dict[str, object]]:
    """Track B in one request per query: GitHub with a `repo:` qualifier per repo, Sourcegraph with each repo's pinned
    filter joined by `or`. searchcode takes one repo per request, so it has no native form."""
    if tool == GITHUB:
        out = []
        for q in queries:
            repos = " ".join(f"repo:{repo.removeprefix('github.com/')}" for repo in scope_of(q))
            args = {"query": f"{_text(q, form)} {repos}", "perPage": K}
            out.append({**_request(GITHUB, q, form, args), "track": "B"})
        return out
    if tool == SOURCEGRAPH:
        missing = sorted({repo for q in queries for repo in scope_of(q)} - set(pins))
        if missing:
            raise ValueError(f"no pinned commit for {missing}")
        out = []
        for q in queries:
            filters = " or ".join(f"repo:^{re.escape(repo)}$@{pins[repo]}" for repo in scope_of(q))
            args = {"q": f"({filters}) {_text(q, form)} select:file count:all", "v": "V3", "t": "keyword"}
            out.append({**_request(SOURCEGRAPH, q, form, args), "track": "B"})
        return out
    raise ValueError(f"{tool} has no native cross-repo form")


PARSERS = {SOURCEGRAPH: parse_sourcegraph, SEARCHCODE: parse_searchcode, GITHUB: parse_github}
# Tools whose answer is what an agent reads, so its tokens count. Sourcegraph's MCP server is Enterprise-only,
# and its API is asked for file names alone, so it has no agent-facing size to compare.
AGENT_FACING = frozenset({SEARCHCODE, GITHUB})


def track_plan(
    tool: str, track: str, method: str | None = None
) -> tuple[Callable[..., list[dict[str, object]]], Callable[[Mapping[str, object]], Answer]]:
    """How a public tool is asked and read on a track: its request builder and the parser of its raw answers. Track A
    asks in one repo per request; track B asks once across the repos (`native`) or once per repo with the lists merged
    by rank (`round-robin`), by default the tool's own (`TRACK_B_METHOD`). One place, so recording, scoring, freezing
    and rescoring cannot disagree about what a request is."""
    if track == "A":
        if method is not None:
            raise ValueError("a method belongs to track B")
        return requests_for, PARSERS[tool]
    if track != "B":
        raise ValueError(f"unknown track {track!r}")
    method = method or TRACK_B_METHOD[tool]
    if method == "native":
        return native_requests_for, PARSERS[tool]
    if method == "round-robin":
        return merged_requests_for, parse_merged(PARSERS[tool])
    raise ValueError(f"unknown method {method!r}")


def connect(tool: str, token: str | None) -> Sourcegraph | Searchcode | GitHub:
    """A live session with `tool`; GitHub's needs a token."""
    if tool == SOURCEGRAPH:
        return Sourcegraph()
    if tool == SEARCHCODE:
        return Searchcode()
    if tool == GITHUB:
        if not token:
            raise ValueError("GitHub's search_code needs a token: set GH_TOKEN (read access to public repos is enough)")
        return GitHub(token)
    raise ValueError(f"unknown tool {tool!r}")


def run_public(
    tool: str,
    queries_paths: Sequence[Path],
    judged_path: Path | None,
    store_dir: Path,
    *,
    form: str,
    pins_path: Path,
    record_missing: bool,
    refresh: bool,
    token: str | None,
    track: str = "A",
    method: str | None = None,
) -> "ToolReport":
    """`tool` on track A (one repo per query) or track B (queries spanning repos) in one query form: record what is
    missing when asked to, then report from the store. Track B's `method` is `native` (one request in all the repos) or
    `round-robin` (one request per repo, lists merged by rank); by default the tool's own, `TRACK_B_METHOD`."""
    from engineering_corpus.bench.run import load_judged, merged_queries, o200k_tokens, pending, record, report
    from engineering_corpus.bench.store import Store

    build, parse = track_plan(tool, track, method)
    method = method or TRACK_B_METHOD[tool]
    merged = track == "B" and method == "round-robin"
    queries = track_a(merged_queries(queries_paths)) if track == "A" else track_b(merged_queries(queries_paths))
    pins = pins_from(pins_path) if tool == SOURCEGRAPH else {}
    requests = build(tool, queries, form, pins)
    store = Store(store_dir)
    if record_missing or refresh:
        todo = pending(requests, store, parse, refresh=refresh)
        session = MergedTool(connect(tool, token)) if merged else connect(tool, token)

        async def ask() -> int:
            async with session as live:
                return await record(live, todo, store, now=_utc_now)

        try:
            asked = anyio.run(ask) if todo else 0
            print(f"asked {tool} {asked} of {len(requests)} queries ({form})", file=sys.stderr)
        except* Throttled as stopped:
            # Answers given so far are stored; the blocked request stays missing, and the report below says so. An MCP
            # session hands the stop back inside its task group's ExceptionGroup, so it is read from the group.
            for reason in _leaves(stopped):
                print(f"corpus: stopped: {reason}", file=sys.stderr)
    tokens = o200k_tokens if tool in AGENT_FACING else None
    label = f"{tool} ({form})" if track == "A" else f"{tool} ({form}, track B, {method})"
    return report(label, queries, load_judged(judged_path), requests, store, parse, scope_of, tokens)


def _leaves(error: BaseException) -> list[BaseException]:
    """The exceptions at the bottom of nested ExceptionGroups, in order."""
    if isinstance(error, BaseExceptionGroup):
        return [leaf for inner in error.exceptions for leaf in _leaves(inner)]
    return [error]


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

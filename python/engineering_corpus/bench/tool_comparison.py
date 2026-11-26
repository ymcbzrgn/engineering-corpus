"""The runner of the Engineering Corpus / GitMCP comparison: `eval/tool-comparison/README.md`, sections 5 to 7.

What it does, in the order the protocol states it:

- `build_plan` turns the frozen question set into the fixed calls: per question, our server on the question (primary
  arm), our server on the question's frozen keywords (secondary arm), then GitMCP's documentation search on the question
  and its code search on the keywords, once per repo the question names (pool C: every gold repo, results concatenated).
  `describe_plan` is the dry run: every call and the counts, no network.
- `GitMcpClient` is a small JSON-RPC client for `https://gitmcp.io/<owner>/<repo>` over streamable HTTP, written on
  `httpx2` and not on the MCP SDK, because the SDK hides the HTTP status and the headers the limits measurement needs.
  It refuses any URL outside gitmcp.io, paces itself (2 s between requests, 6 s between code searches), waits 60 s and
  asks once more after a 5xx or a timeout, stops the whole GitMCP run on a 429 or an error that names a rate limit,
  and writes one log record per request as it completes. A successful answer is never scanned for rate-limit words:
  ky's own documentation says "429".
- The tool names come from each endpoint's `tools/list` (`search_<repo>_documentation`, `search_<repo>_code`), never
  from a formula on the repo name; an endpoint without a search tool is a coverage failure, not a dropped question.

Our own server is asked through `bench.tools.McpTool` (one session for the whole run, so the model loads once).
Nothing here sends a request to Context7 or DeepWiki: the guard `check_url` makes that impossible, by design.
"""

import argparse
import hashlib
import itertools
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import time
import tomllib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import anyio
import httpx2

from engineering_corpus import __version__
from engineering_corpus.bench.run import o200k_tokens, server_parameters
from engineering_corpus.bench.tools import McpTool

ENGINE = Path(__file__).resolve().parents[3]
QUESTIONS_FILE = ENGINE / "eval" / "tool-comparison" / "questions.json"
# Our index is two folders, and a server reads one: the gate repos, then the night-index repos.
FOLDERS = ("gate", "night")

# The three arms, in the order a question's calls run (the same-window rule: ours, ours on keywords, then GitMCP).
ARMS = ("ours", "ours-keywords", "gitmcp")
OURS_TOOL = "corpus_search"
GITMCP_HOST = "gitmcp.io"
DOCUMENTATION = "search_documentation"
CODE = "search_code"

PACE_SECONDS = 2.0
CODE_SEARCH_PACE_SECONDS = 6.0
RETRY_WAIT_SECONDS = 60.0
TIMEOUT_SECONDS = 120.0
# What a log record keeps of an error body.
ERROR_CHARS = 200
PROTOCOL_VERSION = "2025-03-26"
# An error (never a successful answer) that names a limit: the run stops for the day.
# A bare "429" is not enough: an error page can carry that number in an asset name. The status 429 itself stops the run.
RATE_LIMITED = re.compile(
    r"rate[ _-]?limit|too many requests|quota exceeded|\b(?:http|status|error|code)[ :=/]*429\b", re.IGNORECASE
)
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


@dataclass(frozen=True, slots=True)
class Question:
    id: str
    pool: str
    # `owner/name` as the question file writes it: GitMCP's URL takes it as written, ours takes its lower-case id.
    repos: tuple[str, ...]
    question: str
    keywords: str
    must_haves: tuple[str, ...]


def load_questions(path: Path = QUESTIONS_FILE) -> list[Question]:
    """The question file as the runner reads it; the digest of the frozen file is checked by its own test, not here."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    questions = []
    for item in doc["questions"]:
        repos = tuple(item["repos"])
        if not repos or not all(_REPO.fullmatch(repo) for repo in repos):
            raise ValueError(f"{item['id']}: a question names its repos as owner/name, got {repos!r}")
        questions.append(
            Question(
                id=item["id"],
                pool=item["pool"],
                repos=repos,
                question=item["question"],
                keywords=item["keywords"],
                must_haves=tuple(must["id"] for must in item["must_have"]),
            )
        )
    return questions


@dataclass(frozen=True, slots=True)
class Call:
    """One call of the plan. `tool` is the nominal tool: `corpus_search` for ours, `search_documentation` or
    `search_code` for GitMCP, whose real name (`search_<repo>_code`) is read from the endpoint's own tool list."""

    arm: str
    question_id: str
    tool: str
    arguments: dict[str, object]
    endpoint: str | None = None
    # The repo this call is about (`owner/name` as written): where a citation with no repo of its own points.
    repo: str | None = None
    # Ours only: the index folder whose server answers (`gate` or `night`).
    index: str | None = None


def canonical_id(repo: str) -> str:
    return f"github.com/{repo.lower()}"


def gitmcp_endpoint(repo: str) -> str:
    return f"https://{GITMCP_HOST}/{repo}"


def load_folders(engine: Path = ENGINE) -> dict[str, str]:
    """Which index folder holds each repo, from the two index configs: the gate folder (`bakeoff/corpus.toml`) and the
    night-index folder (`eval/compare.toml`). A repo in both, `microsoft/markitdown`, goes to the gate folder."""
    folders: dict[str, str] = {}
    for config, folder in (("bakeoff/corpus.toml", "gate"), ("eval/compare.toml", "night")):
        for repo in tomllib.loads((engine / config).read_text(encoding="utf-8"))["repos"]:
            folders.setdefault(f"github.com/{repo['url'].split('github.com/')[1].lower()}", folder)
    return folders


def build_plan(questions: Sequence[Question], folder_of: Mapping[str, str]) -> list[Call]:
    """The fixed calls (README section 5), question by question, in the order they run. A question of pools A, B or F is
    asked of ours in the folder that holds its repo; a pool-C question is asked of both folders, gate first, with no
    repo filter, and the two answers are one answer."""
    plan: list[Call] = []
    for question in questions:
        unknown = [repo for repo in question.repos if canonical_id(repo) not in folder_of]
        if unknown:
            raise ValueError(f"{question.id}: {', '.join(unknown)} is in neither index folder")
        if question.pool == "C":
            scopes: list[tuple[str, dict[str, object]]] = [(folder, {}) for folder in FOLDERS]
        else:
            repo = canonical_id(question.repos[0])
            scopes = [(folder_of[repo], {"repos": [repo]})]
        for arm, text in (("ours", question.question), ("ours-keywords", question.keywords)):
            for folder, scope in scopes:
                plan.append(Call(arm, question.id, OURS_TOOL, {"query": text, **scope}, index=folder))
        for repo in question.repos:
            endpoint = gitmcp_endpoint(repo)
            plan.append(Call("gitmcp", question.id, DOCUMENTATION, {"query": question.question}, endpoint, repo))
            plan.append(Call("gitmcp", question.id, CODE, {"query": question.keywords}, endpoint, repo))
    return plan


def plan_counts(plan: Sequence[Call]) -> dict[str, int]:
    return {arm: sum(1 for call in plan if call.arm == arm) for arm in ARMS}


def describe_plan(plan: Sequence[Call]) -> str:
    """The dry run: one line per call and the counts, so the plan can be read before anything is sent."""
    lines = []
    for number, call in enumerate(plan, 1):
        where = call.endpoint or f"local server, {call.index} folder"
        lines.append(f"{number:3d} {call.arm:13} {call.question_id:3} {call.tool} {json.dumps(call.arguments)} {where}")
    counts = plan_counts(plan)
    lines.append("calls: " + ", ".join(f"{arm} {counts[arm]}" for arm in ARMS))
    by_folder = {folder: sum(1 for call in plan if call.index == folder) for folder in FOLDERS}
    lines.append("ours by folder: " + ", ".join(f"{folder} {count}" for folder, count in by_folder.items()))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- GitMCP over streamable HTTP


class ForbiddenUrl(ValueError):
    """A URL the runner will not send anything to: this run talks to gitmcp.io and to nobody else."""


def check_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != GITMCP_HOST:
        raise ForbiddenUrl(f"{url}: this run sends requests to https://{GITMCP_HOST}/ only")


class RateLimited(Exception):
    """GitMCP said it is limiting us (a 429, or an error that names a rate limit): the run stops for the day."""

    def __init__(self, status: int | None, retry_after: str | None, detail: str) -> None:
        super().__init__(f"GitMCP is rate limiting (HTTP {status}); Retry-After {retry_after}: {detail}")
        self.status = status
        self.retry_after = retry_after
        self.detail = detail


@dataclass(frozen=True, slots=True)
class _Reply:
    status: int | None
    outcome: str
    # The JSON-RPC response message, when there is one.
    message: dict[str, Any] | None
    headers: Mapping[str, str]
    error_text: str
    seconds: float


def _messages(text: str, content_type: str) -> list[dict[str, Any]] | None:
    """The JSON-RPC messages of a body, JSON or server-sent events; None when it is neither."""
    if "text/event-stream" in content_type:
        found: list[Any] = []
        data: list[str] = []
        for line in [*text.splitlines(), ""]:
            if line.startswith("data:"):
                data.append(line[len("data:") :].lstrip())
            elif not line and data:
                try:
                    found.append(json.loads("\n".join(data)))
                except ValueError:
                    return None
                data = []
    else:
        try:
            parsed = json.loads(text)
        except ValueError:
            return None
        found = parsed if isinstance(parsed, list) else [parsed]
    return [item for item in found if isinstance(item, dict)]


def _response_to(messages: Sequence[dict[str, Any]], request_id: int | None) -> dict[str, Any] | None:
    answers = [m for m in messages if "result" in m or "error" in m]
    for message in answers:
        if message.get("id") == request_id:
            return message
    return answers[0] if answers else None


def _texts(result: Mapping[str, Any]) -> list[str]:
    content = result.get("content")
    if not isinstance(content, list):
        return []
    return [block["text"] for block in content if isinstance(block, dict) and isinstance(block.get("text"), str)]


class _Endpoint:
    def __init__(self) -> None:
        self.session: str | None = None
        self.tools: dict[str, str] = {}
        self.names: list[str] = []
        # Set when the handshake or the tool list failed: the same answer for every later call on this endpoint.
        self.failure: dict[str, Any] | None = None


class GitMcpClient:
    """GitMCP's endpoints, one request at a time. `sleep` and `clock` are injected so a test never waits; `log` gets one
    record per request, as soon as it completes. `transport` is for tests; a real run uses httpx2's own, with TLS
    verified, no key and no cookie."""

    def __init__(
        self,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[dict[str, Any]], None] | None = None,
        timeout_seconds: float = TIMEOUT_SECONDS,
    ) -> None:
        self._transport = transport
        self._sleep = sleep
        self._clock = clock
        self._log = log or (lambda record: None)
        self._timeout = timeout_seconds
        self._ids = itertools.count(1)
        self._endpoints: dict[str, _Endpoint] = {}
        self._last_request: float | None = None
        self._last_code_search: float | None = None
        # The server each endpoint announced (`serverInfo` of its initialize answer), for the run's record.
        self.server_infos: dict[str, dict[str, Any]] = {}

    async def __aenter__(self) -> "GitMcpClient":
        self._http = httpx2.AsyncClient(
            transport=self._transport,
            timeout=self._timeout,
            follow_redirects=False,
            headers={"User-Agent": f"engineering-corpus-benchmark/{__version__}"},
        )
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._http.aclose()

    async def _pace(self, code_search: bool) -> None:
        now = self._clock()
        wait = 0.0
        if self._last_request is not None:
            wait = max(wait, PACE_SECONDS - (now - self._last_request))
        if code_search and self._last_code_search is not None:
            wait = max(wait, CODE_SEARCH_PACE_SECONDS - (now - self._last_code_search))
        if wait > 0:
            await self._sleep(wait)

    async def _exchange(
        self,
        endpoint: str,
        state: _Endpoint,
        body: dict[str, Any],
        *,
        kind: str,
        tool: str,
        context: Mapping[str, object],
        attempt: int,
        code_search: bool = False,
    ) -> _Reply:
        """One request, paced, read and logged. Raises RateLimited after logging it."""
        check_url(endpoint)
        await self._pace(code_search)
        headers = {"Accept": "application/json, text/event-stream"}
        if state.session:
            headers["Mcp-Session-Id"] = state.session
        started = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        begun = self._clock()
        status: int | None = None
        response_headers: Mapping[str, str] = {}
        text = ""
        outcome = "ok"
        size = 0
        try:
            response = await self._http.post(endpoint, json=body, headers=headers)
        except httpx2.TimeoutException:
            outcome = "timeout"
        except (httpx2.HTTPError, OSError):
            outcome = "network-error"
        else:
            status = response.status_code
            response_headers = {name.lower(): value for name, value in response.headers.items()}
            size = len(response.content)
            text = response.content.decode("utf-8", "replace")
        seconds = self._clock() - begun
        self._last_request = self._clock()
        if code_search:
            self._last_code_search = self._last_request

        message: dict[str, Any] | None = None
        error_text = ""
        if status is not None:
            outcome, message, error_text = self._classify(status, text, response_headers, body)
        record = {
            "kind": kind,
            "arm": context.get("arm"),
            "question_id": context.get("question_id"),
            "endpoint": endpoint,
            "tool": tool,
            "arguments": body.get("params", {}).get("arguments", {}) if kind == "call" else {},
            "started": started,
            "seconds": round(seconds, 3),
            "status": status,
            "error_body": (error_text or (text if outcome in ("unreadable", "http-error") else ""))[:ERROR_CHARS],
            "retry_after": response_headers.get("retry-after"),
            "ratelimit": {
                name: value for name, value in response_headers.items() if name.startswith(("ratelimit", "x-ratelimit"))
            },
            "bytes": size,
            "attempt": attempt,
            "outcome": outcome,
        }
        self._log(record)
        if outcome == "rate-limit":
            raise RateLimited(status, record["retry_after"], record["error_body"])
        return _Reply(status, outcome, message, response_headers, error_text, seconds)

    @staticmethod
    def _classify(
        status: int, text: str, headers: Mapping[str, str], body: Mapping[str, Any]
    ) -> tuple[str, dict[str, Any] | None, str]:
        """The outcome of an answer, its JSON-RPC response and the error text. Only an error is searched for the words
        of a rate limit: a good answer may be a document about status codes."""
        if status == 429:
            return "rate-limit", None, text
        if status >= 500:
            return "http-5xx", None, text
        if not 200 <= status < 300:
            return ("rate-limit" if RATE_LIMITED.search(text) else "http-error"), None, text
        if "id" not in body:
            return "ok", None, ""
        messages = _messages(text, headers.get("content-type", ""))
        message = _response_to(messages, body["id"]) if messages is not None else None
        if message is None:
            return "unreadable", None, text
        if "error" in message:
            error = message["error"]
            said = str(error.get("message", error) if isinstance(error, dict) else error)
            return ("rate-limit" if RATE_LIMITED.search(said) else "rpc-error"), message, said
        result = message["result"] if isinstance(message["result"], dict) else {}
        if result.get("isError") is True:
            said = " ".join(_texts(result))
            return ("rate-limit" if RATE_LIMITED.search(said) else "tool-error"), message, said
        return "ok", message, ""

    async def _request(
        self,
        endpoint: str,
        state: _Endpoint,
        method: str,
        params: dict[str, Any] | None,
        *,
        kind: str,
        tool: str,
        context: Mapping[str, object],
        code_search: bool = False,
    ) -> tuple[_Reply, list[dict[str, Any]]]:
        """A request, asked once more after 60 s when it hit a 5xx or a timeout; every attempt is summarised."""
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not method.startswith("notifications/"):
            body["id"] = next(self._ids)
        if params is not None:
            body["params"] = params
        attempts: list[dict[str, Any]] = []
        for attempt in (1, 2):
            reply = await self._exchange(
                endpoint, state, body, kind=kind, tool=tool, context=context, attempt=attempt, code_search=code_search
            )
            attempts.append(
                {"attempt": attempt, "status": reply.status, "outcome": reply.outcome, "seconds": reply.seconds}
            )
            if reply.outcome not in ("http-5xx", "timeout", "network-error") or attempt == 2:
                return reply, attempts
            await self._sleep(RETRY_WAIT_SECONDS)
        raise AssertionError("unreachable")

    async def _open(self, endpoint: str, context: Mapping[str, object]) -> _Endpoint:
        """The handshake and the tool list of an endpoint, once per run."""
        if endpoint in self._endpoints:
            return self._endpoints[endpoint]
        state = self._endpoints[endpoint] = _Endpoint()
        params = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": _CLIENT_INFO}
        reply, attempts = await self._request(
            endpoint, state, "initialize", params, kind="initialize", tool="initialize", context=context
        )
        if reply.outcome != "ok" or reply.message is None:
            state.failure = _failure(reply, attempts)
            return state
        result = reply.message["result"] if isinstance(reply.message["result"], dict) else {}
        info = result.get("serverInfo")
        self.server_infos[endpoint] = info if isinstance(info, dict) else {}
        state.session = reply.headers.get("mcp-session-id")
        await self._request(
            endpoint,
            state,
            "notifications/initialized",
            None,
            kind="initialized",
            tool="notifications/initialized",
            context=context,
        )
        reply, attempts = await self._request(
            endpoint, state, "tools/list", {}, kind="tools/list", tool="tools/list", context=context
        )
        if reply.outcome != "ok" or reply.message is None:
            state.failure = _failure(reply, attempts)
            return state
        listed = reply.message["result"].get("tools") if isinstance(reply.message["result"], dict) else None
        names = [tool["name"] for tool in listed if isinstance(tool, dict) and "name" in tool] if listed else []
        state.names = names
        for kind, suffixes in ((DOCUMENTATION, ("_documentation", "_docs")), (CODE, ("_code",))):
            found = _search_tool(names, suffixes)
            if found:
                state.tools[kind] = found
        return state

    async def call(
        self, endpoint: str, tool: str, arguments: Mapping[str, object], context: Mapping[str, object]
    ) -> dict[str, Any]:
        """One search on one endpoint (`tool` is `search_documentation` or `search_code`). The answer has the shape of
        `bench.tools.McpTool.call` (`is_error`, `text`, `structured`, `latency_ms`) plus `status`, the tool's real name,
        every attempt and, for a failure, its class: `coverage` (the endpoint cannot serve this repo or lacks the tool),
        `error` (a 5xx, a timeout, an unreadable answer or a tool error). A rate limit raises RateLimited instead."""
        check_url(endpoint)
        state = await self._open(endpoint, context)
        if state.failure is not None:
            return {**state.failure, "tool": tool}
        real = state.tools.get(tool)
        if real is None:
            return _failed(
                "coverage", None, tool, [], f"the endpoint lists no {tool}; it lists: {', '.join(state.names)}"
            )
        reply, attempts = await self._request(
            endpoint,
            state,
            "tools/call",
            {"name": real, "arguments": dict(arguments)},
            kind="call",
            tool=real,
            context=context,
            code_search=tool == CODE,
        )
        latency_ms = sum(attempt.get("seconds", 0.0) for attempt in attempts) * 1000
        if reply.outcome != "ok" or reply.message is None:
            failed = _failed("error", reply.status, real, attempts, reply.error_text or reply.outcome)
            if reply.outcome == "tool-error" and reply.message is not None:
                # What a tool said about its own error is what an agent would have read: it counts as the answer's text.
                failed["text"] = _texts(reply.message["result"])
            failed["latency_ms"] = latency_ms
            return failed
        result = reply.message["result"]
        return {
            "is_error": False,
            "text": _texts(result),
            "structured": result.get("structuredContent"),
            "latency_ms": latency_ms,
            "status": reply.status,
            "tool": real,
            "attempts": attempts,
            "failure": None,
            "error": None,
        }


_CLIENT_INFO = {"name": "engineering-corpus-benchmark", "version": __version__}


def _search_tool(names: Sequence[str], suffixes: tuple[str, ...]) -> str | None:
    """The one `search_*` tool of an endpoint that ends in one of `suffixes`. GitMCP shortens a long repo's tool names
    (its `enforceToolNameLengthLimit`): `_documentation` becomes `_docs`, words of the repo name are dropped, and the
    last resort is `search_docs` and `search_code`. Two candidates are never guessed between."""
    found = [name for name in names if name.startswith("search_") and name.endswith(suffixes)]
    return found[0] if len(found) == 1 else None


def _failed(
    failure: str, status: int | None, tool: str, attempts: list[dict[str, Any]], message: str
) -> dict[str, Any]:
    return {
        "is_error": True,
        "text": [],
        "structured": None,
        "latency_ms": 0.0,
        "status": status,
        "tool": tool,
        "attempts": attempts,
        "failure": failure,
        "error": message[:ERROR_CHARS],
    }


def _failure(reply: _Reply, attempts: list[dict[str, Any]]) -> dict[str, Any]:
    """A handshake or tool list that failed: a refusal (4xx, a JSON-RPC error) means GitMCP cannot serve this repo, a
    5xx, a timeout or an unreadable answer is the service failing."""
    refused = reply.outcome in ("http-error", "rpc-error")
    return _failed("coverage" if refused else "error", reply.status, "", attempts, reply.error_text or reply.outcome)


# ---------------------------------------------------------------- our arm


class OursArm:
    """Our server over one MCP session for the whole run (it loads its model once): `server` is what `mcp.Client`
    takes, a stdio server's parameters in a real run and an in-process server in a test. The answer has the shape of
    `GitMcpClient.call`, with no status and no attempts: a local call is neither paced nor asked again."""

    def __init__(self, server: Any) -> None:
        self._tool = McpTool(server, OURS_TOOL)

    async def __aenter__(self) -> "OursArm":
        await self._tool.__aenter__()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._tool.__aexit__(*exc_info)

    @property
    def version(self) -> str | None:
        return self._tool.server_version

    async def call(self, arguments: Mapping[str, object], context: Mapping[str, object]) -> dict[str, Any]:
        raw = await self._tool.call(arguments)
        failed = bool(raw["is_error"])
        texts = raw["text"] if isinstance(raw["text"], list) else []
        return {
            **raw,
            "status": None,
            "tool": OURS_TOOL,
            "attempts": [],
            "failure": "error" if failed else None,
            "error": (str(texts[0]) if texts else "tool error")[:ERROR_CHARS] if failed else None,
        }


# ---------------------------------------------------------------- M1: tokens


def answer_tokens(texts: Sequence[str]) -> int:
    """Tokens (o200k_base) of everything an answer put into the agent's context: the text blocks of every call of the
    plan, joined by a newline. Special-token text in a repo's files counts as ordinary text."""
    return o200k_tokens("\n".join(texts)) if texts else 0


# ---------------------------------------------------------------- M3: citations (README section 6)

_EXTENSIONS = (
    "py|js|jsx|ts|tsx|mjs|cjs|go|rs|c|h|cc|cpp|cxx|hpp|hh|java|kt|kts|swift|rb|php|cs|scala|dart|vue|svelte|lua|sh|"
    "bash|zsh|md|mdx|rst|txt|toml|json|yaml|yml|cfg|ini|gradle|cmake|mk|sql|proto|ex|exs|erl|hs|ml|zig|nim|jl|pl|"
    "html|css|scss"
)
_FILE = rf"(?:[\w@+.-]+/)*[\w@+.-]+\.(?:{_EXTENSIONS})"
_DIRECTORY_FILE = rf"(?:[\w@+.-]+/)+[\w@+.-]+\.(?:{_EXTENSIONS})"
_URL = re.compile(r"https?://[^\s\"'<>)\]}\\`]+")
_PATH_LINE = re.compile(rf"(?<![\w/.:@-])({_FILE}):(\d+)(?:[-\u2013](\d+))?(?!\w)")
_QUOTED_PATH = re.compile(rf"`({_DIRECTORY_FILE})`")
_LABELLED_PATH = re.compile(rf"(?im)^[ \t]*(?:[-*][ \t]+)?(?:file|path|source)[ \t]*[:=][ \t]*`?({_FILE})`?[ \t]*$")
_JSON_PATH = re.compile(rf'"path"\s*:\s*"({_FILE})"')
_FENCE = re.compile(r"^(```|~~~)[^\n]*\n.*?^\1", re.MULTILINE | re.DOTALL)
_FRAGMENT = re.compile(r"L(\d+)(?:C\d+)?(?:-L(\d+)(?:C\d+)?)?")
_SHA = re.compile(r"[0-9a-f]{40}")
# GitHub's API name for a file's blob, which GitMCP's code search prints beside the file's own link.
_BLOB_API = re.compile(r"https://api\.github\.com/repos/[^/\s]+/[^/\s]+/git/blobs/")
# How far before a fenced snippet a location may stand and still be its location.
_LOCATION_WINDOW = 200
_RAW_CHARS = 200


@dataclass(frozen=True, slots=True)
class Cite:
    """One citation of an answer. `kind` is a (a file and a line range), b (a file with no line) or c (a documentation
    URL or a snippet with no location). `ref` is the commit, tag or branch the citation names, None when it names none;
    `pinned` is true only for a 40-character commit id."""

    kind: str
    repo: str | None
    path: str | None
    ref: str | None
    pinned: bool
    start: int | None
    end: int | None
    raw: str


def _repo_id(owner: str, name: str) -> str:
    return f"github.com/{owner.lower()}/{name.lower().removesuffix('.git')}"


def _from_url(url: str) -> Cite:
    parts = urlsplit(url)
    segments = [unquote(part) for part in parts.path.split("/")[1:]]
    host = (parts.hostname or "").lower()
    raw = url[:_RAW_CHARS]
    if host in ("github.com", "www.github.com") and len(segments) >= 5 and segments[2] == "blob":
        ref, path = segments[3], "/".join(segments[4:])
        found = _FRAGMENT.fullmatch(parts.fragment)
        start = int(found.group(1)) if found else None
        end = int(found.group(2) or found.group(1)) if found else None
        kind = "a" if found else "b"
        return Cite(kind, _repo_id(*segments[:2]), path, ref, bool(_SHA.fullmatch(ref)), start, end, raw)
    if host == "raw.githubusercontent.com" and len(segments) >= 4:
        if segments[2] == "refs" and segments[3] in ("heads", "tags") and len(segments) >= 6:
            ref, path = segments[4], "/".join(segments[5:])
        else:
            ref, path = segments[2], "/".join(segments[3:])
        return Cite("b", _repo_id(*segments[:2]), path, ref, bool(_SHA.fullmatch(ref)), None, None, raw)
    return Cite("c", None, None, None, False, None, None, raw)


def _clean(path: str) -> str:
    return path.removeprefix("./")


def parse_citations(text: str, default_repo: str | None) -> list[Cite]:
    """The citations of one call's text, once each, in text order. `default_repo` is the repo a citation that names none
    points at (the repo the call was about; None for our server in pool C, whose hits name their own).

    What counts, fixed here and applied to every arm alike:
    - a GitHub blob URL: kind a with a `#L12-L40` fragment, else b; a `raw.githubusercontent.com` URL: b; any other URL
      (a documentation page, a repo root, an issue, a directory): c;
    - `path:12-40` in the text (a path with a known file extension, so `localhost:8080` is not one): a;
    - a path in the text counts only against a repo: with no `default_repo` (our pool-C answer, whose hits carry their
      own links) only links count;
    - a file with no line, only when it is written as a citation: in backticks with a directory (`src/a/b.py`), as a
      JSON `"path"` value, or on a line that starts `File:`, `Path:` or `Source:`; a bare path in running text or in
      code is not (an `import "a/b.js"` is not a citation);
    - the API URL of a blob (`api.github.com/repos/<owner>/<repo>/git/blobs/<sha>`) is another name for a file already
      cited by its own link and is not counted;
    - a fenced code block with no location in the 200 characters before it or on its first line: c.
    A raw URL or a bare path of a file already cited with a range counts once, as the range. Our server's hits name
    both a permalink and a raw URL, and a hit counts once. Kind c counts every URL in the returned text, including a
    link that stands inside a quoted file (a README chunk that links to a manual): it is a count of links, not of
    citations the tool made, it is never scored, and it is read the same way for every arm."""
    found: list[tuple[int, Cite]] = []
    # A path in the text that names no repo and has no default repo cites nothing we can name (our pool-C answer has
    # none, and a path quoted inside a chunk would otherwise count as a file that can never resolve): not counted.
    text_forms = default_repo is not None
    masked = text
    for match in _URL.finditer(text):
        url = match.group(0).rstrip(".,;:!?*")
        if not _BLOB_API.match(url):
            found.append((match.start(), _from_url(url)))
        masked = masked[: match.start()] + " " * len(match.group(0)) + masked[match.end() :]
    for match in _PATH_LINE.finditer(masked) if text_forms else ():
        start = int(match.group(2))
        end = int(match.group(3) or start)
        found.append(
            (match.start(), Cite("a", default_repo, _clean(match.group(1)), None, False, start, end, match.group(0)))
        )
    for pattern in (_QUOTED_PATH, _LABELLED_PATH, _JSON_PATH) if text_forms else ():
        for match in pattern.finditer(masked):
            path = _clean(match.group(1))
            found.append((match.start(1), Cite("b", default_repo, path, None, False, None, None, path)))
    located = [position for position, cite in found if cite.kind in ("a", "b")]
    for fence in _FENCE.finditer(text):
        first_line_end = text.find("\n", fence.start())
        if not any(fence.start() - _LOCATION_WINDOW <= position <= first_line_end for position in located):
            found.append(
                (fence.start(), Cite("c", default_repo, None, None, False, None, None, fence.group(0)[:_RAW_CHARS]))
            )
    found.sort(key=lambda item: item[0])
    return _once([cite for _, cite in found])


def _same_file(first: Cite, second: Cite) -> bool:
    return first.path == second.path and (first.repo == second.repo or first.repo is None or second.repo is None)


def _once(cites: Sequence[Cite]) -> list[Cite]:
    """Each citation once, in the order of its first appearance; a file cited with a range is not also cited without."""
    ranges: dict[tuple[str | None, str | None, int | None, int | None], tuple[int, Cite]] = {}
    files: dict[tuple[str | None, str | None], tuple[int, Cite]] = {}
    others: list[tuple[int, Cite]] = []
    for number, cite in enumerate(cites):
        if cite.kind == "a":
            key = (cite.repo, cite.path, cite.start, cite.end)
            if key not in ranges or (ranges[key][1].ref is None and cite.ref is not None):
                ranges[key] = (ranges[key][0] if key in ranges else number, cite)
        elif cite.kind == "b":
            key = (cite.repo, cite.path)
            if key not in files or (files[key][1].ref is None and cite.ref is not None):
                files[key] = (files[key][0] if key in files else number, cite)
        elif all(cite.raw != seen.raw for _, seen in others):
            others.append((number, cite))
    kept = [
        (number, cite) for number, cite in files.values() if not any(_same_file(cite, r) for _, r in ranges.values())
    ]
    return [cite for _, cite in sorted([*ranges.values(), *kept, *others], key=lambda item: item[0])]


class FileSource:
    """What the resolver reads: the lines of a file at a ref, None when there is no such file. `ref` None is the repo's
    default branch on the day of the check."""

    def lines(self, repo: str, path: str, ref: str | None) -> list[str] | None:
        raise NotImplementedError


def resolve_citation(cite: Cite, files: FileSource) -> str:
    """`ok` when the file exists (a: and the range lies inside it); else `no-such-file`, `line-out-of-range`,
    `unknown-repo` (the citation names no repo and the call gave none), `unchecked` (the lookup itself failed: asked
    again, never counted against the tool) or, for kind c, `not-scored`."""
    if cite.kind == "c":
        return "not-scored"
    if cite.repo is None or cite.path is None:
        return "unknown-repo"
    try:
        lines = files.lines(cite.repo, cite.path, cite.ref)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return "unchecked"
    if lines is None:
        return "no-such-file"
    if cite.kind == "a" and not (
        cite.start is not None and cite.end is not None and 1 <= cite.start <= cite.end <= len(lines)
    ):
        return "line-out-of-range"
    return "ok"


def citation_summary(cites: Sequence[Cite], files: FileSource) -> dict[str, int]:
    """An answer's citations by kind, how many resolve, and how many of the resolving ranges name a pinned commit."""
    summary = {"a": 0, "b": 0, "c": 0, "a_resolving": 0, "b_resolving": 0, "a_pinned_resolving": 0, "unchecked": 0}
    for cite in cites:
        summary[cite.kind] += 1
        verdict = resolve_citation(cite, files)
        if verdict == "unchecked":
            summary["unchecked"] += 1
        elif verdict == "ok":
            summary[f"{cite.kind}_resolving"] += 1
            if cite.kind == "a" and cite.pinned:
                summary["a_pinned_resolving"] += 1
    return summary


def gh_command(repo: str, path: str, ref: str | None) -> list[str]:
    """The one read-only request that reads a file from GitHub: the contents API, raw."""
    owner_name = repo.removeprefix("github.com/")
    suffix = f"?ref={quote(ref, safe='')}" if ref else ""
    return [
        "gh",
        "api",
        "-H",
        "Accept: application/vnd.github.raw",
        f"repos/{owner_name}/contents/{quote(path)}{suffix}",
    ]


def gh_fetch(repo: str, path: str, ref: str | None) -> list[str] | None:
    """A file's lines from GitHub (our own read-only call); None for a 404, an error for anything else."""
    done = subprocess.run(  # noqa: S603
        gh_command(repo, path, ref), capture_output=True, text=True, errors="replace", check=False
    )
    if done.returncode == 0:
        return done.stdout.splitlines()
    if "404" in done.stderr or "Not Found" in done.stderr:
        return None
    raise RuntimeError(done.stderr.strip()[:ERROR_CHARS])


def _git_show(clone: Path, ref: str, path: str) -> list[str] | None:
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(clone), "show", f"{ref}:{path}"],  # noqa: S607
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if done.returncode == 0:
        return done.stdout.splitlines()
    if "does not exist" in done.stderr or "exists on disk, but not in" in done.stderr:
        return None
    raise RuntimeError(done.stderr.strip()[:ERROR_CHARS])


class GitFiles(FileSource):
    """Files for the resolver: a commit our index pinned is read from our clone (`git show <commit>:<path>`, as
    `ab_design.verify_citation` reads it), anything else, a branch, a tag, another commit or the default branch on the
    day of the check, through `fetch` (GitHub). Each answer is kept, so a file is asked for once."""

    def __init__(
        self,
        pins: Mapping[str, tuple[str, Path]],
        fetch: Callable[[str, str, str | None], list[str] | None] = gh_fetch,
    ) -> None:
        self._pins = pins
        self._fetch = fetch
        self._cache: dict[tuple[str, str, str | None], list[str] | None] = {}

    def commit_date(self, repo: str, sha: str) -> str | None:
        """The committer date (ISO 8601) of a commit of a repo our index holds, None when we do not hold it."""
        pin = self._pins.get(repo)
        if pin is None or not pin[1].is_dir():
            return None
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(pin[1]), "show", "-s", "--format=%cI", sha],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None

    def lines(self, repo: str, path: str, ref: str | None) -> list[str] | None:
        pin = self._pins.get(repo)
        if ref is not None and pin is not None and ref == pin[0] and pin[1].is_dir():
            return _git_show(pin[1], ref, path)
        key = (repo, path, ref)
        if key not in self._cache:
            self._cache[key] = self._fetch(repo, path, ref)
        return self._cache[key]


def load_pins(engine: Path) -> dict[str, tuple[str, Path]]:
    """Each indexed repo's pinned commit and its bare clone, from the two index configs (the gate index and the second
    one); a repo in both keeps the first."""
    pins: dict[str, tuple[str, Path]] = {}
    for config, root in (
        ("bakeoff/corpus.toml", "data/repos/github.com"),
        ("eval/compare.toml", "data/compare/repos/github.com"),
    ):
        for repo in tomllib.loads((engine / config).read_text(encoding="utf-8"))["repos"]:
            name = repo["url"].split("github.com/")[1].lower()
            pins.setdefault(f"github.com/{name}", (repo["commit"], engine / root / f"{name}.git"))
    return pins


# ---------------------------------------------------------------- the run


RESULTS_FILE = "results.jsonl"
RUN_FILE = "run.json"
CALLS_FILE = "calls.jsonl"


class RunExists(Exception):
    """The run folder already holds results: a second run in it would mix two runs. `--resume` continues the first."""


def check_resume(out_dir: Path, resume: bool) -> None:
    results = out_dir / RESULTS_FILE
    if results.exists() and results.stat().st_size > 0 and not resume:
        raise RunExists(f"{results} already holds results: use --resume, or a new folder")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _append(path: Path, record: Mapping[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()


def jsonl_logger(path: Path) -> Callable[[dict[str, Any]], None]:
    """A request logger for `GitMcpClient`: one line appended and flushed as each request completes."""
    return lambda record: _append(path, record)


def read_results(path: Path) -> dict[tuple[str, str, int], dict[str, Any]]:
    """The recorded calls by (arm, question, n); a call recorded twice keeps its last."""
    found: dict[tuple[str, str, int], dict[str, Any]] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            found[(record["arm"], record["question_id"], record["n"])] = record
    return found


async def run_plan(
    plan: Sequence[Call],
    *,
    ours: Any | None,
    gitmcp: Any | None,
    out_dir: Path,
    day: str,
    only: Sequence[str] = (),
    folder: str | None = None,
    resume: bool = False,
    questions_file: Path = QUESTIONS_FILE,
) -> dict[str, Any]:
    """Run the plan: ours and GitMCP (either may be left out), call by call, each result appended to
    `results.jsonl` as it arrives. A call with a result, an error included, is never asked again by `resume`. On a 429
    or a rate-limit message GitMCP stops for the day: that call and every GitMCP call after it are recorded as
    `not_run: limit` (a resume asks them again), and ours goes on, being local. `folder` makes a pass over one index
    folder: ours is asked only the calls of that folder, and GitMCP only in the gate pass (it has no folder); the other
    folder's pass continues the same run folder with `resume`. `None` is every call (the tests' fakes)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / RESULTS_FILE
    check_resume(out_dir, resume)
    done = {key for key, record in read_results(results_path).items() if record["not_run"] is None}
    run_path = out_dir / RUN_FILE
    sessions = json.loads(run_path.read_text(encoding="utf-8"))["sessions"] if run_path.exists() else []
    session: dict[str, Any] = {
        "day": day,
        "started": _now(),
        "ended": None,
        "questions_sha256": _sha256(questions_file),
        "runner_sha256": _sha256(Path(__file__)),
        "ours_version": getattr(ours, "version", None),
        "gitmcp_servers": {},
        "plan": plan_counts(plan),
        "only": list(only),
        "folder": folder,
        "events": [],
    }
    sessions.append(session)

    def save() -> None:
        session["gitmcp_servers"] = dict(getattr(gitmcp, "server_infos", {}) or {})
        run_path.write_text(json.dumps({"schema": 1, "sessions": sessions}, indent=2) + "\n", encoding="utf-8")

    save()
    summary: dict[str, Any] = {"made": 0, "skipped": 0, "not_run": 0, "stopped": False}
    numbers: dict[tuple[str, str], int] = {}
    try:
        for call in plan:
            n = numbers[(call.arm, call.question_id)] = numbers.get((call.arm, call.question_id), -1) + 1
            if (only and call.question_id not in only) or (gitmcp if call.arm == "gitmcp" else ours) is None:
                continue
            if folder is not None and (folder != "gate" if call.arm == "gitmcp" else call.index != folder):
                continue
            if (call.arm, call.question_id, n) in done:
                summary["skipped"] += 1
                continue
            context = {"arm": call.arm, "question_id": call.question_id}
            result: dict[str, Any] | None
            not_run: str | None = None
            if call.arm == "gitmcp" and summary["stopped"]:
                result, not_run = None, "limit"
            elif call.arm == "gitmcp":
                try:
                    result = await gitmcp.call(call.endpoint, call.tool, call.arguments, context)  # type: ignore[union-attr]
                except RateLimited as stop:
                    summary["stopped"] = True
                    session["events"].append(
                        {
                            "event": "stop",
                            "reason": "rate-limit",
                            "at": _now(),
                            "arm": call.arm,
                            "question_id": call.question_id,
                            "status": stop.status,
                            "retry_after": stop.retry_after,
                            "detail": stop.detail,
                        }
                    )
                    save()
                    result, not_run = None, "limit"
            else:
                result = await ours.call(call.arguments, context)  # type: ignore[union-attr]
            _append(
                results_path,
                {
                    "arm": call.arm,
                    "question_id": call.question_id,
                    "n": n,
                    "day": day,
                    "recorded": _now(),
                    "tool": call.tool,
                    "arguments": call.arguments,
                    "endpoint": call.endpoint,
                    "repo": call.repo,
                    "index": call.index,
                    "result": result,
                    "not_run": not_run,
                },
            )
            summary["not_run" if not_run else "made"] += 1
    finally:
        session["ended"] = _now()
        save()
    return summary


# ---------------------------------------------------------------- scoring and the tables


def _percentile(values: Sequence[float], fraction: float) -> float | None:
    """Linear interpolation between order statistics (the 90th percentile of five answers is near their largest)."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _default_repo(record: Mapping[str, Any]) -> str | None:
    if record.get("repo"):
        return canonical_id(record["repo"])
    repos = record["arguments"].get("repos")
    return repos[0] if isinstance(repos, list) and repos else None


def _hit_commit(hit: Mapping[str, Any]) -> str:
    """The commit a hit was read at: its `commit` field, else the commit in its permalink (the shipped answer carries it
    only there)."""
    if hit.get("commit"):
        return str(hit["commit"])
    found = re.search(r"/blob/([0-9a-f]{40})/", str(hit.get("permalink", "")))
    return found.group(1) if found else ""


def _newest_commit_age(
    records: Sequence[Mapping[str, Any]], commit_date: Callable[[str, str], str | None] | None, day: str
) -> int | None:
    """Our answer's freshness: the age in days, on the run day, of the newest commit among its hits (our pin dates)."""
    if commit_date is None:
        return None
    dates: list[str] = []
    for record in records:
        structured = (record["result"] or {}).get("structured") or {}
        for hit in structured.get("hits", []) if isinstance(structured, dict) else []:
            found = commit_date(hit.get("repo", ""), _hit_commit(hit))
            if found:
                dates.append(found[:10])
    return (date.fromisoformat(day) - date.fromisoformat(max(dates))).days if dates else None


def score_run(
    run_dir: Path,
    plan: Sequence[Call],
    questions: Sequence[Question],
    files: FileSource,
    *,
    day: str,
    commit_date: Callable[[str, str], str | None] | None = None,
) -> list[dict[str, Any]]:
    """One row per answer (a question and an arm) that has any record: status, tokens, calls, seconds, citations and,
    for ours, the age of its newest commit. `seconds` is the time the tools took to answer (GitMCP's retries included),
    never our own pacing waits. Pure over the stored run, so it can be run again; the only network it needs is the
    resolver's, through `files`, and a default-branch citation is read at the day the scoring runs: score on the run
    day."""
    results = read_results(run_dir / RESULTS_FILE)
    pools = {question.id: question.pool for question in questions}
    planned: dict[tuple[str, str], int] = {}
    for call in plan:
        planned[(call.question_id, call.arm)] = planned.get((call.question_id, call.arm), 0) + 1
    rows = []
    for (question_id, arm), count in planned.items():
        records = [results.get((arm, question_id, n)) for n in range(count)]
        if all(record is None for record in records):
            continue
        present = [record for record in records if record is not None]
        made = [record for record in present if record["result"] is not None]
        failed = [record for record in made if _failure_of(arm, record)]
        empty = [record for record in made if _text_notice(arm, record["result"]["text"]) == "empty"]
        not_run = [record for record in present if record["not_run"]]
        if not made and not_run:
            status = "not run (limit)"
        elif not_run:
            status = "partial (limit)"
        elif len(present) < count:
            status = "incomplete"
        elif not failed:
            status = "ok"
        elif len(failed) < len(made):
            status = "partial"
        elif all(_failure_of(arm, record) == "coverage" for record in failed):
            status = "coverage"
        else:
            status = "error"
        texts = [text for record in made for text in record["result"]["text"]]
        found = [
            cite
            for record in made
            for text in record["result"]["text"]
            for cite in parse_citations(text, _default_repo(record))
        ]
        rows.append(
            {
                "question_id": question_id,
                "pool": pools[question_id],
                "arm": arm,
                "status": status,
                "calls_planned": count,
                "calls_made": len(made),
                "calls_failed": len(failed),
                "calls_empty": len(empty),
                "failures": [
                    {
                        "tool": record["tool"],
                        "failure": _failure_of(arm, record),
                        "status": record["result"]["status"],
                    }
                    for record in failed
                ],
                "tokens": answer_tokens(texts),
                "seconds": sum(record["result"]["latency_ms"] for record in made) / 1000,
                "citations": citation_summary(_once(found), files),
                "freshness_days": _newest_commit_age(made, commit_date, day) if arm != "gitmcp" else None,
                "days": sorted({record["day"] for record in present}),
            }
        )
    return rows


POOLS = ("A", "B", "C", "F")
# GitMCP reports its own failures as ordinary answer text (its source: `searchRepositoryCode`,
# `searchRepositoryDocumentation`), so neither the HTTP status nor the stop rule sees them. These one-line answers are
# read here: a failure is a failed call, "no matches" is an answer. Only a short text is read, so a repository's own
# words about errors inside a long answer are never taken for one.
_FAILURE_TEXTS = (
    "GitHub API request failed",
    "An error occurred while searching",
    "Cannot perform code search",
    "No repository data provided",
    "Error fetching content from",
)
_EMPTY_TEXTS = ("No code matches found", "No results found for", "No documentation found")
_NOTICE_CHARS = 600


def _text_notice(arm: str, texts: Sequence[str]) -> str | None:
    """`failed` or `empty` when a GitMCP call's whole answer is one of its own failure or no-match notices."""
    joined = "\n".join(texts)
    if arm != "gitmcp" or len(joined) > _NOTICE_CHARS:
        return None
    if any(phrase in joined for phrase in _FAILURE_TEXTS):
        return "failed"
    return "empty" if any(phrase in joined for phrase in _EMPTY_TEXTS) else None


def _failure_of(arm: str, record: Mapping[str, Any]) -> str | None:
    """The failure class of a made call: the protocol's, else `tool-text` for GitMCP's own failure notice."""
    result = record["result"]
    if result["failure"]:
        return result["failure"]
    return "tool-text" if _text_notice(arm, result["text"]) == "failed" else None


STATUS_NOTE = (
    "Status: interim until the judge round and the re-check of the citations against HEAD are in; final after. "
    "20 questions, one run each, on the run day; free public paths only; ours is asked on the pinned index; the "
    "caveats are in the pre-registration."
)


def _share(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def _summarise(rows: Sequence[Mapping[str, Any]], grades: Mapping[str, Any] | None) -> dict[str, Any]:
    tokens = [row["tokens"] for row in rows]
    cites = [row["citations"] for row in rows]
    total = {key: sum(cite[key] for cite in cites) for key in cites[0]} if cites else {}
    graded = [
        (row, grades[row["question_id"]][row["arm"]])
        for row in rows
        if grades and row["arm"] in grades.get(row["question_id"], {})
    ]
    found = sum(len(grade["found"]) for _, grade in graded)
    clean = [grade["grade"] for row, grade in graded if row["status"] != "coverage"]
    return {
        "answers": len(rows),
        "statuses": {
            status: sum(1 for row in rows if row["status"] == status)
            for status in sorted({row["status"] for row in rows})
        },
        "tokens_median": statistics.median(tokens) if tokens else None,
        "tokens_p90": _percentile(tokens, 0.9),
        "tokens_total": sum(tokens),
        "citations_a": _share(total.get("a", 0), len(rows)),
        "citations_b": _share(total.get("b", 0), len(rows)),
        "citations_c": _share(total.get("c", 0), len(rows)),
        "a_resolving_share": _share(total.get("a_resolving", 0), total.get("a", 0)),
        "b_resolving_share": _share(total.get("b_resolving", 0), total.get("b", 0)),
        "pinned_share_of_resolving_a": _share(total.get("a_pinned_resolving", 0), total.get("a_resolving", 0)),
        "unchecked": total.get("unchecked", 0),
        "calls_made": sum(row["calls_made"] for row in rows),
        "calls_failed": sum(row["calls_failed"] for row in rows),
        "calls_empty": sum(row["calls_empty"] for row in rows),
        "answers_not_run_limit": sum(1 for row in rows if row["status"].endswith("(limit)")),
        "seconds_median": statistics.median([row["seconds"] for row in rows]) if rows else None,
        "freshness_days_median": statistics.median(
            [row["freshness_days"] for row in rows if row["freshness_days"] is not None]
        )
        if any(row["freshness_days"] is not None for row in rows)
        else None,
        "graded": len(graded),
        "mean_grade": statistics.mean(grade["grade"] for _, grade in graded) if graded else None,
        "mean_grade_without_coverage": statistics.mean(clean) if clean else None,
        "correct_share": _share(sum(1 for _, grade in graded if grade["grade"] == 3), len(graded)) if graded else None,
        "must_haves_found": found if graded else None,
        "contradicting": sum(grade.get("contradicting", 0) for _, grade in graded) if graded else None,
        "tokens_per_must_have_found": (sum(row["tokens"] for row, _ in graded) / found) if graded and found else None,
    }


def _cell(value: float | None, digits: int = 1, missing: str = "-") -> str:
    return missing if value is None else f"{value:.{digits}f}"


def _percent(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def _row(arm: str, item: Mapping[str, Any]) -> str:
    if not item["answers"]:
        return f"| {arm} | 0 | no answers | | | | | | | | |"
    graded = item["graded"] > 0
    tokens = f"{_cell(item['tokens_median'], 0)} / {_cell(item['tokens_p90'], 0)} / {item['tokens_total']}"
    grade = "not graded"
    per_must_have = "not graded"
    if graded:
        grade = f"{_cell(item['mean_grade'], 2)} ({_cell(item['mean_grade_without_coverage'], 2)})"
        per_must_have = _cell(item["tokens_per_must_have_found"], 0)
    cites = f"{_cell(item['citations_a'])} / {_cell(item['citations_b'])} / {_cell(item['citations_c'])}"
    resolving = f"{_percent(item['a_resolving_share'])} / {_percent(item['b_resolving_share'])}"
    age = "not stated" if arm == "gitmcp" else _cell(item["freshness_days_median"], 0, "not stated")
    calls = f"{item['calls_made']} ({item['calls_failed']} / {item['calls_empty']})"
    return (
        f"| {arm} | {item['answers']} | {tokens} | {per_must_have} | {grade} | {cites} | {resolving} "
        f"| {_percent(item['pinned_share_of_resolving_a'])} | {calls} | {_cell(item['seconds_median'])} | {age} |"
    )


def _table(title: str, summaries: Sequence[tuple[str, Mapping[str, Any]]]) -> str:
    lines = [
        f"## {title}",
        "",
        "| arm | answers | tokens median / p90 / total | tokens per must-have found | mean grade (without coverage) "
        "| citations a / b / c per answer | resolving a / b | pinned of resolving a "
        "| calls (failed / no matches) | seconds median | newest commit age, days |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
        *(_row(arm, item) for arm, item in summaries),
        "",
    ]
    return "\n".join(lines)


def write_results(
    rows: Sequence[dict[str, Any]],
    out_dir: Path,
    *,
    day: str,
    questions_sha256: str,
    grades: Mapping[str, Any] | None = None,
) -> None:
    """The published results of a scored run: counts and statuses only (no answer text: it is third-party text) as JSON,
    and one table per pool as Markdown. `grades` (the judge round's output, by question and arm) fills the usefulness
    columns; without it they say "not graded"."""
    out_dir.mkdir(parents=True, exist_ok=True)
    answers = []
    for row in rows:
        grade = (grades or {}).get(row["question_id"], {}).get(row["arm"])
        answers.append(
            {
                **row,
                "grade": grade["grade"] if grade else None,
                "must_haves_found": len(grade["found"]) if grade else None,
                "contradicting": grade.get("contradicting", 0) if grade else None,
            }
        )
    summary = []
    sections = []
    for pool in (*POOLS, "all"):
        chosen = [row for row in answers if pool == "all" or row["pool"] == pool]
        per_arm = []
        for arm in ARMS:
            item = _summarise([row for row in chosen if row["arm"] == arm], grades)
            summary.append({"pool": pool, "arm": arm, **item})
            per_arm.append((arm, item))
        sections.append(_table("All pools" if pool == "all" else f"Pool {pool}", per_arm))
    document = {
        "schema": 1,
        "status": "interim",
        "day": day,
        "questions_sha256": questions_sha256,
        "answers": answers,
        "summary": summary,
    }
    (out_dir / f"results-{day}.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    header = f"# Engineering Corpus against GitMCP: results of {day}\n\n{STATUS_NOTE}\n\n"
    (out_dir / f"results-{day}.md").write_text(header + "\n".join(sections), encoding="utf-8")


# ---------------------------------------------------------------- the command line

RESULTS_DIR = ENGINE / "eval" / "tool-comparison" / "results"


def _arms(value: str) -> tuple[str, ...]:
    chosen = tuple(part for part in value.split(",") if part)
    unknown = set(chosen) - set(ARMS)
    if not chosen or unknown:
        raise argparse.ArgumentTypeError(f"arms are some of {','.join(ARMS)}; got {value!r}")
    return chosen


def check_folder(data_dir: Path, folder: str, folder_of: Mapping[str, str]) -> list[str]:
    """The repos the folder `folder` should hold that the index in `data_dir` does not list (empty when it is the right
    folder): a night pass pointed at the gate folder would otherwise load the model and answer from the wrong index."""
    registry = data_dir / "registry.sqlite"
    if not registry.is_file():
        return sorted(repo for repo, where in folder_of.items() if where == folder)
    with closing(sqlite3.connect(f"file:{registry}?mode=ro", uri=True)) as connection:
        held = {row[0] for row in connection.execute("select canonical_id from repos")}
    return sorted(repo for repo, where in folder_of.items() if where == folder and repo not in held)


def check_out(out: Path, engine: Path | None = None) -> None:
    """The run folder holds the answers as the tools returned them, which is third-party text: it must stay under the
    engine's untracked `data/` folder, never in a tracked tree."""
    root = (engine or ENGINE) / "data"
    if not out.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"{out}: the run folder holds third-party text and must be under {root}")


async def _run(args: argparse.Namespace, plan: list[Call]) -> dict[str, Any]:
    out = Path(args.out)
    only = tuple(part for part in args.only.split(",") if part)
    plan = [call for call in plan if call.arm in args.arms]
    missing = check_folder(Path(args.data_dir), args.folder, load_folders())
    if missing:
        raise ValueError(f"{args.data_dir} is not the {args.folder} folder: it does not list {', '.join(missing)}")
    server = server_parameters(Path(args.data_dir))
    check_out(out)
    check_resume(out, args.resume)
    out.mkdir(parents=True, exist_ok=True)
    common = {
        "out_dir": out,
        "day": args.day,
        "only": only,
        "folder": args.folder,
        "resume": args.resume,
        "questions_file": Path(args.questions),
    }
    async with OursArm(server) as ours:
        # GitMCP has no folder: its calls are made in the gate pass.
        if args.folder == "gate" and "gitmcp" in args.arms:
            async with GitMcpClient(log=jsonl_logger(out / CALLS_FILE)) as gitmcp:
                return await run_plan(plan, ours=ours, gitmcp=gitmcp, **common)
        return await run_plan(plan, ours=ours, gitmcp=None, **common)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tool_comparison", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--questions",
        default=str(QUESTIONS_FILE),
        help="the question file (default: the frozen set); another file is for a path check; its digest is recorded",
    )
    commands.add_parser("plan", parents=[shared], help="print every call of the plan and the counts; sends nothing")
    run = commands.add_parser("run", parents=[shared], help="run the plan (loads our model: heavy; asks GitMCP)")
    run.add_argument("--out", required=True, help="the run folder (results.jsonl, calls.jsonl, run.json), untracked")
    run.add_argument("--folder", required=True, choices=FOLDERS, help="the index folder of this pass")
    run.add_argument("--data-dir", required=True, help="that folder: data/ for gate, data/compare/ for night")
    run.add_argument("--only", default="", help="question ids, comma separated")
    run.add_argument("--arms", type=_arms, default=ARMS, help=f"some of {','.join(ARMS)} (default all)")
    run.add_argument(
        "--resume", action="store_true", help="continue a run (the second folder's pass): ask only what has no result"
    )
    run.add_argument("--day", default=datetime.now(UTC).strftime("%Y-%m-%d"))
    score = commands.add_parser("score", parents=[shared], help="score a run folder and write the results")
    score.add_argument("--run", required=True)
    score.add_argument("--out", default=str(RESULTS_DIR))
    score.add_argument("--engine", default=str(ENGINE))
    score.add_argument("--grades", help="the judge round's grades, JSON by question and arm")
    args = parser.parse_args(argv)
    questions = load_questions(Path(args.questions))
    plan = build_plan(questions, load_folders())
    if args.command == "plan":
        print(describe_plan(plan), end="")
        return 0
    if args.command == "run":
        if not os.environ.get("CORPUS_BENCH_SERVER_PYTHON"):
            print(
                "CORPUS_BENCH_SERVER_PYTHON must name the python of the environment holding the wheel under test "
                "(the run asks that wheel's server, not this checkout's)",
                file=sys.stderr,
            )
            return 2
        try:
            summary = anyio.run(_run, args, plan)
        except (ValueError, RunExists) as error:
            print(error, file=sys.stderr)
            return 2
        print(json.dumps(summary))
        return 0
    run_dir = Path(args.run)
    sessions = json.loads((run_dir / RUN_FILE).read_text(encoding="utf-8"))["sessions"]
    pins = load_pins(Path(args.engine))
    files = GitFiles(pins)
    rows = score_run(run_dir, plan, questions, files, day=sessions[-1]["day"], commit_date=files.commit_date)
    grades = json.loads(Path(args.grades).read_text(encoding="utf-8")) if args.grades else None
    write_results(
        rows, Path(args.out), day=sessions[-1]["day"], questions_sha256=sessions[-1]["questions_sha256"], grades=grades
    )
    print(f"{len(rows)} answers scored, written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

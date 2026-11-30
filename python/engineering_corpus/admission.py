"""The queued-work cap of `corpus serve --http --max-queued-seconds`.

Searches run one at a time in the engine, so a burst of them queues, and a caller that gave up still has its search run
to the end. The cap keeps the service time already admitted under a budget of seconds: a `tools/call` is admitted when
the calls in flight plus its own weight stay within the budget, and is otherwise refused at once with a 503 and
`Retry-After: 1`, before any work is done. A tool's weight is the seconds one call of it takes, as measured; everything
that is not a tool call (listing the tools, `ping`, the handshake) weighs nothing and is never refused.

Two things keep the cap from refusing everything. A call that finds nothing else in flight is always admitted, however
heavy it is. And the budget is never below the time of two searches, so a server set with a small budget still runs two
at once.
"""

import json
import math
from collections.abc import Mapping, Sequence

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MIN_SLOTS = 2
SEARCH = "corpus_search"
# The 95th-percentile time of one `corpus_search` on the node that serves the hosted tier, in seconds, measured on a
# small index with two embedding threads while the index loop ran beside it. The figure for a full library replaces it.
SEARCH_SECONDS = 0.36
# What a call of each tool costs, in searches: the tool's own 95th percentile over a search's, never under a tenth.
# Compare and explore count as one until a full library says more. ChatGPT's `search` and `fetch` run a
# `corpus_search` and a `corpus_read`.
_WEIGHTS = {
    "corpus_search": 1.0,
    "corpus_compare": 1.0,
    "corpus_explore": 1.0,
    "corpus_context": 0.45,
    "corpus_grep": 0.3,
    "corpus_read": 0.15,
    "corpus_symbols": 0.15,
    "corpus_references": 0.15,
    "corpus_package": 0.1,
    "corpus_usage": 0.1,
    "corpus_repos": 0.1,
    "corpus_status": 0.1,
    "search": 1.0,
    "fetch": 0.15,
}
TOOL_SECONDS: Mapping[str, float] = {name: weight * SEARCH_SECONDS for name, weight in _WEIGHTS.items()}
# The two paths a tool call can arrive on: the corpus tools, and ChatGPT's search and fetch.
_CALL_PATHS = frozenset({"/mcp", "/chatgpt/mcp"})


class Load:
    """What is in flight, and whether one more call fits. Not thread-safe: the app runs on one event loop."""

    def __init__(self, budget: float | None, seconds: Mapping[str, float] = TOOL_SECONDS) -> None:
        if budget is not None and not (math.isfinite(budget) and budget > 0):
            raise ValueError(f"--max-queued-seconds must be a positive number of seconds, not {budget!r}")
        self.seconds_of = seconds
        self.ceiling = None if budget is None else max(budget, MIN_SLOTS * seconds[SEARCH])
        self.in_flight = 0
        self.seconds = 0.0

    def weigh(self, body: bytes) -> list[float]:
        """The weight of each tool call in a JSON-RPC body, one message or a batch; a body that is not that, and a call
        of a tool that is not weighed, weigh nothing."""
        try:
            message = json.loads(body)
        except (ValueError, RecursionError):
            return []
        weights = []
        for item in message if isinstance(message, list) else [message]:
            if not isinstance(item, dict) or item.get("method") != "tools/call":
                continue
            params = item.get("params")
            name = params.get("name") if isinstance(params, dict) else None
            weight = self.seconds_of.get(name) if isinstance(name, str) else None
            if weight:
                weights.append(weight)
        return weights

    def admit(self, weights: Sequence[float]) -> bool:
        """Take these weights if they fit, and say so; a call that finds nothing else in flight always fits."""
        if not weights:
            return True
        need = sum(weights)
        if self.ceiling is not None and self.in_flight and self.seconds + need > self.ceiling:
            return False
        self.in_flight += len(weights)
        self.seconds += need
        return True

    def release(self, weights: Sequence[float]) -> None:
        self.in_flight -= len(weights)
        self.seconds = 0.0 if self.in_flight == 0 else self.seconds - sum(weights)


class Admission:
    """Reads a tool call's body, asks the `Load` whether it fits and, if not, answers 503 with `Retry-After: 1` without
    passing it on. A body over `max_body` bytes is passed on whole and unread: the app behind refuses it cheaply."""

    def __init__(self, app: ASGIApp, *, load: Load, max_body: int) -> None:
        self.app = app
        self.load = load
        self.max_body = max_body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] not in _CALL_PATHS:
            await self.app(scope, receive, send)
            return
        held: list[Message] = []
        size = 0
        complete = False
        while True:
            message = await receive()
            held.append(message)
            if message["type"] != "http.request":
                break  # the client went away
            size += len(message.get("body", b""))
            if not message.get("more_body", False):
                complete = True
                break
            if size > self.max_body:
                break

        async def replay() -> Message:
            return held.pop(0) if held else await receive()

        weights = (
            self.load.weigh(b"".join(m.get("body", b"") for m in held)) if complete and size <= self.max_body else []
        )
        if not self.load.admit(weights):
            busy = PlainTextResponse("busy: try again in a second", status_code=503, headers={"Retry-After": "1"})
            await busy(scope, receive, send)
            return
        try:
            await self.app(scope, replay, send)
        finally:
            self.load.release(weights)

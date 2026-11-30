"""A bearer token for the HTTP server: `corpus serve --http --token-file PATH`.

The token lives in a file, never on the command line (`ps` shows argv to every user of the machine) and never in the
environment. The file holds the current token on line 1 and, during a rotation, the previous one on line 2: the new
token goes first, the Worker or the client is switched, and the old line is removed a day later. The file is read
again whenever its modification time changes, so a rotation needs no restart. A file that is not valid when the server
starts is refused with the reason; one that becomes invalid while it runs is ignored (the tokens it had stay), with a
warning that names the file and never a token.
"""

from __future__ import annotations

import hmac
import logging
import os
import re
from collections.abc import Collection
from pathlib import Path

from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger("engineering_corpus.auth")

# Printable ASCII without spaces, long enough that guessing it is not a plan: `openssl rand -base64 32` makes 44.
MIN_TOKEN_CHARS = 32
MAX_TOKEN_CHARS = 256
_TOKEN = re.compile(rf"[\x21-\x7e]{{{MIN_TOKEN_CHARS},{MAX_TOKEN_CHARS}}}")
# The caller's own label for a request, logged on a refusal only when it cannot carry a newline or an escape sequence.
_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


class TokenFile:
    """The tokens in one file: at most two, the current one and the previous one."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._tokens, self._stamp = self._load()
        if os.name != "nt" and path.stat().st_mode & 0o077:
            log.warning("the token file %s can be read by other users: chmod 600 %s", path, path)

    def _load(self) -> tuple[tuple[bytes, ...], int]:
        try:
            stamp = self.path.stat().st_mtime_ns
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise ValueError(
                f"the token file {self.path} does not exist: make one with "
                f"`openssl rand -base64 32 > {self.path}` and `chmod 600 {self.path}`"
            ) from None
        except UnicodeDecodeError:
            raise ValueError(f"the token file {self.path} is not text: it holds one token per line, in ASCII") from None
        except OSError as exc:
            raise ValueError(
                f"the token file {self.path} cannot be read ({exc.strerror or type(exc).__name__})"
            ) from None
        lines = [line.removesuffix("\r") for line in text.split("\n")]
        if lines and lines[-1] == "":
            lines.pop()
        if not lines:
            raise ValueError(f"the token file {self.path} holds no token: put one on line 1")
        if len(lines) > 2:
            raise ValueError(
                f"the token file {self.path} has {len(lines)} lines: at most two, the current token and the "
                "previous one"
            )
        for number, line in enumerate(lines, start=1):
            if not _TOKEN.fullmatch(line):
                raise ValueError(
                    f"line {number} of the token file {self.path} is not a token: it must be {MIN_TOKEN_CHARS} to "
                    f"{MAX_TOKEN_CHARS} printable ASCII characters with no space"
                )
        if len(lines) == 2 and lines[0] == lines[1]:
            raise ValueError(f"lines 1 and 2 of the token file {self.path} are the same token")
        return tuple(line.encode("ascii") for line in lines), stamp

    def _current(self) -> tuple[bytes, ...]:
        try:
            stamp = self.path.stat().st_mtime_ns
        except OSError:
            stamp = None
        if stamp is not None and stamp != self._stamp:
            try:
                self._tokens, self._stamp = self._load()
            except ValueError as why:
                self._stamp = stamp  # say it once per change, not once per request
                log.warning("%s: keeping the tokens it had", why)
        return self._tokens

    def accepts(self, authorization: str | None) -> bool:
        """Whether an `Authorization` header value is `Bearer <a token of the file>`. Every token is compared, whatever
        the first answer, and in constant time."""
        scheme, _, credentials = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not credentials:
            return False
        presented = credentials.encode("utf-8")
        matched = False
        for token in self._current():
            matched |= hmac.compare_digest(presented, token)
        return matched


def _request_id(value: str | None) -> str:
    return value if value is not None and _REQUEST_ID.fullmatch(value) else "none"


class BearerToken:
    """Refuses with an empty 401 every request that does not carry the token: no hint, no `WWW-Authenticate`, and it
    runs before anything else, so a stranger learns nothing from the Host and Origin texts either. The `open_paths`
    are the exceptions, each matched whole and for GET and HEAD only: a path that answers a constant and reaches
    nothing (a liveness probe)."""

    def __init__(self, app: ASGIApp, *, tokens: TokenFile, open_paths: Collection[str] = ()) -> None:
        self.app = app
        self.tokens = tokens
        self.open_paths = frozenset(open_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        headers = Headers(scope=scope)
        if (scope["path"] in self.open_paths and scope["method"] in ("GET", "HEAD")) or self.tokens.accepts(
            headers.get("authorization")
        ):
            await self.app(scope, receive, send)
            return
        log.warning("auth refused, request %s", _request_id(headers.get("x-request-id")))
        await Response(status_code=401)(scope, receive, send)

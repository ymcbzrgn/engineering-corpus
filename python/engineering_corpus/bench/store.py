"""Record and replay for the benchmark: each tool's raw answer is stored under a hash of its request, so
scoring never calls a service and anyone can score the same answers again.

- The key is the SHA-256 of the canonical JSON of the request and the store's schema version, so a new schema never
  replays an old answer (`affaan-m/ECC@b38be6a scripts/lib/eval-harness/replay.js:33-145`, `canonical.js:14-45`, MIT).
- Replay fails closed: a missing entry, one that does not parse or whose answer no longer matches its hash, and one
  recorded for another request are errors, never an empty answer (same source).
- A request holds only what changes the answer, never a credential (`harry0703/MoneyPrinterTurbo@4318f3a
  app/services/material_cache.py:119-143`, MIT), and an entry is written through a temporary file, `fsync` and
  `os.replace` (`material_cache.py:369-391`).
"""

import hashlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path

SCHEMA = 1
# The tool's name is the entry's folder.
_TOOL = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_CREDENTIAL = re.compile(r"token|authorization|api[_-]?key|secret|password|cookie", re.IGNORECASE)


class ReplayError(Exception):
    """No answer to replay: `kind` is "missing", "corrupt" or "mismatch"."""

    def __init__(self, kind: str, key: str) -> None:
        super().__init__(f"{kind} answer {key}")
        self.kind = kind
        self.key = key


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256(value: object) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def request_key(request: Mapping[str, object]) -> str:
    return _sha256({"schema": SCHEMA, "request": request})


def _credential_key(value: object) -> str | None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if _CREDENTIAL.search(str(key)):
                return str(key)
            if found := _credential_key(item):
                return found
    elif isinstance(value, list | tuple):
        for item in value:
            if found := _credential_key(item):
                return found
    return None


class Store:
    """One JSON file per answer, at `<root>/<tool>/<key>.json`."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, request: Mapping[str, object]) -> tuple[Path, str]:
        tool = request.get("tool")
        if not isinstance(tool, str) or not _TOOL.fullmatch(tool):
            raise ValueError(f"a request's tool must be a plain lowercase name, got {tool!r}")
        key = request_key(request)
        return self.root / tool / f"{key}.json", key

    def put(self, request: Mapping[str, object], response: object, *, now: str) -> str:
        """Store `response` as the answer to `request`, replacing an older one, and return its key."""
        if found := _credential_key(request):
            raise ValueError(f"a request must not hold a credential ({found!r}); keep it in the adapter")
        path, key = self._path(request)
        entry = {
            "schema": SCHEMA,
            "key": key,
            "request": request,
            "response": response,
            "response_sha256": _sha256(response),
            "recorded_at": now,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f".{path.name}.partial")
        with partial.open("w", encoding="utf-8") as handle:
            handle.write(canonical(entry))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, path)
        return key

    def get(self, request: Mapping[str, object]) -> object:
        """The recorded answer to `request`; ReplayError when there is none to trust."""
        path, key = self._path(request)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise ReplayError("missing", key) from None
        try:
            entry = json.loads(text)
        except ValueError:
            raise ReplayError("corrupt", key) from None
        if not isinstance(entry, dict) or "response" not in entry:
            raise ReplayError("corrupt", key)
        if entry.get("response_sha256") != _sha256(entry["response"]):
            raise ReplayError("corrupt", key)
        if (
            entry.get("schema") != SCHEMA
            or entry.get("key") != key
            or canonical(entry.get("request")) != canonical(request)
        ):
            raise ReplayError("mismatch", key)
        return entry["response"]

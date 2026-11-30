"""No log line of the HTTP server holds a secret or a user's text. The server is started for real (uvicorn, a port
of its own) with a token file, four kinds of call are sent, each carrying a canary, and every logger is read afterwards,
uvicorn's access log and the SDK's included. The canaries are the token, a wrong token, a query, an argument the tool
refuses (a validation message echoes its input) and a body over the size limit."""

import json
import logging
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn

from engineering_corpus.server import MAX_REQUEST_BYTES, build_chatgpt_server, http_app
from test_hostile_inputs import served
from test_http_token import CURRENT, bearer, token_file

QUERY_CANARY = "canary-query-8f3a1c"
ARGUMENT_CANARY = "canary-argument-2b9d7e"
BODY_CANARY = "canary-body-6e4c0a"
WRONG_SECRET = "canary-wrong-secret-" + "q" * 30


@pytest.fixture
def running(tmp_path: Path) -> Iterator[str]:
    server, _ = served()
    app = http_app(
        server, build_chatgpt_server(server), token_file=token_file(tmp_path, CURRENT), repos_indexed=lambda: 0
    )
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="debug", log_config=None, lifespan="on")
    uvicorn_server = uvicorn.Server(config)
    thread = threading.Thread(target=uvicorn_server.run, daemon=True)
    thread.start()
    for _ in range(500):
        if uvicorn_server.started:
            break
        threading.Event().wait(0.01)
    assert uvicorn_server.started, "the server did not start"
    port = uvicorn_server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    uvicorn_server.should_exit = True
    thread.join(10)


def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


def test_no_log_line_holds_a_token_a_query_or_an_argument(running: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with httpx2.Client(base_url=running, timeout=20) as client:
        valid = client.post("/mcp", json=call("corpus_search", {"query": QUERY_CANARY}), headers=bearer(CURRENT))
        refused_argument = client.post(
            "/mcp", json=call("corpus_search", {"query": "retry", "k": ARGUMENT_CANARY}), headers=bearer(CURRENT)
        )
        wrong = client.post("/mcp", json=call("corpus_search", {"query": QUERY_CANARY}), headers=bearer(WRONG_SECRET))
        too_big = client.post(
            "/mcp",
            content=json.dumps(call("corpus_search", {"query": BODY_CANARY}) | {"padding": "x" * MAX_REQUEST_BYTES}),
            headers={**bearer(CURRENT), "content-type": "application/json"},
        )
        health = client.get("/healthz", headers=bearer(CURRENT))
        live = client.get("/livez")
    assert valid.status_code == 200
    # The tool refuses the argument: pydantic's message quotes its input, so the canary is in the answer, which is the
    # caller's own text going back to the caller, and it must not reach the log.
    assert refused_argument.status_code == 200 and refused_argument.json()["result"]["isError"] is True
    assert ARGUMENT_CANARY in refused_argument.text
    assert valid.json()["result"].get("isError") in (None, False)
    assert wrong.status_code == 401
    assert too_big.status_code in (400, 413, 422)
    assert health.status_code == 200 and live.status_code == 200
    logged = caplog.text
    assert logged, "the test captured no log at all"
    assert "POST /mcp" in logged  # uvicorn's access log is among what was read
    for secret in (CURRENT, WRONG_SECRET, QUERY_CANARY, ARGUMENT_CANARY, BODY_CANARY):
        assert secret not in logged, secret

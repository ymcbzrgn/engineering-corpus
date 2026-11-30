"""`corpus serve --http --token-file`: every request except `GET /livez` needs `Authorization: Bearer <token>`,
the token comes from a file (never argv or the environment), the file may hold the previous token on line 2 so a
rotation has no gap, and a refused request reaches nothing: not the engine, not the Host and Origin texts, and no
log line holds a token."""

import logging
import os
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from engineering_corpus import cli
from engineering_corpus.auth import MAX_TOKEN_CHARS, MIN_TOKEN_CHARS, TokenFile
from engineering_corpus.server import build_chatgpt_server, http_app
from test_hostile_inputs import HEADERS, LISTING, PATHS, Engine, served

CURRENT = "current-" + "k" * 40
PREVIOUS = "previous-" + "m" * 40
ELSE = "someone-" + "z" * 40


def token_file(tmp_path: Path, *tokens: str, mode: int = 0o600) -> Path:
    path = tmp_path / "token"
    path.write_text("".join(f"{token}\n" for token in tokens), encoding="utf-8")
    path.chmod(mode)
    return path


def app_for(path: Path, allowed_hosts: tuple[str, ...] = ()) -> tuple[TestClient, Engine]:
    server, engine = served()
    app = http_app(server, build_chatgpt_server(server), allowed_hosts=allowed_hosts, token_file=path)
    return TestClient(app, base_url="http://127.0.0.1:8765"), engine


def bearer(token: str) -> dict[str, str]:
    return {**HEADERS, "authorization": f"Bearer {token}"}


@pytest.mark.parametrize("path", PATHS)
def test_a_request_without_the_token_is_401_with_an_empty_body_and_reaches_nothing(tmp_path: Path, path: str) -> None:
    client, engine = app_for(token_file(tmp_path, CURRENT))
    with client:
        missing = client.post(path, json=LISTING, headers=HEADERS)
        wrong = client.post(path, json=LISTING, headers=bearer(ELSE))
        wrong_scheme = client.post(path, json=LISTING, headers={**HEADERS, "authorization": f"Basic {CURRENT}"})
        bare = client.post(path, json=LISTING, headers={**HEADERS, "authorization": CURRENT})
        padded = client.post(path, json=LISTING, headers=bearer(CURRENT + " "))
        prefix = client.post(path, json=LISTING, headers=bearer(CURRENT[:-1]))
        longer = client.post(path, json=LISTING, headers=bearer(CURRENT + "x"))
        get = client.get(path, headers=HEADERS)
    for refused in (missing, wrong, wrong_scheme, bare, padded, prefix, longer, get):
        assert refused.status_code == 401
        assert refused.content == b""
        assert "www-authenticate" not in refused.headers
    assert engine.reached == []


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_the_token_is_accepted_whatever_the_case_of_the_scheme(tmp_path: Path, path: str, scheme: str) -> None:
    client, _ = app_for(token_file(tmp_path, CURRENT))
    with client:
        answer = client.post(path, json=LISTING, headers={**HEADERS, "authorization": f"{scheme} {CURRENT}"})
    assert answer.status_code == 200


def test_the_previous_token_on_line_2_is_accepted_too(tmp_path: Path) -> None:
    client, _ = app_for(token_file(tmp_path, CURRENT, PREVIOUS))
    with client:
        current = client.post("/mcp", json=LISTING, headers=bearer(CURRENT))
        previous = client.post("/mcp", json=LISTING, headers=bearer(PREVIOUS))
        other = client.post("/mcp", json=LISTING, headers=bearer(ELSE))
    assert (current.status_code, previous.status_code, other.status_code) == (200, 200, 401)


def test_a_rotation_takes_effect_without_a_restart(tmp_path: Path) -> None:
    path = token_file(tmp_path, CURRENT)
    client, _ = app_for(path)
    with client:
        assert client.post("/mcp", json=LISTING, headers=bearer(CURRENT)).status_code == 200
        assert client.post("/mcp", json=LISTING, headers=bearer(PREVIOUS)).status_code == 401
        # New token first, the old one second: both work. The write moves the mtime by a whole second.
        path.write_text(f"{PREVIOUS}\n{CURRENT}\n", encoding="utf-8")
        stamp = path.stat().st_mtime_ns + 1_000_000_000
        os.utime(path, ns=(stamp, stamp))
        assert client.post("/mcp", json=LISTING, headers=bearer(PREVIOUS)).status_code == 200
        assert client.post("/mcp", json=LISTING, headers=bearer(CURRENT)).status_code == 200
        # The old one removed: it stops working.
        path.write_text(f"{PREVIOUS}\n", encoding="utf-8")
        os.utime(path, ns=(stamp + 1_000_000_000, stamp + 1_000_000_000))
        assert client.post("/mcp", json=LISTING, headers=bearer(CURRENT)).status_code == 401
        assert client.post("/mcp", json=LISTING, headers=bearer(PREVIOUS)).status_code == 200


def test_a_file_replaced_with_garbage_keeps_the_last_good_tokens_and_logs_no_token(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = token_file(tmp_path, CURRENT)
    client, _ = app_for(path)
    with client, caplog.at_level(logging.INFO):
        path.write_text("x9y8z7q6\n", encoding="utf-8")
        stamp = path.stat().st_mtime_ns + 1_000_000_000
        os.utime(path, ns=(stamp, stamp))
        assert client.post("/mcp", json=LISTING, headers=bearer(CURRENT)).status_code == 200
    assert "x9y8z7q6" not in caplog.text
    assert CURRENT not in caplog.text
    assert "keeping the tokens it had" in caplog.text


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("", id="empty"),
        pytest.param("\n\n", id="blank lines"),
        pytest.param("short\n", id="short"),
        pytest.param("a" * (MIN_TOKEN_CHARS - 1) + "\n", id="one short"),
        pytest.param("a" * (MAX_TOKEN_CHARS + 1) + "\n", id="too long"),
        pytest.param("has a space " + "a" * 40 + "\n", id="space"),
        pytest.param("tab\t" + "a" * 40 + "\n", id="tab"),
        pytest.param("ünïcode-" + "a" * 40 + "\n", id="non ascii"),
        pytest.param("\x1b[2J" + "a" * 40 + "\n", id="control"),
        pytest.param(f"{CURRENT}\n{PREVIOUS}\n{ELSE}\n", id="three tokens"),
        pytest.param(f"{CURRENT}\n\n{PREVIOUS}\n", id="blank line between"),
        pytest.param(f"{CURRENT}\n{CURRENT}\n", id="the same token twice"),
    ],
)
def test_a_token_file_that_is_not_one_or_two_good_tokens_refuses_to_start(tmp_path: Path, content: str) -> None:
    path = tmp_path / "token"
    path.write_text(content, encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(ValueError) as refused:
        TokenFile(path)
    message = str(refused.value)
    assert str(path) in message
    for line in content.splitlines():
        if len(line) >= 8:
            assert line not in message


def test_a_missing_token_file_says_how_to_make_one(tmp_path: Path) -> None:
    path = tmp_path / "nope" / "token"
    with pytest.raises(ValueError) as refused:
        TokenFile(path)
    assert str(path) in str(refused.value)
    assert "openssl rand -base64 32" in str(refused.value)


def test_a_token_file_other_users_can_read_is_a_warning_not_a_refusal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX file modes")
    with caplog.at_level(logging.WARNING):
        TokenFile(token_file(tmp_path, CURRENT, mode=0o644))
    assert "chmod 600" in caplog.text
    assert CURRENT not in caplog.text


def test_the_token_is_checked_before_the_host_and_origin_so_a_stranger_learns_nothing_from_them(
    tmp_path: Path,
) -> None:
    client, engine = app_for(token_file(tmp_path, CURRENT))
    with client:
        stranger = client.post("/mcp", json=LISTING, headers={**HEADERS, "host": "evil.example"})
        stranger_page = client.post("/mcp", json=LISTING, headers={**HEADERS, "origin": "https://evil.example"})
        known = client.post("/mcp", json=LISTING, headers={**bearer(CURRENT), "host": "evil.example"})
    assert (stranger.status_code, stranger_page.status_code) == (401, 401)
    assert stranger.content == b"" and stranger_page.content == b""
    assert known.status_code == 421  # the Host rule still holds once the token is right
    assert engine.reached == []


def test_a_refused_request_logs_its_request_id_only_when_it_is_plain_and_never_a_token(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, _ = app_for(token_file(tmp_path, CURRENT))
    with client, caplog.at_level(logging.INFO):
        client.post("/mcp", json=LISTING, headers={**bearer(ELSE), "x-request-id": "3f2a-90bc"})
        client.post("/mcp", json=LISTING, headers={**bearer(ELSE), "x-request-id": "evil\x1b[2Jlog"})
        client.post("/mcp", json=LISTING, headers={**bearer(ELSE), "x-request-id": "a" * 65})
        client.post("/mcp", json=LISTING, headers=bearer(ELSE))
    refused = [record.getMessage() for record in caplog.records if "auth refused" in record.getMessage()]
    assert refused == [
        "auth refused, request 3f2a-90bc",
        "auth refused, request none",
        "auth refused, request none",
        "auth refused, request none",
    ]
    assert ELSE not in caplog.text and CURRENT not in caplog.text
    assert "\x1b" not in caplog.text


def test_serve_without_a_token_file_stays_open_as_before() -> None:
    server, _ = served()
    with TestClient(http_app(server, build_chatgpt_server(server)), base_url="http://127.0.0.1:8765") as client:
        assert client.post("/mcp", json=LISTING, headers=HEADERS).status_code == 200


def test_serve_hands_its_token_file_to_the_http_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    from engineering_corpus import server as server_module

    built, _ = served()
    path = token_file(tmp_path, CURRENT)
    monkeypatch.setattr(server_module, "engine_server", lambda data_dir, **options: built)
    apps: list[Any] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: apps.append(app))
    server_module.serve(tmp_path, http=True, token_file=path)
    with TestClient(apps[0], base_url="http://127.0.0.1:8765") as client:
        assert client.post("/mcp", json=LISTING, headers=HEADERS).status_code == 401
        assert client.post("/mcp", json=LISTING, headers=bearer(CURRENT)).status_code == 200


def test_the_cli_refuses_a_token_file_without_http(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = token_file(tmp_path, CURRENT)
    assert cli.main(["serve", "--token-file", str(path), "--data-dir", str(tmp_path)]) == 2
    assert "--token-file applies to the HTTP server: add --http" in capsys.readouterr().err


def test_the_cli_names_a_bad_token_file_and_starts_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from engineering_corpus import server as server_module

    built, _ = served()
    monkeypatch.setattr(server_module, "engine_server", lambda data_dir, **options: built)
    path = tmp_path / "token"
    path.write_text("x1y2z3q4\n", encoding="utf-8")
    assert cli.main(["serve", "--http", "--token-file", str(path), "--data-dir", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert str(path) in err
    assert "x1y2z3q4" not in err

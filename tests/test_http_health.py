"""`/livez` and `/healthz` of the HTTP server, the two paths a hosted node's probes and its front end read.

`/livez` is a constant "ok" that needs no token and reaches nothing, so a probe can run before and without a secret.
`/healthz` needs the token when the server has one, and reads the registry without opening it for writing: it reports
the repos the node holds, it never searches, and a registry it cannot read is a 503 that says when to retry."""

import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from engineering_corpus import __version__, cli
from engineering_corpus.licence import LicenceClass
from engineering_corpus.registry import (
    Repo,
    SecretScan,
    count_indexed_repos,
    open_registry,
    set_head_commit,
    upsert_repo,
)
from engineering_corpus.server import build_chatgpt_server, http_app
from test_hostile_inputs import HEADERS, Engine, served
from test_http_token import CURRENT, ELSE, bearer, token_file


def three() -> int:
    return 3


def app_for(
    tmp_path: Path, *, secret: bool = True, repos: Callable[[], int] | None = three
) -> tuple[TestClient, Engine]:
    server, engine = served()
    app = http_app(
        server,
        build_chatgpt_server(server),
        token_file=token_file(tmp_path, CURRENT) if secret else None,
        repos_indexed=repos,
    )
    return TestClient(app, base_url="http://127.0.0.1:8765"), engine


def test_livez_answers_ok_with_no_token_and_reaches_nothing(tmp_path: Path) -> None:
    client, engine = app_for(tmp_path)
    with client:
        answer = client.get("/livez")
        head = client.head("/livez")
    assert (answer.status_code, answer.text) == (200, "ok")
    assert answer.headers["content-type"].startswith("text/plain")
    assert head.status_code == 200
    assert engine.reached == []


@pytest.mark.parametrize(
    "path", ["/livez/", "/livez/x", "//livez", "/LIVEZ", "/livezz", "/livez%2f", "/healthz", "/mcp"]
)
def test_only_that_exact_path_skips_the_token(tmp_path: Path, path: str) -> None:
    client, engine = app_for(tmp_path)
    with client:
        answer = client.get(path, follow_redirects=False)
    assert answer.status_code == 401
    assert answer.content == b""
    assert engine.reached == []


def test_livez_keeps_the_host_rule_and_is_open_to_a_read_only_not_to_a_post(tmp_path: Path) -> None:
    client, engine = app_for(tmp_path)
    with client:
        foreign = client.get("/livez", headers={"host": "evil.example"})
        stranger = client.post("/livez", json={}, headers=HEADERS)
        known = client.post("/livez", json={}, headers={**HEADERS, **bearer(CURRENT)})
    assert foreign.status_code == 421
    assert stranger.status_code == 401 and stranger.content == b""  # only GET and HEAD skip the token
    assert known.status_code != 200
    assert engine.reached == []


def test_healthz_needs_the_token_and_then_reports_the_version_and_the_repo_count(tmp_path: Path) -> None:
    client, engine = app_for(tmp_path)
    with client:
        missing = client.get("/healthz")
        wrong = client.get("/healthz", headers=bearer(ELSE))
        right = client.get("/healthz", headers=bearer(CURRENT))
    for refused in (missing, wrong):
        assert refused.status_code == 401
        assert refused.content == b""
    assert right.status_code == 200
    assert right.json() == {
        "status": "ok",
        "version": __version__,
        "repos_indexed": 3,
        "repos_planned": None,
        "in_flight": 0,
    }
    assert engine.reached == []  # it reads the registry and never searches


def test_healthz_is_open_when_the_server_has_no_token_file(tmp_path: Path) -> None:
    client, _ = app_for(tmp_path, secret=False)
    with client:
        answer = client.get("/healthz")
    assert answer.status_code == 200
    assert answer.json()["repos_indexed"] == 3


def test_a_registry_that_cannot_be_read_is_a_503_that_says_when_to_retry_and_shows_nothing_of_the_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> int:
        raise sqlite3.OperationalError("unable to open /private/place/registry.sqlite")

    client, _ = app_for(tmp_path, repos=broken)
    with client, caplog.at_level(logging.WARNING):
        answer = client.get("/healthz", headers=bearer(CURRENT))
    assert answer.status_code == 503
    assert answer.headers["retry-after"] == "1"
    assert answer.json() == {"status": "unavailable"}
    assert "unable to open /private/place" in caplog.text  # the operator's log says why, the caller's answer does not
    assert "/private/place" not in answer.text


def test_a_server_built_without_a_repo_count_has_no_healthz(tmp_path: Path) -> None:
    client, _ = app_for(tmp_path, repos=None)
    with client:
        assert client.get("/healthz", headers=bearer(CURRENT)).status_code == 404
        assert client.get("/livez").status_code == 200


def repo(name: str) -> Repo:
    return Repo(
        canonical_id=f"github.com/example/{name}",
        url=f"https://github.com/example/{name}",
        owner="example",
        default_branch="main",
        licence_spdx="MIT",
        licence_class=LicenceClass.P,
        licence_source="test",
    )


def indexed(conn: sqlite3.Connection, name: str) -> None:
    upsert_repo(conn, repo(name))
    set_head_commit(conn, f"github.com/example/{name}", "0" * 40, SecretScan.BETTERLEAKS)


def test_count_indexed_repos_is_zero_for_a_data_folder_with_no_registry_and_creates_none(tmp_path: Path) -> None:
    path = tmp_path / "data" / "registry.sqlite"
    assert count_indexed_repos(path) == 0
    assert not path.exists() and not path.parent.exists()


def test_count_indexed_repos_counts_the_repos_that_have_an_indexed_commit_as_corpus_status_does(tmp_path: Path) -> None:
    path = tmp_path / "registry.sqlite"
    with open_registry(path) as conn:
        indexed(conn, "one")
        indexed(conn, "two")
        upsert_repo(conn, repo("registered-only"))
    assert count_indexed_repos(path) == 2


def test_count_indexed_repos_opens_the_registry_read_only_so_it_migrates_and_writes_nothing(tmp_path: Path) -> None:
    # A registry written before the later columns: `open_registry` would add them, a read-only open cannot.
    path = tmp_path / "registry.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE repos (canonical_id TEXT PRIMARY KEY, head_commit TEXT)")
    conn.execute("INSERT INTO repos VALUES ('github.com/example/old', 'abc'), ('github.com/example/new', NULL)")
    conn.commit()
    conn.close()
    before = path.read_bytes()
    assert count_indexed_repos(path) == 1
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["registry.sqlite"]


def test_count_indexed_repos_connects_in_read_only_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "registry.sqlite"
    with open_registry(path) as conn:
        indexed(conn, "one")
    opened: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    real = sqlite3.connect

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        opened.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    assert count_indexed_repos(path) == 1
    [(args, kwargs)] = opened
    assert "mode=ro" in str(args[0]) and kwargs.get("uri") is True


def test_count_indexed_repos_names_a_file_that_is_not_a_registry(tmp_path: Path) -> None:
    path = tmp_path / "registry.sqlite"
    path.write_bytes(b"not a database" * 100)
    with pytest.raises(RuntimeError, match=r"registry\.sqlite cannot be read"):
        count_indexed_repos(path)


def test_serve_gives_the_http_app_the_count_of_the_registry_in_its_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    from engineering_corpus import server as server_module

    with open_registry(tmp_path / "registry.sqlite") as conn:
        indexed(conn, "one")
        indexed(conn, "two")
    built, _ = served()
    monkeypatch.setattr(server_module, "engine_server", lambda data_dir, **options: built)
    apps: list[Any] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: apps.append(app))
    server_module.serve(tmp_path, http=True, token_file=token_file(tmp_path, CURRENT))
    with TestClient(apps[0], base_url="http://127.0.0.1:8765") as client:
        assert client.get("/healthz", headers=bearer(CURRENT)).json()["repos_indexed"] == 2


def test_the_architecture_page_and_the_changelog_name_both_probe_paths() -> None:
    root = Path(__file__).resolve().parent.parent
    architecture = " ".join((root / "ARCHITECTURE.md").read_text(encoding="utf-8").split())
    unreleased = (
        (root / "CHANGELOG.md").read_text(encoding="utf-8").split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
    )
    for page in (architecture, " ".join(unreleased.split())):
        assert "`GET /livez`" in page and "`GET /healthz`" in page and "needs no token" in page


def test_every_text_that_says_a_request_needs_the_token_names_the_one_exception(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = Path(__file__).resolve().parent.parent
    with pytest.raises(SystemExit):
        cli._parser().parse_args(["serve", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    architecture = " ".join((root / "ARCHITECTURE.md").read_text(encoding="utf-8").split())
    unreleased = (
        (root / "CHANGELOG.md").read_text(encoding="utf-8").split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
    )
    assert "every HTTP request except `GET /livez` must carry" in help_text
    assert "every request except `GET /livez` then needs" in architecture
    assert "every request except `GET /livez` must carry" in " ".join(unreleased.split())


@pytest.mark.parametrize("secret", [True, False])
def test_a_refused_host_or_origin_on_livez_has_an_empty_body_so_it_names_no_host_and_no_flag(
    tmp_path: Path, secret: bool
) -> None:
    # `/livez` is open to a stranger, so its refusals say nothing: every other path explains the rule and names the
    # flag.
    client, _ = app_for(tmp_path, secret=secret)
    with client:
        host = client.get("/livez", headers={"host": "evil.example"})
        origin = client.get("/livez", headers={"origin": "https://evil.example"})
        head = client.head("/livez", headers={"host": "evil.example"})
    assert (host.status_code, origin.status_code, head.status_code) == (421, 403, 421)
    assert host.content == b"" and origin.content == b"" and head.content == b""


def test_the_changelog_says_a_refusal_on_livez_has_an_empty_body() -> None:
    root = Path(__file__).resolve().parent.parent
    unreleased = (
        (root / "CHANGELOG.md").read_text(encoding="utf-8").split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
    )
    assert "answers a foreign Host or Origin with an empty body" in " ".join(unreleased.split())


def test_every_other_path_still_explains_a_refused_host_and_names_the_flag(tmp_path: Path) -> None:
    client, _ = app_for(tmp_path)
    with client:
        refused = client.post("/mcp", json={}, headers={**HEADERS, **bearer(CURRENT), "host": "evil.example"})
    assert refused.status_code == 421
    assert "corpus serve --http --allowed-host evil.example" in refused.text

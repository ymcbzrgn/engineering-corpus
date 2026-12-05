"""Unit tests for the split shard CLI helpers (`export_shards`, `embed_shards`, `merge_shards`) and CUDA dylib check."""

from __future__ import annotations

import hashlib
import json
from base64 import b64encode
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from engineering_corpus import _onnxruntime, cli, github, shards
from engineering_corpus.github import RepoLabels, fetch_repo_labels
from engineering_corpus.hosted_decisions import HostedDecisions
from engineering_corpus.intake import IntakeError, load_slice_config, register_slice
from engineering_corpus.registry import SecretScan, list_repos, open_registry, set_head_commit
from engineering_corpus.shards import embed_shards, export_shards, merge_shards


def _key(n: int) -> str:
    return f"{n:064x}"


def _write_slice(path: Path, repos: list[tuple[str, str]]) -> None:
    lines = []
    for _owner_name, url in repos:
        lines.append("[[repos]]")
        lines.append(f'url = "{url}"')
        lines.append('default_branch = "main"')
        lines.append('licence = "MIT"')
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


@dataclass
class _FakeReport:
    repo: str
    head_commit: str = "a" * 40
    files: int = 2
    chunks: int = 3
    over_budget: int = 0
    skipped: list[tuple[str, str]] = field(default_factory=list)
    secrets_masked: int = 0
    reused: int = 3
    symbols: int = 0
    dependencies: int = 0
    unmatched_overrides: list[str] = field(default_factory=list)
    not_parsed: list[tuple[str, str]] = field(default_factory=list)
    head_commit_date: str | None = None
    newest_tag: tuple[str, str] | None = None
    upstream_error: str | None = None


class _FakeEngine:
    def __init__(self, missing_by_repo: dict[str, list[tuple[str, str]]]) -> None:
        self.missing_by_repo = missing_by_repo
        self.export_calls: list[str] = []
        self.embed_shard_calls: list[tuple[str, str]] = []
        self.merge_calls: list[tuple[str, list[str]]] = []
        self.merge_pins: list[str | None] = []
        self.removed: list[str] = []
        self.prune_calls: list[int] = []
        self.embed_texts_calls: list[int] = []

    def embed_profile(self) -> str:
        return "test-model@rev/fp32 max 1024 tokens, pipeline 1"

    def embedder_backend(self) -> str:
        return "cuda"

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        self.embed_texts_calls.append(len(texts))
        return [[0.5, 0.5] for _ in texts]

    def export_missing_chunks(
        self, canonical_id: str, url: str, branch: str, commit: str | None = None, scan_secrets: bool = True
    ) -> list[tuple[str, str]]:
        self.export_calls.append(canonical_id)
        return self.missing_by_repo.get(canonical_id, [])

    def embed_shard(self, input_path: Path, output_path: Path) -> tuple[int, int, str]:
        rows = [line for line in input_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        output_path.write_bytes(b"ECVEC01\x00")
        self.embed_shard_calls.append((input_path.name, output_path.name))
        return (len(rows), len(rows), "cuda")

    def index_repo_with_shards(
        self,
        canonical_id: str,
        url: str,
        branch: str,
        licence_class: str,
        licence_spdx: str | None,
        licence_source: str,
        shard_paths: list[Path],
        commit: str | None = None,
        scan_secrets: bool = True,
        licence_overrides: list[tuple[str, str]] = (),
    ) -> _FakeReport:
        self.merge_calls.append((canonical_id, [p.name for p in shard_paths]))
        self.merge_pins.append(commit)
        return _FakeReport(repo=canonical_id, head_commit=commit or "a" * 40)

    def prune_old_versions(self, older_than_seconds: int = 604800) -> tuple[int, int]:
        self.prune_calls.append(older_than_seconds)
        return (1, 1_000_000)

    def remove_repo(self, canonical_id: str) -> None:
        self.removed.append(canonical_id)


def test_export_embed_and_merge_shards_workflow(tmp_path: Path, monkeypatch) -> None:
    slice_toml = tmp_path / "slice.toml"
    _write_slice(
        slice_toml,
        [
            ("example/already", "https://github.com/example/already"),
            ("example/one", "https://github.com/example/one"),
            ("example/two", "https://github.com/example/two"),
            ("example/three", "https://github.com/example/three"),
        ],
    )
    engine = _FakeEngine(
        {
            "github.com/example/already": [],
            "github.com/example/one": [(_key(1), "a"), (_key(2), "b")],
            "github.com/example/two": [(_key(3), "c"), (_key(4), "d")],
            "github.com/example/three": [(_key(5), "e")],
        }
    )

    shards_dir = tmp_path / "shards"
    vectors_dir = tmp_path / "vectors"
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    # Export rotates at 3 chunks -> 2 shards, skips already-indexed repo.
    assert export_shards(slice_toml, shards_dir, data_dir, shard_size=3, scan_secrets=False, engine=engine) == 0
    manifest = json.loads((shards_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["total_chunks"] == 5
    assert manifest["repos_skipped_complete"] == 1
    assert manifest["shards"] == ["shard-0000.jsonl", "shard-0001.jsonl"]
    assert manifest["repo_shards"]["github.com/example/already"] == []
    assert manifest["repo_shards"]["github.com/example/two"] == ["shard-0000.ecvec", "shard-0001.ecvec"]

    # Embed shards and resume: second run skips already-created .ecvec files.
    assert embed_shards(shards_dir, vectors_dir, data_dir, smoke_chunks=2, max_hours=10.0, engine=engine) == 0
    assert engine.embed_shard_calls == [
        ("shard-0000.jsonl", "shard-0000.ecvec"),
        ("shard-0001.jsonl", "shard-0001.ecvec"),
    ]
    assert embed_shards(shards_dir, vectors_dir, data_dir, engine=engine) == 0
    assert len(engine.embed_shard_calls) == 2

    # Merge shards avoids GitHub network calls via monkeypatch and prunes every 2 repos + at end.
    monkeypatch.setattr("engineering_corpus.shards.fetch_repo_labels", lambda owner, name, tok: (None, None))
    assert (
        merge_shards(
            slice_toml,
            vectors_dir,
            data_dir,
            scan_secrets=False,
            prune_every=2,
            prune_age_seconds=0,
            engine=engine,
        )
        == 0
    )
    assert dict(engine.merge_calls)["github.com/example/already"] == []
    assert dict(engine.merge_calls)["github.com/example/two"] == ["shard-0000.ecvec", "shard-0001.ecvec"]
    # 4 repos with prune_every=2 -> mid-run at repo 2 and repo 4 + final prune = 3 calls, all with age 0.
    assert engine.prune_calls == [0, 0, 0]


@pytest.mark.parametrize(
    ("prune", "temporary", "missing"),
    [(False, False, False), (True, False, False), (True, True, False), (False, False, True)],
)
def test_hosted_merge_evicts_confirmed_repos_and_preserves_unverified_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prune: bool, temporary: bool, missing: bool
) -> None:
    revoked = "github.com/example/revoked"
    remaining = "github.com/example/remaining"
    config = tmp_path / "slice.toml"
    _write_slice(config, [(repo, f"https://{repo}") for repo in (revoked, remaining)])
    vectors = tmp_path / "vectors"
    vectors.mkdir()
    data = tmp_path / "data"
    registry = data / "registry.sqlite"
    with open_registry(registry) as conn:
        register_slice(conn, load_slice_config(config))
        for repo in (revoked, remaining):
            set_head_commit(conn, repo, "b" * 40, SecretScan.BETTERLEAKS)

    engine = _FakeEngine({})
    monkeypatch.setattr(shards, "_open_engine", lambda _: engine)
    monkeypatch.setattr(cli, "_github_token", lambda: None)
    organization = RepoLabels(archived=False, pushed_at=None, owner_type="Organization", public_confirmed=True)
    public = RepoLabels(archived=False, pushed_at=None, owner_type="User", public_confirmed=True)
    answers = {
        "revoked": fetch_repo_labels("example", "revoked", fetch=lambda url, headers: (404, {}, b""))
        if missing
        else (organization, None),
        "remaining": (None, "offline: timed out") if temporary else (public, None),
    }
    monkeypatch.setattr(shards, "fetch_repo_labels", lambda owner, name, token: answers[name])

    argv = ["merge-shards", str(config), "--vectors-dir", str(vectors), "--data-dir", str(data), "--hosted"]
    if prune:
        argv.append("--prune")
    assert cli.main(argv) == (2 if temporary else 1)
    assert engine.removed == [revoked]
    assert engine.merge_calls == ([] if temporary else [(remaining, [])])
    with open_registry(registry) as conn:
        assert [(repo.canonical_id, repo.head_commit) for repo in list_repos(conn)] == [
            (remaining, ("b" if temporary else "a") * 40)
        ]


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("missing file", "cannot read hosted decision file"),
        ("missing hashes", "requires both expected SHA256"),
        ("decision hash", "hosted decision SHA256 mismatch"),
        ("slice hash", "hosted slice SHA256 mismatch"),
        ("wrong slice binding", "different slice"),
        ("fresh", None),
        ("unpinned slice", None),
        ("stale", "older than 48 hours"),
        ("future", "future timestamp"),
        ("extra", "outside the slice"),
        ("duplicate", "duplicate repository"),
        ("missing", "missing repository"),
        ("pin", "commit pin"),
        ("organization", "public User"),
        ("private", "public User"),
        ("licence", "licence"),
        ("without hosted", "requires --hosted"),
        ("hashes without file", "require --hosted-decisions"),
    ],
)
def test_hosted_merge_decision_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str, expected: str | None
) -> None:
    config = tmp_path / "slice.toml"
    _write_slice(config, [("example/one", "https://github.com/example/one")])
    if case != "unpinned slice":
        with config.open("a", encoding="utf-8") as file:
            file.write(f'commit = "{"a" * 40}"\n')
    slice_sha = hashlib.sha256(config.read_bytes()).hexdigest()
    verified = datetime.now(UTC) - timedelta(hours=47, minutes=59)
    if case == "stale":
        verified -= timedelta(minutes=2)
    elif case == "future":
        verified = datetime.now(UTC) + timedelta(minutes=1)
    record = {
        "canonical_id": "github.com/example/one",
        "visibility": "private" if case == "private" else "public",
        "owner_type": "Organization" if case == "organization" else "User",
        "licence_spdx": "Apache-2.0" if case == "licence" else "MIT",
        "licence_class": "P",
        "licence_source": "github",
        "verified_at": verified.isoformat(),
        "commit": ("b" if case == "pin" else "a") * 40,
    }
    records = [] if case == "missing" else [record]
    if case == "duplicate":
        records.append(record)
    elif case == "extra":
        records.append({**record, "canonical_id": "github.com/example/other"})
    payload = {
        "version": 1,
        "slice_sha256": "0" * 64 if case == "wrong slice binding" else slice_sha,
        "repos": records,
    }
    decisions = tmp_path / "decisions.json"
    body = json.dumps(payload).encode()
    if case != "missing file":
        decisions.write_bytes(body)
    vectors = tmp_path / "vectors"
    vectors.mkdir()
    data = tmp_path / "data"
    engine = _FakeEngine({})
    monkeypatch.setattr(shards, "_open_engine", lambda _: engine)
    monkeypatch.setattr(shards, "fetch_repo_labels", lambda *_: pytest.fail("unexpected live validation"))
    monkeypatch.setattr(cli, "_github_token", lambda: pytest.fail("unexpected token lookup"))
    argv = [
        "merge-shards",
        str(config),
        "--vectors-dir",
        str(vectors),
        "--data-dir",
        str(data),
    ]
    if case != "hashes without file":
        argv += ["--hosted-decisions", str(decisions)]
    if case != "without hosted":
        argv.append("--hosted")
    if case != "missing hashes":
        argv += [
            "--hosted-decisions-sha256",
            "0" * 64 if case == "decision hash" else hashlib.sha256(body).hexdigest(),
            "--hosted-slice-sha256",
            "0" * 64 if case == "slice hash" else slice_sha,
        ]
    assert cli.main(argv) == (0 if expected is None else 2)
    if expected is None:
        assert engine.merge_calls == [("github.com/example/one", [])]
        assert engine.merge_pins == ["a" * 40]
    else:
        assert expected in capsys.readouterr().err
        assert not data.exists()
        assert not engine.merge_calls
        assert not engine.removed


@pytest.mark.parametrize(
    "case",
    [
        "good",
        "protected",
        "private",
        "remote private",
        "moved",
        "organization",
        "ownership changed during issuance",
        "licence",
        "unreadable protected list",
    ],
)
def test_create_hosted_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    config = tmp_path / "slice.toml"
    blocked = "blocked-example"
    owner = blocked if case == "protected" else "example"
    _write_slice(config, [(f"{owner}/one", f"https://github.com/{owner}/one")])
    if case == "private":
        with config.open("a", encoding="utf-8") as file:
            file.write("private = true\n")
    protected = tmp_path / "protected.txt"
    if case != "unreadable protected list":
        protected.write_text(blocked, encoding="utf-8")
    out = tmp_path / "decisions.json"
    monkeypatch.setattr(cli, "_github_token", lambda: "test-credential")
    repo_checks = []

    def fetch(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        assert case not in {"protected", "private", "unreadable protected list"}
        assert headers["Authorization"] == "Bearer test-credential"
        if "/commits/" in url:
            return 200, {}, b"a" * 40
        if "/license?" in url:
            assert url.endswith("ref=" + "a" * 40)
            licence = "Apache-2.0" if case == "licence" else "MIT"
            return 200, {}, json.dumps({"license": {"spdx_id": licence}}).encode()
        actual_owner = blocked if case == "moved" else "example"
        assert url.endswith("/repos/example/one")
        repo_checks.append(url)
        organization = case == "organization" or (case == "ownership changed during issuance" and len(repo_checks) > 1)
        return (
            200,
            {},
            json.dumps(
                {
                    "full_name": f"{actual_owner}/one",
                    "private": case == "remote private",
                    "visibility": "private" if case == "remote private" else "public",
                    "owner": {"login": actual_owner, "type": "Organization" if organization else "User"},
                    "license": {"spdx_id": "MIT"},
                }
            ).encode(),
        )

    monkeypatch.setattr(github, "_fetch", fetch)
    args = ["hosted-decisions", str(config), "--protected-owners-file", str(protected), "--out", str(out)]
    assert cli.main(args) == (0 if case == "good" else 2)
    log = capsys.readouterr()
    assert blocked not in log.out + log.err
    if case == "good":
        body = out.read_bytes()
        records = json.loads(body)["repos"]
        assert records[0]["canonical_id"] == "github.com/example/one"
        assert records[0]["commit"] == "a" * 40
        assert records[0]["licence_spdx"] == "MIT"
        assert hashlib.sha256(body).hexdigest() in log.out
        assert hashlib.sha256(config.read_bytes()).hexdigest() in log.out
        assert blocked.encode() not in body
        vectors = tmp_path / "vectors"
        vectors.mkdir()
        engine = _FakeEngine({})
        monkeypatch.setattr(shards, "_open_engine", lambda _: engine)
        monkeypatch.setattr(cli, "_github_token", lambda: pytest.fail("unexpected token lookup"))
        monkeypatch.setattr(github, "_fetch", lambda *_: pytest.fail("unexpected API request"))
        assert (
            cli.main(
                [
                    "merge-shards",
                    str(config),
                    "--vectors-dir",
                    str(vectors),
                    "--data-dir",
                    str(tmp_path / "data"),
                    "--hosted",
                    "--hosted-decisions",
                    str(out),
                    "--hosted-slice-sha256",
                    hashlib.sha256(config.read_bytes()).hexdigest(),
                    "--hosted-decisions-sha256",
                    hashlib.sha256(body).hexdigest(),
                ]
            )
            == 0
        )
        assert engine.merge_pins == ["a" * 40]
    else:
        assert not out.exists()
        assert ("protected owners file" if case == "unreadable protected list" else "entry 1") in log.err


@pytest.mark.parametrize(
    "case",
    [
        "non-member",
        "member",
        "member on next page",
        "membership unverified",
        "membership changed",
        "partial memberships",
        "protected",
        "private",
        "default",
        "unattested",
        "live",
    ],
)
def test_hosted_public_organization_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    owner = "sample-team"
    canonical = f"github.com/{owner}/code"
    config = tmp_path / "slice.toml"
    _write_slice(config, [(canonical, f"https://{canonical}")])
    protected = tmp_path / "protected.txt"
    protected.write_text(f"{owner if case == 'protected' else 'blocked-example'}\n", encoding="utf-8")
    out = tmp_path / "decisions.json"
    vectors = tmp_path / "vectors"
    vectors.mkdir()
    data = tmp_path / "data"
    engine = _FakeEngine({})
    monkeypatch.setattr(shards, "_open_engine", lambda _: engine)
    monkeypatch.setattr(shards, "fetch_repo_labels", lambda *_: pytest.fail("unexpected live verification"))
    monkeypatch.setattr(cli, "_github_token", lambda: "test-membership-credential")
    argv = ["merge-shards", str(config), "--vectors-dir", str(vectors), "--data-dir", str(data), "--hosted"]
    flag = "--allow-public-organizations"
    if case == "live":
        monkeypatch.setattr(cli, "_github_token", lambda: pytest.fail("unexpected token lookup"))
        assert cli.main([*argv, flag]) == 2
        assert "requires --hosted-decisions" in capsys.readouterr().err
        assert not data.exists()
        return

    membership_calls = 0

    def fetch(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        nonlocal membership_calls
        assert case != "protected"
        assert headers["Authorization"] == "Bearer test-membership-credential"
        if "/user/memberships/orgs" in url:
            membership_calls += 1
            if case == "membership unverified":
                return 403, {}, b""
            if case == "partial memberships":
                return 200, {"x-github-sso": "partial-results"}, b"[]"
            if case == "member on next page" and "page=2" not in url:
                next_url = f"{github.API}/user/memberships/orgs?per_page=100&page=2"
                first_page = [{"state": "active", "organization": {"login": "another-example"}}]
                return 200, {"link": f'<{next_url}>; rel="next"'}, json.dumps(first_page).encode()
            memberships = [{"state": "active", "organization": {"login": owner.upper()}}]
            member = case in {"member", "member on next page"} or (
                case == "membership changed" and membership_calls > 1
            )
            return 200, {}, json.dumps(memberships if member else []).encode()
        assert case not in {"member", "member on next page", "membership unverified", "partial memberships"}
        if "/commits/" in url:
            assert case != "private"
            return 200, {}, b"a" * 40
        if "/license?" in url:
            return 200, {}, b'{"license":{"spdx_id":"MIT"}}'
        assert url.endswith(f"/repos/{owner}/code")
        payload = {
            "full_name": f"{owner}/code",
            "private": case == "private",
            "visibility": "private" if case == "private" else "public",
            "owner": {"login": owner, "type": "Organization"},
            "license": {"spdx_id": "MIT"},
        }
        return 200, {}, json.dumps(payload).encode()

    monkeypatch.setattr(github, "_fetch", fetch)
    producer = ["hosted-decisions", str(config), "--protected-owners-file", str(protected), "--out", str(out), flag]
    allowed = case in {"non-member", "default", "unattested"}
    assert cli.main(producer) == (0 if allowed else 2)
    log = capsys.readouterr()
    assert owner not in log.out + log.err
    if not allowed:
        assert log.err
        assert not out.exists()
        return
    body = out.read_bytes()
    record = json.loads(body)["repos"][0]
    assert record["owner_type"] == "Organization"
    assert record["non_member"] is True
    assert b"blocked-example" not in body
    if case == "unattested":
        decision = json.loads(body)
        decision["repos"][0]["non_member"] = False
        body = json.dumps(decision).encode()
        out.write_bytes(body)
    monkeypatch.setattr(cli, "_github_token", lambda: pytest.fail("unexpected token lookup"))
    monkeypatch.setattr(github, "_fetch", lambda *_: pytest.fail("unexpected API request"))
    argv += [
        "--hosted-decisions",
        str(out),
        "--hosted-slice-sha256",
        hashlib.sha256(config.read_bytes()).hexdigest(),
        "--hosted-decisions-sha256",
        hashlib.sha256(body).hexdigest(),
    ]
    if case in {"default", "unattested"}:
        rejected_argv = argv if case == "default" else [*argv, flag]
        assert cli.main(rejected_argv) == 2
        expected = "public User" if case == "default" else "verified non-membership"
        assert expected in capsys.readouterr().err
        assert not data.exists()
        assert not engine.merge_calls
    else:
        assert cli.main([*argv, flag]) == 0
        assert engine.merge_calls == [(canonical, [])]
        assert engine.merge_pins == ["a" * 40]


@pytest.mark.parametrize(
    ("metadata", "status", "spdx", "class_and_source"),
    [
        (None, 404, None, ("U", "github-no-licence")),
        ("missing field", 404, None, None),
        ("unknown spdx field", 404, None, None),
        ("MIT", 404, None, None),
        ("NOASSERTION", 404, None, None),
        (None, 403, None, None),
        (None, 429, None, None),
        (None, 500, None, None),
        (None, 200, "MIT", None),
        ("MIT", 200, "Apache-2.0", None),
        ("NOASSERTION", 200, "NOASSERTION", ("P", "licence-file")),
        ("NOASSERTION", 200, None, ("U", "licence-file")),
    ],
)
def test_hosted_licence_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    metadata: str | None,
    status: int,
    spdx: str | None,
    class_and_source: tuple[str, str] | None,
) -> None:
    config = tmp_path / "slice.toml"
    config.write_text('[[repos]]\nurl="https://github.com/example/one"\ndefault_branch="main"\n', encoding="utf-8")
    protected = tmp_path / "protected"
    protected.write_text("blocked-example", encoding="utf-8")
    pin = "a" * 40
    evidence = {"metadata": metadata, "status": status, "spdx": spdx}

    def fetch(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        if "/commits/" in url:
            return 200, {}, pin.encode()
        if "/license?" in url:
            assert url.endswith(f"?ref={pin}")
            if evidence["status"] != 200:
                return evidence["status"], {}, b""
            info = {"license": {"spdx_id": evidence["spdx"]}}
            if evidence["spdx"] is not None:
                info.update(encoding="base64", content=b64encode(b"licence contents").decode())
            return 200, {}, json.dumps(info).encode()
        repo_info = {
            "full_name": "example/one",
            "private": False,
            "visibility": "public",
            "owner": {"login": "example", "type": "User"},
        }
        observed = evidence["metadata"]
        if observed == "unknown spdx field":
            repo_info["license"] = {"spdx_id": None}
        elif observed != "missing field":
            repo_info["license"] = None if observed is None else {"spdx_id": observed}
        return 200, {}, json.dumps(repo_info).encode()

    monkeypatch.setattr(github, "_fetch", fetch)
    monkeypatch.setattr(github, "detect_licence_file", lambda text: "MIT")
    monkeypatch.setattr(cli, "_github_token", lambda: "test-credential")
    out = tmp_path / "decisions.json"

    def issue(path: Path) -> int:
        return cli.main(
            ["hosted-decisions", str(config), "--protected-owners-file", str(protected), "--out", str(path)]
        )

    assert issue(out) == (0 if class_and_source else 2)
    if class_and_source is None:
        assert not out.exists()
        return
    record = json.loads(out.read_bytes())["repos"][0]
    assert (record["licence_class"], record["licence_source"]) == class_and_source
    vectors = tmp_path / "vectors"
    vectors.mkdir()
    data = tmp_path / "data"
    engine = _FakeEngine({})
    monkeypatch.setattr(shards, "_open_engine", lambda _: engine)

    def merge(path: Path) -> int:
        return cli.main(
            [
                "merge-shards",
                str(config),
                "--data-dir",
                str(data),
                "--vectors-dir",
                str(vectors),
                "--hosted",
                "--hosted-decisions",
                str(path),
                "--hosted-slice-sha256",
                hashlib.sha256(config.read_bytes()).hexdigest(),
                "--hosted-decisions-sha256",
                hashlib.sha256(path.read_bytes()).hexdigest(),
            ]
        )

    assert merge(out) == 0
    with open_registry(data / "registry.sqlite") as conn:
        assert list_repos(conn)[0].hosted_location_only == (class_and_source[1] if class_and_source[0] == "U" else None)
    if status == 404:
        pin = "b" * 40
        evidence.update(metadata="MIT", status=200, spdx="MIT")
        newer = tmp_path / "newer-decisions.json"
        assert issue(newer) == 0
        update = json.loads(newer.read_bytes())["repos"][0]
        assert (update["commit"], update["licence_class"], update["licence_source"]) == (pin, "P", "github")
        assert merge(newer) == 0
        assert engine.merge_pins == ["a" * 40, "b" * 40]
        with open_registry(data / "registry.sqlite") as conn:
            assert list_repos(conn)[0].hosted_location_only is None


def test_embed_shards_speed_gate_aborts_when_projected_hours_exceed_cap(tmp_path: Path, monkeypatch) -> None:
    shards_dir = tmp_path / "shards"
    shards_dir.mkdir()
    (shards_dir / "shard-0000.jsonl").write_text(
        "\n".join(json.dumps({"embed_key": _key(i), "embed_text": f"chunk {i}"}) for i in range(10)) + "\n",
        encoding="utf-8",
    )
    (shards_dir / "manifest.json").write_text(json.dumps({"total_chunks": 10_000_000}), encoding="utf-8")

    # Simulate 10 chunks taking 10 seconds -> 1 chunk/s -> 2,777 hours >> max_hours=20.
    ticks = iter([100.0, 110.0])
    monkeypatch.setattr("engineering_corpus.shards.time.perf_counter", lambda: next(ticks))

    engine = _FakeEngine({})
    rc = embed_shards(
        shards_dir,
        tmp_path / "vectors",
        tmp_path / "data",
        smoke_chunks=10,
        max_hours=20.0,
        engine=engine,
    )
    assert rc == 2
    assert engine.embed_shard_calls == []


def test_onnxruntime_detects_cuda_provider_beside_library(tmp_path: Path) -> None:
    capi = tmp_path / "capi"
    capi.mkdir()
    assert not _onnxruntime.has_cuda_provider(capi)
    (capi / "libonnxruntime_providers_cuda.so").write_bytes(b"")
    assert _onnxruntime.has_cuda_provider(capi)


DENIED = "github.com/example/one"
KEPT = "github.com/example/one-more"
_PUBLIC = RepoLabels(archived=False, pushed_at=None, owner_type="User", public_confirmed=True)


def _denylist_slice(tmp_path: Path) -> Path:
    config = tmp_path / "stars.toml"
    _write_slice(
        config,
        [("Example/One", "https://github.com/Example/One.git"), ("example/one-more", f"https://{KEPT}")],
    )
    return config


def _record_label_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def labels(owner: str, name: str, token: str | None):
        calls.append(f"github.com/{owner}/{name}".lower())
        return _PUBLIC, None

    monkeypatch.setattr(shards, "fetch_repo_labels", labels)
    return calls


def _registered(data: Path) -> list[str]:
    with open_registry(data / "registry.sqlite") as conn:
        return [repo.canonical_id for repo in list_repos(conn)]


@pytest.mark.parametrize("hosted", [False, True])
def test_export_denylist_excludes_exact_repo_before_chunking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hosted: bool
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "repo-denylist.txt").write_text(
        "# Hosted removals\n \nGitHub.com/Example/One # opt-out\n", encoding="utf-8"
    )
    out = tmp_path / "out"
    engine = _FakeEngine({DENIED: [(_key(1), "removed text")], KEPT: [(_key(2), "kept text")]})
    requested = _record_label_calls(monkeypatch)

    assert export_shards(_denylist_slice(tmp_path), out, data, engine=engine, hosted=hosted) == 0
    assert requested == ([KEPT] if hosted else [])
    assert engine.export_calls == [KEPT]
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["repo_shards"] == {KEPT: ["shard-0000.ecvec"]}
    assert "removed text" not in (out / "shard-0000.jsonl").read_text(encoding="utf-8")


@pytest.mark.parametrize("hosted", [False, True])
def test_merge_denylist_prevents_restore_after_corpus_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], hosted: bool
) -> None:
    config = _denylist_slice(tmp_path)
    data = tmp_path / "data"
    vectors = tmp_path / "vectors"
    vectors.mkdir()
    # The plan and the vectors made before the opt-out are still there.
    plan = {DENIED: ["shard-0000.ecvec"], KEPT: ["shard-0001.ecvec"]}
    (vectors / "manifest.json").write_text(json.dumps({"repo_shards": plan}), encoding="utf-8")
    for name in ("shard-0000.ecvec", "shard-0001.ecvec"):
        (vectors / name).touch()
    engine = _FakeEngine({})
    labels_calls = _record_label_calls(monkeypatch)
    monkeypatch.setattr(cli, "Engine", lambda _data: engine)
    assert merge_shards(config, vectors, data, engine=engine, hosted=hosted) == 0

    (data / "repo-denylist.txt").write_text(f"{DENIED}\n", encoding="utf-8")
    capsys.readouterr()
    # Listed but not removed yet: nothing is merged for it, and the operator is told what is left to do.
    assert merge_shards(config, vectors, data, engine=engine, hosted=hosted) == 0
    assert f"still registered: run `corpus remove {DENIED}" in capsys.readouterr().err

    assert cli.main(["remove", DENIED, "--data-dir", str(data)]) == 0
    assert engine.removed == [DENIED]
    engine.merge_calls.clear()
    labels_calls.clear()
    capsys.readouterr()

    assert merge_shards(config, vectors, data, engine=engine, hosted=hosted) == 0
    assert engine.merge_calls == [(KEPT, ["shard-0001.ecvec"])]
    assert labels_calls == [KEPT]
    assert _registered(data) == [KEPT]
    assert "still registered" not in capsys.readouterr().err


def test_named_denylist_covers_a_fresh_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Export and merge jobs work in temporary stores, which hold no list of their own."""
    named = tmp_path / "policy.txt"
    named.write_text(f"{DENIED}\n", encoding="utf-8")
    monkeypatch.setenv("ENGINEERING_CORPUS_REPO_DENYLIST", str(named))
    config = _denylist_slice(tmp_path)
    engine = _FakeEngine({DENIED: [(_key(1), "removed text")], KEPT: [(_key(2), "kept text")]})

    assert export_shards(config, tmp_path / "out", tmp_path / "fresh", engine=engine) == 0
    assert engine.export_calls == [KEPT]

    # The folder's own list still counts: the two add up.
    data = tmp_path / "data"
    data.mkdir()
    (data / "repo-denylist.txt").write_text(f"{KEPT}\n", encoding="utf-8")
    vectors = tmp_path / "vectors"
    vectors.mkdir()
    _record_label_calls(monkeypatch)
    assert merge_shards(config, vectors, data, engine=engine) == 0
    assert engine.merge_calls == []
    assert _registered(data) == []


@pytest.mark.parametrize("value", ["missing.txt", ""])
def test_named_denylist_that_cannot_be_read_stops_both_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("ENGINEERING_CORPUS_REPO_DENYLIST", str(tmp_path / value) if value else "")
    config = _denylist_slice(tmp_path)
    data = tmp_path / "data"
    engine = _FakeEngine({})

    with pytest.raises(IntakeError, match="denylist"):
        export_shards(config, tmp_path / "out", data, engine=engine)
    with pytest.raises(IntakeError, match="denylist"):
        merge_shards(config, tmp_path, data, engine=engine)
    assert not (tmp_path / "out").exists()
    assert not data.exists()


@pytest.mark.parametrize("invalid", [b"example/one\n", b"https://github.com/example/one\n", b"\xff"])
def test_denylist_error_precedes_export_or_merge_writes(tmp_path: Path, invalid: bytes) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "repo-denylist.txt").write_bytes(invalid)
    config = _denylist_slice(tmp_path)
    engine = _FakeEngine({})

    with pytest.raises(IntakeError, match=r"repo-denylist\.txt"):
        export_shards(config, tmp_path / "out", data, engine=engine)
    assert not (tmp_path / "out").exists()
    with pytest.raises(IntakeError, match=r"repo-denylist\.txt"):
        merge_shards(config, tmp_path, data, engine=engine)
    assert not (data / "registry.sqlite").exists()
    assert engine.removed == []


def test_denylist_export_refuses_old_shard_output(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "repo-denylist.txt").touch()
    out = tmp_path / "out"
    out.mkdir()
    previous = out / "shard-0000.jsonl"
    previous.write_text("previous export", encoding="utf-8")

    with pytest.raises(IntakeError, match="fresh output directory"):
        export_shards(_denylist_slice(tmp_path), out, data, engine=_FakeEngine({}))
    assert previous.read_text(encoding="utf-8") == "previous export"
    assert not (out / "manifest.json").exists()


@pytest.mark.parametrize("only_the_denied_repo", [False, True])
def test_denylist_applies_after_a_hosted_decision_file(tmp_path: Path, only_the_denied_repo: bool) -> None:
    """The decision file is bound to the whole slice, so a denied repo is dropped after it is verified, its
    location-only mark included."""
    names = ["one"] if only_the_denied_repo else ["one", "two"]
    config = tmp_path / "slice.toml"
    _write_slice(config, [(f"example/{n}", f"https://github.com/example/{n}") for n in names])
    config.write_text(
        config.read_text(encoding="utf-8").replace('licence = "MIT"', f'licence = "MIT"\ncommit = "{"a" * 40}"'),
        encoding="utf-8",
    )
    slice_sha = hashlib.sha256(config.read_bytes()).hexdigest()
    records = [
        {
            "canonical_id": f"github.com/example/{n}",
            "visibility": "public",
            "owner_type": "User",
            "licence_spdx": None,
            "licence_class": "U",
            "licence_source": "github-no-licence",
            "verified_at": datetime.now(UTC).isoformat(),
            "commit": "a" * 40,
        }
        for n in names
    ]
    body = json.dumps({"version": 1, "slice_sha256": slice_sha, "repos": records}).encode()
    decisions = tmp_path / "decisions.json"
    decisions.write_bytes(body)
    data = tmp_path / "data"
    data.mkdir()
    (data / "repo-denylist.txt").write_text(f"{DENIED}\n", encoding="utf-8")
    vectors = tmp_path / "vectors"
    vectors.mkdir()
    engine = _FakeEngine({})

    rc = merge_shards(
        config,
        vectors,
        data,
        engine=engine,
        hosted=True,
        hosted_decisions=HostedDecisions(decisions, hashlib.sha256(body).hexdigest(), slice_sha),
    )
    kept = [f"github.com/example/{n}" for n in names[1:]]
    assert rc == 0
    assert [repo for repo, _shards in engine.merge_calls] == kept
    assert _registered(data) == kept

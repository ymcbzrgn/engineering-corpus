"""Unit tests for the split shard CLI helpers (`export_shards`, `embed_shards`, `merge_shards`) and CUDA dylib check."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from engineering_corpus import _onnxruntime, cli, shards
from engineering_corpus.github import RepoLabels, fetch_repo_labels
from engineering_corpus.intake import load_slice_config, register_slice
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
        self.embed_shard_calls: list[tuple[str, str]] = []
        self.merge_calls: list[tuple[str, list[str]]] = []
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
        return _FakeReport(repo=canonical_id)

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

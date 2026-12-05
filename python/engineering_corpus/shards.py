"""Split embedding shard workflow: export -> GPU embed -> merge.

1. `export_shards` runs on the hosting node against its existing clones and index, skipping chunks whose `embed_key`
   is already stored, and writes line-delimited JSON shards (`shard-NNNN.jsonl`) plus `manifest.json`.
2. `embed_shards` runs on a rented GPU machine, optionally checking throughput on the first `smoke_chunks` (default
   10,000 when `--max-hours` is given) and aborting before the full run if projected hours exceed `--max-hours`. It
   writes atomic binary `ECVEC01\\0` vector shards (`shard-NNNN.ecvec`).
3. `merge_shards` runs back on the hosting node, indexing each repo by matching GPU vectors via `embed_key` and
   periodically calling `prune_old_versions` so LanceDB versions do not bloat the disk.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from engineering_corpus.github import RATE_LIMITED, fetch_repo_labels, verify_hosted_slice
from engineering_corpus.intake import (
    IntakeError,
    SliceConfig,
    filter_repos,
    is_canonical_id,
    load_slice_config,
    register_slice,
)
from engineering_corpus.registry import (
    SecretScan,
    list_repos,
    open_registry,
    set_head_commit,
    set_hosted_location_only,
    set_labels,
    set_upstream,
)

if TYPE_CHECKING:
    from engineering_corpus._core import Engine
    from engineering_corpus.hosted_decisions import HostedDecisions


def _open_engine(data_dir: Path) -> Engine:
    from engineering_corpus._core import Engine

    return Engine(data_dir)


DEFAULT_SHARD_SIZE = 100_000
DEFAULT_PRUNE_EVERY = 25
DEFAULT_PRUNE_AGE_SECONDS = 0
MANIFEST_VERSION = 1
# Repos an export or merge must not bring back: the data folder's own list, plus the one this variable names, for jobs
# that work in a temporary store.
REPO_DENYLIST = "repo-denylist.txt"
REPO_DENYLIST_ENV = "ENGINEERING_CORPUS_REPO_DENYLIST"


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_repo_denylist(data_dir: Path) -> frozenset[str] | None:
    """The denied repo ids, or None when there is no list. A list that is there, or was named, but cannot be read is an
    error: carrying on would restore what it removes."""
    named = os.environ.get(REPO_DENYLIST_ENV)
    own = data_dir / REPO_DENYLIST
    paths = [own] if own.exists() or own.is_symlink() else []
    if named is not None:
        paths.append(Path(named))
    denied = set()
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise IntakeError(f"{path}: cannot read the repo denylist: {exc.strerror}") from exc
        except UnicodeDecodeError as exc:
            raise IntakeError(f"{path}: the repo denylist must be UTF-8") from exc
        for number, line in enumerate(text.splitlines(), start=1):
            canonical_id = line.partition("#")[0].strip().lower()
            if not canonical_id:
                continue
            if not is_canonical_id(canonical_id):
                raise IntakeError(f"{path}:{number}: expected a repo ID in the form github.com/owner/repo")
            denied.add(canonical_id)
    return frozenset(denied) if paths else None


def _without_denied(config: SliceConfig, denied: frozenset[str] | None) -> SliceConfig:
    if not denied:
        return config
    kept = []
    for spec in config.repos:
        if spec.canonical_id in denied:
            print(f"skipped {spec.canonical_id}: repo denylist", file=sys.stderr)
        else:
            kept.append(spec)
    return replace(config, repos=tuple(kept))


def export_shards(
    config_path: Path,
    out_dir: Path,
    data_dir: Path,
    *,
    shard_size: int = DEFAULT_SHARD_SIZE,
    scan_secrets: bool = True,
    engine: Engine | None = None,
    hosted: bool = False,
    github_token: str | None = None,
) -> int:
    """Exports chunks missing from `data_dir`'s index into `out_dir/shard-NNNN.jsonl` + `manifest.json`."""
    if shard_size < 1:
        raise IntakeError("shard_size must be at least 1")
    denied = _read_repo_denylist(data_dir)
    # embed-shards reads every shard-*.jsonl in the folder, so leftovers could carry a denied repo's text.
    if denied is not None and ((out_dir / "manifest.json").exists() or any(out_dir.glob("shard-*.jsonl"))):
        raise IntakeError(f"{out_dir}: use a fresh output directory with the repo denylist")
    config = _without_denied(load_slice_config(config_path), denied)
    hosted_failures = []
    if hosted:
        config, _, ineligible, unverified = verify_hosted_slice(config, github_token, resolve=fetch_repo_labels)
        hosted_failures = [*ineligible.items(), *unverified.items()]
        for canonical_id, reason in hosted_failures:
            print(f"skipped {canonical_id}: {reason}", file=sys.stderr)
    accepted, rejected = filter_repos(config.repos, config.exclude_owners)
    for rejection in rejected:
        print(f"skipped {rejection.spec.canonical_id}: {rejection.reason}", file=sys.stderr)
    out_dir.mkdir(parents=True, exist_ok=True)
    engine = engine or _open_engine(data_dir)
    profile = engine.embed_profile()

    shard_idx = 0
    in_shard = 0
    total_chunks = 0
    repos_exported = 0
    repos_skipped_complete = 0
    failed = len(hosted_failures)
    repo_shards: dict[str, list[str]] = {}
    shard_files: list[str] = []
    handle = None

    def open_next_shard() -> tuple[Any, str]:
        nonlocal shard_idx, in_shard
        name = f"shard-{shard_idx:04d}.jsonl"
        shard_idx += 1
        in_shard = 0
        shard_files.append(name)
        return (out_dir / name).open("w", encoding="utf-8"), name

    current_name = ""
    try:
        for number, spec in enumerate(accepted, start=1):
            print(f"exporting {spec.canonical_id} ({number}/{len(accepted)})...", file=sys.stderr, flush=True)
            try:
                missing = engine.export_missing_chunks(
                    spec.canonical_id,
                    spec.url,
                    spec.default_branch,
                    spec.commit,
                    scan_secrets=scan_secrets,
                )
            except (ValueError, RuntimeError) as exc:
                failed += 1
                print(f"failed {spec.canonical_id}: {exc}", file=sys.stderr)
                continue
            if not missing:
                repos_skipped_complete += 1
                repo_shards[spec.canonical_id] = []
                continue
            repos_exported += 1
            touched: list[str] = []
            for embed_key, embed_text in missing:
                if handle is None or in_shard >= shard_size:
                    if handle is not None:
                        handle.close()
                    handle, current_name = open_next_shard()
                vec_name = f"{Path(current_name).stem}.ecvec"
                if not touched or touched[-1] != vec_name:
                    touched.append(vec_name)
                handle.write(json.dumps({"embed_key": embed_key, "embed_text": embed_text}) + "\n")
                in_shard += 1
                total_chunks += 1
            repo_shards[spec.canonical_id] = touched
    finally:
        if handle is not None:
            handle.close()

    manifest = {
        "version": MANIFEST_VERSION,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "profile": profile,
        "shard_size": shard_size,
        "total_chunks": total_chunks,
        "repos_exported": repos_exported,
        "repos_skipped_complete": repos_skipped_complete,
        "shards": shard_files,
        "repo_shards": repo_shards,
    }
    _write_json_atomic(out_dir / "manifest.json", manifest)
    print(
        f"exported {total_chunks:,} missing chunks across {len(shard_files)} shard(s) "
        f"({repos_exported} repos with missing chunks, {repos_skipped_complete} already indexed)",
        flush=True,
    )
    return 1 if failed else 0


def _collect_smoke_texts(shard_paths: list[Path], limit: int) -> list[str]:
    texts: list[str] = []
    seen: set[str] = set()
    for path in shard_paths:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                key = row["embed_key"]
                if key in seen:
                    continue
                seen.add(key)
                texts.append(row["embed_text"])
                if len(texts) >= limit:
                    return texts
    return texts


def embed_shards(
    shards_dir: Path,
    out_dir: Path,
    data_dir: Path,
    *,
    smoke_chunks: int | None = None,
    max_hours: float | None = None,
    total_chunks: int | None = None,
    engine: Engine | None = None,
) -> int:
    """Embeds every `shard-*.jsonl` in `shards_dir` into `out_dir/shard-*.ecvec` (resumable).

    When `smoke_chunks` is positive (or defaults to 10,000 because `max_hours` is set), measures throughput on that
    sample first and returns exit code 2 if projected hours for `total_chunks` exceed `max_hours`.
    """
    if not shards_dir.is_dir():
        raise IntakeError(f"shards directory does not exist: {shards_dir}")
    shard_paths = sorted(shards_dir.glob("shard-*.jsonl"))
    if not shard_paths:
        raise IntakeError(f"no shard-*.jsonl files found in {shards_dir}")

    manifest_path = shards_dir / "manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    out_dir.mkdir(parents=True, exist_ok=True)
    engine = engine or _open_engine(data_dir)
    backend = engine.embedder_backend()
    print(f"embed-shards: backend={backend}, shards={len(shard_paths)}", file=sys.stderr, flush=True)

    # Gate 2 (rental-day safety): measure real chunks/s before committing to the full run.
    effective_smoke = smoke_chunks if smoke_chunks is not None else (10_000 if max_hours is not None else 0)
    if effective_smoke > 0:
        sample = _collect_smoke_texts(shard_paths, effective_smoke)
        if sample:
            # Warm up once so model/CUDA kernel init is excluded from sustained throughput.
            engine.embed_texts(sample[:1])
            started = time.perf_counter()
            engine.embed_texts(sample)
            elapsed = max(time.perf_counter() - started, 1e-6)
            rate = len(sample) / elapsed
            target = total_chunks or int(manifest.get("total_chunks") or len(sample))
            projected_hours = target / rate / 3600.0
            print(
                f"speed gate: {len(sample):,} chunks in {elapsed:.2f}s ({rate:.1f} chunks/s on {backend}) -> "
                f"projected {projected_hours:.2f}h for {target:,} chunks",
                file=sys.stderr,
                flush=True,
            )
            if max_hours is not None and projected_hours > max_hours:
                print(
                    f"corpus: speed gate aborted: projected {projected_hours:.2f}h "
                    f"exceeds --max-hours {max_hours:.2f}h",
                    file=sys.stderr,
                )
                return 2

    started_all = time.perf_counter()
    embedded_total = 0
    skipped_shards = 0
    for idx, shard_path in enumerate(shard_paths, start=1):
        out_path = out_dir / f"{shard_path.stem}.ecvec"
        if out_path.is_file():
            skipped_shards += 1
            print(
                f"skipping {out_path.name} ({idx}/{len(shard_paths)}, already exists)",
                file=sys.stderr,
                flush=True,
            )
            continue
        t0 = time.perf_counter()
        total_rows, unique_embedded, used_backend = engine.embed_shard(shard_path, out_path)
        dt = max(time.perf_counter() - t0, 1e-6)
        embedded_total += unique_embedded
        rate = unique_embedded / dt
        print(
            f"{out_path.name} ({idx}/{len(shard_paths)}): {unique_embedded:,} unique / {total_rows:,} rows "
            f"in {dt:.1f}s ({rate:.1f} chunks/s, {used_backend})",
            flush=True,
        )

    if manifest_path.is_file():
        shutil.copy2(manifest_path, out_dir / "manifest.json")
    total_dt = time.perf_counter() - started_all
    print(
        f"embed-shards done: {embedded_total:,} unique chunks embedded across {len(shard_paths) - skipped_shards} "
        f"shard(s) ({skipped_shards} resumed/skipped) in {total_dt:.1f}s",
        flush=True,
    )
    return 0


def _resolve_repo_shards(
    vectors_dir: Path, manifest: dict[str, Any], canonical_id: str, all_ecvecs: list[Path]
) -> list[Path]:
    repo_map = manifest.get("repo_shards")
    if isinstance(repo_map, dict) and canonical_id in repo_map:
        names = repo_map[canonical_id]
        if isinstance(names, list):
            return [vectors_dir / name for name in names if (vectors_dir / name).is_file()]
    return all_ecvecs


def merge_shards(
    config_path: Path,
    vectors_dir: Path,
    data_dir: Path,
    *,
    scan_secrets: bool = True,
    prescanned: bool = False,
    prune: bool = False,
    prune_every: int = DEFAULT_PRUNE_EVERY,
    prune_age_seconds: int = DEFAULT_PRUNE_AGE_SECONDS,
    github_token: str | None = None,
    engine: Engine | None = None,
    hosted: bool = False,
    hosted_decisions: HostedDecisions | None = None,
) -> int:
    """Indexes repos in `config_path` reusing precomputed `.ecvec` vectors by `embed_key`, with periodic pruning."""
    from engineering_corpus.cli import _forget

    if not vectors_dir.is_dir():
        raise IntakeError(f"vectors directory does not exist: {vectors_dir}")
    all_ecvecs = sorted(vectors_dir.glob("*.ecvec"))
    manifest_path = vectors_dir / "manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    if hosted_decisions is not None and not hosted:
        raise IntakeError("a hosted decision file requires --hosted")
    denied = _read_repo_denylist(data_dir)
    location_only: dict[str, str] = {}
    if hosted_decisions is None:
        config = load_slice_config(config_path)
    else:
        config, location_only = hosted_decisions.verified_slice(config_path)
    # After the decision file is verified: it is bound to the whole slice.
    config = _without_denied(config, denied)
    if denied:
        location_only = {repo: source for repo, source in location_only.items() if repo not in denied}
    verified_labels = {}
    ineligible = {}
    unverified = {}
    registry = data_dir / "registry.sqlite"
    if hosted and hosted_decisions is None:
        config, verified_labels, ineligible, unverified = verify_hosted_slice(
            config, github_token, resolve=fetch_repo_labels
        )
        for canonical_id, reason in {**ineligible, **unverified}.items():
            print(f"skipped {canonical_id}: {reason}", file=sys.stderr)

    failed = len(ineligible) + len(unverified)
    if ineligible:
        engine = engine or _open_engine(data_dir)
        failed += _forget(list(ineligible), registry, engine)
    if unverified and prune:
        raise IntakeError("--prune requires conclusive verification of every hosted candidate")
    with open_registry(registry) as conn:
        report = register_slice(conn, config)
        for repo, source in location_only.items():
            set_hosted_location_only(conn, repo, source)
        accepted = {repo.canonical_id for repo in report.accepted}
        handled = accepted | ineligible.keys()
        stale = [repo.canonical_id for repo in list_repos(conn) if repo.canonical_id not in handled] if prune else []
        left = sorted(repo.canonical_id for repo in list_repos(conn) if denied and repo.canonical_id in denied)
    if left and not prune:
        print(f"warning: denied but still registered: run `corpus remove {' '.join(left)}`", file=sys.stderr)
    if prune and not accepted:
        raise IntakeError(
            f"--prune would remove every registered repo, since {config_path} accepts none; "
            "name the repos to remove with `corpus remove`"
        )

    engine = engine or _open_engine(data_dir)
    for rejection in report.rejected:
        print(f"skipped {rejection.spec.canonical_id}: {rejection.reason}", file=sys.stderr)
    if scan_secrets:
        secret_scan = SecretScan.BETTERLEAKS
    else:
        secret_scan = SecretScan.PRESCANNED if prescanned else SecretScan.UNSCANNED
    pins = {spec.canonical_id: spec.commit for spec in config.repos}
    overrides = {spec.canonical_id: list(spec.licence_overrides) for spec in config.repos}

    failed += _forget(stale, registry, engine)

    labels_blocked = hosted
    merged_since_prune = 0
    for number, repo in enumerate(report.accepted, start=1):
        labels, why = verified_labels.get(repo.canonical_id), None
        if not labels_blocked:
            _host, owner, name = repo.canonical_id.split("/")
            labels, why = fetch_repo_labels(owner, name, github_token)
        if labels is not None and labels.private:
            print(
                f"skipped {repo.canonical_id}: GitHub reports it as private; the engine indexes public repos only",
                file=sys.stderr,
            )
            continue
        shard_paths = _resolve_repo_shards(vectors_dir, manifest, repo.canonical_id, all_ecvecs)
        print(
            f"merging {repo.canonical_id} ({number}/{len(report.accepted)}, {len(shard_paths)} shard(s))...",
            file=sys.stderr,
            flush=True,
        )
        try:
            result = engine.index_repo_with_shards(
                repo.canonical_id,
                repo.url,
                repo.default_branch,
                repo.licence_class.value,
                repo.licence_spdx,
                repo.licence_source,
                shard_paths,
                pins.get(repo.canonical_id),
                scan_secrets=scan_secrets,
                licence_overrides=overrides.get(repo.canonical_id, []),
            )
        except (ValueError, RuntimeError) as exc:
            failed += 1
            print(f"failed {repo.canonical_id}: {exc}", file=sys.stderr)
            continue
        if hosted_decisions is not None and result.head_commit != pins[repo.canonical_id]:
            failed += 1
            print(f"failed {repo.canonical_id}: indexed commit differs from the hosted decision", file=sys.stderr)
            continue
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with open_registry(registry) as conn:
            set_head_commit(
                conn, repo.canonical_id, result.head_commit, secret_scan, commit_date=result.head_commit_date
            )
            if hosted_decisions is not None and repo.canonical_id not in location_only:
                set_hosted_location_only(conn, repo.canonical_id, None)
            if result.upstream_error is None:
                set_upstream(conn, repo.canonical_id, result.newest_tag, checked_at=now)
            if labels is not None:
                set_labels(
                    conn,
                    repo.canonical_id,
                    archived=labels.archived,
                    pushed_at=labels.pushed_at,
                    checked_at=now,
                    fork=labels.fork,
                    fork_source=labels.fork_source,
                )
        if why is not None:
            print(f"trust labels not read for {repo.canonical_id}: {why}", file=sys.stderr)
            if why == RATE_LIMITED:
                labels_blocked = True
        print(
            f"{repo.canonical_id} @ {result.head_commit[:7]}: {result.files} files, {result.chunks} chunks, "
            f"{result.reused} reused",
            flush=True,
        )
        merged_since_prune += 1
        if prune_every > 0 and merged_since_prune >= prune_every:
            _prune_now(engine, prune_age_seconds)
            merged_since_prune = 0

    _prune_now(engine, prune_age_seconds)
    return 1 if failed else 0


def _prune_now(engine: Engine, older_than_seconds: int) -> None:
    try:
        versions, freed = engine.prune_old_versions(older_than_seconds)
    except (ValueError, RuntimeError) as exc:
        print(f"warning: could not prune old index versions: {exc}", file=sys.stderr)
        return
    if versions:
        print(
            f"pruned {versions} old index version{'' if versions == 1 else 's'}, freed {freed / 1e6:.0f} MB",
            file=sys.stderr,
            flush=True,
        )

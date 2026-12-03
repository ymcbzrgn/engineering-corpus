# Type stub for the compiled extension (src/lib.rs).

from os import PathLike
from pathlib import Path

def version() -> str: ...
def index_format() -> int: ...
def classify_licence(declared: str | None) -> tuple[str | None, str]: ...
def detect_licence_file(text: str) -> str | None: ...
def group_approaches(
    profiles: list[tuple[float, list[list[float]], list[str], list[str]]],
    cut: float | None = None,
    package_weight: float | None = None,
    lambda_: float | None = None,
) -> list[tuple[list[int], list[str], list[str]]]: ...
def explore_options(
    profiles: list[tuple[float, list[list[float]], list[str], list[str]]],
    lineages: list[str],
    cut: float | None = None,
    package_weight: float | None = None,
    min_backing: int | None = None,
) -> tuple[list[tuple[list[int], list[str], list[str]]], list[list[int]]]: ...

class Hit:
    repo: str
    path: str
    start_line: int
    end_line: int
    commit: str
    blob_sha: str
    language: str
    licence_class: str
    licence_spdx: str | None
    licence_source: str
    text: str
    score: float
    dense_rank: int | None
    keyword_rank: int | None
    matched_terms: list[str]
    similarity: float | None

class Symbol:
    repo: str
    path: str
    commit: str
    blob_sha: str
    language: str
    name: str
    kind: str
    is_definition: bool
    name_line: int
    start_line: int
    end_line: int
    doc: str | None

class DependencyFact:
    repo: str
    commit: str
    path: str
    line: int
    ecosystem: str
    name: str
    written: str
    version: str | None
    constraint: str | None
    marker: str | None
    source_kind: str
    source_url: str
    source_rev: str | None
    scope: str | None

class NotParsed:
    repo: str
    commit: str
    path: str
    reason: str

class PackageCheck:
    facts: list[DependencyFact]
    not_parsed: list[NotParsed]

class CallSite:
    repo: str
    commit: str
    path: str
    language: str
    line: int
    reach: str
    error_path: str
    error_line: int
    context_start: int
    context: str | None
    versions: list[str]

class HitPackage:
    ecosystem: str
    name: str
    versions: list[str]
    constraint: str | None
    path: str
    line: int

class UsageReport:
    call_sites: list[CallSite]
    dependents: int
    dependents_without_calls: list[str]
    dependents_unread: list[str]
    files_unread: int
    not_parsed: list[NotParsed]

class IndexReport:
    repo: str
    head_commit: str
    files: int
    chunks: int
    over_budget: int
    skipped: list[tuple[str, str]]
    secrets_masked: int
    reused: int
    symbols: int
    dependencies: int
    unmatched_overrides: list[str]
    not_parsed: list[tuple[str, str]]
    head_commit_date: str | None
    newest_tag: tuple[str, str] | None
    upstream_error: str | None

class ChunkExport:
    repo: str
    head_commit: str
    files: list[tuple[str, str, str]]
    chunks: list[tuple[str, int, int, str, str, bool]]
    skipped: list[tuple[str, str]]
    secrets_masked: int

class Engine:
    def __init__(
        self,
        data_dir: str | PathLike[str],
        rebuild: bool = False,
        models_dir: str | PathLike[str] | None = None,
        *,
        offline: bool = False,
    ) -> None: ...
    @property
    def models_dir(self) -> Path: ...
    def embed_profile(self) -> str: ...
    def embedder_backend(self) -> str: ...
    def embed_texts(self, texts: list[str]) -> list[list[float]]: ...
    def export_missing_chunks(
        self, canonical_id: str, url: str, branch: str, commit: str | None = None, scan_secrets: bool = True
    ) -> list[tuple[str, str]]: ...
    def embed_shard(
        self, input_path: str | PathLike[str], output_path: str | PathLike[str]
    ) -> tuple[int, int, str]: ...
    def index_repo(
        self,
        canonical_id: str,
        url: str,
        branch: str,
        licence_class: str,
        licence_spdx: str | None,
        licence_source: str,
        commit: str | None = None,
        scan_secrets: bool = True,
        licence_overrides: list[tuple[str, str]] = ...,
    ) -> IndexReport: ...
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
        licence_overrides: list[tuple[str, str]] = ...,
    ) -> IndexReport: ...
    def remove_repo(self, canonical_id: str) -> None: ...
    def prune_old_versions(self, older_than_seconds: int = 604800) -> tuple[int, int]: ...
    def chunk_repo(
        self, canonical_id: str, url: str, branch: str, commit: str | None = None, scan_secrets: bool = True
    ) -> ChunkExport: ...
    def search(self, query: str, k: int = 8, repos: list[str] | None = None, kind: str | None = None) -> list[Hit]: ...
    def candidates(self, query: str, repos: list[str] | None = None) -> list[Hit]: ...
    def full_text_ready(self) -> bool: ...
    def no_match_below(self) -> float: ...
    def no_match_floor(self) -> float: ...
    def symbols(
        self, name: str, definitions: bool = True, repos: list[str] | None = None, limit: int = 20
    ) -> list[Symbol]: ...
    def references_in(
        self, canonical_id: str, path: str, start_line: int, end_line: int, limit: int = 50
    ) -> list[Symbol]: ...
    def package(self, spec: str, repos: list[str] | None = None) -> PackageCheck: ...
    def hit_packages(self, canonical_id: str, commit: str, path: str) -> list[HitPackage]: ...
    def usage(
        self, spec: str, api: str, module: str | None = None, repos: list[str] | None = None, limit: int = 100
    ) -> UsageReport: ...
    def deep_search(
        self, query: str, k: int = 8, repos: list[str] | None = None, kind: str | None = None
    ) -> list[Hit]: ...
    def chunk_vectors(self, repo: str, chunks: list[tuple[str, int, int]]) -> list[list[float]]: ...
    def file_licences(self, canonical_id: str) -> dict[str, tuple[str, str | None, str]]: ...
    def read_file(self, canonical_id: str, commit: str, path: str) -> tuple[str, str]: ...
    def grep(
        self,
        canonical_id: str,
        commit: str,
        pattern: str,
        path_prefix: str | None = None,
        case_insensitive: bool = False,
        max_matches: int = 50,
    ) -> tuple[list[tuple[str, int, str]], int, int, bool]: ...

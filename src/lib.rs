//! Python bindings for corpus-core. maturin builds this crate as `engineering_corpus._core`.

/// Declarative module form, as in PyO3 v0.30.1 `guide/src/module.md`.
/// The name must match `module-name` in `pyproject.toml`.
#[pyo3::pymodule(name = "_core")]
mod bindings {
    use std::collections::HashMap;
    use std::path::PathBuf;
    use std::sync::{LazyLock, Mutex, MutexGuard};
    use std::time::Duration;

    use corpus_core::abstain;
    use corpus_core::chunk::language;
    use corpus_core::compare::{Grouping, MIN_BACKING, RepoProfile, approaches, explore};
    use corpus_core::deps::PackageQuery;
    use corpus_core::doc_kind::DocKind;
    use corpus_core::embed::{EMBED_DIM, Embedder, GraniteTokenizer, NO_MATCH_BELOW, TextEmbedder, granite_profile};
    use corpus_core::format::{self, FormatError};
    use corpus_core::git::GitError;
    use corpus_core::grep::GrepError;
    use corpus_core::index::{self, IndexError, RepoToIndex, SearchHit};
    use corpus_core::read::ReadError;
    use corpus_core::rerank::Reranker;
    use corpus_core::secrets::SecretScan;
    use corpus_core::shards;
    use corpus_core::store::{DependencyRow, NotParsedRow, Store, StoreError, SymbolRow};
    use pyo3::exceptions::{PyRuntimeError, PyValueError};
    use pyo3::prelude::*;

    /// One runtime for LanceDB's async API. Rust work runs with the GIL released (`Python::detach`).
    static RUNTIME: LazyLock<tokio::runtime::Runtime> = LazyLock::new(|| {
        tokio::runtime::Builder::new_multi_thread()
            .enable_all()
            .build()
            .expect("cannot start the tokio runtime")
    });

    /// The most hits one search may return.
    const MAX_K: usize = 100;

    /// `{path: (class, spdx, source)}`.
    type FileLicences = HashMap<String, (String, Option<String>, String)>;
    /// `(matches, files_searched, files_not_scanned, truncated)`, with each match `(path, line, text)`.
    type GrepAnswer = (Vec<(String, u32, String)>, usize, usize, bool);
    type ProfileArgs = (f32, Vec<Vec<f32>>, Vec<String>, Vec<String>);

    /// The version of the index format this engine reads and writes. The CHANGELOG's `Index format:` line must
    /// equal it.
    #[pyfunction]
    fn index_format() -> u32 {
        format::INDEX_FORMAT
    }

    /// The engine version. It equals the Python package version, because both come from the workspace `Cargo.toml`.
    #[pyfunction]
    fn version() -> &'static str {
        corpus_core::VERSION
    }

    type Groups = Vec<(Vec<usize>, Vec<String>, Vec<String>)>;

    fn repo_profiles(profiles: Vec<ProfileArgs>) -> Vec<RepoProfile> {
        profiles
            .into_iter()
            .map(|(relevance, vectors, packages, texts)| RepoProfile {
                relevance,
                vectors,
                packages: packages.into_iter().collect(),
                texts,
            })
            .collect()
    }

    /// The defaults, with each setting given replacing its default; a setting outside 0 to 1 is a `ValueError`.
    fn grouping(cut: Option<f32>, package_weight: Option<f32>, lambda: Option<f32>) -> PyResult<Grouping> {
        let defaults = Grouping::default();
        let grouping = Grouping {
            cut: cut.unwrap_or(defaults.cut),
            package_weight: package_weight.unwrap_or(defaults.package_weight),
            lambda: lambda.unwrap_or(defaults.lambda),
        };
        grouping
            .validate()
            .map_err(|err| PyValueError::new_err(err.to_string()))?;
        Ok(grouping)
    }

    /// Groups repos by approach. Each profile is its best chunk's score, its best chunks' vectors, the packages
    /// their files import and their texts; each group is its members by index, then what tells it apart. `cut`,
    /// `package_weight` and `lambda_` (each 0 to 1) replace the defaults the eval stratum tunes.
    #[pyfunction]
    #[pyo3(signature = (profiles, cut = None, package_weight = None, lambda_ = None))]
    fn group_approaches(
        profiles: Vec<ProfileArgs>,
        cut: Option<f32>,
        package_weight: Option<f32>,
        lambda_: Option<f32>,
    ) -> PyResult<Groups> {
        let grouping = grouping(cut, package_weight, lambda_)?;
        Ok(approaches(&repo_profiles(profiles), &grouping)
            .into_iter()
            .map(|group| (group.members, group.terms, group.packages))
            .collect())
    }

    /// The design space of a question (`corpus_explore`): every group backed by `min_backing` (default 2) or more
    /// distinct `lineages` (one per profile: an owner, or for a fork the owner of its origin), best backed first, as in
    /// `group_approaches`; then the members of the groups left out, most relevant first.
    #[pyfunction]
    #[pyo3(signature = (profiles, lineages, cut = None, package_weight = None, min_backing = None))]
    fn explore_options(
        profiles: Vec<ProfileArgs>,
        lineages: Vec<String>,
        cut: Option<f32>,
        package_weight: Option<f32>,
        min_backing: Option<usize>,
    ) -> PyResult<(Groups, Vec<Vec<usize>>)> {
        let grouping = grouping(cut, package_weight, None)?;
        let found = explore(
            &repo_profiles(profiles),
            &lineages,
            &grouping,
            min_backing.unwrap_or(MIN_BACKING),
        )
        .map_err(|err| PyValueError::new_err(err.to_string()))?;
        let options = found
            .options
            .into_iter()
            .map(|group| (group.members, group.terms, group.packages))
            .collect();
        Ok((options, found.leads))
    }

    /// `(spdx, class)` for a declared SPDX identifier or expression: the one set of licence rules.
    #[pyfunction]
    #[pyo3(signature = (declared))]
    fn classify_licence(declared: Option<&str>) -> (Option<String>, &'static str) {
        let classified = corpus_core::licence::classify(declared);
        (classified.spdx, classified.class.as_str())
    }

    /// Detect a licence file with the same matcher used to classify files at index time.
    #[pyfunction]
    fn detect_licence_file(py: Python<'_>, text: &str) -> PyResult<Option<String>> {
        static DETECTOR: LazyLock<Result<corpus_core::licence::Detector, String>> =
            LazyLock::new(|| corpus_core::licence::Detector::new().map_err(|err| err.to_string()));
        py.detach(|| {
            let detector = DETECTOR.as_ref().map_err(|err| PyRuntimeError::new_err(err.clone()))?;
            Ok(detector.licence_file(text))
        })
    }

    #[pyclass(frozen, get_all)]
    struct Hit {
        repo: String,
        path: String,
        start_line: u32,
        end_line: u32,
        commit: String,
        blob_sha: String,
        language: String,
        licence_class: String,
        licence_spdx: Option<String>,
        licence_source: String,
        text: String,
        score: f32,
        /// The chunk's rank in the dense list (1 is first), or None when that list did not have it.
        dense_rank: Option<u32>,
        /// The chunk's rank in the full-text list, or None.
        keyword_rank: Option<u32>,
        /// The query's terms that the chunk's header or lines contain, in query order.
        matched_terms: Vec<String>,
        /// The chunk's cosine similarity to the query, when the dense list had it.
        similarity: Option<f32>,
    }

    impl From<SearchHit> for Hit {
        fn from(found: SearchHit) -> Self {
            let SearchHit {
                hit,
                dense_rank,
                keyword_rank,
                matched_terms,
                similarity,
            } = found;
            Self {
                repo: hit.repo,
                path: hit.path,
                start_line: hit.start_line,
                end_line: hit.end_line,
                commit: hit.commit,
                blob_sha: hit.blob_sha,
                language: hit.language,
                licence_class: hit.licence_class,
                licence_spdx: hit.licence_spdx,
                licence_source: hit.licence_source,
                text: hit.text,
                score: hit.score,
                dense_rank,
                keyword_rank,
                matched_terms,
                similarity,
            }
        }
    }

    /// A definition or reference from the symbol index, with 1-based lines.
    #[pyclass(frozen, get_all)]
    struct Symbol {
        repo: String,
        path: String,
        commit: String,
        blob_sha: String,
        language: String,
        name: String,
        kind: String,
        is_definition: bool,
        name_line: u32,
        start_line: u32,
        end_line: u32,
        doc: Option<String>,
    }

    impl From<SymbolRow> for Symbol {
        fn from(row: SymbolRow) -> Self {
            Self {
                repo: row.repo,
                path: row.path,
                commit: row.commit,
                blob_sha: row.blob_sha,
                language: row.language,
                name: row.name,
                kind: row.kind,
                is_definition: row.is_definition,
                name_line: row.name_line,
                start_line: row.start_line,
                end_line: row.end_line,
                doc: row.doc,
            }
        }
    }

    /// A dependency fact: a package a lockfile or manifest of `repo` names, with the file and line.
    #[pyclass(frozen, get_all)]
    #[derive(Clone)]
    struct DependencyFact {
        repo: String,
        commit: String,
        path: String,
        line: u32,
        /// `cargo`, `npm`, `pypi` or `golang`.
        ecosystem: String,
        /// The name in the ecosystem's normal form.
        name: String,
        /// The name as the file writes it.
        written: String,
        version: Option<String>,
        constraint: Option<String>,
        marker: Option<String>,
        /// `registry`, `git`, `local` (the repo's own package or a path dependency) or `other`.
        source_kind: String,
        source_url: String,
        source_rev: Option<String>,
        scope: Option<String>,
    }

    impl From<DependencyRow> for DependencyFact {
        fn from(row: DependencyRow) -> Self {
            Self {
                repo: row.repo,
                commit: row.commit,
                path: row.path,
                line: row.line,
                ecosystem: row.ecosystem,
                name: row.name,
                written: row.written,
                version: row.version,
                constraint: row.constraint,
                marker: row.marker,
                source_kind: row.source_kind,
                source_url: row.source_url,
                source_rev: row.source_rev,
                scope: row.scope,
            }
        }
    }

    /// A dependency file that gave no facts, and why.
    #[pyclass(frozen, get_all)]
    #[derive(Clone)]
    struct NotParsed {
        repo: String,
        commit: String,
        path: String,
        reason: String,
    }

    impl From<NotParsedRow> for NotParsed {
        fn from(row: NotParsedRow) -> Self {
            Self {
                repo: row.repo,
                commit: row.commit,
                path: row.path,
                reason: row.reason,
            }
        }
    }

    /// What the index knows about one package: the facts that name it, and the dependency files of its ecosystems
    /// that were not parsed, where it may hide.
    #[pyclass(frozen, get_all)]
    struct PackageCheck {
        facts: Vec<DependencyFact>,
        not_parsed: Vec<NotParsed>,
    }

    /// A call site of an API, with how it handles the call failing.
    #[pyclass(frozen, get_all)]
    #[derive(Clone)]
    struct CallSite {
        repo: String,
        commit: String,
        path: String,
        language: String,
        line: u32,
        /// `direct` (through the module or a name imported from it) or `method` (on another object).
        reach: String,
        /// `caught`, `propagated`, `checked`, `panics` or `unhandled`.
        error_path: String,
        /// The line that shows the error path.
        error_line: u32,
        context_start: u32,
        /// None when the walk skipped the file, so it was never scanned for secrets.
        context: Option<String>,
        /// The repo's versions of the package.
        versions: Vec<String>,
    }

    /// What `corpus_usage` found for one API of one package.
    #[pyclass(frozen, get_all)]
    struct UsageReport {
        call_sites: Vec<CallSite>,
        dependents: usize,
        dependents_without_calls: Vec<String>,
        dependents_unread: Vec<String>,
        files_unread: usize,
        not_parsed: Vec<NotParsed>,
    }

    /// A package a hit's file imports, at the versions of the dependency file nearest to it.
    #[pyclass(frozen, get_all)]
    #[derive(Clone)]
    struct HitPackage {
        /// `cargo`, `npm`, `pypi` or `golang`.
        ecosystem: String,
        name: String,
        versions: Vec<String>,
        constraint: Option<String>,
        /// The dependency file and the line of its first entry for the package.
        path: String,
        line: u32,
    }

    /// The most call sites one `usage` call may return.
    const MAX_USAGE: usize = 500;

    fn package_query(spec: &str) -> PyResult<PackageQuery> {
        PackageQuery::parse(spec).ok_or_else(|| {
            PyValueError::new_err(format!(
                "invalid package: {spec:?}; expected name or name@version, optionally after cargo:, npm:, pypi: or golang:"
            ))
        })
    }

    #[pyclass(frozen, get_all)]
    struct IndexReport {
        repo: String,
        head_commit: String,
        files: usize,
        chunks: usize,
        over_budget: usize,
        /// `(path, reason)` for every file the walk skipped.
        skipped: Vec<(String, String)>,
        /// Secrets Betterleaks found and masked before chunking.
        secrets_masked: usize,
        /// Chunks whose vector was reused because their text and the embedding profile were unchanged.
        reused: usize,
        /// Definitions and references the tags queries found.
        symbols: usize,
        /// Dependency facts from the repo's lockfiles and manifests.
        dependencies: usize,
        /// The reviewed licence overrides that match no file.
        unmatched_overrides: Vec<String>,
        /// `(path, reason)` for every dependency file that gave no facts.
        not_parsed: Vec<(String, String)>,
        /// The head commit's committer date, ISO 8601.
        head_commit_date: Option<String>,
        /// `(tag, commit)` of the newest version tag upstream; None when there is none.
        newest_tag: Option<(String, String)>,
        /// Why the upstream tags could not be read; the index is complete without them.
        upstream_error: Option<String>,
    }

    /// A repo's files and chunks before embedding, as the bake-off harness reads them.
    #[pyclass(frozen, get_all)]
    struct ChunkExport {
        repo: String,
        head_commit: String,
        /// `(path, language, text)` for every walked file.
        files: Vec<(String, String, String)>,
        /// `(path, start_line, end_line, text, embed_text, over_budget)` for every chunk.
        chunks: Vec<(String, u32, u32, String, String, bool)>,
        /// `(path, reason)` for every file the walk skipped.
        skipped: Vec<(String, String)>,
        /// Secrets Betterleaks found and masked before chunking.
        secrets_masked: usize,
    }

    /// Owns the index and the embedding model. One `Engine` per process: the model loads on first use.
    #[pyclass(frozen)]
    struct Engine {
        data_dir: PathBuf,
        /// Where the models are downloaded to: the data folder's `models/` unless the caller shares one.
        models_dir: PathBuf,
        offline: bool,
        store: Store,
        embedder: Mutex<Option<Embedder>>,
        tokenizer: Mutex<Option<GraniteTokenizer>>,
        reranker: Mutex<Option<Reranker>>,
        /// The abstention line, with the chunk table's version it was calibrated on.
        no_match: Mutex<Option<(Option<u64>, f32)>>,
    }

    impl Engine {
        /// The abstention line for the index as it is now: calibrated on its chunks the first time it is asked for
        /// and again after any write to them, so `corpus add` and `corpus remove` keep it right in a server that is
        /// already running. `NO_MATCH_BELOW` stands when that cannot be done; stderr says why (stdout is the
        /// protocol's).
        fn calibrated_line(&self) -> f32 {
            self.try_calibrated_line().unwrap_or_else(|why| {
                eprintln!("corpus: could not calibrate the no-match line, using {NO_MATCH_BELOW}: {why}");
                NO_MATCH_BELOW
            })
        }

        fn try_calibrated_line(&self) -> Result<f32, String> {
            let mut cached = self
                .no_match
                .lock()
                .map_err(|_| "the no-match line lock is poisoned".to_owned())?;
            let version = RUNTIME
                .block_on(self.store.chunk_version())
                .map_err(|err| err.to_string())?;
            if version.is_none() {
                return Ok(NO_MATCH_BELOW);
            }
            if let Some((seen, line)) = *cached
                && seen == version
            {
                return Ok(line);
            }
            let mut guard = self.embedder()?;
            let embedder = guard.as_mut().ok_or("the embedder is not loaded")?;
            let line = RUNTIME
                .block_on(abstain::calibrate(embedder, &self.store))
                .map_err(|err| err.to_string())?;
            *cached = Some((version, line));
            Ok(line)
        }

        fn require_local_source(&self, canonical_id: &str) -> PyResult<()> {
            if self.offline && !canonical_id.starts_with("local/git/") {
                return Err(PyValueError::new_err("offline indexing requires a local Git source"));
            }
            Ok(())
        }

        fn embedder(&self) -> Result<MutexGuard<'_, Option<Embedder>>, String> {
            let mut guard = self
                .embedder
                .lock()
                .map_err(|_| "the embedder lock is poisoned".to_owned())?;
            if guard.is_none() {
                let model = if self.offline {
                    Embedder::granite_local(&self.models_dir)
                } else {
                    Embedder::granite(self.models_dir.clone())
                }
                .map_err(|err| err.to_string())?;
                *guard = Some(model);
            }
            Ok(guard)
        }

        fn tokenizer(&self) -> Result<MutexGuard<'_, Option<GraniteTokenizer>>, String> {
            let mut guard = self
                .tokenizer
                .lock()
                .map_err(|_| "the tokenizer lock is poisoned".to_owned())?;
            if guard.is_none() {
                let tok = if self.offline {
                    GraniteTokenizer::load_local(&self.models_dir)
                } else {
                    GraniteTokenizer::load(self.models_dir.clone())
                }
                .map_err(|err| err.to_string())?;
                *guard = Some(tok);
            }
            Ok(guard)
        }

        /// The reranker, loaded on the first deep search only: it takes about 1.4 GB, as `rerank.rs` measured it.
        fn reranker(&self) -> Result<MutexGuard<'_, Option<Reranker>>, String> {
            let mut guard = self
                .reranker
                .lock()
                .map_err(|_| "the reranker lock is poisoned".to_owned())?;
            if guard.is_none() {
                let model = if self.offline {
                    Reranker::gte_local(&self.models_dir.join("reranker"))
                } else {
                    Reranker::gte(self.models_dir.clone())
                }
                .map_err(|err| err.to_string())?;
                *guard = Some(model);
            }
            Ok(guard)
        }
    }

    /// A refusal to read a data folder, or the folder failing: the message already names the command to run.
    fn format_err(err: FormatError) -> PyErr {
        PyRuntimeError::new_err(err.to_string())
    }

    fn scan(scan_secrets: bool) -> SecretScan {
        if scan_secrets {
            SecretScan::Betterleaks
        } else {
            SecretScan::Skip
        }
    }

    /// A bad repo id is the caller's mistake (ValueError); anything else is the engine's (RuntimeError).
    fn store_err(err: StoreError) -> PyErr {
        match err {
            StoreError::InvalidRepo(_) => PyValueError::new_err(err.to_string()),
            other => PyRuntimeError::new_err(other.to_string()),
        }
    }

    /// A read or grep the caller can fix (a bad path, pattern or commit; a file never scanned; a repo to index again)
    /// is a ValueError; the git object store or the index failing is a RuntimeError.
    fn serve_err(err: IndexError) -> PyErr {
        match err {
            IndexError::Read(ReadError::Git(_)) | IndexError::Grep(GrepError::Git(_)) => {
                PyRuntimeError::new_err(err.to_string())
            }
            IndexError::Read(_) | IndexError::Grep(_) | IndexError::Store(StoreError::InvalidRepo(_)) => {
                PyValueError::new_err(err.to_string())
            }
            other => PyRuntimeError::new_err(other.to_string()),
        }
    }

    /// The kind a search asks for, from the word the tool takes; any other word is the caller's mistake.
    fn parse_kind(kind: Option<&str>) -> PyResult<Option<DocKind>> {
        kind.map(|word| {
            DocKind::parse(word).ok_or_else(|| {
                PyValueError::new_err(format!(
                    "kind must be decision, changelog or agent-instructions, not {word:?}"
                ))
            })
        })
        .transpose()
    }

    fn to_py_err(err: IndexError) -> PyErr {
        match err {
            IndexError::Git(GitError::InvalidBranch(_)) | IndexError::Store(StoreError::InvalidRepo(_)) => {
                PyValueError::new_err(err.to_string())
            }
            other => PyRuntimeError::new_err(other.to_string()),
        }
    }

    fn report_to_py(canonical_id: String, report: index::IndexReport) -> IndexReport {
        IndexReport {
            repo: canonical_id,
            head_commit: report.head_commit,
            files: report.files,
            chunks: report.chunks,
            over_budget: report.over_budget,
            skipped: report
                .skipped
                .into_iter()
                .map(|s| (s.path, s.reason.as_str().to_owned()))
                .collect(),
            secrets_masked: report.secrets_masked,
            reused: report.reused,
            symbols: report.symbols,
            dependencies: report.dependencies,
            unmatched_overrides: report.unmatched_overrides,
            not_parsed: report
                .not_parsed
                .into_iter()
                .map(|row| (row.path, row.reason))
                .collect(),
            head_commit_date: report.head_commit_date,
            newest_tag: report.newest_tag.map(|tag| (tag.tag, tag.commit)),
            upstream_error: report.upstream_error,
        }
    }

    #[pymethods]
    impl Engine {
        /// Opens the data folder. A folder whose index this engine cannot read correctly is refused with the command
        /// that fixes it; `rebuild=True` drops its index first, for `corpus index --rebuild`. `models_dir`
        /// moves the model downloads out of the data folder, so that two folders share one copy.
        #[new]
        #[pyo3(signature = (data_dir, rebuild = false, models_dir = None, *, offline = false))]
        fn new(
            py: Python<'_>,
            data_dir: PathBuf,
            rebuild: bool,
            models_dir: Option<PathBuf>,
            offline: bool,
        ) -> PyResult<Self> {
            let uri = data_dir.join("index");
            let uri = uri
                .to_str()
                .ok_or_else(|| PyValueError::new_err("data_dir must be valid UTF-8"))?
                .to_owned();
            let store = py
                .detach(|| RUNTIME.block_on(Store::open(&uri, EMBED_DIM)))
                .map_err(|err| PyRuntimeError::new_err(err.to_string()))?;
            py.detach(|| {
                RUNTIME.block_on(async {
                    if rebuild {
                        format::rebuild(&data_dir, &store).await
                    } else {
                        format::check(&data_dir, &store, &granite_profile()).await.map(|_| ())
                    }
                })
            })
            .map_err(format_err)?;
            Ok(Self {
                models_dir: models_dir.unwrap_or_else(|| data_dir.join("models")),
                offline,
                data_dir,
                store,
                embedder: Mutex::new(None),
                tokenizer: Mutex::new(None),
                reranker: Mutex::new(None),
                no_match: Mutex::new(None),
            })
        }

        /// Where this engine keeps the models it downloads.
        #[getter]
        fn models_dir(&self) -> PathBuf {
            self.models_dir.clone()
        }

        /// The active embedding profile string (model, revision, max tokens, pipeline version).
        fn embed_profile(&self) -> String {
            granite_profile()
        }

        /// Loads the embedder if needed and returns its active backend: `"cpu"` or `"cuda"`.
        fn embedder_backend(&self, py: Python<'_>) -> PyResult<String> {
            py.detach(|| {
                let guard = self.embedder().map_err(PyRuntimeError::new_err)?;
                let embedder = guard
                    .as_ref()
                    .ok_or_else(|| PyRuntimeError::new_err("the embedder is not loaded"))?;
                Ok(embedder.backend().as_str().to_owned())
            })
        }

        /// Embeds `texts` in input order using the active embedder (for parity checks and throughput probes).
        fn embed_texts(&self, py: Python<'_>, texts: Vec<String>) -> PyResult<Vec<Vec<f32>>> {
            py.detach(|| {
                let mut guard = self.embedder().map_err(PyRuntimeError::new_err)?;
                let embedder = guard
                    .as_mut()
                    .ok_or_else(|| PyRuntimeError::new_err("the embedder is not loaded"))?;
                embedder
                    .embed_documents(&texts)
                    .map_err(|err| PyRuntimeError::new_err(err.to_string()))
            })
        }

        /// Prepares one repo using only the tokenizer and returns `(embed_key, embed_text)` pairs missing from the
        /// store, skipping chunks already embedded on this node.
        #[pyo3(signature = (canonical_id, url, branch, commit = None, scan_secrets = true))]
        fn export_missing_chunks(
            &self,
            py: Python<'_>,
            canonical_id: String,
            url: String,
            branch: String,
            commit: Option<String>,
            scan_secrets: bool,
        ) -> PyResult<Vec<(String, String)>> {
            self.require_local_source(&canonical_id)?;
            let clones = self.data_dir.join("repos");
            py.detach(|| {
                let guard = self.tokenizer().map_err(PyRuntimeError::new_err)?;
                let tokenizer = guard
                    .as_ref()
                    .ok_or_else(|| PyRuntimeError::new_err("the tokenizer is not loaded"))?;
                RUNTIME
                    .block_on(index::export_missing_chunks(
                        &canonical_id,
                        &url,
                        &branch,
                        commit.as_deref(),
                        scan(scan_secrets),
                        &clones,
                        tokenizer,
                        &self.store,
                    ))
                    .map_err(to_py_err)
            })
        }

        /// Embeds one `.jsonl` text shard into an `ECVEC01\0` binary vector shard atomically, returning
        /// `(total_rows, unique_embedded, backend)`.
        fn embed_shard(
            &self,
            py: Python<'_>,
            input_path: PathBuf,
            output_path: PathBuf,
        ) -> PyResult<(usize, usize, String)> {
            py.detach(|| {
                let mut guard = self.embedder().map_err(PyRuntimeError::new_err)?;
                let embedder = guard
                    .as_mut()
                    .ok_or_else(|| PyRuntimeError::new_err("the embedder is not loaded"))?;
                let backend = embedder.backend().as_str().to_owned();
                let stats = shards::embed_shard_file(&input_path, &output_path, embedder)
                    .map_err(|err| PyRuntimeError::new_err(err.to_string()))?;
                Ok((stats.total_rows, stats.unique_embedded, backend))
            })
        }

        /// Clones or updates one repo and replaces its rows in the index, at `commit` when it is given.
        #[allow(clippy::too_many_arguments)]
        #[pyo3(signature = (canonical_id, url, branch, licence_class, licence_spdx, licence_source, commit = None, scan_secrets = true, licence_overrides = Vec::new()))]
        fn index_repo(
            &self,
            py: Python<'_>,
            canonical_id: String,
            url: String,
            branch: String,
            licence_class: String,
            licence_spdx: Option<String>,
            licence_source: String,
            commit: Option<String>,
            scan_secrets: bool,
            licence_overrides: Vec<(String, String)>,
        ) -> PyResult<IndexReport> {
            self.index_repo_with_shards(
                py,
                canonical_id,
                url,
                branch,
                licence_class,
                licence_spdx,
                licence_source,
                Vec::new(),
                commit,
                scan_secrets,
                licence_overrides,
            )
        }

        /// Indexes one repo, reusing vectors from the store first, then `shard_paths` (`ECVEC01\0` files) by
        /// `embed_key`, and calling the embedder only for any chunks still missing.
        #[allow(clippy::too_many_arguments)]
        #[pyo3(signature = (canonical_id, url, branch, licence_class, licence_spdx, licence_source, shard_paths, commit = None, scan_secrets = true, licence_overrides = Vec::new()))]
        fn index_repo_with_shards(
            &self,
            py: Python<'_>,
            canonical_id: String,
            url: String,
            branch: String,
            licence_class: String,
            licence_spdx: Option<String>,
            licence_source: String,
            shard_paths: Vec<PathBuf>,
            commit: Option<String>,
            scan_secrets: bool,
            licence_overrides: Vec<(String, String)>,
        ) -> PyResult<IndexReport> {
            self.require_local_source(&canonical_id)?;
            let clones = self.data_dir.join("repos");
            let report = py.detach(|| {
                let repo = RepoToIndex {
                    canonical_id: &canonical_id,
                    url: &url,
                    branch: &branch,
                    licence_class: &licence_class,
                    licence_spdx: licence_spdx.as_deref(),
                    licence_source: &licence_source,
                    licence_overrides: &licence_overrides,
                    commit: commit.as_deref(),
                    scan: scan(scan_secrets),
                };
                let mut guard = self.embedder().map_err(PyRuntimeError::new_err)?;
                let embedder = guard
                    .as_mut()
                    .ok_or_else(|| PyRuntimeError::new_err("the embedder is not loaded"))?;
                RUNTIME
                    .block_on(index::index_repo_with_shards(
                        &repo,
                        &clones,
                        embedder,
                        &self.store,
                        &shard_paths,
                    ))
                    .map_err(to_py_err)
            })?;
            // The first index of a folder stamps it with this engine's format and embedding.
            format::ensure_stamp(&self.data_dir, &granite_profile(), EMBED_DIM).map_err(format_err)?;
            Ok(report_to_py(canonical_id, report))
        }

        /// Takes one repo out of the corpus: its rows in the index and its clone. A repo already gone is not an error.
        fn remove_repo(&self, py: Python<'_>, canonical_id: String) -> PyResult<()> {
            let clones = self.data_dir.join("repos");
            py.detach(|| RUNTIME.block_on(index::remove_repo(&canonical_id, &clones, &self.store)))
                .map_err(to_py_err)
        }

        /// Removes the versions of the index's tables that are older than `older_than_seconds` (a week by default),
        /// and the files only they used, as `(versions, bytes)`. Indexing a repo again leaves the rows it replaced in
        /// an old version; this gives the space back. 0 also removes what a reader that is still open would use, so it
        /// is for a folder nothing is serving.
        #[pyo3(signature = (older_than_seconds = 604_800))]
        fn prune_old_versions(&self, py: Python<'_>, older_than_seconds: u64) -> PyResult<(u64, u64)> {
            let pruned = py
                .detach(|| RUNTIME.block_on(self.store.prune_old_versions(Duration::from_secs(older_than_seconds))))
                .map_err(|err| PyRuntimeError::new_err(err.to_string()))?;
            Ok((pruned.versions, pruned.bytes))
        }

        /// Clones or updates one repo, at `commit` when it is given, and returns its files and chunks without embedding
        /// them, so every bake-off arm sees the same chunks.
        #[pyo3(signature = (canonical_id, url, branch, commit = None, scan_secrets = true))]
        fn chunk_repo(
            &self,
            py: Python<'_>,
            canonical_id: String,
            url: String,
            branch: String,
            commit: Option<String>,
            scan_secrets: bool,
        ) -> PyResult<ChunkExport> {
            self.require_local_source(&canonical_id)?;
            let clones = self.data_dir.join("repos");
            let prepared = py.detach(|| {
                let guard = self.embedder().map_err(PyRuntimeError::new_err)?;
                let embedder = guard
                    .as_ref()
                    .ok_or_else(|| PyRuntimeError::new_err("the embedder is not loaded"))?;
                index::prepare_repo(
                    &canonical_id,
                    &url,
                    &branch,
                    commit.as_deref(),
                    scan(scan_secrets),
                    &clones,
                    embedder,
                )
                .map_err(to_py_err)
            })?;
            let chunks = prepared
                .chunks
                .into_iter()
                .map(|c| {
                    let path = prepared.files[c.file].path.clone();
                    (path, c.start_line, c.end_line, c.text, c.embed_text, c.over_budget)
                })
                .collect();
            Ok(ChunkExport {
                repo: canonical_id,
                head_commit: prepared.head_commit,
                files: prepared
                    .files
                    .into_iter()
                    .map(|f| {
                        let lang = language(&f.path).to_owned();
                        (f.path, lang, f.text)
                    })
                    .collect(),
                chunks,
                skipped: prepared
                    .skipped
                    .into_iter()
                    .map(|s| (s.path, s.reason.as_str().to_owned()))
                    .collect(),
                secrets_masked: prepared.secrets_masked,
            })
        }

        /// The `k` best chunks for `query`, dense and full-text lists fused, optionally only from the given
        /// canonical repo ids and only of one kind of document (`decision`, `changelog` or `agent-instructions`).
        #[pyo3(signature = (query, k = 8, repos = None, kind = None))]
        fn search(
            &self,
            py: Python<'_>,
            query: String,
            k: usize,
            repos: Option<Vec<String>>,
            kind: Option<String>,
        ) -> PyResult<Vec<Hit>> {
            if !(1..=MAX_K).contains(&k) {
                return Err(PyValueError::new_err(format!("k must be between 1 and {MAX_K}")));
            }
            let kind = parse_kind(kind.as_deref())?;
            let hits = py.detach(|| {
                // The guard goes into the search, which gives it back as soon as the query is embedded.
                let guard = self.embedder().map_err(PyRuntimeError::new_err)?;
                RUNTIME
                    .block_on(index::search_releasing(
                        &query,
                        k,
                        repos.as_deref(),
                        kind,
                        guard,
                        &self.store,
                    ))
                    .map_err(to_py_err)?
                    .ok_or_else(|| PyRuntimeError::new_err("the embedder is not loaded"))
            })?;
            Ok(hits.into_iter().map(Hit::from).collect())
        }

        /// Every chunk of the dense and full-text lists, fused and uncut (up to twice the fusion depth), best first:
        /// a measurement aid for ranking work, not a tool.
        #[pyo3(signature = (query, repos = None))]
        fn candidates(&self, py: Python<'_>, query: String, repos: Option<Vec<String>>) -> PyResult<Vec<Hit>> {
            let hits = py.detach(|| {
                // The guard goes into the read, which gives it back as soon as the query is embedded.
                let guard = self.embedder().map_err(PyRuntimeError::new_err)?;
                RUNTIME
                    .block_on(index::candidates_releasing(
                        &query,
                        repos.as_deref(),
                        guard,
                        &self.store,
                    ))
                    .map_err(to_py_err)?
                    .ok_or_else(|| PyRuntimeError::new_err("the embedder is not loaded"))
            })?;
            Ok(hits.into_iter().map(Hit::from).collect())
        }

        /// The vectors of `repo`'s chunks at these `(path, start_line, end_line)`.
        fn chunk_vectors(
            &self,
            py: Python<'_>,
            repo: String,
            chunks: Vec<(String, u32, u32)>,
        ) -> PyResult<Vec<Vec<f32>>> {
            py.detach(|| {
                RUNTIME
                    .block_on(self.store.chunk_vectors(&repo, &chunks))
                    .map_err(|err| PyRuntimeError::new_err(err.to_string()))
            })
        }

        /// `search` with a cross-encoder on top: better order, seconds more on a CPU.
        #[pyo3(signature = (query, k = 8, repos = None, kind = None))]
        fn deep_search(
            &self,
            py: Python<'_>,
            query: String,
            k: usize,
            repos: Option<Vec<String>>,
            kind: Option<String>,
        ) -> PyResult<Vec<Hit>> {
            if !(1..=MAX_K).contains(&k) {
                return Err(PyValueError::new_err(format!("k must be between 1 and {MAX_K}")));
            }
            let kind = parse_kind(kind.as_deref())?;
            let hits = py.detach(|| {
                // The embedder goes back before the reranker's seconds, so plain searches need not wait for them.
                let vector = {
                    let mut guard = self.embedder().map_err(PyRuntimeError::new_err)?;
                    guard
                        .as_mut()
                        .ok_or_else(|| PyRuntimeError::new_err("the embedder is not loaded"))?
                        .embed_query(&query)
                        .map_err(|err| PyRuntimeError::new_err(err.to_string()))?
                };
                let mut guard = self.reranker().map_err(PyRuntimeError::new_err)?;
                let reranker = guard
                    .as_mut()
                    .ok_or_else(|| PyRuntimeError::new_err("the reranker is not loaded"))?;
                RUNTIME
                    .block_on(index::deep_search(
                        &query,
                        &vector,
                        k,
                        repos.as_deref(),
                        kind,
                        reranker,
                        &self.store,
                    ))
                    .map_err(to_py_err)
            })?;
            Ok(hits.into_iter().map(Hit::from).collect())
        }

        /// Up to `limit` symbols named exactly `name`: definitions, or references when `definitions` is false,
        /// optionally only from the given canonical repo ids.
        #[pyo3(signature = (name, definitions = true, repos = None, limit = 20))]
        fn symbols(
            &self,
            py: Python<'_>,
            name: String,
            definitions: bool,
            repos: Option<Vec<String>>,
            limit: usize,
        ) -> PyResult<Vec<Symbol>> {
            if !(1..=MAX_K).contains(&limit) {
                return Err(PyValueError::new_err(format!("limit must be between 1 and {MAX_K}")));
            }
            let rows = py
                .detach(|| RUNTIME.block_on(self.store.symbols(&name, definitions, repos.as_deref(), limit)))
                .map_err(store_err)?;
            Ok(rows.into_iter().map(Symbol::from).collect())
        }

        /// Up to `limit` references in `path` of `canonical_id` named on lines `start_line` to `end_line`: what the
        /// definition spanning them uses.
        #[pyo3(signature = (canonical_id, path, start_line, end_line, limit = 50))]
        fn references_in(
            &self,
            py: Python<'_>,
            canonical_id: String,
            path: String,
            start_line: u32,
            end_line: u32,
            limit: usize,
        ) -> PyResult<Vec<Symbol>> {
            if !(1..=MAX_K).contains(&limit) {
                return Err(PyValueError::new_err(format!("limit must be between 1 and {MAX_K}")));
            }
            let rows = py
                .detach(|| {
                    RUNTIME.block_on(
                        self.store
                            .references_in(&canonical_id, &path, start_line, end_line, limit),
                    )
                })
                .map_err(store_err)?;
            Ok(rows.into_iter().map(Symbol::from).collect())
        }

        /// The package check and the `uses` filter: the facts that name the package in `spec`
        /// (`[ecosystem:]name[@version]`, a version matching itself and the versions under it) and the dependency files
        /// of its ecosystems that were not parsed, optionally only from `repos`.
        #[pyo3(signature = (spec, repos = None))]
        fn package(&self, py: Python<'_>, spec: String, repos: Option<Vec<String>>) -> PyResult<PackageCheck> {
            let query = package_query(&spec)?;
            let found = py
                .detach(|| RUNTIME.block_on(index::package_facts(&self.store, &query, repos.as_deref())))
                .map_err(store_err)?;
            Ok(PackageCheck {
                facts: found.facts.into_iter().map(DependencyFact::from).collect(),
                not_parsed: found.not_parsed.into_iter().map(NotParsed::from).collect(),
            })
        }

        /// The packages the file at `path` of `canonical_id` imports at `commit`, each from the dependency file nearest
        /// to it; empty when the file cannot be read or its language has no rules.
        fn hit_packages(
            &self,
            py: Python<'_>,
            canonical_id: String,
            commit: String,
            path: String,
        ) -> PyResult<Vec<HitPackage>> {
            let clones = self.data_dir.join("repos");
            let found = py
                .detach(|| RUNTIME.block_on(index::hit_packages(&self.store, &clones, &canonical_id, &commit, &path)))
                .map_err(to_py_err)?;
            Ok(found
                .into_iter()
                .map(|package| HitPackage {
                    ecosystem: package.ecosystem,
                    name: package.name,
                    versions: package.versions,
                    constraint: package.constraint,
                    path: package.path,
                    line: package.line,
                })
                .collect())
        }

        /// `corpus_usage`: the call sites of `api` in the repos that depend on the package in `spec`, each in a
        /// file that imports it (by `module`, or the package's own name), with its error path and the repo's versions.
        #[pyo3(signature = (spec, api, module = None, repos = None, limit = 100))]
        fn usage(
            &self,
            py: Python<'_>,
            spec: String,
            api: String,
            module: Option<String>,
            repos: Option<Vec<String>>,
            limit: usize,
        ) -> PyResult<UsageReport> {
            if !(1..=MAX_USAGE).contains(&limit) {
                return Err(PyValueError::new_err(format!(
                    "limit must be between 1 and {MAX_USAGE}"
                )));
            }
            let one_name = |name: &str| !name.is_empty() && name.len() <= 256 && !name.chars().any(char::is_whitespace);
            if !one_name(&api) || module.as_deref().is_some_and(|module| !one_name(module)) {
                return Err(PyValueError::new_err("api and module must each be one name"));
            }
            let query = package_query(&spec)?;
            let clones = self.data_dir.join("repos");
            let found = py
                .detach(|| {
                    RUNTIME.block_on(index::usage(
                        &self.store,
                        &clones,
                        &query,
                        &api,
                        module.as_deref(),
                        repos.as_deref(),
                        limit,
                    ))
                })
                .map_err(to_py_err)?;
            Ok(UsageReport {
                call_sites: found
                    .call_sites
                    .into_iter()
                    .map(|site| CallSite {
                        repo: site.repo,
                        commit: site.commit,
                        path: site.path,
                        language: site.language,
                        line: site.line,
                        reach: site.reach.as_str().to_owned(),
                        error_path: site.error_path.as_str().to_owned(),
                        error_line: site.error_line,
                        context_start: site.context_start,
                        context: site.context,
                        versions: site.versions,
                    })
                    .collect(),
                dependents: found.dependents,
                dependents_without_calls: found.dependents_without_calls,
                dependents_unread: found.dependents_unread,
                files_unread: found.files_unread,
                not_parsed: found.not_parsed.into_iter().map(NotParsed::from).collect(),
            })
        }

        /// The best cosine similarity below which a search counts as no strong match: the bake-off's line, moved by
        /// how near this index holds ten questions no code corpus answers. The first call after the index changes
        /// embeds them (seconds on a CPU); the others return the line they found.
        fn no_match_below(&self, py: Python<'_>) -> f32 {
            py.detach(|| self.calibrated_line())
        }

        /// The bake-off's fixed line, `NO_MATCH_BELOW`: the lowest best similarity a repo may have and still join a
        /// comparison. It does not follow the index, because raising it with the calibrated line thinned out
        /// comparisons that were well founded.
        fn no_match_floor(&self) -> f32 {
            NO_MATCH_BELOW
        }

        /// Whether every indexed chunk can be found through the full-text list; False for an empty index, or one
        /// built before full-text search until each of its repos is indexed again.
        fn full_text_ready(&self, py: Python<'_>) -> PyResult<bool> {
            py.detach(|| RUNTIME.block_on(self.store.full_text_ready()))
                .map_err(|err| PyRuntimeError::new_err(err.to_string()))
        }

        /// Each file the index recorded for `canonical_id`, as `{path: (class, spdx, source)}`: its own licence.
        fn file_licences(&self, py: Python<'_>, canonical_id: String) -> PyResult<FileLicences> {
            py.detach(|| RUNTIME.block_on(self.store.file_licences(&canonical_id)))
                .map_err(|err| serve_err(err.into()))
        }

        /// The text of `path` at `commit` in `canonical_id`, as `(blob_sha, text)`: only a file the index scanned for
        /// secrets, masked where it masked one.
        fn read_file(
            &self,
            py: Python<'_>,
            canonical_id: String,
            commit: String,
            path: String,
        ) -> PyResult<(String, String)> {
            let clones = self.data_dir.join("repos");
            let file = py
                .detach(|| RUNTIME.block_on(index::read_scanned(&self.store, &clones, &canonical_id, &commit, &path)))
                .map_err(serve_err)?;
            Ok((file.blob_sha, file.text))
        }

        /// Lines matching `pattern` at `commit` in the files of `canonical_id` the index scanned for secrets, searched
        /// in their masked text, as `(matches, files_searched, files_not_scanned, truncated)` with each match
        /// `(path, line, text)`.
        #[allow(clippy::too_many_arguments)]
        #[pyo3(signature = (canonical_id, commit, pattern, path_prefix = None, case_insensitive = false, max_matches = 50))]
        fn grep(
            &self,
            py: Python<'_>,
            canonical_id: String,
            commit: String,
            pattern: String,
            path_prefix: Option<String>,
            case_insensitive: bool,
            max_matches: usize,
        ) -> PyResult<GrepAnswer> {
            let clones = self.data_dir.join("repos");
            let report = py
                .detach(|| {
                    RUNTIME.block_on(index::grep_scanned(
                        &self.store,
                        &clones,
                        &canonical_id,
                        &commit,
                        &pattern,
                        path_prefix.as_deref(),
                        case_insensitive,
                        max_matches,
                    ))
                })
                .map_err(serve_err)?;
            let matches = report.matches.into_iter().map(|m| (m.path, m.line, m.text)).collect();
            Ok((
                matches,
                report.files_searched,
                report.files_not_scanned,
                report.truncated,
            ))
        }
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn core_and_bindings_share_the_workspace_version() {
        assert_eq!(corpus_core::VERSION, env!("CARGO_PKG_VERSION"));
    }
}

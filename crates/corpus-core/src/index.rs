//! Indexing one repo (clone or update, walk, chunk, embed, store) and searching the index.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fmt;
use std::ops::DerefMut;

use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};

use crate::chunk::{chunk_text, embed, header, language};
use crate::deps::{self, Ecosystem, PackageQuery, Parsed};
use crate::doc_kind::{self, DocKind};
use crate::embed::{EmbedError, TextEmbedder};
use crate::fusion::{self, DEEP_DENSE_WEIGHT, DENSE_WEIGHT, DEPTH, Fused};
use crate::git::{self, GitError, VersionTag};
use crate::grep::{self, GrepError, GrepReport};
use crate::licence::{Detector, DetectorError, LicenceSource, TreeLicences, classify, override_for};
use crate::read::{self, FileText, ReadError};
use crate::rerank::TextReranker;
use crate::secrets::{self, SecretScan, SecretScanError};
use crate::shards::{self, ShardError};
use crate::store::{
    ChunkRow, DependencyRow, FileRow, NotParsedRow, Store, StoreError, StoredHit, SymbolRow, validate_repo_id,
};
use crate::symbols::{SymbolError, Tagger};
use crate::terms::terms;
use crate::usage::{ErrorPath, Reach, SourceFile, ecosystem_for, module_of, package_names};
use crate::walk::{self, FileBlob, Skipped, WalkError};

/// One registry entry to index. The caller (Python intake) has already filtered and validated it.
pub struct RepoToIndex<'a> {
    /// Canonical id, such as `github.com/pallets/itsdangerous`.
    pub canonical_id: &'a str,
    pub url: &'a str,
    pub branch: &'a str,
    pub licence_class: &'a str,
    pub licence_spdx: Option<&'a str>,
    pub licence_source: &'a str,
    /// Reviewed licences by folder or file, which decide before anything else.
    pub licence_overrides: &'a [(String, String)],
    /// Index exactly this commit instead of the branch tip.
    pub commit: Option<&'a str>,
    /// Mask secrets before anything is embedded; `Skip` only for private experiments.
    pub scan: SecretScan,
}

#[derive(Debug)]
pub struct IndexReport {
    pub head_commit: String,
    pub files: usize,
    pub chunks: usize,
    /// Chunks whose embedded text is over the token budget (single unsplittable lines).
    pub over_budget: usize,
    pub skipped: Vec<Skipped>,
    /// Secrets Betterleaks found and the walk masked before chunking.
    pub secrets_masked: usize,
    /// Chunks whose vector came from the index because their embed text and the embedding profile were unchanged.
    pub reused: usize,
    /// Definitions and references the tags queries found.
    pub symbols: usize,
    /// Dependency facts from the repo's lockfiles and manifests.
    pub dependencies: usize,
    /// The dependency files that gave no facts, each with the reason.
    pub not_parsed: Vec<NotParsedRow>,
    /// The reviewed licence overrides that match no file.
    pub unmatched_overrides: Vec<String>,
    /// The head commit's committer date, ISO 8601 (the freshness receipt).
    pub head_commit_date: Option<String>,
    /// The newest version tag upstream and its commit; None when origin has none.
    pub newest_tag: Option<VersionTag>,
    /// Why the upstream tags could not be read; the index is complete without them.
    pub upstream_error: Option<String>,
}

#[derive(Debug)]
pub enum IndexError {
    Git(GitError),
    Walk(WalkError),
    Embed(EmbedError),
    Store(StoreError),
    Io(std::io::Error),
    Secrets(SecretScanError),
    Symbols(SymbolError),
    Read(ReadError),
    Grep(GrepError),
    Licence(DetectorError),
    Shard(ShardError),
    /// The model returned a different number of vectors than it was given texts.
    VectorCount {
        texts: usize,
        vectors: usize,
    },
    /// A line number does not fit the index's 32-bit columns.
    LineOverflow,
}

impl fmt::Display for IndexError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Git(err) => err.fmt(f),
            Self::Walk(err) => err.fmt(f),
            Self::Embed(err) => err.fmt(f),
            Self::Store(err) => err.fmt(f),
            Self::Io(err) => write!(f, "filesystem: {err}"),
            Self::Secrets(err) => err.fmt(f),
            Self::Symbols(err) => err.fmt(f),
            Self::Read(err) => err.fmt(f),
            Self::Grep(err) => err.fmt(f),
            Self::Licence(err) => err.fmt(f),
            Self::Shard(err) => err.fmt(f),
            Self::VectorCount { texts, vectors } => write!(f, "the model returned {vectors} vectors for {texts} texts"),
            Self::LineOverflow => write!(f, "a line number does not fit in 32 bits"),
        }
    }
}

impl std::error::Error for IndexError {}

macro_rules! from_error {
    ($($source:ty => $variant:ident),* $(,)?) => {
        $(impl From<$source> for IndexError {
            fn from(err: $source) -> Self {
                Self::$variant(err)
            }
        })*
    };
}

from_error!(
    GitError => Git,
    WalkError => Walk,
    EmbedError => Embed,
    StoreError => Store,
    std::io::Error => Io,
    SecretScanError => Secrets,
    SymbolError => Symbols,
    ReadError => Read,
    GrepError => Grep,
    DetectorError => Licence,
    ShardError => Shard,
);

/// How much text of the files the walk skipped the scan reads per repo. The rest stays unserved: a repo with more
/// vendored text than this is rare, and the walk's own files are never cut.
const MAX_SKIPPED_SCAN_BYTES: usize = 256 * 1024 * 1024;

/// Where the bare clone of a repo lives: `<clones>/<canonical id>.git`. The id is validated first, so it
/// cannot climb out of `clones`.
pub fn clone_dir(clones: &Path, canonical_id: &str) -> Result<PathBuf, StoreError> {
    validate_repo_id(canonical_id)?;
    Ok(clones.join(format!("{canonical_id}.git")))
}

/// Takes a repo out of the corpus: its rows in the index, then its clone, then the owner's folder if that was its last
/// clone. The rows go first, so a failure half way leaves a repo that search no longer finds and that can be removed
/// again; a repo already gone is not an error.
pub async fn remove_repo(canonical_id: &str, clones: &Path, store: &Store) -> Result<(), IndexError> {
    let dir = clone_dir(clones, canonical_id)?;
    store.remove_repo(canonical_id).await?;
    git::remove_clone(&dir)?;
    // `<clones>/<host>/<owner>/` is empty once its last clone is gone. `remove_dir` refuses a folder that holds
    // anything, so another repo of the owner, or a clone still being made, is never touched.
    if let Some(owner) = dir.parent() {
        match std::fs::remove_dir(owner) {
            Ok(()) => {}
            Err(err)
                if matches!(
                    err.kind(),
                    std::io::ErrorKind::NotFound | std::io::ErrorKind::DirectoryNotEmpty
                ) => {}
            Err(err) => return Err(GitError::Io(err).into()),
        }
    }
    Ok(())
}

/// A repo at its branch tip or pin, walked and cut into chunks: everything that happens before embedding.
pub struct PreparedRepo {
    pub head_commit: String,
    pub head_commit_date: Option<String>,
    pub files: Vec<FileBlob>,
    pub skipped: Vec<Skipped>,
    pub chunks: Vec<PreparedChunk>,
    pub over_budget: usize,
    pub secrets_masked: usize,
    /// The files the walk skipped that the scan read all the same, so read and grep can serve them, masked.
    pub also_scanned: Vec<FileBlob>,
    /// The paths of the files the scan found a secret in, whose text here is masked.
    pub masked_files: BTreeSet<String>,
    /// What reading each dependency file gave, in path order.
    pub dependencies: Vec<Parsed>,
    /// What the tree's licence files grant, by folder.
    pub licences: TreeLicences,
}

/// One chunk of `PreparedRepo::files[file]`.
pub struct PreparedChunk {
    pub file: usize,
    pub start_line: u32,
    pub end_line: u32,
    /// The file's lines, byte for byte.
    pub text: String,
    /// What gets embedded: the header line, then `text`.
    pub embed_text: String,
    pub over_budget: bool,
}

/// Clones or updates the repo, pins it to `commit` when given, walks it and cuts every file to `embedder`'s token
/// budget. `canonical_id` is validated before it becomes a path.
pub fn prepare_repo(
    canonical_id: &str,
    url: &str,
    branch: &str,
    commit: Option<&str>,
    scan: SecretScan,
    clones: &Path,
    embedder: &impl TextEmbedder,
) -> Result<PreparedRepo, IndexError> {
    let dir = clone_dir(clones, canonical_id)?;
    let local = canonical_id.starts_with("local/git/");
    if local {
        if let Some(parent) = dir.parent() {
            std::fs::create_dir_all(parent)?;
        }
        git::snapshot_local(Path::new(url), &dir)?;
    } else if gix::open(&dir).is_ok() {
        git::update(&dir, branch)?;
    } else {
        // Missing, or left broken by a run that was killed: clone afresh.
        if dir.exists() {
            std::fs::remove_dir_all(&dir)?;
        }
        if let Some(parent) = dir.parent() {
            std::fs::create_dir_all(parent)?;
        }
        git::clone_bare(url, branch, &dir)?;
    }
    if let Some(commit) = commit.filter(|_| !local) {
        git::pin(&dir, branch, commit)?;
    }
    let mut walked = walk::walk(&dir)?;
    let dependencies = deps::read_dependencies(&dir)?;
    // Every licence text, under `vendor/` too: read and grep serve the files beside it.
    let licence_paths: Vec<&str> = walked
        .skipped
        .iter()
        .map(|file| file.path.as_str())
        .filter(|path| walk::is_licence_path(path))
        .collect();
    let mut licence_files = read::read_texts(&dir, &walked.head_commit, &licence_paths, MAX_SKIPPED_SCAN_BYTES)?;
    // One that cannot be read cannot be placed, so its folder stays location-only.
    let read: HashSet<String> = licence_files.iter().map(|file| file.path.clone()).collect();
    let unreadable = licence_paths.iter().filter(|path| !read.contains(**path));
    licence_files.extend(unreadable.map(|path| FileBlob {
        path: (*path).to_owned(),
        blob_sha: String::new(),
        text: "not readable".to_owned(),
    }));
    let licences = TreeLicences::new(&Detector::new()?, &licence_files);
    // Before chunking, so no chunk, vector, export or answer ever holds the secret.
    let (secrets_masked, masked_files, also_scanned) = match scan {
        SecretScan::Betterleaks => {
            let skipped: Vec<&str> = walked.skipped.iter().map(|file| file.path.as_str()).collect();
            let also_scanned = read::read_texts(&dir, &walked.head_commit, &skipped, MAX_SKIPPED_SCAN_BYTES)?;
            let indexed = walked.files.len();
            walked.files.extend(also_scanned);
            let findings = secrets::scan(&walked.files)?;
            let masked_files = findings.iter().map(|finding| finding.path.clone()).collect();
            let masked = secrets::mask(&mut walked.files, &findings);
            (masked, masked_files, walked.files.split_off(indexed))
        }
        SecretScan::Skip => (0, BTreeSet::new(), Vec::new()),
    };

    let max_tokens = embedder.max_tokens();
    let mut chunks = Vec::new();
    let mut over_budget = 0;
    for (file, blob) in walked.files.iter().enumerate() {
        let head = chunk_header(canonical_id, &blob.path);
        for chunk in chunk_text(&blob.text, &head, max_tokens, |text| embedder.count_tokens(text))? {
            over_budget += usize::from(chunk.over_budget);
            chunks.push(PreparedChunk {
                file,
                start_line: u32::try_from(chunk.start_line).map_err(|_| IndexError::LineOverflow)?,
                end_line: u32::try_from(chunk.end_line).map_err(|_| IndexError::LineOverflow)?,
                text: chunk.text,
                embed_text: chunk.embed_text,
                over_budget: chunk.over_budget,
            });
        }
    }
    Ok(PreparedRepo {
        head_commit: walked.head_commit,
        head_commit_date: walked.head_commit_date,
        files: walked.files,
        skipped: walked.skipped,
        chunks,
        over_budget,
        secrets_masked,
        also_scanned,
        masked_files,
        dependencies,
        licences,
    })
}

/// The licence a file is served under.
struct FileLicence {
    class: String,
    spdx: Option<String>,
    source: String,
}

impl FileLicence {
    /// The file's own verdict; what the repo declares, as intake classed it, when nothing nearer speaks.
    fn of(blob: &FileBlob, repo: &RepoToIndex<'_>, licences: &TreeLicences) -> Self {
        if let Some(expression) = override_for(repo.licence_overrides, &blob.path) {
            let classified = classify(Some(expression));
            return Self {
                class: classified.class.as_str().to_owned(),
                spdx: classified.spdx,
                source: "override".to_owned(),
            };
        }
        let local = repo.canonical_id.starts_with("local/git/");
        let verdict = if local {
            licences.verdict_local(&blob.path, &blob.text, repo.licence_spdx)
        } else {
            licences.verdict(&blob.path, &blob.text, repo.licence_spdx)
        };
        match verdict.source {
            LicenceSource::Unknown if local => Self {
                class: "L".to_owned(),
                spdx: None,
                source: "local".to_owned(),
            },
            LicenceSource::Config | LicenceSource::Unknown => Self {
                class: match repo.licence_class {
                    "L" => "U",
                    class => class,
                }
                .to_owned(),
                spdx: repo.licence_spdx.map(str::to_owned),
                source: repo.licence_source.to_owned(),
            },
            source @ (LicenceSource::Header | LicenceSource::File) => {
                let classified = classify(verdict.expression.as_deref());
                Self {
                    class: classified.class.as_str().to_owned(),
                    spdx: classified.spdx,
                    source: source.as_str().to_owned(),
                }
            }
        }
    }
}

/// Prepares the repo and returns only the `(embed_key, embed_text)` chunks whose vectors are not yet stored in `store`.
/// Used by `corpus export-shards` so chunks already embedded on the node are skipped before GPU embedding.
#[allow(clippy::too_many_arguments)]
pub async fn export_missing_chunks(
    canonical_id: &str,
    url: &str,
    branch: &str,
    commit: Option<&str>,
    scan: SecretScan,
    clones: &Path,
    embedder: &impl TextEmbedder,
    store: &Store,
) -> Result<Vec<(String, String)>, IndexError> {
    let prepared = prepare_repo(canonical_id, url, branch, commit, scan, clones, embedder)?;
    let stored = store.vectors_by_key(canonical_id).await?;
    let mut missing = Vec::new();
    for chunk in prepared.chunks {
        let key = embed_key(embedder.profile(), &chunk.embed_text);
        if !stored.contains_key(&key) {
            missing.push((key, chunk.embed_text));
        }
    }
    Ok(missing)
}

/// Prepares the repo, then replaces its rows in the index with freshly embedded chunks.
pub async fn index_repo(
    repo: &RepoToIndex<'_>,
    clones: &Path,
    embedder: &mut impl TextEmbedder,
    store: &Store,
) -> Result<IndexReport, IndexError> {
    let empty = HashMap::new();
    index_repo_with_cache(repo, clones, embedder, store, &empty).await
}

/// Prepares the repo, reusing vectors from `store` first, then `cached_vectors` (e.g. from GPU vector shards) by
/// `embed_key`, and calling `embedder` only for chunks missing from both.
pub async fn index_repo_with_cache(
    repo: &RepoToIndex<'_>,
    clones: &Path,
    embedder: &mut impl TextEmbedder,
    store: &Store,
    cached_vectors: &HashMap<String, Vec<f32>>,
) -> Result<IndexReport, IndexError> {
    index_repo_with_lookup(repo, clones, embedder, store, |missing_keys| {
        Ok(missing_keys
            .iter()
            .filter_map(|key| cached_vectors.get(key).map(|v| (key.clone(), v.clone())))
            .collect())
    })
    .await
}

/// Prepares the repo, loading only the missing chunks' vectors from `shard_paths` (`ECVEC01\0` binary shards) before
/// falling back to `embedder` for any remaining chunks. Keeps memory proportional to one repo's chunks.
pub async fn index_repo_with_shards(
    repo: &RepoToIndex<'_>,
    clones: &Path,
    embedder: &mut impl TextEmbedder,
    store: &Store,
    shard_paths: &[PathBuf],
) -> Result<IndexReport, IndexError> {
    let profile = embedder.profile().to_owned();
    let dim = embedder.dim();
    index_repo_with_lookup(repo, clones, embedder, store, |missing_keys| {
        Ok(shards::load_vectors_from_shards(
            shard_paths,
            &profile,
            dim,
            missing_keys,
        )?)
    })
    .await
}

async fn index_repo_with_lookup<F>(
    repo: &RepoToIndex<'_>,
    clones: &Path,
    embedder: &mut impl TextEmbedder,
    store: &Store,
    load_external: F,
) -> Result<IndexReport, IndexError>
where
    F: FnOnce(&[String]) -> Result<HashMap<String, Vec<f32>>, IndexError>,
{
    let PreparedRepo {
        head_commit,
        head_commit_date,
        files,
        skipped,
        mut chunks,
        over_budget,
        secrets_masked,
        also_scanned,
        masked_files,
        dependencies,
        licences,
    } = prepare_repo(
        repo.canonical_id,
        repo.url,
        repo.branch,
        repo.commit,
        repo.scan,
        clones,
        &*embedder,
    )?;
    let texts: Vec<String> = chunks
        .iter_mut()
        .map(|chunk| std::mem::take(&mut chunk.embed_text))
        .collect();
    // Incremental indexing: only chunks whose embed text or embedding profile changed are embedded again.
    let keys: Vec<String> = texts.iter().map(|text| embed_key(embedder.profile(), text)).collect();
    let stored = store.vectors_by_key(repo.canonical_id).await?;
    let mut vectors: Vec<Option<Vec<f32>>> = keys.iter().map(|key| stored.get(key).cloned()).collect();
    let missing_from_store: Vec<String> = keys
        .iter()
        .zip(&vectors)
        .filter(|(_, slot)| slot.is_none())
        .map(|(key, _)| key.clone())
        .collect();
    if !missing_from_store.is_empty() {
        let external = load_external(&missing_from_store)?;
        if !external.is_empty() {
            for (key, slot) in keys.iter().zip(&mut vectors) {
                if slot.is_none()
                    && let Some(vec) = external.get(key)
                {
                    *slot = Some(vec.clone());
                }
            }
        }
    }
    let reused = vectors.iter().filter(|v| v.is_some()).count();
    let missing: Vec<usize> = (0..texts.len()).filter(|&i| vectors[i].is_none()).collect();
    let to_embed: Vec<String> = missing.iter().map(|&i| texts[i].clone()).collect();
    let fresh = if to_embed.is_empty() {
        Vec::new()
    } else {
        embedder.embed_documents(&to_embed)?
    };
    if fresh.len() != to_embed.len() {
        return Err(IndexError::VectorCount {
            texts: to_embed.len(),
            vectors: fresh.len(),
        });
    }
    for (i, vector) in missing.into_iter().zip(fresh) {
        vectors[i] = Some(vector);
    }
    // Every slot is filled now; a gap would shift later vectors onto the wrong chunks, so it is an error.
    let vectors: Vec<Vec<f32>> = vectors
        .into_iter()
        .collect::<Option<_>>()
        .ok_or(IndexError::VectorCount {
            texts: texts.len(),
            vectors: reused + to_embed.len(),
        })?;
    let file_licences: Vec<FileLicence> = files
        .iter()
        .map(|blob| FileLicence::of(blob, repo, &licences))
        .collect();
    // Every chunk of a file carries the file's kind: a record's later chunks hold no title, so only the file knows.
    let file_kinds: Vec<&'static str> = files
        .iter()
        .map(|blob| doc_kind::tag(doc_kind::doc_kind(&blob.path, Some(doc_kind::head(&blob.text)))))
        .collect();
    let rows: Vec<ChunkRow> = chunks
        .into_iter()
        .zip(vectors)
        .zip(texts.iter().zip(keys))
        .map(|((chunk, vector), (embed_text, embed_key))| {
            let blob = &files[chunk.file];
            let licence = &file_licences[chunk.file];
            ChunkRow {
                repo: repo.canonical_id.to_owned(),
                path: blob.path.clone(),
                start_line: chunk.start_line,
                end_line: chunk.end_line,
                commit: head_commit.clone(),
                blob_sha: blob.blob_sha.clone(),
                language: language(&blob.path).to_owned(),
                licence_class: licence.class.clone(),
                licence_spdx: licence.spdx.clone(),
                licence_source: licence.source.clone(),
                text: chunk.text,
                vector,
                terms: terms(embed_text).join(" "),
                embed_key,
                doc_kind: file_kinds[chunk.file].to_owned(),
            }
        })
        .collect();
    store.replace_repo(repo.canonical_id, &rows).await?;
    let symbols = tag_files(repo.canonical_id, &head_commit, &files)?;
    store.replace_symbols(repo.canonical_id, &symbols).await?;
    let (facts, not_parsed) = dependency_rows(repo.canonical_id, &head_commit, dependencies);
    store
        .replace_dependencies(repo.canonical_id, &facts, &not_parsed)
        .await?;
    // What read and grep may serve: the files the scan saw, and the masked text of those with a secret.
    let scanned: Vec<FileRow> = files
        .iter()
        .chain(&also_scanned)
        .map(|blob| {
            let licence = FileLicence::of(blob, repo, &licences);
            FileRow {
                repo: repo.canonical_id.to_owned(),
                commit: head_commit.clone(),
                path: blob.path.clone(),
                blob_sha: blob.blob_sha.clone(),
                masked_text: masked_files.contains(&blob.path).then(|| blob.text.clone()),
                licence_class: licence.class,
                licence_spdx: licence.spdx,
                licence_source: licence.source,
            }
        })
        .collect();
    store.replace_files(repo.canonical_id, &scanned).await?;
    let (newest_tag, upstream_error) = if repo.canonical_id.starts_with("local/git/") {
        (None, None)
    } else {
        match git::newest_tag(&clone_dir(clones, repo.canonical_id)?) {
            Ok(tag) => (tag, None),
            Err(err) => (None, Some(err.to_string())),
        }
    };
    // A typo in a reviewed override would fail open without a word.
    let unmatched_overrides = repo
        .licence_overrides
        .iter()
        .filter(|(place, _)| {
            let matches =
                |path: &str| override_for(std::slice::from_ref(&(place.clone(), String::new())), path).is_some();
            !files.iter().any(|file| matches(&file.path)) && !skipped.iter().any(|file| matches(&file.path))
        })
        .map(|(place, _)| place.clone())
        .collect();
    Ok(IndexReport {
        head_commit,
        files: files.len(),
        chunks: rows.len(),
        over_budget,
        skipped,
        secrets_masked,
        reused,
        symbols: symbols.len(),
        dependencies: facts.len(),
        not_parsed,
        unmatched_overrides,
        head_commit_date,
        newest_tag,
        upstream_error,
    })
}

/// The text `corpus_read` may serve of `path` in `repo` at `commit`: the masked text of a file the index
/// masked a secret in, else the blob of a file it scanned and found clean. A file the walk skipped was never scanned
/// and is refused, and so is every file while the index holds no record of this commit's files.
pub async fn read_scanned(
    store: &Store,
    clones: &Path,
    repo: &str,
    commit: &str,
    path: &str,
) -> Result<FileText, IndexError> {
    let dir = clone_dir(clones, repo)?;
    match store.file_row(repo, path).await? {
        Some(row) if row.commit != commit => Err(ReadError::NotRecorded.into()),
        Some(FileRow {
            masked_text: Some(text),
            blob_sha,
            ..
        }) => Ok(FileText { blob_sha, text }),
        Some(_) => Ok(read::read_file(&dir, commit, path)?),
        None => {
            // Not a walked file: give the error any read would (no such file, binary), else say why it is refused.
            read::read_file(&dir, commit, path)?;
            let recorded = store.files_commit(repo).await?;
            Err(if recorded.is_some_and(|at| at == commit) {
                ReadError::NotScanned(path.to_owned())
            } else {
                ReadError::NotRecorded
            }
            .into())
        }
    }
}

/// `corpus_grep`: lines matching `pattern` in the files of `repo` the index scanned at `commit`, searched in
/// their masked text so a pattern cannot test a secret; files never scanned are left out and counted. Refused while
/// the index holds no record of this commit's files.
#[allow(clippy::too_many_arguments)]
pub async fn grep_scanned(
    store: &Store,
    clones: &Path,
    repo: &str,
    commit: &str,
    pattern: &str,
    path_prefix: Option<&str>,
    case_insensitive: bool,
    max_matches: usize,
) -> Result<GrepReport, IndexError> {
    let dir = clone_dir(clones, repo)?;
    let rows = store.file_rows(repo).await?;
    if rows.first().is_none_or(|row| row.commit != commit) {
        return Err(GrepError::NotRecorded.into());
    }
    let scanned: grep::Scanned = rows.into_iter().map(|row| (row.path, row.masked_text)).collect();
    Ok(grep::grep(
        &dir,
        commit,
        pattern,
        path_prefix,
        case_insensitive,
        max_matches,
        &scanned,
    )?)
}

/// What the index knows about one package: the facts that name it, at the version asked, and the dependency
/// files of the ecosystems asked that were not parsed, where it may hide.
#[derive(Debug)]
pub struct PackageFacts {
    /// Ordered by repo, path and line.
    pub facts: Vec<DependencyRow>,
    /// Ordered by repo and path.
    pub not_parsed: Vec<NotParsedRow>,
}

/// The package check and the `uses` filter: the facts and receipts for `query`, optionally only from `repos`.
pub async fn package_facts(
    store: &Store,
    query: &PackageQuery,
    repos: Option<&[String]>,
) -> Result<PackageFacts, StoreError> {
    let names: Vec<(String, String)> = query
        .names()
        .into_iter()
        .map(|(ecosystem, name)| (ecosystem.as_str().to_owned(), name))
        .collect();
    let mut facts = store.facts_named(&names, repos).await?;
    facts.retain(|fact| query.matches_version(fact.version.as_deref()));
    let asked = query.ecosystems();
    let mut not_parsed = store.not_parsed(repos).await?;
    not_parsed.retain(|row| deps::file_ecosystem(&row.path).is_some_and(|ecosystem| asked.contains(&ecosystem)));
    Ok(PackageFacts { facts, not_parsed })
}

/// References `usage` reads per dependent repo before its import check: a name like `get` has hundreds in one repo.
const USAGE_REFERENCES_PER_REPO: usize = 500;
/// Call sites `usage` keeps per repo, so the first repos cannot fill the answer.
const USAGE_SITES_PER_REPO: usize = 10;
/// The context of a call site: from two lines before the call to two after the line that shows its error path, at
/// most this many lines.
const USAGE_CONTEXT_LINES: u32 = 20;

/// One call site of an API in a repo that depends on its package.
#[derive(Debug, Clone, PartialEq)]
pub struct CallSite {
    pub repo: String,
    pub commit: String,
    pub path: String,
    pub language: String,
    /// The line of the called name, 1-based.
    pub line: u32,
    /// Through the module or a name imported from it, or on another object.
    pub reach: Reach,
    pub error_path: ErrorPath,
    /// The line that shows the error path: the handler, the `?`, the check; the call's own line when unhandled.
    pub error_line: u32,
    /// The first line of `context`.
    pub context_start: u32,
    /// The lines around the call as the index holds them, masked where it masked a secret; None when the
    /// walk skipped the file, so it was never scanned.
    pub context: Option<String>,
    /// The repo's versions of the package, as its lockfiles and manifests give them, in sorted order.
    pub versions: Vec<String>,
}

/// What `usage` found for one API of one package.
#[derive(Debug)]
pub struct Usage {
    /// Ordered by repo, path and line; at most `USAGE_SITES_PER_REPO` from one repo.
    pub call_sites: Vec<CallSite>,
    /// Repos that depend on the package at the asked version (their own packages left out).
    pub dependents: usize,
    /// Dependents read to the end with no call site of the API in a file that imports the package.
    pub dependents_without_calls: Vec<String>,
    /// Dependents not read to the end, with no call site found: the answer filled up first, the repo has more
    /// references to the name than `USAGE_REFERENCES_PER_REPO`, or a file with one could not be read. They may well
    /// call it.
    pub dependents_unread: Vec<String>,
    /// Files with references that could not be read as text at the indexed commit, or parsed.
    pub files_unread: usize,
    /// The dependency files of the package's ecosystems that were not parsed.
    pub not_parsed: Vec<NotParsedRow>,
}

/// `corpus_usage`: the call sites of `api` in the repos that depend on the package in `query` at the asked
/// version, each in a file that imports the package (by `module`, or the name `module_of` gives) in that file's own
/// ecosystem, with how it reaches the package, its error path and the repo's versions. References match by name (the
/// symbol index), so the import check and the reach are what tie a call to the package: a bare name the file does not
/// import from it is dropped. In Go an import belongs to the longest module path the repo requires. Each dependent is
/// read on its own, at most `USAGE_SITES_PER_REPO` call sites from it, at most `limit` in all.
pub async fn usage(
    store: &Store,
    clones: &Path,
    query: &PackageQuery,
    api: &str,
    module: Option<&str>,
    repos: Option<&[String]>,
    limit: usize,
) -> Result<Usage, IndexError> {
    let PackageFacts { facts, not_parsed } = package_facts(store, query, repos).await?;
    // Each dependent with its versions, and per ecosystem the names its files import the package by.
    type Modules = BTreeMap<Ecosystem, BTreeSet<String>>;
    let mut dependents: BTreeMap<String, (BTreeSet<String>, Modules)> = BTreeMap::new();
    for fact in facts.iter().filter(|fact| fact.source_kind != "local") {
        let Some(ecosystem) = Ecosystem::from_name(&fact.ecosystem) else {
            continue;
        };
        let (versions, modules) = dependents.entry(fact.repo.clone()).or_default();
        versions.extend(fact.version.clone());
        let name = module.map_or_else(|| module_of(ecosystem, &fact.name), str::to_owned);
        modules.entry(ecosystem).or_default().insert(name);
    }
    // The references of every dependent in one read: looked up one repo at a time, the name's whole list was walked
    // again for each.
    let asked: Vec<String> = dependents.keys().cloned().collect();
    let mut references_of = store.references_by_repo(api, &asked, USAGE_REFERENCES_PER_REPO).await?;
    let mut call_sites = Vec::new();
    let (mut without_calls, mut unread, mut files_unread) = (Vec::new(), Vec::new(), 0);
    for (repo, (versions, modules)) in &dependents {
        if call_sites.len() >= limit {
            unread.push(repo.clone());
            continue;
        }
        let references = references_of.remove(repo).unwrap_or_default();
        // No call site means none only when every reference was read, and every file that holds one.
        let mut read_all = references.len() < USAGE_REFERENCES_PER_REPO;
        let mut by_file: BTreeMap<(String, String), Vec<u32>> = BTreeMap::new();
        for reference in references {
            by_file
                .entry((reference.commit, reference.path))
                .or_default()
                .push(reference.name_line);
        }
        // The Go modules the repo requires, the longest of which holds each import path.
        let go_modules: BTreeSet<String> = if modules.contains_key(&Ecosystem::Go) && !by_file.is_empty() {
            let (facts, _) = store.dependencies_of(repo).await?;
            facts
                .into_iter()
                .filter(|fact| fact.ecosystem == Ecosystem::Go.as_str())
                .map(|fact| fact.name)
                .collect()
        } else {
            BTreeSet::new()
        };
        let clone = clone_dir(clones, repo)?;
        let mut found_here = 0;
        'files: for ((commit, path), lines) in by_file {
            let language = language(&path);
            let Some(ecosystem) = ecosystem_for(language) else {
                continue;
            };
            let Some(names) = modules.get(&ecosystem) else {
                continue;
            };
            let file = read::read_file(&clone, &commit, &path).ok();
            let Some(source) = file.as_ref().and_then(|file| SourceFile::parse(language, &file.text)) else {
                files_unread += 1;
                read_all = false;
                continue;
            };
            let owners = import_owners(ecosystem, &source, &go_modules);
            let matches = |imported: &str| owners.get(imported).is_some_and(|owner| names.contains(owner));
            let Some(named) = names.iter().find(|name| owners.values().any(|owner| owner == *name)) else {
                continue;
            };
            let bindings = source.bindings(named, &matches);
            for line in lines {
                if found_here >= USAGE_SITES_PER_REPO || call_sites.len() >= limit {
                    break 'files;
                }
                let Some(reach) = source.reach(line, api, &bindings) else {
                    continue;
                };
                let Some((error_path, error_line)) = source.error_path(line, api) else {
                    continue;
                };
                // The raw blob tells the syntax apart; what is shown comes from the masked chunks, never from it.
                let first = line.min(error_line).saturating_sub(2).max(1);
                let last = line
                    .max(error_line)
                    .saturating_add(2)
                    .min(first.saturating_add(USAGE_CONTEXT_LINES - 1));
                let context = store.file_lines(repo, &path, first, last).await?;
                found_here += 1;
                call_sites.push(CallSite {
                    repo: repo.clone(),
                    commit: commit.clone(),
                    path: path.clone(),
                    language: language.to_owned(),
                    line,
                    reach,
                    error_path,
                    error_line,
                    context_start: context.as_ref().map_or(first, |(start, _)| *start),
                    context: context.map(|(_, text)| text),
                    versions: versions.iter().cloned().collect(),
                });
            }
        }
        if found_here == 0 {
            if read_all {
                without_calls.push(repo.clone());
            } else {
                unread.push(repo.clone());
            }
        }
    }
    Ok(Usage {
        call_sites,
        dependents: dependents.len(),
        dependents_without_calls: without_calls,
        dependents_unread: unread,
        files_unread,
        not_parsed,
    })
}

/// The package each import of `source` belongs to, in the form `module_of` gives: in Go the longest of `go_modules`
/// (the repo's requirements, as the facts name them) that holds the import path, in any case; elsewhere the import
/// itself. A Go import no requirement holds (the standard library, the repo's own packages) belongs to none.
fn import_owners(
    ecosystem: Ecosystem,
    source: &SourceFile<'_>,
    go_modules: &BTreeSet<String>,
) -> BTreeMap<String, String> {
    source
        .imported_modules()
        .into_iter()
        .filter_map(|import| {
            let owner = if ecosystem == Ecosystem::Go {
                package_names(ecosystem, &import)
                    .into_iter()
                    .find(|name| go_modules.contains(name))?
            } else {
                import.clone()
            };
            Some((import, owner))
        })
        .collect()
}

/// A package a file imports, as the dependency file nearest to it gives it (each hit carries the packages and
/// versions its repo uses).
#[derive(Debug, Clone, PartialEq)]
pub struct HitPackage {
    pub ecosystem: String,
    pub name: String,
    /// Every version that dependency file gives the package, sorted: a lockfile can hold nested copies.
    pub versions: Vec<String>,
    /// The constraint, when that file is a manifest that gives one.
    pub constraint: Option<String>,
    /// The dependency file, and the line of its first entry for the package.
    pub path: String,
    pub line: u32,
}

/// The packages the file at `path` of `repo` imports at `commit`, each from the dependency file nearest to it: the one
/// in the deepest folder above the file, else the first in path order. The repo's own packages (a `local` source) and
/// imports no dependency file names (the standard library, the repo's own modules) are left out, and so is everything
/// when the file cannot be read or its language has no rules.
pub async fn hit_packages(
    store: &Store,
    clones: &Path,
    repo: &str,
    commit: &str,
    path: &str,
) -> Result<Vec<HitPackage>, IndexError> {
    let language = language(path);
    let Some(ecosystem) = ecosystem_for(language) else {
        return Ok(Vec::new());
    };
    let Ok(file) = read::read_file(&clone_dir(clones, repo)?, commit, path) else {
        return Ok(Vec::new());
    };
    let Some(source) = SourceFile::parse(language, &file.text) else {
        return Ok(Vec::new());
    };
    // Each import with the package names it may belong to, longest first (a Go import path under its module path).
    let candidates: Vec<Vec<String>> = source
        .imported_modules()
        .iter()
        .map(|module| package_names(ecosystem, module))
        .collect();
    let names: Vec<(String, String)> = candidates
        .iter()
        .flatten()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .map(|name| (ecosystem.as_str().to_owned(), name.clone()))
        .collect();
    if names.is_empty() {
        return Ok(Vec::new());
    }
    let mut facts = store.facts_named(&names, Some(&[repo.to_owned()])).await?;
    let known: BTreeSet<String> = facts.iter().map(|fact| fact.name.clone()).collect();
    let wanted: BTreeSet<String> = candidates
        .iter()
        .filter_map(|names| names.iter().find(|name| known.contains(*name)).cloned())
        .collect();
    facts.retain(|fact| wanted.contains(&fact.name));
    let folder = path.rsplit_once('/').map_or("", |(folder, _)| folder);
    // How deep the dependency file's folder sits above the hit; None when it is not above it.
    let above = |dependency_file: &str| {
        let dir = dependency_file.rsplit_once('/').map_or("", |(dir, _)| dir);
        let contains = dir.is_empty() || folder == dir || folder.starts_with(&format!("{dir}/"));
        contains.then(|| if dir.is_empty() { 0 } else { dir.split('/').count() })
    };
    let mut nearest: BTreeMap<(String, String), String> = BTreeMap::new();
    for fact in facts.iter().filter(|fact| fact.source_kind != "local") {
        let key = (fact.ecosystem.clone(), fact.name.clone());
        let closer = nearest
            .get(&key)
            .is_none_or(|current| above(&fact.path).map(|d| d + 1) > above(current).map(|d| d + 1));
        if closer {
            nearest.insert(key, fact.path.clone());
        }
    }
    Ok(nearest
        .into_iter()
        .filter_map(|((ecosystem, name), dependency_file)| {
            let entries: Vec<&DependencyRow> = facts
                .iter()
                .filter(|fact| fact.ecosystem == ecosystem && fact.name == name && fact.path == dependency_file)
                .collect();
            let first = entries.first()?;
            let versions: BTreeSet<String> = entries.iter().filter_map(|fact| fact.version.clone()).collect();
            Some(HitPackage {
                ecosystem,
                name,
                versions: versions.into_iter().collect(),
                constraint: first.constraint.clone(),
                path: dependency_file,
                line: first.line,
            })
        })
        .collect())
}

/// The rows the index keeps of what the dependency files gave: one per fact, and one per file not parsed.
fn dependency_rows(repo: &str, commit: &str, parsed: Vec<Parsed>) -> (Vec<DependencyRow>, Vec<NotParsedRow>) {
    let mut facts = Vec::new();
    let mut not_parsed = Vec::new();
    for outcome in parsed {
        match outcome {
            Parsed::Facts(found) => facts.extend(found.into_iter().map(|fact| {
                let (source_kind, source_url, source_rev) = fact.source.parts();
                DependencyRow {
                    repo: repo.to_owned(),
                    commit: commit.to_owned(),
                    ecosystem: fact.ecosystem.as_str().to_owned(),
                    source_kind: source_kind.to_owned(),
                    source_url: source_url.to_owned(),
                    source_rev: source_rev.map(str::to_owned),
                    scope: fact.scope.map(|scope| scope.as_str().to_owned()),
                    path: fact.path,
                    line: fact.line,
                    name: fact.name,
                    written: fact.written,
                    version: fact.version,
                    constraint: fact.constraint,
                    marker: fact.marker,
                }
            })),
            Parsed::NotParsed { path, reason } => not_parsed.push(NotParsedRow {
                repo: repo.to_owned(),
                commit: commit.to_owned(),
                path,
                reason,
            }),
        }
    }
    (facts, not_parsed)
}

/// The definitions and references in `files`, from the masked text the chunks were cut from.
fn tag_files(repo: &str, commit: &str, files: &[FileBlob]) -> Result<Vec<SymbolRow>, IndexError> {
    let mut tagger = Tagger::new();
    let mut rows = Vec::new();
    for file in files {
        let language = language(&file.path);
        let Some(found) = tagger.symbols(language, &file.text)? else {
            continue;
        };
        rows.extend(found.symbols.into_iter().map(|symbol| SymbolRow {
            repo: repo.to_owned(),
            path: file.path.clone(),
            commit: commit.to_owned(),
            blob_sha: file.blob_sha.clone(),
            language: language.to_owned(),
            name: symbol.name,
            kind: symbol.kind,
            is_definition: symbol.is_definition,
            name_line: symbol.name_line,
            start_line: symbol.start_line,
            end_line: symbol.end_line,
            doc: symbol.doc,
        }));
    }
    Ok(rows)
}

/// The key a chunk's vector is stored and reused under: the SHA-256 of the embedding profile and the embed text.
pub fn embed_key(profile: &str, embed_text: &str) -> String {
    let digest = Sha256::new()
        .chain_update(profile.as_bytes())
        .chain_update([0])
        .chain_update(embed_text.as_bytes())
        .finalize();
    digest.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// A chunk's header: the repo without its host, the path and the language.
pub(crate) fn chunk_header(canonical_id: &str, path: &str) -> String {
    header(canonical_id.strip_prefix("github.com/").unwrap_or(canonical_id), path)
}

/// One search result: the chunk with its fused score, its rank in each list (1 is first), and the query terms that
/// the chunk's header or lines contain, in query order. The three say why the chunk matched.
#[derive(Debug, Clone, PartialEq)]
pub struct SearchHit {
    pub hit: StoredHit,
    pub dense_rank: Option<u32>,
    pub keyword_rank: Option<u32>,
    pub matched_terms: Vec<String>,
    /// The chunk's cosine similarity to the query, when the dense list had it.
    pub similarity: Option<f32>,
}

/// The `k` best chunks for `query`, optionally only from `repos` and only of one `kind` of document: the dense
/// and full-text lists, fused. Without a kind nothing here reads the tags, so the answer is what it was before
/// they existed.
pub async fn search(
    query: &str,
    k: usize,
    repos: Option<&[String]>,
    kind: Option<DocKind>,
    embedder: &mut impl TextEmbedder,
    store: &Store,
) -> Result<Vec<SearchHit>, IndexError> {
    let vector = embedder.embed_query(query)?;
    search_by_vector(query, &vector, k, repos, kind, store).await
}

/// `search` for threads that share one embedder behind a lock: `embedder` is the lock's guard, and it is dropped as
/// soon as the query is embedded, before the lists are read. Reading them takes most of a search's time on a large
/// index, and other searches run in it. `None` when no model is loaded.
pub async fn search_releasing<E: TextEmbedder>(
    query: &str,
    k: usize,
    repos: Option<&[String]>,
    kind: Option<DocKind>,
    embedder: impl DerefMut<Target = Option<E>>,
    store: &Store,
) -> Result<Option<Vec<SearchHit>>, IndexError> {
    let Some(vector) = embed_releasing(query, embedder)? else {
        return Ok(None);
    };
    search_by_vector(query, &vector, k, repos, kind, store).await.map(Some)
}

/// The vector of `query`, from the model behind the lock `embedder` guards; None when no model is loaded. The guard
/// is taken by value so it is dropped here: a guard held as a local of an async function lives to its end.
fn embed_releasing<E: TextEmbedder>(
    query: &str,
    mut embedder: impl DerefMut<Target = Option<E>>,
) -> Result<Option<Vec<f32>>, IndexError> {
    embedder
        .as_mut()
        .map(|model| model.embed_query(query))
        .transpose()
        .map_err(IndexError::from)
}

/// The lists of `search` for a query already embedded as `vector`, fused: no embedder is needed here.
async fn search_by_vector(
    query: &str,
    vector: &[f32],
    k: usize,
    repos: Option<&[String]>,
    kind: Option<DocKind>,
    store: &Store,
) -> Result<Vec<SearchHit>, IndexError> {
    let plan = KindPlan::of(kind, repos, store).await?;
    let (depth, query_terms) = retrieve_terms(query, k);
    let (dense, full_text) = tokio::try_join!(
        store.nearest_without_text(vector, depth, repos, plan.pushed()),
        store.matching_without_text(&query_terms, depth, repos, plan.pushed()),
    )?;
    let mut row_ids = HashMap::with_capacity(dense.len() + full_text.len());
    let dense = take_row_ids(dense, &mut row_ids);
    let full_text = take_row_ids(full_text, &mut row_ids);
    let mut fused = fusion::fuse(dense, full_text, depth, DENSE_WEIGHT, plan.fused_limit(k));
    plan.keep_kind(&mut fused);
    fused.truncate(k);
    if !fused.is_empty() {
        let ids: Vec<u64> = fused
            .iter()
            .filter_map(|c| row_ids.get(&hit_key(&c.hit)).copied())
            .collect();
        let mut texts = store.chunk_texts(&ids).await?;
        for chunk in &mut fused {
            if let Some(text) = row_ids
                .get(&hit_key(&chunk.hit))
                .and_then(|id| texts.remove(id))
            {
                chunk.hit.text = text;
            }
        }
    }
    Ok(search_hits(fused, &query_terms))
}

fn hit_key(hit: &StoredHit) -> (String, String, u32, u32) {
    (hit.repo.clone(), hit.path.clone(), hit.start_line, hit.end_line)
}

fn take_row_ids(
    items: Vec<(u64, StoredHit)>,
    row_ids: &mut HashMap<(String, String, u32, u32), u64>,
) -> Vec<StoredHit> {
    items
        .into_iter()
        .map(|(id, hit)| {
            row_ids.insert(hit_key(&hit), id);
            hit
        })
        .collect()
}

/// Every chunk of the dense and full-text lists, fused and uncut, best first: what `search` chooses its `k` from. A
/// measurement aid for ranking work: it shows how far down the fused order a chunk sits, which the limit of 100
/// chunks on `search` hides. It is not a tool and the server never calls it.
pub async fn candidates(
    query: &str,
    repos: Option<&[String]>,
    embedder: &mut impl TextEmbedder,
    store: &Store,
) -> Result<Vec<SearchHit>, IndexError> {
    let vector = embedder.embed_query(query)?;
    candidates_by_vector(query, &vector, repos, store).await
}

/// `candidates` for threads that share one embedder behind a lock, given back once the query is embedded, as
/// `search_releasing` does. `None` when no model is loaded.
pub async fn candidates_releasing<E: TextEmbedder>(
    query: &str,
    repos: Option<&[String]>,
    embedder: impl DerefMut<Target = Option<E>>,
    store: &Store,
) -> Result<Option<Vec<SearchHit>>, IndexError> {
    let Some(vector) = embed_releasing(query, embedder)? else {
        return Ok(None);
    };
    candidates_by_vector(query, &vector, repos, store).await.map(Some)
}

/// The lists of `candidates` for a query already embedded as `vector`, fused and uncut.
async fn candidates_by_vector(
    query: &str,
    vector: &[f32],
    repos: Option<&[String]>,
    store: &Store,
) -> Result<Vec<SearchHit>, IndexError> {
    let lists = retrieve(query, vector, DEPTH, repos, &KindPlan::Any, store).await?;
    let fused = fusion::fuse(lists.dense, lists.full_text, lists.depth, DENSE_WEIGHT, usize::MAX);
    Ok(search_hits(fused, &lists.query_terms))
}

/// Deep search: `search` with a cross-encoder on top. It scores the top of each list and its score joins the
/// fused one, as `bakeoff/tune.py` measured (nDCG@10 +0.009 to +0.039). Seconds per query on a CPU, so it is opt-in.
/// It takes the query's vector rather than the embedder, so plain searches need not wait for the reranker.
pub async fn deep_search(
    query: &str,
    vector: &[f32],
    k: usize,
    repos: Option<&[String]>,
    kind: Option<DocKind>,
    reranker: &mut impl TextReranker,
    store: &Store,
) -> Result<Vec<SearchHit>, IndexError> {
    let plan = KindPlan::of(kind, repos, store).await?;
    let lists = retrieve(query, vector, k, repos, &plan, store).await?;
    let mut fused = fusion::fuse(lists.dense, lists.full_text, lists.depth, DEEP_DENSE_WEIGHT, usize::MAX);
    plan.keep_kind(&mut fused);
    let texts: Vec<String> = fused
        .iter()
        .filter(|chunk| chunk.reranked())
        .map(|chunk| embed(&chunk_header(&chunk.hit.repo, &chunk.hit.path), &chunk.hit.text))
        .collect();
    let scores = reranker.score(query, &texts)?;
    Ok(search_hits(fusion::add_reranker(fused, &scores, k), &lists.query_terms))
}

/// The dense and full-text lists for a query.
struct Lists {
    dense: Vec<StoredHit>,
    full_text: Vec<StoredHit>,
    depth: usize,
    query_terms: Vec<String>,
}

/// How a search is limited to a kind of document.
enum KindPlan {
    /// Not limited.
    Any,
    /// Every chunk in scope has a tag, so the store filters on it before it cuts either list.
    Tagged(DocKind),
    /// Some chunk in scope was written before tags existed. The lists come as they always did and keep their chunks
    /// whose path says the kind, so a search that finds none says only that the top of the lists holds none.
    ByPath(DocKind),
}

impl KindPlan {
    async fn of(kind: Option<DocKind>, repos: Option<&[String]>, store: &Store) -> Result<Self, IndexError> {
        let Some(kind) = kind else {
            return Ok(Self::Any);
        };
        Ok(if store.tags_complete(repos).await? {
            Self::Tagged(kind)
        } else {
            Self::ByPath(kind)
        })
    }

    /// The kind the store is asked to filter on.
    fn pushed(&self) -> Option<DocKind> {
        match self {
            Self::Tagged(kind) => Some(*kind),
            Self::Any | Self::ByPath(_) => None,
        }
    }

    /// How many fused chunks to keep for `k` answers: all of them while the kind is judged after fusion.
    fn fused_limit(&self, k: usize) -> usize {
        match self {
            Self::ByPath(_) => usize::MAX,
            Self::Any | Self::Tagged(_) => k,
        }
    }

    fn keep_kind(&self, fused: &mut Vec<Fused>) {
        if let Self::ByPath(kind) = self {
            fused.retain(|chunk| doc_kind::doc_kind(&chunk.hit.path, None) == Some(*kind));
        }
    }
}

fn retrieve_terms(query: &str, k: usize) -> (usize, Vec<String>) {
    let depth = DEPTH.max(k);
    let mut seen = HashSet::new();
    let query_terms: Vec<String> = terms(query).into_iter().filter(|t| seen.insert(t.clone())).collect();
    (depth, query_terms)
}

async fn retrieve(
    query: &str,
    vector: &[f32],
    k: usize,
    repos: Option<&[String]>,
    plan: &KindPlan,
    store: &Store,
) -> Result<Lists, IndexError> {
    let (depth, query_terms) = retrieve_terms(query, k);
    let (dense, full_text) = tokio::try_join!(
        store.nearest(vector, depth, repos, plan.pushed()),
        store.matching(&query_terms, depth, repos, plan.pushed()),
    )?;
    Ok(Lists {
        dense,
        full_text,
        depth,
        query_terms,
    })
}

fn search_hits(fused: Vec<Fused>, query_terms: &[String]) -> Vec<SearchHit> {
    fused
        .into_iter()
        .map(
            |Fused {
                 hit,
                 dense_rank,
                 keyword_rank,
                 similarity,
             }| {
                let own: HashSet<String> = terms(&embed(&chunk_header(&hit.repo, &hit.path), &hit.text))
                    .into_iter()
                    .collect();
                let matched_terms = query_terms.iter().filter(|t| own.contains(*t)).cloned().collect();
                SearchHit {
                    hit,
                    dense_rank,
                    keyword_rank,
                    matched_terms,
                    similarity,
                }
            },
        )
        .collect()
}

//! The chunk index: one LanceDB table, written only by `corpus index`, with a vector per chunk for the dense list and
//! a full-text index on its terms for the BM25 list.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fmt;
use std::sync::Arc;
use std::time::Duration;

use arrow_array::{
    Array, BooleanArray, FixedSizeListArray, Float32Array, RecordBatch, StringArray, UInt32Array, UInt64Array,
};
use arrow_schema::{ArrowError, DataType, Field, Schema, SchemaRef};
use futures::TryStreamExt;
use lancedb::database::CreateTableMode;
use lancedb::index::Index;
use lancedb::index::scalar::{BTreeIndexBuilder, BitmapIndexBuilder, FtsIndexBuilder, FullTextSearchQuery};
use lancedb::index::vector::IvfPqIndexBuilder;
use lancedb::query::{ExecutableQuery, QueryBase, Select};
use lancedb::table::{AddDataMode, NewColumnTransform, OptimizeAction, OptimizeOptions};
use lancedb::{Connection, DistanceType, Table};

use crate::doc_kind::DocKind;

pub const TABLE: &str = "chunks";
/// Definitions and references from the tags queries, replaced per repo together with the chunks.
pub const SYMBOLS: &str = "symbols";
/// Dependency facts from lockfiles and manifests, replaced per repo together with the chunks.
pub const DEPENDENCIES: &str = "dependencies";
/// The dependency files of a repo that gave no facts, each with the reason.
pub const NOT_PARSED: &str = "dependencies_not_parsed";
/// The files the walk read, and so the secret scan saw: all that `corpus_read` and `corpus_grep` may serve.
/// Replaced per repo together with the chunks.
pub const FILES: &str = "files";
/// The chunk's search terms (`terms::terms` of its embed text), joined by spaces.
const TERMS: &str = "terms";
/// The SHA-256 of the embedding profile and the embed text: the vector is reused while it is unchanged.
const EMBED_KEY: &str = "embed_key";
/// What the chunk's file is: `decision`, `changelog`, `agent-instructions` or `plain`, as `doc_kind::tag` writes it.
/// The empty tag marks a row written before tags existed.
const DOC_KIND: &str = "doc_kind";
/// The embedding column, the one the vector index is on.
const VECTOR: &str = "vector";

const RESULT_COLUMNS: [&str; 11] = [
    "repo",
    "path",
    "start_line",
    "end_line",
    "commit",
    "blob_sha",
    "language",
    "licence_class",
    "licence_spdx",
    "licence_source",
    "text",
];

#[derive(Debug, Clone, PartialEq)]
pub struct ChunkRow {
    /// Canonical repo id, such as `github.com/pallets/itsdangerous`.
    pub repo: String,
    pub path: String,
    pub start_line: u32,
    pub end_line: u32,
    pub commit: String,
    pub blob_sha: String,
    pub language: String,
    pub licence_class: String,
    pub licence_spdx: Option<String>,
    pub licence_source: String,
    /// The raw lines. Stored for every class; the serving layer decides what may be shown.
    pub text: String,
    pub vector: Vec<f32>,
    /// The search terms of the chunk's embed text (header and lines), joined by spaces.
    pub terms: String,
    /// The SHA-256 of the embedding profile and the embed text, in hex.
    pub embed_key: String,
    /// The kind of the chunk's file, as `doc_kind::tag` names it.
    pub doc_kind: String,
}

/// A stored chunk with its embed key: enough to work the key out again and so prove which embedding made the vector.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChunkSample {
    pub repo: String,
    pub path: String,
    pub text: String,
    pub embed_key: String,
}

/// One tag of the symbol index: where a name is defined or referenced, with 1-based lines.
#[derive(Debug, Clone, PartialEq)]
pub struct SymbolRow {
    pub repo: String,
    pub path: String,
    pub commit: String,
    pub blob_sha: String,
    pub language: String,
    pub name: String,
    /// The tags query's syntax type: function, method, class, interface, module, call, ...
    pub kind: String,
    pub is_definition: bool,
    pub name_line: u32,
    pub start_line: u32,
    pub end_line: u32,
    /// The first line of the doc comment, where the language's query attaches one.
    pub doc: Option<String>,
}

/// Where a reference to a name sits: the part of a `SymbolRow` that `usage` reads.
#[derive(Debug, Clone, PartialEq)]
pub struct NameReference {
    pub commit: String,
    pub path: String,
    pub name_line: u32,
}

/// One dependency fact: a package a lockfile or manifest of the repo names, with the file and line.
#[derive(Debug, Clone, PartialEq)]
pub struct DependencyRow {
    pub repo: String,
    pub commit: String,
    pub path: String,
    pub line: u32,
    /// `cargo`, `npm`, `pypi` or `golang`.
    pub ecosystem: String,
    /// The name in the ecosystem's normal form, for matching.
    pub name: String,
    /// The name as the file writes it.
    pub written: String,
    pub version: Option<String>,
    pub constraint: Option<String>,
    pub marker: Option<String>,
    /// `registry`, `git`, `local` or `other`.
    pub source_kind: String,
    /// The registry's index URL (empty for the project's default), the git URL, or another source as written; empty
    /// for a local package.
    pub source_url: String,
    /// The git commit, when the file records it.
    pub source_rev: Option<String>,
    /// `prod`, `dev`, `optional`, `dev_optional` or `peer`, when the file records it.
    pub scope: Option<String>,
}

/// A file the walk read at `commit`, and so the secret scan saw when it ran.
#[derive(Debug, Clone, PartialEq)]
pub struct FileRow {
    pub repo: String,
    pub commit: String,
    pub path: String,
    pub blob_sha: String,
    /// The text with its secrets masked, when the scan found one; None when it found none, so the blob is the text.
    /// Never a secret itself.
    pub masked_text: Option<String>,
    /// The file's own licence verdict, as the chunks carry it.
    pub licence_class: String,
    pub licence_spdx: Option<String>,
    pub licence_source: String,
}

/// A file's licence class, SPDX expression and where the verdict came from.
pub type FileLicenceRow = (String, Option<String>, String);

/// Bytes of decoded `masked_text` one take of `file_rows` aims at. On a repo whose one masked text Lance repeats over
/// every row, 16 to 32 rows of a 0.76 to 1.2 MB text read fastest (pylance 13.0.0, 13 Dec); eight reads at once hold
/// under 0.2 GiB of it.
const MASKED_TEXT_BUDGET: usize = 24 << 20;
/// Rows of the first take, before its cost per row is known: 8 of the largest file the walk keeps (2 MB) is 16 MB.
const MASKED_TEXT_FIRST_ROWS: usize = 8;
/// Rows of one take at most. The size of the next take comes from the last one, but a page Lance repeats can start
/// after it, so this bounds the worst take: 128 of the largest file the walk keeps (2 MB) is 256 MB. A repo of 65,000
/// files without a repeated text takes 1.2 s at 128 against 0.2 s in one take (pylance 13.0.0).
const MASKED_TEXT_MAX_ROWS: usize = 128;
/// Lance's row id column, asked for with `with_row_id`.
const ROW_ID: &str = "_rowid";

/// A dependency file of the repo that gave no facts, and why: a receipt instead of a guess.
#[derive(Debug, Clone, PartialEq)]
pub struct NotParsedRow {
    pub repo: String,
    pub commit: String,
    pub path: String,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct StoredHit {
    pub repo: String,
    pub path: String,
    pub start_line: u32,
    pub end_line: u32,
    pub commit: String,
    pub blob_sha: String,
    pub language: String,
    pub licence_class: String,
    pub licence_spdx: Option<String>,
    pub licence_source: String,
    pub text: String,
    /// From `Store::nearest`, the cosine similarity; from `Store::matching`, the BM25 score; after
    /// `fusion::fuse`, the fused score.
    pub score: f32,
}

#[derive(Debug)]
pub enum StoreError {
    Lance(lancedb::Error),
    Arrow(ArrowError),
    /// A repo id that is not a plain canonical id; it never reaches a filter expression.
    InvalidRepo(String),
    Dimension {
        expected: usize,
        got: usize,
    },
    /// A vector with NaN or infinite values; LanceDB rejects them.
    NonFinite,
    /// A result batch without an expected column.
    MissingColumn(&'static str),
    /// A table that changed between two reads of one call, which read the same version.
    Changed(&'static str),
    /// An `ENGINEERING_CORPUS_ANN_*` setting that is not a number in its range.
    InvalidSetting {
        name: &'static str,
        value: String,
    },
}

impl fmt::Display for StoreError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Lance(err) => write!(f, "index: {err}"),
            Self::Arrow(err) => write!(f, "index batch: {err}"),
            Self::InvalidRepo(repo) => write!(f, "invalid repo id: {repo:?}"),
            Self::Dimension { expected, got } => write!(f, "vector has {got} dimensions, the index expects {expected}"),
            Self::NonFinite => write!(f, "vector has NaN or infinite values"),
            Self::MissingColumn(name) => write!(f, "index result has no {name} column"),
            Self::Changed(name) => write!(f, "the {name} table changed while it was read"),
            Self::InvalidSetting { name, value } => write!(f, "{name}={value:?} is not a whole number in its range"),
        }
    }
}

impl std::error::Error for StoreError {}

impl From<lancedb::Error> for StoreError {
    fn from(err: lancedb::Error) -> Self {
        Self::Lance(err)
    }
}

impl From<ArrowError> for StoreError {
    fn from(err: ArrowError) -> Self {
        Self::Arrow(err)
    }
}

/// Canonical repo ids: lower-case `host/owner/name` built from letters, digits, `.`, `_`, `-` and `/`.
pub fn validate_repo_id(repo: &str) -> Result<(), StoreError> {
    let plain = |c: char| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, '.' | '_' | '-' | '/');
    let segments: Vec<&str> = repo.split('/').collect();
    let safe = repo.chars().all(plain)
        && segments.len() == 3
        && segments.iter().all(|s| !s.is_empty() && *s != "." && *s != "..");
    if safe {
        Ok(())
    } else {
        Err(StoreError::InvalidRepo(repo.to_owned()))
    }
}

/// A SQL string literal; ids are validated first, and quotes are doubled as a second guard.
fn sql_literal(value: &str) -> String {
    format!("'{}'", value.replace('\'', "''"))
}

const MAX_PRUNE_AGE: Duration = Duration::from_secs(100 * 365 * 24 * 3600);

/// What `Store::prune_old_versions` removed: table versions, and the bytes of the files only they used.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Pruned {
    pub versions: u64,
    pub bytes: u64,
}

/// Where the approximate nearest-neighbour index starts and how hard a query searches it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AnnSettings {
    /// Minimum size for building a vector index and using it in an unfiltered query.
    pub threshold: usize,
    /// Minimum scope size for using ANN with a repo or kind filter. The table threshold still applies.
    pub filtered_threshold: usize,
    /// How many IVF partitions each query reads.
    pub nprobes: usize,
    /// The index ranks by compressed vectors; the best `limit * refine_factor` of them are re-ranked by their true
    /// distance.
    pub refine_factor: u32,
}

/// The smallest threshold: product quantisation trains 256 centroids per sub-vector and needs that many rows.
const MIN_ANN_THRESHOLD: usize = 256;
const ANN_THRESHOLD_ENV: &str = "ENGINEERING_CORPUS_ANN_THRESHOLD";
const ANN_FILTERED_THRESHOLD_ENV: &str = "ENGINEERING_CORPUS_ANN_FILTERED_THRESHOLD";
const ANN_NPROBES_ENV: &str = "ENGINEERING_CORPUS_ANN_NPROBES";
const ANN_REFINE_ENV: &str = "ENGINEERING_CORPUS_ANN_REFINE";

impl AnnSettings {
    pub const DEFAULT: Self = Self {
        threshold: 100_000,
        filtered_threshold: 200_000,
        nprobes: 128,
        refine_factor: 100,
    };

    /// The defaults, overridden by the `ENGINEERING_CORPUS_ANN_*` environment variables.
    pub fn from_env() -> Result<Self, StoreError> {
        Self::from_lookup(|name| std::env::var(name).ok())
    }

    /// `from_env` over any source of variables, so a test need not touch the process environment.
    pub fn from_lookup(get: impl Fn(&str) -> Option<String>) -> Result<Self, StoreError> {
        fn number<T: std::str::FromStr + PartialOrd>(
            get: &impl Fn(&str) -> Option<String>,
            name: &'static str,
            min: T,
            default: T,
        ) -> Result<T, StoreError> {
            let Some(value) = get(name) else {
                return Ok(default);
            };
            match value.trim().parse::<T>() {
                Ok(n) if n >= min => Ok(n),
                _ => Err(StoreError::InvalidSetting { name, value }),
            }
        }
        let default = Self::DEFAULT;
        Ok(Self {
            threshold: number(&get, ANN_THRESHOLD_ENV, MIN_ANN_THRESHOLD, default.threshold)?,
            filtered_threshold: number(&get, ANN_FILTERED_THRESHOLD_ENV, 1, default.filtered_threshold)?,
            nprobes: number(&get, ANN_NPROBES_ENV, 1, default.nprobes)?,
            refine_factor: number(&get, ANN_REFINE_ENV, 1, default.refine_factor)?,
        })
    }
}

pub struct Store {
    db: Connection,
    dim: usize,
    ann: AnnSettings,
}

impl Store {
    /// Opens the index at `uri`. The vector index settings come from the environment; a bad value is an error here
    /// rather than a silent default.
    pub async fn open(uri: &str, dim: usize) -> Result<Self, StoreError> {
        let ann = AnnSettings::from_env()?;
        let db = lancedb::connect(uri).execute().await?;
        Ok(Self { db, dim, ann })
    }

    /// The same store with other vector index settings.
    #[must_use]
    pub fn with_ann(mut self, ann: AnnSettings) -> Self {
        self.ann = ann;
        self
    }

    async fn has_table(&self, name: &str) -> Result<bool, StoreError> {
        Ok(self.db.table_names().execute().await?.iter().any(|table| table == name))
    }

    /// Replaces every row of `repo` with `rows`, then brings the chunk indexes up to date.
    pub async fn replace_repo(&self, repo: &str, rows: &[ChunkRow]) -> Result<(), StoreError> {
        validate_repo_id(repo)?;
        if rows.iter().any(|row| row.repo != repo) {
            return Err(StoreError::InvalidRepo(repo.to_owned()));
        }
        let table = if self.has_table(TABLE).await? {
            let table = self.db.open_table(TABLE).execute().await?;
            add_missing_columns(&table).await?;
            table.delete(&format!("repo = {}", sql_literal(repo))).await?;
            if !rows.is_empty() {
                table.add(self.batch(rows)?).mode(AddDataMode::Append).execute().await?;
            }
            table
        } else if rows.is_empty() {
            return Ok(());
        } else {
            self.db
                .create_table(TABLE, self.batch(rows)?)
                .mode(CreateTableMode::Create)
                .execute()
                .await?
        };
        self.index_chunks(&table).await
    }

    async fn index_chunks(&self, table: &Table) -> Result<(), StoreError> {
        let rows = table.count_rows(None).await?;
        if rows == 0 {
            return Ok(());
        }
        let indices = table.list_indices().await?;
        let indexed = |column| indices.iter().any(|index| index.columns == [column]);
        // One call updates existing text, bitmap and vector indexes after a write, including a shard merge.
        if !indices.is_empty() {
            table
                .optimize(OptimizeAction::Index(OptimizeOptions::default()))
                .await?;
        }
        let scalar = [
            (TERMS, Index::FTS(terms_index())),
            // Repo and kind filters read their bitmaps instead of scanning the columns.
            ("repo", Index::Bitmap(BitmapIndexBuilder::default())),
            (DOC_KIND, Index::Bitmap(BitmapIndexBuilder::default())),
        ];
        for (column, index) in scalar {
            if !indexed(column) {
                table.create_index(&[column], index).execute().await?;
            }
        }
        if rows >= self.ann.threshold && !indexed(VECTOR) {
            table.create_index(&[VECTOR], vector_index(self.dim)).execute().await?;
        }
        Ok(())
    }

    /// Forgets `repo`: its chunks, symbols, dependency facts, "not parsed" receipts and files. Each table loses the
    /// repo through the call that replaces it, so its indexes follow. A repo the index never held is not an error, and
    /// a removal that stopped half way can be run again.
    pub async fn remove_repo(&self, repo: &str) -> Result<(), StoreError> {
        self.replace_repo(repo, &[]).await?;
        self.replace_symbols(repo, &[]).await?;
        self.replace_dependencies(repo, &[], &[]).await?;
        self.replace_files(repo, &[]).await
    }

    /// Removes the versions of every table that are older than `older_than`, and the files only they used. Every
    /// write leaves the rows it replaced behind in an old version, so without this an index grows by a full copy of
    /// a repo each time it is indexed again. The newest version always stays. A reader that has an older version
    /// open loses it, so a server that must not be cut off keeps a week; 0 is for a folder nothing is reading.
    pub async fn prune_old_versions(&self, older_than: Duration) -> Result<Pruned, StoreError> {
        // An age past a century is a century: no version is older, and date arithmetic past that overflows.
        let keep = lancedb::table::Duration::from_std(older_than.min(MAX_PRUNE_AGE))
            .unwrap_or_else(|_| lancedb::table::Duration::days(36_500));
        let mut pruned = Pruned::default();
        for name in [TABLE, SYMBOLS, DEPENDENCIES, NOT_PARSED, FILES] {
            if !self.has_table(name).await? {
                continue;
            }
            let table = self.db.open_table(name).execute().await?;
            let stats = table
                .optimize(OptimizeAction::Prune {
                    older_than: Some(keep),
                    delete_unverified: None,
                    error_if_tagged_old_versions: None,
                })
                .await?;
            if let Some(removed) = stats.prune {
                pruned.versions += removed.old_versions;
                pruned.bytes += removed.bytes_removed;
            }
        }
        Ok(pruned)
    }

    /// The version of the chunk table, which every write raises; None while the index has no chunk table. Whatever is
    /// derived from the chunks (the abstention line) stays right for as long as this number is the same.
    pub async fn chunk_version(&self) -> Result<Option<u64>, StoreError> {
        match self.table_for(None).await? {
            Some(table) => Ok(Some(table.version().await?)),
            None => Ok(None),
        }
    }

    /// Whether every chunk of `repos` (of every repo when None) carries a kind tag. It does not while a repo was
    /// indexed before tags existed: until it is indexed again a kind can be told only from its paths. An index with no
    /// chunks in scope counts as tagged: there is nothing to tell.
    pub async fn tags_complete(&self, repos: Option<&[String]>) -> Result<bool, StoreError> {
        let Some(table) = self.table_for(repos).await? else {
            return Ok(true);
        };
        let untagged = if has_column(&table, DOC_KIND).await? {
            let none = format!("{DOC_KIND} = ''");
            match repo_filter(repos) {
                Some(repo) => format!("{repo} AND {none}"),
                None => none,
            }
        } else {
            // No column at all: every row in scope is untagged.
            repo_filter(repos).unwrap_or_else(|| "true".to_owned())
        };
        Ok(table.count_rows(Some(untagged)).await? == 0)
    }

    /// The `limit` nearest chunks by cosine distance, optionally only from `repos` and only of one `kind`. The filters
    /// apply before the limit. An empty index gives no hits, and neither does a table without kind tags when a kind is
    /// asked for: no chunk of it is of any.
    pub async fn nearest(
        &self,
        vector: &[f32],
        limit: usize,
        repos: Option<&[String]>,
        kind: Option<DocKind>,
    ) -> Result<Vec<StoredHit>, StoreError> {
        let hits = self.nearest_with(vector, limit, repos, kind, true).await?;
        Ok(hits.into_iter().map(|(_, hit)| hit).collect())
    }

    /// Like `nearest`, without reading the `text` column; each hit carries its Lance row id for `chunk_texts`.
    pub async fn nearest_without_text(
        &self,
        vector: &[f32],
        limit: usize,
        repos: Option<&[String]>,
        kind: Option<DocKind>,
    ) -> Result<Vec<(u64, StoredHit)>, StoreError> {
        self.nearest_with(vector, limit, repos, kind, false).await
    }

    async fn nearest_with(
        &self,
        vector: &[f32],
        limit: usize,
        repos: Option<&[String]>,
        kind: Option<DocKind>,
        with_text: bool,
    ) -> Result<Vec<(u64, StoredHit)>, StoreError> {
        self.check_vector(vector)?;
        let Some(table) = self.table_for(repos).await? else {
            return Ok(Vec::new());
        };
        if kind.is_some() && !has_column(&table, DOC_KIND).await? {
            return Ok(Vec::new());
        }
        let filter = scope_filter(repos, kind);
        let mut query = table.query().nearest_to(vector)?.distance_type(DistanceType::Cosine);
        let threshold = if let Some(filter) = &filter {
            query = query.only_if(filter);
            self.ann.threshold.max(self.ann.filtered_threshold)
        } else {
            self.ann.threshold
        };
        // A scope under the threshold is scanned exactly, with or without an index: the filter reads its bitmap, so
        // the scan covers the scope's rows only. A larger one goes through the index. Unfiltered, it reads `nprobes`
        // partitions and no more: given no maximum, Lance probes every partition. Filtered, it keeps probing past
        // `nprobes` when a narrow filter left it short of `limit`.
        let maximum = if filter.is_some() { None } else { Some(self.ann.nprobes) };
        if table.count_rows(filter).await? < threshold {
            query = query.bypass_vector_index();
        } else {
            query = query
                .maximum_nprobes(None)?
                .minimum_nprobes(self.ann.nprobes)?
                .maximum_nprobes(maximum)?
                .refine_factor(self.ann.refine_factor);
        }
        let mut query = query
            .select(Select::columns(&with_score(DISTANCE, with_text)))
            .limit(limit);
        if !with_text {
            query = query.with_row_id();
        }
        collect_hits(query.execute().await?, Score::Distance, with_text).await
    }

    /// The `limit` chunks with the best BM25 scores for `terms`, optionally only from `repos` and only of one `kind`.
    /// Each term counts once. No terms, an empty index, rows indexed before the terms column existed, or a kind asked
    /// of a table without kind tags give no hits.
    pub async fn matching(
        &self,
        terms: &[String],
        limit: usize,
        repos: Option<&[String]>,
        kind: Option<DocKind>,
    ) -> Result<Vec<StoredHit>, StoreError> {
        let hits = self.matching_with(terms, limit, repos, kind, true).await?;
        Ok(hits.into_iter().map(|(_, hit)| hit).collect())
    }

    /// Like `matching`, without reading the `text` column; each hit carries its Lance row id for `chunk_texts`.
    pub async fn matching_without_text(
        &self,
        terms: &[String],
        limit: usize,
        repos: Option<&[String]>,
        kind: Option<DocKind>,
    ) -> Result<Vec<(u64, StoredHit)>, StoreError> {
        self.matching_with(terms, limit, repos, kind, false).await
    }

    async fn matching_with(
        &self,
        terms: &[String],
        limit: usize,
        repos: Option<&[String]>,
        kind: Option<DocKind>,
        with_text: bool,
    ) -> Result<Vec<(u64, StoredHit)>, StoreError> {
        let Some(table) = self.table_for(repos).await? else {
            return Ok(Vec::new());
        };
        if terms.is_empty() || !has_terms_index(&table).await? {
            return Ok(Vec::new());
        }
        if kind.is_some() && !has_column(&table, DOC_KIND).await? {
            return Ok(Vec::new());
        }
        let mut seen = HashSet::new();
        let unique: Vec<&str> = terms.iter().map(String::as_str).filter(|t| seen.insert(*t)).collect();
        let search = FullTextSearchQuery::new(unique.join(" "))
            .with_column(TERMS.to_owned())
            .map_err(lancedb::Error::from)?;
        let mut query = table.query().full_text_search(search);
        if let Some(filter) = scope_filter(repos, kind) {
            query = query.only_if(filter);
        }
        let mut query = query.select(Select::columns(&with_score(BM25, with_text))).limit(limit);
        if !with_text {
            query = query.with_row_id();
        }
        collect_hits(query.execute().await?, Score::Bm25, with_text).await
    }

    /// Reads only the `text` column of the chunks identified by `row_ids`.
    pub async fn chunk_texts(&self, row_ids: &[u64]) -> Result<HashMap<u64, String>, StoreError> {
        if row_ids.is_empty() {
            return Ok(HashMap::new());
        }
        let Some(table) = self.table_for(None).await? else {
            return Ok(HashMap::new());
        };
        let mut unique: Vec<u64> = row_ids.to_vec();
        unique.sort_unstable();
        unique.dedup();
        let mut stream = table
            .take_row_ids(unique.clone())
            .select(Select::columns(&["text"]))
            .with_row_id()
            .execute()
            .await?;
        let mut texts = HashMap::with_capacity(unique.len());
        while let Some(batch) = stream.try_next().await? {
            let ids = column::<UInt64Array>(&batch, ROW_ID)?;
            let bodies = column::<StringArray>(&batch, "text")?;
            for i in 0..batch.num_rows() {
                texts.insert(ids.value(i), bodies.value(i).to_owned());
            }
        }
        if texts.len() != unique.len() {
            return Err(StoreError::Changed(TABLE));
        }
        Ok(texts)
    }

    /// The stored vectors of `repo` by embed key, for reuse when it is indexed again. Rows written before embed keys
    /// existed have none, so they are left out.
    pub async fn vectors_by_key(&self, repo: &str) -> Result<HashMap<String, Vec<f32>>, StoreError> {
        let repos = [repo.to_owned()];
        let Some(table) = self.table_for(Some(&repos)).await? else {
            return Ok(HashMap::new());
        };
        if table.schema().await?.field_with_name(EMBED_KEY).is_err() {
            return Ok(HashMap::new());
        }
        let query = table
            .query()
            .only_if(format!("repo = {} AND {EMBED_KEY} != ''", sql_literal(repo)))
            .select(Select::columns(&[EMBED_KEY, "vector"]));
        let batches: Vec<RecordBatch> = query.execute().await?.try_collect().await?;
        let mut vectors = HashMap::new();
        for batch in &batches {
            let keys = column::<StringArray>(batch, EMBED_KEY)?;
            let lists = column::<FixedSizeListArray>(batch, "vector")?;
            for i in 0..batch.num_rows() {
                let values = lists.value(i);
                let floats = values
                    .as_any()
                    .downcast_ref::<Float32Array>()
                    .ok_or(StoreError::MissingColumn("vector"))?;
                vectors.insert(keys.value(i).to_owned(), floats.values().to_vec());
            }
        }
        Ok(vectors)
    }

    /// The vectors of `repo`'s chunks at these `(path, start_line, end_line)`, in that order. A chunk that is gone is
    /// left out. A split window can share its start with the next window, so the end counts too.
    pub async fn chunk_vectors(&self, repo: &str, chunks: &[(String, u32, u32)]) -> Result<Vec<Vec<f32>>, StoreError> {
        let repos = [repo.to_owned()];
        let Some(table) = self.table_for(Some(&repos)).await? else {
            return Ok(Vec::new());
        };
        if chunks.is_empty() {
            return Ok(Vec::new());
        }
        let paths: BTreeSet<String> = chunks.iter().map(|(path, ..)| sql_literal(path)).collect();
        let list: Vec<String> = paths.into_iter().collect();
        let query = table
            .query()
            .only_if(format!(
                "repo = {} AND path IN ({})",
                sql_literal(repo),
                list.join(", ")
            ))
            .select(Select::columns(&["path", "start_line", "end_line", "vector"]));
        let batches: Vec<RecordBatch> = query.execute().await?.try_collect().await?;
        let mut vectors: HashMap<(String, u32, u32), Vec<f32>> = HashMap::new();
        for batch in &batches {
            let paths = column::<StringArray>(batch, "path")?;
            let starts = column::<UInt32Array>(batch, "start_line")?;
            let ends = column::<UInt32Array>(batch, "end_line")?;
            let lists = column::<FixedSizeListArray>(batch, "vector")?;
            for i in 0..batch.num_rows() {
                let values = lists.value(i);
                let floats = values
                    .as_any()
                    .downcast_ref::<Float32Array>()
                    .ok_or(StoreError::MissingColumn("vector"))?;
                let key = (paths.value(i).to_owned(), starts.value(i), ends.value(i));
                vectors.insert(key, floats.values().to_vec());
            }
        }
        Ok(chunks.iter().filter_map(|chunk| vectors.get(chunk).cloned()).collect())
    }

    /// The vector width this store was opened for.
    pub fn dim(&self) -> usize {
        self.dim
    }

    /// The vector width of the chunk table on disk; None while the table does not exist or holds no rows.
    pub async fn chunk_dim(&self) -> Result<Option<usize>, StoreError> {
        let Some(table) = self.table_for(None).await? else {
            return Ok(None);
        };
        if table.count_rows(None).await? == 0 {
            return Ok(None);
        }
        let schema = table.schema().await?;
        match schema.field_with_name("vector")?.data_type() {
            DataType::FixedSizeList(_, width) => Ok(usize::try_from(*width).ok()),
            _ => Err(StoreError::MissingColumn("vector")),
        }
    }

    /// Up to `limit` chunks that carry an embed key: what a data folder with no format stamp is proven against. A
    /// table from before embed keys has none to give.
    pub async fn chunk_samples(&self, limit: usize) -> Result<Vec<ChunkSample>, StoreError> {
        let Some(table) = self.table_for(None).await? else {
            return Ok(Vec::new());
        };
        if table.schema().await?.field_with_name(EMBED_KEY).is_err() {
            return Ok(Vec::new());
        }
        let batches: Vec<RecordBatch> = table
            .query()
            .only_if(format!("{EMBED_KEY} != ''"))
            .select(Select::columns(&["repo", "path", "text", EMBED_KEY]))
            .limit(limit)
            .execute()
            .await?
            .try_collect()
            .await?;
        let mut samples = Vec::new();
        for batch in &batches {
            let repo = column::<StringArray>(batch, "repo")?;
            let path = column::<StringArray>(batch, "path")?;
            let text = column::<StringArray>(batch, "text")?;
            let key = column::<StringArray>(batch, EMBED_KEY)?;
            for i in 0..batch.num_rows() {
                samples.push(ChunkSample {
                    repo: repo.value(i).to_owned(),
                    path: path.value(i).to_owned(),
                    text: text.value(i).to_owned(),
                    embed_key: key.value(i).to_owned(),
                });
            }
        }
        Ok(samples)
    }

    /// Drops every table of the index. The registry and the clones are elsewhere, and stay.
    pub async fn drop_index(&self) -> Result<(), StoreError> {
        for name in [TABLE, SYMBOLS, DEPENDENCIES, NOT_PARSED, FILES] {
            if self.has_table(name).await? {
                self.db.drop_table(name, &[]).await?;
            }
        }
        Ok(())
    }

    /// Whether every row can be found through the full-text list: the index exists, and no row is one of the empty
    /// terms a table from before full-text search got. A real chunk always has terms, from its header at least.
    pub async fn full_text_ready(&self) -> Result<bool, StoreError> {
        let Some(table) = self.table_for(None).await? else {
            return Ok(false);
        };
        if table.schema().await?.field_with_name(TERMS).is_err() || !has_terms_index(&table).await? {
            return Ok(false);
        }
        Ok(table.count_rows(Some(format!("{TERMS} = ''"))).await? == 0)
    }

    /// Replaces every symbol of `repo` with `rows`, then brings the index on names up to date.
    pub async fn replace_symbols(&self, repo: &str, rows: &[SymbolRow]) -> Result<(), StoreError> {
        validate_repo_id(repo)?;
        if rows.iter().any(|row| row.repo != repo) {
            return Err(StoreError::InvalidRepo(repo.to_owned()));
        }
        if let Some(table) = self.replace_in(SYMBOLS, repo, symbols_batch(rows)?).await? {
            index_names(&table).await?;
        }
        Ok(())
    }

    /// Replaces the dependency facts and the "not parsed" receipts of `repo`, then brings the index on names up to
    /// date.
    pub async fn replace_dependencies(
        &self,
        repo: &str,
        facts: &[DependencyRow],
        not_parsed: &[NotParsedRow],
    ) -> Result<(), StoreError> {
        validate_repo_id(repo)?;
        if facts.iter().any(|row| row.repo != repo) || not_parsed.iter().any(|row| row.repo != repo) {
            return Err(StoreError::InvalidRepo(repo.to_owned()));
        }
        if let Some(table) = self.replace_in(DEPENDENCIES, repo, dependencies_batch(facts)?).await? {
            index_names(&table).await?;
        }
        self.replace_in(NOT_PARSED, repo, not_parsed_batch(not_parsed)?).await?;
        Ok(())
    }

    /// Replaces the files recorded for `repo` with `rows`.
    pub async fn replace_files(&self, repo: &str, rows: &[FileRow]) -> Result<(), StoreError> {
        validate_repo_id(repo)?;
        if rows.iter().any(|row| row.repo != repo) {
            return Err(StoreError::InvalidRepo(repo.to_owned()));
        }
        self.replace_in(FILES, repo, files_batch(rows)?).await?;
        Ok(())
    }

    /// Every file recorded for `repo`, ordered by path; none for a repo indexed before files were recorded.
    ///
    /// Two reads. The filter runs over the files of every repo, so it reads all but `masked_text` in full batches, with
    /// row ids; an 8-row batch there cost 36 s on 1,020 repos. Then `masked_text` comes by row id, only from this
    /// repo's rows, a few at a time: when a write holds a single masked text, Lance 13 gives it to every row it decodes
    /// (`ConstantPageDecoder`), so a read costs its rows times that text however few of them are masked. The first take
    /// is small; each next one is sized from what the last one decoded, aiming at `MASKED_TEXT_BUDGET`, and none holds
    /// more than `MASKED_TEXT_MAX_ROWS` rows.
    pub async fn file_rows(&self, repo: &str) -> Result<Vec<FileRow>, StoreError> {
        let Some(table) = self.table_in(FILES, Some(&[repo.to_owned()])).await? else {
            return Ok(Vec::new());
        };
        let batches: Vec<RecordBatch> = table
            .query()
            .only_if(format!("repo = {}", sql_literal(repo)))
            .select(Select::columns(&[
                "repo",
                "commit",
                "path",
                "blob_sha",
                "licence_class",
                "licence_spdx",
                "licence_source",
            ]))
            .with_row_id()
            .execute()
            .await?
            .try_collect()
            .await?;
        let mut rows = Vec::new();
        let mut ids = Vec::new();
        for batch in &batches {
            ids.extend(column::<UInt64Array>(batch, ROW_ID)?.values().iter().copied());
            rows.extend(files_with(batch, None)?);
        }
        drop(batches);
        let at: HashMap<u64, usize> = ids.iter().enumerate().map(|(i, id)| (*id, i)).collect();
        let mut done = 0;
        let mut take = MASKED_TEXT_FIRST_ROWS;
        while done < ids.len() {
            let chunk = &ids[done..ids.len().min(done + take)];
            let mut taken = table
                .take_row_ids(chunk.to_vec())
                .select(Select::columns(&["path", "masked_text"]))
                .with_row_id()
                .execute()
                .await?;
            let (mut seen, mut decoded) = (0, 0);
            while let Some(batch) = taken.try_next().await? {
                let (id, path) = (
                    column::<UInt64Array>(&batch, ROW_ID)?,
                    column::<StringArray>(&batch, "path")?,
                );
                let text = column::<StringArray>(&batch, "masked_text")?;
                decoded += text.value_data().len();
                for i in 0..batch.num_rows() {
                    // The table handle stays at one version, so each id names the row the first read saw.
                    let row = at
                        .get(&id.value(i))
                        .and_then(|&n| rows.get_mut(n))
                        .filter(|row| row.path == path.value(i))
                        .ok_or(StoreError::Changed(FILES))?;
                    row.masked_text = (!text.is_null(i)).then(|| text.value(i).to_owned());
                    seen += 1;
                }
            }
            if seen != chunk.len() {
                return Err(StoreError::Changed(FILES));
            }
            done += chunk.len();
            take = (MASKED_TEXT_BUDGET / decoded.div_ceil(chunk.len()).max(1)).clamp(1, MASKED_TEXT_MAX_ROWS);
        }
        rows.sort_by(|a, b| a.path.cmp(&b.path));
        Ok(rows)
    }

    /// The licence verdict of every recorded file of `repo`, by path. It never asks for `masked_text`, so its cost does
    /// not depend on what the files hold.
    pub async fn file_licences(&self, repo: &str) -> Result<HashMap<String, FileLicenceRow>, StoreError> {
        let mut licences = HashMap::new();
        let Some(table) = self.table_in(FILES, Some(&[repo.to_owned()])).await? else {
            return Ok(licences);
        };
        let mut batches = table
            .query()
            .only_if(format!("repo = {}", sql_literal(repo)))
            .select(Select::columns(&[
                "path",
                "licence_class",
                "licence_spdx",
                "licence_source",
            ]))
            .execute()
            .await?;
        while let Some(batch) = batches.try_next().await? {
            let text = |name| column::<StringArray>(&batch, name);
            let (path, class) = (text("path")?, text("licence_class")?);
            let (spdx, source) = (text("licence_spdx")?, text("licence_source")?);
            for i in 0..batch.num_rows() {
                let spdx = (!spdx.is_null(i)).then(|| spdx.value(i).to_owned());
                let verdict = (class.value(i).to_owned(), spdx, source.value(i).to_owned());
                licences.insert(path.value(i).to_owned(), verdict);
            }
        }
        Ok(licences)
    }

    /// The commit the recorded files of `repo` were read at; None when none is recorded.
    pub async fn files_commit(&self, repo: &str) -> Result<Option<String>, StoreError> {
        let Some(table) = self.table_in(FILES, Some(&[repo.to_owned()])).await? else {
            return Ok(None);
        };
        let batches: Vec<RecordBatch> = table
            .query()
            .only_if(format!("repo = {}", sql_literal(repo)))
            .select(Select::columns(&["commit"]))
            .limit(1)
            .execute()
            .await?
            .try_collect()
            .await?;
        for batch in &batches {
            if batch.num_rows() > 0 {
                return Ok(Some(column::<StringArray>(batch, "commit")?.value(0).to_owned()));
            }
        }
        Ok(None)
    }

    /// The file recorded at `path` in `repo`; None when the walk did not read it.
    pub async fn file_row(&self, repo: &str, path: &str) -> Result<Option<FileRow>, StoreError> {
        let Some(table) = self.table_in(FILES, Some(&[repo.to_owned()])).await? else {
            return Ok(None);
        };
        let filter = format!("repo = {} AND path = {}", sql_literal(repo), sql_literal(path));
        let batches: Vec<RecordBatch> = table
            .query()
            .only_if(filter)
            .limit(1)
            .execute()
            .await?
            .try_collect()
            .await?;
        let mut rows = Vec::new();
        for batch in &batches {
            rows.extend(files_from(batch)?);
        }
        Ok(rows.into_iter().next())
    }

    /// The lines `first` to `last` of `path` in `repo` as the chunks hold them: masked where the index masked a secret,
    /// unlike the raw blob in the clone. Starts at the first of those lines a chunk covers and stops at the
    /// first gap; None when no chunk covers any of them (a file the walk skipped was never scanned).
    pub async fn file_lines(
        &self,
        repo: &str,
        path: &str,
        first: u32,
        last: u32,
    ) -> Result<Option<(u32, String)>, StoreError> {
        let Some(table) = self.table_for(Some(&[repo.to_owned()])).await? else {
            return Ok(None);
        };
        let filter = format!(
            "repo = {} AND path = {} AND start_line <= {last} AND end_line >= {first}",
            sql_literal(repo),
            sql_literal(path)
        );
        let batches: Vec<RecordBatch> = table
            .query()
            .only_if(filter)
            .select(Select::columns(&["start_line", "text"]))
            .execute()
            .await?
            .try_collect()
            .await?;
        let mut lines: BTreeMap<u32, String> = BTreeMap::new();
        for batch in &batches {
            let (starts, texts) = (
                column::<UInt32Array>(batch, "start_line")?,
                column::<StringArray>(batch, "text")?,
            );
            for i in 0..batch.num_rows() {
                for (number, line) in (starts.value(i)..).zip(texts.value(i).split_inclusive('\n')) {
                    if (first..=last).contains(&number) {
                        lines.entry(number).or_insert_with(|| line.to_owned());
                    }
                }
            }
        }
        let Some((&start, _)) = lines.first_key_value() else {
            return Ok(None);
        };
        let text: String = (start..=last)
            .map_while(|number| lines.get(&number))
            .map(String::as_str)
            .collect();
        Ok(Some((start, text)))
    }

    /// Every dependency fact of `repo`, ordered by path, line and name, and its "not parsed" receipts, ordered by path.
    pub async fn dependencies_of(&self, repo: &str) -> Result<(Vec<DependencyRow>, Vec<NotParsedRow>), StoreError> {
        validate_repo_id(repo)?;
        let mut facts = Vec::new();
        for batch in &self.rows_of(DEPENDENCIES, repo).await? {
            facts.extend(dependencies_from(batch)?);
        }
        facts.sort_by(|a, b| (&a.path, a.line, &a.name).cmp(&(&b.path, b.line, &b.name)));
        let mut not_parsed = Vec::new();
        for batch in &self.rows_of(NOT_PARSED, repo).await? {
            not_parsed.extend(not_parsed_from(batch)?);
        }
        not_parsed.sort_by(|a, b| a.path.cmp(&b.path));
        Ok((facts, not_parsed))
    }

    /// Every dependency fact whose ecosystem and normal name are one of the `(ecosystem, name)` pairs in `names`,
    /// optionally only from `repos`, ordered by repo, path and line.
    pub async fn facts_named(
        &self,
        names: &[(String, String)],
        repos: Option<&[String]>,
    ) -> Result<Vec<DependencyRow>, StoreError> {
        let table = match self.table_in(DEPENDENCIES, repos).await? {
            Some(table) if !names.is_empty() => table,
            _ => return Ok(Vec::new()),
        };
        let mut literals: Vec<String> = names.iter().map(|(_, name)| sql_literal(name)).collect();
        literals.sort();
        literals.dedup();
        let mut filter = format!("name IN ({})", literals.join(", "));
        if let Some(repos) = repo_filter(repos) {
            filter = format!("{filter} AND {repos}");
        }
        let batches: Vec<RecordBatch> = table.query().only_if(filter).execute().await?.try_collect().await?;
        let mut rows = Vec::new();
        for batch in &batches {
            rows.extend(dependencies_from(batch)?);
        }
        rows.retain(|row| {
            names
                .iter()
                .any(|(ecosystem, name)| *ecosystem == row.ecosystem && *name == row.name)
        });
        rows.sort_by(|a, b| (&a.repo, &a.path, a.line, &a.name).cmp(&(&b.repo, &b.path, b.line, &b.name)));
        Ok(rows)
    }

    /// The "not parsed" receipts, optionally only of `repos`, ordered by repo and path.
    pub async fn not_parsed(&self, repos: Option<&[String]>) -> Result<Vec<NotParsedRow>, StoreError> {
        let Some(table) = self.table_in(NOT_PARSED, repos).await? else {
            return Ok(Vec::new());
        };
        let mut query = table.query();
        if let Some(filter) = repo_filter(repos) {
            query = query.only_if(filter);
        }
        let batches: Vec<RecordBatch> = query.execute().await?.try_collect().await?;
        let mut rows = Vec::new();
        for batch in &batches {
            rows.extend(not_parsed_from(batch)?);
        }
        rows.sort_by(|a, b| (&a.repo, &a.path).cmp(&(&b.repo, &b.path)));
        Ok(rows)
    }

    /// Deletes the rows of `repo` from the table `name` and appends `batch`, creating the table on first use. None
    /// when the table does not exist and there is nothing to write.
    async fn replace_in(&self, name: &str, repo: &str, batch: RecordBatch) -> Result<Option<Table>, StoreError> {
        if self.has_table(name).await? {
            let table = self.db.open_table(name).execute().await?;
            table.delete(&format!("repo = {}", sql_literal(repo))).await?;
            if batch.num_rows() > 0 {
                table.add(batch).mode(AddDataMode::Append).execute().await?;
            }
            Ok(Some(table))
        } else if batch.num_rows() == 0 {
            Ok(None)
        } else {
            let table = self
                .db
                .create_table(name, batch)
                .mode(CreateTableMode::Create)
                .execute()
                .await?;
            Ok(Some(table))
        }
    }

    /// Every row of `repo` in the table `name`; none while the table does not exist.
    async fn rows_of(&self, name: &str, repo: &str) -> Result<Vec<RecordBatch>, StoreError> {
        let Some(table) = self.table_in(name, Some(&[repo.to_owned()])).await? else {
            return Ok(Vec::new());
        };
        Ok(table
            .query()
            .only_if(format!("repo = {}", sql_literal(repo)))
            .execute()
            .await?
            .try_collect()
            .await?)
    }

    /// Up to `limit` symbols named exactly `name`: definitions, or references when `definitions` is false, optionally
    /// only from `repos`, ordered by repo, path and line.
    pub async fn symbols(
        &self,
        name: &str,
        definitions: bool,
        repos: Option<&[String]>,
        limit: usize,
    ) -> Result<Vec<SymbolRow>, StoreError> {
        let table = match self.table_in(SYMBOLS, repos).await? {
            Some(table) if !name.is_empty() => table,
            _ => return Ok(Vec::new()),
        };
        let mut filter = format!("name = {} AND is_definition = {definitions}", sql_literal(name));
        if let Some(repos) = repo_filter(repos) {
            filter = format!("{filter} AND {repos}");
        }
        let batches: Vec<RecordBatch> = table
            .query()
            .only_if(filter)
            .limit(limit)
            .execute()
            .await?
            .try_collect()
            .await?;
        let mut rows = Vec::new();
        for batch in &batches {
            rows.extend(symbols_from(batch)?);
        }
        rows.sort_by(|a, b| (&a.repo, &a.path, a.name_line).cmp(&(&b.repo, &b.path, b.name_line)));
        Ok(rows)
    }

    /// The references to exactly `name` in each of `repos`, at most `per_repo` from one repo, ordered by path and line:
    /// what `symbols(name, false, Some(&[repo]), per_repo)` gives each repo, read in one pass. With no index on
    /// `repo`, each of those queries walks every reference to the name in the table (5 s for `get` on 1,020 repos), so
    /// one per repo repeated that walk. Holds at most `per_repo` references of a repo; a repo without any is absent.
    pub async fn references_by_repo(
        &self,
        name: &str,
        repos: &[String],
        per_repo: usize,
    ) -> Result<HashMap<String, Vec<NameReference>>, StoreError> {
        let mut found: HashMap<String, Vec<NameReference>> = HashMap::new();
        let table = match self.table_in(SYMBOLS, Some(repos)).await? {
            Some(table) if !name.is_empty() && per_repo > 0 => table,
            _ => return Ok(found),
        };
        let mut filter = format!("name = {} AND is_definition = false", sql_literal(name));
        if let Some(repos) = repo_filter(Some(repos)) {
            filter = format!("{filter} AND {repos}");
        }
        let mut batches = table
            .query()
            .only_if(filter)
            .select(Select::columns(&["repo", "commit", "path", "name_line"]))
            .execute()
            .await?;
        while let Some(batch) = batches.try_next().await? {
            let text = |name| column::<StringArray>(&batch, name);
            let (repo, commit, path) = (text("repo")?, text("commit")?, text("path")?);
            let line = column::<UInt32Array>(&batch, "name_line")?;
            for i in 0..batch.num_rows() {
                // Rows come in table order, as a query with a limit takes them: the first `per_repo` are its rows.
                let references = found.entry(repo.value(i).to_owned()).or_default();
                if references.len() < per_repo {
                    references.push(NameReference {
                        commit: commit.value(i).to_owned(),
                        path: path.value(i).to_owned(),
                        name_line: line.value(i),
                    });
                }
            }
        }
        for references in found.values_mut() {
            references.sort_by(|a, b| (&a.path, a.name_line).cmp(&(&b.path, b.name_line)));
        }
        Ok(found)
    }

    /// Up to `limit` references in `path` of `repo` whose name sits on lines `start_line` to `end_line`: what the
    /// definition spanning those lines uses (its callees), ordered by line.
    pub async fn references_in(
        &self,
        repo: &str,
        path: &str,
        start_line: u32,
        end_line: u32,
        limit: usize,
    ) -> Result<Vec<SymbolRow>, StoreError> {
        let Some(table) = self.table_in(SYMBOLS, Some(&[repo.to_owned()])).await? else {
            return Ok(Vec::new());
        };
        let filter = format!(
            "repo = {} AND path = {} AND is_definition = false AND name_line >= {start_line} AND name_line <= {end_line}",
            sql_literal(repo),
            sql_literal(path)
        );
        let batches: Vec<RecordBatch> = table
            .query()
            .only_if(filter)
            .limit(limit)
            .execute()
            .await?
            .try_collect()
            .await?;
        let mut rows = Vec::new();
        for batch in &batches {
            rows.extend(symbols_from(batch)?);
        }
        rows.sort_by_key(|row| row.name_line);
        Ok(rows)
    }

    /// The chunk table, once `repos` is checked; None when there is nothing to search.
    async fn table_for(&self, repos: Option<&[String]>) -> Result<Option<Table>, StoreError> {
        self.table_in(TABLE, repos).await
    }

    /// The table `name`, once `repos` is checked; None while it does not exist or when `repos` is empty.
    async fn table_in(&self, name: &str, repos: Option<&[String]>) -> Result<Option<Table>, StoreError> {
        if let Some(repos) = repos {
            repos.iter().try_for_each(|repo| validate_repo_id(repo))?;
            if repos.is_empty() {
                return Ok(None);
            }
        }
        if !self.has_table(name).await? {
            return Ok(None);
        }
        Ok(Some(self.db.open_table(name).execute().await?))
    }

    fn check_vector(&self, vector: &[f32]) -> Result<(), StoreError> {
        if vector.len() != self.dim {
            return Err(StoreError::Dimension {
                expected: self.dim,
                got: vector.len(),
            });
        }
        if vector.iter().any(|v| !v.is_finite()) {
            return Err(StoreError::NonFinite);
        }
        Ok(())
    }

    fn schema(&self) -> Result<SchemaRef, StoreError> {
        let dim = i32::try_from(self.dim).map_err(|_| StoreError::Dimension {
            expected: i32::MAX as usize,
            got: self.dim,
        })?;
        let item = Arc::new(Field::new("item", DataType::Float32, true));
        Ok(Arc::new(Schema::new(vec![
            Field::new("repo", DataType::Utf8, false),
            Field::new("path", DataType::Utf8, false),
            Field::new("start_line", DataType::UInt32, false),
            Field::new("end_line", DataType::UInt32, false),
            Field::new("commit", DataType::Utf8, false),
            Field::new("blob_sha", DataType::Utf8, false),
            Field::new("language", DataType::Utf8, false),
            Field::new("licence_class", DataType::Utf8, false),
            Field::new("licence_spdx", DataType::Utf8, true),
            Field::new("licence_source", DataType::Utf8, false),
            Field::new("text", DataType::Utf8, false),
            Field::new("vector", DataType::FixedSizeList(item, dim), false),
            // Last, in the order an older table gains them.
            Field::new(TERMS, DataType::Utf8, false),
            Field::new(EMBED_KEY, DataType::Utf8, false),
            Field::new(DOC_KIND, DataType::Utf8, false),
        ])))
    }

    fn batch(&self, rows: &[ChunkRow]) -> Result<RecordBatch, StoreError> {
        rows.iter().try_for_each(|row| self.check_vector(&row.vector))?;
        let schema = self.schema()?;
        let strings = |f: fn(&ChunkRow) -> &str| Arc::new(StringArray::from_iter_values(rows.iter().map(f)));
        let item = Arc::new(Field::new("item", DataType::Float32, true));
        let flat: Vec<f32> = rows.iter().flat_map(|row| row.vector.iter().copied()).collect();
        let dim = i32::try_from(self.dim).map_err(|_| StoreError::Dimension {
            expected: i32::MAX as usize,
            got: self.dim,
        })?;
        let vectors = FixedSizeListArray::try_new(item, dim, Arc::new(Float32Array::from(flat)), None)?;
        Ok(RecordBatch::try_new(
            schema,
            vec![
                strings(|r| &r.repo),
                strings(|r| &r.path),
                Arc::new(UInt32Array::from_iter_values(rows.iter().map(|r| r.start_line))),
                Arc::new(UInt32Array::from_iter_values(rows.iter().map(|r| r.end_line))),
                strings(|r| &r.commit),
                strings(|r| &r.blob_sha),
                strings(|r| &r.language),
                strings(|r| &r.licence_class),
                Arc::new(StringArray::from_iter(rows.iter().map(|r| r.licence_spdx.as_deref()))),
                strings(|r| &r.licence_source),
                strings(|r| &r.text),
                Arc::new(vectors),
                strings(|r| &r.terms),
                strings(|r| &r.embed_key),
                strings(|r| &r.doc_kind),
            ],
        )?)
    }
}

fn symbols_schema() -> SchemaRef {
    let text = |name: &str| Field::new(name, DataType::Utf8, false);
    let line = |name: &str| Field::new(name, DataType::UInt32, false);
    Arc::new(Schema::new(vec![
        text("repo"),
        text("path"),
        text("commit"),
        text("blob_sha"),
        text("language"),
        text("name"),
        text("kind"),
        Field::new("is_definition", DataType::Boolean, false),
        line("name_line"),
        line("start_line"),
        line("end_line"),
        Field::new("doc", DataType::Utf8, true),
    ]))
}

fn symbols_batch(rows: &[SymbolRow]) -> Result<RecordBatch, StoreError> {
    let strings = |f: fn(&SymbolRow) -> &str| Arc::new(StringArray::from_iter_values(rows.iter().map(f)));
    let lines = |f: fn(&SymbolRow) -> u32| Arc::new(UInt32Array::from_iter_values(rows.iter().map(f)));
    Ok(RecordBatch::try_new(
        symbols_schema(),
        vec![
            strings(|r| &r.repo),
            strings(|r| &r.path),
            strings(|r| &r.commit),
            strings(|r| &r.blob_sha),
            strings(|r| &r.language),
            strings(|r| &r.name),
            strings(|r| &r.kind),
            Arc::new(BooleanArray::from_iter(rows.iter().map(|r| Some(r.is_definition)))),
            lines(|r| r.name_line),
            lines(|r| r.start_line),
            lines(|r| r.end_line),
            Arc::new(StringArray::from_iter(rows.iter().map(|r| r.doc.as_deref()))),
        ],
    )?)
}

fn symbols_from(batch: &RecordBatch) -> Result<Vec<SymbolRow>, StoreError> {
    let text = |name| column::<StringArray>(batch, name);
    let line = |name| column::<UInt32Array>(batch, name);
    let (repo, path, commit, blob, language, name, kind, doc) = (
        text("repo")?,
        text("path")?,
        text("commit")?,
        text("blob_sha")?,
        text("language")?,
        text("name")?,
        text("kind")?,
        text("doc")?,
    );
    let definition = column::<BooleanArray>(batch, "is_definition")?;
    let (name_line, start, end) = (line("name_line")?, line("start_line")?, line("end_line")?);
    Ok((0..batch.num_rows())
        .map(|i| SymbolRow {
            repo: repo.value(i).to_owned(),
            path: path.value(i).to_owned(),
            commit: commit.value(i).to_owned(),
            blob_sha: blob.value(i).to_owned(),
            language: language.value(i).to_owned(),
            name: name.value(i).to_owned(),
            kind: kind.value(i).to_owned(),
            is_definition: definition.value(i),
            name_line: name_line.value(i),
            start_line: start.value(i),
            end_line: end.value(i),
            doc: (!doc.is_null(i)).then(|| doc.value(i).to_owned()),
        })
        .collect())
}

/// The vector index: IVF partitions with product-quantised vectors, ranking by cosine distance as `nearest` does.
/// Eight dimensions per sub-vector where the dimension allows it, finer than LanceDB's 16.
fn vector_index(dim: usize) -> Index {
    let builder = IvfPqIndexBuilder::default().distance_type(DistanceType::Cosine);
    match u32::try_from(dim) {
        Ok(dim) if dim != 0 && dim.is_multiple_of(8) => Index::IvfPq(builder.num_sub_vectors(dim / 8)),
        _ => Index::IvfPq(builder),
    }
}

/// Creates `index` on `column`, or brings the existing one up to date with the rows written since.
async fn index_column(table: &Table, column: &str, index: Index) -> Result<(), StoreError> {
    if table.count_rows(None).await? == 0 {
        return Ok(());
    }
    if table
        .list_indices()
        .await?
        .iter()
        .any(|existing| existing.columns == [column])
    {
        table
            .optimize(OptimizeAction::Index(OptimizeOptions::default()))
            .await?;
    } else {
        table.create_index(&[column], index).execute().await?;
    }
    Ok(())
}

/// The B-tree index on `name`, which the symbol and dependency lookups read.
async fn index_names(table: &Table) -> Result<(), StoreError> {
    index_column(table, "name", Index::BTree(BTreeIndexBuilder::default())).await
}

fn dependencies_schema() -> SchemaRef {
    let text = |name: &str| Field::new(name, DataType::Utf8, false);
    let optional = |name: &str| Field::new(name, DataType::Utf8, true);
    Arc::new(Schema::new(vec![
        text("repo"),
        text("commit"),
        text("path"),
        Field::new("line", DataType::UInt32, false),
        text("ecosystem"),
        text("name"),
        text("written"),
        optional("version"),
        optional("constraint"),
        optional("marker"),
        text("source_kind"),
        text("source_url"),
        optional("source_rev"),
        optional("scope"),
    ]))
}

fn dependencies_batch(rows: &[DependencyRow]) -> Result<RecordBatch, StoreError> {
    let strings = |f: fn(&DependencyRow) -> &str| Arc::new(StringArray::from_iter_values(rows.iter().map(f)));
    let optional = |f: fn(&DependencyRow) -> Option<&str>| Arc::new(StringArray::from_iter(rows.iter().map(f)));
    Ok(RecordBatch::try_new(
        dependencies_schema(),
        vec![
            strings(|r| &r.repo),
            strings(|r| &r.commit),
            strings(|r| &r.path),
            Arc::new(UInt32Array::from_iter_values(rows.iter().map(|r| r.line))),
            strings(|r| &r.ecosystem),
            strings(|r| &r.name),
            strings(|r| &r.written),
            optional(|r| r.version.as_deref()),
            optional(|r| r.constraint.as_deref()),
            optional(|r| r.marker.as_deref()),
            strings(|r| &r.source_kind),
            strings(|r| &r.source_url),
            optional(|r| r.source_rev.as_deref()),
            optional(|r| r.scope.as_deref()),
        ],
    )?)
}

fn dependencies_from(batch: &RecordBatch) -> Result<Vec<DependencyRow>, StoreError> {
    let text = |name| column::<StringArray>(batch, name);
    let (repo, commit, path, ecosystem, name, written) = (
        text("repo")?,
        text("commit")?,
        text("path")?,
        text("ecosystem")?,
        text("name")?,
        text("written")?,
    );
    let (version, constraint, marker) = (text("version")?, text("constraint")?, text("marker")?);
    let (source_kind, source_url, source_rev, scope) = (
        text("source_kind")?,
        text("source_url")?,
        text("source_rev")?,
        text("scope")?,
    );
    let line = column::<UInt32Array>(batch, "line")?;
    let optional = |array: &StringArray, i: usize| (!array.is_null(i)).then(|| array.value(i).to_owned());
    Ok((0..batch.num_rows())
        .map(|i| DependencyRow {
            repo: repo.value(i).to_owned(),
            commit: commit.value(i).to_owned(),
            path: path.value(i).to_owned(),
            line: line.value(i),
            ecosystem: ecosystem.value(i).to_owned(),
            name: name.value(i).to_owned(),
            written: written.value(i).to_owned(),
            version: optional(version, i),
            constraint: optional(constraint, i),
            marker: optional(marker, i),
            source_kind: source_kind.value(i).to_owned(),
            source_url: source_url.value(i).to_owned(),
            source_rev: optional(source_rev, i),
            scope: optional(scope, i),
        })
        .collect())
}

fn files_schema() -> SchemaRef {
    let text = |name: &str| Field::new(name, DataType::Utf8, false);
    Arc::new(Schema::new(vec![
        text("repo"),
        text("commit"),
        text("path"),
        text("blob_sha"),
        Field::new("masked_text", DataType::Utf8, true),
        text("licence_class"),
        Field::new("licence_spdx", DataType::Utf8, true),
        text("licence_source"),
    ]))
}

fn files_batch(rows: &[FileRow]) -> Result<RecordBatch, StoreError> {
    let strings = |f: fn(&FileRow) -> &str| Arc::new(StringArray::from_iter_values(rows.iter().map(f)));
    Ok(RecordBatch::try_new(
        files_schema(),
        vec![
            strings(|r| &r.repo),
            strings(|r| &r.commit),
            strings(|r| &r.path),
            strings(|r| &r.blob_sha),
            Arc::new(StringArray::from_iter(rows.iter().map(|r| r.masked_text.as_deref()))),
            strings(|r| &r.licence_class),
            Arc::new(StringArray::from_iter(rows.iter().map(|r| r.licence_spdx.as_deref()))),
            strings(|r| &r.licence_source),
        ],
    )?)
}

fn files_from(batch: &RecordBatch) -> Result<Vec<FileRow>, StoreError> {
    files_with(batch, Some(column::<StringArray>(batch, "masked_text")?))
}

/// The files of `batch`, with their masked texts from `masked_text`; none when it is None.
fn files_with(batch: &RecordBatch, masked_text: Option<&StringArray>) -> Result<Vec<FileRow>, StoreError> {
    let text = |name| column::<StringArray>(batch, name);
    let (repo, commit, path, blob_sha) = (text("repo")?, text("commit")?, text("path")?, text("blob_sha")?);
    let (class, spdx, source) = (text("licence_class")?, text("licence_spdx")?, text("licence_source")?);
    Ok((0..batch.num_rows())
        .map(|i| FileRow {
            repo: repo.value(i).to_owned(),
            commit: commit.value(i).to_owned(),
            path: path.value(i).to_owned(),
            blob_sha: blob_sha.value(i).to_owned(),
            masked_text: masked_text
                .filter(|masked| !masked.is_null(i))
                .map(|masked| masked.value(i).to_owned()),
            licence_class: class.value(i).to_owned(),
            licence_spdx: (!spdx.is_null(i)).then(|| spdx.value(i).to_owned()),
            licence_source: source.value(i).to_owned(),
        })
        .collect())
}

fn not_parsed_schema() -> SchemaRef {
    let text = |name: &str| Field::new(name, DataType::Utf8, false);
    Arc::new(Schema::new(vec![
        text("repo"),
        text("commit"),
        text("path"),
        text("reason"),
    ]))
}

fn not_parsed_batch(rows: &[NotParsedRow]) -> Result<RecordBatch, StoreError> {
    let strings = |f: fn(&NotParsedRow) -> &str| Arc::new(StringArray::from_iter_values(rows.iter().map(f)));
    Ok(RecordBatch::try_new(
        not_parsed_schema(),
        vec![
            strings(|r| &r.repo),
            strings(|r| &r.commit),
            strings(|r| &r.path),
            strings(|r| &r.reason),
        ],
    )?)
}

fn not_parsed_from(batch: &RecordBatch) -> Result<Vec<NotParsedRow>, StoreError> {
    let text = |name| column::<StringArray>(batch, name);
    let (repo, commit, path, reason) = (text("repo")?, text("commit")?, text("path")?, text("reason")?);
    Ok((0..batch.num_rows())
        .map(|i| NotParsedRow {
            repo: repo.value(i).to_owned(),
            commit: commit.value(i).to_owned(),
            path: path.value(i).to_owned(),
            reason: reason.value(i).to_owned(),
        })
        .collect())
}

/// LanceDB's full-text index on the terms. They are cut and lowercased already, so the index only splits on spaces;
/// anything more would make its BM25 differ from the one the bake-off measured.
fn terms_index() -> FtsIndexBuilder {
    FtsIndexBuilder::default()
        .base_tokenizer("whitespace".to_owned())
        .lower_case(false)
        .stem(false)
        .remove_stop_words(false)
        .ascii_folding(false)
        .max_token_length(None)
}

async fn has_terms_index(table: &Table) -> Result<bool, StoreError> {
    Ok(table.list_indices().await?.iter().any(|index| index.columns == [TERMS]))
}

/// A table written before full-text search, embed keys or kind tags gets those columns empty: its rows stay
/// dense-only, are embedded again, and are tagged, the next time their repo is indexed.
async fn add_missing_columns(table: &Table) -> Result<(), StoreError> {
    for name in [TERMS, EMBED_KEY, DOC_KIND] {
        if table.schema().await?.field_with_name(name).is_ok() {
            continue;
        }
        let empty = NewColumnTransform::SqlExpressions(vec![(name.to_owned(), "''".to_owned())]);
        table.add_columns().transform(empty).execute().await?;
    }
    Ok(())
}

async fn has_column(table: &Table, name: &str) -> Result<bool, StoreError> {
    Ok(table.schema().await?.field_with_name(name).is_ok())
}

/// The filter for the repos and the kind a search is limited to; None when it is not limited.
fn scope_filter(repos: Option<&[String]>, kind: Option<DocKind>) -> Option<String> {
    let kind = kind.map(|kind| format!("{DOC_KIND} = {}", sql_literal(kind.as_str())));
    match (repo_filter(repos), kind) {
        (Some(repo), Some(kind)) => Some(format!("{repo} AND {kind}")),
        (repo, kind) => repo.or(kind),
    }
}

fn repo_filter(repos: Option<&[String]>) -> Option<String> {
    repos.map(|repos| {
        let list: Vec<String> = repos.iter().map(|repo| sql_literal(repo)).collect();
        format!("repo IN ({})", list.join(", "))
    })
}

const DISTANCE: &str = "_distance";
const BM25: &str = "_score";

/// The result columns plus the score column, asked for by name: LanceDB is dropping the implicit one.
fn with_score(score: &'static str, with_text: bool) -> Vec<&'static str> {
    let columns = if with_text {
        &RESULT_COLUMNS[..]
    } else {
        &RESULT_COLUMNS[..RESULT_COLUMNS.len() - 1]
    };
    columns.iter().copied().chain([score]).collect()
}

#[derive(Clone, Copy)]
enum Score {
    Distance,
    Bm25,
}

async fn collect_hits(
    stream: impl futures::Stream<Item = lancedb::Result<RecordBatch>>,
    score: Score,
    with_text: bool,
) -> Result<Vec<(u64, StoredHit)>, StoreError> {
    let batches: Vec<RecordBatch> = stream.try_collect().await?;
    let mut hits = Vec::new();
    for batch in &batches {
        hits.extend(hits_from(batch, score, with_text)?);
    }
    Ok(hits)
}

fn column<'a, T: 'static>(batch: &'a RecordBatch, name: &'static str) -> Result<&'a T, StoreError> {
    batch
        .column_by_name(name)
        .and_then(|c| c.as_any().downcast_ref::<T>())
        .ok_or(StoreError::MissingColumn(name))
}

fn hits_from(batch: &RecordBatch, score: Score, with_text: bool) -> Result<Vec<(u64, StoredHit)>, StoreError> {
    let text = |name| column::<StringArray>(batch, name);
    let (repo, path, commit, blob, language) = (
        text("repo")?,
        text("path")?,
        text("commit")?,
        text("blob_sha")?,
        text("language")?,
    );
    let (class, spdx, source) = (text("licence_class")?, text("licence_spdx")?, text("licence_source")?);
    let body = with_text.then(|| text("text")).transpose()?;
    let row_ids = (!with_text).then(|| column::<UInt64Array>(batch, ROW_ID)).transpose()?;
    let start = column::<UInt32Array>(batch, "start_line")?;
    let end = column::<UInt32Array>(batch, "end_line")?;
    let scores = match score {
        Score::Distance => column::<Float32Array>(batch, DISTANCE)?,
        Score::Bm25 => column::<Float32Array>(batch, BM25)?,
    };
    Ok((0..batch.num_rows())
        .map(|i| {
            let id = row_ids.map_or(0, |ids| ids.value(i));
            (
                id,
                StoredHit {
                    repo: repo.value(i).to_owned(),
                    path: path.value(i).to_owned(),
                    start_line: start.value(i),
                    end_line: end.value(i),
                    commit: commit.value(i).to_owned(),
                    blob_sha: blob.value(i).to_owned(),
                    language: language.value(i).to_owned(),
                    licence_class: class.value(i).to_owned(),
                    licence_spdx: (!spdx.is_null(i)).then(|| spdx.value(i).to_owned()),
                    licence_source: source.value(i).to_owned(),
                    text: body.map_or_else(String::new, |col| col.value(i).to_owned()),
                    score: match score {
                        Score::Distance => 1.0 - scores.value(i),
                        Score::Bm25 => scores.value(i),
                    },
                },
            )
        })
        .collect())
}

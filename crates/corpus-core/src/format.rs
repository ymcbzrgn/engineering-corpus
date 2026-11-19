//! The data folder's format stamp: `format.json` records the index format and the embedding a folder was built
//! with, so that an engine never reads vectors it cannot read correctly. Each start compares the stamp with the engine:
//! the same, go on; a folder from before stamps whose vectors are proven to be this engine's, stamp it; anything else is
//! a refusal that names the command to run. Nothing here calls the network.
//!
//! When the index format changes, bump [`INDEX_FORMAT`], write the in-place migration in [`decide`] if there is one, and
//! say so in the CHANGELOG (an `Index format:` line, which a test keeps equal to this constant).

use std::fmt;
use std::path::{Path, PathBuf};

use serde_json::{Value, json};

use crate::chunk::embed;
use crate::index::{chunk_header, embed_key};
use crate::store::{Store, StoreError};

/// The version of what a reader must match in the index: its tables and columns, the full-text terms, how a chunk's
/// embed text is made. The first stamped format is 1.
pub const INDEX_FORMAT: u32 = 1;
/// The stamp's file name, in the data folder.
pub const STAMP_FILE: &str = "format.json";
/// Every refusal starts with this, so a caller can tell one from any other failure.
pub const REFUSAL_PREFIX: &str = "index format: ";
/// Chunks looked at to prove which embedding made the vectors of a folder that has no stamp.
const SAMPLE: usize = 16;

/// What a data folder says it holds.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Stamp {
    pub format: u32,
    /// The embedding profile (`embed::granite_profile`): the model, its revision and how text reaches it.
    pub embedding: String,
    /// The width of the vectors.
    pub dim: usize,
    /// The engine version that wrote the stamp: for people reading the file, never compared.
    pub engine: String,
}

impl Stamp {
    /// The stamp this engine would write.
    pub fn new(embedding: &str, dim: usize) -> Self {
        Self {
            format: INDEX_FORMAT,
            embedding: embedding.to_owned(),
            dim,
            engine: env!("CARGO_PKG_VERSION").to_owned(),
        }
    }
}

/// What the index on disk looks like, for a folder that has no stamp.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct IndexFacts {
    /// The vector width of the chunk table; None when there are no chunks.
    pub dim: Option<usize>,
    /// Whether sampled chunks' embed keys come out the same under this engine's embedding.
    pub proven: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    /// The stamp matches this engine.
    Current,
    /// No stamp and nothing indexed: the first index writes it.
    Fresh,
    /// No stamp, but an index proven to be this engine's: the stamp was written.
    Adopt,
}

#[derive(Debug)]
pub enum FormatError {
    /// The folder was made by a newer engine.
    TooNew {
        found: u32,
        data_dir: PathBuf,
    },
    /// An older format this engine has no in-place migration for.
    Rebuild {
        found: u32,
        data_dir: PathBuf,
    },
    /// The vectors were made by another embedding, or have another width.
    Embedding {
        found: String,
        expected: String,
        data_dir: PathBuf,
    },
    /// An index from before stamps whose vectors could not be matched to this engine's embedding.
    Unstamped {
        data_dir: PathBuf,
    },
    /// The stamp cannot be read.
    Damaged(String),
    Io(std::io::Error),
    Store(StoreError),
}

/// The command that makes a folder readable again.
fn rebuild_command(data_dir: &Path) -> String {
    let dir = data_dir.display().to_string();
    let dir = if dir.contains(char::is_whitespace) {
        format!("\"{dir}\"")
    } else {
        dir
    };
    format!("corpus index <your slice config> --rebuild --data-dir {dir}")
}

impl fmt::Display for FormatError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let prefix = REFUSAL_PREFIX;
        match self {
            Self::TooNew { found, .. } => write!(
                f,
                "{prefix}this data folder has index format {found}, newer than the {INDEX_FORMAT} this engine reads, so \
                 it is left alone: update engineering-corpus (for example `uvx engineering-corpus@latest`), or use \
                 another --data-dir"
            ),
            Self::Rebuild { found, data_dir } => write!(
                f,
                "{prefix}this data folder has index format {found}, which this engine ({INDEX_FORMAT}) cannot migrate \
                 in place: re-embed it with `{}` (the clones stay; every chunk is embedded again)",
                rebuild_command(data_dir)
            ),
            Self::Embedding {
                found,
                expected,
                data_dir,
            } => write!(
                f,
                "{prefix}the index here was built with the embedding `{found}` and this engine embeds with \
                 `{expected}`, so its vectors cannot be searched correctly: re-embed it with `{}` (the clones stay; \
                 every chunk is embedded again)",
                rebuild_command(data_dir)
            ),
            Self::Unstamped { data_dir } => write!(
                f,
                "{prefix}this data folder holds an index made before format stamps, and its vectors could not be \
                 matched to this engine's embedding: re-embed it with `{}` (the clones stay; every chunk is embedded \
                 again)",
                rebuild_command(data_dir)
            ),
            Self::Damaged(what) => write!(
                f,
                "{prefix}{what}: delete that file to have the engine check the index again, or re-embed with \
                 `corpus index <your slice config> --rebuild`"
            ),
            Self::Io(err) => write!(f, "data folder: {err}"),
            Self::Store(err) => err.fmt(f),
        }
    }
}

impl std::error::Error for FormatError {}

impl From<std::io::Error> for FormatError {
    fn from(err: std::io::Error) -> Self {
        Self::Io(err)
    }
}

impl From<StoreError> for FormatError {
    fn from(err: StoreError) -> Self {
        Self::Store(err)
    }
}

/// The stamp in `data_dir`; None when there is none.
pub fn read_stamp(data_dir: &Path) -> Result<Option<Stamp>, FormatError> {
    let path = data_dir.join(STAMP_FILE);
    let text = match std::fs::read_to_string(&path) {
        Ok(text) => text,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(err) => return Err(err.into()),
    };
    let damaged = |what: &str| FormatError::Damaged(format!("{}: {what}", path.display()));
    let value: Value = serde_json::from_str(&text).map_err(|err| damaged(&err.to_string()))?;
    let number = |key: &str| value.get(key).and_then(Value::as_u64);
    Ok(Some(Stamp {
        format: number("format")
            .and_then(|n| u32::try_from(n).ok())
            .ok_or_else(|| damaged("no `format` number"))?,
        embedding: value
            .get("embedding")
            .and_then(Value::as_str)
            .ok_or_else(|| damaged("no `embedding` text"))?
            .to_owned(),
        dim: number("dim")
            .and_then(|n| usize::try_from(n).ok())
            .ok_or_else(|| damaged("no `dim` number"))?,
        engine: value
            .get("engine")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned(),
    }))
}

/// Writes the stamp through a temporary file and a rename, so a reader never sees half of it.
pub fn write_stamp(data_dir: &Path, stamp: &Stamp) -> Result<(), FormatError> {
    std::fs::create_dir_all(data_dir)?;
    let value = json!({
        "format": stamp.format,
        "embedding": stamp.embedding,
        "dim": stamp.dim,
        "engine": stamp.engine,
    });
    let text = serde_json::to_string_pretty(&value).map_err(|err| FormatError::Damaged(err.to_string()))?;
    let temp = data_dir.join(format!("{STAMP_FILE}.tmp"));
    std::fs::write(&temp, text + "\n")?;
    std::fs::rename(&temp, data_dir.join(STAMP_FILE))?;
    Ok(())
}

/// Writes the stamp of a folder that has none, after its first index; an existing stamp stays as it is.
pub fn ensure_stamp(data_dir: &Path, embedding: &str, dim: usize) -> Result<(), FormatError> {
    if read_stamp(data_dir)?.is_none() {
        write_stamp(data_dir, &Stamp::new(embedding, dim))?;
    }
    Ok(())
}

/// What to do with a folder: the pure decision, from its stamp, this engine's stamp and what the index looks like.
/// In-place migrations of older formats belong in the `found.format < INDEX_FORMAT` arm.
pub fn decide(
    data_dir: &Path,
    stamp: Option<&Stamp>,
    expected: &Stamp,
    index: &IndexFacts,
) -> Result<Verdict, FormatError> {
    let data_dir = data_dir.to_path_buf();
    let described = |stamp: &Stamp| format!("{} ({} dimensions)", stamp.embedding, stamp.dim);
    match stamp {
        Some(found) if found.format > INDEX_FORMAT => Err(FormatError::TooNew {
            found: found.format,
            data_dir,
        }),
        Some(found) if found.format < INDEX_FORMAT => Err(FormatError::Rebuild {
            found: found.format,
            data_dir,
        }),
        Some(found) if found.embedding != expected.embedding || found.dim != expected.dim => {
            Err(FormatError::Embedding {
                found: described(found),
                expected: described(expected),
                data_dir,
            })
        }
        Some(_) => Ok(Verdict::Current),
        None => match index.dim {
            None => Ok(Verdict::Fresh),
            Some(dim) if dim == expected.dim && index.proven => Ok(Verdict::Adopt),
            Some(_) => Err(FormatError::Unstamped { data_dir }),
        },
    }
}

/// The embed key of a stored chunk under `embedding`, worked out from what the table keeps of it: the same key the
/// indexer stored. Public so that tests can store chunks the way the indexer does.
pub fn sample_key(embedding: &str, repo: &str, path: &str, text: &str) -> String {
    embed_key(embedding, &embed(&chunk_header(repo, path), text))
}

async fn index_facts(store: &Store, embedding: &str) -> Result<IndexFacts, FormatError> {
    let dim = store.chunk_dim().await?;
    let samples = if dim.is_some() {
        store.chunk_samples(SAMPLE).await?
    } else {
        Vec::new()
    };
    let proven = !samples.is_empty()
        && samples
            .iter()
            .all(|sample| sample_key(embedding, &sample.repo, &sample.path, &sample.text) == sample.embed_key);
    Ok(IndexFacts { dim, proven })
}

/// Compares `data_dir` with this engine's embedding and, for an unstamped folder whose index is proven to be this
/// engine's, writes the stamp. Only an unstamped folder has its rows looked at; a stamped one costs one small file read.
pub async fn check(data_dir: &Path, store: &Store, embedding: &str) -> Result<Verdict, FormatError> {
    let expected = Stamp::new(embedding, store.dim());
    let stamp = read_stamp(data_dir)?;
    let index = if stamp.is_some() {
        IndexFacts {
            dim: None,
            proven: false,
        }
    } else {
        index_facts(store, embedding).await?
    };
    let verdict = decide(data_dir, stamp.as_ref(), &expected, &index)?;
    if verdict == Verdict::Adopt {
        write_stamp(data_dir, &expected)?;
    }
    Ok(verdict)
}

/// Drops the whole index and the stamp, for `corpus index --rebuild`. The registry and the clones stay; the stamp goes
/// last, so a stop half way leaves a folder with no index and no stamp, which reads as fresh.
pub async fn rebuild(data_dir: &Path, store: &Store) -> Result<(), FormatError> {
    store.drop_index().await?;
    match std::fs::remove_file(data_dir.join(STAMP_FILE)) {
        Err(err) if err.kind() != std::io::ErrorKind::NotFound => Err(err.into()),
        _ => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::{
        FormatError, INDEX_FORMAT, IndexFacts, REFUSAL_PREFIX, STAMP_FILE, Stamp, Verdict, decide, ensure_stamp,
        read_stamp, write_stamp,
    };
    use std::path::Path;

    const EMBEDDING: &str = "model@rev max 1024 tokens, pipeline 1";
    const DIR: &str = "/data/corpus";

    fn expected() -> Stamp {
        Stamp::new(EMBEDDING, 768)
    }

    fn stamp(format: u32, embedding: &str, dim: usize) -> Stamp {
        Stamp {
            format,
            embedding: embedding.to_owned(),
            dim,
            engine: "0.0.1".to_owned(),
        }
    }

    fn rows(dim: usize, proven: bool) -> IndexFacts {
        IndexFacts { dim: Some(dim), proven }
    }

    fn nothing() -> IndexFacts {
        IndexFacts {
            dim: None,
            proven: false,
        }
    }

    fn decided(stamp: Option<&Stamp>, index: &IndexFacts) -> Result<Verdict, FormatError> {
        decide(Path::new(DIR), stamp, &expected(), index)
    }

    #[test]
    fn a_matching_stamp_is_current_whatever_the_index_looks_like() {
        let found = stamp(INDEX_FORMAT, EMBEDDING, 768);
        assert!(matches!(decided(Some(&found), &nothing()), Ok(Verdict::Current)));
        assert!(matches!(decided(Some(&found), &rows(768, false)), Ok(Verdict::Current)));
    }

    #[test]
    fn a_folder_with_nothing_indexed_and_no_stamp_is_fresh() {
        assert!(matches!(decided(None, &nothing()), Ok(Verdict::Fresh)));
    }

    #[test]
    fn an_unstamped_index_proven_to_be_ours_is_adopted() {
        assert!(matches!(decided(None, &rows(768, true)), Ok(Verdict::Adopt)));
    }

    #[test]
    fn an_unstamped_index_not_proven_or_of_another_width_is_refused() {
        for index in [rows(768, false), rows(1024, true), rows(1024, false)] {
            let result = decided(None, &index);
            assert!(matches!(result, Err(FormatError::Unstamped { .. })), "{result:?}");
        }
    }

    #[test]
    fn a_newer_format_is_left_alone_and_says_to_update() {
        let found = stamp(INDEX_FORMAT + 1, EMBEDDING, 768);
        let Err(err) = decided(Some(&found), &nothing()) else {
            panic!("a newer format must be refused");
        };
        assert!(matches!(err, FormatError::TooNew { .. }));
        let message = err.to_string();
        assert!(
            message.contains("newer") && message.contains("update engineering-corpus"),
            "{message}"
        );
    }

    #[test]
    fn an_older_format_without_a_migration_says_to_rebuild() {
        let found = stamp(INDEX_FORMAT - 1, EMBEDDING, 768);
        let result = decided(Some(&found), &nothing());
        assert!(matches!(result, Err(FormatError::Rebuild { .. })), "{result:?}");
    }

    #[test]
    fn another_embedding_or_width_is_refused_with_the_command_to_run() {
        for found in [
            stamp(INDEX_FORMAT, "other-model", 768),
            stamp(INDEX_FORMAT, EMBEDDING, 1024),
        ] {
            let Err(err) = decided(Some(&found), &nothing()) else {
                panic!("another embedding must be refused");
            };
            assert!(matches!(err, FormatError::Embedding { .. }));
            let message = err.to_string();
            assert!(message.contains("--rebuild") && message.contains(DIR), "{message}");
        }
    }

    #[test]
    fn every_refusal_starts_with_the_prefix_and_names_a_way_out() {
        let dir = Path::new("/a folder/with space").to_path_buf();
        let refusals = [
            FormatError::TooNew {
                found: 9,
                data_dir: dir.clone(),
            },
            FormatError::Rebuild {
                found: 0,
                data_dir: dir.clone(),
            },
            FormatError::Embedding {
                found: "a".to_owned(),
                expected: "b".to_owned(),
                data_dir: dir.clone(),
            },
            FormatError::Unstamped { data_dir: dir },
            FormatError::Damaged("format.json: bad".to_owned()),
        ];
        for refusal in refusals {
            let message = refusal.to_string();
            assert!(message.starts_with(REFUSAL_PREFIX), "{message}");
            assert!(
                message.contains("--rebuild") || message.contains("update engineering-corpus"),
                "{message}"
            );
        }
        let spaced = FormatError::Unstamped {
            data_dir: Path::new("/a folder/with space").to_path_buf(),
        };
        assert!(spaced.to_string().contains("--data-dir \"/a folder/with space\""));
    }

    #[test]
    fn other_failures_do_not_pose_as_refusals() {
        let io = FormatError::Io(std::io::Error::other("disk gone"));
        assert!(!io.to_string().starts_with(REFUSAL_PREFIX));
    }

    #[test]
    fn a_stamp_round_trips_and_leaves_no_temporary_file() {
        let dir = tempfile::tempdir().expect("tempdir");
        assert_eq!(read_stamp(dir.path()).expect("no stamp yet"), None);
        let written = stamp(INDEX_FORMAT, EMBEDDING, 768);
        write_stamp(dir.path(), &written).expect("write");
        assert_eq!(read_stamp(dir.path()).expect("read"), Some(written));
        let names: Vec<String> = std::fs::read_dir(dir.path())
            .expect("list")
            .map(|entry| entry.expect("entry").file_name().to_string_lossy().into_owned())
            .collect();
        assert_eq!(names, [STAMP_FILE]);
    }

    #[test]
    fn a_damaged_stamp_is_named_not_guessed_at() {
        let dir = tempfile::tempdir().expect("tempdir");
        for text in [
            "",
            "not json",
            "{}",
            r#"{"format": "one", "embedding": "x", "dim": 3}"#,
            r#"{"format": 1, "dim": 3}"#,
        ] {
            std::fs::write(dir.path().join(STAMP_FILE), text).expect("write");
            let result = read_stamp(dir.path());
            assert!(matches!(result, Err(FormatError::Damaged(_))), "{text}: {result:?}");
            let message = result.expect_err("damaged").to_string();
            assert!(
                message.starts_with(REFUSAL_PREFIX) && message.contains(STAMP_FILE),
                "{message}"
            );
        }
    }

    #[test]
    fn ensure_stamp_writes_a_missing_stamp_and_keeps_an_existing_one() {
        let dir = tempfile::tempdir().expect("tempdir");
        ensure_stamp(dir.path(), EMBEDDING, 768).expect("first");
        assert_eq!(
            read_stamp(dir.path()).expect("read").map(|found| found.format),
            Some(INDEX_FORMAT)
        );
        let older = Stamp {
            engine: "0.0.0".to_owned(),
            ..expected()
        };
        write_stamp(dir.path(), &older).expect("write");
        ensure_stamp(dir.path(), "another embedding", 4).expect("second");
        assert_eq!(read_stamp(dir.path()).expect("read"), Some(older));
    }
}

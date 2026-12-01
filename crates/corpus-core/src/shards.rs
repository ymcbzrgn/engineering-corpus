//! Split embedding shards for remote GPU indexing.
//!
//! The hosting node prepares text chunks from its own clones and exports missing `(embed_key, embed_text)` pairs into
//! line-delimited JSON shards (`shard-NNNN.jsonl`). A rented GPU machine embeds each shard and writes a compact
//! versioned binary vector shard (`ECVEC01\0`), which returns to the node and merges into LanceDB by `embed_key`
//! (`SHA-256(profile + embed_text)`).
//!
//! Binary layout (`ECVEC01\0`, all multi-byte integers and floats little-endian):
//! - Header: 8-byte magic `b"ECVEC01\0"`, `dim: u32`, `profile_len: u32`, `profile: [u8; profile_len]` (UTF-8).
//! - Records: repeated `[embed_key: [u8; 32], vector: [f32; dim]]` (`32 + dim * 4` bytes each; 3,104 B at dim 768).
//!   Writes go to a sibling temporary file, flush and sync, then atomically rename into place.

use std::collections::{HashMap, HashSet};
use std::fmt;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use crate::embed::{EmbedError, TextEmbedder};

/// Versioned file header magic for binary vector shards.
pub const VECTOR_SHARD_MAGIC: &[u8; 8] = b"ECVEC01\0";
/// Length of a raw SHA-256 `embed_key` in bytes (64 lowercase hex characters).
const KEY_BYTES: usize = 32;
/// Upper bound on profile header length to reject corrupt files before allocating.
const MAX_PROFILE_BYTES: usize = 4_096;
/// Upper bound on vector dimensions accepted in shard headers.
const MAX_DIM: usize = 65_536;

#[derive(Debug)]
pub enum ShardError {
    Io {
        path: PathBuf,
        source: io::Error,
    },
    Format {
        path: PathBuf,
        message: String,
    },
    ProfileMismatch {
        path: PathBuf,
        expected: String,
        got: String,
    },
    DimMismatch {
        path: PathBuf,
        expected: usize,
        got: usize,
    },
    Embed(EmbedError),
}

impl fmt::Display for ShardError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io { path, source } => write!(f, "{}: {source}", path.display()),
            Self::Format { path, message } => write!(f, "{}: {message}", path.display()),
            Self::ProfileMismatch { path, expected, got } => write!(
                f,
                "{}: vector shard profile {got:?} does not match expected {expected:?}",
                path.display()
            ),
            Self::DimMismatch { path, expected, got } => write!(
                f,
                "{}: vector shard has {got} dimensions, expected {expected}",
                path.display()
            ),
            Self::Embed(err) => write!(f, "{err}"),
        }
    }
}

impl std::error::Error for ShardError {}

impl From<EmbedError> for ShardError {
    fn from(err: EmbedError) -> Self {
        Self::Embed(err)
    }
}

/// One exported chunk awaiting embedding in a `.jsonl` text shard.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TextChunk {
    pub embed_key: String,
    pub embed_text: String,
}

/// Summary returned by [`embed_shard_file`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct EmbedShardStats {
    /// Total rows read from the input `.jsonl` shard.
    pub total_rows: usize,
    /// Distinct `embed_key` entries embedded and written to the `.ecvec` shard.
    pub unique_embedded: usize,
}

/// Header metadata parsed from an `ECVEC01\0` vector shard.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VectorShardHeader {
    pub dim: usize,
    pub profile: String,
    pub records: u64,
}

/// Decodes a 64-character hexadecimal SHA-256 `embed_key` into 32 raw bytes.
pub fn decode_key_hex(hex: &str) -> Option<[u8; KEY_BYTES]> {
    let bytes = hex.as_bytes();
    if bytes.len() != KEY_BYTES * 2 {
        return None;
    }
    let mut out = [0u8; KEY_BYTES];
    for (slot, pair) in out.iter_mut().zip(bytes.chunks_exact(2)) {
        let hi = hex_nibble(pair[0])?;
        let lo = hex_nibble(pair[1])?;
        *slot = (hi << 4) | lo;
    }
    Some(out)
}

/// Encodes 32 raw key bytes as 64 lowercase hexadecimal characters.
pub fn encode_key_hex(bytes: &[u8; KEY_BYTES]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(KEY_BYTES * 2);
    for &byte in bytes {
        out.push(HEX[(byte >> 4) as usize] as char);
        out.push(HEX[(byte & 0x0f) as usize] as char);
    }
    out
}

fn hex_nibble(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        b'A'..=b'F' => Some(byte - b'A' + 10),
        _ => None,
    }
}

/// Reads all `(embed_key, embed_text)` rows from a JSONL text shard.
pub fn read_text_shard(path: &Path) -> Result<Vec<TextChunk>, ShardError> {
    let file = File::open(path).map_err(|source| ShardError::Io {
        path: path.to_path_buf(),
        source,
    })?;
    let reader = BufReader::new(file);
    let mut chunks = Vec::new();
    for (line_no, line) in reader.lines().enumerate() {
        let line = line.map_err(|source| ShardError::Io {
            path: path.to_path_buf(),
            source,
        })?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let value: serde_json::Value = serde_json::from_str(trimmed).map_err(|err| ShardError::Format {
            path: path.to_path_buf(),
            message: format!("line {}: invalid JSON: {err}", line_no + 1),
        })?;
        let embed_key = value
            .get("embed_key")
            .and_then(serde_json::Value::as_str)
            .ok_or_else(|| ShardError::Format {
                path: path.to_path_buf(),
                message: format!("line {}: missing string `embed_key`", line_no + 1),
            })?;
        if decode_key_hex(embed_key).is_none() {
            return Err(ShardError::Format {
                path: path.to_path_buf(),
                message: format!("line {}: `embed_key` is not 64 hex chars", line_no + 1),
            });
        }
        let embed_text = value
            .get("embed_text")
            .and_then(serde_json::Value::as_str)
            .ok_or_else(|| ShardError::Format {
                path: path.to_path_buf(),
                message: format!("line {}: missing string `embed_text`", line_no + 1),
            })?;
        chunks.push(TextChunk {
            embed_key: embed_key.to_ascii_lowercase(),
            embed_text: embed_text.to_owned(),
        });
    }
    Ok(chunks)
}

/// Writes `(embed_key, vector)` entries to `path` in `ECVEC01\0` format atomically via a sibling temp file.
pub fn write_vector_shard<K, V>(path: &Path, profile: &str, dim: usize, entries: &[(K, V)]) -> Result<usize, ShardError>
where
    K: AsRef<str>,
    V: AsRef<[f32]>,
{
    let dim_u32 = u32::try_from(dim).map_err(|_| ShardError::Format {
        path: path.to_path_buf(),
        message: format!("dimension {dim} overflows u32"),
    })?;
    if dim == 0 {
        return Err(ShardError::Format {
            path: path.to_path_buf(),
            message: "dimension must be positive".to_owned(),
        });
    }
    let profile_bytes = profile.as_bytes();
    if profile_bytes.is_empty() || profile_bytes.len() > MAX_PROFILE_BYTES {
        return Err(ShardError::Format {
            path: path.to_path_buf(),
            message: format!("profile length {} out of range", profile_bytes.len()),
        });
    }
    let profile_len = u32::try_from(profile_bytes.len()).expect("bounded by MAX_PROFILE_BYTES");
    if let Some(parent) = path.parent()
        && !parent.as_os_str().is_empty()
    {
        fs::create_dir_all(parent).map_err(|source| ShardError::Io {
            path: parent.to_path_buf(),
            source,
        })?;
    }
    let tmp_path = temp_sibling(path);
    let write_result = (|| -> Result<usize, ShardError> {
        let file = File::create(&tmp_path).map_err(|source| ShardError::Io {
            path: tmp_path.clone(),
            source,
        })?;
        let mut writer = BufWriter::with_capacity(256 * 1024, file);
        let io_err = |source| ShardError::Io {
            path: tmp_path.clone(),
            source,
        };
        writer.write_all(VECTOR_SHARD_MAGIC).map_err(io_err)?;
        writer.write_all(&dim_u32.to_le_bytes()).map_err(io_err)?;
        writer.write_all(&profile_len.to_le_bytes()).map_err(io_err)?;
        writer.write_all(profile_bytes).map_err(io_err)?;
        for (index, (key, vector)) in entries.iter().enumerate() {
            let key_bytes = decode_key_hex(key.as_ref()).ok_or_else(|| ShardError::Format {
                path: path.to_path_buf(),
                message: format!("entry {index}: invalid embed_key {:?}", key.as_ref()),
            })?;
            let values = vector.as_ref();
            if values.len() != dim {
                return Err(ShardError::DimMismatch {
                    path: path.to_path_buf(),
                    expected: dim,
                    got: values.len(),
                });
            }
            if !values.iter().all(|v| v.is_finite()) {
                return Err(ShardError::Format {
                    path: path.to_path_buf(),
                    message: format!("entry {index}: vector has NaN or infinite values"),
                });
            }
            writer.write_all(&key_bytes).map_err(io_err)?;
            for &value in values {
                writer.write_all(&value.to_le_bytes()).map_err(io_err)?;
            }
        }
        writer.flush().map_err(io_err)?;
        writer
            .into_inner()
            .map_err(|err| io_err(err.into_error()))?
            .sync_all()
            .map_err(io_err)?;
        fs::rename(&tmp_path, path).map_err(|source| ShardError::Io {
            path: path.to_path_buf(),
            source,
        })?;
        Ok(entries.len())
    })();
    if write_result.is_err() {
        let _ = fs::remove_file(&tmp_path);
    }
    write_result
}

fn temp_sibling(path: &Path) -> PathBuf {
    let mut name = path
        .file_name()
        .map(|s| s.to_os_string())
        .unwrap_or_else(|| "shard".into());
    name.push(format!(".tmp.{}", std::process::id()));
    path.with_file_name(name)
}

fn read_header(reader: &mut BufReader<File>, path: &Path) -> Result<(VectorShardHeader, u64), ShardError> {
    let io_err = |source| ShardError::Io {
        path: path.to_path_buf(),
        source,
    };
    let file_len = reader.get_ref().metadata().map_err(io_err)?.len();
    let mut fixed = [0u8; 16];
    reader.read_exact(&mut fixed).map_err(|err| ShardError::Format {
        path: path.to_path_buf(),
        message: format!("truncated header: {err}"),
    })?;
    if &fixed[0..8] != VECTOR_SHARD_MAGIC {
        return Err(ShardError::Format {
            path: path.to_path_buf(),
            message: format!("unrecognised shard magic {:?}", &fixed[0..8]),
        });
    }
    let dim = u32::from_le_bytes(fixed[8..12].try_into().expect("4 bytes")) as usize;
    let profile_len = u32::from_le_bytes(fixed[12..16].try_into().expect("4 bytes")) as usize;
    if dim == 0 || dim > MAX_DIM || profile_len == 0 || profile_len > MAX_PROFILE_BYTES {
        return Err(ShardError::Format {
            path: path.to_path_buf(),
            message: format!("invalid header fields: dim={dim}, profile_len={profile_len}"),
        });
    }
    let mut profile_bytes = vec![0u8; profile_len];
    reader
        .read_exact(&mut profile_bytes)
        .map_err(|err| ShardError::Format {
            path: path.to_path_buf(),
            message: format!("truncated profile header: {err}"),
        })?;
    let profile = String::from_utf8(profile_bytes).map_err(|err| ShardError::Format {
        path: path.to_path_buf(),
        message: format!("profile header is not UTF-8: {err}"),
    })?;
    let header_len = 16u64 + profile_len as u64;
    let record_bytes = KEY_BYTES as u64 + (dim as u64) * 4;
    let payload_len = file_len.saturating_sub(header_len);
    if !payload_len.is_multiple_of(record_bytes) {
        return Err(ShardError::Format {
            path: path.to_path_buf(),
            message: format!(
                "truncated shard payload: {payload_len} bytes is not a multiple of record size {record_bytes}"
            ),
        });
    }
    Ok((
        VectorShardHeader {
            dim,
            profile,
            records: payload_len / record_bytes,
        },
        record_bytes,
    ))
}

/// Inspects an `ECVEC01\0` shard's header without loading its vectors.
pub fn inspect_vector_shard(path: &Path) -> Result<VectorShardHeader, ShardError> {
    let file = File::open(path).map_err(|source| ShardError::Io {
        path: path.to_path_buf(),
        source,
    })?;
    let mut reader = BufReader::new(file);
    let (header, _) = read_header(&mut reader, path)?;
    Ok(header)
}

/// Reads every `(embed_key, vector)` from `path`, verifying its profile, dimension and finite values.
pub fn read_vector_shard(
    path: &Path,
    expected_profile: &str,
    expected_dim: usize,
) -> Result<HashMap<String, Vec<f32>>, ShardError> {
    read_vector_shard_matching(path, expected_profile, expected_dim, None)
}

/// Reads only vectors whose `embed_key` is in `wanted`, seeking past unwanted records to keep memory bounded.
pub fn read_vector_shard_filtered(
    path: &Path,
    expected_profile: &str,
    expected_dim: usize,
    wanted: &HashSet<[u8; KEY_BYTES]>,
) -> Result<HashMap<String, Vec<f32>>, ShardError> {
    if wanted.is_empty() {
        // Still validate the header so a mismatched shard fails loudly.
        let header = inspect_vector_shard(path)?;
        validate_header(path, &header, expected_profile, expected_dim)?;
        return Ok(HashMap::new());
    }
    read_vector_shard_matching(path, expected_profile, expected_dim, Some(wanted))
}

fn validate_header(
    path: &Path,
    header: &VectorShardHeader,
    expected_profile: &str,
    expected_dim: usize,
) -> Result<(), ShardError> {
    if header.dim != expected_dim {
        return Err(ShardError::DimMismatch {
            path: path.to_path_buf(),
            expected: expected_dim,
            got: header.dim,
        });
    }
    if header.profile != expected_profile {
        return Err(ShardError::ProfileMismatch {
            path: path.to_path_buf(),
            expected: expected_profile.to_owned(),
            got: header.profile.clone(),
        });
    }
    Ok(())
}

fn read_vector_shard_matching(
    path: &Path,
    expected_profile: &str,
    expected_dim: usize,
    wanted: Option<&HashSet<[u8; KEY_BYTES]>>,
) -> Result<HashMap<String, Vec<f32>>, ShardError> {
    let file = File::open(path).map_err(|source| ShardError::Io {
        path: path.to_path_buf(),
        source,
    })?;
    let mut reader = BufReader::with_capacity(256 * 1024, file);
    let (header, _) = read_header(&mut reader, path)?;
    validate_header(path, &header, expected_profile, expected_dim)?;

    let vec_bytes = header.dim * 4;
    let mut out = HashMap::with_capacity(wanted.map_or(header.records as usize, HashSet::len));
    let mut key_buf = [0u8; KEY_BYTES];
    let mut vec_buf = vec![0u8; vec_bytes];
    let io_err = |source| ShardError::Io {
        path: path.to_path_buf(),
        source,
    };

    for record_idx in 0..header.records {
        reader.read_exact(&mut key_buf).map_err(io_err)?;
        if let Some(filter) = wanted
            && !filter.contains(&key_buf)
        {
            reader.seek(SeekFrom::Current(vec_bytes as i64)).map_err(io_err)?;
            continue;
        }
        reader.read_exact(&mut vec_buf).map_err(io_err)?;
        let mut vector = Vec::with_capacity(header.dim);
        for chunk in vec_buf.chunks_exact(4) {
            let value = f32::from_le_bytes(chunk.try_into().expect("4 bytes"));
            if !value.is_finite() {
                return Err(ShardError::Format {
                    path: path.to_path_buf(),
                    message: format!("record {record_idx}: vector has NaN or infinite values"),
                });
            }
            vector.push(value);
        }
        out.insert(encode_key_hex(&key_buf), vector);
        if let Some(filter) = wanted
            && out.len() == filter.len()
        {
            break;
        }
    }
    Ok(out)
}

/// Loads only the vectors matching `missing_keys` from `shard_paths`, stopping once every key is found.
/// Validates every opened shard against `expected_profile` and `expected_dim`.
pub fn load_vectors_from_shards(
    shard_paths: &[PathBuf],
    expected_profile: &str,
    expected_dim: usize,
    missing_keys: &[String],
) -> Result<HashMap<String, Vec<f32>>, ShardError> {
    let mut remaining: HashSet<[u8; KEY_BYTES]> = missing_keys.iter().filter_map(|key| decode_key_hex(key)).collect();
    if remaining.is_empty() {
        return Ok(HashMap::new());
    }
    let mut found = HashMap::with_capacity(remaining.len());
    for shard_path in shard_paths {
        if remaining.is_empty() {
            break;
        }
        let batch = read_vector_shard_filtered(shard_path, expected_profile, expected_dim, &remaining)?;
        for (key, vector) in batch {
            if let Some(raw) = decode_key_hex(&key) {
                remaining.remove(&raw);
            }
            found.insert(key, vector);
        }
    }
    Ok(found)
}

/// Embeds all unique chunks in `input_jsonl` with `embedder` and writes `output_ecvec` atomically.
///
/// Identical `embed_key` rows within the shard are embedded once, and `embedder.embed_documents` sorts all unique
/// texts globally by token length so GPU padding stays under ~1%.
pub fn embed_shard_file(
    input_jsonl: &Path,
    output_ecvec: &Path,
    embedder: &mut impl TextEmbedder,
) -> Result<EmbedShardStats, ShardError> {
    let rows = read_text_shard(input_jsonl)?;
    let total_rows = rows.len();
    let profile = embedder.profile();
    let mut seen = HashSet::with_capacity(total_rows);
    let mut keys = Vec::with_capacity(total_rows);
    let mut texts = Vec::with_capacity(total_rows);
    for (idx, row) in rows.into_iter().enumerate() {
        let expected_key = crate::index::embed_key(profile, &row.embed_text);
        if row.embed_key != expected_key {
            return Err(ShardError::Format {
                path: input_jsonl.to_path_buf(),
                message: format!(
                    "row {}: embed_key {} does not match profile+text digest {expected_key}",
                    idx + 1,
                    row.embed_key
                ),
            });
        }
        if seen.insert(row.embed_key.clone()) {
            keys.push(row.embed_key);
            texts.push(row.embed_text);
        }
    }
    let vectors = if texts.is_empty() {
        Vec::new()
    } else {
        embedder.embed_documents(&texts)?
    };
    if vectors.len() != keys.len() {
        return Err(ShardError::Format {
            path: output_ecvec.to_path_buf(),
            message: format!(
                "embedder returned {} vectors for {} unique chunks",
                vectors.len(),
                keys.len()
            ),
        });
    }
    let pairs: Vec<(&str, &[f32])> = keys
        .iter()
        .zip(&vectors)
        .map(|(k, v)| (k.as_str(), v.as_slice()))
        .collect();
    write_vector_shard(output_ecvec, embedder.profile(), embedder.dim(), &pairs)?;
    Ok(EmbedShardStats {
        total_rows,
        unique_embedded: keys.len(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::index::embed_key;

    struct FakeEmbedder {
        profile: String,
        dim: usize,
        calls: usize,
    }

    impl TextEmbedder for FakeEmbedder {
        fn dim(&self) -> usize {
            self.dim
        }

        fn max_tokens(&self) -> usize {
            1024
        }

        fn count_tokens(&self, text: &str) -> Result<usize, EmbedError> {
            Ok(text.split_whitespace().count().max(1))
        }

        fn embed_documents(&mut self, texts: &[String]) -> Result<Vec<Vec<f32>>, EmbedError> {
            self.calls += 1;
            Ok(texts
                .iter()
                .map(|t| {
                    let b = t.bytes().fold(0u32, |acc, x| acc.wrapping_add(u32::from(x)));
                    (0..self.dim).map(|i| ((b + i as u32) as f32) * 0.001).collect()
                })
                .collect())
        }

        fn embed_query(&mut self, query: &str) -> Result<Vec<f32>, EmbedError> {
            Ok(self.embed_documents(&[query.to_owned()])?.pop().unwrap())
        }

        fn profile(&self) -> &str {
            &self.profile
        }
    }

    #[test]
    fn binary_vector_shard_round_trips_and_filters() {
        let dir = tempfile::tempdir().expect("tempdir");
        let path = dir.path().join("shard-0000.ecvec");
        let profile = "test-model@abc/fp32 max 1024 tokens, pipeline 1";
        let k1 = embed_key(profile, "chunk one");
        let k2 = embed_key(profile, "chunk two");
        let v1 = vec![0.25_f32, -0.5, 0.75, 1.0];
        let v2 = vec![-1.0_f32, 0.0, 0.125, 0.5];

        let written = write_vector_shard(&path, profile, 4, &[(&k1, &v1), (&k2, &v2)]).expect("write");
        assert_eq!(written, 2);

        let header = inspect_vector_shard(&path).expect("inspect");
        assert_eq!(header.dim, 4);
        assert_eq!(header.profile, profile);
        assert_eq!(header.records, 2);

        let all = read_vector_shard(&path, profile, 4).expect("read all");
        assert_eq!(all.get(&k1), Some(&v1));
        assert_eq!(all.get(&k2), Some(&v2));

        let wanted: HashSet<[u8; 32]> = [decode_key_hex(&k2).expect("hex")].into_iter().collect();
        let filtered = read_vector_shard_filtered(&path, profile, 4, &wanted).expect("filtered");
        assert_eq!(filtered.len(), 1);
        assert_eq!(filtered.get(&k2), Some(&v2));
    }

    #[test]
    fn vector_shard_rejects_profile_dim_magic_and_truncation_errors() {
        let dir = tempfile::tempdir().expect("tempdir");
        let path = dir.path().join("shard.ecvec");
        let profile = "model@v1";
        let key = embed_key(profile, "hello");
        write_vector_shard(&path, profile, 4, &[(&key, &[1.0_f32, 2.0, 3.0, 4.0])]).expect("write");

        assert!(matches!(
            read_vector_shard(&path, "model@v2", 4),
            Err(ShardError::ProfileMismatch { .. })
        ));
        assert!(matches!(
            read_vector_shard(&path, profile, 8),
            Err(ShardError::DimMismatch { .. })
        ));

        let mut bytes = fs::read(&path).expect("read raw");
        bytes.pop();
        let truncated = dir.path().join("truncated.ecvec");
        fs::write(&truncated, &bytes).expect("write truncated");
        assert!(matches!(
            read_vector_shard(&truncated, profile, 4),
            Err(ShardError::Format { .. })
        ));

        let bad_magic = dir.path().join("bad_magic.ecvec");
        fs::write(&bad_magic, b"ECVEC99\x000000000000000000").expect("write bad magic");
        assert!(matches!(
            read_vector_shard(&bad_magic, profile, 4),
            Err(ShardError::Format { .. })
        ));
    }

    #[test]
    fn embed_shard_file_deduplicates_keys_and_writes_atomically() {
        let dir = tempfile::tempdir().expect("tempdir");
        let profile = "fake@1";
        let k1 = embed_key(profile, "alpha");
        let k2 = embed_key(profile, "beta");
        let input = dir.path().join("shard-0000.jsonl");
        let output = dir.path().join("shard-0000.ecvec");
        let content = format!(
            "{{\"embed_key\":\"{k1}\",\"embed_text\":\"alpha\"}}\n\
             {{\"embed_key\":\"{k2}\",\"embed_text\":\"beta\"}}\n\
             {{\"embed_key\":\"{k1}\",\"embed_text\":\"alpha\"}}\n"
        );
        fs::write(&input, content).expect("write jsonl");

        let mut embedder = FakeEmbedder {
            profile: profile.to_owned(),
            dim: 4,
            calls: 0,
        };
        let stats = embed_shard_file(&input, &output, &mut embedder).expect("embed shard");
        assert_eq!(stats.total_rows, 3);
        assert_eq!(stats.unique_embedded, 2);
        assert_eq!(embedder.calls, 1);

        let loaded = read_vector_shard(&output, profile, 4).expect("read output");
        assert_eq!(loaded.len(), 2);
        assert_eq!(loaded[&k1], embedder.embed_query("alpha").expect("q"));
        assert_eq!(loaded[&k2], embedder.embed_query("beta").expect("q"));

        // A shard whose embed_key does not match SHA-256(profile + embed_text) is rejected.
        let tampered = dir.path().join("tampered.jsonl");
        fs::write(
            &tampered,
            format!("{{\"embed_key\":\"{k1}\",\"embed_text\":\"beta\"}}\n"),
        )
        .expect("write");
        assert!(matches!(
            embed_shard_file(&tampered, &dir.path().join("tampered.ecvec"), &mut embedder),
            Err(ShardError::Format { .. })
        ));
    }
}

//! Greps the text files of a bare clone at a pinned commit: the matches behind `corpus_grep`.
//! It uses the regex engine ripgrep runs on over git blobs, with no working tree.

use std::collections::HashMap;
use std::fmt;
use std::path::Path;

use gix::objs::tree::EntryKind;
use gix::prelude::FindExt;
use regex::RegexBuilder;

use crate::git::validate_commit;
use crate::read::{MAX_READ_BYTES, NOT_RECORDED};

/// A longer line is cut in its match, so one minified line cannot fill the answer.
pub const MAX_LINE_CHARS: usize = 300;
/// The compiled pattern may use at most this many bytes (regex's size limit), so a hostile pattern stays cheap.
const PATTERN_SIZE_LIMIT: usize = 1 << 20;
/// A NUL byte in this many leading bytes marks a file as binary, as in the walk.
const BINARY_SNIFF_BYTES: usize = 8 * 1024;

/// The files `grep` may search: every path the index scanned, with its masked text when it masked a secret in
/// it. A file not here was never scanned.
pub type Scanned = HashMap<String, Option<String>>;

#[derive(Debug)]
pub struct GrepMatch {
    pub path: String,
    /// 1-based, counted as the chunker counts lines.
    pub line: u32,
    pub text: String,
}

#[derive(Debug)]
pub struct GrepReport {
    /// In path order, then line order.
    pub matches: Vec<GrepMatch>,
    /// Text files that were searched; binary, non-UTF-8 and over-limit files are not.
    pub files_searched: usize,
    /// Text files left out because the index never scanned them for secrets.
    pub files_not_scanned: usize,
    /// The match limit stopped the search before the end of the tree.
    pub truncated: bool,
}

#[derive(Debug)]
pub enum GrepError {
    InvalidPattern(String),
    InvalidCommit(String),
    /// The index holds no record of which files it scanned at this commit.
    NotRecorded,
    Git(gix::Error),
}

impl fmt::Display for GrepError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidPattern(reason) => write!(f, "invalid pattern: {reason}"),
            Self::InvalidCommit(commit) => write!(f, "not a full commit id: {commit:?}"),
            Self::NotRecorded => f.write_str(NOT_RECORDED),
            Self::Git(err) => write!(f, "cannot read the git tree: {err}"),
        }
    }
}

impl std::error::Error for GrepError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Git(err) => Some(err),
            _ => None,
        }
    }
}

impl From<gix::Error> for GrepError {
    fn from(err: gix::Error) -> Self {
        Self::Git(err)
    }
}

/// Lines matching `pattern` in the `scanned` files of `commit`, at most `max_matches`, only under `path_prefix` if
/// given. A file with masked text is searched in it, so a pattern cannot test a secret; files never scanned are left
/// out and counted.
pub fn grep(
    repo_dir: &Path,
    commit: &str,
    pattern: &str,
    path_prefix: Option<&str>,
    case_insensitive: bool,
    max_matches: usize,
    scanned: &Scanned,
) -> Result<GrepReport, GrepError> {
    let regex = RegexBuilder::new(pattern)
        .case_insensitive(case_insensitive)
        .size_limit(PATTERN_SIZE_LIMIT)
        .build()
        .map_err(|err| GrepError::InvalidPattern(err.to_string()))?;
    validate_commit(commit).map_err(|_| GrepError::InvalidCommit(commit.to_owned()))?;
    let id = gix::ObjectId::from_hex(commit.as_bytes()).map_err(|_| GrepError::InvalidCommit(commit.to_owned()))?;
    let repo = gix::open(repo_dir)?;
    let tree = repo.find_commit(id)?.tree()?;
    let mut recorder = gix::traverse::tree::Recorder::default();
    tree.traverse().breadthfirst(&mut recorder)?;
    let mut files: Vec<_> = recorder
        .records
        .iter()
        .filter(|entry| matches!(entry.mode.kind(), EntryKind::Blob | EntryKind::BlobExecutable))
        .collect();
    files.sort_by(|a, b| a.filepath.cmp(&b.filepath));

    let mut report = GrepReport {
        matches: Vec::new(),
        files_searched: 0,
        files_not_scanned: 0,
        truncated: false,
    };
    let mut buf = Vec::new();
    for entry in files {
        let Ok(path) = std::str::from_utf8(&entry.filepath) else {
            continue;
        };
        if path_prefix.is_some_and(|prefix| !path.starts_with(prefix)) {
            continue;
        }
        let text = match scanned.get(path) {
            Some(Some(masked)) => masked.as_str(),
            Some(None) => match blob_text(&repo, entry.oid, &mut buf)? {
                Some(text) => text,
                None => continue,
            },
            None => {
                report.files_not_scanned += usize::from(blob_text(&repo, entry.oid, &mut buf)?.is_some());
                continue;
            }
        };
        report.files_searched += 1;
        for (index, line) in text.lines().enumerate() {
            if !regex.is_match(line) {
                continue;
            }
            if report.matches.len() == max_matches {
                report.truncated = true;
                return Ok(report);
            }
            report.matches.push(GrepMatch {
                path: path.to_owned(),
                line: u32::try_from(index + 1).unwrap_or(u32::MAX),
                text: clip(line),
            });
        }
    }
    Ok(report)
}

/// The blob's text; None when it is over the read limit, binary or not UTF-8.
fn blob_text<'b>(
    repo: &gix::Repository,
    oid: gix::ObjectId,
    buf: &'b mut Vec<u8>,
) -> Result<Option<&'b str>, GrepError> {
    if repo.find_header(oid)?.size() > MAX_READ_BYTES {
        return Ok(None);
    }
    let data = repo.objects.find_blob(&oid, buf)?.data;
    if data[..data.len().min(BINARY_SNIFF_BYTES)].contains(&0) {
        return Ok(None);
    }
    Ok(std::str::from_utf8(data).ok())
}

fn clip(line: &str) -> String {
    match line.char_indices().nth(MAX_LINE_CHARS) {
        Some((cut, _)) => format!("{} …", &line[..cut]),
        None => line.to_owned(),
    }
}

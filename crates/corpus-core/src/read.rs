//! Reads one file of a bare clone at a pinned commit: the text behind `corpus_read`.

use std::fmt;
use std::path::Path;

use gix::objs::tree::EntryKind;
use gix::prelude::FindExt;

use crate::git::validate_commit;
use crate::walk::FileBlob;

/// Why nothing of a repo is served until it is indexed again.
pub(crate) const NOT_RECORDED: &str = "the index holds no record of which files of this repo it scanned for secrets at \
     this commit (it was indexed before that, or at another commit); index the repo again";
/// Larger files are refused; their permalink still opens them on GitHub. Not below the walk's source cap, so a file
/// the walk keeps can be read, and below the secret scanner's limit (`secrets.rs`), so a file that can be read was
/// scanned whole.
pub const MAX_READ_BYTES: u64 = 2_000_000;
const _: () = assert!(MAX_READ_BYTES >= crate::walk::MAX_SOURCE_FILE_BYTES);
/// A NUL byte in this many leading bytes marks a file as binary, as in the walk.
const BINARY_SNIFF_BYTES: usize = 8 * 1024;
const MAX_PATH_BYTES: usize = 4096;

#[derive(Debug)]
pub struct FileText {
    pub blob_sha: String,
    pub text: String,
}

#[derive(Debug)]
pub enum ReadError {
    InvalidPath(String),
    InvalidCommit(String),
    NotFound(String),
    NotAFile(String),
    TooLarge(u64),
    Binary,
    NotUtf8,
    /// A file the secret scan never saw.
    NotScanned(String),
    /// The index holds no record of which files it scanned at this commit.
    NotRecorded,
    Git(gix::Error),
}

impl fmt::Display for ReadError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidPath(path) => write!(f, "invalid path {path:?}: give a repo-relative path such as src/lib.rs"),
            Self::InvalidCommit(commit) => write!(f, "not a full commit id: {commit:?}"),
            Self::NotFound(path) => write!(f, "no file {path:?} at this commit"),
            Self::NotAFile(path) => write!(f, "{path:?} is a directory, symlink or submodule, not a file"),
            Self::TooLarge(bytes) => write!(
                f,
                "the file has {bytes} bytes, over the {MAX_READ_BYTES}-byte limit; open its permalink instead"
            ),
            Self::Binary => f.write_str("the file is binary"),
            Self::NotUtf8 => f.write_str("the file is not UTF-8 text"),
            Self::NotScanned(path) => write!(
                f,
                "{path:?} was never scanned for secrets, so it is not served; open it on GitHub instead"
            ),
            Self::NotRecorded => f.write_str(NOT_RECORDED),
            Self::Git(err) => write!(f, "cannot read the git object: {err}"),
        }
    }
}

impl std::error::Error for ReadError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Git(err) => Some(err),
            _ => None,
        }
    }
}

impl From<gix::Error> for ReadError {
    fn from(err: gix::Error) -> Self {
        Self::Git(err)
    }
}

/// The text of `path` in the tree of `commit`, from the repository at `repo_dir` (bare or not).
pub fn read_file(repo_dir: &Path, commit: &str, path: &str) -> Result<FileText, ReadError> {
    let id = commit_id(commit)?;
    let repo = gix::open(repo_dir)?;
    let tree = repo.find_commit(id)?.tree()?;
    read_in_tree(&repo, &tree, path)
}

/// Every file of `paths` that `read_file` would give at `commit`, in order, until the next text would pass `budget`
/// bytes in all. A file it would refuse (binary, too large, not UTF-8, missing) is left out.
pub fn read_texts(repo_dir: &Path, commit: &str, paths: &[&str], budget: usize) -> Result<Vec<FileBlob>, ReadError> {
    let id = commit_id(commit)?;
    let repo = gix::open(repo_dir)?;
    let tree = repo.find_commit(id)?.tree()?;
    let mut texts = Vec::new();
    let mut used = 0;
    for path in paths {
        let file = match read_in_tree(&repo, &tree, path) {
            Ok(file) => file,
            Err(ReadError::Git(err)) => return Err(ReadError::Git(err)),
            Err(_) => continue,
        };
        used += file.text.len();
        if used > budget {
            break;
        }
        texts.push(FileBlob {
            path: (*path).to_owned(),
            blob_sha: file.blob_sha,
            text: file.text,
        });
    }
    Ok(texts)
}

fn commit_id(commit: &str) -> Result<gix::ObjectId, ReadError> {
    validate_commit(commit).map_err(|_| ReadError::InvalidCommit(commit.to_owned()))?;
    gix::ObjectId::from_hex(commit.as_bytes()).map_err(|_| ReadError::InvalidCommit(commit.to_owned()))
}

fn read_in_tree(repo: &gix::Repository, tree: &gix::Tree<'_>, path: &str) -> Result<FileText, ReadError> {
    if !is_safe_path(path) {
        return Err(ReadError::InvalidPath(path.to_owned()));
    }
    let Some(entry) = tree.lookup_entry_by_path(path)? else {
        return Err(ReadError::NotFound(path.to_owned()));
    };
    if !matches!(entry.mode().kind(), EntryKind::Blob | EntryKind::BlobExecutable) {
        return Err(ReadError::NotAFile(path.to_owned()));
    }
    let oid = entry.object_id();
    let size = repo.find_header(oid)?.size();
    if size > MAX_READ_BYTES {
        return Err(ReadError::TooLarge(size));
    }
    let mut buf = Vec::new();
    let data = repo.objects.find_blob(&oid, &mut buf)?.data;
    if data[..data.len().min(BINARY_SNIFF_BYTES)].contains(&0) {
        return Err(ReadError::Binary);
    }
    let text = std::str::from_utf8(data).map_err(|_| ReadError::NotUtf8)?;
    Ok(FileText {
        blob_sha: oid.to_string(),
        text: text.to_owned(),
    })
}

/// A repo-relative path made of plain components: no leading slash, no `.` or `..`, no empty parts, no NUL.
pub(crate) fn is_safe_path(path: &str) -> bool {
    !path.is_empty()
        && path.len() <= MAX_PATH_BYTES
        && !path.contains('\0')
        && path
            .split('/')
            .all(|part| !part.is_empty() && part != "." && part != "..")
}

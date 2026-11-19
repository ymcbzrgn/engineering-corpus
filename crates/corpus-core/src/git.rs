//! Shallow bare clones and updates through the git CLI.
//!
//! git runs without a shell and with terminal prompts off. Every value sits where git cannot read it as
//! an option: the URL after `--`, the branch as `--branch=<b>` or inside a refspec.

use std::collections::HashMap;
use std::fmt;
use std::path::{Path, PathBuf};
use std::process::Command;

#[derive(Debug)]
pub enum GitError {
    /// The branch name is not a plain ref name; it could be read as a git option.
    InvalidBranch(String),
    /// The commit id is not 40 lowercase hex digits.
    InvalidCommit(String),
    /// git could not be started.
    Spawn(std::io::Error),
    /// A clone directory could not be cleared or moved into place.
    Io(std::io::Error),
    /// git ran and failed.
    Failed {
        command: &'static str,
        code: Option<i32>,
        stderr: String,
    },
}

impl fmt::Display for GitError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidBranch(branch) => write!(f, "unsafe branch name: {branch:?}"),
            Self::InvalidCommit(commit) => write!(f, "not a full commit id: {commit:?}"),
            Self::Spawn(err) => write!(f, "cannot run git: {err}"),
            Self::Io(err) => write!(f, "clone directory: {err}"),
            Self::Failed {
                command,
                code: Some(code),
                stderr,
            } => write!(f, "{command} exited with {code}: {stderr}"),
            Self::Failed {
                command,
                code: None,
                stderr,
            } => write!(f, "{command} was killed by a signal: {stderr}"),
        }
    }
}

impl std::error::Error for GitError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Spawn(err) | Self::Io(err) => Some(err),
            _ => None,
        }
    }
}

/// Shallow bare clone of one branch: `git clone --bare --depth 1 --branch=<branch> -- <url> <dir>.partial`,
/// renamed to `dir` once complete. A clone killed half way therefore never leaves a broken repo at `dir`.
pub fn clone_bare(url: &str, branch: &str, dir: &Path) -> Result<(), GitError> {
    validate_branch(branch)?;
    let partial = partial_dir(dir);
    // Left behind by a clone that was killed before git could clean up.
    if partial.exists() {
        std::fs::remove_dir_all(&partial).map_err(GitError::Io)?;
    }
    let mut cmd = git();
    cmd.args(["clone", "--quiet", "--bare", "--depth", "1"])
        .arg(format!("--branch={branch}"))
        .arg("--")
        .arg(url)
        .arg(&partial);
    run(cmd, "git clone")?;
    std::fs::rename(&partial, dir).map_err(GitError::Io)
}

/// Where a clone is made before it is renamed to `dir`.
fn partial_dir(dir: &Path) -> PathBuf {
    let mut partial = dir.as_os_str().to_owned();
    partial.push(".partial");
    PathBuf::from(partial)
}

/// Deletes the clone at `dir`, and the half-made one a killed clone left beside it. A clone that is not there is
/// already removed.
pub fn remove_clone(dir: &Path) -> Result<(), GitError> {
    for path in [dir.to_path_buf(), partial_dir(dir)] {
        std::fs::remove_dir_all(&path)
            .or_else(|err| match err.kind() {
                std::io::ErrorKind::NotFound => Ok(()),
                _ => Err(err),
            })
            .map_err(GitError::Io)?;
    }
    Ok(())
}

/// Fetches the newest commit of `branch` into a bare clone and points HEAD at it, so a changed default branch
/// is followed too.
pub fn update(dir: &Path, branch: &str) -> Result<(), GitError> {
    validate_branch(branch)?;
    let mut fetch = git_dir(dir);
    fetch
        .args(["fetch", "--quiet", "--depth", "1", "origin"])
        // The leading `+` lets the shallow history be replaced.
        .arg(format!("+refs/heads/{branch}:refs/heads/{branch}"));
    run(fetch, "git fetch")?;
    let mut head = git_dir(dir);
    head.args(["symbolic-ref", "HEAD"]).arg(format!("refs/heads/{branch}"));
    run(head, "git symbolic-ref")
}

/// Points `branch`, and so HEAD, of a bare clone at exactly `commit`, fetching it first. The bake-off pins every repo
/// this way, so all arms see the same tree. `update` moves the branch back to the tip, so pin after every update.
pub fn pin(dir: &Path, branch: &str, commit: &str) -> Result<(), GitError> {
    validate_branch(branch)?;
    validate_commit(commit)?;
    let mut fetch = git_dir(dir);
    fetch.args(["fetch", "--quiet", "--depth", "1", "origin", commit]);
    run(fetch, "git fetch")?;
    let mut set = git_dir(dir);
    set.arg("update-ref").arg(format!("refs/heads/{branch}")).arg(commit);
    run(set, "git update-ref")
}

/// A version tag upstream and the commit it points at.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VersionTag {
    pub tag: String,
    pub commit: String,
}

/// The newest version tag on the clone's origin, from `git ls-remote --tags origin`: no API quota, and it works on
/// depth-1 clones. A tag can exist without a GitHub release, and the other way round only on GitHub's side, so this
/// reads tags, not releases. Only plain release versions count (`v1.2.3`, `1.2`): pre-releases (`v2.0.0-rc1`, `3.0b2`) and other
/// names (`pkg@1.0`, `nightly`) are left out, and versions compare by number, so `v1.10.0` comes after `v1.9.0`. An
/// annotated tag's commit is its peeled `^{}` line, as `NousResearch/hermes-agent@801a902`
/// `hermes_cli/source_releases.py` (MIT) reads it. None when origin has no version tag.
pub fn newest_tag(dir: &Path) -> Result<Option<VersionTag>, GitError> {
    let mut list = git_dir(dir);
    list.args(["ls-remote", "--tags", "origin"]);
    let stdout = output(list, "git ls-remote")?;
    let stdout = String::from_utf8_lossy(&stdout);
    let mut direct = HashMap::new();
    let mut peeled = HashMap::new();
    for line in stdout.lines() {
        let Some((commit, name)) = line
            .split_once('\t')
            .and_then(|(commit, reference)| Some((commit, reference.strip_prefix("refs/tags/")?)))
        else {
            continue;
        };
        if validate_commit(commit).is_err() {
            continue;
        }
        match name.strip_suffix("^{}") {
            Some(tag) => peeled.insert(tag, commit),
            None => direct.insert(name, commit),
        };
    }
    let newest = direct
        .iter()
        .filter_map(|(tag, commit)| Some((release_version(tag)?, *tag, *commit)))
        .max();
    Ok(newest.map(|(_, tag, commit)| VersionTag {
        tag: tag.to_owned(),
        commit: peeled.get(tag).copied().unwrap_or(commit).to_owned(),
    }))
}

/// The numbers of a plain release version (`v1.2.3` and `1.2.3` give `[1, 2, 3]`); None for any other tag name.
fn release_version(tag: &str) -> Option<Vec<u64>> {
    let digits = tag.strip_prefix('v').unwrap_or(tag);
    digits
        .split('.')
        .map(|part| {
            let plain = !part.is_empty() && part.len() <= 9 && part.bytes().all(|b| b.is_ascii_digit());
            plain.then(|| part.parse().ok()).flatten()
        })
        .collect()
}

/// A full commit id: 40 lowercase hex digits, so it can never be read as an option or a ref expression.
pub fn validate_commit(commit: &str) -> Result<(), GitError> {
    let hex = |b: u8| b.is_ascii_digit() || (b'a'..=b'f').contains(&b);
    if commit.len() == 40 && commit.bytes().all(hex) {
        Ok(())
    } else {
        Err(GitError::InvalidCommit(commit.to_owned()))
    }
}

/// The same rules as the Python intake: a conservative subset of `git check-ref-format`.
pub fn validate_branch(branch: &str) -> Result<(), GitError> {
    let plain = |c: char| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '/' | '-');
    let safe = !branch.is_empty()
        && branch.len() <= 255
        && branch.chars().all(plain)
        && !branch.starts_with(['-', '/', '.'])
        && !branch.ends_with(['/', '.'])
        && !branch.ends_with(".lock")
        && !branch.contains("..")
        && !branch.contains("//")
        && !branch.contains("/.")
        && branch != "HEAD";
    if safe {
        Ok(())
    } else {
        Err(GitError::InvalidBranch(branch.to_owned()))
    }
}

fn git() -> Command {
    let mut cmd = Command::new("git");
    cmd.env("GIT_TERMINAL_PROMPT", "0");
    cmd
}

/// git on exactly the repository at `dir`. Unlike `-C`, `--git-dir` never falls back to a repository above it.
fn git_dir(dir: &Path) -> Command {
    let mut cmd = git();
    cmd.arg("--git-dir").arg(dir);
    cmd
}

fn run(cmd: Command, command: &'static str) -> Result<(), GitError> {
    output(cmd, command).map(|_| ())
}

/// What git wrote to stdout, or the failure with its stderr.
fn output(mut cmd: Command, command: &'static str) -> Result<Vec<u8>, GitError> {
    let out = cmd.output().map_err(GitError::Spawn)?;
    if out.status.success() {
        return Ok(out.stdout);
    }
    Err(GitError::Failed {
        command,
        code: out.status.code(),
        stderr: String::from_utf8_lossy(&out.stderr).trim().to_owned(),
    })
}

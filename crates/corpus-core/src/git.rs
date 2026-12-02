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

/// Keep a bare copy of the local repository's committed HEAD, including a detached HEAD.
pub fn snapshot_local(source: &Path, dir: &Path) -> Result<(), GitError> {
    let source = source.canonicalize().map_err(GitError::Io)?;
    if !source.is_dir() {
        return Err(GitError::Io(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "the local Git source must be a directory",
        )));
    }
    let partial = partial_dir(dir);
    let existing = gix::open(dir).is_ok();
    let destination = if existing { dir } else { partial.as_path() };
    if !existing {
        remove_clone(dir)?;
        let mut init = local_git();
        init.args(["-c", "init.templateDir=", "init", "--bare", "--quiet", "--"])
            .arg(destination);
        run(init, "git init")?;
    }
    let mut fetch = local_git();
    fetch
        .arg("--git-dir")
        .arg(destination)
        .args([
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-recurse-submodules",
            "--no-auto-maintenance",
            "--depth=1",
            "--",
        ])
        .arg(source)
        .arg("+HEAD:refs/heads/corpus");
    run(fetch, "git fetch local HEAD")?;
    if !existing {
        let mut head = local_git();
        head.arg("--git-dir")
            .arg(destination)
            .args(["symbolic-ref", "HEAD", "refs/heads/corpus"]);
        run(head, "git symbolic-ref")?;
        std::fs::rename(&partial, dir).map_err(GitError::Io)?;
    }
    Ok(())
}

fn local_git() -> Command {
    let mut cmd = git();
    cmd.env("GIT_ALLOW_PROTOCOL", "file")
        .env("GIT_CONFIG_GLOBAL", if cfg!(windows) { "NUL" } else { "/dev/null" })
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_NO_LAZY_FETCH", "1")
        .env_remove("GIT_CONFIG_PARAMETERS")
        .env_remove("GIT_CONFIG_COUNT")
        .env_remove("GIT_DIR")
        .env_remove("GIT_COMMON_DIR")
        .env_remove("GIT_WORK_TREE")
        .env_remove("GIT_OBJECT_DIRECTORY")
        .env_remove("GIT_ALTERNATE_OBJECT_DIRECTORIES");
    cmd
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

/// A program that always fails, as git's `GIT_ASKPASS`: a login is asked of it and it gives none.
const FAILING_ASKPASS: &str = "false";

/// What a failure that git reports as a missing login gets added to it.
const PUBLIC_ONLY: &str = "the engine clones with no credentials, so a repository must be public to be indexed; \
    a private repository, or one that does not exist, fails here";

/// git that cannot log in. The engine indexes public repositories only, and it reads them as anyone could: an empty
/// `credential.helper` resets the list, so no helper of the user's or the system's runs (the keychain, Git Credential
/// Manager, `gh auth setup-git`); `GIT_ASKPASS` names a program that fails, so an askpass in the environment (VS Code
/// sets one) is not asked either; and prompts are off. A private repository the user can read therefore fails to clone
/// instead of being read with their own access. A URL rewrite in their gitconfig (`insteadOf` to ssh) is not reset.
fn git() -> Command {
    let mut cmd = Command::new("git");
    cmd.args(["-c", "credential.helper="])
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("GIT_ASKPASS", FAILING_ASKPASS);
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

/// Whether git's stderr says it was refused for want of a login: prompts are off and no helper answers, so a private
/// repository fails as `could not read Username` (GitHub asks anonymous readers to log in for a private repository and for a
/// missing one alike), and one that rejects what it was given as `Authentication failed` or `Repository not found`.
fn asks_for_login(stderr: &str) -> bool {
    [
        "could not read Username",
        "could not read Password",
        "Authentication failed",
        "Repository not found",
    ]
    .iter()
    .any(|sign| stderr.contains(sign))
}

/// What git wrote to stdout, or the failure with its stderr.
fn output(mut cmd: Command, command: &'static str) -> Result<Vec<u8>, GitError> {
    let out = cmd.output().map_err(GitError::Spawn)?;
    if out.status.success() {
        return Ok(out.stdout);
    }
    let mut stderr = String::from_utf8_lossy(&out.stderr).trim().to_owned();
    if asks_for_login(&stderr) {
        stderr.push('\n');
        stderr.push_str(PUBLIC_ONLY);
    }
    Err(GitError::Failed {
        command,
        code: out.status.code(),
        stderr,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::thread::JoinHandle;
    use std::time::{Duration, Instant};

    fn env_of(cmd: &Command, name: &str) -> Option<String> {
        cmd.get_envs()
            .find(|(key, _)| *key == name)
            .and_then(|(_, value)| value)
            .map(|value| value.to_string_lossy().into_owned())
    }

    /// A scratch folder under the temp dir, removed when the test ends.
    struct Scratch(PathBuf);

    impl Scratch {
        fn new(name: &str) -> Self {
            let dir = std::env::temp_dir().join(format!("corpus-git-{}-{name}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).expect("scratch folder");
            Self(dir)
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    /// A server that answers every request with 401 and a Basic challenge, the way GitHub answers an anonymous read of
    /// a private (or missing) repository. Returns its URL, a flag that stops it, and its thread.
    fn unauthorized_server() -> (String, Arc<AtomicBool>, JoinHandle<()>) {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let url = format!("http://{}/private/repo.git", listener.local_addr().expect("address"));
        listener.set_nonblocking(true).expect("non-blocking");
        let stop = Arc::new(AtomicBool::new(false));
        let flag = Arc::clone(&stop);
        let thread = std::thread::spawn(move || {
            let deadline = Instant::now() + Duration::from_secs(30);
            while !flag.load(Ordering::Relaxed) && Instant::now() < deadline {
                match listener.accept() {
                    Ok((mut stream, _)) => {
                        let _ = stream.set_nonblocking(false);
                        let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
                        let mut seen = Vec::new();
                        let mut chunk = [0u8; 1024];
                        while !seen.windows(4).any(|w| w == b"\r\n\r\n") {
                            match stream.read(&mut chunk) {
                                Ok(0) | Err(_) => break,
                                Ok(n) => seen.extend_from_slice(&chunk[..n]),
                            }
                        }
                        let _ = stream.write_all(
                            b"HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Basic realm=\"GitHub\"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                        );
                    }
                    Err(_) => std::thread::sleep(Duration::from_millis(20)),
                }
            }
        });
        (url, stop, thread)
    }

    #[test]
    fn every_git_command_starts_with_no_credential_helper_and_a_failing_askpass() {
        let cmd = git();
        assert_eq!(cmd.get_args().collect::<Vec<_>>(), ["-c", "credential.helper="]);
        assert_eq!(env_of(&cmd, "GIT_TERMINAL_PROMPT").as_deref(), Some("0"));
        let askpass = env_of(&cmd, "GIT_ASKPASS").expect("GIT_ASKPASS is set");
        assert!(!askpass.is_empty(), "an empty askpass is ignored by git");
        #[cfg(unix)]
        assert!(
            !Command::new(&askpass)
                .arg("Username for 'https://github.com': ")
                .status()
                .expect("run the askpass")
                .success(),
            "the askpass must fail, not answer"
        );
        let in_dir = git_dir(Path::new("some/clone"));
        assert_eq!(
            in_dir.get_args().collect::<Vec<_>>(),
            ["-c", "credential.helper=", "--git-dir", "some/clone"]
        );
        assert_eq!(env_of(&in_dir, "GIT_ASKPASS"), env_of(&cmd, "GIT_ASKPASS"));
    }

    #[cfg(unix)]
    #[test]
    fn a_users_credential_helper_is_never_asked_and_the_login_is_refused() {
        let scratch = Scratch::new("helper");
        let marker = scratch.0.join("helper-was-called");
        let config = scratch.0.join("gitconfig");
        std::fs::write(
            &config,
            format!(
                // Quoted whole: an unquoted `;` starts a comment in a gitconfig value.
                "[credential]\n\thelper = \"!f() {{ echo called >> '{}'; }}; f\"\n",
                marker.display()
            ),
        )
        .expect("write the user's gitconfig");
        let (url, stop, server) = unauthorized_server();
        let mut cmd = git();
        cmd.env("GIT_CONFIG_GLOBAL", &config)
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("HOME", &scratch.0)
            .args(["ls-remote", &url]);
        let out = cmd.output().expect("run git");
        stop.store(true, Ordering::Relaxed);
        server.join().expect("server thread");
        assert!(
            !marker.exists(),
            "git asked the user's credential helper for a login: {}",
            String::from_utf8_lossy(&out.stderr)
        );
        assert!(!out.status.success());
        let stderr = String::from_utf8_lossy(&out.stderr);
        assert!(stderr.contains("terminal prompts disabled"), "{stderr}");
    }

    #[cfg(unix)]
    #[test]
    fn a_clone_that_needs_a_login_says_the_engine_reads_public_repos_only() {
        let scratch = Scratch::new("clone");
        let (url, stop, server) = unauthorized_server();
        let result = clone_bare(&url, "main", &scratch.0.join("clone"));
        stop.store(true, Ordering::Relaxed);
        server.join().expect("server thread");
        match result {
            Err(err @ GitError::Failed { .. }) => {
                let shown = err.to_string();
                assert!(shown.contains("no credentials"), "{shown}");
                assert!(shown.contains("public"), "{shown}");
            }
            other => panic!("expected a git failure, got {other:?}"),
        }
        assert!(!scratch.0.join("clone").exists());
    }

    #[test]
    fn only_a_missing_login_gets_the_public_only_note() {
        for stderr in [
            "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
            "fatal: could not read Password for 'https://github.com': terminal prompts disabled",
            "fatal: Authentication failed for 'https://github.com/a/b.git/'",
            "remote: Repository not found.\nfatal: repository 'https://github.com/a/b/' not found",
        ] {
            assert!(asks_for_login(stderr), "{stderr}");
        }
        for stderr in [
            "fatal: unable to access 'https://github.com/a/b/': Could not resolve host: github.com",
            "fatal: early EOF",
            "fatal: Remote branch nope not found in upstream origin",
            "",
        ] {
            assert!(!asks_for_login(stderr), "{stderr}");
        }
    }
}

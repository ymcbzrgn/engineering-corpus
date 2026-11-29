//! A path that `corpus_read` refuses (`read::is_safe_path`) is skipped by the walk as `unsafe_path` (0.1.1).
//!
//! Until now the walk kept `..` and `.` folders and paths over 4,096 bytes: they were chunked, embedded, found by search
//! and grep, and then refused by `corpus_read`. Git stores such names, so the fixture is built with plumbing (a
//! hand-written tree), never from a working tree: a checkout cannot hold `..` as a folder name. The tests compare the
//! reason by its name (`SkipReason::as_str`), so they fail today for what the walk does (the file is kept), not for a
//! missing variant.
#![cfg(unix)]

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use corpus_core::git::clone_bare;
use corpus_core::walk::{SkipReason, Walk, walk};

/// git with the user's global and system config switched off, `stdin` written to it; its trimmed standard output.
fn git(dir: &Path, args: &[&str], stdin: &[u8]) -> String {
    let mut child = Command::new("git")
        .current_dir(dir)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .args(["-c", "user.name=Fixture", "-c", "user.email=fixture@example.com"])
        .args(["-c", "commit.gpgsign=false"])
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("git runs");
    child
        .stdin
        .take()
        .expect("stdin")
        .write_all(stdin)
        .expect("write stdin");
    let out = child.wait_with_output().expect("git finishes");
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).expect("utf-8 output").trim().to_owned()
}

fn from_hex(hex: &str) -> Vec<u8> {
    (0..hex.len())
        .step_by(2)
        .map(|at| u8::from_str_radix(&hex[at..at + 2], 16).expect("hex digit pair"))
        .collect()
}

/// An entry of a hand-written tree: a mode (`100644` file, `40000` folder), a name and the object's hex id.
struct Entry {
    mode: &'static str,
    name: String,
    id: String,
}

/// Writes a tree object with `entries` in the order given (`--literally`: no check of names or order) and returns its id.
fn tree(repo: &Path, entries: &[Entry]) -> String {
    let mut body = Vec::new();
    for entry in entries {
        body.extend_from_slice(format!("{} {}", entry.mode, entry.name).as_bytes());
        body.push(0);
        body.extend_from_slice(&from_hex(&entry.id));
    }
    git(
        repo,
        &["hash-object", "-t", "tree", "-w", "--literally", "--stdin"],
        &body,
    )
}

fn file(name: &str, id: &str) -> Entry {
    Entry {
        mode: "100644",
        name: name.to_owned(),
        id: id.to_owned(),
    }
}

fn folder(name: &str, id: &str) -> Entry {
    Entry {
        mode: "40000",
        name: name.to_owned(),
        id: id.to_owned(),
    }
}

/// A bare clone of a one-commit repo whose root tree holds `../escape.md`, `a/../b.md`, `./x.md`, a file named by 4,097
/// bytes, a file named by 4,096 bytes and `safe.md`.
fn repo_with_unsafe_paths() -> (tempfile::TempDir, PathBuf) {
    let tmp = tempfile::tempdir().expect("tempdir");
    let origin = tmp.path().join("origin.git");
    std::fs::create_dir(&origin).expect("mkdir");
    git(&origin, &["init", "-q", "--bare", "-b", "main"], b"");
    let blob = git(
        &origin,
        &["hash-object", "-w", "--stdin"],
        b"A line of ordinary prose that is long enough to be a document.\n",
    );
    let inside = |name: &str| tree(&origin, &[file(name, &blob)]);
    // Git's order for folders compares the name with a `/` after it, so `../` comes before `./`.
    let root = tree(
        &origin,
        &[
            folder("..", &inside("escape.md")),
            folder(".", &inside("x.md")),
            folder("a", &tree(&origin, &[folder("..", &inside("b.md"))])),
            file(&"l".repeat(4097), &blob),
            file(&"m".repeat(4096), &blob),
            file("safe.md", &blob),
        ],
    );
    let commit = git(&origin, &["commit-tree", &root, "-m", "fixture"], b"");
    git(&origin, &["update-ref", "refs/heads/main", &commit], b"");
    let bare = tmp.path().join("bare.git");
    clone_bare(&format!("file://{}", origin.display()), "main", &bare).expect("bare clone");
    (tmp, bare)
}

fn kept(result: &Walk, path: &str) -> bool {
    result.files.iter().any(|file| file.path == path)
}

fn reason_of(result: &Walk, path: &str) -> Option<&'static str> {
    result
        .skipped
        .iter()
        .find(|skipped| skipped.path == path)
        .map(|skipped| SkipReason::as_str(skipped.reason))
}

#[test]
fn a_path_corpus_read_refuses_is_skipped_as_unsafe_and_not_indexed() {
    let (_tmp, bare) = repo_with_unsafe_paths();
    let result = walk(&bare).expect("walk");
    for path in ["../escape.md", "a/../b.md", "./x.md"] {
        assert!(!kept(&result, path), "{path} was kept");
        assert_eq!(reason_of(&result, path), Some("unsafe_path"), "{path}");
    }
    let too_long = "l".repeat(4097);
    assert!(!kept(&result, &too_long), "a path of 4,097 bytes was kept");
    assert_eq!(
        reason_of(&result, &too_long),
        Some("unsafe_path"),
        "a path of 4,097 bytes"
    );
}

#[test]
fn a_plain_path_and_a_path_of_exactly_4096_bytes_are_kept() {
    let (_tmp, bare) = repo_with_unsafe_paths();
    let result = walk(&bare).expect("walk");
    assert!(
        kept(&result, "safe.md"),
        "skipped as {:?}",
        reason_of(&result, "safe.md")
    );
    let at_the_limit = "m".repeat(4096);
    assert!(
        kept(&result, &at_the_limit),
        "a path of 4,096 bytes, skipped as {:?}",
        reason_of(&result, &at_the_limit)
    );
}

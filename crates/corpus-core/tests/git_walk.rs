#![cfg(unix)]

use std::ffi::OsStr;
use std::fs;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};
use std::process::Command;

use corpus_core::deps::{MAX_DEPENDENCY_FILE_BYTES, Parsed, read_dependencies};
use corpus_core::git::{GitError, clone_bare, newest_tag, pin, update};
use corpus_core::grep::{GrepError, Scanned, grep};
use corpus_core::read::{MAX_READ_BYTES, ReadError, read_file, read_texts};
use corpus_core::walk::{MAX_FILE_BYTES, SkipReason, walk};

/// git with the user's global and system config switched off, so fixtures do not depend on the machine.
fn git_cmd(dir: &Path) -> Command {
    let mut cmd = Command::new("git");
    cmd.current_dir(dir)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .args(["-c", "user.name=Fixture", "-c", "user.email=fixture@example.com"])
        .args(["-c", "commit.gpgsign=false"]);
    cmd
}

fn git(dir: &Path, args: &[&str]) -> String {
    let out = git_cmd(dir).args(args).output().expect("git runs");
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).expect("utf-8 output").trim().to_owned()
}

fn write(root: &Path, rel: &str, bytes: &[u8]) {
    let path = root.join(rel);
    fs::create_dir_all(path.parent().expect("has a parent")).expect("mkdir");
    fs::write(path, bytes).expect("write");
}

struct Fixture {
    _tmp: tempfile::TempDir,
    work: PathBuf,
    bare: PathBuf,
}

fn fixture() -> Fixture {
    let tmp = tempfile::tempdir().expect("tempdir");
    let work = tmp.path().join("work");
    fs::create_dir(&work).expect("mkdir work");
    git(&work, &["init", "-q", "-b", "main"]);

    write(&work, "src/lib.rs", b"pub fn answer() -> u32 {\n    42\n}\n");
    write(&work, "README.md", b"# Fixture\n");
    write(&work, "node_modules/pkg/index.js", b"module.exports = 1;\n");
    write(&work, "Cargo.lock", b"# lock\n");
    write(&work, "logo.png", b"\x89PNG\r\n\x1a\n");
    write(&work, "app.min.js", b"var a=1;\n");
    write(&work, "big.txt", &vec![b'a'; MAX_FILE_BYTES as usize + 1]);
    write(&work, "data.dat", b"head\0tail");
    write(&work, "latin1.txt", b"caf\xe9\n");
    write(&work, "bundle.js", &[vec![b'x'; 2500], b"\n".to_vec()].concat());
    write(
        &work,
        "assets/video.raw",
        b"version https://git-lfs.github.com/spec/v1\noid sha256:4d7a214614ab2935c943f9e0ff69d22eadbb8f32b1258daaa5e2ca24d17e2393\nsize 12345\n",
    );
    symlink("src/lib.rs", work.join("link.rs")).expect("symlink");
    git(&work, &["add", "-A"]);

    // A gitlink (submodule entry) without a real submodule behind it.
    git(
        &work,
        &[
            "update-index",
            "--add",
            "--cacheinfo",
            "160000,1111111111111111111111111111111111111111,sub",
        ],
    );
    // A path that is not valid UTF-8, pointing at the README blob.
    let readme_blob = git(&work, &["hash-object", "README.md"]);
    let cacheinfo = [b"100644,".as_slice(), readme_blob.as_bytes(), b",bad\xff.txt"].concat();
    let status = git_cmd(&work)
        .args(["update-index", "--add", "--cacheinfo"])
        .arg(OsStr::from_bytes(&cacheinfo))
        .status()
        .expect("git runs");
    assert!(status.success());
    git(&work, &["commit", "-q", "-m", "fixture"]);

    let bare = tmp.path().join("bare.git");
    clone_bare(&format!("file://{}", work.display()), "main", &bare).expect("bare clone");
    Fixture { _tmp: tmp, work, bare }
}

#[test]
fn walk_keeps_source_files_with_their_blob_shas() {
    let fx = fixture();
    let result = walk(&fx.bare).expect("walk");
    let kept: Vec<(&str, &str)> = result
        .files
        .iter()
        .map(|f| (f.path.as_str(), f.blob_sha.as_str()))
        .collect();
    let readme = git(&fx.work, &["rev-parse", "HEAD:README.md"]);
    let lib = git(&fx.work, &["rev-parse", "HEAD:src/lib.rs"]);
    assert_eq!(kept, [("README.md", readme.as_str()), ("src/lib.rs", lib.as_str())]);
    assert_eq!(result.files[1].text, "pub fn answer() -> u32 {\n    42\n}\n");
    assert_eq!(result.head_commit, git(&fx.work, &["rev-parse", "HEAD"]));
}

#[test]
fn walk_names_the_rule_behind_every_skip() {
    let fx = fixture();
    let skipped: Vec<(String, SkipReason)> = walk(&fx.bare)
        .expect("walk")
        .skipped
        .into_iter()
        .map(|s| (s.path, s.reason))
        .collect();
    let expected = [
        ("Cargo.lock", SkipReason::Lockfile),
        ("app.min.js", SkipReason::ExcludedSuffix),
        ("assets/video.raw", SkipReason::LfsPointer),
        ("bad\u{FFFD}.txt", SkipReason::NonUtf8Path),
        ("big.txt", SkipReason::TooLarge),
        ("bundle.js", SkipReason::Minified),
        ("data.dat", SkipReason::Binary),
        ("latin1.txt", SkipReason::NonUtf8Content),
        ("link.rs", SkipReason::Symlink),
        ("logo.png", SkipReason::ExcludedSuffix),
        ("node_modules/pkg/index.js", SkipReason::ExcludedDir),
        ("sub", SkipReason::Submodule),
    ];
    assert_eq!(skipped, expected.map(|(path, reason)| (path.to_owned(), reason)));
}

#[test]
fn update_fetches_new_commits_into_the_bare_clone() {
    let fx = fixture();
    write(&fx.work, "src/new.rs", b"pub const X: u8 = 1;\n");
    git(&fx.work, &["add", "src/new.rs"]);
    git(&fx.work, &["commit", "-q", "-m", "second"]);
    update(&fx.bare, "main").expect("update");
    let result = walk(&fx.bare).expect("walk");
    assert_eq!(result.head_commit, git(&fx.work, &["rev-parse", "HEAD"]));
    assert!(result.files.iter().any(|f| f.path == "src/new.rs"));
}

#[test]
fn clone_and_update_reject_unsafe_branch_names() {
    let tmp = tempfile::tempdir().expect("tempdir");
    for branch in ["", "-x", "--upload-pack=touch /tmp/pwned", "a..b", "HEAD", "a.lock"] {
        let target = tmp.path().join("never-created");
        assert!(matches!(
            clone_bare("file:///nonexistent", branch, &target),
            Err(GitError::InvalidBranch(_))
        ));
        assert!(matches!(update(tmp.path(), branch), Err(GitError::InvalidBranch(_))));
        assert!(!target.exists());
    }
}

#[test]
fn clone_failure_reports_git_stderr() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let url = format!("file://{}/missing", tmp.path().display());
    match clone_bare(&url, "main", &tmp.path().join("x")) {
        Err(GitError::Failed { stderr, .. }) => assert!(!stderr.is_empty()),
        other => panic!("expected a git failure, got {other:?}"),
    }
}

#[test]
fn update_follows_a_changed_branch() {
    let fx = fixture();
    git(&fx.work, &["checkout", "-q", "-b", "next"]);
    write(&fx.work, "src/next.rs", b"pub const NEXT: u8 = 2;\n");
    git(&fx.work, &["add", "src/next.rs"]);
    git(&fx.work, &["commit", "-q", "-m", "next"]);
    update(&fx.bare, "next").expect("update");
    let result = walk(&fx.bare).expect("walk");
    assert_eq!(result.head_commit, git(&fx.work, &["rev-parse", "next"]));
    assert!(result.files.iter().any(|f| f.path == "src/next.rs"));
}

#[test]
fn update_never_runs_in_a_repository_above_the_clone() {
    let fx = fixture();
    // An empty directory inside the work repo, as a clone killed before git wrote HEAD could leave behind.
    let leftover = fx.work.join("data/x.git");
    fs::create_dir_all(&leftover).expect("mkdir");
    match update(&leftover, "main") {
        Err(GitError::Failed { stderr, .. }) => assert!(stderr.contains("x.git"), "{stderr}"),
        other => panic!("expected a git failure naming the clone, got {other:?}"),
    }
}

#[test]
fn clone_clears_a_partial_clone_left_by_a_killed_run() {
    let fx = fixture();
    let dir = fx.bare.with_file_name("again.git");
    let partial = fx.bare.with_file_name("again.git.partial");
    fs::create_dir_all(partial.join("objects")).expect("mkdir");
    clone_bare(&format!("file://{}", fx.work.display()), "main", &dir).expect("clone");
    assert!(!partial.exists());
    assert_eq!(
        walk(&dir).expect("walk").head_commit,
        git(&fx.work, &["rev-parse", "HEAD"])
    );
}

#[test]
fn pin_walks_exactly_the_pinned_commit() {
    let fx = fixture();
    let first = git(&fx.work, &["rev-parse", "HEAD"]);
    // GitHub serves any reachable commit by id; a local upload-pack needs this switch.
    git(&fx.work, &["config", "uploadpack.allowReachableSHA1InWant", "true"]);
    write(&fx.work, "src/later.rs", b"pub const LATER: u8 = 3;\n");
    git(&fx.work, &["add", "src/later.rs"]);
    git(&fx.work, &["commit", "-q", "-m", "later"]);
    update(&fx.bare, "main").expect("update to the tip");
    pin(&fx.bare, "main", &first).expect("pin");
    let result = walk(&fx.bare).expect("walk");
    assert_eq!(result.head_commit, first);
    assert!(!result.files.iter().any(|f| f.path == "src/later.rs"));
}

#[test]
fn pin_rejects_anything_but_a_full_commit_id() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let upper = "A".repeat(40);
    let not_hex = "g".repeat(40);
    for commit in ["HEAD", "main", "--upload-pack=touch x", "3541888", &upper, &not_hex] {
        assert!(
            matches!(pin(tmp.path(), "main", commit), Err(GitError::InvalidCommit(_))),
            "{commit}"
        );
    }
}

#[test]
fn read_returns_a_file_as_it_was_at_the_given_commit() {
    let fx = fixture();
    let first = git(&fx.work, &["rev-parse", "HEAD"]);
    write(&fx.work, "src/lib.rs", b"pub fn answer() -> u32 {\n    43\n}\n");
    git(&fx.work, &["commit", "-q", "-am", "change"]);
    update(&fx.bare, "main").expect("update");
    let second = git(&fx.work, &["rev-parse", "HEAD"]);
    let old = read_file(&fx.bare, &first, "src/lib.rs").expect("read the first commit");
    let new = read_file(&fx.bare, &second, "src/lib.rs").expect("read the second commit");
    assert_eq!(old.text, "pub fn answer() -> u32 {\n    42\n}\n");
    assert_eq!(new.text, "pub fn answer() -> u32 {\n    43\n}\n");
    assert_eq!(
        old.blob_sha,
        git(&fx.work, &["rev-parse", &format!("{first}:src/lib.rs")])
    );
    // Larger than the walk's limit, so not indexed, but still readable.
    assert_eq!(
        read_file(&fx.bare, &second, "big.txt")
            .expect("read big.txt")
            .text
            .len(),
        MAX_FILE_BYTES as usize + 1
    );
}

#[test]
fn read_refuses_what_it_cannot_serve_as_text() {
    let fx = fixture();
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    let read = |path: &str| read_file(&fx.bare, &head, path);
    assert!(matches!(read("data.dat"), Err(ReadError::Binary)));
    assert!(matches!(read("latin1.txt"), Err(ReadError::NotUtf8)));
    for path in ["link.rs", "sub", "src"] {
        assert!(matches!(read(path), Err(ReadError::NotAFile(_))), "{path}");
    }
    assert!(matches!(read("src/missing.rs"), Err(ReadError::NotFound(_))));
    assert!(read_file(&fx.bare, &"0".repeat(40), "README.md").is_err());
}

#[test]
fn read_refuses_files_over_the_limit() {
    let fx = fixture();
    write(&fx.work, "huge.txt", &vec![b'a'; MAX_READ_BYTES as usize + 1]);
    git(&fx.work, &["add", "huge.txt"]);
    git(&fx.work, &["commit", "-q", "-m", "huge"]);
    update(&fx.bare, "main").expect("update");
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    assert!(matches!(
        read_file(&fx.bare, &head, "huge.txt"),
        Err(ReadError::TooLarge(n)) if n == MAX_READ_BYTES + 1
    ));
}

#[test]
fn read_rejects_unsafe_paths_and_partial_commit_ids() {
    let fx = fixture();
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    for path in [
        "",
        "/etc/passwd",
        "../x",
        "src/../README.md",
        "src//lib.rs",
        "./README.md",
        "src/",
        "a\0b",
    ] {
        assert!(
            matches!(read_file(&fx.bare, &head, path), Err(ReadError::InvalidPath(_))),
            "{path:?}"
        );
    }
    for commit in ["HEAD", "main", &head[..7]] {
        assert!(
            matches!(
                read_file(&fx.bare, commit, "README.md"),
                Err(ReadError::InvalidCommit(_))
            ),
            "{commit}"
        );
    }
}

#[test]
fn read_texts_gives_the_text_files_up_to_a_budget() {
    let fx = fixture();
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    let paths = ["README.md", "data.dat", "latin1.txt", "missing.txt", "src/lib.rs"];
    let read = |budget: usize| read_texts(&fx.bare, &head, &paths, budget).expect("read");
    // A binary, a non-UTF-8 and a missing file give nothing, as corpus_read would serve none of them.
    let all = read(usize::MAX);
    assert_eq!(
        all.iter().map(|file| file.path.as_str()).collect::<Vec<_>>(),
        ["README.md", "src/lib.rs"]
    );
    assert_eq!(all[0].text, read_file(&fx.bare, &head, "README.md").expect("read").text);
    assert_eq!(all[0].blob_sha.len(), 40);
    // The budget stops the reading: the first file fits, the next one would not.
    let first = all[0].text.len();
    assert_eq!(read(first).len(), 1);
    assert_eq!(read(first - 1).len(), 0);
}

/// The fixture's walked files, as an index that scanned them and masked nothing records them.
fn scanned(fx: &Fixture) -> Scanned {
    walk(&fx.bare)
        .expect("walk")
        .files
        .into_iter()
        .map(|file| (file.path, None))
        .collect()
}

#[test]
fn grep_finds_matching_lines_with_their_numbers() {
    let fx = fixture();
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    let report = grep(&fx.bare, &head, r"u32|Fixture", None, false, 50, &scanned(&fx)).expect("grep");
    let found: Vec<(&str, u32, &str)> = report
        .matches
        .iter()
        .map(|m| (m.path.as_str(), m.line, m.text.as_str()))
        .collect();
    assert_eq!(
        found,
        [
            ("README.md", 1, "# Fixture"),
            ("src/lib.rs", 1, "pub fn answer() -> u32 {")
        ]
    );
    assert!(!report.truncated);
    // Binary and non-UTF-8 files are not searched: data.dat holds "tail", latin1.txt holds "caf".
    assert!(
        grep(&fx.bare, &head, "tail|caf", None, false, 50, &scanned(&fx))
            .expect("grep")
            .matches
            .is_empty()
    );
    // A text file the index did not scan is left out and counted; one with masked text is searched in that.
    let mut partial = scanned(&fx);
    partial.remove("README.md");
    partial.insert("src/lib.rs".to_owned(), Some("pub fn masked() -> u32 {\n".to_owned()));
    let report = grep(&fx.bare, &head, r"u32|Fixture|answer", None, false, 50, &partial).expect("grep");
    assert_eq!(
        report
            .matches
            .iter()
            .map(|m| (m.path.as_str(), m.text.as_str()))
            .collect::<Vec<_>>(),
        [("src/lib.rs", "pub fn masked() -> u32 {")]
    );
    // The walk skips text files too (vendored, generated, lockfiles): those are never scanned either.
    let all = grep(&fx.bare, &head, "u32", None, false, 50, &scanned(&fx)).expect("grep");
    assert!(all.files_not_scanned > 0);
    assert_eq!(
        (report.files_searched, report.files_not_scanned),
        (partial.len(), all.files_not_scanned + 1)
    );
}

#[test]
fn grep_takes_a_path_prefix_case_folding_and_a_match_limit() {
    let fx = fixture();
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    let only_src = grep(&fx.bare, &head, "fixture|answer", Some("src/"), true, 50, &scanned(&fx)).expect("grep");
    assert_eq!(
        only_src.matches.iter().map(|m| m.path.as_str()).collect::<Vec<_>>(),
        ["src/lib.rs"]
    );
    let folded = grep(&fx.bare, &head, "FIXTURE", None, true, 50, &scanned(&fx)).expect("grep");
    assert_eq!(folded.matches.len(), 1);
    let capped = grep(&fx.bare, &head, ".", None, false, 2, &scanned(&fx)).expect("grep");
    assert_eq!(capped.matches.len(), 2);
    assert!(capped.truncated);
}

#[test]
fn grep_rejects_bad_patterns_and_partial_commit_ids() {
    let fx = fixture();
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    assert!(matches!(
        grep(&fx.bare, &head, "(unclosed", None, false, 50, &scanned(&fx)),
        Err(GrepError::InvalidPattern(_))
    ));
    assert!(matches!(
        grep(&fx.bare, "HEAD", "x", None, false, 50, &scanned(&fx)),
        Err(GrepError::InvalidCommit(_))
    ));
}

#[test]
fn grep_refuses_a_hostile_pattern_cheaply_and_without_overflowing() {
    let fx = fixture();
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    let started = std::time::Instant::now();
    let hostile = [
        "(".repeat(100_000),
        format!("{}a{}", "(".repeat(100_000), ")".repeat(100_000)),
        "(a{1000}){1000}".to_owned(),
        r"(\p{L}{1000}){1000}".to_owned(),
        r"((a{100}){100}){100}".to_owned(),
        "a|".repeat(500_000),
        "[".repeat(100_000),
    ];
    for pattern in hostile {
        let outcome = grep(&fx.bare, &head, &pattern, None, true, 50, &scanned(&fx));
        assert!(
            matches!(outcome, Err(GrepError::InvalidPattern(_))),
            "{} bytes: {:?}",
            pattern.len(),
            outcome.map(|report| report.matches.len())
        );
    }
    assert!(
        started.elapsed() < std::time::Duration::from_secs(20),
        "{:?}",
        started.elapsed()
    );
}

#[test]
fn a_pattern_the_tool_may_send_is_compiled_and_run_in_bounded_time() {
    let fx = fixture();
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    let started = std::time::Instant::now();
    // At the Python tool's own length cap (1,000 characters), with the constructs that cost the most to compile.
    for pattern in [
        "a?".repeat(500),
        format!("{}{}", "a?".repeat(250), "a".repeat(250)),
        r"\p{L}{30}\w{30}\d{30}".repeat(15),
        "(a|b|c|d|e|f|g|h)+".repeat(55),
        "[a-z]{50}".repeat(100),
    ] {
        assert!(pattern.len() <= 1_000, "{} bytes", pattern.len());
        // Either it compiles and runs, or it is refused for its size: never a hang or a crash.
        let _ = grep(&fx.bare, &head, &pattern, None, true, 50, &scanned(&fx));
    }
    assert!(
        started.elapsed() < std::time::Duration::from_secs(20),
        "{:?}",
        started.elapsed()
    );
}

#[test]
fn read_refuses_a_path_over_the_byte_limit_and_takes_one_at_it() {
    let fx = fixture();
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    let over = "a/".repeat(2_049);
    assert!(over.len() > 4_096);
    assert!(matches!(
        read_file(&fx.bare, &head, &over),
        Err(ReadError::InvalidPath(_))
    ));
    assert!(matches!(
        read_file(&fx.bare, &head, &"é".repeat(2_049)),
        Err(ReadError::InvalidPath(_))
    ));
    let at = format!("{}a", "a/".repeat(2_047));
    assert_eq!(at.len(), 4_095);
    assert!(matches!(read_file(&fx.bare, &head, &at), Err(ReadError::NotFound(_))));
}

/// Dependency files where the evidence pass reads them, and where it must not: vendored, test and fixture folders.
fn deps_fixture() -> Fixture {
    let tmp = tempfile::tempdir().expect("tempdir");
    let work = tmp.path().join("work");
    fs::create_dir(&work).expect("mkdir work");
    git(&work, &["init", "-q", "-b", "main"]);

    let cargo_lock = b"version = 4\n\n[[package]]\nname = \"serde\"\nversion = \"1.0.228\"\n";
    let package_lock = br#"{
  "name": "web",
  "lockfileVersion": 3,
  "requires": true,
  "packages": {
    "": {
      "name": "web"
    },
    "node_modules/left-pad": {
      "version": "1.3.0",
      "resolved": "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz"
    }
  }
}
"#;
    write(&work, "Cargo.lock", cargo_lock);
    write(&work, "src/main.rs", b"fn main() {}\n");
    write(&work, "web/package-lock.json", package_lock);
    write(&work, "cli/npm-shrinkwrap.json", package_lock);
    write(&work, "requirements-dev.txt", b"pytest==8.3.3\n");
    write(&work, "ci/lint-requirements.txt", b"ruff==0.7.0\n");
    write(&work, "requirements/base.txt", b"httpx>=0.27\n");
    write(&work, "docs/requirements.txt", b"sphinx==8.1.3\n<<<<<<< HEAD\n");
    write(&work, "yarn.lock", b"# yarn lockfile v1\n");
    write(&work, "uv.lock", b"version = 1\n# caf\xe9\n");
    write(
        &work,
        "big/Cargo.lock",
        &vec![b'#'; MAX_DEPENDENCY_FILE_BYTES as usize + 1],
    );
    write(&work, "web/node_modules/left-pad/package-lock.json", package_lock);
    write(&work, "test/fixtures/Cargo.lock", cargo_lock);
    write(&work, "Tests/requirements.txt", b"pytest==8.3.3\n");
    fs::create_dir(work.join("linked")).expect("mkdir");
    symlink("../Cargo.lock", work.join("linked/Cargo.lock")).expect("symlink");
    git(&work, &["add", "-A"]);
    git(&work, &["commit", "-q", "-m", "fixture"]);

    let bare = tmp.path().join("bare.git");
    clone_bare(&format!("file://{}", work.display()), "main", &bare).expect("bare clone");
    Fixture { _tmp: tmp, work, bare }
}

#[test]
fn read_dependencies_reads_the_repos_own_dependency_files_and_names_each_refusal() {
    let fx = deps_fixture();
    let found: Vec<String> = read_dependencies(&fx.bare)
        .expect("read")
        .into_iter()
        .map(|parsed| match parsed {
            Parsed::Facts(facts) => facts
                .iter()
                .map(|f| {
                    format!(
                        "{}:{} {}@{}",
                        f.path,
                        f.line,
                        f.name,
                        f.version.as_deref().unwrap_or("-")
                    )
                })
                .collect::<Vec<_>>()
                .join(", "),
            Parsed::NotParsed { path, reason } => format!("{path}: {reason}"),
        })
        .collect();
    let too_large = format!(
        "big/Cargo.lock: {} bytes, over the {MAX_DEPENDENCY_FILE_BYTES}-byte limit",
        MAX_DEPENDENCY_FILE_BYTES + 1
    );
    let expected = [
        "Cargo.lock:3 serde@1.0.228",
        &too_large,
        "ci/lint-requirements.txt:1 ruff@0.7.0",
        "cli/npm-shrinkwrap.json:9 left-pad@1.3.0",
        "docs/requirements.txt: line 2: cannot read this line",
        "requirements-dev.txt:1 pytest@8.3.3",
        "requirements/base.txt:1 httpx@-",
        "uv.lock: not UTF-8 text",
        "web/package-lock.json:9 left-pad@1.3.0",
        "yarn.lock: no reader for yarn.lock",
    ];
    assert_eq!(found, expected);
}

#[test]
fn newest_tag_reads_version_tags_from_the_remote() {
    let fx = fixture();
    let first = git(&fx.work, &["rev-parse", "HEAD"]);
    git(&fx.work, &["tag", "v1.9.0"]);
    write(&fx.work, "src/two.rs", b"pub const TWO: u8 = 2;\n");
    git(&fx.work, &["add", "src/two.rs"]);
    git(&fx.work, &["commit", "-q", "-m", "two"]);
    let second = git(&fx.work, &["rev-parse", "HEAD"]);
    // Annotated: the tag object is not the commit; its peeled `^{}` line is.
    git(&fx.work, &["tag", "-a", "v1.10.0", "-m", "release"]);
    // Neither a pre-release nor a name that is not a plain version counts.
    for tag in ["v2.0.0-rc1", "v3.0b2", "pkg@4.0.0", "release-5", "v+9.0"] {
        git(&fx.work, &["tag", tag]);
    }
    let tag = newest_tag(&fx.bare).expect("ls-remote").expect("a version tag");
    assert_eq!((tag.tag.as_str(), tag.commit.as_str()), ("v1.10.0", second.as_str()));

    // Lightweight: the tag's own line is the commit.
    git(&fx.work, &["tag", "v1.10.1", &first]);
    let tag = newest_tag(&fx.bare).expect("ls-remote").expect("a version tag");
    assert_eq!((tag.tag.as_str(), tag.commit.as_str()), ("v1.10.1", first.as_str()));
}

#[test]
fn newest_tag_is_none_without_version_tags() {
    let fx = fixture();
    git(&fx.work, &["tag", "nightly"]);
    assert_eq!(newest_tag(&fx.bare).expect("ls-remote"), None);
}

#[test]
fn walk_reports_the_head_commits_date() {
    let fx = fixture();
    // Git writes UTC as `Z` (CI runs in UTC); the walk always writes the offset.
    let date = git(&fx.work, &["log", "-1", "--format=%cI"]);
    let date = date
        .strip_suffix('Z')
        .map_or_else(|| date.clone(), |utc| format!("{utc}+00:00"));
    assert_eq!(
        walk(&fx.bare).expect("walk").head_commit_date.as_deref(),
        Some(date.as_str())
    );
}

#[test]
fn newest_tag_fails_where_there_is_no_repository() {
    let tmp = tempfile::tempdir().expect("tempdir");
    assert!(matches!(newest_tag(tmp.path()), Err(GitError::Failed { .. })));
}

// Source files over the 300,000-byte cap. The higher cap for source is 2,000,000 bytes, written as a number here
// because the number is the promise; the tests say what it keeps and what it does not.

/// Commits everything under `work` and brings the bare clone up to date.
fn commit_and_update(fx: &Fixture, message: &str) {
    git(&fx.work, &["add", "-A"]);
    git(&fx.work, &["commit", "-q", "-m", message]);
    update(&fx.bare, "main").expect("update");
}

/// `bytes` bytes of two-byte lines: ordinary text that is neither minified nor generated.
fn short_lines(bytes: usize) -> Vec<u8> {
    b"a\n".repeat(bytes / 2)
}

/// One 40-byte line of ordinary code, so a file of it has the line count of a real file.
const ORDINARY_LINE: &str = "    total = total + item.price * qty #a\n";
const _: () = assert!(ORDINARY_LINE.len() == 40);

/// `bytes` bytes of ordinary 40-byte code lines (`bytes` a multiple of 40): 400,000 bytes are 10,000 lines. A source file
/// of two-byte lines that size has 200,000, over the 100,000-line ceiling of a source file over the general cap, which is
/// what a data table looks like and is skipped as `too_large`; the tests of the byte caps use this instead.
fn ordinary_lines(bytes: usize) -> Vec<u8> {
    ORDINARY_LINE.repeat(bytes / ORDINARY_LINE.len()).into_bytes()
}

#[test]
fn a_source_file_over_300000_bytes_is_indexed_up_to_the_source_cap() {
    let fx = fixture();
    write(&fx.work, "src/big.py", &ordinary_lines(400_000));
    commit_and_update(&fx, "a long source file");
    let result = walk(&fx.bare).expect("walk");
    let kept = result
        .files
        .iter()
        .find(|f| f.path == "src/big.py")
        .expect("src/big.py is indexed");
    assert_eq!(kept.text.len(), 400_000);
    assert!(result.skipped.iter().all(|s| s.path != "src/big.py"));
}

#[test]
fn a_source_file_over_300000_bytes_in_a_test_folder_is_kept_unless_it_is_a_vendored_framework() {
    // A vendored copy of googletest or googlemock (`fmt/test/gtest`) keeps the general cap; a test someone wrote, in a
    // test folder, has the source cap like any other source file.
    let fx = fixture();
    let vendored = "test/gtest/gmock-gtest-all.cc";
    let own_tests = ["tests/test_channels.py", "web/__tests__/app.tsx"];
    write(&fx.work, vendored, &ordinary_lines(400_000));
    for path in own_tests {
        write(&fx.work, path, &ordinary_lines(400_000));
    }
    write(&fx.work, "src/index.ts", &ordinary_lines(400_000));
    write(&fx.work, "src/dag-executor.test.ts", &ordinary_lines(400_000));
    commit_and_update(&fx, "long files in and out of test folders");
    let result = walk(&fx.bare).expect("walk");
    assert!(
        result.files.iter().all(|f| f.path != vendored),
        "{vendored} was indexed"
    );
    let skipped = result.skipped.iter().find(|s| s.path == vendored).expect("skipped");
    assert_eq!(skipped.reason, SkipReason::TooLarge, "{vendored}");
    for path in own_tests
        .into_iter()
        .chain(["src/index.ts", "src/dag-executor.test.ts"])
    {
        assert!(result.files.iter().any(|f| f.path == path), "{path} was not indexed");
    }
}

#[test]
fn a_source_file_over_the_source_cap_is_skipped_as_too_large() {
    let fx = fixture();
    write(&fx.work, "src/huge.ts", &short_lines(2_000_002));
    commit_and_update(&fx, "a huge source file");
    let result = walk(&fx.bare).expect("walk");
    assert!(result.files.iter().all(|f| f.path != "src/huge.ts"));
    let skipped = result
        .skipped
        .iter()
        .find(|s| s.path == "src/huge.ts")
        .expect("src/huge.ts is skipped");
    assert_eq!(skipped.reason, SkipReason::TooLarge);
}

#[test]
fn a_document_or_data_file_over_300000_bytes_is_still_too_large() {
    let fx = fixture();
    for path in ["docs/big.md", "data/big.json", "conf/big.yaml", "notes/big.rst"] {
        write(&fx.work, path, &short_lines(400_000));
    }
    commit_and_update(&fx, "long documents and data");
    let result = walk(&fx.bare).expect("walk");
    for path in ["docs/big.md", "data/big.json", "conf/big.yaml", "notes/big.rst"] {
        assert!(result.files.iter().all(|f| f.path != path), "{path} was indexed");
        let skipped = result.skipped.iter().find(|s| s.path == path).expect("skipped");
        assert_eq!(skipped.reason, SkipReason::TooLarge, "{path}");
    }
}

#[test]
fn a_minified_or_generated_source_file_over_the_old_cap_is_skipped_for_what_it_is() {
    let fx = fixture();
    // One 500,000-byte line, and a long file that says it was generated in its first line.
    write(&fx.work, "web/app.js", &[vec![b'x'; 500_000], b"\n".to_vec()].concat());
    let generated = [
        b"// Code generated by protoc-gen-go. DO NOT EDIT.\n".to_vec(),
        short_lines(400_000),
    ]
    .concat();
    write(&fx.work, "api/types.go", &generated);
    commit_and_update(&fx, "a bundle and a generated file");
    let result = walk(&fx.bare).expect("walk");
    let reason = |path: &str| {
        assert!(result.files.iter().all(|f| f.path != path), "{path} was indexed");
        result.skipped.iter().find(|s| s.path == path).map(|s| s.reason)
    };
    assert_eq!(reason("web/app.js"), Some(SkipReason::Minified));
    assert_eq!(reason("api/types.go"), Some(SkipReason::Generated));
}

#[test]
fn a_file_the_walker_keeps_can_be_read() {
    // The walker keeps source files up to 2,000,000 bytes, so `corpus_read` and `corpus_grep` must serve that many.
    const {
        assert!(
            MAX_READ_BYTES >= 2_000_000,
            "the read limit is below the 2,000,000 bytes the walker keeps"
        )
    };
    let fx = fixture();
    write(&fx.work, "src/big.py", &short_lines(400_000));
    commit_and_update(&fx, "a long source file");
    let head = git(&fx.work, &["rev-parse", "HEAD"]);
    assert_eq!(
        read_file(&fx.bare, &head, "src/big.py").expect("read").text.len(),
        400_000
    );
}

#[test]
fn local_snapshot_pins_detached_head_and_keeps_the_previous_commit() {
    let fixture = fixture();
    let source = &fixture.work;
    let first = git(source, &["rev-parse", "HEAD"]);
    git(source, &["remote", "add", "origin", "https://offline.invalid/repo.git"]);
    git(source, &["checkout", "--detach"]);
    let snapshot = fixture._tmp.path().join("local.git");
    corpus_core::git::snapshot_local(source, &snapshot).expect("snapshot of detached HEAD");
    assert_eq!(walk(&snapshot).expect("first tree").head_commit, first);

    write(source, "README.md", b"# New HEAD\n");
    git(source, &["add", "README.md"]);
    git(source, &["commit", "-qm", "second"]);
    let second = git(source, &["rev-parse", "HEAD"]);
    write(source, "README.md", b"# Uncommitted\n");
    corpus_core::git::snapshot_local(source, &snapshot).expect("update snapshot");
    assert_eq!(walk(&snapshot).expect("second tree").head_commit, second);
    assert_eq!(git(&snapshot, &["show", "HEAD:README.md"]), "# New HEAD");
    assert_eq!(git(&snapshot, &["show", &format!("{first}:README.md")]), "# Fixture");
}

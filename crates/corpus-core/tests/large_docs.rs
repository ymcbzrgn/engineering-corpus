//! A long README, spec or changelog is hand-written prose that answers questions, so Markdown and reStructuredText
//! outside a test folder may be as large as a source file. Every other document, configuration or data file keeps the
//! general cap, and the minified and generated checks still drop what only looks like a document.
#![cfg(unix)]

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use corpus_core::git::clone_bare;
use corpus_core::walk::{MAX_FILE_BYTES, MAX_SOURCE_FILE_BYTES, SkipReason, Walk, walk};

/// git with the user's global and system config switched off, so fixtures do not depend on the machine.
fn git(dir: &Path, args: &[&str]) {
    let out = Command::new("git")
        .current_dir(dir)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .args(["-c", "user.name=Fixture", "-c", "user.email=fixture@example.com"])
        .args(["-c", "commit.gpgsign=false"])
        .args(args)
        .output()
        .expect("git runs");
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
}

/// Prose of exactly `bytes` bytes: ordinary lines, no marker of a generated or minified file.
fn prose(bytes: usize) -> Vec<u8> {
    const LINE: &str = "The quick brown fox jumps over the lazy dog while the build waits.\n";
    let mut text = LINE.repeat(bytes / LINE.len() + 1).into_bytes();
    text.truncate(bytes);
    text
}

/// A table whose rows are 400 bytes each: over the walk's average-line limit for a minified file.
fn wide_table(bytes: usize) -> Vec<u8> {
    let row = format!("| {} |\n", "x".repeat(396));
    let mut text = row.repeat(bytes / row.len() + 1).into_bytes();
    text.truncate(bytes);
    text
}

/// A bare clone of a one-commit repo holding `files`.
fn bare_repo(files: &[(&str, Vec<u8>)]) -> (tempfile::TempDir, PathBuf) {
    let tmp = tempfile::tempdir().expect("tempdir");
    let work = tmp.path().join("work");
    fs::create_dir(&work).expect("mkdir work");
    git(&work, &["init", "-q", "-b", "main"]);
    for (rel, bytes) in files {
        let path = work.join(rel);
        fs::create_dir_all(path.parent().expect("has a parent")).expect("mkdir");
        fs::write(path, bytes).expect("write");
    }
    git(&work, &["add", "-A"]);
    git(&work, &["commit", "-q", "-m", "fixture"]);
    let bare = tmp.path().join("bare.git");
    clone_bare(&format!("file://{}", work.display()), "main", &bare).expect("bare clone");
    (tmp, bare)
}

fn kept(result: &Walk, path: &str) -> bool {
    result.files.iter().any(|file| file.path == path)
}

fn reason_of(result: &Walk, path: &str) -> Option<SkipReason> {
    result
        .skipped
        .iter()
        .find(|skipped| skipped.path == path)
        .map(|skipped| skipped.reason)
}

#[test]
fn a_markdown_or_rst_file_over_300000_bytes_is_indexed() {
    let over = MAX_FILE_BYTES as usize + 100_000;
    let (_tmp, bare) = bare_repo(&[
        ("docs/spec.md", prose(over)),
        ("docs/guide.rst", prose(over)),
        ("CHANGELOG.md", prose(over)),
    ]);
    let result = walk(&bare).expect("walk");
    for path in ["docs/spec.md", "docs/guide.rst", "CHANGELOG.md"] {
        assert!(kept(&result, path), "{path}: {:?}", result.skipped);
    }
}

#[test]
fn the_document_cap_is_the_source_cap_and_one_byte_more_is_too_large() {
    let cap = MAX_SOURCE_FILE_BYTES as usize;
    let (_tmp, bare) = bare_repo(&[("docs/limit.md", prose(cap)), ("docs/over.md", prose(cap + 1))]);
    let result = walk(&bare).expect("walk");
    assert!(kept(&result, "docs/limit.md"), "{:?}", result.skipped);
    assert_eq!(reason_of(&result, "docs/over.md"), Some(SkipReason::TooLarge));
}

#[test]
fn text_mdx_data_and_unknown_files_over_300000_bytes_stay_too_large() {
    let over = MAX_FILE_BYTES as usize + 1;
    let (_tmp, bare) = bare_repo(&[
        ("docs/notes.txt", prose(over)),
        ("docs/page.mdx", prose(over)),
        ("data/dump.json", prose(over)),
        ("conf/app.yaml", prose(over)),
        ("conf/app.toml", prose(over)),
        ("site/index.html", prose(over)),
        ("docs/dump.weird", prose(over)),
    ]);
    let result = walk(&bare).expect("walk");
    for path in [
        "docs/notes.txt",
        "docs/page.mdx",
        "data/dump.json",
        "conf/app.yaml",
        "conf/app.toml",
        "site/index.html",
        "docs/dump.weird",
    ] {
        assert_eq!(reason_of(&result, path), Some(SkipReason::TooLarge), "{path}");
    }
}

#[test]
fn a_markdown_file_in_a_test_folder_keeps_the_general_cap() {
    let over = MAX_FILE_BYTES as usize + 1;
    let (_tmp, bare) = bare_repo(&[
        ("tests/fixtures/big.md", prose(over)),
        ("spec/big.rst", prose(over)),
        ("docs/ok.md", prose(over)),
    ]);
    let result = walk(&bare).expect("walk");
    assert_eq!(reason_of(&result, "tests/fixtures/big.md"), Some(SkipReason::TooLarge));
    assert_eq!(reason_of(&result, "spec/big.rst"), Some(SkipReason::TooLarge));
    assert!(kept(&result, "docs/ok.md"));
}

#[test]
fn a_wide_or_generated_markdown_file_is_skipped_for_what_it_is() {
    let over = MAX_FILE_BYTES as usize + 100_000;
    let generated = [b"<!-- @generated -->\n".to_vec(), prose(over)].concat();
    let (_tmp, bare) = bare_repo(&[("docs/matrix.md", wide_table(over)), ("docs/api.md", generated)]);
    let result = walk(&bare).expect("walk");
    assert_eq!(reason_of(&result, "docs/matrix.md"), Some(SkipReason::Minified));
    assert_eq!(reason_of(&result, "docs/api.md"), Some(SkipReason::Generated));
}

#[test]
fn a_markdown_file_of_hundreds_of_thousands_of_short_lines_stays_too_large() {
    // 500,000 lines of "a": about 10,000 windows, hours of embedding for a file that says nothing.
    let lines = "a\n".repeat(500_000).into_bytes();
    let (_tmp, bare) = bare_repo(&[("docs/words.md", lines)]);
    let result = walk(&bare).expect("walk");
    assert_eq!(reason_of(&result, "docs/words.md"), Some(SkipReason::TooLarge));
}

#[test]
fn an_llms_full_or_llms_txt_page_is_generated_at_any_size_and_other_documents_stay() {
    // The sizes are those of three real files: a small page, a scraped site (a third party's docs) and its text dump.
    let (_tmp, bare) = bare_repo(&[
        ("public/llms-full.txt", prose(5_984)),
        ("references/llms-full.md", prose(1_077_327)),
        ("references/llms-txt.md", prose(813_089)),
        ("references/other.md", prose(337_580)),
        ("llms.txt", prose(3_079)),
        ("test/llms-txt.test.mjs", prose(2_093)),
    ]);
    let result = walk(&bare).expect("walk");
    for path in [
        "public/llms-full.txt",
        "references/llms-full.md",
        "references/llms-txt.md",
    ] {
        assert_eq!(reason_of(&result, path), Some(SkipReason::Generated), "{path}");
    }
    for path in ["references/other.md", "llms.txt", "test/llms-txt.test.mjs"] {
        assert!(kept(&result, path), "{path}: {:?}", result.skipped);
    }
}

//! A source file over the general cap (300,000 bytes) has a line ceiling of its own, 100,000 lines (0.1.1).
//!
//! Until now only Markdown and reStructuredText had one (40,000 lines). A data table or a generated file of short lines
//! sails through the minified check and costs one embedding per 50 lines: 200,000 lines of 9 bytes are 4,000 chunks, hours
//! of embedding for a file nobody searches for. Measured on 25 local gate and compare clones and on 74 clones in report 006:
//! no hand-written file has more than 46,251 lines. The numbers here are the walk's, so the tests name no constant of the
//! change: they fail today for what the walk does, not for a missing name.
#![cfg(unix)]

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use corpus_core::git::clone_bare;
use corpus_core::walk::{SkipReason, Walk, walk};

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

/// `lines` copies of `line` (which ends in a newline): text with no marker of a generated or minified file.
fn lines_of(line: &str, lines: usize) -> Vec<u8> {
    line.repeat(lines).into_bytes()
}

/// What a `tables/ucd.c` fixture is: a Unicode table, 200,000 lines of 9 bytes, 1.8 MB.
const TABLE_LINE: &str = "0x1F600,\n";

#[test]
fn a_source_file_of_200000_short_lines_is_too_large() {
    let (_tmp, bare) = bare_repo(&[("tables/ucd.c", lines_of(TABLE_LINE, 200_000))]);
    let result = walk(&bare).expect("walk");
    assert_eq!(reason_of(&result, "tables/ucd.c"), Some(SkipReason::TooLarge));
    assert!(!kept(&result, "tables/ucd.c"));
}

#[test]
fn a_source_file_of_900000_two_byte_lines_is_too_large() {
    // The fixture `tables/ones.rs`: 18,000 chunks, about three hours of embedding.
    let (_tmp, bare) = bare_repo(&[("tables/ones.rs", lines_of("0\n", 900_000))]);
    let result = walk(&bare).expect("walk");
    assert_eq!(reason_of(&result, "tables/ones.rs"), Some(SkipReason::TooLarge));
}

#[test]
fn the_ceiling_is_100000_lines_exactly() {
    let (_tmp, bare) = bare_repo(&[
        ("edge/at_the_ceiling.c", lines_of(TABLE_LINE, 100_000)),
        ("edge/over_the_ceiling.c", lines_of(TABLE_LINE, 100_001)),
    ]);
    let result = walk(&bare).expect("walk");
    assert!(
        kept(&result, "edge/at_the_ceiling.c"),
        "100,000 lines stay, skipped as {:?}",
        reason_of(&result, "edge/at_the_ceiling.c")
    );
    assert_eq!(
        reason_of(&result, "edge/over_the_ceiling.c"),
        Some(SkipReason::TooLarge),
        "100,001 lines are over"
    );
}

#[test]
fn a_real_sized_header_between_the_old_and_the_new_ceiling_is_kept() {
    // `exprtk.hpp` of the starred repos is the largest real file measured: 46,251 lines, 1.6 MB (under the 2,000,000-byte
    // cap of source files, so only the line ceiling could skip it).
    let line = "    x = table[i] * scale + offset;\n";
    let (_tmp, bare) = bare_repo(&[("include/exprtk.hpp", lines_of(line, 46_251))]);
    let result = walk(&bare).expect("walk");
    assert!(
        kept(&result, "include/exprtk.hpp"),
        "skipped as {:?}",
        reason_of(&result, "include/exprtk.hpp")
    );
}

#[test]
fn a_file_under_the_general_cap_is_never_judged_by_its_lines() {
    // 120,000 lines of 2 bytes are 240,000 bytes: a small file, always kept.
    let (_tmp, bare) = bare_repo(&[("small/many_lines.c", lines_of("a\n", 120_000))]);
    let result = walk(&bare).expect("walk");
    assert!(
        kept(&result, "small/many_lines.c"),
        "skipped as {:?}",
        reason_of(&result, "small/many_lines.c")
    );
}

#[test]
fn a_long_document_keeps_its_own_ceiling_of_40000_lines() {
    // 17-byte lines keep both files over the general cap (300,000 bytes) and under the document cap (2,000,000), so the
    // line ceiling is the only rule that can skip `long.md`: 60,000 lines are 1,020,000 bytes, 39,000 are 663,000.
    let prose = "A line of prose.\n";
    let (_tmp, bare) = bare_repo(&[
        ("docs/long.md", lines_of(prose, 60_000)),
        ("docs/ok.md", lines_of(prose, 39_000)),
    ]);
    let result = walk(&bare).expect("walk");
    assert_eq!(reason_of(&result, "docs/long.md"), Some(SkipReason::TooLarge));
    assert!(
        kept(&result, "docs/ok.md"),
        "skipped as {:?}",
        reason_of(&result, "docs/ok.md")
    );
}

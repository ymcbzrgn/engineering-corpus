//! Two rules of the walk for 0.1.1, both measured on 58 local clones (report 078):
//!
//! - a translation catalogue written as code (`i18n/de.ts`) is skipped as `translation` when its folder holds at least two
//!   other non-English language modules, whatever its size;
//! - a test written in a programming language and living in a test folder may be as large as any other source file
//!   (`MAX_SOURCE_FILE_BYTES`), except a vendored copy of a test framework (`gtest`, `gmock`); data and Markdown in a test
//!   folder keep the general cap, and the minified and generated checks still apply.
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

/// Source-looking text of exactly `bytes` bytes: ordinary lines, no marker of a generated or minified file.
fn source(bytes: usize) -> Vec<u8> {
    const LINE: &str = "    assert parse(\"value\") == expected, \"the parser keeps its result\"\n";
    let mut text = LINE.repeat(bytes / LINE.len() + 1).into_bytes();
    text.truncate(bytes);
    text
}

/// A few bytes of a translation catalogue written as code.
fn catalogue() -> Vec<u8> {
    b"export default { greeting: \"hello\", farewell: \"goodbye\" };\n".to_vec()
}

fn assert_all_kept(result: &Walk, paths: &[&str]) {
    for path in paths {
        assert!(
            kept(result, path),
            "{path} should be kept, skipped as {:?}",
            reason_of(result, path)
        );
    }
}

fn assert_all_skipped_as(result: &Walk, paths: &[&str], reason: SkipReason) {
    for path in paths {
        assert_eq!(reason_of(result, path), Some(reason), "{path}");
        assert!(!kept(result, path), "{path}");
    }
}

// Translation modules written as code: a set of language files in a translation folder is skipped.

#[test]
fn a_set_of_language_modules_in_a_translation_folder_is_skipped_as_translation() {
    let (_tmp, bare) = bare_repo(&[
        ("app/i18n/de.ts", catalogue()),
        ("app/i18n/fr.ts", catalogue()),
        ("app/i18n/es.ts", catalogue()),
        ("app/i18n/zh-CN.ts", catalogue()),
        ("app/i18n/en.ts", catalogue()),
        ("app/i18n/index.ts", catalogue()),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_skipped_as(
        &result,
        &[
            "app/i18n/de.ts",
            "app/i18n/fr.ts",
            "app/i18n/es.ts",
            "app/i18n/zh-CN.ts",
        ],
        SkipReason::Translation,
    );
    // The English catalogue is where the strings come from, and `index.ts` is code.
    assert_all_kept(&result, &["app/i18n/en.ts", "app/i18n/index.ts"]);
}

#[test]
fn a_lone_translation_module_or_one_with_a_single_translated_sibling_is_kept() {
    let (_tmp, bare) = bare_repo(&[
        ("a/i18n/zh.ts", catalogue()),
        ("a/i18n/en.ts", catalogue()),
        ("b/locales/de.ts", catalogue()),
        ("b/locales/fr.ts", catalogue()),
        ("b/locales/en.ts", catalogue()),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_kept(
        &result,
        &[
            "a/i18n/zh.ts",
            "a/i18n/en.ts",
            "b/locales/de.ts",
            "b/locales/fr.ts",
            "b/locales/en.ts",
        ],
    );
}

#[test]
fn modules_in_different_folders_are_not_each_others_siblings() {
    let (_tmp, bare) = bare_repo(&[
        ("i18n/de.ts", catalogue()),
        ("app/i18n/fr.ts", catalogue()),
        ("lib/i18n/es.ts", catalogue()),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_kept(&result, &["i18n/de.ts", "app/i18n/fr.ts", "lib/i18n/es.ts"]);
}

#[test]
fn the_lang_folder_and_ordinary_folders_are_left_alone() {
    let (_tmp, bare) = bare_repo(&[
        ("lang/de.ts", catalogue()),
        ("lang/fr.ts", catalogue()),
        ("lang/es.ts", catalogue()),
        ("src/de.ts", catalogue()),
        ("src/fr.ts", catalogue()),
        ("src/es.ts", catalogue()),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_kept(
        &result,
        &[
            "lang/de.ts",
            "lang/fr.ts",
            "lang/es.ts",
            "src/de.ts",
            "src/fr.ts",
            "src/es.ts",
        ],
    );
}

#[test]
fn modules_in_other_programming_languages_count_and_other_files_do_not() {
    let (_tmp, bare) = bare_repo(&[
        ("locales/pt_BR.py", b"MESSAGES = {\"hello\": \"ola\"}\n".to_vec()),
        ("locales/de.py", b"MESSAGES = {\"hello\": \"hallo\"}\n".to_vec()),
        ("locales/es.py", b"MESSAGES = {\"hello\": \"hola\"}\n".to_vec()),
        ("locales/__init__.py", b"from . import de\n".to_vec()),
        // A language the rule does not list: kept, as before.
        ("l10n/de.rs", b"pub const HELLO: &str = \"hallo\";\n".to_vec()),
        ("l10n/fr.rs", b"pub const HELLO: &str = \"salut\";\n".to_vec()),
        ("l10n/es.rs", b"pub const HELLO: &str = \"hola\";\n".to_vec()),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_skipped_as(
        &result,
        &["locales/pt_BR.py", "locales/de.py", "locales/es.py"],
        SkipReason::Translation,
    );
    assert_all_kept(
        &result,
        &["locales/__init__.py", "l10n/de.rs", "l10n/fr.rs", "l10n/es.rs"],
    );
}

#[test]
fn the_size_of_a_translation_module_does_not_change_the_rule() {
    let (_tmp, bare) = bare_repo(&[
        ("src/i18n/ru.ts", source(MAX_FILE_BYTES as usize + 100_000)),
        ("src/i18n/ja.ts", catalogue()),
        ("src/i18n/ko.ts", catalogue()),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_skipped_as(
        &result,
        &["src/i18n/ru.ts", "src/i18n/ja.ts", "src/i18n/ko.ts"],
        SkipReason::Translation,
    );
}

#[test]
fn the_translation_folder_is_matched_in_any_letter_case() {
    let (_tmp, bare) = bare_repo(&[
        ("Locales/de.ts", catalogue()),
        ("Locales/fr.ts", catalogue()),
        ("Locales/es.ts", catalogue()),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_skipped_as(
        &result,
        &["Locales/de.ts", "Locales/fr.ts", "Locales/es.ts"],
        SkipReason::Translation,
    );
}

// Test source up to the source cap: a test in a test folder is kept like any other source file.

#[test]
fn a_test_file_between_the_general_and_the_source_cap_is_indexed() {
    let over = MAX_FILE_BYTES as usize + 100_000;
    let (_tmp, bare) = bare_repo(&[
        ("tests/test_channels.py", source(over)),
        ("web/__tests__/app.test.ts", source(over)),
        ("src/test/java/BigTest.java", source(over)),
        ("spec/models/user_spec.rb", source(over)),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_kept(
        &result,
        &[
            "tests/test_channels.py",
            "web/__tests__/app.test.ts",
            "src/test/java/BigTest.java",
            "spec/models/user_spec.rb",
        ],
    );
}

#[test]
fn a_test_file_over_the_source_cap_is_still_too_large() {
    let (_tmp, bare) = bare_repo(&[("tests/test_huge.py", source(MAX_SOURCE_FILE_BYTES as usize + 1000))]);
    let result = walk(&bare).expect("walk");
    assert_eq!(reason_of(&result, "tests/test_huge.py"), Some(SkipReason::TooLarge));
}

#[test]
fn data_and_markdown_in_a_test_folder_keep_the_general_cap() {
    let over = MAX_FILE_BYTES as usize + 100_000;
    let (_tmp, bare) = bare_repo(&[
        ("tests/fixtures/big.json", source(over)),
        ("tests/data/big.yaml", source(over)),
        ("tests/notes.txt", source(over)),
        ("tests/page.html", source(over)),
        ("tests/fixtures/big.md", source(over)),
        ("tests/dump.weird", source(over)),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_skipped_as(
        &result,
        &[
            "tests/fixtures/big.json",
            "tests/data/big.yaml",
            "tests/notes.txt",
            "tests/page.html",
            "tests/fixtures/big.md",
            "tests/dump.weird",
        ],
        SkipReason::TooLarge,
    );
}

#[test]
fn a_vendored_test_framework_keeps_the_general_cap_and_the_projects_own_tests_do_not() {
    let over = MAX_FILE_BYTES as usize + 100_000;
    let (_tmp, bare) = bare_repo(&[
        ("test/gtest/gmock-gtest-all.cc", source(over)),
        ("test/gtest/gtest.h", source(over)),
        ("test/gtest/gmock/gmock.h", source(over)),
        ("test/format_test.cc", source(over)),
    ]);
    let result = walk(&bare).expect("walk");
    assert_all_skipped_as(
        &result,
        &[
            "test/gtest/gmock-gtest-all.cc",
            "test/gtest/gtest.h",
            "test/gtest/gmock/gmock.h",
        ],
        SkipReason::TooLarge,
    );
    assert_all_kept(&result, &["test/format_test.cc"]);
}

#[test]
fn a_big_test_file_still_goes_through_the_minified_and_generated_checks() {
    let over = MAX_FILE_BYTES as usize + 100_000;
    let mut generated = b"// Code generated by a script. DO NOT EDIT.\n".to_vec();
    generated.extend(source(over));
    let (_tmp, bare) = bare_repo(&[
        ("tests/test_one_line.js", vec![b'x'; over]),
        ("tests/test_generated.go", generated),
    ]);
    let result = walk(&bare).expect("walk");
    assert_eq!(reason_of(&result, "tests/test_one_line.js"), Some(SkipReason::Minified));
    assert_eq!(
        reason_of(&result, "tests/test_generated.go"),
        Some(SkipReason::Generated)
    );
}

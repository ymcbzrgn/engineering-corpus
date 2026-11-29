//! A file name no file system takes must not fail the whole secret scan (0.1.1).
//!
//! Git has no limit on a name; Linux and macOS accept 255 bytes. The scan hard-links its copy of each file under the file's
//! own name so that the scanner's path rules see it, and a longer name made `hard_link` fail with "File name too long", which
//! failed the whole repo ("cannot prepare the secret scan"). The fix scans such a file under the neutral name only: it is
//! still scanned. The tests run the real Betterleaks (CI installs it; the masking test needs it too), so a missing binary
//! fails them with its own message, not with a false green.
#![cfg(unix)]

use corpus_core::secrets::scan;
use corpus_core::walk::FileBlob;

fn blob(path: &str, text: &str) -> FileBlob {
    FileBlob {
        path: path.to_owned(),
        blob_sha: "0".repeat(40),
        text: text.to_owned(),
    }
}

/// A string shaped like a GitHub token, which Betterleaks flags (rule `github-pat`). It is built from pieces, so no
/// line of this file holds it whole and the repo's own pre-commit scan does not flag the test.
fn fake_token() -> String {
    ["ghp", "_", "aZ3kQ9xV2mB7nR4tY8wC1dF6gH0jL5pS3uEa"].concat()
}

fn with_secret() -> String {
    format!("# example\nGITHUB_TOKEN={}\n", fake_token())
}

/// 300 bytes of name plus the extension: over the 255 bytes a file system takes.
fn long_name() -> String {
    format!("docs/{}.md", "n".repeat(300))
}

#[test]
fn a_file_name_no_file_system_takes_does_not_fail_the_whole_scan() {
    let files = [blob("docs/ok.md", "plain text\n"), blob(&long_name(), "plain text\n")];
    let findings = scan(&files).expect("a name no file system takes is scanned under the neutral name only");
    assert!(findings.is_empty(), "{findings:?}");
}

#[test]
fn a_secret_in_a_file_with_such_a_name_is_still_found() {
    let name = long_name();
    let files = [blob("docs/ok.md", "plain text\n"), blob(&name, &with_secret())];
    let findings = scan(&files).expect("the scan runs");
    assert!(
        findings
            .iter()
            .any(|finding| finding.path == name && finding.rule == "github-pat"),
        "no finding for the long-named file: {findings:?}"
    );
    assert!(findings.iter().all(|finding| finding.path == name), "{findings:?}");
}

#[test]
fn a_secret_in_a_file_with_an_ordinary_name_is_found() {
    // The control for the token above: the same text under a short name must be flagged today and after the change.
    let files = [blob("src/config.py", &with_secret())];
    let findings = scan(&files).expect("the scan runs");
    assert!(
        findings
            .iter()
            .any(|finding| finding.path == "src/config.py" && finding.rule == "github-pat"),
        "{findings:?}"
    );
}

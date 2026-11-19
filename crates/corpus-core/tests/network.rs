#![cfg(unix)]
//! Opt-in checks against the real slice repos on GitHub:
//! `cargo test -p corpus-core --test network -- --ignored --nocapture`

use std::convert::Infallible;

use corpus_core::chunk::{chunk_text, header};
use corpus_core::git::clone_bare;
use corpus_core::walk::walk;

/// About 1024 tokens of code, measured in bytes; the real token counter arrives with the embedder.
const BYTE_BUDGET: usize = 4096;

#[test]
#[ignore = "needs network access to github.com"]
fn slice_repos_clone_and_walk() {
    let tmp = tempfile::tempdir().expect("tempdir");
    for (url, branch, expected) in [
        ("https://github.com/sindresorhus/ky", "main", "source/index.ts"),
        (
            "https://github.com/pallets/itsdangerous",
            "main",
            "src/itsdangerous/signer.py",
        ),
        ("https://github.com/BurntSushi/walkdir", "master", "src/lib.rs"),
    ] {
        let dir = tmp.path().join(url.rsplit('/').next().expect("repo name"));
        clone_bare(url, branch, &dir).expect("clone");
        let result = walk(&dir).expect("walk");
        assert_eq!(result.head_commit.len(), 40);
        assert!(
            result.files.iter().any(|f| f.path == expected),
            "{url}: {expected} missing"
        );
        eprintln!(
            "{url} @ {}: {} kept, {} skipped",
            &result.head_commit[..7],
            result.files.len(),
            result.skipped.len()
        );
        for skip in &result.skipped {
            eprintln!("    skip {:?}: {}", skip.reason, skip.path);
        }

        let repo = url.trim_start_matches("https://github.com/");
        let (mut chunks, mut over_budget) = (0, 0);
        for file in &result.files {
            let pieces = chunk_text(&file.text, &header(repo, &file.path), BYTE_BUDGET, |t| {
                Ok::<_, Infallible>(t.len())
            })
            .expect("chunk");
            let mut covered = vec![false; file.text.split_inclusive('\n').count()];
            for piece in &pieces {
                covered[piece.start_line - 1..piece.end_line].fill(true);
            }
            for (i, line) in file.text.split_inclusive('\n').enumerate() {
                assert!(
                    line.trim().is_empty() || covered[i],
                    "{url}: {}:{} is not covered",
                    file.path,
                    i + 1
                );
            }
            chunks += pieces.len();
            over_budget += pieces.iter().filter(|p| p.over_budget).count();
        }
        eprintln!("    {chunks} chunks, {over_budget} over budget");
    }
}

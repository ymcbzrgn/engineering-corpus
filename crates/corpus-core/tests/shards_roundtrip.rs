//! Integration tests for the split `embed_key` shard pipeline:
//! export missing chunks -> embed `.jsonl` to `ECVEC01\0` -> merge into LanceDB by `embed_key`.
//! Proves shard-merged vectors and search rankings match direct `index_repo` bit-for-bit, already-indexed chunks are
//! skipped on export, and incremental updates embed only changed chunks.
#![cfg(unix)]

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use corpus_core::embed::{EmbedError, TextEmbedder};
use corpus_core::index::{RepoToIndex, export_missing_chunks, index_repo, index_repo_with_shards, search};
use corpus_core::secrets::SecretScan;
use corpus_core::shards::embed_shard_file;
use corpus_core::store::Store;

const DIM: usize = 8;

/// Deterministic normalized embedder that counts how many times `embed_documents` was called.
struct CountingEmbedder {
    profile: String,
    embed_calls: usize,
    embedded_texts: usize,
}

impl CountingEmbedder {
    fn new() -> Self {
        Self {
            profile: "test-granite@deadbeef/fp32 max 1024 tokens, pipeline 1".to_owned(),
            embed_calls: 0,
            embedded_texts: 0,
        }
    }

    fn vector_for(text: &str) -> Vec<f32> {
        let mut raw = [0.0_f32; DIM];
        for (i, byte) in text.bytes().enumerate() {
            raw[i % DIM] += f32::from(byte) * 0.01;
        }
        raw[0] += 1.0;
        let norm = raw.iter().map(|x| x * x).sum::<f32>().sqrt();
        raw.into_iter().map(|x| x / norm).collect()
    }
}

impl TextEmbedder for CountingEmbedder {
    fn dim(&self) -> usize {
        DIM
    }

    fn max_tokens(&self) -> usize {
        1024
    }

    fn count_tokens(&self, text: &str) -> Result<usize, EmbedError> {
        Ok(text.split_whitespace().count().max(1))
    }

    fn embed_documents(&mut self, texts: &[String]) -> Result<Vec<Vec<f32>>, EmbedError> {
        self.embed_calls += 1;
        self.embedded_texts += texts.len();
        Ok(texts.iter().map(|t| Self::vector_for(t)).collect())
    }

    fn embed_query(&mut self, query: &str) -> Result<Vec<f32>, EmbedError> {
        Ok(Self::vector_for(query))
    }

    fn profile(&self) -> &str {
        &self.profile
    }
}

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

fn make_work_repo(tmp: &Path, name: &str, files: &[(&str, &str)]) -> PathBuf {
    let work = tmp.join(name);
    fs::create_dir_all(&work).expect("mkdir work");
    git(&work, &["init", "-q", "-b", "main"]);
    for (rel, body) in files {
        let path = work.join(rel);
        fs::create_dir_all(path.parent().expect("parent")).expect("mkdir parent");
        fs::write(&path, body).expect("write file");
    }
    git(&work, &["add", "-A"]);
    git(&work, &["commit", "-q", "-m", "initial"]);
    work
}

#[tokio::test]
async fn shard_round_trip_matches_direct_index_and_skips_already_stored_chunks() {
    let tmp = tempfile::tempdir().expect("tempdir");
    let work_a = make_work_repo(
        tmp.path(),
        "repo_a",
        &[
            ("LICENSE", "MIT License\n"),
            (
                "src/hmac.rs",
                "pub fn verify_hmac(sig: &[u8], msg: &[u8]) -> bool {\n    sig == msg\n}\n",
            ),
            (
                "src/retry.rs",
                "pub fn exponential_backoff(attempt: u32) -> u64 {\n    100u64 << attempt\n}\n",
            ),
        ],
    );
    let url_a = format!("file://{}", work_a.display());
    let repo_id = "github.com/example/alpha";
    let spec = RepoToIndex {
        canonical_id: repo_id,
        url: &url_a,
        branch: "main",
        licence_class: "P",
        licence_spdx: Some("MIT"),
        licence_source: "declared",
        licence_overrides: &[],
        commit: None,
        scan: SecretScan::Skip,
    };

    // 1. Direct index baseline.
    let direct_clones = tmp.path().join("direct/repos");
    let direct_store = Store::open(tmp.path().join("direct/index").to_str().unwrap(), DIM)
        .await
        .expect("open direct store");
    let mut direct_embedder = CountingEmbedder::new();
    let direct_report = index_repo(&spec, &direct_clones, &mut direct_embedder, &direct_store)
        .await
        .expect("direct index");
    assert!(direct_report.chunks >= 2);
    assert_eq!(direct_embedder.embed_calls, 1);

    // 2. Shard path on a fresh node store: export -> embed shard -> merge shard.
    let node_clones = tmp.path().join("node/repos");
    let node_store = Store::open(tmp.path().join("node/index").to_str().unwrap(), DIM)
        .await
        .expect("open node store");
    let export_embedder = CountingEmbedder::new();
    let missing = export_missing_chunks(
        repo_id,
        &url_a,
        "main",
        None,
        SecretScan::Skip,
        &node_clones,
        &export_embedder,
        &node_store,
    )
    .await
    .expect("export missing");
    assert_eq!(missing.len(), direct_report.chunks);

    let shard_jsonl = tmp.path().join("shards/shard-0000.jsonl");
    fs::create_dir_all(shard_jsonl.parent().unwrap()).expect("mkdir shards");
    let mut jsonl = String::new();
    for (k, text) in &missing {
        jsonl.push_str(&serde_json::json!({ "embed_key": k, "embed_text": text }).to_string());
        jsonl.push('\n');
    }
    fs::write(&shard_jsonl, jsonl).expect("write jsonl");

    let shard_ecvec = tmp.path().join("vectors/shard-0000.ecvec");
    let mut gpu_embedder = CountingEmbedder::new();
    let stats = embed_shard_file(&shard_jsonl, &shard_ecvec, &mut gpu_embedder).expect("embed shard");
    assert_eq!(stats.total_rows, missing.len());
    assert_eq!(stats.unique_embedded, missing.len());

    let mut merge_embedder = CountingEmbedder::new();
    let merge_report = index_repo_with_shards(
        &spec,
        &node_clones,
        &mut merge_embedder,
        &node_store,
        std::slice::from_ref(&shard_ecvec),
    )
    .await
    .expect("merge shard");
    assert_eq!(merge_report.chunks, direct_report.chunks);
    assert_eq!(merge_report.reused, direct_report.chunks);
    assert_eq!(
        merge_embedder.embed_calls, 0,
        "merge must reuse 100% of vectors from the shard without calling embed_documents"
    );

    // 3. Vectors stored via shard merge match direct index bit-for-bit, and search hits match identically.
    let direct_vecs = direct_store.vectors_by_key(repo_id).await.expect("direct vecs");
    let merged_vecs = node_store.vectors_by_key(repo_id).await.expect("merged vecs");
    assert_eq!(direct_vecs, merged_vecs);

    let mut query_embedder = CountingEmbedder::new();
    let direct_hits = search(
        "verify hmac signature",
        10,
        None,
        None,
        &mut query_embedder,
        &direct_store,
    )
    .await
    .expect("direct search");
    let merged_hits = search(
        "verify hmac signature",
        10,
        None,
        None,
        &mut query_embedder,
        &node_store,
    )
    .await
    .expect("merged search");
    let direct_ids: Vec<_> = direct_hits.iter().map(|h| (&h.hit.path, h.hit.start_line)).collect();
    let merged_ids: Vec<_> = merged_hits.iter().map(|h| (&h.hit.path, h.hit.start_line)).collect();
    assert_eq!(direct_ids, merged_ids);

    // 4. Exporting again on the already-indexed node store skips every chunk (0 missing).
    let missing_after = export_missing_chunks(
        repo_id,
        &url_a,
        "main",
        None,
        SecretScan::Skip,
        &node_clones,
        &export_embedder,
        &node_store,
    )
    .await
    .expect("export after merge");
    assert!(
        missing_after.is_empty(),
        "already-indexed chunks must be skipped on subsequent export"
    );

    // 5. Commit drift: if the repo adds one new file, unchanged chunks still reuse stored/shard vectors and only the
    //    new file's chunk embeds on CPU.
    fs::write(
        work_a.join("src/new_file.rs"),
        "pub fn extra_helper() -> usize { 42 }\n",
    )
    .expect("write new");
    git(&work_a, &["add", "-A"]);
    git(&work_a, &["commit", "-q", "-m", "add helper"]);
    let mut drift_embedder = CountingEmbedder::new();
    let drift_report = index_repo_with_shards(
        &spec,
        &node_clones,
        &mut drift_embedder,
        &node_store,
        std::slice::from_ref(&shard_ecvec),
    )
    .await
    .expect("merge with drift");
    assert_eq!(drift_report.reused, direct_report.chunks);
    assert_eq!(drift_embedder.embedded_texts, 1);
}

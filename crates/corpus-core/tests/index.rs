#![cfg(unix)]

use std::fs;
use std::path::Path;
use std::process::Command;

use corpus_core::abstain::{MAX_LOWERING, PROBES, calibrate};
use corpus_core::deps::PackageQuery;
use corpus_core::doc_kind::DocKind;
use corpus_core::embed::{EmbedError, NO_MATCH_BELOW, TextEmbedder};
use corpus_core::fusion::RERANK_DEPTH;
use corpus_core::grep::GrepError;
use corpus_core::index::{
    IndexError, RepoToIndex, candidates, clone_dir, deep_search, grep_scanned, hit_packages, index_repo, package_facts,
    prepare_repo, read_scanned, remove_repo, search, usage,
};
use corpus_core::read::{MAX_READ_BYTES, ReadError};
use corpus_core::rerank::TextReranker;
use corpus_core::secrets::SecretScan;
use corpus_core::store::{ChunkRow, DependencyRow, Store, StoreError};
use corpus_core::terms::terms;
use corpus_core::usage::{ErrorPath, Reach};

const DIM: usize = 64;

/// Bag-of-words hashing into 64 buckets: deterministic and model-free, enough to rank by shared words.
struct HashEmbedder;

fn hash_vector(text: &str) -> Vec<f32> {
    let mut v = vec![0.0f32; DIM];
    for token in text
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|t| !t.is_empty())
    {
        let mut h: u64 = 0xcbf2_9ce4_8422_2325;
        for byte in token.to_ascii_lowercase().bytes() {
            h ^= u64::from(byte);
            h = h.wrapping_mul(0x0100_0000_01b3);
        }
        v[(h % DIM as u64) as usize] += 1.0;
    }
    let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    if norm == 0.0 {
        v[0] = 1.0;
        return v;
    }
    v.iter().map(|x| x / norm).collect()
}

impl TextEmbedder for HashEmbedder {
    fn dim(&self) -> usize {
        DIM
    }
    fn max_tokens(&self) -> usize {
        200
    }
    fn count_tokens(&self, text: &str) -> Result<usize, EmbedError> {
        Ok(text.split_whitespace().count())
    }
    fn embed_documents(&mut self, texts: &[String]) -> Result<Vec<Vec<f32>>, EmbedError> {
        Ok(texts.iter().map(|t| hash_vector(t)).collect())
    }
    fn embed_query(&mut self, query: &str) -> Result<Vec<f32>, EmbedError> {
        Ok(hash_vector(query))
    }
    fn profile(&self) -> &str {
        "hash-v1"
    }
}

/// The test embedder under a profile of the test's choice, counting the documents it embeds.
struct Counting {
    profile: &'static str,
    embedded: usize,
}

impl TextEmbedder for Counting {
    fn dim(&self) -> usize {
        DIM
    }
    fn max_tokens(&self) -> usize {
        200
    }
    fn count_tokens(&self, text: &str) -> Result<usize, EmbedError> {
        Ok(text.split_whitespace().count())
    }
    fn embed_documents(&mut self, texts: &[String]) -> Result<Vec<Vec<f32>>, EmbedError> {
        self.embedded += texts.len();
        Ok(texts.iter().map(|t| hash_vector(t)).collect())
    }
    fn embed_query(&mut self, query: &str) -> Result<Vec<f32>, EmbedError> {
        Ok(hash_vector(query))
    }
    fn profile(&self) -> &str {
        self.profile
    }
}

fn git(dir: &Path, args: &[&str]) -> String {
    let out = Command::new("git")
        .current_dir(dir)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .args([
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.com",
            "-c",
            "commit.gpgsign=false",
        ])
        .args(args)
        .output()
        .expect("git runs");
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout).expect("utf-8 output").trim().to_owned()
}

fn write(root: &Path, rel: &str, text: &str) {
    let path = root.join(rel);
    fs::create_dir_all(path.parent().expect("has a parent")).expect("mkdir");
    fs::write(path, text).expect("write");
}

const SIGNER: &str = "def verify_signature(key, message, signature):\n    \"\"\"Verify an HMAC signature.\"\"\"\n    return hmac.compare_digest(sign(key, message), signature)\n";
const WALKER: &str = "pub fn walk_directory_recursively(root: &Path) -> Vec<PathBuf> {\n    todo_list(root)\n}\n";

/// Lockfiles are not chunks: the walker skips them, and the evidence pass reads them.
const CARGO_LOCK: &str = "version = 4\n\n[[package]]\nname = \"serde_json\"\nversion = \"1.0.145\"\nsource = \"registry+https://github.com/rust-lang/crates.io-index\"\n";

struct Fixture {
    tmp: tempfile::TempDir,
    work: std::path::PathBuf,
}

impl Fixture {
    fn new() -> Self {
        Self::with_files(&[
            ("src/signer.py", SIGNER),
            ("src/walk.rs", WALKER),
            ("README.md", "# Demo\n\nA fixture repository.\n"),
            ("Cargo.lock", CARGO_LOCK),
            ("yarn.lock", "# yarn lockfile v1\n"),
        ])
    }

    fn with_files(files: &[(&str, &str)]) -> Self {
        let tmp = tempfile::tempdir().expect("tempdir");
        let work = tmp.path().join("work");
        fs::create_dir(&work).expect("mkdir");
        git(&work, &["init", "-q", "-b", "main"]);
        for (path, text) in files {
            write(&work, path, text);
        }
        git(&work, &["add", "-A"]);
        git(&work, &["commit", "-q", "-m", "first"]);
        Self { tmp, work }
    }

    fn url(&self) -> String {
        format!("file://{}", self.work.display())
    }

    fn repo<'a>(&self, url: &'a str) -> RepoToIndex<'a> {
        RepoToIndex {
            canonical_id: "github.com/fixture/demo",
            url,
            branch: "main",
            licence_class: "P",
            licence_spdx: Some("MIT"),
            licence_source: "config",
            licence_overrides: &[],
            commit: None,
            scan: SecretScan::Skip,
        }
    }

    async fn store(&self) -> Store {
        let uri = self.tmp.path().join("index");
        Store::open(uri.to_str().expect("utf-8 path"), DIM)
            .await
            .expect("open store")
    }
}

#[tokio::test(flavor = "multi_thread")]
async fn index_then_search_finds_the_relevant_file() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    assert_eq!((report.files, report.chunks, report.over_budget), (3, 3, 0));
    assert_eq!(report.head_commit, git(&fx.work, &["rev-parse", "HEAD"]));
    assert!(
        clone_dir(&clones, "github.com/fixture/demo")
            .expect("dir")
            .join("HEAD")
            .exists()
    );

    let hits = search("verify hmac signature", 2, None, None, &mut HashEmbedder, &store)
        .await
        .expect("search");
    let top = &hits[0].hit;
    assert_eq!(
        (top.path.as_str(), top.start_line, top.end_line),
        ("src/signer.py", 1, 3)
    );
    assert_eq!(
        (top.text.as_str(), top.commit.as_str()),
        (SIGNER, report.head_commit.as_str())
    );
    assert_eq!(
        (
            top.language.as_str(),
            top.licence_class.as_str(),
            top.licence_spdx.as_deref()
        ),
        ("Python", "P", Some("MIT"))
    );
    assert!(top.score > hits[1].hit.score);
    assert!(hits[0].matched_terms.contains(&"hmac".to_owned()));
}

#[tokio::test(flavor = "multi_thread")]
async fn search_finds_an_identifier_through_the_full_text_list() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    // The test embedder keeps `todoList` whole, so no chunk is nearer than another...
    let vector = HashEmbedder.embed_query("todoList").expect("embed");
    let dense = store.nearest(&vector, 3, None, None).await.expect("nearest");
    assert!(dense.iter().all(|h| h.score.abs() < 1e-6));
    // ...and only the full-text list, which cuts it into todo and list, ties it to walk.rs's `todo_list`.
    let hits = search("todoList", 1, None, None, &mut HashEmbedder, &store)
        .await
        .expect("search");
    assert_eq!(hits[0].hit.path, "src/walk.rs");
    assert!((hits[0].hit.score - 0.5).abs() < 1e-6);
    // Why it matched: first in the full-text list, through two of the query's terms.
    assert_eq!(hits[0].keyword_rank, Some(1));
    assert!(hits[0].dense_rank.is_some());
    assert_eq!(hits[0].matched_terms, ["todo", "list"]);
}

#[tokio::test(flavor = "multi_thread")]
async fn candidates_lists_every_fused_chunk_in_the_order_search_ranks_them() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let query = "verify hmac signature";
    let all = candidates(query, None, &mut HashEmbedder, &store)
        .await
        .expect("candidates");
    // Uncut: all three chunks of the fixture, though a search for two keeps two.
    let kept = search(query, 2, None, None, &mut HashEmbedder, &store)
        .await
        .expect("search");
    assert_eq!((all.len(), kept.len()), (3, 2));
    // Ranked as `search` ranks them: the same chunks, the same scores, the same ranks in each list.
    let every = search(query, 100, None, None, &mut HashEmbedder, &store)
        .await
        .expect("search");
    let seen = |hits: &[corpus_core::index::SearchHit]| {
        hits.iter()
            .map(|h| {
                (
                    h.hit.path.clone(),
                    h.hit.start_line,
                    h.hit.score,
                    h.dense_rank,
                    h.keyword_rank,
                )
            })
            .collect::<Vec<_>>()
    };
    assert_eq!(seen(&all), seen(&every));
    assert_eq!(seen(&all[..2]), seen(&kept));
    // A scoped list holds only that repo's chunks.
    let none = candidates(
        query,
        Some(&["github.com/nobody/nothing".to_owned()]),
        &mut HashEmbedder,
        &store,
    )
    .await
    .expect("candidates");
    assert!(none.is_empty());
}

#[tokio::test(flavor = "multi_thread")]
async fn search_matches_candidates_top_k_including_text_and_matched_terms() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let query = "verify hmac signature";
    let all = candidates(query, None, &mut HashEmbedder, &store)
        .await
        .expect("candidates");
    let kept = search(query, 2, None, None, &mut HashEmbedder, &store)
        .await
        .expect("search");
    assert_eq!(kept.len(), 2);
    for (a, b) in all[..2].iter().zip(&kept) {
        assert_eq!(a.hit, b.hit);
        assert_eq!(a.dense_rank, b.dense_rank);
        assert_eq!(a.keyword_rank, b.keyword_rank);
        assert_eq!(a.matched_terms, b.matched_terms);
        assert_eq!(a.similarity, b.similarity);
        assert!(!b.hit.text.is_empty());
    }
}

#[tokio::test(flavor = "multi_thread")]
async fn calibrating_an_index_with_no_chunks_keeps_the_calibrated_line() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let line = calibrate(&mut HashEmbedder, &store).await.expect("calibrate");
    assert!((line - NO_MATCH_BELOW).abs() < 1e-6);
}

#[tokio::test(flavor = "multi_thread")]
async fn calibrating_follows_how_near_the_index_holds_the_probes() {
    // An index whose chunks share no words with the probes: they all miss, the line falls to its floor.
    let far = Fixture::new();
    let far_store = far.store().await;
    index_repo(
        &far.repo(&far.url()),
        &far.tmp.path().join("clones"),
        &mut HashEmbedder,
        &far_store,
    )
    .await
    .expect("index");
    let low = calibrate(&mut HashEmbedder, &far_store).await.expect("calibrate");
    assert!((low - (NO_MATCH_BELOW - MAX_LOWERING)).abs() < 1e-6, "{low}");
    // An index with a file about each probe: they are all answered, so the line rises.
    let files: Vec<(String, String)> = PROBES
        .iter()
        .enumerate()
        .map(|(i, probe)| (format!("src/probe_{i}.py"), format!("# {probe}\n").repeat(4)))
        .collect();
    let borrowed: Vec<(&str, &str)> = files.iter().map(|(p, t)| (p.as_str(), t.as_str())).collect();
    let near = Fixture::with_files(&borrowed);
    let near_store = near.store().await;
    index_repo(
        &near.repo(&near.url()),
        &near.tmp.path().join("clones"),
        &mut HashEmbedder,
        &near_store,
    )
    .await
    .expect("index");
    let high = calibrate(&mut HashEmbedder, &near_store).await.expect("calibrate");
    assert!(high > NO_MATCH_BELOW, "{high}");
}

#[tokio::test(flavor = "multi_thread")]
async fn the_chunk_version_moves_with_every_change_to_the_index() {
    let fx = Fixture::new();
    let store = fx.store().await;
    assert_eq!(store.chunk_version().await.expect("version"), None);
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let indexed = store.chunk_version().await.expect("version");
    assert!(indexed.is_some());
    assert_eq!(store.chunk_version().await.expect("version"), indexed);
    remove_repo("github.com/fixture/demo", &clones, &store)
        .await
        .expect("remove");
    let removed = store.chunk_version().await.expect("version");
    assert!(removed > indexed, "{removed:?} {indexed:?}");
}

#[tokio::test(flavor = "multi_thread")]
async fn indexing_records_definitions_and_references() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    assert!(report.symbols >= 3, "{} symbols", report.symbols);
    let defs = store
        .symbols("verify_signature", true, None, 10)
        .await
        .expect("definitions");
    assert_eq!(
        defs.iter()
            .map(|s| (s.path.as_str(), s.kind.as_str(), s.name_line, s.start_line, s.end_line))
            .collect::<Vec<_>>(),
        [("src/signer.py", "function", 1, 1, 3)]
    );
    assert_eq!(defs[0].commit, report.head_commit);
    let calls = store.symbols("todo_list", false, None, 10).await.expect("references");
    assert_eq!(
        calls.iter().map(|s| (s.path.as_str(), s.name_line)).collect::<Vec<_>>(),
        [("src/walk.rs", 2)]
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn indexing_records_dependency_facts_and_the_files_not_parsed() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let (facts, not_parsed) = store
        .dependencies_of("github.com/fixture/demo")
        .await
        .expect("dependencies");
    assert_eq!(
        facts,
        [DependencyRow {
            repo: "github.com/fixture/demo".to_owned(),
            commit: report.head_commit.clone(),
            path: "Cargo.lock".to_owned(),
            line: 3,
            ecosystem: "cargo".to_owned(),
            name: "serde-json".to_owned(),
            written: "serde_json".to_owned(),
            version: Some("1.0.145".to_owned()),
            constraint: None,
            marker: None,
            source_kind: "registry".to_owned(),
            source_url: "https://github.com/rust-lang/crates.io-index".to_owned(),
            source_rev: None,
            scope: None,
        }]
    );
    assert_eq!(
        not_parsed
            .iter()
            .map(|row| (row.path.as_str(), row.reason.as_str(), row.commit == report.head_commit))
            .collect::<Vec<_>>(),
        [("yarn.lock", "no reader for yarn.lock", true)]
    );
    assert_eq!((report.dependencies, report.not_parsed), (1, not_parsed));
}

#[tokio::test(flavor = "multi_thread")]
async fn a_package_check_finds_the_facts_and_the_files_where_the_package_may_hide() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let query = |spec: &str| PackageQuery::parse(spec).expect("a valid query");

    // Any ecosystem: the Cargo fact matches by its normal name, and yarn.lock may hide an npm package of that name.
    let any = package_facts(&store, &query("Serde_JSON@1.0"), None)
        .await
        .expect("check");
    assert_eq!(
        any.facts
            .iter()
            .map(|f| (f.path.as_str(), f.version.as_deref()))
            .collect::<Vec<_>>(),
        [("Cargo.lock", Some("1.0.145"))]
    );
    assert_eq!(
        any.not_parsed.iter().map(|r| r.path.as_str()).collect::<Vec<_>>(),
        ["yarn.lock"]
    );
    let cargo = package_facts(&store, &query("cargo:serde_json"), None)
        .await
        .expect("check");
    assert_eq!((cargo.facts.len(), cargo.not_parsed.len()), (1, 0));
    let newer = package_facts(&store, &query("serde_json@2"), None)
        .await
        .expect("check");
    assert!(newer.facts.is_empty());
    let elsewhere = package_facts(
        &store,
        &query("serde_json"),
        Some(&["github.com/other/repo".to_owned()]),
    )
    .await
    .expect("check");
    assert!(elsewhere.facts.is_empty() && elsewhere.not_parsed.is_empty());
}

#[tokio::test(flavor = "multi_thread")]
async fn indexing_reports_the_commit_date_and_the_newest_tag() {
    let fx = Fixture::new();
    git(&fx.work, &["tag", "-a", "v0.1.0", "-m", "first release"]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    // Git writes UTC as `Z` (CI runs in UTC); the index always writes the offset.
    let date = git(&fx.work, &["log", "-1", "--format=%cI"]);
    let date = date
        .strip_suffix('Z')
        .map_or_else(|| date.clone(), |utc| format!("{utc}+00:00"));
    assert_eq!(report.head_commit_date, Some(date));
    let tag = report.newest_tag.expect("a version tag");
    assert_eq!(
        (tag.tag.as_str(), tag.commit.as_str()),
        ("v0.1.0", report.head_commit.as_str())
    );
    assert_eq!(report.upstream_error, None);
}

/// A small service that depends on requests and calls `requests.get` twice, and a helper whose own `get` is not it.
const SERVICE: &str = "import requests\n\n\ndef status(url):\n    try:\n        return requests.get(url, timeout=5).status_code\n    except requests.RequestException:\n        return None\n\n\ndef body(url):\n    return requests.get(url).text\n\n\ndef via(session, url):\n    return session.get(url)\n";
const HELPERS: &str = "def lookup(mapping, key):\n    return mapping.get(key)\n";

#[tokio::test(flavor = "multi_thread")]
async fn usage_finds_the_call_sites_of_an_api_where_its_package_is_imported() {
    let fx = Fixture::with_files(&[
        ("requirements.txt", "requests==2.32.3\n"),
        ("app/service.py", SERVICE),
        ("app/helpers.py", HELPERS),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let query = |spec: &str| PackageQuery::parse(spec).expect("a valid query");

    let found = usage(&store, &clones, &query("pypi:requests@2"), "get", None, None, 100)
        .await
        .expect("usage");
    let version = vec!["2.32.3".to_owned()];
    assert_eq!(
        found
            .call_sites
            .iter()
            .map(|c| (
                c.path.as_str(),
                c.line,
                c.reach,
                c.error_path,
                c.error_line,
                c.versions.clone()
            ))
            .collect::<Vec<_>>(),
        [
            (
                "app/service.py",
                6,
                Reach::Direct,
                ErrorPath::Caught,
                7,
                version.clone()
            ),
            (
                "app/service.py",
                12,
                Reach::Direct,
                ErrorPath::Unhandled,
                12,
                version.clone()
            ),
            ("app/service.py", 16, Reach::Method, ErrorPath::Unhandled, 16, version),
        ]
    );
    let first = &found.call_sites[0];
    assert_eq!(
        (first.commit.as_str(), first.language.as_str()),
        (report.head_commit.as_str(), "Python")
    );
    assert_eq!(first.context_start, 4);
    let context = first.context.as_deref().expect("indexed lines");
    assert!(context.starts_with("def status(url):\n") && context.contains("except requests.RequestException:"));
    assert_eq!((found.dependents, found.dependents_without_calls.len()), (1, 0));

    // The repo depends on requests but never calls `post`.
    let no_post = usage(&store, &clones, &query("pypi:requests"), "post", None, None, 100)
        .await
        .expect("usage");
    assert!(no_post.call_sites.is_empty());
    assert_eq!(no_post.dependents_without_calls, ["github.com/fixture/demo"]);
    // Nobody here depends on httpx, or on requests 3.
    for spec in ["pypi:httpx", "pypi:requests@3"] {
        let none = usage(&store, &clones, &query(spec), "get", None, None, 100)
            .await
            .expect("usage");
        assert!(none.call_sites.is_empty() && none.dependents == 0, "{spec}");
    }
}

/// An npm lockfile for one package at one version, as npm 7 and later write it.
fn package_lock(name: &str, version: &str) -> String {
    format!(
        "{{\n  \"name\": \"app\",\n  \"lockfileVersion\": 3,\n  \"packages\": {{\n    \"\": {{\n      \"name\": \"app\"\n    }},\n    \"node_modules/{name}\": {{\n      \"version\": \"{version}\"\n    }}\n  }}\n}}\n"
    )
}

#[tokio::test(flavor = "multi_thread")]
async fn a_hit_carries_the_packages_its_file_imports_from_the_nearest_lockfile() {
    let root_lock = package_lock("left-pad", "1.3.0");
    let web_lock = package_lock("left-pad", "1.1.0");
    let fx = Fixture::with_files(&[
        ("package-lock.json", root_lock.as_str()),
        ("web/package-lock.json", web_lock.as_str()),
        (
            "index.js",
            "import pad from 'left-pad';\nimport fs from 'node:fs';\nexport const x = pad('a', 3);\n",
        ),
        (
            "web/app.js",
            "const pad = require('left-pad');\nmodule.exports = pad('b', 2);\n",
        ),
        ("web/plain.js", "module.exports = 1;\n"),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let packages = |path: &str| {
        let (store, clones, commit) = (&store, &clones, report.head_commit.clone());
        let path = path.to_owned();
        async move {
            hit_packages(store, clones, "github.com/fixture/demo", &commit, &path)
                .await
                .expect("packages")
                .into_iter()
                .map(|p| (p.ecosystem, p.name, p.versions, p.path, p.line))
                .collect::<Vec<_>>()
        }
    };
    let pad = |version: &str, lockfile: &str| {
        (
            "npm".to_owned(),
            "left-pad".to_owned(),
            vec![version.to_owned()],
            lockfile.to_owned(),
            8,
        )
    };
    // The root's lockfile for a root file, the nearer one for a file in web/; `node:fs` is no package.
    assert_eq!(packages("index.js").await, [pad("1.3.0", "package-lock.json")]);
    assert_eq!(packages("web/app.js").await, [pad("1.1.0", "web/package-lock.json")]);
    assert!(packages("web/plain.js").await.is_empty());
    assert!(packages("missing.js").await.is_empty());
}

#[tokio::test(flavor = "multi_thread")]
async fn a_go_hit_carries_the_modules_its_imports_belong_to() {
    let go_mod = "module github.com/acme/tool\n\ngo 1.22\n\nrequire (\n\tgithub.com/google/uuid v1.6.0\n\tgithub.com/x/y/v2 v2.1.0\n)\n";
    let main = "package main\n\nimport (\n\t\"fmt\"\n\t\"github.com/google/uuid\"\n\t\"github.com/x/y/v2/sub\"\n)\n\nfunc main() { fmt.Println(uuid.New(), sub.X) }\n";
    let fx = Fixture::with_files(&[("go.mod", go_mod), ("cmd/main.go", main)]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let found = hit_packages(
        &store,
        &clones,
        "github.com/fixture/demo",
        &report.head_commit,
        "cmd/main.go",
    )
    .await
    .expect("packages");
    assert_eq!(
        found
            .iter()
            .map(|p| (
                p.ecosystem.as_str(),
                p.name.as_str(),
                p.versions.clone(),
                p.path.as_str(),
                p.line
            ))
            .collect::<Vec<_>>(),
        [
            (
                "golang",
                "github.com/google/uuid",
                vec!["v1.6.0".to_owned()],
                "go.mod",
                6
            ),
            ("golang", "github.com/x/y/v2", vec!["v2.1.0".to_owned()], "go.mod", 7),
        ]
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn usage_serves_the_masked_lines_never_the_raw_file() {
    if !betterleaks_installed() {
        return;
    }
    // Built at run time, so this file never holds the token and our own pre-commit scan stays quiet.
    let token = ["ghp_", "8kQz1mN4pR7sT0vW", "3yA6bC9dE2fG5hJ8kL1n"].concat();
    let client = format!(
        "import requests\n\n\ndef fetch(url):\n    token = \"{token}\"\n    return requests.get(url, headers={{\"Authorization\": token}})\n"
    );
    let fx = Fixture::with_files(&[
        ("requirements.txt", "requests==2.32.3\n"),
        ("app/client.py", client.as_str()),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let url = fx.url();
    let repo = RepoToIndex {
        scan: SecretScan::Betterleaks,
        ..fx.repo(&url)
    };
    let report = index_repo(&repo, &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    assert_eq!(report.secrets_masked, 1);
    let found = usage(
        &store,
        &clones,
        &PackageQuery::parse("pypi:requests").expect("valid"),
        "get",
        None,
        None,
        100,
    )
    .await
    .expect("usage");
    let [site] = found.call_sites.as_slice() else {
        panic!("one call site: {:?}", found.call_sites);
    };
    let context = site.context.as_deref().expect("indexed lines");
    assert!(context.contains("‹secret masked: github-pat›"), "{context}");
    assert!(!context.contains(&token));
}

/// Indexes a second repo, `github.com/fixture/<name>`, into the first fixture's store and clones.
async fn index_another(fx: &Fixture, store: &Store, name: &str, files: &[(&str, &str)]) -> Fixture {
    let other = Fixture::with_files(files);
    let url = other.url();
    let canonical_id = format!("github.com/fixture/{name}");
    let repo = RepoToIndex {
        canonical_id: &canonical_id,
        ..other.repo(&url)
    };
    index_repo(&repo, &fx.tmp.path().join("clones"), &mut HashEmbedder, store)
        .await
        .expect("index the other repo");
    other
}

#[tokio::test(flavor = "multi_thread")]
async fn usage_spreads_over_repos_and_names_the_ones_it_did_not_read() {
    let many: String = std::iter::once("import requests\n\n\ndef fetch_all(url):\n".to_owned())
        .chain((0..15).map(|n| format!("    requests.get(url + '/{n}')\n")))
        .collect();
    let fx = Fixture::with_files(&[
        ("requirements.txt", "requests==2.32.3\n"),
        ("app/many.py", many.as_str()),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let _other = index_another(
        &fx,
        &store,
        "other",
        &[
            ("requirements.txt", "requests==2.31.0\n"),
            (
                "app/one.py",
                "import requests\n\n\ndef fetch(url):\n    return requests.get(url)\n",
            ),
        ],
    )
    .await;
    let query = PackageQuery::parse("pypi:requests").expect("valid");
    let per_repo = |found: &corpus_core::index::Usage| {
        let mut counts = std::collections::BTreeMap::new();
        for site in &found.call_sites {
            *counts.entry(site.repo.clone()).or_insert(0) += 1;
        }
        counts.into_iter().collect::<Vec<_>>()
    };
    // At most 10 from one repo, so the other is read too.
    let found = usage(&store, &clones, &query, "get", None, None, 100)
        .await
        .expect("usage");
    assert_eq!(
        per_repo(&found),
        [
            ("github.com/fixture/demo".to_owned(), 10),
            ("github.com/fixture/other".to_owned(), 1)
        ]
    );
    assert!(found.dependents_without_calls.is_empty() && found.dependents_unread.is_empty());
    // With room for 5, the second repo is never read, so it is not reported as having no call site.
    let found = usage(&store, &clones, &query, "get", None, None, 5)
        .await
        .expect("usage");
    assert_eq!(per_repo(&found), [("github.com/fixture/demo".to_owned(), 5)]);
    assert_eq!(
        (found.dependents_without_calls.clone(), found.dependents_unread.clone()),
        (Vec::<String>::new(), vec!["github.com/fixture/other".to_owned()])
    );
    // A file that cannot be read may hold a call site, so its repo is not reported as having none either.
    std::fs::remove_dir_all(clones.join("github.com/fixture/other.git")).expect("remove the clone");
    let found = usage(&store, &clones, &query, "get", None, None, 100)
        .await
        .expect("usage");
    assert_eq!(per_repo(&found), [("github.com/fixture/demo".to_owned(), 10)]);
    assert_eq!(
        (
            found.dependents_without_calls.clone(),
            found.dependents_unread.clone(),
            found.files_unread
        ),
        (Vec::<String>::new(), vec!["github.com/fixture/other".to_owned()], 1)
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn usage_reads_500_references_per_repo_and_names_a_repo_it_did_not_finish() {
    // A local `get` the file calls again and again, so none of its references is the package's.
    for (calls, without_calls, unread) in [(499, 1, 0), (500, 0, 1)] {
        let local: String = std::iter::once("def get(n):\n    return n\n\n\n".to_owned())
            .chain((0..calls).map(|n| format!("get({n})\n")))
            .collect();
        let fx = Fixture::with_files(&[
            ("requirements.txt", "requests==2.32.3\n"),
            ("app/local.py", local.as_str()),
        ]);
        let store = fx.store().await;
        let clones = fx.tmp.path().join("clones");
        index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
            .await
            .expect("index");
        let query = PackageQuery::parse("pypi:requests").expect("valid");
        let found = usage(&store, &clones, &query, "get", None, None, 100)
            .await
            .expect("usage");
        assert!(found.call_sites.is_empty());
        assert_eq!(
            (found.dependents_without_calls.len(), found.dependents_unread.len()),
            (without_calls, unread),
            "{calls} references"
        );
    }
}

#[tokio::test(flavor = "multi_thread")]
async fn usage_maps_go_imports_to_the_longest_module_in_any_case() {
    let go_mod = "module github.com/acme/tool\n\ngo 1.22\n\nrequire (\n\tgithub.com/BurntSushi/toml v1.4.0\n\tgithub.com/aws/aws-sdk-go-v2 v1.30.0\n\tgithub.com/aws/aws-sdk-go-v2/service/s3 v1.60.0\n)\n";
    let main = "package main\n\nimport (\n\t\"github.com/BurntSushi/toml\"\n\t\"github.com/aws/aws-sdk-go-v2/service/s3\"\n)\n\nfunc main() {\n\ttoml.Decode(\"\", nil)\n\ts3.NewFromConfig(cfg)\n}\n";
    let fx = Fixture::with_files(&[("go.mod", go_mod), ("main.go", main)]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let sites = |spec: &str, api: &str| {
        let (store, clones) = (&store, &clones);
        let (spec, api) = (spec.to_owned(), api.to_owned());
        async move {
            let query = PackageQuery::parse(&spec).expect("valid");
            usage(store, clones, &query, &api, None, None, 100)
                .await
                .expect("usage")
                .call_sites
                .iter()
                .map(|site| (site.path.clone(), site.line, site.reach))
                .collect::<Vec<_>>()
        }
    };
    // go.mod writes BurntSushi; facts match lowercased, imports keep their case.
    assert_eq!(
        sites("golang:github.com/BurntSushi/toml", "Decode").await,
        [("main.go".to_owned(), 9, Reach::Direct)]
    );
    // s3 is its own module, so its calls are not the root SDK's.
    assert!(
        sites("golang:github.com/aws/aws-sdk-go-v2", "NewFromConfig")
            .await
            .is_empty()
    );
    assert_eq!(
        sites("golang:github.com/aws/aws-sdk-go-v2/service/s3", "NewFromConfig").await,
        [("main.go".to_owned(), 10, Reach::Direct)]
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn usage_ties_an_import_to_the_package_of_its_files_ecosystem() {
    // An npm package named yaml, and a Python file importing the PyPI one of that name.
    let lock = package_lock("yaml", "2.6.0");
    let fx = Fixture::with_files(&[
        ("package-lock.json", lock.as_str()),
        (
            "tools/load.py",
            "import yaml\n\n\ndef load(text):\n    return yaml.parse(text)\n",
        ),
        (
            "web/load.js",
            "const yaml = require('yaml');\nmodule.exports = (text) => yaml.parse(text);\n",
        ),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let found = usage(
        &store,
        &clones,
        &PackageQuery::parse("yaml").expect("valid"),
        "parse",
        None,
        None,
        100,
    )
    .await
    .expect("usage");
    assert_eq!(
        found
            .call_sites
            .iter()
            .map(|site| site.path.as_str())
            .collect::<Vec<_>>(),
        ["web/load.js"]
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn reindexing_embeds_only_the_chunks_that_changed() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let url = fx.url();
    let mut embedder = Counting {
        profile: "hash-v1",
        embedded: 0,
    };
    let first = index_repo(&fx.repo(&url), &clones, &mut embedder, &store)
        .await
        .expect("first");
    assert_eq!((first.chunks, first.reused, embedder.embedded), (3, 0, 3));
    let again = index_repo(&fx.repo(&url), &clones, &mut embedder, &store)
        .await
        .expect("again");
    assert_eq!((again.reused, embedder.embedded), (3, 3));

    write(&fx.work, "src/walk.rs", "pub fn walk_one_level(root: &Path) {}\n");
    git(&fx.work, &["add", "-A"]);
    git(&fx.work, &["commit", "-q", "-m", "shallower"]);
    let changed = index_repo(&fx.repo(&url), &clones, &mut embedder, &store)
        .await
        .expect("changed");
    assert_eq!((changed.reused, embedder.embedded), (2, 4));
    let hits = search("walk one level", 3, None, None, &mut embedder, &store)
        .await
        .expect("search");
    assert_eq!(hits.len(), 3);

    // Vectors from another embedding profile are never reused.
    let mut other = Counting {
        profile: "hash-v2",
        embedded: 0,
    };
    let fresh = index_repo(&fx.repo(&url), &clones, &mut other, &store)
        .await
        .expect("new profile");
    assert_eq!((fresh.reused, other.embedded), (0, 3));
}

#[tokio::test(flavor = "multi_thread")]
async fn reindexing_after_a_new_commit_replaces_the_rows() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("first index");

    fs::remove_file(fx.work.join("src/walk.rs")).expect("rm");
    write(
        &fx.work,
        "src/cache.rs",
        "pub fn evict_least_recently_used_entry() {}\n",
    );
    git(&fx.work, &["add", "-A"]);
    git(&fx.work, &["commit", "-q", "-m", "second"]);
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("second index");
    assert_eq!(report.head_commit, git(&fx.work, &["rev-parse", "HEAD"]));

    let all = search("anything", 50, None, None, &mut HashEmbedder, &store)
        .await
        .expect("search");
    let mut paths: Vec<&str> = all.iter().map(|h| h.hit.path.as_str()).collect();
    paths.sort_unstable();
    assert_eq!(paths, ["README.md", "src/cache.rs", "src/signer.py"]);
    assert!(all.iter().all(|h| h.hit.commit == report.head_commit));
}

#[tokio::test(flavor = "multi_thread")]
async fn unsafe_canonical_ids_never_become_paths() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    assert!(clone_dir(&clones, "github.com/../../etc").is_err());
    let url = fx.url();
    let mut repo = fx.repo(&url);
    repo.canonical_id = "github.com/a/../../x";
    let result = index_repo(&repo, &clones, &mut HashEmbedder, &store).await;
    assert!(matches!(result, Err(IndexError::Store(StoreError::InvalidRepo(_)))));
    assert!(!clones.exists());
}

#[tokio::test(flavor = "multi_thread")]
async fn a_broken_clone_is_cloned_again() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    // A clone killed before git wrote HEAD leaves a directory that is not a repository.
    let dir = clone_dir(&clones, "github.com/fixture/demo").expect("dir");
    fs::create_dir_all(dir.join("objects")).expect("mkdir");
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    assert_eq!(report.head_commit, git(&fx.work, &["rev-parse", "HEAD"]));
}

#[tokio::test(flavor = "multi_thread")]
async fn removing_a_repo_drops_its_rows_and_its_clone_and_leaves_the_others() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let id = "github.com/fixture/demo";
    let commit = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index")
        .head_commit;
    let _other = index_another(&fx, &store, "other", &[("src/other.py", SIGNER)]).await;
    let dir = clone_dir(&clones, id).expect("dir");
    // A clone killed before it was renamed into place leaves a `.partial` beside it.
    let partial = dir.with_extension("git.partial");
    fs::create_dir_all(partial.join("objects")).expect("mkdir");
    assert!(
        read_scanned(&store, &clones, id, &commit, "src/signer.py")
            .await
            .is_ok()
    );

    remove_repo(id, &clones, &store).await.expect("remove");

    assert!(!dir.exists() && !partial.exists());
    assert!(clone_dir(&clones, "github.com/fixture/other").expect("dir").exists());
    let hits = search("verify hmac signature", 5, None, None, &mut HashEmbedder, &store)
        .await
        .expect("search");
    assert_eq!(
        hits.iter().map(|hit| hit.hit.repo.as_str()).collect::<Vec<_>>(),
        ["github.com/fixture/other"]
    );
    // A read looks at the clone before it says why a file is not served, so the error is git's: nothing is served.
    assert!(
        read_scanned(&store, &clones, id, &commit, "src/signer.py")
            .await
            .is_err()
    );
    let grep = grep_scanned(&store, &clones, id, &commit, "hmac", None, false, 50).await;
    assert!(
        matches!(grep, Err(IndexError::Grep(GrepError::NotRecorded))),
        "{grep:?}"
    );

    // A second removal finds nothing to do, and the repo can be indexed anew.
    remove_repo(id, &clones, &store).await.expect("again");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index it anew");
    assert!(dir.exists());
}

#[tokio::test(flavor = "multi_thread")]
async fn removing_an_owners_last_repo_takes_the_empty_owner_folder_with_it() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let _other = index_another(&fx, &store, "other", &[("src/other.py", SIGNER)]).await;
    let owner = clone_dir(&clones, "github.com/fixture/demo")
        .expect("dir")
        .parent()
        .expect("owner")
        .to_path_buf();

    remove_repo("github.com/fixture/demo", &clones, &store)
        .await
        .expect("one");
    assert!(owner.exists(), "another repo of the owner is still there");
    remove_repo("github.com/fixture/other", &clones, &store)
        .await
        .expect("two");
    assert!(!owner.exists(), "nothing is left in the owner's folder");
    assert!(clones.join("github.com").exists(), "the host folder stays");
    // Nothing to remove, nothing to prune: still no error.
    remove_repo("github.com/fixture/other", &clones, &store)
        .await
        .expect("again");
}

#[tokio::test(flavor = "multi_thread")]
async fn removing_a_repo_never_reaches_outside_the_clones_folder() {
    let fx = Fixture::new();
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let outside = fx.tmp.path().join("x.git");
    fs::create_dir_all(&outside).expect("mkdir");
    fs::create_dir_all(&clones).expect("mkdir");
    for bad in ["github.com/a/../../x", "../x", "github.com/a/one' OR '1'='1", ""] {
        let result = remove_repo(bad, &clones, &store).await;
        assert!(
            matches!(result, Err(IndexError::Store(StoreError::InvalidRepo(_)))),
            "{bad}: {result:?}"
        );
    }
    assert!(outside.exists() && clones.exists());
}

#[test]
fn prepare_cuts_the_chunks_without_touching_the_index() {
    let fx = Fixture::new();
    let clones = fx.tmp.path().join("clones");
    let prepared = prepare_repo(
        "github.com/fixture/demo",
        &fx.url(),
        "main",
        None,
        SecretScan::Skip,
        &clones,
        &HashEmbedder,
    )
    .expect("prepare");
    assert_eq!((prepared.files.len(), prepared.chunks.len()), (3, 3));
    assert_eq!(prepared.head_commit, git(&fx.work, &["rev-parse", "HEAD"]));
    assert!(prepared.chunks.iter().all(|c| c.embed_text.ends_with(&c.text)));
    assert!(!fx.tmp.path().join("index").exists());
}

/// Whether Betterleaks is on PATH. CI installs it, so a skip there would hide a broken install: it fails instead.
fn betterleaks_installed() -> bool {
    if std::process::Command::new("betterleaks")
        .arg("version")
        .output()
        .is_ok()
    {
        return true;
    }
    assert!(std::env::var_os("CI").is_none(), "betterleaks is not installed");
    eprintln!("skipped: betterleaks is not installed");
    false
}

#[test]
fn prepare_masks_an_encoded_secret_by_its_lines() {
    if !betterleaks_installed() {
        return;
    }
    let fx = Fixture::new();
    // Betterleaks decodes hex (and base64 and percent-encoding) and reports the decoded token, which the file does not
    // hold. Built at run time, so this file never holds the token either.
    let token = ["ghp_", "8kQz1mN4pR7sT0vW", "3yA6bC9dE2fG5hJ8kL1n"].concat();
    let hex: String = token.bytes().map(|byte| format!("{byte:02x}")).collect();
    write(
        &fx.work,
        "src/blob.py",
        &format!("DEBUG = False\nBLOB = \"{hex}\"\nPORT = 8080\n"),
    );
    git(&fx.work, &["add", "-A"]);
    git(&fx.work, &["commit", "-q", "-m", "blob"]);
    let prepared = prepare_repo(
        "github.com/fixture/demo",
        &fx.url(),
        "main",
        None,
        SecretScan::Betterleaks,
        &fx.tmp.path().join("clones"),
        &HashEmbedder,
    )
    .expect("prepare");
    assert_eq!(prepared.secrets_masked, 1);
    let blob = prepared
        .files
        .iter()
        .position(|f| f.path == "src/blob.py")
        .expect("walked");
    assert_eq!(
        prepared.files[blob].text,
        "DEBUG = False\n‹secret masked: github-pat›\nPORT = 8080\n"
    );
    assert!(
        prepared
            .chunks
            .iter()
            .all(|c| !c.text.contains(&hex) && !c.embed_text.contains(&hex))
    );
}

#[test]
fn prepare_masks_secrets_before_chunking() {
    if !betterleaks_installed() {
        return;
    }
    let fx = Fixture::new();
    // Built at run time, so this file never holds the token and our own pre-commit scan stays quiet.
    let token = ["ghp_", "8kQz1mN4pR7sT0vW", "3yA6bC9dE2fG5hJ8kL1n"].concat();
    write(
        &fx.work,
        "src/settings.py",
        &format!("GITHUB_TOKEN = \"{token}\"\nDEBUG = False\n"),
    );
    git(&fx.work, &["add", "-A"]);
    git(&fx.work, &["commit", "-q", "-m", "settings"]);
    let clones = fx.tmp.path().join("clones");
    let prepared = prepare_repo(
        "github.com/fixture/demo",
        &fx.url(),
        "main",
        None,
        SecretScan::Betterleaks,
        &clones,
        &HashEmbedder,
    )
    .expect("prepare");
    assert_eq!(prepared.secrets_masked, 1);
    let settings = prepared
        .files
        .iter()
        .position(|f| f.path == "src/settings.py")
        .expect("walked");
    assert_eq!(
        prepared.files[settings].text,
        "GITHUB_TOKEN = \"‹secret masked: github-pat›\"\nDEBUG = False\n"
    );
    let chunk = prepared.chunks.iter().find(|c| c.file == settings).expect("chunked");
    assert!(!chunk.text.contains(&token) && !chunk.embed_text.contains(&token));
}

/// The fixture repo with a token in `src/settings.py`, a clean `src/app.py` and a lockfile the walk skips but the scan
/// reads, indexed with Betterleaks; None when Betterleaks is missing outside CI.
async fn index_with_a_secret() -> Option<(Fixture, Store, std::path::PathBuf, String, String)> {
    if !betterleaks_installed() {
        return None;
    }
    // Built at run time, so this file never holds the token and our own pre-commit scan stays quiet.
    let token = ["ghp_", "8kQz1mN4pR7sT0vW", "3yA6bC9dE2fG5hJ8kL1n"].concat();
    let settings = format!("GITHUB_TOKEN = \"{token}\"\nDEBUG = False\n");
    let fx = Fixture::with_files(&[
        ("src/settings.py", settings.as_str()),
        ("src/app.py", "print('hello')\n"),
        ("yarn.lock", "# a lockfile: never walked, scanned all the same\n"),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let url = fx.url();
    let repo = RepoToIndex {
        scan: SecretScan::Betterleaks,
        ..fx.repo(&url)
    };
    let report = index_repo(&repo, &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    assert_eq!(report.secrets_masked, 1);
    Some((fx, store, clones, report.head_commit, token))
}

#[tokio::test(flavor = "multi_thread")]
async fn indexing_records_the_files_it_scanned_with_their_masked_text() {
    let Some((_fx, store, _clones, commit, token)) = index_with_a_secret().await else {
        return;
    };
    let rows = store.file_rows("github.com/fixture/demo").await.expect("rows");
    assert_eq!(
        rows.iter()
            .map(|row| (row.path.as_str(), row.masked_text.as_deref()))
            .collect::<Vec<_>>(),
        [
            ("src/app.py", None),
            (
                "src/settings.py",
                Some("GITHUB_TOKEN = \"‹secret masked: github-pat›\"\nDEBUG = False\n")
            ),
            ("yarn.lock", None),
        ]
    );
    assert!(rows.iter().all(|row| row.commit == commit && row.blob_sha.len() == 40));
    assert!(
        rows.iter()
            .all(|row| !row.masked_text.as_deref().unwrap_or("").contains(&token))
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn read_and_grep_serve_only_scanned_text_with_its_secrets_masked() {
    let Some((_fx, store, clones, commit, token)) = index_with_a_secret().await else {
        return;
    };
    let repo = "github.com/fixture/demo";
    let read = |path: &'static str| read_scanned(&store, &clones, repo, &commit, path);
    let settings = read("src/settings.py").await.expect("a masked file");
    assert_eq!(
        settings.text,
        "GITHUB_TOKEN = \"‹secret masked: github-pat›\"\nDEBUG = False\n"
    );
    assert_eq!(read("src/app.py").await.expect("a clean file").text, "print('hello')\n");
    assert_eq!(
        read("yarn.lock").await.expect("a skipped file the scan read").text,
        "# a lockfile: never walked, scanned all the same\n"
    );
    let missing = read("src/none.py").await;
    assert!(
        matches!(missing, Err(IndexError::Read(ReadError::NotFound(_)))),
        "{missing:?}"
    );

    let grep = |pattern: &'static str| grep_scanned(&store, &clones, repo, &commit, pattern, None, false, 50);
    // The pattern runs over the masked text, so it cannot test the secret a character at a time.
    for pattern in ["ghp_", "8kQz1", "GITHUB_TOKEN = \"g"] {
        assert!(grep(pattern).await.expect("grep").matches.is_empty(), "{pattern}");
    }
    let found = grep("secret masked|hello|lockfile").await.expect("grep");
    assert_eq!(
        found
            .matches
            .iter()
            .map(|m| (m.path.as_str(), m.line))
            .collect::<Vec<_>>(),
        [("src/app.py", 1), ("src/settings.py", 1), ("yarn.lock", 1)]
    );
    assert_eq!((found.files_searched, found.files_not_scanned), (3, 0));
    assert!(found.matches.iter().all(|m| !m.text.contains(&token)));

    // Another commit than the one the index scanned, or a repo indexed before it recorded its files: nothing is
    // served until the repo is indexed again.
    let other = "0".repeat(40);
    let stale = read_scanned(&store, &clones, repo, &other, "src/app.py").await;
    assert!(
        matches!(stale, Err(IndexError::Read(ReadError::NotRecorded))),
        "{stale:?}"
    );
    let stale = grep_scanned(&store, &clones, repo, &other, "hello", None, false, 50).await;
    assert!(
        matches!(stale, Err(IndexError::Grep(GrepError::NotRecorded))),
        "{stale:?}"
    );
    store.replace_files(repo, &[]).await.expect("forget the files");
    let old = read("src/app.py").await;
    assert!(matches!(old, Err(IndexError::Read(ReadError::NotRecorded))), "{old:?}");
    let old = grep("hello").await;
    assert!(matches!(old, Err(IndexError::Grep(GrepError::NotRecorded))), "{old:?}");
}

#[tokio::test(flavor = "multi_thread")]
async fn a_repo_indexed_without_the_scan_serves_only_its_walked_files() {
    let fx = Fixture::with_files(&[("app.py", "print('hello')\n"), ("yarn.lock", "# a lockfile\n")]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let report = index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let (repo, commit) = ("github.com/fixture/demo", report.head_commit.as_str());
    let refused = read_scanned(&store, &clones, repo, commit, "yarn.lock").await;
    assert!(
        matches!(refused, Err(IndexError::Read(ReadError::NotScanned(_)))),
        "{refused:?}"
    );
    let found = grep_scanned(&store, &clones, repo, commit, "hello|lockfile", None, false, 50)
        .await
        .expect("grep");
    assert_eq!(found.matches.len(), 1);
    assert_eq!((found.files_searched, found.files_not_scanned), (1, 1));
}

#[tokio::test(flavor = "multi_thread")]
async fn a_repo_cannot_steer_the_scan_and_the_skipped_files_are_scanned_too() {
    if !betterleaks_installed() {
        return;
    }
    // Built at run time, so this file never holds them and our own pre-commit scan stays quiet.
    let token = ["ghp_", "8kQz1mN4pR7sT0vW", "3yA6bC9dE2fG5hJ8kL1n"].concat();
    let password = ["Xk9", "qT2z", "Lw7v"].concat();
    let quoted = format!("TOKEN = \"{token}\"\n");
    let nuget = format!("<add key=\"ClearTextPassword\" value=\"{password}\" />\n");
    let module = format!("// {token}\nmodule example.com/m\n");
    let sniffed_exe = format!("MZ_SERVICE_NAME=billing\nGITHUB_TOKEN={token}\n");
    let sniffed_postscript = format!("%!TEX program = xelatex\n% {token}\n");
    // As large as `corpus_read` serves, so the scan copy's first line takes it past the megabytes the scanner reads.
    let largest = format!("{}{quoted}", "x\n".repeat((MAX_READ_BYTES as usize - quoted.len()) / 2));
    let fx = Fixture::with_files(&[
        // In the scanned root, this file would replace every rule of the scanner.
        (".gitleaks.toml", "title = \"no rules at all\"\n"),
        ("src/settings.py", quoted.as_str()),
        // Paths the scanner's default allowlist leaves out; the walk skips the last three.
        ("go.mod", module.as_str()),
        ("yarn.lock", quoted.as_str()),
        ("vendor/lib/a.go", quoted.as_str()),
        ("node_modules/pkg/index.js", quoted.as_str()),
        // Only a rule that goes by the file's name catches this one.
        ("src/nuget.config", nuget.as_str()),
        // Text whose first bytes look like a binary format, or a name that looks like an archive: the scanner would
        // skip these, in silence.
        ("deploy/notes.txt", sniffed_exe.as_str()),
        ("paper/main.tex", sniffed_postscript.as_str()),
        ("assets/data.br", quoted.as_str()),
        ("data/largest.txt", largest.as_str()),
        ("LICENSE", "MIT License\n"),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let url = fx.url();
    let repo = RepoToIndex {
        scan: SecretScan::Betterleaks,
        ..fx.repo(&url)
    };
    let report = index_repo(&repo, &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let (repo, commit) = ("github.com/fixture/demo", report.head_commit.as_str());
    for path in [
        "src/settings.py",
        "go.mod",
        "yarn.lock",
        "vendor/lib/a.go",
        "node_modules/pkg/index.js",
        "deploy/notes.txt",
        "paper/main.tex",
        "assets/data.br",
        "data/largest.txt",
    ] {
        let text = read_scanned(&store, &clones, repo, commit, path)
            .await
            .expect("scanned")
            .text;
        assert!(
            text.contains("‹secret masked: github-pat›") && !text.contains(&token),
            "{path}"
        );
    }
    let text = read_scanned(&store, &clones, repo, commit, "src/nuget.config")
        .await
        .expect("scanned")
        .text;
    assert!(!text.contains(&password), "{text}");
    for (path, text) in [
        ("LICENSE", "MIT License\n"),
        (".gitleaks.toml", "title = \"no rules at all\"\n"),
    ] {
        let served = read_scanned(&store, &clones, repo, commit, path)
            .await
            .expect("scanned");
        assert_eq!(served.text, text);
    }
    let found = grep_scanned(&store, &clones, repo, commit, "ghp_", None, false, 50)
        .await
        .expect("grep");
    assert!(found.matches.is_empty());
    assert_eq!(found.files_not_scanned, 0);
}

const MIT_TEXT: &str = "MIT License\n\nCopyright (c) 2026 A Person\n\nPermission is hereby granted, free of charge, to any person obtaining a copy\nof this software and associated documentation files (the \"Software\"), to deal\nin the Software without restriction, including without limitation the rights\nto use, copy, modify, merge, publish, distribute, sublicense, and/or sell\ncopies of the Software, and to permit persons to whom the Software is\nfurnished to do so, subject to the following conditions:\n\nThe above copyright notice and this permission notice shall be included in all\ncopies or substantial portions of the Software.\n\nTHE SOFTWARE IS PROVIDED \"AS IS\", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR\nIMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,\nFITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE\nAUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER\nLIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,\nOUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE\nSOFTWARE.\n";

#[tokio::test(flavor = "multi_thread")]
async fn each_file_carries_its_own_licence() {
    let fx = Fixture::with_files(&[
        ("libs/LICENSE", MIT_TEXT),
        ("libs/a.py", "def a():\n    return 1\n"),
        (
            "private/LICENSE",
            "Copyright (c) 2026 A Company. All rights reserved.\n",
        ),
        ("private/deep/b.py", "def b():\n    return 2\n"),
        (
            "src/tagged.py",
            "# SPDX-License-Identifier: GPL-3.0-only\ndef c():\n    return 3\n",
        ),
        ("src/plain.py", "def d():\n    return 4\n"),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    // The fixture declares a repo licence with class P, from the intake config.
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let repo = "github.com/fixture/demo";
    let rows = store.file_rows(repo).await.expect("rows");
    let licences: Vec<(&str, &str, Option<&str>, &str)> = rows
        .iter()
        .map(|row| {
            (
                row.path.as_str(),
                row.licence_class.as_str(),
                row.licence_spdx.as_deref(),
                row.licence_source.as_str(),
            )
        })
        .collect();
    assert_eq!(
        licences,
        [
            ("libs/a.py", "P", Some("MIT"), "file"),
            ("private/deep/b.py", "U", None, "file"),
            ("src/plain.py", "P", Some("MIT"), "config"),
            ("src/tagged.py", "C", Some("GPL-3.0-only"), "header"),
        ]
    );
    // Search hits carry the same verdict, from the chunks.
    let hits = search("return", 10, None, None, &mut HashEmbedder, &store)
        .await
        .expect("search");
    let class_of = |path: &str| {
        hits.iter()
            .find(|hit| hit.hit.path == path)
            .map(|hit| hit.hit.licence_class.as_str())
    };
    assert_eq!(class_of("private/deep/b.py"), Some("U"));
    assert_eq!(class_of("src/tagged.py"), Some("C"));
}

/// Scores a text 1 when it holds `favourite`, 0 otherwise, and remembers what it was shown.
struct FakeReranker {
    favourite: &'static str,
    seen: Vec<String>,
}

impl TextReranker for FakeReranker {
    fn score(&mut self, _query: &str, texts: &[String]) -> Result<Vec<f32>, EmbedError> {
        self.seen.extend_from_slice(texts);
        Ok(texts
            .iter()
            .map(|text| f32::from(u8::from(text.contains(self.favourite))))
            .collect())
    }
}

#[tokio::test(flavor = "multi_thread")]
async fn deep_search_lets_the_reranker_lift_a_chunk_past_the_fused_order() {
    let fx = Fixture::with_files(&[
        ("src/best.py", "def parse_config(path):\n    return load(path)\n"),
        (
            "src/also.py",
            "def parse_config_twice(path):\n    return parse_config parse_config\n",
        ),
        (
            "src/quiet.py",
            "def read_settings(path):\n    return parse_config(path)  # the one\n",
        ),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let plain = search("parse_config", 3, None, None, &mut HashEmbedder, &store)
        .await
        .expect("search");
    assert_ne!(plain[0].hit.path, "src/quiet.py");
    let mut reranker = FakeReranker {
        favourite: "the one",
        seen: Vec::new(),
    };
    let vector = HashEmbedder.embed_query("parse_config").expect("vector");
    let deep = deep_search("parse_config", &vector, 2, None, None, &mut reranker, &store)
        .await
        .expect("deep search");
    assert_eq!(deep[0].hit.path, "src/quiet.py");
    assert_eq!(deep.len(), 2);
    // It reads what the embedder read: the chunk under its header.
    assert!(reranker.seen.iter().all(|text| text.starts_with("fixture/demo · src/")));
    assert_eq!(reranker.seen.len(), 3);
}

/// A repo's start-of-life files for the kind tests: a decision record, a changelog, code and a readme, all about SQLite.
fn kind_files() -> [(&'static str, &'static str); 4] {
    [
        (
            "docs/adr/0001-use-sqlite.md",
            "# 1. Use SQLite\n\n## Decision\n\nWe keep the storage in SQLite.\n",
        ),
        ("CHANGELOG.md", "# Changelog\n\n## 1.2.0\n\nAdded SQLite storage.\n"),
        (
            "src/store.py",
            "def open_sqlite_storage(path):\n    return sqlite_connect(path)\n",
        ),
        ("README.md", "# Demo\n\nSQLite storage for the demo.\n"),
    ]
}

const OLD: &str = "github.com/old/index";

/// A chunk as an index from before kind tags holds it (`tag` is empty), or tagged as the indexer would tag it.
fn shelf_row(repo: &str, path: &str, text: &str, tag: &str) -> ChunkRow {
    ChunkRow {
        repo: repo.to_owned(),
        path: path.to_owned(),
        start_line: 1,
        end_line: 1,
        commit: "c0ffee".to_owned(),
        blob_sha: "b10b".to_owned(),
        language: "Markdown".to_owned(),
        licence_class: "P".to_owned(),
        licence_spdx: Some("MIT".to_owned()),
        licence_source: "config".to_owned(),
        text: text.to_owned(),
        vector: hash_vector(text),
        terms: terms(text).join(" "),
        embed_key: format!("key of {path}"),
        doc_kind: tag.to_owned(),
    }
}

fn paths_of(hits: &[corpus_core::index::SearchHit]) -> Vec<&str> {
    let mut paths: Vec<&str> = hits.iter().map(|h| h.hit.path.as_str()).collect();
    paths.sort_unstable();
    paths
}

/// `search` for "sqlite storage" across the whole of `store`, asking for `kind`.
async fn ask(store: &Store, kind: Option<DocKind>) -> Vec<corpus_core::index::SearchHit> {
    search("sqlite storage", 10, None, kind, &mut HashEmbedder, store)
        .await
        .expect("search")
}

#[tokio::test(flavor = "multi_thread")]
async fn a_search_can_ask_for_one_kind_of_document() {
    let fx = Fixture::with_files(&kind_files());
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    assert_eq!(
        paths_of(&ask(&store, Some(DocKind::Decision)).await),
        ["docs/adr/0001-use-sqlite.md"]
    );
    assert_eq!(paths_of(&ask(&store, Some(DocKind::Changelog)).await), ["CHANGELOG.md"]);
    // Asked for nothing in particular, all four answer.
    assert_eq!(
        paths_of(&ask(&store, None).await),
        [
            "CHANGELOG.md",
            "README.md",
            "docs/adr/0001-use-sqlite.md",
            "src/store.py"
        ]
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn a_kind_asked_of_an_index_without_tags_is_answered_from_the_paths() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = Store::open(dir.path().join("index").to_str().expect("utf-8 path"), DIM)
        .await
        .expect("open");
    let text = "SQLite storage";
    store
        .replace_repo(
            OLD,
            &[
                shelf_row(OLD, "docs/adr/0003-old.md", text, ""),
                shelf_row(OLD, "src/old.py", text, ""),
                shelf_row(OLD, "CHANGELOG.md", text, ""),
            ],
        )
        .await
        .expect("old rows");
    assert_eq!(
        paths_of(&ask(&store, Some(DocKind::Decision)).await),
        ["docs/adr/0003-old.md"]
    );
    assert_eq!(paths_of(&ask(&store, Some(DocKind::Changelog)).await), ["CHANGELOG.md"]);
    // An index with some repos tagged and some not answers both: the tagged repo through its tags, the other by path.
    let fx = Fixture::with_files(&kind_files());
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    assert_eq!(
        paths_of(&ask(&store, Some(DocKind::Decision)).await),
        ["docs/adr/0001-use-sqlite.md", "docs/adr/0003-old.md"]
    );
}

/// More chunks than a list holds (400), all about the query, and one record that is not.
#[tokio::test(flavor = "multi_thread")]
async fn a_kind_reaches_a_record_that_the_unfiltered_lists_would_cut_off() {
    let mut files: Vec<(String, String)> = (0..420)
        .map(|n| (format!("src/m{n}.py"), format!("alpha beta gamma delta {n}\n")))
        .collect();
    files.push((
        "docs/adr/0001-storage.md".to_owned(),
        "# 1. Storage\n\n## Decision\n\nWe keep files on disk.\n".to_owned(),
    ));
    let files: Vec<(&str, &str)> = files.iter().map(|(p, t)| (p.as_str(), t.as_str())).collect();
    let fx = Fixture::with_files(&files);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let query = "alpha beta gamma delta";
    let any = search(query, 5, None, None, &mut HashEmbedder, &store)
        .await
        .expect("any");
    assert!(any.iter().all(|hit| hit.hit.path.starts_with("src/")));
    // Tagged: the store filters before it cuts the lists, so the record is found.
    let found = search(query, 5, None, Some(DocKind::Decision), &mut HashEmbedder, &store)
        .await
        .expect("decision");
    assert_eq!(paths_of(&found), ["docs/adr/0001-storage.md"]);
    // Untagged rows are judged after the lists are cut, and this record is not in them: the answer says so by being
    // empty, not by failing.
    let dir = tempfile::tempdir().expect("tempdir");
    let old = Store::open(dir.path().join("index").to_str().expect("utf-8 path"), DIM)
        .await
        .expect("open");
    let mut rows: Vec<ChunkRow> = (0..420)
        .map(|n| shelf_row(OLD, &format!("src/m{n}.py"), &format!("alpha beta gamma delta {n}"), ""))
        .collect();
    rows.push(shelf_row(
        OLD,
        "docs/adr/0001-storage.md",
        "Storage decision: files on disk",
        "",
    ));
    old.replace_repo(OLD, &rows).await.expect("old rows");
    let cut = search(query, 5, None, Some(DocKind::Decision), &mut HashEmbedder, &old)
        .await
        .expect("by path");
    assert!(cut.is_empty(), "{:?}", paths_of(&cut));
}

#[tokio::test(flavor = "multi_thread")]
async fn without_a_kind_the_tags_change_neither_the_order_nor_a_score() {
    let rows = |tagged: bool| {
        let tag = |kind: &'static str| if tagged { kind } else { "" };
        [
            shelf_row(OLD, "docs/adr/0001-x.md", "SQLite storage decision", tag("decision")),
            shelf_row(OLD, "src/a.py", "open_sqlite_storage(path)", tag("plain")),
            shelf_row(OLD, "CHANGELOG.md", "Added SQLite storage", tag("changelog")),
            shelf_row(OLD, "README.md", "storage for the demo", tag("plain")),
        ]
    };
    let mut answers = Vec::new();
    for tagged in [true, false] {
        let dir = tempfile::tempdir().expect("tempdir");
        let store = Store::open(dir.path().join("index").to_str().expect("utf-8 path"), DIM)
            .await
            .expect("open");
        store.replace_repo(OLD, &rows(tagged)).await.expect("rows");
        let hits = search("sqlite storage", 10, None, None, &mut HashEmbedder, &store)
            .await
            .expect("search");
        let every = candidates("sqlite storage", None, &mut HashEmbedder, &store)
            .await
            .expect("candidates");
        answers.push((hits, every));
    }
    assert_eq!(answers[0], answers[1]);
    assert_eq!(answers[0].0.len(), 4);
}

#[tokio::test(flavor = "multi_thread")]
async fn deep_search_takes_a_kind_and_the_reranker_reads_only_that_kind() {
    let fx = Fixture::with_files(&kind_files());
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let vector = HashEmbedder.embed_query("sqlite storage").expect("vector");
    let mut reranker = FakeReranker {
        favourite: "Decision",
        seen: Vec::new(),
    };
    let deep = deep_search(
        "sqlite storage",
        &vector,
        5,
        None,
        Some(DocKind::Decision),
        &mut reranker,
        &store,
    )
    .await
    .expect("deep search");
    assert_eq!(paths_of(&deep), ["docs/adr/0001-use-sqlite.md"]);
    assert_eq!(reranker.seen.len(), 1);
    // The same, asked of an index without tags: the paths decide, and the reranker still reads only that kind.
    let dir = tempfile::tempdir().expect("tempdir");
    let old = Store::open(dir.path().join("index").to_str().expect("utf-8 path"), DIM)
        .await
        .expect("open");
    let text = "SQLite storage";
    old.replace_repo(
        OLD,
        &[
            shelf_row(OLD, "docs/adr/0003-old.md", text, ""),
            shelf_row(OLD, "src/old.py", text, ""),
        ],
    )
    .await
    .expect("old rows");
    let mut reranker = FakeReranker {
        favourite: "",
        seen: Vec::new(),
    };
    let deep = deep_search(
        "sqlite storage",
        &vector,
        5,
        None,
        Some(DocKind::Decision),
        &mut reranker,
        &old,
    )
    .await
    .expect("deep search");
    assert_eq!(paths_of(&deep), ["docs/adr/0003-old.md"]);
    assert_eq!(reranker.seen.len(), 1);
}

#[tokio::test(flavor = "multi_thread")]
async fn deep_search_weighs_the_dense_list_as_the_bake_off_fitted() {
    let fx = Fixture::with_files(&[("src/a.py", "alpha = 1\n"), ("src/b.py", "beta = 2\n")]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    // The text matches no term, so only the dense list speaks, its best chunk at 1, and a reranker with one opinion adds
    // nothing.
    let vector = HashEmbedder.embed_query("alpha").expect("vector");
    let mut reranker = FakeReranker {
        favourite: "",
        seen: Vec::new(),
    };
    let deep = deep_search("zzzz", &vector, 1, None, None, &mut reranker, &store)
        .await
        .expect("deep search");
    assert!((deep[0].hit.score - 0.6).abs() < 1e-6, "{}", deep[0].hit.score);
}

#[tokio::test(flavor = "multi_thread")]
async fn deep_search_reranks_only_the_top_of_each_list() {
    let names: Vec<(String, String)> = (0..RERANK_DEPTH + 5)
        .map(|n| (format!("src/m{n}.py"), format!("alpha{n} = {n}\n")))
        .collect();
    let files: Vec<(&str, &str)> = names.iter().map(|(p, t)| (p.as_str(), t.as_str())).collect();
    let fx = Fixture::with_files(&files);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    index_repo(&fx.repo(&fx.url()), &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let vector = HashEmbedder.embed_query("alpha1").expect("vector");
    let mut reranker = FakeReranker {
        favourite: "",
        seen: Vec::new(),
    };
    // The text matches no term, so the dense list alone picks what the reranker reads.
    deep_search("zzzz", &vector, 5, None, None, &mut reranker, &store)
        .await
        .expect("deep search");
    assert_eq!(reranker.seen.len(), RERANK_DEPTH as usize);
}

#[tokio::test(flavor = "multi_thread")]
async fn a_licence_in_a_skipped_folder_decides_it_and_an_unreadable_one_leaves_it_location_only() {
    if !betterleaks_installed() {
        return;
    }
    let fx = Fixture::with_files(&[
        ("src/a.py", "def a():\n    return 1\n"),
        (
            "third_party/acme/LICENSE",
            "Copyright (c) 2026 A Company. All rights reserved.\n",
        ),
        ("third_party/acme/foo.c", "int foo;\n"),
        ("vendor/open/LICENSE", MIT_TEXT),
        ("vendor/open/lib.go", "package open\n"),
        ("ee/x.py", "def x():\n    return 2\n"),
    ]);
    // Latin-1 terms: not UTF-8, so not readable as text.
    fs::write(fx.work.join("ee/LICENSE"), b"Droits r\xe9serv\xe9s.\n").expect("write");
    git(&fx.work, &["add", "-A"]);
    git(&fx.work, &["commit", "-q", "-m", "terms"]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let url = fx.url();
    let repo = RepoToIndex {
        scan: SecretScan::Betterleaks,
        ..fx.repo(&url)
    };
    index_repo(&repo, &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    let rows = store.file_rows("github.com/fixture/demo").await.expect("rows");
    let of = |path: &str| {
        let row = rows.iter().find(|row| row.path == path).expect(path);
        (
            row.licence_class.clone(),
            row.licence_spdx.clone(),
            row.licence_source.clone(),
        )
    };
    let file = |class: &str, spdx: Option<&str>| (class.to_owned(), spdx.map(str::to_owned), "file".to_owned());
    assert_eq!(of("third_party/acme/foo.c"), file("U", None));
    assert_eq!(of("vendor/open/lib.go"), file("P", Some("MIT")));
    assert_eq!(of("ee/x.py"), file("U", None));
    assert_eq!(
        of("src/a.py"),
        ("P".to_owned(), Some("MIT".to_owned()), "config".to_owned())
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn a_reviewed_override_beats_tags_and_licence_files_below_it() {
    let fx = Fixture::with_files(&[
        ("assets/LICENSE", MIT_TEXT),
        (
            "assets/tagged.py",
            "# SPDX-License-Identifier: MIT\ndef a():\n    return 1\n",
        ),
        ("src/plain.py", "def b():\n    return 2\n"),
    ]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let url = fx.url();
    let overrides = [("assets".to_owned(), "CC-BY-NC-4.0".to_owned())];
    let repo = RepoToIndex {
        licence_overrides: &overrides,
        ..fx.repo(&url)
    };
    let report = index_repo(&repo, &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    assert!(
        report.unmatched_overrides.is_empty(),
        "{:?}",
        report.unmatched_overrides
    );
    let rows = store.file_rows("github.com/fixture/demo").await.expect("rows");
    let verdicts: Vec<(&str, &str, Option<&str>, &str)> = rows
        .iter()
        .map(|row| {
            (
                row.path.as_str(),
                row.licence_class.as_str(),
                row.licence_spdx.as_deref(),
                row.licence_source.as_str(),
            )
        })
        .collect();
    assert_eq!(
        verdicts,
        [
            ("assets/tagged.py", "R", Some("CC-BY-NC-4.0"), "override"),
            ("src/plain.py", "P", Some("MIT"), "config"),
        ]
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn an_override_that_matches_no_file_is_reported() {
    let fx = Fixture::with_files(&[("assets/a.py", "def a():\n    return 1\n")]);
    let store = fx.store().await;
    let clones = fx.tmp.path().join("clones");
    let url = fx.url();
    let overrides = [
        ("assets".to_owned(), "MIT".to_owned()),
        ("Assets".to_owned(), "CC-BY-NC-4.0".to_owned()),
    ];
    let repo = RepoToIndex {
        licence_overrides: &overrides,
        ..fx.repo(&url)
    };
    let report = index_repo(&repo, &clones, &mut HashEmbedder, &store)
        .await
        .expect("index");
    assert_eq!(report.unmatched_overrides, ["Assets"]);
}

#[tokio::test]
async fn local_index_assigns_local_licence_only_to_files_without_a_licence() {
    let fx = Fixture::with_files(&[
        ("signer.py", SIGNER),
        (
            "restricted.py",
            "# SPDX-License-Identifier: BUSL-1.1\nprint('restricted')\n",
        ),
        ("unknown/LICENSE", "Custom proprietary terms.\n"),
        ("unknown/walk.rs", WALKER),
    ]);
    let source = fx.work.to_str().expect("source path");
    let store = fx.store().await;
    let mut repo = fx.repo(source);
    repo.canonical_id = "local/git/fixture";
    repo.licence_class = "U";
    repo.licence_source = "unknown";
    repo.licence_spdx = None;
    let clones = fx.tmp.path().join("repos");
    let report = index_repo(&repo, &clones, &mut HashEmbedder, &store)
        .await
        .expect("index local repository");
    assert_eq!(report.head_commit, git(&fx.work, &["rev-parse", "HEAD"]));
    assert!(report.newest_tag.is_none());
    assert!(report.upstream_error.is_none());
    let files = store.file_rows(repo.canonical_id).await.expect("file licences");
    let class = |path| {
        files
            .iter()
            .find(|row| row.path == path)
            .expect("file in index")
            .licence_class
            .as_str()
    };
    assert_eq!(class("signer.py"), "L");
    assert_eq!(class("restricted.py"), "R");
    assert_eq!(class("unknown/walk.rs"), "U");

    write(&fx.work, "LICENSE", "Custom proprietary terms.\n");
    git(&fx.work, &["add", "LICENSE"]);
    git(&fx.work, &["commit", "-qm", "add proprietary terms"]);
    index_repo(&repo, &clones, &mut HashEmbedder, &store)
        .await
        .expect("reindex local repository");
    let files = store.file_rows(repo.canonical_id).await.expect("file licences");
    assert_eq!(
        files
            .iter()
            .find(|row| row.path == "signer.py")
            .expect("file in index")
            .licence_class,
        "U"
    );
}

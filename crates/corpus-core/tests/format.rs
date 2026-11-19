//! The format check against a real store: which folders are adopted, which are refused, and what a rebuild leaves.

use corpus_core::doc_kind::PLAIN;
use corpus_core::format::{
    FormatError, INDEX_FORMAT, REFUSAL_PREFIX, STAMP_FILE, Stamp, Verdict, check, read_stamp, rebuild, sample_key,
    write_stamp,
};
use corpus_core::store::{ChunkRow, Store};
use corpus_core::terms::terms;

const DIM: usize = 4;
const EMBEDDING: &str = "model@rev max 1024 tokens, pipeline 1";
const REPO: &str = "github.com/a/one";

async fn open(dir: &tempfile::TempDir) -> Store {
    let uri = dir.path().join("index");
    Store::open(uri.to_str().expect("utf-8 path"), DIM).await.expect("open")
}

/// A chunk stored as the indexer stores it, its embed key made under `embedding`.
fn chunk(path: &str, embedding: &str) -> ChunkRow {
    let text = format!("fn {}() {{}}\n", path.replace(['/', '.'], "_"));
    ChunkRow {
        repo: REPO.to_owned(),
        path: path.to_owned(),
        start_line: 1,
        end_line: 1,
        commit: "c0ffee".to_owned(),
        blob_sha: "b10b".to_owned(),
        language: "Rust".to_owned(),
        licence_class: "P".to_owned(),
        licence_spdx: Some("MIT".to_owned()),
        licence_source: "config".to_owned(),
        terms: terms(&text).join(" "),
        embed_key: sample_key(embedding, REPO, path, &text),
        doc_kind: PLAIN.to_owned(),
        text,
        vector: vec![1.0, 0.0, 0.0, 0.0],
    }
}

async fn index(store: &Store, embedding: &str) {
    let rows = [chunk("src/a.rs", embedding), chunk("src/b.rs", embedding)];
    store.replace_repo(REPO, &rows).await.expect("index");
}

#[tokio::test]
async fn a_new_folder_is_fresh_and_writes_no_stamp_until_it_is_indexed() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    assert_eq!(
        check(dir.path(), &store, EMBEDDING).await.expect("check"),
        Verdict::Fresh
    );
    assert_eq!(read_stamp(dir.path()).expect("read"), None);
}

#[tokio::test]
async fn an_unstamped_index_of_our_embedding_is_adopted_once() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    index(&store, EMBEDDING).await;
    assert_eq!(
        check(dir.path(), &store, EMBEDDING).await.expect("check"),
        Verdict::Adopt
    );
    let stamp = read_stamp(dir.path()).expect("read").expect("stamped now");
    assert_eq!(
        (stamp.format, stamp.embedding.as_str(), stamp.dim),
        (INDEX_FORMAT, EMBEDDING, DIM)
    );
    assert_eq!(
        check(dir.path(), &store, EMBEDDING).await.expect("again"),
        Verdict::Current
    );
}

#[tokio::test]
async fn an_unstamped_index_of_another_embedding_is_refused_and_left_unstamped() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    index(&store, "an older model").await;
    let result = check(dir.path(), &store, EMBEDDING).await;
    let Err(err) = result else {
        panic!("another embedding must be refused");
    };
    assert!(matches!(err, FormatError::Unstamped { .. }), "{err}");
    let message = err.to_string();
    assert!(
        message.starts_with(REFUSAL_PREFIX) && message.contains("--rebuild"),
        "{message}"
    );
    assert_eq!(read_stamp(dir.path()).expect("read"), None);
}

#[tokio::test]
async fn an_unstamped_index_without_embed_keys_cannot_be_proven() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    let blank = ChunkRow {
        embed_key: String::new(),
        ..chunk("src/a.rs", EMBEDDING)
    };
    store.replace_repo(REPO, &[blank]).await.expect("index");
    let result = check(dir.path(), &store, EMBEDDING).await;
    assert!(matches!(result, Err(FormatError::Unstamped { .. })), "{result:?}");
}

#[tokio::test]
async fn a_stamp_of_another_embedding_or_a_newer_format_is_refused() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    index(&store, EMBEDDING).await;
    write_stamp(dir.path(), &Stamp::new("another model", DIM)).expect("stamp");
    let result = check(dir.path(), &store, EMBEDDING).await;
    assert!(matches!(result, Err(FormatError::Embedding { .. })), "{result:?}");
    let newer = Stamp {
        format: INDEX_FORMAT + 1,
        ..Stamp::new(EMBEDDING, DIM)
    };
    write_stamp(dir.path(), &newer).expect("stamp");
    let result = check(dir.path(), &store, EMBEDDING).await;
    assert!(matches!(result, Err(FormatError::TooNew { .. })), "{result:?}");
}

#[tokio::test]
async fn a_rebuild_drops_the_index_and_the_stamp_and_leaves_a_fresh_folder() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    index(&store, EMBEDDING).await;
    write_stamp(dir.path(), &Stamp::new("another model", DIM)).expect("stamp");
    rebuild(dir.path(), &store).await.expect("rebuild");
    assert!(!dir.path().join(STAMP_FILE).exists());
    assert_eq!(store.chunk_dim().await.expect("dim"), None);
    assert_eq!(
        check(dir.path(), &store, EMBEDDING).await.expect("check"),
        Verdict::Fresh
    );
    // Doing it again, on a folder with nothing in it, is not an error.
    rebuild(dir.path(), &store).await.expect("again");
    index(&store, EMBEDDING).await;
    assert_eq!(store.chunk_dim().await.expect("dim"), Some(DIM));
}

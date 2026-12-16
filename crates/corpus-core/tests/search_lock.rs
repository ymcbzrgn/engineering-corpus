//! A server's threads share one embedder behind a lock. A search must give it back as soon as the query is embedded:
//! held while the lists are read, it makes concurrent searches run one after another.

use std::future::Future;
use std::pin::pin;
use std::sync::Mutex;
use std::task::{Context, Waker};

use corpus_core::doc_kind::PLAIN;
use corpus_core::embed::{EmbedError, TextEmbedder};
use corpus_core::index::{SearchHit, candidates, candidates_releasing, search, search_releasing};
use corpus_core::store::{ChunkRow, Store};

const DIM: usize = 64;

fn axis(n: usize) -> Vec<f32> {
    let mut vector = vec![0.0f32; DIM];
    vector[n % DIM] = 1.0;
    vector
}

#[derive(Default)]
struct Fixed {
    queries: usize,
}

impl TextEmbedder for Fixed {
    fn dim(&self) -> usize {
        DIM
    }
    fn max_tokens(&self) -> usize {
        512
    }
    fn count_tokens(&self, text: &str) -> Result<usize, EmbedError> {
        Ok(text.split_whitespace().count())
    }
    fn embed_documents(&mut self, texts: &[String]) -> Result<Vec<Vec<f32>>, EmbedError> {
        Ok(texts.iter().map(|_| axis(0)).collect())
    }
    fn embed_query(&mut self, _query: &str) -> Result<Vec<f32>, EmbedError> {
        self.queries += 1;
        Ok(axis(3))
    }
    fn profile(&self) -> &str {
        "fixed"
    }
}

fn row(n: usize) -> ChunkRow {
    ChunkRow {
        repo: "github.com/acme/retry".to_owned(),
        path: format!("src/f{n}.rs"),
        start_line: 1,
        end_line: 5,
        commit: "c0ffee".to_owned(),
        blob_sha: "b10b".to_owned(),
        language: "Rust".to_owned(),
        licence_class: "P".to_owned(),
        licence_spdx: Some("MIT".to_owned()),
        licence_source: "config".to_owned(),
        text: format!("retry with backoff {n}\n"),
        vector: axis(n),
        terms: format!("retry backoff w{n}"),
        embed_key: format!("key{n}"),
        doc_kind: PLAIN.to_owned(),
    }
}

async fn filled(dir: &tempfile::TempDir) -> Store {
    let uri = dir.path().join("index");
    let store = Store::open(uri.to_str().expect("utf-8 path"), DIM).await.expect("open");
    let rows: Vec<ChunkRow> = (0..40).map(row).collect();
    store
        .replace_repo("github.com/acme/retry", &rows)
        .await
        .expect("replace");
    store
}

fn places(hits: &[SearchHit]) -> Vec<(String, u32)> {
    hits.iter()
        .map(|hit| (hit.hit.path.clone(), hit.hit.start_line))
        .collect()
}

#[tokio::test]
async fn the_embedder_is_free_while_the_lists_are_read() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = filled(&dir).await;
    let embedder = Mutex::new(Some(Fixed::default()));

    let guard = embedder.lock().expect("lock");
    let mut searching = pin!(search_releasing("retry backoff", 5, None, None, guard, &store));
    // One poll runs the search up to its first wait, which is inside the reading of the lists.
    let first = searching.as_mut().poll(&mut Context::from_waker(Waker::noop()));
    assert!(
        first.is_pending(),
        "the search finished in one poll, so this test proves nothing"
    );
    assert!(
        embedder.try_lock().is_ok(),
        "the embedder is still locked while the lists are read"
    );

    let hits = searching.await.expect("search").expect("a model is loaded");
    assert_eq!(hits.len(), 5);
    assert_eq!(
        embedder.lock().expect("lock").as_ref().map(|model| model.queries),
        Some(1)
    );
}

#[tokio::test]
async fn releasing_the_embedder_does_not_change_the_answer() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = filled(&dir).await;
    let mut model = Fixed::default();
    let plain = search("retry backoff", 10, None, None, &mut model, &store)
        .await
        .expect("search");

    let embedder = Mutex::new(Some(Fixed::default()));
    let guard = embedder.lock().expect("lock");
    let released = search_releasing("retry backoff", 10, None, None, guard, &store)
        .await
        .expect("search")
        .expect("a model is loaded");

    assert!(!plain.is_empty());
    assert_eq!(places(&released), places(&plain));
}

#[tokio::test]
async fn no_loaded_model_is_said_and_the_lock_is_free() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = filled(&dir).await;
    let embedder = Mutex::new(None::<Fixed>);
    let guard = embedder.lock().expect("lock");
    let answer = search_releasing("retry", 5, None, None, guard, &store)
        .await
        .expect("search");
    assert!(answer.is_none());
    assert!(embedder.try_lock().is_ok());
}

#[tokio::test]
async fn candidates_free_the_embedder_while_the_lists_are_read() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = filled(&dir).await;
    let embedder = Mutex::new(Some(Fixed::default()));

    let guard = embedder.lock().expect("lock");
    let mut reading = pin!(candidates_releasing("retry backoff", None, guard, &store));
    let first = reading.as_mut().poll(&mut Context::from_waker(Waker::noop()));
    assert!(
        first.is_pending(),
        "the candidates came in one poll, so this test proves nothing"
    );
    assert!(
        embedder.try_lock().is_ok(),
        "the embedder is still locked while the lists are read"
    );
    let released = reading.await.expect("candidates").expect("a model is loaded");

    let mut model = Fixed::default();
    let plain = candidates("retry backoff", None, &mut model, &store)
        .await
        .expect("candidates");
    assert!(!plain.is_empty());
    assert_eq!(places(&released), places(&plain));
}

#[tokio::test]
async fn search_matches_candidates_including_text_and_matched_terms() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = Store::open(&dir.path().to_string_lossy(), DIM).await.expect("open");
    let rows: Vec<ChunkRow> = (0..6)
        .map(|i| {
            let mut r = row(i);
            if i % 2 == 0 {
                r.text = format!("retry backoff handler {i}");
            }
            r
        })
        .collect();
    store.replace_repo("github.com/acme/retry", &rows).await.expect("index");

    let mut model = Fixed::default();
    let all = candidates("retry backoff", None, &mut model, &store)
        .await
        .expect("candidates");
    let kept = search("retry backoff", 3, None, None, &mut model, &store)
        .await
        .expect("search");
    assert_eq!(kept.len(), 3);
    for (a, b) in all[..3].iter().zip(&kept) {
        assert_eq!(a.hit, b.hit);
        assert_eq!(a.dense_rank, b.dense_rank);
        assert_eq!(a.keyword_rank, b.keyword_rank);
        assert_eq!(a.matched_terms, b.matched_terms);
        assert_eq!(a.similarity, b.similarity);
        assert!(!b.hit.text.is_empty());
    }
}

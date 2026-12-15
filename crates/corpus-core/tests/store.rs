use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use arrow_array::{FixedSizeListArray, Float32Array, RecordBatch, StringArray, UInt32Array};
use arrow_schema::{DataType, Field, Schema};
use corpus_core::doc_kind::{DocKind, PLAIN, tag};
use corpus_core::store::{ChunkRow, DependencyRow, FileRow, NotParsedRow, Pruned, Store, StoreError, SymbolRow};
use corpus_core::terms::terms;

const DIM: usize = 4;

fn normalised(v: [f32; DIM]) -> Vec<f32> {
    let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    v.iter().map(|x| x / norm).collect()
}

fn row(repo: &str, path: &str, vector: [f32; DIM]) -> ChunkRow {
    ChunkRow {
        repo: repo.to_owned(),
        path: path.to_owned(),
        start_line: 3,
        end_line: 9,
        commit: "c0ffee".to_owned(),
        blob_sha: "b10b".to_owned(),
        language: "Rust".to_owned(),
        licence_class: "P".to_owned(),
        licence_spdx: Some("MIT".to_owned()),
        licence_source: "config".to_owned(),
        text: format!("text of {path}\n"),
        vector: normalised(vector),
        terms: terms(&format!("text of {path}")).join(" "),
        embed_key: format!("key of {path}"),
        doc_kind: PLAIN.to_owned(),
    }
}

/// A row whose file is of `kind`, as the indexer tags it.
fn kinded(repo: &str, path: &str, kind: Option<DocKind>, vector: [f32; DIM]) -> ChunkRow {
    ChunkRow {
        doc_kind: tag(kind).to_owned(),
        ..row(repo, path, vector)
    }
}

fn row_with(repo: &str, path: &str, text: &str, vector: [f32; DIM]) -> ChunkRow {
    ChunkRow {
        text: text.to_owned(),
        terms: terms(text).join(" "),
        ..row(repo, path, vector)
    }
}

async fn open(dir: &tempfile::TempDir) -> Store {
    let uri = dir.path().join("index");
    Store::open(uri.to_str().expect("utf-8 path"), DIM).await.expect("open")
}

fn paths(hits: &[corpus_core::store::StoredHit]) -> Vec<&str> {
    hits.iter().map(|h| h.path.as_str()).collect()
}

const ONE: &str = "github.com/a/one";
const TWO: &str = "github.com/b/two";

#[tokio::test]
async fn an_empty_index_returns_no_hits() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    assert!(
        store
            .nearest(&normalised([1.0, 0.0, 0.0, 0.0]), 5, None, None)
            .await
            .expect("search")
            .is_empty()
    );
    assert!(
        store
            .matching(&terms("text"), 5, None, None)
            .await
            .expect("match")
            .is_empty()
    );
    assert!(!store.full_text_ready().await.expect("ready"));
}

#[tokio::test]
async fn full_text_matches_rank_by_bm25_and_the_filter_applies_before_the_limit() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    let busy = "fn frobnicate() { frobnicate_all(); frobnicate(); }";
    store
        .replace_repo(
            ONE,
            &[
                row_with(ONE, "a.rs", busy, [1.0, 0.0, 0.0, 0.0]),
                row_with(ONE, "b.rs", "fn other() {}", [0.0, 1.0, 0.0, 0.0]),
            ],
        )
        .await
        .expect("write one");
    store
        .replace_repo(
            TWO,
            &[row_with(TWO, "c.rs", "// frobnicate once", [0.0, 0.0, 1.0, 0.0])],
        )
        .await
        .expect("write two");
    let query = terms("frobnicate");
    let all = store.matching(&query, 5, None, None).await.expect("match");
    assert_eq!(paths(&all), ["a.rs", "c.rs"]);
    assert!(all[0].score > all[1].score && all[1].score > 0.0);
    assert_eq!((all[0].repo.as_str(), all[0].text.as_str()), (ONE, busy));
    let only_two = store
        .matching(&query, 1, Some(&[TWO.to_owned()]), None)
        .await
        .expect("match");
    assert_eq!(paths(&only_two), ["c.rs"]);
    assert!(
        store
            .matching(&terms("absent"), 5, None, None)
            .await
            .expect("match")
            .is_empty()
    );
    assert!(store.matching(&[], 5, None, None).await.expect("match").is_empty());
    assert!(
        store
            .matching(&query, 5, Some(&[]), None)
            .await
            .expect("match")
            .is_empty()
    );
}

#[tokio::test]
async fn full_text_follows_replaced_rows() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    store
        .replace_repo(
            ONE,
            &[row_with(ONE, "old.rs", "fn frobnicate() {}", [1.0, 0.0, 0.0, 0.0])],
        )
        .await
        .expect("first");
    store
        .replace_repo(
            ONE,
            &[row_with(ONE, "new.rs", "fn defenestrate() {}", [1.0, 0.0, 0.0, 0.0])],
        )
        .await
        .expect("second");
    assert!(
        store
            .matching(&terms("frobnicate"), 5, None, None)
            .await
            .expect("match")
            .is_empty()
    );
    let found = store
        .matching(&terms("defenestrate"), 5, None, None)
        .await
        .expect("match");
    assert_eq!(paths(&found), ["new.rs"]);
}

/// The table as the engine wrote it before full-text search: every column but `terms`.
async fn write_table_without_terms(dir: &tempfile::TempDir, old: &ChunkRow) {
    let item = Arc::new(Field::new("item", DataType::Float32, true));
    let schema = Arc::new(Schema::new(vec![
        Field::new("repo", DataType::Utf8, false),
        Field::new("path", DataType::Utf8, false),
        Field::new("start_line", DataType::UInt32, false),
        Field::new("end_line", DataType::UInt32, false),
        Field::new("commit", DataType::Utf8, false),
        Field::new("blob_sha", DataType::Utf8, false),
        Field::new("language", DataType::Utf8, false),
        Field::new("licence_class", DataType::Utf8, false),
        Field::new("licence_spdx", DataType::Utf8, true),
        Field::new("licence_source", DataType::Utf8, false),
        Field::new("text", DataType::Utf8, false),
        Field::new("vector", DataType::FixedSizeList(item.clone(), DIM as i32), false),
    ]));
    let text = |value: &str| Arc::new(StringArray::from(vec![value.to_owned()]));
    let vectors = FixedSizeListArray::try_new(item, DIM as i32, Arc::new(Float32Array::from(old.vector.clone())), None)
        .expect("vectors");
    let batch = RecordBatch::try_new(
        schema,
        vec![
            text(&old.repo),
            text(&old.path),
            Arc::new(UInt32Array::from(vec![old.start_line])),
            Arc::new(UInt32Array::from(vec![old.end_line])),
            text(&old.commit),
            text(&old.blob_sha),
            text(&old.language),
            text(&old.licence_class),
            Arc::new(StringArray::from(vec![old.licence_spdx.clone()])),
            text(&old.licence_source),
            text(&old.text),
            Arc::new(vectors),
        ],
    )
    .expect("batch");
    let uri = dir.path().join("index");
    let db = lancedb::connect(uri.to_str().expect("utf-8 path"))
        .execute()
        .await
        .expect("connect");
    db.create_table("chunks", batch).execute().await.expect("old table");
}

#[tokio::test]
async fn a_table_from_before_full_text_search_takes_new_rows() {
    let dir = tempfile::tempdir().expect("tempdir");
    write_table_without_terms(&dir, &row(ONE, "old.rs", [1.0, 0.0, 0.0, 0.0])).await;
    let store = open(&dir).await;
    assert!(
        store
            .matching(&terms("text old"), 5, None, None)
            .await
            .expect("old table")
            .is_empty()
    );
    assert!(!store.full_text_ready().await.expect("ready"));
    store
        .replace_repo(
            TWO,
            &[row_with(TWO, "new.rs", "fn frobnicate() {}", [0.0, 1.0, 0.0, 0.0])],
        )
        .await
        .expect("replace");
    let all = store
        .nearest(&normalised([1.0, 1.0, 0.0, 0.0]), 5, None, None)
        .await
        .expect("nearest");
    let mut found = paths(&all);
    found.sort_unstable();
    assert_eq!(found, ["new.rs", "old.rs"]);
    // The old rows have no terms and no embed key until their repo is indexed again.
    assert!(store.vectors_by_key(ONE).await.expect("keys").is_empty());
    assert!(
        store
            .matching(&terms("text old"), 5, None, None)
            .await
            .expect("match")
            .is_empty()
    );
    assert_eq!(
        paths(
            &store
                .matching(&terms("frobnicate"), 5, None, None)
                .await
                .expect("match")
        ),
        ["new.rs"]
    );
    assert!(!store.full_text_ready().await.expect("ready"));
    store
        .replace_repo(ONE, &[row(ONE, "old.rs", [1.0, 0.0, 0.0, 0.0])])
        .await
        .expect("reindex");
    assert!(store.full_text_ready().await.expect("ready"));
    assert_eq!(
        paths(&store.matching(&terms("text old"), 5, None, None).await.expect("match")),
        ["old.rs"]
    );
}

#[tokio::test]
async fn stored_vectors_come_back_by_embed_key_for_one_repo() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    assert!(store.vectors_by_key(ONE).await.expect("empty index").is_empty());
    store
        .replace_repo(ONE, &[row(ONE, "a.rs", [1.0, 0.0, 0.0, 0.0])])
        .await
        .expect("write one");
    store
        .replace_repo(TWO, &[row(TWO, "c.rs", [0.0, 1.0, 0.0, 0.0])])
        .await
        .expect("write two");
    let cached = store.vectors_by_key(ONE).await.expect("keys");
    assert_eq!(cached.len(), 1);
    assert_eq!(cached["key of a.rs"], normalised([1.0, 0.0, 0.0, 0.0]));
    assert!(matches!(
        store.vectors_by_key("github.com/../etc").await,
        Err(StoreError::InvalidRepo(_))
    ));
}

#[tokio::test]
async fn chunk_vectors_come_back_as_asked_and_a_missing_chunk_is_left_out() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    // A split window can share its start with the next window.
    let mut split = row("github.com/a/b", "src/one.rs", [0.0, 1.0, 0.0, 0.0]);
    split.end_line = 40;
    store
        .replace_repo(
            "github.com/a/b",
            &[
                row("github.com/a/b", "src/one.rs", [1.0, 0.0, 0.0, 0.0]),
                split,
                row("github.com/a/b", "src/it's.rs", [0.0, 0.0, 1.0, 0.0]),
            ],
        )
        .await
        .expect("rows");
    let plain = row("github.com/a/b", "x", [0.0; DIM]);
    let (start, end) = (plain.start_line, plain.end_line);
    let asked = [
        ("src/it's.rs".to_owned(), start, end),
        ("src/one.rs".to_owned(), start, 40),
        ("src/one.rs".to_owned(), start, 999),
        ("src/one.rs".to_owned(), start, end),
    ];
    let vectors = store.chunk_vectors("github.com/a/b", &asked).await.expect("vectors");
    assert_eq!(
        vectors,
        [
            vec![0.0, 0.0, 1.0, 0.0],
            vec![0.0, 1.0, 0.0, 0.0],
            vec![1.0, 0.0, 0.0, 0.0]
        ]
    );
    assert!(
        store
            .chunk_vectors("github.com/a/b", &[])
            .await
            .expect("none")
            .is_empty()
    );
    assert!(
        store
            .chunk_vectors("github.com/c/d", &asked)
            .await
            .expect("other")
            .is_empty()
    );
}

#[tokio::test]
async fn nearest_rows_come_first_and_fields_round_trip() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    let mut unlicensed = row(ONE, "b.rs", [0.0, 1.0, 0.0, 0.0]);
    unlicensed.licence_spdx = None;
    unlicensed.licence_class = "U".to_owned();
    store
        .replace_repo(ONE, &[row(ONE, "a.rs", [1.0, 0.0, 0.0, 0.0]), unlicensed])
        .await
        .expect("write one");
    store
        .replace_repo(TWO, &[row(TWO, "c.rs", [0.9, 0.1, 0.0, 0.0])])
        .await
        .expect("write two");

    let hits = store
        .nearest(&normalised([1.0, 0.0, 0.0, 0.0]), 3, None, None)
        .await
        .expect("search");
    assert_eq!(paths(&hits), ["a.rs", "c.rs", "b.rs"]);
    assert!((hits[0].score - 1.0).abs() < 1e-5);
    assert!(hits[2].score.abs() < 1e-5);
    let top = &hits[0];
    assert_eq!(
        (
            top.repo.as_str(),
            top.start_line,
            top.end_line,
            top.commit.as_str(),
            top.text.as_str()
        ),
        (ONE, 3, 9, "c0ffee", "text of a.rs\n")
    );
    assert_eq!(
        (top.licence_class.as_str(), top.licence_spdx.as_deref()),
        ("P", Some("MIT"))
    );
    assert_eq!(
        (hits[2].licence_class.as_str(), hits[2].licence_spdx.as_deref()),
        ("U", None)
    );
}

#[tokio::test]
async fn the_repo_filter_restricts_hits() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    store
        .replace_repo(ONE, &[row(ONE, "a.rs", [1.0, 0.0, 0.0, 0.0])])
        .await
        .expect("write one");
    store
        .replace_repo(TWO, &[row(TWO, "c.rs", [0.9, 0.1, 0.0, 0.0])])
        .await
        .expect("write two");
    let query = normalised([1.0, 0.0, 0.0, 0.0]);
    let only_two = store
        .nearest(&query, 5, Some(&[TWO.to_owned()]), None)
        .await
        .expect("search");
    assert_eq!(paths(&only_two), ["c.rs"]);
    assert!(
        store
            .nearest(&query, 5, Some(&[]), None)
            .await
            .expect("search")
            .is_empty()
    );
}

#[tokio::test]
async fn a_kind_filter_applies_before_the_limit_on_both_lists() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    store
        .replace_repo(
            ONE,
            &[
                kinded(ONE, "src/a.rs", None, [1.0, 0.0, 0.0, 0.0]),
                kinded(ONE, "src/b.rs", None, [1.0, 0.1, 0.0, 0.0]),
                kinded(ONE, "docs/adr/0001-x.md", Some(DocKind::Decision), [0.2, 1.0, 0.0, 0.0]),
                kinded(ONE, "CHANGELOG.md", Some(DocKind::Changelog), [0.0, 1.0, 0.5, 0.0]),
            ],
        )
        .await
        .expect("write one");
    store
        .replace_repo(
            TWO,
            &[kinded(
                TWO,
                "docs/adr/0002-y.md",
                Some(DocKind::Decision),
                [0.1, 1.0, 0.0, 0.0],
            )],
        )
        .await
        .expect("write two");
    let query = normalised([1.0, 0.0, 0.0, 0.0]);
    let words = terms("text");
    // Nearer plain rows would fill a list of one; the filter keeps the record in it.
    assert_eq!(
        paths(&store.nearest(&query, 1, None, None).await.expect("any")),
        ["src/a.rs"]
    );
    assert_eq!(
        paths(
            &store
                .nearest(&query, 1, None, Some(DocKind::Decision))
                .await
                .expect("decision")
        ),
        ["docs/adr/0001-x.md"]
    );
    assert_eq!(
        paths(
            &store
                .nearest(&query, 5, None, Some(DocKind::Changelog))
                .await
                .expect("changelog")
        ),
        ["CHANGELOG.md"]
    );
    let found = store
        .matching(&words, 1, None, Some(DocKind::Decision))
        .await
        .expect("keyword decision");
    assert_eq!(found.len(), 1);
    assert!(found[0].path.starts_with("docs/adr/"), "{}", found[0].path);
    // It composes with the repo filter.
    let only_two = store
        .nearest(&query, 5, Some(&[TWO.to_owned()]), Some(DocKind::Decision))
        .await
        .expect("repo and kind");
    assert_eq!(paths(&only_two), ["docs/adr/0002-y.md"]);
    assert!(
        store
            .matching(&words, 5, Some(&[TWO.to_owned()]), Some(DocKind::Changelog))
            .await
            .expect("repo and kind")
            .is_empty()
    );
}

#[tokio::test]
async fn a_table_from_before_kind_tags_answers_a_kind_with_nothing_until_its_repo_is_indexed_again() {
    let dir = tempfile::tempdir().expect("tempdir");
    write_table_without_terms(&dir, &row(ONE, "docs/adr/0001-x.md", [1.0, 0.0, 0.0, 0.0])).await;
    let store = open(&dir).await;
    let query = normalised([1.0, 0.0, 0.0, 0.0]);
    assert!(!store.tags_complete(None).await.expect("untagged"));
    assert!(
        store
            .nearest(&query, 5, None, Some(DocKind::Decision))
            .await
            .expect("no column")
            .is_empty()
    );
    assert!(
        store
            .matching(&terms("text"), 5, None, Some(DocKind::Decision))
            .await
            .expect("no column")
            .is_empty()
    );
    store
        .replace_repo(
            TWO,
            &[
                kinded(TWO, "docs/adr/0002-y.md", Some(DocKind::Decision), [0.0, 1.0, 0.0, 0.0]),
                kinded(TWO, "src/b.rs", None, [0.0, 0.0, 1.0, 0.0]),
            ],
        )
        .await
        .expect("write two");
    // The column exists now; the old repo's rows carry the empty tag, which no kind matches.
    assert!(store.tags_complete(Some(&[TWO.to_owned()])).await.expect("two"));
    assert!(!store.tags_complete(Some(&[ONE.to_owned()])).await.expect("one"));
    assert!(!store.tags_complete(None).await.expect("all"));
    assert_eq!(
        paths(
            &store
                .nearest(&query, 5, None, Some(DocKind::Decision))
                .await
                .expect("decision")
        ),
        ["docs/adr/0002-y.md"]
    );
    store
        .replace_repo(
            ONE,
            &[kinded(
                ONE,
                "docs/adr/0001-x.md",
                Some(DocKind::Decision),
                [1.0, 0.0, 0.0, 0.0],
            )],
        )
        .await
        .expect("index one again");
    assert!(store.tags_complete(None).await.expect("all tagged"));
}

#[tokio::test]
async fn tags_are_complete_for_an_empty_index_and_checked_for_repo_ids() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    assert!(store.tags_complete(None).await.expect("empty"));
    assert!(store.tags_complete(Some(&[])).await.expect("no repos"));
    let unsafe_id = ["github.com/a/b' OR 1=1 --".to_owned()];
    assert!(matches!(
        store.tags_complete(Some(&unsafe_id)).await,
        Err(StoreError::InvalidRepo(_))
    ));
}

/// The bytes of every file under `path`.
fn folder_bytes(path: &Path) -> u64 {
    std::fs::read_dir(path)
        .expect("read dir")
        .flatten()
        .map(|entry| {
            let kind = entry.file_type().expect("file type");
            if kind.is_dir() {
                folder_bytes(&entry.path())
            } else {
                entry.metadata().expect("metadata").len()
            }
        })
        .sum()
}

#[tokio::test]
async fn pruning_frees_the_old_versions_and_keeps_every_row() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    // An index that has nothing to prune says so.
    assert_eq!(
        store.prune_old_versions(Duration::ZERO).await.expect("empty"),
        Pruned::default()
    );
    // Every write of a repo leaves the rows it replaced behind in an old version of the table.
    for _ in 0..4 {
        store
            .replace_repo(
                ONE,
                &[
                    row(ONE, "a.rs", [1.0, 0.0, 0.0, 0.0]),
                    row(ONE, "b.rs", [0.0, 1.0, 0.0, 0.0]),
                ],
            )
            .await
            .expect("write one");
    }
    store
        .replace_repo(TWO, &[row(TWO, "c.rs", [0.0, 0.0, 1.0, 0.0])])
        .await
        .expect("write two");
    store
        .replace_files(TWO, &[scanned(TWO, "c.rs", None)])
        .await
        .expect("files");
    let folder = dir.path().join("index");
    let before = folder_bytes(&folder);
    // An absurd age is not an overflow.
    assert_eq!(
        store.prune_old_versions(Duration::MAX).await.expect("max"),
        Pruned::default()
    );
    // Versions younger than the age asked stay: a server that is reading them is not cut off.
    let week = Duration::from_secs(7 * 24 * 3600);
    assert_eq!(store.prune_old_versions(week).await.expect("young"), Pruned::default());
    assert_eq!(folder_bytes(&folder), before);
    // Older than now: every version but the newest goes, and the files only they used.
    let pruned = store.prune_old_versions(Duration::ZERO).await.expect("prune");
    assert!(pruned.versions >= 4, "{pruned:?}");
    assert!(pruned.bytes > 0, "{pruned:?}");
    assert!(folder_bytes(&folder) < before);
    // Nothing the index answers with is gone.
    let query = normalised([1.0, 1.0, 1.0, 0.0]);
    let all = store.nearest(&query, 10, None, None).await.expect("nearest");
    let mut found = paths(&all);
    found.sort_unstable();
    assert_eq!(found, ["a.rs", "b.rs", "c.rs"]);
    assert_eq!(
        paths(
            &store
                .matching(&terms("text of a.rs"), 1, None, None)
                .await
                .expect("match")
        ),
        ["a.rs"]
    );
    assert!(store.file_row(TWO, "c.rs").await.expect("file").is_some());
    // A second prune has nothing left to free.
    assert_eq!(
        store.prune_old_versions(Duration::ZERO).await.expect("again").versions,
        0
    );
}

#[tokio::test]
async fn replace_repo_drops_old_rows_and_leaves_other_repos_alone() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    store
        .replace_repo(ONE, &[row(ONE, "old.rs", [1.0, 0.0, 0.0, 0.0])])
        .await
        .expect("first");
    store
        .replace_repo(TWO, &[row(TWO, "keep.rs", [0.0, 1.0, 0.0, 0.0])])
        .await
        .expect("two");
    store
        .replace_repo(ONE, &[row(ONE, "new.rs", [1.0, 0.0, 0.0, 0.0])])
        .await
        .expect("second");
    let all = store
        .nearest(&normalised([1.0, 1.0, 0.0, 0.0]), 10, None, None)
        .await
        .expect("search");
    let mut found = paths(&all);
    found.sort_unstable();
    assert_eq!(found, ["keep.rs", "new.rs"]);
    store.replace_repo(ONE, &[]).await.expect("empty");
    let left = store
        .nearest(&normalised([1.0, 1.0, 0.0, 0.0]), 10, None, None)
        .await
        .expect("search");
    assert_eq!(paths(&left), ["keep.rs"]);
}

#[tokio::test]
async fn unsafe_repo_ids_and_bad_vectors_are_rejected() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    let query = normalised([1.0, 0.0, 0.0, 0.0]);
    for repo in [
        "github.com/a",
        "github.com/a/b'; drop",
        "GitHub.com/a/b",
        "github.com/../b",
        "github.com/a/b/c",
        "",
    ] {
        assert!(
            matches!(store.replace_repo(repo, &[]).await, Err(StoreError::InvalidRepo(_))),
            "{repo}"
        );
        assert!(matches!(
            store.nearest(&query, 5, Some(&[repo.to_owned()]), None).await,
            Err(StoreError::InvalidRepo(_))
        ));
    }
    let mismatched = [row(TWO, "x.rs", [1.0, 0.0, 0.0, 0.0])];
    assert!(matches!(
        store.replace_repo(ONE, &mismatched).await,
        Err(StoreError::InvalidRepo(_))
    ));
    assert!(matches!(
        store.nearest(&[1.0, 0.0], 5, None, None).await,
        Err(StoreError::Dimension { expected: 4, got: 2 })
    ));
    let nan = [f32::NAN, 0.0, 0.0, 0.0];
    assert!(matches!(
        store.nearest(&nan, 5, None, None).await,
        Err(StoreError::NonFinite)
    ));
}

fn symbol(repo: &str, path: &str, name: &str, is_definition: bool, line: u32) -> SymbolRow {
    SymbolRow {
        repo: repo.to_owned(),
        path: path.to_owned(),
        commit: "c0ffee".to_owned(),
        blob_sha: "b10b".to_owned(),
        language: "Rust".to_owned(),
        name: name.to_owned(),
        kind: if is_definition { "function" } else { "call" }.to_owned(),
        is_definition,
        name_line: line,
        start_line: line,
        end_line: line + 2,
        doc: is_definition.then(|| format!("{name} docs")),
    }
}

#[tokio::test]
async fn symbols_are_found_by_exact_name_per_repo() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    assert!(store.symbols("sign", true, None, 10).await.expect("empty").is_empty());
    store
        .replace_symbols(
            ONE,
            &[
                symbol(ONE, "a.rs", "sign", true, 3),
                symbol(ONE, "b.rs", "sign", false, 9),
                symbol(ONE, "b.rs", "signature", true, 20),
            ],
        )
        .await
        .expect("write one");
    store
        .replace_symbols(TWO, &[symbol(TWO, "c.rs", "sign", false, 4)])
        .await
        .expect("write two");
    let defs = store.symbols("sign", true, None, 10).await.expect("defs");
    assert_eq!(
        defs.iter()
            .map(|s| (s.path.as_str(), s.name_line, s.doc.as_deref()))
            .collect::<Vec<_>>(),
        [("a.rs", 3, Some("sign docs"))]
    );
    let mut refs: Vec<(String, u32)> = store
        .symbols("sign", false, None, 10)
        .await
        .expect("refs")
        .into_iter()
        .map(|s| (s.repo, s.name_line))
        .collect();
    refs.sort();
    assert_eq!(refs, [(ONE.to_owned(), 9), (TWO.to_owned(), 4)]);
    let only_two = store
        .symbols("sign", false, Some(&[TWO.to_owned()]), 10)
        .await
        .expect("filtered");
    assert_eq!(only_two.len(), 1);
    // A quote in a name is a literal character, never SQL.
    assert!(
        store
            .symbols("x' OR '1'='1", true, None, 10)
            .await
            .expect("quoted")
            .is_empty()
    );

    store
        .replace_symbols(ONE, &[symbol(ONE, "a.rs", "verify", true, 5)])
        .await
        .expect("replace");
    assert!(store.symbols("sign", true, None, 10).await.expect("gone").is_empty());
    assert_eq!(
        store.symbols("sign", false, None, 10).await.expect("other repo").len(),
        1
    );
}

/// `usage` asks for the references to one name in every dependent repo at once. Read in one pass, each repo must give
/// what its own query gave: the same rows up to the cap, chosen in the same order, sorted the same way.
#[tokio::test]
async fn references_by_repo_give_what_one_query_per_repo_gave() {
    const CAP: usize = 50;
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    let repos: Vec<String> = (0..4).map(|n| format!("github.com/fixture/r{n}")).collect();
    for (n, repo) in repos.iter().enumerate() {
        // Under, at and over the cap; written against path order, so the first rows read are not the first sorted.
        let mut rows: Vec<SymbolRow> = (0..20 + 30 * n as u32)
            .rev()
            .map(|i| symbol(repo, &format!("src/f{:03}.rs", (i * 37) % 101), "get", false, i + 1))
            .collect();
        rows.push(symbol(repo, "src/def.rs", "get", true, 1));
        rows.push(symbol(repo, "src/other.rs", "post", false, 2));
        store.replace_symbols(repo, &rows).await.expect("write");
    }
    let asked = &repos[..3];

    let together = store.references_by_repo("get", asked, CAP).await.expect("together");
    for repo in &repos {
        let alone: Vec<(String, String, u32)> = store
            .symbols("get", false, Some(std::slice::from_ref(repo)), CAP)
            .await
            .expect("alone")
            .into_iter()
            .map(|row| (row.commit, row.path, row.name_line))
            .collect();
        let read = together.get(repo).map(|references| {
            references
                .iter()
                .map(|r| (r.commit.clone(), r.path.clone(), r.name_line))
                .collect::<Vec<_>>()
        });
        if asked.contains(repo) {
            assert_eq!(read, Some(alone), "{repo}");
        } else {
            assert_eq!(read, None, "{repo} was not asked for");
        }
    }
    let counts: Vec<usize> = asked.iter().map(|repo| together[repo].len()).collect();
    assert_eq!(counts, [20, CAP, CAP]);

    assert!(
        store
            .references_by_repo("", asked, CAP)
            .await
            .expect("no name")
            .is_empty()
    );
    assert!(
        store
            .references_by_repo("get", &[], CAP)
            .await
            .expect("no repos")
            .is_empty()
    );
    assert!(
        store
            .references_by_repo("get", &["../escape".to_owned()], CAP)
            .await
            .is_err()
    );
}

#[tokio::test]
async fn references_inside_a_definition_are_its_callees() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    store
        .replace_symbols(
            ONE,
            &[
                symbol(ONE, "a.rs", "sign", true, 3),
                symbol(ONE, "a.rs", "digest", false, 4),
                symbol(ONE, "a.rs", "encode", false, 5),
                symbol(ONE, "a.rs", "later", false, 40),
                symbol(ONE, "b.rs", "digest", false, 4),
            ],
        )
        .await
        .expect("write");
    let inside = store.references_in(ONE, "a.rs", 3, 5, 10).await.expect("span");
    assert_eq!(
        inside
            .iter()
            .map(|s| (s.name.as_str(), s.name_line))
            .collect::<Vec<_>>(),
        [("digest", 4), ("encode", 5)]
    );
    assert!(
        store
            .references_in(TWO, "a.rs", 1, 99, 10)
            .await
            .expect("other repo")
            .is_empty()
    );
}

fn fact(repo: &str, path: &str, line: u32, name: &str) -> DependencyRow {
    DependencyRow {
        repo: repo.to_owned(),
        commit: "c0ffee".to_owned(),
        path: path.to_owned(),
        line,
        ecosystem: "cargo".to_owned(),
        name: name.to_owned(),
        written: name.to_owned(),
        version: Some("1.0.0".to_owned()),
        constraint: None,
        marker: None,
        source_kind: "registry".to_owned(),
        source_url: "https://github.com/rust-lang/crates.io-index".to_owned(),
        source_rev: None,
        scope: None,
    }
}

#[tokio::test]
async fn dependency_facts_and_refusals_round_trip_and_are_replaced_per_repo() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    assert_eq!(store.dependencies_of(ONE).await.expect("empty"), (vec![], vec![]));
    let unpinned = DependencyRow {
        ecosystem: "pypi".to_owned(),
        written: "Requests".to_owned(),
        version: None,
        constraint: Some(">=2.0".to_owned()),
        marker: Some("sys_platform == \"linux\"".to_owned()),
        source_kind: "git".to_owned(),
        source_url: "https://github.com/psf/requests".to_owned(),
        source_rev: Some("0e322af".to_owned()),
        scope: Some("dev".to_owned()),
        ..fact(ONE, "requirements.txt", 2, "requests")
    };
    let one = [
        fact(ONE, "Cargo.lock", 9, "serde"),
        fact(ONE, "Cargo.lock", 3, "anyhow"),
        unpinned,
    ];
    let refused = [NotParsedRow {
        repo: ONE.to_owned(),
        commit: "c0ffee".to_owned(),
        path: "yarn.lock".to_owned(),
        reason: "no reader for yarn.lock".to_owned(),
    }];
    store
        .replace_dependencies(ONE, &one, &refused)
        .await
        .expect("write one");
    store
        .replace_dependencies(TWO, &[fact(TWO, "Cargo.lock", 3, "serde")], &[])
        .await
        .expect("write two");
    let (facts, not_parsed) = store.dependencies_of(ONE).await.expect("read one");
    assert_eq!(facts, [one[1].clone(), one[0].clone(), one[2].clone()]);
    assert_eq!(not_parsed, refused);

    store.replace_dependencies(ONE, &[], &[]).await.expect("clear one");
    assert_eq!(store.dependencies_of(ONE).await.expect("cleared"), (vec![], vec![]));
    assert_eq!(
        store.dependencies_of(TWO).await.expect("two").0,
        [fact(TWO, "Cargo.lock", 3, "serde")]
    );
}

fn scanned(repo: &str, path: &str, masked_text: Option<&str>) -> FileRow {
    FileRow {
        repo: repo.to_owned(),
        commit: "c0ffee".to_owned(),
        path: path.to_owned(),
        blob_sha: "b".repeat(40),
        masked_text: masked_text.map(str::to_owned),
        licence_class: "P".to_owned(),
        licence_spdx: Some("MIT".to_owned()),
        licence_source: "file".to_owned(),
    }
}

#[tokio::test]
async fn scanned_files_round_trip_and_are_replaced_per_repo() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    assert_eq!(store.file_rows(ONE).await.expect("no table yet"), []);
    assert_eq!(store.file_row(ONE, "a.py").await.expect("no table yet"), None);
    let one = [
        scanned(ONE, "src/b.py", None),
        scanned(ONE, "a.py", Some("token = '‹secret masked: github-pat›'\n")),
    ];
    store.replace_files(ONE, &one).await.expect("write one");
    store
        .replace_files(TWO, &[scanned(TWO, "a.py", None)])
        .await
        .expect("write two");
    assert_eq!(
        store.file_rows(ONE).await.expect("one"),
        [one[1].clone(), one[0].clone()]
    );
    assert_eq!(store.file_row(ONE, "a.py").await.expect("a.py"), Some(one[1].clone()));
    assert_eq!(store.file_row(ONE, "c.py").await.expect("absent"), None);
    // A path matches whole, never as a pattern.
    assert_eq!(store.file_row(ONE, "%.py").await.expect("literal"), None);

    store.replace_files(ONE, &[]).await.expect("clear one");
    assert_eq!(store.file_rows(ONE).await.expect("cleared"), []);
    assert_eq!(store.file_rows(TWO).await.expect("two"), [scanned(TWO, "a.py", None)]);
    for result in [
        store.replace_files(ONE, &[scanned(TWO, "a.py", None)]).await,
        store.replace_files("../x", &[]).await,
    ] {
        assert!(matches!(result, Err(StoreError::InvalidRepo(_))), "{result:?}");
    }
    assert!(matches!(
        store.file_row("x' OR '1'='1", "a.py").await,
        Err(StoreError::InvalidRepo(_))
    ));
}

#[tokio::test]
async fn dependency_rows_must_belong_to_the_repo_they_are_written_for() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    let stray = NotParsedRow {
        repo: TWO.to_owned(),
        commit: "c0ffee".to_owned(),
        path: "yarn.lock".to_owned(),
        reason: "no reader for yarn.lock".to_owned(),
    };
    for result in [
        store
            .replace_dependencies(ONE, &[fact(TWO, "Cargo.lock", 3, "serde")], &[])
            .await,
        store.replace_dependencies(ONE, &[], &[stray]).await,
        store.replace_dependencies("../x", &[], &[]).await,
    ] {
        assert!(matches!(result, Err(StoreError::InvalidRepo(_))), "{result:?}");
    }
    assert!(matches!(
        store.dependencies_of("x' OR '1'='1").await,
        Err(StoreError::InvalidRepo(_))
    ));
}

#[tokio::test]
async fn facts_are_found_by_ecosystem_and_normal_name() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    let pairs = |ecosystem: &str, name: &str| [(ecosystem.to_owned(), name.to_owned())];
    assert!(
        store
            .facts_named(&pairs("cargo", "serde"), None)
            .await
            .expect("no table yet")
            .is_empty()
    );
    let npm_serde = DependencyRow {
        ecosystem: "npm".to_owned(),
        ..fact(ONE, "package-lock.json", 12, "serde")
    };
    store
        .replace_dependencies(
            ONE,
            &[
                fact(ONE, "Cargo.lock", 9, "serde"),
                fact(ONE, "Cargo.lock", 3, "anyhow"),
                npm_serde.clone(),
            ],
            &[],
        )
        .await
        .expect("write one");
    let refused = NotParsedRow {
        repo: TWO.to_owned(),
        commit: "c0ffee".to_owned(),
        path: "yarn.lock".to_owned(),
        reason: "no reader for yarn.lock".to_owned(),
    };
    store
        .replace_dependencies(
            TWO,
            &[fact(TWO, "Cargo.lock", 3, "serde")],
            std::slice::from_ref(&refused),
        )
        .await
        .expect("write two");

    let cargo = store.facts_named(&pairs("cargo", "serde"), None).await.expect("cargo");
    assert_eq!(
        cargo,
        [fact(ONE, "Cargo.lock", 9, "serde"), fact(TWO, "Cargo.lock", 3, "serde")]
    );
    let both = [
        ("cargo".to_owned(), "serde".to_owned()),
        ("npm".to_owned(), "serde".to_owned()),
    ];
    let only_one = store
        .facts_named(&both, Some(&[ONE.to_owned()]))
        .await
        .expect("filtered");
    assert_eq!(only_one, [fact(ONE, "Cargo.lock", 9, "serde"), npm_serde]);
    // A quote in a name is a literal character, never SQL.
    assert!(
        store
            .facts_named(&pairs("cargo", "x' OR '1'='1"), None)
            .await
            .expect("quoted")
            .is_empty()
    );
    assert_eq!(store.not_parsed(None).await.expect("all"), [refused]);
    assert!(store.not_parsed(Some(&[ONE.to_owned()])).await.expect("one").is_empty());
}

/// The columns of the chunk table's indices, sorted.
async fn indexed_columns(dir: &tempfile::TempDir) -> Vec<Vec<String>> {
    let uri = dir.path().join("index");
    let db = lancedb::connect(uri.to_str().expect("utf-8 path"))
        .execute()
        .await
        .expect("connect");
    let table = db.open_table("chunks").execute().await.expect("chunks");
    let mut columns: Vec<Vec<String>> = table
        .list_indices()
        .await
        .expect("indices")
        .into_iter()
        .map(|index| index.columns)
        .collect();
    columns.sort();
    columns
}

#[tokio::test]
async fn the_chunk_table_indexes_repo_for_filtered_searches() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    store
        .replace_repo(ONE, &[row(ONE, "a.rs", [1.0, 0.0, 0.0, 0.0])])
        .await
        .expect("write one");
    // At 1M rows a repo filter scans the column in 357 ms without this index and takes 4.6 ms with it (measured in
    // the bake-off).
    assert_eq!(
        indexed_columns(&dir).await,
        [
            vec!["doc_kind".to_owned()],
            vec!["repo".to_owned()],
            vec!["terms".to_owned()]
        ]
    );
    store
        .replace_repo(TWO, &[row(TWO, "b.rs", [0.0, 1.0, 0.0, 0.0])])
        .await
        .expect("write two");
    assert_eq!(indexed_columns(&dir).await.len(), 3);
    let hits = store
        .nearest(&normalised([0.0, 1.0, 0.0, 0.0]), 5, Some(&[TWO.to_owned()]), None)
        .await
        .expect("filtered");
    assert_eq!(paths(&hits), ["b.rs"]);
}

#[tokio::test]
async fn remove_repo_forgets_one_repo_in_every_table_and_keeps_the_others() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    // An index with no tables yet has nothing to forget, and that is not an error.
    store.remove_repo(ONE).await.expect("empty index");
    for (repo, vector) in [(ONE, [1.0, 0.0, 0.0, 0.0]), (TWO, [0.0, 1.0, 0.0, 0.0])] {
        store
            .replace_repo(repo, &[row_with(repo, "a.rs", "verify the signature", vector)])
            .await
            .expect("chunks");
        store
            .replace_symbols(repo, &[symbol(repo, "a.rs", "sign", true, 3)])
            .await
            .expect("symbols");
        let refused = NotParsedRow {
            repo: repo.to_owned(),
            commit: "c0ffee".to_owned(),
            path: "yarn.lock".to_owned(),
            reason: "no reader for yarn.lock".to_owned(),
        };
        store
            .replace_dependencies(repo, &[fact(repo, "Cargo.lock", 3, "serde")], &[refused])
            .await
            .expect("dependencies");
        store
            .replace_files(repo, &[scanned(repo, "a.rs", None)])
            .await
            .expect("files");
    }

    store.remove_repo(ONE).await.expect("remove one");

    // The dense list, the full-text list and every lookup no longer know it, with or without a repo filter.
    let query = normalised([1.0, 1.0, 0.0, 0.0]);
    let left = |hits: Vec<corpus_core::store::StoredHit>| hits.into_iter().map(|hit| hit.repo).collect::<Vec<_>>();
    assert_eq!(left(store.nearest(&query, 10, None, None).await.expect("dense")), [TWO]);
    assert_eq!(
        left(
            store
                .matching(&terms("verify signature"), 10, None, None)
                .await
                .expect("full text")
        ),
        [TWO]
    );
    let only_one = [ONE.to_owned()];
    assert!(
        store
            .nearest(&query, 10, Some(&only_one), None)
            .await
            .expect("filtered")
            .is_empty()
    );
    assert!(
        store
            .symbols("sign", true, Some(&only_one), 10)
            .await
            .expect("symbols")
            .is_empty()
    );
    assert_eq!(
        store.dependencies_of(ONE).await.expect("dependencies"),
        (vec![], vec![])
    );
    assert_eq!(store.file_rows(ONE).await.expect("files"), []);
    assert_eq!(store.not_parsed(Some(&only_one)).await.expect("not parsed"), []);

    // The other repo keeps all of it.
    let only_two = [TWO.to_owned()];
    assert_eq!(
        store
            .symbols("sign", true, Some(&only_two), 10)
            .await
            .expect("symbols")
            .len(),
        1
    );
    assert_eq!(store.dependencies_of(TWO).await.expect("dependencies").0.len(), 1);
    assert_eq!(store.file_rows(TWO).await.expect("files"), [scanned(TWO, "a.rs", None)]);
    assert_eq!(store.not_parsed(Some(&only_two)).await.expect("not parsed").len(), 1);

    // Removing it again, or removing the last repo, still works, and a removed repo can be indexed anew.
    store.remove_repo(ONE).await.expect("again");
    store.remove_repo(TWO).await.expect("last");
    assert!(store.nearest(&query, 10, None, None).await.expect("empty").is_empty());
    store
        .replace_repo(ONE, &[row(ONE, "back.rs", [1.0, 0.0, 0.0, 0.0])])
        .await
        .expect("index it anew");
    assert_eq!(
        paths(&store.nearest(&query, 10, None, None).await.expect("back")),
        ["back.rs"]
    );
}

#[tokio::test]
async fn remove_repo_refuses_an_id_that_is_not_canonical() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    store
        .replace_repo(ONE, &[row(ONE, "a.rs", [1.0, 0.0, 0.0, 0.0])])
        .await
        .expect("one");
    for bad in ["../x", "github.com/a/one' OR '1'='1", "github.com/A/One", ""] {
        let result = store.remove_repo(bad).await;
        assert!(matches!(result, Err(StoreError::InvalidRepo(_))), "{bad}: {result:?}");
    }
    let query = normalised([1.0, 0.0, 0.0, 0.0]);
    assert_eq!(
        paths(&store.nearest(&query, 10, None, None).await.expect("kept")),
        ["a.rs"]
    );
}

#[tokio::test]
async fn nearest_and_matching_without_text_match_with_text_once_fetched() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir).await;
    let mut a = row(ONE, "a.rs", [1.0, 0.0, 0.0, 0.0]);
    a.text = "alpha beta gamma".to_owned();
    let mut b = row(ONE, "b.rs", [0.8, 0.6, 0.0, 0.0]);
    b.text = "beta delta".to_owned();
    let mut c = row(TWO, "c.rs", [0.0, 1.0, 0.0, 0.0]);
    c.text = "gamma epsilon".to_owned();
    store.replace_repo(ONE, &[a, b]).await.expect("one");
    store.replace_repo(TWO, &[c]).await.expect("two");

    assert!(store.chunk_texts(&[]).await.expect("empty").is_empty());

    let query = normalised([1.0, 0.0, 0.0, 0.0]);
    let dense_full = store.nearest(&query, 10, None, None).await.expect("nearest");
    let dense_meta = store
        .nearest_without_text(&query, 10, None, None)
        .await
        .expect("nearest_without_text");
    assert_eq!(dense_meta.len(), dense_full.len());
    assert!(dense_meta.iter().all(|(_, h)| h.text.is_empty()));

    let fts_full = store
        .matching(&terms("gamma beta"), 10, None, None)
        .await
        .expect("matching");
    let fts_meta = store
        .matching_without_text(&terms("gamma beta"), 10, None, None)
        .await
        .expect("matching_without_text");
    assert_eq!(fts_meta.len(), fts_full.len());
    assert!(fts_meta.iter().all(|(_, h)| h.text.is_empty()));

    let mut ids: Vec<u64> = dense_meta.iter().chain(&fts_meta).map(|(id, _)| *id).collect();
    ids.sort_unstable();
    ids.dedup();
    let texts = store.chunk_texts(&ids).await.expect("chunk_texts");

    let hydrate = |meta: Vec<(u64, corpus_core::store::StoredHit)>| -> Vec<corpus_core::store::StoredHit> {
        meta.into_iter()
            .map(|(id, mut h)| {
                h.text = texts.get(&id).cloned().expect("text for row id");
                h
            })
            .collect()
    };
    assert_eq!(hydrate(dense_meta), dense_full);
    assert_eq!(hydrate(fts_meta), fts_full);
}

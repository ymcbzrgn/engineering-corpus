//! grep reads every file of one repo from a table that holds the files of all of them. Its time must follow that
//! repo's rows, not the table's: on 1,020 repos an 8-row batch over the whole table took 36 s where one read took 2 s.
//! A binary of its own, so the memory test beside it measures nothing of this one.

use std::future::Future;
use std::time::Instant;

use corpus_core::store::{FileRow, Store};

const REPO: &str = "github.com/fixture/large";
const OTHERS: usize = 100;
const OTHER_FILES: usize = 2000;
const TARGET_FILES: usize = 5000;

fn file(repo: &str, i: usize, masked: bool) -> FileRow {
    FileRow {
        repo: repo.to_owned(),
        commit: "c0ffee".to_owned(),
        path: format!("src/f{i:05}.py"),
        blob_sha: "b".repeat(40),
        masked_text: masked.then(|| format!("key = [masked] {repo} {i}")),
        licence_class: "P".to_owned(),
        licence_spdx: Some("MIT".to_owned()),
        licence_source: "file".to_owned(),
    }
}

/// The shortest of three runs of `work`, in seconds: the box is shared, so one run can be slow for other reasons.
async fn fastest<T, F: Future<Output = T>>(mut work: impl FnMut() -> F) -> (T, f64) {
    let mut best = f64::MAX;
    let mut out = None;
    for _ in 0..3 {
        let started = Instant::now();
        out = Some(work().await);
        best = best.min(started.elapsed().as_secs_f64());
    }
    (out.expect("ran three times"), best)
}

#[tokio::test]
async fn reading_one_repos_files_takes_the_time_of_its_rows_not_of_the_table() {
    let dir = tempfile::tempdir().expect("tempdir");
    let uri = dir.path().join("index");
    let store = Store::open(uri.to_str().expect("utf-8 path"), 4).await.expect("open");
    for n in 0..OTHERS {
        let repo = format!("github.com/fixture/other{n:03}");
        let rows: Vec<FileRow> = (0..OTHER_FILES).map(|i| file(&repo, i, i == 3)).collect();
        store.replace_files(&repo, &rows).await.expect("write other");
    }
    // Two different masked texts, so the column is not one repeated value: a plain repo, as most are.
    let rows: Vec<FileRow> = (0..TARGET_FILES)
        .map(|i| file(REPO, i, [11, 4321].contains(&i)))
        .collect();
    store.replace_files(REPO, &rows).await.expect("write target");

    let (licences, licence_secs) = fastest(|| store.file_licences(REPO)).await;
    assert_eq!(licences.expect("licences").len(), TARGET_FILES);
    let (read, rows_secs) = fastest(|| store.file_rows(REPO)).await;
    assert_eq!(read.expect("rows"), rows);
    println!("file_rows {rows_secs:.3} s, licence columns {licence_secs:.3} s");
    assert!(
        rows_secs <= 5.0 * licence_secs + 0.25,
        "file_rows took {rows_secs:.2} s where the licence columns took {licence_secs:.2} s"
    );
}

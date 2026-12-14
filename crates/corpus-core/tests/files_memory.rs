//! Reading the files table must not cost memory by its rows times its largest masked text. Lance 13 gives the one
//! value of a column to every row it decodes, null or not, when a write holds only one: a repo of 26,000 files with a
//! single masked file of 760 KB took more than 10 GiB for one read. A binary of its own: it reads the process's peak.
#![cfg(target_os = "linux")]

use std::future::Future;

use corpus_core::store::{FileRow, Store};

const REPO: &str = "github.com/fixture/large";
const FILES: usize = 2000;
/// One masked file this large; repeated over every row it would be 512 MiB.
const MASKED: usize = 256 * 1024;
const CEILING_MIB: u64 = 160;

fn peak_mib() -> u64 {
    let status = std::fs::read_to_string("/proc/self/status").expect("status");
    let line = status.lines().find(|line| line.starts_with("VmHWM:")).expect("VmHWM");
    line.split_whitespace()
        .nth(1)
        .expect("kB")
        .parse::<u64>()
        .expect("number")
        / 1024
}

/// What `work` gives, and how far the process's peak memory rose while it ran.
async fn grown<T>(work: impl Future<Output = T>) -> (T, u64) {
    std::fs::write("/proc/self/clear_refs", "5").expect("reset the peak");
    let before = peak_mib();
    let out = work.await;
    (out, peak_mib().saturating_sub(before))
}

fn file(i: usize) -> FileRow {
    FileRow {
        repo: REPO.to_owned(),
        commit: "c0ffee".to_owned(),
        path: format!("src/f{i:05}.py"),
        blob_sha: "b".repeat(40),
        masked_text: (i == 7).then(|| "x".repeat(MASKED)),
        licence_class: "P".to_owned(),
        licence_spdx: Some("MIT".to_owned()),
        licence_source: "file".to_owned(),
    }
}

#[tokio::test]
async fn one_masked_file_is_not_multiplied_by_the_repo_when_its_files_are_read() {
    let dir = tempfile::tempdir().expect("tempdir");
    let uri = dir.path().join("index");
    let store = Store::open(uri.to_str().expect("utf-8 path"), 4).await.expect("open");
    let rows: Vec<FileRow> = (0..FILES).map(file).collect();
    store.replace_files(REPO, &rows).await.expect("write");
    drop(rows);

    let (all, mib) = grown(store.file_rows(REPO)).await;
    let all = all.expect("rows");
    assert_eq!(all.len(), FILES);
    assert_eq!(
        all.iter()
            .filter_map(|row| row.masked_text.as_ref())
            .map(String::len)
            .collect::<Vec<_>>(),
        [MASKED]
    );
    assert!(mib < CEILING_MIB, "file_rows took {mib} MiB");
    drop(all);

    // What every read, grep, context and usage call asks for: it must not touch the masked text at all.
    let (licences, mib) = grown(store.file_licences(REPO)).await;
    let licences = licences.expect("licences");
    assert_eq!(licences.len(), FILES);
    let mit = ("P".to_owned(), Some("MIT".to_owned()), "file".to_owned());
    assert_eq!(licences.get("src/f00007.py"), Some(&mit));
    assert!(mib < CEILING_MIB / 4, "file_licences took {mib} MiB");

    let (commit, mib) = grown(store.files_commit(REPO)).await;
    assert_eq!(commit.expect("commit").as_deref(), Some("c0ffee"));
    assert!(mib < CEILING_MIB / 4, "files_commit took {mib} MiB");
    assert_eq!(store.files_commit("github.com/fixture/none").await.expect("none"), None);
    assert!(
        store
            .file_licences("github.com/fixture/none")
            .await
            .expect("none")
            .is_empty()
    );
}

//! The approximate nearest-neighbour index on the chunk vectors: when it is built, that a scope too small to need it is
//! still searched exactly, and that its top 20 stay (almost) what an exhaustive scan returns.

use std::collections::HashSet;

use corpus_core::doc_kind::PLAIN;
use corpus_core::store::{AnnSettings, ChunkRow, Store, StoreError};
use lancedb::index::{IndexStatistics, IndexType};

const DIM: usize = 64;
const CLUSTERS: usize = 48;

/// A small deterministic generator (xorshift64*), so the data and the queries are the same on every run.
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }

    /// Roughly normal: the sum of four uniforms, centred.
    fn gauss(&mut self) -> f32 {
        let unit = |v: u64| (v >> 40) as f32 / (1u64 << 24) as f32;
        let sum: f32 = (0..4).map(|_| unit(self.next())).sum();
        (sum - 2.0) * 1.732
    }
}

fn normalised(mut v: Vec<f32>) -> Vec<f32> {
    let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    v.iter_mut().for_each(|x| *x /= norm);
    v
}

/// Clustered data: every vector is a cluster centre plus noise, as embeddings of code are (not uniform on the sphere).
struct Data {
    centres: Vec<Vec<f32>>,
    rng: Rng,
}

impl Data {
    fn new(seed: u64) -> Self {
        let mut rng = Rng(seed);
        let centres = (0..CLUSTERS)
            .map(|_| normalised((0..DIM).map(|_| rng.gauss()).collect()))
            .collect();
        Self { centres, rng }
    }

    fn vector(&mut self) -> Vec<f32> {
        let centre = (self.rng.next() % CLUSTERS as u64) as usize;
        let noise: Vec<f32> = (0..DIM).map(|_| self.rng.gauss() * 0.12).collect();
        normalised(self.centres[centre].iter().zip(noise).map(|(c, n)| c + n).collect())
    }
}

fn chunk(repo: &str, n: usize, vector: Vec<f32>) -> ChunkRow {
    ChunkRow {
        repo: repo.to_owned(),
        path: format!("src/f{n}.rs"),
        start_line: 1,
        end_line: 5,
        commit: "c0ffee".to_owned(),
        blob_sha: "b10b".to_owned(),
        language: "Rust".to_owned(),
        licence_class: "P".to_owned(),
        licence_spdx: Some("MIT".to_owned()),
        licence_source: "config".to_owned(),
        text: format!("chunk {n}\n"),
        vector,
        terms: format!("chunk{n}"),
        embed_key: format!("key{n}"),
        doc_kind: PLAIN.to_owned(),
    }
}

fn settings(threshold: usize) -> AnnSettings {
    AnnSettings {
        threshold,
        ..AnnSettings::DEFAULT
    }
}

async fn open(dir: &tempfile::TempDir, ann: AnnSettings) -> Store {
    let uri = dir.path().join("index");
    Store::open(uri.to_str().expect("utf-8 path"), DIM)
        .await
        .expect("open")
        .with_ann(ann)
}

async fn vector_index(dir: &tempfile::TempDir) -> Option<IndexStatistics> {
    let uri = dir.path().join("index");
    let db = lancedb::connect(uri.to_str().expect("utf-8 path"))
        .execute()
        .await
        .expect("connect");
    let table = db.open_table("chunks").execute().await.expect("chunks");
    let config = table
        .list_indices()
        .await
        .expect("indices")
        .into_iter()
        .find(|index| index.columns == ["vector"])?;
    table.index_stats(&config.name).await.expect("stats")
}

/// Writes each repository's rows through the normal store write.
async fn fill(store: &Store, data: &mut Data, repo_sizes: &[usize]) {
    for (r, &size) in repo_sizes.iter().enumerate() {
        let repo = format!("github.com/acme/r{r}");
        fill_repo(store, data, &repo, size).await;
    }
}

async fn fill_repo(store: &Store, data: &mut Data, repo: &str, size: usize) {
    let rows: Vec<ChunkRow> = (0..size).map(|n| chunk(repo, n, data.vector())).collect();
    store.replace_repo(repo, &rows).await.expect("replace");
}

/// The mean over `queries` of how many of the exact top `k` the store returned.
async fn mean_overlap(store: &Store, scan: &Store, data: &mut Data, repo: Option<&str>, queries: usize) -> f64 {
    let k = 20;
    let scope = repo.map(|r| vec![r.to_owned()]);
    let mut total = 0.0;
    for _ in 0..queries {
        let query = data.vector();
        let truth: HashSet<_> = scan
            .nearest(&query, k, scope.as_deref(), None)
            .await
            .expect("exact nearest")
            .into_iter()
            .map(|hit| (hit.repo, hit.path))
            .collect();
        assert_eq!(truth.len(), k, "the scan must fill the limit");
        let hits = store.nearest(&query, k, scope.as_deref(), None).await.expect("nearest");
        assert_eq!(hits.len(), k, "the index must still fill the limit");
        let found = hits
            .iter()
            .filter(|h| truth.contains(&(h.repo.clone(), h.path.clone())))
            .count();
        total += found as f64 / k as f64;
    }
    total / queries as f64
}

#[tokio::test]
async fn no_vector_index_is_built_below_the_threshold() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir, settings(1500)).await;
    let mut data = Data::new(7);
    fill(&store, &mut data, &[1499]).await;
    assert!(vector_index(&dir).await.is_none());
}

#[tokio::test]
async fn an_index_is_built_at_the_threshold_and_the_next_write_optimises_it() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir, settings(1500)).await;
    let mut data = Data::new(7);
    fill(&store, &mut data, &[1500]).await;
    let built = vector_index(&dir).await.expect("an index at the threshold");
    assert_eq!(built.index_type, IndexType::IvfPq);
    assert_eq!((built.num_indexed_rows, built.num_unindexed_rows), (1500, 0));
    assert_eq!(built.num_indices, Some(1));

    // A second repo is written: the index takes its rows in without being trained again.
    let rows: Vec<ChunkRow> = (0..400)
        .map(|n| chunk("github.com/acme/second", n, data.vector()))
        .collect();
    store
        .replace_repo("github.com/acme/second", &rows)
        .await
        .expect("replace");
    let optimised = vector_index(&dir).await.expect("still indexed");
    assert_eq!((optimised.num_indexed_rows, optimised.num_unindexed_rows), (1900, 0));
    assert_eq!(optimised.num_indices, Some(2), "the new rows form an index delta");
}

#[tokio::test]
async fn a_scope_below_the_threshold_is_searched_exactly_even_in_an_indexed_table() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(
        &dir,
        AnnSettings {
            threshold: 5000,
            filtered_threshold: 5000,
            nprobes: 1,
            refine_factor: 1,
        },
    )
    .await;
    let mut data = Data::new(11);
    // Three repos of 2,500: 7,500 rows indexed, but one repo is 2,500, under the threshold.
    fill(&store, &mut data, &[2500; 3]).await;
    assert!(vector_index(&dir).await.is_some());
    let scan = open(&dir, settings(usize::MAX)).await;
    let overlap = mean_overlap(&store, &scan, &mut data, Some("github.com/acme/r1"), 20).await;
    assert!(
        (overlap - 1.0).abs() < f64::EPSILON,
        "a small scope is exact, got {overlap}"
    );
}

#[tokio::test]
async fn the_ann_top_20_overlaps_the_exact_top_20_on_200k_clustered_vectors() {
    let dir = tempfile::tempdir().expect("tempdir");
    let store = open(&dir, AnnSettings::DEFAULT).await;
    let mut data = Data::new(2026);
    // Cross the build threshold on the second write. Both repos remain below the default filtered threshold.
    fill(&store, &mut data, &[99_999, 100_001]).await;
    let stats = vector_index(&dir).await.expect("indexed above the threshold");
    assert_eq!((stats.num_indexed_rows, stats.num_unindexed_rows), (200_000, 0));
    let scan = open(&dir, settings(usize::MAX)).await;
    let overlap = mean_overlap(&store, &scan, &mut data, None, 40).await;
    println!("ANN overlap@20={overlap:.4}");
    let repo = Some("github.com/acme/r1");
    // Different centers exercise queries outside the clusters used to train the index.
    let narrow = mean_overlap(&store, &scan, &mut Data::new(2027), repo, 40).await;
    println!("narrow repo exact overlap@20={narrow:.4}");

    let high_refine = open(
        &dir,
        AnnSettings {
            filtered_threshold: 100_000,
            refine_factor: 256,
            ..AnnSettings::DEFAULT
        },
    )
    .await;
    let high_refine_overlap = mean_overlap(&high_refine, &scan, &mut Data::new(2027), repo, 40).await;
    println!("narrow repo forced ANN refine=256 overlap@20={high_refine_overlap:.4}");

    // Unfiltered, the index reads `nprobes` partitions and no more. Given no maximum, Lance reads every partition (24
    // here, 1,010 on the library), which made `nprobes` a no-op there and every search a scan of the whole index.
    let probes = |nprobes| AnnSettings {
        nprobes,
        refine_factor: 10,
        ..AnnSettings::DEFAULT
    };
    let one = mean_overlap(&open(&dir, probes(1)).await, &scan, &mut Data::new(2028), None, 40).await;
    let sixteen = mean_overlap(&open(&dir, probes(16)).await, &scan, &mut Data::new(2028), None, 40).await;
    println!("unfiltered nprobes=1 overlap@20={one:.4} nprobes=16 overlap@20={sixteen:.4}");

    // A new repo crosses the production filtered threshold while excluding the original 200k chunks.
    let broad_repo = "github.com/acme/broad";
    let broad_rows = AnnSettings::DEFAULT.filtered_threshold + 1;
    fill_repo(&store, &mut data, broad_repo, broad_rows).await;
    let updated = vector_index(&dir).await.expect("indexed after append");
    assert_eq!(
        (updated.num_indexed_rows, updated.num_unindexed_rows),
        (200_000 + broad_rows, 0)
    );
    let broad = mean_overlap(&store, &scan, &mut data, Some(broad_repo), 40).await;
    println!("broad repo ANN rows={broad_rows} overlap@20={broad:.4}");

    assert!(overlap >= 0.98, "ANN top 20 vs exact top 20: {overlap}");
    assert!((narrow - 1.0).abs() < f64::EPSILON, "narrow repo is exact: {narrow}");
    assert!(broad >= 0.98, "broad filtered ANN top 20 vs exact top 20: {broad}");
    assert!(one + 0.1 < sixteen, "1 partition {one} against 16 partitions {sixteen}");
}

#[test]
fn settings_come_from_the_environment_and_a_bad_value_is_an_error() {
    let env = |pairs: &'static [(&'static str, &'static str)]| {
        move |name: &str| pairs.iter().find(|(key, _)| *key == name).map(|(_, v)| (*v).to_owned())
    };
    assert_eq!(
        AnnSettings::from_lookup(env(&[])).expect("defaults"),
        AnnSettings::DEFAULT
    );
    let set = AnnSettings::from_lookup(env(&[
        ("ENGINEERING_CORPUS_ANN_THRESHOLD", "250000"),
        ("ENGINEERING_CORPUS_ANN_FILTERED_THRESHOLD", "350000"),
        ("ENGINEERING_CORPUS_ANN_NPROBES", "64"),
        ("ENGINEERING_CORPUS_ANN_REFINE", "8"),
    ]))
    .expect("set");
    assert_eq!(
        set,
        AnnSettings {
            threshold: 250_000,
            filtered_threshold: 350_000,
            nprobes: 64,
            refine_factor: 8
        }
    );
    for (name, value) in [
        ("ENGINEERING_CORPUS_ANN_THRESHOLD", "many"),
        ("ENGINEERING_CORPUS_ANN_THRESHOLD", "100"),
        ("ENGINEERING_CORPUS_ANN_FILTERED_THRESHOLD", "0"),
        ("ENGINEERING_CORPUS_ANN_NPROBES", "0"),
        ("ENGINEERING_CORPUS_ANN_REFINE", "-1"),
    ] {
        let pairs: &'static [(&'static str, &'static str)] = Box::leak(Box::new([(name, value)]));
        match AnnSettings::from_lookup(env(pairs)) {
            Err(StoreError::InvalidSetting { name: bad, .. }) => assert_eq!(bad, name),
            other => panic!("{name}={value} should be refused, got {other:?}"),
        }
    }
}

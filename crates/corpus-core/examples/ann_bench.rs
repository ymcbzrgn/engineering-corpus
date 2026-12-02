//! Measures the vector index on clustered synthetic vectors: build time, peak memory, query latency (p50, p95) and
//! how much of the exact top 20 each setting returns. Run it release-built and under `hq-guard heavy --`:
//!
//! ```text
//! cargo run --release -p corpus-core --example ann_bench -- --rows 1000000 --dim 768 --index pq
//! ```
//!
//! `--index` is `pq` (IVF_PQ, the one the store builds), `pq16` (IVF_PQ with LanceDB's default 16 dimensions per
//! sub-vector) or `hnsw` (IVF_HNSW_SQ). The table is written through `Store`, with no index, and the index is then
//! built here, so every variant sees the same rows. Pass comma-separated repo IDs via `--repo` to measure filtered
//! scopes on the same index. Use `--repo-rows` to vary the size of each repo.

use std::collections::HashSet;
use std::time::Instant;

use arrow_array::{Array, RecordBatch, StringArray};
use corpus_core::doc_kind::PLAIN;
use corpus_core::store::{AnnSettings, ChunkRow, Store};
use futures::TryStreamExt;
use lancedb::index::Index;
use lancedb::index::vector::{IvfHnswSqIndexBuilder, IvfPqIndexBuilder};
use lancedb::query::{ExecutableQuery, QueryBase, Select};
use lancedb::{DistanceType, Table};

const CLUSTERS: usize = 256;

struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
    }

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

struct Data {
    centres: Vec<Vec<f32>>,
    rng: Rng,
    dim: usize,
}

impl Data {
    fn new(seed: u64, dim: usize) -> Self {
        let mut rng = Rng(seed);
        let centres = (0..CLUSTERS)
            .map(|_| normalised((0..dim).map(|_| rng.gauss()).collect()))
            .collect();
        Self { centres, rng, dim }
    }

    fn vector(&mut self) -> Vec<f32> {
        let centre = (self.rng.next() % CLUSTERS as u64) as usize;
        let sigma = 0.96 / (self.dim as f32).sqrt();
        let noise: Vec<f32> = (0..self.dim).map(|_| self.rng.gauss() * sigma).collect();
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

/// Peak resident memory of this process so far, in MB (`VmHWM`).
fn peak_rss_mb() -> u64 {
    std::fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|s| s.lines().find(|l| l.starts_with("VmHWM:")).map(str::to_owned))
        .and_then(|l| l.split_whitespace().nth(1).and_then(|kb| kb.parse::<u64>().ok()))
        .map_or(0, |kb| kb / 1024)
}

fn percentile(sorted: &[f64], p: f64) -> f64 {
    sorted[(((sorted.len() - 1) as f64) * p).round() as usize]
}

fn arg(name: &str, default: &str) -> String {
    let args: Vec<String> = std::env::args().collect();
    args.iter()
        .position(|a| a == name)
        .and_then(|i| args.get(i + 1).cloned())
        .unwrap_or_else(|| default.to_owned())
}

async fn keys(batches: impl futures::Stream<Item = Result<RecordBatch, lancedb::Error>>) -> Vec<String> {
    let batches: Vec<RecordBatch> = batches.try_collect().await.expect("results");
    let mut out = Vec::new();
    for batch in batches {
        let repo = batch
            .column_by_name("repo")
            .and_then(|c| c.as_any().downcast_ref::<StringArray>().cloned())
            .expect("repo");
        let path = batch
            .column_by_name("path")
            .and_then(|c| c.as_any().downcast_ref::<StringArray>().cloned())
            .expect("path");
        out.extend((0..batch.num_rows()).map(|i| format!("{}#{}", repo.value(i), path.value(i))));
    }
    out
}

#[tokio::main]
async fn main() {
    let rows: usize = arg("--rows", "200000").parse().expect("--rows");
    let dim: usize = arg("--dim", "768").parse().expect("--dim");
    let kind = arg("--index", "pq");
    let queries: usize = arg("--queries", "30").parse().expect("--queries");
    let limit: usize = arg("--limit", "20").parse().expect("--limit");
    let repo_rows: usize = arg("--repo-rows", "50000").parse().expect("--repo-rows");
    assert!(queries > 0, "--queries must be positive");
    assert!(repo_rows > 0, "--repo-rows must be positive");
    assert!(limit >= 20, "--limit must be at least 20 for overlap@20");
    assert!(
        dim > 0 && dim.is_multiple_of(8),
        "--dim must be a positive multiple of 8"
    );
    let repos = arg("--repo", "");
    let dir = tempfile::Builder::new()
        .prefix("hq-gaye_rust-ann-bench-")
        .tempdir()
        .expect("bench temp directory");
    let uri = dir.path().join("index");
    let uri = uri.to_str().expect("utf-8 path");
    // No index while writing: the threshold is out of reach.
    let store = Store::open(uri, dim).await.expect("open").with_ann(AnnSettings {
        threshold: usize::MAX,
        ..AnnSettings::DEFAULT
    });

    let mut data = Data::new(2026, dim);
    let start = Instant::now();
    for r in 0..rows.div_ceil(repo_rows) {
        let repo = format!("github.com/acme/r{r}");
        let n = repo_rows.min(rows - r * repo_rows);
        let batch: Vec<ChunkRow> = (0..n).map(|i| chunk(&repo, i, data.vector())).collect();
        store.replace_repo(&repo, &batch).await.expect("replace");
    }
    println!(
        "rows={rows} dim={dim} write={:.1}s peak_rss={}MB",
        start.elapsed().as_secs_f64(),
        peak_rss_mb()
    );

    let db = lancedb::connect(uri).execute().await.expect("connect");
    let table = db.open_table("chunks").execute().await.expect("table");
    let builder = IvfPqIndexBuilder::default().distance_type(DistanceType::Cosine);
    let index = match kind.as_str() {
        "pq" => Index::IvfPq(builder.num_sub_vectors(dim as u32 / 8)),
        "pq16" => Index::IvfPq(builder),
        "hnsw" => Index::IvfHnswSq(
            IvfHnswSqIndexBuilder::default()
                .distance_type(DistanceType::Cosine)
                .target_partition_size(8_192),
        ),
        other => panic!("--index pq | pq16 | hnsw, not {other}"),
    };
    let start = Instant::now();
    table.create_index(&["vector"], index).execute().await.expect("index");
    println!(
        "index={kind} build={:.1}s peak_rss={}MB",
        start.elapsed().as_secs_f64(),
        peak_rss_mb()
    );

    // Queries are fresh draws from the same distribution, as real queries land near the corpus.
    let probes: Vec<Vec<f32>> = (0..queries).map(|_| data.vector()).collect();
    for repo in std::iter::once("").chain(repos.split(',').filter(|repo| !repo.is_empty())) {
        measure_queries(&table, &probes, repo, &kind, limit).await;
    }
    println!("peak_rss={}MB", peak_rss_mb());
}

async fn measure_queries(table: &Table, probes: &[Vec<f32>], repo: &str, kind: &str, limit: usize) {
    let queries = probes.len();
    let filter = (!repo.is_empty()).then(|| format!("repo = '{}'", repo.replace('\'', "''")));
    if let Some(filter) = &filter {
        let mut timings = Vec::with_capacity(queries);
        let mut scoped_rows = 0;
        for _ in 0..queries {
            let start = Instant::now();
            scoped_rows = table.count_rows(Some(filter.clone())).await.expect("scope count");
            timings.push(start.elapsed().as_secs_f64() * 1_000.0);
        }
        timings.sort_by(f64::total_cmp);
        println!(
            "scope-count repo={repo:?} rows={scoped_rows} p50={:.1}ms p95={:.1}ms",
            percentile(&timings, 0.5),
            percentile(&timings, 0.95)
        );
    }
    let mut truth: Vec<HashSet<String>> = Vec::new();
    let mut flat_ms = Vec::new();
    for q in probes {
        let start = Instant::now();
        let mut query = table
            .query()
            .nearest_to(q.as_slice())
            .expect("query")
            .distance_type(DistanceType::Cosine)
            .bypass_vector_index();
        if let Some(filter) = &filter {
            query = query.only_if(filter.clone());
        }
        let stream = query
            .select(Select::columns(&["repo", "path"]))
            .limit(limit)
            .execute()
            .await
            .expect("flat");
        let found = keys(stream).await;
        flat_ms.push(start.elapsed().as_secs_f64() * 1000.0);
        assert_eq!(found.len(), limit, "the exact search must fill the limit");
        truth.push(found.into_iter().take(20).collect());
    }
    flat_ms.sort_by(f64::total_cmp);
    println!(
        "flat repo={repo:?} limit={limit} p50={:.1}ms p95={:.1}ms ({queries} queries)",
        percentile(&flat_ms, 0.5),
        percentile(&flat_ms, 0.95)
    );

    let sweeps: &[(usize, u32)] = &[
        (20, 10),
        (40, 20),
        (64, 20),
        (100, 30),
        (128, 50),
        (128, 100),
        (256, 100),
        (128, 256),
    ];
    for &(nprobes, refine) in sweeps {
        let mut ms = Vec::new();
        let mut overlap = 0.0;
        for (q, exact) in probes.iter().zip(&truth) {
            let start = Instant::now();
            let mut query = table
                .query()
                .nearest_to(q.as_slice())
                .expect("query")
                .distance_type(DistanceType::Cosine)
                .maximum_nprobes(None)
                .expect("max")
                .minimum_nprobes(nprobes)
                .expect("min")
                .refine_factor(refine);
            if kind == "hnsw" {
                query = query.ef(limit * refine as usize);
            }
            if let Some(filter) = &filter {
                query = query.only_if(filter.clone());
            }
            let stream = query
                .select(Select::columns(&["repo", "path"]))
                .limit(limit)
                .execute()
                .await
                .expect("ann");
            let found = keys(stream).await;
            ms.push(start.elapsed().as_secs_f64() * 1000.0);
            overlap += found.iter().take(20).filter(|k| exact.contains(*k)).count() as f64 / 20.0;
        }
        ms.sort_by(f64::total_cmp);
        println!(
            "ann nprobes={nprobes:<3} refine={refine:<2} p50={:.1}ms p95={:.1}ms overlap@20={:.3} ({} scored)",
            percentile(&ms, 0.5),
            percentile(&ms, 0.95),
            overlap / queries as f64,
            queries
        );
    }
}

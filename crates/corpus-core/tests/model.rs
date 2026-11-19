//! Opt-in checks with the real model: `cargo test -p corpus-core --test model -- --ignored`.
//! The engine loads ONNX Runtime at run time, and a Rust-only run does not import the Python package that finds
//! it, so point `ORT_DYLIB_PATH` at the onnxruntime wheel's library first:
//! `export ORT_DYLIB_PATH=$(uv run --no-sync python -c 'from engineering_corpus import _onnxruntime; print(_onnxruntime.library())')`.
//! The first run downloads granite-embedding-english-r2 (about 600 MB) into `data/models`.

use std::path::{Path, PathBuf};

use corpus_core::embed::{EMBED_DIM, Embedder, MAX_TOKENS, TextEmbedder};
use corpus_core::rerank::{Reranker, TextReranker};

fn cache_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../data/models")
}

fn cosine(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(x, y)| x * y).sum()
}

#[test]
#[ignore = "downloads the 600 MB model on the first run"]
fn granite_embeds_ranks_batches_and_counts_tokens() {
    let mut embedder = Embedder::granite(cache_dir()).expect("load model");
    // The profile pins the revision, so another export never reuses these vectors.
    let profile = embedder.profile().to_owned();
    assert!(
        profile.starts_with("Teradata/granite-embedding-english-r2@cb87d70"),
        "{profile}"
    );
    assert!(profile.ends_with("max 1024 tokens, pipeline 1"), "{profile}");

    let query = embedder.embed_query("verify an HMAC signature").expect("query");
    assert_eq!(query.len(), EMBED_DIM);
    // The first values from the same export through Python's onnxruntime and tokenizers, which match IBM's PyTorch
    // model (`bakeoff/onnx_parity.py`).
    for (ours, theirs) in query.iter().zip([0.03812, 0.01508, 0.02295, 0.02975]) {
        assert!((ours - theirs).abs() < 1e-4, "{ours} against {theirs}");
    }
    let norm = query.iter().map(|x| x * x).sum::<f32>().sqrt();
    assert!(
        (norm - 1.0).abs() < 1e-3,
        "vectors come back normalised, got norm {norm}"
    );
    assert_eq!(
        query,
        embedder.embed_query("verify an HMAC signature").expect("again"),
        "same input, same vector"
    );

    let docs = [
        "def verify(signature, key, message):\n    return hmac.compare_digest(sign(key, message), signature)\n"
            .to_owned(),
        ".button {\n  color: red;\n  margin: 0 auto;\n}\n".to_owned(),
    ];
    let vectors = embedder.embed_documents(&docs).expect("documents");
    assert!(
        cosine(&query, &vectors[0]) > cosine(&query, &vectors[1]),
        "relevant code scores higher"
    );

    // 19 texts of mixed lengths run as batches of 8, 8 and 3, sorted by length; every vector must still belong
    // to its own text, in input order.
    let topics = [
        "parse a JSON config file",
        "retry an HTTP request with backoff",
        "walk a directory tree",
        "sign a cookie with HMAC",
        "resize an image",
    ];
    let many: Vec<String> = (0..19)
        .map(|i| {
            format!(
                "// {}: step {i}\n{}",
                topics[i % topics.len()],
                "x += 1;\n".repeat(i * 7 % 13)
            )
        })
        .collect();
    let batched = embedder.embed_documents(&many).expect("batched");
    assert_eq!(batched.len(), many.len());
    for (text, vector) in many.iter().zip(&batched) {
        let alone = embedder.embed_documents(std::slice::from_ref(text)).expect("alone");
        assert!(
            cosine(vector, &alone[0]) > 0.9999,
            "batching changed the vector for {text:?}"
        );
    }

    // Inputs over the budget are cut at MAX_TOKENS, so text past the cut cannot change the vector.
    let long = "word ".repeat(3000);
    assert!(
        embedder.count_tokens(&long).expect("count") > MAX_TOKENS,
        "the counter must not truncate"
    );
    let cut = embedder
        .embed_documents(&[long.clone(), format!("{long}fn unrelated() {{}}\n")])
        .expect("long inputs");
    assert!(
        cosine(&cut[0], &cut[1]) > 0.99999,
        "the model must see only the first {MAX_TOKENS} tokens"
    );
}

#[test]
#[ignore = "downloads the 150 MB model on the first run"]
fn the_reranker_scores_as_python_does_and_cuts_long_texts() {
    let mut reranker = Reranker::gte(cache_dir()).expect("load model");
    let query = "verify an HMAC signature";
    let docs = [
        "def verify(signature, key, message):\n    return hmac.compare_digest(sign(key, message), signature)\n"
            .to_owned(),
        ".button {\n  color: red;\n  margin: 0 auto;\n}\n".to_owned(),
    ];
    // Against the same export through Python's onnxruntime.
    let scores = reranker.score(query, &docs).expect("scores");
    for (ours, theirs) in scores.iter().zip([0.94859_f32, 0.85362]) {
        assert!((ours - theirs).abs() < 1e-4, "{ours} against {theirs}");
    }
    // Text past 512 tokens cannot change a score: the model must never see it, nor the file's 8,000-token padding.
    let long = "word ".repeat(3000);
    let cut = reranker
        .score(query, &[long.clone(), format!("{long}fn unrelated() {{}}\n")])
        .expect("long texts");
    assert!((cut[0] - cut[1]).abs() < 1e-6, "{cut:?}");
}

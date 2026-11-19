# Where LICENSING.md's claims live in the code

Cites read 2026-11-13. Each is a path and the line of the code it describes, found by anchor in the tree at that time. Line numbers move; the names beside them do not.

## The tool
- MIT: `LICENSE:1`, `pyproject.toml:10`, `Cargo.toml:10`
- the models are Apache-2.0, downloaded on first use: `crates/corpus-core/src/embed.rs:3`, `crates/corpus-core/src/rerank.rs:2`, `crates/corpus-core/src/embed.rs:236`, `crates/corpus-core/src/embed.rs:31`, `crates/corpus-core/src/embed.rs:32`, `crates/corpus-core/src/rerank.rs:17`, `crates/corpus-core/src/rerank.rs:18`
- ONNX Runtime from the wheel: `pyproject.toml:50`, `crates/corpus-core/Cargo.toml:33`
- Betterleaks is a separate program: `crates/corpus-core/src/secrets.rs:90`, `Dockerfile:13`
- dependency lists: `Cargo.lock:5`, `uv.lock:15`
- the gate: permissive lists only, a package with no licence fails, the Rust graph for all targets without dev crates: `deny.toml:8`, `deny.toml:10`, `pyproject.toml:105`, `.github/workflows/ci.yml:94`
- the two MPL-2.0 crates are named one by one; a third fails: `deny.toml:34`, `deny.toml:35`, `deny.toml:36`
- the notices file: what it holds, where it travels, CI keeps it current, the bundle carries LICENSE: `packaging/notices/generate.py:1`, `pyproject.toml:11`, `.github/workflows/ci.yml:129`, `.github/workflows/release.yml:189`, `packaging/mcpb/build.py:47`

## The code you index
- every chunk is stored whatever its license; clones live in repos/: `crates/corpus-core/src/store.rs:66`, `src/lib.rs:597`

## License classes
- the six classes and the allowlist: `crates/corpus-core/src/licence.rs:325`, `crates/corpus-core/src/licence.rs:354`, `python/engineering_corpus/licence.py:18`
- the verdict sentences and the notice: `python/engineering_corpus/server.py:156`, `python/engineering_corpus/server.py:46`
- a later class is location only until reviewed: `python/engineering_corpus/licence.py:19`

## How a file gets its class
- the order: override, tag, nearest license file, declared, nothing: `crates/corpus-core/src/index.rs:303`, `crates/corpus-core/src/licence.rs:157`, `crates/corpus-core/src/licence.rs:516`, `crates/corpus-core/src/licence.rs:19`, `crates/corpus-core/src/licence.rs:254`
- override: nearest wins; unmatched override warns: `crates/corpus-core/src/licence.rs:155`, `crates/corpus-core/src/index.rs:460`, `python/engineering_corpus/cli.py:527`
- a license file that cannot be placed makes its folder location only; only the root falls back: `crates/corpus-core/src/licence.rs:252`, `crates/corpus-core/src/licence.rs:277`, `crates/corpus-core/src/index.rs:316`
- reading a license file: an expression line, the match covering most, score 0.8: `crates/corpus-core/src/licence.rs:91`, `crates/corpus-core/src/licence.rs:14`, `crates/corpus-core/src/licence.rs:113`
- restricting words give R; permitting sentences are removed; Commons Clause for copyleft: `crates/corpus-core/src/licence.rs:34`, `crates/corpus-core/src/licence.rs:58`, `crates/corpus-core/src/licence.rs:143`
- branding words give B: `crates/corpus-core/src/licence.rs:29`, `crates/corpus-core/src/licence.rs:27`
- OR lowest, AND highest, WITH on a reviewed list, unknown identifiers U, 120 bytes: `crates/corpus-core/src/licence.rs:427`, `crates/corpus-core/src/licence.rs:403`, `crates/corpus-core/src/licence.rs:466`, `crates/corpus-core/src/licence.rs:477`, `crates/corpus-core/src/licence.rs:21`

## What a verdict does not tell you
- the matcher was measured on a golden set; its misses serve location only: `crates/corpus-core/tests/licence_golden.rs:1`, `crates/corpus-core/tests/licence_golden.rs:13`
- an SPDX tag in a file's first lines decides it: `crates/corpus-core/src/licence.rs:19`, `crates/corpus-core/src/licence.rs:516`

## Taking a repo out
- corpus remove: `python/engineering_corpus/cli.py:170`, `python/engineering_corpus/cli.py:171`
- the contact address: `SECURITY.md:6`

The negative claim (the engine reads no AI or text-and-data-mining reservation) was checked by `grep -rIEil 'tdm|ai\.txt|reservation'` over `python`, `src` and `crates` (tests and bench excluded): no hit, and the same search with `NO_MATCH_BELOW` added finds `embed.rs`, so the search works.
The removal form's wording (every request handled within 72 hours; the repo's chunks and its checkout deleted) is from the site's request page.
The model licences: the Hugging Face API, read 2026-11-12, lists `license: apache-2.0` for `Teradata/granite-embedding-english-r2` (revision cb87d70caafcbb4b13471cee19238c50d2548a7f, the `MODEL_REVISION` of `embed.rs`), `ibm-granite/granite-embedding-english-r2` and `Alibaba-NLP/gte-reranker-modernbert-base` (revision f7481e6055501a30fb19d090657df9ec1f79ab2c, the `MODEL_REVISION` of `rerank.rs`).

File sha256 prefixes when the cites were read: .github/workflows/ci.yml 03abba029e, .github/workflows/release.yml 2403dbef06, Cargo.lock 6f87e3a3d8, Cargo.toml a9ea40c282, Dockerfile 0d3462916c, LICENSE f09888c750, SECURITY.md a23d09e46c, crates/corpus-core/Cargo.toml 3519b670dc, crates/corpus-core/src/embed.rs 15e261ae97, crates/corpus-core/src/index.rs ccfc8aa684, crates/corpus-core/src/licence.rs 784eb4e77a, crates/corpus-core/src/rerank.rs a9354c772b, crates/corpus-core/src/secrets.rs 7f520e5a17, crates/corpus-core/src/store.rs a875f1e18f, crates/corpus-core/tests/licence_golden.rs 7c508c0e2c, deny.toml dcf61fa4be, packaging/mcpb/build.py b5dfae4978, packaging/notices/generate.py 44a7d12fb2, pyproject.toml 5f065b055f, python/engineering_corpus/cli.py ee37584855, python/engineering_corpus/licence.py 3676ef66bc, python/engineering_corpus/server.py 2c0d3f696a, src/lib.rs 0dcc5825f0, uv.lock d1da14c225.

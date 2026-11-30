# Where ARCHITECTURE.md's claims live in the code

Cites read 2026-11-13. Each is a path and the line of the code it describes, found by anchor in the tree at that time. Line numbers move; the names beside them do not.

## The shape of the engine
- only the commands that index or remove repos write the index and the registry: `crates/corpus-core/src/store.rs:1`, `python/engineering_corpus/registry.py:1`
- three layers: the core, the bindings, the Python package: `crates/corpus-core/src/lib.rs:1`, `src/lib.rs:5`, `python/engineering_corpus/cli.py:143`

## Repository layout
- the workspace root is also the bindings crate: `Cargo.toml:13`
- the benchmark harness: `python/engineering_corpus/bench/__init__.py:1`
- the agent evals: `evals/README.md:1`
- the bake-off is its own uv project: `bakeoff/pyproject.toml:2`
- the Rust integration tests: `crates/corpus-core/tests/index.rs:7`, `crates/corpus-core/tests/format.rs:3`

## Indexing, step by step
- 1 intake: parse, validate, drop repos the slice file marks private and excluded owners, class the declared license with the core's function: `python/engineering_corpus/intake.py:279`, `python/engineering_corpus/intake.py:192`, `python/engineering_corpus/intake.py:307`, `python/engineering_corpus/intake.py:312`, `python/engineering_corpus/intake.py:41`
- 1 a repo GitHub reports as private is skipped before the clone and removed from the index; it needs a token that can read the repo: `python/engineering_corpus/cli.py:477`, `python/engineering_corpus/cli.py:483`, `python/engineering_corpus/github.py:81`
- 2 clone: no shell, no credentials, prompts off, shallow bare clone under .partial, update, pin, validators, URL after --: `crates/corpus-core/src/git.rs:1-4`, `crates/corpus-core/src/git.rs:226`, `crates/corpus-core/src/git.rs:61`, `crates/corpus-core/src/git.rs:79`, `crates/corpus-core/src/git.rs:101`, `crates/corpus-core/src/git.rs:116`, `crates/corpus-core/src/git.rs:185`, `crates/corpus-core/src/git.rs:195`
- 3 walk: gitoxide over the commit's tree, skip reasons, the two size caps and the test-folder rule, excluded directories and suffixes: `crates/corpus-core/src/walk.rs:14`, `crates/corpus-core/src/walk.rs:20`, `crates/corpus-core/src/walk.rs:353`, `crates/corpus-core/src/walk.rs:371`, `crates/corpus-core/src/walk.rs:25`, `crates/corpus-core/src/walk.rs:30`, `crates/corpus-core/src/walk.rs:387`, `crates/corpus-core/src/walk.rs:440`, `crates/corpus-core/src/walk.rs:478`, `crates/corpus-core/src/walk.rs:41`, `crates/corpus-core/src/walk.rs:79`, `crates/corpus-core/src/walk.rs:189-211`, `crates/corpus-core/src/walk.rs:278`
- 4 licenses: the tree's license files are read once by blob id, including skipped folders, before each file's verdict: `crates/corpus-core/src/index.rs:232`, `crates/corpus-core/src/index.rs:248`, `crates/corpus-core/src/index.rs:303`
- 5 secret scan before chunking: files and the skipped files read could serve, temp folder, no network, repo config cannot act, markers: `crates/corpus-core/src/index.rs:249`, `crates/corpus-core/src/secrets.rs:1-9`, `crates/corpus-core/src/secrets.rs:78`, `crates/corpus-core/src/secrets.rs:89`, `crates/corpus-core/src/secrets.rs:203`, `crates/corpus-core/src/secrets.rs:80`, `crates/corpus-core/src/secrets.rs:273`, `python/engineering_corpus/cli.py:44`
- 6 chunk: 60-line windows every 50, split by token budget, lossless: `crates/corpus-core/src/chunk.rs:7`, `crates/corpus-core/src/chunk.rs:9`, `crates/corpus-core/src/chunk.rs:32`, `crates/corpus-core/src/chunk.rs:1-2`
- 7 embed: header owner/name, path, language; granite r2 ONNX on the CPU; ONNX Runtime loaded at run time; vectors reused by key: `crates/corpus-core/src/index.rs:957`, `crates/corpus-core/src/chunk.rs:115`, `crates/corpus-core/src/embed.rs:3-7`, `crates/corpus-core/src/embed.rs:325`, `crates/corpus-core/src/embed.rs:177`, `crates/corpus-core/src/index.rs:365`, `crates/corpus-core/src/index.rs:947`
- 8 store: one chunks table per index, replaced per repo, with symbols, dependencies, not-parsed receipts and files tables: `crates/corpus-core/src/store.rs:21`, `crates/corpus-core/src/store.rs:23`, `crates/corpus-core/src/store.rs:30`, `crates/corpus-core/src/store.rs:264`, `crates/corpus-core/src/store.rs:297`
- 9 registry: repos table, scan state, trust labels, one request per repo, budget spent skips the rest, failed lookup keeps the last value: `python/engineering_corpus/registry.py:29`, `python/engineering_corpus/cli.py:475`, `python/engineering_corpus/cli.py:515`, `python/engineering_corpus/github.py:144`
- a failed repo does not stop the run: `python/engineering_corpus/cli.py:505`

## What else indexing computes
- symbols: 16 languages, tags queries, references inferred: `crates/corpus-core/src/symbols.rs:65`, `crates/corpus-core/src/symbols.rs:5`
- dependencies: formats, nothing in the repository runs, not-parsed receipt: `crates/corpus-core/src/deps.rs:1-8`
- usage: error paths for Python, JavaScript and TypeScript, Rust and Go: `crates/corpus-core/src/usage.rs:83`, `crates/corpus-core/src/usage.rs:531`

## The format stamp
- the stamp, the three outcomes, the bump rule: `crates/corpus-core/src/format.rs:1-7`, `crates/corpus-core/src/format.rs:20`, `crates/corpus-core/src/format.rs:226`, `crates/corpus-core/src/format.rs:281`

## Searching, step by step
- 1 validate: bounds, canonical id, the uses filter: `python/engineering_corpus/server.py:1534`, `python/engineering_corpus/server.py:131`, `python/engineering_corpus/server.py:494`, `python/engineering_corpus/server.py:1594`
- 2 retrieve: embed the query, two lists of up to 400, BM25 on terms: `crates/corpus-core/src/index.rs:976`, `crates/corpus-core/src/index.rs:1093`, `crates/corpus-core/src/fusion.rs:10`, `crates/corpus-core/src/terms.rs:18`, `crates/corpus-core/src/terms.rs:140`
- 3 fuse: min-max per list, weights 0.5 and 0.5, ranks and similarity kept: `crates/corpus-core/src/fusion.rs:12`, `crates/corpus-core/src/fusion.rs:79`
- 4 deep: top 20 of each list, cross-encoder pair by pair, dense weight 0.6, about 1.4 GB, loaded on first use: `crates/corpus-core/src/fusion.rs:16`, `crates/corpus-core/src/fusion.rs:19`, `crates/corpus-core/src/fusion.rs:46`, `crates/corpus-core/src/rerank.rs:1-5`, `crates/corpus-core/src/rerank.rs:5`, `src/lib.rs:469`
- 5 collapse to files: best chunk plus 0.2 times the second; the eval uses the same function: `python/engineering_corpus/evaluate.py:16`, `python/engineering_corpus/evaluate.py:91`, `python/engineering_corpus/server.py:1628`, `python/engineering_corpus/server.py:39`
- 6 status: best cosine below the index's line gives no_strong_match; the line is 0.8298 moved by the median of ten probes, within -0.05 and +0.08: `crates/corpus-core/src/embed.rs:30`, `crates/corpus-core/src/abstain.rs:22`, `crates/corpus-core/src/abstain.rs:37`, `crates/corpus-core/src/abstain.rs:39`, `crates/corpus-core/src/abstain.rs:41`, `crates/corpus-core/src/abstain.rs:43`, `crates/corpus-core/src/abstain.rs:47`, `src/lib.rs:425`, `src/lib.rs:440`, `CHANGELOG.md:79`, `python/engineering_corpus/server.py:1637`
- compare and explore: no_strong_match and no approaches when the best repo is below the line; a repo joins from the fixed floor, or the line when lower: `python/engineering_corpus/server.py:1508`, `python/engineering_corpus/server.py:1509`, `python/engineering_corpus/server.py:1511`, `python/engineering_corpus/server.py:2684`, `src/lib.rs:983`
- 7 serving policy: snippet only for P, B, W, C; markers; 4,000 characters; permalink pinned: `python/engineering_corpus/server.py:1239`, `python/engineering_corpus/server.py:1258`, `python/engineering_corpus/server.py:101`, `python/engineering_corpus/invisible.py:12`
- read and grep: git blobs at the indexed commit, only scanned text, ripgrep's regex engine, pattern size limit: `crates/corpus-core/src/read.rs:85`, `crates/corpus-core/src/read.rs:18`, `crates/corpus-core/src/grep.rs:1`, `crates/corpus-core/src/grep.rs:18`, `crates/corpus-core/src/index.rs:491`, `crates/corpus-core/src/index.rs:525`

## Grouping repos by approach
- average linkage, TF-IDF names, MMR picks five, explore keeps groups with two independent repos, forks count under the source's owner: `crates/corpus-core/src/compare.rs:1-5`, `crates/corpus-core/src/compare.rs:18`, `crates/corpus-core/src/compare.rs:20`, `crates/corpus-core/src/compare.rs:190`

## The Python layer
- the ten commands: `python/engineering_corpus/cli.py:147`, `python/engineering_corpus/cli.py:253`
- a repo marked private cannot enter the registry (a column check on the registry's own `private` flag): `python/engineering_corpus/registry.py:39`
- redirects only inside api.github.com: `python/engineering_corpus/github.py:9`, `python/engineering_corpus/github.py:84`
- licence.py: the six classes and the allowlist: `python/engineering_corpus/licence.py:9`, `python/engineering_corpus/licence.py:18`
- roles.py: file kinds and agent-instruction files: `python/engineering_corpus/roles.py:22`, `python/engineering_corpus/roles.py:73`
- invisible.py is kept apart so the hooks avoid the MCP stack: `python/engineering_corpus/invisible.py:1`
- the tools list and the registered tools (12) with read-only annotations: `python/engineering_corpus/server.py:1534`, `python/engineering_corpus/server.py:2424`, `python/engineering_corpus/server.py:1531`
- build_server takes the engine's operations as functions; engine_server wires them to an Engine: `python/engineering_corpus/server.py:1408`, `python/engineering_corpus/server.py:2654`
- a prompt per agent and the instructions: `python/engineering_corpus/server.py:1434`, `python/engineering_corpus/server.py:49`
- HTTP: the second server at /chatgpt, host and origin checks, body limit, no authentication: `python/engineering_corpus/server.py:2489`, `python/engineering_corpus/server.py:2648`, `python/engineering_corpus/server.py:2570`, `python/engineering_corpus/server.py:2603`, `python/engineering_corpus/server.py:146`, `README.md:172`
- the notice, the agent-file modes and the bounds: `python/engineering_corpus/server.py:46`, `python/engineering_corpus/server.py:148`, `python/engineering_corpus/server.py:139`
- hooks: run and main, the budget, ready check, the state folder, the write hook off by default: `python/engineering_corpus/hooks.py:170`, `python/engineering_corpus/hooks.py:223`, `python/engineering_corpus/hooks.py:40`, `python/engineering_corpus/hooks.py:285`, `python/engineering_corpus/hooks.py:290`, `python/engineering_corpus/hooks.py:178`
- the pack: one source, render, check: `python/engineering_corpus/pack/__init__.py:1`, `python/engineering_corpus/pack/__init__.py:220`, `python/engineering_corpus/pack/__init__.py:288`

## The bindings
- Engine owns the store, embedder and reranker; opening checks the stamp and loads no model; models load lazily; GIL released; one runtime; error mapping: `src/lib.rs:409`, `src/lib.rs:457`, `src/lib.rs:470`, `src/lib.rs:30`, `src/lib.rs:560`, `src/lib.rs:555`, `src/lib.rs:506`, `src/lib.rs:497`

## Rules and where they are enforced
- allows_snippet at the sites that return text: `python/engineering_corpus/licence.py:18`, `python/engineering_corpus/server.py:1258`, `python/engineering_corpus/server.py:1908`
- scan before chunking; read and grep serve scanned text only: `crates/corpus-core/src/index.rs:249`, `crates/corpus-core/src/index.rs:488`
- nothing in a repo runs: `crates/corpus-core/src/deps.rs:3`
- values cannot reach git as options: `crates/corpus-core/src/git.rs:195`, `crates/corpus-core/src/git.rs:71`
- the license expression limit of 120 bytes: `crates/corpus-core/src/licence.rs:21`
- network: GitHub, Hugging Face, git: `python/engineering_corpus/github.py:27`, `crates/corpus-core/src/embed.rs:237`, `crates/corpus-core/src/git.rs:61`, `python/engineering_corpus/cli.py:228`

## Tests and gates
- CI steps: format, clippy, Rust tests, Python tests, eval gate, secrets: `.github/workflows/ci.yml:51`, `.github/workflows/ci.yml:53`, `.github/workflows/ci.yml:56`, `.github/workflows/ci.yml:60`, `.github/workflows/ci.yml:75`, `.github/workflows/ci.yml:87`
- the gate compares recall@20 and ndcg@10 with a tolerance: `python/engineering_corpus/cli.py:803`, `python/engineering_corpus/cli.py:838`
- pre-commit: gitleaks, rustfmt, ruff: `.pre-commit-config.yaml:6`, `.pre-commit-config.yaml:9`, `.pre-commit-config.yaml:18`
- opt-in tests: `crates/corpus-core/tests/model.rs:21`, `crates/corpus-core/tests/licence_golden.rs:110`, `crates/corpus-core/tests/network.rs:15`
- the licence gate: cargo-deny over the Rust graph, pip-licenses over the Linux runtime packages, the CI job: `deny.toml:10`, `pyproject.toml:105`, `.github/workflows/ci.yml:94`
- generated files are checked by tests: `python/engineering_corpus/tools_schema.py:4`, `python/engineering_corpus/pack/__init__.py:8`

## Packaging and release
- maturin builds the extension into engineering_corpus._core: `pyproject.toml:3`, `pyproject.toml:87`
- the release workflow: wheels, smoke tests, publish on a tag: `.github/workflows/release.yml:1`, `.github/workflows/release.yml:16`
- ONNX Runtime from the wheel, loaded at run time: `crates/corpus-core/Cargo.toml:33`, `pyproject.toml:50`
- Betterleaks: pinned in Docker, on the path otherwise: `Dockerfile:13`, `crates/corpus-core/src/secrets.rs:90`
- npm wrapper: `npm/bin/engineering-corpus.js:12`
- third-party notices: generated, listed in license-files, checked current in CI, carried in the wheel and the image; the bundle carries LICENSE: `packaging/notices/generate.py:1`, `pyproject.toml:11`, `.github/workflows/ci.yml:129`, `.github/workflows/release.yml:160`, `.github/workflows/release.yml:189`, `packaging/mcpb/build.py:47`

## Changing things
- tools: record a call, regenerate docs/tools.json: `python/engineering_corpus/tools_schema.py:13`, `python/engineering_corpus/tools_schema.py:10`
- licenses: KNOWN and the evals pattern test: `crates/corpus-core/src/licence.rs:354`, `evals/README.md:17`
- skip rules: as_str: `crates/corpus-core/src/walk.rs:216`, `crates/corpus-core/tests/git_walk.rs:125`
- embedding and index versions: `crates/corpus-core/src/embed.rs:48`, `crates/corpus-core/src/format.rs:6`, `CHANGELOG.md:14`
- ranking changes and the baseline: `eval/ci_baseline.json:5`, `.github/workflows/ci.yml:79`

File sha256 prefixes when the cites were read: .github/workflows/ci.yml 03abba029e, .github/workflows/release.yml 2403dbef06, .pre-commit-config.yaml 05b72993ac, CHANGELOG.md 520ecf8cef, Cargo.toml a9ea40c282, Dockerfile 0d3462916c, README.md d9d0c471ba, bakeoff/pyproject.toml 029a62baf2, crates/corpus-core/Cargo.toml 3519b670dc, crates/corpus-core/src/abstain.rs c829d71946, crates/corpus-core/src/chunk.rs b3a43401a4, crates/corpus-core/src/compare.rs 9006d3a576, crates/corpus-core/src/deps.rs a692d97963, crates/corpus-core/src/embed.rs 15e261ae97, crates/corpus-core/src/format.rs 0ab5fd6814, crates/corpus-core/src/fusion.rs c222a34d4e, crates/corpus-core/src/git.rs 12bcfa2af4, crates/corpus-core/src/grep.rs f3b8e7a092, crates/corpus-core/src/index.rs ccfc8aa684, crates/corpus-core/src/lib.rs e775f2c4c3, crates/corpus-core/src/licence.rs 784eb4e77a, crates/corpus-core/src/read.rs bda3cac360, crates/corpus-core/src/rerank.rs a9354c772b, crates/corpus-core/src/secrets.rs 7f520e5a17, crates/corpus-core/src/store.rs a875f1e18f, crates/corpus-core/src/symbols.rs 906bd1a5c2, crates/corpus-core/src/terms.rs 24c510e5fb, crates/corpus-core/src/usage.rs bd202f6b23, crates/corpus-core/src/walk.rs 582d635a34, crates/corpus-core/tests/format.rs 855ce35d6f, crates/corpus-core/tests/git_walk.rs 9d9c80f84d, crates/corpus-core/tests/index.rs bd4f8070a0, crates/corpus-core/tests/licence_golden.rs 7c508c0e2c, crates/corpus-core/tests/model.rs a514105a4d, crates/corpus-core/tests/network.rs 3c74a389bd, deny.toml dcf61fa4be, eval/ci_baseline.json 78c1cc8392, evals/README.md 87a6a9d3f2, npm/bin/engineering-corpus.js 0c7d9174dc, packaging/mcpb/build.py b5dfae4978, packaging/notices/generate.py 44a7d12fb2, pyproject.toml 5f065b055f, python/engineering_corpus/bench/__init__.py 20e6fdfe29, python/engineering_corpus/cli.py ee37584855, python/engineering_corpus/evaluate.py cea4956b5f, python/engineering_corpus/github.py 0cd2d6dc2d, python/engineering_corpus/hooks.py a0928b51da, python/engineering_corpus/intake.py 2aeba9f643, python/engineering_corpus/invisible.py 8f3e038fbe, python/engineering_corpus/licence.py 3676ef66bc, python/engineering_corpus/pack/__init__.py 1d9c6da352, python/engineering_corpus/registry.py 8656d14b40, python/engineering_corpus/roles.py af4e80700a, python/engineering_corpus/server.py 2c0d3f696a, python/engineering_corpus/tools_schema.py ea514378c5, src/lib.rs 0dcc5825f0.

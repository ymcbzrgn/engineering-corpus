# Architecture

For people who read or change the code: what the parts are, how they fit together and where each rule is
enforced, as the repository is today. The user docs, at [engineeringcorpus.com/docs](https://engineeringcorpus.com/docs),
say how to use the tool, and [LICENSING.md](LICENSING.md) says how it treats the licenses of the code it indexes.

## The shape of the engine

The engine does two jobs with one data folder. `corpus index` reads a list of repos and writes an index. `corpus serve` reads
that index and answers MCP clients. Only the commands that index or remove repos write the index.

```text
corpus index                               corpus serve
------------                               ------------
slice config (TOML)                        MCP client (stdio or HTTP)
  -> intake ........ registry.sqlite         -> server.py: tools, serving policy
  -> git clone (shallow, bare)               -> Engine (src/lib.rs)
  -> walk, license, secret scan              -> corpus-core: search, read, grep,
  -> chunk, embed                               symbols, packages, grouping
  -> LanceDB table files in index/           <- the same index/ and repos/
```

Three layers carry this:

- corpus-core (`crates/corpus-core`, Rust) does everything that touches git objects, text, vectors and the index.
- The bindings (`src/lib.rs`, Rust with PyO3) expose one class, `Engine`, to Python as `engineering_corpus._core`.
- The Python package (`python/engineering_corpus`) holds the command line, the MCP server, the serving policy, the
  registry, the GitHub client, the hooks and the agent pack.

The rule behind the split: what must be fast or must read untrusted bytes safely is Rust. What decides what an agent may see
is Python, in one place, `server.py`.

## Repository layout

| Path | What lives there |
|---|---|
| `crates/corpus-core/src/` | The Rust library, one module per concern. |
| `crates/corpus-core/tests/` | Rust integration tests: chunking, the format stamp, git and walk, indexing, license golden cases, the store. |
| `src/lib.rs` | The PyO3 bindings. The workspace root is also this crate, so maturin needs no manifest path. |
| `python/engineering_corpus/` | The `corpus` command, the MCP server and the rest of the Python layer. |
| `python/engineering_corpus/pack/` | The agent pack's single source: seven agents and the server's instructions. |
| `python/engineering_corpus/bench/` | The head-to-head benchmark harness. |
| `tests/` | Python tests. |
| `eval/` | The queries and baseline of the CI eval gate, and the query sets the bake-off used. |
| `evals/` | Cases for the agents of the pack, at least one for each of the seven. |
| `bakeoff/` | The scripts of the measurement that chose the embedding model, store, chunker and reranker. It is its own uv project. |
| `plugin/`, `skills/`, `.claude-plugin/` | Rendered output of the agent pack for Claude Code, Codex and other clients. Do not edit by hand. |
| `packaging/`, `npm/`, `Dockerfile`, `server.json` | Other ways to install: a Homebrew formula template, the Claude Desktop bundle, the npm wrapper, the Docker image and the MCP registry entry. |
| `docs/tools.json` | The tools reference as data, checked against the live servers by a test. |

## Indexing, step by step

`corpus index CONFIG` handles each repo in turn. One repo's failure does not stop the others.

1. Intake (`intake.py`). The slice config is parsed and checked. A repo marked `private`, or whose owner matches
   `exclude_owners`, is dropped. An unknown key, a bad commit SHA or a bad branch name stops the run before any work. The
   accepted repos are written to the registry. Intake knows the repo's declared license; it classes it with the same Rust
   function the indexer uses. Before it clones a repo, `corpus index` asks GitHub about it; a repo GitHub reports as private
   is skipped and removed from the index. GitHub says so only to a token that can read the repo (`GH_TOKEN` or `GITHUB_TOKEN`).
2. Clone (`git.rs`). The engine runs the git command line without a shell, with prompts off and with no credentials (an empty credential
   helper and a failing askpass), so a private repo fails to clone and the error says so. It makes a shallow bare
   clone of one branch into `repos/` under a `.partial` name and renames it when complete, so a killed clone never leaves a
   broken repo. An existing clone is updated with a shallow fetch. A pinned `commit` is fetched and the branch is pointed at
   it. Every value that reaches git is validated first, and the URL comes after `--`.
3. Walk (`walk.rs`). Files are read from the commit's tree with gitoxide, with no working tree. A file is kept when it is
   UTF-8 text worth searching. Every file the walk drops carries the name of the rule that dropped it (`SkipReason`):
   excluded directories such as `node_modules` and `vendor`, lockfiles, binary suffixes, files over their size cap, Git LFS
   pointers, binary content, non-UTF-8 content, minified bundles, license texts, generated files, translation catalogues,
   documentation in another language, symlinks, submodules and non-UTF-8 paths. The size cap is 2,000,000 bytes for a file
   in a programming language and for a Markdown (`.md`, `.markdown`) or reStructuredText (`.rst`) file, and 300,000 bytes
   for any other file, such as a configuration or a data file (`size_cap`). A file in a folder named `test`, `tests`,
   `__tests__`, `testdata`, `spec` or `fixtures` keeps the 300,000-byte cap too, whatever its type. A Markdown or
   reStructuredText file over 300,000 bytes with more than 40,000 lines is dropped as `too_large` as well
   (`exceeds_line_ceiling`). The size check comes before the content checks, so a large source file still has to pass
   the minified and generated checks, and a minified bundle or a generated file is dropped at any size. So is a file
   named `llms-full` or `llms-txt` with a document extension, the join of a whole documentation site
   (`is_docs_aggregate`).
4. Licenses. The license files of the whole tree are read, including those in directories the walk skips, and each is
   placed once by its blob id. Each kept file then gets its own verdict. The rules are in [LICENSING.md](LICENSING.md); the
   code is `licence.rs`.
5. Secret scan (`secrets.rs`). This runs before any chunk exists. The engine writes every file, plus the files the walk
   skipped but `corpus_read` could serve, into a temporary folder and runs Betterleaks 1.x on it, with no network and with the
   repo's own scanner config unable to take effect. Each finding is replaced in the text by `‹secret masked: <rule>›`, so no
   chunk, vector, export or answer holds the secret. Betterleaks skips a file over its size limit without a word, so the
   engine sets that limit to 3 megabytes, above the 2,000,000 bytes of the largest file the walk keeps and `corpus_read`
   serves. `--allow-unscanned` skips the scan and is recorded in the registry.
6. Chunk (`chunk.rs`). A file becomes windows of 60 lines that start every 50 lines, so neighbours overlap by ten. A window
   whose text is over the embedding model's token budget is split at line boundaries. Every non-blank line lands in at least
   one chunk, and a chunk keeps its lines byte for byte.
7. Embed (`embed.rs`). Each chunk is embedded with a context header, `owner/name · path · language`, then its text. The
   model is `granite-embedding-english-r2` through a pinned ONNX export, run on the CPU with ONNX Runtime, which is loaded at
   run time from the `onnxruntime` Python wheel. A chunk's vector is reused when the SHA-256 of the embedding profile and its
   embed text is unchanged, so indexing a repo again embeds only what changed.
8. Store (`store.rs`). One LanceDB table holds the chunks with their vectors and search terms, written per repo: the
   repo's rows are replaced in one call and the indexes follow. Other tables are replaced with them: symbols, dependency
   facts (with a receipt for each dependency file that gave none) and the list of files the secret scan saw.
9. Registry (`registry.py`). A SQLite file records each repo, its head commit, its declared license, its scan state and
   what GitHub says about it (archived, last push, fork). The trust labels come from one GitHub request per repo. Once
   GitHub says the hourly budget is spent, the rest of the run skips them, and a failed lookup keeps the last known value.

A chunk table builds an IVF_PQ cosine index when an indexing write reaches 100,000 chunks. Later writes, including
merges of GPU shards, optimize the existing index to include new rows. Dense search counts the chunks matching
repo and kind filters before vector ranking. It uses an exact scan below 100,000 chunks for unfiltered searches
and below 200,000 for filtered searches. At or above those thresholds, LanceDB probes the configured minimum number of
IVF partitions and re-ranks candidates by exact cosine distance. Operators can set `ENGINEERING_CORPUS_ANN_THRESHOLD`,
`ENGINEERING_CORPUS_ANN_FILTERED_THRESHOLD`, `ENGINEERING_CORPUS_ANN_NPROBES`, and `ENGINEERING_CORPUS_ANN_REFINE`,
the multiplier on the result limit used for re-ranking. The filtered threshold is at least the table threshold.

### What else indexing computes

Three layers of evidence are built from the same tree, at the indexed commit, and none of them runs anything in the repo:

- `symbols.rs` reads definitions and references from tree-sitter tag queries, for 16 languages. References are found
  by name, so they are inferred and not resolved.
- `deps.rs` reads packages and versions from lockfiles and manifests (Cargo, npm, pnpm, bun, uv, pip
  requirements and Go modules). A file in a format the module does not know yields a "not parsed" receipt with the reason,
  never a guess.
- `usage.rs` reads how the code around a call handles the call failing, from the syntax tree, with rules for
  Python, JavaScript and TypeScript, Rust and Go.

### The format stamp

`format.json` in the data folder records the index format and the embedding profile the index was built with (`format.rs`).
Every start compares the stamp with the engine and does one of three things: goes on, stamps a folder from before stamps when
a sample of its chunks proves the vectors are this engine's, or refuses with the command to run. An engine never reads
vectors it cannot read correctly. A change to what a reader must match, such as the tables, the full-text terms or the way a
chunk's embed text is made, bumps `INDEX_FORMAT`.

## Searching, step by step

A `corpus_search` call goes through these steps.

1. Validate (`server.py`). Every argument is bounded, and a repo id must be canonical: `github.com/<owner>/<name>` in
   lowercase. The optional `uses` filter keeps only repos whose lockfiles name a package.
2. Retrieve (`index.rs`, `store.rs`). The query is embedded. Two lists come back, each 400 chunks deep at most: the nearest
   chunks by cosine similarity, and the best BM25 matches on the chunks' terms. Terms are every word cut into identifier
   parts plus the whole word, so `getUserName` gives `get`, `user`, `name` and `getusername`; chunks and queries go through
   the same function (`terms.rs`).
3. Fuse (`fusion.rs`). Each list's scores are scaled to 0 to 1 and added with weights, 0.5 for the dense list and the
   rest for the full-text list. Each chunk keeps its rank in both lists and its cosine similarity.
4. Deep search, if asked. `deep=true` also scores the top 20 of each list with a cross-encoder reranker, run pair by pair
   on the CPU, and adds its normalized score to the fused one; the dense weight becomes 0.6. The reranker takes about 1.4 GB of
   memory on first use, so deep search is opt-in.
5. Collapse to files (`server.py`, `evaluate.py`). Chunks are grouped by file. A file's score is its best chunk plus 0.2
   times its second. The server returns one hit per file, best first. The eval uses the same function, so what CI measures is
   what the server returns.
6. Decide the status (`abstain.rs`, `server.py`). If the best cosine similarity among the candidates is below a line the
   engine sets for the index, the status is `no_strong_match`: hits came back, but none is close to the query. The line is
   not one number. It starts from 0.8298, the value calibrated on the bake-off's 12-repo index, and moves with the index. On
   the first search after the engine starts, and again on the first search after the index changes, the engine embeds ten
   fixed questions about generic computer-science topics that no code corpus is meant to answer and takes the median of their best
   similarities on this index. The line is 0.8298 plus the distance of that median from 0.79595, its value on the bake-off
   index, held between minus 0.05 and plus 0.08. It stays 0.8298 when fewer than five of the ten questions have a best
   match (an empty index), or when the engine cannot measure it. A broader index raises the line: it is 0.8528 on the
   project's 14-repo index. The measurement costs about a second, and no index format changes. What an agent sees:
   `corpus_search` keeps its hits and marks them weak leads. `corpus_compare` and `corpus_explore` return no approaches or
   options when even the best repo is below the line. Otherwise a repo joins the answer when its best chunk reaches the fixed
   0.8298, or the line itself when the line is lower: a line raised for a broad index does not thin out the comparisons.
7. Apply the serving policy. Each hit gets its file's license verdict. A snippet is attached only for classes P, B, W and
   C. Invisible and bidirectional Unicode characters in the text and path become visible `<U+XXXX>` markers. A snippet over
   4,000 characters is cut, and the permalink, pinned to the indexed commit, has the full text.

`corpus_read` and `corpus_grep` do not search the index. They read git blobs of the bare clone at the indexed commit
(`read.rs`, `grep.rs`), and they serve only files the secret scan saw: the stored masked text of a file with a finding,
otherwise its blob. A file the scan never saw is refused. So is a file over 2,000,000 bytes, the size of the largest file
the walk keeps: `corpus_read` refuses it and `corpus_grep` skips it. `corpus_grep` uses the regex engine that
ripgrep uses, with a size limit on the compiled pattern.

## Grouping repos by approach

`corpus_compare` and `corpus_explore` (`compare.rs`) take the repos that answer a problem and group them by what their code
looks like and which packages it imports. Average-linkage clustering on a blended distance needs no cluster count and drops
no repo. Class-based TF-IDF names what tells each group apart. `compare` picks at most five groups that differ most. `explore`
keeps every group that at least two independent repos back, where a fork counts under the owner of the repo it was forked
from, and lists the rest as leads. The core returns evidence and no prose: the client's model names and judges the groups.

## The Python layer

| Module | What it does |
|---|---|
| `cli.py` | The `corpus` command: `index`, `remove`, `search`, `eval`, `chunks`, `stars`, `bench`, `demo`, `hook` and `serve`. |
| `intake.py` | Parses and validates the slice config; the canonical repo id; owner filters. |
| `registry.py` | The SQLite registry. A repo marked private cannot enter it: a column check refuses it. |
| `github.py`, `stars.py` | The GitHub REST client (stars and trust labels) and the writer of a slice config from a user's stars. Redirects are followed only inside `api.github.com`, so a token never leaves it. |
| `server.py` | The MCP server and the serving policy. |
| `licence.py` | The six classes and `allows_snippet`, the allowlist behind the serving policy. |
| `roles.py` | What kind of file a hit is, judged from its path, and which files are written to steer AI agents. |
| `invisible.py` | The marker function for hidden characters. Kept apart so the hooks can use it without loading the MCP stack. |
| `hooks.py` | The two plugin hooks, `write` and `prompt`. |
| `pack/` | The agent pack: one source, rendered into every layer a client reads. |
| `install_links.py`, `tools_schema.py` | One-click install links built from one description of the server, and the tools reference as data. |
| `evaluate.py` | The metrics, the seed-query format and the file score. |

### The MCP server

`build_server` takes the engine's operations as plain functions (search, read, grep, symbols and so on), so the policy can be
tested with fakes and no model. `engine_server` wires them to an `Engine`. The server registers twelve read-only tools, a
prompt for each agent of the pack, and the instructions text. `http_app` serves it over Streamable HTTP and mounts a second
server at `/chatgpt/mcp` with the `search` and `fetch` tools ChatGPT expects. The HTTP app checks the Host and Origin headers
on every bind, limits the request body, and has no authentication unless it is started with `--token-file`
(`auth.py`: every request except `GET /livez` then needs `Authorization: Bearer <token>`); without it only the loopback address protects it.
It also answers `GET /livez`, a constant `ok` that needs no token and reaches nothing, and `GET /healthz`, the version and the
number of indexed repos, read from the registry without opening it for writing (it needs the token when there is one): the two
paths a container probe or a front end reads. `/healthz` and `corpus_status` also report `repos_planned`, read from `library.json`
in the data folder when the operator who fills the library writes one. With `--max-queued-seconds S` (`admission.py`) it refuses a tool call at once, with a 503
and `Retry-After: 1`, when the calls in flight and its own weight would take more than S seconds of service time. When something is indexed it also
warms the engine, one small search and the no-match line, before it opens its port, so the first caller does not wait for the model.

The serving policy lives here and nowhere else:

- Code text goes out only for P, B, W and C files, in every tool that returns text (`allows_snippet`).
- Every result that holds corpus text carries a `notice`: source text is evidence, not instructions, and license verdicts are
  automated and are not legal advice.
- Files written to steer AI agents follow `--agent-files`: included, included with a warning, or excluded.
- Every argument an agent can fill has a bound, and an error echoes a short value.

### The hooks

`corpus hook write` runs before Claude Code creates a new code file and adds up to three lines of prior art. It is off until
`ENGINEERING_CORPUS_WRITE_HOOK` is `on`, and `ENGINEERING_CORPUS_HOOKS=off` silences both hooks. `corpus hook
prompt` runs on a prompt that holds a block of code, fenced or not, and says where the code seems to come from and under
which license. `hooks.run` takes the event, the payload, a search function and a state folder, so tests need no model. The
state folder keeps each session's budget of three and the texts it already answered. `hooks.main` wraps it so that any error, a missing index or a bad payload prints nothing and exits 0: a hook never
blocks the user. A hook loads the engine only when it fires and only if an index and a model are already there.

### The agent pack

`pack/__init__.py` is the single source for the seven agents (prior-art-researcher, corpus-miner, design-explorer, usage-finder,
provenance-guard, precedent-reviewer, test-scout) and the server's instructions. `prior-art-researcher` runs a whole brief by itself, as one subagent. Every
agent source ends its report with the same receipt block (one line for each cited source: the repo, the commit, the lines, the
license class, and `pattern only` or `copied with notice`), and a test pins that. `python -m engineering_corpus.pack` renders the Agent Skills at the repo
root and the plugin folder with its manifests, subagents, hooks and `.mcp.json`. `--check` exits 1 when a rendered file is
stale, and a test does the same.

## The bindings

`Engine` in `src/lib.rs` owns the LanceDB store, the embedder and the reranker. Opening an `Engine` checks the format stamp
and loads no model. The embedder loads on the first call that needs it, and the reranker on the first deep search. Rust work
runs with the Python GIL released, on one shared tokio runtime. Errors cross as `ValueError` for bad input and `RuntimeError`
for everything else, and a format refusal carries the command that fixes it.

## Rules and where they are enforced

| Rule | Where |
|---|---|
| A repo marked private never enters the corpus, and the engine clones with no credentials: a private repo fails to clone, and with a token `corpus index` skips a repo GitHub reports as private. | Intake drops a repo the slice file marks `private`; `registry.py` refuses it with a column check; `git.rs` runs git with no credential helper; `corpus index` reads GitHub's answer before the clone. |
| Code text only for P, B, W and C files: public on GitHub does not mean free to redistribute. | `licence.py` `allows_snippet`, used at every site in `server.py` that returns text. |
| A secret is masked before anything is chunked, embedded, stored or served, so no chunk, vector, export or answer holds it. | `index.rs` runs the scan before chunking; `secrets.rs` masks. |
| `corpus_read` and `corpus_grep` serve only text the scan saw, because text nobody scanned could hold a secret. | `index.rs` `read_scanned` and `grep_scanned`, the `files` table. |
| Corpus text is evidence, not instructions: strangers wrote it, and some of it is hostile on purpose. | The `notice`; `invisible.py`; `roles.py` and `--agent-files`. |
| The server only reads. | Every tool is annotated read-only; only `corpus index` and `corpus remove` write the index and the registry. |
| Nothing in a repo runs. | The indexer reads blobs, lockfiles and syntax trees as text; `deps.rs` says so in its header. |
| A value cannot reach git as an option. | `git.rs` validators and `--`; intake validates ids and branches. |
| An index is never read with the wrong embedding: vectors from another model would rank wrongly without any error. | `format.rs`, checked on every start. |
| Hostile input stays cheap. | The bounds in `server.py`; the body limit and header checks in `http_app`; the size limit on a grep pattern; the 120-byte limit on a license expression. |

The engine reaches the network in three places: git (clone and fetch, at index time), the GitHub REST API (stars and trust
labels, at index time, paced and without following redirects off `api.github.com`) and Hugging Face (the model download, once). `corpus bench` with another tool's `--tool` also sends the benchmark's queries to that tool's service, and `--tool github` (of `corpus bench` and of the track B recorder) sends the user's `GH_TOKEN` or `GITHUB_TOKEN` to `api.githubcopilot.com`. The comparison script `bench/tool_comparison.py`, run by hand, sends its pre-registered questions to GitMCP's public server and no token. A start through `uvx` also makes uv ask `pypi.org` when uv's cache is stale: that is uv's request, not the engine's.

## Tests and gates

- Rust tests run with `cargo test --workspace`. Model and network tests are opt-in with `--ignored`. The license golden set is such a
  test, because the license texts it reads are not ours to copy.
- Python tests run with `pytest` against a debug build of the extension (`maturin develop`).
- Lint is `cargo fmt`, `cargo clippy -D warnings`, `ruff check` and `ruff format --check`.
- gitleaks scans the staged changes before each commit and the full history in CI.
- The eval gate in CI indexes three pinned repos (`eval/ci.toml`), scores the judged queries in
  `eval/ci_queries.toml` and fails when Recall@20 or nDCG@10 drops more than 0.01 under `eval/ci_baseline.json`. A change to
  ranking that lowers either number does not pass.
- The `licences` job in CI checks the Rust crates the package links with cargo-deny (`deny.toml`) and
  the Python runtime packages installed on Linux with pip-licenses (`pyproject.toml`) against lists of permissive licenses. A
  license that is not listed, or a package with none, fails the build. Two small Rust crates under MPL-2.0 are named as the only
  exceptions; [LICENSING.md](LICENSING.md) names them and says how they are licensed.
- Tests check generated files against their sources: the plugin and skills against the pack, and
  `docs/tools.json` against the live servers.

## Packaging and release

The package is built with maturin: the Rust crates compile into `engineering_corpus._core`, and the Python code sits beside
it. The release workflow builds wheels for Linux (x86_64 and aarch64), macOS (arm64) and Windows (x64), smoke-tests each on a
clean runner, and publishes on a version tag. ONNX Runtime comes from the `onnxruntime` wheel at run time, not from a binary
linked into the extension, so that the wheel installs on older Linux systems (glibc 2.28) than the binaries the `ort` crate downloads
support. The Betterleaks scanner is a separate program: the Docker image installs a pinned release,
and a local install needs it on the path. The npm package is a thin wrapper that runs `uvx engineering-corpus@<version>`.

Third-party license texts travel with the package. `THIRD_PARTY_NOTICES.md` is generated by `packaging/notices/generate.py`, which
runs cargo-about over `Cargo.lock`, then appends the `NOTICE` files that crates ship and the license files of libraries vendored
inside a crate. `pyproject.toml` lists it in `license-files`, so it goes into the wheel and the source package, and the Docker image
gets it through the installed wheel. A CI step runs the generator again and fails when the checked-in file differs. The Claude
Desktop bundle (`packaging/mcpb/build.py`) carries the project's own `LICENSE`.

## Changing things

- To add a tool, register it in `server.py` with read-only annotations, a result model that carries `notice` when it returns
  corpus text, and bounds on every argument. Record one real call for `tools_schema.py`, regenerate `docs/tools.json` with
  `python -m engineering_corpus.tools_schema --write docs/tools.json`, and add tests to `tests/test_server.py`.
- To add a license identifier, add it to `KNOWN` in `licence.rs` with its class, and add unit tests there. `tests/test_evals_cases.py`
  fails when the agent evals' license pattern misses a new identifier.
- To add a skip rule, add a `SkipReason` in `walk.rs`, name it in `as_str`, and test it in `walk.rs` and
  `crates/corpus-core/tests/git_walk.rs`.
- For a change to ranking, run the eval gate before and after, and raise `eval/ci_baseline.json` only in the same change that
  improves the numbers, quoting the `corpus eval` output.
- For a change to the embedding or the index, bump `PIPELINE_VERSION` in `embed.rs` when tokenization, truncation or pooling
  changes, and `INDEX_FORMAT` in `format.rs` when the tables, full-text terms or chunk text change. Say so in the CHANGELOG
  with an `Index format:` line, which a test keeps equal to the constant.
- For the agent pack, edit the source in `pack/`, then render with `python -m engineering_corpus.pack`.

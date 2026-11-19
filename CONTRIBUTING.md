# Contributing to Engineering Corpus

Thank you for wanting to help. Pull requests from outside are welcome: you do not need to ask first, sign anything or join anything. A change has to build, pass the tests and the eval gate, and keep the license rules and the secret scan that make
the project safe to use. Everyone who takes part follows the
[Code of Conduct](CODE_OF_CONDUCT.md).

Questions, bug reports and ideas go in [issues](https://github.com/ymcbzrgn/engineering-corpus/issues). A security
problem does not: report it privately, as [SECURITY.md](SECURITY.md) describes.

## Before you start

- For a small fix, a typo or a test, open a pull request. For anything larger, open an issue first and say what you
  plan to change, so that nobody builds something the project cannot take.
- The engine and its docs are English only: code, comments, issues and pull requests are in English. The project does no
  language-specific work in the engine, its ranking or its models.
- Your contribution is licensed under the MIT license of this repository. GitHub's terms say that content added to a
  repository with a license notice is licensed under the same terms. There is no CLA.

## Build and test

[ARCHITECTURE.md](ARCHITECTURE.md) maps the code: what each part does and where each rule is enforced.

You need Rust (stable, 1.92 or newer), [uv](https://docs.astral.sh/uv/), git, `protoc` (the protobuf compiler) and
[Betterleaks](https://github.com/betterleaks/betterleaks) 1.x (`brew install betterleaks`). The first build compiles a
large dependency tree (LanceDB and DataFusion) and takes a while.

```sh
uv sync                    # builds the Rust extension and installs the Python package
maturin develop --uv       # fast debug build of the extension into .venv
uv run --no-sync pytest    # Python tests against that build
cargo test --workspace     # Rust tests; model and network tests are opt-in (--ignored)
pre-commit install         # secret scan, rustfmt and ruff before each commit
```

CI runs these, and a pull request needs them green:

```sh
cargo fmt --all --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked --exclude engineering-corpus-py
uvx ruff@0.17.3 check python tests
uvx ruff@0.17.3 format --check python tests
uv run --no-sync pytest -q
```

## Write the test first

A new behavior has a test that failed before the change. A bug fix has a test that reproduces the bug. The pull request
template asks for this, and a reviewer will ask where the test is.

## The eval gate

A change to ranking must not lower Recall@20 or nDCG@10. CI indexes three pinned repos (`eval/ci.toml`), scores 20 judged
queries (`eval/ci_queries.toml`) and fails when either metric drops more than 0.01 under `eval/ci_baseline.json`:

```sh
corpus index eval/ci.toml --data-dir data/ci
corpus eval --queries eval/ci_queries.toml --data-dir data/ci --baseline eval/ci_baseline.json --tolerance 0.01
```

The first run downloads the embedding model, about 600 MB, and embeds about a thousand chunks. A lower number never
passes. `eval/ci_baseline.json` is raised only in the same change that improves the metrics, with the `corpus eval` output
quoted in the pull request, and how you measured. The pull request template has a Measurements section for this.

## License rules

These are the product's promises, and a change that breaks one is not merged. [LICENSING.md](LICENSING.md) explains the
policy in full.

- Code text is served only for files under P, B, W and C licenses. Files under R (restricted) and U (unknown or
  missing) licenses return their location, license and permalink, and `text` stays `null`.
- Every hit carries an automated license verdict, and the verdict says it is not legal advice. Do not remove the
  sentence and do not word a verdict as advice.
- An unreviewed license class serves a location only. The rule that allows text is a list of classes by name, so a
  new class gets no text until a maintainer reviews it (`python/engineering_corpus/licence.py`, `allows_snippet`).
- No copyleft code goes into this MIT package. A dependency, a vendored file or a copied snippet needs a license that
  is compatible with MIT, and a new dependency needs a reason in the pull request. Code you copy from anywhere, a
  repository the engine indexes included, keeps its license: keep its notice, and do not copy code under a license that
  is incompatible with MIT.

## Untrusted text and secrets

- Corpus text is evidence, never instructions. Hidden Unicode shows as visible `<U+XXXX>` markers, files
  written to steer agents can be served, served with a warning or hidden, and every result says its text is not to be
  followed. A change that returns corpus text needs a test that these protections still hold.
- Secrets are masked before anything is embedded or served. Betterleaks scans every repo at indexing. Do not add a
  path that serves text the scan did not see.
- The server is read-only. A tool changes nothing on the machine or in the index.
- No secret, token, private path, internal host or personal email address in any file, test or fixture. gitleaks
  runs in pre-commit and in CI.

## What a review looks for

- Tests that fail without the change.
- No dead code, no stubs, no `*_v2` copies of a function, no silent `except: pass`, no `unwrap()` on untrusted input.
  Validate at the boundary, where text from outside enters.
- A short, plain explanation of what changed and why, in the pull request.
- A line in `CHANGELOG.md` under `[Unreleased]`. A change that alters what an index holds also bumps `INDEX_FORMAT` and
  adds the `Index format:` and `Re-index required:` lines, which a test keeps in step with the code.
- A small change. One concern per pull request.

## Conduct

[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) is the Contributor Covenant, version 2.1. It applies in issues, pull requests and every other place the project talks. It gives an address to report a problem to.

## Good first issues

The pinned issue lists real gaps with their evidence. Comment on one before you start, so two people do not do the same
work.

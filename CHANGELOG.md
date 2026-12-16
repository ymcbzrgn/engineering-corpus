# Changelog

All notable changes to this project are recorded here, in the format of [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
The project follows [Semantic Versioning](https://semver.org/) once it reaches 1.0; before that, a minor version may
change behaviour.

Every release section states the index format its indexes are written in, as a line `Index format: N`. When N differs
from the previous release's, the section also carries a line `Re-index required: yes` with the command to run. An engine
that finds an index in another format refuses to read it and prints the same command, so an index it cannot read is
never served. `tests/test_public_repo.py` keeps these lines in step with the engine.

## [0.2.0] - 2026-12-16

Index format: 1

Re-index required: no

### Added

- Large chunk tables (100,000 or more rows) build a LanceDB IVF_PQ cosine index on the next index write and keep it
  updated as repositories are added or merged. Vector searches use the index at or above 100,000 chunks unfiltered
  (200,000 with repo or kind filters), re-rank candidates by exact cosine distance, and scan smaller scopes
  exhaustively. `ENGINEERING_CORPUS_ANN_THRESHOLD`, `ENGINEERING_CORPUS_ANN_FILTERED_THRESHOLD`,
  `ENGINEERING_CORPUS_ANN_NPROBES`, and `ENGINEERING_CORPUS_ANN_REFINE` override the defaults.
- `corpus index /path/to/repo` indexes a local Git folder directly from its committed `HEAD` (including detached
  `HEAD`), keeping uncommitted working-tree changes out. `corpus index --hosted`, `export-shards --hosted`, and
  `merge-shards --hosted` verify with GitHub that every repository is public and user-owned, refusing local paths,
  private repositories, and organization repositories. Hosted indexing and shard merging remove existing entries
  when GitHub reports a repository as unavailable (404 or 451), private, internal, or owned by a non-user account.
  Inconclusive checks skip the repository and preserve its existing entry.
- `corpus index`, `corpus search`, and `corpus serve` accept `--offline` and `--model-dir` (defaulting to
  `DATA_DIR/models`), loading the pinned Granite embedding files (`tokenizer.json`, `onnx/model-fp32.onnx`) and
  optional GTE reranker files (`reranker/tokenizer.json`, `reranker/onnx/model_int8.onnx`) from disk with no Hugging
  Face, GitHub, or version-tag network lookups.
- Unlicensed files in an explicitly selected local Git repository receive license class `L`. The local MCP server
  returns snippets for `L` files with a commit-pinned `corpus://local/...` reference, while restricted (`R`) and
  unknown (`U`) files still return location only.
- `corpus_status` and `/healthz` report `repos_planned`, the number of repos the operator means the library to hold once it is built.
  An operator who fills a library over days writes `{"planned": 1049}` to `library.json` in the data folder, and an agent whose
  search finds nothing can compare it with `repos_indexed`. The file is read as a stranger's: anything but an integer from 0 to
  100,000 is ignored, with one line on stderr. Without the file the field is null.
- `corpus serve --no-deep` serves no deep search: `deep=true` is refused with "this server has no deep search; ask without deep",
  and the reranker (about 1.4 GB, and about ten more seconds of every core for one search) is never loaded. A search without
  `deep` is unchanged. For a server shared by many callers.
- `corpus serve --http` loads the embedding model and calibrates the no-match line before it opens its port, so the first caller
  does not wait for them and a probe on the port finds the server ready. Nothing is loaded while nothing is indexed, a warm-up that
  fails is logged and the server starts anyway, and a stdio server starts as before.
- `corpus serve --http --max-queued-seconds S` keeps the service time of the tool calls in flight under S seconds. Searches run one
  at a time, so a burst queues, and a caller that gave up still has its search run to the end; a call that would pass the budget is
  now refused at once with a 503 and `Retry-After: 1`, before any work is done. Each tool weighs what a call of it takes, counted in
  searches (a read about a sixth of one). A call that finds nothing else running always runs, two searches always fit, and
  listing the tools, `ping` and the handshake are never refused. Deep searches use the ordinary search weight, which undercounts
  their cost; use `--no-deep` with this cap. `/healthz` reports the calls in flight as `in_flight`.
- `corpus serve --http` answers `GET /livez` with `ok` and `GET /healthz` with `{"status": "ok", "version": ..., "repos_indexed": N, "repos_planned": T, "in_flight": n}`,
  the two paths a container probe or a front end reads. `/livez` needs no token even when the server has a token file, reaches
  nothing, and answers a foreign Host or Origin with an empty body (421 or 403: it names no host and no flag); `/healthz` needs the token, reads the registry without opening it for writing and never searches. When it cannot read
  the registry it answers 503 with `Retry-After: 1`.
- `corpus serve --tools core` serves only `corpus_search`, `corpus_read`, `corpus_grep` and `corpus_context`: their definitions
  cost about 3,200 tokens in a conversation (o200k), against about 9,200 for all twelve. Add tools by name, such as
  `--tools core,corpus_compare`. A server that serves fewer tools says so in its instructions and offers no agent prompts, since the
  pack's agents call tools it may not have. The default is still all twelve.
- `corpus serve --http --token-file PATH`: every request except `GET /livez` must carry `Authorization: Bearer <token>`, and a request without it is
  answered 401 with an empty body before anything else, the Host and Origin texts included. The token is read from a file, never from
  the command line, where `ps` would show it: the current token on line 1 and, during a rotation, the previous one on line 2, so a
  new token needs no restart and no gap (the file is read again when it changes). A non-loopback `--host` with a token file needs
  no `--allow-remote-bind`. Send the token over TLS: a proxy or tunnel in front must terminate it.
- The `plugin/` folder also carries the plugin in the Agent Plugins 1.0.0 format, for hosts that read it: `plugin/plugin.json`
  (the manifest) and `plugin/mcp.json` (the MCP server, pinned like `plugin/.mcp.json`). `python -m engineering_corpus.pack`
  writes both and `--check` keeps them in step with the Claude and Codex manifests. Claude Code ignores them.
- `CITATION.cff`: the citation metadata GitHub shows behind "Cite this repository", with the project's version and release date.
- `server.json` gives the MCP Registry the project's logo as the server's icon.

### Changed

- Searches release the corpus handle lock before looking up candidates, so other calls can use the handle while search
  runs. File lookups read only the rows and columns they need, using less memory. ([#4](https://github.com/ymcbzrgn/engineering-corpus/pull/4))
- Dense and full-text candidate lookups run concurrently. Search fuses the two lists before reading the chunk text for
  the final hits. The HTTP server logs how long its first warm-up search takes. ([#5](https://github.com/ymcbzrgn/engineering-corpus/pull/5))

- `corpus serve --agent-files` now defaults to `warn`: files written to steer AI agents (`AGENTS.md`, `CLAUDE.md`, `SKILL.md`, ...) are
  served, each with a warning that says so. It was `include`, which served them as they are; `--agent-files include` keeps that and
  `exclude` still hides them. The corpus still holds them, since skill and prompt collections are part of what it is for.
- Cloning is anonymous. `git` now runs with an empty `credential.helper`, a failing `GIT_ASKPASS` and terminal prompts off, so a private repo you can read fails to clone instead of being read with your own login, and the error says the engine reads public repos only.
- `corpus index` asks GitHub about each repo before it clones it. A repo GitHub reports as private or internal is skipped and removed from the index. GitHub says so only to a token that can read the repo, so this needs `GH_TOKEN` or `GITHUB_TOKEN`; without one, GitHub answers 404 for a private repo and the anonymous clone fails.
- A source file over 300,000 bytes (the engine keeps one up to 2,000,000) is skipped as `too_large` when it has more than 100,000
  lines. A long Markdown or reStructuredText file keeps its ceiling of 40,000 lines. No file in the 74 clones the project checked
  has more than 46,251 lines, so the new ceiling stops only data tables and generated files of short lines.
- A file whose path `corpus_read` would refuse, one with a `..` or `.` folder or a path over 4,096 bytes, is skipped as
  `unsafe_path` instead of being indexed and then unreadable. `--list-skipped` accepts the new reason.
- Hosted shard exports and merges skip repositories on the repo denylist.

### Fixed

- `corpus_grep` searches across the stored files again. ([#4](https://github.com/ymcbzrgn/engineering-corpus/pull/4))
- Updated the locked `cookie` and `opentelemetry-api` dependencies to 0.18.3 and 1.45.2.

- `corpus demo` without Git installed now exits with a clear message that Git is required and where to get it.
- A repo that holds a file whose name is longer than 255 bytes failed to index with `File name too long (os error 63)`. The secret
  scan now reads such a file under a neutral name, and the repo indexes.

## [0.1.0] - 2026-11-25

Index format: 1

### Added

Indexing

- `corpus index` clones each repo of a slice config (shallow and bare, optionally pinned to a commit), walks its files,
  cuts them into chunks, embeds them with granite-embedding-english-r2 (Apache-2.0) on the CPU through ONNX Runtime, so
  a macOS index and a Linux index hold the same vectors, and stores them in LanceDB with a vector and a full-text (BM25)
  index per chunk. A chunk whose text did not change keeps its vector on the next run. Generated files, translation
  catalogues and snapshots are skipped.
- A slice file with an unknown key names the key it probably meant (`license` for `licence`). A slice file's `licence`,
  or a `licence_overrides` license, over 120 bytes is refused with the key named, and a deeply nested slice file is an
  error that says so.
- At the end of a run `corpus index` removes the table versions older than a week, with the files only they used, and
  says how much it freed. Every write to the index leaves the rows it replaced in an old version of its table, so
  without this each run would grow the data folder by about a copy of the repos it indexed (and rewrite the keyword and
  kind indexes beside them). A week stays on purpose: a server that is reading an older version is not cut off, and the
  newest version always stays. A prune that fails is a warning; the index is already written.
- The line `corpus index` prints for a repo counts the files it skipped by reason, for example `3 skipped (2 too_large,
  1 minified)`. `--list-skipped all`, or some of the reasons separated by commas, lists those files one per line with
  the reason, so a repo with fewer files than expected says which ones were left out and why. A path in that list shows
  hidden format characters and terminal controls as markers.
- On Apple silicon the embedder uses all cores but two, with the runtime's spin-wait off. On one M2 that embedded 256
  chunks 26% faster than the runtime's own choice, with identical vectors. Other machines keep the runtime's choice.
  `ENGINEERING_CORPUS_EMBED_THREADS` sets the count, a number from 1 to 256, or `default` for the runtime's own choice;
  any other value is reported once on stderr and ignored. The reranker keeps the runtime's choice.
- Documentation in another language is skipped, as `translated_doc` in `--list-skipped`: a `docs/ko/` folder, a
  `README_pt.md` or a `guide.ja.md`. The engine is English only, and such files cost the most embedding time for the
  fewest useful hits. A folder named `locale`, `i18n` or `translations` has its data files skipped, and
  a language folder inside one, such as `docs/locales/ko/`, loses its documentation files too. English (`en`, `en-US`)
  is never taken for a translation.
- A source file, a Markdown file or a reStructuredText file may be up to 2,000,000 bytes. Every other file keeps
  300,000, and a minified or generated file is left out whatever its size. A file in a folder named `test`,
  `tests`, `__tests__`, `testdata`, `spec` or `fixtures` keeps 300,000 whatever its type: the files that long there
  include vendored test frameworks such as googletest. A Markdown or reStructuredText file over 300,000 bytes with
  more than 40,000 lines is left out as `too_large`. `corpus_read` and `corpus_grep` serve files up to 2,000,000
  bytes, and the secret scan reads files that large.
- A documentation aggregate is skipped as `generated`, at any size: a file named `llms-full` or `llms-txt` with the
  extension `md`, `mdx`, `markdown` or `txt`. A documentation tool concatenates a whole site's pages into one such file,
  so it repeats pages that are indexed on their own. A project's own short `llms.txt` stays.
- A range of lines becomes one chunk. A single line over the token budget, sitting in the overlap of two windows, is cut
  out of both windows as the same piece, and the chunker keeps it once.
- Each data folder records its index format and embedding model in `format.json`, written after the first successful
  index. `corpus index`, `corpus serve` and the other commands compare it with the running engine and refuse a mismatch
  and name the command to run, `corpus index CONFIG --rebuild`, which drops the index and embeds again only the repos in
  that config. A folder without the stamp is adopted only when its stored vectors prove to match. `corpus demo`
  rebuilds its own folder without asking and downloads the model into the default data folder's `models/`, so the demo
  and `corpus index` share one copy instead of fetching about 600 MB each. `corpus search`, `corpus eval` and `corpus
  serve` look for the model in the data folder's own `models/` and then in the default data folder's, and download it
  into the data folder's own `models/` only when neither has it, so the connect line the demo prints (`serve --data-dir`
  on the demo's folder) does not fetch it a second time inside the agent's first tool call. A folder holds the model
  when a downloaded file is in it: a `.DS_Store` or a half-finished download does not count. Nothing calls home to check
  for updates.

Search

- Hybrid search fuses the dense and keyword lists; hits collapse to one per file and say why they matched. Deep search,
  which is opt-in, reranks the top candidates with a cross-encoder.
- A result whose best match is weak comes back with status `no_strong_match`. The line below which it does follows the
  index: the engine moves it by how far the index raises the best match of ten fixed off-topic questions (the median,
  within `-0.05..+0.08`). It was 0.8298 on the 12-repo benchmark index and 0.8528 on the project's 14-repo index, both
  measured on 2026-11-12; on the 14-repo index it flags 7 of 7 of those questions and 2 of 19 real design problems. The
  first search after the index changes pays about a second for it; no index format changes, and `corpus add` and
  `corpus remove` are followed by a running server.
  `corpus_compare` and `corpus_explore` answer `no_strong_match` on that line, but a repo joins a comparison from the
  fixed 0.8298 (never above the line), since a raised line would also thin out comparisons that were well founded.
- The indexer tags every chunk with what its file is: `decision` for ADRs, RFCs, KEPs and design notes (a decision
  folder such as `docs/adr/`, `rfcs/` or `keps/`, a numbered `design/` file, or a title and status line with Context,
  Decision and Consequences sections), `changelog` for changelogs, release notes and migration or upgrade guides,
  `agent-instructions` for files written to steer coding agents (`AGENTS.md`, `CLAUDE.md`, `SKILL.md`, prompt and
  instruction files, the folders of Claude Code, Codex, Cursor and similar tools, and the `agents`, `commands` and
  `prompts` folders of plugin repos, except under test, docs and eval folders; judged from the path alone) and `plain`
  for the rest. `corpus_search` takes an optional `kind` (`decision`, `changelog` or `agent-instructions`) that keeps
  only those chunks before the lists are cut, so a record that holds 1.6% of the docs files (410 of 25,250 over 48
  repos) is not buried; every hit then says that kind. `deep` takes it too. Without `kind` the call, the ranking and the
  text are the same as without the tags. The tag column is added when a repo is next indexed, and until then a search
  for a kind judges that repo's files by path alone, so it may show fewer.
  `--agent-files` covers the same files, so it also covers the suffixes `.agent.md` and `.prompty`, the folder
  `.gemini/` and the text files in folders named `agents`, `subagents`, `commands` and `prompts`. On a server run with
  `--agent-files exclude`, a search for `agent-instructions` finds nothing by design: it answers `no_hits` without
  searching, and says why in `notice`.
- A hit costs few tokens. Tool results are compact JSON: the SDK's two-space indentation added 11% to an answer. A hit
  carries no `commit` or `raw_url`, since both are in its pinned `permalink` (`corpus_read` gives the raw URL).
  It keeps its license `class`, `spdx` and `source`; the sentence on what the class allows, marked as an automated
  verdict and not legal advice, is said once per class in the result's `licence_verdicts` (`corpus_search`,
  `corpus_compare`, `corpus_explore`). `corpus_search` shows the lines of a matching chunk that hold the most of the
  query's words instead of the whole chunk: 40 lines for the first ten hits and 15 for the others. `start_line`,
  `end_line` and the `permalink` are the lines shown, and `snippet_truncated` is true when that is less than the chunk
  (or when the 4,000-character limit cut it; `corpus_search` cuts at a line).

MCP server

- The MCP server runs over stdio and over Streamable HTTP (`corpus serve [--http]`). Its tools are `corpus_search`,
  `corpus_compare`, `corpus_explore`, `corpus_read`, `corpus_grep`, `corpus_symbols`, `corpus_references`,
  `corpus_context`, `corpus_package`, `corpus_usage`, `corpus_repos` and `corpus_status`, plus the `search` and `fetch`
  pair ChatGPT needs.
- For one design question, `corpus_explore` returns every option that at least two independent repos back (an owner
  counts once, and a fork counts with the owner of its origin), each with its evidence, size, tests, license mix and the
  packages it imports, then the common ground of all the options and the repos that stand alone as leads. It groups by
  the same clustering as `corpus_compare` but keeps every group instead of the five that differ most.
- `corpus_usage` takes the API with its qualifier (`pytest.raises`, `serde_json::from_str`): the last name is searched
  and the result's `note` says so, and when nothing turns up and no `module` was given, a qualifier that is not the
  package's own name is tried once as the module (`yaml.safe_load` for `pypi:pyyaml`). `corpus_grep` takes
  `literal=true`: the pattern is matched as plain text, so a pasted snippet with `(`, `[`, `|` or `.` in it matches
  itself and nothing else instead of failing as an unclosed group or matching too much. The result says which mode ran.
- Every tool argument has a bound: a query, problem or question at 4,000 characters, `repos` at 100 ids of at most 151
  characters, a path at 4,096, a `corpus_grep` pattern at 1,000 and a line number at 2,000,000. A larger value is an
  error that names the limit and never reaches the engine. The HTTP server refuses a request body over 128 KiB with
  413. A ChatGPT `fetch` id whose line number has thousands of digits, or non-ASCII digits, is refused as an unknown id.
- `corpus serve --http` answers only `localhost`, `127.0.0.1` and `[::1]`, and the hosts given with the repeatable
  `--allowed-host NAME[:PORT]`, as the request's `Host` (any other gets 421), and only pages served from them as its
  `Origin` (403), whatever address it is bound to. It refuses a non-loopback `--host` unless `--allow-remote-bind` is
  given, since the HTTP server has no authentication; the Docker image passes the flag and its examples publish the port
  on `127.0.0.1` only. A container published on `127.0.0.1:8765` needs no flag; a reverse proxy needs `--allowed-host`
  with the name it sends.
- `docs/tools.json` holds every tool's schemas and one recorded call each. A test fails when it no longer matches the
  servers, and `python -m engineering_corpus.tools_schema --write docs/tools.json` regenerates it. Every argument and
  result field has a description, since agents read them. A client that loads every tool definition into the model's
  context pays about 9,200 o200k tokens for the twelve tools: `tools/list` leaves out the generated titles of the
  arguments and the titles and descriptions of the result schemas (6,124 tokens, against 14,806 with them), which the
  SDK never used to check a result (its types do). Every argument keeps its description, and each tool its own title
  and description; `docs/tools.json` keeps the complete schemas.
- Error messages say what to do next. A repo id the tools refuse comes back with the id it probably meant
  (`pallets/itsdangerous` or a GitHub URL gives `github.com/pallets/itsdangerous`); `corpus remove` names the registered
  id a typo was close to, or lists what is registered; `corpus stars` gives the `mkdir -p` command for a missing folder
  and the `unset` command for a bad token; the HTTP server's 421 and 403 name the hosts it answers and the
  `--allowed-host` flag that adds one. `corpus search` on a folder with nothing indexed says so before any model loads,
  names `corpus index` and the demo's folder, exits 1 and leaves no empty index folder behind; in the Docker image it
  gives the `docker run` commands for the demo and the search instead. A registry file it cannot read (not a database,
  no permission) is named in the error.

Evidence and licenses

- Every repo has a symbol index (definitions and references), dependency facts read from lockfiles and manifests,
  freshness (commit date, newest upstream tag) and trust labels (archived, last push).
- Each file carries a license class (P, B, W, C, R or U) from its repo's declared license, its own license files and
  reviewed overrides, including SPDX expressions. A file's license `source` is `unknown` when its repo's slice entry
  declares no license. Code text is served for P, B, W and C files only; the rest is a location. Every hit carries an
  automated verdict, which is not legal advice.
- A permissive license file that also holds the whole word "logo", "logos" or "branding" gives class B, written
  `MIT AND LicenseRef-branding-terms` beside the license's own name. B is served like P, with a verdict that says to keep
  the names and logos out of reuse; a restriction in the same file still makes it class R.
- Betterleaks scans every repo before anything is embedded, and `corpus_read` and `corpus_grep` serve only the files
  that scan saw, in their masked form. `--allow-unscanned` skips the scan and is recorded in the registry.
- Corpus text is untrusted. Hidden format characters are shown as `<U+XXXX>` markers, and files written to steer AI
  agents can be served, served with a warning, or hidden (`--agent-files`).

Commands

- `corpus stars LOGIN` writes a slice config from a GitHub user's public stars (private repos and named owners are
  never written). `corpus remove CANONICAL_ID...` and `corpus index --prune` take repos out of the index, the registry
  and the clone folder, and `corpus remove` takes the owner's folder with it when the removed clone was the last one in
  it. The CLI also has `corpus search`, `corpus eval`, `corpus chunks`, `corpus bench`, `corpus demo` and `corpus hook`.
  There is one data folder per user; `ENGINEERING_CORPUS_DATA` or `--data-dir` moves it.

Agent pack

- The agent pack for Claude Code and Codex has seven agents, `prior-art-researcher`, `corpus-miner`, `design-explorer`,
  `usage-finder`, `provenance-guard`, `precedent-reviewer` and `test-scout`, with their skills, and hooks that check a
  new code file of 10 or more lines, or a block of code of 12 or more lines in a prompt (fenced or not), against the
  corpus. The plugin is the `plugin/` folder, which the marketplace file installs, so a user's plugin cache holds only
  its files. Its launchers run `uvx engineering-corpus==<version>`, rendered from the package's own version by
  `python -m engineering_corpus.pack`, and `plugin/README.md` says what the plugin runs, sends and fetches. The Claude
  Code manifest carries an icon and links to the documentation, the issue tracker and the privacy page.
- `prior-art-researcher` is the pack's one-page agent: one subagent that runs the whole prior-art brief itself
  (`corpus_compare` on the question, the approach that fits the user's constraints, real call sites from `corpus_usage`
  or `corpus_search`) and returns one page, so the evidence stays in the subagent. Every agent's report ends with a
  receipt block: for each source cited, its repo, commit, lines and license class, and whether the pattern only or the
  text with its notice is taken.
- The agents say what the tools' fields mean: `per_repo` for crowded hits, `no_strong_match` and `few_approaches` as
  weak answers, `has_tests` as "among the candidates", the cap of two call sites per repo, that `corpus_grep` takes a
  regular expression, and what each tool counts as searched.
- The write hook is off by default. Prior art while the agent writes a new code file speaks only with
  `ENGINEERING_CORPUS_WRITE_HOOK=on` (`on`, `1`, `true` or `yes`), and `ENGINEERING_CORPUS_HOOKS=off` silences it. Off, it
  loads nothing. The paste hook, a provenance note when a prompt holds a block of code, needs no switch. A hook remembers
  a text for the session only after its search ran.
- An agent source (`pack/agents/*.md`) may cap its turns and set its effort with two optional keys, `max_turns` (a whole
  number from 1 to 200) and `effort` (`low`, `medium`, `high`, `xhigh` or `max`); the rendered Claude Code subagent
  carries them as `maxTurns` and `effort`, and skills, MCP prompts and the Codex plugin ignore them. No shipped agent
  sets either yet: a test says so until a measured comparison picks a value.

Install channels

- `server.json` lists the server in the official MCP Registry as `com.engineeringcorpus/engineering-corpus` (a PyPI
  package run with `uvx`, and a GHCR image). The PyPI README and the image carry the registry's ownership proof, and
  the release workflow pushes the image and publishes the entry after PyPI, for a version tag only and only with the
  registry key set.
- `python -m engineering_corpus.install_links` prints one-click links for Cursor and VS Code and the Claude Code
  command. The README carries them, and a test decodes each.
- `npx engineering-corpus` (`npm/`) is a launcher that runs `uvx engineering-corpus@<the same version>`. The release
  workflow publishes it with npm trusted publishing and provenance, no token, once the package is set up for it.
- `packaging/homebrew/` holds the Homebrew formula as a template (a launcher over `uvx`, not a source build) and
  `render.py`, which fills in a release's version and tarball digest. The tap repository does not exist yet.
- For a plain `vX.Y.Z` tag the release workflow drafts a GitHub Release whose notes are that version's section of this
  file (`.github/scripts/changelog-section.sh`); it pushes nowhere. A person publishes the draft, and the workflow never
  does. It attaches the rendered formula only when the repository variable `ATTACH_HOMEBREW_FORMULA` is `true`, and the
  Claude Desktop bundle only when `ATTACH_MCPB_BUNDLE` is, so the first release has neither.
- `packaging/mcpb/` builds the Claude Desktop bundle (`.mcpb`, a `uv` bundle that installs the pinned engine;
  `build.py` prints its SHA-256). Whether Claude Desktop runs a `uv` bundle has not been checked yet.

Distribution and checks

- Wheels are built for Linux (x86_64, aarch64), macOS on Apple silicon and Windows x64, each smoke-tested on a clean
  runner. There is a Docker image, and a release workflow that publishes to PyPI on a `v*` tag and to TestPyPI on a
  manual run, through trusted publishing. The wheels need Python 3.11 or newer (`requires-python`); on a machine with an
  older Python, `uvx --python 3.12 engineering-corpus demo` asks uv for a newer one. The macOS wheel is built on a
  `macos-15` runner with a deployment target of macOS 11.0, so its tag is `macosx_11_0_arm64`, the tag the release check
  requires.
- A manual run of the release workflow ends with the install a user would type, run against what that run published to
  TestPyPI. On a fresh Linux runner with an empty uv cache it waits until TestPyPI's simple index serves the wheel the
  run built, then runs `uvx engineering-corpus==<version> --version` and `demo` pinned to that version. It fails when
  the program that ran is not that version, when the demo is the placeholder's or misses a sample file, or when a
  dependency came from TestPyPI. No publish job waits for it, and a tag run skips it.
- `.github/scripts/check-placeholder-yanked.py` checks on PyPI that the 0.0.1 placeholder is yanked and the release is
  not: a machine with no wheel of the release (an Intel Mac, Alpine) would otherwise resolve the placeholder.
- Seed queries and `corpus eval` (Recall@20, nDCG@10, MRR) have a CI gate: ranking changes must not lower Recall@20 or
  nDCG@10. A benchmark harness compares the server's answers with other tools' recorded answers.
- The repository has an MIT license, a security policy, issue forms and a pull request template. `CONTRIBUTING.md` says
  that outside pull requests are welcome, that there is no CLA, and how to build, test and pass the eval gate;
  `CODE_OF_CONDUCT.md` is the Contributor Covenant 2.1. `ARCHITECTURE.md` and `LICENSING.md` each have their list of
  cites in `docs/sources/`. Tests keep the pages true: the README links the contribution pages, their commands are the
  ones CI runs, every cited file and line exists, and the public pages carry no internal notes.

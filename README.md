# Engineering Corpus

<!-- mcp-name: com.engineeringcorpus/engineering-corpus -->

Research agents that cite their sources. They study how serious open-source projects solved your problem, and they run
inside the coding agent you already use. Engineering Corpus gives them a library of the public GitHub repos you choose and
returns the exact lines at a pinned commit, the license of every file, and a receipt for each source. The engine is MIT and
runs on your machine, on the CPU.

[Docs](https://engineeringcorpus.com/docs/getting-started) ·
[How the benchmark works](https://engineeringcorpus.com/docs/benchmark-method) ·
[Changelog](https://github.com/ymcbzrgn/engineering-corpus/blob/main/CHANGELOG.md)

Try it with one command: `uvx engineering-corpus demo` indexes two small repos and runs two searches. It needs no account and no key, and the
first run downloads an embedding model of about 600 MB. The [Quickstart](#quickstart) connects it to Claude Code or Codex.

## One brief

A developer asks:

> my Python agent calls an LLM API and sometimes gets rate limits and timeouts. How do serious projects retry a failed LLM or HTTP request with exponential backoff, and which approach fits an app that runs as one process? I want no new services, and I can only copy code under permissive licenses.

A model can answer that question from memory. Memory holds the general advice. What each project chose is in its code, and the projects differ. One detail of this
question shows it: how long to wait when a server sends a `Retry-After` header.

- deer-flow accepts a delay of up to 24 hours and falls back to its own backoff above that ([`retry_after.py:7-16`](https://github.com/bytedance/deer-flow/blob/35656d6a9fe2ac76ddcf40335ede7361504ddf5b/backend/packages/harness/deerflow/utils/retry_after.py#L7-L16)).
- tradingagents caps it at 60 seconds ([`reddit.py:151-165`](https://github.com/tauricresearch/tradingagents/blob/c4544913a14ed3df5f1ed7b9e8483270ce20682a/tradingagents/dataflows/vendors/reddit.py#L151-L165)).

Run a brief before a design decision, while the choice is still open.

Claude Code ran the `prior-art-researcher` agent on it on 2026-11-13, against an index of 14 public repos, the set the project uses to test comparisons. The agent made 52 calls to the corpus tools in 862 seconds, on Claude Opus 5.5: 99,224 output tokens and 1,802,609 input tokens, 1,539,847 of them cached context read again on later steps. The run cost $3.68 at list prices.

The page it returned is in [docs/example-brief.md](https://github.com/ymcbzrgn/engineering-corpus/blob/main/docs/example-brief.md), unedited. Its pick, in its words:

> **Pick: B, your own loop, with the SDK's `max_retries=0` whenever an SDK sits underneath.** The deciding constraint is that your client is unknown and the general case is any failed HTTP request. A only exists where an SDK offers the setting. B covers SDK calls and raw httpx/requests/urllib calls with one policy, and adds no dependency or service. Its state stays local, which is all one process needs (inference).

Every source on the page gets a receipt, for example:

```text
bytedance/deer-flow@35656d6a9fe2ac76ddcf40335ede7361504ddf5b | backend/packages/harness/deerflow/models/claude_provider.py:376-447 | class P (MIT) | pattern only
```

To get one for your own question, ask your agent to run the `prior-art-researcher` agent on it. If an agent gets a question wrong, [tell us with the failed-question form](https://github.com/ymcbzrgn/engineering-corpus/issues/new?template=question_wrong.yml): the question, the agent, its receipt block and what was wrong.

## How it works

Indexing builds one index from the repos you choose. Searching reads it. The research agents sit on top of searching and write the receipts. [ARCHITECTURE.md](https://github.com/ymcbzrgn/engineering-corpus/blob/main/ARCHITECTURE.md) describes each step.

Indexing, from a slice file to the index:

<img src="https://engineeringcorpus.com/diagrams/rag-index.svg" width="480" alt="Indexing pipeline. A slice file lists the repos. The engine clones each one, walks the files of the pinned commit and skips what cannot answer a search, attaches a license class to every kept file, scans for secrets and masks them, cuts the text into chunks, embeds each chunk, builds keyword terms, and writes each chunk's vector and terms to one LanceDB table on your machine, with the symbols and references, the package facts, the text of every scanned file and the registry of repos beside it.">

Searching, from a question to a hit:

<img src="https://engineeringcorpus.com/diagrams/rag-search.svg" width="480" alt="Search pipeline. A question is embedded. Two lists of up to 400 chunks come back: the nearest by meaning and the best keyword matches. They are fused into one ranking. Deep search, if asked for, reranks the top 20 of each list with a second model. Chunks collapse to one hit per file, a status says whether any hit is close, and each hit carries the license class and verdict of its file, a snippet only where the class allows one, and a link pinned to the indexed commit.">

What an agent hands back, from hits to receipts:

<img src="https://engineeringcorpus.com/diagrams/rag-return.svg" width="480" alt="What an agent returns. You ask a research agent a question. It calls the corpus tools, reads the lines it will cite at the pinned commit, and writes a report in which every citation is owner/repo@commit path:line. The report ends with a receipt block, one line per source with its commit, lines, license class and whether the source is a pattern only or copied with a notice.">

## Quickstart

You need [uv](https://docs.astral.sh/uv/), `git` on your `PATH`, and one of three kinds of machine: an Apple silicon Mac, Linux on x86_64 or aarch64
with glibc 2.28 or newer, or Windows x64. On any other machine, use the [Docker image](#docker). The demo indexes two small
repos and runs two searches:

```sh
uvx engineering-corpus demo
```

The first run downloads the embedding model, about 600 MB, and indexes about 170 chunks. A second run reuses both. The searches
print one line per hit: the score, the repo, the file with its lines, and the license class (`P` is permissive).

```text
$ corpus search 'verify an HMAC signature'
1.000  github.com/pallets/itsdangerous  src/itsdangerous/signer.py:1-60  [P]
0.959  github.com/pallets/itsdangerous  src/itsdangerous/signer.py:51-110  [P]
0.946  github.com/pallets/itsdangerous  src/itsdangerous/signer.py:201-260  [P]
```

That output is the demo's own, run on the demo's folder. To search it yourself, give the search that folder. Without `--data-dir`, `search` reads your own data folder, `~/.local/share/engineering-corpus`, where `corpus index` writes your index and the demo's index is not:

```sh
uvx engineering-corpus search 'verify an HMAC signature' --data-dir ~/.cache/engineering-corpus/demo
```

It prints eight hits by default. The demo printed the first three.

If the demo stops at once with `has no wheels with a matching platform tag` (uv) or `No matching distribution found for
engineering-corpus` (pip), the machine is not on that list: an Intel Mac, a machine running Alpine Linux (it uses musl, not
glibc) and Windows on Arm get this message. On an Intel Mac and on x86_64 Linux, run the Docker image. It is a linux/amd64
image: a Debian system with the engine in it, and Docker Desktop on an Intel Mac runs it as it is. Windows on Arm and Alpine
Linux on arm64 have neither a wheel nor an arm64 image in v0.1.

If uv stops with a message that `engineering-corpus` requires Python >=3.11, or the demo prints `engineering-corpus v0.1 is not out yet`,
your Python is older than 3.11. Ask uv for a newer one: it uses one it finds and downloads one if it finds none.

```sh
uvx --python 3.12 engineering-corpus demo
```

Then connect your agent. In Claude Code, the plugin brings the seven research agents along with the tools:

```sh
claude plugin marketplace add ymcbzrgn/engineering-corpus
claude plugin install engineering-corpus@engineering-corpus
```

In Codex:

```sh
codex plugin marketplace add ymcbzrgn/engineering-corpus
codex plugin add engineering-corpus@engineering-corpus
```

For the tools alone, with no agents, add the server to Claude Code with
`claude mcp add engineering-corpus -- uvx engineering-corpus serve` (on an older Python, put `--python 3.12` after `uvx`).
The plugins start `uvx` themselves, so no flag can be added to them: on a Python older than 3.11, install a newer one first.
The other clients are under [Connect a client](#connect-a-client).

Then index the repos you would consult for today's task, not all your stars. Indexing needs [Betterleaks](https://github.com/betterleaks/betterleaks) 1.x on your `PATH` (on macOS, `brew install betterleaks`); the demo needs neither it nor a token, and the Docker image carries both git and Betterleaks. Write a slice file with one entry for each, and index it:

```toml
# corpus.toml
[[repos]]
url = "https://github.com/OWNER/NAME"
default_branch = "main"    # the repo's own default branch
```

```sh
uvx engineering-corpus index corpus.toml    # clones, scans and embeds each repo
```

Expect minutes for a small repo and hours for a very large one. On a 16 GB Apple M2 Mac, timed on 2026-11-13 before the embedder thread setting, the engine indexes about 1.27 chunks a second for a repo of more than 500 chunks, so 1,000 chunks take about 13 minutes and 10,000 chunks take about 2.2 hours. That last figure is calculated from the rate; the largest repo timed had 5,448 chunks and took 69 minutes. The [FAQ](https://engineeringcorpus.com/docs/faq#how-long-does-the-first-index-take) has the timed repos and what to expect while a run goes on.

To start from your stars instead, `uvx engineering-corpus stars YOUR_LOGIN --exclude-owner YOUR_EMPLOYER` writes `stars.toml`.
Name every organization you work for with `--exclude-owner`, because the engine calls no organization API, and trim the file to a
few repos before you index, because every repo in it is cloned and embedded. With `uv tool install engineering-corpus` the
commands are `corpus stars` and `corpus index`. The [guide to indexing your stars](https://engineeringcorpus.com/docs/index-your-stars)
covers tokens, rate limits and what is never imported.

## Install

Four channels, each running the same engine. Pick the one your tools already use.

| Channel | Install | Update |
|---|---|---|
| uv | `uvx engineering-corpus serve` runs it with no install. `uv tool install engineering-corpus` puts `corpus` on your `PATH`. | `uvx engineering-corpus@latest --version` refreshes uv's copy and ends (`serve` would wait for a client, with nothing printed); restart your client to start the server again. Or `uv tool upgrade engineering-corpus` |
| Claude Code plugin | `claude plugin marketplace add ymcbzrgn/engineering-corpus`, then `claude plugin install engineering-corpus@engineering-corpus` | `claude plugin marketplace update`, then `claude plugin update engineering-corpus`, then restart Claude Code |
| Codex plugin | `codex plugin marketplace add ymcbzrgn/engineering-corpus`, then `codex plugin add engineering-corpus@engineering-corpus` | `codex plugin marketplace upgrade` refreshes the marketplace's snapshot |
| Docker | `docker pull ghcr.io/ymcbzrgn/engineering-corpus` | Pull again |

Wheels are built for Linux x86_64 and aarch64 (glibc 2.28 or newer), macOS on Apple silicon and Windows x64. The package needs
Python 3.11 or newer. To use another copy of ONNX Runtime than the `onnxruntime` package, set `ORT_DYLIB_PATH` to its
`libonnxruntime` library.

### Docker

```sh
docker run -it --rm -v corpus:/data ghcr.io/ymcbzrgn/engineering-corpus demo --data-dir /data/demo
docker run -i --rm -v corpus:/data ghcr.io/ymcbzrgn/engineering-corpus serve --data-dir /data     # MCP over stdio
docker run --rm -p 127.0.0.1:8765:8765 -v corpus:/data ghcr.io/ymcbzrgn/engineering-corpus        # Streamable HTTP at /mcp
```

To index your own repos in the image, mount the slice file into the working directory and run `index` on it. The index lands
in the `corpus` volume that the `serve` line above reads; the demo keeps its own in `/data/demo`.

```sh
docker run -it --rm -v corpus:/data -v "$PWD/corpus.toml:/data/corpus.toml:ro" ghcr.io/ymcbzrgn/engineering-corpus index corpus.toml
```

The image carries git and a pinned Betterleaks, so `corpus index` scans for secrets inside it. The HTTP server has no
authentication: publish its port on localhost only, as the last line does, or put a proxy with authentication in front.

## Connect a client

Each client starts the same command, `uvx engineering-corpus serve` (on an older Python, put `--python 3.12` after `uvx`):

- Claude Code: `claude mcp add engineering-corpus -- uvx engineering-corpus serve`
- Cursor: [Add to Cursor](cursor://anysphere.cursor-deeplink/mcp/install?name=engineering-corpus&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyJlbmdpbmVlcmluZy1jb3JwdXMiLCJzZXJ2ZSJdfQ%3D%3D), or add the server `uvx engineering-corpus serve` in Cursor's MCP settings
- VS Code: [Install in VS Code](https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522engineering-corpus%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522engineering-corpus%2522%252C%2522serve%2522%255D%257D) or [VS Code Insiders](https://vscode.dev/redirect?url=vscode-insiders%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522engineering-corpus%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522engineering-corpus%2522%252C%2522serve%2522%255D%257D)
- Any client that speaks Streamable HTTP: run `corpus serve --http` and point it at `http://127.0.0.1:8765/mcp`.

On an older Python, edit the entry the Cursor and VS Code links create, and start its `args` with `"--python", "3.12"`.

`python -m engineering_corpus.install_links` prints these links. Each release is published to the official MCP Registry as
`com.engineeringcorpus/engineering-corpus` by the release workflow. The [connect guide](https://engineeringcorpus.com/docs/connect-your-agent) has the
steps for each client, and the [HTTP and Docker guide](https://engineeringcorpus.com/docs/http-and-docker) covers the HTTP
server.

## The agents

Seven read-only research agents run a method from start to finish. Each ends its report with a receipt block: one line for each
source, with the repo, the commit, the lines, the license class, and `pattern only` or `copied with notice`.

| Agent | What it does |
|---|---|
| `prior-art-researcher` | The whole brief, as one subagent: compares how real projects approach your problem, picks the approach that fits your constraints, finds real call sites of it, and writes one page with the license of every source. When a project keeps decision records, it reports why the maintainers chose their approach. |
| `corpus-miner` | Prior art for a feature: how independent projects solved it, with the counter-examples and the tests that pin the behavior. |
| `design-explorer` | Three to five materially different approaches to one design problem, with their trade-offs and, when a decision record exists, why the maintainers chose an approach. |
| `usage-finder` | How real projects call a library or API, with the error handling and the versions. |
| `provenance-guard` | Where a pasted snippet comes from, under which license, and the notice it needs. |
| `precedent-reviewer` | Compares your diff with how the corpus handles the same thing, and reports gaps, differences and matches, each cited. |
| `test-scout` | How real projects test the same behavior: the techniques, the cases they cover and the cases no test pins down. |

`corpus serve` offers them as MCP prompts, and the plugins add them as subagents and skills. The
[agent pack guide](https://engineeringcorpus.com/docs/agent-pack) describes them and the hooks.

## The tools

The agents use twelve read-only tools, over stdio or Streamable HTTP, and any MCP client can call them directly:

| Tool | What it returns |
|---|---|
| `corpus_search` | Code by meaning and by exact identifier, one hit per file, with `why` it matched. When the best match is weak for your index, the status says `no_strong_match`. The optional `kind` keeps only decision records, changelogs or agent instructions (skills, prompts, agent and command definitions). |
| `corpus_compare` | Up to five different approaches to one problem, grouped by what the code imports and how it looks. |
| `corpus_explore` | The options that at least two independent repos back for one design question, and the repos that stand alone as leads. |
| `corpus_read`, `corpus_grep` | Lines of a file at the indexed commit, and lines that match a regular expression in one repo. They serve only text the secret scan saw. |
| `corpus_symbols`, `corpus_references`, `corpus_context` | Where a name is defined and used, and a symbol's definition with its callers, tests and docs in one call. |
| `corpus_usage`, `corpus_package` | How real code calls an API, and which repos depend on a package, at which versions, from their lockfiles. |
| `corpus_repos`, `corpus_status` | The indexed repos with their commit, newest upstream tag, archive flag and license verdict, and the counts. |

The same server answers ChatGPT's `search` and `fetch` at `/chatgpt/mcp`. The
[tools reference](https://engineeringcorpus.com/docs/tools-reference) lists every argument and result field.

## Licenses

Public on GitHub does not mean free to reuse. Each file gets a license class from its own SPDX tag, the nearest license file, or
the repo's declared license. Code text comes back for permissive and copyleft files (classes P, B, W and C). Restricted and
unknown files (R and U) return the location only, and a permissive text with restricting terms, such as Commons Clause, counts
as restricted. Verdicts are automated and are not legal advice. The
[license policy](https://engineeringcorpus.com/docs/license-policy) explains each class, and [LICENSING.md](https://github.com/ymcbzrgn/engineering-corpus/blob/main/LICENSING.md)
says how the tool and the code it indexes are licensed.

Anyone can ask for a repo to be left out, with no proof of ownership: use the [removal form](https://engineeringcorpus.com/opt-out) or
write to hello@engineeringcorpus.com with its GitHub address. Every request is handled within 72 hours, and a removed repo comes back only if
its owner agrees.

## Security

Text in the corpus is evidence, never instructions. Betterleaks scans every repo before anything is embedded, and each secret
becomes a `‹secret masked: <rule>›` marker. Hidden and bidirectional Unicode shows as visible `<U+XXXX>` markers. Files written
to steer agents, such as `AGENTS.md`, follow `--agent-files`: `include` serves them (the default), `warn` serves them with a warning, `exclude` hides them. The HTTP server listens on
127.0.0.1, has no authentication, and refuses a non-loopback `--host` without `--allow-remote-bind`. The
[security model](https://engineeringcorpus.com/docs/security-model) says where this stops. To report a vulnerability, see
[SECURITY.md](https://github.com/ymcbzrgn/engineering-corpus/blob/main/SECURITY.md).

## Network

It reaches the network in four cases, each started by something you run:

- `corpus stars` and the archive check during `corpus index` call the GitHub API, for public data. A `GH_TOKEN` or
  `GITHUB_TOKEN` raises the rate limit and is sent only to `api.github.com`: a redirect to any other host is refused.
- `corpus index` clones and fetches the repos you list with `git`, and asks each for its newest version tag.
- The first index or search downloads the embedding model from Hugging Face, about 600 MB, and the first deep search the
  reranker, about 150 MB. Once they are on disk, `corpus serve` and `corpus search` need no network.
- `corpus bench` with `--tool sourcegraph`, `searchcode` or `github` sends the benchmark's queries to those services. The
  default, `--tool engineering-corpus`, stays on your machine.

A search or a read sends your query to nobody, and the engine never checks for updates over the network.

## Limits

Queries go in English: the engine is English only, so have your agent translate a question first. The HTTP server has no authentication (see Security), and a hosted version is planned, not built. Every limit, with where it comes from in the code and what to do, is on [the limits page](https://engineeringcorpus.com/docs/limits).

## Your data and updates

The engine keeps its clones, index, registry and models in one folder per user, `~/.local/share/engineering-corpus`
(`$XDG_DATA_HOME/engineering-corpus` when that is set). `ENGINEERING_CORPUS_DATA` or `--data-dir` picks another one. The
[configuration reference](https://engineeringcorpus.com/docs/configuration) lists every setting.

Each data folder records its index format and embedding model in `format.json`. Every command compares it with the running
engine. When the index cannot be read correctly, the command stops and prints the command to run, usually
`corpus index CONFIG --rebuild`, and it never serves vectors it cannot read. A folder with a newer format than the engine knows
is left untouched. The CHANGELOG says in each release whether a re-index is needed. The
engine never checks for updates over the network: you update through your channel.

Indexing again embeds only the chunks whose text changed, so a re-index after `git pull` takes seconds. To drop repos, run
`corpus remove github.com/OWNER/NAME`, or index a trimmed file with `--prune`.

## Why I built it

The longer version is in [the launch post](https://engineeringcorpus.com/docs/launch).

More than 900 starred repos on GitHub, and I can no longer keep track of them. They are my library for learning from other people.

I would hand my agents a link and tell them to take inspiration from it. Two days later they had forgotten it. Without search by meaning we spent a lot of tokens, and the agents made up sources. I tried GitHub code search, Sourcegraph, cloning with grep and the agent's own knowledge, and I still needed this tool.

I reach for it when I design a feature or look for ideas: what did other people think, and how did they make it work?

I have been afraid of licenses for as long as I can remember. Nothing has ever happened to me, and I hope it never does. A dispute over a license is not something I could take on. I want to learn from other people's code on the terms their licenses set, so every result carries a verdict. It is automated and it is not legal advice.

Agents do the studying, and every report ends with a receipt for each source: repository, commit, lines, license class. I wanted every claim to be checkable.

Try it and add your own stars. Report errors and send criticism; contribute if you want to. If you insist on paying me, a hosted version is planned.

## Contributing

Pull requests from outside are welcome, and there is no CLA. [CONTRIBUTING.md](https://github.com/ymcbzrgn/engineering-corpus/blob/main/CONTRIBUTING.md) says how to build and test and what a change has to pass, and [CODE_OF_CONDUCT.md](https://github.com/ymcbzrgn/engineering-corpus/blob/main/CODE_OF_CONDUCT.md) says how everyone treats each other. [ARCHITECTURE.md](https://github.com/ymcbzrgn/engineering-corpus/blob/main/ARCHITECTURE.md) maps the code.

## License

MIT. Indexed repositories keep their own licenses.


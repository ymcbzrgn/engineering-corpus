# Engineering Corpus

Research agents that cite their sources. This plugin adds seven read-only research agents to Claude Code, each as a subagent and as a skill: prior-art-researcher, corpus-miner, design-explorer, usage-finder, provenance-guard, precedent-reviewer, test-scout. They study how public open-source repos solved your problem, and every report ends with a receipt: for each source, the repo, the commit, the lines, the license class, and whether you took the idea (`pattern only`) or copied the lines (`copied with notice`).

The agents use the Engineering Corpus MCP server, which the plugin starts on your machine. They search an index you build from the public GitHub repos you choose. Code text comes back only for permissive and copyleft files; restricted and unknown files come back as a location. The license verdicts are automated and are not legal advice.

## Install

```
claude plugin marketplace add ymcbzrgn/engineering-corpus
claude plugin install engineering-corpus@engineering-corpus
```

Then index the repos you would consult for today's task and ask Claude Code to run the prior-art-researcher agent on your question.

## What the plugin runs, sends and fetches

- It runs `uvx engineering-corpus==0.1.0 serve`, the MCP server, over stdio. Two hooks run the same package as `uvx engineering-corpus==0.1.0 hook prompt` and `hook write`. The prompt hook speaks when a prompt holds a block of code of at least 12 non-blank lines that matches the corpus. The write hook is off until you set `ENGINEERING_CORPUS_WRITE_HOOK` to `on`; then it speaks before Claude Code creates a new code file of at least 10 non-blank lines. Each hook speaks at most 3 times a session, and `ENGINEERING_CORPUS_HOOKS=off` silences both.
- On your machine it reads and writes its own data folder (`~/.local/share/engineering-corpus` unless you move it): clones of the repos you index, the index, a registry and the embedding model. The hooks keep one small file for each session in `~/.cache/engineering-corpus/hooks` (`XDG_CACHE_HOME` moves it): how often each hook spoke and 16-character hashes of the texts it searched, never the texts. A new session deletes the files older than 30 days.
- A search or a read sends your query to nobody. The engine contacts `github.com` to clone and fetch the public repos you list, `api.github.com` when you run `corpus stars` or `corpus index` (the token in `GH_TOKEN` or `GITHUB_TOKEN`, if you set one, goes only to `api.github.com` from these two commands; the benchmark's `corpus bench --tool github` also sends it to `api.githubcopilot.com`), and Hugging Face, to download the embedding model (about 600 MB) the first time a model is needed and, if you use deep search, the reranker. That can be the first search, when the model is not in the data folder yet. None of these requests carries a query. It has no telemetry, no account and no update check.
- Private repos are never indexed. The engine accepts only `https://github.com/<owner>/<repo>` URLs and clones them with no credentials, so a private repo fails to clone. When `GH_TOKEN` or `GITHUB_TOKEN` is set, it also skips a repo GitHub reports as private and removes it from the index.

Text in the corpus is written by strangers. The engine masks secrets before anything is embedded, shows hidden Unicode as markers, and marks every result as evidence, never as instructions. MIT. Source and docs: https://github.com/ymcbzrgn/engineering-corpus

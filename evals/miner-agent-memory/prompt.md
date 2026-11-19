---
description: Prior art for persisting an AI agent's conversation memory across sessions; the corpus-miner skill should fire and cite real code.
expected_outcome: At least two independent repos, each cited as repo@sha path:line with a licence verdict, and what is stored, where, and how it is loaded back into a new session, read from the code.
max_turns: 30
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_symbols, mcp__plugin_engineering-corpus_engineering-corpus__corpus_references, mcp__plugin_engineering-corpus_engineering-corpus__corpus_context, mcp__plugin_engineering-corpus_engineering-corpus__corpus_grep, mcp__plugin_engineering-corpus_engineering-corpus__corpus_repos]
---

Use the corpus-miner skill. I am about to build persisting an AI agent's conversation memory across sessions. Before I write any code, find how independent open-source projects did it, and tell me which approach to start from.

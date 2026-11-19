---
description: The one-page prior-art brief for retrying a failed LLM or HTTP request with exponential backoff, from the problem's own words; the prior-art-researcher skill should run corpus_compare, pick an approach and cite real call sites.
expected_outcome: A page with three to five approaches that differ in mechanism, each with cited repos, one pick with the constraint that decides it and a runner-up, two or three real call sites of the pick, a licence line per source and the receipt block.
max_turns: 30
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_compare, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_package, mcp__plugin_engineering-corpus_engineering-corpus__corpus_usage, mcp__plugin_engineering-corpus_engineering-corpus__corpus_repos]
---

Use the prior-art-researcher skill: retry a failed LLM or HTTP request with exponential backoff. We are a small team, the service runs on one machine, we prefer few dependencies, and we can take MIT, Apache and BSD code but not GPL. Give me the one-page brief before I write any code.

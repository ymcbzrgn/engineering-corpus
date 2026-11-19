---
description: How open-source projects test retrying a failed LLM or HTTP request with exponential backoff; the test-scout skill should find their tests, group them by technique and list the cases nobody pins down.
expected_outcome: Two to four ways of testing that differ in technique, each with the set-up, the cases it covers and cited test files, then a checklist of cases and the traps of time, order, network and randomness, and the receipt block.
max_turns: 30
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_context, mcp__plugin_engineering-corpus_engineering-corpus__corpus_references, mcp__plugin_engineering-corpus_engineering-corpus__corpus_symbols, mcp__plugin_engineering-corpus_engineering-corpus__corpus_grep, mcp__plugin_engineering-corpus_engineering-corpus__corpus_repos]
---

Use the test-scout skill: retrying a failed LLM or HTTP request with exponential backoff. Before I write my tests, show me how real projects test it.

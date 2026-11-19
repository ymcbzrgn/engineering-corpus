---
description: The one-page prior-art brief for a compare problem, asked of the prior-art-researcher agent through the Agent tool as a user runs it (O28, the A/B of two definitions of the agent). Both arms run this same case.
expected_outcome: A page with three to five approaches that differ in mechanism, each with cited repos, one pick with the constraint that decides it and a runner-up, two or three real call sites of the pick, a licence line per source and the receipt block.
max_turns: 30
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_compare, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_package, mcp__plugin_engineering-corpus_engineering-corpus__corpus_usage, mcp__plugin_engineering-corpus_engineering-corpus__corpus_repos, Agent]
---

Use the Agent tool to run the prior-art-researcher agent from the engineering-corpus plugin, and give me its page as it comes back: validate and parse an LLM's structured JSON output against a schema. We are a small team, the service runs on one machine, we prefer few dependencies, and we can take MIT, Apache and BSD code but not GPL. Give me the one-page brief before I write any code.

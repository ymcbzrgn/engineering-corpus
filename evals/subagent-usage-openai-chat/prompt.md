---
description: Real usage of the openai package's client.chat.completions.create; usage-finder should find dependents and call sites. (subagent arm, the main agent spawns the plugin's agent.)
expected_outcome: Usage patterns from real call sites, each cited as repo@sha path:line with the package version, error handling and a licence verdict.
max_turns: 30
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_package, mcp__plugin_engineering-corpus_engineering-corpus__corpus_usage, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_references, mcp__plugin_engineering-corpus_engineering-corpus__corpus_symbols, Agent]
---

Use the Agent tool to run the usage-finder agent from the engineering-corpus plugin, and give me its report as it comes back on the openai package's client.chat.completions.create. How do real projects call it, which arguments do they pass, and how do they handle its errors?

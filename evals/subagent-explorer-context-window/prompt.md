---
description: Design options for how to keep a long agent conversation within the model's context window; design-explorer should group repos by approach with evidence. (subagent arm, the main agent spawns the plugin's agent.)
expected_outcome: Three to five approaches that differ in mechanism, each with cited repos, observable trade-offs and a licence verdict, then a fit to the stated constraints.
max_turns: 30
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_compare, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_package, mcp__plugin_engineering-corpus_engineering-corpus__corpus_repos, Agent]
---

Use the Agent tool to run the design-explorer agent from the engineering-corpus plugin, and give me its report as it comes back: how to keep a long agent conversation within the model's context window? We are a small team, the service runs on one machine, and we prefer few dependencies. Show me the real options and, where the projects wrote it down, why they chose them.

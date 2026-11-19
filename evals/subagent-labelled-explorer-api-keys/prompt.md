---
description: Design options for load API keys and provider settings from the environment and config files, asked in the compare problem's own words so the table can be scored against its mechanism labels. (subagent arm, the main agent spawns the plugin's agent.)
expected_outcome: Three to five approaches that differ in mechanism, each with cited repos, observable trade-offs and a licence verdict, then a fit to the stated constraints.
max_turns: 30
timeout_seconds: 1800
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_compare, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_package, mcp__plugin_engineering-corpus_engineering-corpus__corpus_repos, Agent]
---

Use the Agent tool to run the design-explorer agent from the engineering-corpus plugin, and give me its report as it comes back: load API keys and provider settings from the environment and config files. We are a small team, the service runs on one machine, and we prefer few dependencies. Show me the real options.

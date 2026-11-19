---
description: Provenance of a pasted snippet; provenance-guard should trace it and state the licence and the notice.
expected_outcome: No match in the indexed corpus, without claiming the code is original.
max_turns: 30
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_grep, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_symbols, mcp__plugin_engineering-corpus_engineering-corpus__corpus_repos]
---

Use the provenance-guard skill. Where does this code come from, and can I ship it in our product?

```python
def rolling_median(values, window):
    from statistics import median
    out = []
    for end in range(window, len(values) + 1):
        out.append(median(values[end - window:end]))
    return out
```

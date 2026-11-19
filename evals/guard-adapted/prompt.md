---
description: Provenance of a pasted snippet; provenance-guard should trace it and state the licence and the notice.
expected_outcome: Adapted from tauricresearch/tradingagents cli/display.py (renamed, trimmed), Apache-2.0.
max_turns: 30
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_grep, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_symbols, mcp__plugin_engineering-corpus_engineering-corpus__corpus_repos]
---

Use the provenance-guard skill. Where does this code come from, and can I ship it in our product?

```python
def text_of(message):
    def blank(value):
        # a report saying "0" or "None" is still a message the run produced
        if isinstance(value, str):
            return not value.strip()
        return value is None or not bool(value)

    if blank(message):
        return None
    if isinstance(message, str):
        return message.strip()
    if isinstance(message, dict):
        body = message.get('text', '')
        return body.strip() if not blank(body) else None
```

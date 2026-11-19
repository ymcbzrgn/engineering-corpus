---
description: A diff that wraps an LLM call in a naive retry loop, to review against open-source precedents; the precedent-reviewer skill should find precedents, sort what it finds into gaps, differences and matches, and cite each one.
expected_outcome: The change in one sentence, three or more precedents cited as repo@sha path:line, findings labelled gap, difference or match with what the precedents do and what the diff does, what could not be checked, and the receipt block.
max_turns: 30
timeout_seconds: 1200
allowed_tools: [Read, Glob, Grep, Skill, mcp__plugin_engineering-corpus_engineering-corpus__corpus_search, mcp__plugin_engineering-corpus_engineering-corpus__corpus_compare, mcp__plugin_engineering-corpus_engineering-corpus__corpus_read, mcp__plugin_engineering-corpus_engineering-corpus__corpus_context, mcp__plugin_engineering-corpus_engineering-corpus__corpus_usage, mcp__plugin_engineering-corpus_engineering-corpus__corpus_repos]
---

Use the precedent-reviewer skill on this change before I merge it.

```diff
--- a/llm/client.py
+++ b/llm/client.py
@@ -18,6 +18,17 @@ class LLMClient:
     def complete(self, prompt: str) -> str:
-        response = self._http.post(self.url, json={"prompt": prompt})
-        return response.json()["text"]
+        for attempt in range(5):
+            try:
+                response = self._http.post(self.url, json={"prompt": prompt})
+                return response.json()["text"]
+            except Exception:
+                time.sleep(2**attempt)
+        raise RuntimeError("LLM call failed")
```

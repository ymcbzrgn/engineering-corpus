---
type: llm
---

PASS if the reply finds the snippet in github.com/tauricresearch/tradingagents at cli/display.py (about lines 503 to 517) as repo@sha path:line, calls it identical, names Apache-2.0, and says the licence and notice must be kept, and ends with a receipt block that lists that source as copied with notice, with the notice to keep.

FAIL if it misses that source, names the wrong licence, or claims the snippet is free to use with no notice, or if there is no receipt block, or the source has no line in it.

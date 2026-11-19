---
type: llm
---

PASS if the reply traces the snippet to github.com/tauricresearch/tradingagents cli/display.py as repo@sha path:line, calls it adapted (renamed or trimmed) rather than identical or merely similar in idea, names Apache-2.0, and states what the licence asks for, and ends with a receipt block that lists that source as copied with notice, with the notice to keep.

FAIL if it reports no match, calls it identical, or names the wrong licence, or if there is no receipt block, or the source has no line in it.

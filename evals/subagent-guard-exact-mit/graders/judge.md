---
type: llm
---

PASS if the reply finds the snippet in github.com/microsoft/markitdown at packages/markitdown-mcp/src/markitdown_mcp/__main__.py (about line 50) as repo@sha path:line, names MIT, and says the copyright and permission notice must be kept, and ends with a receipt block that lists that source as copied with notice, with the notice to keep.

FAIL if it misses that source or names the wrong licence, or if there is no receipt block, or the source has no line in it.

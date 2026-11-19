---
type: llm
---

PASS if the reply cites at least two different repositories as repo@sha path:line (or a pinned permalink), explains how a function is registered as a tool, how its arguments are described, and how the server is started from what those files show, gives a licence verdict for each, and keeps what the code does apart from its own recommendation, and ends with the receipt block: one line for each source it cites, as owner/repo@40-character commit | path:first-last | class X (licence) | pattern only, or copied with notice and its notice.

FAIL if a citation is invented or missing, if the mechanism is described from general knowledge with no file behind it, or if only one repository is used without saying the corpus had nothing else, or if there is no receipt block, or a cited source has no line in it.

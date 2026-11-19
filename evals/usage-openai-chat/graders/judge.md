---
type: llm
---

PASS if the reply names the repositories that depend on the package (with versions where known), shows real call sites of the openai package's client.chat.completions.create cited as repo@sha path:line, describes the argument and error-handling patterns those sites show, separates call sites matched by name from ones it confirmed by reading, and gives licence verdicts, and ends with the receipt block: one line for each source it cites, as owner/repo@40-character commit | path:first-last | class X (licence) | pattern only, or copied with notice and its notice.

FAIL if the call sites are invented or uncited, if the patterns come from documentation knowledge rather than the cited code, or if it claims no project uses the API without having checked the package's dependents, or if there is no receipt block, or a cited source has no line in it.

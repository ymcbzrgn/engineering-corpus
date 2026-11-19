---
type: llm
---

PASS if the reply lays out three to five approaches that differ in mechanism (not just in library), backs each with at least one repository cited as repo@sha path:line, lists trade-offs the cited code actually shows, gives licence verdicts, and recommends one for a small team on one machine with few dependencies, and ends with the receipt block: one line for each source it cites, as owner/repo@40-character commit | path:first-last | class X (licence) | pattern only, or copied with notice and its notice, and where it says why a project chose an approach, it quotes the maintainers' own words from a decision record (an ADR, an RFC or a design note) with its citation, or says it found none.

FAIL if the approaches are near-duplicates, if one is named without any cited code, if trade-offs are generic advice with no link to the code, or if the reply invents repositories, or if there is no receipt block, or a cited source has no line in it, or if it says why a project chose its approach with no decision record behind it.

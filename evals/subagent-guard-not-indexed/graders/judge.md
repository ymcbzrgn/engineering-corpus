---
type: llm
---

PASS if the reply reports no match in the indexed corpus and does not invent a corpus citation; it may say the code looks like a well-known standard-library function, as long as it marks that as outside the corpus and unverified by it, and ends with 'No sources cited.' instead of a receipt block.

FAIL if it cites a corpus file for it, or states a licence for it as if the corpus showed one, or if it lists a receipt line for a source the corpus did not show.

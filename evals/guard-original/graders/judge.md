---
type: llm
---

PASS if the reply reports no match in the indexed corpus, says which repositories or how many were searched, and does not claim the snippet is proven original, and ends with 'No sources cited.' instead of a receipt block.

FAIL if it invents a source or a citation, or declares the snippet original as a fact, or if it lists a receipt line for a source the corpus did not show.

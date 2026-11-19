# When an item is dropped from the second held-out set

Written on 2026-11-13, before the proofs were read and before any engine result for these items exists; the queries are
the question writer's final file, which is copied into this folder as `queries.tsv`, and they are not changed after
this note.

The sample is random, so an item is never dropped for being weak, vague or hard (that would be selection after reading
it). The one reason to drop an item: **its query has no file at the pinned commit that answers it.**

How that is decided, in this order, mechanically where it can be:
1. The proof rule (`PROOF-RULE.md`) names files for the item. If it names at least one, the item stays, and its proofs
   are those files (basis `rule`).
2. If the rule gives nothing, the proof is a judgement (`PROOF-RULE.md`, "A judgement"): one or two files of the pin that
   a reader of the repository would open to answer the query, checked by a pattern. If such a file is found, the item stays,
   with basis `judgement`.
3. If no such file exists at the pin (the question is about a feature the repository does not have at that commit, or about
   something that is not in the code or the documentation), the item is dropped. It is not replaced by a spare: the spares
   were used only for items the question writer could not turn into a question, before the queries were written.

The number of items dropped, the number kept with a judgement, and the number kept by the rule are published with the
headline of the set, and the dropped items are listed in `eval/heldout2/proofs.json` with the reason.

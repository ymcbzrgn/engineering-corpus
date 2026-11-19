# How the second held-out set's proof files are named

Written on 2026-11-13, before any proof was looked up and before any engine result for these items exists. The proofs are
the files that answer a query. They are named from the sampled item alone, by the rule below, and a script applies it
(`eval/heldout2_proofs.py`). Where the rule gives nothing, the proof is a judgement, written from the query and the code
at the pinned commit, and it is marked `"basis": "judgement"` so a reader can set those apart.

## An issue item

1. **The fix.** The commit that closed the issue: the `commit_id` of the issue's `closed` event. If the event has none,
   the merge commit of the earliest merged pull request whose title or body says fix, fixes, fixed, close, closes, closed,
   resolve, resolves or resolved followed by the issue's number. If neither exists, there is no fix.
2. **The files.** The files that commit added, modified or renamed (not deleted), kept when they exist at the pinned
   commit and are not: a lock file, a changelog or release-notes file (`CHANGELOG*`, `HISTORY*`, `RELEASES*`,
   `*.lock`, `package-lock.json`, `pnpm-lock.yaml`), a translation (a `locale`, `locales`, `i18n` or `translations`
   folder), a binary or an image, or a file larger than 300,000 bytes (our walker skips it).
3. **The limit.** If the fix changed more than 6 files that survive step 2, the rule gives nothing for this item (a broad
   change is not an answer to a question). If no file survives, or there is no fix, it gives nothing either.

## A documentation page item

1. The page itself.
2. Every code file the page names: each token of the page text that contains a `/` and ends in a code extension
   (`.py .ts .tsx .js .jsx .mjs .go .rs .rb .java .kt .swift .c .cc .cpp .h .cs .sh .toml .yaml .yml .json`) and is a file
   of the pinned commit, resolved from the repository root or from the page's folder; in order of first appearance,
   at most 3.

## The check, for every proof

The file exists at the pinned commit (`git cat-file -e <pin>:<path>`) and a pattern matches its text at that commit:
for a fix file, the symbol named in the first changed hunk's header (`@@ ... @@ symbol`) when the diff names one, else
nothing beyond existence; for a page, its first heading; for a code file a page names, its own file name.
A proof whose check fails is dropped, and if that leaves an item with none, the item is a judgement.

## A judgement

When the rule gives nothing, the proof is one or two files that a reader of the repository at the pin would open to
answer the query, found by reading the query and the code, checked by a pattern as above, and marked as a judgement.
A judgement is written only after the query exists, never from an engine's results, and the count of judgements is
reported with the set.

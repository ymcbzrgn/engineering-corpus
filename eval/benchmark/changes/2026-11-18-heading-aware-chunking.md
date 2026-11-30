# Heading-aware Markdown chunking: measured on 2026-11-18, not shipped

On 18 November 2026 a change to the text embedded for each Markdown chunk was measured on the tuned set and kept out of v0.1. This file records what was measured. The method page explains the gate: <https://engineeringcorpus.com/docs/benchmark-method#how-a-ranking-change-is-gated>.

## The change

Each Markdown chunk carried the headings above its first line (for example `Guide > Usage`) in the text that is embedded. That text also feeds the keyword index, so both ranked lists of the engine, the semantic one and the keyword one, saw the headings. The windows of lines were the same as before (60 lines, one every 50), and the headings counted against each chunk's token budget. A second variant, which also cut chunks at section boundaries, was planned for the case where this one passed the gate without a gain. It was not run: the rule stops at the first variant that falls.

## How it was measured

- The query set is the tuned set: the 124 queries of track A over 12 pinned repos (`eval/bakeoff_gate.toml` and `eval/bakeoff_turkish_en.toml`), which some of our ranking settings were chosen on.
- The baseline is the engine before the change, with its index. The changed engine got its own index of the same 12 repos; 12,524 chunks against 12,520, with 791 chunks embedded again.
- Both were scored with `corpus bench` on the same labels. All 124 queries were answered, with no errors.
- The rule was written down before the changed engine was recorded: any fall of Recall@20 or nDCG@10 in the mean, or in any of the four strata, by more than 1e-9, rejects the change. A change was kept only if nothing fell and it either found at least 2 more of the 143 relevant Markdown files in the first 20 results or raised the mean nDCG@10 over the 78 queries that have a Markdown relevant file by at least 0.005.

## Result

Before to after, tuned set (124 queries):

| | Recall@20 | nDCG@10 | MRR |
|---|---|---|---|
| all | 0.9534 to 0.9538 | 0.8714 to 0.8697 | 0.9946 to 0.9906 |
| config-docs (16) | 0.9070 to 0.9001 | 0.7885 to 0.7870 | 1.0000 to 1.0000 |
| how-to (85) | 0.9576 to 0.9595 | 0.8788 to 0.8771 | 0.9922 to 0.9863 |
| identifier (14) | 0.9702 to 0.9702 | 0.8981 to 0.8961 | 1.0000 to 1.0000 |
| turkish-translated (9) | 0.9702 to 0.9702 | 0.9081 to 0.9053 | 1.0000 to 1.0000 |

- nDCG@10 fell overall and in all four strata; Recall@20 fell in config-docs.
- Of the 143 relevant Markdown files (78 queries), 127 were found in the first 20 results before and 129 after; 116 and 116 in the first 10. The mean nDCG@10 over those 78 queries went from 0.8519 to 0.8500.
- The 46 queries with no Markdown relevant file fell too (nDCG@10 0.9046 to 0.9029), so the change moved other files down, not only Markdown ones. 25 queries fell singly.
- Files that no judge graded count as not relevant. Their share of the first ten results went from 9.1% to 9.6%, so some of the fall may be files that are right. No judge round was run, and the rule does not allow one to overturn a rejection afterwards.

## Outcome

The rule rejected the change, so v0.1 chunks Markdown as before. The change is not in the released code.

## What is not published

The recorded answers of the two runs and the scripts that compared them are not in this repository, so this run cannot be repeated from it. The figures above are the recorded result.

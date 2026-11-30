# The benchmark, rerunnable

The head-to-head benchmark compares our server with Sourcegraph, searchcode and GitHub code search on 133
queries over 12 pinned repositories. This folder freezes what its numbers rest on, so that anyone can check a rerun
against it. `manifest.json` holds the frozen parts, `keywords.json` the keyword form of every query.

## The numbers

Generated from `credibility.json` in this folder (every number is read from a report copied into `sources/`, with its
date and caveat), in the order the benchmark leads with: the held-out set first, the tuned numbers second, the
agent-level result third. A number that is not measured yet says what it waits for; one command,
`python -m engineering_corpus.bench.credibility`, rewrites these blocks, and a test fails when they drift.

<!-- credibility:begin held-out -->
### Held-out: 58 queries, answers recorded 2026-11-12 before any change made from them (final)

As of 2026-11-13.

Caveat: 58 queries written from the projects' issues, documentation indexes and file layouts. The answers were recorded on 2026-11-12 and graded on 2026-11-13, before any change made from these queries; their misses have fed ranking work since, so this set is spent for tuning and a later set is the check on that work. The labels are the hand-written proofs plus one grade from 0 to 3 by a Sonnet judge on each file that ours, GitHub code search and searchcode returned in their first ten; a file graded 2 or 3 is relevant. On 2026-11-26, after these numbers were published, Haiku graded all of those files again and Opus graded 214 of them: this headline keeps Sonnet's labels, and the held-out-judges headline gives how the three judges agree and the same scores under the other labels. Sourcegraph was not measured on this set. GitHub code search and searchcode look at the upstream HEAD while the labels are at the pinned commit, so a file they return that did not exist at the pin counts as not relevant (the main rule) or as relevant (the post-pin upper bound, shown for those two tools only: their score if every such file were relevant). One query's proof is gone at HEAD, so every score is also given on the 57 queries whose proofs are all there. Files no judge has graded count as not relevant. The judges graded each tool's first ten files, so unjudged@10 shows how many files in the ten that nDCG@10 and MRR read are ungraded, and unjudged@20 how many in the twenty that Recall@20 reads. Grading them could move any tool's score either way: a relevant file a tool returned raises its own score, and a relevant file only another tool returned lowers the others', because it joins the relevant set they are scored against. The robustness figures score the three tools in each of eight combinations of which tools' unjudged top-20 files are relevant (all of a tool's, or none) and say in how many ours is first. The judges are Claude models, not people (no person graded a file), and the three sources of questions are small samples, not rates.

| number | value | source |
|---|---|---|
| ours: recall@20 | 0.893 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-recall-20]/value` (2026-11-13) |
| ours: ndcg@10 | 0.800 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-ndcg-10]/value` (2026-11-13) |
| ours: mrr | 0.870 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-mrr]/value` (2026-11-13) |
| ours: unjudged@10 | 0.0% | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-unjudged-10]/value` (2026-11-13) |
| ours: unjudged@20 | 43.3% | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-unjudged-20]/value` (2026-11-13) |
| ours: queries answered | 58 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-queries-answered]/value` (2026-11-13) |
| GitHub code search keywords: recall@20 | 0.402 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-recall-20]/value` (2026-11-13) |
| GitHub code search keywords: ndcg@10 | 0.305 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-ndcg-10]/value` (2026-11-13) |
| GitHub code search keywords: mrr | 0.408 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-mrr]/value` (2026-11-13) |
| GitHub code search keywords: unjudged@10 | 11.7% | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-unjudged-10]/value` (2026-11-13) |
| GitHub code search keywords: unjudged@20 | 36.4% | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-unjudged-20]/value` (2026-11-13) |
| GitHub code search keywords: queries answered | 58 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-queries-answered]/value` (2026-11-13) |
| searchcode keywords: recall@20 | 0.369 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-recall-20]/value` (2026-11-13) |
| searchcode keywords: ndcg@10 | 0.282 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-ndcg-10]/value` (2026-11-13) |
| searchcode keywords: mrr | 0.402 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-mrr]/value` (2026-11-13) |
| searchcode keywords: unjudged@10 | 8.9% | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-unjudged-10]/value` (2026-11-13) |
| searchcode keywords: unjudged@20 | 33.1% | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-unjudged-20]/value` (2026-11-13) |
| searchcode keywords: queries answered | 58 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-queries-answered]/value` (2026-11-13) |
| queries total | 58 | `eval/benchmark/sources/held-out-score.json` `/figures[key=queries-total]/value` (2026-11-13) |
| queries with proof at head | 57 | `eval/benchmark/sources/held-out-score.json` `/figures[key=queries-with-proof-at-head]/value` (2026-11-13) |
| post-pin files | 86 | `eval/benchmark/sources/held-out-score.json` `/figures[key=post-pin-files]/value` (2026-11-13) |

The other figures of this headline, with their sources, are in `eval/benchmark/credibility.md`.
<!-- credibility:end held-out -->

<!-- credibility:begin track-a-tuned -->
### Track A: 124 repo-scoped queries, our ranking tuned on them (final)

As of 2026-11-19.

Caveat: Some ranking settings were chosen on the 124 queries over 12 repositories, so part of our score comes from the data that chose those settings. The held-out set was the check, and it is now spent for tuning. Judges graded only the first ten files of each answer, so files in ranks 11 to 20 are ungraded for every tool, and a file no judge has graded counts as not relevant. Grading them could move any tool's score either way: a relevant file a tool returned raises its own score, and a relevant file only another tool returned lowers the others', because it joins the relevant set they are scored against. unjudged@10 gives the share of a tool's top ten that is ungraded.

| number | value | source |
|---|---|---|
| ours: recall@20 | 0.953 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/metrics/recall@20` (2026-11-19) |
| ours: ndcg@10 | 0.871 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/metrics/ndcg@10` (2026-11-19) |
| ours: mrr | 0.995 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/metrics/mrr` (2026-11-19) |
| ours: unjudged@10 | 9.1% | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/unjudged_at_10` (2026-11-19) |
| GitHub code search keywords: recall@20 | 0.445 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/metrics/recall@20` (2026-11-19) |
| GitHub code search keywords: ndcg@10 | 0.431 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/metrics/ndcg@10` (2026-11-19) |
| GitHub code search keywords: mrr | 0.656 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/metrics/mrr` (2026-11-19) |
| GitHub code search keywords: unjudged@10 | 13.3% | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/unjudged_at_10` (2026-11-19) |
| searchcode keywords: recall@20 | 0.433 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/metrics/recall@20` (2026-11-19) |
| searchcode keywords: ndcg@10 | 0.417 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/metrics/ndcg@10` (2026-11-19) |
| searchcode keywords: mrr | 0.629 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/metrics/mrr` (2026-11-19) |
| searchcode keywords: unjudged@10 | 15.1% | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/unjudged_at_10` (2026-11-19) |
| sourcegraph keywords: recall@20 | 0.446 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/metrics/recall@20` (2026-11-19) |
| sourcegraph keywords: ndcg@10 | 0.434 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/metrics/ndcg@10` (2026-11-19) |
| sourcegraph keywords: mrr | 0.661 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/metrics/mrr` (2026-11-19) |
| sourcegraph keywords: unjudged@10 | 13.4% | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/unjudged_at_10` (2026-11-19) |
<!-- credibility:end track-a-tuned -->

<!-- credibility:begin agent-level -->
### Agent level, a pilot: 7 cases, one run with the pack and one without (final)

As of 2026-11-13.

Caveat: A pilot, kept small on purpose: the seven agents of the pack, one case each, run once with the pack and once without it (14 runs) on claude-sonnet-5-5 (Sonnet 5.5) on 2026-11-13. The pack is the plugin copy with plugin digest 1f0f69fb7780 and prompts digest d86c3fb91df6 (18 files, 14 prompts), against a development build of the server and the 14-repository index. The agents' prompts have been edited since, so a rerun would not give these numbers. Each run is scored by three checks: the citation form (owner/repo@commit path:line), the licence named, and a judge model's reading, three votes with the majority deciding. The two receipt checks (the receipt block, the closing line) passed in all seven runs with the pack and are left out of both arms. A source counts as verified when its commit, file and line resolve in the pinned clone. Nobody told the agents without the pack the citation form, and none of them called a corpus tool, so their score shows what the pack changes in the page; it does not show that a page written without it is wrong. The judge also failed all seven of those pages, and its rubrics ask for cited sources. Cost is at list price; a user pays it from their own limit. One run per arm per case and cases the project chose make this a sample, not a rate.

| number | value | source |
|---|---|---|
| cases | 7 | `eval/benchmark/sources/agent-level.json` `/figures[key=cases]/value` (2026-11-13) |
| agents | 7 | `eval/benchmark/sources/agent-level.json` `/figures[key=agents]/value` (2026-11-13) |
| runs | 14 | `eval/benchmark/sources/agent-level.json` `/figures[key=runs]/value` (2026-11-13) |
| both arms: cost, usd | $16.01 | `eval/benchmark/sources/agent-level.json` `/figures[key=both-arms-cost-usd]/value` (2026-11-13) |
| with: graders passed | 17 | `eval/benchmark/sources/agent-level.json` `/figures[key=with-graders-passed]/value` (2026-11-13) |
| with: graders total | 21 | `eval/benchmark/sources/agent-level.json` `/figures[key=with-graders-total]/value` (2026-11-13) |
| with: sources cited | 178 | `eval/benchmark/sources/agent-level.json` `/figures[key=with-sources-cited]/value` (2026-11-13) |
| with: sources verified | 174 | `eval/benchmark/sources/agent-level.json` `/figures[key=with-sources-verified]/value` (2026-11-13) |
| with: cost, usd | $13.54 | `eval/benchmark/sources/agent-level.json` `/figures[key=with-cost-usd]/value` (2026-11-13) |
| with: turns | 301 | `eval/benchmark/sources/agent-level.json` `/figures[key=with-turns]/value` (2026-11-13) |
| with: seconds | 7,157 s | `eval/benchmark/sources/agent-level.json` `/figures[key=with-seconds]/value` (2026-11-13) |
| with: cost per verified source | $0.08 | `eval/benchmark/sources/agent-level.json` `/figures[key=with-cost-per-verified-source]/value` (2026-11-13) |
| without: graders passed | 2 | `eval/benchmark/sources/agent-level.json` `/figures[key=without-graders-passed]/value` (2026-11-13) |
| without: graders total | 21 | `eval/benchmark/sources/agent-level.json` `/figures[key=without-graders-total]/value` (2026-11-13) |
| without: sources cited | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=without-sources-cited]/value` (2026-11-13) |
| without: sources verified | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=without-sources-verified]/value` (2026-11-13) |
| without: cost, usd | $2.47 | `eval/benchmark/sources/agent-level.json` `/figures[key=without-cost-usd]/value` (2026-11-13) |
| without: turns | 62 | `eval/benchmark/sources/agent-level.json` `/figures[key=without-turns]/value` (2026-11-13) |
| without: seconds | 1,121 s | `eval/benchmark/sources/agent-level.json` `/figures[key=without-seconds]/value` (2026-11-13) |

The other figures of this headline, with their sources, are in `eval/benchmark/credibility.md`.
<!-- credibility:end agent-level -->

<!-- credibility:begin track-b -->
### Track B: 9 cross-repo queries (final)

As of 2026-11-13.

Caveat: 9 cross-repo queries, a sample, not a rate. Each is asked across all the repositories its relevant files live in. Ours, GitHub code search and Sourcegraph are asked once across the repositories; searchcode is asked once per repository and its lists are merged by rank. Sourcegraph's query form was not recorded in full (a rate limit), so its keyword form is scored. The labels are the earlier judge rounds' grades plus one Sonnet grade for each of 57 more files. unjudged@10 and unjudged@20 show how many files in each tool's top ten and top twenty no judge graded; they count as not relevant, and grading them could move any tool's score either way. GitHub code search and searchcode look at the upstream HEAD while the labels are at the pinned commits, so a file they return that did not exist at the pin counts as not relevant, and the post-pin upper bound counts it relevant (their score if every such file were relevant). The project chose the queries.

| number | value | source |
|---|---|---|
| ours: recall@20 | 0.872 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=engineering-corpus][form=query]/metrics/recall@20` (2026-11-13) |
| ours: ndcg@10 | 0.813 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=engineering-corpus][form=query]/metrics/ndcg@10` (2026-11-13) |
| ours: mrr | 0.944 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=engineering-corpus][form=query]/metrics/mrr` (2026-11-13) |
| GitHub code search keywords: recall@20 | 0.313 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=github][form=keywords]/metrics/recall@20` (2026-11-13) |
| GitHub code search keywords: ndcg@10 | 0.360 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=github][form=keywords]/metrics/ndcg@10` (2026-11-13) |
| GitHub code search keywords: mrr | 0.611 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=github][form=keywords]/metrics/mrr` (2026-11-13) |
| searchcode keywords: recall@20 | 0.334 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=searchcode][form=keywords]/metrics/recall@20` (2026-11-13) |
| searchcode keywords: ndcg@10 | 0.334 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=searchcode][form=keywords]/metrics/ndcg@10` (2026-11-13) |
| searchcode keywords: mrr | 0.537 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=searchcode][form=keywords]/metrics/mrr` (2026-11-13) |
| sourcegraph keywords: recall@20 | 0.286 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=sourcegraph][form=keywords]/metrics/recall@20` (2026-11-13) |
| sourcegraph keywords: ndcg@10 | 0.257 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=sourcegraph][form=keywords]/metrics/ndcg@10` (2026-11-13) |
| sourcegraph keywords: mrr | 0.481 | `eval/benchmark/sources/track-b.json` `/tracks[id=B]/tools[tool=sourcegraph][form=keywords]/metrics/mrr` (2026-11-13) |
| ours: unjudged@10 | 0.0% | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-unjudged-10]/value` (2026-11-13) |
| ours: unjudged@20 | 28.1% | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-unjudged-20]/value` (2026-11-13) |
| GitHub code search keywords: unjudged@10 | 3.9% | `eval/benchmark/sources/track-b-score.json` `/figures[key=github-keywords-unjudged-10]/value` (2026-11-13) |
| GitHub code search keywords: unjudged@20 | 10.6% | `eval/benchmark/sources/track-b-score.json` `/figures[key=github-keywords-unjudged-20]/value` (2026-11-13) |
| searchcode keywords: unjudged@10 | 3.9% | `eval/benchmark/sources/track-b-score.json` `/figures[key=searchcode-keywords-unjudged-10]/value` (2026-11-13) |
| searchcode keywords: unjudged@20 | 10.6% | `eval/benchmark/sources/track-b-score.json` `/figures[key=searchcode-keywords-unjudged-20]/value` (2026-11-13) |
| sourcegraph keywords: unjudged@10 | 0.0% | `eval/benchmark/sources/track-b-score.json` `/figures[key=sourcegraph-keywords-unjudged-10]/value` (2026-11-13) |
| sourcegraph keywords: unjudged@20 | 16.9% | `eval/benchmark/sources/track-b-score.json` `/figures[key=sourcegraph-keywords-unjudged-20]/value` (2026-11-13) |
| GitHub code search keywords, post-pin upper bound: recall@20 | 0.338 | `eval/benchmark/sources/track-b-score.json` `/figures[key=github-keywords-post-pin-upper-bound-recall-20]/value` (2026-11-13) |
| GitHub code search keywords, post-pin upper bound: ndcg@10 | 0.399 | `eval/benchmark/sources/track-b-score.json` `/figures[key=github-keywords-post-pin-upper-bound-ndcg-10]/value` (2026-11-13) |
| GitHub code search keywords, post-pin upper bound: mrr | 0.722 | `eval/benchmark/sources/track-b-score.json` `/figures[key=github-keywords-post-pin-upper-bound-mrr]/value` (2026-11-13) |
| searchcode keywords, post-pin upper bound: recall@20 | 0.359 | `eval/benchmark/sources/track-b-score.json` `/figures[key=searchcode-keywords-post-pin-upper-bound-recall-20]/value` (2026-11-13) |
| searchcode keywords, post-pin upper bound: ndcg@10 | 0.362 | `eval/benchmark/sources/track-b-score.json` `/figures[key=searchcode-keywords-post-pin-upper-bound-ndcg-10]/value` (2026-11-13) |
| searchcode keywords, post-pin upper bound: mrr | 0.593 | `eval/benchmark/sources/track-b-score.json` `/figures[key=searchcode-keywords-post-pin-upper-bound-mrr]/value` (2026-11-13) |
| queries total | 9 | `eval/benchmark/sources/track-b-score.json` `/figures[key=queries-total]/value` (2026-11-13) |
| worlds | 16 | `eval/benchmark/sources/track-b-score.json` `/figures[key=worlds]/value` (2026-11-13) |
| ours leads in worlds: recall@20 | 16 | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-leads-in-worlds-recall-20]/value` (2026-11-13) |
| ours: recall@20, lowest of the worlds | 0.766 | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-recall-20-lowest-of-the-worlds]/value` (2026-11-13) |
| ours: recall@20, smallest margin over the best other tool in the worlds | 0.424 | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-recall-20-smallest-margin-over-the-best-other-tool-in-the-worlds]/value` (2026-11-13) |
| ours leads in worlds: ndcg@10 | 16 | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-leads-in-worlds-ndcg-10]/value` (2026-11-13) |
| ours: ndcg@10, lowest of the worlds | 0.752 | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-ndcg-10-lowest-of-the-worlds]/value` (2026-11-13) |
| ours: ndcg@10, smallest margin over the best other tool in the worlds | 0.370 | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-ndcg-10-smallest-margin-over-the-best-other-tool-in-the-worlds]/value` (2026-11-13) |
| ours leads in worlds: mrr | 16 | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-leads-in-worlds-mrr]/value` (2026-11-13) |
| ours: mrr, lowest of the worlds | 0.944 | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-mrr-lowest-of-the-worlds]/value` (2026-11-13) |
| ours: mrr, smallest margin over the best other tool in the worlds | 0.222 | `eval/benchmark/sources/track-b-score.json` `/figures[key=ours-mrr-smallest-margin-over-the-best-other-tool-in-the-worlds]/value` (2026-11-13) |
<!-- credibility:end track-b -->

## What is frozen

| Part | What it fixes |
|---|---|
| Queries | `eval/bakeoff_gate.toml` and `eval/bakeoff_turkish_en.toml`, merged as `corpus bench` merges them: 133 queries, 124 in track A (one repo each), 9 in track B (several repos each). |
| Keyword forms | One fixed rule (`python/engineering_corpus/bench/forms.py`) turns each query into keywords; `keywords.json` is its committed output and must equal what the rule gives. |
| Pins | The 12 repositories and their commits, from `bakeoff/corpus.toml`. |
| Requests | The request each tool is sent, per tool, query form and track: the query strings, Sourcegraph's `count:` and repo filters, GitHub code search's `perPage`, our `k`, and track B's forms all come from code, so the manifest hashes the requests the code builds, not only the query files. |
| Labels | The judges' grades: Sonnet's, or Haiku's where only Haiku graded a pair (no Opus round), and Sonnet alone for the final round's new pairs. Until the judge round ends, `labels` is `null` and `status` is `provisional`; the final labels are copied to `eval/benchmark/labels.json` and `status` becomes `final`. |
| Scoring | Recall@20, nDCG@10 and MRR; grade 2 or higher counts as relevant; judge depth 10; tokens counted with `o200k_base`. |

Everything is hashed as parsed content, not bytes: a comment, a blank line or a Windows line ending changes nothing,
a changed `relevant` list does. Every report the harness writes carries the manifest's digest in its `inputs` field,
so a published number names the inputs it came from.

## Check that nothing moved

```
python -m engineering_corpus.bench.frozen check
```

It prints `frozen inputs match` and exits 0, or lists what moved and exits 1. A failed check ends with the command that
regenerates the manifest (`python -m engineering_corpus.bench.frozen write`) and says that numbers published against the
old manifest are stale. A test (`tests/test_bench_frozen.py`) runs the same check, so a silent change to a query file,
a pin or a request builder fails the suite.

## The held-out sets, frozen separately

The two held-out sets (58 queries, answers recorded 2026-11-12 and graded 2026-11-13; 40 queries, answers recorded
2026-11-19) are published as tracked files, and each set's folder holds its own `manifest.json`, apart from the gate's: the
gate's digest is named by every published report, so adding a part to it would make all of them stale.

| Part | What it fixes |
|---|---|
| Queries and sources | `eval/heldout_queries.toml` and `eval/heldout2_queries.toml`, read as the benchmark reads them, and `eval/heldout_sources.json` and `eval/heldout2_sources.json`, which name where each query came from (an issue, a documentation page or the file layout) and, for the second set, how each proof was made (a rule or a judgement). |
| Pins | The 13 repositories and their commits: the header of the first set's query file, the frame of the second set (`eval/heldout2/frame.json`). |
| Answers | Each tool's files in rank order, per query (`eval/benchmark/held-out/answers.json`, `held-out2/answers.json`): paths only, so moving one rank counts as a change. |
| Grades | The judge's grades and the files the public tools returned that did not exist at the pin (`labels.json`, `post-pin.json`), and the days and the judges (`meta.json`). The first set is graded. The second is recorded and not graded yet, so its manifest says `recorded` and holds no grades; once they exist, it is frozen again as `final`. |
| Second judges | For the first set: Haiku's grades on all 916 pairs and Opus's on 214 (`labels-haiku.json`, `labels-opus.json`, paths and grades only), and `judges.json`, every agreement figure and the headline scored under each judge's labels. The figures are recomputed from the three label files; the file's `provenance` block (the models, the day, the runs and tokens) is kept as written, since no label file can give it. The second set has none of these yet, and its manifest has no such parts. |

The rule is the gate's: parsed content, not bytes. The command below prints one line per set, or lists what moved and
exits 1; the same check runs as a test (`tests/test_bench_held_out_frozen.py`), so a silent change to a query, a pin, an
answer or a grade fails the suite. `python -m engineering_corpus.bench.held_out` recomputes the first set's scores from
these files alone.

```
python -m engineering_corpus.bench.held_out_frozen check
```

`python -m engineering_corpus.bench.held_out_judges` prints how the three judges of the first set agree, and its `check`
recomputes `judges.json` from the label files and exits 1 when the tracked file differs:

```
python -m engineering_corpus.bench.held_out_judges check
```

**Source and license.** The queries, grades, answers and manifests are this project's own work and carry the repository's
license (MIT, `LICENSE`). They hold short queries in our own words, file paths, numbers from 0 to 3, commit hashes and
addresses, and no text of any repository: an answer is a path, a grade is a number, a source line names the issue or
page a query was written from. The files those paths name belong to their projects and stay under their own licenses;
this folder contains none of them.

## Three ways to rerun, and what each should match

1. Rescore (exact). The recorded answers are the evidence. `rankings` writes every tool's ranked files per query
   for one track (`--track A`, the default, or `--track B`) from them, and `verify` rescores the rankings with the
   frozen labels and compares them with that track's report. The metrics match to the last digit; nothing is asked of
   any tool.

   ```
   python -m engineering_corpus.bench.rerun rankings --store <answers> --out <rankings-a.json>
   python -m engineering_corpus.bench.rerun verify --report <benchmark-track-a.json> --rankings <rankings-a.json> \
       --labels <labels.json>
   python -m engineering_corpus.bench.rerun rankings --track B --store <answers> --out <rankings-b.json>
   python -m engineering_corpus.bench.rerun verify --report <benchmark-track-b.json> --rankings <rankings-b.json> \
       --labels <labels.json>
   ```

2. Ours (expected to match). The same pinned index, model revision and engine give the same vectors on one
   machine. Measured: ONNX Runtime's thread count (1, 4, default) moved no chunk vector; batching moved chunk vectors
   by at most 5.7e-07 and a query's best similarity by at most 1.26e-06 (160 chunks, 251 queries, one machine). So a
   fresh run is expected to give the same rankings, and `compare` allows one query's worth of movement per metric.
   Not measured: a repeated fresh index build, other hardware, another ONNX Runtime build.

3. Public tools (reported, no band). Sourcegraph, searchcode and GitHub code search answer from indexes that move.
   Measured on our recording: Sourcegraph searches each repository at our pin by construction, so it does not drift;
   searchcode searched another commit than our pin for 7 of the 12 repositories (75 of the 124 track A queries); no
   relevant file was renamed or deleted in that gap, 158 (query, file) pairs were modified in place, and 34 of the 663
   files its keyword-form answers returned from those repositories (5.1%) did not exist at the pin. GitHub code search's drift
   cannot be mapped (it searches the default branch and names no commit). No numeric band is claimed until two live
   runs of the same tool exist; `compare` prints each movement and fails none.

   ```
   python -m engineering_corpus.bench.rerun compare <published report.json> <rerun report.json>
   ```

   Two reports made from different frozen inputs compare as "different", not as a movement.

## Rerun the tools

Run these from the repository root. `--data-dir` is always given, so a rerun never touches another index.

Ours: index the 12 pinned repositories (each at its pinned commit; the first run downloads the model), then ask
the server for every query. The model is `Teradata/granite-embedding-english-r2` at revision `cb87d70caafcbb4b13471cee19238c50d2548a7f`
(`onnx/model-fp32.onnx`), pinned in `crates/corpus-core/src/embed.rs` (`MODEL_REPO`, `MODEL_REVISION`, `MODEL_FILE`)
and run on the CPU.

```
corpus index bakeoff/corpus.toml --data-dir ./bench-data
corpus bench --record --store ./answers --data-dir ./bench-data --out ./ours-a.json
python -m engineering_corpus.bench.track_b --tool engineering-corpus --record --store ./answers \
    --data-dir ./bench-data --out ./ours-b.json
```

GitHub code search needs a token with read access to public repositories, given only through the
environment:

```
export GH_TOKEN=<token with public read access>
corpus bench --tool github --form keywords --record --store ./answers --out ./github-a-keywords.json
corpus bench --tool github --form query --record --store ./answers --out ./github-a-query.json
python -m engineering_corpus.bench.track_b --tool github --form keywords --record --store ./answers \
    --out ./github-b-keywords.json
```

searchcode needs no token. The adapter waits one second between requests.

```
corpus bench --tool searchcode --form keywords --record --store ./answers --out ./searchcode-a-keywords.json
corpus bench --tool searchcode --form query --record --store ./answers --out ./searchcode-a-query.json
python -m engineering_corpus.bench.track_b --tool searchcode --form keywords --record --store ./answers \
    --out ./searchcode-b-keywords.json
```

Sourcegraph's rows are verified by rescoring the recorded answers. Run it live only within Sourcegraph's own
terms (its acceptable-use policy bans bulk activity): at one request per 10 seconds, which is the adapter's pace. The
adapter waits out one 429 or 5xx and stops when the next request is refused too. One of our earlier runs was throttled
after 112 requests, so a live rerun of all 124 queries may not finish.

```
corpus bench --tool sourcegraph --form keywords --record --store ./answers --out ./sourcegraph-a-keywords.json
python -m engineering_corpus.bench.track_b --tool sourcegraph --form keywords --record --store ./answers \
    --out ./sourcegraph-b-keywords.json
```

Add `--judged eval/benchmark/labels.json` to any of these once the final labels are in the folder; without it only the
proofs count, and the unjudged share of each list is reported. Every command skips a request already in `--store`;
`--refresh` asks again.

The report is one JSON and one Markdown file per track (`benchmark-track-a.*`, and `benchmark-track-b.*` once track B is
recorded), scored from the recorded answers (`--root .` reads the manifest's digest):

```
python -m engineering_corpus.bench.report --store ./answers --judged eval/benchmark/labels.json \
    --out-dir ./report --root .
```

Drift of searchcode's index (optional, after a searchcode run): `--clones` is a folder holding the repositories as
bare clones, `github.com/<owner>/<name>.git`, with both the pinned commit and the commit searchcode searched; the
index's own clones are the first place to look:

```
python -m engineering_corpus.bench.drift --store ./answers --judged eval/benchmark/labels.json \
    --clones ./bench-data/repos --out ./drift.json
```

## Threats to validity

This benchmark was designed, run and scored by the team that built one of the engines it ranks. This section lists what
could make its numbers favour that engine, how large each effect measures, and what we did not measure. A threat marked
"not measured" is open, not closed. The figures use the final labels: 506 (query, file) pairs were graded in
the last judge round on top of the earlier rounds, and the figures below were measured after it. Every figure
comes from one command, run on a rerun's published files:

```
python -m engineering_corpus.bench.validity --rankings <rankings-a.json> --labels <labels.json> \
    --export <files.jsonl> --store <answers> --seeds eval/seed_queries.toml \
    --judge-a <haiku-grades> --judge-b <sonnet-grades> --pairs <pairs.jsonl> --out <validity.json>
```

`--rankings` and `--labels` are all it needs for the pool bounds, the depth profile, the per-repository gaps, the
partial-answer split and the label sensitivity. `--export`, `--store`, `--seeds` and the three judge inputs add the
outside-the-export share, the token sensitivity, the keyword presence, the seed split and the judge swap; those inputs
are not in this folder.

Published scores for reference (Recall@20 / nDCG@10 / MRR, each lexical tool on its better form): ours
0.953 / 0.871 / 0.995; GitHub code search 0.445 / 0.431 / 0.656;
searchcode 0.433 / 0.417 / 0.629; Sourcegraph 0.446 / 0.434 / 0.661.

1. The project that makes the engine chose the queries. The 133 queries were not drawn from users, and the project
   chose them, which can favour the tool. What limits that: every relevant file a query names
   carries a proof, a pattern its text must match in the bake-off's export of the pinned repositories, so each of
   those labels was checked against code (the judges' labels carry no proof: threat 2); every tool is asked in its native form (a keyword form for the lexical tools, made by one fixed rule
   and scored on whichever form does better, and a native cross-repository request where a tool has one); the judges
   grade the files of every tool's top 10, not only the files a query names; and track B asks the cross-repository
   questions apart. Two further effects:
   - *The engine was developed against 20 of the queries* (`eval/seed_queries.toml`). Measured: on those 20 ours scores
     0.994 / 0.939 (Recall@20 / nDCG@10); on the other 104, 0.946 / 0.858. Dropping the seeds lowers
     ours by 0.008 and 0.013. The other tools also score a little differently on the seeds on nDCG@10
     (GitHub code search +0.014, searchcode +0.001, Sourcegraph +0.068); ours moves by +0.080,
     more than any of them, but 20 queries cannot separate that from Sourcegraph's lift.
   - *Some of our ranking settings were chosen on the same queries.* The bake-off that picked our embedding model,
     chunker and reranker scored them on these queries, and two settings of the shipped search were
     set on them: the fusion depth (400 chunks per list) and the file score (best chunk plus 0.2 times the second), and
     the per-repository cap was dropped on them (`crates/corpus-core/src/fusion.rs:10`,
     `python/engineering_corpus/evaluate.py:16`). Measured by the decision records, on the earlier labels: the depth and
     the file score together moved plain search from Recall@20 0.893 to 0.920 and nDCG@10 0.808 to 0.818, and with
     five-fold held-out checks the Recall@20 gain stayed above zero (+0.008 to +0.050) while the nDCG gains stayed inside
     their intervals; dropping the cap raised nDCG@5 from 0.748 to 0.793. Deep mode's weights (0.6 and 1.0) were picked
     by cross-validation over the judged labels of these queries (`bakeoff/tune.py`), but deep mode is off by default
     and is not what this benchmark asked. Not
     set on them: the dense weight 0.5 (untuned, `fusion.rs:11-12`) and the no-strong-match threshold 0.8298, which was
     calibrated on a separate training set (`crates/corpus-core/src/embed.rs:25`). A held-out set written after the
     choices were made is measured separately, in the held-out results at the top of this file.
2. The labels are pooled, and most of them come from judges, not from hand-checked proofs. A file counts as
   relevant only if a proof names it or a judge graded it 2 or 3 (on a 0 to 3 scale). Judges grade only the files some
   arm returned in its top 10. Measured: the proofs give 1.2 relevant files per query; with the judges' grades there
   are 6.3, so the judges supply 81% of the labels (121 of 124 queries gain at least one). A file no judge saw counts
   as not relevant: in the top 10, 9% of our files are unjudged and 11% to 16% of the other tools' (13% to 15%
   for the keyword forms they are scored on). Two groups of files stay unjudged by decision: the 144 pairs of the
   earlier pool that no judge ever graded (113 of them in our lists), and every file ranked 11 to 20 that no round graded. As a
   what-if: if every unjudged file in a tool's top 20 were relevant, the best other tool would score Recall@20 0.501,
   nDCG@10 0.478 and MRR 0.715, against our published 0.953, 0.871 and 0.995. For nDCG@10 that is not the exact maximum,
   which is slightly higher. A relevant file that only another tool returned lowers the tools that did not return it, so
   a score can fall as well as rise. We scored every tool in each of 128 combinations of the seven arms' unjudged top-20
   files being relevant (all of an arm's, or none of them): ours is first on all three metrics in all 128, and its
   smallest margin over the best other arm is 0.352 on Recall@20, 0.309 on nDCG@10 and 0.280 on MRR. The final judge
   round left the order as it was, but it
   moved ours from 0.962 to 0.953 on Recall@20 and from 0.879 to 0.871 on nDCG@10 (ours fell, because the new relevant files were
   found in part by the other tools' lists and only in part by ours), and the keyword forms of the other tools rose by 0.012 to 0.017 on nDCG@10.
   Three further effects:
   - *The judged labels help our nDCG@10 more than anyone's.* On the proofs alone ours scores 0.761 and the others
     0.19 to 0.41; adding the judges moves ours by +0.111 and the others by
     -0.011 to +0.070. Recall@20 moves the other way for everyone (ours
     -0.022, the others -0.090 to -0.019). Ours is first on every metric
     under both label sets; the order of the other tools changes (Sourcegraph's keyword form moves up on nDCG@10).
     Not measured: why the judges find more relevant files in our lists.
   - *Files outside the export cannot be graded.* The proofs and the judge excerpts come from the bake-off's export,
     which our own chunker wrote and whose skip rules keep out translations, snapshots and generated files. Measured:
     6.0% to 10.0% of the other tools' top-10 files lie outside it (ours 0%, since the export is our index); such a file
     always scores as not relevant. This is inside the bound above, and it works against them.
   - Not measured: relevant files that no tool returned. They are in no label set, so every tool's Recall@20 is a
     little higher than it would be against a complete list.
3. The judges are language models, and each pair has one grade. The labels are Sonnet's grades, Haiku's where only
   Haiku graded a pair, with no Opus round; the final round's 506 new pairs are Sonnet alone, so no pair is
   graded by two independent judges, and the agreement below covers the earlier pairs only. Measured on the 1,349 pairs both
   Haiku and Sonnet graded: quadratic-weighted kappa 0.838; 23.4% of the pairs get different grades and 10.1% differ
   across the relevance line (grade 2). Scoring the same rankings with each judge's labels in turn moves Recall@20 by
   at most 0.013, nDCG@10 by at most 0.006 and MRR by at most 0.032. Ours stays first on
   every metric with either judge; searchcode's and Sourcegraph's keyword forms, within 0.001 of each other on nDCG@10,
   swap places. 78 of the 506 new pairs sit on the nine Turkish-translated queries: the judge read their Turkish wording while the tools were asked the English
   translation (as for the earlier labels on those queries). Both judges read an excerpt chosen by one word-overlap
   rule for every tool, not the whole file. Not measured: agreement with a human grader on a sample, and a judge's lean
   toward one style of excerpt.
4. The keyword form helps the lexical tools, and the queries share words with their answer files. One fixed
   rule turns each query into at most three keywords (`forms.py`), made from the query alone, and each tool is scored on
   its better form. The keyword form beats the query form for every lexical tool (Recall@20: GitHub code search 0.445 against
   0.227, searchcode 0.433 against 0.241, Sourcegraph 0.446 against 0.224 on the 88 queries its query form answered).
   Measured: all of a query's keywords occur in an answer file for 58% of the queries; a keyword occurs in 79% of
   a query's answer files but in 21% of the other files of the same repository. Where all keywords occur the
   lexical tools reach Recall@20 0.62 to 0.64; where one is missing, 0.17 to 0.18; ours scores
   0.957 and 0.949. So the shared words lift the lexical tools and hardly move ours; and on the 42% of
   queries where a keyword is absent from every answer file the set rewards an engine that matches meaning, not words.
   Not measured: how far real questions sit from the words of the code, or queries whose words were chosen
   independently of their answer files.
5. Every tool is told the repository. In track A each tool is asked inside the one repository that holds the
   query's relevant files (a `repo:` filter at the pinned commit for Sourcegraph, `repo:` for GitHub code search, one project for
   searchcode, `repos` for ours), so no tool has to find the repository, and the scope is taken from the labels. Real
   questions often do not name the repository. Measured: only the nine cross-repository queries of track B, too few
   for an interval. Not measured: every tool asked across all 12 repositories.
6. The public tools drift; our index does not. Sourcegraph searches each repository at our
   pinned commit. searchcode searched another commit than our pin for 7 of the 12 repositories (75 of the 124 queries):
   no relevant file was renamed or deleted in that gap, 158 (query, file) pairs were modified in place, and 34 of the
   663 files its keyword-form answers returned from those repositories (5.1%) did not exist at the pin (its query
   form: 17 of 357, 4.8%); such a file cannot be relevant at the pin, so it works against searchcode. GitHub code search searches the default branch and names no commit, so its drift
   cannot be mapped. Not measured: the size of the effect on any score beyond the bound in threat 2.
7. Sourcegraph's query form is incomplete. Its keyword form answered 124 of 124 queries. Its query form answered
   88: a rate limit (HTTP 429) stopped the run and the 36 queries after it were asked once and refused, not retried.
   The 36 are the end of the query list, not a random sample: 13 of the 16 config-docs queries, 12 of the 14
   identifier queries, all 9 Turkish-translated and 2 of the 85 how-to queries. The other tools score higher on those
   36 than on the 88 (GitHub code search's keyword form: Recall@20 0.528 against 0.411) and ours lower (0.941 against 0.959), so
   the 88 are an easier set for us and a harder one for them. The headline is not affected, since each tool is scored on its better
   form and Sourcegraph's keyword form is complete. GitHub code search's query form lost one query of 124 (an identifier query in
   croc).
8. The tools return different numbers of files. Recall@20 caps a tool that returns fewer than 20 files. Measured:
   the mean answer holds 19.3 files for ours, against 7.3 (GitHub code search), 7.5 (searchcode) and 11.0 (Sourcegraph) on the
   keyword forms and 3.3 to 4.0 on the query forms; 15% of our answers hold fewer than 20 files against 84% to 97% of
   theirs, and 15% to 40% of theirs are empty (ours 0%). At depths every tool reaches the order stands: Recall@10 ours
   0.858 against 0.394 for the best other tool, Recall@5 0.658 against 0.324, nDCG@5 0.857
   against 0.445. The judges read the top 10 only, so a file ranked 11 to 20 that no round graded counts as not
   relevant (threat 2).
9. The cost metric is where we do worst. Tokens per relevant hit count the whole answer text over the
   relevant files in its first ten: ours 1,806 o200k tokens against 941 (GitHub code search, keyword form) and 1,351
   (searchcode, keyword form); our answers carry snippets, licence notices and verdicts the others do not. Measured:
   crediting hits over all 20 files lowers each tool by 11% to 16% (ours 14%), and counting with `cl100k_base` instead
   moves each by at most 1.4%, so neither changes the order. Not measured: Sourcegraph, whose recorded answer is a list
   of files and no agent-facing text, and Claude's own token counts (`o200k_base` undercounts them).
10. There are 124 queries but 12 repositories, and the repository is the unit that counts. Queries about the same
    repository are not independent. Measured: ours is ahead of every other tool in 12 of 12 repositories on all three
    metrics, and in each of the four strata (how-to, config-docs, identifier, Turkish-translated). The mean gap, with a
    95% interval from resampling whole repositories: Recall@20 +0.51 [0.45, 0.56] against GitHub code search, +0.52 [0.47, 0.57]
    against searchcode and +0.51 [0.45, 0.57] against Sourcegraph; nDCG@10 +0.44 [0.39, 0.50], +0.45 [0.40, 0.50]
    and +0.44 [0.38, 0.50]. The 12 repositories are small to mid-sized public projects chosen by us. Not measured:
    large repositories, or languages the 12 do not cover.

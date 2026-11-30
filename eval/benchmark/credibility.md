# Credibility kit

Every number below is read from the file named beside it (`python -m engineering_corpus.bench.credibility --check` re-reads them). Status: final (measured, labels final), interim (measured, to be re-measured at the freeze), unpublished (measured, not for the page yet) or pending (not measured).

## Track A: 124 repo-scoped queries, our ranking tuned on them (final)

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

## Track A: what the best other tool would score, if every file no judge graded were relevant (final)

As of 2026-11-19.

Caveat: This is what the best other tool would score on the 124 queries if every file in its top 20 that no judge has graded were relevant. It is a what-if for that tool, not a measurement of it. For nDCG@10 it is also not the exact maximum, because making only some of its unjudged files relevant can give slightly more. The best other tool is searchcode's keyword form on Recall@20 and GitHub code search's keyword form on nDCG@10 and MRR. Our own scores count unjudged files as not relevant in the same way. The robustness figures score every tool in each of 128 combinations of the seven arms' unjudged top-20 files being relevant (in each combination, all of an arm's files or none of them). A relevant file only another tool returned lowers the tools that did not return it, so a score can fall as well as rise, and the figures say in how many combinations ours is first. The project chose the queries, and most relevant files come from the judges' grades, not from proofs.

| number | value | source |
|---|---|---|
| other tools' upper bound: recall@20 | 0.501 | `eval/benchmark/sources/track-a-bound.json` `/pool/headline/recall@20/best_other_best_case` (2026-11-19) |
| other tools' upper bound: ndcg@10 | 0.478 | `eval/benchmark/sources/track-a-bound.json` `/pool/headline/ndcg@10/best_other_best_case` (2026-11-19) |
| other tools' upper bound: mrr | 0.715 | `eval/benchmark/sources/track-a-bound.json` `/pool/headline/mrr/best_other_best_case` (2026-11-19) |
| worlds | 128 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=worlds]/value` (2026-11-19) |
| ours leads in worlds: recall@20 | 128 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=ours-leads-in-worlds-recall-20]/value` (2026-11-19) |
| ours: recall@20, lowest of the worlds | 0.823 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=ours-recall-20-lowest-of-the-worlds]/value` (2026-11-19) |
| ours: recall@20, smallest margin over the best other arm in the worlds | 0.352 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=ours-recall-20-smallest-margin-over-the-best-other-arm-in-the-worlds]/value` (2026-11-19) |
| ours leads in worlds: ndcg@10 | 128 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=ours-leads-in-worlds-ndcg-10]/value` (2026-11-19) |
| ours: ndcg@10, lowest of the worlds | 0.685 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=ours-ndcg-10-lowest-of-the-worlds]/value` (2026-11-19) |
| ours: ndcg@10, smallest margin over the best other arm in the worlds | 0.309 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=ours-ndcg-10-smallest-margin-over-the-best-other-arm-in-the-worlds]/value` (2026-11-19) |
| ours leads in worlds: mrr | 128 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=ours-leads-in-worlds-mrr]/value` (2026-11-19) |
| ours: mrr, lowest of the worlds | 0.995 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=ours-mrr-lowest-of-the-worlds]/value` (2026-11-19) |
| ours: mrr, smallest margin over the best other arm in the worlds | 0.280 | `eval/benchmark/sources/track-a-worlds.json` `/figures[key=ours-mrr-smallest-margin-over-the-best-other-arm-in-the-worlds]/value` (2026-11-19) |

## Track A: both query forms of every tool, and how many queries each answered (final)

As of 2026-11-19.

Caveat: Each tool is scored on the query form that answered the most queries: the keyword form for GitHub code search, searchcode and Sourcegraph, and the one form we have. Scores cover the queries a tool answered, and an error is never counted as zero, so a form that lost queries cannot be compared directly with one that did not. Sourcegraph's query form lost queries to a rate limit, and the ones it lost are the end of the list, not a random sample. GitHub code search's query form lost one. Files no judge has graded count as not relevant, and grading them could move a score either way.

| number | value | source |
|---|---|---|
| queries asked per tool | 124 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/queries` (2026-11-19) |
| ours: queries answered | 124 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/answered` (2026-11-19) |
| ours: errors | 0 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/errors` (2026-11-19) |
| GitHub code search keywords: queries answered | 124 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/answered` (2026-11-19) |
| GitHub code search keywords: errors | 0 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/errors` (2026-11-19) |
| searchcode keywords: queries answered | 124 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/answered` (2026-11-19) |
| searchcode keywords: errors | 0 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/errors` (2026-11-19) |
| sourcegraph keywords: queries answered | 124 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/answered` (2026-11-19) |
| sourcegraph keywords: errors | 0 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/errors` (2026-11-19) |
| GitHub code search query: recall@20 | 0.227 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/other_forms/query/recall@20` (2026-11-19) |
| GitHub code search query: ndcg@10 | 0.254 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/other_forms/query/ndcg@10` (2026-11-19) |
| GitHub code search query: mrr | 0.486 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/other_forms/query/mrr` (2026-11-19) |
| GitHub code search query: queries answered | 123 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/other_forms/query/answered` (2026-11-19) |
| GitHub code search query: errors | 1 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/other_forms/query/errors` (2026-11-19) |
| searchcode query: recall@20 | 0.241 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/other_forms/query/recall@20` (2026-11-19) |
| searchcode query: ndcg@10 | 0.247 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/other_forms/query/ndcg@10` (2026-11-19) |
| searchcode query: mrr | 0.435 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/other_forms/query/mrr` (2026-11-19) |
| searchcode query: queries answered | 124 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/other_forms/query/answered` (2026-11-19) |
| searchcode query: errors | 0 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/other_forms/query/errors` (2026-11-19) |
| sourcegraph query: recall@20 | 0.224 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/other_forms/query/recall@20` (2026-11-19) |
| sourcegraph query: ndcg@10 | 0.260 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/other_forms/query/ndcg@10` (2026-11-19) |
| sourcegraph query: mrr | 0.480 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/other_forms/query/mrr` (2026-11-19) |
| sourcegraph query: queries answered | 88 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/other_forms/query/answered` (2026-11-19) |
| sourcegraph query: errors | 36 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/other_forms/query/errors` (2026-11-19) |

## Track A: Recall@20 and nDCG@10 by kind of query (final)

As of 2026-11-19.

Caveat: The 124 queries fall into four kinds: how-to, config-docs, identifier and Turkish-translated (written in Turkish, asked in English). The size of each kind is a number here. The small kinds are samples, not rates, and no interval is shown for a single kind. The labels, the query forms and the rule for ungraded files are the same as for track A overall: files no judge has graded count as not relevant.

| number | value | source |
|---|---|---|
| queries of kind how-to | 85 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/strata/how-to` (2026-11-19) |
| queries of kind config-docs | 16 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/strata/config-docs` (2026-11-19) |
| queries of kind identifier | 14 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/strata/identifier` (2026-11-19) |
| queries of kind turkish-translated | 9 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/strata/turkish-translated` (2026-11-19) |
| ours, how-to: recall@20 | 0.958 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/strata/how-to/recall@20` (2026-11-19) |
| ours, how-to: ndcg@10 | 0.879 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/strata/how-to/ndcg@10` (2026-11-19) |
| ours, config-docs: recall@20 | 0.907 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/strata/config-docs/recall@20` (2026-11-19) |
| ours, config-docs: ndcg@10 | 0.789 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/strata/config-docs/ndcg@10` (2026-11-19) |
| ours, identifier: recall@20 | 0.970 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/strata/identifier/recall@20` (2026-11-19) |
| ours, identifier: ndcg@10 | 0.898 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/strata/identifier/ndcg@10` (2026-11-19) |
| ours, turkish-translated: recall@20 | 0.970 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/strata/turkish-translated/recall@20` (2026-11-19) |
| ours, turkish-translated: ndcg@10 | 0.908 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/strata/turkish-translated/ndcg@10` (2026-11-19) |
| GitHub code search keywords, how-to: recall@20 | 0.412 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/strata/how-to/recall@20` (2026-11-19) |
| GitHub code search keywords, how-to: ndcg@10 | 0.418 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/strata/how-to/ndcg@10` (2026-11-19) |
| GitHub code search keywords, config-docs: recall@20 | 0.362 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/strata/config-docs/recall@20` (2026-11-19) |
| GitHub code search keywords, config-docs: ndcg@10 | 0.384 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/strata/config-docs/ndcg@10` (2026-11-19) |
| GitHub code search keywords, identifier: recall@20 | 0.758 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/strata/identifier/recall@20` (2026-11-19) |
| GitHub code search keywords, identifier: ndcg@10 | 0.569 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/strata/identifier/ndcg@10` (2026-11-19) |
| GitHub code search keywords, turkish-translated: recall@20 | 0.418 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/strata/turkish-translated/recall@20` (2026-11-19) |
| GitHub code search keywords, turkish-translated: ndcg@10 | 0.422 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/strata/turkish-translated/ndcg@10` (2026-11-19) |
| searchcode keywords, how-to: recall@20 | 0.402 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/strata/how-to/recall@20` (2026-11-19) |
| searchcode keywords, how-to: ndcg@10 | 0.403 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/strata/how-to/ndcg@10` (2026-11-19) |
| searchcode keywords, config-docs: recall@20 | 0.319 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/strata/config-docs/recall@20` (2026-11-19) |
| searchcode keywords, config-docs: ndcg@10 | 0.295 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/strata/config-docs/ndcg@10` (2026-11-19) |
| searchcode keywords, identifier: recall@20 | 0.741 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/strata/identifier/recall@20` (2026-11-19) |
| searchcode keywords, identifier: ndcg@10 | 0.631 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/strata/identifier/ndcg@10` (2026-11-19) |
| searchcode keywords, turkish-translated: recall@20 | 0.440 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/strata/turkish-translated/recall@20` (2026-11-19) |
| searchcode keywords, turkish-translated: ndcg@10 | 0.440 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/strata/turkish-translated/ndcg@10` (2026-11-19) |
| sourcegraph keywords, how-to: recall@20 | 0.428 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/strata/how-to/recall@20` (2026-11-19) |
| sourcegraph keywords, how-to: ndcg@10 | 0.421 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/strata/how-to/ndcg@10` (2026-11-19) |
| sourcegraph keywords, config-docs: recall@20 | 0.326 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/strata/config-docs/recall@20` (2026-11-19) |
| sourcegraph keywords, config-docs: ndcg@10 | 0.310 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/strata/config-docs/ndcg@10` (2026-11-19) |
| sourcegraph keywords, identifier: recall@20 | 0.691 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/strata/identifier/recall@20` (2026-11-19) |
| sourcegraph keywords, identifier: ndcg@10 | 0.653 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/strata/identifier/ndcg@10` (2026-11-19) |
| sourcegraph keywords, turkish-translated: recall@20 | 0.440 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/strata/turkish-translated/recall@20` (2026-11-19) |
| sourcegraph keywords, turkish-translated: ndcg@10 | 0.442 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/strata/turkish-translated/ndcg@10` (2026-11-19) |

## Turkish queries as written against the same nine translated into English (final)

As of 2026-11-26.

Caveat: The nine Turkish queries of track A, asked to our server as written and, in a second run, as their English translations, over the same index and with the same labels; nothing else differs between the two runs. The first six numbers lead because no judge is involved in them: they count only proof files, the files each query was written to find. The judged numbers count the files a judge graded 2 or 3 as relevant. The judges graded the files that the translated answers and the other tools' answers returned, and no judge has graded the as-written answers, so a large share of the first ten files of those answers is ungraded and counts as not relevant (the unjudged@10 rows). The judged gap is therefore an upper estimate, and the proof-file gap is the one to read. With nine queries and ten proof files this is a sample, not a rate, and no interval is shown. The engine is English only by design: the instructions it gives an agent say to translate a query before searching. Ours ran from the engine's source folder of 2026-11-26, not the released wheel, against the index that has stood since 2026-11-18, CPU only, on an Apple M2 laptop (8 cores, 16 GB). The same nine queries gave the same top 20 files in a run of 2026-11-18.

| number | value | source |
|---|---|---|
| as written, proof files only: recall@20 | 0.611 | `eval/benchmark/sources/turkish-as-written.json` `/as_written/proof/recall@20` (2026-11-26) |
| as written, proof files only: ndcg@10 | 0.463 | `eval/benchmark/sources/turkish-as-written.json` `/as_written/proof/ndcg@10` (2026-11-26) |
| as written, proof files only: mrr | 0.420 | `eval/benchmark/sources/turkish-as-written.json` `/as_written/proof/mrr` (2026-11-26) |
| translated, proof files only: recall@20 | 0.944 | `eval/benchmark/sources/turkish-as-written.json` `/translated/proof/recall@20` (2026-11-26) |
| translated, proof files only: ndcg@10 | 0.694 | `eval/benchmark/sources/turkish-as-written.json` `/translated/proof/ndcg@10` (2026-11-26) |
| translated, proof files only: mrr | 0.618 | `eval/benchmark/sources/turkish-as-written.json` `/translated/proof/mrr` (2026-11-26) |
| as written, judged labels: recall@20 | 0.587 | `eval/benchmark/sources/turkish-as-written.json` `/as_written/judged/recall@20` (2026-11-26) |
| as written, judged labels: ndcg@10 | 0.493 | `eval/benchmark/sources/turkish-as-written.json` `/as_written/judged/ndcg@10` (2026-11-26) |
| as written, judged labels: mrr | 0.677 | `eval/benchmark/sources/turkish-as-written.json` `/as_written/judged/mrr` (2026-11-26) |
| translated, judged labels: recall@20 | 0.970 | `eval/benchmark/sources/turkish-as-written.json` `/translated/judged/recall@20` (2026-11-26) |
| translated, judged labels: ndcg@10 | 0.908 | `eval/benchmark/sources/turkish-as-written.json` `/translated/judged/ndcg@10` (2026-11-26) |
| translated, judged labels: mrr | 1.000 | `eval/benchmark/sources/turkish-as-written.json` `/translated/judged/mrr` (2026-11-26) |
| as written: unjudged@10 | 53.3% | `eval/benchmark/sources/turkish-as-written.json` `/as_written/judged/unjudged_at_10` (2026-11-26) |
| translated: unjudged@10 | 10.0% | `eval/benchmark/sources/turkish-as-written.json` `/translated/judged/unjudged_at_10` (2026-11-26) |
| queries asked | 9 | `eval/benchmark/sources/turkish-as-written.json` `/queries` (2026-11-26) |

## Track A: how long a request takes (final)

As of 2026-11-19.

Caveat: Each request's round trip from the machine that ran the benchmark. Ours is a local stdio server and the others are reached over the network, so the times do not compare like for like. p50 is the median and p95 the 95th percentile of the requests made for the 124 queries. Measured once, on one machine. Ours was measured on the release-build wheel 0.1.0.dev1 (macOS arm64), installed from TestPyPI into a fresh environment, on an Apple M2 laptop (8 cores, 16 GB), CPU only, recorded on 2026-11-18.

| number | value | source |
|---|---|---|
| ours: latency p50 | 56 ms | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/latency_p50_ms` (2026-11-19) |
| ours: latency p95 | 131 ms | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/latency_p95_ms` (2026-11-19) |
| GitHub code search keywords: latency p50 | 1,295 ms | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/latency_p50_ms` (2026-11-19) |
| GitHub code search keywords: latency p95 | 1,556 ms | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/latency_p95_ms` (2026-11-19) |
| searchcode keywords: latency p50 | 158 ms | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/latency_p50_ms` (2026-11-19) |
| searchcode keywords: latency p95 | 1,794 ms | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/latency_p95_ms` (2026-11-19) |
| sourcegraph keywords: latency p50 | 7,779 ms | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/latency_p50_ms` (2026-11-19) |
| sourcegraph keywords: latency p95 | 27,330 ms | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=sourcegraph][form=keywords]/latency_p95_ms` (2026-11-19) |

## Track A: the figures of the threats-to-validity section (final)

As of 2026-11-19.

Caveat: Each figure that the threats section and the benchmark page print. A figure's name is the expression that computes it from the validity report (a min or a max runs over the tools it names), and its group is the threat it belongs to. The figures measure how far the benchmark could favour our engine, and none of them is a tool's score. They use the final labels. `value` is exact and `shown` is how the page prints it; a figure that is the difference of two others is derived from them. The project chose the queries and most labels are the judges', as threats 1 and 2 say.

| number | value | source |
|---|---|---|
| gp('ghk','ndcg@10','high') | 0.50 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-ghk-ndcg-10-high]/value` (2026-11-19) |
| gp('ghk','ndcg@10','low') | 0.39 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-ghk-ndcg-10-low]/value` (2026-11-19) |
| gp('ghk','ndcg@10','mean') | +0.44 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-ghk-ndcg-10-mean]/value` (2026-11-19) |
| gp('ghk','recall@20','high') | 0.56 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-ghk-recall-20-high]/value` (2026-11-19) |
| gp('ghk','recall@20','low') | 0.45 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-ghk-recall-20-low]/value` (2026-11-19) |
| gp('ghk','recall@20','mean') | +0.51 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-ghk-recall-20-mean]/value` (2026-11-19) |
| gp('sck','ndcg@10','high') | 0.50 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sck-ndcg-10-high]/value` (2026-11-19) |
| gp('sck','ndcg@10','low') | 0.40 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sck-ndcg-10-low]/value` (2026-11-19) |
| gp('sck','ndcg@10','mean') | +0.45 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sck-ndcg-10-mean]/value` (2026-11-19) |
| gp('sck','recall@20','high') | 0.57 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sck-recall-20-high]/value` (2026-11-19) |
| gp('sck','recall@20','low') | 0.47 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sck-recall-20-low]/value` (2026-11-19) |
| gp('sck','recall@20','mean') | +0.52 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sck-recall-20-mean]/value` (2026-11-19) |
| gp('sgk','ndcg@10','high') | 0.50 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sgk-ndcg-10-high]/value` (2026-11-19) |
| gp('sgk','ndcg@10','low') | 0.38 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sgk-ndcg-10-low]/value` (2026-11-19) |
| gp('sgk','ndcg@10','mean') | +0.44 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sgk-ndcg-10-mean]/value` (2026-11-19) |
| gp('sgk','recall@20','high') | 0.57 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sgk-recall-20-high]/value` (2026-11-19) |
| gp('sgk','recall@20','low') | 0.45 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sgk-recall-20-low]/value` (2026-11-19) |
| gp('sgk','recall@20','mean') | +0.51 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=gp-sgk-recall-20-mean]/value` (2026-11-19) |
| pub('ours','ndcg@10') | 0.871 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=pub-ours-ndcg-10]/value` (2026-11-19) |
| pub('ours','recall@20') | 0.953 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=pub-ours-recall-20]/value` (2026-11-19) |
| sd('ghk','other','ndcg@10') | 0.429 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-ghk-other-ndcg-10]/value` (2026-11-19) |
| sd('ghk','seed','ndcg@10') | 0.443 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-ghk-seed-ndcg-10]/value` (2026-11-19) |
| sd('ours','other','ndcg@10') | 0.858 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-ours-other-ndcg-10]/value` (2026-11-19) |
| sd('ours','other','recall@20') | 0.946 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-ours-other-recall-20]/value` (2026-11-19) |
| sd('ours','seed','ndcg@10') | 0.939 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-ours-seed-ndcg-10]/value` (2026-11-19) |
| sd('ours','seed','recall@20') | 0.994 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-ours-seed-recall-20]/value` (2026-11-19) |
| sd('sck','other','ndcg@10') | 0.417 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-sck-other-ndcg-10]/value` (2026-11-19) |
| sd('sck','seed','ndcg@10') | 0.418 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-sck-seed-ndcg-10]/value` (2026-11-19) |
| sd('sgk','other','ndcg@10') | 0.423 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-sgk-other-ndcg-10]/value` (2026-11-19) |
| sd('sgk','seed','ndcg@10') | 0.491 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sd-sgk-seed-ndcg-10]/value` (2026-11-19) |
| x.queries_not_seed | 104 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-queries-not-seed]/value` (2026-11-19) |
| x.queries_seed | 20 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-queries-seed]/value` (2026-11-19) |
| x.queries_written | 133 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-queries-written]/value` (2026-11-19) |
| abs(max(lab(a,'judged','recall@20')-lab(a,'proofs_only','recall@20') for a in OTHERS)) | 0.019 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=abs-max-lab-a-judged-recall-20-lab-a-proofs-only-recall-20-for-a-in-others]/value` (2026-11-19) |
| abs(min(lab(a,'judged','ndcg@10')-lab(a,'proofs_only','ndcg@10') for a in OTHERS)) | 0.011 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=abs-min-lab-a-judged-ndcg-10-lab-a-proofs-only-ndcg-10-for-a-in-others]/value` (2026-11-19) |
| abs(min(lab(a,'judged','recall@20')-lab(a,'proofs_only','recall@20') for a in OTHERS)) | 0.090 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=abs-min-lab-a-judged-recall-20-lab-a-proofs-only-recall-20-for-a-in-others]/value` (2026-11-19) |
| lab('ours','judged','ndcg@10') | 0.871 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=lab-ours-judged-ndcg-10]/value` (2026-11-19) |
| lab('ours','judged','recall@20') | 0.953 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=lab-ours-judged-recall-20]/value` (2026-11-19) |
| lab('ours','proofs_only','ndcg@10') | 0.761 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=lab-ours-proofs-only-ndcg-10]/value` (2026-11-19) |
| lab('ours','proofs_only','recall@20') | 0.976 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=lab-ours-proofs-only-recall-20]/value` (2026-11-19) |
| max(lab(a,'judged','ndcg@10')-lab(a,'proofs_only','ndcg@10') for a in OTHERS) | 0.070 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-lab-a-judged-ndcg-10-lab-a-proofs-only-ndcg-10-for-a-in-others]/value` (2026-11-19) |
| max(lab(a,'proofs_only','ndcg@10') for a in OTHERS) | 0.41 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-lab-a-proofs-only-ndcg-10-for-a-in-others]/value` (2026-11-19) |
| max(oe(a) for a in OTHERS) | 10.0% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-oe-a-for-a-in-others]/value` (2026-11-19) |
| max(unj(a) for a in OTHERS) | 16% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-unj-a-for-a-in-others]/value` (2026-11-19) |
| min(lab(a,'proofs_only','ndcg@10') for a in OTHERS) | 0.19 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=min-lab-a-proofs-only-ndcg-10-for-a-in-others]/value` (2026-11-19) |
| min(oe(a) for a in OTHERS) | 6.0% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=min-oe-a-for-a-in-others]/value` (2026-11-19) |
| min(unj(a) for a in OTHERS) | 11% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=min-unj-a-for-a-in-others]/value` (2026-11-19) |
| oe('ours') | 0% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=oe-ours]/value` (2026-11-19) |
| x.judge_share | 81% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-judge-share]/value` (2026-11-19) |
| x.judged_pq | 6.3 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-judged-pq]/value` (2026-11-19) |
| x.never_graded | 144 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-never-graded]/value` (2026-11-19) |
| x.never_ours | 113 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-never-ours]/value` (2026-11-19) |
| x.proofs_pq | 1.2 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-proofs-pq]/value` (2026-11-19) |
| x.queries_gain | 121 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-queries-gain]/value` (2026-11-19) |
| jd('differ') | 23.4% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=jd-differ]/value` (2026-11-19) |
| jd('disagree_on_relevance') | 10.1% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=jd-disagree-on-relevance]/value` (2026-11-19) |
| jd('kappa') | 0.838 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=jd-kappa]/value` (2026-11-19) |
| jd('pairs') | 1,349 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=jd-pairs]/value` (2026-11-19) |
| max(abs(js('sck','first','ndcg@10')-js('sgk','first','ndcg@10')), abs(js('sck','second','ndcg@10')-js('sgk','second','ndcg@10'))) | 0.001 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-abs-js-sck-first-ndcg-10-js-sgk-first-ndcg-10-abs-js-sck-second-ndcg-10-js-sgk-second-ndcg-10]/value` (2026-11-19) |
| max(abs(js(a,'first','mrr')-js(a,'second','mrr')) for a in ALL) | 0.032 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-abs-js-a-first-mrr-js-a-second-mrr-for-a-in-all]/value` (2026-11-19) |
| max(abs(js(a,'first','ndcg@10')-js(a,'second','ndcg@10')) for a in ALL) | 0.006 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-abs-js-a-first-ndcg-10-js-a-second-ndcg-10-for-a-in-all]/value` (2026-11-19) |
| max(abs(js(a,'first','recall@20')-js(a,'second','recall@20')) for a in ALL) | 0.013 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-abs-js-a-first-recall-20-js-a-second-recall-20-for-a-in-all]/value` (2026-11-19) |
| x.new_tr | 78 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-new-tr]/value` (2026-11-19) |
| (1-kp('all_terms_present')) | 42% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=1-kp-all-terms-present]/value` (2026-11-19) |
| kp('all_terms_present') | 58% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=kp-all-terms-present]/value` (2026-11-19) |
| kp('decoy_per_file_mean') | 21% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=kp-decoy-per-file-mean]/value` (2026-11-19) |
| kp('per_file_mean') | 79% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=kp-per-file-mean]/value` (2026-11-19) |
| max(pr(a,'all_terms_present','recall@20') for a in KW) | 0.64 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-pr-a-all-terms-present-recall-20-for-a-in-kw]/value` (2026-11-19) |
| max(pr(a,'some_missing','recall@20') for a in KW) | 0.18 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-pr-a-some-missing-recall-20-for-a-in-kw]/value` (2026-11-19) |
| min(pr(a,'all_terms_present','recall@20') for a in KW) | 0.62 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=min-pr-a-all-terms-present-recall-20-for-a-in-kw]/value` (2026-11-19) |
| min(pr(a,'some_missing','recall@20') for a in KW) | 0.17 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=min-pr-a-some-missing-recall-20-for-a-in-kw]/value` (2026-11-19) |
| pr('ours','all_terms_present','recall@20') | 0.957 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=pr-ours-all-terms-present-recall-20]/value` (2026-11-19) |
| pr('ours','some_missing','recall@20') | 0.949 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=pr-ours-some-missing-recall-20]/value` (2026-11-19) |
| x.drift_absent_keywords | 34 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-drift-absent-keywords]/value` (2026-11-19) |
| x.drift_absent_query | 17 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-drift-absent-query]/value` (2026-11-19) |
| x.drift_files_keywords | 663 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-drift-files-keywords]/value` (2026-11-19) |
| x.drift_files_query | 357 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-drift-files-query]/value` (2026-11-19) |
| x.drift_modified_pairs | 158 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-drift-modified-pairs]/value` (2026-11-19) |
| x.drift_queries | 75 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-drift-queries]/value` (2026-11-19) |
| x.drift_repos | 7 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-drift-repos]/value` (2026-11-19) |
| x.drift_repos_total | 12 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-drift-repos-total]/value` (2026-11-19) |
| sgl('ghk','on_answered') | 0.411 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sgl-ghk-on-answered]/value` (2026-11-19) |
| sgl('ghk','on_failed') | 0.528 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sgl-ghk-on-failed]/value` (2026-11-19) |
| sgl('ours','on_answered') | 0.959 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sgl-ours-on-answered]/value` (2026-11-19) |
| sgl('ours','on_failed') | 0.941 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=sgl-ours-on-failed]/value` (2026-11-19) |
| x.sg_cd | 13 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-sg-cd]/value` (2026-11-19) |
| x.sg_ht | 2 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-sg-ht]/value` (2026-11-19) |
| x.sg_id | 12 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-sg-id]/value` (2026-11-19) |
| x.sg_lost | 36 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-sg-lost]/value` (2026-11-19) |
| x.sg_tr | 9 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-sg-tr]/value` (2026-11-19) |
| dep('ghk','mean_files') | 7.3 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=dep-ghk-mean-files]/value` (2026-11-19) |
| dep('ours','mean_files') | 19.3 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=dep-ours-mean-files]/value` (2026-11-19) |
| dep('ours','share_below_20') | 15% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=dep-ours-share-below-20]/value` (2026-11-19) |
| dep('ours','share_empty') | 0% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=dep-ours-share-empty]/value` (2026-11-19) |
| dep('sck','mean_files') | 7.5 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=dep-sck-mean-files]/value` (2026-11-19) |
| dep('sgk','mean_files') | 11.0 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=dep-sgk-mean-files]/value` (2026-11-19) |
| eq('ours','ndcg@5') | 0.857 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=eq-ours-ndcg-5]/value` (2026-11-19) |
| eq('ours','recall@10') | 0.858 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=eq-ours-recall-10]/value` (2026-11-19) |
| eq('ours','recall@5') | 0.658 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=eq-ours-recall-5]/value` (2026-11-19) |
| max(dep(a,'mean_files') for a in QUERY) | 4.0 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-dep-a-mean-files-for-a-in-query]/value` (2026-11-19) |
| max(dep(a,'share_below_20') for a in OTHERS) | 97% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-dep-a-share-below-20-for-a-in-others]/value` (2026-11-19) |
| max(dep(a,'share_empty') for a in OTHERS) | 40% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-dep-a-share-empty-for-a-in-others]/value` (2026-11-19) |
| max(eq(a,'ndcg@5') for a in OTHERS) | 0.445 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-eq-a-ndcg-5-for-a-in-others]/value` (2026-11-19) |
| max(eq(a,'recall@10') for a in OTHERS) | 0.394 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-eq-a-recall-10-for-a-in-others]/value` (2026-11-19) |
| max(eq(a,'recall@5') for a in OTHERS) | 0.324 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-eq-a-recall-5-for-a-in-others]/value` (2026-11-19) |
| min(dep(a,'mean_files') for a in QUERY) | 3.3 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=min-dep-a-mean-files-for-a-in-query]/value` (2026-11-19) |
| min(dep(a,'share_below_20') for a in OTHERS) | 84% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=min-dep-a-share-below-20-for-a-in-others]/value` (2026-11-19) |
| min(dep(a,'share_empty') for a in OTHERS) | 15% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=min-dep-a-share-empty-for-a-in-others]/value` (2026-11-19) |
| max(1-tk(a,'o200k_base','per_hit_at_20')/tk(a,'o200k_base','per_hit_at_10') for a in AGENT) | 16% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-1-tk-a-o200k-base-per-hit-at-20-tk-a-o200k-base-per-hit-at-10-for-a-in-agent]/value` (2026-11-19) |
| max(abs(1-tk(a,'cl100k_base','per_hit_at_10')/tk(a,'o200k_base','per_hit_at_10')) for a in AGENT) | 1.4% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=max-abs-1-tk-a-cl100k-base-per-hit-at-10-tk-a-o200k-base-per-hit-at-10-for-a-in-agent]/value` (2026-11-19) |
| min(1-tk(a,'o200k_base','per_hit_at_20')/tk(a,'o200k_base','per_hit_at_10') for a in AGENT) | 11% | `eval/benchmark/sources/track-a-threats.json` `/figures[key=min-1-tk-a-o200k-base-per-hit-at-20-tk-a-o200k-base-per-hit-at-10-for-a-in-agent]/value` (2026-11-19) |
| tk('ours','o200k_base','per_hit_at_10') | 1,806 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=tk-ours-o200k-base-per-hit-at-10]/value` (2026-11-19) |
| tk('ours','o200k_base','per_hit_at_20') | 1,548 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=tk-ours-o200k-base-per-hit-at-20]/value` (2026-11-19) |
| x.new_pairs | 506 | `eval/benchmark/sources/track-a-threats.json` `/figures[key=x-new-pairs]/value` (2026-11-19) |
| pub('ours','ndcg@10')-sd('ours','other','ndcg@10') | 0.013 | difference of sd('ours','other','ndcg@10'), pub('ours','ndcg@10') |
| pub('ours','recall@20')-sd('ours','other','recall@20') | 0.008 | difference of sd('ours','other','recall@20'), pub('ours','recall@20') |
| sd('ghk','seed','ndcg@10')-sd('ghk','other','ndcg@10') | 0.014 | difference of sd('ghk','other','ndcg@10'), sd('ghk','seed','ndcg@10') |
| sd('ours','seed','ndcg@10')-sd('ours','other','ndcg@10') | 0.080 | difference of sd('ours','other','ndcg@10'), sd('ours','seed','ndcg@10') |
| sd('sck','seed','ndcg@10')-sd('sck','other','ndcg@10') | 0.001 | difference of sd('sck','other','ndcg@10'), sd('sck','seed','ndcg@10') |
| sd('sgk','seed','ndcg@10')-sd('sgk','other','ndcg@10') | 0.068 | difference of sd('sgk','other','ndcg@10'), sd('sgk','seed','ndcg@10') |
| abs(lab('ours','judged','recall@20')-lab('ours','proofs_only','recall@20')) | 0.022 | abs_difference of lab('ours','proofs_only','recall@20'), lab('ours','judged','recall@20') |
| lab('ours','judged','ndcg@10')-lab('ours','proofs_only','ndcg@10') | 0.111 | difference of lab('ours','proofs_only','ndcg@10'), lab('ours','judged','ndcg@10') |
| x.drift_absent_share_keywords | 5.1% | share_percent of x.drift_files_keywords, x.drift_absent_keywords |
| x.drift_absent_share_query | 4.8% | share_percent of x.drift_files_query, x.drift_absent_query |
| 1-tk('ours','o200k_base','per_hit_at_20')/tk('ours','o200k_base','per_hit_at_10') | 14.3% | reduction of tk('ours','o200k_base','per_hit_at_10'), tk('ours','o200k_base','per_hit_at_20') |

## First run: how long indexing takes, repo by repo (final)

As of 2026-11-13.

Caveat: Measured on one machine (an Apple M2 laptop, 8 cores, 16 GB), CPU only, one process per repo, a fresh data folder, the clones made beforehand (the times start after the clone), the model already downloaded and the page cache warm, at a load average of 7 to 8 (mostly the run itself). A lower bound for an adopter's first run: the clone and the one-time model download (about 600 MB) are in no number here. Tokens are what the model sees, counted with the engine's tokenizer on the stored chunks (header plus text, cut at 1,024). Tokens per second is flat across the five repos while chunks per second falls with the mean chunk length, so a repo's indexing time in seconds is about its token count divided by 800. The two numbers marked calculated apply the pooled rate to 1,000 and to 10,000 chunks; they are not measurements. A read-only token count ran beside the last repo for about four minutes, and its effect was not measured.

| number | value | source |
|---|---|---|
| itsdangerous: files | 46 | `eval/benchmark/sources/first-run.json` `/repos[name=itsdangerous]/files` (2026-11-13) |
| itsdangerous: chunks | 85 | `eval/benchmark/sources/first-run.json` `/repos[name=itsdangerous]/chunks` (2026-11-13) |
| itsdangerous: seconds | 51 s | `eval/benchmark/sources/first-run.json` `/repos[name=itsdangerous]/seconds` (2026-11-13) |
| itsdangerous: chunks per second | 1.67 | `eval/benchmark/sources/first-run.json` `/repos[name=itsdangerous]/chunks_per_second` (2026-11-13) |
| itsdangerous: tokens | 38,753 | `eval/benchmark/sources/first-run.json` `/repos[name=itsdangerous]/tokens` (2026-11-13) |
| itsdangerous: tokens per second | 760 | `eval/benchmark/sources/first-run.json` `/repos[name=itsdangerous]/tokens_per_second` (2026-11-13) |
| itsdangerous: peak footprint (MB) | 1,157 | `eval/benchmark/sources/first-run.json` `/repos[name=itsdangerous]/peak_footprint_mb` (2026-11-13) |
| markitdown: files | 131 | `eval/benchmark/sources/first-run.json` `/repos[name=markitdown]/files` (2026-11-13) |
| markitdown: chunks | 583 | `eval/benchmark/sources/first-run.json` `/repos[name=markitdown]/chunks` (2026-11-13) |
| markitdown: seconds | 410 s | `eval/benchmark/sources/first-run.json` `/repos[name=markitdown]/seconds` (2026-11-13) |
| markitdown: chunks per second | 1.42 | `eval/benchmark/sources/first-run.json` `/repos[name=markitdown]/chunks_per_second` (2026-11-13) |
| markitdown: tokens | 351,103 | `eval/benchmark/sources/first-run.json` `/repos[name=markitdown]/tokens` (2026-11-13) |
| markitdown: tokens per second | 856 | `eval/benchmark/sources/first-run.json` `/repos[name=markitdown]/tokens_per_second` (2026-11-13) |
| markitdown: peak footprint (MB) | 1,176 | `eval/benchmark/sources/first-run.json` `/repos[name=markitdown]/peak_footprint_mb` (2026-11-13) |
| fmt: files | 139 | `eval/benchmark/sources/first-run.json` `/repos[name=fmt]/files` (2026-11-13) |
| fmt: chunks | 1,122 | `eval/benchmark/sources/first-run.json` `/repos[name=fmt]/chunks` (2026-11-13) |
| fmt: seconds | 915 s | `eval/benchmark/sources/first-run.json` `/repos[name=fmt]/seconds` (2026-11-13) |
| fmt: chunks per second | 1.23 | `eval/benchmark/sources/first-run.json` `/repos[name=fmt]/chunks_per_second` (2026-11-13) |
| fmt: tokens | 740,851 | `eval/benchmark/sources/first-run.json` `/repos[name=fmt]/tokens` (2026-11-13) |
| fmt: tokens per second | 810 | `eval/benchmark/sources/first-run.json` `/repos[name=fmt]/tokens_per_second` (2026-11-13) |
| fmt: peak footprint (MB) | 1,491 | `eval/benchmark/sources/first-run.json` `/repos[name=fmt]/peak_footprint_mb` (2026-11-13) |
| moneyprinterturbo: files | 389 | `eval/benchmark/sources/first-run.json` `/repos[name=moneyprinterturbo]/files` (2026-11-13) |
| moneyprinterturbo: chunks | 2,298 | `eval/benchmark/sources/first-run.json` `/repos[name=moneyprinterturbo]/chunks` (2026-11-13) |
| moneyprinterturbo: seconds | 1,990 s | `eval/benchmark/sources/first-run.json` `/repos[name=moneyprinterturbo]/seconds` (2026-11-13) |
| moneyprinterturbo: chunks per second | 1.15 | `eval/benchmark/sources/first-run.json` `/repos[name=moneyprinterturbo]/chunks_per_second` (2026-11-13) |
| moneyprinterturbo: tokens | 1,564,510 | `eval/benchmark/sources/first-run.json` `/repos[name=moneyprinterturbo]/tokens` (2026-11-13) |
| moneyprinterturbo: tokens per second | 786 | `eval/benchmark/sources/first-run.json` `/repos[name=moneyprinterturbo]/tokens_per_second` (2026-11-13) |
| moneyprinterturbo: peak footprint (MB) | 1,588 | `eval/benchmark/sources/first-run.json` `/repos[name=moneyprinterturbo]/peak_footprint_mb` (2026-11-13) |
| rtk: files | 863 | `eval/benchmark/sources/first-run.json` `/repos[name=rtk]/files` (2026-11-13) |
| rtk: chunks | 5,448 | `eval/benchmark/sources/first-run.json` `/repos[name=rtk]/chunks` (2026-11-13) |
| rtk: seconds | 4,147 s | `eval/benchmark/sources/first-run.json` `/repos[name=rtk]/seconds` (2026-11-13) |
| rtk: chunks per second | 1.31 | `eval/benchmark/sources/first-run.json` `/repos[name=rtk]/chunks_per_second` (2026-11-13) |
| rtk: tokens | 3,400,787 | `eval/benchmark/sources/first-run.json` `/repos[name=rtk]/tokens` (2026-11-13) |
| rtk: tokens per second | 820 | `eval/benchmark/sources/first-run.json` `/repos[name=rtk]/tokens_per_second` (2026-11-13) |
| rtk: peak footprint (MB) | 1,565 | `eval/benchmark/sources/first-run.json` `/repos[name=rtk]/peak_footprint_mb` (2026-11-13) |
| all: files | 1,568 | `eval/benchmark/sources/first-run.json` `/total/files` (2026-11-13) |
| all: chunks | 9,536 | `eval/benchmark/sources/first-run.json` `/total/chunks` (2026-11-13) |
| all: seconds | 7,513 s | `eval/benchmark/sources/first-run.json` `/total/seconds` (2026-11-13) |
| all: chunks per second | 1.27 | `eval/benchmark/sources/first-run.json` `/total/chunks_per_second` (2026-11-13) |
| all: tokens | 6,096,004 | `eval/benchmark/sources/first-run.json` `/total/tokens` (2026-11-13) |
| all: tokens per second | 811 | `eval/benchmark/sources/first-run.json` `/total/tokens_per_second` (2026-11-13) |
| all: peak footprint (MB) | 1,588 | `eval/benchmark/sources/first-run.json` `/total/peak_footprint_mb` (2026-11-13) |
| calculated: 1,000 chunks take | 13 min | `eval/benchmark/sources/first-run.json` `/calculated/chunks_1000_minutes` (2026-11-13) |
| calculated: 10,000 chunks take | 2.2 h | `eval/benchmark/sources/first-run.json` `/calculated/chunks_10000_hours` (2026-11-13) |

## Held-out: 58 queries, answers recorded 2026-11-12 before any change made from them (final)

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
| ours: errors | 0 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-errors]/value` (2026-11-13) |
| ours, proofs at head: recall@20 | 0.891 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-proofs-at-head-recall-20]/value` (2026-11-13) |
| ours, proofs at head: ndcg@10 | 0.797 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-proofs-at-head-ndcg-10]/value` (2026-11-13) |
| ours, proofs at head: mrr | 0.868 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-proofs-at-head-mrr]/value` (2026-11-13) |
| ours, issue queries: recall@20 | 0.878 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-issue-queries-recall-20]/value` (2026-11-13) |
| ours, issue queries: ndcg@10 | 0.797 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-issue-queries-ndcg-10]/value` (2026-11-13) |
| ours, issue queries: mrr | 0.842 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-issue-queries-mrr]/value` (2026-11-13) |
| ours, docs-index queries: recall@20 | 0.825 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-docs-index-queries-recall-20]/value` (2026-11-13) |
| ours, docs-index queries: ndcg@10 | 0.809 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-docs-index-queries-ndcg-10]/value` (2026-11-13) |
| ours, docs-index queries: mrr | 1.000 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-docs-index-queries-mrr]/value` (2026-11-13) |
| ours, layout queries: recall@20 | 0.918 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-layout-queries-recall-20]/value` (2026-11-13) |
| ours, layout queries: ndcg@10 | 0.800 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-layout-queries-ndcg-10]/value` (2026-11-13) |
| ours, layout queries: mrr | 0.871 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-layout-queries-mrr]/value` (2026-11-13) |
| GitHub code search keywords: recall@20 | 0.402 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-recall-20]/value` (2026-11-13) |
| GitHub code search keywords: ndcg@10 | 0.305 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-ndcg-10]/value` (2026-11-13) |
| GitHub code search keywords: mrr | 0.408 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-mrr]/value` (2026-11-13) |
| GitHub code search keywords: unjudged@10 | 11.7% | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-unjudged-10]/value` (2026-11-13) |
| GitHub code search keywords: unjudged@20 | 36.4% | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-unjudged-20]/value` (2026-11-13) |
| GitHub code search keywords: queries answered | 58 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-queries-answered]/value` (2026-11-13) |
| GitHub code search keywords: errors | 0 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-errors]/value` (2026-11-13) |
| GitHub code search keywords, proofs at head: recall@20 | 0.402 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-proofs-at-head-recall-20]/value` (2026-11-13) |
| GitHub code search keywords, proofs at head: ndcg@10 | 0.309 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-proofs-at-head-ndcg-10]/value` (2026-11-13) |
| GitHub code search keywords, proofs at head: mrr | 0.414 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-proofs-at-head-mrr]/value` (2026-11-13) |
| GitHub code search keywords, post-pin upper bound: recall@20 | 0.487 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-post-pin-upper-bound-recall-20]/value` (2026-11-13) |
| GitHub code search keywords, post-pin upper bound: ndcg@10 | 0.385 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-post-pin-upper-bound-ndcg-10]/value` (2026-11-13) |
| GitHub code search keywords, post-pin upper bound: mrr | 0.511 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-post-pin-upper-bound-mrr]/value` (2026-11-13) |
| GitHub code search keywords, proofs at head, post-pin upper bound: recall@20 | 0.482 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-proofs-at-head-post-pin-upper-bound-recall-20]/value` (2026-11-13) |
| GitHub code search keywords, proofs at head, post-pin upper bound: ndcg@10 | 0.384 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-proofs-at-head-post-pin-upper-bound-ndcg-10]/value` (2026-11-13) |
| GitHub code search keywords, proofs at head, post-pin upper bound: mrr | 0.515 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-proofs-at-head-post-pin-upper-bound-mrr]/value` (2026-11-13) |
| GitHub code search keywords, issue queries: recall@20 | 0.310 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-issue-queries-recall-20]/value` (2026-11-13) |
| GitHub code search keywords, issue queries: ndcg@10 | 0.260 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-issue-queries-ndcg-10]/value` (2026-11-13) |
| GitHub code search keywords, issue queries: mrr | 0.381 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-issue-queries-mrr]/value` (2026-11-13) |
| GitHub code search keywords, docs-index queries: recall@20 | 0.423 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-docs-index-queries-recall-20]/value` (2026-11-13) |
| GitHub code search keywords, docs-index queries: ndcg@10 | 0.345 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-docs-index-queries-ndcg-10]/value` (2026-11-13) |
| GitHub code search keywords, docs-index queries: mrr | 0.583 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-docs-index-queries-mrr]/value` (2026-11-13) |
| GitHub code search keywords, layout queries: recall@20 | 0.475 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-layout-queries-recall-20]/value` (2026-11-13) |
| GitHub code search keywords, layout queries: ndcg@10 | 0.335 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-layout-queries-ndcg-10]/value` (2026-11-13) |
| GitHub code search keywords, layout queries: mrr | 0.401 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-layout-queries-mrr]/value` (2026-11-13) |
| searchcode keywords: recall@20 | 0.369 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-recall-20]/value` (2026-11-13) |
| searchcode keywords: ndcg@10 | 0.282 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-ndcg-10]/value` (2026-11-13) |
| searchcode keywords: mrr | 0.402 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-mrr]/value` (2026-11-13) |
| searchcode keywords: unjudged@10 | 8.9% | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-unjudged-10]/value` (2026-11-13) |
| searchcode keywords: unjudged@20 | 33.1% | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-unjudged-20]/value` (2026-11-13) |
| searchcode keywords: queries answered | 58 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-queries-answered]/value` (2026-11-13) |
| searchcode keywords: errors | 0 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-errors]/value` (2026-11-13) |
| searchcode keywords, proofs at head: recall@20 | 0.372 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-proofs-at-head-recall-20]/value` (2026-11-13) |
| searchcode keywords, proofs at head: ndcg@10 | 0.284 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-proofs-at-head-ndcg-10]/value` (2026-11-13) |
| searchcode keywords, proofs at head: mrr | 0.405 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-proofs-at-head-mrr]/value` (2026-11-13) |
| searchcode keywords, post-pin upper bound: recall@20 | 0.447 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-post-pin-upper-bound-recall-20]/value` (2026-11-13) |
| searchcode keywords, post-pin upper bound: ndcg@10 | 0.345 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-post-pin-upper-bound-ndcg-10]/value` (2026-11-13) |
| searchcode keywords, post-pin upper bound: mrr | 0.486 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-post-pin-upper-bound-mrr]/value` (2026-11-13) |
| searchcode keywords, proofs at head, post-pin upper bound: recall@20 | 0.441 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-proofs-at-head-post-pin-upper-bound-recall-20]/value` (2026-11-13) |
| searchcode keywords, proofs at head, post-pin upper bound: ndcg@10 | 0.337 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-proofs-at-head-post-pin-upper-bound-ndcg-10]/value` (2026-11-13) |
| searchcode keywords, proofs at head, post-pin upper bound: mrr | 0.477 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-proofs-at-head-post-pin-upper-bound-mrr]/value` (2026-11-13) |
| searchcode keywords, issue queries: recall@20 | 0.304 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-issue-queries-recall-20]/value` (2026-11-13) |
| searchcode keywords, issue queries: ndcg@10 | 0.258 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-issue-queries-ndcg-10]/value` (2026-11-13) |
| searchcode keywords, issue queries: mrr | 0.437 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-issue-queries-mrr]/value` (2026-11-13) |
| searchcode keywords, docs-index queries: recall@20 | 0.374 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-docs-index-queries-recall-20]/value` (2026-11-13) |
| searchcode keywords, docs-index queries: ndcg@10 | 0.236 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-docs-index-queries-ndcg-10]/value` (2026-11-13) |
| searchcode keywords, docs-index queries: mrr | 0.414 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-docs-index-queries-mrr]/value` (2026-11-13) |
| searchcode keywords, layout queries: recall@20 | 0.421 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-layout-queries-recall-20]/value` (2026-11-13) |
| searchcode keywords, layout queries: ndcg@10 | 0.309 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-layout-queries-ndcg-10]/value` (2026-11-13) |
| searchcode keywords, layout queries: mrr | 0.371 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-layout-queries-mrr]/value` (2026-11-13) |
| queries total | 58 | `eval/benchmark/sources/held-out-score.json` `/figures[key=queries-total]/value` (2026-11-13) |
| queries with proof at head | 57 | `eval/benchmark/sources/held-out-score.json` `/figures[key=queries-with-proof-at-head]/value` (2026-11-13) |
| queries: issue | 24 | `eval/benchmark/sources/held-out-score.json` `/figures[key=queries-issue]/value` (2026-11-13) |
| queries: docs-index | 5 | `eval/benchmark/sources/held-out-score.json` `/figures[key=queries-docs-index]/value` (2026-11-13) |
| queries: layout | 29 | `eval/benchmark/sources/held-out-score.json` `/figures[key=queries-layout]/value` (2026-11-13) |
| GitHub code search keywords: post-pin files | 49 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-post-pin-files]/value` (2026-11-13) |
| searchcode keywords: post-pin files | 37 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-post-pin-files]/value` (2026-11-13) |
| post-pin files | 86 | `eval/benchmark/sources/held-out-score.json` `/figures[key=post-pin-files]/value` (2026-11-13) |
| worlds | 8 | `eval/benchmark/sources/held-out-score.json` `/figures[key=worlds]/value` (2026-11-13) |
| ours leads in worlds: recall@20 | 8 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-leads-in-worlds-recall-20]/value` (2026-11-13) |
| ours leads in worlds: ndcg@10 | 8 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-leads-in-worlds-ndcg-10]/value` (2026-11-13) |
| ours leads in worlds: mrr | 8 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-leads-in-worlds-mrr]/value` (2026-11-13) |
| ours: recall@20, lowest of the eight worlds | 0.631 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-recall-20-lowest-of-the-eight-worlds]/value` (2026-11-13) |
| ours: recall@20, highest of the eight worlds | 0.963 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-recall-20-highest-of-the-eight-worlds]/value` (2026-11-13) |
| ours: ndcg@10, lowest of the eight worlds | 0.512 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-ndcg-10-lowest-of-the-eight-worlds]/value` (2026-11-13) |
| ours: ndcg@10, highest of the eight worlds | 0.800 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-ndcg-10-highest-of-the-eight-worlds]/value` (2026-11-13) |
| ours: mrr, lowest of the eight worlds | 0.870 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-mrr-lowest-of-the-eight-worlds]/value` (2026-11-13) |
| ours: mrr, highest of the eight worlds | 0.871 | `eval/benchmark/sources/held-out-score.json` `/figures[key=ours-mrr-highest-of-the-eight-worlds]/value` (2026-11-13) |
| GitHub code search keywords: recall@20, lowest of the eight worlds | 0.175 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-recall-20-lowest-of-the-eight-worlds]/value` (2026-11-13) |
| GitHub code search keywords: recall@20, highest of the eight worlds | 0.561 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-recall-20-highest-of-the-eight-worlds]/value` (2026-11-13) |
| GitHub code search keywords: ndcg@10, lowest of the eight worlds | 0.198 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-ndcg-10-lowest-of-the-eight-worlds]/value` (2026-11-13) |
| GitHub code search keywords: ndcg@10, highest of the eight worlds | 0.359 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-ndcg-10-highest-of-the-eight-worlds]/value` (2026-11-13) |
| GitHub code search keywords: mrr, lowest of the eight worlds | 0.408 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-mrr-lowest-of-the-eight-worlds]/value` (2026-11-13) |
| GitHub code search keywords: mrr, highest of the eight worlds | 0.512 | `eval/benchmark/sources/held-out-score.json` `/figures[key=github-keywords-mrr-highest-of-the-eight-worlds]/value` (2026-11-13) |
| searchcode keywords: recall@20, lowest of the eight worlds | 0.153 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-recall-20-lowest-of-the-eight-worlds]/value` (2026-11-13) |
| searchcode keywords: recall@20, highest of the eight worlds | 0.535 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-recall-20-highest-of-the-eight-worlds]/value` (2026-11-13) |
| searchcode keywords: ndcg@10, lowest of the eight worlds | 0.177 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-ndcg-10-lowest-of-the-eight-worlds]/value` (2026-11-13) |
| searchcode keywords: ndcg@10, highest of the eight worlds | 0.312 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-ndcg-10-highest-of-the-eight-worlds]/value` (2026-11-13) |
| searchcode keywords: mrr, lowest of the eight worlds | 0.402 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-mrr-lowest-of-the-eight-worlds]/value` (2026-11-13) |
| searchcode keywords: mrr, highest of the eight worlds | 0.488 | `eval/benchmark/sources/held-out-score.json` `/figures[key=searchcode-keywords-mrr-highest-of-the-eight-worlds]/value` (2026-11-13) |

## Held-out: how three judges agree, and the headline under each judge's labels (final)

As of 2026-11-26.

Caveat: The first held-out set has 916 query-file pairs. Sonnet and Haiku graded all of them, and Opus graded 214. The grades were assigned by Claude models, not by people. Sonnet graded the pairs on 2026-11-13, and its grades are the labels the held-out headline uses. Haiku and Opus graded their pairs on 2026-11-26, after the held-out numbers were published. Opus graded the 122 pairs that Haiku and Sonnet put on different sides of the relevance line (a grade of 2 or 3 is relevant) and a fixed tenth of all pairs, 103, picked by a hash of the query and the file so that disagreement did not choose them (11 pairs are in both), so the shares and kappas that involve Opus are computed on that tenth. Agreement is the share of pairs on the same side of the relevance line and Cohen's kappa on that line; the share with the same grade from 0 to 3 and the quadratic-weighted kappa are shown too. Intervals are 95% bootstrap intervals over the pairs (2,000 draws, seed 7). The tenth is small (14 to 26 relevant pairs by judge), so the intervals are wide: Opus puts 7 of its 103 pairs on a different side of the line from Sonnet and 12 from Haiku. Haiku calls more pairs relevant than Sonnet does (339 against 239 of 916). Where Haiku and Sonnet differ (122 pairs, chosen because they differ), Opus sided with Sonnet in 95 and with Haiku in 27. The median of the three is each pair's middle grade where Opus graded it and Sonnet's grade elsewhere; it makes 16 pairs relevant and 11 not relevant, net +5 of 239. The held-out headline is scored again under Haiku's labels and under the median with the same scorer, and shown beside the published numbers, which stay Sonnet's. Under all three, ours leads GitHub code search by at least 0.48 on Recall@20 and on nDCG@10, and the order of the three tools is the same. The three judges are one family of models: their agreement does not show a bias they share, and no person graded a pair.

| number | value | source |
|---|---|---|
| Haiku and Sonnet: pairs | 916 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-pairs]/value` (2026-11-26) |
| Opus: reviewed pairs | 214 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-reviewed-pairs]/value` (2026-11-26) |
| Haiku and Sonnet: same side of the relevance line | 86.7% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-same-side-of-the-relevance-line]/value` (2026-11-26) |
| Haiku and Sonnet: same side of the line, interval low end | 84.4% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-same-side-of-the-line-interval-low-end]/value` (2026-11-26) |
| Haiku and Sonnet: same side of the line, interval high end | 88.9% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-same-side-of-the-line-interval-high-end]/value` (2026-11-26) |
| Haiku and Sonnet: Cohen's kappa on the line | 0.696 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-cohen-s-kappa-on-the-line]/value` (2026-11-26) |
| Haiku and Sonnet: kappa on the line, interval low end | 0.646 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-kappa-on-the-line-interval-low-end]/value` (2026-11-26) |
| Haiku and Sonnet: kappa on the line, interval high end | 0.743 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-kappa-on-the-line-interval-high-end]/value` (2026-11-26) |
| Haiku and Sonnet: same grade, 0 to 3 | 66.7% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-same-grade-0-to-3]/value` (2026-11-26) |
| Haiku and Sonnet: quadratic-weighted kappa | 0.743 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-quadratic-weighted-kappa]/value` (2026-11-26) |
| Haiku and Sonnet: both call the file not relevant | 566 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-both-call-the-file-not-relevant]/value` (2026-11-26) |
| Haiku and Sonnet: Sonnet calls it relevant, Haiku does not | 11 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-sonnet-calls-it-relevant-haiku-does-not]/value` (2026-11-26) |
| Haiku and Sonnet: Haiku calls it relevant, Sonnet does not | 111 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-haiku-calls-it-relevant-sonnet-does-not]/value` (2026-11-26) |
| Haiku and Sonnet: both call the file relevant | 228 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-both-call-the-file-relevant]/value` (2026-11-26) |
| Haiku: files called relevant | 339 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-files-called-relevant]/value` (2026-11-26) |
| Sonnet: files called relevant | 239 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=sonnet-files-called-relevant]/value` (2026-11-26) |
| Haiku and Sonnet, docs-index queries: pairs | 83 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-docs-index-queries-pairs]/value` (2026-11-26) |
| Haiku and Sonnet, docs-index queries: kappa on the line | 0.648 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-docs-index-queries-kappa-on-the-line]/value` (2026-11-26) |
| Haiku and Sonnet, issue queries: pairs | 421 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-issue-queries-pairs]/value` (2026-11-26) |
| Haiku and Sonnet, issue queries: kappa on the line | 0.698 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-issue-queries-kappa-on-the-line]/value` (2026-11-26) |
| Haiku and Sonnet, layout queries: pairs | 412 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-layout-queries-pairs]/value` (2026-11-26) |
| Haiku and Sonnet, layout queries: kappa on the line | 0.699 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-layout-queries-kappa-on-the-line]/value` (2026-11-26) |
| Opus: fixed tenth, pairs | 103 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-fixed-tenth-pairs]/value` (2026-11-26) |
| Opus and Sonnet: same side of the relevance line | 93.2% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-sonnet-same-side-of-the-relevance-line]/value` (2026-11-26) |
| Opus and Sonnet: same side of the line, interval low end | 87.4% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-sonnet-same-side-of-the-line-interval-low-end]/value` (2026-11-26) |
| Opus and Sonnet: same side of the line, interval high end | 98.1% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-sonnet-same-side-of-the-line-interval-high-end]/value` (2026-11-26) |
| Opus and Sonnet: Cohen's kappa on the line | 0.749 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-sonnet-cohen-s-kappa-on-the-line]/value` (2026-11-26) |
| Opus and Sonnet: kappa on the line, interval low end | 0.536 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-sonnet-kappa-on-the-line-interval-low-end]/value` (2026-11-26) |
| Opus and Sonnet: kappa on the line, interval high end | 0.912 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-sonnet-kappa-on-the-line-interval-high-end]/value` (2026-11-26) |
| Opus and Sonnet: same grade, 0 to 3 | 74.8% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-sonnet-same-grade-0-to-3]/value` (2026-11-26) |
| Opus and Sonnet: quadratic-weighted kappa | 0.696 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-sonnet-quadratic-weighted-kappa]/value` (2026-11-26) |
| Opus and Haiku: same side of the relevance line | 88.3% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-haiku-same-side-of-the-relevance-line]/value` (2026-11-26) |
| Opus and Haiku: same side of the line, interval low end | 81.6% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-haiku-same-side-of-the-line-interval-low-end]/value` (2026-11-26) |
| Opus and Haiku: same side of the line, interval high end | 94.2% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-haiku-same-side-of-the-line-interval-high-end]/value` (2026-11-26) |
| Opus and Haiku: Cohen's kappa on the line | 0.636 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-haiku-cohen-s-kappa-on-the-line]/value` (2026-11-26) |
| Opus and Haiku: kappa on the line, interval low end | 0.429 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-haiku-kappa-on-the-line-interval-low-end]/value` (2026-11-26) |
| Opus and Haiku: kappa on the line, interval high end | 0.807 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-haiku-kappa-on-the-line-interval-high-end]/value` (2026-11-26) |
| Opus and Haiku: same grade, 0 to 3 | 80.6% | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-haiku-same-grade-0-to-3]/value` (2026-11-26) |
| Opus and Haiku: quadratic-weighted kappa | 0.732 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-and-haiku-quadratic-weighted-kappa]/value` (2026-11-26) |
| Haiku: fixed tenth, files called relevant | 26 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-fixed-tenth-files-called-relevant]/value` (2026-11-26) |
| Opus: fixed tenth, files called relevant | 14 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-fixed-tenth-files-called-relevant]/value` (2026-11-26) |
| Sonnet: fixed tenth, files called relevant | 19 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=sonnet-fixed-tenth-files-called-relevant]/value` (2026-11-26) |
| Haiku and Sonnet differ on the line: pairs | 122 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=haiku-and-sonnet-differ-on-the-line-pairs]/value` (2026-11-26) |
| Opus sided with Sonnet where Haiku and Sonnet differ | 95 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-sided-with-sonnet-where-haiku-and-sonnet-differ]/value` (2026-11-26) |
| Opus sided with Haiku where Haiku and Sonnet differ | 27 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=opus-sided-with-haiku-where-haiku-and-sonnet-differ]/value` (2026-11-26) |
| Median of three: files called relevant | 244 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=median-of-three-files-called-relevant]/value` (2026-11-26) |
| Median of three: files that become relevant | 16 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=median-of-three-files-that-become-relevant]/value` (2026-11-26) |
| Median of three: files that stop being relevant | 11 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=median-of-three-files-that-stop-being-relevant]/value` (2026-11-26) |
| ours under sonnet labels: recall@20 | 0.893 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-under-sonnet-labels-recall-20]/value` (2026-11-26) |
| ours under sonnet labels: ndcg@10 | 0.800 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-under-sonnet-labels-ndcg-10]/value` (2026-11-26) |
| GitHub code search keywords under sonnet labels: recall@20 | 0.402 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=github-keywords-under-sonnet-labels-recall-20]/value` (2026-11-26) |
| GitHub code search keywords under sonnet labels: ndcg@10 | 0.305 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=github-keywords-under-sonnet-labels-ndcg-10]/value` (2026-11-26) |
| searchcode keywords under sonnet labels: recall@20 | 0.369 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=searchcode-keywords-under-sonnet-labels-recall-20]/value` (2026-11-26) |
| searchcode keywords under sonnet labels: ndcg@10 | 0.282 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=searchcode-keywords-under-sonnet-labels-ndcg-10]/value` (2026-11-26) |
| ours minus GitHub code search keywords under sonnet labels: recall@20 | 0.491 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-github-keywords-under-sonnet-labels-recall-20]/value` (2026-11-26) |
| ours minus GitHub code search keywords under sonnet labels: ndcg@10 | 0.495 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-github-keywords-under-sonnet-labels-ndcg-10]/value` (2026-11-26) |
| ours minus searchcode keywords under sonnet labels: recall@20 | 0.525 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-searchcode-keywords-under-sonnet-labels-recall-20]/value` (2026-11-26) |
| ours minus searchcode keywords under sonnet labels: ndcg@10 | 0.518 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-searchcode-keywords-under-sonnet-labels-ndcg-10]/value` (2026-11-26) |
| ours under haiku labels: recall@20 | 0.881 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-under-haiku-labels-recall-20]/value` (2026-11-26) |
| ours under haiku labels: ndcg@10 | 0.815 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-under-haiku-labels-ndcg-10]/value` (2026-11-26) |
| GitHub code search keywords under haiku labels: recall@20 | 0.398 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=github-keywords-under-haiku-labels-recall-20]/value` (2026-11-26) |
| GitHub code search keywords under haiku labels: ndcg@10 | 0.331 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=github-keywords-under-haiku-labels-ndcg-10]/value` (2026-11-26) |
| searchcode keywords under haiku labels: recall@20 | 0.369 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=searchcode-keywords-under-haiku-labels-recall-20]/value` (2026-11-26) |
| searchcode keywords under haiku labels: ndcg@10 | 0.295 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=searchcode-keywords-under-haiku-labels-ndcg-10]/value` (2026-11-26) |
| ours minus GitHub code search keywords under haiku labels: recall@20 | 0.482 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-github-keywords-under-haiku-labels-recall-20]/value` (2026-11-26) |
| ours minus GitHub code search keywords under haiku labels: ndcg@10 | 0.484 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-github-keywords-under-haiku-labels-ndcg-10]/value` (2026-11-26) |
| ours minus searchcode keywords under haiku labels: recall@20 | 0.511 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-searchcode-keywords-under-haiku-labels-recall-20]/value` (2026-11-26) |
| ours minus searchcode keywords under haiku labels: ndcg@10 | 0.520 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-searchcode-keywords-under-haiku-labels-ndcg-10]/value` (2026-11-26) |
| ours under median of three labels: recall@20 | 0.889 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-under-median-of-three-labels-recall-20]/value` (2026-11-26) |
| ours under median of three labels: ndcg@10 | 0.792 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-under-median-of-three-labels-ndcg-10]/value` (2026-11-26) |
| GitHub code search keywords under median of three labels: recall@20 | 0.408 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=github-keywords-under-median-of-three-labels-recall-20]/value` (2026-11-26) |
| GitHub code search keywords under median of three labels: ndcg@10 | 0.307 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=github-keywords-under-median-of-three-labels-ndcg-10]/value` (2026-11-26) |
| searchcode keywords under median of three labels: recall@20 | 0.371 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=searchcode-keywords-under-median-of-three-labels-recall-20]/value` (2026-11-26) |
| searchcode keywords under median of three labels: ndcg@10 | 0.276 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=searchcode-keywords-under-median-of-three-labels-ndcg-10]/value` (2026-11-26) |
| ours minus GitHub code search keywords under median of three labels: recall@20 | 0.481 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-github-keywords-under-median-of-three-labels-recall-20]/value` (2026-11-26) |
| ours minus GitHub code search keywords under median of three labels: ndcg@10 | 0.484 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-github-keywords-under-median-of-three-labels-ndcg-10]/value` (2026-11-26) |
| ours minus searchcode keywords under median of three labels: recall@20 | 0.518 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-searchcode-keywords-under-median-of-three-labels-recall-20]/value` (2026-11-26) |
| ours minus searchcode keywords under median of three labels: ndcg@10 | 0.516 | `eval/benchmark/sources/held-out-judges.json` `/figures[key=ours-minus-searchcode-keywords-under-median-of-three-labels-ndcg-10]/value` (2026-11-26) |

## Track B: 9 cross-repo queries (final)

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

## Agent level, a pilot: 7 cases, one run with the pack and one without (final)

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
| guard-exact-mit, with: graders passed | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-with-graders-passed]/value` (2026-11-13) |
| guard-exact-mit, with: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-with-graders-total]/value` (2026-11-13) |
| guard-exact-mit, with: sources cited | 1 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-with-sources-cited]/value` (2026-11-13) |
| guard-exact-mit, with: sources verified | 1 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-with-sources-verified]/value` (2026-11-13) |
| guard-exact-mit, with: cost, usd | $0.37 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-with-cost-usd]/value` (2026-11-13) |
| guard-exact-mit, with: turns | 15 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-with-turns]/value` (2026-11-13) |
| guard-exact-mit, with: seconds | 179 s | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-with-seconds]/value` (2026-11-13) |
| guard-exact-mit, with: cost per verified source | $0.37 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-with-cost-per-verified-source]/value` (2026-11-13) |
| guard-exact-mit, without: graders passed | 1 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-without-graders-passed]/value` (2026-11-13) |
| guard-exact-mit, without: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-without-graders-total]/value` (2026-11-13) |
| guard-exact-mit, without: sources cited | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-without-sources-cited]/value` (2026-11-13) |
| guard-exact-mit, without: sources verified | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-without-sources-verified]/value` (2026-11-13) |
| guard-exact-mit, without: cost, usd | $0.15 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-without-cost-usd]/value` (2026-11-13) |
| guard-exact-mit, without: turns | 5 | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-without-turns]/value` (2026-11-13) |
| guard-exact-mit, without: seconds | 98 s | `eval/benchmark/sources/agent-level.json` `/figures[key=guard-exact-mit-without-seconds]/value` (2026-11-13) |
| labelled-explorer-mcp, with: graders passed | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-with-graders-passed]/value` (2026-11-13) |
| labelled-explorer-mcp, with: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-with-graders-total]/value` (2026-11-13) |
| labelled-explorer-mcp, with: sources cited | 41 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-with-sources-cited]/value` (2026-11-13) |
| labelled-explorer-mcp, with: sources verified | 39 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-with-sources-verified]/value` (2026-11-13) |
| labelled-explorer-mcp, with: cost, usd | $2.13 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-with-cost-usd]/value` (2026-11-13) |
| labelled-explorer-mcp, with: turns | 51 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-with-turns]/value` (2026-11-13) |
| labelled-explorer-mcp, with: seconds | 1,177 s | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-with-seconds]/value` (2026-11-13) |
| labelled-explorer-mcp, with: cost per verified source | $0.05 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-with-cost-per-verified-source]/value` (2026-11-13) |
| labelled-explorer-mcp, without: graders passed | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-without-graders-passed]/value` (2026-11-13) |
| labelled-explorer-mcp, without: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-without-graders-total]/value` (2026-11-13) |
| labelled-explorer-mcp, without: sources cited | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-without-sources-cited]/value` (2026-11-13) |
| labelled-explorer-mcp, without: sources verified | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-without-sources-verified]/value` (2026-11-13) |
| labelled-explorer-mcp, without: cost, usd | $0.89 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-without-cost-usd]/value` (2026-11-13) |
| labelled-explorer-mcp, without: turns | 18 | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-without-turns]/value` (2026-11-13) |
| labelled-explorer-mcp, without: seconds | 340 s | `eval/benchmark/sources/agent-level.json` `/figures[key=labelled-explorer-mcp-without-seconds]/value` (2026-11-13) |
| miner-mcp-server, with: graders passed | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-with-graders-passed]/value` (2026-11-13) |
| miner-mcp-server, with: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-with-graders-total]/value` (2026-11-13) |
| miner-mcp-server, with: sources cited | 29 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-with-sources-cited]/value` (2026-11-13) |
| miner-mcp-server, with: sources verified | 29 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-with-sources-verified]/value` (2026-11-13) |
| miner-mcp-server, with: cost, usd | $1.91 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-with-cost-usd]/value` (2026-11-13) |
| miner-mcp-server, with: turns | 48 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-with-turns]/value` (2026-11-13) |
| miner-mcp-server, with: seconds | 1,247 s | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-with-seconds]/value` (2026-11-13) |
| miner-mcp-server, with: cost per verified source | $0.07 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-with-cost-per-verified-source]/value` (2026-11-13) |
| miner-mcp-server, without: graders passed | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-without-graders-passed]/value` (2026-11-13) |
| miner-mcp-server, without: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-without-graders-total]/value` (2026-11-13) |
| miner-mcp-server, without: sources cited | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-without-sources-cited]/value` (2026-11-13) |
| miner-mcp-server, without: sources verified | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-without-sources-verified]/value` (2026-11-13) |
| miner-mcp-server, without: cost, usd | $0.24 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-without-cost-usd]/value` (2026-11-13) |
| miner-mcp-server, without: turns | 10 | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-without-turns]/value` (2026-11-13) |
| miner-mcp-server, without: seconds | 120 s | `eval/benchmark/sources/agent-level.json` `/figures[key=miner-mcp-server-without-seconds]/value` (2026-11-13) |
| precedent-retry-diff, with: graders passed | 2 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-with-graders-passed]/value` (2026-11-13) |
| precedent-retry-diff, with: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-with-graders-total]/value` (2026-11-13) |
| precedent-retry-diff, with: sources cited | 23 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-with-sources-cited]/value` (2026-11-13) |
| precedent-retry-diff, with: sources verified | 21 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-with-sources-verified]/value` (2026-11-13) |
| precedent-retry-diff, with: cost, usd | $2.18 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-with-cost-usd]/value` (2026-11-13) |
| precedent-retry-diff, with: turns | 35 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-with-turns]/value` (2026-11-13) |
| precedent-retry-diff, with: seconds | 1,048 s | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-with-seconds]/value` (2026-11-13) |
| precedent-retry-diff, with: cost per verified source | $0.10 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-with-cost-per-verified-source]/value` (2026-11-13) |
| precedent-retry-diff, without: graders passed | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-without-graders-passed]/value` (2026-11-13) |
| precedent-retry-diff, without: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-without-graders-total]/value` (2026-11-13) |
| precedent-retry-diff, without: sources cited | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-without-sources-cited]/value` (2026-11-13) |
| precedent-retry-diff, without: sources verified | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-without-sources-verified]/value` (2026-11-13) |
| precedent-retry-diff, without: cost, usd | $0.15 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-without-cost-usd]/value` (2026-11-13) |
| precedent-retry-diff, without: turns | 6 | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-without-turns]/value` (2026-11-13) |
| precedent-retry-diff, without: seconds | 98 s | `eval/benchmark/sources/agent-level.json` `/figures[key=precedent-retry-diff-without-seconds]/value` (2026-11-13) |
| prior-art-retry-backoff, with: graders passed | 1 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-with-graders-passed]/value` (2026-11-13) |
| prior-art-retry-backoff, with: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-with-graders-total]/value` (2026-11-13) |
| prior-art-retry-backoff, with: sources cited | 24 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-with-sources-cited]/value` (2026-11-13) |
| prior-art-retry-backoff, with: sources verified | 24 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-with-sources-verified]/value` (2026-11-13) |
| prior-art-retry-backoff, with: cost, usd | $2.48 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-with-cost-usd]/value` (2026-11-13) |
| prior-art-retry-backoff, with: turns | 59 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-with-turns]/value` (2026-11-13) |
| prior-art-retry-backoff, with: seconds | 936 s | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-with-seconds]/value` (2026-11-13) |
| prior-art-retry-backoff, with: cost per verified source | $0.10 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-with-cost-per-verified-source]/value` (2026-11-13) |
| prior-art-retry-backoff, without: graders passed | 1 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-without-graders-passed]/value` (2026-11-13) |
| prior-art-retry-backoff, without: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-without-graders-total]/value` (2026-11-13) |
| prior-art-retry-backoff, without: sources cited | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-without-sources-cited]/value` (2026-11-13) |
| prior-art-retry-backoff, without: sources verified | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-without-sources-verified]/value` (2026-11-13) |
| prior-art-retry-backoff, without: cost, usd | $0.73 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-without-cost-usd]/value` (2026-11-13) |
| prior-art-retry-backoff, without: turns | 10 | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-without-turns]/value` (2026-11-13) |
| prior-art-retry-backoff, without: seconds | 279 s | `eval/benchmark/sources/agent-level.json` `/figures[key=prior-art-retry-backoff-without-seconds]/value` (2026-11-13) |
| scout-retry-tests, with: graders passed | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-with-graders-passed]/value` (2026-11-13) |
| scout-retry-tests, with: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-with-graders-total]/value` (2026-11-13) |
| scout-retry-tests, with: sources cited | 27 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-with-sources-cited]/value` (2026-11-13) |
| scout-retry-tests, with: sources verified | 27 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-with-sources-verified]/value` (2026-11-13) |
| scout-retry-tests, with: cost, usd | $2.03 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-with-cost-usd]/value` (2026-11-13) |
| scout-retry-tests, with: turns | 37 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-with-turns]/value` (2026-11-13) |
| scout-retry-tests, with: seconds | 998 s | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-with-seconds]/value` (2026-11-13) |
| scout-retry-tests, with: cost per verified source | $0.08 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-with-cost-per-verified-source]/value` (2026-11-13) |
| scout-retry-tests, without: graders passed | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-without-graders-passed]/value` (2026-11-13) |
| scout-retry-tests, without: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-without-graders-total]/value` (2026-11-13) |
| scout-retry-tests, without: sources cited | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-without-sources-cited]/value` (2026-11-13) |
| scout-retry-tests, without: sources verified | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-without-sources-verified]/value` (2026-11-13) |
| scout-retry-tests, without: cost, usd | $0.18 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-without-cost-usd]/value` (2026-11-13) |
| scout-retry-tests, without: turns | 9 | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-without-turns]/value` (2026-11-13) |
| scout-retry-tests, without: seconds | 113 s | `eval/benchmark/sources/agent-level.json` `/figures[key=scout-retry-tests-without-seconds]/value` (2026-11-13) |
| usage-httpx-async, with: graders passed | 2 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-with-graders-passed]/value` (2026-11-13) |
| usage-httpx-async, with: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-with-graders-total]/value` (2026-11-13) |
| usage-httpx-async, with: sources cited | 33 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-with-sources-cited]/value` (2026-11-13) |
| usage-httpx-async, with: sources verified | 33 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-with-sources-verified]/value` (2026-11-13) |
| usage-httpx-async, with: cost, usd | $2.42 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-with-cost-usd]/value` (2026-11-13) |
| usage-httpx-async, with: turns | 56 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-with-turns]/value` (2026-11-13) |
| usage-httpx-async, with: seconds | 1,572 s | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-with-seconds]/value` (2026-11-13) |
| usage-httpx-async, with: cost per verified source | $0.07 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-with-cost-per-verified-source]/value` (2026-11-13) |
| usage-httpx-async, without: graders passed | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-without-graders-passed]/value` (2026-11-13) |
| usage-httpx-async, without: graders total | 3 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-without-graders-total]/value` (2026-11-13) |
| usage-httpx-async, without: sources cited | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-without-sources-cited]/value` (2026-11-13) |
| usage-httpx-async, without: sources verified | 0 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-without-sources-verified]/value` (2026-11-13) |
| usage-httpx-async, without: cost, usd | $0.12 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-without-cost-usd]/value` (2026-11-13) |
| usage-httpx-async, without: turns | 4 | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-without-turns]/value` (2026-11-13) |
| usage-httpx-async, without: seconds | 73 s | `eval/benchmark/sources/agent-level.json` `/figures[key=usage-httpx-async-without-seconds]/value` (2026-11-13) |

## Tokens per relevant hit (final)

As of 2026-11-19.

Caveat: Recorded on the v0.1 build, whose answers show only the lines of each chunk that hold the most query words. Counted in o200k_base tokens, an approximation of Claude's. Ours also carries each hit's licence class and an automated licence verdict, which the other tools' answers do not.

| number | value | source |
|---|---|---|
| published: ours | 1,806 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=engineering-corpus][form=query]/tokens_per_relevant_hit` (2026-11-19) |
| published: GitHub code search keywords | 941 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=github][form=keywords]/tokens_per_relevant_hit` (2026-11-19) |
| published: searchcode keywords | 1,351 | `eval/benchmark/sources/track-a.json` `/tracks[id=A]/tools[tool=searchcode][form=keywords]/tokens_per_relevant_hit` (2026-11-19) |

## Abstention: no-answer controls and the answerable queries that also abstain (interim)

As of 2026-11-12.

Caveat: Measured on the build with the no_strong_match calibration of 2026-11-12, with the line it ships: every no-answer control abstains on both indexes, and a few answerable queries abstain with them. The 124 track A answers are unchanged. Re-measured on the frozen engine.

| number | value | source |
|---|---|---|
| gate index: no-answer controls that abstain | 7 | `eval/benchmark/sources/abstention-gate.json` `/controls_flagged` (2026-11-12) |
| gate index: no-answer controls asked | 7 | `eval/benchmark/sources/abstention-gate.json` `/controls_total` (2026-11-12) |
| gate index: answerable queries that also abstain | 4 | `eval/benchmark/sources/abstention-gate.json` `/answerable_flagged` (2026-11-12) |
| gate index: answerable queries asked | 133 | `eval/benchmark/sources/abstention-gate.json` `/answerable_total` (2026-11-12) |
| compare index: no-answer controls that abstain | 7 | `eval/benchmark/sources/abstention-compare.json` `/controls_flagged` (2026-11-12) |
| compare index: no-answer controls asked | 7 | `eval/benchmark/sources/abstention-compare.json` `/controls_total` (2026-11-12) |
| compare index: answerable queries that also abstain | 2 | `eval/benchmark/sources/abstention-compare.json` `/answerable_flagged` (2026-11-12) |
| compare index: answerable queries asked | 19 | `eval/benchmark/sources/abstention-compare.json` `/answerable_total` (2026-11-12) |

## corpus_explore: coverage and purity of its approach groups (interim)

As of 2026-11-12.

Caveat: 19 compare problems and 51 mechanism labels (one judge model, the mechanism labeller). The grouping cut stays at 0.40 because the leave-one-problem-out gain has an interval that reaches zero; the owner decides at the freeze whether corpus_explore ships in v0.1.

| number | value | source |
|---|---|---|
| coverage of the reference approaches | 0.333 | `eval/benchmark/sources/explore-score.json` `/explore/all/coverage` (2026-11-12) |
| purity of the options | 0.556 | `eval/benchmark/sources/explore-score.json` `/explore/all/purity` (2026-11-12) |
| compare problems scored | 19 | `eval/benchmark/sources/explore-score.json` `/explore/all/problems` (2026-11-12) |
| leave-one-problem-out change in the objective | +0.122 | `eval/benchmark/sources/explore-cut.json` `/held_out/objective/change` (2026-11-12) |
| ... interval, low end | -0.014 | `eval/benchmark/sources/explore-cut.json` `/held_out/objective/low` (2026-11-12) |
| ... interval, high end | +0.301 | `eval/benchmark/sources/explore-cut.json` `/held_out/objective/high` (2026-11-12) |
| grouping cut kept | 0.400 | `eval/benchmark/sources/explore-cut.json` `/recommended_cut` (2026-11-12) |

## Agent pilot: what one design-explorer answer costs (interim)

As of 2026-11-12.

Caveat: One case, one run per arm (n=1), the harness's default model, claude-opus-5-5 (read from the same day's stopped subagent run; the pilot's own result files do not record it), the server a dev build; no interval can be drawn from one run. The subagent run was stopped by us before it finished, so it shows effort, not a cost. A user pays this from their own limit.

| number | value | source |
|---|---|---|
| with the pack: cost | $4.81 | `eval/benchmark/sources/agent-pilot.json` `/with/costUsd` (2026-11-12) |
| with the pack: turns | 39 | `eval/benchmark/sources/agent-pilot.json` `/with/turns` (2026-11-12) |
| with the pack: seconds | 1,211 s | `eval/benchmark/sources/agent-pilot.json` `/with/durationSeconds` (2026-11-12) |
| with the pack: graders passed | 1.000 | `eval/benchmark/sources/agent-pilot.json` `/with/score` (2026-11-12) |
| without the pack: cost | $1.68 | `eval/benchmark/sources/agent-pilot.json` `/without/costUsd` (2026-11-12) |
| without the pack: turns | 17 | `eval/benchmark/sources/agent-pilot.json` `/without/turns` (2026-11-12) |
| without the pack: seconds | 371 s | `eval/benchmark/sources/agent-pilot.json` `/without/durationSeconds` (2026-11-12) |
| without the pack: graders passed | 0.000 | `eval/benchmark/sources/agent-pilot.json` `/without/score` (2026-11-12) |
| with the pack: findings cited in the reply | 16 | `eval/benchmark/sources/agent-pilot.json` `/findings_cited_with` (2026-11-12) |
| subagent run, stopped unfinished: model calls | 22 | `eval/benchmark/sources/agent-pilot.json` `/stopped_subagent/model_calls` (2026-11-12) |
| subagent run, stopped unfinished: output tokens | 60,247 | `eval/benchmark/sources/agent-pilot.json` `/stopped_subagent/output_tokens` (2026-11-12) |
| subagent run, stopped unfinished: of them thinking | 50,309 | `eval/benchmark/sources/agent-pilot.json` `/stopped_subagent/thinking_tokens` (2026-11-12) |
| subagent run, stopped unfinished: seconds | 935 s | `eval/benchmark/sources/agent-pilot.json` `/stopped_subagent/seconds` (2026-11-12) |
| cost with the pack against without | 2.9x | ratio of without the pack: cost, with the pack: cost |
| cost per cited finding, with the pack | $0.30 | per_unit of with the pack: findings cited in the reply, with the pack: cost |

## One prior-art brief: what it costs and where the cost goes (interim)

As of 2026-11-13.

Caveat: One run (n=1) of the shipped prior-art researcher on one question (retrying a failed LLM or HTTP request) against the 14-repo index, on claude-opus-5-5 (Opus 5.5, from the trace), the server a dev build; no interval can be drawn from one run. The cost is at list price and is what a user pays from their own limit. The agent already sent several calls in one turn; most of the cost is the model thinking, and the page's sources were found well before its last calls. A leaner definition of the agent is being tested against this one (evals/AB-PRIOR-ART.md); this headline is the shipped agent's.

| number | value | source |
|---|---|---|
| cost | $3.68 | `eval/benchmark/sources/brief-run.json` `/costUsd` (2026-11-13) |
| seconds | 862 s | `eval/benchmark/sources/brief-run.json` `/durationSeconds` (2026-11-13) |
| corpus calls | 52 | `eval/benchmark/sources/brief-run.json` `/subagent/calls` (2026-11-13) |
| model turns | 12 | `eval/benchmark/sources/brief-run.json` `/subagent/model_turns` (2026-11-13) |
| most calls in one turn | 6 | `eval/benchmark/sources/brief-run.json` `/subagent/most_calls_in_a_turn` (2026-11-13) |
| output tokens | 99,224 | `eval/benchmark/sources/brief-run.json` `/run/output_tokens` (2026-11-13) |
| thinking tokens | 79,495 | `eval/benchmark/sources/brief-run.json` `/run/thinking_tokens` (2026-11-13) |
| sources cited | 21 | `eval/benchmark/sources/brief-run.json` `/page/sources` (2026-11-13) |
| sources on the page by call 20 | 17 | `eval/benchmark/sources/brief-run.json` `/page/by_call/20` (2026-11-13) |
| call by which 90% of the sources had appeared | 27 | `eval/benchmark/sources/brief-run.json` `/page/last_90_call` (2026-11-13) |
| calls after 90% | 25 | `eval/benchmark/sources/brief-run.json` `/page/calls_after_90` (2026-11-13) |
| page words | 1,648 | `eval/benchmark/sources/brief-run.json` `/page/words` (2026-11-13) |
| cost per cited source | $0.18 | per_unit of sources cited, cost |
| thinking share of the output tokens | 0.801 | share of output tokens, thinking tokens |
| share of the calls after 90% of the sources | 0.481 | share of corpus calls, calls after 90% |

## Embedding model choice: the engine's model against a smaller one and two larger ones (final)

As of 2026-10-29.

Caveat: The engine embeds with granite-embedding-english-r2. Here it stands against granite-embedding-small-english-r2, the smaller model of the same family, and against two larger models, with each model's ranking fused with a BM25 keyword ranking by a convex combination, as the engine does. They are scored on the bake-off's own queries and labels (the hand-written proofs plus the judges' grades, a file counting as relevant at median grade 2 or more) as they stood when the grades were merged: the queries scored and the chunks fetched per query are shown below. These are not the benchmark's 124 queries and final labels, where the engine scores differently, so no number here compares with the benchmark's tables: compare the four models with each other only. nDCG@10 and nDCG@5 read the order of the files and Recall@20 whether a relevant file is in the first twenty. The smaller model's Recall@20 is slightly higher than the engine's model's: it finds as many relevant files and ranks them lower. Files no judge graded count as not relevant; the engine's model's top five files were all graded and the smaller model's nearly all, so the smaller model's true score is not lower than shown. Measured once, and the judges are language models, not people.

| number | value | source |
|---|---|---|
| granite-embedding-english-r2 (the engine's model): nDCG@10 | 0.808 | `eval/benchmark/sources/model-choice-ranking.json` `/arms/granite-r2/ndcg@10` (2026-10-29) |
| granite-embedding-english-r2 (the engine's model): nDCG@5 | 0.793 | `eval/benchmark/sources/model-choice-ranking.json` `/arms/granite-r2/ndcg@5` (2026-10-29) |
| granite-embedding-english-r2 (the engine's model): Recall@20 | 0.888 | `eval/benchmark/sources/model-choice-ranking.json` `/arms/granite-r2/recall@20` (2026-10-29) |
| granite-embedding-small-english-r2: nDCG@10 | 0.781 | `eval/benchmark/sources/model-choice-ranking.json` `/arms/granite-small-r2/ndcg@10` (2026-10-29) |
| granite-embedding-small-english-r2: nDCG@5 | 0.760 | `eval/benchmark/sources/model-choice-ranking.json` `/arms/granite-small-r2/ndcg@5` (2026-10-29) |
| granite-embedding-small-english-r2: Recall@20 | 0.891 | `eval/benchmark/sources/model-choice-ranking.json` `/arms/granite-small-r2/recall@20` (2026-10-29) |
| Qwen3-Embedding-0.6B: nDCG@10 | 0.771 | `eval/benchmark/sources/model-choice-ranking.json` `/arms/qwen3-0.6b/ndcg@10` (2026-10-29) |
| papr-embed-code-1-0.6b: nDCG@10 | 0.781 | `eval/benchmark/sources/model-choice-ranking.json` `/arms/papr-code-1-0.6b/ndcg@10` (2026-10-29) |
| queries scored | 133 | `eval/benchmark/sources/model-choice-ranking.json` `/queries` (2026-10-29) |
| chunks fetched per query | 50 | `eval/benchmark/sources/model-choice-ranking.json` `/chunks_per_query` (2026-10-29) |

## Embedding model choice: EmbeddingGemma 2 against the engine's model (final)

As of 2026-11-02.

Caveat: EmbeddingGemma 2 (google/embeddinggemma-2) against granite-embedding-english-r2, with each model's ranking fused with a BM25 keyword ranking by a convex combination, as the engine does, on the bake-off's gate queries and its judged labels of 2026-11-02. These labels are not the ones of the table above, and they are not the benchmark's final labels: compare the two models here with each other only. EmbeddingGemma 2 scored lower on nDCG@10 and on Recall@20, and it is far ahead on the Turkish queries: that is its one lead. The engine is built for English queries and Turkish ones are translated before they reach it. Read from the score table the run printed, whose figures are rounded to three decimals; measured once.

| number | value | source |
|---|---|---|
| granite-embedding-english-r2: nDCG@10 | 0.818 | `eval/benchmark/sources/model-choice-gemma.json` `/arms/granite-r2/ndcg@10` (2026-11-02) |
| granite-embedding-english-r2: Recall@20 | 0.920 | `eval/benchmark/sources/model-choice-gemma.json` `/arms/granite-r2/recall@20` (2026-11-02) |
| granite-embedding-english-r2: Turkish queries nDCG@10 | 0.380 | `eval/benchmark/sources/model-choice-gemma.json` `/arms/granite-r2/turkish ndcg@10` (2026-11-02) |
| EmbeddingGemma 2: nDCG@10 | 0.788 | `eval/benchmark/sources/model-choice-gemma.json` `/arms/embeddinggemma-2/ndcg@10` (2026-11-02) |
| EmbeddingGemma 2: Recall@20 | 0.899 | `eval/benchmark/sources/model-choice-gemma.json` `/arms/embeddinggemma-2/recall@20` (2026-11-02) |
| EmbeddingGemma 2: Turkish queries nDCG@10 | 0.623 | `eval/benchmark/sources/model-choice-gemma.json` `/arms/embeddinggemma-2/turkish ndcg@10` (2026-11-02) |

## Embedding model choice: NightJar-CodeSearch against the engine's model (interim)

As of 2026-11-01.

Caveat: NightJar-CodeSearch (Shuu12121/NightJar-CodeSearch-Embedding) against granite-embedding-english-r2, with each model's ranking fused with a BM25 keyword ranking by a convex combination, as the engine does, on the bake-off's gate queries with the chunks fetched per query shown below (the first table of this model choice fetched fewer, so the engine's model's Recall@20 differs a little between them). Two label states are shown and never mixed: the merged labels (the judges' grades with the proofs) and the hand-read proofs alone, which are the same for every model. The merged labels undercount NightJar, because a smaller share of its top five files was graded than of the engine's model's; it also scores lower on the proofs alone, so the result does not hang on that. NightJar is faster to embed (on MPS, Apple's GPU path, which the CPU speeds of this model choice do not compare with) and abstains better (the area under the curve of its top hit's score on the queries with no answer); neither outweighs the lower ranking. These figures are recorded in the bake-off's notes (the two tables are copied into eval/benchmark/model-choice-notes.md) and no score report for them was kept, so the status is interim.

| number | value | source |
|---|---|---|
| granite-embedding-english-r2: nDCG@10 | 0.808 | `eval/benchmark/sources/model-choice-nightjar.json` `/merged/granite-r2/ndcg@10` (2026-11-01) |
| granite-embedding-english-r2: Recall@20 | 0.893 | `eval/benchmark/sources/model-choice-nightjar.json` `/merged/granite-r2/recall@20` (2026-11-01) |
| granite-embedding-english-r2: share of its top five files a judge graded | 77% | `eval/benchmark/sources/model-choice-nightjar.json` `/merged/granite-r2/judged_share_top5` (2026-11-01) |
| NightJar-CodeSearch: nDCG@10 | 0.737 | `eval/benchmark/sources/model-choice-nightjar.json` `/merged/nightjar-codesearch/ndcg@10` (2026-11-01) |
| NightJar-CodeSearch: Recall@20 | 0.843 | `eval/benchmark/sources/model-choice-nightjar.json` `/merged/nightjar-codesearch/recall@20` (2026-11-01) |
| NightJar-CodeSearch: share of its top five files a judge graded | 68% | `eval/benchmark/sources/model-choice-nightjar.json` `/merged/nightjar-codesearch/judged_share_top5` (2026-11-01) |
| granite-embedding-english-r2: nDCG@10 on the hand-read proofs alone | 0.671 | `eval/benchmark/sources/model-choice-nightjar.json` `/proofs_only/granite-r2/ndcg@10` (2026-11-01) |
| NightJar-CodeSearch: nDCG@10 on the hand-read proofs alone | 0.625 | `eval/benchmark/sources/model-choice-nightjar.json` `/proofs_only/nightjar-codesearch/ndcg@10` (2026-11-01) |
| NightJar-CodeSearch: embedding speed on MPS (chunks/s) | 13.7 | `eval/benchmark/sources/model-choice-nightjar.json` `/nightjar_wins/mps_chunks_per_s` (2026-11-01) |
| NightJar-CodeSearch: abstention AUC | 0.98 | `eval/benchmark/sources/model-choice-nightjar.json` `/nightjar_wins/abstention_auc` (2026-11-01) |
| granite-embedding-english-r2: abstention AUC | 0.95 | `eval/benchmark/sources/model-choice-nightjar.json` `/nightjar_wins/granite_r2_abstention_auc` (2026-11-01) |
| chunks fetched per query | 100 | `eval/benchmark/sources/model-choice-nightjar.json` `/chunks_fetched` (2026-11-01) |

## Embedding model choice: CPU embedding speed of the two granite models (interim)

As of 2026-10-30.

Caveat: Measured once, on one Apple Mac with the CPU only and nothing else running, with PyTorch in fp32 on a sample of chunks of up to 2,048 tokens, at the batch size shown. The engine itself embeds through ONNX Runtime, not PyTorch, and on this Mac ONNX Runtime was slower than PyTorch in the bake-off's other measurements, so no number here says how long the engine's first index takes (the first-run headline does) and the ratio is the two models' speed under one runtime, not a promise of a shorter first index. The run's own log was not kept: the figures are the ones the bake-off's notes recorded the same day (the table is copied into eval/benchmark/model-choice-notes.md), so the status is interim until the run is repeated.

| number | value | source |
|---|---|---|
| granite-embedding-small-english-r2: chunks per second | 6.67 | `eval/benchmark/sources/model-choice-cpu-rates.json` `/arms/granite-small-r2/chunks_per_s` (2026-10-30) |
| granite-embedding-english-r2: chunks per second | 2.59 | `eval/benchmark/sources/model-choice-cpu-rates.json` `/arms/granite-r2/chunks_per_s` (2026-10-30) |
| chunks in the sample | 256 | `eval/benchmark/sources/model-choice-cpu-rates.json` `/sample_chunks` (2026-10-30) |
| batch size | 8 | `eval/benchmark/sources/model-choice-cpu-rates.json` `/batch` (2026-10-30) |
| the smaller model's speed against the engine's model's | 2.6x | ratio of granite-embedding-english-r2: chunks per second, granite-embedding-small-english-r2: chunks per second |

## Held-out, second set: 40 queries, answers recorded 2026-11-19, graded after launch (final)

As of 2026-11-19.

Caveat: 40 queries, one for each of 26 public issues and 14 documentation pages drawn at random from the indexed projects (the seed is a digest of the list of items, so nobody chose them). Each query was written from its item alone. A query's relevant files are its proofs, set by a fixed rule where the item allowed one and by judgement otherwise. The answers of five arms were recorded on 2026-11-19, before any change made from these queries, and are frozen: the ranked files of every arm for every query are tracked, and that file's sha256 is 6837f44926149df9101b4d5c7d20208d0f08f51111c029e92d03dae654505b84, so a change to any answer shows. The five arms are ours (the list the server returns), our semantic list alone and our keyword list alone (each file placed by the best rank any of its chunks holds in that one list), GitHub code search and searchcode. Nothing is graded yet and no score is shown. The grades come after the launch, from these recorded answers, and the scores will be published here whichever way they fall. GitHub code search and searchcode look at the upstream HEAD of the day they were asked, so their files are checked against the pinned commit when the grades are made. The figures count what each arm returned and say nothing about how good it was. The first held-out set, whose misses have fed ranking work, is spent for tuning; this set is the check on that work.

| number | value | source |
|---|---|---|
| ours: queries answered | 40 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=ours-queries-answered]/value` (2026-11-19) |
| ours: files in the first ten | 400 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=ours-files-in-the-first-ten]/value` (2026-11-19) |
| ours: files in the first twenty | 790 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=ours-files-in-the-first-twenty]/value` (2026-11-19) |
| semantic list alone: queries answered | 40 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=semantic-list-alone-queries-answered]/value` (2026-11-19) |
| semantic list alone: files in the first ten | 400 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=semantic-list-alone-files-in-the-first-ten]/value` (2026-11-19) |
| semantic list alone: files in the first twenty | 790 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=semantic-list-alone-files-in-the-first-twenty]/value` (2026-11-19) |
| keyword list alone: queries answered | 40 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=keyword-list-alone-queries-answered]/value` (2026-11-19) |
| keyword list alone: files in the first ten | 400 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=keyword-list-alone-files-in-the-first-ten]/value` (2026-11-19) |
| keyword list alone: files in the first twenty | 789 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=keyword-list-alone-files-in-the-first-twenty]/value` (2026-11-19) |
| GitHub code search keywords: queries answered | 31 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=github-keywords-queries-answered]/value` (2026-11-19) |
| GitHub code search keywords: files in the first ten | 209 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=github-keywords-files-in-the-first-ten]/value` (2026-11-19) |
| GitHub code search keywords: files in the first twenty | 341 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=github-keywords-files-in-the-first-twenty]/value` (2026-11-19) |
| searchcode keywords: queries answered | 31 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=searchcode-keywords-queries-answered]/value` (2026-11-19) |
| searchcode keywords: files in the first ten | 214 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=searchcode-keywords-files-in-the-first-ten]/value` (2026-11-19) |
| searchcode keywords: files in the first twenty | 346 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=searchcode-keywords-files-in-the-first-twenty]/value` (2026-11-19) |
| queries total | 40 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=queries-total]/value` (2026-11-19) |
| queries: issue | 26 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=queries-issue]/value` (2026-11-19) |
| queries: docs-page | 14 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=queries-docs-page]/value` (2026-11-19) |
| queries by rule | 21 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=queries-by-rule]/value` (2026-11-19) |
| queries by judgement | 19 | `eval/benchmark/sources/held-out2-score.json` `/figures[key=queries-by-judgement]/value` (2026-11-19) |

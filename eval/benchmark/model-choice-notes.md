# Model choice: two bake-off tables that no score report holds

The lines below are copied from the bake-off's working notes, which are not part of this repository. One clause that points
to other notes is left out, and so are the rows and columns of models and measures the kit does not read. The credibility
kit reads its NightJar-CodeSearch figures and its CPU speed figures from these lines (`python/engineering_corpus/bench/model_choice.py`),
and `eval/benchmark/sources/model-choice-nightjar.json` and `eval/benchmark/sources/model-choice-cpu-rates.json` name the
lines they read and a digest of them. No report file holds these figures, so the kit marks them interim.

## New embedding arms (2026-11-01; merged labels and proofs, 133 gate queries, fetched at 100 chunks)
| Arm | Labels | Dense nDCG@10 | CC nDCG@10 | CC nDCG@5 | CC R@20 | CC MRR | Turkish CC nDCG@10 | Judged share of its CC top 5 |
|---|---|---|---|---|---|---|---|---|
| granite-r2 | merged | 0.751 | 0.808 | 0.793 | 0.893 | 0.948 | 0.378 | 77% |
| nightjar-codesearch | merged | 0.613 | 0.737 | 0.725 | 0.843 | 0.902 | 0.330 | 68% |
| granite-r2 | proofs only | 0.712 | 0.671 | 0.641 | 0.903 | 0.635 | 0.235 | all |
| nightjar-codesearch | proofs only | 0.590 | 0.625 | 0.595 | 0.896 | 0.586 | 0.146 | all |

- **NightJar is out.** Merged labels undercount it, since only 68% of its top 5 are judged, but it also loses on the hand-read proofs, which are the same for every arm. No judge run is needed. Its one strength: 13.7 chunks/s and 14 ms per query on MPS, and dense abstention AUC 0.98 against 0.95.

## Embedding speed on the CPU

- **CPU embedding rates on a quiet CPU (2026-10-30 21:00; PyTorch fp32, batch 8, the 256-chunk sample, up to 2,048 tokens):**

  | Arm | Chunks/s |
  |---|---|
  | granite-small-r2 (384 dims) | 6.67 |
  | granite-r2 (768 dims) | 2.59 |

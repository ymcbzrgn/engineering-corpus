# A/B of the prior-art researcher: the agent as shipped against a lean draft

Status: designed and tested, not run. The code is `python/engineering_corpus/bench/ab_design.py` (tests in
`tests/test_bench_ab_design.py`), the cases are `evals/ab-prior-art-*`. Every number that a run would decide is
fixed here and in the code before any run, so no result can pick its own threshold.

## The question

One real brief of the shipped agent (read from the harness's trace, 2026-11-13) made 52 corpus calls in 12 model turns
of 2 to 6 calls each, so it already sends its calls together. 19 of the 21 sources its page cites had appeared by call
27 and the last 22 calls brought 2 of them; 80% of the run's output tokens were thinking; it cost $3.68 in 862 seconds.
The lean draft is written to cut that tail and the thinking: a call budget (about 25 calls, stop at 35), one
`corpus_compare` as the whole survey, reads of at most 80 lines made once, one search for decision records, the
library survey only after the pick, a stopping rule, a page of at most about 1,000 words, and in the front matter
`maxTurns: 40` and `effort: medium`.

The A/B asks one thing: is the lean agent clearly cheaper without being worse? "Cheaper" is the cost of one run.
"Not worse" is four guards on what the page gives the user (sources, mechanisms, graders, finished pages).

## The arms

Both arms run the same four cases through the Agent tool, as a user runs the agent. They are two plugin copies of the
pack rendered the same way, and only `agents/prior-art-researcher.md` differs.

- `current`: the pack as it is.
- `lean`: the draft put through the pack's own subagent renderer (so the tool list and the intro line are the pack's),
  with the draft's `max_turns` and `effort` written under the keys Claude Code documents for plugin agents:
  `maxTurns` and `effort` (https://code.claude.com/docs/en/plugins/components lists both as supported;
  https://code.claude.com/docs/en/sub-agents says an unrecognised key is ignored without an error). The draft's files
  spell the first one `max_turns`, which Claude Code would ignore; the draft's own notes say it becomes `maxTurns` when
  the pack accepts the parameters. The pack's parser (`pack/__init__.py:59`) accepts neither key yet, so the lean copy is
  patched by hand after rendering.
- Before any run: `diff -rq` of the two copies must list that one file and nothing else.
- Every run is pinned to Sonnet (`--model sonnet`, decided 2026-11-13, as the first agent-eval round and the launch-week round
  ran it); `decide` stops if the runs of a decision used more than one model, and the verdict records the model, which
  every published number from this A/B states. The one recorded brief that the lean draft was written from ran on Opus
  5.5 and is a different case (see the kit's `brief-run-cost`).
- Needs verification on the first lean run: that `maxTurns` and `effort` take effect. The run's trace shows the calls
  made and the thinking tokens; `CLAUDE_CODE_EFFORT_LEVEL`, if set in the environment, overrides `effort`, so it
  must be unset.
- Not in this A/B: the wording-only variant (the draft without the two parameters). If the lean agent wins, a second
  A/B can separate the wording from the parameters.

## The cases

`ab-prior-art-retry-backoff`, `-mcp`, `-streaming`, `-structured-output`: the four compare problems of
`eval/compare_queries.toml` that have mechanism labels (so the table can be scored) and that the agent can answer from
the 14-repo index, each in the problem's own words and with the same stated constraints (a small team, one machine, few
dependencies, MIT, Apache and BSD but not GPL). Graders: the suite's citation, licence and receipt patterns, the case's
LLM judge (Haiku, the harness default, identical for both arms) and `spawns-the-agent`.

## The precondition (gate G0)

The lean draft is only worth a run if the baseline shows what it is written to cut. Step 1's `prior-art-retry-backoff`
run (the skill arm, no subagent) must show all three: at least 30 tool calls, at least 30% of them after the
call by which 90% of the sources the page cites had appeared (one stray late source must not hide a long tail: on the
real brief the last new source came at call 49, the 90% mark at call 27), and at least 60% of its output tokens
thinking. Read them with
`python -m engineering_corpus.bench.ab_design baseline <step 1's output folder>` (`baseline_verdict`). Three verdicts:
`pattern` (go to the pilot's approval), `no-pattern` (the A/B is not run; that is reported, not argued with) and
`inconclusive`. A baseline is inconclusive when it cites fewer than 5 sources, when more than a quarter of its cited sources
never appear in a tool result (the tail would then be every call, whatever the run did), or when it ended on its turn
limit, a timeout or an error (`prior-art-retry-backoff` allows 30 turns, so a run that uses them all is cut off, not
finished). On `inconclusive` nothing is spent: it goes to the project's lead, who decides whether a second baseline
run is worth its cost.

## The design

- The unit is a pair, the same case once per arm. The first arm of a pair is random and balanced across all pairs, so
  neither arm always meets a warm prompt cache; cases are interleaved. The plan is seeded (`20261113`) and printed
  before anything runs: `python -m engineering_corpus.bench.ab_design plan ...`.
- Each run is `claude plugin eval <the arm's plugin> --ablation none --case <case> --runs 1 --keep-temp`, one at a time,
  under `bakeoff/guard.sh`, so the server's model is on the CPU and the run's memory and the disk are watched.
- Stage 0, the internal pilot, runs one pair per case (4 pairs, 8 runs, replicate 1). `decide --stage 0` reads the
  spread of the paired log cost differences and sets the number of pairs: `required_pairs` gives the number that shows
  a cost ratio's upper bound below 0.90 with 80% power when the true ratio is 0.70, rounded up to whole case blocks and
  kept between 8 and 16. The pilot's pairs stay in the final analysis. The pilot stops the A/B for two reasons only:
  harm (the lean agent left at least 2 pages unfinished and more than the current agent) or futility (a cost ratio of
  0.95 or more). It never adopts.
- At the planned number of pairs, `decide --stage final --pairs-needed N` applies the rule once.
  `plan --first-replicate 2 --first-position 8` plans the pairs after the pilot.

## The decision rule

The lean agent is adopted only if every line holds. Bounds are one-sided 95% on the mean of the paired differences
(Student's t); the cost is on the log scale, so the ratio is a geometric mean.

| Line | Threshold | Why this and not another |
|---|---|---|
| Cost ratio lean / current | upper bound below 0.90 and point estimate at most 0.75 | A saving under 10% does not pay for a changed agent; 0.75 is the saving worth shipping. |
| Cheaper in cases | at least 75% of the cases (3 of 4) | One expensive problem must not carry the mean. |
| Verified cited sources | lower bound of the difference no worse than -3 | A page cites about 20; the draft must not lose more than about a seventh. |
| Mechanism coverage | lower bound no worse than -0.15 | The share of the labelled reference approaches the table covers. |
| Graders passed | lower bound no worse than -0.15 | The harness's own scored graders, as a fraction. |
| Complete pages | lean at least 90% (8 of 8 at 8 pairs, 11 of 12 at 12) and at most one fewer than current | Budgets and stops can cut a page off: a page needs its receipt block and closing line. |

A source is verified only if its commit is the pin, its file is in the pinned tree and its line is in the file, read
in the corpus's own clones (`verify_citation`). Otherwise: `keep-current` (a guard failed, or the saving is not clear) or
`extend` (the pairs run so far are fewer than planned, or the saving looks likely at 0.85 or better but is not yet
shown): one block of four more pairs, at most up to 16; at the cap the rule decides (`--maximum`). Looks are at the
pilot, the planned count and at most one extension; nothing else is peeked at. All lines must hold, each at its own
one-sided 95% bound; the pilot's choice of the pair count and the one extension make that error rate nominal, not exact.

## Cost, time and the slot

From one real brief ($3.68, 862 s) and the design-explorer pilot ($4.81, 1,211 s), both on Opus 5.5: $3.7 to $4.8 and 14
to 20 minutes a run on that model, plus the server's start. The runs are pinned to Sonnet, which should cost less; no
Sonnet figure for these agents exists yet, so the figures in the table are an upper estimate from the Opus runs, to be refitted from
O25 step 1's Sonnet costs before the pilot is approved. Each invocation has a ceiling of $8 (`--max-cost-usd`, checked
before the run starts).

| Stage | Runs | Cost | Time |
|---|---|---|---|
| Pilot, 4 pairs | 8 | $30 to $38 | 2 to 3 h |
| 8 pairs in all | 16 | $59 to $77 | 4 to 5.5 h |
| 12 pairs | 24 | $89 to $115 | 6 to 8 h |
| 16 pairs (the cap) | 32 | $118 to $154 | 8 to 11 h |

These are spent money and a heavy job, so each stage needs the owner's yes with its cost, and the slot (one heavy job
at a time, daytime, a report every 15 minutes while it runs). The pilot is the only part to approve first: its verdict
sets the rest.

## What this cannot show

- Four problems on one 14-repo index and one model (Sonnet): it says nothing about other agents, other models (the
  recorded brief ran on Opus) or other questions.
- The pairs of one problem share that problem's effect, which the pairing removes, but not its interaction with the
  arm; the "cheaper in 3 of 4 cases" line is there for that reason.
- Mechanism coverage and verified sources measure what a page cites, not whether its pick is right for the user. The
  LLM judge's verdict is one of the graders, not a human's.
- `costUsd` is the harness's cost of the run, without the judge's (`judgeCostUsd` is separate). It includes the spawned
  agent's usage: on the real brief run it equals the trace's `total_cost_usd` ($3.6849), and 82,741 of the run's 99,224
  output tokens are the agent's. Each row keeps the agent's output and thinking tokens and the run's cache tokens (a
  trace gives those for the whole run only).
- A run that errors (a timeout, a failed spawn) is kept in the data with its error, counted as an incomplete page; a
  run that spawned no agent stops the reader and is repeated once in its slot, with the reason logged.
- Read on a real finished run (the shipped agent's brief, 2026-11-13): `--ablation none` keeps the arm name `with`, and
  the harness's `trace.jsonl` holds every event the reader needs (the agent's calls carry the Agent call's id, its page
  is the result of that call). Needs verification on the first A/B run: that `--keep-temp` leaves the trace at the
  `tracePath` the aggregate result names (the reader also looks beside `aggregate-result.json`).

## Recipe

```sh
# 0. gate G0, on step 1's output folder of the prior-art case (pattern, no-pattern or inconclusive)
uv run python -m engineering_corpus.bench.ab_design baseline <step 1 output folder>
# 1. two copies, rendered the same way, then the one-file change to `lean` and the diff check
uv run python -m engineering_corpus.pack --root data/agent-arms/ab/current --data-dir data/compare
uv run python -m engineering_corpus.pack --root data/agent-arms/ab/lean --data-dir data/compare
# in both: point .mcp.json's server at .venv/bin/corpus with `serve --data-dir <abs path>/data/compare`, and copy
# evals/ab-prior-art-* into <copy>/plugin/evals/; in lean: replace plugin/agents/prior-art-researcher.md as above
diff -rq data/agent-arms/ab/current/plugin data/agent-arms/ab/lean/plugin    # one line: that agent file
mkdir -p data/agent-arms/ab/runs
# 2. the plan, printed (runs nothing); then run its commands one at a time, in order
uv run python -m engineering_corpus.bench.ab_design plan --cases retry-backoff mcp streaming structured-output \
  --pairs-per-case 1 --current data/agent-arms/ab/current/plugin --lean data/agent-arms/ab/lean/plugin \
  --runs data/agent-arms/ab/runs
# 3. after the pilot's 8 runs
uv run python -m engineering_corpus.bench.ab_design decide data/agent-arms/ab --stage 0 \
  --labels data/compare-judge/mechanism-labels.json
# 4. after the planned pairs (N from the pilot), and after one extension if the verdict asked for it
uv run python -m engineering_corpus.bench.ab_design decide data/agent-arms/ab --stage final --pairs-needed N \
  --labels data/compare-judge/mechanism-labels.json
```

`decide` writes `decision-stage0.json` or `decision-stagefinal.json` into the root, with every run's row (cost, verified
sources, coverage, completeness, graders, calls, seconds, tokens, the page's size and the convergence curve) and the
verdict with its numbers. The A/B's outcome is the verdict, not a reading of the rows.

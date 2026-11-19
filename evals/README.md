# Agent pack eval

Twenty cases cover four of the pack's seven agents, five each, and run with Claude Code's `claude plugin eval`:
`miner-*` (corpus-miner), `explorer-*` (design-explorer), `usage-*` (usage-finder) and `guard-*` (provenance-guard).
The other three agents (prior-art-researcher, precedent-reviewer, test-scout) have one case each
(`prior-art-*`, `precedent-*`, `scout-*`), so every one of the seven agents has a case. All seven end their page with a
receipt block, and every case is refreshed for that: see the graders and "Launch week".

Each case has its prompt (`prompt.md`) and graders (`graders/*.md`):
- `uses-the-corpus` (free): the agent called its main corpus tool. With-only, since the baseline arm has no plugin.
- `cites-repo-at-sha` and `names-the-licence` (free): the reply cites `owner/repo@sha path:line`, with or without `github.com/` (or a pinned permalink) and
  gives a licence verdict. The two no-match provenance cases have neither, since the right answer cites nothing.
  `names-the-licence` accepts the licence a reply actually found, not one of three: any SPDX identifier the engine
  classifies (`KNOWN` in `crates/corpus-core/src/licence.rs`, GPL, LGPL, AGPL and MPL included), the plain names of the
  copyleft licences (`GPLv3`, `MPL 2.0`, `GNU General Public License`, `Mozilla Public License`) or the engine's
  verdict words (`Permissive:` with its colon, copyleft, copy with notice, pattern only, location only). All 18 graders
  hold one pattern, and `tests/test_evals_cases.py` fails when one differs or the engine learns an identifier the
  pattern misses.
- `has-the-receipt-block` (free): the reply ends with a receipt block, one line per source in the form the agents are
  told to write: `owner/repo@<40-character commit> | path:first-last | class P (MIT) | pattern only` (or `copied with
  notice | notice: ...`). `says-no-sources-cited` replaces it in the two no-match provenance cases, whose right answer
  is `No sources cited.`. `ends-with-the-closing-line` (free): every reply carries the line `Licence classes are
  automated verdicts, not legal advice.` These regexes check the form only. That each receipt resolves (the commit is
  the pin, the file is in the pinned tree, the lines are in the file, the licence id is the index's) and that an agent
  asked why searched the decision records (`corpus_search` with `kind="decision"`) are read from the run's own trace
  afterwards: `python -m engineering_corpus.bench.receipts <output folder>` (needs `--keep-temp`; see "Launch week").
- `judge` (an LLM call): the case's own pass and fail criteria, now including the receipt block (and, for the explorer
  cases, which ask why the projects chose their approach, the maintainers' own words from a decision record or a
  statement that none was found).

Each case allows 30 turns and 20 minutes (`timeout_seconds: 1200`): the default 300 seconds cut off the first run
with a real index (2026-11-04) before the agent had written its answer.
The labelled explorer cases and their twins allow 30 minutes (`timeout_seconds: 1800`): in the 2026-11-12 pilot one
design-explorer answer took 1,211 seconds against a 1,200-second cap.

The cases ask about the multi-repo eval corpus (`eval/compare.toml`: agent loops, tool calls, memory and LLM
clients), and the provenance cases quote two of its files: `tauricresearch/tradingagents@c454491 cli/display.py`
(Apache-2.0) and `microsoft/markitdown@7482c09 packages/markitdown-mcp/src/markitdown_mcp/__main__.py` (MIT).

## Running

Every run and every `judge` grader is a real model call on your account, so this runs by hand, with the owner's yes,
never in CI. The plugin's server must find an index of that corpus, but `claude plugin eval` gives each run a HOME and
an environment of its own (checked 2026-11-04: the server saw a temporary HOME, `UV_FIND_LINKS` reached it and
`ENGINEERING_CORPUS_DATA` did not). So render a copy of the plugin with the index's folder pinned, and until the
package is on PyPI, let uvx find a local wheel. A copy also stays under the eval's limit of 20,000 entries in a plugin
folder, which the repo itself exceeds.

```sh
uvx --from maturin==1.15.0 maturin build --strip --out dist      # a debug wheel is enough
root=$(mktemp -d)
plugin="$root/plugin"   # the pack writes the plugin into <root>/plugin, beside a marketplace file the eval does not need
uv run python -m engineering_corpus.pack --root "$root" --data-dir data/compare
cp -R evals "$plugin/"
UV_FIND_LINKS="$PWD/dist" claude plugin eval "$plugin" --mocks record --allow-real-servers \
  --allow-tools 'mcp__plugin_engineering-corpus_engineering-corpus__*' --no-publish --trust-plugin --runs 1
```

That copies every case folder in `evals/` (59: the original suite of twenty, the newer agents' cases, the agent-level arms and the A/B's), three runs each by default, which is not what any run of this suite wants. Filter with `--case '<glob>'` (the arms have one glob each) or use the launch-week loop, which copies only the 16.

The report stays on this machine (`--no-publish`), in `$plugin/evals/results/`. `--mocks record` would use stand-ins
from `evals/mocks/`; none are kept, so `--allow-real-servers` starts the real server.

## Launch week: the final pack, 16 cases

The original suite has 20 cases. Four ran in the first round (2026-11-04: `explorer-tool-loop`, `guard-exact-mit`,
`miner-retry-backoff`, `usage-httpx-async`); the other 16 run once in launch week on the final pack. The case
folders in `evals/` are more than that (the `subagent-*` twins, the `labelled-*` cases and the `ab-*` cases belong to
the agent-level arms and to the prior-art A/B), so the launch-week copy takes only the 16. Needs the owner's yes and
the PM's slot; nothing here runs by itself.

```sh
model=sonnet   # pinned (decided 2026-11-13) as round 1 and the launch-week round ran it; the harness default is claude-opus-5-5, about 2.4x the cost
root=$(mktemp -d); plugin="$root/plugin"; out="$PWD/data/agent-arms/launch-week"
uv run python -m engineering_corpus.pack --root "$root" --data-dir "$PWD/data/compare"
mkdir "$plugin/evals" "$out"
for dir in evals/*/; do
  case "$(basename "$dir")" in
    explorer-tool-loop|guard-exact-mit|miner-retry-backoff|usage-httpx-async) ;;   # ran on 2026-11-04
    miner-*|explorer-*|usage-*|guard-*) cp -R "$dir" "$plugin/evals/" ;;
  esac
done
UV_FIND_LINKS="$PWD/dist" caffeinate -i -s claude plugin eval "$plugin" --runs 1 -j 2 --max-cost-usd 35 --keep-temp \
  --model "$model" --mocks record --allow-real-servers --allow-tools 'mcp__plugin_engineering-corpus_engineering-corpus__*' \
  --no-publish --trust-plugin --output-dir "$out" --json "$out/result.json"
uv run python -m engineering_corpus.bench.receipts "$out"    # every receipt resolves; decision records were searched
```

`--keep-temp` keeps each run's `trace.jsonl`, which the receipt check reads (the page an agent wrote, every call it
made and with which arguments). `--runs 1` is needed: the default is three runs a case. The receipt check reads the
plugin arm only, prints one line per run and exits 1 on any problem; its report is `<output folder>/receipts.json`.
Besides the graders, a run passes when no line says `PROBLEMS`.

The three newer agents' cases (`prior-art-retry-backoff`, `precedent-retry-diff`, `scout-retry-tests`) are not in
the 16: O25 step 1 runs them on the final pack, and the same receipt check reads that run too.

Estimate (derived, not measured). The first round cost $6.99 for 8 runs on Sonnet (about $1.75 a case with both
arms), so 16 cases are about $28. Two things have changed since: the explorer and prior-art agents now search
decision records and every agent writes a receipt block, and the harness's default model is Opus, which is why the
model is pinned to Sonnet (the comparison with round 1 and the $28 stay meaningful). On the default model, one
design-explorer case cost $4.81 with the pack and $1.68 without (the 2026-11-12 pilot), against $1.96 for
`explorer-tool-loop` on Sonnet in the first round: the 16 cases on Opus would be well above the `--max-cost-usd 35`
ceiling (the tool then aborts and reports the runs it finished). On Sonnet the $28 is the starting figure, and the
longer agents may push it up. O25 step 1 (also pinned to Sonnet) gives one real cost for each of the seven agents on
the final pack; refit this number from it before the run. Every agent-level number published from these runs states
the model next to it.

## Agent-level arms

The 20 cases of the original suite are the skill arm: the main agent follows the pack's skill in its own conversation. The agent-level arms add
three readings, built from the same cases and run with the same recipe (only the `--case` glob changes):

- `claude plugin eval` runs a no-plugin baseline arm by default (`--ablation with-without`), so
  every case also reports its baseline. Graders marked `with-only` are plugin-fired indicators, not part of the
  score.
- The subagent arm (`subagent-*`, 26 cases) uses the same prompts, but the main agent is asked to spawn the plugin's
  *agent* with the Agent tool instead of following the skill, and `uses-the-corpus` (the main conversation never calls a
  corpus tool when a subagent does) is replaced by `spawns-the-agent` (the Agent tool was used). Graders, turns and
  timeouts are the skill case's own; `tests/test_evals_cases.py` pins that. Needs verification on the first real run: that
  `Agent` finds the plugin's agent by the name in the prompt, and that a subagent's tools follow its own front matter.
- The labelled explorer cases (`labelled-explorer-*`, 6 cases, and their `subagent-` twins) ask the design-explorer a
  compare problem in the problem's own words (`eval/compare_queries.toml`: api-keys, mcp, multi-agent, retry-backoff,
  streaming, structured-output, the six whose mechanism labels hold two or more reference approaches). The reply's table
  is scored against the 51 mechanism labels with `python -m engineering_corpus.bench.agent_eval`; save each final reply as
  `<problem id>.md` (`cmp-mcp.md`) in one folder, then:

```sh
uv run python -m engineering_corpus.bench.agent_eval --labels data/compare-judge/mechanism-labels.json \
  --replies <folder of replies> --out <report.json>
```

  A row of the table with two or more distinct owners is an option, a row with one owner is a lead; the rule that scores a
  served `corpus_explore` map (coverage, purity, split options, leads missed, unlabelled repos) then reads it. The labels
  cover the 14-repo index only, so build the plugin copy with `--data-dir data/compare`.
- `bench.agent_eval.tokens_per_finding(trace)` measures the tokens that reach the main conversation per cited finding. It counts the
  o200k_base tokens of every tool result a main conversation received over the distinct `owner/repo@sha path:line`
  citations in its final answer. It reads a list of messages with a role and content blocks; the trace file a real run
  writes (`tracePath` in `aggregate-result.json`) has not been seen yet, so an adapter to that format is the first thing
  to write after a pilot run.

## Cases for the agents added later

The pack grows to seven agents, and each has at least one case, so none ships unmeasured
(`tests/test_evals_cases.py` fails when one has none):

- `prior-art-retry-backoff` (prior-art-researcher, 1,800 s): the one-page brief for the retry problem in the compare
  set's own words. Its approaches table can be scored with `agent_eval` like the explorer's.
- `precedent-retry-diff` (precedent-reviewer): a small diff in the prompt (a retry loop with no jitter, no cap and a bare
  `except`), reviewed against the corpus; the judge looks for gaps, differences and matches, each cited.
- `scout-retry-tests` (test-scout): how projects test retrying with backoff; the judge looks for ways of testing that
  differ in technique, with test files cited.

The three also carry `has-the-receipt-block` (a free regex: one receipt line with a 40-character commit, a path with
lines and a licence class). The precedent reviewer and the test scout reach the pack with H33; until then their cases
are checked against the server's tool list instead of the pack's copy of the agent, and the check switches to the pack
by itself once the agent is there.

## A small run (a proposal until the PM says go)

Three steps, each asked for separately, the cost and hours quoted first (one case of the 2026-11-12 pilot is the only
measured price: a design-explorer answer cost $4.81 with the plugin and $1.68 without, 20 and 6 minutes):

1. One case per agent, with and without the pack: `labelled-explorer-mcp` (done), `miner-mcp-server`,
   `usage-httpx-async`, `guard-exact-mit`, `prior-art-retry-backoff`, `precedent-retry-diff`, `scout-retry-tests`.
2. The other five labelled explorer cases, with and without the pack, to score the table against the labels.
3. The subagent arm (`--ablation none`, since the baseline is the skill case's own) for the cases where step 1 or 2
   shows the agent behaving differently from the skill.

Always `--keep-temp` (the harness deletes the run's folder otherwise, trace included), one case at a time with `--runs 1`,
a `--max-cost-usd` ceiling (it is checked before a run starts, so one run can overshoot it) and `--output-dir` outside the
plugin copy. `bench.agent_eval.session_stats` and `messages_from_session` read the session files the folder keeps.

Run one arm by its prefix, for example the subagent arm: `claude plugin eval "$plugin" --case 'subagent-*' ...` (the
skill arm is `--case 'miner-*'`, `'explorer-*'`, `'usage-*'`, `'guard-*'` and `'labelled-*'`). Run a pilot of one labelled
case in each arm first (4 runs with the baseline) to see the trace format and the tokens a run spends before the 52 cases.

## A/B of two definitions of one agent

`ab-prior-art-*` (4 cases) are the subagent arm of the prior-art researcher on four labelled compare problems, written
for the A/B of the shipped agent against a lean draft of it: `AB-PRIOR-ART.md` holds the protocol (the arms, the
precondition, the pilot, the decision rule, the cost) and `python -m engineering_corpus.bench.ab_design` the plan and
the verdict. The cases are not part of the original suite of twenty and have no skill twin.

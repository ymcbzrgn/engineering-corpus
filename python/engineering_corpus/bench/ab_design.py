"""The A/B of two definitions of one agent: the plan, the checks and the decision rule, fixed in code
before any run, so no number can pick its own threshold afterwards.

One unit is a *pair*: the same case, asked once of each arm (`current`, the agent as shipped; `lean`, the candidate), in
a random order, on one index and one build. The design:

- `schedule` blocks the runs by case and replicate, balances which arm goes first, and interleaves the cases, so a warm
  prompt cache or a slow hour does not belong to one arm.
- `stage0` is an internal pilot of one pair per case. It measures the spread of the paired cost differences, sets the
  number of pairs (`required_pairs`, 8 to 16, in whole case blocks), and stops early only for harm (the lean agent
  leaves pages unfinished) or futility (no saving seen). It never adopts early.
- `final` applies the one rule: the lean agent is adopted only if it is clearly cheaper AND not worse. Cost: the paired
  geometric-mean ratio lean / current has a one-sided 95% upper bound below 0.90 and a point estimate of at most 0.75,
  and it is cheaper in at least three quarters of the cases. Not worse (one-sided 95% lower bounds on the paired
  differences): verified cited sources no more than 3 fewer, mechanism coverage no more than 0.15 lower, the harness's
  grader score no more than 0.15 lower, and complete pages at a rate of at least 0.9 and no more than one fewer than the
  current agent's.
- A page cites a source only if the source is real: `verify_citation` checks the commit against the pin, the file
  against the tree at that commit and the line against the file, in the corpus's own clones.
- `first_seen` and `convergence` read a run's transcript for the calls after which nothing new was found: the cost the
  lean agent is meant to cut. `pattern_of` and `shows_the_pattern` apply the same reading to step 1's baseline run: the
  A/B is only run if that run shows the waste the lean agent is written to cut.
- `python -m engineering_corpus.bench.ab_design baseline` gives step 1's verdict, `plan` prints the seeded run order and
  one guarded command per run (it runs nothing); `decide` reads the run folders those commands fill and applies
  `stage0` or `final`. The protocol, with the thresholds, the cost and the threats to the result, is
  `evals/AB-PRIOR-ART.md`.
"""

import argparse
import json
import math
import random
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from engineering_corpus.bench.agent_eval import (
    Citation,
    agent_page,
    citations,
    messages_from_trace,
    score_reply,
)

ARMS = ("current", "lean")
Z_ALPHA = 1.645  # one-sided 95%
Z_POWER = 0.842  # 80% power
COST_UCB_BELOW = 0.90
COST_RATIO_AT_MOST = 0.75
EXTEND_IF_RATIO_AT_MOST = 0.85
CASES_CHEAPER_AT_LEAST = 0.75
CITES_MARGIN = 3.0
COVERAGE_MARGIN = 0.15
GRADERS_MARGIN = 0.15
COMPLETE_RATE_AT_LEAST = 0.9
MAXIMUM_PAIRS = 16
# The receipt block's line and the page's closing line, as the case's `has-the-receipt-block` grader and the agent's own
# instructions give them (a test pins the pattern to the grader's file).
RECEIPT_LINE = re.compile(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}\s*\|\s*\S+:\d+(?:-\d+)?\s*\|\s*class [PBWCRU]\b")
NO_SOURCES = "No sources cited."
CLOSING_LINE = "Licence classes are automated verdicts, not legal advice."
_T95 = {
    1: 6.314, 2: 2.920, 3: 2.353, 4: 2.132, 5: 2.015, 6: 1.943, 7: 1.895, 8: 1.860, 9: 1.833, 10: 1.812,
    11: 1.796, 12: 1.782, 13: 1.771, 14: 1.761, 15: 1.753, 16: 1.746, 17: 1.740, 18: 1.734, 19: 1.729, 20: 1.725,
    21: 1.721, 22: 1.717, 23: 1.714, 24: 1.711, 25: 1.708, 26: 1.706, 27: 1.703, 28: 1.701, 29: 1.699, 30: 1.697,
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Invocation:
    """One run of the plan: a case and replicate asked of one arm, at its position in the order."""

    pair: str
    case: str
    replicate: int
    arm: str
    position: int


@dataclass(frozen=True, slots=True)
class Run:
    """What one run gave: its cost, what its page cites that is real, its table scored on the labels (None when the case
    has none), whether the page is complete, the share of the harness's graders it passed, and its calls and seconds."""

    case: str
    replicate: int
    arm: str
    cost: float
    verified: int
    coverage: float | None
    complete: bool
    graders: float
    calls: int
    seconds: float
    detail: Mapping[str, Any] = field(
        default_factory=dict
    )  # what the rule does not read: tokens, page size, curve, error


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: str  # continue, stop-harm, stop-futility, extend, adopt, keep-current
    reasons: tuple[str, ...] = ()
    pairs_needed: int | None = None
    stats: Mapping[str, float] = field(default_factory=dict)


def schedule(
    cases: Sequence[str], pairs_per_case: int, seed: int, *, first_replicate: int = 1, first_position: int = 0
) -> list[Invocation]:
    """Every case and replicate once per arm, in a seeded random order. Which arm goes first alternates within a case (a
    case's odd leftover pair is balanced across the cases), so neither arm always meets the warm prompt cache, and the
    pairs of all cases are shuffled together. `first_replicate` and `first_position` continue a plan after the pilot."""
    rng = random.Random(seed)  # noqa: S311 (a run order, not a secret)
    first: dict[tuple[str, int], str] = {}
    leftovers: list[tuple[str, int]] = []
    paired = pairs_per_case - pairs_per_case % 2
    for case in cases:
        order = [ARMS[index % 2] for index in range(paired)]
        rng.shuffle(order)
        first.update({(case, replicate): arm for replicate, arm in enumerate(order, start=first_replicate)})
        if pairs_per_case % 2:
            leftovers.append((case, first_replicate + paired))
    extra = [ARMS[index % 2] for index in range(len(leftovers))]
    rng.shuffle(extra)
    first.update(zip(leftovers, extra, strict=True))
    replicates = range(first_replicate, first_replicate + pairs_per_case)
    units = [(case, replicate) for replicate in replicates for case in cases]
    rng.shuffle(units)
    plan: list[Invocation] = []
    for case, replicate in units:
        arms = (first[(case, replicate)], ARMS[1 - ARMS.index(first[(case, replicate)])])
        plan += [
            Invocation(f"{case}#{replicate}", case, replicate, arm, first_position + len(plan) + offset)
            for offset, arm in enumerate(arms)
        ]
    return plan


def t95(df: int) -> float:
    """The one-sided 95% critical value of Student's t for `df` degrees of freedom (a table to 30, then its limit)."""
    if df < 1:
        raise ValueError("degrees of freedom must be at least 1")
    return _T95[df] if df <= 30 else Z_ALPHA + (_T95[30] - Z_ALPHA) * 30 / df


def required_pairs(
    sigma: float,
    *,
    expected_ratio: float = 0.70,
    margin_ratio: float = COST_UCB_BELOW,
    minimum: int = 8,
    maximum: int = MAXIMUM_PAIRS,
    multiple: int = 4,
) -> int:
    """Pairs needed to show the cost ratio's upper bound below `margin_ratio` with 80% power when the true ratio is
    `expected_ratio`, given `sigma`, the standard deviation of the paired log cost differences; rounded up to whole case
    blocks and kept between `minimum` and `maximum`."""
    if not 0 < expected_ratio < margin_ratio:
        raise ValueError("the expected ratio must be below the margin")
    needed = ((Z_ALPHA + Z_POWER) * sigma / (math.log(margin_ratio) - math.log(expected_ratio))) ** 2
    blocks = math.ceil(needed / multiple) * multiple
    return max(minimum, min(maximum, blocks))


def verify_citation(citation: Citation, clones: Path, pins: Mapping[str, str]) -> str:
    """`ok` when the citation names the pinned commit, a file that is in its tree and a line that is in the file; else
    why not: unknown-repo, wrong-commit, no-such-file or line-out-of-range. `clones` holds `<owner>/<name>.git`."""
    repo = citation.repo.lower()
    pin = pins.get(f"github.com/{repo}")
    clone = clones / f"{repo}.git"
    if pin is None or not clone.is_dir():
        return "unknown-repo"
    if not (pin.startswith(citation.sha.lower()) or citation.sha.lower().startswith(pin)):
        return "wrong-commit"
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git is not installed")
    shown = subprocess.run(  # noqa: S603
        [git, "-C", str(clone), "show", f"{pin}:{citation.path}"], capture_output=True, text=True, check=False
    )
    if shown.returncode != 0:
        return "no-such-file"
    return "ok" if 1 <= citation.line <= len(shown.stdout.splitlines()) else "line-out-of-range"


_RECEIPT_SOURCE = re.compile(
    r"(?P<repo>[\w.-]+/[\w.-]+)@(?P<sha>[0-9a-f]{40})\s*\|\s*(?P<path>\S+?):(?P<line>\d+)(?:-\d+)?\s*\|"
)


def cited_sources(page: str) -> list[Citation]:
    """The sources a page cites: each repo and file named in its table (`owner/repo@sha path:line`) or in its receipt
    block (`owner/repo@<40 characters> | path:first-last | class ...`), once. The receipt's full commit and first line
    stand for a source it shares with the table. (`agent_eval.citations` reads the table form only: on the one real
    page of the shipped agent it finds 8 of the 21 sources the receipt block lists.)"""
    found: dict[tuple[str, str], Citation] = {}
    for citation in citations(page):
        found.setdefault((citation.repo.lower(), citation.path), citation)
    for match in _RECEIPT_SOURCE.finditer(page):
        key = (match["repo"].lower(), match["path"])
        if key not in found or found[key].sha != match["sha"]:
            found[key] = Citation(match["repo"], match["sha"], match["path"], int(match["line"]))
    return list(found.values())


def verified_count(citations: Sequence[Citation], clones: Path, pins: Mapping[str, str]) -> int:
    """How many distinct citations are real."""
    return sum(1 for citation in dict.fromkeys(citations) if verify_citation(citation, clones, pins) == "ok")


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            _result_text(block.get("text", block.get("content", ""))) if isinstance(block, Mapping) else str(block)
            for block in content
        )
    return ""


def first_seen(messages: Sequence[Mapping[str, Any]], cited: Sequence[Citation]) -> list[int | None]:
    """For each cited source, the number of the tool call (from 1) whose result first showed its repo and path, or None
    when no result did (a source taken from text outside the tool results)."""
    index_of: dict[str, int] = {}
    seen: list[int | None] = [None] * len(cited)
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, Mapping):
                continue
            if block.get("type") == "tool_use":
                index_of[str(block.get("id"))] = len(index_of) + 1
            elif block.get("type") == "tool_result" and str(block.get("tool_use_id")) in index_of:
                text = _result_text(block.get("content", "")).lower()
                for position, citation in enumerate(cited):
                    if seen[position] is None and citation.path.lower() in text and citation.repo.lower() in text:
                        seen[position] = index_of[str(block.get("tool_use_id"))]
    return seen


def convergence(
    first: Sequence[int | None], total_calls: int, checkpoints: Sequence[int] = (10, 20, 30, 40)
) -> dict[str, Any]:
    """How the page's sources accumulated over the calls: those seen by each checkpoint, the call that brought the last
    new one, and the call by which 90% of the sources a tool result showed had appeared, each with the calls after it.
    The 90% mark is the measure of a long tail: one stray source late in a run does not move it."""
    found = sorted(call for call in first if call is not None)
    last = max(found, default=0)
    last_90 = found[math.ceil(0.9 * len(found)) - 1] if found else 0
    return {
        "sources": len(first),
        "never_surfaced": len(first) - len(found),
        "by_call": {checkpoint: sum(1 for call in found if call <= checkpoint) for checkpoint in checkpoints},
        "last_new_source_call": last,
        "calls_after_last_new": total_calls - last,
        "last_90_call": last_90,
        "calls_after_90": total_calls - last_90,
    }


def pair_rows(rows: Sequence[Run]) -> list[tuple[Run, Run]]:
    """The (current, lean) pairs; a case and replicate with only one arm is an error, not a silent drop."""
    grouped: dict[tuple[str, int], dict[str, Run]] = {}
    for row in rows:
        grouped.setdefault((row.case, row.replicate), {})[row.arm] = row
    out = []
    for (case, replicate), arms in sorted(grouped.items()):
        if set(arms) != set(ARMS):
            raise ValueError(f"case {case} replicate {replicate} has {sorted(arms)}: a pair needs both arms")
        out.append((arms["current"], arms["lean"]))
    return out


def _mean_sd(values: Sequence[float]) -> tuple[float, float]:
    mean = sum(values) / len(values)
    if len(values) < 2:
        return mean, 0.0
    return mean, math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1))


def _bounds(values: Sequence[float]) -> tuple[float, float, float]:
    """The mean of paired differences with its one-sided 95% lower and upper bounds."""
    mean, sd = _mean_sd(values)
    half = t95(len(values) - 1) * sd / math.sqrt(len(values)) if len(values) > 1 else 0.0
    return mean, mean - half, mean + half


def stage0(rows: Sequence[Run]) -> Decision:
    """The internal pilot: stop for harm or futility, otherwise the number of pairs to run."""
    pairs = pair_rows(rows)
    if len(pairs) < 2:
        raise ValueError("a pilot needs at least two pairs")
    unfinished = sum(1 for _, lean in pairs if not lean.complete)
    unfinished_current = sum(1 for current, _ in pairs if not current.complete)
    if unfinished >= 2 and unfinished > unfinished_current:
        return Decision(
            "stop-harm",
            (f"the lean agent left {unfinished} of {len(pairs)} pages incomplete (current: {unfinished_current})",),
        )
    logs = [math.log(lean.cost / current.cost) for current, lean in pairs]
    mean, sd = _mean_sd(logs)
    stats = {"cost_ratio": math.exp(mean), "sigma": sd, "pairs": float(len(pairs))}
    if math.exp(mean) >= 0.95:
        return Decision(
            "stop-futility", (f"cost ratio {math.exp(mean):.2f} after the pilot: no saving seen",), stats=stats
        )
    return Decision("continue", (f"spread of the paired log cost differences {sd:.2f}",), required_pairs(sd), stats)


def final(rows: Sequence[Run], *, pairs_needed: int, maximum: int = MAXIMUM_PAIRS) -> Decision:
    """The one rule (see the module docstring). Fewer pairs than planned is `extend`, not a verdict."""
    pairs = pair_rows(rows)
    count = len(pairs)
    if count < pairs_needed:
        return Decision("extend", (f"{count} of {pairs_needed} planned pairs run",), pairs_needed)
    cost_mean, _, cost_upper = _bounds([math.log(lean.cost / current.cost) for current, lean in pairs])
    ratio, ratio_upper = math.exp(cost_mean), math.exp(cost_upper)
    cites, cites_lower, _ = _bounds([lean.verified - current.verified for current, lean in pairs])
    graders, graders_lower, _ = _bounds([lean.graders - current.graders for current, lean in pairs])
    both = [
        (current.coverage, lean.coverage)
        for current, lean in pairs
        if current.coverage is not None and lean.coverage is not None
    ]
    coverage, coverage_lower, _ = _bounds([lean - current for current, lean in both]) if both else (0.0, 0.0, 0.0)
    by_case: dict[str, list[float]] = {}
    for current, lean in pairs:
        by_case.setdefault(current.case, []).append(math.log(lean.cost / current.cost))
    cheaper = sum(1 for logs in by_case.values() if sum(logs) / len(logs) < 0) / len(by_case)
    lean_complete = sum(1 for _, lean in pairs if lean.complete)
    current_complete = sum(1 for current, _ in pairs if current.complete)
    stats = {
        "pairs": float(count), "cost_ratio": ratio, "cost_ratio_ucb": ratio_upper, "cases_cheaper": cheaper,
        "verified_sources_diff": cites, "verified_sources_diff_lcb": cites_lower, "coverage_diff": coverage,
        "coverage_diff_lcb": coverage_lower, "graders_diff": graders, "graders_diff_lcb": graders_lower,
        "lean_complete": float(lean_complete), "current_complete": float(current_complete),
    }  # fmt: skip
    worse: list[str] = []
    if cites_lower < -CITES_MARGIN:
        worse.append(
            f"verified sources: the lean agent may lose more than {CITES_MARGIN:.0f} "
            f"(lower 95% bound {cites_lower:+.1f})"
        )
    if both and coverage_lower < -COVERAGE_MARGIN:
        worse.append(f"mechanism coverage: lower 95% bound {coverage_lower:+.2f} is below {-COVERAGE_MARGIN}")
    if graders_lower < -GRADERS_MARGIN:
        worse.append(f"graders: lower 95% bound {graders_lower:+.2f} is below {-GRADERS_MARGIN}")
    if lean_complete / count < COMPLETE_RATE_AT_LEAST or lean_complete < current_complete - 1:
        worse.append(f"complete pages: lean {lean_complete} of {count}, current {current_complete} of {count}")
    if worse:
        return Decision("keep-current", tuple(worse), stats=stats)
    cheap_enough = ratio_upper < COST_UCB_BELOW and ratio <= COST_RATIO_AT_MOST and cheaper >= CASES_CHEAPER_AT_LEAST
    if cheap_enough:
        return Decision(
            "adopt",
            (
                f"cost ratio {ratio:.2f} (upper 95% bound {ratio_upper:.2f}), cheaper in {cheaper:.0%} of cases, "
                "no worse on sources, coverage, graders and complete pages",
            ),
            stats=stats,
        )
    reason = (
        f"cost ratio {ratio:.2f} (upper 95% bound {ratio_upper:.2f}), cheaper in {cheaper:.0%} of cases: "
        "not shown clearly lower"
    )
    if count < maximum and ratio <= EXTEND_IF_RATIO_AT_MOST:
        return Decision(
            "extend", (reason, "a likely saving the pairs run so far cannot yet show"), min(maximum, count + 4), stats
        )
    return Decision("keep-current", (reason,), stats=stats)


def is_complete(page: str) -> bool:
    """A finished page ends with its receipt block (or says it cited no source) and then the closing line: a page cut
    off by the call budget, the turn limit or the clock has neither."""
    return CLOSING_LINE in page and (RECEIPT_LINE.search(page) is not None or NO_SOURCES in page)


def _final_text(messages: Sequence[Mapping[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") != "assistant":
            continue
        content = message.get("content")
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
        text = "\n".join(str(b.get("text", "")) for b in blocks if isinstance(b, Mapping) and b.get("type") == "text")
        if text.strip():
            return text
    return ""


@dataclass(frozen=True, slots=True)
class TraceRead:
    """One run's harness trace read once: the conversation that did the work (the spawned agent's, or the main one when
    no agent was spawned), its page, its turns and calls, the run's cost and token totals and the work's own output
    and thinking tokens."""

    spawned: bool
    messages: list[dict[str, Any]]
    page: str
    turns: int
    calls: int
    most_calls_in_a_turn: int
    cost: float | None
    run: dict[str, int]
    output_tokens: int
    thinking_tokens: int
    models: list[str]


def read_trace(trace: Path) -> TraceRead:
    """Read a harness `trace.jsonl` (`claude plugin eval` writes one per run; the format was read on a finished run of
    the prior-art researcher on 2026-11-13). When the main conversation spawns an agent, the agent's events carry
    the Agent call's id, its page is the result of that call, and its own tokens are the run's total less the main
    conversation's. The last event totals the run's cost and tokens; a run cut off before it has zeros and no cost."""
    rows = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines() if line.strip()]
    results = [row for row in rows if row.get("type") == "result"]
    if len(results) > 1:
        raise ValueError(f"{trace.name}: expected at most one result event, found {len(results)}")
    main = messages_from_trace(trace, subagent=False)
    spawned = any(
        isinstance(block, Mapping) and block.get("type") == "tool_use" and block.get("name") == "Agent"
        for message in main
        if message["role"] == "assistant" and isinstance(message["content"], list)
        for block in message["content"]
    )
    messages = messages_from_trace(trace, subagent=True) if spawned else main
    page = agent_page(trace) if spawned else _final_text(main)
    per_turn = [
        sum(1 for b in m["content"] if isinstance(b, Mapping) and b.get("type") == "tool_use")
        for m in messages
        if m["role"] == "assistant" and isinstance(m["content"], list)
    ]
    keys = {
        "output_tokens": "outputTokens",
        "thinking_tokens": "thinkingTokens",
        "cache_read_tokens": "cacheReadInputTokens",
        "cache_write_tokens": "cacheCreationInputTokens",
    }
    models = results[0]["model_usage_since_last_result"] if results else {}
    total = {name: sum(int(u.get(key) or 0) for u in models.values()) for name, key in keys.items()}
    own = results[0]["usage"] if results else {}
    main_output = int(own.get("output_tokens") or 0) if spawned else 0
    main_thinking = int((own.get("output_tokens_details") or {}).get("thinking_tokens") or 0) if spawned else 0
    return TraceRead(
        spawned=spawned,
        messages=messages,
        page=page,
        turns=len(per_turn),
        calls=sum(per_turn),
        most_calls_in_a_turn=max(per_turn, default=0),
        cost=float(results[0]["total_cost_usd"]) if results else None,
        run=total,
        output_tokens=total["output_tokens"] - main_output,
        thinking_tokens=total["thinking_tokens"] - main_thinking,
        models=sorted(models),
    )


def trace_of(out_dir: Path, run: Mapping[str, Any]) -> Path | None:
    """The run's trace: where the harness says it wrote it, else beside the aggregate result."""
    for candidate in (Path(run["tracePath"]) if run.get("tracePath") else None, out_dir / "trace.jsonl"):
        if candidate is not None and candidate.is_file():
            return candidate
    return None


def _the_run(out_dir: Path) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    result = json.loads((out_dir / "aggregate-result.json").read_text(encoding="utf-8"))
    runs = [(item, run) for item in result["cases"] for run in item["arms"].get("with", [])]
    if len(runs) != 1:
        raise ValueError(f"{out_dir}: expected one run of one case, found {len(runs)}")
    return runs[0]


def run_from_output(
    out_dir: Path,
    *,
    case: str,
    replicate: int,
    arm: str,
    clones: Path,
    pins: Mapping[str, str],
    problem: str | None = None,
    labels: Any = None,
) -> Run:
    """One row from the output folder of one `claude plugin eval --keep-temp --ablation none` run of one case: the
    harness's cost (the run's own, without the judge's) and its scored graders, and from the run's trace the spawned
    agent's page, the calls it made and the order in which its cited sources first appeared. A run that failed keeps
    its error in `detail` (without a trace it is an incomplete page); a run with no trace and no error, or that
    spawned no agent, is named, not guessed."""
    _, run = _the_run(out_dir)
    scored = [g for g in run["graders"] if g.get("scored")]
    if not scored:
        raise ValueError(f"{out_dir}: no grader was scored")
    trace = trace_of(out_dir, run)
    if trace is None and not run.get("error"):
        raise ValueError(f"{out_dir}: no trace.jsonl (run with --keep-temp)")
    read = read_trace(trace) if trace is not None else None
    if read is not None and not read.spawned and not run.get("error"):
        raise ValueError(f"{out_dir}: no agent was spawned in this run")
    page = read.page if read is not None else ""
    cited = cited_sources(page)
    first = first_seen(read.messages, cited) if read is not None else []
    calls = read.calls if read is not None else 0
    coverage = None
    if problem is not None and labels is not None:
        scored_table = score_reply(problem, page, labels)
        coverage = len(scored_table.covered) / max(len(scored_table.references), 1)
    return Run(
        case=case,
        replicate=replicate,
        arm=arm,
        cost=float(run["costUsd"]),
        verified=verified_count(cited, clones, pins),
        coverage=coverage,
        complete=is_complete(page),
        graders=sum(1 for g in scored if g["passed"]) / len(scored),
        calls=calls,
        seconds=float(run["durationSeconds"]),
        detail={
            "error": run.get("error"),
            "models": read.models if read is not None else [],
            "model_turns": read.turns if read is not None else 0,
            "most_calls_in_a_turn": read.most_calls_in_a_turn if read is not None else 0,
            "output_tokens": read.output_tokens if read is not None else 0,
            "thinking_tokens": read.thinking_tokens if read is not None else 0,
            "run_cache_read_tokens": read.run["cache_read_tokens"] if read is not None else 0,
            "run_cache_write_tokens": read.run["cache_write_tokens"] if read is not None else 0,
            "page_words": len(page.split()),
            "cited": len(cited),
            "first_seen": first,
            "convergence": convergence(first, calls) if read is not None else {},
        },
    )


PATTERN_CALLS_AT_LEAST = 30
PATTERN_TAIL_SHARE_AT_LEAST = 0.30
PATTERN_THINKING_AT_LEAST = 0.60
PATTERN_SOURCES_AT_LEAST = 5
PATTERN_UNPLACED_AT_MOST = 0.25


def pattern_of(trace: Path) -> dict[str, float]:
    """The numbers the precondition reads from one run's trace: the calls of the conversation that did the work, how
    many came after the call by which 90% of the sources the page cites had appeared, the share of that
    conversation's output tokens that was thinking, and how many sources the page cites and how many of them no tool
    result showed."""
    read = read_trace(trace)
    curve = convergence(first_seen(read.messages, cited_sources(read.page)), read.calls)
    return {
        "calls": float(read.calls),
        "calls_after_90": float(curve["calls_after_90"]),
        "thinking_share": read.thinking_tokens / read.output_tokens if read.output_tokens else 0.0,
        "sources": float(curve["sources"]),
        "never_surfaced": float(curve["never_surfaced"]),
    }


def shows_the_pattern(seen: Mapping[str, float], *, ended_early: bool = False) -> tuple[str, tuple[str, ...]]:
    """What a baseline run says about the lean draft. `pattern`: at least 30 calls, at least 30% of them after the call
    by which 90% of the page's sources had appeared, and at least 60% of the output tokens thinking (the one real
    brief the draft was written from: 52 calls in 12 turns, 19 of its 21 sources by call 27, so 25 calls after, 84%
    of the agent's output tokens thinking). `no-pattern`: the A/B is not run, there is no waste to measure.
    `inconclusive`: the run cannot place its sources (a page that cites fewer than 5, or more than a quarter of
    whose sources no tool result showed: the tail would then be every call, whatever the run did) or it ended on a
    turn limit, a timeout or an error (its tail is where it was cut off, not where it stopped)."""
    unsure = []
    if ended_early:
        unsure.append(
            "the run ended on a turn limit, a timeout or an error, so its last calls are where it was cut off"
        )
    if seen["sources"] < PATTERN_SOURCES_AT_LEAST:
        unsure.append(
            f"the page cites {seen['sources']:.0f} sources, fewer than {PATTERN_SOURCES_AT_LEAST}: no tail to place"
        )
    elif seen["never_surfaced"] > PATTERN_UNPLACED_AT_MOST * seen["sources"]:
        unsure.append(
            f"{seen['never_surfaced']:.0f} of {seen['sources']:.0f} cited sources never appeared in a tool result"
        )
    if unsure:
        return "inconclusive", tuple(unsure)
    why = []
    if seen["calls"] < PATTERN_CALLS_AT_LEAST:
        why.append(f"{seen['calls']:.0f} calls, fewer than {PATTERN_CALLS_AT_LEAST}")
    if seen["calls"] and seen["calls_after_90"] / seen["calls"] < PATTERN_TAIL_SHARE_AT_LEAST:
        why.append(
            f"the tail after 90% of the sources had appeared is {seen['calls_after_90']:.0f} of "
            f"{seen['calls']:.0f} calls, "
            f"under {PATTERN_TAIL_SHARE_AT_LEAST:.0%}"
        )
    if seen["thinking_share"] < PATTERN_THINKING_AT_LEAST:
        why.append(
            f"thinking is {seen['thinking_share']:.0%} of the output tokens, under {PATTERN_THINKING_AT_LEAST:.0%}"
        )
    return ("no-pattern" if why else "pattern", tuple(why))


def baseline_verdict(out_dir: Path) -> tuple[str, tuple[str, ...]]:
    """The precondition's verdict for step 1's output folder of one prior-art case (the skill arm: the main
    conversation makes the calls): whether the run shows the pattern, and whether it ended on its turn limit
    (`turns` reached the case's `maxTurns`) or an error."""
    case, run = _the_run(out_dir)
    trace = trace_of(out_dir, run)
    if trace is None:
        raise ValueError(f"{out_dir}: no trace.jsonl (run with --keep-temp)")
    seen = pattern_of(trace)
    ended = bool(run.get("error")) or int(run["turns"]) >= int(case["maxTurns"])
    verdict, why = shows_the_pattern(seen, ended_early=ended)
    detail = (
        f"{seen['calls']:.0f} calls, {seen['calls_after_90']:.0f} after 90% of the sources had appeared, "
        f"thinking {seen['thinking_share']:.0%}, {seen['sources']:.0f} sources"
    )
    return verdict, (*why, detail) if verdict != "pattern" else (*why,)


CASE_PREFIX = "ab-prior-art-"
SEED = 20261113
MODEL = "sonnet"  # pinned for every agent-level run (2026-11-13), as round 1 was


def run_dir_name(item: Invocation) -> str:
    """The folder one invocation writes to, so the order of the plan and what each run was are in its name."""
    return f"{item.position:03d}-{item.case}-r{item.replicate}-{item.arm}"


def parse_run_dir(name: str) -> tuple[str, int, str]:
    """(case, replicate, arm) from a run folder's name."""
    match = re.fullmatch(r"\d{3}-(?P<case>.+)-r(?P<replicate>\d+)-(?P<arm>current|lean)", name)
    if match is None:
        raise ValueError(f"not a run folder name: {name!r}")
    return match["case"], int(match["replicate"]), match["arm"]


def commands(
    plan: Sequence[Invocation],
    plugins: Mapping[str, Path],
    runs: Path,
    *,
    ceiling: float,
    memory_mb: int = 6144,
    model: str = MODEL,
) -> list[str]:
    """One guarded `claude plugin eval` command per invocation, to be run one at a time in the plan's order: the arm's
    own plugin copy, the one case, no baseline arm, one run, the temp folder kept so the subagent's session can be
    read."""
    out = []
    for item in plan:
        name = run_dir_name(item)
        out.append(
            f"GUARD_MIN_FREE_MB=3200 caffeinate -i -s bakeoff/guard.sh {memory_mb} {runs / name} "
            f"claude plugin eval {plugins[item.arm]} --mocks record --allow-real-servers "
            "--allow-tools 'mcp__plugin_engineering-corpus_engineering-corpus__*' --no-publish --trust-plugin "
            f"--ablation none --model {model} --case {CASE_PREFIX}{item.case} --runs 1 --max-cost-usd {ceiling} "
            "--keep-temp "
            f"--output-dir {runs / name} --json {runs / name}/result.json"
        )
    return out


def _rows_of(root: Path, clones: Path, pins: Mapping[str, str], labels_path: Path | None) -> list[Run]:
    labels = None
    if labels_path is not None:
        from engineering_corpus.bench.explore_eval import load_labels

        labels = load_labels(labels_path, set(json.loads(labels_path.read_text(encoding="utf-8"))))
    rows = []
    for folder in sorted(path for path in (root / "runs").iterdir() if path.is_dir()):
        case, replicate, arm = parse_run_dir(folder.name)
        problem = f"cmp-{case}"
        rows.append(
            run_from_output(
                folder, case=case, replicate=replicate, arm=arm, clones=clones, pins=pins,
                problem=problem if labels is not None else None, labels=labels[problem] if labels is not None else None,
            )
        )  # fmt: skip
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="print the seeded run order and its commands (runs nothing)")
    plan.add_argument("--cases", nargs="+", required=True)
    plan.add_argument("--pairs-per-case", type=int, required=True)
    plan.add_argument("--seed", type=int, default=SEED)
    plan.add_argument("--first-replicate", type=int, default=1, help="2 for the block after the pilot")
    plan.add_argument("--first-position", type=int, default=0, help="the number of runs already planned")
    plan.add_argument("--current", type=Path, required=True, help="the current arm's plugin folder")
    plan.add_argument("--lean", type=Path, required=True, help="the lean arm's plugin folder")
    plan.add_argument("--runs", type=Path, required=True, help="the folder the runs write to")
    plan.add_argument("--ceiling", type=float, default=8.0, help="USD per run")
    plan.add_argument("--model", default=MODEL, help="the model every run is pinned to")
    baseline = sub.add_parser("baseline", help="the precondition's verdict on step 1's prior-art run")
    baseline.add_argument("out_dir", type=Path, help="step 1's output folder of the prior-art case")
    decide = sub.add_parser("decide", help="read the run folders and apply the rule")
    decide.add_argument("root", type=Path, help="holds runs/<position>-<case>-r<n>-<arm>/")
    decide.add_argument("--stage", choices=("0", "final"), required=True)
    decide.add_argument("--pairs-needed", type=int, help="from the pilot's verdict, for --stage final")
    decide.add_argument("--maximum", type=int, default=MAXIMUM_PAIRS, help="the pair cap; no extension at it")
    decide.add_argument("--clones", type=Path, default=Path("data/compare/repos/github.com"))
    decide.add_argument("--pins", type=Path, default=Path("eval/compare.toml"))
    decide.add_argument("--labels", type=Path, help="mechanism labels; without them coverage is not read")
    args = parser.parse_args(argv)
    if args.command == "baseline":
        verdict, why = baseline_verdict(args.out_dir)
        print(f"{verdict}: {'; '.join(why)}" if why else verdict)
        return 0
    if args.command == "plan":
        invocations = schedule(
            args.cases,
            args.pairs_per_case,
            args.seed,
            first_replicate=args.first_replicate,
            first_position=args.first_position,
        )
        for item, line in zip(
            invocations,
            commands(
                invocations,
                {"current": args.current, "lean": args.lean},
                args.runs,
                ceiling=args.ceiling,
                model=args.model,
            ),
            strict=True,
        ):
            print(f"# {item.position:03d} pair {item.pair} {item.arm}\n{line}")
        return 0
    from engineering_corpus.bench.public import pins_from

    rows = _rows_of(args.root, args.clones, pins_from(args.pins), args.labels)
    models = sorted({model for row in rows for model in row.detail.get("models", [])})
    if len({tuple(row.detail.get("models", [])) for row in rows}) > 1:
        parser.error(f"the runs must all have used one model: found {models}")
    if args.stage == "0":
        decision = stage0(rows)
    else:
        if args.pairs_needed is None:
            parser.error("--stage final needs --pairs-needed")
        decision = final(rows, pairs_needed=args.pairs_needed, maximum=args.maximum)
    record = {"rows": len(rows), "models": models, "runs": [asdict(row) for row in rows], "decision": asdict(decision)}
    (args.root / f"decision-stage{args.stage}.json").write_text(
        json.dumps(record, indent=1, default=float) + "\n", encoding="utf-8"
    )
    print(f"{decision.outcome}: {'; '.join(decision.reasons)}")
    if decision.pairs_needed:
        print(f"pairs needed: {decision.pairs_needed}")
    for name, value in decision.stats.items():
        print(f"  {name} = {value:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())


def trace_summary(trace: Path) -> dict[str, Any]:
    """What one finished run of a spawned agent cost and did, from its harness `trace.jsonl` and nothing else: the
    run's cost and token totals, the agent's turns and calls, the tokens of the agent alone and its page with its
    sources and the call by which 90% of them had appeared. No path, session id or host name is kept."""
    read = read_trace(trace)
    if not read.spawned or read.cost is None:
        raise ValueError(f"{trace.name}: no agent was spawned, or the run has no result event")
    curve = convergence(
        first_seen(read.messages, cited_sources(read.page)), read.calls, checkpoints=(10, 20, 30, 40, 50)
    )
    return {
        "models": read.models,
        "costUsd": read.cost,
        "run": read.run,
        "subagent": {
            "model_turns": read.turns,
            "calls": read.calls,
            "most_calls_in_a_turn": read.most_calls_in_a_turn,
            "output_tokens": read.output_tokens,
            "thinking_tokens": read.thinking_tokens,
        },
        "page": {
            "words": len(read.page.split()),
            "complete": is_complete(read.page),
            "sources": curve["sources"],
            "never_surfaced": curve["never_surfaced"],
            "by_call": {str(k): v for k, v in curve["by_call"].items()},
            "last_90_call": curve["last_90_call"],
            "calls_after_90": curve["calls_after_90"],
        },
    }

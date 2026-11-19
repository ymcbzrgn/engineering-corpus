"""The cut of `corpus_explore`'s grouping, chosen without fitting it to the problems that measure it.

The rules, fixed before any number below was computed:

- Objective: the harmonic mean of coverage and purity over a set of problems (`explore_eval`'s two measures: coverage
  is the mean over the problems that have a reference approach of the share of those approaches an option covers;
  purity is the pooled share of option members that use their option's leading approach). It is 0 when either is 0 or
  has nothing to read. The two are weighed equally on purpose: the shipped value is not favoured.
- Grid: `cut` from 0.10 to 0.90 in steps of 0.05. The package weight and the minimum backing stay at their shipped
  values (one change at a time).
- Pick: the cut with the best objective; a tie goes to the cut nearest the shipped one, then to the lower.
- Leave-one-problem-out: for each problem, pick the cut on all the other problems and score that problem at it. The
  held-out result is the pooled score of those held-out rows; the shipped result is the same problems at the shipped
  cut.
- Interval: a paired bootstrap over problems (resample the problems with replacement, recompute both results on the
  same draw), a 95% percentile interval of the held-out result and of its change against the shipped one.
- Recommendation: the cut picked on all the problems, only if the held-out objective's change has an interval wholly
  above zero and neither coverage nor purity has one wholly below zero (the ranking gate's noise rule, applied by
  analogy); otherwise the shipped cut stays, and the reason is printed.

    python -m engineering_corpus.bench.explore_cut --out data/compare-judge/explore-cut
"""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from engineering_corpus.bench.compare_score import (
    DEFAULT_LABELS,
    DEFAULT_PAIRS,
    DEFAULT_PROFILES,
    GradeError,
    core_grouping,
    score_explore,
)
from engineering_corpus.bench.explore_eval import ProblemScore, load_labels, summary
from engineering_corpus.bench.explore_round import load_recorded
from engineering_corpus.server import ExploreOptionsFn

SHIPPED_CUT = 0.4
GRID = tuple(round(0.10 + 0.05 * step, 2) for step in range(17))
DRAWS = 5000
SEED = 20261112
DEFAULT_OUT = Path("data/compare-judge/explore-cut")


def _parts(rows: Sequence[ProblemScore]) -> tuple[float, float]:
    stats = summary(rows).get("all", {}) if rows else {}
    return stats.get("coverage") or 0.0, stats.get("purity") or 0.0


def objective(rows: Sequence[ProblemScore]) -> float:
    """The harmonic mean of coverage and purity; 0 when either is 0 or unreadable."""
    coverage, purity = _parts(rows)
    return 2 * coverage * purity / (coverage + purity) if coverage > 0 and purity > 0 else 0.0


def pick_cut(
    by_cut: Mapping[float, Mapping[str, ProblemScore]], problems: Sequence[str], *, shipped: float = SHIPPED_CUT
) -> float:
    """The cut with the best objective over `problems`; ties go to the one nearest `shipped`, then to the lower."""
    return min(
        by_cut,
        key=lambda cut: (-round(objective([by_cut[cut][p] for p in problems]), 12), round(abs(cut - shipped), 9), cut),
    )


@dataclass(frozen=True, slots=True)
class LeaveOneOut:
    picks: dict[str, float]
    held_out: list[ProblemScore]
    shipped_rows: list[ProblemScore]


def leave_one_out(by_cut: Mapping[float, Mapping[str, ProblemScore]], *, shipped: float = SHIPPED_CUT) -> LeaveOneOut:
    """Each problem scored at the cut chosen on all the others."""
    if shipped not in by_cut:
        raise ValueError(f"the shipped cut {shipped} is not in the grid {sorted(by_cut)}")
    problems = sorted(by_cut[shipped])
    picks: dict[str, float] = {}
    held_out: list[ProblemScore] = []
    for problem in problems:
        picks[problem] = pick_cut(by_cut, [p for p in problems if p != problem], shipped=shipped)
        held_out.append(by_cut[picks[problem]][problem])
    return LeaveOneOut(picks, held_out, [by_cut[shipped][p] for p in problems])


@dataclass(frozen=True, slots=True)
class Interval:
    """A measure over the held-out rows and over the shipped ones, with the 95% interval of the held-out value and of
    its change (held-out minus shipped) over bootstrap draws of the problems."""

    held_out: float
    held_out_low: float
    held_out_high: float
    shipped: float
    change: float
    low: float
    high: float


def _measures(rows: Sequence[ProblemScore]) -> dict[str, float]:
    coverage, purity = _parts(rows)
    return {"coverage": coverage, "purity": purity, "objective": objective(rows)}


def _percentiles(values: list[float]) -> tuple[float, float]:
    ordered = sorted(values)
    return ordered[int(0.025 * len(ordered))], ordered[min(int(0.975 * len(ordered)), len(ordered) - 1)]


def bootstrap(
    held_out: Sequence[ProblemScore], shipped_rows: Sequence[ProblemScore], *, draws: int = DRAWS, seed: int = SEED
) -> dict[str, Interval]:
    """The paired bootstrap over problems: coverage, purity and the objective, held-out against shipped."""
    if len(held_out) != len(shipped_rows):
        raise ValueError("held-out and shipped rows must be the same problems")
    rng = np.random.default_rng(seed)
    held: dict[str, list[float]] = {name: [] for name in ("coverage", "purity", "objective")}
    changes: dict[str, list[float]] = {name: [] for name in held}
    for _ in range(draws):
        picked = rng.integers(0, len(held_out), size=len(held_out)).tolist()
        h = _measures([held_out[i] for i in picked])
        s = _measures([shipped_rows[i] for i in picked])
        for name in held:
            held[name].append(h[name])
            changes[name].append(h[name] - s[name])
    point_h, point_s = _measures(held_out), _measures(shipped_rows)
    out: dict[str, Interval] = {}
    for name in held:
        h_low, h_high = _percentiles(held[name])
        low, high = _percentiles(changes[name])
        out[name] = Interval(point_h[name], h_low, h_high, point_s[name], point_h[name] - point_s[name], low, high)
    return out


def recommend(chosen: float, intervals: Mapping[str, Interval], *, shipped: float = SHIPPED_CUT) -> tuple[float, str]:
    """The cut to recommend and why: `chosen` only for a clear gain in the objective and no clear loss in a part."""
    if chosen == shipped:
        return shipped, "the cut picked on all the problems is the shipped cut"
    gain = intervals["objective"]
    if gain.low <= 0:
        return (
            shipped,
            f"the held-out objective's change has an interval ({gain.low:+.3f} to {gain.high:+.3f}) that reaches zero",
        )
    for name in ("coverage", "purity"):
        part = intervals[name]
        if part.high < 0:
            return shipped, f"{name} falls with an interval wholly below zero ({part.low:+.3f} to {part.high:+.3f})"
    return chosen, "the held-out objective's change has an interval wholly above zero and neither part clearly falls"


def _fmt(interval: Interval, digits: int = 3) -> str:
    return (
        f"{interval.held_out:.{digits}f} ({interval.held_out_low:.{digits}f} to {interval.held_out_high:.{digits}f})"
        f" against {interval.shipped:.{digits}f}: change {interval.change:+.{digits}f} "
        f"({interval.low:+.{digits}f} to {interval.high:+.{digits}f})"
    )


def markdown(report: Mapping[str, Any]) -> str:
    out = ["# The explore cut by leave-one-problem-out", ""]
    out.append(
        f"Objective: the harmonic mean of coverage and purity. Grid: cut {GRID[0]:.2f} to {GRID[-1]:.2f} in steps of "
        f"0.05; shipped {SHIPPED_CUT}. {report['problems']} problems; each is scored at the cut chosen on the other "
        f"{report['problems'] - 1} (leave-one-problem-out). Intervals: paired bootstrap over problems, "
        f"{report['draws']} draws, seed {report['seed']}."
    )
    out += ["", "## Every cut on all the problems (in-sample: for reading the shape, not for choosing)", ""]
    out.append("| Cut | Coverage | Purity | Objective | Status ok | Leads missed | Violations |")
    out.append("|---|---|---|---|---|---|---|")
    for cut, s in report["grid"].items():
        out.append(
            f"| {float(cut):.2f} | {s['coverage']:.3f} | {s['purity']:.3f} | {s['objective']:.3f} | "
            f"{s['status_ok']} | {s['leads_missed']} | {s['violations']} |"
        )
    out += ["", "## What each held-out problem chose", ""]
    out.append(", ".join(f"cut {float(c):.2f}: {n} problems" for c, n in report["pick_counts"].items()))
    out += ["", "## Held out, against the shipped cut (same problems)", ""]
    for name in ("coverage", "purity", "objective"):
        i = report["held_out"][name]
        out.append(f"- {name}: " + _fmt(Interval(**i)))
    c = report["counts"]
    out.append(
        f"- status right: {c['held_out']['status_ok']} of {report['problems']} against {c['shipped']['status_ok']}; "
        f"leads missed {c['held_out']['leads_missed']} against {c['shipped']['leads_missed']}; "
        f"shape violations {c['held_out']['violations']} against {c['shipped']['violations']}"
    )
    out += [
        "",
        f"Picked on all {report['problems']} problems: cut {report['all_problems_cut']:.2f}. "
        f"Recommended: cut {report['recommended_cut']:.2f}, because {report['reason']}.",
    ]
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None, *, grouping_for: Callable[[float], ExploreOptionsFn] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.explore_cut",
        description="choose corpus_explore's grouping cut by leave-one-problem-out",
    )
    parser.add_argument("--profiles", type=Path, default=DEFAULT_PROFILES)
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    parser.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS, help="names the problems the labels may hold")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--draws", type=int, default=DRAWS)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args(argv)
    make = grouping_for if grouping_for is not None else (lambda cut: core_grouping(cut=cut))
    problems = {
        json.loads(line)["query_id"] for line in args.pairs.read_text(encoding="utf-8").splitlines() if line.strip()
    }
    try:
        recorded = load_recorded(args.profiles)
        labels = load_labels(args.labels, problems)
        by_cut: dict[float, dict[str, ProblemScore]] = {}
        grid: dict[str, dict[str, Any]] = {}
        for cut in GRID:
            scored = score_explore(recorded, labels, make(cut))
            by_cut[cut] = {row.problem: row for row in scored.rows}
            grid[f"{cut:.2f}"] = {**_measures(scored.rows), **_counts(scored.rows)}
    except GradeError as exc:
        print(f"corpus: {exc}", file=sys.stderr)
        return 1
    result = leave_one_out(by_cut)
    intervals = bootstrap(result.held_out, result.shipped_rows, draws=args.draws, seed=args.seed)
    every = sorted(by_cut[SHIPPED_CUT])
    chosen = pick_cut(by_cut, every)
    cut, reason = recommend(chosen, intervals)
    report: dict[str, Any] = {
        "problems": len(every),
        "draws": args.draws,
        "seed": args.seed,
        "grid": grid,
        "picks": result.picks,
        "pick_counts": {f"{c:.2f}": n for c, n in sorted(Counter(result.picks.values()).items())},
        "held_out": {name: asdict(interval) for name, interval in intervals.items()},
        "counts": {"held_out": _counts(result.held_out), "shipped": _counts(result.shipped_rows)},
        "all_problems_cut": chosen,
        "recommended_cut": cut,
        "reason": reason,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "explore-cut.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    text = markdown(report)
    (args.out / "explore-cut.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


def _counts(rows: Sequence[ProblemScore]) -> dict[str, int]:
    return {
        "status_ok": sum(row.status_ok for row in rows),
        "leads_missed": sum(row.leads_missed for row in rows),
        "violations": sum(len(row.violations) for row in rows),
    }


if __name__ == "__main__":
    raise SystemExit(main())

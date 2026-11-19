"""Scoring the corpus_compare judge round: what the judge graded and labelled, against what our server
showed.

Two parts, both read from files, no model:

- relevance: the relevance judge graded 0-3 whether a pooled file implements an approach to its problem
  (`pairs.jsonl` and the grades). For each problem, the files our search showed (its first `depth`) and the files the
  comparison showed as its groups' representatives are scored: precision (grade 2 or 3 over the files shown), the mean
  grade, how many repos the files come from and the share the leading repo holds (the per-repo cap is gone), and
  for the search the nDCG against the best order of every file the round pooled for that problem. The pool holds only
  our own files, so this says how good our list is by the judge's reading; it cannot say what we missed.
- explore: each problem's recorded profiles replayed through the grouping the engine ships, scored against the
  mechanism labels (`explore_eval`). Profiles with no labels are the no-answer controls that did not abstain, and are
  listed with the map they got.

    python -m engineering_corpus.bench.compare_score --out data/compare-judge/score
"""

import argparse
import json
import math
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from engineering_corpus.bench.explore_eval import (
    Labels,
    MapView,
    ProblemScore,
    load_labels,
    score_problem,
    summary,
)
from engineering_corpus.bench.explore_replay import replay
from engineering_corpus.bench.explore_round import Recorded, load_recorded
from engineering_corpus.server import ExploreOptionsFn

GRADES = Path(__file__).resolve().parents[4] / ".claude" / "agent-memory" / "relevance-judge" / "grades" / "sonnet"
PREFIX = "cmp-b"
DEPTH = 10
RELEVANT = 2
ARMS = ("search", "compare")
DEFAULT_RUNS = Path("data/bakeoff/compare-runs")
DEFAULT_PAIRS = Path("data/compare-judge/pairs.jsonl")
DEFAULT_PROFILES = Path("data/compare-judge/profiles")
DEFAULT_LABELS = Path("data/compare-judge/mechanism-labels.json")
DEFAULT_OUT = Path("data/compare-judge/score")


class GradeError(ValueError):
    """Grades, pairs or labels that do not fit each other; the message names what."""


def load_grades(folder: Path, prefix: str = PREFIX) -> dict[str, int]:
    """Every `<prefix>*.tsv` in the folder: lines of `pair<TAB>grade`, grade 0 to 3. A pair graded twice must agree."""
    grades: dict[str, int] = {}
    seen_in: dict[str, str] = {}
    for path in sorted(folder.glob(f"{prefix}*.tsv")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) != 2 or parts[1] not in {"0", "1", "2", "3"}:
                raise GradeError(f"{path.name}:{number}: expected `pair<TAB>grade` with a grade 0 to 3, got {line!r}")
            pair_id, grade = parts[0], int(parts[1])
            if pair_id in grades and grades[pair_id] != grade:
                raise GradeError(
                    f"{pair_id}: graded {grades[pair_id]} in {seen_in[pair_id]} and {grade} in {path.name}"
                )
            grades[pair_id] = grade
            seen_in[pair_id] = path.name
    return grades


def check_grades(pairs: Sequence[Mapping[str, Any]], grades: Mapping[str, int]) -> None:
    """Every pooled pair has a grade, and no grade names a pair the pool does not hold."""
    known = {str(p["pair"]) for p in pairs}
    if lacking := sorted(known - grades.keys()):
        raise GradeError(f"{len(lacking)} pairs have no grade, e.g. {', '.join(lacking[:5])}")
    if strays := sorted(grades.keys() - known):
        raise GradeError(f"{len(strays)} grades name no pooled pair, e.g. {', '.join(strays[:5])}")


@dataclass(frozen=True, slots=True)
class ArmScore:
    """One problem's files from one arm, read through the judge's grades. `ndcg` is the search arm's nDCG against the
    best order of every file pooled for the problem (the comparison's representatives are not a ranking)."""

    problem: str
    arm: str
    files: int
    relevant: int
    precision: float | None
    mean_grade: float | None
    repos: int
    top_repo_share: float | None
    ndcg: float | None


def _repo(doc: str) -> str:
    return "/".join(doc.split("/")[:3])


def _dcg(grades: Sequence[int]) -> float:
    return sum(grade / math.log2(rank + 2) for rank, grade in enumerate(grades))


def score_arms(
    runs: Path, pairs: Sequence[Mapping[str, Any]], grades: Mapping[str, int], *, depth: int = DEPTH
) -> list[ArmScore]:
    """Per problem and arm, from the run reports `compare_round pool` wrote and the grades."""
    pair_of = {(str(p["query_id"]), str(p["file"])): str(p["pair"]) for p in pairs}
    pooled: dict[str, list[int]] = {}
    for (problem, _), pair_id in pair_of.items():
        if pair_id not in grades:
            raise GradeError(f"{problem}: pair {pair_id} has no grade")
        pooled.setdefault(problem, []).append(grades[pair_id])
    rows: list[ArmScore] = []
    for arm in ARMS:
        report = json.loads((runs / f"compare-round-{arm}.json").read_text(encoding="utf-8"))
        for problem, listed in report["top_files"].items():
            docs = list(dict.fromkeys(str(entry[0]) for entry in listed))
            if arm == "search":
                docs = docs[:depth]
            got: list[int] = []
            for doc in docs:
                pair_id = pair_of.get((problem, doc))
                if pair_id is None:
                    raise GradeError(f"{problem}: {doc} is in the {arm} run but has no pair")
                if pair_id not in grades:
                    raise GradeError(f"{problem}: pair {pair_id} ({doc}) has no grade")
                got.append(grades[pair_id])
            by_repo = Counter(_repo(doc) for doc in docs)
            ideal = _dcg(sorted(pooled.get(problem, []), reverse=True)[:depth])
            rows.append(
                ArmScore(
                    problem=problem,
                    arm=arm,
                    files=len(docs),
                    relevant=sum(grade >= RELEVANT for grade in got),
                    precision=sum(grade >= RELEVANT for grade in got) / len(got) if got else None,
                    mean_grade=sum(got) / len(got) if got else None,
                    repos=len(by_repo),
                    top_repo_share=max(by_repo.values()) / len(docs) if docs else None,
                    ndcg=_dcg(got) / ideal if arm == "search" and ideal > 0 else None,
                )
            )
    return rows


def _mean(values: Sequence[float | None]) -> float | None:
    kept = [v for v in values if v is not None]
    return sum(kept) / len(kept) if kept else None


def relevance_summary(rows: Sequence[ArmScore]) -> dict[str, dict[str, Any]]:
    """Per arm: the problems, the files shown, the pooled precision (all relevant files over all files shown), and the
    mean over problems of the precision, mean grade, nDCG, repos and the leading repo's share."""
    out: dict[str, dict[str, Any]] = {}
    for arm in ARMS:
        mine = [row for row in rows if row.arm == arm]
        files = sum(row.files for row in mine)
        out[arm] = {
            "problems": len(mine),
            "files": files,
            "precision": sum(row.relevant for row in mine) / files if files else None,
            "mean_problem_precision": _mean([row.precision for row in mine]),
            "mean_grade": _mean([row.mean_grade for row in mine]),
            "mean_ndcg": _mean([row.ndcg for row in mine]),
            "mean_repos": _mean([float(row.repos) for row in mine]),
            "mean_top_repo_share": _mean([row.top_repo_share for row in mine]),
            "problems_without_a_relevant_file": sum(row.relevant == 0 for row in mine),
        }
    return out


@dataclass(frozen=True, slots=True)
class ControlMap:
    """A no-answer control that did not abstain: the map the grouping made of its profiles."""

    problem: str
    status: str
    options: int
    leads: int


@dataclass(frozen=True, slots=True)
class ExploreScore:
    rows: list[ProblemScore]
    summary: dict[str, dict[str, Any]]
    controls: list[ControlMap]


def score_explore(
    recorded: Mapping[str, Recorded],
    labels: Mapping[str, Labels],
    grouping: ExploreOptionsFn,
    *,
    unrecorded: str | None = None,
) -> ExploreScore:
    """Replay every recorded problem through `grouping`; the ones with labels are scored, the others listed. A labelled
    problem with no recorded profiles is an error, unless `unrecorded` names the status its answer had (the server
    keeps no profiles for a question it answers `no_strong_match`): it is scored as an empty map with that status."""
    absent = sorted(set(labels) - set(recorded))
    if absent and unrecorded is None:
        raise GradeError(f"labels for {', '.join(absent)} but no recorded profiles for them")
    rows: list[ProblemScore] = []
    controls: list[ControlMap] = []
    for problem in sorted(set(recorded) | set(absent)):
        if problem not in recorded:
            empty = MapView(status=str(unrecorded), options=(), total_options=0, leads=(), total_leads=0)
            rows.append(score_problem(problem, empty, labels[problem]))
            continue
        got = replay(recorded[problem], grouping)
        if problem in labels:
            lineage = dict(zip(recorded[problem].names, recorded[problem].lineages, strict=True))
            rows.append(score_problem(problem, got, labels[problem], lineage=lineage))
        else:
            controls.append(ControlMap(problem, got.status, got.total_options, got.total_leads))
    return ExploreScore(sorted(rows, key=lambda row: row.problem), summary(rows), controls)


def _fmt(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _head(*columns: str) -> list[str]:
    return ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]


def markdown(report: Mapping[str, Any], rows: Sequence[ArmScore], explore: ExploreScore) -> str:
    out = ["# The compare round, scored", ""]
    grades = report["grades"]
    out.append(
        f"{grades['pairs']} pooled pairs, each graded by one Sonnet judge (0 to 3; relevant is {RELEVANT} or 3): "
        + ", ".join(f"grade {g}: {n}" for g, n in sorted(grades["counts"].items()))
        + "."
    )
    out += ["", "## Relevance of the files our server showed", ""]
    out += _head(
        "Arm",
        "Problems",
        "Files",
        "Precision",
        "Mean grade",
        "nDCG (search)",
        "Repos",
        "Top repo's share",
        "No relevant",
    )
    for arm, s in report["relevance"].items():
        out.append(
            f"| {arm} | {s['problems']} | {s['files']} | {_fmt(s['precision'])} | {_fmt(s['mean_grade'], 2)} | "
            f"{_fmt(s['mean_ndcg'])} | {_fmt(s['mean_repos'], 1)} | {_fmt(s['mean_top_repo_share'], 2)} | "
            f"{s['problems_without_a_relevant_file']} |"
        )
    out += ["", "Per problem (search arm: first files; comparison arm: its representatives):", ""]
    out += _head(
        "Problem", "Search files", "Relevant", "nDCG", "Repos", "Top repo", "Compare files", "Relevant", "Repos"
    )
    by = {(r.problem, r.arm): r for r in rows}
    for problem in sorted({r.problem for r in rows}):
        s, c = by[(problem, "search")], by[(problem, "compare")]
        out.append(
            f"| {problem} | {s.files} | {s.relevant} | {_fmt(s.ndcg)} | {s.repos} | {_fmt(s.top_repo_share, 2)} | "
            f"{c.files} | {c.relevant} | {c.repos} |"
        )
    out += ["", "## The explore map against the mechanism labels", ""]
    out += _head(
        "Stratum", "Problems", "Coverage", "Purity", "Status ok", "Split", "Leads missed", "Unlabelled", "Violations"
    )
    for name, s in explore.summary.items():
        out.append(
            f"| {name} | {s['problems']} | {_fmt(s['coverage'])} | {_fmt(s['purity'])} | {s['status_ok']} | "
            f"{s['split_options']} | {s['leads_missed']} | {s['unlabelled']} | {s['violations']} |"
        )
    out.append("")
    out += _head("Problem", "Status", "References", "Covered", "Options", "Members", "Pure members", "Leads missed")
    for r in explore.rows:
        out.append(
            f"| {r.problem} | {r.status} (expected {r.expected_status}) | {len(r.references)} | {len(r.covered)} | "
            f"{r.options} | {r.members} | {r.pure_members} | {r.leads_missed} |"
        )
    out += ["", "## No-answer controls that did not abstain", ""]
    if explore.controls:
        out += [f"- {c.problem}: {c.status}, {c.options} options, {c.leads} leads" for c in explore.controls]
    else:
        out.append("None: every control abstained.")
    return "\n".join(out) + "\n"


def core_grouping(
    *, cut: float | None = None, package_weight: float | None = None, min_backing: int | None = None
) -> ExploreOptionsFn:
    """The grouping the server ships behind corpus_explore: the core's, which backs a group by lineages alone. A knob
    left as None keeps the shipped value."""
    from engineering_corpus._core import explore_options

    def grouping(
        profiles: list[Any], names: list[str], lineages: list[str]
    ) -> tuple[list[tuple[list[int], list[str], list[str]]], list[list[int]]]:
        return explore_options(profiles, lineages, cut=cut, package_weight=package_weight, min_backing=min_backing)

    return grouping


def main(argv: Sequence[str] | None = None, *, grouping: ExploreOptionsFn | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.compare_score",
        description="score the corpus_compare judge round: relevance grades and mechanism labels",
    )
    parser.add_argument("--runs", type=Path, default=DEFAULT_RUNS, help="the run reports `compare_round pool` wrote")
    parser.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS)
    parser.add_argument("--grades", type=Path, default=GRADES, help="the folder holding the judge's cmp-b*.tsv")
    parser.add_argument("--profiles", type=Path, default=DEFAULT_PROFILES)
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS, help="the merged mechanism labels")
    parser.add_argument("--depth", type=int, default=DEPTH)
    parser.add_argument(
        "--unrecorded-status",
        help="score a labelled problem with no recorded profiles as an empty map with this status",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--cut", type=float, help="the grouping's merge distance (shipped default if absent)")
    parser.add_argument("--package-weight", type=float, help="the grouping's package share (shipped default)")
    parser.add_argument("--min-backing", type=int, help="independent repos an option needs (shipped default)")
    args = parser.parse_args(argv)
    pairs = [json.loads(line) for line in args.pairs.read_text(encoding="utf-8").splitlines() if line.strip()]
    try:
        grades = load_grades(args.grades)
        check_grades(pairs, grades)
        rows = score_arms(args.runs, pairs, grades, depth=args.depth)
        recorded = load_recorded(args.profiles)
        labels = load_labels(args.labels, {p["query_id"] for p in pairs})
        if grouping is None:
            grouping = core_grouping(cut=args.cut, package_weight=args.package_weight, min_backing=args.min_backing)
        explore = score_explore(recorded, labels, grouping, unrecorded=args.unrecorded_status)
    except GradeError as exc:
        print(f"corpus: {exc}", file=sys.stderr)
        return 1
    report: dict[str, Any] = {
        "grades": {"pairs": len(pairs), "counts": dict(sorted(Counter(grades[str(p["pair"])] for p in pairs).items()))},
        "relevance": relevance_summary(rows),
        "problems": [asdict(row) for row in rows],
        "explore": explore.summary,
        "explore_problems": [asdict(row) for row in explore.rows],
        "controls_not_abstained": [asdict(c) for c in explore.controls],
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "compare-score.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    text = markdown(report, rows, explore)
    (args.out / "compare-score.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Rerunning the benchmark and checking the rerun.

Three tiers, from exact to bounded:
- **Rescore (exact).** `rankings` writes every tool's ranked files per query of one track (A, or B with `--track B`), as
  the harness parsed them, from the recorded answers; the rankings and the frozen labels (`bench/frozen.py`) give back
  the published metrics to the last digit. `verify` checks that track's report against them. Nothing is asked of any
  tool.
- **Ours (expected to match).** The same pinned index, model revision and engine give the same vectors on one machine
  (thread counts moved no chunk vector, batching moved them by at most 6e-7), so a fresh run is expected to give the
  same rankings; `compare` allows one query's worth of movement per metric. That is an expectation: no fresh index build
  has been repeated, and other hardware is unmeasured.
- **Public tools (reported, no band).** Sourcegraph, searchcode and GitHub answer from their own indexes, which move.
  The drift map says how: searchcode searched another commit than our pin for 7 of the 12 repos (75 of 124 queries),
  no relevant file was renamed or deleted, 158 (query, file) pairs were modified in place; GitHub's drift cannot be
  mapped (default branch, no commit in the answer). No numeric band is claimed until two live runs exist, so `compare`
  prints each movement and fails none of them.

    python -m engineering_corpus.bench.rerun rankings [--track B] --store <answers> --out <rankings.json>
    python -m engineering_corpus.bench.rerun verify --report <report.json> --rankings <rankings.json> \\
        --labels <labels.json>
    python -m engineering_corpus.bench.rerun compare <published report.json> <rerun report.json>
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engineering_corpus.bench.pool import ARMS, DEFAULT_QUERIES
from engineering_corpus.bench.public import pins_from, track_plan
from engineering_corpus.bench.run import load_judged, merged_queries
from engineering_corpus.bench.score import labels, score
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import OURS, ours_request, parse_ours, scope_of, track_a, track_b
from engineering_corpus.evaluate import METRICS, SeedQuery

SCHEMA = 1
EXACT = 1e-9
# Ours may move by this many queries' worth of each metric (an expectation, not yet measured); a public tool has no
# band until two live runs exist.
OURS_QUERIES = 1
TRACK_A = "A"
TRACK_B = "B"


def rankings_from_store(
    store: Store,
    queries: Sequence[SeedQuery],
    pins: Mapping[str, str],
    *,
    arms: Sequence[tuple[str, str]] = ARMS,
    track: str = TRACK_A,
) -> dict[str, Any]:
    """One track's rankings from the recorded answers (`queries` are that track's): per arm (`tool/form`), the ranked
    files of every answered query, whole (MRR looks past 20), and the ids of the queries whose answer is an error. The
    requests are the ones the tool was asked on that track (`public.track_plan`). An arm with no recorded answer is left
    out; an answer that is not there is skipped; a damaged one is a ReplayError."""
    out: dict[str, Any] = {}
    for tool, form in arms:
        if tool == OURS:
            requests, parse = [ours_request(q) for q in queries], parse_ours
        else:
            build, parse = track_plan(tool, track)
            requests = build(tool, queries, form, pins)
        rankings: dict[str, list[str]] = {}
        failed: list[str] = []
        for request in requests:
            try:
                raw = store.get(request)
            except ReplayError as exc:
                if exc.kind != "missing":
                    raise
                continue
            if not isinstance(raw, Mapping):
                raise ReplayError("corrupt", str(request.get("query_id")))
            answer = parse(raw)
            if answer.status == "error":
                failed.append(str(request["query_id"]))
            else:
                rankings[str(request["query_id"])] = list(answer.files)
        if rankings or failed:
            out[f"{tool}/{form}"] = {"rankings": rankings, "failed": sorted(failed)}
    return {"schema": SCHEMA, "track": track, "arms": out}


def rescore(
    arm: Mapping[str, Any], queries: Sequence[SeedQuery], judged: Mapping[str, Mapping[str, int]]
) -> dict[str, float] | None:
    """The metrics of one arm's rankings, as `bench.run.report` computes them for track A; None when none answered."""
    rankings = arm["rankings"]
    if not rankings:
        return None
    by_id = {q.id: q for q in queries}
    relevant = labels([by_id[qid] for qid in rankings], judged, scope_of)
    return score(rankings, relevant)


def verify(
    report: Mapping[str, Any],
    rankings: Mapping[str, Any],
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
) -> list[str]:
    """What differs between the report's track (the one the rankings are of) and what the rankings and labels give;
    empty when it matches."""
    problems: list[str] = []
    arms = rankings.get("arms", {})
    track_id = rankings.get("track", TRACK_A)
    tracks = [track for track in report.get("tracks", []) if track.get("id") == track_id]
    if not tracks:
        problems.append(f"the report has no track {track_id}, which the rankings are of")
    for track in tracks:
        for row in track.get("tools", []):
            key = f"{row['tool']}/{row['form']}"
            arm = arms.get(key)
            if arm is None:
                problems.append(f"{key}: no rankings for this row")
                continue
            if (len(arm["rankings"]), len(arm["failed"])) != (row.get("answered"), row.get("errors")):
                problems.append(
                    f"{key}: answered {len(arm['rankings'])} and errors {len(arm['failed'])} in the rankings, "
                    f"{row.get('answered')} and {row.get('errors')} in the report"
                )
            now, published = rescore(arm, queries, judged), row.get("metrics")
            if now is None or published is None:
                if now != published:
                    problems.append(f"{key}: metrics {published} in the report, {now} from the rankings")
                continue
            for name in METRICS:
                if abs(now[name] - published[name]) > EXACT:
                    problems.append(f"{key}: {name} {published[name]} in the report, {now[name]} from the rankings")
    return problems


@dataclass(frozen=True, slots=True)
class Finding:
    tool: str
    metric: str
    published: float | None
    rerun: float | None
    # What the tool may move by, or None when it has no band; the verdict is match, outside, no band or missing.
    allowed: float | None
    verdict: str


@dataclass(frozen=True, slots=True)
class Comparison:
    # Whether both reports name the same frozen inputs: same, different or unknown (a report without a digest).
    inputs: str
    findings: tuple[Finding, ...]

    @property
    def ok(self) -> bool:
        return self.inputs != "different" and all(f.verdict in ("match", "no band") for f in self.findings)


def _rows(report: Mapping[str, Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
    return {
        (str(track.get("id")), str(row["tool"])): row for track in report.get("tracks", []) for row in track["tools"]
    }


def compare(published: Mapping[str, Any], rerun: Mapping[str, Any]) -> Comparison:
    """A rerun's report against the published one, metric by metric, under the band each tool has earned."""
    then, now = published.get("inputs"), rerun.get("inputs")
    inputs = "unknown" if not (then and now) else ("same" if then == now else "different")
    before, after = _rows(published), _rows(rerun)
    findings: list[Finding] = []
    for key in sorted({*before, *after}):
        track, tool = key
        label = tool if track == TRACK_A else f"{tool} (track {track})"
        if key not in before or key not in after:
            findings.append(Finding(label, "-", None, None, None, "missing"))
            continue
        old, new = before[key].get("metrics"), after[key].get("metrics")
        if not old or not new:
            findings.append(Finding(label, "-", None, None, None, "missing"))
            continue
        answered = max(int(after[key].get("answered") or 0), 1)
        allowed = OURS_QUERIES / answered if tool == OURS else None
        for name in METRICS:
            delta = abs(new[name] - old[name])
            if allowed is None:
                verdict = "match" if delta <= EXACT else "no band"
            else:
                verdict = "match" if delta <= allowed + EXACT else "outside"
            findings.append(Finding(label, name, old[name], new[name], allowed, verdict))
    return Comparison(inputs, tuple(findings))


def _load_report(path: Path) -> Mapping[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a report object")
    return data


def _queries_of(track: str, paths: Sequence[Path]) -> list[SeedQuery]:
    """The frozen queries of one track."""
    if track not in (TRACK_A, TRACK_B):
        raise ValueError(f"unknown track {track!r}")
    return (track_a if track == TRACK_A else track_b)(merged_queries(paths))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.rerun",
        description="write, verify and compare the benchmark's published rankings and reports",
    )
    parser.add_argument("action", choices=["rankings", "verify", "compare"])
    parser.add_argument("paths", nargs="*", type=Path, help="compare: the published report, then the rerun's")
    parser.add_argument("--root", type=Path, default=Path("."), help="the repo folder (default: the current one)")
    parser.add_argument("--queries", type=Path, action="append", help="query files (default: the frozen two)")
    parser.add_argument("--pins", type=Path, default=Path("bakeoff/corpus.toml"))
    parser.add_argument("--store", type=Path, help="rankings: the recorded answers")
    parser.add_argument("--out", type=Path, help="rankings: where to write the artifact")
    parser.add_argument(
        "--track", choices=[TRACK_A, TRACK_B], default=TRACK_A, help="rankings: which track (default A)"
    )
    parser.add_argument("--report", type=Path, help="verify: the report to check")
    parser.add_argument("--rankings", type=Path, help="verify: the rankings artifact")
    parser.add_argument("--labels", type=Path, help="verify: the judge's grades")
    args = parser.parse_args(argv)
    try:
        if args.action == "compare":
            if len(args.paths) != 2:
                parser.error("compare takes the published report and the rerun's")
            result = compare(_load_report(args.paths[0]), _load_report(args.paths[1]))
            print(f"inputs: {result.inputs}")
            for f in result.findings:
                moved = "" if f.published is None or f.rerun is None else f" {f.published:.4f} -> {f.rerun:.4f}"
                band = "" if f.allowed is None else f" (band {f.allowed:.4f})"
                print(f"{f.tool} {f.metric}{moved}{band}: {f.verdict}")
            return 0 if result.ok else 1
        paths = args.queries or [args.root / path for path in DEFAULT_QUERIES]
        if args.action == "rankings":
            if args.store is None or args.out is None:
                parser.error("rankings needs --store and --out")
            queries = _queries_of(args.track, paths)
            artifact = rankings_from_store(
                Store(args.store), queries, pins_from(args.root / args.pins), track=args.track
            )
            args.out.write_text(json.dumps(artifact, sort_keys=True), encoding="utf-8")
            print(f"wrote {args.out}: {len(artifact['arms'])} arms, {len(queries)} track {args.track} queries")
            return 0
        if args.report is None or args.rankings is None or args.labels is None:
            parser.error("verify needs --report, --rankings and --labels")
        artifact = _load_report(args.rankings)
        queries = _queries_of(str(artifact.get("track", TRACK_A)), paths)
        problems = verify(_load_report(args.report), artifact, queries, load_judged(args.labels))
    except (OSError, ValueError, ReplayError) as exc:
        print(f"corpus: {exc}", file=sys.stderr)
        return 1
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"every row of {args.report} matches its rankings and the labels")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

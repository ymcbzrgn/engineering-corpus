"""The second-judge round of the first held-out set, recomputed from tracked files alone.

The 916 pairs of the first held-out set (`bench/held_out.py`) were graded by Sonnet on 2026-11-13; those grades are the
published labels, `eval/benchmark/held-out/labels.json`, and the headline's main rule. On 2026-11-26 Haiku graded every
pair too, and Opus graded the pairs the other two put on different sides of the relevance line (grade 2) and a fixed
tenth of all pairs, chosen by pair id so that the sample is not picked by disagreement. Their grades are tracked as
paths and grades only, beside Sonnet's:
- `labels-haiku.json`: `{query id: {file: grade 0-3}}`, all 916 pairs;
- `labels-opus.json`: the same shape, the pairs the rule above asks Opus for;
- `judges.json`: every agreement figure, the headline scored under each judge's labels, and a `provenance` block (the
  models, the day, the runs and tokens) that no file here can recompute and that is kept as written.

Everything in `judges.json` except `provenance` is computed from the three label files and the queries' sources by
`build`, so the tracked file is checked against a recomputation (`check`) and a changed grade makes it stale. The kit's
`held-out-judges` headline reads the same computation (`summary`). The headline under Haiku's labels and under the
median of the three is a second row beside the published one; the published numbers are not moved. All three judges are
Claude models: their agreement cannot show a bias they share, and no person graded a pair.

    python -m engineering_corpus.bench.held_out_judges                 # print the tables
    python -m engineering_corpus.bench.held_out_judges check           # judges.json against the label files
    python -m engineering_corpus.bench.held_out_judges write [--provenance FILE]
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from engineering_corpus.bench.held_out import (
    GITHUB,
    OURS,
    SEARCHCODE,
    SET_1,
    HeldOut,
    HeldOutError,
    _json,
    _row,
    load,
    score_tool,
)
from engineering_corpus.bench.judge_agreement import (
    RELEVANT,
    JudgeError,
    agreement,
    in_audit,
    line_intervals,
    median_grades,
    opus_wanted,
    pair_id,
)

SPEC = SET_1
HAIKU_FILE, OPUS_FILE, JUDGES = "labels-haiku.json", "labels-opus.json", "judges.json"
SCHEMA = 1
HEADLINE_METRICS = ("recall@20", "ndcg@10")
REGENERATE = (
    "Regenerate on purpose with `python -m engineering_corpus.bench.held_out_judges write`. Regenerating changes "
    "`judges.json`, which the held-out manifest freezes, so the manifest is written again and every number published "
    "from the old file is stale."
)
LABELS = {"sonnet": "sonnet", "haiku": "haiku", "median": "median of three"}


@dataclass(frozen=True, slots=True)
class Round:
    """The first set's three judges' grades, keyed by pair id (`pair_id`), and where each pair is."""

    data: HeldOut
    sonnet: Mapping[str, int]
    haiku: Mapping[str, int]
    opus: Mapping[str, int]
    pair_of: Mapping[str, tuple[str, str]]  # pair id -> (query id, file)
    haiku_labels: Mapping[str, Mapping[str, int]]


def _grades(folder: Path, name: str, queries: set[str]) -> dict[str, dict[str, int]]:
    where = f"{SPEC.folder}/{name}"
    document = _json(folder / name)
    if not isinstance(document, dict) or not all(
        isinstance(files, dict) and all(isinstance(f, str) for f in files) for files in document.values()
    ):
        raise HeldOutError(f"{where}: expected {{query id: {{file: grade}}}}")
    if unknown := sorted(set(document) - queries):
        raise HeldOutError(f"{where}: grades for unknown queries {unknown}")
    if any(
        isinstance(grade, bool) or not isinstance(grade, int) or not 0 <= grade <= 3
        for files in document.values()
        for grade in files.values()
    ):
        raise HeldOutError(f"{where}: a grade is not a whole number from 0 to 3")
    return document


def _by_pair(labels: Mapping[str, Mapping[str, int]]) -> dict[str, int]:
    return {pair_id(query, file): grade for query, files in labels.items() for file, grade in files.items()}


def load_round(root: Path = Path()) -> Round:
    """The three judges' grades under `root`. Haiku must have graded every pair Sonnet did, and Opus exactly the pairs
    the rule asks for (`opus_wanted`); anything else is refused with what differs."""
    data = load(root, SPEC)
    folder = root / SPEC.folder
    ids = {query.id for query in data.queries}
    haiku_labels = _grades(folder, HAIKU_FILE, ids)
    opus_labels = _grades(folder, OPUS_FILE, ids)
    pair_of = {pair_id(q, f): (q, f) for q, files in data.labels.items() for f in files}
    sonnet = _by_pair(data.labels)
    if len(pair_of) != len(sonnet):
        raise HeldOutError("two pairs of the first set share a pair id")
    haiku, opus = _by_pair(haiku_labels), _by_pair(opus_labels)
    if extra := sorted(set(haiku) - set(sonnet)):
        raise HeldOutError(f"{SPEC.folder}/{HAIKU_FILE}: {len(extra)} pairs not graded by Sonnet, first {extra[0]}")
    if missing := sorted(set(sonnet) - set(haiku)):
        raise HeldOutError(f"Haiku graded {len(haiku)} of {len(sonnet)} pairs: {len(missing)} missing")
    if extra := sorted(set(opus) - set(sonnet)):
        raise HeldOutError(f"{SPEC.folder}/{OPUS_FILE}: {len(extra)} pairs not graded by Sonnet, first {extra[0]}")
    try:
        wanted = opus_wanted(haiku, sonnet, sorted(sonnet))
    except JudgeError as error:  # pragma: no cover: both judges were checked to cover every pair above
        raise HeldOutError(str(error)) from error
    if unasked := sorted(set(opus) - wanted):
        raise HeldOutError(f"Opus graded {len(unasked)} pairs the rule did not ask for, first {unasked[0]}")
    if unlabelled := sorted(wanted - set(opus)):
        raise HeldOutError(f"Opus did not grade {len(unlabelled)} pairs the rule asks for, first {unlabelled[0]}")
    return Round(data, sonnet, haiku, opus, pair_of, haiku_labels)


def _nested(grades: Mapping[str, int], pair_of: Mapping[str, tuple[str, str]]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for pair, grade in grades.items():
        query, file = pair_of[pair]
        out.setdefault(query, {})[file] = grade
    return out


def _agreement(a: Mapping[str, int], b: Mapping[str, int], pairs: Sequence[str]) -> dict[str, Any]:
    return {**agreement(a, b, pairs), "interval": line_intervals(a, b, pairs)}


def _by_source(result: Round, pairs: Sequence[str]) -> dict[str, Any]:
    stratum = {q.id: q.stratum for q in result.data.queries}
    out: dict[str, Any] = {}
    for kind in SPEC.kinds:
        sample = [p for p in pairs if stratum[result.pair_of[p][0]] == kind]
        stats = agreement(result.haiku, result.sonnet, sample)
        out[kind] = {"pairs": len(sample), "raw_line": stats["raw_line"], "kappa_line": stats["kappa_line"]}
    return out


def _headline(data: HeldOut, labels: Mapping[str, Mapping[str, int]] | None) -> dict[str, dict[str, float]]:
    """Each tool's Recall@20 and nDCG@10 by the benchmark's own scorer under `labels` (the published ones when None)."""
    scored = data if labels is None else replace(data, labels=labels)
    return {
        tool: {m: score_tool(scored, tool)["metrics"][m] for m in HEADLINE_METRICS}
        for tool in (OURS, GITHUB, SEARCHCODE)
    }


def build(root: Path, provenance: Mapping[str, Any]) -> dict[str, Any]:
    """The contents of `judges.json`: every figure recomputed from the label files, and `provenance` as given."""
    result = load_round(root)
    pairs = sorted(result.sonnet)
    audit = [p for p in pairs if in_audit(p)]
    cross = [p for p in pairs if (result.haiku[p] >= RELEVANT) != (result.sonnet[p] >= RELEVANT)]
    median = median_grades(result.haiku, result.sonnet, result.opus, pairs)
    with_sonnet = sum((result.opus[p] >= RELEVANT) == (result.sonnet[p] >= RELEVANT) for p in cross)
    relevant = {"haiku": result.haiku, "sonnet": result.sonnet, "median": median}
    document = {
        "schema": SCHEMA,
        "set": 1,
        "judges": {"sonnet": len(result.sonnet), "haiku": len(result.haiku), "opus": len(result.opus)},
        "haiku_vs_sonnet": {
            **_agreement(result.haiku, result.sonnet, pairs),
            "by_source": _by_source(result, pairs),
        },
        "opus_fixed_tenth": {
            "pairs": len(audit),
            "vs_sonnet": _agreement(result.opus, result.sonnet, audit),
            "vs_haiku": _agreement(result.opus, result.haiku, audit),
            "relevant": {
                name: sum(grades[p] >= RELEVANT for p in audit)
                for name, grades in (("opus", result.opus), ("sonnet", result.sonnet), ("haiku", result.haiku))
            },
        },
        "opus_cross_line": {
            "pairs": len(cross),
            "sided_with_sonnet": with_sonnet,
            "sided_with_haiku": len(cross) - with_sonnet,
        },
        "relevant": {name: sum(grades[p] >= RELEVANT for p in pairs) for name, grades in relevant.items()},
        "median": {
            "became_relevant": sum(median[p] >= RELEVANT > result.sonnet[p] for p in pairs),
            "stopped_being_relevant": sum(result.sonnet[p] >= RELEVANT > median[p] for p in pairs),
        },
        "headline": {
            "sonnet": _headline(result.data, None),
            "haiku": _headline(result.data, result.haiku_labels),
            "median": _headline(result.data, _nested(median, result.pair_of)),
        },
        "provenance": dict(provenance),
    }
    return json.loads(_dump(document))  # as the file holds it: an interval is a list, so a read file compares equal


def _dump(document: Mapping[str, Any]) -> str:
    return json.dumps(document, indent=1, sort_keys=True) + "\n"


def _tracked_provenance(root: Path) -> dict[str, Any]:
    path = root / SPEC.folder / JUDGES
    if not path.is_file():
        raise HeldOutError(
            f"{SPEC.folder}/{JUDGES}: no provenance to keep (the first write needs --provenance FILE: the models, the "
            "day, the runs and tokens, which the label files cannot give)"
        )
    provenance = _json(path).get("provenance")
    if not isinstance(provenance, dict) or not provenance:
        raise HeldOutError(f"{SPEC.folder}/{JUDGES}: `provenance` is empty")
    return provenance


def write(root: Path, provenance: Mapping[str, Any] | None = None) -> Path:
    """Write `judges.json` from the label files; the provenance is the given one, else the tracked file's."""
    document = build(root, provenance if provenance is not None else _tracked_provenance(root))
    path = root / SPEC.folder / JUDGES
    path.write_text(_dump(document), encoding="utf-8")
    return path


def check(root: Path) -> list[str]:
    """What differs between the tracked `judges.json` and a recomputation from the label files, one line per section,
    ending with REGENERATE; an empty list when the file is what the grades give."""
    where = f"{SPEC.folder}/{JUDGES}"
    path = root / SPEC.folder / JUDGES
    if not path.is_file():
        return [f"{where}: not there", REGENERATE]
    tracked = _json(path)
    try:
        fresh = build(root, _tracked_provenance(root))
    except HeldOutError as error:
        return [str(error), REGENERATE]
    problems = [
        f"{where}: {key} differs from what the label files give"
        for key in sorted({*tracked, *fresh})
        if tracked.get(key) != fresh.get(key)
    ]
    return [*problems, REGENERATE] if problems else []


# ---------------------------------------------------------------- the kit's rows

AGREE = "Haiku against Sonnet, all {pairs} pairs (relevant is a grade of 2 or 3)"
BY_SOURCE = "Haiku against Sonnet, by the source of the question"
TENTH = "Opus against each judge, on the fixed tenth of the pairs ({pairs} pairs, chosen by pair id)"
CROSS = "Where Haiku and Sonnet put a file on different sides of the line ({pairs} pairs, graded by Opus)"
MEDIAN = "The median of the three judges' grades"
UNDER = "Held-out headline under each judge's labels"
NAMES = {OURS: "ours", GITHUB: "github keywords", SEARCHCODE: "searchcode keywords"}


def _agreement_rows(prefix: str, group: str, figures: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_interval, kappa_interval = figures["interval"]["raw_line"], figures["interval"]["kappa_line"]
    return [
        _row(f"{prefix}: same side of the relevance line", group, "percent", figures["raw_line"]),
        _row(f"{prefix}: same side of the line, interval low end", group, "percent", raw_interval[0]),
        _row(f"{prefix}: same side of the line, interval high end", group, "percent", raw_interval[1]),
        _row(f"{prefix}: Cohen's kappa on the line", group, "fraction", figures["kappa_line"]),
        _row(f"{prefix}: kappa on the line, interval low end", group, "fraction", kappa_interval[0]),
        _row(f"{prefix}: kappa on the line, interval high end", group, "fraction", kappa_interval[1]),
        _row(f"{prefix}: same grade, 0 to 3", group, "percent", figures["raw"]),
        _row(f"{prefix}: quadratic-weighted kappa", group, "fraction", figures["qwk"]),
    ]


def kit_rows(figures: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The rows the kit's `held-out-judges` headline publishes (key, expression, group, unit, exact value), from the
    figures `build` gives: the agreement, then the headline under each judge's labels."""
    hs, tenth, cross = figures["haiku_vs_sonnet"], figures["opus_fixed_tenth"], figures["opus_cross_line"]
    agree, (both_not, h_not_s_rel), (h_rel_s_not, both_rel) = AGREE.format(pairs=hs["pairs"]), *hs["line_table"]
    rows = [_row("Haiku and Sonnet: pairs", agree, "count", hs["pairs"])]
    rows.append(_row("Opus: reviewed pairs", "Judge coverage", "count", figures["judges"]["opus"]))
    rows += _agreement_rows("Haiku and Sonnet", agree, hs)
    rows += [
        _row("Haiku and Sonnet: both call the file not relevant", agree, "count", both_not),
        _row("Haiku and Sonnet: Sonnet calls it relevant, Haiku does not", agree, "count", h_not_s_rel),
        _row("Haiku and Sonnet: Haiku calls it relevant, Sonnet does not", agree, "count", h_rel_s_not),
        _row("Haiku and Sonnet: both call the file relevant", agree, "count", both_rel),
        _row("Haiku: files called relevant", agree, "count", figures["relevant"]["haiku"]),
        _row("Sonnet: files called relevant", agree, "count", figures["relevant"]["sonnet"]),
    ]
    for kind, part in hs["by_source"].items():
        rows.append(_row(f"Haiku and Sonnet, {kind} queries: pairs", BY_SOURCE, "count", part["pairs"]))
        rows.append(
            _row(f"Haiku and Sonnet, {kind} queries: kappa on the line", BY_SOURCE, "fraction", part["kappa_line"])
        )
    group = TENTH.format(pairs=tenth["pairs"])
    rows.append(_row("Opus: fixed tenth, pairs", group, "count", tenth["pairs"]))
    for other, key in (("Sonnet", "vs_sonnet"), ("Haiku", "vs_haiku")):
        rows += _agreement_rows(f"Opus and {other}", group, tenth[key])
    rows += [
        _row(f"{name}: fixed tenth, files called relevant", group, "count", n) for name, n in _named(tenth["relevant"])
    ]
    where = CROSS.format(pairs=cross["pairs"])
    rows += [
        _row("Haiku and Sonnet differ on the line: pairs", where, "count", cross["pairs"]),
        _row("Opus sided with Sonnet where Haiku and Sonnet differ", where, "count", cross["sided_with_sonnet"]),
        _row("Opus sided with Haiku where Haiku and Sonnet differ", where, "count", cross["sided_with_haiku"]),
        _row("Median of three: files called relevant", MEDIAN, "count", figures["relevant"]["median"]),
        _row("Median of three: files that become relevant", MEDIAN, "count", figures["median"]["became_relevant"]),
        _row(
            "Median of three: files that stop being relevant",
            MEDIAN,
            "count",
            figures["median"]["stopped_being_relevant"],
        ),
    ]
    for labels, shown in LABELS.items():
        scored = figures["headline"][labels]
        for tool, name in NAMES.items():
            rows += [
                _row(f"{name} under {shown} labels: {m}", UNDER, "fraction", scored[tool][m]) for m in HEADLINE_METRICS
            ]
        for tool in (GITHUB, SEARCHCODE):
            rows += [
                _row(
                    f"ours minus {NAMES[tool]} under {shown} labels: {m}",
                    UNDER,
                    "fraction",
                    scored[OURS][m] - scored[tool][m],
                )
                for m in HEADLINE_METRICS
            ]
    return rows


def _named(relevant: Mapping[str, int]) -> list[tuple[str, int]]:
    return [(name.capitalize(), count) for name, count in relevant.items()]


def summary(root: Path = Path()) -> tuple[dict[str, Any], str]:
    """The kit's table source for the headline, and the day the second and third judges graded."""
    provenance = _tracked_provenance(root)
    day = provenance.get("graded")
    if not isinstance(day, str):
        raise HeldOutError(f"{SPEC.folder}/{JUDGES}: `provenance` needs the day the judges graded")
    return {"schema": SCHEMA, "generated": day, "figures": kit_rows(build(root, provenance)), "derived": []}, day


# ---------------------------------------------------------------- the command


def _show(figures: Mapping[str, Any]) -> str:
    hs, tenth, cross = figures["haiku_vs_sonnet"], figures["opus_fixed_tenth"], figures["opus_cross_line"]

    def line(name: str, stats: Mapping[str, Any]) -> str:
        low, high = stats["interval"]["kappa_line"]
        return (
            f"{name}, {stats['pairs']} pairs: same side of the line {stats['raw_line']:.1%}, kappa on the line "
            f"{stats['kappa_line']:.3f} ({low:.3f} to {high:.3f}), same grade {stats['raw']:.1%}, "
            f"quadratic-weighted kappa {stats['qwk']:.3f}; line table {stats['line_table']}"
        )

    out = [
        line("Haiku against Sonnet", hs),
        line("Opus against Sonnet (the fixed tenth)", tenth["vs_sonnet"]),
        line("Opus against Haiku (the fixed tenth)", tenth["vs_haiku"]),
        f"Opus sided with Sonnet {cross['sided_with_sonnet']} times and with Haiku {cross['sided_with_haiku']} of the "
        f"{cross['pairs']} pairs where they differ",
        f"files called relevant: {figures['relevant']}; the median against Sonnet: {figures['median']}",
    ]
    for labels, shown in LABELS.items():
        scored = figures["headline"][labels]
        cells = ", ".join(f"{NAMES[t]} {scored[t]['recall@20']:.4f} / {scored[t]['ndcg@10']:.4f}" for t in scored)
        out.append(f"under {shown} labels (Recall@20 / nDCG@10): {cells}")
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.held_out_judges",
        description="the first held-out set's three judges: print their agreement, check or write judges.json",
    )
    parser.add_argument("action", nargs="?", choices=["show", "check", "write"], default="show")
    parser.add_argument("--root", type=Path, default=Path("."), help="the repo folder (default: the current one)")
    parser.add_argument("--provenance", type=Path, help="write: a JSON file holding the provenance block")
    args = parser.parse_args(argv)
    try:
        if args.action == "check":
            problems = check(args.root)
            if problems:
                print("\n".join(problems), file=sys.stderr)
                return 1
            print(f"{SPEC.folder}/{JUDGES} matches the three label files")
            return 0
        if args.action == "write":
            provenance = _json(args.provenance) if args.provenance else None
            print(f"wrote {write(args.root, provenance)}")
            return 0
        print(_show(build(args.root, _tracked_provenance(args.root))))
    except (HeldOutError, OSError, ValueError) as error:
        print(f"corpus: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

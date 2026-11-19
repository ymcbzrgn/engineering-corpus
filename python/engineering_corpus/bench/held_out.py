"""The held-out set's score, recomputed from tracked files alone.

The 58 held-out queries had no ranking change made from them when their answers were recorded (2026-11-12); their
misses have fed ranking work since, so a later set is the check on that work. Everything their headline rests on is
tracked, as paths and grades only (no excerpt text, no score, no line range), so anyone can recompute it:
- `eval/heldout_queries.toml` and `eval/heldout_sources.json`: the queries, their hand-proved files and where each was
  found (a public issue, a docs index, or the file layout);
- `eval/benchmark/held-out/labels.json`: `{query id: {file: grade 0-3}}`, the judge's grades; a file graded 2 or 3 is
  relevant, and so is every proof;
- `eval/benchmark/held-out/answers.json`: `{tool: {query id: [file, ...]}}`, each tool's files in rank order, each once;
- `eval/benchmark/held-out/post-pin.json`: the files GitHub code search and searchcode returned that did not exist at
  the pinned commit (they search the upstream HEAD, the labels are at the pin);
- `eval/benchmark/held-out/meta.json`: the day of the grades, the days the answers were recorded, the one query
  dropped for the 57-set, the judge.

    python -m engineering_corpus.bench.held_out          # print the tables

Scores come from the benchmark's own `bench.score`, so the numbers are the ones the benchmark prints. The main rule
counts a file absent at the pin as not relevant; the upper bound counts the tool's own post-pin files as relevant (grade
3), the most the rule can cost it. A file no judge graded counts as not relevant, and the judges graded each tool's
first ten only, so `robustness` scores every tool in the eight worlds where each subset of the three tools has all of
its unjudged top-20 files relevant: such a file also joins the relevant set of every tool that did not return it, so a
score can fall as well as rise, and the question is whether the order changes.
"""

import argparse
import hashlib
import itertools
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from engineering_corpus.bench.run import load_judged, merged_queries
from engineering_corpus.bench.score import labels, score, unjudged_share
from engineering_corpus.bench.tools import scope_of
from engineering_corpus.evaluate import SeedQuery

OURS, GITHUB, SEARCHCODE = "engineering-corpus", "github", "searchcode"
SEMANTIC, KEYWORD = "engineering-corpus-semantic", "engineering-corpus-keyword"
METRICS = ("recall@20", "ndcg@10", "mrr")
POOL_DEPTH = 10
CUTOFF = 20
UPPER_GRADE = 3
BY_SOURCE = "Main rule, by source of the question"
COUNTS = "Counts"


@dataclass(frozen=True, slots=True)
class Spec:
    """One held-out set: where its tracked inputs live, the tools it scores and what they are called."""

    folder: str
    queries: str
    sources: str
    kinds: tuple[str, ...]  # where the questions came from
    tools: tuple[str, ...]  # every arm scored; ours first
    public: tuple[str, ...]  # the tools that search the upstream HEAD
    names: Mapping[str, str]  # the names the figures are keyed by
    shown: Mapping[str, str]  # what the command prints
    own_arms: tuple[str, ...]  # our own lists, scored beside the hybrid
    dropped_key: str  # the meta field naming the queries whose proof is gone at the upstream HEAD
    tools_word: str  # "three", as the robustness heading counts tools
    worlds_word: str  # "eight", as the figures count worlds
    bases: tuple[str, ...] = ()  # how a query's proofs were made (`basis` in the sources file); empty: not recorded


# What the command prints. The names above are what the figures are keyed by, so they stay; the kit shows them as
# `credibility.display_name` does.
SET_1 = Spec(
    folder="eval/benchmark/held-out",
    queries="eval/heldout_queries.toml",
    sources="eval/heldout_sources.json",
    kinds=("issue", "docs-index", "layout"),
    tools=(OURS, GITHUB, SEARCHCODE),
    public=(GITHUB, SEARCHCODE),
    names={OURS: "ours", GITHUB: "github keywords", SEARCHCODE: "searchcode keywords"},
    shown={OURS: "ours", GITHUB: "GitHub code search keywords", SEARCHCODE: "searchcode keywords"},
    own_arms=(),
    dropped_key="dropped_for_57",
    tools_word="three",
    worlds_word="eight",
)
SET_2 = Spec(
    folder="eval/benchmark/held-out2",
    queries="eval/heldout2_queries.toml",
    sources="eval/heldout2_sources.json",
    kinds=("issue", "docs-page"),
    tools=(OURS, SEMANTIC, KEYWORD, GITHUB, SEARCHCODE),
    public=(GITHUB, SEARCHCODE),
    names={
        OURS: "ours",
        SEMANTIC: "semantic list alone",
        KEYWORD: "keyword list alone",
        GITHUB: "github keywords",
        SEARCHCODE: "searchcode keywords",
    },
    shown={
        OURS: "ours (hybrid)",
        SEMANTIC: "ours, semantic list alone",
        KEYWORD: "ours, keyword list alone",
        GITHUB: "GitHub code search keywords",
        SEARCHCODE: "searchcode keywords",
    },
    own_arms=(SEMANTIC, KEYWORD),
    dropped_key="dropped",
    tools_word="five",
    worlds_word="thirty-two",
    bases=("rule", "judgement"),
)


_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class HeldOutError(ValueError):
    """A tracked input is missing or malformed."""


@dataclass(frozen=True, slots=True)
class HeldOut:
    queries: tuple[SeedQuery, ...]  # `stratum` is where the question came from: issue, docs-index or layout
    labels: Mapping[str, Mapping[str, int]]
    answers: Mapping[str, Mapping[str, Sequence[str]]]
    post_pin: Mapping[str, Mapping[str, Sequence[str]]]
    dropped: tuple[str, ...]  # the queries whose proof is gone at the upstream HEAD, left out of the head set
    graded: str  # the day of the grades
    recorded: tuple[str, ...] = ()  # the days the answers were recorded, ISO dates in order
    judge: str = ""  # the judge, in the words the kit's caveat quotes
    spec: Spec = SET_1
    basis: Mapping[str, str] = field(default_factory=dict)  # query id -> how its proofs were made, when recorded


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise HeldOutError(f"{path}: {error}") from error


def _paths(where: str, document: Any) -> dict[str, dict[str, list[str]]]:
    if not isinstance(document, dict) or not all(
        isinstance(by_query, dict)
        and all(isinstance(files, list) and all(isinstance(f, str) for f in files) for files in by_query.values())
        for by_query in document.values()
    ):
        raise HeldOutError(f"{where}: expected {{tool: {{query id: [file, ...]}}}}, paths only")
    return document


def _read_set(
    root: Path, spec: Spec
) -> tuple[tuple[SeedQuery, ...], Path, dict[str, dict[str, list[str]]], dict[str, Any], dict[str, str]]:
    """The queries with their kinds, the set's folder, every tool's answers, the meta and how each query's proofs were
    made: what every state needs."""
    sources = _json(root / spec.sources)
    queries = tuple(
        replace(query, stratum=sources[query.id]["kind"]) for query in merged_queries([root / spec.queries])
    )
    ids = {query.id for query in queries}
    if not all(query.id in sources and sources[query.id]["kind"] in spec.kinds for query in queries):
        raise HeldOutError(f"{spec.sources}: every query needs a kind in {spec.kinds}")
    folder = root / spec.folder
    answers = _paths(f"{spec.folder}/answers.json", _json(folder / "answers.json"))
    if set(answers) != set(spec.tools) or any(set(by_query) != ids for by_query in answers.values()):
        raise HeldOutError(f"{spec.folder}/answers.json: every tool of {spec.tools} must answer every query")
    basis = {query.id: str(sources[query.id].get("basis", "")) for query in queries} if spec.bases else {}
    if bad := sorted(qid for qid, how in basis.items() if how not in spec.bases):
        raise HeldOutError(f"{spec.sources}: {bad[0]} needs a basis in {spec.bases}")
    return queries, folder, answers, _json(folder / "meta.json"), basis


def _recorded_days(spec: Spec, meta: Mapping[str, Any]) -> tuple[str, ...]:
    recorded = meta.get("recorded")
    if not (
        isinstance(recorded, list)
        and recorded
        and all(isinstance(day, str) and _DAY.fullmatch(day) for day in recorded)
    ):
        raise HeldOutError(f"{spec.folder}/meta.json: `recorded` must list the days the answers were recorded (ISO)")
    return tuple(recorded)


def recorded_only(root: Path = Path(), spec: Spec = SET_2) -> bool:
    """Whether the set's folder holds its answers and no grades yet (the state between the recording and the judge)."""
    folder = root / spec.folder
    return (folder / "answers.json").is_file() and not (folder / "labels.json").exists()


def load(root: Path = Path(), spec: Spec = SET_1) -> HeldOut:
    """The tracked inputs under `root`; a missing or malformed one, or one that names an unknown query, is refused."""
    queries, folder, answers, meta, basis = _read_set(root, spec)
    ids = {query.id for query in queries}
    try:
        judged = load_judged(folder / "labels.json")
    except (OSError, ValueError) as error:
        raise HeldOutError(f"{spec.folder}/labels.json: {error}") from error
    if unknown := sorted(set(judged) - ids):
        raise HeldOutError(f"{spec.folder}/labels.json: grades for unknown queries {unknown}")
    if any(not 0 <= grade <= 3 for grades in judged.values() for grade in grades.values()):
        raise HeldOutError(f"{spec.folder}/labels.json: a grade is outside 0 to 3")
    post_pin = _paths(f"{spec.folder}/post-pin.json", _json(folder / "post-pin.json"))
    recorded, judge = _recorded_days(spec, meta), meta.get("judge")
    if not isinstance(judge, str) or not judge.strip():
        raise HeldOutError(f"{spec.folder}/meta.json: `judge` must say who graded, in words")
    return HeldOut(
        queries=queries,
        labels=judged,
        answers=answers,
        post_pin={tool: post_pin.get(tool, {}) for tool in spec.public},
        dropped=tuple(meta[spec.dropped_key]),
        graded=str(meta["graded"]),
        recorded=recorded,
        judge=judge.strip(),
        spec=spec,
        basis=basis,
    )


@dataclass(frozen=True, slots=True)
class Recorded:
    """A set between its recording and its grades: the queries, every arm's answers, the days, and the digest of the
    answers file that freezes them."""

    queries: tuple[SeedQuery, ...]
    answers: Mapping[str, Mapping[str, Sequence[str]]]
    recorded: tuple[str, ...]
    answers_sha256: str
    spec: Spec
    basis: Mapping[str, str] = field(default_factory=dict)


def load_recorded(root: Path = Path(), spec: Spec = SET_2) -> Recorded:
    """The recorded set under `root`: no label, post-pin file or judge is read, and none is needed."""
    queries, folder, answers, meta, basis = _read_set(root, spec)
    return Recorded(
        queries=queries,
        answers=answers,
        recorded=_recorded_days(spec, meta),
        answers_sha256=hashlib.sha256((folder / "answers.json").read_bytes()).hexdigest(),
        spec=spec,
        basis=basis,
    )


def _upper(data: HeldOut, tool: str) -> dict[str, dict[str, int]]:
    """The grades with the tool's own post-pin files counted relevant; ours returns none, so its grades stand."""
    own = data.post_pin.get(tool, {})
    return {
        query.id: {**data.labels.get(query.id, {}), **dict.fromkeys(own.get(query.id, ()), UPPER_GRADE)}
        for query in data.queries
    }


def score_tool(
    data: HeldOut,
    tool: str,
    *,
    judged: Mapping[str, Mapping[str, int]] | None = None,
    only: Sequence[str] | None = None,
) -> dict[str, Any]:
    """`tool`'s scores on the queries of `only` (all by default) against `judged` (the main grades by default): the
    benchmark's three metrics and the share of its top ten and top twenty that has neither a grade nor a proof."""
    queries = [q for q in data.queries if only is None or q.id in only]
    grades = data.labels if judged is None else judged
    ranked = {q.id: list(data.answers[tool][q.id]) for q in queries}
    return {
        "queries": len(queries),
        "answered": len(ranked),
        "errors": 0,
        "metrics": score(ranked, labels(queries, grades, scope_of)),
        "unjudged_at_10": unjudged_share(ranked, queries, grades, POOL_DEPTH),
        "unjudged_at_20": unjudged_share(ranked, queries, grades, CUTOFF),
    }


def _unknown(data: HeldOut, tool: str, query: SeedQuery) -> set[str]:
    graded = data.labels.get(query.id, {})
    return {f for f in data.answers[tool][query.id][:CUTOFF] if f not in graded and f not in query.relevant}


def robustness(data: HeldOut) -> dict[str, Any]:
    """Every tool scored in each world: for a subset of the set's tools (none, one, two, ... all), every unjudged file
    in the top 20 of the tools in the subset is relevant. The empty subset is the published score. `range` is each
    tool's lowest and highest score over the worlds, `ours_leads` the number of worlds in which ours is above every
    public tool, per metric, and `ours_above` the same against each of our own lists (none for a set without them)."""
    tools = data.spec.tools
    base = labels(data.queries, data.labels, scope_of)
    worlds: dict[str, dict[str, dict[str, float]]] = {}
    for size in range(len(tools) + 1):
        for subset in itertools.combinations(tools, size):
            relevant = {
                q.id: base[q.id] | set().union(*(_unknown(data, tool, q) for tool in subset)) for q in data.queries
            }
            worlds["+".join(subset) or "none"] = {
                tool: score({q.id: list(data.answers[tool][q.id]) for q in data.queries}, relevant) for tool in tools
            }
    values = {tool: {m: [w[tool][m] for w in worlds.values()] for m in METRICS} for tool in tools}
    return {
        "worlds": worlds,
        "worlds_total": len(worlds),
        "range": {tool: {m: (min(v), max(v)) for m, v in by_metric.items()} for tool, by_metric in values.items()},
        "ours_leads": {
            m: sum(all(w[OURS][m] > w[t][m] for t in data.spec.public) for w in worlds.values()) for m in METRICS
        },
        "ours_above": {
            arm: {m: sum(w[OURS][m] > w[arm][m] for w in worlds.values()) for m in METRICS}
            for arm in data.spec.own_arms
        },
    }


def _slug(name: str) -> str:
    """The key the kit and the page read a figure by: lower case, every run of other characters one `-`."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _row(name: str, group: str, unit: str, value: float) -> dict[str, Any]:
    return {"key": _slug(name), "expression": name, "group": group, "unit": unit, "value": float(value)}


def _basis_rows(data: HeldOut | Recorded) -> list[dict[str, Any]]:
    """How the set was made, not how it scored: the queries whose proofs a fixed rule set and the ones set by judgement.
    Only a set that records the basis has these rows, so the first set's figures stay as they were."""
    return [
        _row(f"queries by {how}", COUNTS, "count", sum(value == how for value in data.basis.values()))
        for how in data.spec.bases
    ]


def figures(data: HeldOut) -> list[dict[str, Any]]:
    """The rows the kit's headline for the set publishes (key, expression, group, unit, exact value), in page order."""
    spec = data.spec
    rows: list[dict[str, Any]] = []
    head = [q.id for q in data.queries if q.id not in data.dropped]
    total = len(data.queries)
    main_group = f"Main rule, all {total} queries (files absent at the pin count as not relevant)"
    head_group = f"Main rule, the {len(head)} queries whose proofs are all at the upstream HEAD"
    upper = f"Upper bound, all {total} queries (every post-pin file in the first 20 counted relevant)"
    upper_head = f"Upper bound, the {len(head)} queries (every post-pin file in the first 20 counted relevant)"
    recording = f"Recording: what each tool returned for the {total} queries"
    worlds_group = (
        f"Robustness: each combination of the {spec.tools_word} tools whose unjudged top-20 files are all relevant"
    )
    for tool in spec.tools:
        label = spec.names[tool]
        main = score_tool(data, tool)
        rows += [_row(f"{label}: {m}", main_group, "fraction", main["metrics"][m]) for m in METRICS]
        rows.append(_row(f"{label}: unjudged@10", main_group, "percent", main["unjudged_at_10"]))
        rows.append(_row(f"{label}: unjudged@20", main_group, "percent", main["unjudged_at_20"]))
        rows.append(_row(f"{label}: queries answered", recording, "count", main["answered"]))
        rows.append(_row(f"{label}: errors", recording, "count", main["errors"]))
        at_head = score_tool(data, tool, only=head)["metrics"]
        rows += [_row(f"{label}, proofs at head: {m}", head_group, "fraction", at_head[m]) for m in METRICS]
        if tool in spec.public:
            bound = _upper(data, tool)
            for suffix, group, only in (("", upper, None), (", proofs at head", upper_head, head)):
                metrics = score_tool(data, tool, judged=bound, only=only)["metrics"]
                rows += [
                    _row(f"{label}{suffix}, post-pin upper bound: {m}", group, "fraction", metrics[m]) for m in METRICS
                ]
        for kind in spec.kinds:
            by = score_tool(data, tool, only=[q.id for q in data.queries if q.stratum == kind])["metrics"]
            rows += [_row(f"{label}, {kind} queries: {m}", BY_SOURCE, "fraction", by[m]) for m in METRICS]
    rows.append(_row("queries total", COUNTS, "count", total))
    rows.append(_row("queries with proof at head", COUNTS, "count", len(head)))
    rows += [_row(f"queries: {k}", COUNTS, "count", sum(q.stratum == k for q in data.queries)) for k in spec.kinds]
    rows += _basis_rows(data)
    post = {
        tool: sum(
            f in set(data.post_pin[tool].get(q, ()))
            for q, files in data.answers[tool].items()
            for f in files[:POOL_DEPTH]
        )
        for tool in spec.public
    }
    rows += [_row(f"{spec.names[tool]}: post-pin files", COUNTS, "count", post[tool]) for tool in spec.public]
    rows.append(_row("post-pin files", COUNTS, "count", sum(post.values())))
    result = robustness(data)
    rows.append(_row("worlds", worlds_group, "count", result["worlds_total"]))
    rows += [_row(f"ours leads in worlds: {m}", worlds_group, "count", result["ours_leads"][m]) for m in METRICS]
    for arm in spec.own_arms:
        rows += [
            _row(f"ours above {spec.names[arm]} in worlds: {m}", worlds_group, "count", result["ours_above"][arm][m])
            for m in METRICS
        ]
    for tool in spec.tools:
        for m in METRICS:
            low, high = result["range"][tool][m]
            rows.append(
                _row(f"{spec.names[tool]}: {m}, lowest of the {spec.worlds_word} worlds", worlds_group, "fraction", low)
            )
            rows.append(
                _row(
                    f"{spec.names[tool]}: {m}, highest of the {spec.worlds_word} worlds", worlds_group, "fraction", high
                )
            )
    return rows


def recorded_figures(data: Recorded) -> list[dict[str, Any]]:
    """The counts a recorded set can publish with no judge: what each arm returned for each query. Their keys and groups
    are the graded form's, so a page that reads them keeps reading them when the grades arrive."""
    spec, total = data.spec, len(data.queries)
    recording = f"Recording: what each tool returned for the {total} queries"
    rows: list[dict[str, Any]] = []
    for tool in spec.tools:
        label, by_query = spec.names[tool], data.answers[tool]
        rows.append(
            _row(f"{label}: queries answered", recording, "count", sum(bool(by_query[q.id]) for q in data.queries))
        )
        for depth, word in ((POOL_DEPTH, "ten"), (CUTOFF, "twenty")):
            rows.append(
                _row(
                    f"{label}: files in the first {word}",
                    recording,
                    "count",
                    sum(min(len(by_query[q.id]), depth) for q in data.queries),
                )
            )
    rows.append(_row("queries total", COUNTS, "count", total))
    rows += [_row(f"queries: {k}", COUNTS, "count", sum(q.stratum == k for q in data.queries)) for k in spec.kinds]
    rows += _basis_rows(data)
    return rows


def summary(root: Path = Path(), spec: Spec = SET_1) -> tuple[dict[str, Any], str]:
    """The kit's table source for the set's headline, and the day the labels were made."""
    data = load(root, spec)
    return {"schema": 1, "generated": data.graded, "figures": figures(data), "derived": []}, data.graded


def summary_recorded(root: Path = Path(), spec: Spec = SET_2) -> tuple[dict[str, Any], str]:
    """The kit's table source for a recorded set, and the day its answers were all recorded."""
    data = load_recorded(root, spec)
    day = max(data.recorded)
    return {"schema": 1, "generated": day, "figures": recorded_figures(data), "derived": []}, day


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="print the held-out set's scores from its tracked inputs")
    parser.add_argument("--set", type=int, choices=(1, 2), default=1, help="the first (default) or the second set")
    spec = SET_2 if parser.parse_args(argv).set == 2 else SET_1
    if recorded_only(spec=spec):
        recorded = load_recorded(spec=spec)
        print(f"{len(recorded.queries)} queries recorded {' and '.join(recorded.recorded)}, not graded")
        print(f"answers sha256 {recorded.answers_sha256}")
        for row in recorded_figures(recorded):
            if row["unit"] == "count" and row["group"].startswith("Recording"):
                print(f"{row['expression']:58s} {row['value']:.0f}")
        return 0
    data = load(spec=spec)
    print(
        f"{len(data.queries)} queries, {sum(len(g) for g in data.labels.values())} graded files, graded {data.graded}"
    )
    for tool in spec.tools:
        row = score_tool(data, tool)
        m = row["metrics"]
        print(
            f"{spec.shown[tool]:28s} recall@20 {m['recall@20']:.3f}  ndcg@10 {m['ndcg@10']:.3f}  mrr {m['mrr']:.3f}  "
            f"unjudged@10 {row['unjudged_at_10']:.1%}  unjudged@20 {row['unjudged_at_20']:.1%}"
        )
    result = robustness(data)
    print(f"ours above every public tool, of {result['worlds_total']} worlds: {result['ours_leads']}")
    for arm, counts in result["ours_above"].items():
        print(f"ours above {spec.shown[arm]}, of {result['worlds_total']} worlds: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

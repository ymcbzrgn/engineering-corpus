"""The credibility kit: every headline number the launch quotes, in one file.

`data/bench/credibility.json` holds each headline with its status (final, interim, pending or unpublished), its caveat,
its date and, for every number, the file it was read from, the address inside that file, the file's digest and the
file's date. `data/bench/credibility.md` is the same file as text for a person. Nothing in either is typed by hand: a
number is a pointer into a report, a derived number names the numbers it is computed from, and `--check` re-reads every
source and reports each number that no longer matches it, so the kit cannot drift from the reports. Generators and pages
read this file instead of copying figures out of reports.

    python -m engineering_corpus.bench.credibility            # refresh the sources, write the kit and the README blocks
    python -m engineering_corpus.bench.credibility --check    # re-read the tracked sources; exit 1 on any drift
    ... --check --against-origins                             # also compare the copies with the reports

The kit is published as tracked files (`eval/benchmark/credibility.json` and `.md`) and reads tracked copies of its
source reports (`eval/benchmark/sources/`, with a manifest of origin, date and digest), so `--check` and the test that
runs it work in a fresh checkout, where the git-ignored reports are not.

A pointer is `/key/key[field=value]/0`: keys walk objects, `[field=value]` picks the one list element whose field has
that value (zero or two matches is an error), and a number picks a list index.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STATUSES = ("final", "interim", "pending", "unpublished")
SCHEMA = 1
_SEGMENT = re.compile(r"(?P<name>[^\[\]]*)(?P<filters>(?:\[[^\[\]=]+=[^\[\]]*\])*)")
_FILTER = re.compile(r"\[([^\[\]=]+)=([^\[\]]*)\]")
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}")
_BLOCK = re.compile(
    r"<!-- credibility:begin (?P<id>[\w-]+) -->\n?(?P<body>.*?)\n?<!-- credibility:end (?P=id) -->", re.DOTALL
)
SOURCE_DIR = "eval/benchmark/sources"
KIT = "eval/benchmark/credibility.json"
KIT_MARKDOWN = "eval/benchmark/credibility.md"
README = "eval/benchmark/README.md"
SITE_NAME = "credibility-site.json"
SITE_SCHEMA = 1
# What the site may show. A `final` headline goes whole. An `interim` one goes only where the site already shows a
# number, and only those numbers; adding one here is a decision, not a convenience. Pending and unpublished headlines
# never go. The token numbers of the compact-results build are not on the site, so they are not listed.
SITE_STATUSES = ("final",)
SITE_INTERIM: dict[str, tuple[str, ...]] = {
    "tokens-per-relevant-hit": (
        "published: ours",
        "published: github keywords",
        "published: searchcode keywords",
    ),
}
INTERIM_LABEL = "Interim"
# The README shows the headlines in the order the launch set: the held-out number, then the tuned one, then the
# agent-level result, then track B.
README_BLOCKS = ("held-out", "track-a-tuned", "agent-level", "track-b")
# A README block that lists only some rows of its headline (each by the slug of its name); the kit holds them all.
README_ROWS: dict[str, tuple[str, ...]] = {
    "held-out": (
        *(
            f"{tool}-{what}"
            for tool in ("ours", "github-keywords", "searchcode-keywords")
            for what in ("recall-20", "ndcg-10", "mrr", "unjudged-10", "unjudged-20", "queries-answered")
        ),
        "queries-total",
        "queries-with-proof-at-head",
        "post-pin-files",
    ),
    "agent-level": (
        "cases",
        "agents",
        "runs",
        "both-arms-cost-usd",
        *(
            f"{arm}-{what}"
            for arm in ("with", "without")
            for what in ("graders-passed", "graders-total", "sources-cited", "sources-verified")
        ),
        *(f"{arm}-{what}" for arm in ("with", "without") for what in ("cost-usd", "turns", "seconds")),
        # Only an arm that verified a source has a cost per verified source: the pack's arm, in the pilot.
        "with-cost-per-verified-source",
    ),
}


class CredibilityError(ValueError):
    """A source that cannot be read, a pointer that does not resolve or a unit that has no format."""


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """One number: its file (`path`, relative to the engine folder), its address in it (`pointer`) and its unit."""

    name: str
    path: str
    pointer: str
    unit: str


@dataclass(frozen=True, slots=True)
class DerivedSpec:
    """A number computed from two of the headline's numbers: `relative_change` is new / base - 1, `ratio` new / base
    (shown as 2.9x), `per_unit` new / base shown in dollars (a cost over a count), `share` new / base shown as a
    fraction (a part over its whole)."""

    name: str
    formula: str
    base: str
    new: str


@dataclass(frozen=True, slots=True)
class TableSpec:
    """A source that lists its own numbers: `figures` (each with a `key`, its `expression` as the name, a `group`, a
    `unit` and a `value`) and `derived` (a `formula` over two figures named by their expressions). Each becomes a
    number of the headline, so a long list of figures does not have to be spelled out here."""

    path: str


@dataclass(frozen=True, slots=True)
class HeadlineSpec:
    id: str
    title: str
    status: str
    caveat: str
    metrics: tuple[MetricSpec, ...] = ()
    derived: tuple[DerivedSpec, ...] = ()
    # What a pending headline waits for; the one thing it needs before it has a number.
    waiting_on: str = ""
    # The language model behind an agent-level headline; empty for a number no model produced.
    model: str = ""
    tables: tuple[TableSpec, ...] = ()
    # The days the answers were recorded and graded, ISO dates, for a page heading that says so from the file; empty
    # when the headline has no such pair.
    recorded_on: str = ""
    graded_on: str = ""
    # A tracked JSON file, relative to the root, whose `note` is added to the caveat (after one space) when it is not
    # empty: the one sentence a recording adds about itself (the build it ran on), written with the data so that it
    # can change after the code is tagged. `{"schema": 1, "note": ""}` adds nothing.
    caveat_note: str = ""


_FORMULAS: dict[str, tuple[Callable[[float, float], float], str]] = {
    "relative_change": (lambda base, new: new / base - 1, "fraction_change"),
    "ratio": (lambda base, new: new / base, "ratio"),
    "per_unit": (lambda base, new: new / base, "usd"),
    "share": (lambda base, new: new / base, "fraction"),
    "difference": (lambda base, new: new - base, "fraction"),
    "abs_difference": (lambda base, new: abs(new - base), "fraction"),
    "reduction": (lambda base, new: 1 - new / base, "percent"),
    "share_percent": (lambda base, new: new / base, "percent"),
}


def format_value(value: float, unit: str) -> str:
    """The number as the launch shows it; one rule per unit, so no page rounds it a different way."""
    match unit:
        case "fraction":
            return f"{value:.3f}"
        case "decimal1":
            return f"{value:.1f}"
        case "decimal2":
            return f"{value:.2f}"
        case "signed2":
            return f"{value:+.2f}"
        case "percent0":
            return f"{value * 100:.0f}%"
        case "percent":
            return f"{value * 100:.1f}%"
        case "fraction_change":
            return f"{value * 100:+.1f}%"
        case "delta":
            return f"{value:+.3f}"
        case "ratio":
            return f"{value:.1f}x"
        case "tokens" | "count" | "turns":
            return f"{value:,.0f}"
        case "usd":
            return f"${value:,.2f}"
        case "seconds":
            return f"{value:,.0f} s"
        case "ms":
            return f"{value:,.0f} ms"
        case "minutes":
            return f"{value:,.0f} min"
        case "hours":
            return f"{value:,.1f} h"
        case _:
            raise CredibilityError(f"unit {unit!r} has no format")


def resolve(document: Any, pointer: str) -> Any:
    """The value at `pointer` in a parsed JSON document, or a CredibilityError saying where the walk stopped."""
    if not pointer.startswith("/"):
        raise CredibilityError(f"pointer {pointer!r} must start with /")
    node = document
    for raw in pointer[1:].split("/"):
        segment = _SEGMENT.fullmatch(raw)
        if segment is None:
            raise CredibilityError(f"pointer {pointer!r}: {raw!r} is not well formed")
        name = segment["name"]
        if name:
            if isinstance(node, Mapping) and name in node:
                node = node[name]
            elif isinstance(node, list) and name.isdigit() and int(name) < len(node):
                node = node[int(name)]
            else:
                raise CredibilityError(f"pointer {pointer!r}: nothing at {name!r}")
        filters = _FILTER.findall(segment["filters"])
        if filters:
            if not isinstance(node, list):
                raise CredibilityError(f"pointer {pointer!r}: {raw!r} filters something that is not a list")
            found = [
                item
                for item in node
                if isinstance(item, Mapping) and all(str(item.get(field)) == wanted for field, wanted in filters)
            ]
            if len(found) != 1:
                raise CredibilityError(f"pointer {pointer!r}: {raw!r} matches {len(found)} items, not one")
            node = found[0]
    return node


def _read(root: Path, path: str) -> tuple[bytes, Any]:
    file = root / path
    try:
        data = file.read_bytes()
    except OSError as exc:
        raise CredibilityError(f"{path}: not found ({exc.strerror})") from exc
    try:
        return data, json.loads(data)
    except ValueError as exc:
        raise CredibilityError(f"{path}: not JSON ({exc})") from exc


def _date(root: Path, path: str, document: Any) -> str:
    """The day a source was made: its own `generated` stamp when it has one, else its modification time (UTC)."""
    if isinstance(document, Mapping):
        for key in ("generated", "startedAt"):
            stamp = _STAMP.match(document[key]) if isinstance(document.get(key), str) else None
            if stamp:
                return stamp[0]
    return datetime.fromtimestamp((root / path).stat().st_mtime, UTC).strftime("%Y-%m-%d")


def _with_note(spec: HeadlineSpec, root: Path) -> str:
    """The spec's caveat, then the sentence of its note file when it has one (`HeadlineSpec.caveat_note`)."""
    if not spec.caveat_note:
        return spec.caveat
    _, document = _read(root, spec.caveat_note)
    if not isinstance(document, Mapping) or document.get("schema") != 1:
        raise CredibilityError(f"{spec.caveat_note}: schema must be 1")
    note = document.get("note")
    if not isinstance(note, str):
        raise CredibilityError(f"{spec.caveat_note}: note must be a string")
    if not note:
        return spec.caveat
    if note != note.strip():
        raise CredibilityError(f"{spec.caveat_note}: note must not start or end with a space")
    if not note.endswith("."):
        raise CredibilityError(f"{spec.caveat_note}: note must end with a full stop")
    return f"{spec.caveat} {note}"


def build(specs: Sequence[HeadlineSpec], root: Path, dates: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The kit: every spec's numbers read from their files. A source that is missing or has no such number stops it.
    `dates` gives a source's day by its path (the tracked copies' manifest), so a checkout cannot change it."""
    cache: dict[str, tuple[bytes, Any]] = {}
    headlines: list[dict[str, Any]] = []
    for spec in specs:
        metrics: list[dict[str, Any]] = []
        for metric in spec.metrics:
            if metric.path not in cache:
                cache[metric.path] = _read(root, metric.path)
            data, document = cache[metric.path]
            value = resolve(document, metric.pointer)
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise CredibilityError(f"{metric.path}: pointer {metric.pointer!r} is {value!r}, not a number")
            metrics.append(
                {
                    "name": metric.name,
                    "value": value,
                    "shown": format_value(value, metric.unit),
                    "unit": metric.unit,
                    "source": {
                        "path": metric.path,
                        "pointer": metric.pointer,
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "date": (dates or {}).get(metric.path) or _date(root, metric.path, document),
                    },
                }
            )
        table_derived: list[dict[str, Any]] = []
        for table in spec.tables:
            if table.path not in cache:
                cache[table.path] = _read(root, table.path)
            data, document = cache[table.path]
            more, rows = _table(
                spec.id, table, data, document, (dates or {}).get(table.path) or _date(root, table.path, document)
            )
            metrics += more
            table_derived += rows
        by_name = {m["name"]: m["value"] for m in metrics}
        derived = [_derive(spec.id, item, by_name) for item in spec.derived]
        for row in table_derived:
            item = _derive(spec.id, DerivedSpec(row["expression"], row["formula"], row["base"], row["new"]), by_name)
            derived.append({**item, "group": row["group"]})
        _show_names(metrics, derived)
        headline: dict[str, Any] = {
            "id": spec.id,
            "title": spec.title,
            "status": spec.status,
            "caveat": _with_note(spec, root),
            "model": spec.model or None,
            "date": max((m["source"]["date"] for m in metrics), default=""),
            "metrics": metrics,
            "derived": derived,
        }
        if spec.waiting_on:
            headline["waiting_on"] = spec.waiting_on
        if spec.recorded_on:
            headline["recordedOn"] = spec.recorded_on
        if spec.graded_on:
            headline["gradedOn"] = spec.graded_on
        headlines.append(headline)
    return {"schema": SCHEMA, "statuses": list(STATUSES), "headlines": headlines}


def _table(
    headline: str, table: TableSpec, data: bytes, document: Any, day: str
) -> tuple[list[dict[str, Any]], list[Mapping[str, Any]]]:
    """The numbers of a table source as the kit holds them, each pointing at its own row by key so that `check` re-reads
    it; the derived rows come back to be computed once every figure is known."""
    figures, derived = resolve(document, "/figures"), resolve(document, "/derived")
    if not isinstance(figures, list) or not isinstance(derived, list):
        raise CredibilityError(f"{table.path}: figures and derived must be lists")
    digest = hashlib.sha256(data).hexdigest()
    seen: set[str] = set()
    metrics: list[dict[str, Any]] = []
    for row in figures:
        label = row.get("key", "?") if isinstance(row, Mapping) else "?"
        if not isinstance(row, Mapping) or not {"key", "expression", "group", "unit", "value"} <= set(row):
            missing = sorted(
                {"key", "expression", "group", "unit", "value"} - set(row if isinstance(row, Mapping) else ())
            )
            raise CredibilityError(f"{table.path}: figure {label!r} lacks {', '.join(missing) or 'its fields'}")
        if row["key"] != _slug(row["expression"]):
            raise CredibilityError(f"{table.path}: key {row['key']!r} is not the slug of {row['expression']!r}")
        if row["key"] in seen:
            raise CredibilityError(f"{table.path}: figure {row['key']!r} appears twice")
        seen.add(row["key"])
        value = row["value"]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise CredibilityError(f"{table.path}: figure {row['key']!r} is {value!r}, not a number")
        if not str(row["group"]).strip():
            raise CredibilityError(f"{table.path}: figure {row['key']!r} has an empty group")
        metrics.append(
            {
                "name": row["expression"],
                "value": value,
                "shown": format_value(value, row["unit"]),
                "unit": row["unit"],
                "group": row["group"],
                "source": {
                    "path": table.path,
                    "pointer": f"/figures[key={row['key']}]/value",
                    "sha256": digest,
                    "date": day,
                },
            }
        )
    for row in derived:
        if not isinstance(row, Mapping) or not {"expression", "group", "formula", "base", "new"} <= set(row):
            raise CredibilityError(f"{table.path}: a derived row lacks expression, group, formula, base or new")
    return metrics, derived


def _derive(headline: str, item: DerivedSpec, values: Mapping[str, float]) -> dict[str, Any]:
    if item.formula not in _FORMULAS:
        raise CredibilityError(f"{headline}: {item.name}: unknown formula {item.formula!r}")
    missing = [name for name in (item.base, item.new) if name not in values]
    if missing:
        raise CredibilityError(f"{headline}: {item.name}: no number named {missing[0]!r} to compute it from")
    compute, unit = _FORMULAS[item.formula]
    value = compute(values[item.base], values[item.new])
    return {
        "name": item.name,
        "value": value,
        "shown": format_value(value, unit),
        "unit": unit,
        "formula": item.formula,
        "inputs": [item.base, item.new],
    }


def check(document: Mapping[str, Any], root: Path) -> list[str]:
    """Every way the kit no longer holds: a source gone or changed, a number that is not what its source says, a derived
    number that is not what its inputs give, a status outside the four, a caveat missing, a headline with nothing to
    show and nothing it waits for. An empty list is a kit whose every number traces to a file."""
    problems: list[str] = []
    files: dict[str, tuple[bytes, Any] | None] = {}
    for headline in document.get("headlines", []):
        hid = headline.get("id", "?")
        if headline.get("status") not in STATUSES:
            problems.append(f"{hid}: status {headline.get('status')!r} is not one of {', '.join(STATUSES)}")
        if not str(headline.get("caveat", "")).strip():
            problems.append(f"{hid}: caveat is empty")
        metrics = headline.get("metrics", [])
        if headline.get("status") == "pending" and not str(headline.get("waiting_on", "")).strip():
            problems.append(f"{hid}: a pending headline needs waiting_on")
        if not metrics and not str(headline.get("waiting_on", "")).strip():
            problems.append(f"{hid}: no number and nothing it waits for")
        for metric in metrics:
            source = metric["source"]
            path = source["path"]
            if path not in files:
                try:
                    files[path] = _read(root, path)
                except CredibilityError as exc:
                    files[path] = None
                    problems.append(str(exc))
            loaded = files[path]
            if loaded is None:
                continue
            data, parsed = loaded
            if hashlib.sha256(data).hexdigest() != source["sha256"] and f"{path}: changed" not in "".join(problems):
                problems.append(f"{path}: changed since it was read (the digest differs)")
            try:
                actual = resolve(parsed, source["pointer"])
            except CredibilityError as exc:
                problems.append(f"{hid}: {metric['name']}: {exc}")
                continue
            if actual != metric["value"]:
                problems.append(
                    f"{hid}: {metric['name']}: the document says {metric['value']!r}, "
                    f"{path} at {source['pointer']} says {actual!r}"
                )
            if metric["shown"] != format_value(metric["value"], metric["unit"]):
                problems.append(
                    f"{hid}: {metric['name']}: shown {metric['shown']!r} is not its value as {metric['unit']}"
                )
        values = {m["name"]: m["value"] for m in metrics}
        for item in headline.get("derived", []):
            try:
                again = _derive(hid, DerivedSpec(item["name"], item["formula"], *item["inputs"]), values)
            except CredibilityError as exc:
                problems.append(str(exc))
                continue
            if abs(again["value"] - item["value"]) > 1e-9 or again["shown"] != item["shown"]:
                problems.append(
                    f"{hid}: {item['name']}: {item['formula']} of {item['inputs']} is {again['value']!r}, "
                    f"the document says {item['value']!r}"
                )
    return problems


def _headline_lines(headline: Mapping[str, Any], level: str) -> list[str]:
    lines = [f"{level} {headline['title']} ({headline['status']})", ""]
    if headline["date"]:
        lines += [f"As of {headline['date']}.", ""]
    lines += [f"Caveat: {headline['caveat']}", ""]
    if headline.get("waiting_on"):
        lines += [f"waiting on: {headline['waiting_on']}", ""]
    if headline["metrics"] or headline["derived"]:
        lines += ["| number | value | source |", "|---|---|---|"]
        for metric in headline["metrics"]:
            source = metric["source"]
            where = f"`{source['path']}` `{source['pointer']}` ({source['date']})"
            lines.append(f"| {metric['name']} | {metric['shown']} | {where} |")
        for item in headline["derived"]:
            lines.append(f"| {item['name']} | {item['shown']} | {item['formula']} of {', '.join(item['inputs'])} |")
    return lines


def render_markdown(document: Mapping[str, Any]) -> str:
    """The kit as text; every figure is the JSON's `shown`, so the two views cannot disagree."""
    lines = [
        "# Credibility kit",
        "",
        "Every number below is read from the file named beside it (`python -m engineering_corpus.bench.credibility "
        "--check` re-reads them). Status: final (measured, labels final), interim (measured, to be re-measured at the "
        "freeze), unpublished (measured, not for the page yet) or pending (not measured).",
    ]
    for headline in document["headlines"]:
        lines += ["", *_headline_lines(headline, "##")]
    return "\n".join(lines).rstrip("\n") + "\n"


def readme_blocks(
    document: Mapping[str, Any],
    ids: Sequence[str] | None = None,
    rows: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, str]:
    """The README's generated blocks: each named headline as text, under a `###` heading. `rows` names, for a block, the
    only rows it lists (each by the slug of its name); the kit holds them all."""
    by_id = {headline["id"]: headline for headline in document["headlines"]}
    blocks: dict[str, str] = {}
    for block in README_BLOCKS if ids is None else ids:
        if block not in by_id:
            raise CredibilityError(f"README block {block!r} names no headline of the kit")
        headline = by_id[block]
        if wanted := (rows or {}).get(block):
            headline = {
                **headline,
                "metrics": [m for m in headline["metrics"] if (m.get("key") or _slug(m["name"])) in wanted],
            }
            missing = set(wanted) - {(m.get("key") or _slug(m["name"])) for m in headline["metrics"]}
            if missing:
                raise CredibilityError(f"README block {block!r} lists rows the kit does not have: {sorted(missing)}")
        lines = _headline_lines(headline, "###")
        if wanted:
            lines += ["", f"The other figures of this headline, with their sources, are in `{KIT_MARKDOWN}`."]
        blocks[block] = "\n".join(lines).rstrip("\n")
    return blocks


def apply_blocks(text: str, blocks: Mapping[str, str]) -> str:
    """`text` with each block's content replaced between its `<!-- credibility:begin ID -->` and `end` markers; a block
    whose markers are not there exactly once is an error, so a README never silently misses a number."""
    for block, content in blocks.items():
        begin, end = f"<!-- credibility:begin {block} -->", f"<!-- credibility:end {block} -->"
        if text.count(begin) != 1 or text.count(end) != 1 or text.index(begin) > text.index(end):
            raise CredibilityError(f"README marker pair for {block!r} must appear exactly once, begin before end")
        head, rest = text.split(begin, 1)
        text = f"{head}{begin}\n{content}\n{end}{rest.split(end, 1)[1]}"
    return text


@dataclass(frozen=True, slots=True)
class Source:
    """A report the kit reads, kept as a tracked copy: `origin` is where the report lives on the machine that measured
    it, `build` (when given) makes the tracked file from several files instead and returns it with its day."""

    name: str
    origin: str
    build: Callable[[Path], tuple[Any, str]] | None = None


def _pilot_summary(root: Path) -> tuple[Any, str]:
    """The agent pilot as a small file with no machine detail: the harness's own result holds local paths."""
    from engineering_corpus.bench.agent_eval import session_stats  # not at import: it pulls in the server

    _, result = _read(root, "data/agent-arms/pilot-1-out/result.json")
    _, scored = _read(root, "data/agent-arms/pilot-1-out/agent-eval.json")
    case = next(case for case in result["cases"] if case["name"] == "labelled-explorer-mcp")
    stopped_file = root / "data/agent-arms/pilot-2-kept/subagent.jsonl"
    if not stopped_file.is_file():
        raise CredibilityError(f"{stopped_file.relative_to(root)}: not found")
    stopped = session_stats(stopped_file, sidechain=True)
    fields = ("score", "turns", "costUsd", "durationSeconds")
    document = {
        "case": case["name"],
        "harness": f"claude plugin eval {result['claudeVersion']}",
        "runs_per_arm": 1,
        "with": {key: case["arms"]["with"][0][key] for key in fields},
        "without": {key: case["arms"]["without"][0][key] for key in fields},
        "findings_cited_with": scored["problems"]["cmp-mcp"]["findings"],
        "stopped_subagent": {
            key: stopped[key] for key in ("model_calls", "output_tokens", "thinking_tokens", "seconds")
        },
    }
    return document, _date(root, "data/agent-arms/pilot-1-out/result.json", result)


def _brief_summary(root: Path) -> tuple[Any, str]:
    """One real brief of the prior-art researcher as a small file with no machine detail: the harness's result and its
    trace hold local paths and ids. The cost in the trace must equal the cost the harness reported."""
    from engineering_corpus.bench.ab_design import trace_summary  # not at import: it pulls in the server

    folder = "data/agent-arms/brief-run"
    _, aggregate = _read(root, f"{folder}/aggregate-result.json")
    trace = root / folder / "trace.jsonl"
    if not trace.is_file():
        raise CredibilityError(f"{folder}/trace.jsonl: not found")
    case = aggregate["cases"][0]
    run = case["arms"]["with"][0]
    summary = trace_summary(trace)
    if abs(summary["costUsd"] - run["costUsd"]) > 1e-9:
        raise CredibilityError(f"{folder}: the trace's cost {summary['costUsd']} is not the harness's {run['costUsd']}")
    document = {
        "case": case["name"],
        "harness": f"claude plugin eval {aggregate['claudeVersion']}",
        "runs": 1,
        "durationSeconds": run["durationSeconds"],
        **summary,
    }
    return document, _date(root, f"{folder}/aggregate-result.json", aggregate)


TURKISH_REPORTS = "data/bench/reports"
# The two arms of the Turkish headline: the nine queries as written, and the same nine translated into English.
TURKISH_ARMS = (("as_written", "tr"), ("translated", "en"))


def _turkish_run(root: Path, origin: str) -> tuple[dict[str, Any], str]:
    """The one entry of ours in a `corpus bench` report of the Turkish queries, and the day the report was made."""
    _, report = _read(root, origin)
    entries = [tool for tool in report.get("tools", ()) if tool.get("tool") == "engineering-corpus"]
    if len(entries) != 1:
        raise CredibilityError(f"{origin}: expected one entry for engineering-corpus, found {len(entries)}")
    entry = entries[0]
    missing = {"queries", "answered", "errors", "metrics", "unjudged_at_10"} - set(entry)
    if missing:
        raise CredibilityError(f"{origin}: the entry of engineering-corpus has no {', '.join(sorted(missing))}")
    if entry["errors"]:
        raise CredibilityError(f"{origin}: {entry['errors']} errors; a run with errors is not a measurement")
    if entry["answered"] != entry["queries"]:
        raise CredibilityError(f"{origin}: {entry['answered']} answered of {entry['queries']} queries")
    return entry, _date(root, origin, report)


def _turkish_summary(root: Path) -> tuple[Any, str]:
    """The nine Turkish queries of track A asked as written and as their English translations, as a small file of
    figures. Each arm has two reports of the same stored answers: the judged run (scored with the labels' grades) and
    the replay of the answers without grades (`corpus bench` with no `--judged`), which counts only the proof files.
    The replay's ungraded share and its tokens per relevant hit say nothing (every file but a proof file is ungraded
    there), so they are not read; the judged run's ungraded share is. The day is the later of the two judged runs."""
    document: dict[str, Any] = {}
    queries: set[int] = set()
    days: list[str] = []
    for arm, tag in TURKISH_ARMS:
        judged_origin = f"{TURKISH_REPORTS}/o33c-{tag}.json"
        proof_origin = f"{TURKISH_REPORTS}/o33c-{tag}-proof.json"
        judged, day = _turkish_run(root, judged_origin)
        proof, _ = _turkish_run(root, proof_origin)
        if judged["unjudged_at_10"] > proof["unjudged_at_10"] + 1e-9:
            raise CredibilityError(
                f"{judged_origin} and {proof_origin} look swapped: the replay without grades must have the larger "
                "ungraded share"
            )
        queries |= {judged["queries"], proof["queries"]}
        days.append(day)
        document[arm] = {
            "proof": {metric: proof["metrics"][metric] for metric in BOUND_METRICS},
            "judged": {
                **{metric: judged["metrics"][metric] for metric in BOUND_METRICS},
                "unjudged_at_10": judged["unjudged_at_10"],
            },
        }
    if len(queries) != 1:
        raise CredibilityError("the four reports of the Turkish queries do not have the same number of queries")
    return {"queries": queries.pop(), **document}, max(days)


_RUN_EDGE = re.compile(
    r"^(?P<at>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (?P<edge>start|end) \d+-(?P<label>[^\s:]+)(?P<rest>.*)$"
)
_RUN_SUMMARY = re.compile(
    r"^\S+ \S+\s+(?P<repo>github\.com/\S+) @ (?P<commit>\w+): (?P<files>\d+) files, (?P<chunks>\d+) chunks, "
    r"(?P<skipped>\d+) skipped"
)
_RUN_EXIT = re.compile(r"exit: (?P<code>\d+) \(.*peak sampled footprint (?P<mb>\d+)MB\)")
FIRST_RUN_REPOS = ("itsdangerous", "markitdown", "fmt", "moneyprinterturbo", "rtk")


def _held_out_summary(root: Path) -> tuple[Any, str]:
    """The held-out headline's figures, recomputed from the tracked inputs (`bench/held_out.py`), and the day graded."""
    from engineering_corpus.bench.held_out import summary

    return summary(root)


def _held_out_judges_summary(root: Path) -> tuple[Any, str]:
    """The first held-out set's three judges: how they agree and the headline under each one's labels, recomputed from
    the tracked label files (`bench/held_out_judges.py`), and the day the second and third judges graded."""
    from engineering_corpus.bench.held_out_judges import summary

    return summary(root)


def _model_ranking_summary(root: Path) -> tuple[Any, str]:
    """The smaller and the larger models' scores beside the engine's model's, from the bake-off's judged reports."""
    from engineering_corpus.bench.model_choice import ranking_summary

    return ranking_summary(root)


def _model_gemma_summary(root: Path) -> tuple[Any, str]:
    """EmbeddingGemma 2's scores beside the engine's model's, from the score table of the run on the judged labels."""
    from engineering_corpus.bench.model_choice import gemma_summary

    return gemma_summary(root)


def _model_nightjar_summary(root: Path) -> tuple[Any, str]:
    """NightJar-CodeSearch's scores beside the engine's model's, from the bake-off notes' table."""
    from engineering_corpus.bench.model_choice import nightjar_summary

    return nightjar_summary(root)


def _model_rates_summary(root: Path) -> tuple[Any, str]:
    """The CPU embedding rates of the two granite models, from the bake-off notes' table."""
    from engineering_corpus.bench.model_choice import rates_summary

    return rates_summary(root)


def _held_out2_summary(root: Path) -> tuple[Any, str]:
    """The second held-out set's figures, recomputed from its tracked folder, and the day graded (or, before any grade,
    the day recorded)."""
    from engineering_corpus.bench.held_out import SET_2, recorded_only, summary, summary_recorded

    return summary_recorded(root, SET_2) if recorded_only(root, SET_2) else summary(root, SET_2)


def _first_run_summary(root: Path) -> tuple[Any, str]:
    """The first-run indexing measurement as a small file: each repo's files, chunks, wall seconds (from the run log's
    own start and end lines), peak memory, and the tokens its stored chunks give the model, with the rates and a total.
    A repo that failed, one with no summary line, and one whose chunks differ from the stored ones stop it."""
    folder = "data/h35-logs"
    log = root / folder / "h35.progress"
    try:
        lines = log.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise CredibilityError(f"{folder}/h35.progress: not found ({exc.strerror})") from exc
    _, stored = _read(root, f"{folder}/tokens.json")
    started: dict[str, datetime] = {}
    runs: dict[str, dict[str, Any]] = {}
    last = ""
    for line in lines:
        edge = _RUN_EDGE.match(line)
        if edge:
            at = datetime.strptime(edge["at"], "%Y-%m-%d %H:%M:%S")
            label = edge["label"]
            if edge["edge"] == "start":
                started[label] = at
                continue
            exit_ = _RUN_EXIT.search(edge["rest"])
            if exit_ is None or label not in started:
                raise CredibilityError(f"{folder}/h35.progress: {label}: an end line with no start or no exit")
            if int(exit_["code"]) != 0:
                raise CredibilityError(f"{folder}/h35.progress: {label}: exit {exit_['code']}, not a clean run")
            runs[label] = {"seconds": int((at - started[label]).total_seconds()), "peak_footprint_mb": int(exit_["mb"])}
            last = label
            continue
        summary = _RUN_SUMMARY.match(line)
        if summary and last:
            runs[last] |= {
                "repo": summary["repo"],
                "commit": summary["commit"],
                "files": int(summary["files"]),
                "chunks": int(summary["chunks"]),
                "skipped": int(summary["skipped"]),
            }
    repos: list[dict[str, Any]] = []
    for label in started:
        run = runs.get(label)
        if run is None:
            raise CredibilityError(f"{folder}/h35.progress: {label}: no end line")
        if "repo" not in run:
            raise CredibilityError(f"{folder}/h35.progress: {label}: no summary line")
        entry = stored.get(run["repo"])
        if not isinstance(entry, Mapping) or "tokens" not in entry:
            raise CredibilityError(f"{folder}/tokens.json: no tokens for {run['repo']}")
        if entry["chunks"] != run["chunks"]:
            raise CredibilityError(
                f"{folder}/tokens.json: {entry['chunks']} chunks for {run['repo']}, the log says {run['chunks']}"
            )
        repos.append(
            {
                "name": run["repo"].rsplit("/", 1)[1].lower(),
                "commit": run["commit"],
                "files": run["files"],
                "chunks": run["chunks"],
                "skipped": run["skipped"],
                "seconds": run["seconds"],
                "peak_footprint_mb": run["peak_footprint_mb"],
                "tokens": entry["tokens"],
                "chunks_per_second": run["chunks"] / run["seconds"],
                "tokens_per_second": entry["tokens"] / run["seconds"],
            }
        )
    if not repos:
        raise CredibilityError(f"{folder}/h35.progress: no repo was run")
    total = {key: sum(r[key] for r in repos) for key in ("files", "chunks", "seconds", "tokens")}
    total["peak_footprint_mb"] = max(r["peak_footprint_mb"] for r in repos)
    total["chunks_per_second"] = total["chunks"] / total["seconds"]
    total["tokens_per_second"] = total["tokens"] / total["seconds"]
    first = min(started.values())
    # A calculation, not a measurement: the pooled rate over a repo of 1,000 and of 10,000 chunks.
    calculated = {
        "chunks_1000_minutes": 1000 / total["chunks_per_second"] / 60,
        "chunks_10000_hours": 10000 / total["chunks_per_second"] / 3600,
    }
    document = {"generated": first.strftime("%Y-%m-%dT%H:%M:%S"), "repos": repos, "total": total}
    return {**document, "calculated": calculated}, first.strftime("%Y-%m-%d")


BOUND_METRICS = ("recall@20", "ndcg@10", "mrr")


def _bound_summary(root: Path) -> tuple[Any, str]:
    """The pool bound of the final labels as a small file: what the best other tool could reach on each metric if every
    unjudged file in its top 20 were relevant. It comes from `bench.validity` run on the final rankings and labels alone
    (`--rankings data/bench/final/rankings-a.json --labels eval/benchmark/labels.json`), whose pool section is the
    same on every run, so the day is the day of the run; the full report holds much more, and local paths."""
    origin = "data/bench/final/validity-pool.json"
    _, validity = _read(root, origin)
    headline = validity.get("pool", {}).get("headline", {})
    for metric in BOUND_METRICS:
        entry = headline.get(metric)
        if not isinstance(entry, Mapping) or not {"best_other", "best_other_best_case", "ours_published"} <= set(entry):
            raise CredibilityError(f"{origin}: the pool headline has no complete entry for {metric}")
    return {"pool": {"headline": {metric: headline[metric] for metric in BOUND_METRICS}}}, _date(root, origin, validity)


AGENT_LEVEL_ORIGIN = "data/bench/agent-level/agent-level.json"
_AGENT_LEVEL_FIELDS = (
    ("graders passed", "graders_passed", "count"),
    ("graders total", "graders_total", "count"),
    ("sources cited", "sources_cited", "count"),
    ("sources verified", "sources_verified", "count"),
    ("cost, usd", "cost_usd", "usd"),
    ("turns", "turns", "turns"),
    ("seconds", "seconds", "seconds"),
)


def _agent_level_figures(root: Path) -> tuple[Any, str]:
    """The agent-level run as a table source: the totals of each arm and each case's row of each arm, as figures whose
    keys are their names' slugs. A page shows one pack, one model and one run per case and arm, on the engine commit
    that ships, so a file that is not that, or holds a failed run, stops the build. A cost per verified source exists
    only where the arm verified a source: no source, no figure, never a zero."""
    origin = AGENT_LEVEL_ORIGIN
    _, data = _read(root, origin)
    runs = data.get("runs") if isinstance(data, Mapping) else None
    if not isinstance(runs, list) or not runs:
        raise CredibilityError(f"{origin}: it holds no runs")
    commit, stage = data.get("engine_commit"), data.get("stage", "final")
    if stage not in ("pilot", "final"):
        raise CredibilityError(f"{origin}: stage {stage!r} is neither pilot nor final")
    if stage == "final" and (not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{7,40}", commit)):
        raise CredibilityError(f"{origin}: no engine commit; the run is published against the commit that ships")
    packs = {tuple(run["pack"][k] for k in ("copy", "plugin_sha256", "prompts_sha256")) for run in runs}
    if len(packs) != 1:
        raise CredibilityError(f"{origin}: the runs used {len(packs)} packs; a page shows one pack")
    models = {run["model"] for run in runs}
    if len(models) != 1:
        raise CredibilityError(f"{origin}: the runs used {len(models)} models; a page shows one model")
    if failed := [f"{run['case']} {run['arm']}" for run in runs if run.get("error")]:
        raise CredibilityError(f"{origin}: a failed run ({failed[0]}); say how it counts before it is published")
    by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    for run in runs:
        key = (run["case"], run["arm"])
        if key in by_key:
            raise CredibilityError(f"{origin}: {key[0]} {key[1]} appears twice; one run per case and arm")
        by_key[key] = run
    cases = sorted({case for case, _ in by_key})
    for case in cases:
        if (case, "with") not in by_key or (case, "without") not in by_key:
            raise CredibilityError(f"{origin}: {case} lacks one of its two arms")
    figures: list[dict[str, Any]] = []

    def add(expression: str, value: float, unit: str, group: str) -> None:
        figures.append(
            {"key": _slug(expression), "expression": expression, "group": group, "unit": unit, "value": value}
        )

    def arm_figures(rows: Sequence[Mapping[str, Any]], arm: str, prefix: str, group: str) -> None:
        for label, field, unit in _AGENT_LEVEL_FIELDS:
            add(f"{prefix}{arm}: {label}", sum(row[field] for row in rows), unit, group)
        verified = sum(row["sources_verified"] for row in rows)
        if verified:
            add(
                f"{prefix}{arm}: cost per verified source",
                sum(row["cost_usd"] for row in rows) / verified,
                "usd",
                group,
            )

    add("cases", len(cases), "count", "All cases")
    add("agents", len({run["agent"] for run in runs}), "count", "All cases")
    add("runs", len(runs), "count", "All cases")
    add("both arms: cost, usd", sum(run["cost_usd"] for run in runs), "usd", "All cases")
    for arm in ("with", "without"):
        arm_figures([run for run in runs if run["arm"] == arm], arm, "", "All cases")
    for case in cases:
        for arm in ("with", "without"):
            arm_figures([by_key[(case, arm)]], arm, f"{case}, ", case)
    pack = dict(zip(("copy", "plugin_sha256", "prompts_sha256"), next(iter(packs)), strict=True))
    document = {
        "schema": 1,
        "stage": stage,
        "engine_commit": commit,
        "model": next(iter(models)),
        "pack": pack,
        "figures": figures,
        "derived": [],
    }
    return document, _date(root, origin, data)


SOURCES = (
    Source("track-a.json", "data/bench/report/benchmark-track-a.json"),
    Source("track-a-bound.json", "data/bench/final/validity-pool.json", build=_bound_summary),
    Source("track-a-threats.json", "data/bench/final/threats-figures.json"),
    Source("first-run.json", "data/h35-logs/h35.progress", build=_first_run_summary),
    Source("held-out-score.json", "eval/benchmark/held-out", build=_held_out_summary),
    Source("held-out-judges.json", "eval/benchmark/held-out", build=_held_out_judges_summary),
    Source("track-b.json", "data/bench/report-final-b/benchmark-track-b.json"),
    Source("track-b-score.json", "data/bench/reports/o32-trackb-figures.json"),
    Source("track-a-worlds.json", "data/bench/final/worlds-a.json"),
    Source("ours-h28.json", "data/bench/reports/h28-ours-a.json"),
    Source("ours-h29.json", "data/bench/reports/h29-ours-a.json"),
    Source("abstention-gate.json", "data/bench/reports/h29-flag-data.json"),
    Source("abstention-compare.json", "data/bench/reports/h29-flag-compare.json"),
    Source("explore-score.json", "data/compare-judge/score-h29b/compare-score.json"),
    Source("explore-cut.json", "data/compare-judge/explore-cut/explore-cut.json"),
    Source("agent-pilot.json", "data/agent-arms/pilot-1-out/result.json", build=_pilot_summary),
    Source("brief-run.json", "data/agent-arms/brief-run/aggregate-result.json", build=_brief_summary),
    Source("agent-level.json", AGENT_LEVEL_ORIGIN, build=_agent_level_figures),
    Source("model-choice-ranking.json", "data/bakeoff/runs-judged", build=_model_ranking_summary),
    Source("model-choice-gemma.json", "data/bakeoff/logs/eg2-score-judged.log", build=_model_gemma_summary),
    Source("model-choice-nightjar.json", "eval/benchmark/model-choice-notes.md", build=_model_nightjar_summary),
    Source("model-choice-cpu-rates.json", "eval/benchmark/model-choice-notes.md", build=_model_rates_summary),
    Source("turkish-as-written.json", f"{TURKISH_REPORTS}/o33c-tr.json", build=_turkish_summary),
)


# The second held-out set joins the kit by being tracked: its folder's meta is the sign. Until then the kit is the one
# the first set built, and once the folder is there the same command publishes it (`second_set_spec`).
HELD_OUT2_META = "eval/benchmark/held-out2/meta.json"
HELD_OUT2_SOURCE = Source("held-out2-score.json", "eval/benchmark/held-out2", build=_held_out2_summary)


def default_sources(root: Path | None = None) -> tuple[Source, ...]:
    """The reports the kit reads; the second held-out set's table too, once its folder is tracked under `root`."""
    if root is not None and (root / HELD_OUT2_META).is_file():
        return (*SOURCES, HELD_OUT2_SOURCE)
    return SOURCES


def refresh_sources(root: Path, sources: Sequence[Source] | None = None, dest: str | None = None) -> dict[str, Any]:
    """Copy each source's report into the tracked folder and write its manifest (origin, day, digest). Every origin is
    read before anything is written, so a missing report leaves the tracked copies as they were."""
    sources = SOURCES if sources is None else sources
    folder = root / (SOURCE_DIR if dest is None else dest)
    payloads: dict[str, bytes] = {}
    entries: dict[str, dict[str, str]] = {}
    for source in sources:
        if source.build is not None:
            document, day = source.build(root)
            data = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        else:
            data, parsed = _read(root, source.origin)
            day = _date(root, source.origin, parsed)
        payloads[source.name] = data
        entries[source.name] = {"origin": source.origin, "date": day, "sha256": hashlib.sha256(data).hexdigest()}
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in payloads.items():
        (folder / name).write_bytes(data)
    manifest = {"schema": SCHEMA, "sources": entries}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def source_dates(root: Path, dest: str | None = None) -> dict[str, str]:
    """The tracked copies' days by path, from their manifest."""
    folder = SOURCE_DIR if dest is None else dest
    _, manifest = _read(root, f"{folder}/manifest.json")
    return {f"{folder}/{name}": entry["date"] for name, entry in manifest["sources"].items()}


def stale_sources(root: Path, sources: Sequence[Source] | None = None, dest: str | None = None) -> list[str]:
    """The tracked copies that differ from the reports they were taken from. A report that is not on this machine (a
    fresh checkout) is not stale, and a built source has no single report to compare with."""
    folder = SOURCE_DIR if dest is None else dest
    problems = []
    for source in SOURCES if sources is None else sources:
        origin = root / source.origin
        if source.build is not None or not origin.is_file():
            continue
        copy = root / folder / source.name
        if not copy.is_file():
            problems.append(f"{folder}/{source.name} is missing: run the command")
        elif copy.read_bytes() != origin.read_bytes():
            problems.append(f"{folder}/{source.name} differs from {source.origin}: run the command again")
    return problems


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


_GITHUB_NAME = re.compile(r"\bgithub (keywords|query)\b")


def display_name(name: str) -> str:
    """The name a reader sees: the tool is GitHub code search wherever the kit names it. A number's key stays the
    slug of the name it was built with (`github-keywords-recall-20`), so a page that reads the site file by key does
    not break."""
    return _GITHUB_NAME.sub(r"GitHub code search \1", name)


def _show_names(metrics: list[dict[str, Any]], derived: list[dict[str, Any]]) -> None:
    """Give every number its key, then its display name; a derived number's inputs are named as the metrics are."""
    for item in (*metrics, *derived):
        item["key"] = _slug(item["name"])
        item["name"] = display_name(item["name"])
    for item in derived:
        item["inputs"] = [display_name(name) for name in item["inputs"]]


def _site_names(headline: Mapping[str, Any], interim: Mapping[str, Sequence[str]]) -> set[str] | None:
    """The metric names of a headline the site may show: None for all of them (`final`), else the allowlist's."""
    if headline["status"] in SITE_STATUSES:
        return None
    if headline["status"] == "interim" and headline["id"] in interim:
        names = {display_name(name) for name in interim[headline["id"]]}
        unknown = sorted(names - {m["name"] for m in headline.get("metrics", [])})
        if unknown:
            raise CredibilityError(f"{headline['id']}: the site allowlist names {unknown}, which the headline lacks")
        return names
    return set()


def site_export(
    document: Mapping[str, Any],
    kit_sha256: str,
    interim: Mapping[str, Sequence[str]] | None = None,
    *,
    kit_path: str = KIT,
) -> dict[str, Any]:
    """The kit as the site reads it: only the numbers a page may show (see `SITE_STATUSES` and `SITE_INTERIM`), each
    under `<headline id>/<key>` with its display string, model, date and caveat, and an interim one labelled. A pending
    or an unpublished headline, and any interim number the allowlist does not name, is never copied; a derived number
    goes only when both its inputs do."""
    allow = SITE_INTERIM if interim is None else interim
    numbers: dict[str, dict[str, Any]] = {}
    headlines: dict[str, dict[str, Any]] = {}
    for headline in document["headlines"]:
        names = _site_names(headline, allow)
        if names is not None and not names:
            continue
        metrics = [m for m in headline.get("metrics", []) if names is None or m["name"] in names]
        dates = {m["name"]: m["source"]["date"] for m in metrics}
        derived = [d for d in headline.get("derived", []) if all(i in dates for i in d["inputs"])]
        label = INTERIM_LABEL if headline["status"] == "interim" else None
        keys: list[str] = []
        for item in (*metrics, *derived):
            key = item.get("key") or _slug(item["name"])
            if key in keys:
                raise CredibilityError(
                    f"{headline['id']}: {item['name']!r} makes the same key {key!r} as another number"
                )
            keys.append(key)
            is_derived = "formula" in item
            numbers[f"{headline['id']}/{key}"] = {
                "headline": headline["id"],
                "name": item["name"],
                "shown": item["shown"],
                "value": item["value"],
                "unit": item["unit"],
                "status": headline["status"],
                "label": label,
                "model": headline.get("model"),
                "date": max(dates[i] for i in item["inputs"]) if is_derived else item["source"]["date"],
                "caveat": headline["caveat"],
                "derived": is_derived,
                **({"group": item["group"]} if item.get("group") else {}),
            }
        if keys:
            headlines[headline["id"]] = {
                "title": headline["title"],
                "status": headline["status"],
                "label": label,
                "model": headline.get("model"),
                "caveat": headline["caveat"],
                "date": max(numbers[f"{headline['id']}/{k}"]["date"] for k in keys),
                **{name: headline[name] for name in ("recordedOn", "gradedOn") if name in headline},
                "keys": keys,
            }
    return {
        "schema": SITE_SCHEMA,
        "kit": {"path": kit_path, "sha256": kit_sha256},
        "headlines": headlines,
        "numbers": numbers,
    }


def check_site(
    site: Mapping[str, Any],
    document: Mapping[str, Any],
    kit_sha256: str,
    interim: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """Why a site file may not be shown, read without trusting how it was made: it names another kit than this one, a
    number sits under a headline whose status or allowlist does not let it onto the site, or a number is not what the
    kit says."""
    allow = SITE_INTERIM if interim is None else interim
    problems: list[str] = []
    if site.get("schema") != SITE_SCHEMA:
        problems.append(f"schema {site.get('schema')!r} is not {SITE_SCHEMA}")
    if site.get("kit", {}).get("sha256") != kit_sha256:
        problems.append("it was made from another version of the kit: run the command")
    headlines = {h["id"]: h for h in document["headlines"]}
    for key, number in site.get("numbers", {}).items():
        headline = headlines.get(number.get("headline"))
        if headline is None:
            problems.append(f"{key}: the kit has no headline {number.get('headline')!r}")
            continue
        names = _site_names(headline, allow)
        entries = {m["name"]: m for m in headline.get("metrics", [])}
        entries |= {d["name"]: d for d in headline.get("derived", [])}
        item = entries.get(number.get("name"))
        derived_ok = item is not None and "formula" in item and all(names is None or i in names for i in item["inputs"])
        blocked = names is not None and (not names or (number.get("name") not in names and not derived_ok))
        if blocked:
            problems.append(f"{key}: the headline is {headline['status']}, so this number may not be on the site")
        elif item is None:
            problems.append(f"{key}: the kit has no number {number.get('name')!r} in {headline['id']}")
        elif number.get("value") != item["value"] or number.get("shown") != item["shown"]:
            problems.append(f"{key}: the site says {number.get('shown')!r}, the kit says {item['shown']!r}")
        if headline["status"] == "interim" and number.get("label") != INTERIM_LABEL:
            problems.append(f"{key}: an interim number must carry the label {INTERIM_LABEL!r}")
    return problems


def _replace_staged_batch(outputs: Mapping[Path, bytes]) -> None:
    """Stage new and original bytes; restore published files on an ordinary exception."""
    staged: dict[Path, Path] = {}
    backups: dict[Path, Path | None] = {}
    created: list[Path] = []
    published: list[Path] = []
    retain = False

    def stage(path: Path, data: bytes, label: str) -> Path:
        fd, name = tempfile.mkstemp(prefix=f".credibility-{label}-", dir=path.parent)
        temp = Path(name)
        created.append(temp)
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), (path.stat().st_mode & 0o777) if path.exists() else 0o644)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        return temp

    try:
        for path, data in outputs.items():
            backups[path] = stage(path, path.read_bytes(), "old") if path.exists() else None
            staged[path] = stage(path, data, "new")
        for path, temp in staged.items():
            os.replace(temp, path)
            published.append(path)
    except Exception as error:
        failures = []
        for path in reversed(published):
            try:
                backup = backups[path]
                if backup is None:
                    path.unlink(missing_ok=True)
                else:
                    os.replace(backup, path)
            except OSError as rollback_error:
                failures.append((path, backups[path], str(rollback_error)))
        if failures:
            retain = True
            detail = "; ".join(
                f"{path}: restore from {backup if backup else 'absence'} ({reason})"
                for path, backup, reason in failures
            )
            raise CredibilityError(f"output failed ({error}); rollback incomplete; {detail}") from error
        raise
    finally:
        if not retain:
            for path in created:
                path.unlink(missing_ok=True)


def refresh_held_out_judges_only(root: Path, kit: Path, dest: str) -> dict[str, Any]:
    """Refresh only Set 1 judge data, preserving all other source bytes and published headlines."""
    folder = root / dest
    _, manifest = _read(root, f"{dest}/manifest.json")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("sources"), dict):
        raise CredibilityError("invalid source manifest")
    entries = manifest["sources"]
    name = "held-out-judges.json"
    if name not in entries:
        raise CredibilityError("held-out judge source is missing from the manifest")
    for source_name, entry in entries.items():
        if Path(source_name).name != source_name or not isinstance(entry, dict):
            raise CredibilityError("invalid source manifest entry")
        data = (folder / source_name).read_bytes()
        if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
            raise CredibilityError(f"{source_name}: source does not match its manifest")
    kit_file = root / kit
    old_kit_bytes, old_kit = _read(root, kit.as_posix())
    _, old_site = _read(root, kit.with_name(SITE_NAME).as_posix())
    if old_site != site_export(old_kit, hashlib.sha256(old_kit_bytes).hexdigest(), kit_path=kit.as_posix()):
        raise CredibilityError("existing site data does not match its kit")
    old_headlines = old_kit.get("headlines", [])
    if sum(h.get("id") == "held-out-judges" for h in old_headlines) != 1:
        raise CredibilityError("expected exactly one held-out-judges headline")
    # The manifest's file hashes were verified above; a matching site/kit pair can still refer to older sources.
    preserved_source_names: set[str] = set()
    for old in old_headlines:
        if old.get("id") == "held-out-judges":
            continue
        for metric in old.get("metrics", []):
            source = metric.get("source", {})
            path = source.get("path", "")
            source_name = Path(path).name
            if path != f"{dest}/{source_name}" or source_name not in entries:
                raise CredibilityError(f"preserved metric has unverified source {path!r}")
            if source.get("sha256") != entries[source_name]["sha256"]:
                raise CredibilityError(f"{path}: preserved kit source digest differs from verified manifest")
            preserved_source_names.add(source_name)
    document, day = _held_out_judges_summary(root)
    source_bytes = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    new_entry = {**entries[name], "date": day, "sha256": hashlib.sha256(source_bytes).hexdigest()}
    if name in preserved_source_names and new_entry["sha256"] != entries[name]["sha256"]:
        raise CredibilityError("preserved headline also uses the source being refreshed")
    dates = {f"{dest}/{key}": entry["date"] for key, entry in entries.items()}
    dates[f"{dest}/{name}"] = day
    target = next(s for s in _launch_specs() if s.id == "held-out-judges")
    with tempfile.TemporaryDirectory(prefix="credibility-judges-") as work:
        staging = Path(work)
        source = staging / dest / name
        source.parent.mkdir(parents=True)
        source.write_bytes(source_bytes)
        headline = build((target,), staging, dates)["headlines"][0]
    new_kit = {**old_kit, "headlines": [headline if h["id"] == target.id else h for h in old_headlines]}
    kit_bytes = (json.dumps(new_kit, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    new_site = site_export(new_kit, hashlib.sha256(kit_bytes).hexdigest(), kit_path=kit.as_posix())
    for section in ("headlines", "numbers"):
        old_other = {k: v for k, v in old_site[section].items() if k != target.id and not k.startswith(target.id + "/")}
        new_other = {k: v for k, v in new_site[section].items() if k != target.id and not k.startswith(target.id + "/")}
        if old_other != new_other:
            raise CredibilityError(f"scoped refresh would change unrelated site {section}")
    manifest["sources"] = {**entries, name: new_entry}
    outputs = {
        folder / name: source_bytes,
        folder / "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
        kit_file: kit_bytes,
        kit_file.with_suffix(".md"): render_markdown(new_kit).encode("utf-8"),
        kit_file.with_name(SITE_NAME): (json.dumps(new_site, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    }
    _replace_staged_batch(outputs)
    return new_kit


def publish(
    root: Path,
    specs: Sequence[HeadlineSpec] | Callable[[Path], Sequence[HeadlineSpec]],
    sources: Sequence[Source],
    *,
    kit: Path,
    readme: Path,
    dest: str,
    blocks: Sequence[str],
    interim: Mapping[str, Sequence[str]] | None = None,
    readme_rows: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Refresh the tracked sources, build the kit from them, write its json and markdown view and the site file beside
    it, and rewrite the README's blocks (a block lists only the rows `readme_rows` names for it): the one command's
    work."""
    manifest = refresh_sources(root, sources, dest)
    # Given as a function, the headlines are chosen from the sources as just refreshed, not as they were tracked.
    chosen = specs(root) if callable(specs) else specs
    document = build(chosen, root, {f"{dest}/{name}": entry["date"] for name, entry in manifest["sources"].items()})
    kit_file = root / kit
    kit_file.parent.mkdir(parents=True, exist_ok=True)
    kit_file.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    kit_file.with_suffix(".md").write_text(render_markdown(document), encoding="utf-8")
    site = site_export(
        document, hashlib.sha256(kit_file.read_bytes()).hexdigest(), interim, kit_path=Path(kit).as_posix()
    )
    kit_file.with_name(SITE_NAME).write_text(json.dumps(site, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    readme_file = root / readme
    readme_file.write_text(
        apply_blocks(readme_file.read_text(encoding="utf-8"), readme_blocks(document, blocks, readme_rows)),
        encoding="utf-8",
    )
    return document


def check_published(
    root: Path,
    kit: Path | str | None = None,
    readme: Path | str | None = None,
    dest: str | None = None,
    *,
    specs: Sequence[HeadlineSpec] | None = None,
    required: Sequence[str] = (),
    interim: Mapping[str, Sequence[str]] | None = None,
    readme_rows: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """The CI check, which needs nothing but tracked files: the kit's numbers re-read from the tracked copies, the
    copies against their manifest, the kit against a fresh build from them, its markdown view, and every README block.
    `required` names README blocks that must be there. An empty list is a published kit that cannot have drifted."""
    kit, readme, folder = (
        Path(KIT if kit is None else kit),
        Path(README if readme is None else readme),
        dest or SOURCE_DIR,
    )
    rows = readme_rows if readme_rows is not None else (README_ROWS if specs is None else None)
    try:
        document = json.loads((root / kit).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"{kit}: cannot be read ({exc}): run python -m engineering_corpus.bench.credibility"]
    problems = check(document, root)
    md = (root / kit).with_suffix(".md")
    if not md.is_file() or md.read_text(encoding="utf-8") != render_markdown(document):
        problems.append(f"{md.relative_to(root)} is not the kit's markdown view: run the command")
    site_file = (root / kit).with_name(SITE_NAME)
    shown = site_file.relative_to(root)
    try:
        site = json.loads(site_file.read_text(encoding="utf-8"))
        digest = hashlib.sha256((root / kit).read_bytes()).hexdigest()
        problems += [f"{shown}: {why}" for why in check_site(site, document, digest, interim)]
        if site != site_export(document, digest, interim, kit_path=Path(kit).as_posix()):
            problems.append(f"{shown} is not the kit's site export: run the command")
    except (OSError, ValueError, CredibilityError) as exc:
        problems.append(f"{shown}: cannot be used ({exc}): run python -m engineering_corpus.bench.credibility")
    try:
        _, manifest = _read(root, f"{folder}/manifest.json")
        for name, entry in manifest["sources"].items():
            digest = (
                hashlib.sha256((root / folder / name).read_bytes()).hexdigest()
                if (root / folder / name).is_file()
                else ""
            )
            if digest != entry["sha256"]:
                problems.append(f"{folder}/{name} does not match its manifest digest")
        fresh = build(default_specs(root) if specs is None else specs, root, source_dates(root, folder))
        if fresh != document:
            problems.append(f"{kit}: is not what the specs build from the tracked sources: run the command")
    except (CredibilityError, KeyError, OSError) as exc:
        problems.append(f"{folder}: {exc}")
    try:
        text = (root / readme).read_text(encoding="utf-8")
    except OSError as exc:
        return [*problems, f"{readme}: cannot be read ({exc})"]
    found = {match["id"]: match["body"].strip("\n") for match in _BLOCK.finditer(text)}
    for block in (*required, *(b for b in found if b not in required)):
        if block not in found:
            problems.append(f"README block {block!r} has no markers: add them, then run the command")
            continue
        try:
            wanted = readme_blocks(document, [block], rows)[block]
        except CredibilityError as exc:
            problems.append(str(exc))
            continue
        if found[block] != wanted:
            problems.append(f"README block {block!r} is out of date: run the command")
    return problems


def _tracked(name: str) -> str:
    return f"{SOURCE_DIR}/{name}"


TRACK_A = _tracked("track-a.json")
TRACK_B = _tracked("track-b.json")
TRACK_B_SCORE = _tracked("track-b-score.json")
TRACK_A_WORLDS = _tracked("track-a-worlds.json")
TRACK_A_BOUND = _tracked("track-a-bound.json")
TRACK_A_THREATS = _tracked("track-a-threats.json")
FIRST_RUN = _tracked("first-run.json")
H28_REPORT = _tracked("ours-h28.json")
H29_REPORT = _tracked("ours-h29.json")
FLAG_GATE = _tracked("abstention-gate.json")
FLAG_COMPARE = _tracked("abstention-compare.json")
COMPARE_SCORE = _tracked("explore-score.json")
EXPLORE_CUT = _tracked("explore-cut.json")
PILOT = PILOT_SCORE = PILOT_STOPPED = _tracked("agent-pilot.json")
BRIEF = _tracked("brief-run.json")
HELD_OUT_SCORE = _tracked("held-out-score.json")
HELD_OUT_JUDGES = _tracked("held-out-judges.json")
AGENT_LEVEL = _tracked("agent-level.json")
MODEL_RANKING = _tracked("model-choice-ranking.json")
MODEL_GEMMA = _tracked("model-choice-gemma.json")
MODEL_NIGHTJAR = _tracked("model-choice-nightjar.json")
MODEL_RATES = _tracked("model-choice-cpu-rates.json")
TURKISH = _tracked("turkish-as-written.json")
HELD_OUT2_SCORE = _tracked(HELD_OUT2_SOURCE.name)


def _track(track: str, tool: str, form: str) -> str:
    return f"/tracks[id={track}]/tools[tool={tool}][form={form}]"


def _noun(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _days(days: Sequence[str]) -> tuple[str, str]:
    """The days a set's answers were recorded as the title says them ("a" or "a to b") and as the caveat does ("a" or
    "a and b"), from the meta's list in any order."""
    first, last = min(days), max(days)
    return (first, first) if first == last else (f"{first} to {last}", f"{first} and {last}")


def _how_the_queries_were_made(kinds: Mapping[str, int]) -> str:
    """The sentence pair every state of the set's caveat opens with: the draw and the writing, never the writer."""
    return (
        f"one for each of {_noun(kinds['issue'], 'public issue', 'public issues')} and "
        f"{_noun(kinds['docs-page'], 'documentation page', 'documentation pages')} drawn at random from the indexed "
        "projects (the seed is a digest of the list of items, so nobody chose them). Each query was written from its "
        "item alone. "
    )


def _recorded_spec(root: Path) -> HeadlineSpec:
    """The second set between its recording and its grades: counts of what each arm returned, the digest that freezes
    the answers, and no score (none exists yet)."""
    from engineering_corpus.bench.held_out import KEYWORD, SEMANTIC, SET_2, load_recorded

    data = load_recorded(root, SET_2)
    total = len(data.queries)
    kinds = {kind: sum(q.stratum == kind for q in data.queries) for kind in SET_2.kinds}
    title_days, caveat_days = _days(data.recorded)
    names = SET_2.names
    caveat = (
        f"{total} queries, {_how_the_queries_were_made(kinds)}"
        "A query's relevant files are its proofs, set by a fixed rule where the item allowed one and by judgement "
        f"otherwise. The answers of five arms were recorded on {caveat_days}, before any change made from these "
        "queries, and are frozen: the ranked files of every arm for every query are tracked, and that file's "
        f"sha256 is {data.answers_sha256}, so a change to any answer shows. The five arms are ours (the list the "
        f"server returns), our {names[SEMANTIC]} and our {names[KEYWORD]} (each file placed by the best rank any of "
        "its chunks holds in that one list), GitHub code search and searchcode. Nothing is graded yet and no score is "
        "shown. The grades come after the launch, from these recorded answers, and the scores will be published here "
        "whichever way they fall. GitHub code search and searchcode "
        "look at the upstream HEAD of the day they were asked, so their files are checked against the pinned commit "
        "when the grades are made. The figures count what each arm returned and say nothing about how good it was. "
        "The first held-out set, whose misses have fed ranking work, is spent for tuning; this set is the check on "
        "that work."
    )
    return HeadlineSpec(
        "held-out-2",
        f"Held-out, second set: {total} queries, answers recorded {title_days}, graded after launch",
        "final",
        caveat,
        tables=(TableSpec(HELD_OUT2_SCORE),),
        recorded_on=max(data.recorded),
    )


def second_set_spec(root: Path) -> HeadlineSpec:
    """The second held-out set's headline, worded from its tracked folder: how many queries and of what kind, the days
    recorded and graded, the judge, the proofs gone at HEAD. The text says how the queries were made and never who wrote
    them (the launch rule); the first set is named as spent for tuning, so this one is the check. Before the grades
    exist the headline is the recorded one (`_recorded_spec`)."""
    from engineering_corpus.bench.held_out import KEYWORD, SEMANTIC, SET_2, load, recorded_only

    if recorded_only(root, SET_2):
        return _recorded_spec(root)
    data = load(root, SET_2)
    total = len(data.queries)
    by_kind = {kind: sum(q.stratum == kind for q in data.queries) for kind in SET_2.kinds}
    title_days, caveat_days = _days(data.recorded)
    head = total - len(data.dropped)
    if not data.dropped:
        proofs = "Every proof is still at the upstream HEAD. "
    else:
        gone = "One query's proof is" if len(data.dropped) == 1 else f"{len(data.dropped)} queries' proofs are"
        proofs = (
            f"{gone} gone at the upstream HEAD, so every score is also given on the "
            f"{_noun(head, 'query', 'queries')} whose proofs are all there. "
        )
    names = SET_2.names
    caveat = (
        f"{total} queries, {_how_the_queries_were_made(by_kind)}"
        "A query's relevant files are its proofs, set by a fixed rule where the item allowed one and "
        f"by judgement otherwise. The answers were recorded on {caveat_days} and graded on {data.graded}, before any "
        "change made from these queries. The first held-out set, whose misses have fed ranking work, is spent for "
        "tuning; this set is the check on that work. Five arms were recorded: ours (the list the server returns), our "
        f"{names[SEMANTIC]} and our {names[KEYWORD]} (each file placed by the best rank any of its chunks holds in "
        "that one list), GitHub code search and searchcode. The labels are the proofs plus the judge's grades "
        f"({data.judge}) on each file that any of the five arms returned in its first ten. Sourcegraph was not "
        "measured on this set. GitHub code search and searchcode look at the upstream HEAD while the labels are at the "
        "pinned commit, so a file they return that did not exist at the pin counts as not relevant (the main rule) or "
        "as relevant (the post-pin upper bound, shown for those two tools only: their score if every such file were "
        f"relevant). {proofs}Files no judge has graded count as not relevant. The judges graded each arm's first ten "
        "files, so unjudged@10 shows how many files in the ten that nDCG@10 and MRR read are ungraded, and "
        "unjudged@20 how many in the twenty that Recall@20 reads. Grading them could move any arm's score either way: "
        "a relevant file an arm returned raises its own score, and a relevant file only another arm returned lowers "
        "the others', because it joins the relevant set they are scored against. The robustness figures score the "
        f"five arms in each of the {SET_2.worlds_word} combinations of which arms' unjudged top-20 files are "
        "relevant (all of an arm's, or none) and say in how many ours is above both public tools and above each of "
        "its own two lists. The judge is one model, not a person, and the two kinds of questions are small samples, "
        "not rates."
    )
    return HeadlineSpec(
        "held-out-2",
        f"Held-out, second set: {total} queries, answers recorded {title_days} before any change made from them",
        "final",
        caveat,
        tables=(TableSpec(HELD_OUT2_SCORE),),
        recorded_on=max(data.recorded),
        graded_on=data.graded,
    )


TOKENS = "tokens-per-relevant-hit"
TOKENS_OURS = f"{_track('A', 'engineering-corpus', 'query')}/tokens_per_relevant_hit"
TOKENS_COMPACT_OURS = "/tools[tool=engineering-corpus]/tokens_per_relevant_hit"
# Track A's tokens per relevant hit counts as recorded on the compact build when it is within this share of that
# build's own report (the one-off report of the compact-results change).
COMPACT_TOLERANCE = 0.05
TOKENS_FINAL_CAVEAT = (
    "Recorded on the v0.1 build, whose answers show only the lines of each chunk that hold the most query words. "
    "Counted in o200k_base tokens, an approximation of Claude's. Ours also carries each hit's licence class and an "
    "automated licence verdict, which the other tools' answers do not."
)


def _recorded_on_the_compact_build(root: Path) -> bool:
    """Whether the tracked track A report was recorded on a build whose answers are compact. Until it is, the tokens
    headline says the page still shows the older figure and compares it with the compact build's; once it is, that
    comparison would compare a figure with itself, so the headline turns final without it."""
    if not (root / TRACK_A).is_file() or not (root / H28_REPORT).is_file():
        return False
    published = resolve(_read(root, TRACK_A)[1], TOKENS_OURS)
    compact = resolve(_read(root, H28_REPORT)[1], TOKENS_COMPACT_OURS)
    return abs(published - compact) <= COMPACT_TOLERANCE * compact


def default_specs(root: Path | None = None) -> tuple[HeadlineSpec, ...]:
    """The headlines the launch quotes; the second held-out set's too, once its folder is tracked under `root`, and the
    tokens headline in its final form once track A was recorded on the compact build."""
    specs = _launch_specs()
    if root is not None and _recorded_on_the_compact_build(root):
        specs = tuple(
            replace(spec, status="final", caveat=TOKENS_FINAL_CAVEAT, metrics=spec.metrics[:3], derived=())
            if spec.id == TOKENS
            else spec
            for spec in specs
        )
    if root is not None and (root / HELD_OUT2_META).is_file():
        return (*specs, second_set_spec(root))
    return specs


def _launch_specs() -> tuple[HeadlineSpec, ...]:
    """The headlines the launch quotes, each with the report it comes from and the caveat that goes with it."""
    tools_a = (
        ("ours", "engineering-corpus", "query"),
        ("github keywords", "github", "keywords"),
        ("searchcode keywords", "searchcode", "keywords"),
        ("sourcegraph keywords", "sourcegraph", "keywords"),
    )
    track_a = tuple(
        MetricSpec(f"{label}: {metric}", TRACK_A, f"{_track('A', tool, form)}/{where}", unit)
        for label, tool, form in tools_a
        for metric, where, unit in (
            ("recall@20", "metrics/recall@20", "fraction"),
            ("ndcg@10", "metrics/ndcg@10", "fraction"),
            ("mrr", "metrics/mrr", "fraction"),
            ("unjudged@10", "unjudged_at_10", "percent"),
        )
    )
    track_a_bound = tuple(
        MetricSpec(
            f"other tools' upper bound: {metric}",
            TRACK_A_BOUND,
            f"/pool/headline/{metric}/best_other_best_case",
            "fraction",
        )
        for metric in BOUND_METRICS
    )
    all_a = "/tracks[id=A]"
    track_a_forms = (
        MetricSpec("queries asked per tool", TRACK_A, f"{all_a}/queries", "count"),
        *(
            MetricSpec(f"{label}: {what}", TRACK_A, f"{_track('A', tool, form)}/{key}", "count")
            for label, tool, form in tools_a
            for what, key in (("queries answered", "answered"), ("errors", "errors"))
        ),
        *(
            MetricSpec(f"{tool} query: {what}", TRACK_A, f"{_track('A', tool, form)}/other_forms/query/{key}", unit)
            for _, tool, form in tools_a[1:]
            for what, key, unit in (
                ("recall@20", "recall@20", "fraction"),
                ("ndcg@10", "ndcg@10", "fraction"),
                ("mrr", "mrr", "fraction"),
                ("queries answered", "answered", "count"),
                ("errors", "errors", "count"),
            )
        ),
    )
    kinds = ("how-to", "config-docs", "identifier", "turkish-translated")
    track_a_kinds = (
        *(MetricSpec(f"queries of kind {kind}", TRACK_A, f"{all_a}/strata/{kind}", "count") for kind in kinds),
        *(
            MetricSpec(
                f"{label}, {kind}: {metric}", TRACK_A, f"{_track('A', tool, form)}/strata/{kind}/{metric}", "fraction"
            )
            for label, tool, form in tools_a
            for kind in kinds
            for metric in ("recall@20", "ndcg@10")
        ),
    )
    track_a_latency = tuple(
        MetricSpec(f"{label}: latency {name}", TRACK_A, f"{_track('A', tool, form)}/latency_{name}_ms", "ms")
        for label, tool, form in tools_a
        for name in ("p50", "p95")
    )
    track_b = tuple(
        MetricSpec(f"{label}: {metric}", TRACK_B, f"{_track('B', tool, form)}/metrics/{metric}", "fraction")
        for label, tool, form in tools_a
        for metric in ("recall@20", "ndcg@10", "mrr")
    )
    ours = "/tools[tool=engineering-corpus]"
    tokens = (
        MetricSpec(
            "published: ours",
            TRACK_A,
            f"{_track('A', 'engineering-corpus', 'query')}/tokens_per_relevant_hit",
            "tokens",
        ),
        MetricSpec(
            "published: github keywords",
            TRACK_A,
            f"{_track('A', 'github', 'keywords')}/tokens_per_relevant_hit",
            "tokens",
        ),
        MetricSpec(
            "published: searchcode keywords",
            TRACK_A,
            f"{_track('A', 'searchcode', 'keywords')}/tokens_per_relevant_hit",
            "tokens",
        ),
        MetricSpec("build with compact results: ours", H28_REPORT, f"{ours}/tokens_per_relevant_hit", "tokens"),
        MetricSpec("published build: ours, tokens per answer", H29_REPORT, f"{ours}/answer_tokens_mean", "tokens"),
        MetricSpec(
            "build with compact results: ours, tokens per answer", H28_REPORT, f"{ours}/answer_tokens_mean", "tokens"
        ),
    )
    gate, compare = "gate index", "compare index"
    abstention = tuple(
        MetricSpec(f"{label}: {what}", path, f"/{key}", "count")
        for label, path in ((gate, FLAG_GATE), (compare, FLAG_COMPARE))
        for what, key in (
            ("no-answer controls that abstain", "controls_flagged"),
            ("no-answer controls asked", "controls_total"),
            ("answerable queries that also abstain", "answerable_flagged"),
            ("answerable queries asked", "answerable_total"),
        )
    )
    explore = (
        MetricSpec("coverage of the reference approaches", COMPARE_SCORE, "/explore/all/coverage", "fraction"),
        MetricSpec("purity of the options", COMPARE_SCORE, "/explore/all/purity", "fraction"),
        MetricSpec("compare problems scored", COMPARE_SCORE, "/explore/all/problems", "count"),
        MetricSpec("leave-one-problem-out change in the objective", EXPLORE_CUT, "/held_out/objective/change", "delta"),
        MetricSpec("... interval, low end", EXPLORE_CUT, "/held_out/objective/low", "delta"),
        MetricSpec("... interval, high end", EXPLORE_CUT, "/held_out/objective/high", "delta"),
        MetricSpec("grouping cut kept", EXPLORE_CUT, "/recommended_cut", "fraction"),
    )
    first_run = tuple(
        MetricSpec(f"{name}: {what}", FIRST_RUN, f"{where}/{key}", unit)
        for name, where in (
            *((repo, f"/repos[name={repo}]") for repo in FIRST_RUN_REPOS),
            ("all", "/total"),
        )
        for what, key, unit in (
            ("files", "files", "count"),
            ("chunks", "chunks", "count"),
            ("seconds", "seconds", "seconds"),
            ("chunks per second", "chunks_per_second", "decimal2"),
            ("tokens", "tokens", "count"),
            ("tokens per second", "tokens_per_second", "count"),
            ("peak footprint (MB)", "peak_footprint_mb", "count"),
        )
    )
    first_run += (
        MetricSpec("calculated: 1,000 chunks take", FIRST_RUN, "/calculated/chunks_1000_minutes", "minutes"),
        MetricSpec("calculated: 10,000 chunks take", FIRST_RUN, "/calculated/chunks_10000_hours", "hours"),
    )
    brief = (
        MetricSpec("cost", BRIEF, "/costUsd", "usd"),
        MetricSpec("seconds", BRIEF, "/durationSeconds", "seconds"),
        MetricSpec("corpus calls", BRIEF, "/subagent/calls", "count"),
        MetricSpec("model turns", BRIEF, "/subagent/model_turns", "count"),
        MetricSpec("most calls in one turn", BRIEF, "/subagent/most_calls_in_a_turn", "count"),
        MetricSpec("output tokens", BRIEF, "/run/output_tokens", "tokens"),
        MetricSpec("thinking tokens", BRIEF, "/run/thinking_tokens", "tokens"),
        MetricSpec("sources cited", BRIEF, "/page/sources", "count"),
        MetricSpec("sources on the page by call 20", BRIEF, "/page/by_call/20", "count"),
        MetricSpec("call by which 90% of the sources had appeared", BRIEF, "/page/last_90_call", "count"),
        MetricSpec("calls after 90%", BRIEF, "/page/calls_after_90", "count"),
        MetricSpec("page words", BRIEF, "/page/words", "count"),
    )
    pilot = (
        *(
            MetricSpec(f"{arm}: {what}", PILOT, f"/{key}/{field}", unit)
            for arm, key in (("with the pack", "with"), ("without the pack", "without"))
            for what, field, unit in (
                ("cost", "costUsd", "usd"),
                ("turns", "turns", "turns"),
                ("seconds", "durationSeconds", "seconds"),
                ("graders passed", "score", "fraction"),
            )
        ),
        MetricSpec("with the pack: findings cited in the reply", PILOT_SCORE, "/findings_cited_with", "count"),
        MetricSpec(
            "subagent run, stopped unfinished: model calls",
            PILOT_STOPPED,
            "/stopped_subagent/model_calls",
            "count",
        ),
        MetricSpec(
            "subagent run, stopped unfinished: output tokens",
            PILOT_STOPPED,
            "/stopped_subagent/output_tokens",
            "tokens",
        ),
        MetricSpec(
            "subagent run, stopped unfinished: of them thinking",
            PILOT_STOPPED,
            "/stopped_subagent/thinking_tokens",
            "tokens",
        ),
        MetricSpec(
            "subagent run, stopped unfinished: seconds",
            PILOT_STOPPED,
            "/stopped_subagent/seconds",
            "seconds",
        ),
    )
    return (
        HeadlineSpec(
            "track-a-tuned",
            "Track A: 124 repo-scoped queries, our ranking tuned on them",
            "final",
            "Some ranking settings were chosen on the 124 queries over 12 repositories, so "
            "part of our score comes from the data that chose those settings. The held-out set was the check, and it "
            "is now spent for tuning. "
            "Judges graded only the first ten files of each answer, so files in ranks 11 to 20 are ungraded for "
            "every tool, and a file no judge has graded counts as not relevant. Grading them could move any "
            "tool's score either way: a relevant file a tool returned raises its own score, and a relevant file "
            "only another tool returned lowers the others', because it joins the relevant set they are scored "
            "against. unjudged@10 gives the share of a tool's top ten that is ungraded.",
            track_a,
        ),
        HeadlineSpec(
            "track-a-bound",
            "Track A: what the best other tool would score, if every file no judge graded were relevant",
            "final",
            "This is what the best other tool would score on the 124 queries if every file in its top 20 that "
            "no judge has graded were relevant. It is a what-if for that tool, not a measurement of it. For "
            "nDCG@10 it is also not the exact maximum, because making only some of its unjudged files relevant "
            "can give slightly more. The best other tool is searchcode's keyword form on Recall@20 and GitHub code "
            "search's keyword form on nDCG@10 and MRR. Our own scores count unjudged files as not relevant in the same "
            "way. The robustness figures score every tool in each of 128 combinations of the seven arms' "
            "unjudged top-20 files being relevant (in each combination, all of an arm's files or none of them). "
            "A relevant file only another tool returned lowers the tools that did not return it, so a score can "
            "fall as well as rise, and the figures say in how many combinations ours is first. The project chose the "
            "queries, and most relevant files come from the judges' grades, not from proofs.",
            track_a_bound,
            tables=(TableSpec(TRACK_A_WORLDS),),
        ),
        HeadlineSpec(
            "track-a-forms",
            "Track A: both query forms of every tool, and how many queries each answered",
            "final",
            "Each tool is scored on the query form that answered the most queries: the keyword form for GitHub "
            "code search, searchcode and Sourcegraph, and the one form we have. Scores cover the queries a tool "
            "answered, and an error is never counted as zero, so a form that lost queries cannot be compared "
            "directly with one that did not. Sourcegraph's query form lost queries to a rate limit, and the "
            "ones it lost are the end of the list, not a random sample. GitHub code search's query form lost "
            "one. Files no judge has graded count as not relevant, and grading them could move a score either "
            "way.",
            track_a_forms,
        ),
        HeadlineSpec(
            "track-a-kinds",
            "Track A: Recall@20 and nDCG@10 by kind of query",
            "final",
            "The 124 queries fall into four kinds: how-to, config-docs, identifier and Turkish-translated "
            "(written in Turkish, asked in English). The size of each kind is a number here. The small kinds "
            "are samples, not rates, and no interval is shown for a single kind. The labels, the query forms "
            "and the rule for ungraded files are the same as for track A overall: files no judge has graded "
            "count as not relevant.",
            track_a_kinds,
        ),
        HeadlineSpec(
            "turkish-as-written",
            "Turkish queries as written against the same nine translated into English",
            "final",
            "The nine Turkish queries of track A, asked to our server as written and, in a second run, as their "
            "English translations, over the same index and with the same labels; nothing else differs between "
            "the two runs. The first six numbers lead because no judge is involved in them: they count only "
            "proof files, the files each query was written to find. The judged numbers count the files a judge "
            "graded 2 or 3 as relevant. The judges graded the files that the translated answers and the other "
            "tools' answers returned, and no judge has graded the as-written answers, so a large share of the first "
            "ten files of those answers is ungraded and counts as not relevant (the unjudged@10 rows). The judged "
            "gap is therefore an upper estimate, and the proof-file gap is the one to read. With nine queries and "
            "ten proof files this is a sample, not a rate, and no interval is shown. The engine is English only by "
            "design: the instructions it gives an agent say to translate a query before searching.",
            (
                *(
                    MetricSpec(f"{label}, {what}: {metric}", TURKISH, f"/{arm}/{kind}/{metric}", "fraction")
                    for what, kind in (("proof files only", "proof"), ("judged labels", "judged"))
                    for arm, label in (("as_written", "as written"), ("translated", "translated"))
                    for metric in BOUND_METRICS
                ),
                MetricSpec("as written: unjudged@10", TURKISH, "/as_written/judged/unjudged_at_10", "percent"),
                MetricSpec("translated: unjudged@10", TURKISH, "/translated/judged/unjudged_at_10", "percent"),
                MetricSpec("queries asked", TURKISH, "/queries", "count"),
            ),
            caveat_note="eval/benchmark/turkish-as-written-build.json",
        ),
        HeadlineSpec(
            "track-a-latency",
            "Track A: how long a request takes",
            "final",
            "Each request's round trip from the machine that ran the benchmark. Ours is a local stdio server "
            "and the others are reached over the network, so the times do not compare like for like. p50 is the "
            "median and p95 the 95th percentile of the requests made for the 124 queries. Measured once, on one "
            "machine.",
            track_a_latency,
            caveat_note="eval/benchmark/latency-build.json",
        ),
        HeadlineSpec(
            "track-a-threats",
            "Track A: the figures of the threats-to-validity section",
            "final",
            "Each figure that the threats section and the benchmark page print. A figure's name is the "
            "expression that computes it from the validity report (a min or a max runs over the tools it "
            "names), and its group is the threat it belongs to. The figures measure how far the benchmark could "
            "favour our engine, and none of them is a tool's score. They use the final labels. `value` is exact "
            "and `shown` is how the page prints it; a figure that is the difference of two others is derived "
            "from them. The project chose the queries and most labels are the judges', as threats 1 and 2 say.",
            tables=(TableSpec(TRACK_A_THREATS),),
        ),
        HeadlineSpec(
            "first-run-time",
            "First run: how long indexing takes, repo by repo",
            "final",
            "Measured on one machine (an Apple M2 laptop, 8 cores, 16 GB), CPU only, one process per repo, a "
            "fresh data folder, the clones made beforehand (the times start after the clone), the model already "
            "downloaded and the page cache warm, at a load average of 7 to 8 (mostly the run itself). A lower "
            "bound for an adopter's first run: the clone and the one-time model download (about 600 MB) are in "
            "no number here. Tokens are what the model sees, counted with the engine's tokenizer on the stored "
            "chunks (header plus text, cut at 1,024). Tokens per second is flat across the five repos while "
            "chunks per second falls with the mean chunk length, so a repo's indexing time in seconds is about "
            "its token count divided by 800. The two numbers marked calculated apply the pooled rate to 1,000 "
            "and to 10,000 chunks; they are not measurements. A read-only token count ran beside the last repo "
            "for about four minutes, and its effect was not measured.",
            first_run,
        ),
        HeadlineSpec(
            "held-out",
            "Held-out: 58 queries, answers recorded 2026-11-12 before any change made from them",
            "final",
            "58 queries written from the projects' issues, documentation indexes and file layouts. The answers were "
            "recorded on 2026-11-12 and graded on 2026-11-13, before any change made from these queries; their "
            "misses have fed ranking work since, so this set is spent for tuning and a later set is the check on "
            "that work. The labels are the hand-written proofs plus one grade from 0 to 3 "
            "by a Sonnet judge on each file that ours, GitHub code search and searchcode returned in their "
            "first ten; a file graded 2 or 3 is relevant. On 2026-11-26, after these numbers were published, Haiku "
            "graded all of those files again and Opus graded 214 of them: this headline keeps Sonnet's labels, and the "
            "held-out-judges headline "
            "gives how the three judges agree and the same scores under the other labels. Sourcegraph was not "
            "measured on this set. GitHub code "
            "search and searchcode look at the upstream HEAD while the labels are at the pinned commit, so a "
            "file they return that did not exist at the pin counts as not relevant (the main rule) or as "
            "relevant (the post-pin upper bound, shown for those two tools only: their score if every such file "
            "were relevant). One query's proof is gone at HEAD, so every score is also given on the 57 queries "
            "whose proofs are all there. Files no judge has graded count as not relevant. The judges graded "
            "each tool's first ten files, so unjudged@10 shows how many files in the ten that nDCG@10 and MRR "
            "read are ungraded, and unjudged@20 how many in the twenty that Recall@20 reads. Grading them could "
            "move any tool's score either way: a relevant file a tool returned raises its own score, and a "
            "relevant file only another tool returned lowers the others', because it joins the relevant set "
            "they are scored against. The robustness figures score the three tools in each of eight "
            "combinations of which tools' unjudged top-20 files are relevant (all of a tool's, or none) and say "
            "in how many ours is first. The judges are Claude models, not people (no person graded a file), and "
            "the three sources of questions are small samples, not rates.",
            tables=(TableSpec(HELD_OUT_SCORE),),
            recorded_on="2026-11-12",
            graded_on="2026-11-13",
        ),
        HeadlineSpec(
            "held-out-judges",
            "Held-out: how three judges agree, and the headline under each judge's labels",
            "final",
            "The first held-out set has 916 query-file pairs. Sonnet and Haiku graded all of them, and Opus graded "
            "214. The grades were assigned by Claude models, not by people. Sonnet graded the pairs on 2026-11-13, "
            "and its grades are the labels the held-out headline uses. Haiku and Opus graded their pairs on "
            "2026-11-26, after the held-out numbers were published. Opus graded the 122 pairs "
            "that Haiku and Sonnet put on different sides of the relevance line (a grade of 2 or 3 is relevant) and a "
            "fixed tenth of all pairs, 103, picked by a hash of the query and the file so that disagreement did not "
            "choose them (11 pairs are in both), so the shares and kappas that involve Opus are computed on that "
            "tenth. Agreement is the share of pairs on the same side of the relevance line and Cohen's kappa on that "
            "line; the share with the same grade from 0 to 3 and the quadratic-weighted kappa are shown too. "
            "Intervals are 95% bootstrap intervals over the pairs (2,000 draws, seed 7). The tenth is small (14 to "
            "26 relevant pairs by judge), so the intervals are wide: Opus puts 7 of its 103 pairs on a different side "
            "of the line from Sonnet and 12 from Haiku. Haiku calls more pairs relevant than Sonnet does (339 against "
            "239 of 916). "
            "Where Haiku and Sonnet differ (122 pairs, chosen because they differ), Opus sided with Sonnet in 95 and "
            "with Haiku in 27. The median of the three is each pair's middle grade where Opus graded it and Sonnet's "
            "grade elsewhere; it makes 16 pairs relevant and 11 not relevant, net +5 of 239. The held-out headline is "
            "scored again under Haiku's labels and under the median with the same scorer, and shown beside the "
            "published numbers, which stay Sonnet's. Under all three, ours leads GitHub code search by at least 0.48 "
            "on Recall@20 and on nDCG@10, and the order of the three tools is the same. The three judges are one "
            "family of models: their agreement does not show a bias they share, and no person graded a pair.",
            tables=(TableSpec(HELD_OUT_JUDGES),),
        ),
        HeadlineSpec(
            "track-b",
            "Track B: 9 cross-repo queries",
            "final",
            "9 cross-repo queries, a sample, not a rate. Each is asked across all the repositories its relevant "
            "files live in. Ours, GitHub code search and Sourcegraph are asked once across the repositories; "
            "searchcode is asked once per repository and its lists are merged by rank. Sourcegraph's query form "
            "was not recorded in full (a rate limit), so its keyword form is scored. The labels are the earlier "
            "judge rounds' grades plus one Sonnet grade for each of 57 more files. unjudged@10 and unjudged@20 "
            "show how many files in each tool's top ten and top twenty no judge graded; they count as not "
            "relevant, and grading them could move any tool's score either way. GitHub code search and "
            "searchcode look at the upstream HEAD while the labels are at the pinned commits, so a file they "
            "return that did not exist at the pin counts as not relevant, and the post-pin upper bound counts "
            "it relevant (their score if every such file were relevant). The project chose the queries.",
            track_b,
            tables=(TableSpec(TRACK_B_SCORE),),
        ),
        HeadlineSpec(
            "agent-level",
            "Agent level, a pilot: 7 cases, one run with the pack and one without",
            "final",
            "A pilot, kept small on purpose: the seven agents of the pack, one case each, run once with the pack and "
            "once without it (14 runs) on claude-sonnet-5-5 (Sonnet 5.5) on 2026-11-13. The pack is the plugin copy "
            "with plugin digest 1f0f69fb7780 and prompts digest d86c3fb91df6 (18 files, 14 prompts), against a "
            "development build of the server and the 14-repository index. The agents' prompts have been edited "
            "since, so a rerun would not give these numbers. Each run is scored by three checks: the citation form "
            "(owner/repo@commit path:line), the licence named, and a judge model's reading, three votes with the "
            "majority deciding. The two receipt checks (the receipt block, the closing line) passed in all seven "
            "runs with the pack and are left out of both arms. A source counts as verified when its commit, file and "
            "line resolve in the pinned clone. Nobody told the agents without the pack the citation form, and none "
            "of them called a corpus tool, so their score shows what the pack changes in the page; it does not show "
            "that a page written without it is wrong. The judge also failed all seven of those pages, and its "
            "rubrics ask for cited sources. Cost is at list price; a user pays it from their own limit. One run per "
            "arm per case and cases the project chose make this a sample, not a rate.",
            tables=(TableSpec(AGENT_LEVEL),),
            model="claude-sonnet-5-5",
        ),
        HeadlineSpec(
            "tokens-per-relevant-hit",
            "Tokens per relevant hit",
            "interim",
            "The page still shows the published figure, recorded before the answer text was compacted (2026-11-12). "
            "The build with compact results returns the same files in the same order on all 124 queries and keeps "
            "99.0% of the query's words in the relevant hits' snippets; it is re-recorded once on the frozen v0.1 "
            "engine at the freeze. Counted in o200k_base tokens, an approximation of Claude's.",
            tokens,
            derived=(
                DerivedSpec(
                    "change in tokens per relevant hit with compact results",
                    "relative_change",
                    "published: ours",
                    "build with compact results: ours",
                ),
                DerivedSpec(
                    "change in tokens per answer with compact results",
                    "relative_change",
                    "published build: ours, tokens per answer",
                    "build with compact results: ours, tokens per answer",
                ),
            ),
        ),
        HeadlineSpec(
            "abstention-controls",
            "Abstention: no-answer controls and the answerable queries that also abstain",
            "interim",
            "Measured on the build with the no_strong_match calibration of 2026-11-12, with the line it ships: every "
            "no-answer control abstains on both indexes, and a few answerable queries abstain with them. The 124 "
            "track A answers are unchanged. Re-measured on the frozen engine.",
            abstention,
        ),
        HeadlineSpec(
            "explore-coverage-purity",
            "corpus_explore: coverage and purity of its approach groups",
            "interim",
            "19 compare problems and 51 mechanism labels (one judge model, the mechanism labeller). The grouping cut "
            "stays at 0.40 because the leave-one-problem-out gain has an interval that reaches zero; the owner decides "
            "at the freeze whether corpus_explore ships in v0.1.",
            explore,
        ),
        HeadlineSpec(
            "agent-pilot-cost",
            "Agent pilot: what one design-explorer answer costs",
            "interim",
            "One case, one run per arm (n=1), the harness's default model, claude-opus-5-5 (read from the same day's "
            "stopped subagent run; the pilot's own result files do not record it), the server a dev build; no "
            "interval can be drawn from one run. The subagent run was stopped by us before it finished, so "
            "it shows effort, not a cost. A user pays this from their own limit.",
            pilot,
            derived=(
                DerivedSpec(
                    "cost with the pack against without", "ratio", "without the pack: cost", "with the pack: cost"
                ),
                DerivedSpec(
                    "cost per cited finding, with the pack",
                    "per_unit",
                    "with the pack: findings cited in the reply",
                    "with the pack: cost",
                ),
            ),
            model="claude-opus-5-5",
        ),
        HeadlineSpec(
            "brief-run-cost",
            "One prior-art brief: what it costs and where the cost goes",
            "interim",
            "One run (n=1) of the shipped prior-art researcher on one question (retrying a failed LLM or HTTP "
            "request) against the 14-repo index, on claude-opus-5-5 (Opus 5.5, from the trace), the server a "
            "dev build; no interval can be drawn from one run. The cost is at list price and is what a user "
            "pays from their own limit. The agent already sent several calls in one turn; most of the cost is "
            "the model thinking, and the page's sources were found well before its last calls. A leaner "
            "definition of the agent is being tested against this one (evals/AB-PRIOR-ART.md); this headline "
            "is the shipped agent's.",
            brief,
            derived=(
                DerivedSpec("cost per cited source", "per_unit", "sources cited", "cost"),
                DerivedSpec("thinking share of the output tokens", "share", "output tokens", "thinking tokens"),
                DerivedSpec("share of the calls after 90% of the sources", "share", "corpus calls", "calls after 90%"),
            ),
            model="claude-opus-5-5",
        ),
        *_model_choice_specs(),
    )


ENGINE_MODEL = "granite-embedding-english-r2"
SMALL_MODEL = "granite-embedding-small-english-r2"
ENGINE_MODEL_NAMED = f"{ENGINE_MODEL} (the engine's model)"
_FUSION = "each model's ranking fused with a BM25 keyword ranking by a convex combination, as the engine does"


def _model_choice_specs() -> tuple[HeadlineSpec, ...]:
    """Why the engine embeds with granite-embedding-english-r2: the smaller and larger models, EmbeddingGemma 2 and
    NightJar-CodeSearch against it, and the CPU speed that favours the smaller one. Every comparison stays inside one
    label state, because the bake-off's tables were scored on different labels."""

    def rows(path: str, who: str, key: str, names: Mapping[str, str], unit: str = "fraction") -> tuple[MetricSpec, ...]:
        return tuple(MetricSpec(f"{who}: {label}", path, f"/{key}/{field}", unit) for field, label in names.items())

    scores = {"ndcg@10": "nDCG@10", "ndcg@5": "nDCG@5", "recall@20": "Recall@20"}
    ranking = (
        *rows(MODEL_RANKING, ENGINE_MODEL_NAMED, "arms/granite-r2", scores),
        *rows(MODEL_RANKING, SMALL_MODEL, "arms/granite-small-r2", scores),
        *rows(MODEL_RANKING, "Qwen3-Embedding-0.6B", "arms/qwen3-0.6b", {"ndcg@10": "nDCG@10"}),
        *rows(MODEL_RANKING, "papr-embed-code-1-0.6b", "arms/papr-code-1-0.6b", {"ndcg@10": "nDCG@10"}),
        MetricSpec("queries scored", MODEL_RANKING, "/queries", "count"),
        MetricSpec("chunks fetched per query", MODEL_RANKING, "/chunks_per_query", "count"),
    )
    gemma_scores = {"ndcg@10": "nDCG@10", "recall@20": "Recall@20", "turkish ndcg@10": "Turkish queries nDCG@10"}
    gemma = (
        *rows(MODEL_GEMMA, ENGINE_MODEL, "arms/granite-r2", gemma_scores),
        *rows(MODEL_GEMMA, "EmbeddingGemma 2", "arms/embeddinggemma-2", gemma_scores),
    )
    merged = {"ndcg@10": "nDCG@10", "recall@20": "Recall@20"}
    graded = {"judged_share_top5": "share of its top five files a judge graded"}
    night = "NightJar-CodeSearch"
    nightjar = (
        *rows(MODEL_NIGHTJAR, ENGINE_MODEL, "merged/granite-r2", merged),
        *rows(MODEL_NIGHTJAR, ENGINE_MODEL, "merged/granite-r2", graded, "percent0"),
        *rows(MODEL_NIGHTJAR, night, "merged/nightjar-codesearch", merged),
        *rows(MODEL_NIGHTJAR, night, "merged/nightjar-codesearch", graded, "percent0"),
        MetricSpec(
            f"{ENGINE_MODEL}: nDCG@10 on the hand-read proofs alone",
            MODEL_NIGHTJAR,
            "/proofs_only/granite-r2/ndcg@10",
            "fraction",
        ),
        MetricSpec(
            f"{night}: nDCG@10 on the hand-read proofs alone",
            MODEL_NIGHTJAR,
            "/proofs_only/nightjar-codesearch/ndcg@10",
            "fraction",
        ),
        MetricSpec(
            f"{night}: embedding speed on MPS (chunks/s)", MODEL_NIGHTJAR, "/nightjar_wins/mps_chunks_per_s", "decimal1"
        ),
        MetricSpec(f"{night}: abstention AUC", MODEL_NIGHTJAR, "/nightjar_wins/abstention_auc", "decimal2"),
        MetricSpec(
            f"{ENGINE_MODEL}: abstention AUC", MODEL_NIGHTJAR, "/nightjar_wins/granite_r2_abstention_auc", "decimal2"
        ),
        MetricSpec("chunks fetched per query", MODEL_NIGHTJAR, "/chunks_fetched", "count"),
    )
    rates = (
        MetricSpec(f"{SMALL_MODEL}: chunks per second", MODEL_RATES, "/arms/granite-small-r2/chunks_per_s", "decimal2"),
        MetricSpec(f"{ENGINE_MODEL}: chunks per second", MODEL_RATES, "/arms/granite-r2/chunks_per_s", "decimal2"),
        MetricSpec("chunks in the sample", MODEL_RATES, "/sample_chunks", "count"),
        MetricSpec("batch size", MODEL_RATES, "/batch", "count"),
    )
    return (
        HeadlineSpec(
            "model-choice-ranking",
            "Embedding model choice: the engine's model against a smaller one and two larger ones",
            "final",
            f"The engine embeds with {ENGINE_MODEL}. Here it stands against {SMALL_MODEL}, the smaller model of the "
            f"same family, and against two larger models, with {_FUSION}. They are scored on the bake-off's own "
            "queries and labels (the hand-written proofs plus the judges' grades, a file counting as relevant at "
            "median grade 2 or more) as they stood when the grades were merged: the queries scored and the chunks "
            "fetched per query are shown below. These are not the benchmark's 124 queries and final labels, where the"
            " engine scores differently, so no number here compares with the benchmark's tables: compare the four "
            "models with each other only. nDCG@10 and nDCG@5 read the order of the files and Recall@20 whether a "
            "relevant file is in the first twenty. The smaller model's Recall@20 is slightly higher than the engine's"
            " model's: it finds as many relevant files and ranks them lower. Files no judge graded count as not "
            "relevant; the engine's model's top five files were all graded and the smaller model's nearly all, so the"
            " smaller model's true score is not lower than shown. "
            "Measured once, and the judges are language models, not people.",
            ranking,
        ),
        HeadlineSpec(
            "model-choice-gemma",
            "Embedding model choice: EmbeddingGemma 2 against the engine's model",
            "final",
            f"EmbeddingGemma 2 (google/embeddinggemma-2) against {ENGINE_MODEL}, with {_FUSION}, on the bake-off's "
            "gate queries and its judged labels of 2026-11-02. These labels are not the ones of the table above, and "
            "they are not the benchmark's final labels: compare the two models here with each other only. "
            "EmbeddingGemma 2 scored lower on nDCG@10 and on Recall@20, and it is far ahead on the Turkish queries: "
            "that is its one lead. The engine is built for English queries and Turkish ones are translated before "
            "they reach it. Read from the score table the run printed, whose figures are rounded to three decimals; "
            "measured once.",
            gemma,
        ),
        HeadlineSpec(
            "model-choice-nightjar",
            "Embedding model choice: NightJar-CodeSearch against the engine's model",
            "interim",
            f"NightJar-CodeSearch (Shuu12121/NightJar-CodeSearch-Embedding) against {ENGINE_MODEL}, with {_FUSION}, on "
            "the bake-off's gate queries with the chunks fetched per query shown below (the first table of this model "
            "choice fetched fewer, so the engine's model's Recall@20 differs a little between them). Two label "
            "states are shown and never mixed: the merged labels (the judges' grades with the proofs) and the "
            "hand-read proofs alone, which are the same for every model. The merged labels undercount NightJar, "
            "because a smaller share of its top five files was graded than of the engine's model's; it also scores "
            "lower on the proofs alone, so the result does not hang on that. NightJar is faster to embed (on MPS, "
            "Apple's GPU path, which the CPU speeds of this model choice do not compare with) and abstains better "
            "(the area under the curve of its top hit's score on the queries with no answer); neither outweighs "
            "the lower ranking. These figures are recorded in the bake-off's notes (the two tables are copied into "
            "eval/benchmark/model-choice-notes.md) and no score report for them was kept, so the status is interim.",
            nightjar,
        ),
        HeadlineSpec(
            "model-choice-cpu-rates",
            "Embedding model choice: CPU embedding speed of the two granite models",
            "interim",
            "Measured once, on one Apple Mac with the CPU only and nothing else running, with PyTorch in fp32 on a "
            "sample of chunks of up to 2,048 tokens, at the batch size shown. The engine itself embeds through ONNX "
            "Runtime, not PyTorch, and on this Mac ONNX Runtime was slower than PyTorch in the bake-off's other "
            "measurements, so no number here says how long the engine's first index takes (the first-run headline "
            "does) and the ratio is the two models' speed under one runtime, not a promise of a shorter first index. "
            "The run's own log was not kept: the figures are the ones the bake-off's notes recorded the same day (the "
            "table is copied into eval/benchmark/model-choice-notes.md), so the status is interim until the run is "
            "repeated.",
            rates,
            derived=(
                DerivedSpec(
                    "the smaller model's speed against the engine's model's",
                    "ratio",
                    f"{ENGINE_MODEL}: chunks per second",
                    f"{SMALL_MODEL}: chunks per second",
                ),
            ),
        ),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.credibility",
        description="publish the credibility kit from the reports, or check the published files",
    )
    parser.add_argument("--root", type=Path, default=Path("."), help="the engine folder everything is relative to")
    parser.add_argument("--out", type=Path, default=Path(KIT), help="the kit; its markdown view is written beside it")
    parser.add_argument(
        "--readme", type=Path, default=Path(README), help="the README whose generated blocks are rewritten"
    )
    parser.add_argument("--check", action="store_true", help="verify the published files from the tracked sources only")
    parser.add_argument(
        "--refresh-held-out-judges-only",
        action="store_true",
        help="refresh only Set 1 judge data; preserve other headlines",
    )
    parser.add_argument(
        "--against-origins", action="store_true", help="with --check: also compare the copies with the reports"
    )
    args = parser.parse_args(argv)
    if args.refresh_held_out_judges_only and (args.check or args.against_origins or args.readme != Path(README)):
        parser.error("scoped refresh cannot be combined with checks or a custom README")
    try:
        if args.refresh_held_out_judges_only:
            document = refresh_held_out_judges_only(args.root, args.out, SOURCE_DIR)
            print(f"{args.out}: refreshed held-out-judges only; other headlines preserved")
            return 0
        if args.check:
            problems = check_published(
                args.root,
                args.out,
                args.readme,
                SOURCE_DIR,
                specs=default_specs(args.root),
                required=README_BLOCKS,
                readme_rows=README_ROWS,
            )
            if args.against_origins:
                problems += stale_sources(args.root, default_sources(args.root), SOURCE_DIR)
            for problem in problems:
                print(f"corpus: {problem}", file=sys.stderr)
            print(f"{args.out}: {'every number traces to its source' if not problems else f'{len(problems)} problems'}")
            return 1 if problems else 0
        sources = default_sources(args.root)
        document = publish(
            args.root,
            default_specs,
            sources,
            kit=args.out,
            readme=args.readme,
            dest=SOURCE_DIR,
            blocks=README_BLOCKS,
            readme_rows=README_ROWS,
        )
    except (CredibilityError, OSError, ValueError) as exc:
        print(f"corpus: {exc}", file=sys.stderr)
        return 1
    numbers = sum(len(h["metrics"]) + len(h["derived"]) for h in document["headlines"])
    print(
        f"{len(document['headlines'])} headlines, {numbers} numbers -> {args.out}, its markdown view, "
        f"{len(sources)} tracked sources in {SOURCE_DIR} and {len(README_BLOCKS)} blocks of {args.readme}; "
        f"the site file {Path(args.out).with_name(SITE_NAME)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

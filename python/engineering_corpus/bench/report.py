"""The benchmark report: one table per track, tools as rows, each tool on its better query form, with the
per-stratum scores beside the means (no stratum hides in an average), written as JSON the site renders and as
Markdown.

Only rankings, metrics and token counts are published: the recorded answers hold third-party code and stay local.
Everything is scored from the recorded answers (`bench/run.py`), so a report can be rebuilt with no call to any tool.
"""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from engineering_corpus.bench.frozen import manifest_digest
from engineering_corpus.bench.pool import ARMS, DEFAULT_QUERIES, POOL_DEPTH
from engineering_corpus.bench.public import GITHUB, SEARCHCODE, SOURCEGRAPH, TRACK_B_METHOD, run_public
from engineering_corpus.bench.run import TOKENIZER, UNLABELLED, ToolReport, merged_queries, run_ours
from engineering_corpus.bench.store import ReplayError
from engineering_corpus.bench.tools import OURS, track_a, track_b
from engineering_corpus.evaluate import METRICS

SCHEMA = 1
# The forms in the order the benchmark asks them; a tie keeps the first.
FORMS = ("keywords", "query")
# Ours first, then the public tools alphabetically: never ordered by score.
TOOL_ORDER = (OURS, GITHUB, SEARCHCODE, SOURCEGRAPH)
TITLES = {
    "A": "Repo-scoped: each query is asked in the repo its relevant files live in",
    "B": "Cross-repo: each query is asked across all the repos its relevant files live in",
}
# How the table was made, in the file itself: the PM confirmed the form rule on 2026-11-11.
METHOD = (
    "Each tool is scored on the query form that answered the most queries; ties break on Recall@20, then nDCG@10, "
    "then MRR (recall before precision). A form that lost queries to errors does not win on the queries it "
    "was left with.",
    "Rows: ours first, then the public tools alphabetically; never ordered by score.",
    "Recall@20, nDCG@10 and MRR are computed per file with ranx, as `corpus eval` does, over the queries a tool "
    "answered; an error is never counted as zero. A file is relevant when it is a proof or a judge graded it 2 or "
    "3.",
    "Judges: the labels of the bake-off's earlier rounds are Sonnet's grades (Haiku's where only Haiku graded a pair; "
    "Sonnet's grade where both graded), with no Opus round, so they are not the three-model median the bake-off "
    f"planned. This benchmark round's new pairs are graded by one judge, Sonnet, on the first {POOL_DEPTH} files of "
    "every tool's answer. Pairs already graded keep their grades.",
    "Latency is each request's round trip from the machine that ran the benchmark: ours is a local stdio server and "
    "the others are reached over the network, so it is not a like-for-like speed comparison.",
)


def file_names(track: str) -> tuple[str, str]:
    """The JSON and the Markdown file of a track: `benchmark-track-a.json` and `.md`, and the same for track B."""
    return f"benchmark-track-{track.lower()}.json", f"benchmark-track-{track.lower()}.md"


TABLE_HEADER = (
    "| Tool | Form | Answered | Recall@20 | nDCG@10 | MRR | Unjudged@10 | p50 / p95 (ms) | Tokens per relevant hit |"
)


def better_form(forms: Mapping[str, ToolReport]) -> str:
    """The form a tool is scored on: the one that answered most queries (a form that lost queries to errors must not win
    on the rest), then Recall@20, nDCG@10 and MRR (recall before precision). A tie keeps the order asked."""

    def key(form: str) -> tuple[int, float, float, float]:
        metrics = forms[form].metrics or {}
        return (forms[form].answered, *(metrics.get(name, -1.0) for name in METRICS))

    return max(sorted(forms, key=FORMS.index), key=key)


def _scores(metrics: Mapping[str, float] | None) -> dict[str, float | None]:
    return {name: (metrics[name] if metrics else None) for name in METRICS}


def _row(tool: str, forms: Mapping[str, ToolReport]) -> dict[str, object]:
    form = better_form(forms)
    chosen = forms[form]
    return {
        "tool": tool,
        "form": form,
        "queries": chosen.queries,
        "answered": chosen.answered,
        "errors": chosen.errors,
        "partial": chosen.errors > 0,
        "metrics": chosen.metrics,
        "unjudged_at_10": chosen.unjudged_at_10,
        "latency_p50_ms": chosen.latency_p50_ms,
        "latency_p95_ms": chosen.latency_p95_ms,
        "tokens_per_relevant_hit": chosen.tokens_per_relevant_hit,
        "strata": {
            name: {"queries": s.queries, "answered": s.answered, **_scores(s.metrics)}
            for name, s in chosen.strata.items()
        },
        "other_forms": {
            other: {"answered": r.answered, "errors": r.errors, **_scores(r.metrics)}
            for other, r in forms.items()
            if other != form
        },
    }


def _asked(rows: Sequence[Mapping[str, object]]) -> dict[str, str]:
    """How each tool of track B was asked, from the code's own table: ours searches several repos at once."""
    return {str(row["tool"]): TRACK_B_METHOD.get(str(row["tool"]), "native") for row in rows}


def _notes(rows: Sequence[Mapping[str, object]], skipped: Sequence[str], track: str, queries: int) -> list[str]:
    notes: list[str] = []
    if any(float(str(row["unjudged_at_10"])) > 0 for row in rows):
        notes.append(
            "Files a tool returned that are not judged yet count as not relevant, so grading them could move any "
            "tool's score either way: a relevant file a tool returned raises its own score, and one that only "
            "another tool returned lowers the others' (Unjudged@10 is the share of its top ten with no grade)."
        )
    for row in rows:
        if row["partial"]:
            notes.append(
                f"{row['tool']} answered {row['answered']} of {row['queries']} queries ({row['form']}); the rest ended "
                "in errors and are not scored as zero, so its row covers fewer queries than the others."
            )
    if skipped:
        notes.append("Not in the table because their answers are not recorded in full: " + ", ".join(skipped) + ".")
    notes.append(
        f"Only the first {POOL_DEPTH} files of each answer were judged: a file ranked {POOL_DEPTH + 1} to 20 "
        f"that no earlier round graded counts as not relevant, so grading ranks {POOL_DEPTH + 1} to 20 could move "
        "any tool's Recall@20 either way."
    )
    if track == "A":
        notes.append(
            "Track A asks each tool in the repo its answer lives in; the cross-repo queries are scored apart, "
            "as track B."
        )
    else:
        notes.append(
            f"Track B has {queries} queries, so a stratum holds a handful: read the means as a sample, and the "
            "per-stratum cells as counts, not rates."
        )
        notes.append(
            "How each tool was asked: "
            + ", ".join(f"{tool}: {how}" for tool, how in _asked(rows).items())
            + ". Native is one request across all the query's repos; round-robin is one request per repo, merged by "
            "rank (a tool that searches one repo at a time)."
        )
    notes.append(
        f"Tokens per relevant hit counts the answer as an agent reads it, in {TOKENIZER} tokens (an approximation of "
        "Claude's); n/a where a tool has no agent-facing answer."
    )
    return notes


def build(
    arms: Mapping[str, Mapping[str, ToolReport]],
    strata: Mapping[str, int],
    generated: str,
    *,
    skipped: Sequence[str],
    inputs: str | None = None,
    track: str = "A",
) -> dict[str, Any]:
    """The report of one track as data for the site, a row per tool on its better form, notes that state the limits;
    track B also says how each tool was asked. `inputs` is the digest of the frozen inputs it was made from
    (`bench/frozen.py`), None when nothing is frozen."""
    ordered = sorted(arms, key=lambda tool: (TOOL_ORDER.index(tool) if tool in TOOL_ORDER else len(TOOL_ORDER), tool))
    rows = [_row(tool, arms[tool]) for tool in ordered]
    queries = max((r.queries for forms in arms.values() for r in forms.values()), default=0)
    table: dict[str, Any] = {
        "id": track,
        "title": TITLES[track],
        "queries": queries,
        "strata": dict(strata),
        "tools": rows,
    }
    if track == "B":
        table["asked"] = _asked(rows)
    return {
        "schema": SCHEMA,
        "benchmark": "public head-to-head",
        "generated": generated,
        "inputs": inputs,
        "tokenizer": TOKENIZER,
        "tracks": [table],
        "method": list(METHOD),
        "notes": _notes(rows, skipped, track, queries),
    }


def _fmt(value: object, spec: str = ".3f") -> str:
    return "-" if value is None else format(float(str(value)), spec)


def _cell(stratum: Mapping[str, object]) -> str:
    answered, queries = int(str(stratum["answered"])), int(str(stratum["queries"]))
    if answered == 0:
        return f"- (0/{queries})"
    score = _fmt(stratum["recall@20"])
    return score if answered == queries else f"{score} ({answered}/{queries})"


def render_markdown(data: Mapping[str, Any]) -> str:
    """Tables for people: the means, the strata, and both query forms of each tool."""
    [track] = data["tracks"]
    rows: list[dict[str, object]] = track["tools"]
    lines = [
        f"# Benchmark, track {track['id']}",
        "",
        f"{track['title']}. {track['queries']} queries; generated {data['generated']}; each tool on its better form.",
        "",
        *(
            [f"How each tool was asked: {', '.join(f'{tool}: {how}' for tool, how in track['asked'].items())}.", ""]
            if "asked" in track
            else []
        ),
        TABLE_HEADER,
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        metrics = row["metrics"] or {}
        answered = f"{row['answered']}/{row['queries']}" + (" (partial)" if row["partial"] else "")
        latency = f"{_fmt(row['latency_p50_ms'], ',.0f')} / {_fmt(row['latency_p95_ms'], ',.0f')}"
        tokens = "n/a" if row["tokens_per_relevant_hit"] is None else _fmt(row["tokens_per_relevant_hit"], ",.0f")
        lines.append(
            f"| {row['tool']} | {row['form']} | {answered} | {_fmt(metrics.get('recall@20'))} | "
            f"{_fmt(metrics.get('ndcg@10'))} | {_fmt(metrics.get('mrr'))} | {_fmt(row['unjudged_at_10'], '.2f')} | "
            f"{latency} | {tokens} |"
        )
    names = list(track["strata"])
    lines += [
        "",
        "## Recall@20 by stratum",
        "",
        "| Tool | " + " | ".join(f"{name} ({track['strata'][name]})" for name in names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for row in rows:
        cells = [_cell(row["strata"][name]) if name in row["strata"] else "-" for name in names]
        lines.append(f"| {row['tool']} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "## Both query forms",
        "",
        "| Tool | Form | Answered | Recall@20 | nDCG@10 | MRR |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        forms = {row["form"]: {"answered": row["answered"], **(row["metrics"] or {})}, **row["other_forms"]}
        for form in sorted(forms, key=FORMS.index):
            f = forms[form]
            lines.append(
                f"| {row['tool']} | {form} | {f['answered']}/{row['queries']} | {_fmt(f.get('recall@20'))} | "
                f"{_fmt(f.get('ndcg@10'))} | {_fmt(f.get('mrr'))} |"
            )
    lines += ["", "## Method", ""] + [f"- {item}" for item in data["method"]]
    frozen_inputs = data.get("inputs")
    lines += [
        "",
        "## Inputs",
        "",
        f"Made from the frozen inputs `{frozen_inputs}` (`eval/benchmark/manifest.json`)."
        if frozen_inputs
        else "The benchmark's inputs were not frozen when this report was made.",
    ]
    lines += ["", "## Notes", ""] + [f"- {note}" for note in data["notes"]]
    return "\n".join(lines) + "\n"


def collect_arms(
    queries_paths: Sequence[Path], judged_path: Path | None, store_dir: Path, pins_path: Path, *, track: str = "A"
) -> tuple[dict[str, dict[str, ToolReport]], list[str]]:
    """Each tool's report per form on `track`, scored from the store; an arm not recorded in full is named, not
    scored."""
    arms: dict[str, dict[str, ToolReport]] = {}
    skipped: list[str] = []
    for tool, form in ARMS:
        try:
            if tool == OURS:
                result = run_ours(
                    queries_paths, judged_path, store_dir, store_dir, record_missing=False, refresh=False, track=track
                )
            else:
                result = run_public(
                    tool,
                    queries_paths,
                    judged_path,
                    store_dir,
                    form=form,
                    pins_path=pins_path,
                    record_missing=False,
                    refresh=False,
                    token=None,
                    track=track,
                )
        except ReplayError as exc:
            if exc.kind != "missing":
                raise
            skipped.append(f"{tool} ({form})")
            continue
        arms.setdefault(tool, {})[form] = result
    return arms, skipped


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.report",
        description="the benchmark report: JSON for the site and Markdown, scored from the recorded answers",
    )
    parser.add_argument("--store", type=Path, required=True, help="the recorded answers (corpus bench --store)")
    parser.add_argument("--queries", type=Path, action="append", help="query files, as corpus bench reads them")
    parser.add_argument("--pins", type=Path, default=Path("bakeoff/corpus.toml"), help="pinned commits (Sourcegraph)")
    parser.add_argument("--judged", type=Path, help="the judge's grades, {query id: {file: 0-3}}")
    parser.add_argument(
        "--out-dir",
        type=Path,
        required=True,
        help="where each track's JSON and Markdown go (benchmark-track-a.*; benchmark-track-b.* once recorded)",
    )
    parser.add_argument(
        "--root", type=Path, default=Path("."), help="the repo folder, for the frozen manifest's digest"
    )
    args = parser.parse_args(argv)
    paths = args.queries or DEFAULT_QUERIES
    generated = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    inputs = manifest_digest(args.root)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for track, chosen in (("A", track_a), ("B", track_b)):
        strata = Counter(q.stratum or UNLABELLED for q in chosen(merged_queries(paths)))
        try:
            arms, skipped = collect_arms(paths, args.judged, args.store, args.pins, track=track)
        except (ReplayError, ValueError) as exc:
            print(f"corpus: {exc}", file=sys.stderr)
            return 1
        if track == "B" and not any(r.queries for forms in arms.values() for r in forms.values()):
            print("track B: nothing recorded, not written")
            continue
        data = build(arms, dict(sorted(strata.items())), generated, skipped=skipped, inputs=inputs, track=track)
        json_name, markdown_name = file_names(track)
        (args.out_dir / json_name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        (args.out_dir / markdown_name).write_text(render_markdown(data), encoding="utf-8")
        print(
            f"wrote {args.out_dir / json_name} and {args.out_dir / markdown_name}: "
            f"{len(arms)} tools, skipped {skipped or 'none'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Where our track A answers miss, as a per-query list that feeds the next ranking brief.

For every query whose answer misses a relevant file in its top 20, or whose nDCG@10 is below 0.8, the list names the
stratum, each missed file with its grade and its rank, the non-relevant files ranked above it, and a cause class.

Two steps, so the analysis replays without a model:
    record: asks the engine for each track A query, scoped to the query's repository as the benchmark asked it, for the
            100 chunks the server fetches (`CHUNKS_PER_QUERY`). The engine refuses more (`k must be between 1 and 100`),
            so how far down the fused list of 400 a file sits cannot be seen; the 100 chunks collapse to a few dozen
            files, so a file can still rank below 20.
    report: reads that list, the recorded answers (to check it reproduces them), the final labels and the bake-off
            export, and writes `misses.json` and `misses.md`.

A file's rank is its place in the file ranking of those chunks (best chunk plus 0.2 x the second). "Not in the
first 100 chunks" means no chunk of it is among the 100 the server fetches.

The cause classes are rules over what can be seen, so each file's list of flags is reproducible; the first flag that
applies, in this order, is its cause. All flags are kept, and counted too.
- test file / docs file: the file's kind (`roles.kind_of`) when the query does not ask for tests or docs;
- file role: a config, example or agent-instruction file;
- other language: a source file whose language differs from the one most of the answer's top ten shares (at least 6
  of 10);
- identifier split: half or more of the query words that occur in the file occur only glued inside longer
  identifiers (`VerifySignature`), never as whole words;
- chunk boundary: no single chunk holds more than half of the query words the file holds;
- fusion: one of the two lists (dense, keyword) ranked a chunk of it in its top 20, yet the fused file ranks below 20;
- depth: ranked 21 or lower among the files of the 100 chunks, with none of the above;
- ranked low: ranked 4 to 20 (a query that missed nothing but whose nDCG@10 is below 0.8);
- not retrieved: no chunk of it among the 100 the server fetches.
Not decided here: why a class applies (the file kind describes the file, it does not prove the engine demoted it).
"""

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engineering_corpus.bench.forms import STOPWORDS
from engineering_corpus.bench.pool import DEFAULT_QUERIES
from engineering_corpus.bench.run import load_judged, merged_queries
from engineering_corpus.bench.score import labels
from engineering_corpus.bench.tools import scope_of, track_a
from engineering_corpus.bench.validity import OURS_ARM
from engineering_corpus.evaluate import CHUNKS_PER_QUERY, SeedQuery, file_score
from engineering_corpus.roles import kind_of

SERVED_CHUNKS = CHUNKS_PER_QUERY
CUTOFF = 20
LOW_RANK_FROM = 4
NDCG_FLOOR = 0.8
ABOVE_SHOWN = 10
DOMINANT_SHARE = 0.6
TEST_WORDS = frozenset({"test", "tests", "testing", "spec", "specs", "fixture", "fixtures", "mock", "mocks"})
DOCS_WORDS = frozenset({"doc", "docs", "documentation", "readme", "guide", "tutorial", "changelog"})
OTHER_ROLES = frozenset({"config", "example", "agent-instructions"})
# Kinds whose language is a programming language: prose and config files carry a markup language of their own.
CODE_ROLES = frozenset({"implementation", "test", "example"})
ORDER = (
    "test file",
    "docs file",
    "file role",
    "other language",
    "identifier split",
    "chunk boundary",
    "fusion",
    "depth",
    "ranked low",
    "not retrieved",
)
_WORD = re.compile(r"[a-z0-9]+")

SearchFn = Callable[[str, int, list[str] | None], Sequence[Any]]


@dataclass(frozen=True, slots=True)
class FileRow:
    doc: str
    score: float
    dense_rank: int | None
    keyword_rank: int | None
    chunks: int


@dataclass(frozen=True, slots=True)
class FileFacts:
    role: str
    language: str | None
    text: str | None
    chunk_texts: tuple[str, ...]


def file_table(hits: Sequence[Mapping[str, Any]]) -> list[FileRow]:
    """The files of a chunk list, best first: each scored by its best chunk plus 0.2 x its second, with the best
    rank either list (dense, keyword) gave one of its chunks. Ties keep the order of first appearance."""
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for hit in hits:
        groups[f"{hit['repo']}/{hit['path']}"].append(hit)
    rows = []
    for doc, group in groups.items():
        dense = [h["dense_rank"] for h in group if h["dense_rank"] is not None]
        keyword = [h["keyword_rank"] for h in group if h["keyword_rank"] is not None]
        rows.append(
            FileRow(
                doc,
                file_score(sorted((float(h["score"]) for h in group), reverse=True)),
                min(dense, default=None),
                min(keyword, default=None),
                len(group),
            )
        )
    return sorted(rows, key=lambda row: -row.score)


def words_of(query: str) -> list[str]:
    """The query's content words, lower case, in order, once each (words of under three letters and function words
    dropped, as the keyword form does)."""
    seen: dict[str, None] = {}
    for word in _WORD.findall(query.lower()):
        if len(word) >= 3 and word not in STOPWORDS:
            seen.setdefault(word)
    return list(seen)


def causes(
    words: Sequence[str],
    facts: FileFacts,
    row: FileRow | None,
    rank: int | None,
    dominant: str | None,
) -> list[str]:
    """The flags that apply to a relevant file the answer missed or ranked low, in `ORDER`. `rank` is its place in the
    file ranking of the 100 chunks; None when no chunk of it is among them."""
    asked = set(words)
    out: list[str] = []
    if facts.role == "test" and not asked & TEST_WORDS:
        out.append("test file")
    if facts.role == "docs" and not asked & DOCS_WORDS:
        out.append("docs file")
    if facts.role in OTHER_ROLES:
        out.append("file role")
    if dominant and facts.language and facts.language != dominant and facts.role in CODE_ROLES:
        out.append("other language")
    text = (facts.text or "").lower()
    present = [w for w in words if w in text]
    if present:
        glued = [w for w in present if not re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", text)]
        if glued and len(glued) * 2 >= len(present):
            out.append("identifier split")
        if len(facts.chunk_texts) >= 2 and len(present) >= 2:
            best = max(sum(1 for w in present if w in chunk.lower()) for chunk in facts.chunk_texts)
            if best * 2 <= len(present):
                out.append("chunk boundary")
    lists = [r for r in (row.dense_rank, row.keyword_rank) if r is not None] if row else []
    if rank is not None and rank > CUTOFF and lists and min(lists) <= CUTOFF:
        out.append("fusion")
    if rank is None:
        out.append("not retrieved")
    elif rank > CUTOFF:
        out.append("depth")
    elif rank >= LOW_RANK_FROM:
        out.append("ranked low")
    return out


def _ndcg_at_10(ranked: Sequence[str], relevant: set[str]) -> float:
    dcg = sum(1 / math.log2(i + 2) for i, doc in enumerate(ranked[:10]) if doc in relevant)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(relevant), 10)))
    return dcg / ideal if ideal else 0.0


def _dominant_language(top: Sequence[str], facts_of: Callable[[str], FileFacts]) -> str | None:
    languages = [lang for lang in (facts_of(doc).language for doc in top[:10]) if lang]
    if len(languages) < 5:
        return None
    language, count = Counter(languages).most_common(1)[0]
    return language if count / len(languages) >= DOMINANT_SHARE else None


def analyse(
    queries: Sequence[SeedQuery],
    *,
    served: Mapping[str, Sequence[str]],
    deep: Mapping[str, Sequence[FileRow]],
    judged: Mapping[str, Mapping[str, int]],
    facts_of: Callable[[str], FileFacts],
) -> list[dict[str, Any]]:
    """The listed queries: those with a relevant file missing from the served top 20, or an nDCG@10 under 0.8. `deep`
    holds each query's files ranked over all of the 100 chunks (`served` only the top 20 the answer returned)."""
    relevant = labels(queries, judged, scope_of)
    out: list[dict[str, Any]] = []
    for q in queries:
        rel = relevant[q.id]
        ranked = list(served.get(q.id, ()))
        served_rank = {doc: i + 1 for i, doc in enumerate(ranked) if i < CUTOFF}
        deep_files = [row.doc for row in deep.get(q.id, ())]
        deep_rank = {doc: i + 1 for i, doc in enumerate(deep_files)}
        rows = {row.doc: row for row in deep.get(q.id, ())}
        ndcg = _ndcg_at_10(ranked, rel)
        found = sum(1 for doc in rel if doc in served_rank)
        missed = sorted((d for d in rel if d not in served_rank), key=lambda d: (deep_rank.get(d, 10**9), d))
        reasons = (["missed"] if missed else []) + (["ndcg@10 below 0.8"] if ndcg < NDCG_FLOOR else [])
        if not reasons:
            continue
        lowest = max((d for d in rel if d in served_rank), key=lambda d: served_rank[d], default=None)
        targets = missed or ([lowest] if lowest else [])
        dominant = _dominant_language(ranked, facts_of)
        words = words_of(q.query)
        grades = judged.get(q.id, {})
        listed = []
        for doc in sorted(rel, key=lambda d: (served_rank.get(d, 10**9), deep_rank.get(d, 10**9), d)):
            item: dict[str, Any] = {
                "file": doc,
                "grade": "proof" if doc in q.relevant else grades.get(doc),
                "served_rank": served_rank.get(doc),
                "deep_rank": deep_rank.get(doc),
                "target": doc in targets,
                "flags": [],
                "cause": None,
                "above": [],
                "above_count": 0,
            }
            facts = facts_of(doc)
            item["role"], item["language"] = facts.role, facts.language
            if doc in targets:
                rank = served_rank.get(doc) or deep_rank.get(doc)
                flags = causes(words, facts, rows.get(doc), rank, dominant)
                item["flags"] = flags
                item["cause"] = flags[0] if flags else "other"
                order = deep_files if doc not in served_rank and doc in deep_rank else ranked
                stop = (deep_rank.get(doc) if doc not in served_rank else served_rank[doc]) or len(order) + 1
                above = [d for d in order[: stop - 1] if d not in rel]
                item["above_count"] = len(above)
                item["above"] = [
                    {"file": d, "role": facts_of(d).role, "grade": grades.get(d)} for d in above[:ABOVE_SHOWN]
                ]
            listed.append(item)
        out.append(
            {
                "id": q.id,
                "stratum": q.stratum,
                "query": q.query,
                "ndcg@10": round(ndcg, 4),
                "recall@20": round(found / len(rel), 4) if rel else 0.0,
                "answer_files": len(ranked),
                "reasons": reasons,
                "relevant": listed,
            }
        )
    return out


def count_causes(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """How many listed files each cause class holds (its first flag), how many carry each flag at all, and the same
    first-flag counts by stratum. Only the files the list marks as targets are counted."""
    primary: Counter[str] = Counter()
    anyflag: Counter[str] = Counter()
    by_stratum: dict[str, Counter[str]] = defaultdict(Counter)
    for entry in entries:
        for item in entry["relevant"]:
            if not item["target"]:
                continue
            primary[item["cause"]] += 1
            anyflag.update(item["flags"])
            by_stratum[entry["stratum"]][item["cause"]] += 1
    return {
        "primary": dict(primary),
        "any_flag": dict(anyflag),
        "by_stratum": {stratum: dict(counts) for stratum, counts in by_stratum.items()},
    }


def _compact(hit: Any) -> dict[str, Any]:
    return {
        "repo": hit.repo,
        "path": hit.path,
        "start_line": hit.start_line,
        "end_line": hit.end_line,
        "score": hit.score,
        "dense_rank": hit.dense_rank,
        "keyword_rank": hit.keyword_rank,
        "language": hit.language,
    }


def record(queries: Sequence[SeedQuery], search: SearchFn, out: Path) -> None:
    """Ask the engine each query, scoped to its repository, for the 100 chunks the server fetches."""
    saved: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for q in queries:
        saved[q.id] = {"hits": [_compact(h) for h in search(q.query, SERVED_CHUNKS, scope_of(q))]}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")


def _export_facts(export: Path) -> Callable[[str], FileFacts]:
    files: dict[str, dict[str, Any]] = {}
    for line in (export / "files.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        files[f"{row['repo']}/{row['path']}"] = row
    chunks: dict[str, list[str]] = defaultdict(list)
    for line in (export / "chunks.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        chunks[f"{row['repo']}/{row['path']}"].append(str(row["text"]))

    def facts_of(doc: str) -> FileFacts:
        row = files.get(doc)
        path = doc.split("/", 3)[3] if doc.count("/") >= 3 else doc
        return FileFacts(
            role=kind_of(path),
            language=row.get("language") if row else None,
            text=row.get("text") if row else None,
            chunk_texts=tuple(chunks.get(doc, ())),
        )

    return facts_of


def _markdown(result: Mapping[str, Any]) -> str:
    counts, parity = result["counts"], result["parity"]
    lines = [
        "# Where our track A answers miss",
        "",
        f"{result['listed']} of {result['queries_total']} queries are listed (a relevant file missing from the top "
        f"20, or nDCG@10 below 0.8). The served list reproduces the recorded answers' top 20 for "
        f"{parity['same_top_20']} of {parity['queries']} queries.",
        "",
        "## Causes (first flag of each listed file)",
        "",
        "| Cause | Files | Files carrying the flag |",
        "|---|---|---|",
    ]
    for cause in (*ORDER, "other"):
        if counts["primary"].get(cause) or counts["any_flag"].get(cause):
            lines.append(f"| {cause} | {counts['primary'].get(cause, 0)} | {counts['any_flag'].get(cause, 0)} |")
    lines += ["", "## Queries", ""]
    for entry in result["queries"]:
        lines.append(
            f"### {entry['id']} ({entry['stratum']}): nDCG@10 {entry['ndcg@10']:.3f}, "
            f"Recall@20 {entry['recall@20']:.3f}, {' and '.join(entry['reasons'])}"
        )
        lines.append(f"Query: {entry['query']}")
        for item in entry["relevant"]:
            if not item["target"]:
                continue
            rank = (
                f"served rank {item['served_rank']}"
                if item["served_rank"]
                else (
                    f"rank {item['deep_rank']} of the 100 chunks' files"
                    if item["deep_rank"]
                    else "not in the first 100 chunks"
                )
            )
            first = item["above"][:3]
            above = ", ".join(f"{a['file'].split('/', 3)[-1]} [{a['role']}, grade {a['grade']}]" for a in first)
            lines.append(
                f"- `{item['file']}` (grade {item['grade']}, {item['role']}): {rank}; cause **{item['cause']}** "
                f"({', '.join(item['flags'])}); {item['above_count']} non-relevant files above, "
                f"first: {above or 'none'}"
            )
        lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.misses",
        description="per-query miss list for our track A answers",
    )
    parser.add_argument("action", choices=["record", "report"])
    parser.add_argument("--queries", type=Path, action="append", help="query files (default: the frozen two)")
    parser.add_argument("--data-dir", type=Path, help="record: the index to ask")
    parser.add_argument("--out", type=Path, help="record: where the hits go")
    parser.add_argument("--deep", action="store_true", help="record: ask the engine's deep search (the reranker)")
    parser.add_argument("--hits", type=Path, help="report: the hits `record` wrote")
    parser.add_argument("--rankings", type=Path, help="report: track A's rankings (bench.rerun rankings)")
    parser.add_argument("--labels", type=Path, help="report: the final labels")
    parser.add_argument("--export", type=Path, help="report: the bake-off export folder (files.jsonl, chunks.jsonl)")
    parser.add_argument("--out-dir", type=Path, help="report: where misses.json and misses.md go")
    args = parser.parse_args(argv)
    queries = track_a(merged_queries(args.queries or DEFAULT_QUERIES))
    if args.action == "record":
        if args.data_dir is None or args.out is None:
            parser.error("record needs --data-dir and --out")
        from engineering_corpus._core import Engine

        engine = Engine(args.data_dir)
        record(queries, engine.deep_search if args.deep else engine.search, args.out)
        print(f"recorded {len(queries)} queries ({SERVED_CHUNKS} chunks each) to {args.out}")
        return 0
    needed = {"--hits": args.hits, "--rankings": args.rankings, "--labels": args.labels, "--export": args.export}
    missing = [flag for flag, value in needed.items() if value is None]
    if missing or args.out_dir is None:
        parser.error(f"report needs {', '.join([*missing, *(['--out-dir'] if args.out_dir is None else [])])}")
    recorded = json.loads(args.hits.read_text(encoding="utf-8"))
    arms = json.loads(args.rankings.read_text(encoding="utf-8"))["arms"]
    answers = {qid: list(dict.fromkeys(files)) for qid, files in arms[OURS_ARM]["rankings"].items()}
    ids = [q.id for q in queries if q.id in recorded]
    tables = {qid: file_table(recorded[qid]["hits"]) for qid in ids}
    parity = {
        "queries": len(ids),
        "same_top_20": sum(
            1 for qid in ids if [row.doc for row in tables[qid]][:CUTOFF] == answers.get(qid, [])[:CUTOFF]
        ),
    }
    entries = analyse(
        [q for q in queries if q.id in recorded],
        served=answers,
        deep=tables,
        judged=load_judged(args.labels),
        facts_of=_export_facts(args.export),
    )
    result = {
        "parity": parity,
        "queries_total": len(ids),
        "listed": len(entries),
        "counts": count_causes(entries),
        "queries": entries,
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "misses.json").write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    (args.out_dir / "misses.md").write_text(_markdown(result), encoding="utf-8")
    print(f"{len(entries)} of {len(ids)} queries listed; parity {parity['same_top_20']} of {parity['queries']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The bake-off judge pass: pool what the arms return, batch it for three judges, combine the grades.

pool:    uv run --no-sync python -I bakeoff/judge.py pool RUNS_DIR...
  Takes every row's first files per query (score.py's top_files), drops files the gate already labels with a proof,
  and writes pairs.jsonl with up to two excerpts per file: the chunks the most rows put first. A pair's id is a hash
  of its query and file, so pooling again after new arms keeps every earlier grade.
batches: uv run --no-sync python -I bakeoff/judge.py batches MODEL [--batch 40]
  Writes plain-text batches of the pairs MODEL still has to grade, as a new round. Haiku and Sonnet grade every pair.
  Opus grades the pairs they disagree on, where it decides the median, plus a fixed 10% audit sample that measures
  its agreement without bias. The relevance-judge agent grades one batch per run with a model override and writes
  .claude/agent-memory/relevance-judge/grades/<model>/<round>-<batch>.tsv in the hub.
collect: uv run --no-sync python -I bakeoff/judge.py collect
  Checks that every pair has the grades its median needs, writes qrels.json ({query id: {file: median grade}}) and
  agreement.json (quadratic-weighted kappa on the audit sample, grade counts, the widest disagreements).
"""

import argparse
import hashlib
import json
import sys
import tomllib
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "bakeoff" / "judge"
GRADES = ROOT.parent / ".claude" / "agent-memory" / "relevance-judge" / "grades"
MODELS = ("haiku", "sonnet", "opus")
EXCERPTS = 2
EXCERPT_LINES = 60
LINE_CHARS = 300
AUDIT_PERCENT = 10
# The judge reads a batch with one `cat` (the claude-mem Read hook can cut Read to one line), and Claude Code's Bash
# tool cuts output past about 30,000 characters. So a batch stays under BATCH_CHARS, and an excerpt under
# EXCERPT_CHARS, so that even a pair with two long excerpts fits.
BATCH_CHARS = 24_000
EXCERPT_CHARS = 8_000


def queries() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    # compare_queries.toml: the corpus_compare problems, which carry no proof list. heldout_queries.toml and
    # heldout2_queries.toml: the two held-out sets; their pairs are excerpted from their own exports (pool.py --export).
    for name in (
        "bakeoff_gate.toml",
        "bakeoff_noanswer.toml",
        "bakeoff_train.toml",
        "bakeoff_train_noanswer.toml",
        "compare_queries.toml",
        "heldout_queries.toml",
        "heldout2_queries.toml",
    ):
        for q in tomllib.loads((ROOT / "eval" / name).read_text(encoding="utf-8"))["queries"]:
            out[q["id"]] = {"query": q["query"], "relevant": set(q.get("relevant", []))}
    return out


def pair_id(qid: str, doc: str) -> str:
    return "p" + hashlib.sha256(f"{qid}\t{doc}".encode()).hexdigest()[:10]


def in_audit(pair: str) -> bool:
    return int(pair[1:], 16) % 100 < AUDIT_PERCENT


def excerpt(chunk: dict[str, Any]) -> str:
    lines = str(chunk["text"]).splitlines()[:EXCERPT_LINES]
    text = "\n".join(line if len(line) <= LINE_CHARS else line[:LINE_CHARS] + " …" for line in lines)
    return text if len(text) <= EXCERPT_CHARS else text[:EXCERPT_CHARS] + " … [excerpt cut]"


def load_pairs(out: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (out / "pairs.jsonl").read_text(encoding="utf-8").splitlines()]


def load_grades(grades_dir: Path) -> dict[str, dict[str, int]]:
    grades: dict[str, dict[str, int]] = {m: {} for m in MODELS}
    problems = []
    for model in MODELS:
        for path in sorted((grades_dir / model).glob("*.tsv")):
            for line in path.read_text(encoding="utf-8").splitlines():
                pair, _, grade = line.strip().partition("\t")
                if grade not in {"0", "1", "2", "3"}:
                    problems.append(f"{model}/{path.name}: bad line {line!r}")
                else:
                    grades[model][pair] = int(grade)
    if problems:
        sys.exit("\n".join(problems[:20]))
    return grades


def pool(args: argparse.Namespace) -> None:
    known = queries()
    proposals: dict[tuple[str, str], Counter[tuple[str, int]]] = defaultdict(Counter)
    rows = 0
    for runs in args.runs:
        for report_path in sorted(runs.glob("*.json")):
            report = json.loads(report_path.read_text(encoding="utf-8"))
            if "top_files" not in report:
                continue
            rows += 1
            for qid, files in report["top_files"].items():
                for doc, chunk in files:
                    if doc not in known[qid]["relevant"]:
                        proposals[(qid, doc)][(report["export"], chunk)] += 1
    exports: dict[str, list[dict[str, Any]]] = {}
    for name in {export for counts in proposals.values() for export, _ in counts}:
        path = ROOT / "data" / "bakeoff" / name / "chunks.jsonl"
        exports[name] = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    pairs: list[dict[str, Any]] = []
    for (qid, doc), counts in sorted(proposals.items()):
        chosen: list[dict[str, Any]] = []
        for (export, index), _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            chunk = exports[export][index]
            first, last = int(chunk["start_line"]), int(chunk["end_line"])
            if any(first <= c["end_line"] and c["start_line"] <= last for c in chosen):
                continue
            chosen.append({"start_line": first, "end_line": last, "text": excerpt(chunk)})
            if len(chosen) == EXCERPTS:
                break
        pairs.append(
            {"pair": pair_id(qid, doc), "query_id": qid, "file": doc, "rows": sum(counts.values()), "excerpts": chosen}
        )
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "pairs.jsonl").open("w", encoding="utf-8") as handle:
        for pair in pairs:
            handle.write(json.dumps(pair, ensure_ascii=False) + "\n")
    per_query = Counter(p["query_id"] for p in pairs)
    print(
        f"{rows} rows, {len(pairs)} pairs over {len(per_query)} queries "
        f"(median {np.median(list(per_query.values()))} per query) in {args.out / 'pairs.jsonl'}"
    )


def batches(args: argparse.Namespace) -> None:
    known = queries()
    pairs = load_pairs(args.out)
    grades = load_grades(args.grades)

    def needs_opus(pair: str) -> bool:
        both = pair in grades["haiku"] and pair in grades["sonnet"]
        return in_audit(pair) or (both and grades["haiku"][pair] != grades["sonnet"][pair])

    if args.model == "opus":
        todo = [p for p in pairs if p["pair"] not in grades["opus"] and needs_opus(p["pair"])]
    else:
        todo = [p for p in pairs if p["pair"] not in grades[args.model]]
    where = args.out / "batches" / args.model
    where.mkdir(parents=True, exist_ok=True)
    round_no = max((int(p.name[1:3]) for p in where.glob("r*-b*.txt")), default=0) + 1
    packed: list[list[str]] = [[]]
    sizes = [0]
    weights = [0]
    for pair in todo:
        block = [f"=== {pair['pair']}", f"QUERY: {known[pair['query_id']]['query']}", f"FILE: {pair['file']}"]
        for e in pair["excerpts"]:
            block += [f"--- excerpt, lines {e['start_line']}-{e['end_line']}", *e["text"].split("\n")]
        block.append("")
        chars = sum(len(line) + 1 for line in block)
        if sizes[-1] and (sizes[-1] >= args.batch or weights[-1] + chars > BATCH_CHARS):
            packed.append([])
            sizes.append(0)
            weights.append(0)
        packed[-1] += block
        sizes[-1] += 1
        weights[-1] += chars
    names = []
    for b, lines in enumerate(packed if todo else [], start=1):
        name = f"r{round_no:02d}-b{b:03d}"
        (where / f"{name}.txt").write_text("\n".join(lines), encoding="utf-8")
        names.append(name)
    span = f"{names[0]} .. {names[-1]}" if names else "none"
    print(f"{args.model}: {len(todo)} pairs to grade in {len(names)} batches ({span}) under {where}")


def kappa(a: list[int], b: list[int]) -> float:
    """Quadratic-weighted Cohen's kappa over grades 0-3."""
    observed = np.zeros((4, 4))
    for x, y in zip(a, b, strict=True):
        observed[x, y] += 1
    weights = np.array([[(i - j) ** 2 / 9 for j in range(4)] for i in range(4)])
    expected = np.outer(observed.sum(1), observed.sum(0)) / observed.sum()
    return float(1 - (weights * observed).sum() / (weights * expected).sum())


def collect(args: argparse.Namespace) -> None:
    pairs = load_pairs(args.out)
    grades = load_grades(args.grades)
    # A judge that mistypes an id leaves that pair ungraded (batches sends it again); name the strays.
    known_ids = {p["pair"] for p in pairs}
    strays = sorted(f"{m}:{pair}" for m in MODELS for pair in grades[m] if pair not in known_ids)
    if strays:
        print(f"{len(strays)} grades name no pooled pair: {', '.join(strays[:10])}", file=sys.stderr)
    qrels: dict[str, dict[str, int]] = defaultdict(dict)
    missing = []
    for p in pairs:
        h, s, o = (grades[m].get(p["pair"]) for m in MODELS)
        if h is None or s is None or (h != s and o is None):
            missing.append(p["pair"])
        elif h == s:
            qrels[p["query_id"]][p["file"]] = h
        else:
            qrels[p["query_id"]][p["file"]] = sorted([h, s, o or 0])[1]
    if missing:
        sys.exit(f"{len(missing)} pairs lack the grades their median needs, e.g. {', '.join(missing[:5])}")
    audit = [p["pair"] for p in pairs if in_audit(p["pair"])]
    agreement = {
        "haiku-sonnet": kappa(
            [grades["haiku"][p["pair"]] for p in pairs], [grades["sonnet"][p["pair"]] for p in pairs]
        ),
        **{f"opus-{m}": kappa([grades["opus"][x] for x in audit], [grades[m][x] for x in audit]) for m in MODELS[:2]},
    }
    spread = []
    for p in pairs:
        three = [grades[m][p["pair"]] for m in MODELS if p["pair"] in grades[m]]
        if len(three) == 3:
            spread.append((max(three) - min(three), p["pair"], three))
    report = {
        "pairs": len(pairs),
        "audit_pairs": len(audit),
        "kappa": {k: round(v, 3) for k, v in agreement.items()},
        "haiku_sonnet_disagree": sum(1 for p in pairs if grades["haiku"][p["pair"]] != grades["sonnet"][p["pair"]]),
        "grade_counts": {m: dict(sorted(Counter(grades[m].values()).items())) for m in MODELS},
        "median_counts": dict(sorted(Counter(g for files in qrels.values() for g in files.values()).items())),
        "widest": [
            {"pair": pair, "grades": dict(zip(MODELS, three, strict=True))}
            for _, pair, three in sorted(spread, reverse=True)[:25]
        ],
    }
    (args.out / "qrels.json").write_text(json.dumps(qrels, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (args.out / "agreement.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "widest"}, indent=1))


def quick(args: argparse.Namespace) -> None:
    """Labels from the grades so far, without Opus: Haiku and Sonnet agreeing, else Sonnet (it matched Opus on 15 of
    15 pilot pairs), else whichever judge graded the pair. Pairs nobody graded stay unjudged (not relevant)."""
    pairs = load_pairs(args.out)
    grades = load_grades(args.grades)
    qrels: dict[str, dict[str, int]] = defaultdict(dict)
    sources: Counter[str] = Counter()
    for p in pairs:
        h, s = grades["haiku"].get(p["pair"]), grades["sonnet"].get(p["pair"])
        if h is not None and s is not None:
            sources["agree" if h == s else "sonnet over haiku"] += 1
        elif h is None and s is None:
            sources["ungraded"] += 1
            continue
        else:
            sources["one judge"] += 1
        qrels[p["query_id"]][p["file"]] = s if s is not None else h  # type: ignore[assignment]
    (args.out / "qrels.json").write_text(json.dumps(qrels, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    relevant = sum(1 for files in qrels.values() for g in files.values() if g >= 2)
    print(f"{len(pairs)} pairs: {dict(sources)}; {relevant} judged relevant (grade 2-3) -> {args.out / 'qrels.json'}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--grades", type=Path, default=GRADES, help="the judges' <model>/*.tsv files")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pool")
    p.add_argument("runs", type=Path, nargs="+")
    b = sub.add_parser("batches")
    b.add_argument("model", choices=MODELS)
    b.add_argument("--batch", type=int, default=40)
    sub.add_parser("collect")
    sub.add_parser("quick")
    args = parser.parse_args()
    {"pool": pool, "batches": batches, "collect": collect, "quick": quick}[args.command](args)


if __name__ == "__main__":
    main()

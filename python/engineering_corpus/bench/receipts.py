"""The receipt check of the agent eval: what a regex grader cannot see, read from a run's own trace.

Every pack agent ends its page with a receipt block, one line for each source it cites:

    - owner/repo@<40-character commit> | path:first-last | class P (MIT) | pattern only
    - owner/repo@<40-character commit> | path:first-last | class W (LGPL-2.1-only) | copied with notice | notice: <...>

then, as the last line, `Licence classes are automated verdicts, not legal advice.` (or `No sources cited.` before it
when the page cites none). This module checks a page against that form and against the corpus: each line is well
formed (a class R or U source is pattern only, a copied-with-notice line carries its notice, class U has no licence
id), every source cited in the text has its line, and every line resolves in the corpus's own clones (the commit is
the pin, the file is in the pinned tree, the first and last lines are in the file) with the licence id the index holds
for the repo. It also counts the searches an agent made for decision records (`corpus_search` with `kind="decision"`),
which the cases that ask why require.

    python -m engineering_corpus.bench.receipts <output folder of a `claude plugin eval --keep-temp` run> [--case GLOB]

reads every plugin-arm run in the folder's `aggregate-result.json` through its `trace.jsonl`, prints one line per run,
writes `receipts.json` beside the result and exits 1 when any run has a problem.
"""

import argparse
import fnmatch
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engineering_corpus.bench.ab_design import (
    CLOSING_LINE,
    NO_SOURCES,
    cited_sources,
    read_trace,
    trace_of,
    verify_citation,
)
from engineering_corpus.bench.agent_eval import Citation
from engineering_corpus.intake import load_slice_config

CLASSES = "PBWCRU"
COPY_CLASSES = "PBWC"
# The cases that ask why a project chose its approach: their agents have a step for decision records.
_ASKS_WHY = re.compile(r"^(?:subagent-)?(?:explorer-|labelled-explorer-|prior-art-)|^ab-prior-art-")
_CANDIDATE = re.compile(r"^- [\w.-]+/[\w.-]+@\S* \| ")


@dataclass(frozen=True, slots=True)
class Receipt:
    repo: str
    sha: str
    path: str
    first: int
    last: int
    klass: str
    spdx: str
    mode: str
    notice: str | None = None


@dataclass(frozen=True, slots=True)
class PageCheck:
    receipts: int
    resolved: int
    problems: tuple[str, ...]


def _receipt(fields: list[str]) -> Receipt | str:
    """The receipt a line's fields make, or why they are not one."""
    source = re.fullmatch(r"([\w.-]+/[\w.-]+)@([0-9a-fA-F]+)", fields[0])
    if source is None:
        return "the source is not owner/repo@commit"
    if len(source[2]) != 40:
        return f"the commit is not a 40-character commit ({len(source[2])} characters)"
    where = re.fullmatch(r"(\S+?):(\d+)(?:-(\d+))?", fields[1]) if len(fields) > 1 else None
    if where is None:
        return "the location is not path:first-last"
    kind = re.fullmatch(r"class (\w+) \((.+)\)", fields[2]) if len(fields) > 2 else None
    if kind is None or kind[1] not in CLASSES:
        return f"the class must be one of {', '.join(CLASSES)}, written class X (licence id)"
    klass, spdx = kind[1], kind[2]
    if klass == "U" and spdx != "none":
        return "class U has no licence id: write none"
    if klass != "U" and spdx == "none":
        return f"a class {klass} source needs its licence id"
    mode = fields[3] if len(fields) > 3 else ""
    if mode not in ("pattern only", "copied with notice"):
        return "the mode must be 'pattern only' or 'copied with notice'"
    notice = None
    if mode == "copied with notice":
        if klass not in COPY_CLASSES:
            return "a class R or U source is pattern only: R and U are pattern only, never copied"
        extra = fields[4] if len(fields) > 4 else ""
        if not extra.startswith("notice: ") or not extra[len("notice: ") :].strip():
            return "copied with notice needs 'notice: <copyright line and licence name>'"
        notice = extra[len("notice: ") :].strip()
    first = int(where[2])
    last = int(where[3]) if where[3] else first
    return Receipt(source[1], source[2].lower(), where[1], first, last, klass, spdx, mode, notice)


def parse_receipts(page: str) -> tuple[list[Receipt], list[str]]:
    """The receipt lines of a page and the problems with the lines that look like one and are not well-formed."""
    receipts: list[Receipt] = []
    problems: list[str] = []
    for number, text in enumerate(page.splitlines(), start=1):
        if not _CANDIDATE.match(text.strip()):
            continue
        parsed = _receipt([field.strip() for field in text.strip()[2:].split(" | ")])
        if isinstance(parsed, Receipt):
            receipts.append(parsed)
        else:
            problems.append(f"receipt line {number}: {parsed}")
    return receipts, problems


def check_page(
    page: str, clones: Path, pins: Mapping[str, str], *, licences: Mapping[str, str] | None = None
) -> PageCheck:
    """A page against the receipt form and the corpus (see the module's docstring)."""
    receipts, problems = parse_receipts(page)
    lines = [line.strip() for line in page.rstrip().splitlines() if line.strip()]
    last = lines[-1].removeprefix("- ").removeprefix("* ").strip() if lines else ""
    if last != CLOSING_LINE:
        problems.append(f"the page does not end with the closing line: {CLOSING_LINE}")
    says_none = NO_SOURCES in page
    if not receipts and not says_none and not problems:
        problems.append(f"no receipt block and no '{NO_SOURCES}'")
    if receipts and says_none:
        problems.append(f"the page says '{NO_SOURCES}' and lists receipts")
    listed = {(r.repo.lower(), r.path) for r in receipts}
    for source in cited_sources(page):
        if (source.repo.lower(), source.path) not in listed:
            problems.append(f"cited without a receipt: {source.repo} {source.path}")
    resolved = 0
    for r in receipts:
        why = verify_citation(Citation(r.repo, r.sha, r.path, r.first), clones, pins)
        if why == "ok" and r.last != r.first:
            why = verify_citation(Citation(r.repo, r.sha, r.path, r.last), clones, pins)
        if why == "ok":
            resolved += 1
        else:
            problems.append(f"unresolved ({why}): {r.repo}@{r.sha[:7]} {r.path}:{r.first}-{r.last}")
        held = (licences or {}).get(f"github.com/{r.repo.lower()}")
        if held and r.klass != "U" and r.spdx.lower() != held.lower():
            problems.append(f"licence id {r.spdx} differs from the index's {held} for {r.repo}")
    return PageCheck(len(receipts), resolved, tuple(problems))


def decision_searches(messages: Sequence[Mapping[str, Any]]) -> int:
    """How many `corpus_search` calls in a conversation asked for the decision kind."""
    count = 0
    for message in messages:
        content = message.get("content")
        if message.get("role") != "assistant" or not isinstance(content, list):
            continue
        for block in content:
            if (
                isinstance(block, Mapping)
                and block.get("type") == "tool_use"
                and str(block.get("name", "")).endswith("corpus_search")
                and (block.get("input") or {}).get("kind") == "decision"
            ):
                count += 1
    return count


def check_run(
    case: str, run: Mapping[str, Any], out_dir: Path, clones: Path, pins: Mapping[str, str], licences: Mapping[str, str]
) -> dict[str, Any]:
    """One run's row: its receipts checked and, for a case that asks why, its decision searches counted."""
    trace = trace_of(out_dir, run)
    if trace is None:
        return {"case": case, "receipts": 0, "resolved": 0, "decision_searches": 0,
                "problems": ["no trace.jsonl (run with --keep-temp)"]}  # fmt: skip
    read = read_trace(trace)
    report = check_page(read.page, clones, pins, licences=licences)
    searches = decision_searches(read.messages)
    problems = list(report.problems)
    if _ASKS_WHY.match(case) and not searches:
        problems.append('no search for decision records (corpus_search with kind="decision")')
    return {"case": case, "receipts": report.receipts, "resolved": report.resolved, "decision_searches": searches,
            "problems": problems}  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.receipts",
        description="check the receipt blocks of an agent-eval run against the form and the corpus",
    )
    parser.add_argument("out_dir", type=Path, help="the run's --output-dir (it holds aggregate-result.json)")
    parser.add_argument("--clones", type=Path, default=Path("data/compare/repos/github.com"))
    parser.add_argument("--pins", type=Path, default=Path("eval/compare.toml"))
    parser.add_argument("--case", default="*", help="only the cases whose name matches this glob")
    args = parser.parse_args(argv)
    result = json.loads((args.out_dir / "aggregate-result.json").read_text(encoding="utf-8"))
    specs = load_slice_config(args.pins).repos
    pins = {spec.canonical_id: spec.commit for spec in specs if spec.commit}
    licences = {spec.canonical_id: spec.licence for spec in specs if spec.licence}
    rows = []
    for case in result["cases"]:
        if not fnmatch.fnmatch(case["name"], args.case):
            continue
        for run in case["arms"].get("with", []):  # the baseline arm has no plugin, so no receipts to check
            rows.append(check_run(case["name"], run, args.out_dir, args.clones, pins, licences))
    for row in rows:
        verdict = "ok" if not row["problems"] else "PROBLEMS: " + "; ".join(row["problems"])
        print(
            f"{row['case']:44s} receipts {row['receipts']:>2} resolved {row['resolved']:>2} "
            f"decision searches {row['decision_searches']:>2}  {verdict}"
        )
    (args.out_dir / "receipts.json").write_text(json.dumps({"runs": rows}, indent=1) + "\n", encoding="utf-8")
    bad = sum(1 for row in rows if row["problems"])
    print(f"{len(rows)} runs checked, {bad} with problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

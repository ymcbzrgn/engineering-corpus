"""The model choice's figures, read into four small files the credibility kit can point at.

The engine embeds with granite-embedding-english-r2. Three questions follow, and each has a record:
- the smaller model of the same family, and two larger ones: the bake-off's judged score reports, one per model, all
  scored on the same queries and labels (`ranking_summary`);
- EmbeddingGemma 2: the score table of the run on the judged labels (`gemma_summary`);
- NightJar-CodeSearch and the CPU embedding rates: figures the bake-off's notes record and no report file holds
  (`nightjar_summary`, `rates_summary`). They are read from the two tables copied into
  `eval/benchmark/model-choice-notes.md`, and the file says which lines it read and their digest, so a change to those
  lines is seen at the next refresh.

Each function returns the small file (a dict) and the day it was measured. Nothing here types a figure: a number is
read from a report, a table or a sentence, and a missing row, column or number stops the build naming it.
"""

import hashlib
import re
from pathlib import Path
from typing import Any

from engineering_corpus.bench.credibility import CredibilityError, _date, _read

SCHEMA = 1
RUNS = "data/bakeoff/runs-judged"
ARMS = ("granite-r2", "granite-small-r2", "qwen3-0.6b", "papr-code-1-0.6b")
GEMMA_LOG = "data/bakeoff/logs/eg2-score-judged.log"
# The two tables of the bake-off's working notes that the kit reads, copied into the repository (the notes themselves
# are not public, so no file here may name them).
NOTES = "eval/benchmark/model-choice-notes.md"
FUSED = "+bm25-cc"
_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_NEW_ARMS = re.compile(
    r"^## New embedding arms \((\d{4}-\d{2}-\d{2}); merged labels and proofs, "
    r"(\d+) gate queries, fetched at (\d+) chunks\)"
)
_STRENGTH = re.compile(
    rf"Its one strength: ({_NUMBER}) chunks/s and (\d+) ms per query on MPS, "
    rf"and dense abstention AUC ({_NUMBER}) against ({_NUMBER})"
)
_RATES = re.compile(
    r"^- \*\*CPU embedding rates on a quiet CPU \((\d{4}-\d{2}-\d{2}) [0-9:]+; PyTorch fp32, batch (\d+), "
    r"the (\d+)-chunk sample, up to ([0-9,]+) tokens[;)]"
)
_RATE_ROW = re.compile(rf"^\s*\| (granite-small-r2|granite-r2) \((\d+) dims\) \| ({_NUMBER}) \|")


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CredibilityError(f"{where}: {value!r} is not a number")
    return value


def ranking_summary(root: Path) -> tuple[dict[str, Any], str]:
    """nDCG@10, nDCG@5 and Recall@20 of each arm fused with BM25, from the arm's own judged report. Every arm must have
    been scored on the same labels, at the same depth and on the same queries: one row group is one label state."""
    reads = []
    for arm in ARMS:
        path = f"{RUNS}/{arm}{FUSED}.json"
        data, report = _read(root, path)
        state = (report.get("labels"), report.get("chunks_per_query"), len(report.get("first_relevant_rank", {})))
        reads.append((arm, path, data, report, state))
    labels, depth, queries = reads[0][4]
    arms: dict[str, Any] = {}
    for arm, path, data, report, state in reads:
        for index, what in enumerate(("labels", "chunks_per_query", "queries")):
            if state[index] != reads[0][4][index]:
                raise CredibilityError(
                    f"{path}: {what} is {state[index]!r}, not {reads[0][4][index]!r} as in {reads[0][1]}: "
                    "arms scored on another state are not one table"
                )
        metrics = report.get("metrics", {})
        arms[arm] = {
            **{key: _number(metrics.get(key), f"{path}: metrics/{key}") for key in ("ndcg@10", "ndcg@5", "recall@20")},
            "report": path,
            "report_sha256": hashlib.sha256(data).hexdigest(),
        }
    return {
        "schema": SCHEMA,
        "labels": labels,
        "chunks_per_query": depth,
        "queries": queries,
        "fusion": "each model fused with BM25 by a convex combination",
        "arms": arms,
    }, max(_date(root, path, report) for _, path, _, report, _ in reads)


def gemma_summary(root: Path) -> tuple[dict[str, Any], str]:
    """Recall@20, nDCG@10 and the Turkish queries' nDCG@10 of EmbeddingGemma 2 and of granite-embedding-english-r2, each
    fused with BM25, from the score table the run on the judged labels printed (read by column name)."""
    data, _ = _read_text(root, GEMMA_LOG)
    lines = [[cell.strip() for cell in line.split("|")] for line in data.decode("utf-8").splitlines() if "|" in line]
    if not lines or "arm" not in lines[0]:
        raise CredibilityError(f"{GEMMA_LOG}: no score table (a line starting with 'arm |')")
    header = lines[0]
    columns = {}
    for name in ("recall@20", "ndcg@10", "turkish ndcg@10"):
        if name not in header:
            raise CredibilityError(f"{GEMMA_LOG}: the score table has no {name!r} column")
        columns[name] = header.index(name)
    arms: dict[str, Any] = {}
    for arm in ("granite-r2", "embeddinggemma-2"):
        rows = [row for row in lines[1:] if row[0] == f"{arm}{FUSED}"]
        if len(rows) != 1:
            raise CredibilityError(f"{GEMMA_LOG}: {len(rows)} rows for {arm}{FUSED}, not one")
        try:
            arms[arm] = {name: float(rows[0][index]) for name, index in columns.items()}
        except (ValueError, IndexError) as exc:
            raise CredibilityError(
                f"{GEMMA_LOG}: the {arm}{FUSED} row has a column that is not a number ({exc})"
            ) from exc
    return {
        "schema": SCHEMA,
        "labels": "the bake-off's judged labels",
        "fusion": "each model fused with BM25 by a convex combination",
        "log": GEMMA_LOG,
        "log_sha256": hashlib.sha256(data).hexdigest(),
        "arms": arms,
    }, _date(root, GEMMA_LOG, None)


def _read_text(root: Path, path: str) -> tuple[bytes, str]:
    try:
        data = (root / path).read_bytes()
    except OSError as exc:
        raise CredibilityError(f"{path}: not found ({exc.strerror})") from exc
    return data, path


def _notes(root: Path) -> list[str]:
    try:
        return (root / NOTES).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise CredibilityError(
            f"{NOTES}: not found ({exc.strerror}); it holds the two bake-off tables the kit reads"
        ) from exc


def _record(lines: list[str], first: int, last: int) -> dict[str, str]:
    """Where the figures were read: the notes' file, the line range (1-based) and the digest of exactly those lines."""
    return {
        "file": NOTES,
        "lines": f"{first}-{last}",
        "lines_sha256": hashlib.sha256("\n".join(lines[first - 1 : last]).encode("utf-8")).hexdigest(),
    }


def nightjar_summary(root: Path) -> tuple[dict[str, Any], str]:
    """The new-arms table of the notes: granite-embedding-english-r2 and NightJar-CodeSearch on the merged labels and on
    the hand-read proofs alone, each with the share of its top five that a judge graded, and the one sentence about what
    NightJar does better (speed on MPS and abstention)."""
    lines = _notes(root)
    start = next((i for i, line in enumerate(lines) if _NEW_ARMS.match(line)), None)
    if start is None:
        raise CredibilityError(f"{NOTES}: no '## New embedding arms (...)' section with its labels, queries and depth")
    day, queries, depth = _NEW_ARMS.match(lines[start]).groups()  # type: ignore[union-attr]
    groups: dict[str, dict[str, Any]] = {"merged": {}, "proofs only": {}}
    first = last = 0
    end = start + 1
    while end < len(lines) and not lines[end].startswith("## "):
        end += 1
    for number in range(start + 1, end):
        cells = (
            [cell.strip() for cell in lines[number].strip().strip("|").split("|")]
            if lines[number].startswith("|")
            else []
        )
        if len(cells) != 9 or cells[1] not in groups:
            continue
        arm, state, _dense, cc10, cc5, r20, _mrr, turkish, share = cells
        if arm not in ("granite-r2", "nightjar-codesearch"):
            continue
        if share == "all":
            judged = 1.0
        elif re.fullmatch(r"\d+%", share):
            judged = int(share[:-1]) / 100
        else:
            raise CredibilityError(
                f"{NOTES}:{number + 1}: the judged share of {arm} on {state} is {share!r}, not a percentage or 'all'"
            )
        try:
            groups[state][arm] = {
                "ndcg@10": float(cc10), "ndcg@5": float(cc5), "recall@20": float(r20),
                "turkish ndcg@10": float(turkish), "judged_share_top5": judged,
            }  # fmt: skip
        except ValueError as exc:
            raise CredibilityError(
                f"{NOTES}:{number + 1}: a figure of {arm} on {state} is not a number ({exc})"
            ) from exc
        first = first or number + 1
    for state, found in groups.items():
        for arm in ("granite-r2", "nightjar-codesearch"):
            if arm not in found:
                raise CredibilityError(f"{NOTES}: no '{arm} | {state}' row under '## New embedding arms'")
    strength = next(
        ((number, _STRENGTH.search(lines[number])) for number in range(start, end) if _STRENGTH.search(lines[number])),
        None,
    )
    if strength is None:
        raise CredibilityError(
            f"{NOTES}: no sentence 'Its one strength: ... chunks/s and ... ms per query on MPS, and dense abstention "
            "AUC ... against ...' (NightJar's one strength)"
        )
    last = strength[0] + 1
    speed, per_query, auc, ours = strength[1].groups()  # type: ignore[union-attr]
    return {
        "schema": SCHEMA,
        "notes": _record(lines, first, last),
        "labels": "merged labels (the judges' grades with the hand-written proofs), and the proofs alone",
        "queries": int(queries),
        "chunks_fetched": int(depth),
        "fusion": "each model fused with BM25 by a convex combination",
        "merged": groups["merged"],
        "proofs_only": groups["proofs only"],
        "nightjar_wins": {
            "mps_chunks_per_s": float(speed),
            "mps_ms_per_query": int(per_query),
            "abstention_auc": float(auc),
            "granite_r2_abstention_auc": float(ours),
        },
    }, day


def rates_summary(root: Path) -> tuple[dict[str, Any], str]:
    """The CPU embedding rates the notes record for granite-embedding-small-english-r2 and granite-embedding-english-r2:
    the runtime, the batch, the sample and the token limit the run states, and chunks per second for each model."""
    lines = _notes(root)
    start = next((i for i, line in enumerate(lines) if "CPU embedding rates" in line), None)
    if start is None:
        raise CredibilityError(f"{NOTES}: no 'CPU embedding rates' bullet")
    stated = _RATES.match(lines[start])
    if stated is None:
        raise CredibilityError(
            f"{NOTES}:{start + 1}: the 'CPU embedding rates' bullet does not say PyTorch fp32, a batch, a sample "
            "and a token limit"
        )
    day, batch, sample, limit = stated.groups()
    arms: dict[str, Any] = {}
    last = start + 1
    for number in range(start + 1, min(start + 12, len(lines))):
        row = _RATE_ROW.match(lines[number])
        if row:
            arms[row.group(1)] = {"dims": int(row.group(2)), "chunks_per_s": float(row.group(3))}
            last = number + 1
    for arm in ("granite-small-r2", "granite-r2"):
        if arm not in arms:
            raise CredibilityError(f"{NOTES}: no rate for {arm} under the 'CPU embedding rates' bullet")
    return {
        "schema": SCHEMA,
        "notes": _record(lines, start + 1, last),
        "measured": day,
        "runtime": "PyTorch fp32",
        "batch": int(batch),
        "sample_chunks": int(sample),
        "max_tokens": int(limit.replace(",", "")),
        "arms": arms,
    }, day

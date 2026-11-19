"""The proof files of the second held-out set's sampled items, named by the rule in eval/heldout2/PROOF-RULE.md.

The rule is applied here, mechanically, to every sampled item (the main ones and the spares) from the item alone: an issue's
proofs are the files its fix changed, as they exist at the pinned commit; a documentation page's proofs are the page and
the code files it names. Where the rule gives nothing (no fix, no file left, a fix of more than 6 files) the item is marked
`"gives": false`; its proofs are then a judgement, added by hand after its query exists and marked `"basis": "judgement"`.
Every proof is checked against the clone at the pin (the file exists; a pattern matches where the rule names one).

Usage (from the engine folder): python3 -I eval/heldout2_proofs.py build | prune | judge | render | --check
  build   (network, one `gh api` request at a time, 3 seconds apart) writes eval/heldout2/proofs.json
  prune   (no network) drops every proof of that file whose check fails, as the rule says; `build` does it too
  judge   (no network) writes the hand-made judgements of eval/heldout2/judgements.json into proofs.json
  render  (no network) writes eval/heldout2_queries.toml and eval/heldout2_sources.json from the queries, the proofs and
          the judgements; it stops if a query has no proof
  --check re-checks every proof of that file against the clones (no network)
"""

# ruff: noqa: S603, S607, E501 (fixed `gh` and `git` commands on public repositories and our own clones; long lines)

import hashlib
import json
import posixpath
import re
import subprocess
import sys
import time
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
FOLDER = HERE / "heldout2"
SAMPLE, FRAME, RULE, PROOFS = (FOLDER / n for n in ("sample.json", "frame.json", "PROOF-RULE.md", "proofs.json"))
JUDGEMENTS, QUERIES = FOLDER / "judgements.json", FOLDER / "queries.tsv"
OUT_QUERIES, OUT_SOURCES = HERE / "heldout2_queries.toml", HERE / "heldout2_sources.json"
MAX_JUDGED_FILES = 2
CLONES = HERE.parent / "data" / "compare" / "repos" / "github.com"
PACE_SECONDS = 3
MAX_FIX_FILES = 6
MAX_NAMED_FILES = 3
MAX_BYTES = 300_000
CODE_EXT = (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".rs", ".rb", ".java", ".kt", ".swift")
CODE_EXT += (".c", ".cc", ".cpp", ".h", ".cs", ".sh", ".toml", ".yaml", ".yml", ".json")
_NOT_A_PROOF = re.compile(
    r"(^|/)(changelog|history|releases?)[^/]*$|\.lock$|(^|/)(package-lock\.json|pnpm-lock\.yaml)$"
    r"|(^|/)(locales?|i18n|translations?)(/|$)|\.(png|jpe?g|gif|webp|ico|svg|pdf|zip|gz|woff2?|ttf|mp[34]|wav)$",
    re.IGNORECASE,
)
_FIX_WORD = r"(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)"
_HUNK = re.compile(r"^@@ [^@]*@@ ?(.*)$", re.MULTILINE)
_TOKEN = re.compile(r"[\w@.+~-]+(?:/[\w@.+~-]+)+")


def closing_commit(events: Sequence[Mapping[str, Any]]) -> str | None:
    """The commit of the issue's `closed` event, when it has one."""
    for event in events:
        if event.get("event") == "closed" and event.get("commit_id"):
            return str(event["commit_id"])
    return None


def fixing_pulls(timeline: Sequence[Mapping[str, Any]], number: int) -> list[int]:
    """The merged pull requests that cross-reference the issue and say fix, close or resolve of its number, earliest merged
    first."""
    says = re.compile(rf"\b{_FIX_WORD}\b[:\s]+(?:[\w.-]+/[\w.-]+)?#{number}\b", re.IGNORECASE)
    found: list[tuple[str, int]] = []
    for event in timeline:
        issue = (event.get("source") or {}).get("issue") or {}
        merged = (issue.get("pull_request") or {}).get("merged_at")
        if (
            event.get("event") == "cross-referenced"
            and merged
            and says.search(f"{issue.get('title')}\n{issue.get('body')}")
        ):
            found.append((merged, int(issue["number"])))
    return [number for _, number in sorted(found)]


def keep(path: str) -> bool:
    return not _NOT_A_PROOF.search(path)


def hunk_symbol(patch: str | None) -> str | None:
    """The symbol the first changed hunk's header names (`@@ -1,2 +1,3 @@ symbol`), if it names one."""
    match = _HUNK.search(patch or "")
    return match.group(1).strip() or None if match else None


def first_heading(text: str) -> str | None:
    """The first Markdown heading of a page; None when it has none (its check is then its existence)."""
    match = re.search(r"^#{1,6}\s+(.+?)\s*#*\s*$", text, re.MULTILINE)
    return match.group(1).strip() if match else None


def named_code_files(text: str, page: str, exists: Any) -> list[str]:
    """The code files a page names: tokens with a `/` that end in a code extension and are files of the pin, resolved from
    the repository root or the page's folder, in order of first appearance, at most MAX_NAMED_FILES."""
    folder = posixpath.dirname(page)
    found: list[str] = []
    for token in _TOKEN.findall(text):
        if not token.endswith(tuple(CODE_EXT)):
            continue
        for candidate in (posixpath.normpath(token), posixpath.normpath(posixpath.join(folder, token))):
            if candidate != page and candidate not in found and exists(candidate):
                found.append(candidate)
                break
        if len(found) == MAX_NAMED_FILES:
            break
    return found


def apply_to_fix(files: Sequence[Mapping[str, Any]], at_pin: Any, text_of: Any) -> dict[str, Any]:
    """The rule's steps 2 and 3 on one commit's files, with the check of each proof: what is kept, and whether the rule
    gives an answer. A file whose hunk symbol is not in its text at the pin is dropped, as the rule says."""
    kept = []
    for entry in files:
        if entry.get("status") == "removed":
            continue
        for path in (entry["filename"], entry.get("previous_filename")):
            if not (path and keep(path) and (size := at_pin(path)) is not None and size <= MAX_BYTES):
                continue
            symbol = hunk_symbol(entry.get("patch"))
            if symbol is None or symbol in (text_of(path) or ""):
                kept.append({"path": path, "pattern": symbol, "basis": "rule"})
            break
    if not kept:
        return {"gives": False, "reason": "no file of the fix passes the rule at the pin", "files": []}
    if len(kept) > MAX_FIX_FILES:
        return {"gives": False, "reason": f"the fix changed {len(kept)} files, more than {MAX_FIX_FILES}", "files": []}
    return {"gives": True, "reason": "", "files": kept}


def _git(repo: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(CLONES / f"{repo}.git"), *args], capture_output=True, text=True, check=False, encoding="utf-8"
    )


def size_at(repo: str, pin: str) -> Any:
    def size(path: str) -> int | None:
        out = _git(repo, "cat-file", "-s", f"{pin}:{path}")
        return int(out.stdout) if out.returncode == 0 and out.stdout.strip().isdigit() else None

    return size


def text_at(repo: str, pin: str, path: str) -> str | None:
    out = _git(repo, "show", f"{pin}:{path}")
    return out.stdout if out.returncode == 0 else None


def _gh(path: str) -> Any:
    time.sleep(PACE_SECONDS)
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=False, encoding="utf-8")
    if out.returncode != 0:
        return None
    return json.loads(out.stdout)


def _issue_item(item: Mapping[str, Any], pin: str) -> dict[str, Any]:
    repo, number = item["repo"], int(item["number"])
    events = _gh(f"repos/{repo}/issues/{number}/events?per_page=100") or []
    sha, via = closing_commit(events), "closed event"
    if sha is None:
        timeline = _gh(f"repos/{repo}/issues/{number}/timeline?per_page=100") or []
        for pull in fixing_pulls(timeline, number):
            merged = (_gh(f"repos/{repo}/pulls/{pull}") or {}).get("merge_commit_sha")
            if merged:
                sha, via = str(merged), f"pull request #{pull}"
                break
    if sha is None:
        return {"gives": False, "reason": "no fix is linked to the issue", "fix": None, "files": []}
    commit = _gh(f"repos/{repo}/commits/{sha}") or {}
    result = apply_to_fix(commit.get("files") or [], size_at(repo, pin), lambda path: text_at(repo, pin, path))
    return {**result, "fix": {"commit": sha, "via": via, "files_changed": len(commit.get("files") or [])}}


def _page_item(item: Mapping[str, Any], pin: str) -> dict[str, Any]:
    repo, page = item["repo"], item["path"]
    text = text_at(repo, pin, page) or ""
    files = [{"path": page, "pattern": first_heading(text), "basis": "rule"}]
    for path in named_code_files(text, page, lambda p: size_at(repo, pin)(p) is not None):
        files.append({"path": path, "pattern": path.rsplit("/", 1)[-1], "basis": "rule"})
    return {"gives": True, "reason": "", "fix": None, "files": files}


def build() -> dict[str, Any]:
    sample = json.loads(SAMPLE.read_bytes())
    frame = json.loads(FRAME.read_bytes())
    items = []
    for item in sample["items"]:
        pin = frame["repos"][item["repo"]]["pin"]
        record = (_issue_item if item["kind"] == "issue" else _page_item)(item, pin)
        ident = f"{item['repo']}#{item['number']}" if item["kind"] == "issue" else f"{item['repo']}:{item['path']}"
        items.append(
            {"item": ident, "kind": item["kind"], "position": item["position"], "spare": item["spare"], **record}
        )
        print(f"{ident}: gives {record['gives']} {record['reason']}", file=sys.stderr)
    document = {
        "schema": 1,
        "rule_sha256": hashlib.sha256(RULE.read_bytes()).hexdigest(),
        "sample_sha256": hashlib.sha256(SAMPLE.read_bytes()).hexdigest(),
        "items": items,
    }
    prune(document)
    if JUDGEMENTS.is_file():
        apply_judgements(document, json.loads(JUDGEMENTS.read_text(encoding="utf-8")))
    return document


def prune(document: dict[str, Any]) -> list[str]:
    """The rule's last sentence, applied as written: a proof whose check fails (the file is not at the pin, or its pattern is
    not in its text) is dropped and listed under `dropped_proofs` of its item; an item left with no proof gives nothing."""
    frame = json.loads(FRAME.read_bytes())
    dropped = []
    for entry in document["items"]:
        repo = entry["item"].split("#")[0].split(":")[0]
        pin = frame["repos"][repo]["pin"]
        keep_files, out = [], []
        for proof in entry["files"]:
            text = text_at(repo, pin, proof["path"])
            if text is None or (proof.get("pattern") and proof["pattern"] not in text):
                out.append({**proof, "why": "not at the pin" if text is None else "its pattern is not in its text"})
            else:
                keep_files.append(proof)
        if out:
            entry["files"], entry["dropped_proofs"] = keep_files, out
            dropped += [f"{entry['item']}: {proof['path']} ({proof['why']})" for proof in out]
        if not keep_files and entry["gives"]:
            entry["gives"], entry["reason"] = False, "every proof failed its check"
    return dropped


def apply_judgements(document: dict[str, Any], judgements: Mapping[str, Any]) -> None:
    """Write the hand-made judgements into the items the rule gave nothing for. An item keeps what the rule said
    (`gives`, `reason`); its files are the judged ones, each marked `"basis": "judgement"`, with the lines and the reason
    a reader can check. A judgement for an unknown item, for an item the rule gave proofs for, with a file lacking a path,
    a pattern, lines or a reason, or with other than one or two files, is refused."""
    items = {entry["item"]: entry for entry in document["items"]}
    for judged in judgements["items"]:
        entry = items.get(judged["item"])
        if entry is None:
            raise ValueError(f"{judged['item']}: not a sampled item")
        if any(proof["basis"] == "rule" for proof in entry["files"]):
            raise ValueError(f"{judged['item']}: the rule gave proofs for this item")
        files = judged["files"]
        if not 1 <= len(files) <= MAX_JUDGED_FILES:
            raise ValueError(f"{judged['item']}: a judgement names one or two files, not {len(files)}")
        if any(not str(f.get(key, "")).strip() for f in files for key in ("path", "pattern", "lines", "reason")):
            raise ValueError(f"{judged['item']}: every judged file needs a path, a pattern, lines and a reason")
        entry["files"] = [{**f, "basis": "judgement"} for f in files]


def query_id(item: str) -> str:
    """An id made from the item alone: the repository's name, then `i<number>` for an issue or `p-<page stem>` for a page."""
    if "#" in item:
        repo, number = item.split("#", 1)
        return f"{repo.rsplit('/', 1)[-1].lower()}-i{number}"
    repo, page = item.split(":", 1)
    stem = re.sub(r"[^a-z0-9]+", "-", posixpath.splitext(posixpath.basename(page))[0].lower()).strip("-")
    return f"{repo.rsplit('/', 1)[-1].lower()}-p-{stem}"


def toml_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_queries(document: Mapping[str, Any], rows: Sequence[tuple[str, str, str]]) -> tuple[str, str]:
    """The queries file and its provenance sidecar, from (kind, item, query) rows and the proofs of each item."""
    items = {entry["item"]: entry for entry in document["items"]}
    lines = [
        "# Second held-out queries, generated by eval/heldout2_proofs.py render; edit eval/heldout2/ and run it again.",
        "# One query per sampled item, written from the item alone; the relevant files are its proofs (rule or judgement).",
        "",
    ]
    sources: dict[str, dict[str, str]] = {}
    for kind, item, query in rows:
        files = items[item]["files"] if item in items else []
        if not files:
            raise ValueError(f"{item}: no proof, the item cannot be a query")
        qid = query_id(item)
        if qid in sources:
            raise ValueError(f"{item}: two items share the id {qid}")
        repo = item.split("#")[0].split(":")[0]
        basis = "judgement" if any(f["basis"] == "judgement" for f in files) else "rule"
        sources[qid] = {"kind": kind, "source": f"{'issue' if kind == 'issue' else 'docs page'} {item}", "basis": basis}
        lines += [
            f"# source: {sources[qid]['source']} (proofs by {basis})",
            "[[queries]]",
            f"id = {toml_string(qid)}",
            f"stratum = {toml_string(kind)}",
            f"query = {toml_string(query)}",
            "relevant = [" + ", ".join(toml_string(f"github.com/{repo}/{f['path']}") for f in files) + "]",
            "",
        ]
    return "\n".join(lines), json.dumps(sources, indent=2, ensure_ascii=False) + "\n"


def check(document: Mapping[str, Any]) -> list[str]:
    """Every proof of the file against the clones: it exists at the pin, and its pattern matches where one is named."""
    frame = json.loads(FRAME.read_bytes())
    problems = []
    for entry in document["items"]:
        repo = entry["item"].split("#")[0].split(":")[0]
        pin = frame["repos"][repo]["pin"]
        for proof in entry["files"]:
            text = text_at(repo, pin, proof["path"])
            if text is None:
                problems.append(f"{entry['item']}: {proof['path']} is not at the pin")
            elif proof.get("pattern") and proof["pattern"] not in text:
                problems.append(f"{entry['item']}: {proof['path']} does not hold {proof['pattern']!r}")
    return problems


def main(argv: Sequence[str]) -> int:
    if argv[:1] == ["build"]:
        PROOFS.write_text(json.dumps(build(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"proofs -> {PROOFS} (sha256 {hashlib.sha256(PROOFS.read_bytes()).hexdigest()})")
        return 0
    if argv[:1] == ["prune"]:
        document = json.loads(PROOFS.read_text(encoding="utf-8"))
        dropped = prune(document)
        PROOFS.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print("\n".join(dropped) or "nothing to drop")
        print(f"proofs -> {PROOFS} (sha256 {hashlib.sha256(PROOFS.read_bytes()).hexdigest()})")
        return 0
    if argv[:1] == ["judge"]:
        document = json.loads(PROOFS.read_text(encoding="utf-8"))
        apply_judgements(document, json.loads(JUDGEMENTS.read_text(encoding="utf-8")))
        PROOFS.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"judgements -> {PROOFS} (sha256 {hashlib.sha256(PROOFS.read_bytes()).hexdigest()})")
        return 0
    if argv[:1] == ["render"]:
        document = json.loads(PROOFS.read_text(encoding="utf-8"))
        pairs = [line.split("\t", 1) for line in QUERIES.read_text(encoding="utf-8").splitlines() if line.strip()]
        rows = [(head.split(":", 1)[0], head.split(":", 1)[1], query) for head, query in pairs]
        toml_text, sources_text = render_queries(document, rows)
        tomllib.loads(toml_text)
        OUT_QUERIES.write_text(toml_text, encoding="utf-8")
        OUT_SOURCES.write_text(sources_text, encoding="utf-8")
        for path in (OUT_QUERIES, OUT_SOURCES):
            print(f"{path.name} (sha256 {hashlib.sha256(path.read_bytes()).hexdigest()})")
        return 0
    if argv[:1] == ["--check"]:
        problems = check(json.loads(PROOFS.read_text(encoding="utf-8")))
        print("\n".join(problems) or "every proof is at its pin and matches its pattern")
        return 1 if problems else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

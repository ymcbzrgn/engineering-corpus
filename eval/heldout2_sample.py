"""A seeded random sample of items for a second held-out query set, so its queries are not picked by their writer.

Why: the first held-out set (eval/heldout_queries.py) is spent for tuning: its miss list fed ranking changes. The v0.1
headline should describe the engine people install, which carries those changes, so a fresh set is needed, and the
person who writes the queries must not choose what they are about. This script draws the items; another person
writes one query per item, from that item alone, without looking at any engine's results, the miss lists or the levers.

The repositories are the same 13 of the 14 in the multi-repo index (no ranking setting was tuned on them; microsoft/
markitdown is also in the gate and is left out, as in eval/heldout_queries.py), because our answers are recorded on that
index. Items: public issues, and documentation pages at the pinned commit. Not used: a layout query (it is not an item
that someone else wrote), and any issue or page the first set used.

Two steps, so the draw can be checked by anyone with the frame:
  frame   (network, one `gh api` request at a time, 3 seconds apart): per repository, up to 100 of the latest public
          issues (not pull requests) created on or before the pinned commit's date, and every documentation page of
          the pinned commit (Markdown or reStructuredText under a docs-like folder, or a top-level README,
          ARCHITECTURE or CONTRIBUTING; 1,500 to 60,000 bytes; no translation, changelog, licence or vendored file).
          Written to eval/heldout2/frame.json.
  sample  (no network): the seed is the first 16 hex digits of the frame file's sha256, so nobody chooses it. For each
          kind the repositories take turns in a seeded order and each gives its next item of a seeded shuffle of the
          items not used by the first set: 26 issues and 14 documentation pages, then 4 and 2 spares, to be used in
          order when an item cannot be turned into a question. Written to eval/heldout2/sample.json with the frame's
          sha256.
  --check re-derives the sample from the frame and fails if the file differs.

Usage (from the engine folder): python3 -I eval/heldout2_sample.py frame | sample | --check
"""

# ruff: noqa: S603, S607, S311 (fixed `gh` and `git` commands on public repositories and our own clones; a seeded
# draw, not a secret)

import hashlib
import json
import random
import re
import subprocess
import sys
import time
import tomllib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
FOLDER = HERE / "heldout2"
FRAME = FOLDER / "frame.json"
SAMPLE = FOLDER / "sample.json"
CLONES = HERE.parent / "data" / "compare" / "repos" / "github.com"
LEFT_OUT = "microsoft/markitdown"
KINDS = ("issue", "docs-page")
QUOTA = {"issue": 26, "docs-page": 14}
SPARES = {"issue": 4, "docs-page": 2}
ISSUES_PER_REPO = 100
PACE_SECONDS = 3
PAGE_BYTES = (1_500, 60_000)
_DOC_EXT = (".md", ".mdx", ".rst")
_DOC_DIR = {"docs", "doc", "documentation", "guide", "guides", "wiki", "manual", "reference", "handbook"}
_TOP_LEVEL = {"readme", "architecture", "contributing"}
_NOT_A_PAGE = re.compile(
    r"(^|/)(locales?|i18n|translations?|node_modules|vendor|third_party|\.github|\.claude|\.agent)(/|$)"
    r"|(^|/)(changelog|changes|history|license|licence|notice|code_of_conduct|security)[^/]*$"
    r"|(^|/)readme[._-][a-z]{2}([._-][a-z]{2,4})?\.[a-z]+$",
    re.IGNORECASE,
)


def seed_of(frame_bytes: bytes) -> int:
    """The seed: the first 16 hex digits of the frame file's sha256, so no one picks it."""
    return int(hashlib.sha256(frame_bytes).hexdigest()[:16], 16)


def item_id(kind: str, item: Mapping[str, Any]) -> str:
    return f"{item['repo']}#{item['number']}" if kind == "issue" else f"{item['repo']}:{item['path']}"


def is_page(path: str, size: int) -> bool:
    """A documentation page of the frame: a Markdown or reStructuredText file of a reasonable size, under a docs-like
    folder or one of the few top-level files that document a project, and not a translation or a vendored file."""
    low = path.lower()
    if not low.endswith(_DOC_EXT) or _NOT_A_PAGE.search(path) or not PAGE_BYTES[0] <= size <= PAGE_BYTES[1]:
        return False
    parts = low.split("/")
    if len(parts) == 1:
        return parts[0].rsplit(".", 1)[0] in _TOP_LEVEL
    return any(part in _DOC_DIR for part in parts[:-1])


def pick(frame: Mapping[str, Any], used: Mapping[str, set[str]], seed: int) -> dict[str, Any]:
    """The draw: per kind, the repositories take turns in a seeded order, each giving the next item of its seeded
    shuffle (items the first set used are never in it); the first `QUOTA` items are the sample, the next `SPARES` the
    spares."""
    chosen: list[dict[str, Any]] = []
    for kind in KINDS:
        rng = random.Random(f"{seed}:{kind}")
        key = "issues" if kind == "issue" else "pages"
        queues: dict[str, list[dict[str, Any]]] = {}
        for repo in sorted(frame["repos"]):
            items = [
                {"kind": kind, "repo": repo, **item}
                for item in frame["repos"][repo][key]
                if item_id(kind, {"repo": repo, **item}) not in used[kind]
            ]
            items.sort(key=lambda item: item_id(kind, item))
            rng.shuffle(items)
            queues[repo] = items
        order = rng.sample(sorted(queues), len(queues))
        taken: list[dict[str, Any]] = []
        want = QUOTA[kind] + SPARES[kind]
        while len(taken) < want and any(queues.values()):
            for repo in order:
                if queues[repo] and len(taken) < want:
                    taken.append(queues[repo].pop(0))
        if len(taken) < want:
            raise ValueError(f"the frame holds only {len(taken)} unused {kind} items, {want} are needed")
        for position, item in enumerate(taken, start=1):
            chosen.append({**item, "position": position, "spare": position > QUOTA[kind]})
    return {"seed": seed, "quota": QUOTA, "spares": SPARES, "items": chosen}


def used_by_the_first_set() -> dict[str, set[str]]:
    """The issues and the pages the first held-out set was written from or labelled, by item id."""
    sources = json.loads((HERE / "heldout_sources.json").read_text(encoding="utf-8"))
    issues = {
        f"{m.group(1).lower()}#{m.group(2)}"
        for entry in sources.values()
        if (m := re.match(r"issue (\S+)#(\d+)", entry["source"]))
    }
    queries = tomllib.loads((HERE / "heldout_queries.toml").read_text(encoding="utf-8"))["queries"]
    pages = {
        f"{'/'.join(doc.split('/')[1:3])}:{'/'.join(doc.split('/')[3:])}" for q in queries for doc in q["relevant"]
    }
    return {"issue": issues, "docs-page": pages}


def repositories() -> dict[str, str]:
    """The 13 repositories, as owner/name in lower case, with their pinned commits (eval/compare.toml)."""
    entries = tomllib.loads((HERE / "compare.toml").read_text(encoding="utf-8"))["repos"]
    pins = {e["url"].removeprefix("https://github.com/").lower(): e["commit"] for e in entries}
    pins.pop(LEFT_OUT)
    return dict(sorted(pins.items()))


def _git(repo: str, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(CLONES / f"{repo}.git"), *args], capture_output=True, text=True, check=True, encoding="utf-8"
    )
    return out.stdout


def _issues(repo: str, until: str) -> list[dict[str, Any]]:
    """Up to ISSUES_PER_REPO of the latest public issues created by `until`, newest first; no pull requests."""
    found: list[dict[str, Any]] = []
    page = 1
    while len(found) < ISSUES_PER_REPO:
        time.sleep(PACE_SECONDS)
        out = subprocess.run(
            ["gh", "api", f"repos/{repo}/issues?state=all&per_page=100&sort=created&direction=desc&page={page}"],
            capture_output=True,
            text=True,
            check=True,
            encoding="utf-8",
        )
        rows = json.loads(out.stdout)
        if not rows:
            break
        for row in rows:
            if "pull_request" not in row and row["created_at"] <= until and row["title"].strip():
                found.append(
                    {
                        "number": row["number"],
                        "title": row["title"].strip(),
                        "url": row["html_url"],
                        "created": row["created_at"],
                    }
                )
        page += 1
    return found[:ISSUES_PER_REPO]


def build_frame() -> dict[str, Any]:
    repos: dict[str, Any] = {}
    for repo, pin in repositories().items():
        until = _git(repo, "show", "-s", "--format=%cI", pin).strip()
        pages = []
        for line in _git(repo, "ls-tree", "-r", "-l", pin).splitlines():
            meta, _, path = line.partition("\t")
            size = meta.split()[3]
            if size.isdigit() and is_page(path, int(size)):
                pages.append({"path": path, "bytes": int(size), "url": f"https://github.com/{repo}/blob/{pin}/{path}"})
        repos[repo] = {
            "pin": pin,
            "pin_date": until,
            "issues": _issues(repo, until),
            "pages": sorted(pages, key=lambda p: p["path"]),
        }
        print(f"{repo}: {len(repos[repo]['issues'])} issues, {len(pages)} pages", file=sys.stderr)
    return {"schema": 1, "built": datetime.now(UTC).strftime("%Y-%m-%d"), "repos": repos}


def draw(frame_bytes: bytes) -> dict[str, Any]:
    result = pick(json.loads(frame_bytes), used_by_the_first_set(), seed_of(frame_bytes))
    return {"frame_sha256": hashlib.sha256(frame_bytes).hexdigest(), **result}


def main(argv: Sequence[str]) -> int:
    if argv[:1] == ["frame"]:
        FOLDER.mkdir(exist_ok=True)
        FRAME.write_text(json.dumps(build_frame(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"frame -> {FRAME} (sha256 {hashlib.sha256(FRAME.read_bytes()).hexdigest()})")
        return 0
    if argv[:1] == ["sample"]:
        SAMPLE.write_text(json.dumps(draw(FRAME.read_bytes()), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"sample -> {SAMPLE} (sha256 {hashlib.sha256(SAMPLE.read_bytes()).hexdigest()})")
        return 0
    if argv[:1] == ["--check"]:
        expected = json.dumps(draw(FRAME.read_bytes()), indent=1, ensure_ascii=False) + "\n"
        if SAMPLE.read_text(encoding="utf-8") != expected:
            print("the sample is not the draw of the frame: run `sample`", file=sys.stderr)
            return 1
        print("the sample is the draw of the frame")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

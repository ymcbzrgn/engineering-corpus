"""Resolve the gold evidence of the tool-comparison question file (read-only).

  python3 -I resolve_evidence.py questions-draft.json questions-resolved.json [--engine <engine folder>] [--head]

For every evidence item of a must-have:
  {repo, path, pattern}    the line(s) where the regex matches `path` at the repo's PINNED commit, read from the bare
                           clone with `git grep -n -E`, no network. The item gets `commit` (the pin) and `lines`
                           (first match; all match lines in `all_lines`).
  {release, tag, quote}    the quote must occur in the release's notes
                           (`gh api repos/<owner>/<name>/releases/tags/<tag>`, read-only GitHub API);
                           the item gets `published` (the release date).
With --head each file item is also looked up at the repo's CURRENT default branch
(`gh api repos/<o>/<n>/contents/<path>`, raw, read-only): the other tools answer from HEAD, so a gold fact that no
longer holds there must be replaced before the freeze. The item gets `head_lines` (first match line at HEAD).
Exit 1 and a list when any item does not resolve: a question whose gold cannot be found is not ready to freeze.
The pins are the engine's own (bakeoff/corpus.toml for the gate index, eval/compare.toml for the night index).
"""

import argparse
import json
import subprocess
import sys
import tomllib
from pathlib import Path


def pins_of(engine: Path) -> dict[str, tuple[str, Path]]:
    out = {}
    for toml, root in (
        ("bakeoff/corpus.toml", "data/repos/github.com"),
        ("eval/compare.toml", "data/compare/repos/github.com"),
    ):
        for repo in tomllib.loads((engine / toml).read_text(encoding="utf-8"))["repos"]:
            name = repo["url"].split("github.com/")[1].lower()
            out.setdefault(f"github.com/{name}", (repo["commit"], engine / root / f"{name}.git"))
    return out


def resolve_file(item: dict, pins: dict) -> str | None:
    pin = pins.get(item["repo"])
    if pin is None:
        return f"{item['repo']} is not in the engine's pins"
    commit, clone = pin
    if not clone.is_dir():
        return f"no clone of {item['repo']} at {clone}"
    done = subprocess.run(  # noqa: S603  (read-only `git grep` on a bare clone; `git` is found on PATH on purpose)
        ["git", "-C", str(clone), "grep", "-n", "-E", item["pattern"], commit, "--", item["path"]],  # noqa: S607
        capture_output=True,
        text=True,
    )
    lines = [
        int(parts[2])
        for parts in (line.split(":", 3) for line in done.stdout.splitlines())
        if len(parts) == 4 and parts[2].isdigit()
    ]  # <commit>:<path>:<line>:<text>
    if not lines:
        return f"pattern {item['pattern']!r} not found in {item['repo']}@{commit[:7]} {item['path']}"
    item["commit"], item["lines"], item["all_lines"] = commit, lines[0], lines
    return None


def resolve_head(item: dict) -> str | None:
    import re

    owner_name = item["repo"].split("github.com/")[1]
    done = subprocess.run(  # noqa: S603  (read-only `gh api`; `gh` is found on PATH on purpose)
        ["gh", "api", "-H", "Accept: application/vnd.github.raw", f"repos/{owner_name}/contents/{item['path']}"],  # noqa: S607
        capture_output=True,
        text=True,
    )
    if done.returncode:
        return f"{owner_name} {item['path']} not readable at HEAD: {done.stderr.strip()[:80]}"
    hits = [n for n, line in enumerate(done.stdout.splitlines(), 1) if re.search(item["pattern"], line)]
    if not hits:
        return f"pattern {item['pattern']!r} no longer found at HEAD in {owner_name} {item['path']}"
    item["head_lines"] = hits[0]
    return None


def resolve_release(item: dict) -> str | None:
    owner_name = item["release"].split("github.com/")[1]
    done = subprocess.run(  # noqa: S603  (read-only `gh api`; `gh` is found on PATH on purpose)
        ["gh", "api", f"repos/{owner_name}/releases/tags/{item['tag']}"],  # noqa: S607
        capture_output=True,
        text=True,
    )
    if done.returncode:
        return f"release {owner_name}@{item['tag']} not readable: {done.stderr.strip()[:80]}"
    release = json.loads(done.stdout)
    if item["quote"] not in (release.get("body") or ""):
        return f"quote {item['quote']!r} not in the notes of {owner_name}@{item['tag']}"
    item["published"] = release["published_at"][:10]
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("questions", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument(
        "--head", action="store_true", help="also read every file item at the repo's current default branch"
    )
    ap.add_argument(
        "--engine",
        type=Path,
        default=Path.cwd(),
        help="the engine folder with data/ clones (default: the current folder)",
    )
    args = ap.parse_args()
    doc = json.loads(args.questions.read_text(encoding="utf-8"))
    pins = pins_of(args.engine)
    problems = []
    for question in doc["questions"]:
        for must in question["must_have"]:
            for item in must["evidence"]:
                why = resolve_release(item) if "release" in item else resolve_file(item, pins)
                if why:
                    problems.append(f"{must['id']}: {why}")
                elif args.head and "release" not in item:
                    why = resolve_head(item)
                    if why:
                        problems.append(f"{must['id']}: HEAD: {why}")
    args.out.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    items = sum(len(m["evidence"]) for q in doc["questions"] for m in q["must_have"])
    print(
        f"{len(doc['questions'])} questions, {sum(len(q['must_have']) for q in doc['questions'])} must-haves, "
        f"{items} evidence items, {len(problems)} unresolved"
    )
    for line in problems:
        print("  UNRESOLVED", line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

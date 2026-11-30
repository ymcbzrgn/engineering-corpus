"""What the held-out sets' numbers rest on, frozen so a silent change is refused.

The gate's queries are frozen in `eval/benchmark/manifest.json` (`bench/frozen.py`). The two held-out sets are published
as tracked files the same way (`bench/held_out.py`), and each set's folder holds its own `manifest.json` of what its
numbers rest on:
- the queries (the toml file, read as `corpus bench` reads it) with the kind of source each came from;
- the source file (where each query came from: an issue, a docs page or the file layout; never the text of one);
- the pinned commits of the repositories (the header of the first set's query file, the frame of the second);
- every tool's recorded answers, in rank order, as paths only;
- the judge's grades and the post-pin files, once the set is graded (`status` stays `recorded` until then);
- the second judges' grades and `judges.json` (the agreement figures), for a set that has them (`labels-haiku.json`,
  `labels-opus.json`, `judges.json`: the first set); a set without them has no such parts and keeps its digest;
- the meta file (the days, the judge, the queries left out).

It is a separate manifest on purpose: the gate manifest's digest is in every published report, so adding a component
to it would make every published number stale. Everything is hashed as parsed content, never as raw bytes: a comment,
a blank line or a Windows line ending does not trip the check, and a changed grade, a moved rank or a changed pin does.
`check` says what moved and ends with REGENERATE; a test runs the same check, so a silent change fails the suite.
The manifest holds counts, pins and digests and no text of any repository.

    python -m engineering_corpus.bench.held_out_frozen check [--set 1|2]
    python -m engineering_corpus.bench.held_out_frozen write [--set 1|2] [--frozen-on 2026-11-26]
"""

import argparse
import datetime
import json
import re
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from engineering_corpus.bench.frozen import digest
from engineering_corpus.bench.held_out import SET_1, SET_2, HeldOutError, Spec, _json
from engineering_corpus.bench.run import merged_queries

SCHEMA = 1
MANIFEST = "manifest.json"
STATUSES = ("recorded", "final")
COMPONENTS = (
    "queries",
    "sources",
    "pins",
    "answers",
    "labels",
    "post-pin",
    "meta",
    "labels-haiku",
    "labels-opus",
    "judges",
)
# Parts a set may have besides the main grades: named by the part, found in the set's folder.
SECOND_JUDGES = {"labels-haiku": "labels-haiku.json", "labels-opus": "labels-opus.json", "judges": "judges.json"}
FRAME_2 = "eval/heldout2/frame.json"
PIN_LINE = re.compile(r"^#\s+(\S+/\S+)@([0-9a-f]{40})\s*$", re.M)
SHA = re.compile(r"[0-9a-f]{64}")
REGENERATE = (
    "Regenerate on purpose with `python -m engineering_corpus.bench.held_out_frozen write` "
    "(add `--set 1` or `--set 2`). "
    "Regenerating changes the set's digest, so every number published from the old inputs is stale and has to be "
    "computed again."
)


def _spec(number: int) -> Spec:
    return SET_2 if number == 2 else SET_1


def _optional(folder: Path, name: str) -> Any:
    path = folder / name
    return _json(path) if path.exists() else None


def pins(root: Path, spec: Spec) -> dict[str, str]:
    """repo -> pinned commit: from the header of the first set's query file, from the second set's frame."""
    if spec.folder == SET_2.folder:
        frame = _json(root / FRAME_2)
        try:
            found = {repo: info["pin"] for repo, info in frame["repos"].items()}
        except (KeyError, TypeError, AttributeError) as error:
            raise HeldOutError(f"{FRAME_2}: expected repos with a `pin` each") from error
    else:
        found = dict(PIN_LINE.findall((root / spec.queries).read_text(encoding="utf-8")))
    if not found or not all(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) for sha in found.values()):
        raise HeldOutError(f"{spec.queries}: no pinned commits found (one `owner/name@<40 hex>` line each)")
    return dict(sorted(found.items()))


def _answers_part(spec: Spec, answers: Any) -> dict[str, Any]:
    tools = {
        tool: {"queries": len(by_query), "files": sum(len(files) for files in by_query.values())}
        for tool, by_query in sorted(answers.items())
    }
    return {"file": f"{spec.folder}/answers.json", "tools": tools, "sha256": digest(answers)}


def _grades_part(spec: Spec, name: str, document: Any) -> dict[str, Any] | None:
    if document is None:
        return None
    part: dict[str, Any] = {
        "file": f"{spec.folder}/{name}",
        "queries": len(document),
        "files": sum(len(files) for files in document.values()),
        "sha256": digest(document),
    }
    if name.startswith("labels"):
        part["grades"] = part.pop("files")
    return part


def inputs(root: Path, spec: Spec) -> dict[str, Any]:
    """The frozen parts of one set, read from the tracked files under `root`; a missing one is refused."""
    sources = _json(root / spec.sources)
    queries = merged_queries([root / spec.queries])
    try:
        content = sorted(
            (
                {
                    "id": q.id,
                    "query": q.query,
                    "relevant": sorted(q.relevant),
                    "proof": sorted(q.proof),
                    "kind": sources[q.id]["kind"],
                }
                for q in queries
            ),
            key=lambda item: item["id"],
        )
    except KeyError as error:
        raise HeldOutError(f"{spec.sources}: no source for query {error.args[0]}") from error
    folder = root / spec.folder
    commits = pins(root, spec)
    parts: dict[str, Any] = {
        "queries": {
            "file": spec.queries,
            "count": len(queries),
            "kinds": dict(sorted(Counter(item["kind"] for item in content).items())),
            "sha256": digest(content),
        },
        "sources": {"file": spec.sources, "count": len(sources), "sha256": digest(sources)},
        "pins": {"count": len(commits), "commits": commits, "sha256": digest(commits)},
        "answers": _answers_part(spec, _json(folder / "answers.json")),
        "labels": _grades_part(spec, "labels.json", _optional(folder, "labels.json")),
        "post-pin": _grades_part(spec, "post-pin.json", _optional(folder, "post-pin.json")),
        "meta": {"file": f"{spec.folder}/meta.json", "sha256": digest(_json(folder / "meta.json"))},
    }
    for part, name in SECOND_JUDGES.items():
        if (document := _optional(folder, name)) is not None:
            parts[part] = (
                {"file": f"{spec.folder}/{name}", "sha256": digest(document)}
                if part == "judges"
                else _grades_part(spec, name, document)
            )
    return parts


def _status(parts: dict[str, Any]) -> str:
    return "final" if parts["labels"] is not None else "recorded"


def manifest_path(root: Path, spec: Spec) -> Path:
    return root / spec.folder / MANIFEST


def write(root: Path, spec: Spec, *, frozen_on: str) -> Path:
    """Freeze one set's inputs. Done on purpose, never by a test or a run; it makes every number published from the old
    inputs stale. The status follows the files: `final` once the grades exist, `recorded` before."""
    parts = inputs(root, spec)
    manifest = {
        "schema": SCHEMA,
        "set": 1 if spec is SET_1 or spec.folder == SET_1.folder else 2,
        "status": _status(parts),
        "frozen_on": frozen_on,
        "digest": digest(parts),
        "components": parts,
    }
    path = manifest_path(root, spec)
    path.write_text(json.dumps(manifest, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    return path


def _load(root: Path, spec: Spec) -> dict[str, Any] | None:
    path = manifest_path(root, spec)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def manifest_digest(root: Path, spec: Spec) -> str | None:
    """The digest the set's manifest records, or None when nothing is frozen."""
    manifest = _load(root, spec)
    value = manifest.get("digest") if manifest else None
    return value if isinstance(value, str) else None


def _short(value: Any) -> Any:
    return value[:12] if isinstance(value, str) and SHA.fullmatch(value) else value


def _moved(name: str, frozen: Any, now: Any) -> list[str]:
    if isinstance(frozen, dict) and isinstance(now, dict):
        lines = [
            f"{name}: {key} {_short(now.get(key))!r} (frozen {_short(frozen.get(key))!r})"
            for key in sorted({*frozen, *now})
            if now.get(key) != frozen.get(key)
        ]
        return lines or [f"{name}: changed"]
    return [f"{name}: {_short(now)!r} (frozen {_short(frozen)!r})"]


def check(root: Path, spec: Spec) -> list[str]:
    """What moved since the freeze, one line each, ending with REGENERATE; an empty list when nothing did."""
    where = f"{spec.folder}/{MANIFEST}"
    manifest = _load(root, spec)
    if manifest is None:
        return [f"{where}: no manifest, so nothing is frozen", REGENERATE]
    frozen = manifest.get("components")
    if not isinstance(frozen, dict):
        return [f"{where}: no components", REGENERATE]
    now = inputs(root, spec)
    problems: list[str] = []
    if manifest.get("digest") != digest(frozen):
        problems.append(f"{where}: its digest is not the digest of its components (edited by hand?)")
    status = manifest.get("status")
    if status not in STATUSES:
        problems.append(f"{where}: status {status!r} is not one of {STATUSES}")
    elif status != _status(now):
        problems.append(
            f"{where}: status is {status!r} but the grades are {'there' if now['labels'] else 'not there'} now"
        )
    for name in COMPONENTS:
        if now.get(name) != frozen.get(name):
            problems += _moved(name, frozen.get(name), now.get(name))
    return [*problems, REGENERATE] if problems else []


def _summary(root: Path, spec: Spec) -> str:
    manifest = _load(root, spec) or {}
    parts = manifest.get("components", {})
    graded = parts.get("labels")
    state = f"{graded['grades']} grades" if graded else "recorded, not graded"
    return (
        f"{parts['queries']['count']} queries, {parts['pins']['count']} repositories pinned, {state}, "
        f"digest {str(manifest.get('digest'))[:12]}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.held_out_frozen",
        description="check or regenerate the held-out sets' frozen inputs (eval/benchmark/held-out*/manifest.json)",
    )
    parser.add_argument("action", choices=["check", "write"])
    parser.add_argument("--root", type=Path, default=Path("."), help="the repo folder (default: the current one)")
    parser.add_argument("--set", choices=["1", "2", "all"], default="all", help="which set (default: both)")
    parser.add_argument("--frozen-on", default=None, help="write: the day of the freeze (default: today)")
    args = parser.parse_args(argv)
    specs = [SET_1, SET_2] if args.set == "all" else [_spec(int(args.set))]
    failed = False
    for spec in specs:
        number = 1 if spec.folder == SET_1.folder else 2
        try:
            if args.action == "write":
                day = args.frozen_on or datetime.date.today().isoformat()
                path = write(args.root, spec, frozen_on=day)
                print(f"froze held-out set {number} in {path}: {_summary(args.root, spec)}")
                continue
            problems = check(args.root, spec)
        except (HeldOutError, OSError, ValueError) as error:
            print(f"corpus: held-out set {number}: {error}", file=sys.stderr)
            failed = True
            continue
        if problems:
            print(f"held-out set {number}:\n" + "\n".join(problems), file=sys.stderr)
            failed = True
        else:
            print(f"held-out set {number}: frozen inputs match: {_summary(args.root, spec)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

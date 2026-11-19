"""What the benchmark's numbers rest on, frozen so a rerun can be checked against it.

A rerun is only comparable when it asks the same questions the same way and scores them against the same labels, so
those are frozen in `eval/benchmark/manifest.json`:
- the queries (both files, merged as `corpus bench` merges them) and how many fall in track A and in track B;
- the keyword form of every query, which one fixed rule makes (`bench/forms.py`), and the committed copy of its output;
- the pinned commits (repo to commit; the rest of `bakeoff/corpus.toml` may change without moving a number);
- the requests each tool is sent, per tool, query form and track: not only the query files, because the Sourcegraph,
  GitHub and searchcode query strings, `count:` and `perPage`, our `k` and the track B forms all come from code;
- the judge's labels, once the judge round is in (`status` stays `provisional` until then);
- how it is scored: the metrics, the tokenizer and the judge depth.

Everything is hashed as parsed content, never as raw bytes: a comment, a blank line or a Windows line ending does not
trip the check, and a changed `relevant` list does. `check` returns what moved, also when the manifest's own digest
was edited by hand or it says `final` without labels, and ends with REGENERATE. The digest of the frozen parts goes
into every report the harness writes (`bench/report.py`), so a published number names the inputs it came from.

    python -m engineering_corpus.bench.frozen check
    python -m engineering_corpus.bench.frozen write [--labels qrels.json] [--status final]
"""

import argparse
import datetime
import hashlib
import json
import platform
import sys
from collections import Counter
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

from engineering_corpus.bench.forms import keywords
from engineering_corpus.bench.pool import DEFAULT_QUERIES, POOL_DEPTH
from engineering_corpus.bench.public import (
    GITHUB,
    SEARCHCODE,
    SOURCEGRAPH,
    TRACK_B_METHOD,
    pins_from,
    track_plan,
)
from engineering_corpus.bench.run import TOKENIZER, load_judged, merged_queries
from engineering_corpus.bench.score import RELEVANT_GRADE
from engineering_corpus.bench.store import canonical
from engineering_corpus.bench.tools import OURS, ours_request, track_a, track_b
from engineering_corpus.evaluate import METRICS, SeedQuery

SCHEMA = 1
FOLDER = Path("eval/benchmark")
MANIFEST = FOLDER / "manifest.json"
KEYWORDS = FOLDER / "keywords.json"
LABELS = FOLDER / "labels.json"
PINS_FILE = Path("bakeoff/corpus.toml")
STATUSES = ("provisional", "final")
FORMS = ("keywords", "query")
TOOLS = (OURS, SOURCEGRAPH, SEARCHCODE, GITHUB)
COMPONENTS = ("queries", "keywords", "pins", "requests", "labels", "scoring")
REGENERATE = (
    "Regenerate on purpose with `python -m engineering_corpus.bench.frozen write` (add `--labels <qrels.json>` and "
    "`--status final` once the judge round is in). Regenerating changes the manifest digest, so every published number "
    "made from the old inputs is stale and has to be computed again."
)


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def _queries(root: Path) -> list[SeedQuery]:
    return merged_queries([root / path for path in DEFAULT_QUERIES])


def _query_part(queries: list[SeedQuery]) -> dict[str, Any]:
    content = sorted(
        (
            {
                "id": q.id,
                "query": q.query,
                "relevant": sorted(q.relevant),
                "stratum": q.stratum,
                "proof": sorted(q.proof),
            }
            for q in queries
        ),
        key=lambda item: item["id"],
    )
    strata = Counter(q.stratum or "unlabelled" for q in queries)
    return {
        "files": [str(path) for path in DEFAULT_QUERIES],
        "count": len(queries),
        "track_a": len(track_a(queries)),
        "track_b": len(track_b(queries)),
        "strata": dict(sorted(strata.items())),
        "sha256": digest(content),
    }


def keyword_table(queries: list[SeedQuery]) -> dict[str, str]:
    """Every query's keyword form, as the fixed rule makes it today."""
    return {q.id: keywords(q.query) for q in sorted(queries, key=lambda q: q.id)}


def _request_part(queries: list[SeedQuery], pins: dict[str, str]) -> dict[str, Any]:
    """The requests each tool is sent, per track, tool and form, as the real builders make them."""
    part: dict[str, Any] = {}
    for track, chosen in (("A", track_a(queries)), ("B", track_b(queries))):
        for tool in TOOLS:
            for form in ("query",) if tool == OURS else FORMS:
                entry: dict[str, Any] = {}
                if tool == OURS:
                    requests = [ours_request(q) for q in chosen]
                else:
                    build, _ = track_plan(tool, track)
                    requests = build(tool, chosen, form, pins)
                    if track == "B":
                        entry["method"] = TRACK_B_METHOD[tool]
                part[f"{track}/{tool}/{form}"] = {"requests": len(requests), **entry, "sha256": digest(requests)}
    return part


def _label_part(root: Path) -> dict[str, Any] | None:
    path = root / LABELS
    if not path.exists():
        return None
    labels = load_judged(path)
    return {"queries": len(labels), "grades": sum(len(grades) for grades in labels.values()), "sha256": digest(labels)}


def inputs(root: Path) -> dict[str, Any]:
    """The frozen parts, recomputed from the files and the code in `root`."""
    queries = _queries(root)
    pins = pins_from(root / PINS_FILE)
    return {
        "queries": _query_part(queries),
        "keywords": {"count": len(queries), "sha256": digest(keyword_table(queries))},
        "pins": {"commits": dict(sorted(pins.items())), "sha256": digest(pins)},
        "requests": _request_part(queries, pins),
        "labels": _label_part(root),
        "scoring": {
            "metrics": list(METRICS),
            "tokenizer": TOKENIZER,
            "judge_depth": POOL_DEPTH,
            "relevant_grade": RELEVANT_GRADE,
        },
    }


def _version(package: str) -> str | None:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def write(root: Path, *, labels: Path | None = None, status: str = "provisional", frozen_on: str) -> Path:
    """Freeze the inputs under `root`: the keyword forms, the labels when given, and the manifest. Done on purpose,
    never by a test or a run; it makes every number published from the old inputs stale."""
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}, not {status!r}")
    (root / FOLDER).mkdir(parents=True, exist_ok=True)
    if labels is not None:
        try:
            grades = load_judged(labels)
        except (OSError, ValueError) as exc:
            raise ValueError(f"labels: {exc}") from exc
        (root / LABELS).write_text(json.dumps(grades, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    table = keyword_table(_queries(root))
    (root / KEYWORDS).write_text(
        json.dumps(table, sort_keys=True, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    parts = inputs(root)
    manifest = {
        "schema": SCHEMA,
        "status": status,
        "frozen_on": frozen_on,
        "digest": digest(parts),
        "components": parts,
        "environment": {
            "python": platform.python_version(),
            "ranx": _version("ranx"),
            "tiktoken": _version("tiktoken"),
        },
    }
    path = root / MANIFEST
    path.write_text(json.dumps(manifest, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    return path


def _load(root: Path) -> dict[str, Any] | None:
    path = root / MANIFEST
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def manifest_digest(root: Path) -> str | None:
    """The digest the manifest records for the frozen inputs, or None when nothing is frozen."""
    manifest = _load(root)
    value = manifest.get("digest") if manifest else None
    return value if isinstance(value, str) else None


def _moved(name: str, frozen: Any, now: Any) -> list[str]:
    if isinstance(frozen, dict) and isinstance(now, dict) and name != "requests":
        lines = [
            f"{name}: {key} {now.get(key)!r} (frozen {frozen.get(key)!r})"
            for key in sorted({*frozen, *now})
            if now.get(key) != frozen.get(key)
        ]
        return lines or [f"{name}: changed"]
    if isinstance(frozen, dict) and isinstance(now, dict):
        keys = sorted({*frozen, *now})
        lines = [f"{name}: {key} changed" for key in keys if now.get(key) != frozen.get(key)]
        return lines or [f"{name}: changed"]
    return [f"{name}: {now!r} (frozen {frozen!r})"]


def check(root: Path) -> list[str]:
    """What moved since the freeze, one line each, ending with REGENERATE; an empty list when nothing did."""
    manifest = _load(root)
    if manifest is None:
        return [f"{MANIFEST}: no manifest, so nothing is frozen", REGENERATE]
    frozen = manifest.get("components")
    if not isinstance(frozen, dict):
        return [f"{MANIFEST}: no components", REGENERATE]
    now = inputs(root)
    problems: list[str] = []
    # The digest is what every report carries, so a hand-edited one must not pass while the components still match.
    if manifest.get("digest") != digest(frozen):
        problems.append(f"{MANIFEST}: its digest is not the digest of its components (edited by hand?)")
    status = manifest.get("status")
    if status not in STATUSES:
        problems.append(f"{MANIFEST}: status {status!r} is not one of {STATUSES}")
    elif status == "final" and frozen.get("labels") is None:
        problems.append(f"{MANIFEST}: status is final, but no labels are frozen")
    for name in COMPONENTS:
        if now.get(name) != frozen.get(name):
            problems += _moved(name, frozen.get(name), now.get(name))
    keyword_file = root / KEYWORDS
    expected = keyword_table(_queries(root))
    try:
        committed = json.loads(keyword_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        committed = None
    if committed != expected:
        problems.append(f"keywords: {KEYWORDS} differs from the keyword rule's output for the frozen queries")
    return [*problems, REGENERATE] if problems else []


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.frozen",
        description="check or regenerate the benchmark's frozen inputs (eval/benchmark/manifest.json)",
    )
    parser.add_argument("action", choices=["check", "write"])
    parser.add_argument("--root", type=Path, default=Path("."), help="the repo folder (default: the current one)")
    parser.add_argument("--labels", type=Path, help="write: the judge's grades to freeze ({query id: {file: 0-3}})")
    parser.add_argument(
        "--status", choices=STATUSES, default="provisional", help="write: final once the judge round is in"
    )
    args = parser.parse_args(argv)
    if args.action == "write":
        try:
            path = write(args.root, labels=args.labels, status=args.status, frozen_on=datetime.date.today().isoformat())
        except (OSError, ValueError) as exc:
            print(f"corpus: {exc}", file=sys.stderr)
            return 1
        print(f"froze the benchmark inputs ({args.status}) in {path}, digest {manifest_digest(args.root)}")
        return 0
    problems = check(args.root)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    parts = (_load(args.root) or {}).get("components", {})
    queries = parts.get("queries", {})
    print(
        f"frozen inputs match: {queries.get('count')} queries ({queries.get('track_a')} track A, "
        f"{queries.get('track_b')} track B), digest {manifest_digest(args.root)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

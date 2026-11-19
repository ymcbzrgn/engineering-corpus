#!/usr/bin/env python3
"""Release-day check: PyPI's 0.0.1 placeholder of `engineering-corpus` is yanked, and the release is not.

    uv run --no-project python -I .github/scripts/check-placeholder-yanked.py [--release 0.1.0]
        [--package engineering-corpus] [--placeholder 0.0.1] [--placeholder-json FILE] [--release-json FILE]

Why: PyPI holds a 0.0.1 placeholder, a `py3-none-any` wheel and an sdist whose command prints "version 0.1 is not out
yet". A machine with no wheel of the release (an Intel Mac, Alpine, Windows on Arm) resolves that placeholder unless
every one of its files is yanked, and then the README's no-wheels message never appears. The owner yanks it on release
day, in the PyPI web page; this reads what PyPI then says. With `--release` it also checks that the release itself is
not yanked, so a yank of the wrong version is caught.

It asks `https://pypi.org/pypi/<package>/<version>/json` (read only, one request per version, 20 seconds each) unless a
`--...-json` file holds the answer. One line per check: PASS, FAIL or NOT RUN. The exit status is 0 when every check
passed, 1 when any failed, 2 when none failed but one could not be read.
"""

import argparse
import http.client
import json
import re
import sys
import urllib.request
from pathlib import Path

PYPI = "https://pypi.org/pypi/{package}/{version}/json"
# The `python3` of /usr/local on this Mac (3.14.5) had no CA certificates and failed the request; uv's Python did not
# (checked 2026-11-18).
RUN = "uv run --no-project python -I .github/scripts/check-placeholder-yanked.py"
PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}")
VERSION = re.compile(r"[0-9][0-9A-Za-z.+_-]{0,30}")
MAX_BYTES = 2_000_000
TIMEOUT = 20


class Unreadable(Exception):
    """The answer could not be read, which is not the same as a failed check."""


def _read(source: Path | None, package: str, version: str) -> object:
    if source is not None:
        try:
            return json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise Unreadable(f"{source}: {error}") from error
    url = PYPI.format(package=package, version=version)
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as response:  # noqa: S310  (the URL is https, built above)
            return json.loads(response.read(MAX_BYTES))
    # urllib wraps only what opening the connection raises: a connection that drops while the answer is read
    # (RemoteDisconnected, ConnectionResetError, IncompleteRead) passes through it, so these are caught here.
    except (OSError, http.client.HTTPException, ValueError) as error:
        hint = (
            f" (this Python has no CA certificates; run `{RUN}`)" if "CERTIFICATE_VERIFY_FAILED" in str(error) else ""
        )
        raise Unreadable(f"{url}: {error}{hint}") from error


def _problems(answer: object, version: str, *, yanked: bool) -> tuple[list[str], list[str]]:
    """The problems with the answer for `version`, and the names of its files; `yanked` says what they should be."""
    if not isinstance(answer, dict):
        return ["the answer is not a JSON object"], []
    info, files = answer.get("info"), answer.get("urls")
    problems = []
    named = info.get("version") if isinstance(info, dict) else None
    if named != version:
        problems.append(f"the answer is for version {named!r}, not {version}")
    entries = [entry for entry in files if isinstance(entry, dict)] if isinstance(files, list) else []
    if not entries:
        return [*problems, f"PyPI lists no files for {version}, so nothing shows its state"], []
    for entry in entries:
        name = str(entry.get("filename", "(no file name)"))
        if (entry.get("yanked") is True) != yanked:
            problems.append(f"{name} is {'not yet yanked' if yanked else 'yanked'}")
    return problems, [str(entry.get("filename", "(no file name)")) for entry in entries]


def _check(label: str, version: str, source: Path | None, package: str, *, yanked: bool) -> str:
    try:
        problems, names = _problems(_read(source, package, version), version, yanked=yanked)
    except Unreadable as error:
        print(f"NOT RUN {label} {version}: {error}")
        return "not run"
    state = "every file is yanked" if yanked else "no file is yanked"
    if problems:
        print(f"FAIL {label} {version}: " + "; ".join(problems))
        return "fail"
    print(f"PASS {label} {version}: {state} ({', '.join(names)})")
    return "pass"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="check-placeholder-yanked.py", description=__doc__.splitlines()[0])
    parser.add_argument("--package", default="engineering-corpus")
    parser.add_argument("--placeholder", default="0.0.1", help="the placeholder version (default 0.0.1)")
    parser.add_argument("--release", help="the release, which must not be yanked")
    parser.add_argument("--placeholder-json", type=Path, help="read PyPI's answer for the placeholder from this file")
    parser.add_argument("--release-json", type=Path, help="read PyPI's answer for the release from this file")
    args = parser.parse_args(argv)
    versions = [args.placeholder, *([args.release] if args.release else [])]
    if not PACKAGE.fullmatch(args.package) or not all(VERSION.fullmatch(version) for version in versions):
        print("NOT RUN: the package or a version is not a plain name (letters, digits, dots, dashes)", file=sys.stderr)
        return 2
    results = [_check("placeholder", args.placeholder, args.placeholder_json, args.package, yanked=True)]
    if args.release:
        results.append(_check("release", args.release, args.release_json, args.package, yanked=False))
    return 1 if "fail" in results else 2 if "not run" in results else 0


if __name__ == "__main__":
    sys.exit(main())

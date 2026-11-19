"""Writes THIRD_PARTY_NOTICES.md: cargo-about's output, then what cargo-about cannot read.

Usage: python3 -I packaging/notices/generate.py [--output FILE] [--cargo-about PATH]
It runs `cargo-about` (on the PATH, at the version `.github/workflows/ci.yml` pins) from the repository root, once
for the license texts (`about.toml`, `about.hbs`) and once for the list of crates, and appends two sections to the
first output, both verbatim:
- the `NOTICE` files that crates ship, because Apache-2.0 section 4(d) asks that their text travels with a binary,
  one section per distinct text with the crates that carry it;
- the license files of vendored libraries that sit in a crate's subfolder (`vendored.toml`), which cargo-about reads
  only at a crate's top level.
The same inputs give the same bytes. A refusal goes to stderr with exit status 2."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FENCE = "~~~~"
NOTICE_FILE = re.compile(r"^notice", re.IGNORECASE)
# A line that starts with the fence would close it early.
FENCE_LINE = re.compile(rf"^ {{0,3}}{FENCE}", re.MULTILINE)


class NoticeError(Exception):
    """A reason to stop that the person running the script can act on."""


@dataclass(frozen=True, slots=True)
class Vendored:
    library: str
    user: str
    path: str
    text: str


def _folders(crates: list[dict]) -> dict[tuple[str, str], Path]:
    return {
        (crate["package"]["name"], crate["package"]["version"]): Path(crate["package"]["manifest_path"]).parent
        for crate in crates
    }


def _read(path: Path, user: str) -> str:
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise NoticeError(f"{user}: {path.name} is not UTF-8 ({error.reason})") from error
    if FENCE_LINE.search(text):
        raise NoticeError(f"{user}: {path.name} has a line that starts with {FENCE}, so it cannot be fenced")
    return text


def notice_groups(crates: list[dict]) -> list[tuple[str, list[str]]]:
    """The distinct NOTICE texts of `crates`, each with the crates that carry it, in a fixed order."""
    found: dict[str, set[tuple[str, str]]] = {}
    for (name, version), folder in _folders(crates).items():
        for path in sorted(folder.iterdir()):
            if path.is_file() and NOTICE_FILE.match(path.name):
                found.setdefault(_read(path, f"{name} {version}"), set()).add((name, version))
    groups = [(text, [f"{name} {version}" for name, version in sorted(users)]) for text, users in found.items()]
    return sorted(groups, key=lambda group: group[1])


def vendored_texts(crates: list[dict], entries: list[dict]) -> list[Vendored]:
    """The license file each entry of `vendored.toml` names, in each linked version of the crate that carries it."""
    folders = _folders(crates)
    found = []
    for entry in entries:
        versions = sorted(version for name, version in folders if name == entry["crate"])
        if not versions:
            raise NoticeError(f"vendored.toml names {entry['crate']}, which is not linked any more: remove the entry")
        for version in versions:
            folder = folders[(entry["crate"], version)]
            target = (folder / entry["path"]).resolve()
            user = f"{entry['crate']} {version}"
            if not target.is_relative_to(folder.resolve()):
                raise NoticeError(f"{user}: {entry['path']} must be inside the crate folder")
            if not target.is_file():
                raise NoticeError(f"{user}: {entry['path']} does not exist, so vendored.toml is out of date")
            found.append(Vendored(entry["library"], user, entry["path"], _read(target, user)))
    return sorted(found, key=lambda item: (item.library, item.user))


def _fenced(text: str) -> str:
    return f"{FENCE}text\n{text}{'' if text.endswith(chr(10)) else chr(10)}{FENCE}\n"


def section(crates: list[dict], entries: list[dict]) -> str:
    """The appended sections, or an empty string when there is nothing to add."""
    notices, vendored = notice_groups(crates), vendored_texts(crates, entries)
    out = []
    if notices:
        out.append(
            "\n## Notices\n\nSome crates ship a `NOTICE` file, and the Apache License asks that its text travels with"
            " them. They are reproduced as they ship, one section for each distinct text.\n"
        )
        out += [f"\n### NOTICE\n\nUsed by: {', '.join(users)}\n\n{_fenced(text)}" for text, users in notices]
    if vendored:
        out.append(
            "\n## Vendored libraries\n\nSome crates carry another project's source, with its own license file in a"
            " subfolder. Those files are reproduced as they ship.\n"
        )
        out += [f"\n### {item.library}, in {item.user} (`{item.path}`)\n\n{_fenced(item.text)}" for item in vendored]
    return "".join(out)


def _run(command: list[str]) -> None:
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)  # noqa: S603
    if done.returncode:
        raise NoticeError(f"`{' '.join(command)}` failed:\n{done.stderr.strip()}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, default=ROOT / "THIRD_PARTY_NOTICES.md")
    parser.add_argument("--cargo-about", default="cargo-about", help="the cargo-about binary (default: from the PATH)")
    args = parser.parse_args()
    try:
        entries = tomllib.loads((HERE / "vendored.toml").read_text(encoding="utf-8")).get("vendored", [])
        with tempfile.TemporaryDirectory() as scratch:
            base, listing = Path(scratch) / "base.md", Path(scratch) / "crates.json"
            common = [args.cargo_about, "generate", "--locked", "-c", str(HERE / "about.toml")]
            _run([*common, "-o", str(base), str(HERE / "about.hbs")])
            _run([*common, "--format", "json", "-o", str(listing)])
            crates = json.loads(listing.read_text(encoding="utf-8"))["crates"]
            result = base.read_bytes() + section(crates, entries).encode("utf-8")
    except (NoticeError, OSError, KeyError, json.JSONDecodeError) as error:
        print(f"generate.py: {error}", file=sys.stderr)
        sys.exit(2)
    args.output.write_bytes(result)


if __name__ == "__main__":
    main()

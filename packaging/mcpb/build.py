"""Builds the Claude Desktop bundle: engineering-corpus-<version>.mcpb, a zip of manifest.json, pyproject.toml, the
entry point and the project's LICENSE, and prints its SHA-256 in `sha256sum`'s format.

Usage: python packaging/mcpb/build.py --out DIR [--source DIR]
It builds only the `uv` kind: the host installs the one dependency, so the bundle carries no native wheels. Before it
writes anything it checks that the manifest, the pyproject and the entry point agree; a refusal goes to stderr with exit
status 2. The same sources give the same bytes: entries are stored, not compressed, in sorted order, with a fixed time.
"""

import argparse
import hashlib
import json
import sys
import tomllib
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXED_TIME = (1980, 1, 1, 0, 0, 0)  # the earliest a zip can say


def refuse(message: str) -> None:
    print(f"build.py: {message}", file=sys.stderr)
    sys.exit(2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, default=HERE, help="the folder with manifest.json (default: this one)")
    parser.add_argument("--out", type=Path, required=True, help="where the .mcpb goes (made if missing)")
    args = parser.parse_args()
    source: Path = args.source

    try:
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        version = manifest["version"]
        server = manifest["server"]
    except (OSError, ValueError, KeyError) as exc:
        refuse(f"cannot read the manifest and pyproject.toml in {source}: {exc!r}")
    if server.get("type") != "uv":
        refuse(f"only the uv kind of bundle is built, not {server.get('type')!r}")
    entry = Path(str(server.get("entry_point", "")))
    if entry.is_absolute() or ".." in entry.parts or not (source / entry).is_file():
        refuse(f"the entry point {str(entry)!r} is not a file inside {source}: main.py is missing or misplaced")
    if not (source / "LICENSE").is_file():
        refuse(f"LICENSE is missing from {source}: the bundle carries the project's license")
    if project.get("version") != version or project.get("dependencies") != [f"engineering-corpus=={version}"]:
        refuse(
            f"the bundle is version {version}, so pyproject.toml must be that version and "
            f"pin engineering-corpus=={version}"
        )

    args.out.mkdir(parents=True, exist_ok=True)
    archive = args.out / f"{manifest['name']}-{version}.mcpb"
    with zipfile.ZipFile(archive, "w") as bundle:
        for relative in sorted(["LICENSE", "manifest.json", "pyproject.toml", entry.as_posix()]):
            info = zipfile.ZipInfo(relative, FIXED_TIME)
            info.compress_type = zipfile.ZIP_STORED  # an entry's own setting is what counts, not the archive's
            info.create_system = 3  # Unix, so the mode below means the same everywhere
            info.external_attr = 0o644 << 16
            bundle.writestr(info, (source / relative).read_bytes())
    print(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}")


if __name__ == "__main__":
    main()

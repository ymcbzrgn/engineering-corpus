"""Renders the Homebrew formula for one release: `engineering-corpus.rb.in` with the release version and the SHA-256
of the tag's source tarball, which does not exist before the tag does.

Usage, once `v<version>` is tagged and public:
  curl -fsSL -o v<version>.tar.gz https://github.com/ymcbzrgn/engineering-corpus/archive/refs/tags/v<version>.tar.gz
  python packaging/homebrew/render.py --archive v<version>.tar.gz > Formula/engineering-corpus.rb
and commit that file to the tap repository (ymcbzrgn/homebrew-tap). `--sha256 HEX` takes a digest already known. The
version defaults to the engine's own (`Cargo.toml`); only plain releases (X.Y.Z) are rendered, since the tap has no
pre-releases. Nothing but the formula goes to stdout; a refusal goes to stderr with exit status 2.
"""

import argparse
import hashlib
import re
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "engineering-corpus.rb.in"
CARGO = HERE.parents[1] / "Cargo.toml"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
DIGEST = re.compile(r"[0-9a-f]{64}")


def engine_version() -> str:
    return tomllib.loads(CARGO.read_text(encoding="utf-8"))["workspace"]["package"]["version"]


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as archive:
        while block := archive.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sha256", help="the tarball's SHA-256, 64 lowercase hex digits")
    source.add_argument("--archive", type=Path, help="the downloaded tarball, to take the SHA-256 from")
    parser.add_argument("--version", help="the release, as X.Y.Z (default: the engine's version)")
    args = parser.parse_args()

    version = engine_version() if args.version is None else args.version
    if not VERSION.fullmatch(version):
        parser.error(f"--version must be a plain release such as 1.2.3, got {version!r}")
    if args.archive is not None:
        if not args.archive.is_file():
            parser.error(f"--archive: {args.archive} is not a file")
        digest = file_digest(args.archive)
    else:
        digest = args.sha256
        if not DIGEST.fullmatch(digest):
            parser.error("--sha256 must be 64 lowercase hex digits")

    sys.stdout.write(TEMPLATE.read_text(encoding="utf-8").replace("__VERSION__", version).replace("__SHA256__", digest))


if __name__ == "__main__":
    main()

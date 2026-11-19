"""Rewrite each wheel of a folder with zlib at deflate level 9, so the release stays under PyPI's 100 MB file limit.

usage: repack_wheel.py SRC_DIR DST_DIR

On 2026-11-12 the same 306 MB Windows extension came to 96.4 MB in the wheel maturin wrote (the zip crate's deflate at
its level 6), 91.9 MB through zlib's level 6 and 91.3 MB through zlib's level 9; the repacked wheel was 91.5 MB, 5.05 MB
smaller. Nothing else changes: this script checks that the rewrite keeps every member's name, order, bytes (CRC-32 and
size), timestamp and attributes, and that every hash in RECORD still holds, before it writes a wheel to DST_DIR. A wheel
that does not shrink is copied as it is. Nothing is deleted except the temporary file this script made.
"""

import base64
import csv
import hashlib
import io
import shutil
import sys
import zipfile
from pathlib import Path

LEVEL = 9
CHUNK = 1 << 20


def _shape(path: Path) -> list[tuple[object, ...]]:
    with zipfile.ZipFile(path) as wheel:
        return [(i.filename, i.CRC, i.file_size, i.date_time, i.external_attr) for i in wheel.infolist()]


def _record_errors(path: Path) -> list[str]:
    """What is wrong with the wheel's RECORD: its hashes are what pip and PyPI read to trust the members."""
    with zipfile.ZipFile(path) as wheel:
        records = [name for name in wheel.namelist() if name.endswith(".dist-info/RECORD")]
        if len(records) != 1:
            return [f"{path.name}: expected one RECORD, found {len(records)}"]
        errors = []
        for row in csv.reader(io.TextIOWrapper(wheel.open(records[0]), "utf-8")):
            if len(row) != 3:
                errors.append(f"{path.name}: RECORD row {row!r} does not have three fields")
                continue
            name, digest, _size = row
            if not digest:
                continue
            algorithm, _, expected = digest.partition("=")
            if algorithm != "sha256":
                errors.append(f"{path.name}: {name} is hashed with {algorithm}, not sha256")
                continue
            hasher = hashlib.sha256()
            with wheel.open(name) as member:
                while chunk := member.read(CHUNK):
                    hasher.update(chunk)
            if base64.urlsafe_b64encode(hasher.digest()).rstrip(b"=").decode() != expected:
                errors.append(f"{path.name}: {name} does not match its RECORD hash")
        return errors


def _rewrite(src: Path, dst: Path) -> None:
    with zipfile.ZipFile(src) as old, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=LEVEL) as new:
        for info in old.infolist():
            fresh = zipfile.ZipInfo(info.filename, info.date_time)
            fresh.external_attr = info.external_attr
            fresh.create_system = info.create_system
            fresh.compress_type = zipfile.ZIP_DEFLATED
            # writestr takes the level; ZipFile.open("w") with a ZipInfo ignores the file-level one and uses zlib's 6.
            # The largest member (the extension, 306 MB) sits in memory once, which a runner has room for.
            new.writestr(fresh, old.read(info), compresslevel=LEVEL)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: repack_wheel.py SRC_DIR DST_DIR", file=sys.stderr)
        return 2
    src_dir, dst_dir = Path(argv[0]), Path(argv[1])
    wheels = sorted(src_dir.glob("*.whl"))
    if not wheels:
        print(f"repack_wheel: no wheels in {src_dir}", file=sys.stderr)
        return 1
    dst_dir.mkdir(parents=True, exist_ok=True)
    for wheel in wheels:
        target = dst_dir / wheel.name
        if target.exists():
            print(f"repack_wheel: {target} already exists", file=sys.stderr)
            return 1
        problems = _record_errors(wheel)
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
        scratch = dst_dir / (wheel.name + ".part")
        _rewrite(wheel, scratch)
        if scratch.stat().st_size < wheel.stat().st_size:
            if _shape(scratch) != _shape(wheel) or _record_errors(scratch):
                scratch.unlink()
                print(f"repack_wheel: the rewrite of {wheel.name} changed what the wheel holds", file=sys.stderr)
                return 1
            scratch.replace(target)
        else:
            scratch.unlink()
            shutil.copyfile(wheel, target)
        print(f"{wheel.name}: {wheel.stat().st_size} -> {target.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

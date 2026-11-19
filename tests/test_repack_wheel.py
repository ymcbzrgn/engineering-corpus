"""`.github/scripts/repack_wheel.py`: the release re-deflates each wheel with zlib at level 9, because the zip
writer maturin uses came out 4.4 MB larger than zlib's level 6 on the same Windows extension (2026-11-12), and PyPI's
limit is 100 MB. The rewrite must change nothing a wheel means: names, order, bytes, timestamps and RECORD."""

import base64
import hashlib
import importlib.util
import io
import zipfile
import zlib
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "repack_wheel.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("repack_wheel", SCRIPT)
    assert spec is not None and spec.loader is not None, f"{SCRIPT} is missing"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _digest(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def _wheel(path: Path, members: dict[str, bytes], *, method: int = zipfile.ZIP_DEFLATED, level: int = 1) -> Path:
    """A wheel whose RECORD lists every other member, as pip's installer and `wheel` write it."""
    record = "".join(f"{name},{_digest(data)},{len(data)}\n" for name, data in members.items())
    record += "pkg-1.0.dist-info/RECORD,,\n"
    with zipfile.ZipFile(path, "w", method, compresslevel=level) as out:
        for name, data in {**members, "pkg-1.0.dist-info/RECORD": record.encode()}.items():
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.compress_type = method
            out.writestr(info, data, compresslevel=level)
    return path


def _compressible() -> bytes:
    return "".join(f"line {n * 7919 % 1009} of the module, value {n % 31}\n" for n in range(12_000)).encode()


def _incompressible() -> bytes:
    return b"".join(hashlib.sha256(n.to_bytes(4, "big")).digest() for n in range(1_600))


def _shape(path: Path) -> list[tuple[object, ...]]:
    with zipfile.ZipFile(path) as wheel:
        return [(i.filename, i.CRC, i.file_size, i.date_time, i.external_attr) for i in wheel.infolist()]


def _record_holds(path: Path) -> bool:
    with zipfile.ZipFile(path) as wheel:
        lines = wheel.read("pkg-1.0.dist-info/RECORD").decode().splitlines()
        rows = [line.split(",") for line in lines]
        return all(h == _digest(wheel.read(name)) for name, h, _ in rows if h)


def test_a_wheel_comes_back_smaller_and_means_the_same_thing(tmp_path: Path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    name = "pkg-1.0-cp311-abi3-win_amd64.whl"
    original = _wheel(src / name, {"pkg/_core.pyd": _compressible(), "pkg/__init__.py": b"x = 1\n"})
    assert _script().main([str(src), str(dst)]) == 0
    repacked = dst / name
    assert repacked.stat().st_size < original.stat().st_size
    assert _shape(repacked) == _shape(original)
    assert zipfile.ZipFile(repacked).testzip() is None
    assert _record_holds(repacked)


def test_the_members_are_deflated_at_level_nine(tmp_path: Path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    name = "pkg-1.0-py3-none-any.whl"
    data = _compressible()
    _wheel(src / name, {"pkg/big.py": data})
    assert _script().main([str(src), str(dst)]) == 0
    deflate = zlib.compressobj(9, zlib.DEFLATED, -15)
    at_nine = len(deflate.compress(data)) + len(deflate.flush())
    with zipfile.ZipFile(dst / name) as wheel:
        assert wheel.getinfo("pkg/big.py").compress_size == at_nine


def test_it_keeps_the_original_when_the_rewrite_is_not_smaller(tmp_path: Path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    name = "pkg-1.0-py3-none-any.whl"
    original = _wheel(src / name, {"pkg/blob.bin": _incompressible()}, method=zipfile.ZIP_STORED)
    assert _script().main([str(src), str(dst)]) == 0
    assert (dst / name).read_bytes() == original.read_bytes()


def test_a_wheel_whose_record_does_not_match_goes_nowhere(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    path = _wheel(src / "pkg-1.0-py3-none-any.whl", {"pkg/a.py": b"a = 1\n"})
    damaged = io.BytesIO()
    with zipfile.ZipFile(path) as old, zipfile.ZipFile(damaged, "w", zipfile.ZIP_DEFLATED) as new:
        for info in old.infolist():
            data = old.read(info)
            new.writestr(info, b"a = 2\n" if info.filename == "pkg/a.py" else data)
    path.write_bytes(damaged.getvalue())
    assert _script().main([str(src), str(dst)]) == 1
    assert "pkg/a.py" in capsys.readouterr().err
    assert not list(dst.glob("*"))


def test_a_folder_without_wheels_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "notes.txt").write_text("not a wheel")
    assert _script().main([str(src), str(tmp_path / "dst")]) == 1
    assert "no wheels" in capsys.readouterr().err


def test_the_release_repacks_before_it_measures_and_uploads() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    build, repack, size, upload = (
        workflow.index(marker)
        for marker in (
            "name: Build the wheel",
            "repack_wheel.py dist wheels",
            "name: Check the wheel size",
            "name: wheel-${{ matrix.name }}",
        )
    )
    assert build < repack < size < upload
    assert "wheels/*.whl" in workflow[size:]
    assert "dist/*.whl" not in workflow[size : workflow.index("# Each wheel on a clean runner")]

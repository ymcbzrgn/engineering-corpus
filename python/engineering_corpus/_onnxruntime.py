"""Finds the ONNX Runtime library the engine loads at run time.

The engine links ONNX Runtime dynamically (ort's `load-dynamic`) and takes the library from Microsoft's `onnxruntime`
wheel, a dependency that ships it in `onnxruntime/capi/`. That wheel installs from glibc 2.28, where the binaries ort
downloads need glibc 2.39. The library is found without importing `onnxruntime`, whose Python bindings are not used.
An `ORT_DYLIB_PATH` that is already set wins.
"""

import importlib.util
import os
import re
from pathlib import Path

# libonnxruntime.so[.1.31.1] on Linux, libonnxruntime[.1.31.1].dylib on macOS, onnxruntime.dll on Windows; not the
# provider libraries (libonnxruntime_providers_*) or the Python bindings (onnxruntime_pybind11_state).
_LIBRARY = re.compile(r"libonnxruntime\.so(\.\d+)*|libonnxruntime(\.\d+)*\.dylib|onnxruntime\.dll")


def library(package_dir: Path | None = None) -> Path | None:
    """The ONNX Runtime library inside the `onnxruntime` package at `package_dir`, or the installed one; else None."""
    if package_dir is None:
        spec = importlib.util.find_spec("onnxruntime")
        if spec is None or spec.origin is None:
            return None
        package_dir = Path(spec.origin).parent
    capi = package_dir / "capi"
    if not capi.is_dir():
        return None
    found = sorted(path for path in capi.iterdir() if _LIBRARY.fullmatch(path.name) and path.is_file())
    return found[0] if found else None


def configure() -> None:
    """Points the engine at the installed library, unless `ORT_DYLIB_PATH` already names one."""
    if os.environ.get("ORT_DYLIB_PATH"):
        return
    path = library()
    if path is not None:
        os.environ["ORT_DYLIB_PATH"] = str(path)

"""Finds the ONNX Runtime library the engine loads at run time.

The engine links ONNX Runtime dynamically (ort's `load-dynamic`) and takes the library from Microsoft's `onnxruntime`
wheel, a dependency that ships it in `onnxruntime/capi/`. That wheel installs from glibc 2.28, where the binaries ort
downloads need glibc 2.39. The library is found without importing `onnxruntime`, whose Python bindings are not used.
An `ORT_DYLIB_PATH` that is already set wins.
"""

import ctypes
import importlib.util
import os
import re
from pathlib import Path

# libonnxruntime.so[.1.31.1] on Linux, libonnxruntime[.1.31.1].dylib on macOS, onnxruntime.dll on Windows; not the
# provider libraries (libonnxruntime_providers_*) or the Python bindings (onnxruntime_pybind11_state).
_LIBRARY = re.compile(r"libonnxruntime\.so(\.\d+)*|libonnxruntime(\.\d+)*\.dylib|onnxruntime\.dll")
_CUDA_PROVIDERS = ("libonnxruntime_providers_cuda.so", "onnxruntime_providers_cuda.dll")
# Dependency order for pip-installed nvidia-* CUDA 12/13 and cuDNN 9 wheels on Linux, matching ort::ep::cuda.
_NVIDIA_PACKAGES = (
    "nvidia.cuda_runtime",
    "nvidia.cublas",
    "nvidia.cuda_nvrtc",
    "nvidia.cufft",
    "nvidia.curand",
    "nvidia.cudnn",
)
_CUDA_DYLIB_PATTERNS = (
    "libcudart.so.*",
    "libcublasLt.so.*",
    "libcublas.so.*",
    "libnvrtc-builtins.so.*",
    "libnvrtc.so.*",
    "libcurand.so.*",
    "libcufft.so.*",
    "libcudnn.so.9*",
    "libcudnn_graph.so.9*",
    "libcudnn_ops.so.9*",
    "libcudnn_heuristic.so.9*",
    "libcudnn_adv.so.9*",
    "libcudnn_cnn.so.9*",
    "libcudnn_engines_precompiled.so.9*",
    "libcudnn_engines_runtime_compiled.so.9*",
)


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


def has_cuda_provider(capi_dir: Path) -> bool:
    """Whether `capi_dir` ships ONNX Runtime's CUDA execution provider library (`onnxruntime-gpu`)."""
    return any((capi_dir / name).is_file() for name in _CUDA_PROVIDERS)


def preload_cuda_libs() -> list[Path]:
    """Preloads pip-bundled CUDA/cuDNN shared libraries with RTLD_GLOBAL so ORT's CUDA EP can dlopen them without
    requiring manual `LD_LIBRARY_PATH` setup. Harmless no-op when no nvidia wheels are installed."""
    if not hasattr(ctypes, "RTLD_GLOBAL"):
        return []
    lib_dirs: list[Path] = []
    for pkg in _NVIDIA_PACKAGES:
        try:
            spec = importlib.util.find_spec(pkg)
        except ModuleNotFoundError:
            continue
        if spec is None or not spec.submodule_search_locations:
            continue
        for loc in spec.submodule_search_locations:
            lib_dir = Path(loc) / "lib"
            if lib_dir.is_dir():
                lib_dirs.append(lib_dir)
    loaded: list[Path] = []
    seen: set[Path] = set()
    for pattern in _CUDA_DYLIB_PATTERNS:
        for lib_dir in lib_dirs:
            for candidate in sorted(lib_dir.glob(pattern)):
                if not candidate.is_file() or candidate in seen:
                    continue
                try:
                    ctypes.CDLL(str(candidate), mode=ctypes.RTLD_GLOBAL)
                except OSError:
                    continue
                seen.add(candidate)
                loaded.append(candidate)
    return loaded


def configure() -> None:
    """Points the engine at the installed library, unless `ORT_DYLIB_PATH` already names one. When an `onnxruntime-gpu`
    CUDA provider sits alongside the library, preloads any pip-installed CUDA/cuDNN wheels unless CPU is forced."""
    if not os.environ.get("ORT_DYLIB_PATH"):
        path = library()
        if path is not None:
            os.environ["ORT_DYLIB_PATH"] = str(path)
    chosen = os.environ.get("ORT_DYLIB_PATH")
    device = os.environ.get("ENGINEERING_CORPUS_EMBED_DEVICE", "").strip().lower()
    if chosen and device != "cpu" and has_cuda_provider(Path(chosen).parent):
        preload_cuda_libs()

"""Engineering Corpus: research agents that study how open-source projects solved your problem and cite every source."""

from engineering_corpus import _onnxruntime

# Before anything loads a model: the engine takes ONNX Runtime from the onnxruntime wheel.
_onnxruntime.configure()

from engineering_corpus._core import version  # noqa: E402

__version__: str = version()

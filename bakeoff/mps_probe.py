"""Phase 0.3 probe: embedding throughput on MPS or CPU for one model, with the vectors saved for a parity check.

Usage: python -I mps_probe.py MODEL --revision SHA --src CHECKOUT --device {mps,cpu} --out VECTORS.npy
Compare two runs with --compare A.npy B.npy.
"""

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import torch
from sentence_transformers import SentenceTransformer

# The engine's line windows (crates/corpus-core/src/chunk.rs): 60 lines, starting every 50.
WINDOW_LINES = 60
WINDOW_STEP = 50


def windows(src: Path, count: int) -> list[str]:
    """The first `count` non-blank windows from the tracked UTF-8 files of a checkout, in path order."""
    git = shutil.which("git")
    if git is None:
        sys.exit("git is not on PATH")
    # A fixed argv and no shell; the checkout path is the only variable part.
    listed = subprocess.run([git, "-C", str(src), "ls-files"], capture_output=True, text=True, check=True).stdout  # noqa: S603
    texts: list[str] = []
    for rel in sorted(listed.splitlines()):
        try:
            lines = (src / rel).read_text(encoding="utf-8").splitlines(keepends=True)
        except (UnicodeDecodeError, OSError):
            continue
        for start in range(0, len(lines), WINDOW_STEP):
            text = "".join(lines[start : start + WINDOW_LINES])
            if text.strip():
                texts.append(text)
            if len(texts) == count:
                return texts
    return texts


def compare(a: Path, b: Path) -> None:
    left, right = np.load(a), np.load(b)
    cosines = np.sum(left * right, axis=1)
    print(f"parity {a.name} vs {b.name}: min cosine {cosines.min():.6f}, mean {cosines.mean():.6f}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("model", nargs="?")
    parser.add_argument("--revision")
    parser.add_argument("--src", type=Path)
    parser.add_argument("--device", choices=["mps", "cpu"])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--count", type=int, default=96)
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument("--compare", nargs=2, type=Path)
    args = parser.parse_args()
    if args.compare:
        compare(*args.compare)
        return
    if not (args.model and args.revision and args.src and args.device and args.out):
        sys.exit("model, --revision, --src, --device and --out are required")

    texts = windows(args.src, args.count)
    model = SentenceTransformer(
        args.model, revision=args.revision, device=args.device, model_kwargs={"dtype": torch.float32}
    )
    model.max_seq_length = args.max_tokens
    # The first call compiles kernels; keep it out of the timing.
    model.encode(texts[: args.batch], batch_size=args.batch)
    start = time.perf_counter()
    vectors = model.encode(texts, batch_size=args.batch, normalize_embeddings=True, convert_to_numpy=True)
    if args.device == "mps":
        torch.mps.synchronize()
    elapsed = time.perf_counter() - start
    np.save(args.out, vectors.astype(np.float32))
    print(
        f"{args.model} on {args.device}: {len(texts)} chunks in {elapsed:.1f} s = {len(texts) / elapsed:.2f} chunks/s"
    )


if __name__ == "__main__":
    main()

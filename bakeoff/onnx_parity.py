"""ONNX parity for an embedder arm: a third-party ONNX export against the arm's PyTorch
vectors, on the same chunks.

Usage: bakeoff/guard.sh 6000 LOG bakeoff/.venv/bin/python -I bakeoff/onnx_parity.py REPO REVISION FILE \
  --sample SAMPLE.jsonl --reference VECTORS.npy [--batch 8]
The official granite r2 repos ship no ONNX, so a switch would run someone else's export. This embeds the sample's
embed_text with REPO's ONNX FILE at REVISION through onnxruntime (the runtime the engine embeds with), with CLS pooling
and the bake-off's truncation, L2-normalises, and compares each vector with the PyTorch reference (embed.py's output
for the same sample). Writes data/bakeoff/onnx-parity/<repo>-<file stem>.json: the cosine to the reference (min, 1st
percentile, mean), the CPU rate in chunks/s and the process's peak RSS.
"""

import argparse
import json
import resource
import sys
import time
from pathlib import Path

import numpy as np
import onnxruntime
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

ROOT = Path(__file__).resolve().parents[1]
# embed.py's MAX_TOKENS, so both sides see the same tokens.
MAX_TOKENS = 2048


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", help="the Hugging Face repo with the ONNX export")
    parser.add_argument("revision", help="the commit to pin it at")
    parser.add_argument("file", help="the ONNX file in that repo")
    parser.add_argument("--sample", type=Path, required=True, help="the chunks, one JSON object per line")
    parser.add_argument("--reference", type=Path, required=True, help="the arm's PyTorch vectors for the sample")
    parser.add_argument("--batch", type=int, default=8)
    args = parser.parse_args()

    texts = [json.loads(line)["embed_text"] for line in args.sample.read_text(encoding="utf-8").splitlines()]
    reference = np.load(args.reference).astype(np.float32)
    if len(reference) != len(texts):
        sys.exit(f"{len(texts)} chunks but {len(reference)} reference vectors")
    reference /= np.linalg.norm(reference, axis=1, keepdims=True)

    session = onnxruntime.InferenceSession(
        hf_hub_download(args.repo, args.file, revision=args.revision), providers=["CPUExecutionProvider"]
    )
    inputs = {i.name for i in session.get_inputs()}
    outputs = [o.name for o in session.get_outputs()]
    tokenizer = Tokenizer.from_file(hf_hub_download(args.repo, "tokenizer.json", revision=args.revision))
    tokenizer.enable_truncation(MAX_TOKENS)
    tokenizer.enable_padding()

    vectors = []
    started = time.perf_counter()
    for start in range(0, len(texts), args.batch):
        encoded = tokenizer.encode_batch(texts[start : start + args.batch])
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        feed = {
            "input_ids": ids,
            "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
            "token_type_ids": np.zeros_like(ids),
        }
        result = dict(zip(outputs, session.run(None, {k: v for k, v in feed.items() if k in inputs}), strict=True))
        # Some exports end in the pooled sentence vector; the others give the token states, whose first is CLS.
        pooled = result["sentence_embedding"] if "sentence_embedding" in result else result[outputs[0]]
        if pooled.ndim == 3:
            pooled = pooled[:, 0]
        vectors.append(pooled / np.linalg.norm(pooled, axis=1, keepdims=True))
        print(f"{min(start + args.batch, len(texts))}/{len(texts)} chunks", flush=True)
    seconds = time.perf_counter() - started
    cosine = np.sum(np.concatenate(vectors) * reference, axis=1)

    report = {
        "repo": args.repo,
        "revision": args.revision,
        "file": args.file,
        "inputs": sorted(inputs),
        "outputs": outputs,
        "chunks": len(texts),
        "max_tokens": MAX_TOKENS,
        "cosine_to_pytorch": {
            "min": round(float(cosine.min()), 5),
            "p1": round(float(np.percentile(cosine, 1)), 5),
            "mean": round(float(cosine.mean()), 5),
        },
        "chunks_per_second": round(len(texts) / seconds, 2),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20),  # bytes on macOS
        "onnxruntime": onnxruntime.__version__,
    }
    out = ROOT / "data" / "bakeoff" / "onnx-parity" / f"{args.repo.replace('/', '--')}-{Path(args.file).stem}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()

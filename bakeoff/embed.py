"""Embed the shared bake-off chunks, or the eval queries, with one arm.

Chunks:  python -I embed.py ARM --chunks chunks.jsonl --out VECTORS_DIR [--device mps] [--batch 8]
  Resumable float16 shards, then vectors.npy and manifest.json. A killed run restarts where it stopped: finished
  shards are kept and skipped.
Queries: python -I embed.py ARM --queries gate.toml noanswer.toml --out VECTORS_DIR [--device cpu]
  queries.npy and queries.json. Each query is embedded alone with the arm's query prompt, as a server would at
  serving time, and its latency is recorded.
"""

import argparse
import hashlib
import json
import sys
import time
import tomllib
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path

import numpy as np
import torch
from huggingface_hub import snapshot_download
from sentence_transformers import SentenceTransformer

ARMS = Path(__file__).resolve().parent / "arms.toml"
# What a sentence-transformers model needs from a snapshot; ONNX exports and duplicate .bin weights stay behind.
SNAPSHOT_FILES = ["*.json", "*.py", "*.txt", "*.safetensors"]
SHARD = 1024
# Chunk boundaries come from the Jina tokenizer at 1024 tokens; other tokenizers can count more for the same text,
# so every arm gets room to see each chunk whole.
MAX_TOKENS = 2048


def load_arm(name: str) -> dict[str, object]:
    arms = tomllib.loads(ARMS.read_text(encoding="utf-8"))["embedders"]
    for arm in arms:
        if arm["name"] == name:
            return dict(arm)
    sys.exit(f"unknown arm {name!r}; known: {', '.join(a['name'] for a in arms)}")


def load_model(arm: dict[str, object], device: str) -> SentenceTransformer:
    code_revision = arm.get("code_revision")
    pin = {"code_revision": code_revision} if code_revision else {}
    # A multimodal model's card leaves out its other towers this way.
    towers = {"vision_config": None, "audio_config": None} if arm.get("text_only") else {}
    source: str = str(arm["model"])
    revision: str | None = str(arm["revision"])
    if arm.get("local_snapshot"):
        # Its modeling code fetches weights by repo id without a revision, so it loads from a local copy of the pin.
        source = snapshot_download(source, revision=revision, allow_patterns=SNAPSHOT_FILES)
        revision = None
    model = SentenceTransformer(
        source,
        revision=revision,
        device=device,
        trust_remote_code=bool(arm.get("trust_remote_code", False)),
        model_kwargs={"dtype": torch.float32, **pin},
        config_kwargs={**pin, **towers},
    )
    model.max_seq_length = MAX_TOKENS
    return model


def versions() -> dict[str, str]:
    return {pkg: metadata.version(pkg) for pkg in ("torch", "sentence-transformers", "transformers")}


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def embed_chunks(arm: dict[str, object], chunks: Path, out: Path, device: str, batch: int) -> None:
    raw = chunks.read_bytes()
    texts = [json.loads(line)["embed_text"] for line in raw.decode("utf-8").splitlines()]
    model = load_model(arm, device)
    prompt = str(arm.get("document_prompt") or "") or None

    started = time.perf_counter()
    embedded = 0
    for first in range(0, len(texts), SHARD):
        shard = out / f"shard-{first // SHARD:05d}.npy"
        if shard.exists():
            continue
        part = texts[first : first + SHARD]
        vectors = model.encode(part, batch_size=batch, prompt=prompt, normalize_embeddings=True)
        np.save(shard.with_suffix(".tmp.npy"), vectors.astype(np.float16))
        shard.with_suffix(".tmp.npy").rename(shard)
        embedded += len(part)
        rate = embedded / (time.perf_counter() - started)
        print(f"{arm['name']}: {min(first + SHARD, len(texts))}/{len(texts)} chunks, {rate:.2f} chunks/s", flush=True)
    seconds = time.perf_counter() - started

    vectors = np.concatenate([np.load(path) for path in sorted(out.glob("shard-*.npy"))])
    if len(vectors) != len(texts):
        sys.exit(f"{len(vectors)} vectors for {len(texts)} chunks")
    np.save(out / "vectors.npy", vectors)
    manifest = {
        **arm,
        "chunks": len(texts),
        "chunks_sha256": hashlib.sha256(raw).hexdigest(),
        "dim": int(vectors.shape[1]),
        "device": device,
        "batch": batch,
        "max_tokens": MAX_TOKENS,
        "compute_dtype": "float32",
        "stored_dtype": "float16",
        "seconds_this_run": round(seconds, 1),
        "chunks_this_run": embedded,
        "versions": versions(),
        "finished": now(),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"{arm['name']}: done, {len(texts)} vectors of {vectors.shape[1]} dims in {out}", flush=True)


def embed_queries(arm: dict[str, object], files: list[Path], out: Path, device: str) -> None:
    queries: list[dict[str, str]] = []
    sources: dict[str, str] = {}
    for path in files:
        raw = path.read_bytes()
        sources[path.name] = hashlib.sha256(raw).hexdigest()
        entries = tomllib.loads(raw.decode("utf-8"))["queries"]
        queries += [{"id": str(q["id"]), "query": str(q["query"])} for q in entries]
    if len({q["id"] for q in queries}) != len(queries):
        sys.exit("duplicate query ids across the query files")
    model = load_model(arm, device)
    prompt = str(arm.get("query_prompt") or "") or None
    model.encode(["warm-up"], prompt=prompt)

    vectors, latencies = [], []
    for q in queries:
        started = time.perf_counter()
        vectors.append(model.encode([q["query"]], prompt=prompt, normalize_embeddings=True)[0])
        latencies.append(time.perf_counter() - started)
    np.save(out / "queries.npy", np.stack(vectors).astype(np.float32))
    ms = np.array(latencies) * 1000
    meta = {
        "arm": arm["name"],
        "prompt": prompt,
        "sources": sources,
        "device": device,
        "latency_ms": {"p50": round(float(np.percentile(ms, 50)), 1), "p95": round(float(np.percentile(ms, 95)), 1)},
        "versions": versions(),
        "finished": now(),
        "queries": queries,
    }
    (out / "queries.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{arm['name']}: {len(queries)} queries, p50 {meta['latency_ms']['p50']} ms on {device}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("arm")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--chunks", type=Path)
    source.add_argument("--queries", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", choices=["mps", "cpu"], default="mps")
    parser.add_argument("--batch", type=int, default=8)
    args = parser.parse_args()

    arm = load_arm(args.arm)
    out = args.out / str(arm["name"])
    out.mkdir(parents=True, exist_ok=True)
    if args.queries:
        embed_queries(arm, args.queries, out, args.device)
    else:
        embed_chunks(arm, args.chunks, out, args.device, args.batch)


if __name__ == "__main__":
    main()

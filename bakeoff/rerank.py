"""Rerank first-stage candidates with a cross-encoder and time it.

Usage: python -I rerank.py RERANKER --candidates FILE --export DIR --out DIR [--device cpu] [--batch 16]
  [--max-length 512] [--onnx onnx/model_int8.onnx]
The candidates file comes from score.py --candidates. Each query's candidates are scored in one call, as a server
would at serving time, so the per-query latency (p50, p95) is what an agent would wait. Writes
<out>/<reranker>@<candidates name>.json with every candidate's score; a --max-length other than the default adds
"-len<N>" to the reranker part of the name, and --onnx adds the ONNX file's stem.
--onnx scores on the CPU with onnxruntime, the runtime the engine embeds with (ort), from an ONNX file in the
reranker's pinned repo, the way CrossEncoder scores: the model's tokenizer, the same truncation, a sigmoid over the
single logit.
"""

import argparse
import hashlib
import json
import sys
import time
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path

import numpy as np
import onnxruntime
from huggingface_hub import hf_hub_download
from sentence_transformers import CrossEncoder
from transformers import AutoTokenizer

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
QUERY_FILES = (ROOT / "eval" / "bakeoff_gate.toml", ROOT / "eval" / "bakeoff_noanswer.toml")
# Chunks hold up to 1024 reference tokens; the rerankers' own tokenizers can count more, plus the query.
MAX_LENGTH = 1536
Pair = tuple[str, str]


def load_reranker(name: str) -> dict[str, str]:
    rerankers = tomllib.loads((HERE / "arms.toml").read_text(encoding="utf-8"))["rerankers"]
    for reranker in rerankers:
        if reranker["name"] == name:
            return dict(reranker)
    sys.exit(f"unknown reranker {name!r}; known: {', '.join(r['name'] for r in rerankers)}")


def onnx_scorer(reranker: dict[str, str], file: str, max_length: int, batch: int) -> Callable[[list[Pair]], np.ndarray]:
    session = onnxruntime.InferenceSession(
        hf_hub_download(reranker["model"], file, revision=reranker["revision"]), providers=["CPUExecutionProvider"]
    )
    inputs = {i.name for i in session.get_inputs()}
    tokenizer = AutoTokenizer.from_pretrained(reranker["model"], revision=reranker["revision"])

    def score(pairs: list[Pair]) -> np.ndarray:
        out = []
        for start in range(0, len(pairs), batch):
            part = pairs[start : start + batch]
            encoded = tokenizer(
                [q for q, _ in part],
                [t for _, t in part],
                padding=True,
                truncation=True,
                max_length=max_length,
                return_tensors="np",
            )
            logits = session.run(None, {k: v.astype(np.int64) for k, v in encoded.items() if k in inputs})[0]
            out.append(1 / (1 + np.exp(-logits[:, 0])))
        return np.concatenate(out)

    return score


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("reranker")
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--export", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", choices=["cpu", "mps"], default="cpu")
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--max-length", type=int, default=MAX_LENGTH, help="tokens per query-chunk pair")
    parser.add_argument("--onnx", help="an ONNX file in the reranker's pinned repo, scored with onnxruntime on the CPU")
    args = parser.parse_args()
    if args.max_length < 64:
        parser.error("--max-length must be at least 64")
    if args.onnx and args.device != "cpu":
        parser.error("--onnx runs on the CPU")

    reranker = load_reranker(args.reranker)
    candidates = json.loads(args.candidates.read_text(encoding="utf-8"))
    raw = (args.export / "chunks.jsonl").read_bytes()
    if hashlib.sha256(raw).hexdigest() != candidates["chunks_sha256"]:
        sys.exit("the candidates were made from another chunk export")
    texts = [json.loads(line)["embed_text"] for line in raw.decode("utf-8").splitlines()]
    queries = {q["id"]: q["query"] for path in QUERY_FILES for q in tomllib.loads(path.read_text("utf-8"))["queries"]}

    late = reranker.get("kind") == "late-interaction"
    if late and (args.onnx or args.max_length != MAX_LENGTH):
        parser.error("a late-interaction reranker takes its lengths from its checkpoint: no --onnx or --max-length")

    if args.onnx:
        predict = onnx_scorer(reranker, args.onnx, args.max_length, args.batch)
    elif late:
        # sentence-transformers 6 loads the PyLate checkpoint itself (late.py), so PyLate is not installed.
        from sentence_transformers import MultiVectorEncoder

        sys.path.insert(0, str(HERE))  # python -I leaves the script's own folder off the path
        from late import late_predictor

        model = MultiVectorEncoder(reranker["model"], revision=reranker["revision"], device=args.device)
        predict = late_predictor(model, args.batch)
    else:
        model = CrossEncoder(
            reranker["model"], revision=reranker["revision"], device=args.device, max_length=args.max_length
        )

        def predict(pairs: list[Pair]) -> np.ndarray:
            return np.asarray(model.predict(pairs, batch_size=args.batch))

    predict([("warm-up", "warm-up")])
    scores: dict[str, list[list[float]]] = {}
    latencies = []
    for qid, chunk_ids in candidates["queries"].items():
        started = time.perf_counter()
        predicted = predict([(queries[qid], texts[i]) for i in chunk_ids])
        latencies.append(time.perf_counter() - started)
        scores[qid] = [[i, float(s)] for i, s in zip(chunk_ids, predicted, strict=True)]
        print(f"{len(scores)}/{len(candidates['queries'])} queries", end="\r", flush=True)
    pairs = sum(len(c) for c in candidates["queries"].values())
    ms = np.array(latencies) * 1000
    report = {
        "reranker": reranker,
        "candidates": args.candidates.stem,
        "depth": candidates["depth"],
        "device": args.device,
        "max_length": args.max_length,
        "onnx": args.onnx,
        "pairs": pairs,
        "pairs_per_second": round(pairs / sum(latencies), 2),
        "latency_ms": {"p50": round(float(np.percentile(ms, 50))), "p95": round(float(np.percentile(ms, 95)))},
        "versions": {
            p: metadata.version(p)
            for p in ("torch", "sentence-transformers", "transformers", *(("onnxruntime",) if args.onnx else ()))
        },
        "finished": datetime.now(UTC).isoformat(timespec="seconds"),
        "scores": scores,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    name = reranker["name"] if args.max_length == MAX_LENGTH else f"{reranker['name']}-len{args.max_length}"
    if args.onnx:
        name += f"-{Path(args.onnx).stem}"
    out = args.out / f"{name}@{args.candidates.stem}.json"
    out.write_text(json.dumps(report) + "\n", encoding="utf-8")
    latency = report["latency_ms"]
    print(f"\n{reranker['name']}: {pairs} pairs, {report['pairs_per_second']} pairs/s, p95 {latency['p95']} ms")


if __name__ == "__main__":
    main()

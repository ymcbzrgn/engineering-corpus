"""How stable is the no_strong_match line?: embed identical texts under different ONNX Runtime settings
and measure how far each vector moves.

The engine's similarity is the dot product of two unit vectors, so a vector that moves by d (L2) moves any similarity it
enters by at most d. The shift of the query vector plus the shift of a chunk vector therefore bounds how far a query's
best similarity can travel, and that bound is compared with each query's margin to the threshold (NO_MATCH_BELOW,
`crates/corpus-core/src/embed.rs:28`) taken from H2's results.

Usage (each stage is one short heavy slot; run under bakeoff/guard.sh with bakeoff/.venv/bin/python, not uv run):
  stability.py queries --out DIR [--only NAME ...]   the 251 H2 queries under each query config
  stability.py docs    --out DIR [--only NAME ...]   a length-stratified sample of bake-off chunks per doc config
  stability.py report  --out DIR --h2 H2_RESULTS.json   shifts against the engine's own settings, the bound, the margins
The model and tokenizer come from the engine's cache (`data/models`, pinned at embed.rs:30), the same onnxruntime
wheel the engine loads, the engine's truncation (1,024 tokens) and padding to the batch's longest. Nothing is
downloaded.
"""

import argparse
import gc
import json
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = (
    ROOT / "data" / "models" / "models--Teradata--granite-embedding-english-r2" / "snapshots"
    / "cb87d70caafcbb4b13471cee19238c50d2548a7f"
)  # fmt: skip
MAX_TOKENS = 1024
SHUFFLE_SEED = 20261111  # fixed, so the "shuffled" order is the same in every run
PADDING = "[PAD]"
OUTPUT = "sentence_embedding"
# The four orders of the sample that were measured.
QUERY_SETS = {
    "gate_answerable": "bakeoff_gate.toml",
    "gate_noanswer": "bakeoff_noanswer.toml",
    "train_answerable": "bakeoff_train.toml",
    "train_noanswer": "bakeoff_train_noanswer.toml",
}
CHUNKS = ROOT / "data" / "bakeoff" / "export" / "chunks.jsonl"
# The engine asks for Level3 (embed.rs:82), which the ort crate maps to ORT_ENABLE_LAYOUT; the Python wheel's
# default is ALL.
OPT_LEVELS = {
    "layout": onnxruntime.GraphOptimizationLevel.ORT_ENABLE_LAYOUT,
    "all": onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL,
    "extended": onnxruntime.GraphOptimizationLevel.ORT_ENABLE_EXTENDED,
    "basic": onnxruntime.GraphOptimizationLevel.ORT_ENABLE_BASIC,
    "none": onnxruntime.GraphOptimizationLevel.ORT_DISABLE_ALL,
}


@dataclass(frozen=True, slots=True)
class Config:
    name: str
    batch: int
    # "bytes": longest first by UTF-8 bytes, what embed.rs:244 does (`str::len` is bytes); "tokens": longest first by
    # token count (proposed earlier); "none": arrival order; "shuffled": a fixed permutation (SHUFFLE_SEED), because the
    # sample is ordered by length, so its arrival order batches it exactly as the token sort does.
    sort: str = "none"
    # 0 is ONNX Runtime's own default, which is what the engine runs with (it sets no thread count, embed.rs:77-85).
    threads: int = 0
    opt: str = "layout"
    spinning: bool = True
    arena: bool = True
    parallel: bool = False


# The first config of each list is the engine's own and the baseline the others are compared with.
QUERY_CONFIGS = (
    Config("q-engine", batch=1),
    Config("q-engine-again", batch=1),
    Config("q-threads1", batch=1, threads=1),
    Config("q-threads2", batch=1, threads=2),
    Config("q-threads4", batch=1, threads=4),
    Config("q-batch8", batch=8),
    Config("q-batch16-tokens", batch=16, sort="tokens"),
    Config("q-opt-all", batch=1, opt="all"),
    Config("q-opt-extended", batch=1, opt="extended"),
    Config("q-opt-basic", batch=1, opt="basic"),
    Config("q-opt-none", batch=1, opt="none"),
    Config("q-nospin", batch=1, spinning=False),
    Config("q-noarena", batch=1, arena=False),
)
DOC_CONFIGS = (
    Config("d-engine", batch=8, sort="bytes"),
    Config("d-engine-again", batch=8, sort="bytes"),
    Config("d-batch1", batch=1),
    Config("d-batch2", batch=2, sort="bytes"),
    Config("d-batch4", batch=4, sort="bytes"),
    Config("d-batch16", batch=16, sort="bytes"),
    Config("d-sort-tokens", batch=8, sort="tokens"),
    Config("d-shuffled", batch=8, sort="shuffled"),
    Config("d-batch16-tokens", batch=16, sort="tokens"),
    Config("d-threads1", batch=8, sort="bytes", threads=1),
    Config("d-threads2", batch=8, sort="bytes", threads=2),
    Config("d-threads4", batch=8, sort="bytes", threads=4),
    Config("d-threads6", batch=8, sort="bytes", threads=6),
    Config("d-opt-all", batch=8, sort="bytes", opt="all"),
    Config("d-opt-extended", batch=8, sort="bytes", opt="extended"),
    Config("d-opt-basic", batch=8, sort="bytes", opt="basic"),
    Config("d-opt-none", batch=8, sort="bytes", opt="none"),
    Config("d-nospin", batch=8, sort="bytes", spinning=False),
    Config("d-noarena", batch=8, sort="bytes", arena=False),
)


def batch_order(sort: str, texts: Sequence[str], count_tokens: Callable[[str], int]) -> list[int]:
    """The order the texts go to the model in; Python's sort is stable, as Rust's `sort_by_key` is."""
    order = list(range(len(texts)))
    if sort == "none":
        return order
    if sort == "shuffled":
        return np.random.default_rng(SHUFFLE_SEED).permutation(len(texts)).tolist()
    if sort == "bytes":
        return sorted(order, key=lambda i: -len(texts[i].encode("utf-8")))
    if sort == "tokens":
        return sorted(order, key=lambda i: -count_tokens(texts[i]))
    raise ValueError(f"unknown sort {sort!r}")


def embed(session: Any, tokenizer: Any, texts: Sequence[str], *, batch: int, sort: str) -> np.ndarray:
    """One vector per text in input order, however the texts were batched and ordered."""
    order = batch_order(sort, texts, tokenizer.count)
    vectors: list[np.ndarray | None] = [None] * len(texts)
    for start in range(0, len(order), batch):
        chosen = order[start : start + batch]
        encoded = tokenizer.encode_batch([texts[i] for i in chosen])
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        for i, vector in zip(chosen, session.embed_batch(ids, mask), strict=True):
            vectors[i] = vector
    return np.stack([v for v in vectors if v is not None])


def shift_stats(base: np.ndarray, other: np.ndarray) -> dict[str, float]:
    """How far each vector of `other` moved from `base`: L2 distances (max, 99th percentile, median, mean) and the
    lowest cosine, over unit vectors."""
    distances = np.linalg.norm(base.astype(np.float64) - other.astype(np.float64), axis=1)
    cosines = np.sum(base.astype(np.float64) * other.astype(np.float64), axis=1)
    return {
        "count": len(distances),
        "max": float(distances.max()),
        "p99": float(np.percentile(distances, 99)),
        "median": float(np.median(distances)),
        "mean": float(distances.mean()),
        "min_cosine": float(cosines.min()),
    }


def provably_safe(margins: Mapping[str, float], query_shift: float, chunk_shift: float) -> dict[str, list[str]]:
    """Queries whose margin to the threshold is wider than the shifts of the query and the chunk it can suffer."""
    bound = query_shift + chunk_shift
    safe = sorted(name for name, margin in margins.items() if abs(margin) > bound)
    return {"safe": safe, "not_provable": sorted(set(margins) - set(safe))}


def stratified_sample(lengths: Sequence[int], size: int, longest: int) -> list[int]:
    """Indexes of `size` chunks spread evenly over the length distribution, always including the `longest` longest (the
    truncation edge). Deterministic: there is no seed to forget."""
    ranked = sorted(range(len(lengths)), key=lambda i: lengths[i])
    rest = ranked[: len(ranked) - longest]
    positions = np.unique(np.linspace(0, len(rest) - 1, size - longest).round().astype(int))
    return [rest[p] for p in positions] + ranked[len(ranked) - longest :]


class Tokens:
    """The engine's tokenizer: truncation at MAX_TOKENS, padding to the batch's longest, special tokens added."""

    def __init__(self) -> None:
        from tokenizers import Tokenizer

        path = str(MODEL_DIR / "tokenizer.json")
        self._padded = Tokenizer.from_file(path)
        self._padded.enable_truncation(MAX_TOKENS)
        self._padded.enable_padding(pad_id=self._padded.token_to_id(PADDING), pad_token=PADDING)
        # Token counts for the sort are measured without truncation, as `count_tokens` does (embed.rs:235).
        self._counter = Tokenizer.from_file(path)

    def encode_batch(self, texts: Sequence[str]) -> list[Any]:
        return self._padded.encode_batch(list(texts))

    def count(self, text: str) -> int:
        return len(self._counter.encode(text).ids)


class OrtModel:
    """The engine's fp32 graph through onnxruntime: ids and mask in, the pooled unit vector out."""

    def __init__(self, config: Config) -> None:
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = config.threads
        options.graph_optimization_level = OPT_LEVELS[config.opt]
        options.enable_cpu_mem_arena = config.arena
        if not config.spinning:
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        if config.parallel:
            options.execution_mode = onnxruntime.ExecutionMode.ORT_PARALLEL
        self._session = onnxruntime.InferenceSession(
            str(MODEL_DIR / "onnx" / "model-fp32.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}

    def embed_batch(self, ids: np.ndarray, mask: np.ndarray) -> np.ndarray:
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        return self._session.run([OUTPUT], {k: v for k, v in feed.items() if k in self._inputs})[0].astype(np.float32)


def load_queries() -> tuple[list[str], list[str]]:
    ids: list[str] = []
    texts: list[str] = []
    for name, file in QUERY_SETS.items():
        for query in tomllib.loads((ROOT / "eval" / file).read_text(encoding="utf-8"))["queries"]:
            ids.append(f"{name}:{query['id']}")
            texts.append(query["query"])
    return ids, texts


def load_sample(tokens: Tokens, size: int, longest: int) -> tuple[list[int], list[str]]:
    texts = [json.loads(line)["embed_text"] for line in CHUNKS.read_text(encoding="utf-8").splitlines()]
    lengths = [min(tokens.count(t), MAX_TOKENS) for t in texts]
    picked = stratified_sample(lengths, size, longest)
    return picked, [texts[i] for i in picked]


def run_stage(stage: str, configs: Sequence[Config], texts: Sequence[str], out: Path, only: Sequence[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    tokens = Tokens()
    chosen = [c for c in configs if not only or c.name in only]
    unknown = set(only) - {c.name for c in configs}
    if unknown:
        raise SystemExit(f"unknown config {sorted(unknown)}; known: {[c.name for c in configs]}")
    for config in chosen:
        model = OrtModel(config)
        embed(model, tokens, texts[: config.batch], batch=config.batch, sort=config.sort)  # warm-up, discarded
        started = time.perf_counter()
        vectors = embed(model, tokens, texts, batch=config.batch, sort=config.sort)
        seconds = time.perf_counter() - started
        np.save(out / f"{stage}-{config.name}.npy", vectors)
        timing = {"config": config.name, "texts": len(texts), "seconds": round(seconds, 2)}
        print(json.dumps(timing), flush=True)
        del model
        gc.collect()


def report(out: Path, h2_path: Path) -> dict[str, Any]:
    h2 = json.loads(h2_path.read_text(encoding="utf-8"))
    threshold = float(h2["summary"]["threshold"])
    margins = {f"{r['set']}:{r['id']}": r["best_similarity"] - threshold for r in h2["rows"]}
    result: dict[str, Any] = {
        "onnxruntime": onnxruntime.__version__,
        "threshold": threshold,
        "queries": len(margins),
        "margins": {"smallest": sorted(margins.values(), key=abs)[:6]},
        "shifts": {},
    }
    worst = {"q": 0.0, "d": 0.0}
    measured = {"queries": 0, "docs": 0}
    for stage, configs, key in (("queries", QUERY_CONFIGS, "q"), ("docs", DOC_CONFIGS, "d")):
        base_path = out / f"{stage}-{configs[0].name}.npy"
        if not base_path.exists():
            continue
        base = np.load(base_path)
        for config in configs[1:]:
            path = out / f"{stage}-{config.name}.npy"
            if path.exists():
                stats = shift_stats(base, np.load(path))
                result["shifts"][config.name] = stats
                worst[key] = max(worst[key], stats["max"])
                measured[stage] += 1
    result["measured"] = measured
    # A stage that never ran leaves its worst shift at 0.0, which means "not measured", not "measured and zero".
    result["complete"] = all(measured.values())
    result["worst_query_shift"], result["worst_chunk_shift"] = worst["q"], worst["d"]
    for headroom in (1, 10):
        result[f"verdict_x{headroom}"] = provably_safe(margins, worst["q"] * headroom, worst["d"] * headroom)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", choices=["queries", "docs", "report"])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", nargs="*", default=[], help="config names to run (default: all)")
    parser.add_argument("--h2", type=Path, help="H2's results JSON (report stage)")
    parser.add_argument("--sample", type=int, default=160, help="chunks in the doc sample")
    parser.add_argument("--longest", type=int, default=8, help="of which the longest")
    args = parser.parse_args()
    if args.stage == "queries":
        run_stage("queries", QUERY_CONFIGS, load_queries()[1], args.out, args.only)
    elif args.stage == "docs":
        picked, texts = load_sample(Tokens(), args.sample, args.longest)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "docs-sample.json").write_text(json.dumps(picked) + "\n", encoding="utf-8")
        run_stage("docs", DOC_CONFIGS, texts, args.out, args.only)
    else:
        if args.h2 is None:
            parser.error("report needs --h2")
        result = report(args.out, args.h2)
        (args.out / "stability.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in result.items() if k != "shifts"}, indent=2))


if __name__ == "__main__":
    main()

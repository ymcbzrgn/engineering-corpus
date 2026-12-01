"""GPU parity and eval gate check.

Runs two checks before committing a rented GPU to the full 10.34M-chunk run:
1. Per-vector cosine parity: embeds a fixed chunk sample on CPU (`ENGINEERING_CORPUS_EMBED_DEVICE=cpu`) and on the
   candidate device (default `cuda`), asserting the active backend matches `--candidate-device` and every vector has
   cosine similarity >= `--min-cosine` (default 0.999).
2. Shard pipeline + eval gate: indexes `--config` (default `eval/ci.toml`) directly on CPU and via
   `export-shards -> embed-shards -> merge-shards` on the candidate device, runs `--queries` (default
   `eval/ci_queries.toml`), and asserts identical top-20 ranked files per query plus Recall@20 and nDCG@10 >= baseline.

Usage (on a rented GPU with `--features cuda` installed):
  uv run python -m engineering_corpus.bench.gpu_parity --candidate-device cuda --out parity-report.json

Usage (CPU self-test of the shard pipeline on a CPU-only machine):
  uv run python -m engineering_corpus.bench.gpu_parity --candidate-device cpu --min-cosine 0.9999 --out parity-cpu.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from engineering_corpus._core import Engine
from engineering_corpus.cli import _index
from engineering_corpus.evaluate import CHUNKS_PER_QUERY, evaluate_queries, file_ranking, load_queries
from engineering_corpus.shards import export_shards, merge_shards


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _l2_dist(a: list[float], b: list[float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=True)))


def _embed_in_subprocess(
    texts_json: Path,
    vectors_json: Path,
    data_dir: Path,
    models_dir: Path,
    device: str,
    tf32: str,
) -> dict[str, Any]:
    """Runs embedding in a fresh process because ORT's process-wide environment and session cache are set once."""
    code = (
        "import json, sys, time; from pathlib import Path; "
        "from engineering_corpus._core import Engine; "
        "texts = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')); "
        "eng = Engine(Path(sys.argv[3]), models_dir=Path(sys.argv[4])); "
        "backend = eng.embedder_backend(); "
        "eng.embed_texts(texts[:1]); "
        "t0 = time.perf_counter(); vecs = eng.embed_texts(texts); dt = time.perf_counter() - t0; "
        "Path(sys.argv[2]).write_text("
        "json.dumps({'backend': backend, 'seconds': dt, 'vectors': vecs}), encoding='utf-8')"
    )
    env = os.environ.copy()
    env["ENGINEERING_CORPUS_EMBED_DEVICE"] = device
    env["ENGINEERING_CORPUS_EMBED_TF32"] = tf32
    proc = subprocess.run(  # noqa: S603 - fixed argv using current Python interpreter, no shell
        [sys.executable, "-c", code, str(texts_json), str(vectors_json), str(data_dir), str(models_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"embed subprocess ({device}) failed (exit {proc.returncode}):\n{proc.stderr}")
    return json.loads(vectors_json.read_text(encoding="utf-8"))


def _top20_files(engine: Engine, queries_path: Path) -> dict[str, list[str]]:
    queries = load_queries(queries_path)
    out: dict[str, list[str]] = {}
    for q in queries:
        ranking = file_ranking(engine.search(q.query, CHUNKS_PER_QUERY, None))
        ordered = sorted(ranking, key=lambda doc: (-ranking[doc], doc))[:20]
        out[q.id] = ordered
    return out


def run_parity(
    *,
    config_path: Path,
    queries_path: Path,
    baseline_path: Path | None,
    models_dir: Path | None,
    candidate_device: str,
    tf32: str,
    sample_limit: int,
    min_cosine: float,
    scan_secrets: bool,
    out_path: Path | None,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="corpus-gpu-parity-") as tmp_str:
        tmp = Path(tmp_str)
        cpu_data = tmp / "cpu_data"
        shard_data = tmp / "shard_data"
        shards_dir = tmp / "shards"
        vectors_dir = tmp / "vectors"
        cpu_data.mkdir()
        shard_data.mkdir()
        shared_models = models_dir or (tmp / "models")

        # Step 1: Export chunks once from the slice to build our fixed sample.
        export_engine = Engine(shard_data, models_dir=shared_models)
        rc = export_shards(
            config_path,
            shards_dir,
            shard_data,
            shard_size=50_000,
            scan_secrets=scan_secrets,
            engine=export_engine,
        )
        if rc != 0:
            raise RuntimeError(f"export_shards failed with exit code {rc}")
        sample_texts: list[str] = []
        for shard in sorted(shards_dir.glob("shard-*.jsonl")):
            for line in shard.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                sample_texts.append(json.loads(line)["embed_text"])
                if len(sample_texts) >= sample_limit:
                    break
            if len(sample_texts) >= sample_limit:
                break
        if not sample_texts:
            raise RuntimeError("no chunks exported from slice config")

        # Step 2: Embed fixed sample on CPU and on candidate device in isolated processes.
        texts_json = tmp / "sample_texts.json"
        texts_json.write_text(json.dumps(sample_texts), encoding="utf-8")
        cpu_res = _embed_in_subprocess(texts_json, tmp / "cpu_vecs.json", cpu_data, shared_models, "cpu", tf32)
        cand_res = _embed_in_subprocess(
            texts_json, tmp / "cand_vecs.json", shard_data, shared_models, candidate_device, tf32
        )
        if cand_res["backend"] != candidate_device:
            raise RuntimeError(f"expected candidate backend {candidate_device!r}, got {cand_res['backend']!r}")

        cosines = [_cosine(a, b) for a, b in zip(cpu_res["vectors"], cand_res["vectors"], strict=True)]
        l2s = [_l2_dist(a, b) for a, b in zip(cpu_res["vectors"], cand_res["vectors"], strict=True)]
        sorted_cos = sorted(cosines)
        p01_idx = max(0, int(len(sorted_cos) * 0.01))
        min_cos = sorted_cos[0]
        p01_cos = sorted_cos[p01_idx]
        mean_cos = sum(cosines) / len(cosines)
        max_l2 = max(l2s)

        # Step 3: Index directly on CPU vs via shard pipeline on candidate device.
        os.environ["ENGINEERING_CORPUS_EMBED_DEVICE"] = "cpu"
        cpu_engine = Engine(cpu_data, models_dir=shared_models)
        rc_cpu = _index(config_path, cpu_data, scan_secrets=scan_secrets, engine=cpu_engine)
        if rc_cpu != 0:
            raise RuntimeError(f"direct CPU index failed with exit code {rc_cpu}")

        # Embed shards using candidate device in a subprocess so CUDA/TF32 env applies cleanly.
        env_cand = os.environ.copy()
        env_cand["ENGINEERING_CORPUS_EMBED_DEVICE"] = candidate_device
        env_cand["ENGINEERING_CORPUS_EMBED_TF32"] = tf32
        embed_cmd = [
            sys.executable,
            "-c",
            (
                "import sys; from pathlib import Path; "
                "from engineering_corpus._core import Engine; "
                "from engineering_corpus.shards import embed_shards; "
                "eng = Engine(Path(sys.argv[3]), models_dir=Path(sys.argv[4])); "
                "rc = embed_shards(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), engine=eng); "
                "raise SystemExit(rc)"
            ),
            str(shards_dir),
            str(vectors_dir),
            str(shard_data),
            str(shared_models),
        ]
        proc = subprocess.run(  # noqa: S603 - fixed argv using current Python interpreter, no shell
            embed_cmd,
            env=env_cand,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"embed_shards ({candidate_device}) failed:\n{proc.stderr}")

        merge_engine = Engine(shard_data, models_dir=shared_models)
        rc_merge = merge_shards(
            config_path,
            vectors_dir,
            shard_data,
            scan_secrets=scan_secrets,
            prune_every=1,
            prune_age_seconds=0,
            engine=merge_engine,
        )
        if rc_merge != 0:
            raise RuntimeError(f"merge_shards failed with exit code {rc_merge}")

        # Step 4: Compare top-20 rankings and eval metrics.
        queries = load_queries(queries_path)
        cpu_eval = evaluate_queries(queries, cpu_engine.search)
        cand_eval = evaluate_queries(queries, merge_engine.search)
        cpu_top20 = _top20_files(cpu_engine, queries_path)
        cand_top20 = _top20_files(merge_engine, queries_path)
        top20_mismatches = {
            qid: {"cpu": cpu_top20[qid], "candidate": cand_top20[qid]}
            for qid in cpu_top20
            if cpu_top20[qid] != cand_top20[qid]
        }

        baseline_metrics: dict[str, float] | None = None
        baseline_regressions: list[str] = []
        if baseline_path is not None and baseline_path.is_file():
            baseline_metrics = json.loads(baseline_path.read_text(encoding="utf-8")).get("metrics")
            if isinstance(baseline_metrics, dict):
                for metric in ("recall@20", "ndcg@10"):
                    base_val = float(baseline_metrics[metric])
                    got_val = float(cand_eval.metrics[metric])
                    if got_val + 1e-9 < base_val:
                        baseline_regressions.append(f"{metric}: {got_val:.6f} < baseline {base_val:.6f}")

        passed = (min_cos >= min_cosine) and not top20_mismatches and not baseline_regressions
        report: dict[str, Any] = {
            "passed": passed,
            "candidate_device": candidate_device,
            "candidate_backend": cand_res["backend"],
            "tf32": tf32,
            "sample_chunks": len(sample_texts),
            "cpu_chunks_per_s": round(len(sample_texts) / max(cpu_res["seconds"], 1e-6), 2),
            "candidate_chunks_per_s": round(len(sample_texts) / max(cand_res["seconds"], 1e-6), 2),
            "cosine": {
                "min": min_cos,
                "p01": p01_cos,
                "mean": mean_cos,
                "threshold": min_cosine,
            },
            "max_l2_diff": max_l2,
            "top20_exact_match": not top20_mismatches,
            "top20_mismatches": top20_mismatches,
            "eval_cpu": cpu_eval.metrics,
            "eval_candidate": cand_eval.metrics,
            "eval_baseline": baseline_metrics,
            "baseline_regressions": baseline_regressions,
        }
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify CPU vs CUDA vector parity and eval gate.")
    parser.add_argument("--config", type=Path, default=Path("eval/ci.toml"))
    parser.add_argument("--queries", type=Path, default=Path("eval/ci_queries.toml"))
    parser.add_argument("--baseline", type=Path, default=Path("eval/ci_baseline.json"))
    parser.add_argument("--models-dir", type=Path, default=None, help="reuse an existing downloaded model cache")
    parser.add_argument("--candidate-device", choices=["cuda", "cpu"], default="cuda")
    parser.add_argument("--tf32", choices=["1", "0"], default="1")
    parser.add_argument("--sample-limit", type=int, default=256)
    parser.add_argument("--min-cosine", type=float, default=0.999)
    parser.add_argument("--allow-unscanned", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    t0 = time.perf_counter()
    report = run_parity(
        config_path=args.config,
        queries_path=args.queries,
        baseline_path=args.baseline,
        models_dir=args.models_dir,
        candidate_device=args.candidate_device,
        tf32=args.tf32,
        sample_limit=args.sample_limit,
        min_cosine=args.min_cosine,
        scan_secrets=not args.allow_unscanned,
        out_path=args.out,
    )
    elapsed = time.perf_counter() - t0
    print(json.dumps({**report, "elapsed_seconds": round(elapsed, 2)}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

# GPU Indexing Runbook

Short operational guide for embedding the full starred library (~10.34M–11.02M chunks) on a rented CUDA GPU using
the split `embed_key` shard pipeline (Option B). Nothing touches the paid GPU clock until the parity gate and the
2-minute 10,000-chunk speed gate both pass.

## Architecture & Sources

- **Model:** `Teradata/granite-embedding-english-r2@cb87d70caafcbb4b13471cee19238c50d2548a7f`,
  `onnx/model-fp32.onnx` (149,014,272 params, 768-dim L2 unit vectors, `MAX_TOKENS = 1024`, Apache-2.0).
- **Runtime:** `ort =2.0.0-rc.15` (`api-22`, `load-dynamic`, `--features cuda`, MIT OR Apache-2.0) loading
  ONNX Runtime (`onnxruntime-gpu`, MIT) dynamically.
- **Pipeline (Option B — node-initiated SSH transfer, no B2 staging):**
  1. Contabo node exports missing `(embed_key, embed_text)` shards from its own `/data/repos` clones (~5–6 GB zstd) and pushes `shards.tar.zst` to the pod over RunPod's public SSH port (`scripts/gpu-node-transfer.sh push`).
  2. Rented GPU embeds shards into atomic `ECVEC01\0` binary vector shards (~32–34 GB) and writes `SHA256SUMS` + `.READY` (`scripts/gpu-pod-run.sh`).
  3. Contabo node pulls `.ecvec` shards + `manifest.json` + `SHA256SUMS` over SSH without compression (`scripts/gpu-node-transfer.sh pull`), verifies SHA-256 locally, and writes `.PULLED` so the pod stops itself via `runpodctl pod stop`.
  4. Contabo merges `.ecvec` shards by `embed_key` (`SHA-256(profile + embed_text)`) with periodic LanceDB pruning.
- **Security boundary:** Only the hosting node's SSH **public** key is placed on the pod. No private key, node-facing credential, API token, or B2 secret resides on the pod, and no real pod IP/port is ever written into the repo.
- **Helper scripts:**
  - Hosting node (Contabo): [`scripts/gpu-node-transfer.sh`](../scripts/gpu-node-transfer.sh) (`push`, `pull`, `status`)
  - Rented GPU pod (RunPod): [`scripts/gpu-pod-run.sh`](../scripts/gpu-pod-run.sh) (watchdog, driver/CUDA 12 setup, Gate 1, Gate 2, `embed-shards`, checksums, auto-stop)

## Step 1 — Export Missing Chunks on the Hosting Node (Before Renting GPU)

Pause the slow CPU indexer and daily star refresh so clones do not drift mid-window (do this only on rental day):

```bash
kubectl -n corpus scale deploy/corpus-index --replicas=0
sudo systemctl stop corpus-refresh.timer
```

Run `corpus export-shards` inside the `corpus-tools` / `corpus-index` environment against `/data`. Already-indexed
chunks (e.g. the 30,068 chunks already in `chunks.lance`) are skipped automatically:

```bash
corpus export-shards /config/stars.toml \
  --data-dir /data \
  --out /data/gpu-run/shards \
  --shard-size 100000
```

Compress the text shards (~5–6 GB); once the RunPod pod is up with the node's SSH public key, push them from Contabo over RunPod's public SSH port (verifies SHA-256 on the pod):

```bash
tar -C /data/gpu-run -cf - shards | zstd -T0 -3 -o /data/gpu-run/shards.tar.zst

# Run once the GPU pod is provisioned (pass the RunPod public SSH host/port on the CLI):
./scripts/gpu-node-transfer.sh push \
  --host <POD_HOST> \
  --port <POD_PORT> \
  --archive /data/gpu-run/shards.tar.zst \
  --remote-dir /workspace
```

## Step 2 — Provision & Run the Rented GPU

**Budget & spec (Option B):** Approved $15 RunPod prepaid credit cap with **auto-pay OFF**. Minimum spec: ≥16 GB VRAM (24 GB preferred; **avoid T4**, no TF32), ≥4–6 vCPU (≥8 vCPU for H100), ≥16 GB RAM, ≥80 GB disk (100 GB recommended). Place **only** the hosting node's SSH public key on the pod; do not copy any private keys or tokens onto the pod.

### Automated end-to-end pod run (`scripts/gpu-pod-run.sh`)

After pushing `shards.tar.zst` from the hosting node (Step 1), run the helper script inside a `tmux` session on the pod. It arms the hard `runpodctl pod stop` watchdog first, checks the NVIDIA driver, installs the CUDA 12 `onnxruntime-gpu==1.26.0` branch and `--features cuda` engine, runs Gate 1 (`gpu_parity`), unpacks shards, runs Gate 2 (2-minute 10,000-chunk speed gate) + `embed-shards`, writes `SHA256SUMS` + `.READY`, waits up to `--grace-minutes` for the hosting node to pull and write `.PULLED`, and stops the pod automatically:

```bash
# RTX 4090 (--max-hours 30) or Secure RTX A5000 (--max-hours 45):
./scripts/gpu-pod-run.sh \
  --max-hours 30 \
  --ort-version 1.26.0 \
  --grace-minutes 30
```

Use `--dry-run` to preview every step before executing, `--ort-version auto` if you want `1.31.1` on driver ≥580, or `--grace-minutes 0` to stop the pod immediately upon completion (zero idle grace window).

### Manual step reference (what `gpu-pod-run.sh` executes)

Check host NVIDIA driver first (`nvidia-smi`):

| Host NVIDIA Driver | `onnxruntime-gpu` version | CUDA / cuDNN stack |
| :--- | :--- | :--- |
| **≥ 525 (CUDA 12.x)** | `onnxruntime-gpu[cuda,cudnn]==1.26.0` | CUDA 12.8 + cuDNN 9.x *(widest cloud support)* |
| **≥ 580 (CUDA 13.0, CC ≥ 7.5)** | `onnxruntime-gpu[cuda,cudnn]==1.31.1` | CUDA 13.0 + cuDNN 9.x |

> **Never install both `onnxruntime` and `onnxruntime-gpu` in the same environment.** Uninstall CPU `onnxruntime`
> before installing `onnxruntime-gpu[cuda,cudnn]`.

Build/install the engine with `--features cuda` (needs Rust 1.92, `protoc`, `maturin`):

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install maturin ranx
uv pip install "onnxruntime-gpu[cuda,cudnn]==1.26.0"   # or 1.31.1 on driver >= 580
maturin develop --release --features cuda
# Ensure CPU onnxruntime was not pulled back in:
python -c 'from engineering_corpus import _onnxruntime as o; p = o.library(); print(p, o.has_cuda_provider(p.parent))'
```

Confirm CUDA initializes (must print `cuda`, never silently `cpu`):

```bash
ENGINEERING_CORPUS_EMBED_DEVICE=cuda \
  python -c 'from engineering_corpus._core import Engine; print(Engine("/tmp/probe").embedder_backend())'
```

## Step 3 — Gate 1: Parity & Eval Gate (~15–30 min)

Run the fixed-sample CPU vs CUDA parity check and CI eval gate before touching the 10.34M shards:

```bash
python -m engineering_corpus.bench.gpu_parity \
  --config eval/ci.toml \
  --queries eval/ci_queries.toml \
  --baseline eval/ci_baseline.json \
  --candidate-device cuda \
  --tf32 1 \
  --min-cosine 0.999 \
  --out /tmp/gpu-parity-tf32.json
```

Pass criteria (all must hold):
- `candidate_backend == "cuda"`
- `cosine.min >= 0.999`
- `top20_exact_match == true`
- `baseline_regressions == []` (Recall@20 and nDCG@10 do not drop below `eval/ci_baseline.json`)

If `cosine.min < 0.999` or any top-20 mismatch occurs under TF32, re-run with `--tf32 0` (strict IEEE fp32) and export
`ENGINEERING_CORPUS_EMBED_TF32=0` for the full run. *(Note: RTX 4090 keeps full 82.6 TFLOPS with TF32 off; A100 drops
to 19.5 TFLOPS — abort and switch card if A100 needs `TF32=0`.)*

## Step 4 — Gate 2: 2-Minute 10,000-Chunk Speed Gate & Full Shard Run

Unpack `shards.tar.zst` to `/workspace/shards`. Run `corpus embed-shards` with `--smoke-chunks 10000` and the
approved worst-case hour cap (`--max-hours <APPROVED_CAP>`):

```bash
ENGINEERING_CORPUS_EMBED_DEVICE=cuda \
ENGINEERING_CORPUS_EMBED_TF32=1 \
ENGINEERING_CORPUS_EMBED_BATCH_TOKENS=16384 \
ENGINEERING_CORPUS_EMBED_MAX_BATCH_ROWS=128 \
corpus embed-shards /workspace/shards \
  --out /workspace/vectors \
  --data-dir /workspace/data \
  --smoke-chunks 10000 \
  --max-hours <APPROVED_HOUR_CAP>
```

- **Hard stop rule:** Within ~2 minutes, `embed-shards` embeds 10,000 real chunks, prints measured `chunks/s` and
  projected total hours, and **exits with code 2** (aborting before the full run) if projected hours exceed
  `--max-hours`. Terminate the GPU immediately if it aborts and report the measured rate.
- **Resumability:** Each `shard-NNNN.ecvec` is written atomically via a `.tmp` sibling and skipped if already present.
  Re-running the exact same command resumes cleanly after any interruption.
- **VRAM tuning:** On 24–80 GB GPUs, `ENGINEERING_CORPUS_EMBED_BATCH_TOKENS=32768` may raise throughput ~10–15% while
  staying under ~10 GB VRAM; test during the smoke run only.

## Step 5 — Pull Vectors from the Hosting Node & Terminate GPU Immediately

Once `gpu-pod-run.sh` finishes `embed-shards`, it verifies `manifest.json` coverage, writes atomic `SHA256SUMS` + `.READY`, and waits up to `--grace-minutes` (default 30 min) before calling `runpodctl pod stop "$RUNPOD_POD_ID"`.

From Contabo (you can start this in `tmux` with `--wait` while embedding is still running), pull `/workspace/vectors` (~32–34 GB; raw `f32` vectors do not compress, so compression is disabled), verify `SHA256SUMS` + `manifest.json` locally, and signal `.PULLED` so the pod stops immediately:

```bash
./scripts/gpu-node-transfer.sh pull \
  --host <POD_HOST> \
  --port <POD_PORT> \
  --out-dir /data/gpu-run/vectors \
  --jobs 4 \
  --wait
```

Check progress anytime with `./scripts/gpu-node-transfer.sh status --host <POD_HOST> --port <POD_PORT>` (pass `--method scp` if `rsync` is unavailable on the pod). Once the local `SHA256SUMS` check passes and the pod is stopped, **delete/terminate the pod in RunPod** immediately so stopped volume disk billing stops.

## Step 6 — Merge on the Hosting Node (with Periodic Pruning)

With `vectors/` verified at `/data/gpu-run/vectors` (~32–34 GB; fits comfortably in 256 GB free disk), run `corpus merge-shards` with `--prune-every 25 --prune-age-seconds 0` so LanceDB does not keep 7 days of intermediate index versions (~200+ GB bloat):

```bash
corpus merge-shards /config/stars.toml \
  --data-dir /data \
  --vectors-dir /data/gpu-run/vectors \
  --prune-every 25 \
  --prune-age-seconds 0
```

Verify the merged index (`corpus search "verify hmac signature" --data-dir /data`, `du -sh /data/index/*.lance`),
remove `/data/gpu-run/` staging files once the next snapshot is taken, and resume nightly deltas:

```bash
sudo systemctl start corpus-refresh.timer
kubectl -n corpus scale deploy/corpus-index --replicas=1
```

# GPU Indexing Runbook

Short operational guide for embedding the full starred library (~10.34M–11.02M chunks) on a rented CUDA GPU using
the split `embed_key` shard pipeline. Nothing touches the paid GPU clock until the parity gate and the
2-minute 10,000-chunk speed gate both pass.

## Architecture & Sources

- **Model:** `Teradata/granite-embedding-english-r2@cb87d70caafcbb4b13471cee19238c50d2548a7f`,
  `onnx/model-fp32.onnx` (149,014,272 params, 768-dim L2 unit vectors, `MAX_TOKENS = 1024`, Apache-2.0).
- **Runtime:** `ort =2.0.0-rc.15` (`api-22`, `load-dynamic`, `--features cuda`, MIT OR Apache-2.0) loading
  ONNX Runtime (`onnxruntime-gpu`, MIT) dynamically.
- **Pipeline (node-initiated SSH transfer, no object-storage staging):**
  1. Hosting node exports missing `(embed_key, embed_text)` shards from its own `/data/repos` clones (~5–6 GB zstd) and pushes `shards.tar.zst` to the pod over RunPod's public SSH port (`scripts/gpu-node-transfer.sh push`).
  2. Rented GPU embeds shards into atomic `ECVEC01\0` binary vector shards (~32–34 GB) and writes `SHA256SUMS` + `.READY` (`scripts/gpu-pod-run.sh`).
  3. Hosting node pulls `.ecvec` shards + `manifest.json` + `SHA256SUMS` over SSH without compression (`scripts/gpu-node-transfer.sh pull`), verifies SHA-256 locally, and writes `.PULLED` so the pod stops itself via `runpodctl pod stop`.
  4. Hosting node merges `.ecvec` shards by `embed_key` (`SHA-256(profile + embed_text)`) in two stages so the ~10.34M `IVF_PQ` vector index is built once across the full table.
- **Security boundary:** Only the hosting node's SSH **public** key is placed on the pod. No private key, node-facing credential, API token, or storage secret resides on the pod, and no real pod IP, internal hostname, or port is ever written into the repo.
- **Helper scripts:**
  - Hosting node: [`scripts/gpu-node-transfer.sh`](../scripts/gpu-node-transfer.sh) (`push`, `pull`, `status`)
  - Rented GPU pod: [`scripts/gpu-pod-run.sh`](../scripts/gpu-pod-run.sh) (watchdog, driver/CUDA 12 setup, Gate 1, Gate 2, `embed-shards`, checksums, auto-stop)

## Step 1 — Export Missing Chunks on the Hosting Node (Before Renting GPU)

Verify the hosting pod or process has a memory limit of at least `10Gi` (for the final `IVF_PQ` build in Step 6), stop the slow CPU indexer and daily star refresh so clones do not drift mid-window, and record baseline memory and disk headroom:

```bash
kubectl -n corpus scale deploy/corpus-index --replicas=0
sudo systemctl stop corpus-refresh.timer
free -h && df -h /data /tmp
```

Run `corpus export-shards` inside the `corpus-tools` / `corpus-index` environment against `/data`. Already-indexed
chunks (e.g. the 30,068 chunks already in `chunks.lance`) are skipped automatically:

```bash
corpus export-shards /config/stars.toml --hosted \
  --data-dir /data \
  --out /data/gpu-run/shards \
  --shard-size 100000
```

Compress the text shards (~5–6 GB); once the GPU pod is up with the node's SSH public key, push them from the hosting node over the pod's public SSH port (verifies SHA-256 on the pod):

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

From the hosting node (you can start this in `tmux` with `--wait` while embedding is still running), pull `/workspace/vectors` (~32–34 GB; raw `f32` vectors do not compress, so compression is disabled), verify `SHA256SUMS` + `manifest.json` locally, and signal `.PULLED` so the pod stops immediately:

```bash
./scripts/gpu-node-transfer.sh pull \
  --host <POD_HOST> \
  --port <POD_PORT> \
  --out-dir /data/gpu-run/vectors \
  --jobs 4 \
  --wait
```

Check progress anytime with `./scripts/gpu-node-transfer.sh status --host <POD_HOST> --port <POD_PORT>` (pass `--method scp` if `rsync` is unavailable on the pod). The pull requires checksums for `manifest.json` and every shard listed in it before signaling `.PULLED`. Once the pod is stopped, **delete/terminate the pod in RunPod** immediately so stopped volume disk billing stops.

## Step 6 — Two-Stage Merge & Single-Pass `IVF_PQ` Build on the Hosting Node

Building the `IVF_PQ` vector index as soon as the table crosses 100,000 chunks creates ~12 partitions and triggers repeated partition splits across the remaining ~1,000 repos. Instead, merge all shards with `ENGINEERING_CORPUS_ANN_THRESHOLD` raised above the library size (updating FTS and bitmap indexes only), then remerge the final repo at the 100,000 threshold (without `--prune`) so the ~10.34M-row `IVF_PQ` index is built once across the full table (~1,262 partitions).

### Prerequisites

Use an engine build that supports `ENGINEERING_CORPUS_ANN_THRESHOLD`. Confirm all writers are stopped, the pod or process memory limit is **at least `10Gi`**, and `/data` has at least 45–50 GB free (~31.64 GB raw vectors, ~1.2–1.5 GB index files, and ~2–5 GB temporary shuffle files under `TMPDIR`). Record `free -h` and `df -h`:

```bash
kubectl -n corpus scale deploy/corpus-index --replicas=0
sudo systemctl stop corpus-refresh.timer
mkdir -p /data/gpu-run/tmp
free -h && df -h /data /tmp /data/gpu-run/tmp
```

Both merge commands use `--hosted`. The hosting environment needs access to the GitHub API to verify that every repo is public and owned by a personal account (`owner.type == "User"`). Organization-owned or unverified repos are skipped and the merge can return nonzero after processing the verified repos. Resolve any failures before starting Stage 2.

To verify on a separate machine, run `corpus hosted-decisions SLICE --protected-owners-file PREFIXES --out DECISIONS` with a GitHub token. This checks canonical public User ownership, resolves each commit, and records the licence evidence for that pin. A licence HTTP 404 gives a U verdict only when the repository metadata explicitly reports no licence. For NOASSERTION, the engine scans the pinned licence file and records U if it cannot read or classify it. A U decision serves locations and verdicts without code text, including files with permissive findings. Per-file licence verdicts remain in the index. Send the decision file to the hosting machine and deliver both printed SHA256 values through a separate trusted channel. Add `--hosted-decisions DECISIONS --hosted-slice-sha256 SLICE_SHA --hosted-decisions-sha256 DECISIONS_SHA` to `merge-shards --hosted`. Generate a file and hashes for each stage's exact slice. Invalid, incomplete, future-dated or more-than-48-hour-old evidence stops merge before any write. When ownership, visibility or the licence changes, verify again. Plain `--hosted` still verifies against GitHub directly.

To include public organization repositories, add `--allow-public-organizations` when creating the decision file and when merging with it. On the issuing machine, use the GitHub credential of the user whose organization memberships govern the slice and keep the protected owner prefixes current. The issuer requires a complete [authenticated membership listing](https://docs.github.com/en/rest/orgs/members#list-organization-memberships-for-the-authenticated-user), excludes active and pending memberships, and checks memberships again before publishing organization decisions. Classic or OAuth tokens need organization membership read access. Incomplete membership checks, protected owners and private repositories stop issuance. The decision file contains the non-membership result for each accepted organization repository. The credential and membership list stay on the issuing machine. Live `--hosted` still accepts only public personal repositories.

### Stage 1 — Merge all shards without building the vector index

```bash
ENGINEERING_CORPUS_ANN_THRESHOLD=1000000000 \
LANCE_CPU_THREADS=4 \
TOKIO_WORKER_THREADS=4 \
TMPDIR=/data/gpu-run/tmp \
corpus merge-shards /config/stars.toml --hosted \
  --data-dir /data \
  --vectors-dir /data/gpu-run/vectors \
  --prune-every 25 \
  --prune-age-seconds 0
```

### Stage 2 — Build the 10.34M `IVF_PQ` index in one pass

Extract the last `[[repos]]` entry into `/tmp/last-repo.toml`. Confirm that it merged successfully in Stage 1, then merge it again at the production threshold of 100,000 and **without `--prune`** so the other repositories remain indexed. The extraction uses Python 3.11+ and checks that the result preserves the slice settings and contains exactly the final repo.

```bash
python3 - /config/stars.toml /tmp/last-repo.toml <<'PY'
from pathlib import Path
import re
import sys
import tomllib

source, dest = map(Path, sys.argv[1:])
text = source.read_text(encoding="utf-8")
config = tomllib.loads(text)
headers = list(re.finditer(r"(?m)^[ \t]*\[\[[ \t]*repos[ \t]*\]\][ \t]*(?:#.*)?$", text))
repos = config.get("repos", [])
if not repos or len(headers) != len(repos):
    raise SystemExit("Expected one [[repos]] header per repository")
last = text[:headers[0].start()] + text[headers[-1].start():]
if tomllib.loads(last) != {**config, "repos": repos[-1:]}:
    raise SystemExit("Extracted slice differs from the final repository or slice settings")
dest.write_text(last, encoding="utf-8")
print(repos[-1]["url"])
PY
```

```bash
time ENGINEERING_CORPUS_ANN_THRESHOLD=100000 \
LANCE_CPU_THREADS=4 \
TOKIO_WORKER_THREADS=4 \
TMPDIR=/data/gpu-run/tmp \
corpus merge-shards /tmp/last-repo.toml --hosted \
  --data-dir /data \
  --vectors-dir /data/gpu-run/vectors \
  --prune-every 1 \
  --prune-age-seconds 0
```

Start Stage 1 from a table without a vector index. Raising the threshold only suppresses creation. If a vector index already exists, including when Stage 2 is repeated, the merge optimizes the existing index.

## Step 7 — Verify Index, Query Latency & Overlap, Then Resume Services

Confirm the file listing includes an `index.idx`, then time one scoped query and one unscoped query in Bash. Use an indexed repo ID from the hosted slice for the scoped query. The scoped query uses a flat scan when its candidate count is below the filtered ANN threshold. Compare unscoped ANN with forced flat using the same query. Resolve failed commands or missing results before resuming services.

```bash
set -o pipefail

# 1) Index presence and disk footprint
du -sh /data/index/*.lance
find /data/index/chunks.lance/_indices -maxdepth 2 -type f -name index.idx -ls

# 2) Scoped query latency (set the repo ID from the hosted slice)
SCOPED_REPO=github.com/owner/repo
time corpus search "verify hmac signature" \
  --repo "$SCOPED_REPO" -k 20 --data-dir /data

# 3) Unscoped query latency (ANN) vs forced flat scan and overlap@20
time ENGINEERING_CORPUS_ANN_THRESHOLD=100000 \
  corpus search "verify hmac signature" -k 20 --data-dir /data \
  | tee /tmp/ann-unscoped.txt

time ENGINEERING_CORPUS_ANN_THRESHOLD=1000000000 \
  ENGINEERING_CORPUS_ANN_FILTERED_THRESHOLD=1000000000 \
  corpus search "verify hmac signature" -k 20 --data-dir /data \
  | tee /tmp/flat-unscoped.txt

python3 - /tmp/ann-unscoped.txt /tmp/flat-unscoped.txt <<'PY'
from pathlib import Path
import re
import sys

row = re.compile(r"\S+\s+(\S+)\s+(.+:\d+-\d+)  \[[^\]]+\]")

def result_keys(path):
    hits = set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        match = row.fullmatch(line.strip())
        if match is None:
            raise SystemExit(f"{path}: unexpected search output: {line!r}")
        hits.add(match.groups())
    if len(hits) != 20:
        raise SystemExit(f"{path}: expected 20 distinct hits, got {len(hits)}")
    return hits

ann, flat = map(result_keys, sys.argv[1:])
overlap = len(ann & flat)
print(f"overlap@20 = {overlap}/20 ({overlap / 20:.3f})")
PY
```

Once verification passes, clean up `/tmp/last-repo.toml` and `/tmp/*-unscoped.txt`, remove `/data/gpu-run/` after the next snapshot is taken, and resume nightly deltas:

```bash
rm -f /tmp/last-repo.toml /tmp/ann-unscoped.txt /tmp/flat-unscoped.txt
sudo systemctl start corpus-refresh.timer
kubectl -n corpus scale deploy/corpus-index --replicas=1
```

## RAM Fallback Steps (If OOM or Heavy Swap Occurs)

Apply in order only if the hosting node hits OOM or sustained swap pressure during Step 6:

1. **Throttle worker threads and keep `TMPDIR` on disk:** Set `LANCE_CPU_THREADS=2 TOKIO_WORKER_THREADS=2 RAYON_NUM_THREADS=2` and verify `TMPDIR=/data/gpu-run/tmp` is not on `tmpfs`.
2. **Merge in 200–300 repo slices:** Split `/config/stars.toml` into `stars-part1.toml`, `stars-part2.toml`, ... and merge every part with `ENGINEERING_CORPUS_ANN_THRESHOLD=1000000000 --prune-every 25 --prune-age-seconds 0` (without `--prune`) to clear heap fragmentation between processes before running Stage 2 on `/tmp/last-repo.toml`.
3. **Reduce partition count (`crates/corpus-core/src/store.rs`):** Set `.num_partitions(512)` (or `.target_partition_size(20_000)`) in `vector_index` to halve the IVF training sample (~323k vectors / ~2.2–2.8 GB down to ~131k vectors / ~0.9–1.2 GB).
4. **Halve training sample rate (`crates/corpus-core/src/store.rs`):** Set `IvfPqIndexBuilder::sample_rate(128)` to halve both IVF and PQ training sample memory.
5. **Temporary NVMe swap:** Add 8–16 GB temporary swap for the brief IVF KMeans peak during index creation; steady-state serving uses ~0.99 GB of PQ codes plus BM25 and the embedding model.

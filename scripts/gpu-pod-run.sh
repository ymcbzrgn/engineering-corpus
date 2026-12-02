#!/usr/bin/env bash
# Rental-day GPU setup, watchdog, parity/speed gates, shard embedding, and auto-stop
# for Engineering Corpus Option B.
#
# Security boundary:
#   - No Contabo SSH private key, IP, token, or B2 credential lives on this pod.
#   - The hosting node pushes shards and pulls vectors over RunPod's public SSH port.
#   - Auto-stop uses only RunPod's pod-scoped `runpodctl pod stop "$RUNPOD_POD_ID"`.

set -euo pipefail

MAX_HOURS="30"
WATCHDOG_HOURS=""
ORT_VERSION="1.26.0"
TF32="1"
SMOKE_CHUNKS="10000"
BATCH_TOKENS="16384"
MAX_BATCH_ROWS="128"
REPO_DIR="/workspace/engineering-corpus"
VENV_DIR=""
SHARDS_ARCHIVE="/workspace/shards.tar.zst"
SHARDS_DIR="/workspace/shards"
VECTORS_DIR="/workspace/vectors"
DATA_DIR="/workspace/data"
PARITY_OUT="/workspace/parity.json"
GRACE_MINUTES="30"
SKIP_SETUP=0
SKIP_PARITY=0
SKIP_UNPACK=0
NO_WATCHDOG=0
NO_AUTO_STOP=0
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: gpu-pod-run.sh [OPTIONS]

Run the full Option B GPU embedding lifecycle on a rented RunPod CUDA pod:
  1. Arm an epoch-based watchdog timer (runpodctl pod stop after --watchdog-hours).
  2. Verify NVIDIA driver, VRAM, CPU, RAM, and disk (rejects T4 and driver <525).
  3. Install onnxruntime-gpu (CUDA 12 branch 1.26.0 by default) and build --features cuda.
  4. Gate 1: run CPU-vs-CUDA parity and CI eval gate (min cosine 0.999).
  5. Unpack shards.tar.zst (verifying .sha256 if present).
  6. Gate 2 + full run: corpus embed-shards with 10,000-chunk 2-min speed gate.
     Exit code 2 aborts immediately and stops the pod.
  7. Verify manifest.json shard coverage, write atomic SHA256SUMS + .READY.
  8. Wait up to --grace-minutes for Contabo pull (.PULLED), then runpodctl pod stop.

Options:
  --max-hours N          Worst-case hour cap for embed-shards and default watchdog
                         (default: 30; use 30 for RTX 4090, 45 for RTX A5000)
  --watchdog-hours N     Override hard watchdog timer hours (default: --max-hours)
  --ort-version VER      onnxruntime-gpu version: 1.26.0 | 1.31.1 | auto
                         (default: 1.26.0 for CUDA 12.x on driver >=525;
                          auto picks 1.31.1 on driver >=580, else 1.26.0)
  --tf32 1|0             TF32 toggle for parity and embed-shards (default: 1)
  --smoke-chunks N       Speed-gate sample size (default: 10000)
  --batch-tokens N       ENGINEERING_CORPUS_EMBED_BATCH_TOKENS (default: 16384)
  --max-batch-rows N     ENGINEERING_CORPUS_EMBED_MAX_BATCH_ROWS (default: 128)
  --repo-dir PATH        Engine repo path on pod (default: /workspace/engineering-corpus)
  --venv-dir PATH        Virtualenv path (default: <repo-dir>/.venv)
  --shards-archive PATH  Input archive path (default: /workspace/shards.tar.zst)
  --shards-dir PATH      Unpacked shards dir (default: /workspace/shards)
  --vectors-dir PATH     Output vectors dir (default: /workspace/vectors)
  --data-dir PATH        Engine data/model cache dir (default: /workspace/data)
  --parity-out PATH      Gate 1 JSON report path (default: /workspace/parity.json)
  --grace-minutes N      Minutes to wait for .PULLED before pod stop (default: 30; 0=immediate)
  --skip-setup           Skip venv/onnxruntime-gpu/maturin build
  --skip-parity          Skip Gate 1 parity check (only after a prior pass on this pod)
  --skip-unpack          Skip unpacking --shards-archive
  --no-watchdog          Do not start background watchdog timer
  --no-auto-stop         Do not call runpodctl pod stop on exit/completion
  --dry-run              Print planned commands without modifying state or running jobs
  -h, --help             Show this help message
EOF
}

log() {
  printf '[gpu-pod-run %s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

die() {
  log "ERROR: $*" >&2
  exit 1
}

run_cmd() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

require_uint() {
  case "$2" in
    ''|*[!0-9]*) die "$1 must be a non-negative integer (got: '$2')" ;;
  esac
}

require_pos_num() {
  if ! [[ "$2" =~ ^[0-9]+([.][0-9]+)?$ ]] || [[ "$2" =~ ^0+([.]0+)?$ ]]; then
    die "$1 must be a positive number (got: '$2')"
  fi
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --max-hours)       MAX_HOURS="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --watchdog-hours)  WATCHDOG_HOURS="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --ort-version)     ORT_VERSION="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --tf32)            TF32="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --smoke-chunks)    SMOKE_CHUNKS="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --batch-tokens)    BATCH_TOKENS="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --max-batch-rows)  MAX_BATCH_ROWS="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --repo-dir)        REPO_DIR="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --venv-dir)        VENV_DIR="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --shards-archive)  SHARDS_ARCHIVE="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --shards-dir)      SHARDS_DIR="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --vectors-dir)     VECTORS_DIR="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --data-dir)        DATA_DIR="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --parity-out)      PARITY_OUT="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --grace-minutes)   GRACE_MINUTES="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --skip-setup)      SKIP_SETUP=1; shift ;;
    --skip-parity)     SKIP_PARITY=1; shift ;;
    --skip-unpack)     SKIP_UNPACK=1; shift ;;
    --no-watchdog)     NO_WATCHDOG=1; shift ;;
    --no-auto-stop)    NO_AUTO_STOP=1; shift ;;
    --dry-run)         DRY_RUN=1; shift ;;
    -h|--help)         usage; exit 0 ;;
    *)                 die "Unknown argument: $1 (use --help)" ;;
  esac
done

require_pos_num "--max-hours" "$MAX_HOURS"
if [ -z "$WATCHDOG_HOURS" ]; then
  WATCHDOG_HOURS="$MAX_HOURS"
fi
require_pos_num "--watchdog-hours" "$WATCHDOG_HOURS"
require_uint "--smoke-chunks" "$SMOKE_CHUNKS"
require_uint "--batch-tokens" "$BATCH_TOKENS"
require_uint "--max-batch-rows" "$MAX_BATCH_ROWS"
require_uint "--grace-minutes" "$GRACE_MINUTES"

case "$TF32" in
  0|1) ;;
  *) die "--tf32 must be 0 or 1 (got: '$TF32')" ;;
esac

case "$ORT_VERSION" in
  1.26.0|1.31.1|auto) ;;
  *) die "--ort-version must be 1.26.0, 1.31.1, or auto (got: '$ORT_VERSION')" ;;
esac

if [ -z "$VENV_DIR" ]; then
  VENV_DIR="${REPO_DIR}/.venv"
fi

stop_pod() {
  local reason="$1"
  if [ "$NO_AUTO_STOP" -eq 1 ]; then
    log "Auto-stop disabled (--no-auto-stop). Reason: ${reason}. Stop/terminate the pod manually!"
    return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would stop pod (${reason}): runpodctl pod stop \"\${RUNPOD_POD_ID}\""
    return 0
  fi
  if [ -n "${RUNPOD_POD_ID:-}" ] && command -v runpodctl >/dev/null 2>&1; then
    log "Stopping RunPod pod (${reason}) via runpodctl pod stop."
    log "Reminder: volume disk still bills while stopped; delete/terminate the pod once Contabo verifies SHA256SUMS."
    runpodctl pod stop "$RUNPOD_POD_ID"
  else
    log "WARNING: RUNPOD_POD_ID or runpodctl unavailable (${reason}). Stop/terminate the pod manually!"
  fi
}

arm_watchdog() {
  if [ "$NO_WATCHDOG" -eq 1 ]; then
    log "Watchdog disabled (--no-watchdog)."
    return 0
  fi
  local ws_root state_file pid_file log_file watch_secs
  ws_root="$(dirname "$VECTORS_DIR")"
  state_file="${ws_root}/.gpu_pod_start_epoch"
  pid_file="${ws_root}/.gpu_pod_watchdog.pid"
  log_file="${ws_root}/watchdog.log"
  watch_secs="$(python3 -c "import sys; print(int(round(float(sys.argv[1]) * 3600)))" "$WATCHDOG_HOURS")"

  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would arm ${WATCHDOG_HOURS}h (${watch_secs}s) watchdog using ${state_file} -> runpodctl pod stop \"\${RUNPOD_POD_ID}\" (log: ${log_file})"
    return 0
  fi

  mkdir -p "$ws_root"
  if [ -f "$pid_file" ]; then
    local existing_pid
    existing_pid="$(cat "$pid_file" 2>/dev/null || true)"
    if [ -n "$existing_pid" ] && kill -0 "$existing_pid" 2>/dev/null; then
      log "Watchdog already running (pid=${existing_pid}, log=${log_file})."
      return 0
    fi
  fi

  if [ ! -f "$state_file" ]; then
    date +%s > "$state_file"
  fi
  local start_epoch end_epoch
  start_epoch="$(cat "$state_file")"
  end_epoch=$(( start_epoch + watch_secs ))

  if [ -z "${RUNPOD_POD_ID:-}" ] || ! command -v runpodctl >/dev/null 2>&1; then
    log "WARNING: RUNPOD_POD_ID or runpodctl not found; watchdog will log expiry but cannot call runpodctl."
  fi

  nohup bash -c '
    end="$1"
    logf="$2"
    while [ "$(date +%s)" -lt "$end" ]; do
      sleep 60
    done
    printf "[watchdog %s] Max wall-clock reached; triggering runpodctl pod stop\n" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$logf"
    if [ -n "${RUNPOD_POD_ID:-}" ] && command -v runpodctl >/dev/null 2>&1; then
      runpodctl pod stop "$RUNPOD_POD_ID" >> "$logf" 2>&1
    else
      printf "[watchdog %s] ERROR: RUNPOD_POD_ID or runpodctl missing\n" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$logf"
    fi
  ' _ "$end_epoch" "$log_file" </dev/null >>"$log_file" 2>&1 &
  echo "$!" > "$pid_file"
  log "Armed hard watchdog: ${WATCHDOG_HOURS}h from epoch ${start_epoch} (deadline epoch ${end_epoch}, pid=$(cat "$pid_file"), log=${log_file})."
}

check_hardware_and_driver() {
  local selected_ort="$ORT_VERSION"
  if [ "$DRY_RUN" -eq 1 ]; then
    if [ "$selected_ort" = "auto" ]; then
      selected_ort="1.26.0 (or 1.31.1 if driver >= 580)"
    fi
    log "[dry-run] Would run nvidia-smi driver/GPU/VRAM check, nproc, free -g, df -h; selected onnxruntime-gpu=${selected_ort}"
    RESOLVED_ORT="$ORT_VERSION"
    [ "$RESOLVED_ORT" = "auto" ] && RESOLVED_ORT="1.26.0"
    return 0
  fi

  command -v nvidia-smi >/dev/null 2>&1 || die "nvidia-smi not found; not a CUDA host."
  local smi_line gpu_name vram_mib driver_ver driver_major
  smi_line="$(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits | head -n 1)"
  IFS=',' read -r gpu_name vram_mib driver_ver <<< "$smi_line"
  gpu_name="$(echo "$gpu_name" | xargs)"
  vram_mib="$(echo "$vram_mib" | xargs)"
  driver_ver="$(echo "$driver_ver" | xargs)"
  driver_major="${driver_ver%%.*}"

  log "GPU: ${gpu_name} | VRAM: ${vram_mib} MiB | Driver: ${driver_ver} | vCPU: $(nproc) | RAM(GB): $(free -g | awk '/^Mem:/{print $2}')"

  if [[ "$gpu_name" == *"T4"* ]]; then
    stop_pod "T4 GPU rejected (no TF32; 144-240h projected)"
    die "NVIDIA T4 detected (${gpu_name}). T4 lacks TF32 and takes 144-240h on fp32; aborting."
  fi

  if [ "$driver_major" -lt 525 ]; then
    stop_pod "NVIDIA driver ${driver_ver} < 525"
    die "Host NVIDIA driver ${driver_ver} is below 525 (required for CUDA 12.8 onnxruntime-gpu==1.26.0)."
  fi

  if [ "$ORT_VERSION" = "auto" ]; then
    if [ "$driver_major" -ge 580 ]; then
      RESOLVED_ORT="1.31.1"
    else
      RESOLVED_ORT="1.26.0"
    fi
  elif [ "$ORT_VERSION" = "1.31.1" ]; then
    if [ "$driver_major" -lt 580 ]; then
      die "Requested --ort-version 1.31.1 requires host driver >= 580 (found ${driver_ver}). Use --ort-version 1.26.0."
    fi
    RESOLVED_ORT="1.31.1"
  else
    RESOLVED_ORT="1.26.0"
  fi

  if [ "${vram_mib%%.*}" -lt 15000 ]; then
    die "GPU VRAM ${vram_mib} MiB is below 16 GB minimum."
  fi
  local cpus ram_gb free_gb ws_root
  cpus="$(nproc)"
  ram_gb="$(free -g | awk '/^Mem:/{print $2}')"
  ws_root="$(dirname "$VECTORS_DIR")"
  mkdir -p "$ws_root"
  free_gb="$(df -BG --output=avail "$ws_root" | tail -n 1 | tr -dc '0-9')"
  if [ "$cpus" -lt 4 ] || [ "$ram_gb" -lt 14 ]; then
    log "WARNING: Host has ${cpus} vCPU / ${ram_gb} GB RAM (Option B recommends >=4-6 vCPU, >=16 GB RAM)."
  fi
  if [ -n "$free_gb" ] && [ "$free_gb" -lt 75 ]; then
    die "Free space on ${ws_root} is ${free_gb} GB (< 75 GB minimum for Option B)."
  fi
  log "Selected onnxruntime-gpu[cuda,cudnn]==${RESOLVED_ORT} (driver ${driver_ver})."
}

setup_engine() {
  if [ "$SKIP_SETUP" -eq 1 ]; then
    log "Skipping setup (--skip-setup)."
    return 0
  fi

  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would setup venv (${VENV_DIR}), uninstall CPU onnxruntime, install onnxruntime-gpu[cuda,cudnn]==${RESOLVED_ORT}, maturin develop --release --features cuda, and verify CUDA backend"
    run_cmd uv venv --python 3.12 "$VENV_DIR"
    run_cmd uv pip install --python "${VENV_DIR}/bin/python" maturin ranx
    run_cmd uv pip uninstall --python "${VENV_DIR}/bin/python" onnxruntime
    run_cmd uv pip install --python "${VENV_DIR}/bin/python" "onnxruntime-gpu[cuda,cudnn]==${RESOLVED_ORT}"
    run_cmd maturin develop --release --features cuda
    return 0
  fi

  [ -d "$REPO_DIR" ] || die "Repo directory not found: ${REPO_DIR}"
  command -v uv >/dev/null 2>&1 || die "uv not found in PATH."
  command -v protoc >/dev/null 2>&1 || die "protoc not found in PATH."

  cd "$REPO_DIR"
  if [ ! -x "${VENV_DIR}/bin/python" ]; then
    uv venv --python 3.12 "$VENV_DIR"
  fi
  # shellcheck disable=SC1090,SC1091
  source "${VENV_DIR}/bin/activate"

  uv pip install maturin ranx
  # Never mix CPU onnxruntime with onnxruntime-gpu in the same venv.
  uv pip uninstall onnxruntime >/dev/null 2>&1 || true
  uv pip install "onnxruntime-gpu[cuda,cudnn]==${RESOLVED_ORT}"
  maturin develop --release --features cuda
  uv pip uninstall onnxruntime >/dev/null 2>&1 || true

  python -c 'from engineering_corpus import _onnxruntime as o; p = o.library(); ok = o.has_cuda_provider(p.parent); print(f"ort_lib={p} has_cuda={ok}"); assert ok, "CUDA execution provider missing"'
  local backend
  backend="$(ENGINEERING_CORPUS_EMBED_DEVICE=cuda python -c 'from engineering_corpus._core import Engine; print(Engine("/tmp/ec-cuda-probe").embedder_backend())')"
  log "Verified embedder backend: ${backend}"
  [ "$backend" = "cuda" ] || die "Expected embedder_backend() == 'cuda', got '${backend}'"
}

run_gate1_parity() {
  if [ "$SKIP_PARITY" -eq 1 ]; then
    log "Skipping Gate 1 parity (--skip-parity)."
    return 0
  fi
  log "Gate 1: Running CPU-vs-CUDA parity & eval gate (tf32=${TF32}, min-cosine=0.999)..."
  if [ "$DRY_RUN" -eq 1 ]; then
    run_cmd python -m engineering_corpus.bench.gpu_parity \
      --config eval/ci.toml \
      --queries eval/ci_queries.toml \
      --baseline eval/ci_baseline.json \
      --candidate-device cuda \
      --tf32 "$TF32" \
      --min-cosine 0.999 \
      --out "$PARITY_OUT"
    return 0
  fi

  cd "$REPO_DIR"
  # shellcheck disable=SC1090,SC1091
  source "${VENV_DIR}/bin/activate"
  if ! python -m engineering_corpus.bench.gpu_parity \
    --config eval/ci.toml \
    --queries eval/ci_queries.toml \
    --baseline eval/ci_baseline.json \
    --candidate-device cuda \
    --tf32 "$TF32" \
    --min-cosine 0.999 \
    --out "$PARITY_OUT"; then
    log "GATE 1 FAILED (tf32=${TF32}). Report: ${PARITY_OUT}"
    if [ "$TF32" = "1" ]; then
      log "Tip: retry with --skip-setup --tf32 0 (RTX 4090 keeps 82.6 TFLOPS; abort on A100 if TF32=0 is needed)."
    fi
    exit 1
  fi
  log "Gate 1 PASSED. Report written to ${PARITY_OUT}."
}

unpack_shards() {
  if [ "$SKIP_UNPACK" -eq 1 ]; then
    log "Skipping unpack (--skip-unpack)."
    return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would verify ${SHARDS_ARCHIVE}.sha256 (if present) and unpack ${SHARDS_ARCHIVE} -> ${SHARDS_DIR}"
    return 0
  fi

  if [ -f "${SHARDS_DIR}/manifest.json" ]; then
    log "Shards already unpacked at ${SHARDS_DIR} (manifest.json present); skipping unpack."
    return 0
  fi

  [ -f "$SHARDS_ARCHIVE" ] || die "Shards archive not found: ${SHARDS_ARCHIVE}. Push from hosting node first."
  if [ -f "${SHARDS_ARCHIVE}.sha256" ]; then
    log "Verifying ${SHARDS_ARCHIVE}.sha256..."
    (cd "$(dirname "$SHARDS_ARCHIVE")" && sha256sum -c "$(basename "$SHARDS_ARCHIVE").sha256")
  fi

  local parent_dir
  parent_dir="$(dirname "$SHARDS_DIR")"
  mkdir -p "$parent_dir"
  log "Unpacking ${SHARDS_ARCHIVE} into ${parent_dir}..."
  zstd -dc "$SHARDS_ARCHIVE" | tar -C "$parent_dir" -xf -
  [ -f "${SHARDS_DIR}/manifest.json" ] || die "Expected ${SHARDS_DIR}/manifest.json after unpacking ${SHARDS_ARCHIVE}."
}

run_gate2_and_embed() {
  log "Gate 2 (smoke=${SMOKE_CHUNKS}, max-hours=${MAX_HOURS}) + full embed-shards..."
  if [ "$DRY_RUN" -eq 1 ]; then
    run_cmd env \
      ENGINEERING_CORPUS_EMBED_DEVICE=cuda \
      "ENGINEERING_CORPUS_EMBED_TF32=${TF32}" \
      "ENGINEERING_CORPUS_EMBED_BATCH_TOKENS=${BATCH_TOKENS}" \
      "ENGINEERING_CORPUS_EMBED_MAX_BATCH_ROWS=${MAX_BATCH_ROWS}" \
      corpus embed-shards "$SHARDS_DIR" \
        --out "$VECTORS_DIR" \
        --data-dir "$DATA_DIR" \
        --smoke-chunks "$SMOKE_CHUNKS" \
        --max-hours "$MAX_HOURS"
    return 0
  fi

  cd "$REPO_DIR"
  # shellcheck disable=SC1090,SC1091
  source "${VENV_DIR}/bin/activate"
  mkdir -p "$VECTORS_DIR" "$DATA_DIR"

  local rc=0
  ENGINEERING_CORPUS_EMBED_DEVICE=cuda \
  ENGINEERING_CORPUS_EMBED_TF32="$TF32" \
  ENGINEERING_CORPUS_EMBED_BATCH_TOKENS="$BATCH_TOKENS" \
  ENGINEERING_CORPUS_EMBED_MAX_BATCH_ROWS="$MAX_BATCH_ROWS" \
  corpus embed-shards "$SHARDS_DIR" \
    --out "$VECTORS_DIR" \
    --data-dir "$DATA_DIR" \
    --smoke-chunks "$SMOKE_CHUNKS" \
    --max-hours "$MAX_HOURS" || rc=$?

  if [ "$rc" -eq 2 ]; then
    log "GATE 2 ABORT (exit code 2): projected hours exceed --max-hours ${MAX_HOURS}!"
    log "Action: stopping pod immediately to protect the \$15 prepaid cap. Report measured chunks/s."
    stop_pod "Gate 2 speed gate failed (exit 2)"
    exit 2
  elif [ "$rc" -ne 0 ]; then
    log "embed-shards failed with exit code ${rc}."
    exit "$rc"
  fi
}

finalize_checksums_and_ready() {
  log "Verifying manifest coverage and writing atomic SHA256SUMS + .READY..."
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would verify manifest.json shard list against ${VECTORS_DIR}/shard-*.ecvec"
    log "[dry-run] Would write ${VECTORS_DIR}/SHA256SUMS and ${VECTORS_DIR}/.READY"
    return 0
  fi

  python3 - "$VECTORS_DIR" <<'PY'
import json, sys
from pathlib import Path

vdir = Path(sys.argv[1])
manifest_path = vdir / "manifest.json"
assert manifest_path.is_file(), f"missing {manifest_path}"
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
expected = [Path(s).with_suffix(".ecvec").name for s in manifest.get("shards", [])]
missing = [name for name in expected if not (vdir / name).is_file()]
assert expected, "manifest.json has empty shards list"
assert not missing, f"missing .ecvec shard(s): {missing[:5]}"
print(f"Verified {len(expected)} .ecvec shard(s) match manifest.json.")
PY

  (
    cd "$VECTORS_DIR"
    rm -f SHA256SUMS.tmp
    sha256sum manifest.json shard-*.ecvec > SHA256SUMS.tmp
    mv SHA256SUMS.tmp SHA256SUMS
  )
  date -u +%Y-%m-%dT%H:%M:%SZ > "${VECTORS_DIR}/.READY"
  log "Ready for node pull: ${VECTORS_DIR}/SHA256SUMS and ${VECTORS_DIR}/.READY written."
}

wait_for_pull_then_stop() {
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would wait up to ${GRACE_MINUTES} min for ${VECTORS_DIR}/.PULLED, then call runpodctl pod stop"
    stop_pod "dry-run completion"
    return 0
  fi

  if [ "$GRACE_MINUTES" -gt 0 ]; then
    local deadline now
    deadline=$(( $(date +%s) + GRACE_MINUTES * 60 ))
    log "Waiting up to ${GRACE_MINUTES} minute(s) for Contabo pull (${VECTORS_DIR}/.PULLED)..."
    while [ ! -f "${VECTORS_DIR}/.PULLED" ]; do
      now="$(date +%s)"
      if [ "$now" -ge "$deadline" ]; then
        log "Grace window (${GRACE_MINUTES} min) expired without .PULLED; stopping pod to protect budget."
        break
      fi
      sleep 10
    done
    if [ -f "${VECTORS_DIR}/.PULLED" ]; then
      log "Pull completion marker ${VECTORS_DIR}/.PULLED detected."
    fi
  fi

  stop_pod "embedding complete"
}

main() {
  log "Starting Option B GPU run (max_hours=${MAX_HOURS}, watchdog=${WATCHDOG_HOURS}h, ort=${ORT_VERSION}, tf32=${TF32}, grace=${GRACE_MINUTES}m, dry_run=${DRY_RUN})."
  arm_watchdog
  check_hardware_and_driver
  setup_engine
  run_gate1_parity
  unpack_shards
  run_gate2_and_embed
  finalize_checksums_and_ready
  wait_for_pull_then_stop
  log "Done."
}

main

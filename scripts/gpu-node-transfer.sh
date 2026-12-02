#!/usr/bin/env bash
# Hosting-node (Contabo) bidirectional transfer helper for Option B GPU indexing
#.
#
# Architecture & security boundary:
#   - No Backblaze B2 staging bucket or extra account is used.
#   - The hosting node initiates transfers in BOTH directions over RunPod's public SSH port
#     (push shards -> pod, pull vectors <- pod) using rsync or scp.
#   - Only the node's SSH PUBLIC key is placed on the pod; no private key, token, or
#     node-facing credential ever resides on the pod (no SSH agent forwarding).

set -euo pipefail

SUBCMD=""
HOST=""
PORT=""
SSH_USER="root"
IDENTITY=""
METHOD="rsync"
ARCHIVE="/data/gpu-run/shards.tar.zst"
REMOTE_DIR=""
OUT_DIR="/data/gpu-run/vectors"
JOBS="1"
WAIT_READY=0
POLL_SECONDS="60"
SIGNAL_PULLED=1
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: gpu-node-transfer.sh <push|pull|status> --host <POD_HOST> --port <POD_PORT> [OPTIONS]

Run from the hosting node (Contabo) only. Initiates all transfers over RunPod's
public SSH port without storing any node credentials on the GPU pod.

Subcommands:
  push    Compute SHA-256 of shards.tar.zst, copy to pod /workspace, and verify remotely.
  pull    Copy shard-NNNN.ecvec + manifest.json + SHA256SUMS from pod (no compression),
          verify SHA-256 and manifest coverage locally, then write .PULLED on the pod so
          gpu-pod-run.sh triggers `runpodctl pod stop`.
  status  Inspect shard progress, .READY/.PULLED markers, and watchdog.log on the pod.

Required options:
  --host HOST          RunPod public SSH hostname or IP (never committed to repo)
  --port PORT          RunPod public SSH port

Common options:
  --user USER          SSH username on pod (default: root)
  --identity PATH      SSH private key path on the hosting node (optional)
  --method rsync|scp   Transfer tool (default: rsync)
  --remote-dir PATH    Remote directory on pod
                       (default: /workspace for push, /workspace/vectors for pull/status)
  --dry-run            Print planned commands without connecting or writing files
  -h, --help           Show this help message

Push options:
  --archive PATH       Local archive path (default: /data/gpu-run/shards.tar.zst)

Pull options:
  --out-dir PATH       Local output directory (default: /data/gpu-run/vectors)
  --jobs N             Parallel file transfers for .ecvec shards (default: 1; e.g. 4)
  --wait               Poll pod until <remote-dir>/.READY exists before pulling
  --poll-seconds N     Poll interval for --wait in seconds (default: 60)
  --no-signal-pulled   Do not write <remote-dir>/.PULLED after local SHA-256 verification
EOF
}

log() {
  printf '[gpu-node-transfer %s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

die() {
  log "ERROR: $*" >&2
  exit 1
}

require_uint() {
  case "$2" in
    ''|*[!0-9]*) die "$1 must be a non-negative integer (got: '$2')" ;;
  esac
}

if [ "$#" -lt 1 ]; then
  usage
  exit 1
fi

case "$1" in
  -h|--help) usage; exit 0 ;;
  push|pull|status) SUBCMD="$1"; shift ;;
  *) die "Unknown subcommand: $1 (expected push, pull, or status)" ;;
esac

while [ "$#" -gt 0 ]; do
  case "$1" in
    --host)             HOST="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --port)             PORT="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --user)             SSH_USER="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --identity)         IDENTITY="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --method)           METHOD="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --archive)          ARCHIVE="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --remote-dir)       REMOTE_DIR="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --out-dir)          OUT_DIR="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --jobs)             JOBS="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --wait)             WAIT_READY=1; shift ;;
    --poll-seconds)     POLL_SECONDS="${2:-}"; shift 2 || die "$1 requires a value" ;;
    --no-signal-pulled) SIGNAL_PULLED=0; shift ;;
    --dry-run)          DRY_RUN=1; shift ;;
    -h|--help)          usage; exit 0 ;;
    *)                  die "Unknown argument: $1 (use --help)" ;;
  esac
done

[ -n "$HOST" ] || die "--host is required"
[ -n "$PORT" ] || die "--port is required"
require_uint "--port" "$PORT"
require_uint "--jobs" "$JOBS"
require_uint "--poll-seconds" "$POLL_SECONDS"
[ "$JOBS" -ge 1 ] || die "--jobs must be >= 1"
[ "$POLL_SECONDS" -ge 1 ] || die "--poll-seconds must be >= 1"

case "$METHOD" in
  rsync|scp) ;;
  *) die "--method must be rsync or scp (got: '$METHOD')" ;;
esac

if [ -z "$REMOTE_DIR" ]; then
  if [ "$SUBCMD" = "push" ]; then
    REMOTE_DIR="/workspace"
  else
    REMOTE_DIR="/workspace/vectors"
  fi
fi

# Build SSH options cleanly: never forward agent (-a), fail fast on auth prompts (BatchMode=yes).
SSH_OPTS=(
  -p "$PORT"
  -o BatchMode=yes
  -o ForwardAgent=no
  -o StrictHostKeyChecking=accept-new
  -o ServerAliveInterval=30
  -o ServerAliveCountMax=6
)
SCP_OPTS=(
  -P "$PORT"
  -o BatchMode=yes
  -o ForwardAgent=no
  -o StrictHostKeyChecking=accept-new
  -o ServerAliveInterval=30
  -o ServerAliveCountMax=6
)
if [ -n "$IDENTITY" ]; then
  SSH_OPTS+=(-i "$IDENTITY")
  SCP_OPTS+=(-i "$IDENTITY")
fi

TARGET="${SSH_USER}@${HOST}"

# Build a quoted ssh command string for rsync -e.
build_rsync_rsh() {
  local out="ssh"
  local opt
  for opt in "${SSH_OPTS[@]}"; do
    printf -v out '%s %q' "$out" "$opt"
  done
  printf '%s' "$out"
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

do_push() {
  local archive_dir archive_base sha_file remote_q base_q rsh
  archive_dir="$(dirname "$ARCHIVE")"
  archive_base="$(basename "$ARCHIVE")"
  sha_file="${ARCHIVE}.sha256"

  if [ "$DRY_RUN" -eq 0 ]; then
    [ -f "$ARCHIVE" ] || die "Archive not found: ${ARCHIVE}"
    command -v "$METHOD" >/dev/null 2>&1 || die "${METHOD} not found in PATH"
    command -v ssh >/dev/null 2>&1 || die "ssh not found in PATH"
    log "Computing SHA-256 for ${ARCHIVE}..."
    (cd "$archive_dir" && sha256sum "$archive_base") > "${sha_file}.tmp"
    mv "${sha_file}.tmp" "$sha_file"
  else
    log "[dry-run] Would compute ${sha_file} for ${ARCHIVE}"
  fi

  printf -v remote_q '%q' "$REMOTE_DIR"
  printf -v base_q '%q' "${archive_base}.sha256"
  run_cmd ssh "${SSH_OPTS[@]}" "$TARGET" "mkdir -p ${remote_q}"

  if [ "$METHOD" = "rsync" ]; then
    rsh="$(build_rsync_rsh)"
    # Archive is already zstd-compressed; do not pass -z.
    run_cmd rsync -av --partial --progress -e "$rsh" \
      "$ARCHIVE" "$sha_file" "${TARGET}:${REMOTE_DIR}/"
  else
    run_cmd scp "${SCP_OPTS[@]}" "$ARCHIVE" "$sha_file" "${TARGET}:${REMOTE_DIR}/"
  fi

  log "Verifying SHA-256 on pod (${REMOTE_DIR}/${archive_base})..."
  run_cmd ssh "${SSH_OPTS[@]}" "$TARGET" "cd ${remote_q} && sha256sum -c ${base_q}"
  log "Push verified."
}

verify_local_vectors() {
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would verify ${OUT_DIR}/SHA256SUMS and manifest.json shard coverage"
    return 0
  fi

  [ -f "${OUT_DIR}/SHA256SUMS" ] || die "Missing ${OUT_DIR}/SHA256SUMS after pull"
  [ -f "${OUT_DIR}/manifest.json" ] || die "Missing ${OUT_DIR}/manifest.json after pull"

  python3 - "$OUT_DIR" <<'PY'
import json
import re
import sys
from pathlib import Path

out_dir = Path(sys.argv[1])
manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
expected = [Path(s).with_suffix(".ecvec").name for s in manifest.get("shards", [])]
if not expected or len(set(expected)) != len(expected):
    raise SystemExit("manifest.json must list nonempty, distinct shards")
required = {"manifest.json", *expected}
checksummed = set()
for line in (out_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
    match = re.fullmatch(r"[0-9a-fA-F]{64} [ *](manifest\.json|shard-[0-9]+\.ecvec)", line)
    if match is None or match[1] in checksummed:
        raise SystemExit("SHA256SUMS contains a malformed or duplicate entry")
    checksummed.add(match[1])
if checksummed != required:
    raise SystemExit(
        f"SHA256SUMS does not match manifest.json: "
        f"missing={sorted(required - checksummed)[:5]}, extra={sorted(checksummed - required)[:5]}"
    )
PY
  log "Verifying SHA-256 checksums in ${OUT_DIR}..."
  (cd "$OUT_DIR" && sha256sum --strict -c SHA256SUMS)
}

do_pull() {
  local remote_q rsh
  printf -v remote_q '%q' "$REMOTE_DIR"

  if [ "$DRY_RUN" -eq 0 ]; then
    command -v "$METHOD" >/dev/null 2>&1 || die "${METHOD} not found in PATH"
    command -v ssh >/dev/null 2>&1 || die "ssh not found in PATH"
    mkdir -p "$OUT_DIR"
  else
    log "[dry-run] Would ensure local output directory ${OUT_DIR}"
  fi

  if [ "$WAIT_READY" -eq 1 ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
      log "[dry-run] Would poll ${TARGET}:${REMOTE_DIR}/.READY every ${POLL_SECONDS}s"
    else
      log "Waiting for ${TARGET}:${REMOTE_DIR}/.READY (poll=${POLL_SECONDS}s)..."
      while ! ssh "${SSH_OPTS[@]}" "$TARGET" "test -f ${remote_q}/.READY"; do
        sleep "$POLL_SECONDS"
      done
      log "Pod marked .READY; starting vector pull."
    fi
  fi

  # Raw f32 .ecvec files do not compress meaningfully: never pass -z to rsync.
  if [ "$METHOD" = "rsync" ]; then
    rsh="$(build_rsync_rsh)"
    if [ "$JOBS" -eq 1 ]; then
      run_cmd rsync -av --partial --progress \
        --include='manifest.json' \
        --include='SHA256SUMS' \
        --include='shard-*.ecvec' \
        --exclude='*' \
        -e "$rsh" \
        "${TARGET}:${REMOTE_DIR}/" "${OUT_DIR}/"
    else
      log "Pulling metadata first, then ${JOBS} parallel shard transfers..."
      run_cmd rsync -av --partial \
        --include='manifest.json' \
        --include='SHA256SUMS' \
        --exclude='*' \
        -e "$rsh" \
        "${TARGET}:${REMOTE_DIR}/" "${OUT_DIR}/"
      if [ "$DRY_RUN" -eq 1 ]; then
        log "[dry-run] Would pull shard-*.ecvec listed in ${OUT_DIR}/SHA256SUMS with xargs -P ${JOBS} rsync -av --partial"
      else
        awk '{print $2}' "${OUT_DIR}/SHA256SUMS" | grep -E '^shard-[0-9]+\.ecvec$' \
          | xargs -r -P "$JOBS" -I {} \
            rsync -av --partial -e "$rsh" "${TARGET}:${REMOTE_DIR}/{}" "${OUT_DIR}/"
      fi
    fi
  else
    run_cmd scp "${SCP_OPTS[@]}" "${TARGET}:${REMOTE_DIR}/manifest.json" "${TARGET}:${REMOTE_DIR}/SHA256SUMS" "${OUT_DIR}/"
    if [ "$JOBS" -eq 1 ]; then
      run_cmd scp "${SCP_OPTS[@]}" "${TARGET}:${REMOTE_DIR}/shard-*.ecvec" "${OUT_DIR}/"
    elif [ "$DRY_RUN" -eq 1 ]; then
      log "[dry-run] Would pull shard-*.ecvec listed in ${OUT_DIR}/SHA256SUMS with xargs -P ${JOBS} scp"
    else
      awk '{print $2}' "${OUT_DIR}/SHA256SUMS" | grep -E '^shard-[0-9]+\.ecvec$' \
        | xargs -r -P "$JOBS" -I {} \
          scp "${SCP_OPTS[@]}" "${TARGET}:${REMOTE_DIR}/{}" "${OUT_DIR}/"
    fi
  fi

  verify_local_vectors

  if [ "$SIGNAL_PULLED" -eq 1 ]; then
    log "Signaling verified pull completion (${REMOTE_DIR}/.PULLED) so pod stops automatically..."
    run_cmd ssh "${SSH_OPTS[@]}" "$TARGET" "date -u +%Y-%m-%dT%H:%M:%SZ > ${remote_q}/.PULLED"
    log "Done. Once pod shows Stopped in RunPod, terminate/delete it so volume disk billing stops."
  else
    log "Pull verified (--no-signal-pulled set; stop and terminate the pod manually)."
  fi
}

do_status() {
  local remote_q ws_q
  printf -v remote_q '%q' "$REMOTE_DIR"
  printf -v ws_q '%q' "$(dirname "$REMOTE_DIR")"
  run_cmd ssh "${SSH_OPTS[@]}" "$TARGET" \
    "echo '=== shards ==='; ls -1 ${remote_q}/shard-*.ecvec 2>/dev/null | wc -l; \
     echo '=== markers ==='; ls -la ${remote_q}/.READY ${remote_q}/.PULLED ${remote_q}/SHA256SUMS 2>/dev/null || true; \
     echo '=== watchdog ==='; tail -n 5 ${ws_q}/watchdog.log 2>/dev/null || true"
}

case "$SUBCMD" in
  push)   do_push ;;
  pull)   do_pull ;;
  status) do_status ;;
esac

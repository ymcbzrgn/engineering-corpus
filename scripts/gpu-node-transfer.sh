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
MIRROR_DIR=""
JOBS="1"
WAIT_READY=0
POLL_SECONDS="60"
SIGNAL_PULLED=1
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: gpu-node-transfer.sh <push|pull|sync|status> --host <POD_HOST> --port <POD_PORT> [OPTIONS]

Run from the hosting node (Contabo) only. Initiates all transfers over RunPod's
public SSH port without storing any node credentials on the GPU pod.

Subcommands:
  push    Compute SHA-256 of shards.tar.zst, copy to pod /workspace, and verify remotely.
  pull    Copy shard-NNNN.ecvec + manifest.json + SHA256SUMS from pod (no compression),
          verify SHA-256 and manifest coverage locally, then write .PULLED on the pod so
          gpu-pod-run.sh triggers `runpodctl pod stop`.
  sync    Copy and verify finished shards while the pod runs, with a second local copy.
          After .READY, check both copies against the complete manifest before signaling.
  status  Inspect shard progress, .READY/.PULLED markers, and watchdog.log on the pod.

Required options:
  --host HOST          RunPod public SSH hostname or IP (never committed to repo)
  --port PORT          RunPod public SSH port

Common options:
  --user USER          SSH username on pod (default: root)
  --identity PATH      SSH private key path on the hosting node (optional)
  --method rsync|scp   Transfer tool (default: rsync)
  --remote-dir PATH    Remote directory on pod
                       (default: /workspace for push, /workspace/vectors for pull/sync/status)
  --dry-run            Print planned commands without connecting or writing files
  -h, --help           Show this help message

Push options:
  --archive PATH       Local archive path (default: /data/gpu-run/shards.tar.zst)

Pull and sync options:
  --out-dir PATH       Local output directory (default: /data/gpu-run/vectors)
  --jobs N             Parallel shard transfers for pull only (default: 1; e.g. 4)
  --wait               Poll pod until <remote-dir>/.READY exists before pulling
  --poll-seconds N     Poll interval for sync or --wait in seconds (default: 60)
  --no-signal-pulled   Do not write <remote-dir>/.PULLED after local SHA-256 verification

Sync options:
  --mirror-dir PATH    Required second local directory for verified shards
                      Reuse the same --out-dir when restarting the same run.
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
  push|pull|sync|status) SUBCMD="$1"; shift ;;
  *) die "Unknown subcommand: $1 (expected push, pull, sync, or status)" ;;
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
    --mirror-dir)       MIRROR_DIR="${2:-}"; shift 2 || die "$1 requires a value" ;;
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

if [ "$SUBCMD" = "sync" ]; then
  [ -n "$OUT_DIR" ] || die "--out-dir must not be empty"
  [ -n "$MIRROR_DIR" ] || die "--mirror-dir is required for sync"
fi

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
  local directory="${1:-$OUT_DIR}"
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would verify ${directory}/SHA256SUMS and manifest.json shard coverage"
    return 0
  fi

  [ -f "${directory}/SHA256SUMS" ] || die "Missing ${directory}/SHA256SUMS after pull"
  [ -f "${directory}/manifest.json" ] || die "Missing ${directory}/manifest.json after pull"

  python3 - "$directory" <<'PY'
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
  log "Verifying SHA-256 checksums in ${directory}..."
  (cd "$directory" && sha256sum --strict -c SHA256SUMS)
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
  signal_pulled "$remote_q"
}

signal_pulled() {
  local remote_q="$1"
  if [ "$SIGNAL_PULLED" -eq 1 ]; then
    log "Signaling verified pull completion (${REMOTE_DIR}/.PULLED) so pod stops automatically..."
    run_cmd ssh "${SSH_OPTS[@]}" "$TARGET" "date -u +%Y-%m-%dT%H:%M:%SZ > ${remote_q}/.PULLED"
    log "Done. Once pod shows Stopped in RunPod, terminate/delete it so volume disk billing stops."
  else
    log "Pull verified (--no-signal-pulled set; stop and terminate the pod manually)."
  fi
}

sync_fetch() {
  local name="$1" destination="$2"
  if [ "$METHOD" = "rsync" ]; then
    rsync -a -s -e "$(build_rsync_rsh)" "${TARGET}:${REMOTE_DIR}/${name}" "$destination"
  else
    scp "${SCP_OPTS[@]}" "${TARGET}:${REMOTE_DIR}/${name}" "$destination"
  fi
}

matches_sha() {
  local path="$1" expected="$2" checksum
  [ -f "$path" ] && [ ! -L "$path" ] || return 1
  checksum=$(sha256sum < "$path") || return 1
  [ "${checksum%% *}" = "$expected" ]
}

sync_shard() {
  local name="$1" remote_q="$2" primary_tmp="$3" mirror_tmp="$4"
  local ledger="$OUT_DIR/SYNCED.sha256" primary="$OUT_DIR/$name" mirror="$MIRROR_DIR/$name"
  local checksum expected line
  checksum=$(ssh "${SSH_OPTS[@]}" "$TARGET" "cd $remote_q && sha256sum < $name") || return 1
  expected="${checksum%% *}"
  [[ $expected =~ ^[0-9a-f]{64}$ ]] || return 1

  if ! matches_sha "$primary" "$expected"; then
    if matches_sha "$mirror" "$expected"; then
      cp -- "$mirror" "$primary_tmp" || return 1
    else
      sync_fetch "$name" "$primary_tmp" || return 1
    fi
    matches_sha "$primary_tmp" "$expected" || return 1
    mv -T -- "$primary_tmp" "$primary" || return 1
  fi
  if ! matches_sha "$mirror" "$expected"; then
    cp -- "$primary" "$mirror_tmp" || return 1
    matches_sha "$mirror_tmp" "$expected" || return 1
    mv -T -- "$mirror_tmp" "$mirror" || return 1
  fi

  # Publish the ledger atomically, including after recovery of a partially copied shard.
  printf -v line '%s  %s' "$expected" "$name"
  if [ -f "$ledger" ] && grep -Fxq -- "$line" "$ledger"; then
    return 0
  fi
  if [ -f "$ledger" ]; then
    awk -v name="$name" '$2 != name' "$ledger" > "$primary_tmp" || return 1
  else
    : > "$primary_tmp" || return 1
  fi
  printf '%s\n' "$line" >> "$primary_tmp" || return 1
  mv -T -- "$primary_tmp" "$ledger" || return 1
  log "Synced and mirrored $name"
}

do_sync() (
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] Would open one SSH master and poll $REMOTE_DIR every ${POLL_SECONDS}s"
    log "[dry-run] Would verify and publish each shard in $OUT_DIR and $MIRROR_DIR, then record SYNCED.sha256"
    log "[dry-run] Would verify both copies against the final manifest and checksums before signaling"
    return 0
  fi

  command -v "$METHOD" >/dev/null 2>&1 || die "$METHOD not found in PATH"
  command -v ssh >/dev/null 2>&1 || die "ssh not found in PATH"
  command -v flock >/dev/null 2>&1 || die "flock not found in PATH"
  mkdir -p -- "$OUT_DIR" "$MIRROR_DIR"
  OUT_DIR=$(cd -- "$OUT_DIR" && pwd -P)
  MIRROR_DIR=$(cd -- "$MIRROR_DIR" && pwd -P)
  [ ! "$OUT_DIR" -ef "$MIRROR_DIR" ] || die "--mirror-dir must be a different directory from --out-dir"
  exec {out_lock}>"$OUT_DIR/.sync.lock"
  exec {mirror_lock}>"$MIRROR_DIR/.sync.lock"
  flock -n "$out_lock" && flock -n "$mirror_lock" || die "Another sync is using the output or mirror directory"

  control_dir=
  primary_work=
  mirror_work=
  socket=
  sync_cleanup() {
    if [ -n "$socket" ]; then
      ssh "${SSH_OPTS[@]}" -S "$socket" -O exit "$TARGET" >/dev/null 2>&1 || true
    fi
    for work in "$control_dir" "$primary_work" "$mirror_work"; do
      if [ -n "$work" ]; then
        rm -rf -- "$work"
      fi
    done
  }
  trap sync_cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  control_dir=$(mktemp -d "${TMPDIR:-/tmp}/ec-sync.XXXXXXXX")
  primary_work=$(mktemp -d "$OUT_DIR/.sync.XXXXXXXX")
  mirror_work=$(mktemp -d "$MIRROR_DIR/.sync.XXXXXXXX")
  socket="$control_dir/ssh"

  # Fast restarts of the same run also keep at least a minute between master attempts.
  last_attempt="$OUT_DIR/.sync-last-ssh"
  if [ -f "$last_attempt" ]; then
    last=$(< "$last_attempt")
    [[ $last =~ ^[0-9]{1,12}$ ]] || die "Invalid SSH attempt timestamp: $last_attempt"
    wait_seconds=$((61 + 10#$last - $(date +%s)))
    if [ "$wait_seconds" -gt 0 ]; then
      sleep "$wait_seconds"
    fi
  fi
  date +%s > "$primary_work/last-ssh"
  mv -T -- "$primary_work/last-ssh" "$last_attempt"
  ssh "${SSH_OPTS[@]}" -o ControlPersist=no -S "$socket" -M -N -f "$TARGET" \
    {out_lock}>&- {mirror_lock}>&- || die "Could not open the pod SSH master"
  # A lost socket must fail instead of letting ssh, rsync or scp reconnect independently.
  SSH_OPTS+=(-o "ControlPath=$socket" -o ControlMaster=no -o ProxyCommand=false)
  SCP_OPTS+=(-o "ControlPath=$socket" -o ControlMaster=no -o ProxyCommand=false)

  printf -v remote_q '%q' "$REMOTE_DIR"
  inventory_cmd="if ! cd $remote_q 2>/dev/null; then echo WAIT; exit 0; fi
    if [ -f .READY ]; then echo READY; else echo WAIT; fi
    for file in shard-*.ecvec; do
      if [ -f \"\$file\" ]; then printf '%s\\n' \"\$file\"; fi
    done"
  declare -A synced=()
  while true; do
    inventory=$(ssh "${SSH_OPTS[@]}" "$TARGET" "$inventory_cmd") ||
      die "Pod SSH session lost; restart sync with the same output directory"
    mapfile -t entries <<< "$inventory"
    ready="${entries[0]}"
    [[ $ready = WAIT || $ready = READY ]] || die "Unexpected pod inventory"
    retry=0
    for name in "${entries[@]:1}"; do
      [[ $name =~ ^shard-[0-9]+\.ecvec$ ]] || continue
      [ -z "${synced[$name]:-}" ] || continue
      if sync_shard "$name" "$remote_q" "$primary_work/shard" "$mirror_work/shard"; then
        synced[$name]=1
      else
        log "Could not verify both copies of $name; retrying on next poll" >&2
        rm -f -- "$primary_work/shard" "$mirror_work/shard"
        retry=1
      fi
    done
    if [ "$ready" = READY ] && [ "$retry" -eq 0 ]; then
      break
    fi
    sleep "$POLL_SECONDS"
  done

  for name in manifest.json SHA256SUMS; do
    sync_fetch "$name" "$primary_work/$name"
    cp -- "$primary_work/$name" "$mirror_work/$name"
    mv -T -- "$primary_work/$name" "$OUT_DIR/$name"
    mv -T -- "$mirror_work/$name" "$MIRROR_DIR/$name"
  done
  verify_local_vectors "$OUT_DIR"
  verify_local_vectors "$MIRROR_DIR"
  signal_pulled "$remote_q"
)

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
  sync)   do_sync ;;
  status) do_status ;;
esac

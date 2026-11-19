#!/bin/bash
# Embeds the shared bake-off chunks with each named arm in turn, every arm in its own process under the memory guard.
# Usage: bakeoff/run_arms.sh ARM... (from the engine repo root; models download into data/bakeoff-models).
# An arm with `env = "legacy"` in arms.toml runs in bakeoff/legacy's environment.
# CHUNKS and VECTORS point a run at another chunk set (a chunker arm); TAG keeps its logs apart.
set -u
here=$(cd "$(dirname "$0")" && pwd)
root=$(dirname "$here")
chunks=${CHUNKS:-$root/data/bakeoff/export/chunks.jsonl}
vectors=${VECTORS:-$root/data/bakeoff/vectors}
tag=${TAG:+-$TAG}
export HF_HOME="$root/data/bakeoff-models"
# PyTorch's own cap on Metal memory; the low ratio must sit below the high one.
export PYTORCH_MPS_HIGH_WATERMARK_RATIO=0.5 PYTORCH_MPS_LOW_WATERMARK_RATIO=0.4
logs="$root/data/bakeoff/logs"
mkdir -p "$logs"
for arm in "$@"; do
  env=$("$here/.venv/bin/python" -I -c 'import sys, tomllib
arms = tomllib.load(open(sys.argv[1], "rb"))["embedders"]
print(next((a.get("env", "") for a in arms if a["name"] == sys.argv[2]), ""))' "$here/arms.toml" "$arm")
  "$here/guard.sh" 9000 "$logs/$arm$tag" "$here/${env:+$env/}.venv/bin/python" -I "$here/embed.py" "$arm" \
    --chunks "$chunks" --out "$vectors"
  echo "== $arm$tag: $(tail -1 "$logs/$arm$tag.mem")"
  grep -E 'done|Error|error|Traceback' "$logs/$arm$tag.log" | tail -3
done

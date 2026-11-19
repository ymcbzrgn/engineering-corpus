#!/bin/bash
# Runs a command and kills it once its RSS or memory footprint passes a limit, after a stack sample and a
# vmmap summary. Usage: guard.sh <limit_mb> <out_prefix> <command> [args...]
# With GUARD_MIN_FREE_MB set, it also kills the command when free disk space under the working directory
# drops below that many MB (a store build can write several GB; the disk was nearly full on 2026-10-29).
# It exits with the command's own exit code (137 when the guard killed it), so `guard.sh ... && next` runs `next` only
# when the command succeeded; the last line of "$out.mem" holds the same code.
limit=$1
out=$2
shift 2
"$@" > "$out.log" 2>&1 &
pid=$!
start=$(date +%s)
peak=0
min_free=${GUARD_MIN_FREE_MB:-0}
: > "$out.mem"
while kill -0 "$pid" 2>/dev/null; do
  rss_kb=$(ps -o rss= -p "$pid" | tr -d ' ')
  rss=$(( ${rss_kb:-0} / 1024 ))
  fp=$(top -l 1 -pid "$pid" -stats mem 2>/dev/null | tail -1 | tr -d '+-')
  case "$fp" in
    *G) fmb=$(echo "${fp%G}*1024" | bc | cut -d. -f1) ;;
    *M) fmb=${fp%M} ;;
    *) fmb=0 ;;
  esac
  [ "${fmb:-0}" -gt "$peak" ] && peak=$fmb
  echo "$(( $(date +%s) - start ))s rss=${rss}MB footprint=${fmb}MB" >> "$out.mem"
  if [ "$rss" -gt "$limit" ] || [ "${fmb:-0}" -gt "$limit" ]; then
    sample "$pid" 2 -file "$out.sample" > /dev/null 2>&1
    vmmap -summary "$pid" > "$out.vmmap" 2>&1
    kill -9 "$pid"
    echo "GUARD: killed pid $pid at rss=${rss}MB footprint=${fmb}MB" >> "$out.mem"
    break
  fi
  if [ "$min_free" -gt 0 ]; then
    free_mb=$(df -Pm . | awk 'NR == 2 { print $4 }')
    if [ "${free_mb:-0}" -lt "$min_free" ]; then
      kill -9 "$pid"
      echo "GUARD: killed pid $pid at ${free_mb}MB free disk (floor ${min_free}MB)" >> "$out.mem"
      break
    fi
  fi
done
wait "$pid"
code=$?
echo "exit: $code (pid $pid, peak sampled footprint ${peak}MB)" >> "$out.mem"
exit "$code"

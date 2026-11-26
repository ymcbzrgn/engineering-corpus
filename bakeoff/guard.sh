#!/bin/bash
# Runs a command and kills it once its RSS or memory footprint passes a limit, after a stack sample and a
# vmmap summary. Usage: guard.sh <limit_mb> <out_prefix> <command> [args...]
# With GUARD_MIN_FREE_MB set, it also kills the command when free disk space under the working directory
# drops below that many MB (a store build can write several GB; the disk was nearly full on 2026-10-29).
# It exits with the command's own exit code (137 when the guard killed it), so `guard.sh ... && next` runs `next` only
# when the command succeeded; the last line of "$out.mem" holds the same code.
#
# The command is a tree, not a process: `cargo test` starts rustc and the linker, which are what fill a disk, and the
# benchmark runner starts `corpus serve`, which holds the model. A guard that watched or stopped only the command left
# the children writing (2026-11-26: the disk fell to 0.9 GiB after the guard stopped cargo alone). So:
# - the command runs in a process group of its own (started through perl, which calls `setpgid` and then `exec`s the
#   command, so the pid the guard watches is the command's own);
# - the memory limit is the RSS of the command and of all its descendants together, found by parent pid, because a
#   child that starts its own session (the MCP client does, for a stdio server) is in no group of the command's;
# - a limit, or a TERM, INT or HUP sent to the guard itself, sends TERM to the group and to every descendant, waits up
#   to GUARD_GRACE_SECONDS (default 3) for them to end, and sends KILL to what is left.
# A command that ends by itself is not followed: a child it leaves running on purpose stays. The footprint figure is
# still the command's own process (`top` reads one pid); the stack sample and the vmmap are of the biggest member.
limit=$1
out=$2
shift 2
grace=${GUARD_GRACE_SECONDS:-3}
case $grace in '' | *[!0-9]*) grace=3 ;; esac
if ! command -v perl > /dev/null; then
  echo "guard.sh needs perl to start the command in its own process group" >&2
  exit 2
fi
perl -e 'use POSIX (); POSIX::setpgid(0, 0); exec { $ARGV[0] } @ARGV or do { print STDERR "guard: cannot run $ARGV[0]: $!\n"; exit 127 }' -- "$@" > "$out.log" 2>&1 &
pid=$!
start=$(date +%s)
peak=0
killed=0
min_free=${GUARD_MIN_FREE_MB:-0}
: > "$out.mem"

# `rss_kb members biggest`: the RSS in KB of the command and all its descendants (by parent pid), how many processes
# that is, and the pid of the biggest.
tree_stats() {
  ps -axo pid=,ppid=,rss= | awk -v root="$pid" '
    { parent[$1] = $2; size[$1] = $3 }
    END {
      member[root] = 1
      do {
        changed = 0
        for (p in parent) if (!(p in member) && (parent[p] in member)) { member[p] = 1; changed = 1 }
      } while (changed)
      for (p in member) if (p in size) { sum += size[p]; count++; if (size[p] + 0 >= top + 0) { top = size[p]; biggest = p } }
      print sum + 0, count + 0, biggest + 0
    }'
}

# The pids of all descendants of the command (not the command itself).
tree_pids() {
  ps -axo pid=,ppid= | awk -v root="$pid" '
    { parent[$1] = $2 }
    END {
      member[root] = 1
      do {
        changed = 0
        for (p in parent) if (!(p in member) && (parent[p] in member)) { member[p] = 1; changed = 1 }
      } while (changed)
      for (p in member) if (p != root) print p
    }'
}

# True while a process of the command's group, or one of `members`, is alive (a zombie is not: it has ended).
any_alive() {
  ps -axo pid=,pgid=,stat= | awk -v g="$pid" -v list="$members" '
    BEGIN { n = split(list, a, " "); for (i = 1; i <= n; i++) want[a[i]] = 1 }
    ($2 == g || ($1 in want)) && $3 !~ /^Z/ { found = 1 }
    END { exit !found }'
}

# TERM to the group and to every descendant, then KILL after the grace to what is still alive. The descendants are listed
# before anything is signalled, because a child whose parent has died is no longer found by its parent pid. The plain
# pid is the fallback for the instant before the command has made its group.
kill_group() {
  members=$(tree_pids | tr '\n' ' ')
  echo "GUARD: signalled the process group $pid and ${members:-no other process} with TERM (KILL after ${grace} s to what is left)" >> "$out.mem"
  signal_all TERM
  waited=0
  while any_alive && [ "$waited" -lt $((grace * 10)) ]; do
    sleep 0.1
    waited=$((waited + 1))
  done
  if any_alive; then
    echo "GUARD: members of process group $pid were still alive after TERM; KILL after ${grace} s" >> "$out.mem"
    signal_all KILL
  fi
}

signal_all() {
  kill -"$1" -- "-$pid" 2> /dev/null || kill -"$1" "$pid" 2> /dev/null
  for member in $members; do
    kill -"$1" "$member" 2> /dev/null
  done
}

stop_on_signal() {
  echo "GUARD: stopped by SIG$1" >> "$out.mem"
  kill_group
  wait "$pid" 2> /dev/null
  echo "exit: $((128 + $2)) (pid $pid, peak sampled footprint ${peak}MB)" >> "$out.mem"
  exit $((128 + $2))
}
trap 'stop_on_signal INT 2' INT
trap 'stop_on_signal TERM 15' TERM
trap 'stop_on_signal HUP 1' HUP

# The command makes its group a moment after it starts; a first look before that would find no group to signal.
tries=0
until [ "$(ps -o pgid= -p "$pid" 2> /dev/null | tr -d ' ')" = "$pid" ] || ! kill -0 "$pid" 2> /dev/null || [ "$tries" -ge 100 ]; do
  sleep 0.05
  tries=$((tries + 1))
done

while kill -0 "$pid" 2> /dev/null; do
  read -r rss_kb procs biggest <<< "$(tree_stats)"
  rss=$(( ${rss_kb:-0} / 1024 ))
  fp=$(top -l 1 -pid "$pid" -stats mem 2> /dev/null | tail -1 | tr -d '+-')
  case "$fp" in
    *G) fmb=$(echo "${fp%G}*1024" | bc | cut -d. -f1) ;;
    *M) fmb=${fp%M} ;;
    *) fmb=0 ;;
  esac
  [ "${fmb:-0}" -gt "$peak" ] && peak=$fmb
  echo "$(( $(date +%s) - start ))s rss=${rss}MB footprint=${fmb}MB procs=${procs:-0}" >> "$out.mem"
  if [ "$rss" -gt "$limit" ] || [ "${fmb:-0}" -gt "$limit" ]; then
    sample "${biggest:-$pid}" 2 -file "$out.sample" > /dev/null 2>&1
    vmmap -summary "${biggest:-$pid}" > "$out.vmmap" 2>&1
    echo "GUARD: killed pid $pid at rss=${rss}MB footprint=${fmb}MB" >> "$out.mem"
    kill_group
    killed=1
    break
  fi
  if [ "$min_free" -gt 0 ]; then
    free_mb=$(df -Pm . | awk 'NR == 2 { print $4 }')
    if [ "${free_mb:-0}" -lt "$min_free" ]; then
      echo "GUARD: killed pid $pid at ${free_mb}MB free disk (floor ${min_free}MB)" >> "$out.mem"
      kill_group
      killed=1
      break
    fi
  fi
done
wait "$pid"
code=$?
# A guard kill is 137 whether the group ended on TERM or on KILL: the status callers and chains already read.
[ "$killed" = 1 ] && code=137
echo "exit: $code (pid $pid, peak sampled footprint ${peak}MB)" >> "$out.mem"
exit "$code"

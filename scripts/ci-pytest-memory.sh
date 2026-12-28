#!/usr/bin/env bash
# Run a command, report the runner's peak memory while it ran (#10648), and
# end it at a deadline (#11632).
#
# ci.yml's `Tests (Python x.y)` jobs run pytest through this. Five of them were
# lost to "The hosted runner lost communication with the server" between
# 2026-12-21 and 2026-12-23, and three more by 2026-12-28, one 76 minutes into
# a shard whose siblings finish in 25. GitHub names memory starvation as one
# possible cause and keeps no log of a lost job, so the figure that can test it
# is the peak on the jobs that finish.
#
# The figure is the whole runner's, not pytest's own: MemTotal - MemAvailable
# from /proc/meminfo, so it counts pytest, everything it starts and the runner
# agent, and leaves out page cache the kernel can drop. It is read once a
# second, so a shorter spike can be missed.
#
# Usage: ci-pytest-memory.sh COMMAND [ARG...]
#
# The report is one line after the command's own output, whether the command
# passed or failed. Exit status: the command's own; 124 when the deadline
# ended it; 2 when no command is given.
#
# CI_PYTEST_DEADLINE (seconds) bounds the command. One still running when it
# expires is killed while the runner is alive to report: the tests that were
# still running (KLT_TEST_RUNNING_DIR, exported here and written by
# tests/_running_tests.py), the memory, disk and load at that moment, and the
# thread tracebacks a SIGUSR1 asked the pytest processes for. What caused the
# stall stays unknown until such a report shows it. The deadline can report
# nothing if the runner itself dies or loses the network first.
#
# Every CI_MEMORY_EVERY seconds (default 300) the same figures are printed
# while the command runs, so the log carries them up to its last line. Whether
# GitHub keeps the log of a lost job is not established.
#
# Test overrides: CI_MEMORY_MEMINFO (file read instead of /proc/meminfo),
# CI_MEMORY_INTERVAL (seconds between readings), CI_MEMORY_EVERY and
# CI_MEMORY_DISK (the path df reports besides /; the workspace by default).
set -u

[ "$#" -gt 0 ] || {
  echo "usage: $0 COMMAND [ARG...]" >&2
  exit 2
}

meminfo="${CI_MEMORY_MEMINFO:-/proc/meminfo}"
interval="${CI_MEMORY_INTERVAL:-1}"
deadline="${CI_PYTEST_DEADLINE:-0}"
every="${CI_MEMORY_EVERY:-300}"
disk="${CI_MEMORY_DISK:-${GITHUB_WORKSPACE:-$PWD}}"
total=0 used=0 peak=0 swap_total=0 swap_used=0 swap_peak=0 measured=1

# pytest records its processes and their running tests here.
run_dir="$(mktemp -d)"
export KLT_TEST_RUNNING_DIR="$run_dir"
trap 'rm -rf "$run_dir"' EXIT

# Read the current figures (KiB) and raise the peaks. Fails when they are absent.
sample() {
  local key value available='' swap_free=0
  while read -r key value _; do
    case "$key" in
      MemTotal:) total="$value" ;;
      MemAvailable:) available="$value" ;;
      SwapTotal:) swap_total="$value" ;;
      SwapFree:) swap_free="$value" ;;
    esac
  done 2>/dev/null <"$meminfo"
  [ "$total" -gt 0 ] && [ -n "$available" ] || return 1
  used=$((total - available))
  swap_used=$((swap_total - swap_free))
  [ "$used" -le "$peak" ] || peak="$used"
  [ "$swap_used" -le "$swap_peak" ] || swap_peak="$swap_used"
}

if ! sample; then
  echo "::warning::Peak memory was not measured: ${meminfo} has no MemTotal and MemAvailable."
  measured=0
fi
before="$used"

peak_line() {
  if [ "$measured" = 1 ]; then
    echo "Peak memory: $((peak / 1024)) MiB of $((total / 1024)) MiB ($((peak * 100 / total))%), from $((before / 1024)) MiB before the command. Peak swap: $((swap_peak / 1024)) MiB of $((swap_total / 1024)) MiB."
  fi
}

# Every pytest process that was running a test as "<process> <nodeid> (since
# <time>)", "-" for each of the others, and a note when none has recorded
# itself (the command stalled before pytest started).
running_text() {
  local stem text=''
  for stem in "$run_dir"/*.pid; do
    [ -e "$stem" ] || break
    stem="${stem%.pid}"
    if [ -e "$stem.running" ]; then
      text+="; ${stem##*/} $(sed -n 2p "$stem.running") (since $(sed -n 1p "$stem.running"))"
    else
      text+="; ${stem##*/} -"
    fi
  done
  if [ -n "$text" ]; then echo "${text#; }"; else echo "no pytest process has recorded itself"; fi
}

figures_text() {
  [ "$measured" = 1 ] && sample
  if [ "$measured" = 1 ]; then
    echo -n "memory $((used / 1024)) of $((total / 1024)) MiB (peak $((peak / 1024)) MiB), swap $((swap_used / 1024)) of $((swap_total / 1024)) MiB"
  else
    echo -n "memory unmeasured"
  fi
  echo -n "; disk "
  df -Pm / "$disk" | awk 'NR > 1 && !seen[$1]++ { printf "%s%s %s/%s MiB used (%s)", sep, $6, $3, $2, $5; sep = ", " }'
  echo "; load $(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null || echo '? ? ?') of $(nproc 2>/dev/null || echo '?') CPUs"
}

# The pids whose parent is $1, from /proc: none off Linux.
children() {
  local path pid rest _state ppid
  for path in /proc/[0-9]*/stat; do
    pid="${path#/proc/}"
    { read -r rest < "$path"; } 2>/dev/null || continue
    read -r _state ppid _ <<< "${rest##*) }" || continue
    [ "$ppid" = "$1" ] && echo "${pid%/stat}"
  done
}

descendants() {
  local child
  for child in $(children "$1"); do
    descendants "$child"
    echo "$child"
  done
}

overrun() {
  local stem pids
  touch "$run_dir/deadline"
  for stem in "$run_dir"/*.pid; do
    [ -e "$stem" ] || break
    kill -USR1 "$(cat "$stem")" 2>/dev/null || :
  done
  sleep 3
  # The command's output may have left the line open (pytest's dots); an
  # annotation is read only at the start of a line.
  echo
  echo "::error::The command overran its deadline of ${deadline}s (CI_PYTEST_DEADLINE) and was killed at $(date -u +%FT%TZ); still running: $(running_text)."
  echo "At the deadline: $(figures_text)"
  for stem in "$run_dir"/*.traceback; do
    [ -e "$stem" ] || break
    stem="${stem%.traceback}"
    echo "Threads of ${stem##*/} (pid $(cat "$stem.pid" 2>/dev/null)), asked for with SIGUSR1:"
    sed -n '1,200p' "$stem.traceback"
  done
  # Collected once: after the parent goes, the rest are no longer its children.
  pids="$(descendants "$1") $1"
  # shellcheck disable=SC2086  # one pid per word
  kill -TERM $pids 2>/dev/null
  sleep 5
  # shellcheck disable=SC2086
  kill -KILL $pids 2>/dev/null
  peak_line
}

# Sample until stdin closes, then report. `read` returns above 128 on a timeout
# and 1 at end of file, so the wait between readings is also the stop signal,
# and the monitor ends by itself if this script is killed. A deadline ends the
# command from here, where its pid is known.
monitor() {
  local started=$SECONDS reported=$SECONDS
  while read -r -t "$interval" _; [ "$?" -gt 128 ]; do
    [ "$measured" = 1 ] && sample
    if [ "$deadline" -gt 0 ] && [ $((SECONDS - started)) -ge "$deadline" ]; then
      overrun "$1"
      return
    fi
    if [ "$every" -gt 0 ] && [ $((SECONDS - reported)) -ge "$every" ]; then
      echo
      echo "Progress $((SECONDS - started))s: $(figures_text); running: $(running_text)"
      reported=$SECONDS
    fi
  done
  peak_line
}

# fd 3 stays out of the command: a process it leaves behind would hold the
# monitor open. It runs in the background for its pid, which is the root of
# the process tree a deadline ends; <&0 keeps the stdin the foreground had.
"$@" 3>&- <&0 &
command_pid=$!
exec 3> >(monitor "$command_pid")
monitor_pid=$!

wait "$command_pid"
status="$?"

exec 3>&-
wait "$monitor_pid" || echo "::warning::Peak memory was not measured: the monitor did not finish."
[ -e "$run_dir/deadline" ] && exit 124
exit "$status"

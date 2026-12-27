#!/usr/bin/env bash
# Run a command and report the runner's peak memory use while it ran (#10648).
#
# ci.yml's `Tests (Python x.y)` jobs run pytest through this. Five of them were
# lost to "The hosted runner lost communication with the server" between
# 2026-12-21 and 2026-12-23. GitHub names memory starvation as one possible
# cause and keeps no log of a lost job, so the figure that can test it is the
# peak on the jobs that finish.
#
# The figure is the whole runner's, not pytest's own: MemTotal - MemAvailable
# from /proc/meminfo, so it counts pytest, everything it starts and the runner
# agent, and leaves out page cache the kernel can drop. It is read once a
# second, so a shorter spike can be missed.
#
# Usage: ci-pytest-memory.sh COMMAND [ARG...]
#
# The report is one line after the command's own output, whether the command
# passed or failed. Exit status: the command's own; 2 when no command is given.
#
# Test overrides: CI_MEMORY_MEMINFO (file read instead of /proc/meminfo) and
# CI_MEMORY_INTERVAL (seconds between readings).
set -u

[ "$#" -gt 0 ] || {
  echo "usage: $0 COMMAND [ARG...]" >&2
  exit 2
}

meminfo="${CI_MEMORY_MEMINFO:-/proc/meminfo}"
interval="${CI_MEMORY_INTERVAL:-1}"
total=0 used=0 peak=0 swap_total=0 swap_peak=0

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
  [ "$used" -le "$peak" ] || peak="$used"
  [ $((swap_total - swap_free)) -le "$swap_peak" ] || swap_peak=$((swap_total - swap_free))
}

if ! sample; then
  echo "::warning::Peak memory was not measured: ${meminfo} has no MemTotal and MemAvailable."
  exec "$@"
fi
before="$used"

# Sample until stdin closes, then report. `read` returns above 128 on a timeout
# and 1 at end of file, so the wait between readings is also the stop signal,
# and the monitor ends by itself if this script is killed.
monitor() {
  while read -r -t "$interval" _; [ "$?" -gt 128 ]; do
    sample
  done
  sample
  echo "Peak memory: $((peak / 1024)) MiB of $((total / 1024)) MiB ($((peak * 100 / total))%), from $((before / 1024)) MiB before the command. Peak swap: $((swap_peak / 1024)) MiB of $((swap_total / 1024)) MiB."
}

exec 3> >(monitor)
monitor_pid="$!"

# fd 3 stays out of the command: a process it leaves behind would hold the
# monitor open.
"$@" 3>&-
status="$?"

exec 3>&-
wait "$monitor_pid" || echo "::warning::Peak memory was not measured: the monitor did not finish."
exit "$status"

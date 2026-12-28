#!/usr/bin/env bash
printf '%s\n' "$@" >>"$DOCKER_ARGV_LOG"
# Activity log for harness diagnostics (issue #9711): one line per stub
# invocation, "<process group id> <argv...>". The caller's pgrp separates an
# engine-issued call (pgrp == the driver) from the wrapper's trap (pgrp ==
# the wrapper), so a timeout report can name the teardown steps that ran.
# The group id comes from procfs where it exists (no fork), else from `ps`
# (macOS, BSD); DOCKER_PGRP_STAT_FILE repoints the procfs read so a test can
# stand in for a host without it.
if [[ -n "${DOCKER_ACTIVITY_LOG:-}" ]]; then
    _pgrp=
    read -r _stat < "${DOCKER_PGRP_STAT_FILE:-/proc/self/stat}" 2>/dev/null || _stat=
    read -r _ _ _pgrp _ <<<"${_stat##*) }"
    [[ -n "$_pgrp" ]] || read -r _pgrp < <(ps -o pgid= -p "$$" 2>/dev/null)
    printf '%s %s\n' "${_pgrp:-?}" "$*" >>"$DOCKER_ACTIVITY_LOG"
fi
# Controlled delay before answering a teardown call (issue #9711), so a test
# can exercise a slow-but-bounded engine cleanup.
case "$1 ${2:-}" in
    "container inspect") _delay="${DOCKER_INSPECT_DELAY_S:-}" ;;
    "kill "*) _delay="${DOCKER_KILL_DELAY_S:-}" ;;
    *) _delay= ;;
esac
[[ -n "$_delay" ]] && sleep "$_delay"
if [[ "$1" == "container" && "$2" == "inspect" ]]; then
    cat "$DOCKER_ARGV_LOG.owner"
    exit
fi
prev=""
for a in "$@"; do
    if [[ "$prev" == "--cidfile" ]]; then
        printf '%s' "STUB_CID_STRING" >"$a"
    fi
    if [[ "$prev" == "--label" ]]; then
        printf '%s' "${a#*=}" >"$DOCKER_ARGV_LOG.owner"
    fi
    prev="$a"
done
# Drain the client's stdin into a sink when asked: the wrapper must forward it.
if [[ "$1" == "run" && -n "${DOCKER_STDIN_SINK:-}" ]]; then
    cat >>"$DOCKER_STDIN_SINK"
fi
# Hold only on `run`: the "container" is what runs long; a kill must
# complete immediately like the real runtime's.
if [[ "$1" == "run" && -n "${DOCKER_HOLD_S:-}" ]]; then
    if [[ -n "${STUB_RUNNING:-}" ]]; then
        echo "$PPID" >"$STUB_RUNNING.tmp"
        mv "$STUB_RUNNING.tmp" "$STUB_RUNNING"
    fi
    sleep "$DOCKER_HOLD_S"
elif [[ "$1" == "kill" && "$2" == "STUB_CID_STRING" && -n "${STUB_RUNNING:-}" ]]; then
    rm -f "$STUB_RUNNING"
fi
exit "${DOCKER_EXIT_CODE:-0}"

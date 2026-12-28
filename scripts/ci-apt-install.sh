#!/usr/bin/env bash
# Mirror-resilient `apt-get update && apt-get install` for CI (issue #1219).
#
# Usage: scripts/ci-apt-install.sh <package> [<package> ...]
#
# Why this exists
# ---------------
# GitHub's Ubuntu 24.04 runners ship an Azure-local apt mirror
# (`azure.archive.ubuntu.com`) alongside the public `archive.ubuntu.com`.
# On 2026-08-19 that mirror degraded: connections blackholed at the TCP
# level rather than being refused, so apt hung for minutes with no output
# instead of failing over. Two distinct signatures were observed live
# (issue #1219):
#
#   1. `azure.archive.ubuntu.com` unreachable -- `Ign:` on every suite,
#      fallback to `archive.ubuntu.com`, then a stall part-way through the
#      index fetch.
#   2. `azure.archive.ubuntu.com` reachable -- every `InRelease` line `Hit:`
#      within ~12s, then a stall on the package/`.deb` fetch that follows.
#
# Signature 2 is why retrying `apt-get update` alone is not enough: `update`
# succeeded and the subsequent `install` is what stalled. So the retry here
# wraps the whole `update && install` pair.
#
# The per-step `timeout-minutes: 5` guard in .github/workflows/ci.yml
# (issue #1204 / PR #1210) stays as an outer backstop -- it converts a hang
# into a visible failure, but on its own it converts a hang into a *red
# check* rather than a green build. This script is the layer that actually
# gets past the stall:
#
#   - Rewrites `azure.archive.ubuntu.com` out of apt's sources (the classic
#     `sources.list`, Ubuntu 24.04's deb822 `.sources` layout, and the
#     `mirror+file:` mirror-list file GitHub's real runner images actually
#     use -- see the "Update" note below) so the job only ever talks to the
#     mirror that stayed healthy.
#   - Passes short `Acquire::*::Timeout` / bounded `Acquire::Retries`
#     options so a stalled connection errors in seconds instead of hanging
#     near the whole step budget.
#   - Retries the `update && install` pair, with a hard per-command
#     `timeout(1)` cap and an overall deadline sized to fit *inside* the
#     workflow step's own `timeout-minutes` budget, so a retry can still
#     land. "Sized to fit" is now arithmetic the script checks and reports
#     rather than an assertion -- see the issue #2662 note below.
#   - Switches mirrors once, mid-loop, when the mirror it kept passes its
#     index probe but then does not deliver: a package fetch from it stalls
#     (issue #8869), or its index refresh is still running at its cap
#     (issue #10491).
#
# A genuine packaging failure (typo'd/nonexistent package) is NOT retried
# and NOT masked: it is detected and fails immediately, non-zero.
#
# Update (issue #1224, post-#1226): the rewrite above was a silent no-op on
# real GitHub-hosted `ubuntu-24.04` runners -- confirmed by pulling raw job
# logs (runs 32291907647 / 32292729034) and finding the "rewriting ..." log
# line never printed, with every apt line still hitting
# `azure.archive.ubuntu.com`. Root cause: those runner images do not put the
# mirror hostname directly in `/etc/apt/sources.list.d/*.sources` -- the
# `URIs:` line there is `mirror+file:/etc/apt/apt-mirrors.txt` (apt's
# "mirror" method), and the *actual* candidate mirror URL(s), including
# `azure.archive.ubuntu.com`, live in that separate plain-text mirror-list
# file instead (visible in CI logs as `Get:1 file:/etc/apt/apt-mirrors.txt
# Mirrorlist [144 B]` on every `apt-get update`). `grep`-ing only the
# `sources.list(.d)` files for the mirror hostname string can never match in
# that layout. `sanitize_sources` below now also rewrites
# `/etc/apt/apt-mirrors.txt` (configurable via `CI_APT_MIRROR_LIST_FILES`),
# and logs an explicit warning -- not just silence -- when nothing it
# checked referenced the flaky mirror, so a future runner-image layout
# change is visible in the CI log instead of silently doing nothing again.
#
# Separately (same investigation): even a retry against the *same* degraded
# host is not always enough for a large package. `cmake` (11.2 MB, part of
# the Yosys build-deps step) was repeatedly killed mid-download by the fixed
# per-command timeout while smaller packages (e.g. `ngspice`, 4.4 MB)
# completed under the same budget -- see `CI_APT_DEADLINE` /
# `CI_APT_PER_CMD_TIMEOUT` overrides on that step in
# `.github/workflows/ci.yml`.
#
# Update (issue #1665): the rewrite above was hard-coded in one direction --
# always toward `archive.ubuntu.com`, deleting `azure.archive.ubuntu.com`
# unconditionally -- on the assumption baked in from #1219's incident that
# the public mirror is always the healthy one. On 2026-09-11 the roles
# reversed: `archive.ubuntu.com` started blackholing connections while
# `azure.archive.ubuntu.com` (the mirror the runner ships with) was fine, and
# the unconditional rewrite deleted the only mirror that still worked, so
# every attempt in the retry loop hit the same dead host with nothing to fail
# over to. `sanitize_sources` now probes both candidate mirrors with a cheap,
# bounded `curl` request before touching anything: it leaves the sources
# alone if the mirror already in place answers, rewrites toward the other
# candidate if that one answers instead, and -- to preserve the invariant
# that apt must never be left with exactly one *unverified* mirror -- leaves
# the sources untouched (rather than guessing) when neither candidate
# answers the probe.
#
# Update (issue #2662): the retry budget was mis-sized against its own
# advertised attempt count, and the loop spent part of that budget twice.
# Observed live on PR #2661 (runs 36892466647 / 36893713413, tree-identical
# commits, a different random `Tests (Python 3.x)` leg red each time): the
# Yosys-deps step logged `attempt 2/4` and then `budget exhausted after
# attempt 2`, because the *deadline* -- not `CI_APT_MAX_ATTEMPTS` -- was the
# binding constraint. Two causes, both fixed here:
#
#   1. `apt-get update` was re-run on every attempt even after it had
#      already succeeded. Under a 150s per-command cap that is up to 150s of
#      the 270s budget spent re-fetching indices the job already has --
#      precisely the signature-2 case (`update` fine, `install` stalling)
#      the retry exists for. A successful `update` is now reused for the
#      same mirror, unless the failure indicates a stale/corrupt index.
#   2. One per-command cap governed both calls, so the *index refresh* was
#      allowed to consume as much budget as the 11.2 MB `cmake` fetch it
#      exists to enable. `CI_APT_UPDATE_TIMEOUT` now caps `update`
#      separately (default: 60s, or the per-command cap when that is
#      smaller), leaving the per-command cap to mean what it was widened for
#      in #1224: the package download.
#
# On top of that the script now *states its own honest budget* at startup --
# how many full-length (every call timing out at its cap) attempts the
# deadline can actually fit, next to the attempt count configured -- and
# WARNs when fewer than two do, because a budget that cannot fit a second
# full-length attempt has a retry loop in name only. That is the check that
# makes a future mis-sizing visible in the CI log instead of surfacing as a
# random red matrix leg weeks later.
#
# Update (issue #8869): the mirror was chosen exactly once, by
# `sanitize_sources` before the retry loop, and the loop then retried that
# same source for every attempt. On 2026-12-03 (PR #8849, run 47228635439,
# `Tests (Python 3.12)`) the Azure mirror answered its index probe and
# `apt-get update` finished in about seven seconds, but each of the three
# `apt-get install ngspice` attempts then stalled fetching the same 4.4 MB
# package from it -- caps of 90s, 90s and 54s -- until the 250s budget was
# gone (`failed to install ngspice after 3 attempt(s) in 251s`). An index
# that answers a probe says nothing about whether the mirror will serve a
# package. So after the first transient install failure with a current index,
# the loop now revisits its choice once: `switch_mirror` probes the *other*
# candidate and, only if it answers, rewrites the sources toward it and
# re-arms `update` (the index in hand came from the mirror that just
# failed). The switch happens at most once per run, its probe and that index
# refresh are paid out of the remaining budget (and it is skipped when less
# than a probe plus one apt-get call remains), and it never happens when the
# alternate does not answer -- the configured sources are then left exactly
# as they were. A retry that keeps its mirror still reuses the successful
# `update` as before.
#
# Update (issue #10491): that switch was kept for a failed *install* with a
# current index, so a failed `update` always retried on the mirror it had.
# On 2026-12-22 (PR #10489, run 51143559418, `Tests (Python 3.12)`) the
# Azure mirror answered its startup probe and then served its index so
# slowly that all four `apt-get update` attempts were still downloading when
# their caps -- 60s, 60s, 60s and 51s -- ended them. apt reported no error,
# `install` never ran, the alternate was never probed, and the 250s budget
# was gone (`failed to install ngspice after 4 attempt(s) in 250s`) while
# the other four matrix legs finished the same step in 10-13s. An `update`
# ended by its cap is now a second trigger for that same one switch. It is
# told apart by exit status: `timeout` exits 124, which `pipefail` carries
# through `run_apt`'s `tee`. The retry was going to refresh the index
# anyway, so switching there costs only the probe: at the default budget a
# capped update, the backoff, the probe, a full update and a full install
# total 220s of the 250s. An `update` that fails any other way still retries
# on the mirror it has and leaves the switch for a later package failure --
# an apt lists-lock error on the first update must not spend it before any
# package fetch (PR #8886 review).
#
# The apt-mirror selection -- which of the two candidate mirrors apt talks
# to, both the startup probe-and-rewrite and that mid-loop switch -- lives
# in `_ci_apt_mirror.sh`, sourced below; it was split out of this file at
# the 500-line file-size ratchet (issue #8869).
#
# Knobs (all optional; defaults are tuned for `timeout-minutes: 5`):
#   CI_APT_DEADLINE          total wall-clock budget, seconds (default 250)
#   CI_APT_PER_CMD_TIMEOUT   per apt-get invocation cap, seconds (default 90)
#   CI_APT_UPDATE_TIMEOUT    cap for `apt-get update` specifically, seconds
#                            (default: min(60, CI_APT_PER_CMD_TIMEOUT) --
#                            an index refresh never needs the widened cap a
#                            large package download does, see #2662)
#   CI_APT_MAX_ATTEMPTS      attempts at the update+install pair (default 4)
#   CI_APT_BACKOFF           seconds slept between attempts (default 5)
#   CI_APT_SOURCE_FILES      space-separated apt source files to sanitize
#                            (default: the standard system locations)
#   CI_APT_MIRROR_LIST_FILES space-separated apt "mirror+file:" mirror-list
#                            files to sanitize (default:
#                            /etc/apt/apt-mirrors.txt -- see the Update note
#                            above)
#   CI_APT_MIRROR_PROBE_PATH    path appended to a candidate mirror's origin
#                                for the reachability probe (default
#                                /ubuntu/dists/noble/InRelease)
#   CI_APT_MIRROR_PROBE_TIMEOUT per-probe `curl --max-time`, seconds
#                                (default 5)
#   CI_APT_NO_SUDO           set to any value to invoke apt-get directly
#                            (already root, or under test)

set -euo pipefail

DEADLINE="${CI_APT_DEADLINE:-250}"
PER_CMD_TIMEOUT="${CI_APT_PER_CMD_TIMEOUT:-90}"
MAX_ATTEMPTS="${CI_APT_MAX_ATTEMPTS:-4}"
BACKOFF="${CI_APT_BACKOFF:-5}"
# `apt-get update` fetches indices (a few MB of text), never the package
# payload the per-command cap was widened for in #1224, so it gets its own,
# tighter cap (issue #2662). Defaulting to min(60, PER_CMD_TIMEOUT) keeps it
# at or below the general cap in every configuration, including the very
# small caps the test suite uses.
if [[ -n "${CI_APT_UPDATE_TIMEOUT:-}" ]]; then
    UPDATE_TIMEOUT="$CI_APT_UPDATE_TIMEOUT"
elif ((PER_CMD_TIMEOUT < 60)); then
    UPDATE_TIMEOUT="$PER_CMD_TIMEOUT"
else
    UPDATE_TIMEOUT=60
fi

# Short acquire timeouts + a bounded retry count mean a blackholed mirror
# errors within seconds instead of hanging until the step budget expires.
APT_OPTS=(
    -o Acquire::Retries=2
    -o Acquire::Timeout=15
    -o Acquire::http::Timeout=15
    -o Acquire::https::Timeout=15
)

if [[ $# -eq 0 ]]; then
    echo "usage: $(basename "$0") <package> [<package> ...]" >&2
    exit 2
fi
PACKAGES=("$@")

log() {
    echo "ci-apt-install: $*"
}

as_root() {
    if [[ -n "${CI_APT_NO_SUDO:-}" || "$(id -u)" -eq 0 ]]; then
        "$@"
    else
        sudo "$@"
    fi
}

remaining() {
    echo $((DEADLINE - SECONDS))
}

# shellcheck source=scripts/_ci_apt_mirror.sh
source "$(dirname "${BASH_SOURCE[0]}")/_ci_apt_mirror.sh"

# Run one apt-get invocation under a hard cap that never exceeds the script's
# remaining budget, streaming output to the CI log and appending it to $LOG
# for the fatal-error scan below.
#
# `update` gets the (tighter) UPDATE_TIMEOUT rather than PER_CMD_TIMEOUT
# (issue #2662): the per-command cap exists to give a large *package* fetch
# enough contiguous time, and letting an index refresh claim the same share
# of the deadline is what left the Yosys step unable to afford a second full
# install attempt.
#
# Returns apt-get's own status, or TIMED_OUT when the cap ended the call:
# `pipefail` carries `timeout`'s status through the `tee`.
TIMED_OUT=124
run_apt() {
    local rem cap
    rem="$(remaining)"
    if ((rem <= 5)); then
        log "budget exhausted before running: apt-get $*"
        return 1
    fi
    if [[ "${1:-}" == "update" ]]; then
        cap="$UPDATE_TIMEOUT"
    else
        cap="$PER_CMD_TIMEOUT"
    fi
    ((cap > rem)) && cap="$rem"

    log "apt-get $* (cap ${cap}s, ${rem}s left in budget)"
    as_root timeout "$cap" apt-get "${APT_OPTS[@]}" "$@" 2>&1 | tee -a "$LOG"
}

# At their caps the first update/install pair costs the same on either path.
# Only the retry after a switch adds a second index refresh.
worst_case_attempts_that_fit() {
    local extra_update="$1" n=0 cost=$((UPDATE_TIMEOUT + PER_CMD_TIMEOUT))
    while ((n < MAX_ATTEMPTS && cost <= DEADLINE)); do
        n=$((n + 1))
        cost=$((cost + BACKOFF + PER_CMD_TIMEOUT))
        if ((n == 1)); then
            cost=$((cost + extra_update))
        fi
    done
    echo "$n"
}

report_budget() {
    local reuse switch min_reuse
    reuse="$(worst_case_attempts_that_fit 0)"
    switch="$(worst_case_attempts_that_fit "$UPDATE_TIMEOUT")"
    log "budget: ${DEADLINE}s total; update cap ${UPDATE_TIMEOUT}s, install cap" \
        "${PER_CMD_TIMEOUT}s, backoff ${BACKOFF}s; ${MAX_ATTEMPTS} attempt(s) configured"
    log "full-length attempts that fit before probe time:" \
        "${reuse} with index reuse, ${switch} with a mirror switch"
    # The warning is about the retry every transient failure gets, which
    # reuses the index in hand. Judged on the switch path instead, no budget
    # this repo configures fits two attempts and it fires on every run
    # (issue #8895); that count is reported above, not gated.
    if ((MAX_ATTEMPTS >= 2 && reuse < 2)); then
        min_reuse=$((UPDATE_TIMEOUT + 2 * PER_CMD_TIMEOUT + BACKOFF))
        log "WARNING: two full-length attempts need ${min_reuse}s with index reuse" \
            "and $((min_reuse + UPDATE_TIMEOUT))s with a mirror switch, before probe time"
    fi
}

# A packaging error is deterministic -- retrying it just burns the budget and
# ends in the same failure, so surface it immediately. This is what keeps the
# retry loop from masking a real missing-package failure.
fatal_apt_error() {
    grep -Eq \
        "Unable to locate package|has no installation candidate|Unable to correct problems|Version '[^']*' for '[^']*' was not found" \
        "$LOG"
}

# Did this attempt's `install` fail because the package index no longer
# matches the mirror (hash/size mismatch, a 404 on a .deb the index still
# lists, a mirror mid-resync)? That is the one case where re-running a
# previously-successful `apt-get update` is the fix rather than wasted
# budget, so the loop re-arms `update` on it (issue #2662).
stale_index_error() {
    grep -Eq \
        "Hash Sum mismatch|File has unexpected size|Size mismatch|404 +Not Found|Mirror sync in progress|Release file for .* is (expired|not valid yet)" \
        "$LOG"
}

LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT

report_budget
sanitize_sources

attempt=0
# Set once the loop has had its one go at switching mirrors (issue #8869),
# whether or not that switch happened -- see switch_mirror.
mirror_switch_attempted=0
# Cleared once `apt-get update` has succeeded: a retry then goes straight to
# `install` instead of re-fetching indices it already has (issue #2662). The
# retry still wraps the *pair* in the sense that matters for signature 2 --
# an `install` that stalls after a fine `update` is retried on its own, which
# is what retrying `update` alone could never fix -- it just no longer pays
# for the `update` half twice.
need_update=1
while ((attempt < MAX_ATTEMPTS)); do
    attempt=$((attempt + 1))
    : >"$LOG"
    # Set when this attempt's `apt-get update` was still running at its cap,
    # as opposed to failing with an apt error (issue #10491).
    update_capped=0

    if ((need_update)); then
        log "attempt ${attempt}/${MAX_ATTEMPTS}: update + install ${PACKAGES[*]}"
        if run_apt update; then
            need_update=0
        elif (($? == TIMED_OUT)); then
            update_capped=1
            log "apt-get update was ended by its cap, not by an apt error"
        fi
    else
        log "attempt ${attempt}/${MAX_ATTEMPTS}: install ${PACKAGES[*]}" \
            "(reusing the package index from this run's successful apt-get update)"
    fi

    if ((need_update == 0)) && run_apt install -y "${PACKAGES[@]}"; then
        log "installed: ${PACKAGES[*]}"
        exit 0
    fi

    if fatal_apt_error; then
        log "apt reported a packaging error, not a transient mirror failure -- not retrying"
        exit 1
    fi

    # The one install failure a fresh `apt-get update` actually fixes: the
    # cached index no longer matches what the mirror serves (a mirror that
    # rotated/resynced mid-job). Re-arm `update` for the next attempt rather
    # than retrying `install` against an index that cannot work.
    if ((need_update == 0)) && stale_index_error; then
        log "install failure looks like a stale/mismatched package index --" \
            "re-running apt-get update on the next attempt"
        need_update=1
    fi

    # A timeout(1) kill can land mid-dpkg; clear that state so the next
    # attempt is not rejected outright. Best-effort: never masks the retry.
    as_root dpkg --configure -a >/dev/null 2>&1 || true

    if ((attempt >= MAX_ATTEMPTS)); then
        break
    fi
    if (($(remaining) <= BACKOFF + 5)); then
        log "budget exhausted after attempt ${attempt}"
        break
    fi
    log "transient failure; retrying in ${BACKOFF}s"
    sleep "$BACKOFF"

    # A stale index, or an update that failed with an apt error (the lists
    # lock, a fetch error), needs a fresh update on the mirror it has. Keep
    # the one mirror switch for a mirror that answered its probe and then
    # did not deliver: a failed install with a current index (issue #8869),
    # or an update still running at its cap (issue #10491).
    if ((mirror_switch_attempted == 0 && (need_update == 0 || update_capped))); then
        mirror_switch_attempted=1
        if switch_mirror; then
            need_update=1
        fi
    fi
done

log "failed to install ${PACKAGES[*]} after ${attempt} attempt(s) in ${SECONDS}s" >&2
exit 1

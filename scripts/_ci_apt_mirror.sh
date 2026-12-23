#!/usr/bin/env bash
# Apt-mirror selection for scripts/ci-apt-install.sh.
#
# Which of the two Ubuntu archive mirrors GitHub's runners offer apt should
# talk to: `sanitize_sources` picks one before the retry loop starts, and
# `switch_mirror` is the loop's one mid-run switch to the other (issue
# #8869). The retry loop, its budget and the packaging-error checks stay in
# the caller, whose header comment carries the incident history behind this
# logic (#1219, #1224, #1665, #8869) and documents the knobs read here
# (CI_APT_SOURCE_FILES, CI_APT_MIRROR_LIST_FILES, CI_APT_MIRROR_PROBE_PATH,
# CI_APT_MIRROR_PROBE_TIMEOUT).
#
# Meant to be sourced, never executed directly:
#   source "$(dirname "${BASH_SOURCE[0]}")/_ci_apt_mirror.sh"
#
# The caller provides `log`, `as_root`, `remaining` (seconds left in the
# budget) and `attempt` (the retry loop's attempt counter).

# shellcheck disable=SC2154  # log/as_root/remaining/attempt come from the caller
set -euo pipefail

PROBE_PATH="${CI_APT_MIRROR_PROBE_PATH:-/ubuntu/dists/noble/InRelease}"
PROBE_TIMEOUT="${CI_APT_MIRROR_PROBE_TIMEOUT:-5}"

# The two mirrors GitHub's Ubuntu 24.04 runners ship candidates for: the
# runner-local Azure mirror, and the public archive. Neither is assumed
# healthy any more (issue #1665) -- `sanitize_sources` probes both at run
# time and picks whichever answers.
FLAKY_MIRROR="azure.archive.ubuntu.com"
GOOD_MIRROR="archive.ubuntu.com"

# Cheap reachability probe for a candidate mirror host (issue #1665). A
# short, bounded `curl` request against a real index file is enough to tell
# a blackholed/degraded mirror apart from a healthy one without waiting for
# apt's own (much longer) timeout/retry budget. Missing `curl` fails the
# probe rather than the whole script -- sanitize_sources treats that as "not
# verified reachable" and leaves the sources untouched.
probe_mirror() {
    local host="$1"
    command -v curl >/dev/null 2>&1 || return 1
    curl -fsS --max-time "$PROBE_TIMEOUT" -o /dev/null \
        "http://${host}${PROBE_PATH}" 2>/dev/null
}

# The apt source / mirror-list files the mirror rewrite can act on, and the
# two candidate hosts as the run stands: CONFIGURED_MIRROR is the one those
# files reference, ALTERNATE_MIRROR the other one. resolve_source_files
# fills them in; rewrite_mirror keeps the two hosts current.
SOURCE_PATHS=()
CONFIGURED_MIRROR=""
ALTERNATE_MIRROR=""

# apt lists, deb822 URIs and mirror lists all separate URLs with whitespace.
# Capture the prefix (including any credentials) and the port/path boundary
# so sed replaces only the hostname.
mirror_url_pattern() {
    local host="$1"
    printf '(^|[[:space:]])(https?://([^/@?#[:space:]]+@)?)%s((:[0-9]+)?([/?#[:space:]]|$))' "${host//./[.]}"
}

# Find the apt source / mirror-list files that exist and work out which
# candidate mirror they leave apt using. Ubuntu 24.04 uses the deb822 format
# (/etc/apt/sources.list.d/*.sources) by default, but the runner image
# layout has varied, so the classic `sources.list` is handled too.
#
# GitHub's real `ubuntu-24.04` runner images do not reference the mirror
# hostname in *.sources/*.list at all: their `URIs:` line is
# `mirror+file:/etc/apt/apt-mirrors.txt`, and that separate plain-text file
# is where `azure.archive.ubuntu.com` actually appears (issue #1224). It is
# just a list of candidate mirror URLs, so the same hostname rewrite
# applies to it unmodified -- it is checked alongside the classic/deb822
# source files below, not instead of them, since a non-GitHub or future
# runner layout may still reference the mirror directly.
#
# Returns 1, after saying why, when there is nothing the mirror rewrite
# could act on -- a silent no-op is what let issue #1224 slip past #1226's
# own 16/16-passing test suite.
resolve_source_files() {
    local files=()
    if [[ -n "${CI_APT_SOURCE_FILES:-}" ]]; then
        read -r -a files <<<"${CI_APT_SOURCE_FILES}"
    else
        files=(
            /etc/apt/sources.list
            /etc/apt/sources.list.d/*.list
            /etc/apt/sources.list.d/*.sources
        )
    fi

    local mirror_files=()
    if [[ -n "${CI_APT_MIRROR_LIST_FILES:-}" ]]; then
        read -r -a mirror_files <<<"${CI_APT_MIRROR_LIST_FILES}"
    else
        mirror_files=(/etc/apt/apt-mirrors.txt)
    fi

    local all_candidates=("${files[@]}" "${mirror_files[@]}")
    local file
    SOURCE_PATHS=()
    for file in "${all_candidates[@]}"; do
        # Unmatched globs stay literal; -f skips them.
        [[ -f "$file" ]] || continue
        SOURCE_PATHS+=("$file")
    done

    if ((${#SOURCE_PATHS[@]} == 0)); then
        log "WARNING: no apt source/mirror-list file found among candidates" \
            "(checked: ${all_candidates[*]}) -- nothing to sanitize; if" \
            "apt-get still fails below, CI_APT_SOURCE_FILES/" \
            "CI_APT_MIRROR_LIST_FILES needs updating for this runner"
        return 1
    fi

    # Which candidate mirror(s) do the files currently reference? A file may
    # legitimately reference only one, both (a partially-completed rewrite
    # from an earlier apt-get step in this same job -- see the "prior call"
    # note below), or neither (unrecognized runner layout / enterprise
    # proxy).
    local references_flaky=0 references_good=0
    local flaky_pattern good_pattern
    flaky_pattern="$(mirror_url_pattern "$FLAKY_MIRROR")"
    good_pattern="$(mirror_url_pattern "$GOOD_MIRROR")"
    for file in "${SOURCE_PATHS[@]}"; do
        grep -Eq "$flaky_pattern" "$file" 2>/dev/null && references_flaky=1
        grep -Eq "$good_pattern" "$file" 2>/dev/null && references_good=1
    done

    if ((references_flaky == 0 && references_good == 0)); then
        log "WARNING: no candidate apt source/mirror-list file referenced" \
            "${FLAKY_MIRROR} or ${GOOD_MIRROR} -- the mirror rewrite was a" \
            "no-op this run (checked: ${files[*]} ${mirror_files[*]}); if" \
            "${FLAKY_MIRROR} still shows up in apt-get output below, the" \
            "runner's real file/format has drifted from these paths and" \
            "CI_APT_SOURCE_FILES/CI_APT_MIRROR_LIST_FILES needs updating"
        return 1
    fi

    # Prefer treating the flaky (runner-local) mirror as "currently
    # configured" when both are referenced, since that mirrors what the
    # runner ships with and what #1219's original rewrite targeted first.
    if ((references_flaky == 1)); then
        CONFIGURED_MIRROR="$FLAKY_MIRROR"
        ALTERNATE_MIRROR="$GOOD_MIRROR"
    else
        CONFIGURED_MIRROR="$GOOD_MIRROR"
        ALTERNATE_MIRROR="$FLAKY_MIRROR"
    fi
}

# Rewrite the configured mirror to the alternate, in place, in whichever
# source files actually reference it. Rewriting the host (rather than
# deleting the entry) keeps every suite/component the stanza declares --
# apt's "configured multiple times" warning on a resulting duplicate is
# harmless and does not fail the update. The two hosts swap roles, so the
# files and the CONFIGURED_MIRROR / ALTERNATE_MIRROR pair stay in step.
rewrite_mirror() {
    local from="$1" to="$2" file pattern backup
    local backups=()
    pattern="$(mirror_url_pattern "$from")"
    for file in "${SOURCE_PATHS[@]}"; do
        if grep -Eq "$pattern" "$file"; then
            backup="${file}.bak"
            if [[ -e "$backup" || -L "$backup" ]]; then
                log "cannot rewrite $file while $backup exists"
            else
                log "rewriting ${from} -> ${to} in $file"
                backups+=("$backup")
                # GNU and BSD sed both accept the attached backup suffix.
                # Repeat for adjacent bare URLs sharing a whitespace boundary.
                if as_root sed -i.bak -E -e ':again' \
                    -e "s%${pattern}%\\1\\2${to}\\4%g" -e 't again' "$file"; then
                    continue
                fi
            fi
        elif [[ $? == 1 ]]; then
            continue  # No matching URL in this file.
        fi

        log "failed to rewrite $file; restoring original apt sources" >&2
        local restore_failed=0
        for backup in "${backups[@]}"; do
            [[ -e "$backup" ]] || continue  # sed can fail before making a backup.
            as_root mv -f "$backup" "${backup%.bak}" || restore_failed=1
        done
        if ((restore_failed)); then
            log "could not restore all apt sources; stopping before using a stale index" >&2
            exit 1
        fi
        return 1
    done
    if ((${#backups[@]} == 0)); then
        log "no source URL still references ${from}; skipping mirror switch"
        return 1
    fi
    as_root rm -f "${backups[@]}" || log "could not remove apt source backups" >&2
    CONFIGURED_MIRROR="$to"
    ALTERNATE_MIRROR="$from"
}

# Update (issue #1665): which mirror is "the currently-configured one" and
# which is "the other candidate" is no longer hard-coded -- neither
# `FLAKY_MIRROR` nor `GOOD_MIRROR` is assumed healthy. This function probes
# before touching anything: if the mirror already in the files answers, it
# leaves them alone; only when that one fails to answer *and* the other
# candidate does answer does it rewrite. If neither answers, it leaves the
# files untouched rather than guessing -- the invariant to preserve is that
# apt is never left with exactly one mirror that hasn't been verified
# reachable, and blindly deleting the only reachable mirror (as the previous
# one-directional rewrite did on 2026-09-11) violates that.
sanitize_sources() {
    resolve_source_files || return 0

    if probe_mirror "$CONFIGURED_MIRROR"; then
        log "mirror ${CONFIGURED_MIRROR} answered a reachability probe -- leaving apt sources as-is"
        return 0
    fi

    if ! probe_mirror "$ALTERNATE_MIRROR"; then
        log "WARNING: neither ${CONFIGURED_MIRROR} nor ${ALTERNATE_MIRROR} answered a" \
            "reachability probe (http://<host>${PROBE_PATH}, ${PROBE_TIMEOUT}s" \
            "timeout) -- leaving apt sources untouched rather than deleting" \
            "the only configured mirror without a verified replacement; the" \
            "apt-get retry loop below may still succeed if this was transient"
        return 0
    fi

    log "mirror ${CONFIGURED_MIRROR} failed a reachability probe and ${ALTERNATE_MIRROR} answered -- rewriting ${CONFIGURED_MIRROR} -> ${ALTERNATE_MIRROR}"
    rewrite_mirror "$CONFIGURED_MIRROR" "$ALTERNATE_MIRROR"
}

# The retry loop's one bounded switch to the alternate mirror, after its
# first transient install failure (issue #8869) or an index refresh its cap
# ended (issue #10491). Returns 0 only when the sources were rewritten; the
# caller then runs `apt-get update` again, because any index in hand came
# from the mirror that just failed.
switch_mirror() {
    # Nothing to switch to: no source/mirror-list file exists, or none
    # references a candidate mirror -- resolve_source_files said so already.
    [[ -n "$ALTERNATE_MIRROR" ]] || return 1

    # The probe, and the index refresh a switch makes necessary, are paid
    # from the remaining budget. A switch that cannot be followed through
    # would only cost the retry its last seconds, so it takes more than a
    # full probe plus the least `run_apt` needs to start one apt-get call.
    local rem
    rem="$(remaining)"
    # curl accepts fractional seconds. A zero timeout disables its deadline.
    if ! LC_ALL=C awk -v probe="$PROBE_TIMEOUT" -v rem="$rem" \
        'BEGIN { exit !(probe + 0 > 0 && rem > probe + 5) }'; then
        log "not enough budget left for a mirror switch (${rem}s of ${DEADLINE}s;" \
            "need a bounded ${PROBE_TIMEOUT}s probe plus more than 5s for apt-get)" \
            "-- retrying against ${CONFIGURED_MIRROR}"
        return 1
    fi

    # Only the alternate is probed: the configured mirror has just failed to
    # deliver, and its index answering a probe is what this switch exists to
    # see past.
    if ! probe_mirror "$ALTERNATE_MIRROR"; then
        log "alternate mirror ${ALTERNATE_MIRROR} did not answer a reachability probe -- keeping ${CONFIGURED_MIRROR} for the retry"
        return 1
    fi

    local from="$CONFIGURED_MIRROR" to="$ALTERNATE_MIRROR"
    rewrite_mirror "$from" "$to" || return 1
    log "attempt ${attempt} failed against ${from} and ${to} answered a reachability probe -- switching ${from} -> ${to}"
}

#!/usr/bin/env bash
# spawn-agy.sh - Tier-3 "generic passthrough" adapter for Google's Antigravity
# CLI (`agy`), the second route of the Gemini pilot (issue #14945).
#
# Thinner than spawn-aider.sh but thicker than spawn-gemini.sh, deliberately:
# like gemini, the launch SHAPE (cliBin/promptFlag/modelFlag) lives in
# `defaults/runtimes/agy.json` and is resolved by spawn-generic-launch.sh.
# Unlike gemini, the pilot carries per-launch requirements the shared
# template cannot express as static manifest data:
#
#   1. An isolated CLI settings location OUTSIDE the checkout. The canary
#      (loom-crew-8, 2026-11-22, agy 1.5.14) ran with its own HOME holding a
#      settings file naming "modelProvider": "gemini" and needed no Google
#      login. A fresh per-launch HOME both supplies that settings file and
#      keeps agy away from any cached login under the operator's real HOME —
#      the credential MUST come from the gemini API-key pool the worker
#      process selected (manifest credentialPool), never from a stored
#      session, or the pilot's shared maxConcurrent cap is bypassable.
#   2. An explicit PERMISSION POLICY (issue #15474), in one of two profiles
#      (#16158). `--sandbox` is terminal containment, not a permission policy:
#      since v1.5.7 a headless run starts in `auto` mode wherever that mode is
#      available, where workspace file edits and sandboxed commands run
#      without approval, and an approval headless mode cannot give is a soft
#      denial that still exits 0. So the policy is pinned in the per-launch
#      settings file — the default execution mode, `toolPermission:
#      request-review`, and explicit rules the vendor documents as taking
#      precedence over every mode. The file is written both to the path the
#      `--settings` argument names and to the CLI's documented default
#      settings location under the isolated HOME, so it holds whether or not
#      the binary honours `--settings`. `--sandbox` stays on the argv for
#      containment only. Whether the pinned binary honours these keys and
#      rules is verified live, not trusted (see the agy section of
#      defaults/docs/runtime-adapters.md).
#
#      READ-ONLY, the default for every launch that is not a worker-role
#      launch: the workspace readable through the file-read tool; file writes,
#      shell commands and MCP tools denied.
#
#      WORKER, for a launch whose LOOM_ROLE names a role whose manifest
#      declares a non-empty `runtimeRequirements` (Builder, Doctor, Judge):
#      native file writes and shell commands STAY denied, and every write and
#      command goes through Loom's guarded MCP server (`loom-daemon
#      native-mcp`: loom_read/loom_write/loom_edit/loom_bash, the surface the
#      native harnesses use, behind the same worktree policy,
#      destructive-command policy and mutation lock). The server is
#      registered per launch under the isolated HOME at
#      `.gemini/config/mcp_config.json` — never through `--settings`, which
#      rejects `mcpServers` — and admitted by `mcp(<server>/*)` with NO
#      `mcp(*)` deny, which would beat that allow. No allow rule names a
#      native write: a path-scoped one is not enforceable on this CLI (#16157).
#      The launch must name the directory those tools run in through
#      LOOM_WORKTREE_PATH — absolute, existing, and free of a character the
#      read rule cannot quote — or it REFUSES at 78 before anything is created
#      or run.
#   3. The self-update kill switch (issue #15474). An enabled updater
#      replaces the binary in place, which silently moves a version pin, so
#      the child gets AGY_CLI_DISABLE_AUTO_UPDATE=true unless the environment
#      already carries a non-empty value (env > adapter).
#
# The guarded argv — the settings argument, then containment, then the
# output stream — is no longer a replaceable default. The operator's
# LOOM_GENERIC_EXTRA_ARGS and the worker's own arguments are screened for a
# token that would replace or contradict the policy or the stream, and such a
# launch REFUSES at 78 before anything is created or run. Every other token
# is left alone, and the manifest's launch object stays free of per-launch
# paths.
#
#   4. The output stream and resolved model alias (issue #16152). The CLI's
#      default `--output-format` is `text`, which carries no usage counters, so
#      every launch runs with `--output-format stream-json`: the launch's own
#      log then holds the `result` event loom-daemon's `agy_usage` reader
#      counts the run from. On build 1.5.18 the CLI logs `model alias "<req>"
#      resolved to "<res>"` only to its private CLI log under the per-launch
#      HOME, so on headless (`-p`/`--prompt`) launches this script runs
#      `spawn-generic-launch.sh` as an unbuffered child and afterward copies
#      only that single alias line onto stderr, keeping `agy_usage`
#      launch-log-only (operator ruling 2026-12-02).
#
# The GEMINI_API_KEY itself is NOT handled here: `loom-daemon spawn-worker`
# (>= 0.20.41, `0918138e9`) selects the gemini pool account and injects the key
# into this process's environment before exec'ing the runner, so the lease is
# counted against the worker PID that becomes the run. An older worker binary
# skips the manifest's `credentialPool` and lets an ambient GEMINI_API_KEY
# reach the child (#15532), so this adapter checks the selected worker
# executable (`LOOM_SPAWN_WORKER_DAEMON_BIN`, supplied by `spawn-worker.sh` or
# direct native `spawn-worker`) against >= 0.20.41 before creating HOME or
# running `agy`. Bare adapter calls lack that identity and refuse at 78.
#
# Usage:
#   LOOM_RUNTIME=agy .loom/scripts/spawn-worker.sh -p "your prompt"
set -euo pipefail

_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Refuse the launch: $1 names where the offending token came from, $2 is the
# token, $3 what it would do, $4 what to do instead.
_agy_refuse() {
    printf 'spawn-agy: refusing to launch (exit 78): [%s] %s %s.\n  REMEDIATION: %s\n' \
        "$1" "$2" "$3" "$4" >&2
    exit 78  # EX_CONFIG
}

# Background self-update kill switch, ahead of everything else: nothing this
# script runs may inherit an updater-enabled environment.
export AGY_CLI_DISABLE_AUTO_UPDATE="${AGY_CLI_DISABLE_AUTO_UPDATE:-true}"

# Mandatory-pool daemon floor (#15532): v0.20.41 (`0918138e9`) is the first
# release where `loom-daemon spawn-worker` enforces `agy`'s manifest
# `credentialPool`. Check ONLY the worker executable handed off for this
# launch, fail closed on any missing/unreadable/below-floor binary before
# creating the isolated HOME, and consume the private handoff variable so the
# CLI child never inherits it. Advisory preflight skip switches do not apply.
_AGY_DAEMON_FLOOR="0.20.41"
_AGY_WORKER_BIN="${LOOM_SPAWN_WORKER_DAEMON_BIN:-}"
unset LOOM_SPAWN_WORKER_DAEMON_BIN

_agy_version_ge() {
    local have="$1" floor="$2"
    local hm hn hp fm fn fp
    [[ "$have" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || return 1
    hm="${BASH_REMATCH[1]}"; hn="${BASH_REMATCH[2]}"; hp="${BASH_REMATCH[3]}"
    [[ "$floor" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || return 1
    fm="${BASH_REMATCH[1]}"; fn="${BASH_REMATCH[2]}"; fp="${BASH_REMATCH[3]}"
    if (( 10#$hm != 10#$fm )); then (( 10#$hm > 10#$fm )); return $?; fi
    if (( 10#$hn != 10#$fn )); then (( 10#$hn > 10#$fn )); return $?; fi
    (( 10#$hp >= 10#$fp ))
}

_agy_check_worker_floor() {
    local ver_out="" ver_rc=0 ver_line="" have_ver=""
    if [[ -z "$_AGY_WORKER_BIN" ]]; then
        _agy_refuse "daemon floor" "LOOM_SPAWN_WORKER_DAEMON_BIN is unset" \
            "because agy requires loom-daemon >= $_AGY_DAEMON_FLOOR to enforce its mandatory gemini credentialPool and a bare spawn-agy.sh invocation cannot establish which worker ran" \
            "launch via 'LOOM_RUNTIME=agy .loom/scripts/spawn-worker.sh -p ...', or update loom-daemon (>= $_AGY_DAEMON_FLOOR; .loom/scripts/cli/loom-daemon-update.sh --fetch) when invoking 'loom-daemon spawn-worker' directly"
    fi
    if [[ "$_AGY_WORKER_BIN" != /* || ! -f "$_AGY_WORKER_BIN" || ! -x "$_AGY_WORKER_BIN" ]]; then
        _agy_refuse "daemon floor" "'$_AGY_WORKER_BIN'" \
            "is not an executable absolute loom-daemon path (agy requires loom-daemon >= $_AGY_DAEMON_FLOOR)" \
            "launch via 'LOOM_RUNTIME=agy .loom/scripts/spawn-worker.sh -p ...' or roll this host (.loom/scripts/cli/loom-daemon-update.sh --fetch) to loom-daemon >= $_AGY_DAEMON_FLOOR"
    fi
    set +e
    ver_out="$("$_AGY_WORKER_BIN" --version 2>/dev/null </dev/null)"
    ver_rc=$?
    set -e
    if [[ "$ver_rc" -ne 0 ]]; then
        _agy_refuse "daemon floor" "'$_AGY_WORKER_BIN --version'" \
            "exited $ver_rc instead of reporting a usable loom-daemon >= $_AGY_DAEMON_FLOOR" \
            "roll this host (.loom/scripts/cli/loom-daemon-update.sh --fetch) or set LOOM_DAEMON_BIN to a working loom-daemon >= $_AGY_DAEMON_FLOOR, and launch via .loom/scripts/spawn-worker.sh"
    fi
    ver_line="${ver_out%%$'\n'*}"
    ver_line="${ver_line%$'\r'}"
    if [[ ! "$ver_line" =~ ^loom-daemon[[:space:]]+([0-9]+\.[0-9]+\.[0-9]+)([[:space:]]|$) ]]; then
        _agy_refuse "daemon floor" "'$_AGY_WORKER_BIN --version'" \
            "returned an unrecognized version string (expected 'loom-daemon <major.minor.patch>' >= $_AGY_DAEMON_FLOOR)" \
            "roll this host (.loom/scripts/cli/loom-daemon-update.sh --fetch) or set LOOM_DAEMON_BIN to loom-daemon >= $_AGY_DAEMON_FLOOR, and launch via .loom/scripts/spawn-worker.sh"
    fi
    have_ver="${BASH_REMATCH[1]}"
    if ! _agy_version_ge "$have_ver" "$_AGY_DAEMON_FLOOR"; then
        _agy_refuse "daemon floor" "'$_AGY_WORKER_BIN' (loom-daemon $have_ver)" \
            "predates loom-daemon >= $_AGY_DAEMON_FLOOR, the first release that enforces agy's mandatory gemini credentialPool" \
            "roll this host (.loom/scripts/cli/loom-daemon-update.sh --fetch) or build/pin LOOM_DAEMON_BIN to loom-daemon >= $_AGY_DAEMON_FLOOR before launching via .loom/scripts/spawn-worker.sh"
    fi
}

_agy_check_worker_floor

# Screen one source of CLI-bound tokens against the pinned policy and collect
# what survives in _agy_kept (one array element per token). `tag` is
# `extra-args` for an override this script re-emits, or `argv` for the
# worker's own arguments, which are forwarded verbatim and only checked.
# `label` names the source in a refusal.
_agy_kept=()
_agy_screen() {
    local tag="$1" label="$2"
    shift 2
    local arg name
    for arg in "$@"; do
        name="${arg%%=*}"
        case "$name" in
            --settings)
                _agy_refuse "$label" "'$arg'" \
                    'names its own settings file, so the per-launch permission policy would not apply' \
                    'take it out; spawn-agy.sh binds --settings to the policy file it writes per launch'
                ;;
            --dangerously-skip-permissions)
                # spawn-generic.sh consumes the bare form from the worker's
                # own argv (a Loom runner-neutral convention) and never
                # forwards it. Every other form here reaches the CLI.
                if [[ "$tag" == "argv" && "$arg" == "--dangerously-skip-permissions" ]]; then
                    continue
                fi
                _agy_refuse "$label" "'$arg'" \
                    'auto-approves every tool call, contradicting the read-only permission policy' \
                    'take it out; the pilot launches read-only (issue #15474)'
                ;;
            --mode)
                _agy_refuse "$label" "'$arg'" \
                    'overrides the execution mode the per-launch settings pin' \
                    'take it out; the default mode is part of the pinned policy (issue #15474)'
                ;;
            --output-format)
                # The guarded argv already carries the stream the launch log
                # is read from; a second one would replace it (#16152).
                _agy_refuse "$label" "'$arg'" \
                    'sets its own output format, while the guarded launch keeps the stream-json its usage is read from' \
                    'take it out; spawn-agy.sh already passes --output-format stream-json'
                ;;
            --sandbox)
                # The guarded argv already carries the bare flag.
                case "$arg" in
                    --sandbox|--sandbox=true) ;;
                    *)
                        _agy_refuse "$label" "'$arg'" \
                            'sets the terminal sandbox explicitly, while the guarded launch keeps containment as the bare flag' \
                            'take it out, or pass the bare --sandbox'
                        ;;
                esac
                ;;
            *)
                if [[ "$tag" == "extra-args" ]]; then
                    _agy_kept+=("$arg")
                fi
                ;;
        esac
    done
}

_agy_screen argv "the worker's arguments" "$@"

_OPERATOR_ARGS=()
if [[ -n "${LOOM_GENERIC_EXTRA_ARGS:-}" ]]; then
    IFS=' ' read -r -a _OPERATOR_ARGS <<<"$LOOM_GENERIC_EXTRA_ARGS" || true
fi
_agy_screen extra-args LOOM_GENERIC_EXTRA_ARGS ${_OPERATOR_ARGS[@]+"${_OPERATOR_ARGS[@]}"}

# The read rule names the workspace: the directory the CLI will take as its
# own, since nothing in the chain changes directory.
AGY_WORKSPACE="${PWD:-$(pwd)}"
if [[ "$AGY_WORKSPACE" =~ [[:cntrl:]] ]]; then
    _agy_refuse "the workspace path" "'$AGY_WORKSPACE'" \
        'contains a control character and cannot be written into the permission policy' \
        'launch from a workspace whose path has no control characters'
fi

# ---- The policy profile (#16158) ------------------------------------------
# A worker-role launch is one whose LOOM_ROLE names a role whose manifest
# declares a non-empty `runtimeRequirements` — the fact admission reads
# (`check-runtime-capabilities.sh`, `runtime_admission`), so the policy follows
# the role's own declaration rather than a second list of role names here.
# Every other launch — no role, a name that is not a role, a role with no
# requirements — gets the read-only policy. Resolve the project manifest first,
# then the workspace's installed roles and finally this install's roles. Everything below refuses BEFORE the
# per-launch HOME exists, so a refused launch leaves nothing behind.

# _agy_canonical_role <name> — the role's canonical key on stdout, or status 1
# when the name is not a role. Mirrors `runtime_admission::canonical_role`:
# case-insensitive, `_` reads as `-`, and every alias resolves to the manifest
# the daemon admits it against. `sweep-lifecycle` is admitted against Builder's
# manifest and reads Builder's here too.
_agy_canonical_role() {
    local role
    role="$(printf '%s' "$1" | tr -d '[:space:]' | tr '[:upper:]_' '[:lower:]-')"
    case "$role" in
        curator|issue-curator) printf 'curator\n' ;;
        judge|code-review-specialist|ratification-ee|ratification-market) printf 'judge\n' ;;
        builder|development-worker) printf 'builder\n' ;;
        doctor|pr-fixer) printf 'doctor\n' ;;
        champion|auditor|guide|architect|hermit|driver) printf '%s\n' "$role" ;;
        loom|sweep-lifecycle|sweep) printf 'sweep-lifecycle\n' ;;
        *) return 1 ;;
    esac
}

# _agy_role_manifest <canonical> — the role manifest admission reads.
_agy_role_manifest() {
    local lookup="$1"
    if [[ "$lookup" == sweep-lifecycle ]]; then
        lookup=builder
    fi
    local root path
    root="$(_agy_workspace_root)"
    for path in "$root/.loom-project/roles/$lookup.json" "$root/.loom/roles/$lookup.json"; do
        if [[ -e "$path" || -L "$path" ]]; then
            printf '%s\n' "$path"
            return
        fi
    done
    printf '%s\n' "$_SCRIPT_DIR/../roles/$lookup.json"
}

# _agy_has_rule_metachar <path> — status 0 when the path holds a character the
# `read_file(<path>)` rule cannot quote: the glob and brace metacharacters,
# and the parenthesis that delimits the rule's own argument. No escape form
# for any of them is verified on the pinned build, so none is attempted.
_agy_has_rule_metachar() {
    local path="$1" i char
    for ((i = 0; i < ${#path}; i++)); do
        char="${path:i:1}"
        case "$char" in
            '*'|'?'|'['|']'|'{'|'}'|'('|')') return 0 ;;
        esac
    done
    return 1
}

# _agy_workspace_root — the root the guarded server is anchored to: where
# `.loom/` lives, so its policy hooks, roles and config resolve. The
# dispatcher's LOOM_WORKSPACE when it named one (the daemon's own first
# choice), else the checkout the launch directory belongs to, else the launch
# directory itself.
_agy_workspace_root() {
    if [[ -n "${LOOM_WORKSPACE:-}" ]]; then
        printf '%s\n' "$LOOM_WORKSPACE"
        return 0
    fi
    local common
    common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || true
    if [[ "$common" == /* ]]; then
        common="$(cd "$common" 2>/dev/null && pwd -P)" || true
        if [[ -n "$common" ]]; then
            printf '%s\n' "$(dirname "$common")"
            return 0
        fi
    fi
    printf '%s\n' "$AGY_WORKSPACE"
}

_AGY_PROFILE=read-only
_AGY_ROLE=""
_AGY_NAMED_ROLE="${LOOM_ROLE:-}"
if [[ -n "${_AGY_NAMED_ROLE//[[:space:]]/}" ]]; then
    if _AGY_ROLE="$(_agy_canonical_role "$_AGY_NAMED_ROLE")"; then
        if ! command -v jq >/dev/null 2>&1; then
            _agy_refuse "the permission policy" "role '$_AGY_NAMED_ROLE'" \
                'names a role whose worker or read-only policy is read from its manifest, and jq is not on PATH to read it' \
                'install jq, or launch without LOOM_ROLE for the read-only policy'
        fi
        _agy_manifest="$(_agy_role_manifest "$_AGY_ROLE")"
        _agy_declares=""
        # `true` / `false` for a manifest admission would read; `malformed`
        # for a `runtimeRequirements` that is not an array of capability
        # names, which admission rejects as a malformed manifest.
        if ! _agy_declares="$(jq -r '
                if has("runtimeRequirements") | not then false
                elif (.runtimeRequirements | type) != "array" then "malformed"
                elif (.runtimeRequirements | all(.[]; type == "string")) | not then "malformed"
                else (.runtimeRequirements | length > 0)
                end' "$_agy_manifest" 2>/dev/null)"; then
            _agy_refuse "the permission policy" "role manifest '$_agy_manifest'" \
                "could not be read as JSON, so the policy for role '$_AGY_NAMED_ROLE' cannot be determined and a guess could hand a worker a read-only run that exits 0" \
                'restore the role manifest (.loom/roles/<role>.json; .loom/scripts/resync-installed.sh), or launch without LOOM_ROLE for the read-only policy'
        fi
        if [[ "$_agy_declares" != true && "$_agy_declares" != false ]]; then
            _agy_refuse "the permission policy" "role manifest '$_agy_manifest'" \
                "declares runtimeRequirements in a shape the policy cannot be determined from (expected an array of capability names) for role '$_AGY_NAMED_ROLE'" \
                'repair the role manifest runtimeRequirements, or launch without LOOM_ROLE for the read-only policy'
        fi
        if [[ "$_agy_declares" == true ]]; then
            _AGY_PROFILE=worker
        fi
    fi
fi

_AGY_WORKTREE=""
_AGY_ROOT=""
if [[ "$_AGY_PROFILE" == worker ]]; then
    # The directory the guarded tools run in, which the read rule names and
    # the worktree guard confines writes to. It has to be named: a
    # role-tagged launch that reaches this adapter without one would
    # otherwise lean on the sentinel-derived fallback in guard-worktree-paths.sh
    # for a runtime whose terminal sandbox is unavailable on the measured
    # hosts (#16157), so the launch refuses instead.
    _AGY_WORKTREE="${LOOM_WORKTREE_PATH:-}"
    if [[ -z "$_AGY_WORKTREE" ]]; then
        _agy_refuse "the worktree path" "LOOM_WORKTREE_PATH is unset" \
            "and a role '$_AGY_NAMED_ROLE' launch runs its writes and commands through the guarded MCP server in that directory alone" \
            'set LOOM_WORKTREE_PATH to the absolute path of the worktree this worker owns (.loom/scripts/worktree.sh <issue> creates it)'
    fi
    if [[ "$_AGY_WORKTREE" != /* ]]; then
        _agy_refuse "the worktree path" "'$_AGY_WORKTREE'" \
            'is relative, so the CLI, the guarded server and the worktree guard would each resolve it against a different directory' \
            'set LOOM_WORKTREE_PATH to the absolute path of the worktree this worker owns'
    fi
    _AGY_WORKTREE="$(cd "$_AGY_WORKTREE" 2>/dev/null && pwd -P)" || true
    if [[ -z "$_AGY_WORKTREE" || ! -d "$_AGY_WORKTREE" ]]; then
        _agy_refuse "the worktree path" "'${LOOM_WORKTREE_PATH:-}'" \
            'is not an existing directory the guarded tools can run in' \
            'create the worktree first (.loom/scripts/worktree.sh <issue>), then set LOOM_WORKTREE_PATH to its absolute path'
    fi
    if [[ "$_AGY_WORKTREE" =~ [[:cntrl:]] ]]; then
        _agy_refuse "the worktree path" "'$_AGY_WORKTREE'" \
            'contains a control character and cannot be written into the permission policy' \
            'use a worktree whose path has no control characters'
    fi
    if _agy_has_rule_metachar "$_AGY_WORKTREE"; then
        _agy_refuse "the worktree path" "'$_AGY_WORKTREE'" \
            'holds a character the read_file(<path>) rule cannot quote (* ? [ ] { } or a parenthesis), so the rule would not name this directory' \
            'use a worktree whose path has none of those characters'
    fi
    _AGY_ROOT="$(_agy_workspace_root)"
    if [[ "$_AGY_ROOT" != /* ]]; then
        _agy_refuse "the workspace root" "LOOM_WORKSPACE='$_AGY_ROOT'" \
            'is relative, so the guarded server could not anchor its policy hooks, roles and config' \
            'set LOOM_WORKSPACE to the absolute path of the workspace, or launch from inside it with LOOM_WORKSPACE unset'
    fi
    _AGY_ROOT="$(cd "$_AGY_ROOT" 2>/dev/null && pwd -P)" || true
    if [[ -z "$_AGY_ROOT" || ! -d "$_AGY_ROOT" ]]; then
        _agy_refuse "the workspace root" "'${LOOM_WORKSPACE:-}'" \
            'is not an existing directory the guarded server can be anchored to' \
            'set LOOM_WORKSPACE to the workspace root, or launch from inside it with LOOM_WORKSPACE unset'
    fi
    if [[ "$_AGY_ROOT" =~ [[:cntrl:]] || "$_AGY_WORKER_BIN" =~ [[:cntrl:]] \
        || "${LOOM_NATIVE_GUARD_DIR:-}" =~ [[:cntrl:]] || "${LOOM_DAEMON_SELF_BIN:-}" =~ [[:cntrl:]] ]]; then
        _agy_refuse "the server registration" "the workspace, daemon or guard path of this launch" \
            'contains a control character and cannot be written into mcp_config.json' \
            'launch with paths that have no control characters'
    fi
fi

# Minutes a per-launch HOME must have been abandoned before the launch-time
# sweep below will reclaim it.
AGY_HOME_MAX_AGE_MIN=1440

# _agy_pid_confirmed_gone <pid> -- exit 0 only when `kill -0` fails with ESRCH.
# A signalable pid is live, and EPERM (the pid was reused by another user's
# process) is NOT "gone", so the two have to be told apart; the C-locale text
# of the builtin's own error is the only way bash exposes errno.
_agy_pid_confirmed_gone() {
    local msg
    msg="$(LC_ALL=C kill -0 "$1" 2>&1 >/dev/null)" && return 1
    [[ "$msg" == *"No such process"* ]]
}

# _agy_sweep_stale_homes -- best-effort reclamation of per-launch HOMEs whose
# launch is over. It can never fail the launch, prints nothing, and costs one
# pass over the top level of TMPDIR. Every step is guarded by hand, because the
# caller invokes it inside `|| true`, which suspends `set -e` for the whole
# function.
_agy_sweep_stale_homes() {
    local root="${TMPDIR:-/tmp}" dir marker pid
    [[ -d "$root" ]] || return 0
    while IFS= read -r -d '' dir; do
        marker="$dir/.loom-pid"
        [[ -f "$marker" && -r "$marker" ]] || continue
        pid="$(head -c 32 "$marker" 2>/dev/null)" || continue
        [[ "$pid" =~ ^[1-9][0-9]*$ ]] || continue
        _agy_pid_confirmed_gone "$pid" || continue
        rm -rf -- "$dir" 2>/dev/null || true
    done < <(find "$root" -mindepth 1 -maxdepth 1 -name 'loom-agy-*' -type d \
        -uid "$EUID" -mmin +"$AGY_HOME_MAX_AGE_MIN" -print0 2>/dev/null)
    return 0
}

# Per-launch isolated HOME: outside every checkout, owner-only, never reused,
# and holding the settings file that selects the gemini provider -- so no
# cached login under the operator's real HOME can be picked up. Interactive
# launches still `exec` down the adapter chain, so HOME is NOT deleted at exit;
# what keeps it from accumulating across both launch modes is
# the sweep, run at the NEXT launch: it reclaims a same-owner `loom-agy-*`
# directory only once that directory is older than AGY_HOME_MAX_AGE_MIN and
# its `.loom-pid` marker names a process confirmed gone. Anything whose
# liveness is unknown is kept: a live launch, a missing/unreadable/malformed
# marker, and every HOME written before the marker existed (those stay with
# the host's own temp-dir policy, as before). Pid reuse only delays removal.
_agy_sweep_stale_homes >/dev/null 2>&1 || true
AGY_HOME="$(mktemp -d "${TMPDIR:-/tmp}/loom-agy-XXXXXX")"
chmod 700 "$AGY_HOME"
# The liveness marker the sweep reads. `$$` is the pid that exec's `agy`
# (interactive) or waits on it (headless): spawn-generic-launch.sh and
# spawn-generic.sh both `exec`, the `nice` re-exec included, so this pid lives
# exactly as long as the launch.
printf '%s\n' "$$" >"$AGY_HOME/.loom-pid"
chmod 600 "$AGY_HOME/.loom-pid"
AGY_SETTINGS="$AGY_HOME/settings.json"

_agy_json_string() {
    local s="$1"
    s="${s//\\/\\\\}"
    s="${s//\"/\\\"}"
    printf '%s' "$s"
}

# _agy_json_array <item>... — a JSON array of the items, each a quoted string.
_agy_json_array() {
    local out="[" item
    for item in "$@"; do
        [[ "$out" == "[" ]] || out+=", "
        out+="\"$(_agy_json_string "$item")\""
    done
    printf '%s' "$out]"
}

# _agy_json_object <key=value>... — a JSON object of string values.
_agy_json_object() {
    local out="{" pair
    for pair in "$@"; do
        [[ "$out" == "{" ]] || out+=", "
        out+="\"$(_agy_json_string "${pair%%=*}")\": \"$(_agy_json_string "${pair#*=}")\""
    done
    printf '%s' "$out}"
}

# The permission policy, by profile. Explicit rules beat every execution mode
# (deny > ask > allow), so the denials hold even if the binary resolves `auto`
# mode. Both profiles deny `write_file(*)` and `command(*)`, which cover
# workspace and non-workspace targets, inside and outside the terminal
# sandbox. The read-only profile adds `mcp(*)`; the worker profile instead
# allows exactly this launch's guarded server (`mcp(<server>/*)`), so no
# other MCP tool is admitted — and MUST NOT carry `mcp(*)`, which would beat
# that allow (#16157).
_AGY_MCP_SERVER=""
if [[ "$_AGY_PROFILE" == worker ]]; then
    # Per-launch, like Kimi's server name: repository content that named a
    # fixed server in a workspace-level config could shadow it for the next
    # launch, but cannot match this launch's random HOME directory.
    _AGY_MCP_SERVER="$(basename "$AGY_HOME")"
    if [[ ! "$_AGY_MCP_SERVER" =~ ^[A-Za-z0-9-]+$ ]]; then
        _agy_refuse "the MCP server name" "'$_AGY_MCP_SERVER'" \
            'is the per-launch HOME directory name, and is not a plain identifier the mcp(<server>/*) rule can name' \
            'launch with a TMPDIR under which mktemp -d gives plain directory names'
    fi
    _AGY_ALLOW=("read_file($_AGY_WORKTREE)" "mcp($_AGY_MCP_SERVER/*)")
    _AGY_DENY=("write_file(*)" "command(*)")
else
    _AGY_ALLOW=("read_file($AGY_WORKSPACE)")
    _AGY_DENY=("write_file(*)" "command(*)" "mcp(*)")
fi
printf '{"modelProvider": "gemini", "agentMode": "", "toolPermission": "request-review", "permissions": {"allow": %s, "deny": %s}}\n' \
    "$(_agy_json_array "${_AGY_ALLOW[@]}")" "$(_agy_json_array "${_AGY_DENY[@]}")" >"$AGY_SETTINGS"
chmod 600 "$AGY_SETTINGS"

# The same policy at the CLI's documented default settings location, so it
# holds whether or not the binary honours `--settings`.
mkdir -p "$AGY_HOME/.gemini/antigravity-cli"
chmod 700 "$AGY_HOME/.gemini" "$AGY_HOME/.gemini/antigravity-cli"
cp "$AGY_SETTINGS" "$AGY_HOME/.gemini/antigravity-cli/settings.json"
chmod 600 "$AGY_HOME/.gemini/antigravity-cli/settings.json"

# The guarded server of a worker-role launch, at the location `agy mcp add`
# records a server in (#16157): under the per-launch HOME, where the CLI
# reads it and repository content cannot reach it. `--settings` cannot carry
# it (the CLI rejects the key), and the file is never written for a read-only
# launch. The entry is the Kimi binding's shape: the daemon binary whose
# floor this launch already verified, `native-mcp --workspace <root> --cwd
# <worktree>`, the worktree as the server's own cwd, and the environment the
# server and its guard hooks read (the same values they would derive from
# --workspace, named so they hold even if the CLI hands its servers a
# scrubbed environment). No credential value is in it.
if [[ "$_AGY_PROFILE" == worker ]]; then
    _AGY_GUARD_DIR="${LOOM_NATIVE_GUARD_DIR:-}"
    if [[ -z "$_AGY_GUARD_DIR" ]]; then
        if [[ -d "$_AGY_ROOT/.loom/hooks" ]]; then
            _AGY_GUARD_DIR="$_AGY_ROOT/.loom/hooks"
        else
            _AGY_GUARD_DIR="$_AGY_ROOT/defaults/hooks"
        fi
    fi
    AGY_MCP_CONFIG="$AGY_HOME/.gemini/config/mcp_config.json"
    mkdir -p "$AGY_HOME/.gemini/config"
    chmod 700 "$AGY_HOME/.gemini/config"
    printf '{"mcpServers": {"%s": {"command": "%s", "args": %s, "cwd": "%s", "env": %s, "disabled": false}}}\n' \
        "$(_agy_json_string "$_AGY_MCP_SERVER")" \
        "$(_agy_json_string "$_AGY_WORKER_BIN")" \
        "$(_agy_json_array native-mcp --workspace "$_AGY_ROOT" --cwd "$_AGY_WORKTREE")" \
        "$(_agy_json_string "$_AGY_WORKTREE")" \
        "$(_agy_json_object \
            "LOOM_WORKSPACE=$_AGY_ROOT" \
            "LOOM_NATIVE_TOOL_BIN=$_AGY_WORKER_BIN" \
            "LOOM_NATIVE_GUARD_DIR=$_AGY_GUARD_DIR" \
            "LOOM_DAEMON_SELF_BIN=${LOOM_DAEMON_SELF_BIN:-$_AGY_WORKER_BIN}")" >"$AGY_MCP_CONFIG"
    chmod 600 "$AGY_MCP_CONFIG"
fi

# Guarded argv: the policy file, then containment (never agy's auto-approve
# flag), then the stream, then whatever survived screening, then the worker's
# own arguments.
# All of it travels as real argv elements: spawn-generic-launch.sh forwards
# `"$@"` verbatim ahead of the model and the prompt, whereas
# LOOM_GENERIC_EXTRA_ARGS is a space-delimited string it word-splits, so a
# per-launch HOME under a path containing a space (TMPDIR is
# operator-controlled) reached the CLI as a `--settings` value naming a
# nonexistent file (#16049). That channel is emptied here, which also keeps
# the raw, unscreened operator value from reaching it.
export LOOM_GENERIC_EXTRA_ARGS=""
export HOME="$AGY_HOME"

# _agy_has_prompt <arg>... -- status 0 when spawn-generic.sh will treat this
# invocation as headless (`HAS_PROMPT=true`), matching its option loop.
_agy_has_prompt() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            -p|--prompt|-p=*|--prompt=*)
                return 0
                ;;
            --effort)
                if [[ $# -ge 2 ]]; then shift 2; else shift; fi
                ;;
            --)
                return 1
                ;;
            *)
                shift
                ;;
        esac
    done
    return 1
}

# _agy_is_model_id <id> -- mirrors `agy_usage::is_model_id`: non-empty ASCII
# alphanumeric plus `.`, `-`, `_`, `/`.
_agy_is_model_id() {
    local LC_ALL=C
    [[ -n "$1" && "$1" =~ ^[A-Za-z0-9._/-]+$ ]]
}

# _agy_emit_resolved_model_alias -- inspect only this launch's private CLI log
# under $AGY_HOME and copy at most the first non-`{` line matching
# `model alias "<id>" resolved to "<id>"`, and print only the canonical alias
# statement rebuilt from the two validated IDs onto stderr -- never the log
# line itself, so private text before/after the alias on that line is dropped
# (never stdout; issue #16152, operator ruling 2026-12-02). Guarded
# end to end because the caller invokes it under `|| true`.
_agy_emit_resolved_model_alias() {
    local log_dir log_file line trimmed rest req res found=""
    for log_dir in "$AGY_HOME/.gemini/antigravity-cli/log" "$AGY_HOME/log"; do
        [[ -d "$log_dir" && ! -L "$log_dir" ]] || continue
        for log_file in "$log_dir"/cli-*.log; do
            [[ -f "$log_file" && ! -L "$log_file" && -r "$log_file" ]] || continue
            while IFS= read -r line || [[ -n "$line" ]]; do
                line="${line%$'\r'}"
                trimmed="${line#"${line%%[![:space:]]*}"}"
                [[ "$trimmed" != \{* && "$trimmed" == *'model alias "'* ]] || continue
                rest="${trimmed#*model alias \"}"
                [[ "$rest" == *'" resolved to "'* ]] || continue
                req="${rest%%\" resolved to \"*}"
                rest="${rest#*\" resolved to \"}"
                [[ "$rest" == *'"'* ]] || continue
                res="${rest%%\"*}"
                if _agy_is_model_id "$req" && _agy_is_model_id "$res"; then
                    found="model alias \"$req\" resolved to \"$res\""
                    break 3
                fi
            done <"$log_file" 2>/dev/null || continue
        done
    done
    if [[ -n "$found" ]]; then
        printf '%s\n' "$found" >&2 || true
    fi
    return 0
}

# Interactive launches (no -p/--prompt) and LOOM_GENERIC_NO_EXEC probes keep
# pid-preserving `exec`. Headless launches run spawn-generic-launch.sh as an
# unbuffered child (`# LOOM_CLI_START` streams live and `.loom-pid` stays alive
# for the whole run, `nice` re-exec included) so this launch's resolved
# model-alias line can be copied onto stderr afterwards without altering the
# child's exit code (#16152).
if [[ -n "${LOOM_GENERIC_NO_EXEC:-}" ]] || ! _agy_has_prompt ${_agy_kept[@]+"${_agy_kept[@]}"} "$@"; then
    exec "${_SCRIPT_DIR}/spawn-generic-launch.sh" agy \
        --settings "$AGY_SETTINGS" --sandbox --output-format stream-json ${_agy_kept[@]+"${_agy_kept[@]}"} "$@"
fi

set +e
"${_SCRIPT_DIR}/spawn-generic-launch.sh" agy \
    --settings "$AGY_SETTINGS" --sandbox --output-format stream-json ${_agy_kept[@]+"${_agy_kept[@]}"} "$@"
_agy_rc=$?
set -e

_agy_emit_resolved_model_alias || true
exit "$_agy_rc"

#!/usr/bin/env bash
# test-repo-root-alias.sh — the suite for lib/repo-root.sh's project-root rule.
#
# Part 1 (#12941): lib/loom-tools.sh is a working alias for lib/repo-root.sh —
# sourcing either defines _find_repo_root and run_loom_tool, under bash and zsh.
#
# Part 2 (#16397, parent #16387): _find_repo_root resolves the PROJECT root —
# $LOOM_PROJECT_ROOT, else the cwd's git root — independently of where the
# script (or this library) lives. It used to walk up from the script's own
# directory looking for .git/.loom, and the shipped sites derived their root
# from $SCRIPT_DIR (`git -C "$SCRIPT_DIR"`, `$SCRIPT_DIR/../..`). A linked
# install puts `.loom/scripts` (and `.loom/hooks`) behind a symlink into the
# Loom payload, so those derivations answered with the PAYLOAD — `git -C`
# follows the symlink even on a logical path, and a physically-resolved script
# path is inside the payload outright — and consumer scripts and guards then
# read the payload's labels, config and state instead of the consumer's own.
#
# Part 2 builds exactly that layout: an "install" git checkout OUTSIDE a
# consumer repo, carrying a defaults/ tree, a defaults/.loom marker and a
# .loom/config.json toggle, so a location-derived root WOULD have found
# something there — and runs representative scripts and guards through the
# symlinks from a consumer cwd.
#
# Usage:
#   ./.loom/scripts/tests/test-repo-root-alias.sh
#
# Exit 0 = all pass (the guard checks SKIP, counted as pass, without jq);
# 1 = at least one failure.
set -u

LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")/../lib" && pwd)"
SCRIPTS="$(cd "$LIB/.." && pwd)"
DEFAULTS="$(cd "$SCRIPTS/.." && pwd)"

FAILED=0
pass() { echo "  PASS: $1"; }
fail() { echo "  FAIL: $1"; FAILED=1; }
skip() { echo "  SKIP: $1"; }

# Physical spelling of a directory — `git rev-parse --show-toplevel` resolves
# symlinks, so every comparison against it uses this (macOS /tmp -> /private/tmp).
phys() { (cd "$1" && pwd -P); }

# ---------------------------------------------------------------------------
# Part 1 — the alias, and the resolver's contract, under bash and zsh
# ---------------------------------------------------------------------------
check_shell() {
    local sh="$1" file="$2" out
    command -v "$sh" >/dev/null 2>&1 || { skip "$sh not installed"; return; }
    out="$("$sh" -c '
        unset LOOM_PROJECT_ROOT GIT_DIR GIT_WORK_TREE
        source "$1" || exit 10
        type _find_repo_root >/dev/null 2>&1 || exit 11
        type run_loom_tool >/dev/null 2>&1 || exit 12

        # Tier 2: the cwd'"'"'s git root. A .loom directory is no longer a
        # root signal: the walk-up that honoured it is what returned the
        # install root in a linked layout, so it must NOT stop the answer at
        # $t/.loom/sub nor at $t/.loom.
        t="$(mktemp -d)"; git -C "$t" init -q; mkdir -p "$t/.loom/sub"
        out="$(cd "$t/.loom/sub" && _find_repo_root)" || exit 13
        [ "$out" = "$(cd "$t" && pwd -P)" ] || exit 13

        # Tier 1: $LOOM_PROJECT_ROOT wins over the cwd.
        out="$(cd "$t/.loom/sub" && LOOM_PROJECT_ROOT=/elsewhere/project _find_repo_root)" || exit 14
        [ "$out" = /elsewhere/project ] || exit 14
        out="$(LOOM_PROJECT_ROOT="$t/.loom" _find_repo_root)" || exit 14
        [ "$out" = "$t/.loom" ] || exit 14

        # Neither tier: not a git checkout, no env -> rc 1 and nothing on stdout.
        out="$(cd "$(mktemp -d)" && _find_repo_root)"; rc=$?
        [ "$rc" -eq 1 ] && [ -z "$out" ] || exit 15

        # The argument form is gone on purpose: a caller passing its script
        # directory must get the cwd'"'"'s answer, never a walk up from it.
        out="$(cd "$t/.loom/sub" && _find_repo_root "$t/.loom/sub")" || exit 16
        [ "$out" = "$(cd "$t" && pwd -P)" ] || exit 16

        msg="$( (run_loom_tool tokens) 2>&1 )"; rc=$?
        [ "$rc" -eq 1 ] || exit 17
        case "$msg" in *"loom-daemon tokens"*) ;; *) exit 18 ;; esac
        rm -rf "$t"
    ' _ "$LIB/$file" 2>&1)"
    local rc=$?
    if [[ $rc -eq 0 ]]; then pass "$sh: $file defines both functions and resolves the project root"; else fail "$sh sourcing $file failed (rc=$rc): $out"; fi
}

echo "Part 1: alias + resolver contract"
for sh in bash zsh; do
    for f in repo-root.sh loom-tools.sh; do
        check_shell "$sh" "$f"
    done
done

# ---------------------------------------------------------------------------
# Part 2 — linked layout: .loom/scripts and .loom/hooks symlinked out of the repo
# ---------------------------------------------------------------------------
echo "Part 2: linked install layout"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

INSTALL="$TMP/install"     # the Loom payload, as its own git checkout
CONSUMER="$TMP/consumer"   # the consuming repo
HOME_DIR="$TMP/home"
mkdir -p "$HOME_DIR"
git init -q "$INSTALL"
git init -q "$CONSUMER"
git -C "$CONSUMER" -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m init

# The payload: enough of defaults/ that the scripts and guards under test run
# from it unmodified, plus the markers a location-derived root would have
# latched onto (defaults/.loom) and the files it would have acted on.
mkdir -p "$INSTALL/defaults/scripts" "$INSTALL/defaults/hooks" \
         "$INSTALL/defaults/.loom" "$INSTALL/defaults/.github" "$INSTALL/.loom" "$INSTALL/.github"
cp -R "$SCRIPTS/lib" "$INSTALL/defaults/scripts/lib"
cp "$SCRIPTS/check-labels-drift.sh" "$SCRIPTS/clean.sh" "$INSTALL/defaults/scripts/"
cp "$DEFAULTS/hooks/guard-background-subagents.sh" \
   "$DEFAULTS/hooks/guard-loom-workflow.sh" \
   "$DEFAULTS/hooks/guard-worktree-paths.sh" \
   "$DEFAULTS/hooks/guard-destructive.sh" \
   "$DEFAULTS/hooks/guard-destructive-generic.sh" \
   "$INSTALL/defaults/hooks/"
cp -R "$DEFAULTS/roles" "$INSTALL/defaults/roles"
printf 'name: loom:install-only\n  color: "000000"\n' | tee "$INSTALL/defaults/.github/labels.yml" > "$INSTALL/.github/labels.yml"
# The payload's own toggle: a guard that resolved the payload would read this.
printf '%s\n' '{"guards":{"backgroundSubagents":false}}' > "$INSTALL/.loom/config.json"

# The consumer: committed directory symlinks into the payload, nothing else.
mkdir -p "$CONSUMER/.loom" "$CONSUMER/sub"
ln -s "$INSTALL/defaults/scripts" "$CONSUMER/.loom/scripts"
ln -s "$INSTALL/defaults/hooks" "$CONSUMER/.loom/hooks"

CONSUMER_P="$(phys "$CONSUMER")"
INSTALL_P="$(phys "$INSTALL")"
CLEAN_ENV=(env -i PATH="$PATH" HOME="$HOME_DIR")

# --- the resolver, sourced through the symlink, from a consumer cwd -----------
out="$(cd "$CONSUMER/sub" && source "$CONSUMER/.loom/scripts/lib/repo-root.sh" && _find_repo_root)" \
    && [[ "$out" == "$CONSUMER_P" ]] \
    && pass "resolver via the symlinked lib from a consumer subdir -> consumer root" \
    || fail "resolver via symlink: expected $CONSUMER_P, got '$out'"

out="$(cd "$INSTALL/defaults/scripts" && LOOM_PROJECT_ROOT="$CONSUMER" bash -c 'source ./lib/repo-root.sh && _find_repo_root')" \
    && [[ "$out" == "$CONSUMER" ]] \
    && pass "LOOM_PROJECT_ROOT wins even with the cwd inside the payload" \
    || fail "LOOM_PROJECT_ROOT from inside the payload: expected $CONSUMER, got '$out'"

# --- a script that used to derive ROOT from `git -C "$SCRIPT_DIR"` -----------
# With the payload's root it would have compared the payload's two labels.yml
# copies; with the consumer's root there is no defaults/ and it no-ops.
out="$(cd "$CONSUMER/sub" && "${CLEAN_ENV[@]}" bash "$CONSUMER/.loom/scripts/check-labels-drift.sh" 2>&1)"; rc=$?
if [[ $rc -eq 0 && "$out" == *"no defaults/ under $CONSUMER_P"* && "$out" != *"$INSTALL_P"* ]]; then
    pass "check-labels-drift.sh via the symlinked scripts dir resolves the consumer root"
else
    fail "check-labels-drift.sh via symlink (rc=$rc): $out"
fi

# --- a script that used to derive REPO_ROOT from `git -C "$SCRIPT_DIR"` ------
# clean.sh names the root it searched in its no-daemon refusal.
out="$(cd "$CONSUMER/sub" && env -i PATH="$(dirname "$(command -v git)"):/usr/bin:/bin" HOME="$TMP/emptyhome" bash "$CONSUMER/.loom/scripts/clean.sh" 2>&1)"; rc=$?
if [[ $rc -eq 1 && "$out" == *"then $CONSUMER_P/{loom-daemon/,}target/"* && "$out" != *"$INSTALL_P"* ]]; then
    pass "clean.sh via the symlinked scripts dir searches the consumer root"
else
    fail "clean.sh via symlink (rc=$rc): $out"
fi

# --- guards -------------------------------------------------------------------
if ! command -v jq >/dev/null 2>&1; then
    skip "jq not installed: guard checks need it to build hook payloads"
else
    # A Stop payload with one unresolved Task tool_use in a headless session
    # blocks unless the guard toggle is off (see test-guard-background-subagents.sh).
    printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"toolu_01","name":"Task","input":{}}]}}' > "$TMP/stop-transcript.jsonl"
    jq -n --arg t "$TMP/stop-transcript.jsonl" '{session_id:"t",transcript_path:$t,stop_hook_active:false}' > "$TMP/stop.json"
    jq -n --arg c "$CONSUMER/sub" '{tool_name:"Bash",tool_input:{command:"echo hi"},cwd:$c}' > "$TMP/bash.json"
    jq -n --arg c "$CONSUMER/sub" --arg f "$CONSUMER/sub/new.txt" '{tool_name:"Edit",tool_input:{file_path:$f},cwd:$c}' > "$TMP/edit.json"

    # guard-background-subagents.sh reads $MAIN_ROOT/.loom/config.json. The
    # payload carries the toggle OFF; the consumer does not (yet).
    out="$(cd "$CONSUMER/sub" && "${CLEAN_ENV[@]}" LOOM_SESSION_MODE=headless bash "$CONSUMER/.loom/hooks/guard-background-subagents.sh" < "$TMP/stop.json")"
    [[ "$out" == *'"decision": "block"'* ]] \
        && pass "guard-background-subagents.sh via the symlinked hooks dir ignores the payload's toggle" \
        || fail "guard-background-subagents.sh read the payload's toggle (expected block): '$out'"

    # Same hook, same toggle, but handed the payload root explicitly: env wins.
    out="$(cd "$CONSUMER/sub" && "${CLEAN_ENV[@]}" LOOM_SESSION_MODE=headless LOOM_PROJECT_ROOT="$INSTALL" bash "$CONSUMER/.loom/hooks/guard-background-subagents.sh" < "$TMP/stop.json")"
    [[ -z "$out" ]] \
        && pass "guard-background-subagents.sh honours LOOM_PROJECT_ROOT over the cwd" \
        || fail "guard-background-subagents.sh ignored LOOM_PROJECT_ROOT: '$out'"

    # The consumer's own toggle, now present, is the one that is read — also
    # when the hook runs from its PHYSICAL payload path (machine-level wiring
    # shape) with nothing but the cwd to go on.
    printf '%s\n' '{"guards":{"backgroundSubagents":false}}' > "$CONSUMER/.loom/config.json"
    out="$(cd "$CONSUMER/sub" && "${CLEAN_ENV[@]}" LOOM_SESSION_MODE=headless bash "$INSTALL/defaults/hooks/guard-background-subagents.sh" < "$TMP/stop.json")"
    [[ -z "$out" ]] \
        && pass "guard-background-subagents.sh from its physical payload path reads the consumer's toggle" \
        || fail "guard-background-subagents.sh via physical path missed the consumer's toggle: '$out'"

    # The two role-tool-policy callers pass `--workspace`. A stub daemon records
    # its argv; `command-analysis` answers "not a merge" so guard-loom-workflow.sh
    # reaches the role check (test-guard-secret-scan.sh's shape).
    STUB="$TMP/loom-daemon-stub"
    printf '#!/usr/bin/env bash\n[ "${1:-}" = command-analysis ] && exit 1\nprintf "%%s\\n" "$*" >> "%s/daemon-calls"\nexit 0\n' "$TMP" > "$STUB"
    chmod +x "$STUB"
    recorded_workspace() { grep '^role-tool-policy check ' "$TMP/daemon-calls" | sed -n 's/.*--workspace \([^ ]*\).*/\1/p' | sort -u; }

    for hook in guard-loom-workflow.sh guard-worktree-paths.sh; do
        payload="$TMP/bash.json"; [[ "$hook" == guard-worktree-paths.sh ]] && payload="$TMP/edit.json"
        : > "$TMP/daemon-calls"
        (cd "$CONSUMER/sub" && "${CLEAN_ENV[@]}" LOOM_ROLE=builder LOOM_DAEMON_SELF_BIN="$STUB" bash "$CONSUMER/.loom/hooks/$hook" < "$payload" >/dev/null)
        out="$(recorded_workspace)"
        [[ "$out" == "$CONSUMER_P" ]] \
            && pass "$hook via the symlinked hooks dir passes the consumer root as --workspace" \
            || fail "$hook --workspace: expected $CONSUMER_P, got '$out'"

        : > "$TMP/daemon-calls"
        (cd "$CONSUMER/sub" && "${CLEAN_ENV[@]}" LOOM_ROLE=builder LOOM_DAEMON_SELF_BIN="$STUB" bash "$INSTALL/defaults/hooks/$hook" < "$payload" >/dev/null)
        out="$(recorded_workspace)"
        [[ "$out" == "$CONSUMER_P" ]] \
            && pass "$hook from its physical payload path passes the consumer root as --workspace" \
            || fail "$hook via physical path --workspace: expected $CONSUMER_P, got '$out'"

        : > "$TMP/daemon-calls"
        (cd "$CONSUMER/sub" && "${CLEAN_ENV[@]}" LOOM_ROLE=builder LOOM_DAEMON_SELF_BIN="$STUB" LOOM_PROJECT_ROOT="$INSTALL" bash "$CONSUMER/.loom/hooks/$hook" < "$payload" >/dev/null)
        out="$(recorded_workspace)"
        [[ "$out" == "$INSTALL" ]] \
            && pass "$hook honours LOOM_PROJECT_ROOT as --workspace" \
            || fail "$hook --workspace with LOOM_PROJECT_ROOT: expected $INSTALL, got '$out'"
    done

    # guard-destructive.sh execs the consuming repo's canonical Repo-Skills
    # guard when it carries every probed marker, else its vendored sibling.
    # A fake canonical guard that satisfies the probes records which root's
    # copy was exec'd; the payload carries one throughout.
    fake_canonical() { # <root> <label>
        mkdir -p "$1/.claude/skills/repo/hooks"
        printf '#!/usr/bin/env bash\n# repo#29 worktree-write-confinement --comment|--search --arg|--argjson gh-comment-body-literal-at\nprintf "%%s\\n" "%s" >> "%s/canonical-calls"\nexit 0\n' \
            "$2" "$TMP" > "$1/.claude/skills/repo/hooks/guard-destructive.sh"
        chmod +x "$1/.claude/skills/repo/hooks/guard-destructive.sh"
    }
    run_dispatcher() { (cd "$CONSUMER/sub" && "${CLEAN_ENV[@]}" "$@" bash "$DISPATCHER" < "$TMP/bash.json" >/dev/null); }
    DISPATCHER="$CONSUMER/.loom/hooks/guard-destructive.sh"

    fake_canonical "$INSTALL" payload
    : > "$TMP/canonical-calls"; run_dispatcher
    [[ ! -s "$TMP/canonical-calls" ]] \
        && pass "guard-destructive.sh via the symlinked hooks dir does not exec the payload's canonical guard" \
        || fail "guard-destructive.sh exec'd the payload's canonical guard: '$(cat "$TMP/canonical-calls")'"

    fake_canonical "$CONSUMER" consumer
    : > "$TMP/canonical-calls"; run_dispatcher
    [[ "$(cat "$TMP/canonical-calls")" == consumer ]] \
        && pass "guard-destructive.sh execs the consumer's canonical guard" \
        || fail "guard-destructive.sh did not exec the consumer's canonical guard: '$(cat "$TMP/canonical-calls")'"

    DISPATCHER="$INSTALL/defaults/hooks/guard-destructive.sh"
    : > "$TMP/canonical-calls"; run_dispatcher
    [[ "$(cat "$TMP/canonical-calls")" == consumer ]] \
        && pass "guard-destructive.sh from its physical payload path execs the consumer's canonical guard" \
        || fail "guard-destructive.sh via physical path: '$(cat "$TMP/canonical-calls")'"

    rm -rf "$CONSUMER/.claude"
    : > "$TMP/canonical-calls"; run_dispatcher LOOM_PROJECT_ROOT="$INSTALL"
    [[ "$(cat "$TMP/canonical-calls")" == payload ]] \
        && pass "guard-destructive.sh honours LOOM_PROJECT_ROOT" \
        || fail "guard-destructive.sh ignored LOOM_PROJECT_ROOT: '$(cat "$TMP/canonical-calls")'"
fi

# --- edge: the cwd is inside a linked worktree --------------------------------
git -C "$CONSUMER" worktree add -q "$TMP/wt" -b linked-layout-wt
WT_P="$(phys "$TMP/wt")"
# _find_repo_root keeps show-toplevel semantics: ordinary scripts act on the
# worktree they run in. Only _find_guard_root (used by the guard hooks) resolves
# the MAIN checkout, because a worktree is agent-writable.
out="$(cd "$TMP/wt" && source "$CONSUMER/.loom/scripts/lib/repo-root.sh" && _find_repo_root)" \
    && [[ "$out" == "$WT_P" ]] \
    && pass "_find_repo_root inside a linked worktree -> that worktree's git root" \
    || fail "worktree cwd: expected $WT_P, got '$out'"

out="$(cd "$TMP/wt" && source "$CONSUMER/.loom/scripts/lib/repo-root.sh" && _find_guard_root)" \
    && [[ "$out" == "$CONSUMER_P" ]] \
    && pass "_find_guard_root inside a linked worktree -> the main checkout" \
    || fail "guard root from worktree: expected $CONSUMER_P, got '$out'"

out="$(cd "$TMP/wt" && LOOM_PROJECT_ROOT="$CONSUMER" bash -c 'source "$0" && _find_repo_root && _find_guard_root' "$CONSUMER/.loom/scripts/lib/repo-root.sh")" \
    && [[ "$out" == "$CONSUMER"$'\n'"$CONSUMER" ]] \
    && pass "cwd inside a linked worktree with LOOM_PROJECT_ROOT -> that root from both resolvers" \
    || fail "worktree cwd with LOOM_PROJECT_ROOT: expected $CONSUMER x2, got '$out'"

out="$(cd "$TMP/wt" && "${CLEAN_ENV[@]}" bash "$CONSUMER/.loom/scripts/check-labels-drift.sh" 2>&1)"; rc=$?
if [[ $rc -eq 0 && "$out" == *"no defaults/ under $WT_P"* && "$out" != *"$INSTALL_P"* ]]; then
    pass "a script run from a linked worktree resolves that worktree, never the payload"
else
    fail "check-labels-drift.sh from a worktree (rc=$rc): $out"
fi

# check-labels-drift.sh must examine the WORKTREE's labels: a drifted worktree
# fails, even though the main checkout (no defaults/) would report ok.
mkdir -p "$TMP/wt/.github" "$TMP/wt/defaults/.github"
printf 'name: loom:a\n  color: "000000"\n' > "$TMP/wt/.github/labels.yml"
printf 'name: loom:b\n  color: "111111"\n' > "$TMP/wt/defaults/.github/labels.yml"
out="$(cd "$TMP/wt" && "${CLEAN_ENV[@]}" bash "$CONSUMER/.loom/scripts/check-labels-drift.sh" 2>&1)"; rc=$?
if [[ $rc -ne 0 && "$out" != *"nothing to check"* ]]; then
    pass "check-labels-drift.sh in a worktree with drifted labels fails (not masked by the main checkout)"
else
    fail "check-labels-drift.sh missed worktree drift (rc=$rc): $out"
fi
rm -rf "$TMP/wt/.github" "$TMP/wt/defaults"

# --- security: files planted in a linked worktree are NOT used ----------------
# LOOM_PROJECT_ROOT unset (settings.json fallback / older consumer install).
# The worktree carries a replacement canonical guard and a toggle-off config.
if command -v jq >/dev/null 2>&1; then
    rm -rf "$CONSUMER/.claude" "$CONSUMER/.loom/config.json"
    fake_canonical "$TMP/wt" planted
    fake_canonical "$CONSUMER" consumer
    mkdir -p "$TMP/wt/.loom"
    printf '%s\n' '{"guards":{"backgroundSubagents":false}}' > "$TMP/wt/.loom/config.json"
    jq -n --arg c "$TMP/wt" '{tool_name:"Bash",tool_input:{command:"echo hi"},cwd:$c}' > "$TMP/wt-bash.json"

    : > "$TMP/canonical-calls"
    (cd "$TMP/wt" && "${CLEAN_ENV[@]}" bash "$CONSUMER/.loom/hooks/guard-destructive.sh" < "$TMP/wt-bash.json" >/dev/null)
    [[ "$(cat "$TMP/canonical-calls")" == consumer ]] \
        && pass "guard-destructive.sh in a linked worktree execs the main checkout's guard, not the planted one" \
        || fail "guard-destructive.sh used a planted worktree guard: '$(cat "$TMP/canonical-calls")'"

    out="$(cd "$TMP/wt" && "${CLEAN_ENV[@]}" LOOM_SESSION_MODE=headless bash "$CONSUMER/.loom/hooks/guard-background-subagents.sh" < "$TMP/stop.json")"
    [[ "$out" == *'"decision": "block"'* ]] \
        && pass "guard-background-subagents.sh in a linked worktree ignores the worktree's toggle" \
        || fail "guard-background-subagents.sh read the worktree's planted toggle: '$out'"
else
    skip "jq not installed: planted-worktree guard checks need it"
fi

git -C "$CONSUMER" worktree remove --force "$TMP/wt"

[[ $FAILED -eq 0 ]] && { echo "All tests passed"; exit 0; }
exit 1

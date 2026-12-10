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
# Part 3 (#16420, parent #16387): the same walk-up spelled straight from
# ${BASH_SOURCE[0]} — the last tier of three hooks' MAIN_ROOT and of the two
# spawn scripts' workspace, and worktree.sh's loom-tools backstop root. A last
# tier behind a cwd tier only answers from a non-git cwd, so Part 3 runs each
# site from one, by the payload's physical path.
# Part 4 (#17153): _find_workspace_root_from is the ONE `.loom`-directory walk
# (the opposite contract from _find_repo_root: here a `.loom` directory IS the
# root signal, plus a `.git`-file branch to the main checkout). Eleven entry
# points and lib/live-daemon-guard.sh used to carry private copies of it; this
# part pins the walk's fixture matrix, each call site's not-found shape, and
# that no private copy remains.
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

        # _find_workspace_root_from (#17153), the .loom-directory walk, is
        # defined here too: from the cwd, and from an explicit origin.
        type _find_workspace_root_from >/dev/null 2>&1 || exit 19
        out="$(cd "$t/.loom/sub" && _find_workspace_root_from)"; rc=$?
        [ "$rc" -eq 0 ] && [ "$out" = "$t" ] || exit 19
        out="$(cd "$(dirname "$t")" && _find_workspace_root_from "$t/.loom/sub")"; rc=$?
        [ "$rc" -eq 0 ] && [ "$out" = "$t" ] || exit 19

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

# ---------------------------------------------------------------------------
# Part 3 — the roots spelled from BASH_SOURCE (#16420)
# ---------------------------------------------------------------------------
# Part 2 covered roots derived from $SCRIPT_DIR. Six more shipped sites spelled
# the same walk-up straight from ${BASH_SOURCE[0]}: the last tier of the three
# hooks' MAIN_ROOT and of the two spawn scripts' workspace (each behind a
# cwd-based `git rev-parse --git-common-dir`), and the root worktree.sh hands
# its loom-tools backstop. (The seventh, locate-daemon-bin.sh's `self_root`, is
# deliberately script-relative and unchanged.) A last tier behind a cwd tier
# only answers when the cwd is NOT a git checkout, so each site runs from a
# non-git cwd, by the payload's PHYSICAL path — machine-level wiring — where
# the walk-up lands in the payload. In the three hooks even that did not reach
# it: `cd "$(git rev-parse --git-common-dir)/.."` is `cd "/.."` outside a repo,
# which SUCCEEDS as `/` (#7761), so MAIN_ROOT was `/`. The substitution is
# emptiness-tested first now, and the non-git cwd falls through to the resolver.
echo "Part 3: roots spelled from BASH_SOURCE (#16420)"

NOGIT="$TMP/nogit"
mkdir -p "$NOGIT"
NOGIT_P="$(phys "$NOGIT")"
cp "$DEFAULTS/hooks/skill-router.sh" "$DEFAULTS/hooks/methodology-inject.sh" "$INSTALL/defaults/hooks/"
cp "$SCRIPTS/spawn-claude.sh" "$SCRIPTS/spawn-codex.sh" "$SCRIPTS/worktree.sh" "$INSTALL/defaults/scripts/"
# What a payload-derived root would read, and where it would log. That nothing
# was WRITTEN under the payload is observable (#16394); every check re-asserts it.
mkdir -p "$INSTALL/.loom/config" "$INSTALL/.loom/context"
printf '%s\n' '{"routes":[{"pattern":"implement the new feature","agent":"/loom:payload-agent","description":"payload"}]}' > "$INSTALL/.loom/config/skill-routes.json"
printf '%s\n' 'PAYLOAD-CONTEXT' > "$INSTALL/.loom/context/universal.md"
payload_untouched() { [[ ! -e "$INSTALL/.loom/logs" ]]; }
via() { [[ "$1" == "$CONSUMER"/* ]] && echo "via the symlinked $2" || echo "from its physical payload path"; }

# --- UserPromptSubmit hooks: MAIN_ROOT's last tier ------------------------------
# A matching prompt with a session id: skill-router.sh answers with the route
# and leaves a per-session marker, methodology-inject.sh with universal.md and
# its own marker — each under whichever root MAIN_ROOT resolved.
run_prompt_hook() { # <hook> [VAR=value ...]; cwd = $NOGIT
    local hook="$1"
    shift
    (cd "$NOGIT" && "${CLEAN_ENV[@]}" "$@" bash "$hook" <<<'{"prompt":"please implement the new feature","session_id":"s1"}')
}

if command -v jq >/dev/null 2>&1; then
    rm -rf "$CONSUMER/.loom/config"
    out="$(run_prompt_hook "$INSTALL/defaults/hooks/skill-router.sh")"
    [[ -z "$out" ]] && payload_untouched \
        && pass "skill-router.sh from its physical payload path with a non-git cwd injects no payload route" \
        || fail "skill-router.sh read the payload's routes: '$out'"

    mkdir -p "$CONSUMER/.loom/config"
    printf '%s\n' '{"routes":[{"pattern":"implement the new feature","agent":"/loom:consumer-agent","description":"consumer"}]}' > "$CONSUMER/.loom/config/skill-routes.json"
    for hook in "$INSTALL/defaults/hooks/skill-router.sh" "$CONSUMER/.loom/hooks/skill-router.sh"; do
        rm -rf "$CONSUMER/.loom/logs" "$INSTALL/.loom/logs"
        out="$(run_prompt_hook "$hook" LOOM_PROJECT_ROOT="$CONSUMER")"
        [[ "$out" == *"/loom:consumer-agent"* && "$out" != *"payload-agent"* && -f "$CONSUMER/.loom/logs/skill-router-seen/s1" ]] && payload_untouched \
            && pass "skill-router.sh $(via "$hook" "hooks dir") with LOOM_PROJECT_ROOT routes by the consumer's table and marks the session there" \
            || fail "skill-router.sh $hook with LOOM_PROJECT_ROOT: '$out'"
    done

    mkdir -p "$NOGIT/.loom/config"
    printf '%s\n' '{"routes":[{"pattern":"implement the new feature","agent":"/loom:cwd-agent","description":"cwd"}]}' > "$NOGIT/.loom/config/skill-routes.json"
    out="$(run_prompt_hook "$INSTALL/defaults/hooks/skill-router.sh")"
    [[ "$out" == *"/loom:cwd-agent"* ]] && payload_untouched \
        && pass "skill-router.sh with a non-git cwd and no root env falls back to the cwd" \
        || fail "skill-router.sh cwd fallback: '$out'"

    out="$(run_prompt_hook "$INSTALL/defaults/hooks/methodology-inject.sh")"
    [[ -z "$out" ]] && payload_untouched \
        && pass "methodology-inject.sh from its physical payload path with a non-git cwd injects no payload context" \
        || fail "methodology-inject.sh injected the payload's context: '$out'"

    mkdir -p "$CONSUMER/.loom/context"
    printf '%s\n' 'CONSUMER-CONTEXT' > "$CONSUMER/.loom/context/universal.md"
    for hook in "$INSTALL/defaults/hooks/methodology-inject.sh" "$CONSUMER/.loom/hooks/methodology-inject.sh"; do
        rm -rf "$CONSUMER/.loom/logs" "$INSTALL/.loom/logs"
        out="$(run_prompt_hook "$hook" LOOM_PROJECT_ROOT="$CONSUMER")"
        [[ "$out" == *"CONSUMER-CONTEXT"* && "$out" != *"PAYLOAD-CONTEXT"* && -f "$CONSUMER/.loom/logs/methodology-inject-seen/s1" ]] && payload_untouched \
            && pass "methodology-inject.sh $(via "$hook" "hooks dir") with LOOM_PROJECT_ROOT injects the consumer's context and marks the session there" \
            || fail "methodology-inject.sh $hook with LOOM_PROJECT_ROOT: '$out'"
    done

    mkdir -p "$NOGIT/.loom/context"
    printf '%s\n' 'NOGIT-CONTEXT' > "$NOGIT/.loom/context/universal.md"
    out="$(run_prompt_hook "$INSTALL/defaults/hooks/methodology-inject.sh")"
    [[ "$out" == *"NOGIT-CONTEXT"* ]] && payload_untouched \
        && pass "methodology-inject.sh with a non-git cwd and no root env falls back to the cwd" \
        || fail "methodology-inject.sh cwd fallback: '$out'"

    # guard-worktree-paths.sh decides against MAIN_ROOT. Both roots carry a
    # managed worktree (a `.loom-managed` sentinel two levels under
    # `.loom/worktrees/`), so a target under the root the hook resolves is
    # denied — and the deny is logged under it — and any other target allowed.
    mkdir -p "$INSTALL/.loom/worktrees/issue-1" "$CONSUMER/.loom/worktrees/issue-1"
    : > "$INSTALL/.loom/worktrees/issue-1/.loom-managed"
    : > "$CONSUMER/.loom/worktrees/issue-1/.loom-managed"
    guard_edit() { # <hook> <target> [VAR=value ...]; cwd = $NOGIT
        local hook="$1" target="$2"
        shift 2
        jq -n --arg f "$target" --arg c "$NOGIT" '{tool_name:"Edit",tool_input:{file_path:$f},cwd:$c}' > "$TMP/p3-edit.json"
        (cd "$NOGIT" && "${CLEAN_ENV[@]}" "$@" bash "$hook" < "$TMP/p3-edit.json")
    }

    out="$(guard_edit "$INSTALL/defaults/hooks/guard-worktree-paths.sh" "$INSTALL/README.md")"
    [[ -z "$out" ]] && payload_untouched \
        && pass "guard-worktree-paths.sh from its physical payload path with a non-git cwd does not guard the payload's checkout" \
        || fail "guard-worktree-paths.sh took the payload for the main checkout: '$out'"

    for hook in "$INSTALL/defaults/hooks/guard-worktree-paths.sh" "$CONSUMER/.loom/hooks/guard-worktree-paths.sh"; do
        rm -rf "$CONSUMER/.loom/logs" "$INSTALL/.loom/logs"
        out="$(guard_edit "$hook" "$CONSUMER/README.md" LOOM_PROJECT_ROOT="$CONSUMER")"
        [[ "$out" == *"main repository checkout ('$CONSUMER_P')"* && -f "$CONSUMER/.loom/logs/hook-errors.log" ]] && payload_untouched \
            && pass "guard-worktree-paths.sh $(via "$hook" "hooks dir") with LOOM_PROJECT_ROOT guards the consumer's checkout and logs the deny there" \
            || fail "guard-worktree-paths.sh $hook with LOOM_PROJECT_ROOT: '$out'"
    done

    mkdir -p "$NOGIT/.loom/worktrees/issue-1"
    : > "$NOGIT/.loom/worktrees/issue-1/.loom-managed"
    out="$(guard_edit "$INSTALL/defaults/hooks/guard-worktree-paths.sh" "$NOGIT/README.md")"
    [[ "$out" == *"main repository checkout ('$NOGIT_P')"* ]] && payload_untouched \
        && pass "guard-worktree-paths.sh with a non-git cwd and no root env falls back to the cwd" \
        || fail "guard-worktree-paths.sh cwd fallback: '$out'"
else
    skip "jq not installed: the three hook checks need it to build hook payloads"
fi

# --- spawn-claude.sh / spawn-codex.sh: the workspace's last tier ----------------
# Neither script can run end-to-end here (the nice re-exec, CPU quota, container
# admission and token selection all need a built loom-daemon), so a DEBUG trap
# loaded through BASH_ENV stops the shell at the first simple command after
# $WORKSPACE is assigned, and prints it.
cat > "$TMP/stop-at-workspace.bash" <<'EOF'
trap 'if [[ -n "${WORKSPACE:-}" ]]; then printf "%s\n" "$WORKSPACE"; exit 0; fi' DEBUG
EOF
spawn_workspace() { # <script> [VAR=value ...] -> the workspace; cwd = $NOGIT
    local script="$1"
    shift
    (cd "$NOGIT" && "${CLEAN_ENV[@]}" BASH_ENV="$TMP/stop-at-workspace.bash" "$@" bash "$script")
}

for sp in spawn-claude.sh spawn-codex.sh; do
    out="$(spawn_workspace "$INSTALL/defaults/scripts/$sp")"; rc=$?
    [[ $rc -eq 0 && "$out" == "$NOGIT_P" ]] \
        && pass "$sp from its physical payload path with a non-git cwd falls back to the cwd" \
        || fail "$sp fallback: expected $NOGIT_P, got '$out' (rc=$rc)"

    out="$(spawn_workspace "$CONSUMER/.loom/scripts/$sp" LOOM_PROJECT_ROOT="$CONSUMER")"; rc=$?
    [[ $rc -eq 0 && "$out" == "$CONSUMER" ]] \
        && pass "$sp via the symlinked scripts dir with LOOM_PROJECT_ROOT resolves that root" \
        || fail "$sp with LOOM_PROJECT_ROOT: expected $CONSUMER, got '$out' (rc=$rc)"
done

# --- worktree.sh: the root handed to the loom-tools backstop -------------------
# A loom-tools "build" that records its argv: it answers `worktree-lock --help`,
# so the backstop accepts it, and refuses everything else, so `--sparse` stops
# at its gate (exit 2) before anything is created. One per root — the payload's
# is what a script-relative root would find. No installed loom-tools may come
# first: the root is loom_locate_tools_bin's LAST tier.
fake_tools() { # <root> <label>
    mkdir -p "$1/target/release"
    printf '#!/usr/bin/env bash\nprintf "%%s: %%s\\n" "%s" "${1:-}" >> "%s/tools-calls"\n[ "${1:-}" = worktree-lock ]\n' \
        "$2" "$TMP" > "$1/target/release/loom-tools"
    chmod +x "$1/target/release/loom-tools"
}
fake_tools "$CONSUMER_P" consumer
fake_tools "$INSTALL_P" payload
BARE_ENV=(env -i PATH="$(dirname "$(command -v git)"):/usr/bin:/bin" HOME="$TMP/emptyhome")
EXPECT_CALLS=$'consumer: worktree-lock\nconsumer: worktree-sparse'

: > "$TMP/tools-calls"
out="$(cd "$CONSUMER" && "${BARE_ENV[@]}" bash "$INSTALL/defaults/scripts/worktree.sh" 4242 --sparse README.md 2>&1)"; rc=$?
calls="$(cat "$TMP/tools-calls")"
[[ $rc -eq 2 && "$calls" == "$EXPECT_CALLS" ]] \
    && pass "worktree.sh from its physical payload path hands the backstop the consumer root, not the payload's build" \
    || fail "worktree.sh backstop (rc=$rc): calls='$calls', out='$out'"

: > "$TMP/tools-calls"
out="$(cd "$NOGIT" && "${BARE_ENV[@]}" LOOM_PROJECT_ROOT="$CONSUMER" bash "$CONSUMER/.loom/scripts/worktree.sh" 4242 --sparse README.md 2>&1)"; rc=$?
calls="$(cat "$TMP/tools-calls")"
[[ $rc -eq 2 && "$calls" == "$EXPECT_CALLS" ]] \
    && pass "worktree.sh via the symlinked scripts dir hands the backstop the LOOM_PROJECT_ROOT root" \
    || fail "worktree.sh backstop with LOOM_PROJECT_ROOT (rc=$rc): calls='$calls', out='$out'"

: > "$TMP/tools-calls"
out="$(cd "$NOGIT" && "${BARE_ENV[@]}" bash "$INSTALL/defaults/scripts/worktree.sh" 4242 --sparse README.md 2>&1)"; rc=$?
[[ $rc -eq 2 && ! -s "$TMP/tools-calls" && "$out" == *"no resolvable loom-daemon"* ]] \
    && pass "worktree.sh with a non-git cwd and no root env finds no build — not the payload's" \
    || fail "worktree.sh cwd fallback (rc=$rc): calls='$(cat "$TMP/tools-calls")', out='$out'"

# Part 4 (#17153) — _find_workspace_root_from: one body for the `.loom` walk
# ---------------------------------------------------------------------------
echo "Part 4: workspace-root walk (one shared body)"

# <cwd> -> the root the shared walk resolves from that cwd
ws_from_cwd() { ( cd "$1" && source "$LIB/repo-root.sh" && _find_workspace_root_from ); }

WS="$TMP/ws"                # a main checkout whose only marker is a bare .loom/
GIT_ONLY="$TMP/git-only"    # a .git directory and nothing else
LOOM_ONLY="$TMP/loom-only"  # a .loom directory, not a git checkout at all
mkdir -p "$WS/.loom" "$WS/a/b" "$GIT_ONLY/.git" "$GIT_ONLY/sub" "$LOOM_ONLY/.loom" "$LOOM_ONLY/sub"
git -C "$WS" init -q
git -C "$WS" -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m init
git -C "$WS" worktree add -q "$TMP/ws-wt" -b ws-wt
git init -q "$TMP/noloom"
git -C "$TMP/noloom" -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m init
git -C "$TMP/noloom" worktree add -q "$TMP/noloom-wt" -b noloom-wt
# A worktree `.git` FILE written by hand (the shape test-run-ci-suites-
# daemon-guard.sh section 8 drives), so the answer is an exact string.
PTR="$TMP/ptr/main"
mkdir -p "$PTR/.loom" "$PTR/.git/worktrees/x" "$TMP/ptr/wt"
echo "gitdir: $PTR/.git/worktrees/x" > "$TMP/ptr/wt/.git"
# An empty `.git` file: the private copies computed main_repo="." from it.
mkdir -p "$TMP/empty-git/sub"; : > "$TMP/empty-git/.git"

out="$(ws_from_cwd "$WS")" && [[ "$out" == "$WS" ]] \
    && pass "cwd at the checkout (bare .loom/) -> itself" \
    || fail "main checkout: expected $WS, got '$out'"
out="$(ws_from_cwd "$WS/a/b")" && [[ "$out" == "$WS" ]] \
    && pass "cwd two levels below -> the checkout above" \
    || fail "nested cwd: expected $WS, got '$out'"
out="$(ws_from_cwd "$LOOM_ONLY/sub")" && [[ "$out" == "$LOOM_ONLY" ]] \
    && pass "a .loom directory with no .git at all is a workspace root (the shape the suites build)" \
    || fail ".loom only: expected $LOOM_ONLY, got '$out'"
out="$(ws_from_cwd "$TMP/ws-wt")" \
    && [[ -f "$TMP/ws-wt/.git" && ! -e "$TMP/ws-wt/.loom" && -d "$out/.loom" && "$(phys "$out")" == "$(phys "$WS")" ]] \
    && pass "cwd in a linked worktree without .loom/ -> the MAIN checkout (.git-file branch)" \
    || fail "linked worktree: expected $WS, got '$out'"
out="$(ws_from_cwd "$TMP/ptr/wt")" && [[ "$out" == "$PTR" ]] \
    && pass "a hand-written gitdir: pointer -> that main checkout, spelled as written" \
    || fail "gitdir pointer: expected $PTR, got '$out'"
out="$(cd "$GIT_ONLY" && source "$LIB/repo-root.sh" && _find_workspace_root_from "$WS/a/b")" && [[ "$out" == "$WS" ]] \
    && pass "the <dir> argument is the walk origin, not the cwd" \
    || fail "explicit origin: expected $WS, got '$out'"

# Not found: rc 1 and NOTHING on stdout (the not-found shape is the caller's).
not_found() { # <label> <cwd>
    out="$(ws_from_cwd "$2")"; rc=$?
    if [[ $rc -eq 1 && -z "$out" ]]; then pass "$1 -> rc 1, no output"
    else fail "$1: expected rc 1 and empty output, got rc=$rc '$out'"; fi
}
not_found "a .git directory with no .loom/ above it" "$GIT_ONLY/sub"
not_found "a linked worktree whose MAIN checkout has no .loom/" "$TMP/noloom-wt"
not_found "an empty .git file" "$TMP/empty-git/sub"

# Each call site's not-found result is unchanged. `set -e` is the trap: a bare
# `REPO_ROOT=$(...)` would exit the six set -e entry points before their own
# "Not in a Loom workspace" message.
out="$(exec 2>&1; cd "$GIT_ONLY/sub" && set -eu && source "$LIB/repo-root.sh" && REPO_ROOT="$(_find_workspace_root_from || true)" && printf 'root=[%s] reached\n' "$REPO_ROOT")" \
    && [[ "$out" == "root=[] reached" ]] \
    && pass "under set -e, \$(... || true) yields an empty root, silently, and the script continues" \
    || fail "set -e call shape: got '$out'"
out="$(exec 2>&1; cd "$GIT_ONLY/sub" && source "$LIB/repo-root.sh" && REPO_ROOT="$(_find_workspace_root_from || echo "$PWD")" && printf '%s\n' "$REPO_ROOT")" \
    && [[ "$out" == "$GIT_ONLY/sub" ]] \
    && pass "the probe-tokens.sh shape falls back to \$PWD" \
    || fail "PWD fallback shape: expected $GIT_ONLY/sub, got '$out'"

# One body: no entry point carries a private copy of the walk any more, and
# each sources the library. The find_repo_root() definitions with OTHER
# contracts (nearest .git; nearest .loom/ with no .git-file branch) are not
# copies of this walk and are deliberately not listed.
REPO="$(cd "$DEFAULTS/.." && pwd)"
uses_shared_walk() { # <path>
    if grep -q -E '^(find_repo_root|guard_repo_root_from)\(\) \{' "$1"; then
        fail "$1 still defines a private copy of the walk"
    elif ! grep -q -E '^[[:space:]]*(source|\.) .*repo-root\.sh' "$1"; then
        fail "$1 does not source lib/repo-root.sh"
    else
        pass "${1#"$REPO"/} uses the shared walk"
    fi
}
for f in lib/live-daemon-guard.sh start-daemon.sh stop-daemon.sh probe-tokens.sh \
         cli/loom-daemon-stop.sh cli/loom-help.sh cli/loom-logs.sh cli/loom-start.sh \
         cli/loom-status.sh cli/loom-stop.sh cli/safehoused-service.sh; do
    uses_shared_walk "$SCRIPTS/$f"
done
# .loom/bin/loom sits one level above scripts/. install-loom.sh installs it as
# a copy of defaults/.loom/bin/loom, so a source checkout carries both and they
# must stay byte-identical; an installed tree carries only the installed one.
WRAPPERS=()
for w in "$DEFAULTS/.loom/bin/loom" "$REPO/.loom/bin/loom"; do
    [[ -f "$w" ]] && WRAPPERS+=("$w")
done
for w in ${WRAPPERS[@]+"${WRAPPERS[@]}"}; do uses_shared_walk "$w"; done
if [[ -f "$DEFAULTS/.loom/bin/loom" && -f "$REPO/.loom/bin/loom" ]]; then
    cmp -s "$DEFAULTS/.loom/bin/loom" "$REPO/.loom/bin/loom" \
        && pass "defaults/.loom/bin/loom and .loom/bin/loom are byte-identical" \
        || fail "defaults/.loom/bin/loom and .loom/bin/loom differ"
fi

# lib/live-daemon-guard.sh fails CLOSED without the walk. Its consumers are
# `set -uo` runners that read an empty `$(live_daemon_pidfiles_present)` as "no
# daemon" and RUN the host-mutating suites, so a missing — or stale, from an
# interrupted resync that writes live-daemon-guard.sh before repo-root.sh —
# sibling must stop them rather than silently drop the tier (#6386).
GUARD_SRC="$LIB/live-daemon-guard.sh"
mkdir -p "$TMP/guard-bare" "$TMP/guard-stale" "$TMP/empty-home"
cp "$GUARD_SRC" "$TMP/guard-bare/"
cp "$GUARD_SRC" "$TMP/guard-stale/"
printf '%s\n' '_find_repo_root() { :; }' > "$TMP/guard-stale/repo-root.sh"
guard_env=(REPO_ROOT="$WS" HOME="$TMP/empty-home" LOOM_PID_FILE= LOOM_WORKSPACE= LOOM_MACHINE_CHECKOUT= LOOM_CI_DAEMON_PIDFILE_CANDIDATES=)
for shape in guard-bare guard-stale; do
    out="$(cd "$TMP/$shape" && env "${guard_env[@]}" SCRIPT_DIR="$TMP/$shape" bash -c 'set -uo pipefail; source "$0"' "$TMP/$shape/live-daemon-guard.sh" 2>&1)"; rc=$?
    [[ $rc -eq 1 && "$out" == *"_find_workspace_root_from"* ]] \
        && pass "sourced with ${shape#guard-} repo-root.sh beside it, the guard lib exits 1 instead of running unarmed" \
        || fail "$shape: expected rc 1 naming _find_workspace_root_from, got rc=$rc '$out'"
done
out="$(cd "$TMP/ptr/wt" && env "${guard_env[@]}" SCRIPT_DIR="$GIT_ONLY" bash -c 'set -uo pipefail; source "$0" && live_daemon_pidfile_candidates' "$GUARD_SRC" 2>&1)" \
    && [[ "$out" == *"$PTR/.loom/.daemon.pid"* ]] \
    && pass "with the walk beside it, the guard's candidate list still carries the worktree -> main tier (#6420)" \
    || fail "guard candidates via the shared walk: got '$out'"

[[ $FAILED -eq 0 ]] && { echo "All tests passed"; exit 0; }
exit 1

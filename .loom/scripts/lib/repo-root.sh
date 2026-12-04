#!/bin/bash
# repo-root.sh - repo-root helper + retired-entry-point shim.
#
# Formerly loom-tools.sh in this directory (renamed in #12941 so the name no
# longer collides with the `loom-tools` executable); loom-tools.sh is now a thin
# alias that sources this file until Phase 4 of epic #12708.
#
# ZERO PYTHON as of epic #4081 Phase 4 (#4557).
#
# This library used to locate the Python `loom-tools` package (source checkout,
# `.venv/`, or a pip/pipx-installed console script) and dispatch into it via
# `run_loom_tool <cli> <module>` — an exec of `python3 -m loom_tools.<module>`
# with a PYTHONPATH pointing at `loom-tools/src`, falling back to an
# editable-install instruction when nothing was found.
#
# That Python package (`loom_tools`) is retired. Everything it provided is now either:
#   - a native `loom-daemon` subcommand (tokens, clean, cleanup, forge, claim,
#     checkpoint, agent-spawn, agent-wait, status, stats, usage, resolve-model,
#     validate-phase, recover-orphans, …) — the thin bash stubs for those live
#     in defaults/scripts/ and source lib/script-helper.sh, NOT this file; or
#   - deleted outright as a no-op / unreferenced module.
#
# The last surviving Python module, the opt-in `loom-search` semantic-search
# feature, was itself retired in #4970 (see defaults/docs/semantic-search.md)
# per the operator's RETIRE decision on #4608 — there is no Python left in
# this repo at all now.
#
# What is still live here: `_find_repo_root`, THE project-root resolver every
# shipped script and guard goes through (agent-spawn.sh, agent-wait.sh,
# spawn-worker.sh, lib/script-helper.sh, the guards, the clean/cleanup/…
# stubs). `run_loom_tool` survives only as a loud, non-silent failure shim so
# an out-of-tree script in a repo carrying an older Loom install gets an
# actionable "use loom-daemon <cmd>" message instead of an opaque
# `python3: No module named loom_tools`.
#
# See docs/adr/0013-loom-tools-python-retirement.md.

# _find_repo_root — echo the PROJECT root: the repo the caller is working in.
# Returns 1 with nothing on stdout when neither tier resolves, so the caller
# chooses its own fallback (every caller already has one).
#
# Resolution is independent of where this library, or the script that sourced
# it, lives. In a linked install `.loom/scripts` is a symlink into the
# machine's Loom payload, so a walk up from the script directory lands in the
# INSTALL and answers with it (#16397, parent #16387). One rule, two tiers:
#
#   1. $LOOM_PROJECT_ROOT — the worktree-aware workspace root the hook wiring
#      hands every hook (defaults/hooks/hook-wiring.sh, init/hook_wiring.rs).
#   2. `git rev-parse --show-toplevel` from the cwd — the caller's own git
#      root. Inside a linked worktree that is the worktree itself, which is
#      what a copy-mode install already yielded from `<worktree>/.loom/scripts/..`.
#
# Takes no argument on purpose: a caller that passes its own script directory
# is reintroducing the location-dependence this function exists to remove.
_find_repo_root() {
    if [[ -n "${LOOM_PROJECT_ROOT:-}" ]]; then
        echo "$LOOM_PROJECT_ROOT"
        return 0
    fi
    local root
    root="$(git rev-parse --show-toplevel 2>/dev/null)" || return 1
    [[ -n "$root" ]] || return 1
    echo "$root"
}

# _find_guard_root — echo the root a GUARD HOOK trusts. Same tier 1 as
# _find_repo_root, but tier 2 is the MAIN checkout (`git rev-parse
# --path-format=absolute --git-common-dir`, then its parent — the rule
# hook-wiring.sh uses), never the cwd's worktree. A linked worktree is
# agent-writable, so a guard resolving its replacement
# (`<root>/.claude/skills/repo/hooks/guard-destructive.sh`) or its toggles
# (`<root>/.loom/config.json`) from it would read files planted by the agent
# the guard constrains. Only guards call this; ordinary scripts keep
# _find_repo_root so they still act on the worktree they run in.
_find_guard_root() {
    if [[ -n "${LOOM_PROJECT_ROOT:-}" ]]; then
        echo "$LOOM_PROJECT_ROOT"
        return 0
    fi
    local common root
    common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || return 1
    [[ -n "$common" ]] || return 1
    root="$(cd "$common/.." 2>/dev/null && pwd -P)" || return 1
    [[ -n "$root" ]] || return 1
    echo "$root"
}

# Retired dispatcher. Prints a migration message and exits 1 — it never looks
# for, or runs, Python.
#
# Arguments (kept for signature compatibility with the pre-#4557 callers):
#   $1 - former CLI suffix (e.g. "tokens" for the old `loom-tokens`)
#   $2 - former Python module path (e.g. "tokens.cli"); unused
run_loom_tool() {
    local cli_name="${1:-}"

    echo "[ERROR] run_loom_tool is retired (epic #4081 Phase 4, #4557)." >&2
    echo "" >&2
    echo "The retired Python package 'loom_tools' no longer exists. Loom's orchestration" >&2
    echo "layer is the native 'loom-daemon' binary plus bash scripts." >&2
    echo "" >&2
    if [[ -n "$cli_name" ]]; then
        echo "  was:  loom-${cli_name} ..." >&2
        echo "  now:  loom-daemon ${cli_name} ...   (see 'loom-daemon --help')" >&2
    else
        echo "  Run 'loom-daemon --help' for the native subcommand list." >&2
    fi
    echo "" >&2
    echo "If stale 'loom-*' console scripts from an old editable install are still" >&2
    echo "on PATH, remove them — they shadow the real binary (incident #4079)." >&2
    echo "'.loom/scripts/cli/loom-daemon-update.sh' warns about them, and" >&2
    echo "'loom-daemon --version' reports which binary you actually have." >&2

    exit 1
}

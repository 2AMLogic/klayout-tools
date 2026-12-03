#!/usr/bin/env bash
# test-resync-pr-upstream-defects.sh - Behavioral coverage for issue #16050.
#
# THE FAILURE MODE THIS GUARDS AGAINST
#
# On 2026-11-28 the same `chore: resync installed Loom surfaces` content drew
# opposite Judge verdicts in three consumer repos. One run verified every
# copied file against the upstream release and approved. Two requested changes
# for defects INSIDE upstream-matching installed files; Doctor correctly
# refused to edit installed copies (the next resync reverts that), routed both
# PRs to the operator, and they sat there until they conflicted with main.
# Operator ruling (2026-11-29): a defect in a file that matches upstream does
# not block a resync PR -- it is filed on 2AMLogic/loom and the PR is approved.
#
# WHAT THIS SUITE DOES
#
# resync-pr-upstream-defects.md ships the `resync_pr_scope()` classifier once;
# judge.md and doctor.md only carry a load gate pointing at it (#16060: an
# always-loaded section is a tax on every dispatch). Deliberately not a
# prose-existence assertion: this suite
#   1. extracts the classifier from the shared file and RUNS it on fixture
#      change lists (hermetic git fixtures, no forge),
#   2. asserts the generated skill twin matches it and that neither role
#      carries a second copy, so the roles cannot drift apart again,
#   3. asserts the classifier's surface table has not drifted from
#      land-resync-commit.sh's is_resync_surface_path() -- the same parity the
#      Rust resync_surface_parity_tests.rs already holds between the two
#      scripts -- so a surface added to one is a visible drift, not a gap,
#   4. runs the REAL resync-installed.sh dry-run the role text prescribes, from
#      a linked worktree, pinning the flags: --output is what makes a dry-run
#      legal there (#4563 refuses the bare form); exit 0 is the byte-match
#      verdict, and on exit 2 the listed would-update/would-remove/blocked
#      lines decide, because a manifest prune alone also exits 2 (#16286),
#   5. runs the recipe's own step 2 and rm, verbatim, with its one named scratch
#      parent bound to a fresh directory and an empty TMPDIR to read back
#      (#16243): the parent is gone afterwards on either exit code, nothing
#      anonymous is left behind, and the printed rc is still the dry-run's.
#
#   6. (#16491) runs the settings.json proof for real: a modified
#      .claude/settings.json is MANAGED only when the release's own installer,
#      replayed on the diff base, reproduces it; paired faithful/mixed fixtures.
#
# Usage: ./.loom/scripts/tests/test-resync-pr-upstream-defects.sh

set -uo pipefail

TEST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPTS_DIR="$(cd "$TEST_DIR/.." && pwd)"

# Installed layout (.loom/scripts/tests -> two `..` to repo root) vs. this
# source repo (defaults/scripts/tests -> one `..`). Probe both (#6725).
if [[ -d "$SCRIPTS_DIR/../../.claude/commands/loom" ]]; then
    PROMPT_DIR="$(cd "$SCRIPTS_DIR/../../.claude/commands/loom" && pwd)"
    SKILLS_DIR="$(cd "$SCRIPTS_DIR/../../.agents/skills" && pwd)"
else
    PROMPT_DIR="$(cd "$SCRIPTS_DIR/../.claude/commands/loom" && pwd)"
    SKILLS_DIR="$(cd "$SCRIPTS_DIR/../.agents/skills" && pwd)"
fi
JUDGE_MD="$PROMPT_DIR/judge.md"
DOCTOR_MD="$PROMPT_DIR/doctor.md"
JUDGE_SKILL="$SKILLS_DIR/loom-judge/SKILL.md"
DOCTOR_SKILL="$SKILLS_DIR/loom-doctor/SKILL.md"
SHARED_MD="$PROMPT_DIR/resync-pr-upstream-defects.md"
SHARED_SKILL="$SKILLS_DIR/loom-resync-pr-upstream-defects/SKILL.md"
LAND_RESYNC="$SCRIPTS_DIR/land-resync-commit.sh"
RESYNC="$SCRIPTS_DIR/resync-installed.sh"

source "$TEST_DIR/lib/assert.sh"

for f in "$JUDGE_MD" "$DOCTOR_MD" "$JUDGE_SKILL" "$DOCTOR_SKILL" "$SHARED_MD" "$SHARED_SKILL" "$LAND_RESYNC" "$RESYNC"; do
    [[ -f "$f" ]] || { echo "FATAL: subject not found: $f" >&2; exit 1; }
done

JUDGE_SECTION='## Mechanical Resync PRs in a Consumer Repo (#16050)'
DOCTOR_SECTION='### Resync PR whose findings are all in upstream-matching files (#16050)'

# fence_with <file> <marker> -- the first ```bash fence in <file> that contains
# <marker>, verbatim. Empty when there is none.
fence_with() {
    awk -v m="$2" '
        !infence && /^```bash$/ { infence = 1; hit = 0; buf = ""; next }
        infence && /^```$/ { if (hit) { printf "%s", buf; exit }; infence = 0; next }
        infence { if (index($0, m)) hit = 1; buf = buf $0 "\n" }
    ' "$1"
}

# section_of <file> <header line> -- from the header line (exclusive) up to the
# next heading of the same or a higher level.
section_of() {
    awk -v h="$2" '
        !insec && $0 == h { insec = 1; next }
        insec && /^## / { exit }
        insec && h ~ /^### / && /^### / { exit }
        insec { print }
    ' "$1"
}

# =====================================================================
# 1. Extract the shipped classifier and run it
# =====================================================================
echo "classifier"
SHARED_FN="$(fence_with "$SHARED_MD" 'resync_pr_scope() {')"
if [[ -z "$SHARED_FN" ]]; then
    echo "FATAL: could not extract resync_pr_scope() from resync-pr-upstream-defects.md" >&2
    exit 1
fi
pass "extracted the shipped resync_pr_scope() fence from resync-pr-upstream-defects.md"
if ! bash -n <(printf '%s' "$SHARED_FN"); then
    echo "FATAL: the shipped resync_pr_scope() block is not valid bash" >&2
    exit 1
fi
pass "the shipped resync_pr_scope() block parses as bash"
# shellcheck disable=SC1090
eval "$SHARED_FN"

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/test-resync-pr.XXXXXX")"
# shellcheck disable=SC2329  # invoked indirectly via the EXIT trap below
cleanup() { rm -rf "$WORKDIR" 2>/dev/null || true; }
trap cleanup EXIT
export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.com
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.com

# A tree of the upstream release: what `tar -xz` of the Loom tarball gives
# you. defaults/roles/*.md are symlinks upstream, so the fixture mirrors that.
REL="$WORKDIR/release"
mkdir -p "$REL/defaults/hooks" "$REL/defaults/scripts/lib" "$REL/defaults/roles" \
         "$REL/defaults/docs" "$REL/defaults/.claude/commands/loom" \
         "$REL/defaults/.claude" "$REL/defaults/.github" "$REL/defaults/.agents/skills/loom-judge"
printf 'guard\n' > "$REL/defaults/hooks/guard.sh"
printf 'tool\n' > "$REL/defaults/scripts/tool.sh"
printf 'judge\n' > "$REL/defaults/.claude/commands/loom/judge.md"
ln -s ../.claude/commands/loom/judge.md "$REL/defaults/roles/judge.md"
printf 'skill\n' > "$REL/defaults/.agents/skills/loom-judge/SKILL.md"
printf 'doc\n' > "$REL/defaults/docs/d.md"
printf 'readme\n' > "$REL/defaults/.claude/README.md"
printf 'configuration\n' > "$REL/defaults/.github/CONFIGURATION.md"
printf '{}\n' > "$REL/defaults/pricing.json"
printf '# Retired payload files\nscripts/status.sh  # gone since v9\nhooks/old.sh\n' > "$REL/defaults/.loom-retired.list"

# The PR head: the directory the checked-out PR would be. .loom/resync-ignore
# is absent unless a case adds it.
HEADROOT="$WORKDIR/head"
mkdir -p "$HEADROOT/.loom"

# scope <head-root> <tsv> -- run the SHIPPED classifier over a change list
scope() { printf '%s\n' "$2" | resync_pr_scope "$REL" "$1"; }
# last <scope-output> -- the classifier's final verdict word (clean|dirty)
last() { printf '%s\n' "$1" | tail -n1 | cut -d= -f2; }
# cls_of <scope-output> <path> -- the class the classifier gave <path>
cls_of() { grep -F "	$2" <<<"$1" | head -n1 | cut -f1; }

CLEAN=$'modified\t.loom/hooks/guard.sh\nadded\t.loom/scripts/tool.sh\nremoved\t.loom/scripts/status.sh\nremoved\t.loom/hooks/old.sh\nmodified\t.loom/roles/judge.md\nadded\t.agents/skills/loom-judge/SKILL.md\nmodified\t.claude/README.md\nmodified\t.github/CONFIGURATION.md\nmodified\t.loom/install-metadata.json\nmodified\t.gitignore\nadded\t.loom/AGENTS.md\nmodified\t.loom/CLAUDE.md'
OUT="$(scope "$HEADROOT" "$CLEAN")"
assert_eq clean "$(last "$OUT")" "a faithful resync diff is clean"
assert_eq PAYLOAD "$(cls_of "$OUT" .loom/hooks/guard.sh)" "modified file with a defaults/ counterpart -> PAYLOAD"
assert_eq PAYLOAD "$(cls_of "$OUT" .loom/scripts/tool.sh)" "added file with a defaults/ counterpart -> PAYLOAD"
assert_eq PAYLOAD "$(cls_of "$OUT" .loom/scripts/status.sh)" "removal named in defaults/.loom-retired.list (scripts/ form) -> PAYLOAD"
assert_eq PAYLOAD "$(cls_of "$OUT" .loom/hooks/old.sh)" "removal named in defaults/.loom-retired.list (hooks/ form) -> PAYLOAD"
assert_eq PAYLOAD "$(cls_of "$OUT" .loom/roles/judge.md)" "a role file that is a symlink upstream resolves to its target -> PAYLOAD"
assert_eq PAYLOAD "$(cls_of "$OUT" .agents/skills/loom-judge/SKILL.md)" "generated skill copy -> PAYLOAD"
assert_eq PAYLOAD "$(cls_of "$OUT" .claude/README.md)" "single-file payload -> PAYLOAD"
assert_eq MANAGED "$(cls_of "$OUT" .loom/install-metadata.json)" "install metadata -> MANAGED (read by hand, not dirty)"
assert_eq MANAGED "$(cls_of "$OUT" .gitignore)" ".gitignore -> MANAGED (read by hand, not dirty)"
assert_eq MANAGED "$(cls_of "$OUT" .loom/AGENTS.md)" "the dated guide the payload resync renders from defaults/.loom/AGENTS.md -> MANAGED"

# One file added to an otherwise faithful diff: <status>\t<path>\t<expected class>.
echo "classifier refuses"
REFUSED=(
    $'added\t.loom/hooks/post-worktree.sh\tOFF_SURFACE'              # a hook Loom never ships: the repo's
    $'modified\t.loom/roles/custom-role.md\tOFF_SURFACE'              # a local-only role
    $'modified\t.claude/commands/repo/x.md\tOFF_SURFACE'              # Repo Skills, not Loom's
    $'modified\t.claude/skills/repo/hooks/guard-destructive.sh\tOFF_SURFACE'
    $'modified\t.agents/skills/repo/SKILL.md\tOFF_SURFACE'
    $'modified\t.claude/settings.json\tOFF_SURFACE'                   # repo-owned; with no diff base nothing proves it (#16491 pairs below)
    $'modified\tsrc/design.v\tOFF_SURFACE'
    $'modified\t.github/workflows/ci.yml\tOFF_SURFACE'
    $'added\t.loom/config.json\tREPO_OWNED'
    $'added\t.loom/resync-ignore\tREPO_OWNED'
    $'modified\t.loom/resync-pin-base\tREPO_OWNED'
    $'added\t.loom/credentials.md\tREPO_OWNED'
    $'modified\t.loom-local/local.json\tREPO_OWNED'
    $'renamed\t.loom/scripts/new.sh\tOFF_SURFACE'                     # a resync never renames or copies
    $'copied\t.claude/README.md\tOFF_SURFACE'
    $'changed\t.loom/hooks/guard.sh\tOFF_SURFACE'                     # a status the proof does not know
    $'removed\t.loom/hooks/post-worktree.sh\tOFF_SURFACE'             # a deletion that is not a listed retirement
    $'removed\t.gitignore\tOFF_SURFACE'
    $'removed\t.loom/scripts/tool.sh\tOFF_SURFACE'                    # still shipped upstream: not retired
    $'removed\t.loom/AGENTS.md\tOFF_SURFACE'                          # rendered by the resync, never removed by it
)
for case_line in "${REFUSED[@]}"; do
    tsv="${case_line%$'\t'*}" want="${case_line##*$'\t'}" path="${tsv#*$'\t'}"
    # A path appears once in a real change list; drop the clean-list row that
    # reuses this path so cls_of reads the case's own line.
    base="$(awk -F'\t' -v p="$path" '$2 != p' <<<"$CLEAN")"
    OUT="$(scope "$HEADROOT" "$base"$'\n'"$tsv")"
    assert_eq "$want" "$(cls_of "$OUT" "$path")" "$(printf '%s' "$tsv" | tr '\t' ' ') -> $want"
    assert_eq dirty "$(last "$OUT")" "$path makes the diff dirty"
done
# `.loom-local/*` is a pattern, never a glob of the caller's working directory:
# run from a directory that really has a populated .loom-local/ and the entry
# must still classify, not expand to those files.
mkdir -p "$WORKDIR/cwd/.loom-local"
printf '{}\n' > "$WORKDIR/cwd/.loom-local/local.json"
OUT="$(cd "$WORKDIR/cwd" && printf '%s\n' "$CLEAN"$'\nmodified\t.loom-local/anything.json' | resync_pr_scope "$REL" "$HEADROOT")"
assert_eq REPO_OWNED "$(cls_of "$OUT" .loom-local/anything.json)" "a .loom-local/ path is REPO_OWNED even when the cwd has a .loom-local/ to expand against"

# Fail closed on input it cannot read.
assert_eq dirty "$(last "$(printf '' | resync_pr_scope "$REL" "$HEADROOT")")" "empty change list -> dirty"
assert_eq dirty "$(last "$(printf '%s\n' .loom/hooks/guard.sh | resync_pr_scope "$REL" "$HEADROOT")")" "change list without a status column -> dirty"
assert_eq dirty "$(last "$(printf '%s\n' "$CLEAN" | resync_pr_scope "$WORKDIR/no-such-release" "$HEADROOT")")" "an unreadable release tree -> every file OFF_SURFACE -> dirty"

echo "pins are the repo's declaration, in either spelling (#6515)"
printf '# pins\n\ndocs/d.md\n' > "$HEADROOT/.loom/resync-ignore"
OUT="$(scope "$HEADROOT" "$CLEAN")"
assert_eq clean "$(last "$OUT")" "a pin for a file the diff does not touch stays clean"
printf '# pins\n\nhooks/guard.sh  # keep my local tweak\ndocs/d.md\n' > "$HEADROOT/.loom/resync-ignore"
OUT="$(scope "$HEADROOT" "$CLEAN")"
assert_eq REPO_OWNED "$(cls_of "$OUT" .loom/hooks/guard.sh)" ".loom/-relative pin, with a trailing comment -> REPO_OWNED"
assert_eq dirty "$(last "$OUT")" "a pinned file in the diff makes it dirty"
printf './.loom/hooks/guard.sh\n' > "$HEADROOT/.loom/resync-ignore"
assert_eq REPO_OWNED "$(cls_of "$(scope "$HEADROOT" "$CLEAN")" .loom/hooks/guard.sh)" "repo-relative ./ pin -> REPO_OWNED"
printf '.claude/README.md\n' > "$HEADROOT/.loom/resync-ignore"
assert_eq REPO_OWNED "$(cls_of "$(scope "$HEADROOT" "$CLEAN")" .claude/README.md)" "a pinned single-file payload -> REPO_OWNED (the resync skips it, so a change there is not its doing)"
printf '.gitignore\n' > "$HEADROOT/.loom/resync-ignore"
assert_eq REPO_OWNED "$(cls_of "$(scope "$HEADROOT" "$CLEAN")" .gitignore)" "a pinned MANAGED file -> REPO_OWNED"
rm -f "$HEADROOT/.loom/resync-ignore"

# =====================================================================
# 1b. A modified .claude/settings.json is MANAGED only as the installer's wiring
# =====================================================================
# #16491: the file is repo-owned and no byte-copy of a defaults/ file, so the
# classifier replays the RELEASE's ensure_project_hook_wiring on the diff
# base's copy and compares the whole result with the head's, as JSON. The
# faithful head here is produced by that same installer (what an applying
# resync writes); every mixed head differs from it by exactly one thing.
echo "settings.json hook wiring (#16491)"
PROV=""
for cand in "$SCRIPTS_DIR/../../scripts/install/provision-hooks.sh" "$SCRIPTS_DIR/../scripts/install/provision-hooks.sh"; do
    [[ -f "$cand" ]] && { PROV="$cand"; break; }
done
if [[ -z "$PROV" ]] || ! command -v jq >/dev/null 2>&1; then
    echo "  SKIP: needs scripts/install/provision-hooks.sh (source checkout only) and jq"
else
    REL6="$WORKDIR/release6"
    mkdir -p "$REL6/scripts/install" "$REL6/defaults/hooks"
    cp "$PROV" "$REL6/scripts/install/provision-hooks.sh"
    for h in guard-destructive.sh guard-worktree-paths.sh gh-front-env.sh hook-wiring.sh; do
        printf '#!/usr/bin/env bash\n# %s as released\n' "$h" > "$REL6/defaults/hooks/$h"
        chmod +x "$REL6/defaults/hooks/$h"
    done

    # The consumer: base = existing settings with the repo's own permission and
    # hook; head = the same checkout after the installer wired the hooks it holds.
    HP="$WORKDIR/hp"
    mkdir -p "$HP/.claude" "$HP/.loom/hooks"
    git -C "$HP" init -q -b main
    cat > "$HP/.claude/settings.json" <<'JSON'
{
  "permissions": { "allow": ["Bash(git status:*)"] },
  "hooks": {
    "PreToolUse": [
      { "matcher": "Bash", "hooks": [ { "type": "command", "command": "./repo-own-guard.sh" } ] }
    ]
  }
}
JSON
    git -C "$HP" add -A >/dev/null 2>&1
    git -C "$HP" commit -qm "base" >/dev/null 2>&1
    BASE="$(git -C "$HP" rev-parse HEAD)"
    for h in guard-destructive.sh guard-worktree-paths.sh gh-front-env.sh hook-wiring.sh; do
        cp -p "$REL6/defaults/hooks/$h" "$HP/.loom/hooks/$h"
    done
    ( source "$PROV" && ensure_project_hook_wiring "$HP" ) >/dev/null 2>&1
    git -C "$HP" add -A >/dev/null 2>&1
    git -C "$HP" commit -qm "chore: resync installed Loom surfaces" >/dev/null 2>&1

    SETLIST=$'modified\t.loom/hooks/guard-destructive.sh\nmodified\t.loom/hooks/hook-wiring.sh\nmodified\t.claude/settings.json\nmodified\t.loom/install-metadata.json'
    # sw <root> <list> [<base>] -- the shipped classifier over <list>; the base
    # defaults to the fixture's, and an explicit empty one is passed through.
    sw() { printf '%s\n' "$2" | resync_pr_scope "${4:-$REL6}" "$1" "${3-$BASE}"; }
    # variant <name> <jq-filter> -- a copy of the faithful head with its settings
    # run through <jq-filter>: one difference from what the installer wrote.
    variant() {
        rm -rf "$WORKDIR/hp-$1"; cp -a "$HP" "$WORKDIR/hp-$1"
        jq "$2" "$HP/.claude/settings.json" > "$WORKDIR/hp-$1/.claude/settings.json"
    }

    assert_contains "$(<"$HP/.claude/settings.json")" '.loom/hooks/guard-destructive.sh' "fixture: the installer wired the hooks the head carries"
    assert_contains "$(<"$HP/.claude/settings.json")" 'repo-own-guard.sh' "fixture: the consumer's own hook survived the wiring"
    assert_contains "$(<"$HP/.claude/settings.json")" 'Bash(git status:*)' "fixture: the consumer's own permission survived the wiring"
    BEFORE="$(git -C "$HP" status --short; find "$HP" -path "$HP/.git" -prune -o -type f -exec cksum {} + | sort)"

    OUT="$(sw "$HP" "$SETLIST")"
    assert_eq MANAGED "$(cls_of "$OUT" .claude/settings.json)" "faithful installer wiring over existing settings -> MANAGED"
    assert_eq clean "$(last "$OUT")" "a faithful resync diff with that settings change is clean"
    AFTER="$(git -C "$HP" status --short; find "$HP" -path "$HP/.git" -prune -o -type f -exec cksum {} + | sort)"
    assert_eq "$BEFORE" "$AFTER" "the proof leaves the PR head checkout untouched"
    assert_eq "" "$(git -C "$HP" status --short)" "and git sees no change in it"

    # Not semantic: key order. Semantic: array order.
    rm -rf "$WORKDIR/hp-keys"; cp -a "$HP" "$WORKDIR/hp-keys"
    jq -S . "$HP/.claude/settings.json" > "$WORKDIR/hp-keys/.claude/settings.json"
    assert_eq MANAGED "$(cls_of "$(sw "$WORKDIR/hp-keys" "$SETLIST")" .claude/settings.json)" "key order is not a difference"
    variant order '.hooks.PreToolUse |= reverse'
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$WORKDIR/hp-order" "$SETLIST")" .claude/settings.json)" "array order is a difference"

    # One extra thing each, against the faithful head: all dirty.
    variant perm '.permissions.allow += ["Bash(rm:*)"]'
    variant hook '.hooks.Notification = [{"matcher":"","hooks":[{"type":"command","command":"./extra.sh"}]}]'
    variant cmd '.hooks.PreToolUse |= map(.hooks |= map(if (.command | contains(".loom/hooks/guard-destructive.sh")) then .command += " --extra" else . end))'
    variant tmo '.hooks.SessionStart |= map(.hooks |= map(if has("timeout") then .timeout = 600 else . end))'
    variant dropped '.hooks.PreToolUse |= map(select(.hooks | all((.command | contains(".loom/hooks/guard-worktree-paths.sh")) | not)))'
    variant tmoless '.hooks.SessionStart |= map(.hooks |= map(del(.timeout)))'
    for v in perm hook cmd tmo dropped tmoless; do
        OUT="$(sw "$WORKDIR/hp-$v" "$SETLIST")"
        assert_eq OFF_SURFACE "$(cls_of "$OUT" .claude/settings.json)" "$v: settings differ from the installer's wiring -> OFF_SURFACE"
        assert_eq dirty "$(last "$OUT")" "$v: the diff is dirty"
    done
    assert_contains "$(<"$WORKDIR/hp-tmo/.claude/settings.json")" '"timeout": 600' "fixture: the timeout variant really changed a timeout"

    # A script the head wires but does not carry verbatim, or does not carry.
    rm -rf "$WORKDIR/hp-edited"; cp -a "$HP" "$WORKDIR/hp-edited"
    printf '# local edit\n' >> "$WORKDIR/hp-edited/.loom/hooks/guard-worktree-paths.sh"
    OUT="$(sw "$WORKDIR/hp-edited" "$SETLIST")"
    assert_eq OFF_SURFACE "$(cls_of "$OUT" .claude/settings.json)" "a wired script that differs from the release -> OFF_SURFACE"
    assert_eq dirty "$(last "$OUT")" "and the diff is dirty"
    rm -rf "$WORKDIR/hp-gone"; cp -a "$HP" "$WORKDIR/hp-gone"
    rm -f "$WORKDIR/hp-gone/.loom/hooks/guard-worktree-paths.sh"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$WORKDIR/hp-gone" "$SETLIST")" .claude/settings.json)" "a wired script the head does not carry -> OFF_SURFACE"
    rm -rf "$WORKDIR/hp-launcher"; cp -a "$HP" "$WORKDIR/hp-launcher"
    printf '# local edit\n' >> "$WORKDIR/hp-launcher/.loom/hooks/hook-wiring.sh"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$WORKDIR/hp-launcher" "$SETLIST")" .claude/settings.json)" "a launcher that differs from the release -> OFF_SURFACE"
    rm -rf "$WORKDIR/hp-launcher-link"; cp -a "$HP" "$WORKDIR/hp-launcher-link"
    rm -f "$WORKDIR/hp-launcher-link/.loom/hooks/hook-wiring.sh"
    ln -s "$REL6/defaults/hooks/hook-wiring.sh" "$WORKDIR/hp-launcher-link/.loom/hooks/hook-wiring.sh"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$WORKDIR/hp-launcher-link" "$SETLIST")" .claude/settings.json)" "a symlinked launcher is not a regular file -> OFF_SURFACE"
    rm -rf "$WORKDIR/hp-nolauncher"; cp -a "$HP" "$WORKDIR/hp-nolauncher"
    rm -f "$WORKDIR/hp-nolauncher/.loom/hooks/hook-wiring.sh"
    assert_eq MANAGED "$(cls_of "$(sw "$WORKDIR/hp-nolauncher" "$SETLIST")" .claude/settings.json)" "an absent launcher is allowed (entries then run their scripts directly)"

    # Inputs it cannot read or parse.
    rm -rf "$WORKDIR/hp-bad"; cp -a "$HP" "$WORKDIR/hp-bad"
    printf '{ "hooks": ' > "$WORKDIR/hp-bad/.claude/settings.json"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$WORKDIR/hp-bad" "$SETLIST")" .claude/settings.json)" "invalid JSON at the head -> OFF_SURFACE"
    printf '[]\n' > "$WORKDIR/hp-bad/.claude/settings.json"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$WORKDIR/hp-bad" "$SETLIST")" .claude/settings.json)" "a head that is not a JSON object -> OFF_SURFACE"
    rm -f "$WORKDIR/hp-bad/.claude/settings.json"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$WORKDIR/hp-bad" "$SETLIST")" .claude/settings.json)" "settings unreadable at the head -> OFF_SURFACE"
    rm -rf "$WORKDIR/hp-link"; cp -a "$HP" "$WORKDIR/hp-link"
    mv "$WORKDIR/hp-link/.claude/settings.json" "$WORKDIR/hp-link/real.json"
    ln -s ../real.json "$WORKDIR/hp-link/.claude/settings.json"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$WORKDIR/hp-link" "$SETLIST")" .claude/settings.json)" "a symlinked settings file -> OFF_SURFACE"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$HP" "$SETLIST" "")" .claude/settings.json)" "no diff base given -> OFF_SURFACE"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$HP" "$SETLIST" "$(printf '0%.0s' {1..40})")" .claude/settings.json)" "a diff base the checkout does not have -> OFF_SURFACE"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$HP" "$SETLIST" "${BASE:0:12}")" .claude/settings.json)" "an abbreviated diff base is not a commit id -> OFF_SURFACE"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$HP" "$SETLIST" "--help")" .claude/settings.json)" "an option-shaped diff base -> OFF_SURFACE"
    rm -rf "$WORKDIR/hp-nobase"; cp -a "$HP" "$WORKDIR/hp-nobase"
    git -C "$WORKDIR/hp-nobase" rm -q --cached .claude/settings.json >/dev/null 2>&1
    git -C "$WORKDIR/hp-nobase" commit -qm "no settings" >/dev/null 2>&1
    NOBASE="$(git -C "$WORKDIR/hp-nobase" rev-parse HEAD)"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$WORKDIR/hp-nobase" "$SETLIST" "$NOBASE")" .claude/settings.json)" "settings absent at the diff base -> OFF_SURFACE"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$HP" "$SETLIST" "$BASE" "$WORKDIR/no-such-release")" .claude/settings.json)" "an unreadable release tree -> OFF_SURFACE"
    mkdir -p "$WORKDIR/release6-nolib/defaults/hooks"
    cp -p "$REL6"/defaults/hooks/* "$WORKDIR/release6-nolib/defaults/hooks/"
    assert_eq OFF_SURFACE "$(cls_of "$(sw "$HP" "$SETLIST" "$BASE" "$WORKDIR/release6-nolib")" .claude/settings.json)" "a release without the installer -> OFF_SURFACE"

    # The exception is for a MODIFIED settings file only.
    for st in added removed renamed copied changed; do
        OUT="$(sw "$HP" "${SETLIST/modified$'\t'.claude\/settings.json/$st$'\t'.claude/settings.json}")"
        assert_eq OFF_SURFACE "$(cls_of "$OUT" .claude/settings.json)" "settings.json $st -> OFF_SURFACE (outside the modified-file exception)"
        assert_eq dirty "$(last "$OUT")" "settings.json $st makes the diff dirty"
    done

    # A pin is the repo's declaration: it wins over the proof, in either spelling.
    mkdir -p "$WORKDIR/hp-pin"; cp -a "$HP/." "$WORKDIR/hp-pin/"
    for pin in .claude/settings.json settings.json; do
        printf '%s\n' "$pin" > "$WORKDIR/hp-pin/.loom/resync-ignore"
        OUT="$(sw "$WORKDIR/hp-pin" "$SETLIST")"
        assert_eq REPO_OWNED "$(cls_of "$OUT" .claude/settings.json)" "a pin ($pin) on the settings file -> REPO_OWNED"
        assert_eq dirty "$(last "$OUT")" "and the diff is dirty"
    done

    # Everything else a resync touches is unaffected by the exception.
    OUT="$(sw "$HP" "$SETLIST"$'\nmodified\t.claude/commands/repo/x.md')"
    assert_eq dirty "$(last "$OUT")" "a repo-owned file beside a faithful settings change still makes the diff dirty"
    assert_eq MANAGED "$(cls_of "$OUT" .claude/settings.json)" "and the settings file keeps its own class"
fi

# =====================================================================
# 2. The two role copies, and the two skill twins, are the same code
# =====================================================================
echo "mirrors"
assert_eq "$SHARED_FN" "$(fence_with "$SHARED_SKILL" 'resync_pr_scope() {')" "the shared skill twin carries the same classifier"
assert_eq "" "$(fence_with "$JUDGE_MD" 'resync_pr_scope() {')$(fence_with "$DOCTOR_MD" 'resync_pr_scope() {')" "judge.md and doctor.md carry no copy of the classifier (one source, load-gated)"

# =====================================================================
# 3. Surface parity with land-resync-commit.sh
# =====================================================================
echo "surface parity"
# table_patterns <fn-src> -- every path pattern the classifier accepts as
# resync output, read from its own table lines.
table_patterns() {
    local map managed e
    map="$(sed -n "s/^  local map='\(.*\)'$/\1/p" <<<"$1")"
    managed="$(sed -n "s/^  local managed='\(.*\)'$/\1/p" <<<"$1")"
    if [[ -z "$map" || -z "$managed" ]]; then echo "FATAL: classifier table lines not found" >&2; return 1; fi
    {
        for e in $map; do e="${e%%:*}"; [[ "$e" == */ ]] && e="$e*"; printf '%s\n' "$e"; done
        # shellcheck disable=SC2086  # word-split the table on purpose
        printf '%s\n' $managed
    } | sort -u
}
# The first case arm of is_resync_surface_path(), as the Rust parity test
# reads it: one pattern list, `\`-continued, up to the `)` that closes it.
land_patterns() {
    awk '
        /^is_resync_surface_path\(\) \{$/ { infn = 1; next }
        infn && /^}/ { exit }
        infn && !incase && /case .* in$/ { incase = 1; next }
        incase {
            sub(/\\$/, "")
            if (index($0, ")")) { print substr($0, 1, index($0, ")") - 1); exit }
            print
        }' "$LAND_RESYNC" | tr '|' '\n' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | grep -v '^$' | sort -u
}
TABLE="$(table_patterns "$SHARED_FN")" || exit 1
LAND="$(land_patterns)"
[[ -n "$LAND" ]] || { echo "FATAL: could not read is_resync_surface_path() from $LAND_RESYNC" >&2; exit 1; }
# Two paths are resync output that land-resync-commit.sh's list does not name,
# each for a documented reason: package.json is resync-installed.sh's #4285
# field edit, and .loom/AGENTS.md is the dated guide the daemon's payload
# resync renders (Rule::DatedGuide), which the script only creates when
# absent. Everything else must agree with land's list exactly.
EXTRAS=$'package.json\n.loom/AGENTS.md'
assert_eq "$LAND" "$(grep -vxF -f <(printf '%s\n' "$EXTRAS") <<<"$TABLE")" "the classifier's surface table mirrors is_resync_surface_path() exactly"
assert_eq "$(sort <<<"$EXTRAS")" "$(grep -xF -f <(printf '%s\n' "$EXTRAS") <<<"$TABLE" | sort)" "the classifier also knows the two paths only resync-installed.sh / the payload resync write"

# =====================================================================
# 4. The prose: each role carries the rule once, with its dispositions
# =====================================================================
echo "prose"
# flat <text> -- newlines folded to single spaces, so a prose assertion holds
# however the paragraph is re-wrapped (code fences are compared verbatim
# elsewhere, never flattened).
flat() { tr '\n' ' ' <<<"$1" | tr -s ' '; }
SEC="$(flat "$(cat "$SHARED_MD")")"
SSEC="$(flat "$(cat "$SHARED_SKILL")")"
JGATE="$(flat "$(section_of "$JUDGE_MD" "$JUDGE_SECTION")")"
DGATE="$(flat "$(section_of "$DOCTOR_MD" "$DOCTOR_SECTION")")"
JSGATE="$(flat "$(section_of "$JUDGE_SKILL" "$JUDGE_SECTION")")"
DSGATE="$(flat "$(section_of "$DOCTOR_SKILL" "$DOCTOR_SECTION")")"
[[ -n "$JGATE" ]] || { echo "FATAL: judge.md lacks '$JUDGE_SECTION'" >&2; exit 1; }
[[ -n "$DGATE" ]] || { echo "FATAL: doctor.md lacks '$DOCTOR_SECTION'" >&2; exit 1; }
pass "judge.md and doctor.md each carry their load gate"
assert_eq 1 "$(grep -cF "$JUDGE_SECTION" "$JUDGE_MD")" "the Judge gate appears once in judge.md"
assert_eq 1 "$(grep -cF "$DOCTOR_SECTION" "$DOCTOR_MD")" "the Doctor gate appears once in doctor.md"
for g in "$JGATE" "$DGATE" "$JSGATE" "$DSGATE"; do
    assert_contains "$g" '`resync-pr-upstream-defects.md`' "each gate row names the shared file"
    assert_contains "$g" 'chore: resync installed Loom surfaces' "each gate carries the title trigger"
done
# The gates stay small: the body lives in the shared file, not in the roles.
JUDGE_GATE_LINES=$(wc -l <<<"$(section_of "$JUDGE_MD" "$JUDGE_SECTION")")
assert_eq yes "$( ((JUDGE_GATE_LINES <= 12)) && echo yes || echo no )" "the Judge gate stays a few lines (load-gated, not always-loaded)"
DOCTOR_GATE_LINES=$(wc -l <<<"$(section_of "$DOCTOR_MD" "$DOCTOR_SECTION")")
assert_eq yes "$( ((DOCTOR_GATE_LINES <= 12)) && echo yes || echo no )" "the Doctor gate stays a few lines (load-gated, not always-loaded)"
assert_eq 1 "$(grep -c '^\*\*Load when\*\*' "$SHARED_MD")" "the shared file states its load trigger once"
assert_eq 1 "$(grep -cF '## Judge: approve' "$SHARED_MD")" "the shared file has one Judge disposition"
assert_eq 1 "$(grep -cF '## Doctor: hand back with no push' "$SHARED_MD")" "the shared file has one Doctor disposition"

for needle in 'RESYNC_PR_SCOPE=clean' 'repo-owned-files.md' '2AMLogic/loom' \
              'gh issue list -R 2AMLogic/loom --state all --search' \
              'create-issue.sh --repo 2AMLogic/loom --label loom:triage' \
              'no linked issue: intentional' '--reviews-reconciled' '--overrules-prior' \
              'doctor-handback' 'disputed' 'Do not route it to the operator' 'never pin the file' \
              'would prune manifest entry' 'ensure_project_hook_wiring' 'DIFF_BASE' \
              'An added, removed or renamed settings file never qualifies'; do
    assert_contains "$SEC" "$needle" "resync-pr-upstream-defects.md: $needle"
    assert_contains "$SSEC" "$needle" "shared skill twin: $needle"
done
# The dry-run command the roles are told to run carries the flags part 5 pins.
JCMD="$(fence_with "$SHARED_MD" 'resync-installed.sh --dry-run')"
[[ -n "$JCMD" ]] || { echo "FATAL: the shared file does not prescribe the resync-installed.sh dry-run" >&2; exit 1; }
assert_contains "$JCMD" 'resync-installed.sh --dry-run --output' "prescribes --dry-run --output (the only form legal from a linked worktree)"
assert_contains "$JCMD" '--source "$REL"' "prescribes --source naming the release"
assert_contains "$JCMD" ".[] | [.status, .filename] | @tsv" "feeds the classifier status+path from the paginated files endpoint"
assert_contains "$JCMD" '--paginate' "fetches every page of the changed-file list"
assert_contains "$JCMD" 'repos/2AMLogic/loom/compare/main...$LOOM_COMMIT' "proves the release is in upstream main history"
assert_contains "$JCMD" 'resync_pr_scope "$REL" . "$DIFF_BASE"' "hands the classifier the PR's diff base (#16491)"
assert_contains "$JCMD" '.merge_base_commit.sha' "takes the diff base as the merge base the file list is measured from"
assert_contains "$JCMD" "repos/2AMLogic/loom/tarball/\$LOOM_COMMIT" "takes the release tree at the PR's own loom_commit"
# One named scratch parent, removed after the dry-run (#16243: the release tree
# is ~92 MB and a shared dispatch worker's TMPDIR is never swept between
# sessions). Its removal and the rc it prints are run for real in part 5.
assert_contains "$JCMD" 'SCRATCH=$(mktemp -d)' "names the one scratch parent, so the recipe can remove it"
assert_contains "$JCMD" 'tar -xz -C "$SCRATCH"' "extracts the release under the scratch parent"
assert_contains "$JCMD" '"$SCRATCH"/*/' "re-points REL at the extracted tree without losing the parent"
assert_contains "$JCMD" 'resync-installed.sh --dry-run --output "$SCRATCH/staging" --source "$REL"' "stages the dry-run under the scratch parent"
assert_contains "$JCMD" 'rm -rf "$SCRATCH"' "removes the scratch parent"
assert_not_contains "$JCMD" '"$(mktemp -d)' "every scratch directory the recipe creates is named (SCRATCH), so each can be removed"
assert_eq "$JCMD" "$(fence_with "$SHARED_SKILL" 'resync-installed.sh --dry-run')" "the shared skill twin prescribes the same dry-run"
pass "the shared file pins the dry-run flags"

# =====================================================================
# 5. The REAL resync-installed.sh dry-run, from a linked worktree
# =====================================================================
echo "dry-run flags"
# A consumer repo whose main is one release behind, and a linked worktree at
# the PR head (what pr-worktree.sh gives a Judge or Doctor). The release tree
# here is deliberately minimal: only the two surfaces the consumer carries,
# so the exit code below is about those files and nothing else.
REL5="$WORKDIR/release5"
mkdir -p "$REL5/defaults/hooks" "$REL5/defaults/scripts"
printf 'guard\n' > "$REL5/defaults/hooks/guard.sh"
printf 'tool\n' > "$REL5/defaults/scripts/tool.sh"
CONS="$WORKDIR/consumer"
mkdir -p "$CONS/.loom/hooks" "$CONS/.loom/scripts"
git -C "$CONS" init -q -b main
printf 'old\n' > "$CONS/.loom/hooks/guard.sh"
printf 'old\n' > "$CONS/.loom/scripts/tool.sh"
printf '{\n  "loom_version": "0.0.0",\n  "loom_commit": "old",\n  "install_date": "2020-01-01",\n  "installed_files": []\n}\n' \
    > "$CONS/.loom/install-metadata.json"
git -C "$CONS" add -A >/dev/null 2>&1
git -C "$CONS" commit -qm "chore: install Loom v0.0.0" >/dev/null 2>&1
PR="$WORKDIR/pr-9"
git -C "$CONS" worktree add -q --detach "$PR" main
printf 'guard\n' > "$PR/.loom/hooks/guard.sh"
printf 'tool\n' > "$PR/.loom/scripts/tool.sh"
git -C "$PR" add -A >/dev/null 2>&1
git -C "$PR" commit -qm "chore: resync installed Loom surfaces" >/dev/null 2>&1

# The exact shape the role text prescribes: --output a path that does not
# exist yet, --source the release tree, run from the PR head.
OUT_A="$(cd "$PR" && bash "$RESYNC" --dry-run --output "$WORKDIR/stg-a" --source "$REL5" 2>&1)"; RC_A=$?
assert_eq 0 "$RC_A" "a PR head byte-identical to the release -> exit 0"
assert_contains "$OUT_A" "already in sync" "and the summary says so"
[[ ! -e "$WORKDIR/stg-a" ]]
pass "the dry-run's staging worktree is auto-removed (no residue)"
assert_eq "" "$(git -C "$CONS" status --short)" "the primary checkout is untouched"

# The recipe's own step 2 and rm, verbatim (#16243). recipe_tail <label> runs
# the block from its dry-run line to its end, from the PR head, with SCRATCH
# bound to a fresh directory standing in for the one step 0 made -- holding a
# file for the extracted release -- and REL bound to this fixture's release
# tree. The installed script path is swapped for the real one: the fixture
# consumer carries no copy. TMPDIR is an empty directory of our own, so any
# anonymous scratch the recipe leaves lands where it can be read back. Output
# goes to recipe-<label>.out; the two directories stay in RECIPE_SCRATCH and
# RECIPE_TMP for the caller. Exported, not merely assigned: the recipe reads
# them inside eval, and TMPDIR must reach mktemp as an environment variable
# whatever the caller's shell exports.
recipe_tail() {
    local tail_
    tail_="$(sed -n '/resync-installed.sh --dry-run/,$p' <<<"$JCMD")"
    tail_="${tail_/"./.loom/scripts/resync-installed.sh"/"bash $RESYNC"}"
    RECIPE_SCRATCH="$WORKDIR/scratch-$1"; RECIPE_TMP="$WORKDIR/tmp-$1"
    rm -rf "$RECIPE_SCRATCH" "$RECIPE_TMP"; mkdir -p "$RECIPE_SCRATCH" "$RECIPE_TMP"
    printf 'release\n' > "$RECIPE_SCRATCH/2AMLogic-loom-abc1234"
    ( cd "$PR" && export SCRATCH="$RECIPE_SCRATCH" REL="$REL5" TMPDIR="$RECIPE_TMP" && eval "$tail_" ) >"$WORKDIR/recipe-$1.out" 2>&1
}
recipe_tail sync
assert_eq "rc=0" "$(tail -n1 "$WORKDIR/recipe-sync.out")" "in sync: the recipe prints the dry-run's rc=0"
assert_eq yes "$( [[ ! -e "$RECIPE_SCRATCH" ]] && echo yes || echo no )" "and the scratch parent is gone"
assert_eq "" "$(ls -A "$RECIPE_TMP")" "and no anonymous scratch directory is left in TMPDIR"
pass "the recipe removes its scratch parent on the in-sync path (#16243)"

printf 'tool, hand-edited\n' > "$PR/.loom/scripts/tool.sh"
git -C "$PR" commit -qam "chore: resync installed Loom surfaces" >/dev/null 2>&1
OUT_B="$(cd "$PR" && bash "$RESYNC" --dry-run --output "$WORKDIR/stg-b" --source "$REL5" 2>&1)"; RC_B=$?
assert_eq 2 "$RC_B" "a copied file that differs from the release -> exit 2"
assert_contains "$OUT_B" "would update scripts/tool.sh" "and the report names the file"
[[ ! -e "$WORKDIR/stg-b" ]]
pass "the refused dry-run leaves no staging worktree either"

recipe_tail drift
assert_eq "rc=2" "$(tail -n1 "$WORKDIR/recipe-drift.out")" "on drift: rc is still the dry-run's 2, not the rm's 0"
assert_eq yes "$( [[ ! -e "$RECIPE_SCRATCH" ]] && echo yes || echo no )" "and the scratch parent is gone on the failing path too"
assert_eq "" "$(ls -A "$RECIPE_TMP")" "and nothing is left in TMPDIR"
pass "the recipe removes its scratch parent on the drift path, and rc survives the rm (#16243)"

OUT_C="$(cd "$PR" && bash "$RESYNC" --dry-run --source "$REL5" 2>&1)"; RC_C=$?
assert_eq 1 "$RC_C" "the same dry-run WITHOUT --output is refused from the linked worktree (#4563)"
assert_contains "$OUT_C" "invoked from a linked git worktree" "and the refusal says why"

# Prune-only exit 2 (#16286): no copied file differs, but .loom/install-metadata.json
# names a file that is gone on disk and retired upstream. prune_stale_manifest_entries()
# counts that bookkeeping in N_REMOVED, so the dry-run exits 2 exactly as drift does;
# only the lines it lists tell the two apart. The recipe treats this one as proven.
printf 'tool\n' > "$PR/.loom/scripts/tool.sh"
printf '{\n  "loom_version": "0.0.0",\n  "loom_commit": "old",\n  "install_date": "2020-01-01",\n  "installed_files": [".loom/scripts/gone.sh"]\n}\n' \
    > "$PR/.loom/install-metadata.json"
git -C "$PR" commit -qam "chore: resync installed Loom surfaces" >/dev/null 2>&1
OUT_P="$(cd "$PR" && bash "$RESYNC" --dry-run --output "$WORKDIR/stg-p" --source "$REL5" 2>&1)"; RC_P=$?
assert_eq 2 "$RC_P" "no copied file differs, but a prunable manifest entry -> exit 2 (the prune counts in N_REMOVED, #16286)"
assert_contains "$OUT_P" "would prune manifest entry .loom/scripts/gone.sh" "and the report names the pruned entry"
assert_eq "" "$(grep -E '^  (would update|would remove|blocked)' <<<"$OUT_P")" "and no would update / would remove / blocked line names a file"
assert_contains "$OUT_P" "0 file(s) would be updated, 1 would be removed" "and the summary counters are U=0, R=1 (= the one prune line), the recipe's prune-only test"
assert_contains "$OUT_P" "0 blocked" "and B=0"
pass "prune-only exit 2 is told from drift by its lines, not its rc"
recipe_tail prune
assert_eq "rc=2" "$(tail -n1 "$WORKDIR/recipe-prune.out")" "the recipe prints the same rc=2 for prune-only as for drift: the exit code alone cannot separate them"

# Mixed: a prune AND a differing copied file is the blocking row -- `any` would
# update line, not `only` prune lines.
printf 'tool, hand-edited\n' > "$PR/.loom/scripts/tool.sh"
git -C "$PR" commit -qam "chore: resync installed Loom surfaces" >/dev/null 2>&1
OUT_M="$(cd "$PR" && bash "$RESYNC" --dry-run --output "$WORKDIR/stg-m" --source "$REL5" 2>&1)"; RC_M=$?
assert_eq 2 "$RC_M" "mixed prune + drift -> exit 2"
assert_contains "$OUT_M" "would prune manifest entry .loom/scripts/gone.sh" "mixed: the prune is still listed"
assert_contains "$OUT_M" "would update scripts/tool.sh" "mixed: and so is the differing file, which keeps it blocking"

# would create only (#16292 review): a release file the PR head does not install is
# counted in N_UPDATED, so the dry-run exits 2 with U>0 -- blocking, not prune-only.
git -C "$PR" checkout -q HEAD~1 -- .loom/scripts/tool.sh 2>/dev/null
printf 'tool\n' > "$PR/.loom/scripts/tool.sh"
printf 'new\n' > "$REL5/defaults/scripts/newfile.sh"
git -C "$PR" commit -qam "chore: resync installed Loom surfaces" >/dev/null 2>&1
OUT_N="$(cd "$PR" && bash "$RESYNC" --dry-run --output "$WORKDIR/stg-n" --source "$REL5" 2>&1)"; RC_N=$?
assert_eq 2 "$RC_N" "a missing release file -> exit 2"
assert_contains "$OUT_N" "would create" "it is listed as would create"
assert_not_contains "$OUT_N" "0 file(s) would be updated" "and U>0, so the counter test reads it as blocking"
rm -f "$REL5/defaults/scripts/newfile.sh"

echo
echo "Ran $TESTS_RUN, failed $TESTS_FAILED"
[[ "$TESTS_FAILED" -eq 0 ]]

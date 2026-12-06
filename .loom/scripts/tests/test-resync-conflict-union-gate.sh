#!/usr/bin/env bash
# test-resync-conflict-union-gate.sh - Behavioral coverage for issue #16126.
#
# THE FAILURE MODE THIS GUARDS AGAINST
#
# On a consumer repo's `chore(loom): resync installed Loom to v0.20.59` PR the
# conflict-resolution commit kept BOTH sides of one installed doc: a paragraph
# and its fenced block appeared twice (+795 bytes). The resolver's handoff said
# it had "kept the PR's v0.20.59 side" in every conflicted file -- true for 23
# of 24 -- and every CI check was green, because nothing compared the installed
# tree against the release the PR pins. For a resync PR the correct content of
# every installed file is DEFINED by that release, so a union is always wrong
# and a byte comparison against the release tree decides it.
#
# WHAT THIS SUITE DOES
#
# doctor.md carries a resync drift gate in each of its two push paths (the
# step-9 "Pin the lease" block and the "PR Has Merge Conflicts" recipe), beside
# the workflow-lint gate (#13896). judge.md deliberately carries no such gate:
# its "For Simple Conflicts (Judge Resolves)" recipe instead stops, first step,
# on a resync title and routes the PR to Doctor (#16170). Deliberately not a
# prose-existence assertion: this suite
#   1. extracts the shipped gate from both paths, asserts the two copies are
#      identical, that each sits after the workflow-lint gate and before the
#      push of its own fence, that it parses as bash, and that the generated
#      skill twin carries the same block twice;
#   2. RUNS the shipped gate -- the extracted text, never a retyped copy --
#      with gh stubbed, in a hermetic consumer repo's linked pr worktree:
#        a faithful resync tree            -> exit 0
#        the union (duplicated paragraph)  -> non-zero, naming the file
#        a .loom/resync-ignore pin         -> exit 0 (the pin is the repo's)
#        a non-resync title                -> skipped: no release is fetched
#        every "cannot run" shape          -> non-zero (fail closed)
#   3. extracts judge.md's resync-title guard the same way (the first step of
#      the simple-conflict recipe, mirrored in its skill twin) and RUNS it:
#        either resync title               -> non-zero, routed to Doctor
#        a non-resync title                -> exit 0 (the Simple path goes on)
#        an unreadable title               -> non-zero (fail closed)
#
# Usage: ./.loom/scripts/tests/test-resync-conflict-union-gate.sh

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
DOCTOR_MD="$PROMPT_DIR/doctor.md"
DOCTOR_SKILL="$SKILLS_DIR/loom-doctor/SKILL.md"
JUDGE_MD="$PROMPT_DIR/judge.md"
JUDGE_SKILL="$SKILLS_DIR/loom-judge/SKILL.md"
RESYNC="$SCRIPTS_DIR/resync-installed.sh"

source "$TEST_DIR/lib/assert.sh"

for f in "$DOCTOR_MD" "$DOCTOR_SKILL" "$JUDGE_MD" "$JUDGE_SKILL" "$RESYNC"; do
    [[ -f "$f" ]] || { echo "FATAL: subject not found: $f" >&2; exit 1; }
done
command -v jq >/dev/null 2>&1 || { echo "SKIP: jq not available"; exit 0; }

GATE_MARK='# Resync drift gate (#16126)'
GATE_END='# End resync drift gate (#16126)'

# nth_gate <file> <n> [mark] [end] -- the <n>th gate block (1-based, in file
# order): its marker line through its end marker, inclusive. Empty when there
# is none. Defaults to the resync drift gate's markers; section 3 passes the
# judge guard's.
nth_gate() {
    awk -v n="$2" -v m="${3:-# Resync drift gate (#16126)}" -v e="${4:-# End resync drift gate (#16126)}" '
        index($0, m) == 1 { ing = 1; k++ }
        ing && k == n { print }
        ing && index($0, e) == 1 { ing = 0 }
    ' "$1"
}

# nth_fence_with <file> <marker> <n> -- the <n>th ```bash fence (1-based, in
# file order) that contains <marker>. Empty when there is none.
nth_fence_with() {
    awk -v m="$2" -v n="$3" '
        /^```bash$/ { infence = 1; hit = 0; buf = ""; next }
        /^```$/ && infence { if (hit) k++; if (hit && k == n) { printf "%s", buf; exit }; infence = 0; next }
        infence { if (index($0, m)) hit = 1; buf = buf $0 "\n" }
    ' "$1"
}

# line_of <text> <literal> -- the 1-based number of the first line of <text>
# holding <literal>; empty when none.
line_of() { grep -nF -- "$2" <<<"$1" | head -n1 | cut -d: -f1; }

# =====================================================================
# 1. The shipped gate: twice, identical, placed, parseable, mirrored
# =====================================================================
echo "the shipped gate"
assert_eq 2 "$(grep -cF -- "$GATE_MARK" "$DOCTOR_MD")" "doctor.md carries the gate exactly twice (one per push path)"
assert_eq 2 "$(grep -cF -- "$GATE_END" "$DOCTOR_MD")" "and closes each with its end marker"
GATE="$(nth_gate "$DOCTOR_MD" 1)"
GATE2="$(nth_gate "$DOCTOR_MD" 2)"
[[ -n "$GATE" && -n "$GATE2" ]] || { echo "FATAL: could not extract the resync drift gate from doctor.md" >&2; exit 1; }
pass "extracted both gate blocks from doctor.md"
assert_eq "$GATE" "$GATE2" "the two push paths carry the identical gate"
assert_contains "$GATE" "$GATE_END" "the block runs marker to end marker"
if ! bash -n <(printf '%s\n' "$GATE"); then
    echo "FATAL: the shipped gate is not valid bash" >&2
    exit 1
fi
pass "the shipped gate parses as bash"

for i in 1 2; do
    F="$(nth_fence_with "$DOCTOR_MD" "$GATE_MARK" "$i")"
    [[ -n "$F" ]] || { echo "FATAL: gate $i is not inside a bash fence" >&2; exit 1; }
    WL="$(line_of "$F" 'WL_FILES=')"
    GL="$(line_of "$F" "$GATE_MARK")"
    PUSH="$(line_of "$F" 'git push')"
    assert_eq yes "$( [[ -n "$WL" && -n "$PUSH" && "$WL" -lt "$GL" && "$GL" -lt "$PUSH" ]] && echo yes || echo no )" \
        "push path $i: the gate sits after the workflow-lint gate and before the push"
done
assert_eq "" "$(nth_fence_with "$DOCTOR_MD" "$GATE_MARK" 3)" "and no third fence carries it"

# The invariants the gate must keep, pinned so a later edit cannot weaken one
# silently (each is also exercised behaviourally below).
# shellcheck disable=SC2016  # the needles are the gate's literal text, not expansions
for needle in 'gh pr view "$N" --json title --jq .title' \
              '"chore(loom): resync installed Loom to v"*' '"chore: resync installed Loom surfaces"*' \
              'jq -r .loom_commit .loom/install-metadata.json' \
              'set -o pipefail' 'repos/2AMLogic/loom/tarball/$RS_COMMIT' \
              'resync-installed.sh --dry-run --output "$(mktemp -d)/staging" --source "$RS_REL"' \
              '[ "$RS_RC" = 0 ] ||'; do
    assert_contains "$GATE" "$needle" "the gate pins: $needle"
done
assert_not_contains "$GATE" ' --force' "the gate never applies a resync (--force would write)"

echo "the generated skill twin"
assert_eq "$GATE" "$(nth_gate "$DOCTOR_SKILL" 1)" "loom-doctor/SKILL.md carries the same gate"
assert_eq "$GATE" "$(nth_gate "$DOCTOR_SKILL" 2)" "in both push paths"
assert_eq 2 "$(grep -cF -- "$GATE_MARK" "$DOCTOR_SKILL")" "and exactly twice"

# =====================================================================
# 2. The REAL gate, run with gh stubbed on a hermetic consumer repo
# =====================================================================
echo "the gate, run"
WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/test-resync-union.XXXXXX")"
# shellcheck disable=SC2329  # invoked indirectly via the EXIT trap below
cleanup() { rm -rf "$WORKDIR" 2>/dev/null || true; }
trap cleanup EXIT
export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.com
export GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.com

# The release the PR pins -- the issue's own.
SHA=5ac7fd58d7cb4a88f0f072fbf730f9153c293310
# The release tree: what `tar -xz` of the GitHub tarball gives you, top-level
# directory and all. Deliberately minimal: only the surfaces the consumer
# carries, so an exit code is about those files and nothing else.
RELNAME="2AMLogic-loom-$SHA"
REL="$WORKDIR/$RELNAME"
mkdir -p "$REL/defaults/hooks" "$REL/defaults/scripts" "$REL/defaults/docs"
printf 'guard\n' > "$REL/defaults/hooks/guard.sh"
printf 'tool\n' > "$REL/defaults/scripts/tool.sh"
cat > "$REL/defaults/docs/d.md" <<'MD'
# Work docs

## Archive

Older work docs are archived on merge.

```bash
./.loom/scripts/work-doc.sh archive
```

## Current

Current work docs live in `.loom/work-docs/`.
MD
printf '0.20.59\n' > "$REL/VERSION"

# The union: the "Archive" paragraph and its fenced block kept from both sides
# of the conflict, exactly the shape the issue measured.
UNION="$WORKDIR/d-union.md"
cat > "$UNION" <<'MD'
# Work docs

## Archive

Older work docs are archived on merge.

```bash
./.loom/scripts/work-doc.sh archive
```

```bash
./.loom/scripts/work-doc.sh archive
```

## Archive

Older work docs are archived on merge.

## Current

Current work docs live in `.loom/work-docs/`.
MD

STUB_TARBALL="$WORKDIR/release.tgz"
tar -czf "$STUB_TARBALL" -C "$WORKDIR" "$RELNAME"

# A consumer repo one release behind, and a linked worktree at the PR head
# (what pr-worktree.sh gives a Doctor). The installed resync-installed.sh is
# the real script: the gate runs the consumer's installed copy, as written.
CONS="$WORKDIR/consumer"
mkdir -p "$CONS/.loom/hooks" "$CONS/.loom/scripts"
git -C "$CONS" init -q -b main
printf 'old\n' > "$CONS/.loom/hooks/guard.sh"
cp "$RESYNC" "$CONS/.loom/scripts/resync-installed.sh"
chmod +x "$CONS/.loom/scripts/resync-installed.sh"
printf '{\n  "loom_version": "0.0.0",\n  "loom_commit": "old",\n  "install_date": "2020-01-01",\n  "installed_files": []\n}\n' \
    > "$CONS/.loom/install-metadata.json"
git -C "$CONS" add -A >/dev/null 2>&1
git -C "$CONS" commit -qm "chore: install Loom v0.0.0" >/dev/null 2>&1
PR="$WORKDIR/pr-9"
git -C "$CONS" worktree add -q --detach "$PR" main
mkdir -p "$PR/.loom/docs"
cp "$REL/defaults/hooks/guard.sh" "$PR/.loom/hooks/guard.sh"
cp "$REL/defaults/scripts/tool.sh" "$PR/.loom/scripts/tool.sh"
cp "$REL/defaults/docs/d.md" "$PR/.loom/docs/d.md"
# Installer-rendered files: they differ from the release's templates by
# documented substitution and must never read as drift.
printf -- '---\nname: loom\n---\nLoom was installed here on 2026-11-30.\n' > "$PR/.loom/CLAUDE.md"
printf '{"loom_version": "0.20.59", "loom_commit": "%s", "install_date": "2026-11-30", "installed_files": []}\n' "$SHA" \
    > "$PR/.loom/install-metadata.json"
git -C "$PR" add -A >/dev/null 2>&1
git -C "$PR" commit -qm "chore(loom): resync installed Loom to v0.20.59" >/dev/null 2>&1

# Hermetic stand-ins, first on PATH. gh answers the two calls the gate makes
# and logs every call; loom-daemon is "an older binary" for resync-installed.sh's
# probes (each falls back to a warning), so a host's opt-out never reaches it.
STUB_BIN="$WORKDIR/bin"
mkdir -p "$STUB_BIN"
STUB_GH_LOG="$WORKDIR/gh.log"
: > "$STUB_GH_LOG"
cat > "$STUB_BIN/gh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STUB_GH_LOG"
case "$1 $2" in
    "pr view")
        [[ "$*" == *"--json title --jq .title" ]] || { echo "stub gh: unexpected: $*" >&2; exit 99; }
        [[ -z "${STUB_PR_RC:-}" ]] || exit "$STUB_PR_RC"
        printf '%s\n' "$STUB_TITLE"; exit 0 ;;
    "api repos/2AMLogic/loom/tarball/"*)
        [[ -z "${STUB_API_RC:-}" ]] || exit "$STUB_API_RC"
        cat "$STUB_TARBALL"; exit $? ;;
esac
echo "stub gh: unexpected invocation: $*" >&2; exit 99
STUB
cat > "$STUB_BIN/loom-daemon" <<'STUB'
#!/usr/bin/env bash
echo "stub loom-daemon: $*" >&2
exit 1
STUB
chmod +x "$STUB_BIN/gh" "$STUB_BIN/loom-daemon"
export STUB_GH_LOG STUB_TARBALL

# gate <label> -- run the SHIPPED gate in the PR head with gh stubbed. Prints
# its exit code; the gate's stdout/stderr land in gate-<label>.out/.err.
gate() {
    : > "$STUB_GH_LOG"
    ( cd "$PR" && export PATH="$STUB_BIN:$PATH" && N=9 && eval "$GATE" ) >"$WORKDIR/gate-$1.out" 2>"$WORKDIR/gate-$1.err"
    echo $?
}
out() { cat "$WORKDIR/gate-$1.out"; }
err() { cat "$WORKDIR/gate-$1.err"; }

echo "a faithful resync PR head passes, under either resync title"
export STUB_TITLE='chore(loom): resync installed Loom to v0.20.59'
assert_eq 0 "$(gate clean-daemon)" "daemon-form title: a tree byte-identical to the release -> exit 0"
assert_not_contains "$(err clean-daemon)" "Aborting" "and nothing aborted"
assert_contains "$(out clean-daemon)" "already in sync" "the dry-run says so"
assert_eq "api repos/2AMLogic/loom/tarball/$SHA" "$(grep -F 'tarball/' "$STUB_GH_LOG")" \
    "the release is the PR's recorded loom_commit, never a tag"
export STUB_TITLE='chore: resync installed Loom surfaces'
assert_eq 0 "$(gate clean-versionless)" "versionless title: the same tree -> exit 0"
assert_eq "api repos/2AMLogic/loom/tarball/$SHA" "$(grep -F 'tarball/' "$STUB_GH_LOG")" \
    "and it ran: the release was fetched, not skipped"
pass "installer-rendered .loom/CLAUDE.md and install-metadata.json did not read as drift"
export STUB_TITLE='chore(loom): resync installed Loom to v0.20.59'

echo "the union is caught"
cp "$UNION" "$PR/.loom/docs/d.md"
git -C "$PR" commit -qam "Merge origin/main into chore/loom-resync-v0.20.59 (Doctor: resolve conflicts)" >/dev/null 2>&1
assert_eq 1 "$(gate union)" "a paragraph kept from both sides of a conflict in an installed doc -> the gate aborts"
assert_contains "$(out union)" "would update docs/d.md" "the dry-run names the file"
assert_contains "$(err union)" "resync drift gate rc=2" "the abort says rc=2: drift"
assert_contains "$(err union)" "not release $SHA" "and names the release it compared against"
assert_contains "$(err union)" "do not claim the conflict resolved" "and forbids the resolved claim"
export STUB_TITLE='chore: resync installed Loom surfaces'
assert_eq 1 "$(gate union-versionless)" "the same union under the versionless title -> aborts too"
export STUB_TITLE='chore(loom): resync installed Loom to v0.20.59'

echo "a .loom/resync-ignore pin is the repo's own declaration"
printf '# pinned locally\ndocs/d.md\n' > "$PR/.loom/resync-ignore"
git -C "$PR" add -A >/dev/null 2>&1
git -C "$PR" commit -qm "pin docs/d.md" >/dev/null 2>&1
assert_eq 0 "$(gate pinned)" "the same diverged file, pinned -> exit 0"
assert_contains "$(out pinned)" "pinned in .loom/resync-ignore" "the dry-run skips it as pinned, not as matching"
git -C "$PR" rm -q --cached .loom/resync-ignore >/dev/null 2>&1
rm -f "$PR/.loom/resync-ignore"
git -C "$PR" commit -qm "unpin" >/dev/null 2>&1

echo "a non-resync PR is unaffected"
export STUB_TITLE='feat: add a widget'
assert_eq 0 "$(gate nonresync)" "the same union under a non-resync title -> exit 0"
assert_eq "" "$(grep -F 'tarball/' "$STUB_GH_LOG")" "no release was fetched: the gate was skipped, not passed"
assert_eq 1 "$(grep -cF 'pr view' "$STUB_GH_LOG")" "only the title was read"
N=0
for t in 'chore(loom): Install Loom v0.20.59 orchestration framework' 'Bump Repo Skills 1.0.0 -> 2.0.0' \
         'feat: resync installed Loom to v9.9.9'; do
    N=$((N + 1)); export STUB_TITLE="$t"
    assert_eq 0 "$(gate "title-$N")" "not a Loom resync title: $t"
    assert_eq "" "$(grep -F 'tarball/' "$STUB_GH_LOG")" "  and no release was fetched"
done

echo "fail closed: the check cannot run"
# A faithful tree again, so every abort below is about the injected fault.
cp "$REL/defaults/docs/d.md" "$PR/.loom/docs/d.md"
git -C "$PR" commit -qam "faithful" >/dev/null 2>&1
HEAD_BEFORE="$(git -C "$PR" rev-parse HEAD)"
export STUB_TITLE='chore(loom): resync installed Loom to v0.20.59'
assert_eq 0 "$(gate clean-again)" "the restored tree passes again"

export STUB_API_RC=1
assert_eq 1 "$(gate api-down)" "the release cannot be fetched -> abort"
assert_contains "$(err api-down)" "could not read release $SHA" "and says so"
unset STUB_API_RC

cp "$STUB_TARBALL" "$WORKDIR/keep.tgz"
printf 'not a tarball\n' > "$STUB_TARBALL"
assert_eq 1 "$(gate bad-tarball)" "the fetched release is not a tarball -> abort"
mkdir -p "$WORKDIR/emptyrel/2AMLogic-loom-empty"
printf 'readme\n' > "$WORKDIR/emptyrel/2AMLogic-loom-empty/README"
tar -czf "$WORKDIR/empty.tgz" -C "$WORKDIR/emptyrel" 2AMLogic-loom-empty
tar -czf "$WORKDIR/flat.tgz" -C "$REL" defaults
export STUB_TARBALL="$WORKDIR/empty.tgz"
assert_eq 1 "$(gate no-defaults)" "a release with no defaults/ tree -> abort"
assert_contains "$(err no-defaults)" "has no defaults/ tree" "and says so"
export STUB_TARBALL="$WORKDIR/flat.tgz"
assert_eq 1 "$(gate flat-tarball)" "a tarball with no top-level directory -> abort (no wrapping dir, no pin)"
export STUB_TARBALL="$WORKDIR/keep.tgz"

cp "$PR/.loom/install-metadata.json" "$WORKDIR/keep-metadata.json"
printf '{\n  "loom_version": "0.20.59",\n  "install_date": "2026-11-30",\n  "installed_files": []\n}\n' > "$PR/.loom/install-metadata.json"
assert_eq 1 "$(gate no-commit)" "no loom_commit recorded -> abort"
assert_contains "$(err no-commit)" "records no loom_commit" "and says so"
printf '{\n  "loom_commit": null\n}\n' > "$PR/.loom/install-metadata.json"
assert_eq 1 "$(gate null-commit)" "loom_commit null -> abort"
printf '{ not json\n' > "$PR/.loom/install-metadata.json"
assert_eq 1 "$(gate bad-json)" "unparseable install-metadata.json -> abort"
cp "$WORKDIR/keep-metadata.json" "$PR/.loom/install-metadata.json"

export STUB_PR_RC=1
assert_eq 1 "$(gate no-title)" "the PR title cannot be read -> abort (a resync PR cannot be ruled out)"
assert_contains "$(err no-title)" "cannot read the PR title" "and says so"
assert_eq "" "$(grep -F 'tarball/' "$STUB_GH_LOG")" "and fetches nothing"
unset STUB_PR_RC

mv "$PR/.loom/scripts/resync-installed.sh" "$WORKDIR/keep-resync.sh"
assert_eq 1 "$(gate no-script)" "the installed resync-installed.sh is missing -> abort"
assert_contains "$(err no-script)" "resync drift gate rc=127" "and reports the dry-run could not run"
mv "$WORKDIR/keep-resync.sh" "$PR/.loom/scripts/resync-installed.sh"
chmod +x "$PR/.loom/scripts/resync-installed.sh"

# =====================================================================
# 3. Judge's simple-conflict recipe: the resync-title guard, run
# =====================================================================
# judge.md has no drift gate and must not grow one: Doctor owns it. Its
# "For Simple Conflicts (Judge Resolves)" recipe instead stops, first step, on
# a resync title and routes the PR to Doctor (#16170). Same discipline as
# above: the shipped guard is extracted and RUN, never retyped.
echo "judge's simple-conflict recipe"
JUDGE_MARK='# Resync PR guard (#16170)'
JUDGE_END='# End resync PR guard (#16170)'
assert_eq 0 "$(grep -cF -- "$GATE_MARK" "$JUDGE_MD")" "judge.md carries no resync drift gate of its own: Doctor owns the gate"
assert_eq 1 "$(grep -cF -- "$JUDGE_MARK" "$JUDGE_MD")" "judge.md carries the resync-title guard exactly once"
assert_eq 1 "$(grep -cF -- "$JUDGE_END" "$JUDGE_MD")" "and closes it with its end marker"
JGATE="$(nth_gate "$JUDGE_MD" 1 "$JUDGE_MARK" "$JUDGE_END")"
[[ -n "$JGATE" ]] || { echo "FATAL: could not extract the resync PR guard from judge.md" >&2; exit 1; }
assert_contains "$JGATE" "$JUDGE_END" "the block runs marker to end marker"
if ! bash -n <(printf '%s\n' "$JGATE"); then
    echo "FATAL: the shipped guard is not valid bash" >&2
    exit 1
fi
pass "the shipped guard parses as bash"
case_line() { grep -F -- 'case "$RS_TITLE" in' <<<"$1"; }
assert_eq "$(case_line "$GATE")" "$(case_line "$JGATE")" "the guard keys on exactly the two title patterns Doctor's gate does"

# Placement: the one bash fence holding the guard is the simple-conflict
# recipe (hand-resolve, commit, push), and the guard is its first line.
JF="$(nth_fence_with "$JUDGE_MD" "$JUDGE_MARK" 1)"
[[ -n "$JF" ]] || { echo "FATAL: the guard is not inside a bash fence" >&2; exit 1; }
assert_eq "" "$(nth_fence_with "$JUDGE_MD" "$JUDGE_MARK" 2)" "and no second fence carries it"
COMMIT="$(line_of "$JF" 'git commit --no-edit')"
PUSH="$(line_of "$JF" 'git push')"
assert_eq yes "$( [[ -n "$COMMIT" && -n "$PUSH" && "$COMMIT" -lt "$PUSH" ]] && echo yes || echo no )" \
    "that fence is the simple-conflict recipe: hand-resolve, commit, push"
assert_eq 1 "$(line_of "$JF" "$JUDGE_MARK")" "and the guard is its first step, before any hand-resolution"
# shellcheck disable=SC2016  # the needle is the guard's literal text
assert_contains "$JGATE" 'gh pr view "$PR_NUMBER" --json title --jq .title' "the guard reads the title (PR_NUMBER, set in the DIRTY block)"

# The prose rule as well, in the conflict-types list: on the Complex side.
RULES="$(awk '/^### Simple vs Complex Conflicts$/ { on = 1 } /^### For Simple Conflicts/ { exit } on' "$JUDGE_MD")"
[[ -n "$RULES" ]] || { echo "FATAL: could not find the Simple vs Complex Conflicts rules in judge.md" >&2; exit 1; }
SIMPLE="$(awk '/^\*\*Simple conflicts/ { on = 1 } on && /^$/ { exit } on' <<<"$RULES")"
COMPLEX="$(awk '/^\*\*Complex conflicts/ { on = 1 } on && /^$/ { exit } on' <<<"$RULES")"
[[ -n "$SIMPLE" && -n "$COMPLEX" ]] || { echo "FATAL: could not find the simple and complex lists" >&2; exit 1; }
for needle in 'chore(loom): resync installed Loom to v' 'chore: resync installed Loom surfaces'; do
    assert_contains "$COMPLEX" "$needle" "the complex list names the resync title pattern: $needle"
    assert_not_contains "$SIMPLE" 'resync installed Loom' "and the simple list does not"
done

echo "the generated skill twin"
assert_eq "$JGATE" "$(nth_gate "$JUDGE_SKILL" 1 "$JUDGE_MARK" "$JUDGE_END")" "loom-judge/SKILL.md carries the same guard"
assert_eq 1 "$(grep -cF -- "$JUDGE_MARK" "$JUDGE_SKILL")" "exactly once"

# jguard <label> -- run the SHIPPED judge guard with gh stubbed, as the recipe
# does once the DIRTY block has set PR_NUMBER. Prints its exit code; output
# lands in jguard-<label>.out/.err.
jguard() {
    : > "$STUB_GH_LOG"
    # shellcheck disable=SC2034  # PR_NUMBER is read inside the eval'd guard
    ( cd "$PR" && export PATH="$STUB_BIN:$PATH" && PR_NUMBER=9 && eval "$JGATE" ) >"$WORKDIR/jguard-$1.out" 2>"$WORKDIR/jguard-$1.err"
    echo $?
}
jerr() { cat "$WORKDIR/jguard-$1.err"; }

echo "a resync PR is never hand-resolved, under either resync title"
export STUB_TITLE='chore(loom): resync installed Loom to v0.20.59'
assert_eq 1 "$(jguard resync-daemon)" "daemon-form title: the guard stops the recipe"
assert_contains "$(jerr resync-daemon)" "COMPLEX conflict" "and calls it what it is"
assert_contains "$(jerr resync-daemon)" "Not hand-resolving" "and forbids the hand-resolution"
assert_contains "$(jerr resync-daemon)" "loom:merge-conflict" "and names the DIRTY fallback that routes to Doctor"
assert_eq "pr view 9 --json title --jq .title" "$(cat "$STUB_GH_LOG")" "having read only the title"
export STUB_TITLE='chore: resync installed Loom surfaces'
assert_eq 1 "$(jguard resync-versionless)" "versionless title: stopped too"
assert_contains "$(jerr resync-versionless)" "loom:merge-conflict" "and routed to Doctor the same way"

echo "a non-resync PR still takes the Simple path"
export STUB_TITLE='feat: add a widget'
assert_eq 0 "$(jguard nonresync)" "a non-resync title -> exit 0: the recipe carries on"
assert_eq "" "$(jerr nonresync)" "and says nothing"
N=0
for t in 'chore(loom): Install Loom v0.20.59 orchestration framework' 'Bump Repo Skills 1.0.0 -> 2.0.0' \
         'feat: resync installed Loom to v9.9.9'; do
    N=$((N + 1)); export STUB_TITLE="$t"
    assert_eq 0 "$(jguard "title-$N")" "not a Loom resync title: $t"
done

echo "fail closed: the title cannot be read"
export STUB_PR_RC=1
assert_eq 1 "$(jguard no-title)" "an unreadable title -> the guard stops (a resync PR cannot be ruled out)"
assert_contains "$(jerr no-title)" "cannot rule out a resync PR" "and says so"
unset STUB_PR_RC
export STUB_TITLE='chore(loom): resync installed Loom to v0.20.59'
assert_eq "" "$(grep -F 'tarball/' "$STUB_GH_LOG")" "no run fetched a release: Judge has no drift gate to run"

echo "#16136's claim that no role but Doctor handles resync-PR conflict repair is not repeated as written"
# shellcheck disable=SC2016  # the needle is the claim's literal text
for f in "$JUDGE_MD" "$JUDGE_SKILL" "$DOCTOR_MD" "$DOCTOR_SKILL"; do
    assert_not_contains "$(cat "$f")" 'neither role handles resync-PR conflict repair' \
        "$f does not carry it"
done

# The dry-run never writes: across every run above, no commit was made, the
# working trees stayed clean (a written .resync-in-progress marker or a synced
# file would show), and no staging worktree was left registered.
assert_eq "$HEAD_BEFORE" "$(git -C "$PR" rev-parse HEAD)" "no gate run committed anything"
assert_eq "" "$(git -C "$CONS" status --short)" "the primary checkout is untouched"
assert_eq "" "$(git -C "$PR" status --short)" "and so is the PR head's working tree"
assert_eq 2 "$(git -C "$CONS" worktree list | wc -l)" "no staging worktree was left behind"

echo
echo "Ran $TESTS_RUN, failed $TESTS_FAILED"
[[ "$TESTS_FAILED" -eq 0 ]]

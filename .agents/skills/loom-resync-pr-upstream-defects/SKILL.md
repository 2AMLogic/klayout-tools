---
name: loom-resync-pr-upstream-defects
description: "**Load when**: the PR title begins either resync PR form — `chore: resync installed Loom surfaces` (the versionless consumer-repo resync PR) or `chore(loom): resync installed Loom to v` (the daemon's form, #17039) — and a finding sits in a copied Loom file (Judge: before a `changes-requested` verdict; Doctor: before routing to the operator or pinning). Shared by `judge.md` and `doctor.md`."
---
<!-- loom-managed-skill -->
<!-- GENERATED FILE — DO NOT EDIT DIRECTLY.
     Produced by `loom-daemon generate-agent-skills` from
     defaults/.claude/commands/loom/resync-pr-upstream-defects.md (the same source Claude Code
     reads as /loom:resync-pr-upstream-defects via .claude/commands/loom/). This is the
     cross-vendor skill-discovery surface (.agents/skills/<name>/SKILL.md)
     read natively by Codex, Kimi Code, Mistral Vibe, and Grok — see
     runtime-adapters.md §5. To change this file, edit the source above
     and re-run the generator; CI (`loom-daemon generate-agent-skills
     --check`) fails if this file is stale. -->

# Resync PR: Defects in Upstream-Matching Files (#16050)

**Load when**: the PR title begins either resync PR form — `chore: resync
installed Loom surfaces` (the versionless consumer-repo resync PR) or
`chore(loom): resync installed Loom to v` (the daemon's form, #17039) — and a
finding sits in a copied Loom file (Judge: before a `changes-requested`
verdict; Doctor: before routing to the operator or pinning). Shared by
`judge.md` and `doctor.md`.

## Rule and proof (Judge and Doctor)

A resync PR — `chore: resync installed Loom surfaces` or the daemon's
`chore(loom): resync installed Loom to vX.Y.Z` — copies Loom's own `defaults/`
tree into this repo; nothing in it is written here. On 2026-11-28 the same
content drew opposite verdicts in three consumer repos. One Judge verified it
against the upstream release and approved. Two requested changes for defects
**inside the copied files**; Doctor rightly refused to edit installed copies
(the next resync reverts that) and routed both PRs to the operator, where they
sat until they conflicted with `main`. A consumer repo cannot act on such a
finding, and blocking does not keep the defect out: it arrives with the next
resync that is approved. Operator ruling (2026-11-29): **a defect in a file
that matches upstream does not block a resync PR.** File it on
`2AMLogic/loom` and approve.

It then repeated for the title alone (2026-12-06, #17039). The rule named
only the versionless title — here and in the gate rows that load this file —
and sent the daemon's form to a normal review, so Doctor declined the waiver
on four daemon-titled `chore(loom): resync installed Loom to v0.20.95` PRs
and routed them to the operator, who merged all four by hand.
(`loom-daemon forge resync-waiver` is no substitute: it lifts only
Champion's kept-set hold, #13096, and waives no finding.) Operator ruling
(2026-12-06): the waiver covers **both** title forms. Which one a PR carries
decides nothing; the proof below does.

This applies only when **all three** hold, re-derived on every pass — never
from the PR body's own account:

1. The title begins either resync PR form: `chore: resync installed Loom
   surfaces` or `chore(loom): resync installed Loom to v`
   (`resync_pr_title` below prints `RESYNC_PR_TITLE=yes`). The title is only
   the trigger that loads this file; it never stands in for conditions 2 and
   3. The daemon's form therefore gets the same proof, never a verdict by
   title, and a `no` means this file does not apply, however clean the diff
   looks.
2. Every changed file is resync output and none is the repo's own:
   `RESYNC_PR_SCOPE=clean` below.
3. `loom_commit` is in `2AMLogic/loom`'s `main` history (`behind` or
   `identical` below) and every copied file is byte-identical to that
   release: the dry-run exits `0`, or exits `2` as a manifest prune alone —
   its summary line counts `0 file(s) would be updated`, `0 blocked`, and as many
   removals as `would prune manifest entry` lines (table below).

```bash
# _resync_list <file> -- a .loom/resync-ignore or .loom-retired.list with
# comments, blank lines and a leading "./" removed, one entry per line. Empty
# when the file is absent.
_resync_list() {
  [[ -f "$1" ]] || return 0
  awk '{ sub(/#.*/, ""); gsub(/^[[:space:]]+|[[:space:]]+$/, ""); sub(/^\.\//, ""); if ($0 != "") print }' "$1"
}

# _resync_hit <entries> <path> -- succeed when an entry names <path>. Entries
# may be spelled ".loom/"-relative or repo-relative (#6515), and ".claude/"
# and ".agents/" paths either way too.
_resync_hit() {
  local e l
  for e in "$2" "${2#.loom/}" "${2#.claude/}" "${2#.agents/}"; do
    while IFS= read -r l; do [[ "$l" == "$e" ]] && return 0; done <<<"$1"
  done
  return 1
}

# _resync_settings_wiring <release-tree> <pr-head-checkout> <diff-base-commit>
# -- succeed only when .claude/settings.json in the checkout is exactly what the
# RELEASE's installer writes into the diff base's copy (#16491). The file is
# repo-owned and is no byte-copy of any defaults/ file, so the proof replays
# the installer: in a scratch directory, the base's settings plus the hook
# scripts the head carries byte-identical to the release's defaults/hooks/ go
# through the release's own ensure_project_hook_wiring, and the whole result
# must equal the head's file as JSON (keys sorted, array order kept). A script
# the head wires but does not carry verbatim is not in the replay, so the
# comparison fails; so does any extra permission, hook, command or timeout.
# Nothing from the checkout is executed -- its settings are only parsed -- and
# every write lands under the scratch directory. Any read, parse or provenance
# failure fails: the caller reads that as dirty.
_resync_settings_wiring() {
  local rel root base lib head hooks scratch name rc=1
  rel="$(cd "${1:-}" 2>/dev/null && pwd)" && root="$(cd "${2:-}" 2>/dev/null && pwd)" || return 1
  base="${3:-}"
  [[ "$base" =~ ^[0-9a-f]{40,64}$ ]] || return 1             # a full commit id, never an option or a ref
  lib="$rel/scripts/install/provision-hooks.sh"; head="$root/.claude/settings.json"; hooks="$root/.loom/hooks"
  [[ -f "$lib" && -f "$head" && ! -L "$head" && ! -L "$root/.claude" ]] || return 1
  command -v jq >/dev/null 2>&1 || return 1
  scratch="$(mktemp -d)" || return 1
  if (
    cd "$scratch" && mkdir -p .claude .loom/hooks || exit 1
    git -C "$root" show "$base:.claude/settings.json" >.claude/settings.json 2>/dev/null || exit 1
    jq -e 'type == "object"' .claude/settings.json >/dev/null 2>&1 || exit 1
    jq -e 'type == "object"' "$head" >/dev/null 2>&1 || exit 1
    # The launcher every entry routes through: absent, or the release's own.
    if [[ -e "$hooks/hook-wiring.sh" || -L "$hooks/hook-wiring.sh" ]]; then
      [[ -f "$hooks/hook-wiring.sh" && ! -L "$hooks/hook-wiring.sh" && -f "$rel/defaults/hooks/hook-wiring.sh" ]] || exit 1
      cmp -s "$hooks/hook-wiring.sh" "$rel/defaults/hooks/hook-wiring.sh" || exit 1
    fi
    export HOME="$scratch" TMPDIR="$scratch"
    # shellcheck source=/dev/null
    source "$lib" >/dev/null 2>&1 || exit 1
    for name in "${_PHOOK_NAMES[@]}"; do
      [[ -f "$hooks/$name" && ! -L "$hooks/$name" && -f "$rel/defaults/hooks/$name" ]] || continue
      cmp -s "$hooks/$name" "$rel/defaults/hooks/$name" || continue
      cp "$hooks/$name" ".loom/hooks/$name" || exit 1
    done
    ensure_project_hook_wiring "$scratch" >/dev/null 2>&1 || exit 1
    [[ "$(jq -cS . .claude/settings.json)" == "$(jq -cS . "$head")" ]]
  ); then rc=0; fi
  rm -rf "$scratch"
  return "$rc"
}

# resync_pr_title <title> -- succeed when <title> begins either resync PR
# form: the versionless `chore: resync installed Loom surfaces` or the
# daemon's `chore(loom): resync installed Loom to v` (#17039), the two
# patterns judge.md's and doctor.md's resync guards key on. A trigger only:
# the waiver still needs RESYNC_PR_SCOPE=clean and the dry-run proof. No
# title, or any other, fails: the rule is not loaded.
resync_pr_title() {
  case "${1:-}" in "chore: resync installed Loom surfaces"*|"chore(loom): resync installed Loom to v"*) return 0 ;; esac
  return 1
}

# resync_pr_scope <release-tree> [<pr-head-checkout> [<diff-base-commit>]] --
# stdin: the PR's changed files as "<status>\t<path>" lines. Prints
# "<class>\t<path>" per file and a final RESYNC_PR_SCOPE=clean|dirty. Fails
# closed: anything it cannot classify as resync output is dirty.
#   PAYLOAD      a byte-copy of a defaults/ file at <release-tree>, or a
#                removal its defaults/.loom-retired.list names
#   MANAGED      installer-written housekeeping with no single upstream file,
#                or a modified .claude/settings.json that _resync_settings_wiring
#                proves is the installer's hook wiring against <diff-base-commit>
#   REPO_OWNED   pinned in .loom/resync-ignore, or the repo's Loom config
#   OFF_SURFACE  anything else: the resync never writes it
resync_pr_scope() {
  local rel="${1:?release tree}" root="${2:-.}" base="${3:-}" st p cls up m o pins retired dirty=0 n=0
  local managed='.loom/install-metadata.json .gitignore .gitattributes package.json .github/labels.yml .loom/CLAUDE.md .loom/AGENTS.md'
  local owned='.loom/resync-ignore .loom/resync-pin-base .loom/config.json .loom/credentials.md .loom-local/*'
  # installed path -> defaults/ counterpart. Mirrors land-resync-commit.sh's
  # is_resync_surface_path(); test-resync-pr-upstream-defects.sh checks parity.
  local map='.loom/hooks/:defaults/hooks/ .loom/scripts/:defaults/scripts/ .loom/roles/:defaults/roles/ .loom/docs/:defaults/docs/ .loom/runtimes/:defaults/runtimes/ .loom/bin/:defaults/.loom/bin/ .agents/skills/:defaults/.agents/skills/ .claude/commands/loom/:defaults/.claude/commands/loom/ .claude/agents/:defaults/.claude/agents/ .claude/README.md:defaults/.claude/README.md .claude/biome.jsonc:defaults/.claude/biome.jsonc .github/CONFIGURATION.md:defaults/.github/CONFIGURATION.md .loom/README.md:defaults/.loom-README.md .loom/biome.jsonc:defaults/.loom/biome.jsonc .loom/pricing.json:defaults/pricing.json'
  # read -a splits the tables on whitespace and never glob-expands them.
  local -a managed_a owned_a map_a
  read -r -a managed_a <<<"$managed"; read -r -a owned_a <<<"$owned"; read -r -a map_a <<<"$map"
  pins="$(_resync_list "$root/.loom/resync-ignore")"
  retired="$(_resync_list "$rel/defaults/.loom-retired.list")"
  while IFS=$'\t' read -r st p; do
    [[ -n "$p" ]] || continue
    n=$((n + 1)); cls=""
    for o in "${owned_a[@]}"; do [[ "$p" == $o ]] && cls=REPO_OWNED; done
    [[ -z "$cls" ]] && _resync_hit "$pins" "$p" && cls=REPO_OWNED
    if [[ -z "$cls" ]]; then
      cls=OFF_SURFACE                                   # a resync only adds, modifies or removes
      up=""
      for m in "${map_a[@]}"; do case "$p" in "${m%%:*}"*) up="${m#*:}${p#"${m%%:*}"}" ;; esac; done
      case "$st" in
        added|modified)
          if [[ -n "$up" && -f "$rel/$up" ]]; then cls=PAYLOAD
          else
            for o in "${managed_a[@]}"; do [[ "$p" == "$o" ]] && cls=MANAGED; done
            # Only a MODIFIED settings file can be the installer's wiring of an
            # existing one; an added, removed or renamed one is not (#16491).
            [[ "$st" == modified && "$p" == .claude/settings.json ]] \
              && _resync_settings_wiring "$rel" "$root" "$base" && cls=MANAGED
          fi ;;
        removed)
          [[ -z "$up" || ! -f "$rel/$up" ]] && _resync_hit "$retired" "$p" && cls=PAYLOAD ;;
      esac
    fi
    [[ "$cls" == REPO_OWNED || "$cls" == OFF_SURFACE ]] && dirty=1
    printf '%s\t%s\n' "$cls" "$p"
  done
  [[ "$n" -eq 0 ]] && dirty=1
  printf 'RESYNC_PR_SCOPE=%s\n' "$([[ "$dirty" -eq 0 ]] && echo clean || echo dirty)"
}
```

```bash
PR_NUMBER=<number>
# Run in the checked-out PR head (the pr-<N> worktree).
# The trigger (condition 1): either resync PR title form. On "no" this file
# does not apply, however clean the diff looks.
PR_TITLE=$(gh pr view "$PR_NUMBER" --json title --jq .title) || PR_TITLE=
resync_pr_title "$PR_TITLE" && echo RESYNC_PR_TITLE=yes || echo RESYNC_PR_TITLE=no
LOOM_COMMIT=$(jq -r .loom_commit .loom/install-metadata.json)
# 0. Provenance -- "behind" or "identical": the release is in 2AMLogic/loom's
#    main history, not a side branch. One scratch parent, $SCRATCH, holds the
#    extracted release and step 2's staging dir; step 2 removes it (#16243).
gh api "repos/2AMLogic/loom/compare/main...$LOOM_COMMIT" --jq .status
SCRATCH=$(mktemp -d) && gh api "repos/2AMLogic/loom/tarball/$LOOM_COMMIT" | tar -xz -C "$SCRATCH" && REL=$(printf '%s\n' "$SCRATCH"/*/)
# 1. Scope -- every changed file is resync output, none of it the repo's own.
#    DIFF_BASE is the merge base the PR's file list is measured from, as a full
#    commit id present in this checkout: only a modified .claude/settings.json
#    reads it, and an empty or unreadable one leaves that file OFF_SURFACE.
BASE_REF=$(gh api "repos/{owner}/{repo}/pulls/$PR_NUMBER" --jq .base.ref)
DIFF_BASE=$(gh api "repos/{owner}/{repo}/compare/$BASE_REF...$(git rev-parse HEAD)" --jq .merge_base_commit.sha)
gh api "repos/{owner}/{repo}/pulls/$PR_NUMBER/files" --paginate --jq '.[] | [.status, .filename] | @tsv' | resync_pr_scope "$REL" . "$DIFF_BASE"
# 2. Bytes -- exit 0: every copied file matches the release. Exit 2: read the
#    final `DRY RUN:` summary line (a counted update/remove/blocked: blocking;
#    only counted prunes: not). Any other exit: not proven. The rm comes after the
#    echo has read rc.
./.loom/scripts/resync-installed.sh --dry-run --output "$SCRATCH/staging" --source "$REL"; echo "rc=$?"
rm -rf "$SCRATCH"
```

`--output` is required from the `pr-<N>` worktree: a bare run there is refused
(#4563), and a dry-run removes its staging worktree itself. Read the **exit
code** first: `0` proves the bytes. On `2`, read the summary line
`DRY RUN: U file(s) would be updated, R would be removed, …, B blocked` — the
exit code is that arithmetic, and a prune alone also exits `2`. The table
decides on the counters, never on a verb: `would create` counts in `U`, and some
installer-rendered lines (`would update … (Loom-managed label block)`, `would
remove hooks/<name> (canonical Repo Skills guard present)`) move no counter, so
they cannot cause the `2`. `would add` / `would set` / `would refresh`
housekeeping is previewed on every run and counts nothing. The prune-only test:
`U` is `0`, `B` is `0`, and `R` equals the number of `would prune manifest
entry` lines.

Everything the block creates sits under `$SCRATCH`, and only the last line
removes it. Keep that `rm` after the `echo`: `$?` is read by the `echo` before
the `rm` runs, so the `rc=` printed is the dry-run's, never the `rm`'s. The
block is pasted step by step, not run as a script, so nothing removes
`$SCRATCH` for you when a step aborts — if step 0 or 1 fails, or you stop
before step 2, run `rm -rf "$SCRATCH"` yourself. The release tree alone is
~92 MB, and the `TMPDIR` of a shared dispatch worker is never swept between
sessions (#16243).

| Result | Meaning | Verdict |
|---|---|---|
| `RESYNC_PR_TITLE=no` | the title is neither resync PR form | this file does not apply: review the PR as any other, whatever the diff looks like |
| `RESYNC_PR_TITLE=yes`, `compare` `behind`/`identical`, scope `clean`, dry-run `0` | every copied file in the diff is upstream-identical | a defect in a `PAYLOAD` file is **not blocking**: file it upstream (below), link it, approve |
| `RESYNC_PR_TITLE=yes`, `compare` `behind`/`identical`, scope `clean`, dry-run `2` with `U=0`, `B=0` and `R` = the number of `would prune manifest entry` lines | every copied file in the diff is upstream-identical; `.loom/install-metadata.json` names a file already gone on disk and retired upstream, and that bookkeeping prune counts toward exit `2` (#14012, #16286) | as the `0` row — a defect in a `PAYLOAD` file is **not blocking**: file it upstream (below), link it, approve — and cite the pruned entries in the verdict |
| dry-run `2` with `U>0`, `B>0`, or `R` above the prune lines (any other `2`) | a copied file differs from or is missing against the release (`would update` / `would create`), a retired file is still present (`would remove`), or a local fix was withheld (`blocked`) | blocking, as today — name the files those lines list |
| a `REPO_OWNED` or `OFF_SURFACE` line | the PR changes a repo-owned file, or something the resync never writes | blocking, as today (`.loom/docs/repo-owned-files.md`) |
| a `compare` status other than `behind`/`identical`, any other exit, or the release or file list could not be read | not proven | blocking, as today — say what could not be read |

`MANAGED` files have no single upstream file: read each diff by hand, as
today. Only what the installer writes belongs there — the metadata re-stamp,
the `.gitignore`/`.gitattributes`/`.github/labels.yml` Loom-managed blocks, the
`package.json` stub's `version` removal, and `.loom/CLAUDE.md` /
`.loom/AGENTS.md`, which the release's `defaults/.loom/` template is installed
as byte for byte (#16398: no install date, no link rewrite). Any other
hunk is a repo-owned change and blocks.

**`.claude/settings.json` is the one `MANAGED` file the proof settles for you,
and only when the PR *modifies* it** (#16491). The file is repo-owned and no
byte-copy of `defaults/.claude/settings.json` (upstream carries no `hooks`
block; the installer renders one), so the classifier replays the release's own
`ensure_project_hook_wiring` in a scratch directory on the settings the PR's
diff base carries, wiring only the `.loom/hooks/` scripts the head holds
byte-identical to the release's `defaults/hooks/`, and requires the result to
equal the head's file as JSON (key order ignored, array order kept). A match
reads `MANAGED` and needs no hand-read. Anything else reads `OFF_SURFACE` and
blocks, as before: an extra permission, hook, edited command or changed
timeout; a wired script or launcher (`hook-wiring.sh`) that is not the
release's; invalid or unreadable JSON; a missing `DIFF_BASE`; a pin on the file.
An added, removed or renamed settings file never qualifies. A `dirty` line for
this file therefore means the PR changed more than the installer's wiring, not
that the proof is missing a case.

### File it upstream (Judge and Doctor)

**Search first, and never pin.** An open match gets a
comment with your evidence and this PR's link. A closed one gets a comment,
and a reopen only when you confirmed the defect is still on that repo's
`main`. Otherwise file one issue per defect, naming the installed path, its
`defaults/` counterpart, the release (`loom_commit` above), this PR, and —
kept apart — what you observed and what you only suspect ("Observed vs.
inferred", above). Pinning the file in `.loom/resync-ignore` is not a
response here; the ruling excluded it.

```bash
gh issue list -R 2AMLogic/loom --state all --search "<installed path> <symptom>"
./.loom/scripts/create-issue.sh --repo 2AMLogic/loom --label loom:triage --title "<defect>" --body-file <path>
```

## Judge: approve

**Then approve**, citing the upstream issue(s), and record
`no linked issue: intentional` — the PR is generated output with no issue of
its own. Never insert a closing keyword for the upstream issue into the PR
body: that issue must outlive this merge.

**Re-review after a `changes-requested` verdict** — a Doctor that filed upstream
and handed the PR back without a push ("Doctor: hand back with no push" below). Run the block again on this pass; if
all three still hold, this file is the disposition both gates ask for, and the
approval needs both flags: `--reviews-reconciled` citing every review and
thread id, one entry per finding — `filed upstream as 2AMLogic/loom#N:
<path> is byte-identical to <release>` — and `--overrules-prior` carrying the
same list, because the head did not move. A finding outside this section is
`still open` there, and the verdict stays `changes-requested`.

Nothing else is relaxed: CI, the rebase check, the review-reconciliation gate
and Champion's merge-risk hold apply as to any PR.

## Doctor: hand back with no push

When the PR is the case above and **every** finding sits in a `PAYLOAD` file, there is
nothing to fix here and nothing worth pinning, and routing it to the operator
is how two such PRs sat until they conflicted with `main`. Do not route it to
the operator: file upstream and hand the PR back to review. Run the proof
above in the checked-out PR head, then:

Scope `clean`, a `compare` status of `behind` or `identical`, and dry-run
exit `0` — or exit `2` that is a manifest prune alone ("Rule and proof" above
gives the counter test). A `REPO_OWNED` or
`OFF_SURFACE` file, a hunk the installer does not write in a `MANAGED` file
("Rule and proof" above says what belongs in each), a counted `would update` /
`would create` / `would remove` or `blocked`, or CI red is ordinary feedback: handle it as
usual, and this section does not apply.

Never edit the installed copy, and never pin the file for this case: the
ruling excluded pinning.

**Hand back with no push.** There is nothing to commit, so skip step 9; the
head is still `CLAIM_HEAD_SHA`. Run step 11 as written —
`loom-daemon forge doctor-handback $N --expected-head-sha "$CLAIM_HEAD_SHA"`
— and in the per-finding comment give each such finding exactly one status:
**disputed — filed upstream as `<url>`**: the file is byte-identical to
`2AMLogic/loom@<loom_commit>`, so the fix belongs there (#16050). Every other
finding keeps its own honest status.

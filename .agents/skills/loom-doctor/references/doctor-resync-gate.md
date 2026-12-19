<!-- loom-managed-skill -->
<!-- GENERATED FILE — DO NOT EDIT DIRECTLY.
     Produced by `loom-daemon generate-agent-skills` from
     defaults/.claude/commands/loom/doctor-resync-gate.md for skill loom-doctor.
     See runtime-adapters.md §5. To change this file, edit the source above
     and re-run the generator; CI (`loom-daemon generate-agent-skills
     --check`) fails if this file is stale. -->

# Doctor — Resync Drift Gate (#16126)

> **Reference file for [`doctor.md`](../SKILL.md)**.

On any PR whose title begins `chore(loom): resync installed Loom to v` or `chore: resync installed Loom surfaces`, run this gate in **both** Step 9 (Pin the lease) and `PR Has Merge Conflicts` after `workflow-lint` and before `version-check-gate.sh`:

```bash
# Resync drift gate (#16126): on a resync PR the correct content of every installed file is DEFINED by the pinned release, so a conflict resolution that keeps both sides of an installed path is always wrong — and nothing else compares the installed tree against that release (one such PR passed every CI check with 1 of 60 installed files diverged). Keyed on the title, so any other PR only reads it. Runs on every push from such a PR, not only after a conflict: whether one happened is exactly the belief that failed. Re-derives the tree with the real dry-run (--output is the only form legal from a worktree, #4563; .loom/resync-ignore pins and installer-rendered files are skipped, never drift): exit 0 = every copied file is the release's; 2 = drift, the lines above name the files; anything else = the check could not run. Both block the push. Fail closed: never treat silence as a pass. The manifest is part of that tree (#16188): consumers carry `.loom/install-metadata.json merge=ours` (#4528), so a merge of the base into the branch keeps the branch's installed_files verbatim and brings back every entry a resync on the base pruned (#14012), with no file behind it. The dry-run is its own detector here too (it previews that prune, `would prune manifest entry <path>`, and exits 2), so the gate reads those lines back only to name the entries and say the remedy: no second, looser detector, because the prune keeps on purpose what "any entry with no file" would flag (install-once files, an already-absent generated skill). Everything the gate creates sits under one scratch parent (RS_TMP: the extracted release, with the --output staging parent beneath it), removed on the pass path and on every abort after its creation — the TMPDIR of a shared worker is never swept between sessions (#16171).
RS_TITLE=$(gh pr view "$N" --json title --jq .title) || RS_TITLE=
[ -n "$RS_TITLE" ] || { echo "Aborting: cannot read the PR title, so cannot tell whether this is a resync PR. Do not push." >&2; exit 1; }
case "$RS_TITLE" in "chore(loom): resync installed Loom to v"*|"chore: resync installed Loom surfaces"*)
  RS_COMMIT=$(jq -r .loom_commit .loom/install-metadata.json 2>/dev/null) || RS_COMMIT=
  case "$RS_COMMIT" in ''|null) echo "Aborting: a resync PR, but .loom/install-metadata.json records no loom_commit — the pinned release is unknown. Do not push." >&2; exit 1 ;; esac
  RS_TMP=$(mktemp -d) || { echo "Aborting: resync drift gate could not get a scratch directory. Do not push." >&2; exit 1; }
  ( set -o pipefail; gh api "repos/2AMLogic/loom/tarball/$RS_COMMIT" | tar -xz -C "$RS_TMP" ) || { rm -rf "$RS_TMP"; echo "Aborting: could not read release $RS_COMMIT from 2AMLogic/loom. Do not push." >&2; exit 1; }
  RS_REL=$(printf '%s\n' "$RS_TMP"/*/); [ -d "$RS_REL/defaults" ] || { rm -rf "$RS_TMP"; echo "Aborting: release $RS_COMMIT has no defaults/ tree. Do not push." >&2; exit 1; }
  RS_RC=0; RS_OUT=$(./.loom/scripts/resync-installed.sh --dry-run --output "$RS_TMP/staging" --source "$RS_REL") || RS_RC=$?
  rm -rf "$RS_TMP"
  printf '%s\n' "$RS_OUT"
  RS_STALE=$(printf '%s\n' "$RS_OUT" | sed -n 's/^[[:space:]]*would prune manifest entry \([^[:space:]]*\).*/\1/p' | tr '\n' ' ')
  if [ -n "$RS_STALE" ]; then echo "Aborting: resync drift gate rc=$RS_RC — .loom/install-metadata.json lists installed_files entries with no file in the tree, so it is not the manifest a resync of this tree produces (#16188: a merge of the base into this branch keeps the branch's manifest under merge=ours, undoing the base's #14012 prune): ${RS_STALE% } — this gate removed its scratch before this line, so the --source the dry-run command above names is a deleted directory and that command is not runnable as written: re-extract release $RS_COMMIT first (gh api repos/2AMLogic/loom/tarball/$RS_COMMIT | tar -xz -C a fresh directory; its one child directory is the release root), then re-run the dry-run command above without --dry-run, into a fresh --output directory, with --source set to that root, apply what it stages as its summary instructs (that prune drops them), amend, and run this block again from its top. A 'would update' / 'would create' line above also names an installed file that is not release $RS_COMMIT's (a hand-resolved union): restore it from 2AMLogic/loom@$RS_COMMIT. Do not push and do not claim the conflict resolved." >&2; exit 1
  else [ "$RS_RC" = 0 ] || { echo "Aborting: resync drift gate rc=$RS_RC — rc=2: the installed file(s) the dry-run names above are not release $RS_COMMIT's (a hand-resolved union); restore each from 2AMLogic/loom@$RS_COMMIT and run this block again from its top. Any other rc: the check could not run. Do not push and do not claim the conflict resolved." >&2; exit 1; }
  fi
;; esac
# End resync drift gate (#16126)
```

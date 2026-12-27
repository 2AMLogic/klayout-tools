---
name: "release"
description: "Cut a release — pre-flight checks, semver decision, CHANGELOG, version bump, tag, and GitHub Release"
domain: repo
type: command
user-invocable: true
---

# /repo:release — Cut a Release

Guide a careful, interactive release. Every phase requires confirmation — **do not rush, and never push or tag without an explicit yes.** Version-bearing files and bump tools are discovered at release time. Deep seam tables, `pyproject` regex notes, and migration details live in `.claude/skills/repo/references/release-reference.md` (or `.agents/skills/repo/references/release-reference.md`).

## Usage

```
/repo:release                  # Interactive release from the default branch
```

`/repo:release` takes **no arguments**. Do not pass a bump level; select it at Phase 4. (Snippets spell shell positionals as `"${1}"` and awk fields as `$(0)`/`$(1)`.)

## Phase 0 — Load project release policy

Load `.repo/release-policy.md` if present and validate all `## seam: <name>` headers and `## version-source` data (`read:` + `bump:`).

**Read before running this step:** “Phase 0 policy validation” in `.claude/skills/repo/references/release-reference.md` (or `.agents/skills/repo/references/release-reference.md`). Run the policy validation block to list the bound seams and set `VS_READ` and `VS_BUMP` for later phases.

If any `WARNING:` prints, stop and ask **[c]** continue or **[a]** abort before Phase 1.

## Phase 1 — Pre-flight

> Seam `pre-flight` fires at the start of this phase (augment or replace).

```bash
release_branch=$(git branch --show-current) || exit 1
if [ -z "$release_branch" ]; then
  echo "Detached HEAD. Switch to origin's default branch before releasing." >&2
  exit 1
fi

# Phase 6 pushes to origin. Ask each push destination for its current HEAD.
push_urls=$(git remote get-url --push --all origin) || { echo "Configure the origin remote before releasing." >&2; exit 1; }
while IFS= read -r push_url; do
  # ls-remote applies fetch-side URL rewrites even to an expanded push URL.
  if ! lookup_url=$(git ls-remote --get-url -- "$push_url") || [ "$lookup_url" != "$push_url" ]; then
    echo "Cannot verify origin's push destination. Check Git's url.*.insteadOf rules before releasing." >&2
    exit 1
  fi
  remote_head=$(git ls-remote --symref -- "$push_url" HEAD </dev/null) || remote_head=""
  default_branch=$(printf '%s\n' "$remote_head" | sed -n 's|^ref: refs/heads/\([^[:space:]]*\)[[:space:]]HEAD$|\1|p')
  if [ -z "$default_branch" ]; then
    echo "Cannot determine origin's default branch. Check access to the push destination and its HEAD setting." >&2
    exit 1
  fi
  if [ "$release_branch" != "$default_branch" ]; then
    echo "On '$release_branch'. Switch to origin's default branch '$default_branch' before releasing." >&2
    exit 1
  fi
done <<< "$push_urls"

if [ -d ".github/workflows" ] && [ -n "$(find .github/workflows -maxdepth 1 -type f \( -name '*.yml' -o -name '*.yaml' \) 2>/dev/null | head -1)" ]; then
  gh run list --branch "$release_branch" --limit 5 --json name,conclusion --jq '.[] | "\(.name): \(.conclusion)"'
else
  echo "No CI workflows — using clean tree + zero blocking PRs as the gate"
fi
gh api "repos/{owner}/{repo}/pulls?state=open" --paginate --jq '.[] | "#\(.number) \(.title)"'
git status --porcelain
```

- Stop the release if the branch check fails. Non-zero `git status --porcelain` or failing CI → stop. Open PRs that should land first → ask.

## Phase 1.5 — CHANGELOG completeness gate

No-op if `CHANGELOG.md` is absent. Verify that each of the five most recent tags merged into HEAD has a header (format-agnostic: optional `v` and brackets, escaped dots). Only tags reachable from the release checkout count: a higher tag on an unmerged branch is not a release this checkout has shipped, so it needs no heading here. With no reachable tag there is nothing to check:

```bash
if [ ! -f CHANGELOG.md ]; then echo "(no CHANGELOG.md — skipping gate)"
else
  recent=$(git for-each-ref --sort=-v:refname --count=5 --format='%(refname:strip=2)' --merged HEAD refs/tags) || exit 1
  if [ -z "$recent" ]; then echo "(no tags reachable from HEAD — skipping gate)"
  else
    while IFS= read -r tag; do
      ver="${tag#v}"; ver_re="$(printf '%s' "$ver" | sed 's/\./\\./g')"
      grep -Eq "^##[[:space:]]+v?\[?${ver_re}\]?([[:space:]]|\$)" CHANGELOG.md && echo "ok: $ver" || echo "MISSING: $ver"
    done <<< "$recent"
  fi
fi
```

On any `MISSING:`, offer **[b]** backfill separately, **[c]** continue, or **[a]** abort.

## Phase 2 — Detect the version tool

First match wins (`declared-policy` outranks all heuristics; `poetry` stays ahead of `pyproject`; `pyproject` is scoped to `[project]`).

**Read before running this step:** “Phase 2 version-tool detection” in `.claude/skills/repo/references/release-reference.md` (or `.agents/skills/repo/references/release-reference.md`). Run the detection block with Phase 0's `VS_READ` and `VS_BUMP` to set `VERSION_TOOL` and `WHY`.

- Surface the tool (warn if `declared-policy` coexists with executable `scripts/version.sh`). If none detected, offer **[m]** manual (and offer to save `## version-source` in `.repo/release-policy.md`) or **[a]** abort.
- The built-in `cargo-workspace` bump uses the first `python3` on `PATH` with `tomllib` (Python 3.11+) or `tomli` to verify the workspace package version before updating the lockfile.
- **Cross-source reconciliation & drift gate:** If `VERSION_TOOL="npm"` and `VERSION` also exists, compare `package.json` vs `VERSION`; on mismatch, confirm using the latest git tag as tie-breaker. Run within-tool drift checks (`./scripts/version.sh check`, etc.).

## Phase 3 — Gather changes & decide the bump

```bash
last=$(git for-each-ref --sort=-v:refname --count=1 --format='%(refname)' --merged HEAD refs/tags) || exit 1
diff_base=${last:-$(git hash-object -t tree /dev/null)}
git log --oneline "${last:+$last..}HEAD" --
git diff --stat "$diff_base" HEAD --
```

`$last` is the highest-version tag merged into HEAD. A higher tag on an unmerged branch never sets the baseline, so the log and diff describe only what this checkout has shipped since its own last release. For a first release — no tag reachable from HEAD, which also covers a repository whose tags all sit on unmerged branches — the log includes all commits reachable from HEAD and the diff compares HEAD to the empty tree. Read the current version (`sh -c "$VS_READ"` for `declared-policy`, or tool command). Stop if the log has zero commits. Present semver analysis (**MAJOR** / **MINOR** / **PATCH**) and **ask the user to confirm or override.**

## Phase 3.5 — Version-citation check (advisory)

Now that `$NEW` is known, scan tracked markdown prose for citations of unshipped versions (repo#215, repo#228). **Advisory only — report and continue, never block the release.**

```bash
if [ ! -f CHANGELOG.md ]; then
  echo "(no CHANGELOG.md — skipping version-citation check)"
else
  V_PREFIX=""
  grep -Eq '^##[[:space:]]+v[0-9]' CHANGELOG.md && V_PREFIX='v?'
  # Anchored to version-boundary phrasing so dependency pins ("loom 0.18.0"),
  # image tags ("ubuntu:24.04"), and lockfile fields ("lockfileVersion: '9.0'") are ignored.
  LEADIN='(before|since|after|until|prior to|as of|as early as|starting (in|with)|introduced in|added in|removed in|deprecated (in|since)|available (since|as of)|released in|shipped in|requires( at least)?)'
  FOUND=0
  for f in $(git ls-files '*.md' | grep -v -x 'CHANGELOG.md'); do
    while IFS=: read -r lineno match; do
      ver="$(printf '%s' "$match" | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+')"
      [ "$ver" = "$NEW" ] && continue   # the version being cut is never flagged
      ver_re="$(printf '%s' "$ver" | sed 's/\./\\./g')"
      grep -Eq "^##[[:space:]]+v?\[?${ver_re}\]?([[:space:]]|\$)" CHANGELOG.md && continue
      echo "  CITED-UNSHIPPED: $f:$lineno: \"$match\""; FOUND=1
    done < <(grep -inoE "${LEADIN}[[:space:]]+${V_PREFIX}[0-9]+\.[0-9]+\.[0-9]+" "$f")
  done
  [ "$FOUND" = 0 ] && echo "ok: no prose cites an unshipped, non-target version"
fi
```

## Phase 4 — Draft the CHANGELOG

> Seam `pre-changelog-style` fires before drafting (augment or replace).

Match `CHANGELOG.md` format (or bootstrap Keep a Changelog if absent); iterate until approved.
- **Fold `## Unreleased` (at draft time):** if `^## Unreleased` exists, capture its bullets, deduplicate against git-log items by `#[0-9]+` (fuzzy fallback if unnumbered), run the coherence check (quote contradictory/duplicate pairs verbatim; silent when clean), and rename `## Unreleased` → `## X.Y.Z (date)` in place. (`pre-changelog-style (replace)` policies own folding themselves.)

## Phase 5 — Apply

> Seam `pre-apply` fires before this phase (augment or replace).

1. Insert the approved entry into `CHANGELOG.md`.
2. **Merged-work coverage check (advisory).** Select the release range again using Phase 3's tag rule — the highest tag merged into HEAD, else the whole history — and cross-reference its merged PRs against `CHANGELOG.md` (catches gaps like #182 and #171 while filtering out `docs: update WORK_LOG`). **Advisory only — report and continue, never block:**

   ```bash
   FILTER='^(feat|fix|security)(\(|:)'
   if last=$(git for-each-ref --sort=-v:refname --count=1 --format='%(refname)' --merged HEAD refs/tags) &&
      commits=$(git log --format='%H' "${last:+$last..}HEAD" --); then
     FOUND=0; READ_FAILED=0
     while IFS= read -r sha; do
       [ -n "$sha" ] || continue   # an empty range reads as one blank line
       if ! subject="$(git log -1 --format='%s' "$sha")" ||
          ! message="$(git log -1 --format='%B' "$sha")"; then
         echo "warning: changelog coverage could not read commit $sha" >&2
         READ_FAILED=1
         continue
       fi
       printf '%s\n' "$subject" | grep -Eq "$FILTER" || continue
       nums="$(printf '%s\n' "$message" | grep -oE '#[0-9]+' | tr -d '#' | sort -u)"
       [ -n "$nums" ] || continue   # no #N anywhere
       logged=0
       while IFS= read -r n; do
         grep -Eq "#${n}([^0-9]|\$)" CHANGELOG.md && { logged=1; break; }
       done <<< "$nums"
       [ "$logged" = 1 ] && continue
       printf '  UNLOGGED: %s\n' "$subject"; FOUND=1
     done <<< "$commits"
     if [ "$READ_FAILED" = 1 ]; then
       echo "warning: changelog coverage could not be completed because Git could not read every commit in the release range" >&2
     elif [ "$FOUND" = 0 ]; then
       echo "ok: every in-scope merged PR is referenced in this release's CHANGELOG entry"
     fi
   else
     echo "warning: changelog coverage could not be checked because Git could not read the release range" >&2
   fi
   ```

   For each `UNLOGGED:` line, confirm whether to draft a bullet or leave it unlogged. The block reads the commit list and each commit's numbers line by line, so it needs no shell option and behaves the same in Bash and zsh. A `warning:` line means the range or a commit could not be read: that part of the release is unchecked, not covered — resolve the Git error and run the block again.
3. **Show version-bearing files**, then bump (for non-self-committing tools, stage the bumped files + `CHANGELOG.md`, **commit** them (`git commit -m "chore: release v$NEW"`), then `git tag -a "v$NEW" -m "v$NEW"` — never tag an uncommitted bump; confirm `git show "v$NEW:<version file>"` carries `$NEW` before Phase 6 pushes; see `release-reference.md` for `npm`/`pyproject`/`declared-policy` details). The `npm` arm runs that procedure itself, so do not commit or tag again after it. Self-committing `npm version` refuses the tree step 1 edited (`Git working directory not clean`); `npm_release` bumps the files only, then commits and tags:

   For `cargo-release`, `bumpversion` or `bump2version`, prepend the **Phase 5 release functions** block from `.claude/skills/repo/references/release-reference.md` (or `.agents/skills/repo/references/release-reference.md`) to the block below. Run them together in the same shell.

   ```bash
   npm_release() {   # <level> -> one commit (CHANGELOG.md + package.json + tracked lockfile), then the tag
     local approved_changelog staged_tree release_commit lockfile
     local lockfiles=(package-lock.json npm-shrinkwrap.json)
     approved_changelog=$(git hash-object -- CHANGELOG.md) || return 1
     npm version "${1}" --no-git-tag-version || { echo "ERROR: npm version failed — nothing committed, no tag" >&2; return 1; }
     GOT="$(node -p 'require("./package.json").version')"
     [ "$GOT" = "$NEW" ] || { echo "ERROR: npm bump: package.json reads '$GOT', expected '$NEW' — nothing committed, no tag" >&2; return 1; }
     if ! git add -- CHANGELOG.md || [ "$(git rev-parse --verify --quiet :CHANGELOG.md)" != "$approved_changelog" ]; then
       echo "ERROR: review CHANGELOG.md against the approved notes before retrying the release" >&2
       return 1
     fi
     git add -- package.json || return 1
     for lockfile in "${lockfiles[@]}"; do
       if git ls-files --error-unmatch -- "$lockfile" >/dev/null 2>&1; then
         git add -- "$lockfile" || return 1
       fi
     done
     staged_tree=$(git write-tree) || return 1
     if ! (
       set -o pipefail
       git cat-file blob "$staged_tree:package.json" | node -e '
         const manifest = JSON.parse(require("fs").readFileSync(0, "utf8"));
         if (manifest.version !== process.argv[1]) process.exitCode = 1;
       ' "$NEW"
     ); then
       echo "ERROR: staged package.json must contain version $NEW. Check the index before retrying." >&2
       return 1
     fi
     for lockfile in "${lockfiles[@]}"; do
       if ! git cat-file -e "$staged_tree:$lockfile" 2>/dev/null &&
          ! git cat-file -e "HEAD:$lockfile" 2>/dev/null; then
         continue
       fi
       if ! (
         set -o pipefail
         git cat-file blob "$staged_tree:$lockfile" | node -e '
           const fs = require("fs");
           const expected = process.argv[1];
           try {
             const { version, packages = {} } = JSON.parse(fs.readFileSync(0, "utf8"));
             const root = packages[""];
             if (version !== expected || (root !== undefined && (!root || root.version !== expected))) {
               process.exitCode = 1;
             }
           } catch {
             process.exitCode = 1;
           }
         ' "$NEW"
       ); then
         echo "ERROR: staged $lockfile must be readable and contain version $NEW at the root and in the root package entry when present. Check the lockfile before retrying." >&2
         return 1
       fi
     done
     git commit -m "chore: release v$NEW" || return 1
     release_commit=$(git rev-parse --verify 'HEAD^{commit}') || return 1
     if ! git diff --exit-code --name-only "$staged_tree" "$release_commit" -- CHANGELOG.md package.json "${lockfiles[@]}"; then
       echo "ERROR: release file verification failed. Inspect local commit $release_commit before tagging or pushing." >&2
       return 1
     fi
     git tag -a "v$NEW" -m "v$NEW" "$release_commit"
   }
   case "$VERSION_TOOL" in
     version.sh)        ./scripts/version.sh bump <level> --tag ;;
     cargo-release)     release_commit cargo_bump_versions || exit 1 ;;
     cargo-set-version) cargo set-version --bump <level> --workspace && cargo update --workspace ;;
     cargo-workspace)
       toml_python=
       while IFS= read -r interpreter; do
         if "$interpreter" -c 'import tomllib' 2>/dev/null || "$interpreter" -c 'import tomli' 2>/dev/null; then
           toml_python=$interpreter
           break
         fi
       done < <(bash -c 'type -aP python3')
       if [ -z "$toml_python" ]; then
         echo "Cargo workspace bump requires a python3 on PATH with tomllib or tomli" >&2
         exit 1
       fi
       "$toml_python" - "$NEW" <<'PY' || exit 1
   import re
   import shutil
   import sys
   from pathlib import Path
   from tempfile import TemporaryDirectory

   try:
       import tomllib
   except ImportError:
       import tomli as tomllib

   def workspace_version(text):
       return tomllib.loads(text)["workspace"]["package"]["version"]

   manifest = Path("Cargo.toml").resolve(strict=True)
   new = sys.argv[1]
   text = manifest.read_bytes().decode("utf-8")  # retain CRLF and the final newline
   try:
       old = workspace_version(text)
   except (KeyError, TypeError, ValueError) as error:
       sys.exit(f"Cannot read [workspace.package].version in Cargo.toml: {error}")
   if not isinstance(old, str) or not re.fullmatch(r"[0-9A-Za-z.+-]+", new):
       sys.exit("Expected a string workspace version and a semver release target")
   if old == new:
       sys.exit(0)

   # Try one literal at a time in memory. Only the real key can change the
   # parsed workspace version, even if a dependency pin or example matches.
   assignment = r"""(?m)^[ \t]*(?:version|"version"|'version')[ \t]*=[ \t]*(["'])([0-9A-Za-z.+-]+)\1"""
   for match in re.finditer(assignment, text):
       if match[2] == old:
           start, end = match.span(2)
           candidate = text[:start] + new + text[end:]
           if workspace_version(candidate) == new:
               break
   else:
       sys.exit("Cannot update [workspace.package].version unambiguously in Cargo.toml")

   with TemporaryDirectory(dir=manifest.parent) as directory:
       staged = Path(directory) / "Cargo.toml"
       staged.write_bytes(candidate.encode("utf-8"))
       if workspace_version(staged.read_bytes().decode("utf-8")) != new:
           sys.exit("Staged Cargo.toml failed workspace version verification")
       shutil.copymode(manifest, staged)
       staged.replace(manifest)
   PY
       cargo update --workspace || exit 1
       ;;
     bumpversion|bump2version) release_commit bumpversion_bump <level> || exit 1 ;;
     poetry)            poetry version <level> ;;
     pyproject)         python3 -c 'import re,sys;p="pyproject.toml";t=open(p).read();n=re.subn(r"(?ms)(^\[project\][^\n]*\n(?:(?!^\[)[^\n]*\n)*?version[ \t]*=[ \t]*)([\"\x27])[^\"\x27\n]*\2",lambda m:m.group(1)+m.group(2)+sys.argv[1]+m.group(2),t,count=1);sys.exit("ERROR: no [project].version found in pyproject.toml") if n[1]==0 else open(p,"w").write(n[0])' "$NEW" && if [ -f uv.lock ] && command -v uv >/dev/null 2>&1; then uv lock; fi ;;
     npm)               npm_release <level> || exit 1 ;;
     version-file)      printf '%s\n' "$NEW" > VERSION ;;
     declared-policy)   sh -c "$VS_BUMP" _ "$NEW"; GOT="$(sh -c "$VS_READ")"; [ "$GOT" = "$NEW" ] || { echo "ERROR: declared bump: read '$GOT', expected '$NEW'" >&2; exit 1; } ;;
   esac
   ```

   The `cargo-release`, `bumpversion` and `bump2version` arms commit and tag themselves through `release_commit` so do not commit or tag again after them. `cargo release version` makes no commit, tag or push, and `--no-confirm` lets it run without a terminal prompt.

4. **Verify:** confirm version (and the workspace version for Cargo). Then verify the release tag by looking `v$NEW` up directly and requiring it to point at HEAD — the same check covers a bump tool that tags its own commit and the manual `git tag -a` above, and no other tag stands in for it. Also confirm that no `## Unreleased` heading survived. Get final confirmation.

    ```bash
    head_commit=$(git rev-parse HEAD) || exit 1
    tag_oid=$(git show-ref --verify --hash "refs/tags/v$NEW" 2>/dev/null) || { echo "ERROR: release tag v$NEW does not exist" >&2; exit 1; }
    tag_commit=$(git rev-parse -q --verify "$tag_oid^{commit}") || { echo "ERROR: release tag v$NEW does not point to a commit" >&2; exit 1; }
    [ "$tag_commit" = "$head_commit" ] || { echo "ERROR: release tag v$NEW points at $(git rev-parse --short "$tag_commit"), not HEAD $(git rev-parse --short "$head_commit")" >&2; exit 1; }
    if [ -f CHANGELOG.md ] && grep -Eq '^##[[:space:]]+Unreleased([[:space:]]|$)' CHANGELOG.md; then
      echo "ERROR: a ## Unreleased heading survived in CHANGELOG.md" >&2; exit 1
    fi
    echo "ok: v$NEW tags HEAD"
    ```

    If the exact tag is missing or its target does not resolve to the commit at HEAD, correct the tag and re-run the block before pushing in Phase 6.

## Phase 6 — Push & release

Seam boundaries: `pre-push`, `post-push`, `pre-github-release`. After explicit yes:

```bash
if ! git push --atomic origin "$(git symbolic-ref --short HEAD)" "refs/tags/v$NEW"; then
  echo "ERROR: release push failed — the branch and tag v$NEW are one atomic push, so if either was refused neither was updated. Resolve the rejection and retry the push before creating the Release." >&2
  exit 1
fi
```

The branch and the tag go out as **one atomic push**: if either ref is refused (the remote advanced, or the tag already exists there), git updates neither and the block exits non-zero — stop there, resolve the rejection and re-run the push; never go on to the Release. The explicit tag refspec carries lightweight and annotated tags alike.

If `.github/workflows/release.yml` (or release workflow) exists, extract notes with portable `awk` once into `NOTES_FILE` and create the Release:

```bash
extract_release_notes() {   # <version> -> writes matching CHANGELOG range to stdout
  awk -v v="${1}" '
    $(0) ~ "^##[[:space:]]+v?\\[?" v "([[:space:]]|\\]|$)" {f=1; next}
    /^##[[:space:]]/ {f=0}
    f' CHANGELOG.md
}

NOTES_FILE="$(mktemp)"
extract_release_notes "$NEW" > "$NOTES_FILE"
if [ ! -s "$NOTES_FILE" ]; then
  echo "ERROR: extracted release notes are empty — CHANGELOG header for $NEW not matched" >&2
  exit 1
fi
gh release create "v$NEW" --title "v$NEW" --notes-file "$NOTES_FILE" \
  || { echo "gh release create failed — retrying once after a short pause (tag-propagation lag)"; sleep 10; \
       gh release create "v$NEW" --title "v$NEW" --notes-file "$NOTES_FILE"; }
```

> **Antigravity CLI async note:** Antigravity's `run_command` caps synchronous foreground execution at 10s (`WaitMsBeforeAsync`). For long waits (e.g., `pre-github-release` `gh run watch`, publish workflows, or retry waits >10s), pass `NotificationTimeoutSeconds` and wait for reactive background task wakeup instead of multi-turn `sleep` polling.

## Phase 7 — Summary

Print `RELEASE COMPLETE` (Version, Tag, Tool, CHANGELOG, Release), then run any `post-summary` seam.

## Safety Rules

1. **Report first, act second** — never edit, commit, tag, or push without explicit confirmation.
2. **General by design** — discover tools/files at runtime; use `.repo/release-policy.md` seams for project steps and `CLAUDE.md` for advisory reminders.
3. **Never ship an empty release body or unverified declared bump** — abort on empty `NOTES_FILE` or mismatched `VS_READ`.
4. **Never pass positional arguments** to `/repo:release`; select the bump level interactively.

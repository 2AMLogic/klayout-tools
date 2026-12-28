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

Load `.repo/release-policy.md` if present and validate all `## seam: <name>` headers and `## version-source` data (`read:` + `bump:`). Full seam table and migration notes: `release-reference.md`.

```bash
POLICY_FILE=".repo/release-policy.md"
KNOWN_SEAMS="pre-flight pre-changelog-style pre-apply pre-push post-push pre-github-release post-summary"
AUGMENT_ONLY="post-push post-summary"
if [ ! -f "$POLICY_FILE" ]; then
  echo "(no $POLICY_FILE — running with built-in phases only)"
else
  echo "Project release policy: $POLICY_FILE"
  grep -E '^##[[:space:]]+seam:[[:space:]]*' "$POLICY_FILE" | while IFS= read -r header; do
    name="$(printf '%s' "$header" | sed -E 's/^##[[:space:]]+seam:[[:space:]]*//; s/[[:space:]]*\(replace\)[[:space:]]*$//; s/[[:space:]]+$//')"
    mode="augment"; printf '%s' "$header" | grep -Eq '\(replace\)[[:space:]]*$' && mode="replace"
    case " $KNOWN_SEAMS " in
      *" $name "*) case " $AUGMENT_ONLY " in
        *" $name "*) [ "$mode" = replace ] && echo "  WARNING: seam '$name' is augment-only — '(replace)' ignored" || echo "  bound: $name (augment)" ;;
        *) echo "  bound: $name ($mode)" ;;
      esac ;;
      *) echo "  WARNING: unknown seam '$name' — will NOT run" ;;
    esac
  done
fi

VS_READ="" ; VS_BUMP=""
if [ -f "$POLICY_FILE" ] && grep -Eq '^##[[:space:]]+version-source[[:space:]]*$' "$POLICY_FILE"; then
  VS_BODY="$(awk '/^##[[:space:]]+version-source[[:space:]]*$/{f=1;next} /^##[[:space:]]/{f=0} f' "$POLICY_FILE")"
  VS_READ="$(printf '%s\n' "$VS_BODY" | sed -nE 's/^-[[:space:]]*read:[[:space:]]*`(.*)`[[:space:]]*$/\1/p' | head -1)"
  VS_BUMP="$(printf '%s\n' "$VS_BODY" | sed -nE 's/^-[[:space:]]*bump:[[:space:]]*`(.*)`[[:space:]]*$/\1/p' | head -1)"
  if [ -n "$VS_READ" ] && [ -n "$VS_BUMP" ]; then echo "version-source declared (VERSION_TOOL='declared-policy')"
  else echo "  WARNING: '## version-source' incomplete/unparsed — expected '- read: \`…\`' and '- bump: \`…\`'"; fi
fi
```

If any `WARNING:` prints, stop and ask **[c]** continue or **[a]** abort before Phase 1.

## Phase 1 — Pre-flight

> Seam `pre-flight` fires at the start of this phase (augment or replace).

```bash
if [ -d ".github/workflows" ] && [ -n "$(find .github/workflows -maxdepth 1 -type f \( -name '*.yml' -o -name '*.yaml' \) 2>/dev/null | head -1)" ]; then
  gh run list --branch "$(git symbolic-ref --short HEAD)" --limit 5 --json name,conclusion --jq '.[] | "\(.name): \(.conclusion)"'
else
  echo "No CI workflows — using clean tree + zero blocking PRs as the gate"
fi
gh api "repos/{owner}/{repo}/pulls?state=open" --paginate --jq '.[] | "#\(.number) \(.title)"'
git status --porcelain
```

- Non-zero `git status --porcelain` or failing CI → stop. Open PRs that should land first → ask.

## Phase 1.5 — CHANGELOG completeness gate

No-op if `CHANGELOG.md` is absent. Verify recent tags each have a header (format-agnostic: optional `v` and brackets, escaped dots):

```bash
if [ ! -f CHANGELOG.md ]; then echo "(no CHANGELOG.md — skipping gate)"
else
  for tag in $(git tag --sort=-v:refname | head -5); do
    ver="${tag#v}"; ver_re="$(printf '%s' "$ver" | sed 's/\./\\./g')"
    grep -Eq "^##[[:space:]]+v?\[?${ver_re}\]?([[:space:]]|\$)" CHANGELOG.md && echo "ok: $ver" || echo "MISSING: $ver"
  done
fi
```

On any `MISSING:`, offer **[b]** backfill separately, **[c]** continue, or **[a]** abort.

## Phase 2 — Detect the version tool

First match wins (`declared-policy` outranks all heuristics; `poetry` stays ahead of `pyproject`; `pyproject` is scoped to `[project]`):

```bash
VERSION_TOOL="" ; WHY=""
if [ -n "$VS_READ" ] && [ -n "$VS_BUMP" ]; then VERSION_TOOL="declared-policy"; WHY=".repo/release-policy.md"
elif [ -x ./scripts/version.sh ]; then VERSION_TOOL="version.sh"; WHY="./scripts/version.sh"
elif command -v cargo-release >/dev/null 2>&1 && [ -f Cargo.toml ]; then VERSION_TOOL="cargo-release"; WHY="cargo-release"
elif command -v cargo-set-version >/dev/null 2>&1 && [ -f Cargo.toml ]; then VERSION_TOOL="cargo-set-version"; WHY="cargo-edit"
elif [ -f Cargo.toml ] && grep -q '^\[workspace\.package\]' Cargo.toml; then VERSION_TOOL="cargo-workspace"; WHY="Cargo workspace"
elif command -v bumpversion >/dev/null 2>&1 && { [ -f .bumpversion.cfg ] || [ -f setup.cfg ]; }; then VERSION_TOOL="bumpversion"; WHY="bumpversion"
elif command -v bump2version >/dev/null 2>&1 && [ -f .bumpversion.cfg ]; then VERSION_TOOL="bump2version"; WHY="bump2version"
elif command -v poetry >/dev/null 2>&1 && [ -f pyproject.toml ] && grep -q '\[tool.poetry\]' pyproject.toml; then VERSION_TOOL="poetry"; WHY="poetry"
elif [ -f pyproject.toml ] && grep -qE '^\[project\]' pyproject.toml && \
     awk '/^\[project\]/{f=1;next} /^\[/{f=0} f' pyproject.toml | grep -qE '^version[[:space:]]*='; then VERSION_TOOL="pyproject"; WHY="PEP 621"
elif command -v npm >/dev/null 2>&1 && [ -f package.json ] && grep -q '"version"' package.json; then VERSION_TOOL="npm"; WHY="npm"
elif [ -f VERSION ]; then VERSION_TOOL="version-file"; WHY="VERSION file"; fi
echo "${VERSION_TOOL:-<none>} — ${WHY:-no tool detected}"
```

- Surface the tool (warn if `declared-policy` coexists with executable `scripts/version.sh`). If none detected, offer **[m]** manual (and offer to save `## version-source` in `.repo/release-policy.md`) or **[a]** abort.
- **Cross-source reconciliation & drift gate:** If `VERSION_TOOL="npm"` and `VERSION` also exists, compare `package.json` vs `VERSION`; on mismatch, confirm using the latest git tag as tie-breaker. Run within-tool drift checks (`./scripts/version.sh check`, etc.).

## Phase 3 — Gather changes & decide the bump

```bash
last=$(git tag --sort=-v:refname | head -1)
git log "${last}..HEAD" --oneline
git diff "${last}..HEAD" --stat
```

Read current version (`sh -c "$VS_READ"` for `declared-policy`, or tool command). Stop if zero commits since `$last`. Present semver analysis (**MAJOR** / **MINOR** / **PATCH**) and **ask the user to confirm or override.**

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
2. **Merged-work coverage check (advisory).** Cross-reference merged PRs since `$last` against `CHANGELOG.md` (catches gaps like #182 and #171 while filtering out `docs: update WORK_LOG`). **Advisory only — report and continue, never block:**

   ```bash
   FILTER='^(feat|fix|security)(\(|:)'
   FOUND=0
   for sha in $(git log "${last}..HEAD" --format='%H'); do
     subject="$(git log -1 --format='%s' "$sha")"
     echo "$subject" | grep -Eq "$FILTER" || continue
     nums="$(git log -1 --format='%B' "$sha" | grep -oE '#[0-9]+' | tr -d '#' | sort -u)"
     [ -n "$nums" ] || continue   # no #N anywhere
     logged=0; for n in $nums; do grep -Eq "#${n}([^0-9]|\$)" CHANGELOG.md && { logged=1; break; }; done
     [ "$logged" = 1 ] && continue
     echo "  UNLOGGED: $subject"; FOUND=1
   done
   [ "$FOUND" = 0 ] && echo "ok: every in-scope merged PR is referenced in this release's CHANGELOG entry"
   ```

   For each `UNLOGGED:` line, confirm whether to draft a bullet or leave it unlogged.
3. **Show version-bearing files**, then bump (for non-self-committing tools, stage the bumped files + `CHANGELOG.md`, **commit** them (`git commit -m "chore: release v$NEW"`), then `git tag -a "v$NEW" -m "v$NEW"` — never tag an uncommitted bump; confirm `git show "v$NEW:<version file>"` carries `$NEW` before Phase 6 pushes; see `release-reference.md` for `pyproject`/`declared-policy` details):

   ```bash
   case "$VERSION_TOOL" in
     version.sh)        ./scripts/version.sh bump <level> --tag ;;
     cargo-release)     cargo release <level> --execute --no-publish ;;
     cargo-set-version) cargo set-version --bump <level> --workspace && cargo update --workspace ;;
     cargo-workspace)   sed -i.bak -E 's/^version = "[0-9.]+"/version = "'"$NEW"'"/' Cargo.toml && rm -f Cargo.toml.bak && cargo update --workspace ;;
     bumpversion)       bumpversion <level> --tag --commit ;;
     bump2version)      bump2version <level> --tag --commit ;;
     poetry)            poetry version <level> ;;
     pyproject)         python3 -c 'import re,sys;p="pyproject.toml";t=open(p).read();n=re.subn(r"(?ms)(^\[project\][^\n]*\n(?:(?!^\[)[^\n]*\n)*?version[ \t]*=[ \t]*)([\"\x27])[^\"\x27\n]*\2",lambda m:m.group(1)+m.group(2)+sys.argv[1]+m.group(2),t,count=1);sys.exit("ERROR: no [project].version found in pyproject.toml") if n[1]==0 else open(p,"w").write(n[0])' "$NEW" && if [ -f uv.lock ] && command -v uv >/dev/null 2>&1; then uv lock; fi ;;
     npm)               npm version <level> -m "chore: bump version to %s" ;;
     version-file)      printf '%s\n' "$NEW" > VERSION ;;
     declared-policy)   sh -c "$VS_BUMP" _ "$NEW"; GOT="$(sh -c "$VS_READ")"; [ "$GOT" = "$NEW" ] || { echo "ERROR: declared bump: read '$GOT', expected '$NEW'" >&2; exit 1; } ;;
   esac
   ```

4. **Verify:** confirm version, tag (`git tag --sort=-v:refname | head -1`), cargo workspace if applicable, and that no `## Unreleased` heading survived (`grep -Eq '^##[[:space:]]+Unreleased([[:space:]]|$)' CHANGELOG.md && exit 1`). Get final confirmation.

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

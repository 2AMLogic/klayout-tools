# `/repo:release` Reference

Deep reference for per-project release policy seams, version-source declarations, and multi-source/ecosystem apply details used by `commands/repo/release.md`.

## Extension points — per-project release policy

Projects customize `/repo:release` without forking it via **one** repo-root file: **`.repo/release-policy.md`**. Advisory reminders ("bump the protocol version when the API changes") stay in `CLAUDE.md`; `.repo/release-policy.md` holds procedural steps bound to named phase boundaries (**seams**) and optional `## version-source` data.

### Seam format & semantics

Each seam is an H2 heading `## seam: <name>` (optionally suffixed `(replace)`). Non-seam prose is ignored.

- **Augment (default):** policy steps run *in addition to* the phase's built-in action at that boundary.
- **`(replace)`:** policy steps stand in for the phase's default action (ignored with a warning on augment-only seams `post-push` and `post-summary`).

| Seam | Fires | Augment (default) | `(replace)` |
|---|---|---|---|
| `pre-flight` | start of Phase 1 | run policy steps, then built-in pre-flight checks | policy steps become the pre-flight gate; skip built-in checks |
| `pre-changelog-style` | before Phase 4 drafts | run policy steps (e.g. house style), then default draft + `## Unreleased` fold | policy steps produce the entry (and own folding `## Unreleased`) |
| `pre-apply` | before Phase 5 applies | run policy steps (e.g. extra manifests), then bump + commit + tag | policy steps perform bump/commit/tag; skip default apply dispatch |
| `pre-push` | before Phase 6 `git push` | run policy steps (final gate), then push | policy steps perform the push; skip default `git push` |
| `post-push` | after push succeeds | run policy steps | **augment-only** (`(replace)` ignored with warning) |
| `pre-github-release` | before `gh release create` | run policy steps (e.g. wait for publish workflows), then create Release | policy steps create/skip Release; skip default `gh release create` |
| `post-summary` | after Phase 7 summary | run policy steps (e.g. deploy docs/notify) | **augment-only** (`(replace)` ignored with warning) |

```markdown
# Release policy — my-project

## seam: pre-github-release

Hold the GitHub Release until publish workflows finish (`gh run watch <run-id>`).
On Antigravity CLI (10s synchronous `run_command` ceiling), launch `gh run watch` with `NotificationTimeoutSeconds` and wait for reactive background task wakeup instead of `sleep` polling.

## seam: post-summary

Deploy the docs site: `gh workflow run deploy-site.yml`.

## seam: pre-push (replace)

`git -c user.name="release-bot" push --atomic origin "$(git symbolic-ref --short HEAD)" "refs/tags/v$NEW"`
```

A `pre-push (replace)` policy performs the whole push, since the default one is skipped: keep the branch and the tag in one `--atomic` push.

### Unknown seams & `/loom:release` migration

Phase 0 validates every `## seam: <name>` against the known set and warns before Phase 1 proceeds if any name is unrecognized or `(replace)` is placed on `post-push`/`post-summary`.

All five seams from Loom's removed `/loom:release` carry over with identical names (`pre-changelog-style`, `pre-push`, `post-push`, `pre-github-release`, `post-summary`); `/repo:release` adds `pre-flight` and `pre-apply`.

### Declaring a version source (`## version-source`)

For versions in arbitrary source constants (e.g., Swift `AppVersion.current`, `CFBundle*`, module `__version__`) that Phase 2 heuristics cannot find:

```markdown
## version-source

- read: `sed -n 's/.*AppVersion\.current = "\(.*\)".*/\1/p' Sources/App/Version.swift`
- bump: `sed -i '' "s/AppVersion\.current = \".*\"/AppVersion\.current = \"${1}\"/" Sources/App/Version.swift`
```

- **Data, not a seam:** no `(replace)` suffix or augment/replace mode.
- **Precedence:** outranks every Phase 2 heuristic (including `scripts/version.sh`, warning if both exist).
- **Asymmetry guard:** Phase 0 warns if only one of `read:` or `bump:` is present.
- **Post-verify:** Phase 5 runs `sh -c "$VS_BUMP" _ "$NEW"` and immediately asserts `sh -c "$VS_READ"` equals `"$NEW"` before committing or tagging.
- **First manual release:** on `[m]` manual, offer to append `## version-source` to `.repo/release-policy.md` once the operator confirms both commands.

## Phase 2 & Phase 5 implementation notes

### Cross-source reconciliation (`VERSION` vs `package.json`) & drift gate

- If Phase 2 selects `npm` and a root `VERSION` file also exists, compare `package.json`'s `version` against `VERSION`. If they agree, keep `npm`; if they disagree, stop and confirm with the operator using the latest git tag as the tie-breaker.
- Within-tool drift (`./scripts/version.sh check`, `bumpversion --dry-run --allow-dirty`) runs before reading the version. `uv.lock` is a derived cache refreshed by Phase 5, not an independent source. `declared-policy` names one source so the drift gate is a no-op.

### `pyproject` PEP 621 apply branch

1. Line-anchored scoping (`(?:(?!^\[)[^\n]*\n)*?`) avoids stopping early on list keys (`classifiers`, `dependencies`, `keywords`) inside `[project]`.
2. Zero substitutions exit with `ERROR: no [project].version found in pyproject.toml`.
3. Quote character (`"` or `'`) is captured and preserved.
4. `uv.lock` is regenerated via `if [ -f uv.lock ] && command -v uv >/dev/null 2>&1; then uv lock; fi` (propagating real `uv lock` errors rather than masking with `|| :`) and staged alongside `pyproject.toml` and `CHANGELOG.md`.

### Phase 4 `## Unreleased` coherence check

Before producing the final draft, read captured `## Unreleased` bullets and git-log-derived items together as one release document and flag any **contradictory/superseded** or **near-duplicate** pairs by quoting both verbatim side by side. Report-and-confirm only; stay silent when clean.

### Phase 5 merged-work coverage notes

Matches `FILTER='^(feat|fix|security)(\(|:)'` so `docs: update WORK_LOG` or `build(deps): …` commits stay off the list. Confirm each `UNLOGGED:` item (PR cited under its closed issue `#N` rather than PR `#N`, or non-note-worthy internal refactor) one at a time.

### Phase 6 tag push & retry

- Phase 6 publishes the release branch and the tag in **one atomic push**: `git push --atomic origin "$(git symbolic-ref --short HEAD)" "refs/tags/v$NEW"`. Either ref is updated or neither is. The explicit tag refspec carries lightweight and annotated tags alike, so there is no `--follow-tags` (annotated tags only) and no `ls-remote` probe followed by a second push: run as two pushes, a rejected branch push (`! [rejected] main -> main (fetch first)`) did not stop the tag from landing on a commit the release branch never accepted, and the block still exited 0.
- A refused ref leaves the remote unchanged — a diverged branch keeps the tag unpublished, a tag that already exists on the remote keeps the branch unpublished — and the block exits non-zero, so the Release is never created for a push that did not land. Resolve the rejection and re-run the push.
- `--atomic` needs the remote's `atomic` capability (GitHub advertises it). A remote without it fails the push outright rather than falling back to two pushes. `commands/repo/tests/test-release-push-atomic.sh` runs the published block against a local bare remote.
- `extract_release_notes` uses portable `awk` (not GNU `sed \?` which fails on BSD/macOS) into `NOTES_FILE`, guards `[ ! -s "$NOTES_FILE" ]`, and passes `--notes-file "$NOTES_FILE"` to both initial and retry `gh release create` calls.
- On Antigravity CLI (10s synchronous `run_command` ceiling), use `NotificationTimeoutSeconds` for long CI/publish workflow waits (`gh run watch`) and rely on reactive background task wakeup rather than multi-turn `sleep` polling.

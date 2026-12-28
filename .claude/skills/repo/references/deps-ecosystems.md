# `/repo:deps` Reference — Ecosystems, Stale/Supersession & Merge Recovery

Detailed YAML scaffolding examples, PR classification mechanics, and sequential lockfile merge recovery for `commands/repo/deps.md`.

## Step 2 & 4 — Multi-directory scaffolding & ownership examples

- **Dependency-free check:** `jq '{dependencies, devDependencies, peerDependencies, optionalDependencies}' package.json`. Exclude any ecosystem where every manifest is installer-owned (under a tool root with `install-metadata.json`, remediated via `/repo:update-tools`) or dependency-free.
- **Plural `directories:` key:** When one ecosystem appears in multiple directories sharing one schedule/grouping/label policy, `directories:` collapses them into one `updates:` block (Dependabot still opens one PR per directory):

```yaml
  - package-ecosystem: "cargo"
    directories:
      - "/crates/alpha"
      - "/crates/beta"
      - "/crates/gamma"
    schedule:
      interval: "weekly"
    cooldown:
      default-days: 14
    groups:
      cargo-minor-patch:
        patterns: ["*"]
        update-types: ["minor", "patch"]
```

- **Risk-bearing exclusions:** Keep dependencies coupled to external binaries or services (e.g., `playwright-core`, `onnxruntime`, database drivers, native toolchains) ungrouped via `exclude-patterns` so majors and native minors get individual review.
- **Label refusal rationale:** Any label with `Applied by:` in its description (e.g., `loom:evaluating` — `Applied by: Champion only`) is off-limits to bots. Never run `gh label create`; omit `labels:` if no unrestricted label (`tier:maintenance`, `dependencies`, `chore`) exists.

## Step 8 — CI caveats, stale checks, annotations & supersession

- **CI status caveat:** Green CI proves only what workflows actually run. Check `.github/workflows/*.yml` for artifact-building steps (`docker build`, `terraform plan`, …); if none exist for a touched ecosystem, report **green but unverifiable by this repo's checks**.
- **Stale check:** Inspect targeted manifests **and lockfiles** on the current remote base using ecosystem version/range semantics (never lexical ordering or title matching). A permissive range (`^1.0.0`) does not prove the lockfile isn't pinned to vulnerable `1.0.0`. For security fixes, confirm the resolved version is outside the advisory's affected range. For GitHub Actions, compare pins in every workflow/action file. Ambiguous/partially satisfied PRs stay pending.
- **GitHub Actions deprecation annotations:** Diff `check-runs` annotations between base SHA and PR head SHA to spot majors that clear deprecation warnings (e.g. Node.js 20 deprecated):

```bash
gh api "repos/OWNER/REPO/commits/$SHA/check-runs" --jq '.check_runs[].id' \
  | while read -r id; do
      gh api "repos/OWNER/REPO/check-runs/$id/annotations" --jq '.[].message'
    done
```

- **Sibling supersession:** Compare `(dependency, proposed version)` maps extracted from manifest hunks across all open bot PRs:

```bash
for n in <PR numbers>; do
  echo "== #$n"
  gh api "repos/OWNER/REPO/pulls/$n/files" --paginate \
    --jq '.[] | select(.filename == "package.json") | .patch'
done
```

  A PR wholly contained in another open PR (every touched dependency is at least as new in the sibling) is **superseded** — propose closing it with a cross-reference, never merging it. Partial containment is NOT supersession.

  Example table & summary split:

```
OPEN DEPENDENCY PRs
===================
| PR  | Ecosystem      | Update                     | Type  | CI    | Note                              |
|-----|----------------|----------------------------|-------|-------|-----------------------------------|
| #12 | github-actions | actions/checkout 4 → 5     | MAJOR | green | clears "Node.js 20 deprecated"    |
| #13 | npm            | 6 packages (minor + patch) | minor | green | grouped                           |
| #14 | npm            | playwright-core 1.4 → 2.0  | MAJOR | red   | browser binary coupling           |
| #15 | npm            | @biomejs/biome 2.5.5 → 2.5.6 | patch | green | stale — base lockfile already resolves 2.5.7 |
| #16 | npm            | wrangler ^4.136.1 + sharp    | minor | green | superseded by #13 — close, don't merge      |

5 open, 2 majors, 1 stale — already satisfied by manifest, 1 superseded by a sibling
```

  Exclude stale and superseded PRs from the majors count; omit the superseded clause when zero are superseded.

## Step 9 — Sequential lockfile merges, async waits & rebase recovery

- **Base-only mergeability illusion:** GitHub computes `MERGEABLE` / `CLEAN` against the base branch independently per PR, so every PR in a lockfile-bearing queue can read `CLEAN` simultaneously and conflict pairwise.
  - Lockfile ecosystems (`package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `Cargo.lock`, `poetry.lock`, `uv.lock`, `Gemfile.lock`, `go.sum`): **merge strictly one at a time**, superseding PRs first, and re-verify survivors against the moved base.
  - Lockfile-free ecosystems (`github-actions`, `docker`): batch only when file lists from step 8 do not overlap.
- **Re-poll mergeability (`UNKNOWN` window):** After a merge invalidates siblings, GitHub reports `mergeStateStatus: UNKNOWN` for ~20s before settling to `CLEAN` or `DIRTY`/`BLOCKED`.
  - On **Antigravity CLI**, `run_command` caps synchronous execution at 10s (`WaitMsBeforeAsync`). Use `NotificationTimeoutSeconds` for CI/merge-state waits (e.g., running the `UNKNOWN` poll in background or `gh pr checks --watch`) and rely on reactive background task wakeup instead of multi-turn `sleep` polling.
- **Recovering a `DIRTY` bot branch:** `gh pr update-branch` fails on conflicts. Ask the bot to recompute on the new base (confirm-first write, never under `--check`):
  - Dependabot: `gh pr comment <N> --body "@dependabot rebase"`
  - Renovate: tick the PR body's "Rebase/retry" checkbox or comment its rebase trigger.
  - **Simple PRs** rebase in place (same PR number); **grouped PRs** close and reopen under a **new PR number** — re-run step 7 after a grouped rebase.

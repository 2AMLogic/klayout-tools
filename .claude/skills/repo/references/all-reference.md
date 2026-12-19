# `/repo:all` Reference

Deep rationale, examples, and edge-case notes for `commands/repo/all.md`.

## Stage 1 — Why tracked orphans belong in Audit

- Untracked orphans (build outputs never committed, empty dirs) belong to Tidy in stage 5 so they are not placed behind two different gates in one run.
- Tracked orphans are never folded into Tidy's auto-applied SAFE tier: removing a tracked file is a repo change (`git rm`) recoverable only from history, and "nothing references it" is evidence rather than proof (a standalone script, runtime path-opened fixture, and dead file look identical to grep).
- Deferring declined or unoffered tracked orphans into `## Final Summary` prevents findings from appearing only in the audit report and dropping out of the run summary.

## Stage 2 — Early sync-and-switch rationale

- Moving only the reversible `sync-and-switch` half (`git fetch`, `git checkout "$default"`, `git pull --ff-only`) ahead of Scrub/Docs/Tidy/Update tools avoids scanning stale branch history or creating doc/gitignore edits on a pushed PR branch that is behind `origin/<default>`.
- **Never-pushed branches** (`ahead_of_upstream=""`) and **dirty working trees** (`wt_clean != yes`) remain ineligible so no local work is stranded or stashed across a branch switch.
- **Loom-managed dirty primary checkouts:** `check-main-clean.sh --quarantine` can stash uncommitted primary-checkout edits (`loom-quarantine: run=<sweep-id> issue=<N>`). Warning before Docs explains why Docs stage commits fixes to a dedicated worktree or hygiene branch instead of leaving them uncommitted.
- **Checkout failure vs. `--ff-only` pull failure:** A failed checkout leaves `HEAD` unchanged (e.g., `fatal: '<default>' is already used by worktree at '<path>'`); a failed `--ff-only` pull after checkout leaves the run on a diverged local default branch, so later stages read that copy and must say so.

## Stage 3 — Scrub flag boundaries

- Never pass `--deep`, `--owner`, or `--forks` from `/repo:all`: `--owner` enumerates all public repos on the forge, `--forks` walks fork networks recursively (both consume API budget and minutes), and `--deep` emits high-volume history-only/network-topology hits (e.g., internal hostnames in `Co-authored-by:` trailers) that train operators to skim past live findings.
- Exit code `2` (no `gh`, unauthenticated, mid-scan API failure) is inconclusive rather than clean; report and continue.

## Stage 6 — Dependency summary & alerts rationale

- `automated-security-fixes` and `vulnerability-alerts` only reflect configuration flags; `/dependabot/alerts?state=open` is the separate endpoint that reveals live open vulnerabilities (including alerts blocked behind lockfile pins or overrides that generate zero PRs).
- Including `no CI — local checks substituted; add a workflow` prevents a bare PR count from reading as CI-verified when `.github/workflows/` is absent.

## Final Summary — Persistence & Loom destinations

- Concurrent writers (another agent, `git stash`, Loom sweep quarantine) can revert a stage's working-tree edits between apply and summary print; re-verifying disk state immediately before printing keeps `N fixed` truthful and isolates reverted items on their own line (`reverted after apply — needs re-run`).
- For Loom-managed repos, `Docs:` and `Audit:` (when gitignore rules were edited) report the destination chosen by `[[docs]]`' canonical ladder so the operator knows whether edits are safely committed or `uncommitted, at risk`.

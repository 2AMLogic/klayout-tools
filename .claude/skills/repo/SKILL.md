---
name: "Repo Skills"
description: "General repository hygiene and environment tools — audits, cleanup, branch/worktree pruning, link checking, and browser automation setup"
domain: repo
type: skill
user-invocable: false
---

# Repo Skills

General-purpose tools for keeping a git repository healthy and productive.
Hygiene commands **apply safe, reversible fixes by default** and report each
change; pass `--ask` to review and confirm first. Irreversible actions
(deleting branches, worktrees, stashes, untracked files, or creating
infrastructure) always require explicit opt-in and pass a permanent-loss check.
Consequential commands (`orphans`, `update-tools`, `deps`, `followups`,
`release`, `sudo`) always confirm first. `browser` inspects the Browser Use CLI,
skills, auth, and optional cloud credits, asking before local installs or upgrades.

## Commands

| Command | What it does |
|---------|--------------|
| [[help]] | Explain the installed `/repo:*` commands — what each does, where to start |
| [[all]] | Full hygiene pass in order — audit, scrub, docs, tidy, update-tools, reset — safe fixes by default, destructive steps gated |
| [[audit]] | Full read-only sweep — runs all hygiene checks, produces a summary report |
| [[scrub]] | Public-surface scrub — scan code, history, issues, PRs, and forks (`scripts/repo/repo-scrub-forks.sh`) for sensitive identifiers; report-only |
| [[reset]] | Back to baseline — review stale worktrees/branches/stashes, sync with remote, return to the default branch |
| [[handoff]] | Roll the session safely — file follow-ups, reset, check for a CLI update, write a handoff note for the next session |
| [[tidy]] | Tidy up — build artifacts, caches, temp files, empty dirs |
| [[release]] | Cut a release — pre-flight, semver, CHANGELOG, version bump, tag, GitHub Release (supports `.repo/release-policy.md`) |
| [[host-optimize]] | Prepare a Mac/Linux box for heavy Loom/agent builds — audit Gatekeeper, backup churn, build bloat; safe fixes auto, consequential gated |
| [[browser]] | Check Browser Use CLI, skills, authentication, and cloud account health; offer local installs/upgrades with confirmation |
| [[sudo]] | Opt-in passwordless-sudo setup — install a `visudo`-validated `/etc/sudoers.d` drop-in (`ALL` or scoped commands); confirm-first with rollback |
| [[update-tools]] | Check installed tool packages (Loom, Anvil, …) against their sources and offer updates |
| [[deps]] | Third-party dependency currency — reconcile org policy, Dependabot-first setup with cooldown (Renovate opt-in), and bot PRs; report-only under `--check` |
| [[optimize-ci]] | Audit GitHub Actions for wasted CI minutes (`scripts/repo/repo-optimize-ci.py`) — path filters, caches, superseded runs; report-only unless `--apply` |
| [[org-policy]] | Preview or deploy canonical 2AMLogic/repo preferences to `owner/.github` via a policy PR |
| [[decide]] | Put operator decisions to the operator as ranked options — best to worst with why — so they can answer with a number |
| [[followups]] | Capture follow-on work from this session and file it as issues — here or in upstream tool repos, confirm-first |
| [[branches]] | Branch & worktree hygiene — merged PRs, orphaned branches, stale worktrees |
| [[gitignore]] | Gitignore hygiene — over-ignored files, under-ignored build artifacts |
| [[docs]] | Documentation health — content accuracy, README structure, cross-references (canonical docs command) |
| [[links]] | Internal cross-references — markdown links, CLAUDE.md paths, skill graph |
| [[orphans]] | Files with no references — dead scripts, stale data, outputs without sources |
| [[readme]] | README accuracy vs actual directory contents |

## When to Use

- After finishing a task, to return to a known-good state (`reset`)
- After a large refactor or import (`audit`, `docs`)
- When the working tree or branches feel messy (`tidy`, `orphans`, `branches`)
- Before turning a host into a heavy build machine (`host-optimize`) or unblocking SSH `sudo` (`sudo`)
- Periodically for tool/dependency currency (`update-tools`, `deps`) or CI efficiency (`optimize-ci`)
- To preview/install org dependency preferences (`org-policy`) or audit public exposure (`scrub`)

## Safety Rules

1. **Apply safe fixes, gate destructive ones.** Reversible fixes apply by default and are reported; `--ask` confirms first. Irreversible deletions or infrastructure changes always show the plan, pass the permanent-loss check, and require explicit opt-in.
2. **Scope matters.** Most hygiene commands accept an optional path argument (e.g. `/repo:readme docs/`); otherwise they scan the full repo.
3. **General by design.** Read repo-specific conventions from the repo's own files (`CLAUDE.md`, `.env`, `.repo/`), never hardcoded.
4. **Don't be noisy.** Flag only real issues or confusion.

## Destructive-command guard (PreToolUse hook)

To see which commands run, check the `Bash` matcher under `hooks.PreToolUse` in `.claude/settings.json`. The installer defers to another tool's hook when its registered Bash command contains `guard-destructive.sh`. A command such as `./hooks/safety-check.sh` can run alongside the Repo Skills guard.

**Copy installs (default).** The installer normally registers `.claude/skills/repo/hooks/guard-destructive.sh`. When it defers, it keeps the other hook, skips installing its own guard, and removes any stale Repo Skills guard script or symlink and its matching hook entry. Check `guardHookInstalled` in `.claude/skills/repo/install-metadata.json` for the installer's decision. Both deferral and `--no-guard` record `false`. A copy-mode opt-out leaves any earlier guard script and wiring in place.

**Linked installs (`--link`).** The installer normally registers a Bash command that invokes the channel's `hooks/dispatch.sh`. Deferral or `--link --no-guard` removes any previous Repo Skills Bash dispatcher entry and preserves other tools' hooks. Linked installs record the opt-out as `"guardHook": "disabled"` in `.repo/install-metadata.json` and omit `guardHookInstalled`.

When the Repo Skills guard runs, it applies these rules.

- **Blocks** catastrophic operations: `rm -rf` on `/`/`$HOME`/system dirs (lexically normalized), out-of-repo `rm` targets (`rmScope`), force-push to `main`/`master`, fork bombs, `curl … | sh`, `gh repo delete`/`archive`, `docker system prune`, cloud destruction (`aws s3 rb`, `aws cloudformation delete-stack`, `az … delete`, `gcloud … delete`), lifecycle commands (`halt`/`reboot`/`poweroff`/`shutdown`/`init 0|6`), SQL DDL/DML (`DROP`/`TRUNCATE`/`DELETE` without `WHERE`), and build/scratch dirs pointing onto `tmpfs`/`ramfs` (`tmpfsScratch`, explicit and ambient).
- **Asks** on risky-but-legitimate ops: `git push --force` / `git reset --hard` (`forceScope`), `git clean -fd`, `git stash pop|drop|clear` (`stashScope`), un-isolated `git read-tree`, mutating cloud verbs (`aws ec2 run|terminate|stop-…`, `aws s3 cp|rm|sync`, `docker rm|stop|…`), `aws iam delete`, `kubectl delete`, `gh release delete`, credential reads (`cat ~/.ssh/…`).
- **Allows** scoped deletes (`rm -rf node_modules`, `/tmp` subpaths) and read-only commands (`git status`, `ls`, `grep`, …) via fast path.

**Deferral by other tooling is conditional.** When Loom's `.loom/hooks/guard-destructive.sh` dispatcher is registered, it runs the canonical Repo Skills guard only if that file is readable and passes all four probes. It checks for the `repo#29` version marker, `worktree-write-confinement`, masking of both `gh --search` and `jq --arg`/`--argjson` values, and `gh-comment-body-literal-at`. If the canonical file is missing, unreadable, or fails any probe, Loom runs its vendored `guard-destructive-generic.sh` if readable.

This selection switches which guard runs entirely. For bare `aws iam delete-role`, both copies now ask (#914). The Repo Skills guard denies `az … delete` and `gcloud … delete` by default. The vendored guard asks.

### Configuring per repo

Resolution order: `REPO_*` env var (wins) → legacy `LOOM_*` env var → `guards.<key>` in the first of these config files that defines it → default (`0`/`false`/`no` and `1`/`true`/`yes`):

1. `.repo/config.json` — consumer-owned; the only config home a linked install has (`.claude/skills/repo` is a symlink into the shared version tree there and carries no `config.json`). `install.sh` migrates a copy-mode `config.json` into it.
2. `.claude/skills/repo/config.json` — copy-mode's own home.
3. `.loom/config.json` — legacy.

Exception: `guards.engine` is not yet read from `.repo/config.json` unless another tier file also contains the text `"engine"` (the engine switch's trigger scan skips `.repo/config.json`, #1182). In a linked install, select the engine with `REPO_GUARD_ENGINE`.

| Toggle | Env var (wins) | Legacy env var | Config key | Default |
|--------|----------------|----------------|------------|---------|
| Read-only fast path | `REPO_GUARD_READONLY_FASTPATH` | `LOOM_GUARD_READONLY_FASTPATH` | `guards.readOnlyFastPath` (+ `guards.readOnlyFastPathExtra`) | on |
| ASK-tier positional-arg masking allowlist | — (config-only) | — | `guards.positionalMaskAllowlist` (never `grep`/`egrep`/`fgrep`/`rg` or `cp`/`mv`/`tee`/`sed`) | `[]` |
| SQL DDL/DML | `REPO_GUARD_SQL` | `LOOM_GUARD_SQL` | `guards.sqlDdl` | on |
| Cloud CLI (mutating asks + `az`/`gcloud` delete denies; `aws iam delete` always asks) | `REPO_GUARD_CLOUD` | `LOOM_GUARD_CLOUD` | `guards.cloudCli` | on |
| Reversible-GitHub asks (`gh pr/issue close`, `gh label delete`) | `REPO_GUARD_REVERSIBLE_GH` | `LOOM_GUARD_REVERSIBLE_GH` | `guards.reversibleGh` | **off** |
| rm scope (`repo` denies outside-repo/temp; `off`/`permissive` legacy) | `REPO_RM_SCOPE` | `LOOM_RM_SCOPE` | `guards.rmScope` | `repo` |
| rm allowed dirs outside repo (absolute lexical paths) | — (config-only) | — | `guards.rmAllowDirs` | `[]` |
| Force-op branch scope (`all` / `protected` / `off`) | `REPO_FORCE_SCOPE` | `LOOM_FORCE_SCOPE` | `guards.forceScope` | `all` |
| tmpfs build/scratch dir guard | `REPO_GUARD_TMPFS_SCRATCH` | `LOOM_GUARD_TMPFS_SCRATCH` | `guards.tmpfsScratch` | on |
| Decision telemetry log | `REPO_GUARD_DECISION_LOG` (`…_FILE`) | `LOOM_GUARD_DECISION_LOG` (`…_FILE`) | `guards.decisionLog` | **off** |
| Engine (`bash`, `rust`, `shadow`) | `REPO_GUARD_ENGINE` | — | `guards.engine` | `bash` |

Only an explicit `false` disables on-by-default guards; opt-in guards are the inverse.

```json
// .repo/config.json (or .claude/skills/repo/config.json in copy mode)
{ "guards": { "sqlDdl": false, "cloudCli": true, "forceScope": "protected" } }
```

For Loom deferral parity, `positionalMaskAllowlist` exclusions, `tmpfsScratch` mount/ambient rules, and `rmScope` unresolved-variable policy, see `.claude/skills/repo/references/guard-config.md` (or `.agents/skills/repo/references/guard-config.md`).

## Handoff-note hook (SessionStart)

`session-start-handoff.sh` runs on `SessionStart` (`startup`, `resume`) and injects `.claude/handoff.md` via `hookSpecificOutput.additionalContext` (full body up to `MAX_BODY_BYTES` 10 KB, outline above; staleness warning past 7 days). It is read-only, silent when absent, fails open (exit 0), and skips `/clear`. From a linked worktree with no note of its own it reads the main checkout's note, where `/repo:handoff` writes one so that it survives the worktree's removal. Export `REPO_HANDOFF_SIBLING_ROOT=<dir>` to list sibling repos with handoff notes when the current repo has none (see `.claude/skills/repo/references/guard-config.md` or `.agents/skills/repo/references/guard-config.md`).

## Refreshing this install (`resync-installed.sh`)

```bash
.claude/skills/repo/scripts/resync-installed.sh --dry-run   # report drift, write nothing
.claude/skills/repo/scripts/resync-installed.sh             # apply
```

Idempotent C7 refresh ([tool-package installer contract](https://github.com/2AMLogic/repo/blob/main/INSTALLER-CONTRACT.md)) from the source clone in `.install-local.json` (skips `--dev` symlinks, never deletes unknown files; exit `0` clean, `2` drift, `1` error). Hook wiring, `CLAUDE.md`, and `.gitignore` stay with `install.sh`.

### Repo-owned files (`.claude/skills/repo/resync-ignore`)

List target-relative paths (one per line, trailing `/` for subtrees, `#` comments allowed) in `.claude/skills/repo/resync-ignore` to protect local edits across installs/resyncs (C10; `install-metadata.json` and `.install-local.json` cannot be pinned). Prefer per-repo extension points (`.repo/scrub.toml`, `.repo/scrub-local-checks.md`, `.repo/release-policy.md`) before pinning.

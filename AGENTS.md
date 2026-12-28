<!-- BEGIN LOOM ORCHESTRATION (AGENTS) -->
This repository uses [Loom](https://github.com/rjwalters/loom) for AI-powered development orchestration (dual-runtime: Claude Code reads `CLAUDE.md`; OpenAI Codex CLI and other AGENTS.md-aware runtimes read this file). See the Loom repository for the full guide (roles, labels, worktrees, configuration). When installed, Loom also writes a locally-substituted copy of the runtime-neutral guide to `.loom/AGENTS.md`.
<!-- END LOOM ORCHESTRATION (AGENTS) -->

Before running `.loom/scripts/resync-installed.sh` without `--dry-run`, read
[Resync on a shared worker](docs/loom-pin-drift.md#resync-on-a-shared-worker):
a plain apply can install user-level Loom files on a shared worker unless it
opts out.

Before queueing a PR that adds or modifies `src/klayout_tools/*.py`, run the
[scoped coverage floor check](docs/guides/test-coverage.md#pre-queue-scoped-check)
on the changed modules with only their test files, and record the selected
modules, the test command and the result in the PR test plan or review
evidence, or why it could not be run. PR CI collects no coverage, so a floor
breach otherwise surfaces only when the merge queue ejects the PR. Builders,
Doctors and Judges all apply this.

<!-- BEGIN REPO-SKILLS -->
This repository has [Repo Skills](https://github.com/2AMLogic/repo) v0.31.11 installed —
general repository hygiene and environment workflows invoked as `/repo-<command>` in
Antigravity CLI (`agy`) or `$repo-<command>` in Codex CLI. Run `/repo-help` (`$repo-help`
in Codex) for the command list, or see `.agents/skills/repo/SKILL.md` for the full guide.
Hygiene commands apply safe, reversible fixes by default and report each change; run with
`--ask` to review first, and `--prune` to allow irreversible removals. Managed by
`install.sh` — edit outside the markers only.
<!-- END REPO-SKILLS -->

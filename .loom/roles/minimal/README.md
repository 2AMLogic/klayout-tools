# Minimal Loom Role Contracts (`defaults/roles/minimal/`)

Concise (<2.3 KB, ~220–350 word) descriptive role contracts for all 9 autonomous Loom roles (`builder`, `judge`, `curator`, `doctor`, `champion`, `guide`, `auditor`, `architect`, `hermit`), inspired by *Freehand: The Bitter Lesson Comes to Agent Harnesses* (`arXiv:2612.02442`) and validated across 94 paired trials (`docs/research/scaffolding-ablation-2026-12.md`).

## Design Principle

Loom's mechanical invariants live in `loom-daemon`, `.loom/hooks/`, and `.loom/scripts/` (`forge check-claim`, `worktree.sh`, `preflight`, `create-pr.sh`, `post-verdict.sh`, `doctor-handback`, `merge-pr.sh`, `curation-complete`), not in 100–728 KB of procedural prompt prose.

These contracts state **only**:
1. **Outcome & quality bar** (including anti-accretion authority: prefer simplifying or removing harmful scaffolding over layering new special cases).
2. **Mechanical state-transition commands** (whose own exit codes and error messages enforce preconditions).
3. **Hard verification gates** (`buildGate` / tests / CI).

How to explore the codebase, write scripts, structure tests, and debug failures is left entirely to the model.

## Enabling

Configure `runtimes.promptProfile` (or per-role `runtimes.rolePromptProfiles.<role>`) to `"minimal"`, `"freehand"`, `"slim-tools"`, or `"auto"` in `.loom/config.json`, or set `LOOM_PROMPT_PROFILE` in the environment. Default (`"stock"`) preserves `defaults/roles/*.md` unchanged. Installed consumer copies sync automatically to `.loom/roles/minimal/*.md`.

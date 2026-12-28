---
name: "tidy"
description: "Tidy up the repository — build artifacts, caches, temp files, empty dirs"
domain: repo
type: command
user-invocable: true
---

# /repo:tidy — Tidy Up

Sweep the working tree for clutter: inventory candidates, categorize by confidence, delete **SAFE** junk by default, keep **CACHE** unless `--caches` is passed, and always present **ASK** items for human approval. Deep cost tables and rationale live in `.claude/skills/repo/references/tidy-reference.md` (or `.agents/skills/repo/references/tidy-reference.md`).

## Usage

```
/repo:tidy                    # Inventory, delete SAFE junk (caches kept), report; ASK items presented
/repo:tidy --caches           # Also clear regenerable caches (__pycache__/, dist/, .mypy_cache/, …)
/repo:tidy --ask              # Walk every category interactively before deleting anything
/repo:tidy --sizes            # Also measure worktree root sizes (slow: du has no prune)
/repo:tidy --fast             # Skip the reference scans entirely; unscanned candidates land in ASK, not SAFE
/repo:tidy --deep             # One reference scan per candidate instead of one batched pass (audit only)
/repo:tidy packages/core      # Scope to one subtree
```

(`--apply` aliases the default.) **`--fast` / `--deep` are the two ends of the reference-scan cost dial, and neither is the default.** The default is **one batched reference pass** over the whole candidate set:
- **`--fast`**: skips reference scans; unscanned candidates route to **ASK** because a check that was not run is not a check that passed (safety rule 11).
- **`--deep`**: one scan per candidate. It exists to **audit** the batched pass, not to get a different answer — if they disagree, that is a bug in the batched pass and not a feature of `--deep`.
- Mutually exclusive: If both are passed, `--fast` wins.

## Steps

### 1. Inventory

```bash
# STREAM this and bucket as you go — never collect the raw output.
timeout 120 git clean -ndX

# CACHE-tier trees at directory granularity (-prune stops the walk AT the match, so a 3 GB dist/ costs one stat, not a descent)
find . \( -name .git -o -name node_modules -o -name .venv \) -prune \
     -o -type d \( -name dist -o -name .turbo -o -name .astro \
                   -o -name __pycache__ -o -name .pytest_cache \
                   -o -name .mypy_cache -o -name .ruff_cache \
                   -o -name htmlcov \) -prune -print

git clean -nd   # untracked files
find . \( -name .git -o -name node_modules -o -name target -o -name dist -o -name .venv \) -prune -o -type d -empty -print
find . \( -name .git -o -name node_modules -o -name target -o -name dist -o -name .venv \) -prune -o -type f -size +10M -print
[ -f pnpm-lock.yaml ]    && echo "prunable: pnpm"
[ -f package-lock.json ] && echo "prunable: npm"
git worktree list --porcelain | sed -n 's/^worktree //p'
# Worktree sizes only when --sizes is passed (timeout 20 du -sh "$wt" || 'size unavailable')
```

**The CACHE-tier trees are excluded from the ignored-file listing, because the directory-level `find` above already reports them.** `git clean -ndX` is the expensive half of this step; streaming and bucketing `dist`, `.turbo`, `.astro`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `htmlcov` via bucket-as-you-stream plus the directory-level `find` changes **how** a CACHE tree is discovered, never **whether** it is reported or what tier it lands in (bound by `timeout 120`, or report the ignored-file inventory as **partial**).
- **Pathspec exclude magic does not apply.** `git clean -ndX -- . ':(exclude)dist'` still prints `dist/` (checked on git 2.55.0). Do not "fix" this step by adding one; it reads as an exclusion and silently is not one.
- **`-e <pattern>` is the wrong direction.** It adds ignore rules and widens `-X` removal.

Keep the empty-dir/large-file prune lists identical (The CACHE-tier walk is deliberately **not** in that pair); match by `-name`, not `-path`; never prune coordination roots (`.loom/`, `.anvil/`, `.wrangler/`, `.agents/`). **Expected cost of this step, and where the reference scans fit.** Reference scans used to be unbounded in the *number of candidates* rather than in repo size (blew a further two-minute budget on top of the inventory); step 2 batches them, following the same call `--sizes` and `--caches` already make. Drop only `git rev-parse --show-toplevel` from the worktree protection list; look for OS/editor, Python, JS, log/tmp, and merge leftover junk.

### 2. Categorize

**Gitignored ≠ safe to delete.** Check **denylist first, then the SAFE and CACHE allowlists, then fall through to ASK**. For empty directories and for CACHE-tier build-output directories, a **reference scan runs after the allowlist match, as an additional net, not instead of it**.

**Never-delete denylist (always ASK, overrides SAFE/CACHE):**
- Secrets/credentials: `.env`, `.env.*` (not `.env.example`/`.env.sample`), `*.pem`, `*.key`, `*.keystore`, `*.p12`, `*.pfx`, `id_rsa*`
- Environments: `.venv/`, `venv/`, `env/`, `node_modules/` (`--caches` never reaches them)
- Tool scaffolding / coordination roots (match by parent prefix): `.loom/`, `.anvil/`, `.wrangler/`, `.agents/`, `.claude/` (empty is normal state)
- Git worktree roots: every path from `git worktree list --porcelain` or dir with `.git` file matching `gitdir: .*/\.git/worktrees/.*` (report; never run `git clean -ffdX`)
- Local DBs, local-only config, sample-data caches

A denylist match routes to **ASK** — not KEEP, which is reserved for tracked files.

- **SAFE** (allowlist, auto-deleted by default; Nothing in this category may be tracked by git):
  - OS/editor droppings (`.DS_Store`, `Thumbs.db`, `*~`, `*.swp`, `.#*`), merge leftovers (`*.orig`, `*.rej`, `*.BACKUP.*`)
  - Empty directories clearing the denylist — **Reference scan (additional net, after the denylist check, not instead of it) — ONE batched pass over every candidate, never one scan per directory.** **Collect the candidates first, then scan once** (one pass over the tree whatever the candidate count, not a pass per candidate):
    1. **Collect.** Build the candidate list from denylist-cleared empty dirs.
    2. **Short-circuit on empty.** If empty, no-op. Never invoke the scan with an empty pattern file: an empty `-f` file is not portably "matches nothing".
    3. **Build one pattern file.** Repo-relative path plus bare basename when generic (it is now two *lines*, not two *scans*).
    4. **Scan once.** `git grep -I -n -F -f "$PATTERNS" -- .`
    5. **Attribute.** For each hit line, count referencing files per candidate (chunk if huge: the bound is one pass per chunk, never one pass per candidate).
    **Batching is a traversal optimization only and must never change what is reported**: any hit demotes it from SAFE to ASK, reported with its reason (e.g. "referenced by N files"); A directory with no reference hit and no denylist match remains SAFE; it only ever demotes a would-be SAFE empty directory (`--deep` audits per-candidate; `--fast` routes all to ASK with `reference scan skipped (--fast)`).
- **CACHE** (kept unless `--caches`; tracked/source files excluded): `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `dist/`, `.turbo/`, `.astro/`, `htmlcov/`, `.coverage`, `site/dist`.
  **Reference scan (additional net, after the allowlist match, not instead of it) — the same mechanism as the empty-directory reference scan above, applied to a different question.** "Regenerable" and "harmless to delete right now" differ: collect candidates first, read each config source exactly once per run, never once per candidate, and read them once into a single set of referenced paths:
  1. `.mcp.json` in the repo root, if present — `jq -r '.mcpServers[]?.args[]?' .mcp.json`
  2. `~/.claude.json` `.mcpServers[]?.args[]?` (top-level, user-scope servers)
  3. `~/.claude.json` `.projects["<repo-root-abs-path>"].mcpServers[]?.args[]?` (project-scoped servers) — resolve repo root via `git rev-parse --show-toplevel`, never hardcoded
  4. `.agents/mcp_config.json`, `.agents/plugins/*/mcp_config.json`, and `~/.gemini/config/mcp_config.json` (Antigravity MCP server configs, `.mcpServers[]?.args[]?` / `command`)
  5. Best-effort: any installed tool's tracked `install-metadata.json` naming a path under the candidate dir
  This is a **path-prefix** match, not an exact one (`mcp-loom/dist/` demotes on a hit for `mcp-loom/dist/index.js`) → **ASK** (`← live MCP bundle (referenced by <config-path>)`). Note this is purely a **demotion** — it never promotes denylisted items, and a CACHE entry with no reference hit stays CACHE exactly as before. (`--fast` routes unscanned CACHE items to ASK as `reference scan skipped (--fast)` so under `--fast`, `--caches` clears strictly less than it would by default, never more.)
- **ASK** (never auto-deleted): untracked non-ignored files, large files, old `tmp/`, denylisted files/empty dirs (`.loom/`, `.anvil/`, `.wrangler/`, `.agents/`), reference-demoted empty dirs, **Any CACHE-tier directory demoted by the MCP-config reference scan** (so `--caches` must not reach it), **Any candidate whose reference scan was skipped because `--fast` was passed** (`reference scan skipped (--fast)`), worktree roots (`worktree:` lines), unrecognized gitignored files, and an orphaned-environment prune offer (`pnpm prune` / `npm prune`).
  - **Orphaned-environment prune (`pnpm prune` / `npm prune`)**: removes only packages unreferenced by the lockfile, landing in **ASK, not CACHE** (`--caches` deliberately does not reach it). This **adds a tier and relaxes nothing** — `node_modules/` full-tree deletion stays denylisted and ASK exactly as before. **pnpm is the real case; npm is usually a near-no-op** (add `-r` in a pnpm workspace). **A pre-run size estimate is optional.**
- **KEEP** (informational, tracked files — never deleted): reported as two sub-cases whose remedies are **opposite** (Print each sub-header **only when it has entries**):
  - **KEEP (generated)** — inert tracked build output (`assets/build.min.js`); stop tracking and ignore going forward, which is [[gitignore]]'s job — point there.
  - **KEEP (name collision)** — tracked file with live extension parsed as source, where [[gitignore]] is the **wrong** pointer for it because it is already tracked, already on disk, and already being parsed. The only remedy is a deliberate `git rm`. Detection is a **naming heuristic, not a content check**. It runs over **tracked files only**:

    ```bash
    git ls-files
    ```

    A tracked file is a name collision when **all three** conditions hold:
    1. Basename carries a backup/copy marker **in the stem — before the final `.`**: the substring `backup`, `copy`, or `orig`, matched **case-insensitively**.
    2. Its trailing extension has **real siblings**: at least one *other* tracked file ends in the same `.<ext>` without the marker (Never match against a hardcoded global extension list; **An extension that itself carries a marker is never live**, so a `*.orig` merge leftover is the SAFE tier's leftover rule, not this one).
    3. The marker reads as a **provenance stamp on an existing file**: Strip the **marker run** off the *end* of the stem — the marker word, the separator run (space, `_`, `-`, `.`) in front of it, and any timestamp or copy index (digits and separators) behind it — leaving a non-empty stem matching another tracked file `<base>.<ext>`, same extension, **same directory**, **case-insensitively** (the file this one is a copy *of*; if it cannot be named, this is not a collision).
    Condition 3 is what tells a **stamp** from a **topic**: `src/backup.py` and `src/copy.py` strip to nothing; `copyright.py`, `BackupManager.ts`, `useCopyToClipboard.ts` and `deepcopy_helpers.py` have no marker *run* at all; `copy_utils.ts` carries the marker at the **front**; `connectors.kicad_sch.backup-20260427_163100` does **not** collide because the marker *is* the extension rather than part of the stem. The trade is deliberate — precision bought with recall (an orphaned stamp is not lost: it stays in the **generated** sub-case with the [[gitignore]] pointer). Print a copy-pasteable `git rm <path>` line plus a one-line reason naming the tool class; The reason is only ever written from what conditions 2 and 3 established — if unwritable, **the file is not a collision and must not be reported here** (never assert that a file is a backup of something tidy could not name, as false positives are the one recipe in `/repo:tidy` that costs a source file). `/repo:tidy` prints the recipe only — it never runs `git rm`, never stages it, and never offers to run it, not under `--ask`, `--apply`, or any other flag.

### 3. Report

```
## Repo Clean — inventory

SAFE (would free 32 MB — deleted by default):
  .DS_Store × 14
  3 *.orig merge leftovers
  6 empty directories

CACHE (would free 402 MB — kept by default; pass --caches to clear):
  __pycache__/ × 22 dirs
  .mypy_cache/ (gitignored, 22 MB)
  dist/ (gitignored, 380 MB)

ASK:
  .env                     gitignored, 1 KB  ← credentials, never auto-deleted
  .venv/                   gitignored, 240 MB  ← virtualenv, expensive to rebuild
  node_modules/            gitignored, 310 MB  ← environment, reinstall via npm; not a --caches target
  prune node_modules       pnpm-lock.yaml detected  ← run `pnpm prune` to drop lockfile-unreferenced packages
  mcp-loom/dist/           gitignored, 796K  ← live MCP bundle (referenced by ~/.claude.json); --caches will not clear it
  .loom/locks/             gitignored, empty  ← coordination root, empty is normal state
  build/                   empty  ← reference scan skipped (--fast)

WORKTREES (4 roots — never auto-deleted, listed for visibility; --sizes to measure):
  worktree: .loom/worktrees/issue-42      ← live git worktree
  Pruning stale worktrees is /repo:reset's call, not tidy's.

KEEP (informational) — tracked files, never deleted by tidy (safety rule 1):

  generated — committed build output; stop tracking it going forward:
    assets/build.min.js      tracked but looks generated — see /repo:gitignore

  name collision — tracked AND parsed as real source; gitignoring fixes nothing:
    connectors_backup_20260427_163100.kicad_sch
      why: backup of connectors.kicad_sch, and 14 real .kicad_sch files make that a live extension here
      run deliberately (tidy will not run this for you):
        git rm connectors_backup_20260427_163100.kicad_sch
```

The two KEEP sub-blocks are formatted differently on purpose; omit empty sub-blocks.

### 4. Apply

- Default: delete SAFE immediately, keep CACHE, present ASK. Never auto-delete anything in ASK, no matter the flags. With `--caches`: delete SAFE + CACHE. With `--ask`: confirm every item. With `--fast`: `--fast` can only ever delete less, never more or something different.
- **KEEP is never part of the apply step, under any flag.**
- **The prune offer, if accepted, runs the package manager's own verb and nothing else** (`pnpm prune`, with `-r` in workspaces, or `npm prune` — never `rm` or `git clean` inside `node_modules/`). Delete SAFE/CACHE paths explicitly via `git clean -fdX -- <paths>` and `rm` for listed junk, then re-run inventory to report bytes freed.

## Safety Rules

1. **Never delete tracked files** — that's a git operation the user does deliberately
2. **Never touch `.git/`** internals
3. **Untracked ≠ junk** — recent untracked files go to ASK
4. **Everything deleted must have appeared in the report first**
5. **Respect subtree scope** when a path argument is given
6. **Gitignored ≠ safe to delete** — denylisted secrets, environments, coordination roots (`.loom/`, `.anvil/`, `.wrangler/`, `.agents/`), and worktrees always go to ASK
7. **Caches are opt-in** — cleared only with `--caches` (or per-item under `--ask`)
8. **Empty ≠ abandoned** — check denylist before SAFE empty-dir rule
9. **Never delete a git worktree root** — always list `WORKTREES`
10. **Prune only through the package manager** (`pnpm prune`/`npm prune`)
11. **A skipped check never widens what is deleted** — making tidy cheaper may shrink the auto-delete set, never grow it; batching is a traversal optimization only

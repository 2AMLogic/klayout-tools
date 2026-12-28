# `/repo:tidy` Reference

Deep rationale, cost-bound notes, and examples for `commands/repo/tidy.md`.

## Step 1 — Inventory & cost-bound rationale

- **`find -prune` vs `-not -path`:** `-not -path` only suppresses printing while still descending into `node_modules/` or `.git/`. `-prune` skips descent; matching by `-name` covers nested copies (`packages/foo/node_modules/`, `vendor/foo/.git/`). Keep empty-directory and large-file prune lists identical; coordination roots (`.loom/`, `.anvil/`, `.wrangler/`, `.agents/`) are intentionally not pruned so empty dirs inside them route to ASK.
- **Expected cost table:**

| Piece | Cost | Bound |
|---|---|---|
| `git clean -ndX` | one pass over ignored trees | `timeout 120`, minus CACHE-tier trees folded as one entry; degrades to partial |
| `find` walks | one pass over tree | `-prune` list (`.git`, `node_modules`, `target`, `dist`, `.venv`) |
| Step 2 reference scans | one batched pass over tracked files | `--fast` skips; `--deep` opts into per-candidate audit scans |
| `du` over worktrees | unpruned pass per root | opt-in via `--sizes`, `timeout 20` (`gtimeout` on macOS; unavailable if neither exists) |

- **Worktree root identification:** The first `git worktree list --porcelain` entry is always the main working tree (even when invoked from a linked worktree where `git rev-parse --show-toplevel` points elsewhere). Drop only the entry matching `--show-toplevel`; report and protect every remaining entry. `git worktree list --porcelain` is authoritative over speculative `.git`-file scans.

## Step 2 — Coordination roots, MCP configs, & `prune` rationale

- **Coordination roots (`.loom/`, `.anvil/`, `.wrangler/`, `.agents/`):** Match by parent tool-directory prefix, not enumerated leaf names, so subdirectories like `.loom/locks/`, `.loom/sweep-run/`, `.agents/skills/`, `.agents/plugins/` are covered without edits. Emptiness is normal operating state here; cache dirs (`.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `.turbo/`, `.astro/`) remain in CACHE because they are rebuildable output.
- **Live MCP `dist/` bundle protection:** Checks `.mcp.json`, `~/.claude.json` (top-level & project-scoped via `git rev-parse --show-toplevel`), `.agents/mcp_config.json`, `.agents/plugins/*/mcp_config.json`, `~/.gemini/config/mcp_config.json`, and `install-metadata.json`. Antigravity stores repo/plugin MCP server configs in `.agents/mcp_config.json` and `.agents/plugins/*/mcp_config.json`, and user-level configs in `~/.gemini/config/mcp_config.json`; deleting a live `dist/` referenced by any active server config breaks running MCP tools until rebuilt.
- **Orphaned-environment `prune` offer (`pnpm prune` / `npm prune`):** `pnpm prune` (with `-r` in workspaces) clears unreferenced `.pnpm` link-farm copies; `npm install` already reconciles most extraneous packages so `npm prune` typically reclaims less. Pre-run size estimation is optional — measure `node_modules/` before and after to report actual bytes freed. Never run `rm` or `git clean` inside `node_modules/`.

## Step 2 — `KEEP (name collision)` precision & examples

- **Stem vs. extension:** `connectors_backup_20260427_163100.kicad_sch` collides because `.kicad_sch` has live siblings and KiCad parses it as a sheet; `connectors.kicad_sch.backup-20260427_163100` does not collide because `.backup-20260427_163100` is the extension (inert).
- **Topic vs. stamp:** `src/backup.py`/`src/copy.py` strip to nothing; `copyright.py`, `BackupManager.ts`, `useCopyToClipboard.ts`, `deepcopy_helpers.py` have glued words (no marker run); `copy_utils.ts` and `docs/backup-strategy.md` have leading markers (no base stem before the marker).
- **Precision-over-recall trade:** A genuine backup moved to `backups/` or whose base sibling was deleted stays in `KEEP (generated)` with the `[[gitignore]]` pointer rather than printing an ungrounded `git rm` recipe.

## Step 3 & 4 — Reporting & Apply notes

- Under `--sizes`, sum `WORKTREES` separately from SAFE/CACHE/ASK totals; mark totals as a lower bound if any root hit `timeout 20`. Mention third-party worktree cleanup commands only when documented in the repo itself.
- Never pass denylisted paths, empty coordination roots, or worktree roots (never use `-ffdX`) to `git clean -fdX`. Build the explicit `<paths>` list from SAFE (plus CACHE under `--caches`).

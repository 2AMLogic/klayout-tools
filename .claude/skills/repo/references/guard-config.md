# Destructive-Command Guard & Hook Reference

Deep reference for the hooks documented in `skills/repo/SKILL.md` (`.claude/skills/repo/SKILL.md` when installed).

## Loom guard deferral & parity (`0.9.0+`)

Loom wires `.loom/hooks/guard-destructive.sh` as its registered hook; that dispatcher `exec`s Repo Skills' canonical `guard-destructive.sh` only when the installed copy is readable and passes all four probes: the `repo#29` version marker, Bash-tool write confinement (`worktree-write-confinement`), masking of `gh --search` and `jq --arg`/`--argjson` values (`--comment|--search` and `--arg|--argjson`, checked as one capability), and the `--body @path` literal-string deny for comment bodies (`gh-comment-body-literal-at`). An absent, unreadable, or ineligible copy sends the dispatcher to Loom's vendored `guard-destructive-generic.sh` when that copy is readable and not empty. When neither guard can run, Loom v0.20.184 denies the command, unless `LOOM_GUARD_WIRING_FAILOPEN=1` is set in the environment that starts the session. A repository that sets `guards.genericGuard` to `"vendored"` keeps the vendored guard even when the installed copy is eligible, but only if the vendored copy also passes all four probes. Because passing the probes switches which guard runs entirely, parity with the vendored copy was established across the pattern surface:

- **`git stash` coverage:** `pop`/`drop`/`clear` are gated by `guards.stashScope` / `REPO_GUARD_STASH_SCOPE` because `refs/stash` is shared across all linked worktrees.
- **Redacted scanning:** SQL DDL, force ops, cloud CLI, and `rm -rf` scope scan the literal-redacted `COMMAND_ASK_SCAN` rather than raw `COMMAND`, so prose inside quoted `--body`/`-m`/`--title`/`--notes`/`--comment` values does not trip false denials (command substitution inside quoted values still triggers).
- **Cloud deletes:** Bare `aws iam delete-role` asks in both guards; `az … delete` and `gcloud … delete` deny by default here (vendored asks).

### ASK-tier positional-argument masking (`#195`)

The canonical guard uses `guards.positionalMaskAllowlist` (empty by default, instead of hardcoding Loom's `./.loom/scripts/check-duplicate.sh`). Repos migrating from the vendored guard that rely on masking that script must add it to `guards.positionalMaskAllowlist` in `.claude/skills/repo/config.json`.

`grep`/`egrep`/`fgrep`/`rg` and `cp`/`mv`/`tee`/`sed` can **never** be added to `positionalMaskAllowlist`: `COMMAND_ASK_SCAN` also feeds two deny-tier scans (SQL DDL/DML pattern matching and `#4178` Bash-tool write-confinement target extraction), so masking them would downgrade hard denials to allows. Only allowlist commands whose positional arguments are inert text they merely read. See `positional_mask_cmdre()` in `guard-destructive.sh`.

### Precision features

- Quote-aware command segmentation (`|` inside quotes is not a pipe).
- Literal-text redaction for quoted message flags (`--body`, `-m`, `--title`, `--notes`, `--comment`).
- Comment stripping and structural fast path for obviously read-only commands (`git status`, `ls`, `grep`, …).
- Opt-in JSONL decision-telemetry log (`guards.decisionLog` / `REPO_GUARD_DECISION_LOG`).
- Hook fires under `--dangerously-skip-permissions` (skipped under `--permission-mode bypassPermissions`).

## `tmpfsScratch`: mount-type classification & ambient resolution (`#454`, `#462`)

A build/scratch dir on `tmpfs` writes build output into RAM and persists until deleted (e.g., `rjwalters/loom#8512` left 6.2 GB in `/dev/shm`, causing OOM kills).

- **Mount-type classification (`#454`):** Resolves `CARGO_TARGET_DIR=`, `TMPDIR=`, `--target-dir`, or a `build.target-dir` config write and matches it against the **longest-prefix** entry of `/proc/mounts`, denying when `fs type` is `tmpfs` or `ramfs` (never a hardcoded `/dev/shm` prefix, because `/tmp` may be `tmpfs` on systemd while a bind mount under `/dev/shm` may be disk-backed). The deny message names an on-disk alternative.
- **Deliberate silences:** Unmeasurable must not deny — absent/unreadable `/proc/mounts` (such as macOS) is a no-op, and if the acting `cwd` is itself on the same RAM mount, the guard stays silent. (`/repo:host-optimize`'s confirm-first on-disk `build.target-dir` redirect is unaffected.)
- **Ambient resolution (`#462`):** When the actual command word is `cargo` or `cross`, the guard also resolves inherited `CARGO_TARGET_DIR` from the environment and pre-existing `[build] target-dir` in `.cargo/config.toml` (repo-local, walked-up ancestors closest-first, or `$CARGO_HOME/config.toml`). Explicit flags/vars shadow ambient config (`--target-dir` > `CARGO_TARGET_DIR` > config). Substring hits without a matching command word (`git commit -m "…cargo…"`) skip config reads. No `cargo config get` subprocess is spawned to avoid per-command latency and `-Z unstable-options`.

## `rmScope`: unresolved shell variable policy (`#239`, `#245`)

`extract_rm_targets()` is a tokenizer, not a shell evaluator: `"$p"` reaches the scope check unexpanded. Treating unexpanded variables as CWD-relative would silently pass `rm -rf "$p"` even when `$p` points outside the repo.

- **Middle option:** Under `guards.rmScope=repo`, deny when an unexpanded `$` is the **path root** (`rm -rf "$p"`, `rm -rf "$(mktemp -d)"`, `rm -rf "/$X/evil"`). When a literal prefix precedes the first `$` (`rm -rf "build-artifacts/$sub/tmp"`), resolve and scope-check the **known prefix** before `$`: in-scope → allowed; out-of-scope/unusable → denied. A `$` only in the trailing component (`rm -rf build-artifacts/tmp/$stamp`) uses normal directory resolution.
- **Opposite polarity from write-confinement:** Write-confinement *denies* an in-scope prefix with a variable component because a write could escape; `rmScope` *allows* an in-scope prefix because the delete remains inside the permitted tree.
- **Affected caller (`#245`):** All four `rm` calls in `commands/repo/sudo.md` (`sudo rm -f "$DROPIN"` and `rm -f "$TMP"`) have root-unresolved targets and trigger `guards.rmScope=repo` denials regardless of Loom worktree presence; see the "Guard note" in `commands/repo/sudo.md`.
- With `guards.rmScope` set to `off` or `permissive`, legacy CWD-relative behavior applies.

See `hooks/repo/guard-destructive.sh` for the full stable interface (JSON I/O contract, exit semantics, env names) and `hooks/repo/tests/test-guard-destructive.sh` for pinned cases.

## Handoff-note hook (`session-start-handoff.sh`) details

- **Size cap:** Notes at or under `MAX_BODY_BYTES` (10 KB) inline their full body into `hookSpecificOutput.additionalContext`; oversized notes fall back to an outline of `#`/`##` headers plus an explicit oversize warning.
- **Sibling visibility (opt-in):** Export `REPO_HANDOFF_SIBLING_ROOT=<dir of checkouts>` to list sibling repos under that root (`"$ROOT"/*/.claude/handoff.md`, capped at `MAX_SIBLING_DIRS=64`) that hold a handoff note when the current repo has none (**path and age only, never the body**). Read-only, never `cd`s into siblings, fails open on missing/unreadable root.
- **Disable:** Remove the `SessionStart` entries from `.claude/settings.json` or run `uninstall.sh`.

## Refreshing & pinning (`resync-installed.sh`)

- `resync-installed.sh` implements requirement **C7** of the [tool-package installer contract](https://github.com/2AMLogic/repo/blob/main/INSTALLER-CONTRACT.md): it refreshes copied payloads from the source clone in `.install-local.json`, skips `--dev` symlinks, never removes unknown files, and exits `0` (in sync), `2` (`--dry-run` drift), or `1` (error). Hook wiring in `.claude/settings.json`, the `CLAUDE.md` block, and `.gitignore` remain `install.sh`'s responsibility.
- **C10 pins (`.claude/skills/repo/resync-ignore`):** Commit target-relative paths (one per line; trailing `/` for subtrees; `#` comments and leading `./` supported) to preserve local customizations across installs/resyncs. `install-metadata.json` and `.install-local.json` cannot be pinned. Prefer per-repo extension points (`.repo/scrub.toml`, `.repo/scrub-local-checks.md`, `.repo/release-policy.md`) before pinning.

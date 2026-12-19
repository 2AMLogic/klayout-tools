---
name: "deps"
description: "Third-party dependency currency — reconcile organization policy, Dependabot-first setup (Renovate opt-in), and bot PRs; report-only under --check"
domain: repo
type: command
user-invocable: true
---

# /repo:deps — Third-Party Dependency Currency

Keep **third-party dependencies** current (npm, pip, uv, cargo, Go, GitHub Actions): (1) resolve org policy and verify the updater (Dependabot default; Renovate opt-in), and (2) triage dependency PRs. Writes/merges require authorization (`--check` is report-only). Deep `--all-repos`, Renovate, and ecosystem/rebase details live in `.claude/skills/repo/references/deps-reference.md` and `.claude/skills/repo/references/deps-ecosystems.md` (or `.agents/skills/repo/references/deps-reference.md` and `.agents/skills/repo/references/deps-ecosystems.md`).

## Usage

```
/repo:deps                            # Report policy, updater status, and open dependency PRs
/repo:deps --check                    # Report only — never writes, never merges
/repo:deps --install                  # Only setup reconciliation (policy + config + settings)
/repo:deps --review                   # Only the PR-triage half
/repo:deps --review 123               # Triage one PR in depth
/repo:deps --all-repos [--owner ORG]  # Org-wide migration survey (always report-only)
```

Confirm GitHub origin (`git config --get remote.origin.url` and `gh auth status`) before acting; stop on non-GitHub forges.

## 0. Resolve policy and choose the provider

Read `repo-policy.json` from `OWNER/.github` (records **2AMLogic/repo/policies/** source, provider, and `dependencies.renovatePreset`; use [[org-policy]] to reconcile). Never silently fall back across absent/403/invalid policy errors. Detect existing Renovate configs (`renovate.json`, `renovate.json5`, `.github/renovate.json[5]`, `.renovaterc[.json]`, `.renovaterc.json5`, `.gitlab/renovate.json[5]`, `package.json` `renovate` key) alongside `.github/dependabot.yml`. Without policy/provider, **Dependabot is the default** (`cooldown: default-days: 14`; Renovate opt-in only, Mend-hosted and silent-by-default `#636`).

- When org provider is `dependabot`, never propose Renovate; defer to `dependencies.policySource` if set. For Renovate→Dependabot migration, add `dependabot.yml` in PR 1 and remove Renovate config in PR 2 only after PR 1 has merged and Dependabot has opened or verified its first PRs (never leave the repo without a working updater).
- **`--all-repos`:** Fan-out org migration survey (`deps-reference.md`). Open-alert counts are deliberately not a survey column; a survey row is not evidence that a repo has no open vulnerabilities.
- **Renovate setup path (opt-in):** Replaces steps 1 and 4–6 (`deps-reference.md`), **including the open-alert read** (`dependabot/alerts?state=open`) and confirm-first Deferred Dependabot shutdown tracking.

## Steps — Dependabot install / verify

### 1. Report config and the security flag as two distinct items

Version updates (`.github/dependabot.yml`) and security updates/alerts are entirely independent. Read both flags from their dedicated endpoints, never from `security_and_analysis` (where `"object absent" and "no permission to see it" are different states`: private repos without GHAS omit `security_and_analysis` and even a token with full admin sees it absent — only `automated-security-fixes` returning `403` proves a permission gap; do **not** infer UNKNOWN from an absent object):

```bash
git ls-files '.github/dependabot.yml' '.github/dependabot.yaml'
# Read whole object, never `--jq '.enabled'` alone; 403 -> UNKNOWN
gh api repos/OWNER/REPO/automated-security-fixes
gh api repos/OWNER/REPO/vulnerability-alerts -i 2>/dev/null | head -1   # 204 enabled, 404 disabled
# Open alerts (403 -> UNKNOWN, never 0):
gh api repos/OWNER/REPO/dependabot/alerts --paginate -X GET -f state=open \
  --jq '.[] | {number, severity: .security_advisory.severity, package: .dependency.package.name, ecosystem: .dependency.package.ecosystem, manifest: .dependency.manifest_path, fixed_in: .security_vulnerability.first_patched_version.identifier}'
```

**Security updates are **three** states** (`{"enabled": bool, "paused": bool}`) — never collapse `paused` into `enabled`:
- `{"enabled": true, "paused": false}` → `enabled`
- `{"enabled": true, "paused": true}` → `paused` (GitHub sets `paused` itself when idle; no fix PRs are being raised; step 5's `PUT` is a no-op — engage with open Dependabot PRs to resume)
- `{"enabled": false, "paused": …}` → `disabled`
- `403` → `UNKNOWN (needs admin)` (Reserve **UNKNOWN (needs admin)** for an actual permission failure.)

**Open alerts are a count of findings, not a fourth flag.** A flag being ON says nothing about whether anything is currently vulnerable (alerts blocked by a lockfile pin or override raise zero PRs). Never report `0 open` for a read that failed — `[]` is the only way to earn a zero; alerts enabled → the `403` is about the token (`UNKNOWN (needs security_events read)`); alerts disabled → `n/a — alerts disabled`.

Cross-reference open alerts against open bot PR diffs (`gh pr list --author "app/dependabot" --state open` + `app/renovate`):

```bash
gh api "repos/OWNER/REPO/pulls/<N>/files" --paginate \
  --jq '.[] | select(.filename | test("package-lock.json|pnpm-lock.yaml|yarn.lock|Cargo.lock|uv.lock|poetry.lock|go.sum|package.json|Cargo.toml|pyproject.toml")) | .patch' \
  | grep -i '<package>'
```

An alert is covered only when an open PR bumps that package to at least its `fixed_in` version (a bump that lands *below* `fixed_in` is not coverage). Anything uncovered needs a human action — print only when the leftover set is non-empty (under `--check`, do not open a PR, edit a manifest, or refresh a lockfile):

```
ALERTS NEEDING MANUAL ACTION
============================
| Package  | Ecosystem | Severity      | Fixed in | Why no PR                                   |
|----------|-----------|---------------|----------|---------------------------------------------|
| lodash   | npm       | high          | 4.17.21  | transitive dev dep pinned by an override    |
```

Report all four rows separately — never fold it into `vulnerability alerts (repo flag)` and never omit it when the count is zero:

```
DEPENDABOT
==========
| Item                            | Status                                  |
|---------------------------------|-----------------------------------------|
| .github/dependabot.yml          | absent — no version updates configured  |
| vulnerability alerts (repo flag)| disabled (404)                          |
| security updates (repo flag)    | enabled — fix PRs raised on new CVEs    |
| security updates (repo flag)    | paused — enabled, but GitHub is raising no fix PRs |
| security updates (repo flag)    | disabled — no automatic CVE fix PRs     |
| security updates (repo flag)    | UNKNOWN (needs admin) — endpoint returned 403 |
| open Dependabot alerts          | 0 open                                  |
| open Dependabot alerts          | 2 open (1 high, 1 medium) — 1 with no open fix PR: lodash (npm) → 4.17.21 |
| open Dependabot alerts          | UNKNOWN (needs security_events read) — endpoint returned 403 |
| open Dependabot alerts          | n/a — alerts disabled (no alert set to count) |
| Open Dependabot PRs             | 0                                       |
```

Carry the alert counts into the caller's summary (e.g., `/repo:all` `Deps:` line).

### 2. Detect the ecosystems actually present

| Ecosystem | Detect via |
|---|---|
| `github-actions` | `.github/workflows/*.yml`, `.github/actions/*/action.yml` |
| `npm` | `package.json` (`pnpm-lock.yaml` / `yarn.lock` / `package-lock.json`) |
| `cargo` | `Cargo.toml` |
| `uv` | `uv.lock` beside a `pyproject.toml` — wins over `pip` for that directory |
| `pip` | `requirements*.txt`, `Pipfile`, or a `pyproject.toml` with **no** `uv.lock` beside it |
| `gomod` | `go.mod` |
| `bundler` | `Gemfile` |
| `composer` | `composer.json` |
| `docker` | `Dockerfile`, `docker-compose.yml` |
| `gitsubmodule` | `.gitmodules` |

```bash
git ls-files '.github/workflows/*.yml' '.github/workflows/*.yaml' '.github/actions/*/action.yml' \
  '*package.json' '*Cargo.toml' '*pyproject.toml' '*requirements*.txt' '*go.mod' \
  '*uv.lock' '*Pipfile' '*Gemfile' '*composer.json' '.gitmodules' '*Dockerfile' '*docker-compose.yml'
```

A `pyproject.toml` with a `uv.lock` next to it is one `uv` directory, not a `pip` entry plus a `uv` entry; a `pyproject.toml` with no `uv.lock` beside it stays `pip`. Use `directories:` when one ecosystem spans multiple directories with shared policy (`deps-ecosystems.md`).

#### 2a. Classify each manifest as repo-owned or installer-owned

```bash
find . -maxdepth 4 -name "install-metadata.json" -not -path "*/node_modules/*" -not -path "*/.venv/*" 2>/dev/null
```

Manifests under a tool root are installer-owned (`/repo:update-tools`); dependency-free manifests (checked via `jq`) also drop out:

```
MANIFESTS
=========
| Manifest                | Ecosystem | Ownership                                        |
|-------------------------|-----------|--------------------------------------------------|
| pyproject.toml (root)   | pip       | repo-owned                                       |
| .anvil/pyproject.toml   | uv        | installer-owned (anvil); use /repo:update-tools  |
| .anvil/uv.lock          | uv        | installer-owned (anvil); use /repo:update-tools  |
| package.json (root)     | npm       | repo-owned — but dependency-free                 |
```

### 3. Validate every label the config would reference — by description

```bash
gh api repos/OWNER/REPO/labels --paginate \
  --jq '.[] | select(.description // "" | test("Applied by:")) | "REFUSE: \(.name) — reserved"'
gh api repos/OWNER/REPO/labels --paginate \
  --jq '.[] | select((.description // "" | test("Applied by:")) | not) | .name'
```

Refuse any `Applied by:` label, never run `gh label create`, and omit `labels:` if none is unrestricted (report Loom routing consequence if `.loom/` exists).

### 4. Offer to scaffold the config (confirm first)

`github-actions`: group everything (majors included); package ecosystems (`npm`, `cargo`, `pip`, `uv`, …): group minor + patch, majors ungrouped, exclude risk-bearing native/service deps (`exclude-patterns`). Every entry carries `cooldown: default-days: 14` (defer to `policySource` if set). Show in full before writing (`--check` stops here):

```yaml
version: 2
updates:
  - package-ecosystem: "github-actions"
    directory: "/"
    schedule: { interval: "weekly" }
    cooldown: { default-days: 14 }
    groups:
      github-actions: { patterns: ["*"], update-types: ["major", "minor", "patch"] }
  - package-ecosystem: "npm"
    directory: "/"
    schedule: { interval: "weekly" }
    cooldown: { default-days: 14 }
    groups:
      npm-minor-patch: { patterns: ["*"], exclude-patterns: ["playwright-core"], update-types: ["minor", "patch"] }
  - package-ecosystem: "uv"
    directory: "/tools/lab"
    schedule:
      interval: "weekly"
    cooldown:
      default-days: 14
    groups:
      uv-minor-patch:
        patterns: ["*"]
        exclude-patterns: ["onnxruntime"]
        update-types: ["minor", "patch"]
```

### 5. Offer to enable the repo-level flags (confirm first)

```bash
gh api -X PUT repos/OWNER/REPO/vulnerability-alerts       # prerequisite
gh api -X PUT repos/OWNER/REPO/automated-security-fixes
```

Do not offer the security-updates write when step 1 reported it as already `enabled` but `paused`.

### 6. Check for PRs immediately after the config lands

Dependabot fires on config merge, not on schedule — wait briefly, then run step 7.

## Steps — review open dependency PRs

### 7. List the selected providers' open PRs

```bash
gh pr list --author "app/dependabot" --state open --json number,title,headRefName,createdAt,statusCheckRollup,labels
# REST fallback: gh api repos/OWNER/REPO/pulls --paginate --jq '.[] | select(.user.login == "dependabot[bot]") | "#\(.number) \(.title)"'
```

Include `app/renovate` or configured self-hosted bots when present.

### 8. Classify each PR

Report **ecosystem**, **update type** (confirm against diff), **CI status** (one of `green`, `red`, `pending`, or `none`), **stale** (base manifest + lockfile already satisfy), and **superseded by a sibling** (`deps-ecosystems.md`). Check `.github/workflows/*.yml` to verify green CI actually builds/tests the artifact.

#### CI `none` — the repo has no workflows at all

When `git ls-files '.github/workflows/*'` is empty, there are no checks to wait for — report `none` (never as `green`, never as `pending`; a fourth value). Substitute a local check of the PR head for step 9's merge candidates (only those, not the whole queue):

```bash
git fetch origin "pull/<N>/head:deps-pr-<N>"
git worktree add "$SCRATCH/deps-pr-<N>" "deps-pr-<N>"
( cd "$SCRATCH/deps-pr-<N>/<manifest dir>" && <ecosystem command> )
git worktree remove "$SCRATCH/deps-pr-<N>" && git branch -D "deps-pr-<N>"
```

| Ecosystem | Local check |
|---|---|
| `cargo` | `cargo check --locked`, plus `cargo test --locked` when the crate has tests |
| `uv` | `uv sync --locked && uv run python -m compileall -q .` |
| `pip` | `pip install -r requirements.txt` into a fresh venv, then `python -m compileall -q .` |
| `npm` | `npm ci && npm run build` (or `pnpm install --frozen-lockfile && pnpm build`) |
| `gomod` | `go build ./... && go vet ./...` |
| `github-actions`, `docker` | nothing cheap locally — record `none; unverified` |

Record `none; local <command> ok` or `none; local <command> failed` (which is handled exactly like red CI in step 9):

```
| PR  | Ecosystem | Update             | Type  | CI                              | Note                                  |
|-----|-----------|--------------------|-------|---------------------------------|---------------------------------------|
| #2  | cargo     | rand 0.8 → 0.9     | MAJOR | none; local cargo check failed  | `rand::distributions` removed in 0.9  |
| #3  | cargo     | base64 0.22 → 0.23 | MAJOR | none; local cargo check ok      |                                       |
```

Carry the `no CI` clause into the summary and recommend adding CI in the report, naming the ecosystems (never something this step scaffolds):
```
3 open, 2 majors, no CI — local checks substituted; add a workflow
```

### 9. Offer to merge the safe ones (confirm first)

Never merge a major without separate confirmation, and never merge a PR whose CI is red or pending. Close superseded PRs with cross-reference rather than merging. **A PR whose CI is `none` is never merged on its title alone** — The minimum is a passing local check of its head (`failed` = red, `unverified` = pending, neither merges; A major still gets its own separate confirmation and the proposal states the evidence is a local check rather than CI).

#### A lockfile-bearing ecosystem merges one PR at a time

For lockfile-bearing ecosystems (`package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `Cargo.lock`, `uv.lock`, `poetry.lock`, `go.sum`), merge **strictly one at a time** (superseding PR first) and re-check survivors; recover `DIRTY` branches via `@dependabot rebase` / Renovate trigger (re-run step 7 after grouped PR rebases).

```bash
# Merge command: Loom script when present; otherwise inspect repo's allowed merge methods
if [ -x ./.loom/scripts/merge-pr.sh ]; then
  ./.loom/scripts/merge-pr.sh <N>
else
  # Never hardcode --squash in merge-commit-only orgs (e.g. 2AMLogic)!
  METHOD=$(gh api repos/{owner}/{repo} --jq '{m:.allow_merge_commit,s:.allow_squash_merge,r:.allow_rebase_merge}' \
    | jq -r 'if .m then "--merge" elif .s then "--squash" else "--rebase" end')
  gh pr merge <N> "$METHOD"
fi
```

> **Antigravity CLI async note:** Between sequential lockfile merges, GitHub reports `mergeStateStatus: UNKNOWN` for ~20s. Because Antigravity's `run_command` caps synchronous foreground execution at 10s (`WaitMsBeforeAsync`), run the `UNKNOWN` poll or `gh pr checks --watch` with `NotificationTimeoutSeconds` and wait for reactive background task wakeup instead of multi-turn `sleep` polling.

State Loom routing impact whenever `.loom/` is present (`deps-reference.md`).

## Safety Rules

1. **Writes and merges require authorization** (`--check` writes nothing; closing/rebasing PRs are writes).
2. **Policy, updater, alerts, open alerts, and security PRs are independent** — report UNKNOWN (not `disabled`) when unreadable and UNKNOWN (not `0 open`) when it can't read `/dependabot/alerts`. Never present flag state or an empty bot-PR list as evidence nothing is vulnerable.
3. **Never create a label** or use an `Applied by:`-reserved label.
4. **Scaffold only detected ecosystems**; zero detected → nothing to scaffold.
5. **Never scaffold against installer-owned or dependency-free manifests** (`.anvil/`, `.loom/`, `.claude/skills/*/`, `install-metadata.json`).
6. **Never auto-merge a major**; red/pending CI never merges, and a PR with no CI at all (`none`) is never merged on its title alone.
7. **Never batch-merge lockfile-bearing PRs** — merge one at a time and re-check survivors.
8. **Never push or merge under `--check`**.
9. **Never file an issue without confirmation or re-file an already-tracked one** (dedup first; never under `--check` or `--all-repos`).

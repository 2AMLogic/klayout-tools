# `/repo:deps` Reference — Policy, `--all-repos` Survey, Renovate & Loom Routing

Deep procedures extracted from `commands/repo/deps.md` for `--all-repos` org-wide surveys, opt-in Renovate setup, deferred Dependabot shutdown issue filing, and Loom routing notes.

## Fan-out survey — org-wide migration report (`--all-repos`)

`--all-repos` is unconditionally report-only: it never writes to, configures, or merges anything in any enumerated repo.

### 1. Enumerate the org's repos

Derive `OWNER` from `--owner OWNER` or `origin`. Page through non-archived repos and state excluded archived count in the header:

```bash
gh api orgs/OWNER/repos --paginate --jq '.[] | select(.archived == false) | .full_name'
# Personal account fallback (404 on orgs/):
gh api users/OWNER/repos --paginate --jq '.[] | select(.archived == false) | .full_name'
```

### 2. Classify each repo's migration state

Check `.github/dependabot.yml[a]`, `automated-security-fixes`, and Renovate configs (`renovate.json`, `renovate.json5`, `.github/renovate.json[5]`, `.renovaterc[.json]`, `.renovaterc.json5`, `.gitlab/renovate.json[5]`, `package.json` `renovate` key):

| State | Meaning |
|---|---|
| `dependabot-only` | Dependabot version-update config and/or security-updates flag; no active Renovate config |
| `both-active` | Both Dependabot (config or security flag) and active Renovate config — two updaters can race |
| `renovate-only` | Active Renovate config; no Dependabot version-update config (security flag alone doesn't make `both-active`) |
| `unmanaged` | Neither configured |
| `could not check` | Per-repo read failed (403, network, etc.) — never guess or drop |

Also report **Preset adopted?** (`github>OWNER/.github:renovate-config`) and **Open bot dependency PRs** (`app/dependabot`, `app/renovate`, or self-hosted bot). Open-alert counts are deliberately not a survey column (use `/repo:deps --check` per repo); a survey row is not evidence that a repo has no open vulnerabilities.

### 3. Org-level ordering & App checks (once per survey)

```bash
# Confirm preset is live on OWNER/.github default branch before marking gaps
gh api repos/OWNER/.github/contents/renovate-config.json --jq '.sha' 2>/dev/null
# Confirm Renovate GitHub App installation
python3 .claude/skills/repo/scripts/repo-org-policy.py check-app --owner OWNER
```

### 4. Survey report format

```
ORG MIGRATION SURVEY — OWNER (14 repos, 1 archived excluded)
==============================================================
Preset (OWNER/.github renovate-config.json): live on default branch
Renovate GitHub App: NOT installed — no PRs will be raised for ANY repo below
  until it is. Install: https://github.com/apps/renovate (organization owner/admin required).

| Repo          | State           | Preset adopted            | Open bot PRs |
|---------------|-----------------|----------------------------|--------------|
| OWNER/alpha   | renovate-only   | yes                        | 2            |
| OWNER/beta    | both-active     | no                         | 5            |
| OWNER/gamma   | dependabot-only | no                         | 1            |
| OWNER/delta   | unmanaged       | no                         | 0            |
| OWNER/epsilon | could not check | — (403 reading contents)  | —            |
```

## Renovate setup path (opt-in)

Use only when the owner or deployed policy (`"provider": "renovate"`) explicitly selects Renovate (Mend-hosted GitHub App; silent-by-default `#636`). Replaces Dependabot steps 1 and 4–6; reuses steps 2–3.

1. **Check GitHub App & preset:** Verify policy PR merged and preset readable, then run:
   ```bash
   python3 .claude/skills/repo/scripts/repo-org-policy.py check-app --repo OWNER/REPO
   ```
   Report as its own line: `Installed`, `NOT installed` (name `https://github.com/apps/renovate`, org owner/admin required), `Installed (evidence: …)` (personal accounts — relay `Coverage of OWNER/REPO confirmed` vs `not verified`), or `UNKNOWN`.
2. **Reconcile config:** Update existing active Renovate config to extend `dependencies.renovatePreset` (`github>OWNER/.github:renovate-config`), preserving intentional overrides (report age/merge changes). Exclude installer-owned roots from step 2a via `ignorePaths`. Validate with `renovate-config-validator`.
3. **Alerts & security PRs:** Keep dependency graph and Dependabot alerts enabled, probe `automated-security-fixes`, `vulnerability-alerts`, and **including the open-alert read** (`GET repos/OWNER/REPO/dependabot/alerts?state=open`) per step 1. Disable Dependabot security PRs (`dependencies.dependabotSecurityUpdates: false`) only after Renovate fix coverage (including lockfile-only fixes) is verified.
4. **Age & merge controls:** 14 days routine, 1 day advisory security (verify explicit override; bot default is 0). Automerge off by default. Never attach reserved `Applied by:` / `loom:*` labels.

### Deferred Dependabot shutdown (confirm-first tracking issue)

Offer to file against the **client repo** (never `--check` or `--all-repos`) when Renovate is active AND either overlapping `.github/dependabot.yml` `updates:` exist OR `automated-security-fixes` is enabled/`paused` while policy `dependabotSecurityUpdates` is `false` (never offer on `vulnerability-alerts` alone or past an unresolved `403`/missing policy):

1. **Dedup first (REST):**
   ```bash
   gh api "search/issues?q=repo:OWNER/REPO+state:open+dependabot+renovate+migration&per_page=30" \
     --jq '.items[] | "#\(.number) \(.title) \(.html_url)"'
   ```
   Match found → report `Dependabot shutdown: already tracked in #N` (or `appears resolvable` if migration is now complete and offer a confirm-first REST comment). Near-match → ask user.
2. **Body requirements:** Active Dependabot surfaces (version config, security-updates flag, alerts **deliberately retained**), verification checklist (Renovate PRs + lockfile-only security coverage), concrete commands (`git rm .github/dependabot.yml`, `gh api --method DELETE repos/OWNER/REPO/automated-security-fixes`), and policy pointer (`dependencies.dependabotSecurityUpdates: false`). Scrub per `[[followups]]`.
3. **File via REST (literal scratch paths, `labels: []`, never `gh issue create`):**
   ```bash
   # Write body to /tmp/deps-dependabot-shutdown.md via file-write tool
   jq -n --arg t "Finish Dependabot→Renovate migration: disable Dependabot PR generation" \
     --rawfile b /tmp/deps-dependabot-shutdown.md \
     '{title: $t, body: $b, labels: []}' > /tmp/deps-dependabot-shutdown-payload.json
   gh api --method POST "repos/OWNER/REPO/issues" \
     --input /tmp/deps-dependabot-shutdown-payload.json --jq '.html_url'
   ```

## Check how dependency PRs interact with Loom

Whenever step 2a's `install-metadata.json` scan finds a `.loom/` root:
- Inspect actual bot PR labels and installed Loom routing; report who merges (human, updater, or authorized workflow). Never apply reserved `loom:*` (`Applied by:`) labels.
- If step 3 ended with **no `labels:` key** because all candidates were `Applied by:`-reserved, emit this informational block (never an error):

```
LOOM ROUTING
============
Bot PRs on this repo will not be routed for review: every candidate routing
label is reserved (`Applied by: ...`), so the config was scaffolded without a
`labels:` key. Dependency PRs will therefore sit unreviewed by Loom.
Resolution is a human's, not this command's: the repo owner can explicitly
choose a bot-applied label to route on.
```

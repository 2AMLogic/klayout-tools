---
name: "help"
description: "Explain the installed /repo:* commands — what each does, how to use them, where to start"
domain: repo
type: command
user-invocable: true
---

# /repo:help — How to Use Repo Skills

Explain the repo skills installed in **this** repository. Introspect the
actual install rather than assuming — installs can be filtered to a subset of
commands.

## Usage

```
/repo:help                     # Overview of all installed commands
/repo:help reset               # Detailed help for one command
```

## Steps — no argument (overview)

### 1. Read the actual install

Work from the consumer repository root. In Claude Code, list the readable
`.claude/commands/repo/*.md` files. In Antigravity CLI (`/repo-<verb>`), in
Codex (`$repo-<verb>`), or when the Claude command directory is absent, fall
back to the `.agents/skills/` surface and list only the skill files that carry
the installer's ownership marker — `.agents/skills/` is a shared namespace a
user may keep their own skills in:

```bash
skill_root=.agents/skills
receipt=.repo/install-metadata.json
if [ "$(jq -r '.mode' "$receipt" 2>/dev/null)" = linked ]; then
  skill_root=.agents/skills/repo
fi
for file in "$skill_root"/repo-*/SKILL.md; do
  if [ -f "$file" ] && [ -r "$file" ] && grep -qF '<!-- repo-skills:codex-managed -->' "$file"; then
    printf '%s\n' "$file"
  fi
done
```

For Claude, drop the `.md` extension to get the verb. For a skill, use the
parent directory name without the `repo-` prefix. Read its frontmatter
`description:`. Use this same list for named-command help.

**Linked version.** When `.repo/install-metadata.json` has `mode: linked`,
read the active version for either runtime from the channel:

```bash
version_file=$(jq -er '.link_root + "/repo/" + .channel + "/VERSION"' .repo/install-metadata.json)
cat "$version_file"
```

The receipt records the minimum compatible version. A linked install has no
install date. If the channel is unreadable, report its path as unavailable.

**Copy version and date.** `install-metadata.json` (tracked) carries `version`,
`commands`, and `dev`; read it from `.claude/skills/repo/install-metadata.json`,
falling back to the tracked `.agents/skills/repo/install-metadata.json` mirror.
The install date lives in the gitignored
`.claude/skills/repo/.install-local.json` sidecar (`installed_at`), so it is
present only on the machine that ran the install; older installs still keep
`installed_at` inline in `install-metadata.json`. Use whichever is present for
the date below, and simply omit "(installed <date>)" when neither has it (e.g.
a fresh clone on another machine) — its absence is expected, not an error.

### 2. Present the overview

Structure it like this:

```
## Repo Skills v<version> (installed <date>)

General repository hygiene and environment tools. Commands **apply their
safe, reversible fixes by default** and report each change; add `--ask`
to review and confirm first. Irreversible removals (branches, worktrees,
stashes, untracked files) always need an explicit opt-in.

### Everyday
| Command | When to reach for it |
|---------|----------------------|
| /repo:reset | Done with a task — get back on main, synced, stale state reviewed |
| /repo:followups | End of session — file follow-on work surfaced this session as issues, here or in the right upstream tool repo |
| /repo:decide | Blocked on the operator — put the decision as ranked options (best to worst, each with why) they can answer with a number |
| /repo:handoff | Rolling the session (context full, CLI update) — preserve what only the session knows, then restart |
| /repo:tidy  | Working tree cluttered with build artifacts and temp files |
| /repo:browser | Set up or check browser automation (Browser Use CLI, agent skill, auth, cloud credits) — report-first, installs only on confirm |
| /repo:sudo | One-time machine setup — grant passwordless sudo (validated drop-in) so an agent over SSH isn't blocked on password prompts |
| /repo:release | Cut a release — pre-flight, semver, CHANGELOG, version bump, tag, GitHub Release. Supports per-project release policy via named phase-boundary seams in `.repo/release-policy.md` |

### Periodic maintenance
| /repo:all | The whole hygiene pass in order — audit, scrub, docs, tidy, update-tools, deps check, reset |
| /repo:audit | Monthly sweep, or after a big refactor/import |
| /repo:scrub | What does the public surface expose? Code, history, issues, PRs, forks — report-only |
| /repo:host-optimize | Prep/re-check a Mac (or Linux box) for heavy Loom/agent build use — Gatekeeper churn, backup-agent interference, build-tree bloat |
| /repo:update-tools | Keep Loom/Anvil/Repo Skills installs current |
| /repo:deps | Keep third-party deps current — reconcile organization policy, Dependabot-first setup (Renovate opt-in), and bot PRs |
| /repo:optimize-ci | CI slow or expensive — find unfiltered jobs, broken cache keys, superseded runs; ranked by measured minutes saved |
| /repo:org-policy | Preview/install canonical organization preferences from the current client repo |

### Focused checks
| /repo:docs | Documentation health — content, README structure, cross-refs |
| /repo:branches | ... |
| /repo:gitignore | ... |
| /repo:links | ... |
| /repo:orphans | ... |
| /repo:readme | ... |
```

(`audit` runs the branch/gitignore/links/orphans/readme checks; `docs` is the
canonical doc command and subsumes `readme` + `links`.)

Group whatever is actually installed into those three buckets (everyday /
periodic / focused); put unrecognized commands in a fourth "Other" group with
their frontmatter descriptions.

### 3. Close with orientation

- Where to start: `/repo:audit` for a first look at repo health, `/repo:reset`
  at the end of a work session
- Most commands take an optional path to limit scope. Safe fixes apply by
  default; add `--ask` to review first, or `--prune` to also remove
  confirmed-safe branches/worktrees (after a permanent-loss check)
- Full details per command: `/repo:help <command>` (`/repo-help <command>` in
  Antigravity CLI), or open the file listed for that verb in step 1
- Updating: `/repo:update-tools` for installed tool packages (source:
  https://github.com/2AMLogic/repo); `/repo:deps` for third-party dependencies
  (organization policy + updater setup + bot-PR triage)

## Steps — with a command argument

Run the same discovery as in overview step 1. Match the requested verb exactly
and open the file from that list — `.claude/commands/repo/<name>.md`, or its
`.agents/skills/repo-<name>/SKILL.md` copy when running from `.agents/`.
Summarize what it does, its usage, which actions need confirmation, and one
concrete invocation. If the verb is missing, say so and list the installed
commands.

## Notes

- This is a read-only command: it never runs the other commands, only
  describes them
- Keep the overview short enough to read in one screen — the point is
  orientation, not documentation

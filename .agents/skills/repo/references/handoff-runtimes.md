# `/repo:handoff` — Antigravity CLI and Codex CLI

## Antigravity preflight (step 0)

For `ANTIGRAVITY_AGENT=1`. The reader of the note is
the `"repo-skills-handoff"` entry in `.agents/hooks.json`. Verify that the file
contains one JSON object, that the entry and its `SessionStart` hook are
enabled, and that the command reaches the handoff hook from `.agents/`.
Copy installs use the bridge and its sibling handoff script. Linked
installs use the recorded channel's dispatcher to verify the bridge,
handoff script, and minimum version. Check that `.claude/handoff.md` is
gitignored.

```bash
(
  git check-ignore -q .claude/handoff.md || exit 1
  # Select enabled entries explicitly because jq's // treats false as absent.
  AGY_CMDS="$(jq -sre '
    select(length == 1 and (.[0] | type == "object"))
    | .[0]["repo-skills-handoff"] as $e
    | select(($e | type) == "object" and $e.enabled != false)
    | ($e.SessionStart // [])[]?
    | select(.enabled != false and (has("type") == false or .type == "command"))
    | .command | strings' .agents/hooks.json)" || exit 1
  AGY_DISPATCH=""
  if [ -f .repo/install-metadata.json ]; then
    AGY_DISPATCH="$(jq -sr '
      if length == 1 and (.[0] | type == "object") then .[0]
      else error("install metadata must contain one JSON object") end
      | select(.mode == "linked")
      | .link_root + "/repo/" + .channel + "/hooks/dispatch.sh"
    ' .repo/install-metadata.json)" || exit 1
  fi
  if [ -n "$AGY_DISPATCH" ]; then
    AGY_QUOTED="$(jq -nr --arg p "$AGY_DISPATCH" '$p | @sh')" || exit 1
    # Match the installed dispatcher invocation without evaluating hook commands.
    AGY_PREFIX="d=$AGY_QUOTED"'; if [ -x "$d" ]; then "$d" agy:SessionStart && exit 0; fi; '
    while IFS= read -r c; do
      case "$c" in
        "$AGY_PREFIX"*)
          (cd .agents && "$AGY_DISPATCH" agy:SessionStart --check </dev/null) && exit 0
          ;;
      esac
    done <<<"$AGY_CMDS"
  else
    while IFS= read -r c; do
      case "$c" in
        */guard-agy-bridge.sh)
          (cd .agents && test -x "$c" && test -x "${c%/*}/session-start-handoff.sh") && exit 0
          ;;
      esac
    done <<<"$AGY_CMDS"
  fi
  exit 1
)
```

If the entry or its command is missing, disabled, or stale, re-run the
installer in the consumer's copy or linked mode with `--no-codex` omitted.
If the installer skipped local hooks because the workspace shares its hook
configuration, make the copy-installed hook scripts trackable and reinstall.
For a missing or outdated linked channel, repair the host payload or
activate a compatible version in the recorded channel. If
`.agents/hooks.json` fails validation, correct it to contain one JSON object.

## Version check (step 3)

```bash
agy --version                    # Antigravity: no upstream check, so latest is unknown
codex --version                  # Codex
npm view @openai/codex version 2>/dev/null   # latest Codex, if npm is available
```

`agy update` applies any available Antigravity upgrade.

## Restart block (step 5)

| Runtime | Quit | Update | Relaunch | Note |
|---|---|---|---|---|
| Antigravity CLI | `Ctrl+D Ctrl+D` or `/exit` | `agy update` | `cd <repo-root> && agy` (`agy -c` resumes) | announced by the `.agents/hooks.json` SessionStart hook |
| Codex CLI | `Ctrl+C` or `/exit` | `npm update -g @openai/codex` | `cd <repo-root> && codex` | not announced: `cat .claude/handoff.md` |

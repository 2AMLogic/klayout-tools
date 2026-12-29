# `/repo:handoff` — Antigravity CLI and Codex CLI

## Antigravity preflight (step 0)

For `ANTIGRAVITY_AGENT=1`. The reader of the note is
the `"repo-skills-handoff"` entry in `.agents/hooks.json`. Verify that the file
contains one JSON object, that the entry and its `SessionStart` hook are
enabled, and that the command reaches the handoff hook from `.agents/`.
Copy installs use the bridge and its sibling handoff script. Linked
installs use the recorded channel's dispatcher to verify the bridge,
handoff script, and minimum version. The block also prints a check-4
verdict on `.claude/handoff.md`; only the reader check decides the block's
exit status.

```bash
# Where the note lives (step 4): a linked worktree's note goes to the main
# checkout, which Loom's cleanup does not remove. NOTE_ROOT is the checkout
# that holds it, so check 4 asks there.
NOTE_ROOT="$(git rev-parse --show-toplevel 2>/dev/null)" || NOTE_ROOT="$PWD"
COMMON="$(git -C "$NOTE_ROOT" rev-parse --git-common-dir 2>/dev/null)" || COMMON=""
GITDIR="$(git -C "$NOTE_ROOT" rev-parse --absolute-git-dir 2>/dev/null)" || GITDIR=""
if test "$COMMON" = "${COMMON#/}"; then COMMON="$NOTE_ROOT/$COMMON"; fi
case "$COMMON" in */.git)
  if test -n "$GITDIR" && test "$GITDIR" != "$COMMON"; then NOTE_ROOT="${COMMON%/.git}"; fi ;;
esac

# Check 4 — is the note safe from being committed? Non-blocking: it
# auto-fixes (see below), so it prints its verdict and never the exit status.
if git -C "$NOTE_ROOT" check-ignore -q .claude/handoff.md; then
  echo "check 4: .claude/handoff.md is gitignored"
elif git -C "$NOTE_ROOT" ls-files --error-unmatch .claude/handoff.md >/dev/null 2>&1; then
  echo "check 4: .claude/handoff.md is TRACKED — no ignore rule protects it"
else
  echo "check 4: .claude/handoff.md is not gitignored — add the entry"
fi

# Reader preflight — the blocking half.
(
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

The check-4 verdict never blocks; it auto-fixes, exactly as check 4 does in
the Claude Code path. `install.sh` writes no `.claude/handoff.md` rule, so a
fresh install reports `not gitignored` until the entry exists: add a
`.claude/handoff.md` line to `$NOTE_ROOT/.gitignore`, only if that file does
not already carry that line, and say that it was added. Then rerun
`git -C "$NOTE_ROOT" check-ignore -q .claude/handoff.md`: an existing or new
line can lose to a later `!` rule. If it still fails, name the winning rule to
the operator (`git -C "$NOTE_ROOT" check-ignore -v .claude/handoff.md`) and do
not write the note to disk. Under `--dry-run`, report the verdict and add
nothing. `TRACKED` means the note is already in the index, which no ignore
rule can protect: do not add one, report it, and leave
`git -C "$NOTE_ROOT" rm --cached .claude/handoff.md` to the operator. Until
then step 4 leaves the file as it is and gives the note in the conversation.

## Version check (step 3)

```bash
agy --version                    # Antigravity: no upstream check, so latest is unknown
codex --version                  # Codex
npm view @openai/codex version 2>/dev/null   # latest Codex, if npm is available
```

`agy update` applies any available Antigravity upgrade.

## Restart block (step 5)

Use these rows only after step 4 writes the new note to disk. For a note
delivered in chat, copy it before quitting and paste it into the next session,
even under `--force`.

| Runtime | Quit | Update | Relaunch | Note |
|---|---|---|---|---|
| Antigravity CLI | `Ctrl+D Ctrl+D` or `/exit` | `agy update` | `cd <repo-root> && agy` (`agy -c` resumes) | announced by the `.agents/hooks.json` SessionStart hook when the reader preflight passes. After a forced reader failure, run `cat <note-path>`. |
| Codex CLI | `Ctrl+C` or `/exit` | `npm update -g @openai/codex` | `cd <repo-root> && codex` | not announced: `cat <note-path>` (`$NOTE_ROOT/.claude/handoff.md`, expanded) |

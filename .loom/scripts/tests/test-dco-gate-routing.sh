#!/usr/bin/env bash
# Resolve the sign-off guide exactly as Builder and Doctor instruct a consumer.
# Backticks and $PR_NUMBER below are literal text in the installed guides.
# shellcheck disable=SC2016
# The daemon's forge fixtures live in loom-daemon/tests/dco_gate.rs.
set -eu

scripts_dir="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$scripts_dir/../../.." && pwd)"
roles="$root/.claude/commands/loom"
[[ -d "$roles" ]] || roles="$root/defaults/.claude/commands/loom"

for role in doctor builder-pr; do
    for prompt in "$roles/$role.md" "$root/.agents/skills/loom-$role/SKILL.md"; do
        guide="$(sed -n 's/.*`\([^`]*commit-signoff\.md\)`.*/\1/p' "$prompt")"
        if [[ "$guide" != .loom/docs/commit-signoff.md || ! -r "$root/$guide" ]]; then
            echo "$prompt refers to an unavailable installed guide: $guide" >&2
            exit 1
        fi
        grep -Fx 'loom-daemon forge dco-gate "$PR_NUMBER"' "$root/$guide" >/dev/null
        grep -F 'DCO_GATE=operator' "$prompt" >/dev/null
        grep -F 'DCO_GATE=proceed' "$prompt" | grep -F 'Gitea' >/dev/null
        grep -F 'retry or report the error' "$prompt" >/dev/null
        if [[ "$role" == builder-pr ]]; then
            # Both handoff checklists must defer to the same three outcomes.
            [[ $(grep -Ec '^(- \[ \]|[0-9]+\.).*"DCO sign-off".*command error' "$prompt") == 2 ]]
        fi
        echo "Verified $role handoff in ${prompt#"$root"/}"
    done
done

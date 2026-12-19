# `/repo:followups` Reference — Requester attribution and filing rationale (step 5)

Moved verbatim from `commands/repo/followups.md` (step 5). Read this before running that step.

**Attribute the requester.** Every newly filed issue body MUST end with exactly
one requested-by marker, written into the scratch body before the payload is
built, for this-repo and upstream targets alike:

`<!-- loom:requested-by login=<login> via=<session|agent> -->`

A dashboard reading the filed issue otherwise sees only the token's login,
which on a shared host is usually the operator's even when an agent started the
follow-up on its own (repo#556). Resolve `login` and `via` from the
**invocation context**, once per run:

- **Operator session** — a human operator ran `/repo:followups` in this
  session: `login=<operator GitHub login> via=session`.
- **Agent-originated** — an autonomous agent ran it as part of its own work
  (a Loom role such as builder, doctor, or champion, with no operator turn
  asking for it): `login=<initiating role> via=agent`, e.g.
  `login=builder via=agent`. This holds even when the agent and the operator
  share the same token.

**The token's authenticated login alone does not establish the requester.**
`gh api user --jq .login` names whoever owns the token, not who asked; never
infer a human requester from a shared agent token, and never mark agent work
`via=session`. If a human requester is established but their GitHub login is
not known, ask for it before filing (the token's login may be offered as a
suggestion, not assumed) rather than inventing one. If an agent-originated run
cannot name its initiating role, leave its candidates unfiled and list them,
the same way an UNKNOWN target is handled. Attribution never bypasses step 4:
an unattended run still needs the same explicit prior authorization to file.

The marker is appended after step 3b's scrub and carries only the login and
`via` — no session, sweep, or host identifiers. Show it in step 4's body
preview so the operator approves the attribution along with the body. **Only
the real marker counts:** a marker inside a fenced example does not attribute
anything, and any requested-by line the drafted body already carries outside a
fence (quoted from the session, say) is removed so the appended one is the only
effective marker — step 2 of the recipe above fails on zero or on more than
one. Because `jq --rawfile` serializes the file verbatim, the marker reaches
the POSTed `body` unchanged. Comments posted on existing matches (below) are
outside this rule and carry no marker.

Two reasons this is the documented form rather than
`gh issue create --body "$(cat <<'EOF' … EOF)"`:

- **Rate-limit pool.** `gh issue create` is GraphQL-backed; `POST
  repos/…/issues` is REST. GraphQL exhausts first on a busy agent host, and
  filing is the step you least want to lose — it runs *after* the user has
  already approved the set.
- **The body never re-enters the shell.** A heredoc body is still shell input:
  a line containing `>=`, backticks, or `$(…)` gets tokenized by the shell and
  by command-matching guards, which can deny the call outright. `jq --rawfile`
  reads the file as one raw string and JSON-escapes it, so markdown checkboxes,
  headings, and code fences survive verbatim.

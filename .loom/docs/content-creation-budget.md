# The captain's content-creation budget (#17578)

GitHub throttles **content creation** per actor (the secondary rate limit that
answers "You have exceeded a secondary rate·limit and have been temporarily
blocked from content creation", the signature spelled with `·` as
`judge.md`'s table does). Every fleet host writes as the one dispatch
App, so the fleet's writes share one ceiling however modest each host is. On
2026-12-21 a burst offered about 600 content-creating writes in an hour (287
issue comments, 151 issue creations, 135 PR creations, 25 PR comments; a
pre-burst hour had about 30), GitHub blocked the writer identity, and no host
dispatched for about 30 minutes ([#17573](https://github.com/2AMLogic/loom/issues/17573)).

Two captain-side mechanisms keep the identity under that ceiling:

- **The fleet-wide hold** ([#17575](https://github.com/2AMLogic/loom/issues/17575),
  `fleet_dispatch/write_hold.rs`): the first host GitHub refuses reports it, every
  host's claim waits until `Retry-After` passes, and one probe write ends the
  hold.
- **The budget** (this document, `fleet_dispatch/write_budget.rs`): the captain
  grants a permit per writer identity at a rate the fleet store sets, below
  GitHub's ceiling, so the hold has nothing to react to.

Both sit behind **one gate** (`fleet_dispatch/write_gate.rs`): the hold comes
first, since it is GitHub's own answer, and only an open hold reaches the budget.

## The budget

A token bucket **per writer identity**, on the captain's monotonic clock, soft
state like everything else the captain keeps (a restart forgets it; the next
write finds a full bucket).

| | |
|---|---|
| Rate | `fleetDispatch.writeBudgetPerHour` in the fleet store's `config.defaults` (fleet-wide: every host writes as the one App, so the host tiers do not overlay it). Default `240`. |
| Ceiling | The rate is clamped to `1..=400`: GitHub's guidance for one actor is 500 content-generating requests an hour and 80 a minute, and the headroom is for the writes that ask for no permit. A zero, a non-integer or a value over 400 falls to the default or is clamped, and the captain's log says which. |
| Burst | A quarter of an hour's allowance, between 12 and 60: every roster host can claim at once after a captain roll, and a full bucket plus a minute's refill stays under 80. |
| Identity | One bucket, `fleet-writer`: claims, `next` offers and every `/v1/write-permit` request are charged to it. The request's `writer` (`app-<id>`, a bot's login) is logged but opens no bucket of its own, since the captain cannot tell another name for the dispatch App from a second actor (`write_budget::canonical_writer`). |
| Answer | `granted: true`, or `granted: false` with `reason` and `retry_after_s`: when a permit will be. |

Whatever the store sets, a full bucket plus an hour's refill stays under 500
and a full bucket plus a minute's under 80 (`no_rate_the_store_can_set_reaches_githubs_ceiling`).

### Two classes

| Class | Writes | Under contention |
|---|---|---|
| `verdict` | a claim's lease comment, a Judge verdict, a merge | **last to wait**: granted to the last permit |
| `proposal` | an Architect, Hermit or Guide proposal | **first to wait**: may spend only the upper half of the bucket |

A proposal queues once the bucket's level falls to its floor (the lower half),
while verdicts on the same identity are still granted, and a verdict queues
only when the identity really has nothing left. The refill serves verdicts
first; proposals flow again once verdict demand drops below the rate and the
level recovers past the floor.

## What asks for a permit

Operator direction (the operator's infra tracker, 2026-12-21): content-creating writes
should mostly go through the write Worker (`github-write`); a write that stays
direct is the exception. Worker routing is **not complete** — the `fleet-roles`
profile changes are still an operator ruling (#17593 owns the Loom-side
routing) — so the table below lists what is direct today, whether it asks the
captain for a permit, and whether it is expected to move.

Every direct write that reaches GitHub as the dispatch App now asks, at the
last point before it is sent:

- **A write the daemon spawns** asks in the `gh` facade
  (`GhInvocation::execute`, the one `gh` spawn choke point, #9985): the
  argv says what it creates (`gh_invocation/route.rs`, `permit_class`), so
  every site is covered — `forge comment`'s POST and its GraphQL
  `addComment` fallback, `forge create-issue` and its REST fallback, the
  reconciliation comments, a review — without each remembering to.
- **A write a script or a role agent sends itself** — `create-pr.sh`'s
  `gh pr create`, an agent's `gh issue comment`, `gh pr review` — asks in
  the agent `gh` front (`agent_gh/write_span.rs`), which every dispatched
  session has first on `PATH` as `gh`. A child the facade spawned is
  booked (`LOOM_GH_BOOKED`) and never asks twice: one write, one permit.
- **The sanctioned merge** (`merge-pr.sh` → `loom-daemon merge-pr
  merge-exec`) asks in the orchestrator before its first forge write. A
  merge is not content creation in GitHub's eyes, but it spends the
  writer's allowance like one, so it is paced with the verdicts.

| Write | Where | Class | Asks now? | Expected to move |
|---|---|---|---|---|
| A step's **lease comment** (every claim begins with one) | `sweep_registry/step_spawn/lease.rs`, `cli/pr_lease.rs` | `verdict` | **Yes**, through `/v1/claim` itself: the gate takes a permit before the table grants and spends it on the grant. The claim's own POST is marked already-permitted (`write_already_permitted`), so it spends **one permit in total**; a yield, a hold or a Doctor-grant comment the live lease posts later asks for its own. A claim with no permit is refused `write_queued` with `retry_after_s`, a free pass (no forge call). `next` offers stop the same way. | No — it is the forge's ownership record (#17576 may change when it is written) |
| A **verdict comment** | `scripts/post-verdict.sh` → `forge_gh_comment_rl_safe` → `loom-daemon forge comment` | `verdict` | **Yes**, in the facade. Held: `forge comment` exits 75 and `post-verdict.sh` exits 75 — nothing posted, no labels applied, retry on a later pass | Possibly, with #17576 |
| A **merge** | `scripts/merge-pr.sh` → `merge-pr merge-exec` → `forge_merge_pr` (`gh api …/merge -X PUT`) | `verdict` | **Yes**, before the first forge write. Held: the `HOLD` sentinel, exit 5 — nothing written, re-queue on a later pass, like a required-check hold. A granted merge GitHub blocks as content creation is reported with its `Retry-After` | No (needs `pull_requests: write`) |
| A **PR creation** | `scripts/create-pr.sh` (`gh pr create`, REST fallback `POST …/pulls`) | `verdict` | **Yes**, in the `gh` front (every dispatched session's `gh`). Held: exit 75, nothing sent | No (the known hard case) |
| An **issue creation**: Architect / Hermit / Guide proposals, Curator filings, Builder issues, watchdog escalations, epics | `scripts/create-issue.sh` (behind the fleet filing slot #13918) → `loom-daemon forge create-issue` (`forge_create_issue.rs`); in-daemon creators reach the facade the same way | `proposal` | **Yes**, in the facade, inside the filing lock. Held: `forge create-issue` exits `75` (`write_deferred`), the code `create-issue.sh` already returns for a deferred burst — nothing filed, the duplicate checks unchanged | **Yes**: proposals are the Worker's `create_issue` under the bounded-broker option |
| A **role's comment** on an issue or PR (Curator, Champion, a Doctor's note) | `scripts/post-comment.sh` and `forge_gh_comment_rl_safe` (`forge comment`, gated in the facade); a role agent's own `gh issue comment` / `gh pr comment` through the `gh` front | `verdict` | **Yes**, both paths | **Yes**: ordinary issue and PR comments are the Worker's under the bounded-broker option |
| **PR reviews and review comments** | a role agent's `gh pr review`, `gh api POST …/reviews`, `…/comments`, `…/replies` through the `gh` front; a daemon site through the facade | `verdict` | **Yes**: the content routes are the same rule (`CONTENT_ROUTES`) on both paths | Possibly, with #17576 |
| **Reconciliation comments**: a re-anchored or unanchored verdict, a CI-gate recovery note, a dependency classification note, a claims-room drain | `claim_reconciliation/{verdict_invalidation,unanchored_verdict,ci_gate_recovery}.rs`, `dep_classify/apply.rs`, `fleet/drain_reset.rs`, `worktree_ops/gh.rs` | `verdict` | **Yes**, in the facade. Held: the call is `Unavailable::WriteDeferred`, nothing is sent, and the site's next pass posts it | Possibly, with #17576 |

### What stays direct, and why

- **Worker-routed writes** — `complete_curation`, `notify_cleared_blocker`
  and `apply_marker_edit` go through the `github-write` broker
  (`fleet_curation_broker.rs`) under their own Apps — are unchanged: no
  permit is asked, and the broker's own refusal (a throttle included) fails
  closed exactly as before, never falling back to a direct write. Off fleet
  mode the same verbs write directly and, fleet mode being off, ask nothing.
- **Not content-creating**: label edits (`gh issue edit --add-label`,
  `label_flip`), issue and PR body edits (`--patch-created`), a close, a
  reopen, a delete, and every read. `permit_class` returns nothing for
  them, whatever a site declared.
- **Depends on configuration**: a `gh` that is not the front (a host without
  the shim on `PATH`, an operator's shell that bypasses it) sends a script's
  write unpaced; the daemon's own writes still ask, in the facade. A Gitea
  workspace (`forge_comment.rs`'s curl transport, `gitea_api`) has no
  GitHub content ceiling and asks nothing. `LOOM_WRITE_PERMIT_WAIT_SECS`
  bounds the wait (default 30 s); a `retry_after_s` past it returns the
  deferral at once.

So the budget now paces **every direct content write**: a claim's lease
comment through `/v1/claim`, and everything else through `/v1/write-permit`
at the boundary that sends it. A transport fallback (`gh issue create` →
REST, REST → GraphQL `addComment`) asks once per attempt that reaches
GitHub, so a write that falls back spends two permits — the safe direction.

## The wire

`POST /v1/write-permit` — `{host_id, writer, class}` → `{server_epoch, granted}`
or `{server_epoch, granted: false, reason: write_held | write_queued,
retry_after_s}`, HTTP 200 either way (a refusal is an answer, never a failure).
Identity and `host_id` are checked as on every route (`403`), and a malformed
`writer` or `class` is `400`.

Every grant carries a `permit_id`. A caller whose write GitHub refused **must**
report it, whichever grant it was: that arms the fleet-wide hold. A grant made
while the hold's time has passed is the hold's **one probe write** (#17575), and
also needs its success reported. The caller answers with
`POST /v1/release` `{assignment_id: permit_id, outcome: success}` when the
write landed, or `POST /v1/refuse` `{assignment_id: permit_id, reason:
content_creation_blocked, retry_after_s?}` when GitHub refused it. Unanswered,
it lapses at the captain in 120 s like a probe claim.

`RefusalReason::write_queued` on `/v1/claim` is additive: an older worker reads
it as `other` and still refuses; an older captain never sends it.

## The worker's side

`loom-daemon fleet-dispatch write-permit acquire --class verdict|proposal
[--writer ID] [--wait-secs N]` asks and waits up to `N` seconds (default 30):
exit 0 when granted (printing the permit id), exit 0 and
nothing when fleet mode is off or the captain could not be asked (the write
goes unpaced, the fallback counted), exit 75 (`EX_TEMPFAIL`) when no permit
came: **the write must wait**. `write-permit done --permit ID --landed` (or
`--blocked [--retry-after-secs N]`) answers a permit. A re-ask waits as long as
the captain said; a time past `--wait-secs` exits 75 at once, and so does a
failed re-ask after a refusal.

`fleet_dispatch/write_permit.rs` is the library form for a caller in the
daemon: `acquire` asks, `settle` answers a grant (`Settled::Landed`, or
`Settled::Blocked` with the `Retry-After`), `class_for_argv` is the one rule
that says what a `gh` argv asks for, and `PERMITTED_ENV`
(`LOOM_GH_WRITE_PERMITTED=1`) marks a child whose write its parent already
asked about. A held write the daemon facade would have sent comes back as
`Unavailable::WriteDeferred`, whose text begins `write_deferred:` — the
`forge comment` and `forge create-issue` verbs exit 75 on it.

## Telemetry

- `/v1/write-permit` is a `loom.fleet_dispatch.call` span on both sides:
  `result` `granted` (with `reason` = the class) or `refused` with `reason`
  `write_held` / `write_queued` and `retry_after_s`.
- A claim refused `write_queued` is a `/v1/claim` span with that reason, and
  `loom.dispatch.reason` `captain_write_queued` on the worker's
  `loom.dispatch.step` span. It closes the host's draw for the rest of the
  tick, like `captain_write_held`: the identity is out for everyone.
- `loom.fleet_dispatch.refusals` gains `kind="permit"` beside `claim` and
  `refuse`.
- A probe permit's events are the hold's usual `write-hold` spans, its
  `permit_id` in place of an assignment id.

## Simulated replay

`write_budget::tests::replaying_the_burst_hour_queues_writes_and_draws_no_refusal`
offers the 2026-12-21 hour (598 writes in the burst's mix, issue creations as
proposals) to the budget at its default rate, against a GitHub that refuses at
80 a minute or 500 an hour, on a simulated clock. Writes land or wait and ask
again at `retry_after_s`; many wait, none is refused. The same hour without the
budget trips the simulated ceiling (`the_burst_hour_alone_trips_the_simulated_ceiling`).

The replay charges **every** write a permit, which is the state once all the
direct writers above call the gate. It does not show that today's fleet, where
only claims do, would stay under the ceiling.

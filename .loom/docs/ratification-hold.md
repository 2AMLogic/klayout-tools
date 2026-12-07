# Champion's Ratification Hold — Rationale and History

Reference material for
`defaults/.claude/commands/loom/champion-ratification-hold.md`, which carries the
normative rules and the tick. Nothing here is an instruction (same split as
`critical-file-hold.md`: the prompt is inlined into every Champion session, so
the incident narrative lives here).

## The observed miss (#12992)

In chip repos a target spec or decision record can say it is "ratified on
merge", "ratified by the operator's approval of the PR that lands it", or
"ratified only on human merge approval". Merging such a PR **is** the
ratification. Champion had no rule for it; it held these PRs only when its
merge-risk judgment happened to notice an "authority act".

The 2026-10-20 shadow evaluation of the new Champion (128 PRs) found judgment
can miss it: it would have merged a private design repo's spec PR, a spec the
operator had explicitly ruled not to ratify, because every mechanical criterion
passed. Operator direction (2026-10-20, attended `/fleet:decide`): "ratifying a
spec is likely to stick around as we design chips and I think [it is] best held
for an operator."

Fixtures from that run, all held by the detector when run against their heads:
sky130-dsp-fft#6, sg13g2-noc#6, sky130-droop-detector#8, sky130-lvds-tx#9,
sg13g2-dll#8, gf180-antifuse#61 and #92, gf180-sram#228. Their contents live in
private repos and are not copied; `ratification/tests.rs` carries minimal
reconstructions in the same path layouts.

## Why a mechanical detector, not judgment

The miss was a judgment miss, so the fix cannot be more judgment. The detector
(`loom-daemon champion-hold ratification`) is a pure function of the PR's head
contents: the same head always gives the same answer, and a push that removes
the clause clears the hold on the next tick.

It holds only files the PR adds, modifies or renames on a spec/decision path
**and** whose head content carries a ratification phrase. A bare path match does
not hold (a PR that edits `spec/README.md` without declaring ratification), nor
does a bare `Status: Proposed`. A fenced or quoted example of the phrase still
holds: a false hold costs one operator comment, a false pass ratifies a spec.

On a candidate path, a built-in or repository-configured phrase anywhere in the
file always holds. The fallback checks a proposed or ratified status together
with wording that links ratification to merge or approval. It skips a match
only when the entire passage explicitly denies ratification by this merge or
defers it to a separate PR, as in DR-015 (#15377). Mixed or ambiguous wording
still holds, even when the denial and an affirmative declaration share a
sentence. A period after a word such as `Inc.` can belong to an abbreviation.
The scanner keeps the hold if a denial starts after such a period, unless the
preceding passage ends with the status field or is itself a recognized denial
or deferral. A denial or deferral in a numbered list also keeps the hold. The
period in `1.` can introduce a list item governed by a condition above it.
Each changed file is evaluated independently.

A held PR that goes CONFLICTING is served by Doctor, hold intact (#13505): Doctor resolves and pushes, leaves `loom:blocked` and `loom:pr` on, and Judge re-reviews the new head; the keys (or the operator) then ratify the clean head.

## The keys ratify; the operator vetoes after (#16711)

Operator ruling 2026-12-03 (#16708): "I feel like we are overbuilding operator
gates. … The system has to scale without so much involvement from the
operator." The EE and market reviewer keys are now enough to ratify by merge.
When both trusted keys approve the PR's **current head**, the verb answers
`action=keys` (`keys=pass`) and the tick posts the ordinary
`ratification-release-respected` marker with a
`<!-- champion:ratification-keys-pass head=<sha> -->` line, then continues to
the other criteria — for a new PR and one already held alike. The release
reuses the existing marker on purpose: every reader of the released state
(`standing_hold`, `merge-pr.sh`, the merge-queue clear gate, Doctor's and the
digest's selectors) already honours it, so nothing else had to learn a new
marker. While the PR is open, Champion rechecks a release bearing the keys
line against the effective reviews. A later eligible EE rejection routes the
same head to Doctor. A later market `escalate` or `uncompetitive` restores
the operator hold. An explicit operator release covers the head it names.

What still holds: a missing, negative, untrusted or stale key (a push moves
the head off the keys), an unreadable candidate file, and any **other**
standing hold on the same PR — a merge-risk or critical-file hold (a
permission increase, a kept-set change) is not waived by the keys. The
operator's control moves after the merge: a 24-hour veto from the forge's
merge timestamp, exercised by revert or by reopening the decision
([`ratification-lane.md` § The post-merge veto](ratification-lane.md#the-post-merge-veto)).

## The ee key's rejection goes to Doctor (#16715)

Two gaps in how a held ratification PR reached the operator, both in the
`hold` notice of `champion-ratification-hold.md`. It said the PR was held
because merging ratifies, and how to release it, but not **what the two keys
found**: an operator had to open the `RATIFY-KEY` markers by hand, and a PR
whose ee key said `request-changes` looked exactly like one whose keys both
approved. The downstream release command (`scripts/ratify-key.sh release`)
could route an ee `request-changes` to Doctor by adding `loom:changes-requested`,
removing `loom:pr` and `loom:blocked`, and posting one comment linking the ee
review. Champion never invoked it. Such a PR stayed held for an operator who
could not release it (the keys do not approve), in a queue Doctor never lists.

### What changed

- **The notice shows the verdicts.** The verb
  (`loom-daemon champion-hold ratification`) already read the trusted
  comments to decide `keys=pass`; it now reports each key's effective verdict
  and review link at the head (`ee=`, `market=`, `ee_url=`, `market_url=`)
  from the same `resolve_status` the `ratification-lane status` report
  prints. The notice displays both reviews and records a fingerprint of their
  comment IDs, verdicts and reviewers. Dispatch compares it with the current
  effective reviews, including a review posted while Champion wrote the notice.
  `-` means the review is pending. A `legacy` marker omits the verdict.
  `unreadable` means a trusted record lacks the identity needed to select a review.
- **An ee `request-changes` is routed, on the tick that sees it.** The verb
  answers `action=doctor` when the ee key's effective trusted marker at the
  **current head** says `request-changes` — instead of `hold` on a first
  tick and, crucially, instead of `stands` on a repeat one: a review can
  land after the hold notice, and the `stands` branch would have re-parked
  the PR forever. The tick makes one `gh pr edit` (`loom:changes-requested`
  on, `loom:pr` off, `loom:blocked` off only when the other-holds read
  succeeded and said none stands) and posts one comment linking the ee
  review.
- **Idempotent per head.** The routing notice opens with the ordinary
  `ratification-release-respected` marker and carries
  `<!-- champion:ratification-doctor head=<sha> -->` on a line of its own —
  the #16711 shape, for the same reason: every reader of the released state
  (`standing_hold`, the merge-queue clear gate, Doctor's and the digest's
  selectors) already ends the hold's episode on that marker, so none had to
  learn a new one. Only `episode` reads the doctor line, to answer `routed`
  — quiet, but **not** `none` — on a repeat tick at that head: nothing may
  merge a head the ee key rejected. A moved head re-arms with a fresh hold
  for the keys to review. If the routing comment fails, Champion restores
  the verdict labels and attempts a pending notice. During a total comment
  outage it restores an existing Champion hold with `park-record apply`. A
  first handoff stays on the ordinary Champion queue until a notice can be posted.
- **The release decision's gates are kept.** 2am's `release` never routes on
  a key that does not count, and neither does the verb: a reviewer session in
  the PR's author set (2am#388 — the PR author, `Design-Author:` trailers,
  commit authors and committers, `Co-authored-by:` noreply logins, the
  authors of the issues the body closes or ratifies) or two keys from one
  session (2am#378) withholds the routing (`gate=self-author`,
  `gate=same-session`): the PR stays held for the operator and the notice
  says why. Champion reads the author set only when it would otherwise hand
  the PR to Doctor. If that read fails, the verb exits 3 and the tick retries — 2am's
  "refusing to certify non-authorship".
- **Another hold sharing the label is protected.** A merge-risk or
  critical-file hold on the same PR keeps `loom:blocked`: the comment still
  links the ee review and says the findings are fixed under that hold, which
  Doctor's held-PR rule (#11861) admits. An unreadable other-holds check or a
  failed verdict-label edit leaves the handoff pending. Champion posts one retry notice per head and keeps the
  PR parked. The notice lets the next tick retry even at the same head.

A market `escalate` / `uncompetitive` under an approving ee key stays with
the operator. The handoff preserves `loom:operator` and the park record in
the PR body. Every reader checks `loom:blocked` before it reads the body.

## Why it is distinct from the critical-file hold

Same shape (`loom:blocked` + reason-only park record + marker comments, so the
janitor's `loom:pr` + `loom:blocked` exception and `merge-pr.sh`'s #8112 guard
need no change), two deliberate differences:

1. **Never waivable.** `standing_auth_eval` runs inside `merge-risk` and `critical-files` only;
   this hold is evaluated outside it, so no `champion.standingAuthorizations`
   class (any flag combination) applies. The #12950 self-release path skips it
   because it keys on the merge-risk hold's marker, not this one.
2. **Release is the keys or a person's comment, not label absence.** The
   critical-file hold treats a hand-removed `loom:blocked` as the release
   (#9016). Here a removed label is re-asserted by the next tick, and only the
   two approving keys at the head (#16711) or a trusted non-bot, non-Champion
   comment opening with `clear the hold —`
   (the #12599 trusted-person rule; narrower than `merge-risk`'s phrases:
   `merge anyway` / `ok to merge` do not release a ratification) ends it.

A release is scoped to a head. A later push that still declares ratification
re-arms the hold: the text the keys or the operator released may not be the
text now on the PR. The re-arm is a fresh hold notice recording the new head (#14833) — the
quiet `stands` answer is given only at the head the standing notice records —
so the `champion:hold-state` marker that `merge-pr.sh --release-hold` reads
never names a head the hold has moved off.

## Config

`champion.ratificationPaths` (globs, additive to `spec/**`, `ratification/**`,
`decisions/**`, `docs/decisions/**`, `*decision*.md`) and `champion.ratificationPhrases`
(case-insensitive regexes, additive to the built-ins). Neither can remove a
built-in. An explicit path alone does not hold; the phrase test still applies.
Invalid phrase regexes degrade to literals.

## The reviewer-pair gate (#15430)

A proposed record can gate its own PR the other way round: not "merging
ratifies", but the two reviewer keys and the flip to `Ratified` must land in
this PR before it merges. No built-in phrase says that, and the status fallback
linked a ratification word to a merge word only on one line, so the same policy
held or cleared depending on where an editor wrapped it. A cleared record got
no hold and no key reviews.

With a `Status:` line in the file, one paragraph that carries all three now
holds, whatever its wording, emphasis or line wrapping:

- a ratification word (`ratif…`);
- the reviewer pair. A `key` or `keys` noun names the pair by itself, so up to
  two words may sit between it and `both` or `two`: `both keys`, `two keys`,
  `both of the keys`, `both ratification keys`, `both signing keys`,
  `two ratification keys`. The named pair needs no quantifier: `the EE and
  market keys`. Other supported spellings: `both independent reviewer keys`,
  `two key reviews`, `two independent reviews`, `independent reviewers`. A
  plain `two reviews` or `two code reviews` is an ordinary review request and
  does not count: before `review(s)`, only `independent`, `key` or `reviewer`
  may sit in between. The `independent` lead-in has no plurality requirement,
  so `an independent review` matches in the singular and a record that asks
  for one holds: the false hold costs one operator comment;
- the record's own PR: a merge word, or `this PR`, `that same PR`, `its own
  PR`, `this record's own PR`. A "separate" or "later" PR is a deferral, not
  this PR.

The status line is still required, so a process description in a README and a
bare `Status: Proposed` do not hold. A paragraph that names the pair, the PR
and a ratification word without gating anything still holds: the false hold
costs one operator comment.

## Rejected

- A new `loom:ratification-hold` label: needs a fleet-wide label and a
  `merge-pr.sh` guard change; the existing marker and label carry the state.
- Relying on merge-risk judgment: that is the observed miss.

Out of scope: judging whether a spec *should* be ratified; changing the
critical-file hold, the kept set or `merge-pr.sh`.

The reviewer lane that produces the key markers this hold waits on is documented in [`ratification-lane.md`](ratification-lane.md).

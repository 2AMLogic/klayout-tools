# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-20T23:44:59Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

_None._

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main *(held)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#10002**: place-and-route: global router routes nets through zero-capacity macro interiors instead of around them *(held)*

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1)

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #6269 (held)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push — open PR #8497 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs
- **#10062**: klt pdk stackup: curate IHP sg13g2, sg13cmos5l, and asap7 BEOL and multi-layer substrate stackups

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

_None._

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4075**: test flake: Install the klayout binary fails on ASAP7 DRC deck fixtures (PR #4074, recurrence of #4059) *(curated)* *(held)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#4771**: Friction: klt sim --batch-set --dry-run submits real batch jobs; --wait-for-capacity is refused with --batch-set *(curated)* *(held)*
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main *(curated)* *(held)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(curated)* *(held)*
- **#6898**: place-and-route: no thread-count control, so OpenROAD's detailed route runs on one core whatever the host has and a large block cannot finish inside any executor cap *(curated)* *(held)*
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check *(curated)* *(held)*
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#9061**: Observe the paginated release-PR lookup live on the next Release run with a release PR open *(curated)* *(held)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)* *(held)*
- **#9202**: Live-verify on gf180mcu: a routed block with single-pin net markers composes after #9197 *(curated)* *(held)*
- **#9322**: place-and-route: the post_route_spef OpenSTA session never reads macros[].lib, so a hard macro is untimed in spef_sta and the SDF *(curated)* *(held)*
- **#9367**: ci: narrow PR Python test matrix to 3.10 + 3.12 (2-way sharded), keep full 3.10–3.14 on merge_group + schedule *(curated)* *(held)*
- **#9369**: ci: shard + narrow PR Python test matrix (PR 2 of #9367) *(curated)* *(held)*
- **#9372**: extract: parasitics_compute, not device recognition, is the ~28 min of the post_route_spef extraction on a macro + filler top *(curated)* *(held)*
- **#9785**: Speed up GF180 Metal1 enclosure checks on dense routed layouts *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9904**: Split deck lists have no async submit, and shards waiting on slice capacity log nothing *(curated)*
- **#9946**: klt place-and-route: no request field lets the PDN reach the die boundary, so a block that must abut copies of itself is left as supply islands *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)*
- **#10002**: place-and-route: global router routes nets through zero-capacity macro interiors instead of around them *(curated)* *(held)*
- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218 *(curated)*
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1) *(curated)*
- **#10062**: klt pdk stackup: curate IHP sg13g2, sg13cmos5l, and asap7 BEOL and multi-layer substrate stackups *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#10055**: Share scalar I/O-delay Tcl emission between STA and place-and-route *(hermit)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 0 |
| Very important | 1 |
| Important | 4 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 2 |
| In Progress (`loom:building`) | 3 |
| Held, no other bucket | 28 |
| PRs awaiting review | 1 |
| Approved PRs awaiting merge | 0 |
| Curated | 27 |
| Architect / Hermit proposals | 2 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

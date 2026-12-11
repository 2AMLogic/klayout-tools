# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-11T01:30:13Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

_None._

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#9770**: fix: combinational equiv engine builds a vacuous miter with module-qualified parameter overrides

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms — open PR #6405 (held)
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' — open PR #6733 (held)
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it — open PR #6739 (held)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push — open PR #8497 (held)
- **#9395**: [Epic #8890] Phase 2: carry physical variants through the floorplan hierarchy — open PR #9415 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN
- **#9735**: klt sim: no test covers capacity_wait source=flag on a sharded batch run
- **#9739**: synthesize: disclose the region scope of ABC's timing target and delay
- **#9749**: Friction: klt lvs (klayout-runset, sg13g2.lvs) cannot read a reference whose ideal R and C cards carry a value and no PDK model: the second one crashes the runset's reader, exit 1 with no report and no finding naming the card
- **#9753**: Friction: klt signoff refuses a matching klayout-runset LVS report (runset_unrecognised_device) when the reference states one multiplied device as parallel unit cards: the source-class count is taken before the runset's simplification and the reference census after it
- **#9757**: lvs: source-card filter reads a ';' inline comment as a node name
- **#9761**: place-and-route: a route longer than the invoking session can neither finish nor be collected: no checkpoint inside the route stage, no submit-only or late collect for --backend batch, and declared inputs outside the request directory are refused
- **#9763**: place-and-route: OpenROAD invocation.json does not record the command line, so a rejected-invocation failure cannot be diagnosed
- **#9770**: fix: combinational equiv engine builds a vacuous miter with module-qualified parameter overrides
- **#9772**: synthesize: opt-in pre-placement repair stage scoped to Liberty violators (part A of #9751)

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#6405**: fix(sim): drop hand-listed forms from the noise exclusivity refusal *(held)*
- **#6473**: docs: record asap7 residual M5.W.3 as route-dependent router metal *(held)*
- **#6733**: fix: pluralize the signoff dependency count correctly *(held)*
- **#6739**: test: accept changelog.d fragments in the lvs CATEGORY_* changelog guard *(held)*
- **#7908**: fix: point kept batch decks at the submitted netlist and note a missing engine log
- **#9204**: fix(sim): say when a transient aborted at startup, not mid-run *(held)*
- **#9762**: fix(lvs): strip source-card comments before folding continuations
- **#9767**: feat(place-and-route): submit a single-unit batch route and collect it later
- **#9768**: feat(place-and-route): retain the OpenROAD argv and name the stderr head and version on a rejected run
- **#9769**: fix: diagnose and bind ideal SG13G2 reference passives before LVS
- **#9774**: test: cover capacity-wait source on sharded batch runs
- **#9775**: feat(synthesize): repair Liberty violations before placement

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#9765**: fix(signoff): count identical parallel unit cards once in the runset source census — closes #9753

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4075**: test flake: Install the klayout binary fails on ASAP7 DRC deck fixtures (PR #4074, recurrence of #4059) *(curated)* *(held)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#4771**: Friction: klt sim --batch-set --dry-run submits real batch jobs; --wait-for-capacity is refused with --batch-set *(curated)* *(held)*
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main *(curated)* *(held)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms *(curated)*
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' *(curated)*
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it *(curated)*
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(curated)* *(held)*
- **#6898**: place-and-route: no thread-count control, so OpenROAD's detailed route runs on one core whatever the host has and a large block cannot finish inside any executor cap *(curated)* *(held)*
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check *(curated)* *(held)*
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path *(curated)*
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#9061**: Observe the paginated release-PR lookup live on the next Release run with a release PR open *(curated)* *(held)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)*
- **#9202**: Live-verify on gf180mcu: a routed block with single-pin net markers composes after #9197 *(curated)* *(held)*
- **#9322**: place-and-route: the post_route_spef OpenSTA session never reads macros[].lib, so a hard macro is untimed in spef_sta and the SDF *(curated)* *(held)*
- **#9367**: ci: narrow PR Python test matrix to 3.10 + 3.12 (2-way sharded), keep full 3.10–3.14 on merge_group + schedule *(curated)* *(held)*
- **#9369**: ci: shard + narrow PR Python test matrix (PR 2 of #9367) *(curated)* *(held)*
- **#9372**: extract: parasitics_compute, not device recognition, is the ~28 min of the post_route_spef extraction on a macro + filler top *(curated)* *(held)*
- **#9735**: klt sim: no test covers capacity_wait source=flag on a sharded batch run *(curated)*
- **#9739**: synthesize: disclose the region scope of ABC's timing target and delay *(curated)*
- **#9749**: Friction: klt lvs (klayout-runset, sg13g2.lvs) cannot read a reference whose ideal R and C cards carry a value and no PDK model: the second one crashes the runset's reader, exit 1 with no report and no finding naming the card *(curated)*
- **#9753**: Friction: klt signoff refuses a matching klayout-runset LVS report (runset_unrecognised_device) when the reference states one multiplied device as parallel unit cards: the source-class count is taken before the runset's simplification and the reference census after it *(curated)*
- **#9757**: lvs: source-card filter reads a ';' inline comment as a node name *(curated)*
- **#9761**: place-and-route: a route longer than the invoking session can neither finish nor be collected: no checkpoint inside the route stage, no submit-only or late collect for --backend batch, and declared inputs outside the request directory are refused *(curated)*
- **#9763**: place-and-route: OpenROAD invocation.json does not record the command line, so a rejected-invocation failure cannot be diagnosed *(curated)*
- **#9770**: fix: combinational equiv engine builds a vacuous miter with module-qualified parameter overrides *(curated)*
- **#9772**: synthesize: opt-in pre-placement repair stage scoped to Liberty violators (part A of #9751) *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#8890**: Hierarchical analog floorplanning with shape alternatives and route-aware refinement

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 0 |
| Very important | 1 |
| Important | 3 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 13 |
| Held, no other bucket | 28 |
| PRs awaiting review | 13 |
| Approved PRs awaiting merge | 1 |
| Curated | 31 |
| Architect / Hermit proposals | 1 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

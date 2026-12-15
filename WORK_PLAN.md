# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-15T18:01:46Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#9899**: chore(loom): resync installed Loom to v0.20.136 *(held: champion merge-risk hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #6269 (held)
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms — open PR #6405 (held)
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' — open PR #6733 (held)
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it — open PR #6739 (held)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push — open PR #8497 (held)
- **#9395**: [Epic #8890] Phase 2: carry physical variants through the floorplan hierarchy — open PR #9415 (held)
- **#9860**: Use require_finite_number in array_check_request._finite (fixes OverflowError) — open PR #9865 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN
- **#9749**: Friction: klt lvs (klayout-runset, sg13g2.lvs) cannot read a reference whose ideal R and C cards carry a value and no PDK model: the second one crashes the runset's reader, exit 1 with no report and no finding naming the card
- **#9879**: Move sim-plan and sim-merge registrations into cli/parsers/sim_shards.py
- **#9904**: Split deck lists have no async submit, and shards waiting on slice capacity log nothing
- **#9918**: extract --parasitics: gate poly (50-200 kohm per net) enters the lumped net R on 0.10.0-generated MOS blocks, and the star puts it in series with current-carrying terminals
- **#9923**: lvs: on a pre-extracted layout.netlist, resistor X-card recovery and the fixed_offset_ohm correction are both keyed to layout.deck -- a chained-value reference can recover its resistors or compare R, not both
- **#9928**: LVS: with anchor_top_level_pins on, an open top-level pin is reported only as a refused pin anchor that blames a permuted bus and advises disabling anchoring
- **#9930**: klt sim: environment-level capacity-wait default and a documented harness submit contract

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#6405**: fix(sim): drop hand-listed forms from the noise exclusivity refusal *(held)*
- **#6473**: docs: record asap7 residual M5.W.3 as route-dependent router metal *(held)*
- **#6733**: fix: pluralize the signoff dependency count correctly *(held)*
- **#6739**: test: accept changelog.d fragments in the lvs CATEGORY_* changelog guard *(held)*
- **#9204**: fix(sim): say when a transient aborted at startup, not mid-run *(held)*
- **#9865**: fix(array-check): use require_finite_number to guard int overflow *(held)*
- **#9881**: refactor: move sim-merge and sim-plan registration into sim_shards *(held)*
- **#9925**: feat(lvs): add apply_resistor_fixed_offset and deck_missing warning
- **#9931**: fix(lvs): report pin.open under top-level pin anchoring

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#9899**: chore(loom): resync installed Loom to v0.20.136 *(held: champion merge-risk hold)*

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
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#9061**: Observe the paginated release-PR lookup live on the next Release run with a release PR open *(curated)* *(held)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)*
- **#9202**: Live-verify on gf180mcu: a routed block with single-pin net markers composes after #9197 *(curated)* *(held)*
- **#9322**: place-and-route: the post_route_spef OpenSTA session never reads macros[].lib, so a hard macro is untimed in spef_sta and the SDF *(curated)* *(held)*
- **#9367**: ci: narrow PR Python test matrix to 3.10 + 3.12 (2-way sharded), keep full 3.10–3.14 on merge_group + schedule *(curated)* *(held)*
- **#9369**: ci: shard + narrow PR Python test matrix (PR 2 of #9367) *(curated)* *(held)*
- **#9372**: extract: parasitics_compute, not device recognition, is the ~28 min of the post_route_spef extraction on a macro + filler top *(curated)* *(held)*
- **#9749**: Friction: klt lvs (klayout-runset, sg13g2.lvs) cannot read a reference whose ideal R and C cards carry a value and no PDK model: the second one crashes the runset's reader, exit 1 with no report and no finding naming the card *(curated)*
- **#9763**: place-and-route: OpenROAD invocation.json does not record the command line, so a rejected-invocation failure cannot be diagnosed *(curated)* *(held)*
- **#9785**: Speed up GF180 Metal1 enclosure checks on dense routed layouts *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9879**: Move sim-plan and sim-merge registrations into cli/parsers/sim_shards.py *(curated)*
- **#9904**: Split deck lists have no async submit, and shards waiting on slice capacity log nothing *(curated)*
- **#9918**: extract --parasitics: gate poly (50-200 kohm per net) enters the lumped net R on 0.10.0-generated MOS blocks, and the star puts it in series with current-carrying terminals *(curated)*
- **#9923**: lvs: on a pre-extracted layout.netlist, resistor X-card recovery and the fixed_offset_ohm correction are both keyed to layout.deck -- a chained-value reference can recover its resistors or compare R, not both *(curated)*
- **#9928**: LVS: with anchor_top_level_pins on, an open top-level pin is reported only as a refused pin anchor that blames a permuted bus and advises disabling anchoring *(curated)*
- **#9930**: klt sim: environment-level capacity-wait default and a documented harness submit contract *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#8890**: Hierarchical analog floorplanning with shape alternatives and route-aware refinement

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 1 |
| Important | 2 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 9 |
| Held, no other bucket | 27 |
| PRs awaiting review | 10 |
| Approved PRs awaiting merge | 1 |
| Curated | 31 |
| Architect / Hermit proposals | 1 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-21T03:00:55Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#10066**: Bump Repo Skills 0.29.20 -> 0.29.29 *(held: champion merge-risk hold)*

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
- **#10067**: functional-verification options.sdf: Icarus's runtime "VPI error: Could not insert intermodpath!" is not gated, and a ~310k-entry INTERCONNECT annotation on a ~123k-cell netlist does not finish a 200-clock run
- **#10068**: klt gen: single-ended square and octagonal spiral_inductor PCell
- **#10071**: klt extract: SG13G2 inductor3 center-tap recognition and LVS
- **#10075**: extract/lvs: report abstract-cell extraction sub-stages and instance counts
- **#10076**: lvs: run layout-form gate-level LVS on batch with stream-bound signoff provenance
- **#10077**: extract: profile and reduce abstract-instance pin wiring cost for power-only cells
- **#10084**: extract: Netlist.dup() dominates abstract-cell extraction of a large flat block and grows faster than the design
- **#10090**: sim(batch): staged_model_inputs comparison cannot cover sky130's model closure (319 files > 64-entry worker capture); fail closed on incomplete digests and bind to the variant

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#10079**: feat(extract): report abstract-cell sub-stages and wiring counts
- **#10080**: feat(lvs): run layout-form gate-level LVS on the batch backend
- **#10085**: perf: answer recurring abstract pin probes from net polygons
- **#10086**: feat(extract): recognise the sg13g2 centre-tapped inductor3 winding
- **#10088**: perf(extract): stop copying the extracted netlist
- **#10089**: feat: add square and octagonal spiral_inductor generator

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#9994**: fix: re-submit stalled batch-set members under --capacity-retries
- **#10066**: Bump Repo Skills 0.29.20 -> 0.29.29 *(held: champion merge-risk hold)*
- **#10087**: feat: curate IHP and asap7 stackups with layered substrate report — closes #10062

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
- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218 *(curated)* *(held)*
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1) *(curated)*
- **#10062**: klt pdk stackup: curate IHP sg13g2, sg13cmos5l, and asap7 BEOL and multi-layer substrate stackups *(curated)*
- **#10067**: functional-verification options.sdf: Icarus's runtime "VPI error: Could not insert intermodpath!" is not gated, and a ~310k-entry INTERCONNECT annotation on a ~123k-cell netlist does not finish a 200-clock run *(curated)*
- **#10068**: klt gen: single-ended square and octagonal spiral_inductor PCell *(curated)*
- **#10071**: klt extract: SG13G2 inductor3 center-tap recognition and LVS *(curated)*
- **#10075**: extract/lvs: report abstract-cell extraction sub-stages and instance counts *(curated)*
- **#10076**: lvs: run layout-form gate-level LVS on batch with stream-bound signoff provenance *(curated)*
- **#10077**: extract: profile and reduce abstract-instance pin wiring cost for power-only cells *(curated)*
- **#10084**: extract: Netlist.dup() dominates abstract-cell extraction of a large flat block and grows faster than the design *(curated)*
- **#10090**: sim(batch): staged_model_inputs comparison cannot cover sky130's model closure (319 files > 64-entry worker capture); fail closed on incomplete digests and bind to the variant *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 1 |
| Important | 4 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 1 |
| In Progress (`loom:building`) | 11 |
| Held, no other bucket | 32 |
| PRs awaiting review | 7 |
| Approved PRs awaiting merge | 3 |
| Curated | 34 |
| Architect / Hermit proposals | 1 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

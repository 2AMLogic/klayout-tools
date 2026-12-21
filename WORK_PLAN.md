# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-21T15:30:06Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#10146**: build(deps): Bump astral-sh/setup-uv from 10.4.0 to 10.4.2 in the github-actions group across 1 directory *(held: champion critical-file hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1)

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1)
- **#10149**: GRT: zero-capacity GCells survive #10002 fix: shared reduced repro for sky130-npu#43 and sky130-riscv-soc#37

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #6269 (held)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push — open PR #8497 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#9785**: Speed up GF180 Metal1 enclosure checks on dense routed layouts
- **#10069**: klt gen: symmetric center-tapped spiral winding geometry
- **#10122**: klt erc: disclose when a checked tie's well carries taps of more than one class (tap_is_dedicated is trusted unchecked)
- **#10132**: PR CI cannot see coverage-floor breaches: the ratchet only runs in the merge queue, so PRs are ejected for it
- **#10134**: pex: measure-command stderr forwarding couples the measurement to klt's stderr consumer (stalled reader turns a pass into a timeout / hang)
- **#10135**: resistance-graph: the terminal cap counts every via landing, so nets the #9965 grouping would reduce stay graph_too_large
- **#10141**: MoM: reuse the bar classifier for parallel-bundle topology
- **#10148**: MoM: reuse the production potential-matrix fill in threshold sensitivity tests
- **#10150**: pex: measure-command stderr is retained in memory in full; RSS grows without bound with a chatty harness

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#10138**: feat: add symmetric centre-tapped spiral_inductor winding
- **#10139**: fix: count owned MOS contacts once at the graph terminal cap
- **#10152**: refactor(mom): carry classified bundle bars into both meshers

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#10130**: feat(erc): disclose when a dedicated tie's well carries taps of more than one class — closes #10122
- **#10137**: feat: scope the coverage floor check to selected modules — closes #10132
- **#10140**: fix: decouple PEX measurements from stderr backpressure — closes #10134
- **#10142**: build(deps): Bump the cargo-minor-patch group across 5 directories with 4 updates
- **#10143**: build(deps): Bump approx from 0.5.1 to 0.7.0 in /native/mom
- **#10144**: build(deps): Bump types-pyyaml from 6.0.12.20261122 to 6.0.12.20261206
- **#10145**: build(deps): Bump the npm-minor-patch group across 1 directory with 3 updates
- **#10146**: build(deps): Bump astral-sh/setup-uv from 10.4.0 to 10.4.2 in the github-actions group across 1 directory *(held: champion critical-file hold)*

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#4771**: Friction: klt sim --batch-set --dry-run submits real batch jobs; --wait-for-capacity is refused with --batch-set *(curated)* *(held)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(curated)* *(held)*
- **#6898**: place-and-route: no thread-count control, so OpenROAD's detailed route runs on one core whatever the host has and a large block cannot finish inside any executor cap *(curated)* *(held)*
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)* *(held)*
- **#9322**: place-and-route: the post_route_spef OpenSTA session never reads macros[].lib, so a hard macro is untimed in spef_sta and the SDF *(curated)* *(held)*
- **#9367**: ci: narrow PR Python test matrix to 3.10 + 3.12 (2-way sharded), keep full 3.10–3.14 on merge_group + schedule *(curated)* *(held)*
- **#9369**: ci: shard + narrow PR Python test matrix (PR 2 of #9367) *(curated)* *(held)*
- **#9372**: extract: parasitics_compute, not device recognition, is the ~28 min of the post_route_spef extraction on a macro + filler top *(curated)* *(held)*
- **#9785**: Speed up GF180 Metal1 enclosure checks on dense routed layouts *(curated)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9946**: klt place-and-route: no request field lets the PDN reach the die boundary, so a block that must abut copies of itself is left as supply islands *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)* *(held)*
- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218 *(curated)* *(held)*
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1) *(curated)*
- **#10069**: klt gen: symmetric center-tapped spiral winding geometry *(curated)*
- **#10122**: klt erc: disclose when a checked tie's well carries taps of more than one class (tap_is_dedicated is trusted unchecked) *(curated)*
- **#10132**: PR CI cannot see coverage-floor breaches: the ratchet only runs in the merge queue, so PRs are ejected for it *(curated)*
- **#10134**: pex: measure-command stderr forwarding couples the measurement to klt's stderr consumer (stalled reader turns a pass into a timeout / hang) *(curated)*
- **#10135**: resistance-graph: the terminal cap counts every via landing, so nets the #9965 grouping would reduce stay graph_too_large *(curated)*
- **#10149**: GRT: zero-capacity GCells survive #10002 fix: shared reduced repro for sky130-npu#43 and sky130-riscv-soc#37 *(curated)*
- **#10150**: pex: measure-command stderr is retained in memory in full; RSS grows without bound with a chatty harness *(curated)*
- **#10153**: pdk: a $PDK_ROOT naming the symlink-resolved spelling of a search root's own install is reported as a second, conflicting install *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#10147**: MoM full-wave layout: remove the unused straight-wire summaries for windings *(hermit)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 1 |
| Important | 3 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 2 |
| In Progress (`loom:building`) | 10 |
| Held, no other bucket | 29 |
| PRs awaiting review | 4 |
| Approved PRs awaiting merge | 8 |
| Curated | 27 |
| Architect / Hermit proposals | 2 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-30T14:18:05Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] *(held: champion critical-file hold)*
- **#11784**: feat(equiv): state an assumption on inputs and select three-valued comparison (#11739) *(held: champion merge-risk hold: stacked predecessor not landed)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4)
- **#11293**: gen: heterogeneous CMOS shared-diffusion row generator (Euler-trail S/D chaining, aligned poly gates, grid routing) *(held)*
- **#11302**: Integrate CMOS row generation and verify the SPICE corpus
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)
- **#12238**: lvs: with a SPICE reference, flatten_layout plus flatten_reference still drops black-box instances from both sides and reports match
- **#12245**: lvs: with a SPICE reference, flattening one side can still delete black-box instances and report match *(held)*

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped — open PR #11373 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4)
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line
- **#11302**: Integrate CMOS row generation and verify the SPICE corpus
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match
- **#11739**: klt equiv: no way to state an assumption on inputs, and X handling is not selectable
- **#11837**: place-and-route: macro_pg_pins contact check is 'unmeasured' for a macro whose LEF has FOREIGN
- **#12082**: lvs (asap7): no black-box compare for hard macros, layout.abstract_cells is refused on the FinFET deck
- **#12104**: lvs: pure pass-through ports cannot be confirmed by identity, so a permutation among them passes as match
- **#12117**: place-and-route: no way to declare a top-level port on a hard macro pin without routing a wire to the die edge
- **#12204**: place-and-route: timing repair cannot take clock uncertainty or multiple repair corners
- **#12238**: lvs: with a SPICE reference, flatten_layout plus flatten_reference still drops black-box instances from both sides and reports match
- **#12243**: sim batch: launch times out after 900 s with no cause shown; job-status and cancel then hang
- **#12244**: erc/signoff: a comment-only edit to a supply spec stales the citing evidence (spec hash covers `_comment`)
- **#12254**: functional-verification options.sdf: INTERCONNECT delays into a concatenated vector input are silently dropped or misplaced, reported as annotated: true (Icarus 13.0)
- **#12277**: pex: preserve the SG13G2 ground port across an extracted substrate tap
- **#12279**: klt sim: report reproducible build metadata for loaded OSDI models
- **#12282**: lvs: gate-level-verilog reference netlist cannot be read gzipped
- **#12288**: CI: a sharded test leg overran its 2700 s pytest deadline at 99% on a slow runner and ejected a PR from the merge queue
- **#12289**: sim batch: an empty AWS role credential cache file surfaces as a bare KeyError hash
- **#12294**: drc: --max-violations caps overall, so a dominant rule hides every other rule's locations

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#11720**: klt pex: escape the testbench name and message in the cause stderr lines *(held)*
- **#11843**: fix(place-and-route): measure macro supply-pin contact through a LEF FOREIGN *(held)*
- **#12152**: Expose top-level ports on placed hard macro pins *(held)*
- **#12241**: feat(gen): klt gen cmos_row — routed CMOS row from SPICE, verified on a two-PDK corpus
- **#12287**: feat(sim): report build metadata for loaded OSDI models
- **#12290**: fix(sdf): refuse mistimed delays into concatenated vector inputs
- **#12291**: feat(lvs): read gzipped gate-level references and pin-order files
- **#12292**: ci: give sharded pytest runs 60 minutes so a slow runner does not eject a PR (#12288)
- **#12293**: sim batch: name an empty AWS role credential cache file instead of a bare key
- **#12295**: drc: add --max-violations-per-rule so one rule cannot hide every other rule's locations

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides), and PRs marked `*(draft: not queued)*` are drafts the Champion queue skips.

- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] — closes #11114 *(held: champion critical-file hold)*
- **#11784**: feat(equiv): state an assumption on inputs and select three-valued comparison (#11739) — closes #11739 *(held: champion merge-risk hold: stacked predecessor not landed)*
- **#12246**: fix(lvs): keep black boxes when both sides of a SPICE compare are flattened — closes #12238

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)* *(held)*
- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4) *(curated)*
- **#10377**: sky130 blocks draw rpm coincident with poly_rs (rpm.3: 648 violations across three committed layouts) *(curated)* *(held)*
- **#10783**: Benchmark agents with and without klt on the same layout tasks *(curated)* *(held)*
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line *(curated)*
- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped *(curated)*
- **#11250**: synthesize: no stable output for the elaborated (pre-mapping) design, for structural checks *(curated)* *(held)*
- **#11302**: Integrate CMOS row generation and verify the SPICE corpus *(curated)*
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration) *(curated)*
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match *(curated)*
- **#11739**: klt equiv: no way to state an assumption on inputs, and X handling is not selectable *(curated)*
- **#11765**: drc: negative_control cannot override deck_vars/top, so a control with a different top cell name fails to run *(curated)* *(held)*
- **#11837**: place-and-route: macro_pg_pins contact check is 'unmeasured' for a macro whose LEF has FOREIGN *(curated)*
- **#11877**: synthesize: preplacement_repair fails with STA-0171 on instances with #(...) parameter overrides *(curated)*
- **#11973**: klt sim: --adopt-legacy-fingerprint cannot adopt a blocking-run shard map of a request with options.ngspice_init, so its outstanding shards cannot be resumed *(curated)*
- **#12063**: synthesize: sky130_fd_sc_hd delay buffers are still mappable by default *(curated)*
- **#12073**: mom: rerun the two-port spiral FEM at the same driven terminal as klt mom *(curated)* *(held)*
- **#12082**: lvs (asap7): no black-box compare for hard macros, layout.abstract_cells is refused on the FinFET deck *(curated)*
- **#12104**: lvs: pure pass-through ports cannot be confirmed by identity, so a permutation among them passes as match *(curated)*
- **#12107**: klt sim batch: ihp-sg13cmos5l has no job ceiling above the 3600 s sim one (needs a fleet profile or image change) *(curated)* *(held)*
- **#12117**: place-and-route: no way to declare a top-level port on a hard macro pin without routing a wire to the die edge *(curated)*
- **#12204**: place-and-route: timing repair cannot take clock uncertainty or multiple repair corners *(curated)*
- **#12238**: lvs: with a SPICE reference, flatten_layout plus flatten_reference still drops black-box instances from both sides and reports match *(curated)*
- **#12243**: sim batch: launch times out after 900 s with no cause shown; job-status and cancel then hang *(curated)*
- **#12244**: erc/signoff: a comment-only edit to a supply spec stales the citing evidence (spec hash covers `_comment`) *(curated)*
- **#12245**: lvs: with a SPICE reference, flattening one side can still delete black-box instances and report match *(curated)* *(held)*
- **#12254**: functional-verification options.sdf: INTERCONNECT delays into a concatenated vector input are silently dropped or misplaced, reported as annotated: true (Icarus 13.0) *(curated)*
- **#12277**: pex: preserve the SG13G2 ground port across an extracted substrate tap *(curated)*
- **#12279**: klt sim: report reproducible build metadata for loaded OSDI models *(curated)*
- **#12282**: lvs: gate-level-verilog reference netlist cannot be read gzipped *(curated)*
- **#12288**: CI: a sharded test leg overran its 2700 s pytest deadline at 99% on a slow runner and ejected a PR from the merge queue *(curated)*
- **#12289**: sim batch: an empty AWS role credential cache file surfaces as a bare KeyError hash *(curated)*
- **#12294**: drc: --max-violations caps overall, so a dominant rule hides every other rule's locations *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#11740**: Retire the test-only SDF scope guard wrappers *(hermit)* *(held)*
- **#12215**: Remove the unused yield limits reader and correct stale references to it *(hermit)* *(held)*
- **#12273**: Share the pinned wheel installer between the GF180 live check and SRAM SPEF benchmark *(hermit)*
- **#12283**: Share batch request path joining across DRC, extraction and LVS *(hermit)*
- **#12286**: Remove the test-only excluded_models index that duplicates the live netlist scan *(hermit)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 2 |
| Very important | 0 |
| Important | 7 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 20 |
| Held, no other bucket | 15 |
| PRs awaiting review | 10 |
| Approved PRs awaiting merge | 3 |
| Curated | 37 |
| Architect / Hermit proposals | 6 |
| Active epics | 3 |
<!-- guide:plan-body:end -->

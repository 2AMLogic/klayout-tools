# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-01T00:59:10Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs carrying `loom:blocked` or `loom:operator`. A hold is not always only a pending human merge decision: #7859 also waits on release-order prerequisites that no decision can satisfy.

- **#6962**: chore(release): bump version to 0.10.0 — v0.10.0 bridge release for #6897 that #7859 waits on
- **#7859**: feat: cadence-gated automatic patch releases via the fleet publisher — waits for bridge PR #6962 to merge, the `v0.10.0` tag to exist and all release bump PRs to close. [Champion’s release-order decision](https://github.com/2AMLogic/klayout-tools/pull/7859#issuecomment-7153141884)
- **#7908**: fix: point kept batch decks at the submitted netlist and note a missing engine log
- **#7943**: Search for replayable per-net layer assignments in gen-compose
- **#8057**: chore: resync installed Loom surfaces
- **#8172**: chore(loom): resync installed Loom to v0.20.59

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI

## Important

`loom:important`; taken before unlabelled work.

- **#5322**: lvs: no working GDS-to-verdict route for hierarchical compare of a large regular array (stub flattened, abstract-cell pin labels promoted) *(held)*
- **#8179**: Synthesis quality: measure klt against the authors' Tiny Tapeout results, by area, on a real corpus, before any upstream offer *(held)*
- **#8293**: klt place-and-route: place stage fails with PPL-0106/PPL-0107 when floorplan.def_path carries pre-placed signal pins

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes — open PR #6122 (held)
- **#5730**: klt signoff --check reports 'drifted' for a provenance schema change, indistinguishable from real evidence drift — open PR #5987 (held)
- **#5829**: signoff attest envelopes: provenance.input shape changed incompatibly under an unchanged schema_version; no migration path or version-tolerant --check — open PR #6159 (held)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #6269 (held)
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms — open PR #6405 (held)
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' — open PR #6733 (held)
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it — open PR #6739 (held)
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI — open PR #6962 (held)
- **#8311**: klt place-and-route batch backend: floorplan.def_path is not a declared input, so a DEF outside the request tree is silently not uploaded — open PR #8313 (approved)

## In Progress

Issues currently being built (`loom:building`).

- **#1962**: gen-compose: no help assigning layers/tracks across many mutually-crossing nets in one composition
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main
- **#7879**: CI: the live canary manifest gate reds every in-flight PR whose branch predates a manifest sync (third recurrence)
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path
- **#7969**: GF180 Pplus enclosure flags PCOMP edges that foundry PP.5dii and PP.5b pass
- **#8056**: Promote _paths shared helpers to public and retire all 61 import-boundary grants
- **#8096**: Promote sim_batch shared helpers to public and retire all 19 import-boundary grants
- **#8101**: Publish klayout_tools.gen layer and param helpers and retire 12 import-boundary grants
- **#8131**: Decouple saved simulation report merging from runner and backend imports
- **#8143**: Promote netlist_normalize and lvs shared helpers to public and retire all 7 import-boundary grants
- **#8159**: Move Xyce log parsing out of the simulation runner
- **#8181**: [Epic #520] TT benchmark: compare klt's default mapping to the authors' own submitted cell count and area
- **#8182**: [Epic #520] TT benchmark: worst slack beside area, only where it does not change the mapping
- **#8183**: [Epic #520] TT benchmark: a seeded sample of at least 40 sky130A designs from two shuttles, with exclusions kept
- **#8184**: [Epic #520] TT benchmark: sweep a recorded set of ABC mapping recipes per design and report the per-design winner by area
- **#8195**: equiv: guard the register-transition miter against a vacuous zero-assertion proof
- **#8204**: Give the sequential checker a bounded transition-proof attempt after a stage-1 timeout
- **#8208**: LibreLane step unit tests as layout inputs: klt drc/diff/lvs verdicts vs LibreLane's expected outcomes
- **#8210**: Run librelane-ci-designs' shipped layouts through klt checks; record tiering and RTL-only designs
- **#8211**: LibreLane step unit tests as contract tests for the synthesize and place-and-route wrappers
- **#8226**: klt drc --check --rerun does not replay --max-violations, so a capped report always reruns as drifted (both engines)
- **#8241**: route: nets of three or more pins, and endpoints by position, are not routable (slice 1 is two-pin and label-only)
- **#8251**: sim: deck-list pool_diagnostic is skipped when a complete deck report is recovered from a failed batch job
- **#8272**: equiv transition map: union-find node keys share a namespace with stable net keys
- **#8283**: Extract ngspice sweep leaf out of size.py and retire its complexity and type debt
- **#8287**: file-size ratchet: a tightened-but-slack ledger entry should pass, so shrinking PRs stop bouncing out of the merge queue
- **#8289**: klt place-and-route --from-def accepts a malformed DEF that Magic rejects (librelane-step-unit-tests magic.drc/005-bad-def)
- **#8291**: klt lvs gate-level-verilog: a zero-port instantiated cell (test_cell test_instance();) is refused for want of a pin order (librelane-step-unit-tests netgen.lvs/002, 003)
- **#8293**: klt place-and-route: place stage fails with PPL-0106/PPL-0107 when floorplan.def_path carries pre-placed signal pins
- **#8297**: LVS power-pin derivation: a declared zero-pin master empties the every-instantiated-master universe
- **#8306**: klt lvs: a Magic-extracted layout netlist in simulation (subcircuit-call) form is refused, where Netgen compares it (librelane-step-unit-tests netgen.lvs/001-success-top-level-pins)
- **#8307**: klt drc (curated sky130 deck) does not finish on a 105k-placement macro in 51 min; the PDK-native deck takes 5
- **#8312**: curated sky130 DRC: two li1 rules (li1.space.1, li1.enclosing.licon1.1) take 55% of a 53k-placement run
- **#8317**: klt sim: under save_mode netlist the .meas coverage and the waveform export are one saved set, so a many-.meas deck loses its waveforms over waveform_max_bytes
- **#8319**: lvs power_connectivity: check declared well/body pins on abstracted standard cells (today they stay in unchecked_expected_pins)
- **#8324**: klt sta: worst_setup_path self-flags "inconsistent" on rounding alone (aggregate WNS printed to 3dp, worst-path slack to 5dp)
- **#8332**: klt's own SDF exports (klt sta sdf, place-and-route post_route_sdf) are refused by klt functional-verification on a ps-Liberty PDK with ns Verilog models (public ASAP7): no producer-side time unit, and OpenSTA write_sdf has none
- **#8334**: gf180mcu curated deck has no native-Vt NMOS class (nfet_06v0_nvt): NAT (5/0) ignored by extraction, model rejected by the LVS reference reader
- **#8335**: lvs/extract: a Kelvin (four-terminal) resistor cannot be verified as four terminals — the deck's head-wide contact layer joins force and sense on one end
- **#8336**: lef-abstract: two socket pins sharing a name (a net tied at two edges) write a duplicate LEF PIN block instead of one PIN with two PORTs; 0.9.3.dev exits 0 on the invalid abstract
- **#8337**: gf180mcu curated extraction: mos_flavours NMOS ignores substrate_isolation, so an isolated 6V NMOS body collapses onto substrate_net
- **#8338**: klt drc (klayout engine): an explicit decks=all,-<tag> selection always reports coverage_unknown, even on a clean run
- **#8340**: klt sim: ngspice-47 XSPICE d_genlut loses a gate's response to the second of two input transitions within the gate's delay when an analog partition shares the solver; the unit grades pass with a silently wrong result
- **#8341**: signoff: a citations_graded entry with input_verified=false / sim_closure stale still grades met, and --format text renders neither
- **#8347**: klt signoff --attest: provenance carries no klt_git_commit / klt_reinstall_spec, so an attestation cannot be bound to the pinned commit the way every report envelope can
- **#8348**: batch: default worker pool is sized from CPU count alone, so a memory-heavy deck is OOM-killed on the fleet with no pre-submit warning
- **#8351**: gf180mcu curated LVS: reference converter rejects the PDK's ppolyf_u_*_6p0 (6.0 V-area poly resistor) subcircuit names
- **#8354**: gf180mcu curated deck: no rm4 (Metal4 46/0 + 110/14) resistor class on the 5LM/6LM stacks
- **#8359**: klt sim: a batch job accepted into the queue but not yet provisioned can be neither cancelled (--cancel: batch_cancel_nothing_to_cancel) nor re-attached when sharded
- **#8360**: Friction: klt drc has no remote/batch backend, so a multi-layout DRC sweep can only run on the submitting host
- **#8370**: socket-check: no way to declare that a pin is published under a name other than its layout label (contract-name vs internal-label sockets always report missing)
- **#8371**: klt lvs --engine klayout-runset cannot compare a top-metal resistor on the 5LM stack

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`). Rows marked *(held)* also carry `loom:blocked` or `loom:operator` and are not dispatchable until a human releases the hold.

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#5987**: test(signoff): preserve drift reporting for legacy item-1 attestations *(held)*
- **#6159**: feat(signoff): name a cross-release provenance.input shape mismatch in --attest --check *(held)*
- **#6405**: fix(sim): drop hand-listed forms from the noise exclusivity refusal *(held)*
- **#6473**: docs: record asap7 residual M5.W.3 as route-dependent router metal *(held)*
- **#6733**: fix: pluralize the signoff dependency count correctly *(held)*
- **#6739**: test: accept changelog.d fragments in the lvs CATEGORY_* changelog guard *(held)*
- **#8099**: refactor: make sim_batch helpers public, retire 19 boundary grants
- **#8308**: test: run librelane-ci-designs' shipped layouts through klt and record their tiers
- **#8346**: feat(gf180mcu): recognise the native-Vt NMOS nfet_06v0_nvt
- **#8349**: feat(sim): warn on gate-level XSPICE decks that share the solver with analog elements
- **#8350**: fix(drc): gate coverage assertions on a measured narrowed GF180 selection
- **#8362**: feat(extract): recognise gf180mcu Metal4 resistors as rm4
- **#8372**: fix(drc): replay a truncated report's --max-violations cap on --check --rerun
- **#8374**: docs(lvs): note the gf180mcu 5LM top-metal resistor runset limitation

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`). Rows marked *(held)* carry `loom:blocked` or `loom:operator`. Champion evaluates the other approved PRs for merge.

- **#6962**: chore(release): bump version to 0.10.0 *(held)* — v0.10.0 bridge release for #6897
- **#7859**: feat: cadence-gated automatic patch releases via the fleet publisher — closes #5005 *(held)* — release order: wait for bridge PR #6962 to merge, the v0.10.0 tag and closure of the release bump PR
- **#7908**: fix: point kept batch decks at the submitted netlist and note a missing engine log — closes #7905 *(held)*
- **#7943**: Search for replayable per-net layer assignments in gen-compose — closes #1962 *(held)*
- **#7982**: fix: check gf180mcu Pplus enclosure per PCOMP edge portion — closes #7969
- **#8057**: chore: resync installed Loom surfaces *(held)*
- **#8061**: refactor: make _paths helpers public, retire 61 boundary grants — closes #8056
- **#8105**: refactor(gen): publicize the layer and param helpers and retire 12 import-boundary grants — closes #8101
- **#8132**: Decouple saved simulation report merging from runner imports — closes #8131
- **#8152**: refactor: publicize seven netlist/lvs helpers, retire 7 boundary grants — closes #8143
- **#8161**: refactor(sim): move the Xyce log reader into sim_xyce_log — closes #8159
- **#8172**: chore(loom): resync installed Loom to v0.20.59 *(held)*
- **#8245**: feat: route N-pin nets and position pins in klt route — closes #8241
- **#8261**: feat: join the authors' submitted synthesis figures to the tt06 klt baseline — closes #8181
- **#8263**: feat(benchmark): draw a seeded 40-design sky130A sample and publish its baseline — closes #8183
- **#8266**: feat(benchmark): sweep recorded ABC recipes and report the per-design winner by area — closes #8184
- **#8275**: feat: publish worst setup slack beside area in the Tiny Tapeout benchmark — closes #8182
- **#8276**: build(deps-dev): bump jsdom from 31.0.0 to 31.0.1 in /site in the npm-minor-patch group across 1 directory
- **#8294**: test: check klt drc/diff/lvs verdicts against LibreLane step unit test handlers — closes #8208
- **#8296**: fix: refuse a DEF with a stray statement terminator before the GDS merge — closes #8289
- **#8298**: fix: accept connectionless instances of undeclared cells in lvs — closes #8291
- **#8299**: fix: accept inexact covering ceilings in the file-size ratchet — closes #8287
- **#8302**: fix: skip zero-pin masters in the LVS gate-level power-pin derivation — closes #8297
- **#8303**: refactor: extract the ngspice sizing sweep and simplify corner evaluation — closes #8283
- **#8304**: test: LibreLane step unit tests as wrapper contract tests (#8211) — closes #8211
- **#8309**: fix(pnr): skip place_pins when the floorplan DEF already places every port — closes #8293
- **#8310**: fix(sim): keep pool_diagnostic on recovered deck reports and reattached split merges — closes #8251
- **#8313**: fix(place-and-route): declare floorplan.def_path as a batch input — closes #8311
- **#8314**: feat(drc): log slow curated rules to stderr, document large layouts — closes #8307
- **#8320**: feat(lvs): opt-in layout.form subckt-call (#8306)
- **#8321**: docs(drc): dense li1 cost measurements and rejected hierarchical build (#8312) — closes #8312
- **#8326**: feat(lvs): check abstracted standard cells' n-well body pins (VPB/VNW) — closes #8319
- **#8328**: feat(sim): add options.waveform_vectors to export a waveform subset — closes #8317
- **#8329**: fix(sta): compare worst-path slack to aggregate WNS at its 6-sig-digit precision — closes #8324
- **#8331**: fix(equiv): refuse to prove an empty transition comparison circuit — closes #8195
- **#8333**: fix(equiv): tag register-map union-find nodes apart from net-name keys — closes #8272
- **#8339**: fix: run the transition proof after a sequential stage-1 timeout — closes #8204
- **#8343**: fix(extract): bind flavoured NMOS bodies to their isolation island — closes #8337
- **#8344**: fix(signoff): list input-changed list members in --format text — closes #8341
- **#8345**: docs: add a Kelvin-tap force/sense verification recipe to klt components — closes #8335
- **#8353**: feat: explicit, exact SDF output time unit for klt sta and place-and-route — closes #8332
- **#8356**: feat(signoff): write klt_git_commit/klt_reinstall_spec into --attest provenance — closes #8347
- **#8358**: fix: merge same-named socket pins into one LEF PIN with a PORT per entry — closes #8336
- **#8361**: feat(gf180mcu): extract Dualgate poly resistors as ppolyf_u_<n>k_6p0 and bind the _6p0 names — closes #8351
- **#8365**: feat(drc): run one layout's DRC on the batch runner with --backend batch — closes #8360
- **#8367**: fix(sim): forward max_workers to staged batch jobs; add memory-aware pool cap — closes #8348

## Proposed

Issues carrying `loom:curated`.

- **#1962**: gen-compose: no help assigning layers/tracks across many mutually-crossing nets in one composition *(curated)*
- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)* *(held)*
- **#4075**: test flake: Install the klayout binary fails on ASAP7 DRC deck fixtures (PR #4074, recurrence of #4059) *(curated)* *(held)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#4771**: Friction: klt sim --batch-set --dry-run submits real batch jobs; --wait-for-capacity is refused with --batch-set *(curated)* *(held)*
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main *(curated)*
- **#5160**: Extract compare-setup and klayout-engine branch from run_lvs (stage 4/6, after #4126) *(curated)* *(held)*
- **#5313**: place-and-route: macro-edge congestion control (keep-out independent of the PDN halo, per-channel overflow report) *(curated)* *(held)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5730**: klt signoff --check reports 'drifted' for a provenance schema change, indistinguishable from real evidence drift *(curated)*
- **#5829**: signoff attest envelopes: provenance.input shape changed incompatibly under an unchanged schema_version; no migration path or version-tolerant --check *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms *(curated)*
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' *(curated)*
- **#6543**: gen-compose: a no-waypoint 2-pin leg between blocks[].cell ports reports routed but draws its via-drop pads at un-translated cell coordinates *(curated)* *(held)*
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it *(curated)*
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(curated)*
- **#6898**: place-and-route: no thread-count control, so OpenROAD's detailed route runs on one core whatever the host has and a large block cannot finish inside any executor cap *(curated)* *(held)*
- **#6902**: signoff: a matching sky130 klayout-runset LVS report can never grade item 4 or 11 met (zero-instance declared classes, case-different census, sky130.lvs not pinned) *(curated)* *(held)*
- **#6914**: klt lvs klayout-runset (ihp-sg13g2): measure a terminal-order normalisation for mirrored inductor2 and route the item 4/11 grading question (split from #6903 part D) *(curated)* *(held)*
- **#7831**: Preserve SDF preflight instance checks when a gate-level assignment writes a part-select *(curated)* *(held)*
- **#7879**: CI: the live canary manifest gate reds every in-flight PR whose branch predates a manifest sync (third recurrence) *(curated)*
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check *(curated)*
- **#7898**: WORK_PLAN: installed Guide (v0.19.1302) lists issues that already have an open PR as Ready, and will overwrite hand-corrected plans *(curated)* *(held)*
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path *(curated)*
- **#7969**: GF180 Pplus enclosure flags PCOMP edges that foundry PP.5dii and PP.5b pass *(curated)*
- **#8181**: [Epic #520] TT benchmark: compare klt's default mapping to the authors' own submitted cell count and area *(curated)*
- **#8182**: [Epic #520] TT benchmark: worst slack beside area, only where it does not change the mapping *(curated)*
- **#8183**: [Epic #520] TT benchmark: a seeded sample of at least 40 sky130A designs from two shuttles, with exclusions kept *(curated)*
- **#8184**: [Epic #520] TT benchmark: sweep a recorded set of ABC mapping recipes per design and report the per-design winner by area *(curated)*
- **#8195**: equiv: guard the register-transition miter against a vacuous zero-assertion proof *(curated)*
- **#8204**: Give the sequential checker a bounded transition-proof attempt after a stage-1 timeout *(curated)*
- **#8208**: LibreLane step unit tests as layout inputs: klt drc/diff/lvs verdicts vs LibreLane's expected outcomes *(curated)*
- **#8210**: Run librelane-ci-designs' shipped layouts through klt checks; record tiering and RTL-only designs *(curated)*
- **#8211**: LibreLane step unit tests as contract tests for the synthesize and place-and-route wrappers *(curated)*
- **#8226**: klt drc --check --rerun does not replay --max-violations, so a capped report always reruns as drifted (both engines) *(curated)*
- **#8241**: route: nets of three or more pins, and endpoints by position, are not routable (slice 1 is two-pin and label-only) *(curated)*
- **#8251**: sim: deck-list pool_diagnostic is skipped when a complete deck report is recovered from a failed batch job *(curated)*
- **#8272**: equiv transition map: union-find node keys share a namespace with stable net keys *(curated)*
- **#8287**: file-size ratchet: a tightened-but-slack ledger entry should pass, so shrinking PRs stop bouncing out of the merge queue *(curated)*
- **#8289**: klt place-and-route --from-def accepts a malformed DEF that Magic rejects (librelane-step-unit-tests magic.drc/005-bad-def) *(curated)*
- **#8291**: klt lvs gate-level-verilog: a zero-port instantiated cell (test_cell test_instance();) is refused for want of a pin order (librelane-step-unit-tests netgen.lvs/002, 003) *(curated)*
- **#8293**: klt place-and-route: place stage fails with PPL-0106/PPL-0107 when floorplan.def_path carries pre-placed signal pins *(curated)*
- **#8297**: LVS power-pin derivation: a declared zero-pin master empties the every-instantiated-master universe *(curated)*
- **#8306**: klt lvs: a Magic-extracted layout netlist in simulation (subcircuit-call) form is refused, where Netgen compares it (librelane-step-unit-tests netgen.lvs/001-success-top-level-pins) *(curated)*
- **#8307**: klt drc (curated sky130 deck) does not finish on a 105k-placement macro in 51 min; the PDK-native deck takes 5 *(curated)*
- **#8311**: klt place-and-route batch backend: floorplan.def_path is not a declared input, so a DEF outside the request tree is silently not uploaded *(curated)*
- **#8312**: curated sky130 DRC: two li1 rules (li1.space.1, li1.enclosing.licon1.1) take 55% of a 53k-placement run *(curated)*
- **#8317**: klt sim: under save_mode netlist the .meas coverage and the waveform export are one saved set, so a many-.meas deck loses its waveforms over waveform_max_bytes *(curated)*
- **#8319**: lvs power_connectivity: check declared well/body pins on abstracted standard cells (today they stay in unchecked_expected_pins) *(curated)*
- **#8324**: klt sta: worst_setup_path self-flags "inconsistent" on rounding alone (aggregate WNS printed to 3dp, worst-path slack to 5dp) *(curated)*
- **#8330**: gen-compose: release notes contradict themselves on off-stack pins with no via path *(curated)* *(held)*
- **#8332**: klt's own SDF exports (klt sta sdf, place-and-route post_route_sdf) are refused by klt functional-verification on a ps-Liberty PDK with ns Verilog models (public ASAP7): no producer-side time unit, and OpenSTA write_sdf has none *(curated)*
- **#8334**: gf180mcu curated deck has no native-Vt NMOS class (nfet_06v0_nvt): NAT (5/0) ignored by extraction, model rejected by the LVS reference reader *(curated)*
- **#8335**: lvs/extract: a Kelvin (four-terminal) resistor cannot be verified as four terminals — the deck's head-wide contact layer joins force and sense on one end *(curated)*
- **#8336**: lef-abstract: two socket pins sharing a name (a net tied at two edges) write a duplicate LEF PIN block instead of one PIN with two PORTs; 0.9.3.dev exits 0 on the invalid abstract *(curated)*
- **#8337**: gf180mcu curated extraction: mos_flavours NMOS ignores substrate_isolation, so an isolated 6V NMOS body collapses onto substrate_net *(curated)*
- **#8338**: klt drc (klayout engine): an explicit decks=all,-<tag> selection always reports coverage_unknown, even on a clean run *(curated)*
- **#8340**: klt sim: ngspice-47 XSPICE d_genlut loses a gate's response to the second of two input transitions within the gate's delay when an analog partition shares the solver; the unit grades pass with a silently wrong result *(curated)*
- **#8341**: signoff: a citations_graded entry with input_verified=false / sim_closure stale still grades met, and --format text renders neither *(curated)*
- **#8347**: klt signoff --attest: provenance carries no klt_git_commit / klt_reinstall_spec, so an attestation cannot be bound to the pinned commit the way every report envelope can *(curated)*
- **#8348**: batch: default worker pool is sized from CPU count alone, so a memory-heavy deck is OOM-killed on the fleet with no pre-submit warning *(curated)*
- **#8351**: gf180mcu curated LVS: reference converter rejects the PDK's ppolyf_u_*_6p0 (6.0 V-area poly resistor) subcircuit names *(curated)*
- **#8352**: lvs: layout.form subckt-call temp netlist can leak when a check between conversion and read raises *(curated)* *(held)*
- **#8354**: gf180mcu curated deck: no rm4 (Metal4 46/0 + 110/14) resistor class on the 5LM/6LM stacks *(curated)*
- **#8357**: batch: pre-submit memory assessment and memory-kill classification for engine_killed (split from #8348) *(curated)* *(held)*
- **#8359**: klt sim: a batch job accepted into the queue but not yet provisioned can be neither cancelled (--cancel: batch_cancel_nothing_to_cancel) nor re-attached when sharded *(curated)*
- **#8360**: Friction: klt drc has no remote/batch backend, so a multi-layout DRC sweep can only run on the submitting host *(curated)*
- **#8370**: socket-check: no way to declare that a pin is published under a name other than its layout label (contract-name vs internal-label sockets always report missing) *(curated)*
- **#8371**: klt lvs --engine klayout-runset cannot compare a top-metal resistor on the 5LM stack *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#7810**: Extract duplicated Rust Liberty parser shared by native/statime and native/techmap *(hermit)* *(held)*
- **#8018**: Remove the superseded layer-only landing-pad predictor from gen-compose *(hermit)* *(held)*
- **#8159**: Move Xyce log parsing out of the simulation runner *(hermit)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 6 |
| Very important | 1 |
| Important | 3 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 53 |
| Held, no other bucket | 46 |
| PRs awaiting review | 15 |
| Approved PRs awaiting merge | 46 |
| Curated | 70 |
| Architect / Hermit proposals | 4 |
| Active epics | 1 |
<!-- guide:plan-body:end -->

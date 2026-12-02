# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-02T12:12:06Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#6962**: chore(release): bump version to 0.10.0 *(held: Queued #7925 adds changelog.d/7918-lvs-runset-xschem-top.md. With nine predecessors the release check fails on six missing notes. Refresh on the actual queue b…)*
- **#7859**: feat: cadence-gated automatic patch releases via the fleet publisher *(held: Champion merge-risk hold. After #6962 merges, the existing tag job creates v0.10.0, and no release-bump PR is open, return to the operator for release.)*
- **#7908**: fix: point kept batch decks at the submitted netlist and note a missing engine log *(held: champion merge-risk hold)*
- **#7943**: Search for replayable per-net layer assignments in gen-compose *(held: champion merge-risk hold: human evidence gate)*
- **#8537**: chore: retire the interactive cloud-host command and document manual EC2 operation *(held: champion merge-risk hold)*
- **#8599**: chore(loom): resync installed Loom to v0.20.70 *(held: champion merge-risk hold)*
- **#8652**: chore(loom): resync installed Loom to v0.20.69 *(held: champion merge-risk hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI

## Important

`loom:important`; taken before unlabelled work.

- **#5160**: Extract compare-setup and klayout-engine branch from run_lvs (stage 4/6, after #4126) *(held)*
- **#5322**: lvs: no working GDS-to-verdict route for hierarchical compare of a large regular array (stub flattened, abstract-cell pin labels promoted) *(held)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#8179**: Synthesis quality: measure klt against the authors' Tiny Tapeout results, by area, on a real corpus, before any upstream offer *(held)*
- **#8184**: [Epic #520] TT benchmark: sweep a recorded set of ABC mapping recipes per design and report the per-design winner by area
- **#8306**: klt lvs: a Magic-extracted layout netlist in simulation (subcircuit-call) form is refused, where Netgen compares it (librelane-step-unit-tests netgen.lvs/001-success-top-level-pins)
- **#8355**: gf180mcu: correctly extract high-sheet-resistance poly resistors at DNWELL boundaries and inside DNWELL
- **#8440**: klt sim --resume (sharded batch): the rewritten shard map keeps the prior map's entries beyond hosts, duplicating units the new shards cover
- **#8605**: gen: no folded (serpentine) poly resistor generator for long high-value resistors
- **#8614**: layout-plan execute: voltage_flavor is not derived for sky130 *_g5v0d10v5 devices (no hvi marker drawn, no warning), so a 5 V netlist yields a 1.8 V layout that a default klt lvs still calls match
- **#8616**: gen-compose via-drop pad at cap_array C<i>_BOT protrudes past the met3 bottom plate: the PDK sky130A.lydrc reports m3.3ab where klt drc --deck sky130 is clean (no wide-metal spacing rule)

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#1962**: gen-compose: no help assigning layers/tracks across many mutually-crossing nets in one composition — open PR #7943 (held)
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes — open PR #6122 (held)
- **#5730**: klt signoff --check reports 'drifted' for a provenance schema change, indistinguishable from real evidence drift — open PR #5987 (held)
- **#5829**: signoff attest envelopes: provenance.input shape changed incompatibly under an unchanged schema_version; no migration path or version-tolerant --check — open PR #6159 (held)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #6269 (held)
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms — open PR #6405 (held)
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' — open PR #6733 (held)
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it — open PR #6739 (held)
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI — open PR #6962 (held)
- **#7879**: CI: the live canary manifest gate reds every in-flight PR whose branch predates a manifest sync (third recurrence) — open PR #7880 (held)
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check — open PR #7884 (held)
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path — open PR #7908 (held)
- **#8184**: [Epic #520] TT benchmark: sweep a recorded set of ABC mapping recipes per design and report the per-design winner by area — open PR #8266 (in review)
- **#8327**: Tidy drc_implant_extension rounding, dead far branch, and the drc.py comment the size ratchet cost — open PR #8401 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main
- **#8056**: Promote _paths shared helpers to public and retire all 61 import-boundary grants
- **#8101**: Publish klayout_tools.gen layer and param helpers and retire 12 import-boundary grants
- **#8306**: klt lvs: a Magic-extracted layout netlist in simulation (subcircuit-call) form is refused, where Netgen compares it (librelane-step-unit-tests netgen.lvs/001-success-top-level-pins)
- **#8325**: lvs power_connectivity: check abstracted standard cells' substrate body pins (VPW/VNB), follow-up to #8319
- **#8352**: lvs: layout.form subckt-call temp netlist can leak when a check between conversion and read raises
- **#8355**: gf180mcu: correctly extract high-sheet-resistance poly resistors at DNWELL boundaries and inside DNWELL
- **#8363**: Generate gf180mcu rm4 resistors with res_array metal_level=4 on 5LM
- **#8379**: klt sim --batch-set --resume: a member whose sharded run completed is re-run from scratch (shard map deleted on completion, no completion record for resume)
- **#8418**: Retire 273 gen_pcells type-baseline entries and B009/type-ignore workarounds via a shared PCell typing mixin
- **#8427**: lvs: klayout-runset engine has no abstract_cells / black-box support for foundry IO pad cells
- **#8440**: klt sim --resume (sharded batch): the rewritten shard map keeps the prior map's entries beyond hosts, duplicating units the new shards cover
- **#8481**: klt signoff --attest: accept a result already produced earlier in the same CI job (split from #8480)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push
- **#8532**: Deduplicate conductor/via loops and split LayoutToNetlist graph out of components.py
- **#8534**: Retire remaining /repo:remote (repo-remote.sh) references; replace with runbook steps
- **#8552**: klt sim: options.fail_on_diagnostic accepts waveform_too_large / waveform_vectors_missing but is inert on them (corner still grades pass)
- **#8577**: Split gate-level Verilog parser out of verilog_netlist.py and clear its size, complexity, and type baselines
- **#8578**: Gallery: 39 of 83 canary blocks show no layout (no GDS, no overview render)
- **#8580**: klt verify action: publish the rendered layout and its commit/DRC state to a rolling release
- **#8584**: Split socket_check.py into descriptor and power-port modules, retire size/complexity/type baselines
- **#8585**: set-manifest.json keeps a stale scalar job_id for a two-shard member frozen between append_job and its scalar update
- **#8586**: ingest-canary: reports/LATEST fall-through picks a sibling block's run when the first pointer names a GDS-less run
- **#8591**: Split arith_gen.py into prefix-graph and Verilog-emitter modules, retire size/complexity/type baselines
- **#8605**: gen: no folded (serpentine) poly resistor generator for long high-value resistors
- **#8606**: Document placement, routing and well ties for mixed-device blocks with two PMOS body nets
- **#8609**: gen diff_pair: support flanking dummy columns (dummy / dummy_ports)
- **#8610**: gen diff_pair: strap_splits rejects moderate unit widths (w_um < 2.35 um on sky130)
- **#8613**: layout-plan execute: rows[].spacing_um defaults to 0.0 um, so a row's groups touch (own drc_hints say 0.40 um) and the router fails on those gaps; the vertical rows[].margin_um has derived its default since #1170
- **#8614**: layout-plan execute: voltage_flavor is not derived for sky130 *_g5v0d10v5 devices (no hvi marker drawn, no warning), so a 5 V netlist yields a 1.8 V layout that a default klt lvs still calls match
- **#8616**: gen-compose via-drop pad at cap_array C<i>_BOT protrudes past the met3 bottom plate: the PDK sky130A.lydrc reports m3.3ab where klt drc --deck sky130 is clean (no wide-metal spacing rule)
- **#8617**: Write layout-plan GDS labels using the declared subcircuit ports and report label presence accurately
- **#8618**: Reuse netlist declarations across AC and DC alter checks in simulation steps and passes
- **#8620**: gen --pdk-pcell: a PDK's own PCell library is unreachable when it imports gdsfactory (sky130A)
- **#8621**: array-check: assert one pitch and orientation across a row of different unit cells
- **#8622**: gen mos_array: an unknown voltage_flavor name is reported as 'no marker layer for the PDK family' and draws no marker
- **#8625**: layout-plan execute: mixed sky130 block leaves VDD33 unrouted once the MIM cap is drawn at its netlist 9 x 9 um plate
- **#8629**: No CI check validates in-repo Markdown cross-reference fragments
- **#8630**: Break the equiv/equiv_sequential import cycle by splitting equiv.py into Yosys-runner and report modules
- **#8636**: socket-check: unhashable direction/use and oversized integers crash with a raw traceback instead of the error envelope
- **#8640**: Decouple simulation worker pool sizing from the simulation runner
- **#8657**: socket-check: a non-finite outline bound (Infinity/NaN) still crashes with a raw traceback instead of the error envelope
- **#8659**: Move diff_pair_mirror_tail solver/deck and reporting out of size_topology.py
- **#8661**: Accept exact-width jog channels when placed bbox subtraction rounds down
- **#8663**: sky130 DRC deck: n/psdm enclosure and overlap rules (5a-10b) are unmodeled
- **#8670**: LVS replay drops internal same_nets hints needed to pair rounded resistor values
- **#8672**: Test flake in gitless signoff fixture when maintenance.lock disappears during copy

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#5987**: test(signoff): preserve drift reporting for legacy item-1 attestations *(held)*
- **#6159**: feat(signoff): name a cross-release provenance.input shape mismatch in --attest --check *(held)*
- **#6405**: fix(sim): drop hand-listed forms from the noise exclusivity refusal *(held)*
- **#6473**: docs: record asap7 residual M5.W.3 as route-dependent router metal *(held)*
- **#6733**: fix: pluralize the signoff dependency count correctly *(held)*
- **#6739**: test: accept changelog.d fragments in the lvs CATEGORY_* changelog guard *(held)*
- **#8061**: refactor: make _paths helpers public, retire 61 boundary grants
- **#8266**: feat(benchmark): sweep recorded ABC recipes and report the per-design winner by area
- **#8588**: fix(ingest-canary): stop picking check-control GDS, print layout counts
- **#8595**: fix(ingest-canary): stop at the first resolvable reports/LATEST pointer
- **#8648**: feat(gen): draw gf180mcu rm4 resistors with res_array metal_level=4 on 5LM
- **#8665**: fix(sim): keep harvested shards in the resumed shard map so --attach can read it
- **#8676**: fix(lvs): echo hints.same_nets as same_nets_applied and replay it on --check --rerun

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#6962**: chore(release): bump version to 0.10.0 *(held: Queued #7925 adds changelog.d/7918-lvs-runset-xschem-top.md. With nine predecessors the release check fails on six missing notes. Refresh on the actual queue b…)*
- **#7859**: feat: cadence-gated automatic patch releases via the fleet publisher — closes #5005 *(held: Champion merge-risk hold. After #6962 merges, the existing tag job creates v0.10.0, and no release-bump PR is open, return to the operator for release.)*
- **#7908**: fix: point kept batch decks at the submitted netlist and note a missing engine log — closes #7905 *(held: champion merge-risk hold)*
- **#7943**: Search for replayable per-net layer assignments in gen-compose — closes #1962 *(held: champion merge-risk hold: human evidence gate)*
- **#8105**: refactor(gen): publicize the layer and param helpers and retire 12 import-boundary grants — closes #8101
- **#8391**: fix(sim): keep a completion record so --resume re-reports finished sharded batch runs — closes #8379
- **#8423**: refactor(gen_pcells): type dynamic PCell attrs via a shared TYPE_CHECKING mixin — closes #8418
- **#8533**: refactor(components): share conductor and via graph extraction — closes #8532
- **#8537**: chore: retire the interactive cloud-host command and document manual EC2 operation — closes #8534 *(held: champion merge-risk hold)*
- **#8557**: fix(sim): reject post-grading diagnostic codes in options.fail_on_diagnostic — closes #8552
- **#8568**: feat(lvs): compare GF180 pad boundaries with the stock runset — closes #8427
- **#8590**: feat(action): publish the rendered layout to a rolling release via publish-release-tag — closes #8580
- **#8594**: feat(lvs): answer substrate body pins from a flat NMOS bulk-net analysis — closes #8325
- **#8599**: chore(loom): resync installed Loom to v0.20.70 *(held: champion merge-risk hold)*
- **#8600**: refactor: split the gate-level Verilog parser out of verilog_netlist.py — closes #8577
- **#8603**: refactor(arith-gen): separate prefix graphs from Verilog emission — closes #8591
- **#8627**: docs(layout-plan-execute): add mixed-block workflow with two PMOS body nets — closes #8606
- **#8632**: feat: draw a single-body serpentine poly resistor with res_array params.runs — closes #8605
- **#8634**: fix(gen-compose): report why an automatic plane climb lost on every plane — closes #8625
- **#8635**: perf(sim): read the netlist once per step and pass alter validation — closes #8618
- **#8637**: fix: derive omitted rows[].spacing_um from neighbours' declared clearance — closes #8613
- **#8638**: refactor: split socket_check into descriptor and power-port modules — closes #8584
- **#8639**: fix(lvs): remove the converted subckt-call layout netlist when a later check raises — closes #8352
- **#8641**: feat: write layout-plan interface labels in the subckt's spelling and report labelled from the stream — closes #8617
- **#8643**: refactor(equiv): split Yosys runner and report helpers into leaf modules — closes #8630
- **#8644**: docs: document vendor PCell library availability per PDK family — closes #8620
- **#8646**: fix: inset cap_array bottom-plate port and draw each gen-compose landing pad once — closes #8616
- **#8647**: feat(layout-plan): derive sky130 voltage_flavor from netlist MOS models — closes #8614
- **#8649**: fix: report unhashable pin enums and oversized integers as socket-check errors — closes #8636
- **#8650**: feat(array-check): verify ordered rows of mixed unit cells — closes #8621
- **#8652**: chore(loom): resync installed Loom to v0.20.69 *(held: champion merge-risk hold)*
- **#8654**: fix(gen): reject unknown voltage_flavor names on tabled PDK families — closes #8622
- **#8655**: ci: gate relative docs links on resolvable #fragments and repair 17 broken ones — closes #8629
- **#8658**: Decouple simulation worker pool sizing from the runner — closes #8640
- **#8662**: fix: refuse non-finite numbers in socket-check descriptors — closes #8636, #8657
- **#8664**: fix: accept exact-width gen-compose jog channels despite bbox rounding — closes #8661
- **#8666**: feat(gf180mcu): extract DNWELL high-sheet poly resistors as ppolyf_u_<n>k[_6p0]_dw — closes #8355
- **#8667**: gen diff_pair: add flanking dummy columns (dummy / dummy_ports) — closes #8609
- **#8668**: gen diff_pair: support strap_splits below 2.35 um via an S/D channel — closes #8610
- **#8669**: feat(drc): state in sky130 reports that implant enclosure and overlap are unchecked — closes #8663
- **#8673**: refactor: split size_topology into solver and reporting modules — closes #8659
- **#8674**: test: exclude .git from copytree in gitless signoff fixtures — closes #8672

## Proposed

Issues carrying `loom:curated`.

- **#1962**: gen-compose: no help assigning layers/tracks across many mutually-crossing nets in one composition *(curated)*
- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)* *(held)*
- **#4075**: test flake: Install the klayout binary fails on ASAP7 DRC deck fixtures (PR #4074, recurrence of #4059) *(curated)* *(held)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#4771**: Friction: klt sim --batch-set --dry-run submits real batch jobs; --wait-for-capacity is refused with --batch-set *(curated)* *(held)*
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main *(curated)*
- **#5160**: Extract compare-setup and klayout-engine branch from run_lvs (stage 4/6, after #4126) *(curated)* *(held)*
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
- **#8184**: [Epic #520] TT benchmark: sweep a recorded set of ABC mapping recipes per design and report the per-design winner by area *(curated)*
- **#8306**: klt lvs: a Magic-extracted layout netlist in simulation (subcircuit-call) form is refused, where Netgen compares it (librelane-step-unit-tests netgen.lvs/001-success-top-level-pins) *(curated)*
- **#8325**: lvs power_connectivity: check abstracted standard cells' substrate body pins (VPW/VNB), follow-up to #8319 *(curated)*
- **#8327**: Tidy drc_implant_extension rounding, dead far branch, and the drc.py comment the size ratchet cost *(curated)*
- **#8330**: gen-compose: release notes contradict themselves on off-stack pins with no via path *(curated)* *(held)*
- **#8352**: lvs: layout.form subckt-call temp netlist can leak when a check between conversion and read raises *(curated)*
- **#8355**: gf180mcu: correctly extract high-sheet-resistance poly resistors at DNWELL boundaries and inside DNWELL *(curated)*
- **#8363**: Generate gf180mcu rm4 resistors with res_array metal_level=4 on 5LM *(curated)*
- **#8379**: klt sim --batch-set --resume: a member whose sharded run completed is re-run from scratch (shard map deleted on completion, no completion record for resume) *(curated)*
- **#8416**: Automated release blocked: "Push the release branch and open the PR" failed *(curated)*
- **#8427**: lvs: klayout-runset engine has no abstract_cells / black-box support for foundry IO pad cells *(curated)*
- **#8440**: klt sim --resume (sharded batch): the rewritten shard map keeps the prior map's entries beyond hosts, duplicating units the new shards cover *(curated)*
- **#8475**: Guard the second PDK-provisioning site: Actions-cache headroom and the ci.yml/setup-sky130a-pdk pin link *(curated)* *(held)*
- **#8481**: klt signoff --attest: accept a result already produced earlier in the same CI job (split from #8480) *(curated)*
- **#8483**: ci.yml on push to main repeats the merge-queue run of the same commit *(curated)* *(held)*
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#8534**: Retire remaining /repo:remote (repo-remote.sh) references; replace with runbook steps *(curated)*
- **#8552**: klt sim: options.fail_on_diagnostic accepts waveform_too_large / waveform_vectors_missing but is inert on them (corner still grades pass) *(curated)*
- **#8577**: Split gate-level Verilog parser out of verilog_netlist.py and clear its size, complexity, and type baselines *(curated)*
- **#8578**: Gallery: 39 of 83 canary blocks show no layout (no GDS, no overview render) *(curated)*
- **#8580**: klt verify action: publish the rendered layout and its commit/DRC state to a rolling release *(curated)*
- **#8585**: set-manifest.json keeps a stale scalar job_id for a two-shard member frozen between append_job and its scalar update *(curated)*
- **#8586**: ingest-canary: reports/LATEST fall-through picks a sibling block's run when the first pointer names a GDS-less run *(curated)*
- **#8605**: gen: no folded (serpentine) poly resistor generator for long high-value resistors *(curated)*
- **#8606**: Document placement, routing and well ties for mixed-device blocks with two PMOS body nets *(curated)*
- **#8609**: gen diff_pair: support flanking dummy columns (dummy / dummy_ports) *(curated)*
- **#8610**: gen diff_pair: strap_splits rejects moderate unit widths (w_um < 2.35 um on sky130) *(curated)*
- **#8613**: layout-plan execute: rows[].spacing_um defaults to 0.0 um, so a row's groups touch (own drc_hints say 0.40 um) and the router fails on those gaps; the vertical rows[].margin_um has derived its default since #1170 *(curated)*
- **#8614**: layout-plan execute: voltage_flavor is not derived for sky130 *_g5v0d10v5 devices (no hvi marker drawn, no warning), so a 5 V netlist yields a 1.8 V layout that a default klt lvs still calls match *(curated)*
- **#8616**: gen-compose via-drop pad at cap_array C<i>_BOT protrudes past the met3 bottom plate: the PDK sky130A.lydrc reports m3.3ab where klt drc --deck sky130 is clean (no wide-metal spacing rule) *(curated)*
- **#8617**: Write layout-plan GDS labels using the declared subcircuit ports and report label presence accurately *(curated)*
- **#8620**: gen --pdk-pcell: a PDK's own PCell library is unreachable when it imports gdsfactory (sky130A) *(curated)*
- **#8621**: array-check: assert one pitch and orientation across a row of different unit cells *(curated)*
- **#8622**: gen mos_array: an unknown voltage_flavor name is reported as 'no marker layer for the PDK family' and draws no marker *(curated)*
- **#8625**: layout-plan execute: mixed sky130 block leaves VDD33 unrouted once the MIM cap is drawn at its netlist 9 x 9 um plate *(curated)*
- **#8629**: No CI check validates in-repo Markdown cross-reference fragments *(curated)*
- **#8633**: layout-plan execute: route the mixed sky130 block at its netlist 9 x 9 um MIM plate (VDD33 loses to already-routed net RC on met1) *(curated)* *(held)*
- **#8636**: socket-check: unhashable direction/use and oversized integers crash with a raw traceback instead of the error envelope *(curated)*
- **#8657**: socket-check: a non-finite outline bound (Infinity/NaN) still crashes with a raw traceback instead of the error envelope *(curated)*
- **#8661**: Accept exact-width jog channels when placed bbox subtraction rounds down *(curated)*
- **#8663**: sky130 DRC deck: n/psdm enclosure and overlap rules (5a-10b) are unmodeled *(curated)*
- **#8670**: LVS replay drops internal same_nets hints needed to pair rounded resistor values *(curated)*
- **#8672**: Test flake in gitless signoff fixture when maintenance.lock disappears during copy *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#7810**: Extract duplicated Rust Liberty parser shared by native/statime and native/techmap *(hermit)* *(held)*
- **#8677**: Move capacitor plate/top-via and MoM extractor logic out of extract_passive_regions.py *(hermit)*
- **#8678**: Decompose netlist.py into its diff/diagnostics/export siblings and netlist_xschem, retire its file-size baseline *(hermit)*
- **#8679**: Read Liberty once for synthesis leakage and missing-area reporting *(hermit)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 7 |
| Very important | 1 |
| Important | 11 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 47 |
| Held, no other bucket | 42 |
| PRs awaiting review | 14 |
| Approved PRs awaiting merge | 42 |
| Curated | 67 |
| Architect / Hermit proposals | 5 |
| Active epics | 1 |
<!-- guide:plan-body:end -->

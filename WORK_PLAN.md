# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-29T21:14:46Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] *(held: champion critical-file hold)*
- **#11658**: klt sim: hold an attached job to the requested units by identity (#11633) *(held: champion merge-risk hold)*
- **#11784**: feat(equiv): state an assumption on inputs and select three-valued comparison (#11739) *(held: champion merge-risk hold: stacked predecessor not landed)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4)
- **#10911**: klt equiv: inline (* blackbox *) module in sources is dropped or never compared, same as #10887
- **#11293**: gen: heterogeneous CMOS shared-diffusion row generator (Euler-trail S/D chaining, aligned poly gates, grid routing) *(held)*
- **#11301**: Honor exact CMOS boundary port slots and edge coordinates
- **#11302**: Integrate CMOS row generation and verify the SPICE corpus *(held)*
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)
- **#11568**: [Epic #11333] Phase 2b: klt chip ring, pad-ring generator writing GDS, DEF and netlist

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#12105**: klt sim batch: image_profile simlong with models.pdk ihp-sg13cmos5l is accepted although that image lacks the PDK, and CMOS5L has no long-running profile
- **#12120**: erc: antenna-graded run on a large routed block is too slow to use; no way to restrict it to the antenna half

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped — open PR #11373 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4)
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line
- **#10911**: klt equiv: inline (* blackbox *) module in sources is dropped or never compared, same as #10887
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match
- **#11739**: klt equiv: no way to state an assumption on inputs, and X handling is not selectable
- **#11742**: equiv: no opt-in to treat an x on the gold side as don't-care
- **#11758**: signoff item 11: every gf180mcu place-and-route is ok_partial (Via1-Via4 LEF58_EOLENCLOSURE skipped), so a PnR citation can never pass
- **#11810**: functional-verification: Icarus transcript interleaves vvp stdout/stderr, splitting SDF diagnostic lines
- **#11813**: erc: --pnr-response writes a supply spec for sky130 only, so preset-supported IHP/gf180/asap7 blocks need a hand-written spec
- **#11833**: place-and-route: no way to keep clock constraints while turning off timing-driven placement and repair
- **#11837**: place-and-route: macro_pg_pins contact check is 'unmeasured' for a macro whose LEF has FOREIGN
- **#11841**: pex: a bare-poly net cannot be a --pins port on a merged runset leg
- **#11854**: sta: cannot read a synthesize netlist whose black-box instances carry #(...) parameter overrides (STA-0171 syntax error)
- **#11882**: klt sim --attach: request mismatch caused by a submit-time --timeout-s is reported as a wrong request file
- **#11916**: characterize: no way to add cells to, or merge, existing NLDM Liberty libraries
- **#11927**: Define default resizer exclusions for ASAP7 hold buffers
- **#11928**: main push CI: the unsharded Python 3.12 test leg overran its 4800 s pytest deadline on 07dce18eb and 5213c0724
- **#11937**: lvs: declared empty filler/tap masters stay unmatched on the FinFET gate-level-verilog route
- **#11953**: klt equiv on Yosys 0.72: opaque_cut planning and the FSM reset proof fail
- **#11960**: sim: batch shard map written before init-line keying cannot be resumed after upgrade, even for a request that declares no options.ngspice_init
- **#11964**: synthesize: abc_genlib names every gate output Y, so a library with another output pin name yields an empty netlist with status ok
- **#11975**: klt sim batch: concurrent shard launches are unbounded by the submitting host and overload it when capacity is refused
- **#11984**: klt lvs: the klayout-runset engine cannot hold top-level pins to their names, so a swap of two symmetric ports matches
- **#11986**: synthesize: expose pre-mapping hierarchy flattening for cross-module optimization
- **#11989**: klt sim --job-status: text output hides the never-started verdict, so an abandoned batch launch reads as plain pending
- **#11998**: sta: report electrical measurements and violating pins for selected nets at each corner
- **#11999**: klt sim --resume (batch): a never-started shard job with an unconfirmed launch is reported lost_shard until cancelled by hand
- **#12000**: lvs: a wrong diode area reads match by default, with no not-compared finding for diode classes
- **#12011**: extract: no port-to-port effective on-resistance of a multi-finger switch with its channels conducting
- **#12019**: klt sim: an unrecognized request key such as remote.max_units_per_job is silently ignored
- **#12032**: klt sta: accept a VCD/SAIF activity file for vector-based power
- **#12036**: synthesize: gf180mcu exclusions do not cover delay cells, so ABC can insert one as a buffer
- **#12039**: equiv: opaque_cut refuses any design where a macro output reaches a flip-flop or latch control, leaving no proof for buffer-only netlist changes
- **#12042**: klt sim: incomplete worker-read PDK runs should recommend shard-map attach after a capacity refusal
- **#12046**: gf180mcu curated DRC: transcribe PL.4 (gate Poly2 end cap) and PL.5a/PL.5b (field Poly2 to COMP space)
- **#12049**: sim batch: a resumable shard map does not say whether its submitter is still alive
- **#12054**: functional-verification: the two SDF IOPATH arc-drop lookups still scan every source once per cell type
- **#12065**: equiv yosys-sequential: registers stored inverted (reset-to-1 on a reset-to-0 library) cannot be paired, verdict inconclusive
- **#12071**: pex: an unmapped net's series R screens the net's capacitance in AC analysis
- **#12072**: pex (merged runset route): ambiguous_device still leaves series R unwritten after #11908
- **#12076**: sta: no way to extract SPEF from a routed DEF with the PDK's OpenRCX rules
- **#12078**: equiv yosys-sequential: transition check is one SAT query, so a timeout reports nothing about which register bits were proven
- **#12080**: functional-verification timing_checks: static monitor tasks log the wrong check id under Icarus
- **#12081**: place-and-route (asap7): the default stream dbu (0.001 um) is refused by the packaged asap7 extraction deck
- **#12082**: lvs (asap7): no black-box compare for hard macros, layout.abstract_cells is refused on the FinFET deck
- **#12083**: lvs: body_verification inspects only the top circuit, so a hierarchical compare reports 'unchecked'
- **#12086**: functional-verification timing_checks: 'module <name>' in a comment hides the modules after it, leaving every check unresolved
- **#12088**: Support hierarchical execution of the packaged ASAP7 DRC deck
- **#12089**: sta: SDF export writes zero delay for flip-flop set/reset arcs (preset/clear arcs disabled)
- **#12090**: functional-verification: SDF run on Icarus leaves ifnone-edge arcs undelayed and lets duplicate IOPATH entries overwrite silently
- **#12093**: klt synthesize: no request field keeps every register and state encoding (FSM recoding cannot be turned off)
- **#12094**: klt place-and-route refuses klt synthesize's netlist when the RTL leaves internal bits undriven, with no option but editing
- **#12095**: equiv yosys-sequential: register-transition check does not model level-sensitive latches
- **#12097**: klt sim --backend batch: find a completed job by its inputs so another client can reuse it
- **#12099**: extract: no load-vector DC solve for a large analog rail; --resistance-graph pair matrix times out at ~7000 terminals
- **#12100**: synthesize: ABC failure under a custom abc_script is reported without its cause or failing module
- **#12102**: place-and-route (asap7): a via-in-pin landing can turn a library pin's long M1 edge into a tip edge (M1.S.3); no control keeps the router off part of a pin
- **#12103**: gen mos_array: pfet devices on ihp-sg13cmos5l are drawn without the pSD implant

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#11500**: Bump Repo Skills 0.29.29 -> 0.31.16 *(held)*
- **#11720**: klt pex: escape the testbench name and message in the cause stderr lines *(held)*
- **#11843**: fix(place-and-route): measure macro supply-pin contact through a LEF FOREIGN *(held)*
- **#12007**: fix(sim): show the never-started verdict in --job-status text output
- **#12010**: mom: compare the two-port spiral result with geode-fem and record the findings *(held)*
- **#12030**: fix(equiv): support Yosys 0.72 name tables and its JSON auto-name counter
- **#12035**: fix(lvs): match rail-labelled filler/tap masters on the gate-level-verilog route
- **#12041**: synthesize: opt-in pre-mapping hierarchy flattening (request.synthesis.flatten)
- **#12043**: fix(synthesize): name each genlib gate output after its Liberty cell's pin
- **#12068**: klt sim: warn about unknown remote keys and offer the unit cap in the ceiling message
- **#12096**: feat(drc): check gf180mcu gate end cap, field-poly space and COMP overhang (PL.4, PL.5, DF.6)
- **#12098**: pex: add --unmapped-net-resistance so an unmapped net's R need not screen its C (#12071)
- **#12101**: feat(extract): write SPEF from a routed DEF with the PDK's OpenRCX rules
- **#12106**: Compare ASAP7 hard macros at their named pins
- **#12108**: fix(place-and-route): write asap7 streams at the FinFET deck's 0.00025 um by default
- **#12110**: feat(equiv): model level-sensitive latches in the register-transition check
- **#12111**: fix(synthesize): name the failing module and ABC's cause when ABC fails
- **#12112**: fix(functional-verification): do not read module/endmodule in comments as code (#12086)
- **#12119**: functional-verification: index sources once in the two IOPATH arc drops (#12054)
- **#12124**: lvs: count MOS body terminals across the layout hierarchy (body_verification)
- **#12125**: Report SDF IOPATH overwrites and add opt-in delay bounds

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides), and PRs marked `*(draft: not queued)*` are drafts the Champion queue skips.

- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] — closes #11114 *(held: champion critical-file hold)*
- **#11658**: klt sim: hold an attached job to the requested units by identity (#11633) — closes #11633 *(held: champion merge-risk hold)*
- **#11784**: feat(equiv): state an assumption on inputs and select three-valued comparison (#11739) — closes #11739 *(held: champion merge-risk hold: stacked predecessor not landed)*
- **#11799**: feat(signoff): resolve a gf180mcu route's skipped LEF rules with PDK-runset evidence — closes #11758
- **#11905**: fix(functional-verification): keep Icarus transcript lines whole — closes #11810
- **#11948**: CI: Give unsharded pytest runs room for coverage and cold setup — closes #11928
- **#11957**: liberty: add `klt liberty merge` for existing NLDM libraries (#11916) — closes #11916
- **#12002**: feat(place-and-route): keep ASAP7 hold buffers for hold repair by default — closes #11927
- **#12012**: fix(sim): let --resume adopt a batch shard map of unknown init lines (#11960) — closes #11960
- **#12028**: fix(sim): bound a process's concurrent batch launches and serialize them after any capacity refusal — closes #11975
- **#12029**: feat(sta): report electrical measurements and violating pins for selected nets (#11998) — closes #11998
- **#12044**: erc: generate the --pnr-response supply spec for gf180mcu, IHP SG13 and ASAP7 (#11813) — closes #11813
- **#12052**: feat(extract): on-resistance between two ports of a conducting switch (#12011) — closes #12011
- **#12053**: feat(sta): accept a VCD/SAIF activity file for vector-based power (#12032) — closes #12032
- **#12055**: klt sim: recommend shard-map attach when --resume refuses an incomplete run — closes #12042
- **#12056**: klt sim --resume submits a cancelled corner shard's units again (#11999) — closes #11999
- **#12057**: lvs: anchor top-level pins by name under klayout-runset (#11984) — closes #11984
- **#12066**: fix(sim): name --timeout-s when an --attach refusal comes from it — closes #11882
- **#12077**: feat(equiv): opt-in two-state assumption so opaque_cut can prove logic fed by macro outputs (#12039) — closes #12039
- **#12079**: fix(equiv): pair registers stored inverted in the register-transition check — closes #12065
- **#12084**: feat: a sharded batch shard map says whether its submitter is still alive — closes #12049
- **#12085**: feat(pex): explain ambiguous_device refusals on the merged runset leg — closes #12072
- **#12091**: fix(sdf): make timing monitor log tasks automatic so records keep their check id — closes #12080
- **#12092**: fix(equiv): prove the register-transition check in groups on timeout — closes #12078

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
- **#10911**: klt equiv: inline (* blackbox *) module in sources is dropped or never compared, same as #10887 *(curated)*
- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped *(curated)*
- **#11250**: synthesize: no stable output for the elaborated (pre-mapping) design, for structural checks *(curated)* *(held)*
- **#11301**: Honor exact CMOS boundary port slots and edge coordinates *(curated)*
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration) *(curated)*
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match *(curated)*
- **#11739**: klt equiv: no way to state an assumption on inputs, and X handling is not selectable *(curated)*
- **#11742**: equiv: no opt-in to treat an x on the gold side as don't-care *(curated)*
- **#11758**: signoff item 11: every gf180mcu place-and-route is ok_partial (Via1-Via4 LEF58_EOLENCLOSURE skipped), so a PnR citation can never pass *(curated)*
- **#11765**: drc: negative_control cannot override deck_vars/top, so a control with a different top cell name fails to run *(curated)* *(held)*
- **#11810**: functional-verification: Icarus transcript interleaves vvp stdout/stderr, splitting SDF diagnostic lines *(curated)*
- **#11813**: erc: --pnr-response writes a supply spec for sky130 only, so preset-supported IHP/gf180/asap7 blocks need a hand-written spec *(curated)*
- **#11833**: place-and-route: no way to keep clock constraints while turning off timing-driven placement and repair *(curated)*
- **#11837**: place-and-route: macro_pg_pins contact check is 'unmeasured' for a macro whose LEF has FOREIGN *(curated)*
- **#11841**: pex: a bare-poly net cannot be a --pins port on a merged runset leg *(curated)*
- **#11854**: sta: cannot read a synthesize netlist whose black-box instances carry #(...) parameter overrides (STA-0171 syntax error) *(curated)*
- **#11877**: synthesize: preplacement_repair fails with STA-0171 on instances with #(...) parameter overrides *(curated)* *(held)*
- **#11882**: klt sim --attach: request mismatch caused by a submit-time --timeout-s is reported as a wrong request file *(curated)*
- **#11916**: characterize: no way to add cells to, or merge, existing NLDM Liberty libraries *(curated)*
- **#11927**: Define default resizer exclusions for ASAP7 hold buffers *(curated)*
- **#11928**: main push CI: the unsharded Python 3.12 test leg overran its 4800 s pytest deadline on 07dce18eb and 5213c0724 *(curated)*
- **#11937**: lvs: declared empty filler/tap masters stay unmatched on the FinFET gate-level-verilog route *(curated)*
- **#11953**: klt equiv on Yosys 0.72: opaque_cut planning and the FSM reset proof fail *(curated)*
- **#11960**: sim: batch shard map written before init-line keying cannot be resumed after upgrade, even for a request that declares no options.ngspice_init *(curated)*
- **#11964**: synthesize: abc_genlib names every gate output Y, so a library with another output pin name yields an empty netlist with status ok *(curated)*
- **#11973**: klt sim: --adopt-legacy-fingerprint cannot adopt a blocking-run shard map of a request with options.ngspice_init, so its outstanding shards cannot be resumed *(curated)* *(held)*
- **#11975**: klt sim batch: concurrent shard launches are unbounded by the submitting host and overload it when capacity is refused *(curated)*
- **#11984**: klt lvs: the klayout-runset engine cannot hold top-level pins to their names, so a swap of two symmetric ports matches *(curated)*
- **#11986**: synthesize: expose pre-mapping hierarchy flattening for cross-module optimization *(curated)*
- **#11989**: klt sim --job-status: text output hides the never-started verdict, so an abandoned batch launch reads as plain pending *(curated)*
- **#11993**: klt sim: an ngspice transient-op DC fallback is not reported; the step grades as ok *(curated)*
- **#11995**: lvs: flatten_reference true reports match when a logic cell is absent from the abstracted layout netlist *(curated)* *(held)*
- **#11998**: sta: report electrical measurements and violating pins for selected nets at each corner *(curated)*
- **#11999**: klt sim --resume (batch): a never-started shard job with an unconfirmed launch is reported lost_shard until cancelled by hand *(curated)*
- **#12000**: lvs: a wrong diode area reads match by default, with no not-compared finding for diode classes *(curated)*
- **#12011**: extract: no port-to-port effective on-resistance of a multi-finger switch with its channels conducting *(curated)*
- **#12019**: klt sim: an unrecognized request key such as remote.max_units_per_job is silently ignored *(curated)*
- **#12027**: klt equiv on Yosys 0.72: escaped-port replay and an open z pin end inconclusive *(curated)* *(held)*
- **#12032**: klt sta: accept a VCD/SAIF activity file for vector-based power *(curated)*
- **#12036**: synthesize: gf180mcu exclusions do not cover delay cells, so ABC can insert one as a buffer *(curated)*
- **#12039**: equiv: opaque_cut refuses any design where a macro output reaches a flip-flop or latch control, leaving no proof for buffer-only netlist changes *(curated)*
- **#12042**: klt sim: incomplete worker-read PDK runs should recommend shard-map attach after a capacity refusal *(curated)*
- **#12046**: gf180mcu curated DRC: transcribe PL.4 (gate Poly2 end cap) and PL.5a/PL.5b (field Poly2 to COMP space) *(curated)*
- **#12049**: sim batch: a resumable shard map does not say whether its submitter is still alive *(curated)*
- **#12054**: functional-verification: the two SDF IOPATH arc-drop lookups still scan every source once per cell type *(curated)*
- **#12063**: synthesize: sky130_fd_sc_hd delay buffers are still mappable by default *(curated)* *(held)*
- **#12065**: equiv yosys-sequential: registers stored inverted (reset-to-1 on a reset-to-0 library) cannot be paired, verdict inconclusive *(curated)*
- **#12071**: pex: an unmapped net's series R screens the net's capacitance in AC analysis *(curated)*
- **#12072**: pex (merged runset route): ambiguous_device still leaves series R unwritten after #11908 *(curated)*
- **#12073**: mom: rerun the two-port spiral FEM at the same driven terminal as klt mom *(curated)* *(held)*
- **#12076**: sta: no way to extract SPEF from a routed DEF with the PDK's OpenRCX rules *(curated)*
- **#12078**: equiv yosys-sequential: transition check is one SAT query, so a timeout reports nothing about which register bits were proven *(curated)*
- **#12080**: functional-verification timing_checks: static monitor tasks log the wrong check id under Icarus *(curated)*
- **#12081**: place-and-route (asap7): the default stream dbu (0.001 um) is refused by the packaged asap7 extraction deck *(curated)*
- **#12082**: lvs (asap7): no black-box compare for hard macros, layout.abstract_cells is refused on the FinFET deck *(curated)*
- **#12083**: lvs: body_verification inspects only the top circuit, so a hierarchical compare reports 'unchecked' *(curated)*
- **#12086**: functional-verification timing_checks: 'module <name>' in a comment hides the modules after it, leaving every check unresolved *(curated)*
- **#12088**: Support hierarchical execution of the packaged ASAP7 DRC deck *(curated)*
- **#12089**: sta: SDF export writes zero delay for flip-flop set/reset arcs (preset/clear arcs disabled) *(curated)*
- **#12090**: functional-verification: SDF run on Icarus leaves ifnone-edge arcs undelayed and lets duplicate IOPATH entries overwrite silently *(curated)*
- **#12093**: klt synthesize: no request field keeps every register and state encoding (FSM recoding cannot be turned off) *(curated)*
- **#12094**: klt place-and-route refuses klt synthesize's netlist when the RTL leaves internal bits undriven, with no option but editing *(curated)*
- **#12095**: equiv yosys-sequential: register-transition check does not model level-sensitive latches *(curated)*
- **#12097**: klt sim --backend batch: find a completed job by its inputs so another client can reuse it *(curated)*
- **#12099**: extract: no load-vector DC solve for a large analog rail; --resistance-graph pair matrix times out at ~7000 terminals *(curated)*
- **#12100**: synthesize: ABC failure under a custom abc_script is reported without its cause or failing module *(curated)*
- **#12102**: place-and-route (asap7): a via-in-pin landing can turn a library pin's long M1 edge into a tip edge (M1.S.3); no control keeps the router off part of a pin *(curated)*
- **#12103**: gen mos_array: pfet devices on ihp-sg13cmos5l are drawn without the pSD implant *(curated)*
- **#12104**: lvs: pure pass-through ports cannot be confirmed by identity, so a permutation among them passes as match *(curated)*
- **#12105**: klt sim batch: image_profile simlong with models.pdk ihp-sg13cmos5l is accepted although that image lacks the PDK, and CMOS5L has no long-running profile *(curated)*
- **#12115**: equiv yosys-sequential: no verdict when synthesis keeps no register names (no way to supply or recover a register map) *(curated)*
- **#12120**: erc: antenna-graded run on a large routed block is too slow to use; no way to restrict it to the antenna half *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#11568**: [Epic #11333] Phase 2b: klt chip ring, pad-ring generator writing GDS, DEF and netlist *(architect)*
- **#11740**: Retire the test-only SDF scope guard wrappers *(hermit)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 3 |
| Very important | 0 |
| Important | 8 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 2 |
| In Progress (`loom:building`) | 58 |
| Held, no other bucket | 16 |
| PRs awaiting review | 21 |
| Approved PRs awaiting merge | 24 |
| Curated | 81 |
| Architect / Hermit proposals | 3 |
| Active epics | 3 |
<!-- guide:plan-body:end -->

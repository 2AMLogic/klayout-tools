# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-29T06:23:16Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] *(held: champion critical-file hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4)
- **#10911**: klt equiv: inline (* blackbox *) module in sources is dropped or never compared, same as #10887
- **#11293**: gen: heterogeneous CMOS shared-diffusion row generator (Euler-trail S/D chaining, aligned poly gates, grid routing) *(held)*
- **#11300**: Route CMOS row nets on the M1/M2 grid
- **#11301**: Honor exact CMOS boundary port slots and edge coordinates *(held)*
- **#11302**: Integrate CMOS row generation and verify the SPICE corpus *(held)*
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)
- **#11568**: [Epic #11333] Phase 2b: klt chip ring, pad-ring generator writing GDS, DEF and netlist

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#10911**: klt equiv: inline (* blackbox *) module in sources is dropped or never compared, same as #10887
- **#11832**: lvs: cap_cmomi w/l from the recognition marker can never equal the PCell's w/l, and klt compares them (upstream does not)
- **#11865**: sta: wildcard report_paths selectors spend tens of seconds per corner in resolution (get_property clocks before timing)
- **#11880**: functional-verification timing_checks: an instance with escaped brackets in its name (ff\[0\]) fails the icarus build
- **#11888**: klt lvs: an X instance named exactly XR in a subckt-call netlist loses its first terminal, and differently wired netlists report match
- **#11889**: klt lvs: a device.unmatched entry naming both devices does not say which terminal differs
- **#11902**: klt sim deck lists (batch): report units[] rows can have null include_sha256 while unit.json has the hashes
- **#11903**: klt sim: a corner grades 'pass' when an optional measurement that carries limits is absent
- **#11907**: pex (merged runset route): a layer exactly repeating a metal leaves its nets with no parasitics

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#10610**: klt sim: sharded batch --resume never retries a shard in which no corner started, even after timeout_s or wall_clock_budget_s is raised — open PR #10620 (in review)
- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped — open PR #11373 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4)
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line
- **#11265**: SPEF export: the default lumped model writes its series resistance as dangling *RES stubs and joins every pin through a 0 ohm leg
- **#11300**: Route CMOS row nets on the M1/M2 grid
- **#11334**: klt sim: a batch set stops starting queued members after not_launched errors, and a capacity-exhausted request leaves its job pending
- **#11411**: Drop Python 3.10 and move to Pillow 13
- **#11545**: place-and-route: the post-route SDF changed between 0.10.0 and 0.10.12 for an identical netlist, DEF, SPEF and OpenROAD build
- **#11574**: klt sim --resume: a shard-map entry left `launching` whose job never started (job.json, no status.json) is never re-launched; the member is waited out and abandoned
- **#11624**: equiv: counterexample replay is lost on large netlists (fixed 30 s Icarus compile limit; Verilator fallback rejects the testbench)
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match
- **#11661**: klt erc --pnr-response: emit the substrate tie (well_complement_of the n-well) beside nwell_tap, not a hand-added entry
- **#11675**: klt sim: --list-jobs / --job-status cannot attribute a live batch job to the request that staged it
- **#11678**: klt sim batch: a shard launched by a capacity retry (--capacity-retries / --resume relaunch) writes no batch-receipt-<job>.json
- **#11689**: klt sim --backend batch --resume: a shard whose job exits non-zero after its units time out is marked collected and its errored units are never retried
- **#11723**: klt characterize: validate cell area, add cell_footprint, and check Liberty areas against LEF SIZE
- **#11734**: klt equiv: opaque_cut treats a Liberty buffer on a macro path as a wire
- **#11739**: klt equiv: no way to state an assumption on inputs, and X handling is not selectable
- **#11742**: equiv: no opt-in to treat an x on the gold side as don't-care
- **#11743**: place-and-route: the steps after the DEF→GDS merge are not narrated; on a 600k-polygon gf180mcuD stream the klt process ran 7 h 17 min on one thread after `gds_write finished` and never returned
- **#11748**: sim batch: a deck list with neither threads_per_worker nor ngspice_init set runs unpinned on a pre-#9908 runner (0.10.0 image) with no warning, and every unit times out
- **#11758**: signoff item 11: every gf180mcu place-and-route is ok_partial (Via1-Via4 LEF58_EOLENCLOSURE skipped), so a PnR citation can never pass
- **#11759**: klt lvs reports match when labelled nets are shorted in a device-free layout
- **#11761**: klt erc antenna: model protection diodes (or report diode presence per violating gate)
- **#11772**: klt sim --resume / --collect-partial re-reads every collected shard serially before launching new work, so session time grows with campaign progress
- **#11779**: place-and-route (asap7): via_pad_trim and its tip check are skipped on large blocks by a fixed 100000 via-placement cap with no override
- **#11782**: klt gen cap_array (sg13g2): top contact is one small via and landing, unlike the PDK cmim PCell
- **#11790**: gen --pdk-pcell: IHP PCell libraries do not load (cmos5l has no compat-shim entry; technology filter hides cmos5l and sg13g2)
- **#11792**: sg13cmos5l deck: no MOS-capacitor device class (sg13_moscap_n / sg13_moscap_p)
- **#11793**: klt sim: --wait-for-capacity fails a single-unit request that KLT_SIM_BACKEND=batch ran locally
- **#11794**: klt extract --parasitics: MoM capacitor metal is charged to substrate with no inter-layer shielding
- **#11804**: place-and-route: preserve feedthrough bindings so hierarchical designs can return a routed netlist
- **#11806**: klt mom is unusable from an installed build: klt_mom_native has no prebuilt wheel
- **#11810**: functional-verification: Icarus transcript interleaves vvp stdout/stderr, splitting SDF diagnostic lines
- **#11814**: erc: no antenna-ratio table for ihp-sg13cmos5l (--pdk is sky130 / ihp-sg13g2 / gf180mcu), so every antenna level is unchecked
- **#11815**: fill: no IHP preset (ihp-sg13g2 / ihp-sg13cmos5l), so a routed block's metal density cannot be closed without a hand-written rules file
- **#11816**: klt sim --attach refuses a --batch-set member's job with resume_fingerprint_mismatch when run against the member's own output directory
- **#11818**: equiv yosys-sequential: stage 1 time grows superlinearly with flop count; transition check that could decide the pair runs only after it
- **#11820**: sim: Monte Carlo report's coverage block grows with every sample and dominates the envelope
- **#11825**: sim batch: dry-run accepts runner-resolved $PDK_ROOT osdi_preload entries the image does not have
- **#11826**: klt sim: a deck-list request on --backend local does not export PDK_ROOT for $PDK_ROOT includes, though models.pdk is set
- **#11827**: pex: merged_pin_unresolved does not say why a pin was not promoted or how to fix it
- **#11829**: place-and-route --eco: no antenna check or repair, so inserted buffers leave antenna state unreported
- **#11831**: gen-compose: blocks[].orientation has no 90/270-degree rotation
- **#11833**: place-and-route: no way to keep clock constraints while turning off timing-driven placement and repair
- **#11834**: place-and-route: post_route_spef cannot be used with a request.library custom cell library (no way to name the extract deck)
- **#11837**: place-and-route: macro_pg_pins contact check is 'unmeasured' for a macro whose LEF has FOREIGN
- **#11838**: pex: .GLOBAL vsubs beside a vsubs port makes the port connection a silent no-op in ngspice
- **#11844**: layout-plan-execute: mirrored and rotate_180 groups are placed from their un-oriented bbox and can overlap
- **#11846**: Disclose or check SG13CMOS5L Act.d, Sal.b and OffGrid.Metal1 in curated DRC
- **#11849**: sim: a single local unit keeps ambient num_threads, which can be ~100x slower on an oversubscribed host
- **#11850**: test flake: test_integration_clock_gate_equiv_refuses_a_changed_gated_clock fails on Tests (Python 3.10, shard 2/2)
- **#11852**: sim: --require-pdk-match with no client stamp should be refused before launch, not after the job runs
- **#11853**: sta: a clock_port that names no port in the design is accepted, and the run returns status ok with everything unclocked
- **#11854**: sta: cannot read a synthesize netlist whose black-box instances carry #(...) parameter overrides (STA-0171 syntax error)
- **#11855**: sta: report_paths takes many minutes per corner on a ~23k-instance netlist, so there is no practical way to get stages for each path group
- **#11856**: sta: clock_skew_ns is non-zero with an ideal clock that passes through a gate, and contradicts the path reports
- **#11858**: functional-verification options.sdf.timing_checks: negative setup/hold/recovery/removal limits are reported unevaluated (unsupported_form)
- **#11859**: functional-verification options.sdf entries all: sky130 specify models still give wrong output values with annotated: true (follow-up to #2364)
- **#11864**: extract: the sg13cmos5l deck reads no pin labels from klt place-and-route's own GDS by default, and the zero-label warning persists with --def-net-names
- **#11866**: test flake: test_parameter_probe_uses_the_header_revision_that_built_the_cut[replaced] fails on Tests (Python 3.10, shard 1/2)
- **#11867**: sta: live test for distinct ports sharing a reported name fails on main (annotation_complete is true, expected false)
- **#11871**: klt lvs (gf180mcu, subckt-call): combined series poly-resistor chains left unmatched where the native PDK deck matches
- **#11872**: place-and-route: post-route ODB output has no content_hash, so an --eco input cannot be bound to the producing run
- **#11891**: test flake: frozen-client timeout report lists an exited batch launcher as left over (_force_exit reads each pid's state twice)
- **#11897**: klt sim --list-jobs: list the fleet's per-hold reservation rows, and update the stranded-hold docs
- **#11898**: klt sim decks: the over-ceiling refusal does not name batch.job_timeout_s as a remedy

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#10620**: fix(sim): retry wholly skipped batch shards after limits increase
- **#11523**: fix(extract): drop the lumped SPEF's dangling star-leg *RES stubs (#11265)
- **#11700**: sim batch: write the per-job receipt for a shard a recovery launch started (#11678)
- **#11732**: fix(sim): resume relaunches a never-started launching shard under its recorded id
- **#11744**: feat(characterize): validate cell area, add cell_footprint, check Liberty areas against LEF SIZE (#11723)
- **#11778**: erc: credit connected protection diffusion on SG13G2 antenna gates
- **#11784**: feat(equiv): state an assumption on inputs and select three-valued comparison (#11739)
- **#11799**: feat(signoff): resolve a gf180mcu route's skipped LEF rules with PDK-runset evidence
- **#11809**: Recognise labelled SG13CMOS5L MOS capacitors in extraction and LVS
- **#11824**: extract: disclose MoM capacitor metal in --parasitics, add --parasitics-exclude-mom-cap-metal (#11794)
- **#11839**: feat(mom): report solver availability in klt mom --help
- **#11840**: erc: add the ihp-sg13cmos5l antenna-ratio limit table
- **#11842**: pex: say what was searched when a merged-leg pin is missing
- **#11843**: fix(place-and-route): measure macro supply-pin contact through a LEF FOREIGN *(held)*
- **#11845**: place-and-route: request.library.extract_deck lets a custom library use post_route_spef
- **#11851**: feat(place-and-route): switches to keep clock constraints without timing-driven placement or repair (#11833)
- **#11861**: feat(fill): IHP sg13g2 / sg13cmos5l metal fill presets
- **#11862**: fix(sim): ignore --wait-for-capacity on a one-unit run the host default kept local
- **#11868**: sta: stage table for every path group's worst path
- **#11869**: fix(sim): attach a --batch-set member's job with its unchanged request file
- **#11874**: fix(functional-verification): evaluate negative SDF setup/hold/recovery/removal limits
- **#11879**: chore(loom): resync installed Loom to v0.20.200
- **#11881**: sta: label clock_skew_ns with what it describes (clock_skew_basis)
- **#11887**: fix(place-and-route): keep input-port bindings so hierarchical designs return a routed netlist
- **#11893**: fix(sim): export models.pdk's $PDK_ROOT to local deck-list runs
- **#11894**: sta: reject a clock port that names no port of the design
- **#11900**: fix(equiv): ignore unrelated directory entries when validating a read
- **#11905**: fix(functional-verification): keep Icarus transcript lines whole
- **#11906**: sim: refuse --require-pdk-match with no expected PDK stamp before launch
- **#11909**: fix(extract): declare .GLOBAL only for substrate nets that are not ports
- **#11913**: sta, place-and-route: read netlists whose instances carry #(...) parameter overrides
- **#11920**: docs: boundary constraints reach the post-route SDF (#11545)
- **#11921**: feat(sim): list the fleet's per-hold reservation rows on --list-jobs (#11897)
- **#11922**: test(sim): read each launcher's state once in the stalled-client report
- **#11925**: feat(cmos_row): route row nets on the M1/M2 grid (#11300)

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides), and PRs marked `*(draft: not queued)*` are drafts the Champion queue skips.

- **#11027**: feat: warn when the P&R signal range goes below the platform minimum — closes #10008
- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] — closes #11114 *(held: champion critical-file hold)*
- **#11542**: fix(sim): charge a batch set's held slot per member and name the job a capacity-exhausted launch leaves (#11334) — closes #11334
- **#11637**: equiv: raise the replay compile budget on request; wrap the testbench for many-port designs — closes #11624
- **#11681**: erc(pnr): emit the substrate tie beside nwell_tap (#11661) — closes #11661
- **#11764**: sim batch: pin deck-list ngspice threads on a runner predating the implicit pin — closes #11748
- **#11801**: feat(gen): draw the PDK cmim top contact for sg13g2 cap_array — closes #11782
- **#11811**: fix(lvs): report two reference ports shorted on one layout net (#11759) — closes #11759
- **#11821**: fix(pnr): make the ASAP7 via-pad passes scale and let a request raise their 100k bound — closes #11779
- **#11823**: fix(gen): load IHP PCell libraries for sg13cmos5l and sg13g2 — closes #11790
- **#11847**: feat: try the sequential transition proof before induction on request — closes #11818
- **#11857**: fix(drc): disclose unchecked sg13cmos5l Act.d, Sal.b and OffGrid.Metal1 — closes #11846
- **#11860**: gen-compose: add rotate_90 and rotate_270 block orientations — closes #11831
- **#11870**: place-and-route --eco: report antenna state before and after the repair — closes #11829
- **#11873**: fix: pin lone ngspice workers on oversubscribed hosts — closes #11849
- **#11875**: test(sta): leave the loaded driver unannotated in the live collision fixture — closes #11867
- **#11885**: extract: name unread pin-label datatypes; keep the zero-label warning truthful — closes #11864
- **#11890**: test(lvs): pin gf180mcu series resistor chain pairing with a common bulk (#11871) — closes #11871
- **#11892**: sim: name the runner-resolved OSDI entries a submit neither stages nor checks — closes #11825
- **#11896**: blocks: list the twelve new public canary repos
- **#11899**: fix(layout-plan-execute): place mirrored and rotate_180 groups from their oriented bbox — closes #11844
- **#11901**: place-and-route: content hashes for the routed ODB and ECO outputs — closes #11872
- **#11912**: fix(equiv): check input copies by the descriptor read, not ancestor change times — closes #11850

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)* *(held)*
- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218 *(curated)* *(held)*
- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4) *(curated)*
- **#10377**: sky130 blocks draw rpm coincident with poly_rs (rpm.3: 648 violations across three committed layouts) *(curated)* *(held)*
- **#10610**: klt sim: sharded batch --resume never retries a shard in which no corner started, even after timeout_s or wall_clock_budget_s is raised *(curated)*
- **#10783**: Benchmark agents with and without klt on the same layout tasks *(curated)* *(held)*
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line *(curated)*
- **#10911**: klt equiv: inline (* blackbox *) module in sources is dropped or never compared, same as #10887 *(curated)*
- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped *(curated)*
- **#11162**: klt sim --backend batch: fixed 900 s launch-command timeout is not configurable and ignores --wait-for-capacity *(curated)*
- **#11250**: synthesize: no stable output for the elaborated (pre-mapping) design, for structural checks *(curated)* *(held)*
- **#11265**: SPEF export: the default lumped model writes its series resistance as dangling *RES stubs and joins every pin through a 0 ohm leg *(curated)*
- **#11300**: Route CMOS row nets on the M1/M2 grid *(curated)*
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration) *(curated)*
- **#11334**: klt sim: a batch set stops starting queued members after not_launched errors, and a capacity-exhausted request leaves its job pending *(curated)*
- **#11411**: Drop Python 3.10 and move to Pillow 13 *(curated)*
- **#11545**: place-and-route: the post-route SDF changed between 0.10.0 and 0.10.12 for an identical netlist, DEF, SPEF and OpenROAD build *(curated)*
- **#11574**: klt sim --resume: a shard-map entry left `launching` whose job never started (job.json, no status.json) is never re-launched; the member is waited out and abandoned *(curated)*
- **#11583**: klt pex: multi-top mode refuses --resume, --submit-only and --attach, so a refused batch leg cannot be recovered *(curated)*
- **#11624**: equiv: counterexample replay is lost on large netlists (fixed 30 s Icarus compile limit; Verilator fallback rejects the testbench) *(curated)*
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match *(curated)*
- **#11661**: klt erc --pnr-response: emit the substrate tie (well_complement_of the n-well) beside nwell_tap, not a hand-added entry *(curated)*
- **#11675**: klt sim: --list-jobs / --job-status cannot attribute a live batch job to the request that staged it *(curated)*
- **#11678**: klt sim batch: a shard launched by a capacity retry (--capacity-retries / --resume relaunch) writes no batch-receipt-<job>.json *(curated)*
- **#11689**: klt sim --backend batch --resume: a shard whose job exits non-zero after its units time out is marked collected and its errored units are never retried *(curated)*
- **#11723**: klt characterize: validate cell area, add cell_footprint, and check Liberty areas against LEF SIZE *(curated)*
- **#11734**: klt equiv: opaque_cut treats a Liberty buffer on a macro path as a wire *(curated)*
- **#11739**: klt equiv: no way to state an assumption on inputs, and X handling is not selectable *(curated)*
- **#11742**: equiv: no opt-in to treat an x on the gold side as don't-care *(curated)*
- **#11743**: place-and-route: the steps after the DEF→GDS merge are not narrated; on a 600k-polygon gf180mcuD stream the klt process ran 7 h 17 min on one thread after `gds_write finished` and never returned *(curated)*
- **#11748**: sim batch: a deck list with neither threads_per_worker nor ngspice_init set runs unpinned on a pre-#9908 runner (0.10.0 image) with no warning, and every unit times out *(curated)*
- **#11758**: signoff item 11: every gf180mcu place-and-route is ok_partial (Via1-Via4 LEF58_EOLENCLOSURE skipped), so a PnR citation can never pass *(curated)*
- **#11759**: klt lvs reports match when labelled nets are shorted in a device-free layout *(curated)*
- **#11761**: klt erc antenna: model protection diodes (or report diode presence per violating gate) *(curated)*
- **#11765**: drc: negative_control cannot override deck_vars/top, so a control with a different top cell name fails to run *(curated)* *(held)*
- **#11767**: Digital pipeline: FPGA-scale test vectors as a gate before synthesis *(curated)*
- **#11768**: Digital pipeline: workload efficiency figure against a named baseline, kept apart from full-chip claims *(curated)*
- **#11772**: klt sim --resume / --collect-partial re-reads every collected shard serially before launching new work, so session time grows with campaign progress *(curated)*
- **#11779**: place-and-route (asap7): via_pad_trim and its tip check are skipped on large blocks by a fixed 100000 via-placement cap with no override *(curated)*
- **#11782**: klt gen cap_array (sg13g2): top contact is one small via and landing, unlike the PDK cmim PCell *(curated)*
- **#11790**: gen --pdk-pcell: IHP PCell libraries do not load (cmos5l has no compat-shim entry; technology filter hides cmos5l and sg13g2) *(curated)*
- **#11792**: sg13cmos5l deck: no MOS-capacitor device class (sg13_moscap_n / sg13_moscap_p) *(curated)*
- **#11793**: klt sim: --wait-for-capacity fails a single-unit request that KLT_SIM_BACKEND=batch ran locally *(curated)*
- **#11794**: klt extract --parasitics: MoM capacitor metal is charged to substrate with no inter-layer shielding *(curated)*
- **#11804**: place-and-route: preserve feedthrough bindings so hierarchical designs can return a routed netlist *(curated)*
- **#11810**: functional-verification: Icarus transcript interleaves vvp stdout/stderr, splitting SDF diagnostic lines *(curated)*
- **#11813**: erc: --pnr-response writes a supply spec for sky130 only, so preset-supported IHP/gf180/asap7 blocks need a hand-written spec *(curated)* *(held)*
- **#11814**: erc: no antenna-ratio table for ihp-sg13cmos5l (--pdk is sky130 / ihp-sg13g2 / gf180mcu), so every antenna level is unchecked *(curated)*
- **#11815**: fill: no IHP preset (ihp-sg13g2 / ihp-sg13cmos5l), so a routed block's metal density cannot be closed without a hand-written rules file *(curated)*
- **#11816**: klt sim --attach refuses a --batch-set member's job with resume_fingerprint_mismatch when run against the member's own output directory *(curated)*
- **#11818**: equiv yosys-sequential: stage 1 time grows superlinearly with flop count; transition check that could decide the pair runs only after it *(curated)*
- **#11820**: sim: Monte Carlo report's coverage block grows with every sample and dominates the envelope *(curated)*
- **#11825**: sim batch: dry-run accepts runner-resolved $PDK_ROOT osdi_preload entries the image does not have *(curated)*
- **#11826**: klt sim: a deck-list request on --backend local does not export PDK_ROOT for $PDK_ROOT includes, though models.pdk is set *(curated)*
- **#11827**: pex: merged_pin_unresolved does not say why a pin was not promoted or how to fix it *(curated)*
- **#11829**: place-and-route --eco: no antenna check or repair, so inserted buffers leave antenna state unreported *(curated)*
- **#11831**: gen-compose: blocks[].orientation has no 90/270-degree rotation *(curated)*
- **#11832**: lvs: cap_cmomi w/l from the recognition marker can never equal the PCell's w/l, and klt compares them (upstream does not) *(curated)*
- **#11833**: place-and-route: no way to keep clock constraints while turning off timing-driven placement and repair *(curated)*
- **#11834**: place-and-route: post_route_spef cannot be used with a request.library custom cell library (no way to name the extract deck) *(curated)*
- **#11837**: place-and-route: macro_pg_pins contact check is 'unmeasured' for a macro whose LEF has FOREIGN *(curated)*
- **#11838**: pex: .GLOBAL vsubs beside a vsubs port makes the port connection a silent no-op in ngspice *(curated)*
- **#11841**: pex: a bare-poly net cannot be a --pins port on a merged runset leg *(curated)* *(held)*
- **#11844**: layout-plan-execute: mirrored and rotate_180 groups are placed from their un-oriented bbox and can overlap *(curated)*
- **#11846**: Disclose or check SG13CMOS5L Act.d, Sal.b and OffGrid.Metal1 in curated DRC *(curated)*
- **#11849**: sim: a single local unit keeps ambient num_threads, which can be ~100x slower on an oversubscribed host *(curated)*
- **#11850**: test flake: test_integration_clock_gate_equiv_refuses_a_changed_gated_clock fails on Tests (Python 3.10, shard 2/2) *(curated)*
- **#11852**: sim: --require-pdk-match with no client stamp should be refused before launch, not after the job runs *(curated)*
- **#11853**: sta: a clock_port that names no port in the design is accepted, and the run returns status ok with everything unclocked *(curated)*
- **#11854**: sta: cannot read a synthesize netlist whose black-box instances carry #(...) parameter overrides (STA-0171 syntax error) *(curated)*
- **#11855**: sta: report_paths takes many minutes per corner on a ~23k-instance netlist, so there is no practical way to get stages for each path group *(curated)*
- **#11856**: sta: clock_skew_ns is non-zero with an ideal clock that passes through a gate, and contradicts the path reports *(curated)*
- **#11858**: functional-verification options.sdf.timing_checks: negative setup/hold/recovery/removal limits are reported unevaluated (unsupported_form) *(curated)*
- **#11859**: functional-verification options.sdf entries all: sky130 specify models still give wrong output values with annotated: true (follow-up to #2364) *(curated)*
- **#11864**: extract: the sg13cmos5l deck reads no pin labels from klt place-and-route's own GDS by default, and the zero-label warning persists with --def-net-names *(curated)*
- **#11865**: sta: wildcard report_paths selectors spend tens of seconds per corner in resolution (get_property clocks before timing) *(curated)*
- **#11866**: test flake: test_parameter_probe_uses_the_header_revision_that_built_the_cut[replaced] fails on Tests (Python 3.10, shard 1/2) *(curated)*
- **#11867**: sta: live test for distinct ports sharing a reported name fails on main (annotation_complete is true, expected false) *(curated)*
- **#11871**: klt lvs (gf180mcu, subckt-call): combined series poly-resistor chains left unmatched where the native PDK deck matches *(curated)*
- **#11872**: place-and-route: post-route ODB output has no content_hash, so an --eco input cannot be bound to the producing run *(curated)*
- **#11877**: synthesize: preplacement_repair fails with STA-0171 on instances with #(...) parameter overrides *(curated)* *(held)*
- **#11880**: functional-verification timing_checks: an instance with escaped brackets in its name (ff\[0\]) fails the icarus build *(curated)*
- **#11883**: synthesize: latch_map cannot tie a cell pin the latch primitive lacks, so the netlist it writes fails its own open-input scan *(curated)*
- **#11884**: synthesize: an assign whose target nothing reads is counted as a reader of an undriven net, so dead aliases set has_critical *(curated)*
- **#11888**: klt lvs: an X instance named exactly XR in a subckt-call netlist loses its first terminal, and differently wired netlists report match *(curated)*
- **#11889**: klt lvs: a device.unmatched entry naming both devices does not say which terminal differs *(curated)*
- **#11891**: test flake: frozen-client timeout report lists an exited batch launcher as left over (_force_exit reads each pid's state twice) *(curated)*
- **#11897**: klt sim --list-jobs: list the fleet's per-hold reservation rows, and update the stranded-hold docs *(curated)*
- **#11898**: klt sim decks: the over-ceiling refusal does not name batch.job_timeout_s as a remedy *(curated)*
- **#11902**: klt sim deck lists (batch): report units[] rows can have null include_sha256 while unit.json has the hashes *(curated)*
- **#11903**: klt sim: a corner grades 'pass' when an optional measurement that carries limits is absent *(curated)*
- **#11907**: pex (merged runset route): a layer exactly repeating a metal leaves its nets with no parasitics *(curated)*
- **#11908**: pex (merged runset route): parallel units give ambiguous_device, so series R is not written to device terminals *(curated)*
- **#11910**: pex (merged runset route): runset resistor and capacitor terminals get no series R *(curated)*
- **#11911**: functional-verification (verilator): no way to drop cocotb's --public-flat-rw, which makes large gate netlists very slow to build *(curated)*
- **#11917**: place-and-route: tapcell gap pre-flight should check the masters the input netlist already instantiates *(curated)*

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
| Operator merge-risk holds | 1 |
| Very important | 0 |
| Important | 9 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 9 |
| In Progress (`loom:building`) | 66 |
| Held, no other bucket | 17 |
| PRs awaiting review | 35 |
| Approved PRs awaiting merge | 23 |
| Curated | 100 |
| Architect / Hermit proposals | 3 |
| Active epics | 3 |
<!-- guide:plan-body:end -->

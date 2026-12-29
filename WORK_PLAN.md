# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-28T04:11:23Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#10620**: fix(sim): retry wholly skipped batch shards after limits increase *(held: champion merge-risk hold: human evidence gate)*
- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] *(held: champion critical-file hold)*
- **#11449**: ci: cancel merge-group runs whose group left the queue *(held: champion merge-risk hold)*
- **#11471**: build: drop Python 3.10 and move to Pillow 13 *(held: champion merge-risk hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#10060**: klt mom: independent cross-check of the substrate eddy-current correction (#10057 phase 3)
- **#11181**: Merge queue stalled: no merge group gets loom/merge-authorization from the pinned App (no merges since 2026-12-25T00:02Z) *(held)*
- **#11412**: ci: cancel runs for merge-queue groups that no longer exist

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4) *(held)*
- **#10887**: klt equiv: false "equivalent" when a declared blackbox instance with unused outputs differs or is missing on one side
- **#10897**: lef-abstract expands a matched nonrectangular pin into undrawn metal
- **#10911**: klt equiv: inline (* blackbox *) module in sources is dropped or never compared, same as #10887 *(held)*
- **#11277**: klt sta: an input port with no input delay is not counted by constraint_completeness
- **#11292**: economy and layout-plan: report X/Y critical area-bounding chains and add DRC/LVS-verified subcell compaction *(held)*
- **#11293**: gen: heterogeneous CMOS shared-diffusion row generator (Euler-trail S/D chaining, aligned poly gates, grid routing) *(held)*
- **#11296**: Size heterogeneous diffusion strips and align common poly
- **#11297**: Build sky130 CMOS row wells, contacts, rails and taps *(held)*
- **#11298**: Extend complementary row geometry to gf180mcu *(held)*
- **#11300**: Route CMOS row nets on the M1/M2 grid *(held)*
- **#11301**: Honor exact CMOS boundary port slots and edge coordinates *(held)*
- **#11302**: Integrate CMOS row generation and verify the SPICE corpus *(held)*
- **#11307**: layout-plan and gen-compose: reroute and verify opt-in subcell compaction
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)
- **#11383**: functional-verification: entries: "interconnect" leaves gf180mcu specify placeholders in force, and an all-zero INTERCONNECT SDF is timing-empty without disclosure

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#11397**: klt gen: draw npc over every sky130 poly contact, then enforce licon.15 in the curated deck
- **#11654**: functional-verification options.sdf: the #11246 cond-path pass is O(cells x netlist) before the build (_locate rescans the scope per cell, _rewrite_source splices per edit)

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes — open PR #6122 (in review)
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude — open PR #10334 (in review)
- **#10610**: klt sim: sharded batch --resume never retries a shard in which no corner started, even after timeout_s or wall_clock_budget_s is raised — open PR #10620 (held)
- **#10887**: klt equiv: false "equivalent" when a declared blackbox instance with unused outputs differs or is missing on one side — open PR #10912 (changes requested)
- **#10897**: lef-abstract expands a matched nonrectangular pin into undrawn metal — open PR #10943 (in review)
- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped — open PR #11373 (held)
- **#11140**: ring-check: no way to accept a ring with a tie bar (two holes) or to assert that given devices are enclosed — open PR #11232 (in review)
- **#11175**: extract/pex: --resistance-graph gives no per-net progress and no per-net budget with a named fallback_reason — open PR #11234 (fix in progress)
- **#11185**: gf180mcu curated DRC: transcribe HRES.* and flag a high-sheet poly body with no Pplus on its heads — open PR #11231 (in review)
- **#11253**: klt sim --submit-only: a corner-split request ignores batch.max_concurrent_jobs (deck-list split refuses it) — open PR #11327 (fix in progress)
- **#11288**: klt sim: a run that ends in a top-level error envelope (batch_no_capacity) writes no --report-out file — open PR #11332 (fix in progress)

## In Progress

Issues currently being built (`loom:building`).

- **#5946**: klt signoff --attest --resolve: regenerate attestation records on merge conflict
- **#5947**: klt signoff --attest: migrate existing records to the per-file format fleet-wide
- **#10060**: klt mom: independent cross-check of the substrate eddy-current correction (#10057 phase 3)
- **#10258**: equiv: Yosys scripts embed unquoted paths (space splits, ';' injects a command)
- **#10270**: equiv: a synchronous-reset FSM cannot reach equivalent through fsm_encoding
- **#10430**: klt sim: corners.variants[].sources still accepts NaN/Infinity (follow-up to #10405)
- **#10591**: klt sim --submit-only: a corner receipt write failure lets --resume launch a second paid job
- **#10619**: klt netlist: a drawing record short of number fields in a .sym takes the next line with it, and that pin is lost with the run reporting generated
- **#10657**: sim: make the remaining include lookups follow the shared ngspice search resolver
- **#10676**: extract: tie selected device fingers into a named rail-measurement port before solving
- **#10677**: extract: export the declared-port resistor network as a standalone SPICE subcircuit
- **#10968**: klt sim --portable-paths: kept-artifact paths and include errors stay absolute in local reports
- **#11010**: klt sim --backend batch --resume pays for new jobs when one finished shard's output download fails and a sibling's succeeds
- **#11034**: fix(sim): batch-complete.json can name the resuming request for corners of an earlier one
- **#11049**: klt fill --rules: fill size as a range or an ordered list of sizes
- **#11051**: klt fill --rules: per-limit density windows with a step, exempt regions and a summed-layer minimum
- **#11053**: klt fill --rules: pattern unit of shapes on several fill layers placed as one tile
- **#11147**: lvs: no option to omit net_correspondence, which dominates the size of a matching report on a routed block
- **#11198**: klt sta: no worst-N path query for a selection, and stage tables carry no fanout, capacitance or slew
- **#11227**: klt equiv yosys-sequential: registers merged on one side only leave the register map ambiguous
- **#11264**: sim: warn before submitting a '>=' engine_version pin to a runner image whose klt predates the form
- **#11265**: SPEF export: the default lumped model writes its series resistance as dangling *RES stubs and joins every pin through a 0 ohm leg
- **#11277**: klt sta: an input port with no input delay is not counted by constraint_completeness
- **#11296**: Size heterogeneous diffusion strips and align common poly
- **#11307**: layout-plan and gen-compose: reroute and verify opt-in subcell compaction
- **#11309**: gf180mcu curated DRC: transcribe the Metal1 end-of-line and butted-diffusion contact rules (CO.6a, CO.6b, CO.5a/b)
- **#11334**: klt sim: a batch set stops starting queued members after not_launched errors, and a capacity-exhausted request leaves its job pending
- **#11352**: klt sim --wait-for-capacity: 10-minute backoff cap lets newer requests overtake long-waiting ones on a capacity-refusing fleet
- **#11383**: functional-verification: entries: "interconnect" leaves gf180mcu specify placeholders in force, and an all-zero INTERCONNECT SDF is timing-empty without disclosure
- **#11395**: klt sim: no way to re-grade an archived report after a measurement's on_unreached policy changes
- **#11411**: Drop Python 3.10 and move to Pillow 13
- **#11412**: ci: cancel runs for merge-queue groups that no longer exist
- **#11513**: signoff: runset source census misreads the IHP metal resistor controls' \ separator and $[model] wrapper as other classes
- **#11529**: parasitics file: no conductor below the first metal, so gate-to-contact coupling cannot be declared
- **#11555**: klt sim: a pre-#8390 Monte Carlo shard map can be neither resumed nor attached on a current client, and the only recovery re-bills every finished draw
- **#11563**: klt equiv: yosys-sequential counterexample that only the zero initial state shows is not reproduced from x, so a real change on a design with a reset ends inconclusive
- **#11567**: [Epic #11333] Phase 2a: klt chip I/O library description, loader and library checks
- **#11569**: signoff item 11: no way to cite the PDN facts of a layout routed by a foreign OpenROAD flow (place-and-route envelope only from klt place-and-route)
- **#11572**: place-and-route --backend batch: a crashed stage or a job ended at its ceiling returns no stage log, so the failure cannot be diagnosed from the job
- **#11576**: klt sim batch: a split run's report does not say which job ran a corner once the shard map is replaced
- **#11577**: signoff: a pex citation whose layout re-hashes and matches renders 'input: not re-hashed' when its schematic-side inputs are unverifiable
- **#11581**: klt sim: a sharded run with a worker-resolved include can never resume or attach its shard map (fingerprint carries a per-process nonce); a shard job-id attach without the map fails unhelpfully
- **#11583**: klt pex: multi-top mode refuses --resume, --submit-only and --attach, so a refused batch leg cannot be recovered
- **#11618**: klt sta counts supply nets and loadless input ports against SPEF completeness
- **#11624**: equiv: counterexample replay is lost on large netlists (fixed 30 s Icarus compile limit; Verilator fallback rejects the testbench)
- **#11627**: klt characterize: setup/hold fails when the constraint deck's operating point needs a DC homotopy
- **#11629**: sim: a batch deck-list report does not identify the worker's ngspice binary (no simulator.binary_sha256, no environment.engine_build), unlike a corner report
- **#11632**: CI flake: Python 3.12 hosted runner disconnects during pytest (shard 1/2)
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match
- **#11636**: test flake: fraction-timeout deck resume test times out its stub simulator at 0.5 s (ejected #11582 from the merge queue)
- **#11639**: klt equiv: cut more than one opaque instance in one proof (opaque_cut takes only one)
- **#11644**: place-and-route: m4_grid_repair does not finish on a large ASAP7 block; per-target work scales with the whole M4 layer
- **#11647**: lvs: after extract_layout finishes, the gate-level-verilog compare emits no progress and did not finish in 6 h on a ~1.6M-instance abstracted-cell layout; no checkpoint to resume from

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#6122**: feat(lvs): name pipeline stages in native-crash tracebacks (#5630)
- **#10334**: feat(sim): warn on models the PDK variant's options exclude
- **#10943**: fix(lef-abstract): emit matched non-rectangular pins as drawn metal
- **#11231**: feat(drc): check gf180mcu high-sheet poly resistor rules
- **#11232**: feat(ring-check): accept tie-bar rings and assert that boxes are enclosed
- **#11440**: feat(fill): place a pattern unit of shapes on several fill layers as one tile (#11053)
- **#11465**: fix(functional-verification): disclose model specify delays under entries "interconnect" and count INTERCONNECT delays (#11383)
- **#11499**: klt fill --rules: fill size as an ordered list of rectangles
- **#11512**: feat(fill): per-limit windows with a step, exempt regions and a summed minimum in --rules
- **#11547**: mom: cross-check the eddy-current correction against a geode-fem FEM oracle (#10060) *(held)*
- **#11550**: feat(sta): worst-N paths of a selection with fanout, cap and slew per stage
- **#11588**: fix(pex): let --resume, --submit-only and --attach through with two or more --top
- **#11600**: feat(sim-reassess): re-grade an archived report after an on_unreached policy change
- **#11607**: layout-plan and gen-compose: reroute and verify opt-in subcell compaction (#11307)
- **#11617**: fix(signoff): state a pex citation's layout verdict beside its schematic-side inputs (#11577)
- **#11640**: fix(sta): exempt supply nets and loadless input ports from SPEF completeness
- **#11642**: ci: end the test matrix's pytest step at a deadline that reports what was still running
- **#11643**: sim(decks): name the worker's ngspice binary on a batch deck-list report (#11629)
- **#11649**: fix(sim): hold a shard whose output download fails on --resume (#11010)
- **#11650**: extract: tie selected device terminals into a named resistance port
- **#11652**: feat: add klt chip check to load and verify a klt.io_library/1 description
- **#11655**: feat(extract): export the declared-port resistor network as a standalone SPICE subcircuit

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#10620**: fix(sim): retry wholly skipped batch shards after limits increase — closes #10610 *(held: champion merge-risk hold: human evidence gate)*
- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] — closes #11114 *(held: champion critical-file hold)*
- **#11449**: ci: cancel merge-group runs whose group left the queue — closes #11412 *(held: champion merge-risk hold)*
- **#11464**: fix(sim): refuse non-finite numbers in variant corner sources — closes #10430
- **#11471**: build: drop Python 3.10 and move to Pillow 13 — closes #11411 *(held: champion merge-risk hold)*
- **#11523**: fix(extract): drop the lumped SPEF's dangling star-leg *RES stubs (#11265) — closes #11265
- **#11526**: fix(netlist): fail on a short drawing record in a symbol file that takes a pin with it — closes #10619
- **#11589**: feat(cmos_row): size diffusion strips and align paired gate columns — closes #11296
- **#11590**: parasitics file: gate-to-contact coupling and conductors below metals[0] (#11529) — closes #11529
- **#11594**: fix(lvs): read the IHP metal resistor card spellings as the runset does in the source census — closes #11513
- **#11603**: fix(sim): omit request_sha256 from a completion record for polled running shards — closes #11034
- **#11616**: feat(sta): report input ports without an arrival in constraint_completeness (#11277) — closes #11277
- **#11621**: fix(place-and-route): keep a failed batch job's stage files and a crash's whole stack trace — closes #11572
- **#11638**: test(sim): give the fractional deck-resume timeout the stub's headroom — closes #11636
- **#11645**: characterize: keep setup/hold probe decks readable past a DC homotopy — closes #11627

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5946**: klt signoff --attest --resolve: regenerate attestation records on merge conflict *(curated)*
- **#5947**: klt signoff --attest: migrate existing records to the per-file format fleet-wide *(curated)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)* *(held)*
- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218 *(curated)* *(held)*
- **#10060**: klt mom: independent cross-check of the substrate eddy-current correction (#10057 phase 3) *(curated)*
- **#10258**: equiv: Yosys scripts embed unquoted paths (space splits, ';' injects a command) *(curated)*
- **#10270**: equiv: a synchronous-reset FSM cannot reach equivalent through fsm_encoding *(curated)*
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude *(curated)*
- **#10377**: sky130 blocks draw rpm coincident with poly_rs (rpm.3: 648 violations across three committed layouts) *(curated)* *(held)*
- **#10430**: klt sim: corners.variants[].sources still accepts NaN/Infinity (follow-up to #10405) *(curated)*
- **#10591**: klt sim --submit-only: a corner receipt write failure lets --resume launch a second paid job *(curated)*
- **#10610**: klt sim: sharded batch --resume never retries a shard in which no corner started, even after timeout_s or wall_clock_budget_s is raised *(curated)*
- **#10619**: klt netlist: a drawing record short of number fields in a .sym takes the next line with it, and that pin is lost with the run reporting generated *(curated)*
- **#10657**: sim: make the remaining include lookups follow the shared ngspice search resolver *(curated)*
- **#10676**: extract: tie selected device fingers into a named rail-measurement port before solving *(curated)*
- **#10677**: extract: export the declared-port resistor network as a standalone SPICE subcircuit *(curated)*
- **#10783**: Benchmark agents with and without klt on the same layout tasks *(curated)* *(held)*
- **#10788**: klt netlist --backend batch: the payload drops every warnings entry of the runner's report *(curated)*
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line *(curated)*
- **#10887**: klt equiv: false "equivalent" when a declared blackbox instance with unused outputs differs or is missing on one side *(curated)*
- **#10897**: lef-abstract expands a matched nonrectangular pin into undrawn metal *(curated)*
- **#10968**: klt sim --portable-paths: kept-artifact paths and include errors stay absolute in local reports *(curated)*
- **#11010**: klt sim --backend batch --resume pays for new jobs when one finished shard's output download fails and a sibling's succeeds *(curated)*
- **#11034**: fix(sim): batch-complete.json can name the resuming request for corners of an earlier one *(curated)*
- **#11049**: klt fill --rules: fill size as a range or an ordered list of sizes *(curated)*
- **#11051**: klt fill --rules: per-limit density windows with a step, exempt regions and a summed-layer minimum *(curated)*
- **#11053**: klt fill --rules: pattern unit of shapes on several fill layers placed as one tile *(curated)*
- **#11055**: klt sim --list-jobs: separate waiting launches from other vCPU reservations (finished jobs' holds need a fleet fix) *(curated)* *(held)*
- **#11109**: klt yield count entries do not work with the published klt-yield-native 0.1.0 wheel *(curated)* *(held)*
- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped *(curated)*
- **#11140**: ring-check: no way to accept a ring with a tie bar (two holes) or to assert that given devices are enclosed *(curated)*
- **#11147**: lvs: no option to omit net_correspondence, which dominates the size of a matching report on a routed block *(curated)*
- **#11162**: klt sim --backend batch: fixed 900 s launch-command timeout is not configurable and ignores --wait-for-capacity *(curated)*
- **#11175**: extract/pex: --resistance-graph gives no per-net progress and no per-net budget with a named fallback_reason *(curated)*
- **#11185**: gf180mcu curated DRC: transcribe HRES.* and flag a high-sheet poly body with no Pplus on its heads *(curated)*
- **#11198**: klt sta: no worst-N path query for a selection, and stage tables carry no fanout, capacitance or slew *(curated)*
- **#11227**: klt equiv yosys-sequential: registers merged on one side only leave the register map ambiguous *(curated)*
- **#11250**: synthesize: no stable output for the elaborated (pre-mapping) design, for structural checks *(curated)* *(held)*
- **#11253**: klt sim --submit-only: a corner-split request ignores batch.max_concurrent_jobs (deck-list split refuses it) *(curated)*
- **#11264**: sim: warn before submitting a '>=' engine_version pin to a runner image whose klt predates the form *(curated)*
- **#11265**: SPEF export: the default lumped model writes its series resistance as dangling *RES stubs and joins every pin through a 0 ohm leg *(curated)*
- **#11277**: klt sta: an input port with no input delay is not counted by constraint_completeness *(curated)*
- **#11288**: klt sim: a run that ends in a top-level error envelope (batch_no_capacity) writes no --report-out file *(curated)*
- **#11296**: Size heterogeneous diffusion strips and align common poly *(curated)*
- **#11307**: layout-plan and gen-compose: reroute and verify opt-in subcell compaction *(curated)*
- **#11309**: gf180mcu curated DRC: transcribe the Metal1 end-of-line and butted-diffusion contact rules (CO.6a, CO.6b, CO.5a/b) *(curated)*
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration) *(curated)*
- **#11334**: klt sim: a batch set stops starting queued members after not_launched errors, and a capacity-exhausted request leaves its job pending *(curated)*
- **#11352**: klt sim --wait-for-capacity: 10-minute backoff cap lets newer requests overtake long-waiting ones on a capacity-refusing fleet *(curated)*
- **#11383**: functional-verification: entries: "interconnect" leaves gf180mcu specify placeholders in force, and an all-zero INTERCONNECT SDF is timing-empty without disclosure *(curated)*
- **#11395**: klt sim: no way to re-grade an archived report after a measurement's on_unreached policy changes *(curated)*
- **#11397**: klt gen: draw npc over every sky130 poly contact, then enforce licon.15 in the curated deck *(curated)*
- **#11404**: klt sim --dry-run: refused under KLT_SIM_BACKEND=batch for monte_carlo.instances requests, so a dry run's verdict depends on the ambient backend *(curated)* *(held)*
- **#11411**: Drop Python 3.10 and move to Pillow 13 *(curated)*
- **#11412**: ci: cancel runs for merge-queue groups that no longer exist *(curated)*
- **#11513**: signoff: runset source census misreads the IHP metal resistor controls' \ separator and $[model] wrapper as other classes *(curated)*
- **#11529**: parasitics file: no conductor below the first metal, so gate-to-contact coupling cannot be declared *(curated)*
- **#11545**: place-and-route: the post-route SDF changed between 0.10.0 and 0.10.12 for an identical netlist, DEF, SPEF and OpenROAD build *(curated)* *(held)*
- **#11555**: klt sim: a pre-#8390 Monte Carlo shard map can be neither resumed nor attached on a current client, and the only recovery re-bills every finished draw *(curated)*
- **#11563**: klt equiv: yosys-sequential counterexample that only the zero initial state shows is not reproduced from x, so a real change on a design with a reset ends inconclusive *(curated)*
- **#11569**: signoff item 11: no way to cite the PDN facts of a layout routed by a foreign OpenROAD flow (place-and-route envelope only from klt place-and-route) *(curated)*
- **#11572**: place-and-route --backend batch: a crashed stage or a job ended at its ceiling returns no stage log, so the failure cannot be diagnosed from the job *(curated)*
- **#11574**: klt sim --resume: a shard-map entry left `launching` whose job never started (job.json, no status.json) is never re-launched; the member is waited out and abandoned *(curated)*
- **#11576**: klt sim batch: a split run's report does not say which job ran a corner once the shard map is replaced *(curated)*
- **#11577**: signoff: a pex citation whose layout re-hashes and matches renders 'input: not re-hashed' when its schematic-side inputs are unverifiable *(curated)*
- **#11581**: klt sim: a sharded run with a worker-resolved include can never resume or attach its shard map (fingerprint carries a per-process nonce); a shard job-id attach without the map fails unhelpfully *(curated)*
- **#11583**: klt pex: multi-top mode refuses --resume, --submit-only and --attach, so a refused batch leg cannot be recovered *(curated)*
- **#11618**: klt sta counts supply nets and loadless input ports against SPEF completeness *(curated)*
- **#11624**: equiv: counterexample replay is lost on large netlists (fixed 30 s Icarus compile limit; Verilator fallback rejects the testbench) *(curated)*
- **#11627**: klt characterize: setup/hold fails when the constraint deck's operating point needs a DC homotopy *(curated)*
- **#11629**: sim: a batch deck-list report does not identify the worker's ngspice binary (no simulator.binary_sha256, no environment.engine_build), unlike a corner report *(curated)*
- **#11632**: CI flake: Python 3.12 hosted runner disconnects during pytest (shard 1/2) *(curated)*
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match *(curated)*
- **#11634**: macros: blackbox stub does not escape ports named with Verilog reserved words *(curated)*
- **#11636**: test flake: fraction-timeout deck resume test times out its stub simulator at 0.5 s (ejected #11582 from the merge queue) *(curated)*
- **#11639**: klt equiv: cut more than one opaque instance in one proof (opaque_cut takes only one) *(curated)*
- **#11644**: place-and-route: m4_grid_repair does not finish on a large ASAP7 block; per-target work scales with the whole M4 layer *(curated)*
- **#11651**: substrate_eddy FEM driver: non-finite domain extents loop forever in meshing (#10060) *(curated)* *(held)*
- **#11653**: functional-verification options.sdf: the #11246 cond-path wrapper refuses an instance whose only non-plain character is an escaped `/`, so COND-only cells in a flattened netlist still block the run *(curated)*
- **#11654**: functional-verification options.sdf: the #11246 cond-path pass is O(cells x netlist) before the build (_locate rescans the scope per cell, _rewrite_source splices per edit) *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#11568**: [Epic #11333] Phase 2b: klt chip ring, pad-ring generator writing GDS, DEF and netlist *(architect)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 4 |
| Very important | 3 |
| Important | 17 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 2 |
| In Progress (`loom:building`) | 53 |
| Held, no other bucket | 21 |
| PRs awaiting review | 22 |
| Approved PRs awaiting merge | 15 |
| Curated | 85 |
| Architect / Hermit proposals | 2 |
| Active epics | 3 |
<!-- guide:plan-body:end -->

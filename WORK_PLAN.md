# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-27T08:14:10Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#10620**: fix(sim): retry wholly skipped batch shards after limits increase *(held: champion merge-risk hold: human evidence gate)*
- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] *(held: champion critical-file hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#11181**: Merge queue stalled: no merge group gets loom/merge-authorization from the pinned App (no merges since 2026-12-25T00:02Z) *(held)*
- **#11412**: ci: cancel runs for merge-queue groups that no longer exist

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#10060**: klt mom: substrate eddy-current loss and frequency-dependent inductance (#10057 phase 3)
- **#10547**: klt netlist: a symbol that loads empty (failed generator, empty .sym) or a missing child schematic gives a wrong netlist and exit 0
- **#10586**: klt netlist: a drawing or text record short of number fields and with no {...} takes the next line with it, and that instance is lost with the run reporting generated
- **#10636**: sim: off-host staging searches a symlinked .lib file's own directory, where ngspice searches the real file's, and can ship a different model file
- **#10887**: klt equiv: false "equivalent" when a declared blackbox instance with unused outputs differs or is missing on one side
- **#10897**: lef-abstract expands a matched nonrectangular pin into undrawn metal
- **#10902**: klt lef-abstract --obs-mode coarse: a higher routing layer's bounding rectangle covers the pins below it, and the run reports clean
- **#10903**: equiv: --resume adopts an old verdict after an included or $readmemb file, or the source order, changes
- **#10911**: klt equiv: inline (* blackbox *) module in sources is dropped or never compared, same as #10887 *(held)*
- **#11112**: klt lvs --check: "status: match" is the check's own consistency verdict, so a committed mismatch report verifies as "status: match" and its verdict is never printed in text mode
- **#11290**: place-and-route: emit per-sweep_corners Liberty timing models from one routed physical block's SPEF (follow-on to #11141)
- **#11292**: economy and layout-plan: report X/Y critical area-bounding chains and add DRC/LVS-verified subcell compaction *(held)*
- **#11293**: gen: heterogeneous CMOS shared-diffusion row generator (Euler-trail S/D chaining, aligned poly gates, grid routing) *(held)*
- **#11295**: Plan minimum-break complementary diffusion trails
- **#11296**: Size heterogeneous diffusion strips and align common poly *(held)*
- **#11297**: Build sky130 CMOS row wells, contacts, rails and taps *(held)*
- **#11298**: Extend complementary row geometry to gf180mcu *(held)*
- **#11299**: Derive legal M1/M2 row tracks and obstacle clearances
- **#11300**: Route CMOS row nets on the M1/M2 grid *(held)*
- **#11301**: Honor exact CMOS boundary port slots and edge coordinates *(held)*
- **#11302**: Integrate CMOS row generation and verify the SPICE corpus *(held)*
- **#11305**: economy: attribute X/Y tight bounds to critical instance chains
- **#11307**: layout-plan and gen-compose: reroute and verify opt-in subcell compaction *(held)*
- **#11310**: place-and-route: add built-in library defaults and power.preset for sg13cmos5l_stdcell (ihp-sg13cmos5l)
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)
- **#11363**: place-and-route: a missing violation-report marker block is counted as 0 violations (count_violations), unlike the antenna count
- **#11382**: [Epic #11333] Design note: chip assembly request schema, I/O library description and reuse plan
- **#11383**: functional-verification: entries: "interconnect" leaves gf180mcu specify placeholders in force, and an all-zero INTERCONNECT SDF is timing-empty without disclosure
- **#11398**: klt sim: later .options cards override swept solver tolerances

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#10060**: klt mom: substrate eddy-current loss and frequency-dependent inductance (#10057 phase 3)
- **#10534**: klt rescale silently changes wide rectangles in OASIS output
- **#10694**: extract: --resistance-graph overstates resistance where a narrow wire opens into wide metal
- **#10739**: pex: write separate pins for labels on square pads once #10695 and #10735 are merged
- **#10753**: klt route, clip and gen-compose: a .mag output name can rewrite or empty existing Magic files
- **#10799**: signoff: a warning from a passing klt netlist --check is dropped, so a netlist with possibly wrong pin order passes without a word
- **#10811**: klt pex: a sharded leg that hits the poll timeout or a Spot interruption is not listed in unfinished[]
- **#10875**: klt extract: a --label-layer role holding control characters prints raw in the text error, so it can forge a line
- **#10948**: klt equiv: yosys-sequential counterexample replay changes the data inputs in the same time step as the clock edge, so a genuine counterexample is reported inconclusive
- **#10949**: klt synthesize: a (* whitebox *) module's instances stay in the netlist but its definition is dropped, so --verify-equivalence fails to elaborate
- **#10968**: klt sim --portable-paths: kept-artifact paths and include errors stay absolute in local reports
- **#10997**: feat(drc): decide and record whether sky130 discloses published hvntm.6b and hvntm.10
- **#10998**: sim: a batch run outstanding only on worker skips does not report resumable
- **#11003**: extract --abstract-cells: a mixed-layer LEF substrate pin (sky130 tap_1 VNB on pwell+li1) is still probed, so power_connectivity can stay mismatch on a block with tap cells after #10972
- **#11014**: klt place-and-route: accept a per-clock duty cycle in constraints.clocks
- **#11016**: pex: a gate net with two pin labels is not split, because the split path skips the isolated-face step
- **#11034**: fix(sim): batch-complete.json can name the resuming request for corners of an earlier one
- **#11035**: signoff: docs should warn that a scoring command's argv reaches committed tier reports
- **#11043**: drc: a $VAR after a leading $PDK_ROOT/ in a request's deck_file is no longer expanded
- **#11046**: docs(extract): step-2 cross-reference says a substrate-layer PORT is "never probed" — true of a whole-substrate PIN, not of a mixed pin's substrate box
- **#11049**: klt fill --rules: fill size as a range or an ordered list of sizes
- **#11050**: klt fill --rules: per-marker keep-out distance and per-layer neighbour spacing
- **#11051**: klt fill --rules: per-limit density windows with a step, exempt regions and a summed-layer minimum
- **#11052**: klt fill --rules: split one drawing layer's fill over two fill layers
- **#11053**: klt fill --rules: pattern unit of shapes on several fill layers placed as one tile
- **#11066**: klt fill --rules cannot place a fill via only where fill on the levels above and below encloses it
- **#11068**: signoff: nothing pins docs/cli/signoff.md's redaction digest recipe to `field_digest`
- **#11071**: site: inlineMarkdown's href sanitizer — the module's only XSS control — has no regression test
- **#11073**: site: DetailPage now auto-downloads up to 17.6 MiB of GDS on page load (64 pages)
- **#11078**: klt mom: the eddy kernel's lossless-endpoint precondition is documented, not enforced
- **#11086**: functional-verification: four more text error values print raw (request pdk.root, options.includes, options.sdf.file, mutation proposal fields)
- **#11112**: klt lvs --check: "status: match" is the check's own consistency verdict, so a committed mismatch report verifies as "status: match" and its verdict is never printed in text mode
- **#11147**: lvs: no option to omit net_correspondence, which dominates the size of a matching report on a routed block
- **#11190**: socket-check conductor_only and lef-abstract search different layer sets
- **#11198**: klt sta: no worst-N path query for a selection, and stage tables carry no fanout, capacitance or slew
- **#11211**: place-and-route: merged GDS is written at 0.0005 um dbu, so the gf180mcu native deck's DBU rule fails
- **#11218**: klt equiv yosys-sequential: '/' hierarchy separator in a flat netlist leaves submodule registers unpaired
- **#11223**: place-and-route: the macro-Liberty transition-table pre-flight does not see output pins declared inside a bus()/bundle() group, so an SRAM macro's delay-only arc still reaches OpenROAD
- **#11227**: klt equiv yosys-sequential: registers merged on one side only leave the register map ambiguous
- **#11233**: lvs: substrate-pin bulk-net check may collapse disjoint same-named nets the way power_connectivity did (#11196)
- **#11243**: klt extract --check: an unverifiable input hash does not say how to supply the layout
- **#11246**: functional-verification options.sdf: ASAP7 XOR2xp5 cannot be annotated from a write_sdf file that has only COND IOPATHs
- **#11247**: klt signoff: untracked attestation inventory grades unverifiable_provenance with no stated cause
- **#11248**: curated sky130 DRC: opt-in hierarchical execution for the slow spacing rules
- **#11251**: klt sim --attach (corner grid): the published-runner version check still runs, so an enforce-mode mismatch refuses to collect an already-submitted job
- **#11252**: equiv: an 'equivalent' report does not list what was compared, or a hash per input file
- **#11260**: klt lvs: composite reference's power-only prune scoping has no regression test
- **#11263**: lvs: derived gate-level power match does not say whether hard-macro supply pins were graded
- **#11264**: sim: warn before submitting a '>=' engine_version pin to a runner image whose klt predates the form
- **#11265**: SPEF export: the default lumped model writes its series resistance as dangling *RES stubs and joins every pin through a 0 ohm leg
- **#11267**: lvs: a MOS class's secondary parameters (AS, AD, PS, PD) are listed as not compared but raise no device.geometry_not_compared warning, while a resistor's secondary A and P do
- **#11271**: klt sim: a capture-only DC sweep that recovers via gmin stepping still grades error (AC case is downgraded)
- **#11273**: klt extract: the sky130 deck has no interconnect (R/C) corners, only nominal
- **#11275**: docs: state that vp() in .meas ac returns radians, and how to get degrees
- **#11277**: klt sta: an input port with no input delay is not counted by constraint_completeness
- **#11278**: klt sta: electrical_checks reads 'checked, 0 violations' when the library declares no limit
- **#11280**: klt sta: per-corner values for input_delays / output_delays
- **#11290**: place-and-route: emit per-sweep_corners Liberty timing models from one routed physical block's SPEF (follow-on to #11141)
- **#11295**: Plan minimum-break complementary diffusion trails
- **#11299**: Derive legal M1/M2 row tracks and obstacle clearances
- **#11303**: place-and-route: report and contain buffers inserted outside a placement fence
- **#11304**: klt synthesize: purge unused liberty blackboxes from the elaborated design (follow-up to #11250)
- **#11305**: economy: attribute X/Y tight bounds to critical instance chains
- **#11308**: gf180mcu curated DRC: transcribe CO.7, the COMP contact to gate Poly2 spacing rule
- **#11310**: place-and-route: add built-in library defaults and power.preset for sg13cmos5l_stdcell (ihp-sg13cmos5l)
- **#11331**: klt sim: diagnose unresolved options.save_vectors entries in waveform capture
- **#11334**: klt sim: a batch set stops starting queued members after not_launched errors, and a capacity-exhausted request leaves its job pending
- **#11337**: klt signoff: the deck_drift disclosure makes the --manifest render host-dependent for a klayout-engine report whose deck is an absolute path from the producing host
- **#11341**: klt sim doc: the split-report note says environment.remote becomes a fleet[] array; it stays an object that gains fleet[]
- **#11347**: klt sim: a transient longer than the fleet's whole-job ceiling cannot be run in pieces (no state hand-off between jobs)
- **#11350**: place-and-route: macro_pin_tracks misreads pins on a routing layer whose name contains brackets
- **#11351**: klt sta: caller-supplied SPEF stalls on a large DEF design during pre-read_spef name correlation
- **#11352**: klt sim --wait-for-capacity: 10-minute backoff cap lets newer requests overtake long-waiting ones on a capacity-refusing fleet
- **#11359**: sim batch: surface the last observed ngspice progress on a deck timeout
- **#11363**: place-and-route: a missing violation-report marker block is counted as 0 violations (count_violations), unlike the antenna count
- **#11364**: place-and-route: no incremental post-route repair entry point, so fixing measured violators needs a full re-run
- **#11366**: place-and-route: antenna repair follows the LEF diffusion credit, not the signoff deck's; no request field to add protection the router's model does not require
- **#11382**: [Epic #11333] Design note: chip assembly request schema, I/O library description and reuse plan
- **#11383**: functional-verification: entries: "interconnect" leaves gf180mcu specify placeholders in force, and an all-zero INTERCONNECT SDF is timing-empty without disclosure
- **#11395**: klt sim: no way to re-grade an archived report after a measurement's on_unreached policy changes
- **#11398**: klt sim: later .options cards override swept solver tolerances
- **#11399**: klt sim: a 600 s capacity wait makes about five launch attempts, so a waiting shard rarely wins an admission on an oversubscribed fleet
- **#11400**: sim batch: the deck-list thread pin (#9908) is not a required runner feature, so an older fleet runner runs deck lists unpinned and the report still says runner_compatibility: match
- **#11401**: place-and-route: --resume cannot skip or continue a killed post_route_spef pass, and dropping the flag invalidates every stage record
- **#11402**: place-and-route: under --format json the tap-cell-gap pre-flight warning is missing from the failure, so a DPL-0701 place failure carries no hint
- **#11403**: klt sim (batch): environment.remote has two shapes, the job record for a single-job request and a shard-run record with a fleet list for a sharded one
- **#11404**: klt sim --dry-run: refused under KLT_SIM_BACKEND=batch for monte_carlo.instances requests, so a dry run's verdict depends on the ambient backend
- **#11407**: klt sim --batch-set: a member report written while three of its four shards were still pending describes the fleet-run units as local-parallel (klt_version 0.10.0, no environment.remote)
- **#11411**: Drop Python 3.10 and move to Pillow 13
- **#11412**: ci: cancel runs for merge-queue groups that no longer exist
- **#11414**: pdk asap7-models: one transient HTTP error fails the whole fetch (no retry or backoff) and discards the models already verified in that attempt
- **#11416**: klt synthesize: warn when a top-level tri-state drive may lose its output enable
- **#11420**: klt drc --backend batch: an unset timeout_s leaves the runner's deck at the local 300 s default, so a large-layout job dies after five minutes with local-only advice
- **#11421**: klt drc --backend batch: request semantics that depend on the client klt version are not checked against the runner klt before submit (sky130A feol=true selected different decks on each side)

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes — open PR #6122 (held)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #10938 (in review)
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv — open PR #10233 (in review)
- **#10288**: sim: netlist_overrides.subckt closure copy resolves nested relative includes beside the carrier, not as ngspice does — open PR #10618 (approved)
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude — open PR #10334 (in review)
- **#10366**: sky130 curated deck: enforce li.5 / licon.7 / m1.5 two-adjacent-edges enclosures and fix the diff/tap x.2c-everywhere angle limit — open PR #10413 (in review)
- **#10464**: sim: deck-list staging resolves nested relative includes beside the carrier, not in ngspice's search order — open PR #10645 (in review)
- **#10547**: klt netlist: a symbol that loads empty (failed generator, empty .sym) or a missing child schematic gives a wrong netlist and exit 0 — open PR #10611 (approved)
- **#10586**: klt netlist: a drawing or text record short of number fields and with no {...} takes the next line with it, and that instance is lost with the run reporting generated — open PR #10615 (in review)
- **#10605**: klt sim --backend batch --resume pays for a second job when the job.json read is throttled — open PR #10614 (fix in progress)
- **#10610**: klt sim: sharded batch --resume never retries a shard in which no corner started, even after timeout_s or wall_clock_budget_s is raised — open PR #10620 (held)
- **#10632**: klt sim batch --resume mixes corners from two versions of a worker-resolved .lib without saying so — open PR #10646 (fix in progress)
- **#10636**: sim: off-host staging searches a symlinked .lib file's own directory, where ngspice searches the real file's, and can ship a different model file — open PR #10701 (approved)
- **#10640**: sim: off-host stager skips nested libraries when a .lib section name is quoted — open PR #11054 (approved)
- **#10665**: klt sim batch: a client-side launch timeout reports failure for a job that launched and ran — open PR #10673 (fix in progress)
- **#10669**: klt sim deck list on batch: --resume pays for another job on every call while the first one is still running — open PR #10683 (in review)
- **#10675**: extract: measure resistance between named box or cell-edge ports on a rail — open PR #10688 (approved)
- **#10716**: klt erc: a metal erc.supply_short finding has no location (bbox, layer and islands are null) — open PR #10751 (approved)
- **#10745**: klt sim --submit-only: a client stopped before the launch answers leaves no record of the job id it staged — open PR #10765 (fix in progress)
- **#10806**: klt pex --check: re-verify a pex report's recorded input digests, for item-8 envelope_checks — open PR #10825 (approved)
- **#10869**: equiv: prove sequential logic around a named opaque macro — open PR #10884 (in review)
- **#10881**: The other periodic stderr writers still block on a full, unread pipe (klt sim batch, klt drc slow-rule, signoff attest) — open PR #11015 (in review)
- **#10887**: klt equiv: false "equivalent" when a declared blackbox instance with unused outputs differs or is missing on one side — open PR #10912 (held)
- **#10897**: lef-abstract expands a matched nonrectangular pin into undrawn metal — open PR #10943 (held)
- **#10900**: klt pex --attach under require_pdk_match refuses the retained shard map once the host's PDK stamp changes — open PR #10947 (fix in progress)
- **#10902**: klt lef-abstract --obs-mode coarse: a higher routing layer's bounding rectangle covers the pins below it, and the run reports clean — open PR #10939 (approved)
- **#10903**: equiv: --resume adopts an old verdict after an included or $readmemb file, or the source order, changes — open PR #10932 (in review)
- **#10925**: place-and-route: tapcell places tap cells inside the macros[].keepout placement blockage; the response stays ok and the docs do not say whether that is intended — open PR #10971 (in review)
- **#10944**: docs(equiv): say that the sequential engine lowers inferred memories into flip-flops — open PR #10953 (approved)
- **#10945**: synthesize: a source the top does not use changes the mapped netlist, and nothing says a named source went unused — open PR #10985 (approved)
- **#10955**: klt sta: report register-to-register worst setup and hold slack per corner — open PR #10974 (approved)
- **#10956**: klt sta: input delay that follows an output port's arrival at each corner (after_port) — open PR #10980 (approved)
- **#10982**: place-and-route: technology LEF rules OpenROAD skips are not reported, so status ok can hide them — open PR #11006 (in review)
- **#11029**: klt sim --batch-set --capacity-retries: a not_launched member is resubmitted as a new job while the old one stays pending holding a reservation; a runner refusal (exit 87) is reported as engine_version_unmet — open PR #11058 (approved)
- **#11037**: klt sta: I/O delays cannot follow the propagated clock latency (no reference_pin) — open PR #11057 (approved)
- **#11045**: klt signoff: an lvs citation over a pre-extracted layout netlist always reads deck_drift "unverifiable", though the extract report its layout_sha256 matches records the deck — open PR #11062 (approved)
- **#11060**: klt extract/lvs: no way to run a user-supplied device deck on the pip engine (--deck takes built-in names only) — open PR #11074 (in review)
- **#11061**: klt extract --engine klayout-runset: a device parameter the runset defines has no field in devices[].params (finger count), and X cards are written S G D B — open PR #11081 (approved)
- **#11075**: klt pex: the klayout-runset engine cannot compute lateral coupling (--critical-net is refused) — open PR #11084 (approved)
- **#11092**: klt drc --engine klayout: source_cell is containment-only, so a stock cell's own marker under an overlapping instance is filed under that instance and lapses its foundry-cell exception as violation_outside_excepted_cell — open PR #11094 (in review)
- **#11103**: klt lvs (klayout-runset): the layout-side netlist cannot be retained or read -- keep_extracted is refused and paired devices carry no extracted parameters — open PR #11106 (in review)
- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped — open PR #11373 (held)
- **#11118**: klt synthesize: preplacement_repair fails with an inconclusive equivalence proof on designs with a hard macro or latches, leaving no buffered netlist — open PR #11128 (approved)
- **#11122**: place-and-route: PDN cannot reach a boundary macro P/G pin that is obstructed above and below (no same-layer stub or abutment option) — open PR #11171 (changes requested)
- **#11123**: place-and-route: sg13g2 preset plus macro halo is rejected because TopMetal1 is ordered below Metal2 — open PR #11152 (in review)
- **#11124**: place-and-route: macro pin-gap probe aborts the floorplan stage with ORD-2008 for a LEF-only macro — open PR #11135 (fix in progress)
- **#11140**: ring-check: no way to accept a ring with a tie bar (two holes) or to assert that given devices are enclosed — open PR #11232 (held)
- **#11149**: signoff: klayout-runset source census still counts parallel cards of different size twice, refusing a matching report — open PR #11170 (approved)
- **#11158**: klt sim batch: stopping the client leaves provisioner launch subprocesses running and retrying admission — open PR #11229 (in review)
- **#11165**: signoff: a timed-out declared command leaves its descendant processes running — open PR #11200 (approved)
- **#11169**: signoff: sg13cmos5l RF-mode MOS cards are named differently in reference_source than in the runset census — open PR #11214 (fix in progress)
- **#11175**: extract/pex: --resistance-graph gives no per-net progress and no per-net budget with a named fallback_reason — open PR #11234 (approved)
- **#11185**: gf180mcu curated DRC: transcribe HRES.* and flag a high-sheet poly body with no Pplus on its heads — open PR #11231 (held)
- **#11236**: klt extract/pex: take parasitic coefficients from a user-supplied file — open PR #11386 (in review)
- **#11240**: klt: a non-finite --region value escapes as a traceback instead of the error envelope — open PR #11325 (in review)
- **#11253**: klt sim --submit-only: a corner-split request ignores batch.max_concurrent_jobs (deck-list split refuses it) — open PR #11327 (approved)
- **#11270**: klt characterize: forward options.nodeset, ngspice_options and ngspice_init to its klt sim requests — open PR #11390 (in review)
- **#11287**: klt sim (sharded single request): a shard refused with batch_no_capacity gets no --capacity-retries pass, and --resume submits the never-launched shard under a new job id while the old one stays pending — open PR #11319 (approved)
- **#11288**: klt sim: a run that ends in a top-level error envelope (batch_no_capacity) writes no --report-out file — open PR #11332 (fix in progress)
- **#11323**: klt sim --submit-only: concurrent submits of sibling requests in one directory share one default outdir and fail with outdir_locked — open PR #11365 (fix in progress)
- **#11324**: klt sim: ngspice.log bytes are runner-version-dependent (0.9.0 -> 0.10.0 adds klt_expr_begin/end), so hash-pinned logs stop reproducing after a runner upgrade — open PR #11388 (in review)
- **#11339**: klt lvs: options.parameter_tolerance never reaches device pairing — a device whose only route to its unmatched net is through itself stays device.unmatched on a sub-tolerance residual (r and l_um must be exactly equal) — open PR #11392 (fix in progress)
- **#11342**: klt sim (decks[], batch): the job_ceiling block reports unit_count 1 and per_unit_timeout_s = job_bound_s - overhead for a multi-unit list — open PR #11385 (approved)
- **#11345**: Render an xschem schematic to an image, headless — open PR #11378 (fix in progress)
- **#11358**: sky130 curated deck: no rule for prec_resistor enclosure by psdm / npc (rpm.4, rpm.5), poly straddling rpm (rpm.8), the urpm forms of rpm.3 / rpm.7, or the terminal licon count (rpm.1h/i) — open PR #11393 (in review)

## In Progress

Issues currently being built (`loom:building`).

- **#11249**: klt lvs: measure sky130 inline extraction on large hierarchical layouts; opt-in hierarchical extraction if it helps

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#10233**: feat: add FSM encoding map to yosys-sequential equivalence
- **#10334**: feat(sim): warn on models the PDK variant's options exclude
- **#10413**: feat(drc): enforce sky130 li.5, licon.7 and m1.5 and split the diff/tap angle limit
- **#10615**: fix(netlist): fail when a short drawing record takes the next line
- **#10645**: fix(sim): stage deck-list nested includes in ngspice's search order
- **#10683**: fix(sim): collect a running deck-list batch job on --resume
- **#10884**: feat: prove equivalence around a named opaque macro in klt equiv
- **#10912**: fix(equiv): check for opaque instances before building any proof *(held)*
- **#10932**: fix(equiv): bind resume records to source order and Yosys version
- **#10938**: feat(signoff): add mergeable per-file attestation records (--records)
- **#10943**: fix(lef-abstract): emit matched non-rectangular pins as drawn metal *(held)*
- **#10971**: feat(place-and-route): report tap cells inside macro blockages
- **#11006**: feat(place-and-route): report technology-LEF rules OpenROAD skips (#10982)
- **#11015**: fix(progress): skip the other stderr progress lines a full pipe cannot take
- **#11074**: feat: run a user-supplied deck module on the pip engine (klt extract/lvs --deck-file <deck.py>)
- **#11094**: fix(signoff): keep a foundry-cell exception when the klayout engine files the cell's own marker under a neighbour
- **#11106**: feat(lvs): honour options.keep_extracted under engine klayout-runset
- **#11152**: fix(place-and-route): order macro PDN straps by the tech LEF routing stack
- **#11229**: fix: end Batch fleet launchers when the klt sim client is terminated
- **#11325**: fix: report a non-finite or off-grid region through the error envelope
- **#11386**: feat(extract): take parasitic coefficients from a user-supplied file (#11236)
- **#11388**: klt sim: runner-version-stable values artifact per kept corner (artifacts.values)
- **#11390**: klt characterize: forward options.nodeset, ngspice_options and ngspice_init to its klt sim requests
- **#11393**: sky130 curated deck: enforce rpm.4/.5/.8 and licon.2b/.2c/.2d on clipped operands (#11358)

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#10611**: fix(netlist): refuse a symbol that loads empty or a missing child schematic — closes #10547
- **#10618**: fix(sim): make rewritten closure copies load the original netlist's files — closes #10288
- **#10620**: fix(sim): retry wholly skipped batch shards after limits increase — closes #10610 *(held: champion merge-risk hold: human evidence gate)*
- **#10688**: feat(extract): measure resistance between declared ports on a net — closes #10675
- **#10701**: test(sim): cover symlinked-library resume and linked-PDK staging; document the search split — closes #10636
- **#10751**: feat: report where a metal erc supply short is — closes #10716
- **#10825**: feat(pex): add --check to re-verify a report's recorded inputs — closes #10806
- **#10939**: fix: cut pin-access openings into coarse lef-abstract obstructions — closes #10902
- **#10953**: docs(equiv): document memory lowering in the sequential engine — closes #10944
- **#10974**: feat(sta): report register-to-register worst slack per corner — closes #10955
- **#10980**: feat(sta): derive an input delay from an output port's arrival — closes #10956
- **#10985**: feat(synthesize): name unused sources and pin the order of sources — closes #10945
- **#11054**: fix(sim): stage nested libraries of a .lib section selected by a quoted name — closes #10640
- **#11057**: feat(sta): time I/O delays against a propagated-clock reference pin — closes #11037
- **#11058**: fix(sim): name an unreported engine version, and say what a retry leaves queued — closes #11029
- **#11062**: feat(lvs): inherit the extraction deck of a pre-extracted layout netlist (#11045) — closes #11045
- **#11081**: fix: report every runset class parameter in klt extract devices[].params — closes #11061
- **#11084**: feat(pex): honour --critical-net* on the merged runset route — closes #11075
- **#11128**: fix(synthesize): publish preplacement repair for hierarchical and macro designs — closes #11118
- **#11170**: fix(lvs): count different-size parallel taps and MOS cards once in the runset source census — closes #11149
- **#11200**: fix(signoff): stop a timed-out command's whole process group — closes #11165
- **#11234**: feat(extract): name the resistance-graph net on the heartbeat and add a per-net time budget — closes #11175
- **#11319**: fix(sim): retry capacity-refused deck shards under their submitted job IDs — closes #11287
- **#11327**: fix(sim): refuse a corner --submit-only split capped below its shard count (#11253) — closes #11253
- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] — closes #11114 *(held: champion critical-file hold)*
- **#11385**: fix(sim): describe a deck job's units in its job_ceiling block — closes #11342
- **#11419**: perf: benchmark hierarchical sky130 extraction on PMOS arrays — closes #11249

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6470**: klt sim: verify measurements[].noise mechanism on the batch backend once the runner image accepts noise benches (follow-up to #5553) *(curated)* *(held)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)* *(held)*
- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218 *(curated)* *(held)*
- **#10060**: klt mom: substrate eddy-current loss and frequency-dependent inductance (#10057 phase 3) *(curated)*
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv *(curated)*
- **#10288**: sim: netlist_overrides.subckt closure copy resolves nested relative includes beside the carrier, not as ngspice does *(curated)*
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude *(curated)*
- **#10366**: sky130 curated deck: enforce li.5 / licon.7 / m1.5 two-adjacent-edges enclosures and fix the diff/tap x.2c-everywhere angle limit *(curated)*
- **#10377**: sky130 blocks draw rpm coincident with poly_rs (rpm.3: 648 violations across three committed layouts) *(curated)* *(held)*
- **#10464**: sim: deck-list staging resolves nested relative includes beside the carrier, not in ngspice's search order *(curated)*
- **#10534**: klt rescale silently changes wide rectangles in OASIS output *(curated)*
- **#10547**: klt netlist: a symbol that loads empty (failed generator, empty .sym) or a missing child schematic gives a wrong netlist and exit 0 *(curated)*
- **#10586**: klt netlist: a drawing or text record short of number fields and with no {...} takes the next line with it, and that instance is lost with the run reporting generated *(curated)*
- **#10605**: klt sim --backend batch --resume pays for a second job when the job.json read is throttled *(curated)*
- **#10610**: klt sim: sharded batch --resume never retries a shard in which no corner started, even after timeout_s or wall_clock_budget_s is raised *(curated)*
- **#10632**: klt sim batch --resume mixes corners from two versions of a worker-resolved .lib without saying so *(curated)*
- **#10636**: sim: off-host staging searches a symlinked .lib file's own directory, where ngspice searches the real file's, and can ship a different model file *(curated)*
- **#10640**: sim: off-host stager skips nested libraries when a .lib section name is quoted *(curated)*
- **#10665**: klt sim batch: a client-side launch timeout reports failure for a job that launched and ran *(curated)*
- **#10669**: klt sim deck list on batch: --resume pays for another job on every call while the first one is still running *(curated)*
- **#10675**: extract: measure resistance between named box or cell-edge ports on a rail *(curated)*
- **#10694**: extract: --resistance-graph overstates resistance where a narrow wire opens into wide metal *(curated)*
- **#10716**: klt erc: a metal erc.supply_short finding has no location (bbox, layer and islands are null) *(curated)*
- **#10739**: pex: write separate pins for labels on square pads once #10695 and #10735 are merged *(curated)*
- **#10745**: klt sim --submit-only: a client stopped before the launch answers leaves no record of the job id it staged *(curated)*
- **#10753**: klt route, clip and gen-compose: a .mag output name can rewrite or empty existing Magic files *(curated)*
- **#10783**: Benchmark agents with and without klt on the same layout tasks *(curated)* *(held)*
- **#10788**: klt netlist --backend batch: the payload drops every warnings entry of the runner's report *(curated)*
- **#10799**: signoff: a warning from a passing klt netlist --check is dropped, so a netlist with possibly wrong pin order passes without a word *(curated)*
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line *(curated)*
- **#10806**: klt pex --check: re-verify a pex report's recorded input digests, for item-8 envelope_checks *(curated)*
- **#10811**: klt pex: a sharded leg that hits the poll timeout or a Spot interruption is not listed in unfinished[] *(curated)*
- **#10840**: klt sim decks: the engine_version pin compares only the first unit that reports a version, so a pinned run passes with units from another ngspice *(curated)*
- **#10869**: equiv: prove sequential logic around a named opaque macro *(curated)*
- **#10875**: klt extract: a --label-layer role holding control characters prints raw in the text error, so it can forge a line *(curated)*
- **#10881**: The other periodic stderr writers still block on a full, unread pipe (klt sim batch, klt drc slow-rule, signoff attest) *(curated)*
- **#10887**: klt equiv: false "equivalent" when a declared blackbox instance with unused outputs differs or is missing on one side *(curated)*
- **#10897**: lef-abstract expands a matched nonrectangular pin into undrawn metal *(curated)*
- **#10900**: klt pex --attach under require_pdk_match refuses the retained shard map once the host's PDK stamp changes *(curated)*
- **#10902**: klt lef-abstract --obs-mode coarse: a higher routing layer's bounding rectangle covers the pins below it, and the run reports clean *(curated)*
- **#10903**: equiv: --resume adopts an old verdict after an included or $readmemb file, or the source order, changes *(curated)*
- **#10925**: place-and-route: tapcell places tap cells inside the macros[].keepout placement blockage; the response stays ok and the docs do not say whether that is intended *(curated)*
- **#10944**: docs(equiv): say that the sequential engine lowers inferred memories into flip-flops *(curated)*
- **#10945**: synthesize: a source the top does not use changes the mapped netlist, and nothing says a named source went unused *(curated)*
- **#10948**: klt equiv: yosys-sequential counterexample replay changes the data inputs in the same time step as the clock edge, so a genuine counterexample is reported inconclusive *(curated)*
- **#10949**: klt synthesize: a (* whitebox *) module's instances stay in the netlist but its definition is dropped, so --verify-equivalence fails to elaborate *(curated)*
- **#10955**: klt sta: report register-to-register worst setup and hold slack per corner *(curated)*
- **#10956**: klt sta: input delay that follows an output port's arrival at each corner (after_port) *(curated)*
- **#10968**: klt sim --portable-paths: kept-artifact paths and include errors stay absolute in local reports *(curated)*
- **#10982**: place-and-route: technology LEF rules OpenROAD skips are not reported, so status ok can hide them *(curated)*
- **#10997**: feat(drc): decide and record whether sky130 discloses published hvntm.6b and hvntm.10 *(curated)*
- **#10998**: sim: a batch run outstanding only on worker skips does not report resumable *(curated)*
- **#11003**: extract --abstract-cells: a mixed-layer LEF substrate pin (sky130 tap_1 VNB on pwell+li1) is still probed, so power_connectivity can stay mismatch on a block with tap cells after #10972 *(curated)*
- **#11014**: klt place-and-route: accept a per-clock duty cycle in constraints.clocks *(curated)*
- **#11016**: pex: a gate net with two pin labels is not split, because the split path skips the isolated-face step *(curated)*
- **#11029**: klt sim --batch-set --capacity-retries: a not_launched member is resubmitted as a new job while the old one stays pending holding a reservation; a runner refusal (exit 87) is reported as engine_version_unmet *(curated)*
- **#11034**: fix(sim): batch-complete.json can name the resuming request for corners of an earlier one *(curated)*
- **#11035**: signoff: docs should warn that a scoring command's argv reaches committed tier reports *(curated)*
- **#11037**: klt sta: I/O delays cannot follow the propagated clock latency (no reference_pin) *(curated)*
- **#11043**: drc: a $VAR after a leading $PDK_ROOT/ in a request's deck_file is no longer expanded *(curated)*
- **#11045**: klt signoff: an lvs citation over a pre-extracted layout netlist always reads deck_drift "unverifiable", though the extract report its layout_sha256 matches records the deck *(curated)*
- **#11046**: docs(extract): step-2 cross-reference says a substrate-layer PORT is "never probed" — true of a whole-substrate PIN, not of a mixed pin's substrate box *(curated)*
- **#11049**: klt fill --rules: fill size as a range or an ordered list of sizes *(curated)*
- **#11050**: klt fill --rules: per-marker keep-out distance and per-layer neighbour spacing *(curated)*
- **#11051**: klt fill --rules: per-limit density windows with a step, exempt regions and a summed-layer minimum *(curated)*
- **#11052**: klt fill --rules: split one drawing layer's fill over two fill layers *(curated)*
- **#11053**: klt fill --rules: pattern unit of shapes on several fill layers placed as one tile *(curated)*
- **#11055**: klt sim --list-jobs: separate waiting launches from other vCPU reservations (finished jobs' holds need a fleet fix) *(curated)* *(held)*
- **#11060**: klt extract/lvs: no way to run a user-supplied device deck on the pip engine (--deck takes built-in names only) *(curated)*
- **#11061**: klt extract --engine klayout-runset: a device parameter the runset defines has no field in devices[].params (finger count), and X cards are written S G D B *(curated)*
- **#11066**: klt fill --rules cannot place a fill via only where fill on the levels above and below encloses it *(curated)*
- **#11068**: signoff: nothing pins docs/cli/signoff.md's redaction digest recipe to `field_digest` *(curated)*
- **#11071**: site: inlineMarkdown's href sanitizer — the module's only XSS control — has no regression test *(curated)*
- **#11073**: site: DetailPage now auto-downloads up to 17.6 MiB of GDS on page load (64 pages) *(curated)*
- **#11075**: klt pex: the klayout-runset engine cannot compute lateral coupling (--critical-net is refused) *(curated)*
- **#11078**: klt mom: the eddy kernel's lossless-endpoint precondition is documented, not enforced *(curated)*
- **#11086**: functional-verification: four more text error values print raw (request pdk.root, options.includes, options.sdf.file, mutation proposal fields) *(curated)*
- **#11092**: klt drc --engine klayout: source_cell is containment-only, so a stock cell's own marker under an overlapping instance is filed under that instance and lapses its foundry-cell exception as violation_outside_excepted_cell *(curated)*
- **#11103**: klt lvs (klayout-runset): the layout-side netlist cannot be retained or read -- keep_extracted is refused and paired devices carry no extracted parameters *(curated)*
- **#11109**: klt yield count entries do not work with the published klt-yield-native 0.1.0 wheel *(curated)* *(held)*
- **#11112**: klt lvs --check: "status: match" is the check's own consistency verdict, so a committed mismatch report verifies as "status: match" and its verdict is never printed in text mode *(curated)*
- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped *(curated)*
- **#11118**: klt synthesize: preplacement_repair fails with an inconclusive equivalence proof on designs with a hard macro or latches, leaving no buffered netlist *(curated)*
- **#11122**: place-and-route: PDN cannot reach a boundary macro P/G pin that is obstructed above and below (no same-layer stub or abutment option) *(curated)*
- **#11123**: place-and-route: sg13g2 preset plus macro halo is rejected because TopMetal1 is ordered below Metal2 *(curated)*
- **#11124**: place-and-route: macro pin-gap probe aborts the floorplan stage with ORD-2008 for a LEF-only macro *(curated)*
- **#11140**: ring-check: no way to accept a ring with a tie bar (two holes) or to assert that given devices are enclosed *(curated)*
- **#11147**: lvs: no option to omit net_correspondence, which dominates the size of a matching report on a routed block *(curated)*
- **#11149**: signoff: klayout-runset source census still counts parallel cards of different size twice, refusing a matching report *(curated)*
- **#11158**: klt sim batch: stopping the client leaves provisioner launch subprocesses running and retrying admission *(curated)*
- **#11162**: klt sim --backend batch: fixed 900 s launch-command timeout is not configurable and ignores --wait-for-capacity *(curated)* *(held)*
- **#11165**: signoff: a timed-out declared command leaves its descendant processes running *(curated)*
- **#11169**: signoff: sg13cmos5l RF-mode MOS cards are named differently in reference_source than in the runset census *(curated)*
- **#11175**: extract/pex: --resistance-graph gives no per-net progress and no per-net budget with a named fallback_reason *(curated)*
- **#11185**: gf180mcu curated DRC: transcribe HRES.* and flag a high-sheet poly body with no Pplus on its heads *(curated)*
- **#11190**: socket-check conductor_only and lef-abstract search different layer sets *(curated)*
- **#11198**: klt sta: no worst-N path query for a selection, and stage tables carry no fanout, capacitance or slew *(curated)*
- **#11211**: place-and-route: merged GDS is written at 0.0005 um dbu, so the gf180mcu native deck's DBU rule fails *(curated)*
- **#11218**: klt equiv yosys-sequential: '/' hierarchy separator in a flat netlist leaves submodule registers unpaired *(curated)*
- **#11223**: place-and-route: the macro-Liberty transition-table pre-flight does not see output pins declared inside a bus()/bundle() group, so an SRAM macro's delay-only arc still reaches OpenROAD *(curated)*
- **#11227**: klt equiv yosys-sequential: registers merged on one side only leave the register map ambiguous *(curated)*
- **#11233**: lvs: substrate-pin bulk-net check may collapse disjoint same-named nets the way power_connectivity did (#11196) *(curated)*
- **#11236**: klt extract/pex: take parasitic coefficients from a user-supplied file *(curated)*
- **#11240**: klt: a non-finite --region value escapes as a traceback instead of the error envelope *(curated)*
- **#11243**: klt extract --check: an unverifiable input hash does not say how to supply the layout *(curated)*
- **#11246**: functional-verification options.sdf: ASAP7 XOR2xp5 cannot be annotated from a write_sdf file that has only COND IOPATHs *(curated)*
- **#11247**: klt signoff: untracked attestation inventory grades unverifiable_provenance with no stated cause *(curated)*
- **#11248**: curated sky130 DRC: opt-in hierarchical execution for the slow spacing rules *(curated)*
- **#11249**: klt lvs: measure sky130 inline extraction on large hierarchical layouts; opt-in hierarchical extraction if it helps *(curated)*
- **#11250**: synthesize: no stable output for the elaborated (pre-mapping) design, for structural checks *(curated)* *(held)*
- **#11251**: klt sim --attach (corner grid): the published-runner version check still runs, so an enforce-mode mismatch refuses to collect an already-submitted job *(curated)*
- **#11252**: equiv: an 'equivalent' report does not list what was compared, or a hash per input file *(curated)*
- **#11253**: klt sim --submit-only: a corner-split request ignores batch.max_concurrent_jobs (deck-list split refuses it) *(curated)*
- **#11260**: klt lvs: composite reference's power-only prune scoping has no regression test *(curated)*
- **#11263**: lvs: derived gate-level power match does not say whether hard-macro supply pins were graded *(curated)*
- **#11264**: sim: warn before submitting a '>=' engine_version pin to a runner image whose klt predates the form *(curated)*
- **#11265**: SPEF export: the default lumped model writes its series resistance as dangling *RES stubs and joins every pin through a 0 ohm leg *(curated)*
- **#11267**: lvs: a MOS class's secondary parameters (AS, AD, PS, PD) are listed as not compared but raise no device.geometry_not_compared warning, while a resistor's secondary A and P do *(curated)*
- **#11270**: klt characterize: forward options.nodeset, ngspice_options and ngspice_init to its klt sim requests *(curated)*
- **#11271**: klt sim: a capture-only DC sweep that recovers via gmin stepping still grades error (AC case is downgraded) *(curated)*
- **#11273**: klt extract: the sky130 deck has no interconnect (R/C) corners, only nominal *(curated)*
- **#11275**: docs: state that vp() in .meas ac returns radians, and how to get degrees *(curated)*
- **#11277**: klt sta: an input port with no input delay is not counted by constraint_completeness *(curated)*
- **#11278**: klt sta: electrical_checks reads 'checked, 0 violations' when the library declares no limit *(curated)*
- **#11280**: klt sta: per-corner values for input_delays / output_delays *(curated)*
- **#11287**: klt sim (sharded single request): a shard refused with batch_no_capacity gets no --capacity-retries pass, and --resume submits the never-launched shard under a new job id while the old one stays pending *(curated)*
- **#11288**: klt sim: a run that ends in a top-level error envelope (batch_no_capacity) writes no --report-out file *(curated)*
- **#11290**: place-and-route: emit per-sweep_corners Liberty timing models from one routed physical block's SPEF (follow-on to #11141) *(curated)*
- **#11295**: Plan minimum-break complementary diffusion trails *(curated)*
- **#11299**: Derive legal M1/M2 row tracks and obstacle clearances *(curated)*
- **#11303**: place-and-route: report and contain buffers inserted outside a placement fence *(curated)*
- **#11304**: klt synthesize: purge unused liberty blackboxes from the elaborated design (follow-up to #11250) *(curated)*
- **#11305**: economy: attribute X/Y tight bounds to critical instance chains *(curated)*
- **#11308**: gf180mcu curated DRC: transcribe CO.7, the COMP contact to gate Poly2 spacing rule *(curated)*
- **#11310**: place-and-route: add built-in library defaults and power.preset for sg13cmos5l_stdcell (ihp-sg13cmos5l) *(curated)*
- **#11323**: klt sim --submit-only: concurrent submits of sibling requests in one directory share one default outdir and fail with outdir_locked *(curated)*
- **#11324**: klt sim: ngspice.log bytes are runner-version-dependent (0.9.0 -> 0.10.0 adds klt_expr_begin/end), so hash-pinned logs stop reproducing after a runner upgrade *(curated)*
- **#11331**: klt sim: diagnose unresolved options.save_vectors entries in waveform capture *(curated)*
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration) *(curated)*
- **#11334**: klt sim: a batch set stops starting queued members after not_launched errors, and a capacity-exhausted request leaves its job pending *(curated)*
- **#11337**: klt signoff: the deck_drift disclosure makes the --manifest render host-dependent for a klayout-engine report whose deck is an absolute path from the producing host *(curated)*
- **#11339**: klt lvs: options.parameter_tolerance never reaches device pairing — a device whose only route to its unmatched net is through itself stays device.unmatched on a sub-tolerance residual (r and l_um must be exactly equal) *(curated)*
- **#11341**: klt sim doc: the split-report note says environment.remote becomes a fleet[] array; it stays an object that gains fleet[] *(curated)*
- **#11342**: klt sim (decks[], batch): the job_ceiling block reports unit_count 1 and per_unit_timeout_s = job_bound_s - overhead for a multi-unit list *(curated)*
- **#11345**: Render an xschem schematic to an image, headless *(curated)*
- **#11347**: klt sim: a transient longer than the fleet's whole-job ceiling cannot be run in pieces (no state hand-off between jobs) *(curated)*
- **#11350**: place-and-route: macro_pin_tracks misreads pins on a routing layer whose name contains brackets *(curated)*
- **#11351**: klt sta: caller-supplied SPEF stalls on a large DEF design during pre-read_spef name correlation *(curated)*
- **#11352**: klt sim --wait-for-capacity: 10-minute backoff cap lets newer requests overtake long-waiting ones on a capacity-refusing fleet *(curated)*
- **#11358**: sky130 curated deck: no rule for prec_resistor enclosure by psdm / npc (rpm.4, rpm.5), poly straddling rpm (rpm.8), the urpm forms of rpm.3 / rpm.7, or the terminal licon count (rpm.1h/i) *(curated)*
- **#11359**: sim batch: surface the last observed ngspice progress on a deck timeout *(curated)*
- **#11363**: place-and-route: a missing violation-report marker block is counted as 0 violations (count_violations), unlike the antenna count *(curated)*
- **#11364**: place-and-route: no incremental post-route repair entry point, so fixing measured violators needs a full re-run *(curated)*
- **#11366**: place-and-route: antenna repair follows the LEF diffusion credit, not the signoff deck's; no request field to add protection the router's model does not require *(curated)*
- **#11383**: functional-verification: entries: "interconnect" leaves gf180mcu specify placeholders in force, and an all-zero INTERCONNECT SDF is timing-empty without disclosure *(curated)*
- **#11395**: klt sim: no way to re-grade an archived report after a measurement's on_unreached policy changes *(curated)*
- **#11397**: klt gen: draw npc over every sky130 poly contact, then enforce licon.15 in the curated deck *(curated)* *(held)*
- **#11398**: klt sim: later .options cards override swept solver tolerances *(curated)*
- **#11399**: klt sim: a 600 s capacity wait makes about five launch attempts, so a waiting shard rarely wins an admission on an oversubscribed fleet *(curated)*
- **#11400**: sim batch: the deck-list thread pin (#9908) is not a required runner feature, so an older fleet runner runs deck lists unpinned and the report still says runner_compatibility: match *(curated)*
- **#11401**: place-and-route: --resume cannot skip or continue a killed post_route_spef pass, and dropping the flag invalidates every stage record *(curated)*
- **#11402**: place-and-route: under --format json the tap-cell-gap pre-flight warning is missing from the failure, so a DPL-0701 place failure carries no hint *(curated)*
- **#11403**: klt sim (batch): environment.remote has two shapes, the job record for a single-job request and a shard-run record with a fleet list for a sharded one *(curated)*
- **#11404**: klt sim --dry-run: refused under KLT_SIM_BACKEND=batch for monte_carlo.instances requests, so a dry run's verdict depends on the ambient backend *(curated)*
- **#11407**: klt sim --batch-set: a member report written while three of its four shards were still pending describes the fleet-run units as local-parallel (klt_version 0.10.0, no environment.remote) *(curated)*
- **#11411**: Drop Python 3.10 and move to Pillow 13 *(curated)*
- **#11412**: ci: cancel runs for merge-queue groups that no longer exist *(curated)*
- **#11414**: pdk asap7-models: one transient HTTP error fails the whole fetch (no retry or backoff) and discards the models already verified in that attempt *(curated)*
- **#11416**: klt synthesize: warn when a top-level tri-state drive may lose its output enable *(curated)*
- **#11420**: klt drc --backend batch: an unset timeout_s leaves the runner's deck at the local 300 s default, so a large-layout job dies after five minutes with local-only advice *(curated)*
- **#11421**: klt drc --backend batch: request semantics that depend on the client klt version are not checked against the runner klt before submit (sky130A feol=true selected different decks on each side) *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 2 |
| Very important | 2 |
| Important | 31 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 94 |
| In Progress (`loom:building`) | 1 |
| Held, no other bucket | 48 |
| PRs awaiting review | 24 |
| Approved PRs awaiting merge | 27 |
| Curated | 177 |
| Architect / Hermit proposals | 1 |
| Active epics | 3 |
<!-- guide:plan-body:end -->

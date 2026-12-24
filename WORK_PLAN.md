# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-23T23:19:08Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#10620**: fix(sim): retry wholly skipped batch shards after limits increase *(held: champion merge-risk hold: human evidence gate)*
- **#10644**: fix(sim): follow ngspice search paths through split directory names *(held: champion merge-risk hold: human evidence gate)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#9112**: Daily canary inventory check failed
- **#10060**: klt mom: substrate eddy-current loss and frequency-dependent inductance (#10057 phase 3)
- **#10636**: sim: off-host staging searches a symlinked .lib file's own directory, where ngspice searches the real file's, and can ship a different model file

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#10060**: klt mom: substrate eddy-current loss and frequency-dependent inductance (#10057 phase 3)
- **#10417**: sky130: poly x.2 and metal x.3a edge-direction gaps are not disclosed (follow-up to #10389)

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes — open PR #6122 (held)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #6269 (held)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push — open PR #8497 (approved)
- **#10070**: klt gen: optional slotted patterned ground shield for spirals — open PR #10274 (held)
- **#10166**: gen mos_array on gf180mcu draws 0.42 x 0.42 um tap pads, under the DF.9 minimum COMP area — open PR #10236 (held)
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv — open PR #10233 (held)
- **#10204**: place-and-route: a macros[].lib output arc with no transition tables ends the place stage in SIGSEGV (exit 139) with only a stack trace — open PR #10250 (held)
- **#10288**: sim: netlist_overrides.subckt closure copy resolves nested relative includes beside the carrier, not as ngspice does — open PR #10618 (held)
- **#10296**: klt draw: a finite coordinate outside the int32 database-unit range escapes as an uncaught TypeError/OverflowError instead of the error envelope — open PR #10393 (approved)
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude — open PR #10334 (held)
- **#10324**: sim: unused nested model library sections can affect staged dependency resolution — open PR #10633 (approved)
- **#10357**: klt sim batch: $KLT_BATCH_MAX_JOB_SECONDS above the selected profile's ceiling is still accepted (follow-up to #10328) — open PR #10436 (held)
- **#10366**: sky130 curated deck: enforce li.5 / licon.7 / m1.5 two-adjacent-edges enclosures and fix the diff/tap x.2c-everywhere angle limit — open PR #10413 (approved)
- **#10385**: sky130 deck: latch-up tap-distance, guard-ring and ESD layout rules still unchecked; remaining implementation scope after #3802 — open PR #10398 (approved)
- **#10405**: klt sim: other numeric request fields (supply_v, temperature_c, timeout_s, wall_clock_budget_s, k_sigma) still accept NaN/Infinity (follow-up to #10355) — open PR #10443 (approved)
- **#10414**: Library-layer stderr progress lines still exit 120 when klt's stderr reader has closed (lvs heartbeat, drc slow-rule/checkpoint notes) — open PR #10557 (in review)
- **#10432**: klt artifact put --manifest: an unwritable manifest directory escapes as a PermissionError traceback, not an error envelope — open PR #10446 (approved)
- **#10448**: signoff: a check_failed item 5 row over an sta citation names no failing corner, slack or setup/hold side — open PR #10458 (approved)
- **#10464**: sim: deck-list staging resolves nested relative includes beside the carrier, not in ngspice's search order — open PR #10645 (held)
- **#10485**: klt sim batch backend: a transient failure inside the launch step fails the submit at once instead of being retried under --wait-for-capacity — open PRs #10498 (approved), #10850 (held)
- **#10521**: klt sim deck list on batch: environment.remote carries none of the client submit/launch/terminal/collect timestamps a corner report has — open PR #10581 (approved)
- **#10531**: klt draw: very large shapes written to .oas read back wrong or unreadable while the command exits 0 — open PR #10535 (approved)
- **#10532**: gen --pdk-pcell: gf180mcu diode_dw2ps and diode_pw2dw never return with the vendor's default l and w — open PR #10723 (approved)
- **#10538**: klt lvs (subckt-call reference): an instance parameter the conversion does not map is dropped with no finding, so match hides a reference that simulates differently — open PR #10561 (approved)
- **#10544**: klt sim: a runner-resolved .include carries no digest, so an off-host report cannot say which include bytes the runner read — open PR #10550 (fix in progress)
- **#10545**: klt netlist: an instance with an empty symbol reference is dropped and the run reports generated — open PRs #10553 (approved), #10850 (held)
- **#10546**: klt sim batch --resume re-runs a finished unsharded sweep that took more than one job — open PR #10563 (approved)
- **#10547**: klt netlist: a symbol that loads empty (failed generator, empty .sym) or a missing child schematic gives a wrong netlist and exit 0 — open PR #10611 (approved)
- **#10552**: klt netlist: an instance record with missing placement fields is dropped and the run reports generated — open PR #10560 (approved)
- **#10567**: klt sim batch: a receipt that cannot be written leaves a paid job unrecorded, and --resume launches a second one — open PR #10592 (approved)
- **#10568**: klt lvs: the report pairs nets but not devices (device_correspondence) — open PR #10594 (approved)
- **#10569**: klt extract --check: the cheap check does not verify the written netlist against netlist_sha256 — open PR #10579 (approved)
- **#10571**: klt extract --parasitics: the written star carries no contact or via resistance, and the model text does not say so — open PR #10609 (approved)
- **#10575**: klt netlist: a wire record with no {...} takes the next record's braces, and that instance is lost with the run reporting generated — open PR #10584 (approved)
- **#10576**: pex --resistance-network: zero-ohm terminal pairs and an isolated second gate face send a solved net back to the legacy star — open PR #10585 (approved)
- **#10586**: klt netlist: a drawing or text record short of number fields and with no {...} takes the next line with it, and that instance is lost with the run reporting generated — open PR #10615 (approved)
- **#10590**: lvs: SIGSEGV (exit 139) in match_nets with anchor_top_level_pins on, when two top-level nets are swapped or the netlists mismatch — open PR #10599 (approved)
- **#10602**: klt sim: batch --resume never runs corners skipped by wall_clock_budget_s — open PR #10606 (approved)
- **#10604**: klt lvs: false mismatch between identical netlists when anonymous $n net names coincide on symmetric units — open PR #10612 (approved)
- **#10605**: klt sim --backend batch --resume pays for a second job when the job.json read is throttled — open PR #10614 (approved)
- **#10608**: klt lvs --engine klayout-runset: no top-only label scope, so instanced sub-cells' pin text joins the top-level net names and a strict-port runset fails an otherwise fully paired compare with port.name_mismatch on every port that passes through a sub-cell — open PR #10621 (approved)
- **#10610**: klt sim: sharded batch --resume never retries a shard in which no corner started, even after timeout_s or wall_clock_budget_s is raised — open PR #10620 (held)
- **#10613**: klt sim --backend batch --resume launches a running shard again once a sibling shard has finished — open PR #10651 (approved)
- **#10625**: sim: off-host stager misses the directory of a second path to an already read include, and can ship a different file — open PR #10628 (held)
- **#10626**: sim: netlist_overrides reports pass with the original subcircuit when an earlier .lib also defines it — open PR #10635 (approved)
- **#10632**: klt sim batch --resume mixes corners from two versions of a worker-resolved .lib without saying so — open PR #10646 (approved)
- **#10634**: klt sim: off-host staging searches an include directory with a space, ; or , that ngspice no longer searches — open PR #10644 (held)
- **#10637**: sim: staged model dependencies ignore that models.param_file is read before the netlist — open PR #10643 (approved)
- **#10652**: klt sim --backend batch --resume pays for another job on every call when the deck has a worker-read .include and the first job is still running — open PRs #10661 (approved), #10850 (held)
- **#10656**: klt sim local --resume on a deck list reuses results after a PDK file changes — open PR #10666 (approved)
- **#10663**: klt sim --backend batch --resume --hosts N pays for new jobs while the first run's single job is still running — open PR #10693 (approved)
- **#10665**: klt sim batch: a client-side launch timeout reports failure for a job that launched and ran — open PR #10673 (approved)
- **#10667**: klt sim: corners.units records cannot carry params, so a per-point parameter value needs a params-by-exclude cross product — open PR #10672 (approved)
- **#10669**: klt sim deck list on batch: --resume pays for another job on every call while the first one is still running — open PR #10683 (approved)
- **#10675**: extract: measure resistance between named box or cell-edge ports on a rail — open PR #10688 (approved)
- **#10678**: klt place-and-route: I/O delays are one scalar against the first clock, so P&R cannot be given klt sta's per-port budgets — open PR #10706 (approved)
- **#10679**: klt sta: no read-only query for the slack of a named startpoint to endpoint when a worse path shares the endpoint — open PR #10696 (approved)
- **#10681**: klt place-and-route: route stage, corner sweep and spef_sta time a post-CTS design with ideal clocks — open PR #10690 (approved)
- **#10716**: klt erc: a metal erc.supply_short finding has no location (bbox, layer and islands are null) — open PR #10751 (approved)
- **#10720**: pex: two pin labels on one net are joined into one pin, so the route resistance between them reads zero — open PR #10735 (approved)
- **#10732**: klt signoff --manifest: an item stays met after a new file matches its inventory's glob — open PR #10757 (approved)
- **#10748**: klt cut and klt fill overwrite a Magic input when -o is a .mag file in the same directory — open PR #10750 (approved)
- **#10775**: synthesize: an accidental latch passes on Yosys 0.72 (structural.latches 0, exit 0) because dfflibmap now maps it — open PR #10798 (approved)
- **#10784**: klt erc: the unknown antenna_limits layer error lists stackup names raw, so a name can forge a status row — open PR #10795 (approved)
- **#10785**: klt netlist: an include xschem cannot open leaves the symbol's pin order, reported as generated — open PR #10789 (approved)
- **#10787**: klt pex --device-only-leg: a third leg whose batch submit fails leaves device_only_status error on every row with no cause, no sides evidence and exit 0 — open PR #10797 (approved)

## In Progress

Issues currently being built (`loom:building`).

- **#6470**: klt sim: verify measurements[].noise mechanism on the batch backend once the runner image accepts noise benches (follow-up to #5553)
- **#9112**: Daily canary inventory check failed
- **#10445**: klt pex --digital-in-place accepts a testbench whose analysis never switches the declared source
- **#10450**: klt --version, klt --help and bare klt still exit 120 when the stdout reader has gone (writes outside emit_success)
- **#10488**: klt sim --dry-run (deck list, batch): the report omits job_ceiling and the selected image_profile
- **#10528**: sim: deck-list scan refuses .lib section headers ngspice reads: // comment, $c, + continuation, file reached two ways
- **#10566**: klt sim: Ctrl-C after collection deletes a command-list batch job's collected outputs
- **#10636**: sim: off-host staging searches a symlinked .lib file's own directory, where ngspice searches the real file's, and can ship a different model file
- **#10662**: klt mom: layered self term is far too small for a conductor on a layer much thinner than a panel
- **#10687**: klt sta: sdc_check reports match for an SDC input delay on a clock port the session leaves out
- **#10694**: extract: --resistance-graph overstates resistance where a narrow wire opens into wide metal
- **#10710**: sim batch deck list: omitting options.max_workers runs about 2 decks at a time, not the documented 8
- **#10733**: klt exits 0 with a truncated, unreadable layout when the last block of a stream cannot be written
- **#10737**: IHP curated DRC decks: Gat.c, Gat.f, Cnt.j, pSD.i1 and pSD.j1 are neither checked nor disclosed, and the report does not say the list is partial
- **#10745**: klt sim --submit-only: a client stopped before the launch answers leaves no record of the job id it staged
- **#10749**: Magic input is read as 1 um per unit, so sizes can be 10 to 100 times too large with exit 0
- **#10758**: gf180mcu curated deck grades Metal5 at 0.28 um width and space on 5LM variants, where the PDK deck applies MT.1 0.44 and MT.2a 0.46
- **#10759**: gf180mcu curated deck: mim.space.1 misses a bottom-plate lead routed within 1.2 um of its own MIM plate (MIMTM.1)
- **#10764**: klt cut and klt fill replace their input when -o names it in other letter case, or as ~/ or file:
- **#10768**: gen --pdk-pcell: a negative gate length with a guard ring on gf180mcu nfet and pfet never returns
- **#10770**: klt sim: remaining text errors print request values raw (measurement names, missing files, report paths, job ids)
- **#10777**: klt netlist: a symbol that uses $netlist_dir gives a deck that includes a deleted temporary path, reported as generated
- **#10778**: klt extract/pex: four more text outputs print a name raw, so it can forge a line (pex --deck, testbench netlist, runset layout, parasitics_nets)
- **#10783**: Benchmark agents with and without klt on the same layout tasks
- **#10800**: functional-verification: no envelope for a bit-exact regression whose oracle is the caller's runner (bare replay bench plus golden model), so signoff item 5 stays no_evidence
- **#10801**: erc: a hostile top cell name in the layout can add fake result rows through the 'no circuit named' error
- **#10804**: klt pex --attach: a failed or partial sharded leg loses its batch-shards.json, so its paid jobs cannot be collected again
- **#10806**: klt pex --check: re-verify a pex report's recorded input digests, for item-8 envelope_checks
- **#10807**: klt yield: record input digests and add --check, for item-8 envelope_checks
- **#10813**: functional-verification: a test name with a line break can fake a [passed] line in the text output
- **#10816**: lvs: topology.flattened counts device-less cells as top-level circuits and names none of them
- **#10817**: lvs: in a flat block compare net.split, net.merged and device.unmerged_fingers describe the comparer's collateral, not layout differences
- **#10819**: lvs canonical view: layout_structural_id still depends on per-run anonymous device handles
- **#10822**: extract: 0.9.1 crashes with AttributeError on klayout 0.28.x (Netlist has no top_circuits)
- **#10828**: klt erc: a floating_gate_allowed box needs a per-gate attribution the tool cannot produce (no point-to-net probe on a FinFET deck; reported gates merge fingers across rows)
- **#10829**: klt erc: floating_gate_allowed boxes are bound to coordinates only, so a different gate that lands in an old box on a new layout is excused silently
- **#10831**: signoff --attest: item-1 sources are bound whole, so a comment-only edit to a helper drifts the evidence while the one value the flow consumes is unchanged
- **#10832**: klt signoff --attest: no way to ask which inventories bind a file, so the cost of editing a member first appears as a red --check
- **#10833**: klt sim decks: with an engine_version pin, --attach collects every unit and then exits engine_version_unmet when no unit reported a version
- **#10845**: netlist: PDK device symbols resolve on current but not on 0.8.0 with identical --pdk/--rcfile, and the unresolved-symbol error never prints the search path it used
- **#10848**: klt sim: sharded capacity refusals print only the code, not the limit

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#10236**: fix: size gf180mcu ringless tap pads to the DF.9 minimum COMP area *(held)*
- **#10250**: fix(place-and-route): refuse delay-only macro liberty output arcs *(held)*
- **#10274**: feat(gen): add a patterned ground shield to spiral inductors *(held)*
- **#10557**: fix: keep the exit code when library stderr progress meets a closed reader
- **#10841**: feat: add klt signoff --bound-by to name the inventories binding a file

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#8497**: ci: move CodeQL to advanced setup and path-gate the Rust leg
- **#10393**: fix(draw): bound coordinates to the signed 32-bit database-unit range — closes #10296
- **#10398**: feat(drc): disclose sky130 latch-up and ESD gaps and name their markers — closes #10385
- **#10413**: feat(drc): enforce sky130 li.5, licon.7 and m1.5 and split the diff/tap angle limit — closes #10366
- **#10443**: fix(sim): refuse non-finite numbers in more numeric request fields — closes #10405
- **#10446**: fix: report an unwritable artifact put manifest as write_failed — closes #10432
- **#10458**: feat(signoff): name the failing sta corners on a check_failed row — closes #10448
- **#10498**: fix: retry a batch launch refused before allocation and replay credential lookups — closes #10485
- **#10535**: fix: reject unsafe OASIS coordinate spans in draw — closes #10531
- **#10553**: fix(netlist): fail on an instance with an empty symbol reference — closes #10545
- **#10560**: fix(netlist): fail on an instance record that lacks placement fields — closes #10552
- **#10561**: fix(lvs): disclose reference instance parameters the subckt-call conversion drops — closes #10538
- **#10563**: fix: reuse completed unsharded batch sweeps across jobs — closes #10546
- **#10579**: fix: verify the written netlist in cheap extraction checks — closes #10569
- **#10581**: fix(sim): record client timestamps for deck-list batch jobs — closes #10521
- **#10584**: fix(netlist): fail when a record without braces consumes the next one — closes #10575
- **#10585**: fix(pex): reduce nets with coincident card terminals or an isolated gate face — closes #10576
- **#10592**: fix: record an unsharded batch job before its paid launch — closes #10567
- **#10594**: feat: report matched layout devices in klt lvs device_correspondence — closes #10568
- **#10599**: fix: supervise the KLayout LVS comparison and report — closes #10590
- **#10606**: fix(sim): retry skipped batch corners on resume — closes #10602
- **#10609**: feat: report per-net cut landings the parasitics star leaves unpriced — closes #10571
- **#10611**: fix(netlist): refuse a symbol that loads empty or a missing child schematic — closes #10547
- **#10612**: fix: retry klt lvs with anonymous net names neutralised — closes #10604
- **#10614**: fix: launch no second batch job when --resume cannot look up the first — closes #10605
- **#10615**: fix(netlist): fail when a short drawing record takes the next line — closes #10586
- **#10620**: fix(sim): retry wholly skipped batch shards after limits increase — closes #10610 *(held: champion merge-risk hold: human evidence gate)*
- **#10621**: feat(lvs): scope sub-cell labels out of net names on the klayout-runset engine — closes #10608
- **#10633**: fix: resolve staged model dependencies per selected library section — closes #10324
- **#10635**: fix(sim): refuse a subckt override that an earlier library defeats — closes #10626
- **#10643**: fix: read models.param_file before the netlist when staging models — closes #10637
- **#10644**: fix(sim): follow ngspice search paths through split directory names — closes #10634 *(held: champion merge-risk hold: human evidence gate)*
- **#10646**: fix(sim): stop batch --resume reusing corners of a worker-resolved .lib — closes #10632
- **#10651**: fix(sim): keep a running batch shard's job across --resume — closes #10613
- **#10661**: fix(sim): stop batch --resume launching beside an unfinished job — closes #10652
- **#10666**: fix(sim): rerun a resumed local deck unit whose PDK file changed — closes #10656
- **#10672**: feat(sim): accept per-unit params on corners.units records — closes #10667
- **#10673**: fix(sim): reconcile batch jobs after a paid launch times out — closes #10665
- **#10683**: fix(sim): collect a running deck-list batch job on --resume — closes #10669
- **#10688**: feat(extract): measure resistance between declared ports on a net — closes #10675
- **#10690**: fix: time place-and-route's post-CTS sessions with propagated clocks — closes #10681
- **#10693**: fix: make a host-raising batch resume follow the receipt's job — closes #10663
- **#10696**: feat(sta): report the worst path of a named selection in klt sta — closes #10679
- **#10706**: feat: accept per-port I/O delay maps in place-and-route — closes #10678
- **#10723**: fix(gen): refuse gf180mcu diode PCell sizes whose draw never returns — closes #10532
- **#10735**: feat(pex): write one pin per label position in network mode — closes #10720
- **#10743**: fix(sim): batch deck lists use the physical-core pool, report width — closes #10710
- **#10750**: fix: refuse Magic output from klt cut and klt fill — closes #10748
- **#10751**: feat: report where a metal erc supply short is — closes #10716
- **#10757**: fix: re-expand inventory globs in the signoff manifest grade — closes #10732
- **#10765**: feat(sim): record a submit-only batch job before its upload and name it with a token — closes #10745
- **#10774**: fix(gen): refuse non-positive gate length on gf180mcu guard-ring FETs — closes #10768
- **#10780**: fix(netlist): refuse a deck naming the temporary netlist directory — closes #10777
- **#10781**: fix(drc): measure a MiM bottom plate's own lead in mim.space.1 — closes #10759
- **#10786**: fix: grade gf180mcu Metal5 as MetalTop on the 5LM variants — closes #10758
- **#10789**: fix(netlist): warn when xschem cannot open a symbol's include — closes #10785
- **#10795**: fix: escape stackup names in erc unknown antenna layer error — closes #10784
- **#10797**: fix: report a failed pex device-only leg instead of swallowing it — closes #10787
- **#10798**: fix: count inferred latches before dfflibmap in klt synthesize — closes #10775
- **#10802**: feat: support caller-scored functional regressions — closes #10800
- **#10808**: fix: show control characters in the klt erc no-circuit error as escapes — closes #10801
- **#10809**: fix: keep pex attach shard maps until every leg collects clean — closes #10804
- **#10810**: feat: record klt yield input digests and re-hash them with --check — closes #10807
- **#10823**: fix: escape test names in functional-verification text output — closes #10813
- **#10825**: feat(pex): add --check to re-verify a report's recorded inputs — closes #10806
- **#10826**: fix(lvs): name uncalled circuits in the topology.flattened disclosure — closes #10816
- **#10827**: fix: name anonymous layout devices by their wiring in the lvs rerun view — closes #10819
- **#10830**: fix: report lvs net.split and unmerged fingers as classifications — closes #10817
- **#10834**: docs(signoff): explain how item 1 binds a value a helper script reads — closes #10831
- **#10835**: feat(erc): let floating_gate_allowed entries pin the layout — closes #10829
- **#10836**: feat: answer klt extract --probe on FinFET decks — closes #10828
- **#10837**: fix: refuse a below-floor klayout module in extract and lvs — closes #10822
- **#10838**: fix: keep a deck report the engine_version pin refuses — closes #10833
- **#10843**: feat(benchmark): add layout protocol 2.0.0 with klt and bare arms

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6470**: klt sim: verify measurements[].noise mechanism on the batch backend once the runner image accepts noise benches (follow-up to #5553) *(curated)*
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)* *(held)*
- **#9367**: ci: narrow PR Python test matrix to 3.10 + 3.12 (2-way sharded), keep full 3.10–3.14 on merge_group + schedule *(curated)* *(held)*
- **#9369**: ci: shard + narrow PR Python test matrix (PR 2 of #9367) *(curated)* *(held)*
- **#9372**: extract: parasitics_compute, not device recognition, is the ~28 min of the post_route_spef extraction on a macro + filler top *(curated)* *(held)*
- **#9785**: Speed up GF180 Metal1 enclosure checks on dense routed layouts *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)* *(held)*
- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218 *(curated)* *(held)*
- **#10060**: klt mom: substrate eddy-current loss and frequency-dependent inductance (#10057 phase 3) *(curated)*
- **#10070**: klt gen: optional slotted patterned ground shield for spirals *(curated)*
- **#10166**: gen mos_array on gf180mcu draws 0.42 x 0.42 um tap pads, under the DF.9 minimum COMP area *(curated)*
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv *(curated)*
- **#10204**: place-and-route: a macros[].lib output arc with no transition tables ends the place stage in SIGSEGV (exit 139) with only a stack trace *(curated)*
- **#10288**: sim: netlist_overrides.subckt closure copy resolves nested relative includes beside the carrier, not as ngspice does *(curated)*
- **#10296**: klt draw: a finite coordinate outside the int32 database-unit range escapes as an uncaught TypeError/OverflowError instead of the error envelope *(curated)*
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude *(curated)*
- **#10324**: sim: unused nested model library sections can affect staged dependency resolution *(curated)*
- **#10357**: klt sim batch: $KLT_BATCH_MAX_JOB_SECONDS above the selected profile's ceiling is still accepted (follow-up to #10328) *(curated)*
- **#10366**: sky130 curated deck: enforce li.5 / licon.7 / m1.5 two-adjacent-edges enclosures and fix the diff/tap x.2c-everywhere angle limit *(curated)*
- **#10377**: sky130 blocks draw rpm coincident with poly_rs (rpm.3: 648 violations across three committed layouts) *(curated)* *(held)*
- **#10385**: sky130 deck: latch-up tap-distance, guard-ring and ESD layout rules still unchecked; remaining implementation scope after #3802 *(curated)*
- **#10405**: klt sim: other numeric request fields (supply_v, temperature_c, timeout_s, wall_clock_budget_s, k_sigma) still accept NaN/Infinity (follow-up to #10355) *(curated)*
- **#10414**: Library-layer stderr progress lines still exit 120 when klt's stderr reader has closed (lvs heartbeat, drc slow-rule/checkpoint notes) *(curated)*
- **#10417**: sky130: poly x.2 and metal x.3a edge-direction gaps are not disclosed (follow-up to #10389) *(curated)*
- **#10432**: klt artifact put --manifest: an unwritable manifest directory escapes as a PermissionError traceback, not an error envelope *(curated)*
- **#10445**: klt pex --digital-in-place accepts a testbench whose analysis never switches the declared source *(curated)*
- **#10448**: signoff: a check_failed item 5 row over an sta citation names no failing corner, slack or setup/hold side *(curated)*
- **#10450**: klt --version, klt --help and bare klt still exit 120 when the stdout reader has gone (writes outside emit_success) *(curated)*
- **#10464**: sim: deck-list staging resolves nested relative includes beside the carrier, not in ngspice's search order *(curated)*
- **#10485**: klt sim batch backend: a transient failure inside the launch step fails the submit at once instead of being retried under --wait-for-capacity *(curated)*
- **#10488**: klt sim --dry-run (deck list, batch): the report omits job_ceiling and the selected image_profile *(curated)*
- **#10521**: klt sim deck list on batch: environment.remote carries none of the client submit/launch/terminal/collect timestamps a corner report has *(curated)*
- **#10528**: sim: deck-list scan refuses .lib section headers ngspice reads: // comment, $c, + continuation, file reached two ways *(curated)*
- **#10531**: klt draw: very large shapes written to .oas read back wrong or unreadable while the command exits 0 *(curated)*
- **#10532**: gen --pdk-pcell: gf180mcu diode_dw2ps and diode_pw2dw never return with the vendor's default l and w *(curated)*
- **#10538**: klt lvs (subckt-call reference): an instance parameter the conversion does not map is dropped with no finding, so match hides a reference that simulates differently *(curated)*
- **#10544**: klt sim: a runner-resolved .include carries no digest, so an off-host report cannot say which include bytes the runner read *(curated)*
- **#10545**: klt netlist: an instance with an empty symbol reference is dropped and the run reports generated *(curated)*
- **#10546**: klt sim batch --resume re-runs a finished unsharded sweep that took more than one job *(curated)*
- **#10547**: klt netlist: a symbol that loads empty (failed generator, empty .sym) or a missing child schematic gives a wrong netlist and exit 0 *(curated)*
- **#10552**: klt netlist: an instance record with missing placement fields is dropped and the run reports generated *(curated)*
- **#10566**: klt sim: Ctrl-C after collection deletes a command-list batch job's collected outputs *(curated)*
- **#10567**: klt sim batch: a receipt that cannot be written leaves a paid job unrecorded, and --resume launches a second one *(curated)*
- **#10568**: klt lvs: the report pairs nets but not devices (device_correspondence) *(curated)*
- **#10569**: klt extract --check: the cheap check does not verify the written netlist against netlist_sha256 *(curated)*
- **#10571**: klt extract --parasitics: the written star carries no contact or via resistance, and the model text does not say so *(curated)*
- **#10575**: klt netlist: a wire record with no {...} takes the next record's braces, and that instance is lost with the run reporting generated *(curated)*
- **#10576**: pex --resistance-network: zero-ohm terminal pairs and an isolated second gate face send a solved net back to the legacy star *(curated)*
- **#10586**: klt netlist: a drawing or text record short of number fields and with no {...} takes the next line with it, and that instance is lost with the run reporting generated *(curated)*
- **#10590**: lvs: SIGSEGV (exit 139) in match_nets with anchor_top_level_pins on, when two top-level nets are swapped or the netlists mismatch *(curated)*
- **#10602**: klt sim: batch --resume never runs corners skipped by wall_clock_budget_s *(curated)*
- **#10604**: klt lvs: false mismatch between identical netlists when anonymous $n net names coincide on symmetric units *(curated)*
- **#10605**: klt sim --backend batch --resume pays for a second job when the job.json read is throttled *(curated)*
- **#10608**: klt lvs --engine klayout-runset: no top-only label scope, so instanced sub-cells' pin text joins the top-level net names and a strict-port runset fails an otherwise fully paired compare with port.name_mismatch on every port that passes through a sub-cell *(curated)*
- **#10610**: klt sim: sharded batch --resume never retries a shard in which no corner started, even after timeout_s or wall_clock_budget_s is raised *(curated)*
- **#10613**: klt sim --backend batch --resume launches a running shard again once a sibling shard has finished *(curated)*
- **#10625**: sim: off-host stager misses the directory of a second path to an already read include, and can ship a different file *(curated)*
- **#10626**: sim: netlist_overrides reports pass with the original subcircuit when an earlier .lib also defines it *(curated)*
- **#10632**: klt sim batch --resume mixes corners from two versions of a worker-resolved .lib without saying so *(curated)*
- **#10634**: klt sim: off-host staging searches an include directory with a space, ; or , that ngspice no longer searches *(curated)*
- **#10636**: sim: off-host staging searches a symlinked .lib file's own directory, where ngspice searches the real file's, and can ship a different model file *(curated)*
- **#10637**: sim: staged model dependencies ignore that models.param_file is read before the netlist *(curated)*
- **#10652**: klt sim --backend batch --resume pays for another job on every call when the deck has a worker-read .include and the first job is still running *(curated)*
- **#10656**: klt sim local --resume on a deck list reuses results after a PDK file changes *(curated)*
- **#10662**: klt mom: layered self term is far too small for a conductor on a layer much thinner than a panel *(curated)*
- **#10663**: klt sim --backend batch --resume --hosts N pays for new jobs while the first run's single job is still running *(curated)*
- **#10665**: klt sim batch: a client-side launch timeout reports failure for a job that launched and ran *(curated)*
- **#10667**: klt sim: corners.units records cannot carry params, so a per-point parameter value needs a params-by-exclude cross product *(curated)*
- **#10669**: klt sim deck list on batch: --resume pays for another job on every call while the first one is still running *(curated)*
- **#10675**: extract: measure resistance between named box or cell-edge ports on a rail *(curated)*
- **#10678**: klt place-and-route: I/O delays are one scalar against the first clock, so P&R cannot be given klt sta's per-port budgets *(curated)*
- **#10679**: klt sta: no read-only query for the slack of a named startpoint to endpoint when a worse path shares the endpoint *(curated)*
- **#10681**: klt place-and-route: route stage, corner sweep and spef_sta time a post-CTS design with ideal clocks *(curated)*
- **#10687**: klt sta: sdc_check reports match for an SDC input delay on a clock port the session leaves out *(curated)*
- **#10694**: extract: --resistance-graph overstates resistance where a narrow wire opens into wide metal *(curated)*
- **#10710**: sim batch deck list: omitting options.max_workers runs about 2 decks at a time, not the documented 8 *(curated)*
- **#10716**: klt erc: a metal erc.supply_short finding has no location (bbox, layer and islands are null) *(curated)*
- **#10720**: pex: two pin labels on one net are joined into one pin, so the route resistance between them reads zero *(curated)*
- **#10732**: klt signoff --manifest: an item stays met after a new file matches its inventory's glob *(curated)*
- **#10733**: klt exits 0 with a truncated, unreadable layout when the last block of a stream cannot be written *(curated)*
- **#10737**: IHP curated DRC decks: Gat.c, Gat.f, Cnt.j, pSD.i1 and pSD.j1 are neither checked nor disclosed, and the report does not say the list is partial *(curated)*
- **#10745**: klt sim --submit-only: a client stopped before the launch answers leaves no record of the job id it staged *(curated)*
- **#10748**: klt cut and klt fill overwrite a Magic input when -o is a .mag file in the same directory *(curated)*
- **#10749**: Magic input is read as 1 um per unit, so sizes can be 10 to 100 times too large with exit 0 *(curated)*
- **#10758**: gf180mcu curated deck grades Metal5 at 0.28 um width and space on 5LM variants, where the PDK deck applies MT.1 0.44 and MT.2a 0.46 *(curated)*
- **#10759**: gf180mcu curated deck: mim.space.1 misses a bottom-plate lead routed within 1.2 um of its own MIM plate (MIMTM.1) *(curated)*
- **#10764**: klt cut and klt fill replace their input when -o names it in other letter case, or as ~/ or file: *(curated)*
- **#10768**: gen --pdk-pcell: a negative gate length with a guard ring on gf180mcu nfet and pfet never returns *(curated)*
- **#10770**: klt sim: remaining text errors print request values raw (measurement names, missing files, report paths, job ids) *(curated)*
- **#10775**: synthesize: an accidental latch passes on Yosys 0.72 (structural.latches 0, exit 0) because dfflibmap now maps it *(curated)*
- **#10777**: klt netlist: a symbol that uses $netlist_dir gives a deck that includes a deleted temporary path, reported as generated *(curated)*
- **#10778**: klt extract/pex: four more text outputs print a name raw, so it can forge a line (pex --deck, testbench netlist, runset layout, parasitics_nets) *(curated)*
- **#10783**: Benchmark agents with and without klt on the same layout tasks *(curated)*
- **#10784**: klt erc: the unknown antenna_limits layer error lists stackup names raw, so a name can forge a status row *(curated)*
- **#10785**: klt netlist: an include xschem cannot open leaves the symbol's pin order, reported as generated *(curated)*
- **#10787**: klt pex --device-only-leg: a third leg whose batch submit fails leaves device_only_status error on every row with no cause, no sides evidence and exit 0 *(curated)*
- **#10788**: klt netlist --backend batch: the payload drops every warnings entry of the runner's report *(curated)* *(held)*
- **#10800**: functional-verification: no envelope for a bit-exact regression whose oracle is the caller's runner (bare replay bench plus golden model), so signoff item 5 stays no_evidence *(curated)*
- **#10801**: erc: a hostile top cell name in the layout can add fake result rows through the 'no circuit named' error *(curated)*
- **#10804**: klt pex --attach: a failed or partial sharded leg loses its batch-shards.json, so its paid jobs cannot be collected again *(curated)*
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line *(curated)* *(held)*
- **#10806**: klt pex --check: re-verify a pex report's recorded input digests, for item-8 envelope_checks *(curated)*
- **#10807**: klt yield: record input digests and add --check, for item-8 envelope_checks *(curated)*
- **#10813**: functional-verification: a test name with a line break can fake a [passed] line in the text output *(curated)*
- **#10816**: lvs: topology.flattened counts device-less cells as top-level circuits and names none of them *(curated)*
- **#10817**: lvs: in a flat block compare net.split, net.merged and device.unmerged_fingers describe the comparer's collateral, not layout differences *(curated)*
- **#10819**: lvs canonical view: layout_structural_id still depends on per-run anonymous device handles *(curated)*
- **#10822**: extract: 0.9.1 crashes with AttributeError on klayout 0.28.x (Netlist has no top_circuits) *(curated)*
- **#10828**: klt erc: a floating_gate_allowed box needs a per-gate attribution the tool cannot produce (no point-to-net probe on a FinFET deck; reported gates merge fingers across rows) *(curated)*
- **#10829**: klt erc: floating_gate_allowed boxes are bound to coordinates only, so a different gate that lands in an old box on a new layout is excused silently *(curated)*
- **#10831**: signoff --attest: item-1 sources are bound whole, so a comment-only edit to a helper drifts the evidence while the one value the flow consumes is unchanged *(curated)*
- **#10832**: klt signoff --attest: no way to ask which inventories bind a file, so the cost of editing a member first appears as a red --check *(curated)*
- **#10833**: klt sim decks: with an engine_version pin, --attach collects every unit and then exits engine_version_unmet when no unit reported a version *(curated)*
- **#10839**: extract: a layout label with a line break can fake a probe result line in the text output *(curated)* *(held)*
- **#10845**: netlist: PDK device symbols resolve on current but not on 0.8.0 with identical --pdk/--rcfile, and the unresolved-symbol error never prints the search path it used *(curated)*
- **#10848**: klt sim: sharded capacity refusals print only the code, not the limit *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 2 |
| Very important | 0 |
| Important | 5 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 2 |
| In Progress (`loom:building`) | 41 |
| Held, no other bucket | 62 |
| PRs awaiting review | 5 |
| Approved PRs awaiting merge | 74 |
| Curated | 122 |
| Architect / Hermit proposals | 1 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

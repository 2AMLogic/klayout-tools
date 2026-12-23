# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-22T19:39:36Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#8497**: ci: move CodeQL to advanced setup and path-gate the Rust leg *(held: champion critical-file hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(held)*
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1)

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#10237**: klt sta: a clock period of Infinity or NaN passes validation; Infinity hangs the engine

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #6269 (held)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push — open PR #8497 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#9443**: klt pex: model_set mismatch reports pass without warnings; regression-cover gf180mcu NAT+Dualgate native binding
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1)
- **#10070**: klt gen: optional slotted patterned ground shield for spirals
- **#10147**: MoM full-wave layout: remove the unused straight-wire summaries for windings
- **#10166**: gen mos_array on gf180mcu draws 0.42 x 0.42 um tap pads, under the DF.9 minimum COMP area
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv
- **#10200**: klt sim decks: a split collected with --attach reports no per-shard worker facts (instance type, engine banner, elapsed)
- **#10204**: place-and-route: a macros[].lib output arc with no transition tables ends the place stage in SIGSEGV (exit 139) with only a stack trace
- **#10229**: sim: nested relative .include resolution differs from ngspice (stager, mismatch-gated copy, flatten)
- **#10246**: klt sim: netlist_closure records a gitignored in-repo include as external with a null path
- **#10263**: check text output writes control characters from a committed report's recorded paths to the terminal raw
- **#10273**: Warn when gf180mcu high-sheet res_array spacing violates HRES.3
- **#10293**: klt sim decks: engine outlives a runner-only SIGTERM/SIGKILL on macOS (follow-up to #10199)
- **#10296**: klt draw: a finite coordinate outside the int32 database-unit range escapes as an uncaught TypeError/OverflowError instead of the error envelope
- **#10301**: Tighten require_digital_in_place: bind the declared cell to the manifest and refuse static switching stimuli
- **#10311**: klt sim commands batch: unwritable --outdir is found only after the remote job ran, discarding its outputs
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude
- **#10318**: Native cross-check guards: pins match commented-out node ids; snapshot drift failure hides the ids
- **#10321**: place-and-route: FinFET post_route_spef silently drops nets that reach only an abstract-only hard macro
- **#10329**: sim: local --resume reuses corners after the ngspice version changes
- **#10332**: signoff --attest text output prints the inventory description's control characters raw
- **#10342**: Direct stderr diagnostics still exit 120 when klt's stderr reader has closed (sim/netlist usage errors, version --require)
- **#10343**: sim: off-host stager reads an unquoted .include target as the rest of the line; ngspice reads the first token
- **#10348**: curated gf180mcu deck: Vn.3d/Vn.4c untranscribed and described as a narrow-metal end-of-line rule
- **#10355**: klt sim: a NaN or infinite measurements[].limits bound passes validation and grades silently (NaN passes every value)
- **#10357**: klt sim batch: $KLT_BATCH_MAX_JOB_SECONDS above the selected profile's ceiling is still accepted (follow-up to #10328)
- **#10363**: bench: GF180 generator execs a non-Python klt shebang target (silent exit 0) or tracebacks on a binary klt
- **#10366**: sky130 curated deck: enforce li.5 / licon.7 / m1.5 two-adjacent-edges enclosures and fix the diff/tap x.2c-everywhere angle limit
- **#10367**: sky130 curated deck: enforce disclosed hvnwell.8, capm.8, licon.1b/c, rpm.3, rpm.7 and poly.9 (split from #10366)
- **#10369**: klt pex: the extracted netlist defaults to <layout>.spice, so an --extract-only pass overwrites a committed klt extract netlist
- **#10375**: klt sim decks: the pre-submit ceiling check sizes the whole list as one unit and ignores --max-units-per-job and job_ceiling_check split
- **#10376**: Recover completed corner results after a batch job reaches the whole-job ceiling
- **#10377**: sky130 blocks draw rpm coincident with poly_rs (rpm.3: 648 violations across three committed layouts)
- **#10379**: klt erc: asserted substrate boxes cannot subtract drawn well layers, so a partitioned substrate tie goes stale with the layout
- **#10380**: klt extract (sky130 deck): a drawn met1 resistor is written with model name res_generic_m1, which the PDK ngspice library does not define
- **#10385**: sky130 deck: latch-up tap-distance, guard-ring and ESD layout rules still unchecked; remaining implementation scope after #3802
- **#10388**: klt sim commands batch: a failed-unit report echoes an earlier run's outputs from the reused unit directory
- **#10389**: Curated decks: add an edge-orientation check for rules such as sky130 x.2
- **#10397**: klt sim decks: a report names each unit's outputs but not their content, so an earlier report cannot be held against its files once the outdir is reused
- **#10401**: klt sim commands: unit ids differing only by case share one output directory on a case-insensitive filesystem, and one unit's outputs are lost
- **#10403**: gen res_array (gf180mcu high-sheet): Pplus drawn off the 0.005 um grid at on-grid spacing_um such as 0.395/0.405
- **#10405**: klt sim: other numeric request fields (supply_v, temperature_c, timeout_s, wall_clock_budget_s, k_sigma) still accept NaN/Infinity (follow-up to #10355)
- **#10412**: klt draw: array.count is unbounded, so a zero pitch can spin instead of erroring
- **#10415**: klt with stderr fd closed: error envelope exits 1 instead of its code, and diagnostics fall through to stdout (breaks --format json)
- **#10416**: klt artifact put: merging into an existing manifest re-stamps the producer of entries it did not store, so the manifest cannot stay append-only
- **#10418**: klt sim decks: deck ids differing only by letter case share one unit directory on a case-insensitive filesystem, and one unit's outputs are lost
- **#10421**: klt draw: a >4300-digit JSON integer in --params escapes as a ValueError traceback, not an error envelope
- **#10423**: ERC: disclose the gate population behind floating-gate counts when filler joins gate nets
- **#10424**: klt --check exits 120 with a BrokenPipeError traceback when its stdout reader has closed
- **#10428**: klt draw/gen: a deeply nested JSON document in --params escapes as a RecursionError traceback, not an error envelope
- **#10432**: klt artifact put --manifest: an unwritable manifest directory escapes as a PermissionError traceback, not an error envelope
- **#10448**: signoff: a check_failed item 5 row over an sta citation names no failing corner, slack or setup/hold side
- **#10451**: klt verbs on the shared request loader: a deeply nested JSON file escapes as a RecursionError traceback, not an error envelope
- **#10453**: klt artifact get -o: an unwritable output directory escapes as a PermissionError traceback, not a write_failed envelope
- **#10454**: test flake: CI wall-clock budget breach on ASAP7 DRC deck fixtures (PR #10437, 308s vs 254s)
- **#10459**: klt version --format json lists verbs but not their options, so a caller needing a newer option must grep --help text
- **#10460**: klt signoff --manifest: sta and functional-verification citations stay met after their inputs are edited (input_verified false or null never refuses)
- **#10461**: test flake: test_runner_only_termination_stops_every_engine[local-Signals.SIGTERM] fails on Tests (Python 3.10)
- **#10462**: klt signoff still accepts pre-#9443 pex reports that pass with a model_set mismatch
- **#10463**: klt formal/eval/signoff: their own JSON decoders still let a too-deep document escape as a RecursionError traceback
- **#10465**: klt artifact get: a local write failure mid-download (disk full, file-size limit) is reported as transfer_failed, not write_failed
- **#10474**: klt artifact get: a download the store cuts short is reported as hash_mismatch, not transfer_failed
- **#10475**: klt sim batch: a submit is refused for pool capacity for the whole wait budget while --list-jobs shows free capacity, and another image profile launches at once
- **#10476**: functional-verification: a -T in options.build_args overrides options.sdf.corner while the report still echoes it
- **#10478**: signoff --manifest text report prints a citation label's control characters raw on the input CHANGED member line
- **#10480**: klt sta: clock_propagation reports only the first declared clock of a multi-clock propagated request
- **#10481**: klt extract/pex: text-mode write errors print control characters from the output path unescaped
- **#10483**: klt precheck/clip/report and --check: CLI JSON decoders outside the shared loaders still let a too-deep or over-long-int document escape as a traceback
- **#10485**: klt sim batch backend: a transient failure inside the launch step fails the submit at once instead of being retried under --wait-for-capacity
- **#10486**: place-and-route: report each macro edge's pin count against the tracks in the gap it faces
- **#10491**: CI flake in Install ngspice on Python 3.12 during apt index refresh
- **#10492**: gen --pdk-pcell: a vendor PCell that reads a PDK-variant environment variable fails unless the caller exports it, although --pdk names the variant
- **#10495**: Escape report labels in the remaining signoff tier text diagnostics
- **#10496**: klt economy: report union utilization for selected placements in a declared boundary

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#10236**: fix: size gf180mcu ringless tap pads to the DF.9 minimum COMP area *(held)*
- **#10250**: fix(place-and-route): refuse delay-only macro liberty output arcs *(held)*
- **#10274**: feat(gen): add a patterned ground shield to spiral inductors *(held)*
- **#10484**: fix(functional-verification): refuse -T build args with options.sdf
- **#10489**: fix: report undecodable flag/report JSON through the error envelope
- **#10490**: fix: escape citation labels in changed-member warnings
- **#10497**: feat(sta): report propagated-clock evidence for every port clock
- **#10499**: fix(sim): stop POSIX deck engines when their runner dies
- **#10503**: fix(ci): switch apt mirrors when an index refresh hits its cap
- **#10504**: fix: supply GF_PDK_OPTION to gf180mcu vendor PCells from the resolved PDK variant

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#8497**: ci: move CodeQL to advanced setup and path-gate the Rust leg *(held: champion critical-file hold)*
- **#10287**: fix: escape report control characters in --check text output — closes #10263
- **#10289**: fix(sim): resolve nested relative includes in ngspice's search order
- **#10303**: feat(sim): report each split deck shard's own worker facts and launch facts — closes #10200
- **#10352**: fix(sim): rerun every local corner when --resume meets another ngspice — closes #10329
- **#10370**: feat(drc): check sky130 poly resistor enclosure and spacing — closes #10367
- **#10371**: fix(pex): write extract-only netlist under the PEX work directory — closes #10369
- **#10373**: feat(mom): add a validated layered-media Green's function and dielectric stack spec — closes #10058
- **#10383**: fix(sim): size deck-list batch jobs by their planned slices — closes #10375
- **#10384**: chore(blocks): refresh the sky130 comparator canary mirror
- **#10386**: test: close comment and drift gaps in native cross-check guards — closes #10318
- **#10387**: fix(sim): read an unquoted include target as its first token — closes #10343
- **#10390**: fix: refuse an unusable command-list batch outdir before submission — closes #10311
- **#10391**: chore(loom): resync installed Loom to v0.20.165
- **#10392**: fix(sim): refuse non-finite limits and plausibility bounds — closes #10355
- **#10393**: fix(draw): bound coordinates to the signed 32-bit database-unit range — closes #10296
- **#10394**: feat: let asserted substrate boxes subtract drawn well layers in klt erc — closes #10379
- **#10395**: fix(gen): warn when gf180mcu high-sheet res_array bars are drawn closer than HRES.3 — closes #10273
- **#10396**: fix(sim): clear stale unit outputs on batch failure — closes #10388
- **#10398**: feat(drc): disclose sky130 latch-up and ESD gaps and name their markers — closes #10385
- **#10399**: fix: keep exit codes for direct stderr diagnostics without a reader — closes #10342
- **#10400**: feat(drc): check merged boundary edge orientation — closes #10389
- **#10404**: fix(sim): record deck unit content hashes in reports — closes #10397
- **#10406**: fix: write sky130 metal resistors under their PDK model name — closes #10380
- **#10407**: fix: refuse command-list unit ids that differ only by letter case — closes #10401
- **#10408**: fix: recover graded corners after a batch job timeout — closes #10376
- **#10409**: fix(gen): keep resistor array mask enclosures on the manufacturing grid — closes #10403
- **#10411**: feat(drc): transcribe gf180mcu's conditional via side overlap — closes #10348
- **#10413**: feat(drc): enforce sky130 li.5, licon.7 and m1.5 and split the diff/tap angle limit — closes #10366
- **#10419**: fix(draw): cap each shape array at 1,000,000 placements — closes #10412
- **#10422**: feat: add --keep-existing-producer to artifact put and report the merge — closes #10416
- **#10425**: fix: refuse deck-list unit ids that collide by letter case or Unicode normalization — closes #10418
- **#10426**: fix: give klt a null-device stderr when descriptor 2 is closed at launch — closes #10415
- **#10433**: feat(erc): disclose what gate_count counts in the report — closes #10423
- **#10434**: fix: keep abstract-only macro nets in the FinFET post-route SPEF — closes #10321
- **#10435**: fix: report over-long JSON ints in draw/gen --params via the envelope — closes #10421
- **#10437**: fix(bench): start only a Python interpreter behind klt in the GF180 generator — closes #10363
- **#10438**: fix: show control characters in the signoff --attest description line as escapes — closes #10332
- **#10439**: fix: keep klt's report exit code when its stdout reader has closed — closes #10424
- **#10443**: fix(sim): refuse non-finite numbers in more numeric request fields — closes #10405
- **#10446**: fix: report an unwritable artifact put manifest as write_failed — closes #10432
- **#10447**: fix: bind require_digital_in_place to a named cell and refuse static switching cards — closes #10301
- **#10449**: refactor(mom): store one full-wave geometry per request conductor — closes #10147
- **#10452**: fix: report too-deep JSON in draw/gen --params via the envelope — closes #10428
- **#10455**: fix: report deeply nested JSON through the shared request loaders — closes #10451
- **#10456**: fix: report an unwritable artifact get output as write_failed — closes #10453
- **#10457**: fix(pex): report not_checked when the two legs' model sets differ — closes #9443
- **#10458**: feat(signoff): name the failing sta corners on a check_failed row — closes #10448
- **#10466**: fix: stop reading failed CI jobs as wall-clock duration samples — closes #10454
- **#10467**: test: handle engines reaped during procfs reads — closes #10461
- **#10469**: feat(version): add --require-option to feature-detect a CLI option — closes #10459
- **#10471**: fix(signoff): refuse a passing pex report whose model sets differ — closes #10462
- **#10472**: fix: report a local write failure mid-download as write_failed in artifact get — closes #10465
- **#10473**: fix(signoff): refuse sta and functional-verification input drift — closes #10460
- **#10477**: fix(cli): report undecodable JSON from per-verb decoders through the error envelope — closes #10463
- **#10479**: fix(artifact): report a download the store cuts short as transfer_failed — closes #10474
- **#10482**: fix: explain batch launch limits and fleet budget headroom — closes #10475
- **#10487**: feat(sim): add --closure-ignored-paths to name Git-ignored netlist closure entries — closes #10246

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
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
- **#9443**: klt pex: model_set mismatch reports pass without warnings; regression-cover gf180mcu NAT+Dualgate native binding *(curated)*
- **#9785**: Speed up GF180 Metal1 enclosure checks on dense routed layouts *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9946**: klt place-and-route: no request field lets the PDN reach the die boundary, so a block that must abut copies of itself is left as supply islands *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)* *(held)*
- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218 *(curated)* *(held)*
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1) *(curated)*
- **#10070**: klt gen: optional slotted patterned ground shield for spirals *(curated)*
- **#10166**: gen mos_array on gf180mcu draws 0.42 x 0.42 um tap pads, under the DF.9 minimum COMP area *(curated)*
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv *(curated)*
- **#10200**: klt sim decks: a split collected with --attach reports no per-shard worker facts (instance type, engine banner, elapsed) *(curated)*
- **#10204**: place-and-route: a macros[].lib output arc with no transition tables ends the place stage in SIGSEGV (exit 139) with only a stack trace *(curated)*
- **#10229**: sim: nested relative .include resolution differs from ngspice (stager, mismatch-gated copy, flatten) *(curated)*
- **#10237**: klt sta: a clock period of Infinity or NaN passes validation; Infinity hangs the engine *(curated)*
- **#10246**: klt sim: netlist_closure records a gitignored in-repo include as external with a null path *(curated)*
- **#10263**: check text output writes control characters from a committed report's recorded paths to the terminal raw *(curated)*
- **#10273**: Warn when gf180mcu high-sheet res_array spacing violates HRES.3 *(curated)*
- **#10293**: klt sim decks: engine outlives a runner-only SIGTERM/SIGKILL on macOS (follow-up to #10199) *(curated)*
- **#10296**: klt draw: a finite coordinate outside the int32 database-unit range escapes as an uncaught TypeError/OverflowError instead of the error envelope *(curated)*
- **#10301**: Tighten require_digital_in_place: bind the declared cell to the manifest and refuse static switching stimuli *(curated)*
- **#10311**: klt sim commands batch: unwritable --outdir is found only after the remote job ran, discarding its outputs *(curated)*
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude *(curated)*
- **#10318**: Native cross-check guards: pins match commented-out node ids; snapshot drift failure hides the ids *(curated)*
- **#10321**: place-and-route: FinFET post_route_spef silently drops nets that reach only an abstract-only hard macro *(curated)*
- **#10329**: sim: local --resume reuses corners after the ngspice version changes *(curated)*
- **#10332**: signoff --attest text output prints the inventory description's control characters raw *(curated)*
- **#10342**: Direct stderr diagnostics still exit 120 when klt's stderr reader has closed (sim/netlist usage errors, version --require) *(curated)*
- **#10343**: sim: off-host stager reads an unquoted .include target as the rest of the line; ngspice reads the first token *(curated)*
- **#10348**: curated gf180mcu deck: Vn.3d/Vn.4c untranscribed and described as a narrow-metal end-of-line rule *(curated)*
- **#10355**: klt sim: a NaN or infinite measurements[].limits bound passes validation and grades silently (NaN passes every value) *(curated)*
- **#10357**: klt sim batch: $KLT_BATCH_MAX_JOB_SECONDS above the selected profile's ceiling is still accepted (follow-up to #10328) *(curated)*
- **#10363**: bench: GF180 generator execs a non-Python klt shebang target (silent exit 0) or tracebacks on a binary klt *(curated)*
- **#10366**: sky130 curated deck: enforce li.5 / licon.7 / m1.5 two-adjacent-edges enclosures and fix the diff/tap x.2c-everywhere angle limit *(curated)*
- **#10367**: sky130 curated deck: enforce disclosed hvnwell.8, capm.8, licon.1b/c, rpm.3, rpm.7 and poly.9 (split from #10366) *(curated)*
- **#10369**: klt pex: the extracted netlist defaults to <layout>.spice, so an --extract-only pass overwrites a committed klt extract netlist *(curated)*
- **#10375**: klt sim decks: the pre-submit ceiling check sizes the whole list as one unit and ignores --max-units-per-job and job_ceiling_check split *(curated)*
- **#10376**: Recover completed corner results after a batch job reaches the whole-job ceiling *(curated)*
- **#10377**: sky130 blocks draw rpm coincident with poly_rs (rpm.3: 648 violations across three committed layouts) *(curated)*
- **#10379**: klt erc: asserted substrate boxes cannot subtract drawn well layers, so a partitioned substrate tie goes stale with the layout *(curated)*
- **#10380**: klt extract (sky130 deck): a drawn met1 resistor is written with model name res_generic_m1, which the PDK ngspice library does not define *(curated)*
- **#10385**: sky130 deck: latch-up tap-distance, guard-ring and ESD layout rules still unchecked; remaining implementation scope after #3802 *(curated)*
- **#10388**: klt sim commands batch: a failed-unit report echoes an earlier run's outputs from the reused unit directory *(curated)*
- **#10389**: Curated decks: add an edge-orientation check for rules such as sky130 x.2 *(curated)*
- **#10397**: klt sim decks: a report names each unit's outputs but not their content, so an earlier report cannot be held against its files once the outdir is reused *(curated)*
- **#10401**: klt sim commands: unit ids differing only by case share one output directory on a case-insensitive filesystem, and one unit's outputs are lost *(curated)*
- **#10403**: gen res_array (gf180mcu high-sheet): Pplus drawn off the 0.005 um grid at on-grid spacing_um such as 0.395/0.405 *(curated)*
- **#10405**: klt sim: other numeric request fields (supply_v, temperature_c, timeout_s, wall_clock_budget_s, k_sigma) still accept NaN/Infinity (follow-up to #10355) *(curated)*
- **#10412**: klt draw: array.count is unbounded, so a zero pitch can spin instead of erroring *(curated)*
- **#10415**: klt with stderr fd closed: error envelope exits 1 instead of its code, and diagnostics fall through to stdout (breaks --format json) *(curated)*
- **#10416**: klt artifact put: merging into an existing manifest re-stamps the producer of entries it did not store, so the manifest cannot stay append-only *(curated)*
- **#10418**: klt sim decks: deck ids differing only by letter case share one unit directory on a case-insensitive filesystem, and one unit's outputs are lost *(curated)*
- **#10421**: klt draw: a >4300-digit JSON integer in --params escapes as a ValueError traceback, not an error envelope *(curated)*
- **#10423**: ERC: disclose the gate population behind floating-gate counts when filler joins gate nets *(curated)*
- **#10424**: klt --check exits 120 with a BrokenPipeError traceback when its stdout reader has closed *(curated)*
- **#10428**: klt draw/gen: a deeply nested JSON document in --params escapes as a RecursionError traceback, not an error envelope *(curated)*
- **#10432**: klt artifact put --manifest: an unwritable manifest directory escapes as a PermissionError traceback, not an error envelope *(curated)*
- **#10448**: signoff: a check_failed item 5 row over an sta citation names no failing corner, slack or setup/hold side *(curated)*
- **#10451**: klt verbs on the shared request loader: a deeply nested JSON file escapes as a RecursionError traceback, not an error envelope *(curated)*
- **#10453**: klt artifact get -o: an unwritable output directory escapes as a PermissionError traceback, not a write_failed envelope *(curated)*
- **#10454**: test flake: CI wall-clock budget breach on ASAP7 DRC deck fixtures (PR #10437, 308s vs 254s) *(curated)*
- **#10459**: klt version --format json lists verbs but not their options, so a caller needing a newer option must grep --help text *(curated)*
- **#10460**: klt signoff --manifest: sta and functional-verification citations stay met after their inputs are edited (input_verified false or null never refuses) *(curated)*
- **#10461**: test flake: test_runner_only_termination_stops_every_engine[local-Signals.SIGTERM] fails on Tests (Python 3.10) *(curated)*
- **#10462**: klt signoff still accepts pre-#9443 pex reports that pass with a model_set mismatch *(curated)*
- **#10463**: klt formal/eval/signoff: their own JSON decoders still let a too-deep document escape as a RecursionError traceback *(curated)*
- **#10465**: klt artifact get: a local write failure mid-download (disk full, file-size limit) is reported as transfer_failed, not write_failed *(curated)*
- **#10474**: klt artifact get: a download the store cuts short is reported as hash_mismatch, not transfer_failed *(curated)*
- **#10475**: klt sim batch: a submit is refused for pool capacity for the whole wait budget while --list-jobs shows free capacity, and another image profile launches at once *(curated)*
- **#10476**: functional-verification: a -T in options.build_args overrides options.sdf.corner while the report still echoes it *(curated)*
- **#10478**: signoff --manifest text report prints a citation label's control characters raw on the input CHANGED member line *(curated)*
- **#10480**: klt sta: clock_propagation reports only the first declared clock of a multi-clock propagated request *(curated)*
- **#10481**: klt extract/pex: text-mode write errors print control characters from the output path unescaped *(curated)*
- **#10483**: klt precheck/clip/report and --check: CLI JSON decoders outside the shared loaders still let a too-deep or over-long-int document escape as a traceback *(curated)*
- **#10485**: klt sim batch backend: a transient failure inside the launch step fails the submit at once instead of being retried under --wait-for-capacity *(curated)*
- **#10486**: place-and-route: report each macro edge's pin count against the tracks in the gap it faces *(curated)*
- **#10491**: CI flake in Install ngspice on Python 3.12 during apt index refresh *(curated)*
- **#10492**: gen --pdk-pcell: a vendor PCell that reads a PDK-variant environment variable fails unless the caller exports it, although --pdk names the variant *(curated)*
- **#10495**: Escape report labels in the remaining signoff tier text diagnostics *(curated)*
- **#10496**: klt economy: report union utilization for selected placements in a declared boundary *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 2 |
| Important | 2 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 1 |
| In Progress (`loom:building`) | 75 |
| Held, no other bucket | 52 |
| PRs awaiting review | 10 |
| Approved PRs awaiting merge | 58 |
| Curated | 91 |
| Architect / Hermit proposals | 1 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

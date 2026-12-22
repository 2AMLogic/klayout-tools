# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-21T22:08:13Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#8497**: ci: move CodeQL to advanced setup and path-gate the Rust leg *(held: champion critical-file hold)*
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
- **#10228**: klt sim: measurements[].limits accepts strings and booleans; a string bound crashes after the run, a boolean grades as 0/1

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #6269 (held)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push — open PR #8497 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#9785**: Speed up GF180 Metal1 enclosure checks on dense routed layouts
- **#10134**: pex: measure-command stderr forwarding couples the measurement to klt's stderr consumer (stalled reader turns a pass into a timeout / hang)
- **#10150**: pex: measure-command stderr is retained in memory in full; RSS grows without bound with a chatty harness
- **#10155**: place-and-route: engine_version is silently null when the 5 s openroad -version probe times out (container wrapper on a loaded host)
- **#10165**: gf180mcu curated deck: DF.9, DF.18 and PP.9 are neither checked nor listed in coverage.unmodeled_rules
- **#10166**: gen mos_array on gf180mcu draws 0.42 x 0.42 um tap pads, under the DF.9 minimum COMP area
- **#10168**: gen res_array generic on gf180mcu fails PRES.5, PRES.6 and PP.9 at every width, and its default width is under PRES.1
- **#10169**: drc --engine klayout: deck tree identity leaves out rule files loaded through a directory glob
- **#10174**: extract --abstract-cells --abstract-cell-lef: nets on antenna diodes are joined into VGND through VNB again since #9969 (0.10.8, 0.10.9)
- **#10175**: sim monte_carlo.instances: refused on the batch and remote backends, and blind to devices in an included file, so a fleet-only host cannot attribute a spread to a device group
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv
- **#10180**: klt pdk corners: no corner-family grouping for ihp-sg13g2, and the empty answer exits 0
- **#10181**: klt signoff --manifest: a drc citation grades met when the cited layout has drifted (input_verified: false is computed but never refuses)
- **#10182**: signoff require_coverage_disclosure: a drc report's unmodeled_rules and approximated_rules cannot be declared, so the ratchet never compares them
- **#10185**: klt sta: spef/def can only be local paths relative to the request, so a request cannot name stored (artifact-store) evidence
- **#10187**: sim monte_carlo: request preparation resolves the PDK once per sample per model section
- **#10191**: klt sim: a step-scoped .meas card is reported at seven digits whatever measureprec is set
- **#10192**: klt sta: no virtual clock, so an input from an external asynchronous domain cannot be given a launch clock and its capture pin stays an unconstrained endpoint
- **#10193**: klt sta: outputs of a block that forwards its clock cannot be timed against the forwarded clock port (no generated clock on a port, and output_delays[].clock rejects generated clocks)
- **#10194**: equiv: a request can name a liberty only by path, with no pdk.cell_library/corner resolution, so a committed gate-level request is not machine-independent
- **#10195**: equiv: a liberty linked with an absolute target passes request validation, then a WASI-sandboxed yosys reports it 'not found or is a directory'
- **#10198**: klt sim batch: no request key for on-demand capacity, so a long single-unit deck cannot be kept from a Spot reclaim
- **#10199**: klt sim decks: a unit cut off from outside the runner (Spot reclaim, job-ceiling kill) leaves no transcript
- **#10200**: klt sim decks: a split collected with --attach reports no per-shard worker facts (instance type, engine banner, elapsed)
- **#10203**: place-and-route: the row cut around a hard macro is fixed at OpenROAD's 2 um default; on gf180mcu 9t5v0 the end cap's N-well lands inside the macro outline and the response stays green
- **#10204**: place-and-route: a macros[].lib output arc with no transition tables ends the place stage in SIGSEGV (exit 139) with only a stack trace
- **#10205**: place-and-route: a macros[].lef outside the working directory is read by klt but not mounted by the Docker launcher (ORD-0001 ... does not exist)
- **#10206**: klt sim: no measurement form for a transition time between fractions of an edge's own measured levels
- **#10207**: klt extract --parasitics: no way to scope the pass to an unlabelled net in one run (placeholder names are only known after an extraction)
- **#10214**: gen res_array high-sheet flavours (1k/2k/3k) on gf180mcu draw no Pplus, so the native HRES rules never select the body and DRC reports it clean
- **#10216**: klt erc: a --pdk (antenna-graded) run has no committable form — --omit-antenna-tables is refused once a level is graded, so the only graded report is the full per-gate gates[] table
- **#10217**: Document Sky130 upper-metal antenna limits for klt erc
- **#10218**: klt erc --check: an echoed input that cannot be located reports status "drifted" with actual: null and no input_not_found diagnostic (spec resolves against cwd, a repo-scoped file against the report's checkout)
- **#10226**: synthesize: instance_count moves with the order of register declarations in the source, and the single reported figure carries no indication of that band
- **#10229**: sim: nested relative .include resolution differs from ngspice (stager, mismatch-gated copy, flatten)
- **#10231**: klt yield-threshold: no distribution-free threshold estimate when the normal-CDF goodness of fit is rejected
- **#10234**: lvs: layout-side "device class could not be mapped to a counterpart" rows are emitted in set order, so the JSON report bytes vary with PYTHONHASHSEED (0.10.9; 0.9.2 sorted them)
- **#10235**: extract: dead_metal[] reports a recognised inductor device's own internal underpass via array as "joins no extracted net" (0.10.9 sg13g2)
- **#10237**: klt sta: a clock period of Infinity or NaN passes validation; Infinity hangs the engine
- **#10242**: docs(erc): synopsis --pdk bullet still says omitted means not_checked/exit 4
- **#10243**: signoff coverage ratchet reads a non-list reported coverage field as empty, so item 3 grades met
- **#10244**: Friction: no klt verb produces the coupled post-layout run (analog block extracted with a routed digital block placed beside it and switching), so the T1 item 7 mixed-signal claim can only be declared as a gap -- the remaining capability after #9559 / #9570
- **#10247**: docs(erc): Two verdicts / Exit codes still say a --pdk-less run is always not_checked/exit 4
- **#10249**: klt synthesize: a non-finite clock period escapes as an uncaught OverflowError/ValueError instead of the error envelope
- **#10257**: functional-verification options.sdf: split transcript line makes the dropped timingcheck count depend on run directory path length
- **#10263**: check text output writes control characters from a committed report's recorded paths to the terminal raw

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#10215**: feat(sim): gate monte_carlo.instances off-host and in flat includes
- **#10223**: feat: mount out-of-cwd OpenROAD inputs in the Docker wrapper
- **#10225**: fix(equiv): resolve linked liberty paths and hint on linked inputs
- **#10236**: fix: size gf180mcu ringless tap pads to the DF.9 minimum COMP area
- **#10248**: feat(extract): accept probe:<name> in --parasitics-net/--critical-net
- **#10250**: fix(place-and-route): refuse delay-only macro liberty output arcs
- **#10251**: fix: refuse non-finite clock periods in klt sta request validation
- **#10253**: docs(erc): qualify when a run without --pdk is not_checked
- **#10255**: feat: add link verdict and empirical crossings to yield-threshold
- **#10259**: fix(gen): draw gf180mcu high-sheet resistors for the native HRES deck
- **#10260**: feat: control the row cut around hard macros and report end-cap wells inside them
- **#10261**: fix: sort lvs class-level topology rows by device class
- **#10262**: feat(pex): add --digital-in-place and the item-7 opt-in

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#8497**: ci: move CodeQL to advanced setup and path-gate the Rust leg *(held: champion critical-file hold)*
- **#10140**: fix: decouple PEX measurements from stderr backpressure — closes #10134
- **#10146**: build(deps): Bump astral-sh/setup-uv from 10.4.0 to 10.4.2 in the github-actions group across 1 directory *(held: champion critical-file hold)*
- **#10158**: fix(pex): bound the measure-command stderr held in memory — closes #10150
- **#10188**: fix: resolve place-and-route engine_version from stage logs first — closes #10155
- **#10201**: perf(sim): resolve each model-library ref once per Monte Carlo request scan — closes #10187
- **#10202**: fix(drc): disclose every untranscribed gf180mcu native rule id — closes #10165
- **#10210**: fix(signoff): refuse drc/extract/erc citations on a drifted layout — closes #10181
- **#10211**: feat(pdk): scan ihp-sg13g2 per-family corner decks and give empty answers a status — closes #10180
- **#10213**: feat: accept artifact: URIs for klt sta def, verilog and spef inputs — closes #10185
- **#10219**: fix(drc): pin rule files a deck loads through a Dir glob — closes #10169
- **#10220**: docs(sim): document the seven-digit cap on step-scoped .meas cards — closes #10191
- **#10221**: feat(sim): measure transition times between fractions of measured levels — closes #10206
- **#10222**: feat(sta): add virtual clocks for asynchronous input domains — closes #10192
- **#10224**: fix: keep substrate-layer LEF pin probes off other pins' pads — closes #10174
- **#10227**: docs(erc): document sky130 upper-metal antenna limits — closes #10217
- **#10230**: fix(gen): draw gf180mcu generic res_array clear of PRES.* and PP.9 — closes #10168
- **#10232**: feat: add a five-field DRC coverage disclosure ratchet to klt signoff — closes #10182
- **#10240**: feat(bench): add GF180 dense-routed Metal1 enclosure fixture generator
- **#10245**: docs(erc): clarify antenna grading without --pdk — closes #10242
- **#10252**: feat: report declaration-order sensitivity band in klt synthesize — closes #10226
- **#10254**: fix: stop reporting a recognised inductor's winding vias as dead metal — closes #10235
- **#10256**: feat: project a graded erc report under --omit-antenna-tables — closes #10216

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
- **#10134**: pex: measure-command stderr forwarding couples the measurement to klt's stderr consumer (stalled reader turns a pass into a timeout / hang) *(curated)*
- **#10150**: pex: measure-command stderr is retained in memory in full; RSS grows without bound with a chatty harness *(curated)*
- **#10151**: spiral_inductor single-ended gf180mcu winding violates V4.2b large-array via spacing and MT.2a *(curated)*
- **#10155**: place-and-route: engine_version is silently null when the 5 s openroad -version probe times out (container wrapper on a loaded host) *(curated)*
- **#10161**: pdk: a $PDK_ROOT differing only in case from a search root is still reported as ambiguous on case-insensitive filesystems *(curated)*
- **#10165**: gf180mcu curated deck: DF.9, DF.18 and PP.9 are neither checked nor listed in coverage.unmodeled_rules *(curated)*
- **#10166**: gen mos_array on gf180mcu draws 0.42 x 0.42 um tap pads, under the DF.9 minimum COMP area *(curated)*
- **#10168**: gen res_array generic on gf180mcu fails PRES.5, PRES.6 and PP.9 at every width, and its default width is under PRES.1 *(curated)*
- **#10169**: drc --engine klayout: deck tree identity leaves out rule files loaded through a directory glob *(curated)*
- **#10174**: extract --abstract-cells --abstract-cell-lef: nets on antenna diodes are joined into VGND through VNB again since #9969 (0.10.8, 0.10.9) *(curated)*
- **#10175**: sim monte_carlo.instances: refused on the batch and remote backends, and blind to devices in an included file, so a fleet-only host cannot attribute a spread to a device group *(curated)*
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv *(curated)*
- **#10180**: klt pdk corners: no corner-family grouping for ihp-sg13g2, and the empty answer exits 0 *(curated)*
- **#10181**: klt signoff --manifest: a drc citation grades met when the cited layout has drifted (input_verified: false is computed but never refuses) *(curated)*
- **#10182**: signoff require_coverage_disclosure: a drc report's unmodeled_rules and approximated_rules cannot be declared, so the ratchet never compares them *(curated)*
- **#10185**: klt sta: spef/def can only be local paths relative to the request, so a request cannot name stored (artifact-store) evidence *(curated)*
- **#10187**: sim monte_carlo: request preparation resolves the PDK once per sample per model section *(curated)*
- **#10191**: klt sim: a step-scoped .meas card is reported at seven digits whatever measureprec is set *(curated)*
- **#10192**: klt sta: no virtual clock, so an input from an external asynchronous domain cannot be given a launch clock and its capture pin stays an unconstrained endpoint *(curated)*
- **#10193**: klt sta: outputs of a block that forwards its clock cannot be timed against the forwarded clock port (no generated clock on a port, and output_delays[].clock rejects generated clocks) *(curated)*
- **#10194**: equiv: a request can name a liberty only by path, with no pdk.cell_library/corner resolution, so a committed gate-level request is not machine-independent *(curated)*
- **#10195**: equiv: a liberty linked with an absolute target passes request validation, then a WASI-sandboxed yosys reports it 'not found or is a directory' *(curated)*
- **#10198**: klt sim batch: no request key for on-demand capacity, so a long single-unit deck cannot be kept from a Spot reclaim *(curated)*
- **#10199**: klt sim decks: a unit cut off from outside the runner (Spot reclaim, job-ceiling kill) leaves no transcript *(curated)*
- **#10200**: klt sim decks: a split collected with --attach reports no per-shard worker facts (instance type, engine banner, elapsed) *(curated)*
- **#10203**: place-and-route: the row cut around a hard macro is fixed at OpenROAD's 2 um default; on gf180mcu 9t5v0 the end cap's N-well lands inside the macro outline and the response stays green *(curated)*
- **#10204**: place-and-route: a macros[].lib output arc with no transition tables ends the place stage in SIGSEGV (exit 139) with only a stack trace *(curated)*
- **#10205**: place-and-route: a macros[].lef outside the working directory is read by klt but not mounted by the Docker launcher (ORD-0001 ... does not exist) *(curated)*
- **#10206**: klt sim: no measurement form for a transition time between fractions of an edge's own measured levels *(curated)*
- **#10207**: klt extract --parasitics: no way to scope the pass to an unlabelled net in one run (placeholder names are only known after an extraction) *(curated)*
- **#10214**: gen res_array high-sheet flavours (1k/2k/3k) on gf180mcu draw no Pplus, so the native HRES rules never select the body and DRC reports it clean *(curated)*
- **#10216**: klt erc: a --pdk (antenna-graded) run has no committable form — --omit-antenna-tables is refused once a level is graded, so the only graded report is the full per-gate gates[] table *(curated)*
- **#10217**: Document Sky130 upper-metal antenna limits for klt erc *(curated)*
- **#10218**: klt erc --check: an echoed input that cannot be located reports status "drifted" with actual: null and no input_not_found diagnostic (spec resolves against cwd, a repo-scoped file against the report's checkout) *(curated)*
- **#10226**: synthesize: instance_count moves with the order of register declarations in the source, and the single reported figure carries no indication of that band *(curated)*
- **#10228**: klt sim: measurements[].limits accepts strings and booleans; a string bound crashes after the run, a boolean grades as 0/1 *(curated)*
- **#10229**: sim: nested relative .include resolution differs from ngspice (stager, mismatch-gated copy, flatten) *(curated)*
- **#10231**: klt yield-threshold: no distribution-free threshold estimate when the normal-CDF goodness of fit is rejected *(curated)*
- **#10234**: lvs: layout-side "device class could not be mapped to a counterpart" rows are emitted in set order, so the JSON report bytes vary with PYTHONHASHSEED (0.10.9; 0.9.2 sorted them) *(curated)*
- **#10235**: extract: dead_metal[] reports a recognised inductor device's own internal underpass via array as "joins no extracted net" (0.10.9 sg13g2) *(curated)*
- **#10237**: klt sta: a clock period of Infinity or NaN passes validation; Infinity hangs the engine *(curated)*
- **#10242**: docs(erc): synopsis --pdk bullet still says omitted means not_checked/exit 4 *(curated)*
- **#10243**: signoff coverage ratchet reads a non-list reported coverage field as empty, so item 3 grades met *(curated)*
- **#10244**: Friction: no klt verb produces the coupled post-layout run (analog block extracted with a routed digital block placed beside it and switching), so the T1 item 7 mixed-signal claim can only be declared as a gap -- the remaining capability after #9559 / #9570 *(curated)*
- **#10247**: docs(erc): Two verdicts / Exit codes still say a --pdk-less run is always not_checked/exit 4 *(curated)*
- **#10249**: klt synthesize: a non-finite clock period escapes as an uncaught OverflowError/ValueError instead of the error envelope *(curated)*
- **#10257**: functional-verification options.sdf: split transcript line makes the dropped timingcheck count depend on run directory path length *(curated)*
- **#10263**: check text output writes control characters from a committed report's recorded paths to the terminal raw *(curated)*
- **#10264**: docs: per-level "unchecked" and coverage-contract ERC row still say a run without --pdk grades nothing / is not_checked *(curated)*
- **#10266**: klt sim decks: unwritable --outdir raises a traceback instead of the JSON error envelope *(curated)*
- **#10267**: benchmarks/drc generator: --jog documented as the wrong segment, and _ensure_klayout can re-exec forever *(curated)* *(held)*
- **#10268**: sim: off-host stager passes commented or continued .lib and $-commented .include through unshipped *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#10147**: MoM full-wave layout: remove the unused straight-wire summaries for windings *(hermit)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 2 |
| Very important | 1 |
| Important | 3 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 2 |
| In Progress (`loom:building`) | 47 |
| Held, no other bucket | 30 |
| PRs awaiting review | 14 |
| Approved PRs awaiting merge | 23 |
| Curated | 71 |
| Architect / Hermit proposals | 2 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-22T11:48:23Z (snapshot; compare against live labels)_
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
- **#10349**: ASAP7 place-and-route: pin access lands cut-flush V1 pads the packaged deck rejects, and the request has no access-point control

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#10348**: curated gf180mcu deck: Vn.3d/Vn.4c untranscribed and described as a narrow-metal end-of-line rule
- **#10355**: klt sim: a NaN or infinite measurements[].limits bound passes validation and grades silently (NaN passes every value)
- **#10366**: sky130 curated deck: enforce li.5 / licon.7 / m1.5 two-adjacent-edges enclosures and fix the diff/tap x.2c-everywhere angle limit

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting — open PR #6269 (held)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push — open PR #8497 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1)
- **#10070**: klt gen: optional slotted patterned ground shield for spirals
- **#10072**: klt extract: generated spiral inductor recognition across three additional PDKs
- **#10166**: gen mos_array on gf180mcu draws 0.42 x 0.42 um tap pads, under the DF.9 minimum COMP area
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv
- **#10192**: klt sta: no virtual clock, so an input from an external asynchronous domain cannot be given a launch clock and its capture pin stays an unconstrained endpoint
- **#10199**: klt sim decks: a unit cut off from outside the runner (Spot reclaim, job-ceiling kill) leaves no transcript
- **#10200**: klt sim decks: a split collected with --attach reports no per-shard worker facts (instance type, engine banner, elapsed)
- **#10204**: place-and-route: a macros[].lib output arc with no transition tables ends the place stage in SIGSEGV (exit 139) with only a stack trace
- **#10229**: sim: nested relative .include resolution differs from ngspice (stager, mismatch-gated copy, flatten)
- **#10244**: Friction: no klt verb produces the coupled post-layout run (analog block extracted with a routed digital block placed beside it and switching), so the T1 item 7 mixed-signal claim can only be declared as a gap -- the remaining capability after #9559 / #9570
- **#10263**: check text output writes control characters from a committed report's recorded paths to the terminal raw
- **#10267**: benchmarks/drc generator: --jog documented as the wrong segment, and _ensure_klayout can re-exec forever
- **#10282**: klt sim batch: warn when an on-demand job's observed status says it ran on Spot
- **#10298**: spiral_inductor gf180mcu underpass landing: 0.015 um far-end overlap with a < 0.06 um side overlap fails native Vn.3d
- **#10302**: signoff --attest --skip-local-only text output prints carried control characters raw
- **#10305**: sim: deck-list closure scan reads a commented .include target with its comment
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude
- **#10315**: Document gf180mcu mos_array tap-pad ports for custom routing clients
- **#10325**: klt draw: OASIS output with dbu_um above ~1e6 is written but unreadable (Invalid resolution)
- **#10328**: klt sim batch: the sim verb's longest whole-job ceiling is 7200 s (simlong), so a single unit that needs longer can never complete
- **#10329**: sim: local --resume reuses corners after the ngspice version changes
- **#10330**: klt sta: concurrent runs whose requests share a directory overwrite each other's generated Tcl, so a session executes the other request's constraints or a spliced script
- **#10340**: no klt verb rewrites an existing stream at a chosen database unit (exact rescale)
- **#10345**: test flake: test_sim_set_resume_reattaches_finished_shards_and_resubmits_the_missing_one fails on Tests (Python 3.13)
- **#10349**: ASAP7 place-and-route: pin access lands cut-flush V1 pads the packaged deck rejects, and the request has no access-point control
- **#10350**: output_lock: differently-cased spellings of one directory escape outdir_locked on case-insensitive filesystems
- **#10351**: sim test flakes when two unseeded ngspice runs report the same current
- **#10367**: sky130 curated deck: enforce disclosed hvnwell.8, capm.8, licon.1b/c, rpm.3, rpm.7 and poly.9 (split from #10366)
- **#10369**: klt pex: the extracted netlist defaults to <layout>.spice, so an --extract-only pass overwrites a committed klt extract netlist
- **#10375**: klt sim decks: the pre-submit ceiling check sizes the whole list as one unit and ignores --max-units-per-job and job_ceiling_check split
- **#10376**: Recover completed corner results after a batch job reaches the whole-job ceiling

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#10236**: fix: size gf180mcu ringless tap pads to the DF.9 minimum COMP area *(held)*
- **#10250**: fix(place-and-route): refuse delay-only macro liberty output arcs *(held)*
- **#10274**: feat(gen): add a patterned ground shield to spiral inductors *(held)*
- **#10289**: fix(sim): resolve nested relative includes in ngspice's search order
- **#10331**: fix(gen): give GF180 spiral via landings the Vn.3d/Vn.4c side overlap
- **#10370**: feat(drc): check sky130 poly resistor enclosure and spacing
- **#10371**: fix(pex): write extract-only netlist under the PEX work directory
- **#10372**: fix(sim): read deck include/lib targets without their trailing comment

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#4772**: Report per-member plans in batch-set dry runs — closes #4771
- **#8497**: ci: move CodeQL to advanced setup and path-gate the Rust leg *(held: champion critical-file hold)*
- **#10146**: build(deps): Bump astral-sh/setup-uv from 10.4.0 to 10.4.2 in the github-actions group across 1 directory
- **#10222**: feat(sta): add virtual clocks for asynchronous input domains — closes #10192
- **#10241**: fix(sim): keep deck unit transcripts when a runner is killed — closes #10199
- **#10262**: feat(pex): add --digital-in-place and the item-7 opt-in — closes #10244
- **#10287**: fix: escape report control characters in --check text output — closes #10263
- **#10303**: feat(sim): report each split deck shard's own worker facts and launch facts — closes #10200
- **#10322**: fix(signoff): escape control characters in --attest text rows — closes #10302
- **#10326**: docs(gen): add TAP_PAD migration note for custom routing clients — closes #10315
- **#10327**: feat: extend spiral inductor recognition to three more PDKs — closes #10072
- **#10347**: fix: own the klt sta scratch directory for the whole run — closes #10330
- **#10352**: fix(sim): rerun every local corner when --resume meets another ngspice — closes #10329
- **#10353**: fix: resolve case aliases in output-directory locks — closes #10350
- **#10354**: test(sim): stop asserting two unseeded ngspice draws disagree — closes #10351
- **#10356**: fix: refuse sim max_job_seconds above the profile ceiling — closes #10328
- **#10358**: test: fix scheduling races in the sim batch shard-resume fixture — closes #10345
- **#10360**: feat(sim): warn when an on-demand batch job is observed on Spot — closes #10282
- **#10361**: chore(loom): resync installed Loom to v0.20.164
- **#10362**: fix(bench): limit the GF180 generator to one klt interpreter retry — closes #10267
- **#10364**: feat(rescale): add klt rescale to rewrite a stream's database unit — closes #10340
- **#10368**: feat: expose detailed-route pin-access controls in place-and-route — closes #10349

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
- **#9785**: Speed up GF180 Metal1 enclosure checks on dense routed layouts *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9946**: klt place-and-route: no request field lets the PDN reach the die boundary, so a block that must abut copies of itself is left as supply islands *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)* *(held)*
- **#10008**: place-and-route: no global-route layer adjustment or clock range; signal range above the pin layer fails DRT-0218 *(curated)* *(held)*
- **#10058**: klt mom: layered-media Green's function and stackup permittivity/conductivity (#10057 phase 1) *(curated)*
- **#10070**: klt gen: optional slotted patterned ground shield for spirals *(curated)*
- **#10072**: klt extract: generated spiral inductor recognition across three additional PDKs *(curated)*
- **#10166**: gen mos_array on gf180mcu draws 0.42 x 0.42 um tap pads, under the DF.9 minimum COMP area *(curated)*
- **#10176**: synthesize --verify-equivalence with yosys-sequential cannot pass on RTL whose FSM Yosys re-encodes: no FSM encoding map reaches klt equiv *(curated)*
- **#10192**: klt sta: no virtual clock, so an input from an external asynchronous domain cannot be given a launch clock and its capture pin stays an unconstrained endpoint *(curated)*
- **#10199**: klt sim decks: a unit cut off from outside the runner (Spot reclaim, job-ceiling kill) leaves no transcript *(curated)*
- **#10200**: klt sim decks: a split collected with --attach reports no per-shard worker facts (instance type, engine banner, elapsed) *(curated)*
- **#10204**: place-and-route: a macros[].lib output arc with no transition tables ends the place stage in SIGSEGV (exit 139) with only a stack trace *(curated)*
- **#10229**: sim: nested relative .include resolution differs from ngspice (stager, mismatch-gated copy, flatten) *(curated)*
- **#10237**: klt sta: a clock period of Infinity or NaN passes validation; Infinity hangs the engine *(curated)* *(held)*
- **#10244**: Friction: no klt verb produces the coupled post-layout run (analog block extracted with a routed digital block placed beside it and switching), so the T1 item 7 mixed-signal claim can only be declared as a gap -- the remaining capability after #9559 / #9570 *(curated)*
- **#10263**: check text output writes control characters from a committed report's recorded paths to the terminal raw *(curated)*
- **#10267**: benchmarks/drc generator: --jog documented as the wrong segment, and _ensure_klayout can re-exec forever *(curated)*
- **#10273**: Warn when gf180mcu high-sheet res_array spacing violates HRES.3 *(curated)*
- **#10282**: klt sim batch: warn when an on-demand job's observed status says it ran on Spot *(curated)*
- **#10298**: spiral_inductor gf180mcu underpass landing: 0.015 um far-end overlap with a < 0.06 um side overlap fails native Vn.3d *(curated)*
- **#10302**: signoff --attest --skip-local-only text output prints carried control characters raw *(curated)*
- **#10305**: sim: deck-list closure scan reads a commented .include target with its comment *(curated)*
- **#10311**: klt sim commands batch: unwritable --outdir is found only after the remote job ran, discarding its outputs *(curated)*
- **#10314**: Friction: klt sim gives no diagnostic when a netlist instantiates a model the resolved PDK variant's process options exclude *(curated)*
- **#10315**: Document gf180mcu mos_array tap-pad ports for custom routing clients *(curated)*
- **#10321**: place-and-route: FinFET post_route_spef silently drops nets that reach only an abstract-only hard macro *(curated)*
- **#10325**: klt draw: OASIS output with dbu_um above ~1e6 is written but unreadable (Invalid resolution) *(curated)*
- **#10328**: klt sim batch: the sim verb's longest whole-job ceiling is 7200 s (simlong), so a single unit that needs longer can never complete *(curated)*
- **#10329**: sim: local --resume reuses corners after the ngspice version changes *(curated)*
- **#10330**: klt sta: concurrent runs whose requests share a directory overwrite each other's generated Tcl, so a session executes the other request's constraints or a spliced script *(curated)*
- **#10340**: no klt verb rewrites an existing stream at a chosen database unit (exact rescale) *(curated)*
- **#10342**: Direct stderr diagnostics still exit 120 when klt's stderr reader has closed (sim/netlist usage errors, version --require) *(curated)*
- **#10344**: sim: off-host stager leaves a relative netlist .lib file unshipped *(curated)*
- **#10345**: test flake: test_sim_set_resume_reattaches_finished_shards_and_resubmits_the_missing_one fails on Tests (Python 3.13) *(curated)*
- **#10346**: docs(probit): align source crossing and link-verdict descriptions with CLI documentation *(curated)*
- **#10348**: curated gf180mcu deck: Vn.3d/Vn.4c untranscribed and described as a narrow-metal end-of-line rule *(curated)*
- **#10349**: ASAP7 place-and-route: pin access lands cut-flush V1 pads the packaged deck rejects, and the request has no access-point control *(curated)*
- **#10350**: output_lock: differently-cased spellings of one directory escape outdir_locked on case-insensitive filesystems *(curated)*
- **#10351**: sim test flakes when two unseeded ngspice runs report the same current *(curated)*
- **#10355**: klt sim: a NaN or infinite measurements[].limits bound passes validation and grades silently (NaN passes every value) *(curated)*
- **#10366**: sky130 curated deck: enforce li.5 / licon.7 / m1.5 two-adjacent-edges enclosures and fix the diff/tap x.2c-everywhere angle limit *(curated)*
- **#10367**: sky130 curated deck: enforce disclosed hvnwell.8, capm.8, licon.1b/c, rpm.3, rpm.7 and poly.9 (split from #10366) *(curated)*
- **#10369**: klt pex: the extracted netlist defaults to <layout>.spice, so an --extract-only pass overwrites a committed klt extract netlist *(curated)*
- **#10375**: klt sim decks: the pre-submit ceiling check sizes the whole list as one unit and ignores --max-units-per-job and job_ceiling_check split *(curated)*
- **#10376**: Recover completed corner results after a batch job reaches the whole-job ceiling *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#10147**: MoM full-wave layout: remove the unused straight-wire summaries for windings *(hermit)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 2 |
| Important | 3 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 3 |
| In Progress (`loom:building`) | 33 |
| Held, no other bucket | 40 |
| PRs awaiting review | 8 |
| Approved PRs awaiting merge | 22 |
| Curated | 60 |
| Architect / Hermit proposals | 2 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-10T15:36:57Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#9459**: chore(loom): resync installed Loom to v0.20.112 *(held: champion merge-risk hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms — open PR #6405 (held)
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' — open PR #6733 (held)
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it — open PR #6739 (held)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push — open PR #8497 (held)
- **#9324**: place-and-route: post_route_spef still spent 44 minutes in extraction on a 120-cell top with one 1 kB SRAM after abstracting the macro — open PR #9373 (held)
- **#9395**: [Epic #8890] Phase 2: carry physical variants through the floorplan hierarchy — open PR #9415 (held)
- **#9434**: klt mom: PEEC inductance cannot read a winding with 45-degree segments (octagonal spiral) as drawn -- shapes are read as axis-aligned bounding boxes — open PR #9492 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN
- **#9670**: klayout-runset report records two KLayout versions without saying which binary extracted
- **#9715**: run_openroad: a termination signal delivered just before communicate() blocks is deferred until the engine exits
- **#9718**: render_rerun_drift prints a drifted check's identity label raw: signoff --check still dies with UnicodeEncodeError on an ASCII stdout when a check is renamed to a non-ASCII name

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#6405**: fix(sim): drop hand-listed forms from the noise exclusivity refusal *(held)*
- **#6473**: docs: record asap7 residual M5.W.3 as route-dependent router metal *(held)*
- **#6733**: fix: pluralize the signoff dependency count correctly *(held)*
- **#6739**: test: accept changelog.d fragments in the lvs CATEGORY_* changelog guard *(held)*
- **#9204**: fix(sim): say when a transient aborted at startup, not mid-run *(held)*
- **#9720**: fix: fit the drift report's check label to what stdout can encode

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#7908**: fix: point kept batch decks at the submitted netlist and note a missing engine log — closes #7905
- **#9459**: chore(loom): resync installed Loom to v0.20.112 *(held: champion merge-risk hold)*
- **#9721**: fix: bound each OpenROAD wait to a second so signals are not deferred — closes #9715

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4075**: test flake: Install the klayout binary fails on ASAP7 DRC deck fixtures (PR #4074, recurrence of #4059) *(curated)* *(held)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#4771**: Friction: klt sim --batch-set --dry-run submits real batch jobs; --wait-for-capacity is refused with --batch-set *(curated)* *(held)*
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main *(curated)* *(held)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms *(curated)*
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' *(curated)*
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it *(curated)*
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(curated)* *(held)*
- **#6898**: place-and-route: no thread-count control, so OpenROAD's detailed route runs on one core whatever the host has and a large block cannot finish inside any executor cap *(curated)* *(held)*
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check *(curated)* *(held)*
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path *(curated)*
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#9061**: Observe the paginated release-PR lookup live on the next Release run with a release PR open *(curated)* *(held)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)*
- **#9202**: Live-verify on gf180mcu: a routed block with single-pin net markers composes after #9197 *(curated)* *(held)*
- **#9285**: klt signoff --attest 2: with inventory inputs, a bare stream --regenerated-hash passes --attest and --check but can only grade unmet/stale_artifact *(curated)* *(held)*
- **#9305**: pr-worktree.sh pin drift: test-pr-worktree-isolation.sh fails 8/44 and aborts before the new hook-lookup cases (pin retirement condition looks met) *(curated)* *(held)*
- **#9310**: klt sim --batch-set: a Spot-reclaimed member ends as a terminal error after interrupted_grace_s; no in-client retry, so a programmatic client must re-run the whole set *(curated)* *(held)*
- **#9314**: klt extract: a label drawn on several disconnected nets stays the bare label in the JSON (nets[].name, parasitics.nets[].hub_net) while the written SPICE disambiguates it *(curated)* *(held)*
- **#9322**: place-and-route: the post_route_spef OpenSTA session never reads macros[].lib, so a hard macro is untimed in spef_sta and the SDF *(curated)* *(held)*
- **#9324**: place-and-route: post_route_spef still spent 44 minutes in extraction on a 120-cell top with one 1 kB SRAM after abstracting the macro *(curated)*
- **#9326**: place-and-route: a hard macro whose netlist module name differs from its LEF MACRO name cannot be bound, and the ORD-2013 hint recommends a cell value its own validation rejects *(curated)* *(held)*
- **#9333**: extract: nets[].spice_name is not the deck's node for an escaped repeated label under --safe-spice-names *(curated)* *(held)*
- **#9351**: macros[].cell: an explicit JSON null is now accepted by klt synthesize but rejected by klt sta / klt place-and-route *(curated)* *(held)*
- **#9367**: ci: narrow PR Python test matrix to 3.10 + 3.12 (2-way sharded), keep full 3.10–3.14 on merge_group + schedule *(curated)* *(held)*
- **#9369**: ci: shard + narrow PR Python test matrix (PR 2 of #9367) *(curated)* *(held)*
- **#9372**: extract: parasitics_compute, not device recognition, is the ~28 min of the post_route_spef extraction on a macro + filler top *(curated)* *(held)*
- **#9377**: test: cover reference.device_bulk replay on a gate-level-verilog reference *(curated)* *(held)*
- **#9383**: klt render: built-in --preset showcase palettes per open-PDK deck (split from #9380) *(curated)* *(held)*
- **#9391**: klt pex: a merged runset leg's envelope carries no content hash for the curated parasitic deck (provenance.deck is the runset's) *(curated)* *(held)*
- **#9408**: klt yield: no per-corner sigma_target gate; pooled estimate is described as a worst-case envelope *(curated)* *(held)*
- **#9426**: klt yield: document that sigma_target.corners[] can carry a corner source_corners does not name *(curated)* *(held)*
- **#9428**: Friction: the curated sg13g2/sg13cmos5l resistor classes have no bend model — a folded poly body is valued as a straight bar of area/W with no b/ps, so a PCell-convention serpentine fails LVS against its own card and an area/W-sized one is over-valued by the PDK model *(curated)* *(held)*
- **#9434**: klt mom: PEEC inductance cannot read a winding with 45-degree segments (octagonal spiral) as drawn -- shapes are read as axis-aligned bounding boxes *(curated)*
- **#9437**: klt lvs klayout-runset + form subckt-call on sg13cmos5l.lvs: the IHP native-card conversion (#7836/#7855) is keyed on the sg13g2.lvs filename — MOS calls become nfet/pfet, poly-resistor cards keep the positional 0 the reader misreads, and pnpMPA X cards vanish with no finding *(curated)* *(held)*
- **#9438**: klt lvs --engine klayout-runset: a layout whose ports are labelled on the curated deck's .pin layer extracts with zero pins (the runset reads its own text layer), so strict-port mode fails an otherwise-correct compare with port.name_mismatch on every port — no counterpart to klt pex's --pins *(curated)* *(held)*
- **#9441**: klt sim monte_carlo: vary="mismatch" with the deck's model-level switch at its off default reports family_mismatch active: true, status pass and sigma = 0 on every row, with no warning *(curated)* *(held)*
- **#9446**: place-and-route (asap7): via_pad_trim tests every via placement against the whole merged metal region, so a large block's DEF->GDS merge cannot finish *(curated)* *(held)*
- **#9447**: place-and-route: min_area_repair is skipped for a PDK whose DRC deck is a KLayout script (asap7), although that deck states the *.A.1 area rules *(curated)* *(held)*
- **#9449**: Friction: functional-verification artifacts embed absolute host paths while their sha256 digests cover the raw bytes, so committed evidence cannot be both path-free and verifiable *(curated)* *(held)*
- **#9462**: klt sim --check is indeterminate when a deck includes the PDK's design.ngspice via $PDK_ROOT *(curated)* *(held)*
- **#9463**: klt sim: supply_v rail names that match no source are accepted; the deck then fails with an unlocated ngspice_fatal *(curated)* *(held)*
- **#9465**: klt sim --check --format text prints every [SKIPPED] row twice *(curated)* *(held)*
- **#9466**: CI: run the native-extraction cross-check on KLayout >= 0.30.9 so the unsalicided-resistor SUB bulk net is evidenced *(curated)* *(held)*
- **#9496**: klt sim batch: fleet runner version ahead of the pinned client rejects every unit (exit 87) *(curated)* *(held)*
- **#9534**: Direct layout.read() sites that bypass load_layout still put KLayout reader warnings on stdout *(curated)* *(held)*
- **#9539**: Direct kdb.Layout.read sites under other receiver names (src, scratch, main_layout) still put KLayout reader warnings on stdout *(curated)* *(held)*
- **#9542**: lvs: a subckt-call reference does not follow .include — device cards in included files are left unconverted (reference.unresolved_subckt_call), and a quoted relative include is read against the temp dir *(curated)* *(held)*
- **#9543**: lvs --check: the $PDK_ROOT/<relative> token in provenance.pin_order_sources[].path does not resolve on a store laid out <root>/ciel/<family>/versions/<rev>/<variant>, so a fresh gate-level-verilog report is unverifiable (exit 4) on its own host *(curated)* *(held)*
- **#9548**: drc --waivers: a waiver is keyed on a cell-definition name only, so it cannot be scoped to one placed instance, and a marker whose polygon leaves its instance bbox must be waived under an ancestor cell *(curated)* *(held)*
- **#9612**: docs/json-contract.md: the netlist_normalized_sha256 'null exactly when netlist_sha256 is' coupling does not hold for the batch backend *(curated)* *(held)*
- **#9623**: docs: qualify the netlist_sha256 / spef_sha256 null conditions for the batch backend *(curated)* *(held)*
- **#9629**: gen-compose: pins[].request with only direction_deg is refused on a port that connectivity[] routes, though a direction moves nothing *(curated)* *(held)*
- **#9643**: docs(signoff): index-basis prose still says "the checkout it lies in", not the graded checkout *(curated)* *(held)*
- **#9650**: signoff --manifest: deck_drift is carried by drc citations only, so an lvs or erc citation whose deck drifted grades met with no line to act on *(curated)* *(held)*
- **#9652**: synthesize: --verify-equivalence fails to elaborate a design that synthesize accepts when the RTL instantiates a library cell or the macro is blackbox-only *(curated)* *(held)*
- **#9653**: klt extract: the sg13g2 deck curates no metal_sidewalls, so --critical-net reports zero lateral coupling for every net *(curated)* *(held)*
- **#9655**: klt sim monte_carlo: no per-parameter sampling diagnostic, so a parameter a malformed *_stat card freezes is drawn constant and the run still reports pass *(curated)* *(held)*
- **#9657**: docs: two stale cross-references in the extraction design docs (roadmap Summary 2b row says "sky130 only"; erc-substrate-continuity cites MIM comments for taps) *(curated)* *(held)*
- **#9670**: klayout-runset report records two KLayout versions without saying which binary extracted *(curated)*
- **#9692**: place-and-route --backend batch has no capacity wait; request batch.capacity_wait_s is accepted and ignored *(curated)* *(held)*
- **#9715**: run_openroad: a termination signal delivered just before communicate() blocks is deferred until the engine exits *(curated)*
- **#9718**: render_rerun_drift prints a drifted check's identity label raw: signoff --check still dies with UnicodeEncodeError on an ASCII stdout when a check is renamed to a non-ASCII name *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#8890**: Hierarchical analog floorplanning with shape alternatives and route-aware refinement

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 1 |
| Important | 2 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 7 |
| Held, no other bucket | 25 |
| PRs awaiting review | 7 |
| Approved PRs awaiting merge | 3 |
| Curated | 66 |
| Architect / Hermit proposals | 1 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

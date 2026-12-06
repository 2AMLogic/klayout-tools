# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-06T19:47:13Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#7884**: ci(blocks): report failed daily canary inventory checks in one tracking issue *(held: champion critical-file hold)*
- **#9108**: chore(loom): resync installed Loom to v0.20.95 *(held: champion merge-risk hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#7086**: Out-of-band: re-verify SG13CMOS5L emulator as-routed LVS with the #6843-fixed klt extract (expect 109 SRAM pins, 0 errors)
- **#8977**: lvs: 0.10.0 exhausts the default combine_devices retry budget on most runs of a stream that 0.9.2 combines in every run *(held)*
- **#9147**: LVS: verify and document one-extraction GF180 SRAM match and CLK-cut mismatch
- **#9156**: layout-plan execute: 0.10.0 changes plan-stage output (dbu, routing, DRC) and moves the compose call site

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#8778**: Evidence client: send the artifact-broker's caller-reported run headers (2am#9177)

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

_None._

## In Progress

Issues currently being built (`loom:building`).

- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared'
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it
- **#7086**: Out-of-band: re-verify SG13CMOS5L emulator as-routed LVS with the #6843-fixed klt extract (expect 109 SRAM pins, 0 errors)
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push
- **#9147**: LVS: verify and document one-extraction GF180 SRAM match and CLK-cut mismatch
- **#9149**: lvs: a reference stub pin the layout's abstracted cell lacks is not reported
- **#9155**: Friction: lef-abstract's JSON response reports tech_lef as a home-absolute path, so the verb's own report fails klt env-provenance lint-envelope
- **#9156**: layout-plan execute: 0.10.0 changes plan-stage output (dbu, routing, DRC) and moves the compose call site
- **#9158**: signoff --attest: when a pinned tool cannot be installed, say so and print the pin-bump re-mint path
- **#9163**: LVS: options.compare_timeout_s does not bound the derive_net_anchors refinement

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#6405**: fix(sim): drop hand-listed forms from the noise exclusivity refusal *(held)*
- **#6473**: docs: record asap7 residual M5.W.3 as route-dependent router metal *(held)*
- **#6733**: fix: pluralize the signoff dependency count correctly *(held)*
- **#6739**: test: accept changelog.d fragments in the lvs CATEGORY_* changelog guard *(held)*
- **#9159**: fix(lvs): report a reference stub pin an abstracted cell lacks

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#7859**: feat: cadence-gated automatic patch releases via the fleet publisher
- **#7884**: ci(blocks): report failed daily canary inventory checks in one tracking issue — closes #7882 *(held: champion critical-file hold)*
- **#7908**: fix: point kept batch decks at the submitted netlist and note a missing engine log — closes #7905
- **#9108**: chore(loom): resync installed Loom to v0.20.95 *(held: champion merge-risk hold)*
- **#9164**: fix(lef-abstract): report tech_lef as a $PDK_ROOT/<relative> token — closes #9155

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4075**: test flake: Install the klayout binary fails on ASAP7 DRC deck fixtures (PR #4074, recurrence of #4059) *(curated)* *(held)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#4771**: Friction: klt sim --batch-set --dry-run submits real batch jobs; --wait-for-capacity is refused with --batch-set *(curated)* *(held)*
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main *(curated)*
- **#5322**: lvs: resolve anonymous layout nets in hints.same_nets for GDS-start array comparison *(curated)* *(held)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms *(curated)*
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' *(curated)*
- **#6627**: signoff --attest --check: a committed-superset provenance.input key set reports shape_mismatch with status: match (latent false pass) *(curated)* *(held)*
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it *(curated)*
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(curated)* *(held)*
- **#6898**: place-and-route: no thread-count control, so OpenROAD's detailed route runs on one core whatever the host has and a large block cannot finish inside any executor cap *(curated)* *(held)*
- **#7086**: Out-of-band: re-verify SG13CMOS5L emulator as-routed LVS with the #6843-fixed klt extract (expect 109 SRAM pins, 0 errors) *(curated)*
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check *(curated)*
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path *(curated)*
- **#8416**: Automated release blocked: "Push the release branch and open the PR" failed *(curated)* *(held)*
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#8778**: Evidence client: send the artifact-broker's caller-reported run headers (2am#9177) *(curated)*
- **#8977**: lvs: 0.10.0 exhausts the default combine_devices retry budget on most runs of a stream that 0.9.2 combines in every run *(curated)* *(held)*
- **#8993**: klt sim decks[]: a stated batch.job_timeout_s does not reach the deck job's job.json timeout_seconds *(curated)* *(held)*
- **#9061**: Observe the paginated release-PR lookup live on the next Release run with a release PR open *(curated)* *(held)*
- **#9111**: functional-verification: options.initial_state is refused with testbench.verilog_top, so a self-checking Verilog bench cannot run a gate-level netlist from a seeded power-up state *(curated)* *(held)*
- **#9114**: klt sim batch: with the runner version unknown, each shard of a split request is launched into the same exit 87 *(curated)* *(held)*
- **#9115**: klt sim: no measurement grades the longest contiguous time a transient signal spends above/below a level (per-event pulse width) *(curated)* *(held)*
- **#9117**: klt erc: an erc.supply_short through the substrate omits from body.joins the tap site that welded the other supply (v0.10.0) *(curated)* *(held)*
- **#9121**: klt signoff: --cwd/--timeout-s are silently ignored outside --record-run *(curated)* *(held)*
- **#9122**: Document the ASAP7 v0.10.0 V1 enclosure and M1 tip violations that can remain after place-and-route *(curated)* *(held)*
- **#9124**: klt verify: a caller pinning the action by SHA gets klt X.Y.Z.dev0+unknown, so a published verdict cannot name the klt revision *(curated)* *(held)*
- **#9125**: docs(action): the guide does not say a rolling release names the native deck selection, nor what a die-sized native deck costs on a hosted runner *(curated)* *(held)*
- **#9135**: Fix the ASAP7 signoff command in the place-and-route response table *(curated)* *(held)*
- **#9137**: Two place-and-route repair-pass docstrings still cite the refused `klt drc --deck asap7` *(curated)* *(held)*
- **#9140**: klt sim 0.9.2: --attach <job id> on one shard of a split deck list deletes the sibling units' collected directories before failing with attach_request_mismatch *(curated)* *(held)*
- **#9142**: klt pex: every errored delta[] row embeds its leg's whole fleet[] block (14 KB per row, identical across rows) *(curated)* *(held)*
- **#9145**: LVS: declare missing abstract-cell pin labels in the GDS request *(curated)* *(held)*
- **#9146**: LVS: derive regular-array net anchors from the inline comparison circuits *(curated)* *(held)*
- **#9147**: LVS: verify and document one-extraction GF180 SRAM match and CLK-cut mismatch *(curated)*
- **#9149**: lvs: a reference stub pin the layout's abstracted cell lacks is not reported *(curated)*
- **#9153**: Friction: lef-abstract shifts every coordinate by the outline's lower-left corner but always writes FOREIGN <macro> 0 0, so a block not drawn at the origin misaligns from its own GDS in a DEF-to-GDS merge *(curated)* *(held)*
- **#9154**: Friction: socket-check power_ports probes only a supply pin's declared label datatype, so a split label/drawing PDK reports no_drawn_geometry for a good supply port unless metal_layer is spelled out *(curated)* *(held)*
- **#9155**: Friction: lef-abstract's JSON response reports tech_lef as a home-absolute path, so the verb's own report fails klt env-provenance lint-envelope *(curated)*
- **#9156**: layout-plan execute: 0.10.0 changes plan-stage output (dbu, routing, DRC) and moves the compose call site *(curated)*
- **#9158**: signoff --attest: when a pinned tool cannot be installed, say so and print the pin-bump re-mint path *(curated)*
- **#9163**: LVS: options.compare_timeout_s does not bound the derive_net_anchors refinement *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#8810**: Remove the stale eecircuit-engine version constant from the playground *(hermit)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#8890**: Hierarchical analog floorplanning with shape alternatives and route-aware refinement

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 2 |
| Very important | 1 |
| Important | 5 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 1 |
| In Progress (`loom:building`) | 16 |
| Held, no other bucket | 28 |
| PRs awaiting review | 6 |
| Approved PRs awaiting merge | 5 |
| Curated | 45 |
| Architect / Hermit proposals | 2 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

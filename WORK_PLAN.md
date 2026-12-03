# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-03T19:43:41Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#7859**: feat: cadence-gated automatic patch releases via the fleet publisher *(held: Champion merge-risk hold. After #6962 merges, the existing tag job creates v0.10.0, and no release-bump PR is open, return to the operator for release.)*
- **#7943**: Search for replayable per-net layer assignments in gen-compose *(held: champion merge-risk hold: human evidence gate)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(held)*
- **#8748**: klt verify publish: render without text labels by default, record DRC truthfully, document the standard README Layout section *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#5322**: lvs: no working GDS-to-verdict route for hierarchical compare of a large regular array (stub flattened, abstract-cell pin labels promoted) *(held)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#8748**: klt verify publish: render without text labels by default, record DRC truthfully, document the standard README Layout section *(held)*
- **#8839**: gf180mcu: ship a patched nfet/pfet_10v0_asym PCell (CO.4 drain fix) until fd_pr#59 lands

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#8839**: gf180mcu: ship a patched nfet/pfet_10v0_asym PCell (CO.4 drain fix) until fd_pr#59 lands

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

_None._

## In Progress

Issues currently being built (`loom:building`).

- **#1962**: gen-compose: no help assigning layers/tracks across many mutually-crossing nets in one composition
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#5730**: klt signoff --check reports 'drifted' for a provenance schema change, indistinguishable from real evidence drift
- **#5829**: signoff attest envelopes: provenance.input shape changed incompatibly under an unchanged schema_version; no migration path or version-tolerant --check
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared'
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it
- **#7879**: CI: the live canary manifest gate reds every in-flight PR whose branch predates a manifest sync (third recurrence)
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path
- **#8327**: Tidy drc_implant_extension rounding, dead far branch, and the drc.py comment the size ratchet cost
- **#8481**: klt signoff --attest: accept a result already produced earlier in the same CI job (split from #8480)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push
- **#8796**: Move the DRC argument registration out of the central CLI parser
- **#8806**: Read the netlist once in the model-bin preflight
- **#8807**: extract/lvs: rename_declared_pins with pin_source_cells matches non-pin child-cell labels and raises a false pin.declared_short
- **#8811**: Share KLayout LVS comparer setup across the initial pass and both retries
- **#8819**: Use the drawn landing-pad box for gen-compose conflict messages
- **#8825**: Reuse the scalar measurement formatter for crossings results
- **#8826**: Share numeric validation for STA input slew and output load
- **#8834**: Correct future-CLI wording in the layout-plan execution reference
- **#8835**: Skip MoM dielectric inference when background_permittivity is explicit
- **#8840**: Split run_erc (760-line function) in erc.py into named helpers
- **#8841**: Share the empty-net purge between extraction and LVS
- **#8844**: stats: record the input byte hash and producer versions in the JSON report
- **#8845**: klt gen --pdk-pcell writes gf180mcu at the tech-LEF 0.0005 um, so the native DBU rule fires on every vendor PCell (#5721 covered gen/gen-compose only)
- **#8846**: pdk_pcell: resolving a second gf180mcu variant in one process destroys the first variant's library handle (#2944 covered sibling packages, not sibling lib_dirs)
- **#8847**: klt yield: run-level provenance.seed cannot express a multi-request campaign (one seed per request)

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#5987**: test(signoff): preserve drift reporting for legacy item-1 attestations *(held)*
- **#6159**: feat(signoff): name a cross-release provenance.input shape mismatch in --attest --check *(held)*
- **#6405**: fix(sim): drop hand-listed forms from the noise exclusivity refusal *(held)*
- **#6473**: docs: record asap7 residual M5.W.3 as route-dependent router metal *(held)*
- **#6733**: fix: pluralize the signoff dependency count correctly *(held)*
- **#6739**: test: accept changelog.d fragments in the lvs CATEGORY_* changelog guard *(held)*
- **#8820**: fix(gen-compose): size pad-conflict messages from the drawn landing box
- **#8843**: chore(loom): resync installed Loom to v0.20.82
- **#8848**: feat: validate per-request RNG seeds in yield provenance
- **#8849**: feat: record layout byte hashes and producer versions in stats reports
- **#8850**: fix(gen): resolve the --pdk-pcell stream dbu like the built-in generators
- **#8851**: fix(gen): stop a second PDK variant's load destroying the first's PCell library handle

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#7859**: feat: cadence-gated automatic patch releases via the fleet publisher — closes #5005 *(held: Champion merge-risk hold. After #6962 merges, the existing tag job creates v0.10.0, and no release-bump PR is open, return to the operator for release.)*
- **#7908**: fix: point kept batch decks at the submitted netlist and note a missing engine log — closes #7905
- **#7943**: Search for replayable per-net layer assignments in gen-compose — closes #1962, #8633 *(held: champion merge-risk hold: human evidence gate)*
- **#8797**: Move DRC argument registration into the CLI parsers package — closes #8796
- **#8808**: perf: reuse netlist text for the width preflight — closes #8806
- **#8809**: fix: resolve declared-pin identity from pin_source_cells labels — closes #8807
- **#8814**: refactor: share one KLayout LVS comparer setup across the first pass and both retries — closes #8811
- **#8830**: refactor: share numeric validation for STA input slews and output loads — closes #8826
- **#8832**: refactor: build crossings entries via the shared scalar formatter — closes #8825
- **#8836**: docs: describe the shipped klt layout-plan execute wrapper and its exit codes — closes #8834
- **#8837**: fix: skip MoM dielectric-slab inference when background_permittivity is explicit — closes #8835
- **#8842**: refactor: share the empty-net purge between extract and lvs — closes #8841

## Proposed

Issues carrying `loom:curated`.

- **#1962**: gen-compose: no help assigning layers/tracks across many mutually-crossing nets in one composition *(curated)*
- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4075**: test flake: Install the klayout binary fails on ASAP7 DRC deck fixtures (PR #4074, recurrence of #4059) *(curated)* *(held)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#4771**: Friction: klt sim --batch-set --dry-run submits real batch jobs; --wait-for-capacity is refused with --batch-set *(curated)* *(held)*
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main *(curated)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5730**: klt signoff --check reports 'drifted' for a provenance schema change, indistinguishable from real evidence drift *(curated)*
- **#5829**: signoff attest envelopes: provenance.input shape changed incompatibly under an unchanged schema_version; no migration path or version-tolerant --check *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms *(curated)*
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' *(curated)*
- **#6543**: gen-compose: a no-waypoint 2-pin leg between blocks[].cell ports reports routed but draws its via-drop pads at un-translated cell coordinates *(curated)* *(held)*
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it *(curated)*
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(curated)* *(held)*
- **#6898**: place-and-route: no thread-count control, so OpenROAD's detailed route runs on one core whatever the host has and a large block cannot finish inside any executor cap *(curated)* *(held)*
- **#6902**: signoff: a matching sky130 klayout-runset LVS report can never grade item 4 or 11 met (zero-instance declared classes, case-different census, sky130.lvs not pinned) *(curated)* *(held)*
- **#7831**: Preserve SDF preflight instance checks when a gate-level assignment writes a part-select *(curated)* *(held)*
- **#7879**: CI: the live canary manifest gate reds every in-flight PR whose branch predates a manifest sync (third recurrence) *(curated)*
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check *(curated)*
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path *(curated)*
- **#8327**: Tidy drc_implant_extension rounding, dead far branch, and the drc.py comment the size ratchet cost *(curated)*
- **#8330**: gen-compose: release notes contradict themselves on off-stack pins with no via path *(curated)* *(held)*
- **#8416**: Automated release blocked: "Push the release branch and open the PR" failed *(curated)*
- **#8481**: klt signoff --attest: accept a result already produced earlier in the same CI job (split from #8480) *(curated)*
- **#8483**: ci.yml on push to main repeats the merge-queue run of the same commit *(curated)* *(held)*
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#8633**: layout-plan execute: route the mixed sky130 block at its netlist 9 x 9 um MIM plate (VDD33 loses to already-routed net RC on met1) *(curated)* *(held)*
- **#8727**: klt verify publish: a DRC verdict for die-sized layouts instead of 'DRC: not run' *(curated)* *(held)*
- **#8748**: klt verify publish: render without text labels by default, record DRC truthfully, document the standard README Layout section *(curated)* *(held)*
- **#8778**: Evidence client: send the artifact-broker's caller-reported run headers (2am#9177) *(curated)* *(held)*
- **#8807**: extract/lvs: rename_declared_pins with pin_source_cells matches non-pin child-cell labels and raises a false pin.declared_short *(curated)*
- **#8834**: Correct future-CLI wording in the layout-plan execution reference *(curated)*
- **#8839**: gf180mcu: ship a patched nfet/pfet_10v0_asym PCell (CO.4 drain fix) until fd_pr#59 lands *(curated)*
- **#8844**: stats: record the input byte hash and producer versions in the JSON report *(curated)*
- **#8845**: klt gen --pdk-pcell writes gf180mcu at the tech-LEF 0.0005 um, so the native DBU rule fires on every vendor PCell (#5721 covered gen/gen-compose only) *(curated)*
- **#8846**: pdk_pcell: resolving a second gf180mcu variant in one process destroys the first variant's library handle (#2944 covered sibling packages, not sibling lib_dirs) *(curated)*
- **#8847**: klt yield: run-level provenance.seed cannot express a multi-request campaign (one seed per request) *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#8810**: Remove the stale eecircuit-engine version constant from the playground *(hermit)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 2 |
| Very important | 2 |
| Important | 4 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 1 |
| In Progress (`loom:building`) | 30 |
| Held, no other bucket | 29 |
| PRs awaiting review | 13 |
| Approved PRs awaiting merge | 12 |
| Curated | 38 |
| Architect / Hermit proposals | 2 |
| Active epics | 1 |
<!-- guide:plan-body:end -->

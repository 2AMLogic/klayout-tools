# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-06T07:47:03Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#9108**: chore(loom): resync installed Loom to v0.20.95 *(held: champion merge-risk hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(held)*
- **#8727**: klt verify publish: a DRC verdict for die-sized layouts instead of 'DRC: not run'
- **#8748**: klt verify publish: render without text labels by default, record DRC truthfully, document the standard README Layout section *(held)*

## Important

`loom:important`; taken before unlabelled work.

- **#5322**: lvs: resolve anonymous layout nets in hints.same_nets for GDS-start array comparison
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#8977**: lvs: 0.10.0 exhausts the default combine_devices retry budget on most runs of a stream that 0.9.2 combines in every run *(held)*
- **#9112**: Daily canary inventory check failed

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#5322**: lvs: resolve anonymous layout nets in hints.same_nets for GDS-start array comparison
- **#8778**: Evidence client: send the artifact-broker's caller-reported run headers (2am#9177)

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

_None._

## In Progress

Issues currently being built (`loom:building`).

- **#4449**: Live-verify klt sim commands request on the Spot fleet with rebuilt eda-sim image
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes
- **#5730**: klt signoff --check reports 'drifted' for a provenance schema change, indistinguishable from real evidence drift
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared'
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path
- **#8481**: klt signoff --attest: accept a result already produced earlier in the same CI job (split from #8480)
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push
- **#8727**: klt verify publish: a DRC verdict for die-sized layouts instead of 'DRC: not run'
- **#9111**: functional-verification: options.initial_state is refused with testbench.verilog_top, so a self-checking Verilog bench cannot run a gate-level netlist from a seeded power-up state
- **#9112**: Daily canary inventory check failed

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#4772**: fix: honor --dry-run and --wait-for-capacity under klt sim --batch-set *(held)*
- **#5987**: test(signoff): preserve drift reporting for legacy item-1 attestations
- **#6405**: fix(sim): drop hand-listed forms from the noise exclusivity refusal *(held)*
- **#6473**: docs: record asap7 residual M5.W.3 as route-dependent router metal *(held)*
- **#6733**: fix: pluralize the signoff dependency count correctly *(held)*
- **#6739**: test: accept changelog.d fragments in the lvs CATEGORY_* changelog guard *(held)*
- **#7884**: ci(blocks): report failed daily canary inventory checks in one tracking issue
- **#8542**: feat(signoff): serve attested commands from a job-scoped run ledger

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

- **#7859**: feat: cadence-gated automatic patch releases via the fleet publisher — closes #5005
- **#7908**: fix: point kept batch decks at the submitted netlist and note a missing engine log — closes #7905
- **#9108**: chore(loom): resync installed Loom to v0.20.95 *(held: champion merge-risk hold)*

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4075**: test flake: Install the klayout binary fails on ASAP7 DRC deck fixtures (PR #4074, recurrence of #4059) *(curated)* *(held)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#4771**: Friction: klt sim --batch-set --dry-run submits real batch jobs; --wait-for-capacity is refused with --batch-set *(curated)* *(held)*
- **#5005**: Release on the Loom model: cadence-gated 0.9.x patch bump via the fleet publisher, tag + PyPI on green main *(curated)*
- **#5322**: lvs: resolve anonymous layout nets in hints.same_nets for GDS-start array comparison *(curated)*
- **#5630**: lvs: SIGSEGV (exit 139, no output) on a routed ASAP7 block under the documented #4610 recipe; each half of the recipe completes *(curated)*
- **#5730**: klt signoff --check reports 'drifted' for a provenance schema change, indistinguishable from real evidence drift *(curated)*
- **#5945**: klt signoff --attest: evidence records that git can merge (one line per covered file, no committed aggregate), so concurrent chip PRs stop conflicting *(curated)*
- **#6389**: sim_validate._validate_noise_measurement:155 still hand-lists 7 of 14 measurement forms *(curated)*
- **#6526**: klt signoff --attest 9: 'dependency_binding' text line says '1 dependencies declared' *(curated)*
- **#6681**: klt lvs category CHANGELOG guard is blind to changelog.d/ fragments, so the documented changelog convention fails it *(curated)*
- **#6897**: Publish the v0.10.0 bridge release for consumers pinned to PyPI *(curated)* *(held)*
- **#6898**: place-and-route: no thread-count control, so OpenROAD's detailed route runs on one core whatever the host has and a large block cannot finish inside any executor cap *(curated)* *(held)*
- **#7086**: Out-of-band: re-verify SG13CMOS5L emulator as-routed LVS with the #6843-fixed klt extract (expect 109 SRAM pins, 0 errors) *(curated)*
- **#7882**: CI: nothing surfaces a failure of the daily canary-inventory check *(curated)*
- **#7905**: klt sim/pex batch: keep_artifacts returns no per-corner ngspice log and a corner.cir that includes a non-retained job path *(curated)*
- **#8416**: Automated release blocked: "Push the release branch and open the PR" failed *(curated)* *(held)*
- **#8481**: klt signoff --attest: accept a result already produced earlier in the same CI job (split from #8480) *(curated)*
- **#8488**: CodeQL default setup: 455 s of Rust analysis on every PR push and main push *(curated)*
- **#8727**: klt verify publish: a DRC verdict for die-sized layouts instead of 'DRC: not run' *(curated)*
- **#8748**: klt verify publish: render without text labels by default, record DRC truthfully, document the standard README Layout section *(curated)* *(held)*
- **#8778**: Evidence client: send the artifact-broker's caller-reported run headers (2am#9177) *(curated)*
- **#8977**: lvs: 0.10.0 exhausts the default combine_devices retry budget on most runs of a stream that 0.9.2 combines in every run *(curated)* *(held)*
- **#8993**: klt sim decks[]: a stated batch.job_timeout_s does not reach the deck job's job.json timeout_seconds *(curated)* *(held)*
- **#9061**: Observe the paginated release-PR lookup live on the next Release run with a release PR open *(curated)* *(held)*
- **#9111**: functional-verification: options.initial_state is refused with testbench.verilog_top, so a self-checking Verilog bench cannot run a gate-level netlist from a seeded power-up state *(curated)*
- **#9112**: Daily canary inventory check failed *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#8810**: Remove the stale eecircuit-engine version constant from the playground *(hermit)* *(held)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#8890**: Hierarchical analog floorplanning with shape alternatives and route-aware refinement

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 3 |
| Important | 4 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 2 |
| In Progress (`loom:building`) | 15 |
| Held, no other bucket | 24 |
| PRs awaiting review | 8 |
| Approved PRs awaiting merge | 3 |
| Curated | 28 |
| Architect / Hermit proposals | 2 |
| Active epics | 2 |
<!-- guide:plan-body:end -->

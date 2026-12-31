# Work Plan

Current work from GitHub labels. Long-term direction lives in [ROADMAP.md](ROADMAP.md).

<!-- guide:plan-body:start -->
_Generated: 2026-12-31T16:09:49Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] *(held: champion critical-file hold)*

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks)
- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4)
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

_None._

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped — open PR #11373 (held)

## In Progress

Issues currently being built (`loom:building`).

- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4)
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match
- **#11739**: klt equiv: no way to state an assumption on inputs, and X handling is not selectable
- **#11837**: place-and-route: macro_pg_pins contact check is 'unmeasured' for a macro whose LEF has FOREIGN
- **#12082**: lvs (asap7): no black-box compare for hard macros, layout.abstract_cells is refused on the FinFET deck
- **#12104**: lvs: pure pass-through ports cannot be confirmed by identity, so a permutation among them passes as match
- **#12243**: sim batch: launch times out after 900 s with no cause shown; job-status and cancel then hang
- **#12360**: klt signoff: violation_outside_excepted_cell does not say which markers or rules were outside the excepted cells
- **#12363**: klt drc --backend batch cannot stage a digest-pinned layout larger than the source upload cap
- **#12364**: pex --resistance-network: supply rails and large nets still fall back to the lumped star, so a block netlist cannot be simulated with wire resistance

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

- **#11720**: klt pex: escape the testbench name and message in the cause stderr lines *(held)*
- **#11843**: fix(place-and-route): measure macro supply-pin contact through a LEF FOREIGN *(held)*
- **#12362**: signoff: say which rules a lapsed foundry-cell exception left unaccounted for *(held)*

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides), and PRs marked `*(draft: not queued)*` are drafts the Champion queue skips.

- **#11373**: feat(wave): ship klt-wave as the klt-wave-native wheel behind klayout-tools[wave] — closes #11114 *(held: champion critical-file hold)*
- **#12365**: feat(drc): accept a digest-pinned layout URL under --backend batch — closes #12363

## Proposed

Issues carrying `loom:curated`.

- **#3962**: Split cli/parser.py: move per-verb parser registration into verb modules (190 commits / 20 conflict merges in 5 weeks) *(curated)*
- **#4351**: klt sim --backend batch: add --cancel JOB_ID (needs fleet-side cancel primitive) *(curated)* *(held)*
- **#9182**: sim batch image: the 2026-11-13 image (ngspice-47) cannot start a transient that ngspice-46 started — transient op fails, gmin/source stepping hands the VBIC thermal limiter a NaN *(curated)* *(held)*
- **#9786**: Recover and resume curated DRC results after a batch timeout *(curated)* *(held)*
- **#9993**: klt sim --batch-set: a member whose launch waits out --wait-for-capacity ends not_launched, is not re-submitted by --capacity-retries, and its message points at --attach for a job that never runs *(curated)* *(held)*
- **#10061**: klt mom: two-port spiral result with port Q peak and self-resonance (#10057 phase 4) *(curated)*
- **#10377**: sky130 blocks draw rpm coincident with poly_rs (rpm.3: 648 violations across three committed layouts) *(curated)* *(held)*
- **#10783**: Benchmark agents with and without klt on the same layout tasks *(curated)* *(held)*
- **#10805**: klt pex: the stderr line for a failed device-only leg prints the testbench name raw, so it can forge a line *(curated)*
- **#11114**: klt wave: unusable from a PyPI install because the klt-wave native binary is not shipped *(curated)*
- **#11250**: synthesize: no stable output for the elaborated (pre-mapping) design, for structural checks *(curated)* *(held)*
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration) *(curated)*
- **#11633**: klt sim: --attach <job id> collects a job through a request whose corners are disjoint from it when the unit counts match *(curated)*
- **#11739**: klt equiv: no way to state an assumption on inputs, and X handling is not selectable *(curated)*
- **#11765**: drc: negative_control cannot override deck_vars/top, so a control with a different top cell name fails to run *(curated)* *(held)*
- **#11837**: place-and-route: macro_pg_pins contact check is 'unmeasured' for a macro whose LEF has FOREIGN *(curated)*
- **#12073**: mom: rerun the two-port spiral FEM at the same driven terminal as klt mom *(curated)* *(held)*
- **#12082**: lvs (asap7): no black-box compare for hard macros, layout.abstract_cells is refused on the FinFET deck *(curated)*
- **#12104**: lvs: pure pass-through ports cannot be confirmed by identity, so a permutation among them passes as match *(curated)*
- **#12107**: klt sim batch: ihp-sg13cmos5l has no job ceiling above the 3600 s sim one (needs a fleet profile or image change) *(curated)* *(held)*
- **#12243**: sim batch: launch times out after 900 s with no cause shown; job-status and cancel then hang *(curated)*
- **#12319**: klt sim: fleet runner image predates checks.terminal_voltage, so batch runs cannot use it *(curated)* *(held)*
- **#12360**: klt signoff: violation_outside_excepted_cell does not say which markers or rules were outside the excepted cells *(curated)*
- **#12363**: klt drc --backend batch cannot stage a digest-pinned layout larger than the source upload cap *(curated)*
- **#12364**: pex --resistance-network: supply rails and large nets still fall back to the lumped star, so a block netlist cannot be simulated with wire resistance *(curated)*

## Proposed (Architect / Hermit)

- **#485**: Live digital fleet validation — measure T_o/t, derive the K-selection rule *(architect)* *(held)*
- **#12215**: Remove the unused yield limits reader and correct stale references to it *(hermit)* *(held)*
- **#12273**: Share the pinned wheel installer between the GF180 live check and SRAM SPEF benchmark *(hermit)*
- **#12283**: Share batch request path joining across DRC, extraction and LVS *(hermit)*
- **#12286**: Remove the test-only excluded_models index that duplicates the live netlist scan *(hermit)*
- **#12298**: Share the STA path-delay and multicycle measurement parser *(hermit)*
- **#12304**: Remove unused release-prep heading regex and stale fragment-reader references *(hermit)*
- **#12307**: Remove the test-only resumable_job_id wrapper and test the resumable_job result dispatch consumes *(hermit)*
- **#12309**: Move the test-only _sta_script_lines and _sta_netlist_script_lines wrappers out of post_route_sta.py *(hermit)*
- **#12317**: Remove the test-only _section_sigma_params wrapper left behind by the deck-level mismatch scan *(hermit)*
- **#12329**: Share the DRC and LVS batch capacity-wait resolver *(hermit)*

## Epics

- **#2570**: Friction: no ihp-sg13g2 remote-sim AMI, so klt sim's batch backend cannot run a PDK klt fully supports locally
- **#10057**: klt mom: model the layered lossy substrate so on-chip spiral inductors get a Q peak and self-resonance
- **#11333**: Chip assembly: pad ring, block placement and full-chip signoff from one request (prior art: Chipathon 2026 integration)

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 1 |
| Very important | 0 |
| Important | 3 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 0 |
| In Progress (`loom:building`) | 11 |
| Held, no other bucket | 16 |
| PRs awaiting review | 3 |
| Approved PRs awaiting merge | 2 |
| Curated | 25 |
| Architect / Hermit proposals | 11 |
| Active epics | 3 |
<!-- guide:plan-body:end -->

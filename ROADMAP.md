# Roadmap

The target capability: an agent can take a spec through one of three peer
paths on an open PDK, unaided, with every step headless and
JSON-contracted — analog (spec → schematic/generator → sized circuit →
layout → DRC/LVS clean → extracted netlist → simulation-verified),
digital (spec → RTL → synthesis → place-and-route → DRC/LVS clean →
timing-closed), and mixed-signal (both paths plus the signoff seam
between them). See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how
the pieces fit and how new engines are adopted.

**Status as of 2026-12-05, `main` @ `ae519b792`.** Work is tracked in GitHub issues (Loom-orchestrated);
[WORK_PLAN.md](WORK_PLAN.md) is the generated per-label queue. This document says where we are going
and in what order, not who is doing what. When an issue or epic contradicts it, one of the two gets updated.

## Where it stands

Latest tag `v0.10.0`, on PyPI since 2026-12-05. `site/src/data/cli.generated.json` records 70 verbs, 102 MCP
tools and 5 curated decks, and `src/klayout_tools/pdk_families.py` names five families: sky130, gf180mcu,
sg13g2, sg13cmos5l, asap7. The build order mirrored kicad-tools, adapted to IC layout; the phases are kept here
as the record of how the surface was built.

| Phase | State | Evidence |
|---|---|---|
| 0 scaffold | done | repo, license, CI, project site |
| 1 read | done (v0.1.0) | `klt layers` / `cells` / `stats` |
| 2 check | shipped | `klt drc`, `precheck`, `socket-check`, `ring-check`, `seam-check`, `keepout-check`, `layout-metrics`; since joined by `erc`, `array-check`, `tap-distance`, `interface-check` (`docs/cli/`) |
| 3 write | shipped | `klt gen` / `gen-compose` / `draw`, per [layout-generator-spike](docs/design/layout-generator-spike.md); `layout-plan` family added since |
| 4 extract & verify | shipped | `klt extract` / `lvs` / `extract --parasitics` (#217) / `pex` (Epic #709, closed) |
| 5 agent surface | partial | gallery (`blocks/` → klayout-tools.org) and the generic MCP bridge (`klt mcp serve`) live; reasoning module not started |

Beyond the phases, each capability arrived by a design spike (docs/ARCHITECTURE.md, "How capabilities arrive"):

- **Analog path, end to end:** [`examples/design-pipeline/`](examples/design-pipeline/) runs a sky130 5T
  OTA from proposal through DRC, LVS, extraction, post-extraction sim and a `klt mom` cross-check.
  `klt sim` (ngspice; local, remote and batch backends) came from the
  [SPICE corner-runner spike](docs/design/spice-corner-runner-spike.md).
- **Digital path:** the Yosys + OpenROAD engine class (Epic #391, closed) ships as `klt synthesize`,
  `techmap`, `place-and-route`, `sta`, `equiv`, `formal`, `functional-verification` and `power`.
- **Mixed-signal seam:** Epic #393 is closed; `klt lef-abstract`, `interface-check` and `power-intent`
  exist. Co-simulation remains a proposal
  ([survey](docs/design/co-simulation-approach-survey.md), recommends real-number modeling for v1).
- **Extraction fidelity** ([roadmap](docs/design/extract-fidelity-roadmap.md)): Stage 0, Stage 2a (#760),
  scoped first increments of 2b (#976) and 3 (#977), a resistance graph (#2982), and the Method of
  Moments solver `klt mom` (Epic #701, closed). Stage 2c is not started.
- **Field simulation:** `klt em` wraps Geode for electrostatic capacitance on a labelled layout region and
  PDK stackup, for steady heat and for Joule self-heating (Epic #708, closed; PRs #5937, #6686, #6803,
  #7894). Driven and eigenmode solves, ports and frequency sweeps remain proposals
  ([em-field-sim-spike](docs/design/em-field-sim-spike.md)).
- **Changed since the last edit of this file (2026-11-13):** 68 → 70 verbs, 95 → 102 MCP tools. One line
  per capability, citing the issue or PR that landed it:
  - **ASAP7 digital route:** `klt place-and-route` counts deck `M1.S.2`–`M1.S.5` hits on router via pads
    (#4495, PR #5739), repairs off-grid M4 and the pdngen M2–M5 power stack after the DEF→GDS merge
    (#7817, #6909), and takes `--from-def` to run that merge alone (#7721).
  - **Layer assignment:** `klt gen-compose` searches for a replayable per-net routing plane with
    `routing.suggest_layers` (#1962, PR #7943); `klt layout-plan execute` retries an incomplete route
    with a replacement that must match under LVS and pass curated DRC (#8633); well-tap repair (#8879)
    and compact column placement (#8880) joined it.
  - **DRC and decks:** `klt drc --backend batch` (#8360) and `klt deck diff` (#5680); gf180mcu `DF.1c`
    (#5719) and sky130 `difftap.10` (PR #9055) transcribed into the curated decks.
  - **LVS and extraction:** per-instance power domains in `power_connectivity.domains` (#8996), substrate
    body pins (#8325) and `klt lvs --omit-mismatches` (#5610); `klt pex --engine klayout-runset` (#6559)
    and `klt pex --resistance-network` (#6899); gf180mcu `metal_sidewalls` curated (#5742).
  - **Simulation:** `klt sim --check` (#5821), `--regrade` (#6778), `--cancel` (#4351) and
    `batch.job_timeout_s` (#5544); gate-level netlist sources (#5638) and `measurements[].derive` (#7184).
  - **Signoff:** `klt signoff --repin` (#5527), `{"glob": ...}` inventory members (#5614) and
    `--diff-reports` (#6850).
  - **Agent surface:** request schemas served as MCP resources (#5420, PR #5425), `klt cell-hash` for
    foundry-cell signoff exceptions (#6946, PR #7104), and the `klt verify` action publishing the rendered
    layout to a rolling release (#8580, PR #8590).
  - **Benchmarks:** a seeded 40-design sky130A sample with a published baseline (#8183) and the Tiny
    Tapeout ABC-recipe sweep (#8184), which closed Epic #520.
  - **Release:** v0.9.2 and v0.10.0 cut; release prep assembles `changelog.d/` fragments (#6424) and
    creates the GitHub Release from the CHANGELOG (#5861). The cadence-gated automated release (#5005)
    is in review as PR #7859.

## Now

Can start today; one PR each. Rebuilt from the open tracker on 2026-12-05 (22:55 UTC): an item is listed
only if it is open, not held (`loom:blocked`, `loom:operator`) and without an open PR. Seven qualify and
every one is already claimed (*claimed*: Builder lease on 2026-12-05), so nothing here is free to pick
up. Every other open issue is claimed, held, or named under **Next** or **Blocked and waiting**.

| What | Done when | Issue |
|---|---|---|
| gf180mcu curated DRC deck lacks `SB.13` (minimum SAB area, 2 µm²) | `klt drc --deck gf180mcu` reports `sab.area.1` on a SAB shape below 2 µm² and not on one of exactly 2 µm² | #9059 *claimed* |
| `klt gen res_array` rounds each series unit to the grid and drops the remainder without saying so | the report carries `drc_hints.length_drawn` with the requested and drawn lengths, and a `warnings[]` entry naming both totals | #9066 *claimed* |
| `klt erc` finds a tie's net only through stream label text, so a well class biased at an unlabelled net reads `erc.missing_tie` whether or not it is strapped | a tie `anchor` grades such a class: `clean` when every well is strapped, one `erc.missing_tie` on a well whose taps are deleted, a spec error for an anchor on no conductor | #9067 *claimed* |
| `substrate_bodies[].ties` is `[]` for a passing tie whose `net` is not also declared in `nets[]` | a tie whose labelled net reaches a body appears in that body's `ties`, declared in `nets[]` or not | #9068 *claimed* |
| A `subckt-call` reference reads a standard SPICE scale suffix (`420000u`) as micrometres, 1e6× too large | under `.option scale=1.0u`, `w=420000u l=150000u` matches a 0.42 × 0.15 µm device; without the directive it draws a `device.implausible_dimensions` warning naming the missing `.option scale` | #9069 *claimed* |
| The sky130 reference device map lacks the standard-cell library's own `sky130_fd_pr__special_*` wrappers, so its SPICE cannot resolve | the library's SPICE serves as a reference source as shipped, without a hand-written `reference.device_map` | #9070 *claimed* |
| `routing.suggest_layers` publishes no replayable mapping when no complete assignment is found, though a better partial one was evaluated | on `budget_exhausted` and `conflict`, `layer_suggestions.closest_trial` carries the best partial `assignments`, and replaying it reports the same `unrouted_nets` | #9071 *claimed* |

## Next (unblocked by a named item above or by curation)

- **Finish the `cli/parser.py` split** (#3962). The 2026-12-02 ruling keeps it a living tracker and has
  Curator file one child issue per cluster; the extract and DRC clusters have moved. Done when each
  verb's argparse registration lives in its own module.
- **Extraction Stage 2c** (side-overlap fringe): the fidelity roadmap still records it "**not started** —
  no coefficient field on `ParasiticsDeck`, no deck data, no geometry pass". Done when per-net total
  capacitance is graded against the magic oracle per that roadmap. No issue yet; needs a scope note
  first because 2b is only partly shipped.
- **gen-compose track assignment on one plane:** the decision record leaves crossing (non-nested,
  partially overlapping) span pairs "deferred here, not solved". Its second-plane exit is now searchable
  (`routing.suggest_layers`, under **Where it stands**); what remains is the up-front, column-level track
  assigner. No issue yet; needs a scope note first.

## Later

Direction; each needs its question answered first.

- **LLM reasoning module** (strategy in the model, geometry in the tools). Question: what does it add
  as a contract beyond the MCP bridge plus `klt kb`, and which friction issues would it close?
- **Curated per-verb MCP tools, prompts, HTTP transport** (out of scope of the first increment per
  `docs/guides/mcp-server.md`). Question: which verbs do agents misuse through the generic schema?
- **Driven, full-wave `klt em` solves** (spiral-inductor L/Q/SRF, block-boundary S-parameters). Question:
  pin/net-name ports or raw geometric ports, and does Geode meet its Mohan/MoM-PEEC oracle on a fixture
  drawn by this repo's own pipeline?
- **Mixed-signal co-simulation.** Question: commit to the surveyed real-number-modeling contract, or wait for a block that demands it?
- **Chip assembly** (`klt chip`: pad ring, block placement and full-chip signoff from one request,
  Epic #11333; the request schema, I/O library description and reuse plan are settled in
  [docs/design/chip-assembly.md](docs/design/chip-assembly.md), which also fixes the two gallery
  blocks the end-to-end case uses). Question: does the ring match `padring`'s placement on the
  Chipathon die, and does the I/O library description carry `sky130_fd_io` with data only?
- **A digital worked example** beside the analog one in `examples/`. Question: which CI host carries the real OpenROAD/Yosys binaries?
- **Knowledge base** of published circuit designs (`kb/`, open sources only) keeps growing alongside.

## Blocked and waiting

Open at 2026-12-05; grouped by what each waits on.

- **A live run under operator authority.** #3289 (`klt signoff` generator-command evidence needs a real
  Spot launch), #4449 (`klt sim commands` on the Spot fleet with the rebuilt eda-sim image), #4351
  (`klt sim --cancel` needs a captain or administrator profile), #5332 (a real eight-worker Spot submission).
- **Fleet measurements.** #378 waits on a published SKY130A worker and 384 Standard vCPUs; #528, then
  #527, wait on #378; #485 waits on the digital canary (2AMLogic/marketing#56); #3073 waits on a
  fleet-side progress signal.
- **A reviewed fix.** #5002 (its `options.sdf` hold stays until klt ships one) and #5322 (the
  `hints.same_nets` change that matched a full GF180 SRAM from the GDS is still local).
- **A parked PR.** #4771 waits on PR #4772, which awaits a decision on the per-member plan and result
  contract.
- **An image bake (administrator step).** #2570 waits on #2574, the ihp-sg13g2 remote-sim AMI that only
  `--backend remote` needs; #6897 waits on the batch-runner image being rebaked at 0.10.0, which PyPI
  already serves.
- **A CI environment.** #4075: `Install the klayout binary` still times out in the ASAP7 DRC deck
  fixtures job.

## How progress is driven

The forcing function is real IP, not synthetic examples. We use
klayout-tools daily to push actual block designs forward — PHY-class blocks
on open PDKs, starting on sky130 — and every place the tools bind, chafe,
or fall short becomes a friction issue filed here. Block-design repos start
private and go public once they clear a Tier-2 audit — the 2026-07-31
disclosure split for open-PDK canary repos — and wave 1 has already
flipped public; the friction is public throughout, win or lose on
disclosure timing. kicad-tools grew its router and DRC surface exactly
this way, board by board.

## Not planned (for now)

Full-chip digital P&R and timing closure (block-level placement and
routing aids are fair game when an epic spikes them), and anything
requiring a proprietary PDK. Open PDKs are the arena; the point is the
agent-native surface, not competing with signoff tools. A `pyo3`-backed
Rust core stays later-and-only-where-measured, per the rewrite rule.

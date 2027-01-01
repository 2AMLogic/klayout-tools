# Module Ownership Map for Multi-File klt Verbs

This document maps each `klt` verb implementation to its constituent modules, identifying which file owns which piece of functionality for verbs that span multiple Python source files.

[ARCHITECTURE.md](ARCHITECTURE.md) establishes the principle: "Verb modules stay self-contained, except PDK resolution." This map helps readers find where a specific piece of a multi-file verb lives, without having to grep the codebase.

## Derivation Method

This map is **mechanically assisted, hand-verified**:

1. **CLI parser registration** in `src/klayout_tools/cli/parser.py` and the per-verb `src/klayout_tools/cli/parsers/<verb>.py` modules: each verb's entry point via `set_defaults(func=<verb>_cmd.run)`
2. **Import graph analysis**: tracing the `from .. import` chains in each `<verb>_cmd.py` module to find all related modules
3. **Module docstrings**: extracting the first paragraph from each module's `"""..."""` to document ownership boundaries

[`scripts/derive-module-ownership.py`](../scripts/derive-module-ownership.py) automates most of this — grouping modules whose names share a verb's name (with a `_` boundary, so a sibling verb that happens to share a prefix, e.g. `gen` vs. `gen_compose` or `sta` vs. `stats`, is never misattributed) — but its output is **not** byte-identical to this doc, for two reasons that make full mechanical reproduction impractical:

- **Verb/module name mismatches require judgment the script can't automate.** `klt yield`'s core logic lives in `yield_analysis.py` (not `yield.py`, which doesn't exist), and `klt sta`'s lives in `post_route_sta.py` (not `sta.py`, which is a *different*, unrelated module — see the `sta` entry below). These are exactly the cases this doc exists to flag, but the script has no way to know a verb's core module is named differently from the verb itself.
- **The script's own "multi-file" filter (≥2 non-cmd modules) is a heuristic, not the deciding rule.** A verb whose CLI command file (`<verb>_cmd.py`) delegates to a *single*, oddly-named core module (`yield`, `sta`, `signoff`) is still worth mapping here even though the script's filter excludes it — the whole point is finding where a verb's logic actually lives, not just verbs that happen to span 2+ files by that count.

Run the script to validate the *unambiguous* entries (verb name == core module name, e.g. `extract`, `lvs`, `sim`) and as a starting point for new ones; treat its output as an aid, not a generator, for the name-mismatch cases called out inline below.

## Multi-File Verbs

The following verbs are implemented across more than one source file. Each entry lists the module name (as a Python `import` path) and a one-line description of its role.

### characterize

The `characterize` verb turns one standard cell's SPICE netlist — or a batch of cells' — at one PVT corner, into one NLDM Liberty (`.lib`) timing and power model — the write side of the Liberty path `sta`/`synthesize`/`place_and_route` already read.

- **characterize_cmd** (`cli/characterize_cmd.py`): CLI interface, JSON envelope output, request document handling
- **characterize** (`characterize.py`): Core extraction engine — request resolution, single-deck grid stimulus generation, `klt sim` driving, `.meas` reshape into NLDM tables, and the `native/statime` round-trip check
- **characterize_arcs** (`characterize_arcs.py`): Liberty boolean-`function` parsing and combinational timing-arc derivation — which arcs exist, each arc's `timing_sense`, and the side-input state it must be measured under. Pure logic, no simulation
- **liberty_writer** (`liberty_writer.py`) renders Liberty text and re-exports the NLDM data model from `liberty_writer_model.py`, including `Library`, `Cell`, `Pin`, `TimingArc`, `ConstraintArc`, `InternalPower`, `LeakagePower`, and `Table2D`. The writer's docstring explains how it complements the reader in `native/statime/src/liberty.rs`.
- **liberty_compare** (`liberty_compare.py`): arc-by-arc comparison of two Liberty files (delay, transition, internal power, leakage) under per-field `max(rel * |ref|, abs)` tolerances — the `--compare-to` accuracy harness. Pure: two paths in, a JSON-serialisable report out

### chip

The `chip` verb assembles a chip in stages from three JSON documents (a die file, an I/O library description and a request); two stages have shipped. `check` validates a [`klt.io_library/1`](schemas/io-library.schema.json) I/O library description against the LEF, Liberty and GDS of its source (issue #11567), and `ring` builds the pad ring from a die file and a chip request (issue #11568). Contract: [design/chip-assembly.md](design/chip-assembly.md) sections 3, 4, 5, 6.1 and 6.2.

- **chip_cmd** (`cli/chip_cmd.py`): CLI adapter — exit codes, the shared envelope, `-o`, the shipped-name shortcut
- **chip_check** (`chip_check.py`): the stage — resolves the document (a path or a shipped library name), runs the loader, wraps the result in the design note's stage envelope with the shared `provenance` block
- **io_library** (`io_library.py`): the loader's orchestration — resolve the source, read every LEF, the Liberty corner and the GDS, run the per-cell checks, the library policy, assemble the `io_library` report block
- **io_library_description** (`io_library_description.py`): the `klt.io_library/1` vocabulary — format id, roles, io_types, limit kinds, `IoLibraryError`, the `chip.*` finding shape and their `checks[]` rows
- **io_library_description_rules** (`io_library_description_rules.py`): the hand validation of a description against `docs/schemas/io-library.schema.json`, including the cross-references the schema cannot express
- **io_library_views** (`io_library_views.py`): where the views come from (`libs.ref/<library>` of the resolved PDK, or a project's stream files) and the Liberty corner — `current_unit`, `drive_current`
- **io_library_stream** (`io_library_stream.py`): the metal-and-vias-only `LayoutToNetlist` extraction behind `feeds`/`joins`, on the PDK's curated stackup and layer map
- **io_library_cells** (`io_library_cells.py`): the LEF-side checks per cell — macro, rail pin `USE`, bond landing, core terminals and their core-edge access, modes, feed rail, breaker rails
- **io_library_cell_facts** (`io_library_cell_facts.py`): the stream-, Liberty- and GDS-side checks per cell (`feeds`/`joins`, `pad_current`, ESD sub-cells), `load_cell`, and the library-level policy
- **io_library_shapes** (`io_library_shapes.py`): LEF pin geometry without losing polygon outlines
- **chip_ring** (`chip_ring.py`): the `ring` stage — loads and pins the documents, runs the steps below in order, writes the artifacts and builds the envelope
- **chip_model** (`chip_model.py`): exact micron-to-nanometre arithmetic, DEF orientations and the document field checks both loaders share
- **chip_die** (`chip_die.py`): the `klt.chip.die/1` loader and its consistency findings
- **chip_request** (`chip_request.py`): the `klt.chip.request/1` validation and the refusal of geometry
- **chip_assign** (`chip_assign.py`): block-slot selection and the cell of every pad slot
- **chip_place** (`chip_place.py`): corner and pad placement, and the exact filler and breaker fill of every gap
- **chip_rails** (`chip_rails.py`): supply domains, where breakers go, and the net of every rail segment
- **chip_netlist** (`chip_netlist.py`): the ring's Verilog and SPICE
- **chip_def** (`chip_def.py`): the DEF writer
- **chip_ring_gds** (`chip_ring_gds.py`): writes the ring stream and checks its rails with `klt seam-check` and `klt ring-check`

### deck

The `deck` verb identifies a built-in DRC/LVS rule deck and resolves it back to the release that shipped it.

- **deck_cmd** (`cli/deck_cmd.py`): CLI interface for `klt deck resolve` / `hash` / `info`
- **decks.history** (`decks/history.py`): Deck resolution engine — content-hash and `(name, version)` lookups against the generated release-history table

`deck_cmd.py` also imports `_provenance.py` for shared PDK-resolution provenance identity — that module is the explicit "except PDK resolution" carve-out to the self-containment principle noted at the top of this doc, and is shared by `drc`/`lvs`/`extract`/`sim`/`precheck` too. It is not code owned by `deck` itself, so it is not listed as one of `deck`'s constituent modules.

### extract

The `extract` verb extracts SPICE-compatible netlists from layout. Its implementation is spread across several modules for modularity and maintainability.

- **extract_cmd** (`cli/extract_cmd.py`): CLI interface, argument parsing, JSON envelope output serialization, request document handling
- **extract** (`extract.py`): Core netlist extraction engine; main public API (`run_extract()`) and data structures
- **extract_abstract** (`extract_abstract.py`): Black-box cell abstraction subsystem (cell-level abstractions with pins, per `--abstract-cells`)
- **extract_parasitics** (`extract_parasitics.py`): RC-parasitics measurement and critical-net analysis (geometry-based R/C computation)
- **extract_parasitics_coupling** (`extract_parasitics_coupling.py`): Net-to-net coupling capacitance for `--parasitics` — vertical-overlap coupling and critical-net-scoped lateral sidewall coupling; a leaf module split out of `extract_parasitics.py` (issue #8256)
- **extract_parasitics_emit** (`extract_parasitics_emit.py`): SPICE device emitters behind `_inject_parasitics` — the per-net distributed ladder, star, Gamma-shunt and lumped ground C/L branches plus the coupled-pair `cc_*` capacitors; a leaf module split out of `extract_parasitics.py` (issue #8384)
- **extract_parasitics_neighbours** (`extract_parasitics_neighbours.py`): Box-tree candidate search over per-net regions, shared by the vertical-overlap and cross-layer coupling passes so neither compares every net against every other (issue #12187)
- **extract_progress** (`extract_progress.py`): Per-stage wall-clock timing (the response's additive `timing` object) and stderr progress/heartbeat for long runs
- **extract_report** (`extract_report.py`): Netlist-report-description subsystem — shapes an already-resolved `kdb.Circuit`/`kdb.LayoutToNetlist` into the response's `devices[]`/`nets[]` arrays, `device_counts`, and the layer/net warning lists (`merged_net_labels`, `unbiased_pmos_body_nets`, `single_terminal_nets`, `ignored_layers`, `device_recognition_only_layers`, the `parasitics` deck-gap reports)
- **extract_spef** (`extract_spef.py`): SPEF (Standard Parasitic Exchange Format) export subsystem (identifiers, netgen integration, RC-star node generation)
- **decks.extraction** (`decks/extraction.py`): PDK-specific extraction deck management (deck selection, validation)

### functional_verification

The `functional_verification` verb orchestrates cocotb-based testbench execution and SDF timing annotation for verification flows.

- **functional_verification_cmd** (`cli/functional_verification_cmd.py`): CLI interface, job orchestration, JSON output
- **functional_verification** (`functional_verification.py`): Core testbench invocation, cocotb orchestration, result collection
- **functional_verification_sdf** (`functional_verification_sdf.py`): SDF (Standard Delay Format) timing annotation subsystem (DEF→SDF mapping, annotation generation)
- **functional_verification_sdf_pipeline** (`functional_verification_sdf_pipeline.py`): SDF back-annotation orchestration — pre-run SDF normalization pipeline and DUT wrapper/`$sdf_annotate` shim generation (`prepare_sdf_annotation`), and the post-run diagnostic gate (`verify_sdf_diagnostics`)
- **functional_verification_sdf_preflight** (`functional_verification_sdf_preflight.py`): pre-build `options.sdf` refusals — inputs that would abort `vvp`, and nonzero `INTERCONNECT` delays Icarus cannot annotate from a fanned-out top-level input bus bit (#11990)

### gen

The `gen` verb generates circuit layouts from PDK generators and composition rules.

- **gen_cmd** (`cli/gen_cmd.py`): CLI interface for generator and slicer invocation, parameter loading
- **gen** (`gen.py`): Core generator dispatch, instance creation, hierarchy building, layout output
- **gen_cmos_row** (`gen_cmos_row.py`): `klt gen cmos_row` — runs the `cmos_row*` stages from a SPICE subcircuit and publishes the GDS with its `klt.cmos_row.report/1` document (#11302)
- **gen_layer_params** (`gen_layer_params.py`): PDK-specific parameter resolution and lookup tables (layer geometries, spacing rules, device parameters per family)
- **gen_describe** (`gen_describe.py`): Per-family request validation and response description — the `_<family>_validate()` bounds checks and the `_<family>_describe()` functions that turn a built layout into the response envelope's `device_count`/`ports`/`drc_hints` fields; split out of `gen.py` per issue #2347

### gen_compose

The `gen_compose` verb composes multi-instance circuits by applying routing and hierarchy rules.

- **gen_compose_cmd** (`cli/gen_compose_cmd.py`): CLI interface, request document handling, JSON output
- **gen_compose** (`gen_compose.py`): Core composition engine, instance placement and hierarchy
- **gen_compose_routing** (`gen_compose_routing.py`): Internal routing logic and connection management (pin-to-pin routing, layer assignment)

### lvs

The `lvs` verb compares extracted and reference netlists and reports structured mismatches.

- **lvs_cmd** (`cli/lvs_cmd.py`): CLI interface, argument parsing, JSON envelope output serialization
- **lvs** (`lvs.py`): Core netlist comparison engine, mismatch detection, public API
- **lvs_mismatch** (`lvs_mismatch.py`): Mismatch classification, tolerance handling, and filtering subsystem (net/device mismatch categorization)
- **lvs_netgen** (`lvs_netgen.py`): netgen engine subprocess invocation, output parsing, and report interpretation

### pdk

The `pdk` verb discovers and resolves an installed PDK, and answers queries against it (standard-cell libraries, shipped PyCell libraries, cross-section/stackup dumps).

- **pdk_cmd** (`cli/pdk_cmd.py`): CLI interface for `klt pdk find` / `list` / `cells` / `pcell-check` / `stackup`
- **pdk** (`pdk.py`): Core PDK discovery/resolution engine (`find_pdk()` / `list_pdks()`)
- **pdk_cells** (`pdk_cells.py`): Standard-cell library device-flavor/voltage-domain queries and Liberty-corner resolution (`klt pdk cells`); split out of `pdk.py` per issue #1884
- **pdk_pcell** (`pdk_pcell.py`): Reaches a resolved PDK's own shipped KLayout PyCell libraries (`klt pdk pcell-check`, issue #1535)
- **pdk_stackup** (`pdk_stackup.py`): Normalized PDK cross-section/stackup dump (`klt pdk stackup`, issue #1609) — variant resolution and report assembly; the curated tables are data-only modules (issues #10062 and #10063)
- **pdk_stackup_conductors** (`pdk_stackup_conductors.py`): Live tech-LEF overlay, resistance fallback, and conductor reporting
- **pdk_stackup_sky130** (`pdk_stackup_sky130.py`): Curated sky130A and sky130B BEOL stack-up tables with their open_pdks provenance
- **pdk_stackup_gf180mcu** (`pdk_stackup_gf180mcu.py`): Curated gf180mcu A–D BEOL stack-up tables with their open_pdks provenance
- **pdk_stackup_ihp** (`pdk_stackup_ihp.py`): Curated IHP sg13g2 and sg13cmos5l BEOL stack-up tables, including the epi-on-bulk `substrate_layers`
- **pdk_stackup_asap7** (`pdk_stackup_asap7.py`): Curated ASAP7 predictive BEOL stack-up table (M1–M9)
- **pdk_asap7_models** (`pdk_asap7_models.py`): Pinned acquisition of the ASAP7 RVT/TT Verilog cell models — the pin table, SHA-256 verification and the published descriptor root (`klt pdk asap7-models`, issue #8772)

`pdk_models.py` is **not** part of this split — it's a genuine cross-verb shared module (imported by `extract`, `lvs`, `sim`, `gen_layer_params`, and others), not `pdk`-exclusive code.

### place_and_route

The `place_and_route` verb runs placement, global/detail routing, and post-PnR optimization steps.

- **place_and_route_cmd** (`cli/place_and_route_cmd.py`): CLI interface, JSON envelope and request document handling
- **place_and_route_from_def_text** (`cli/place_and_route_from_def_text.py`): `--format text` rendering of a `--from-def` merge-only report — the merge's inputs and repair results, the PDN facts measured from the DEF and the `--gds` DEF↔GDS correspondence (issues #7721, #11569)
- **place_and_route** (`place_and_route.py`): Core place-and-route engine coordination (tool invocation, flow control)
- **place_and_route_request** (`place_and_route_request.py`): Request validation — the pure validators/resolvers for the request document plus `PlaceAndRouteError` (issue #3699); re-exported from `place_and_route`
- **place_and_route_pdn_presets** (`place_and_route_pdn_presets.py`): Data-only table of named per-platform PDN preset recipes for `request.power.preset` (issue #2123), each transcribed and cited from its platform's own PDN config; re-exported from `place_and_route_request`
- **place_and_route_power_request** (`place_and_route_power_request.py`): `request.power` validation — preset resolution, power/ground net names, strap and via-stack connect geometry, and the `tapcell` distance override (issues #1091, #1133, #2123, #3051); re-exported from `place_and_route_request`
- **place_and_route_gds_merge** (`place_and_route_gds_merge.py`): Post-PnR GDS file merging, port cleanup, and design finalization
- **place_and_route_min_area** (`place_and_route_min_area.py`): Post-route minimum-**area** repair pass over the merged GDS — floors routed metal against the resolved PDK family's own `*.area.*` deck rules and reports what it could not repair safely (issue #2139); called only from `place_and_route_gds_merge._merge_def_to_gds`
- **place_and_route_min_area_limits** (`place_and_route_min_area_limits.py`): Where that repair reads each layer's area, width and spacing floors from — the family's curated `DrcRule` table, or for a family whose deck is a KLayout script (ASAP7) its transcribed plain limits — plus the skip reasons that name which source was looked at (issue #9447); called only from `place_and_route_min_area.repair_min_area`
- **place_and_route_sta** (`place_and_route_sta.py`): Post-routing static timing analysis integration (timing closure, slew/delay annotation)
- **place_and_route_stage_output** (`place_and_route_stage_output.py`): Per-stage OpenROAD output interpretation — engine-failure diagnosis and the multicycle request-error check, the antenna-violation count, and the `stages[]` entry built from each stage's `-metrics` dump (issue #8224); re-exported from `place_and_route`
- **place_and_route_power_audit** (`place_and_route_power_audit.py`): Power-delivery audit of the produced DEF — measured tapcell/endcap/filler counts and PDN `SPECIALNETS` structure behind the response's `power.placed` block and `warnings` (issue #2086)
- **place_and_route_def_continuity** (`place_and_route_def_continuity.py`): Electrical continuity of one special net in a committed stream — its DEF routing found on the stream, a strap run joined through the net's own via cuts to its rails with no connected piece of the DEF grid split (issue #11569)
- **place_and_route_def_evidence** (`place_and_route_def_evidence.py`): T1 item-11 evidence for a committed routed stream (`--from-def`) — the `power` block measured from the routed DEF through the DEF audit (grid, strap layers, placed tap master), and the instance-by-instance correspondence showing the DEF describes the `--gds` committed GDS (issue #11569)
- **erc_strap_supplies** (`erc_strap_supplies.py`): Which special net's strap is on the supply it names (`--erc-spec`) — `klt erc`'s labelled connectivity over the whole committed stream, so a join through cell geometry the DEF does not draw cannot credit a strap to the wrong supply (issue #11569)
- **place_and_route_blockage_audit** (`place_and_route_blockage_audit.py`): The tap and end-cap instances inside a macro `halo`/`keepout` placement blockage — the additive `power.placed.tapcells_in_blockage`/`endcaps_in_blockage` counts, measured off the produced DEF against the rectangle the floorplan Tcl emitted, and the `warnings` entry a nonzero count raises; the blockage does not bind `tapcell` (issue #10925)

### release

The `release` verb packs, checks and publishes a block's tagged release package (issue #12407).

- **release_cmd** (`cli/release_cmd.py`): CLI interface for `pack`, `check` and `publish`, JSON output and text rendering; arguments are registered from `cli/parsers/release.py`
- **release_package** (`release_package.py`): the on-disk contract both sides share — file names, `SHA256SUMS` format, the provenance schema id, deterministic gzip and stream-format detection. Stdlib only
- **release_citations** (`release_citations.py`) resolves a signoff row's citations for `pack`, `check` and the notes, and reconciles PDK identity across DRC reports
- **release_pack** (`release_pack.py`): `run_pack` — the layout in both encodings, the three renders, the provenance document and the write
- **release_reads** (`release_reads.py`) records which files the process opens while packing, so Git tracking covers every grading input and a changed input is caught
- **release_pack_evidence** (`release_pack_evidence.py`) reads the signoff grade, cited evidence files, LVS reference netlist and source commit, and compares input paths and bytes with the Git tree
- **release_notes** (`release_notes.py`): `RELEASE_NOTES.md`, rendered from the package's own documents
- **release_check** (`release_check.py`): `check_package` — files against `SHA256SUMS`, identity, the source stream's digest, the stream formats, the conversion, the release status
- **release_check_documents** (`release_check_documents.py`): the shape of the packaged JSON documents and their agreement on what the package holds
- **release_check_context** (`release_check_context.py`): the packaged reports and netlist those bindings are read from, and the list of findings
- **release_check_evidence** (`release_check_evidence.py`): the bindings between the packaged stream, the netlist and the DRC, LVS, extract and item 2 evidence the packaged signoff report cites
- **release_remote** (`release_remote.py`): the `gh`-backed half — checking a published release (tag, draft, pre-release flag) and publishing a package

### signoff

The `signoff` verb grades digital RTL-flow blocks and coordinates multi-stage verification.

- **signoff_cmd** (`cli/signoff_cmd.py`): CLI interface, job orchestration, JSON output
- **signoff_routed_def_text** (`cli/signoff_routed_def_text.py`): `--format text` rendering of what a routed-DEF refusal of T1 item 11 is about (the DEF, the GDS, the missing tie) (issue #11569)
- **signoff** (`signoff.py`): Core digital RTL-flow grading, multi-stage verification coordination (STA/functional verification per kind)
- **signoff_envelopes** (`signoff_envelopes.py`): Typed evidence-envelope shapes the ingestion boundary validates against — one `TypedDict` per `_classify` kind, the `_EvidenceEnvelope` union they narrow to, and the `_ENVELOPE_SHAPES`/`_SCALAR_CHECKS`/`_UNION_ORIGINS` lookup tables `signoff_classify`'s validator walks them with (issue #2313). Pure declarations, no runtime logic
- **signoff_classify** (`signoff_classify.py`): Envelope classification and typed validation — `_classify` detects an ingested envelope's kind through the ordered `_STRUCTURAL_KINDS` predicate table (one `_is_*_shape` per kind) and `_validate_envelope` checks it against that kind's declared shape; imported by `signoff.py`'s `--manifest` grading and by `signoff_attest_item8` so both recognise the same envelopes (issues #2033, #2198; moved out of `signoff.py` in #8165)
- **signoff_coverage_disclosure** (`signoff_coverage_disclosure.py`): T1 item 3's DRC coverage disclosure — what a cited `klt drc` report states about its deck's coverage, how it is quoted onto a citation and refused under the `require_coverage_disclosure` ratchets (issues #2002, #5789, #10182) — and the dispatch point for the two modules below
- **signoff_coverage_ratchet** (`signoff_coverage_ratchet.py`): the leaf vocabulary of those ratchets — the manifest keys (`require_coverage_disclosure`, `require_full_coverage_disclosure`, `redact_coverage_names`), the coverage fields each compares, the `CoverageRatchet` one read produces and the private salt read from the environment (issues #5789, #10182, #11001)
- **signoff_coverage_redaction** (`signoff_coverage_redaction.py`): the redacted disclosure form for a confidential deck (issue #11001) — the salted per-field digest, the `{count, sha256}` declaration and its grading, the rewrite of every name-carrying citation block into counts and digests, and the text of the redacted lines
- **signoff_drc_waiver** (`signoff_drc_waiver.py`): the `klt drc --waivers` disclosure of a citation (issue #9549) — the waived marker count, per-rule counts and waiver-file pin quoted onto the same citation, and its text line
- **signoff_power_delivery** (`signoff_power_delivery.py`): T1 item 11's ("Power delivery (structural)") grading subsystem — reading and hash-verifying a cited `klt erc` supply spec, the LVS and place-and-route halves of the item's two branches, and rendering the item's report entry (issue #2626)
- **signoff_power_delivery_routed_def** (`signoff_power_delivery_routed_def.py`): item 11's gates on PDN evidence measured from a committed routed DEF (a `klt place-and-route --from-def --gds` citation) — the DEF must have been shown to describe the GDS both cited `erc` and `lvs` parts hashed (`def_gds_mismatch` / `def_gds_unverified`), and a DEF that no longer re-hashes to its recorded content is `stale_evidence` (issue #11569)
- **signoff_power_delivery_routed_def_grid** (`signoff_power_delivery_routed_def_grid.py`): what item 11 reads of a routed-DEF grid — the measured facts' shape, which declared supplies have a grid of their own (no shared conductor between non-aliases), and whether the ERC stackup covers the drawn strap layers (issue #11569)
- **signoff_store_pin** (`signoff_store_pin.py`): Store-pinned evidence companions (issue #5963) — resolving a `yield` citation's samples-document hash offline from a committed artifact-store manifest, plus the report-relative companion-path resolvers shared by the yield/erc lookups (issues #2197, #2608; moved out of `signoff.py` for its size-ratchet ceiling)

### sim

The `sim` verb runs SPICE simulations over generated netlists and produces structured results.

- **sim_cmd** (`cli/sim_cmd.py`): CLI interface, JSON envelope output, request document handling
- **sim** (`sim.py`): Core SPICE simulation engine wrapper, netlist execution, result collection
- **sim_plot** (`sim_plot.py`): Result plotting and waveform display utilities (matplotlib/HTML output)
- **sim_crossings** (`sim_crossings.py`): `measurements[].crossings` (issue #2868) — request validation, the per-measurement rawfile `.control` lines, and the linearly interpolated threshold-crossing extraction run inside each corner
- **sim_injected** (`sim_injected.py`): `monte_carlo.injected` design-owned per-instance mismatch (issue #2911) — request validation, instance resolution against the netlist closure, the seeded per-sample draws, and the deck `.param` lines
- **sim_remote** (`sim_remote.py`): Remote simulation orchestration (AMI/cloud runner invocation and result retrieval)
- **sim_remote_common** (`sim_remote_common.py`): Helpers shared by the remote backend's dispatch paths — request validation, launcher construction, SSH readiness wait, `environment.remote` metadata (issue #8127)

### size

The `size` verb solves a device's width from a gm/Id target and a current budget, with `ngspice` on the real PDK models as the evaluator.

- **size_cmd** (`cli/size_cmd.py`): CLI interface, JSON envelope output, request document handling
- **size** (`size.py`): Request/response envelope and the single-device solver — request parsing, the `sizing_corner` solve (`_solve_sizing_corner` plus its corner-verification and aggregate-status helpers), the `worst_case_margin` minimax search (`_run_worst_case_margin` and helpers), and the design-centering growth pass
- **size_sweep** (`size_sweep.py`): The acyclic ngspice sweep leaf (issue #8283) — device sweep deck generation, the `ngspice -b` runner, the sweep-log parser, operating-point normalization, and the log-space curve math both solvers interpolate with; imports nothing from the solver or reporting modules
- **size_topology** (`size_topology.py`): Coupled `diff_pair_mirror_tail` topology sizing orchestration (issue #768, split in #8659) — topology request parsing, Phase A per-role curve characterization (`_characterize_topology_roles`), and Phase B orchestration (`_run_topology_size`)
- **size_topology_solve** (`size_topology_solve.py`): Coupled `diff_pair_mirror_tail` joint solver and SPICE deck/log helpers (issue #8659) — topology instance/role metadata, single-role curve inversion (`_invert_curve`), the coupled fixed-point iteration (`_run_joint_solve`), the `diff_pair_mirror_tail` deck writer (`_write_topology_deck`), and its log parser (`_parse_topology_log`)
- **size_topology_report** (`size_topology_report.py`): Coupled `diff_pair_mirror_tail` reporting (issue #8659) — measured coupled-bias summary (`_measured_bias`), per-instance operating-point and rationale assembly (`_build_topology_device_results`, `_instance_rationale`), and method/error envelope builders (`_topology_method`, `_topology_error_payload`)

### sta

The `sta` verb runs gate-level static timing analysis over a routed DEF, backed by the native Rust `klt_statime_native` extension.

- **sta_cmd** (`cli/sta_cmd.py`): CLI interface, argument parsing, JSON envelope output
- **post_route_sta** (`post_route_sta.py`): Core post-route STA engine — timing-graph construction, critical-path reporting, the actual module `klt sta` runs

**Naming trap**: `src/klayout_tools/sta.py` also exists but is a *different*, unrelated module — a native-Rust critical-path library that backs `klt synthesize`'s integrated `sta` report (a different verb entirely). `klt sta` itself does not import `sta.py`.

### synthesize

The `synthesize` verb maps RTL to a standard-cell netlist against a resolved liberty via Yosys, headless.

- **synthesize_cmd** (`cli/synthesize_cmd.py`): CLI interface, JSON envelope output, request document handling
- **synthesize** (`synthesize.py`): Core synthesis engine — request/PDK/liberty resolution, `.ys` script generation and Yosys invocation, `stat`/ABC/`sta` report parsing, the `klt equiv` acceptance gate, and the timing-restructuring pass
- **synthesize_arithmetic** (`synthesize_arithmetic.py`): Arithmetic-architecture selection subsystem (`request.arithmetic`, issue #1722) — `$add` width probing, per-architecture adder generation and its `klt equiv` proof, per-candidate trial synthesis, and the winner-selection rule
- **synthesize_genlib** (`synthesize_genlib.py`): The `synthesis.abc_genlib` path (issue #11667) — the gate library generated from a resolved liberty's `area`/`function` attributes for a library ABC's own reader refuses, its placeholder-gate check, and the path's constraint staging and capability warning
- **synthesize_cell_exclusions** (`synthesize_cell_exclusions.py`): The `cell_exclusions` response block (issue #2382) — the `-dont_use` glob list handed to ABC, its engine probe, and the disclosure when the genlib path applies the list by omission instead

### trajectory

The `trajectory` verb turns an append-only JSONL optimization-trajectory log into a Markdown milestone table and a self-contained objective-vs-turn SVG plot (issue #388).

- **trajectory_cmd** (`cli/trajectory_cmd.py`): CLI interface, JSON envelope output, `--plot` SVG file writing
- **trajectory** (`trajectory.py`): JSONL log reading/validation (`read_log`), the `klt eval` envelope → record bridge (`record_from_eval`, `append_record`; issue #437), milestone detection (`detect_milestones`) and the single `build_trajectory` entry point
- **trajectory_render** (`trajectory_render.py`): Pure-stdlib Markdown table and SVG plot renderers (`render_markdown_table`, `render_plot_svg`); a leaf module split out of `trajectory.py` (issue #8561) and re-exported from it under the same names

### yield

`klt yield` turns a Monte Carlo sample set plus spec limits into a yield estimate (confidence interval, Cpk/sigma-to-spec).

- **yield_cmd** (`cli/yield_cmd.py`): CLI interface for yield analysis
- **yield_analysis** (`yield_analysis.py`): Public entry point of the `yield` group — `run_yield` (spec-limit merging, the native request, the report payload) and the input-document readers; delegates the numeric core to the `klt_yield_native` Rust extension. Re-exports every name its siblings below hold, so `klayout_tools.yield_analysis.<name>` resolves as it always did (issue #8724)
- **yield_base** (`yield_base.py`): Leaf vocabulary every `yield_*` sibling needs before any of them can be imported — `YieldError`, `SAMPLE_SET_SCHEMA_VERSION`, `_SIM_INCONCLUSIVE_STATUS` — replacing the lazy-import `_yield_error` shim (issue #8724)
- **yield_readers** (`yield_readers.py`): Measurement readers — a `klt sim` report's or a sample-set document's measurements into the request shape (`_measurements_from_sim_report`, `_measurements_from_sample_set`, and the limits / draw-count / negative-control validators); the one place the draw-screening rules live
- **yield_provenance** (`yield_provenance.py`): Run provenance and per-measurement `spec_row` helpers (issue #2840)
- **yield_sampling_fields** (`yield_sampling_fields.py`): Per-measurement `analytic_cross_check` and `sampling` readers (issues #817, #907)

**Naming trap**: there is no `yield.py` — the verb's core module is `yield_analysis.py`.

`klt yield-samples` (issue #2563) is a separate verb whose CLI module is `cli/yield_samples_cmd.py`, but whose core (`derive_sample_set`) lives in `yield_samples.py` beside `klt yield`'s own modules, split out of `yield_analysis.py` in issue #8724: it reuses `klt yield`'s own sim-report reader (`yield_readers._measurements_from_sim_report`) so the draw-screening rules exist in exactly one place.

`klt yield-csv` (issue #2931) follows the same split: CLI in `cli/yield_csv_cmd.py`, core (`derive_sample_set_from_csv`) in `yield_csv_control.py` (moved there from `yield_analysis.py` in issue #8724, beside `derive_csv_samples`, which pairs a nominal CSV with a negative-control one), with `yield_csv_reader.py` as its leading-metadata CSV row reader.

**Not part of this split**: `klt yield-campaign` and `klt yield-sensitivity` are separate, independently-registered CLI verbs (their own `set_defaults` entries in `cli/parser.py`), not additional files of `klt yield` itself, despite the shared `yield*` module-name prefix:

- `yield-campaign` = `cli/yield_campaign_cmd.py` + `yield_campaign.py` (multi-run campaign orchestration; also borrows `yield_cmd.py`'s text-report printer for its own text output)
- `yield-sensitivity` = `cli/yield_sensitivity_cmd.py` + `yield_sensitivity.py` (parameter sensitivity ranking for a completed campaign)
- `yield-threshold` = `cli/yield_threshold_cmd.py` + `probit.py` (probit threshold fit for binary-outcome decision circuits; pure Python, no native extension, issue #2976)

Both fit the single-implementation-module pattern (see "Single-File Verbs" below) once their own cmd/core pair is counted separately from `yield`'s.

## Single-File Verbs

The following verbs have all their implementation in a single module (`src/klayout_tools/<verb>.py`) with a corresponding CLI module (`src/klayout_tools/cli/<verb>_cmd.py`):

arith_gen, cells, clip, components, cut, design_centering, draw, drc, economy, env_provenance, equiv, erc, eval, interface_check, kb, layers, layout_metrics, lef_abstract, mom, pex, polygons, power, power_intent, precheck, render, report, reset_coverage, rescale, ring_check, seam_check, socket_check, stats, tap_distance, techmap, version, wave, yield_campaign, yield_sensitivity

These verbs follow the simpler pattern: a single implementation module (e.g., `extract.py`) paired with a CLI command module (e.g., `cli/extract_cmd.py`). Some register their arguments from `cli/parsers/<verb>.py` instead of `cli/parser.py` (`components`, `cut`, `rescale`).

**Naming trap**: `klt inspect` follows the same pair, but its core module is `stream_inspect.py`, not `inspect.py` — a top-level `inspect.py` in the package would be able to shadow the standard library's `inspect` module. Its CLI pair is `cli/inspect_cmd.py`, registered from `cli/parsers/inspect.py`.

`klt polygons` (issue #11108) follows the pair with its argument parser in `cli/parsers/polygons.py`. Its merge rule is not its own: `_merged_region.merged_region()` is the one flattened-and-merged region both `klt stats` (for `merged_area_um2`) and `klt polygons` (for the vertex lists) read, so the number and the polygons behind it cannot drift apart.

**Naming trap**: `version` is an exception to the `<verb>.py` naming pattern above — there is no `src/klayout_tools/version.py`. `klt version`'s core module is `build_identity.py` (`cli/version_cmd.py` imports `version_report` from `..build_identity`).

## Finding Functionality

To locate a specific piece of functionality in a multi-file verb:

1. **Identify the verb** from the `klt` command (e.g., `klt extract --spef` → `extract` verb)
2. **Find the relevant module** in the map above (e.g., SPEF export → `extract_spef`)
3. **Read the module docstring** for the subsystem's public API and entry points

For example, to find the SPEF node-name grammar used by `klt extract --spef`:
- Verb: `extract`
- Module: `extract_spef` (owns "SPEF export subsystem")
- Look in `src/klayout_tools/extract_spef.py` for `_spef_name()` and related functions

# Work Log Archive — 2026-10

Sections moved byte-for-byte from [WORK_LOG.md](../WORK_LOG.md) by `loom-daemon work-docs archive`.

### 2026-10-06

- **PR #2788**: feat(erc): report label-layer text counts in provenance.label_layers
- **Issue #2415** (closed): klt erc: the empty-label_layer condition is stderr-only, so a signoff consumer still cannot detect a report resting on an empty label layer
- **PR #2785**: feat(extract): warn when a MOS flavour marker layer has no shapes (#2417)
- **PR #2784**: feat(erc): disclose how much drawn tap geometry a well_boxes assertion covers
- **PR #2779**: fix(place-and-route): use IHP sg13g2.map in DEF->GDS merge; routed sg13g2 GDS now klt-drc clean (#2444)
- **PR #2778**: fix(gen): snap sky130 cut centres onto the manufacturing grid
- **PR #2777**: docs(extract): design terminal-aware resistance graph for parallel fragments (#2391)
- **PR #2776**: feat(drc): backfill threshold_max_dbu on sg13g2 cont/via1-4 + sky130 via (#2388)
- **PR #2775**: docs(design): executable spike for GF180MCU DF.12-DF.14 (#2371)
- **PR #2774**: fix(place-and-route): apply set_dont_use from shared synthesis table (#2378)
- **PR #2763**: feat(synthesize): add netlist_sha256 to response (#2452)
- **Issue #2648** (closed): bug: klt gen places sky130 gate-contact licon1 cuts off the 0.005um manufacturing grid
- **Issue #2452** (closed): synthesize response has no engine build identity (and no netlist digest): two installs at the same engine_version can map differently, undetectably
- **Issue #2444** (closed): klt drc --deck sg13g2: a routed sg13g2_stdcell layout reports ~2.5k violations that OpenROAD's own route DRC does not (measured, with and without request.power)
- **Issue #2427** (closed): klt erc: a ties[].well_boxes assertion is never re-checked against the device-bearing area it claims to cover
- **Issue #2417** (closed): Friction: klt extract --pdk is silent when a deck declares voltage-marker MOS flavours but the layout has zero marker polygons — wrong-flavour binding surfaces only as a far-downstream simulator fatal
- **Issue #2391** (closed): extract: design terminal-aware resistance graphs for parallel fragments and strapped layers
- **Issue #2378** (closed): place-and-route: resizer/CTS can insert cells synthesis already excludes (no DONT_USE), aborting detailed_route with DRT-0085
- **Issue #2371** (closed): gf180mcu: validate DF.12–DF.14 geometry and record an implementation-ready design

### 2026-10-05

- **PR #2756**: design-agent: characterize a reusable switched sky130 charge pump for the device PLL
- **PR #2755**: feat(erc,power,mom): reject unrecognised spec-file keys (#2243)
- **PR #2754**: fix(lvs): explain omitted reference.form on --rerun reference parse failure
- **PR #2752**: docs(erc): profile klt erc on routed dense sky130 layouts (#2229)
- **PR #2750**: docs(erc): design spike for well/substrate-tap net continuity
- **PR #2691**: feat(signoff): publish opt-in evidence kind -> T1 item mapping
- **Issue #2757** (closed): Champion: Merge-Risk Hold Digest
- **Issue #2743** (closed): design-agent: characterize a reusable switched sky130 charge pump for the device PLL
- **Issue #2698** (closed): gen-compose router: via drops at the fixed 0.22um contact constant violate PDKs whose via rules are min-AND-max
- **Issue #2655** (closed): Friction: klt signoff's opt-in evidence-kind -> T1-item mapping is only in signoff.py's private constants, so --help and the checklist module agree on a wrong negative answer
- **Issue #2250** (closed): klt lvs --check --rerun: explain omitted reference.form when reference parsing fails
- **Issue #2243** (closed): Friction: klt erc/power spec validators silently drop unrecognized keys, so a spec written for a newer klt runs green with weaker semantics on an older one
- **Issue #2229** (closed): klt erc: profile a real dense layout to settle whether extraction or the per-gate accumulation dominates
- **Issue #2192** (closed): ERC: design spike for well/substrate-tap net continuity

### 2026-10-04

- **PR #2742**: design-agent: add unscored sky130 device-level relaxation VCO (device-vco)
- **PR #2683**: fix(tests): make sky130 op-sanity integration test resilient to host contention
- **Issue #2735** (closed): design-agent: add an unscored sky130 device-level relaxation VCO alongside the behavioral reference
- **Issue #2677** (closed): tests: sky130 op-sanity integration test's hard 60s ngspice budget makes check:ci nondeterministic on contended workers
- **Issue #2667** (closed): klt sim: models.lib is a single file, so a PDK that splits corners across per-device-family .lib files cannot be expressed

### 2026-10-03

- **PR #2737**: feat(mom): oriented segment paths for mixed-axis conductors
- **PR #2731**: klt sim --backend batch: batch_no_capacity error.code + opt-in batch.capacity_wait_s
- **PR #2717**: refactor(characterize): remove dead single-cell wrappers
- **PR #2715**: feat(lvs): per-library power-pin universe for macro-backed designs
- **PR #2714**: feat(release): publish klt-yield-native wheels and add the [yield] extra
- **PR #2696**: fix(extract): probe a LEF-resolved abstract pin on its own PORT layer first
- **PR #2694**: feat(lvs): accept vector-macro port connections (concat / range slice / wide constant) in gate-level-verilog
- **PR #2687**: feat(extract): `--label-layer`, a per-request override of a deck's net/pin label purpose
- **Issue #2728** (closed): Define oriented segment paths for mixed-axis MoM conductors
- **Issue #2721** (closed): klt sim --backend batch: a Spot capacity refusal is terminal, with no wait-for-capacity option and no machine-readable error code
- **Issue #2707** (closed): lvs gate-level-verilog: derive the power-pin universe per library, so a macro-backed design still gets a power-connectivity check
- **Issue #2665** (closed): Remove dead single-cell wrappers in characterize.py: _resolve_cell, roundtrip_check, _probe_netlist
- **Issue #2658** (closed): extract --abstract-cells: LEF-resolved hard-macro pins can collapse almost every declared pin onto one parent net
- **Issue #2657** (closed): lvs gate-level-verilog converter rejects the concatenation / range-slice / wide-constant port connections write_verilog emits for vector-ported black-box macros
- **Issue #2656** (closed): sg13cmos5l extraction deck reads net-name labels from the .pin purpose only; a layout whose names are on .text extracts with zero promoted top-level pins
- **Issue #2531** (closed): Friction: klt_yield_native still has no prebuilt wheel after two closed friction reports asking for one

### 2026-10-02

- **PR #2713**: feat(sim): multi-wave batching for single-host remote path (#2084)
- **PR #2712**: fix(functional-verification): normalize OpenSTA SDF header triples so corner typ works
- **PR #2710**: feat(netlist): --block for an includable .subckt export
- **PR #2709**: feat(extract): escalate a majority-share many-pins-one-net abstract collapse
- **PR #2708**: feat(lvs): resolve gate-level pin orders from more than one library
- **PR #2705**: feat(lvs): anchor top-level pin names so a permuted macro bus is caught
- **PR #2685**: feat(netlist): --pdk/--pdk-root with xschemrc PDK-root consistency check
- **PR #2684**: feat(sg13cmos5l): poly-resistor end-term/width-offset correction
- **PR #2678**: feat(netlist): add `klt netlist`, a headless xschem -> SPICE wrapper
- **PR #2661**: fix(extract): sg13g2 rsil/rppd/rhigh resistors gain end-term and width-correction
- **PR #2651**: feat(deck): transcribe sg13g2's 6.11 MIM group (MIM.c/MIM.d)
- **Issue #2700** (closed): extract's netlist_path stays a plain string: record the decision #2659 deferred, or retype it with a root the envelope can carry
- **Issue #2695** (closed): extract --abstract-cells: escalate the many-pins-one-net condition above a tied-pin ratio
- **Issue #2693** (closed): lvs gate-level-verilog: resolve pin orders from more than one library (std cells + per-macro .spice/.cdl files)
- **Issue #2692** (closed): lvs: a topologically-symmetric bit swap on a black-box macro bus compares clean (top-level pin names not anchored)
- **Issue #2680** (closed): klt netlist: track #55's two deferred sharp edges (block .subckt emission, PDK-root unification)
- **Issue #2666** (closed): klt sim: no request field for an engine preload command (OSDI/Verilog-A compact models)
- **Issue #2660** (closed): sg13cmos5l's rsil/rppd/rhigh poly resistors need the same end-term/width-offset correction as sg13g2 (#2652)
- **Issue #2652** (closed): Friction: the curated sg13g2 poly-resistor classes (rsil/rppd/rhigh) omit the PDK model's per-instance end term and its width correction — the sky130 gap #518 fixed, unapplied here
- **Issue #2581** (closed): klt drc --deck sg13g2: transcribe the PDK's MIM rule group (MIM.a-MIM.f), the only rules governing cap_array's MiM plate pair
- **Issue #2556** (closed): merge-pr.sh hardcodes squash merge; repo now has allow_squash_merge=false, blocking all merges
- **Issue #2553** (closed): merge-pr.sh's #8248/#8919 freshness guard blocks all 6 open loom:pr PRs: fleet token lacks branch-protection read + every PR predates the post-#2548 base tip
- **Issue #2476** (closed): Fleet host openroad wrapper lacks the $TMPDIR mount (and still runs :latest), failing test_integration_real_openroad_*
- **Issue #2284** (closed): Extract duplicated LayoutToNetlist connectivity setup shared by klt erc and klt power
- **Issue #2092** (closed): Operator decision: residual public exposure of a pre-fix value in PR #2087's branch history
- **Issue #2084** (closed): Fleet validation (#378) blocked: loom-fleet-ops missing servicequotas:GetServiceQuota + N>=24/hosts:1 sizing conflict
- **Issue #1880** (closed): functional-verification: options.sdf default corner "typ" rejects OpenSTA's own write_sdf header (VOLTAGE/TEMPERATURE min::max)
- **Issue #55** (closed): Friction: no schematic-to-netlist export helper, so every block repo hand-rolls one (with a staleness check)

### 2026-10-01

- **PR #2676**: fix(ci): bring sibling workflows' apt budget up to the post-#2662 numbers
- **PR #2671**: fix(lvs): attribute only narrowed-away primaries to compare_parameters
- **PR #2670**: fix(ci): size the Yosys apt retry budget to fit a second full attempt
- **PR #2669**: feat(lvs): resolve mask-option reference netlists via hints.short_nets
- **PR #2664**: fix(ruff): close lint/complexity exclude-scope gap for vendored trees
- **PR #2650**: fix(tests): write the equal-content DRC/extract provenance inputs without GDS2 timestamps
- **PR #2649**: feat(drc): add ongrid/angle check kinds and transcribe sky130's OFFGRID rule group
- **PR #2646**: fix(gen,deck): clamp sky130 licon1/mcon cuts to their fixed 0.17um foundry size
- **PR #2644**: ci: record #2567's resolution of the Actions-cache size discrepancy
- **PR #2643**: fix: stop gen-compose clearance advisory firing on array pitch and abutments
- **PR #2641**: fix(gf180mcu): scope pplus.enclosing.comp.1 to its real NWELL/DNWELL context
- **PR #2640**: feat(sta): distinguish an unreachable container runtime from an OpenROAD analysis failure
- **Issue #2672** (closed): CI: equiv-canary.yml and place-and-route-smoke.yml still carry the pre-#2662 Yosys apt budget (270s/5min)
- **Issue #2663** (closed): main branch CI is broken: repo-skills v0.19.5 bump introduced ruff E501 + complexity-ratchet violations, blocking every open PR
- **Issue #2662** (closed): CI: ci-apt-install.sh Yosys-deps step exhausts its 270s budget after only 2 of 4 attempts — flakes a random Tests matrix leg per run
- **Issue #2654** (closed): Friction: options.compare_parameters can only narrow, so enabling a secondary parameter (a resistor's L/W) forces two spurious device.parameter_excluded disclosures
- **Issue #2653** (closed): Friction: klt lvs has no notion of a mask-option reference netlist — a block whose schematic carries behavioural option links must be hand-resolved to one option before it can be compared
- **Issue #2647** (closed): flaky: test_provenance_input_hash_tracks_layout_bytes compares GDS bytes including the 1-second write timestamp
- **Issue #2642** (closed): klt drc's curated sky130 deck has no manufacturing-grid/angle (OFFGRID) rule category present in the PDK's own shipped signoff deck
- **Issue #2639** (closed): gen-compose: placement is translation-only -- no way to instance a block mirrored or rotated (blocks matched-pair / common-centroid composition)
- **Issue #2638** (closed): gen-compose: explicit-placement spacing warning cannot express an intra-array pitch hint or an intentional abutment
- **Issue #2634** (closed): klt drc flags pplus.enclosing.comp.1 on gf180 ppolyf resistor cells where the PDK's own deck reports 0
- **Issue #2632** (closed): klt sta: an unreachable container runtime is indistinguishable from an OpenROAD analysis failure
- **Issue #2594** (closed): sky130 licon1/mcon may be fixed-size cuts too: generators draw them at 0.22 um
- **Issue #2567** (closed): ci: Actions cache API sizes disagree with what runs download — cannot tell if there is a real capacity problem


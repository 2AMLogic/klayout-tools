# Work Log Archive — 2026-10

Sections moved byte-for-byte from [WORK_LOG.md](../WORK_LOG.md) by `loom-daemon work-docs archive`.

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


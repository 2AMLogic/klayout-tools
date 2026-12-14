# Work Log Archive — 2026-10

Sections moved byte-for-byte from [WORK_LOG.md](../WORK_LOG.md) by `loom-daemon work-docs archive`.

### 2026-10-14

- **PR #3277**: Add mypy baseline ratchet, CI step, and py.typed
- **PR #3274**: fix(functional-verification): drop IOPATHs onto ifnone edge-only cell arcs (#2885)
- **PR #3267**: fix(sim): family_mismatch scans the .include closure (#2928)
- **Issue #3221** (closed): ci: add a baseline-ratcheted static type check and ship py.typed for the JSON-contract modules
- **Issue #2928** (closed): klt sim monte_carlo: family_mismatch report scans only the top-level netlist file, not its .include closure
- **Issue #2885** (closed): functional-verification options.sdf: write_sdf IOPATH entries cannot match edge-qualified (ifnone posedge/negedge) cell-model arcs on XOR/XNOR/MUX cells -- every such netlist fails annotation
- **PR #3268**: fix(sim): expand $VAR/~ in .include targets on the executing host
- **Issue #2926** (closed): klt sim: $VAR .include targets are documented as executing-host-resolved but are never expanded, and fail as 'measurement produced no value'
- **PR #3272**: gen-compose: snap routed port attach points onto the manufacturing grid
- **Issue #2932** (closed): gen-compose: via-drop stacks and backbones are centred on off-grid port positions, producing *.ongrid.1 violations
- **PR #3264**: fix(loom): replace retired label names in pinned Loom files (2am#4345)
- **PR #3261**: feat(sim): surface missing_include and engine-log tail for batch jobs
- **PR #2795**: drc: model sg13g2 Cnt.c activ_mask join and square-contact selection
- **Issue #2882** (closed): Friction: klt sim batch jobs fail with 'Could not find include file <host PDK path>/libs.tech/ngspice/design.ngspice' on the fleet (client 0.6.0 past the version gate)
- **Issue #2688** (closed): drc: curated sg13g2 Cnt.c drops the activ_mask join, so every HBT contact false-positives
- **PR #3255**: feat(erc): grade nets/ties on passive-only cells with zero gates
- **PR #3254**: fix(sim): absolutise artifacts_dir for relative -o (#2892)
- **PR #3253**: ci: enable high-signal ruff security (S) rules (#3222)
- **PR #3245**: klt sim batch: publish runner klt identity in the AMI manifest and refuse known mismatches before launch
- **Issue #3222** (closed): ci: enable the clean high-signal ruff security (S) rules and review the 4 remaining findings
- **Issue #2907** (closed): klt lvs --check --rerun cannot replay a report whose request used reference.form: subckt-call
- **Issue #2896** (closed): Friction: klt erc exits 1 on a passive-only cell (no transistor gate), so its supply nets and ties cannot be checked
- **Issue #2892** (closed): klt sim: relative -o/--outdir makes ngspice never start (cwd=corner dir), reported only as per-measurement 'no value' errors
- **Issue #2851** (closed): klt sim batch: publish runner klt identity and reject incompatible clients before instance launch
- **PR #3196**: fix(extract): deterministic FinFET source/drain assignment (#3154)
- **PR #3152**: feat(sim): dispatch pre-composed ngspice decks to remote/batch backends (#2804)
- **Issue #3154** (closed): tests/test_asap7_finfet.py::test_fin_count_and_gate_length_recovered_exactly fails on main (S/D net labels swapped)
- **Issue #3081** (closed): klt sim monte_carlo: per-sample seeds depend on the point's position in the request, so splitting a grid into several requests draws different samples
- **Issue #2967** (closed): klt sim monte_carlo: per-sample seeds key on positional corner index, so paired (common-random-number) draws across conditions are implicit and fragile
- **Issue #2929** (closed): klt sim monte_carlo: no option to share the mismatch-seed schedule across corner points (paired draws)
- **Issue #2804** (closed): klt sim: dispatch already-composed decks to the remote/batch backends (re-filing of #2464)
- **PR #3233**: docs(signoff): uv-first pinned regeneration recipe for consumer repos
- **Issue #2874** (closed): regenerate.sh template builds a venv with python3 -m venv/pip; fails where ensurepip is unavailable

### 2026-10-13

- **PR #3244**: chore(deps): bump mcp from 1.30.0 to 2.2.0
- **PR #3243**: Remove Renovate config: Dependabot takes over
- **PR #3242**: test: session dirty-tree tripwire in conftest (#3204)
- **PR #3241**: fix(functional-verification): accept null (valueless) options.defines under cocotb 2.x
- **PR #3240**: feat(gen-compose): promote connectivity-wired port via pins[] when nets agree
- **PR #3239**: Dependabot: render dependabot.yml from the org policy
- **PR #3235**: docs(sim): record ASAP7 BSIM-CMG ngspice real-run evidence (#2814)
- **PR #3234**: sta: emit def/verilog/spef paths as {path, scope} envelopes (schema 2)
- **Issue #3204** (closed): tests: fail the pytest session when the run leaves new untracked files in the repo tree
- **Issue #2884** (closed): klt functional-verification: valueless macro define (options.defines value null) fails with "Can't serialize this type as an SV literal"
- **Issue #2881** (closed): gen-compose: a port wired by connectivity[] cannot also be promoted via pins[], so an internal net can't be exposed as a cell port without a stub
- **Issue #2879** (closed): sta: response echoes def_path/spef_path as absolute host paths, so signoff cannot verify an sta citation's input from another checkout
- **Issue #2814** (closed): ASAP7 FinFET: ngspice BSIM-CMG simulation of extracted netlists (OSDI prerequisite)
- **Issue #2761** (closed): ASAP7 LVS / FinFET device extraction (nfin)
- **PR #3236**: feat(signoff): add --repo-root and document the .git-ancestor rule for scope:"repo" inputs
- **PR #3231**: feat(pex): carry per-side sim diagnostics and remote env into testbenches[] (#2872)
- **PR #3229**: fix(pex): stop recommending folding shared includes into the DUT
- **PR #3226**: fix(pex): quote-aware tokenizing in model_mismatch (#2866)
- **PR #3225**: feat(pex): content-address schematic-side inputs; verify in signoff item 7 (#2875)
- **PR #3224**: feat(extract): rename promoted pin nets to their declared names (#2854)
- **PR #3219**: feat(yield): target_sigma qualification gate + min_converged_samples (#2873)
- **PR #3218**: feat(extract): optional four-terminal bipolar substrate terminal
- **PR #3216**: feat(sim): measurements[].crossings — threshold-crossing time series from one declaration (#2868)
- **PR #3215**: feat(sim): --batch-set to submit a set of batch requests with bounded concurrency
- **PR #3214**: feat(extract): add --no-netlist census-only flag
- **PR #3213**: feat(sim): per-corner engine_exit_code / engine_killed_by_signal
- **PR #3210**: fix(sim): reject a corners.supply_v key that names a .param (#2867)
- **PR #3203**: fix(native): locate klt-techmap/klt-wave wherever cargo built them
- **PR #3202**: fix(sim batch): compare release segments in the runner version gate
- **PR #3201**: klt netlist --backend batch + KLT_NETLIST_BACKEND; path-independent --check (#3182, #3010)
- **PR #3197**: chore(loom): disable buildGate for now (pre-PR preflight off)
- **PR #3195**: test(sim-batch): deliver hostile runner version as data, run in tmp_path (#3153)
- **PR #3176**: feat(sim): ngspice BSIM-CMG OSDI toolchain + card adaptation for extracted ASAP7 netlists (#2814)
- **PR #3175**: feat(sim): worker-observed environment capture for batch jobs
- **PR #3157**: feat(lvs): ASAP7 FinFET LVS with exact NFIN and disclosed bulk policy (#2813)
- **PR #3148**: chore(deps): pin dependencies
- **PR #3144**: fix(deps): update rust crate sha2 to 0.11
- **PR #2801**: feat(drc): opt-in required containment for cuts; sg13cmos5l via-stack coverage
- **PR #2627**: fix(loom): trust the repo admin's review markers (forge.trustedCommenters)
- **Issue #3217** (closed): Auditor Capability Request: Python and uv runtime for klayout-tools validation
- **Issue #3192** (closed): Build/runtime failure on main: test_exact_pin_selects_only_the_tagged_release fails in CI (git_commit mismatch)
- **Issue #3191** (closed): Build/runtime failure on main: distribution artifact reports wrong release commit
- **Issue #3189** (closed): techmap/wave: native binary lookup hardcodes native/<crate>/target, so CARGO_TARGET_DIR or cargo target-dir hosts fail the gate
- **Issue #3184** (closed): Batch runner version gate: compare release segments so git-installed clients (0.7.0+g<sha>) match a 0.7.0 runner
- **Issue #3182** (closed): klt netlist: batch backend (--backend batch / KLT_NETLIST_BACKEND) so fleet hosts send xschem netlisting to the Spot fleet
- **Issue #3173** (closed): Flaky: test_run_sim_waits_out_a_capacity_refusal fails on Python 3.14 (sleeps[0] == 0.001)
- **Issue #3153** (closed): test_sim_batch: hostile-version fixture writes stray empty file `x` into the repo root
- **Issue #3113** (closed): klt sim batch: fleet runner/client version mismatch surfaces only as generic batch_job_failed
- **Issue #3040** (closed): test_asap7_finfet: test_fin_count_and_gate_length_recovered_exactly fails on macOS (S/D net assignment swapped)
- **Issue #3015** (closed): klt sim --backend batch: runner/client version skew marks every corner 'error' with only a generic batch_job_failed diagnostic
- **Issue #3010** (closed): klt netlist --check: reports drifted from any checkout path other than the generating one (xschem '** sch_path:' absolute path)
- **Issue #2878** (closed): klt signoff: repo-scoped input paths only resolve inside a git checkout (undocumented; no way to set the root)
- **Issue #2876** (closed): klt pex: each side's klt sim environment (backend, remote/batch job id, engine version) is dropped from the response
- **Issue #2875** (closed): klt pex: the response fingerprints the layout but not the schematic side of the comparison (request, testbench body, schematic DUT)
- **Issue #2873** (closed): klt yield: support a sigma-based qualification target (mean ± k·σ inside limits) and a converged-N requirement
- **Issue #2872** (closed): klt pex: report drops klt sim's per-corner diagnostics (e.g. batch_job_failed)
- **Issue #2871** (closed): klt pex: multi-.include error tells callers to fold a PDK switch-parameter file into the DUT, which drops it from the extracted-side
- **Issue #2869** (closed): klt sim batch: concurrent multi-request submissions are mostly refused with batch_no_capacity; no client-side queue/backoff
- **Issue #2868** (closed): klt sim: no way to get a signal's threshold-crossing time series (edge list) in a transient result, especially on the batch backend
- **Issue #2867** (closed): klt sim: cannot sweep time-varying source parameters (SIN amplitude/frequency); alter of a .param is a silent no-op
- **Issue #2866** (closed): Friction: klt pex model_mismatch mis-reads the model name when a device parameter is a quoted expression containing spaces
- **Issue #2862** (closed): BipolarDevice: no fourth (substrate) terminal distinct from the collector (bipolar gap 3 of 4 from #1232)
- **Issue #2854** (closed): Friction: extract names a promoted pin net by joining all its labels, so a declared pin set cannot yield canonical pin names
- **Issue #2850** (closed): extract: default netlist output is written next to the input stream, so a read-only census run drops <block>.spice into the source tree
- **Issue #2848** (closed): klt sim: per-corner report omits the engine's exit code and killing signal (cannot distinguish exit / timeout / external kill)
- **Issue #2834** (closed): Batch simulation reports should record the executing tool version and PDK revision
- **Issue #2813** (closed): ASAP7 FinFET LVS: nfin-preserving reference compare and std-cell corpus via klt lvs
- **Issue #2726** (closed): klt drc: a via with zero lower-metal overlap passes clean -- no required-coverage check for single-population cut layers (sg13cmos5l)
- **Issue #2620** (closed): Stale-verdict reconciliation cleared a fresh approval whose head SHA had not moved (PR #2571)

### 2026-10-12

- **PR #3172**: feat(spec): accept inert _comment annotation in erc/power/mom specs
- **PR #3171**: feat(sim-batch): pre-submit whole-job ceiling check for one-job batch requests
- **PR #3170**: feat(signoff): grade T1 item 11 edge power ports + LEF abstract (provisional)
- **PR #3169**: feat(lvs): opt-in strict top-level pin count check (#2845)
- **PR #3166**: feat(scripts): bootstrap-auditor-python.sh for Python-less Linux audit hosts
- **PR #3165**: Output-directory lock for pex/sim/place-and-route (#2770)
- **PR #3164**: fix(build): give post-tag builds a distinct distribution version
- **PR #3163**: klt sim: document expr/.meas limits and attribute .meas errors (#2826)
- **PR #3162**: feat(asap7-drc): BEOL M1-M9 / V0-V9 rules for the ASAP7 deck (#2810)
- **PR #3146**: feat(sta): report per-corner constraint completeness and unclocked registers
- **PR #3145**: ci: enforce verb-module import boundaries statically
- **PR #3142**: docs: P&R iteration-cost design spike and checkpoint-reuse spec (#2783)
- **PR #3141**: docs: verify corner-aware slew/cap repair behavior (design spike)
- **PR #3140**: feat(place-and-route): declare metal density coverage as unsupported (#2781)
- **PR #3136**: feat(lef-abstract): structural self-check of emitted LEF (#2769)
- **PR #3135**: docs(sim): clarify monte_carlo.seed reproducibility is per engine build (#2490)
- **PR #3130**: feat(extract): --resistance-path shortest series path resistance query
- **PR #3129**: feat(drc): list deck rules and run a selected rule subset (#2768)
- **PR #3128**: feat(sta): opt-in propagated_clock for DEF mode + clock_mode response field
- **PR #3127**: pex: per-net parasitic RC network integrity report
- **PR #3126**: Document and regression-test the --repeat 0 attribution-only ERC profile recipe
- **PR #3121**: perf(erc): bound active_layer gate-area intersection to per-net window (#2751)
- **PR #3119**: feat(pdk): repoint SG13CMOS5L fetch to IHP-Open-PDK dev (#2720)
- **PR #3118**: synthesize: report memory-mapping evidence (#2745)
- **PR #2749**: chore(deps): lock file maintenance
- **Issue #3150** (closed): Auditor Capability Request: Python and uv on klayout-tools audit host
- **Issue #3131** (closed): Guard decision review: keep redirected stash creation flagged
- **Issue #3120** (closed): Auditor Capability Request: provide a runnable Python environment for CLI smoke validation
- **Issue #3105** (closed): signoff: no verb produces the artifact-anchored generic envelopes for T1 items 1, 9, 10
- **Issue #2845** (closed): klt lvs reports status=match when the layout netlist has a top-level pin with no reference counterpart
- **Issue #2839** (closed): T1 item 11: require edge-accessible power ports and LEF abstracts in klt signoff
- **Issue #2837** (closed): klt pex --measure-command is unreleased, and extraction model differs between release 0.6.0 and main under the same version string
- **Issue #2833** (closed): klt sim --backend batch: a 3600 s whole-job timeout discards every corner's results, and no per-job runtime estimate or auto-split
- **Issue #2829** (closed): Auditor Capability Request: portable Python runtime on Linux audit host
- **Issue #2826** (closed): klt sim: expr cannot reference .meas results; .meas WHEN expression failure surfaces only as 'produced no value'
- **Issue #2823** (closed): Dev builds report version '<tag>+g<sha>', which satisfies '==<tag>' pins and silently replaces the tagged release
- **Issue #2822** (closed): Spec-file verbs (klt erc etc.): strict unknown-key rejection breaks inline annotation keys like _comment
- **Issue #2810** (closed): ASAP7 DRC deck phase 2: BEOL M1-M9 / V1-V9 and remaining V0 rules
- **Issue #2783** (closed): Design spike: measure P&R iteration cost and specify safe checkpoint reuse
- **Issue #2782** (closed): Design spike: verify corner-aware slew and capacitance repair behavior
- **Issue #2781** (closed): place-and-route: declare metal-fill and density-check coverage
- **Issue #2780** (closed): sta: report per-corner constraint completeness and unclocked registers
- **Issue #2770** (closed): Output-directory lock so concurrent agent runs can't interleave
- **Issue #2769** (closed): lef-abstract: structural self-check of emitted LEF
- **Issue #2768** (closed): drc: list deck rules and run a selected rule subset
- **Issue #2767** (closed): ci: enforce verb-module import boundaries statically
- **Issue #2765** (closed): pex: point-to-point resistance query over a net's RC network
- **Issue #2764** (closed): pex: per-net parasitic RC network integrity report (opens, islands, short candidates, bad R, C delta)
- **Issue #2753** (closed): Allow sampled ERC walk attribution without a full profiling run
- **Issue #2751** (closed): klt erc: active_layer gate-area intersection is O(nets x active polygons) and dominates runtime on dense layouts
- **Issue #2745** (closed): synthesize: report memory-mapping evidence
- **Issue #2739** (closed): klt sta times a routed post-CTS DEF with an ideal clock, so boundary hold checks miss the clock-tree insertion delay
- **Issue #2736** (closed): design-agent: add an unscored sky130 analog charge-pump PLL alongside the behavioral reference
- **Issue #2720** (closed): Repoint SG13CMOS5L PDK fetch to IHP-Open-PDK (the ihp-sg13cmos5l repo is archived)
- **Issue #2490** (closed): sim: document that monte_carlo.seed is reproducible per engine build, not across them
- **Issue #1779** (closed): Epic: ship unscored sky130 VCO/PLL variants alongside behavioral benchmark references

### 2026-10-11

- **PR #3116**: docs(synthesize): observability negative-control design spike (#2746)
- **PR #3114**: feat(design-agent): unscored sky130 device-level charge-pump PLL (#2744)
- **PR #3098**: feat(yield): klt yield-samples -- derive negative-control sample set from two sim reports
- **PR #3096**: feat(extract): opt-in hierarchical .SUBCKT extraction (--hierarchical-cells)
- **Issue #3112** (closed): Auditor Capability Request: provision runnable Python and uv on audit host
- **Issue #3104** (closed): klt functional-verification fails from a pinned tool install unless cocotb is already installed
- **Issue #3080** (closed): test_asap7_finfet fin_count_and_gate_length_recovered_exactly fails on main (blocks pre-PR gate)
- **Issue #3058** (closed): Auditor Capability Request: Python runtime for klt CLI smoke validation
- **Issue #3047** (closed): Guard decision review: keep main-checkout stash operations flagged
- **Issue #2888** (closed): Same version specifier can resolve to builds with different klt --version / build identity
- **Issue #2746** (closed): Design spike: define a reproducible synthesis observability negative control
- **Issue #2744** (closed): design-agent: assemble and validate the unscored sky130 device charge-pump PLL
- **Issue #2722** (closed): Friction: klt extract has no hierarchical (per-cell subcircuit) output, so per-circuit LVS options cannot scope a composed layout
- **Issue #2563** (closed): Friction: klt yield grades a negative_control, but klt sim cannot express one

### 2026-10-10

- **PR #3075**: refactor(extract): split passive-device geometry and MoM extraction into extract_passive_regions.py
- **PR #3068**: renovate: move onto the 2AMLogic org preset
- **PR #3066**: lvs: paired-instance pin anchoring design spike (disposition c)
- **PR #3048**: feat(sta): per-port min/max I/O delays and worst setup/hold path identity
- **PR #3007**: docs(loom): document champion-epic pin drift and upstream handoff
- **Issue #3046** (closed): Auditor Capability Request: Python runtime for klt CLI smoke validation
- **Issue #2955** (closed): Auditor Capability Request: usable Python runtime for klayout-tools CLI smoke tests
- **Issue #2740** (closed): Friction: klt sta I/O delays are one scalar for all ports (no per-port, no min/max) and no worst-path identity
- **Issue #2704** (closed): Design spike: establish sound paired-instance pin anchoring for black-box LVS
- **Issue #2501** (closed): Document champion-epic pin drift and prepare the upstream resync handoff
- **Issue #2419** (closed): Split extract.py passive-device geometry and MoM extraction (~988 lines)

### 2026-10-09

- **PR #2991**: test(yield-campaign): stub ngspice discovery, run campaign tests in native CI leg
- **PR #2988**: feat(sim): ordered analysis_steps[] -- several named solves per corner
- **PR #2987**: fix: route cross-repo owner/repo#N named dependencies to their own repo
- **Issue #2675** (closed): yield-campaign: exercise native pipeline in CI and stub ngspice discovery
- **Issue #2482** (closed): Friction: a klt sim request runs one analysis per corner, so a figure defined across several solves in one corner cannot reach any b
- **Issue #2437** (closed): Update pinned dependency fingerprint tooling from Loom upstream while preserving local guards
- **PR #2950**: feat(mcp): klt mcp serve, a generic MCP server derived from the verb registry
- **PR #2949**: gen: sky130 precision-poly res_array 0.19x2.0um contacts + TopVia1 audit (#2449)
- **Issue #2830** (closed): Agent surface: ship a generic MCP server (klt mcp serve) derived from the verb registry
- **Issue #2449** (closed): gen: finish context-dependent precision-poly contacts and audit TopVia1 sizing
- **Issue #2913** (closed): Champion: Merge-Risk Hold Digest

### 2026-10-08

- **PR #2859**: release: klayout-tools 0.7.0
- **PR #2857**: feat(drc): exact rule-category set assertion for --engine klayout (#2806)
- **PR #2856**: ci: stop cancelling started main runs in ci.yml
- **PR #2855**: feat(sim): report resolved .include closure with per-file digests
- **PR #2843**: feat(signoff): artifact-anchored generic evidence for T1 items 1/2/9/10
- **PR #2841**: feat(report): path-only key registry for drc/extract reports
- **PR #2836**: feat(sim): reject batch jobs on runner/client klt version skew
- **PR #2797**: fix(lvs): parse netgen property blocks with colonless device identifiers
- **PR #2832**: feat(mom): series-path PEEC inductance and resistance for a single winding
- **PR #2828**: klt sim: add options.save_mode ("all"|"netlist") saved-vector opt-out
- **PR #2827**: feat(sim): recover runner error envelope from failed batch jobs (#2733)
- **PR #2825**: docs+example: adaptive single-probe campaigns on the batch backend
- **PR #2824**: ring-check: opt-in --cells cell-inclusion scope (#2690)
- **Issue #2838** (closed): Release: cut klayout-tools 0.7.0 to PyPI (downstream pins wait on #2431, #2480, --measure-command)
- **Issue #2806** (closed): drc --engine klayout: no independent way to derive or check the --expect-rule-categories set (count-only, input-dependent)
- **Issue #2786** (closed): CI: stop cancelling started main runs in ci.yml, and consider batching main CI on the newest main (~685 job-min/day on main)
- **Issue #2799** (closed): klt sim: report hashes only the top-level netlist, not the .include closure it already resolves
- **Issue #2718** (closed): klt signoff: T1 items 1/2/9/10 accept any passing envelope and reject generic, so a cited 'met' carries no information about the item
- **Issue #2723** (closed): Friction: klt JSON reports (drc, extract) embed the caller's absolute invocation path, so identical analyses are never byte-identical
- **Issue #2489** (closed): sim: a corner whose solve emitted singular-matrix/gmin warnings, or returned physically implausible node voltages, is still graded as a normal measurement
- **Issue #2719** (closed): klt sim --backend batch: an older klt on the fleet image silently ignores request options the submitting klt accepted (e.g. options.ngspice_init)
- **Issue #2674** (closed): netgen engine: property-error block header without a `class:index` colon is not parsed, so every per-parameter detail degrades to one opaque details.raw blob
- **Issue #2388** (closed): Backfill threshold_max_dbu on sky130/sg13g2/sg13cmos5l fixed-size cut/via rules
- **Issue #2729** (closed): Compute series-path PEEC inductance and resistance for a single winding
- **Issue #2732** (closed): klt sim: no request-level control over the saved vector set; generated 'save all' defeats a netlist-body resident-vector save on large transient decks
- **Issue #2733** (closed): klt sim batch: fleet klt version skew and gf180mcu model-bin failure only visible via S3
- **Issue #2716** (closed): sim batch: document and regression-test adaptive single-probe campaigns
- **Issue #2690** (closed): ring-check: no way to scope the layer set to the ring, so a shared layer can report continuous from unrelated geometry

### 2026-10-07

- **PR #2820**: feat(drc): opt-in --min-klayout-version preflight for --engine klayout (#2689)
- **PR #2819**: feat(lvs,pex): accept the --label-layer label-purpose override
- **Issue #2689** (closed): drc --engine klayout: cannot use the bundled KLayout, and does not preflight the PATH one's DSL feature level
- **Issue #2686** (closed): klt lvs / klt pex cannot override a deck's label purpose: --label-layer is klt extract-only
- **Issue #2453** (closed): synthesize under a WASI-sandboxed engine build fails when the run dir is under the host temp dir, and the error's remedy advises unpinning the engine
- **Issue #2445** (closed): extract: decide whether cap_cmomi's feed variant (none/same/double) is recoverable from drawn geometry
- **Issue #2668** (closed): klt sim: stage explicit model libraries and OSDI assets for batch/remote jobs
- **Issue #2738** (closed): Friction: gen-compose sky130 routing roles stop at met2, so a P&R macro's met3 pins and met4/met5 PDN are unreachable by connectivity[]/routing
- **Issue #2706** (closed): klt sim: per-corner supply_v override (alter) has no effect on PWL/PULSE/SIN sources
- **Issue #2741** (closed): klt sta: hold_violation_count is 0 while worst_hold_slack_ns is negative (removal checks counted in WNS/TNS but not in the violator count)
- **Issue #2697** (closed): drc --engine klayout: zero-finding external-deck runs can never be labelled clean - add an opt-in coverage assertion
- **Issue #2681** (closed): klt sim: document and regression-test configurable measurement output precision
- **Issue #2673** (closed): Friction: device.placeholder_value exclusion is klayout-engine-only, so the same request verdicts differently on engine: "netgen"
- **Issue #2759** (closed): Shared PDK root (~/pdks) and per-technology PDK version check
- **Issue #2682** (closed): lvs: options.combine_devices_max_attempts (#1413) is never echoed in the report, so a committed report cannot state its retry budget and --check --rerun replays at the default
- **Issue #2758** (closed): Validate and document the pinned ASAP7 KLayout technology package
- **PR #2793**: fix(synthesize,equiv): narrow WASI hint for scripts under the host temp dir
- **PR #2794**: feat(extract): recover cap_cmomi feed variant from drawn port placement
- **PR #2796**: feat(sim): opt-in staging of model inputs for remote/batch jobs (#2668)
- **PR #2798**: feat(gen-compose): sky130 metal4/5/6 and via3/4/5 routing roles
- **PR #2800**: feat(sim): reject supply_v override of PWL/PULSE/SIN sources (#2706)
- **PR #2802**: fix(sta): count recovery/removal and clock-gating violators with setup/hold
- **PR #2803**: feat(drc): opt-in --expect-rule-categories coverage assertion for klayout engine
- **PR #2805**: docs+test(sim): document and regression-test measurement output precision
- **PR #2791**: feat(lvs): placeholder-value exclusion on the netgen engine (#2673)
- **PR #2808**: feat(pdk): shared ~/pdks root, ASAP7 probe, PDK version compatibility
- **PR #2807**: lvs: echo options.combine_devices_max_attempts and replay it on --check --rerun
- **PR #2809**: Validate and document pinned ASAP7 KLayout technology package
- **PR #2815**: feat(drc): add ASAP7 FEOL/MOL KLayout DRC deck with per-rule fixtures
- **PR #2817**: feat(extract): ASAP7 FinFET extraction with geometry-counted nfin
- **PR #2790**: fix(decks): release build resolves its own deck hash
- **PR #2789**: feat(drc): backfill threshold_max_dbu on sky130 via2/via3/via4 width rules (#2443)
- **Issue #2451** (closed): klt deck resolve: a release's own deck hash is never in its own history table, so the newest release always self-reports released: false
- **Issue #2443** (closed): Backfill threshold_max_dbu on the four fixed-size cut rules #2388's scope left min-only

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


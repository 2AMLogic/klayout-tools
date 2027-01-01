# klayout-tools

[![CI](https://github.com/2AMLogic/klayout-tools/actions/workflows/ci.yml/badge.svg)](https://github.com/2AMLogic/klayout-tools/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![PyPI](https://img.shields.io/pypi/v/klayout-tools)](https://pypi.org/project/klayout-tools/)
[![Release](https://img.shields.io/github/v/release/2AMLogic/klayout-tools?label=release)](https://github.com/2AMLogic/klayout-tools/releases/latest)
[![Site: klayout-tools.org](https://img.shields.io/badge/bench-klayout--tools.org-3ee0e8)](https://klayout-tools.org)
[![Status: early alpha](https://img.shields.io/badge/status-early%20alpha-yellow.svg)](ROADMAP.md)

**Tools for AI agents to work with IC layout.**

🌐 **[klayout-tools.org](https://klayout-tools.org)** — 12-Stage Agent Tapeout X-Ray, client-side `.gds` inspector (zero upload), live WASM `ngspice` playground, and Silicon Signoff Bench.

<table>
  <tr>
    <td align="center" width="25%">
      <a href="https://klayout-tools.org/asap7-riscv-core/">
        <img src="blocks/asap7-riscv-core/output/renders/overview.png" alt="asap7-riscv-core die render" width="200" /><br />
        <code>asap7-riscv-core</code>
      </a><br />
      <sub>ASAP7 7 nm · 421,430 inst · RV32IMC</sub>
    </td>
    <td align="center" width="25%">
      <a href="https://klayout-tools.org/sky130-sigma-delta-adc/">
        <img src="blocks/sky130-sigma-delta-adc/output/renders/overview.png" alt="sky130-sigma-delta-adc die render" width="200" /><br />
        <code>sky130-sigma-delta-adc</code>
      </a><br />
      <sub>Sky130 · 67,284 inst · Mixed-signal ΔΣ</sub>
    </td>
    <td align="center" width="25%">
      <a href="https://klayout-tools.org/sg13g2-lc-pll/">
        <img src="blocks/sg13g2-lc-pll/output/renders/overview.png" alt="sg13g2-lc-pll die render" width="200" /><br />
        <code>sg13g2-lc-pll</code>
      </a><br />
      <sub>IHP SG13G2 SiGe · 62 layers · LC-PLL</sub>
    </td>
    <td align="center" width="25%">
      <a href="https://klayout-tools.org/gf180-efuse-otp/">
        <img src="blocks/gf180-efuse-otp/output/renders/overview.png" alt="gf180-efuse-otp die render" width="200" /><br />
        <code>gf180-efuse-otp</code>
      </a><br />
      <sub>GF180MCU · 14,529 inst · 1,085 cells</sub>
    </td>
  </tr>
</table>

The [kicad-tools](https://github.com/rjwalters/kicad-tools) playbook, one
layer down the stack: standalone Python tools that let AI agents (LLMs,
autonomous coding assistants) parse, analyze, and manipulate chip layouts —
GDSII/OASIS streams, DRC decks, LVS — programmatically, headless, with
machine-readable JSON everywhere. Built on [KLayout](https://www.klayout.de)'s
Python API the way kicad-tools builds on KiCad's file formats: the heavy
lifting stays in the proven engine; the agent-native surface is ours.

The target capability: **an agent can take a spec through one of three
peer paths on an open PDK, unaided, with every step headless and
JSON-contracted — analog (spec → schematic/generator → sized circuit →
layout → DRC/LVS clean → extracted netlist → simulation-verified),
digital (spec → RTL → synthesis → place-and-route → DRC/LVS clean →
timing-closed), and mixed-signal (both paths plus the signoff seam
between them).** [ROADMAP.md](ROADMAP.md) holds the build order,
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) how the pieces fit; the
work itself is tracked in GitHub issues.

Built in the open by [2AM Logic](https://2amlogic.com).

## Open-PDK silicon showcase

83 public canary block repositories across 5 open PDKs (59 with committed GDSII layouts, layer renders, and interactive browser GDS inspection on **[klayout-tools.org/#gallery](https://klayout-tools.org/#gallery)**):

| Open PDK | Node / Technology | Public Blocks (with GDS) | Flagship Designs on `klayout-tools.org` | Peak Block Scale |
| --- | --- | --- | --- | --- |
| **ASAP7** | 7 nm predictive FinFET | 4 (3) | [`asap7-riscv-core`](https://klayout-tools.org/asap7-riscv-core/), [`asap7-ucie-phy`](https://klayout-tools.org/asap7-ucie-phy/) | 421,430 instances · 33 layers |
| **SkyWater Sky130** | 130 nm CMOS | 27 (18) | [`sky130-sigma-delta-adc`](https://klayout-tools.org/sky130-sigma-delta-adc/), [`sky130-hyperram-ctrl`](https://klayout-tools.org/sky130-hyperram-ctrl/), [`sky130-bandgap`](https://klayout-tools.org/sky130-bandgap/) | 67,284 instances · 3D FEM + PVT |
| **GlobalFoundries GF180MCU** | 180 nm CMOS / BCD | 31 (21) | [`gf180-efuse-otp`](https://klayout-tools.org/gf180-efuse-otp/), [`gf180-fpga`](https://klayout-tools.org/gf180-fpga/), [`gf180-bandgap`](https://klayout-tools.org/gf180-bandgap/) | 14,529 instances · 1,085 cells |
| **IHP SG13G2** | 130 nm SiGe BiCMOS | 18 (14) | [`sg13g2-lc-pll`](https://klayout-tools.org/sg13g2-lc-pll/), [`sg13g2-vco`](https://klayout-tools.org/sg13g2-vco/), [`sg13g2-fpga`](https://klayout-tools.org/sg13g2-fpga/) | 62 layers · 3,761 instances |
| **IHP SG13CMOS5L** | 130 nm 5-metal CMOS | 3 (3) | [`sg13cmos5l-protocol-emulator`](https://klayout-tools.org/sg13cmos5l-protocol-emulator/), [`sg13cmos5l-bandgap`](https://klayout-tools.org/sg13cmos5l-bandgap/) | 39,540 instances · 196 cells |

## Why agent-focused?

Chip design tooling assumes a human at a GUI. `klayout-tools` provides what
an agent needs instead:

- **Structured data access** — layouts parsed into clean Python objects
- **Machine-readable output** — every CLI command supports `--format json`
- **Programmatic layout writing** — generate and edit layouts without a GUI
  (`klt gen`, `klt gen-compose`, `klt draw`)
- **MCP server** — `klt mcp serve` exposes every verb to agent frameworks over
  stdio, generated from the CLI registry (`pip install 'klayout-tools[mcp]'`;
  see [the guide](docs/guides/mcp-server.md))
- **LLM reasoning interface** (planned) — purpose-built module for layout
  decisions, with geometric execution handled by tools, not tokens

## Status

Early alpha — [released on PyPI](https://pypi.org/project/klayout-tools/)
(the badge above always shows the current release); `main` has 81 verbs
(see [`docs/cli/`](docs/cli/) for the set). The
pattern is proven (see the kicad-tools [gallery](https://kicad-tools.org) of
boards designed end-to-end by agents); this repo is where it meets silicon.
See [ROADMAP.md](ROADMAP.md) for the build order and [CLAUDE.md](CLAUDE.md)
if you are an agent working here.

## Install

```bash
uv tool install klayout-tools
```

Or with `pip`:

```bash
pip install klayout-tools
```

`klt` is now on `PATH`. Either install provides the `klayout` **Python
module** only — `klt drc --engine klayout` additionally needs a system KLayout
application with `klayout` on `PATH` (<https://www.klayout.de/build.html>).
Engine-version compatibility (supported/tested `klayout` versions, and what
happens below the `klayout>=0.30` floor):
[Engine version compatibility](docs/design/klayout-engine-version-pin.md#engine-version-compatibility).

> **A `klayout-tools` pin pins klt only, not the KLayout engine.** The
> dependency is a floor (`klayout>=0.30`), so the same `klayout-tools==X`
> resolves a different `klayout` wheel as point releases ship, and a report's
> `provenance.klayout_version` is not reproducible from the klt pin alone. To
> pin the engine axis too, add uv's own override — it composes with
> `--python` and with extras (`"klayout-tools[extra]==X"`):
>
> ```bash
> uvx --from "klayout-tools==X" --with "klayout==Y" klt ...
> ```
>
> Use the `klayout_version` a committed report recorded, or
> `klt version --format json`'s `klayout_version_expected` for a build's
> tested-against engine. `klt env-provenance check-engine report.json` then
> checks a committed report's recorded engine against the environment that
> would re-derive it. Details:
> [Pinning the KLayout engine version](docs/cli/version.md#pinning-the-klayout-engine-version).

For the latest development version, install from
source instead:

```bash
uv tool install git+https://github.com/2AMLogic/klayout-tools
```

> **`klt yield` (and its `yield-campaign`/`yield-sensitivity` siblings) need
> the `yield` extra.** Both install commands above ship the pure-Python
> package only — `klt yield`'s statistics run in a Rust extension
> (`klt_yield_native`). **Install with the extra**:
> `pip install 'klayout-tools[yield]'` or
> `uvx --from "klayout-tools[yield]" klt yield ...`. Platforms without a
> prebuilt wheel need a repo checkout plus a Rust toolchain; see
> [`docs/cli/yield.md#building-the-native-extension`](docs/cli/yield.md#building-the-native-extension).
> `klt wave build`/`klt wave query` likewise need an extra, `wave`, which
> installs the native `klt-wave` binary (`pip install 'klayout-tools[wave]'`
> or `uvx --from "klayout-tools[wave]" klt wave ...`; prebuilt for Linux
> x86_64 and macOS arm64, other platforms need a Rust toolchain — see
> [`docs/cli/wave.md`](docs/cli/wave.md#building-the-native-binary)).
> `klt mom`, `klt techmap` and `klt synthesize --restructure-timing` have
> the same from-source gap for their own Rust code and no wheel yet; every
> other verb works from the commands above alone.
>
> This version requires `klt-yield-native>=0.2.0,<0.3`. The 0.1.0 wheel can
> report a pass while ignoring count entries or per-corner sigma limits.
> Upgrade with `pip install --upgrade 'klayout-tools[yield]'`. The
> [release workflow](docs/releasing-native.md) builds wheels for Linux
> x86_64 and macOS arm64. If a compatible wheel is unavailable, follow the
> checkout instructions above.

### Container image (`klt` + the analog sim toolchain)

For CI or a worker node that needs the whole analog flow — `klt` plus
`ngspice`, `xschem` and a PDK — this repo also publishes an overlay image:

```bash
docker run --rm ghcr.io/2amlogic/eda-sim klt --version
```

The toolchain is baked; the PDK is **fetched at runtime** (`eda-sim-fetch-pdk
sky130`), never baked. See [`docker/eda-sim/README.md`](docker/eda-sim/README.md)
for the version pins and the full contract.

## Quick start

```bash
klt layers design.gds                    # enumerate layers, JSON out
klt cells design.gds --top               # cell hierarchy
klt drc design.gds --deck sky130        # run a DRC deck, structured results
klt diff a.gds b.gds                     # same layout? order-insensitive compare for regenerate-and-compare gates (byte hashes drift across klt upgrades)
klt precheck design.gds --grid-um 0.005  # off-grid/zero-area/naming hygiene checks
klt ring-check design.gds --layers '[[22,0],[34,0]]'  # guard/tap ring is a closed annulus
klt seam-check row.gds --tiling TILE --layer 68/20 --band 0,0,30,2  # abutting cells tile and the rail is continuous across seams
klt keepout-check design.gds --forbidden '[[67,20]]' --margin 10 --cells SPIRAL  # nothing on the forbidden layers within a margin of a cell
klt fill design.gds --pdk sky130 --layers '[[68,20]]' --boundary prBoundary --spacing 0.5 -o filled.gds  # density fill on the PDK fill layers (not a sign-off density check)
klt fill routed.gds --pdk ihp-sg13g2 --boundary prBoundary -o filled.gds  # IHP preset: every routing metal, each with its own filler rules
klt abut-check inv.gds nand2.gds --deck sky130  # DRC every ordered pair of cells abutted, mirrored and stacked; violations keyed by (A, B, orientation)
klt array-check column.gds --cell BIT --pitch 2.72 --count 8  # unit-cell placements abut at the pitch; add --mirror-axis x --at 10 --layers '[[68,20]]' for layer-wise symmetry
klt tap-distance design.gds --subject '65/20' --taps '65/44' --max-distance-um 15  # every diffusion point within a Euclidean distance of a tap
klt components design.gds --conductors '[{"name":"m1","layer":[68,20]}]'  # connected components, no deck
klt clip design.gds --cell SUBCELL -o subcell.gds  # write a bbox region or named cell's subtree out as its own stream
klt cut design.gds -o cut.gds --remove-layer 68/20 --remove-box 10,0,11,5  # copy of a stream with selected shapes removed (a negative control)
klt rescale design_0p0005.gds --dbu 0.001 -o design.gds  # copy of a stream at a coarser database unit, exactly (refuses a rescale that would round)
klt inspect macro.gds --cell MACRO --flattened --layer 68/20 --shapes  # list a stream's shapes, labels and instances record by record, with transforms
klt polygons design.gds --layer 68/20 --layer 68/44  # merged polygons of a layer as hull-plus-hole vertex lists, JSON out (the geometry behind klt stats merged_area_um2)
klt stats design.gds --per-layer         # densities, bbox, polygon counts
klt economy design.gds                   # utilization, whitespace map, bbox tightness, area-budget check
klt pdk find --pdk sky130A               # locate an installed PDK, JSON out
klt render design.gds                    # per-layer PNGs, headless
klt sim request.json                     # SPICE PVT corner sweep (ngspice), JSON out
klt size request.json                    # gm/Id sizing (single device or coupled diff-pair+mirror+tail), ngspice-scored
klt sim-replay a.json b.json --tolerance 0  # two MC sim reports -> do they replay sample by sample (same seeds, same ngspice init settings, same values)
klt sim-reassess request.json report.json --on-unreached-null tsettle  # re-grade an archived sim report after a .meas on_unreached policy change, offline
klt yield mc.json --limits spec.json     # MC sample set + spec limits -> yield estimate with CIs, Cpk, sample-size verdict (Rust core)
klt yield-samples mc.json --negative-control bad.json --format json  # two MC sim reports -> yield sample set carrying a negative control
klt yield-csv trials.csv --group-by metric --value result --format json  # per-draw MC CSV -> yield sample set (hash-citable)
klt yield-campaign spec.json             # launch + manage the MC campaign itself, sharded via klt sim, then yield's own pipeline unmodified
klt yield-sensitivity campaign.json      # campaign parameter draws + output values -> ranked contribution to the spread (Rust core)
klt yield-threshold records.json         # comparator/latch (stimulus, binary outcome) records -> probit threshold mu/sigma with CIs, per corner
klt design-centering request.json        # yield-sensitivity ranking + sized device -> re-centering candidates
klt layout-metrics design.gds            # normalized layout.json per block
klt kb search bandgap                    # query the circuit-design knowledge base
klt gen resistor_strip --pdk sky130A     # generate a parametrized cell (headless PCell)
klt draw --params shapes.json -o out.gds # write a primitive stream (no rule checking)
klt netlist block.sch -o block.spice     # xschem schematic -> SPICE netlist, headless (always -x, SIGKILL-bounded); --check gates a committed netlist against drift; --render out.svg draws the sheet, no display
klt device-limits block.spice --pdk ihp-sg13g2   # device sizes outside the PDK per-device limits (SG13G2 MIM.f/MIM.g), before layout
klt extract design.gds --deck sky130     # layout -> schematic-equivalent netlist
klt pex design.gds request.json --deck sky130  # extracted (parasitic-annotated) netlist + schematic-vs-extracted delta report
klt mom design.gds stackup.json          # quasi-static capacitance matrix (Method of Moments, Rust core)
klt lvs request.json                     # compare extracted vs reference netlist
klt synthesize request.json              # RTL -> gate-level netlist (Yosys), JSON out
klt arith-gen --width 16 --arch kogge-stone  # parallel-prefix adder RTL from a cell map (+ testbench, techmap rules, equiv request)
klt place-and-route request.json         # netlist -> placed+routed DEF/GDS (OpenROAD), JSON out
klt sta request.json                     # standalone timing/power analysis of an already-routed DEF (OpenSTA), no re-implementation
klt characterize request.json            # standard cell(s) + one PVT corner + a slew x load grid -> NLDM Liberty (.lib) delay/transition/power/leakage model (ngspice)
klt liberty check inv.lib --lef inv.lef  # validate a standalone Liberty (.lib) file, no PDK or OpenROAD; JSON out
klt liberty merge a.lib b.lib -o ab.lib --format json  # combine compatible NLDM libraries into a new .lib without re-simulating; JSON out
klt power routed.gds power.json          # routed power/ground nets -> resistive network + static IR-drop map
klt erc routed.gds erc.json --pdk sky130 # per-gate connectivity model + antenna-ratio verdict + core ERC findings (floating gate, unconnected/shorted net, missing tie)
klt functional-verification verify.json  # cocotb regression (Icarus/Verilator) -> pass/fail + coverage
klt equiv request.json                   # combinational equivalence (Yosys miter/SAT) -> proof or counterexample
klt formal request.json                  # bmc / k-induction / cover on RTL or a mapped netlist (SymbiYosys)
klt eval descriptor.json --candidate '{"layout": "..."}'  # score a candidate: valid + one objective
klt gen-compose plan.json                # place + wire generated blocks into one circuit
klt socket-check design.gds --socket socket.json  # pins/outline/budgets vs a socket descriptor
klt interface-check a.gds b.gds --place=-10,100 --pins 'OUT\[\d+\]'  # do block A's pins land on block B's pads?
klt lef-abstract design.gds --socket socket.json --macro-name m --cell-library sky130_fd_sc_hd  # layout+socket -> LEF MACRO abstract
klt report result.json                   # render a klt JSON report as markdown summary
klt signoff drc.json lvs.json            # aggregate drc/lvs/extract/sim JSON into one pass/fail verdict
klt release pack --manifest manifests/block.json --layout layout/block.gds -o pkg  # a block's tagged release: layout, netlist, renders, signoff evidence, notes, SHA256SUMS
klt release check pkg --expect-block my-block  # verify a package (or --repo/--tag: the published release) against the evidence it carries
klt trajectory run.jsonl --plot t.svg    # optimization trajectory -> milestone table + plot
klt deck resolve --content-hash sha256:... # pinned deck hash -> klayout-tools tag/version that shipped it
klt deck hash --deck sky130              # the deck content hash this build will use, no layout needed
klt deck info --deck gf180mcu            # this install's own deck hash, device coverage, release status -- no input layout needed
klt deck rules --deck sky130 --rule poly.width.1  # the numbers a deck enforces (rule id -> value in um), pinned to its content hash
klt deck devices --deck gf180mcu --class diode_pd2nw_06v0  # what a layout must DRAW for a device class to be recognised (marker + requires/excludes)
klt deck path --deck asap7              # installed path of the ASAP7 DRC-DSL script, for `klt drc --engine klayout --deck-file`
klt env-provenance emit                  # committable environment provenance: repo-relative paths, pseudonymous host id, no login
klt env-provenance scan records/*.md     # flag home-directory absolute paths leaked into committed evidence records
klt env-provenance lint-envelope r.json  # flag ANY absolute host path in a committed JSON envelope, by field
klt env-provenance check-engine r.json   # does a committed report's recorded KLayout engine match the one this environment would use?
klt version --format json                # which build is this: version, commit, release or not
```

Every verb is documented in [`docs/cli/`](docs/cli/) (`klt yield-campaign`
shares the `yield.md` / `yield-sensitivity.md` pages). The latest release is
the one on [PyPI](https://pypi.org/project/klayout-tools/) (the badge above
shows its version); `main` has 81 verbs, and the from-source install above
tracks `main`, so it may be ahead of the release.

## Development

Dependencies are managed with [uv](https://docs.astral.sh/uv/); the `klayout`
pip wheel provides the headless Python API (no GUI, no source build needed).

```bash
uv sync --locked --extra dev    # create/refresh .venv from uv.lock

uv run --extra dev ruff check .     # lint
uv run --extra dev pytest           # tests

npm run check:ci                    # lint + tests — the same gate CI runs
```

`.github/workflows/ci.yml` runs `ruff check` plus `pytest` on Python 3.11 and
3.12 for every pull request, and on 3.11–3.14 in the merge queue and once a
day on `main`, so a red check is the signal that a PR is not mergeable.

## GitHub Action

Run `klt` in a downstream block repo's CI with a few lines of workflow YAML
— `action.yml` at this repo's root installs `klt`, runs the verbs you
choose against your layout, and publishes a step summary + JSON/render
artifacts, exactly like a local `klt` invocation:

```yaml
- uses: 2AMLogic/klayout-tools@v0.10.0
  with:
    layout: layout/my_block.gds
    verbs: drc,layout-metrics
    deck: sky130
```

See [`docs/guides/github-action.md`](docs/guides/github-action.md) for the
full inputs/outputs reference and a complete worked example.

## Guides

- [Building KLayout from source on macOS](docs/guides/building-klayout-macos.md)
  — full walkthrough (Homebrew Qt6/Python/Ruby, `build4mac.py`, deploy,
  headless verification), tested on Apple Silicon with KLayout v0.30.10.
- [The `klt verify` GitHub Action](docs/guides/github-action.md) — reusable
  composite Action wrapping `klt` for downstream block repo CI: inputs,
  outputs, and a worked example.
- [The `klt mcp serve` MCP server](docs/guides/mcp-server.md) — stdio bridge
  generating one tool per verb from the CLI registry; client config, exit-code
  mapping, safety defaults (#2830).
- [Tagged remote compute](docs/guides/remote-compute.md) — provisioning and
  operating a tagged EC2 box for heavy agent workloads (sim sweeps, renders,
  evidence runs) while git/forge operations stay local (#2277).

## Agent skills

Curated procedures (with reference data) that agents working in this repo
load on demand:

- [spec-review](.claude/skills/spec-review/SKILL.md) — expert-EE opinion on
  a block's draft target spec: per-line achievability against published
  best practice (open literature, cited), evidence checks against the
  repo's device characterization, block-class completeness and
  corner-binding checks, and a ratify / ratify-with-amendments / defer
  verdict. Worked example: [`examples/spec-review/`](examples/spec-review/).
- **Staged design pipeline (S1–S6 + back-end)** — one skill per stage of
  [the design pipeline](docs/design/design-pipeline.md), from
  [proposal intake](.claude/skills/design-proposal-intake/SKILL.md) through
  [architecture partition](.claude/skills/design-architecture-partition/SKILL.md),
  [block spec](.claude/skills/design-block-spec/SKILL.md),
  [topology selection](.claude/skills/design-topology-selection/SKILL.md),
  [sizing](.claude/skills/design-sizing/SKILL.md), and
  [netlist authoring](.claude/skills/design-netlist-authoring/SKILL.md), plus
  the back-end stages ([DRC/LVS](.claude/skills/design-drc-lvs/SKILL.md),
  [layout generation](.claude/skills/design-layout-generation/SKILL.md),
  [extraction](.claude/skills/design-extraction/SKILL.md), and
  [signoff](.claude/skills/design-signoff/SKILL.md) — layout generation,
  extraction, and signoff's drc/lvs/extract/sim aggregation (`klt signoff`,
  #309) now run against shipped `klt` verbs; the skill still hand-assembles
  the parts `klt signoff` can't yet: the S3 spec diff and design-hygiene
  checklist items).
- [economy-review](.claude/skills/economy-review/SKILL.md) — judge a
  layout's silicon economy like a human reviewer: renders at multiple
  zooms plus quantitative density numbers (utilization, whitespace grid,
  bbox tightness), graded against a rubric that distinguishes
  analog-legitimate spacing (guard rings, matching, isolation) from
  genuine waste; pass / revise verdict with coordinate-level targets.

## Design notes

Spikes and engine surveys — proposals and findings, not commitments.
Full index: [`docs/design/`](docs/design/). What those surveys (and every
other mined resource — papers, courses, upstream repos) actually changed
here, one entry per resource with impact links, is indexed in the
[resource library](docs/library/README.md).

- [Staged agent design pipeline](docs/design/design-pipeline.md) — the
  spec-to-simulation-verified stage graph, per-stage input/output contracts,
  a vendor-neutral model-class matrix, and a gap map against today's `klt`
  verbs.
- [SPICE PVT corner runner](docs/design/spice-corner-runner-spike.md) —
  ngspice vs. Xyce, a proposed JSON contract for sweeping a netlist across a
  corner matrix, and the wrap/build call.
- [sc-leflib evaluation](docs/design/sc-leflib-evaluation.md) — whether
  siliconcompiler's LEF parser fills a gap that KLayout's own LEF/DEF reader
  leaves. Verdict: use `pya`, no new dependency.
- [Mixed-signal co-simulation approach](docs/design/co-simulation-approach-survey.md) —
  RNM vs. ngspice XSPICE `d_process` vs. Verilog-AMS/VHDL-AMS, a proposed
  co-simulation JSON contract with an additive backend selector, and the
  recommendation: RNM for v1.

## License

MIT. © 2026 Two AM Logic, Inc.

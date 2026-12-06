# Routed macro-packing benchmark

**0 hits from 1 held-out design (0%).** The compact placer produced a legal
sky130 OTA and all four requested connections routed. The open area exceeded
the strict 3% target. This rate describes one deterministic placement attempt
per frozen design within 60 seconds.

| Design and input revision | Open area | Route | Required checks | Wall time | Hit |
|---|---:|---|---|---:|---|
| [Five-transistor OTA](../../design-agent/layout-corpus/five-transistor-ota/task.json) at `efaf65fdd` | 42.5062% | 4/4 physical routes with confirmed pin landings | DRC clean, LVS match | 1.830 s | No |

The row's 58,920,800 nm² of open area and 138,616,800 nm² enclosure come from
the three placed block boxes. The routed GDS includes wiring in addition to
these boxes. DRC used the corpus's curated sky130 deck. LVS compared the
extracted circuit with the frozen five-device schematic, whose scope covers
the recipe's inter-block nets and substrate. [Placement](five-transistor-ota/placement.csv)
· [Geometry verdict](five-transistor-ota/geometry.json) · [Route and pin pairs](five-transistor-ota/route.json)
· [Candidate GDS](five-transistor-ota/routed.gds) · [DRC](five-transistor-ota/drc.json)
· [LVS](five-transistor-ota/lvs.json) · [Machine-readable results](results.json)

## Selection and freeze

Version 1 inspects every task in the independent sky130 layout corpus at
`efaf65fdd35a7f1ce1eb75e78ac45adec2a7539a`. Its frozen recipes date to
`0933fb556`, before compact-placement development in #8880. We selected on
available inputs before measuring density, tried one placement, and kept the
recipe order and spacing. Only the OTA supplies multiple independently
placeable blocks, inter-block connectivity, route constraints and a schematic
for the declared checks. The single-generator tasks and the excluded current
mirror are itemized in the manifest. The 33-macro GF180 witness, the 45-macro
CryoChar global-routing trial and the synthetic scorer tests are outside this
sample. [Source corpus](../../design-agent/README.md#layout-task-corpus)
· [Frozen selection, commands, tools and budget](manifest.json)
· [CryoChar development trial](https://github.com/2AMLogic/gf180-cryo-char/tree/1f32e93a09e974066c24e9fb19407632b4537226/flow/shuttle-stream/packing-route)

Commit `56fe7a4ee` freezes the manifest and verifier case before scoring.
The case declares each unrotated child cell's local bounding-box dimensions
from the pinned reference GDS at 1 nm DBU. The benchmark fixes a 100 × 100 µm
core and the recipe's 1 µm clearance. The runner generates fresh child cells
and sets the recipe's placement strategy to `compact`. It reads translations
and boxes back from the resulting routed GDS. Each run has one monotonic clock
covering block generation through geometry verification, routing and the last
required check. [Frozen case](ota-case.json) · [Recipe](../../design-agent/layout-corpus/five-transistor-ota/recipe.json)
· [Schematic](../../design-agent/layout-corpus/five-transistor-ota/netlist.spice)

## Replay

From the repository root, reproduce the published JSON with the standard
library. The final command exits zero on a byte-for-byte match.

```sh
bench=benchmarks/macro-packing/routed
python3 scripts/score_routed_macro_packing.py "$bench/manifest.json" \
    "$bench/five-transistor-ota/run.json" | diff - "$bench/results.json"
```

To rerun placement, routing and both checks on Linux or macOS, use the
checkout containing this measurement, Python 3.12.3 and the sky130A
open_pdks revision in the manifest. Set `PDK_ROOT` to its parent directory.
Give the runner a fresh output directory on every invocation.

```sh
uv sync --frozen --extra dev
bench=benchmarks/macro-packing/routed
out=$(mktemp -d)/ota
uv run --frozen python "$bench/run_ota.py" "$out"
python3 scripts/score_routed_macro_packing.py "$bench/manifest.json" "$out/run.json"
```

The run writes the LVS request with paths relative to its output directory.
The saved check reports retain the native verdict and checked-input hashes.
To obtain the full native reports for the published GDS, run the following
commands from the evidence directory with the pinned environment active.

```sh
cd benchmarks/macro-packing/routed/five-transistor-ota
klt drc routed.gds --deck sky130 --format json
klt lvs lvs-request.json --format json
```

## Scoring other observations

Supply zero or more run JSON files after the manifest. Each names its design
ID, records the manifest and case digests, stage reached, outcome and elapsed
seconds, and references the available placement, route, output and individual
check reports relative to the run file. Manifest and summary paths are
relative to the manifest directory. [Recorded observation](five-transistor-ota/run.json)

The scorer visits the frozen designs in order. Missing observations get a
`no_result` row. Duplicate or unknown IDs invalidate the input. The scorer
reruns the geometry verifier on the saved CSV and requires both
`geometry_legal` and `target_met` for the exact case target `[3, 100]`.
The verifier compares integer areas, so equality misses. A complete route
report must identify the design and revision and match the SHA-256 digests
of both that CSV and the routed output. Each declared check must pass on
that output. A check declaring a reference-netlist hash must also match the
pinned schematic. Additional required checks, including child LVS where
applicable, enter the same per-design list.

A hit requires every condition within budget. A timeout, guide-only route,
failed or missing check, or missing result contributes one design and zero
hits. With an empty manifest the scorer emits zero hits, zero designs and a
null rate. The two-design synthetic test exercises 1/2 (50%) and the failure
substitutions independently of this measurement.

# Macro-packing benchmark

Explicit replay and the compact column placer each submit one placement to
the independent geometry verifier. The cases are two squares with a known
optimum and the 33 declared footprints of the GF180 cryogenic characterization
chip. The target for both is strictly less than 3% open area.

The 45-macro CryoChar comparison adds seeded flat search, explicit-coordinate
replay and pin-based wirelength. [Search inputs and results](cryochar/README.md)
[Physical variants](variants/README.md) carry a child's alternative rectangles
through the hierarchy, [flexible group boundaries](interlock/README.md)
let adjacent groups interlock or trade blocks (#9985), and
[routing space](space/README.md) reserves channels, corridors and pin access
(#10004), and [routed candidates](routed-candidates/README.md) feed the
search's legal placements through routing and the project checks (#10005).

The [held-out routed benchmark](routed/README.md) records placement,
physical routing and required checks on its frozen corpus, and the
[GF180 CryoChar routing](routed/cryochar-witness/README.md) is the real
routed analog design Phase 4 validates against.

## The comparison

[comparison.json](comparison.json) holds every measured row by design
family. Rows report leaf-to-outer-box open area, the strict 3% verdict,
routing and check results where available, runtime and failures. The
`flows` records show each routed candidate. The `paired` records compare
flat and grouped placement on the same case files. Rebuild the report
offline or re-measure it with sky130A available.

```sh
python3 scripts/compare_macro_packing.py
uv run --frozen python scripts/compare_macro_packing.py --measure \
    > benchmarks/macro-packing/comparison.json
```

Each paired search has 65 placement trials including seeds, seed 9278
and a cap of eight route candidates. The grouped search divides those
trials among its child groups and the parent. It expands the parent
placements to the original footprints and uses the same geometry verifier
and configured routing and project checks as the flat search. The five
GF180 groups pair consecutive banks 00–09. The OTA group binds the
differential pair and current mirror. Group membership is in the record.

| Paired case | Flat open area | Grouped open area | Routing result |
|---|---:|---:|---|
| Two squares | 4.76% | 4.76% | Geometry only |
| Three-block exact fixture | 1.96% | 1.96% | Both routed with clean DRC |
| Dense pair | 1.48% | 1.48% | Both rejected in routing |
| GF180 CryoChar 33-macro witness | 7.44% | 16.24% | Geometry only |
| Five-transistor OTA | 42.39% | 52.92% | Both routed with clean DRC and matching LVS |

Open area for a rejected route describes the best legal geometry. The
family totals count search runs, and separately count unique fixtures and
designs. The frozen held-out corpus contains one OTA design. Its historical
column and candidate results plus the two paired searches account for
four routed runs, with zero 3% hits. The interlock fixtures retain their
individual target verdicts in `fixture_target_met`. The comparison's
`target_met` uses a strict 3% across all families. The pinned GF180
explicit replay measures 2.96% open. The separate routed selection
measurement is 24.19% open and misses its parasitic allocations.

## Run the comparison

From the repository root, regenerate the four measured rows with a one-second
budget for each run. [Published results](results.json)

```sh
uv run --frozen python scripts/benchmark_macro_packing.py --budget-ns 1000000000 \
    > benchmarks/macro-packing/results.json
```

| Case | Engine | Enclosure (nm²) | Open area | Verified outcome |
|------|--------|----------------:|----------:|------------------|
| Two squares | Explicit replay | 210 | 4.761905% | Legal, misses target |
| Two squares | Compact column | 210 | 4.761905% | Legal, misses target |
| GF180 | Explicit replay | 3,510,561,600,000 | 2.955288% | Legal, meets target |
| GF180 | Compact column | — | — | Rejected for core containment |

On the small fixture, two fixed 10 × 10 nm squares with 1 nm clearance must
span at least 21 nm on one axis and 10 nm on the other. The 30 × 30 nm core
admits either separation axis. Both placements attain the 210 nm² lower bound
side by side, with 200 nm² occupied. [Case](small-case.json) · [Replay](small-placement.csv)

On GF180, the column placer puts the right edge of footprint `455` at
3,937,200 nm. The core ends at 3,489,920 nm, so the verifier reports a
447,280 nm overrun. The legal replay is a reference measurement. The GF180
optimum remains unknown. [Case](gf180-case.json) · [Replay](gf180-placement.csv)

### Inputs and timing

Both runs for a case use the footprint dimensions, core, keepouts, clearance
and target in the row's `case_manifest`. Both keep the declared orientation
and use ascending string IDs, including leading zeroes. Replay reads absolute
lower-left coordinates by ID from the saved CSV. The column placer starts
each local box at (0, 0) and uses the manifest clearance on a 0.001 µm grid.
Its translations are converted exactly to integer nm and added to the core's
lower-left corner. No seed is required. SHA-256 digests identify the exact
manifest, witness, runner, column implementation and verifier used. The
verifier and search digests cover each script together with the sibling
modules it imports under `scripts/`, so an edit to a loader such as
`macro_packing_case.py` moves them.

Each run starts a monotonic nanosecond clock immediately before reading the
CSV or preparing the column inputs. It stops when verification returns.
Manifest loading, revision hashing and report serialization are outside that
interval. Replay time includes verification. The original search time for
the saved witness is unknown.

A verdict counts when `elapsed_ns < budget_ns`. Each engine produces a
single candidate, so a reached `first_legal_ns` or `first_target_ns` equals
the elapsed time. Unreached milestones are `null`. A completed illegal
candidate has status `rejected`, its verifier violations and a `null` score.
A zero budget skips the run. For positive budgets the candidate and verifier
run to completion, so the observed elapsed time can exceed the deadline.
A verdict at or after expiry yields `unresolved_feasibility` with a `null`
score and milestones. For a legal result the verifier decides the target
using integer areas (`100 × open_area_nm2 < 3 × enclosing_area_nm2`).

## Verify a saved placement

```
python3 scripts/verify_macro_packing.py benchmarks/macro-packing/gf180-case.json \
    benchmarks/macro-packing/gf180-placement.csv
```

Standard library only: a clean checkout runs it with a bare interpreter,
offline. All arithmetic is integer, in the case's units (nanometres here);
`open_fraction` is the only float and only renders two integers.

| Exit code | Meaning | Streams |
|-----------|---------|---------|
| `0` | Legal geometry | result on stdout |
| `1` | Rejected placement | result, with `geometry_legal: false`, on stdout |
| `2` | No verdict: an input is unreadable or malformed, or the command line is wrong | stdout empty; an error object on stderr |

An illegal placement never meets the target. A legal one may still miss it:
`geometry_legal` and `target_met` are independent apart from that rule.
If a placement integer or computed geometry value exceeds Python's decimal
integer conversion limit, the verifier exits `2` with the error code
`invalid_integer`.

## Case manifest

```json
{
  "schema_version": 1,
  "case_id": "gf180-cryo-char-4um",
  "units": "nm",
  "source": { "repo": "...", "commit": "...", "path": "...", "sha256": "..." },
  "core_nm": [442400, 442960, 3489920, 4676560],
  "regions_nm": {
    "decoder": [1600000, 1900000, 1844420, 2144420],
    "oscillator": [1600000, 2200000, 1801320, 2603860]
  },
  "clearance_nm": 4000,
  "target": {"open_fraction_max": [3, 100], "comparison": "strict"},
  "footprints": {
    "00": {"kind": "bank", "width_nm": 292000, "height_nm": 87000}
  }
}
```

| Field | Meaning |
|-------|---------|
| `schema_version` | Must be the JSON integer `1`. |
| `case_id` | Stable name, echoed in the result. |
| `units`, `source` | Provenance for readers; the verifier does not read them. |
| `core_nm` | `[x0, y0, x1, y1]` rectangle every footprint must lie in. Optional when an aspect-ratio range is supplied. |
| `aspect_ratio_range` | Optional inclusive bounds on tight enclosure width divided by height, such as `["1/2", "2"]`. |
| `fixed_nm` | Optional map from footprint ID to its required absolute lower-left `[x, y]`. |
| `regions_nm` | Reserved rectangles by name; optional. A footprint keeps `clearance_nm` from each, exactly as from another footprint. |
| `clearance_nm` | Minimum axis-aligned gap between every pair of footprints and from a reserved region. Equality passes. |
| `target.open_fraction_max` | Exact `[numerator, denominator]`; never a float, so the verdict stays in integer arithmetic. |
| `target.comparison` | `"strict"` (default) requires an open fraction below the cap. `"inclusive"` also accepts equality. |
| `footprints` | `id -> {kind, width_nm, height_nm}`, the declared physical leaf rectangles. IDs preserve leading zeroes. Search also accepts an ordered `orientations` list per footprint, and [variants](variants/README.md): further rectangles, each with the layout that realizes it. A group may declare `flexible: true`. |
| `routing` | Optional [routing space](space/README.md) (#10004): `channels[]` (`{name, between, clearance_nm}`) two footprints keep between them, `corridors_nm` (named `[x0, y0, x1, y1]`, as `regions_nm`) no footprint may cover, and `access_nm`, the depth of the access window of every port that declares `access_sides`. |
| `connectivity` | Optional [routed-candidates flow](routed-candidates/README.md) (#10005): `[{net, pins: [{block, port}]}]`, the connections to route, as `klt gen-compose` `connectivity[]` names them. |
| `router` | The `klt gen-compose` `routing` object the candidates are routed with: `{layer_role, width_um}`. |
| `checks` | The project checks on the routed stream: `drc` `{deck, top?}`, `lvs` `{deck, reference, top?}`. |

A declared footprint is one axis-aligned rectangle. A complete hard macro --
a MIM macro included -- is one footprint whatever its internal hierarchy:
the declaration is the boundary. `klt economy --attribute`'s wrapper
expansion (`src/klayout_tools/economy_leaves.py`) is a heuristic for
*finding* leaves and cannot tell a hard macro from a wrapper, so it is never
applied here.

A footprint may also offer [variants](variants/README.md) (#9395): further
rectangles its author realized, each with a layout reference, allowed
transforms, pin geometry and leaf occupancy. The parent search then selects
one variant per child alongside placement, and the same verifier judges the
result. A footprint without variants is one fixed rectangle, so a matched
group stays atomic unless its author supplies alternatives. A group marked
`flexible` is placed and judged by the leaves of the rectangle it takes
(#9985): its neighbours may interlock with it, and a group's alternatives
may trade leaves with another flexible group as long as the flexible groups
together retain the leaf counts of their default rectangles. Every rectangle a
flexible group may take needs `leaves`, and a group that is not flexible
stays one rectangle. In a case with flexible groups, each sealed alternative
retains its group's default leaf IDs, including when it omits leaf geometry.
Two further optional fields serve the replay of a selection: `pins[]` names the parent's
top-level pins as `klt gen-compose` `pins[]` does (`{net, block, port}`,
every port declared by every variant of its block), and `pdk` is the
`{variant, root}` object the replay request carries. A port's optional
`access_sides` names the sides of its rectangle, in the rectangle's own
frame, a router may reach it from; the verifier reads the window under the
rectangle's first orientation, as it reads a leaf.

## Placement CSV

Use UTF-8 CSV with the header `id,x_nm,y_nm,width_nm,height_nm` and one row
per footprint giving its absolute lower-left corner in top coordinates.
Placement is by translation alone. The declaration decides every rectangle,
and a row's `width_nm` and `height_nm` only have to agree with the footprint's
own or one of its declared variants. Swapped sides are reported as a quarter
turn, any other disagreement as a resized footprint.

An optional last column, `variant`, names the rectangle its row places; the
search writes it when a placed footprint has multiple declared rectangles
of the selected size. A named row must
carry that rectangle's size. A row without the column takes the first
declared rectangle of its size.

## Result

One flat JSON object, indented, with a trailing newline -- the success shape
of [`docs/json-contract.md`](../../docs/json-contract.md). The standalone
verifier produces this output for a single placement.

```json
{
  "schema_version": 1,
  "case_id": "gf180-cryo-char-4um",
  "geometry_legal": true,
  "violations": [],
  "bbox_nm": [490000, 3438000, 3362800, 4660000],
  "occupied_area_nm2": 3406814400000,
  "enclosing_area_nm2": 3510561600000,
  "open_area_nm2": 103747200000,
  "open_fraction": 0.029552878377066508,
  "target_met": true
}
```

| Field | Meaning |
|-------|---------|
| `geometry_legal` | `violations` is empty. |
| `violations` | Every failed check, in the kind order of the table below, then by footprint ID. |
| `bbox_nm` | Tight box of the placed rectangles, or `null` when nothing is placed. |
| `occupied_area_nm2` | Union of the placed rectangles: an overlap is counted once. A flexible group contributes its leaves. |
| `enclosing_area_nm2` | Area of `bbox_nm`. |
| `open_area_nm2` | `enclosing_area_nm2 - occupied_area_nm2`. |
| `open_fraction` | `open_area_nm2 / enclosing_area_nm2`, or `null` when the box is empty. |
| `target_met` | `denominator * open < numerator * enclosing`, and false for every illegal placement. |

Every violation carries `kind` and `ids`, the affected footprint IDs as
strings:

| `kind` | Extra fields | Meaning |
|--------|--------------|---------|
| `unknown_footprint` | | A row whose ID the case does not declare. |
| `duplicate_footprint` | `count` | Several rows for one declared ID; the first is scored. |
| `missing_footprint` | | A declared ID with no row. |
| `unknown_variant` | `variant` | The row names a rectangle its footprint does not declare. |
| `orientation_changed` | `declared_nm`, `placed_nm` | The row transposes the sides of its named rectangle, or transposes the default when no declared size matches an unnamed row. |
| `dimension_mismatch` | `declared_nm`, `placed_nm` | Any other `[width, height]` that the rectangle the row places does not have. |
| `duplicate_leaf` | `leaf` | The selected rectangles hold an extra copy of the leaf, or a sealed group gained it. |
| `missing_leaf` | `leaf` | The selected rectangles hold too few copies of the leaf, or a sealed group lost it. |
| `clearance` | `measured_nm`, `required_nm`, `leaves` | The ID pair is closer than `clearance_nm`. `leaves` names the two rectangles when either is a flexible group's leaf. |
| `core_containment` | `measured_nm`, `required_nm`, `leaf` | Outside the core; `measured_nm` is the smallest margin to a core edge, negative when it escapes, `required_nm` is `0`. |
| `reserved_region` | `region`, `measured_nm`, `required_nm`, `leaf` | Closer than `clearance_nm` to that reserved region. |
| `channel` | `channel`, `measured_nm`, `required_nm`, `leaves` | The two footprints of a declared channel are closer than the channel's `clearance_nm`. |
| `reserved_corridor` | `corridor`, `measured_nm`, `required_nm`, `leaf` | Covers that reserved corridor; touching it is clear, so `required_nm` is `0`. |
| `pin_access` | `port`, `sides` | No permitted side of that pin has an open access window; `sides` are the sides as placed. |
| `fixed_position` | | A footprint moved from its required lower-left corner. |
| `aspect_ratio` | | The tight enclosure falls outside the width-to-height range. |

Inventory violations name the affected leaf. Geometry violations identify the
leaves involved when a flexible group's rectangle is at fault. A group's own
leaves are its author's arrangement and are never compared with one another.

An invalid routing declaration gives no verdict: the verifier exits `2` with
`invalid_routing`, and a port naming no side or a repeated one with
`invalid_ports`. [Routing space](space/README.md) gives the units and the
transform of every window.

For two rectangles the measured gap is
`max(a.x0 - b.x1, b.x0 - a.x1, a.y0 - b.y1, b.y0 - a.y1)`: positive when
they clear each other on some axis, negative when they overlap on both.

The negative control from the issue -- ID `18` moved from `x = 786000` to
`x = 785999`, nothing else -- exits `1` with exactly:

```json
[{"kind": "clearance", "ids": ["00", "18"], "measured_nm": 3999, "required_nm": 4000}]
```

## The GF180 case and its source revision

`gf180-case.json` was extracted from the pinned public floorplan
[`layout/selection/routing.json`][pin] of
[2AMLogic/gf180-cryo-char](https://github.com/2AMLogic/gf180-cryo-char) at
commit `13d942fc0f37e44a5fb9cd2ead4b1455cbcbbc2b`
(sha256 `148579e859aa5b22c66b9ecf53fb60e5af4d9cd0506d464b5a03b063921a4ea0`):

| Manifest field | Floorplan path | Count |
|----------------|----------------|-------|
| `core_nm` | `floorplan.core_nm` | 1 |
| `regions_nm` | `floorplan.regions_nm` (`decoder`, `oscillator`) | 2 |
| bank footprints `width_nm`, `height_nm` | `floorplan.banks[id].w`, `floorplan.banks[id].h` | 29 |
| MIM footprints `width_nm`, `height_nm` | `floorplan.mim[id].size_nm` | 4 |

`gf180-placement.csv` is the candidate placement published in issue #8889
and supplies positions only; its 33 IDs and dimensions match the pinned
declaration. Re-derive the manifest with:

```
curl -sSL -o routing.json \
  https://raw.githubusercontent.com/2AMLogic/gf180-cryo-char/13d942fc0f37e44a5fb9cd2ead4b1455cbcbbc2b/layout/selection/routing.json
sha256sum routing.json   # must equal source.sha256
python3 -c 'import json; f = json.load(open("routing.json"))["floorplan"]; \
  print(f["core_nm"], f["regions_nm"]); \
  print({k: (v["w"], v["h"]) for k, v in f["banks"].items()}); \
  print({k: v["size_nm"] for k, v in f["mim"].items()})'
```

Replaying the witness reproduces the issue's figures: 528 unordered pairs,
all at least 4,000 nm apart (64 sit exactly on the threshold, so equality
has to pass); occupied 3,406,814,400,000 nm², enclosing 3,510,561,600,000
nm², so 2.955288% open, strictly below 3%.

[pin]: https://github.com/2AMLogic/gf180-cryo-char/blob/13d942fc0f37e44a5fb9cd2ead4b1455cbcbbc2b/layout/selection/routing.json

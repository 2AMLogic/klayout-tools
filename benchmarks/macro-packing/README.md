# Macro-packing benchmark

Offline verification of a saved macro placement: is it legal, and is the
open area of its leaf footprints strictly below the target? The first case
replays the GF180 cryogenic characterization chip's 4 µm placement (issue
#8889). It applies to the supplied geometry only -- running placement
engines is tracked in #8893. The [held-out routed benchmark](routed/README.md)
records placement, physical routing and required checks on its frozen corpus.

```
benchmarks/macro-packing/
  README.md             # this file
  gf180-case.json       # source-pinned case manifest
  gf180-placement.csv   # the saved 4 µm witness placement
```

## Invocation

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
| `core_nm` | `[x0, y0, x1, y1]` rectangle every footprint must lie in. |
| `regions_nm` | Reserved rectangles by name; optional. A footprint keeps `clearance_nm` from each, exactly as from another footprint. |
| `clearance_nm` | Minimum axis-aligned gap between every pair of footprints and from a reserved region. Equality passes. |
| `target.open_fraction_max` | Exact `[numerator, denominator]`; never a float, so the verdict stays in integer arithmetic. |
| `target.comparison` | `"strict"` (the default and only supported value): the open fraction must be *below* the cap. |
| `footprints` | `id -> {kind, width_nm, height_nm}`, the declared physical leaf rectangles. An ID is a string; leading zeroes are significant. |

A declared footprint is one axis-aligned rectangle. A complete hard macro --
a MIM macro included -- is one footprint whatever its internal hierarchy:
the declaration is the boundary. `klt economy --attribute`'s wrapper
expansion (`src/klayout_tools/economy_leaves.py`) is a heuristic for
*finding* leaves and cannot tell a hard macro from a wrapper, so it is never
applied here.

## Placement CSV

Use UTF-8 CSV with the header `id,x_nm,y_nm,width_nm,height_nm` and one row
per footprint giving its absolute lower-left corner in top coordinates.
Placement is by translation alone. The declaration decides every rectangle,
and a row's `width_nm` and `height_nm` only have to agree with it. Swapped
sides are reported as a quarter turn, any other disagreement as a resized footprint.

## Result

One flat JSON object, indented, with a trailing newline -- the success shape
of [`docs/json-contract.md`](../../docs/json-contract.md). The benchmark
script owns this output; `klt`'s own contract keeps governing `klt` verbs.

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
| `occupied_area_nm2` | Union of the placed rectangles: an overlap is counted once. |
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
| `orientation_changed` | `declared_nm`, `placed_nm` | The row's sides are the declared ones transposed. |
| `dimension_mismatch` | `declared_nm`, `placed_nm` | Any other `[width, height]` disagreement. |
| `clearance` | `measured_nm`, `required_nm` | The ID pair is closer than `clearance_nm`. |
| `core_containment` | `measured_nm`, `required_nm` | Outside the core; `measured_nm` is the smallest margin to a core edge, negative when it escapes, `required_nm` is `0`. |
| `reserved_region` | `region`, `measured_nm`, `required_nm` | Closer than `clearance_nm` to that reserved region. |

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

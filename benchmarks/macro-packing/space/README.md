# Modelling routing space and pin access

Phase 4 of Epic #8890, first increment (#10004). A case declares the space a
router needs -- a channel between two footprints, reserved corridors and the
sides a pin may be reached from -- and the verifier, the placer and the slide
all keep it. The second increment routes the candidates this one exposes.

## The fixture

A 40 × 30 nm core with 1 nm clearance and a target of 50% open area holds a
fixed `pad`, a `dig` block, an `ana` block with one pin and two caps, `pa`
and `pb`. [Case](dense-case.json)

| Declaration | Value | Meaning |
|---|---|---|
| `routing.access_nm` | 3 | Depth of a pin's access window. |
| `routing.corridors_nm.stripe` | `[0, 4, 4, 30]` | The pad's breakout stripe up the left edge: no footprint may cover it. |
| `routing.channels[]` `bus` | `pa`–`pb`, 6 nm | The caps keep 6 nm between them for their bus. |
| `ana.ports[].access_sides` | `["bottom"]` | `out` may be reached from below. |

`ana` also offers `up`: the same 10 × 10 nm rectangle and the same pin,
placed `mirror_y`, which turns the pin to the top.

[dense-placement.csv](dense-placement.csv) is the dense arrangement: `dig`
and `ana` stacked across the stripe, `dig` under `ana`'s pin and the caps
1 nm apart. In a 17 × 26 nm box, 34.84% open, it is legal where nothing is
declared. Under the declaration the verifier exits `1` with:

```json
[
  {"kind": "channel", "ids": ["pa", "pb"], "measured_nm": 1, "required_nm": 6, "channel": "bus"},
  {"kind": "reserved_corridor", "ids": ["ana"], "measured_nm": -4, "required_nm": 0, "corridor": "stripe"},
  {"kind": "reserved_corridor", "ids": ["dig"], "measured_nm": -4, "required_nm": 0, "corridor": "stripe"},
  {"kind": "pin_access", "ids": ["ana"], "port": "out", "sides": ["bottom"]}
]
```

Each rule answers for itself: keep one of the three declarations and only
its violation remains. With `ana` naming `up` the same rows lose their
`pin_access`, since the pin now faces the free space above; with `dig` set
over `ana` instead, the default pin is reachable and `up` is not, reported
as `sides: ["top"]`.

## Recorded runs

Seed 9278 and 64 attempts, the CLI defaults for a fixture of this size.

| Declaration | `ana` | Enclosure (nm) | Open area | Target | Attempts to best |
|---|---|---:|---:|:---:|---:|
| None | `default` | 40 × 10 | 28.00% | Hit | 1 |
| As declared | `up` | 22 × 21 | 37.66% | Hit | 51 |

Searched without the declaration, the case packs into one row along the
bottom edge: `ana`'s pin faces the core edge and the caps sit 1 nm apart, so
the declaration rejects that placement. Searched under it, the free-space
placer keeps `dig` right of the stripe and the caps 6 nm apart, and the
search selects `up`, the rectangle whose placed pin has room above it. The
best placement came on the 19th attempt of the second assignment
(32 + 19 = 51).

The search reports eight distinct legal candidates, a target hit first:

| Attempts | `ana` | Enclosure (nm) | Open area | Target |
|---:|---|---:|---:|:---:|
| 51 | `up` | 22 × 21 | 37.66% | Hit |
| 64 | `up` | 22 × 21 | 37.66% | Hit |
| 39 | `up` | 23 × 21 | 40.37% | Hit |
| 46 | `up` | 23 × 21 | 40.37% | Hit |
| 5 | `default` | 21 × 26 | 47.25% | Hit |
| 14 | `default` | 21 × 26 | 47.25% | Hit |
| 28 | `default` | 21 × 26 | 47.25% | Hit |
| 29 | `default` | 21 × 26 | 47.25% | Hit |

A search that exhausts its budget without a legal placement, or one an area
proof rules out, reports none.

## Run and replay

From the repository root:

```sh
d=benchmarks/macro-packing/space
python3 scripts/verify_macro_packing.py "$d/dense-case.json" "$d/dense-placement.csv"
uv run --frozen python scripts/search_macro_packing.py "$d/dense-case.json" \
    --work-limit 64 --csv legal.csv > search.json
python3 scripts/verify_macro_packing.py "$d/dense-case.json" legal.csv
```

The tests read every candidate back from its own explicit coordinates and
rectangle names and re-verify it, never from the search's report.

## Rules

All lengths are integer nanometres in the case's frame.

- **Channel.** `routing.channels[]` is `{name, between: [a, b],
  clearance_nm}`. The two footprints must be at least `clearance_nm` apart
  on one axis, exactly as `clearance_nm` judges every pair; a violation is
  `channel` with `measured_nm`, `required_nm` and `channel`.
- **Corridor.** `routing.corridors_nm` maps names to `[x0, y0, x1, y1]`, as
  `regions_nm` does. No occupied rectangle may overlap one; touching it is
  clear, so a footprint may sit right against a rail. A corridor must lie in
  the core when the case has one and off every reserved region, or the
  verifier exits `2` with `invalid_routing`. Its area joins the area proof.
- **Pin access.** A port may declare `access_sides`, a subset of `left`,
  `right`, `bottom`, `top`, in the rectangle's own frame; the case then needs
  a positive `routing.access_nm` even if only a named variant declares sides.
  Every orientation listed for that rectangle must be one of `none`,
  `mirror_x`, `mirror_y`, or `rotate_180`. On each permitted side the pin
  has a window `access_nm` deep and `2 × access_nm` wide, centred on the pin
  and outside the rectangle. The first orientation moves the window as it
  moves a leaf and renames its side: `mirror_x` and `rotate_180` swap left and
  right, `mirror_y` and `rotate_180` swap bottom and top. The pin is
  reachable when one permitted side's window lies inside the core, if the
  case has one, and no rectangle of another footprint and no reserved region
  overlaps it. A corridor is routing space and never closes a window, and
  without a core a window is not bounded. Otherwise the violation is
  `pin_access`, naming the `port` and its placed `sides`.

The placer reserves occupied rectangles and corridors in free space and
holds a channel's partner at the channel's clearance on every side. A pin
keeps its permitted sides as alternatives, and the placement may anchor to
an edge of a window or a rectangle. A new footprint must leave at least one
reachable side of every placed pin. Windows may overlap other windows,
clearance bands and corridors. The slide chooses a reachable side per pin
that allows the translation while preserving access. An outline-free
search includes declared channel widths and access depths in its trial
frames. A case that declares none of this retains its previous placement
behavior.

## Candidates

Beside its best placement the search reports `candidates`, at most
`MAX_CANDIDATES` = 8 and fewer with `--candidates N`: the reported placement
first, then the next best distinct legal ones, a target hit before a denser
miss. Two candidates at the same coordinates are distinct when their
variant selections differ. Each carries `attempts_to_best`, the `variants` it selected, its
`orientations` and explicit `placement`, the geometry `verification` and the
transformed `pins`. The search keeps a placement only when its bounding-box
origins and transformed top-level pin coordinates round-trip from the reported
micrometres to the exact integer nanometres. Nothing is routed: `outcome` stays `verified_geometry`,
and a routed verdict is the second increment's to add.

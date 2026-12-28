# Physical variants through the floorplan hierarchy

Phase 2 of Epic #8890 (#9395). A child declares several realizable
rectangles; the parent picks the one that makes its own box smaller, then
replays the choice through explicit compose placement.

## The fixture

A matched pair and a pad macro share a 100 × 100 nm core with 10 nm
clearance. The pair's default rectangle stacks its two leaves, 20 × 50 nm.
Its author also supplies a `wide` variant that sets them side by side,
50 × 20 nm, in a second cell. The pad is 80 × 20 nm and has no variants.
Both children declare their pins, and the case names four of them as the
parent's top-level pins. [Case](case.json) · [Layouts](variants.gds) ·
[Generator](make_variants.py)

| Rectangles | Enclosure (nm²) | Open area | Outcome |
|---|---:|---:|---|
| Default only | 80 × 80 = 6,400 | 59.375% | `budget_exhausted`, misses the 50% target |
| `pair` at `wide` | 80 × 50 = 4,000 | 35% | `verified_geometry` |

With only the default rectangles, the best legal placement misses the
target. A search limited to them is the first row: remove `variants` from
the case to reproduce it.

## Run and replay

```sh
d=benchmarks/macro-packing/variants
uv run --frozen python scripts/search_macro_packing.py "$d/case.json" \
    --work-limit 64 --csv wide.csv --compose-request request.json > search.json
python3 scripts/verify_macro_packing.py "$d/case.json" wide.csv
klt gen-compose request.json --format json > compose.json
```

The search records the selected variant per child under `variants`, each
top-level pin's composed position under `pins`, and the usual explicit
`placement` and `orientations`. `--compose-request` writes a `klt
gen-compose` request with the selected layout per child, its ports in the
cell's own frame, the case's `pins[]` and the same placement. Its output
stream lands beside the request file (`request.gds`). A manifest may carry a
`pdk` object for the request; without one, compose resolves a PDK its own
way. A relative `gds_path` resolves against the manifest's directory.

Every selected variant must declare a `layout` to build the request, and
each referenced cell must measure its declared rectangle. The replay places
each child's bounding-box corner on the search's target whatever the cell's
own origin, so the instance translation, the transformed ports and the
written labels agree with the selection. The tests recompute all three from
the stream and the manifest, not from the search's report.

## How the search chooses

Each assignment of one variant per child is a Phase 1 case with fixed
rectangles. The search visits every assignment, all-default first, and gives
each an equal share of `--work-limit` and its own seed. A supplied `--initial`
seeds the assignment whose rectangles it carries. If even the smallest
variant of each footprint would exceed the core area in total, the search
reports `proven_infeasible`. It also reports this outcome when every
leaf-conserving assignment separately exceeds the core area.
Otherwise the best result wins, and one that meets the target
outranks a smaller box that misses it, since variants occupy different
areas. The outcome is then that result's own, `verified_geometry` or
`budget_exhausted`, as in Phase 1. A case without variants is one assignment
and searches exactly as before. More than 256 assignments are refused.

The verifier accepts a row at any rectangle its footprint declares and
scores that rectangle. A matched group without variants is therefore never
reshaped: a row at any other size is `orientation_changed` or
`dimension_mismatch`, and the search only ever places declared rectangles.

## Manifest additions

A footprint's own entry is its `default` variant. The same optional keys
describe it and each entry of its `variants[]` list; a variant also needs
`name` (not `default`), `width_nm` and `height_nm`.

| Field | Meaning |
|---|---|
| `orientations` | Allowed `klt gen-compose` transforms, first choice placed. |
| `layout` | The `blocks[].cell` reference `{gds_path, cell_name}` that realizes the rectangle. |
| `ports` | `{name, x_nm, y_nm, layer, direction_deg?, width_um?, access_sides?}` in nm from the rectangle's lower left, on or inside it. `access_sides` names the sides a router may reach the pin from ([routing space](../space/README.md)). |
| `leaves` | `{id, rect_nm}` rectangles the variant's leaves occupy, inside it. |

A `pins[]` port must be declared by every variant of its block, so a saved
request is always complete. Invalid declarations give no verdict: the
verifier exits `2` with `invalid_variants`, `invalid_ports`, `invalid_leaves`,
`invalid_layout`, `invalid_pins` or `invalid_pdk`.

A pin CSV (`--pins`) describes the declared rectangles' offsets and is
refused for a case with variants.

The witness CSV uses five columns when each row's size identifies its
rectangle, as it does for the pair and pad in this fixture. If a selected
size matches multiple rectangles of one footprint, the search adds a sixth
`variant` column naming the selection for every row. The verifier matches
each name exactly, including any surrounding spaces. A group declared
`flexible` is placed and judged by the leaves of that selection.
[Flexible group boundaries](../interlock/README.md)

# Flat search on the 45-macro CryoChar carriers

Both populations use a 2,886.8 × 2,760 µm core, the extent of the integrated
carrier placement, and 4 µm pairwise clearance. Every instance retains its
original orientation. The objective is the area of the tight rectangle
enclosing all 45 footprints. Physical-pin half-perimeter wirelength (HPWL)
breaks area ties. The revised population has a larger oscillator bank.

## Recorded runs

Starting from the published layouts, MaxRects reached 2.89858% open area on
the original carrier and 2.94888% on the revised carrier. The same search
also recovered those coordinates when each starting x and y coordinate was
multiplied by 1.05 and rounded down to integer nm. These expanded placements
started at 11.37730% and 11.37204% open area and preserve the operator's
relative block arrangement. Starting from the column placer alone exhausted
the budget above 3% on both cases. [Measured rows and placement digests](results.json)

| Population | Engine | Starting placement | Enclosure (µm) | Open area | HPWL (m) | Time (s) |
|---|---|---|---:|---:|---:|---:|
| Original | MaxRects | Column | 1,834.60 × 2,276.36 | 5.39524% | 1.69816 | 13.53 |
| Original | MaxRects | Witness | 1,591.80 × 2,556.12 | 2.89858% | 1.59978 | 11.27 |
| Original | MaxRects | Expanded witness | 1,591.80 × 2,556.12 | 2.89858% | 1.59978 | 13.55 |
| Original | Pair exchange | Witness | 1,591.98 × 2,556.12 | 2.90956% | 1.60480 | 2.57 |
| Revised | MaxRects | Column | 1,884.00 × 2,237.80 | 5.11313% | 1.55223 | 10.77 |
| Revised | MaxRects | Witness | 1,591.80 × 2,589.52 | 2.94888% | 1.86975 | 10.79 |
| Revised | MaxRects | Expanded witness | 1,591.80 × 2,589.52 | 2.94888% | 1.86975 | 10.90 |
| Revised | Pair exchange | Witness | 1,591.80 × 2,589.52 | 2.94888% | 1.87299 | 2.24 |

The raw column seeds extended beyond the core and measured 5.46077 m and
4.11190 m HPWL respectively. Each result CSV passed the independent verifier
on all 990 pairs. Replaying the two witness-seeded outputs through explicit
compose and reading back the GDS reproduced all 45 instance translations,
orientations and footprint boxes per stream.
[Carrier output](carrier-result.csv) · [Revised output](isolated-ring-result.csv)

## Search and replay

Run from the repository root. The search counts attempts independently of
elapsed time. The benchmark uses seed 9278 and 2,048 attempts per search,
plus evaluation of its input placement at trial zero. The runtime includes
constructing or reading that placement, the search and candidate verification.
The reference rows use zero search attempts.

```sh
d=benchmarks/macro-packing/cryochar
uv run --frozen python scripts/benchmark_macro_packing.py --floorplan \
    --seed 9278 --work-limit 2048 > "$d/results.json"
uv run --frozen python scripts/search_macro_packing.py "$d/carrier-case.json" \
    --initial "$d/carrier-placement.csv" --pins "$d/core-pins.csv" \
    --seed 9278 --work-limit 2048 --csv carrier.csv > search.json
python3 scripts/verify_macro_packing.py "$d/carrier-case.json" carrier.csv
cmp carrier.csv "$d/carrier-result.csv"
```

Omit `--initial` to start from compact column placement. MaxRects alternates
fresh placement orders and bin widths with repacking subsets of its best
legal placement and sliding blocks toward the nearest blocking edge.
The non-slicing `--engine pair_exchange` comparison exchanges the sites of
two movable instances per attempt. Both engines score candidates with the
same independent checker.

A `verified_geometry` outcome means a legal placement attained the open-area
target. A `budget_exhausted` run returns the best legal placement it found,
or a null placement if all attempts failed. A `proven_infeasible` result
includes its geometric proof. The current proof compares total footprint area
with the hard core area. A seed outside the outline still supplies a spatial
order for the first MaxRects construction.

Copy the output's `placement` object into the compose request and assign
each block its `orientations[id]`. The explicit `target_bbox_um` coordinates
place the oriented footprint's lower-left corner even if the cell origin is
offset. A case may list `none`, `mirror_x`, `mirror_y` and `rotate_180` in
preference order per footprint. These compose orientations preserve rectangle
dimensions, so the search takes the first listed choice. For aspect-only
cases the verifier checks the tight box's width/height ratio and the search
uses finite trial bins around the fixed instances and keepouts.
[Case format](../README.md#case-manifest) · [Explicit compose placement](../../../docs/cli/gen-compose.md)

## Source and pin data

The two input CSVs preserve the upstream bytes. Each manifest records the
source path, full commit and SHA-256. The footprints are the bounds of the
whole hard macros. [Carrier source](https://github.com/2AMLogic/gf180-cryo-char/blob/e09232b/flow/shuttle-stream/device-carrier/packed-footprints.csv) · [Revised source](https://github.com/2AMLogic/gf180-cryo-char/tree/c9356d2/flow/shuttle-stream/isolated-ring)

`core-pins.csv` stores each terminal's original-orientation offset in nm
from its macro's drawn lower-left corner. The 1,363 regular core-only nets
contain 3,472 terminal occurrences. The extractor joins the input DEF's
component and net sections to GDS text on the five pin layers, using the
upstream contact mapping for the eleven specimen banks. The revised bank
keeps the signal socket at the same coordinates. Package and supply nets
are excluded. [Pin measurement method](https://github.com/2AMLogic/gf180-cryo-char/blob/97ebb91/flow/shuttle-stream/packing_wirelength.py) · [Revised socket](https://github.com/2AMLogic/gf180-cryo-char/blob/c9356d2/flow/shuttle-stream/integrate_ring_return.py)

To reproduce the pin extract, point `cryo` at a checkout of
`2AMLogic/gf180-cryo-char` at `97ebb9180c264c61c108b901baa0f71d5ee7f247`.
The checkout supplies the DEF, source masters and readers.

```sh
d=benchmarks/macro-packing/cryochar
PYTHONPATH="$cryo:$cryo/flow/shuttle-stream" uv run --frozen python \
    "$d/extract_pins.py" "$cryo" > core-pins.csv
cmp core-pins.csv "$d/core-pins.csv"
```

The extracted offsets reproduce 2,379,886,575 nm on the integrated placement,
1,654,966,875 nm on the original witness, 1,558,785,125 nm on the upstream
wirelength-refined placement and 1,872,993,615 nm on the revised witness.
[Original reference scores](https://github.com/2AMLogic/gf180-cryo-char/blob/97ebb91/flow/shuttle-stream/device-carrier/packing-wirelength.json) · [Revised reference score](https://github.com/2AMLogic/gf180-cryo-char/blob/c9356d2/flow/shuttle-stream/isolated-ring/packing.json)

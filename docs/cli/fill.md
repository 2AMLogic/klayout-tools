# `klt fill`

Insert density **fill** shapes on a PDK's fill layers (sky130, gf180mcu), with
a built-in [IHP preset](#ihp-presets), or on the layers a rules file maps for any
other process. Writes a new layout; the input is never modified.

```
klt fill <file> (--pdk sky130|gf180mcu --layers <json> |
                 --pdk ihp-sg13g2|ihp-sg13cmos5l | --rules <rules.json>)
          (--boundary prBoundary | --extent x0,y0,x1,y1) -o <out>
          [--exclude <json>] [--target-density f] [--window um] [--fill-size um]
          [--fill-gap um] [--top <cell>] [--format text|json]
```

Exactly one of `--pdk` and `--rules` is required.

`<file>` is a GDSII or OASIS stream. A [Magic layout](rescale.md#magic-input)
is refused, as it is in every verb.

## Built-in PDK

sky130 and gf180mcu. The IHP variants have [their own section](#ihp-presets).

```
klt fill <file> --pdk sky130|gf180mcu --layers <json> (--boundary prBoundary | --extent x0,y0,x1,y1)
         --spacing <um> -o <out> [--exclude <json>] [--target-density f] [--window um]
         [--fill-size um] [--fill-gap um] [--top <cell>] [--format text|json]
```

- `--layers` -- drawing layers to fill, as `[[layer, datatype], ...]` (file or
  inline). Each maps to the PDK's fill layer: sky130 `li1`..`met5`
  (67..72/20) -> `li1fill` 56/28, `m1fill` 36/28, `m2fill` 41/28, `m3fill`
  34/28, `m4fill` 51/28, `m5fill` 59/28; gf180mcu `COMP`, `Poly2`,
  `Metal1`..`Metal5`, `MetalTop` (datatype 0) -> `<Layer>_Dummy` (datatype 4,
  per the PDK's `gf180mcu.lyp`). A layer with no table entry exits `1`.
- `--boundary prBoundary` fills inside the top cell's `235/4` shapes;
  `--extent` gives an explicit box in micrometres. Exactly one is required.
- `--exclude` -- boxes `[[x0,y0,x1,y1],...]` (um) fill never enters. On
  gf180mcu the `NDMY` (111/5) and `PMNDMY` (152/5) markers are excluded too.
- `--spacing` -- **required**. Fill-to-drawing spacing in um, applied to the
  layer's drawn shapes (flattened) and to any fill already present. No PDK
  value is built in because none has a citable source in this repo.
- `--fill-size` (default 1 um) and `--fill-gap` (default `--spacing`) set the
  fill square and the gap between squares.
- `--target-density` -- stop filling each window once it reaches this
  density. Omitted: fill every free tile. `--window` (default 100 um) is the
  tiling used for both filling and the density figures.
- `-o`/`--output` -- **required**. Path of the layout to write. KLayout selects
  the output format from the name. GDSII (`.gds`) and OASIS (`.oas`) are
  recommended. [Magic output](#magic-output) is refused.

Fill goes into the top cell (`--top` if several).

`-o` must not be `<file>` or resolve to it: the same path, another spelling
(`./in.gds`), a symlink to it, a hard link to it, a name that differs only in
letter case on a file system that ignores case (the macOS default), a `~/`
path, and a `file:` URL such as `file:in.gds` are all refused. `klt fill`
writes a new layout and never modifies the input, so such a request exits `1`
with `--output must differ from the input: klt fill writes a new layout, it
never modifies the input` and the input keeps its bytes.

A hard link is refused as well, although replacing it would have left the
input untouched: both names are the same file, and `klt rescale` refuses it
too. The link itself is left alone, so it still names the unchanged input.

A separate output works as before under each of these spellings, including a
new file whose directory is spelled in other letter case.

An `-o` whose own name selects Magic output is refused first, with the
[Magic output](#magic-output) message, even when it is `<file>`.

## IHP presets

```
klt fill <file> --pdk ihp-sg13g2|ihp-sg13cmos5l (--boundary prBoundary | --extent x0,y0,x1,y1) -o <out>
         [--layers <json>] [--exclude <json>] [--window um] [--top <cell>] [--format text|json]
```

For IHP-Open-PDK, one command fills every routing metal with that layer's own
rules. No spacing, size or density value is needed:

```bash
klt fill routed.gds --pdk ihp-sg13g2 --boundary prBoundary -o filled.gds
```

| `--pdk` | Metals filled (GDS layer, fill on datatype 22) |
|---|---|
| `ihp-sg13g2` | Metal1 (8), Metal2 (10), Metal3 (30), Metal4 (50), Metal5 (67), TopMetal1 (126), TopMetal2 (134) |
| `ihp-sg13cmos5l` | Metal1 (8), Metal2 (10), Metal3 (30), Metal4 (50), TopMetal1 (126) |

`--layers` narrows the run to some of them. Naming a metal the variant does not
have (Metal5 or TopMetal2 on `ihp-sg13cmos5l`) exits `1` with the layer's
name. `--spacing`, `--fill-size`, `--fill-gap` and `--target-density` are
refused: for other values, write a [rules file](#rules-file).

### Values

From IHP-Open-PDK at commit `e73adb40`:
`<variant>/libs.tech/klayout/tech/drc/rule_decks/<process>_tech_default.json`
(keys such as `MFil_c`) and `<variant>/libs.doc/doc/` layout rules (ids such as
`MFil.c`). Lengths in um.

| | Metal1-5 | TopMetal1-2 | Rules |
|---|---|---|---|
| fill to drawn metal (datatype 0) | 0.42 | 3.0 | `MFil.c`, `TM1Fil.c`, `TM2Fil.c` |
| fill to existing and newly placed filler (datatype 22) | 0.6 | 3.0 | JSON `MFil_b` (the layout rules allow 0.42), `TM1Fil.b`, `TM2Fil.b` |
| fill rectangles `x, y`, in the order tried | 5x2, 2x5, 2x2, 1x1 | 5x10, 10x5, 5x5 | first: JSON `*_size_x`/`_y`; all within widths `MFil.a1`/`a2`, `TM*Fil.a`/`a1` |
| to `TRANS` (26/0) | 1.0 | 4.9 | `MFil.d`, `TM1Fil.d`, `TM2Fil.d` |
| global density, min / max | 0.35 / 0.60 | 0.25 / 0.70 | `M1.j`/`k`, `Mn.j`/`k`, `TM1.c`/`d`, `TM2.c`/`d` |

The `sg13cmos5l` layout rules list no `MFil.d` or `TM1Fil.d`; its JSON carries
the values, and the preset applies them to any `TRANS` shape.

Fill also stays out of these, with no added distance because the PDK gives
none: `NoMetFiller` (160/0), each layer's `nofill` (datatype 23) and `slit`
(24) shapes, and `IND` (27/0, "by default no filler generation" in the layout
rules).

### Boundary

`--boundary prBoundary` takes the `189/0` shapes (what the PDK's density deck
measures the chip by). Without any, it takes the `189/4` shapes **drawn in the
top cell itself**, which is where `klt place-and-route` streams out the die
area; the cell outlines the standard cells carry on `189/4` do not count.
`--extent` works as elsewhere.

### Density

Every density a preset enforces or reports, per window and global, counts
drawing and filler minus the layer's `slit` shapes. With
`--boundary prBoundary`, the global density numerator is that metal across the
selected top-cell hierarchy. Metal outside the boundary counts. The
denominator is the selected boundary's area. With `--extent`, both the
measurement and the placement are confined to the requested rectangle. A
boundary that has no area on the layout's database grid is refused.

1. Each `--window` (default 100 um) aims for its layer's minimum density.
   A tile must fit under both the window and whole-chip maximums.
2. If the global minimum is still unmet, the preset adds fill in windows with
   spare capacity under the same maximums. A blocked window can therefore
   miss its own goal while the chip meets the global rule.

New filler vertices lie on the 5 nm manufacturing grid (PDK rule
`geometry/3_1_offgrid.drc`). To reach narrow channels, the smallest rectangle
is also tried at half-pitch offsets in x, y and both, aligned to that grid.
All sites are checked for clearance before placement.

Each layer reports its global density before and after fill.

```json
"global_density": {"before": 0.093828, "after": 0.3503, "min": 0.35,
                   "max": 0.6, "min_reached": true, "max_exceeded": false}
```

`min_reached` and `max_exceeded` use the unrounded global density.
With a `189/0` chip boundary these are the PDK deck's metal density limits.
When using the `189/4` fallback or `--extent`, the deck can measure a
different area. In the absence of `189/0` it takes `EdgeSeal.boundary`
(`39/4`) or the full layout extent.

`misses` lists windows outside the layer's limits, including a window whose
goal the whole-chip maximum prevented it from reaching. Text output adds a
`global:` line per layer and `miss: <layer> global min|max` for a missed
global limit.

The rest of the report is that of a [rules file](#json) run, with `"pdk"` set
and no `rules` or `patterns` key.

### Limits of the presets

- **Not sign-off.** Run the PDK's `density.drc` and filler decks on the result.
  `klt drc --deck sg13g2` does not model the filler rules.
- **Metals only.** `Activ` and `GatPoly` fill are not added, so `density.drc`
  still reports their rules (for example `AFil.g`).
- A layer whose routing leaves too little room stays under the minimum, and
  says so in `global_density`.
- The PDK's local rule `MFil.h`/`k` (25%-75% over any 800 um window) is not
  checked as such. The default windows are stricter wherever they reach their
  goal; a window in `misses` is worth checking with the deck.
- The layout database unit must be able to represent the preset tile sizes
  on the manufacturing grid. A coarser database unit can increase the gap
  between new tiles to the next representable spacing.
- Fill is not timing- or coupling-aware, and no slits are added to wide drawn
  metal (`Slt.*`).
- Run time grows with the area and the number of layers: expect minutes for a
  block around 1 mm square. `--layers` fills some layers only.

## Rules file

```
klt fill <file> --rules <rules.json> (--boundary prBoundary | --extent x0,y0,x1,y1) -o <out>
         [--layers <json>] [--exclude <json>] [--window um] [--top <cell>] [--format text|json]
```

A process without a built-in table takes its layer map from a JSON file of
the user's: `layers` holds one entry per drawing layer, and `patterns` holds
units of shapes on several fill layers that are placed as one tile (see
[Patterns](#patterns)). A file can contain either array or both. No process data
is added to the repo, and the file's rules are the user's own: `klt fill`
applies them as given. A small file:

```json
{
  "layers": [
    {
      "layer": [10, 0],
      "fill_layer": [10, 4],
      "spacing_um": 0.05,
      "fill_size_um": [0.05, 0.30],
      "fill_gap_um": 0.05,
      "grid_um": [0.46, 0.35],
      "exclude_layers": [[90, 5], {"layer": [95, 5], "spacing_um": 0.5}],
      "spacing_to": {"20/0": 0.30},
      "min_density": 0.05,
      "max_density": 0.70
    }
  ]
}
```

| Key | Required | Meaning |
|---|---|---|
| `layer`, `fill_layer` | yes | `[layer, datatype]` of the drawing layer and of the layer its fill goes on; `fill_layer` may instead be a list of two pairs ([below](#two-fill-layers)) |
| `spacing_um` | yes | fill-to-drawing spacing, as `--spacing` |
| `fill_size_um` | yes | a number (both edges), `[width, length]`, or an ordered array of those, `[[w, l], ...]` (below) |
| `fill_gap_um` | no | a number, or `[gap_x, gap_y]`; default `spacing_um` |
| `grid_um` | no | `[x, y]` alignment pitch (below) |
| `exclude_layers` | no | keep-out marker layers, `[[layer, datatype], ...]`; fill never enters their shapes. An item may be `{"layer": [l, d], "spacing_um": f}` to keep fill `f` away as well |
| `spacing_to` | no | `{"layer/datatype": f}`, the distances to keep from neighbouring drawing layers (below) |
| `min_density`, `max_density` | no | density targets per window, each in `(0, 1]`, with minimum ≤ maximum |
| `min_window_um`, `min_step_um` | no | the minimum's window in um, and how far it moves between checks; default `--window`, unstepped ([below](#a-window-per-limit)) |
| `max_window_um`, `max_step_um` | no | the same for the maximum |
| `exempt_layers` | no | marker layers, `[[layer, datatype], ...]`; a window that touches their shapes is held to no limit ([below](#exempt-regions)) |
| `sum_min_density` | no | `{"layers": [[layer, datatype], ...], "min": f}`: a minimum on the summed density of those layers and this one ([below](#a-minimum-over-a-sum-of-layers)) |
| `enclosed_by` | no | groups of other layers' fill this entry's fill must lie inside, by a margin ([below](#enclosure)) |

- A size or a gap may be `[x, y]`, so the fill is a rectangle: a process with
  long, thin fill uses `[0.05, 0.30]` where a square would do.
- `fill_size_um` may list several rectangles instead, as
  `[[0.20, 2.0], [0.10, 0.5]]`. They are tried in the order written, so list
  the largest first: where a rectangle does not fit, the next one is used, so
  fill near dense design can be thinner or shorter than fill in open areas.
  A later rectangle keeps `fill_gap_um` from the fill already chosen on each
  axis and never overlaps it, shares the lattice origin, and counts toward the
  same `min_density` / `max_density` totals, and toward `sum_min_density`. Every
  listed rectangle must fit
  `grid_um` with its gap. One rectangle, however written, behaves as a single
  size does.
- Beside a sloped edge, a rectangle's clearance is decided exactly from the
  shapes as drawn: it does not cross the edge, and it keeps `spacing_um`, a
  marker's distance and a `spacing_to` distance by Euclidean measure. A
  sloped `prBoundary` holds every rectangle inside its drawn edges, with or
  without `--exclude` boxes. These checks apply to every listed size and
  to pattern members.
- `grid_um` puts the rectangles on a lattice counted from the layout origin:
  each sits at `i*x, j*y`, so it lines up with a regular gate or fin pattern.
  Each pitch must fit every listed rectangle plus its gap on that axis. The
  layout's database unit is applied to the pitch, the edge and the gap each on
  its own, and the rounded pitch must still be at least the rounded edge plus
  the rounded gap: a grid that loses the gap that way exits `1` and nothing is
  written. Without a grid the lattice starts at the lower-left corner of the
  free area (the bounding box of what the blockers, `--exclude` boxes,
  keep-out layers and `spacing_to` neighbours leave of the boundary), as
  the built-in fill's does. The spacing used to locate this origin is rounded
  to the nearest database unit. The full requested clearance applies at each
  site.
- Each fill destination belongs to a single `layers` entry or pattern level.
  Other entries and levels cannot name that destination as their
  `fill_layer`, `layer` or in `exclude_layers`, `exempt_layers` or
  `sum_min_density`. Each reads the input geometry,
  so sharing destinations could exceed a density limit or place fill too close
  to a shape added by another entry. Two references are allowed. A `layers`
  entry can name another `layers` entry's `fill_layer` in an
  [`enclosed_by`](#enclosure) group (not a pattern level's): that entry is
  filled first, so the fill it adds is seen. And `spacing_to` can name a fill
  layer whose owner also draws on it. An entry may name its own `fill_layer`
  (fill on the drawing layer itself).
- `--exclude` boxes and `--top` apply as above. `--layers` is optional here:
  it narrows the run to those drawing layers of the file, and a layer the
  file does not map exits `1`. Neighbour spacing still uses the whole file.
  With `enclosed_by`, the selection must also include every entry whose fill
  a selected entry must lie inside ([below](#enclosure)). A pattern is placed
  only when the filter names every drawing layer of its levels
  ([below](#patterns)).
- `--spacing`, `--fill-size`, `--fill-gap` and `--target-density` are refused
  with `--rules`: each would apply to every layer, where the file gives each
  layer its own. `--window` (default 100 um) stays a command-line value: it
  is the window of every limit the file does not give its own.

### Keep-out distances and neighbour spacing

Each distance is measured from the edges of the shapes it names. A fill
rectangle may sit exactly at the requested distance. Rectilinear shapes
have square-cornered keep-outs. A fractional spacing beside a horizontal
or vertical side requires the next whole database unit. Beside a sloped
edge the Euclidean clearance can fall between units. For example, a site
1.28 units from that edge can satisfy a spacing of 1.1 units.

- `spacing_um`: the entry's own drawing layer, and the fill already on its
  fill layer (on both, when it names [two](#two-fill-layers)).
- An `exclude_layers` marker: the marker's shapes, in any cell. A plain
  `[layer, datatype]` keeps fill out of them and no further, so fill may
  touch the marker; `{"layer": ..., "spacing_um": f}` keeps fill `f` away.
- A `spacing_to` neighbour: its drawn shapes; the fill on its fill layer
  (on both, when it names two), when the file has an entry for the
  neighbour; and the fill that entry received earlier in the same run. A
  neighbour without an entry counts its drawn shapes alone.

A pattern's levels take `exclude_layers` distances like an entry, and no
`spacing_to`. A `layers` entry's `spacing_to` naming a level's drawing layer
holds in both directions too: the level's fill keeps the distance from the
entry's shapes and fill, and the entry's fill keeps it from that layer's
drawn shapes and the fill already on the level's fill layer. The entry is
filled first, so the pattern sees the fill it added.

A `spacing_to` distance holds in both directions. When only one entry names
the other, the fill of both keeps the distance, whichever entry the file
lists first; when both name each other, the larger distance applies. A
`spacing_to` key may not be the entry's own `layer` (`spacing_um` is for
that). These distances only limit where fill goes: a neighbour's shapes are
not added to the entry's density, and a `min` or `max` miss still counts the
entry's own layers alone. Only
[`sum_min_density`](#a-minimum-over-a-sum-of-layers) adds other layers, the
ones it names.

### Two fill layers

A level whose fill is split over two masks names both destinations, as a
list of two pairs in place of the one:

```json
{
  "layers": [
    {
      "layer": [10, 0], "fill_layer": [[10, 4], [10, 5]],
      "spacing_um": 0.10,
      "fill_size_um": [1, 1],
      "fill_gap_um": 0.10,
      "grid_um": [1.10, 1.10]
    }
  ]
}
```

The entry uses one spacing and one gap. Each selected site produces one
shape on one of the two destinations. With a list of sizes, each size uses
its own column pitch (width plus gap, or the shared `grid_um` pitch) and
all sizes use the same origin:

- **Assignment.** The lattice columns alternate: an even column's rectangles
  go to the first destination, an odd column's to the second, counted from
  the lattice origin (the layout origin with `grid_um`, else the free area's
  lower-left corner). A site's destination follows from its position relative
  to that origin, so the same input gives the same split on every run, and a
  density limit that drops sites leaves the others where they were. With
  `grid_um` the origin is fixed, so an obstruction that removes sites leaves
  the others on their destinations too. Without it, an obstruction (drawing,
  existing fill, a keep-out layer, a `spacing_to` neighbour or `--exclude`)
  that moves the free area's lower-left corner moves the origin, and the
  sites that remain may move or
  change destination. Set `grid_um` where the assignment has to hold across
  such changes. If all selected sites lie in columns of the same parity, they
  go to the same destination. For example, if only column 3 has sites, all its
  shapes go to the second destination.
- **Spacing.** Blockers are the drawing layer and the fill already on
  **either** destination, each at `spacing_um`. `fill_gap_um` holds between
  every pair of new rectangles on the level, whichever destination each goes
  to, including pairs of different sizes. The rectangles on the two
  destinations never overlap, even with a zero gap.
- **Density.** Each window measures the union of the drawing layer and the
  fill of both destinations, before and after. A minimum stops filling, a
  maximum caps it and a miss is reported on that combined coverage, so fill
  already on the second destination counts toward the minimum, the maximum
  and a window already above its maximum.
- **Validation.** A list of two pairs is the only other form: one pair or
  three in the list exits `1`, and so does a pair named twice in one entry.
  Each destination obeys the rules-file ownership rule on its own.
- **Report.** `fill_layer` is the list of the two `"l/d"` names, in file
  order, `fill_shape_count` the number of new shapes on both together, and
  `fill_counts` the new shapes per destination, zero included; the counts
  sum to `fill_shape_count`. The text table names both destinations and,
  after the total, the count on each, in the same order.

### Enclosure

Each entry's fill lands on its own lattice, so by default nothing ties one
layer's fill to where another's landed. `enclosed_by` makes an entry's fill
follow another's: a fill rectangle is placed only where it lies inside every
group of the list, by that group's `margin_um`. A via-like layer whose fill
must sit under fill on the metal levels above and below it is written as:

```json
{
  "layer": [3, 0], "fill_layer": [3, 4], "spacing_um": 0.5,
  "fill_size_um": [0.3, 0.3], "fill_gap_um": 0.4, "grid_um": [0.7, 0.7],
  "enclosed_by": [
    {"fill_layer": [1, 4], "drawn_layers": [[1, 0]], "margin_um": 0.07},
    {"fill_layer": [2, 4], "margin_um": 0.07}
  ]
}
```

| Group key | Required | Meaning |
|---|---|---|
| `fill_layer` | yes | one `[layer, datatype]` pair that another entry names as its `fill_layer`: the fill already on it in the input and the fill that entry places on it in this run, together |
| `drawn_layers` | no | drawn layers `[[layer, datatype], ...]` whose shapes count with that fill |
| `margin_um` | yes | how far inside the group's union the rectangle must lie, `>= 0` |

- A group is the union of its fill layer's shapes and its drawn layers,
  merged first, so abutting pieces enclose together. A rectangle qualifies
  when it lies wholly inside the union, at least `margin_um` from the
  union's outline. The distance is Euclidean, on sloped edges and at inside
  corners alike, and is compared exactly: the margin is not rounded to
  database units, nor is a point where sloped edges of two shapes cross. A
  rectangle exactly at the margin is kept. If no rectangle can keep the
  margin, the dependent places no fill.
- Enclosure filters the sites of the entry's own lattice; it moves nothing.
  With a [list of sizes](#rules-file) it
  filters each size's sites in turn: the next size is used where the larger
  one is not enclosed, and only a rectangle that is kept reserves its gap. A
  group counts the fill of every size its producer placed.
  Spacing, `fill_gap_um`, `grid_um`, keep-outs, `--exclude` and the density
  limits all still apply. A rectangle refused by enclosure adds no density,
  so a window left below `min_density` is reported in `misses` as before.
- The fill run takes the first entry in file order whose enclosure producers
  have been filled, taking entries with a
  [summed minimum](#a-minimum-over-a-sum-of-layers) after the other ready
  ones. A `spacing_to` distance applies to new fill in this placement order.
  The report's rows follow the file order.
- `--layers` must include every entry a selected entry names; a selection
  that leaves one out exits `1` and writes nothing. A selection that leaves
  out the dependent fills the producer on its own, as any other entry.
- With [two fill layers](#two-fill-layers), a dependent's refused sites are
  dropped before the rest are shared out, so a kept site goes to the
  destination of its lattice column. A group naming a producer that has two
  takes only the destination it names, not the level's fill on both: two
  groups require a rectangle to lie inside each destination separately, and
  `drawn_layers` may not name the other one.

### Minimum and maximum density

With `min_density`, fill stops when the minimum is reached. With
`max_density`, each tile must fit under the cap in every held window it
overlaps. A tile that crosses a window edge counts its clipped area in
**every** window it overlaps, so a maximum is never exceeded by added fill,
whatever the tile size. A window already above the cap from its drawn shapes
gets no additional fill and is reported. With no limits, every free tile is
used.

Drawn areas are taken from the shapes as drawn, without rounding to database
units: half a square unit of a sloped shape counts, and overlapping shapes,
window sides and a sloped boundary cut it exactly where they cross. After
filling, `misses` lists each window still below its minimum or above its
maximum, with the limit it missed and its density.

A pattern's levels take `min_density` / `max_density` only, and are always
checked over the `--window` tiling ([below](#patterns)).

### A window per limit

The two limits need not be checked over the same window: a process may ask
for 20 % in any 50 um window and for at most 60 % in any 20 um window, each
moved in steps. `min_window_um` / `max_window_um` set each limit's window and
`min_step_um` / `max_step_um` how far it moves between checks:

```json
{
  "layers": [
    {
      "layer": [2, 0],
      "fill_layer": [2, 4],
      "spacing_um": 0.10,
      "fill_size_um": [0.20, 2.00],
      "fill_gap_um": 0.20,
      "grid_um": [0.40, 2.20],
      "min_density": 0.20,
      "min_window_um": 50,
      "min_step_um": 10,
      "max_density": 0.60,
      "max_window_um": 20
    }
  ]
}
```

- A limit without its own window uses `--window`, and a window without a step
  does not move: its windows tile the boundary without overlapping, as
  before. The keys are additive, and a file without them behaves as it did.
- Windows are squares that start at the boundary's lower-left corner: one
  lies at `x0 + i*step, y0 + j*step` for every `i` and `j` from zero up. With
  a step below the window they overlap, and every one of them is checked. The
  last row and column overhang the boundary and are clipped to it, as
  `--window`'s own remainder windows are: a window that overhangs is checked
  over the part inside the boundary, so a 5 um sliver at the edge is held to
  the limits as a 5 um window.
- A step above its window would leave points that no window covers, and exits
  `1`: in the file, or at run time when the window is `--window`.
- A tile counts its clipped area in every window of every limit it lies in,
  the minimum's as much as the maximum's. It goes in only if no maximum
  window would be passed. With a minimum, the tile must also serve a
  window still below its target.
- `misses` is additive, one entry per window and limit it fails. Where the
  limits share their windows it follows the windows, a window's minimum
  before its maximum; a maximum with windows of its own follows, over those.
  In the text output every `miss:` line of an entry ends with the `window` size and
  `step` it was judged in, as applied: rounded to the layout's database
  unit. `window_um:` is still `--window`, the windows
  `density_before` / `density_after` are measured over: every window of that
  tiling, whatever windows the limits use.

### Exempt regions

`exclude_layers` keeps this entry's fill out of a marker's shapes.
`exempt_layers` is for the limits instead: a window that touches one of their
shapes is held to none of the entry's limits, its own minimum, its maximum
and its summed minimum, and is never listed as a miss. Fill may still go
there if the entry has only a maximum or if the tile also serves a minimum
in a window that is not exempt. Touching
means sharing any point, an area, an edge or a corner: a window that abuts
the marker is exempt. The entry needs a density limit for it.

The markers are read from the input. An entry may name its own `fill_layer`
here, and then fill that is already in the input exempts the windows it
touches, while the fill this run adds does not: a window still short after the
run is a miss, and a second run on that output finds it exempt.

### A minimum over a sum of layers

A level may need a minimum on two layers together. `sum_min_density` states
it on the entry that receives the extra fill:

```json
{
  "layers": [
    {
      "layer": [2, 0],
      "fill_layer": [2, 4],
      "spacing_um": 0.10,
      "fill_size_um": [0.20, 2.00],
      "fill_gap_um": 0.20,
      "sum_min_density": {"layers": [[1, 0]], "min": 0.30}
    }
  ]
}
```

- The sum adds per-layer areas. In each minimum window it is this entry's
  drawing and fill, plus the coverage of each named drawing layer: its
  drawing and the fill on every destination that an entry or a pattern level
  maps it to. Within a drawing level, overlapping shapes on the drawing layer
  and those destinations count once. A layer without a rule contributes its
  drawing alone. An area covered by two drawing levels counts toward both.
- The extra fill goes on this entry's own `fill_layer`, under its own
  spacing, keep-out layers and maximum. If it names two destinations, the
  usual alternating-column assignment applies.
- Enclosure producers run before their dependents. Among entries ready to
  run, those without a summed minimum go first. Ties follow file order.
  [Patterns](#patterns) are placed after the entries, except that they go
  ahead of the first entry with a summed minimum. Placement counts all fill
  added so far. The report measures the summed minimum after every entry and
  pattern has placed its fill.
- The sum is checked over the entry's minimum windows, with its
  `exempt_layers`. A window below it is a miss with `missed` `sum_min`, whose
  `density_after` is the summed density.
- `--layers` narrowing that leaves out a named layer's entry or pattern
  changes what the sum sees: that layer then counts its drawing and the fill
  already in the input, and no fill is added by what was left out.
- The named layers may not include this entry's own `layer` or `fill_layer`
  (both are in the sum already) or another entry's or level's `fill_layer`,
  and each is named once.

### Patterns

Some levels are filled not with free rectangles but with a fixed unit of
shapes on several fill layers, repeated on a lattice: stripes that alternate
between two fill layers from one column to the next, for instance. A
`patterns` entry is such a unit. Placed as one tile, it closes [need 7 of
#11048](https://github.com/2AMLogic/klayout-tools/issues/11048#7-a-pattern-unit):

```json
{
  "patterns": [
    {
      "pitch_um": [5.0, 5.0],
      "levels": [
        {"layer": [10, 0], "fill_layer": [10, 4], "spacing_um": 0.0, "max_density": 0.3},
        {"layer": [20, 0], "fill_layer": [20, 4], "spacing_um": 0.0}
      ],
      "members": [
        {"fill_layer": [10, 4], "offset_um": [0, 0], "size_um": [2.0, 2.0]},
        {"fill_layer": [20, 4], "offset_um": [3.0, 0], "size_um": [2.0, 2.0]}
      ]
    }
  ]
}
```

| Key | Required | Meaning |
|---|---|---|
| `pitch_um` | yes | `[x, y]` lattice pitch of the tile, counted from the layout origin |
| `levels` | yes | the fill layers the tile writes, each with an entry's per-layer values |
| `members` | yes | the tile's rectangles, each on one of its `levels` |

Each `levels` entry takes `layer`, `fill_layer` and `spacing_um` (required),
and may take `exclude_layers`, `min_density` and `max_density`, with the same
meaning and limits as in a `layers` entry, keep-out distances included
([above](#keep-out-distances-and-neighbour-spacing)). The level names one
fill layer as a `[layer, datatype]` pair and gets its geometry from the
pattern's members.
Each `members` entry takes:

| Key | Required | Meaning |
|---|---|---|
| `fill_layer` | yes | `[layer, datatype]` of a `levels` entry of the same pattern |
| `offset_um` | no | `[x, y]` offset of the rectangle from the tile origin; default `[0, 0]` |
| `size_um` | yes | `[width, height]` of the rectangle |

- **Lattice.** The tile origin sits at `i*x, j*y` for `pitch_um` `[x, y]`,
  counted from the layout origin as `grid_um` is, so a fixed pattern lands at
  the same place whatever the boundary. Every member is written at the tile
  origin plus its `offset_um`. The member geometry and pitch determine the
  spacing between newly placed rectangles.
- **Placed as a whole.** A site is used only if every member lies in its
  level's free area: inside the boundary, clear of `--exclude` boxes, of that
  level's keep-out layers (each by its distance), of its drawing layer's
  shapes and any fill already on its fill layer by `spacing_um`, and of any
  neighbour a `layers` entry's `spacing_to` ties to its drawing layer. One
  member kept out rejects the tile at that site, so a member never crosses the
  boundary on its own, and a free site gets every member.
- **Density.** Each level accounts for its pre-existing geometry and the
  clipped area of its members in every window they touch; a member that
  straddles a window edge counts in both. If the tile's summed addition would
  pass a level's `max_density` in any window, the whole tile is skipped
  there: an empty 10 x 10 um window capped at 10% takes either of two
  disjoint 6 um^2 members on one level, but not their tile. A window already
  over its maximum gets no tile and is reported in that level's `misses`, as
  above.
- **Minimums.** A site is placed while any level with a `min_density` still
  has a window it touches below that minimum, and the other levels go with
  it: with 10/4 already at its minimum in a window and 20/4 at 0, the tile is
  placed for 20/4's sake and 10/4 rises above its minimum. A site whose
  windows are at their minimums on every level that has one gets no tile, so
  a level without a minimum follows the pattern and is filled only where the
  pattern is placed. With no minimums at all, every eligible site is filled,
  subject to the maximums.
- **`--layers`.** A pattern runs when the filter names every drawing layer of
  its levels, or when there is no filter. A filter naming only some of them
  places none of it and leaves its fill layers as they were: a tile is never
  split. A drawing layer that only a level names counts as mapped.
- **Legal repeats only.** A nonpositive pitch or size, a member whose
  `fill_layer` is not a level of its pattern, a level without a member, and a
  pitch at which two replicas of the tile overlap on one fill layer (or two
  members of one tile on one layer) are refused, naming the pattern, the
  member and the lattice offset at fault. Members may touch, and members on
  different fill layers may overlap.
- **Database grid.** Each pitch, offset and size rounds to the layout's
  database unit on its own, so rectangles that are clear of each other in
  micrometres can round into each other. A pattern that is about to run is
  checked again on the rounded rectangles and pitch, and refused if two on one
  fill layer overlap, within a tile or between tiles. That check compares
  whole database units, so rectangles that meet on the grid touch at any
  database unit.

## JSON

Shared envelope (`docs/json-contract.md`). Per layer: `layer`, `fill_layer`,
`fill_shape_count`, `density_before` / `density_after` (`min`/`max`/`mean`
over the window tiling), and `target_reached` (`true`/`false`, `null` without
`--target-density`; `false` when geometry cannot reach the target). Exit `0`
on success, `1` on a failure to run.

With `--rules` the report is the same envelope with `pdk`, `spacing_um`,
`fill_size_um`, `fill_gap_um` and `target_density` `null` (each layer carries
its own) and `rules` naming the file. Each layer adds `fill_counts` (its new
shapes per fill layer, keyed by `"l/d"`), `spacing_um`, `fill_size_um` `[w, l]`
(the first listed rectangle), `fill_sizes_used` (each rectangle that added
fill, in the order listed, with its `fill_shape_count`), `fill_gap_um`
`[gx, gy]`, `grid_um` (`[x, y]` or `null`), `exclude_layers`,
`exclude_spacing_um` (per keep-out marker), `spacing_to` (per neighbouring
layer), `min_density` and `max_density` (`null` when unset), the window and
step of each limit (`min_window_um`, `min_step_um`, `max_window_um`,
`max_step_um`: the entry's own, else `--window` stepping by its own size),
`exempt_layers`, `sum_min_density` (`null` when unset), `enclosed_by` (one
`{fill_layer, drawn_layers, margin_um}` object per group, `[]` without one)
and `misses`. The window and step keys hold the requested values. Each miss
reports the values applied to that check. Both `fill_counts` and
`fill_sizes_used` counts sum to the layer's `fill_shape_count`:

```json
{
  "layer": "10/0",
  "fill_layer": "10/4",
  "fill_shape_count": 10,
  "fill_counts": {"10/4": 10},
  "density_before": {"min": 0.0, "max": 0.36, "mean": 0.09},
  "density_after": {"min": 0.0, "max": 0.36, "mean": 0.19},
  "target_reached": false,
  "spacing_um": 0.0,
  "fill_size_um": [1.0, 1.0],
  "fill_sizes_used": [{"fill_size_um": [1.0, 1.0], "fill_shape_count": 10}],
  "fill_gap_um": [0.0, 0.0],
  "grid_um": null,
  "exclude_layers": ["90/5"],
  "exclude_spacing_um": {"90/5": 0.0},
  "spacing_to": {"20/0": 0.3},
  "min_density": 0.2,
  "max_density": 0.3,
  "min_window_um": 5.0,
  "min_step_um": 5.0,
  "max_window_um": 5.0,
  "max_step_um": 5.0,
  "exempt_layers": [],
  "sum_min_density": null,
  "enclosed_by": [],
  "misses": [
    {"window_um": {"left": 0.0, "bottom": 0.0, "right": 5.0, "top": 5.0,
                   "width": 5.0, "height": 5.0},
     "applied_window_um": 5.0, "applied_step_um": 5.0,
     "missed": "min", "density_after": 0.0},
    {"window_um": {"left": 5.0, "bottom": 5.0, "right": 10.0, "top": 10.0,
                   "width": 5.0, "height": 5.0},
     "applied_window_um": 5.0, "applied_step_um": 5.0,
     "missed": "max", "density_after": 0.36}
  ]
}
```

`misses` lists one entry per window and limit it fails, tiling by tiling:
where limits share their windows they follow the windows, a window's
minimums (`min`, then `sum_min`) before its maximum (`max`); a maximum with
windows of its own follows, over those. Each entry has `window_um` (the
window, in micrometres, clipped where it overhangs the boundary),
`applied_window_um` and `applied_step_um` (the window size and step of the
check, rounded to the database unit), `missed`
and the window's `density_after`, which is the summed density for `sum_min`.
Windows that touch an `exempt_layers` shape are never listed.
`target_reached` is `null` for a layer with no limit, else `false` when it
has a miss. `density_before` / `density_after` are over `window_um`, over
every window of that tiling, exempt or not.

For a rule with two fill layers, `fill_layer` lists both names in file order
and `fill_counts` reports the count for each ([above](#two-fill-layers)).
With `enclosed_by`, each group reports its `fill_layer` and `drawn_layers`
as `layer/datatype` strings, along with its `margin_um`.

### Patterns in the report

With `--rules` the report also carries `patterns`, one entry per pattern
of the run, in file order. For the [file above](#patterns) over a `0,0,10,5`
extent of 5 um windows, with 10/4 already drawn at `8,3,10,5`:

```json
{
  "pitch_um": [5.0, 5.0],
  "placement_count": 1,
  "members": [
    {"fill_layer": "10/4", "offset_um": [0.0, 0.0], "size_um": [2.0, 2.0]},
    {"fill_layer": "20/4", "offset_um": [3.0, 0.0], "size_um": [2.0, 2.0]}
  ],
  "levels": [
    {
      "layer": "10/0",
      "fill_layer": "10/4",
      "fill_shape_count": 1,
      "density_before": {"min": 0.0, "max": 0.16, "mean": 0.08},
      "density_after": {"min": 0.16, "max": 0.16, "mean": 0.16},
      "target_reached": true,
      "spacing_um": 0.0,
      "exclude_layers": [],
      "exclude_spacing_um": {},
      "min_density": null,
      "max_density": 0.3,
      "misses": []
    },
    {
      "layer": "20/0",
      "fill_layer": "20/4",
      "fill_shape_count": 1,
      "density_before": {"min": 0.0, "max": 0.0, "mean": 0.0},
      "density_after": {"min": 0.0, "max": 0.16, "mean": 0.08},
      "target_reached": null,
      "spacing_um": 0.0,
      "exclude_layers": [],
      "exclude_spacing_um": {},
      "min_density": null,
      "max_density": null,
      "misses": []
    }
  ]
}
```

`placement_count` is the number of sites that took the tile;
`fill_shape_count` of a level is the rectangles written on it, so the
members of one level per placement. A `levels` entry is a `layers` entry
without `fill_counts`, `fill_size_um`, `fill_sizes_used`, `fill_gap_um`,
`grid_um`, `spacing_to`, `enclosed_by`, the window and step keys,
`exempt_layers` and `sum_min_density`. Its misses carry no
`applied_window_um` / `applied_step_um`, and their text `miss:` lines end
without `window` and `step`: a level is always judged over `--window`. The
pattern's `members` carry the geometry. The report lists only patterns that
run.

## Errors

Exit `1` with the shared error envelope on stderr, nothing written:

- a malformed or incomplete rules file: missing or unreadable, not JSON, not
  an object, an unknown key, neither a `layers` nor a `patterns` array, a
  missing `spacing_um` or `fill_size_um`, a pair or size list of the wrong
  shape, a `fill_layer` that is neither a pair nor a list of two pairs or that
  names one pair twice, a pitch too small for a listed rectangle, a density
  outside `(0, 1]`, a minimum above the maximum, a keep-out item that is neither a
  pair nor a `layer` / `spacing_um` object or whose distance is negative, a
  `spacing_to` that is not an object, whose key is not `"layer/datatype"`,
  whose distance is negative, or that names the entry's own `layer`, a drawing
  layer named twice among `layers` entries, or a reference to another entry's
  or level's fill destination that violates the
  [ownership rule](#rules-file). Pattern errors include missing `pitch_um`,
  `levels` or `members`, a member assigned to an undeclared fill layer, a
  level without a member, or a pitch at which same-layer replicas overlap.
  A window or step key needs the limit it qualifies. A step must fit its
  window, and exempt layers need at least one limit. A summed minimum needs
  a nonempty list of distinct layers and a minimum. Naming the entry's own
  drawing layer or either fill destination in this list is an error.
  This is checked over the whole file, even when `--layers` narrows the run.
  A `layers` or `patterns` key that is present must hold a non-empty array
  (`null` is refused). The [database-grid check](#patterns) covers the
  patterns that run.
  The message names the entry, the pattern or the level: `--rules layers[0]:
  missing fill_size_um`, `--rules patterns[0]: pitch_um [0.4, 4.2] is too
  small: members[0] overlaps itself on fill layer 10/4 at lattice offset
  [-1, 0]`.
- a window or step too small for the layout's database unit, or a step
  larger than its effective command-line window.
- a malformed `enclosed_by` group (not an object, an unknown key, a missing
  `fill_layer` or `margin_um`, a negative margin, a layer of the wrong
  shape), a `fill_layer` that no `layers` entry fills or that is the entry's
  own, a group's `drawn_layers` naming another entry's or level's
  `fill_layer`, or a cycle of entries enclosing each other's fill: `--rules
  layers[1]: enclosed_by[0] fill_layer 3/4 is no entry's fill_layer`. Also
  checked over the whole file.
- `--layers` leaving out an entry whose fill a selected entry must lie
  inside: `--layers omits 1/0, whose fill on 1/4 must enclose the fill of
  3/0 (enclosed_by[0])`.
- a `grid_um` that loses the gap at the layout's database unit
  ([above](#rules-file)). This needs the layout, so only the rules the run
  fills are checked: `--rules layer 1/0: grid_um[0] 0.1025 rounds to 102
  database units ...`.
- `--pdk`, `--spacing`, `--fill-size`, `--fill-gap` or `--target-density`
  with `--rules`; or neither `--pdk` nor `--rules`.
- `--spacing`, `--fill-size`, `--fill-gap` or `--target-density` with an
  [IHP preset](#ihp-presets), a `--layers` entry the preset does not fill, or
  `--boundary prBoundary` on a layout with no `189/0` shape and no `189/4`
  shape of the top cell's own.
- a `--layers` entry the rules file does not map.
- an `-o` name that selects [Magic output](#magic-output).

## Magic output

An `-o` name that selects KLayout's Magic writer -- `out.mag`, `out.MAG` or
`out.mag.gz` -- exits `1` before the input is read (issue #10748), with one
error envelope on stderr and nothing on stdout, for `--pdk` and `--rules`
runs alike. Nothing in the output
directory changes: no file is created at `-o`, and an existing `-o` file and
the cell files beside it are left as they were. The message is
`Magic output is not supported: ... -- name a GDSII (.gds) or OASIS (.oas)
output instead`.

A Magic layout cannot hold what `klt fill` writes while it leaves the input
alone:

- It is one file per cell. KLayout writes each cell file beside `-o` under
  the cell's own name, so with `-o` beside the input those are the input's
  own files. `klt fill src/TOP.mag ... -o src/CUT.mag` used to exit `0` and
  rewrite `src/TOP.mag` and `src/SUB.mag`; `-o src/TOP.mag` or
  `-o src/SUB.mag` overwrote that input file.
- The fill squares do not survive the format: each is moved onto Magic's
  coordinate grid, so squares written separately read back merged and some
  of them larger.

For a [Magic input](rescale.md#magic-input), export GDSII from Magic first
so the layout has a known scale. Use the exported stream as input and write
the result to GDSII or OASIS.

```bash
klt fill src/TOP.gds --pdk sky130 --layers '[[68,20]]' --extent 0,0,60,60 --spacing 0.5 -o fill.gds
```

## What it does not do

This is **not a sign-off density check.** It inserts fill and reports a
courtesy density measurement over the caller's windows; sign-off is the PDK's
own density deck. It authors no density rule, is not timing- or
coupling-aware, and fills only the layers in its table or rules file. Run
`klt drc --deck <pdk>` on the output to confirm no new violations.

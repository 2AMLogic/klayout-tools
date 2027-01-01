# `klt lef-abstract`

Emit a LEF abstract — a `MACRO` block with `PIN` and `OBS` sections — from a
block's GDSII/OASIS layout plus its `klt socket-check` socket descriptor, so
OpenROAD can place it as a hard macro alongside standard cells (via
[`klt place-and-route`](place-and-route.md)'s `request.macros` field).
Capability A of [Epic #393](https://github.com/2AMLogic/klayout-tools/issues/393)
("mixed-signal as a first-class path"), issue #438.

```
klt lef-abstract (<file> | --no-layout) --socket <descriptor.json> --macro-name <name>
                  --cell-library <library> [--top <cell>] [--class <CLASS>]
                  [--symmetry "<axes>"] [--pdk <variant>] [--pdk-root <root>]
                  [-o/--output <path.lef>] [--obs-mode {detailed,coarse}]
                  [--require-power-pins] [--antenna]
                  [--format text|json]
```

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read.
- `--no-layout` — emit a layout-free black-box abstract from the socket
  descriptor alone (issue #5714); see "Layout-free mode" below. Exactly one
  of `<file>` / `--no-layout` is required.
- `--socket` — required. Path to a socket descriptor JSON file (see
  [`docs/schemas/socket.schema.json`](../schemas/socket.schema.json), the
  same descriptor `klt socket-check` validates a layout against). Not
  validated by argparse — a missing/malformed descriptor exits `1` with a
  clean error rather than argparse's usage-error exit `2`.
- `--macro-name` — required. Name for the emitted LEF `MACRO` block.
- `--cell-library` — required. **Not** the macro's own library — the
  standard-cell library (e.g. `sky130_fd_sc_hd`) whose tech LEF supplies the
  routing-layer/`SITE` header this command reads (see "Tech-LEF plumbing"
  below), resolved via the same PDK discovery `klt pdk find`/`klt
  synthesize`/`klt place-and-route` already use.
- `--top` — top cell to read when the stream has more than one; required in
  that case (mirrors `klt extract`'s own `--top`).
- `--class` — LEF `MACRO CLASS` value (default `BLOCK`, a hard macro).
- `--symmetry` — space-separated `SYMMETRY` axes (e.g. `"X Y"` or
  `"X Y R90"`); omit to emit no `SYMMETRY` statement.
- `--pdk` / `--pdk-root` — PDK variant/root overrides, same semantics as
  every other `klt` verb's PDK flags.
- `-o` / `--output` — output LEF path (default: `<macro-name>.lef`).
- `--obs-mode {detailed,coarse}` — obstruction granularity (issue #4283).
  `detailed` (default) emits every merged routing-layer region, unchanged.
  `coarse` emits, per routing LEF layer, the merged region's bounding
  rectangle minus the declared pin ports and minus a pin-access opening
  over every lower-layer pin (issue #10902; see "Pin access through the
  obstruction" below), keeping any metal the layer itself draws inside an
  opening. The size of the emitted OBS depends on the ports, the openings,
  and the shapes of the metal retained inside them. The `obs_mode` JSON field
  reports the mode used.
- `--require-power-pins` — exit `3` when the supply-pin verdict
  (`power_pins`, issue #2839) fails. Without it the verdict is reported only.
- `--antenna` — trace each pin's net and write `ANTENNAGATEAREA`,
  `ANTENNADIFFAREA`, `ANTENNAPARTIALMETALAREA` and, where the technology LEF
  limits metal side area, `ANTENNAPARTIALMETALSIDEAREA`. See "Antenna areas"
  below. Without this flag the LEF stays unchanged, with no `ANTENNA*`
  statements, and every pin's `antenna` report block says `opt_in_off`.
- `--format` — `text` (default, a human-readable summary) or `json`.

## Engine

Runs fully headless via the pip `klayout` package's native batch database
API (`klayout.db`) — no GUI, no Qt, no dependency on the standalone
`klayout` application binary. The tech-LEF header (`SITE`, routing-layer
`PITCH`/`OFFSET`/`DIRECTION`) is read by
[`klayout_tools.lef_header`](../design/sc-leflib-evaluation.md) — a small,
dependency-free text parser, **not** `klayout.db`'s own LEF importer (which
parses these same declarative attributes and then discards them, per that
document's survey) and **not** an external LEF-parsing library.

## Tech-LEF plumbing

`klt lef-abstract` resolves a tech LEF via `--cell-library` exactly as `klt
synthesize`/`klt place-and-route` resolve their liberty/LEF decks (the same
`find_pdk()`/`lef_files()` discovery, `src/klayout_tools/pdk.py`). Its
header — read via `klayout_tools.lef_header.read_lef_header` (issue #438's
tech-LEF header reader, the deferred-trigger resolution
[`docs/design/sc-leflib-evaluation.md`](../design/sc-leflib-evaluation.md)
called out) — supplies two things this command needs and `klayout.db`'s own
LEF importer does not expose:

- **The routing-layer set.** Only GDS shapes that map (via the open_pdks
  KLayout `.map` file, `assets.klayout/tech/<variant>.map` — the same file
  `klt place-and-route`'s own DEF→GDS merge resolves) to a tech-LEF layer
  whose `TYPE` is `ROUTING` become `OBS` geometry or a candidate `PIN`
  layer. Non-routing layers (wells, diffusion, poly) are not represented in
  the abstract at all — an *abstract* view describes what a router needs to
  avoid, not the full physical layout. The one exception is opt-in: with
  `--antenna` the device layers are read to compute each pin's antenna areas
  ("Antenna areas" below), which are written as `PIN` properties, never as
  geometry.
- **Each routing layer's own `WIDTH`.** The synthesized-pin-geometry
  fallback (see "Pins" below) uses it when a pin has no drawn geometry and
  no declared `width_um`/`height_um`.
- **Each routing layer's `SPACING`, and the layers' declaration order.**
  Issue #10902's `coarse`-mode pin-access openings grow a lower-layer pin's
  `PORT` by the higher layer's `WIDTH + SPACING`, and read "above" in the
  order the tech LEF declares its `LAYER` blocks (bottom to top) — the same
  convention `klt place-and-route`'s route layer ranges use. The spacing is
  the plain `SPACING <v> ;` statement or, where a layer has none, the
  zero-width row of its `SPACINGTABLE` (see "Pin access through the
  obstruction" below).

An unresolvable PDK, tech LEF, or KLayout layer-map file is a clear
application error (exit `1`), matching `klt place-and-route`'s own posture.

The report's `tech_lef` names that tech LEF without the install's location
(issue #9155). The file is read from its path on disk, but the report carries
it as the `"$PDK_ROOT/<relative>"` token `klt drc` and `klt lvs` use for a
deck inside the install (#8493): relative to the root the PDK search resolved
— `$PDK_ROOT`, `--pdk-root`, or a store — so it is the same string wherever
the install is mounted, and a report written from a repo-relative invocation
passes `klt env-provenance lint-envelope` without post-processing. A reading
host expands `$PDK_ROOT` against its own install (see the `tech_lef` row
below). A symlink inside the root that leads out of it, to a store elsewhere,
keeps the in-root spelling, which still resolves to the file that was read;
a tech LEF outside the root is reported as given.

## Socket descriptor to LEF MACRO translation

| Socket descriptor field | LEF translation |
| --- | --- |
| `outline` | The macro's `FOREIGN <macro> <x0> <y0>` + `ORIGIN 0 0` + `SIZE` (`x1 - x0` BY `y1 - y0`). Every emitted coordinate is shifted by `(-x0, -y0)` into this macro-local frame — verified against a real sky130 standard-cell LEF and a real sky130 SRAM hard-macro LEF, both of which declare `ORIGIN 0.000 0.000` with already-macro-local coordinates. The `FOREIGN` point (issue #9153) is the source of that same shift — the outline's lower-left corner snapped to the run's database unit, i.e. the GDS point the macro-local origin sits on — so a reader that honours `FOREIGN` (KLayout's LEF/DEF reader, which `klt place-and-route`'s DEF-to-GDS merge reads through) lands the source GDS cell on the placed `SIZE` box instead of `(x0, y0)` away from it. The same two numbers are reported as `frame_shift_um`; see "GDS frame alignment" below. |
| `pins[]` | One `PIN <name> ... END <name>` per distinct pin name — see "Pins" below. |
| `reserved_layers[]` | **Not translated.** Describes layers reserved *for the integrator* (forbidden to this block) — the opposite concept from a macro's own `OBS` (this block's own obstruction geometry a router must avoid). |
| `budgets[]` | **Not translated.** Unverified interface budgets (resistance/capacitance/current) have no LEF representation. |
| (everything else drawn) | `OBS`, per routing-type LEF layer — see "Obstructions" below. |

### Pins

Each declared pin name becomes one `PIN <name>` block. A name declared more
than once — a net tied at two edges of the macro, one socket entry per pad
position — becomes a single `PIN` holding one `PORT` per entry (each with its
own `LAYER` and geometry), in socket order; an entry with no PORT geometry
(`geometry_source: "none"`) adds no `PORT` (issue #8336). Same-named entries
must agree on `DIRECTION` and `USE`; if they do not, the run fails with an
application error (exit 1) and writes no file.

- **`DIRECTION`/`USE`** — taken verbatim from the descriptor's own
  `pins[].direction`/`pins[].use` fields (added to
  [`docs/schemas/socket.schema.json`](../schemas/socket.schema.json) by this
  issue, LEF's own vocabulary: `direction` ∈ `INPUT`/`OUTPUT`/`INOUT`/
  `FEEDTHRU`, `use` ∈ `SIGNAL`/`ANALOG`/`POWER`/`GROUND`/`CLOCK`) when given.
  Otherwise a small, documented heuristic classifies by name: a name
  containing `VDD`/`VPWR`/`VCC`/`VPB` (whole alphanumeric token,
  case-insensitive) is `INOUT`/`POWER`; `VSS`/`VGND`/`GND`/`VNB` is
  `INOUT`/`GROUND`; anything else defaults to `INOUT`/`ANALOG` — `ANALOG` is
  LEF's own `USE` value for exactly this pin class, and this command's
  macros are analog blocks per Epic #393's own scope. There is no
  mechanical way to derive true signal direction from geometry alone.
- **`PORT` geometry** — real drawn shapes that contain the declared
  `(x, y)` position (the polygon itself, edges inclusive — not merely its
  bounding box, so a notched polygon whose bbox covers the pin is not
  absorbed into the PORT, issue #4283). Each matched shape is emitted as the
  metal that is drawn, never as its bounding box (issue #10897): a rectangle
  becomes one `RECT`; an L-shaped, notched or holed polygon (a guard ring)
  becomes the `RECT`s of its exact rectangular decomposition, mirroring how a
  real standard-cell LEF's multi-`RECT` pins look; a polygon with no exact
  rectangular decomposition (45-degree metal) becomes one `POLYGON` (one
  that also has a hole is written as a single self-touching "keyhole"
  outline, which LEF readers do not all treat alike). The
  search covers **every** GDS `(layer, datatype)` pair that the resolved
  layer map maps to the same LEF layer *name* as the pin's declared
  `layer` — not just that single declared datatype (the declared datatype
  is always searched first). This matters because `klt socket-check` reads
  text labels off the pin's *exact* declared `layer`, which some PDKs
  (e.g. gf180mcu) put on a dedicated pin/label datatype distinct from the
  datatype the actual metal is drawn on (both resolving to the same LEF
  layer, e.g. `Metal1`) — searching every sibling datatype (mirroring how
  `OBS` geometry below is already unioned across every datatype sharing a
  LEF layer name) finds real geometry a single-datatype search would
  silently miss (issue #1614). If the declared `(layer, datatype)` is itself
  absent from the layer map (e.g. a label purpose such as sky130 `met3.label`
  70/5), the LEF layer is resolved through the other datatypes of the same GDS
  layer number that map to a routing layer (drawing datatype 20 preferred,
  else the lowest). Apart from the declared pair itself, which is searched
  even when the map does not list it, the candidates come from the map alone
  (no other unmapped datatype of that GDS layer number is searched), and
  `pins[].metal_layer` is not read. That is not the set `klt socket-check`
  searches for a `conductor_only` entry (see `conductor_only` below). When
  the pin declares `width_um`/`height_um` and the extent of a matched shape
  exceeds them, a warning names the pin and that extent (geometry is kept).
  Otherwise a **synthesized** placeholder
  box, centered at `(x, y)`, sized from the descriptor's own
  `width_um`/`height_um` when given, else the resolved tech-LEF routing
  layer's own `WIDTH`. Each pin's response entry reports which
  (`geometry_source`: `"drawn"` \| `"synthesized"` \| `"none"`) — never
  silently fabricating precision the layout doesn't actually have,
  mirroring `klt socket-check`'s own `"declared_unverified"` transparency
  convention for `budgets`. A pin whose declared `layer` does not resolve
  to a known routing LEF layer gets `"none"` (no `PORT` at all) and a
  `warnings[]` entry.

  A `PORT` carries each distinct `RECT` or `POLYGON` statement once (issue
  #10113). The sibling search above can match one shape once per datatype it
  is drawn on, and two shapes whose coordinates differ in the database can
  still agree at the writer's four-decimal precision; the first occurrence is
  written, in first-occurrence order, and the repeats are not. An equal
  statement in another `PORT` or on another layer is that port's or layer's
  own and is kept. The entry's `rects_um` lists the retained rectangles and
  `polygons_um` the retained polygons (issue #10897, additive); the report's
  `duplicate_shapes_dropped` counts the repeats that were not written.

  A `geometry_source: "none"` pin is not itself an error here — this
  command still writes a structurally valid LEF — but if that pin is later
  wired into a real net and placed via `klt place-and-route`'s
  `request.macros`, OpenROAD's global router would fail with an opaque
  `GRT-0029` several stages into a real run. `klt place-and-route` itself
  now catches exactly that condition — a `PORT`-less macro pin the netlist
  actually wires up — with a clear, specific error before OpenROAD is
  invoked at all (see
  [that command's own "Hard-macro placement" section](place-and-route.md#hard-macro-placement-requestmacros)).
  This command's own `unroutable_pins[]` (below) is the same signal,
  promoted to a structured field so a caller composing `lef-abstract` ->
  `place-and-route` can check for it directly rather than relying on either
  `warnings[]` strings or `place-and-route`'s own downstream rejection.
  Discovered during Epic #393 Phase 3 (#456); see #464 for the full repro.

- **`conductor_only`** — a same-named entry may carry this descriptor flag
  (issue #10916) when nothing is labelled at its landing, as for a supply on
  a long rail. This command does not read it: the entry is resolved like any
  other and the LEF is byte-identical with and without the flag. It only
  tells [`klt socket-check`](socket-check.md#pins) to grade that entry
  against drawn conductor at its position instead of a text label.
  Both verbs test whether the entry's exact `(x, y)` lies inside or on
  the edge of a polygon. A bounding-box hit alone is insufficient.
  `lef-abstract` tests each placed shape individually. For a resolved
  routing LEF layer, it searches the declared pair and every GDS pair
  the PDK map assigns to that LEF layer, ignoring `metal_layer`.
  `socket-check` merges the conductor geometry on each candidate layer
  before testing the point. It searches only `metal_layer` when declared,
  otherwise the declared pair and every other datatype of that GDS layer
  number present in the layout, without consulting the map.

  In a layout-backed run with a resolved routing layer and no explicit
  `metal_layer`, both verbs search the declared pair, even if the map
  omits it. They can still disagree there. For example, rounding an
  intersection to the database grid when polygons merge can leave a pin
  on an original edge outside the merged polygon (issue #11190).

  Suppose the only conductor at the point is a rectangle on another pair.
  If it is on an unmapped datatype of the same GDS layer number,
  `socket-check` finds it. `lef-abstract` reports `geometry_source: "synthesized"`
  and names the layers searched in `warnings[]`. If the rectangle is on a
  different GDS layer number mapped to the same LEF layer, `lef-abstract` reports
  `geometry_source: "drawn"` and `socket-check` reports `no_drawn_geometry`.
  Read `geometry_source` for what the `PORT` was built from.

  The descriptor is refused (exit 1, no
  file written) when the entry also declares a `label`, a non-zero
  `tolerance_um`, a `metal_layer` on another GDS layer than `layer` (this
  command searches from `layer` and would synthesize the `PORT`), or when
  no ordinary entry shares its `name`.

### Obstructions

Every shape drawn on a routing-type LEF layer, unioned per layer, clipped
to the outline, with the declared pin ports subtracted back out (so a
router is never told a declared connection point is also blocked). The
subtraction uses exactly the `RECT`/`POLYGON` geometry the `PORT` carries
(issue #10897), so metal inside a matched shape's bounding box but outside
the shape itself stays obstructed. Emitted
as one `RECT` per resulting axis-aligned box, or `POLYGON` for anything
else (e.g. an L-shaped region left after subtracting a pin's port —
KLayout's own hole-resolution via `to_simple_polygon()` keeps this a single,
self-touching point list, an acceptable simplification for an abstract
view rather than a hole-aware multi-`RECT` decomposition). Within one `OBS`
layer each distinct `RECT`/`POLYGON` statement is written once (issue
#10113): the union above already combines overlapping shapes, and of what
it leaves, two statements are the same when they are the same kind with
equal coordinates at the writer's four-decimal precision -- the first
occurrence is kept. The same statement on another layer is kept there.

### Pin access through the obstruction

Issue #10902. A `PORT` on one routing layer is reached from above through
the routing layers over it, so `OBS` on a higher layer that covers the
`PORT` is a pin no via stack can be dropped onto. In `coarse` mode, where
each layer collapses to one bounding rectangle, that used to happen to
every lower-layer pin inside the rectangle — while the report came back
clean. Two things now cover it: openings in the geometry (`coarse` mode
only) and a per-pin report (both modes).

- **Openings.** On every routing layer above a pin's, the `PORT`
  shapes are grown on all sides by *that layer's* tech-LEF
  `WIDTH + SPACING`, rounded up to a whole layout database unit. On a
  layout grid that is not a multiple of the LEF's 0.0001 um output step,
  each side grows by a further 0.0001 um plus one database unit, so that
  rounding in the written file cannot take the margin below the rule. The
  grown windows are cut out of the bounding rectangle (a layer declaring
  `WIDTH 0.28 ; SPACING 0.28 ;` on a 0.001 um grid grows each
  side by 0.56 um). It is a deliberately generous bound that reads no
  `VIA`/`VIARULE` — wide enough for a via and its enclosure plus a
  same-layer neighbour. **On the topmost routing layer only**, each window
  is also extended as a slot of the same width to the nearest outline edge
  along the layer's `DIRECTION`: a window enclosed on the top layer could
  not be entered, there being no layer above it. Windows of nearby pins
  that overlap become one opening.
- **Non-rectangular pins** (issue #10897). A window is grown from the drawn
  outline, never from its bounding box: a rectilinear pin grows each of its
  `RECT`s, and a `POLYGON` pin grows that polygon (its slot is the grown
  outline swept to the edge). So an L, a notched pad or 45-degree metal does
  not open the higher layers over the parts of its bounding box it does not
  occupy, beyond the `WIDTH + SPACING` growth. On the pin's own layer only
  the `PORT` geometry itself is subtracted, so the rest of its bounding
  rectangle stays obstructed.
- **Nothing real is opened.** A layer's own drawn geometry, minus its own
  ports, is always part of its `OBS`, including where it falls inside an
  opening or a slot. Per layer the `coarse` result is
  `(bounding rectangle − ports − openings) ∪ (drawn − ports)`. Rounding
  must not uncover metal, so each drawn shape is guarded on its own, before
  shapes are merged: one with a sloped edge is grown by two database units
  (within the bounding rectangle, which may reach that much further where
  the outline cuts such an edge). On a layout grid that is not a multiple
  of the LEF's 0.0001 um output step, a shape that does not lie wholly
  inside the layer's own `PORT` geometry is also grown by that
  step, rounded up to whole database units, and the bounding rectangle is
  taken over the grown shapes. On any other grid, a layer with no pin below
  it is exactly what it was. `detailed` geometry is unchanged.

Where the spacing comes from (issue #10970): the layer's plain
`SPACING <v> ;` statement first. A layer that has none — sky130's `li1`
and `met1`–`met5` carry it only as a comment, IHP sg13g2's `Metal1`–`Metal5`
omit it — is sized from the first spacing of the zero-width row
(`WIDTH 0 <v>`) of its `SPACINGTABLE PARALLELRUNLENGTH` table: the rule for
the narrowest wire at the shortest parallel-run-length column. sky130's
`met1` (`WIDTH 0.14 ;`, `WIDTH 0 0.14`) therefore grows each side by
0.28 um. Only that row is read: a table whose first row has a nonzero
width, an `INFLUENCE` or `TWOWIDTHS` table, and the `RANGE`/`ADJACENTCUTS`/
`BY` forms state no single spacing here, and the layer stays closed.

Two limits of the window rule are reported rather than guessed around:

- A layer above some pin whose `LAYER` block states no usable width or
  spacing — no `WIDTH <v> ;`, and neither a plain `SPACING <v> ;` nor a
  `SPACINGTABLE PARALLELRUNLENGTH` table with a zero-width row (only a
  `RANGE`/`ADJACENTCUTS`/`BY` form, an `INFLUENCE` or `TWOWIDTHS` table, or
  nothing) — or whose width or spacing is nonpositive, is
  left **closed** and named once in `warnings[]`:
  `coarse obs: layer 'met2' has no usable WIDTH + SPACING -- left closed
  over lower-layer pins (no pin-access opening)`.
- A topmost layer with no usable `DIRECTION` gets its windows without a
  slot. Pins whose windows remain enclosed receive the warning below.

**The report.** Every `pins[]` entry carries `obs_covering_layers`: the
routing layers above the pin's, bottom to top, whose final `OBS` geometry
overlaps its `PORT` geometry — `[]` when none. It is computed in either
`--obs-mode`, from the four-decimal coordinates the LEF states (not snapped
back to the layout grid), so drawn metal over a pin shows up in `detailed`
mode too. An overlap under a sloped edge counts even when it is thinner
than 0.0001 um. Each pin with a non-empty list gets
one `warnings[]` entry:

```
pin 'VOUT': PORT on li1 is covered by OBS on higher layer(s): met1, met2
```

In `coarse` mode a pin also gets one entry when its `PORT` is open on the
topmost routing layer and all its `PORT` geometry lies in free areas cut off from
the outline edge. A strip of drawn metal even one database unit wide can
block a slot, and areas that only touch at a point, each other or the
outline edge, are not connected. A gap too narrow to survive the LEF's
four decimals is closed. A `PORT` outside the outline is already in the exterior and
receives no enclosure warning.

```
pin 'VOUT': PORT on li1 is open on top layer met2, but its opening does not reach the outline edge (enclosed or blocked by drawn metal)
```

**What this check is not.** It is geometry on the layers the abstract
draws, not a router. It parses no via rule, does not model a route that
weaves between layers, and says nothing about same-layer access to a
`PORT`. A pin with `obs_covering_layers: []` and no such warning has its
`PORT` itself open on every higher layer; that is not a promise that a
router completes the connection, and a pin named in either warning may
still be reachable another way — through a free intermediate layer, or on
its own layer in `detailed` mode. Both are warnings only: `self_check`,
`unroutable_pins` (which keeps its issue #464 meaning, no `PORT` at all)
and the exit code do not change. A `--no-layout` abstract cuts no
openings — a black box blocks by design — and so reports each higher layer
whose outline `OBS` overlaps a lower-layer pin. A higher layer's own ports
are subtracted from its `OBS`, so a layer whose ports leave the `PORT`
uncovered is not listed.

### Routing-resource figure

Issue #5677 (additive). A hierarchical floorplan has to answer, before it
commits, *"how much routing resource does this abstract leave over the
macro, per layer?"* — the question that decides whether a top-level route
can cross a hard macro at all when macros abut with no channel. The
`routing_resource` array answers it from the same final OBS regions the
command has already built (pin ports subtracted, clipped to the outline),
in either `--obs-mode`, so it is a static property of the emitted abstract
rather than a guess from the tech LEF's pitches:

- `obstructed_fraction` — the OBS area actually written, divided by the
  macro outline area. `0.0` on a fully free layer; in `coarse` mode the
  whole-macro bounding rectangle normally drives it near `1.0`.
- `free_tracks` — the count of the layer's preferred-direction tracks whose
  **full-length** strip across the macro (at the layer's own `WIDTH`,
  centred on each track, entirely inside the outline) is unobstructed. This
  is the "will N nets fit across this macro?" number. Track positions use
  the tech LEF `OFFSET`/`PITCH` for the layer; a missing `OFFSET` defaults
  the track origin to `0` (the LEF/DEF convention for an unstated grid
  origin).
- `direction` and `pitch_um` — the tech LEF's own `DIRECTION` and the
  track pitch (the `PITCH` component along the non-preferred axis), so the
  figure is auditable against the deck it came from.

One entry exists per routing layer of the tech LEF — including layers with
no OBS geometry at all, so a fully free layer is never silently absent. In
`coarse` mode a layer whose bounding rectangle spans the outline honestly
reports `free_tracks: 0`; in `detailed` mode the real remainder shows.
The pin-access openings `coarse` mode cuts (issue #10902) are part of those
regions: they lower `obstructed_fraction`, and free a track only when the
track's whole strip falls inside an opening or slot.
A layer missing a usable `DIRECTION`, `PITCH`, or `WIDTH` — or whose pitch
or width does not survive the conversion to the layout's database units
(rounds to ≤ 0 dbu) — cannot enumerate a track grid: it reports
`free_tracks: null` (and `pitch_um: null` when `DIRECTION`/`PITCH` is the
missing one) plus a `warnings[]` entry — never a guessed grid.
`obstructed_fraction` needs none of those and is always reported.

## Response

```json
{
  "schema_version": 2,
  "file": {"path": "analog_block.gds", "scope": "repo"},
  "socket": "analog_block.socket.json",
  "output": "analog_block.lef",
  "output_sha256": "6ae49b99bc55d281b14ea8ad3c1fa4954107abf9e9b5e8095fefce6e3160ddbd",
  "output_size_bytes": 544,
  "macro_name": "analog_block",
  "class": "BLOCK",
  "site": null,
  "symmetry": [],
  "size_um": { "width": 5.0, "height": 5.0 },
  "frame_shift_um": { "x": 0.0, "y": 0.0 },
  "cell_library": "sky130_fd_sc_hd",
  "tech_lef": "$PDK_ROOT/sky130A/libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef",
  "pins": [
    { "name": "VDD", "direction": "INOUT", "use": "POWER", "layer": "met1", "gds_layer": [68, 20], "geometry_source": "drawn", "rects_um": [[0.0, 2.0, 0.2, 3.0]], "polygons_um": [], "antenna": {"status": "not_computed", "reason": "opt_in_off"}, "obs_covering_layers": [] },
    { "name": "VOUT", "direction": "INOUT", "use": "ANALOG", "layer": "li1", "gds_layer": [67, 20], "geometry_source": "drawn", "rects_um": [[2.0, 0.0, 3.0, 0.2]], "polygons_um": [], "antenna": {"status": "not_computed", "reason": "opt_in_off"}, "obs_covering_layers": [] }
  ],
  "pin_count": 2,
  "unroutable_pins": [],
  "obs": [{ "layer": "met1", "shape_count": 1 }],
  "obs_shape_count": 1,
  "duplicate_shapes_dropped": 0,
  "routing_resource": [
    { "layer": "li1", "direction": "VERTICAL", "pitch_um": 0.46, "obstructed_fraction": 0.0, "free_tracks": 11 },
    { "layer": "met1", "direction": "HORIZONTAL", "pitch_um": 0.34, "obstructed_fraction": 0.06, "free_tracks": 13 }
  ],
  "warnings": [],
  "self_check": { "status": "pass", "findings": [], "missing_macros": [], "unexpected_macros": [] },
  "power_pins": {
    "status": "fail",
    "findings": [{ "code": "no_ground_pin", "pin": null, "message": "no PIN with USE GROUND in the abstract" }],
    "pins": [{ "name": "VDD", "use": "POWER", "use_read_back": "POWER", "layer": "met1", "geometry_source": "drawn" }]
  },
  "provenance": {
    "klt_version": "0.1.0",
    "klayout_version": "0.30.10",
    "pdk": { "name": "sky130A", "source": "PDK_ROOT environment variable", "version": "<stamp>" },
    "deck": { "name": "sky130_fd_sc_hd", "content_hash": "sha256:<hex>" },
    "input": { "content_hash": "sha256:<hex>", "role": "layout" }
  }
}
```

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Per-command version, per `docs/json-contract.md`. |
| `file` | object | (issue #2703) The input layout as `{path, scope}` (`schema_version` 2): repo-relative `path` with `scope: "repo"`, or `path: null` with `scope: "external"` outside any repo. |
| `socket` | string | Echo of the socket path exactly as provided. |
| `output` | string | The LEF path actually written. |
| `output_sha256` | string | SHA-256 of the exact LEF bytes read back from disk, as 64 lowercase hexadecimal digits. |
| `output_size_bytes` | integer | Size of the generated LEF in bytes, including all line endings and the final newline. |
| `macro_name` | string | Echo of `--macro-name`. |
| `class` | string | Echo of `--class` (default `"BLOCK"`). |
| `site` | null | Always `null` in this version — this command never declares a `SITE` reference (real hard-macro LEFs, e.g. sky130's own SRAM macros, declare none either); reserved for a future explicit `--site` flag. |
| `symmetry` | array\<string\> | Echo of `--symmetry` (split on whitespace), or `[]`. |
| `size_um` | object | `{width, height}` — the outline's own extent. |
| `frame_shift_um` | object | Issue #9153 (additive): `{x, y}` — the outline's lower-left corner snapped to the database unit. It is the shift every emitted `PIN`/`OBS` coordinate received (`(-x, -y)` into the macro-local frame) and the point written to the LEF's `FOREIGN` statement — rounded like `size_um`. `{x: 0.0, y: 0.0}` for an outline at the origin. See "GDS frame alignment" below. |
| `cell_library` | string | Echo of `--cell-library`. |
| `tech_lef` | string | The tech LEF this run's routing-layer/`SITE` header came from. Since issue #9155 a file inside the resolved PDK root is the `"$PDK_ROOT/<relative>"` token — e.g. `"$PDK_ROOT/sky130A/libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef"` — the convention `klt drc` and `klt lvs` use for a deck inside the install (#8493), so the report does not move with the PDK's mount point. Expand `$PDK_ROOT` on the reading host against `$PDK_ROOT` when set, else the root [`klt pdk find`](pdk.md) resolves for `provenance.pdk.name`; the expanded path is the file this run read. A tech LEF outside the root is reported as given. `provenance.deck.content_hash` identifies the bytes either way. |
| `pins` | array\<object\> | One entry per descriptor pin, in name-sorted order: `{name, direction, use, layer, gds_layer, geometry_source, rects_um, polygons_um, antenna, obs_covering_layers}`. `layer` is the resolved LEF layer name, or `null` when unresolvable. `gds_layer` (issue #2839, additive) is the descriptor's declared `[layer, datatype]` for the pin, so a consumer can match the PIN to the same pin's `klt socket-check` port facts. `rects_um` is `[]` for `geometry_source: "none"`; otherwise it lists the rectangles retained for that entry -- one per distinct `RECT` statement in its `PORT` (issue #10113, see `duplicate_shapes_dropped`), in first-occurrence order. `polygons_um` (issue #10897, additive) lists likewise the `[[x, y], ...]` outlines retained for that entry -- one per distinct `POLYGON` statement in its `PORT`, for a matched drawn shape with no exact rectangular decomposition (45-degree metal); `[]` when the entry matched none. Both are macro-local micrometres, like the LEF's own coordinates. A name declared more than once keeps one entry per socket entry here, even though the LEF merges them into one `PIN` (issue #8336). `antenna` is the per-`PIN` antenna block below (issue #11330, additive): the same block on every entry of one name. `obs_covering_layers` (issue #10902, additive) lists the routing layers above the pin's, bottom to top in tech-LEF declaration order, whose final `OBS` geometry overlaps its `PORT` — `[]` when none, `[]` for `geometry_source: "none"`; see "Pin access through the obstruction" above for the openings `coarse` mode cuts and for what the field does not say. |
| `pins[].antenna` | object | Either `{status: "computed", gate_area_um2, diff_area_um2, gate_area_by_layer, diff_area_by_layer, partial_metal_area_um2, partial_metal_side_area_um2, lef_statements}` with measurements for the `PIN` name and statements read back from the file, or `{status: "not_computed", reason}` with one of `opt_in_off`, `no_layout`, `unsupported_pdk`, `port_missing`, `port_synthesized`, `no_net`. See "Antenna areas" below. |
| `pin_count` | integer | `len(pins)` — one per socket entry, so it can exceed the number of `PIN` blocks in the LEF when a name is repeated. |
| `unroutable_pins` | array\<object\> | `{name, layer: [gds_layer, gds_datatype]}` for every pin with `geometry_source: "none"` — a programmatically-checkable echo of the same condition (issue #464), so a caller composing this command's output into `klt place-and-route`'s `request.macros` can check it directly instead of grepping `warnings[]`. `[]` on a run with no such pins. |
| `obs_mode` | string | `"detailed"` or `"coarse"` — echo of `--obs-mode` (issue #4283, additive). |
| `obs` | array\<object\> | `{layer, shape_count}` per LEF layer with obstruction geometry, layer-name sorted. `shape_count` is the number of `RECT`/`POLYGON` statements the layer's `OBS` block carries -- repeated statements are dropped before writing (issue #10113). |
| `obs_shape_count` | integer | Sum of every `obs[].shape_count`: the obstruction statements actually written. |
| `duplicate_shapes_dropped` | integer | Issue #10113 (additive): the number of repeated `PIN` and `OBS` statements that were not written, so that each `PORT` and each `OBS` layer carries a statement once. Two shapes are the same statement when they are the same kind (`RECT` or `POLYGON`) with equal coordinates at the LEF's four-decimal precision -- the first occurrence is kept. An equal statement in another `PORT` or on another layer is not a repeat. `0` when nothing was dropped. Shapes the per-layer `OBS` union already combined are never counted here. |
| `routing_resource` | array\<object\> | Issue #5677 (additive): one entry per routing layer of the tech LEF — layers with OBS geometry and fully free layers alike — layer-name sorted: `{layer, direction, pitch_um, obstructed_fraction, free_tracks}`. See "Routing-resource figure" below. |
| `warnings` | array\<string\> | Non-fatal notes: a pin fell back to synthesized geometry, a pin's layer did not resolve to a known routing LEF layer, a routing layer's `routing_resource` entry could not enumerate a track grid (no usable `DIRECTION`/`PITCH`/`WIDTH` — that layer reports `free_tracks: null` instead of a guess), or, since issue #10902, a `PORT` covered by `OBS` on a higher layer (`obs_covering_layers`), a `coarse`-mode opening that does not reach the outline edge, or a `coarse`-mode layer left closed for want of a usable `WIDTH + SPACING` (see "Pin access through the obstruction"). `[]` on a run with no such notes. |
| `self_check` | object | Structural self-check of the LEF file **read back from disk** after writing (issue #2769) — see "Structural self-check" below. `{status, findings, missing_macros, unexpected_macros}`; `status` is `"pass"` or `"fail"` and is the verdict of record for whether `output` may be consumed. |
| `power_pins` | object | Issue #2839 (additive): the supply-pin verdict over the same read-back bytes — see "Supply-pin verdict" below. Affects the exit code only with `--require-power-pins`. |
| `provenance` | object | The shared envelope block (`docs/json-contract.md`). `deck` names `--cell-library` and hashes the resolved tech LEF. `pdk` is `find_pdk()`'s resolved triple. `input` hashes the layout (role `layout`) or, with `--no-layout`, the socket descriptor (role `source`). |

To verify a separately stored LEF, compare `output_sha256` and
`output_size_bytes` with the `sha256` and `size` of its
[`klt artifact` manifest entry](artifact.md#manifest). On exit 3 these
fields identify the file left for diagnosis. Always check the exit code
before using the LEF.

## Structural self-check

After writing the LEF, the command reads the file back from disk and runs a
small structural validator over **the bytes actually written** — not over
its own in-memory pin data — against exactly one expected macro
(`--macro-name`) whose expected pins are the socket descriptor's own
declared `pins[].name`s. The result is the additive `self_check` object:

```json
"self_check": {
  "status": "fail",
  "findings": [
    { "code": "missing_pin", "message": "declared pin VOUT is missing from MACRO analog_block", "line": 5, "macro": "analog_block", "pin": "VOUT" }
  ],
  "missing_macros": [],
  "unexpected_macros": []
}
```

| Field | Type | Description |
| --- | --- | --- |
| `status` | string | `"pass"` iff `findings` is empty, else `"fail"`. |
| `findings` | array\<object\> | Every defect found — all checks run, so one fault never hides another. Each entry always has the same five keys: `code` (stable, machine-readable; table below), `message` (prose, not part of the contract), `line` (1-based line in the emitted file, or `null`), `macro` / `pin` (the affected names, or `null` when not applicable). |
| `missing_macros` | array\<string\> | Expected macro names not declared in the file, sorted. |
| `unexpected_macros` | array\<string\> | Declared macro names that were not expected, sorted. |

| `code` | Meaning |
| --- | --- |
| `missing_version` | No library-level `VERSION <value> ;` statement. |
| `missing_end_library` | No `END LIBRARY`. |
| `content_after_end_library` | Non-comment content after `END LIBRARY`. |
| `unclosed_block` | A `MACRO`/`PIN`/`PORT`/`OBS` block never closed — at end of file (truncation), at `END LIBRARY`, or skipped over by an `END` naming an outer block. |
| `end_name_mismatch` | `END <name>` that does not match the innermost open block (a `MACRO`/`PIN` with a different name, or an anonymous `PORT`/`OBS`). |
| `unnamed_end` | Anonymous `END` where `END <name>` was required to close a `MACRO`/`PIN`. |
| `orphan_end` | `END` with no open block. |
| `misplaced_block` | Block in the wrong parent: a nested `MACRO`, a `PIN`/`OBS` not directly inside a `MACRO`, a `PORT` not directly inside a `PIN`. |
| `missing_name` | `MACRO`/`PIN` with no name on its line. |
| `unterminated_statement` | A statement with no `;` before end of file or before the next line starting with a block keyword. |
| `duplicate_macro` / `duplicate_pin` | A macro, or a pin within one macro, declared more than once. |
| `missing_macro` / `unexpected_macro` | Macro name set differs from the expected set (exact, case-sensitive comparison). |
| `missing_pin` | A declared pin is not inside its macro (`macro` names the containing macro; `line` is that macro's `MACRO` line). |
| `unexpected_pin` | A pin inside an expected macro that is not one of its declared pins (with `missing_pin`, this is how a pin placed in the wrong macro surfaces). |

Codes are additive: a consumer must tolerate codes it does not recognise
and gate on `status`.

**Scope and limits.** The validator understands only the LEF subset this
command emits: library-level `;`-terminated statements, `MACRO <name>` …
`END <name>`, `PIN <name>` … `END <name>`, anonymous `PORT` … `END` and
`OBS` … `END`, and a final `END LIBRARY`. `#` comments and ordinary
whitespace (indentation, tabs, blank lines, a `;` glued to a token) are
tolerated; identifiers are compared exactly, never case-folded. A name
after `MACRO`/`PIN`/`END` must sit on the keyword's line. It is not a
general LEF parser and checks no geometry, layer names or statement
semantics. **A structural pass does not prove routability or P&R
acceptance.** A `PORT`-less pin (`geometry_source: "none"`, listed in
`unroutable_pins`) and a synthesized pin are structurally present and keep
their `warnings` — neither is a structural failure. Nor is a `PORT` covered
from above: `obs_covering_layers` (issue #10902) and its warning are
reported and do not change `status`.

On `"fail"` the LEF is **left on disk** for diagnosis and the normal report
is still emitted; callers must gate consumption of `output` on
`self_check.status` (or the exit code below). Failing to read the written
file back at all is an application error (exit `1`), not a finding.

## Supply-pin verdict (`power_pins`, issue #2839)

**Provisional** — the abstract half of the proposed T1 item 11
port-accessibility amendment (2AMLogic/product#134, unratified). Graded on
the LEF **read back from disk**, like `self_check`: each supply pin's `USE`
is taken from the written file's own `USE` statement, not from in-memory
data.

| Field | Type | Description |
| --- | --- | --- |
| `status` | string | `"pass"` iff `findings` is empty. |
| `findings` | array\<object\> | `{code, pin, message}`; `pin` is `null` for a set-level finding. |
| `pins` | array\<object\> | Every supply pin (`use` `POWER`/`GROUND`): `{name, use, use_read_back, layer, geometry_source}`. |

| `code` | Meaning |
| --- | --- |
| `no_power_pin` / `no_ground_pin` | No pin is `USE POWER` / `USE GROUND`. |
| `use_not_written` | The written file's `USE` for a supply pin is absent or differs. |
| `port_not_drawn` | A supply pin's `PORT` is a synthesized placeholder or missing (`geometry_source` not `"drawn"`) — the amendment requires the abstract's power `PORT` to be drawn layout geometry. |

`klt signoff`'s T1 item 11 consumes this envelope (with a `klt socket-check`
envelope for the GDS side) to check that every declared supply has a LEF
`PIN` that agrees with an edge-accessible GDS port — see
[`klt signoff`](signoff.md)'s "Item 11 port accessibility".

## Antenna areas (`--antenna`, issue #11330)

A router's antenna check takes a hard macro's contribution to a net from
`ANTENNA*` properties on the macro's `PIN`s: the gate area the net reaches
inside the macro, the diffusion (diode) area that discharges it, and the
metal area the macro itself puts on the net. Without them, thin-oxide gates
inside a hard macro are invisible to antenna checking at the integration
level. `--antenna` computes those areas from the layout and writes the
statements after each `PIN`'s `USE`, before its `PORT`s, where the shipped
sky130 and gf180mcu LEFs carry theirs:

```
  PIN IN
    DIRECTION INOUT ;
    USE ANALOG ;
    ANTENNAGATEAREA 0.240000 ;
    ANTENNAPARTIALMETALAREA 0.391000 LAYER li1 ;
    ANTENNAPARTIALMETALSIDEAREA 0.494000 LAYER li1 ;
    PORT
      ...
```

| Statement | Value |
| --- | --- |
| `ANTENNAGATEAREA <um^2>` | Gate oxide on the pin's net: the area of **poly over diffusion or drawn tap** (`poly ∩ (diff ∪ tap)`, so a varactor counts), summed over every gate the net reaches. Not the whole poly: a poly run over field adds nothing. |
| `ANTENNADIFFAREA <um^2>` | Source/drain and diode diffusion on the net, **the transistor channel excluded** and **well/substrate pickups excluded** (see "Wells and substrate"). Diffusion that no contact ties to the net is not on it, so the far side of a transistor whose gate the net drives stays out. |
| `ANTENNAPARTIALMETALAREA <um^2> LAYER <name>` | Per routing LEF layer, the net's merged metal area inside the macro **outside the pin's own `PORT` geometry** on that layer. A reader already counts the `PORT` geometry, so declaring it again would count it twice; a bare pad writes no statement. |
| `ANTENNAPARTIALMETALSIDEAREA <um^2> LAYER <name>` | The exposed perimeter of that net's internal metal on the layer, in µm, multiplied by the layer's `THICKNESS` in µm. |

A zero area writes no statement (a reader treats an absent statement as
zero), and areas are written to six decimals, as the shipped LEFs do.

**Metal side area.** A routing layer qualifies when its technology LEF
declares `ANTENNASIDEAREARATIO` or `ANTENNADIFFSIDEAREARATIO`, including
a piecewise-linear (`PWL`) table. Only the presence of the limit matters.
The calculation uses the layer's own thickness. For example, the 2.30 ×
0.17 µm `li1` wire above has a perimeter of 4.94 µm. At a thickness of
0.10 µm its side area is 0.494 µm².

The trace merges connected shapes before measuring their perimeter, so
overlaps count once. It excludes boundary segments on or inside the pin's
own `PORT` rectangles and polygons. Where a wire meets a pad, their shared
edge lies inside the merged metal and adds no sidewall. A bare pad,
disconnected metal and cuts contribute no side area.

**Fabrication order.** A connection made only through a higher metal does
not exist while a lower layer is being etched, so a diode reached that way
must not be credited below it. Gate and diffusion area are taken at every
stage of the stack from the pin's lowest `PORT` layer up. When all stages
agree (the usual case) the statement is unqualified and applies to every
layer. When they differ, a `LAYER`-qualified statement can be written for each
routing layer and cut layer declared in the technology LEF. The cut uses the
value of the metal below it, since the metal above does not exist yet. A
zero writes nothing:

```
    ANTENNAGATEAREA 0.240000 ;
    ANTENNADIFFAREA 0.400000 LAYER met2 ;
```

Both partial metal measurements use the net as of that layer's stage.
For layers below the lowest `PORT`, they use the lowest `PORT`'s stage.

**How the net is traced.** A `klayout.db.LayoutToNetlist` graph per stage is
built over the top cell, child cells included, from the electrical layers of
the PDK's own extraction deck (the `sky130` / `gf180mcu` deck `klt extract`
and `klt erc` read). The LEF layer map only *names* those layers: its
obstruction, pin-purpose and label datatypes are not wires, and a deck metal
it omits still conducts (its partial metal area cannot be named, which a
`warnings[]` entry says).

- poly, diffusion and a separately drawn tap layer (sky130 `tap`) are
  conductors. Diffusion is the deck's active layer **minus every poly
  shape**: the channel is not a wire, so the two sides of a transistor are
  separate nets unless metal joins them. Regions of different kinds that only
  abut (a tap against a drain, N+ against P+ in one GF180 `COMP`) are not
  wired together.
- recognised devices keep their terminals apart by `klt extract`'s own
  rules: resistor bodies and their enclosure bands leave the diffusion, poly
  or metal they are drawn on. A MiM capacitor's top plate connects its own
  metal landings and stays isolated from its bottom plate. GF180 uses MiM
  option A on `gf180mcuA` and option B on `gf180mcuB`, `gf180mcuC`, and
  `gf180mcuD`. An inductor winding stays connected.
- the deck's contact layer (sky130 `licon1`, gf180mcu `CONT`) joins poly,
  diffusion, tap and the lowest metal; each deck via joins its two metals,
  which are the routing LEF layers the `PORT`s live on. On `sky130B` a `via1`
  under the ReRAM marker (201/20) is a device, not a wire.
- each `PIN` name is probed at every drawn socket entry's declared point on
  its `PORT` layer, and the distinct nets found are measured together. A name
  declared on several entries therefore gets **one set of values**, with
  shared geometry counted once. If **any** drawn entry probes no net, the
  whole name is `not_computed` / `no_net`: partial totals are not reported.

Nothing is clipped to the outline: the net is measured wherever the top
cell's hierarchy draws it.

**Wells and substrate.** A *pickup* is N+ diffusion in an N-type body or P+
diffusion in a P-type one. Contacted pickups conduct through their body, so
two pins can be one net with no metal between them, as in the PDKs' LVS decks:

| Body | Joins |
| --- | --- |
| N-well and deep N-well | N+ pickups in wells that touch, including separate N-wells on one deep N-well. |
| Isolated P-well | P+ pickups in one region of it: sky130, deep N-well outside N-well; gf180mcu, `LVPWELL` inside `DNWELL`. |
| Substrate | Every other P+ pickup, except that gf180mcu's isolated-substrate marker (23/5) keeps each marked region to itself. |

A well-resistor marker (sky130 `pwell.res` 64/13, gf180mcu `RES_MK` 110/5)
is cut out of the wells. A pickup is not a junction and earns **no**
`ANTENNADIFFAREA`. This also leaves out a well's own junction to the
substrate, so the reported diffusion area errs low, never high.

**Report.** Every `pins[]` entry carries an `antenna` block, so an absence
is never silent:

```json
"antenna": {
  "status": "computed",
  "gate_area_um2": 0.24,
  "diff_area_um2": 0.0,
  "gate_area_by_layer": [],
  "diff_area_by_layer": [],
  "partial_metal_area_um2": [{"layer": "li1", "area_um2": 0.391}],
  "partial_metal_side_area_um2": [{"layer": "li1", "area_um2": 0.494}],
  "lef_statements": [
    "ANTENNAGATEAREA 0.240000",
    "ANTENNAPARTIALMETALAREA 0.391000 LAYER li1",
    "ANTENNAPARTIALMETALSIDEAREA 0.494000 LAYER li1"
  ]
}
```

`gate_area_um2` / `diff_area_um2` are the values with the whole stack built.
`gate_area_by_layer` / `diff_area_by_layer` are empty when that value applies
to every layer, and otherwise list `{layer, area_um2}` for each stage.

If a layer with a side-area limit has internal metal but lacks `THICKNESS`,
`partial_metal_side_area_um2` includes an entry such as
`{"layer": "Metal1", "area_um2": null, "reason": "missing_thickness"}`.
A nonpositive or nonfinite thickness gives `invalid_thickness`. A warning
names the pin, layer and problem. Only that side-area statement is omitted.
The pin keeps its `computed` status and all other measurements.

`lef_statements` is read back from the **written file**, like `self_check`
and `power_pins`; if it differs from the computed areas, a `warnings[]`
entry says so. A computed zero is `status: "computed"` with `0.0` -- a pin
on a net with no device -- and is distinct from `"not_computed"`, whose
`reason` is one of:

| `reason` | Meaning |
| --- | --- |
| `opt_in_off` | `--antenna` was not given. Every pin, on every run without the flag. |
| `no_layout` | The layout-free mode: there is no layout to trace. The library reports it per pin with a `warnings[]` entry; the CLI rejects `--antenna` with `--no-layout` as a usage error (exit `2`). |
| `unsupported_pdk` | The resolved PDK variant has no supported device deck. Every pin, with one `warnings[]` entry naming the variant. |
| `port_missing` | Every socket entry of the name resolved to no routing LEF layer (no `PORT`; see `unroutable_pins`). |
| `port_synthesized` | Every entry with a `PORT` synthesized a placeholder -- nothing drawn to trace from. A name with one drawn entry is computed from it. |
| `no_net` | Any drawn `PORT` whose declared point probed no net on the deck's electrical layers, with a `warnings[]` entry. |

Supply pins are traced like any other: their net's gate and diffusion area
is whatever the layout connects.

**Which PDKs.** The model is checked against the family's own shipped LEF
pin statements before it is enabled for a family, and only those in
`lef_abstract_antenna.ANTENNA_DECKS` compute:

| Family | Comparison |
| --- | --- |
| sky130 | Every `ANTENNAGATEAREA`/`ANTENNADIFFAREA` pin value in the shipped `sky130_fd_sc_hd.lef` (volare `f6eeac7`, 1764 values over every macro, each pin probed at its shipped `PORT`): 1763 exact. `diode_2/DIODE` differs: the shipped file gives the diode its diffusion area as *gate* area too; this model reports diffusion only. |
| gf180mcu | The shipped `gf180mcu_fd_sc_mcu9t5v0.lef` (837 values): all agree within 5e-6 um^2 (the file's own rounding). |

No pin of either library needs a `LAYER`-qualified gate or diffusion statement.

**Readers.** KLayout's LEF reader (`klayout.db` `Layout.read`) accepts the
output. OpenROAD (26Q3) was checked for gate, diffusion and planar metal
areas in the `MTerm`'s antenna model. How routers use
`ANTENNAPARTIALMETALSIDEAREA` remains unverified.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | The LEF abstract was written and `self_check.status` is `"pass"`. |
| `1` | Failed to run — bad layout/socket descriptor, a tech LEF with no `DATABASE MICRONS` under `--no-layout`, an ambiguous/missing top cell, an unresolvable PDK/tech-LEF/layer-map for `--cell-library`, an unwritable output path, or the written file could not be read back for its self-check. Error envelope on stderr; no report. |
| `2` | Usage error (missing argument, bad `--format` value, neither/both of `<file>` and `--no-layout`, or `--no-layout` with `--top`/`--obs-mode`/`--require-power-pins`/`--antenna`) — from argparse. |
| `3` | The LEF abstract was written and the full report emitted, but `self_check.status` is `"fail"` (issue #2769). Do not consume the file. Also returned, with `--require-power-pins` only, when `power_pins.status` is `"fail"` (issue #2839). |

A pin resolving to synthesized (rather than drawn) geometry, or to no
`PORT` at all, is reported in `warnings`/`unroutable_pins` and never by
itself produces exit `3`. Neither does a `PORT` covered by `OBS` on a
higher layer, or a `coarse`-mode opening that stays enclosed (issue #10902,
`obs_covering_layers`/`warnings`).

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

## Layout-free mode (`--no-layout`, issue #5714)

For a block that has no layout and will not get one (a compiled memory, a
third-party hard macro, a deliberately scoped-out sub-block), the socket
descriptor alone is a sufficient declaration — no second schema:

- **Footprint** — the descriptor `outline`, as always.
- **Pins** — every pin is `geometry_source: "synthesized"` (sized from the
  pin's `width_um`/`height_um`, else the tech-LEF routing layer `WIDTH`); a
  pin whose layer does not resolve to a routing LEF layer is still
  `"none"` and listed in `unroutable_pins`. `pins: []` gives a footprint-only
  black box.
- **OBS** — one rectangle per routing LEF layer covering the whole outline,
  minus the declared pin ports (the `coarse` shape with the outline as the
  region): the interior is out of scope and the pins are the only way in.
  No pin-access opening is cut (issue #10902): a black box blocks by
  design, so each higher layer whose `OBS` still overlaps a lower-layer pin
  is reported in its `obs_covering_layers`, with its warning. A higher
  layer's own ports are subtracted from that `OBS`, so a port stacked over
  the whole pin leaves its layer off the list.
- **Database unit** — taken from the tech LEF's `DATABASE MICRONS`.
- **Report** — `file` is `{"path": null, "scope": "absent"}`;
  `provenance.input` pins the socket descriptor with role `source`.
  `obs_mode` echoes the resolved default `"detailed"` (the flag itself is a
  usage error here; the field is a fixed echo in this mode, not a mode
  selection).
  `schema_version` is unchanged.
  `frame_shift_um` and the LEF `FOREIGN` point come from the descriptor
  `outline` exactly as in the layout-backed mode — uniform, though there is
  no GDS cell here for them to align.
- **`power_pins`** is still reported but can only fail (`port_not_drawn`
  for every supply pin), so `--require-power-pins` is rejected as a usage
  error. `--top` and `--obs-mode` are rejected too (nothing to select or
  vary). So is `--antenna`: there is no layout to trace a pin to its
  devices. A library caller that passes ``antenna=True`` with no layout
  gets every pin's `antenna` block as `not_computed` / `no_layout` and a
  `warnings[]` entry.

SITE/row/track quantisation of the footprint is not performed in either mode.

## GDS frame alignment (`FOREIGN`, issue #9153)

A macro's GDS cell is not necessarily drawn with its lower-left corner at
the origin — that is the normal case for a block assembled inside a larger
frame, and exactly why every emitted coordinate is shifted by `(-x0, -y0)`.
The emitted `FOREIGN <macro> <x0> <y0>` statement (reported as
`frame_shift_um`) records the point in the GDS cell that the macro-local
origin — the lower-left corner of the `SIZE` box — sits on. A DEF-to-GDS
merge that honours `FOREIGN` therefore lands a placed instance's drawn
content on its placed `SIZE` box; the `FOREIGN <macro> 0 0` this command
used to write for every outline landed such a block `(x0, y0)` away from
it, with no error anywhere. Verified against KLayout's LEF/DEF reader (the
one `klt place-and-route`'s own merge reads through); how other tools
interpret a non-zero `FOREIGN` point is not verified here.

## Round-tripping through `klt place-and-route`

The emitted LEF is designed to be handed straight to
[`klt place-and-route`](place-and-route.md)'s `request.macros[].lef` field,
which `read_lef`s it before `read_verilog`/`link_design` and fixes it at a
caller-given location via OpenROAD's own `place_macro` — see that
document's "Hard-macro placement" section. Reading the resulting DEF back
(directly, or via this repo's own `klayout.db`) confirms the placer
respected the declared `OBS` regions: no other placed instance or routed
wire should overlap them.

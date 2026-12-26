# `klt render`

Render one PNG image per non-empty layer of a GDSII or OASIS layout stream,
built on the same layer enumeration as [`klt layers`](layers.md), plus an
all-layers composite `overview.png`. `--lyp` styles the images from a KLayout
layer-properties file, `--preset showcase --pdk <deck>` from one shipped with
`klt` for an open-PDK deck, `--overview-only` writes just the composite, and
`--exclude-cells` / `--exclude-datatypes` drop dummy fill from the images.

```
klt render <file> [-o/--output DIR] [--width N] [--height N] [--background #rrggbb] [--top <cell>] [--layers <json>] [--bbox xmin,ymin,xmax,ymax] [--labels|--no-labels] [--fit layout|geometry] [--oversampling {1,2,3,4}] [--margin-um UM] [--lyp <file> | --preset showcase --pdk DECK] [--overview-only] [--exclude-cells GLOB]... [--exclude-datatypes INT[,INT...]]... [--format text|json]
```

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `-o`/`--output` — output directory for the rendered PNGs. Defaults to a
  `renders/` subdirectory next to `<file>` (see "Output path" below).
- `--width`, `--height` — image dimensions in pixels (default `1024x768`).
  Both must be positive.
- `--background` — canvas color as a `#rrggbb`/`#rgb` hex string (default
  `#ffffff`).
- `--top` — top cell to render when the stream has more than one. The
  underlying per-layer shape counts (from `klt layers`) and the rendered
  geometry itself are both scoped to that cell's own hierarchy. A named
  cell absent from the stream exits `1` with a clean error. Omit it to
  render every top cell: the viewport, `overview.png` and every per-layer
  PNG then cover all of them together (see "Multi-top streams" below).
- `--layers` — restrict rendering to a caller-supplied layer set: a path to
  a JSON file, or an inline JSON array, of `[layer, datatype]` pairs (e.g.
  `'[[67, 20], [66, 44]]'`) — the same convention `klt ring-check --layers`
  / `klt precheck --allowed-layers` use. Omit to render every non-empty
  layer (today's default, unchanged). Layers outside the set still appear
  in `layers[]` with `"rendered": false, "path": null`, exactly like a
  declared-but-empty layer; the all-layers `overview.png` composite is
  restricted to the selection too, so it doesn't leak unrequested geometry.
- `--bbox` — crop the render to a physical window: four comma-separated
  micrometre coordinates `xmin,ymin,xmax,ymax` (e.g. `'0,0,50,50'`). Omit to
  fit the whole layout (today's default, unchanged). The requested window's
  physical aspect ratio is preserved — the viewport is padded on the
  shorter axis to match `--width`/`--height` rather than stretching the
  image — so pixels outside the requested extent are simply absent, not
  distorted. See `actual_extent` below for the extent actually rendered
  after that padding.
- `--labels`/`--no-labels` — draw text labels (default: on, unchanged).
  `--no-labels` turns KLayout's `text-visible` display option off, so on a
  pad-ring die the pad and cell names no longer overprint each other or
  spill past the die outline (issue #8729). Display only: `layers[]` shape
  counts still include text shapes.
- `--fit` — the viewport when `--bbox` is omitted. `layout` (default,
  unchanged) is KLayout's whole-layout fit, whose extent includes every
  text anchor, so a label far from the drawing shrinks the drawing in the
  frame even with labels hidden. `geometry` fits the bounding box of the
  non-text shapes reachable from the rendered cell — every top cell
  together when `--top` is omitted — padded to
  `--width`/`--height`'s aspect ratio like `--bbox`; a layout with no
  non-text shapes falls back to `layout`. `--bbox` always wins over `--fit`.
  The [`klt verify` action](../guides/github-action.md) renders with
  `--no-labels --fit geometry` unless `render-labels: "true"`.
- `--oversampling` — supersampling factor for each output pixel, `1`–`4`
  (default `1`, unchanged). KLayout averages more samples per pixel
  (`LayoutView.save_image_with_options`), so sub-micron routes, sealrings and
  QR/ID structures stay legible on a multi-millimetre die rendered at
  1024–2048 px, at a run-time cost. The image is still `--width x --height`
  pixels; `1` is byte-for-byte the image written before this flag existed.
  A value outside `1`–`4` is a usage error (exit `2`).
- `--margin-um` — micrometres of empty frame added on all four sides of the
  viewport (default `0`, unchanged; must be `>= 0`, a negative value exits
  `1`). The margin is added to the *unpadded* box of the chosen path — the
  `--bbox` request, the non-text geometry box for `--fit geometry`, or the
  rendered cell's own bounding box for `--fit layout` (the `--top` cell
  when given, otherwise every top cell together) — *before* the viewport is
  padded to `--width`/`--height`'s aspect ratio, so it grows the frame on
  the binding axis and the view stays centred on the design.
  `actual_extent` reports the result. With `0` every path behaves exactly
  as before this flag existed.
- `--lyp` — path to a KLayout `.lyp` layer-properties file whose fill and
  frame colors, draw order, stipple, transparency and visibility are applied
  to the render (issue #9380). Omit to render with KLayout's default
  auto-assigned styles (today's default, unchanged). See "Layer properties"
  below for the visibility rules and how it combines with `--layers`. Not
  validated by argparse: a missing, unreadable or malformed file exits `1`
  with a clean error naming the path and leaves earlier images untouched.
- `--overview-only` — write only the composite `overview.png` and skip every
  per-layer PNG (issue #9380). Off by default (unchanged). The JSON report
  still lists every layer with its shape count, each `"rendered": false,
  "path": null`, and `rendered_count` is `0`. Stale `<layer>_<datatype>.png`
  files from an earlier render into the same directory are removed, as usual.
- `--preset` — select a built-in layer-properties palette for the deck named
  by `--pdk`, instead of a `--lyp` file (issue #9383). The only preset today
  is `showcase`: a distinct I/O padring, core substrate and metal stack, with
  the deck's marker layers hidden (see "Built-in palettes" below). The
  palette is a `.lyp` shipped with `klt`, loaded exactly like `--lyp`, so the
  visibility rules and `--layers` interplay below apply unchanged. Requires
  `--pdk` and cannot be combined with `--lyp` — either exits `1` with a clean
  error. An unknown preset name is a usage error (exit `2`).
- `--pdk` — the open-PDK deck whose built-in `--preset` palette is drawn:
  `sky130`, `gf180mcu` or `ihp-sg13g2`. Display only: the palette is chosen
  by name and the stream is never checked against the deck, so a layout drawn
  with another deck's layer numbers renders with the wrong colors, not an
  error. Only valid together with `--preset` (`--pdk` alone exits `1`, it is
  never a silent no-op); an unknown deck is a usage error (exit `2`).
- `--exclude-cells` — cell-name glob (repeatable; `fnmatch` semantics,
  case-sensitive) whose cells are left out of the images, for post-fill
  streams whose dummy-fill cells (`*_fill_cell`, `METAL*_FILL`, `COMP_FILL`)
  paint the core as an opaque wash that hides macros and routing (issue
  #9381). Every matching cell is dropped from the in-memory copy before
  rendering, together with every instance of it and every cell that was
  reachable only through it; a cell another kept cell still instances
  survives. Omit to render every cell (the default, unchanged). A glob
  matching no cell removes nothing. See "Excluding fill" below for what the
  report says and for the refusals. Not validated by argparse: a blank
  glob, or one that matches the `--top` cell or every top cell, exits `1`
  with a clean error.
- `--exclude-datatypes` — datatype whose shapes, on any layer and in every
  cell, are cleared from the in-memory copy before rendering (issue #9381);
  repeatable, and each value may itself be a comma-separated list (e.g.
  `4`, `4,5`). Omit to render every datatype (the default, unchanged). A
  datatype absent from the stream clears nothing. Not validated by argparse:
  a non-integer or negative value exits `1` with a clean error.
- `--format` — `text` (default, a human-readable table) or `json`.

`--layers` and `--bbox` may be used independently or together, and compose
with `--top` (each narrows what gets drawn/considered, in any combination).
`--lyp` and `--overview-only` compose with all of them: `--overview-only`
changes only what is written, and `--lyp` changes only how it is drawn.
`--preset showcase --pdk <deck>` is `--lyp` with a packaged file, so it
composes the same way — and, like `--lyp`, is the one palette source: pass
either a file or a preset, never both.
`--exclude-cells` and `--exclude-datatypes` compose with all of them too:
they change what the layout holds before anything else looks at it.

The command runs fully headless via KLayout's `klayout.lay.LayoutView`, which
renders offscreen without a GUI, Qt display, or X server (no `xvfb` needed)
— safe to run in CI.

## Output path

Without `-o`/`--output`, PNGs are written to a `renders/` directory next to
the input file: `<file-dir>/renders/`. This is a deliberate, predictable
convention — a layout at `<block>/output/<name>.gds` (the path the gallery
content pipeline, [epic #13](https://github.com/2AMLogic/klayout-tools/issues/13),
is expected to write canary-block layouts to) renders to
`<block>/output/renders/` with no block-specific logic required downstream.

Each layer's PNG is named `<layer>_<datatype>.png` (e.g. `67_20.png`) —
deterministic and parseable without consulting the JSON output. An
all-layers composite is also written as `overview.png` — the "what does this
block look like" image (gallery thumbnails, agent quick-looks). Re-rendering
into the same directory removes any stale `<layer>_<datatype>.png` /
`overview.png` files this command previously wrote (e.g. from a layer that
no longer appears in the design) without touching unrelated files in that
directory.

With `--overview-only`, `overview.png` is the only image written, and `-o`
keeps its meaning: it is still the directory the overview goes into. A
release pipeline that switches an existing directory to `--overview-only`
therefore does not publish the previous run's per-layer PNGs under it — they
are removed by that same cleanup.

## Which layers get rendered

Every layer `klt layers` reports is listed in the output, but only layers
with `shapes > 0` are actually rendered — an isolated render of a declared-
but-empty layer is a blank image, which carries no information worth the
render cost. Skipped layers report `"rendered": false, "path": null`. When
`--layers` is given, a layer outside the requested set is skipped the same
way, even if it has shapes. With `--lyp`, or a `--preset` palette, a layer
the palette hides is skipped too (see below), and with `--overview-only`
every layer is.

## Multi-top streams

A stream can have several top cells. Without `--top`, `klt render` shows
every one of them, just as `klt layers` counts shapes across all of them:
`overview.png`, each per-layer PNG and `actual_extent` cover the top cells
together, and `--fit geometry` / `--margin-um` frame their union. KLayout's
view addresses one cell at a time, so the renderer shows the view an
in-memory copy of the stream in which one synthetic cell instantiates every
top cell. The stream on disk is never written, the synthetic cell appears
in no JSON field, and a single-top stream renders exactly as before. To
frame one top cell on its own, pass `--top`.

## Layer properties (`--lyp`)

`--lyp` loads a KLayout `.lyp` layer-properties file into the headless view
with KLayout's own `LayoutView.load_layer_props()`, so the render looks like
the layout does in the KLayout editor under that file: fill and frame colors,
draw order (the last entry in the file is drawn on top), stipple patterns,
`<transparent>` compositing and visibility are all honored as KLayout itself
applies them, including inside groups. Nothing is re-implemented, so a
palette edited and saved in the editor is the reference for what the render
should show.

- **Layers the file does not mention** keep KLayout's default
  auto-assigned style and stay visible: a partial palette never blanks a
  layer.
- **`--layers` narrows the palette, never widens it.** Selecting a layer
  keeps it eligible for display only if the palette already shows it. A
  layer the file hides — its own `visible` flag, or a hidden group above it —
  stays out of `overview.png` and is skipped for a per-layer PNG (reported
  like any other skipped layer: stream shape count retained, `"rendered":
  false, "path": null`), even when `--layers` selects it. A visible group
  stays visible when one of its members is selected, so that member still
  renders; a hidden member of the same group stays hidden.
- **Errors never cost the previous render.** The palette is loaded before
  the stale-image cleanup, so a missing, unreadable or malformed `.lyp`
  exits `1` with a path-specific error through the usual envelope and
  leaves whatever the directory already held in place.
- **The palette's names reach only the image.** The report's `layers[].name`
  stays what the stream carries, since `--lyp` changes only what is drawn.
  To get a palette's layer names in JSON, run
  [`klt layers <file> --lyp <table.lyp>`](layers.md) on the same layout
  (issue #11009).

## Built-in palettes (`--preset showcase --pdk <deck>`)

`--preset showcase` with `--pdk <deck>` (issue #9383) renders with a curated
`.lyp` that ships with `klt` as package data
(`klayout_tools/render_presets/showcase_<deck>.lyp`, one file per deck), so a
community-shareable top-level image needs no hand-written palette. The file
is loaded through the `--lyp` path above — KLayout's own
`load_layer_props()`, the same visibility rules, the same `--layers`
interplay — so everything in "Layer properties" applies to a preset as well,
and `--preset` cannot be combined with `--lyp`.

Only the layer numbers and names come from the PDKs; the colors are `klt`'s
own. Every entry name leads with its role:

| Role      | What it draws                                                 |
| --------- | ------------------------------------------------------------- |
| substrate | the core substrate and the wells, drawn first (bottom)         |
| feol      | diffusion/active, implants, poly and the salicide block        |
| via       | the stack's cut layers, all in one grey                        |
| metal     | the metal levels bottom to top, each in a color of its own     |
| padring   | the pad openings, drawn over the top metal                     |
| outline   | the die boundary, frame only (KLayout's hollow dither `I1`)    |

Marker layers are in the palette too, as `marker:` entries with
`visible=false`: they are left out of `overview.png` and get no per-layer
PNG, exactly like a layer a `--lyp` file hides — even when `--layers`
selects them. Which layers are markers depends on the deck, and each file's
header spells it out together with the open-PDK sources the layer numbers
were cross-checked against:

- **sky130** — open_pdks 1.0.605 (`sky130A.lyp`, `sky130A.map`): `pad.drawing`
  76/20 for the padring, `areaid.core`/`areaid.frame` (81/2, 81/3) for the
  core, `li1`–`met5` for the stack. Hidden: the 13 `*/5` `.label` text
  layers, the `*/10` `.blockage` layers and the other layer-81 area markers
  (`areaid.*`, `padCenter.drawing`). The deck has no `*_MK` or `*/222`
  layers.
- **gf180mcu** — open_pdks 1.0.605 (`gf180mcu.lyp`, `gf180mcu.map`): `Pad`
  37/0, `COMP` 22/0, `Metal1`–`MetalTop`. Hidden: every `*/222` DRC output
  marker, every `*_MK` device or cell marker, the rest of the marker datatype
  `*/5` (`*_BLK`, `NDMY`, `PMNDMY`, `OPC_drc`, the `LVS_*`/`DRC_*` helpers,
  …) and the `*/10` `*_Label` layers. `ISOSUB` (23/5), the dielectric-
  isolation drawing layer, sits on the marker datatype and is hidden with
  it; pass `--lyp` with your own palette to show it.
- **ihp-sg13g2** — IHP-Open-PDK v0.3.0 (`sg13g2.lyp`, `sg13g2.map`,
  `sg13g2.lyt`): `dfpad.drawing` 41/0 for the padring (the PDK's DRC deck
  derives `pad` from `dfpad`), `Substrate.drawing` 40/0, `Metal1`–
  `TopMetal2`. Hidden: `DigiBnd.drawing0` 16/10 (the deck's only `*/10`
  layer), the `Recog.*` device-recognition markers and the
  `DigiBnd.drawing`/`DigiSub.drawing` area markers. The deck has no `*_MK`,
  `*/5` or `*/222` layers.

Layers the palette does not mention keep KLayout's default style, as with any
partial `--lyp`: a preset is a starting point for artwork, not a layer
validator — `--pdk` never checks the stream against the deck.

## Excluding fill (`--exclude-cells`, `--exclude-datatypes`)

Both flags are display only, like `--no-labels`: the stream is read once
into memory, the matching cells and datatypes are removed from that copy,
and the images are rendered from it. **The input file is never written** —
its bytes are the same after the run — and nothing is written anywhere
else, no temporary stream included.

- **`layers[]` keeps describing the stream on disk.** Every layer keeps its
  name and its `shapes` count, including a layer whose shapes were all
  excluded, and it still gets its per-layer PNG — blank — with
  `"rendered": true`. To skip those PNGs as well, select the layers you do
  want with `--layers`.
- **`--exclude-cells` removes whole cells.** Every cell whose name matches
  any glob goes, with every instance of it and every cell that was
  reachable only through it; a child cell another kept cell still instances
  survives. `fnmatch` semantics apply: `*` matches any run of characters,
  `?` one character, `[ab]` one of them, case-sensitively, against the cell
  name alone. A glob that matches no cell removes nothing and is echoed
  as given.
- **`--exclude-datatypes` clears shapes.** Every shape on a matching
  datatype, on any layer and in every cell, is cleared. The layers stay
  declared, so the per-layer PNG of a fully cleared layer is written blank.
- **Both refuse to render nothing.** A glob matching the `--top` cell, or
  every top cell of the stream when `--top` is omitted, exits `1` with a
  clean error before any earlier image in the output directory is touched.
  Excluding one of several top cells while `--top` names another is fine.
- **They compose with everything else.** `--layers` still selects among the
  layers that remain, `--lyp` or `--preset` still styles them (a palette
  cannot bring an excluded cell or datatype back), and `--bbox`, `--fit` and
  `--margin-um` frame whatever is left.

## Physical extent (`--bbox`, `--margin-um`)

Coordinates are in micrometres, matching every other `klt` flag that takes a
physical position (e.g. `klt ring-check --region`). Both `requested_bbox`
(the window as given) and `actual_extent` (the window actually rendered,
after aspect-ratio padding) use the same `{left, bottom, right, top}` shape
as `klt cells`' `bbox_um` — see "JSON schema" below.

`requested_bbox` always echoes the `--bbox` window as given; `--margin-um` is
reflected only in `actual_extent`, which is the viewport actually rendered:
the path's box grown by the margin on every side, then padded to
`--width`/`--height`'s aspect ratio about its centre. Without `--top` on a
stream with several top cells, that box is the union over all of them, so
every top cell is in frame. For example, an
18 × 21 µm die on a 220 × 150 canvas with `--margin-um 2` renders
`(−9.33, −2)‑(27.33, 23)`: 22 × 25 µm of frame, the height binding, the width
padded to 25 × 220/150 µm and centred on the die.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON schema
below is the stable contract. Per the project's rules, **breaking (renaming,
removing, or retyping) a field is a breaking change**. New fields may be added
without breaking the contract, so consumers should ignore unknown fields.
`--lyp` and `--overview-only` (issue #9380) add none: the first changes only
what is drawn, and the second is read from `rendered_count: 0` with every
`rendered: false`. `--preset`/`--pdk` (issue #9383) add the always-present
`preset` and `pdk` echoes, `null` when no preset was used.
`--exclude-cells` and `--exclude-datatypes` (issue #9381) add two,
`exclude_cells` and `exclude_datatypes`, each `[]` when the flag was not
given. See
[`docs/json-contract.md`](../json-contract.md) for the envelope shared across
all `klt` commands (`schema_version`, error shape, exit codes).

```json
{
  "schema_version": 1,
  "file": "design.gds",
  "output_dir": "design_dir/renders",
  "width": 1024,
  "height": 768,
  "background": "#ffffff",
  "overview": "design_dir/renders/overview.png",
  "layer_count": 3,
  "rendered_count": 2,
  "requested_layers": null,
  "requested_bbox": null,
  "actual_extent": {"left": 0.0, "bottom": 0.0, "right": 0.03, "top": 0.03},
  "oversampling": 1,
  "margin_um": 0.0,
  "preset": null,
  "pdk": null,
  "exclude_cells": [],
  "exclude_datatypes": [],
  "layers": [
    {
      "layer": 1,
      "datatype": 0,
      "name": "metal1",
      "shapes": 2,
      "annotation": false,
      "path": "design_dir/renders/1_0.png",
      "rendered": true
    },
    {
      "layer": 5,
      "datatype": 0,
      "name": "empty",
      "shapes": 0,
      "annotation": false,
      "path": null,
      "rendered": false
    },
    {
      "layer": 66,
      "datatype": 20,
      "name": null,
      "shapes": 3,
      "annotation": false,
      "path": "design_dir/renders/66_20.png",
      "rendered": true
    }
  ]
}
```

### Top-level fields

| Field             | Type            | Description                                                        |
| ----------------- | --------------- | -------------------------------------------------------------------- |
| `schema_version`  | integer         | Version of this command's JSON shape (starts at `1`; per-command). |
| `file`            | string          | The input path exactly as provided on the command line.            |
| `output_dir`      | string          | The resolved output directory PNGs were written into.              |
| `width`           | integer         | Image width in pixels, as requested (or the default).              |
| `background`      | string          | Canvas color, as requested (or the default `#ffffff`).             |
| `overview`        | string          | Path to the all-layers composite PNG (`overview.png`).             |
| `height`          | integer         | Image height in pixels, as requested (or the default).             |
| `layer_count`     | integer         | Number of entries in `layers` (matches `klt layers`' `layer_count`). |
| `rendered_count`  | integer         | Number of `layers[]` entries with `rendered: true`; always `0` with `--overview-only`. |
| `requested_layers` | array\<[int,int]\> \| null | The `--layers` selection as `[layer, datatype]` pairs, or `null` when `--layers` was omitted. |
| `requested_bbox`  | object \| null  | The `--bbox` window as given (micrometres, `{left, bottom, right, top}`), or `null` when `--bbox` was omitted. |
| `actual_extent`   | object          | The viewport actually rendered (micrometres, `{left, bottom, right, top}`) — the `--fit` result when `--bbox` is omitted, or the `--bbox` window padded to `--width`/`--height`'s aspect ratio when given; in either case grown by `margin_um` on all four sides before that padding. With several top cells and no `--top`, that viewport covers all of them. |
| `labels`          | boolean         | Whether text labels were drawn (`--labels`/`--no-labels`; default `true`). Additive (#8729). |
| `fit`             | string          | The `--fit` mode, `layout` or `geometry` (default `layout`); `actual_extent` reports its result. Additive (#8729). |
| `oversampling`    | integer         | The `--oversampling` factor, `1`–`4` (default `1`); the image size is unchanged by it. Additive (#9382). |
| `margin_um`       | number          | The `--margin-um` frame in micrometres (default `0.0`); `actual_extent` reports the result. Additive (#9382). |
| `preset`          | string \| null  | The built-in palette used (`showcase`), or `null` when `--preset` was omitted. Additive (#9383). |
| `pdk`             | string \| null  | The deck whose `preset` palette was drawn (`sky130`, `gf180mcu` or `ihp-sg13g2`), or `null` when `--preset` was omitted. Additive (#9383). |
| `exclude_cells`   | array\<string\> | The `--exclude-cells` globs as given, in order, without repeats; `[]` when the flag was omitted. Display only: `layers[]` keeps the on-disk shape counts. Additive (#9381). |
| `exclude_datatypes` | array\<int\> | The `--exclude-datatypes` datatypes as given, without repeats; `[]` when the flag was omitted. Display only, like `exclude_cells`. Additive (#9381). |
| `layers`          | array\<object\> | One entry per layer in the stream's layer table (see below).       |

### `layers[]` entries

| Field      | Type             | Description                                                                 |
| ---------- | ---------------- | --------------------------------------------------------------------------- |
| `layer`    | integer          | Layer number.                                                               |
| `datatype` | integer          | Datatype number.                                                            |
| `name`     | string \| null   | Layer name carried in the stream, or `null` for unnamed layers.             |
| `shapes`   | integer          | Shape count for this layer (same semantics as `klt layers`).                |
| `annotation` | boolean        | `true` when `(layer, datatype)` falls in the reserved annotation range (same semantics as `klt layers` — see [`docs/cli/layers.md`](layers.md) → "Semantics and guarantees"). |
| `path`     | string \| null   | Path to the rendered PNG, or `null` if this layer was not rendered.         |
| `rendered` | boolean          | `true` if a PNG was written for this layer: it has `shapes > 0` on disk, is in `--layers` when given, and the palette (`--lyp` or `--preset`) does not hide it. Always `false` with `--overview-only`. Unaffected by `--exclude-cells`/`--exclude-datatypes`, whose layers render blank. |

## Text format

The default `text` format prints the file/output metadata followed by an
aligned table. It is intended for human eyes and its exact layout is **not**
part of the contract — parse the JSON instead.

```
$ klt render design.gds
file: design.gds
output_dir: design_dir/renders
size: 1024x768
layers: 3
rendered: 2
actual_extent: (0.0,0.0)-(0.03,0.03)

layer  datatype  name    shapes  annotation  path
-----  --------  ------  ------  ----------  ------------------------------
    1         0  metal1       2  -           design_dir/renders/1_0.png
    5         0  empty        0  -           -
   66        20  -            3  -           design_dir/renders/66_20.png
```

`requested_layers`/`requested_bbox` lines are only printed when the
corresponding flag was given (and `labels`/`fit` lines only when either
differs from its default), e.g.:

```
$ klt render design.gds --layers '[[1, 0]]' --bbox 0,0,5,5
...
requested_layers: 1/0
requested_bbox: (0.0,0.0)-(5.0,5.0)
actual_extent: (0.0,0.0)-(5.0,5.0)
```

Likewise, an `oversampling:` line is printed only for a factor other than
`1`, a `margin_um:` line only for a positive margin, and `preset:`/`pdk:`
lines only when `--preset` was given:

```
$ klt render design.gds --preset showcase --pdk sky130
...
preset: showcase
pdk: sky130
...
```

An `exclude_cells:` or `exclude_datatypes:` line is printed only when its flag
was given (comma-separated, e.g. `exclude_cells: *_fill_cell,METAL1_FILL`).

## Exit codes and errors

| Exit code | Meaning                                                              |
| --------- | --------------------------------------------------------------------- |
| `0`       | Success — report written to stdout, PNGs written to `output_dir`.     |
| `1`       | The file is missing, unreadable, not a recognisable layout, `--top` names a cell absent from the stream, `--width`/`--height` is not positive, `--background` is not a valid hex color, `--layers` is malformed/empty, `--bbox` is malformed or has `xmax <= xmin`/`ymax <= ymin`, `--margin-um` is negative, the `--lyp`/`--preset` palette cannot be read, the palette options conflict (`--preset` without `--pdk`, `--pdk` without `--preset`, or `--preset` together with `--lyp`), `--exclude-cells` is blank or matches the `--top` cell or every top cell, or `--exclude-datatypes` holds a non-integer or negative value. |
| `2`       | Usage error (missing argument, bad `--format` value, `--oversampling` outside `1`–`4`, an unknown `--preset` or `--pdk` value) — from argparse. |

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

On error, a concise message is written to **stderr** and nothing is written to
stdout (and no PNGs are written). No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt render:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "render", "message": "file not found: missing.gds" } }
  ```

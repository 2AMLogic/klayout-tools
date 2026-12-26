# `klt fill`

Insert density **fill** shapes on a PDK's fill layers. Writes a new layout; the
input is never modified.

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

`<file>` is a GDSII or OASIS stream. A [Magic layout](rescale.md#magic-input)
is refused, as it is in every verb.

## JSON

Shared envelope (`docs/json-contract.md`). Per layer: `layer`, `fill_layer`,
`fill_shape_count`, `density_before` / `density_after` (`min`/`max`/`mean`
over the window tiling), and `target_reached` (`true`/`false`, `null` without
`--target-density`; `false` when geometry cannot reach the target). Exit `0`
on success, `1` on a failure to run.

## Magic output

An `-o` name that selects KLayout's Magic writer -- `out.mag`, `out.MAG` or
`out.mag.gz` -- exits `1` before the input is read (issue #10748), with one
error envelope on stderr and nothing on stdout. Nothing in the output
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
coupling-aware, and fills only the layers in its table. Run
`klt drc --deck <pdk>` on the output to confirm no new violations.

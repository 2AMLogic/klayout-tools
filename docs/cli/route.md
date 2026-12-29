# `klt route`

Route between **the pins of an already-placed layout**. Given a layout whose
top cell instantiates cells, `klt route` derives each endpoint of each net
from a text label or a position inside a direct child instance, routes the net
with the `klt gen-compose` router (unchanged), optionally writes the routed
layout, and reports every positive-area overlap between a drawn route and
foreign metal.

Built from the design in
[`docs/design/route-labelled-pins-spike.md`](../design/route-labelled-pins-spike.md):
nets of two or more pins, one routing layer, pins on direct child instances of
the top cell.

```
klt route <request.json> [--format text|json]
```

Like `klt gen-compose` and `klt lvs`, the input is a request document. Relative
paths resolve against the request file's directory. An unknown top-level
field is an application error naming it and the known fields; the one
exception is the annotation key `_comment` (issue #10096), which is accepted
and ignored so a generated request can carry its own re-run instruction. Its
value may be any JSON value and is never read, validated or echoed. Nothing
else is exempt — `_typo` is an unknown field like any other.

## Request

```json
{
  "layout": { "gds_path": "top.gds", "top_cell": "chip_top" },
  "pdk": { "variant": "sky130A" },
  "routing": { "layer_role": "metal2", "width_um": 0.6 },
  "nets": [
    {
      "net": "VREF",
      "pins": [
        { "cell": "adc_0", "label": "VREF", "layers": [{ "layer": 68, "datatype": 5 }] },
        { "cell": "ldo_0", "label": "VOUT", "layers": [{ "layer": 68, "datatype": 5 }],
          "direction_deg": 180 },
        { "cell": "ldo_0", "x_um": 12.0, "y_um": 40.0 }
      ]
    }
  ],
  "options": { "overlap_check": "report", "output": "top_routed.gds" }
}
```

- `layout.top_cell` is optional when the layout has exactly one top cell.
- `routing.layer_role` is a `klt gen` layer role (the same names
  `gen-compose`'s `routing.layer_role` accepts); `width_um` must clear the
  deck's minimum width. Every net stays on this one layer (`cross_block_layer_role`
  and the automatic plane climb are not exposed).
- `nets[].pins` has **two or more** entries; fewer is a request error. Each
  entry is one of two shapes, never a mix of both:
  - a **label pin**: `label` plus `layers` (and the optional `access` object,
    the `ports_from_labels` landing-search block), resolved with the same
    label-to-net search as `gen-compose`'s `ports_from_labels`.
  - a **position pin**: `x_um` and `y_um`, in micrometres in the named cell's
    **own local frame** (un-oriented, un-translated -- where a text label
    inside that cell sits, and the frame `gen-compose`'s `blocks[].cell.ports[]`
    uses). The point must sit on a metal of the PDK deck's stack; pass the
    optional `layer` (`{"layer": L, "datatype": D}`, a deck metal) when
    unconnected metals overlap there. Without `layer`, the route layer is the
    preferred metal when the stack reaches it at that point, else the highest
    metal hit.
- `direction_deg` (0/90/180/270, optional, default 0) is the direction the
  route leaves a label or position pin in the **top-cell frame**. For example,
  a pin with direction 0 leaves toward +x even when its instance is mirrored.
- `pins[].cell` names a **direct child instance of the top cell**. GDS stores no
  instance names, so an instance is addressed by its master cell name when only
  one direct instance uses that master, and always as `<master>#<k>` (`k` = 0-based
  position among that master's instances). A bare name shared by several
  instances fails with `error.code: "ambiguous_instance"`.
- Naming only one distinct pin in a net (for two entries or more) draws a
  zero-length route at that pin with its net label and any required via stack;
  when a multi-pin net also includes other pins, repeated entries share one
  connection in the spanning tree. Pins on
  one cell count as the same when their **resolved** ports agree: the
  child-local point (on the layout's DBU grid), the metal, the landing pad an
  `access` search chose (`width_um` and via array) and `direction_deg`. How a
  pin is spelled does not matter, so one pad named by its label and again by
  its `x_um`/`y_um` (in either order, on any supported transform) is one pin:
  no zero-length leg, no second via stack, and the net label sits where it
  would with one spelling. Every spelling is still resolved and validated on
  its own, and each `endpoints[]` record keeps the spelling it was requested
  with. An omitted `direction_deg` is its default of 0, so it agrees with an
  explicit `0`. The same cell and point on two different metals (`layer`), a
  different point on the same pad, or a different `direction_deg` is two pins,
  each routed on its own -- in the same net or in different nets.
- `options.overlap_check`: only `"report"` (the default) is supported in this
  slice. `options.output` is optional; omitted means a dry run that routes and
  reports without writing a layout. The output is a new file holding the input
  layout plus the routed metal on the top cell; instances are untouched, and
  the input keeps its bytes (see "The input is never the output" below). Name
  a GDSII (`.gds`) or OASIS (`.oas`) file; [Magic output](#magic-output) is
  refused. A net of three or more pins is drawn as one tree over its pins and
  carries **one** net label.

Instances placed at R90/R270 (or mirrored+rotated), magnified, or as arrays are
rejected when a pin names them (`error.code: "unsupported_orientation"`); the
supported transforms are none, mirror-x, mirror-y and rotate-180. A
[`klt gen-compose`](gen-compose.md) output can contain R90/R270 instances
(`blocks[].orientation` `"rotate_90"` / `"rotate_270"`); pins on those cannot
be routed here.

Position-pin errors carry a `code`: `unknown_pin` when the point sits on no
deck metal (with `layer`: on no shape of that metal), `ambiguous_pin` when it
touches more than one unconnected metal and no `layer` names one. A `layer`
that is not a metal of the deck's stack is a plain request error.

## The input is never the output

`options.output` is followed to the file it names, and a request whose output
is the input layout is refused before the layout is read. That covers the
input's own path, another spelling of it (`./top.gds`), a symbolic link to it,
a hard link to it and a `~/` path. Each exits `1` with `request.options.output
must differ from request.layout.gds_path: klt route writes a copy, it never
edits the input in place`; no file is written and the input keeps its bytes. A
separate output works as before.

`klt route` has no in-place mode. To rewrite a layout file with edits, use
[`klt draw`](draw.md) with `-o` set to `base_gds`, which documents that case.

## Magic output

An `options.output` name that selects KLayout's Magic writer -- `out.mag`,
`out.MAG` or `out.mag.gz`, in any directory -- exits `1` before the layout is
read (issue #10753), with one error envelope on stderr and nothing on
stdout. No file is written: neither the output nor the cell files beside it,
which KLayout's Magic writer would otherwise write under each cell's own
name.

Before, the name was handed to that writer. With an input carrying Magic's
`lambda` metadata, `klt route` exited `0` with `status: "clean"` and rewrote
every cell file beside the output -- `CHIP.mag`, `A.mag` and `B.mag` of an
unrelated Magic design in that directory included. With any other input it
exited `1` and left a 0-byte file at the output.

The refusal is the one `klt cut` and `klt fill` make ([Magic
output](cut.md#magic-output)). Name a GDSII (`.gds`) or OASIS (`.oas`)
output instead. A dry run names no output and is unaffected.

## Report

Emitted through the shared envelope (`docs/json-contract.md`).

```json
{
  "schema_version": 1,
  "status": "clean | unrouted | overlaps",
  "layout": { "gds_path": "top.gds", "top_cell": "chip_top" },
  "output": { "gds_path": "top_routed.gds", "cell_name": "chip_top" },
  "dbu_um": 0.001,
  "routes": [
    { "net": "VREF", "status": "routed",
      "layer": { "layer": 68, "datatype": 20 }, "width_um": 0.6, "length_um": 334.2,
      "legs": [
        { "points_um": [[12.0, 40.0], [12.0, 90.0], [60.0, 90.0], [60.0, 40.0]],
          "length_um": 148.0,
          "endpoints": [ { "cell": "adc_0", "label": "VREF", "x_um": 12.0, "y_um": 40.0 },
                         { "cell": "ldo_0", "label": null, "x_um": 60.0, "y_um": 40.0 } ] },
        { "points_um": [[60.0, 40.0], [60.0, 55.0], [196.2, 55.0], [196.2, 90.0]],
          "length_um": 186.2,
          "endpoints": [ { "cell": "ldo_0", "label": null, "x_um": 60.0, "y_um": 40.0 },
                         { "cell": "ldo_0", "label": "VOUT", "x_um": 196.2, "y_um": 90.0 } ] }
      ],
      "endpoints": [ { "cell": "adc_0", "label": "VREF", "x_um": 12.0, "y_um": 40.0 },
                     { "cell": "ldo_0", "label": "VOUT", "x_um": 196.2, "y_um": 90.0 },
                     { "cell": "ldo_0", "label": null, "x_um": 60.0, "y_um": 40.0 } ] }
  ],
  "unrouted_nets": [ { "net": "X", "reason": "..." } ],
  "overlaps": [
    { "net": "VREF", "layer": { "layer": 68, "datatype": 20 },
      "foreign_owner": { "cell": "adc_0#0", "net": null },
      "overlap_bbox_um": { "x0": 90.0, "y0": 89.7, "x1": 95.4, "y1": 90.3 },
      "overlap_area_um2": 3.24 }
  ]
}
```

`output` is `null` on a dry run. `status` is the verdict of record: `overlaps`
when `overlaps[]` is non-empty (even if some other net is also unrouted),
else `unrouted` when `unrouted_nets[]` is non-empty, else `clean`.

One `routes[]` row per routed net, in request order. `endpoints` lists the
net's pins in request order with placed top-cell coordinates; `label` is the
label text, or `null` for a position pin.

- A **two-pin net** reports its single path as top-level `points_um`
  (`net`, `status`, `layer`, `width_um`, `length_um`, `points_um`,
  `endpoints`), exactly as before.
- A **net of three or more pins** omits top-level `points_um` and reports
  `legs[]` instead: one entry per drawn leg, each with its own `points_um`,
  `length_um` and the two `endpoints` it joins. `length_um` on the row is the
  sum over `legs[]`. The legs are a spanning tree over the pins (nearest-first,
  the same search `gen-compose` uses), all on the row's `layer` and `width_um`.

A net is routed all or nothing: when its pins cannot all be joined, it appears
in `unrouted_nets[]` (with the router's reason) and none of its legs is drawn
or reported in `routes[]`.

### Foreign geometry

For each routed net, the drawn footprint of all its legs (backbone, via-drop
pads on the route layer, stub-widen boxes -- the primitives `gen-compose`
draws) is merged and intersected, on the route layer, with the flattened
layout **minus the net's own connected shapes at every one of its pins** (the
`LayoutToNetlist` extraction `ports_from_labels` uses). Touching is not an
overlap; positive area is. A net's legs meeting at a shared pin are one
conductor, never an overlap. Footprints of nets already routed earlier in the
same request count as foreign too (`foreign_owner.cell: null`, `net` = that
net).

`foreign_owner.cell` is the instance id containing the shape, or `null` for
top-level geometry; `net` is the extractor's net name, or `null` when it has none.

This is a diagnostic like the router's own checks; `klt drc` remains
authoritative for spacing and rule compliance. Spacing violations are not
reported in this slice. Only the route layer is checked (landing pads on other
layers are not).

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | every net routed, no overlaps (`status: "clean"`) |
| 1 | application error: unreadable request/layout, unknown instance or label, unknown or ambiguous pin position, ambiguous instance, unsupported orientation, `options.output` selecting Magic output or naming the input layout, bad request (error envelope) |
| 2 | usage error (argparse) |
| 3 | report emitted, but `unrouted_nets[]` or `overlaps[]` is non-empty |

## Known limits

- The router's obstacle check is **bbox-level**: a third instance whose bounding
  box sits on the straight path is detoured around (or the net is reported
  unrouted), even where its real metal is elsewhere on that layer. Overlaps
  therefore mostly come from top-level geometry, from shapes of the endpoint
  instances themselves, and from earlier nets.
- Connectivity for the overlap pass runs on a flattened scratch copy of the
  layout, so cost scales with the flattened size of the top cell.
- Routes do not avoid each other: a later net that crosses an earlier one is
  routed and reported in `overlaps[]`, not detoured.
- Nested instance transforms are a later slice.

# `klt socket-check`

Check a GDSII or OASIS layout file against a **socket/template descriptor**
-- a JSON contract declaring the outline, named pins, reserved layers, and
numeric interface budgets a block's layout must fit -- and report each
mechanically-checkable class of violation as structured data.

```
klt socket-check <file> --socket <descriptor.json> [--top <cell>]
                 [--require-power-ports] [--edge-band-um UM] [--format text|json]
```

- `<file>` -- path to a GDSII (`.gds`) or OASIS (`.oas`) file. KLayout
  auto-detects the stream format on read; the extension is not authoritative.
- `--socket` -- required. Path to a socket descriptor JSON file (see
  [Descriptor schema](#descriptor-schema) below). Not validated by argparse --
  a missing, unreadable, or malformed descriptor exits `1` with a clean error
  rather than argparse's usage-error exit `2`. A numeric field carrying a
  non-finite value (`Infinity`, `-Infinity` or `NaN`, which Python's JSON
  reader accepts but strict JSON does not) is refused the same way, naming
  the field (issue #8657). So is a `[layer, datatype]` pair whose layer
  number or datatype lies outside `0..2147483647` (issue #10966; see
  [Descriptor schema](#descriptor-schema)). So is a coordinate too large for
  the layout (issue #10959): KLayout's coordinates are signed 32-bit integers, so once
  divided by the layout's `dbu_um` every `outline` corner and each pin's `x`,
  `y` and `tolerance_um` must lie within ±2147483646 database units
  (±2147483.646 um at a 0.001 um database unit) -- the range that still
  leaves room for the probe one database unit either side of a pin's
  position. The error names the field and the range for that layout, and a
  signal pin is refused exactly like a supply pin.
- `--top` -- top cell to check when the stream has more than one; omit to
  check every top cell (today's default, unchanged). Every check is scoped
  to that cell's own hierarchy -- itself plus every cell it calls, directly
  or indirectly -- including `reserved_layers`, which otherwise walks the
  whole stream regardless of top cell. A named cell absent from the stream
  exits `1` with a clean error.
- `--require-power-ports` -- run the [`power_ports`](#power_ports) check
  even when the descriptor declares no `power_ports` object (issue #2839).
- `--edge-band-um` -- the `power_ports` edge band in micrometres,
  overriding the descriptor's `power_ports.edge_band_um`. Must be finite and
  non-negative; `inf`, `-inf` and `nan` exit `1` with a clean error.
- `--format` -- `text` (default, a human-readable summary) or `json`.

## Why this is a separate verb from `klt precheck`

`klt precheck` (issue #245) runs a **PDK-generic** layout-hygiene battery: off-
grid geometry, zero-area polygons, cell-name hygiene, an optional layer
whitelist, and pin labels landing on drawn geometry. Its checks apply to any
layout on a given PDK, independent of any specific block's interface.

`klt socket-check` runs a different, **block-specific** battery: does *this*
layout fit *this* block's declared socket -- its outline, its named pins at
their declared positions/layers, and its reserved layers. The two verbs check
orthogonal things and share no code beyond both operating on
`klayout.db.Region`/`Layout`/`Texts` primitives.

## Motivation

Nothing else in this toolkit can answer "does this layout fit its socket?"
mechanically. Pin positions/layers, outline, reserved layers, and interface
budgets otherwise exist only as prose in a spec. `klt gen`'s generators emit a
`ports` dict describing their own output (self-authored metadata a caller can
trust only as far as it trusts the generator) -- `klt socket-check` instead
reads the actual drawn geometry and text labels back out of a real
GDS/OASIS stream and diffs them against a declared, independent contract.

A future `klt gen-compose` placement pass, or an S2 architecture-partition
design stage, could emit/consume the same descriptor -- see
[`docs/schemas/socket.schema.json`](../schemas/socket.schema.json)'s own
description -- but no such integration exists yet; this verb only checks.

## Engine

`klt socket-check` runs fully headless via the pip `klayout` package's native
batch database API (`klayout.db`) -- direct shape/text iteration and
`kdb.Texts` collection, the same primitives `klt precheck` uses (no
`Region.*_check()` design-rule primitives, unlike `klt drc`). No dependency on
the standalone `klayout` application binary.

## Descriptor schema

A socket descriptor is a JSON document validated against
[`docs/schemas/socket.schema.json`](../schemas/socket.schema.json) (draft
2020-12 JSON Schema). Minimal example:

```json
{
  "schema": "klt.socket/1",
  "name": "example_block",
  "outline": { "x0": 0.0, "y0": 0.0, "x1": 10.0, "y1": 10.0 },
  "pins": [
    { "name": "VDD", "layer": [67, 20], "x": 1.0, "y": 1.0, "tolerance_um": 0.01 }
  ],
  "reserved_layers": [[64, 20]],
  "budgets": [
    { "name": "signal_r_max", "value": 500, "unit": "ohm", "notes": "worst-case corner" }
  ]
}
```

- `schema` -- optional; if present must be `"klt.socket/1"`.
- `name` -- optional human-readable block name, echoed back as
  `socket_name` in the response.
- `outline` -- **required**. `{x0, y0, x1, y1}` in micrometres, the same
  coordinate space `pins[].x`/`pins[].y` use. `x1 > x0` and `y1 > y0` are
  enforced.
- `pins` -- optional (default `[]`). Each entry: `name` (the published pin
  name -- and, unless `label` is given, the expected label text), `layer`
  (`[layer, datatype]` the label is expected on), `x`/`y` (expected
  position, micrometres), and optionally `tolerance_um` (default `0`, exact
  match), `width_um`/`height_um`, and `direction`/`use`.

  **`label`** (issue #8370) -- optional (`null` = absent): the physical text
  drawn in the layout when it differs from the published `name`, for a block
  whose internal labels (per-cell role names, say) are not its
  integrator-facing contract. The `pins` check and the `power_ports` facts
  match on `label` when it is given, else on `name`; diagnostics, the LEF
  `PIN <name>` and `klt lef-abstract`'s report keep using `name`. Several
  pins may share one `label` (one `ROLE_VDD` text at each of two supply
  locations, published as `PORT0`/`PORT1`): each is told apart by its own
  position and layer, which is why this is a per-pin field and not a
  document-wide `label -> name` map.

  **`width_um`/`height_um`/`direction`/`use` are descriptive metadata only in
  this version** -- `klt socket-check` never checks any of them against
  drawn geometry (see [Scope](#scope-what-is-and-isnt-mechanically-checked)
  below); `direction`/`use` are LEF's own `PIN DIRECTION`/`USE` vocabulary
  (`direction` in `INPUT`/`OUTPUT`/`INOUT`/`FEEDTHRU`, `use` in
  `SIGNAL`/`ANALOG`/`POWER`/`GROUND`/`CLOCK`), consumed by
  [`klt lef-abstract`](#lef-translation) when present.
  A pin may also name `metal_layer` (`[layer, datatype]`, issue #2839): the
  layer carrying its drawn conductor when that differs from the label
  `layer` (sky130 labels met1 on `68/5` over conductor on `68/20`). Used only
  by the `power_ports` check, and then as the one conductor layer searched.
  Optional: without it the conductor is looked up on `layer` first and, when
  `layer` carries none under the label, on the other datatypes of the same
  GDS layer number -- so a pin declared on a label-purpose datatype finds
  its strap on the drawing datatype with no `metal_layer` at all (issue
  #9154; see [`power_ports`](#power_ports)).

  **`conductor_only`** (issue #10916) -- optional (`null` or `false` =
  absent): `true` marks an entry that stands for drawn conductor, not a
  label. A supply on a long rail needs a second `VDD` entry for
  [`klt lef-abstract`](lef-abstract.md) to write that rail as a second
  `PORT` of the `PIN`, and nothing is labelled at that landing; graded as a
  label, the entry failed `pins` although `lef-abstract` drew it. Marked
  `conductor_only`, the [`pins`](#pins) check instead requires a drawn
  polygon containing the entry's exact `(x, y)`, looked up on the same
  layers as a `power_ports` port's conductor: `metal_layer` when declared,
  else `layer` and then the other datatypes of that GDS layer number.
  [`klt lef-abstract`](lef-abstract.md#pins) applies the same point test
  but searches a different, layer-map-driven set of layers, so this
  entry's `pins` verdict does not predict that verb's `geometry_source`
  (issue #11190; see [`pins`](#pins)). The
  entry's [`power_ports`](#power_ports-block) fact carries
  `conductor_only: true` and waives only the label gate. The combination is
  a descriptor error (exit `1`) unless `label` is absent or `null`,
  `tolerance_um` is `0` or absent (`lef-abstract` matches the exact point),
  `metal_layer` -- when given -- is on the same GDS layer number as `layer`
  (`lef-abstract` never reads `metal_layer` and searches from `layer`, so a
  conductor it can only reach through `metal_layer` would not be drawn), and
  another entry of the same `name` is an ordinary labelled one, so every
  published pin keeps one label check. `klt lef-abstract` does not read the
  field: its LEF is byte-identical with and without it.
- `reserved_layers` -- optional (default `[]`). A list of `[layer,
  datatype]` pairs forbidden to this block.
- `budgets` -- optional (default `[]`). Arbitrary named numeric interface
  budgets: `{name, value, unit, notes?}`. **Never mechanically verified** --
  see [Scope](#scope-what-is-and-isnt-mechanically-checked).
- `power_ports` -- optional (issue #2839). Requests the
  [`power_ports`](#power_ports) check and sets its parameters:
  `{edge_band_um?, edges?, allowed_layers?}`. Present (even `{}`) means
  "run it"; omitted or `null` leaves it skipped unless
  `--require-power-ports` is given.

**Layer pairs.** Every `[layer, datatype]` pair in a descriptor --
`pins[].layer`, `pins[].metal_layer`, `reserved_layers[]` and
`power_ports.allowed_layers[]` -- names two integers in `0..2147483647`,
whichever position each sits in. The upper bound is KLayout's signed 32-bit
storage: the `power_ports` facts look a supply pin's layer up in the layout
database, which cannot hold a larger number, and before issue #10966 that
lookup ended in a Python traceback instead of a report. A negative value
names no stream layer, and was merely never matched before the same fix made
it a descriptor error. A pair outside the range now exits `1` with a clean
error naming the field and the offending component, whatever the pin's
`use` -- for example `socket descriptor 'pins[0].layer' must be a [layer,
datatype] pair of integers in 0..2147483647 (got 3000000000 as its layer
number)`. `2147483647` itself is accepted. The stream formats' own
layer-number limits (GDSII `0..65535`, OASIS `0..2^32-1`) are not checked,
and `klt lef-abstract`, which loads the same descriptor, refuses the same
pairs.

## Scope: what is (and isn't) mechanically checked

Of a socket descriptor's four original fields, three are geometric and genuinely
checked -- `pins`, `outline`, `reserved_layers`. (A pin's `use` is also
consumed by the opt-in `power_ports` check, issue #2839, to decide which
pins are supplies.) The fourth, `budgets`, is
**not**: verifying a signal path's maximum resistance/capacitance/current
against a drawn layout needs parasitic-extraction or simulation data this
checker does not have (`klt extract --parasitics` produces a first-order
lumped estimate, but wiring that comparison in is out of scope for this
verb). Rather than half-implementing a budget check that can't actually run,
`klt socket-check` reports every declared budget back verbatim with a
`"declared_unverified"` status -- present in the response for downstream
tooling to see, never affecting the overall `status`.

Similarly, a pin's `width_um`/`height_um` describe the pin's expected
footprint (useful to a future `klt gen-compose` placement consumer) but are
not checked against the drawn geometry underneath the label in this version.

## LEF translation

A socket descriptor is also the input to
[`klt lef-abstract`](lef-abstract.md) (issue #438, Epic #393 Phase 2
Capability A), which turns a block's GDS + this descriptor into a LEF
abstract (`MACRO` block with `PIN`/`OBS` sections) OpenROAD can place as a
hard macro alongside standard cells (`klt place-and-route`'s
`request.macros` field). Summary field-by-field mapping (full detail,
including the pin-geometry drawn/synthesized fallback and the obstruction
derivation, lives in [`klt lef-abstract`'s own doc](lef-abstract.md#socket-descriptor-to-lef-macro-translation)):

| Socket descriptor field | LEF translation |
| --- | --- |
| `outline` | The macro's `ORIGIN 0 0` + `SIZE`. |
| `pins[]` | One `PIN <name>` per distinct published `name` — a net exposed at two pad positions is two `pins[]` entries sharing a name, emitted as a single `PIN` with one `PORT` per entry that has port geometry. The LEF carries the published `name`; a pin's `label` (issue #8370) is only the layout text `klt socket-check` matches, never written to the LEF. A `conductor_only` entry (issue #10916) is the same kind of second landing with no label at its position: `lef-abstract` does not read the field and resolves the entry like any other; it only tells `klt socket-check` to grade that entry against drawn conductor at its position instead of a label. Both verbs apply the same exact-point polygon test but search different layer sets, so the entry's `pins` verdict does not predict its `geometry_source` (issue #11190; see [`pins`](#pins)). `DIRECTION`/`USE`, `PORT` geometry (drawn, else synthesized — from the descriptor alone under `klt lef-abstract --no-layout`) and the same-name rules: see the [Pins section of the `klt lef-abstract` guide](lef-abstract.md#pins). |
| `reserved_layers[]` | **Not translated** — describes layers reserved *for the integrator*, the opposite of a macro's own `OBS`. |
| `budgets[]` | **Not translated** — no LEF representation for an unverified interface budget. |
| (everything else drawn, on a routing-type layer) | `OBS`, per LEF layer. |

`klt socket-check` itself never emits LEF — this section exists so a reader
of one descriptor understands both consumers without cross-referencing two
documents from scratch.

## Checks

Every run reports exactly four checks, in this order, each with its own
`status` of `"pass"`, `"fail"`, or `"skipped"` (`power_ports` was appended
by issue #2839; the first three keep their positions):

### `pins`

Every declared pin has a text label somewhere in the layout matching its
`name` verbatim, on its declared `layer`, within `tolerance_um` (per-axis,
Chebyshev distance) of its declared `(x, y)`. The text matched is the pin's
`label` when it declares one (issue #8370), else its `name`; a violation
always names the pin by its published `name`. Three distinct failure reasons,
checked in this priority order per pin:

1. **`missing`** -- no text label anywhere in the layout matches the pin's
   text (`label`, else `name`) at all.
2. **`wrong_layer`** -- a matching label exists, but not on the declared
   `layer` (every matching label found is reported under `actual`,
   regardless of position).
3. **`misplaced`** -- a matching label exists on the declared `layer`, but
   not within `tolerance_um` of the declared position (every matching
   label on the right layer is reported under `actual`).

A **`conductor_only`** entry (issue #10916) is not looked up as text. It
passes when a drawn polygon on its conductor layers -- `metal_layer` when
declared, else `layer` and then the other datatypes of that GDS layer
number, the same search the [`power_ports`](#power_ports) facts make --
contains its exact `(x, y)`: the polygon itself, edges inclusive, never its
bounding box alone. Otherwise it is one violation, reason
**`no_drawn_geometry`**.

**The verdict does not predict what [`klt lef-abstract`](lef-abstract.md#pins)
does with the same entry** (issue #11190). Both verbs apply the same test
to the entry's exact `(x, y)` -- a drawn polygon contains it, the polygon
itself with edges inclusive, never its bounding box alone -- but each verb
tests that point against a different set of candidate layers:

- `klt socket-check` reads no layer map. It searches `metal_layer` when
  declared, else `layer` and then every other datatype of that GDS layer
  number present in the layout, whatever its purpose and whether or not a
  PDK layer map lists it.
- `klt lef-abstract` ignores `metal_layer`. It resolves `layer` to a
  routing LEF layer through the PDK's KLayout layer map -- through another
  datatype of that GDS layer number when the declared pair is not in the
  map -- then searches the declared pair (whether or not the map lists it)
  followed by every GDS pair, on **any** layer number, that the map assigns
  to that LEF layer. No other pair the map leaves out is searched.

So take a layout-backed `lef-abstract` run whose entry resolves to a routing
LEF layer and declares no `metal_layer`. A polygon on the declared pair at
the point then satisfies both verbs. With no conductor on the declared pair
there, the two verbs can disagree in either direction:

| Conductor at the point only on | `klt socket-check` `pins` | `klt lef-abstract` |
| --- | --- | --- |
| another datatype of the same GDS layer number that the layer map does not list | **passes** for that entry -- the PDK-free sibling search finds it | `geometry_source: "synthesized"`, with a `warnings[]` entry naming the layers it searched; the `PORT` is a placeholder, not that conductor |
| a different GDS layer number that the layer map assigns to the same LEF layer | **fails** for that entry with `no_drawn_geometry` | `geometry_source: "drawn"` from that conductor |

Read the `pins` verdict as "conductor under the entry on the layers this
verb can see", and `geometry_source` as what the LEF `PORT` was built from;
a consumer that needs both must read both reports rather than infer one
from the other. (An entry whose `layer` resolves to no routing LEF layer
is a separate case: `lef-abstract` reports `geometry_source: "none"` and
writes no `PORT`, whatever this check found.)

**Skipped when the descriptor declares no `pins`.**

### `outline`

Every drawn shape (polygon, box, or path -- text labels are not "drawn
geometry" for this check; a stray/misplaced label is a `pins` concern) across
every layer and every top cell falls entirely within the descriptor's
`outline` bounding box. Always runs (`outline` is a required descriptor
field).

### `reserved_layers`

No shape is drawn on a `(layer, datatype)` pair listed in the descriptor's
`reserved_layers`. A layer present in the input stream's layer table with
zero shapes is not a violation -- only actual usage is flagged. **Skipped
when the descriptor declares no `reserved_layers`.**

### `power_ports`

**Provisional** (issue #2839): the GDS half of the proposed T1 item 11
port-accessibility amendment (2AMLogic/product#134, unratified). A
**supply pin** is a declared pin whose `use` is `POWER` or `GROUND` --
declared, else [`klt lef-abstract`](lef-abstract.md)'s own name heuristic
(`VDD`/`VPWR`/`VCC`/`VPB` -> `POWER`, `VSS`/`VGND`/`GND`/`VNB` -> `GROUND`),
so this check and the emitted LEF never disagree about which pins are
supplies. A supply pin's label is looked up by the [`pins`](#pins) check's
own rule (`label`, else `name`; issue #8370), so a port published under a
name other than its layout text is still found. An entry marked
`conductor_only` (issue #10916) has no label: its port waives only the label
gate (`label_found` stays `false` and `label_reason` is `null`), and still
needs drawn conductor under its position to pass every gate after it. For
each supply pin the port is the merged, connected drawn conductor that
touches the declared position, looked up on the pin's `metal_layer` when it
declares one, else on its `layer`.

**Sibling-datatype fallback** (issue #9154). Without a `metal_layer`, and
when `layer` carries no conductor at the position, the other datatypes of
the same GDS layer number present in the layout are tried -- datatype 20
first, then ascending, the preference `klt lef-abstract` gives a sibling
datatype -- and the first whose conductor touches the position is the port.
A PDK that splits a routing layer into a drawing datatype and a label
datatype (gf180mcu `34/0` and `34/10`; sky130 `68/20` and `68/5`) therefore
needs no `metal_layer` for a pin declared on the label datatype, and this
verb agrees with [`klt lef-abstract`](lef-abstract.md), which finds the same
strap through the PDK layer map. The fallback is PDK-free -- `klt
socket-check` reads no layer map and cannot tell a drawing datatype from
any other purpose -- so it is bounded by the label position, not by layer
meaning: only a shape touching the declared position counts, the drawing
datatype is the first tried, and a label with nothing but a pin- or
blockage-purpose rectangle under it resolves to that rectangle. Read
`metal_layer_source` to see which datatype supplied the port. An explicit
`metal_layer` is never overridden, even when it is empty.

The port is **edge-accessible** when, on at least one counted
edge, its bounding box lies within `edge_band_um` of the outline (inclusive)
**and** the approach channel -- the strip from the port to that edge, as
wide as the port -- holds no other conductor on the same layer, so an
integrator can land a wire from outside the outline without crossing
another net's metal.

The check fails with one violation per supply **name** that has no
edge-accessible port (`{"pin", "reason", "use"}`; `reason` is that name's
furthest-progressing port's: `missing_label`, `no_drawn_geometry`,
`interior_only`, `channel_blocked`, or `layer_disallowed`), plus
`{"pin": null, "reason": "no_power_pin" | "no_ground_pin"}` when no supply
pin has that `use`.

| Parameter | Default | Meaning |
| --- | --- | --- |
| `edge_band_um` | `0` | Max distance (um) from the port's shape to an outline edge. `0` = must touch the outline: the strictest, PDK-independent choice while the amendment's band is open (its draft proposes one minimum metal pitch). **Provisional.** |
| `edges` | all four | Which edges count: `left`/`bottom`/`right`/`top`. |
| `allowed_layers` | `null` | `[layer, datatype]` pairs the port may be on (matched against `metal_layer` -- the layer the conductor was found on -- or the label `layer`); `null` allows any. |

**Skipped unless requested** (descriptor `power_ports` object, or
`--require-power-ports`), so no existing descriptor changes verdict. The
facts behind it are reported in the top-level [`power_ports`](#power_ports-block)
block either way; `klt signoff`'s T1 item 11 re-grades those facts under the
block manifest's own policy (see [`klt signoff`](signoff.md)'s "Item 11 port
accessibility").

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON
schema below is the stable contract. Per the project's rules, **breaking
(renaming, removing, or retyping) a field is a breaking change**. New fields
may be added without breaking the contract, so consumers should ignore
unknown fields. See [`docs/json-contract.md`](../json-contract.md) for the
envelope shared across all `klt` commands (`schema_version`, error shape,
exit codes).

Unlike `klt drc`/`klt precheck` (which report bounding boxes in database
units), `klt socket-check` reports positions/bounding boxes in
**micrometres**, matching the descriptor's own coordinate convention.

```json
{
  "schema_version": 1,
  "file": "design.gds",
  "socket": "socket.json",
  "socket_name": "example_block",
  "dbu_um": 0.001,
  "status": "pass",
  "check_count": 4,
  "checks": [
    { "name": "pins", "status": "pass", "violation_count": 0, "violations": [], "skip_reason": null },
    { "name": "outline", "status": "pass", "violation_count": 0, "violations": [], "skip_reason": null },
    { "name": "reserved_layers", "status": "skipped", "violation_count": 0, "violations": [], "skip_reason": "socket descriptor declares no reserved layers" },
    { "name": "power_ports", "status": "skipped", "violation_count": 0, "violations": [], "skip_reason": "power-port edge accessibility not requested (no descriptor 'power_ports' object, no --require-power-ports)" }
  ],
  "budgets": [
    { "name": "signal_r_max", "value": 500, "unit": "ohm", "notes": "worst-case corner", "status": "declared_unverified" }
  ],
  "power_ports": {
    "requested": false,
    "parameters": { "edge_band_um": 0.0, "edges": ["left", "bottom", "right", "top"], "allowed_layers": null, "provisional": true },
    "outline_um": { "x0": 0.0, "y0": 0.0, "x1": 10.0, "y1": 10.0 },
    "ports": [
      {
        "name": "VDD", "use": "POWER", "use_source": "declared",
        "layer": "67/20", "metal_layer": "67/20", "metal_layer_source": "label_layer",
        "x_um": 1.0, "y_um": 1.0,
        "label_found": true, "label_reason": null, "geometry_source": "drawn",
        "bbox_um": { "x0": 0.0, "y0": 0.5, "x1": 2.0, "y1": 1.5 },
        "edge_distance_um": { "left": 0.0, "bottom": 0.5, "right": 8.0, "top": 8.5 },
        "channel_clear": { "left": true, "bottom": true, "right": true, "top": true }
      }
    ]
  }
}
```

### Top-level fields

| Field             | Type                | Description                                                                 |
| ----------------- | ------------------- | ---------------------------------------------------------------------------- |
| `schema_version`  | integer             | Version of this command's JSON shape (starts at `1`).                       |
| `file`            | string              | The input layout path exactly as provided on the command line.              |
| `socket`          | string              | The `--socket` descriptor path exactly as provided.                         |
| `socket_name`     | string \| null      | The descriptor's own `name` field, or `null`.                               |
| `dbu_um`          | number (float)      | The input layout's database unit in micrometres, same semantics as `klt layers`. |
| `status`          | `"pass"` \| `"fail"`| `"fail"` iff any check's own `status` is `"fail"`. A `"skipped"` check never causes an overall failure. `budgets` never affects this field. |
| `check_count`     | integer              | Always `4` today -- `len(checks)` (`3` before issue #2839 appended `power_ports`). |
| `checks`          | array\<object\>      | One entry per check, always in the order documented above, see below.       |
| `budgets`         | array\<object\>      | One entry per descriptor `budgets[]` item, see below. `[]` when the descriptor declares none. |
| `power_ports`     | object               | Issue #2839 (additive): the parameters in force and per-supply-pin port facts, present whether or not the `power_ports` check ran -- see [below](#power_ports-block). |

### `checks[]` entries

| Field             | Type                                | Description                                                             |
| ----------------- | ----------------------------------- | ---------------------------------------------------------------------- |
| `name`            | string                               | Check name (`"pins"`, `"outline"`, `"reserved_layers"`, `"power_ports"`). |
| `status`          | `"pass"` \| `"fail"` \| `"skipped"`  | `"skipped"` means the descriptor declared no input for this check.      |
| `violation_count` | integer                              | `len(violations)`.                                                     |
| `violations`      | array\<object\>                      | One entry per finding; shape is check-specific, see below. Always `[]` when `status` is `"pass"` or `"skipped"`. |
| `skip_reason`     | string \| null                       | Non-null only when `status` is `"skipped"`.                            |

#### `pins` violations

| Field      | Type            | Description                                                                 |
| ---------- | --------------- | ------------------------------------------------------------------------- |
| `pin`      | string          | The declared pin's published `name` -- never its `label` (issue #8370).   |
| `reason`   | string          | `"missing"`, `"wrong_layer"`, `"misplaced"`, or `"no_drawn_geometry"` -- the last for a `conductor_only` entry whose point no drawn conductor contains (issue #10916). See [Checks](#checks) above. |
| `expected` | object          | `{"layer", "x_um", "y_um", "tolerance_um"}` -- the descriptor's declared values; plus `"label"` only when the pin declares one (issue #8370): the text that was looked up; plus `"conductor_only": true` only for a `conductor_only` entry (issue #10916), for which no text was looked up. |
| `actual`   | array\<object\> | `[]` for `"missing"` and `"no_drawn_geometry"`; otherwise every matching label found: `{"layer", "x_um", "y_um", "cell"}`, sorted by `(cell, layer, x_um, y_um)`. |

#### `outline` violations

| Field     | Type   | Description                                                                 |
| --------- | ------ | --------------------------------------------------------------------------- |
| `cell`    | string | Name of the cell the offending shape is *defined* in (not multiplied through instantiation). |
| `layer`   | string | `"<layer>/<datatype>"`.                                                     |
| `bbox_um` | object | `{"x0", "y0", "x1", "y1"}`, in micrometres, in absolute (top-cell) coordinates. |

#### `reserved_layers` violations

| Field    | Type          | Description                                                    |
| -------- | ------------- | ---------------------------------------------------------------- |
| `layer`  | string        | `"<layer>/<datatype>"` of the reserved layer that has shapes drawn on it. |
| `name`   | string \| null | The layer's own GDS layer-name property, or `null` (GDSII carries no layer-name field, so this is almost always `null` after a write/read round trip -- unlike a `.lyp` file). |
| `shapes` | integer       | Shape count on this layer, summed across all cell definitions.   |

#### `power_ports` violations

| Field    | Type           | Description |
| -------- | -------------- | ----------- |
| `pin`    | string \| null | The supply pin name, or `null` for `no_power_pin`/`no_ground_pin`. |
| `reason` | string         | `"missing_label"`, `"no_drawn_geometry"`, `"interior_only"`, `"channel_blocked"`, `"layer_disallowed"`, `"no_power_pin"`, or `"no_ground_pin"` -- see [`power_ports`](#power_ports). |
| `use`    | string \| null | The supply's `use`. |

### `power_ports` block

| Field | Type | Description |
| ----- | ---- | ----------- |
| `requested` | boolean | Whether the `power_ports` check ran. |
| `parameters` | object | `{"edge_band_um", "edges", "allowed_layers" ("layer/datatype" strings or null), "provisional": true}` -- what the check graded with. |
| `outline_um` | object | The descriptor's outline, echoed so a consumer can map ports into LEF macro-local coordinates. |
| `ports` | array\<object\> | One entry per **supply** pin, sorted by `(name, x_um, y_um)`: `name`, `use`, `use_source` (`"declared"`/`"heuristic"`), `layer` and `metal_layer` (`"layer/datatype"`; `metal_layer` is the layer the conductor was found on), `metal_layer_source` (`"declared"`: the pin's explicit `metal_layer`; `"label_layer"`: its `layer` -- also reported when no conductor was found; `"sibling_datatype"`: the [sibling-datatype fallback](#power_ports) hit, issue #9154), `x_um`/`y_um` (declared position), `label_found` + `label_reason` (the `pins` check's own reason, or `null`), `conductor_only` (`true`, present only on a `conductor_only` entry's port, issue #10916 -- its `label_found` is `false` and `label_reason` `null` because no label was looked up; a consumer re-grading the facts waives the label gate for such a port and no other), `geometry_source` (`"drawn"`, or `"none"` when no conductor touches the position), `bbox_um` (port bounding box, or `null`), `edge_distance_um` (`{"left","bottom","right","top"}`, distance from the port to each outline edge, negative when it crosses it; `null` without geometry), `channel_clear` (per edge, whether the approach channel is free of other same-layer conductor; `null` without geometry). Pure facts: no parameter is applied to them. |

### `budgets[]` entries

| Field    | Type           | Description                                                    |
| -------- | -------------- | ---------------------------------------------------------------- |
| `name`   | string          | The descriptor's declared budget name.                           |
| `value`  | number          | The descriptor's declared numeric value.                         |
| `unit`   | string          | The descriptor's declared unit string.                           |
| `notes`  | string \| null  | The descriptor's declared notes, or `null`.                       |
| `status` | string          | Always `"declared_unverified"` -- see [Scope](#scope-what-is-and-isnt-mechanically-checked) above.     |

## Exit codes

| Code | Meaning                                                     |
| ---- | ------------------------------------------------------------ |
| `0`  | Ran successfully -- every check passed or was skipped, none failed. |
| `1`  | Failed to run -- bad layout file, `--top` names a cell absent from the stream, or a missing/unreadable/malformed `--socket` descriptor (a non-finite number or a coordinate beyond the layout's coordinate range included). |
| `2`  | Usage error (missing argument, bad `--format` value) -- from argparse. |
| `3`  | Ran successfully, at least one check failed.                 |

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `3` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

On error (exit `1`), a concise message is written to **stderr** and nothing
is written to stdout. No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt socket-check:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "socket-check", "message": "file not found: socket.json" } }
  ```

  A coordinate beyond the range reads, for example:

  ```json
  { "schema_version": 1, "error": { "command": "socket-check", "message": "socket descriptor 'pins[0].x' must lie within -2147483.646..2147483.646 um for this layout's 0.001 um database unit (got 1e+300)" } }
  ```

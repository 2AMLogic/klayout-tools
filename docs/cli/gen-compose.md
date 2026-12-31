# `klt gen-compose`

Place a set of already-generated [`klt gen`](gen.md) blocks into one composed
GDS/OASIS cell and route two-pin nets between their named ports — phases 1–2
of Epic #191, the build carried by the accepted spike,
[`docs/design/gen-composition-spike.md`](../design/gen-composition-spike.md)
(section 2 for the contract, section 3 for the build-native-not-wrap routing
decision, section 5 for the phased scope proposal). This document is the
shipped contract; where the two disagree, this document (and the code) win.

Phase 3 (#196) is canary bring-up: this contract, unchanged from phases 1–2,
was run end to end against the real sky130 5T OTA case #164 (Epic #153 phase
4, loop closure) needs — a differential pair, a current-mirror load, and a
tail current source, placed and wired with `connectivity[]` — through
`klt gen-compose` → [`klt extract`](extract.md) → [`klt lvs`](lvs.md) →
[`klt sim`](sim.md). See "Worked example" below for the exact request and
results, and "Known limitations (found during phase 3 bring-up)" for the
routing-geometry and loop-closure gaps the bring-up surfaced that phases 1–2
did not anticipate — filed as friction (#199, #200, #201), not folded into
this document's contract.

```
klt gen-compose <request.json> [--format text|json]
```

Like `klt lvs`/`klt sim`, `klt gen-compose` takes a **request document**, not
positional block file args — it binds an arbitrary number of blocks plus
placement/connectivity/routing/options, richer than a flag line carries
cleanly.

- `<request.json>` — path to a request document (see "Request" below).
- `--format` — `text` (default, a human-readable summary) or `json`.

## Scope (phases 1–2)

- **Placement** — four strategies:
  - `"row"` — a single horizontal row, left to right in caller-declared
    `placement.order`, at a uniform `placement.spacing_um` between adjacent
    blocks.
  - `"explicit"` (#321) — each block in `placement.order` is placed at a
    caller-declared `placement.origins_um[id]` `{x, y}` origin instead of a
    computed row offset, so a genuinely two-dimensional floorplan (arbitrary
    positions, per-pair separation) can be expressed directly rather than
    forced through a single row's uniform spacing. Alternatively (#2410),
    `placement.target_bbox_um[id]` names the `{x, y}` position the block's
    own **bounding box** `(x0, y0)` corner should land at and the verb
    computes the translation (`offset = target − bbox.(x0, y0)`, the same
    anchoring `"row"` applies between neighbours) — the two forms are
    mutually exclusive per request (declaring both, or neither, is an
    application error, exit 1). Reach for `origins_um` when you already
    think in translations (e.g. stacking a block at a known delta from
    another); reach for `target_bbox_um` when you think in absolute
    footprint positions — especially for a library cell whose local origin
    is not its bbox corner (see "Placing a cell out of a library" below).
    `placement.spacing_um` is not read under `"explicit"` — the declared
    origins/targets are the whole placement. **One thing `"explicit"` does
    not do**: it performs no overlap validation of its own — an overlapping
    or abutting pair of declared positions composes successfully; `klt drc`
    remains the rule-compliance authority on the composed output (see
    "Geometry is advisory" below).
  - `"array"` (#1053) — the **one** `blocks[]` entry named in
    `placement.order` is repeated on a regular `rows` x `cols` grid
    (`placement.rows`/`cols`/`row_pitch_um`/`col_pitch_um`, plus an optional
    `placement.origin_um` for the base — row 0, col 0 — tile, defaulting to
    `{0, 0}`), emitted as a **single** hierarchical `kdb.CellInstArray`
    instance rather than `rows * cols` individual placements — see "Array
    placement (a repeated-block regular tiling, #1053)" below. Takes exactly
    one `blocks[]` entry (an `"array"` request with more than one is an
    application error); every tile shares that one entry's own `orientation`
    uniformly (no *per-tile* override).
  - `"compact"` (#8880) — every block in `placement.order` is stacked into
    columns from its own oriented footprint and the shared
    `placement.spacing_um`; the caller declares no origins. Each block goes to
    the first column with vertical room for it (the tallest footprint sets the
    column height), a new column is opened only when none has room, and
    columns are spaced by their widest block plus the gap — see "Compact
    placement (mixed-size blocks stacked into columns, #8880)" below.
  - **Block orientation** (`blocks[].orientation`, #1166) — a per-block
    mirror/rotation, orthogonal to (composes with) every strategy above; see
    "Block orientation (mirror/rotate, #1166)" below.

  `"grid"` is a *different*, still-unimplemented feature reserved by the
  accepted spike for a later phase (a row-wrap layout of *distinct* blocks
  into `placement.cols` columns) — deliberately not the name used for
  `"array"` above, to avoid colliding with that reservation. It is not
  `"compact"` either: that strategy takes no `placement.cols`, deriving its
  column count from the footprints instead.
- **Routing** — point-to-point Manhattan routing between the named ports
  listed in `connectivity[]`, requested by supplying `routing.layer_role`/
  `routing.width_um`. Each 2-pin net is drawn as a native `pya.Path`
  (backbone → corner bends → straight fill) on the resolved
  `routing.layer_role` layer at `routing.width_um` width; `nets[]` reports
  `routed` and `route_length_um` per net. A net the router cannot connect is
  reported in `unrouted_nets[]` (a **partial success**, exit code `3`), not a
  hard failure.
  - **`routing.width_um` is floored by the resolved PDK deck's own
    minimum-width rule (issue #1501).** The floor is looked up in the same
    `ExtractionDeck`/`DrcRule` set `klt drc --deck <family>` judges the
    composed layout with — never a second, private threshold — against the
    requested `routing.layer_role`. A `width_um` narrower than that floor is
    an application error (exit `1`) naming the violated rule id and its
    threshold in µm, rather than silently drawing sub-minimum metal (e.g.
    gf180mcu's `metal1.width.1` = `0.23um` rejects the documented `0.17um`
    default). Each via-drop's own square (`_VIA_DROP_SIZE_UM` by default) is
    floored the same way against the drop's `via_layer`, so a family whose
    via-width minimum exceeds that constant (e.g. gf180mcu's `via1.width.1` =
    `0.26um`) still draws a DRC-clean via.
  - **`routing.cross_block_width_um` is the cross-block plane's own width
    knob, independent of `routing.width_um` (issue #1620).** Before this,
    `routing.width_um` was validated against *both* `routing.layer_role`'s
    floor and (whenever `routing.cross_block_layer_role` was configured) that
    second layer's own floor — so naming a cross-block layer with a stricter
    deck minimum silently forced every net's *primary*-plane routing wider
    too, on a knob the caller never asked to change. `routing.width_um` is
    now validated against `routing.layer_role`'s own floor only, and a leg
    that actually falls back to `routing.cross_block_layer_role` draws at
    `routing.cross_block_width_um` instead — defaulting to that layer's own
    deck minimum when omitted (so a caller wanting "minimum pitch on each
    plane" need not spell either width out), and floored against that
    layer's own minimum-width rule the same way `routing.width_um` is, with
    the identical error shape (naming `routing.cross_block_width_um`, the
    violated rule id, and its threshold). Meaningless, and ignored, without
    `routing.cross_block_layer_role` also configured.
  - **`routing.landing_pad_size_um` is the request-level landing-pad size
    override (issue #5803).** Every via-drop draws a square landing pad on
    each of its `landing_layers` — on the sky130 curated deck a fixed 0.42 µm
    square (sized from the contact-enclosure convention), grown per
    `(landing, via)` pair by the area/enclosure floors #2072/#2074 added
    (and, on gf180mcuC/D top metal, by the native `MT.1`/`MT.4` floors
    #6612/#6645 — see "Via-drop routing" below), and
    independent of `routing.width_um`. A generator whose terminals are pitched
    tighter than that footprint cannot be landed on independently — exactly
    the compatibility wall #5803 records. This field sets the pad side from
    the caller's side: each drawn pair's own deck floor is checked against
    the override once routing has resolved the request's pairs (an override
    below a floor is an application error, exit 1, naming the binding rule id
    and threshold — never a silently grown-back pad), honoured exactly where
    the floors allow, and measured by the route-vs-route collision checks at
    the same size drawing inserts. Omitting it keeps the default pads
    byte-for-byte unchanged. If a pad overlaps another net on an intermediate
    or far layer of a via stack, the rejection names the pad footprint,
    terminal pitch, this override (and, for an intermediate ladder pad,
    `routing.minimal_ladder` below), and the deck's spacing rule when
    available.
    A pad that violates spacing on the route layer without overlapping gets
    the same diagnostic. A literal overlap on the route layer reports
    `crosses already-routed net` even when it involves a pad. For example,
    a pad can cross the other net's wire while the terminal pads are clear
    of each other.
  - **`routing.minimal_ladder` is the opt-in minimal-ladder mode (issue
    #6058).** A multi-hop via-drop ladder draws a landing pad on *every*
    plane it crosses; by default every one of them is at least the fixed
    0.42 µm contact-derived baseline, even where the deck's own rules for
    that `(landing, via)` pair would allow less. With this flag set, the
    pads on the ladder's **intermediate** planes — every level between the
    backbone's plane and the pin's own layer — resolve to their own
    per-pair floors (area, width, plain enclosure, and two-adjacent-edges
    enclosure), dropping the baseline. The **terminal pad on the pin's own
    layer** takes a floor the same way (issue #9526): what the deck requires
    on that plane — its minimum area and width, the cut plus twice each
    enclosure margin, and never less than the cut itself. The terminal pad
    on the backbone's own layer keeps today's sizing. On the sky130 curated
    deck that shrinks a met1 intermediate pad over via1 from 0.42 µm to
    0.32 µm (`met1.enclosing_adjacent.via.1`), enough to route a neighbour
    past the ladder where the default pads violate `met1.space.1`; and a li1
    pad over mcon becomes the 0.17 µm the pin already is (`li1.width.1`),
    where the baseline drew 0.42 µm and broke `li1.space.1` against a
    minimum-pitch neighbour while the leg still reported `routed: true`.
    Checks measure the shrunk footprints — the `ports_from_labels` landing
    search included — the composed output passes the same curated deck, and
    a pad the deck gives no rule for keeps the baseline (never shrunk on
    missing information). Mutually exclusive
    with `routing.landing_pad_size_um`. See the field table above for the
    pitch arithmetic and the deck/stack assumptions behind the quoted
    numbers.
- **Declare-only connectivity (no `routing`, #1188)** — `routing` is
  optional: omitting it (or passing `{}`) with a non-empty `connectivity[]`
  still validates every net's `{block, port}` pins against the referenced
  blocks' own reported ports, but draws no metal. Every net comes back with
  `status: "unrouted"` and `reason: "routing not requested"` on each leg
  (distinct from a geometry-based rejection reason), and lands in
  `unrouted_nets[]` — a **partial success**, exit code `3`, same as an
  unroutable net. Useful for validating a composition's intended net list
  (a typo'd or stale port name still fails the request, exit `1`) without
  requiring the caller to also draw routing metal — e.g. a placement-only
  floorplan, or a request whose nets a router cannot draw anyway (it is what
  [`klt layout-plan execute`](layout-plan-execute.md) sends under
  `routing.enabled: false`). A `pins[]` entry on a `connectivity[]`-wired
  port is labelled at its own port geometry like any other pin, with
  `labelled: true`, since no route exists to carry the net's label (#11244;
  before, such a pin reported `labelled: false` and wrote no text).
  Supplying *any* key of `routing` opts back into routing, and both
  `layer_role`/`width_um` become required at that point (unchanged from
  before #1188).
- **Bundle (>2-pin) routing (#1073)** — a `connectivity[]` net with three or
  more pins (a shared supply/ground rail, a bias line, a clock, any fanout
  node) is routed as a **spanning tree of two-pin legs**: every unordered pin
  pair is a candidate leg, candidates are tried nearest-first (Manhattan
  distance between the two ports' composed-frame positions, ties broken by
  declaration order so the output stays byte-reproducible), and a leg is
  accepted when it joins two so-far-disconnected parts of the net. For the
  canonical rail case — one supply port per block across a placement row —
  that yields exactly a trunk: a chain of adjacent-block legs. Consequences
  worth knowing:
  - **Every leg is routed by the same two-pin router**, so all of its
    routability checks (channel width, guard/collector ring, self-net pad
    crossing, self-net drawn-metal short, obstacle overlap, via-drop
    resolution) apply per leg. A leg one of them rejects is skipped in favour
    of the next candidate joining the same two parts, so a net routes around
    an individually unroutable pair whenever another spanning tree exists.
  - **`pins[]` order is not a routing order.** The tree is built
    nearest-first, so a rail declared in an arbitrary block order routes the
    same way as one declared left to right.
  - **Partial routing when the pins cannot all be joined (issue #1169).** The
    net is still reported in `unrouted_nets[]` (it is not *fully* connected),
    but every leg the spanning-tree search *did* accept is drawn — only the
    pins left stranded (and any candidate leg rejected on the way to reaching
    them) stay undrawn. `nets[].status` is `"routed"` (fully connected),
    `"partial"` (at least one leg drawn but not fully connected), or
    `"unrouted"` (no leg accepted) — the caller must read this field rather
    than infer it from `legs[].routed` counts, since both a partial and a
    fully-unrouted net report `nets[].routed: false`. `nets[].legs[]` reports
    every attempted leg with its own rejection reason (or `routed: true` and
    no reason, for a drawn one), so the failure is per leg, never a blanket
    "this net is too big". (Before #1169, a net that could not be fully
    connected was all-or-nothing: any spanning-tree failure discarded *every*
    leg's geometry, including legs that were individually routable — this
    made debugging a real composition failure harder than necessary, for no
    DRC benefit, since a leg that already passed its own routability checks
    cannot become unsafe just because a different leg of the same net
    failed.)
  - **One net label, not one per leg** — the legs are one conductor, so the
    net gets exactly one `kdb.Text` (same as a 2-pin net's single path).
  - `waypoints_um` (#634) steers a single backbone and is therefore only
    accepted on a **2-pin** net; supplying it on a >2-pin net is an
    application error (exit `1`), never a silently ignored field. Use
    `legs[]` (#1529, below) to steer one or more individual legs of a
    bundle net by name instead.
  - **`legs[]` (#1529)** — an optional array of
    `{from_pin, to_pin, waypoints_um, layer_role, width_um}` objects, each
    naming one leg of *this* net (`from_pin`/`to_pin` must match two of the
    entry's own `pins[]`) and, optionally, the same `[x_um, y_um]` waypoint
    list `waypoints_um` accepts for a 2-pin net (plus, since #1655, that
    leg's own routing plane/width). Every named leg is routed and
    seeded into the spanning tree **before** the automatic nearest-first
    search runs, so a caller can hand-route one or more legs of a large
    bundle net (steering around pre-existing geometry, or simply forcing a
    specific pair together) while every pin not named in `legs[]` still
    completes automatically. See "Hand-routing individual legs of a bundle
    net with `legs[]`" below for the full worked example, including why
    this removes the need for the N-entry, pin-adjacent decomposition the
    accepted-leg overlap check otherwise demands.
- **Per-net routing planes (#1655)** — `connectivity[].layer_role` (and
  `connectivity[].legs[].layer_role`) name the metal *that net* (or that one
  leg) routes on, overriding `routing.layer_role` for it alone. This is what
  makes a **non-planar** net graph drawable in a single `gen-compose` call:
  no floorplan or track assignment can route a K3,3-shaped connectivity graph
  on one plane, because some pair of nets must cross — and two crossing nets
  on one layer are a short the route-vs-route check correctly rejects. See
  "Per-net routing planes (`connectivity[].layer_role`, #1655)" below.
- **Via-drop routing (#454)** — a family whose curated extraction deck
  declares a second routing-metal level exposes it as a second
  `routing.layer_role` (sky130's `"metal2"`, resolving to met1 `68/20`;
  gf180mcu's `"metal2"`, resolving to Metal2 `36/0`), alongside the
  connecting via role (`"via1"`, sky130's mcon `67/44` / gf180mcu's Via1
  `35/0`) — sourced directly from each curated `ExtractionDeck`'s own
  `metals`/`vias` stack, never a second, private layer map. Selecting
  `"metal2"` runs the whole backbone on that second metal and drops back
  down to *each* target pin's own base-`"metal"`-role pad only via an
  enclosed via at that pin's own position — the backbone itself never runs
  across another pad on the base metal layer, so a same-block bus (e.g.
  chaining a matched array's unit terminals) is routable without the
  same-layer short #433 made visible instead of fixing. See "Known
  limitations" below for the exact before/after against #433's own
  reproduction, and ["Via-drop routing (metal2/via,
  #454)"](#via-drop-routing-metal2via-454) for a worked request/response
  pair. sky130's curated deck exposes one level further still (#508):
  `"metal3"` (met2 `69/20`) plus its own connecting via role (`"via2"`, the
  met1↔met2 via, `68/44`) — usable the same way, from a pin already on
  `"metal2"` (met1, one via hop away) via `"via2"` directly, or from a pin
  still on the base `"metal"` role (li1, two hops from `"metal3"`) via the
  full two-hop via-drop *ladder* (below, issue #1567) — `"via1"` then
  `"via2"`, with a landing pad on met1 in between. gf180mcu's own deck
  exposes the same third level (#1058): `"metal3"` (Metal3 `42/0`) plus its
  own connecting via role (`"via2"`, the Metal2↔Metal3 via, `38/0`) — usable
  the same way, including the two-hop ladder down to the base `"metal"` role
  (Metal1). gf180mcu's deck exposes one level further still (#1670):
  `"metal4"` (Metal4 `46/0`) plus its own connecting via role (`"via3"`, the
  Metal3↔Metal4 via, `40/0`) — the layer a `klt place-and-route`-produced
  macro's own top-level pins routinely land on (OpenROAD's global router
  picks the pin escape layer) — usable the same way, including the
  three-hop ladder down to the base `"metal"` role (Metal1) via
  `"via1"`/`"via2"`/`"via3"`. IHP-Open-PDK's
  `sg13g2`/`sg13cmos5l` (issue #1474) expose the identical two-level shape:
  `"metal2"` (Metal2 `10/0`) plus `"via1"` (Via1 `19/0`, the Metal1↔Metal2
  via) and `"metal3"` (Metal3 `30/0`) plus `"via2"` (Via2 `29/0`, the
  Metal2↔Metal3 via) — both families resolve to the identical four values,
  since `sg13cmos5l`'s own Metal1-TopMetal1 stack is a documented prefix of
  `sg13g2`'s deeper Metal1-TopMetal2 stack.
- **sky130 upper routing planes (#2738)** — the role numbering counts li1 as
  `"metal"`, so the roles are offset from the physical metal names —
  `"metal4"` = met3 `70/20`, `"metal5"` = met4 `71/20`, `"metal6"` = met5
  `72/20`, with `"via3"` = via2 `69/44` (met2↔met3), `"via4"` = via3 `70/44`
  (met3↔met4), `"via5"` = via4 `71/44` (met4↔met5). The via-drop ladder walks
  met2 → met5 through the extraction deck's stack. `"top_metal"` remains an
  unchanged alias of `"metal6"` (met5); both get the same met5
  width/spacing and via4 enclosure/landing-pad handling. Existing role names
  are not renamed.
- **Net labels (#200, fixed)** — every routed 2-pin net also gets one
  `kdb.Text` label, named after its own `connectivity[].net` field, on the
  PDK-family label layer that pairs with the resolved routing layer (e.g.
  sky130 `li1.pin` `67/5` for the `"metal"` role's `li1.drawing`; gf180mcu
  `Metal1`'s pin/label purpose `34/10`) — the same label-recognition
  convention [`klt extract`](extract.md) already uses for hand-authored
  corpus cells (`ExtractionDeck.metals[]`/`metal_labels[]`). This is what lets
  a `connectivity[]` net survive `klt extract`'s pin-promotion
  (`Netlist.make_top_level_pins()`/`purge()`) as a **named** `.SUBCKT` pin
  instead of being demoted to an anonymous `$N` net — see "Worked example"
  below. A `routing.layer_role` with no PDK label-layer counterpart (e.g.
  `"poly"`, which pairs with no `ExtractionDeck.metals[]` entry) still gets
  its metal drawn, just without a label — a `drc_hints.notes[]` entry
  explains why.
- **Top-level pins without routing (`pins[]`, #210)** — a `connectivity[]`
  net needs at least two pins to route, so a node with exactly one pin (a
  bias/supply pad, an input, and — critically — every device **gate**) cannot
  be expressed there. `pins[]` fills that gap: each entry
  (`{net, block, port}`) names exactly one block port to promote to a labelled
  top-level pin by dropping one `kdb.Text` at that port's own composed-frame
  position — **no metal is routed**, the port's existing geometry is what the
  label attaches to. The label lands on the label layer that pairs with the
  port's **own** drawn layer (resolved per entry — each port can be on a
  different physical layer, unlike `connectivity[]`'s single shared
  `routing.layer_role`): a metal port on `metal_labels[]`, and a bare-poly
  **gate** port on the `poly_label` layer the extraction deck gained for this
  purpose (sky130 `poly.pin` `66/5`; gf180mcu `Poly2` label purpose `30/10`),
  so a gate survives `klt extract` as a **named, biasable** `.SUBCKT` pin
  instead of an anonymous `$N` net. A `(block, port)` also named in a
  `connectivity[]` entry (#2881) is accepted **only when the pin's `net`
  equals that `connectivity[]` net**: it promotes the internally wired net to a
  composed-cell port reported in the response `ports[]` (so a parent
  composition can land a route on it by name, with no dummy stub block), and
  writes **no second label** — the router already labels the net, the response
  `pins[]` entry reports `labelled: true`, and a `drc_hints.notes[]` entry says
  the label comes from the router. When that net's route drew no label (no leg
  was drawn, #8617), nothing is written and the entry reports `labelled: false`
  with a note saying so. A different `net` on such a port is a
  conflicting label and is rejected (exit 1), naming both nets. A port
  whose layer has no label convention (e.g. a `bjt_array` collector-ring
  `COLL_*` tap on the `tap` layer) is a **partial success**: the pin is
  left unlabelled with a `drc_hints.notes[]` entry, never a hard failure.
  This is unrelated to wiring the same `COLL_*` port into `connectivity[]`
  instead — see the diffusion-class-role bullet under "Via-drop routing"
  below (issues #1894/#2312) for how that path draws a real contact.
- **Blocks this command did not generate (#1189)** — a `blocks[]` entry names
  its geometry source in exactly one of two ways. `generator_report` is a
  `klt` verb's own JSON response — [`klt gen`](gen.md), [`klt draw`](draw.md),
  or **`klt gen-compose` itself**, whose response now reports
  `generator: "gen-compose"` plus a `ports[]` promoted from its own `pins[]`,
  which is what makes composition **nest** instead of being one flat level.
  `cell` instead names a cell that **already exists** in a stream — a PDK
  standard cell, a hand-drawn library cell — as
  `{gds_path, cell_name, ports, bbox_um}`, with `bbox_um` read straight from
  the stream when omitted. Neither case needs a hand-forged report with a fake
  `generator` field, and neither needs the caller to re-key `klt cells`'
  `{left, bottom, right, top}` bbox into this command's `{x0, y0, x1, y1}`.
  See ["Hierarchical composition and library cells
  (#1189)"](#hierarchical-composition-and-library-cells-1189) below.
- **`drc_hints`** — `matched_groups[]` reports every distinct
  `matched_group_id` seen among the input blocks (read-only echo of
  `generator_report.drc_hints.matched_group_id`, `placement_symmetric: null` —
  symmetry *verification* is out of scope this phase); `min_spacing_um` reports
  the tightest spacing actually used across placement and routing.
- **Geometry is advisory.** A routed net (`routed: true`) is *not* a DRC-clean
  guarantee — `klt drc` remains the rule-compliance authority on the composed
  output, exactly as it is on any single generator's output. **This is not a
  theoretical caveat: run `klt drc` after every composition that draws
  metal, unconditionally.** `nets[].legs[].routed: true` means route_two_pin's
  own routability heuristics and the route-vs-route collision check (#1057,
  spacing-aware since #1386 — see "Route-vs-route collision is spacing-aware"
  below) found no *problem they know how to look for*; it is not an
  exhaustive DRC pass, and every `klt gen-compose` release to date has fixed
  at least one class of violation that heuristic set previously missed (#453,
  #1057, #1197, #1386, #1904, #9156, #11063). Two independently DRC-clean input
  blocks composed together, or two individually-routed nets that each look
  fine in isolation, are not guaranteed to stay DRC-clean together once
  placed side by side — a caller pipeline that treats `routed: true` as
  "this leg needs no further check" and skips the follow-up `klt drc` run
  is not supported and will eventually compose a violation this command did
  not catch.
- **`unrouted_nets: []` plus a clean `klt drc` is not a connectivity
  guarantee either — read this the other way round from the bullet above
  (issue #1527).** The bullet above is about *rule compliance*: a leg that
  reports `routed: true` can still fail `klt drc`. The risk this bullet is
  about is the opposite and, for a coordinate-tapped composition, the more
  dangerous one: a leg that is both `routed: true` **and** `klt drc`-clean
  can still be *electrically wrong*. Two overlapping shapes on the same
  layer merge into one polygon in the output GDS — a **short**, not a
  spacing violation — so no rule deck, however complete, can see it; only
  `klt extract`'s netlist (net count, merged label sets) can. This matters
  specifically when a `blocks[].cell` block's net is tapped by
  **coordinate** (`blocks[].cell.ports[]` names a point on the block's own
  internal wire, since a pre-existing stream never reports its own
  `ports[]` — see "Hierarchical composition and library cells (#1189)"
  below): the one region a coordinate-tapped leg is guaranteed to draw metal
  in — its own approach stub, inside the block it taps — is checked against
  that block's *other* drawn geometry only since #1527 (see "An inter-block
  leg's own approach stub is no longer a silent short to its own block"
  below), and only for a `blocks[].cell` endpoint, not a `generator_report`
  one (a generator can legitimately draw real, unreported geometry near a
  port — e.g. `mos_array`'s own `dummy` matching columns, already excluded
  from `klt extract`'s netlist by its own dummy-suppression convention —
  that this heuristic cannot tell apart from an actual obstacle). A clean
  `unrouted_nets: []` plus a clean `klt drc` run is therefore still not
  proof of the intended connectivity; a net-by-net `klt extract` diff
  against the previous composition (device counts, merged label sets) is
  the most thorough proof, and is worth the extra step precisely because the
  two signals a caller naturally trusts both say "fine" when they are not.
- **`nets[].landed_on_block` / `nets[].legs[].landed_on_block` (issue
  #2210) — what `routed: true` now additionally guarantees, and what it
  still does not.** Every check described above (the route-vs-route
  collision check, #1520's pad self-notch check, #1527's own-block escape
  guard, #1904's own-block approach spacing) compares a leg's own drawn
  metal against some *other* already-drawn geometry; none of them ever asks
  whether the block a leg's endpoint names actually drew *any* real
  conductor at the caller-declared `ports[]` coordinate in the first place.
  A `blocks[].cell` port expressed in a frame that does not exactly match
  the block's own placed geometry (the caller's own bookkeeping, a
  placement offset applied twice, a stale response file) lands its leg's
  via-drop/stub-widen landing pad on an empty patch of the composed layout —
  nothing else is there to conflict with, so every check above passes and
  the leg composed `routed: true` unconditionally, even though it never
  actually touched the block whose net it claims to join (a "floating pad";
  #1527's own-block escape guard is, by its own docstring, an *overlap*
  detector and does not cover this — a pad floating in genuinely empty
  space has nothing to overlap). `landed_on_block` closes this specific
  gap: after a leg is drawn, each of its endpoint pins with a reported
  position and physical `layer` is checked against that pin's own named
  block's real drawn geometry on that layer (the same per-(block, layer)
  read the pad self-notch/approach-spacing checks above already share, so
  this reuses an already-cached read far more often than it pays for a new
  one — no whole-layout re-extraction per leg or per net). `nets[].routed`/
  `nets[].status` stay purely geometric (unaffected by this field) — a net
  can be `routed: true` and still `landed_on_block: false`. Per-leg,
  `landed_on_block` is present only on a drawn leg (`routed: true`, the
  same convention `channel_track` already uses), `True` when every
  checkable endpoint landed on real geometry; the net-level field is the
  logical AND of every drawn leg's own verdict, or `null` when the net drew
  nothing to check (declare-only, or every candidate leg was rejected). A
  pin with no reported position/physical layer is skipped, not failed —
  the same "nothing to check" case via-drop resolution already tolerates.
  **This does not replace the net-by-net `klt extract` diff above as the
  most thorough connectivity proof** — it catches a leg landing on
  genuinely empty space, not a leg that lands on the *wrong* real geometry
  (e.g. two blocks whose actual pads happen to sit at the same coordinate
  by coincidence), which only a real netlist diff can distinguish.

## Requested port coordinates and facing (`pins[].request`, #3971)

By default a `pins[]` entry is promoted exactly where the block drew its
port, facing the way that port reported. A `pins[]` entry may instead carry
an optional `request` to place the pin at a coordinate the caller chose:

```json
"pins": [{"net": "A", "block": "U0", "port": "A_in",
          "request": {"x_um": 3.17, "layer_role": "metal"}}]
```

`gen-compose` draws one short stub on the port's own layer from the port's
attach point to the requested coordinate, writes the pin label at that
coordinate, and reports the coordinate in the composed `ports[]`.

- **Units / frame.** `x_um` / `y_um` are micrometres in the *composed* frame
  (after placement and orientation). Naming one axis keeps the port's own
  coordinate on the other; naming both draws an L (horizontal, then vertical).
- **Grid.** A requested value must sit on the layer's manufacturing grid and
  be representable on the layout database unit. It is **never snapped or
  moved** — that is the difference from "Manufacturing-grid snapping" below,
  which nudges a *routed* port by less than one grid step.
- **Layer role.** `layer_role` is optional and, when given, must resolve (same
  role table as `routing.layer_role`) to the layer the port is drawn on. The
  stub is drawn on the port's own layer with no via-drop and no layer change;
  anything else is `port_request_unsupported_layer`.
- **Width.** The port's reported width, floored by the PDK deck's minimum
  width for the layer. The stub's last segment runs half a width past the
  coordinate so the label sits inside the metal.
- **Obstacles and spacing.** The stub (grown by the deck's minimum same-layer
  spacing) must not touch any other drawn shape on that layer — other blocks,
  the same block's shapes other than the port's own pad, already-routed
  `connectivity[]` nets, or another pin's stub. The error names the conflict.
- **Not a router.** No search, no detour, no vias. A request that the straight
  stub cannot satisfy fails; pick a different coordinate (or place the block
  differently) rather than expecting the tool to route around.
- **Not on `connectivity[]` ports — except `direction_deg`.** A `request`
  naming `x_um`, `y_um` or `layer_role` on a port that a `connectivity[]` net
  routes is rejected (`port_request_on_connectivity_port`): the router owns that
  port's position and stub layer. A request whose only key is `direction_deg`
  (below) moves nothing, so it is accepted there (#9629).

### Stating the side a promoted port faces (`request.direction_deg`, #9522)

A promoted port inherits its sub-block port's `direction_deg`, and the
level above lets a leg approach a port only from the side it faces (#1895) —
anything else is declined as reaching the pin from behind. When that
inherited side is not the side the parent approaches from, `direction_deg`
states the side the composed cell's port actually faces:

```json
"pins": [{"net": "A", "block": "U0", "port": "A_out", "request": {"direction_deg": 0}}]
```

- **Draws nothing.** A request naming only `direction_deg` moves no metal,
  runs none of the stub checks above, and writes the same stream as a request
  with no `request` at all. It may also accompany `x_um`/`y_um`, in which
  case the stub is drawn as usual and the direction describes the port at the
  coordinate it ends up at.
- **Allowed on a routed port (#9629).** Because it draws nothing, a
  `direction_deg`-only request is accepted on a `(block, port)` that
  `connectivity[]` routes — a block whose terminals are wired inside it can
  still state which side each faces for its parent. The router's own label
  stays the only one (no second label or geometry is written), the net routes
  as without the request, and the nearer-half rule below still applies.
  Adding `x_um`, `y_um` or `layer_role` to it is refused
  (`port_request_on_connectivity_port`) as for any request on a routed port.
- **Value.** One of `0` (east), `90` (north), `180` (west), `270` (south) —
  the axis-facing set every consumer of a `ports[]` entry assumes; anything
  else is `port_request_invalid`.
- **Must face the nearer half.** The level above measures a port's approach
  allowance from the port to the edge it faces and lets a leg run that far
  into the block. A port stated to face its cell's far edge would hand a
  parent-level leg most of the cell as crossing allowance — a leg entering
  from that side crosses whatever lies between (the port's own device, a
  sibling sub-block's terminal, an internal route) and draws a silent short.
  So a stated direction is accepted only when the port is at least as near
  the edge it claims to face as the opposite one, measured first against the
  port's own sub-block and then against the composed cell; otherwise it is
  `port_request_direction_inward` (`error.block`, `error.bbox_um` name the
  bbox it was measured against). A port whose *inherited* direction already
  points into the far half keeps it when `direction_deg` is left out; it
  simply cannot be restated. The nearer-half rule is a guard on the
  statement, not a check of the cell's interior: the caller vouches for the
  approach it declares, as for `waypoints_um`.

Response: the `pins[]` and composed `ports[]` entry gain
`requested` (`{x_um?, y_um?, direction_deg?, layer}` — only the keys you
asked for) and `achieved` (`{x_um, y_um, direction_deg?, layer}`). Both are
equal on every requested key: success means the coordinate and the facing
were honoured exactly, and the composed `ports[]` entry carries the stated
`direction_deg` for the level above to route by. A request without
`direction_deg` reports the same two objects as before #9522, with no
`direction_deg` key.

Failures use the shared error envelope (exit `1`) with a distinct
`error.code`:

| `error.code` | Meaning |
| ------------ | ------- |
| `port_request_invalid` | Malformed `request` (not an object, unknown key, non-numeric / non-finite value, none of `x_um`/`y_um`/`direction_deg` named, a `direction_deg` outside `0`/`90`/`180`/`270`) or the port reports no geometry. |
| `port_request_unsupported_layer` | `layer_role` resolves to a layer other than the port's own. `error.layer_role` and `error.port_layer` are set. |
| `port_request_off_grid` | A coordinate is off the manufacturing grid (`error.grid_um`) or not representable on the dbu (`error.dbu_um`). |
| `port_request_out_of_bounds` | The coordinate lies outside the composed placement bounding box (`error.bbox_um`). |
| `port_request_conflict` | The stub overlaps or is closer than the minimum spacing to other metal; `error.conflicts_with` names the `block`, `net` or `pin`. |
| `port_request_on_connectivity_port` | `request` naming `x_um`, `y_um` or `layer_role` on a `(block, port)` that `connectivity[]` routes. A `direction_deg`-only request is not refused. |
| `port_request_direction_inward` | `direction_deg` points into the interior of the port's own sub-block or of the composed cell — the port is nearer the opposite edge. `error.direction_deg`, `error.block` and `error.bbox_um` are set. |

Only sky130 fixtures cover this today; the stub is checked against the same
deck spacing/width rules `klt drc` uses, but no PDK-wide DRC claim is made
beyond those fixtures.

## Manufacturing-grid snapping of routed ports (#2932)

Generators report a terminal port at the *midpoint* of its pad. When the pad's
extent is an odd multiple of the PDK manufacturing grid (e.g. `w_um` 3.015 on
sky130's 0.005 um grid, midpoint 1.5075), every via-drop cut, landing pad and
backbone vertex centred there would be off-grid and fail `*.ongrid.1`, even
though each block is clean alone. Any on-grid point inside the pad is
electrically equivalent, so for every port named in a routed `connectivity[]`
entry `gen-compose` applies this rule (only when `routing` is supplied):

- The grid is the coarsest `ongrid` rule of the curated deck on the routing
  layer or the port's own layer (no `ongrid` rule, no snapping).
- Each axis is snapped independently, in the **composed** frame (block offset
  included), to the nearest grid line. Along the port edge's tangential axis
  (`y` for `direction_deg` 0/180, `x` for 90/270) the result is clamped to stay
  inside the pad (`width_um`); the other neighbouring grid line is tried when
  the nearest one is outside. Ports already on-grid are untouched
  (byte-identical geometry, no note).
- Each applied move adds a `drc_hints.notes[]` entry naming the block, port,
  axis and the moved distance. A pad narrower than one grid step holds no
  on-grid point: the port is left where it is and a note says so (expect
  `*.ongrid.1` violations there).

The change is additive (new note text only); reported block ports in the
input are never modified.

## Known limitations (found during phase 3 bring-up, #196)

Running the real 5T OTA case (below) surfaced gaps phases 1–2 did not
anticipate; #199, #200, and #201 (below) are all now fixed: the two
device-level shorts #196's bring-up hit are now caught at `klt gen-compose`
time (`unrouted_nets[]` plus a `drc_hints.notes[]` reason) rather than
silently drawn as `routed: true`, every routed `connectivity[]` net now
survives extraction as a named pin, and `klt lvs` no longer logs a spurious
`severity: "error"` mismatch for an unused device class — but the router
still cannot *route around* the two obstacle cases below; both remain
workarounds a caller must apply, exactly as the worked example below does.
(An unrelated block sitting between the two pins — the *third*-block case,
as opposed to these two — is no longer among them: #1167 routes around it,
see "Routing around an unrelated block" below.)
(#434 adds one way *through* rather than around: a ring generated with a
declared opening — see "Routing through a ring opening" below — so a matched
group no longer has to choose between keeping its guard ring and being wired
into the circuit.)

- **The router detects, but does not avoid, two obstacle cases —
  same-facing port pairs and guard-ringed blocks (#199, fixed).** A routed
  net's Manhattan backbone is a straight line/single-jog between two ports'
  positions (see "Engine" below); before drawing it, `route_two_pin()` now
  checks the backbone against every placed block's own reported `bbox_um`
  and any `TAP_*`/`COLL_*` (guard/collector ring tap) port names, and
  reports the net **unroutable** (`unrouted_nets[]`, `routed: false`, a
  `drc_hints.notes[]` entry naming the crossed block or ring) instead of
  drawing it, for either of the two cases #196's bring-up hit: **(1)**
  connecting two ports that face the *same* absolute direction (e.g. two
  `_D` ports, both `direction_deg: 0`) would route straight through the
  *destination* device's nearer same-row pin (its `_S` port), shorting that
  device's own source and drain together; **(2)** routing to/from a
  non-tap port on a block whose ring is **closed** (`add_guard_ring: true`,
  the default for `diff_pair`, with no ring opening declared) would cross
  the guard ring's own local-metal loop, merging the signal net with the
  ring's tap net (checked symmetrically — a guard-ringed *source* block is
  caught the same as a guard-ringed *destination* block). Neither case is
  *routable* at this phase — the router reports the obstruction rather than
  routing around it — so the worked example below still applies the same
  workarounds as before (an `add_guard_ring: false` block parameter, and
  connectivity wired between *opposite*-facing port pairs only — case
  **(1)** now also has a remedy that keeps a same-facing pair: see
  "Routing same-facing port pairs with waypoints_um" below); the
  difference #199 makes is that skipping a workaround now fails visibly
  (partial success, exit `3`) instead of silently producing a shorted
  device. The underlying detection
  is a bbox/margin heuristic against each block's own already-reported
  geometry (not a general obstacle-avoiding router, e.g. `route_astar`,
  and not aware of a block's *internal* geometry beyond its `bbox_um` and
  `ports[]`) — full obstacle avoidance (needed once `"grid"` placement
  lands, per the spike's own open questions) remains its own follow-up.
  (A narrower, `blocks[].cell`-scoped exception to "not aware of internal
  geometry" was added later — see "An inter-block leg's own approach stub
  is no longer a silent short to its own block (#1527, fixed)" below.)
  Case **(2)** now also has two remedies that keep the ring: cut a routing
  opening in it (see "Routing through a ring opening" below), or route on a
  plane the ring has no conductor on (see "Routing *over* a closed ring on a
  higher plane" below, which needs no floorplan change at all) — and since
  #6912 that second remedy is applied *automatically*: the metals-stack
  plane climb (see "Automatic plane climb (#6920)") now treats the
  ring-conflict classes (and the self-net pad-crossing classes
  #433/#453/#1527) as climbable, so an unpinned net whose same-plane leg is
  refused by the ring check is retried one via above the loop (under the
  #1960 proof obligations above — every via-drop landing pad still has to
  clear the ring's trace) instead of coming back in `unrouted_nets[]`. A
  net that names its own plane (`connectivity[].layer_role`, #1655
  "explicit wins") never climbs, so the same-plane rejection and its
  message stay observable exactly as before.
- **The obstacle-overlap check above is `routing.width_um`-aware, not just a
  zero-width centerline test (#999, fixed).** The bbox/margin heuristic
  described above used to test only the backbone's zero-width *centerline*
  against every placed block's `bbox_um` -- not the width of the metal
  actually drawn. A same-facing port pair whose default backbone's
  connecting jog clears a block's bbox edge by less than
  `routing.width_um / 2` used to pass this check (`routed: true`, DRC-clean,
  since a routed short leaves no gap for `klt drc` to measure -- the same
  class of gap this document's "explicit placement" worked example describes
  for flush-placed blocks, below) even though the conductor actually
  drawn there -- which extends `routing.width_um / 2` past the centerline
  on every side -- still overlapped that block's metal, silently merging
  two nets that should stay independent (visible only via `klt extract`'s
  net count, several steps downstream of where the short was introduced).
  `route_two_pin()` now inflates every bbox this check tests against by
  `routing.width_um / 2` on every side first, mirroring the inflation the
  self-net pad-crossing check (#433, above) and the ring-opening check
  (#434) already apply; each own-pin's edge-margin allowance is bumped by
  the same amount so a normal approach into that pin's own block is not
  penalized by the inflation. As with #199, this widens what the router
  **detects**; what it does with a detection depends on *which* block was
  clipped — an unrelated one is now routed around (#1167, below), while a
  near-miss against one of the net's own two blocks still reports the net
  unroutable, so the same workarounds (an `add_guard_ring: false` parameter,
  opposite-facing port pairs, or `waypoints_um` with several microns of
  clearance from every block) still apply there.
- **The obstacle-overlap check above is layer-scoped, not layer-agnostic
  (#1656, fixed).** The bbox/margin heuristic described above used to test a
  leg's backbone against every *other* placed block's `bbox_um` regardless of
  which layers that block actually draws shapes on — so a route on, say,
  `metal3` (a router-only role no `klt gen` generator draws pads on) could be
  rejected (or, since #1167, detoured around) for "crossing" a neighboring
  block's bbox even when that block draws nothing at all on `metal3`: no
  physical short is possible, only a bbox intersection on paper. `klt
  gen-compose` now reads each candidate obstacle block's own drawn geometry
  on the leg's `effective_route_layer` (the same `read_block_layer_geometry`
  helper #1520/#1527 already use for a leg's own endpoint block, here reused
  read-only for *any* placed block) and exempts a block from the
  obstacle-overlap check outright when it draws nothing there — a bbox
  crossing against such a block is a false positive, not a real obstacle. A
  block that *does* draw something on `effective_route_layer` is still
  rejected/detoured around exactly as before; this only removes false
  positives, it does not weaken the check against a genuine obstacle.
- **The obstacle-overlap check no longer treats a hollow block's bbox as
  solid metal (#1681, fixed).** #1656 above exempts a block that draws
  *nothing* on the leg's layer — but a block that draws *something* there
  was still tested against its whole `bbox_um`, as if the bbox were filled.
  A `klt gen guard_ring` block is the case that breaks: its drawn local
  metal is a hollow rectangle, so a composition that places a region's ring
  and the content it encloses as **two separate `blocks[]` entries** (a
  natural shape for several isolated/guarded regions, and what the ring
  generator exists for) could not route anything inside that region — every
  leg between the content block's own ports "crossed" the ring block,
  because the ring's bbox covers its own cavity. `klt gen-compose` now uses
  the same already-cached `read_block_layer_geometry` region to intersect
  the leg's **actual drawn metal** (the same `kdb.Path` the composed cell
  gets) against the candidate obstacle block's **actual drawn shapes**, and
  exempts the block when the two do not overlap — so a route that only
  passes through a ring's cavity is no longer rejected, while a route that
  crosses the ring's drawn wall still is. As with #1656 this removes false
  positives only; a leg that reaches a block's real geometry is measured,
  reported, and detoured around exactly as before, and the check falls back
  to its bbox-only behaviour whenever no per-block geometry is available for
  the leg's layer. (The issue's alternative suggestion — a `blocks[]` field
  declaring which other block ids an entry shares a footprint with — was not
  needed: no new request-schema surface is involved, and nothing has to
  declare that a ring and its content are the same logical region.)
- **A block's own declared interior routing channel is no longer treated as
  its own obstacle (issues #1531/#1835, fixed).** A generator (so far only
  [`klt gen mos_array`](gen.md)'s `interior_channel_um` parameter) can
  report one or more `navigable_regions` rectangles alongside its `ports[]`
  — metal-free space it has deliberately reserved for a route to reach an
  otherwise-enclosed interior pin. Before this, the obstacle-overlap check
  above still measured a leg's crossing against a block's **whole**
  `bbox_um`, so a `waypoints_um` backbone that stayed entirely inside a
  declared channel was still rejected as "crossing its own pin's block" —
  the reserved space existed in the generator's own geometry but
  `gen-compose` had no way to know about it. `klt gen-compose` now parses an
  optional `navigable_regions` field on `blocks[].generator_report` (and
  `blocks[].cell`, for symmetry with `ports[]`/`bbox_um`) — the same
  `{"x0_um", "y0_um", "x1_um", "y1_um"}` rectangle shape `mos_array` reports
  — runs each one through the same `orientation` transform every other
  per-block geometry already goes through, and subtracts a block's own
  (composed-frame) `navigable_regions` from its obstacle bbox before the
  overlap check runs. A crossing that falls entirely inside a declared
  channel is no longer counted; a crossing outside one (including a
  different block's bbox) is measured exactly as before. Absent or empty
  `navigable_regions` — every block predating this field, and every
  `mos_array` call with `interior_channel_um: 0.0` (the default) — leaves
  this check byte-for-byte unchanged.
- **Routing same-facing port pairs with `waypoints_um` (#634, fixed).** Case
  **(1)** above has no remedy when the caller cannot choose which ports get
  wired — e.g. a hand-drawn cell that legitimately puts its input and output
  on the same edge, so *every* link between two such cells is a same-facing
  pair, not just some. A `connectivity[]` entry now accepts an optional
  `"waypoints_um": [[x, y], ...]` field (um, in the composed coordinate
  frame): an ordered list of points the backbone is forced through, between
  port `a`'s own stub and port `b`'s own stub, in place of
  `manhattan_backbone()`'s fixed one-jog/corner shape. This is deliberately
  *not* a general obstacle-avoiding router — the caller supplies the routing
  knowledge the fixed shape lacks (e.g. a point above the row's shared bbox
  top, clearing both blocks entirely), and every one of #199/#433/#453's
  existing routability checks, including the obstacle-overlap check, still
  runs against the resulting path: a waypoint that still crosses another
  block's bbox interior is rejected (`routed: false`) exactly like any other
  backbone, not silently drawn as a short. Omitting `waypoints_um` changes
  nothing — the fixed-shape backbone above is exactly what still runs.

  ```json
  {
    "net": "n1",
    "pins": [
      { "block": "a", "port": "Y" },
      { "block": "b", "port": "A" }
    ],
    "waypoints_um": [[-0.17, 1.0], [11.09, 1.0]]
  }
  ```
- **Hand-routing individual legs of a bundle net with `legs[]` (#1529,
  fixed).** `waypoints_um` above steers a single backbone, so it is only
  accepted on a 2-pin `connectivity[]` entry (see "Bundle (>2-pin) routing"
  above) — a bundle net has no single backbone for a caller-supplied path
  to belong to. Before this, the only way to hand-route part of a bundle
  net was to decompose it into several 2-pin `connectivity[]` entries
  sharing one `net` name — which then had to stay **pin-adjacent** (each
  entry sharing a pin with the next, forming a chain) to avoid a separate,
  easy-to-trip footgun: the accepted-leg route-vs-route collision check
  (see "Two distinct nets whose backbones cross are no longer a silent
  short" below) exempts two legs from being compared only when they
  **share a pin** — an intended merge, not a short. Two entries of the
  *same* net that don't happen to share a pin (a trunk-and-branch
  decomposition, two sub-chains later bridged) were compared as if they
  belonged to *different* nets, and rejected with a
  `"crosses already-routed net '<net>'"` message that reads like a
  contradiction when both sides are the same net.

  `connectivity[].legs[]` removes the need for that decomposition. Each
  entry is `{"from_pin": {block, port}, "to_pin": {block, port},
  "waypoints_um": [[x, y], ...]}` — `from_pin`/`to_pin` must each match one
  of *this* connectivity entry's own `pins[]` (not merely a valid port
  anywhere in the request), and `waypoints_um` is optional per leg (omit it
  to force that specific pin pair into the spanning tree without steering
  its path). Every named leg is routed through the same
  `route_two_pin()`/routability-check path as any other leg — nothing is
  exempted, only steered — and is seeded into the spanning tree **before**
  the automatic nearest-first search runs, so any pin the caller's
  `legs[]` doesn't cover still completes automatically. Because every named
  leg of one `legs[]` array belongs to the *same* `route_bundle()` call,
  they are never compared against each other by the route-vs-route
  collision check in the first place (that check only ever compares a
  candidate leg against an *already-committed, different* net's regions) —
  so two non-adjacent legs of one bundle net, even ones whose drawn
  footprints overlap, route cleanly with no pin-adjacency ordering required.
  Overlap is the merge; a *sub-rule gap* between two legs of one net is a
  separate check that does decline a leg ("Two legs of one net can no longer
  leave a sub-rule notch between them" below, #9156).
  `waypoints_um` (top-level) and `legs[]` are mutually exclusive on one
  `connectivity[]` entry — an application error (exit `1`) if both are
  supplied; express a 2-pin net's own steered path as a single-entry
  `legs[]` instead if it also needs a named `from_pin`/`to_pin` leg.

  ```json
  {
    "net": "VDD",
    "pins": [
      { "block": "cellA", "port": "VDD" },
      { "block": "cellB", "port": "VDD" },
      { "block": "cellC", "port": "VDD" }
    ],
    "legs": [
      {
        "from_pin": { "block": "cellA", "port": "VDD" },
        "to_pin": { "block": "cellB", "port": "VDD" },
        "waypoints_um": [[10.0, 25.0], [40.0, 25.0]]
      },
      {
        "from_pin": { "block": "cellB", "port": "VDD" },
        "to_pin": { "block": "cellC", "port": "VDD" }
      }
    ]
  }
  ```

  Here the `cellA`–`cellB` leg is steered around a specific obstacle (an
  explicit detour at `y=25.0`); the `cellB`–`cellC` leg names the pair to
  connect but omits `waypoints_um`, leaving its path to the default
  backbone. A pin left out of `legs[]` entirely (not shown above) would
  still be picked up by the automatic spanning-tree search, exactly as it
  is with no `legs[]` at all.

  A named leg is *steered, not exempted*, so it can still be rejected (its
  path crosses an unrelated block, or collides with an already-routed
  net). That does not fail the net on its own — the automatic search still
  runs and may connect those two pins another way — but, unlike a rejected
  auto-selected candidate, **a rejected named leg is still reported** in
  `nets[].legs[]` (`routed: false`, with its own `reason`) even when the
  net as a whole comes back `status: "routed"`. A caller who supplied
  `legs[]` must therefore check `nets[].legs[].routed`, not just
  `nets[].routed`, to confirm the path it asked for is the path that was
  drawn.
- **Routing around an unrelated block, not just detecting it (#1167,
  fixed).** The obstacle-overlap check above used to reject *any* backbone
  crossing a third block's bbox, so in a row only **immediately adjacent**
  blocks could be wired at all — a real block's netlist is not a Hamiltonian
  path over its devices, so most of its nets never had a chance (issue #1164
  measured 0/8, 0/9 and 0/9 nets routed across three real gf180mcu blocks).
  When the fixed-shape backbone is rejected **solely** for crossing blocks
  neither pin sits on, the router now retries the same pin pair around them:
  up to **two alternate lanes** (a straight run over/under, or left/right of,
  every block in the way, shortest detour tried first) are routed exactly as
  if the caller had supplied them as `waypoints_um`, and the first that
  passes every check is drawn. Consequences worth knowing:
  - **Nothing is waived to make a detour fit.** A lane goes through the same
    six routability checks as any other path, so a detour that would cross a
    ring, a pad, a block's drawn geometry — or another block's bbox — is
    rejected like any other backbone. The check that used to reject these
    nets still rejects them; it just no longer gets the last word.
  - **The search is bounded, and its limit is on *lanes*, not obstacles.** A
    lane is placed clear of every block it spans, so two blocks between the
    pins cost one lane, not two nested detours; and a lane is never itself
    detoured around (one level, at most two extra attempts per net). When
    neither lane is clear, the net is still reported in `unrouted_nets[]`,
    with the same reason as before plus a note that a detour was tried — so
    "there was no way around" is distinguishable from "no attempt was made".
  - **A route that crosses one of its own two pins' blocks is still
    rejected**, not detoured: that is a statement about which way the two
    ports face (the same-facing pair above), whose remedy stays
    `waypoints_um`.
  - **A caller-supplied `waypoints_um` path is never second-guessed.** The
    caller owns that path; a supplied path that crosses a block is reported
    unroutable exactly as before, never silently replaced by a detour of the
    router's own choosing.
  - **Detoured routes are longer**, and their `route_length_um` reflects it —
    a lane clears each block it passes by `2 × routing.width_um` from that
    block's bbox edge, comfortably more than the `width_um / 2` the overlap
    check itself demands, so the drawn metal keeps a real spacing margin from
    whatever the block draws at its edge rather than being legal by a hair.
- **Routing through a ring opening (#434, fixed).** A closed ring left
  `add_guard_ring: false` as the only way to wire a matched group into the
  rest of a circuit — i.e. a block could have its ring or its connectivity,
  not both. A block generated with
  [`klt gen`](gen.md)'s `ring_gap_side`/`ring_gap_um`/`ring_gap_offset_um`
  params reports its ring's one routing opening as a `GAP_<side>` port, and
  `route_two_pin()` then admits a route to that block's non-tap ports —
  **only if the drawn backbone actually goes through the opening**. Every
  segment of the backbone is tested against all four of the ring's own side
  centre lines (located from the ring's own `TAP_*`/`COLL_*`/`GAP_*` ports)
  inside the block's placed bbox, and the net is still reported unroutable
  when the backbone: crosses a side that declares no opening; crosses the
  gapped side outside the opening, or closer to either cut end than the
  crossing clearance `width_um / 2 + drc_hints.min_spacing_um` (half the
  route's own width plus the block's reported `drc_hints.min_spacing_um`,
  which for a `klt gen` ring is the generic `0.4` µm same-layer floor, not
  a deck lookup); or
  runs *along* a ring side (metal laid on the ring is a short however wide
  the opening is). A ring that does not report where all four of its sides
  run is rejected rather than assumed clear. So the ring check is *widened*,
  never relaxed: with no opening declared, the behavior is exactly #199's.
  A `GAP_*` port itself is a marker for the absence of metal, not a
  conductor — naming one in `connectivity[]` or `pins[]` is an application
  error (exit `1`). For straps drawn *outside* `connectivity[]` — a hand
  sized `rect_um` crossing the opening — the marker's `strap_window_um`
  field (issue #5656, see [`klt gen`](gen.md)'s "Ring routing openings") is
  the legal envelope for the strap's extent along the ring side: it is the
  opening inset by the deck's own same-layer spacing, so a strap whose
  along-side extent stays within it clears the ring metal on both cut ends
  at every sweep point (`null` when the along-side extent is narrower than
  the layer's minimum width, or ≤ 0 after the spacing inset — no
  same-layer-legal strap fits; issue #6425). The window is deliberately
  wider than that crossing clearance — inset by the deck's own per-layer
  spacing (0.17 µm on sky130 li1) where a routed crossing must clear each
  cut end by `width_um / 2 + drc_hints.min_spacing_um` — so a route whose
  footprint fits inside the window can still be rejected as too close to
  a cut end: the window is the envelope for a hand-drawn strap, not for a
  routed crossing, and [`klt gen`](gen.md)'s "Ring routing openings"
  states the divergence. That window is reported in
  the **block's own** (generator-report) frame — the same frame as the
  marker's own `x_um`/`y_um` in the `klt gen` report fed to
  `blocks[].generator_report`; it is never re-aimed into composed
  coordinates. To check a strap drawn in the composed layout, transform
  the box by the block's `blocks[].orientation` first — map both corners
  through the point transform in "Block orientation" below (a flip, or a
  quarter turn that swaps `x` and `y`: `(x, y) -> (-y, x)` for
  `"rotate_90"`, `(y, -x)` for `"rotate_270"`), re-sorting the corners into
  min/max — and *then* add
  the block's `offset_um` from this response's own `blocks[]` entry. A
  bare `offset_um` translation is correct only under
  `orientation: "none"`; translating an oriented block's window without
  transforming it first puts the strap's legal envelope in the wrong place —
  an error only `klt drc` catches, after the fact.

  ```bash
  # A guard-ringed pair whose ring is opened on the east side, on the row
  # its M1_1_D port sits on (0.41um below the ring's own mid-height), so a
  # route east out of that port passes through the opening:
  klt gen diff_pair --pdk sky130A -o a.gds --format json \
    --params '{"mirror": true, "splits": 2, "ring_gap_side": "E",
               "ring_gap_um": 1.0, "ring_gap_offset_um": -0.41}' > a.json
  # ...and its neighbour, opened on the west side it is approached from:
  klt gen diff_pair --pdk sky130A -o b.gds --format json \
    --params '{"splits": 2, "ring_gap_side": "W",
               "ring_gap_um": 1.0, "ring_gap_offset_um": -0.41}' > b.json
  # connectivity[] between a.M1_1_D and b.Q1_1_S now routes (exit 0) with
  # both guard rings intact, instead of exit 3 + unrouted_nets[].
  klt gen-compose request.json --format json
  ```
- **Routing *over* a closed ring on a higher plane (#1960, fixed).** The ring
  check above (and #199's closed-ring rejection it extends) used to be decided
  purely from block/port identity — *this block reports a `TAP_*`/`COLL_*` port
  and no `GAP_*` opening, therefore no route may touch its other ports* — with
  no term for **which metal level the leg would actually be drawn on**. A
  backbone flying two via levels above the ring was refused with the same
  message, and the same three remedies, as one laid on the ring's own metal, so
  the only way to give an enclosed net an externally reachable pad was to
  *break* the ring (`ring_gap_side`, above) — a floorplan change that
  interrupts the ring's substrate isolation — for what is a routing-layer
  decision. `route_two_pin()` now resolves the ring's own conductor layers and
  compares them against the layer(s) the leg draws on, admitting the leg only
  when **every shape it draws** is provably clear of the ring:
  - **The ring's conductor layers** are the union of every ring port's own
    reported `layer` (a `guard_ring`/`diff_pair`/`mos_array` `TAP_*` reports
    the family's local-metal role; a `bjt_array` `COLL_*` reports the
    *`tap`* role; a `GAP_*` marker reports the layer a route would cross
    the ring on) **plus the deck's `metals[0]`** — the local-metal level every
    `klt gen` ring draws its metal loop on whether or not a tap port reports
    it. Without that second term, an li1 backbone would look like it "cleared"
    a collector ring whose `COLL_*` ports only name the `tap` role.
  - **The backbone's own plane** must differ from every one of those layers
    *and* be separated from each by at least one via in the resolved PDK
    family's own `ExtractionDeck` `metals`/`vias` stack — resolved through the
    same `_resolve_via_drop_layer` the via-drop check (#454/#1567) already
    uses, never a second, private via table. When `routing.cross_block_layer_role`
    (#1168) is configured, the layer it could be retried onto must clear too.
  - **The via-drop landing pads** the leg itself draws must clear it as well: a
    ladder carrying the backbone down to a pin lands an intermediate pad on
    *every* metals level it passes through, and one of those can be the ring's
    own layer. Such a pad is admitted only where it is provably clear of the
    ring's trace — strictly inside the ring's enclosure for the ringed block's
    own pin, and inside-or-clear-of the ring's trace band for the far pin —
    with clearance of half the ring's trace width plus half the via-drop
    landing pad's own fixed footprint (independent of the route's `width_um`)
    plus the block's own `drc_hints.min_spacing_um`. Comparing only the two
    endpoint layers would have wrongly admitted a pad landing on the ring.

  Every "cannot be shown to clear" answer keeps today's rejection, verbatim:
  a same-plane leg, a layer pair the deck cannot resolve (`_resolve_via_drop_layer`
  returning an error, or a ring layer that is not a deck-known role at all), a
  ring that does not report where its four sides run or how wide its trace is,
  and any composition with no resolved `routing.layer_role`/extraction deck.
  So, as with #434, the check is *refined*, never relaxed — on the ring's own
  plane the behavior is exactly #199's. The same plane term also applies to the
  gapped-ring geometry check above: a leg that flies over a ring is not
  measured against that ring's opening at all, since it never crosses its
  metal.

  ```bash
  # A two-unit bjt_array keeping its default *closed* collector ring:
  klt gen bjt_array --pdk sky130A -o array.gds --format json \
    --params '{"emitter_um": 3.4, "rows": 1, "cols": 2, "dummy": 0,
               "topology": "common_centroid", "ratio": 1,
               "add_collector_ring": true}' > array.json
  # Its COLL_* taps report the tap role (65/44) and its ring metal is li1
  # (67/20). With routing.layer_role "metal" (li1) a route out of Q0_B is
  # still rejected -- that is the ring's own plane. With "metal3" (met2) the
  # same composition routes (exit 0), the ring stays closed, and `klt
  # extract` shows the routed net and the ring's tap net still distinct.
  klt gen-compose request.json --format json
  ```
- **The composed output now carries net labels (#200, fixed).** Previously,
  `klt gen-compose` drew routed metal with no `kdb.Text` label, so `klt
  extract`'s pin-promotion (`Netlist.make_top_level_pins()` + `purge()`) kept
  only the one *globally*-connected net every deck ties every device body to
  (`vsubs` in the sky130/gf180mcu curated decks) — every other net, including
  every `connectivity[]` net this command itself just wired, was
  extraction-visible only under an unstable, anonymous `$N` name, and was not
  addressable from a `klt sim` testbench (which can only source/probe a
  `.subckt`'s *declared* pins). `_write_composed_gds` now draws one label per
  routed net (see "Scope" above), so the 5T OTA's `.SUBCKT` below declares a
  pin for every `connectivity[]` net (`N1`, `TAIL_A|TAIL_B`, `VOUT`), not just
  `vsubs` — see the worked example's "Extraction and LVS" and "Simulation"
  steps below. The `connectivity[]` path only labels nets `klt gen-compose`
  itself routes; a *single* block port never passed through `connectivity[]`
  (a bias pad, an input, or a device **gate** — a one-pin node
  `connectivity[]` cannot even express) is named instead via the `pins[]`
  request field (#210, see "Scope" above). **Remaining gap:** `pins[]` can
  label any port whose drawn layer has a label convention — every MOS
  `mos_array`/`diff_pair` gate (poly), and every metal S/D, resistor, or
  guard-ring tap port — but a `bjt_array` collector-ring `COLL_*` tap sits on
  the `tap` layer, which has no label layer in either curated
  extraction deck, so promoting one is a partial success (unlabelled, with a
  `drc_hints.notes[]` entry). Giving that port a labelable layer is a
  `klt gen`-side follow-up, not part of #210.
- **`klt lvs`'s unused-device-class mismatch is now `severity: "warning"`
  (#201, fixed).** Previously, a device class (e.g. `pfet`) that `klt
  extract` always registers even when a layout has zero instances of it, if
  the paired reference netlist naturally omits that unused class, logged a
  spurious `severity: "error"` mismatch. `status` always correctly reported
  `"match"` regardless (it is `NetlistComparer.compare()`'s own verdict, not
  derived from `severity`), but a caller filtering `mismatches[]` on
  `severity: "error"` alone would have seen a false positive. Not specific
  to composed circuits, but first observed while LVS-checking the worked
  example below.
- **A self-net that crosses another pad on its own block is no longer a
  silent short (#433, fixed).** #199's obstacle-overlap check above exempts
  a **self-net** (both pins on the *same* block) from the whole-block bbox
  check entirely -- a same-block net's backbone is, by construction, always
  inside its own block's bbox, so without the exemption every self-net would
  be rejected. But the exemption also meant nothing checked whether that
  backbone ran straight over one of the block's *other* pads on the way --
  exactly what happens bussing a matched array's unit devices into one node
  (e.g. chaining three of an 8-unit `bjt_array`'s emitters with two 2-pin
  self-nets: each backbone jogs directly over the base pad sitting between
  the two emitters it connects). `route_two_pin()` now compares the backbone
  against every *other* same-layer port on that block (each approximated as
  a square pad footprint, its reported `width_um` on a side, inflated by the
  route's own trace half-width so a wire narrower than the gap between pad
  and centerline still counts) and reports the net **unroutable** instead of
  drawing it. A port on a different physical layer than `routing.layer_role`
  is not treated as an obstacle (it cannot short on that layer).

  A second, **conservative** check (#453) closes a gap the square-footprint
  model above misses. A port's reported `width_um` is roughly its contact
  size, not the full extent of its drawn pad — an array unit's base-tie tap,
  for instance, draws metal several times taller than its reported `width_um`
  in its facing direction. So when a self-net joins two ports that face the
  **same** direction and share the coordinate along that facing axis (same
  row for a north/south-facing pair, same column for an east/west-facing
  pair), `manhattan_backbone()` collapses to a single straight jog lifted just
  one stub width to the ports' outward side, and a route *wider* than the
  intervening pad's under-sized reported square still plows through that pad's
  real drawn metal. `route_two_pin()` therefore rejects the net whenever any
  other same-layer port that faces the **same** direction sits strictly
  between the two pins along the perpendicular axis (on the same row/column) —
  regardless of that port's reported `width_um`. This is the exact 8-unit
  `common_centroid bjt_array` case where bussing two same-row north-facing
  emitters across the intervening unit's base-tie pad previously composed
  `routed: true` and DRC-clean while extraction showed the whole array's
  shared base node absorbed into the emitter net.

  Both rejections above are **same-layer** checks: each skips any port drawn
  on a different physical layer than `routing.layer_role` (the
  `other_layer != route_layer: continue` guard in `route_two_pin()`), so each
  fires only against a pad sitting on the *same* metal the backbone runs on.
  That was metal-only bussing's fundamental limit at the time, not a fix for
  it: the router had no `metal2`/via role to hop over a crossed pad, so a
  genuinely necessary intra-block bus (as opposed to a route that happens to
  cross one because its two ports were picked at either end of a row) had no
  routable path -- it failed visibly (`unrouted_nets[]`, exit `3`) instead of
  drawing a short. **#454 (fixed) closes that gap**: `routing.layer_role:
  "metal2"` routes the same bus on the second routing-metal level with a
  via-drop back to each pin's own pad. Because no `klt gen` generator draws
  any pad on `"metal2"`, the backbone runs on a layer no pad occupies, so both
  #433's original same-layer check and #453's same-row/same-direction check
  are structurally bypassed on a `"metal2"` route (each `continue`s past every
  pad, none being on `route_layer`) rather than having to be crossed at all --
  see "Via-drop routing (metal2/via, #454)" below. `"metal"` (the base role)
  is unaffected: a caller who does not opt into `"metal2"` still gets exactly
  #433's and #453's fail-visibly behavior for a same-layer crossing.
- **Two distinct nets whose backbones cross are no longer a silent short
  (#1057, fixed).** Every check above compares one `connectivity[]` entry's
  own backbone against *block* geometry -- none of them compared one entry's
  drawn backbone against *another already-routed* entry's. Two nets on the
  same `routing.layer_role` whose fixed (or `waypoints_um`-supplied, #634)
  backbones happened to cross could each independently pass every check
  above and both compose `routed: true`, silently shorting a pair the caller
  explicitly declared distinct. `compose()`'s connectivity loop now
  intersects each newly-accepted backbone (`_drawn_route_region`, the same
  helper #433's check above uses) against the union of every backbone already
  accepted earlier in the *same request* -- a positive-area overlap (a mere
  edge touch is a `klt drc` spacing question, not a short) reports the losing
  net **unroutable** (`unrouted_nets[]`, `routed: false`, a
  `drc_hints.notes[]` entry naming the net it crosses) instead of drawing it.
  This is **order-dependent**, consistent with every other check here: a net
  is compared only against whatever `routed_geometry` already exists at the
  time it is processed, so reversing `connectivity[]`'s order can flip which
  of the two nets "wins". Two entries that share a literal pin (`{block,
  port}`) — e.g. bussing three ports into one node via two chained 2-pin
  nets, as "Via-drop routing" below and #433's own worked reproduction both
  do — are exempt from this check: both backbones necessarily converge on
  the identical point from the identical direction there, so the resulting
  overlap is the caller's intended merge, not an accidental short.
  **This exemption is keyed on sharing a literal pin, not on sharing a
  `net` name (#1529).** A bundle net hand-decomposed into several 2-pin
  `connectivity[]` entries is checked one entry at a time, in declaration
  order — so two of those entries are only exempt from each other when
  their `pins[]` share a `{block, port}` pin. A trunk-and-branch
  decomposition (two chains later bridged, a branch hung off a mid-trunk
  pin the branch entry doesn't itself name, …) produces a pair of entries
  that share a `net` name but no literal pin, and that pair is compared as
  if it belonged to *different* nets — rejected with
  `"crosses already-routed net '<net>'"` even though both sides are the
  same net. Working within the decomposition means keeping every 2-pin
  entry pin-adjacent to the next so they form one unbroken chain — which
  constrains the *topology* the caller may express, not just its
  declaration order (a star, where every leg leaves one hub pin, is fine;
  two separate chains later bridged are not). The better fix, since #1529,
  is to declare the whole net as one `connectivity[]` entry and
  use `legs[]` (see "Hand-routing individual legs of a bundle net with
  `legs[]`" above) instead of decomposing it at all: every leg named in one
  entry's `legs[]` belongs to the same `route_bundle()` call, so this
  exemption's pin-sharing test never even runs between them.
- **Route-vs-route collision is spacing-aware, not just overlap-aware
  (#1386, fixed).** #1057 above only ever caught a literal positive-area
  overlap between two accepted backbones (plus their via-drop landing pads
  and stub-widen boxes, #1197) — two legs that never touch but are drawn
  *closer together* than the resolved deck's own same-layer minimum-spacing
  rule (e.g. sky130's `li1.space.1`/`met1.space.1`) both composed
  `routed: true` while the resulting GDS still failed `klt drc`, precisely
  because "do these two footprints overlap" is a strictly narrower question
  than "does the deck's own spacing rule allow this gap." The same check now
  also looks up that rule for each candidate leg's own effective drawing
  layer (`klt drc --deck <family>`'s own rule table — never a second,
  private threshold; a layer with no matching `"space"` rule keeps the
  pre-#1386 overlap-only behaviour unchanged) and inflates one side of the
  comparison by that threshold before re-testing — the standard "distance
  less than d" Minkowski-sum trick, so a false-negative "not touching, but
  too close" pair is now rejected (`unrouted_nets[]`, a
  `drc_hints.notes[]`/`legs[].reason` entry naming both the other net and
  the deck's own rule id, e.g. `"comes within 0.17um of already-routed net
  'NET_1' -- closer than the resolved deck's own 'li1.space.1' minimum
  same-layer spacing rule"`) instead of silently composing. This check is
  also now **layer-aware**: two accepted legs on genuinely different
  physical layers (e.g. one fell back to
  `routing.cross_block_layer_role` while another stayed on the primary
  `routing.layer_role`) can neither overlap nor violate a same-layer
  spacing rule against each other, so they are no longer compared at all.
  Like #1057, this remains an advisory heuristic, not a substitute for
  `klt drc` — see "Geometry is advisory" above.
- **Two distinct nets whose drawn route metal meets are reported even when no
  per-leg check saw it (#9605).** The route-vs-route check above is per-leg
  and at accept time: it compares a candidate against the footprints earlier
  legs *registered*, so metal a routing path draws without registering — or
  registers smaller than it draws — is invisible to every later net, and each
  such hole was closed one path at a time (#1197, #7024, #7325). `compose()`
  now also runs one **path-independent backstop** after every leg is drawn: it
  rebuilds each drawn entry's footprint with the helper the collision check
  already measures (the backbone, via-ladder landing pads on every layer they
  land on, stub-widen boxes), unions it per declared net and per layer, and
  for every pair of distinct nets whose metal touches or overlaps on one layer
  appends one `warnings[]` entry naming both nets, the layer
  (`<layer>/<datatype>`) and a representative location in µm:

  ```json
  {
    "warnings": [
      "nets 'NET_H' and 'NET_V' have drawn route metal that touches or overlaps on layer 67/20 near (16.000, 15.210) um but share no pin -- `klt extract` will read both net labels on one node (a short), although each net reported `routed: true` and the per-leg route-vs-route check raised nothing"
    ]
  }
  ```

  *Touches* is the per-leg contact test's own definition — a shared edge or
  corner counts, a positive gap does not (that is `klt drc`'s spacing rule).
  Nets sharing a literal `{block, port}` pin are exempt exactly as above, and
  every `connectivity[]` entry carrying one `net` name is one net, so two
  entries of one net never warn against each other. It is a **warning, not a
  refusal**: both nets stay `routed: true`, nothing is un-drawn, and
  `warnings[]` is the only field that changes (additive; no schema change). A
  net the per-leg check already refused is never drawn, so it never reaches
  this check; a quiet `warnings[]` is therefore the expected outcome of every
  composition whose legs were all accepted on their own merits.

  **Limit — drawn route geometry only.** The backstop compares what
  `routed_geometry` says each leg drew (backbones, landing pads, stub-widen
  boxes), through the same footprint helper the per-leg check uses; a producer
  whose written metal differs from what `routed_geometry` records is outside
  it, as is a label-only merge (two labels on one conductor) and a
  `pins[].request` stub (which the port-request planner already refuses against
  the accepted routes); metal *inside* a block is the next two entries' checks
  (#9620, #9621). `klt extract` on the written stream remains the check for all
  of those — a clean `warnings[]` is still not proof of the intended
  connectivity, see "Geometry is advisory" above.
- **A route through another net's metal inside a `generator_report` block is
  reported (#9620).** A leg that lands on a block's *interior* pin runs through
  whatever that block drew between its edge and the pin, and no check asked
  whose metal that is: the block-interior check (#1527) is scoped to
  `blocks[].cell` blocks, the own-block spacing check (#1904) skips every shape
  a route overlaps inside a `generator_report` block — an overlap with
  unreported dummy metal (`mos_array`'s dummy columns) is not a short — and the
  backstop above compares drawn route geometry only. A nested composition
  (`klt gen-compose`'s own response used as a block) could therefore compose
  `routed: true` with an empty `warnings[]` while `klt extract` read both net
  labels on one node. `compose()` now also attributes the block metal a leg
  touches or overlaps through the block's **reported `ports[]`**: a block
  polygon on a layer the leg drew on takes the net of a port lying on it (its
  `layer`, `x_um`/`y_um` and `net`, the label the block drew), and when that net
  is not the one the leg serves it appends one `warnings[]` entry naming both
  nets, the block and its port, the layer and a location in µm:

  ```json
  {
    "warnings": [
      "net 'A' has drawn route metal that touches or overlaps metal inside block 'tgt' on layer 69/20 near (21.300, 2.000) um that carries net 'B' (the block's port 'PB'), not the pin 'PA' this net serves on that block -- `klt extract` will read both net labels on one node (a short), although the net reported `routed: true` and neither the route-vs-route checks nor the net-contact backstop look at metal inside a block"
    ]
  }
  ```

  The other net is named by the `connectivity[]` net that declares the port as
  a pin when there is one, else by the port's own `net`, else (#9628) by a text
  label in the block's own stream that sits on the metal: a nested
  composition's *internal* nets — routes it drew but never promoted to a
  `pins[]` entry — are named only there, in the labels `klt extract` reads a
  net from, and no `ports[]` entry reports them. Such a warning reads `a text
  label inside the block, not a reported port` where a port would be named; a
  port on the polygon always wins over a label. Labels are read on the label
  layer the PDK pairs with a layer some leg is routed on, so a label on another
  plane names nothing, and a layer no leg is routed on (drawn only as a via
  ladder's landing pad) is attributed through ports alone. Nothing is raised when
  the polygon carries a pin of the leg's own net, or a port or label whose net
  equals the one reported by a pin the leg serves on that block (one node by
  construction), or a pin of a net that shares a pin with the leg's net (the
  exemption above); nor for **anonymous** metal — a polygon no port and no
  label lies on, or one whose ports name no net and are declared in no
  `connectivity[]` entry — which is the dummy-metal case #1904 is right to
  skip. One entry per (net, block, layer, other net) however many polygons or
  ports it spans, reported at its lowest site; only blocks the net has a pin on
  are read, and `blocks[].cell` blocks stay with #1527 (unchanged). A **warning,
  not a refusal**: nothing is
  un-drawn, and `warnings[]` is the only field that changes (additive). The
  attribution is only as good as what the block reports and labels: metal whose
  net a block names on neither a port nor a label, or names only on another
  layer, stays unattributed, so a quiet `warnings[]` is still not proof of the
  intended connectivity — `klt extract` on the written stream remains the
  check.
- **A leg drawn over a block's own metal of another net is reported too
  (#9621).** The two checks above see route metal and the block metal a reported
  port lies on, so a leg that crosses a placed block's *interior* strap of a
  different net that no reported port lies on — a top-level `VDD` leg drawn over
  a nested block's own `GND` strap on the same layer — composed `routed: true`
  with an empty `warnings[]` while `klt extract` read `GND|VDD` as one node.
  `compose()` now also extracts each placed block
  (the same `LayoutToNetlist` connectivity `ports_from_labels` uses) the first
  time a drawn route comes within its bounding box, and names the block's nets
  through its declared `ports[]`: a port's net is the extracted net under it,
  ports on one net form one block net, and that net is labelled by the port's
  `net` (else its `name`). For each block net that the route's net does not
  name as a pin, one `warnings[]` entry is appended per route net, block, block
  net and layer where the route metal touches or overlaps it, in the composed
  frame (`blocks[].orientation` and the placed offset applied):

  ```json
  {
    "warnings": [
      "net 'VDD' has drawn route metal that touches or overlaps metal inside block 'm2' on layer 69/20 near (60.825, 1.000) um -- the block's own net 'GND', which 'VDD' does not name as a pin -- `klt extract` will read both net labels on one node (a short), although the net reported `routed: true` and the route-vs-route check raised nothing"
    ]
  }
  ```

  Only a **declared** block net can be flagged: interior metal no port reaches
  is not a net the composition names, so it stays quiet (an interior-vs-interior
  short is `klt extract`'s job). A block net holding any pin the route's net
  names is its own, and a net sharing a literal pin with the route's net stays
  exempt as above, so landing on your own pin never warns; nor does a block net
  the block labels with the route's own net name, with the name of a net that
  shares a literal pin with it, or like a pin the route's net serves (its ports'
  `net` is the label `klt extract` reads, and two equal labels on one node are no
  merge, so each is one node). A net and block the check
  above already reported on that layer are not repeated here: one short, one
  entry. That match is on the route net, block and layer only, **not** the block
  net: if the check above reported one block net there and this one finds a
  *different* declared block net on the same route net, block and layer, the
  second entry is not added. `warnings[]` is non-empty either way, so a gate on
  it still fires; only the message can name fewer nets than are shorted, and
  once the reported one is cleared a re-run names the other. Like the
  route-vs-route entries it is a **warning, not a refusal** — the leg stays
  drawn and `routed: true`, and `warnings[]` gains additive strings only
  (listed after the entries above). A port with no usable `x_um`/`y_um`
  names no net, a tiled (`array`) block is read at its first tile only (as
  every other block-geometry read here is), and a PDK without an extraction deck
  is skipped. A block's stream is read for its real bounding box, but the net
  extraction runs only once a drawn route reaches that box, so a composition
  whose routes stay clear of every block pays no extraction.
- **A via drop that crowds the target block's own via cuts is now rejected
  (#5398, fixed).** The own-block checks above compared only *metal*. A via
  drop landing on a pin inside a PDK-authored cell with its own cut array
  (sg13g2's `npn13G2` emitter/base `Via1` arrays) could place its cut a few
  nm from — without overlapping — the cell's own cuts, composing `routed:
  true` with one `via1.space.1` finding per neighbouring cut. The same
  deck-driven same-layer `"space"` lookup is now applied to each drop's cut
  layer against the block's own cuts on it (cuts the new cut overlaps merge
  with it and are exempt). A near miss reports the net in `unrouted_nets[]`
  (so the composition is `partial`, exit code `3`) with a `legs[].reason` /
  `drc_hints.notes[]` entry of the form `"draws a via cut on layer (19, 0) at
  (x, y) that comes within 0.018um of block 'a''s own via cuts on that layer
  -- closer than the resolved deck's own 'via1.space.1' minimum same-layer
  spacing rule ..."`. Reach the net at a port outside the array, or route on
  the block's own metal plane so no via is needed. Like the checks above this
  is advisory — see "Geometry is advisory".
- **A via drop whose cut breaks a deck rule against a plate layer is now
  rejected (#9658, fixed).** Every check above compares metal against metal,
  or a cut against a same-layer spacing rule, so none consulted a rule that
  relates a *cut* to a *plate*. sky130's MiM capacitor is the case: its
  bottom plate is `met3` and its top plate `capm` (`89/44`), and
  `capm.enclosing.via3.1` / `capm.separation.via3.1` hold a `via3` cut
  (`70/44`, the met3↔met4 cut) at least 0.14 µm from a `capm` edge or at least
  0.14 µm inside it. A leg on `routing.layer_role` / `connectivity[].layer_role`
  `"metal5"` (met4) that lands on a port on the narrow `met3` strip the top
  plate leaves uncovered drew its cut on that strip and composed `routed:
  true` with an empty `warnings[]`; `klt drc` on the output was the first to
  report it. Each drop's cut is now evaluated against every such rule the
  resolved deck holds — plain `enclosing` / `separation` rules whose
  `other_layer` is the cut and whose `layer` is a *non-conductor* (the same
  `klt drc` measurements, including a cut that straddles the plate's edge) —
  read against the plate geometry the drop's own block draws, never a literal.
  A rule naming a metal, poly or active layer is a conductor's enclosure of
  the cut and stays the landing pad's business. A cut that breaks one reports
  the net in `unrouted_nets[]` (`partial`, exit code `3`) with a
  `legs[].reason` / `drc_hints.notes[]` entry of the form `"draws a via cut on
  layer (70, 44) at (x, y) that comes within 0.1um of block 'cap''s own (89,
  44) plate -- closer than the resolved deck's own 'capm.separation.via3.1'
  minimum separation rule (0.14um) ..."`. **Land the net from below:** a port
  on a plate that lies under another plate is reached by a route on a *lower*
  plane (`connectivity[].layer_role`), whose ladder needs a cut — met2↔met3's
  `69/44` — that no `capm` rule names; or reach the net at a port outside the
  plate. The cause is the plate rule: a cut that close to a `capm` edge is a
  real violation whichever way it is drawn, and no landing pad can enlarge
  the plate. A properly enclosed cut, a distant one, and a cut on a layer no
  plate rule names compose exactly as before. Own block only, as above:
  another block's plates, and nets already routed, are not read. Like the
  checks above this is advisory — see "Geometry is advisory".
- **A route-vs-route collision now retries onto `routing.cross_block_layer_role`
  instead of failing the net outright (#1680, fixed).** #1057/#1386 above only
  ever *rejected* a leg that collided with a different net's already-accepted
  route — even when `routing.cross_block_layer_role` was configured, since
  that fallback only ever fired from `route_two_pin()`'s own checks 3/4
  (a leg crossing another pad or drawn shape on its *own* block, #1168/#1393)
  before this issue; the #1057 check runs one level up, in `route_bundle()`,
  *after* `route_two_pin()` has already returned, so it had no way to trigger
  that same retry. Two different nets sharing one `routing.layer_role` purely
  because it is the request's one primary layer — not because either
  genuinely needs that physical plane — could not resolve a crossing between
  them the way a real board/chip would: assigning the two to different metal
  layers with a via at the crossing point. When `routing.cross_block_layer_role`
  is configured, a leg rejected this way is now retried with the primary and
  cross layers swapped — the identical pin pair re-routed by `route_two_pin()`
  on `routing.cross_block_layer_role` (its own via-drop resolution handling
  the transition off each port's native layer, exactly as it already does for
  a same-block self-net that fell back there) — and accepted only if the
  retried leg *also* clears the collision check on the cross layer. A leg
  that collides with an already-accepted route on **both** layers still fails
  the whole net (`unrouted_nets[]`, a `legs[].reason` entry naming the
  colliding net) — this is a bounded, one-level retry, not a general router,
  and a genuine same-layer short with no `routing.cross_block_layer_role`
  configured is entirely unaffected, rejecting exactly as before this issue.
- **A rejected leg now climbs the PDK's own metals stack automatically
  (#6920, fixed).** The bounded retries above all live on the planes the
  request named: the one-jog backbone plus its detour lanes and channel
  tracks on `routing.layer_role`, the one configured
  `routing.cross_block_layer_role` hop. A leg the fixed shape can never
  route on its own plane — most visibly a same-facing port pair in a row
  placement, whose connecting run reaches a pin from behind (#1895), or a
  leg colliding with an earlier net's route once several nets share the row —
  used to leave the net in `unrouted_nets[]` with nothing left to try, even
  though every such rejection text already pointed at the escape ("route to
  a layer_role with a metal2/via stack instead"). `route_bundle()` now
  retries such a leg on each higher metal of the resolved PDK's own
  `metals` stack before reporting it unroutable: each attempt is a full
  `route_two_pin()` pass (every routability check, via-drop ladder included)
  against that plane's own drawn-block geometry, gated by the same
  route-vs-route check, and drawing at the plane's own deck-minimum width
  when `routing.width_um` is narrower. Every via landing must clear unrelated
  conductors in the placed cells across the entire ladder. Automatic climbs
  skip GF180A's 30K top and require a top landing of at least 0.75 µm per
  side on GF180B. The B/C/D top backbones use a minimum width of 0.44 µm.
  The climb is off for a net that
  named its own plane (`connectivity[].layer_role`, #1655 "explicit wins")
  and for caller-supplied `waypoints_um` paths; a request that configured
  `routing.cross_block_layer_role` keeps that retry first, the climb
  continuing past it only when the configured hop also fails.
- **A rejected leg now names the already-routed net that blocked it as
  structured data (`blocking_net`, #6961, fixed).** The route-vs-route
  collision wording above ("crosses already-routed net '<other>'") embedded
  the blocker's label in prose a caller had to parse back out to decide
  which `connectivity[]` entries to reorder. Since #6961 every rejected leg
  whose rejection names an already-routed net — including each rejected leg
  of a `status: "partial"` net, independently — carries that net's own label
  as a `nets[].legs[].blocking_net` field (the exact `connectivity[].net`
  string, carried alongside the reason from the conflict check itself), and
  everything else is unchanged: `unrouted_nets[]` stays a list of names,
  reasons/status/exit codes are byte-identical, a successful cross-layer
  retry discards the earlier collision (no field on the accepted leg), and
  geometry-based rejections that name no net omit the field. See "Two-plane
  crossing capacity and the per-leg `blocking_net` (#6961)" below for why a
  two-plane composition has no fixed crossing-net capacity and which two
  entries to try reordering.
- **A via-drop landing pad (or stub-widen box) is checked against its *own*
  block's other drawn geometry, not just against `bbox_um`/`ports[]` (#1520,
  fixed).** The two checks above only ever compare a candidate leg's own
  footprint against *other* nets' already-accepted geometry. Nothing
  previously checked the fixed-size landing pad a via-drop draws (or a
  stub-widen box, #496) against the geometry of the **same block it lands
  on** — a gap that matters specifically for a `blocks[].cell` block (an
  existing stream this command did not generate): the only way to declare a
  port on such a block is to hand-declare it on geometry the cell already
  contains, since a pre-existing stream never reports its own `ports[]`. A
  port declared on an internal wire is legitimate, but the fixed-size pad
  drawn there (`_VIA_LANDING_SIZE_UM`, independent of `width_um` — see
  "Via-drop routing" below) can land close enough to a *different* part of
  that same wire (e.g. a perpendicular leg near a corner the port sits close
  to) to violate the resolved deck's own same-layer spacing rule. The pad
  legitimately touches (merges with) the wire at its own declared port —
  that is never a violation — but the merged shape can still have a
  self-notch elsewhere, which is a real `klt drc` finding (a rule-deck
  `"space"` check is net-agnostic) even though both shapes are the same
  electrical node. This is now caught before anything is drawn: the net is
  reported **unroutable** (`unrouted_nets[]`, `routed: false`, a
  `legs[].reason` entry naming the block and the violated rule id) instead
  of silently composing `routed: true` with the violation left for a later
  `klt drc` run to discover. As with the two checks above, this is an
  advisory heuristic against the block's own drawn shapes on the pad's
  layer, not a substitute for `klt drc`.
- **An inter-block leg's own approach stub is no longer a silent short to
  its own block (#1527, fixed).** The self-net drawn-metal check above
  (#453/#469) only ever ran for a **same-block** self-net — a leg whose two
  pins sit on *different* blocks skipped it entirely, even though such a leg
  still draws an approach stub inside *each* endpoint's own block on its way
  out, exactly like a self-net's backbone does. Nothing checked that stub
  against the block's other drawn geometry: the whole-block bbox check
  (#199) above only ever modelled a pin's own block by its `bbox_um`, with
  an unavoidable margin (`_port_edge_margin_um`) exempting the approach stub
  from being flagged at all — so the one region a leg is *guaranteed* to
  draw metal in was the one region with no obstacle model. This mattered
  most for a `blocks[].cell` block tapped by **coordinate**: the declared
  port sits on one of the block's own internal wires (see "Hierarchical
  composition and library cells (#1189)" below), and an escape direction
  that happened to run across a *different* net already drawn inside that
  same block composed `routed: true` and DRC-clean (a metal-on-metal overlap
  merges into one polygon — a short, not a spacing violation, invisible to
  any rule deck) while `klt extract` silently merged the two nets onto one
  node. `route_two_pin()` now runs the same drawn-metal comparison the
  same-block self-net check above uses, once per endpoint whose own block is
  a `blocks[].cell` block: that endpoint's drawn leg against its *own*
  block's other drawn shapes on the route layer, excluding only the shape
  its own port lands on. A crossing is reported **unroutable**
  (`unrouted_nets[]`, `routed: false`, a `legs[].reason` entry naming the
  block) instead of drawn. **Deliberately scoped to `blocks[].cell`
  endpoints, not every block.** A `blocks[].cell` block's every `ports[]`
  entry is hand-declared by the caller directly onto the stream's own
  geometry, so "every merged shape my own port does not land on is a
  genuinely different net" is a sound assumption there. It is not sound for
  a `generator_report` block: e.g. `mos_array`'s own `dummy` matching
  columns (added by default) draw real, unreported metal pads flanking the
  array purely for layout matching, already excluded from the netlist by
  `klt extract`'s own dummy-suppression convention (#295/#462) — this check
  cannot tell that apart from an actual obstacle, so a `generator_report`
  endpoint is left to the coarser whole-block bbox check above, unchanged.
  As with the checks above, this is an advisory heuristic against the
  block's own drawn shapes on the route layer, not a substitute for `klt
  extract` — see "`unrouted_nets: []` plus a clean `klt drc` is not a
  connectivity guarantee either" above.
- **A leg's approach into its own block is spacing-rule-aware, not just
  overlap-aware (#1904, fixed).** Every own-block check above tests for
  *contact*: a positive-area overlap (#453/#469 and #1527's own-block escape
  check) or a `bbox_um` crossing beyond `_port_edge_margin_um` — a flat
  per-block **margin** allowance ("this is how deep inside its own block my
  port sits"), not a rule lookup. So an approach that threads a gap in the
  block's *own generator-drawn geometry* narrower than the resolved deck's
  own same-layer `"space"` rule overlapped nothing, stayed inside its
  allowance, and composed `routed: true` with no warning — leaving a real
  `metal1.space.1`/`li1.space.1` violation for a downstream `klt drc` run to
  discover. The reproduction: a `diff_pair` (`splits: 1`) draws its two
  gate landing pads asymmetrically — `Q2_1_G`'s sits at the block's own
  outer edge, reachable with no obstruction, while `Q1_1_G`'s sits
  sandwiched between the two interleaved rows' own S/D metal columns,
  reachable only by threading that channel. An external bundle net dropping
  onto `Q1_1_G` ran down it with ~0.01µm of clearance against gf180mcu's
  own 0.23µm `metal1.space.1`, on a `diff_pair` block that is DRC-clean
  standalone. The same spacing-rule lookup #1386 introduced
  (`_min_spacing_um_for_layer`, reading `klt drc --deck <family>`'s own rule
  table) is now applied to a leg's whole drawn footprint against **the
  blocks its own pins sit on**, so such a leg is reported (`routed: false`,
  a `legs[].reason` entry naming the block, the violated rule id, and the
  measured clearance) rather than drawn. Two classes of shape are
  deliberately exempt: whatever the leg's own endpoints land on (the leg is
  *meant* to merge with the block's wire there — a self-notch in that merged
  shape is #1520's business, above), and anything the footprint literally
  **overlaps** — that is a *short* question, owned by the checks above and
  deliberately not flagged for a `generator_report` block's
  legitimately-drawn-but-unreported geometry (`mos_array`'s dummy matching
  columns, the false-positive class #1527 had to scope around). Merged metal
  has no gap left to violate a `"space"` rule, so excluding it keeps this
  check from re-litigating that decision; what remains is a genuine near
  miss, which is a real `klt drc` finding against dummy metal exactly as it
  is against any other drawn shape, since a rule-deck `"space"` check is
  net-agnostic. A caller who needs to reach a recessed port like `Q1_1_G`
  anyway has the usual escapes: route that net on another plane
  (`connectivity[].layer_role`, or `routing.cross_block_layer_role`, which
  this leg now retries onto automatically when configured), supply
  `waypoints_um` that approach from a clear side, or reach the net at a port
  that is not recessed between the block's own drawn metal. As with the
  checks above, this is an advisory heuristic against the block's own drawn
  shapes on the route layer, not a substitute for `klt drc`.
- **Two legs of one net can no longer leave a sub-rule notch between them
  (#9156, fixed).** The route-vs-route collision check above exempts a net's
  own earlier legs on purpose: they are one conductor, so their overlap is
  the merge, not a short. Nothing else compared them, so a *near miss*
  between two legs of one net composed `routed: true` and left a real
  same-layer `"space"` violation for `klt drc` to find. The reproduction
  comes from `klt layout-plan execute` on gf180mcu: a group's body tie
  (#5546) makes `TAP_PAD0` a pin of the group's bulk net, and two adjacent
  groups' taps are joined by a backbone jogged one route width below the
  row, finished at each pad with the pad-width stub-widen box (#496) that
  ends at the jog's centreline. A later leg of the same net, a feed from a
  pin far down the row, takes the under-row detour lane one route width
  below that jog, and the stub's overhang then sits 0.115um over the lane's
  top edge: a 0.095 x 0.115um notch against `metal1.space.1`'s 0.23um. The
  same spacing-rule lookup #1386 introduced is now applied to a candidate's
  whole drawn footprint against the metal its **own net's** earlier legs
  drew on that layer, as the last check a leg passes. The gap it *adds*, a
  notch of the merged outline or a gap between two of its islands (the same
  `space_check` a `"space"` rule runs), declines it: `routed: false`, a
  `legs[].reason` naming the measured gap and the rule, issue #9156. The
  rejection is climbable, so a configured `routing.cross_block_layer_role`
  and the automatic plane climb are tried before the leg is given up, and
  `legs[].waypoints_um` can steer it clear by hand. Two consequences a
  caller should expect: a net can now report legs declined where an earlier
  release drew a notch, with their pins left in `unrouted_nets[]`; and
  nothing changes for legs that touch or overlap, since merged metal has no
  gap left to violate a rule, exactly as for every check above.
- **A leg that begins where same-net metal *ends* no longer leaves a
  sub-minimum width neck (#11063, fixed).** Every check above that compares
  a leg with its own net's metal — the own-block checks against the block's
  wire the leg lands on, and #9156's same-net ledger — tests *spacing* or
  *overlap*. A merge is not automatically clean, though: a rule deck's
  `"width"` rule reads one merged conductor, and two wires that meet
  end-to-end with no corner between them merge into one narrower than
  either. The reproduction: a met1 rail ends flat at a point P, and a
  same-net leg starts at P and leaves perpendicular to it — a strap
  dropping onto the end of a rail another stage drew, or a later leg of the
  same request. Each end is flat, so the merged metal lacks its outer
  corner square and its two reentrant corners sit `width x sqrt(2) / 2`
  apart: 0.120um on sky130 met1 at 0.17um, under `met1.width.1`'s 0.14um.
  Every stage composed `routed: true` with `drc_hints.notes: []`, and only
  `klt drc` reported the two `met1.width.1` findings, with nothing pointing
  at the junction. `compose()` now runs the resolved deck's own `"width"`
  rule (`width_check`, the primitive `klt drc` runs) on a candidate's whole
  drawn footprint merged with the net's whole conductor — the drawn geometry
  of the net's blocks, and the legs already accepted for it, including those
  of other `connectivity[]` entries sharing its `net` label — and declines
  the leg for a neck the merge *adds*, with the same before/after attribution
  #9156 gives a gap. So a block pad that fills the corner keeps the leg, and
  a leg that only shortens or splits a neck already there is not blamed for
  it. A declined leg reports `routed: false`, a
  `legs[].reason` naming the measured width, the rule id and the junction
  (`leaves a 0.12um-wide neck at (5, 0) where it meets … 'met1.width.1'`).
  A layer with no `"width"` rule in the deck keeps the checks above, as for
  spacing. The rejection is climbable, so a net that did not name its own
  plane is tried on the plane above first — a via landing pad at the
  junction covers the missing corner — and only a net that did
  (`connectivity[].layer_role`) is declined outright. A same-plane corner is
  still drawn the way it always was: run one wire half a route width past
  the point where the other begins (the block's own wire, or a
  `legs[].waypoints_um` detour that leaves the port *along* that wire before
  turning), or draw the turn as one leg
  (`… -> (x, y_rail) -> (x_rail_end, y_rail)`). A bundle net whose leg is
  declined here still falls back to its other spanning-tree edges, which is
  often that same corner drawn as one leg. Nothing changes for a straight
  continuation from a flat end, a T, or a corner drawn within one leg: those
  merge without a neck.
- **Two inter-block nets sharing one row channel can now both route via a
  channel track retry (#1467), but only when their spans nest — a
  genuinely crossing pair is still a capability ceiling.** Before this
  issue, the router drew every inter-block net's fixed-shape backbone at
  the *same* channel y whenever two nets faced the same direction off the
  same row (`manhattan_backbone`'s both-vertical-facing branch), so the
  *first*-processed net always won the channel and every other
  contending net was rejected outright with `"crosses already-routed net
  ..."` — see "Channel track assignment (`#1467`)" below for the retry
  this issue adds and its exact scope. That retry is a **single-sided,
  y-offset-only** mechanism, and single-sided access (every port on the
  *same* edge, approached by a vertical stub from the row below) can only
  resolve **nested** span pairs — a wider (outer) net on a farther track
  clearing a narrower (inner) net's own approach stub, which sits inside
  the outer net's horizontal run by construction. Two nets whose spans
  *cross* (partially overlap, with neither fully containing the other) are
  **not** resolvable by any y-offset: whichever one lands on the farther
  track still has an endpoint inside the nearer net's span, so its own
  approach stub crosses the nearer net's horizontal run regardless of how
  far it is pushed. This is the same "capability ceiling" framing as the
  two obstacle cases above — the router reports the crossing net
  unroutable rather than drawing a short — and, per the design decision
  this issue recorded (`docs/design/gen-compose-track-assignment.md`), a
  caller who hits it needs either a caller-supplied `waypoints_um` detour
  (see "Routing same-facing port pairs with waypoints_um" below) or a
  second routing plane (`routing.cross_block_layer_role`, below) for one
  of the two nets.
- **A pin's own `_port_edge_margin_um` allowance no longer funds a crossing
  on the side its port does not face (#1895, fixed).** The whole-block bbox
  check (#199) above compares a leg's *total* crossing of its own pin's
  block against that pin's edge margin, with no account of where in the
  block the crossing sits — so a leg that never approaches from the side its
  port faces at all, and instead tunnels in from the opposite one, was
  funded by an allowance describing metal on the other side of the block
  entirely (on a tall block, enough to cross straight over another device's
  terminal undetected). `route_two_pin()` now also measures a leg's crossing
  of the *far* side of each of its own pins' blocks — the half the port does
  not face — separately, and holds that to the check's own half-width
  inflation term alone, never to the facing-side margin; an ordinary
  approach along the port's own facing direction never enters that region
  and is unaffected. This is the same "advisory heuristic, not a substitute
  for `klt extract`" caveat as the checks above — see "`unrouted_nets: []`
  plus a clean `klt drc` is not a connectivity guarantee either" above.
- **A multi-hop via-drop ladder's intermediate landing pad is now compared
  against other nets' geometry too, on its own layer (#1913, fixed).** The
  route-vs-route collision check above (#1057/#1197) only ever compared a
  candidate leg's drawn footprint against other legs *on the leg's own
  primary `routing.layer_role`* — a multi-hop ladder's intermediate/far
  landing pads (see "Multi-level via-drop" below) sit on a plane the leg's
  own primary layer never names, so they were excluded from both sides of
  the comparison. Two unrelated nets whose ladders both land an intermediate
  pad on the same plane at overlapping points — e.g. a `"metal3"` signal
  net's li1→met1→met2 ladder dropping a met1 pad exactly where an unrelated
  `"metal2"` (met1) rail's own backbone runs — composed `unrouted_nets: []`,
  both legs `routed: true`, with `klt drc --deck <family>` also reporting
  clean: a metal-on-metal overlap merges into one polygon in the composed
  GDS, a short rather than a spacing violation, so no rule deck has anything
  to flag. **`klt drc` was never the right backstop for this failure class**
  — only `klt extract`'s own net list could show it (the same correction
  #1527 already made for a `blocks[].cell` endpoint's coordinate-tapped
  short). Every via-drop's landing pad is now compared against other nets'
  already-accepted geometry keyed to *its own* layer, not just the leg's
  primary one, so this class of short is now reported **unroutable**
  (`unrouted_nets[]`, a `legs[].reason` entry naming the colliding net)
  instead of silently composing. Scoped to a literal positive-area overlap
  only — an intermediate pad's mere *near-miss* spacing gap against another
  net's geometry is left to `klt drc`'s own same-layer `"space"` rule for
  that pad's layer, which (unlike an overlap) can and does still see it; this
  also avoids over-rejecting a single-hop `routing.cross_block_layer_role`
  retry (#1680 above), whose own bridging pad sits at a fixed pin location no
  channel-track retry can nudge clear of a merely-nearby (not overlapping)
  neighbor.

## Via-drop routing (metal2/via, #454)

Re-raising #433's Ask options 1/2 (the merged #433 fix implemented only
option 3, "fail visibly"): a family whose curated `ExtractionDeck` already
declares a second routing-metal level and the via that lands on it
(sky130's `EXTRACTION_DECK.metals=((67,20),(68,20),(69,20))` /
`.vias=((67,44),(68,44))`; gf180mcu's Metal1→Metal5 stack; IHP-Open-PDK's
`sg13g2`/`sg13cmos5l`, issue #1474, Metal1→Metal3 of their own
Metal1→TopMetal1/TopMetal2 stacks) now exposes that
second level as a second `routing.layer_role` (`"metal2"`) plus the via role
that connects it back to the base `"metal"` role (`"via1"`) — sourced
directly from the deck's own `metals`/`vias` tuples in
`klayout_tools.gen.PDK_ROLE_LAYERS`, never a second, private layer map.
sky130's deck now declares a third level too (met2, issue #508): `"metal3"`
plus `"via2"` (the met1↔met2 via) work the same way one level up. Before
issue #1567, a `"metal3"` backbone could only via-drop one level down (to a
pin already on `"metal2"`); a pin still on the base `"metal"` role, two
levels down, was rejected outright. Since #1567 the via-drop instead walks
the *full* `metals`/`vias` ladder between the two layers, so a `"metal3"`
backbone reaches a base-`"metal"` pin too — see "Multi-level via-drop" below.

Selecting `"metal2"` changes what `route_two_pin()` draws, not the
request/response shape: the Manhattan backbone still runs between the same
two composed-frame port positions (`manhattan_backbone`'s own geometry is
unchanged), but now on the second metal (sky130 met1) instead of the base
metal (li1). At each endpoint whose own reported layer differs from the
resolved `routing.layer_role` — every currently-generated block's pads, since
no `klt gen` generator draws on `"metal2"` itself — the router drops a via
(sky130 mcon) plus a landing-pad square on *both* the backbone's own layer
and the pin's own layer, centered exactly on that pin's own composed-frame
position (`gen_compose._resolve_via_drop_layer`). The backbone itself never
touches another pad's base-metal layer, so a same-block bus that would
otherwise cross #433's own pad-crossing rejection is now routable instead of
`unrouted_nets[]`.

Each via-drop pad is sized independently for its metal/via pair: its side
is the maximum of the 0.42 µm baseline, the square root of the metal's
minimum area, and the width-floored via side plus twice the applicable
enclosure margin. The margins come from the resolved family's curated DRC
deck; both sides of every hop are checked. On sky130's via4 hop this grows
the met4 pad to 1.18 µm (0.8 + 2 × 0.19), while met5's 2 µm area floor
already exceeds its 1.42 µm enclosure floor (0.8 + 2 × 0.31). Missing
enclosure rules leave the existing baseline and area floors intact. This is
the sizing of both terminal pads; `routing.minimal_ladder` replaces the
baseline on the pin's own layer with what the deck requires there (issue
#9526, see the `routing` field above).
On gf180mcuC/D the top-metal pad is additionally floored to 0.44 µm
(#6612) and 0.75 µm (#6645): the native metaltop deck both 5LM variants
select enforces `MT.1` width ≥ 0.44 µm and `MT.4` area ≥ 0.5625 µm² on
Metal5 — rules the curated deck cannot express (its `metal5.width.1` is
0.28 µm, its `metaltop.width.1` sits on MetalTop, a layer no 5LM
composition draws, and `MT.4` is not transcribed at all), so those two
floors are keyed
by variant instead of resolved from the deck. The area floor is the
binding one: its 0.75 µm square side subsumes `MT.1`'s 0.44 µm, and an
isolated top-metal landing pad — the exact geometry #6645 reproduced
routing two coincident lower-metal ports through `top_metal` — drawn at
the width-only floor was 0.1936 µm², below `MT.4`. The floors shape the
drawn pads (they compose into the same per-pair floor as the area and
enclosure rules) and the landing search's reserved footprint alike.
Because they are
part of the resolved per-pair floor, a `routing.landing_pad_size_um`
override below 0.75 µm on gf180mcuC/D Metal5 is rejected up front as an
application error naming `MT.4` (native runset, 9K/11K) — the binding,
largest floor — like any other
below-deck-floor override.
Pads round outward onto the output grid, preserving their margin against
the rounded via cut as well as their minimum size.
Compose uses these rounded pad footprints when checking a leg against accepted
routes on each landing layer. Automatic climbs also check clearance to placed
metal around every landing. On gf180mcuB Metal4 and gf180mcuC/D Metal5, the
9K/11K top-metal spacing rule (MT.2a) requires at least 0.46 µm.

```json
{
  "pdk": { "variant": "sky130A" },
  "blocks": [{ "id": "arr", "generator_report": "arr.json" }],
  "placement": { "strategy": "row", "order": ["arr"], "spacing_um": 1.0 },
  "connectivity": [
    {
      "net": "EBUS1",
      "pins": [
        { "block": "arr", "port": "Q0_E" },
        { "block": "arr", "port": "Q1_E" }
      ]
    },
    {
      "net": "EBUS2",
      "pins": [
        { "block": "arr", "port": "Q1_E" },
        { "block": "arr", "port": "Q2_E" }
      ]
    }
  ],
  "routing": { "layer_role": "metal2", "width_um": 0.17 },
  "options": { "cell_name": "bjt_bus", "output": "bjt_bus.gds" }
}
```

Against an 8-unit `bjt_array` (the exact repro #433's own tests use), both
`EBUS1`/`EBUS2` now come back `routed: true` — where the same request with
`routing.layer_role: "metal"` reports both in `unrouted_nets[]` with #433's
own rejection reason. The composed output is DRC-clean against `klt drc
--deck sky130`, and `klt extract --deck sky130` merges exactly the three
targeted emitters (`Q0_E`/`Q1_E`/`Q2_E`) into one node — every other emitter
and every base tie stays its own distinct node, matching the hand-drawn `klt
draw` workaround #454 was filed to replace.

A route can land directly on a pin whose declared layer matches the
backbone. For example, an ordinary guard-ring `TAP_*` port on `"metal"`
accepts a `"metal"` route. When the layers differ, the router needs a
supported via or contact path. A sky130A `cap_top_plate` or
`cap2_top_plate` port has no supported drop from a routing metal, so both
ordinary compose and layer suggestion report that leg as open. A metal route
to a bare N-well pin also needs a contacted well tap. For example, when a
sky130A li1 backbone ends at an N-well pin (64/20), `klt gen-compose` lists
the net in `unrouted_nets` and exits with code 3. The rejection names the
repair, and `connectivity[].well_taps` requests it -- see [Well-tap repair
for a bare well pin](#well-tap-repair-for-a-bare-well-pin-connectivitywell_taps-8879).

One case draws a *contact* ladder down to a deck diffusion-class role instead
of declining to act, one case draws a multi-level *ladder* between two metal
levels, and two cases are rejected outright, reporting the net unroutable
rather than drawing something that does not connect:

- A pin reported on a deck **diffusion-class role** — `ExtractionDeck.active`
  or `ExtractionDeck.tap` (issue #2312 added the latter; on a family whose
  `tap` role *is* its `active` role, e.g. gf180mcu's `22/0`, the two
  coincide) — such as `bjt_array`'s `add_collector_ring` collector-tie tap
  ports, `COLL_N`/`COLL_S`/`COLL_E`/`COLL_W` (issue #1894, reported on the
  `tap` role since #2312). Unlike an ordinary `TAP_*` ring
  port above, `COLL_*` is reported this way specifically so a caller can
  strap a **new** connection onto the ring from outside its own
  generator-time footprint — there is no pre-existing via at the new landing
  point, so `gen_compose` drops through `ExtractionDeck.contact` (the
  licon/comp-contact that lands on `ExtractionDeck.metals[0]`) and, if
  `routing.layer_role` resolves higher than that, the ordinary metals-stack
  ladder above on top of it — one drawn contact plus every intermediate
  landing pad, exactly like any other multi-hop drop. Before #1894 this fell
  into the same "already covered, nothing to do" bucket the ordinary `TAP_*`
  case above still uses: no via, no landing pad, no contact ever drawn, yet
  the leg still reported `routed: true` and a clean `klt drc` — an open
  collector strap (`klt extract` recovers the collector as its own
  unstrapped node) that neither of this command's own success signals could
  catch. Routing a `COLL_*` port together with an unrelated same-block net in
  the same request is also now correctly checked for a short between them
  (the missing via-drop previously left that leg's landing point invisible to
  the same-block footprint-collision check "Route-vs-route collision is
  spacing-aware" documents) — see `tests/test_gen_compose.py`'s
  `test_compose_bjt_array_collector_ring_strap_draws_a_real_contact`/
  `..._does_not_short_an_unrelated_net` for the worked repro this paragraph
  summarizes. `pins[]`'s own diffusion-role caveat ("Top-level pins without
  routing (`pins[]`, #210)" above) is unaffected: a `COLL_*` port named
  there still has no label convention to attach to and stays a "partial
  success," since `pins[]` never draws metal or a contact at all — only
  `connectivity[]` routing gained this fix.

  **A drawn strap is not the same as a *recognised* one (issue #2312).**
  #1894's contact ladder makes the strap physically real, but a strap onto a
  ring whose own tie shape sits on the bare `active`/diffusion role is still
  invisible to `klt extract`: an extraction deck derives its substrate-tie
  region from the **`tap`** mask outside every `nwell`, so a bare-`active`
  ring is just an unrecognised diffusion island and every device's collector
  stays on a separate, floating `vsubs` node no matter how the ring is
  strapped. Both success signals — `gen-compose`'s `routed: true` and a clean
  `klt drc` — held while the extracted netlist was wrong. `klt gen
  bjt_array` now draws its collector ring on the `tap` role (see
  [`gen.md`](gen.md)'s `bjt_array` section), so `klt extract` recovers the
  `COLL_*`-bearing net and the substrate net as **one** node. Regression:
  `tests/test_gen_compose.py`'s
  `test_compose_bjt_array_collector_strap_merges_the_substrate_net_under_extract`.

- A pin whose layer is a *different* metals-stack level than
  `routing.layer_role`, more than one via hop away (issue #1567). Every
  family's third level (`"metal3"`/`"via2"`, sky130 issue #508, gf180mcu
  issue #1058, `sg13g2`/`sg13cmos5l` issue #1474) is where this first
  becomes real: a `"metal3"` route to a pin still on the base `"metal"` role
  (sky130 li1, gf180mcu Metal1, `sg13g2`/`sg13cmos5l` Metal1) is two via
  hops away. `gen_compose` walks the resolved deck's `metals`/`vias` stack
  one level at a time and draws the *full* ladder — a via plus a landing pad
  at every intermediate level, all at the pin's own position, exactly as the
  single-hop case already does per level (see "Multi-level via-drop" below)
  — rather than rejecting it. The only way this still fails is a genuine gap
  in the resolved deck itself: some hop along the way has no via declared in
  `ExtractionDeck.vias` (not the case for any two `routing.layer_role`
  values this table currently exposes on sky130, gf180mcu, `sg13g2`, or
  `sg13cmos5l` — each family's `"metal"`→`"metal2"`→`"metal3"` prefix is a
  fully-connected run of declared vias). A route can name any metal plane
  exposed by a role for its family. On SG13G2, `cap_bottom_plate` names
  Metal5 and `cap_top_via_metal` names TopMetal1. The via ladder can pass
  through intermediate planes such as Metal4 even when they have no role.
- A pin on the deck's bare **`poly`** layer — a `mos_array`/`diff_pair` gate
  drawn *without* [`params.gate_contact`](gen.md) (issue #492). No via in the
  metals stack lands on poly, so the backbone would end as an uncontacted
  metal stub sitting *over* the gate: before #492 that was drawn anyway
  (`"routed": true`, no note), leaving an open net that only a later `klt
  drc`/`klt extract`/`klt lvs` run would surface, with nothing pointing back
  at the cause. The rejection's `reason` names both the port's actual layer
  and the two ways forward — re-run the block's generator with
  `params.gate_contact: true` so the gate reports a contacted `"metal"`-role
  pad, or name the gate with `pins[]` (below) instead of routing to it.
- A backbone on a layer *outside* the metals stack, such as `"poly"` or
  `"tap"`, whose pin *is* on `ExtractionDeck.metals` (issue #7957).
  No via joins a non-metal backbone to a metal pad, so before #7957 the leg
  was drawn as an uncontacted stripe *over* the pad and reported `"routed": true` with `unrouted_nets: []`, while `klt extract`
  recovered the two terminals as separate clusters. The rejection's `reason`
  identifies the effective backbone layer and the pin layer. Set the applicable
  `connectivity[].legs[].layer_role` or `connectivity[].layer_role` override
  to a metal role, or clear it to inherit a metal role. If the leg inherits
  `routing.layer_role`, change that default to a metal role. Alternatively,
  select a port on the backbone's own layer. A genuine same-layer landing
  (a `"poly"` route to a bare-poly gate) still routes directly. Regression:
  `tests/test_gen_compose_poly_route_access.py`.

  A backbone on a layer outside the metal stack, such as `poly`, can draw
  directly to a pin on that layer. If the pin declares a different layer,
  the router reports the leg as unrouted because it cannot draw a connecting
  via. Per-net metal roles can route nets with metal pins in the same request.

  A third check (#469) generalizes both checks above from *reported*
  `ports[]` geometry to the block's **actual drawn** shapes. The two checks
  above only fire for a same-row/same-column, same-direction pin pair —
  exactly the degenerate single-jog backbone their reasoning models — so
  they still miss a same-facing pair on *different* rows/columns, or a route
  wide enough to reach an adjacent row's pad while clearing every modelled
  reported-`width_um` square. For a **self-net only**, `compose()` now reads
  the block's own GDS stream once per block (`read_block_layer_geometry()`,
  lazily, cached — every other net is already covered by the whole-block
  bbox check and never needs it) for its merged shapes on `routing.
  layer_role`, translated into the composed frame. `route_two_pin()` then
  intersects the route's actual drawn metal (the same `kdb.Path` construction
  the composed GDS gets) against those shapes: overlapping any merged shape
  other than the two the endpoints land on (a positive-area overlap only —
  an edge touch is a `klt drc` spacing question, not a short) is a silent
  short, reported `unrouted_nets[]` rather than drawn. This is the *only*
  place this command reads a block's shapes rather than its
  `generator_report` — placement math is still never re-derived from a
  block's GDS stream (see below); this reads obstacle geometry only, for a
  self-net's own block. The two checks compose rather than replace each
  other: either can catch a short the other's information set cannot see.

### Multi-level via-drop (#1567)

Before issue #1567, `gen_compose`'s via-drop only ever resolved **one** via
hop: a route on `routing.layer_role: "metal3"` whose `connectivity[]` pin sat
on a `"metal"`-role pad (two via hops away in sky130's/gf180mcu's/
`sg13g2`'s/`sg13cmos5l`'s own `metals`/`vias` stack) was rejected outright —
correctly, rather than drawing a disconnected stub, but the only way to
actually reach that pin was to hand-build one extra composition stage per
intermediate metal level, each declaring two ports at the identical
coordinate on adjacent layers and routing a zero-length net between them
just to make `gen_compose` emit that level's via.

Since #1567, `_resolve_via_drop_layer` instead walks the resolved deck's
`metals`/`vias` stack one level at a time between `routing.layer_role` and
the pin's own reported layer, and draws the **full ladder** — one via square
per hop, plus a landing pad on every level in between (including each
intermediate level, not just the two ends) — all centered at the pin's own
position, exactly as the single-hop case already draws its one via and two
landing pads. A `"metal3"` route reaching a base-`"metal"` pin two hops down
now draws two vias (sky130: `"via1"` then `"via2"`) and three landing pads
(one each on `"metal3"`, `"metal2"`, and `"metal"`), instead of failing:

```json
{
  "pdk": { "variant": "sky130A" },
  "blocks": [{ "id": "cell", "cell": { "gds_path": "cell.gds", "cell_name": "CELL", "bbox_um": {"width": 4.0, "height": 4.0}, "ports": [
    { "name": "IN", "x_um": 0.5, "y_um": 2.0, "direction_deg": 180, "layer": {"layer": 67, "datatype": 20} },
    { "name": "OUT", "x_um": 3.5, "y_um": 2.0, "direction_deg": 0, "layer": {"layer": 69, "datatype": 20} }
  ] } }],
  "placement": { "strategy": "row", "order": ["cell"], "spacing_um": 1.0 },
  "connectivity": [
    {
      "net": "SIG",
      "pins": [
        { "block": "cell", "port": "IN" },
        { "block": "cell", "port": "OUT" }
      ]
    }
  ],
  "routing": { "layer_role": "metal3", "width_um": 0.17 },
  "options": { "cell_name": "ladder_demo", "output": "ladder_demo.gds" }
}
```

`IN` sits on li1 (`67/20`, the base `"metal"` role) and `OUT` sits on met2
(`69/20`, `"metal3"`) — before #1567 this request's `SIG` net came back in
`unrouted_nets[]` with the "more than one via hop"/"single-hop drop"
rejection; since #1567 it routes, with `IN`'s end of the backbone dropping
through the full li1→met1→met2 via ladder to reach it. The composed output
is DRC-clean against `klt drc --deck sky130`, and `klt extract --deck
sky130` recovers `SIG` as a single node spanning both pins — no
hand-built intermediate composition stage required.

## Cross-block bus routing (`routing.cross_block_layer_role`, #1168)

`routing.layer_role` resolves to exactly **one** `(layer, datatype)` pair for
the *whole* composition — selecting `"metal2"` (the "Via-drop routing"
section above) moves every `connectivity[]` net in the request to the second
metal, not just the one net that actually needed to escape a same-layer
short. A real circuit's bus/supply nets are exactly the ones most likely to
cross an intermediate block's own pin on the way to a farther pin (a
same-block self-net leg bussing two of a matched array's terminals together
across a third terminal sitting between them — the reproduction "Self-net
pad-crossing"/"drawn-metal" checks above reject), while most of that same
composition's other nets never need anything but the base `"metal"` role.
Before #1168, fixing the busy nets meant moving the *entire* composition to
`"metal2"`, or hand-supplying `waypoints_um` to route around the crossed pad
on the same layer (not always geometrically possible).

`routing.cross_block_layer_role` names a **second**, higher metal role —
resolved through the same per-PDK-family table `routing.layer_role` is
(`gen_compose._resolve_cross_block_route_layer`), and required to be
connectable to `routing.layer_role` by some via-drop ladder in the resolved
PDK family's own `ExtractionDeck.metals`/`.vias` stack (an application
error, exit 1, otherwise — since issue #1567 this is the same multi-hop
resolution "Multi-level via-drop" documents, not a single-hop-only
restriction). It changes nothing by itself: only a same-block self-net leg
whose backbone
would draw a silent short on `routing.layer_role` (checks 3/4 above) is
retried on `routing.cross_block_layer_role` instead of failing outright, for
that leg's **entire** length (not just the segment crossing the pad) —
`route_two_pin()`'s same-drawing-layer short checks run again, unmodified, on
the second layer, so a *different* obstacle that happens to also sit on the
cross layer is still caught, not silently ignored. Every endpoint whose own
reported pad sits on the primary `routing.layer_role` then needs exactly the
via-drop "Via-drop routing" above already knows how to draw — resolved by the
identical `_resolve_via_drop_layer()` call, just against the leg's own
effective drawing layer. Every other net in the same request — and any leg
that never crosses another same-layer pad in the first place — is completely
unaffected and keeps drawing on `routing.layer_role`, exactly as before this
issue.

A leg that falls back here draws at `routing.cross_block_width_um` (issue
#1620), not `routing.width_um` — the two width knobs are independent, so
naming `routing.cross_block_layer_role` never forces `routing.width_um` up
to satisfy the cross layer's own (possibly stricter) deck minimum, and it
never widens a net that stays on `routing.layer_role`. Omit
`routing.cross_block_width_um` to get the cross layer's own deck minimum
automatically.

```json
{
  "pdk": { "variant": "sky130A" },
  "blocks": [{ "id": "arr", "generator_report": "arr.json" }],
  "placement": { "strategy": "row", "order": ["arr"], "spacing_um": 1.0 },
  "connectivity": [
    {
      "net": "EBUS1",
      "pins": [
        { "block": "arr", "port": "Q0_E" },
        { "block": "arr", "port": "Q1_E" }
      ]
    },
    {
      "net": "EBUS2",
      "pins": [
        { "block": "arr", "port": "Q1_E" },
        { "block": "arr", "port": "Q2_E" }
      ]
    }
  ],
  "routing": {
    "layer_role": "metal",
    "width_um": 0.17,
    "cross_block_layer_role": "metal2"
  },
  "options": { "cell_name": "bjt_bus_cross_block", "output": "bjt_bus_cross_block.gds" }
}
```

Against the same 8-unit `bjt_array` reproduction "Via-drop routing" uses,
both `EBUS1`/`EBUS2` route here too — but `routing.layer_role` stays
`"metal"` for the request as a whole, so a third net wired between two
*different* blocks in the same composition (an ordinary block-to-block net
that never crosses another pad) still draws on li1, not met1. The composed
output is DRC-clean against `klt drc --deck sky130`, and `klt extract --deck
sky130` merges exactly the three targeted emitters into one node, same as
the whole-composition `"metal2"` case.

Two errors are raised before any routing is attempted, both at request-parse
time (exit 1, matching every other `routing.*` validation error):

- `routing.cross_block_layer_role` resolving to the **same** layer as
  `routing.layer_role` — a cross-block bus layer must be a distinct metal.
- `routing.cross_block_layer_role` and `routing.layer_role` not connectable
  by any via-drop ladder — the same "outside the metals stack entirely" and
  no-declared-via-for-some-hop cases "Via-drop routing"/"Multi-level
  via-drop" document for a pin's own layer, applied here to the two layer
  roles themselves.

### More than one same-block self-net per block (#1393)

`routing.cross_block_layer_role`'s retry above only ever fires from the two
checks it names ("Self-net pad-crossing" and "Self-net drawn-metal" above) —
a leg that falls back to the cross layer because it crosses another of the
block's own *pads* on `routing.layer_role`. That fallback has no visibility
into a route-vs-route collision (#1057/#1386 above) with a **different**
self-net on the **same** block that independently needed the cross layer
too. Until #1393, that made a block's *second* such self-net unroutable: two
independent gate-bussing nets on a `splits`-interleaved `diff_pair`, each
tying together its own device's two split legs, sit at the same pair of x
columns swapped between the two rows, so `manhattan_backbone()`'s fixed
one-jog shape draws the two diagonals of one rectangle — a real crossing.
Whichever net `connectivity[]` declared first claimed the lane and the other
was rejected outright (`"crosses already-routed net '<first net>'"`, or, since
#1386, the spacing-aware wording above); reordering the two entries just moved
the failure to the other net.

`route_two_pin()` now retries that leg the same *way* the bounded detour
search (#1167) already retries a leg blocked by a third, unrelated block —
propose a small, fixed set of alternate paths, re-run every routability check
against each drawn path, keep the first that passes — but with a lane shape
suited to this case. A same-block self-net's two pins sit *inside* the very
bbox that must be cleared, and a different self-net on the same block can own
the identical columns, so an over/under lane at either pin's own column
(#1167's shape) still runs through the other net's approach stub. Instead the
retry loops the leg fully **around the outside of the block's own bbox**: one
waypoint per bbox corner, each pushed clear of the block, shortest detour
first (deterministic, so the composed GDS stays byte-reproducible, #320).
Both gate nets in the example above now route, in either declaration order,
DRC-clean, extracting as two distinct nodes.

The retry is deliberately narrow — it is armed only for a leg that is all of:
a same-block self-net, on its own fixed-shape attempt (never a
caller-supplied `connectivity[].waypoints_um` path, and never a retry of a
retry — recursion is bounded at one level exactly as #1167's is), and one
that actually resolved onto `routing.cross_block_layer_role`. Every other
leg — an inter-block net, a same-block self-net that never needed the
fallback, a caller-routed path — reaches the route-vs-route collision check
exactly as it did before this retry's own narrow gate. (Since #1680 below,
the route-vs-route collision check itself also has its own, separately-gated
retry onto `routing.cross_block_layer_role` — see "A route-vs-route collision
now retries onto `routing.cross_block_layer_role`..." above — so a leg that
falls through to that check is not necessarily final either; the two retries
are independent and do not recurse into each other.) Nothing is waived to
make a lane fit: each candidate lane goes back through the *whole* of
`route_two_pin()` (ring checks, pad crossings, drawn-metal shorts, obstacle
overlap, via drops) plus the route-vs-route collision check again, and a leg
whose every lane still conflicts is still reported `routed: false`, with the
original collision wording plus a note that the detour was tried.

One consequence worth knowing: a retried lane is **not** pinned to
`routing.cross_block_layer_role`. Because it loops clear of the block, it no
longer crosses the pads that forced the fallback, so the same checks
naturally resolve it back onto the primary `routing.layer_role` — which is
the intended outcome, leaving the cross layer to the first self-net that
still needs it. Read `nets[].legs[]`'s drawn geometry (or the composed GDS)
rather than assuming which layer a given leg landed on.

`connectivity[].waypoints_um` (#634) remains available for a caller who wants
to pick the path themselves — the retry only fires for a leg that supplied
none. As with every other check in this document, the composed output must
still be re-verified with `klt drc`.

### Interleaved same-block pads: the cross-coupled pair (#7003)

The #1393 retry clears two same-block self-nets that merely *want the same
lane*. It cannot clear a crossing that is inherent to the pair. The canonical
shape is the wiring of a cross-coupled inverter pair across two mirrored
two-unit arrays (`mos_array` with `topology: array`, `rows: 1`, `cols: 2`,
`mirror: true`, `gate_contact: true`): net `A` ties unit 0's drain to unit 1's
gate, net `B` ties unit 1's drain to unit 0's gate. In the drain band `A`'s
pin is west of `B`'s and in the gate band it is east of it, so the two legs
cross however they are drawn on one plane — and looping `B` around the outside
of the block changes nothing, because what it collides with is `A` itself,
not the block. Every lane is exhausted and the leg is reported:

```
crosses already-routed net 'A' -- a bounded same-block cross-layer detour (4 alternate lanes looped clear of the block's own bbox) was tried first, and each one still conflicted; for a higher plane, name connectivity[].legs[].layer_role or legs[].waypoints_um (issue #7003)
```

That is the intended escape hatch, not a routing failure: the net graph is
non-planar, and which net changes plane is the caller's call — the router
never escalates past `routing.cross_block_layer_role` on its own, because an
explicit plane always wins over the automatic fallback ("Per-net routing
planes" below). Declare the legs:

```json
{
  "connectivity": [
    {
      "net": "A",
      "pins": [
        { "block": "n", "port": "U0_D" }, { "block": "n", "port": "U1_G" },
        { "block": "p", "port": "U0_D" }, { "block": "p", "port": "U1_G" }
      ],
      "legs": [{
        "from_pin": { "block": "n", "port": "U0_D" },
        "to_pin":   { "block": "n", "port": "U1_G" },
        "waypoints_um": [[0.91, 0.70], [2.08, 0.70]]
      }, {
        "from_pin": { "block": "p", "port": "U0_D" },
        "to_pin":   { "block": "p", "port": "U1_G" },
        "waypoints_um": [[7.84, 0.70], [9.01, 0.70]]
      }, {
        "from_pin": { "block": "n", "port": "U1_G" },
        "to_pin":   { "block": "p", "port": "U1_G" }
      }]
    },
    {
      "net": "B",
      "pins": [
        { "block": "n", "port": "U1_D" }, { "block": "n", "port": "U0_G" },
        { "block": "p", "port": "U1_D" }, { "block": "p", "port": "U0_G" }
      ],
      "legs": [{
        "from_pin": { "block": "n", "port": "U1_D" },
        "to_pin":   { "block": "n", "port": "U0_G" },
        "layer_role": "metal2"
      }, {
        "from_pin": { "block": "p", "port": "U1_D" },
        "to_pin":   { "block": "p", "port": "U0_G" },
        "layer_role": "metal2"
      }]
    }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17, "cross_block_layer_role": "metal2" }
}
```

With both blocks placed in one row
(`"placement": {"strategy": "row", "order": ["n", "p"], "spacing_um": 1.0}` —
the waypoints are that placement's composed-frame coordinates, `p` sitting
6.93 µm east of `n`), this composes with `unrouted_nets: []`, is `klt drc`-clean
on sky130A and extracts as the two distinct nodes. Each part is load-bearing:

- **`B`'s crossing legs name a plane above the one `A` draws on.** `metal2`
  is the plane directly above `metal` (li1 → met1 on sky130A). Use a higher
  plane that the via ladder can reach. An explicit plane is never retried, and
  each leg drops to its own pins through the ordinary via ladder, which lands
  only at the pins. `B`'s inter-block link needs no entry: rejected on li1
  against `A`'s gate link, it takes the usual #1680 cross-block retry onto
  `routing.cross_block_layer_role`. Said once for the whole net instead —
  `"layer_role": "metal2"` on `B`'s entry, no `legs[]` — it routes just as
  well.
- **`A` stays on `routing.layer_role`, steered through the gap.** Left to
  itself, `A`'s drain-to-gate leg takes the #1168 pad hop and runs on
  `routing.cross_block_layer_role` straight over `B`'s drain pin — exactly
  where `B`'s via ladder must land, on the way to *any* higher plane, so `B`
  is rejected whatever plane it names. Each `waypoints_um` pair is the two
  pins' own x, at a y midway between the S/D row's pads and the gate pads —
  the li1 gap the leg threads instead, never needing the hop. The gate-to-gate
  link is named so the automatic spanning tree does not pick the gate-to-drain
  pair (`n.U1_G` → `p.U0_D`), which does need it.
- **A leg that must change plane mid-route** takes the plane-bearing
  waypoints of "Changing plane mid-leg" (#2930).

Nothing here is specific to the cross-coupled pair: any two same-block nets
whose pads interleave in one band and not in the other share the same
one-plane crossing, and the same answer.

## Channel track assignment (#1467)

`#1393` above resolves same-block self-net contention; the route-vs-route
collision check itself (#1057/#1386) still had no retry at all for the
**inter-block** analog — two *different* nets, each between its own pair of
blocks, whose fixed-shape backbones land on the identical channel y because
both go through `manhattan_backbone()`'s both-vertical-facing (or
both-horizontal-facing) branch: same row, ports facing the same absolute
direction. Before this issue, the router placed every net's backbone at
whatever y the fixed shape computed, with no allocation of separate routing
resources between nets — the *first* net `connectivity[]` declared always
won the channel, and every other contending net was rejected outright
(`"crosses already-routed net '<first net>'"`); reordering `connectivity[]`
just moved which net won. This is the resource-allocation gap #1467 reported
against a real 8-block/13-net composition (1 of 13 nets routing).

**The retry.** When a leg is all of: an inter-block net (`pin_a["block"] !=
pin_b["block"]`), no caller-supplied `connectivity[].waypoints_um`, and both
ports facing the identical vertical (or identical horizontal) direction —
and the fixed-shape (untracked) attempt's route-vs-route check rejects it —
`route_two_pin()` retries the *same* pin pair on successive **channel
tracks**: the fixed shape's own single mid coordinate (`manhattan_backbone`'s
`mx`/`my`) shifted farther from the row, one route width's worth of pitch
per track (`2 * width_um`, comfortably inside almost every deck's own
same-layer spacing rule — the caller's `leg_conflict` check still enforces
the *actual* resolved rule, so an unusually wide spacing rule still fails
safe rather than being silently violated), away from the ports' own facing
direction. Each candidate track goes back through every one of
`route_two_pin()`'s own checks (obstacle overlap, via-drop resolution, the
lot — a track is just a different fixed shape, not an exemption from
anything) and is re-checked against the route-vs-route collision check; the
first track that clears both is accepted, up to a bound of 24 tracks. If
every track is exhausted and `routing.cross_block_layer_role` is configured
(and not already the layer this leg resolved on), the leg falls back to that
cross-layer retry (#1680) instead of failing outright — the same fallback a
non-eligible leg's route-vs-route collision already gets from
`route_bundle()`. Only when no `routing.cross_block_layer_role` is
configured (or it too is exhausted) is the leg reported unroutable (the
original collision wording, plus a note naming how many tracks were tried —
the same convention #1167's and #1393's own exhausted searches use). A
resolved leg reports which track it landed on
in its own `nets[].legs[].channel_track` field (`0` for the untracked
default, matching every other leg field's per-leg reporting — see the
[response schema](#response) below); an unrouted leg omits it, the same
convention `width_um` already uses.

**Scope and topology — a nested-span resource allocator, not a general
router.** This is deliberately the *online* equivalent of the classic
left-edge interval-packing channel-router algorithm: legs are already
processed in a fixed order (`connectivity[]` declaration order, or
nearest-first within a bundle), and each claims the lowest-numbered track
that is actually free by the time it is processed — decided lazily, on
rejection, rather than by a separate up-front sort. Because every port in
this shape is accessed from the **same** row edge (a single-sided channel,
no "far side" to route a stub through), a pure y-offset can only resolve
**nested** span pairs correctly: a wider (outer) net's horizontal run must
sit on a *farther* track than a narrower (inner) net whose own approach stub
sits, by construction, inside the outer net's span — the inner net's stub
only avoids crossing the outer net's run by staying *below* it, never above.
This means **declaration order matters** for a nested group: the router
never reorders an already-accepted net, so if a request declares the
*outermost* (widest) net of a nested group first, it claims the untracked
(closest) track and strands every narrower net nested inside it — no number
of tracks can clear that leg, since its own approach stub is inside the
outer net's span at every height. Declare nested groups **narrowest
(innermost) first, widest (outermost) last** so each successively wider net
is naturally pushed to a farther track by this retry.

**Two nets whose spans genuinely *cross* — partially overlapping, with
neither containing the other — are not resolvable by this mechanism at
all**, at any track count: whichever one lands on the farther track still
has an endpoint inside the nearer net's span, so its approach stub crosses
the nearer net's run regardless of offset. This is a real capability
ceiling, not an implementation gap this retry is expected to eventually
close — see "Known limitations" above and
`docs/design/gen-compose-track-assignment.md` for the design decision that
scoped this issue to nested-span resource allocation on the existing layer,
deferring per-net layer assignment (option 2) and covering the crossing-span
case in the interim via the "Known limitations" documentation itself (option
3). A caller who hits the crossing case needs a caller-supplied
`waypoints_um` detour or a second routing plane
(`routing.cross_block_layer_role`, above) for one of the two nets.

**Two independent channels never interact.** Because the retry only ever
compares a candidate track's footprint against `accepted_route_regions` (the
same route-vs-route collision state every other check in this module reads),
two channel-congested groups at disjoint y ranges — e.g. two separate rows
in one composition, one north-facing and one south-facing — resolve their
own contention completely independently; a track index assigned in one
channel has no bearing on the other.

## Two-plane crossing capacity and the per-leg `blocking_net` (#6961)

A request with `routing.layer_role` plus one `routing.cross_block_layer_role`
has **two** routing planes — the primary and one eligible fallback — and it
is tempting to read that as a capacity guarantee ("a two-plane composition
routes N crossing nets"). There is no such number. The primary plane and one
eligible fallback provide **no fixed crossing-net capacity**: which legs fit
depends on the actual geometry (block footprints, channel widths, stub
directions), on layer access (which planes each block's ports can be reached
on, and whether a via-drop ladder exists between the two roles), on the
resolved deck's own spacing rules (#1386 rejects a leg that merely comes
*close* to an accepted route), and — above all — on the order in which nets
claim tracks and lanes, because the router is an *online*, first-fit
allocator: the first net declared claims its channel (#1467) or lane, and
every later contending net is rejected against geometry that is already
accepted. Reordering `connectivity[]` moves which net wins; it does not
create capacity where the geometry has none (two nets whose channel spans
genuinely cross are not resolvable by tracks at all — see "Channel track
assignment" above). Global layer assignment — spreading many mutually
crossing nets across planes up front, before any of them routes — is a
separate, unimplemented capability tracked in
[#1962](https://github.com/2AMLogic/klayout-tools/issues/1962).

What a two-plane composition *does* give you is a per-leg report of exactly
which accepted net held the resource a rejected leg wanted. Since #6961,
every rejected leg whose rejection names an already-routed net carries that
net's own label as a structured `blocking_net` field — the exact
`connectivity[].net` string, carried alongside the reason from the conflict
check itself, never parsed back out of the `reason` wording. To find the
blocker for a net in `unrouted_nets[]`, look the label up in `nets[]` and
read each rejected leg's `blocking_net` — concretely, against a report where
`unrouted_nets` is `["NET_V2"]`:

```jq
jq '.nets[]
     | select(.net == "NET_V2")
     | .legs[]
     | select(.routed == false)
     | {reason, blocking_net}' report.json
```

```json
{
  "reason": "crosses already-routed net 'NET_H'",
  "blocking_net": "NET_H"
}
```

A rejected leg of a `status: "partial"` net reports the same field, per leg
independently — two rejected legs of one net can name two different
blockers. The field is omitted when there is nothing to name: every
successful leg (including one that succeeded only after the #1680
cross-layer retry discarded its earlier collision) and every rejection
caused by block geometry alone (an obstacle, ring, channel-width or via-drop
rejection names no net).

**Which two entries to try reordering.** `blocking_net` names the accepted
net; the two `connectivity[]` entries to try swapping are that net's own
entry and the rejected net's entry — moving the rejected net's entry
*ahead* of its blocker's lets it claim the contested track or lane first,
flipping which net must find another path instead. That is worth one try
when the two nets' shapes are symmetric (either order routes one of them
cleanly); when both orders leave a net stranded, the blocked net needs a
different resource, not a different order: its own plane
(`connectivity[].layer_role`, #1655), a caller-supplied `waypoints_um`
detour, or a wider channel/placement change.

## Per-net routing planes (`connectivity[].layer_role`, #1655)

Everything above allocates **one** routing plane per request: `routing.
layer_role` resolves a single `(layer, datatype)` pair, and
`routing.cross_block_layer_role` adds a second one the *router* reaches for on
its own (a same-block self-net leg that would otherwise short, #1168; a
route-vs-route rejection, #1680). Neither lets the caller say "route `CLK` on
met1 and `VBIAS` on li1."

That is a structural limit, not an ergonomic one. A set of nets is drawable on
one plane only if its connectivity graph can be embedded with no crossings; a
graph containing a **K3,3 subdivision** — the canonical smallest non-planar
shape, and a common one once more than four or five devices share overlapping
net pairs — has no such embedding, in any floorplan, at any track assignment.
Such a composition could not be drawn by one `gen-compose` call at all: some
pair of nets necessarily crosses, and the route-vs-route check (#1057)
correctly rejects the second one (`crosses already-routed net '<first>'`)
rather than drawing a short.

`connectivity[].layer_role` names the plane a single net routes on:

```json
{
  "connectivity": [
    { "net": "N_A1B1", "pins": [ /* ... */ ] },
    {
      "net": "N_A3B1",
      "layer_role": "metal2",
      "pins": [ /* ... */ ]
    }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 }
}
```

Rules, all of which fall out of reusing the existing machinery rather than
adding a second one:

- **Roles resolve exactly like `routing.layer_role`.** Same per-PDK-family
  role→layer table, same errors for an unknown role or a role with no layer
  in the family's curated deck (exit 1), re-labelled to name
  `connectivity[<i>].layer_role` rather than the request-level field.
- **Width is inherited, then floored.** Omit `connectivity[].width_um` and the
  net draws at `routing.width_um`; either way the width is validated against
  the *named* plane's own minimum-width rule from the same deck `klt drc`
  judges the composed layout with. An inherited width that does not clear a
  stricter plane's floor is an application error naming
  `connectivity[<i>].width_um` as the fix — naming a second plane never
  silently widens every other net's routing (the same guarantee
  `routing.cross_block_width_um` gives, issue #1620).
- **An explicit plane wins over the automatic fallback.** A net that names its
  own `layer_role` is never retried onto `routing.cross_block_layer_role`; a
  net that names none keeps that fallback (and the #1393/#1680 retries)
  exactly as before. A net that genuinely needs two planes says so per leg — and
  a leg that changes plane *mid-route* says so per waypoint (below).
- **Per-leg overrides** (`connectivity[].legs[].layer_role`/`.width_um`) do
  the same for one named leg of any net, overriding the net's own choice.
  `layer_role` is the part that takes control of a plane: a leg that names one
  is never retried onto the cross-block plane, and — if it is rejected on the
  plane it named — the automatic spanning-tree search does **not** pick that
  same pin pair back up and redraw it on the net's own plane. The leg stays in
  the response's `legs[]` with `routed: false` and its own `reason`; the net
  may still reach those two pins *indirectly*, through other pins, but never
  by redrawing the named leg somewhere the caller did not ask for. A leg that
  names only `width_um` is not a plane override: it draws wider on the net's
  own plane and keeps every fallback an ordinary leg has.
- **The legs stitch through the via-drop that already exists.** Every leg
  drops from its own drawing layer to *each endpoint pin's own reported
  layer*, at that pin, through the via ladder #454/#1567 already resolve — so
  two legs of one net that ran on different planes meet on the shared pin's
  own pad. No new geometry is introduced for cross-plane stitching, and a
  plane with no via ladder down to a pin's own layer is still an explicit
  rejection, never a disconnected stub (#492).
- **Purely additive.** Omitting both fields reproduces today's behaviour
  byte-for-byte (the test suite asserts the composed GDS bytes are identical),
  so there is no `schema_version` bump.

### Changing plane mid-leg (plane-bearing waypoints, #2930)

A leg's `waypoints_um` entry may carry a third element, a layer role:
`[x_um, y_um, "layer_role"]`. The route **changes plane at that point** and
continues on the named plane — so a two-layer H/V channel route is expressible
from JSON alone, with no caller-built junction GDS:

```json
{
  "net": "DBUS",
  "pins": [ /* ... */ ],
  "legs": [{
    "from_pin": { "block": "u1", "port": "U0_D" },
    "to_pin":   { "block": "u2", "port": "U0_D" },
    "layer_role": "metal2",
    "waypoints_um": [[5.6, 2.5], [7.0, 2.5, "metal3"], [9.8, 2.5], [9.8, 0.21]]
  }]
}
```

The leg starts on its own plane (`layer_role`, else the net's), runs to
`(7.0, 2.5)` on met1, takes a via ladder there, and finishes on met2. A 2-pin
net's own `waypoints_um` accepts the same triple (the net then starts on its
own plane). A role equal to the plane already being drawn on is just a plain
waypoint; the two-number form is unchanged.

- **Per segment, per plane.** The leg is routed as one same-plane segment per
  plane. Every routability check — obstacles, guard rings, own-block shorts —
  and the route-vs-route check run for each segment on the plane it is drawn
  on: two same-plane segments of different nets that cross are still
  rejected, segments on different planes are not compared as a short.
- **The via ladder is the existing one.** The plane change is drawn by the
  same #454/#1567 ladder (via square plus enclosure-sized landing pads on both
  planes) a block pin gets, so it is DRC-legal by the same sizing. A plane
  with no via ladder to the adjacent plane rejects that leg
  (`reason: "plane change at waypoints_um[k] (x, y): …"`), never a
  disconnected stub.
- **Pinned like a layer-pinned leg.** No cross-block retry, and no automatic
  re-pickup of the pin pair if a segment is rejected.
- **Width** is the leg's `width_um` (else the net's), floored against *each*
  plane's own deck minimum; an inherited width that is too narrow for the new
  plane is an application error naming `legs[i].width_um`.
- **Errors** (application errors, exit 1, the usual `error.message`): a
  non-string or empty role (`...waypoints_um[k][2] must be a non-empty layer
  role string`), a waypoint of more than three elements, an unknown role or a
  role with no layer in the family's deck (named `legs[i].waypoints_um[k]`).
- **Purely additive**; no `schema_version` bump. The response is unchanged —
  one `legs[]` entry per named leg.

The design record, including the rejected alternatives (a net-level H/V mode
and a hand-placed junction block), is
[`docs/design/gen-compose-plane-bearing-waypoints.md`](../design/gen-compose-plane-bearing-waypoints.md).

### What this does *not* do

By default, `gen-compose` does not compute the planar split for you. There is
no `--check-planar` and no "route what you can on plane A, spill the rest to
plane B" mode: the caller names the planes, and the router draws and checks
them (every one of `route_two_pin()`'s checks runs per leg against the plane
that leg actually draws on, and the route-vs-route check already skips
genuinely different planes, #1386). The opt-in
[layer suggestion mode](#layer-suggestion-mode-routingsuggest_layers-1962)
below (#1962) searches for *a* split for you, but it is exactly that — an
opt-in, bounded search over the per-net planes, not a default behaviour.
Allocating *tracks* within one plane is a
separate, orthogonal gap (#1467) — the two compose, and neither substitutes
for the other: tracks cannot make a non-planar graph drawable on one plane,
and planes do not stop two same-plane nets from wanting the same channel.

The mechanism can only name planes a family's role table actually exposes; a
family with a single routing metal cannot express a non-planar graph at all
(the constraint IHP's `sg13g2`/`sg13cmos5l` tables had when #1474 was filed —
since fixed there; all four supported families now expose
`metal`/`metal2`/`metal3` plus their connecting vias).

The full rationale, including why the alternative (an N-pass `routing[]`
request array with an internal merge) was rejected, is recorded in
[`docs/design/gen-compose-per-net-layer.md`](../design/gen-compose-per-net-layer.md).

## Well-tap repair for a bare well pin (`connectivity[].well_taps`, #8879)

A metal backbone cannot reach a port drawn on the well layer: no via lands
on a well. Ordinary compose therefore reports such a net unroutable (exit
`3`) instead of drawing metal over a pin nothing connects to, and the leg's
`reason` ends with how to request the repair. `connectivity[].well_taps` is
that request: the endpoints of the net to tie to their own well with the
family's own stack, drawn at the pin's position.

| Family | Tie drawn at the pin | Read from |
| --- | --- | --- |
| sky130A | `tap` (65/44) under `nsdm` (93/44), `licon1` (66/44), `li1` (67/20) | `tap`, `contact`, `metals[0]`; the implant a `klt gen` well-tie ring gets, at the ring's margin |
| gf180mcu | `Comp` (22/0) under `Nplus` (32/0), `Contact` (33/0), `Metal1` (34/0) | `active`, `tap_nplus`, `contact`, `metals[0]` |
| sg13g2 | `Activ` (1/0) under `nSD` (7/0), `Cont` (6/0), `Metal1` (8/0) | `active`, `tap_nplus`, `contact`, `metals[0]` |

The tie is the contact ladder the router already draws for a port on
`tap`/`active`, so the ordinary checks still apply and a backbone above the
first conductor climbs the ordinary via ladder from it. Sizes come from the
curated decks: the contact cut, its landing pad on the diffusion, the
implant's reach past the diffusion (gf180mcu `nplus.enclosing.comp.1`; where
the deck transcribes no implant rule, as for sg13g2's nSD, the margin the
`klt gen` generators keep around a tie) and the well's enclosure of the tap
(`nwell.enclosing.comp.1` on gf180mcu, `nwell.enclosing.nactiv.1` on
sg13g2, and `tap.enclosed.nwell.1` -- sky130's `difftap.10` -- on sky130A).
No per-PDK table lives outside the decks.

sky130A's compound implant rules other than `difftap.10` (`difftap.8`/`9`/
`11` and the `n/psdm.*` rules, which scope an implant to its diffusion and
keep the two dopings apart) are still in the curated sky130 deck's
`unmodeled_rules`, so the tie's own `nsdm` is drawn to the margin `klt gen`
keeps around a ring tie (0.125 µm, `n/psdm.5b`) rather than read off a deck
rule, and the site check keeps it off the block's own `psdm` and `nsdm`
(#9037); a signoff deck may still flag what those rules cover.

```json
{
  "connectivity": [
    {
      "net": "N",
      "pins": [{ "block": "WEST", "port": "B" }, { "block": "EAST", "port": "P" }],
      "well_taps": [{ "block": "WEST", "port": "B" }]
    }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 }
}
```

Without `well_taps`, the same request exits `3` with the net open and
reports what to add:

```json
"well_taps": {
  "suggested": { "N": [{ "block": "WEST", "port": "B" }] },
  "applied": {},
  "failed": [],
  "stack": {
    "well": { "layer": 64, "datatype": 20 },
    "tap": { "layer": 65, "datatype": 44 },
    "implant": { "layer": 93, "datatype": 44 },
    "contact": { "layer": 66, "datatype": 44 },
    "conductor": { "layer": 67, "datatype": 20 }
  }
}
```

Copy `suggested` into the matching `connectivity[]` entry and run the command
again. The tie is drawn, the net routes, and `applied` records it.

A site is resolved before routing, and the tie is drawn only when the tap,
with the deck's well enclosure, lies inside the well under the pin; when it
stays clear of the block's own diffusion and gates by the deck's same-layer
spacing; and when its implant (every family above) covers no other diffusion
and none of the opposite implant. Otherwise the net stays open, `failed[]`
names the endpoint and the constraint, and the leg's `reason` repeats it.
No other position is tried: move the port, or tie the well in the block's
own generator.

`gen-compose` does not run LVS or DRC itself: check the repaired output with
`klt lvs` and `klt drc`. Read `body_verification.status` (or the extracted
device's body net), not `status` alone -- the compare still reports `match`
for a body nobody tied. `klt layout-plan execute` offers the tie as a
candidate of its route fallback and accepts it only when LVS matches with
verified bodies and the curated DRC deck is clean -- or `clean_partial` with
nothing skipped but the deck's own unmodeled rule families, as a thick-oxide
or MiM device's layout always is (issue #10032, see
[drc.md](drc.md) → "Geometry-scoped unmodeled rule families"); its response
then carries the same `well_taps` block.

## Layer suggestion mode (`routing.suggest_layers`, #1962)

Set `routing.suggest_layers` to `true` to have the router try alternative metal layers
for nets with no explicit `layer_role`. Each trial uses the ordinary compose
checks, including via landings, spacing and width floors. The search keeps
the placement, net order, pins, widths, waypoints and caller-pinned roles.
It starts with the original request, then tries assignments in increasing
total layer rank. At the same total rank it favors the original layers of
earlier nets.

For example, the sky130A three-net crossing routes two nets in its original
order. On the fifth trial the router finds `{"NET_V2": "metal3"}`, which
connects all three. To request suggestions and replay a successful assignment
for a routed composition, run these commands beside the original request
so relative block-report paths resolve in the same directory.

```sh
jq '.routing.suggest_layers = true | .options.output = "suggested.gds"' \
  compose.json > suggest.json
klt gen-compose suggest.json --format json > suggested-report.json

jq --slurpfile report suggested-report.json '
  $report[0].layer_suggestions as $s
  | if $s.status != "resolved" then error($s.status) else . end
  | .connectivity |= map(if $s.assignments[.net]
                          then .layer_role = $s.assignments[.net] else . end)
  | del(.routing.suggest_layers, .routing.suggest_layers_budget)
  | .options.output = "replay.gds"
' suggest.json > replay.json
klt gen-compose replay.json --format json > replay-report.json
```

Read `layer_suggestions.status` to interpret the saved layout.

| Status | Saved layout and next action |
| --- | --- |
| `resolved` | Every net routed. Copy the returned `assignments` into the matching nets to replay. An empty mapping means the original request already worked. |
| `budget_exhausted` | The original layout is saved and some assignments remain untested. Increase `routing.suggest_layers_budget` or pin known roles to reduce the search space. When a trial left fewer nets open than the original request, `layer_suggestions.closest_trial` (#9071) holds its partial mapping, ready to pin. |
| `conflict` | Every assignment in this search was tried and each left at least one net open or violated a deck rule. Inspect the routing constraints, widths and waypoints. `layer_suggestions.closest_trial` (#9071), when present, is the trial that left the fewest nets open: the best this search found, which no layer assignment completes. |

On either incomplete result the CLI exits with code 3. Top-level
`unrouted_nets` and the per-leg diagnostics describe the saved layout.
`layer_suggestions.unresolved_nets` lists the nets left open by the closest
trial. Different trials may connect different subsets of the nets.

When a trial left fewer nets open than the original request,
`layer_suggestions.closest_trial` (#9071) publishes that trial, so a caller
can pin it and search the smaller space again. It is absent when no trial
left fewer nets open than the original request.

| Field | Meaning |
| --- | --- |
| `assignments` | `{net: layer_role}` for the nets the trial moved. **Partial**: copy it into `connectivity[].layer_role` exactly as a `resolved` mapping, but the replay reproduces `unresolved_nets` below, not a routed composition. Empty when the trial moved no net and a well tap alone closed one. |
| `unresolved_nets` | The nets the trial left open: the same list as `layer_suggestions.unresolved_nets`. |
| `nets_closed`, `nets_opened` | How the trial's open nets differ from the original request's top-level `unrouted_nets`, in declaration order. Fewer open nets is not a subset: a moved net can block a net the original request routed, so `nets_opened` can be non-empty. |
| `well_taps` | Only when the trials ran with a bare-well repair (#8879): `{net: [{block, port}]}` to copy into `connectivity[].well_taps` on replay, as a `resolved` search records. |

Top-level `layer_suggestions.assignments` stays empty on both statuses, so a
caller keyed on `status == "resolved"` is unaffected. Two runs of the same
request publish the same `closest_trial`.

A bare well pin left open is repaired in every trial (#8879): the request
with `well_taps` copied from the baseline's `well_taps.suggested` is the
first candidate, before any layer moves, and a `resolved` search's
`layer_suggestions.well_taps` (`{net: [{block, port}]}`) records what to copy
into `connectivity[].well_taps` when replaying; a `conflict` or an exhausted
budget completed nothing and carries none on the block itself -- a
`closest_trial` records instead the ties its own request ran with. It is a
candidate like any other: a site without room for the tie is a `conflict`.

The positive integer `routing.suggest_layers_budget` defaults to 32 and
includes the baseline. A trial counts even when its layer violates a width
or landing-pad floor or its route collides with a requested pin stub. Trials
use temporary layouts. If the original request hits one of these errors, the
search can still publish a complete assignment. If it finds none, the CLI
exits with code 1, reports the original error and preserves any existing output.
Net names must be unique in suggestion mode so the assignment can be replayed.
The `roles` list contains one role for each alternative metal plane the
variant exposes to ordinary compose. The search prefers conventional metal
names. On SG13G2, for example, it uses `cap_bottom_plate` for Metal5.
Starting on a metal plane, it tries higher planes in ascending order, then
lower planes in descending order. Starting outside the metal stack (for
example, on sky130A `poly`), it tries metal planes from bottom to top.
These alternatives and the option to inherit the original layer determine
`candidate_space`, the number of combinations (plus one when the repaired
request above is tried), and `candidates_evaluated` counts the trials used. If the original layout has an
open net and all nets are already pinned, the command reports an input error.

## Verified compaction (`options.compact`, #11307)

Set `options.compact` to `true` to have the command try a smaller placement
and accept it only after rerouting and verifying it (issue #11307). The
request must also carry its reference netlist as a top-level `netlist` object
(the `klt lvs` reference shape), since the baseline and every candidate are
accepted only by an LVS `match` against it. Opting in without `netlist` is an
application error (exit `1`) before anything is composed. The optimizer is the
`compaction` extra (`uv tool install 'klayout-tools[compaction]'`); without it
the opt-in is an application error too.

```sh
jq '.options.compact = true
    | .options.output = "compacted.gds"
    | .netlist = {"path": "glitch_filter.spice", "top": "glitch_filter",
                  "form": "subckt-call", "deck": "sky130"}' \
  compose.json > compact.json
klt gen-compose compact.json --format json > compact-report.json
jq '.compaction | {status, area_before_um2, area_after_um2, area_reduction_fraction}' \
  compact-report.json
```

The search runs in this order:

1. **The baseline** -- this request exactly as written, through this command's
   ordinary path (`routing.suggest_layers` included) -- is composed at a
   staged output and verified: every net routed, LVS `match` with the device
   bodies verified, and no violation under the curated deck of the resolved
   PDK family (`klt drc`; a `clean_partial` whose only skipped records are the
   deck's unmodeled rule families passes). A baseline that does not verify --
   an unrouted net, a declare-only request, a DRC finding, an LVS mismatch --
   is an application error (exit `1`) and `options.output` is left untouched:
   compaction accepts a candidate only by comparison with a layout known to
   be good.
2. **Candidates** come from the constrained placement solver (#11306) over the
   baseline's own footprints and origins. Every pair of blocks keeps at least
   its generators' declared clearance (`drc_hints.foreign_clearance_um`, else
   `min_spacing_um`; a `blocks[].cell` claims none), a `blocks[].abuts` pair is
   held at its baseline offset, a block already nested inside another (a ring
   around a device) keeps its offset inside it, and neighbours reserve a
   channel for the nets joining them directly: one route width to jog through
   and one channel-track pitch per further net. `placement.strategy: "row"`
   and `"explicit"` origins may therefore shrink to those floors; block
   orientation, `connectivity[]`, `routing` and every pin stay as declared.
   Under `"array"` nothing is tried: the one block's pitch is the request's
   own, so the response reports `no_candidate` / `already_tight`.
3. **Each candidate is recomposed and rerouted at its origins** through the
   same path as the baseline and verified the same way. Only a strictly
   smaller verified candidate -- by the routed top-cell bounding box area
   -- is retained. When a candidate fails, the channel reductions back off:
   every channel pair's floor moves from its minimum toward the baseline gap
   by a grid-aligned fraction chosen by a binary search of at most four solver
   runs, and the best verified result is kept throughout.
4. **Publication.** Every trial writes under a temporary directory.
   `options.output` is written once -- the smallest verified candidate, or the
   verified baseline when none was smaller -- and `gds_path` names it. The
   exit code is `0` in both cases, and the published layout is one the
   ordinary command produces for the same placement.

Read `compaction.status` and `compaction.reason`:

| Status | Saved layout and next action |
| --- | --- |
| `compacted` | A strictly smaller verified placement. `area_after_um2` is its routed top-cell bounding box area; `critical_path_x` / `critical_path_y` say which chain of child placements holds each axis open, for a further pass by hand. |
| `no_candidate`, `already_tight` | The verified baseline, unchanged: no placement smaller than it satisfies the constraints. `area_reduction_fraction` is `0.0`. |
| `no_candidate`, `rejected` | The verified baseline, unchanged: every candidate failed verification or was not smaller. `rejections[]` names each candidate's back-off fraction and why it failed. Widen the channels by hand or accept the baseline. |
| `no_candidate`, `infeasible` / `rigid` | The verified baseline, unchanged: the baseline itself breaks a solver constraint (two blocks closer than their declared clearance with no `abuts` between them, an origin off the manufacturing grid, ...) or every block is pinned; `detail` says which. |

This is not `placement.strategy: "compact"` (#8880): that strategy *places*
blocks into columns by a first fit, unverified, before any routing; this
*shrinks an already placed request* and publishes only what reroutes and
verifies. The two compose: a `"compact"` request may set `options.compact` to
tighten its columns under verification.

## CLI shape (a Builder decision, per the spike's own flag)

The spike's contract section names `klt gen compose` as a working name only
("not a commitment to that exact CLI shape"), and explicitly leaves the
nested-subcommand-vs-new-verb call to whoever implements it.
[`klt gen`](gen.md)'s own `gen_parser` (`src/klayout_tools/cli/parser.py`)
takes a flat positional `<generator>` argument, not subparsers — restructuring
it into nested subparsers (`klt gen <subcommand>`) so `compose` could sit
alongside `<generator>` names would require argparse to disambiguate a
literal subcommand token (`compose`) from an arbitrary caller-chosen
generator name in the same positional slot, which argparse's own subparser
mechanism doesn't support without a larger, backward-incompatible rewrite of
`klt gen`'s existing CLI surface (see `test_gen.py`'s `klt gen <generator>`
callers).

This phase therefore implements `klt gen-compose` as a **distinct top-level
verb** (`gen_compose_cmd.py`, registered next to `gen_cmd.py` in `parser.py`),
not a `gen` sub-subcommand — the same request-document CLI shape
`klt sim`/`klt lvs` already use, and reversible: nothing prevents a later
phase from also exposing `klt gen compose` as an alias if a real need
surfaces.

## Engine

Runs fully headless via KLayout's native `pya` (`klayout.db`) — no GUI, no
Qt. Each block's own GDS/OASIS stream (`generator_report.gds_path`) is read
into a scratch `kdb.Layout`, its reported top cell
(`generator_report.cell_name`) is duplicated (`kdb.Cell.copy_tree`) into a
fresh sub-cell of the composed layout, and that sub-cell is instantiated
into the composed top cell at the block's computed `offset_um` — geometry is
copied exactly once (never re-derived from the GDS a second time), and each
block stays its own cell in the output hierarchy (not flattened into the
composed top cell).

Routed metal is built **natively** against `pya.Path` (the spike's
build-not-wrap decision, section 3) — not via a runtime dependency on any
external router. For each 2-pin net, the two ports' positions are resolved
into the composed coordinate frame (each port's own reported `x_um`/`y_um`
translated by its block's `offset_um`), a Manhattan backbone is generated
(leave each port along its outward `direction_deg`, then join the stubs with
right-angle-only segments — a single jog for same-axis ports, a single corner
for mixed-axis ports), and the resulting waypoint list is drawn as one
`pya.Path` on the resolved routing layer, on the composed **top** cell (not
inside any block's sub-cell). A `pya.Path` renders each corner as a square
miter that fully fills the bend, so no separate bend-insertion pass is needed.

**A block's `bbox_um`/`ports[]` are consumed exactly as its own
`generator_report` reported them** — this command never re-derives a
block's *placement math* from its GDS stream (the spike's "one new guarantee
specific to composition," section 2). Blocks referenced by
`blocks[].generator_report`/`blocks[].cell` need not all share the same
`dbu` (design-rule grid resolution) — see "Reconciling mismatched `dbu`s"
below — but every dbu disagreement must be an exact integer ratio, or
composing raises `GenComposeError` (exit 1).

Every block resolved against the **same PDK** agrees by construction:
[`klt gen`](gen.md) writes at that PDK's required **stream** dbu (`0.001`
for gf180mcu — its native runset rejects any other dbu — and, for families
with no declared requirement, whatever its tech LEF `DATABASE MICRONS`
declares, e.g. `0.001` for sky130 — see
[`docs/cli/gen.md`](gen.md)'s "Output database unit (dbu)"), and
[`klt place-and-route`](place-and-route.md) derives its dbu from the same
PDK's tech LEF. A block still sitting at a finer, evenly-related grid than
the composed target (e.g. a `place_and_route` macro at gf180mcu's
LEF-derived `0.0005`) composes too — see "Reconciling mismatched `dbu`s"
below; issue #1496 is what first let such a mix compose at all, and #5721
changed *where* a gf180mcu composition lands (the family's required 0.001,
not the finest block's 0.0005).

### Reconciling mismatched `dbu`s (issue #1514)

`klt draw` has no PDK awareness by design (issue #230) and always writes
`0.001`, regardless of `--pdk`; a GDS produced by a `klt gen` build predating
#1512 does too. Composing either of those against any other block is not a
composition mistake — it is the exact same design, just described at two
different, evenly-related grid resolutions.

The composed cell's own dbu is the **PDK's required stream dbu** when its
family declares one (issue #5721: gf180mcu — `0.001`, its native runset's
exact-equality `DBU` rule; asap7 — `0.00025`, its packaged FinFET extraction
deck's own grid, issue #12081), else the **finest** (smallest-valued) `dbu` among
all blocks (issue #1514), echoed as the response's `dbu_um`. Every block at a
*different*, evenly-related dbu is rescaled onto that target — including any
internal cell hierarchy and array pitch, the same rescale mechanics
[`klt place-and-route`](place-and-route.md)'s DEF/LEF-GDS merge already uses
for the analogous problem — and each rescaled block adds one entry to the
response's `warnings[]` naming the block, its own original `dbu`, the
`dbu` it was rescaled onto, and the integer ratio:

- **Coarser onto finer** (the #1514 direction): multiplying integer
  coordinates by an exact integer factor is always exact (`0.001` onto
  `0.0005` is `2x`, `0.001` onto `0.0002` would be `5x`), provided the result
  fits the signed 32-bit coordinate range (`-2147483648` to `2147483647`) and
  no single shape, or path centerline, becomes wider or taller than
  `2147483647` dbu (KLayout reads such a polygon back as empty, even when
  every vertex fits). Each cell of the block's tree is checked in its own
  coordinates, including path centerline points that lie outside the drawn
  outline; a value or span that would not fit raises `GenComposeError` naming
  the block and the offending coordinate or size, and **no output stream is
  written**.
- **Finer onto coarser** (the #5721 direction, opened for exactly the
  required-stream-dbu case): dividing coordinates is exact only when every
  coordinate is already a multiple of the ratio, so the block is **measured
  first** — every polygon vertex (via the same `grid_check` primitive the
  DRC engine's `ongrid` checks use), every stored path parameter, every text
  position and explicit size, and every instance
  displacement/array step vector across the block's whole cell tree. A block
  that passes is rescaled exactly; one that fails raises `GenComposeError`
  naming the block, the offending layer (or text/instance vector) and one
  offending coordinate, and **no output stream is written** — geometry is
  never silently rounded.

For a stream that already exists rather than a block being composed,
[`klt rescale`](rescale.md) applies the same measurement to every cell of
the stream and rewrites its unit. Both commands check a path's stored
parameters and its outline when moving to a coarser unit.

A `dbu` mismatch that is **not** an exact integer ratio still raises
`GenComposeError` — that is a genuine composition mistake (e.g. two blocks
built against different, unrelated PDK families), not a reconcilable grid
difference, so it stays a hard error rather than being silently
(and lossily) rescaled.

The one exception (#453/#469): for a **self-net**, `route_two_pin()`'s
drawn-metal short check (above) reads the two ports' own block's GDS stream a
second time — not to re-derive placement, but to read its *drawn* shapes on
the route layer as routing obstacles, since a port's reported `width_um` can
under-state the real pad it draws. That read happens lazily and is cached
once per block, only when `connectivity[]` contains a self-net.

**A north/south-facing port's stub is widened past a wider pad (#496,
fixed).** The Manhattan backbone's stub — the segment leaving a port along
its own `direction_deg` before the perpendicular jog — used to be drawn no
wider than `routing.width_um`, even when the port's own reported `width_um`
(its drawn pad's extent) was larger. For a port that faces north or south,
that left a slit between the pad's far edge and the jog's underside, outside
the stub's own narrow footprint but inside the pad's — narrower than the
target deck's same-layer spacing rule whenever `routing.width_um` is
narrower than the pad (a `mos_array`/`diff_pair` gate contact's landing
pad, a `guard_ring`/`bjt_array` ring tap, an S/D pad reached from above —
nothing about the shape is specific to any one generator). `route_two_pin()`
now widens just that stub segment — from the port out to wherever the
un-widened stub already ended — to `max(routing.width_um, that port's own
reported width_um)`, mirroring the via-drop landing pad's own precedent
(sized independent of the route's own trace width, for the same enclosure
reason). Purely geometric, not port-name special-cased: it fires for any
port whose own reported `width_um` exceeds `routing.width_um`. Scoped to
north/south-facing ports only — an east/west-facing port's horizontal stub
is unaffected — and to an endpoint whose own reported layer *is*
`routing.layer_role`: a port that instead needs a via-drop (its real pad
lives on a different layer) is unaffected too, since the widened metal is
drawn on `routing.layer_role`, which is not that pad's own layer there.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON
schema below is the stable contract. Per the project's rules, **breaking**
(renaming, removing, or retyping) a field is a breaking change. New fields
may be added without breaking the contract, so consumers should ignore
unknown fields. See [`docs/json-contract.md`](../json-contract.md) for the
envelope shared across all `klt` commands (`schema_version`, error shape,
exit codes).

### Request

```json
{
  "schema": "klt.gen_compose.request/1",
  "pdk": { "variant": "sky130A", "root": null },
  "blocks": [
    { "id": "diffpair", "generator_report": "diffpair.json" },
    { "id": "mirror", "generator_report": "mirror.json" },
    { "id": "tail", "generator_report": "tail.json" }
  ],
  "placement": {
    "strategy": "row",
    "order": ["diffpair", "mirror", "tail"],
    "spacing_um": 1.0
  },
  "connectivity": [
    {
      "net": "VOUT",
      "pins": [
        { "block": "diffpair", "port": "Q1_1_D" },
        { "block": "mirror", "port": "M1_1_D" }
      ]
    }
  ],
  "pins": [
    { "net": "VBIAS", "block": "tail", "port": "U0_G" }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 },
  "options": { "cell_name": "ota_top_0", "output": "ota_top_0.gds" }
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema` | string | Contract identifier and major version. |
| `_comment` | any | Optional annotation (issue #10096), accepted at the top level and ignored: any JSON value, never read, validated or echoed, so a generated request can carry its own re-run instruction. `gen-compose` has no top-level unknown-key check; inside the objects it does check (`pdk`, `connectivity[]`, `pins[].request`, …) `_comment` is an unknown key like any other. `options` is the one exception: `options._comment` is accepted and ignored the same way (#12004). |
| `pdk.variant`/`pdk.root` | string \| null | The exact fields `klt pdk find --pdk`/`--pdk-root` accept ([`docs/cli/pdk.md`](pdk.md)) — resolved through that one resolver, never a private lookup. `pdk` accepts **only** these two keys — an unrecognised key (e.g. `name`, a plausible typo for `variant`) is an application error (exit 1) naming the offending key(s), not a silent fallback to `$PDK`/the default search order. |
| `blocks[]` | array\<object\> | Each already-generated primitive to place — see below. |
| `blocks[].id` | string | Caller-chosen label used to address the block's ports elsewhere in this request (`placement.order`, `connectivity[].pins[].block`). Must be unique within `blocks[]`. |
| `blocks[].generator_report` | object \| string | The block's own [`klt gen`](gen.md) JSON response — either an inline object, or a path to a file holding one (mirrors `klt gen --params`'s own path-or-inline duality). **Exactly one** of `generator_report`/`cell` must be present per entry; declaring both, or neither, is an application error (exit 1). A relative path string resolves against **the request file's own directory** (not the process's current working directory), matching `klt lvs`'s request-relative path convention — an absolute path is unaffected. When `compose()` is called directly as a library (no request file at all), relative paths resolve against the process's current working directory instead. This command's only input about a block's geometry is its already-reported `bbox_um`/`ports[]`/`cell_name`/`gds_path` — never a second, private inspection of the GDS stream at request-parse time. [`klt draw`](draw.md)'s own JSON response is also accepted unmodified — its `generator: "draw"` field and `cell_name`/`gds_path`/`bbox_um` already satisfy this schema (a `draw` block has no `ports[]`, which defaults to `[]`). So is **this command's own response** (#1189): it reports `generator: "gen-compose"` and a composed-frame `ports[]`, so a composition nests into a further composition unmodified. `generator` is required — a report without it is an application error whose message points at `blocks[].cell` below, which is the supported way to place a cell no `klt` verb generated (rather than hand-forging a report with a fake `generator`). |
| `blocks[].cell` | object | **Alternative to `generator_report`** (#1189) — an **existing** cell in a GDS/OASIS stream this command did not generate: a PDK standard cell, a vendor macro, any pre-drawn library cell. Placed, oriented, wired, and instantiated exactly like a generated block. Exactly one of `generator_report`/`cell` per `blocks[]` entry. |
| `blocks[].cell.gds_path` | string | Required. The stream holding the cell. A relative path resolves against **the request file's own directory**, the same convention a `generator_report` path string uses. |
| `blocks[].cell.cell_name` | string | Required. The cell to place, by name. A stream with no such cell is an application error (exit 1) that lists the names the stream does contain. |
| `blocks[].cell.ports[]` | array\<object\> | Optional, defaults to `[]`. Named terminals in the **cell's own** coordinate frame, using exactly the shape [`klt gen`](gen.md) reports (`name`, and optional `x_um`/`y_um`, `width_um`, `direction_deg`, `layer: {layer, datatype}`, `net`) — this is what lets a library cell participate in `connectivity[]` and `pins[]`. Unlike a `generator_report`'s ports (which a `klt` verb produced), these are hand-declared and therefore validated: a duplicate `name`, an `x_um` without a `y_um`, a non-positive `width_um`, a non-orthogonal `direction_deg`, or a malformed `layer` is an application error (exit 1). A port may carry a `name` only — it is then placeable but neither routable nor labellable, exactly like an under-reported generated port. |
| `blocks[].cell.bbox_um` | object | Optional. The cell's own (pre-placement) `{x0, y0, x1, y1}` footprint. **When omitted it is read from the stream** — `kdb.Cell.dbbox()`, i.e. the same box [`klt cells`](cells.md) reports under its `{left, bottom, right, top}` field names, translated here so the caller never has to. Declare it explicitly when the placement footprint should differ from the drawn extent (e.g. a standard cell's row-abutment box), or when the cell draws no geometry at all (an empty cell has no readable bbox — that is an application error, exit 1, naming this field as the fix). |
| `blocks[].generator_report.navigable_regions[]` / `blocks[].cell.navigable_regions[]` | array\<object\> | Optional, defaults to `[]` (issues #1531/#1835). A list of `{"x0_um", "y0_um", "x1_um", "y1_um"}` rectangles, in the block's own pre-placement coordinate frame — metal-free space the block's own generator has deliberately reserved for a route (e.g. [`klt gen mos_array`](gen.md)'s `interior_channel_um`). Subtracted from that block's own obstacle bbox before the obstacle-overlap check below runs, so a `waypoints_um` backbone that stays inside a declared region is not rejected as crossing its own block. Absent or empty leaves that check byte-for-byte unchanged — see "A block's own declared interior routing channel is no longer treated as its own obstacle" below. |
| `blocks[].orientation` | string | Optional, default `"none"` (#1166). `"none"`, `"mirror_x"`, `"mirror_y"`, `"rotate_90"`, `"rotate_180"`, or `"rotate_270"` (rotations are counterclockwise) — this block's own mirror/rotation, applied about its own local origin *before* placement translates it. See "Block orientation (mirror/rotate, #1166)" below for the exact transform and the same-facing-port case it unblocks. An unrecognised value is an application error (exit 1). |
| `blocks[].placed_cell_name` | string | Optional (#4246). Non-empty name for the sub-cell this block is instantiated under in the composed GDS, replacing the default `"<id>__<cell_name>"` — lets a composed hierarchy carry a schematic's subcircuit names. On a real collision (another block asking for the same name, or the top `options.cell_name`) KLayout's native `$n` suffix is applied (`name`, `name$1`) and a `warnings[]` entry names the requested and actual names. A non-string or empty value is an application error (exit 1). Omitted: output is unchanged. |
| `blocks[].abuts[]` | array\<string\> | Optional, defaults to `[]` (#2638). Other `blocks[].id`s this block is intentionally placed **against, or inside the footprint of** — a declaration that the pair's proximity is by construction, not by mistake. Suppresses the `"explicit"`-placement clearance advisory (#692, below) for each declared pair, and only for that pair: every other pair is still checked. Suppression is **symmetric** (either side may declare it; the pair goes quiet in both directions) and never silent — each suppressed pair is reported as a `drc_hints.notes[]` entry and the declaration itself is echoed back as `blocks[].abuts` in the response. Naming an `id` the request does not declare, or this block's own `id`, is an application error (exit 1) — a typo must not silently suppress nothing. Only read under `strategy: "explicit"` (no other strategy emits that advisory); harmlessly present otherwise. |
| `placement.strategy` | string | `"row"` (single horizontal row, left to right in `order`, spaced by `spacing_um`), `"explicit"` (#321 — each block placed at its own declared `origins_um[id]`), `"array"` (#1053 — the one `blocks[]` entry named in `order` repeated on a `rows` x `cols` grid), or `"compact"` (#8880 — every block stacked into columns from its oriented footprint and `spacing_um`; no origins declared). Any other value (e.g. `"grid"`, reserved by the spike for a different, still-unimplemented feature) is an application error (exit 1). |
| `placement.order` | array\<string\> | Block `id`s in placement order. Every `id` in `blocks[]` must appear exactly once — a missing or extra/unknown `id` is an application error. **Under `strategy: "array"`, `blocks[]`/`order` must contain exactly one entry** — the single block repeated at every tile; more than one is an application error. Response `blocks[]` ordering follows `order` under every strategy. |
| `placement.spacing_um` | number | Gap between adjacent blocks' bounding boxes. Compact placement rounds the requested minimum up to whole output database units. Must be `>= 0`. **Only read under `strategy: "row"` and `"compact"`** — ignored (not an error) when present alongside `strategy: "array"`, or `"explicit"` (whose declared origins/targets are the whole placement). |
| `placement.origins_um` | object | **One of the two `"explicit"` placement forms — required when `strategy: "explicit"` and `target_bbox_um` is absent**, otherwise not read. Maps every `placement.order` block `id` to its own `{"x": number, "y": number}` origin — that block's `offset_um`, applied exactly like a `"row"` offset (added directly to the block's own reported `bbox_um`; see "`blocks[]` entries" below). The key set must equal `order` exactly — a missing, extra, or unknown `id` is an application error (exit 1), as is a non-numeric `x`/`y`. Declaring both `origins_um` and `target_bbox_um` is an application error (exit 1), mirroring `blocks[]`'s own exactly-one-source rule for `generator_report`/`cell`. |
| `placement.target_bbox_um` | object | The bbox-target alternative to `origins_um` (#2410) — **one of the two `"explicit"` placement forms; required when `strategy: "explicit"` and `origins_um` is absent**, otherwise not read. Maps every `placement.order` block `id` to its own `{"x": number, "y": number}` target — the position that block's own reported (and, under `blocks[].orientation`, oriented) `bbox_um` `(x0, y0)` corner should land at. The verb computes the translation (`offset = target − bbox.(x0, y0)`), exactly the anchoring `"row"` placement applies between neighbours, so the *drawn* geometry lands on the requested corner under every `orientation` — no hand-subtraction of the block's own `bbox_um.x0`/`y0`. Same shape rules as `origins_um` (key set equals `order` exactly, numeric `x`/`y`; a violation is an application error, exit 1). For a block whose `bbox_um.x0`/`y0` are both `0` the two forms coincide. Compact placement computes its own offsets (#8880). |
| `placement.rows`/`placement.cols` | integer | **Required when `strategy: "array"`** (#1053), otherwise not read. The grid's row/column counts — each must be a positive integer (`>= 1`); a non-integer, zero, or negative value is an application error (exit 1). |
| `placement.row_pitch_um`/`placement.col_pitch_um` | number | **Required when `strategy: "array"`**, otherwise not read. The fixed spacing between adjacent tile origins along each axis — each must be `> 0` (a zero or negative pitch is an application error, exit 1, even for a degenerate `rows: 1` or `cols: 1` array, where the corresponding pitch is otherwise unused geometrically). |
| `placement.origin_um` | object | Optional, **`strategy: "array"` only** — the base (row 0, col 0) tile's own `{"x": number, "y": number}` origin, i.e. that block's `offset_um`. Defaults to `{"x": 0.0, "y": 0.0}` when omitted, mirroring `"row"` placement's own implicit first-block origin. A non-numeric `x`/`y` is an application error (exit 1). |
| `connectivity[]` | array\<object\> | One entry per net: a `net` label (caller-chosen, response traceability only) and `pins[]` (at least 2), each `{block, port}` addressing one named port from that block's own `generator_report.ports[]`. Every net's `pins[]` are always validated against the referenced blocks' own reported ports, whether or not `routing` is supplied (#1188 — see below). When `routing` is supplied, a **2-pin** net is routed point-to-point; a **>2-pin** (bundle) net is routed as a spanning tree of two-pin legs, nearest pair first (#1073) — see "Scope". Pin order is not a routing order. A `pins[].block`/`pins[].port` referencing a nonexistent block `id` or port name is an application error (exit 1). |
| `connectivity[].waypoints_um` | array\<array\<number\>\> | Optional, **2-pin nets only**. An ordered, non-empty list of `[x_um, y_um]` points (composed-frame coordinates) the backbone is forced through, between port `a`'s own stub and port `b`'s own stub — see "Routing same-facing port pairs with `waypoints_um`" below. A malformed entry (not an array, not length-2, a non-numeric coordinate) is an application error (exit 1), as is supplying it on a **>2-pin** net (#1073 — a bundle net's spanning tree has no single backbone for the path to belong to; use `legs[]` to steer individual legs by name instead), or supplying it together with `legs[]` on the same entry (#1529 — mutually exclusive). Omitting it changes nothing (today's fixed one-jog/corner shape). |
| `connectivity[].legs[]` | array\<object\> | Optional (#1529). An array of `{from_pin, to_pin, waypoints_um}` objects, each steering one leg of *this* net by name — `from_pin`/`to_pin` are `{block, port}` objects that must each match one of this same entry's own `pins[]`, and `waypoints_um` is the same optional `[x_um, y_um]` list format as the top-level field (omit it to force just that pin pair into the spanning tree, without steering its path). See "Hand-routing individual legs of a bundle net with `legs[]`" below. A `from_pin`/`to_pin` not present in this entry's `pins[]`, a leg naming the same pin as both endpoints, a non-object leg entry, or a malformed `waypoints_um` is an application error (exit 1), as is supplying `legs[]` together with the top-level `waypoints_um` on the same entry. Omitting it changes nothing (every pin routes via the automatic nearest-first spanning-tree search, as before #1529). |
| `connectivity[].layer_role` | string | Optional (issue #1655). The layer *role* **this net** routes on, overriding `routing.layer_role` for every one of its legs — resolved through the same per-PDK-family role→layer table `routing.layer_role` is, with the same unknown-role/no-layer-in-this-family errors (exit 1) re-labelled to name this field. This is what lets one `gen-compose` call draw a **non-planar** net graph, which no single plane can carry however the blocks are placed — see "Per-net routing planes (`connectivity[].layer_role`, #1655)" below and the decision record [`docs/design/gen-compose-per-net-layer.md`](../design/gen-compose-per-net-layer.md). A net that names its own plane is **not** retried onto `routing.cross_block_layer_role` (explicit wins over the automatic fallback); a net that names none keeps that fallback exactly as before. Omitting it changes nothing. |
| `connectivity[].width_um` | number | Optional (issue #1655). The width **this net** draws at, overriding `routing.width_um`. Must be `> 0`. Whether given or inherited, it is floored against the plane this net actually routes on, from the same curated deck `klt drc` judges the output with — an *inherited* width that does not clear a named plane's stricter floor is an application error (exit 1) naming this field as the fix, never a silent widening of `routing.width_um` for every other net (the #1620 rule, applied per net). |
| `connectivity[].legs[].layer_role`/`.width_um` | string / number | Optional (issue #1655). The per-*leg* tier of the two fields above: the plane (and width) **this one named leg** draws on, overriding the net's own. Resolved and floored exactly as the net-level fields are. `layer_role` — and only `layer_role`, exactly as at the net level — exempts the leg from the cross-block fallback: a layer-pinned leg is never retried onto `routing.cross_block_layer_role`, and if it is rejected on the plane it named it is reported `routed: false` rather than silently re-routed on the net's own plane by the automatic spanning-tree search (that pin pair is skipped there; the net may still reach those pins indirectly through other pins). A leg naming only `width_um` draws wider on the net's own plane and keeps every fallback an ordinary leg has. This is how a single net's legs span two planes; they stitch together at the leg's own endpoint pins through the existing #454 via-drop, which already drops every leg to each pin's own reported layer. |
| `connectivity[].well_taps` | array\<object\> | Optional (issue #8879). Endpoints of **this net** to repair with a well tie: `[{"block": "WEST", "port": "B"}]`, each naming one of the entry's own `pins[]` drawn on the PDK's well layer. Ordinary compose leaves a metal route to a bare well pin open (no via reaches a well); with the endpoint named here, the router draws the family's deck-derived tie at the pin -- sky130A `nsdm`-covered `tap`/`licon1`/`li1`, gf180mcu Nplus-covered `Comp`/`Contact`/`Metal1`, sg13g2 nSD-covered `Activ`/`Cont`/`Metal1` -- and routes the net through it. A site without room for a legal tie leaves the net open and reports the constraint. An entry that is not a `{block, port}` object, names a port that is not one of this net's pins, repeats an endpoint, or names a pin not drawn on the well layer is an application error (exit 1). Ignored in a declare-only request. Omitting it changes nothing. See [Well-tap repair for a bare well pin](#well-tap-repair-for-a-bare-well-pin-connectivitywell_taps-8879). |
| `pins[]` | array\<object\> | Optional. One entry per single-pin top-level net to label **without routing** (#210) — e.g. a device gate, a bias/supply pad. Omitting it entirely changes nothing. Each entry names **exactly one** port (unlike `connectivity[]`'s 2+ `pins`). See fields below. |
| `pins[].net` | string | Caller-chosen net name written as the `kdb.Text` label on the port, and echoed in the response. Required and non-empty. |
| `pins[].block` | string | A `blocks[].id`. Referencing an unknown `id` is an application error (exit 1). |
| `pins[].port` | string | A port name from that block's own `generator_report.ports[]`. An unknown port is an application error (exit 1). A `(block, port)` that also appears in any `connectivity[]` entry is rejected (exit 1) — the router already labels that shape. The label lands at the port's own composed-frame position on the label layer paired with the port's own drawn layer; a port on a layer with no label convention is not labelled (a `drc_hints.notes[]` partial-success note, not an error). |
| `pins[].request` | object | Optional (#3971). Ask for the pin at a caller-selected coordinate and/or state which side of the composed cell the promoted port faces — see "Requested port coordinates" below. Absent ⇒ behaviour is byte-identical to a request without the field. Keys: `x_um` and/or `y_um` (number, composed frame, µm), `direction_deg` (integer, `0`/`90`/`180`/`270`, #9522), `layer_role` (string, optional); at least one of `x_um`/`y_um`/`direction_deg`. Unknown keys are rejected. |
| `pins[].name` | string | Optional (#9522). The name the promoted port is **addressed by** in the composed cell's own `ports[]`, and so by `connectivity[].pins[].port` one level up. Defaults to `net`. It is an address only: the `kdb.Text` label is still `net`, so promoting one net at several points of a cell (a rail reachable from either side) keeps them one net for `klt extract` while each point gets its own name. Without it, a second entry for the same `net` appears under the same name and only one of them is addressable one level up (a `drc_hints.notes[]` entry says so). A `name` equal to the name another entry promotes — its `name`, or its `net` when it has none — is an application error (exit 1): one level up the parent resolves a port by name alone. Non-string or empty is an application error (exit 1); `null` is the default. |
| `routing` | object | Optional (#1188). **Absent or `{}`** with a non-empty `connectivity[]` is a **declare-only** request: every net's `pins[]` is still validated, but no metal is drawn — each net comes back in `nets[]` with `status: "unrouted"` and `reason: "routing not requested"`, and its label lands in `unrouted_nets[]` (partial-success exit code `3`; see "Response" below). Supplying **any** key of `routing` opts into routing instead, and both `routing.layer_role`/`routing.width_um` become required at that point (a `routing` object with only one of the two set is an application error, exit 1 — there is no unambiguous partial routing spec). A request with an empty `connectivity[]` ignores `routing` either way. |
| `routing.layer_role` | string | A layer *role* (e.g. `"metal"`) resolved through the **same** per-PDK-family role→layer table every [`klt gen`](gen.md) generator uses — never a raw `{layer, datatype}` pair. **Required** (and must name a role the resolved PDK family actually has a layer for) once any `routing` key is supplied with `connectivity[]` non-empty; omit `routing` entirely for a declare-only request instead (see above). `"metal2"` (#454) runs the backbone on the family's second routing-metal level instead, via-dropping back to each pin's own `"metal"`-role pad through the connecting `"via1"` role — see "Via-drop routing (metal2/via, #454)" below. |
| `routing.width_um` | number | Route wire width. **Required and must be `> 0`** once any `routing` key is supplied with `connectivity[]` non-empty; omit `routing` entirely for a declare-only request instead (see above). |
| `routing.cross_block_layer_role` | string | Optional (issue #1168). A *second* layer role, resolved the same way as `routing.layer_role`, that a same-block self-net leg falls back to when it would otherwise short across another of that block's own pads on `routing.layer_role` (the exact rejection "Bussing this net across the block would draw a silent short" names as the fix) — see "Cross-block bus routing (`routing.cross_block_layer_role`, #1168)" below. Must resolve to a distinct layer connectable to `routing.layer_role` by some via-drop ladder in the resolved PDK family's own metals/vias stack (an application error, exit 1, otherwise; issue #1567 lifted the earlier single-via-hop-only restriction here). Every other net in the same request is unaffected — this is a per-leg fallback, not a whole-composition layer switch like selecting `routing.layer_role: "metal2"` directly. Configuring it also arms the same-block multi-self-net detour retry (#1393, "More than one same-block self-net per block" below), which is what lets a *second* self-net on the same block route when its own fixed-shape backbone would collide with the first's, and (issue #1680) the general route-vs-route collision retry — any leg, same-block or inter-block, rejected for crossing a *different* net's already-accepted route is retried once with `routing.layer_role`/`routing.cross_block_layer_role` swapped before the net is failed outright. Either retry can land a leg back on the primary `routing.layer_role`, so read the drawn geometry rather than assuming a leg's layer. |
| `routing.cross_block_width_um` | number | Optional (issue #1620). The width a leg draws at once it actually falls back to `routing.cross_block_layer_role` — independent of `routing.width_um`, so naming a cross-block layer with a stricter deck minimum never forces the *primary* plane's own routing wider than requested. Defaults to `routing.cross_block_layer_role`'s own deck minimum-width rule when omitted; when given, must be `> 0` and floored the same way `routing.width_um` is against `routing.layer_role` (an application error, exit 1, naming this field, the offending value, and the resolved deck's own rule id and threshold). Ignored (and meaningless) without `routing.cross_block_layer_role` also configured. |
| `routing.landing_pad_size_um` | number | Optional (issue #5803). The side (µm) of the square landing pad every via-drop draws on each of its `landing_layers`, replacing the fixed 0.42 µm baseline (sized from the contact-enclosure convention) — the knob that reconciles a generator's terminal pitch with the composer's pad footprint. Must be `> 0`. Each drawn `(landing layer, via layer)` pair's own deck floor — the pad layer's minimum-area side and the via side plus twice its enclosing-margin rule, the same floors #2072/#2074 grow the default pads with — is checked against the override once routing has resolved which pairs this request actually draws: an override below a pair's floor is an application error (exit 1) naming the binding rule and required square side. The resolved deck supplies area and enclosure rules. On gf180mcuC/D Metal5 the native 9K/11K runset also supplies MT.1 (0.44 µm width) and MT.4 (0.5625 µm² area, requiring a 0.75 µm square). Where the floors allow it, pads draw at exactly the override, and the route-vs-route collision checks measure the same footprint the drawing inserts. Omitting it changes nothing (default pads, byte-for-byte). |
| `routing.minimal_ladder` | boolean | Optional (issue #6058), default `false`. Sizes a via-drop ladder's pads at each pair's own deck floor instead of the fixed 0.42 µm baseline, for two kinds of landing: the **intermediate** hop pads — the pads on metal levels the ladder merely passes through, neither the backbone's own plane nor the pin's own layer — at the pad layer's minimum-area side, its minimum-width rule, and the via side plus twice *both* the pair's plain enclosure margin and its two-adjacent-edges enclosure margin; and, since issue #9526, the **terminal pad on the pin's own layer**, at the same deck floors, the 5LM gf180mcu top-metal floors included, never below the cut itself. On sky130A that floors a met1 pad over via1 at 0.32 µm (`met1.enclosing_adjacent.via.1`: 0.15 µm cut + 2×0.085 µm) where the baseline drew 0.42 µm, and a li1 pad over mcon at 0.17 µm (`li1.width.1`) — the pin's own width, where the 0.42 µm baseline broke `li1.space.1` against a minimum-pitch neighbour while the leg reported `routed: true`. The **terminal** pad on the leg's route layer keeps today's sizing. An intermediate pair whose deck declares no enclosure rule keeps the baseline (no information justifies shrinking); the port-layer pad keeps the baseline only where the deck declares no rule for the pair at all. The route-vs-route collision checks and the `ports_from_labels` landing search measure the same shrunk footprints drawing inserts (checks and drawn output cannot disagree), and `klt drc` on the composed output stays clean: the floors are read from the same curated deck. **Minimum compatible terminal pitch**: for two equal square pads of side *s* on a layer whose same-layer spacing rule is *d* (axis-aligned, edge to edge), the layer-local pitch is *s + d* — e.g. two 0.320 µm met1 squares against sky130A's `met1.space.1` (0.140 µm) need ≥ 0.460 µm centre-to-centre. A ladder deposits pads on *every* plane it crosses, so derive a route's real bound from the largest `pad side + spacing` on any plane the two routes share — intermediate pads and port-layer terminal pads at their minimal-ladder floors, route-layer terminal pads at the (unchanged) baseline or override, arrays adding `(max(rows, cols) − 1) × pitch`. Assumptions behind the quoted numbers: sky130A curated deck, single cuts (no `access.via_array`), sky130's li1→met5 metals stack. Cannot be combined with `routing.landing_pad_size_um` (they select two different pad-sizing policies; setting both is an application error, exit 1, naming both fields). `false`/omitted is byte-for-byte today's output. |
| `routing.suggest_layers` | boolean | Optional (issue #1962), default `false`. The opt-in **per-net layer suggestion mode**: a bounded, deterministic search over `connectivity[].layer_role` assignments for the nets the caller left unpinned, each candidate evaluated by a full ordinary compose pass (the exact request a replay of the suggestion would run). The response gains an additive `layer_suggestions` block whose `assignments` mapping — `{net: layer_role}` — a caller copies into `connectivity[].layer_role` and replays through the ordinary command to obtain the reported route outcome. Caller-pinned roles, pins, `waypoints_um`, placement and widths are honoured verbatim. See [Layer suggestion mode](#layer-suggestion-mode-routingsuggest_layers-1962). A non-boolean value is an application error (exit 1); `false`/omitted is byte-for-byte today's behaviour. |
| `routing.suggest_layers_budget` | integer | Optional (issue #1962). A positive integer capping how many compose runs (baseline included; the winning final run is not counted) one suggestion request may spend before the search stops and reports `status: "budget_exhausted"` in the `layer_suggestions` block. Defaults to `32`. Each unit is one full compose evaluation, so this is the knob that keeps the mode bounded on large compositions. A zero/negative/non-integer value is an application error (exit 1). |
| `options` | object | Optional. `options` accepts **only** `cell_name`, `output`, `boundary`, `check_placement`, `compact` (each described below) and the ignored `_comment` annotation. Any other key (e.g. `output_path`, a typo for `output`) is an application error (exit 1) whose message names every unknown key and the allowed ones, raised before anything is written, also under `options.compact` and `routing.suggest_layers` (#12004). |
| `options.cell_name`/`options.output` | string | Same semantics as `klt gen`'s own `options` fields — see [`docs/cli/gen.md`](gen.md). `cell_name` defaults to `"gen_compose_0"`; `output` defaults to `"<cell_name>.gds"`. The output is a new file: one that names the stream of any block — `blocks[].cell.gds_path` or `generator_report.gds_path`, given or defaulted — is an application error (exit 1) before anything is written, and every block keeps its bytes. The name is followed to the file it denotes, so another spelling of a block's path, a symbolic link to it, a hard link to it and a `file:` name are refused too. A name that selects KLayout's Magic writer (`.mag`, `.MAG`, `.mag.gz`) is an application error too (exit 1, before anything is written, issue #10753): a Magic layout is one file per cell, which KLayout writes beside the output path under each cell's own name rather than into `options.output`, so the write reaches files the output never named and, failing, emptied an existing file of that name. Where that name is also a block's stream, the Magic refusal is the one reported. This is the refusal `klt cut` and `klt fill` make ([Magic output](cut.md#magic-output)); name a GDSII (`.gds`) or OASIS (`.oas`) output. Under `routing.suggest_layers` the trials are staged as GDSII elsewhere and the result is published to `options.output`, where it is refused the same way. A separate output works as before. |
| `options.compact` | boolean | Optional (issue #11307), default `false`. The opt-in **verified compaction**: the request is first composed and verified as written, then smaller placements are proposed by the constrained placement solver, each recomposed and rerouted through this same command and verified the same way; only a strictly smaller verified candidate is published. The response gains a `compaction` block with the before/after areas and the economy critical paths. Requires the top-level `netlist` below and the `compaction` extra. A non-boolean value is an application error (exit `1`); `false`/omitted is byte-for-byte today's behaviour. See [Verified compaction](#verified-compaction-optionscompact-11307). |
| `netlist` | object | Optional; **read only under `options.compact: true`**, when it is required (issue #11307). The reference every published layout must `klt lvs`-match: `{path, top, form, deck, device_map}` -- the same shape [`klt layout-plan execute`](layout-plan-execute.md)'s `netlist` and `klt lvs`'s `reference` accept. `path` is required and resolves against **the request file's own directory**; `form` defaults to `"plain-element"`. Under `strategy: "explicit"` and `"row"` the block origins (and so `spacing_um`) may shrink to the generators' declared clearances; under `"array"` the pitch is kept. |
| `options.boundary` | object | Optional (#3998). `{"bbox_um": {"x0", "y0", "x1", "y1"}}` draws exactly one rectangle on layer 235/4 (`prBoundary.boundary`, shared by sky130 and gf180mcu) in the top cell. The extent is exactly the caller-given `bbox_um`, never derived from the placed content (containment is advisory, not enforced). Density decks (e.g. `gf180mcu_density.lydrc`) need this layer to evaluate their whole-design ratios; without it they silently check nothing. Invalid (`boundary` not an object, missing/non-numeric corner, `x1 <= x0` or `y1 <= y0`) is an application error (exit 1). Omitted or `null`: output is unchanged. Example: `"options": {"cell_name": "chip_top", "output": "chip_top.gds", "boundary": {"bbox_um": {"x0": 0, "y0": 0, "x1": 2000, "y1": 2000}}}`. |
| `options.check_placement` | boolean | Optional (#6942), default `false`. The opt-in **hard placement gate** — the fail-fast counterpart to the advisory checks above. With `true`, the request fails (exit 1, before any routing is drawn and before `options.output` is created or replaced) when any two blocks' declared placed footprints intersect with positive width **and** height, or when any block's real, stream-measured footprint extends past its own declared `bbox_um` beyond the containment tolerance — even with no other block nearby. Edge and corner contact passes (abut-by-design flows are not penalized); a `blocks[].abuts` declaration suppresses only the *clearance* advisory and never exempts a positive-area intersection. Under `strategy: "array"` the growth rule compares the base tile's measured footprint against that tile's own declaration (the array union can hide one tile's growth). A non-boolean value is an application error (exit 1). `false`/omitted: today's behavior byte-for-byte. The same rules are exposed as a library function, `klayout_tools.gen_compose.check_placement_overlap(declared_um, measured_um=None)`, so a hand-rolled merge (`Layout.read` + `Cell.copy_tree` + `CellInstArray`) can run the identical gate as a preflight with no request document, PDK, or second CLI — see "Opt-in placement gate (`options.check_placement`, #6942)" below. |

### Response

```json
{
  "schema_version": 1,
  "generator": "gen-compose",
  "cell_name": "ota_top_0",
  "gds_path": "ota_top_0.gds",
  "pdk": { "name": "sky130A", "variant": "sky130A", "version": "open_pdks 0fe599b" },
  "dbu_um": 0.001,
  "bbox_um": { "x0": -0.92, "y0": -0.92, "x1": 14.2, "y1": 2.16 },
  "ports": [
    {
      "name": "VBIAS",
      "net": "VBIAS",
      "layer": { "layer": 66, "datatype": 20, "name": null },
      "x_um": 11.3,
      "y_um": 1.04,
      "width_um": 0.15,
      "direction_deg": 90,
      "block": "tail",
      "port": "U0_G"
    }
  ],
  "blocks": [
    {
      "id": "diffpair",
      "source": "generator_report",
      "generator": "diff_pair",
      "cell_name": "diff_pair_0",
      "source_path": "diff_pair_0.gds",
      "source_digest": "sha256:9f2c1ab0…",
      "offset_um": { "x": 0.0, "y": 0.0 },
      "bbox_um": { "x0": -0.92, "y0": -0.92, "x1": 3.56, "y1": 2.16 },
      "orientation": "none"
    }
  ],
  "nets": [
    {
      "net": "VOUT",
      "pins": [
        { "block": "diffpair", "port": "Q1_1_D" },
        { "block": "mirror", "port": "M1_1_D" }
      ],
      "routed": true,
      "route_length_um": 3.2,
      "status": "routed",
      "legs": [
        {
          "pins": [
            { "block": "diffpair", "port": "Q1_1_D" },
            { "block": "mirror", "port": "M1_1_D" }
          ],
          "routed": true,
          "route_length_um": 3.2,
          "reason": null,
          "channel_track": 0
        }
      ]
    }
  ],
  "pins": [
    { "net": "VBIAS", "block": "tail", "port": "U0_G", "labelled": true }
  ],
  "unrouted_nets": [],
  "drc_hints": {
    "min_spacing_um": 1.0,
    "matched_groups": [
      {
        "matched_group_id": "diff_pair:pair:2",
        "blocks": ["diffpair"],
        "placement_symmetric": null
      }
    ],
    "notes": []
  },
  "warnings": [],
  "provenance": {
    "klt_version": "0.4.2",
    "klayout_version": "0.29.8",
    "pdk": { "name": "sky130A", "source": "volare", "version": "open_pdks 0fe599b" },
    "deck": null,
    "input": null
  }
}
```

#### Top-level fields

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`). |
| `generator` | string | Always `"gen-compose"` (#1189) — the marker that makes this whole response a valid `blocks[].generator_report` for another `klt gen-compose` run, mirroring [`klt draw`](draw.md)'s own `generator: "draw"`. It names the *producing verb*, not a `klt gen` generator. |
| `cell_name` | string | Name of the top cell written into `gds_path`, containing every placed block's cell as a translated sub-cell instance plus all routed metal. |
| `gds_path` | string | Resolved output path (echoes `options.output`, or the computed default). |
| `pdk` | object | The resolved PDK reference, echoing `klt pdk find`'s own `variant`/`version` fields. |
| `dbu_um` | number | Database unit (µm) the composed cell was written at — the resolved PDK's **required stream dbu** when its family declares one (issue #5721: gf180mcu's `0.001`, its native runset's exact-equality `DBU` rule; asap7's `0.00025`, issue #12081 — see [`klt gen`](gen.md)'s "Output database unit (dbu)"), else the **finest** dbu among all blocks' own streams (#1514). Any block at a different, evenly-related dbu is rescaled onto it exactly (a block finer than the target is measured first and refused by name if any coordinate is off the target grid — never silently rounded; a non-integer-ratio mismatch is still an error), matching [`klt gen`](gen.md)'s field of the same name. Reported so this response can be nested as a `blocks[].generator_report` one level up without re-reading the stream. |
| `bbox_um` | object | Compose takes the union of the placed blocks' [declared envelopes](#a-declared-bbox_um-is-trusted-not-verified-1679) without measuring the written GDS, so drawn geometry can extend beyond this box. To get the top cell's measured extent (`Cell.dbbox()`), run [`klt cells <gds_path> --top --format json`](cells.md) and read `cells[].bbox_um`, whose `{left, bottom, right, top}` fields correspond to Compose's `{x0, y0, x1, y1}`, respectively. [`klt layout-metrics`](layout-metrics.md) uses the cell report for counts and omits the bounding boxes. |
| `ports[]` | array\<object\> | The composed cell's **own** named terminals (#1189), in the composed (post-placement) coordinate frame — one per request `pins[]` entry, in request order. Same entry shape as [`klt gen`](gen.md)'s `ports[]` (`name`, `net`, `layer`, `x_um`, `y_um`, `width_um`, `direction_deg`) plus `block`/`port` recording which sub-block port it was promoted from, and `requested`/`achieved` when the entry carried a `request`. `net` is the `pins[]` entry's own `net` string — the same name written as the port's `kdb.Text` label, so the composed cell's net and the name `klt extract` recovers agree. `name` is the address the level above dials (`connectivity[].pins[].port`): the entry's `pins[].name` when it gave one (#9522), else `net`. So one net promoted at several points of the cell (a rail reachable from either side) reports one entry per point, each addressable under its own `name`; `direction_deg` is the sub-block port's own, or the one `pins[].request.direction_deg` stated, and `null` when the sub-block port states none (as every `ports_from_labels` port does); a parent reads that `null` as a port facing east, the default of an absent field, so state the side with `pins[].request.direction_deg` when the parent must approach from another one (#9527). Always present; **empty when the request supplied no `pins[]`** (backward compatible). Only `pins[]` is promoted: auto-exposing every sub-block port would both flood the parent with internal terminals and collide names across blocks (two `mos_array` blocks both report `U0_D`). A `pins[]` port with no reported `{x_um, y_um, layer}` geometry has no composed-frame position and is skipped (the same `drc_hints.notes[]` entry the label path emits explains why). Two `pins[]` entries that end up sharing one name (same `net`, no `name`) both appear under it, with a note that only one is addressable by name one level up — give the extra entry a `pins[].name` to make both addressable. |
| `blocks[]` | array\<object\> | Per-block placement result — see below. |
| `nets[]` | array\<object\> | One entry per `connectivity[]` net: an echo of `net`/`pins`, plus `routed` (boolean — `true` only when *every* pin joined one component), `route_length_um` (summed wire length in um across the net's **drawn** legs, or `null` when zero legs were drawn — for a caller doing a first-order parasitic estimate before extraction), `status` (below), and `legs[]` (below). Present for every net including unroutable ones (with `routed: false`). Under a declare-only request (`routing` absent/`{}`, #1188), every net reports `routed: false`, `status: "unrouted"`, `route_length_um: null`, and every leg's `reason: "routing not requested"` — validated against the blocks' own ports, but never drawn. |
| `nets[].status` | string | One of `"routed"` (every pin connected into one component), `"partial"` (at least one leg drawn, but the net is not fully connected), or `"unrouted"` (no leg was ever accepted, including every net under a declare-only request, #1188) — issue #1169. Distinguishes a partially-drawn net from a fully-undrawn one: both report `routed: false`, so a caller must read `status` (not just count `legs[].routed`) to tell them apart. |
| `nets[].legs[]` | array\<object\> | The two-pin legs the net was routed as (#1073): `pins` (the leg's own two `{block, port}` entries), `routed`, `route_length_um`, `reason` (`null` when routed, otherwise why this leg was not drawn — `"routing not requested"` for every leg under a declare-only request, #1188, as opposed to a geometry-based rejection reason), `channel_track` (#1467, present only when `routed: true` — which channel track this leg's backbone landed on; `0` is the untracked/default fixed shape, `>0` means the router offset it to clear an already-routed net contending for the same channel; see "Channel track assignment (#1467)" above), and `blocking_net` (#6961, present only on an unrouted leg whose rejection names an already-routed net — the exact `connectivity[].net` label of the net whose accepted geometry blocked this leg, so a caller can reorder `connectivity[]` without parsing `reason`; see "Two-plane crossing capacity and the per-leg `blocking_net`" below. Omitted for every successful leg — including one that succeeded only after a cross-layer retry discarded its earlier collision — and for every geometry-based rejection that names no net; the label is carried alongside the reason from the conflict check itself, never extracted from the wording). A 2-pin net has exactly one leg; an N-pin net has N−1 when fully routed (fewer when the same `{block, port}` is listed more than once — a repeated pin is the same physical point and needs no leg of its own). **`routed: true` means this leg's metal is in the output.** Since #1169, a net that could not be *fully* connected still draws every leg the spanning-tree search accepted — only the legs reaching a stranded pin (plus any candidate rejected on the way) report `routed: false`, each with its own `reason`. For a `status: "routed"` net, legs the router tried and rejected on the way to a working spanning tree are dropped from the list entirely; for a `status: "partial"`/`"unrouted"` net, every attempted leg (drawn or not) is kept, so the caller can see the full search, not just the winning subtree. A leg the caller named via `connectivity[].legs[]` (#1529) is reported in this exact same shape — no distinct field marks a leg as caller-steered versus auto-selected — with one behavioural difference: a **rejected named leg is kept even on a `status: "routed"` net** (an auto-selected candidate's rejection is a router detail; a named leg's is the caller's own path not being drawn, and must not be silent). Check `legs[].routed`, not just `nets[].routed`, when supplying `legs[]`. |
| `pins[]` | array\<object\> | One entry per request `pins[]` item (#210), in request order: `net`, `block`, `port` (all echoed) plus `labelled` (boolean — `true` when a label text exists in the written stream for the pin, whether placed at the port (also for a `connectivity[]`-wired port under a declare-only request, #11244) or supplied by the router for a `connectivity[]` net of the same name; `false` when none was written — the port's layer has no label convention, or its net's route drew no label — matching a `drc_hints.notes[]` entry); entries whose request carried `request` also carry `requested` / `achieved` (#3971, see below). Always present; **empty when the request supplied no `pins[]`** (backward compatible). |
| `unrouted_nets[]` | array\<string\> | Net labels the router could not *fully* connect — an unroutable 2-pin net, or a bundle net whose pins could not all be joined into one spanning tree (#1073), including a `status: "partial"` net that drew some but not all of its legs (#1169; see `nets[].status` to tell partial from fully-unrouted). Under a declare-only request (#1188), **every** `connectivity[]` net lands here (nothing was routed by request, not by failure — see `nets[].legs[].reason`). Always present, empty when everything routed. **A non-empty array is a partial success** (exit code `3`), not silently dropped connectivity. A listed net's *drawn* legs (if any — `nets[].legs[]`/`nets[].status` say which) are still real, DRC-checked metal; only the stranded pins are left for the caller to wire themselves. To find which already-routed net blocked a listed net's rejected legs, look the label up in `nets[]` and read `legs[].blocking_net` (#6961, see the section below) — no reason-prose parsing needed. |
| `layer_suggestions` | object | Present only when the request set `routing.suggest_layers` (issue #1962; additive). The per-net layer-assignment search's verdict: `status` (`"resolved"` / `"conflict"` / `"budget_exhausted"`), `assignments` (`{net: layer_role}` to copy into `connectivity[].layer_role` — empty unless resolved), `nets_searched`, `candidates_evaluated`, `candidate_space`, `roles` (the alternative metal roles in search order), and, on failure, `unresolved_nets` (the nets the closest candidate still left unrouted) and `note`. On `conflict` and `budget_exhausted`, when a trial left fewer nets open than the original request, it also carries `closest_trial` (#9071): `assignments` (**partial** `{net: layer_role}` for the nets that trial moved — replay it like a `resolved` mapping to reproduce its `unresolved_nets`, not a routed composition), `unresolved_nets` (the same list as the block's), `nets_closed` / `nets_opened` (that list against top-level `unrouted_nets`, in declaration order; `nets_opened` can be non-empty) and, with a bare-well repair, `well_taps`. See [Layer suggestion mode](#layer-suggestion-mode-routingsuggest_layers-1962). When the search is `resolved` with a bare well pin repaired, it also carries `well_taps` (`{net: [{block, port}]}`, see [Well-tap repair](#well-tap-repair-for-a-bare-well-pin-connectivitywell_taps-8879)). |
| `well_taps` | object | Present only when a routed `connectivity[]` endpoint sits on the PDK's well layer (issue #8879; additive). `suggested` (`{net: [{block, port}]}` -- the ties to add to `connectivity[].well_taps` for nets this run left open at a bare well pin; copy it and run the command again), `applied` (the ties this run drew, same shape -- an endpoint is listed only when a routed leg ends there, so a tie on a net that stayed open at that pin is not), `failed[]` (`{net, block, port, reason}` for a requested tie with no legal site) and `stack` (the family's tie: `well`, `tap`, `implant`, `contact` and `conductor`, each `{layer, datatype}` -- `implant` is `null` where the family's tie carries none). See [Well-tap repair for a bare well pin](#well-tap-repair-for-a-bare-well-pin-connectivitywell_taps-8879). |
| `compaction` | object | Present only when the request set `options.compact: true` (issue #11307; additive): `status` (`"compacted"`, or `"no_candidate"` with `reason` `already_tight`, `rigid` or `infeasible` from the solver, or `rejected` when every candidate failed verification or was not smaller), `detail` (the solver's own reason when it found no placement), `area_before_um2` / `area_after_um2` (the routed top-cell bounding box areas before and after), `area_reduction_fraction` (`0.0` when the verified baseline was published), `critical_path_x` / `critical_path_y` ([`klt economy --critical-paths`](economy.md)'s chains of the published layout, issue #11305; `null` when nothing is drawn), `candidates_considered`, `candidates_rejected`, `rejections[]` (one reason per rejected candidate, naming its back-off fraction) and `search_steps`. See [Verified compaction](#verified-compaction-optionscompact-11307). |
| `drc_hints` | object | Advisory, same "not authoritative" semantics as `klt gen`'s own `drc_hints` — `klt drc` remains the actual authority on rule compliance. See fields below. |
| `warnings[]` | array\<string\> | Non-fatal notes. Always present, empty when there is nothing to report. **A gateable signal** (#2638): the `"explicit"`-placement clearance advisory below no longer fires on the two placements that violate a declared minimum *legitimately* — an intra-array pitch a generator reported as its own `drc_hints.min_spacing_um`, and a pair the request declares via `blocks[].abuts` — so a downstream flow can assert `warnings[] == []` rather than asserting a count it has to re-baseline every time a block moves. A composition whose two distinct nets draw touching or overlapping route metal also reports one entry per net pair and layer (#9605; see "Two distinct nets whose drawn route metal meets…" above), so a gate on `warnings[] == []` now also catches that short; a leg whose drawn metal meets another net's metal inside a `generator_report` block (attributed through that block's reported `ports[]`) reports one entry per net, block, layer and other net (#9620; see "A route through another net's metal inside a `generator_report` block is reported…" above). A drawn route that touches or overlaps a placed block's own metal of another declared net reports one entry per route net, block, block net and layer too (#9621; see "A leg drawn over a block's own metal of another net…" above). |
| `provenance` | object | The shared `provenance` block (issue #2035) — see [`json-contract.md`](../json-contract.md#shared-provenance-block). A compose request involves no rule/model deck and no single input layout stream (it composes parameters plus block sub-reports, not a layout file), so `provenance.deck`/`provenance.input` are always `null`; `provenance.pdk` mirrors the top-level `pdk` field's identity. |

#### `drc_hints` fields

| Field | Type | Description |
| ----- | ---- | ----------- |
| `min_spacing_um` | number \| null | The tightest spacing actually used across placement and routing (the placement gap when any net was routed) — **`"row"` and `"compact"` placement only**. Row reports the requested `spacing_um`. Compact reports that gap rounded up to whole output database units. `null` whenever nothing was actually routed — no `connectivity[]` was supplied, `connectivity[]` was supplied but declare-only (`routing` absent/`{}`, #1188), or every net in `connectivity[]` failed to route — since none of those exercises any routing/placement spacing as a clearance (#1198). Also always `null` under `"explicit"` (#321) or `"array"` (#1053) placement — neither has a single shared spacing value to report (`"explicit"`'s per-pair separation is exactly what a caller-declared origin expresses; `"array"` has two independent pitches, `row_pitch_um`/`col_pitch_um`, not one). |
| `matched_groups[]` | array\<object\> | One entry per distinct `matched_group_id` seen among the input blocks' own `generator_report.drc_hints.matched_group_id` (in first-seen order): `matched_group_id` (echoed), `blocks` (the request-level block `id`s carrying it), and `placement_symmetric` (always `null` this phase — symmetry *verification* against a declared symmetry axis is out of scope). Empty when no input block carries a `matched_group_id`. |
| `notes[]` | array\<string\> | Free-form composition notes — e.g. why a specific net was left unrouted (narrow channel, a route-vs-route collision with an already-routed net #1057, or, for a bundle net, which pins could not be reached plus the nearest per-leg rejection #1073), or that a `blocks[].abuts`-declared pair had its clearance advisory suppressed (#2638 — one entry per suppressed direction of the pair, naming both blocks, the clearance found, and the hint it sits inside). Always present, empty when there is nothing to report. |

#### `blocks[]` entries

| Field | Type | Description |
| ----- | ---- | ----------- |
| `id` | string | Echo of the request's `blocks[].id`. |
| `source` | string | Which request form sourced this block's geometry (#1189): `"generator_report"` (a `klt` verb's own response) or `"cell"` (an existing cell in a stream). |
| `generator` | string \| null | Echoed from that block's own `generator_report.generator`; **`null`** for a `source: "cell"` block (#1189), which no generator produced. |
| `cell_name` | string | The source cell's own name (#1189) — from `generator_report.cell_name` or `cell.cell_name`. This is the cell copied into the composed output (instantiated there under a `"<id>__<cell_name>"` sub-cell). |
| `source_path` | string | The stream this block's geometry was read from (#2065), exactly as the request spelled it (#2935) — `cell.gds_path` verbatim (a relative path stays relative, resolved against the request file's own directory only for reading, so no host/checkout prefix leaks into a committed response) for a `source: "cell"` block, `generator_report.gds_path` verbatim for a `source: "generator_report"` one. Present for both block kinds: a composition is a *snapshot* of inputs that keep moving under it, so the report says what it was built from rather than leaving a consumer to re-derive it from the request. |
| `source_digest` | string \| null | A `"sha256:<hex>"` digest of `source_path`'s **decoded geometry** (#2065), or `null` when it cannot be computed (the stream moved or became unreadable between resolve time and report time, or no `klayout` engine is importable — never a fabricated value, matching the `provenance` block's own convention). Deliberately **not** a raw-byte file hash: re-writing geometrically identical output produces different bytes every time (the GDS `BGNLIB`/`BGNSTR` records carry the write time, and element order within a cell follows whatever order the writer emitted), so a byte hash reports drift on every input re-run and cannot distinguish a re-write from a real change. This digest covers the database unit, every cell (sorted by name), and within each cell every shape (keyed by layer/datatype) and every child-cell instance (keyed by the placed cell's *name*, with a regular array's two axes sorted), each rendered canonically and then sorted — so two streams holding the same geometry hash identically regardless of timestamps, element order, cell-table indices, or container format (GDS vs OASIS), while any real geometry or hierarchy change shows up as a different digest. Equality therefore answers "is this composition still built from what its inputs publish today?" without re-deriving geometry. Two blocks read out of the same stream report the same digest (it pins the stream, not the one cell). To recompute it from a committed input — the reason the field is recorded at all — run `klt stats --geometry-digest --format json <source_path> \| jq -r .geometry_digest`: `geometry_digest` ([`stats.md`](stats.md) → "Geometry digest") is this same decoded-geometry digest over the stream, so that command reproduces `source_digest` exactly, while a raw-byte digest (`sha256sum <source_path>`) never will. For comparing the one copied *cell* across streams (rather than the whole stream this digest pins), use [`klt cell-hash --cell NAME LAYOUT`](cell-hash.md) — a cell-scoped digest of the named cell and its descendants, whose value differs from `source_digest` even for a one-cell stream. |
| `offset_um` | object | `{x, y}` — the translation applied to place this block. Under `"row"`, the first block always has `offset_um: {x: 0.0, y: 0.0}`; every subsequent block is translated along `x` only (row placement never translates `y`) so its bbox sits exactly `placement.spacing_um` past the previous (already translated) block's right edge — regardless of that block's own `bbox_um.x0` (which need not be `0`; a guard-ringed block's bbox can extend to negative coordinates). Under `"explicit"` (#321), `offset_um` is exactly the request's own `placement.origins_um[id]`, verbatim — a block's own `bbox_um` plays no role in computing it (an explicit origin translates a block's bbox by that amount; it does not force the bbox's own `(x0, y0)` corner to land exactly on the declared origin unless that block's own `bbox_um.x0`/`y0` is already `0`). Under `"array"` (#1053), `offset_um` is exactly `placement.origin_um` (the base, row-0/col-0 tile) — every *other* tile's own position is implied by `rows`/`cols`/`row_pitch_um`/`col_pitch_um` rather than reported as a separate `blocks[]` entry (there is still exactly one `blocks[]` entry for an `"array"`-placed block, echoing this base tile). Under `"compact"` (#8880), the offset places the enclosing grid box at its column position. Replaying the reported values as `"explicit"` `origins_um` reproduces the placement exactly. |
| `bbox_um` | object | Compose places the block's [declared envelope](#a-declared-bbox_um-is-trusted-not-verified-1679) without measuring the written GDS, so this box can understate the block's drawn extent. The starting box is `generator_report.bbox_um` or `cell.bbox_um` (read from the source cell if omitted). Compose applies `orientation` about the block's local origin, then adds `offset_um`. Under **`"array"`** (#1053), `bbox_um` is the union bounding box of *every* placed tile (all `rows * cols` instances), matching the top-level `bbox_um` field above when this is the only block in the request. For the whole output's measured extent, run [`klt cells <gds_path> --top --format json`](cells.md) and read the top cell's `Cell.dbbox()` from `cells[].bbox_um`, whose `{left, bottom, right, top}` fields correspond to Compose's `{x0, y0, x1, y1}`, respectively. [`klt layout-metrics`](layout-metrics.md) reports aggregate counts. |
| `orientation` | string | Echo of the request's `blocks[].orientation` (#1166), `"none"` when omitted. |
| `placed_cell_name` | string | The sub-cell name actually written to the composed GDS (#4246): the request's `blocks[].placed_cell_name` (after any `$n` collision suffix), or `"<id>__<cell_name>"` when omitted. |
| `abuts[]` | array\<string\> | Echo of the request's `blocks[].abuts` (#2638), sorted; `[]` when omitted. An accepted clearance advisory must stay visible in the report, not only in the request that declared it — a reviewer reading the response alone can see which pairs were consciously exempted and cross-check them against the `drc_hints.notes[]` entries. |

### Semantics and guarantees

Same guarantees as `klt gen` itself and the spike's proposed contract
(section 2, "Semantics and guarantees"): the contract is engine-neutral
(nothing names `pya`/`klayout.db` in the JSON shape), routing-layer resolution
goes through the one per-PDK role-layer table every generator already uses (a
`routing.layer_role`, never a raw `{layer, datatype}`), `drc_hints` is advisory
not authoritative, PDK resolution goes through the one resolver, and the
envelope is additive — new fields may be added without a schema/`schema_version`
bump; renaming, removing, or retyping an existing field requires one.

**One new guarantee specific to composition:** a block's `bbox_um`/`ports[]`
are consumed exactly as its own `generator_report` reported them — this
command never re-derives a block's placement math from its GDS stream (see
"Engine" above). A `blocks[].cell` entry (#1189) is the one narrow, opt-in
exception: when — and only when — it declares no `bbox_um` of its own, that
one value is read from the stream's own cell. There is no report to consume
for a cell no `klt` verb generated, and requiring the caller to transcribe one
by hand is exactly the gap #1189 filed. A `generator_report` block's `bbox_um`
is still never read from its stream.

## Text format

The default `text` format prints a short summary. It is intended for human
eyes and its exact layout is **not** part of the contract — parse the JSON
instead.

```
$ klt gen-compose request.json
cell_name: ota_top_0
gds_path: ota_top_0.gds
pdk: sky130A (open_pdks 0fe599b)
dbu_um: 0.001
bbox_um: (-0.92, -0.92) - (14.2, 2.16)

blocks:
  diffpair (diff_pair)  offset=(0.0, 0.0)  bbox=(-0.92, -0.92) - (3.56, 2.16)
  mirror (diff_pair)  offset=(5.48, 0.0)  bbox=(4.56, -0.92) - (9.04, 2.16)
  tail (mos_array)  offset=(11.56, 0.0)  bbox=(10.04, 0.0) - (14.2, 0.42)

nets:
  VOUT  routed  length=3.2um
  VDD  routed  length=8.76um  (2 legs)

layer_suggestions:
  status: resolved
  suggested: VDD -> metal3

matched_groups:
  diff_pair:pair:2  (diffpair)
```

(`layer_suggestions:` prints only when the request set
`routing.suggest_layers`; a failing search lists `closest trial (partial):`
lines for the partial mapping when it has one, then `unresolved in closest
trial:` lines and a `note:`, instead of `suggested:` ones.)

(`well_taps:` prints only when a routed endpoint sits on the PDK's well
layer: `applied:` lines for the ties drawn, `suggested:` lines for the
request to replay, and `not drawn:` lines for a requested tie with no legal
site.)

## Exit codes and errors

| Exit code | Meaning |
| --------- | ------- |
| `0` | Every block placed and every net routed; `gds_path` was written and the report above is on stdout. |
| `1` | Application error — unresolvable PDK, an unrecognised `pdk` key (anything other than `variant`/`root`), an unrecognised `options` key (anything other than `cell_name`/`output`/`boundary`/`check_placement`/`compact`/`_comment`; before anything is written, #12004), malformed request (missing/invalid `blocks[]`, an unsupported `blocks[].orientation` value (#1166), a `blocks[].abuts` entry that is not an array of non-empty strings, names this block's own `id`, or names an `id` the request never declares (#2638), `placement.order` not matching `blocks[]`, negative `spacing_um`, a missing/mismatched/non-numeric `placement.origins_um` when `strategy: "explicit"` (#321), more than one `blocks[]` entry or a missing/non-positive `rows`/`cols`/`row_pitch_um`/`col_pitch_um`/non-numeric `origin_um` when `strategy: "array"` (#1053), a missing/invalid `routing.layer_role`/`routing.width_um` when `connectivity[]` is non-empty, or a malformed `routing.suggest_layers`/`routing.suggest_layers_budget` or suggestion-mode misuse (#1962 — see that section's error list)), a malformed `connectivity[].well_taps` (not an array of `{block, port}` objects, naming a port that is not one of that net's own pins, an endpoint named twice, or a pin not drawn on the well layer), a PDK whose extraction deck defines no well tie, or a `routing.landing_pad_size_um` below the well-tap floor (#8879), an unsupported `placement.strategy`, a `connectivity[]` or `pins[]` entry referencing a nonexistent block `id`/port, a `pins[]` entry naming a `(block, port)` already used by a `connectivity[]` net, an infeasible `pins[].request` (distinct `error.code`s, see "Requested port coordinates" #3971), a block's `generator_report`/GDS could not be read, the `options.output` directory does not exist, `options.output` selecting KLayout's Magic writer (`.mag`, `.MAG`, `.mag.gz`; before anything is written, issue #10753), `options.output` naming the stream of a block (before anything is written, issue #10962), or — only with `options.check_placement: true` (#6942) — a failed placement gate: a positive-area pairwise footprint intersection or a measured footprint that outgrew its own declaration (see "Opt-in placement gate (`options.check_placement`, #6942)" below), refused before any routing is drawn or the output is written. |
| `2` | Usage error — missing `<request.json>` argument, or a bad `--format` value (from argparse). |
| `3` | **Partial success** — every block placed, but `unrouted_nets[]` is non-empty (a net could not be routed). The full success payload above is still on stdout, mirroring `klt drc`'s own `3` for "ran clean but found violations" (spike section 2, "Proposed exit codes"). |

**Gate on the payload (e.g. `unrouted_nets[]`), not the exit code.** These
codes are additive — a future release may add a new one above `3` — and the
exit code is only a shortcut derived from the payload's own fields, which
are authoritative. See
[`docs/json-contract.md`](../json-contract.md#exit-codes)'s "Exit codes"
section.

On error, a concise message is written to **stderr** and nothing is written
to stdout (and no GDS/OASIS file is written). No Python traceback is
printed.

- `--format text` (default): a plain-text line prefixed `klt gen-compose:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "gen-compose", "message": "request.connectivity[0] (net 'VOUT') references unknown port 'NOPE' on block 'diffpair' -- available: Q1_1_D, Q1_1_G, Q1_1_S, ..." } }
  ```

## Explicit placement (a two-dimensional floorplan, #321)

`"row"` can only express a single left-to-right strip at one uniform
`spacing_um`. `"explicit"` instead lets the caller declare each block's own
`(x, y)` origin, so an arrangement like an L-shape — or any other
two-dimensional floorplan with per-pair separation — can be composed and
DRC'd as one thing, with a usable `bbox_um` reflecting the actual arrangement
rather than a wide, mostly-empty row:

```json
{
  "pdk": { "variant": "sky130A" },
  "blocks": [
    { "id": "diffpair", "generator_report": "diffpair.json" },
    { "id": "mirror", "generator_report": "mirror.json" },
    { "id": "tail", "generator_report": "tail.json" }
  ],
  "placement": {
    "strategy": "explicit",
    "order": ["diffpair", "mirror", "tail"],
    "origins_um": {
      "diffpair": { "x": 0.0, "y": 0.0 },
      "mirror": { "x": 0.0, "y": 40.0 },
      "tail": { "x": 60.0, "y": 20.0 }
    }
  },
  "options": { "cell_name": "floorplan_0", "output": "floorplan_0.gds" }
}
```

`diffpair` and `mirror` share an `x` (stacked along `y`); `tail` sits to the
east at a third `y`. `connectivity[]` and `pins[]` work identically to
`"row"` — `route_two_pin`/`manhattan_backbone` resolve each port's own
composed-frame position (`x_um`/`y_um` plus its block's `offset_um`) and
route generically against `(x, y)`, with no assumption that ports differ
only along `x`; a net between two blocks placed at different `y` (not just
different `x`) routes through a **vertical** jog exactly the same way a
row-placed net routes through a horizontal one.

One thing `"explicit"` deliberately does not add (see "Scope" above):
`gen-compose` performs no overlap check of its own — a caller
that declares two blocks at overlapping origins gets a composed GDS with
overlapping geometry and no error from this command. `klt drc` is the
authority for illegal *shapes* on the composed output, but it is not a
complete backstop for placement mistakes: two same-layer shapes placed with
zero clearance merge into one polygon, which is not a spacing violation by
any rule (there is no gap left to measure once they're unioned), so `klt
drc` reports 0 violations on exactly the case that matters most — a block
placed flush against a neighbour's edge. That kind of short only otherwise
surfaces later, downstream, via `klt extract`'s `merged_net_labels`
diagnostic.

To close that gap without turning `"explicit"` placement into a hard
validator, `gen-compose` adds one advisory check (#692): for every ordered
pair of distinct blocks `(A, B)` where `A`'s own `generator_report` declares a
positive clearance from foreign geometry
(`drc_hints.foreign_clearance_um`, falling back to
`drc_hints.min_spacing_um` — see "Which hint the advisory reads" below), the
actual placed clearance between `A` and `B` is compared against it. If the
clearance is smaller, the response's top-level `warnings[]` gets one entry
naming both blocks, the hint field and value it breached, and the clearance
actually found — composition still succeeds (this never raises, and never
blocks output), so existing overlapping-origin requests keep working exactly
as before:

```json
{
  "warnings": [
    "block 'core' is placed 0.00um from block 'ring' (strategy: explicit), closer than ring's own declared drc_hints.min_spacing_um of 1.00um"
  ]
}
```

This warning is scoped to `strategy: "explicit"` only — `"row"` placement's
own uniform `spacing_um` does not have the same "silently flush against a
declared-hint neighbour" trap, so it gains no new warnings. It is also only
as good as the input: a block whose `generator_report` doesn't report a
`drc_hints.min_spacing_um` (or reports `0`) triggers nothing, so this is a
courtesy for generators (like `guard_ring`) that do report one, not a
general-purpose spacing check.

#### Which hint the advisory reads, and the two legitimate violations (#2638)

A full-custom composition has two reasons to place blocks closer than a
declared minimum **on purpose**. Neither is the mistake this advisory exists
to surface, and before #2638 neither could be expressed — so the warning fired
routinely on correct placements, which is how a consumer learns to ignore the
whole class. Each now has its own mechanism:

**1. An intra-array pitch is not a keep-out radius.** A generator that takes
an inter-unit `spacing_um` ([`klt gen cap_array`](gen.md), `res_array`)
reports the pitch it actually drew as its `drc_hints.min_spacing_um` — and a
caller may deliberately widen that pitch far past any DRC rule (`num: 2` with
a 20µm `spacing_um` is a caller opening a 20µm span for *other* blocks to sit
in). Read as a keep-out radius, it warns about every block placed inside the
very span the pitch was chosen to create. Those generators therefore also
report **`drc_hints.foreign_clearance_um`** — the clearance the block needs
from *unrelated* geometry, bounded by real rules (the family's own spacing
floor, under the generic same-layer margin) rather than by the caller's pitch.
This advisory prefers it, and falls back to `min_spacing_um` for any report
that does not declare one: every pre-#2638 report, every hand-written one, and
every generator whose `min_spacing_um` already *is* a genuine clearance
(`guard_ring`'s enclosure, `mos_array`'s same-layer margin). The warning
string names whichever field it compared against, so the number a caller is
told to clear is always traceable to a field in the block's own report.

**2. An intentional abutment is declared in the request.** A hand-drawn cell
carrying the contacts that reach a generated device's own pads has to sit at
exactly `0.00µm` from it; a block dropped *between* two array units overlaps
that array's own union `bbox_um`, so no hint value can distinguish it from a
mistake either. Declare the pair with **`blocks[].abuts`** and the advisory
skips it:

```json
{
  "blocks": [
    { "id": "caps", "generator_report": "caps.json" },
    { "id": "contacts", "generator_report": "contacts.json", "abuts": ["caps"] }
  ]
}
```

The suppression is scoped to the declared pair (every other pair is still
checked), symmetric (either side may declare it), and **not silent** — each
suppressed pair lands in `drc_hints.notes[]` and the declaration is echoed as
`blocks[].abuts` in the response. Declaring it in the *request* is the point:
the acceptance is reviewable where the placement was made, rather than being
applied downstream by a consumer filtering `warnings[]` on a string match.

Together these make `warnings[]` gateable again: a composition whose
placements are all either clear or declared reports an **empty** `warnings[]`,
so a downstream flow can assert that rather than asserting a warning count.
An undeclared placement inside a block's real foreign clearance still warns,
exactly as #692 intended — and `klt drc` remains the authority on rule
compliance either way. Suppressing the advisory changes nothing about the
geometry written, and nothing about what DRC reports on it.

### A declared `bbox_um` is trusted, not verified (#1679)

Every check above — including the clearance advisory just described —
compares **declared** `bbox_um` values. For a `blocks[].generator_report`
entry, `bbox_um` is whatever that report says (`_parse_blocks` never reads
the block's own stream to confirm it); only a `blocks[].cell` entry with no
`bbox_um` of its own falls back to reading the stream's real
`kdb.Cell.dbbox()`. A `generator_report` whose declared `bbox_um` understates
the block's real drawn extent — for example a `klt place-and-route`-produced
macro whose guard ring, seal ring, or redistribution layer extends past the
bbox its own report happened to declare — can silently corrupt a composition
even when every declared-bbox-based check above finds nothing wrong: a second
block placed just outside the *declared* bbox, but still inside the *real*
one, physically overlaps the first block's undeclared excess geometry. `klt
drc` reports this clean (the merged shapes are not an illegal shape by any
spacing rule); the corruption only otherwise surfaces later as a spurious
`klt extract` `merged_net_labels` entry joining two of the macro's own
unrelated nets — even though extracting the same, unmodified macro GDS
directly (no composition) is clean.

`gen-compose` closes most of this gap with a second advisory check,
independent of (and broader than) the declared-bbox clearance check above:
for every block whose real, stream-read placed bbox is **not** contained in
its own declared `bbox_um` (beyond a small dbu-quantization tolerance), it
reads that block's real per-layer drawn geometry and every other block's
real per-layer drawn geometry, and checks for an actual shape overlap on any
layer they share. A confirmed overlap adds one `warnings[]` entry naming both
blocks and the shared layer:

```json
{
  "warnings": [
    "block 'macro' draws real geometry on layer 67/20 that extends past its own declared bbox_um (0.000, 0.000)-(2.000, 2.000) -- that excess geometry overlaps block 'blockb' there. `klt drc` will not flag this (a zero-clearance same-layer merge is not an illegal shape by any spacing rule), but `klt extract` will report a spurious merged_net_labels short once the composed output is extracted"
  ]
}
```

Like every other geometry check in this module, this never raises and never
blocks composition — it applies to `"row"`, `"compact"` and `"explicit"` placement alike
(both place from the same, potentially-inaccurate declared `bbox_um`;
`"array"` never triggers it in practice, since it always resolves to exactly
one `blocks[]` entry, so there is no second block to overlap). It costs
nothing when every block's declared `bbox_um` already matches its own real
geometry (the common case for a `klt gen`-produced block, whose own report is
derived from the same geometry it just drew) — the expensive per-layer
geometry read only runs for a block whose declared and real bboxes disagree
in the first place. If your composition includes a block from a tool this
repository does not control (e.g. a `klt place-and-route` macro, or any
externally-produced `generator_report`), treat this warning as a signal that
the block's own `bbox_um` needs correcting at the source, not merely that the
two blocks named here should be moved apart — the same undeclared excess
geometry can overlap a *different* neighbour the next time placement changes.

### Opt-in placement gate (`options.check_placement`, #6942)

Every check above is advisory by stated philosophy: a caller-declared
overlap is legal input, and `klt drc` remains the rule-compliance authority
on the composed output. The cost of that stance is the failure shape this
gate exists for: a block whose generator outgrew its declared footprint (an
added enclosure overhang, a reworked trunk — any legitimate geometry change)
composes without a word, and the resulting positive-area pairwise overlap
only surfaces *hours* later as N chip-level DRC/extract/LVS findings
attributed to blocks that are each clean standalone, with no pointer back to
placement.

`"options": {"check_placement": true}` opts into the hard counterpart. With
the option on, compose refuses the request (application error, exit 1 —
before any routing is drawn and before `options.output` is created or
replaced) on either rule, both implemented by
`klayout_tools.gen_compose.check_placement_overlap`:

1. **Pairwise declared-footprint intersection** — any two distinct blocks
   whose declared placed footprints intersect with positive width *and*
   height. The error names both ids and the intersection rectangle in the
   composed coordinate frame, in µm. When measured footprints differ, the
   error lists each changed edge. Positive deltas extend outward and negative
   deltas move inward. Edge and corner
   contact passes (zero width or height is not a positive-area overlap), so
   flows that abut by design are not penalized. A `blocks[].abuts`
   declaration can suppress the clearance *advisory* above — it can never
   exempt a positive-area intersection here.
2. **Footprint growth** — a block whose real, stream-measured placed
   footprint extends past its own declared `bbox_um` beyond the containment
   tolerance (#1679's check, hardened from warning to opt-in failure) fails
   even with no other block anywhere near. The error names the block, the
   declared and measured rectangles, and which sides grew by how much; a
   declaration that encloses the geometry passes. Under
   `strategy: "array"`, the growth rule compares the base tile's measured
   footprint against *that tile's* declaration — the array union describes
   the whole placement and can hide the growth of one tile.

For example, two blocks whose declared footprints overlap from (9, 2) to
(10, 5):

```json
{ "schema_version": 1, "error": { "command": "gen-compose", "message": "options.check_placement failed: blocks 'a' and 'b' overlap: declared footprints intersect over (9.000, 2.000)-(10.000, 5.000) um" } }
```

The option is off by default and changes nothing when off — every advisory
above keeps its exact behavior, and a caller-declared overlap remains legal
input.

**Hand-rolled merges.** The same gate is a plain library function, so a
merge script this command cannot express today (PDK library cells,
cross-repo blocks, bespoke generator output — see the `Layout.read()` /
`Cell.copy_tree()` / `CellInstArray` recipe above) can run the identical
check as a preflight, with no request document, PDK, or second CLI:

```python
from klayout_tools.gen_compose import check_placement_overlap

failures = check_placement_overlap(
    # declared placed footprints, um, in the merged frame
    {
        "analog": {"x0": 0.0, "y0": 0.0, "x1": 210.0, "y1": 180.0},
        "digital": {"x0": 205.0, "y0": 0.0, "x1": 900.0, "y1": 180.0},
    },
    # optional: real measured footprints (e.g. kdb.Cell.dbbox() per
    # placed source), same frame -- omit a block you did not measure
)
if failures:
    raise SystemExit("; ".join(failures))
```

The function returns a list of failure strings (empty when the placement
passes) and raises `ValueError` on a malformed box or a measured footprint
for an id with no declared entry — merge it into your own error path.

## Array placement (a repeated-block regular tiling, #1053)

`"row"` and `"explicit"` both place a distinct block once each. Neither
expresses a **two-dimensional regular array of one repeated block** — the
placement pattern behind any row/column-tiled structure (a matched-device
array, a memory bitcell array, a pad ring, anything built from one cell
repeated on a uniform X/Y pitch). Composing an `R` rows x `C` columns tiling
of one block via `"explicit"` would mean emitting `R*C` individual placement
entries, each carrying its own duplicated origin, even though the whole
placement is fully described by four numbers (a base origin, a row pitch, a
column pitch, and the row/column counts) plus the one block reference
repeated at every position.

`"array"` takes exactly that shape — mirroring `klayout.db.CellInstArray`'s
own row-vector/column-vector/row-count/column-count parameterization — and
composes it as a **single hierarchical instance** rather than `rows * cols`
flattened placements:

```json
{
  "pdk": { "variant": "sky130A" },
  "blocks": [
    { "id": "bitcell", "generator_report": "bitcell.json" }
  ],
  "placement": {
    "strategy": "array",
    "order": ["bitcell"],
    "rows": 16,
    "cols": 8,
    "row_pitch_um": 5.0,
    "col_pitch_um": 3.0,
    "origin_um": { "x": 0.0, "y": 0.0 }
  },
  "options": { "cell_name": "bitcell_array_0", "output": "bitcell_array_0.gds" }
}
```

The response's `blocks[]` still has exactly one entry (echoing the single
`blocks[]`/`order` id an `"array"` request takes): `offset_um` is the base
(row 0, col 0) tile's own origin (`placement.origin_um`, verbatim), and
`bbox_um` is the union bounding box of **every** placed tile — `cols` steps
of `col_pitch_um` along `+x` and `rows` steps of `row_pitch_um` along `+y`
from `origin_um`, not just the base tile's own bbox. The composed GDS's top
cell gets exactly one `kdb.CellInstArray` instance for `bitcell` covering all
128 (`16 * 8`) tiles, confirmed by inspecting `layout.cell(cell_name).each_inst()`'s
own count (`== 1`) rather than only the rendered geometry — a flattened
`rows * cols`-insert implementation could look visually identical while
failing this requirement.

Two things `"array"` deliberately does not do (see "Scope" above):
- **Only one block.** `blocks[]`/`placement.order` must have exactly one
  entry — a caller composing several distinct blocks alongside a repeated
  array needs a separate `gen-compose` request per block (or a follow-on
  request that reads this one's own `gds_path` as an input, once that
  composition-of-compositions capability exists).
- **No per-tile orientation override.** The one `blocks[]` entry's own
  `orientation` (#1166) applies uniformly to every tile — there is no
  per-tile mirroring (e.g. alternating flipped rows/columns, a common
  "stitched" layout style, is not expressible this way).
- **No per-tile `connectivity[]`/`pins[]` shorthand.** `connectivity[]` and
  `pins[]` still address the array-placed block by its one `blocks[].id`, so
  they can only reach the **base** (row 0, col 0) tile's own ports — there is
  no request-level way to wire a shared net (e.g. power, a shared control
  signal) to every tile in the array. This is a deliberate, documented gap:
  a first-class "route this net to every instance in the grid" shorthand is
  a separate follow-on question `"array"` placement does not need to answer
  to be useful on its own (a caller with a fully regular tiling still saves
  the `O(rows * cols)` request-size cost `"explicit"` would otherwise impose,
  even before grid-aware routing exists).

## Compact placement (mixed-size blocks stacked into columns, #8880)

`"row"` puts every block in one strip, so a set of mixed-size macros occupies
a wide, mostly-empty outline: two 60 x 36 µm blocks beside an 80 µm-tall one
span 168 x 80 µm, although the short pair fits in a single column beside the
tall block in 104 x 80 µm. `"explicit"` reaches that outline, but only once
the caller has worked out every origin by hand. `"compact"` derives those
origins from the footprints alone:

```json
{
  "pdk": { "variant": "sky130A" },
  "blocks": [
    { "id": "A", "cell": { "gds_path": "mixed.gds", "cell_name": "A", "ports": [] } },
    { "id": "B", "cell": { "gds_path": "mixed.gds", "cell_name": "B", "ports": [] } },
    { "id": "T", "cell": { "gds_path": "mixed.gds", "cell_name": "T", "ports": [] } }
  ],
  "placement": { "strategy": "compact", "order": ["A", "B", "T"], "spacing_um": 4.0 },
  "options": { "cell_name": "mixed_0", "output": "mixed_0.gds" }
}
```

Compact placement works on the composed GDS grid (see `dbu_um`). It rounds
the requested gap up to whole database units and rounds each oriented
footprint out to the grid lines enclosing its declared `bbox_um`. For
example, a 0.0004 µm gap on a 0.001 µm grid reserves one database unit.
For a library cell with no declared `bbox_um`, placement and the strict check
measure the cell hierarchy on the output grid. Rotated geometry can have
different bounding edges on its source grid. Compact placement assigns the
resulting boxes in the declared order.

1. The tallest footprint in the request is the **column height**.
2. In `order`, each block goes to the **first column with vertical room** for
   it — the room already used, plus the rounded gap, plus its own height has to
   fit — and a new column is opened only when no column has room. Every block
   fits a column of its own, so there are never more columns than blocks.
3. Within a column, footprints are stacked from `y = 0` with the rounded gap
   between them. Columns start at `x = 0` and are spaced by the
   widest footprint of the preceding column plus that gap. Every
   footprint in a column is left-aligned on it.

For A (60 x 36 µm), B (60 x 36 µm) and T (40 x 80 µm) at `spacing_um: 4`, A
and B need 76 µm of the 80 µm column and T opens a second one: the lower-left
corners of A's, B's and T's `bbox_um` land at `(0, 0)`, `(0, 40)` and
`(64, 0)`, and the top-level `bbox_um` reports 104 x 80 µm. Reordering
changes the arrangement, never the footprints: `["T", "B", "A"]` puts T's
40 µm column first and the A/B column at `x = 44`, and `["A", "T", "B"]`
still fits 104 x 80 µm because B returns to the first column, which has room
left under A.

The translation for each block is the target corner minus its enclosing
box's local lower-left corner, both in integer database units. This also
places library cells with a nonzero local origin under each supported
orientation. The reported `offset_um` expresses that same translation in
micrometres for GDS, routing, and explicit replay.

What a caller can rely on:

- **Deterministic.** The same request always yields the same per-id
  `offset_um` and placed `bbox_um`.
- **Clearance.** Any two footprints are at least `spacing_um` apart on one
  axis; at `spacing_um: 0` they may touch edge to edge, which the placement
  gate accepts. When a net is routed, `drc_hints.min_spacing_um` reports
  the grid-rounded gap. For example, a 1.0004 µm request on a 0.001 µm
  grid yields a 1.001 µm gap.
- **Replayable.** Feeding the reported `blocks[].offset_um` back as
  `"explicit"` `placement.origins_um`, with the same orientations, reproduces
  the placed boxes, the written instance transforms and the routed endpoints
  exactly — the way to read a compact placement back, verify it and hand it
  to routing.
- **Not a packing guarantee.** This is a first-fit heuristic, not a
  minimum-area result: nothing rotates a block, and the outline follows from
  the footprints rather than from a caller-specified target.
  `placement.origins_um`/`placement.target_bbox_um` are not read under
  `"compact"`; to override a placement by hand, replay it as `"explicit"`.

## Block orientation (mirror/rotate, #1166)

Every `blocks[]` entry accepts an optional `orientation` field
(`"none"` (default), `"mirror_x"`, `"mirror_y"`, `"rotate_90"`,
`"rotate_180"`, or `"rotate_270"`), applied
about that block's own local origin *before* placement translates it —
orthogonal to (composes with) every `placement.strategy` above, since it is
a per-block attribute, not a placement-strategy one.

**Why this exists**: placement alone (translation only) cannot
make two same-facing ports face each other, or put a cell drawn for one die
edge onto a perpendicular one. A minimal two-device "CMOS
inverter" (one `mos_array` standing in for an nfet, one for a pfet, side by
side) is the canonical case: `mos_array` always reports its source on the
left edge (`180deg`) and its drain on the right edge (`0deg`) of its own
local frame (see [`gen.md`](gen.md)'s `mos_array` section). Two such blocks
placed in a row therefore have their drains on the *same* absolute side —
the second block's drain faces away from the first, on its own far edge —
so wiring them together (`connectivity[]`'s shared `VOUT` net) forces the
backbone to cross straight through the second block's own interior, which
`route_two_pin`'s obstacle-overlap check (check 5) rejects outright. This was
root cause #1 of #1164's friction report: "if [a CMOS inverter] cannot
route, nothing larger can."

`orientation: "mirror_x"` on the second block fixes exactly this: it moves
that block's own drain from its right edge to its left edge (and flips its
reported `direction_deg` from `0` to `180`), so the two drains now sit
directly across the row's `spacing_um` channel, facing each other — the net
routes as a plain straight backbone, no waypoints needed.

```json
{
  "blocks": [
    { "id": "n", "generator_report": "nfet.json" },
    { "id": "p", "generator_report": "pfet.json", "orientation": "mirror_x" }
  ],
  "placement": { "strategy": "row", "order": ["n", "p"], "spacing_um": 1.0 },
  "connectivity": [
    { "net": "VOUT", "pins": [{ "block": "n", "port": "U0_D" }, { "block": "p", "port": "U0_D" }] }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 },
  "options": { "cell_name": "inverter_0", "output": "inverter_0.gds" }
}
```

**Transform semantics** (about the block's own local `(0, 0)`, matching
`klayout.db.Trans`'s own mirror-then-rotate-then-translate composition —
verified 1:1 against it in the test suite):

| `orientation` | Point transform `(x, y) ->` | Direction remap (`direction_deg`) |
| --- | --- | --- |
| `"none"` (default) | `(x, y)` — unchanged | unchanged |
| `"mirror_x"` | `(-x, y)` — horizontal flip (left-right) | `0 <-> 180`, `90`/`270` unchanged |
| `"mirror_y"` | `(x, -y)` — vertical flip (top-bottom) | `90 <-> 270`, `0`/`180` unchanged |
| `"rotate_90"` | `(-y, x)` — quarter turn counterclockwise | `+90` (mod 360) |
| `"rotate_180"` | `(-x, -y)` | `0 <-> 180`, `90 <-> 270` |
| `"rotate_270"` | `(y, -x)` — quarter turn clockwise | `+270` (mod 360) |

Applied consistently everywhere a block's own geometry is consumed, so a
block's reported metadata never disagrees with what is actually drawn:

- **`bbox_um`** (both the response's per-block `bbox_um` and every placement
  strategy's own internal bbox math) — mirrored/rotated, then translated by
  `offset_um`. `"rotate_90"` and `"rotate_270"` swap width and height; the
  other values preserve them. Every placement strategy lays blocks out from
  these turned extents.
- **`ports[]`** — each port's `x_um`/`y_um` and `direction_deg` are
  transformed identically, so `connectivity[]`/`pins[]` routing, ring-opening
  detection, and stub-widen all see an already-correct, already-oriented
  port. `navigable_regions` and the composed-frame fields of `derived_ports`
  are transformed the same way. A quarter turn also swaps a label-derived
  port's `via_array` `rows`/`cols`, so the cuts stay along the metal they were
  fitted to.
- **Guard/collector rings** — port names never change, so a turned block's
  `TAP_E`/`GAP_E` is on its top (`"rotate_90"`) or bottom (`"rotate_270"`).
  The ring checks judge a turned ring on its placed sides: an unroutable
  reason names the placed side, while the `params.ring_gap_side` it suggests
  is in the generator's own frame.
- **Drawn GDS geometry** — the actual sub-cell instance
  `_write_composed_gds` inserts (via `kdb.Trans(rot, mirrx, x, y)`) and the
  obstacle geometry `read_block_layer_geometry` reads back for the self-net
  drawn-metal check (#453/#469) both apply the identical transform, so a
  self-net's pad-crossing checks stay correct for a mirrored or rotated block
  too. The instance refers to the block's own cell definition; no rotated or
  flattened copy is written. [`klt route`](route.md) does not route to
  `"rotate_90"`/`"rotate_270"` instances.

**What orientation does not do**: it never changes a port's *identity* (its
name, `width_um`/contact size, or which layer it is on) — only its position
and facing direction. It composes with `"explicit"` placement's own
`offset_um` (mirror first, about the block's local origin, then translate by
the declared origin — never the other way around) and with `"array"`
placement (the one array-placed block's orientation applies uniformly to
every tile, matching `kdb.CellInstArray`'s own semantics — its `a`/`b` step
vectors are added in the *parent* frame, after the instance's own
rotation/mirror). An unrecognised `orientation` value is an application
error (exit 1).

## Hierarchical composition and library cells (#1189)

Before #1189, `blocks[].generator_report` was the only way to name a block's
geometry, and it required a `generator` field — so the only cells this command
could consume were the ones `klt gen` (or `klt draw`, #1059) had produced.
Two cells a caller plainly wants to place fell outside that: **this command's
own output** (no `generator`, no `ports[]`, so composition could not nest) and
**a cell out of the PDK's own library** (no report at all). Both were reachable
only by hand-forging a report object with a fake `generator` — and, for a
library cell, by re-keying `klt cells`' `{left, bottom, right, top}` bbox into
this command's `{x0, y0, x1, y1}` — with nowhere to put ports, so nothing about
such a block could participate in `connectivity[]`/`pins[]`.

**Which provenance each block form requires.** A `blocks[]` entry declares
exactly one source of geometry, and the two forms differ precisely in what the
block must have come from:

| Block form | Provenance required |
|---|---|
| `blocks[].generator_report` | A report a `klt` verb produced (`klt gen`, `klt draw`, or a previous `klt gen-compose` run) — its `generator` field is required, and its `bbox_um`/`ports[]` are taken verbatim. |
| `blocks[].cell` | **None. No `klt gen` `generator_report` is required, or accepted, for this form** — `{gds_path, cell_name}` is the block's whole identity. Any cell in any readable stream qualifies: a PDK-shipped library cell, a cross-repo block, a hand-authored `klayout.db` output. `bbox_um` is read from the cell itself unless declared; `ports[]` are declared by the caller (or omitted, for a block that is placed but not wired). |

Declaring both forms on one block is an application error (exit 1), as is
declaring neither.

### Nesting a composition into a further composition

A `klt gen-compose` response now reports `generator: "gen-compose"` and a
`ports[]` promoted from its own `pins[]`, in the composed coordinate frame. So
the response feeds straight back in, unmodified:

```bash
# Level 1: compose two devices and promote the outer terminals to pins.
klt gen-compose stage.json --format json > stage.json.out
```

```json
{
  "blocks": [
    { "id": "r1", "generator_report": "r1.json" },
    { "id": "r2", "generator_report": "r2.json" }
  ],
  "placement": { "strategy": "row", "order": ["r1", "r2"], "spacing_um": 2.0 },
  "connectivity": [
    { "net": "MID", "pins": [{ "block": "r1", "port": "P2" },
                             { "block": "r2", "port": "P1" }] }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 },
  "pins": [
    { "net": "IN", "block": "r1", "port": "P1" },
    { "net": "OUT", "block": "r2", "port": "P2" }
  ],
  "options": { "cell_name": "stage_0", "output": "stage_0.gds" }
}
```

`stage.json.out` now carries `ports[]` entries named `IN` and `OUT`. Level 2
places that whole composed cell as one block and wires `OUT` onward — the
promoted name is what `connectivity[].pins[].port` addresses:

```json
{
  "blocks": [
    { "id": "stage", "generator_report": "stage.json.out" },
    { "id": "load", "generator_report": "load.json" }
  ],
  "placement": { "strategy": "row", "order": ["stage", "load"], "spacing_um": 2.0 },
  "connectivity": [
    { "net": "CHAIN", "pins": [{ "block": "stage", "port": "OUT" },
                               { "block": "load", "port": "P1" }] }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 },
  "options": { "cell_name": "chain_0", "output": "chain_0.gds" }
}
```

The nested cell is placed **whole** — its own `bbox_um` (union of its
sub-blocks plus routing) is what the parent's placement math uses, and its
hierarchy is preserved in the output (the parent's top cell instantiates
`stage__stage_0`, which still contains the child's own `r1__…`/`r2__…`
sub-cells). Promotion is transitive: the parent may name a promoted port in
its *own* `pins[]` to re-promote it a level further up.

Only `pins[]` entries are promoted. That is deliberate: `pins[]` already means
"this port is a top-level pin of the composed cell", so it is the caller's own
declaration of the module's interface. Auto-promoting every sub-block port
would flood the parent with internal terminals and collide names across blocks
(two `mos_array` blocks both report `U0_D`).

### One net at several points of a composed block (#9522)

A composed block reports one addressable port per promoted *name*, and the
level above lets a leg approach a port only from the side it faces. So a net
shared by three sibling blocks in a row had no hierarchical wiring: the middle
block's single port faced one neighbour, and the leg arriving from the other
side was declined (`… on the side *away* from its own pin …`, #1895). Promote
the net at each point the block is reachable from and give every point but
the first its own `pins[].name`:

```json
{
  "blocks": [
    { "id": "r1", "generator_report": "r1.json" },
    { "id": "r2", "generator_report": "r2.json" }
  ],
  "placement": { "strategy": "row", "order": ["r1", "r2"], "spacing_um": 2.0 },
  "connectivity": [
    { "net": "MID", "pins": [{ "block": "r1", "port": "P2" },
                             { "block": "r2", "port": "P1" }] }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 },
  "pins": [
    { "net": "BUS", "block": "r1", "port": "P1", "name": "BUS_W" },
    { "net": "BUS", "block": "r2", "port": "P2", "name": "BUS_E" }
  ],
  "options": { "cell_name": "stage_0", "output": "stage_0.gds" }
}
```

`stage.json.out` reports `ports[]` entries `BUS_W` (the west edge, facing
west) and `BUS_E` (the east edge, facing east), both carrying `net: "BUS"`.
Both labels still read `BUS`, so the two points are one net; only the
*address* differs. The parent then wires the row through the middle block's
two points, each leg arriving on the side its port faces:

```json
{
  "blocks": [
    { "id": "c0", "generator_report": "c0.json.out" },
    { "id": "c1", "generator_report": "stage.json.out" },
    { "id": "c2", "generator_report": "c2.json.out" }
  ],
  "placement": { "strategy": "row", "order": ["c0", "c1", "c2"], "spacing_um": 2.0 },
  "connectivity": [
    { "net": "BUS", "pins": [{ "block": "c0", "port": "BUS" },
                             { "block": "c1", "port": "BUS_W" },
                             { "block": "c1", "port": "BUS_E" },
                             { "block": "c2", "port": "BUS" }] }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 },
  "options": { "cell_name": "row_0", "output": "row_0.gds" }
}
```

Both legs between neighbours are plain approaches. A 4-pin net is still
routed as a spanning tree, so the router may also try to join the middle
block's two points to each other; that leg crosses the block it sits on and
is accepted or declined by the same checks as any same-block leg. Name two
2-pin `connectivity[]` entries instead when the block already joins the two
points internally and no strap is wanted.

When a promoted port's *inherited* side is simply wrong for the parent — any
pair of blocks whose promoted ports do not face each other — state the side
it faces with `pins[].request.direction_deg` (see "Stating the side a
promoted port faces" above) instead of moving it. That cannot make a leg
enter a block from the side the port is farthest from: a stated direction
must face the nearer half of the port's sub-block and of the composed cell.

### Placing a cell out of a library

`blocks[].cell` names a cell that already exists in a stream. Nothing about it
came from a `klt` verb, so nothing is echoed from a report: the ports are
declared by the caller (in the cell's own frame, using `klt gen`'s port shape),
and the bounding box is read from the cell itself unless declared.

```json
{
  "blocks": [
    {
      "id": "u1",
      "cell": {
        "gds_path": "/pdk/sky130A/libs.ref/sky130_fd_sc_hd/gds/sky130_fd_sc_hd.gds",
        "cell_name": "sky130_fd_sc_hd__inv_2",
        "ports": [
          { "name": "A", "layer": { "layer": 67, "datatype": 20 },
            "x_um": 0.0, "y_um": 1.32, "width_um": 0.2, "direction_deg": 180 },
          { "name": "Y", "layer": { "layer": 67, "datatype": 20 },
            "x_um": 1.38, "y_um": 1.32, "width_um": 0.2, "direction_deg": 0 }
        ]
      }
    },
    { "id": "u2", "cell": { "gds_path": "…", "cell_name": "sky130_fd_sc_hd__buf_2",
                            "ports": [ … ] } }
  ],
  "placement": { "strategy": "row", "order": ["u1", "u2"], "spacing_um": 0.0 },
  "connectivity": [
    { "net": "N1", "pins": [{ "block": "u1", "port": "Y" },
                            { "block": "u2", "port": "A" }] }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 },
  "options": { "cell_name": "cellrow_0", "output": "cellrow_0.gds" }
}
```

A `cell` block is otherwise an ordinary block: it takes `blocks[].orientation`
(#1166), works under every `placement.strategy` including `"array"` (#1053),
routes through `connectivity[]`, labels through `pins[]`, and can be mixed
freely with `generator_report` blocks in one request. Its response entry
reports `source: "cell"`, `generator: null`, and the `cell_name` placed.

**A library cell's own origin need not sit on its bbox corner (#2367).** A
`kdb.Cell`'s local `(0, 0)` is wherever its author put it — a PDK IO cell can
measure `bbox().left = -0.16 µm`. Compact placement anchors the enclosing grid
box as described under "Compact placement" above. `"row"` and `"array"` placement anchor on the
block's **bbox**, not on that origin: the offset applied to a block is computed
relative to its own reported `bbox_um` (`offset_x = target_x - bbox.x0`), so the
drawn geometry lands where the reported `bbox_um` says it does, whatever the
cell's origin is, and under any `blocks[].orientation` (which flips or turns
that correction with the bbox). `placement.strategy: "explicit"` offers both semantics
(#2410): `origins_um[id]` is translation-only by design — it *is* the block's
`offset_um`, exactly as the first block of a `"row"` is never translated — so
an explicit origin moves a block's bbox by that amount rather than forcing the
bbox's `(x0, y0)` corner onto it; the reported `bbox_um` reflects the same
translation the geometry gets, so the two never disagree. When you want "put
this cell's *footprint* at (x, y)" without subtracting the cell's own
`bbox_um.x0`/`y0` by hand, declare `target_bbox_um[id]` instead — the verb
applies the identical `target − bbox.(x0, y0)` anchoring `"row"` uses, so the
drawn geometry lands exactly on the requested corner, unrotated or under any
`blocks[].orientation`. Both forms are regression-tested against a
non-zero-origin fixture, unrotated and under every orientation, in
`tests/test_gen_compose.py` (`test_compose_cell_block_non_zero_origin_*`).

**Related limitation, not fixed here.** `placement.strategy: "explicit"` still
supports no per-block rotation beyond `blocks[].orientation`'s six
mirror/rotate values (no mirrored quarter turns), and there is no *per-tile*
orientation override under
`"array"` (#1166). Standard-cell rows are conventionally built by mirroring
alternate rows so adjacent rows share a power rail; expressing that today
means one `blocks[]` entry per row, each with its own `orientation`, rather
than one array. That is a placement question, tracked separately.

## Ports derived from in-cell labels (`ports_from_labels`, #2927)

A hand-drawn macro usually names its ports only by text labels sitting on its
own routing, not by a caller-written `ports[]` table. `blocks[].cell` accepts
an opt-in `ports_from_labels` object that derives those ports (and, optionally,
finds a legal via-stack landing for each one):

```json
{
  "id": "adc",
  "cell": {
    "gds_path": "adc.gds",
    "cell_name": "adc_core",
    "ports_from_labels": {
      "layers": [{"layer": 68, "datatype": 5}],
      "names": ["VIN", {"name": "VREF", "access": {"up_to": "metal4"}, "direction_deg": 180}],
      "direction_deg": 0,
      "access": {
        "up_to": "metal3",
        "keepout_layers": [{"layer": 89, "datatype": 44}]
      }
    }
  }
}
```

- `layers[]` -- the label layers (pin- or drawing-purpose) whose text shapes
  are searched. A name found only on an unlisted layer is an error.
- `names[]` -- label strings, or `{name, access, direction_deg}` objects whose
  `access` and `direction_deg` override the shared top-level `access` and
  `direction_deg`.
- `direction_deg` -- optional shared default for the side each derived port
  faces (see "Facing side" below).
- A name that is also declared in `ports[]` is rejected as ambiguous; derived
  and hand-declared ports otherwise mix freely. Omitting the option changes
  nothing.

**Facing side (`direction_deg`, #9525).** The router reads a port with no
`direction_deg` as facing east, and #1895's far-side approach check then
declines a leg that reaches the pin from any other side as "reaching the pin
from behind". A `direction_deg` of 0, 90, 180 or 270 on a `names[]` object
sets the side that port faces; `ports_from_labels.direction_deg` is the shared
default every name without its own takes. Both are validated exactly like
`ports[].direction_deg` (anything but 0/90/180/270 is an application error
naming the field) and both are in the **cell's own** frame, so
`blocks[].orientation` remaps a derived direction exactly as it does a
declared one. Nothing is inferred from the label's position: which side a
route leaves a cell by is a placement decision, not a property of the label.
For a row of pre-labelled cells, `0` on one cell's pin and `180` on the next
cell's lets the leg between them leave the first pin eastward and enter the
second from the west side it faces. Omit both and the derived port carries no
`direction_deg`, as before.

**Label to net.** The macro is extracted with `LayoutToNetlist` over the
resolved PDK extraction deck's `metals`/`vias` stack (the connectivity model
`klt extract` and `landed_on_block` use; this pass registers no devices, see
"Landing distance" below). The label name becomes the port's `net`. A label
on the deck's `metal_labels` purpose maps to its corresponding metal.
A name matching no text, a label on no conductor, or one name on two
different nets is a hard error naming the label.

**Landing search (`access`).** Without `access` the port sits at the label's
position on its metal layer. With `access`, the search tries that metal first.
If it finds no legal point there and has budget left, it tries each higher
metal on the via ladder in order, through `access.up_to` (a routing layer
role such as `metal4`). Only shapes electrically connected to the label
qualify. The derived port and its landing both report the chosen start
layer in `layer`. The router draws only the remaining ladder from there.
The ladder and every pad/cut size are exactly what the router draws at a pin
(the via-drop ladder of #454/#1567 and its #1501/#2072/#2074/#2585 sizing;
under `routing.minimal_ladder` that is the mode's smaller port-layer and
intermediate pads, issue #9526 — a pin only those pads fit gets a landing),
and the rules come from the active deck:

| Check | Rejection category |
|---|---|
| a pad or cut overlaps a `keepout_layers` shape, or a landing without a ladder lies inside or on the edge of one | `keep_out` |
| a cut is closer than the via layer's `space` rule to an existing cut | `via_spacing` |
| a pad is closer than its metal's `space` rule to a *different* net | `clearance` |
| a pad, merged with the layer metal it touches, *introduces* a notch narrower than the layer's `space` rule (the port net's own metal included: a pad wider than the run it lands on protrudes past it and notches the merged polygon). A notch the layer already carries away from the pad does not count — that is `klt drc`'s finding, not the landing's | `self_notch` |
| a pad is closer than its metal's `space` rule to a *separate, non-touching* shape of the port net's own metal (a pad landing between two islands of one net leaves a gap to each; a shape the pad overlaps is the intended landing and is exempt) | `self_space` |

Within each layer, candidates are ranked by distance to the label (ties by
`x`, then `y`).
`access` keys: `up_to` (required), `via_array` (`[rows, cols]`, default
`[1, 1]`, each side at most 16), `keepout_layers`, `grid_um` (default a quarter of the pad side,
snapped to the manufacturing grid; points are enumerated per net polygon, so long thin
nets are fine, and a polygon the grid misses still gets one fallback point near its centre) and `max_candidates`
(default 20000 per port, shared across layers). `candidates_evaluated` counts
points tested across those layers. When the cap cuts a layer's candidate
list short, a successful landing reports `truncated: true` and adds a
`warnings[]` entry. If the search finds no legal point, the request fails
(exit 1) with rejection counts and examples. The error includes
`[candidate cap reached]` when the budget cut the search short.
An `up_to` role outside the metals stack (`"poly"`, `"tap"`) is
rejected too, since no via ladder reaches the label's metal from it (issue
#7957); the error names the effective `access.up_to` and tells you to set
`ports_from_labels.access.up_to`, or the name's own `access.up_to`, to a metal
role. `routing.layer_role` and `connectivity[]` overrides do not affect this
search.

**Landing distance (#9528).** A derived landing is expected on the label's
own pad, so `landing.distance_from_label_um` reports how far the chosen point
is from `label_um`. A landing more than one ladder footprint away -- the
largest `pad_sides_um` entry -- adds a `warnings[]` entry of its own, naming
the block, the port and the distance; one at or within a footprint adds
none. Without a ladder, the warning threshold is one search grid step
after snapping to the manufacturing grid. The entry is worded separately from the
candidate-cap one, and both can fire. The request still succeeds, because
the search certifies that the ladder is legal at that point, not which
*net* the point is on. "Label to net" has no devices, so a derived landing
may sit on a conductor the device-aware extractor keeps separate. sky130's
MiM capacitor is the case to know: it lands its `capm` top plate on `met4`
through a `via3` that overlaps the `met3` bottom plate in plan view, which
the metals/vias-only model reads as one net joining both plates, while
`klt extract` keeps them two. The nearest legal point can then stand on the
other plate's routing, reported as a success. Prove a far landing with
[`klt extract --probe`](extract.md) on the label position and on the
landing point: the extractor's answer is the reliable one, and two
different `cluster_id`s mean the landing is not on the label's net.

**Default landing (no `access`).** The port sits at the label. On each plane
of its via ladder, the router checks the pad against the block's metal and
connectivity on the output GDS grid. This includes a derived landing on a
block that also has a hand-declared pin on the routed net. The pad may touch
metal already connected to the port through an existing via.

If a pad touches a separate conductor, the router can retry on a higher
plane under the usual plane-climb rules. If the leg cannot route, it reports
`routed: false`. The reason in `drc_hints.notes[]` identifies the pad layer
and the foreign port when the contacted net has a known name, even if its
label is on another layer or the request routes nothing to it. For unlabelled
metal the reason identifies the endpoint block. Use `access` to search for a
clear landing on the port's net (issue #8716).

**Cut arrays (`via_array`).** `[rows, cols]` makes every hop of the ladder a
rows x cols cut array centred on the landing point, at a pitch of the cut side
plus the via layer's `space` rule (rounded up to twice the manufacturing grid so
the cuts stay on grid). Every pad grows by `(max(rows, cols) - 1) * pitch` so it
still encloses the outer cuts, and the search checks that larger, square-bounded
footprint, so a tight spot that fits one cut can be rejected for an array. The
pitch is carried on the port (`ports[].via_array = {rows, cols, pitch_um}`, keyed
by via layer `"layer/datatype"`) and the router draws the same array.

**Response (additive).** Blocks that used the option carry
`blocks[].derived_ports[]`:
`{name, label_um: {x, y}, layer, landing: null | {x_um, y_um,
distance_from_label_um, layer, up_to, via_count, via_array, pad_sides_um,
candidates_evaluated, truncated}}` (`via_count` is the
total number of cuts: hops x rows x cols; `via_array` is `[rows, cols]`;
`pad_sides_um` maps each pad layer to the pad side the search certified, keyed
`"layer/datatype"` like `ports[].via_array.pitch_um`, so a caller drawing the
ladder itself draws exactly the footprint that was checked;
`distance_from_label_um` is the Euclidean distance from `label_um` to the
landing, #9528). A name given a
`direction_deg` also carries it on its entry (`direction_deg`, the requested
side) together with `direction_composed_deg`, the side the router used after
the block's `orientation` -- the value the promoted `ports[]` entry reports.
`schema_version` is unchanged.

**Frames (#5609).** `label_um`, `direction_deg` and `landing.x_um`/`y_um` are
in the **source cell's own** frame — un-oriented, un-translated, matching the
`generator_report` the block was built from. Every entry additionally
carries composed-frame mirrors — `label_composed_um: {x, y}`, and when
`landing` is non-null `landing.x_composed_um`/`y_composed_um` (when
`direction_deg` is present, `direction_composed_deg`) — oriented by
the block's `orientation` and translated by its `offset_um`, the same
transform as `bbox_um` and the composed `ports[]`. Drive downstream
geometry (routers, via-drops) from the composed fields.
`landing.distance_from_label_um` is a distance, so it is the same in both
frames.

## Worked example

**Verified end to end (#196, phase 3 canary bring-up; re-verified after
#200)**: the real sky130 5T OTA case #164 needs — a differential pair, a
current-mirror load, and a single-device tail current source, composed and
wired with `connectivity[]` — taken through `klt gen-compose` -> `klt
extract` -> `klt lvs` -> `klt sim`, all the way through to a passing
simulation biasing the composed circuit's own declared net names. The exact
commands and results below are what #196 originally ran (sky130A; a
gf180mcuA run of the same request produces
byte-identical topology — see "gf180mcu bonus" below).

Placement order is **`tail` first**, not `diffpair`/`mirror`/`tail` as a
naive reading of the spike's illustrative request might suggest — every
phase-2 generator's drain-side ports face east and source-side ports face
west regardless of row position (see "Known limitations" above), so
`tail`'s `_D` port only faces a same-row neighbour correctly when that
neighbour is immediately to its *east*. `add_guard_ring: false` is passed
to both `diff_pair` blocks for the same reason (#199) -- an external route
into a guard-ringed block shorts against the ring's own metal.

```bash
# Generate three real blocks with `klt gen` (a tail current source, a
# differential pair, and a current-mirror-labelled load -- the #164 5T OTA
# case the composition spike's section 4 worked through). `splits: 1` keeps
# each device a single instance (no common-centroid interleaving) so each
# generator's own Q1/Q2 (or M1/M2) port pair is unambiguous; `add_guard_ring:
# false` avoids the guard-ring finding above (#199):
$ klt gen mos_array --params '{"rows": 1, "cols": 1, "dummy": 0}' --pdk sky130A \
    -o tail.gds --format json > tail.json
$ klt gen diff_pair --params '{"mirror": false, "splits": 1, "add_guard_ring": false}' \
    --pdk sky130A -o diffpair.gds --format json > diffpair.json
$ klt gen diff_pair --params '{"mirror": true, "splits": 1, "add_guard_ring": false}' \
    --pdk sky130A -o mirror.gds --format json > mirror.json

# Compose them into one row-placed cell. Connectivity: TAIL_A/TAIL_B tie the
# pair's two source nodes and the tail device's drain into one three-way tail
# node (decomposed into two 2-pin nets sharing the tail.U0_D endpoint -- the
# only way to express it before #1073; see the note under this request for
# the single 3-pin form that now routes the same node); N1/VOUT tie each input
# device's drain to the mirror's *source*-side port on the matching row --
# not literally "drain to drain" (#199 above; see the comment there for why),
# but the closest topologically-meaningful connection this phase's router can
# make cleanly between the pair and its load:
$ cat > compose_request.json <<'EOF'
{
  "pdk": { "variant": "sky130A" },
  "blocks": [
    { "id": "tail", "generator_report": "tail.json" },
    { "id": "diffpair", "generator_report": "diffpair.json" },
    { "id": "mirror", "generator_report": "mirror.json" }
  ],
  "placement": { "strategy": "row", "order": ["tail", "diffpair", "mirror"], "spacing_um": 1.0 },
  "connectivity": [
    { "net": "TAIL_A", "pins": [{ "block": "tail", "port": "U0_D" }, { "block": "diffpair", "port": "Q1_1_S" }] },
    { "net": "TAIL_B", "pins": [{ "block": "tail", "port": "U0_D" }, { "block": "diffpair", "port": "Q2_1_S" }] },
    { "net": "N1", "pins": [{ "block": "diffpair", "port": "Q1_1_D" }, { "block": "mirror", "port": "M1_1_S" }] },
    { "net": "VOUT", "pins": [{ "block": "diffpair", "port": "Q2_1_D" }, { "block": "mirror", "port": "M2_1_S" }] }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.17 },
  "options": { "cell_name": "ota_top_0", "output": "ota_top_0.gds" }
}
EOF
# Exit 0 -- every block placed, every net routed (unrouted_nets: []).
$ klt gen-compose compose_request.json --format json
```

**The tail node as one bundle net (#1073).** The `TAIL_A`/`TAIL_B` pair above
is one three-way node written as two 2-pin nets sharing the `tail.U0_D`
endpoint, because that was the only shape a two-pin-only router accepted.
Since #1073 the same node can be declared directly, and the router builds the
spanning tree itself:

```json
{ "net": "TAIL", "pins": [
  { "block": "tail", "port": "U0_D" },
  { "block": "diffpair", "port": "Q1_1_S" },
  { "block": "diffpair", "port": "Q2_1_S" }
] }
```

Verified on this exact block set: exit `0`, `unrouted_nets: []`, the net
routed as two legs (`diffpair.Q1_1_S`–`diffpair.Q2_1_S`, then
`tail.U0_D`–`diffpair.Q1_1_S`) totalling 4.52um, `klt drc` clean, and
`klt extract` reporting a single `TAIL` pin instead of the `TAIL_A|TAIL_B`
two-label alias the decomposed form produces. The example above is left in
its two-net form because the LVS reference netlist below matches against that
node naming.

### Extraction and LVS

**Re-verified after #200** (previously, this step's `.SUBCKT` declared only
`vsubs`; it now declares a pin for every routed `connectivity[]` net too):

```bash
# Extract the composed GDS (5 devices: tail + 2 diff-pair + 2 mirror, all
# nfet -- diff_pair's "mirror" naming is a labelling convention only, see
# docs/cli/gen.md; it draws the same NMOS geometry either way):
$ klt extract ota_top_0.gds --deck sky130 --top ota_top_0 \
    -o ota_top_0.spice --format json
# device_count: 5, device_counts: {"nfet": 5}, pin_count: 4, exit 0.
# ota_top_0.spice now declares:
#   .SUBCKT ota_top_0 N1 TAIL_A|TAIL_B VOUT vsubs
# (TAIL_A and TAIL_B are the same physical node -- both routed to tail's
# single U0_D port -- so KLayout's netlist writer joins their two labels
# into one alias, "TAIL_A|TAIL_B"; N1/VOUT are each single-labelled.)

# Compare against a hand-written reference netlist with the same topology
# (a three-way tail node and two 2-terminal load nodes now match by name;
# five gate nets and three drain/source terminals remain isolated/floating
# -- those are `klt gen`'s own per-generator `ports[]`, never passed through
# `connectivity[]`, and are out of scope for #200, see "Known limitations"):
$ cat > ota_reference.spice <<'EOF'
.subckt ota_top_0 N1 TAIL_NODE VOUT vsubs
M1 TAIL_NODE g1 flt1 vsubs nfet L=0.28U W=0.42U
M2 TAIL_NODE g2 N1 vsubs nfet L=0.28U W=0.42U
M3 N1 g3 flt3 vsubs nfet L=0.28U W=0.42U
M4 TAIL_NODE g4 VOUT vsubs nfet L=0.28U W=0.42U
M5 VOUT g5 flt5 vsubs nfet L=0.28U W=0.42U
.ends
EOF
$ cat > lvs_request.json <<'EOF'
{
  "schema": "klt.lvs.request/1",
  "layout": { "file": "ota_top_0.gds", "deck": "sky130", "top": "ota_top_0" },
  "reference": { "netlist": "ota_reference.spice", "top": "ota_top_0" }
}
EOF
# status: "match", counts: nets 12/12/12, devices 5/5/5, pins 4/4/4 (was
# 1/1/1 before #200), exit 0. mismatch_count is 1 (the unused-device-class
# "warning" from #201 above -- unrelated to #200); it doesn't change
# `status`.
$ klt lvs lvs_request.json --format json
```

### Simulation

**Re-verified after #200** — the composed circuit's own `connectivity[]`
net names (not just `vsubs`) are now addressable from a `klt sim`
testbench, per `docs/cli/extract.md`'s documented pattern:

```bash
# A thin testbench `.include`s the extracted file unmodified and
# instantiates the `.subckt`, biasing it through its own declared pins
# (N1/TAIL_A|TAIL_B/VOUT/vsubs -- the caller picks its own local node names
# for the Xota instantiation; the .SUBCKT's own pin order, not the pin
# *text*, positionally binds them):
$ cat > testbench.spice <<'EOF'
.include "ota_top_0.spice"
.model nfet nmos level=1
.options rshunt=1e12
Vvsubs vsubs 0 DC 0
Vn1 n1_node 0 DC 1.0
Vtail tail_node 0 DC 0.5
Vvout vout_node 0 DC 1.0
Xota n1_node tail_node vout_node vsubs ota_top_0
EOF
$ cat > sim_request.json <<'EOF'
{
  "netlist": "testbench.spice",
  "analysis": { "kind": "tran", "args": "1n 1n" },
  "measurements": [
    { "name": "vout_meas", "spice": ".meas tran vout_meas find v(vout_node) at=1n" },
    { "name": "tail_meas", "spice": ".meas tran tail_meas find v(tail_node) at=1n" }
  ]
}
EOF
# status: "pass", exit 0 -- vout_meas/tail_meas read back the exact bias
# (1.0V/0.5V) applied through the composed circuit's own declared pins.
#
# Two notes on the testbench shape above, neither of them #200's concern:
# - `analysis.kind: "tran"` (a single-timestep transient), not `"op"`:
#   ngspice's `.MEASURE` statement does not recognise `"op"` as an analysis
#   type at all (`Error: unrecognized analysis type 'op'`) -- unrelated to
#   #200, and now a validated, rejected combination rather than a silent
#   ngspice parse failure (`klt sim` raises a clear error for a `.meas op`
#   card, see #205), that a prior revision of this example never actually
#   exercised (it always failed earlier, at the singular-matrix stage
#   below, masking it).
# - `.options rshunt=1e12` (a standard SPICE convergence aid -- a very
#   large global shunt resistor from every node to ground): this circuit's
#   five gate terminals are `klt gen`'s own per-generator `ports[]`, never
#   wired through `connectivity[]` in this request, so they stay genuinely
#   floating (out of scope for #200, see "Known limitations"). Without
#   `rshunt`, ngspice's DC solver logs a `singular matrix` warning while
#   still recovering a value via internal gmin/source stepping; `klt sim`
#   no longer misclassifies that recovery as fatal (#205 fixed the
#   `status: "error"` false positive this used to produce), but `rshunt`
#   remains worth keeping here anyway -- it gives every node a real (if
#   enormous) DC path, so the solver converges cleanly with zero
#   diagnostics instead of a recorded (non-fatal) `singular_matrix`
#   warning -- no hand-editing of `ota_top_0.spice`, and no need to
#   address any node by its anonymous `$N` name.
$ klt sim sim_request.json --format json
```

### gf180mcu bonus

The identical `compose_request.json`/`lvs_request.json` shape, with
`sky130A` -> `gf180mcuA` and `--deck sky130` -> `--deck gf180mcu`, produces
byte-identical device/net topology (`device_count: 5`,
`device_counts: {"nfet": 5}`, `pin_count: 4`) and an identical `klt lvs`
`"match"` verdict (`pins 4/4/4`) against the same reference netlist --
every phase-2 generator's layout shape is PDK-family-agnostic
(`docs/cli/gen.md`), so this composition and its connectivity carry over
unchanged.

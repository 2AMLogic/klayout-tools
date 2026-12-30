# Complementary CMOS row contract, version 1

`klayout_tools.cmos_row.normalize_spice_row` reads one named leaf cell into a
JSON-serializable `RowInput`, and `klayout_tools.cmos_row_plan.plan_row` turns
that input into a `RowPlan`. A device occurrence keeps its own ID throughout
planning, drawing, routing and reporting. A gate net can occur on many devices.

## Library interface

From the repository root, this call reads the second subcircuit in the sky130
fixture and pins the order of its two NMOS devices.

```python
from klayout_tools.cmos_row import normalize_spice_row

row = normalize_spice_row(
    "tests/data/cmos_row/sky130.spice",
    top="pair",
    pdk="sky130",
    dbu_um=0.001,
    rails={"vdd": "Vp", "vss": "Vn"},
    bodies={"n": "Nb", "p": "Pb"},
    pinned_order={"n": ["Xn2", "Xn1"]},
    port_constraints={"Pb": {"edge": "top", "x_dbu": 850}},
)

from klayout_tools.cmos_row_plan import plan_row

plan = plan_row(row)

from klayout_tools.cmos_row_geometry import complete_row_geometry
from klayout_tools.cmos_row_router import route_row
from klayout_tools.cmos_row_schedule import schedule_row

geometry = complete_row_geometry(row, schedule_row(row, plan))
routing = route_row(
    geometry, ports=row["ports"], port_constraints=row["port_constraints"]
)
```

The required keyword arguments select the subcircuit, PDK family, scale and
net roles. Both polarities must be present. Supply rails must be distinct and
all role names must resolve to nets in the cell. Each device's explicit B
terminal must agree with the declared body net for its polarity. The caller
can name a rail as a body or supply a separate well or substrate net.

The input version is `schema_version = "klt.cmos_row.input/1"`.

| Field | Meaning |
| --- | --- |
| `cell`, `pdk`, `dbu_um` | Declared cell name, selected family (`sky130` or `gf180mcu`), and positive finite micrometres per integer database unit. |
| `ports` | Array of port names in declaration order, with their original spelling. |
| `devices` | Array sorted lexically by `id`. Each entry has `id`, lower-case source `model`, `polarity` (`n` or `p`), `terminals` (net names keyed by `D`, `G`, `S`, `B`), `w_um`, `l_um`, `w_dbu` and `l_dbu`. |
| `rails`, `bodies` | Resolved net names keyed by `vdd` / `vss` and `n` / `p`, respectively. |
| `pinned_order` | For each supplied polarity, a complete left-to-right permutation of its device IDs. Omit a polarity to leave its order to the planner. |
| `port_constraints` | Map from a declared port to an `edge` (`left`, `right`, `top`, `bottom`), an exact integer `x_dbu`, or both. The origin is the bottom-left corner of the cell. An edge and an X in one entry must both be met. |

SPICE names resolve case-insensitively. IDs are the upper-case **full
instance token**, including the element letter. Ports use their header
spelling everywhere, including inside terminal maps. Internal net names are
upper-case. Omitted option maps become empty objects. Normalization validates
references. Physical adjacency, routing feasibility and boundary extents
belong to the stages that know the plan and dimensions of the cell.

## SPICE and dimension units

Version 1 reads a UTF-8 file of flat `.subckt` / `.ends` definitions with an
optional final `.end`. Use unquoted ASCII identifiers, whitespace-separated
nodes and explicit numeric `W=` and `L=` on every selected device. Full-line
`*` comments, inline `;` or token-delimited `$` comments, and `+` continuation
lines follow the package's shared SPICE preprocessing. The selected cell
accepts four-terminal `M` cards and four-pin `X` calls to curated PDK MOS
primitives, with positional terminals in **D G S B** order. Plain `M` cards
also accept the explicit classes `nfet`, `pfet`, `nmos` and `pmos`. The PDK
model table supplies polarity, including its curated aliases and flavours.

This is a literal cell interface. The file accepts only the structural
directives above. Other directives, including `.global` and `.option scale`,
are errors anywhere in the file because they can affect the selected cell.
Only the selected cell's device cards are normalized. Its devices require
explicit bodies and literal parameters, and each card describes one device.
The optional instance parameters `nf`, `m` and `mult` accept SPICE literals
that equal exactly one after suffix scaling, such as `m=1000m`. Source-level
validation catches omitted sizes and unsupported cards before a parser can
supply a default or omit an instance from its device list.

Numeric SPICE suffixes and scientific notation give sizes in metres
(`0.65u`, `650n` and `6.5e-7` denote the same width). A bare decimal on an
`M` card is in metres. On a PDK `X` call, bare sky130 sizes are in
micrometres and bare gf180mcu sizes are in metres.
The `*_um` fields retain the physical sizes as floating-point micrometres.
For each `*_dbu`, divide the source size in micrometres by the decimal value
of `dbu_um` and round to nearest integer, ties to even. At 0.001 µm/DBU,
0.6505 µm becomes 650 DBU and 0.6515 µm becomes 652 DBU. A positive size
that rounds to zero is an error. Port X values are already exact DBU and
undergo no snapping.

## Stage handoffs

Each stage consumes the same input, together with the preceding handoffs for
that cell. Each document has the `schema_version` below. All coordinates,
widths and bounds use the input DBU and cell-local origin. Boxes are
`[xmin, ymin, xmax, ymax]`, points are `[x, y]`, and layers are named for the
selected PDK. Device and port references use the normalized IDs and names.

| Document | Fields exchanged |
| --- | --- |
| `klt.cmos_row.plan/1` (`RowPlan`) | `rows.n` and `rows.p` are left-to-right arrays of `{id, left, right}`. Each device occurs once. The two sides are opposite terminal labels (`S` and `D`), so looking up those labels gives the facing nets even for a flipped device. `breaks_before.n` and `breaks_before.p` list the IDs that start a new diffusion segment after a gap. The first device starts the strip implicitly. `gate_pairs` lists `{n, p, net}`, one N ID and one P ID per shared gate column. Each ID may appear in at most one pair and both G terminals must reference that net. |
| `klt.cmos_row.geometry/1` | `bounds_dbu` is the cell box. `strips.n` and `strips.p` carry the sized diffusion (see [Sizing](#sizing)). `access` lists `{net, layer, box_dbu, device_id, terminal}` for device S, D and G contacts and `{net, layer, box_dbu, role}` for rail or body contacts (`role` is `vdd`, `vss`, `n_body` or `p_body`). Access to shared diffusion can associate the same box with both occurrences. `obstacles` lists `{layer, box_dbu, net}` with a net name for a conductor or null for an unowned obstruction. The completed document (see [Physical geometry](#physical-geometry)) puts every access entry and obstacle on the first routing metal (`met1.drawing`, `Metal1`), and adds `pdk`, `cell`, `dbu_um`, `layers` (name to `[layer, datatype]`), `shapes` and `labels`. |
| `klt.cmos_row.routing/1` | `wires` lists rectilinear segments `{net, layer, start_dbu, end_dbu, width_dbu}`. `vias` lists `{net, lower_layer, cut_layer, upper_layer, cut_box_dbu, lower_box_dbu, upper_box_dbu}`. `ports` lists achieved `{name, layer, edge, x_dbu, y_dbu}` in input port order. |
| `klt.cmos_row.grid/1` | Built by the router from the geometry handoff, not exchanged between stages: `xs` and `ys` track coordinates, `nodes` `{id, layer, x_dbu, y_dbu}`, `wire_edges` `{a, b}`, `via_edges` `{lower, upper}`, `access` `{net, layer, nodes}` and `rules` with every modelled rule's citation. See [Routing grid](#routing-grid). |
| `klt.cmos_row.report/1` | `ports` copies the achieved locations from routing. `width_dbu` is the geometry box's X span. `break_counts` gives the lengths of the two break lists keyed by polarity. `orientations` carries the plan's ordered `rows`. `gate_pairs` reports the aligned device occurrences and their nets, and `aligned_pair_count` is its length. The document also names the `cell`, `pdk` and `dbu_um` and carries the shared `provenance` block. [`klt gen cmos_row`](../cli/gen-cmos-row.md) runs every stage and publishes it with the GDS. |

Adjacent devices in the same diffusion segment must have the same net on
their facing terminals. For the example, a legal N strip can start with
`{"id":"XN2","left":"S","right":"D"}` and continue with
`{"id":"XN1","left":"S","right":"D"}`. The facing terminals both reference
`MID`. A pairing such as `{"n":"XN1","p":"XP","net":"Bias"}` identifies
which of the two NMOS gates aligns with XP.

The proposed `mos_row` group in the [custom transistor layout study](custom-transistor-layout-study.md#51-requestresponse-contract-proposal)
would use this contract behind `klt.layout_plan.request/1`. An adapter would
select `netlist.path`, `netlist.top` and the PDK, resolve group references to
full occurrence IDs, and pass the row's net roles and options. A proposed
`ports[].x_um` must convert exactly to an integer DBU to express an exact X.
The library entry points are independent of CLI and GDS execution;
[`klt gen cmos_row`](../cli/gen-cmos-row.md) is the command that runs them in
order.

## Planning

`plan_row(row, *, max_nodes=DEFAULT_MAX_NODES)` is a pure library call from a
`RowInput` to a `klt.cmos_row.plan/1` document. Each device is a distinct edge
between its S and D nets: two devices can be parallel edges, and a device with
S and D on one net is a loop on that net. A strip layout is a left-to-right
sequence of oriented edges. Adjacent devices share diffusion exactly when the
right terminal of the left device and the left terminal of the right device
reference the same net. Every other boundary is a break, so each diffusion
segment is a trail of the S/D graph. The planner chooses both layouts together:

1. Minimize the sum of the two break counts. For an unpinned strip the minimum
   is `sum(max(1, odd_vertices / 2)) - 1` over the connected components that
   contain edges, where `odd_vertices` counts vertices of odd degree and a loop
   adds two. A pinned strip must have no breaks.
2. Among the layouts with that minimum, maximize the same-net gate pairs: an
   order-preserving matching between the two rows in which each device appears
   at most once. The score is logical. It crosses breaks and unequal row
   lengths, and ignores gap widths and column feasibility, which #11296
   schedules.

A pinned strip keeps its supplied order and needs one consistent orientation
that shares diffusion at every adjacency. When none exists, planning stops with
`pinned_adjacency_conflict` before any drawing. The message names the polarity
and the first neighboring pair, scanning left to right, whose second device
cannot face any net the first device can present. An unpinned strip may use
breaks. A strip of either kind may be empty, including a pinned empty order.

### Tie-breaking

Identical input and limits give the same plan or the same error. Among the
optimal layouts:

- The N layout is chosen first, then the P layout. A layout compares by its
  sequence of `(id, left)` keys from left to right, with `S` before `D`.
- A pinned strip takes the first consistent orientation sequence under the same
  per-device preference. A device whose S and D share a net records `S` on the
  left.
- The pairing scans the N row left to right and pairs each device with the
  leftmost P device that still permits a maximum pairing. It is the
  lexicographically smallest maximum pairing by N position, then P position,
  and `gate_pairs` follow N row order.

### Search limits

The search is exact and its cost grows with the number of minimum-break
layouts. Exploring an unpinned strip costs one node from `max_nodes` for
each distinct state discovered after its initial state, including dead ends.
The comparison then costs one node per pair of N and P states that can
finish their respective strips, including the initial and terminal states.
The planner checks this product against the remaining budget before
allocating the score table. A pinned strip of length `L` contributes
`L + 1` comparison states. The default
`DEFAULT_MAX_NODES` is `100000`. Small cells take a few states each; an 11-input
NAND, whose P strip has thousands of Euler layouts, needs about 98000 nodes and
plans in roughly 0.2 s, while a 12-input NAND exceeds the default. Cost depends
on the topology of both strips, since the comparison multiplies their state
counts. Take strips whose devices each run from one shared net to a separate
leaf net: eight such NMOS opposite a single PMOS need 4267 nodes, six in each
strip need 17489, and seven in each strip need 334256, which exceeds the
default. Reaching the limit raises `search_limit` and returns no plan, because
the optimum is no longer proven; raise `max_nodes` to continue. Any `max_nodes`
that is not a non-negative `int` raises `invalid_limit`.

Every pinned strip is checked for a consistent orientation before any unpinned
strip is searched, so `pinned_adjacency_conflict` is reported whatever
`max_nodes` allows.

## Sizing

`cmos_row_schedule.schedule_row(row, plan)` is a pure library call from a
`RowInput` and its `RowPlan` to the strip geometry and terminal access of a
`klt.cmos_row.geometry/1` document. The plan is fixed input: the device order,
orientation, breaks and pairs are used as supplied, and a document that
disagrees with the input or with itself is `invalid_plan`. The schedule sizes
diffusion only; the well, implants, continuous poly, contact stacks, rails,
taps and obstacles are drawn by [Physical geometry](#physical-geometry)
on sky130 (#11297) and on gf180mcu (#11298); routing is a later stage.

Each gate sits on a **column reference**, an integer DBU X. A gate of `l_dbu`
occupies `[ref - l_dbu // 2, ref - l_dbu // 2 + l_dbu)`: even lengths are
centred and an odd length puts its extra DBU on the right, so two paired gates
of different parity have no common integer centre yet share `column_dbu`. Each
pair places both of its gates on one reference; an unpaired gate owns its own.
Between consecutive gates of a strip the schedule reserves the pad-to-gate
clearance of each gate (the rule of `gen._sd_pad_gate_offset_um`: the S/D pads
stay `SD_PAD_GATE_GAP_MIN_UM` apart and the family's contact-to-gate floor
applies) and a contact region of `CONTACT_SIZE_UM + 2 * ENCLOSURE_MARGIN_UM`
(the cut and each enclosure rounded up to whole DBU before they are summed, so a
legal cut placement exists on any grid)
on each strip end; a planned break adds a second contact region and the deck's
diffusion spacing (`diff.space.1`; gf180mcu `comp.space.1`, or
`comp.space.mv.1` when both segments are in the MV column). Rule minimums are
rounded up to whole DBU so they hold at any `dbu_um`.

gf180mcu's Dualgate mark selects a whole `Comp` polygon, so the voltage column
belongs to a segment: one Dualgate model puts every device that shares its
diffusion under the MV width and spacing rules. A device whose `w_dbu` is below
the deck's diffusion width rule for its segment's column is `narrow_width`;
below the contact region the channel keeps `w_dbu` and the S/D regions grow
heads, as `dogbone_terminals` does. A channel lower than both adjoining S/D
regions (the contact region, or a wider neighbor's head) leaves a notch in the
diffusion between them, so both of that gate's clearances grow until `l_dbu`
plus the two clearances meets the segment's diffusion spacing. A channel lower
than either adjoining region also leaves that gate's field poly beside the
taller region, so its clearance grows to the family's field-poly clearance:
sky130 `poly.4`, 0.075 µm, which exceeds the 0.05 µm a 0.15 µm gate reserves
alone, and gf180mcu `PL.5a`/`PL.5b`, 0.10 µm (0.30 µm in a Dualgate segment),
which exceed the 0.08 µm of the contact-to-gate floor.

The **width** of a schedule is the X span from the leftmost to the rightmost
edge of the two strips, terminal contact regions and isolation gaps included.
`schedule_row` returns the narrowest schedule; among those of equal width it
returns the unique one in which every column sits as far left as its
constraints allow, so identical input gives identical geometry. Break and
alignment priorities are the planner's and are never traded for width: a pair
that opposes the row order (`alignment_conflict`) has no schedule at all and
returns no geometry.

A shared S/D region is one pad. Its `boundary_dbu` is the pad's centre rounded
down, and each adjoining device's `x_dbu` ends or starts on exactly that DBU
with the region's net on its facing terminal. A planned break leaves two
terminal regions at least the isolation gap apart, so the active regions stay
electrically separate.

| Field | Meaning |
| --- | --- |
| `bounds_dbu` | The cell box `[xmin, ymin, xmax, ymax]`: X from 0 to the schedule width, Y over both strips. |
| `strips.n`, `strips.p` | `x_dbu` is the strip's X extent, `y_dbu` the bottom of its diffusion and `height_dbu` its tallest region. The n strip sits at `y_dbu = 0`; the p strip sits the n strip's height plus the family's gate pad clearance, a contact region and its gate bottom endcap above it, which #11297 may restack. An empty polarity has no segments and zero extent. |
| `segments[]` | One per continuous diffusion region, left to right, with its `x_dbu` extent. |
| `segments[].devices[]` | `{id, net, w_dbu, l_dbu, x_dbu, column_dbu, channel_dbu}`: the placed occurrence, its gate net and size, the `[left, right]` boundaries it presents, its column reference and the `[xmin, ymin, xmax, ymax]` box of the channel under its gate, `w_dbu` tall and `l_dbu` wide. |
| `segments[].regions[]` | One more than the devices: `{net, box_dbu, boundary_dbu, terminals}` for each S/D contact region, left to right. `box_dbu` spans the pad from the strip's `y_dbu` to the taller of the contact region and the adjoining devices' widths. `boundary_dbu` is the shared pad centre, or null at a segment end. `terminals` lists `{device_id, terminal}` and has two entries for a shared region. |
| `access` | One `{net, layer, box_dbu, device_id, terminal}` per device S and D terminal, n strip first, with its region's net, its pad box and the family's local-metal layer name (`li1.drawing`, `Metal1`). A shared region repeats its box for both occurrences. Gate access arrives with the poly contact stack of the completed geometry. |

For the sky130 `pair` planned without pins, `schedule_row(row, plan_row(row))`
is 1820 DBU wide: XN1 and XP share column 545 and the shared `MID` pad spans
670 to 1090. The whole document is kept as
[JSON](../../tests/data/cmos_row/sky130-pair.geometry.json).

## Physical geometry

`cmos_row_geometry.complete_row_geometry(row, schedule)` is a pure library call
from a `RowInput` and the schedule above to the completed
`klt.cmos_row.geometry/1` document, on sky130 and on gf180mcu 3.3 V;
`row_layout` writes it as a `klayout.db` layout and `write_row_geometry` as
GDS. Every coordinate is in the input DBU and on the manufacturing grid
(0.005 µm for both families).

The schedule must be the one `schedule_row` gives for this input. Completion
reads the plan back from the document (device order, orientation, breaks and
aligned columns), schedules the row again and compares `strips` and
`bounds_dbu`. An edited coordinate, size or net is rejected, and so is a saved
document an earlier scheduler wrote with other clearances: schedule the row
again.

* **Stack.** Bottom to top: the VSS rail, a p+ substrate tie band, the n strip,
  the gate landing pads, the p strip inside its n-well, an n+ well tie band and
  the VDD rail. The schedule's strips keep their relative places; the row moves
  right by the well's enclosure and up by the rail and tie below it, so every
  shape lies inside `bounds_dbu`.
* **Terminals.** An S/D region and a gate landing pad each hold one contact,
  and a metal pad on the first routing metal is the terminal's access entry. A
  gate is one poly shape from its bottom endcap to its top endcap through the
  landing pad between the strips; a pair shares the pad and the shape. The
  pad of a gate is centred on the column reference, the pad of a terminal on
  its region.
* **Ties and rails.** A tie band is a full-width tap under its implant with
  contacts to the metal above it. It joins the rail's conductor when the body
  net is the rail net, and otherwise keeps its own. Both bands always carry a
  pad on the leftmost S/D track, the `n_body` / `p_body` access. The rails are
  the `vss` / `vdd` access entries.
* **Obstacles** are the conductors of the pads' metal, each with its net, so
  `build_row_grid` accepts them as drawn. `labels` name every access entry on
  that metal's label layer. `shapes` lists every rectangle as
  `{layer, box_dbu, net, role}` with the net it conducts, or null for an
  implant, an npc or the diffusion under a gate. A `role` means the same thing
  in both families: `diffusion`, `tap`, `gate`, `cut`, `wire`, `nsdm` / `psdm`
  (the n+ / p+ implant), `well`, `rail`, `pad`, and on sky130 alone `mcon` and
  `npc`.

| `role` | sky130 layer | gf180mcu layer |
| --- | --- | --- |
| `diffusion` / `tap` | `diff` 65/20 / `tap` 65/44 | `Comp` 22/0 for both |
| `gate` | `poly` 66/20 | `Poly2` 30/0 |
| `cut` | `licon1` 66/44 | `Contact` 33/0 |
| `wire` / `mcon` | `li1` 67/20 / `mcon` 67/44 | `Metal1` 34/0 / none |
| `pad` / `rail` | `met1` 68/20 | `Metal1` 34/0 |
| `nsdm` / `psdm` | `nsdm` 93/44 / `psdm` 94/20 | `Nplus` 32/0 / `Pplus` 31/0 |
| `npc` / `well` | `npc` 95/20 / `nwell` 64/20 | none / `Nwell` 21/0 |
| labels | `met1.pin` 68/5 | `Metal1_Label` 34/10 |

### sky130

The contact is a licon under an li1 pad, and an mcon joins it to the met1 pad;
a gate contact also has its npc. A rail is a met1 bar over an li1 stripe joined
by mcons, and the ties' licons sit on li1.

* **npc.** Gate licons whose npc squares would sit nearer than `npc.2`
  (0.27 µm) share one bridged npc shape, whatever their nets.
* **Rules.** Deck values come from the curated deck by rule id; the rest are
  cited `sky130A.lydrc` ids in `cmos_row_stack_rules`. The completed rows are
  clean on the curated deck and every diffusion point lies within the 6 µm tap
  reach.

### gf180mcu (3.3 V)

`Contact` lands directly on Metal1: there is no local interconnect, via or npc.
Rails, tie bars and pads are all Metal1, so `obstacles` holds every Metal1
shape. A tie is `Comp` of its own under the other strip's implant. Access pads
are 0.38 µm squares (`M1.3`), and the VSS tie band sits far enough above the
rail that the router's Metal1 / Metal2 pitch gives each its own track. The
routing grid takes `variant` `gf180mcuA` to `gf180mcuD`.

A clean curated-deck run does not cover every rule these shapes can reach. The
rules below come from the curated deck by id, or are cited literals of the
foundry KLayout runset (`gf180mcu_fd_pv` rule decks, open-pdks `f6eeac7d`) in
`cmos_row_stack_rules` and `cmos_row_strip_rules`.

| Rule | Asks (µm) | Curated deck | How the row meets it |
| --- | --- | --- | --- |
| `PL.2` gate length | 0.28 | no | a shorter channel is `invalid_geometry` |
| `PL.5a` / `PL.5b` field poly to `Comp` | 0.10 | no | the scheduler widens a gate's clearance beside a taller region |
| `PL.4` poly end cap | 0.22 | no | 0.25 |
| `DF.6` `Comp` past the gate | 0.24 | no | the contact region and its clearance, at least 0.50 |
| `DF.4c` n-well over p+ `Comp` | 0.43 | no | 0.43 |
| `DF.4d` n-well over n+ tie | 0.12 | yes | 0.12 above, 0.43 at the sides |
| `DF.16` n+ `Comp` to n-well | 0.43 | no | the landing band leaves 0.59 |
| `DF.13` / `DF.14` tap distance | 20 | whole polygons only | beyond it is `no_room` |
| `NP.5a` / `PP.5a` implant over gate | 0.23 | yes | 0.23 |
| `NP.12` / `PP.12` implant off the other type's gate end | no contact | no | ties sit 0.485 from the strips |
| `CO.6a` / `CO.6b` Metal1 past a contact | 0.06 | no | 0.08 |
| `CO.8` poly contact to `Comp` | 0.17 | no | at least 0.35 |
| `M1.3` Metal1 area | 0.1444 µm² | no | 0.38 µm square pads |
| `M1.2b` space to wide metal (over 10 µm both ways) | 0.30 | no | no Metal1 shape is that wide |

5 V and 6 V models are `unsupported_model`: the row draws no `Dualgate`, no MV
rules and no 15 µm tap limit.

### Errors

All are `RowError`: `unsupported_pdk` for a family other than the two;
`unsupported_scale` when `dbu_um` does not divide the grid;
`offgrid_dimension` when an `l_dbu` is not a multiple of two grids or a
`w_dbu` of one; `invalid_geometry` for a document that is not the schedule of
this input or a channel shorter than the minimum gate length (sky130 `poly.1a`,
0.15 µm; gf180mcu `PL.2`, 0.28 µm); `narrow_width` for a channel below the
minimum gate width (sky130 `difftap.2`, 0.42 µm, since the stack draws no
`areaid.sc`; gf180mcu `DF.2a`, 0.22 µm);
`unsupported_model` for devices outside the standard pair of the family
(sky130 1.8 V, gf180mcu 3.3 V, including variants that need marker layers).
Generic MOS names select the standard pair. Geometry reports `no_room` for
insufficient endcap or well clearance or diffusion beyond the tap reach (6 µm
on sky130, 20 µm on gf180mcu), and `gate_conflict` when two gates share a
column without sharing a net or sit closer than their poly stems and landing
pads. The scheduler constrains columns through shared strips only, so unpaired
gates of the two strips can land on one column; that is the scheduler's to
resolve.

## Routing grid

`klayout_tools.cmos_row_grid.build_row_grid` turns the completed geometry
handoff's cell box, M1/M2 access boxes and obstacles into the legal M1/M2
nodes, wire edges and via edges a row router may use, in the row's own DBU.
It is a library call that returns `klt.cmos_row.grid/1`; it runs no DRC.

```python
from klayout_tools.cmos_row_grid import build_row_grid

grid = build_row_grid(
    pdk="sky130",
    variant="sky130A",
    dbu_um=0.001,
    bounds_dbu=[0, 0, 5000, 3300],
    access=[{"net": "Z", "layer": "met1.drawing", "box_dbu": [2300, 1500, 2700, 1800]}],
    obstacles=[
        {"layer": "met1.drawing", "box_dbu": [0, 3000, 5000, 3300], "net": "Vp"}
    ],
    net="Z",
)
```

The required keyword arguments select the family (`sky130` or `gf180mcu`), the
PDK variant (`sky130A`; `gf180mcuA` to `gf180mcuD`), the DBU scale and the cell
box. `access` entries are `{net, layer, box_dbu}` on M1 or M2; their other keys
are ignored. `obstacles` entries are `{layer, box_dbu, net}` on M1, M2 or the
cut, with `net` null for an unowned obstruction. Layers are named as the deck
names them: `met1.drawing`, `met2.drawing`, `via.drawing`; `Metal1`, `Metal2`,
`Via1`. `net` names the net being routed. An access box is metal owned by its
net, so it blocks every other net on its own layer exactly as an obstacle does,
and need not be repeated in `obstacles`. The routed net may join its existing
metal and reuse an exactly coincident cut. Every distinct cut must meet cut
spacing regardless of ownership. Omitting `net` makes all entries block.
`wire_width_dbu` sets an exact width per layer name.

The result is JSON-serializable and depends only on the input sets. `xs` and
`ys` are track coordinates. Each access box gets its nearest aligned centre
candidate within the wire bounds and strictly inside the box, if one exists.
Candidates at lower coordinates take priority when two are closer than
`pitch_dbu`. A uniform grid centred on the cell fills the remaining space.
`nodes` lists `{id, layer, x_dbu, y_dbu}` for every crossing whose wire square
lies inside the box and clears every blocking obstacle on its layer. `wire_edges` lists `{a, b}`
between adjacent nodes whose wire rectangle is legal as well. `via_edges` lists
`{lower, upper}` at the crossings where both landing pads and the cut are legal.
`access` repeats each entry with the nodes strictly inside its box, in input
order. An empty `nodes` list means the grid has no access to that terminal for
this `net`; every entry owned by another net is empty. `rules` cites every
modelled rule with its official id, its value in micrometres and in DBU, the
curated deck rule it is read from or null, its source, the variant and, for the
wide-metal rules, the width threshold.

The grid takes its dimensions from the rules, not from a requested pitch.
`klayout_tools.cmos_row_rules` holds the cited table and resolves it for one
scale (`resolve_row_rules`); `build_row_grid` adds the geometry:

- The pitch is the largest `pad + space` over the two metals, where the landing
  pad is the fixed via grown on every side by the largest enclosure-family value
  on that metal (sky130 `via.5a` / `m2.5`; gf180mcu `V1.3c` / `V1.3d` / `V1.4b` /
  `V1.4c`). Adjacent tracks therefore clear each other with wires or pads, on
  either metal and in either direction, and every via edge is legal however the
  router turns or ends the wire there. At 0.001 µm/DBU this gives 460 DBU on
  sky130 and 660 DBU on gf180mcu.
- Spacing depends on width. When either the grid shape or the obstacle is wider
  than the family threshold (sky130 3 µm, `m1.3ab` / `m2.3ab`; gf180mcu 10 µm in
  both length and width, `M1.2b` / `M2.2b`), the wide-metal space replaces the
  plain one. The width test acts on the union of foreign and unowned metal on
  each layer, including terminals. Abutting or overlapping tiles give the
  same clearance as their union. A rectangle exactly at the threshold uses
  ordinary spacing.
- Both families require vertices on a 0.005 µm manufacturing grid. For a track
  coordinate `c` and a wire, pad or cut side `s`, the two edges are
  `c - s // 2` and `c - s // 2 + s`. The fixed cut sets the allowed centres.
  Default widths, enclosure and pitch round up far enough to keep every
  vertex on-grid in integer DBU. In `rules`, an OFFGRID rule's `value_dbu`
  gives the smallest positive integer DBU step on that physical grid.
  A requested width must meet the minimum and place both edges on-grid at
  those centres. An incompatible width raises `invalid_width`. A scale
  that cannot represent the fixed cut raises `unsupported_scale`.
- Via edges are the only M1–M2 links. Routing may join same-net metal. The
  router checks the resulting merged shape.
- Minimum area (`m1.6`, `m2.6`), minimum hole area (`m1.7`, `m2.7`), same-net
  merging and via arrays are cited or named but left to the router. Access, obstacles and widths on any other layer
  are `unsupported_layer`, never ignored.

## Routing

`klayout_tools.cmos_row_router.route_row(geometry, *, ports=(),
port_constraints=None, variant=None, max_nodes=DEFAULT_MAX_NODES)` routes a
completed `klt.cmos_row.geometry/1` on sky130 or gf180mcu. Supply the
normalized row's ordered `ports` and its `port_constraints` as in the
library example above. A geometry-only call returns an empty `ports` list.

The routing document reports one port per declaration, including supplies,
in declaration order and spelling. Each `(x_dbu, y_dbu)` is the point
on the outer face of the conductor at the named edge of `bounds_dbu`.
An exact X fixes that coordinate even between routing tracks. With a left
or right edge the X must equal that side's boundary X. All metal vertices
must fit inside the bounds and land on the manufacturing grid.

The router reserves constrained ports first, starting with those with the
fewest legal candidates. It then places the remaining ports, including when
the constraint map is empty. Candidates use the requested X or the existing
tracks along the allowed edges. The router prefers existing same-net access,
then ranks inward-facing pads by length and distance to a net access,
allowing one pitch for a change of metal. Existing access that covers the
label point can be used at a corner, with the reservation clipped to the
existing metal. Adjacent slots on one edge keep at least the larger of their
two metal spacing rules. A new pad has enough area on its own and serves as
a terminal on its metal. The original grid and its stubs can join the pad
with a jog. If a net fails to route, the router can retry the net's pad or
one that blocks a route for it. Candidates continue to satisfy the original
request. All attempts, including searches for a blocked route, share the
same node-expansion budget.

`routing_shapes(routing, pdk)` gives the routed rectangles.
`routed_layout(geometry, routing)` draws these over the geometry and its
access labels. For each reported port it adds GDS text at the exact
reported point on the label purpose of the reported conductor layer.
For M1 and M2 these purposes are 68/5 and 69/5 on sky130, and 34/10 and
36/10 on gf180mcu. `write_row_routing` writes the completed layout.

* **Nets and terminals.** Every net with two or more distinct terminal
  boxes is routed. A single access box can thus route to a new boundary
  pad. An undeclared single-terminal net draws nothing.
* **Grid and stubs.** Each net routes on the `build_row_grid` its handoff
  gives it, clear of the row's static conductors. A terminal no track node
  lies in is reached by a *stub* to the point nearest the pad midpoint that
  aligns wire, cut and landing vertices with the manufacturing grid. A stub
  is one wire along a track or two wires along the pad's centre line and then
  along a track for at most one pitch. A via may land at the same centre,
  with the same stubs on M2. A bend costs an extra pitch and a wire that runs
  beside its own pad another, so straight stubs inside the pad come first.
* **Search.** A net's terminals are joined by a tree of shortest paths over
  the grid: a wire costs its length and a via one pitch, so a detour under a
  pitch beats a via, and ties break by node index. A tree that runs into a
  dead end is grown again from each other terminal. Two shapes of one net
  closer than the spacing rule without touching would be a notch or an
  isolation violation, since DRC does not know nets: a path that leaves one
  loses the edges behind it and is searched again, and the finished route is
  checked on the merged metal of each layer, together with the metal the
  geometry drew for that net. Two cuts of one net keep the cut spacing from
  each other in the same way. The same check enforces each metal's minimum
  area (`m1.6` / `m2.6`, `M1.3` / `M2.3`, now resolved in `cmos_row_rules`).
  It also measures the merged metal, port pads included, for a neck under the
  minimum width (shapes that only overlap at a corner) and, on sky130, for an
  enclosed hole under the minimum hole area (`m1.7` / `m2.7`). gf180mcu's
  curated deck has no metal hole-area rule. A port pad that fails this check
  retries another candidate.
* **Negotiation.** Nets share the row by negotiated congestion
  (`cmos_row_negotiate`). Each net first routes alone, so two may draw metal
  that conflicts. While any wire, pad or cut of one net is within the spacing
  rule of another's, a new **round** rips up every net and reroutes it in
  lexical order against the others' latest routes. An edge of base cost `w`
  then costs `w * (1 + h(a) + h(b)) * (4 + (round + 3) * c)`: `c` is the
  number of other nets whose metal or cuts it does not clear, and `h(p)`
  counts the conflicting edges that ended at the grid point `p` in earlier
  rounds. `h` is shared by all nets and only grows, so a contested place gets
  dearer until a net that has another way takes it. A net whose prices leave
  it no legal tree keeps its last route for that round.
* **Bound.** Each placement gets at most **50 rounds** after the first
  (`cmos_row_negotiate.MAX_ROUNDS`). If conflicts remain, an implicated port
  can retry or report `infeasible_port` when it exhausts its candidates. A
  failure with no implicated port reports `unroutable`. `max_nodes` counts
  the node expansions of every search. Reaching it reports `search_limit`.
  The default is 100,000; the rows in the tests need under 10,000.
* **Output.** `wires` are the merged rectilinear runs
  `{net, layer, start_dbu, end_dbu, width_dbu}`, one axis apart, whose
  rectangle spans `start - width // 2` to `end + width - width // 2` on the
  moving axis. `vias` are `{net, lower_layer, cut_layer, upper_layer,
  cut_box_dbu, lower_box_dbu, upper_box_dbu}` with the fixed cut and the
  two landing pads. Identical input gives the identical document.

The six in-tree rows of `tests/cmos_row_geometry_support.py` and the
transmission-gate mux with its select inverter route on both families. Slot
selection and joint routing are deterministic heuristics. A failed route
describes the access and paths the router tried.

## Errors and reusable fixtures

Catch `RowError` and inspect `exc.code`. The planner raises `RowPlanError` and
the scheduler `RowScheduleError`, both `RowError` subclasses, and repeat
`duplicate_device` and the input codes for hand-built documents that fail the
same checks. The exception message gives the
offending card, option or reference where available. File I/O errors propagate
as ordinary Python exceptions.

| Code | Condition |
| --- | --- |
| `invalid_subcircuit` | Missing target, duplicate declaration, malformed or unterminated subcircuit block. |
| `unsupported_pdk` | Family outside the two supported tables. |
| `ambiguous_model` | An M model has no polarity binding for this PDK, or an X primitive name also names a local subcircuit. |
| `unsupported_device` | Non-MOS card, X call outside the curated MOS table, or unrepresented instance parameter or multiplicity. |
| `invalid_dimension` | Absent W/L, invalid literal, non-finite or non-positive size or DBU scale, or size that underflows or rounds to zero DBU. Scheduler: a `dbu_um` that is not a positive finite number, or a `w_dbu` / `l_dbu` that is not a positive integer. |
| `unsupported_connectivity` | Unsupported directive or terminal count, invalid or repeated port, unresolved rail/body role, coincident rails, missing polarity, or explicit B inconsistent with its assigned body. |
| `duplicate_device` | Two occurrences have the same case-insensitive full ID. |
| `invalid_order` | A supplied order fails to enumerate one polarity's devices exactly once. |
| `invalid_port_constraint` | Malformed declarations or requests, including an unknown port reference, invalid edge, unsupported key, or fractional DBU X. |
| `infeasible_port` | A declared port lacks net access, its exact X and edge admit no legal access, its slot conflicts with reserved access, or its pad prevents its own or another net from routing. The message identifies the port and names the other ports for a slot conflict. Placement and routing return no partial document. Node-budget exhaustion raises `search_limit`. |
| `invalid_input` | Planner: the document is not a `klt.cmos_row.input/1` input with well-formed devices and `n` / `p` pinned orders. Scheduler: not a `klt.cmos_row.input/1` input with a device list of well-formed devices. |
| `pinned_adjacency_conflict` | Two pinned neighbors cannot share a common net without a break. The message names the polarity and the pair. |
| `search_limit` | Planner: the `max_nodes` budget ran out before the optimum was proven. Router: the node expansions of all rounds ran past `max_nodes`. No plan or route is returned. |
| `invalid_limit` | `max_nodes` is not a non-negative `int` (planner and router). |
| `narrow_width` | Scheduler: a device's `w_dbu` is below the deck's diffusion width rule for the voltage column of its model or of the diffusion segment it shares. The message gives the deficit in DBU and, for a segment, names the Dualgate device. |
| `invalid_plan` | Scheduler: not a `klt.cmos_row.plan/1` consistent with the input. Rows must list each device once with opposite S and D labels, breaks must name later devices once, neighbors that share diffusion must present one net, and each pair must name one n and one p device of its net that no other pair uses. |
| `alignment_conflict` | Scheduler: two gate pairs cross, so the n order of their devices opposes the p order and no schedule aligns both. The message names both pairs. No geometry is returned. |
| `unsupported_variant` | A PDK variant outside the family's supported list. |
| `unsupported_model` | Geometry: the selected model needs a different stack or marker. |
| `invalid_geometry` | Grid: a box that is not four integer DBU with positive area inside the cell box, or an access or obstacle entry that is not an object. Router: not a `klt.cmos_row.geometry/1` document with `access` and `obstacles` lists. Geometry: a document that is not a `klt.cmos_row.geometry/1` schedule of this input, a mismatch in device membership, size or terminal connectivity, or a channel below the poly width minimum. |
| `offgrid_dimension` | Geometry: an `l_dbu` that is not a multiple of two manufacturing grids or a `w_dbu` that is not a multiple of one, so the channel cannot be centred on the grid. |
| `gate_conflict` | Geometry: two gates share a column without a net, or sit closer than their poly stems and landing pads need. The message names both devices, their nets and columns. |
| `invalid_net` | An empty net name where one is required. |
| `invalid_width` | A requested wire width is below minimum, non-integer, or incompatible with the cut centre and manufacturing grid. |
| `unsupported_layer` | An access entry, obstacle or width on a layer other than the two metals and the cut. |
| `unsupported_scale` | Grid: a DBU scale that cannot express the fixed via size exactly. Geometry: a DBU scale that does not divide the manufacturing grid. |
| `no_room` | Grid: a cell axis has no aligned track where the wire widths fit. Geometry: a schedule that leaves a gate no endcap under the p strip, the n strip less than the well clearance, a tie band too narrow for a contact, or diffusion outside tap reach. |
| `deck_rule_mismatch` | A curated deck rule the grid reads is missing from the deck. |
| `unroutable` | Router: a net that cannot route alone (a terminal no track node or stub reaches, no legal path on the grid joining a terminal to its net, two shapes of one net closer than the spacing rule without joining, two of its cuts closer than the cut spacing, or a shape under the metal's minimum area), or a route that still conflicts with another net's after 50 rounds of negotiation. The message names the net and, for a terminal or path failure, the terminal; for a conflict, both nets and the place. No partial route is returned. |

The reusable [sky130 fixture](../../tests/data/cmos_row/sky130.spice) and
[gf180mcu fixture](../../tests/data/cmos_row/gf180mcu.spice) both declare
`pair Z Bias Vp Vn Pb Nb`. They exercise mixed device sizes, a shared
diffusion net, repeated gates and independently named body contacts. The
[contract tests](../../tests/test_cmos_row.py) give the expected occurrence
IDs, terminal maps and dimensions for consumers of either fixture. They
also compare both cells with the existing KLayout-backed netlist digest. The
[planner tests](../../tests/test_cmos_row_plan.py) pin the witness scores and
tie-breaks, and the [oracle tests](../../tests/test_cmos_row_plan_oracle.py)
compare the planner with an exhaustive enumeration over small graphs. The
[schedule tests](../../tests/test_cmos_row_schedule.py) pin both fixtures'
geometry, the [error tests](../../tests/test_cmos_row_schedule_errors.py) pin
its diagnostics, and the [schedule oracle](../../tests/test_cmos_row_schedule_oracle.py)
compares each small schedule with every legal one at a coarse DBU. The
[geometry tests](../../tests/test_cmos_row_geometry.py) check the completed
sky130 rows' continuity, stack, ties and access, and the
[geometry DRC tests](../../tests/test_cmos_row_geometry_drc.py) run the
curated deck, `tap_distance` and the router grid on them. The
[gf180mcu geometry tests](../../tests/test_cmos_row_geometry_gf180mcu.py) do
both for gf180mcu and measure the rules its curated deck omits.

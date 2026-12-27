# Complementary CMOS row contract, version 1

`klayout_tools.cmos_row.normalize_spice_row` reads one named leaf cell into a
JSON-serializable `RowInput`. A device occurrence keeps its own ID throughout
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
    port_constraints={"Bias": {"edge": "top", "x_dbu": 17}},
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
| `klt.cmos_row.geometry/1` | `bounds_dbu` is the cell box. `access` lists `{net, layer, box_dbu, device_id, terminal}` for device contacts and `{net, layer, box_dbu, role}` for rail or body contacts (`role` is `vdd`, `vss`, `n_body` or `p_body`). Access to shared diffusion can associate the same box with both occurrences. `obstacles` lists `{layer, box_dbu, net}` with a net name for a conductor or null for an unowned obstruction. |
| `klt.cmos_row.routing/1` | `wires` lists rectilinear segments `{net, layer, start_dbu, end_dbu, width_dbu}`. `vias` lists `{net, lower_layer, cut_layer, upper_layer, cut_box_dbu, lower_box_dbu, upper_box_dbu}`. `ports` lists achieved `{name, layer, edge, x_dbu, y_dbu}` in input port order. |
| `klt.cmos_row.report/1` | `ports` copies the achieved locations from routing. `width_dbu` is the geometry box's X span. `break_counts` gives the lengths of the two break lists keyed by polarity. `orientations` carries the plan's ordered `rows`. `gate_pairs` reports the aligned device occurrences and their nets, and `aligned_pair_count` is its length. |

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
The current library entry point is independent of CLI and GDS execution.
Planning, geometry, routing, physical feasibility and integration are tracked
in #11295–#11302.

## Errors and reusable fixtures

Catch `RowError` and inspect `exc.code`. The exception message gives the
offending card, option or reference where available. File I/O errors
propagate as ordinary Python exceptions.

| Code | Condition |
| --- | --- |
| `invalid_subcircuit` | Missing target, duplicate declaration, malformed or unterminated subcircuit block. |
| `unsupported_pdk` | Family outside the two supported tables. |
| `ambiguous_model` | An M model has no polarity binding for this PDK, or an X primitive name also names a local subcircuit. |
| `unsupported_device` | Non-MOS card, X call outside the curated MOS table, or unrepresented instance parameter or multiplicity. |
| `invalid_dimension` | Absent W/L, invalid literal, non-finite or non-positive size or DBU scale, or size that underflows or rounds to zero DBU. |
| `unsupported_connectivity` | Unsupported directive or terminal count, invalid or repeated port, unresolved rail/body role, coincident rails, missing polarity, or explicit B inconsistent with its assigned body. |
| `duplicate_device` | Two occurrences have the same case-insensitive full ID. |
| `invalid_order` | A supplied order fails to enumerate one polarity's devices exactly once. |
| `invalid_port_constraint` | Port reference, edge, constraint keys or integer X is invalid. |

The reusable [sky130 fixture](../../tests/data/cmos_row/sky130.spice) and
[gf180mcu fixture](../../tests/data/cmos_row/gf180mcu.spice) both declare
`pair Z Bias Vp Vn Pb Nb`. They exercise mixed device sizes, a shared
diffusion net, repeated gates and independently named body contacts. The
[contract tests](../../tests/test_cmos_row.py) give the expected occurrence
IDs, terminal maps and dimensions for consumers of either fixture. They
also compare both cells with the existing KLayout-backed netlist digest.

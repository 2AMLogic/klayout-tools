# `klt power`

Extract a routed layout's power grid as a resistive network (nodes +
segment resistances), solve it for static (DC) IR drop, and emit a per-net
EM (electromigration) current-density verdict — issues
[#844](https://github.com/2AMLogic/klayout-tools/issues/844) (Phase 1a),
[#845](https://github.com/2AMLogic/klayout-tools/issues/845) (Phase 1b),
[#846](https://github.com/2AMLogic/klayout-tools/issues/846) (Phase 1c), and
[#1320](https://github.com/2AMLogic/klayout-tools/issues/1320) (Phase 2, the
activity-weighted current mode) of the power/IR-drop + EM signoff epic
[#712](https://github.com/2AMLogic/klayout-tools/issues/712).

```
klt power <file> <spec> [--top <cell>] [--deck <name> [--resistance-corner nominal|high|low]] [--max-ir-iterations N] [--progress | --no-progress] [--format text|json]
```

- `<file>` — path to a routed GDSII (`.gds`) or OASIS (`.oas`) layout, e.g.
  a `klt place-and-route` output.
- `<spec>` — path to a JSON **spec file** (see "Spec file" below): the
  power nets to extract, the metal/label layer stackup, the vias bridging
  it, and — to ask for an IR-drop solve — the supply `pads` and the
  per-instance `current_model`.
- `--top` — top cell to analyse when the stream has more than one
  (**required** in that case — like `klt mom`, `klt power` needs exactly
  one root to analyse, unlike `klt layers`, which defaults to summing
  across every top cell).
- `--deck` — a built-in parasitics deck name (the `klt extract --deck`
  name space, e.g. `gf180mcu`). With it, `vias[].resistance_ohm` becomes
  **optional**: a via that omits it is defaulted from the deck's per-cut
  resistance (issue [#3400](https://github.com/2AMLogic/klayout-tools/issues/3400);
  data from #3053). An explicit spec `resistance_ohm` — including `0` —
  always wins. Without `--deck`, `resistance_ohm` stays required and the
  output is unchanged.
- `--resistance-corner` — `nominal` (default), `high` or `low`: which of the
  deck's published interconnect-resistance corners defaults a via. Not
  `klt stackup --corner` (a tech-LEF min/nom/max corner). Requires `--deck`
  (an error otherwise, never silently ignored).
- `--max-ir-iterations` — a positive integer capping the IR solve's
  conjugate-gradient iterations per component (issue
  [#11561](https://github.com/2AMLogic/klayout-tools/issues/11561)). An
  island that runs out is reported `unsolved_reason: "not_converged"` with
  `null` voltages and currents, named in `warnings`, and the rest of the
  report is still emitted — the run ends instead of grinding on until it
  is killed. Overrides the spec's `max_ir_iterations`; without either, the
  solver's own cap (`max(500, 10 * unknowns)`) applies, which does not
  bound run time in practice.
- `--progress` / `--no-progress` — a solve running longer than 5 s writes
  one line per 10 s to **stderr** naming the net and island, the iteration
  count and the current relative residual, then a closing line
  (`finished ...` or `stopped unconverged ...`); stdout stays the pure
  response and a sub-second solve prints nothing. On by default (issue
  #11561).
- `--format` — `text` (default, a human-readable summary) or `json`.

The command is headless (`klayout.db` batch API only, no GUI) and safe to
run in CI, with no external engine dependency (unlike `klt mom`, this does
not need the `klt_mom_native` Rust extension).

## Phase scope: what `klt power` is, and what has landed

`klt power`'s full, intended interface (per epic #712) is:

- **JSON in**: a routed layout, a power-net definition, and a per-instance
  current model.
- **JSON out**: an IR-drop map, the worst-case droop, and a per-net EM
  (electromigration) verdict citing the PDK's current-density limit.

Four phases have landed:

- **#844, Phase 1a — the interface and the resistive-network extraction.**
  The spec file's `power_nets`/`stackup`/`vias` *are* the power-net
  definition; the response's `networks[].islands[].nodes`/`edges` are the
  resistive network.
- **#845, Phase 1b — the static IR-drop solve.** The spec file's `pads`
  (where the supply is delivered) and `current_model` (what each instance
  draws) are the remaining inputs; the response's `ir_drop_map` and
  `worst_case_droop_mv` are the IR-drop map and worst-case droop. A spec
  that declares neither `pads` nor `current_model` still runs
  extraction-only, and both response fields are `null` — there is nothing
  to solve.

- **#846, Phase 1c — the per-net EM current-density verdict.** Each
  `stackup`/`vias` entry may additionally declare its own EM
  (electromigration) current-density limit
  (`current_limit_a_per_um`/`current_limit_a`) plus a free-text
  `current_limit_source` citation; the response's `em_verdict` compares
  every solved edge's branch current
  (`ir_drop_map.nets[].islands[].edges[].current_a`) against its own cited
  limit and rolls the result up per net.

- **#1320, Phase 2 — the activity-weighted current mode.** A
  `current_model.instances[]` entry may set an `activity` object
  (`toggle_rate_hz` × `capacitance_f` × `vdd_v`, a synthesis/P&R
  switching-activity estimate) instead of a static `current_a` — see
  "Activity-weighted current mode" below. This is additive to Phase 1b's
  static-only model: a spec that only ever sets `current_a` behaves exactly
  as before.

Per [`docs/json-contract.md`](../json-contract.md)'s additive-envelope
design, 1b's, 1c's, and Phase 2's new fields needed **no `schema_version`
bump** — every field an earlier phase promised is unchanged.

## Why a named net is (usually) several disconnected islands, not one mesh

`klt place-and-route` (issue #700) deliberately runs **no PDN (power-grid)
generation** — see `place_and_route.py`'s own "Deliberately out of scope for
this v1" note. A routed design's power/ground geometry is therefore
whatever the standard-cell rows themselves contribute: typically many
un-strapped per-row rail segments, not one continuous mesh from pad to
every cell. `klt power` reports this as-is — every electrically distinct
cluster sharing a power net's name is its own **island**
(`networks[].islands[]`) — because that is exactly the real electrical
topology the IR-drop solve needs: an un-strapped island has no path to a pad
and cannot be solved for droop without saying so plainly (it is reported
`solved: false` with `unsolved_reason: "no_pad"`, never guessed at).
This is not a defect in the extraction; it is what a PDN-free routed design
actually looks like. See "Worked example" below, where the real
`gcd` corpus fixture resolves to 17 separate `VPWR` islands and 17
separate `VGND` islands.

## Spec file

The spec file is a JSON object:

```json
{
  "power_nets": ["VPWR", "VGND"],
  "stackup": [
    {
      "name": "met1",
      "layer": "68/20",
      "label_layer": "68/5",
      "sheet_resistance_ohm_per_sq": 0.1
    },
    {
      "name": "met2",
      "layer": "69/20",
      "label_layer": "69/5",
      "sheet_resistance_ohm_per_sq": 0.05
    }
  ],
  "vias": [
    {
      "name": "via1",
      "layer": "68/44",
      "between": ["met1", "met2"],
      "resistance_ohm": 2.0
    }
  ],
  "pads": [
    { "name": "vdd0", "net": "VPWR", "x_um": 0.0, "y_um": 0.5, "voltage_v": 1.8 },
    { "name": "vss0", "net": "VGND", "x_um": 0.0, "y_um": 2.5, "voltage_v": 0.0 }
  ],
  "current_model": {
    "supply_net": "VPWR",
    "ground_net": "VGND",
    "instances": [
      { "name": "u1", "x_um": 10.0, "y_um": 0.5, "current_a": 2e-4 }
    ]
  }
}
```

- `power_nets` (required, non-empty array) — the nets to extract, e.g.
  `["VPWR", "VGND"]`. Duplicate names are silently deduplicated (first-seen
  order). Each entry is either:
  - a **bare string** — matched against the labels the layout's own nets
    carry, *not* only against a net's full name (see "Matching a power net"
    below), or
  - an **object** `{"name": "<net>", "match": "label" | "exact"}` —
    `"label"` is the default and identical to the bare-string form;
    `"exact"` restricts matching to a net whose whole (comma-joined) name
    is exactly `name`.

  The `name` is the key everything downstream uses: `pads[].net`,
  `current_model`'s `supply_net`/`ground_net`, the response's own
  `power_nets[]` and `networks[].net`. It is always the string you asked
  for, never KLayout's internal name for whatever net matched.
- `stackup` (required, non-empty array) — each entry declares one metal
  role:
  - `name` (string, required) — the role's own name, referenced by `vias[]`
    below and echoed in every node/edge this role contributes.
  - `layer` (string, `"<layer>/<datatype>"`, required) — the GDS layer to
    read this role's drawn geometry from.
  - `label_layer` (string, `"<layer>/<datatype>"`, optional) — the GDS
    layer carrying this role's own pin/net-name text (the routed layout's
    own label convention, e.g. sky130's `met1.pin`/`68/5` datatype). **At
    least one `stackup` entry must set this** — otherwise no net in the
    layout can ever be matched by name. A role with no `label_layer` still
    contributes geometry to whatever net a via connects it to (see
    "Worked example" below and `tests/test_power.py`'s
    `test_run_power_via_bridged_island_has_metal_and_via_edges`).
  - `sheet_resistance_ohm_per_sq` (number, required, `>= 0`) — this role's
    sheet resistance, ohms per square, used to turn a merged rail
    polygon's length/width into a resistance (see "Resistor-network model"
    below).
  - `current_limit_a_per_um` (number, optional, `>= 0`) — this role's own
    EM (electromigration) current-density limit, expressed the same way a
    real PDK's own tech LEF already expresses it: amps per micron of the
    merged rail's own cross-width, **not** per unit area (see "EM
    current-density verdict" below). Omitted by default — a role with no
    limit declared simply contributes edges with `current_limit_a: null`,
    which `em_verdict` counts as unchecked, never guessed at.
  - `current_limit_source` (string, optional) — a free-text citation of
    exactly where `current_limit_a_per_um` came from (e.g. a PDK doc/rule
    name), echoed back on every edge's `em_verdict` entry. See "Worked
    example" below, which cites a real sky130 `.tlef` `DCCURRENTDENSITY`
    line this way.
  - `sheet_resistance_source` (string, optional) — the same citation
    convention for `sheet_resistance_ohm_per_sq`: a free-text note of which
    techfile line, foundry doc or corner variant the number came from,
    echoed on every metal edge this role contributes as
    `islands[].edges[].resistance_ohm_source` (issue #5791), `null` on the
    edges of a role that declared none.
- `vias` (optional array, default `[]`) — each entry bridges two `stackup`
  roles:
  - `name` (string, optional, defaults to `"via<index>"`) — echoed in every
    edge this via contributes.
  - `layer` (string, required) — the GDS layer carrying this via's drawn
    geometry.
  - `between` (array of exactly two distinct `stackup` names, required) —
    which two metal roles this via connects.
  - `resistance_ohm` (number, required unless `--deck` is given, `>= 0`) — this via's
    **per-cut** resistance. Each merged via shape is priced at
    `resistance_ohm / n_cuts` (see `cut_size_um`/`cut_space_um` below and
    "Scope and limitations"); without those keys `n_cuts` is 1, so the value
    is used verbatim per shape.
  - `cut_size_um` / `cut_space_um` (numbers `> 0`, optional, both or neither,
    issue #3401) — the cut layer's drawn cut size and cut-to-cut spacing in
    µm. With them a merged via polygon holds
    `n_cuts = max(1, floor((W+s)/(c+s)) * floor((H+s)/(c+s)))` cuts, where
    `W×H` is its bounding box, `c = cut_size_um` and `s = cut_space_um`; a
    non-rectangular polygon falls back to `max(1, floor(area / (c+s)²))` and
    adds a `warnings` entry. The edge's resistance is `resistance_ohm /
    n_cuts`. The parasitics deck does not supply cut geometry (its per-cut
    rows carry resistance only), so this comes from the spec.
  - `current_limit_a` (number, optional, `>= 0`) — this via role's own EM
    limit. Unlike a metal role's `current_limit_a_per_um`, a real PDK's
    `DCCURRENTDENSITY` for a via/cut layer is already a flat per-shape
    amperage (e.g. sky130's `.tlef` "mA per via"), so this value applies
    verbatim to every merged via edge this role contributes — no width
    term, matching the existing `resistance_ohm` "one merged via polygon =
    one resistor" model.
  - `current_limit_source` (string, optional) — same citation convention as
    a `stackup` entry's, above.
  - `resistance_ohm_source` (string, optional) — the citation convention for
    `resistance_ohm` (issue #5791), echoed on every via edge this role
    contributes as `islands[].edges[].resistance_ohm_source`, `null` when
    the role declared none. Only meaningful alongside an explicit
    `resistance_ohm`: giving the citation **without** the number is an
    error — under `--deck` the number would come from the deck and the
    report's own `resistance_source` would say `deck:<name>:<corner>`, so
    the spec citation would assert false provenance. An explicit
    `resistance_ohm` (including under `--deck`) always wins over the deck,
    so an accepted citation is always truthful. Note the deliberate name:
    the report's `vias[].resistance_source` (deck-only, below) is a
    different field with a different meaning — `"spec"` or
    `"deck:<name>:<corner>"` — not this free-text citation.
- `devices` (optional array, default `[]`, issue #2260) — where a drawn
  **device body** sits on an already-declared role, so it stops being read
  as wire. Identical in shape and semantics to `klt erc`'s own `devices[]`
  (issue #2183) — the same declaration can be handed to both verbs. See
  "Device bodies are not wires" below for why this exists and what it does
  *not* claim:
  - `name` (string, optional, defaults to `"device<index>"`, must be
    unique) — echoed back in the report's top-level `devices[]`.
  - `body_layer` (string, `"<layer>/<datatype>"`, required) — the PDK's own
    device-body marker layer (gf180mcu's `Resistor`/`RES_MK`/`SAB` for a
    poly resistor, `CAP_MK`/`MIM_L_MK`/`FuseTop` for a MiM cap — the same
    markers a curated deck already uses for device recognition).
  - `on` (string, required) — the `stackup` or `vias` role that body's
    geometry is drawn on. A `stackup` role for a poly/metal body; a `vias`
    entry for a device whose bridge between two declared roles *is* the
    via-role geometry (a MiM cap's top-plate strap).
- `pads` (optional array, default `[]`) — where each power net's supply is
  actually delivered. Each pad is held at a fixed voltage (an ideal source)
  and is the boundary condition the solve is relative to:
  - `name` (string, optional, defaults to `"pad<index>"`, must be unique) —
    echoed back in `ir_drop_map.pads[]`.
  - `net` (string, required) — must be one of `power_nets`.
  - `x_um` / `y_um` (numbers, required) — the pad's position. It attaches to
    the **nearest extracted node on that net** (see "Where pads and
    instances attach" below), not to a node spliced in at that exact point.
  - `voltage_v` (number, required) — the voltage this pad holds its node at,
    e.g. `1.8` for a supply and `0.0` for a ground.
- `max_decomposition_cells` (optional positive integer, default `4096`) —
  the mesh-cell cap a non-rectangular merged polygon may need before its
  island is declared unsolved (see "When a polygon cannot be decomposed
  exactly" below; for a polygon with 45° edges it caps the vertex count).
  Raise it when a large `li1`-class polygon on a
  chip-scale layout reports `unsolved_reason` "... needs up to N mesh
  cells, over this build's 4096-mesh-cell cap": set it to at least the N
  named there and the full model solves. A value that is not an integer, is
  a boolean, or is below 1 exits `1`. Larger caps cost memory and solve
  time; the report echoes the effective value as top-level
  `max_decomposition_cells`.
- `max_ir_iterations` (optional positive integer) — the IR solve's
  iteration cap per component (issue #11561), the spec-file form of
  `--max-ir-iterations`: an island that runs out is reported
  `unsolved_reason: "not_converged"` instead of solving until the caller
  kills it. `--max-ir-iterations` overrides it. A value that is not an
  integer, is a boolean, or is below 1 exits `1`. An
  iteration cap is deliberate where a wall-time one would not be: whether an
  island solves then depends on the network alone, never on how fast the
  host is.
- `current_model` (optional object) — what each instance draws:
  - `supply_net` / `ground_net` (strings, optional) — per-model defaults for
    the instances below; each must be one of `power_nets`.
  - `vdd_v` (number, optional, `>= 0`) — a per-model default supply voltage
    for any instance's `activity.vdd_v` (below) that omits its own; the same
    default-with-per-instance-override convention `supply_net`/`ground_net`
    already use.
  - `instances` (non-empty array, required when `current_model` is present):
    - `name` (string, optional, defaults to `"inst<index>"`, must be
      unique).
    - `x_um` / `y_um` (numbers, required) — the instance's position, snapped
      to the nearest extracted node *on each of its nets independently*.
    - **Exactly one** of `current_a` or `activity` (issue #1320, Phase 2 —
      see "Activity-weighted current mode" below), giving the same
      normalised, non-negative amperage magnitude either way:
      - `current_a` (number, `>= 0`) — a **magnitude**, not a signed
        injection: the instance draws it off `supply_net` and returns the
        same current to `ground_net`. The sign convention is set by which
        net is which, so a negative `current_a` is rejected rather than
        silently reinterpreted.
      - `activity` (object) — a switching-activity estimate instead of a
        static number:
        - `toggle_rate_hz` (number, required, `>= 0`) — how many times a
          second this instance's output(s) switch.
        - `capacitance_f` (number, required, `>= 0`) — the capacitance
          switched each transition (the driven net's own load capacitance —
          typically read straight off a synthesis/P&R tool's own parasitic
          or activity report).
        - `vdd_v` (number, optional, `>= 0`) — the supply voltage; falls
          back to `current_model.vdd_v` when omitted, and is an error if
          neither is set.
    - `supply_net` / `ground_net` (strings, optional) — per-instance
      overrides of the model defaults. An instance needs a `supply_net` from
      one place or the other; `ground_net` may legitimately be absent (the
      return path is then not modelled) but must differ from `supply_net`.

A spec declaring neither `pads` nor `current_model` runs the extraction only
(`ir_drop_map` and `worst_case_droop_mv` are `null`). Declaring `pads` alone
is legal and useful — it holds each strapped island at its pad voltage with
zero droop, which is the degenerate check that the pads land where you think
they do. Declaring `current_model` alone is legal too, but nothing has a DC
path to a source, so every island reports `unsolved_reason: "no_pad"` and
its current is totalled into `ir_drop_map.unsolved_current_a`.

A `stackup`/`vias` entry naming a layer absent from the given layout is not
itself an error (a shared spec can list layers a particular fixture doesn't
use); a `power_nets` entry matching no labelled net anywhere is reported in
`warnings` rather than failing the whole run, **unless every requested net
does** — in which case the command fails (a request with zero resolved
geometry is almost certainly a layer-number/net-name mismatch, not a
legitimately empty result).

### Unrecognised spec keys are rejected (issue #2243)

`klt power` validates every spec-file object against the keys it recognises
and **rejects** anything else: a key it does not know is an error, not a
silent no-op. The run raises the verb's usual spec error naming the spec
filename and the complete field path (for example
`spec 'spec.json': unknown field 'pads[0].z_um'`), exits `1`, prints
no success report on stdout, and does so before the layout is read or any
analysis/solver runs. This applies to the top level and to every nested object
(`power_nets[]` objects, `stackup[]`, `vias[]`, `devices[]`, `pads[]`,
`current_model`, its `instances[]` and their `activity` objects). A key that is
valid in a *different* section is still unknown in the section it appears in.

**Inline annotations (`_comment`, issue #2822).** The one exception is the
exact key `_comment`, accepted in every object listed above (top level and
each entry of an array). Its value may be any JSON value (string, array,
object, number, boolean, `null`) and is opaque: it is never validated or
interpreted, keys inside it are not spec fields, and it does not satisfy any
required field of the object that carries it. The spec file is not rewritten,
so provenance hashes still cover the exact bytes you supplied. Nothing else is
exempt -- `_commment`, `_other`, `$comment` and any other key are still
rejected with the full field path.

```json
{
  "_comment": "VPWR grid, worst-case corner",
  "pads": [{"_comment": {"why": "pad on the west edge"}, "net": "VPWR",
            "x_um": 0, "y_um": 0, "voltage_v": 1.8}],
  "current_model": {
    "_comment": ["estimated from post-synthesis power report"],
    "supply_net": "VPWR", "ground_net": "VGND", "vdd_v": 1.8,
    "instances": [{"_comment": "clock buffer", "x_um": 1, "y_um": 1,
                   "current_a": 0.1}]
  }
}
```

The reason is version skew: a spec written against a newer `klt` that carries a
field this build predates would otherwise run green and report the older
semantics, indistinguishable from a spec that never asked for the field. Upgrade
`klt` to use such a field; do not rely on it being ignored. Optional supported
fields, their defaults, and the shape of the JSON report are unchanged.

### Matching a power net

`klt power` names a net from the text labels attached to its geometry, via
`LayoutToNetlist`. A net carrying **more than one** label is named after
*all* of them, comma-joined — a chip-level `VDD_CORE` bus that lands on a
pad cell's own `DVDD` bond-pad plate (the entire point of a PDN) becomes the
single net `DVDD,VDD_CORE`.

So matching is by **label carried**, not by full name:

| `power_nets` entry | Matches net `VPWR` | Matches net `DVDD,VDD_CORE` |
| --- | --- | --- |
| `"VDD_CORE"` | no | **yes** (carries that label) |
| `"DVDD"` | no | **yes** (carries that label) |
| `"DVDD,VDD_CORE"` | no | yes (whole name) |
| `{"name": "VDD_CORE", "match": "exact"}` | no | **no** (whole name differs) |
| `"VPWR"` | yes | no |

A single-labelled net behaves exactly as it always has: `"VPWR"` matches the
net named `VPWR` and nothing else. Reach for `"match": "exact"` only when
two genuinely different nets in the same layout deliberately share a label
and you need to address one of them by its full name.

**A zero-match diagnostic names the nets that *are* there.** Both the
per-net `warnings` entry and the "none of the requested `power_nets`
matched" error list the net names the run actually saw (up to 20, then
`... (+N more)`), so a name mismatch reads as a name mismatch instead of
sending you to re-check layer/datatype numbers that were right all along:

```text
power net 'VDD_CORE' matches no labelled net in this layout -- nets actually
present: 'DVDD,VDD_CORE', 'VSS'; check 'power_nets' against the layout's own
pin/label text (a 'power_nets' entry matches a net that *carries* that label,
so 'VDD_CORE' matches a net named 'DVDD,VDD_CORE'), and that at least one
'stackup' entry's 'label_layer' actually carries it
```

## Resistor-network model (MVP, stated plainly)

Connectivity is traced with `klayout.db.LayoutToNetlist`, used purely for
wire/via connectivity — no device recognition is registered, unlike `klt
extract`'s deck-based extraction (but see "Device bodies are not wires"
below, which lets a spec declare where a drawn device body sits so it stops
reading as wire). This is the same API `extract.py`'s own metal/via
connectivity graph uses, scoped down to only the layers this spec declares.

- Each metal role's net geometry (`LayoutToNetlist.polygons_of_net`,
  merged into maximal polygons) becomes **one metal edge per *rectangular*
  merged polygon**, between two endpoint nodes placed at the polygon's ends
  along its longer axis:
  `resistance_ohm = sheet_resistance_ohm_per_sq * length_um / width_um`.
  Every merged polygon in this command's own real-fixture validation (the
  `gcd` corpus fixture below, a genuine `klt place-and-route` output) is an
  axis-aligned box, matching this model exactly. The two numbers the model
  consumed are reported on every metal edge — `length_um` and `cross_um`
  (that formula's `width_um`) — so a suspicious resistance can be audited
  against the geometry it was computed from (issue #2345).
- A **non-rectangular** merged polygon — the normal shape of a real PDN
  ring, or of any L/T/comb-shaped bus — is **decomposed, not
  approximated**. See "Non-rectangular segments" below.
- A merged polygon with **45° edges** (a mitred bus, a diagonal strap) is
  modelled along its **centrelines**. See "45-degree segments" below.
- Each via role's net geometry becomes **one via edge per merged via
  polygon**, connecting, on each of the two metal roles it bridges, the node
  *nearest* (straight-line distance) the via's center **among the nodes of
  the merged polygon that via actually lands on** — not a true T-junction
  split of the rail it taps partway along, and never a node on some other
  polygon of the same net that happens to be closer. A via edge reports the
  merged polygon's area as its `area_um2` (issue #2345) — no length/width,
  since the flat per-shape model applies to the merged shape as a whole —
  making the per-cut-vs-per-merged-polygon caveat below visible in data
  rather than only in prose. See "Scope and limitations" for what this
  approximates away.
- Every island's emitted network is **one connected component**, matching
  the one island the connectivity model found. When it is not — a via layer
  the spec never declared, or one whose `between` roles do not name the
  layers it really joins — that is reported in `warnings`, because nodes
  stranded off the pad's component are silently dropped from both the droop
  and the EM verdict.

Node/edge ids (`n0`, `n1`, ... / `e0`, `e1`, ...) are scoped **per island**,
not globally unique across the whole response — a later per-island IR-drop
solve consumes one island at a time, so this is the natural granularity;
re-derive a globally unique key as `(net, island_id, id)` if you need one.

### Non-rectangular segments: decomposed, or declared unsolved

A merged polygon that is not a rectangle, and whose edges are all horizontal
or vertical, is cut into the grid of rectangles
formed by extending every one of its own vertex coordinates across it, and
**each rectangle becomes its own resistor**:

- a **centre node** per rectangle,
- a **port node on every boundary it shares** with a neighbouring rectangle
  (one node, shared by both — that is what ties the sub-segments together),
- a **terminal port node at each free end of its longer axis**, so the arm's
  real extremity is still where a pad or a load attaches, and
- one edge per centre-to-port pair, at
  `sheet_resistance_ohm_per_sq * (half the rectangle's extent along the flow
  direction) / (its conducting width across that direction)`.

Each arm therefore contributes its own length at its own drawn width. A
`warnings` entry records that it happened and how many sub-segments came out
of it:

```text
power net 'VDD_CORE' island 'VDD_CORE#0': 1 non-rectangular segment(s)
decomposed into 3 rectangular sub-segment(s) -- resistance is modelled per
sub-segment, not from a bounding box
```

**Why this is not a bounding box.** Before this, such a polygon became one
resistor sized by its bounding box. For an L-shaped bus with 20 µm arms
inside a 100 × 100 µm bounding box that is **one** square of metal
(`100/100`) instead of the ~9 squares the metal is actually drawn as —
understating resistance and droop roughly nine-fold, and overstating the
per-edge EM limit (which scales with the same cross-width). The error was
one-directional and always toward "looks fine", which is the worst
direction for a signoff verdict, and it was silent apart from a `warnings`
line. Manhattan per-row rails — what the command was originally validated
against — are unaffected: they are already rectangles and take the
single-edge path above, byte-identical to before.

**When a polygon cannot be decomposed exactly**, the island it belongs to is
reported as **unsolved** rather than approximated: `islands[].unsolved_reason`
is a non-null string, `nodes`/`edges` are empty, `node_count`/`edge_count`
are `0`, and a `warnings` entry says so. Two cases reach this:

- the polygon has edges that are **not axis-aligned** and the centreline
  model below cannot cover it, or
- its grid would exceed the spec's `max_decomposition_cells` cap (default
  4096) — a pathological, thousands-of-vertices segment would otherwise
  explode into a network no consumer can read. Raise the field to solve it.

An unsolved island still counts toward `island_count` (the geometry is real;
only its resistor model is missing), contributes no nodes for a pad or an
instance to attach to, and contributes no edges for the EM verdict to check.
Refusing is deliberate: an IR/EM verdict that is *absent* is recoverable,
one that is quietly optimistic is not.

#### 45-degree segments: a centreline model (issue #11992)

45° geometry has no exact decomposition into rectangles, so a merged polygon
with any diagonal edge (an *octilinear* polygon: every edge a multiple of 45°)
is modelled as a graph of centrelines instead:

1. Every **straight run** is found: a rectangle, in any of the four
   octilinear directions, whose two long sides are both polygon boundary.
2. What the runs do not cover (a mitre wedge, a T or cross junction, a taper,
   a chamfered end) is lumped into **one node per junction**, placed where the
   adjoining centrelines meet.
3. Each run becomes two edges, node to centre node to node, each
   `sheet_resistance_ohm_per_sq * length_um / cross_um`. `length_um` is along
   the centreline and `cross_um` is the width **perpendicular to it**, for a
   diagonal run too, so `current_limit_a` and both current densities are
   judged across the metal. A narrow diagonal neck is flagged at its own width.

Pads, loads and vias snap to these nodes (bends, junctions, run centres and
ends). The cross-section pooling described under "A split arm is judged on its
cross-section" below is for the rectangle mesh; a diagonal edge is always
judged on its own width. A `warnings` entry names the net and island:

```text
power net 'VPWR' island 'VPWR#0': octilinear (45-degree) resistor model applied
to 1 segment(s), as 3 straight run(s) -- resistance is modelled along each
centreline at the width perpendicular to it, with bends and junctions lumped to
a point
```

Polygons with only horizontal and vertical edges never take this path; their
reports are unchanged.

**Reference and bound.** The reference is the **centreline estimate**,
`sheet_resistance_ohm_per_sq * centreline_length / width`.

| Geometry | Stated bound on pad-to-load resistance |
|---|---|
| Constant-width mitred runs at least as long as the conductor is wide, and straight diagonal segments, in any octilinear orientation | within **1 %** of the centreline estimate, and **−3 % to +6 %** of a fine field solution |

For example, a 10 µm mitred bus with runs of 50, 42 and 50 µm at
0.1 Ω/sq solves to 1.424 Ω (1.4286 Ω on a gridded outline whose field solution
is 1.4107 Ω, +1.3 %). The excess over a field solution comes from the current
cutting the inside of each bend, so the model mostly errs toward more droop.
`tests/test_power_octilinear.py` asserts both halves of the bound.

**Outside that class the bound does not apply.** These shapes are still solved,
with junctions lumped to a point (the same kind of approximation the rectangle
mesh makes at a corner). Figures measured against field solutions on sample
shapes, not guarantees:

| Shape | Measured error |
|---|---|
| 45° tap, current passing straight along the rail | +1 % to +3 % |
| 45° tap, current turning into the tap by 45° | +3 % to +14 % (larger for a narrower tap) |
| 45° tap, current turning back into the tap (by 135°) | +22 % to +25 % |
| 45° taper between two widths | +3 % to +16 % (larger with the width ratio) |
| Corner whose runs are only as long as the width | up to +17 % |
| Wide pad, short wide stub or chamfered end face | −5 % to +2 % |
| A piece about as short as it is wide, with obliquely cut ends | up to +42 % against equipotential end faces |

A junction is solved as its centreline estimate, which is longer than the path
the current takes through it: the tap figures err high (more droop), like the
rectangle mesh at a T (about +10 % for a narrow 90° stem). Do not read the 1 %
bound into a branched net's droop.

Runs shorter than the width can also miss the centreline estimate (−10 % was
seen on a sub-width stub after a right-angle turn).

The island stays **unsolved**, with the cause in `unsolved_reason`, when the
polygon:

- has an edge that is not a multiple of 45° (allowing 4 database units of
  vertex rounding);
- has no straight constant-width segment (a triangle, for instance);
- has a region too large, for the widths meeting there, to lump into one node;
- necks at a junction: between two runs meeting there, no way through is at
  least 90 % as wide as the narrower one (a V-notch, two conductors overlapping
  only at a corner, a deeply chamfered outer corner), since no edge would carry
  that waist's resistance or EM limit; or
- has more vertices than `max_decomposition_cells`.

`klt extract --resistance-graph` is still Manhattan-only.

### Device bodies are not wires (`devices[]`, issue #2260)

A conductor role carries *geometry*, and the model above has no way to tell
a wire from a **drawn device body** on the same layer: a poly resistor, a
poly fuse, a MiM/MOM capacitor plate. Whatever the body is electrically, it
conducts across its own extent in this graph — and `klt power` does not
merely mislabel the resulting net, it **solves** it. The body becomes a
low-resistance path in the R network, so the IR-drop map and the EM verdict
are computed on a rail that does not exist.

A supply-referenced analog block routinely draws a device body straight onto
a role the spec *must* declare: a silicide-blocked poly load resistor
running rail-to-node on the same `Poly2` a poly riser needs, a MiM
capacitor whose top-plate strap is the drawn via role, a diffusion resistor
on a declared active role. **Dropping the layer from `stackup[]` is not an
answer** — it removes the rail wherever poly genuinely carries supply
current (a Metal1-trunk/poly-riser channel route, a poly strap between
abutted cells), fragmenting `Metal1` into disconnected islands that report
`no_pad` everywhere not directly under a pad. Restricting `power_nets` or
the label set does not help either: the false merge is geometric, not
name-based.

`devices[]` is how a spec declares those bodies (schema in "Spec file"
above). Each entry names a device-body marker layer — the
`RES_MK`/`SAB`/`Resistor`, `CAP_MK`/`MIM_L_MK`/`FuseTop`-style layer the
curated PDK decks already use for device recognition — plus the `stackup`
or `vias` role that body is drawn on. That region is **subtracted from the
role's conductor region before connectivity is traced and before the
resistor network is built**, so the body breaks the net instead of bridging
it.

**This is `klt erc`'s `devices[]` (issue #2183), verbatim.** Same keys, same
semantics, same validation — the two verbs share one implementation
(`src/klayout_tools/_devices.py`), so the identical `devices[]` block can be
lifted straight from an `.erc.json` spec into a `.power.json` one. The only
difference is where the echo lands: `klt erc` nests it under
`provenance.devices`, and `klt power` carries the same four fields in a
**top-level `devices[]`**. (The echo predates `klt power`'s own
`provenance` block, added later by issue #2349 — moving it under
`provenance` now would remove a field existing callers read, which the
additive envelope forbids, so the top-level key stays.)

Three properties, all deliberate:

- **The carve-out is visible in the report.** `devices[]` echoes every
  declaration with the area it actually removed (`body_area_um2` — the
  marker **intersected with the `on` role's own drawn region**, not the
  marker layer's own area), so a declaration that silently matched
  nothing — wrong datatype, wrong `on` role, marker layer absent from this
  stream — is a visible `0.0` rather than a silent no-op. A marker that is
  drawn on the stream but misses its declared role also warns on stderr;
  JSON goes to stdout only, so a piped report is unaffected.
- **It cuts, so declare it where the device is.** Subtraction is purely
  geometric — a marker layer that over-covers real routing will break that
  routing's connectivity too, which typically shows up as a rail
  fragmenting into extra islands or an island losing its path to a pad.
  `body_area_um2` and the island counts are the cross-check; a marker that
  covers only the device body (the usual PDK convention) leaves everything
  else untouched.
- **Omitting it changes nothing.** A spec with no `devices[]` produces the
  same report it always did, plus an empty `devices: []`.

**Still not modelled**: what the device *is*. `devices[]` says "this drawn
body is not wire" — it does **not** say "this is a 3.4 kΩ resistor". The
body is removed from the conductor and both terminals are left as two
separate nets; nothing inserts the device's own impedance into the resistor
network, so a rail whose real current path runs *through* a declared device
is reported as two unconnected islands rather than as one net with a large
series resistance. Modelling device impedance is a separate, larger
question this declaration deliberately does not answer.

## Static IR-drop solve (how the numbers are produced)

The solve is a plain DC operating point on the extracted network: modified
nodal analysis with the pad nodes held at their fixed voltages (a Dirichlet
boundary), solved per island with preconditioned conjugate gradients. The
linear algebra lives in `klayout_tools/ir_solver.py`, deliberately
**geometry-free** — its input is node ids, resistor edges, pad voltages and
current injections — so it can be validated against networks whose answers
are known analytically, with no layout involved.

**How a large network is made to converge** (issue #11561). Pure Python
matvec costs about a quarter second per iteration on a 400k-node network,
so the solve is built to need few iterations rather than cheap ones. Two
steps, both exact (they change how the answer is reached, never the
answer):

- **Series and leaf reduction first.** The decomposition models every mesh
  cell as a centre node joined to a port on each side, so a long straight
  arm is a chain of two-neighbour nodes and an unused port is a leaf. Such
  a node is eliminated by its Schur complement before the iteration — two
  edges in series become one resistor, a leaf disappears, a node's current
  injection is folded into its neighbours — which adds no fill-in, and its
  voltage is recovered afterwards as one weighted average of its
  neighbours'. A tree-shaped or single-loop island therefore solves with no
  iteration at all; a two-dimensional mesh keeps only its junctions.
- **SSOR on what remains.** Symmetric successive over-relaxation
  (`klayout_tools/_ir_solver_ssor.py`) costs about two matrix products per
  application and, on a grid-like network, cuts the iteration count 5 to 7
  times below Jacobi's: where Jacobi needed ~1,500 iterations for a 65k-node
  single-pad grid, this needs ~230, and the count grows far slower than the
  grid side does. The relaxation factor is a fixed function of the unknown
  count, so the solve stays deterministic.

On a 632 x 632 single-pad grid (399,424 nodes, a load at every node) the
solve converges to `1e-6` in about 5 minutes single-threaded; the
Jacobi-preconditioned iteration it replaces was on course for well over
half an hour. `tests/test_ir_solver_scale.py` guards the iteration count on
a smaller grid, so a regression that brings the growth back fails in CI
without any timing dependence.

- **Sign convention.** An instance *draws* its `current_a` off `supply_net`
  (a negative injection there) and *returns* the same current to
  `ground_net` (a positive injection). So a supply net's nodes sit **below**
  its pad voltage (droop) and a ground net's sit **above** its pad voltage
  (bounce). `droop_mv` is always the reported magnitude; the sign is
  recoverable from `voltage_v` versus the island's `reference_voltage_v`.
- **Where pads and instances attach.** Both snap to the nearest extracted
  node on the relevant net (straight-line distance, ties resolving to the
  first node in extraction order, so a given layout + spec always solves the
  same network). This is the same approximation via taps already use — see
  "Scope and limitations". A pad or instance on a net with no extracted
  geometry at all is a `warnings` entry, not a failure, and the pad reports
  `island_id: null`. A pad or instance that geometrically sits on an
  **unsolved** island (a non-rectangular segment declared unsolved rather
  than approximated — see above) is scoped to that island rather than
  falling through to the nearest-node search: an unsolved island has no
  nodes by construction, so it can never be the "nearest" one, and would
  otherwise silently reattach to a different, electrically unrelated island
  of the same net. The pad reports the unsolved island's own `island_id`
  with `node_id: null`; an instance's current is added to
  `unsolved_current_a` instead — both are named in `warnings`.
- **Conservation is reported, not assumed.** Each island's
  `pad_current_a` is what its pads together deliver, computed from the
  solved voltages; for a solved island it equals the negated sum of that
  island's injections (positive on a supply net, negative on a ground net,
  including any load that happens to attach to the pad's own node).
- **An island with no pad is reported unsolved, never guessed.** Its nodes'
  `voltage_v`/`droop_mv` and its edges' `current_a` are `null`, and
  `unsolved_reason` is `"no_pad"`. Any current the model put there is
  totalled into `unsolved_current_a` and named in `warnings` — a load with
  no path to a source is a modelling error worth calling out, whereas a
  quiet unloaded un-strapped island only contributes to one aggregate
  warning (a PDN-free design has hundreds of those).
- **Convergence is reported, never hidden.** Every island carries its
  `iterations` and achieved relative `residual`; an island whose residual
  is worse than `1e-6` is reported `unsolved_reason: "not_converged"`
  rather than returning numbers nobody should trust. `iterations` counts
  the reduced system's iterations; `residual` is recomputed on the full
  network from the voltages actually reported.
- **A slow solve shows itself and can be bounded** (issue #11561). Once a
  solve has run 5 s, `klt power` writes its iteration count and relative
  residual to stderr every 10 s (`--no-progress` silences it), so a long
  solve can be told from a hung one. `--max-ir-iterations N` / the spec's
  `max_ir_iterations` caps the iteration per component: an island that runs
  out is reported `unsolved_reason: "not_converged"` — `null` voltages and
  currents, a `warnings` entry naming the island with the iterations and
  residual it stopped at — and the rest of the report is emitted as usual.
  Its edges count as skipped in `coverage`, so the overall `status` is never
  `pass` (`pass_partial` when other islands solved, `not_checked` when none
  did). The cap is in iterations rather than seconds on purpose: the same
  network then solves or fails the same way on every host.
- **`resistance_ohm: 0` edges are ideal shorts**, merged into one supernode
  rather than divided by. Such a branch's own current is not recoverable
  from node voltages, so its `current_a` is `null`. Two pads shorted to
  *different* voltages are a contradiction, reported
  `unsolved_reason: "conflicting_pad_voltage"` rather than averaged.

**How it is validated.** `tests/test_ir_solver.py` checks the solver against
canonical closed-form networks — a series ladder (`I*N*R`), a uniformly
loaded rail (the triangular sum `I*R*N*(N+1)/2`), a double-fed rail (the
textbook factor of 4), a current divider, a balanced Wheatstone bridge (zero
bridge current), and the infinite-square-lattice Green's function (adjacent
nodes at `R/2`, diagonal at `2R/pi`) — to a relative tolerance of `1e-9` on
the exact networks (a round-off budget) and 0.5 %/1 % on the two lattice
cases, where the tolerance is dominated by the finite-grid truncation of the
*analytic* answer rather than by the solver.
`tests/test_power_ir_cross_check.py` then cross-checks the same solver
against an **independent implementation** — ngspice's own `.op` DC operating
point (its own sparse LU, its own netlist parser, the same engine `klt sim`
already uses) — node for node and branch for branch, on a synthetic 2-D mesh
and end to end on the real routed `gcd` corpus fixture, agreeing to `1e-9` V
and `1e-12` A.

## Activity-weighted current mode (Phase 2)

Phase 1b's `current_model.instances[].current_a` is a static magnitude the
caller must already know — average or peak, picked by hand. Issue #1320
(Phase 2 of epic #712) adds an **additive** alternative: an `activity`
object per instance, letting an agent derive that same current straight from
a synthesis/P&R tool's own switching-activity estimate instead of hand-
picking a number. A spec may mix both freely (some instances static, some
activity-weighted) — each instance still resolves to exactly one
non-negative `current_a` before the rest of the solve runs, so nothing
downstream (the IR-drop solve, the EM verdict) can tell which mode produced
it.

- **The model: average current from switching activity.** A node that
  transitions at `toggle_rate_hz`, moving `capacitance_f` of charge to/from
  `vdd_v` each time, draws an average current of
  `current_a = toggle_rate_hz * capacitance_f * vdd_v` — equivalently,
  dynamic power `C * V^2 * f` divided by `V`. This is the standard estimate
  a synthesis/P&R tool's own activity report (a per-net toggle rate) plus its
  extracted/estimated load capacitance already imply; `klt power` does not
  compute toggle rates or capacitances itself (no VCD/SAIF parsing, no
  parasitic extraction) — it only turns caller-supplied estimates of both
  into the same amperage `current_a` already consumes.
- **`vdd_v` has a per-model default.** `current_model.vdd_v` sets a default
  every instance's `activity.vdd_v` may omit and inherit — useful when every
  instance in a spec shares one supply rail's nominal voltage. A per-instance
  `activity.vdd_v` overrides it, the same override precedence
  `supply_net`/`ground_net` already use.
- **Exactly one current source per instance.** An instance sets `current_a`
  *or* `activity`, never both (rejected as ambiguous) and never neither
  (rejected — an instance with no current source is a spec error, not a
  silent zero-draw).
- **All three quantities are magnitudes, `>= 0`.** `toggle_rate_hz`,
  `capacitance_f`, and `vdd_v` are each rejected if negative, the same
  discipline `current_a` itself already applies — this mode does not change
  which net a current is drawn from/returned to; that is still entirely
  `supply_net`/`ground_net`'s job.

**Worked example.** `500e6` Hz (a 500 MHz toggle rate) × `1e-12` F (1 pF) ×
`2.0` V = `1e-3` A — exactly the static `current_a: 1e-3` Phase 1b's own
worked example above already uses, so the two modes agree bit for bit on the
resulting droop when fed the same numbers. See
`tests/test_power.py`'s `test_activity_weighted_current_matches_hand_computed_value`
(this exact example) and `test_activity_weighted_current_with_fractional_inputs`
(a second hand-computed check with non-round inputs, `250e6 * 0.4e-12 * 0.9 =
9e-5` A) for the validated, closed-form arithmetic end to end through a real
IR-drop solve.

**How it is validated.** `tests/test_power.py` checks the activity-weighted
current computation against hand-computed examples end to end (the worked
example above, plus fractional inputs, a model-level `vdd_v` default, and a
per-instance `vdd_v` override), and validates every rejected-input error
message (both `current_a`/`activity` set, neither set, a negative
`toggle_rate_hz`, a missing `vdd_v` with no default).

## EM current-density verdict (Phase 1c)

Once a spec's `stackup`/`vias` entries declare `current_limit_a_per_um`/
`current_limit_a` (see "Spec file" above), the same solved edges the
IR-drop solve already produced are checked against those limits, per net.

- **A metal edge's limit scales by its own drawn width.** A real PDK's tech
  LEF already expresses a routing layer's EM limit as a per-width current
  (e.g. sky130's `DCCURRENTDENSITY AVERAGE 2.8` for `met1`, in mA per
  micron — see "Worked example" below), because the layer's thickness is
  fixed. So a merged rail's own `current_limit_a` is
  `current_limit_a_per_um * cross_um`, using the exact same `cross_um`
  (the merged polygon's shorter bounding-box dimension, reported per edge
  — issue #2345) the resistance calculation above already computed — a
  wide rail tolerates more absolute current than a narrow one on the same
  layer, which is exactly the physical intent of a per-width limit.
- **A via edge's limit is flat, not scaled.** A real PDK's `DCCURRENTDENSITY`
  for a via/cut layer is already a flat per-shape current (sky130's is "mA
  per via"), matching this spec's existing "one merged via polygon = one
  resistor" model: `current_limit_a` applies verbatim, with no width term.
- **Checked against the magnitude of the solved branch current.** Each
  checked edge compares `abs(ir_drop_map...edges[].current_a)` against its
  own `current_limit_a`; `margin_a = current_limit_a - abs(current_a)` is
  reported signed so a caller can see *how much* headroom (positive) or
  overage (negative) an edge has, not just pass/fail.
- **A split arm is judged on its cross-section, not row by row** (issue
  #6449). Where two arms of one merged polygon join, the vertex grid (see
  "Non-rectangular segments") can cut a wider arm lengthwise into parallel
  mesh rows. The metal is continuous across those cuts, but a pad or load
  snaps to a single node, so one row can carry the whole port current while
  its sibling carries ~0 A — against a *row-width* limit that is up to half
  what the drawn arm tolerates. So for a cut perpendicular to the flow
  (strictly inside the cells' half-spans), the signed sum of every branch
  crossing it is compared against `current_limit_a_per_um *` the contiguous
  conducting width at that cut (the summed `current_limit_a` of those
  rows). A section is only formed when it is unambiguous: the crossing
  branches must tile each contiguous metal interval exactly once and be
  *all* the metal the polygon has at that cut (a cell the mesh models as
  flowing the other way leaves metal unmapped, so that cut is skipped);
  every member needs a solved current and a declared limit; and members
  must share one layer and one merged polygon, so width is never lent
  across a gap, a layer or a polygon. A true neck (one narrow interval at
  the cut) is judged at its own width. Endpoint order and the flow axis do
  not change the result. Each edge is attributed to the worst eligible
  section it crosses, and such an entry in `em_verdict` carries three extra
  fields — `basis: "cross_section"`, `width_um` (the conducting width) and
  `section_edge_ids` — with `current_a`/`current_limit_a` the section's
  current and limit. Every other edge (vias, rectangular rails, edges on no
  eligible cut, a section with a member of unknown current or limit) keeps
  the per-edge comparison above, byte-identical to before and with none of
  those fields. A section can only relax a per-row finding (the summed
  limit is never below the sum of the members' currents when each passes),
  never tighten one. `checked_edge_count`/`unchecked_edge_count` and the
  `coverage` block are unchanged: an edge is checked exactly when it has a
  limit and a solved current, as before.
- **An edge with no declared limit, or no solved current, is `unchecked`,
  never guessed at.** The same discipline `_solve_ir_drop` already applies
  to droop: a `stackup`/`vias` role that declared no
  `current_limit_a_per_um`/`current_limit_a` contributes edges nobody can
  check, and an edge on an unsolved island (or a `resistance_ohm: 0`
  short, whose own current is not recoverable — see "Static IR-drop
  solve" above) has no current to compare. Both land in
  `unchecked_edge_count`, not `fail_count`.
- **A net's `status` is `"fail"` if any checked edge is over its limit,
  `"pass"` if at least one edge was checked and none failed, or
  `"not_checked"` if the net had no edge with both a declared limit and a
  solved current** — e.g. a net whose whole stackup declared no EM limits
  at all.
- **The overall `em_verdict.status` rolls up the same underlying data, but
  adds a fourth value the per-net `status` does not need** (issue #1997,
  migrated onto the shared [common rollup rule](../coverage-contract.md)
  by issue #2116): `"fail"` if any edge anywhere failed (decided before
  coverage is even consulted, so a real violation is never masked by a
  coverage gap); else `"pass_partial"` if at least one edge was checked and
  none failed, but `unchecked_edge_count` is still nonzero (some other edge
  in the design was never checked at all — the common table's `partial`
  row, never an unconditional pass); else `"pass"` only when every edge
  that exists was actually checked (`unchecked_edge_count == 0`, the
  table's `full` row); else `"not_checked"` if nothing was ever checked
  (known zero checked work, the table's `zero` row). `"pass_partial"`
  exists because "at least one edge checked and clean" is a much weaker
  claim at the whole-design level than at a single net's — a design can
  have every net partially covered and still roll up to a misleadingly
  plain `"pass"` without it. This is exactly `rollup_status(coverage_rollup
  ({"coverage": coverage}, failed=...), success="pass")` from
  `klayout_tools.coverage` — the same decision table every other coverage-
  adopting `klt` verb applies, not a `power`-specific rule.
- **`em_verdict` is `null` when there was no IR-drop solve at all** (the
  spec declared neither `pads` nor `current_model`) — there are no branch
  currents to compare, the same condition under which `ir_drop_map` itself
  is `null`.

## Defaulting via resistance from a deck (`--deck`, issue #3400)

With `--deck NAME`, a spec via that omits `resistance_ohm` takes the deck's
resistance for the cut layer it lands on:

1. The via's GDS `layer` is looked up in the deck's via stack (entry `i`
   joins metal `i` to metal `i + 1`).
2. The deck's per-cut resistance for that level is read at
   `--resistance-corner`. For `gf180mcu`: `nominal` 4.5 Ω, `high` 15.0 Ω,
   `low` 0.0 Ω per cut.

Rules:

- **An explicit spec `resistance_ohm` always wins**, including `0`; vias in
  one spec may mix sources.
- **Never a silent default.** A via layer the deck does not know, a cut
  level the deck publishes no resistance for, or a corner the deck leaves
  unpublished is an error (exit `1`) naming the via — set `resistance_ohm`
  explicitly or pick another corner. An unpublished corner never falls back
  to nominal.
- **A published `0.0` (the `low` corner of `gf180mcu`) passes through as an
  ideal short**, exactly like a spec-declared `resistance_ohm: 0` (see
  "Static IR-drop solve").
- The resistance is per **merged via polygon**, the model's existing unit;
  scaling by cut count is out of scope.

With `--deck` the report gains `resistance_corner` and a top-level `vias`
array (`{"name", "layer", "resistance_ohm", "resistance_source"}`);
`resistance_source` is `"spec"` or `"deck:<name>:<corner>"`. Without
`--deck` neither key is present.

## Provenance (issue #2349)

Every report carries the same shared `provenance` block `klt erc` emits
([`docs/json-contract.md`](../json-contract.md)'s "Shared `provenance`
block"), with the same field names, so a caller reads both verbs
identically and a committed IR/EM report can be re-verified against the
exact artifacts it was solved from:

```json
"provenance": {
  "klt_version": "0.6.0",
  "klayout_version": "0.30.10",
  "pdk": null,
  "deck": null,
  "input": {"content_hash": "sha256:…", "role": "layout"},
  "spec": {"content_hash": "sha256:…"},
  "top_cell": "ADC_BLOCK"
}
```

- **`input.content_hash` pins the layout, `spec.content_hash` the spec's
  *contents*.** The top-level `file`/`spec` fields are only their paths —
  in a CI or agent context frequently temporary ones that no longer
  exist. A `klt power` verdict is a joint function of **four** inputs —
  the layout, the `stackup`/`vias` sheet resistances and EM limits (a
  PDK-corner choice), the `pads`, and the `current_model` — so pinning
  the layout alone leaves a committed report re-verifiable only halfway.
  This is the identical reasoning that put `provenance.spec` on `klt erc`
  (issue #2036), in the same `{content_hash}` shape.
- **`pdk` is always `null`; `deck` is `null` unless `--deck` is given.**
  `klt power` resolves no installed PDK, and the spec declares its sheet
  resistances and EM limits directly. With `--deck`, `provenance.deck`
  carries the deck's name and content hash (the same block `klt extract`
  emits), since the defaulted via resistances are a function of it. `null`,
  never fabricated, otherwise.
- **`klayout_version` and `top_cell`.** The solved network *is*
  `LayoutToNetlist`'s output — which polygons merge, where a segment's
  endpoint nodes land — so the droop depends on the KLayout build and the
  cell it ran on, not only on the stream. `klt erc` records
  `klayout_version` for the same reason; `top_cell` is this verb's own
  addition, since a stream can hold several cells and `--top` selects
  one.

The block is purely additive (`schema_version` stays `1`), and the hashes
are stable across runs on the same inputs, so committed reports can be
re-verified in CI.

## JSON schema (the contract)

**JSON is the API.** See [`docs/json-contract.md`](../json-contract.md) for
the shared envelope (`schema_version`, error shape, exit codes).

```json
{
  "schema_version": 1,
  "file": "routed.gds",
  "spec": "power.json",
  "power_nets": ["VPWR", "VGND"],
  "networks": [
    {
      "net": "VPWR",
      "island_count": 1,
      "node_count": 2,
      "edge_count": 1,
      "islands": [
        {
          "island_id": "VPWR#0",
          "node_count": 2,
          "edge_count": 1,
          "unsolved_reason": null,
          "nodes": [
            {"id": "n0", "layer": "met1", "x_um": 0.0, "y_um": 0.5},
            {"id": "n1", "layer": "met1", "x_um": 10.0, "y_um": 0.5}
          ],
          "edges": [
            {
              "id": "e0",
              "kind": "metal",
              "layer": "met1",
              "from": "n0",
              "to": "n1",
              "resistance_ohm": 1.0,
              "length_um": 10.0,
              "cross_um": 1.0,
              "area_um2": null,
              "current_limit_a": 0.0028,
              "current_limit_source": "sky130_fd_sc_hd__nom.tlef met1 DCCURRENTDENSITY AVERAGE 2.8 mA/um",
              "resistance_ohm_source": null,
              "n_cuts": null,
              "n_cuts_source": null
            }
          ]
        }
      ]
    },
    {"net": "VGND", "island_count": 0, "node_count": 0, "edge_count": 0, "islands": []}
  ],
  "node_count": 2,
  "edge_count": 1,
  "island_count": 1,
  "ir_drop_map": {
    "pads": [
      {
        "name": "vdd0",
        "net": "VPWR",
        "x_um": 0.0,
        "y_um": 0.5,
        "voltage_v": 1.8,
        "island_id": "VPWR#0",
        "node_id": "n0"
      }
    ],
    "instance_count": 1,
    "total_current_a": 0.001,
    "unsolved_current_a": 0.0,
    "solved_node_count": 2,
    "unsolved_node_count": 0,
    "worst_case": {
      "net": "VPWR",
      "island_id": "VPWR#0",
      "node_id": "n1",
      "layer": "met1",
      "x_um": 10.0,
      "y_um": 0.5,
      "voltage_v": 1.799,
      "droop_mv": 1.0
    },
    "nets": [
      {
        "net": "VPWR",
        "pad_count": 1,
        "instance_count": 1,
        "current_a": 0.001,
        "solved_island_count": 1,
        "unsolved_island_count": 0,
        "worst_case_droop_mv": 1.0,
        "worst_case_node": {"net": "VPWR", "island_id": "VPWR#0", "node_id": "n1", "layer": "met1", "x_um": 10.0, "y_um": 0.5, "voltage_v": 1.799, "droop_mv": 1.0},
        "islands": [
          {
            "island_id": "VPWR#0",
            "solved": true,
            "unsolved_reason": null,
            "pad_count": 1,
            "instance_count": 1,
            "current_a": 0.001,
            "reference_voltage_v": 1.8,
            "pad_current_a": 0.001,
            "solved_node_count": 2,
            "unsolved_node_count": 0,
            "worst_case_droop_mv": 1.0,
            "worst_case_node_id": "n1",
            "iterations": 1,
            "residual": 0.0,
            "nodes": [
              {"id": "n0", "voltage_v": 1.8, "droop_mv": 0.0, "injected_current_a": 0.0, "pad_voltage_v": 1.8},
              {"id": "n1", "voltage_v": 1.799, "droop_mv": 1.0, "injected_current_a": -0.001, "pad_voltage_v": null}
            ],
            "edges": [{"id": "e0", "current_a": 0.001, "current_density_a_per_um": 0.001, "cross_section_density_a_per_um": null}]
          }
        ]
      }
    ]
  },
  "worst_case_droop_mv": 1.0,
  "em_verdict": {
    "status": "pass",
    "checked_edge_count": 1,
    "unchecked_edge_count": 0,
    "fail_count": 0,
    "worst_case": {
      "net": "VPWR",
      "island_id": "VPWR#0",
      "edge_id": "e0",
      "kind": "metal",
      "layer": "met1",
      "current_a": 0.001,
      "current_limit_a": 0.0028,
      "current_limit_source": "sky130_fd_sc_hd__nom.tlef met1 DCCURRENTDENSITY AVERAGE 2.8 mA/um",
      "margin_a": 0.0018,
      "status": "pass"
    },
    "nets": [
      {
        "net": "VPWR",
        "status": "pass",
        "checked_edge_count": 1,
        "unchecked_edge_count": 0,
        "fail_count": 0,
        "worst_case": {"net": "VPWR", "island_id": "VPWR#0", "edge_id": "e0", "kind": "metal", "layer": "met1", "current_a": 0.001, "current_limit_a": 0.0028, "current_limit_source": "sky130_fd_sc_hd__nom.tlef met1 DCCURRENTDENSITY AVERAGE 2.8 mA/um", "margin_a": 0.0018, "status": "pass"},
        "failing_edges": []
      },
      {"net": "VGND", "status": "not_checked", "checked_edge_count": 0, "unchecked_edge_count": 0, "fail_count": 0, "worst_case": null, "failing_edges": []}
    ]
  },
  "devices": [],
  "warnings": [
    "power net 'VGND' matches no labelled net in this layout -- nets actually present: 'VPWR'; check 'power_nets' against the layout's own pin/label text (a 'power_nets' entry matches a net that *carries* that label, so 'VDD_CORE' matches a net named 'DVDD,VDD_CORE'), and that at least one 'stackup' entry's 'label_layer' actually carries it"
  ],
  "provenance": {
    "klt_version": "0.6.0",
    "klayout_version": "0.30.10",
    "pdk": null,
    "deck": null,
    "input": {"content_hash": "sha256:…", "role": "layout"},
    "spec": {"content_hash": "sha256:…"},
    "top_cell": "TOP"
  }
}
```

| Field                | Type               | Description                                                                                       |
| -------------------- | ------------------ | --------------------------------------------------------------------------------------------------|
| `schema_version`     | integer            | `1` (unchanged by Phase 1b/1c, which only added fields; see "Phase scope" above). |
| `file`               | string             | The input layout path exactly as provided.                                                        |
| `spec`               | string              | The spec file path exactly as provided.                                                           |
| `power_nets`         | array\<string\>    | Deduplicated net names, in first-seen order (same order as `networks`).                           |
| `networks`           | array\<object\>    | One entry per `power_nets` name — see below.                                                      |
| `networks[].net`     | string             | The power net name.                                                                                |
| `networks[].island_count` | integer       | Number of electrically distinct clusters this net resolved to (`0` if unmatched).                 |
| `networks[].node_count`/`edge_count` | integer | Totals across every island of this net.                                                           |
| `networks[].islands` | array\<object\>    | One entry per electrically distinct cluster (see "Why a named net is usually several islands" above). |
| `islands[].island_id` | string            | `"<net>#<index>"`, stable within one run, in ascending internal net-id order (not guaranteed stable across `klt` versions/KLayout builds). |
| `islands[].node_count`/`edge_count` | integer | This island's own totals (both `0` when `unsolved_reason` is set).                                 |
| `islands[].unsolved_reason` | string \| null | `null` on a modelled island. A non-null string means this island's geometry could not be modelled (an angle or shape the 45-degree centreline model does not cover, or over the decomposition cap) and **no** resistor network was emitted for it — see "Non-rectangular segments" and "45-degree segments" above. Never accompanied by an approximate network. |
| `islands[].nodes[]`  | array\<object\>    | `{"id", "layer", "x_um", "y_um"}` — `id` is scoped to this island (see "Resistor-network model" above). |
| `islands[].edges[]`  | array\<object\>    | `{"id", "kind", "layer", "from", "to", "resistance_ohm", "length_um", "cross_um", "area_um2", "current_limit_a", "current_limit_source", "resistance_ohm_source", "n_cuts", "n_cuts_source"}` — `kind` is `"metal"` or `"via"`; `from`/`to` reference sibling `nodes[].id` values; `layer` names the contributing `stackup`/`vias` entry. `length_um`/`cross_um` (issue #2345) are the geometry a **metal** edge's resistance — and per-width EM limit — were computed from (`resistance_ohm = sheet_resistance_ohm_per_sq * length_um / cross_um`; for a decomposed polygon's sub-segment, the half-cell extent and its conducting width). `area_um2` (issue #2345) is a **via** edge's merged polygon area — the flat per-shape resistance/limit model applies to the merged shape as a whole, so that is what is reported. The geometry an edge's kind does not have is `null`. `current_limit_a`/`current_limit_source` (issue #846, Phase 1c) are this edge's own EM current-density limit and its citation, `null` when that role declared none. `resistance_ohm_source` (issue #5791) is the contributing role's free-text citation of where its resistance came from — `stackup[].sheet_resistance_source` on a metal edge, `vias[].resistance_ohm_source` on a via edge — `null` when that role declared none. `n_cuts` / `n_cuts_source` (issue #3401) are a **via** edge's cut count and its provenance: `"spec"` when the via's `cut_size_um`/`cut_space_um` derived it, `"assumed"` (count 1) when they are absent; both `null` on a metal edge. A via edge's `resistance_ohm` is already divided by `n_cuts`. |
| `node_count`/`edge_count`/`island_count` | integer | Totals across every requested net.                                                    |
| `ir_drop_map`        | object \| null     | The static IR-drop solve, or `null` when the spec declared neither `pads` nor `current_model` — see below. |
| `worst_case_droop_mv` | number \| null    | The largest \|voltage − island reference voltage\| anywhere solved, in millivolts (`null` when there was no solve; `0.0` when there was a solve but nothing drooped). Equal to `ir_drop_map.worst_case.droop_mv`. |
| `em_verdict`         | object \| null     | The per-net EM current-density verdict, or `null` when the spec declared neither `pads` nor `current_model` (the same condition under which `ir_drop_map` is `null`) — see below. |
| `devices`            | array\<object\>    | One entry per `devices[]` spec declaration, in declaration order: `{"name", "body_layer", "on", "body_area_um2"}`. `body_area_um2` is the area this declaration **actually** subtracted — the marker intersected with the `on` role's own drawn region, not the marker layer's own area — so `0.0` means the declaration changed nothing. `[]` when the spec declares no `devices`. See "Device bodies are not wires" below. |
| `max_decomposition_cells` | integer      | The effective decomposition cap this run used: the spec's `max_decomposition_cells`, or the default `4096` when omitted. |
| `warnings`           | array\<string\>    | Non-fatal diagnostics — an unmatched `power_nets` entry (listing the net names actually present), a count of non-rectangular segments decomposed into sub-segments, a notice naming each island the 45-degree centreline model was applied to, an island declared unsolved, a via that lands on no modelled segment of one of the roles it declares, an island whose emitted network is more than one connected component (some real connection is not modelled), a pad/instance on a net with no geometry, current stranded on a padless island, an aggregate count of quiet unloaded padless islands, or a count of edges over their declared EM limit. Empty on a clean run.            |
| `resistance_corner`  | string             | **Only with `--deck`** (issue #3400): the corner used (`nominal`/`high`/`low`). Absent otherwise. |
| `vias`               | array\<object\>    | **Only with `--deck`** (issue #3400): per spec via, `{"name", "layer", "resistance_ohm", "resistance_source"}`; `resistance_source` is `"spec"` or `"deck:<name>:<corner>"`. Absent otherwise. |
| `provenance`         | object             | The shared reproducibility block (issue #2349) — see "Provenance" above and [`docs/json-contract.md`](../json-contract.md)'s "Shared `provenance` block": `klt_version`, `klayout_version`, `pdk` (always `null` for this verb), `deck` (`null` unless `--deck` is given), `input.content_hash` (the layout) and the verb-local `spec.content_hash` (the spec's contents), plus `top_cell`. |

### `ir_drop_map` (Phase 1b)

| Field                | Type               | Description                                                                                       |
| -------------------- | ------------------ | --------------------------------------------------------------------------------------------------|
| `pads[]`             | array\<object\>    | Every spec pad echoed back with where it actually landed: `{"name", "net", "x_um", "y_um", "voltage_v", "island_id", "node_id"}`. `island_id`/`node_id` are `null` for a pad whose net has no extracted geometry (also a `warnings` entry). |
| `instance_count`     | integer            | Number of `current_model.instances[]` entries in the spec.                                        |
| `total_current_a`    | number             | Sum of every instance's `current_a` as specified (before any snapping).                           |
| `unsolved_current_a` | number             | Total modelled current that landed on islands with no operating point — current the report is *not* accounting for. `0.0` on a healthy run. |
| `solved_node_count`/`unsolved_node_count` | integer | Nodes that did / did not get an operating point, across every net.                    |
| `worst_case`         | object \| null     | The worst droop anywhere: `{"net", "island_id", "node_id", "layer", "x_um", "y_um", "voltage_v", "droop_mv"}`, or `null` if nothing solved. |
| `nets[]`             | array\<object\>    | One entry per requested net, same order as `networks`.                                            |
| `nets[].pad_count`/`instance_count` | integer | Pads declared on this net / instances whose current attached to it.                              |
| `nets[].current_a`   | number             | Total current magnitude attached to this net's islands.                                            |
| `nets[].solved_island_count`/`unsolved_island_count` | integer | This net's islands that did / did not solve.                                     |
| `nets[].worst_case_droop_mv`/`worst_case_node` | number \| null / object \| null | This net's own worst droop and the node it is at (same shape as `worst_case`). |
| `nets[].islands[]`   | array\<object\>    | One entry per island, in the same order as `networks[].islands[]`.                                |
| `islands[].solved`   | boolean            | Whether any part of this island got an operating point.                                            |
| `islands[].unsolved_reason` | string \| null | `null`, `"no_pad"`, `"conflicting_pad_voltage"`, or `"not_converged"`.                          |
| `islands[].pad_count`/`instance_count` | integer | Pads / instances that snapped onto this island.                                                 |
| `islands[].current_a` | number            | Total current magnitude injected on this island.                                                   |
| `islands[].reference_voltage_v` | number \| null | The pad voltage droop is measured against (the highest pad voltage on the island).            |
| `islands[].pad_current_a` | number \| null | What this island's pads together deliver, from the solved voltages — positive on a supply net, negative on a ground net (see "Static IR-drop solve" above). |
| `islands[].solved_node_count`/`unsolved_node_count` | integer | This island's own node totals.                                                     |
| `islands[].worst_case_droop_mv`/`worst_case_node_id` | number \| null / string \| null | This island's worst droop magnitude and where.                       |
| `islands[].iterations`/`residual` | integer / number | Conjugate-gradient iterations and the achieved relative residual (worst over the island's components). |
| `islands[].nodes[]`  | array\<object\>    | `{"id", "voltage_v", "droop_mv", "injected_current_a", "pad_voltage_v"}` — `id` matches the sibling `networks[]` node; `voltage_v`/`droop_mv` are `null` on an unsolved island; `injected_current_a` is signed (negative = drawn off this net) and `pad_voltage_v` is `null` unless a pad landed here. |
| `islands[].edges[]`  | array\<object\>    | `{"id", "current_a", "current_density_a_per_um", "cross_section_density_a_per_um"}` — the signed `from -> to` branch current, `null` on an unsolved island or a `resistance_ohm: 0` (shorted) edge. This is what the Phase 1c EM verdict consumes. `current_density_a_per_um` (issue #2345) is `abs(current_a)` divided by the same-named `networks[]` edge's own `cross_um`, `null` for a via edge or an edge with no solved current — a derived number with **no** verdict attached, so a role the PDK publishes no limit for is still reported as a density a human can price against a datasheet. It is a **per-mesh-row solver diagnostic**: where a non-rectangular polygon's mesh cuts an arm lengthwise into parallel rows and a pad/load snaps to one node, it can overstate the drawn-section density (2× on the stair-step example in `tests/test_power_em_sections.py`; that is an example, not a bound). `cross_section_density_a_per_um` (issue #6525) is the drawn-section density: for the **highest-density** eligible cut that pools two or more branches and contains the edge, `abs(Σ signed branch currents) / Σ row widths` in A/µm. Eligibility is the EM verdict's cross-section rule (see "A split arm is judged on its cross-section, not row by row" above) **except** that no declared limit is required, so a role the PDK publishes no limit for still gets the number. It is `null` for an edge in no such section — a single-row edge, a via edge, a gap/overlap/unmapped-metal cut, a member with no solved current, or an unsolved island — and `0.0` (not `null`) for an eligible multi-row section carrying zero net current. It is a diagnostic beside the per-row field, which is unchanged: it adds no verdict, threshold or flag, and `em_verdict`, `coverage` and exit codes never read it. Additive, so no `schema_version` bump. |

### `em_verdict` (Phase 1c)

| Field                | Type               | Description                                                                                       |
| -------------------- | ------------------ | --------------------------------------------------------------------------------------------------|
| `status`             | string             | `"pass"`, `"pass_partial"` (issue #1997), `"fail"`, or `"not_checked"` — the roll-up across every net (see "EM current-density verdict" above). |
| `checked_edge_count`/`unchecked_edge_count` | integer | Edges with both a declared limit and a solved current, vs. edges missing either.               |
| `fail_count`         | integer            | Checked edges whose \|current\| exceeded their own `current_limit_a`. `0` on a clean run.         |
| `worst_case`         | object \| null     | The checked edge with the smallest `margin_a` anywhere (most over its limit, or closest to it) — same shape as a `nets[].failing_edges[]` entry below, `null` if nothing was checked. |
| `nets[]`             | array\<object\>    | One entry per requested net, same order as `ir_drop_map.nets[]`.                                  |
| `nets[].status`      | string             | This net's own `"pass"`/`"fail"`/`"not_checked"`.                                                  |
| `nets[].checked_edge_count`/`unchecked_edge_count`/`fail_count` | integer | This net's own totals.                                                        |
| `nets[].worst_case`  | object \| null     | This net's own worst-margin checked edge (same shape as below), `null` if none was checked.        |
| `nets[].failing_edges[]` | array\<object\> | Every edge on this net that failed: `{"net", "island_id", "edge_id", "kind", "layer", "current_a", "current_limit_a", "current_limit_source", "margin_a", "status"}` — `current_a`/`current_limit_a` are magnitudes; `margin_a = current_limit_a - current_a` (negative for a failing edge); `current_limit_source` is the spec's citation, `null` if none was given; `status` is always `"fail"` in this array (present for symmetry with `worst_case`, which can be `"pass"`). An entry judged on a **cross-section** (issue #6449) additionally carries `"basis": "cross_section"`, `"width_um"` (the contiguous conducting width, number) and `"section_edge_ids"` (the branch edges pooled into that section, array\<string\>), and its `current_a`/`current_limit_a` are the section's; an entry on the per-edge basis has none of these three keys. |

## Worked example: real `klt place-and-route` output (the `gcd` corpus fixture)

```bash
klt power tests/corpus/place_and_route/gcd.gds.gz gcd.power.json --format json
```

with `gcd.power.json` built from sky130's own `metals`/`metal_labels`/`vias`
layer numbers (verified against a real sky130A install — see
`decks/sky130.py`'s own tuples):

```json
{
  "power_nets": ["VPWR", "VGND"],
  "stackup": [
    { "name": "met1", "layer": "68/20", "label_layer": "68/5", "sheet_resistance_ohm_per_sq": 0.1 },
    { "name": "met2", "layer": "69/20", "label_layer": "69/5", "sheet_resistance_ohm_per_sq": 0.05 }
  ],
  "vias": [
    { "name": "via1", "layer": "68/44", "between": ["met1", "met2"], "resistance_ohm": 2.0 }
  ]
}
```

`gcd.gds.gz` is a real `sky130_fd_sc_hd` GCD macro produced end to end by
`klt synthesize` + `klt place-and-route` (real Yosys + real OpenROAD) — the
same corpus fixture `klt drc`/`klt extract`/`klt lvs` already validate
against (see `tests/corpus/README.md`'s "Machine-generated macro-scale
fixture" section). This run resolves to **17 separate `VPWR` islands and
17 separate `VGND` islands** (68 nodes, 34 edges total, zero warnings) —
a regression pin against this specific, static, committed fixture (see
`tests/test_power.py`'s `test_gcd_fixture_extracts_a_real_power_grid`), and
a real, measured instance of "why a named net is usually several islands"
above: this design has no PDN, so every standard-cell row's power rail is
its own disconnected island (one island per row per net; before issue
#1442's row-rail fix, missing filler cells left literal gaps *within* a
row's own rail too, fragmenting it into 88 `VPWR` / 105 `VGND` islands —
see `tests/test_power.py`'s docstring for the full before/after story).

**The paired fixture that shows what a PDN changes (issue #2079).** "17
islands" is a property of *this routing*, not of `klt power`, and the corpus
now carries the control that proves it: `tests/corpus/place_and_route/
gcd-pdn.gds.gz` is the same `gcd` design through the same pipeline **with**
a real `request.power` PDN (ORFS's own `platforms/sky130hd/pdn.tcl` met1
followpins rail plus met4/met5 straps). Run against the full `met1`–`met5` +
`via1`–`via4` stackup that PDN actually occupies, it resolves to exactly
**1 `VPWR` island and 1 `VGND` island** (500 nodes, 1594 edges, zero
warnings) — one connected mesh. Run against the same two-metal spec above,
it reports 17 + 17 again, because the straps that connect the rows live on
met4/met5 and this command only ever sees the layers a spec declares. Both
halves are pinned by `tests/test_power.py`'s
`test_gcd_pdn_fixture_resolves_each_supply_to_one_island`; see
`tests/corpus/README.md`'s "`gcd-pdn`" section for that fixture's
provenance.

Adding `pads` (one per island, at each rail's left-hand end) and a
`current_model` (0.2 mA hung on each `VPWR` rail's far end) to that same
spec — with both metal roles at `0.125` ohm/sq, a sky130-order sheet
resistance — turns the run into a full IR-drop solve. Every one of the 34
islands gets an operating point, all 68 nodes solve, no current is
stranded (`unsolved_current_a: 0.0`), each island's `pad_current_a`
balances its own load exactly, and the run is warning-free. The 17 loads
total 3.4 mA; the worst droop is **9.58 mV** on the worst-case `VGND`
island, almost exactly twice the worst `VPWR` droop of 4.79 mV — because
abutting standard-cell rows share a ground rail, so 4 of the 17 `VGND`
islands collect *two* rows' return current (0.4 mA) while every `VPWR`
island carries one row's 0.2 mA. That is the rails' own
`I * 0.125 ohm/sq * L/W` arithmetic, read back out of a real routed
layout. The same network is
then handed to ngspice, which reproduces every node voltage to `1e-9` V and
every branch current to `1e-12` A (`tests/test_power.py`'s
`test_gcd_fixture_solves_for_a_real_ir_drop_map` and
`tests/test_power_ir_cross_check.py`'s
`test_gcd_routed_design_matches_ngspice`).

Adding `current_limit_a_per_um: 0.0028` (sky130's own `met1`/`met2` EM
limit — `DCCURRENTDENSITY AVERAGE 2.8` in a real
`sky130_fd_sc_hd__nom.tlef`, meaning 2.8 mA/um) to both metal roles turns
the same run into a full EM check. Every one of the 34 solved edges
carries a well under 1 mA branch current on rails at least `0.14` um wide
(sky130's own `met1`/`met2` minimum routing width), so every checked edge
passes comfortably (`em_verdict.status: "pass"`, `fail_count: 0`) —
`tests/test_power.py`'s `test_gcd_fixture_em_verdict_passes_on_real_rails`
pins this as a regression: a real routed design's rail currents are, by
construction, nowhere near a real PDK's EM limit at this macro's modest
load. The golden pass/fail *classification* itself (an edge engineered to
be just over vs. just under a declared limit) is validated on the smaller
synthetic fixtures in "EM current-density verdict" above, not on this
real-fixture scale check.

## Worked example: a real fleet canary (`sky130-modexp`, issue #1322)

The `gcd` worked example above is `klt power`'s own in-repo worked-example
netlist — real `klt place-and-route` output, but not a *fleet canary*, the
class of design epic #712's own acceptance criterion 3 asks `klt power` to
be "validated ... on" (Phase 2, issue #1322). `2AMLogic/sky130-modexp` is
that fleet canary: a real, separately-maintained digital block carried
through `klt synthesize` + `klt place-and-route` (real OpenROAD) to a
routed GDS, vendored into this repo as
`tests/corpus/place_and_route/modexp_canary.gds.gz` (see
`tests/corpus/README.md`'s own section on it for full provenance) — an
order of magnitude larger than `gcd` (718 cells vs. 61).

```bash
klt power tests/corpus/place_and_route/modexp_canary.gds.gz modexp.power.json --format json
```

with the same sky130 met1/met2/via1 stackup the `gcd` example above uses.
Extraction alone resolves this larger, still-PDN-free design (same "no PDN
generation" v1 scope note as `gcd`) into **216 separate `VPWR` islands and
228 separate `VGND` islands** (888 nodes, 444 edges, zero warnings) — more
islands than `gcd`, in proportion to its larger cell count, the same
"why a named net is usually several islands" story playing out at a
different scale.

**Grounding the current model in a real measured number, not a hand pick.**
The `gcd` example above hangs an arbitrary `2e-4` A on each `VPWR` rail;
this canary instead uses `sky130-modexp`'s own measured `estimated power
0.876 mW` (`tt_025C_1v80`, 1.8 V — its
`verification/records/place-and-route/records/20260814-203901-c741877.md`
record) — `total_current_a = 0.876 mW / 1.8 V ≈ 0.487 mA`, spread evenly
across all 216 `VPWR` islands' own far ends (`≈2.25 µA` each). Every
island solves (`unsolved_current_a: 0.0`), and the worst-case droop is
**0.0443 mV** — much smaller than `gcd`'s 9.58 mV, because this canary's
per-island current is ~90x smaller than `gcd`'s hand-picked figure (a real
design's *average* current spread across many more, mostly lightly-loaded
rails, versus `gcd`'s single made-up per-rail load). Adding the same real
sky130 `DCCURRENTDENSITY` limits (2.8 mA/µm met1/met2, 0.29 mA via) as the
`gcd` example turns this into a full EM check: every one of the 444 solved
edges passes comfortably (`em_verdict.status: "pass"`, `fail_count: 0`).
Pinned as regressions in `tests/test_power.py`'s "Acceptance: a real fleet
canary" section (`test_modexp_canary_extracts_a_real_power_grid`,
`test_modexp_canary_solves_for_real_ir_drop_map`,
`test_modexp_canary_em_verdict_passes_on_real_rails`).

**`klt signoff` reports pass/fail on this canary** (epic #712's acceptance
criterion 3's remaining clause, closed by issue #1321 landing before this
phase): feeding this exact `klt power --format json` envelope to `klt
signoff` reports `status: "pass"` (`em_verdict.status: "pass"`,
`fail_count: 0`) — see [`docs/cli/signoff.md`](signoff.md)'s "`klt power`
evidence (envelope aggregation only)" section for the pass/fail rule itself, and
`tests/test_power.py`'s `test_modexp_canary_klt_signoff_reports_pass` for
this exact run pinned end to end (`run_power` → `build_signoff`).

**Gaps and caveats this run surfaces, stated plainly (epic #712 acceptance
criterion 4):**

- **No power-delivery network exists to analyse.** `klt place-and-route`
  (issue #700) generates no PDN in its v1 scope — the 216/228-island
  fragmentation above is not a `klt power` artifact, it is what a
  PDN-free routed design's power grid actually looks like: every
  standard-cell row's own rail segment, disconnected from every other
  row's. A real IR-drop/EM signoff needs a real PDN (straps + rings +
  a via-stitched mesh from pad to every row) before its droop number means
  anything close to what a chip-level supply actually sees; this run's
  0.0443 mV is a lower bound on a PDN-free design's own rail resistance,
  not a chip-level droop prediction.
  - **Also true for `gcd`** — this is not new information issue #1322
    itself discovered, since `docs/cli/power.md` already documented it
    for `gcd` above; recorded again here because it is the single most
    consequential caveat for *this* run's own headline numbers.
- **The current model is a coarse, uniform proxy, not per-instance
  activity.** `sky130-modexp`'s own place-and-route record reports one
  *aggregate* `estimated power` figure for the whole design, not a
  per-standard-cell breakdown — there is no `toggle_rate_hz`/
  `capacitance_f` per instance to feed Phase 2's activity-weighted mode
  (`current_model.instances[].activity`, issue #1320) with. Spreading the
  aggregate evenly across every `VPWR` island is a defensible order-of-
  magnitude proxy (grounded in a real measured total, unlike `gcd`'s
  hand-picked constant), but it assumes every row draws the same current,
  which is almost certainly false for a real design with a non-uniform
  logic distribution (e.g. the multiplier/adder-heavy datapath rows
  `docs/design/sky130-modexp-canary-signoff-status.md`'s critical-path
  analysis names). A real per-instance current model needs either a
  gate-level power tool's own per-cell breakdown or a VCD/SAIF-derived
  toggle-rate report feeding Phase 2's activity mode — both out of scope
  for this issue.
- **DRC/LVS signoff on this exact GDS is a separate, not-yet-closed
  question**, tracked in `sky130-modexp`'s own repo and Epic #700's phase
  tracking (`docs/design/sky130-modexp-canary-signoff-status.md`): DRC is
  clean, but LVS is not (1324 mismatches, attributed to extraction-
  methodology gaps, not a real connectivity defect). `klt power` does not
  depend on LVS-clean geometry (it only needs power/ground metal and via
  connectivity, not full device-level correctness), so this run's own
  IR-drop/EM verdict stands on its own — but a full T1 claim for this
  canary is still gated on that separate, already-tracked LVS gap.

## Scope and limitations

- **No device recognition, wire/via connectivity only (by design).** Unlike
  `klt extract`, `klt power` never registers a device extractor — a power
  net's geometry is whatever the declared `stackup`/`vias` layers
  physically connect, nothing more. A net that also draws current through
  a transistor body tie or a well tap is not modelled differently; this
  command only sees drawn metal/via shapes. `devices[]` (see "Device bodies
  are not wires" above) is the one, deliberately narrow exception: it
  *removes* a declared device body from the wire graph so it stops
  conducting, but it still does not model the device — nothing inserts the
  body's own impedance into the resistor network.
- **A rectangle is one resistor; a non-rectangle is a mesh, never a
  bounding box.** A rectangular merged polygon becomes exactly one resistor
  edge from its longer-axis length/width. A non-rectangular one (an L/T/
  comb-shaped bus, a PDN ring) is decomposed into rectangles and modelled
  per sub-segment, or, with 45° edges, modelled along its centrelines; one
  that neither model covers (another angle, an uncovered octilinear shape,
  or over the cell cap) makes its island `unsolved_reason`-flagged with no
  network at all. Either way the bounding box is never used as a stand-in —
  it understated resistance and overstated EM headroom. The mesh is still a
  finite-difference approximation of a 2-D current distribution (current
  is routed centre-to-boundary per cell), and it is biased *toward* higher
  resistance, not lower. See "Non-rectangular segments" above.
- **Via taps snap to an endpoint of the rail they land on, not a true
  T-junction.** A via landing partway along a long rail is wired to
  whichever of *that rail's* two endpoints is closer, not to a new node
  spliced in at the via's exact position. The search is scoped to the
  merged polygon the via shape actually touches, per role — so it preserves
  every island's real connectivity and each rail's total resistance, at the
  cost of a small positional error in exactly where along a rail a given tap
  electrically lands — immaterial for a short rail (the common case; see
  the worked example above), more so for a very long strap with several
  taps along its length. Precise T-junction splitting is a natural
  follow-up once needed. (Before issue #2259 the search ran over every rail
  the *net* owned on that role, which on a trunk-and-stub rail wired a
  trunk tap to an unrelated stub that happened to be nearer — fragmenting a
  single island into disconnected components that then reported `no_pad`
  behind a `worst_case_droop_mv` of `0.0`.)
- **A via that lands on no modelled segment of a role it declares is
  skipped**, with a `warnings` entry naming the via, its position, and the
  missing role. That normally means the spec's `vias[].between` does not
  name the roles the shape really joins; wiring it to the nearest rail it
  does *not* touch would invent connectivity the layout has not got.
- **One merged via shape = one resistor, `resistance_ohm / n_cuts`.** A
  via array drawn as a single merged shape has lost its individual cut
  outlines, so the cut count is *derived*, not read: from the via's
  `cut_size_um`/`cut_space_um` and the shape's bounding box (area for a
  non-rectangular shape, with a warning). Without those keys `n_cuts` is 1
  (`n_cuts_source: "assumed"`) and the spec's `resistance_ohm` is used
  verbatim per merged polygon, which overstates a multi-cut array by roughly
  its cut count — give the cut geometry, or pass the already-combined value.
  An irregular array (missing cuts, mixed pitches) is counted as if full.
  EM `current_limit_a` is not scaled by `n_cuts`. Each via edge reports
  its merged polygon's `area_um2` (issue #2345), so a run whose via edges
  all carry many-array-sized areas is distinguishable in data from one
  solved per individual cut.
- **Pads and instances snap to existing nodes.** A pad or an instance is
  wired to the nearest *extracted* node on its net, not spliced into a rail
  at its exact position — same trade, and same "immaterial for a short
  rail, less so for a long strap" caveat, as via taps above. Unlike a via
  tap, this search is **not** scoped to one merged polygon: a pad/instance
  coordinate is a spec-declared point that need not sit on any drawn shape,
  so there is not always a polygon to scope to. It can therefore attach a
  pad sitting on a long trunk to a nearer stub node instead of the trunk's
  own end. That is a positional error only — it cannot sever connectivity
  the way the via case could, because the stub and the trunk are in the
  same island either way.
- **The IR-drop solve itself is still a single DC operating point.** This is
  a resistor-network solve at one instant, not a transient (`di/dt`)
  simulation: no decoupling capacitance, no package/board parasitics, and no
  time axis — every instance's current (however it is derived) is treated as
  a constant injection for the one operating point that gets solved. Full
  transient/dynamic IR drop (a droop waveform over time, not one worst-case
  number) remains a later phase of epic #712.
- **Where that per-instance current comes from is no longer static-only,**
  though (issue #1320, Phase 2 — see "Activity-weighted current mode"
  above). `current_model.instances[]` may set a static `current_a` magnitude
  (the caller's own average/peak number, taken verbatim — Phase 1b's
  original behaviour, unchanged) *or* an `activity` object
  (`toggle_rate_hz` × `capacitance_f` × `vdd_v`, a synthesis/P&R
  switching-activity estimate `klt power` computes for the caller). Either
  way, `klt power` never derives toggle rates or capacitances itself from a
  netlist, a VCD/SAIF file, or a liberty file — those remain caller-supplied
  inputs, same as `current_a` always was.
- **EM limits are opt-in per role, not a built-in PDK table.** `klt power`
  never bundles PDK electrical rules itself (see CLAUDE.md's "open PDKs
  only" discipline) — a caller supplies `current_limit_a_per_um`/
  `current_limit_a` per `stackup`/`vias` role exactly as `sheet_resistance_
  ohm_per_sq`/`resistance_ohm` already work, citing wherever that number
  came from in `current_limit_source`. A role that declares no limit
  contributes edges `em_verdict` cannot check (`unchecked_edge_count`, not
  a failure) — see "EM current-density verdict" above.

## Checked-work coverage

The [common v1 coverage contract](../coverage-contract.md) is additive to
this command's existing envelope, and `status`/`em_verdict.status` are
derived from it through the [common rollup rule](../coverage-contract.md#the-common-rollup-rule-version-2109)
(`coverage_rollup()`/`rollup_status()` in `klayout_tools.coverage`, issue
#2109; adopted for this path by issue #2116) — the same eight-row decision
table every other coverage-adopting `klt` verb applies, not a `power`-
specific rule.

`coverage.scope` is `electromigration`. Checked IDs name net/island/edge
currents compared to declared limits. Missing limits or unavailable branch
currents are skipped (`missing_current_limit`/`unavailable_branch_current`).
Without a requested current solve, EM work is `inapplicable`
(`no_current_solve_requested`) and the result is `not_checked`, exit 4;
network extraction remains available in the report. A nonempty skipped-edge
list can never coexist with an unconditional `pass` (#1988's operator rule):
successful checks alongside skipped edges elsewhere in the design report
`pass_partial`, exit 0, instead. The additive top-level `status` mirrors
`em_verdict.status` when present: `fail` exits 3, `not_checked` exits 4, and
`pass`/`pass_partial` exit 0. The existing signoff refusal for
`pass_partial` is unchanged.

Completed refusal/failure reports remain on stdout; actual invocation errors
retain exit 1 and the stderr error envelope.

## Exit codes

| Exit code | Meaning                                                                                              |
| --------- | ------------------------------------------------------------------------------------------------------ |
| `0` | EM verdict is `pass` or the existing `pass_partial`. |
| `1`       | Failed to run: layout/spec file not found or unreadable, a malformed `power_nets`/`stackup`/`vias`/`pads`/`current_model` declaration, an ambiguous top cell (pass `--top`), or **every** requested power net matched no geometry at all. Also an imported `klayout` module below the supported floor (issue #10842; see [Engine version compatibility](../design/klayout-engine-version-pin.md#engine-version-compatibility)). |
| `2`       | Usage error (argparse) — missing/invalid arguments.                                                    |
| `3` | An EM limit was exceeded. |
| `4` | No actual electromigration checks; `status: "not_checked"`. |

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `4` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

## See also

- [#712](https://github.com/2AMLogic/klayout-tools/issues/712) — the parent
  power/IR-drop + EM signoff epic. Acceptance criterion 3 ("validated ... on
  at least one routed canary") is closed by #1321 (signoff integration) and
  #1322 (the real `sky130-modexp` canary run, this document's "Worked
  example: a real fleet canary" section above).
- [#845](https://github.com/2AMLogic/klayout-tools/issues/845) — Phase 1b,
  the static IR-drop solve this command's resistive network feeds
  (`klayout_tools/ir_solver.py`, validated in `tests/test_ir_solver.py` and
  cross-checked against ngspice in `tests/test_power_ir_cross_check.py`).
- [#846](https://github.com/2AMLogic/klayout-tools/issues/846) — Phase 1c,
  the per-net EM current-density verdict (`em_verdict`, this document's "EM
  current-density verdict" section above).
- [#1320](https://github.com/2AMLogic/klayout-tools/issues/1320) — Phase 2,
  the activity-weighted current mode (`current_model.instances[].activity`,
  this document's "Activity-weighted current mode" section above).
- [#1321](https://github.com/2AMLogic/klayout-tools/issues/1321) — the
  `klt signoff` `"power"` evidence kind this document's "Worked example: a
  real fleet canary" section's `klt signoff` run depends on (see
  [`docs/cli/signoff.md`](signoff.md)'s "`klt power` evidence (envelope
  aggregation only)" section).
- [#1322](https://github.com/2AMLogic/klayout-tools/issues/1322) — Phase 2
  of epic #712's acceptance criterion 3, closed by this document's "Worked
  example: a real fleet canary (`sky130-modexp`, issue #1322)" section
  above: `klt power` run end to end on a real routed digital canary, not
  only the `gcd` corpus fixture.
- [`docs/cli/place-and-route.md`](place-and-route.md) — `klt place-and-route`,
  the source of the routed layouts this command analyses (and of the "no
  PDN generation in this v1" fact "Why a named net is usually several
  islands" above depends on).
- [`docs/cli/mom.md`](mom.md) — `klt mom`'s spec-file convention this
  command's `stackup` deliberately mirrors (layer/datatype-keyed roles,
  caller-supplied electrical properties).

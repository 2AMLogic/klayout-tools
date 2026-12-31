# Layout plan execution (`klayout_tools.layout_plan_execute`)

**Phase C** of the netlist-driven-layout epic
([`docs/design/netlist-driven-layout-spike.md`](../design/netlist-driven-layout-spike.md),
section 3 for the compilation strategy, section 4 for the phase breakdown)
— the phase that turns a validated
[`klt.layout_plan.request/1`](layout-plan.md) document into a real,
generated/placed/routed layout. Phases A
([`netlist_digest.py`](../../src/klayout_tools/netlist_digest.py)) and B
([`layout_plan.py`](../../src/klayout_tools/layout_plan.py),
[`layout-plan.md`](layout-plan.md)) are the prerequisites this phase builds
on; [`klt gen`](gen.md) and [`klt gen-compose`](gen-compose.md) are the two
already-shipped verbs it compiles onto — this phase adds no new
generator and no new placement/routing engine; it is reachable from the
shell as `klt layout-plan execute` (below).

## Command line

```sh
klt layout-plan execute request.json --format json
```

`klt layout-plan execute <request>` reads a `klt.layout_plan.request/1`
JSON file and passes the decoded request to `execute_layout_plan_document()`.
It uses the file's directory as `request_dir` to resolve relative
`netlist.path` values as [`klt gen-compose`](gen-compose.md) does.
The default (`--format text`) prints a summary. With `--format json` the
command writes the full response to stdout using the [JSON contract](../json-contract.md).
It adds no routing, placement or geometry logic, and no `--output` /
`--work-dir` flags — set `options.output` in the request.

| Exit | Meaning |
| --- | --- |
| 0 | Executed; every net routed and mapped — or routing was not requested (`routing.enabled: false`, issue #11244), in which case the summary says `routing: disabled (placement only)` and the response's `routing_enabled` is `false` |
| 1 | Unreadable request file, invalid JSON, plan validation failure (`LayoutPlanError`/`LayoutPlanUsageError`), or execution failure (`LayoutPlanExecuteError`) |
| 2 | Usage error from argparse: the `request` argument omitted, or an unsupported `--format` value — exits before the request file is read |
| 3 | All groups placed, but `unrouted_nets[]` or `unmapped_netlist_nets[]` is non-empty (an unrouted-on-request net does not count). Stdout contains a summary by default or the full response with `--format json`. |

Existing limits apply unchanged: topologies are generator-keyed and there
is no "row of unlike devices" topology — see
[`custom-transistor-layout-study.md`](../design/custom-transistor-layout-study.md)
§3. That limit is about *topology*, not about *mixing*: a block of
individually sized MOSFETs, poly resistors and MIM caps — including one with
two PMOS body nets — is placed and routed as one group per device; see
[Workflow: a mixed sky130A block with two PMOS body nets](#workflow-a-mixed-sky130a-block-with-two-pmos-body-nets)
below.

## What execution does

Per [`layout-plan.md`](layout-plan.md)'s own "What it deliberately does not
do" table, Phase B stops at "is this plan internally consistent." Execution
picks up from there, entirely by calling existing, already-shipped
machinery:

1. **Per-group generation** — resolve each `device_groups[]` entry's `klt
   gen` `params` (netlist-derived sizing from the Phase A digest, with
   `params` overrides layered on top — see "Parameter resolution" below),
   then call [`klt gen`](gen.md)'s `generate()`.
2. **Row-of-rows placement** — compile `rows[]` (plural, stacked
   vertically) onto [`klt gen-compose`](gen-compose.md)'s existing
   `"explicit"` placement strategy: each row's horizontal offsets reuse
   `compute_row_offsets` unchanged; rows stack vertically by each
   preceding row's tallest group, plus an inter-row margin (`rows[].margin_um`,
   or a declared-spacing default — see "Row-of-rows placement and abutment"
   below) so vertically-adjacent groups no longer default to `0.00um`
   separation (issue #1170).
3. **Abutment as a placement constraint** — `abutment[]` (edge-to-edge,
   with a declared `gap_um`) is solved entirely in this module, as a
   translation applied on top of the row-of-rows result, before
   `gen-compose`'s `"explicit"` strategy ever runs.
4. **Derived connectivity** — the netlist digest's own device-to-net map is
   compiled into `gen-compose`'s existing `connectivity[]`; a net touching
   three or more device-group ports becomes an ordinary bundle entry —
   `gen-compose.compose()` already routes every `connectivity[]` entry
   through `route_bundle()` regardless of pin count (issue #1073), so this
   module never calls the router directly.
5. **Composition** — one [`klt gen-compose`](gen-compose.md) `compose()`
   call does the actual generation/placement/routing pass; with
   `routing.enabled: false` that call is declare-only and the pass stops
   after placement (see "Placement only" below).

No new placement or routing primitive is added anywhere in this phase —
every one already existed in `gen_compose.py`.

## Using it

```python
from klayout_tools.layout_plan_execute import (
    LayoutPlanExecuteError,
    exit_code_for,
    execute_layout_plan,  # plan + an already-built digest
    execute_layout_plan_document,  # plan; builds the digest itself
    partial_success,
)
from klayout_tools.layout_plan import LayoutPlanError  # Phase B's own errors

try:
    response = execute_layout_plan_document(request, request_dir=".")
except LayoutPlanError as exc:  # Phase B validation failure
    raise SystemExit(1)
except LayoutPlanExecuteError as exc:  # Phase C execution failure
    raise SystemExit(1)
raise SystemExit(exit_code_for(response))
```

A schematic-flow (simulation-form, `X`-card) netlist needs the conversion
options on the request's `netlist` object — `netlist.form: "subckt-call"`,
`netlist.deck` (`"sky130"`/`"gf180mcu"`) and optionally `netlist.device_map` —
not `klt lvs`'s `reference.*` keys. See the `netlist.*` rows of the
[request table](layout-plan.md#request).

- `execute_layout_plan(request, digest, *, request_dir=None, work_dir=None)`
  — the pure-ish function: `digest` is a
  [`build_netlist_digest()`](../../src/klayout_tools/netlist_digest.py)
  result the request's own `netlist` fields were ingested from. Calls
  [`layout_plan.validate_layout_plan`](layout-plan.md) itself — never a
  second, independent validation pass — before doing anything else.
- `execute_layout_plan_document(request, *, request_dir=None, work_dir=None)`
  — builds the digest itself from the plan's own `netlist` fields,
  mirroring `validate_layout_plan_document`'s own convenience-wrapper
  shape.
- `work_dir` is where each per-group `klt gen` GDS artifact lands before
  `compose()` reads it back in. Defaults to a fresh, auto-cleaned temporary
  directory — the composed output is fully self-contained afterwards, so
  nothing under `work_dir` needs to survive the call. Pass an explicit
  directory to keep the intermediate per-group artifacts around for
  inspection.
- `partial_success(response)` / `exit_code_for(response)` — see "Exit
  codes" below.

## Parameter resolution

For every `device_groups[]` entry, this module resolves the `params` a
`klt gen` request needs in two layers, in this order:

1. **Netlist-derived sizing** — for the families that carry a real
   length/width-style parameter in the Phase A digest *and* map one
   netlist device onto one generated unit device:

   | Generator | Digest params consumed | `klt gen` params set |
   | --- | --- | --- |
   | `mos_array` | MOS `L`, `W` | `l_um`, `w_um` |
   | `diff_pair` | MOS `L`, `W` | `l_um`, `w_um` (per-unit — see below) |
   | `esd_device` | MOS `L`, `W` | `l_um`, `finger_width_um` |
   | `res_array` | resistor `L`, `W` | `length_um`, `width_um` |
   | `cap_array` | capacitor `A`, `P` (solved — see below) | `plate_w_um`, `plate_h_um` |

   A digest value of exactly `0.0` (KLayout's own structural default for
   an unset device-class parameter — e.g. a resistor written in the bare
   `R<name> n1 n2 <ohms>` SPICE form, with no `L=`/`W=` at all) is treated
   as "the netlist did not specify a geometric size," not "the netlist
   specifies a zero-sized device" — it is skipped, falling back to the
   generator's own documented default (or a `params` override) instead of
   handing the generator a rejected value. `bjt_array` gets no
   netlist-derived sizing at all — a real schematic-flow bipolar device
   (sky130's fixed-geometry `pnp_05v5` family) carries no length/width
   call-site parameter to derive from. `resistor_strip`, `guard_ring`,
   and `bond_pad` get none either — `resistor_strip` draws its
   whole unit-resistor string as **one** 2-port cell with no per-device
   mapping to derive from (its DRC-clean successor `res_array` is the
   generator to use for a real netlist-driven block); the other two are
   enclosure/boundary generators with no per-device sizing concept.

   When a group's devices disagree on a netlist-derived value (a
   pathological case — every unit in a matched group should share the same
   schematic sizing), the first device's value wins and every disagreement
   is recorded in `warnings[]`, never silently averaged or dropped.

   `cap_array`'s plate is *solved* rather than copied (issue #8615). The
   digest does not carry a capacitor's `W`/`L`: `netlist_normalize` converts
   a subcircuit-call capacitor's `W`/`L` into plate area `A = W*L` and
   perimeter `P = 2*(W+L)` (the same pair `klt extract` reports for a drawn
   capacitor), so the unit plate is solved back from that pair — `w + h = P/2`
   and `w*h = A` give `w, h = (s ∓ √(s² − 4A)) / 2` with `s = P/2`. The
   digest keeps no record of which of `W`/`L` was which, so **the larger
   root is always `plate_w_um`**: a `W=9 L=9` capacitor resolves
   `plate_w_um=9.0`, `plate_h_um=9.0`, and a `W=4 L=10` capacitor
   (`A=40`, `P=28`) resolves `plate_w_um=10.0`, `plate_h_um=4.0`. When no
   plate is derivable — `A` or `P` is `0.0`/absent (a bare
   `C<name> n1 n2 <farads>` card, or a class whose digest exposes neither)
   or the pair admits no rectangle (`A` above the square's `(P/4)²`) — the
   generator default (or a `params` override) stays and a `warnings[]`
   entry names the device and why; the exit code is unchanged. A
   `cap_array` **bank** — `connect: "parallel"` or `stack: 2`, which draws
   its `num` units as *one* two-terminal capacitor of `num × C_unit` — is
   likewise not derived from (its netlist `A`/`P` describe the whole bank,
   not a unit plate) and carries a `warnings[]` entry saying to set
   `plate_w_um`/`plate_h_um` explicitly.

   `diff_pair`'s `w_um` `klt gen` param is the width of one **unit
   sub-instance**, not the matched device as a whole — `_diff_pair_layout()`
   draws each of the two matched devices as `params.splits` interleaved unit
   instances (default `splits=2`). To keep the drawn device's total width
   matching the netlist `W`, a netlist-derived `w_um` for a `diff_pair`
   group is auto-divided by the group's resolved `splits` (the group's own
   `params.splits` override, or `2` if not overridden) *after* `params`
   overrides (layer 3, below) are applied — so a `W=20` device with the
   default `splits=2` resolves `w_um=10.0`, and a `warnings[]` entry always
   names the auto-division whenever the resolved `splits` is not `1` (even
   though the result now matches the netlist, a caller relying on the
   `splits=2` default should still be told their `w_um` was derived, not
   copied, from the netlist `W`). This division only applies to a
   netlist-derived `w_um` — an explicit `params.w_um` override is the
   caller directly setting the per-unit PCell param and is left alone.
   `mos_array`'s `w_um` mapping is unaffected: a `mos_array` group's
   `rows`/`cols` are set explicitly by the plan author, so the
   one-netlist-device-to-one-unit-device correspondence this section
   otherwise assumes actually holds there.

2. **`device_groups[].topology`** (when declared) is layered in as
   `params.topology` **only for `mos_array`/`bjt_array`** — the only two
   generators with an identically-named `klt gen` params field to receive
   it (`_TOPOLOGY_PARAM_GENERATORS` in `layout_plan_execute.py`). A
   generator outside that set can still carry a declared topology past
   Phase B — today, only `diff_pair`/`common_centroid`, the one
   generator/value pair `layout_plan_groups._GENERATOR_TOPOLOGY_SUPPORT` allows for
   a generator with no `params.topology` of its own — and it is left as a
   plan-level assertion only: `diff_pair` always draws a common-centroid
   cross-quad pattern, so `common_centroid` already matches what it draws
   and is accepted silently, with nothing injected into `params` (injecting
   it would make `klt gen` hard-reject the call as an unknown param). A
   future generator/topology pair that would *change* the drawn layout but
   still can't be expressed as a `klt gen` param would need a `warnings[]`
   entry instead of this silent-accept treatment — no such case exists
   today.

3. **`device_groups[].params` overrides** (read from the request document,
   not from Phase B's validated response — Phase B only shape-checks
   `params`, so it does not echo it back) are applied last, winning over
   both of the above. A `params` override that diverges from a
   netlist-derived value is legitimate (e.g. a layout-only fudge factor)
   but is always reported in `warnings[]`, never silent, per the spike's
   own "advisory, not authoritative" precedent for a schematic/layout
   sizing mismatch.

## Connectivity derivation

A `device_groups[]` entry's `devices[]` (already resolved by Phase B to
fully-qualified `{name, device_class}` pairs) is looked up directly in the
digest to read each device's own `terminals` map (`{terminal_name:
net_name}`). Which generated port a given terminal corresponds to is
resolved generically, without hardcoding any generator's port-*prefix*
convention: every port in that group's own `generate()` response whose
`name` ends in `_<suffix>` (e.g. `_S`, `_D`, `_G`, `_A`, `_B`) is a
candidate for that suffix, in the order `generate()` emitted them (always
per-unit-device contiguous); the `k`-th declared device in
`device_groups[].devices` binds to the `k`-th candidate for each of its own
terminals' suffixes.

| Generator | Digest terminals mapped | Generated port suffix |
| --- | --- | --- |
| `mos_array`, `diff_pair`, `esd_device` | `S`, `D`, `G` | `_S`, `_D`, `_G` |
| `bjt_array` | `E`, `B` | `_E`, `_B` |
| `res_array` | `A`, `B` | `_A`, `_B` |
| `cap_array` | `A`, `B` | `_BOT`, `_TOP` |

**`diff_pair` legs must be electrically distinct (#5765).** Differential
inputs need distinct gate and drain nets. With `params.mirror: true`, a
current mirror may share its gate when one device is diode-connected and
the other has a distinct drain. The reference netlist in
`examples/signoff/schematic.spice` connects both gates and the input
device's drain to `VIN` and the output drain to `VOUT`. A shared drain,
a repeated device or a shared differential input produces an application
error (exit 1) naming both devices and the shared terminal and net.

The usual way to hit this is a **folded MOS**: a `form: "subckt-call"`
digest expands `XM1 ... nf=2` into per-finger devices `1_F0` and `1_F1`
(each carrying the per-finger `W`; issue #1487) and offers no device named
`1` at all — so a folded schematic instance cannot be declared as one leg.
Declaring two fingers *of the same instance* (`["1_F0", "1_F1"]`) is the
shorted-pair error above, not a pair. Two declarations do work:

- Write the reference netlist's matched pair with no `nf` (or `nf=1`) and
  let `params.splits` do the folding, so each leg is one digest device.
- Drive [`klt gen-compose`](gen-compose.md) directly with explicit
  `connectivity[]`.

A `splits > 1` `diff_pair` also wires only one sub-instance per leg today
(the generator draws each leg as several unstrapped sub-instances); that
wiring gap and its generator-side strapping fix are tracked in #5557. A
shared-gate `mos_array` group is unaffected — a bias rail is legitimate
there; the check is scoped to `diff_pair`.

**Tap/ring nets (`device_groups[].net`, #5095).** A `guard_ring` group may
declare an optional `net` naming a digest net (e.g. `"VSS"`). The ring's
first generated port (`TAP_N`; the four `TAP_*` ports sit on one closed ring,
so one stands for the conductor) joins that net's pin set exactly like a
device terminal would, so the net gets a `connectivity[]` entry (when it has
two or more pins) and is no longer reported in `unmapped_netlist_nets[]`. `net`
on any other generator, or a net absent from the netlist digest, is an
application error (exit 1). Plans without `net` are unchanged.

**Body/bulk nets (#5546).** A MOS `B`/bulk terminal has no row above
because a body tie is a property of the *group*, not of a device: one well
(pfet) or substrate (nfet) contact shared by every unit in the array, with
no `_B`-suffixed per-device port to bind. It is therefore bound
group-level, automatically, with no request field. For each `mos_array` /
`diff_pair` / `esd_device` group, the `B` net its declared devices sit on
gets **one** pin on that group's own tie port — the first `TAP_PAD<k>` pad a
ring-less array draws on a family with a tap-distance rule (gf180mcu), the
shared `WELL_TAP` port a ring-less pfet array draws on a family whose deck
derives the tie from an in-well implant tap (sg13cmos5l, #1473/#5948), or,
when the group draws its own guard ring instead (`params.add_guard_ring`,
which suppresses the pads), that ring's first `TAP_<side>` port. The pin
then flows through `connectivity[]` / `pins[]` /
`unmapped_netlist_nets[]` exactly like a device-terminal pin.

Two cases do not bind:

- **The group's declared devices disagree about their body net** and the
  group has a tie port: an application error (exit 1) naming the group and
  the conflicting nets, rather than the silent short one shared tie would
  draw between them. Split the group so each body net gets its own.
- **The group has no tie port at all** — a ring-less array on a family with
  no tap-distance rule (sky130), or either flavor on a family whose only
  drawn tie is the pfet well tap (sg13cmos5l's nfet). Nothing is bound and
  one `warnings[]` entry names the group and the untied net, so the gap is a
  same-run signal instead of a later LVS surprise. The warning is suppressed
  when a `guard_ring` group's own `net` (above) already names that net.

**This is a behaviour change for gf180mcu and sg13cmos5l plans.** A plan
whose MOS bodies used to be left untied now gains a pin per MOS group on its
bulk net, which the router has to reach. A plan that exited `0` before can
exit `3` with the bulk net in `unrouted_nets[]` and a reason in
`unrouted_reasons[]` — an honest report of a tie that was previously missing,
not a regression. A group whose own ring encloses its devices usually needs
its tie to route on a metal above the primary plane to get out past the gate
pad, and so does a sg13cmos5l `WELL_TAP` tie (#5948): the tap sits just past
the array's outermost diffusion on the same metal1 line as the source/drain
pads, so a same-layer route from a source pad to it crosses that drain pad
and the behind-the-pin guard (#1895) refuses. For the sg13cmos5l well
tie, configure a metal2/via stack with `routing.cross_block_layer_role`
to clear the same-block crossing (#5948).

A BJT `C`/collector terminal is still **deliberately** unmapped — it
conventionally ties to a shared substrate tap a `guard_ring`/collector ring
already owns, not to a per-device port. `guard_ring`, `bond_pad`, and
`resistor_strip` have no row at all — no per-device port concept to map onto (see "Parameter
resolution" above for the last one). A device index past the end of a
suffix's own candidate list (every unit-arity mismatch, including
`mos_array`'s `finger_topology: "series"` mode, whose per-finger port names
never end in a bare `_S`/`_D`/`_G`) degrades to a `warnings[]` entry and
that one pin is simply left off its net — never a wrong, silently-bound
pin.

**This assumes a plan author declares `device_groups[].devices` in the same
relative order the named generator numbers its own unit instances.** This
is exact for `topology: "array"` (row-major — the natural declaration
order) and for every non-reordering generator; a `topology:
"common_centroid"` plan still resolves deterministically, but is only
correctly *paired* electrically when the author's declaration order already
matches the generator's own nearest-center-first numbering — this module
does not reconstruct that numbering itself.

Every digest net with two or more resolved pins becomes one
`gen-compose` `connectivity[]` entry (two pins or ten — `compose()` already
routes every entry through `route_bundle()` regardless of count). A net
resolving to exactly one pin has nothing to route and is silently skipped
(not an error, not `unmapped_netlist_nets[]` — see below). A net resolving
to zero pins across every declared device — including a supply/bulk net no
device's mapped terminal ever reaches — lands in `unmapped_netlist_nets[]`
unconditionally; see "Response" below.

## Row-of-rows placement and abutment

`rows[]` compiles onto `gen-compose`'s `"explicit"` placement strategy
exactly as the spike's section 3 describes: per row,
`compute_row_offsets()` computes horizontal offsets unchanged; rows then
stack vertically, each row's baseline sitting at the running total of
every preceding row's tallest group's height, **plus an inter-row
margin** (issue #1170) added before every row after the first.
`rows[].margin_um`, when set explicitly (including `0.0`, a caller's
deliberate flush-stack choice), always wins; when left unset (the
default), the margin defaults to the larger of the two adjacent rows'
groups' own declared `drc_hints.min_spacing_um` (the same value `klt gen`
generators already report, and the same field `gen-compose`'s own
`"explicit"`-placement clearance advisory reads — see
[`gen-compose.md`](gen-compose.md)). This is why a default (no explicit
`margin_um`) multi-row plan no longer stacks vertically-adjacent groups at
exactly `0.00um` separation, and no longer trips that advisory's "closer
than declared `drc_hints.min_spacing_um`" warning by default. `rows[].align`
(`"bottom"`/`"top"`/`"center"`) positions each group within its own row's
vertical band relative to the row's tallest member.

`rows[].spacing_um`, the horizontal gap between a row's adjacent groups,
follows the same rule (issue #8613). When set explicitly (including `0.0`, a
deliberate flush row) it is used verbatim; when left unset (the default),
**each adjacent pair's** gap is the larger of the two groups' own declared
clearance — per pair, so one wide neighbour does not push every other pair in
the row apart. A single-group row has no pair and is unaffected. The declared
clearance is `drc_hints.foreign_clearance_um` when the generator reports one,
else `drc_hints.min_spacing_um` — the same preference `gen-compose`'s clearance
advisory applies (#2638), so a `cap_array` / `res_array` whose
`min_spacing_um` is a deliberately wide intra-array pitch does not inflate its
neighbours' gaps (this also governs the derived `margin_um`). Without it a
default row placed neighbours at `0.00um`, which tripped that advisory on
every pair and left the router a `0um` channel to jog through.

`abutment[]` is resolved as a final constraint pass, once every `rows[]`-
listed group has an offset: for a pair `{a, b, edge, gap_um}`, the side that
already has a placement anchors the other, translating it so the declared
`edge` sits exactly `gap_um` away. A group with **no** `rows[]` entry at all
(e.g. an enclosure-shaped `guard_ring` group) can still be placed this way,
purely via an `abutment[]` chain anchored to a row-placed group — resolved
iteratively until every group has an offset. A group reachable by *neither*
`rows[]` nor a resolvable `abutment[]` chain is an application error (exit
1): `device_groups[].encloses` is **not** consumed for automatic
enclosure sizing/placement in this phase (see "Scope decisions" below), so
it does not, on its own, place anything.

**Abutment always wins over a row-derived position on the same pair** (the
spike's own open question, resolved here): applying an abutment constraint
to an already row-placed pair changes *only* the coordinate along the
abutment's own axis (top/bottom → the vertical axis; left/right →
horizontal), leaving the perpendicular axis exactly as the row placement
left it. A `warnings[]` entry records every time this actually changes an
already-placed group's offset, so the override is never silent.

**Group origins are snapped onto the PDK manufacturing grid.** Every group's
`offset_um` (`x` and `y`) is snapped to the coarsest `ongrid` grid the PDK deck
declares *as it is resolved*, before any successor is placed from it, because
an off-grid origin makes every shape in the group fail `*.ongrid.1`. Offsets
round away from the anchor (up, except the gap axis of a `left`/`bottom`
abutment, which rounds down), so every `spacing_um` / `gap_um` / `margin_um`
stays a lower bound between neighbours, not just for the first pair. Each group
that moves gets a `warnings[]` entry naming it and the shift; a PDK family with
no ongrid rule is left unchanged.

**Rows and abutments are measured from each group's *oriented* bbox** (issue
#11844). `device_groups[].orientation` is applied about the group's own origin
*before* `offset_um` translates it — the transform `gen-compose` applies to the
block's `bbox_um`, `ports[]` and drawn geometry alike — so the edges a
neighbour has to respect are the oriented ones. The executor lays `rows[]` and
`abutment[]` out from that same oriented footprint, and `spacing_um`,
`margin_um`, `gap_um` and `align` therefore hold between the edges the placed
instances actually have, whatever the orientation (a `rotate_90`/`rotate_270`
group has its width and height swapped). This matters for any generator whose
bbox does not sit symmetrically about its origin (the 1x1 `mos_array` runs
`-0.125..1.215` in x): laid out from the un-oriented report instead, a
`mirror_x`/`rotate_180` neighbour landed 1.09 µm closer than requested
(overlapping by 0.09 µm on a 1.0 µm gap) and a `mirror_y`/`rotate_180` one sat
1.54 µm off its row's bottom edge. Explicit and default clearances, the grid
snapping above and abutment precedence are unchanged.

## Placement only (`routing.enabled: false`)

A consumer that routes a block with its own router needs the groups generated
and placed and the nets derived, with no wire drawn: the executor's own
routes would only collide with what that router adds afterwards. Setting
`routing.enabled` to `false` asks for exactly that (issue #11244):

```json
"routing": { "enabled": false }
```

- **Nothing is routed.** The groups are generated and placed by the same
  rows/abutment pass as any other run, `connectivity[]` is derived from the
  netlist, and `compose()` runs declare-only: no route metal, via or landing
  pad is drawn, on any net. `offset_um` and `bbox_um` of every group are
  those of the same request with routing enabled.
- **`nets[]` still lists every derived net** with its `pins[]`
  (`{block, port}`), `routed: false`, `status: "unrouted"` and
  `route_length_um: null`; every leg's `reason` and the net's
  `unrouted_reasons[]` entry read `routing not requested`. The same names
  stay in `unrouted_nets[]`, and `routing_enabled` is `false`.
- **The exit code is `0`**, not `3`: unrouted *on request* is not a partial
  success. A non-empty `unmapped_netlist_nets[]` still exits `3`, as in a
  run that routes. Gate on `routing_enabled` and `unmapped_netlist_nets[]`
  rather than on `unrouted_nets[]` being empty.
- **Every port is still labelled.** A routed run labels a port on a
  multi-pin net through the router's own net label; with no route drawn,
  `compose()` writes that label at the port's own geometry instead, so
  `pins[].labelled` is `true` for every declared subcircuit port with a
  resolved device port and `klt lvs` has its pins after the external router
  has connected them. Labels keep the `.subckt` header's spelling, as above.
- **Each `device_groups[]` entry reports its `ports[]` in composed-cell
  coordinates** (below), so the external router lands on every
  `nets[].pins[]` `{block, port}` from the response alone.

`enabled` must be a boolean, and `false` cannot be combined with any other
`routing` key (`layer_role`, `width_um`, `cross_block_layer_role`,
`cross_block_width_um`, `nets`): a request that routes nothing has no layer,
width or per-net hint to apply, so such a request is an application error
(exit `1`) rather than a silently ignored field. `enabled: true` and an
omitted `enabled` route exactly as before.

## Verified compaction (`options.compact: true`)

Rows place groups at the spacing the plan declares, so a plan that pads its
rows to leave room for routing keeps that padding in the written layout.
`options.compact: true` (issue #11307) asks execution to try a smaller
placement and accept it only after rerouting and verifying it:

```json
"options": { "cell_name": "glitch_filter_0", "output": "glitch_filter_0.gds", "compact": true }
```

- **The baseline must verify.** The plan is first executed exactly as written
  -- rows, abutment, the partial-route fallback and all -- at a staged output,
  and checked: every net routed, `klt lvs` `match` against `netlist` with the
  device bodies verified, and no violation under the curated deck of the
  resolved PDK family (`klt drc`; a `clean_partial` whose only skipped records
  are the deck's unmodeled rule families passes, as for the route fallback).
  A baseline that does not verify is an application error (exit `1`) and
  nothing is written to `options.output` -- including a placement-only plan
  (`routing.enabled: false`), whose nets are unrouted by request.
- **What may move.** Each group's origin, and nothing else: the constrained
  placement solver (#11306) keeps every pair at least its generators' declared
  clearance apart (`drc_hints.foreign_clearance_um`, else `min_spacing_um`),
  holds each row's groups to their `align` edge, keeps every `abutment[]`
  entry at its exact `gap_um`, holds a group that `device_groups[].encloses`
  names at its baseline offset inside the enclosing group (as it does any pair
  already nested in the baseline, such as a ring around a device), and
  reserves between neighbours a channel for the nets that join them directly
  (one route width to jog through, then one channel-track pitch per further
  net). `rows[].spacing_um` and `rows[].margin_um` padding may shrink to those
  floors; row order, orientation, generator parameters and device geometry
  never change. The request has no symmetry input, so none is derived. A
  declared `encloses` whose ring does not contain its group in the baseline
  is an application error under `compact` (exit `1`).
- **Each candidate is recomposed and rerouted at its origins** through the
  same path as the baseline (the partial-route fallback included) and verified
  the same way. Only a strictly smaller verified candidate -- by the composed
  top-cell bounding box area after routing -- is retained. When a candidate fails, the
  channel reductions back off: every channel pair's floor moves from its
  minimum toward the baseline gap by a grid-aligned fraction chosen by a
  binary search of at most four solver runs, and the best verified result is
  kept throughout.
- **Publication.** Every trial writes under a temporary directory;
  `options.output` is written once -- the smallest verified candidate, or the
  verified baseline when none was smaller -- and `gds_path` names it. The
  exit code is `0` in both cases.
- **The response gains a `compaction` block** (below). With `compact` omitted
  or `false` the plan runs exactly as before, byte for byte; the normalized
  plan of [`klt layout-plan validate`](layout-plan.md) echoes the flag only
  when it is declared.

The optimizer is the `compaction` extra (`uv tool install
'klayout-tools[compaction]'`); without it the opt-in is an application error.
A plan whose rows already sit at their floors reports `no_candidate` /
`already_tight` and keeps its geometry with `area_reduction_fraction: 0.0`.
`options.compact` is separate from [`klt gen-compose`](gen-compose.md)'s
`placement.strategy: "compact"` (#8880), which *places* blocks into columns by
a first fit, unverified; this *shrinks a placed plan* and publishes only what
reroutes and verifies. The same search runs for a direct `klt gen-compose`
request that sets `options.compact` and supplies its own `netlist` -- see
[Verified compaction](gen-compose.md#verified-compaction-optionscompact-11307).

## Response

Extends [`klt gen-compose`](gen-compose.md)'s response shape (per the
spike's section 2 "Response") rather than inventing a parallel one, since
execution's terminal step *is* a composition:

```json
{
  "schema_version": 1,
  "cell_name": "bandgap_top_0",
  "gds_path": "bandgap_top_0.gds",
  "pdk": { "name": "sky130A", "variant": "sky130A", "version": "open_pdks 0fe599b" },
  "bbox_um": { "x0": 0.0, "y0": 0.0, "x1": 58.3, "y1": 22.4 },
  "device_groups": [
    {
      "id": "diffpair",
      "generator": "diff_pair",
      "devices": [{ "name": "1", "device_class": "PFET" }, { "name": "2", "device_class": "PFET" }],
      "resolved_params": { "w_um": 2.0, "l_um": 0.5 },
      "offset_um": { "x": 0.0, "y": 0.0 },
      "bbox_um": { "x0": 0.0, "y0": 0.0, "x1": 12.4, "y1": 9.6 },
      "ports": [
        { "name": "Q1_0_G", "x_um": 0.67, "y_um": 0.36, "layer": { "layer": 67, "datatype": 20, "name": null }, "width_um": 0.17, "direction_deg": 90 }
      ]
    }
  ],
  "routing_enabled": true,
  "nets": [
    {
      "net": "vbe1",
      "pins": [
        { "block": "diffpair", "port": "Q1_0_G" },
        { "block": "rref_string", "port": "R0_A" }
      ],
      "routed": true,
      "route_length_um": 3.2,
      "legs": [ { "pins": [ /* ... */ ], "routed": true, "route_length_um": 3.2, "reason": null } ]
    }
  ],
  "pins": [],
  "unrouted_nets": [],
  "unrouted_reasons": [],
  "unmapped_netlist_nets": [],
  "drc_hints": { "min_spacing_um": null, "matched_groups": [], "notes": [] },
  "warnings": []
}
```

| Field | Type | Description |
| --- | --- | --- |
| `schema_version` | integer | Bumped only on a non-additive change to this response shape. |
| `cell_name` / `gds_path` / `pdk` / `bbox_um` / `pins[]` / `drc_hints` | — | Echoed unchanged from `gen-compose.compose()`'s own response — see [`gen-compose.md`](gen-compose.md). |
| `device_groups[]` | array\<object\> | Replaces `gen-compose`'s `blocks[]` — per group: `id`, `generator`, `devices` (fully qualified, from Phase B), `resolved_params` (see "Parameter resolution"), `offset_um`, `bbox_um` (the latter two straight from `compose()`'s own `blocks[]`), and `ports[]` (additive, issue #11244). |
| `device_groups[].ports[]` | array\<object\> | The group's own `klt gen` `ports[]` in **composed-cell coordinates** (issue #11244): each entry is the generator's report for that port with its `x_um`/`y_um` oriented by the group's `orientation` about the group's own origin and then translated by `offset_um` — the transform `compose()` itself applies — and `direction_deg` remapped by the same orientation; `name`, `layer`, `width_um` and every other reported field are copied unchanged. So every `nets[].pins[]` `{block, port}` and every `pins[]` label resolves to a position from this response alone, with no `klt gen` re-run and no offset arithmetic. Present whether or not the request routed. |
| `routing_enabled` | boolean | `false` when the request set `routing.enabled: false` (see "Placement only" above, issue #11244): `unrouted_nets[]` then lists every derived net by request and does not by itself make the exit code `3`. `true` otherwise. Always present. |
| `nets[]` | array\<object\> | Straight from `gen-compose.compose()` — `net`, `pins[]`, `routed`, `route_length_um`, `status` (`"routed"`/`"partial"`/`"unrouted"`, issue #1169), `legs[]` (a 2-pin net is the degenerate one-leg case of the same shape a bundle net uses). |
| `unrouted_nets[]` | array\<string\> | Straight from `gen-compose.compose()` — every placed group, but this net's pins could not all be connected (includes both `status: "partial"` and `status: "unrouted"` nets, #1169 — see [`gen-compose.md`](gen-compose.md) for the distinction). |
| `unrouted_reasons[]` | array\<object\> | Additive (#4966): one `{"net", "reason"}` per `unrouted_nets[]` entry, parsed from `compose()`'s `drc_hints.notes` `net '<n>' could not be routed: <reason>` lines, so a caller sees *why* a net failed. Always present, empty when nothing is unrouted. |
| `unmapped_netlist_nets[]` | array\<string\> | **The one field with no `gen-compose` analogue.** Every digest net that resolved to *zero* `device_groups[]` ports — including a deliberately unrouted supply net (`VDD`/`VSS`-style) or a BJT collector terminal, which stays deliberately unmapped — a MOS bulk net is bound group-level since #5546, so it only lands here when its group reported no tie port; see "Connectivity derivation". Always present, empty when every netlist net touching a declared group's devices resolved to at least one port. No `netlist.ignore_nets[]`-style opt-out exists — a caller judges an entry here benign or not; nothing is silently dropped. |
| `well_taps` | object | Present only when a routed endpoint sat on the PDK's well layer (#8879; additive). Straight from `gen-compose.compose()`: `applied` (`{net: [{block, port}]}` -- the well ties the fallback drew; copy each net's list into `connectivity[].well_taps` to replay through `klt gen-compose`), `suggested`, `failed[]` and `stack`. See [Well-tap repair for a bare well pin](gen-compose.md#well-tap-repair-for-a-bare-well-pin-connectivitywell_taps-8879). |
| `compaction` | object | Present only under `options.compact: true` (#11307; additive): `status` (`"compacted"`, or `"no_candidate"` with `reason` `already_tight`, `rigid` or `infeasible` from the solver, or `rejected` when every candidate failed verification or was not smaller), `detail` (the solver's own reason when it found no placement), `area_before_um2` / `area_after_um2` (the routed top-cell bounding box areas before and after; `area_reduction_fraction` is `0.0` when the verified baseline was published), `critical_path_x` / `critical_path_y` ([`klt economy --critical-paths`](economy.md)'s chains of the published layout, issue #11305), `candidates_considered`, `candidates_rejected`, `rejections[]` (one reason per rejected candidate, naming its back-off fraction) and `search_steps`. See "Verified compaction" above. |
| `warnings[]` | array\<string\> | A netlist port with no mapped device port (no pin label written, #4966), netlist-derived-vs-override parameter divergences, a `cap_array` plate the netlist could not size (zero/inconsistent `A`/`P`) or was not derived for (a `connect: "parallel"`/`stack: 2` bank, #8615), abutment-overrides-rows notices, connectivity-derivation degradations (an index past a suffix's candidate list), a resolved-generator-output-vs-declared-`device_class` mismatch (issue #1731 — see "Scope decisions" below), plus `gen-compose.compose()`'s own warnings (e.g. an `"explicit"`-placement clearance advisory). |

## Pin labels and supported scope (mixed-device sky130 blocks)

**Port labels (#4966, #8617).** Each declared subcircuit port
is promoted through `compose()`'s `pins[]` to a top-level label on its
first resolved device port, so the output GDS carries one label per port for
`klt lvs`. A port the router already wires (`connectivity[]`) is promoted
without a duplicate label: the router's own label is the port's. A port that
resolves to no device port (for example a BJT-collector-only net, which is
deliberately unmapped, or a MOS bulk net whose group reported no tie port) gets
a `warnings[]` entry and no label. A bound MOS body tie (#5546) *is* a resolved
port, so a bulk net now carries a label on a family that draws taps.

The top cell's text is the block's interface and nothing else:

- **Spelling.** A label reads exactly as the selected subcircuit's own `.subckt`
  header spells the port (`flag_in`, `vdd33`, not `FLAG_IN`, `VDD33`), so the GDS
  can be used as a block without editing its labels. KLayout's SPICE reader
  upper-cases every net name, so the spelling is read from the header text
  itself, including a port continued onto a `+` line and ahead of any
  `name=value` parameters. KLayout decodes SPICE quotes and escapes, so
  `"d1"` labels the GDS `d1`, and `\$1` labels it `$1`. Header lookup follows
  `.include`, `.inc`, and the selected section of a `.lib` file. If the source
  header is unavailable or its ports cannot be matched to the reader's pins,
  labels use the upper-case digest names.
- **Internal nets get none.** A routed net that is not a port (`RC`, `RCB` in the
  glitch-filter fixture) is still routed, and still appears in `nets[]`, but is
  not labelled: it extracts as an anonymous net and `klt lvs` matches it by
  topology (`net_correspondence[].pin` is `false`), so `counts.pins.layout`
  equals the subcircuit's port count with an empty `pin_set_difference`.
  A `.global` net remains available for routing and gets a port label only
  when the selected header also lists it. A `.subckt` header with zero ports
  produces zero interface labels. A flat netlist with no interface declaration
  keeps its route labels.
- **Identifiers stay canonical.** Every JSON field, `connectivity` derivation and
  `routing.nets` override key uses the digest's upper-case net name (`VBIAS`,
  `VDD33`); only the text written into the stream follows the header. A
  prebuilt digest without port spellings still executes, labelling its ports by
  the names it has. If two distinct nets share a canonical key (for example
  `Out.A` and `Out_A` both become `OUT_A`), validation reports the ambiguous
  key before generating a layout.

`pins[].labelled` is read back from the labels actually written, not from what
was requested. For a promoted port it is `true` when a label exists in the stream
for it: a single-terminal port labelled at its own geometry, a routed port
carrying its net's one router label, or a *partially* routed port whose first
drawn leg was labelled. It is `false` when no text was written: a port whose net
drew no leg at all (its `unrouted_nets[]` entry says why), or one whose layer has
no PDK label convention; the reason is in `drc_hints.notes[]`. Such a port is
a hole in the block's interface, which `klt lvs` reports under
`pin_set_difference.reference_only_pins`. Under `routing.enabled: false` a port
on a multi-pin net is an exception to the first of those `false` cases: no
route is drawn to carry its label, so it is labelled at its own geometry like
a single-terminal port and reports `labelled: true` (issue #11244).

**`gate_contact` derivation (#5093).** For `mos_array`, `diff_pair` and
`esd_device` groups, `execute` sets `params.gate_contact: true` when any
declared device's gate terminal is on a net with two or more terminal
connections or on a subckt port, because the router cannot reach a bare-poly
gate. An explicit `device_groups[].params.gate_contact` (true or false) always
wins. The derived choice shows in the group's `resolved_params` and as one
`warnings[]` entry; plans with no such gate net resolve as before.

**`strap_splits` derivation (#5557).** For a `diff_pair` on SKY130,
`execute` derives `params.strap_splits: true` when the group has more than
one split, gate contacts are enabled, and the unit width is at least
0.42 µm (`STRAP_CHANNEL_MIN_W_UM`). An explicit `params.w_um` is already
the unit width. For a netlist-derived width, `execute` divides the matched
device's width by the resolved number of splits. The group reports the
derived strap in `resolved_params` and `warnings[]`, and connectivity
binds its six device-level ports.

If gate contacts are absent or the PDK family does not support straps,
the plan keeps the sub-instance ports. A warning gives the reason and the
number of sub-instances left floating per device (`splits - 1`).
A width below the floor also declines automatic strapping and remains
subject to the generator's minimum device width. An explicit
`device_groups[].params.strap_splits` override always wins. Disabling
eligible straps produces the usual divergence warning. Enabling straps
explicitly applies the generator's gate, family and width checks.

**Scope.** Routing runs between the generated groups' ports exactly as in
`gen-compose`; there is no "row of unlike devices" topology, and each
single-device `mos_array`/`res_array`/`cap_array` group is one unit.

If the ordinary route leaves a net open, the executor tries per-net layer
assignments in the same order as `gen-compose` suggestion mode. The budget
is 32 compositions including the original route. Explicit per-net planes
stay fixed. Each complete candidate must match the plan's reference netlist
under LVS and pass the curated DRC deck with zero violations. If none passes,
the output and routing diagnostics describe the original partial layout.

A net left open at a bare well pin is also offered the family's well tie
(#8879, [`connectivity[].well_taps` in
`gen-compose`](gen-compose.md#well-tap-repair-for-a-bare-well-pin-connectivitywell_taps-8879)).
The repaired request is the first candidate, explicit per-net planes still
stay fixed, and the same LVS-plus-DRC acceptance applies: `klt lvs` must
match with every body verified. The response's `well_taps` block records an
accepted tie.

**Automatic plane climb (#6920).** A leg the fixed one-jog backbone cannot
route on the plan's routing plane — the behind-the-pin (#1895) class a
same-facing port pair in a row always produces, a crossing of a placed
block's drawn metal, a collision with an already-routed net, or a sub-rule
gap against an earlier leg of the same net (#9156) — is retried on each
higher metal of the PDK's own stack before the net is reported unroutable. The higher planes are empty for row-of-generators blocks (each
generator draws its pads on local interconnect), every routability check and
the route-vs-route gate re-run in full against the candidate plane, and a
leg draws at that plane's own deck-minimum width when the plan's
`routing.width_um` is narrower. An automatic via ladder needs clear landing
pads on every intervening layer at both ends. On the source layer the pad
may touch the conductor under the declared port. A GF180A climb stops below
the 30K top metal because its ordinary via ladder cannot ensure the required
thick-metal array and enclosure. On GF180B the top-metal landing must cover
at least 0.75 µm per side. On B, C and D the top backbone is at least 0.44 µm
wide. Nets that name their own plane
(`routing.nets[<net>].layer_role`, #1655) and caller-supplied `waypoints_um`
paths are never climbed — "explicit wins". Since #6912 the climb also lifts
the self-net pad-crossing classes (#433/#453/#1527 — each layer-guarded at
the point of the check, so the climbed retry re-evaluates against the
candidate plane's own geometry) and the guard/collector-ring classes
(#199 case 2 / #434 — plane-conditional since #1960: a backbone at least
one via above the ring's own conductor, with every via-drop landing pad
clear of the ring's trace, shares no conductor with the loop), which is
what lets an own-ringed `mos_array` group's inner ports route without
cutting a `ring_gap_*` opening. Still-unavailable levers: a
per-group port-side hint (placing a group's supply pins on the side that
faces the channel rather than the generator's fixed side) and a general
mixed-device row topology — e.g. parallel unit groups whose S and D pads sit
collinearly in one row still contend on the shared row line, which the climb
does not untangle.

*Largest mixed-device sky130 block verified to route, LVS-match and run
DRC-clean end to end* (recorded 2026-11-23 by #6912's fixture,
`tests/test_layout_plan_mixed_sky130_block.py`, at klt commit `2cc0e29`
plus that issue's PR): the chip `glitch_filter` block — one xhigh
`res_array` (`sky130_fd_pr__res_xhigh_po_1p41`, flavor derived from the
declared class per #6919) + one MIM `cap_array` + two `pfet` and two `nfet`
`hvi` `mos_array` units (flavors derived from the declared `PFET`/`NFET`
classes, #6912) + the `pfet` groups' own tie rings + a `guard_ring
net=VDD33` well tie and a `guard_ring net=GND, add_well: false` substrate
tie — routes every net under default routing (no `waypoints_um`, no `legs`,
no `cross_block_layer_role`; the tie-ring rows included, #6920's climb plus
#6912's ring-class extension), `klt lvs` against the block's own netlist
reports `match` as a four-terminal compare (the resistor extracts as the
declared `res_xhigh_po` with its well tie on `GND`, the pfet bodies on
`VDD33`, the nfet bodies on `GND`, body check `verified` — nothing ignored
or waived), and `klt drc --deck sky130` is `clean` as drawn with no rule
waived (the xhigh end-head rule #5704's 2.16 µm heads landed). The previous
record — the three-NFET shared-gate rail in
`tests/test_layout_plan_gate_contact.py` (`_GATE_RAIL_NETLIST`, three
one-unit `mos_array` groups in one row, shared gate net `VBIAS`, recorded
2026-11-06 at base commit `3d2c74e`) — still routes with the derived
`gate_contact`; with `gate_contact: false` forced, `VBIAS` stays unrouted
("bare-poly gate").
MOS bulk is
no longer part of that gap (#5546) on a family that draws taps — but sky130
arrays draw none, so a sky130 block's LVS bulk compare needs the tie drawn
where the bodies live: the pfet groups' own `add_guard_ring` rings tie
their (flavor-derived) wells to the routed bulk net (#5546 binds the ring's
`TAP_*` port automatically), and a `guard_ring` group with `net` supplies
the substrate side only with `params.add_well: false` (#6912) — its default
`add_well: true` well enclosure makes every tap a *well* tie, so a `net:
"GND"` ring left at the default leaves the NFET bodies and a precision
resistor's `W` terminal on the deck's synthesized `vsubs` global instead of
`GND`.
Treat an all-nets-unrouted result as a **placement-only floorplan**, read
`unrouted_reasons[]` for the cause, and file a router issue for a capability
gap.

**Class-qualified device references.** A device name is only unique within its
class, so `device_groups[].devices[]` entries are class-qualified. The MIM
capacitor class is `SKY130_FD_PR__MODEL__CAP_MIM` (easy to miss when writing
`device_class`).

## Migrating a consumer from 0.9.2 to 0.10.0

Four things about a plan-stage run changed between those releases. None
changes `klt.layout_plan.request/1` or this response's `schema_version`, and
each has broken a consumer pinned to 0.9.2 (issue #9156):

- **Stream unit.** A gf180mcu stream is written at the family's required
  `0.001` µm dbu, where 0.9.2 wrote the tech LEF's `0.0005` (the native
  runset rejects any other value with a whole-cell `DBU` marker, #5721). So
  `klt diff` of an old and a new stream reports `dbu_equal: false` and
  `equivalent: false` for every block, unchanged geometry included. Drawn
  geometry in micrometres is unchanged. Read the unit from the stream, or
  from `klt drc`/`klt diff`'s `dbu_um`, instead of assuming the LEF's, and
  do not compare a pre-0.10.0 stream byte for byte against a new one.
- **Routed and partial nets.** A plan routes more of each net than at
  0.9.2, so a consumer that completes the open nets can collide with metal
  it did not expect. Two changes add legs: a leg rejected on the plan's
  plane is retried on each higher metal before it is given up (#6920), and
  a MOS group's bulk net gained a pin on the group's own body tie (#5546, a
  `TAP_PAD<k>` pad on gf180mcu). Read the response, not the exit code
  alone:
  - `nets[].status` is `"routed"`, `"partial"` or `"unrouted"`, and a
    `partial` net **has metal in the stream**. The exit code is 3 for every
    net in `unrouted_nets[]`, partial or not.
  - Keep the legs with `routed: true` and build connectivity from them: the
    pins they join are connected, every other pin of that net is still
    open. `unrouted_reasons[]` names the open pins and the nearest
    rejection; the per-leg detail is `nets[].legs[].reason`.
  - `unmapped_netlist_nets[]` names nets no port of a declared group
    reaches. They have no metal to keep.
- **Pin geometry.** The response names pins, it does not place them: `pins[]`
  carries `net`, `block`, `port` and `labelled` for each declared subcircuit
  port, and there is no `ports[]`. An absolute position is the group's own
  `klt gen` port (`x_um`, `y_um`, `layer`, `direction_deg`, from running the
  group's generator with its `resolved_params`) plus the group's
  `offset_um`. Internal nets have no pin at all; their endpoints are the
  `block`/`port` pairs in `nets[].pins[]`.
- **The compose call moved (#8617).** 0.9.2's `layout_plan_execute` imported
  `compose` and called `compose(compose_request, request_dir=request_dir)`.
  It now calls `layout_plan_ports.compose_with_ports()`, which resolves
  `compose` in its own module and passes `request_dir` positionally, so
  reading or patching `layout_plan_execute.compose` raises
  `AttributeError` before a report is written. The compose request is not a
  public output and has no compatibility shim; a consumer that intercepted
  it for pin coordinates reads them as above.

0.10.0 also drew one `metal1.space.1` marker at this stage on plans whose
adjacent groups share a bulk net. The leg between two groups' `TAP_PAD0`
pads jogs one route width below the row and ends a pad-wide stub at the
jog's centreline; a later leg of the same net, the feed from a pin farther
along the row, takes the detour lane one width lower and leaves a
0.095 x 0.115 µm gap under that stub, against the rule's 0.23 µm, with every
leg `routed: true`. That later leg is now declined instead, after the plane
climb is tried (`legs[].reason` beginning `leaves a <gap>um gap against an
earlier leg of this same net`, see [`klt gen-compose`](gen-compose.md)), so
run `klt drc --deck gf180mcu` on the plan-stage stream and expect such a
net in `unrouted_nets[]` rather than a marker.

## Workflow: a mixed sky130A block with two PMOS body nets

A designer starting from a four-terminal schematic (one that names a body
net on every `XM` card) needs to know which placement and routing steps the
CLI performs, when to take over in KLayout, and how to prove that the two
PMOS body supplies stayed electrically distinct. The reference block is the
six-device `glitch_filter` fixture in
[`tests/test_layout_plan_mixed_sky130_block.py`](../../tests/test_layout_plan_mixed_sky130_block.py)
— one xhigh poly resistor, one MIM capacitor, four 5 V `hvi` MOSFETs and two
tie rings — which routes every net, LVS-matches as a four-terminal compare
and runs DRC-clean (the record paragraph above). The steps below follow it
and extend it to a second PMOS body net, which the fixture does not have.

### 1. One group per independently sized device, then order the rows

`klt layout-plan execute` shares no diffusion between neighbours, so each
independently sized MOSFET, poly resistor or MIM cap is its own group and
its own cell. The fixture's request, with every value the caller must
supply and nothing it need not:

```json
{
  "netlist": {"path": "glitch_filter.spice", "top": "glitch_filter",
              "form": "subckt-call", "deck": "sky130"},
  "pdk": {"variant": "sky130A", "root": "/path/to/pdk_install"},
  "device_groups": [
    {"id": "r1", "devices": [{"name": "1", "device_class": "RES_XHIGH_PO"}],
     "generator": "res_array", "params": {"num": 1, "dummy": 0}},
    {"id": "c1", "devices": [{"name": "1", "device_class": "SKY130_FD_PR__MODEL__CAP_MIM"}],
     "generator": "cap_array", "params": {"num": 1}},
    {"id": "p1", "devices": [{"name": "1", "device_class": "PFET"}],
     "generator": "mos_array", "topology": "array",
     "params": {"rows": 1, "cols": 1, "dummy": 0, "voltage_flavor": "hvi",
                "add_guard_ring": true}},
    {"id": "n2", "devices": [{"name": "2", "device_class": "NFET"}],
     "generator": "mos_array", "topology": "array",
     "params": {"rows": 1, "cols": 1, "dummy": 0, "voltage_flavor": "hvi"}},
    {"id": "p3", "devices": [{"name": "3", "device_class": "PFET"}],
     "generator": "mos_array", "topology": "array",
     "params": {"rows": 1, "cols": 1, "dummy": 0, "voltage_flavor": "hvi",
                "add_guard_ring": true}},
    {"id": "n4", "devices": [{"name": "4", "device_class": "NFET"}],
     "generator": "mos_array", "topology": "array",
     "params": {"rows": 1, "cols": 1, "dummy": 0, "voltage_flavor": "hvi"}},
    {"id": "vdd_ring", "devices": [], "generator": "guard_ring", "net": "VDD33"},
    {"id": "gnd_ring", "devices": [], "generator": "guard_ring", "net": "GND",
     "params": {"add_well": false}}
  ],
  "rows": [
    {"order": ["r1", "c1", "p1", "n2", "p3", "n4"], "spacing_um": 3.0, "align": "bottom"},
    {"order": ["vdd_ring", "gnd_ring"], "spacing_um": 3.0, "align": "bottom"}
  ],
  "options": {"cell_name": "glitch_filter_0", "output": "glitch_filter_0.gds"}
}
```

**What the caller supplies.** The grouping (every unit in a group must share
one sizing, so a differently sized device is a new group), the generator per
group, `rows[].order` / `spacing_um` / `align` (plus optional `abutment[]`
and `margin_um`), the tie-ring groups and their `net`s, and any `params`
override. Every single-device group is one unit: `rows: 1, cols: 1, dummy:
0`.

**What `execute` derives from the netlist.** Reported per group in
`device_groups[].resolved_params`. Only `flavor` and `gate_contact` also
emit one `warnings[]` line per derivation — nine for this request, five
`derived params.flavor` and four `derived params.gate_contact`. The sizing
rows — `l_um`, `w_um` (`res_array`: `length_um`, `width_um`) and a
`cap_array`'s `plate_w_um`/`plate_h_um` — land in `resolved_params`
silently and reach `warnings[]` only when an explicit override diverges
(next paragraph); `topology` never warns, being the plan's own
`device_groups[].topology` echoed back rather than a netlist derivation
(verified by running the request above with these `params`
omitted — exit `0`, same placements):

| Derived | From | `p1` resolves to |
| --- | --- | --- |
| `l_um`, `w_um` (`res_array`: `length_um`, `width_um`) | the device's own `L`/`W` | `l_um: 0.5`, `w_um: 2.0` |
| `flavor` | the declared class: `PFET`→`pfet`, `NFET`→`nfet`, `RES_XHIGH_PO`→`xhigh` | `flavor: "pfet"` |
| `gate_contact` | a gate on a net with two or more terminals, or on a subckt port | `gate_contact: true` |
| `params.topology` | `device_groups[].topology` | `topology: "array"` |
| connectivity | each device's `terminals` map in the digest | `RC` → `r1/R0_A`, `c1/C0_TOP`, `p1/U0_G`, `n2/U0_G` |

An explicit `params` value always wins over a derived one and the divergence
is reported in `warnings[]`, never silently. Device references are
class-qualified because a name is only unique within its class — the MIM
class is `SKY130_FD_PR__MODEL__CAP_MIM`.

### 2. Keep the two PMOS body nets separate

A sky130 `mos_array` draws **no** tap of its own, so a ring-less pfet group
leaves its body on the deck's synthesized substrate net. Two levers give
every PMOS body a real, named tie — one per body net, never one shared
between two.

**(a) In the plan: one `add_guard_ring: true` pfet group per body net.**
Each such group draws its own n-well, a tap ring contacting that well up to
`li1`, and four `TAP_N`/`TAP_S`/`TAP_E`/`TAP_W` ports. `execute` binds the
ring's first port (`TAP_N`) to the `B` net of the group's declared devices
automatically (#5546) — no request field — and routes it like any other
pin. Because each group owns its well, two pfet groups on different `B` nets
are two physically separate wells. Verified on the fixture with `XM3`'s body
moved to a new subckt port `vbias_b`: exit `0`, `VDD33` keeps
`p1/TAP_N` while `pins[]` labels `p3/TAP_N` as the `vbias_b` port (a body
net with only that one pin has nothing to route and is labelled, not
routed), extraction reports the two pfet bodies on `VDD33` and `VBIAS_B`,
`klt drc --deck sky130` is `clean`, and `klt lvs` is `match` with
`body_verification.status: "verified"` over 4 devices. Two rules follow:

- A group's declared devices must agree on their body net. A disagreement is
  an application error (exit `1`) naming the group — split the group so each
  body net gets its own; never let one ring tie two body nets.
- Keep the wells apart. `rows[].spacing_um` is a gap between group
  bounding boxes, and a ringed group's box contains its well, so a spacing of
  at least sky130's `nwell.2` (1.27 µm, different-potential wells) between
  two ringed pfet groups keeps their wells legal; the fixture's `3.0` does.
  `klt drc --deck sky130` enforces this as `nwell.space.1` — but only
  between *distinct* well polygons (see step 4).

**(b) Explicit placement: separately named `well_island` cells.** When the
designer needs the well rectangle and its keep-out *reported* rather than
inferred from a bounding box — or needs the generator to refuse a merged
well — assemble [`klt gen well_island`](gen.md#well_island-family-3-sibling-named-net-isolated-welltap-island) cells by hand.
`device_groups[].net` is only accepted on a `guard_ring` group, so a
`well_island` inside a plan is placed but never bound to a netlist net;
generate it standalone instead, with `params.net` naming the body net:

```bash
klt gen well_island --pdk sky130A --params '{"net": "VBODY_A"}' \
    --cell-name island_a -o island_a.gds --format json
# -> drc_hints.well_box_um          = {"x0": -0.15, "y0": -0.15, "x1": 3.99, "y1": 3.99}
#    drc_hints.well_separation_um   = 1.27
#    drc_hints.well_keepout_box_um  = {"x0": -1.42, "y0": -1.42, "x1": 5.26, "y1": 5.26}
klt gen well_island --pdk sky130A --cell-name island_b -o island_b.gds \
    --params '{"net": "VBODY_B",
               "isolate_from": [[-5.56, -0.15, -1.42, 3.99, "VBODY_A"]]}'
```

**Coordinate frames.** `well_box_um`, `well_keepout_box_um`, `bbox_um` and
`ports[]` of a standalone `klt gen` report are in that cell's **own** frame;
a `layout-plan execute` response's `device_groups[].bbox_um` / `offset_um`
are already in the composed frame. To place island B beside A: take B's
x-offset as `A.well_keepout_box_um.x1 - B.well_box_um.x0` (the tightest legal
placement), and hand A's well to B **in B's frame** — subtract that offset
from A's `well_box_um` — as `isolate_from`, tagged with A's net so the
different-potential rule applies. Nudge B closer and the second `klt gen`
exits `1` instead of drawing a merged well. In the assembled GDS, each
island's well sits at `well_box_um` plus its placement offset. Never name a
well with a text on `nwell.pin` (64,5): that labels the polygon directly and
makes the body net read correctly even with the tie broken — the
[well-label tautology](gen.md#the-well-label-tautology-and-why-this-generator-avoids-it).
The full worked example is
[`gen.md` § Worked example: two body domains](gen.md#worked-example-two-body-domains);
the round trip (`tests/test_gen.py`,
`test_well_island_round_trip_two_named_body_nets`) and its broken-tie control
(`test_well_island_body_net_name_needs_the_real_tie_not_just_the_label`)
are the executable form.

**The substrate tie.** The nfet bodies (and a poly resistor's `W`
terminal) need a p-substrate tap too. The fixture supplies it with a
`guard_ring` group whose `net` is `GND` **and** `params.add_well: false`.
Left at the default `add_well: true` the ring also draws an n-well
enclosure, every tap becomes a *well* tie, and the nfet bodies extract onto
the deck's synthesized `vsubs` global instead of `GND`. The `vdd_ring`
group (`net: "VDD33"`, default `add_well`) is the block's n-well tie for
the supply; the pfet groups' own rings are what tie their bodies.

### 3. Read the result: exit `3`, `unrouted_reasons[]`, `unmapped_netlist_nets[]`

Exit `3` means every group was **placed** and the GDS written, but some
connectivity is missing. Use `--format json` to read the following arrays
from the full response on stdout. The default output is a text summary.

- **`unrouted_nets[]` / `unrouted_reasons[]`** — one `{"net", "reason"}`
  per net the router could not fully connect. Look the net up in `nets[]`:
  `status: "partial"` drew some legs (the stranded ones are in `legs[]` with
  `routed: false` and the `reason`), `status: "unrouted"` drew none, and
  `legs[].blocking_net` names the already-routed net whose geometry blocked
  a leg. The usual classes are a leg that "reaches the pin from behind"
  (same-facing ports in a row), a bare-poly gate (`gate_contact` left
  `false`), and an own-ringed group's inner ports. Before scripting
  anything, try the levers the request already has: reorder `rows[].order`,
  `device_groups[].orientation`, and `routing.nets[<net>]` `waypoints_um` /
  `legs` / `layer_role` (see "Scope decisions").
- **`unmapped_netlist_nets[]`** — nets that resolved to *zero* group ports.
  A MOS bulk net lands here only when its group reported no tie port (a
  ring-less sky130 array): fix it with `add_guard_ring: true` on the pfet
  group or a `guard_ring` group with `net`, not by ignoring the entry. A
  supply net nothing reaches is reported the same way; nothing is silently
  dropped.

**What to reuse in a `klayout.db` script.** For a block that needs explicit
channel tracks the CLI cannot express, take the exit-`3` placement as the
floorplan and route by hand:

- **Cells.** `gds_path`'s top cell (`options.cell_name`) instantiates one
  sub-cell per group, named `<id>__<id>_0` (`p1__p1_0`, each holding a
  `p1_0__core`); every routed net is drawn in the top cell. The standalone
  per-group files (`<work_dir>/<id>.gds`, cell `<id>_0`) are kept only when
  the library is called with `work_dir=`.
- **Port coordinates.** `pins[]` names every subckt port as `{net, block,
  port, labelled}` and `nets[].pins[]` every routed pin, but neither carries a
  coordinate. A port's composed-frame position is the group's own `klt gen`
  `ports[].x_um`/`y_um` (cell frame) **plus** `device_groups[].offset_um`
  for that `block` — correct as-is only under `orientation: "none"`.
- **Well bounds.** `well_island`'s `well_box_um` / `well_keepout_box_um`
  (cell frame; add the placement offset). A ringed `mos_array` reports no
  well box — its well lies inside its `bbox_um`.

```python
import klayout.db as kdb

layout = kdb.Layout()
layout.read("glitch_filter_0.gds")
top = layout.top_cell()  # options.cell_name
group = layout.cell("p1__p1_0")  # sub-cell of device_groups[].id "p1"
li1, li1_pin = layout.layer(67, 20), layout.layer(67, 5)  # sky130 li1 / li1.pin


# A label on a port: klt gen's ports[].x_um/y_um for the group + its offset_um.
def at(port_x, port_y, offset):
    return kdb.Trans(
        kdb.Vector(
            round((port_x + offset["x"]) / layout.dbu),
            round((port_y + offset["y"]) / layout.dbu),
        )
    )


top.shapes(li1_pin).insert(kdb.Text("RC", at(0.67, 2.76, {"x": 20.97, "y": 1.40})))

# A well island from its own klt gen output, at a keep-out-derived offset.
island = kdb.Layout()
island.read("island_b.gds")  # klt gen well_island -o island_b.gds
cell = layout.create_cell("island_b")
cell.copy_tree(island.top_cell())
top.insert(
    kdb.CellInstArray(
        cell.cell_index(), kdb.Trans(kdb.Vector(round(14.41 / layout.dbu), 0))
    )
)
layout.write("block_routed.gds")
```

### 4. Check the assembled GDS

End with three checks on the final file, in this order; no one of them is
sufficient alone. The table is what each check reported on the two-island
assembly of step 2(b) (two pfets, bodies on `VBODY_A`/`VBODY_B`), verified
on the current deck:

| Assembly | `klt drc --deck sky130` | `devices[].nets["b"]` | `unbiased_pmos_body_nets` | `klt lvs` |
| --- | --- | --- | --- | --- |
| correct (B on A's keep-out edge) | `clean` | `VBODY_A`, `VBODY_B` | `[]` | `match`, bodies `verified` |
| wells 0.6 µm apart, not merged | **`nwell.space.1`** | `VBODY_A`, `VBODY_B` | `[]` | `match` |
| wells merged into one polygon | `clean` | **`VBODY_A\|VBODY_B`** on both | `[]` | **`net.merged`**, `device.unmatched` |
| `li1` strap shorting the two rings | `clean` | **`VBODY_A\|VBODY_B`** on both | `[]` | **`net.merged`**, `device.unmatched` |

**Compare each PMOS body terminal with its schematic net.** Run `klt
extract block.gds --deck sky130 --format json` and check every `pfet`
device's `devices[].nets["b"]` against the body net on its `XM` card. This
is the check that catches a short: when two biased wells are shorted —
merged, or bridged by a metal strap — both bodies extract onto one net whose
name is the `|`-joined merge of the two labels
([merged net labels](extract.md#merged-net-labels-issue-470)), so a `nets["b"]`
that is not *exactly* the schematic net is a failure. `unbiased_pmos_body_nets`
being empty is necessary but not sufficient — it only reports *floating*
bodies, and in both shorted rows it is empty.

**Run four-terminal LVS against the input netlist.** `klt lvs` with the
schematic-flow `X`-card netlist as the reference (`reference.form:
"subckt-call"`, `deck: "sky130"`, the layout read inline with `layout.deck`)
compares the bulk terminals rather than ignoring them — set no
`options.ignore_mos_bulk`. Require `status: "match"` and
`body_verification.status: "verified"` with `inspected_count` equal to the
MOS count; a shorted pair reports `net.merged` for the two reference body
nets. Keep the reference in `X`-card form: a hand-written plain `M` card
with bare `L=`/`W=` literals is not rewritten and its geometry parses as
metres, so every device comes back `device.unmatched`.

**Run DRC with the matching deck.** `klt drc block.gds --deck sky130` must
be `clean` with no rule waived. Read `coverage.layers_checked` to confirm
`64/20` (nwell) and `65/44` (tap) were actually covered — the fixture pins
exactly that. DRC is the only one of the three that sees a too-close pair of
*distinct* wells, and the only one that cannot see a merged well or a
strap short: those are legal geometry, and a short is an electrical fact
that only extraction and LVS report.

## Exit codes

The exit codes of the shipped `klt layout-plan execute` command, matching
its table under "Command line" above:

| Exit code | Meaning |
| --- | --- |
| `0` | Every device group generated, every row/abutment placed, every resolvable net routed (or routing not requested: `routing.enabled: false`, where every net is unrouted by request), and `unmapped_netlist_nets[]` is empty. |
| `1` | Application error, reported through the shared error envelope: an unreadable request file or invalid JSON; a plan validation failure (`LayoutPlanError`/`LayoutPlanUsageError` from Phase B's own validation); or a `LayoutPlanExecuteError` — an unresolvable PDK, a generation failure (an invalid resolved `params` value), an empty `device_groups[]` (nothing to build), a `device_groups[]` entry with no `rows[]`/`abutment[]` path to a placed position, a `diff_pair` group whose declared devices are not electrically distinct legs (#5765), an unknown `request.routing` key, a non-boolean `routing.enabled` or a `routing.enabled: false` combined with another `routing` key, or a `gen-compose.compose()` failure. |
| `2` | Usage error from argparse, before the request file is read: the `request` argument omitted, or an unsupported `--format` value. |
| `3` | Partial success. Every group was placed, but `unrouted_nets[]` or `unmapped_netlist_nets[]` is non-empty — except that under `routing.enabled: false` (issue #11244) `unrouted_nets[]` lists every derived net by request and does not count; only `unmapped_netlist_nets[]` can then give `3`. Stdout contains a summary by default or the full response with `--format json`. |

Argparse exits with `2` before the handler runs on a usage error.
The handler (`run_execute` in `src/klayout_tools/cli/layout_plan_cmd.py`)
reads and parses the request file. It returns `1` if either step fails.
It then passes the decoded request to `execute_layout_plan_document()`.
Python callers can catch `LayoutPlanError` for validation failures
(including its subclass `LayoutPlanUsageError`) and `LayoutPlanExecuteError`
for execution failures, as shown in "Using it" above. The handler maps
both to `1`. When the library returns a response, the handler prints it in
the selected format and returns `exit_code_for(response)`, which is `3`
when `partial_success(response)` is true and `0` otherwise;
`partial_success` reads `routing_enabled` to tell an unrouted-on-request net
from one the router failed on.

**Gate on the payload (e.g. `unrouted_nets[]`/`unmapped_netlist_nets[]`),
not the exit code.** These codes are additive — a future release may add a
new one above `3` — and the exit code is only a shortcut derived from the
payload's own fields, which are authoritative. See
[`docs/json-contract.md`](../json-contract.md#exit-codes)'s "Exit codes"
section.

## Scope decisions (this increment)

The acceptance criteria this phase shipped against left several choices to
the implementer; recorded here (and in the module's own docstring) rather
than only in a PR description:

- **`device_groups[].encloses` is not consumed for automatic enclosure
  sizing/placement.** A `guard_ring`-shaped group still needs a `rows[]`
  entry or a resolvable `abutment[]` chain to be placed at all in this
  phase; its `inner_width_um`/`inner_height_um` come from `params`
  overrides or the generator's own defaults, never auto-derived from the
  groups it `encloses`.
- **Netlist-derived sizing** is scoped to the generator families listed
  under "Parameter resolution" above — see that section for the reasoning
  per family.
- **Connectivity/port derivation** assumes declaration-order-matches-
  generator-numbering — see "Connectivity derivation" above.
- **Abutment always overrides a row-derived position** on the same pair,
  with a `warnings[]` entry recording every override.
- **`unmapped_netlist_nets[]` reports a deliberately-unrouted supply net
  unconditionally** — no request-schema extension (e.g.
  `netlist.ignore_nets[]`) was added.
- **Shell surface is a thin wrapper** — `klt layout-plan execute` (see "Command line"); no `validate` verb, Phase B stays library-only.
- **`request.routing`** — Phase B's merged schema has no `routing` field;
  this module accepts an optional, additive one (`layer_role`/`width_um`,
  defaulting to `{"layer_role": "metal", "width_um": 0.17}` when omitted,
  plus the optional `cross_block_layer_role` `gen-compose.compose()` also
  reads, forwarded through unchanged — issue #1502). `cross_block_width_um`
  (issue #1620) is a further optional field, scoped to legs that actually
  fall back to `cross_block_layer_role` — `width_um` is no longer forced up
  to satisfy that second layer's own deck minimum just because a
  `cross_block_layer_role` is named; see
  [`gen-compose.md`](gen-compose.md)'s "Cross-block bus routing" section for
  the full mechanics. This module only validates its shape (a positive
  number); `gen-compose.compose()` re-validates it against the cross-block
  layer's own deck minimum and defaults it to that layer's own minimum when
  omitted. `nets` (issue #5094) is a further optional field: an object
  `{net_name: {layer_role?, width_um?, waypoints_um?, legs?}}` copied onto the matching derived
  `connectivity[]` entry (`gen-compose`'s per-net override, issue #1655), the
  one lever on a "pin reached from behind" / "crosses already-routed net"
  rejection other than reordering rows. `waypoints_um` (issue #5108) takes the
  same shape as `gen-compose`'s `connectivity[].waypoints_um` (`[x_um, y_um]`
  pairs, or `[x_um, y_um, "layer_role"]` to change routing plane at that
  point), is validated by the same parser and is forwarded unchanged; it is
  only valid for a 2-pin net. `legs` (issue #5110) is the lever for a net
  with three or more pins: an array of
  `{from_pin: {block, port}, to_pin: {block, port}, waypoints_um?,
  layer_role?, width_um?}` forwarded unchanged onto the derived
  `connectivity[].legs` (`gen-compose`'s per-leg steering, issue #1529) and
  validated by the same parser against that net's own derived pins. A pin is
  `{"block": <device_groups[].id>, "port": <generated port name>}`; the port
  name is the generator's (`<unit>_S/_D/_G` for `mos_array`, `_A/_B` for
  `res_array`, `_BOT/_TOP` for `cap_array`; e.g. `U0_G`). Unknown pins, the
  same pin twice, or unknown keys are an error naming
  `request.routing.nets['<net>'].legs`. `legs` is also valid on a 2-pin
  net, and `legs` together with `waypoints_um` on one net is an error. A leg
  without `waypoints_um` only forces that pin pair into the net's spanning
  tree; supply waypoints that approach each pin from its facing side to get
  past a "reaches the pin from behind" rejection. A MOS group's own body tie is
  bound automatically since #5546 (see "Connectivity derivation"); a
  `guard_ring` group's `net` (issue #5095) remains the way to tie a bulk net
  on a family whose arrays draw no taps — add a tap-ring group, set its
  `net` to the digest net the bulk ties to, and that ring's port joins the
  net in a mixed-device block (the substrate side needs
  `params.add_well: false`, per the bulk-tie notes above). Still not
  available: a
  per-group port-side hint and a mixed-device row topology (one group per
  device is the workaround). Each entry must set at least one
  key; a net name matching no derived entry (unmapped, fewer than 2 pins,
  or nonexistent) adds a `warnings[]` entry and is otherwise ignored; unlisted
  nets are unchanged. An unrecognised `request.routing` key is a usage error,
  mirroring `request.pdk`/`request.netlist`'s own unknown-key rejection.
  `enabled` (issue #11244) is the one key the executor consumes itself
  rather than forwarding to `compose()`: `false` is the placement-only
  request described under "Placement only" above.
- **Resolved-generator-vs-declared-`device_class` consistency (issue
  #1731).** Phase B only checks a `device_groups[].devices[].device_class`
  against what the netlist digest itself declares for that device name — it
  has no way to also confirm that the `flavor`/`metal_level` this phase
  resolves for the group's generator call actually draws a device of that
  same class. A `res_array` group with neither `params.flavor` nor
  `params.metal_level` uses the first resistor class mapped by its PDK.
  For example, sky130 `RES_XHIGH_PO` and `RES_HIGH_PO` select `xhigh`
  and `high`. The report records the derived flavor in `resolved_params`
  and `warnings[]`. A generic resistor keeps the default. Mixed mapped
  classes produce a disagreement warning. An explicit flavor or metal
  level wins and the post-generation mismatch check still applies.
  A metal-layer resistor `device_class` (e.g. `gf180mcu`'s
  `rm1`..`rm4`, or sky130's `res_generic_m1`..`m5`) routed through
  `res_array` with no explicit `metal_level` override used to silently draw
  the poly-body default instead, with no diagnostic. This phase now checks
  every group right after its `generate()` call succeeds (via a small,
  explicit per-generator lookup — today only `res_array`, whose `flavor`/
  `metal_level` are the only `klt gen` request params with a static
  per-PDK prediction selecting between distinct recognised device classes)
  and appends a `warnings[]` entry for
  every mismatching device — never a hard rejection, since this is a
  netlist-vs-resolved-params disagreement, not the structurally-invalid-value
  case `klt gen` itself already hard-rejects. Two cases are deliberately
  skipped rather than warned on, both "cannot determine" rather than
  "confirmed mismatch": a generator/family/selector combination with no
  static prediction available, and a declared `device_class` that is one of
  KLayout's own generic primitive-element names (`RES`/`RES3`/`CAP`/…, what
  a `form: "plain-element"` netlist's bare `R1 A B 1k` digests to) — a
  primitive element names a device *kind*, never a PDK device class, so it
  can neither confirm nor contradict what the generator drew.
- **MOS `flavor` derivation (#6912).** A `mos_array`/`diff_pair`
  group whose `params` do not name a `flavor` derives it from
  its declared `device_class` — `PFET` draws `pfet` (the flavor that draws
  its own well), `NFET` draws `nfet` — exactly the `res_array` pattern
  above (#6919): pre-derivation, a `device_class: "PFET"` group silently
  drew the `nfet` default (no well, wrong polarity — a layout that can
  never LVS-match its netlist). The derivation is recorded in
  `resolved_params` and one `warnings[]` entry; an explicit
  `params.flavor` still wins, and devices in one group disagreeing on
  their MOS class warn and use the first, as a mixed-material `res_array`
  group already does. Any other declared class name derives nothing.
  `esd_device` is excluded: it has no `flavor` param (it is always an
  NMOS-style device), so nothing is derived or injected for it, whatever
  its declared class.
- **MOS `voltage_flavor` derivation (#8614).** With `form: "subckt-call"`
  a `mos_array`/`diff_pair` group on **sky130** whose `params` do not name a
  `voltage_flavor` derives the voltage marker from the subcircuit *model* each
  device was called as: `sky130_fd_pr__{nfet,pfet}_g5v0d10v5` draws `hvi`
  (75/20), `…_01v8_lvt` draws `lvt`, `sky130_fd_pr__nfet_05v0_nvt` draws
  `nvt`; an ordinary `…_01v8` model keeps the unmarked default. A wrapper
  mapped to a MOS class such as `nfet__hvi` in `netlist.device_map` supplies
  the same voltage marker as its corresponding model. A custom class with
  no recognised voltage flavour contributes no evidence to the group. Pre-derivation
  a 5 V netlist silently produced a 1.8 V layout — no `hvi` marker, a clean
  exit 0 and a default `klt lvs` `match`, failing only once the caller asked
  for `options.compare_mos_flavour`. The value lands in `resolved_params` and
  one `warnings[]` entry names the group and the derived value. It is
  independent of polarity (an explicit `params.flavor` does not suppress it)
  and looks each device up by `(name, device_class)`, so the `1` that names a
  PFET, a resistor and a capacitor at once resolves correctly. An explicit
  `params.voltage_flavor` always wins and is never rewritten, but one that
  contradicts the model (`native` is the same marker as `nvt`) warns, and a
  group whose devices want different markers warns and uses the first
  device's. A `plain-element` netlist names no model, so nothing is derived
  for it. Other PDK families and sky130's read-only `hvt` model have no
  derived marker; a group whose devices were called as `…_01v8_hvt` is drawn
  with the unmarked default and one `warnings[]` entry names the `hvt` model
  flavour and says no marker could be drawn for it (#9058).

## See also

- [`docs/design/netlist-driven-layout-spike.md`](../design/netlist-driven-layout-spike.md)
  — the accepted spike this phase implements (section 3 for the
  compilation strategy, section 4 for the phase breakdown).
- [`layout-plan.md`](layout-plan.md) — Phase B's contract + validator,
  reused unchanged as this phase's entry validation step.
- [`gen.md`](gen.md) / [`gen-compose.md`](gen-compose.md) — the two
  already-shipped verbs this phase compiles onto; no new generator or
  placement/routing primitive is added anywhere in this phase.

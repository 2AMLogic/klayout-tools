# Runset–curated net correspondence for `klt pex` (issue #6606)

**Status: decided and landed** (`klt pex --engine klayout-runset --deck
<curated>`, 2026-11-20). This document records the measured decision issue
#6606 asked for: how the runset-engine leg's nets and a curated deck's
parasitic nets are put in correspondence, which alternatives were **measured**
rather than argued, and what `klt signoff` does with a parasitic-free pex leg
(AC 4).

Measurements used KLayout 0.30.12 with the IHP SG13CMOS5L `pnpMPA` LVS
testcase and the inverter fixture `_make_sg13cmos5l_inverter_layout` in
`tests/helpers/extract_inverter_fixtures.py`.
The table identifies runs using the PDK runset and runs using controlled
connectivity changes. Separate pad layouts test split detection and stacked metals.

## The gap

The runset engine (`klt extract --engine klayout-runset`, #5481) and a
curated deck extract the same layout independently and number their
unlabelled nets independently (`$1`, `…`; `docs/cli/extract.md`'s "Anonymous
net numbering" — deliberately *not* a contract even within one engine). A
name-based join is therefore impossible by construction, and `klt pex
--engine klayout-runset` (#6559) could only disclose `parasitics_carried:
false`.

## Measured: what each side can give the join

- **M1 — the runset `.lvsdb` carries per-net geometry.** Read back with
  `kdb.LayoutVsSchematic.read()`, `polygons_of_net(net, layer, True)`
  returns real per-net shapes over the database's *internal* layout
  (`pnpMPA`: net `$1` holds 62 polygons on one internal layer; the inverter
  fixture: each net 3–4 polygons across cont/metal/sd-like layers). The
  IHP runset stores anonymous layers. A runset that registers an original
  stream layer can preserve its GDS layer and datatype in the same database
  format. KLayout's `layer_info(index)` retrieves that provenance after reload.
- **M2 — the curated side already has a point→net oracle.** `klt extract
  --probe` (#2986) resolves a point on a conductor role (`metal0`…,
  `poly`, `well`) to the *final* net name and `cluster_id`, post-purge and
  post-rename, on the live `LayoutToNetlist`. The join reuses this machinery
  wholesale; no new extraction-side API was added for it.
- **M3 — the runset can change the coordinate grid.** The IHP inverter
  uses 0.001 µm/DBU on both sides and its metal islands overlay the source.
  In a 0.002 µm/DBU GDS, setting `dbu(0.001)` in the runset doubled the
  persisted integer coordinates. Both saved databases advertised 0.002.
  A point at x = 1 µm then landed on the neighbouring pad at x = 2 µm.
  The join checks the saved geometry against the source before probing.

## Measured refutations (why the rule is what it is)

- **R1 — probing every point on every role is unsound.** The naive join
  (sample any point of a runset net, probe every curated conductor role)
  matched *every* net to the gate net on the inverter fixture: a
  source/drain polygon's hull vertex lies exactly on the poly bar's edge
  (the sd region is `activ − poly`, cut at the bar), and the channel zone
  (`activ ∧ poly`) is *inside* both the gate and the S/D clusters of either
  engine by construction. Device layers overlap; wells *contain* the
  diffusion they host. **Rule: the join runs on the metal routing stack
  only — and, for a net with nothing there, on its identified poly (below)
  — and only on points strictly interior to the runset polygon.**
- **R2 — boundary points produce false matches even on metal.** The
  substrate cluster's bbox centre (a whole-die polygon) landed exactly on
  the gate metal's top edge and probed the gate net. **Rule: sample points
  are strictly interior** (bbox centre when strictly inside, otherwise an
  inward bisector step from a convex hull vertex); a probe hit then implies
  genuine area overlap, not edge-touching.
- **R3 — layer index and one-sided area overlap can both misidentify a
  metal.** In the inverter fixture, a Metal2 pad on 10/0 placed inside the
  VGND Metal1 pad on 8/0 has 100 % area overlap with both masks. With no
  via, the curated probe at (0.2, 0.5) µm returns VGND on Metal1 and UPPER
  on Metal2. The saved stream layer/datatype identifies both correctly.
  Removing provenance from two coincident metal masks leaves both layer
  assignments ambiguous.

## The landed rule

Use the runset layer's original GDS layer and datatype when available.
The saved DBU must agree with the source DBU, and each identified layer must
reproduce the complete source islands it overlaps. An equal circuit bounding
box or an equal nonempty mask anchors the coordinate frame. A partial mask
can also anchor it if its islands span the source layer's full bounding box
and include an island of minimum source area. Shrinking the islands would
reduce their span. Enlarging them would increase their minimum area. At unit
scale, translating them would move at least one edge of the bounding box.
This lets a derived device shape extend the circuit boundary while the metal
still establishes the frame. A coordinate mismatch withholds every pairing.

For anonymous layers, compare the selected circuit's per-layer union with the
complete overlapping islands of each original mask. This comparison allows
the circuit to omit whole islands. Containment of at least 99 % of the
runset area identifies *candidate* metal roles. A match requires exactly one
candidate, equal island geometry, and no equally good non-metal source.
This distinguishes a via inside a pad from the metal that surrounds it.

One derivation of a metal mask is also accepted (issue #12242): for a winding
metal of one of the curated deck's inductor entries, the mask minus that
entry's marker, which is the IHP runset's own conductor (`topmetal1_con =
topmetal1.not(topmetal1_res).not(ind_drw)`). The same equal-islands test
applies, to identification and to the frame check alike. The inductor's pins
on winding metal inside the marker are its terminals: like a via, they are a
known non-conductor layer and are not probed. Without both, a coil with routed
leads had no identified metal at all, and its nets were reported as
`coordinate_mismatch` or `unidentified_layer`.

An exact copy of a metal on another layer/datatype is such an equally good
source (issue #11907). Nothing in the database says which of the two an
anonymous layer came from, and neither an unnamed source mask nor its absence
as a named database layer is evidence, because derived layers lose that
identity. The nets stay withheld, and the report names every fitting pair
(`coincident_layers`). The one way to set a copy aside is the user's explicit
`correspondence_ignore_layers` declaration in the parasitics file. It is
refused for a pair the deck reads or the database itself connects (shapes or
text labels), and it is echoed in the report.
A via landing pad is the one case the join may settle (issue #12276). The
conductors above and below it can cover it. Its outline is then one metal's
alone, yet containment makes all of them candidates. The outline does not
identify it: a derived layer of a neighbor can have the same islands, and
without a via the metal under or over the pad is another net (R3's stacked
pads). So the layer stays unidentified and every candidate role is probed as
before. If every probe of a net's fragment on that layer, on every candidate
role, hits the one curated cluster that the same runset net's identified
geometry hits, the net it reaches is the same whichever metal it is. The gap
is then dropped and those hits stop withholding that cluster. The gap stays
when a probe misses or reaches another cluster, when the net has no
identified hit of its own, or when no metal or several source layers
reproduce the outline. The probes never assign the layer a role.

The deck also connects its contact layer directly to the first metal.
For a runset contact with known stream provenance, probe the intersection
of the contact and that metal landing. This exposes a missing contact
connection on the runset side, including a fragment with only a contact.

**A net with nothing in the metal stack (issue #11841).** A bare poly gate
line carries neither metal nor a contact landing, so the rule above gave it
no probe, and a `--pins` port on it could never bind. Such a net — and only
such a net — is probed on its **poly** instead: one strictly interior point
on every piece, outside the source's diffusion, of the polygons it holds on
a runset layer identified as the deck's poly. A net with metal keeps its
metal probes alone. This stays sound under R1, whose channel zone
(`activ ∧ poly`) lies inside the gate and the substrate clusters of either
engine by construction: that zone is carried on *device* layers (on the
pinned IHP runset the substrate cluster holds the NMOS channel under the bar
on its p-active layer), those layers are never a source of points, and no
poly point is taken over diffusion either. Poly is identified by its stream
layer/datatype, or as an anonymous layer that fits no metal and whose
complete islands reproduce the source poly mask and no other source mask. A
layer that merely lies inside the mask without reproducing its islands (a
derived gate strip, `GatPoly ∧ Activ`) is left unprobed rather than guessed,
and so is one that a second source layer fits equally. Poly geometry that
disagrees with the source withholds poly alone, never the metal join.
Metal identification is untouched: poly is never weighed as a metal
candidate. Measured on the pinned
`sg13cmos5l.lvs` (`0d91cb6e…`, KLayout 0.30.12), which stores all 117
layers anonymously: the bare gate's layer is identified by its islands,
its cluster matches `X` through poly alone, the substrate cluster is
unprobed, and the source/drain nets match their own labels with no
disagreement. One consequence is deliberate: a runset that leaves a gate's
poly apart from its contact now has that gate reported as a **merge** (the
poly bar and the gate metal each hit the curated gate net) instead of
matching through the metal while the runset devices' gates sit on the other
cluster.

Probe one strictly interior grid point on **every** polygon of each identified
metal layer. Both the hull and hole edges are excluded. A 16-pad runset net
whose last pad belongs to a different curated net gives a split even when
the first 15 belong to the same net. The 17- and 65-pad regressions exercise
the same case beyond the former sampling limits.

Confirmed hits on several curated clusters establish a **split**. Confirmed
hits from several runset nets on one curated cluster establish a **merge**.
A unique pairing with complete probe coverage earns a **match**. A polygon
without a usable interior point, an unresolved probe, or an ambiguous metal
assignment leaves the affected runset net unmatched. Probes of candidate
roles on uncertain layers can rule out exclusive ownership by another net.
When a fragment has no interior grid point its possible curated owners are
unknown. In that case every pairing is withheld. Confirmed probe hits still
contribute to split and merge reports. Runset cluster IDs identify the probe
owners throughout, including nets with multiple labels or punctuation.

The merged leg is staged privately until the merge succeeds. A named runset
net keeps its SPICE spelling after escaping and collision resolution. An
anonymous net can adopt a unique, SPICE-safe curated label. The writer
adds the matched nets' series `R`, one ground `C` per net,
matched coupling capacitors, and the deck's substrate DC tie.

**Where the series `R` goes (issue #11528).** The first form wrote one
lumped `R` from the net's node to a hub holding only capacitors, with every
device terminal left on the node: no extracted resistance sat in a signal
path, so shorting every such `R` left a delay essentially unchanged — and
in AC and transient analysis the capacitors' current does cross it, so above
1 / (2 π R C) it screens a capacitance to AC ground and the net loads its
driver as R rather than C; coupled loading also depends on the other end
(issue #12071). The
writer now carries the curated engine's own per-terminal star onto the
runset devices. The correspondence joins nets; a second, *terminal* join
(`pex_merged_terminals.py`) joins the device terminals on a matched net:

- a curated `(device, terminal)` pairs with a runset one only when both
  carry the same terminal name, the two devices declare the same terminal
  set, and on every terminal whose curated net is **matched** the runset
  device's same terminal sits on the matched runset net — the net
  correspondence is the evidence; a terminal on an unmatched net, or on an
  ambiguous label, verifies nothing and contradicts nothing;
- a pairing is used only when it is unique on both sides, or when it is a
  group of interchangeable parallel units pairing uniquely with a group of the
  same size (below). Everything else
  is reported and keeps its place on the hub, so nothing is guessed by
  name or by order and no node floats;
- each mapped runset terminal moves to `<net>__kltt<i>` (`i` its index in
  the curated `terminals[]`) with `R<net>_plt<i>` back to the net at the
  curated star's own per-terminal value, so the legs written for a net agree
  with the curated star and nothing is counted twice. The net itself is the
  hub, where the ground capacitor, the coupling capacitors and the port
  stay, exactly as in a curated netlist. An unmapped terminal's share of `R`
  is left out (`unwritten_resistance_ohm`): the two engines' devices cannot
  be put in correspondence, so there is no evidence for where that share
  would go;
- a net with no mappable terminal gets one of two forms (issue #12071). The
  default, `shielding`, is the earlier lumped form: one `R` from the net's
  node to a `<net>__kltph` hub holding its ground and coupling capacitors,
  which no signal crosses at DC but which screens the net's capacitance in AC
  and transient analysis (for a coupling capacitance, by an amount that also
  depends on its other end) — optimistic for stability and delay. Under
  `--unmapped-net-resistance unwritten` the `R` is left out instead and the
  capacitors hang on the net's own node, each coupling capacitor once.
  `extraction.net_correspondence.series_resistance[]`
  says per matched net which form was written (`topology`: `star`,
  `shielding`, `unwritten` or `none`), which terminals
  stayed on the hub and why (`unmapped_terminals[]`), and how much `R` was
  left out; `shielding_resistance_nets[]` names every net left in the
  screening form with a capacitor behind the `R`, and the run warns about them;
- the legs come from the sheet resistance of the conductor fragments only.
  Contact and via (cut) resistance is not included, and the merged report's
  `model.resistance` says so in its own words: the curated text it replaced
  describes a ladder this route never writes and points at `cut_landings[]`,
  which this route does not emit.

**Parallel units (issue #11908).** A matched analog pair is usually drawn as
several units a side, and uniqueness alone refused all of them: N units on the
same nets give N × N allowed pairs, so no signal net of a matched cell got a
series R in its path. `pex_merged_groups.py` pairs whole groups instead. The
choices, and what they rest on:

- **Interchangeability is decided inside one extraction** (class, parameters
  other than junction geometry, terminal set, identified net cluster on every
  terminal). The cross-engine check cannot do it: it skips unmatched nets and
  ambiguous labels, so devices on different nets both "agree".
- **Group pairing is global.** Uniqueness is judged over the allowed pairs of
  every matched net at once, so a group cannot take one partner on one net and
  another on the next.
- **Equal counts are required, and only veto.** A count never picks between
  two candidates.
- **Even share, not a permutation.** The curated legs differ by terminal
  position and the runset report carries no positions, so assigning individual
  values would be a guess that could also differ from net to net. An even
  share keeps the group's total, is independent of device order, and is
  marked on each leg (`group.resistance_rule`).

**Explaining a refusal (issue #12072).** An `ambiguous_device` row carries
`ambiguity`: the groups the allowed pairs link to its device, a `cause`
(`multiple_partner_groups`, `group_size_mismatch`, `group_not_whole`) and the
`unverified_nets[]` that kept the join from checking them against each other
(field reference in
[`../cli/pex.md`](../cli/pex.md#why-a-terminal-is-ambiguous_device)). It adds
no pairing rule, and the netlist is unchanged by it. In particular, groups that
differ only in size on the same nets are still refused: pairing them would mean
comparing parameters across the two extractions, which this join does not do.

The selected subcircuit owns these cards. A cluster ID joins each probe match
to the curated R/C row even when disconnected islands share a label.
Coupling rows identify their endpoints by label alone. Ambiguous pairs appear
in `omitted_couplings`. Ground capacitors use the runset substrate match when
one exists. Otherwise they use a separate node with the deck's DC tie, and
`substrate_return.runset` is null. The tie resistance and the actual return
node accompany the item-7 citation so a reader can assess the return path.

### Measured outcomes

| Layout | Result |
|---|---|
| inverter fixture, controlled runset with Metal1 contacts, the gate poly left apart from its contact | 4/8 runset nets matched (VGND, Y, VPWR, Y), 1 disagreement: the gate's poly bar and its metal are two runset clusters, and both hit the curated `A` — the metal on metal0, the bar through the poly fallback — so `A` is reported as a **merge** and gets no cards; 9 cards (the matched nets' stars and the substrate tie), the two channel clusters unmatched. The substrate return has no runset match. Before the poly fallback the gate metal matched `A` alone, the terminal join refused every device (`device_mismatch`) and each net kept the lumped shielding form (the form `--unmapped-net-resistance` governs, issue #12071) |
| inverter fixture, the same stand-in with the gate poly joined through its contact (its default) | 5/8 runset nets matched (VGND, Y, VPWR, Y, A — five distinct curated cluster IDs), 2 channel clusters unmatched, 0 disagreements; the terminal join maps every source, drain and gate, so each net's `R` is a star over its runset terminals (6 legs, 12 cards); the stand-in's body terminals, on the gate net in the runset and on the supply in the curated deck, are listed as `no_curated_terminal` and stay on the hub |
| inverter fixture with its gate left as bare poly and a text `X` on the deck's poly label layer, stand-in and pinned IHP runset | `--pins X` binds the port: the gate's metal-less cluster is probed on poly and matched to `X` (`declared_ports`, `.SUBCKT TOP X`); 0 disagreements, the source/drain nets match their own labels, and the substrate cluster — which on the pinned runset carries the channel under the bar on a device layer — is never probed |
| two such inverters in a chain, the first driving the second | the middle net's two driver drains and two receiver gates sit on four distinct leg nodes with 0.72 Ω each between them and the hub — shorting the parasitic `R` cards would merge terminals that were distinct |
| inverter fixture, IHP PDK runset | 3 of 4 runset nets matched (VGND, Y and A), 0 disagreements, 7 cards |
| inverter fixture with an `rsil`, sg13cmos5l PDK runset (#12133) | The saved circuit extends 5 DBU beyond the source. Five of seven Metal1 islands survive, including the smallest. They span the full Metal1 bounds. VGND, A and the same Y island keep their R/C values. Both resistor terminals receive an R/C pair, for 11 cards including one substrate tie. Declaring A and VGND writes `.SUBCKT TOP A VGND` in both layouts. |
| inverter fixture, runset contact-to-metal joins omitted | every labelled curated net reported as a merge over exactly its 2 fragments; 0 matches; no cards — and no stray ground tie |
| inverter fixture, diffusion bridged to gate (deliberate wrong join) | 2 split disagreements naming the curated nets each bridged cluster spans; the one cluster left whole still matches |
| `pnpMPA` PDK testcase (the flagship gap) | curated leg extracts **nothing but `vsubs`** — its labels sit on `10/25` (the deck reads `.pin` `10/2`) and its vias are KLayout PCell instances the pip `klayout.db` curated engine cannot resolve — so all four runset nets are reported (PAD/VDD unmatched, `$1`+`VSS` a merge onto `vsubs`), 0 cards, `parasitics_carried: false` |

The `pnpMPA` row is the honest boundary of this route, not a failure of
the correspondence: the join is sound wherever the curated leg has coverage
of the layout's conventions (labels on the deck's `.pin` layers —
`klt`-generated blocks and `klt place-and-route` output, per #1385 — and
explicit via geometry). On a layout the curated deck cannot read, the
merged run degrades to exactly the disclosed device-only leg.

## AC 4: the item-7 grading policy

**A parasitic-free pex leg is refused for item 7** (`unmet`, reason
`no_parasitics`), decided in `signoff_pex_disclosure.parasitic_free_refusal`
and gated in `signoff._kind_gated_check`. Until #6606 the disclosure was
reported-only; with a route that *can* carry parasitics, a leg that does
not never establishes "post-layout parasitic verification" — its `delta[]`
rows are device-representation deltas. The remedy is re-running *this*
artifact with `--deck <curated>` (the same artifact-kind discipline as
`not_post_layout`); a merged leg that attached cards discloses
`parasitics_carried: true` and grades exactly as a curated one. The
citation identifies an unmatched substrate return when one was used.

## Digital-in-place on the merged leg (issue #11089)

The merged leg is the one runset shape with a parasitic network, so it is the
one that can carry `klt pex --digital-in-place` and make a `mixed-signal`
block's analog item-7 claim. Its `digital_in_place.boundary_paths` is not the
curated engine's statement — the writer did not write that network — but is
read off the correspondence block itself (`pex_boundary_paths.
merged_boundary_paths`):

- **Coupling** is claimed (`modelled: true`) only when the merge carried the
  whole curated network: `unmatched_curated_clusters` and `omitted_couplings`
  both empty. Anything left out drops the claim to `false`, with a
  `coverage` entry naming how many nets matched, how many runset nets and
  curated islands did not, and each omitted coupling. A runset net with no
  curated counterpart (a body cluster) is counted but is not a loss — the
  curated leg modelled nothing for it.
- **Supply and ground** are never modelled: a mapped tap's leg `R` ends at
  the net's hub, which a supply or ground pin's ideal source holds, and an
  unmapped net's single `R` lies between its node and its capacitor hub —
  or, under `--unmapped-net-resistance unwritten`, is not written — never
  between the blocks' taps.
- **Substrate** is never modelled: one return node, whose `dc_tie` is the
  writer's own `substrate_return` record or `null` when no tie was written.

A declared run whose merge attached nothing is refused after the extraction
and before any leg simulates: with no cards there is no boundary path to
disclose, and a block describing the curated model would describe a model the
run did not run. `klt signoff` recomputes the statement from the envelope's
`net_correspondence` and holds the quoted block to it, so a partial merge
edited to read as complete fails as `digital_not_in_place`; partial coverage
itself is disclosed on the citation and grades `met`, bounded by it.

## What is deliberately still not carried

- Measured device parameters on runset `X` cards (#5513, `--device-param`)
  — orthogonal; declare them as on the parasitic-free route.
- The richer curated parasitic models (`--distributed-rc`,
  `--resistance-graph*`, `--mom-rlc-*`, `--parasitic-variant`,
  `--substrate-tie-ohms`, `--deck-option`, and the three pin-promotion
  controls `--top-cell-pins` / `--def-pins` / `--pin-source-cells` of issue
  #9556) are refused by name under the merged route too: the merged writer
  serves the default lumped model only.
- `--critical-net` and its pattern/all forms are the exception (issue
  #11075). The lateral pass is computed on the curated side, scoped to the
  **curated** net names the selectors resolve to, and each pair it finds is
  carried like a vertical pair: summed into the one coupling capacitor
  between the two matched hubs. A pair with an endpoint that has no unique
  matched hub is listed in `omitted_couplings` (`unmatched_endpoint` or
  `ambiguous_label`) and gets no card; a selector that matches no net is
  reported in the `klt pex` warnings. Only the lateral term crosses: a named
  runset net keeps its own name, so a selector spelled with that name
  resolves to nothing, and `--distributed-rc`, which also keys on
  `--critical-net`, stays refused. The plain runset leg (no `--deck`) and
  `klt extract --engine klayout-runset` refuse every `--critical-net*`
  option as before. So does a `probe:<name>` selector: `klt pex` takes no
  `--probe`, and the correspondence's own probes are not caller inputs.
- Contact and via (cut) resistance is not in the merged netlist (issue
  #11528, left out of scope there): the legs come from the sheet resistance
  of the conductor fragments only, so `poly_contact` and
  `diffusion_contacts` coefficients reach no card on this route. The merged
  report's `model.resistance` says so and does not point at `cut_landings[]`,
  which only `klt extract` emits.
- The terminal join reaches the selected circuit's own devices only. A
  terminal inside a child circuit — an `X` instance of another circuit on
  the net — stays on the hub and is listed as `child_circuit_pin`; a
  hierarchical runset's devices therefore keep the lumped form for the nets
  that reach them only through their parent's pins. Run the runset in flat
  mode for the shape the join can carry.
- Added cards get instance names unique in SPICE's case-insensitive
  namespace (a `_<n>` suffix on a repeat), because joining two node names
  with `_` can spell the same name for two different pairs. The names are
  compared with the other cards of the selected subcircuit only, apart from
  node names, so a net labelled like a card does not rename that card.
- `klt extract` itself still extracts devices-and-connectivity only under
  the runset engine; the merged leg is a `klt pex` concern (the leg `klt
  pex` re-simulates), and `klt extract --engine klayout-runset --deck`
  remains refused.

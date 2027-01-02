# `klt erc`

Build the layer-by-layer connectivity model (issue
[#859](https://github.com/2AMLogic/klayout-tools/issues/859), Phase 1a), the
per-gate antenna-ratio verdict (issue
[#860](https://github.com/2AMLogic/klayout-tools/issues/860), Phase 1b), and
report the core ERC finding checks (issue
[#861](https://github.com/2AMLogic/klayout-tools/issues/861), Phase 1c) of
the antenna + ERC signoff epic
[#713](https://github.com/2AMLogic/klayout-tools/issues/713).

```
klt erc <file> <spec> [--top <cell>] [--pdk <name>] [--deck <name>]
                      [--findings-only|--antenna-only] [--omit-antenna-tables]
                      [--progress|--no-progress] [--format text|json] [-o PATH]
klt erc --check <report> [--layout PATH | --rerun] [--format text|json]
klt erc --validate-spec <spec> [--format text|json]
klt erc --pnr-response <run.json> [--format json]
```

- `<file>` — path to a routed GDSII (`.gds`) or OASIS (`.oas`) layout, e.g.
  a `klt place-and-route` output.
- `<spec>` — path to a JSON **spec file** (see "Spec file" below): the
  gate/conductor stackup and the vias bridging it, plus (issue #861,
  optional) named nets and substrate/well ties to check, and (issue #8931,
  gf180mcu only) the deep-well rail bindings.
- `--top` — top cell to analyse when the stream has more than one
  (**required** in that case — like `klt mom`/`klt power`, `klt erc` needs
  exactly one root to analyse, unlike `klt layers`, which defaults to
  summing across every top cell).
- `--pdk` — select a PDK antenna-ratio limit table (`sky130`, `ihp-sg13g2`,
  `ihp-sg13cmos5l`, or `gf180mcu`). Without `--pdk`, non-gate `stackup` levels
  are graded only where a spec `antenna_limits` entry applies (see
  "Antenna-ratio verdict"). The gate role's own rule is graded only when the
  spec asks for it (see
  [Gate-layer perimeter rule](#gate-layer-perimeter-rule-gate_antenna-issue-11774)).
  The command reports `status: "not_checked"` and exits 4 only when
  no level is graded. Gate on `erc_status` for connectivity
  findings (see "Two verdicts").
  Not validated by argparse: an unrecognised name is a clean exit-1 error, like
  `klt drc`'s own `--deck`.
- `--deck` (issue #2204) — a curated extraction deck (currently: `gf180mcu`,
  `sg13cmos5l`, `sg13g2`, `sky130` — the same registry `klt extract
  --deck`/`klt lvs --deck` resolve, no PDK install needed) whose own
  device-body marker declarations are auto-detected and carved out of the
  matching `stackup`/`vias` role — see "Deck-driven device-marker
  auto-detection" below. Optional and independent of `--pdk` (which selects
  only the antenna-ratio limit table), and required by the spec's
  `rail_bindings` check (issue #8931, see "Deep-well supply assignments"
  below). Not validated by argparse: an
  unrecognised name is a clean exit-1 error, same convention as `--pdk`.
- `--findings-only` — report the `erc_findings` half only, skipping the
  per-gate per-level antenna accumulation that dominates runtime on a dense
  layout (issue
  [#2219](https://github.com/2AMLogic/klayout-tools/issues/2219)). Every ERC
  finding is identical to a full run; the antenna half reports `null`
  accumulation fields and `"unchecked"` verdicts. Mutually exclusive with
  `--pdk` (exit 1). See "Findings-only runs" below.
- `--antenna-only` — report the antenna half only, the mirror of
  `--findings-only` (issue
  [#12120](https://github.com/2AMLogic/klayout-tools/issues/12120)): no
  connectivity rule runs, so no tie extraction, substrate pass or
  net-connectivity findings. `status` is the antenna verdict alone and
  `erc_status` is `not_checked`. Mutually exclusive with `--findings-only`
  (exit 1). See "Antenna-only runs" below.
- `--omit-antenna-tables` — shrink the report so a dense layout's output
  is small enough to commit verbatim (issue
  [#3011](https://github.com/2AMLogic/klayout-tools/issues/3011)). Sets
  `antenna_tables_omitted: true`; every verdict, `erc_findings` and the exit
  code are identical to the same run without it. With `--findings-only`, or
  (issue [#4385](https://github.com/2AMLogic/klayout-tools/issues/4385))
  without `--pdk` when no antenna level is graded, the all-ungraded `gates[]`
  array is dropped and the antenna `coverage` entries collapse to one
  aggregate entry per category. With `--pdk` (issue
  [#10216](https://github.com/2AMLogic/klayout-tools/issues/10216)), `gates[]`
  keeps only the gates that did not `pass` or `pass_partial` — `violate`,
  `unchecked` and exempt rows, verbatim — and an `antenna_summary` object
  counts the rest per verdict and per stackup level; `coverage` is
  unchanged. Without `--pdk`, spec `antenna_limits` that grade a level still
  exit 1 (a real verdict is never dropped). See "Committing a graded report"
  below.
- `--compact` — with `--findings-only`, summarise the per-gate scaffolding
  as counts instead of listing it (issue
  [#2965](https://github.com/2AMLogic/klayout-tools/issues/2965)). Requires
  `--findings-only` (exit 1 otherwise). See "Compact findings-only
  reports" below.
- `--progress` / `--no-progress` — stderr liveness for long runs (issue
  [#10717](https://github.com/2AMLogic/klayout-tools/issues/10717)), the same
  flag `klt extract` and `klt lvs` take. `--progress` writes a
  `klt erc: <stage> started|finished …` line per stage and a
  `<stage> still running (…)` heartbeat every 30 s; the per-gate loop's
  heartbeat and `finished` lines carry `-- n/total nets`. `--no-progress`
  writes nothing. Unset (the default) is heartbeat-only and only when stderr
  is not a TTY, so a short run leaves stderr empty (the error envelope lives
  there) while an agent or CI log still shows life on a long one. stdout is
  never touched and the JSON report is the same under every setting — no
  `timing` object is added, unlike `klt extract`. See "Progress output"
  below. `--check` accepts the flag and ignores it.
- `--check <report>` / `--rerun` (issue
  [#3060](https://github.com/2AMLogic/klayout-tools/issues/3060)) — verify a
  previously committed `--format json` report still reproduces, instead of
  running a fresh check. Mutually exclusive with `<file>`/`<spec>`. See
  "`--check` / `--rerun`" below.
- `--layout PATH` — supply the layout to hash in cheap `--check` mode, for
  example when the saved report redacts a Git-ignored path.
- `--format` — `text` (default, a human-readable summary) or `json`.
- `-o PATH` / `--output PATH` also saves the full JSON report on a fresh layout
  run, including a completed `violations` or `not_checked` verdict. A `.gz`
  suffix selects deterministic gzip compression. The report is staged as a
  sibling temporary file and renamed into place once the write completes, so
  `PATH`'s **parent directory must be writable**; a failed write preserves
  the previous report. Stdout follows `--format`.

The command is headless (`klayout.db` batch API only, no GUI) and safe to
run in CI.

## Generate a supply spec from a routed block

Save the JSON response from a successful standard-cell route with an explicit
PDN. Both `ok` and `ok_partial` qualify. A skipped technology-LEF rule is
recorded in the route's `lef_rule_coverage.skipped_rules` and does not change
the supply spec. Generate and validate an editable spec offline, then run ERC
on the GDS from that route.

```sh
klt erc --pnr-response run.json --format json > supply.json
klt erc --validate-spec supply.json --format json
klt erc routed.gds supply.json --findings-only -o erc.json
klt erc --check erc.json --format json
```

### Supported platforms

The generator has one entry per standard-cell library whose tap convention
was read from the library's own cell geometry. It reads
`provenance.deck.name` (`<cell_library>__<corner>`), `provenance.pdk.name`,
`layer_map` and the `power` block. It does not read `power.preset`, so a
preset run and a run with explicit straps are treated alike.

| `cell_library` | `provenance.pdk.name` | LEF/DEF map | `power.tapcell_master` | Library rails |
| --- | --- | --- | --- | --- |
| `sky130_fd_sc_hd` | `sky130A`, `sky130B` | `sky130.map` | `sky130_fd_sc_hd__tapvpwrvgnd_1` | `VPWR`, `VGND` |
| `gf180mcu_fd_sc_mcu7t5v0`, `gf180mcu_fd_sc_mcu9t5v0` | `gf180mcuA` to `D` | `gf180mcu.map` | the library's `__filltie` | `VDD`, `VSS` |
| `sg13g2_stdcell` | `ihp-sg13g2` | `sg13g2.map` | `null` (tapless) | `VDD`, `VSS` |
| `sg13cmos5l_stdcell` | `ihp-sg13cmos5l` | `sg13cmos5l.map` | `null` (tapless) | `VDD`, `VSS` |
| `asap7sc7p5t_28`, `asap7sc7p5t_rvt`, `asap7sc7p5t_28_R` | `asap7*` | `asap7.map` | `TAPCELL_ASAP7_75t_R` | `VDD`, `VSS` |

In each case the variant-named map (`<variant>.map`) is accepted too. Every
strap layer must be a metal of that platform's extraction deck.

Everything else is refused with exit 1 and no spec: a library with no entry
(including the ASAP7 LVT, SLVT and SRAM libraries and any caller-defined
library), a different tap master (for example a `request.library.tapcell`
override), a run with macros, without a PDN, or short of the `route` stage.

### What the spec declares

The stackup is the extraction deck's gate layer, every deck metal, and every
cut between them (ASAP7 adds `LISD` under `M1`, reached from below by `SDT`
and from above by `V0`), so it covers each strap and the whole via chain
between them. Each metal's `label_layer` is where that platform's merged GDS
carries net names. This is the deck's metal label layer except on SG13CMOS5L,
where the cells and `sg13cmos5l.map` write datatype `25`, not the deck's `2`.

`ties[]` holds an n-well tie (`nwell_tap`) to the power net and a substrate
tie (`substrate_tap`, `well_layer: null` with `well_complement_of` naming the
same n-well layer, issue #11661) to the ground net. Each requires the tap to
reach its net through the first cut:

| Platform | n-well tap | substrate tap | `through` → `connect_to` | Drawn by |
| --- | --- | --- | --- | --- |
| Sky130 | dedicated `tap` 65/44 (`tap_is_dedicated`) | the same | `licon1` → `li1` | tap cell |
| gf180mcu | `Comp` 22/0, `tap_requires` `Nplus` 32/0 | `tap_requires` `Pplus` 31/0 | `Contact` → `Metal1` | `filltie`, `endcap` |
| SG13G2, SG13CMOS5L | `Activ` 1/0, `tap_excludes` `pSD` 14/0 | `tap_requires` `pSD` 14/0 | `Cont` → `Metal1` | every cell |
| ASAP7 | `Active` 11/0, `tap_requires` `Nselect` 12/0 | `tap_requires` `Pselect` 13/0 | `SDT` → `LISD` | `TAPCELL` |

The IHP libraries draw no `nSD` (7/0), so the n-well tap is told apart by the
absence of `pSD`. Because a tap is selected by its implant, a tap of the other
class on the same rail does not satisfy the tie.

For renamed supplies, `power.library_rail_labels` records which configured
nets the applied global-connect rules tie to the library's rail names. The
generator declares each renamed pair with `same_net_as`. Older responses work
when both supplies already have their native names. If the mapping is missing
for renamed supplies, rerun P&R or write and verify the aliases in your spec.
A custom pin regex with ambiguous matches requires an explicit spec.

### Reading the result

The generated substrate tie assumes a bulk p-substrate: its region is the
**selected** top cell's bounding box minus the drawn n-well, so it follows
the routed rows with no design-specific input, and the two entries together
are the well and substrate ties T1 item 11 of the design-evidence checklist
reads (`docs/design-evidence-tiers.md`). Do not append your own substrate
tie to a generated spec; drop that step, the second `ties[]` entry already
covers it. Run ERC on the whole routed block rather than on a single row:
the complement is clipped to the selected cell's extent, so a row whose
supply rail overhangs its n-well reports an untapped strip that the
block-level run does not — see [A row boundary that clips the substrate
complement (issue #9176)](#a-row-boundary-that-clips-the-substrate-complement-issue-9176).

Add any fill exclusions and exclusive layer ownership assertions after
inspecting the block. Signal routing can share a strap layer. Read the
layout run's `erc_findings` and `erc_coverage` to see which physical
checks ran: with both taps intact, `erc_coverage.checked` names
`erc.missing_tie:["nwell_tap"]` and `erc.missing_tie:["substrate_tap"]`,
and `checked_by_well_assertion` the substrate tie; a missing tap or
contact on one side reports `erc.missing_tie` for that tie alone.

On ASAP7, read the generated spec for supplies and ties only: the spec model
cannot express the gate contact, so `erc.floating_gate` is not a layout
verdict there (see [ASAP7: `erc.floating_gate` and `erc.unconnected_net` are
not meaningful yet](#asap7-ercfloating_gate-and-ercunconnected_net-are-not-meaningful-yet-issue-4610)).

The generator declares a `label_layer` on the gate and every metal without
reading the layout. A level the block leaves without text — `poly`, or a
strap metal no label sits on — prints the advisory stderr warning of
issue #2401 ("declares `label_layer`, but that layer carries no text"). It
changes no `erc_findings`, `status` or exit code, and
`provenance.label_layers[].label_text_count` records `0` for exactly those
levels; confirm that every level you expect to carry supply labels does
before dismissing it.

## Phase scope: what `klt erc` is, and what has shipped so far

`klt erc`'s full, intended interface (per epic #713) is:

- **JSON in**: a routed layout, a netlist, and the PDK's antenna/ERC rule
  set.
- **JSON out**: a per-gate antenna-ratio verdict citing the specific PDK
  limit it was checked against, plus an ERC finding list (floating gates,
  unconnected/multiply-driven nets, missing substrate/well ties, supply
  shorts).

connectivity declaration; `gates[].levels[]` (`step_area_um2`/
`cumulative_area_um2` below) is the per-gate, per-fabrication-step
connected conductor area.

**Phase 1b (#860) adds the antenna-ratio verdict** on top of that
connectivity model: `--pdk` selects a real, source-cited PDK antenna-ratio
limit table (see "Antenna-ratio verdict" below), and every `levels[]` entry
gains `antenna_ratio`/`antenna_ratio_max`/`antenna_ratio_source`/`verdict`;
every `gates[]` entry gains an aggregate `antenna_verdict`.

**Phase 1c (#861) additively delivers `erc_findings`**: the four core
electrical-correctness rules — floating gate, unconnected/multiply-driven
net, missing substrate/well tie, supply short — computed from the same
connectivity model, plus two new optional spec sections (`nets`, `ties`).
See "ERC finding checks" and "Spec file" below.

**Phase 3 (#908) additively delivers `levels[].remedy`**: for every
`verdict: "violate"` level, a standard-fix recommendation — diode insertion
or layer jumping — naming the specific net and layer, so the violation is
directly actionable rather than just flagged. See "Antenna-violation fix
guidance" below.

**Issue #1968 additively delivers a top-level `status` and the shared
`provenance` block** — split out of #1959's correction comment, since
without either field this command's output could not be graded by `klt
signoff`. See "JSON schema" below.

**Issue #1979 additively delivers the optional `stackup[0].active_layer`
spec field**: true `poly ∩ diff` gate-area computation, correctly excluding
tie-cell/decap/filler-cell poly resistors (no gate oxide) from `gates[]` and
the antenna-ratio denominator. See "Gate area: `poly ∩ diff` vs. raw poly
area" below.

**Issue #2179 (this document's current state) additively delivers
`erc_status` and `erc_coverage`**: the connectivity half's own verdict and
checked-work scope, beside the antenna-driven `status`/`coverage`. This
command answers two independent questions in one envelope, and only one of
them needs a PDK — see "Two verdicts: `status` (antenna) vs. `erc_status`
(connectivity)" below.

Per [`docs/json-contract.md`](../json-contract.md)'s additive-envelope
design, none of 1b's, 1c's, Phase 3's, #1968's, #1979's, or #2179's fields
needed a **`schema_version` bump**: every field 1a's own version of this
document promised is still exactly as documented, unchanged.

## "Per gate" means "per gate net", not "per drawn poly finger"

Antenna charge accumulates across an entire electrically connected net, not
per individually drawn polysilicon shape — this is how a real
process-antenna-area-ratio (PAAR) check actually works, and it is also
exactly what `klayout.db.LayoutToNetlist` already computes for free: each
distinct **net** it extracts is, by construction, one electrically
connected cluster of geometry. So `klt erc` reports one `gates[]` entry per
net whose geometry includes the declared gate-role layer — two transistor
gates tied together by the same poly/metal net are correctly one
accumulation, not two.

This means gate identification needs **no labelling at all** — unlike `klt
power`'s caller-named `power_nets`, `klt erc` auto-discovers every gate net
directly from connectivity. A `stackup` entry's `label_layer` is optional
purely for readability (a gate's `net` field is `null` when nothing labels
it — see `gates[].net` below).

**"Includes the declared gate-role layer" is a layer test, not a "has gate
oxide" test.** By default, any net with poly on it qualifies as a `gates[]`
entry, whether or not that poly ever overlaps diffusion — a tie-cell
substrate/well-tap resistor body is drawn in poly and has no gate oxide at
all, but is indistinguishable from a real transistor gate by layer alone
(issue #1979). Supplying `stackup[0].active_layer` narrows gate
identification to `poly ∩ diff` instead, correctly excluding these —
see "Gate area: `poly ∩ diff` vs. raw poly area" below.

### `gate_count` counts extracted nets, so joining geometry changes it (issue #10423)

`gate_count` is the number of `gates[]` entries, and each entry is one
extracted net. It is not a count of placed transistors or of logical
instances, so geometry that joins two gate nets lowers it while every placed
gate stays where it was. Two copies of the public ASAP7 RVT inverter
`INVxp33`, two rows apart, and then the same two placements with one `FILLER`
in the row between them (gate role `7/0`, no `active_layer`, `--deck asap7`,
klt 0.10.9 / KLayout 0.30.14):

| Layout | `gate_count` | `erc.floating_gate` | `erc.unconnected_net` |
| --- | ---: | ---: | ---: |
| Two inverters | 6 | 4 | 1 |
| Same two inverters plus one filler | 4 | 3 | 1 |

Each inverter draws three separate gate stripes, so the first layout has six
gate nets. The filler's own two stripes overlap the stripes above and below
them, and two of the three columns become one net spanning all three rows:
four nets. No transistor was added, moved or removed, and both runs exit `3`.
`erc.floating_gate` is graded once per gate net, so its count moves with the
population: one finding fewer is here one net fewer, not one gate repaired.
The `erc.unconnected_net` finding is the unrouted fixture's and is the same
in both.

The join is in the drawn `7/0` shapes, which is all the spec declares. ASAP7
separates the rows with a gate cut (`10/0`) that a spec cannot subtract (see
"ASAP7: `erc.floating_gate` and `erc.unconnected_net` are not meaningful yet"
below), so the count describes the declared gate layer as drawn.

When comparing floating-gate counts across two layouts, compare them against
each report's own `gate_count`, and read `gate_population` to confirm the two
counts were taken the same way. It names the unit (`"extracted_net"`), the
rule a net qualified under, and the layers that rule read:

```json
"gate_population": {
  "unit": "extracted_net",
  "membership": "positive_gate_layer_area",
  "gate_layer": "7/0",
  "active_layer": null
}
```

Both layouts above report exactly this block; only `gate_count` differs.
Supplying `stackup[0].active_layer` changes `membership` to
`"positive_gate_active_overlap_area"` and names that layer, which narrows
*which* nets qualify. It does not un-join a net: with `active_layer` set to
ASAP7's `11/0`, the same two layouts report `2` and `1`.

## Spec file

The spec file is a JSON object:

```json
{
  "stackup": [
    { "name": "poly", "layer": "66/20", "role": "gate" },
    { "name": "li1", "layer": "67/20" },
    { "name": "met1", "layer": "68/20" },
    { "name": "met2", "layer": "69/20", "label_layer": "69/5" }
  ],
  "vias": [
    { "name": "licon1", "layer": "66/44", "between": ["poly", "li1"] },
    { "name": "mcon", "layer": "67/44", "between": ["li1", "met1"] },
    { "name": "via1", "layer": "68/44", "between": ["met1", "met2"] }
  ]
}
```

- `stackup` (required, at least **two** entries) — fabrication order,
  starting from the gate layer:
  - **`stackup[0]` must set `"role": "gate"`** — the polysilicon/gate-poly
    layer that starts the accumulation. Exactly one entry may set this;
    every other entry must omit `role` (an ordinary metal/local-interconnect
    role).
  - `name` (string, required) — the role's own name, referenced by `vias[]`
    below and echoed in every `levels[]` entry this role contributes.
  - `layer` (string, `"<layer>/<datatype>"`, required) — the GDS layer to
    read this role's drawn geometry from.
  - `label_layer` (string, `"<layer>/<datatype>"`, optional) — the GDS
    layer carrying this role's own pin/net-name text. Purely cosmetic (see
    "'Per gate' means..." above) — populates `gates[].net` when a gate's
    net happens to carry a label on this layer; a `klt erc` run with no
    `label_layer` anywhere still reports every gate, just with `net: null`.
    A `label_layer` that *is* declared but carries **no text anywhere in
    the analysed top cell** additionally prints a one-line warning on
    stderr (issue #2401): several PDKs draw pin polygons and pin text on
    adjacent datatypes of the same layer number (`.pin` vs `.label`), so a
    mis-transcribed layer/datatype is easy to hit and otherwise reports
    exactly like a real supply defect — every gate on that role reads
    `net: null` and every `nets[]` entry matched through it resolves zero
    islands (`erc.unconnected_net`). The warning is advisory only: a spec
    shared across fixtures where one legitimately doesn't use a given role
    still runs clean, exactly as before (JSON goes to stdout only, so
    stderr output cannot corrupt a piped report). The same measurement is
    in the JSON report as `provenance.label_layers[].label_text_count`
    (issue #2415) — `0` for exactly the roles that warn — so a consumer
    reading only stdout can tell an empty label layer from a real supply
    defect.
  - `active_layer` (string, `"<layer>/<datatype>"`, **optional, `stackup[0]`
    only**, issue #1979) — the diffusion/active layer. When supplied, gate
    identification and the antenna-ratio denominator (`gates[].gate_area_um2`)
    are computed from **`poly ∩ diff`** (a `klayout.db.Region` boolean AND
    between the net's own merged gate-role geometry and the whole-layout
    `active_layer` region) instead of raw poly-net area — see "Gate area:
    `poly ∩ diff` vs. raw poly area" below.
- `gate_antenna` (object, optional, issue #11774) — grade the gate role on its
  perimeter antenna rule; see
  [Gate-layer perimeter rule](#gate-layer-perimeter-rule-gate_antenna-issue-11774).

### Unrecognised spec keys are rejected (issue #2243)

`klt erc` validates every spec-file object against the keys it recognises
and **rejects** anything else: a key it does not know is an error, not a
silent no-op. The run raises the verb's usual spec error naming the spec
filename and the complete field path (for example
`spec 'spec.json': unknown field 'ties[0].well_boxess'`), exits `1`, prints
no success report on stdout, and does so before the layout is read or any
analysis/solver runs. This applies to the top level and to every nested object
(`stackup[]`, `vias[]`, `nets[]`, `keepouts[]`, `ties[]`, `ties_disclosure`, `devices[]`,
`antenna_limits[]`, `gate_antenna`, `rail_bindings`).
A key that is valid in a *different* section is still unknown in the section it
appears in.

**Inline annotations (`_comment`, issue #2822).** The one exception is the
exact key `_comment`, accepted in every object listed above (top level and
each entry of an array). Its value may be any JSON value (string, array,
object, number, boolean, `null`) and is opaque: it is never validated or
interpreted, keys inside it are not spec fields, and it does not satisfy any
required field of the object that carries it. The spec file is not rewritten,
so `provenance.spec.content_hash` still covers the exact bytes you supplied;
`canonical_content_hash` beside it leaves the annotations out, so a
comment-only edit does not stale evidence `klt signoff` grades (issue #12244,
see [the provenance block](../json-contract.md#shared-provenance-block)). Nothing else is
exempt -- `_commment`, `_other`, `$comment` and any other key are still
rejected with the full field path.

```json
{
  "_comment": ["met2 stack heights from the sky130 DRM, section 5"],
  "ties": [
    {"_comment": "tap ring of the input stage", "well_layer": "1/0",
     "tap_layer": "2/0", "connect_to": "met2", "net": "VDD"}
  ]
}
```

The reason is version skew: a spec written against a newer `klt` that carries a
field this build predates would otherwise run green and report the older
semantics, indistinguishable from a spec that never asked for the field. Upgrade
`klt` to use such a field; do not rely on it being ignored. Optional supported
fields, their defaults, and the shape of the JSON report are unchanged.

### Conductor keepouts

Use top-level `keepouts` to reserve a rectangular corridor across selected
stackup roles. Given the fabrication order `poly, met1, met2, met3`, this
example checks `met1` and `met2` inside a 10 by 20 µm box. The exclusive
upper bound lets `met3` cross it.

```json
{"keepouts": [{"box": [0, 0, 10, 20], "roles": ["met1", "met2", "met3"], "below": "met3"}]}
```

The box takes four finite micrometre coordinates in left, bottom, right, top
order and must have positive width and height. Both `below` and the distinct
names in `roles` refer to declared stackup conductors. ERC inspects labelled
and unlabelled shapes throughout the selected top-cell hierarchy. Positive-area
overlap produces an `erc.role_keepout` finding with the zero-based
`keepout_index`, `role`, physical `layer`, and the bounding box of the
clipped conductor in database units. Edge contact is clear.

In `erc_coverage`, each checked identity names the declaration index and role.
Geometry drawn solely outside the corridor counts as checked. An undrawn role,
an empty list, a declaration with no roles below its cutoff, or a corridor
that rounds to zero width or height in database units records skipped work.

### Deep-well supply assignments (`rail_bindings`, issue #8931)

The gf180mcu design-rule manual (7.5 Comp) marks two rows "This rule can be
detected by ERC, not by DRC":

| Row      | Predicate (the manual's own spelling)                        | May only be connected to |
| -------- | ------------------------------------------------------------ | ------------------------ |
| `DF.15a` | `[(NCOMP AND DNWELL AND Dualgate) AND (NOT LVPWELL)]`         | 5V/6V VDD                |
| `DF.15b` | `[(NCOMP AND DNWELL) AND (NOT Dualgate) AND (NOT LVPWELL)]`   | 3.3V VDD                 |

Both say which *net* a deep N-well's n+ regions may touch, so a layout can
match its schematic and its LVS reference while a DNWELL is tied to a
switched or pumped net. Only the caller knows which net name is which
supply, so the check is opt-in: name the rails and select the deck.

```json
{"rail_bindings": {"vdd_3v3": "VDD", "vdd_5v6v": "VDDX"}}
```

- `vdd_3v3` (string, optional) — the net allowed on the `DF.15b` domain.
- `vdd_5v6v` (string, optional) — the net allowed on the `DF.15a` domain.

Each value is a non-empty net name, matched against the contacted net's
label set the way a `nets[]` name is. At least one key must be present; a
non-object, an unknown key or an empty name is a spec error, and
`--validate-spec` reports the number of bound rails as `counts.rail_bindings`.

The check needs `--deck gf180mcu`: the predicates are written in gf180mcu
layer numbers (`Comp` 22/0 ∩ `Nplus` 32/0, inside `DNWELL` 12/0, outside
`LVPWELL` 204/0, split at the `Dualgate` 55/0 boundary), while `--pdk`
selects only the antenna table. A spec that declares `rail_bindings` without
that deck is a clean exit-1 error, never a report that silently omits the
requested check. With the fragment omitted nothing changes: no finding, no
coverage entry, a byte-identical report.

**How the net is resolved.** Each merged NCOMP polygon on each side of the
Dualgate boundary is one *instance*. Instances on the same continuous
diffusion share its Contact (33/0) cuts, including a cut wholly on one
side of Dualgate. ERC probes each cut's centre on the Metal1 (34/0) role of
the primary connectivity graph. A spec without a stackup role on 34/0
receives a row-level `contact_layer_not_declared` skip and a separate
`mv_device_unresolved` skip for each marked 10 V instance in that row.
`NCOMP` inside `LVPWELL` — the source and drain of an isolated NMOS —
matches neither predicate and is never reported.

**Three net states**, and only the first is silent:

| `net_state`      | Meaning                                                         | Result                            |
| ---------------- | --------------------------------------------------------------- | --------------------------------- |
| *(no finding)*   | The contacted net's label set holds the bound rail             | coverage `checked`                |
| `wrong_rail`     | The contacted net is named and is not the bound rail           | finding                           |
| `net_unnamed`    | The contacted net carries no label                              | finding — *unknown*, never a pass |
| `net_unresolved` | No Contact cut reaches a declared conductor, so no net resolves | finding — *unknown*, never a pass |

The silent first row is the **confirmed allowed supply**.

The two `net_*` tokens are the **unknown** states: they are findings so an
unconfirmed assignment cannot read as a pass, and each names why it is
unconfirmed. An instance contacted by several nets yields one finding per
net that is not the rail.

**A marked 10 V device is never decided.** The manual's rows name only the
3.3 V and 5 V/6 V columns. An instance that interacts with one of the deck's
10 V device markers — `MVSD` 210/0, `MVPSD` 11/39, `LDMOS_XTOR` 226/0 — is
recorded as **skipped** work (`mv_device_unresolved`) whose `missing` entry
names the foundry row and the markers, and nothing else: no finding, so a
marked instance is neither passed nor failed. A boosted Schottky cathode has
no such protection — the public rule grants none — so the finding stands and
carries `Schottky_diode` 241/0 in `device_markers`.

### Gate area: `poly ∩ diff` vs. raw poly area

By default (`active_layer` omitted), `gates[].gate_area_um2` is a net's own
raw merged area on the gate-role layer — **any** net that touches the
declared gate role is treated as a gate, including a poly shape that never
overlaps diffusion at all. That includes tie-cell substrate/well-tap
resistor bodies, decap-cell poly, and filler-cell poly bars: real,
intentional poly shapes with no gate oxide and therefore no antenna
mechanism, but indistinguishable from a real transistor gate net by layer
alone. On a routed design this produces **false antenna-ratio violations** —
a rail shared by one or two tie cells can report a `levels[].antenna_ratio`
well above a real gate's, purely because the tie cell's tiny poly-resistor
"gate area" makes an ordinary amount of connected metal look
disproportionately large (issue #1979).

Supplying `stackup[0].active_layer` fixes this: `gate_area_um2` (and
therefore every `levels[].antenna_ratio` for that net) is computed from
`poly ∩ diff` instead. A poly resistor with zero overlap against diffusion
gets `gate_area_um2 == 0` and is **excluded from `gates[]` entirely** — the
same zero-area skip that already excludes a net with no gate-role geometry
at all. A real transistor gate (poly over diffusion) is unaffected: its
`poly ∩ diff` area is the genuine gate-oxide area PAAR methodology actually
measures, so its ratio is unchanged (or, in practice, only ever shrinks
toward the physically correct value — raw poly area is always `>=`
`poly ∩ diff` area for the same net).

Only `gates[].gate_area_um2` and `gates[]` membership are affected.
`levels[0]` (the gate role's own fabrication-step entry — `step_area_um2`/
`cumulative_area_um2` at the gate level) is **not** changed by
`active_layer`: it still reports the net's raw poly area, matching every
other `stackup` level's step-area convention (see "Connectivity model"
below).

**Omitting `active_layer` leaves today's behaviour unchanged, with a caveat:
tie/decap/filler-cell antenna ratios reported this way are not physical.**
They do not indicate a real antenna-charge risk and should not be used to
justify a real P&R fix (diode insertion, layer jumping) — only that a poly
shape exists on a net with connected metal above it. Supplying
`active_layer` is the only way to get a genuinely physical gate-area
denominator from `klt erc`.
- `vias` (optional array, default `[]`) — each entry bridges two `stackup`
  roles:
  - `name` (string, optional, defaults to `"via<index>"`) — echoed nowhere
    in the response (unlike `klt power`'s `edges[].layer`) — `vias` exists
    purely to establish connectivity between `stackup` roles, not to be
    reported on directly.
  - `layer` (string, required) — the GDS layer carrying this via's drawn
    geometry.
  - `between` (array of exactly two distinct `stackup` names, required) —
    which two roles this via connects.

  A contact that is a plain overlap of two drawn layers (no separate via
  layer, e.g. a local-interconnect strap landing directly on gate poly) is
  declared as a **same-layer via**: set `layer` to the upper role's own
  layer, e.g. `{"name": "gate_lig", "layer": "<LIG layer>", "between":
  ["gate", "lig"]}`. Wherever the two roles overlap the entry bridges them.
  The via `name` must still be unique across `stackup` and `vias` names.

A `stackup`/`vias` entry naming a layer absent from the given layout is not
itself an error (a shared spec can list layers a particular fixture doesn't
use) — matching `klt power`'s own convention. **The inverse direction is
reported** (issue #2389): a layer this layout *draws* that the spec declares
nowhere is named in
`erc_coverage.layers_in_stream_without_declaration` — see "Layers this stream
draws that the spec never declared" below.

- `nets` (optional array, default `[]`, issue #861) — named nets to check
  for connectivity findings, mirroring `klt power`'s `power_nets` but with
  an added `kind`:
  - `name` (string, required) — the net name, matched against `stackup`
    label text the same way `klt power`'s `power_nets` are matched.
  - `kind` (`"signal"` | `"supply"`, optional, default `"signal"`) —
    classifies a two-net short (see "ERC finding checks" below):
    two shorted `"supply"` nets are `erc.supply_short`; any other
    combination is the more general `erc.multiply_driven_net`.
  - `islands` (integer ≥ 1, optional, default `1`, issue #2400) — the
    number of disconnected electrical islands this name is *expected* to
    resolve to; `erc.unconnected_net` grades the actual island count
    against this declared count instead of an implicit 1. Declare it when
    one label string legitimately names more than one net — the ordinary
    case being a hard macro or standard-cell library instantiated on two
    or more deliberately separate supply domains (two independently-biased
    islands, a power-gated block beside an always-on one), so the
    library's own PG pin name (`VPWR`, `VDD`, …) correctly names N
    distinct nets in the layout. Undeclared (or `1`) is the previous
    model — one label string ⇒ one electrical net — and a name resolving
    to more than one island is reported as a finding, unchanged. The
    declaration is falsifiable, not silencing: declared N with N actual
    islands is clean, but declared N with *any other* actual count
    (a domain that later fragments, or merges away) still reports
    `erc.unconnected_net`. A mismatch finding's `islands[]` payload and
    the `erc.supply_short` / `erc.multiply_driven_net` cross-name short
    detection are unaffected by the declaration — a declared-multi-domain
    name still shorts against any other name that lands on one of its
    islands.
  - `extractor_global` (boolean, optional, default `false`, issue #3745) —
    the net is named by the extractor (a PDK deck's global substrate net),
    not by GDS label text, so it can never be label-resolved. With `true`
    it is not graded: no `erc.unconnected_net` for zero matches, no
    `nets[]` report entry, and it is recorded in
    `erc_coverage.inapplicable` as `erc.net_connectivity:["<name>"]` with
    reason `extractor_global_net` (disclosed, never silent). Like every
    `inapplicable` entry it leaves `erc_status` unchanged. Combining it
    with `islands`, `same_net_as`, `roles` or `unlabelled_allowed_boxes`
    — or naming it from another entry's `same_net_as` — is a spec error.
    Example: `{ "name": "SUB", "kind": "supply", "extractor_global": true }`.
  - Two or more `kind: "supply"` entries also run the substrate-continuity
    check, or disclose it as `erc.supply_short` /
    `substrate_isolation_undecidable` with a `missing` list — see "Substrate
    continuity between supply nets" below. `erc_status` is unchanged by the
    disclosure. With `--pdk`-family decks that declare `substrate_isolation`
    (gf180mcu, and sky130 as of #5344, sg13g2/sg13cmos5l as of #5359) the
    substrate path is evaluated; for sky130 a `dnwell` island (for the IHP
    decks an `nBuLay` island) isolates its p-well only when an n-well ring
    closes its outline, otherwise it stays on the shared substrate.
  - `same_net_as` (string, optional, default absent, issue #2463) — the
    `name` of another `nets[]` entry this one is *intentionally* the same
    electrical net as. Declare it when the layout deliberately ties two
    labelled conductors together — a sub-block labelling its ground
    terminal with its own port name while the assembly that instantiates it
    labels the same node with the assembly's name, or any case where a
    hierarchical name and an assembly name meet on one deliberate
    conductor. Without it there was no good option: declaring both names
    reported `erc.supply_short` forever on a correct layout (and any
    signoff item gated on "no `erc.supply_short`" was permanently red),
    while declaring only one left the other name's conductor uncovered —
    it could be cut with no finding at all.

    The declaration **adds a check rather than suppressing one.** For the
    declared pair (and only that pair):
    - the short that names them both — `erc.supply_short` or
      `erc.multiply_driven_net` — is not reported: the tie is the design;
    - its **absence** is reported instead, as
      **`erc.expected_short_missing`** (see "ERC finding checks" below).
      The tie becomes a graded assertion: drawn ⇒ clean, cut ⇒ a finding,
      the same falsifiable shape `islands` gives the island count.

    The key may name an entry declared earlier or later in the array (the
    relation is symmetric, so write it on whichever entry reads more
    naturally; writing it on both is redundant but legal and still declares
    one tie). It is **transitive**: declaring `B: same_net_as A` and
    `C: same_net_as A` asserts A, B and C are all one net, so a drawn B–C
    short is expected too. Every *other* pair is unaffected — a third
    declared name landing on the same conductor still reports
    `erc.supply_short` against each member of the group. `null` means "no
    tie declared", identical to omitting the key; a value that is not the
    name of a declared `nets[]` entry (a typo, or the entry's own name) is
    a spec error rather than a silent no-op. The report states each group's
    island count and which members share an island in `same_net_groups` —
    see "The islands a tie group falls into" below.
  - `roles` (array of `stackup` role names, optional, default absent,
    issue #2510) — the roles this net **owns outright**: the caller's
    assertion that every conductor shape drawn on each named role is meant
    to be part of this net (a dedicated supply-strap metal, a rail-only
    layer). Declaring it turns on the **unlabelled remainder** measurement
    for this net — the conductor on those roles reachable from *no* label,
    reported as `nets[].unlabelled_islands` / `unlabelled_area_um2` /
    `unlabelled_bbox` — which is what catches a severed single-label rail
    that `erc.unconnected_net` cannot see (see "`erc.unconnected_net` counts
    labelled islands, not conductor islands" below). Since issue #2524 a
    non-zero remainder is also a **finding**
    (`erc.unlabelled_conductor`), so declaring this key is a graded
    assertion, not merely a reporting switch. Only `stackup` roles are
    accepted (a `vias` role, an unknown name, or a repeated name is a spec
    error); `null` or `[]` is the undeclared form, identical to omitting the
    key. **Declare a role only if the ownership claim is true of your
    stream** — every unlabelled shape on an owned role is counted,
    including unrelated nets and fill; where the role legitimately carries
    some, declare it away with `unlabelled_allowed_boxes` below rather than
    leaving the role unowned and unmeasured (see below).
  - `unlabelled_allowed_boxes` (array of `[left, bottom, right, top]`
    micrometre boxes, optional, default absent, issue #2524) — the regions
    on this net's owned `roles` where unlabelled conductor is *expected*:
    dummy/fill, a deliberately floating shield, a seal-ring fragment. The
    declared carve-out that makes `erc.unlabelled_conductor` safe to gate
    on — structurally the `devices[]` carve-out (see "Device bodies are not
    wires" above) applied one level up, with what it actually removed
    echoed in `provenance.net_exclusions` so a reviewer can audit it. Takes
    the same literal-geometry shape as `ties[].tap_boxes`/`well_boxes`, and
    the same validation (a malformed or inverted box is a spec error, never
    a silent no-op). Exclusion is per **island**, not per area: an
    unlabelled island survives unless *all* of its geometry on the owned
    roles falls inside the declared boxes, so a fill declaration that
    happens to overlap a real severed orphan cannot silence it. The three
    `unlabelled_*` report values stay the **raw** measurement — a carve-out
    narrows what gates, never what was measured. Requires a non-empty
    `roles` on the same entry (there is otherwise no remainder for it to
    narrow, and the declaration would read as honoured while doing
    nothing); `null` or `[]` is the undeclared form.
  - `expected_conductor_boxes` (optional) declares where this net must have
    reachable conductor. It claims no ownership of the layer, so it works on
    a shared routing layer. For example, this net entry checks a 20 µm by
    2 µm strap on the stackup role named `wire`.

    ```json
    {"name": "P", "kind": "supply", "expected_conductor_boxes": {"wire": [[0, 0, 20, 2]]}}
    ```

    Give one or more stackup role names, each with a non-empty array of
    `[left, bottom, right, top]` boxes in micrometres in the selected top
    cell's coordinate system. Each box must have positive width and height
    after rounding to the layout grid. ERC merges boxes per role and echoes
    the declaration in the report's `nets[]` entry. Use this option with a
    label-resolved net (not `extractor_global`).

    The same entry may also declare `roles` (issue #11904), for example for
    a supply strap on a dedicated layer that must be complete and must also
    have no orphaned pieces. The two checks are graded independently: the
    footprint produces `erc.missing_conductor` and
    `erc.unreachable_conductor`, `roles` produces `erc.unlabelled_conductor`,
    and neither suppresses the other, so one severed fragment can be reported
    by both. `unlabelled_allowed_boxes` and
    `unlabelled_allow_device_connected` still need a non-empty `roles`, and
    they narrow only `erc.unlabelled_conductor`, never the footprint
    findings.
  - `unlabelled_allow_device_connected` (boolean, optional, default `false`,
    issue #4374) — when `true`, unlabelled clusters on the owned `roles`
    that drive a gate (`kind: "device_connected"`, e.g. an internal signal
    net named by no pin) do not gate `erc.unlabelled_conductor`;
    `floating` clusters (stray supply fragments, dead metal) still do. The
    excused clusters count in `nets[].unlabelled_allowed_islands` and are
    echoed in `provenance.net_exclusions` (`allow_device_connected: true`,
    `excluded_device_connected_islands`); the raw `unlabelled_*` values stay
    raw. "Drives a gate" means the cluster has geometry on the gate role
    (`stackup[0]`): the ERC connectivity graph registers no extracted
    devices (`devices[]` only cuts device bodies out of conductors), so it
    needs no `devices[]` and works identically with it omitted. Requires a
    non-empty `roles` on the same entry; a non-boolean is a spec error.
    Composes with `unlabelled_allowed_boxes` (a cluster excused by either
    is excused).
  - Omitted entirely -> `erc.unconnected_net`/`erc.multiply_driven_net`/
    `erc.supply_short`/`erc.expected_short_missing`/
    `erc.unlabelled_conductor`/`erc.missing_conductor`/`erc.unreachable_conductor`
    are never computed.

  **A `"supply"` (or signal) connectivity spec must declare every metal
  layer the design's real PDN straps use.** The worked `stackup`/`vias`
  example above stops at `met2`/`via1` for brevity; a real digital block's
  power straps usually do not. Straps live one or more metal layers above
  the row rails, and `nets[]` connectivity is computed only through the
  stackup roles and vias the spec declares — so a `VPWR`/`VSS` net whose
  upper-metal straps are missing from the spec is, as far as this check can
  see, several electrically separate shapes, each reported as its own
  `erc.unconnected_net` island. That is a false positive on a correctly
  strapped design, and it is not hypothetical: an `li1`..`met3` supply spec
  auditing three layouts whose rails were correctly joined by `met4`/`met5`
  straps reported **7**, **15** and **26** islands respectively (issue
  #1985's audit evidence) — every one an artifact of the spec, not the
  layout. When speccing a supply net, extend the stack to the top strap
  layer and bridge each consecutive pair, e.g. for a sky130 block strapped
  on `met4`/`met5`:

  ```json
  { "name": "met3", "layer": "70/20" },
  { "name": "met4", "layer": "71/20" },
  { "name": "met5", "layer": "72/20" }
  ```

  ```json
  { "name": "via2", "layer": "69/44", "between": ["met2", "met3"] },
  { "name": "via3", "layer": "70/44", "between": ["met3", "met4"] },
  { "name": "via4", "layer": "71/44", "between": ["met4", "met5"] }
  ```

  (appended to the worked example's `stackup`/`vias` above). A spec layer
  the layout never draws is not an error (see the convention note above),
  so erring toward the full stack costs nothing on a small block — the
  reverse omission silently disconnects exactly the straps that make the
  grid correct.

- `ties` (optional array, default `[]`, issue #861) — substrate/well tie
  declarations for the `erc.missing_tie` check:
  - `name` (string, optional, defaults to `"tie<index>"`) — echoed in each
    finding's `layer` field.
  - `well_layer` (string `"<layer>/<datatype>"` **or `null`**, required) —
    the well/tub diffusion layer; each of its physically distinct (merged)
    shapes is checked independently. `null` (issue #2255) declares that
    this block draws **no** well/tub layer for this tie at all — the
    native-substrate case. Supply a region source: `well_boxes` to name
    its coordinates, `well_complement_of` to derive it from drawn layers, or
    both for the boxes minus those layers. The key itself is always required:
    the absence of a drawn well must be declared, never inferred from an
    omitted key. A
    non-`null` value that draws **no geometry at all** in the stream (a
    typo'd layer/datatype, a PDK whose tub layer number changed, a GDS
    written without the tub layer) is not an error — same convention as
    every other spec layer — but the resulting tie is recorded as skipped
    work rather than a clean pass (`empty_well_region`, issue #2377; see
    "A well layer with no geometry at all" below).
  - `well_complement_of` (optional `"<layer>/<datatype>"` string or non-empty
    array of them, issue #3750) — the substrate half of a tie for a process
    whose bulk has no drawn well/tub shape (a p-type bulk with n-wells on a
    separate layer): the tie's region is the top-cell extent **minus** the
    merged union of the named layers, derived from the stream, so it follows
    the layout instead of going stale like a `well_boxes` list. The extent is
    the selected top cell's own bounding box, so a cell checked on its own
    can gain a substrate strip its parent does not have — see "A row
    boundary that clips the substrate complement" below. Valid **only**
    with `well_layer: null` (beside a drawn `well_layer` it is a spec error).
    Graded like `well_boxes`: listed in `erc_coverage.checked_by_well_assertion`,
    and, when used without `well_boxes`, skipped as
    `degenerate_well_assertion` when the named layers draw nothing (the
    "substrate" would be the whole die) or cover the whole die (nothing left
    to check). Used alone it emits no `well_assertion_coverage` entry, as the
    region cannot go stale. Additive: no `schema_version` bump.
    With `well_boxes` too (issue #10379), the region is the union of the
    boxes **minus** the union of these layers — see "Asserted boxes minus
    drawn layers" below.
  - `well_boxes` (optional array of `[left, bottom, right, top]` micrometre
    boxes, default `[]`, issue #2255) — a caller **assertion** of the
    substrate region this tie covers, for a block that draws no well/tub
    layer to name. A null `well_layer` accepts nonempty `well_boxes`,
    `well_complement_of`, or both (the boxes minus those layers). An entry
    with neither source, or either source alongside a drawn `well_layer`, is
    invalid.
    Use `tap_boxes` to narrow a drawn well’s taps and `well_requires_boxes` /
    `well_excludes_boxes` to select its shapes. A substrate assertion has its own
    coverage classification (`erc_coverage.checked_by_well_assertion`,
    separate from `tap_boxes`' `checked_by_assertion`) and carries its own
    falsifiability test: an asserted region indistinguishable from the whole
    top-cell extent is recorded as skipped work, never accepted as evidence
    (see "A block with no drawn well at all" below). Each box's
    `left`/`bottom`/`right`/`top` must satisfy `left < right` and
    `bottom < top`.
  - `isolation_boxes` (optional array of `[left, bottom, right, top]`
    micrometre boxes, default `[]`, issue #5343) — a caller **assertion**
    that substrate tap sites inside a box belong to that box's own isolated
    body (deep n-well / isolated p-well), for a family whose deck does not
    declare the isolation layer. Same shape and validation as `tap_boxes` /
    `well_boxes`; overlapping boxes merge into one body. It applies to every
    substrate tie's taps, not just this entry's, and has no effect on a tie
    naming a drawn `well_layer`. Graded `checked_by_assertion` and echoed in
    `provenance.isolation_assertions`.
  - `well_requires` / `well_excludes` (optional arrays of
    `"<layer>/<datatype>"`, default `[]`, issue #2339) — the **well-side
    class selectors**, for a drawn `well_layer` that carries two
    differently-biased well classes (device-body wells on one rail, a
    vertical bipolar's base tub on the other). Each merged shape of
    `well_layer` is kept only when it interacts with geometry on every
    `well_requires` layer and with none of the `well_excludes` layers, so a
    PDK device marker over one class selects it and a second, complementary
    entry (the same marker under `well_excludes`) selects the rest — each
    with its own `net`. Unlike `tap_requires`, which intersects layers into
    the tap, this **selects whole drawn shapes** rather than intersecting
    the layer: the unit `erc.missing_tie` checks is the well the layout
    actually draws, so a marker covering only part of a tub cannot push
    that tub's real tap outside the graded region (see "One well layer, two
    bias classes" below). Valid only with a drawn `well_layer` — an
    asserted substrate region (`well_layer: null` + `well_boxes`) already
    names exactly the region it claims, box by box. Drawn-geometry
    narrowing, not caller assertion, so there is no new coverage list; held
    to the same falsifiability test every narrowing form here is: a
    declared selection that keeps *every* drawn shape, or none of them, is
    recorded as skipped work (`degenerate_well_selection`).
  - `well_requires_boxes` / `well_excludes_boxes` (optional arrays of
    `[left, bottom, right, top]` micrometre boxes, default `[]`, issue #2540)
    — the same well-side class selection, expressed in **literal geometry**
    instead of a marker layer, for a two-class tub the PDK draws no layer to
    separate. Each merged shape of `well_layer` is kept only when it interacts
    with the **union** of `well_requires_boxes` (when that list is non-empty)
    and with **none** of the `well_excludes_boxes` union — note the union: a
    box list is one region named in pieces, unlike `well_requires`, where each
    *layer* is a separate condition. The well-side counterpart of `tap_boxes`,
    and there for the same reason: the marker form needs a PDK layer that
    distinguishes the classes, and a single-tub PDK with no per-class marker
    draws none (see "A two-class tub with no marker layer to separate them"
    below). Composes with `well_requires`/`well_excludes` — all four narrow the
    same selection — and requires a drawn `well_layer` exactly as they do.
    Because *which shapes belong to this entry* then rests on the caller's
    word, a tie graded through one is additionally named in
    `erc_coverage.checked_by_well_assertion`; the well itself is still drawn
    geometry, still measured, and each selected shape is still independently
    graded. Same falsifiability test, same reason token: a selection keeping
    every drawn shape, or none of them (including boxes matching no shape at
    all), is recorded as skipped work (`degenerate_well_selection`).
  - `well_requires_cells` / `well_excludes_cells` (optional arrays of cell
    names, default `[]`, issue #4373) — the same well-side class selection,
    named by the **cell** a well is drawn in instead of by coordinates, for a
    hierarchical block that places one cell many times (rotated, mirrored or
    arrayed) with only some placements on another supply. A merged shape of
    `well_layer` is kept when it interacts with the union of `well_layer`
    geometry drawn **directly** in instances of the `well_requires_cells`
    cells and with none of the `well_excludes_cells` geometry, evaluated in
    each instance's transformed frame, so no per-placement input goes stale.
    Whole drawn shapes are selected, as for the box and marker forms; it
    composes with the other four selectors and the degeneracy verdict
    (`degenerate_well_selection`) is measured on the combined result. A cell
    name absent from the layout is a spec error, not an empty selection.
    Limits: well geometry in a named cell's *child* cells belongs to the child
    and is not matched, and abutting wells of different classes merge into one
    shape before selection, so the selector cannot split it. The cell name
    comes from the stream hierarchy, not asserted coordinates, so (like the
    marker form) a tie selected this way is **not** listed in
    `erc_coverage.checked_by_well_assertion`.
  - `tap_layer` (string, `"<layer>/<datatype>"`, required) — the tap
    (substrate/well contact) layer expected inside each well shape.
  - `tap_requires` (optional array of `"<layer>/<datatype>"`, default
    `[]`, issue #2169) — further layers intersected into the tap, so the
    tap this check looks for is the **boolean** a real PDK draws rather
    than one raw layer: `{"tap_layer": "22/0", "tap_requires": ["32/0"]}`
    is `Comp ∩ Nplus`. Without it, no single-layer value can name a real
    tap — an implant layer alone is not a conductor, and a
    diffusion/contact layer alone also matches every source/drain contact
    in the same well (see "Well/tap connectivity" below for why that
    matters). Same "second plain layer field, intersected at use time"
    shape as `stackup[0].active_layer`, generalised to a list; omitted ->
    `tap_layer` alone, unchanged.
  - `tap_excludes` (optional array of `"<layer>/<datatype>"`, default
    `[]`, issue #4194) — layers *subtracted* from the tap, the mirror of
    `tap_requires`, for a tap defined by the **absence** of a marker. On a
    process whose standard cells draw no n+ implant (n+ is the default
    doping), an n-well tap is "active inside NWell with no p+ implant over
    it": `{"tap_layer": "<active>", "tap_requires": ["<nwell-ish>"],
    "tap_excludes": ["<pplus>"]}`. Composes with `tap_requires` and
    `tap_boxes`; the result is layer-derived, so a non-degenerate tie is
    graded `checked` on the drawn geometry. If the narrowing removes nothing
    and tap sites remain, a tie without `tap_is_dedicated: true` can be
    skipped as `degenerate_tap_declaration`. A checked tie with the assertion
    remains eligible for `erc_coverage.tap_class_coverage`.
  - `tap_is_dedicated` (optional boolean, default `false`, issue #2199) —
    assert that `tap_layer` already names a **tap-only** layer (sky130's
    own `tap`, a PDK tub-contact marker), so there is nothing for
    `tap_requires` to narrow. This changes no geometry; it is the
    declaration that keeps such a tie graded as *checked* work instead of
    the skipped-degenerate classification a bare `tap_layer` otherwise
    gets (see "Well/tap connectivity" below). The assertion is appropriate
    when **every** tap the layer draws inside each checked well region is
    of the class intended for that tie: `erc.missing_tie` passes a well as
    soon as *any* `tap_layer` polygon in it reaches `net`, whatever sits
    under that polygon. A layer the PDK shares between two tap classes
    (one implant per class) is tap-only but not single-class, so a
    foreign-class tap can satisfy it; such a layer needs `tap_requires`
    naming its class's implant, which this key alone does not narrow (see
    "A shared tap layer, two tap classes" below). Anything but a JSON boolean
    is an error rather than a coercion — a truthy `"false"` string quietly
    asserting the opposite of what it reads is the exact silent-pass shape
    this key exists to close. For a checked tie that relies on this
    assertion, `erc_coverage.tap_class_coverage` records evidence of a
    foreign class, distinct class markers, or distinct declared nets in
    each well (see "A dedicated tap layer shared by two tap classes" below).
  - `tap_boxes` (optional array of `[left, bottom, right, top]` micrometre
    boxes, default `[]`, issue #2234) — a caller **assertion** of exactly
    where the tap geometry is, intersected into `tap_layer` (composes with
    `tap_requires`, which narrows the same region). Unlike `tap_requires`/
    `tap_is_dedicated`, this needs no PDK marker layer to exist at all —
    the escape hatch for a stream whose taps are genuinely drawn but carry
    no distinguishing implant/marker layer at all (see "A tie with no
    distinguishing marker layer at all" below). Graded under its own
    coverage classification (`erc_coverage.checked_by_assertion`) rather
    than folded into an ordinary geometrically-derived pass, and held to
    the same degenerate/falsifiability test as every other narrowing form
    (see "A degenerate tie is reported as skipped, not as a pass" below):
    an assertion that removes nothing from the drawn `tap_layer` inside the
    well is exactly as degenerate as an omitted `tap_requires`. Each box's
    `left`/`bottom`/`right`/`top` must satisfy `left < right` and
    `bottom < top`.
  - `connect_to` (string, required) — the `stackup` role name the tap is
    wired up to (e.g. `"li1"`) — must name an entry in `stackup`. For a
    tie with no `through`, the join is plan-view overlap, so the role's
    conductor region must actually reach the tap sites: a `connect_to`
    whose role never interacts with any of this tie's tap sites anywhere
    in the stream is skipped as `degenerate_connect_target` (issue #7419)
    — the tie cannot pass by construction, and the skip says so without
    hiding the per-well findings. Check the stackup declares the conductor
    path the PDK uses (e.g. LISD for ASAP7, where a tap reaches M1 only
    through SDT -> LISD -> V0); a genuinely untied block can legitimately
    carry both the skip and the findings, so the skip alone is not a
    verdict of "untied".
    The skipped record names the missing physical contact in `missing`.
    A tap qualifier that removes no geometry retains the primary reason
    `degenerate_tap_declaration`. On the ASAP7 tap cell, that reason applies
    to both M1 and LISD when layer 12/0 covers the entire well. Only the M1
    record lists `"tap-site contact with connect_to 'M1'"`.
     When the rail does not cross the tap, name the conductor that lands on
     the cut instead and add `through`: see "A tap that reaches the rail
     through two cuts" below for the ASAP7 `connect_to: "LISD"` form.
  - `through` (optional string) names a `vias[]` entry whose `between`
    includes `connect_to`. For example, a tie with `"connect_to": "met1"`
    and `"through": "cont"` reaches Metal1 only through a drawn `cont` cut
    overlapping both the tap and Metal1. Metal1 may cross the diffusion
    elsewhere without joining it. With no such cut the tap is electrically
    untied. Omitting `through` connects this tie to overlapping `connect_to`
    geometry directly — the right form when the role genuinely touches the
    tap layer itself, as for a tap already narrowed to its contact. A cut
    that joins the tap to a local interconnect rather than to a metal is the
    same form with the interconnect as `connect_to` ("A tap that reaches the
    rail through two cuts" below).
  - **A diffusion tap that reaches `connect_to` through a cut must declare
    `through`** (issue #10103). Every `ties[]` entry is graded on one shared
    tie extraction ("Well/tap connectivity" below), so an omitted `through`
    can silence *other* entries, not only mis-grade this one. With no
    `through`, the overlap join welds a `connect_to` conductor that crosses
    the tap's diffusion — with no contact — into this entry's declared-net
    cluster. Another entry is then satisfied through that weld: when it
    declares a net the weld has joined (typically this entry's own `net`)
    and one of its wells has tap sites only as contacts on the crossing
    conductor, that well passes `erc.missing_tie` although no cut joins its
    tap to the declared net — **even when that entry declares `through`**,
    because its contact-qualified join is read off the same welded graph. A
    deleted tap contact is therefore not reported, and nothing says so: the
    entry is listed in `erc_coverage.checked`, `skipped` and `inapplicable`
    stay empty, and `erc_status` reads `clean`. The report does not
    currently disclose this condition. Declare `through` on **every** such
    entry — the weld comes from the one that omits it, and a sibling's own
    `through` does not protect it — each naming a declared `vias[]` entry
    whose `between` includes that entry's `connect_to`. For a `poly`/`met1`
    stackup (`5/0` gate, `8/0` metal) where `1/0` is diffusion, `14/0` the
    implant marking a substrate tap, `6/0` the contact and `31/0` the well:

    ```json
    "vias": [{"name": "cont", "layer": "6/0", "between": ["poly", "met1"]}],
    "ties": [
      {"name": "psub_vss", "well_layer": null, "well_complement_of": ["31/0"],
       "tap_layer": "1/0", "tap_requires": ["14/0"], "connect_to": "met1",
       "through": "cont", "net": "VSS"},
      {"name": "nwell_vdd", "well_layer": "31/0", "tap_layer": "1/0",
       "tap_requires": ["6/0"], "connect_to": "met1",
       "through": "cont", "net": "VDD"}
    ]
    ```

    Both entries reach `met1` only through a drawn `cont` cut, so a metal
    strip crossing either tap's diffusion welds nothing.
  - `net` (string, required) — the net name (matched the same way as
    `nets[].name` above) the tap must ultimately reach. **One net per
    entry**: anything but a string — the natural spelling of "any of these
    nets", `"net": ["VA", "VB"]`, as well as a number, `null` or an object —
    is a spec error naming `ties[i].net` (issue #9357), for `--validate-spec`
    and for a run alike. Before that issue such a value was stringified and
    the run searched for a label literally named `"['VA', 'VB']"`, reporting
    `erc.missing_tie` on every well. A second bias class on one layer is a
    second `ties[]` entry with its own selectors (see "One well layer, two
    bias classes").
  - `anchor` (optional object, issue #9067) — names the tie's `net` by a
    **conductor** instead of by label text, for a bias net no text in the
    stream names: `{"role": "<stackup name>", "box": [left, bottom, right,
    top]}` asserts that the `role` conductor overlapping `box` *is* `net`.
    The anchor takes precedence over labels for this tie only, and `net`
    stays the name on the finding. Graded
    `erc_coverage.checked_by_assertion`, like `tap_boxes`. A box overlapping
    no conductor of `role`, or conductors of more than one net, is a spec
    error at run time, never a pass; an unknown `role` (a `vias[]` name is
    not a stackup role), a malformed box, and an unknown key inside
    `anchor` are rejected at spec validation. Omitted/`null` -> label
    lookup, byte-identical. Additive: no `schema_version` bump. See "A bias
    net no label names" below.
  - Omitted entirely -> `erc.missing_tie` is never computed.
- `common_native_substrate` (optional boolean, default `false`) — set to
  `true` to assert that substrate taps outside drawn wells reach the same
  native body, `vsubs`. Use this when the deck cannot establish substrate
  isolation and the layout has a common substrate. The pass requires
  qualifying drawn taps. A drawn well still owns its taps. A deck with an
  isolation layer uses its measured islands. Declaring both a common native
  substrate and any non-empty `ties[].isolation_boxes` is a spec error.
- `ties_disclosure` (optional object, default `null`, issue #2234) — a
  top-level statement that this run declares no tap, and why:
  - `reason` (string, required, non-empty) — free-text explanation, e.g.
    `"no implant layers are drawn on this stream"`.
  - `kind` (optional string, default `"unexpressible"`, issue #2247) —
    *which* obstacle is being disclosed. Exactly two values are accepted;
    anything else (including a near-miss like `"tool-limitation"`) is a spec
    error rather than a silent fallback to the default, because a typo that
    quietly downgraded one disclosure to the other would misdirect the
    reader of the report of record:
    - `"unexpressible"` — there is no tap to name: no narrowing marker, no
      dedicated tap layer, no nameable tap geometry. Cleared by drawing
      something. Records `"ties_disclosed_unexpressible"`.
    - `"tool_limitation"` — the tap *is* expressible, but the `klt` build
      this evidence has to be produced on cannot grade a declared tie
      safely. The reported instance is issue #2169: on a build whose tie
      extraction is not isolated from the primary connectivity graph, a
      correct `ties[]` declaration produces a false `erc.supply_short` on
      any routed design, so the honest thing a release-pinned flow can do is
      declare no tie and say why. Cleared by a different *build*, not by a
      redrawn layout. Records `"ties_disclosed_tool_limitation"`.
  - `undeclared_classes` (optional array of non-empty strings, issue #2541)
    — the caller's own names for the tie classes this spec does *not*
    declare (e.g. `["p_substrate"]`). Each one becomes a separate
    `erc_coverage.inapplicable` entry, `erc.missing_tie:["<name>"]`,
    carrying whichever reason token `kind` selects — **whether or not
    `ties` is empty**. That is what makes the disclosure reachable for a
    *partial* declaration: a spec that declares the one well class it can
    express and honestly cannot express the other. Present-but-empty, a
    non-string/blank entry, and a duplicate are all spec errors; so is a
    name a `ties[]` entry already declares, since the same class cannot be
    both checked work and a disclosed non-declaration. Omitted → no named
    entries, and every pre-#2541 spec's report is byte-identical.
  - Changes no geometry and no finding. What it changes is the
    `erc_coverage.inapplicable` reason recorded for the undeclared
    `erc.missing_tie` work when `ties` is empty (one of the two tokens
    above, instead of `"no_ties_declared"`), plus one entry per
    `undeclared_classes` name — so a consumer (`klt signoff`'s
    T1 item 11, `docs/design-evidence-tiers.md`) can distinguish a
    considered, disclosed omission from "nobody declared ties at all", which
    previously rendered identically, *and* can tell the two disclosed
    obstacles apart.
  - **Neither kind is verified by this run, and neither can be.** A
    disclosure is the caller's word about their own stream or their own
    toolchain — which is exactly why it never moves a finding and why item
    11 stays unmet on both. What the report does pin down is the build that
    produced it: `provenance.klt_version`, so a reader can check for
    themselves whether a disclosed tool limitation applies to the run in
    front of them.
  - Echoed verbatim as the top-level `ties_disclosure` field, carrying
    `kind`/`undeclared_classes` only when the spec itself declared them (so
    a pre-#2247 / pre-#2541 spec's report is byte-identical); `null` when
    omitted. The echo is prose for a human reader — the machine-readable
    channel is `erc_coverage`, which is why the classes are named there too.
- `devices` (optional array, default `[]`, issue #2183) — where a drawn
  **device body** sits on an already-declared conductor role, so the
  connectivity model stops reading it as a wire (see "Device bodies are
  not wires" below for what goes wrong without it):
  - `name` (string, optional, defaults to `"device<index>"`) — echoed in
    `provenance.devices`; must be unique within the array.
  - `body_layer` (string, `"<layer>/<datatype>"`, required) — the PDK's
    own device-body **marker** layer: gf180mcu's `Resistor`/`RES_MK`/`SAB`
    for a poly resistor, `CAP_MK`/`MIM_L_MK`/`FuseTop` for a MiM cap — the
    same markers the curated decks already use for device recognition and
    `klt extract` already consults. A `body_layer` absent from the given
    layout is not an error (matching `stackup`/`vias`' own convention); it
    subtracts nothing and reports `body_area_um2: 0.0`. A `body_layer`
    that *is* drawn here but does not overlap its declared `on` role
    reports the same `0.0` — that field is the intersection with the role,
    not the marker's own area (issue #2226) — plus a one-line warning on
    stderr, since that combination is a spec bug rather than an unused
    layer.
  - `on` (string, required) — which declared role that body's geometry is
    drawn on: either a `stackup` `name` (a poly resistor body, a fuse, a
    capacitor plate) **or** a `vias` `name` (a MiM/MOM cap whose whole
    plate-to-plate bridge between two declared metal roles *is* the via
    role's own geometry). That role's conductor region is registered with
    this entry's region subtracted; two entries sharing one `on` are
    unioned, not last-one-wins.
  - Omitted entirely -> no carve-out at all, i.e. the pre-#2183 behaviour
    (`gates[]`, the antenna verdicts, and every finding are unchanged).
  - An explicit entry always wins over a `--deck`-detected carve-out for the
    same role (issue #2204) — see "Deck-driven device-marker auto-detection"
    below.

## Connectivity model

Connectivity is traced with `klayout.db.LayoutToNetlist`, used purely for
wire/via connectivity — no device *extraction* is registered, unlike `klt
extract`'s deck-based extraction. This is the same API `extract.py`'s own
metal/via connectivity graph and `klt power`'s resistive-network extraction
already use, scoped down to only the layers this spec declares (`stackup`
and `vias`).

**That makes a drawn device body indistinguishable from a wire unless you
say where it is** — see "Device bodies are not wires (`devices[]`)" below
for the consequence (a false `erc.supply_short` on any rail-to-rail device
string) and for the `devices[]` declaration that fixes it.

`gates[]`, every antenna ratio derived from it, and the `nets[]`-driven
findings (`erc.unconnected_net` / `erc.multiply_driven_net` /
`erc.supply_short` / `erc.expected_short_missing` /
`erc.unlabelled_conductor`) all come from that one
graph. Since issue #2169 the
`ties[]` declarations are **not** part of it — see "Well/tap connectivity"
below.

### Layers this stream draws that the spec never declared (issue #2389)

`erc_coverage.layers_in_stream_without_declaration` (array\<string\>, each
`"<layer>/<datatype>"`, sorted by `(layer, datatype)`) names the layers this
layout actually **draws** that the spec declares **nowhere**. It is the
inverse-direction counterpart of `klt drc`'s
`coverage.layers_in_stream_without_rules` (`docs/cli/drc.md`), and the same
plain set difference.

**Why it exists.** Everything above this section scopes the connectivity
graph down to the declared roles, and the sentence in "Spec file" above —
"a `stackup`/`vias` entry naming a layer absent from the given layout is not
itself an error" — says the *spec-has-more* direction is harmless. The
*layout-has-more* direction was, until this field, invisible. That matters
because an ERC supply spec is a committed, long-lived artifact
(`docs/design-evidence-tiers.md` item 11) graded against a layout that gets
re-routed under it:

1. The spec is written against a stream drawing levels A..C and correctly
   declares A..C.
2. The layout is re-routed and now also draws level D.
3. The committed spec still declares A..C and still produces a report.

A rail that *moved* onto D reports loudly, as extra `erc.unconnected_net`
islands — that is the right failure and it already worked. A rail that
merely *gained* routing on D while staying connected through A..C produces a
clean report whose connectivity model is narrower than the layout, and
before this field nothing in the envelope recorded that. A consumer writing
an item-11 flow otherwise had to hand-roll a `klayout.db` pre-flight beside
`klt erc` purely to diff "layers drawn" against "layers declared".

**Reported, never graded.** Exactly the posture `klt drc`'s coverage block
already takes: a non-empty list never changes `status`/`erc_status`, never
emits a finding, and is not an input to either roll-up. It is also not a
`skipped`/`inapplicable` work item — those grade *declared work*, this
describes the layers the declaration covered. An empty list means every drawn
layer is declared, matching `klt drc`'s own empty-means-full-coverage
convention.

**"Declared" means named anywhere in the spec**, not only as a conductor
role: a `stackup[].label_layer`, `stackup[0].active_layer`, a `ties[]`
`well_layer`/`tap_layer` and its
`tap_requires`/`well_requires`/`well_excludes` narrowing markers, and a
`devices[].body_layer` all count. A layer the spec explicitly names is not a
layer the spec never mentioned, and counting one would put a false positive
in the field of every fully-declared spec — a label layer is drawn on
essentially every real stream.

**Scope.** Only layers carrying at least one shape inside the analysed top
cell's own hierarchy count as drawn, so a layer drawn only in a sibling top
cell this run never looked at is not reported — the same scoping
`klt drc --top` applies to its own `coverage`.

**`--deck` narrows it to the routing stack.** Without a deck there is no
PDK-agnostic way to tell a conductor from an implant or a recognition
marker, so the unfiltered list is reported — implants, markers and wells
included. That is noisier, and still strictly more information than silence.
With `--deck <name>` the curated extraction deck already knows its own
`metals`/`vias` tables, so the list is narrowed to that deck's conducting
layers (`metals`, `vias`, `contact`, `active`, `poly`, plus the optional
distinct `tap`/`poly_interconnect` layers a family declares). `nwell` and
every marker/implant field are deliberately excluded: a well is a body
region, not routing. `provenance.deck` tells a reader which of the two
readings they have. Narrowing removes noise, not signal — an undeclared
metal level is still named under `--deck`.

### Known false-positive: diffusion/well continuity is not modeled (issue #2180)

**`erc.unconnected_net` can be a false positive for any declared net whose
real electrical continuity in silicon depends on diffusion/well material,
not just the declared `stackup`/`vias` conductors.** The graph above has no
well/substrate conductor in it at all — a well or tub region is never a
node in this graph, only `ties[]`'s own separate extraction ever looks at
one, and that extraction answers a narrower question ("is a tap present
and does it reach the declared net?", see "Well/tap connectivity" above)
than "does this well electrically merge two islands the primary graph sees
as disconnected?". It never does the latter, before or after #2169's fix.

The concrete failure shape: a guard-ring or n-well tap band strapped to a
device row's supply rail **through the well body itself** — not through a
metal jumper between the two tap sites — is genuinely one electrical node
in the fabricated part, but with no well conductor in the primary graph,
`klt erc` sees only the metal/via geometry each tap band happens to carry
and reports the net as two or more disconnected islands. A documented real
case: a guard-ring/n-well-tap-strapped supply net resolved to **3** separate
`erc.unconnected_net` islands under `klt erc`, on a layout whose independent
LVS run reported the identical net as **one**, zero-mismatch electrical
node. **Do not treat a multi-island `erc.unconnected_net` finding as a
confirmed design defect by itself** — cross-check against a real,
device-aware LVS run before acting on it (see also `docs/design-evidence-
tiers.md`'s item 11). The finding's `islands[]` array (issue #2194, see
"Locating the islands of a multi-island `erc.unconnected_net`" below) is
what makes that triage possible per island rather than per net: one
finding can cover a genuine floating-supply defect *and* a well-continuity
false positive on the same net, and only the per-island boxes let you tell
which is which. Once that triage has confirmed the islands are the
*intended* partition (or a verified well-continuity artifact the spec
cannot see), the entry can declare the count — `nets[].islands`, issue
#2400 — so the name grades against it instead of an implicit 1.

**Substrate continuity between supply nets (issues #4384, #5336, #5343).**
Two `kind: "supply"` nets that are one conductor through a shared p-substrate
(or well) are reported by `erc.supply_short` with `via: "substrate"` and a
`body` (`kind`, `id`, `ties`, and since issue #5745 `joins`), found by a
derived body-merge pass over the `ties[]` graph: only drawn, non-degenerate
tap geometry joins anything, and the pass only ever *adds* findings. Whether
it can be trusted depends on
isolation (deep n-well / isolated p-well), which is **decidable or
disclosed**: the substrate check is *evaluated* when isolation is derived
(the deck declares a `substrate_isolation` layer), asserted
(`ties[].isolation_boxes` or `common_native_substrate: true`), or provably absent; otherwise `erc_coverage.inapplicable` carries
`{"id": "erc.supply_short", "reason": "substrate_isolation_undecidable",
"missing": [...]}` and no pass is claimed. The earlier
`substrate_continuity_not_modelled` reason is retired.

The `body.joins` array names the geometry that performed the merge, so a
finding can be located without bisecting the asserted boxes: one
`{net, tie, bbox}` entry (bbox in database units, like the finding's own
`bbox`) per tap site that welded that `net` to this `body` through `tie` —
plus `well_box`, the 0-based index into that tie's `ties[].well_boxes`, when
the site came from an asserted region (lowest index when several boxes
overlap it). A tap that physically sits inside a *drawn* well taps that well,
not the substrate, so a substrate assertion (or complement) never claims
another tie's well taps — an asserted `well_boxes` region reaching over a
different net's drawn well cannot fabricate a merge (issue #5745). The same
holds for the tie's own connectivity (issue #9659): the diffusion inside a
drawn well never becomes a `well_boxes` assertion's tap conductor, so a
transistor's source/drain strip in that well cannot short its own two terminals
and weld the supplies together, and a severed supply drop is still reported as
`erc.missing_tie` rather than masked. The `well_boxes` and `well_complement_of`
spellings of the same substrate therefore grade alike. A `well_boxes` region
that covers no tap outside the drawn wells has no substrate tap to find, and is
reported as `erc.missing_tie`. A tap polygon that straddles a drawn well's edge
joins through its substrate-side part only, so its `bbox` in `body.joins` stops
at the well edge. An entry
also carries `declared_net` — the net its `tie` declares in `ties[].net` —
exactly when `net` is a different name (issue #9117): a tap of that tie
physically landed on another net's rail, such as a substrate tap drawn on the
other supply. That site is what welded the other net to the body, and it is
the one site the list used to leave out, so with many correct taps and one
wrong one `joins` named every innocent site and hid the fault. `declared_net`
appears only on such mismatched entries; a tap on its own tie's net is
reported exactly as before. When ties share tap layers, a tie declaring the
reached net owns only the sites where it actually connects that electrical
cluster to the same body. For example, a tie with `through` owns only sites
connected through a qualifying cut. A passing tie whose net is absent from
`nets[]` appears in body provenance and leaves the supply-short finding
unchanged. Which build graded a given report — and therefore whether it could
see this attribution at all — is recorded in `provenance.klt_version`.

| PDK family (`--deck`) | Isolation layer | Evaluated when | Otherwise disclosed because |
|---|---|---|---|
| gf180mcu | `DNWELL` 12/0 (deck `substrate_isolation`) | always; islands derived (`vsubs_iso<n>`). An island holding two or more disjoint `LVPWELL` 204/0 components is one body per well plus one for the rest of the island (#12617), so supplies tapping different wells are not shorted through it | — |
| sky130 | `dnwell` 64/18 (deck `substrate_isolation`, #5344) | always; a `dnwell` island counts only when an n-well ring closes it, otherwise it stays on shared `vsubs` | — |
| sg13g2 / sg13cmos5l | `nbulay` 32/0 (deck `substrate_isolation`, #5345) | always; an `nbulay` island counts only when an `nwell` (31/0) ring closes it (#5359), otherwise it stays on shared `vsubs` | — |
| asap7 | none | the spec declares isolation boxes or a common native substrate | the report identifies missing qualifying tap geometry or, when taps are present, missing isolation information |
| no `--deck` | unknown | the spec declares isolation boxes or a common native substrate | the family is unknown, so isolation cannot be measured |

In a gf180mcu `DNWELL` split into several bodies, a tap that only touches
an `LVPWELL` edge or corner stays on the remainder. When a tap crosses the
edge, the part inside the well must reach the declared conductor or a
qualifying `through` cut to tie that well. A cut can tie several wells
but cannot also tie that tap to the remainder. The parts of a crossing tap
do not conduct to each other: only metal joins two cuts on different parts,
so contacted pads on the remainder cannot short two wells. A separate tap
wholly on the remainder still ties it, even on the same rail. Abutting
`LVPWELL` shapes form one well, as in [extraction](extract.md#disjoint-isolated-wells-inside-one-island-issue-12617).

When the common-substrate assertion enables the check, the report records
`provenance.common_native_substrate: true` and includes
`erc.supply_short.substrate` in both `erc_coverage.checked` and
`erc_coverage.checked_by_assertion`. Omitted, null and empty
`ties[].isolation_boxes` supply no isolation assertion.

`ties[].isolation_boxes` bodies are reported as `isolation_box[l,b,r,t]` in
`provenance.substrate_bodies`, the measured effect of each assertion (bodies
produced; empty when the boxes cover no tap) is echoed in
`provenance.isolation_assertions`, and the substrate work is also listed in
`erc_coverage.checked_by_assertion`. Every `provenance.substrate_bodies[]`
entry — `vsubs`, `vsubs_iso<n>`, an `isolation_box[…]` body or a drawn well —
carries `ties`, naming every live (non-degenerate) tie whose own `net` reaches
that body through a tap, whether or not `nets[]` declares that net (issue
#9068); a tie whose net does not reach the body is not named, so `[]` marks a
body no tie's net reached. An undeclared tie net never becomes a supply: it
adds no `erc.supply_short` and no `provenance.substrate_declared_joins` entry,
and a substrate-path `erc.supply_short` keeps naming, as `body.ties`, only the
body's ties whose `net` is declared in `nets[]`. A declared
`nets[].same_net_as` pair suppresses the substrate-path `erc.supply_short` for
that pair, and `erc.expected_short_missing` is satisfied by a short on the
primary graph **or** through the substrate; a pair satisfied only through the
substrate is listed in `provenance.substrate_declared_joins` with
`via: "substrate"`. The `klt lvs` cross-check (`hints.short_nets`) still
applies.

**Isolation layers per deck (issue #5345).** The substrate-continuity
post-pass and `klt extract`/`klt lvs` split a body only for a layer the
extraction deck declares as `substrate_isolation`:

| Deck | `substrate_isolation` | Notes |
|---|---|---|
| `gf180mcu` | `DNWELL` (12/0) | |
| `sg13g2` | `nBuLay.drawing` (32/0) | counts only if an NWell (31/0) ring closes it (#5359); layer/datatype from the PDK's `layers_def.drc` / tech `.lyp`; taps are derived from `Activ` (`tap=None`) and the tie logic handles it |
| `sg13cmos5l` | `nBuLay.drawing` (32/0) | same as `sg13g2` |
| `sky130` | `dnwell` (64/18) | counts only if an `nwell` (64/20) ring closes it (#5344) |

**Ring closure (issues #5344, #5359).** sky130 (DNWELL) and the IHP decks
(nBuLay) set `substrate_isolation_needs_nwell_ring`: a drawn island isolates
its body only when an n-well ring closes its outline; an unclosed island stays
on the shared substrate, so a real short is still reported. gf180mcu's DNWELL
island is still treated as isolating whether or not a ring closes it. Layouts
that draw no isolation layer extract exactly as before.

**That cross-check is not automatically an independent confirmation,
either.** At least one widely used open-foundry LVS deck's connectivity
setup ends with a name-joining rule (e.g. `connect_implicit('*')`): two
physically disjoint supply islands that merely share a net *label* still
extract, compare, and report a clean match, even though nothing in the
drawn geometry actually ties them together. An LVS run built on a deck like
that does not independently verify this specific property — check what the
LVS deck's own connectivity setup actually does before trusting its "match"
verdict as proof that a `klt erc` multi-island finding is a false positive
rather than a real one. The same limitation applies when a `klt lvs` request explicitly
sets [`layout.join_same_named_nets`](lvs.md#implicit-connections-by-label).
The inline extractor follows drawn connections by default.

This is a documented modeling limitation, not a commitment to a fix
timeline: expressing "this well/tap geometry conducts, scoped only to its
declared taps" as a general net-merging conductor (reusing `ties[]`'s
`well_layer`/`tap_requires` declaration shape) is a larger, separate
follow-on — see #2180 for the option this section defers.

**Design spike ([#2192](https://github.com/2AMLogic/klayout-tools/issues/2192)):**
[`docs/design/erc-well-tap-connectivity-spike.md`](../design/erc-well-tap-connectivity-spike.md)
works through that option against reproducible synthetic layouts (same-well
taps, separate wells, substrate taps and an ordinary CMOS inverter). It
recommends **not** merging any well or substrate conductor into either
graph. One finding there matters for the cross-check above: a device-aware
extraction joins taps in one merged well, and substrate taps die-wide, so
LVS also "matches" a severed metal rail whose two halves both tap the same
well. The follow-up the note proposes is reporting only: it would tag each
multi-island finding's islands with the tapped wells they share, and leave
findings and verdicts unchanged. Until an implementation lands, the
limitation and LVS cross-check guidance in this section are the documented
behavior.

**The mirror-image case is "Device bodies are not wires" below**: this
section is *too little* declared connectivity (real continuity the stackup
cannot see, producing a false `erc.unconnected_net`); that one is *too
much* (declared geometry that is a device rather than a wire, producing a
false `erc.supply_short`).

### Well/tap connectivity (`ties[]`, issue #2169)

**Is my tie actually checked?** A `ties[]` entry whose tap region cannot
be told apart from an ordinary source/drain contact is *skipped*, not
passed: `erc.missing_tie:["<name>"]` appears in `erc_coverage.skipped`
(reason `degenerate_tap_declaration`), `erc_status` reads `clean_partial`,
and the text output prints an `erc_skipped:` block — but `erc_findings` is
empty and the exit status stays `0` by design. Gate on `erc_status`, not
the exit code. To make the declaration non-degenerate, affirm
`tap_is_dedicated`, narrow with `tap_requires`, or assert `tap_boxes`
(details below).

**A well tied to a non-supply net (issue #4223).** `ties[].net` is not
restricted to supply nets: it is the net the tap must be connected to, matched
against the layout's net labels. A PMOS whose well is deliberately tied to its
source/signal net is declared per well, by naming that net:

```json
"ties": [
  {"name": "pmos_in_well", "well_layer": "64/20", "tap_layer": "65/44",
   "connect_to": "li1", "net": "SRC"}
]
```

Declared as `"net": "VDD"` instead, the same layout reports
`erc.missing_tie` ("not connected to declared net 'VDD'"); declaring `SRC`
clears it with no finding left recorded. One entry per well class; use
`tap_boxes` to scope an entry to particular wells.

That matching is against the layout's **net labels**. A well class biased
at a net no text in the stream names cannot be declared this way at all —
it needs an `anchor` (issue #9067); see "A bias net no label names" below.

The `ties[]` entries are evaluated together in **one** additional
extraction, isolated from the primary stackup extraction: the same
`stackup`/`vias` graph, plus one extra conductor per tie — that tie's
**tap sites**, i.e. `tap_layer` intersected with every `tap_requires`
layer and then clipped to the well itself (a tap is by definition inside
the well it taps), wired up to the tie's `connect_to` role. The entries
share that one graph rather than each getting an extraction of its own, so
one entry's tap join is visible to every other entry: see `through` under
"Spec file" for how a through-less entry's overlap join can satisfy a
sibling's `erc.missing_tie`, and the caveat under "One well layer, two
bias classes" below.

Two properties follow, both deliberate:

- **A declared well is never itself a conductor.** It contributes only
  *where its taps are*, never across its plan-view extent, and two taps in
  the same well are not shorted to each other through it. Before #2169 the
  whole `well_layer` region was registered and self-connected, so a
  blanket well — one polygon spanning whole standard-cell rows — conducted
  to every shape that merely overlapped it in plan view. On a routed
  design that collapsed the layout into one or two electrical islands: a
  false `erc.supply_short` between VDD and VSS (via any ordinary CMOS
  output net with a contact in both wells), and a `gates[]` list collapsed
  to a single entry.
- **A `ties[]` declaration cannot affect anything but `erc.missing_tie`.**
  Because the primary graph above never sees the tie layers, `gates[]`,
  the antenna verdicts, and the `nets[]` findings are bit-identical
  whether `ties[]` is omitted, declared correctly, or declared with an
  over-broad `tap_layer`. A tie mis-declaration can therefore make the
  missing-tie answer wrong, but it can no longer silently invalidate the
  antenna half of the same report. `tests/test_erc.py` asserts this
  directly (`test_ties_never_alter_gates_or_net_findings`), together with
  the four-case table from issue #2169.

The cost of the isolation is one extra connectivity extraction, incurred
**only** when `ties[]` is non-empty; a spec without ties runs exactly one
extraction, as before.

**Still not modelled**: there is no device recognition and no layer
adjacency (z) rule here, so `tap_requires` (or `tap_is_dedicated`) is the
only way to say "this tap is a real tap". Express it — a single-layer
`tap_layer` naming a diffusion or contact layer will match every
source/drain contact inside the well, and those contacts are real
conductors, so `erc.missing_tie` will report the well as tied whenever any
of them happens to reach the declared supply.

For a native substrate without a drawn tub, set `well_layer: null` and
supply a region source. `well_complement_of` computes the top-cell extent
minus the union of the specified drawn layers (issue #3750). `well_boxes`
asserts a caller-supplied region (issue #2255). Supplying both subtracts the
layers from the boxes (issue #10379). See “A block with no drawn well at all”
for the coverage and skipped-work rules.

One drawn well layer holding two differently-biased well **classes** — a
device-body well beside a vertical bipolar's base tub, ordinary on any PDK
with a single n-tub layer — is likewise **no longer undeclarable** (issue
#2339): `well_requires`/`well_excludes` select which merged shapes of that
layer each `ties[]` entry is about, so each class is declared against its own
`net`. See "One well layer, two bias classes" below.

#### A degenerate tie is reported as skipped, not as a pass (issue #2199)

A caller cannot always express the narrowing. `tap_requires` needs the
PDK's real tap boolean to be *drawn in the layout* — on gf180mcu that is
`Comp ∩ Nplus` / `Comp ∩ Pplus`, and a stream that draws no implant layers
at all (common for generated/full-custom analog whose implants are derived
downstream) has no geometry for it to intersect. The only declarable form
is then the bare `tap_layer`, which is exactly the form the paragraph above
says not to write.

So `klt erc` says so in the report instead of quietly passing. A tie is
**degenerate** when all three hold:

- the spec did not affirm `tap_is_dedicated`;
- the declared narrowing removed *nothing* from the drawn `tap_layer`
  inside the well. Omitting `tap_requires` is the usual way to land here,
  but a `tap_requires` that happens to intersect the whole drawn layer in
  *this* stream (an implant drawn over every contact, not only the taps) is
  exactly as unfalsifiable, so the test is geometric rather than a check
  for the key's presence;
- the resulting tap region is non-empty. An empty one cannot produce a
  false pass — every well in it is reported as having no tap drawn, which
  is an honest finding.

Such a tie's `erc.missing_tie` work is recorded in `erc_coverage.skipped`
with reason `degenerate_tap_declaration` (the skip record's work identity
names the tie), instead of in `checked`. The connectivity roll-up then
reports `erc_status: "clean_partial"` rather than `"clean"`, so committed
evidence carries the caveat and
[`docs/design-evidence-tiers.md`](../design-evidence-tiers.md)'s item 11
— "zero `erc.missing_tie`" — can no longer be satisfied by a declaration
that never looked at a tap (`klt signoff` renders that as
`supply_spec_incomplete`, the same reason it gives a spec that declared no
`ties[]` at all).

**`erc_findings` is unchanged by this.** The same findings are emitted for
the same geometry as before, for degenerate and well-formed declarations
alike; what changed is that the envelope now states that the check could
not be performed instead of letting a clean verdict stand for it. To clear
the skip, narrow the tap with `tap_requires`, or affirm `tap_is_dedicated`
when the layer really is tap-only — and single-class in every well it
checks, which is not the same thing (see "A shared tap layer, two tap
classes" below).

#### A shared tap layer, two tap classes (`tap_is_dedicated` vs `tap_requires`, issue #10120)

`tap_is_dedicated` says the `tap_layer` is tap-only, so the whole layer is
taken as the tap and `erc.missing_tie` asks one question per well: does at
least one polygon of it in the well reach the declared `net`? Which implant
sits under that polygon is never asked. The assertion therefore holds only
when every tap the layer draws inside each checked well region is of the
class this tie is about. A PDK that draws **one** tap layer for both
classes and tells them apart by implant (one per class) meets "tap-only"
but can put a foreign-class tap inside a checked well. Without class
evidence and with only one reached net, `erc_coverage.tap_class_coverage`
is empty. The next section shows how a deck can identify the foreign tap
on this same geometry.

Take a PDK whose taps are one layer (`1/0`) marked per class by an implant
(`14/0` for class A, `15/0` for class B), a well on `31/0`, and a tie that
reaches `met1` through a `cont` cut (the `poly`/`met1` stackup of the
`through` example above). Draw a class-A well with **no** class-A tap in
it, and a class-B tap on `VSS` that **overlaps** the well — part of its
area lies inside the well, rather than merely touching its edge — with its
own `met1` landing and cut. Label a `VDD` rail elsewhere. Declared as the
class-A tie but pointed at the foreign tap's rail, the dedicated entry
passes:

```json
{"name": "nwell_vdd", "well_layer": "31/0", "tap_layer": "1/0",
 "connect_to": "met1", "through": "cont", "net": "VSS",
 "tap_is_dedicated": true}
```

The class-B polygon is `tap_layer` inside the well and it reaches `VSS`,
so the well is reported as tied — although nothing in it ties the well to
the rail its own class should reach. Re-declaring the same entry with
`"net": "VDD"` reports one finding. In this example there is no deck or
selector identifying the implant, so the rail change reveals the mismatch
and the coverage list is empty on both runs. Narrow the tap to the intended
class:

```json
{"name": "nwell_vdd", "well_layer": "31/0", "tap_layer": "1/0",
 "tap_requires": ["14/0"], "connect_to": "met1", "through": "cont",
 "net": "VDD"}
```

`tap_requires` intersects the class-A implant into the tap, so the class-B
polygon is no longer a tap site. The narrowing removed something, so the tie
is graded `checked`, never skipped as `degenerate_tap_declaration`. The same
layout, with each declaration pointed at each rail:

| Declaration | `net` | `erc.missing_tie` on the well |
| ----------- | ----- | ----------------------------- |
| `tap_is_dedicated: true` | `VSS` (the foreign tap's rail) | none; the tie is listed in `erc_coverage.checked`, `erc_status: clean` |
| `tap_is_dedicated: true` | `VDD` | one, "well/tub tap is not connected to declared net 'VDD'" |
| `tap_requires: ["14/0"]` | `VSS` | one, "well/tub region has no 'nwell_vdd' tap contact drawn inside it" |
| `tap_requires: ["14/0"]` | `VDD` | one, "well/tub region has no 'nwell_vdd' tap contact drawn inside it" |

The last row is the honest answer: no class-A tap is drawn. Draw the
missing class-A tap on `VDD` and the narrowed entry clears for `VDD` while
still reporting the foreign rail; the dedicated entry clears for either —
it cannot tell the two rails apart.

The overlap has to be positive-area. The derived tap region is clipped to
the well before the per-well check (`tap_sites = tap_region ∩ well`, see
"One well layer, two bias classes" below), so a foreign-class tap that
merely touches the well's edge leaves no tap site inside it and the well is
still reported.

#### A dedicated tap layer shared by two tap classes (`erc_coverage.tap_class_coverage`, issue #10122)

`tap_is_dedicated` says the `tap_layer` is *tap-only*. That is not the same
as *single-class*, and for a tie that rests on the key alone the assertion
is all the verdict has: `erc.missing_tie` passes a well as soon as *any*
polygon of the layer inside it reaches the declared `net`, without asking
what sits under that polygon. A PDK that draws **one** tap layer for both
tap classes and tells them apart by implant is tap-only but not
single-class. Take gf180mcu, whose taps are `Comp` marked per class by an
implant (`Nplus` for an Nwell tie, `Pplus` for a substrate tie). Draw one
Nwell holding **no** N+ tap, a P+ tap on `VSS` that *overlaps* the well —
part of its area lies inside it, rather than merely touching its edge —
with its own `Metal1` landing and cut, and a `VDD` rail elsewhere. Declared
as the Nwell tie but pointed at the foreign tap's rail, the dedicated entry
passes:

```json
{"name": "nwell_vdd", "well_layer": "21/0", "tap_layer": "22/0",
 "connect_to": "Metal1", "through": "Contact", "net": "VSS",
 "tap_is_dedicated": true}
```

The P+ polygon is `tap_layer` inside the well and it reaches `VSS`, so the
well is reported as tied — although nothing in it ties the well to the rail
its own class should reach. Re-declaring the entry with `"net": "VDD"`
reports one `erc.missing_tie`. Without class evidence this rail change
reveals the mismatch. With `--deck gf180mcu`, `erc_coverage.tap_class_coverage`
identifies the P+ tap as foreign on either rail, including the `VSS` run
that reports `erc_status: "clean"`.

**What the tool discloses.** `klt erc` cannot tell a foreign tap from an
intended one by looking at the tap layer — it is one layer — so it reports
what it *can* see, per checked well, in the additive, non-gating
`erc_coverage.tap_class_coverage` list. One entry per reason that holds,
each naming the tie (`id`, its `erc.missing_tie` work identity), the merged
well polygon (`well_bbox`) and the triggering evidence:

| `reason` | The well's own tap sites … | Evidence keys |
|---|---|---|
| `foreign_tap_class` | overlap the implant class the extraction deck says is foreign inside a well of this kind | `intended_tap_class`, `foreign_tap_class` |
| `distinct_tap_classes` | overlap two or more *known* tap classes | `tap_classes` |
| `distinct_nets` | reach labels for two or more declared `nets[]` entries, excluding `extractor_global` declarations and counting each `same_net_as` group once | `nets` |

A known class is named by where the tool learned it:
`{"source": "deck", "marker": "tap_pplus", "layers": ["31/0"]}`, or
`{"source": "spec", "marker": "tap_requires", "tie": "nwell_tied",
"layers": ["32/0"]}` for a spec selector.

**Where the class knowledge comes from.** This layout contains exactly one
observed tap class, so counting classes or nets alone cannot see the
defect: the well has a foreign tap and nothing else. What makes it visible
is being told which class the well *should* carry.

- *The extraction deck (`--deck`).* A deck that declares
  `tap_nplus`/`tap_pplus` (gf180mcu, sg13g2, sg13cmos5l) states the rule:
  n+ diffusion inside its `nwell` ties that well, and p+ outside every such
  well ties the substrate. So on a tie about the deck's own well layer, p+
  under a tap site is `foreign_tap_class` — an ordinary PMOS body, never a
  well tie — and on a substrate tie declared with `well_complement_of`
  naming that well layer the two swap. Run the layout above with
  `--deck gf180mcu` and both declarations disclose:

  ```json
  "tap_class_coverage": [
    {"id": "erc.missing_tie:[\"nwell_vdd\"]",
     "well_bbox": {"left": 0, "bottom": 0, "right": 6000, "top": 6000},
     "reason": "foreign_tap_class",
     "intended_tap_class": {"source": "deck", "marker": "tap_nplus",
                            "layers": ["32/0"]},
     "foreign_tap_class": {"source": "deck", "marker": "tap_pplus",
                           "layers": ["31/0"]}}
  ]
  ```

  The intended class need not be present anywhere — here no N+ tap is drawn
  at all — and the entry stands beside the `VDD` finding exactly as beside
  the `VSS` pass.
- *The spec's own selectors.* Every `ties[]` entry that narrows the **same**
  `tap_layer` tells the tool which layers mark a class there: its
  `tap_requires` set is one class (the conjunction of its layers), its
  `tap_excludes` set the class it keeps out (the union of its layers).
  The check uses these selectors even when a deck names only one implant.
  If the well contains both that implant and an independent spec marker,
  the disclosure names both. A `tap_excludes` union contributes evidence
  from the layers that overlap the well's tap sites. Selectors supported
  by the same observed marker set count once, including when a deck
  names the same marker.

**What is deliberately not inferred.** Nothing is read from an arbitrary
stream layer or from a tie's *name*. With no applicable deck and no
selector on the tap layer, a well whose only tap reaches one net yields no
entry however foreign that tap looks: the layout above, run without
`--deck`, reports `tap_class_coverage: []` on both rails. The `VSS`
declaration still reports `erc_status: "clean"`. Give the run the class
knowledge, or narrow the tie.

**Narrowing is the fix; the note is how you know to.** Add `tap_requires`
naming the intended class's implant (`"tap_requires": ["32/0"]`), or
`tap_excludes` naming the foreign one (`"tap_excludes": ["31/0"]`). The
foreign tap is then no longer a tap site: the same layout reports
`erc.missing_tie` — "well/tub region has no 'nwell_vdd' tap contact drawn
inside it" — on either rail, which is the honest answer, and the entry
disappears with the tie's reliance on the assertion. If the exclusion
layer is absent, the P+ site survives. With `tap_is_dedicated: true` the
tie stays checked and the deck still reports `foreign_tap_class`. Without
that assertion the ineffective narrowing yields `degenerate_tap_declaration`
in this example.

**The rest of the report is unchanged.** The list is reporting only, like
`well_selection_coverage`: no finding, no skip, no effect on `erc_status`
or `status`, and the exit code is what the findings make it. Only ties whose
verdict rests on the key alone are examined — a skipped tie is not checked
work, and a tie that narrows to its class is graded on the narrowing — and
each merged well polygon is examined on its own. A correctly dedicated well
(only its intended class, one reached net) yields no entry, as does a tap
in a *sibling* well (including a drawn well covered by a substrate
`well_boxes` assertion), a tap that merely touches the well's edge, an implant
that merely touches a tap site's edge, a layer no deck or spec names, and
two taps on `same_net_as` aliases or on two islands of one name.

#### A tie with no distinguishing marker layer at all (`tap_boxes`, `ties_disclosure`, issue #2234)

`tap_requires` and `tap_is_dedicated` both need *something drawn* to lean
on — a PDK implant layer to intersect, or a tap-only marker layer to
affirm. Neither exists for every stream: a stream whose taps are genuinely
drawn but carry **no distinguishing mark at all** (the implant-free
full-custom case the degenerate-tie section above describes) has nothing
true to narrow or affirm, so every `ties[]` entry for it lands degenerate.

Two ways to close that gap, each with a different cost:

- **`tap_boxes`** — a caller **assertion** of exactly where the tap
  geometry is, as a list of `[left, bottom, right, top]` micrometre boxes
  intersected into `tap_layer` (composes with `tap_requires`, which
  narrows the same region, but needs no PDK marker layer at all). This is
  caller assertion rather than layer-derived narrowing, so a non-degenerate
  asserted tie is graded under its own coverage classification —
  `erc_coverage.checked_by_assertion`, a list of the same `erc.missing_tie`
  work identities that also appear in `checked` — rather than folded into
  an ordinary geometrically-derived pass. It is held to the exact same
  falsifiability test as every other narrowing form: an assertion that
  removes nothing from the drawn `tap_layer` inside the well is exactly as
  degenerate as an omitted `tap_requires` (the test in "A degenerate tie is
  reported as skipped" above is geometric, not "which key was given"), and
  an assertion matching no drawn geometry at all is not a silent pass
  either — it produces the same honest "no tap drawn inside it"
  `erc.missing_tie` finding a real absent tap would.
- **`ties_disclosure`** — a top-level statement that this run declares no
  tap, and why, when even `tap_boxes` cannot name real geometry. This
  changes no finding and no geometry; it only changes the
  `erc_coverage.inapplicable` reason recorded for the undeclared
  `erc.missing_tie` work when `ties` is empty
  (`"ties_disclosed_unexpressible"` instead of `"no_ties_declared"`), so
  `klt signoff`'s T1 item 11 can render a distinct
  `supply_spec_disclosed_unexpressible` reason instead of the plain
  `supply_spec_incomplete` it gives an omission nobody considered — see
  [`docs/design-evidence-tiers.md`](../design-evidence-tiers.md) item 11.
  Item 11 still reports **unmet** either way: a disclosure proves nothing
  about the tap's actual connectivity, it only makes the reason honest.
  A second obstacle is disclosable the same way — `kind:
  "tool_limitation"`, when the tap *is* expressible but the build cannot be
  trusted to grade it; see "When the obstacle is the build, not the stream"
  below.

A worked `tap_boxes` declaration — a tap ring drawn on the transistor
active layer, with no implant anywhere in the stream, named one ring edge
at a time (a single box spanning the whole ring would also span everything
the ring encloses):

```json
{
  "ties": [
    {
      "name": "substrate_tie",
      "well_layer": "21/0",
      "tap_layer": "22/0",
      "tap_boxes": [
        [-10.7, -74.5, 191.3, -73.1],
        [-10.7, -33.1, 191.3, -31.7],
        [-10.7, -73.1, -9.3, -33.1],
        [189.9, -73.1, 191.3, -33.1]
      ],
      "connect_to": "metal1",
      "net": "vss"
    }
  ],
  "ties_disclosure": null
}
```

**Why boxes rather than cell names.** A `tap_cells` form (naming the cells
whose geometry is the tap) was considered alongside this one and is not
implemented, because it answers strictly fewer streams: a tap ring is
routinely drawn as *top-cell geometry* rather than as an instance — that is
exactly how the stream this feature was reported from draws both of its
rings — and a cell-name assertion has nothing to name there, while a box
assertion covers the hierarchical case too (a placement's own window is a
box). Nothing here forecloses adding one later: it would be another
narrowing input to the same tap region, graded by the same
`checked_by_assertion` classification and the same geometric degeneracy
test.

##### When the obstacle is the build, not the stream (`ties_disclosure.kind`, issue #2247)

Everything above is about a stream that has no tap to *name*. There is a
second reason a careful flow ends up with zero `ties[]`, and it is not the
same one: the tap is perfectly nameable, but the `klt` build the evidence
has to be produced on cannot grade a declared tie safely.

That is not hypothetical. Before issue #2169, a declared `ties[]` entry
joined its well/tap regions into the *same* connectivity graph the `nets[]`
findings are computed on, so a blanket well conducted across its whole
plan-view extent and any routed design collapsed into one or two electrical
islands — a false `erc.supply_short` between the supplies, from a correct
declaration. A flow pinned to a released build that predates the fix (the
deterministic thing to pin, and what
[`../../README.md`](../../README.md)'s pinned-install guidance recommends)
therefore has exactly two honest options: declare the tie and publish a
report with a supply short it knows is an artifact, or declare no tie.

Declaring no tie is the right call — but before #2247 it was
indistinguishable from the other two zero-`ties[]` states, and
`"unexpressible"` positively misdescribes it: it tells a reader to go draw a
tap that is already drawn. `ties_disclosure.kind: "tool_limitation"` is how
a spec says which obstacle it hit:

```json
{
  "ties": [],
  "ties_disclosure": {
    "kind": "tool_limitation",
    "reason": "klayout-tools#2169: on the pinned klt release a declared tie joins the well/tap regions into the primary connectivity graph and reports a false erc.supply_short; well-tie continuity is evidenced by the cited device-aware LVS match instead"
  }
}
```

The run records `"ties_disclosed_tool_limitation"` for the undeclared
`erc.missing_tie` work, and `klt signoff`'s T1 item 11 renders
`supply_spec_disclosed_tool_limitation` — a third reason, distinct from both
`supply_spec_incomplete` and `supply_spec_disclosed_unexpressible`.

**It is still unmet, on exactly the same principle.** A disclosure is a
statement about the caller's toolchain, not a computed `erc.missing_tie`
result, and this one cannot even be checked by the run it appears in. What
*is* checkable is the build that produced the report — `provenance.klt_version`
— so a reader can see for themselves whether the disclosed limitation
applies to the run in front of them. The distinction earns its keep by
naming the right remedy: re-run against a build whose tie extraction is
isolated and declare the tie, rather than go looking for a tap that is
already there.

##### Disclosing one class while declaring another (`undeclared_classes`, issue #2541)

Both forms above describe a spec that declares **zero** `ties[]`, and until
issue #2541 that was the only shape a disclosure could describe: the reason
token is recorded against the *undeclared* `erc.missing_tie` work, and that
work only existed when `ties` was entirely empty. A spec that declared one
well class and genuinely could not express another therefore had no
machine-readable way to say so — its `erc_coverage` was byte-identical to
that of a spec which declared the same one tie and never considered the
second class at all. The top-level `ties_disclosure` echo carried the prose,
but it names no work identity and no reason token, so a grader reading
`erc_coverage` (which is what T1 item 11 reads) could not tell the two
apart. That produced a perverse incentive worth naming: declaring the one
tie you *can* check made the record less legible than declaring nothing.

`undeclared_classes` names the classes the disclosure is about, giving that
undeclared work the identity it lacked:

```json
{
  "ties": [
    {
      "name": "nwell_tie",
      "well_layer": "10/0",
      "tap_layer": "11/0",
      "tap_requires": ["12/0"],
      "connect_to": "li1",
      "net": "VDD"
    }
  ],
  "ties_disclosure": {
    "kind": "unexpressible",
    "reason": "the p-substrate class is deliberately not declared: this PDK draws no pwell/tub layer for a native-substrate block, so there is no well geometry to name",
    "undeclared_classes": ["p_substrate"]
  }
}
```

The run records the declared tie as `checked`
(`erc.missing_tie:["nwell_tie"]`, real evaluated work) *and* the disclosed
class as `inapplicable`:

```json
{"id": "erc.missing_tie:[\"p_substrate\"]", "reason": "ties_disclosed_unexpressible"}
```

Notes on the shape:

- **Inapplicable, not skipped.** A class the caller says cannot be
  expressed is work this run was never asked to do, not requested work that
  failed to run — the same classification the empty-`ties` disclosure
  already gets — so it leaves `erc_status` alone. A *declared* tie that
  could not be graded is still the skip that makes the scope
  `clean_partial`.
- **One identity space.** The disclosed classes sit in the same
  `erc.missing_tie:` identity space declared ties occupy, which is what
  lets an existing grader read them without new parsing. A disclosed name
  that collides with a `ties[].name` is rejected at the spec: the same
  class cannot be both checked work and a disclosed non-declaration.
- **Still unverified, still unmet.** Naming a class proves nothing about
  it. As with `reason` and `kind`, nothing here checks that such a class
  exists or that it is really inexpressible; what changes is only that a
  reader of the report of record can see *which* class was disclosed and
  *which* obstacle was claimed, instead of a sentence no grader can act on.
- **Opt-in.** A disclosure that names no classes behaves exactly as it did
  before #2541 — inert alongside a non-empty `ties`, and the bare
  `erc.missing_tie:[]` entry when `ties` is empty. When `ties` is empty
  *and* classes are named, both are recorded: the bare entry is still the
  true "nothing was declared" fact pre-#2541 readers key on.

#### A block with no drawn well at all (`well_boxes`, issue #2255)

Everything above relaxes how the **tap** side is expressed. The well side
stayed mandatory and drawn: `well_layer` parsed a `"<layer>/<datatype>"`,
so a block sitting in a **native substrate** — NMOS-in-bulk, the substrate
diffusion-derived rather than layer-marked, nothing drawn anywhere in the
stream to point at — could not declare its substrate tie in any form. Only
the drawn-well (n-well) half of such a design was ever graded, and
`ties_disclosure` could not cover the gap either: a disclosure describes
*undeclared* work, so a spec that declares its n-well tie and can express
nothing for its substrate had nothing to disclose. (Issue #2541 since gave
that spec a disclosure path — `undeclared_classes`, above — but it remains
a disclosure, and an unmet item 11: a substrate tie a block really does
draw can be declared with `well_boxes` or `well_complement_of`.)

The example below uses the coordinate-based form, `well_layer: null` and
`well_boxes`, with the same `[left, bottom, right, top]` micrometre boxes
as `tap_boxes`. For a substrate delineated by drawn wells, supply their
layers with `well_complement_of` in place of the coordinate list.

```json
{
  "ties": [
    {
      "name": "substrate_tie",
      "well_layer": null,
      "well_boxes": [
        [-10.7, -74.5, 191.3, -60.0],
        [-10.7, -45.0, 191.3, -31.7]
      ],
      "tap_layer": "22/0",
      "tap_boxes": [
        [-10.7, -74.5, 191.3, -73.1],
        [-10.7, -33.1, 191.3, -31.7]
      ],
      "connect_to": "metal1",
      "net": "vss"
    }
  ]
}
```

`tap_boxes` narrows a drawn tap layer. In the example, `well_boxes`
provides the well-side coordinates. The stream supplies the tap geometry.

- **Name a substrate source.** With `well_layer: null`, supply nonempty
  `well_boxes`, `well_complement_of`, or both (see "Asserted boxes minus
  drawn layers" below). A tie with neither source is a spec error. To
  disclose an undeclared tie, omit its entry and record the reason in
  `ties_disclosure`.
- **It has its own coverage bucket**, `erc_coverage.checked_by_well_assertion`
  — a list of the same `erc.missing_tie` work identities that also appear in
  `checked`, parallel to but separate from `tap_boxes`' own
  `checked_by_assertion`. A tie can appear in both (an asserted substrate
  region whose tap is also caller-named), in either, or in neither. They are
  separate because they describe two choices. One identifies the tap geometry.
  The other identifies how the caller specified the well region or its bias
  class. For a substrate complement the caller names the layers to subtract.
  The GDS supplies the boundary and layer geometry. A drawn well selected with
  boxes also belongs in this list (see “A two-class tub with no marker layer
  to separate them” below).
- **It has its own falsifiability test**, and it is not `tap_narrowed`.
  That test measures what an assertion removes from a drawn baseline; here
  there is no baseline to remove from. The equivalent bar is
  indistinguishability from "everything": **an asserted region that covers
  the top cell's own bounding box, to within 1% of its area, is recorded as
  skipped work** (`erc_coverage.skipped`, reason
  `degenerate_well_assertion`) rather than accepted as evidence — and the
  connectivity roll-up reports `erc_status: "clean_partial"`, exactly as it
  does for a degenerate tap declaration.

**How the source of the substrate region affects coverage.** For each merged
well polygon, `erc.missing_tie` looks for a tap that reaches the declared
net. A manually supplied `well_boxes` region that covers the whole die to
within 1% can pass on a single contact anywhere in the block. The checker
records that assertion as skipped (`degenerate_well_assertion`).

With `well_complement_of`, the checker subtracts the named layers’ drawn
geometry from the top-cell extent. A drawn n-well occupying less than 1% of
the extent still defines a physical boundary, so the checker tests the
remaining substrate for a connected tap. It skips this tie when the named
layers draw nothing or their union covers the entire extent.

The corollary is that **evidence value grows with how finely the assertion
partitions the block**: each merged asserted polygon must independently hold
a tap that reaches the net, so two disjoint boxes are a strictly stronger
claim than one box spanning both, and adjacent boxes merge into one polygon
(assert the ring edges, not the ring's enclosing rectangle — the same
guidance the `tap_boxes` example above gives). The reverse also holds: an
asserted region the layout does not actually tie produces the ordinary "no
tap contact drawn inside it" `erc.missing_tie` finding, per asserted
polygon, exactly as an untied drawn well would. The assertion can be wrong,
and the run says so.

**A drawn `well_layer` is never subject to this test**, however much of the
block it covers. A blanket drawn well is a fact about the stream — checkable
by opening the GDS — not an unverifiable claim, so every spec written before
this feature grades exactly as it did.

`klt signoff`'s T1 item 11 reaches **met** on a substrate tie declared this
way, on the same terms as a drawn-well one: the assertion is falsifiable and
this command falsifies it where it can, and a degenerate one lands in
`erc_coverage.skipped`, which item 11 already refuses to read as a clean
missing-tie verdict. The citation's
`power_delivery.ties_checked_by_well_assertion` names which ties rested on an
asserted well, so the weaker provenance is stated in the verdict of record
rather than reachable only by re-opening the ERC envelope — see
[`docs/design-evidence-tiers.md`](../design-evidence-tiers.md) item 11.

#### Asserted boxes minus drawn layers (`well_boxes` + `well_complement_of`, issue #10379)

Use both when each of several regions must hold its own substrate tap outside
every well. `well_boxes` alone never looks at the well layers: an n-well that
later grows over a tap inside a box leaves the tie clean.
`well_complement_of` alone follows the wells but cannot be partitioned. Give
both, and list no precomputed `boxes - well` rectangles:

```json
{
  "ties": [
    {
      "name": "substrate_tie",
      "well_layer": null,
      "well_boxes": [
        [-10.7, -74.5, 191.3, -60.0],
        [-10.7, -45.0, 191.3, -31.7]
      ],
      "well_complement_of": ["31/0"],
      "tap_layer": "22/0",
      "tap_requires": ["32/0"],
      "connect_to": "metal1",
      "net": "vss"
    }
  ]
}
```

- **The graded region** is the union of the boxes minus the union of the named
  layers, read from the stream on every run. `well_complement_of` takes the
  same string or array form as when used alone.
- **Each merged polygon needs its own tap.** A well that cuts a box in two
  leaves two polygons, and a connected tap in one does not clear the other. A
  tap inside a subtracted layer counts for neither.
- **Pieces that meet only at a corner are one polygon**, so one connected tap
  clears both, as under `well_complement_of` alone. One database unit of
  separation makes them two.
- **No piece is too small to grade.** There is no minimum-area filter: a strip
  one database unit wide left between two nearly touching wells is its own
  polygon and needs its own tap.
- **The boxes are not clipped to the top cell.** A part of a box outside the
  cell's extent is graded too, so a well that separates it from the rest
  reports it as untapped.
- **Skipped as `degenerate_well_assertion`** when the layers consume the whole
  assertion. When they cut nothing out of the boxes (including a layer that
  draws nothing), the boxes are held to the `well_boxes` test above: skipped
  if they cover the top-cell extent to within 1%.
- **Coverage** lists the tie in `checked_by_well_assertion`, and emits a
  `well_assertion_coverage` entry because the boxes can still go stale. The
  named layers are left out of its drawn tap area, and
  `extent_uncovered_fraction` is measured outside the graded region.

#### A substrate assertion beside a drawn well (issue #9344)

An assertion can go stale without failing: a device added outside the boxes
is never examined by `erc.missing_tie`, so the report also discloses, per
asserted tie, how much of the drawn `tap_layer` lies outside the boxes —
`erc_coverage.well_assertion_coverage` (issue #2427; see “Checked-work
coverage”). **The fraction is a fraction of the substrate side of that
layer**: the tap geometry outside every drawn well that another `ties[]`
entry names. A block that declares its n-well tie beside its asserted native
substrate draws the well's taps and PMOS diffusion on the same `tap_layer`
as the substrate side, and no substrate box can ever cover them. Counted,
they were a fixed offset a reader had to re-derive from the layout before
the number meant anything.

On a 10 × 10 µm block with an n-well at `(1,5)–(9,9)`, 1 µm² of well tap and
2 µm² of PMOS diffusion inside it, and 1 µm² of substrate tap and 2 µm² of
NMOS diffusion below it, all on `tap_layer` `22/0`:

| `well_boxes` | `drawn_tap_area_um2` | `uncovered_tap_area_um2` | `uncovered_tap_fraction` | `extent_uncovered_fraction` |
|---|---:|---:|---:|---:|
| `[[0, 0, 10, 5]]` — the whole substrate | 3.0 | 0.0 | 0.0 | 0.5 |
| `[[0, 0, 7, 5]]` — leaving 1 µm² of NMOS diffusion out | 3.0 | 1.0 | 0.333333 | 0.65 |

Before issue #9344 the same two runs read `6.0` / `3.0` / `0.5` and `6.0` /
`4.0` / `0.666667`: the well-side 3 µm² sat in every figure, hiding the 1 µm²
the narrowed box really exposes.

- **Whole drawn layers, collected from the full `ties[]` list.** The
  subtracted wells are the merged layers named by every sibling entry's
  `well_layer`, before any well-side class selector and whatever the
  declaration order: a `well_requires` selector chooses which shapes a tie is
  *checked* against, not where the well physically is. A sibling tie that is
  itself skipped still bounds the measurement, and a layer the stream does
  not draw contributes nothing. With no sibling drawn-well declaration the
  denominator is the whole `tap_layer`, as before.
- **Still before the tap qualifiers.** `tap_requires` / `tap_excludes` /
  `tap_boxes` are not applied: they select physical tie sites and would drop
  the substrate-side source/drain diffusion the measure exists to track,
  which is why the NMOS diffusion above counts although it carries no `Pplus`.
- **A polygon crossing a well edge is clipped**, neither kept nor dropped
  whole. When nothing is left, both areas are `0.0` and
  `uncovered_tap_fraction` is `null`. `extent_uncovered_fraction` is
  unchanged: it is about the top-cell extent, not the tap layer.

Reporting only, as before: no threshold, no finding, no effect on
`erc_status`/`status`, and `klt signoff` quotes it without grading it.

#### A row boundary that clips the substrate complement (issue #9176)

`well_complement_of` subtracts the named layers from the **selected** top
cell's own bounding box. Run per cell, that box is the cell's extent, so
whatever the cell draws beyond its wells counts as substrate. A
standard-cell row shows the consequence: its n-well spans the full row
width and its `li1` supply rail runs over the well and slightly past it.
The overhang enlarges the row's bounding box, the complement gains a
device-free strip above the well, and the well itself cuts that strip off
from the tapped substrate — `erc.missing_tie` reports it. In the parent
the substrate continues around the row, and nothing is reported.

The synthetic stream below produces both reports. Micrometres; layer numbers
as in the supply-rail recipe below (`li1` = 3/0 labelled on 3/5, `nwell` =
10/0, a tap-only layer = 11/0). Tested by
`tests/test_erc_sparse_substrate.py::test_substrate_*`.

- **`ROW`** spans x = 0–20, y = 0–12.5. `nwell` spans the full width from
  y = 8 to 12. The VDD rail (`li1`, y = 11–12.5) overhangs the well by
  0.5 µm. The VSS rail runs along y = 0–1, with a dedicated tap at
  x = 2–2.6, y = 0.5–1.5 below the well.
- **`PARENT`** places `ROW` at the origin and draws a second `VDD` rail,
  disjoint from the row's, from x = 22 to 45 on the same track.

With the substrate tie in complement form (`nets[]` declares `VDD` and
`VSS` as `kind: "supply"`; the tap and `VSS` declarations do not change
between the two forms, only the well-side source does):

```json
{ "name": "substrate_tie", "well_layer": null, "well_complement_of": "10/0",
  "tap_layer": "11/0", "tap_is_dedicated": true,
  "connect_to": "li1", "net": "VSS" }
```

the same stream answers differently at each top:

| `--top` | Substrate the tie grades | What the report says |
| ------- | ------------------------ | -------------------- |
| `ROW` | the row's bounding box (0,0)–(20,12.5) minus the well: y < 8, and the strip y = 12–12.5 | `erc_status: "violations"`; one `erc.missing_tie` on `VSS` with `bbox` (0,12)–(20,12.5) µm, "no 'substrate_tie' tap contact drawn inside it"; `matched_islands: 1` for `VDD` and `VSS` |
| `PARENT` | the parent's bounding box (0,0)–(45,12.5) minus the well: one body, joined around the well's right end | no `erc.missing_tie`, but still `erc_status: "violations"`: `erc.unconnected_net` on `VDD`, `matched_islands: 2`, `islands[]` at (0,11)–(20,12.5) and (22,11)–(45,12.5) µm |

`bbox` values are quoted in micrometres here; the report carries them in
raw database units.

The first report names a defect the layout does not have. The second is
free of it only because it asked a different question: the supply-island
check now spans the parent, so a `VDD` rail that is legitimately separate
elsewhere fails it. Neither is the per-cell verdict.

**Keep `--top ROW` and assert the enclosing substrate.** Replace
`well_complement_of` with `well_boxes` naming the substrate components of
the *enclosing* stream that overlap the row, in the row instance's local
micrometre coordinates:

```json
{ "name": "substrate_tie", "well_layer": null,
  "well_boxes": [[0, 0, 45, 8], [20, 8, 45, 12], [0, 12, 45, 12.5]],
  "tap_layer": "11/0", "tap_is_dedicated": true,
  "connect_to": "li1", "net": "VSS" }
```

```
klt erc parent.gds spec.json --top ROW --format json
```

The first box is the substrate below the row's well, across the parent's
width; the other two reach from it around the right end of the row's well
and back over the top, so the strip joins the body that holds the tap. Boxes
union, as `tap_boxes` does, so the three are one asserted polygon. The row
run reports `erc_status: "clean"` (exit `4`: `ROW` draws no gate, so antenna
coverage records `no_gates` and nothing is graded, with or without `--pdk` or
spec `antenna_limits`; the runs above exit `3`) with:

- no `erc_findings`, and `matched_islands: 1` for both `VDD` and `VSS` —
  the per-cell supply-island check is intact;
- the tie in `erc_coverage.checked` **and** in
  `erc_coverage.checked_by_well_assertion`, and an empty
  `erc_coverage.skipped`;
- `well_assertion_coverage[].extent_uncovered_fraction: 0.32`, the part of
  the row's own extent the boxes leave out — its well. Boxes reaching
  outside the cell do not make the assertion degenerate; only one covering
  the top cell's whole extent does.

To derive the boxes, subtract the union of the named well layers from the
enclosing extent, keep every resulting substrate component that overlaps
the row (enclosed pockets included), and write each as an exact union of
rectangles in the instance's local coordinates. Keep the part of a
component that lies outside the row — it is what carries the connection —
and regenerate the boxes whenever the enclosing wells or the placement
change. ERC takes the boxes as a caller assertion and checks the tap
against row-local conductors only; that the union matches the parent
geometry for that placement is for the caller to verify.

**Why exact, and why regenerated.** Give `ROW` a closed `nwell` ring with
outer bounds (7,1)–(12,5) and inner bounds (8,2)–(11,4) µm: its interior is
an isolated pocket of substrate with no tap. Rederived from that geometry,
the boxes are

```json
[[0, 0, 45, 1], [0, 5, 45, 8], [0, 1, 7, 5], [12, 1, 45, 5],
 [8, 2, 11, 4], [20, 8, 45, 12], [0, 12, 45, 12.5]]
```

— the first box split around the ring, the pocket asserted on its own. The
pocket is now an asserted polygon in its own right, and the same
`--top ROW` run reports exactly one finding: `erc.missing_tie` on `VSS`
with `bbox` (8,2)–(11,4) µm, `matched_islands` still 1 for both supplies.
With the three original boxes kept instead, that run reads `clean`: they
still cover the ring's footprint as substrate, so the pocket is hidden. A
blanket box or a bounding rectangle around a polygon with holes hides an
isolated pocket the same way.

#### One well layer, two bias classes (`well_requires`/`well_excludes`, issue #2339)

Everything above assumes one `well_layer` means one bias. A PDK that draws a
single n-type tub layer routinely puts two differently-biased well **classes**
on it:

- device-body wells, strapped to the positive supply, and
- the base tub of a vertical/substrate bipolar, strapped to the *other*
  supply (the device is diode-connected, so its base sits at the negative
  rail).

Both are real, correct, fully tapped wells. A `ties[]` entry grades *every*
merged shape of its `well_layer` against that entry's single `net`, so
before this key neither class could be declared without the other reporting
a false `erc.missing_tie` — one per correctly-tapped well of the other
class. The two declarations' finding sets are disjoint and together account
for every well, which demonstrates the layout is right and yet leaves no
single report able to say so. Every narrowing key above acts on the **tap**
(`tap_requires`, `tap_is_dedicated`, `tap_boxes`) and so cannot reach it:
excluding the other class's taps leaves its wells untapped, which is the
same finding with a different cause.

The two well-side selectors say which shapes an entry is about:

```json
{
  "ties": [
    {
      "name": "device_body_wells",
      "well_layer": "64/20",
      "well_excludes": ["82/44"],
      "tap_layer": "65/44",
      "tap_is_dedicated": true,
      "connect_to": "li1",
      "net": "VPWR"
    },
    {
      "name": "bipolar_base_tub",
      "well_layer": "64/20",
      "well_requires": ["82/44"],
      "tap_layer": "65/44",
      "tap_is_dedicated": true,
      "connect_to": "li1",
      "net": "VGND"
    }
  ]
}
```

A shape of `well_layer` is kept when it interacts with geometry on **every**
`well_requires` layer and with **none** of the `well_excludes` layers. The
two entries above are therefore complementary by construction: whatever the
device marker touches belongs to one, everything else to the other, and
every well on the layer is graded exactly once. That complementarity is why
both keys exist rather than only the positive one — a PDK generally marks
the special device, not the ordinary wells, so "the rest" has no marker of
its own to name.

**This selects whole drawn shapes; it does not intersect the layer.** That
is the one place it deliberately diverges from `tap_requires`, and the
divergence is the point. A tap *is* the boolean its PDK draws it as, so
intersecting is right there. A well is not: the unit `erc.missing_tie` loops
over is one merged shape of the drawn layer, and a device marker generally
covers only part of the tub it identifies — often not the tap ring at all.
Intersecting would replace the tub with the marker's own footprint,
shrinking the region the tap must fall inside (`tap_sites = tap_region ∩
well`) and reporting the tub's real, correctly-wired tap as "no tap contact
drawn inside it" — the same false finding, re-introduced from the other
direction. Selecting whole shapes also keeps each finding's `bbox` the well
the layout actually draws.

**It narrows what is graded, never what a finding may say.** A selected
class whose wells are genuinely untied reports them exactly as an
unselected tie would; `tests/test_erc.py` asserts that directly
(`test_a_selected_well_class_still_reports_its_own_untied_well`).

**The falsifiability test**, matching every other narrowing form here: a
**declared** selection that keeps *every* merged shape of the drawn layer,
or *none* of them, is recorded as skipped work (`erc_coverage.skipped`,
reason `degenerate_well_selection`) and the roll-up reports
`erc_status: "clean_partial"`. The two endpoints fail differently and both
matter:

- *keeps everything* — the selection partitions nothing, so the entry still
  grades the other bias class against its own net and still reports the
  false finding, now with a declaration that looks like it fixed it;
- *keeps nothing* — the per-well loop runs zero times, so zero
  `erc.missing_tie` findings mean "nothing was examined", not "every well is
  tied". This is the absence-of-evidence pass the whole degeneracy family
  exists to refuse.

Unlike the tap test, this one fires only when a selection was **declared**.
A tie with no well-side selector claims every shape on its layer — the
strongest claim available, not an unfalsifiable one — so every spec written
before this key existed grades exactly as it did. Within a declared
selection the measurement is geometric, not "which key was given": a
selector that happens to keep everything in *this* stream (a marker drawn
over every well) is as degenerate as naming the well layer itself.

**Two ties may share one `well_layer`.** Coverage, degeneracy, and findings
are all keyed on the tie `name`, so the entries above are graded
independently: one can be `checked` while the other is skipped. That
independence is bookkeeping, not connectivity — every `ties[]` entry is
extracted on the **one** shared tie graph ("Well/tap connectivity" above),
so one entry's tap join can put a net within reach of another entry's
wells. The two entries above join a dedicated tap layer to `li1` by direct
overlap, the form for a role that genuinely touches the tap layer. Where a
tap is instead a diffusion region that reaches its role through a cut,
declare `through` on **every** such entry: one through-less entry's overlap
join welds a conductor that crosses its diffusion with no contact onto its
declared net, and a sibling that declares that same net, with a well whose
tap sites are contacts only on that conductor, then passes
`erc.missing_tie` — even with `through` of its own — while the report stays
`clean` and lists it as `checked`. See `through` under "Spec file" above.

`klt signoff`'s T1 item 11 needs no change for this: it already refuses to
read anything in `erc_coverage.skipped` as a clean missing-tie verdict, and
it matches on the `erc.missing_tie:` work-identity prefix rather than on the
skip reason, so the new token is covered by construction.

#### A two-class tub with no marker layer to separate them (`well_requires_boxes`/`well_excludes_boxes`, issue #2540)

Both selectors above work by intersecting a **marker layer** into the derived
well region, so they are only reachable for a stream that happens to draw a
layer separating the classes. That is the ordinary case — a PDK marks its
special device — but it is not the only one. A stream whose one drawn tub layer
carries two deliberately differently-biased classes and draws **no** layer that
distinguishes them (an analog bias, charge-pump or level-shifter block on any
PDK with a single n-tub layer and no per-class marker) could declare neither
class in any non-degenerate form. Every route ended somewhere unusable:

- **one unselected entry** grades every merged shape of `well_layer` against
  its own `net`, so it reports a false `erc.missing_tie` on every well of the
  class it did not name (the defect `well_requires` removes *when a marker
  exists*);
- **a `well_requires`/`well_excludes` selection** built from any layer present
  in both classes keeps every shape, and one built from a layer present in
  neither keeps none — both endpoints are `degenerate_well_selection`, skipped
  work rather than a graded check;
- **`well_boxes`**, the one key that names well geometry outright, is rejected
  beside a drawn `well_layer`, and before this issue its rejection message
  pointed only at `well_requires`/`well_excludes` — advice this stream cannot
  take;
- **`well_layer: null`** instead is not an alternative either: the wells *are*
  drawn, and an assertion over the whole extent grades
  `degenerate_well_assertion`.

The two box selectors are the well-side counterpart of `tap_boxes` — the same
literal-geometry escape hatch, for the same reason (no PDK marker exists to
narrow by), one level up. The caller names the coordinates of the shapes their
class owns:

```json
{
  "ties": [
    {
      "name": "device_body_wells",
      "well_layer": "64/20",
      "well_excludes_boxes": [[18.4, 3.2, 26.0, 11.9]],
      "tap_layer": "65/44",
      "tap_is_dedicated": true,
      "connect_to": "li1",
      "net": "VPWR"
    },
    {
      "name": "bias_tub",
      "well_layer": "64/20",
      "well_requires_boxes": [[18.4, 3.2, 26.0, 11.9]],
      "tap_layer": "65/44",
      "tap_is_dedicated": true,
      "connect_to": "li1",
      "net": "VBIAS"
    }
  ]
}
```

The two entries are complementary by construction in exactly the way the
marker-layer pair is: whatever the boxes touch belongs to one, everything else
to the other, and every well on the layer is graded exactly once.

**The partition is the caller's, and nothing grades its completeness.** That
"every well is graded exactly once" holds only when the entries really do
partition the layer — one *excluding* what the other *requires*. Two entries
that each *require* their own box, the shape a stream of more than two bias
classes takes, say nothing about the rest of the layer: a merged well shape
that no box touches — a sub-block added after the boxes were written, a
placement that moved out of its box, a stale coordinate — is selected by no
entry, so no per-well loop visits it, and an untied well there never reaches
`erc_findings`. `degenerate_well_selection` does not catch it: that test is
measured per entry (did *this* selection keep every shape, or none), never on
the union, so the verdict stays `erc_status: "clean"` with every declared
entry in `checked`. What makes it visible is
`erc_coverage.well_selection_coverage` (issue #9357, "Checked-work coverage"
below): per drawn `well_layer` that at least one entry selects on, the area
and merged-shape count outside the union of every entry's selection. It is
reporting only, like `well_assertion_coverage` — no threshold, no skip, no
finding — so the report of record for a box partition has to be read for
`uncovered_shape_count` (zero, or a number the caller can account for), not
for `erc_status` alone. The same holds for a marker-layer selection whose
markers do not reach every well on the layer.

**This selects whole drawn shapes too.** Everything the previous section says
about selection-vs-intersection applies unchanged, and matters more here: a
caller naming the tub they mean has no reason to also enclose its tap ring, so
intersecting would routinely push a real, correctly-wired tap outside the
graded region. A box need only *interact* with (touch or overlap) a shape to
select it, and the shape that survives is the whole merged shape the layout
draws — which is also what each finding's `bbox` reports.

**A box list is a union; a layer list is a conjunction.** Three
`well_requires_boxes` boxes select the shapes touching *any* of them (three
wells of this class), the same way `tap_boxes` and `well_boxes` form one region
out of a box list. Each `well_requires` **layer**, by contrast, is a separate
condition a shape must satisfy. Both readings are deliberate and neither is
negotiable per-spec: coordinates come in pieces, conditions come in lists.

**All four selectors compose.** `well_requires_boxes` alongside `well_requires`
is neither rejected nor ignored — they narrow the same selection, as `tap_boxes`
composes with `tap_requires` — and the degeneracy verdict is measured on the
**combined** result. A marker that selects a tub plus an exclusion box that
removes it again keeps nothing, and is graded `degenerate_well_selection` on
that combined answer rather than on either key read alone.

**It is graded as a well-side assertion**, so a tie scoped this way appears in
`erc_coverage.checked_by_well_assertion` as well as in `checked`. That list's
question is "did the well side of this verdict rest on the caller's word?", and
here it did — not about where the well *is* (the layer draws that, and it is
still what gets measured), but about which of its shapes this entry's bias class
owns. The coverage list records these cases.

| Well side declared by | In `checked_by_well_assertion`? | Why |
|---|---|---|
| `well_layer` alone, or with `well_requires`/`well_excludes` | No | the stream draws both the well and the partition |
| `well_layer` + `well_requires_boxes`/`well_excludes_boxes` | Yes | the well is drawn and measured; the partition is the caller's |
| `well_layer: null` + `well_boxes` | Yes | the caller supplies the substrate coordinates |
| `well_layer: null` + `well_complement_of` | Yes | the caller names the layers to subtract from the drawn extent |
| `well_layer: null` + both | Yes | the caller supplies the coordinates and names the layers to subtract from them |

The spec records which source the caller selected. Literal `well_boxes` also
produce a `well_assertion_coverage` entry that compares their area to the layout
extent. A substrate complement without boxes has no such entry.

**The falsifiability test is unchanged and shared**, reusing
`degenerate_well_selection` rather than adding a token: a declared box selection
that keeps every merged shape of the drawn layer, or none of them, is recorded
in `erc_coverage.skipped` and the roll-up reports
`erc_status: "clean_partial"`. The "keeps none" endpoint is the one a
literal-geometry key makes easy to hit by accident — a stale coordinate, a spec
written against a different origin — and it is refused rather than read as a
clean run over an empty set. As with the marker form, the test is
presence-gated (a tie with no selector claims every shape, the strongest claim
available) and geometric within a declared selection (boxes that happen to
touch every well in *this* stream are as degenerate as naming the layer
itself).

`klt signoff`'s T1 item 11 needs no change for this either. A tie scoped by
boxes is `checked`, not skipped, so it can reach **met**; the citation's
`power_delivery.ties_checked_by_well_assertion` quotes the widened list, so the
weaker well-side provenance is stated in the verdict of record rather than
reachable only by re-opening the ERC envelope.

#### A well layer with no geometry at all (issue #2377)

Every test above assumes the drawn `well_layer` actually draws something.
It does not have to: a typo'd layer/datatype, a PDK whose tub layer number
changed between revisions, or a GDS written without the tub layer entirely
all produce a `ties[]` entry whose resolved well region is **empty**. Before
this issue that state was graded as a clean pass — the per-well loop then
runs zero times, so zero `erc.missing_tie` findings looked exactly like
"every well is tied" rather than "nothing was there to examine". It is the
unselected form of the "keeps nothing" endpoint the previous section
describes: `well_requires`/`well_excludes` already refuses that state for a
*declared* selection, and this closes the same gap for the well layer
itself, whether or not a selection is declared on top of it.

Such a tie's `erc.missing_tie` work is recorded in `erc_coverage.skipped`
with reason `empty_well_region`, and the connectivity roll-up reports
`erc_status: "clean_partial"` rather than `"clean"` — the same shape as
every other member of this family. Distinct from `degenerate_well_selection`
because the two name different defects to go fix: that reason means "the
layer is there but the declared class selector kept none of it"; this one
means "the layer itself drew nothing here, before any selection was even
applied" — and it is measured first, so a selection declared on top of an
empty layer is reported under this reason rather than the selection one.

**`well_boxes` is never subject to this test.** An asserted substrate region
is validated non-degenerate at spec-parse time (an empty or omitted
`well_boxes` list is a spec error, not a tie that quietly checks nothing —
see "A block with no drawn well at all" above), so it can never be empty by
the time this module measures it. This reason applies only to a *drawn*
`well_layer`. Nor does it distinguish "the layer/datatype pair is absent
from the stream entirely" from "the layer is present but every shape on it
happens to be empty" — both collapse to the same empty region, and the
remedy is the same either way: check the spec's `well_layer` value against
the layout's own resolved tub layer number.

**`erc_findings` is unchanged by this**, exactly as for every other member
of this family: the empty well produces zero findings whether or not the
skip fires, because there is nothing in it to report on. What changes is
that the envelope now states the check could not be performed instead of
letting `erc_status: "clean"` stand for an absence of evidence.

`klt signoff`'s T1 item 11 needs no change for this either, for the same
reason issue #2339's token needed none: the gate matches on the
`erc.missing_tie:` work-identity prefix, not on the specific skip reason.

#### A bias net no label names (`anchor`, issue #9067)

`ties[].net` is matched against the layout's net labels. A generated analog
block usually carries one text per port and none on its internal nets, so a
well class biased at an internal net could not be graded: the label lookup
found nothing, and every well of the class reported `erc.missing_tie`
("not connected to declared net") whether or not it was strapped. A missing
tap and a correct one read exactly the same; declaring the net in `nets[]`
only added an `erc.unconnected_net` with `matched_islands: 0`, and
disclosing the class as unexpressible recorded the omission honestly but
left the wells unverified.

`ties[].anchor` asks the connectivity engine directly. It is a caller
**assertion** that "the `role` conductor inside `box` is net `net`":

```json
{
  "name": "x_wells",
  "well_layer": "21/0",
  "tap_layer": "22/0",
  "tap_requires": ["32/0"],
  "connect_to": "metal1",
  "net": "X",
  "anchor": {"role": "metal1", "box": [1.0, 1.0, 2.0, 2.0]}
}
```

Every well of the class is then graded against the extracted net of that
conductor — labelled or not — exactly as a labelled tie is:

| Stream | Result |
| --- | --- |
| Every well strapped to the anchored conductor | `erc_status: clean`; the tie is listed in `erc_coverage.checked_by_assertion` |
| One well's tap contacts deleted | One `erc.missing_tie`, on that well alone |
| Anchor box moved onto a foreign conductor | `erc.missing_tie` on every well of the class |

`role` may be any `stackup` entry, not only `connect_to`: a bias net routed
on metal2 and reaching the taps through via1 is anchored on `metal2`. The
box must share area with the conductor (touching its edge is not enough),
and the conductor inside it is located piece by piece, so an L- or
ring-shaped strap anchors as well as a rectangle does.

**A spec error, never a pass.** A box that overlaps no conductor of `role`
asserts nothing, and a box whose conductors belong to more than one net
leaves "the conductor in the box" undefined; both are rejected when the tie
graph is extracted rather than resolved to a guess. An unknown `role` (a
`vias[]` name is not a stackup role), a malformed box, and unknown keys
inside `anchor` are rejected at spec validation.

What an anchor is worth:

- **It is an assertion.** Nothing in the stream corroborates "this
  conductor is `X`": the verdict rests on the caller's word about which net
  it is, which is why a non-degenerate anchored tie is named in
  `erc_coverage.checked_by_assertion`, beside `tap_boxes`. A label on the
  anchored conductor is not checked against `net`, and a text naming `net`
  elsewhere in the stream is ignored for this tie — the anchor wins.
- **It does not rescue a degenerate tie.** The skipped-work verdicts above
  (a tap that cannot be told from a source/drain contact, a selection that
  partitions nothing) still apply first: an anchored degenerate tie is
  skipped, not asserted-checked.
- **It leaves the stream alone.** Nothing is drawn or labelled, so
  `provenance.input.content_hash` stays the hash of the unmodified file —
  unlike a scratch label inserted to make the label lookup find the net.
- **It resolves `ties[].net` for `erc.missing_tie` only.** A `nets[]` entry
  of the same name still resolves by label (`erc.unconnected_net` counts
  labelled islands, see above), and the substrate-body report still
  attributes a tie by its label (#9068).

#### A tap that reaches the rail through two cuts (ASAP7, issue #11571)

`through` names one cut between the tap and `connect_to`. ASAP7's diffusion
tie needs two before it reaches the rail: `ACTIVE` (11/0) → `SDT` (88/0) →
`LISD` (17/0) → `V0` (18/0) → `M1` (19/0), with `SDT` the source/drain
contact and `LISD` the local interconnect it lands on. The `ACTIVE` may stop
short of the M1 rail — `LISD` runs from the diffusion to under the rail,
where the `V0` lands — so no `11/0` shape need overlap any `19/0` shape.

That breaks the obvious declaration. Without `through` the join is
**plan-view overlap** between the tap sites and the `connect_to` conductor,
so `{"tap_layer": "11/0", "connect_to": "M1"}` has nothing to join: every
well reports `erc.missing_tie`, and each tie is skipped as
`degenerate_connect_target` with `missing` naming the M1 contact. A
`through` on that entry cannot repair it: `through` must name a `vias[]`
entry whose `between` includes `connect_to`, so it can only be `V0`
there — a cut that lands on `LISD`, never on the `ACTIVE` — and every
well still reports `erc.missing_tie`.

Name the conductor the cut actually lands on, and let the ordinary
`stackup`/`vias` graph carry the rest. The tie extraction is that graph
plus the tap sites, so a tap joined to `LISD` through `SDT` reaches `M1`
through `V0` like any other `LISD` shape:

```json
{
  "common_native_substrate": true,
  "stackup": [
    {"name": "Gate", "layer": "7/0", "role": "gate"},
    {"name": "LISD", "layer": "17/0"},
    {"name": "M1", "layer": "19/0", "label_layer": "19/251"}
  ],
  "vias": [
    {"name": "SDT", "layer": "88/0", "between": ["Gate", "LISD"]},
    {"name": "V0", "layer": "18/0", "between": ["LISD", "M1"]}
  ],
  "nets": [{"name": "VDD", "kind": "supply"}, {"name": "VSS", "kind": "supply"}],
  "ties": [
    {"name": "nwell_vdd", "well_layer": "1/0", "tap_layer": "11/0",
     "tap_requires": ["12/0"], "connect_to": "LISD", "through": "SDT",
     "net": "VDD"},
    {"name": "psub_vss", "well_layer": null,
     "well_boxes": [[0.0, 0.025, 0.25, 0.075]], "tap_layer": "11/0",
     "tap_requires": ["13/0"], "connect_to": "LISD", "through": "SDT",
     "net": "VSS"}
  ]
}
```

- **`connect_to` is `LISD`, `through` is `SDT`.** `SDT` joins `ACTIVE` to
  `LISD`; `LISD` reaches `M1` through `V0`, which the tie inherits rather
  than declares.
- **`through` is required.** `LISD` is drawn over the tap's `ACTIVE`, so a
  through-less `connect_to: "LISD"` is welded by overlap and passes with
  every `SDT` cut deleted — the issue #10103 weld above. With `through`, a
  deleted cut is an ordinary `erc.missing_tie`.
- **`tap_requires` names the implant, not `88/0`.** The n-well tie is the
  n+ `ntap`, so it requires `NSELECT` (`12/0`); the substrate tie is the p+
  `ptap`, so it requires `PSELECT` (`13/0`). These are the implants `klt gen
  asap7_tap` draws. Swapping them grades the opposite-polarity diffusion
  instead of the tap, so the verdict says nothing about the tap (on the test
  layout, a correctly tied block reports `erc.missing_tie`). The tap site is
  `tap_layer ∩ tap_requires`. Intersecting `SDT` into it would empty the
  site once the cut is deleted, and the finding would say "no tap contact
  drawn" instead of "not connected".
- **Why `SDT` names `Gate`.** `vias[].between` must name two *distinct*
  `stackup` roles (`["LISD", "LISD"]` is a spec error), and a cut between
  `ACTIVE` and `LISD` has only one. `Gate` is there to satisfy that shape,
  and the pairing is a real join in the primary graph: wherever an `SDT`
  shape overlaps both named roles, they are welded. `Gate` is the safe
  second role because the DRM spaces `SDT` from the gate (`SDT.GATE.S.2`),
  so a legal layout never draws that overlap. Do not pair `SDT` with `M1`
  or an upper metal: a rail crossing a tap in plan view would then join
  `LISD` with no `V0` drawn.

`well_boxes` and `common_native_substrate` settle the substrate side of the
report for a block that draws no well around its NMOS (`well_complement_of`
naming the drawn n-wells is the other form); they are not part of the
contact stack. The box in the example is the test layout's `VSS` row, not a
value to copy: give your own block's substrate tie region as `[left, bottom,
right, top]` in µm.

`tests/test_erc_asap7_tie_stack.py` pins the outcomes on a synthetic
two-rail layout whose `ACTIVE` stops 18 nm short of the rail:

| Declaration | Stream | Result |
| --- | --- | --- |
| Above | `SDT` drawn | `erc_status: clean`; both ties in `erc_coverage.checked` |
| Above | every `SDT` cut deleted | `erc.missing_tie` on `nwell_vdd` and `psub_vss`; both still `checked` |
| `through` omitted | every `SDT` cut deleted | `erc_status: clean` — the `LISD` overlap hides the missing cut |
| `connect_to: "M1"`, no `through` | `SDT` drawn | `erc.missing_tie` on both ties, both skipped `degenerate_connect_target` |

### Device bodies are not wires (`devices[]`, issue #2183)

A conductor role carries *geometry*, and the model above has no way to tell
a wire from a **drawn device body** on the same layer: a poly resistor, a
poly fuse, a MiM/MOM capacitor plate. Whatever the body is electrically, it
conducts across its own extent in this graph.

**Without a `devices[]` declaration, that makes `erc.supply_short` a false
positive for any design whose topology deliberately spans two declared
supplies through a drawn device.** A supply-sensing resistive divider
across the rails is the defining topology of a power-on-reset comparator, a
brown-out detector, a supply-referenced bias string, and most start-up
circuits; on such a block, two `nets[]` entries with `"kind": "supply"`
report a short no matter how clean the layout is — the same mechanism
applies to a poly fuse, or to a MiM/MOM cap whose two plates sit on
declared metal roles bridged by a declared via role. **Until the device
bodies on the path are declared, read an `erc.supply_short` on such a block
as "the supply verdict is unavailable", not as a power-delivery defect.**

`devices[]` is how a spec declares them (schema in "Spec file" above). Each
entry names a device-body marker layer — the `RES_MK`/`SAB`/`Resistor`,
`CAP_MK`/`MIM_L_MK`/`FuseTop`-style layer the curated PDK decks already use
for device recognition, and which `klt extract` already consults — plus the
`stackup` or `vias` role that body is drawn on. That region is **subtracted
from the role's conductor region before it is registered**, so the body
breaks the net instead of bridging it. This is exactly the manual
derivation a caller would otherwise have to perform by pre-processing the
GDS (deleting the marked geometry and running against the edited stream),
promoted from a caller hack to a declaration — which matters because a
pre-processed stream means the committed report no longer describes the
committed layout, defeating the point of a content-hash-pinned artifact.

Three properties, all deliberate:

- **The carve-out is visible in the report.** `provenance.devices` echoes
  every declaration with the area it actually removed (`body_area_um2` —
  the marker **intersected with the `on` role's own conductor region**,
  issue #2226, not the marker layer's own area), so a declaration that
  silently matched nothing — wrong datatype, wrong `on` role, marker layer
  absent from this stream — is distinguishable from one that bit, and two
  runs of the same layout that disagree about `erc.supply_short` carry the
  reason in the payload. A marker that is drawn on the stream but misses
  its declared role (`body_area_um2: 0.0` with geometry elsewhere) also
  warns on stderr; JSON goes to stdout only, so a piped report is
  unaffected.
- **It applies to both graphs.** The `ties[]` extraction (above) sees the
  same carve-out: a drawn resistor body is not a wire there either.
- **It cuts, so declare it where the device is.** Subtraction is purely
  geometric — a marker layer that over-covers real routing will break that
  routing's connectivity too, which typically shows up as a new
  `erc.unconnected_net` or `erc.floating_gate`. `body_area_um2` and the
  finding list are the cross-check; a marker that covers only the device
  body (the usual PDK convention) leaves everything else untouched.

**Still not modelled**: what the device *is*. Nothing here recognises a
resistor as a resistor, checks its terminals, or knows the body is
resistive rather than open — `devices[]` only removes the body from the
wire graph. A real device-aware read of the same layout is `klt extract` /
`klt lvs`'s job, and the two are complementary: LVS confirms the divider
exists and matches the schematic, `klt erc` confirms nothing *else* joins
the rails.

### Deck-driven device-marker auto-detection (`--deck`, issue #2204)

`devices[]` requires the caller to know, and correctly transcribe, the PDK's
device-body marker layer/datatype — `62/0` for gf180mcu's `Resistor`,
`RES_MK`/`SAB`, `CAP_MK`/`MIM_L_MK`/`FuseTop` for its MiM caps. That
information already exists in this repo's curated extraction decks, and a
mis-transcription fails *silently*: it subtracts nothing, and the only
signal is `provenance.devices[].body_area_um2 == 0.0`. `--deck <name>`
(currently: `gf180mcu`, `sg13cmos5l`, `sg13g2`, `sky130`) resolves one of
those curated decks — the same name-keyed registry `klt extract --deck`/`klt
lvs --deck` use, needing no PDK install — and reads its own device-marker
declarations directly, instead of asking the spec author to transcribe them.

**The matching rule.** A deck names its device-recognition layers as
`(layer, datatype)` pairs on `ResistorDevice`/`CapacitorDevice` entries (see
`src/klayout_tools/decks/extraction.py`), and this command's own `stackup`/
`vias` roles carry `(layer, datatype)` too. A deck device applies to a
declared role **only when the device's conducting-body layer equals that
role's layer/datatype exactly** — no name-guessing, no partial-overlap
heuristics:

- **`ResistorDevice`** — the conducting-body layer is `body` (e.g. Poly2 for
  gf180mcu's `ppolyf_u`, which is also that deck's own gate role). The
  subtracted region is `body & marker`, narrowed by `requires` (every layer
  must also cover it) and `excludes` (each subtracted) — the *same* region
  `klt extract`'s own resistor recognition computes, not a second,
  potentially drifting derivation. When the entry declares
  `terminal_enclosure_um`, the terminal-enclosure band around that body is
  severed as well — see "Terminal-enclosure bands" below.
- **`CapacitorDevice`** — two independent conducting-body layers, each
  checked separately:
  - `top_plate` (e.g. gf180mcu's `FuseTop`) — the recognised top-plate
    region, narrowed by `top_plate_requires`/`top_plate_excludes`.
  - `top_plate_via`, when the deck declares one (e.g. gf180mcu's `Via4`) —
    **only** the geometric overlap between that via's own footprint and the
    capacitor's recognised bottom plate, exactly the region issue #364/#1388
    already exclude from `klt extract`'s own generic via connectivity — not
    the whole via layer. A capacitor's `top_plate_via` is typically *also*
    the deck's ordinary inter-metal via layer (gf180mcu's `Via4` both lands
    a MiM cap's top plate on Metal5 and routes ordinary Metal4↔Metal5 vias
    everywhere else), so cutting the entire layer would silently disconnect
    every legitimate via on it, not just the ones under a capacitor.
  - `bottom_plate` is **not** a matched layer: unlike a resistor body or a
    MiM top plate, a capacitor's bottom plate is ordinary conductor that
    genuinely carries the same net's real routing (`klt extract` ties it
    into the metal's own connectivity node rather than cutting it out) —
    subtracting it here would introduce a false disconnect, not fix one.

Only `ResistorDevice`/`CapacitorDevice` are matched today — `BipolarDevice`/
`DiodeDevice`/`MomCapacitorDevice` are a candidate follow-on, not a silent
omission.

**Terminal-enclosure bands (issue #11508).** Subtracting the body alone is
not enough for a resistor an enclosure rule makes you draw with conductor
past its marker. gf180mcu's SB.10 (`poly2.enclosing.sab.1`) requires 220 nm
of Poly2 beyond SAB, so every `ppolyf_u`/`ppolyf_u_1k` body is wrapped in an
unmarked Poly2 band — and that band touches *both* leads. A connectivity
model that cut only the body read the band as a wire from one terminal to
the other: a gate net reaching one terminal walked through to the other
terminal's net, the two merged into one `gates[]` entry with one summed
Poly2 area, and a resistor spanning two supplies raised a false
`erc.supply_short` — while `klt extract` reported the same device as a
two-terminal resistor and `klt lvs` matched. A layout the foundry *requires*
you to draw must not change which gates `klt erc` counts as distinct.

`klt extract` already severs those band flanks (#5889), keeping the band
only within one enclosure width of conductor leaving it — the crossing
leads, and a genuine short drawn past the body. Under `--deck`, `klt erc`
now applies **the same function** (`sever_terminal_enclosure_bands`) to the
same conductor, after every body on the role has been removed, so the two
verbs agree on what a terminal is:

- the band flanks leave the role's conductor and reach both the net graph
  and the `ties[]` graph, exactly like the bodies do;
- the leads crossing the band stay connected to their terminal, so two
  resistors in series on one Poly2 bar keep their shared middle node joined
  to both and distinct from the outer nodes;
- a real wire bypassing the resistor is still a short, and still reported.

What `provenance.devices[].body_area_um2` counts is unchanged: the
recognised **body** (`body & marker` narrowed by `requires`/`excludes`) —
never the severed band. The band is one per-layer result shared by every
resistor on the role (each flank is judged against the conductor all the
bodies left behind), so it cannot be attributed to one entry; `0.0` keeps
meaning "this deck device carved nothing". A hand-declared `devices[]` entry
has no enclosure value and still wins for its role, so for a role it covers
the deck's band is **not** severed — the declared carve-out behaves exactly
as before this issue, and a layout relying on it alone still reads the band
as wire. Without `--deck` nothing changes either.

**Visibility, both ways.** A deck device whose conducting-body layer matches
no declared role is still listed in `provenance.devices` (`"on": null`)
whenever that layer actually carries geometry on this layout — so a spec
that omits, or misnames, the role a real device sits on is visible rather
than silently invisible. A device whose layer carries *no* geometry at all
here is omitted outright: a curated deck ships dozens of resistor/capacitor
flavours a given design never draws, and listing every one of them on every
`--deck`-selected run would bury the signal this guarantee exists to
surface.

**Precedence.** An explicit `devices[]` entry for a role always wins over
this deck's own auto-detection for that role: the declared entry is the one
that actually cuts, and the deck-detected match for the same role is still
listed (`"body_area_um2": 0.0`, `"superseded_by"` naming the declared entry
that won) rather than silently dropped.

**Byte-identical when unused.** Omitting `--deck` (every caller before this
issue) leaves `gates[]`, every antenna ratio, every finding,
`provenance.deck`, and every `provenance.devices` entry's shape
byte-identical to a run before this feature existed — see "JSON schema"
below for exactly which fields are conditional on `--deck`.

For every net the extraction discovers whose geometry includes the declared
gate-role layer (`stackup[0]`):

1. **`gate_area_um2`** is that net's own merged area on the gate-role
   layer (`LayoutToNetlist.polygons_of_net`, merged into maximal polygons,
   scaled by the layout's own `dbu`) — or, when `stackup[0].active_layer`
   is supplied, that same region intersected with the active/diffusion
   layer (`poly ∩ diff`, issue #1979; see "Gate area: `poly ∩ diff` vs.
   raw poly area" above). A net whose resulting area is `<= 0` is not a
   gate at all and is excluded from `gates[]` entirely.
2. **`levels[]`** walks `stackup` in array order — the declared fabrication
   order — and for each role reports:
   - `step_area_um2` — that net's own merged area on this role's layer
     (exact polygon area, not a bounding-box approximation — unlike `klt
     power`'s resistor-network model, no rectangle/L-shape distinction
     applies here, since this phase only sums area).
   - `cumulative_area_um2` — the running sum of `step_area_um2` across
     every role from `stackup[0]` through this one, inclusive.

A gate net with no geometry above the gate layer (an "unstrapped" gate —
common for an isolated poly shape with no contact at all) still reports one
`levels[]` entry per `stackup` role, each with `step_area_um2: 0.0` and
`cumulative_area_um2` unchanged from the previous level — the accumulation
simply does not grow past the gate level. This is not an error in the
connectivity model itself: see "ERC finding checks" below for when it
*is* reported as a finding.

## ERC finding checks (issue #861)

Four core electrical-correctness rules, each purely geometric/connectivity
-- no device recognition, matching this command's Phase 1a posture. Each
finding's shape is documented in "JSON schema" below; every rule ships
with a golden violate/pass layout pair in `tests/test_erc.py`.

- **`erc.floating_gate`** — a gate net (from `gates[]` above) whose
  accumulation stops immediately after the gate role: `step_area_um2 ==
  0.0` on every `stackup` level above `stackup[0]`. This is the electrical
  signature of an uncontacted/floating gate. Computed directly from
  `gates[]`; needs no `nets`/`ties` spec section.
- **`erc.unconnected_net`** — a declared `nets[]` entry that matches zero,
  or a number of disconnected electrical islands other than the count its
  entry declares (`nets[].islands`, issue #2400 — default 1, so
  undeclared means "expected exactly one", the pre-#2400 model). Zero
  matches means nothing in the layout carries that net's label at all;
  a count mismatch means the intended net is split into a different
  number of pieces than the spec says to expect — accidental
  fragmentation under a default declaration, or a declared multi-domain
  name (the ordinary case: one library PG pin name instantiated on N
  deliberately separate supply domains) whose domains have since
  fragmented further or merged. Either way the finding is falsifiable:
  a declared count that matches the actual islands reports nothing.
  A multi-island finding says **where** each island is, not just how many
  there are (issue #2194): `islands[]` carries one
  `{"bbox", "layer", "shape_count"}` entry per island, and the finding's
  own `bbox` spans all of them — see "Locating the islands of a
  multi-island `erc.unconnected_net`" below.
  **The islands counted are the ones carrying the declared label, not the
  islands the net's conductor geometry forms** — the same number only when
  the stream labels every piece, so a clean verdict on a single-label net
  is not evidence against a severed rail. The count is now reported on the
  passing path too (`nets[].matched_islands`, issue #2497) — see
  "`erc.unconnected_net` counts labelled islands, not conductor islands"
  below.
- **`erc.multiply_driven_net`** / **`erc.supply_short`** — two *different*
  declared `nets[]` names whose matched geometry resolves to the very same
  electrical island (a short), reported per unordered pair. When both
  names are declared `"kind": "supply"`, this is the more severe
  `erc.supply_short`; any other combination (signal-signal or
  signal-supply) is `erc.multiply_driven_net`. KLayout's own
  `Net.expanded_name()` already joins every label attached to one shorted
  island into a single comma-separated name (e.g.
  `"SHORTED_VDD,VSS"`) — this check splits that string to recover which
  declared names collided. A metal `erc.supply_short` also says **where**
  it is: the merged island, each name's labels and a conductor path between
  them (issue #10716; see "Locating a metal `erc.supply_short`" below).
  **A drawn device body between the two names
  produces this finding too**, since the body is a conductor in this graph
  — declare it in `devices[]` (see "Device bodies are not wires" above), or
  read the finding as unreliable for that block.

  **A pair the spec declared as intentionally one net is exempt** — and
  checked the other way round instead, see `erc.expected_short_missing`
  below (`nets[].same_net_as`, issue #2463).
- **`erc.expected_short_missing`** (issue #2463) — a declared
  `nets[].same_net_as` tie whose two names do **not** share an electrical
  island in this layout: the spec says they are one net, and the layout
  does not draw the tie. Reported once per declared pair, carrying the pair
  in `net`/`other_net` exactly as `erc.supply_short` does. When one of the
  two names matches no labelled geometry at all, the description names it
  (that name also reports its own `erc.unconnected_net`; the tie is
  unsatisfied either way, and a reader grading the *pair* should not have
  to infer that from a finding about a different rule). This is the rule
  that makes a deliberate tie gradeable rather than merely suppressible:
  without it, declaring the tie would only remove a finding, leaving the
  tied conductor no better covered than not declaring the second name at
  all.
- **`erc.unlabelled_conductor`** (issue #2524) — a declared `nets[]` entry
  that owns `stackup` roles (`nets[].roles`, issue #2510) on which some
  conductor is reachable from **no label at all**: the severed
  single-label rail's orphan `erc.unconnected_net` structurally cannot see
  (see "`erc.unconnected_net` counts labelled islands, not conductor
  islands" below). Its own rule id rather than a reason on
  `erc.unconnected_net`, because the condition is materially different — a
  *partially* labelled net with an unreached remainder, versus no
  connectivity to the label at all — and a caller filtering or suppressing
  per rule must be able to tell them apart. Reported **once per claimant**
  of the role, matching the granularity of the `nets[].unlabelled_islands`
  field it is derived from. Entirely opt-in: the measurement exists only
  where `roles` was declared, so no spec written before #2510 can acquire
  this finding. Legitimate unlabelled conductor on an owned role is
  declared away with `nets[].unlabelled_allowed_boxes` — see "Measuring the
  unlabelled remainder" below for the escape hatch and the decision behind
  gating it at all. Since issue #4374 the finding carries `islands[]`: one
  entry per surviving (post-carve-out) unlabelled cluster, in the
  `erc.unconnected_net` entry shape (`bbox`, `layer`, `shape_count`) plus
  `kind` — `"device_connected"` (the cluster drives a gate) or `"floating"`
  — so the reporter can locate each island without rebuilding connectivity.
  `nets[].unlabelled_allow_device_connected` excuses the former.
- **`erc.missing_conductor`** identifies each region of an expected footprint
  where the role has no conductor. A gap in a strap produces a finding at the gap.
- **`erc.unreachable_conductor`** identifies drawn conductor inside the footprint
  that has no electrical path to the declared net's label. An isolated fragment
  carrying another label still qualifies. ERC resolves connectivity on the full
  graph, including paths through vias and metal outside the boxes, then clips
  the measurement to the footprint. Both footprint rules report one finding
  per merged discrepancy region, with the net name, stackup role in `layer`
  and bounding box in raw database units.
- **`erc.missing_tie`** — for every physically distinct well/tub shape
  (one per merged polygon of a `ties[]` entry's `well_layer` — narrowed to
  the shapes its class selection keeps —
  `well_requires`/`well_excludes`, issue #2339, or
  `well_requires_boxes`/`well_excludes_boxes`, issue #2540 — or of its
  asserted `well_boxes`, issue #2255, for a block that draws none), a tap must
  be drawn inside it (`tap_layer`, narrowed by `tap_requires`) *and* at
  least one such tap must be electrically connected — via the tie
  connectivity graph, where the tap is wired to `connect_to`'s `stackup`
  region during registration — to the declared `net`. Both failure modes
  (no tap drawn at all, or taps present but none reaching the declared
  net) are reported under this one rule id. A well holding several taps
  passes as soon as *one* of them reaches the net; see "Well/tap
  connectivity" above for what this check does and does not model.
- **`erc.supply_domain`** (issue #8931) — an NCOMP in DNWELL outside
  LVPWELL is contacted by a net other than the rail bound to its foundry
  row (`DF.15a` inside Dualgate, `DF.15b` outside), or by a net that cannot
  be confirmed (`net_unnamed` / `net_unresolved`, the two *unknown*
  states). Opt-in: only a spec that declares `rail_bindings` with `--deck
  gf180mcu` can produce it. Each finding names the `foundry_rule`, the
  `instance` and the `bound_rail`; an NCOMP under a marked 10 V device is
  never reported, only skipped — see "Deep-well supply assignments" above.

### `erc.unconnected_net` counts labelled islands, not conductor islands (issue #2497)

**The rule detects a split only among *labelled* islands. A single-label
net's clean verdict is therefore not evidence against a severed rail.**

`erc.unconnected_net` is implemented by collecting every extracted net whose
label set includes the declared name, and grading that count against
`nets[].islands`. The count is the number of islands **carrying the label**,
which equals the number of electrical islands the net's conductor geometry
forms only when the stream labels every piece. A stream that draws **one**
text per net — normal for a hand-built or generated analog block, where the
label names a port rather than annotating every rail segment — cannot report
the failure this rule exists to catch:

| Stream | Islands carrying the label | Verdict |
|--------|----------------------------|---------|
| one label, rail intact | 1 | clean (correct) |
| one label, rail severed in two | 1 | **clean** — the orphaned piece is unlabelled, so it is not a match and is invisible to the rule |
| two labels, rail severed in two | 2 | `erc.unconnected_net` (correct) |

The middle row is the bound. Removing the via role that joins two routing
layers — which genuinely severs every rail at every layer change — produces
**no** `erc.unconnected_net` at all on a single-label block. In the run that
motivated this section the defect surfaced only on `erc.missing_tie`, and
only because the taps happened to sit on the far side of the cut from the
labelled island; had they been on the labelled side, the severed rail would
have graded entirely clean.

So the "exactly one electrical island per declared supply" property — the
one `klt signoff`'s T1 item 11 quotes verbatim — rests, as graded today, on
a stream property nobody declares: **how many islands of that net carry its
label**.

Since issue #2497 the report makes the measurement explicit instead of
leaving it unstated. Every declared net gets a `nets[]` entry carrying the
count the verdict was decided on, including when it passed:

```json
"nets": [
  {"name": "VDD", "matched_islands": 1, "expected_islands": 1},
  {"name": "VSS", "matched_islands": 2, "expected_islands": 2}
]
```

- `matched_islands` is the count **over labelled islands**. A committed
  clean report can now be audited — "this `1` was measured over the
  declared label, not over the whole net" — without re-deriving the
  connectivity graph from the stream.
- `expected_islands` echoes the entry's own `nets[].islands` declaration
  (issue #2400, default 1), so the grading comparison is readable from the
  report alone.
- This is **reporting only**: it changes no verdict. A severed
  single-label rail still grades clean — the rule genuinely sees one
  labelled island — and the field is what makes that bound visible rather
  than removing it.

#### Measuring the unlabelled remainder (`nets[].roles`, issues #2510/#2524)

`matched_islands` makes the bound visible; it does not remove it. The
quantity the rule actually wants to be zero is the net's conductor geometry
**not reachable from any label**. That is measurable only once something
says which geometry is the net's: a severed orphan does not touch the
labelled piece (that is what "severed" means), so nothing in the extracted
graph associates it with the net, and an ordinary routing layer carries many
unrelated — often unlabelled — nets, so "every unlabelled shape on the
layer" would be a large, meaningless number on a correct layout.

The attribution therefore comes from the spec. A net that declares
`nets[].roles` asserts it owns those `stackup` roles outright, and its
`nets[]` entry then reports the unlabelled conductor on exactly those roles:

```json
"nets": [
  {"name": "VDD", "matched_islands": 1, "expected_islands": 1,
   "roles": ["met4"], "unlabelled_islands": 1, "unlabelled_area_um2": 812.5,
   "unlabelled_bbox": {"left": 140000, "bottom": 0, "right": 145000, "top": 162500},
   "unlabelled_allowed_islands": 0},
  {"name": "VSS", "matched_islands": 1, "expected_islands": 1,
   "roles": [], "unlabelled_islands": null, "unlabelled_area_um2": null,
   "unlabelled_bbox": null, "unlabelled_allowed_islands": null}
]
```

Here `VDD` still grades clean on `erc.unconnected_net` (one labelled
island), but the remainder shows the severed piece and where it is — and
since issue #2524 it also fails, as `erc.unlabelled_conductor`. Label
the orphan too and the remainder drops to `0` while `erc.unconnected_net`
fires instead — the third row of the table above. `VSS` declared no roles,
so its remainder is `null` (not measured), never a guessed `0`, and it can
never acquire the finding.

This **closes the bound for a net that declares truthful ownership, and only
for it**. What the scoping decides, deliberately:

- **Another labelled net on an owned role is not remainder.** It is
  reachable from a label, so two declared nets sharing one physical layer
  never count each other's labelled geometry. (A labelled conductor touching
  this net is a short — `erc.supply_short`'s territory, not this field's.)
- **An unlabelled island on a role several nets claim is reported under
  each claimant.** Having no label, it cannot be attributed to one of them;
  assigning it to none would recreate the silent case.
- **Every unlabelled shape on an owned role counts** — including unlabelled
  dummy/fill conductor, or an unrelated unlabelled net, if the ownership
  claim is not actually true of the stream. Where the role legitimately
  carries some, declare it with `nets[].unlabelled_allowed_boxes` — see
  "The remainder gates" below.
- **A cross-layer cut** (a missing via severing one routing layer from the
  next) is caught only when the orphaned side lies on an owned role.
- `unlabelled_area_um2` sums each owned role's merged remainder area (two
  owned roles stacked over one another are two conductors, not one plan-view
  area); `unlabelled_islands` counts distinct unlabelled electrical islands
  with geometry on any owned role (one spanning two owned roles through a via
  counts once).

##### The remainder gates: `erc.unlabelled_conductor` and its escape hatch (issue #2524)

Issue #2510 shipped the measurement above as **reporting only** and left
"should a non-zero remainder be a finding" as an explicit open decision,
because a stream drawing legitimate unlabelled fill on an owned role would
otherwise fail on a correct layout. **Issue #2524 takes that decision: it
gates.** A remainder that survives the entry's own declared carve-out is
`erc.unlabelled_conductor`, and it counts toward `erc_finding_count` /
`erc_status` / the exit code like any other finding. Four sub-decisions, each
deliberate:

- **A new rule id, not a new reason on `erc.unconnected_net`.** The two
  conditions are materially different — a *partially* labelled net with an
  unreached remainder, versus no connectivity to the declared label at all
  (or the wrong number of labelled islands) — and folding them into one
  rule's reasons would cost every caller who filters or suppresses per rule
  the ability to tell them apart. Adding a rule id is an additive
  value-set change under [`docs/json-contract.md`](../json-contract.md), not
  a `schema_version` bump — the same latitude `erc.expected_short_missing`
  (issue #2463) took.
- **Opt-in by construction.** The finding is reachable only where
  `nets[].roles` was declared, which is also the only condition under which
  the measurement exists at all. A spec written before #2510 grades
  byte-identically: its remainder is still `null`, and no verdict moves.
- **The escape hatch is a declared carve-out**,
  `nets[].unlabelled_allowed_boxes` — the same shape as `devices[]` (see
  "Device bodies are not wires" above) one level up. The caller names the
  regions on the owned roles where unlabelled conductor is expected, those
  regions are subtracted before the rule is evaluated, and what the
  declaration **actually** removed is echoed in
  `provenance.net_exclusions`. There is deliberately **no** auto-detection
  of fill today — the exclusion is only ever the caller's explicit,
  auditable word — and should a future `--deck`-driven fill-marker
  auto-detection be added, an explicit declaration takes precedence over it,
  the same direction `devices[]`' `superseded_by` already records. This is
  what makes gating safe:
  the alternative for a role carrying real fill was an unownable role (no
  measurement at all) or a permanent finding on a correct layout.
- **One finding per claimant, not one per role.** A shared unlabelled island
  is already reported under *each* net claiming the role (above), so the
  finding matches that granularity rather than deduplicating: a finding
  shaped differently from the field it is derived from would make the two
  disagree for no reader's benefit, and each claimant's finding is
  independently accurate.

```json
"nets": [
  {"name": "VDD", "matched_islands": 1, "expected_islands": 1,
   "roles": ["li1"], "unlabelled_islands": 2, "unlabelled_area_um2": 2.0,
   "unlabelled_bbox": {"left": 0, "bottom": 0, "right": 9000, "top": 1000},
   "unlabelled_allowed_islands": 1}
],
"provenance": {
  "net_exclusions": [
    {"net": "VDD", "boxes": [[-0.5, -0.5, 1.5, 1.5]],
     "excluded_islands": 1, "excluded_area_um2": 1.0}
  ]
}
```

Two unlabelled islands were measured on the role `VDD` owns; the declared
box covers one of them (a fill strap), so one finding fires for the other
(the severed orphan). Note what the report does *not* do:

- **The three `unlabelled_*` values stay the raw measurement.**
  `unlabelled_islands: 0` goes on meaning exactly what #2510 documented —
  every piece of conductor on the owned roles is reachable from a label —
  rather than weakening to "…or was excluded". What the carve-out removed
  is reported separately as `unlabelled_allowed_islands`.
- **Exclusion is per island, not per area.** An island survives unless
  *all* of its geometry on the owned roles falls inside the declared boxes,
  so a fill declaration that happens to overlap a real severed orphan
  cannot silence it. `provenance.net_exclusions[].excluded_area_um2` still
  reports the partial bite, so the overlap is visible rather than implied.
- **A declaration that removed nothing is still echoed**, with zeroes — the
  same falsifiability bar `provenance.devices[].body_area_um2 == 0.0` is
  held to (issue #2226). A mis-transcribed coordinate or a fill region that
  moved is distinguishable from a box that bit.

**What to do about it.** Where you cannot declare truthful role ownership,
the coverage this rule gives you is still bounded by your own stream:

- **Label every piece you expect to be one net.** A second text on what
  should be the same rail costs nothing and converts the middle row above
  into the third row — the finding fires, with both islands located.
- **Declare `nets[].islands` deliberately** (issue #2400) rather than
  leaving the default to stand in for "I checked". A declared count is
  falsifiable in both directions; an undeclared one only says "1 label was
  found once".
- **Do not cite a clean `erc.unconnected_net` as a severed-rail negative**
  in a sign-off narrative for a single-label block. Cite
  `nets[].matched_islands` alongside it so the reader can see the bound —
  or, where the net owns its roles, cite `nets[].unlabelled_islands: 0`,
  which is the severed-rail negative. `klt signoff`'s T1 item 11 does this
  for you since issue #2524: a met item's citation carries
  `power_delivery.supply_unlabelled_islands` per declared supply that owns
  its roles (`{}` when none did — the honest "not measured", never a
  fabricated zero).

### Locating the islands of a multi-island `erc.unconnected_net` (issue #2194)

"This net resolves to 3 islands" is the alarm, not the answer: the islands
are not interchangeable, and one finding can cover both a genuine
floating-supply defect and a false positive (see "Known false-positive:
diffusion/well continuity is not modeled" above) on the same net. So a
multi-island finding carries the islands themselves:

```json
{
  "rule": "erc.unconnected_net",
  "description": "declared net 'VDD' resolves to 3 disconnected electrical islands (expected exactly one)",
  "net": "VDD",
  "other_net": null,
  "gate_id": null,
  "layer": null,
  "bbox": {"left": 5000, "bottom": 0, "right": 21000, "top": 1000},
  "islands": [
    {"bbox": {"left": 5000, "bottom": 0, "right": 6000, "top": 1000}, "layer": "li1", "shape_count": 1},
    {"bbox": {"left": 8000, "bottom": 0, "right": 11000, "top": 1000}, "layer": "poly", "shape_count": 2},
    {"bbox": {"left": 20000, "bottom": 0, "right": 21000, "top": 1000}, "layer": "li1", "shape_count": 1}
  ]
}
```

- `islands[]` has one entry per island, in the same order `klt erc` walks
  them internally (ascending KLayout cluster id) — deterministic for a
  given layout and spec, so two runs of the same input list them the same
  way.
- `islands[].bbox` is the island's whole extent, unioned across every
  `stackup` role it has geometry on, in the same raw-database-unit
  `{"left", "bottom", "right", "top"}` convention as `klt drc`'s
  `violations[].bbox`. It is what you point a layout viewer at.
- `islands[].layer` names the `stackup` role carrying the most of that
  island's area (ties broken by stackup order) — the single most useful
  layer to open first, not an exhaustive list of the roles it touches.
- `islands[].shape_count` is the number of merged polygons across those
  roles, which separates a one-shape orphan stub from a whole sub-block
  that failed to strap up.
- The finding's own top-level `bbox` is the box spanning every island, so a
  caller that only reads `bbox` still lands in the right part of the block.

`islands` is `null` for every other finding — including the *zero*-match
`erc.unconnected_net` case, which has no geometry to point at at all.

Because each island is located, two reports of the same net can be diffed:
going from 3 islands to 2 now says *which* island was resolved, instead of
leaving "the fix worked" and "the fix broke something else and merged a
different pair" indistinguishable.

When the entry declares `nets[].islands` (issue #2400), the same payload
appears on a declared-count mismatch — the "expected exactly" phrase in
the description carries the declared count (e.g.
`"… resolves to 3 disconnected electrical islands (expected exactly 2)"`
for a declared 2 whose layout carries 3), and a declared 2 that later
*merges* to 1 reports `"… resolves to 1 disconnected electrical island
(expected exactly 2)"` with `islands[]` locating the survivor. A declared
count that matches the actual islands produces no finding at all.

### Locating a metal `erc.supply_short` (issue #10716)

"Two supplies are shorted" is the alarm, not the answer. On a routed block
the merged net spans the whole die, and the finding used to stop there:
`layer`, `bbox` and `islands` were `null`, so finding the bridge meant
bisecting the layout by hand. A metal short (`via: "metal"`) now carries a
location:

```json
{
  "rule": "erc.supply_short",
  "description": "declared nets 'VDD' and 'VSS' are electrically the same net (shorted together)",
  "net": "VDD",
  "other_net": "VSS",
  "gate_id": null,
  "layer": "met1",
  "bbox": {"left": 0, "bottom": 0, "right": 100000, "top": 2500},
  "islands": null,
  "via": "metal",
  "labels": [
    {"net": "VDD", "layer": "met1", "x": 1000, "y": 1000},
    {"net": "VSS", "layer": "met1", "x": 99000, "y": 1000}
  ],
  "label_count": 2,
  "path": [
    {"layer": "met1", "bbox": {"left": 0, "bottom": 0, "right": 70000, "top": 2500}},
    {"layer": "met1", "bbox": {"left": 70000, "bottom": 1000, "right": 70300, "top": 1500}},
    {"layer": "met1", "bbox": {"left": 70300, "bottom": 0, "right": 100000, "top": 2500}}
  ],
  "path_shape_count": 3,
  "path_bbox": {"left": 0, "bottom": 0, "right": 100000, "top": 2500}
}
```

- `bbox` and `layer` follow the `erc.unconnected_net` island convention:
  the whole merged island's extent, and the `stackup` role carrying most of
  its area (ties broken by stackup order). `islands` stays `null` — the two
  names share one island, so there is nothing to list.
- `labels` gives the label positions of `net`, then of `other_net`, on that
  island. Within a name, the label the path runs from (or to) comes first
  and the rest follow by position. At most 16 labels per name are listed and
  `label_count` gives the true total: a block that labels the rail in every
  cell carries thousands.
- `path` is *a* shortest conductor path between a label of `net` and a label
  of `other_net`, taking the closest pair over all their labels, as the
  shapes it crosses in order from `net`'s label to `other_net`'s. Each
  entry's `layer` is the shape's role — a `stackup` name, or a `vias[]`
  name for the via shape a path crossing layers includes — and `bbox` its
  box. `path_shape_count` is the path's length and `path_bbox` the box
  spanning it, the part of the island to open first. A path longer than 256
  shapes keeps its first and its last 128.
- "Shortest" counts shapes, not micrometres: a wide strap and a 0.3 µm
  bridge each cost one, so the path is the one crossing the fewest drawn
  shapes, and "closest pair" is the pair joined by the fewest. Shapes conduct
  where they overlap or touch on one role, and where a `vias[]` shape
  overlaps a role it sits between — the connectivity graph `klt erc` already
  extracts, from which a `devices[]` body has been removed. No path
  therefore crosses a removed body.

The path narrows the search. It does not say which shape on it is the
mistake, and a layout with several bridges still gets one path.

Shapes are listed as the connectivity graph holds them, which is not always
one entry per drawn shape. KLayout splits larger non-rectangular polygons, so
an L-shaped wire can appear as two entries. A role carrying a `devices[]` cut
is registered merged ("Device bodies are not wires" above), so on that role
the path is made of merged polygons and is coarser than the drawn shapes. When
no conductor path between the labels can be walked, `path`,
`path_shape_count` and `path_bbox` are `null` and the island and the labels
still locate the short. Two shapes meeting at a single point are one case:
`klt erc` connects them, but the path search can miss the contact, mostly on a
slanted edge, and then the path is `null` or longer than the shortest one.
Two runs on the same input report the same location.
`erc.multiply_driven_net` comes from the same check and is not located: its
`layer` and `bbox` stay `null`.

A report committed before this change reads `drifted` under `--check
--rerun` once it carries a metal short: `erc_findings[<n>].bbox` goes from
`null` to a box, and the finding gains the keys above.

The text output prints the location too:

```
  [erc.supply_short] VDD: declared nets 'VDD' and 'VSS' are electrically the same net (shorted together)
    shorted island: (0,0)-(100000,2500)  layer=met1
    labels: VDD (1000,1000) on met1 -> VSS (99000,1000) on met1  (2 on the island)
    path: 3 shapes over (0,0)-(100000,2500)
      met1 (0,0)-(70000,2500)
      met1 (70000,1000)-(70300,1500)
      met1 (70300,0)-(100000,2500)
```

### Declaring a deliberate tie (`nets[].same_net_as`, issue #2463)

`klt erc` is the one verb that can answer "are these two labelled
conductors joined **in metal**?" — the extraction deck's own globals would
join two supply names regardless. That makes "these two labels are one net"
a *measurement*, not a defect; but until this key the only way to obtain it
was to keep a second, ungraded copy of the spec with the extra name added
and read its `erc.supply_short` as a positive result.

A spec states the intent instead:

```json
"nets": [
  { "name": "VSS", "kind": "supply" },
  { "name": "SUB_VSS", "kind": "supply", "same_net_as": "VSS" }
]
```

and gets a graded assertion in the same report the rest of signoff reads:

| Layout | Finding |
| ------ | ------- |
| `VSS` and `SUB_VSS` land on one conductor (the tie is drawn) | none — this pair is the design |
| they land on separate conductors | `erc.expected_short_missing` naming the pair |
| `SUB_VSS` is not labelled anywhere | `erc.expected_short_missing` (naming the absent side) **and** that name's own `erc.unconnected_net` |
| a third declared name (`VDD`) lands on the tied conductor | `erc.supply_short` for `VDD`/`VSS` **and** `VDD`/`SUB_VSS`, unchanged |

Both directions are graded, so the one spec can be the report of record:
the tie can no longer be silently cut (that is a finding), and a correct
layout is no longer permanently red (that is a pass).

### The islands a tie group falls into (`same_net_groups`, issue #11204)

`erc.expected_short_missing` is graded one declared pair at a time and
`nets[].matched_islands` one name at a time, so neither states how many
islands a tied group falls into or which of its names share one. With `A`
and `B` both declared `same_net_as: VSS`, three layouts read:

| Layout | `erc_status` | `erc.expected_short_missing` | `matched_islands` (`VSS`, `A`, `B`) | `same_net_groups[0].island_count` |
| --- | --- | --- | --- | --- |
| `VSS` alone; `A` and `B` on one bar | `violations` | (`A`,`VSS`) and (`B`,`VSS`) | 1, 1, 1 | 2 |
| all three on separate bars | `violations` | the same two findings | 1, 1, 1 | 3 |
| `VSS` with `islands: 2`, sharing a bar with each of `A` and `B` | **`clean`** | none | 2, 1, 1 | 2 |

The first two rows are indistinguishable without `same_net_groups`. The
third is `clean` while split: each pair is satisfied by sharing any *one*
island, so a declared multi-domain name can tie every alias and still be
several nets.

Every report therefore carries `same_net_groups`, finding or not:

```json
"same_net_groups": [
  {"members": ["VSS", "A", "B"], "island_count": 2, "islands": [["VSS", "A"], ["VSS", "B"]]}
]
```

- One entry per `nets[].same_net_as` group — the transitive closure, so the
  chain `B: same_net_as A`, `C: same_net_as A` is one entry — in the spec
  order of each group's first-declared member. `[]` when the spec declares
  no `same_net_as`.
- `members` lists the group's names in spec order. A name on no island is
  the text of no label on any extracted conductor; it stays in `members`
  rather than being dropped.
- `island_count` is the number of distinct labelled islands across all
  members: an island two names share counts once, and a name with several
  islands contributes each. It always equals the length of `islands`.
- `islands` lists the member names on each island, in spec order within an
  island, the islands sorted by those names.

"These N labels are one net" is therefore the positive statement
`island_count == 1` with `islands == [members]`. A count above one says how
many nets the group falls into and which names are still joined — the
question a single `erc.expected_short_missing` on a three-member chain
leaves open, since it names only the one unsatisfied pair.

**A member is on an island when a label drawn on it reads exactly that
name.** The extractor's display name of a net comma-joins its labels and is
`$N` for a net with none, so one label reading `A,B` puts neither `A` nor `B`
on an island, and a declared `$1` matches only a label reading `$1`.
`nets[].matched_islands` and the connectivity checks in `erc_findings` split
the display name at commas. A single label reading `A,B` can count toward
`A` and `B` while the declared name `A,B` has no match. An unlabelled island
can also count toward a declared net when its generated name, such as `$1`,
matches the declaration.

**The count is over labelled islands**, as
`nets[].matched_islands` is, and under its bound (see
"`erc.unconnected_net` counts labelled islands, not conductor islands"
above): a severed piece that carries no label is not an island here either,
so label every piece of a rail you want counted. And it is over the
**drawn-conductor graph** alone: a pair the substrate pass finds joined only
through the substrate is listed in `provenance.substrate_declared_joins` and
reports no `erc.expected_short_missing`, yet its two islands stay separate
here — `island_count: 2` with no finding says "one net through the
substrate, two in metal".

This is **reporting only**: no finding, `erc_status`, `status`,
`erc_coverage` or exit code reads it. `--format text` prints one line per
group after the `declared nets` block, plus the members on each island
whenever the group is not one island carrying every member. Both lists use
JSON arrays of quoted names, so `["A,B"]` and `["A", "B"]` read distinctly.

```
same_net_groups: 1
  ["VSS", "A", "B"]: island_count=2
    island 1: ["VSS", "A"]
    island 2: ["VSS", "B"]
```

Additive: no `schema_version` bump.

## Recipe: supply-rail continuity and well ties across abutting cells

There is no dedicated rail-check verb: a row or ring of abutting cells is
checked by composing `nets[]` (`kind: "supply"`) and `ties[]`. Tested by
`tests/test_erc.py::test_rail_recipe_*` on a three-cell abutted row (each
cell draws a `li1` rail segment labelled with its rail name, plus an `nwell`
with a tap strapped to the rail).

```json
{
  "stackup": [
    { "name": "poly", "layer": "1/0", "role": "gate" },
    { "name": "li1", "layer": "3/0", "label_layer": "3/5" }
  ],
  "nets": [{ "name": "VDD", "kind": "supply" }],
  "ties": [
    {
      "name": "nwell_tie",
      "well_layer": "10/0",
      "tap_layer": "11/0",
      "tap_is_dedicated": true,
      "connect_to": "li1",
      "net": "VDD"
    }
  ]
}
```

```
klt erc row.gds spec.json --top TOP --format json
```

Add one `nets[]` entry per rail (`VSS`, ...). `tap_is_dedicated` is
required whenever `tap_layer` is the only thing marking a tap; without it the
tie is *skipped* (`degenerate_tap_declaration`) and `erc_status` reads
`clean_partial` — see "Well/tap connectivity" above.

| Case | `erc_status` | Findings |
| ---- | ------------ | -------- |
| (a) clean row | `clean` | none; `nets[].matched_islands == 1` |
| (b) rail cut at an abutment | `violations` | `erc.unconnected_net` on `VDD`, "2 disconnected electrical islands"; `islands[].bbox` straddle the break |
| (c) a cell's rail labelled `VSS` but drawn continuous with `VDD` | `violations` | `erc.supply_short` (`net`/`other_net` = the two names), when both are declared `kind: "supply"` |
| (d) a well with no tap | `violations` | `erc.missing_tie`, "no 'nwell_tie' tap contact drawn" (a tap not reaching `VDD` reports "not connected to declared net") |

Use `erc_status` to gate rail continuity and well ties. Case (a) has no gate
geometry and no connectivity findings. It reports `erc_status: "clean"`,
but antenna coverage records `no_gates` and the CLI returns
`status: "not_checked"` (exit `4`) even with a `li1` spec limit or
`--pdk sky130`. Each of (b)–(d) has a connectivity finding and exits `3`.

For example, consider a layout with one connected gate, no ERC findings,
and several requested metal levels. If its spec supplies an `antenna_limits`
entry for `met1` alone, a run without `--pdk` grades just that level. A
passing `met1` ratio gives `clean_partial` (exit `0`). Exceeding its limit
gives `violations` (exit `3`).

**What this does not see** — do not read a clean row as proof of continuity:

- **Unlabelled cells.** Only *labelled* islands are counted
  ("`erc.unconnected_net` counts labelled islands, not conductor islands"). A
  cut that orphans a segment carrying no label reads clean on the rail check
  (its tap, if any, still trips `erc.missing_tie`). Label the rail in every
  cell, or declare `nets[].roles: ["li1"]` so the unlabelled remainder fails as
  `erc.unlabelled_conductor`.
- **Rails strapped through well body.** Continuity that exists only through
  diffusion/well is not modelled and shows as a false multi-island finding
  ("Known false-positive: diffusion/well continuity is not modeled"); declare
  `nets[].islands` or cross-check with `klt lvs`.
- **A rail broken on a layer the spec does not declare**, or bridged only by a
  via missing from `vias[]`.
- **Spacing** of taps from devices — see [`klt tap-distance`](tap-distance.md).

## Antenna-ratio verdict (Phase 1b, issue #860)

For every non-gate `stackup` level (`stackup[1:]` — the gate role itself,
`stackup[0]`, has its own opt-in rule; see below), `klt erc` derives
`antenna_ratio = cumulative_area_um2 / gate_area_um2` and, when `--pdk` is
given, compares it against that PDK's real antenna-ratio limit for the
level's own role `name`:

- **`verdict: "pass"`** — `antenna_ratio <= antenna_ratio_max`.
- **`verdict: "violate"`** — `antenna_ratio > antenna_ratio_max`.
- **`verdict: "unchecked"`** — no limit was available for this level, so
  `antenna_ratio` is still reported, just with nothing to compare it
  against. The limit comes from the spec's `antenna_limits` entry for
  this level's layer (issue #4090, see "Caller-supplied antenna limits"
  below), else from the `--pdk` table, so the level is `"unchecked"` when
  neither supplies one: `--pdk` omitted leaves every level `"unchecked"`
  only when the spec carries no `antenna_limits` entry (a spec entry
  grades its layer with no `--pdk` at all), and a role whose `name`
  matches nothing the selected PDK's table defines (see "Sky130
  antenna-ratio limits" below for the exact names it recognises) stays
  `"unchecked"` unless a spec entry supplies its limit. A
  `--findings-only` run (issue #2219) is `"unchecked"` everywhere
  whatever limits exist, and there `antenna_ratio` is `null` as well —
  the accumulation it would be derived from was never performed. See
  "Findings-only runs" below. An exempt declared-supply gate (issue
  #9453) has that same shape at every level — see "Declared-supply gate
  nets are exempt" below.

**The gate role itself (`stackup[0]`) is `"unchecked"` unless the spec sets
`gate_antenna`.** Its `antenna_ratio` in that case is the cumulative-area one:
trivially `1.0` without `active_layer` (`cumulative_area_um2 ==
gate_area_um2` by construction), and larger with it, since `levels[0]` still
reports the net's *raw* poly area while `gate_area_um2` is the smaller
`poly ∩ diff` (see "Gate area: `poly ∩ diff` vs. raw poly area" above). The
PDK's own gate-layer rule measures a different quantity, poly *perimeter*, so
neither number is compared with it. See
[Gate-layer perimeter rule](#gate-layer-perimeter-rule-gate_antenna-issue-11774)
to have it graded.

Each `gates[]` entry also reports an aggregate `antenna_verdict`, rolled up
from its *graded* levels: `levels[1:]`, plus `levels[0]` when the spec sets
`gate_antenna`. Without it the gate role never counts towards coverage here:

- **`antenna_verdict: "violate"`** — at least one graded level violates.
  Wins outright regardless of any other level's coverage.
- **`antenna_verdict: "pass_partial"`** (issue #1997) — no graded level
  violates, at least one graded level passed, but at least one other
  graded level is `"unchecked"` — a genuine coverage gap, not a clean
  bill of health. The canonical example: a full sky130 stack through met5,
  since sky130's own antenna-ratio table (below) has no met3/met4/met5
  entries at all — from the table alone only li1/met1/met2 are graded, so
  a stack that also declares met3-5 and does not supply their limits
  through the spec's `antenna_limits` reports `"pass_partial"`, never a
  plain `"pass"`, unless every graded level's role happens to be one the
  table covers.
- **`antenna_verdict: "pass"`** — every graded level was actually compared
  against a limit, and none violated. Reserved for a spec whose `stackup`
  declares only roles the selected PDK's table covers (or when every
  declared role's antenna ratio is otherwise fully graded).
- **`antenna_verdict: "unchecked"`** — no graded level of this gate was
  ever compared against a limit at all: neither a `--pdk` table nor a
  spec `antenna_limits` entry (issue #4090) gives any of its roles a
  limit — e.g. `--pdk` omitted *and* no applicable spec entry, when
  every level comes back `"unchecked"` (a spec entry alone is enough to
  grade its level and move the verdict to `pass`, `pass_partial` or
  `violate`) — or `--findings-only` skipped the accumulation outright.
  Also the verdict of an exempt declared-supply gate — see below.

### Declared-supply gate nets are exempt (issue #9453)

A gate net that is a **declared supply** is not graded. A constant-bind
(tie) cell such as `sky130_fd_sc_hd__conb_1` ties its output to the supply
rail inside the cell, so after extraction every gate the constant drives
sits on the rail itself and inherits the rail's conductor area: the
cumulative-area ratio is the whole supply grid over one gate, a
deterministic `violate` that no routing can clear. The ratio is also the
wrong question for a supply — a rail is tied to diffusion by construction
(taps, driver diffusion) — so `klt erc` exempts it. Only the opt-in
[gate-layer rule](#gate-layer-perimeter-rule-gate_antenna-issue-11774), which
is judged before either exists, still applies to such a gate.

A gate net is a declared supply when any of its labels is a `nets[]` entry
with `"kind": "supply"`, or is tied to one by `nets[].same_net_as` (the
same transitive grouping the short rules use — a label the spec declares
to *be* the supply exempts exactly as the supply's own label does). A
supply declared for some *other* net exempts nothing, and a net declared
`"kind": "signal"` is graded as before: the exemption follows the
declaration, never the label text.

For an exempt gate, `gates[]` keeps the entry — it is still a gate, and
`erc.floating_gate` still covers it — with:

- `antenna_exemption`: `{"reason": "supply_net", "nets": [<the supply
  declaration(s) the match rests on, sorted>]}` — absent on every graded
  gate.
- `antenna_verdict: "unchecked"`, and every `levels[]` entry `null` /
  `"unchecked"` / `remedy: null`, exactly the `--findings-only` shape: the
  accumulation was not performed, which also spares the rail-wide area
  measurement. (`gate_antenna` changes the gate level alone, as described
  under its own section.)
- One `coverage.inapplicable` record, id `antenna:["<gate_id>"]`, reason
  `supply_net`, `count` = the gate's `levels[]` length (one less under
  `gate_antenna`). **Inapplicable, not
  skipped**: no requested antenna work failed to run, so an exemption never
  turns `clean` into `clean_partial`; a run in which *every* gate is exempt
  grades no antenna level, so it reports `not_checked` (exit 4) with
  `nothing_checked_reasons: ["supply_net"]` only when `erc_findings` is empty
  — any finding gives `violations` (exit 3) instead.

The exemption needs no `--pdk` — it is a property of the net, not of the
limit table — and `--findings-only` reports are unchanged, since nothing is
graded there to exempt. It moves no `erc_findings` and no `nets[]` entry:
an undeclared supply is still a `violate`, and a declared supply whose
label the layout never draws is still `erc.unconnected_net`. The text
rendering names it on the gate line (`antenna_exemption=supply_net (VPWR)`)
and per level (`accumulation skipped (supply_net)`), where a `--findings-only`
run says `(--findings-only)`.

### Gate-layer perimeter rule (`gate_antenna`, issue #11774)

sky130's `.poly.1` limits **poly perimeter area / gate area** to 50. The
cumulative-area ratio the metal levels use cannot express it: a long poly run
on a small gate passes `li1`'s 75 while breaking the poly rule. Opt in with a
top-level spec object:

```json
"gate_antenna": {}
```

and `levels[0]` is graded on

```
antenna_ratio = perimeter × thickness / gate area
```

The verdict compares the unrounded ratio with the limit. The JSON rounds
`antenna_ratio` to six decimal places, so a small excess can display as the limit.

With `--pdk sky130`, `{}` uses the built-in values: limit 50 and film
thickness 0.180 µm, the `Max EA/A w/o diode` and `FLT` columns of the
`.poly.1` row in
[table Ia](https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv)
(the same in tables Ia, Ib, Ic, Ie and Ig). Either value can be supplied or
overridden, and then `source` is required and cited in the report:

```json
"gate_antenna": { "thickness_um": 0.18, "max_ratio": 50, "source": "<citation>" }
```

Both values given, no `--pdk` is needed. A requested rule that cannot be
evaluated is never a pass: the level stays `"unchecked"`, lands in
`coverage.skipped` and makes an otherwise passing gate `pass_partial`. The
reason is in `levels[0].gate_antenna.unavailable_reason`:

| `unavailable_reason` | Meaning |
| -------------------- | ------- |
| `missing_antenna_pdk` | No limit: `--pdk` omitted and no `max_ratio`. |
| `missing_antenna_limit` | No limit: the `--pdk` has no built-in gate rule and no `max_ratio` is given. |
| `missing_film_thickness` | A limit but no `thickness_um`, built in or supplied. |
| `missing_active_layer` | `stackup[0].active_layer` is omitted, so gate area cannot be told from routing poly. |

**What is measured.** The rule's numerator is the sidewall of the
interconnect exposed while the layer is etched (`SW = PI × FLT`,
[`definitions.csv`](https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/definitions.csv);
[rules page](https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna.rst)),
its denominator the active gate area connected to it at that moment.

- **Each drawn gate-role polygon separately.** No contact or metal exists when
  poly is etched, so two polygons of one net joined only through `li1` are two
  antennas. A gate reports the **worst** polygon holding its gate oxide
  (`polygon_count` says how many there were); their perimeters are not summed,
  which would let a large gate dilute a failing one. A polygon of the net with
  no gate oxide on it is not counted.
- **Perimeter outside diffusion.** The outline of the field poly: the
  polygon's edges, hole edges included, that do not lie on or inside
  `active_layer`. This is what open_pdks' Magic antenna check counts for
  `.poly.1` (`antenna poly sidewall 50` in `sky130A.tech`, where poly over
  diffusion is transistor tiles, not `poly`).
- **Gate area** is the whole polygon's `poly ∩ diff`, so every finger of a
  multi-finger gate is in the denominator.
- **As drawn.** `devices[]` and `--deck` carve-outs do not apply to this
  measurement: a poly resistor body is etched in one piece with the poly it
  hangs from. `levels[0].step_area_um2` stays the carved net's area.

A violation is reported like any other (`antenna_verdict`, `status`, exit 3,
`coverage.checked`, `--omit-antenna-tables`). Its remedy is
`perimeter_reduction`: neither a diode nor a metal jump is connected when poly
is etched, and sky130's row has no diode factor. `--findings-only` grades no
antenna level and ignores `gate_antenna`, as it ignores `antenna_limits`.

**Declared-supply gates** ([exempt](#declared-supply-gate-nets-are-exempt-issue-9453)
on the metal levels) are graded at the gate level like any other: the exemption
rests on the rail's diffusion ties and conductor area, and neither is connected
when poly is etched. `levels[0]` then carries its measured areas, the other
levels stay `null`, and the gate's `antenna_verdict` leaves `"unchecked"` only
to report a `violate`.

**Without the opt-in** nothing above changes, and a `--pdk` run with a gate
says which gate rule it did not evaluate, whatever the metal levels say:

```json
"antenna_rules_not_evaluated": [
  { "pdk": "sky130", "layer": "poly", "rule": ".poly.1",
    "source": "<table URL>", "reason": "not_requested" }
]
```

`reason` is `not_requested`, `missing_active_layer`, or `not_built_in`. The
field is absent when the rule was evaluated, without `--pdk`, and when there
is no gate to grade.

**Not covered.** Only the gate role is graded on perimeter: `li1` and the
metals keep the cumulative-area comparison, although sky130 states their rules
on perimeter too. gf180mcu's `ANT.1` uses the whole Poly2 outline. The `Ant.a`
rule in SG13G2 and SG13CMOS5L uses an area ratio over field oxide. These runs
report `not_built_in` for the PDK's gate rule even when the spec supplies
`gate_antenna` values for the perimeter check.

### Sky130 antenna-ratio limits

`--pdk sky130` uses the real SkyWater sky130 antenna-rule table, "MAX_EGAR"
(maximum effective-area/gate-area ratio *without* an antenna diode),
transcribed from the official PDK repository's own published rule tables:
[`google/skywater-pdk`, `docs/rules/antenna/table-Ia-antenna-rules-s8d.csv`](https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv)
(the "Max EA/A w/o diode" column, fetched 2026-08-12).

| `stackup` role name | Limit | Source rule id |
| -------------------- | ----: | --------------- |
| gate role (`stackup[0]`) | 50, only with [`gate_antenna`](#gate-layer-perimeter-rule-gate_antenna-issue-11774) | `.poly.1` |
| `li1`                  | 75    | `.li.1`   |
| `met1`                 | 400   | `.met1.1` |
| `met2`                 | 400   | `.met2.1` |

These limits are **verified stack-invariant**: identical across every
sky130 metal-stack option table checked (S8D, S8P/SP8P/S8P-10R,
S8TM/S8TMC/S8TMA-5R, S8P12/S8PIR/S8PF-10R, S8TNV-5R —
`docs/rules/antenna/table-I{a,e,c,g,b}-antenna-rules-*.csv` in the same
repository), so this one table applies to every sky130 stack variant, not
just S8D specifically. **met3 and above are not in the table**, so on
`--pdk sky130` alone those levels stay `unchecked` — a candidate follow-on
for the built-in table, not a silent omission, matching
[`decks/sky130.py`](../../src/klayout_tools/decks/sky130.py)'s own
convention of calling out every deliberately-uncovered rule. Their limits
are *not* what varies by stack option (see below): every published
upper-metal limit is 400, the same as met1/met2. What varies is which rows
each stack option publishes, and `klt erc` does not know which stack option
a layout was fabricated for — so supply them per spec through
`antenna_limits`, as shown under "Upper metals" next and under
[Caller-supplied antenna limits](#caller-supplied-antenna-limits-antenna_limits-issue-4090).

`licon1`/`mcon`/`via1` also appear in the source table (`.licon.1`/
`.mcon.1`/`.via.1`) but can never produce a `levels[]` verdict here: those
are `klt erc` *via* roles (the spec's `vias[]` array), not `stackup`
roles, so they have no `levels[]` entry to attach one to.

#### Upper metals (`met3` and above) are caller-supplied

The built-in table stops at `met2`. On a spec whose `stackup` runs through
`met3`/`met4`/`met5`, `--pdk sky130` alone therefore reports every one of
those levels `unchecked` (`coverage.skipped` reason `missing_antenna_limit`),
every such gate at best `pass_partial` and the run at best `clean_partial`
(exit 0) — whether or not any conductor was ever drawn up there, so the
partial verdict cannot distinguish "upper metals are fine" from "upper
metals were not checked". To grade them, name each limit in the spec's
`antenna_limits` array
([schema and precedence](#caller-supplied-antenna-limits-antenna_limits-issue-4090)).

**What SkyWater publishes.** SkyWater publishes one antenna-rule table per
metal-stack option. Every metal row above `met2`, re-read on 2026-12-21 at
`google/skywater-pdk` commit
[`7198cf647113`](https://github.com/google/skywater-pdk/tree/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna):

| Table — stack options | Rule id (as published) | Row description (as published) | `FLT` (µm) | Max EA/A w/o diode |
| --------------------- | ---------------------- | ------------------------------ | ---------: | -----------------: |
| [Ia](https://github.com/google/skywater-pdk/blob/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv) — S8D | `.indm.1` | INDM (met3 perimeter area/gate area) | 4.000 | 400 |
| [Ib](https://github.com/google/skywater-pdk/blob/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna/table-Ib-antenna-rules-s8tnv-5r.csv) — S8TNV-5R | `.met3.1` | Met3 (met3 perimeter area/gate area) | 0.850 | 400 |
| [Ic](https://github.com/google/skywater-pdk/blob/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna/table-Ic-antenna-rules-s8tm.csv) — S8TM-5R / S8TMC-5R / S8TMA-5R | `.met3.1` | Met3 (met3 perimeter area/gate area) | 2.000 | 400 |
| [Ie](https://github.com/google/skywater-pdk/blob/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna/table-Ie-antenna-rules-s8p.csv) — S8P-5R / SP8P-5R / S8P-10R | `.met3.1` | Met3 (met3 perimeter area/gate area) | 0.800 | 400 |
| Ie | `met4.1` | Met4 (met4 perimeter area/gate area) | 0.800 | 400 |
| Ie | `waffle_chip` | Met4 (met4 perimeter area/gate area) | 2.000 | 400 |
| [Ig](https://github.com/google/skywater-pdk/blob/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna/table-Ig-antenna-rules-s8p12.csv) — S8P12-10R / S8PIR-10R / S8PF-10R | `.met3.1` | Met3 (met3 perimeter area/gate area) | 0.800 | 400 |
| Ig | `met4.1` | Met4 (met4 perimeter area/gate area) | 0.800 | 400 |
| Ig | `met5.1` | Met4 (met4 perimeter area/gate area) | 1.200 | 400 |

**`FLT` is a thickness, not the limit.** Each table carries two easily
confused columns. `Max EA/A w/o diode` (under `MAX_EGAR`) is the ratio limit
`klt erc` compares against, and it is 400 on every upper-metal row — the
same as met1/met2. `FLT` is the *final layer thickness in µm*
([`definitions.csv`](https://github.com/google/skywater-pdk/blob/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna/definitions.csv):
`FLT,Final Layer thickness,um`), which the foundry rule uses to turn a
layer's perimeter into an etched sidewall area (`SW = PI x FLT`); the
[rules page](https://github.com/google/skywater-pdk/blob/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna.rst)
states "the numbers checked for are in the MAX_EGAR column". The thickness
is what differs by stack option (0.800 µm to 4.000 µm above). `klt erc`
compares a cumulative conductor *area* ratio and does not use the
thickness, so only the limit matters here.

**Rows to treat with care:**

- **Ia (S8D) has no `.met3.1` row.** Its only metal row above `met2` is
  `.indm.1`: the rule id names INDM while the description and the table's
  own "Max length of Met3" design-limit line name met3. Cite `.indm.1` for
  an S8D `met3`; do not cite a `.met3.1` row that table does not have.
- **Ie's `waffle_chip` row is not a clean `met4` rule.** It repeats the
  Met4 description at a different `FLT` (2.000, against `met4.1`'s 0.800)
  under a rule id that is not a layer name. Cite `met4.1` for `met4`.
- **Ig's `met5.1` row is ambiguous.** Its rule id says met5 but its
  description says "Met4 (met4 perimeter area/gate area)", while the
  table's own design-limit block gives "Max length of Met5" a line of its
  own (165, where its Met3 and Met4 lines both read 245). The row does not
  cleanly say which metal it limits, so this guide does not present it as
  a verified generic `met5` limit: confirm the row against your foundry
  documentation for your stack option before citing it, or leave `met5`
  `unchecked`.
- **Ie and Ig spell `met4.1` and `met5.1` without the leading dot** their
  met3-and-below rows carry (as do their `via3.1`/`via4.1` rows). Cite them
  as published.
- **Tables Ia, Ib and Ic publish nothing above their met3 row**, so there
  is nothing in them to cite for a `met4` or `met5` role.

The via rows above `met2` in those tables (`.via2.1`/`via3.1`/`via4.1`;
`.pad.1` in Ia) are via roles and, like `licon1`/`mcon`/`via1`, never get a
`levels[]` entry.

**Example: Table Ig (S8P12-10R / S8PIR-10R / S8PF-10R), `met3` and `met4`.**
Those two rows are unambiguous, so this spec grades `met3` and `met4` and
deliberately leaves `met5` unresolved. `layer` is the spec's own `stackup`
role name, and `source` is echoed verbatim into the report:

```json
{
  "stackup": [
    { "name": "poly", "layer": "66/20", "role": "gate" },
    { "name": "li1", "layer": "67/20" },
    { "name": "met1", "layer": "68/20" },
    { "name": "met2", "layer": "69/20", "label_layer": "69/5" },
    { "name": "met3", "layer": "70/20" },
    { "name": "met4", "layer": "71/20" },
    { "name": "met5", "layer": "72/20" }
  ],
  "vias": [
    { "name": "licon1", "layer": "66/44", "between": ["poly", "li1"] },
    { "name": "mcon", "layer": "67/44", "between": ["li1", "met1"] },
    { "name": "via1", "layer": "68/44", "between": ["met1", "met2"] },
    { "name": "via2", "layer": "69/44", "between": ["met2", "met3"] },
    { "name": "via3", "layer": "70/44", "between": ["met3", "met4"] },
    { "name": "via4", "layer": "71/44", "between": ["met4", "met5"] }
  ],
  "antenna_limits": [
    { "layer": "met3", "max_ratio": 400.0, "source": "https://github.com/google/skywater-pdk/blob/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna/table-Ig-antenna-rules-s8p12.csv rule '.met3.1', 'Max EA/A w/o diode' column" },
    { "layer": "met4", "max_ratio": 400.0, "source": "https://github.com/google/skywater-pdk/blob/7198cf647113f56041e02abf3eb623692820c5e1/docs/rules/antenna/table-Ig-antenna-rules-s8p12.csv rule 'met4.1', 'Max EA/A w/o diode' column" }
  ]
}
```

With `--pdk sky130`, `li1`/`met1`/`met2` are graded from the built-in
table and `met3`/`met4` from the spec: the two spec-graded levels report
`antenna_ratio_max: 400.0` and `antenna_ratio_source: "spec
antenna_limits[<i>]: <source>"`. `met5` has no resolved limit, so it stays
`unchecked` (`antenna_ratio_max` and `antenna_ratio_source` `null`) and the
gate still rolls up to `pass_partial`; declare only roles you can grade, or
supply a limit you have confirmed, for a plain `pass`.

- **Supplements and overrides.** An entry adds a limit for a role the
  `--pdk` table lacks and replaces the table's limit for a role it has (an
  entry for `li1` overrides the built-in 75); roles with neither stay
  `unchecked`. Without `--pdk`, the entries alone grade their roles.
- **Same model.** The limit is applied by `klt erc`'s existing cumulative
  conductor-area ratio (`cumulative_area_um2 / gate_area_um2`, no diode
  credit, so the SG13G2 `Ant_e` credit never replaces a spec limit) — not the
  foundry's perimeter × `FLT` calculation.
- **The caller chooses the values.** `klt` does not know which stack option
  a layout was fabricated for and does not check the citation: select the
  values for the fabricated stack.

### SG13G2 antenna-ratio limits

`--pdk ihp-sg13g2` uses the IHP-Open-PDK v0.3.0 antenna limits `Ant_b` and
`Ant_e` from
[`ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/sg13g2_tech_default.json`](https://github.com/IHP-GmbH/IHP-Open-PDK/blob/v0.3.0/ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/sg13g2_tech_default.json)
(cumulative metal area / gate area). The `stackup` role names are the IHP
layer names:

| `stackup` role name | No diode (`Ant_b`) | With diode (`Ant_e`) |
| -------------------- | -----------------: | -------------------: |
| `Metal1` … `Metal5`   | 200   | 20000 |
| `TopMetal1`            | 200   | 20000 |
| `TopMetal2`            | 200   | 20000 |

Scope notes: `Ant.a` (GatPoly over field oxide), `Ant.c` (Cont/gate) and
`Ant.d`/`Ant.f` (cumulative via/gate) cannot produce a `levels[]` verdict — no
gate rule is built in (see
[Gate-layer perimeter rule](#gate-layer-perimeter-rule-gate_antenna-issue-11774))
and cont/via are `vias[]` roles. A spec that names its layers differently (e.g.
`met1`) leaves those levels `unchecked` and rolls up to `clean_partial`.

#### Protection-diode evidence and credit (issue #11761)

Every graded gate of an `ihp-sg13g2` run carries `gates[].antenna_diode`. It
follows the pinned runset,
[`rule_decks/antenna.drc`](https://github.com/IHP-GmbH/IHP-Open-PDK/blob/v0.3.0/ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/antenna.drc),
and reports two different quantities:

```json
"antenna_diode": {
  "status": "assessed",
  "unavailable_reason": null,
  "connected_diffusion_area_um2": 1.0,
  "connected_marked_diode_area_um2": 1.0,
  "credit_eligible": true,
  "credit_withheld_levels": []
}
```

- **`connected_diffusion_area_um2`** — the runset's credit quantity. It is the
  total area of every diffusion polygon that the gate's net contacts, summed
  over the completed net. Diffusion means `Activ` (1/0) minus `GatPoly` (5/0),
  minus `nSD.block` (7/21) where no `pSD` (14/0) is drawn. A polygon is
  contacted when a `Cont` (6/0) overlaps it under the net's own `Metal1` (8/0).
  It includes a driver's source/drain and any tap, not only protection diodes.
- **`connected_marked_diode_area_um2`** — the part of that diffusion under
  `Recog.diode` (99/31) that is a `dantenna` (no `pSD`, outside `NWell` 31/0)
  or a `dpantenna` (`pSD`, inside `NWell`). Zero means no marked antenna diode
  is connected, whatever the credit quantity says. This field never decides the
  limit.
- **`credit_eligible`** — `connected_diffusion_area_um2 > 0.16`, strictly, as
  the runset's `has_diode` flag. When `true`, the gate's levels graded from the
  built-in table report `antenna_ratio_max: 20000.0` and an
  `antenna_ratio_source` citing `'Ant_e'` (except the withheld levels below); a
  ratio above 20000 still violates. When `false` they keep 200 and `'Ant_b'`.
- **`credit_withheld_levels`** — levels of an eligible gate that keep 200 and
  `'Ant_b'` because `klt erc` cannot prove their ratio is within 20000 (see
  "What the credit is measured on" below). Usually empty.

**What the credit is measured on.** The `antenna_ratio` of a level comes from
the `klt erc` graph, which follows the spec. That graph can hold less than the
runset's net, so it does not decide the credit. `klt erc` builds a second graph
from the SG13G2 drawn layers alone: `GatPoly`, diffusion (which conducts),
`Cont` 6/0, `Metal1` 8/0 through `TopMetal2` 134/0 and the vias between them.
It ignores `vias[]`, `devices[]` and `--deck` device-body cuts. That graph
covers the whole layout; it is built once per run, and only when some gate is
credit-eligible.

A level is matched to a metal of that graph by its role's drawn layer, not its
name, so a role spelled `metal1` is credited like `Metal1`. A built-in level
whose role is drawn on none of those seven metals is withheld. A built-in level
gets `Ant_e` only if, for **every** gate-bearing `GatPoly` polygon on the net:

- the diffusion reachable from it in that graph is over 0.16 µm², and
- the drawn metal area reachable from it, `Metal1` up to that level, divided by
  that polygon's own gate area is at most 20000.

Metal above the level also counts unless the report grades it: a layer the
`stackup` omits, or names so that no limit applies, is added to every level
below it.

The quotient is an upper bound on the runset's metal ratio. The runset measures
each metal level before connecting the levels above it, and lets gates joined
there divide by their combined area; `klt erc` takes the completed graph over
one polygon's gate area. So the rule is conservative: the runset may pass a
level listed here, for example one where gates are already joined. A level
whose own `antenna_ratio` is above 20000 is not withheld; it violates against
`Ant_e`.

Only connected geometry counts. A diode that is merely nearby, or that shares a
label with the gate net without a conductor path, gives no credit. A level
graded from the spec's `antenna_limits` keeps that limit, eligible or not.

**Assessed absence vs. unavailable evidence.** `status: "assessed"` with zero
areas means the net was checked and contacts no such diffusion. When the spec
cannot support the check, `status` is `"unavailable"`, both areas are `null`,
`credit_eligible` is `false` and the verdicts are the conservative no-diode
ones. `unavailable_reason` is then:

| `unavailable_reason` | The spec needs |
| -------------------- | -------------- |
| `gate_layer_not_gatpoly` | `stackup[0].layer` to be `GatPoly` 5/0 |
| `active_layer_not_activ` | `stackup[0].active_layer` to be `Activ` 1/0 |
| `no_metal1_contact` | a `vias[]` entry on `Cont` 6/0 between the gate role and a `stackup` role on `Metal1` 8/0 |

Exempt supply gates and `--findings-only` runs carry no `antenna_diode`.

**Remaining differences from the runset.** A verdict here is not a signoff
result:

- The ratio's numerator includes the gate role's own `GatPoly` area; the
  runset sums metal only. This makes `klt erc` stricter.
- A level violates when its ratio is strictly above the limit; the runset also
  flags a ratio equal to it.
- The ratio is taken over the completed net, not stage by stage. The `Ant_e`
  credit allows for this; a `pass` at `Ant_b` on a net whose gates are joined
  only on an upper level does not.
- `antenna_ratio` is measured on the `klt erc` graph: diffusion does not
  conduct there, device bodies are cut out and only declared layers exist. The
  `Ant_e` credit allows for this (see "What the credit is measured on" above);
  a `pass` at `Ant_b` does not.
- Via area (`Ant.d`/`Ant.f`) is not graded, and the minimum-diode-size,
  well-placement rules (`Ant.g`–`Ant.i`) are not checked — run the runset.

An unrecognised `--pdk` name (anything other than `sky130`, `ihp-sg13g2`,
`ihp-sg13cmos5l` or `gf180mcu`) is a clean exit-1 error, checked eagerly before
the layout is even loaded — see "Exit codes" below.

### SG13CMOS5L antenna-ratio limits

`--pdk ihp-sg13cmos5l` uses the antenna limit `Ant_b` from CMOS5L's own
[`ihp-sg13cmos5l/libs.tech/klayout/tech/drc/rule_decks/sg13cmos5l_tech_default.json`](https://github.com/IHP-GmbH/IHP-Open-PDK/blob/f7bca32694fe3d58be0cc7d9df4b9f5db7161a14/ihp-sg13cmos5l/libs.tech/klayout/tech/drc/rule_decks/sg13cmos5l_tech_default.json)
(cumulative metal area / gate area, *without* a protection diode). The runset
that applies it is
[`rule_decks/antenna.drc`](https://github.com/IHP-GmbH/IHP-Open-PDK/blob/f7bca32694fe3d58be0cc7d9df4b9f5db7161a14/ihp-sg13cmos5l/libs.tech/klayout/tech/drc/rule_decks/antenna.drc).
No IHP-Open-PDK release includes SG13CMOS5L yet, so both links are pinned to a
commit. The `stackup` role names are the IHP layer names:

| `stackup` role name | Limit | Source rule id |
| -------------------- | ----: | --------------- |
| `Metal1` … `Metal4`   | 200   | `Ant_b` |
| `TopMetal1`            | 200   | `Ant_b` |

`Metal5` and `TopMetal2` are forbidden layers in SG13CMOS5L and have no entry,
so a level with either name stays `unchecked` unless the spec's
`antenna_limits` supplies a limit. The SG13CMOS5L profile grades only
`Ant.b`, including on nets with connected diffusion. The protection-diode
credit described above applies only to SG13G2.

### gf180mcu antenna-ratio limits

`--pdk gf180mcu` uses the metal antenna limits from
[`libs.tech/klayout/tech/drc/rule_decks/antenna.rb`](https://github.com/google/gf180mcu-pdk/blob/f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7/libs.tech/klayout/tech/drc/rule_decks/antenna.rb)
of `google/gf180mcu-pdk` at commit `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`
(the same pin as the curated gf180mcu deck). Every metal level has the same
limit, so one table covers the 3LM/4LM/5LM/6LM stacks; a level is graded only
when the spec names it. The `stackup` role names are the deck's layer names:

| `stackup` role name | Limit | Source rule id |
| -------------------- | ----: | --------------- |
| `Metal1`              | 400   | `ANT.16_i_ANT.2` |
| `Metal2`              | 400   | `ANT.16_i_ANT.3` |
| `Metal3`              | 400   | `ANT.16_i_ANT.4` |
| `Metal4`              | 400   | `ANT.16_i_ANT.5` |
| `Metal5`              | 400   | `ANT.16_i_ANT.6` |
| `MetalTop`            | 400   | `ANT.16_i_ANT.7` |

**Approximation, not exact equivalence.** The deck's metal rules measure
`perimeter(layer) × thickness / (gate area + mf × diode area)` (0.54 µm; the
deck's `metal_top_thickness` for the topmost metal). `klt erc` keeps its own
numerator, the cumulative connected conductor *area* up to the level, `GatPoly`
included, the same connectivity-area-only approximation the sky130 table
carries. It applies the deck's denominator to it (below). So a verdict here is
not a deck run and can differ from the deck's own check:

- The deck measures one metal layer's perimeter times its thickness; `klt erc`
  sums the area of every layer up to the level. A narrow wire has more
  sidewall than area, and lower metals count again here on each upper level.
- A level violates when the ratio is strictly above 400; the deck also flags a
  ratio equal to 400.
- The top-metal thickness (`metal_top_thickness`) is not used.
- Gate area is `stackup[0]` over `active_layer`; the deck also removes
  `RES_MK` (110/5) from its gates.

**Not graded** (no `levels[]` verdict possible): `ANT.1` (Poly2 perimeter /
gate, 200), `ANT.8` (Contact / gate, 10), the via ratios `ANT.16_*_ANT.9`
… `ANT.13` (Via1…Via5 area / gate, 20) — no gate rule is built in and
contact/via are `vias[]` roles — and the MIM-referenced `ANT.16_iii_*` rules.
A spec that names its layers differently (e.g. `met1`) leaves those levels
`unchecked` and rolls up to `clean_partial`.

#### Connected-diode credit (`levels[].diode_credit`, issue #12368)

Every metal level graded from this table carries the deck's diode credit, and
its `verdict` is the credited one. It is the primary verdict: it decides
`gates[].antenna_verdict`, `remedy`, `status`, `antenna_summary` and the exit
code. There is no flag and no second, uncredited verdict.

```json
"diode_credit": {
  "status": "assessed",
  "unavailable_reason": null,
  "numerator_area_um2": 453.0,
  "oxide_classes": [
    {
      "oxide": "thin",
      "gate_area_um2": 1.0,
      "credit_area_um2": 6.0,
      "diode_multiplier": 2,
      "effective_gate_area_um2": 13.0,
      "ratio": 34.846154,
      "ratio_max": 400.0,
      "rule": "ANT.16_i_ANT.2",
      "verdict": "pass"
    }
  ]
}
```

| Field | Meaning |
| ----- | ------- |
| `status` | `"assessed"`, or `"unavailable"` with the reason below. |
| `unavailable_reason` | `null` when assessed. |
| `numerator_area_um2` | The level's `cumulative_area_um2`. |
| `oxide_classes[].oxide` | `"thin"` (gate oxide outside `Dualgate` 55/0) or `"thick"` (under it). A class the net has no gate oxide of is absent; `[]` when unavailable. |
| `oxide_classes[].gate_area_um2` | The net's gate area of that class. |
| `oxide_classes[].credit_area_um2` | Unweighted connected diode and well area credited to it. |
| `oxide_classes[].diode_multiplier` | The deck's `mf`: 2 thin, 15 thick. |
| `oxide_classes[].effective_gate_area_um2` | `gate_area_um2 + diode_multiplier × credit_area_um2`. |
| `oxide_classes[].ratio` | `numerator_area_um2 / effective_gate_area_um2`. |
| `oxide_classes[].ratio_max` | 400. |
| `oxide_classes[].rule` | `ANT.16_i_ANT.<n>` (thin) or `ANT.16_ii_ANT.<n>` (thick); `<n>` follows the level's drawn metal, Metal1 = 2 … MetalTop = 7. |
| `oxide_classes[].verdict` | `"violate"` when `ratio > ratio_max`, else `"pass"`. |

The level violates when any class does. `antenna_ratio` keeps its meaning
(`cumulative_area_um2 / gate_area_um2`, over the whole gate area), so
`antenna_ratio_max` restates the limit on it: `400 × (smallest class effective
area) / gate_area_um2`. `antenna_ratio > antenna_ratio_max` therefore still
means `violate`. When that value is not 400, `antenna_ratio_source` names the
rules used. In the example, `antenna_ratio` 453 is within an
`antenna_ratio_max` of 5200. `antenna_summary`'s `worst` still reports the
largest `antenna_ratio`, which can belong to a passing level.

**Two oxide classes on one net** are graded separately, each over its own gate
area only, as the deck's `_i_` and `_ii_` rules are. This applies with no diode
too: such a net can violate here although its ratio over the total gate area is
within 400 (`antenna_ratio_max` is then below 400).

**What is credited** follows the deck's `generic_layers.rb`, read from the drawn
gf180mcu layers. `diffusion` below is what a `Contact` (33/0) under the net's
`Metal1` (34/0) lands on:

| Junction | Derivation | Credited area |
| -------- | ---------- | ------------- |
| N-diode | (`COMP` 22/0 ∩ `Nplus` 32/0) − `Poly2` 30/0 − `Nwell` 21/0 | the whole connected polygon |
| P-diode | (`COMP` ∩ `Pplus` 31/0) − `Poly2`, inside `Nwell` | the whole connected polygon |
| `Nwell` through its tap | `COMP` ∩ `Nplus` ∩ (`Nwell` or `DNWELL` 12/0 − `LVPWELL` 204/0) − `RES_MK` | the whole drawn `Nwell` holding the contacted tap |

A junction or well counts once however many contacts it has. A driver's own
source/drain is a diode by these rules, as in the deck. `COMP` with no implant,
a `Pplus` tap outside `Nwell`, a well whose tap nothing contacts, another net's
diode and a contact on the gate itself earn nothing. Nearness and labels never
do.

**Fabrication stage.** Credit on a level is measured on the connections that
exist when that metal is etched: `klt erc`'s graph cut off at the level's metal.
A diode reachable only through `Metal2` credits `Metal2` and above, never
`Metal1`. If the net is still in several pieces at that stage, each oxide class
gets the *smallest* credit among the pieces that hold its gate oxide, so a gate
not yet joined to the diode gets none. The numerator stays that of the whole
net, so such a level can violate here although the deck, which grades each
piece on its own metal, passes it.

The stage graph is the `klt erc` graph, so it follows the spec and
`devices[]`/`--deck` body cuts. Only the gate role, `stackup[]` roles drawn on a
gf180mcu metal (34/0, 36/0, 42/0, 46/0, 81/0, 53/0) and `vias[]` drawn on the
matching cut (33/0, 35/0, 38/0, 40/0, 41/0, 82/0) between adjacent levels carry
credit; a `vias[]` entry the spec omits or draws elsewhere joins nothing. Unlike
the deck, diffusion and wells do not join two pieces of metal.

**Unavailable.** When the spec cannot support the check, the level keeps its
uncredited verdict (`cumulative_area_um2 / gate_area_um2` against 400, the two
oxide classes together) and says why:

| `unavailable_reason` | The spec needs |
| -------------------- | -------------- |
| `gate_layer_not_poly2` | `stackup[0].layer` to be `Poly2` 30/0 |
| `active_layer_not_comp` | `stackup[0].active_layer` to be `COMP` 22/0 |
| `no_metal1_contact` | a `vias[]` entry on `Contact` 33/0 between the gate role and a `stackup` role on `Metal1` 34/0 |
| `level_layer_not_gf180_metal` | this level's role to be drawn on one of the six metals above |

A level graded from the spec's `antenna_limits` keeps that limit on the
uncredited ratio and has no `diode_credit`, nor do exempt supply gates,
`--findings-only` runs or other `--pdk` profiles.

**`has_contacted_diffusion`** (issue #6975) is a yes/no diagnostic: whether the
completed net's Metal1 reaches COMP outside drawn Poly2 through a Contact. It
is `null` for a missing or incompatible Poly2, COMP, Metal1 or Contact
declaration. It is present on a gate with a metal level over the limit *before*
credit, so it stays on a gate the credit turns into a pass, and also on a gate
only the per-class grading violates. It decides nothing; `diode_credit` does.

### Caller-supplied antenna limits (`antenna_limits`, issue #4090)

A process with no built-in `--pdk` table (ASAP7) can still be antenna-graded, and a
role a built-in table lacks (sky130's `met3` and above — see
[Sky130 antenna-ratio limits](#sky130-antenna-ratio-limits)) can be filled the same way: the
spec file takes an optional top-level `antenna_limits` array.

```json
"antenna_limits": [
  {"layer": "M1", "max_ratio": 400.0, "source": "<where you got this number>"}
]
```

- `layer` names a `stackup[]` entry other than the gate role (whose rule is
  [`gate_antenna`](#gate-layer-perimeter-rule-gate_antenna-issue-11774)), at
  most once.
  `max_ratio` is a finite number > 0. `source` is a required non-empty
  citation string, so every limit stays cited like the built-in tables.
  Unknown keys, unknown or gate layers, duplicates and bad numbers are
  rejected with the usual path-qualified error (exit 1).
- **The numbers are the caller's responsibility.** `klt` vendors no ASAP7
  limits; it grades against what the spec says and echoes the citation.
- **Precedence:** a spec entry wins over the `--pdk` table for the same
  layer; layers with no spec entry fall back to the `--pdk` table, and with
  neither the level stays `unchecked`.
- **Provenance:** a spec-graded level reports `antenna_ratio_max` = the
  limit and `antenna_ratio_source` = `"spec antenna_limits[<i>]: <source>"`.
  The ratio is area-only, and a spec limit gets no diode credit.
- A level graded from a spec limit counts as checked in `coverage`. A level
  still ungraded with no `--pdk` and no spec `antenna_limits` entry is
  skipped with `missing_antenna_pdk`. With `--findings-only` the antenna
  accumulation is still skipped; `antenna_limits` is accepted and ignored.

### ASAP7: `erc.floating_gate` and `erc.unconnected_net` are not meaningful yet (issue #4610)

Measured on a routed two-`INVx1` block (`tests/test_asap7_routed_block.py`)
with a stackup of `7/0` (gate), `16/0` (LIG), `19/0` (M1), `20/0` (M2) and
vias `18/0` (V0), `21/0` (V1):

- A spec can only join layers through a `vias[]` layer, and ASAP7 lands LIG on
  the gate by direct overlap, so every gate poly reads `erc.floating_gate`
  (6 findings for two inverters, dummy poly included). That is a limit of the
  spec model, not a layout defect.
- Declaring the LIG layer itself as a gate-to-LIG "via" clears the finding but
  the spec cannot subtract the gate-cut (`10/0`): the dummy poly bridges the
  LIG supply rails, and all gates collapse to one net carrying the supply and
  signal names.
- `erc.unconnected_net` counts labelled islands, so it is only as good as the
  `<metal>/251` text in the stream; a stream with no such text resolves zero
  islands.

Until the spec can model the gate cut and direct LIG-on-gate contact, do not
read these two rules on ASAP7 as a layout verdict; use `klt lvs` for
connectivity.

**Declaring a gate-level carve-out (issue #4820).** A transistor gate wired only
through local interconnect cannot be expressed as connected, so
`erc.floating_gate` can be excused per gate with the top-level
`floating_gate_allowed` spec key:

```json
"floating_gate_allowed": [
  {"box": [left, bottom, right, top], "reason": "LIG-only gates, no V0 cut"},
  {"box": [left, bottom, right, top], "reason": "LIG-only gates, no V0 cut",
   "input_content_hash": "sha256:<64 hex of the layout file>"}
]
```

- `box` is a micrometre box (same shape as `nets[].unlabelled_allowed_boxes`);
  `reason` is required and non-empty; unknown keys, inverted boxes and empty
  reasons are spec errors. `null` / `[]` / omitted leave the report byte-identical.
- **`input_content_hash` pins an entry to the layout its `reason` was derived
  on** (issue #10829). A box is otherwise bound to coordinates only: on a later
  layout where a *different* floating gate lands inside an old box, the entry
  reads `matched_gates: 1` and excuses that gate with the old reason. The key
  is an optional per-entry string in the `sha256:<64 hex>` form of
  `provenance.input.content_hash`; copy it from a report made on the intended
  layout. Any other value — `null`, a non-string, an empty or malformed
  digest — is a spec error naming the entry. When the pin differs from the
  run's `provenance.input.content_hash`, the entry excuses nothing and the run
  is not refused: a floating gate in its box raises `erc.floating_gate` and
  stays in `erc_coverage.checked`, and a later entry whose box also contains
  the gate may still excuse it. The pin is over the layout **file bytes**, so
  a rewritten layout file goes stale even when its geometry is unchanged —
  a GDS that differs only in its timestamp records included.
- A floating gate whose whole gate-role region lies **inside** one box raises no
  `erc.floating_gate` finding; a gate only partly inside, or outside, still does.
- **On a stream of abutting rows a reported gate is a column.** The gate model
  reads the gate layer as drawn and a spec cannot subtract the gate cut (see
  "`gate_count` counts extracted nets" above): the drawn gate polygons of
  successive rows touch, so one `gates[]` entry -- one `bbox` -- is every
  row's finger at one x. A box has to contain that whole bbox, so it excuses
  the whole column. Two consequences:
  - a column that mixes a dummy finger with a real floating gate cannot be
    disclosed: the box covers both or neither;
  - a floating finger in a column that is contacted in another row is joined
    to that contact and is not reported at all, so there is no finding to
    excuse.
  Before declaring a box, classify the fingers of each reported column with a
  probe on the deck's own connectivity, where the gate cut separates the
  fingers: `klt extract --deck asap7 --probe` (issue #10828; see
  [`extract.md`](extract.md), "Reading a probed gate"). Flatten a stream that
  places child cells first: telling a wired gate from a floating one compares
  `devices[].nets` by name. `found: false` is
  **not** grounds for a box: an unlabelled, unwired dummy reads that way, and
  so do empty space and a mistyped coordinate. Settle a dummy by its geometry
  (no `Active` under the finger).
- The excusal is a **disclosure, not a pass**: the gate's
  `erc.floating_gate:["gateN"]` id moves from `erc_coverage.checked` to
  `erc_coverage.inapplicable` with reason `floating_gate_disclosed`, and
  `erc_status` / `erc_finding_count` come from the surviving findings only.
  With `--compact` the aggregate `checked` id stays only while some gate was
  really evaluated.
- `provenance.floating_gate_allowed` (present only when the key is declared)
  echoes every box with its `reason`, `matched_gates` (0 = stale box) and the
  excused `gates[]` (`gate_id`, `bbox`, `reason`). A pinned entry also echoes
  `input_content_hash`; one whose pin is not the run's layout carries
  `status: "layout_mismatch"` with `matched_gates: 0` and `gates: []`, which
  tells it from an empty box on the right layout. Raw `gates[].levels[]` stay
  raw.
- `--findings-only` and full runs give identical findings and exclusions.

## Antenna-violation fix guidance (Phase 3, issue #908)

Every `levels[]` entry with `verdict: "violate"` gains a `remedy` object
naming one of the two standard antenna fixes — **diode insertion** or
**layer jumping** — for the specific net and layer that violated, so the
finding is directly actionable rather than just flagged. A non-violating
level's `remedy` is always `null` (including every level when `--pdk` was
omitted, since no level can be `"violate"` there).

The remedy choice is not a fixed default — it depends on whether an
adjacent `stackup` level actually has headroom to absorb more of this
net's routing:

- **`"layer_jumping"`** — recommended when both hold:
  - **the violation is layer-local**: the immediately preceding `stackup`
    level does not itself violate (`cumulative_area_um2` only ever grows
    going up the stack, so a violation already present one level down is
    already baked into every level above it — jumping cannot undo that).
  - **an adjacent level has margin**: the level immediately below or above
    reports `verdict: "pass"`, i.e. it has real headroom under its own
    limit. The higher neighbour is preferred when both qualify (continuing
    the route forward onto the next fabrication step is the more common
    real remedy); the lower neighbour is used when only it qualifies (e.g.
    the violating level is the last one in the stack, with nothing above
    it to jump to).
  - `target_layer` names which neighbour to route through instead.
- **`"diode_insertion"`** — the fallback for every other case: either the
  violation cascades from a lower level that already violates (jumping to
  a neighbour would not resolve the underlying excess), or no adjacent
  level has margin to redistribute onto. Diode insertion is the
  general-purpose fix — it bleeds off accumulated charge electrically
  regardless of which layer is at fault — so it is always a valid
  fallback. `target_layer` is `null` in this case.
- **`"area_reduction"`** (issue #11761) — replaces `"diode_insertion"` on an
  SG13G2 level graded against `Ant_e`: the net's connected diffusion is already
  credited, so another diode does not raise the limit. Reduce the metal area
  connected to the gate. It also replaces `"diode_insertion"` on a level in
  `credit_withheld_levels`, and on either kind of level replaces a
  `"layer_jumping"` to the level below, whose area the cumulative sum already
  includes. `target_layer` is `null`.
- **`"perimeter_reduction"`** (issue #11774) — the only remedy of a violating
  gate level (`gate_antenna`): shorten the poly run or enlarge the gate.
  `target_layer` is `null`. The metal levels' remedies never treat the gate
  level as a jump target.

See `klayout_tools.erc._antenna_remedy`'s own docstring for the exact
per-level logic, and `tests/test_erc.py`'s `# --- run_erc: antenna-
violation fix guidance` section for a golden case of each remedy type
(including the "last-level, lower-margin-only" `layer_jumping` case and a
cascading-violation `diode_insertion` case where no neighbour has margin
anywhere in the stack).

**Locating the gate.** Every violating row carries `bbox` (issue #11326):
the raw-database-unit extent of the net's gate-role geometry in the
analyzed top cell — the same box its `erc.floating_gate` finding would
report, on labelled and unlabelled nets alike — so a violation with
`net: null` can still be opened in a viewer instead of being known only by
its run-local `gate_id`. The box bounds the gate, not the conductor that
violates: the `remedy.layer` route can run far outside it, and the box is
not narrowed to `poly ∩ diff` when `active_layer` is set. It is identical
in a `--pdk --omit-antenna-tables` projection. See `gates[].bbox` in the
field table.

## Two verdicts: `status` (antenna) vs. `erc_status` (connectivity)

`klt erc` answers **two independent questions** in one envelope, and since
issue #2179 each carries its own roll-up:

| Field | Question it answers | Needs a PDK antenna table? |
| ----- | ------------------- | -------------------------- |
| `status` | Did any antenna level violate its limit or any connectivity check report a finding? If neither did, how much antenna work was graded? | No. A spec `antenna_limits` entry can supply a level's limit. Zero graded levels and an empty `erc_findings` give `not_checked`. |
| `erc_status` | The `erc_findings` rules alone: `erc.unconnected_net`, `erc.multiply_driven_net`, `erc.supply_short`, `erc.expected_short_missing`, `erc.unlabelled_conductor`, `erc.missing_conductor`, `erc.unreachable_conductor`, `erc.floating_gate`, `erc.missing_tie`, `erc.supply_domain` (issue #8931) | No |

The distinction is not academic. `--pdk` resolves against a limit table
**this command carries for sky130, ihp-sg13g2, ihp-sg13cmos5l and gf180mcu only**
(see "Sky130 antenna-ratio limits", "SG13G2 antenna-ratio limits", "SG13CMOS5L
antenna-ratio limits" and "gf180mcu antenna-ratio limits" above); any other PDK
name is an exit-1 error, so a design on another PDK is run
with `--pdk` omitted. Its spec can still supply `antenna_limits` for
individual layers (see "Caller-supplied antenna limits" above).
Under the [common rollup rule](../coverage-contract.md), any antenna
violation or `erc_findings` entry gives `status: "violations"` (exit `3`).
If nothing was graded and there are no findings, the run reports
`not_checked` (exit `4`). A finding-free run in which at least one level
was graded and all graded levels passed exits `0` with `clean` for full
antenna coverage or `clean_partial` if some requested work was skipped.

The connectivity rules run on any PDK using the layout and spec.
`erc_status` gives their verdict:

- **`erc_status: "clean"`** — every connectivity rule that ran passed
  (`erc_finding_count == 0`).
- **`erc_status: "violations"`** — at least one `erc_findings` entry.
  Antenna violations never appear here; they are `status`'s business.
- **`erc_status: "clean_partial"`** — no finding, but some requested
  connectivity work was skipped: today that means a **degenerate `ties[]`
  declaration**, whose `erc.missing_tie` verdict could not be told apart
  from one that never looked at a tap. Five forms, all under "Well/tap
  connectivity" above: a degenerate *tap* (issue #2199,
  `degenerate_tap_declaration` — the declared tap region is
  indistinguishable from an ordinary source/drain contact reaching the
  declared net), a degenerate *well assertion* (issue #2255,
  `degenerate_well_assertion` — a caller-asserted substrate region
  indistinguishable from the whole top-cell extent), a degenerate *well
  selection* (issue #2339, `degenerate_well_selection` — a declared
  `well_requires`/`well_excludes`, or issue #2540's literal-geometry
  `well_requires_boxes`/`well_excludes_boxes`, that kept every merged shape of
  the drawn `well_layer`, or none of them), and an *empty well region* (issue #2377,
  `empty_well_region` — a *drawn* `well_layer` that draws no geometry at all
  in this stream: a typo'd layer/datatype, a PDK whose tub layer number
  changed, a GDS written without the tub layer; never applicable to an
  asserted `well_boxes` region, which cannot be empty after spec
  validation), and a *disjoint connect target* (issue #7419,
  `degenerate_connect_target` — a through-less tie whose `connect_to`
  role interacts with none of its tap sites anywhere in the stream, so
  the join cannot fire: most often a stackup missing the conductor path
  the PDK uses, e.g. ASAP7 without LISD). A successful, but not
  unconditional, result: read `erc_coverage.skipped` for which tie, and
  which of the five. Issue #8931 adds two more skips of the same kind, for
  a spec that declares `rail_bindings`: `mv_device_unresolved` (an NCOMP
  under a marked 10 V device, which the foundry rows do not cover) and
  `contact_layer_not_declared` (no stackup role on the layer that contacts
  NCOMP, so no net resolves) — see "Deep-well supply assignments" above.
- `"not_checked"` is a reachable token of the shared rollup vocabulary,
  listed for completeness: `erc_coverage` grades at least one gate, or --
  on a passive-only cell with no transistor gate (issue #2896) -- at least
  one declared `nets[]`/`ties[]` entry (a run with no gate net *and* no
  declared `nets[]`/`ties[]` is exit 1), so a successful full or
  `--findings-only` run reports one of the three above. An
  [`--antenna-only` run](#antenna-only-runs---antenna-only-issue-12120) runs
  none of these rules and always reports `not_checked`.

**Which one to gate on.** Gate a connectivity/structural-supply CI check on
`erc_status`; gate an antenna check on `status`. Do not derive either from
the exit code on a PDK without a limit table — the exit code follows
`status`, so without spec `antenna_limits` it is `4` there for every layout
that has no findings, and `3` once there is one. And do not re-derive the
connectivity verdict from `erc_finding_count` by hand: `erc_status` is that
roll-up, computed once, so every caller reads the same rule.

[`docs/design-evidence-tiers.md`](../design-evidence-tiers.md)'s item 11
(power delivery, structural) grades exactly the `erc_findings` supply rules
— "those are the rules this item grades, not the report's overall `status`"
— and so is unaffected by a missing antenna table, before or after #2179.
`klt signoff`'s **envelope-aggregation** mode, which does grade an `erc`
citation on the envelope's own verdict, reads `erc_status` when `status` is
`not_checked`: see [`docs/cli/signoff.md`](signoff.md).

## Antenna-only runs (`--antenna-only`, issue #12120)

The mirror of `--findings-only`. A caller who only wants the antenna verdict
on a large routed block does not have to pay for tie extraction, which builds
a second connectivity graph:

```bash
klt erc routed.gds supply.erc.json --pdk sky130 --deck sky130 --antenna-only --format json
```

Use the same spec as for a full run. Do not cut a second one down: `nets[]`
supply kinds and `same_net_as` drive the
[supply-net antenna exemption](#declared-supply-gate-nets-are-exempt-issue-9453),
and `devices[]` / `--deck` carve-outs shape the graph. `--pdk` stays
optional, as on a full run (a spec `antenna_limits` entry can grade a level
without it).

The primary connectivity extraction and the per-gate loop still run, so this
is not a fast mode on a large block; it only drops the other work. No runtime
is promised.

**What is unchanged.** `gates[]` (including `antenna_exemption` and the diode
evidence), `gate_count`, the antenna `coverage`, `antenna_rules_not_evaluated`
and, with `--omit-antenna-tables`, `antenna_summary` are identical to a full
run of the same inputs.

**What is not checked.** No connectivity rule runs at all, including the
cheap ones: no `erc.unconnected_net`, `erc.multiply_driven_net`,
`erc.supply_short` (metal or substrate path), `erc.expected_short_missing`,
`erc.unlabelled_conductor`, `erc.missing_conductor`,
`erc.unreachable_conductor`, `erc.floating_gate`, `erc.missing_tie`,
`erc.role_keepout` or `erc.supply_domain`. A spec declaring `rail_bindings`
therefore does not need `--deck gf180mcu` here. The spec is still validated
in full.

**How the report says so.**

- The top-level `antenna_only` field is `true`. It is absent from every other
  report, so a run without the flag is unchanged.
- `erc_findings` is `[]`, `erc_finding_count` is `0`, and `nets[]` and
  `same_net_groups[]` are `[]`.
- `erc_coverage.checked` is empty. The skipped work is in
  `erc_coverage.skipped` with reason `antenna_only`: one
  `erc.net_connectivity` record per declared net, one `erc.missing_tie` record
  per declared tie, `erc.supply_short.substrate` when ties are declared, and
  one counted record each for the floating-gate, keepout and supply-domain
  rules. Its `count` is the number of gates, of selected keepout roles (one
  for a role-less entry or an empty `keepouts` list), and of bound
  `rail_bindings` rows. Work that was never declared, or that
  `ties_disclosure` names as inexpressible, stays in `inapplicable` with its
  usual reason.
- `erc_status` is `not_checked`, never `clean`.
- `status` and the exit code report the antenna verdict alone. A tie or net
  defect that a full run would report does not change them.

**`klt signoff` does not count it as a passing `erc` run**, whatever its
`status`: not in envelope aggregation, not as a tier-item citation, and not
for T1 item 11. A report with a clean antenna result grades
`partial_coverage`. Re-run without the flag to produce signoff evidence.
It recognises the report by its `antenna_only` field or by any
`erc_coverage.skipped` record with reason `antenna_only`, so a missing or
`false` field does not turn such a report into a pass.
`klt signoff` builds that predate this option do not know the `antenna_only`
field and read `status` alone in envelope aggregation.

`--antenna-only` and `--findings-only` are mutually exclusive (exit `1`), as
together they would check nothing. `--check --rerun` replays the mode from
the report's own `antenna_only` field.

## Findings-only runs (`--findings-only`, issue #2219)

`klt erc`'s inner loop is the per-gate, per-level accumulation: for
**every** gate net, on **every** `stackup` role, a merged connected-area
measurement. It scales as *gate nets × stackup roles*, and on a dense
layout (the issue measured 16,640 gate nets × a four-role stackup at ~26
minutes single-threaded) it is the dominant per-gate cost.

How large that share of a *whole* run is depends on the spec. The profile
in
[`docs/design/erc-runtime-profile.md`](../design/erc-runtime-profile.md)
(issue #2229) covers routed sky130 layouts with up to 40k nets. Without
`stackup[0].active_layer`, connectivity extraction dominates and the
accumulation is about 8-16% of the run. With `active_layer`, the per-net
`poly ∩ active` intersection dominates (about 99%), and `--findings-only`
does not skip it (issue #2751).

A caller who only wants the `erc_findings` half pays all of it for nothing.
The structural supply read that
[`docs/design-evidence-tiers.md`](../design-evidence-tiers.md) item 11
grades — `nets[]` island/short checks plus `ties[]` — never reads an
accumulated area, and without a `--pdk` limit table or a spec
`antenna_limits` entry the accumulation grades nothing either: every level
comes back `"unchecked"` and `status` is `not_checked` unless an
`erc_findings` entry makes it `violations`. `--findings-only` skips the walk:

```bash
klt erc routed.gds supply.erc.json --findings-only --format json
```

**What is unchanged.** Every ERC finding. All five rules still run, and
their output is identical field-for-field to the same run without the flag
— including `erc.floating_gate`, the one rule that reads the per-level
model. Its predicate ("no connected geometry on any role above the gate")
is evaluated directly off the same connectivity graph instead, stopping at
the first role that carries area rather than measuring every role, so the
answer is the same and the work is strictly less. `erc_findings`,
`erc_finding_count`, `erc_status`, and `erc_coverage` are therefore all
byte-identical to a full run, as are `gate_count` and every
`gates[].gate_id`/`gates[].gate_area_um2`/`gates[].bbox`.

**What changes.** Only the antenna half, and only to say honestly that it
did not run:

- `gates[].levels[]` still enumerates every `stackup` role in fabrication
  order, but `step_area_um2`, `cumulative_area_um2`, and `antenna_ratio` are
  **`null`** — the measurement was not taken. `null` rather than `0.0` on
  purpose: a zero area is itself a real, checkable measurement (it is
  exactly what `erc.floating_gate` keys off), so reporting zeros for work
  that never ran would make a skipped report indistinguishable from a
  layout of entirely floating gates.
- Every `levels[].verdict` is `"unchecked"` and every
  `gates[].antenna_verdict` is `"unchecked"`.
- Every non-gate level lands in `coverage.skipped` with reason
  `findings_only`, so the envelope names which antenna work was declined
  and why.
- `status` is `"not_checked"` and the exit code `4` when there are no
  `erc_findings` — exactly the antenna answer a run with neither `--pdk` nor
  a spec `antenna_limits` entry already gives, not a new token. Any finding
  outranks it: `status` is then `"violations"` and the exit code `3`, exactly
  as in a full run. A connectivity-only caller still gates on `erc_status`,
  as on any run whose antenna levels went ungraded (see "Two verdicts"
  above).
- The top-level `findings_only` field is `true`, so a reader that finds a
  `null` accumulation can tell "this run declined to measure it" from a
  malformed report without inferring it from `coverage`.

**`--findings-only` and `--pdk` are mutually exclusive.** Passing both
exits `1`. Wrappers should omit `--pdk` on findings-only runs.
`--findings-only` skips antenna accumulation and grading even when the
spec supplies `antenna_limits`. A connectivity finding still gives
`violations` (exit `3`), and an empty `erc_findings` gives `not_checked`
(exit `4`).

The flag is **opt-in and inert by default**: an invocation that does not
pass it produces exactly the report it always did, `findings_only: false`
included, with no field newly nullable.

**Committing the report: `--omit-antenna-tables` (issue #3011).** On a dense
layout a `--findings-only` report is still large (the issue measured ~20 MB
for ~8000 gates), and most of it carries no information: `gates[]` (every
level `unchecked`, every area `null`) and the antenna `coverage` block
(every entry `skipped: findings_only`). Add `--omit-antenna-tables` to emit
the tool's own output without them, rather than projecting keys away
afterwards:

```bash
klt erc routed.gds supply.erc.json --findings-only --omit-antenna-tables --format json
```

- `gates` is `[]`; `gate_count` is still the real gate count.
- `antenna_tables_omitted` is `true`.
- `coverage` (antenna scope) keeps its shape and passes the common coverage
  validation, but the per-gate/per-level `skipped` entries become a single
  entry (id `antenna:[]`, reason `findings_only`) and the
  `gate_reference_level` `inapplicable` entries a single entry (id
  `antenna:["gate_reference_level"]`). Each entry's `count` gives the number
  of units it represents. A `no_gates` entry keeps its unit shape.
  `coverage_state` is unchanged.
- `status`, `erc_status`, `erc_findings`, `erc_finding_count`,
  `erc_coverage`, `nets`, `provenance` and the exit code are identical to the
  same run without the flag — the roll-up is computed before the projection.
- `klt signoff` still recognises the envelope as an ERC report (a `gates`
  list plus `gate_role`) and grades it the same.

Without `--findings-only`, the flag is also accepted on a `--pdk`-less run
whose spec `antenna_limits` grade no level (issue #4385): the same `gates: []`
projection applies, the aggregate `skipped` entry carries reason
`missing_antenna_pdk` instead of `findings_only`, and `status` /
`erc_status` / the exit code are identical to the run without the flag.
Without `--pdk`, when `antenna_limits` grade at least one level, it is a
clean exit-1 error: `gates[]` then carries real verdicts, and this
`--pdk`-less form has no way to keep them. A `--pdk` run uses the graded
form below instead.

### Committing a graded report: `--pdk --omit-antenna-tables` (issue #10216)

A `--pdk` run is the only form that grades antenna ratios, and its `gates[]`
table is dominated by `pass` rows (about 3 kB per gate). Under
`--omit-antenna-tables` it is projected **after** every verdict, the
`any_antenna_violation` roll-up and `coverage` are derived from the full
gate list, so nothing that decides the verdict changes:

```bash
klt erc routed.gds block.erc.json --pdk sky130 --omit-antenna-tables --format json
```

- `gates` keeps, verbatim, every gate whose `antenna_verdict` is not `pass`
  or `pass_partial`: `violate`, `unchecked` and exempt gates (those carrying
  `antenna_exemption`). `pass` and `pass_partial` gates are dropped.
  `gate_count` stays the real total, so `len(gates)` is at most `gate_count`.
  A retained violation's `bbox` is the same box the full run reports
  (issue #11326), so a committed projection still locates it.
- `antenna_summary` is added (see the field table): gate-wide counts per
  `antenna_verdict`, with `pass_partial` counted beside them and `exempt`
  counting the gates carrying `antenna_exemption`, and one entry per graded
  stackup level over the non-exempt gates, in fabrication order — the
  `pass`/`violate`/`unchecked` counts, how many gates have conductor on the
  level, and the worst `antenna_ratio` among the graded levels with its
  `gate_id` (`null` when the level is ungraded; the lowest `gate_id` wins a
  tie).
- `coverage`, `status`, `erc_findings`, `erc_status`, `erc_coverage`, `nets`,
  `provenance` and the exit code are identical to the same run without the
  flag — a `--pdk` projection keeps the full run's coverage records rather
  than the collapsed ones the ungraded forms above use.
- `antenna_tables_omitted` is `true`, and `klt erc --check REPORT --rerun`
  replays the flag from it, so the committed projection re-verifies.
- `klt signoff` still recognises the envelope as an ERC report (a `gates`
  list plus `gate_role`).

`antenna_summary` is absent from every other run, including the ungraded
forms above, so reports already committed under them still `--check`. On a
run where every gate passes, `gates` is `[]` and `antenna_summary.gates`
carries the whole `gate_count` under `pass` (or `pass_partial`).

### Compact findings-only reports

On a large macro a findings-only envelope is dominated by fields that are
null by construction (`gates[].levels[]`, one `coverage.skipped` record per
(gate, level), one `erc.floating_gate` checked id per gate). `--compact`
(issue #2965) summarises them:

- `gates` stays a **list** but is empty (`klt signoff`'s ERC classifier keys
  on `gates` being a list); `gate_count` still carries the count.
- A top-level `compact` object is added:
  `{gate_count, antenna_levels_skipped, antenna_reference_levels,
  floating_gate_checked, skipped_reason}` (`skipped_reason` is
  `"findings_only"`).
- `coverage.skipped` holds one aggregate record (id `antenna:["levels"]`,
  reason `findings_only`) when there are skipped levels. With at least one
  gate, `coverage.inapplicable` holds one reference-level record
  (`antenna:["gate_reference_levels"]`, reason `gate_reference_level`).
  Each `count` records the units the group represents. A zero-gate cell
  reports the unit `no_gates` entry.
- `erc_coverage.checked` carries a single `erc.floating_gate:[]` id in place
  of one per gate (present iff a gate exists, so the roll-up is unchanged).
  Every other `erc_coverage` entry — ties, nets, assertions — is untouched.

`nets`, `erc_findings`, `erc_status`, `status` and `provenance` are
identical to the non-compact findings-only run. `--compact` without
`--findings-only` is a clean exit-1 error: a full-antenna run's per-gate rows
carry real verdicts, so there is nothing null to summarise. Default output
omits the `compact` key.

## JSON schema (the contract)

**JSON is the API.** See [`docs/json-contract.md`](../json-contract.md) for
the shared envelope (`schema_version`, error shape, exit codes).

```json
{
  "schema_version": 2,
  "file": {"path": "routed.gds", "scope": "repo"},
  "spec": "erc.json",
  "pdk": "sky130",
  "gate_role": "poly",
  "gate_count": 1,
  "gate_population": {
    "unit": "extracted_net",
    "membership": "positive_gate_layer_area",
    "gate_layer": "66/20",
    "active_layer": null
  },
  "gates": [
    {
      "gate_id": "gate0",
      "net": "GATE_A",
      "bbox": {"left": 0, "bottom": 0, "right": 1000, "top": 2000},
      "gate_area_um2": 2.0,
      "antenna_verdict": "pass",
      "levels": [
        {
          "layer": "poly",
          "step_area_um2": 2.0,
          "cumulative_area_um2": 2.0,
          "antenna_ratio": 1.0,
          "antenna_ratio_max": null,
          "antenna_ratio_source": null,
          "verdict": "unchecked",
          "remedy": null
        },
        {
          "layer": "li1",
          "step_area_um2": 2.0,
          "cumulative_area_um2": 4.0,
          "antenna_ratio": 2.0,
          "antenna_ratio_max": 75.0,
          "antenna_ratio_source": "https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv rule '.li.1', 'Max EA/A w/o diode' column",
          "verdict": "pass",
          "remedy": null
        },
        {
          "layer": "met1",
          "step_area_um2": 1.5,
          "cumulative_area_um2": 5.5,
          "antenna_ratio": 2.75,
          "antenna_ratio_max": 400.0,
          "antenna_ratio_source": "https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv rule '.met1.1', 'Max EA/A w/o diode' column",
          "verdict": "pass",
          "remedy": null
        },
        {
          "layer": "met2",
          "step_area_um2": 1.6,
          "cumulative_area_um2": 7.1,
          "antenna_ratio": 3.55,
          "antenna_ratio_max": 400.0,
          "antenna_ratio_source": "https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv rule '.met2.1', 'Max EA/A w/o diode' column",
          "verdict": "pass",
          "remedy": null
        }
      ]
    }
  ],
  "antenna_rules_not_evaluated": [
    {
      "pdk": "sky130",
      "layer": "poly",
      "rule": ".poly.1",
      "source": "https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv",
      "reason": "not_requested"
    }
  ],
  "nets": [],
  "same_net_groups": [],
  "erc_findings": [
    {
      "rule": "erc.floating_gate",
      "description": "gate net has no connected geometry above the gate layer (floating/uncontacted gate)",
      "net": null,
      "other_net": null,
      "gate_id": "gate1",
      "layer": "poly",
      "bbox": { "left": 10000, "bottom": 0, "right": 10500, "top": 1000 }
    }
  ],
  "erc_finding_count": 1,
  "erc_status": "violations",
  "status": "violations",
  "provenance": {
    "klt_version": "0.4.2",
    "klayout_version": "0.29.8",
    "pdk": { "name": "sky130", "source": "built-in", "version": null },
    "deck": null,
    "input": { "content_hash": "sha256:<hex>", "role": "layout" },
    "spec": { "content_hash": "sha256:<hex>" },
    "devices": [],
    "label_layers": [
      { "name": "met2", "label_layer": "7/5", "label_text_count": 1 }
    ]
  }
}
```

A run whose spec declares `devices[]` echoes what each declaration actually
removed from the connectivity graph:

```json
"devices": [
  {
    "name": "poly_resistor",
    "body_layer": "62/0",
    "on": "poly",
    "body_area_um2": 3.6
  }
]
```

A run that additionally selects `--deck <name>` (issue #2204) populates
`provenance.deck` and adds `source`/`superseded_by` to every
`provenance.devices` entry — both hand-declared and deck-detected. Here an
explicit `devices[]` entry for `poly` wins over the deck's own
auto-detected `ppolyf_u` match for the same role:

```json
"provenance": {
  "deck": {
    "name": "gf180mcu",
    "content_hash": "sha256:<hex>",
    "released": true
  },
  "devices": [
    {
      "name": "my_resistor",
      "body_layer": "110/5",
      "on": "poly",
      "body_area_um2": 3.6,
      "source": "declared",
      "superseded_by": null
    },
    {
      "name": "ppolyf_u",
      "body_layer": "30/0",
      "on": "poly",
      "body_area_um2": 0.0,
      "source": "deck",
      "superseded_by": "my_resistor"
    }
  ]
}
```

A violating `levels[]` entry's `remedy` is populated instead of `null` —
e.g. a `layer_jumping` remedy (`li1` violates its own 75 limit, but the
carried-over cumulative area still clears `met1`'s much looser 400 limit,
so `met1` has margin):

```json
{
  "layer": "li1",
  "step_area_um2": 80.0,
  "cumulative_area_um2": 81.0,
  "antenna_ratio": 81.0,
  "antenna_ratio_max": 75.0,
  "antenna_ratio_source": "https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv rule '.li.1', 'Max EA/A w/o diode' column",
  "verdict": "violate",
  "remedy": {
    "type": "layer_jumping",
    "net": "GATE_A",
    "layer": "li1",
    "target_layer": "met1",
    "justification": "net 'GATE_A' exceeds the antenna-ratio limit at 'li1' (ratio 81 > 75); 'met1' has margin (ratio 82 <= 400) -- route more of this net's connection through 'met1' instead of continuing to accumulate area on 'li1'"
  }
}
```

or, when the violation already originated at a lower level and so carries
forward regardless (a `diode_insertion` remedy):

```json
{
  "layer": "met1",
  "step_area_um2": 350.0,
  "cumulative_area_um2": 431.0,
  "antenna_ratio": 431.0,
  "antenna_ratio_max": 400.0,
  "antenna_ratio_source": "https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/table-Ia-antenna-rules-s8d.csv rule '.met1.1', 'Max EA/A w/o diode' column",
  "verdict": "violate",
  "remedy": {
    "type": "diode_insertion",
    "net": "GATE_A",
    "layer": "met1",
    "target_layer": null,
    "justification": "net 'GATE_A' exceeds the antenna-ratio limit at 'met1' (ratio 431 > 400); the violation is already present at the preceding stackup level ('li1'), so it carries forward regardless of how routing on 'met1' is redistributed -- insert an antenna diode on this net at 'met1' to bleed off accumulated charge"
  }
}
```

| Field            | Type            | Description                                                                                    |
| ---------------- | --------------- | ------------------------------------------------------------------------------------------------ |
| `schema_version` | integer         | `2` (issue #2703: `file` became a `{path, scope}` envelope; 1 → 2). Every Phase 1b/1c field was added additively (see "Phase scope" above). |
| `file`           | object          | (issue #2703) The input layout as `{path, scope}`: `scope: "repo"` with a repo-relative `path`, or `scope: "external"` with `path: null` outside any repo (the absolute path is never emitted). `--check`/`--rerun` still accept a schema-1 bare string. |
| `top`            | string          | Name of the cell ERC analysed, including an automatically selected top. |
| `spec`           | string          | The spec file path exactly as provided.                                                          |
| `pdk`            | string \| null  | The `--pdk` value exactly as provided; `null` if omitted.                                        |
| `findings_only`  | boolean         | (issue #2219) Whether `--findings-only` was passed — i.e. whether the per-gate antenna accumulation was skipped. `false` for every ordinary run. When `true`, `levels[].step_area_um2`/`cumulative_area_um2`/`antenna_ratio` are `null` and every level is in `coverage.skipped` for reason `findings_only` — see "Findings-only runs" above. |
| `antenna_only`   | boolean         | (issue #12120) Present, and `true`, **only** with `--antenna-only`: no connectivity rule ran — see "Antenna-only runs" above. Absent otherwise. |
| `compact`        | object          | (issue #2965) Present **only** with `--findings-only --compact`: counts replacing the omitted per-gate rows — see "Compact findings-only reports" above. Absent otherwise. |
| `gate_role`      | string          | The `stackup[0].name` value — the gate-role layer's own name.                                    |
| `gate_count`     | integer         | The number of gate **nets**: one per extracted net that qualifies under `gate_population`, not one per placed transistor, so geometry that joins two gate nets lowers it — two ASAP7 inverters report `6`, and `4` once a filler between them bridges their gate stripes (issue #10423, see "`gate_count` counts extracted nets, so joining geometry changes it" above). `0` on a passive-only cell (issue #2896). Equals `len(gates)` except under `--omit-antenna-tables`: there `gates` is `[]` on an ungraded run, and on a `--pdk` run (issue #10216) holds only the gates that did not pass, so `len(gates) <= gate_count`. |
| `gate_population` | object         | (issue #10423) What `gate_count` counts and how a net qualified in this run. Always present, derived from the spec alone: it is not an input to any count, finding, roll-up or exit code. |
| `gate_population.unit` | string     | Always `"extracted_net"`: one `gates[]` entry, and one unit of `gate_count`, is one net of the extracted connectivity graph. `erc.floating_gate` is graded once per such net. |
| `gate_population.membership` | string | The rule that made a net a gate: `"positive_gate_layer_area"` — any positive area on `gate_layer` — when `stackup[0].active_layer` is omitted; `"positive_gate_active_overlap_area"` — a positive area of overlap between the net's `gate_layer` geometry and `active_layer` — when it is supplied (issue #1979). The area is measured on the gate role as the connectivity graph holds it, after any `devices[]` / `--deck` body carve-out on that role (`provenance.devices`). |
| `gate_population.gate_layer` | string | `stackup[0].layer` as `"<layer>/<datatype>"`. |
| `gate_population.active_layer` | string \| null | `stackup[0].active_layer` as `"<layer>/<datatype>"`; `null` when the spec omits it. |
| `antenna_tables_omitted` | boolean | (issue #3011) Whether `--omit-antenna-tables` was passed: the all-ungraded `gates` is `[]` and the antenna `coverage` entries are collapsed; on a `--pdk` run (issue #10216) `gates` keeps the non-passing rows, `antenna_summary` is added and `coverage` is unchanged. `false` for every other run — see "Findings-only runs" and "Committing a graded report" above. |
| `gates`          | array\<object\> | One entry per net with nonzero area on the gate-role layer — see below.                          |
| `gates[].gate_id`| string          | `"gate<index>"`, ascending in internal net-id order (stable within one run, not guaranteed stable across `klt`/KLayout versions). |
| `gates[].net`    | string \| null  | The net's own label text, if any `stackup` role's `label_layer` carries one; `null` if unlabelled. |
| `gates[].bbox`   | object          | (issue #11326) `{"left", "bottom", "right", "top"}`, integers in raw database units — the `erc_findings[].bbox` convention — bounding **all of this net's gate-role geometry** in the analyzed top cell: the merged `stackup[0]` polygons the connectivity graph assigns to the net, and nothing else. It is the gate, not the route: conductor on `stackup[1:]` and the `vias[]` cuts lie outside it however far they run, and it is **not** cut down to the `poly ∩ diff` overlap when `stackup[0].active_layer` is supplied (that smaller area is `gate_area_um2`), so the same drawn gate reports the same box with or without `active_layer`. On **every** `gates[]` row — labelled or unlabelled, `violate`, `pass`, `unchecked` or exempt, under `--findings-only` too — so a `violate` row whose `net` is `null` can still be located in a viewer; for a floating gate it is the same box that gate's `erc.floating_gate` finding reports. A graded `--omit-antenna-tables` projection keeps it verbatim on every retained row. |
| `gates[].gate_area_um2` | number   | This net's own merged area on the gate-role layer, in µm² — or, when `stackup[0].active_layer` is supplied, that area intersected with the active/diffusion layer (`poly ∩ diff`, issue #1979). Identical to `levels[0].cumulative_area_um2` only when `active_layer` is omitted. |
| `gates[].antenna_verdict` | string | `"violate"` if any *graded* entry violates (`levels[1:]`, plus `levels[0]` when the spec sets `gate_antenna`; otherwise the gate role is always `"unchecked"` and excluded); else `"pass_partial"` if at least one graded level passed but at least one other graded level is `"unchecked"` (issue #1997 — a genuine coverage gap, e.g. met3-5 on a full sky130 stack); else `"pass"` if every graded level passed; else `"unchecked"` — also the verdict of an exempt declared-supply gate (issue #9453, see `antenna_exemption`). |
| `gates[].antenna_exemption` | object | (issue #9453) Present **only** on a gate net that is a declared supply — a `nets[]` entry with `kind: "supply"`, or a name tied to one by `same_net_as` — in a run that accumulates (absent under `--findings-only`): `{"reason", "nets"}`. Such a gate is exempt from antenna grading: `antenna_verdict` is `"unchecked"`, every `levels[]` quantity is `null` (the `--findings-only` shape), and its levels are one `coverage.inapplicable` record (`antenna:["<gate_id>"]`, reason `supply_net`), never skipped. The one exception is `levels[0]` under `gate_antenna`, which is graded and checked or skipped like any gate's; a violation there makes `antenna_verdict` `"violate"`. See "Declared-supply gate nets are exempt" above. |
| `gates[].antenna_exemption.reason` | string | Always `"supply_net"` — the same token as the gate's coverage record carries. |
| `gates[].antenna_exemption.nets` | array\<string\> | The `kind: "supply"` `nets[].name` values the exemption rests on, sorted — the supply declarations, not an alias label the net happened to carry. |
| `gates[].antenna_diode` | object | (issue #11761) Present **only** on graded (non-exempt) gates of a `--pdk ihp-sg13g2` run: `{"status", "unavailable_reason", "connected_diffusion_area_um2", "connected_marked_diode_area_um2", "credit_eligible", "credit_withheld_levels"}`. See "Protection-diode evidence and credit" above. |
| `gates[].antenna_diode.status` | string | `"assessed"` or `"unavailable"`. |
| `gates[].antenna_diode.unavailable_reason` | string \| null | `null` when assessed; else `"gate_layer_not_gatpoly"`, `"active_layer_not_activ"` or `"no_metal1_contact"`. |
| `gates[].antenna_diode.connected_diffusion_area_um2` | number \| null | Contacted non-gate diffusion connected to the net, µm² — the quantity the credit is decided on. `null` when unavailable. |
| `gates[].antenna_diode.connected_marked_diode_area_um2` | number \| null | The part of that area that is a marked `dantenna`/`dpantenna`, µm². `null` when unavailable. |
| `gates[].antenna_diode.credit_eligible` | boolean | `connected_diffusion_area_um2 > 0.16`; `false` when unavailable. |
| `gates[].antenna_diode.credit_withheld_levels` | array\<string\> | `levels[].layer` names of an eligible gate that keep `Ant_b` because the ratio cannot be established over the completed net; else empty. |
| `gates[].levels` | array\<object\> | One entry per `stackup` role, in fabrication order — see below.                                  |
| `levels[].layer` | string          | The contributing `stackup` role's own `name`.                                                     |
| `levels[].step_area_um2` | number \| null | This net's own merged area on this role's layer, in µm². `null` on a `--findings-only` run (issue #2219) — the accumulation was not performed — and on an exempt declared-supply gate (issue #9453). |
| `levels[].cumulative_area_um2` | number \| null | Running sum of `step_area_um2` from `stackup[0]` through this role, inclusive, in µm². `null` on a `--findings-only` run or an exempt gate. |
| `levels[].antenna_ratio` | number \| null | `cumulative_area_um2 / gate_area_um2` for this level; `null` on a `--findings-only` run or an exempt gate. `1.0` at `stackup[0]` (the gate level) when `active_layer` is omitted; otherwise reflects the raw-poly-vs-`poly ∩ diff` area difference (see "Gate area: `poly ∩ diff` vs. raw poly area" above) — `"unchecked"` there. A gate level graded under `gate_antenna` reports perimeter × thickness / gate area instead (issue #11774). |
| `levels[].antenna_ratio_max` | number \| null | The resolved limit for this role (the spec's `antenna_limits` entry if any, else the `--pdk` table), or `null` when unchecked (no limit for the role, the gate level without a graded `gate_antenna`, or an exempt gate). On a `--pdk gf180mcu` level with `diode_credit` it is the 400 limit restated on `antenna_ratio`, so it can be above or below 400. |
| `levels[].antenna_ratio_source` | string \| null | A citation for `antenna_ratio_max` (source URL + rule id + column), `"spec antenna_limits[<i>]: <source>"` for a caller-supplied limit (`"spec gate_antenna: <source>"` on the gate level), or `null` when unchecked. |
| `levels[].verdict` | string        | `"pass"`, `"violate"`, or `"unchecked"` — see "Antenna-ratio verdict" above.                      |
| `levels[].remedy` | object \| null | Fix guidance (issue #908, Phase 3) — `null` unless `verdict == "violate"`. See "Antenna-violation fix guidance" above and below. |
| `levels[].diode_credit` | object | (issue #12368) Present **only** on a graded metal level of a `--pdk gf180mcu` run whose limit is the built-in one: `{"status", "unavailable_reason", "numerator_area_um2", "oxide_classes"}`, and `verdict` is the credited verdict. See "Connected-diode credit" above for every field. |
| `levels[].gate_antenna` | object | (issue #11774) On `levels[0]` only, and only when the spec sets `gate_antenna` (absent on `--findings-only` runs): `{"quantity", "unavailable_reason", "perimeter_um", "thickness_um", "thickness_source", "sidewall_area_um2", "gate_area_um2", "polygon_count"}`. See "Gate-layer perimeter rule" above. |
| `levels[].gate_antenna.quantity` | string | Always `"perimeter_area"`. |
| `levels[].gate_antenna.unavailable_reason` | string \| null | `null` when measured; else `"missing_antenna_pdk"`, `"missing_antenna_limit"`, `"missing_film_thickness"` or `"missing_active_layer"`, with every measured field `null`. |
| `levels[].gate_antenna.perimeter_um` | number \| null | Outline outside diffusion of the worst drawn polygon, µm. |
| `levels[].gate_antenna.thickness_um` | number \| null | Film thickness used, µm. |
| `levels[].gate_antenna.thickness_source` | string \| null | Its citation. |
| `levels[].gate_antenna.sidewall_area_um2` | number \| null | `perimeter_um × thickness_um`. |
| `levels[].gate_antenna.gate_area_um2` | number \| null | Gate area of that polygon — the ratio's denominator, which can be smaller than `gates[].gate_area_um2`. |
| `levels[].gate_antenna.polygon_count` | integer \| null | Drawn polygons holding this net's gate oxide, each measured separately. |
| `antenna_rules_not_evaluated` | array\<object\> | (issue #11774) Present **only** when `--pdk` has a gate-layer rule that the run's gates were not judged against: `[{"pdk", "layer", "rule", "source", "reason"}]`; `reason` is `"not_requested"`, `"missing_active_layer"` or `"not_built_in"`. It grades nothing: `status` and the exit code ignore it. |
| `remedy.type`    | string          | `"layer_jumping"`, `"diode_insertion"`, `"area_reduction"` or `"perimeter_reduction"` (gate level only) — see "Antenna-violation fix guidance" above for the selection rule. |
| `remedy.net`     | string \| null  | The violating gate's own net name — identical to `gates[].net`.                                  |
| `remedy.layer`   | string          | The violating `levels[].layer` value — identical to the entry this remedy is attached to.        |
| `remedy.target_layer` | string \| null | For `"layer_jumping"`, the adjacent `stackup` role name to route through instead; `null` otherwise. |
| `remedy.justification` | string    | Human-readable explanation citing the specific ratio/limit values and (for `"layer_jumping"`) the target layer's own margin.     |
| `antenna_summary` | object         | (issue #10216) Present **only** on a `--pdk --omit-antenna-tables` run: what the dropped passing `gates[]` rows said, as counts — `{"gates", "levels"}`. Absent otherwise, including the ungraded `--omit-antenna-tables` forms — see "Committing a graded report" above. |
| `antenna_summary.gates` | object    | Gate-wide counts, one key per `antenna_verdict` — `pass`, `pass_partial`, `violate`, `unchecked` — plus `exempt` (gates carrying `antenna_exemption`, counted only there, since their verdict is `"unchecked"`; one that violates its gate level counts as `violate` instead). The five always sum to `gate_count`. |
| `antenna_summary.levels` | array\<object\> | One entry per graded `stackup` role (`levels[1:]` over the non-exempt gates, and `levels[0]` over every gate under `gate_antenna`), in fabrication order — see below. `[]` when no non-exempt gate exists. |
| `antenna_summary.levels[].layer` | string | The `stackup` role's own `name`. |
| `antenna_summary.levels[].pass` | integer  | Non-exempt gates whose `levels[]` entry for this role is `"pass"`. |
| `antenna_summary.levels[].violate` | integer | Non-exempt gates whose `levels[]` entry for this role is `"violate"`. |
| `antenna_summary.levels[].unchecked` | integer | Non-exempt gates whose `levels[]` entry for this role is `"unchecked"` (the role has no limit). With `pass` and `violate`, sums to the number of non-exempt gates (of all gates, on the gate-role entry under `gate_antenna`). |
| `antenna_summary.levels[].gates_with_conductor` | integer | Non-exempt gates with a nonzero `step_area_um2` on this role. |
| `antenna_summary.levels[].worst` | object \| null | `{"antenna_ratio", "gate_id"}` of the largest `antenna_ratio` among this role's graded (`pass`/`violate`) entries — the lowest `gate_id` on a tie; `null` when none is graded. |
| `nets`           | array\<object\> | (issue #2497) One entry per declared `nets[]` spec entry, in spec order — the island count `erc.unconnected_net` actually graded that net on, retained **whether or not it produced a finding**. `[]` when the spec declares no `nets`. The `matched_islands`/`expected_islands` pair is reporting only (neither is an input to any finding, roll-up, or `status`/`erc_status`); the `unlabelled_*` keys are **not**, since issue #2524 — a surviving remainder is `erc.unlabelled_conductor`. See "`erc.unconnected_net` counts labelled islands, not conductor islands" above, and (issues #2510/#2524) its "Measuring the unlabelled remainder" subsection for the `roles`/`unlabelled_*` keys. |
| `nets[].name`    | string          | The declared `nets[].name`, echoed verbatim.                                                     |
| `nets[].matched_islands` | integer | How many disconnected electrical islands **carry this net's declared label** — `0` when nothing in the layout carries the name at all. This is the number the `erc.unconnected_net` verdict is decided on, and it equals the number of islands the net's conductor geometry forms **only when the stream labels every piece** (see the bound above). On a failing multi-island finding it equals `len(erc_findings[].islands)` for that net. |
| `nets[].expected_islands` | integer | The entry's own `nets[].islands` declaration (issue #2400), default `1` — echoed so a committed report can be graded (`matched_islands == expected_islands` is clean) without the spec document in hand. |
| `nets[].roles` | array\<string\> | (issue #2510) The entry's own `nets[].roles` declaration — the `stackup` roles this net owns outright — echoed so the remainder below is readable without the spec. `[]` when the entry declares none. |
| `nets[].unlabelled_islands` | integer \| null | (issue #2510) How many distinct electrical islands carrying **no label at all** have conductor on any of `roles` — `0` means every piece of conductor on the owned roles is reachable from a label. `null` when `roles` is empty (not measured). Always the **raw** measurement: a declared `unlabelled_allowed_boxes` carve-out narrows what gates, never what was measured (issue #2524). See "Measuring the unlabelled remainder" above for the scoping. |
| `nets[].unlabelled_area_um2` | number \| null | (issue #2510) The unlabelled remainder's area in µm², summed per owned role (each role's merged remainder). `null` when `roles` is empty. Raw, like the count above. |
| `nets[].unlabelled_bbox` | object \| null | (issue #2510) The remainder's extent across all owned roles (`{left, bottom, right, top}`, raw database units — the `erc_findings[].bbox` convention), so a non-zero remainder points at the orphan. `null` when the remainder is empty or not measured. Raw, like the two above. |
| `nets[].unlabelled_allowed_islands` | integer \| null | (issue #2524) How many of `unlabelled_islands` the entry's own `nets[].unlabelled_allowed_boxes` declaration excused — the islands that did **not** gate `erc.unlabelled_conductor` because all of their geometry on the owned roles falls inside a declared box. `0` for an entry that owns roles and declared no boxes; `null` alongside the three raw values when `roles` is empty. The gating count is `unlabelled_islands - unlabelled_allowed_islands`. |
| `same_net_groups` | array\<object\> | (issue #11204) One entry per `nets[].same_net_as` group — the transitive closure, so two or more members — in the spec order of each group's first-declared member, **whether or not the group produced a finding**. `[]` when the spec declares no `same_net_as`. Reporting only: no finding, roll-up or status reads it. See "The islands a tie group falls into" above. |
| `same_net_groups[].members` | array\<string\> | The group's declared `nets[].name` values, in spec order. A name on no island is the text of no label on any extracted conductor; it is kept here, not dropped. |
| `same_net_groups[].island_count` | integer | The number of distinct **labelled** islands across all members, matched on exact label text — under the bound of `nets[].matched_islands`: an island two members share counts once, a member with several islands contributes each, and an unlabelled conductor piece is none. Always the length of `islands`. `1` with `islands == [members]` is the positive statement that the group is one net; above `1` the group is split, even when `erc_status` is `clean`. |
| `same_net_groups[].islands` | array\<array\<string\>\> | The member names on each island, in spec order within an island; the islands are sorted by those names. Counted over the drawn-conductor graph only — a pair joined through the substrate (`provenance.substrate_declared_joins`) stays two islands. |
| `erc_findings`   | array\<object\> | One entry per ERC violation found by the checks in "ERC finding checks" above (issue #861) — empty when clean, or when no `nets`/`ties` spec sections were provided (the `erc.floating_gate` check still always runs). |
| `erc_findings[].rule` | string     | One of `erc.floating_gate`, `erc.unconnected_net`, `erc.multiply_driven_net`, `erc.missing_tie`, `erc.supply_short`, `erc.expected_short_missing` (issue #2463), `erc.unlabelled_conductor` (issue #2524), `erc.missing_conductor`, `erc.unreachable_conductor`, `erc.supply_domain` (issue #8931) — matching `klt drc`'s `violations[].rule` convention. A new rule id is an additive value-set change (`docs/json-contract.md`), not a `schema_version` bump. |
| `erc_findings[].description` | string | Human-readable explanation of this specific finding.                                       |
| `erc_findings[].net` | string \| null | The primary net name implicated (a `nets[].name`/`ties[].net` value, or a gate's own `gates[].net`); for `erc.supply_domain` (issue #8931) the net contacting the NCOMP, `null` in its two unknown states. |
| `erc_findings[].other_net` | string \| null | The second net name implicated, for `erc.multiply_driven_net`/`erc.supply_short`/`erc.expected_short_missing` only; `null` otherwise. The pair is always sorted, so `net` < `other_net` for those rules. |
| `erc_findings[].gate_id` | string \| null | The `gates[].gate_id` implicated, for `erc.floating_gate` only; `null` otherwise.           |
| `erc_findings[].layer` | string \| null | The `stackup`/`ties[].name` role implicated (`erc.floating_gate`'s gate role, a tie's own `name`, or — for `erc.unlabelled_conductor`, issue #2524 — the owned role carrying the most surviving remainder area, ties broken by declared `roles` order, the same "one deterministic layer to open a viewer on" convention `islands[].layer` uses); for a metal `erc.supply_short` (issue #10716) the `stackup` role carrying the most of the merged island's area, by that same convention; for `erc.supply_domain` (issue #8931) the diffusion layer the NCOMP sits on, `22/0`; `null` for `erc.multiply_driven_net` and `erc.expected_short_missing`. |
| `erc_findings[].bbox` | object \| null | Raw-database-unit `{"left", "bottom", "right", "top"}`, matching `klt drc`'s `violations[].bbox` convention; `null` when no single location applies (`erc.multiply_driven_net`/`erc.expected_short_missing`, and the *zero*-match `erc.unconnected_net`, which have no one place to point at). For a **multi-island** `erc.unconnected_net` (issue #2194) this is the box spanning every island — see `islands[]` below for the per-island boxes. For a metal `erc.supply_short` (issue #10716) it is the merged island's whole extent, the `islands[].bbox` convention. For `erc.unlabelled_conductor` (issue #2524) it is the extent of the *surviving* remainder across every owned role, so it points at the orphan rather than at the excluded fill. For `erc.supply_domain` (issue #8931) it is the NCOMP instance's own extent. |
| `erc_findings[].islands` | array\<object\> \| null | (issue #2194) One entry per disconnected electrical island, populated **only** for a multi-island `erc.unconnected_net`; `null` for every other finding (including the zero-match one). Entries are in ascending KLayout cluster-id order — deterministic for a given layout+spec. See "Locating the islands of a multi-island `erc.unconnected_net`" above. |
| `erc_findings[].islands[].bbox` | object \| null | That island's whole extent, unioned across every `stackup` role it has geometry on, in the same raw-database-unit convention as `erc_findings[].bbox`. Populated for every island of a net that resolved to geometry (a labelled net always has `stackup` geometry by construction). |
| `erc_findings[].islands[].layer` | string \| null | The `stackup` role carrying the most of this island's area (ties broken by stackup order) — the most useful layer to open a viewer on, not an exhaustive list of the roles it touches. |
| `erc_findings[].islands[].shape_count` | integer | Number of merged polygons this island has across the `stackup` roles — separates a one-shape orphan stub from a whole sub-block that failed to strap up. |
| `erc_findings[].via` | string | `erc.supply_short` only: `"metal"` when the two names meet through conductor, `"substrate"` when the substrate pass found a shared well or substrate body joining them (its finding then also carries `body`). Absent on every other rule. |
| `erc_findings[].labels` | array\<object\> | (issue #10716) A metal `erc.supply_short` (`via: "metal"`) only: the label positions of `net` on the merged island, then those of `other_net`. Within a name the label the path runs from (or to) comes first and the rest follow by position; at most 16 per name are listed, while `label_count` carries the true total. See "Locating a metal `erc.supply_short`" below. |
| `erc_findings[].labels[].net` | string | Which of the two declared names the label spells: `net` or `other_net`. |
| `erc_findings[].labels[].layer` | string | The `stackup` role whose `label_layer` carries the label. |
| `erc_findings[].labels[].x`, `erc_findings[].labels[].y` | integer | The label's position, in raw database units. |
| `erc_findings[].label_count` | integer | (issue #10716) How many labels of the two names the island carries in all — the length `labels` would have without its per-name cap. |
| `erc_findings[].path` | array\<object\> \| null | (issue #10716) A metal `erc.supply_short` only: *a* shortest conductor path between a label of `net` and a label of `other_net`, closest pair over all their labels, as the shapes it crosses from `net`'s label to `other_net`'s. At most 256 shapes: a longer path keeps its first and its last 128. `null` when no path could be walked. See "Locating a metal `erc.supply_short`" below. |
| `erc_findings[].path[].layer` | string | The shape's role: a `stackup` name, or a `vias[]` name for the via shape a path crossing layers includes. |
| `erc_findings[].path[].bbox` | object | The shape's box, in the same raw-database-unit convention as `erc_findings[].bbox`. |
| `erc_findings[].path_shape_count` | integer \| null | (issue #10716) The path's true length in shapes — the length `path` would have without its cap; `null` when `path` is. |
| `erc_findings[].path_bbox` | object \| null | (issue #10716) The box spanning the whole path, the part of the island to open first; `null` when `path` is. |
| `erc_findings[].foundry_rule` | string | (issue #8931) `erc.supply_domain` only: the gf180mcu row the instance falls under, `"DF.15a"` (inside Dualgate) or `"DF.15b"` (outside). |
| `erc_findings[].instance` | string | (issue #8931) `erc.supply_domain` only: the NCOMP instance, `"ncomp@<left>,<bottom>,<right>,<top>"` in the same raw database units as `bbox`. |
| `erc_findings[].bound_rail` | string | (issue #8931) `erc.supply_domain` only: the `rail_bindings` net the foundry row assigns to this instance. |
| `erc_findings[].net_state` | string | (issue #8931) `erc.supply_domain` only: `"wrong_rail"` (a named net that is not the bound rail), `"net_unnamed"` (the contacting net carries no label) or `"net_unresolved"` (no Contact cut reaches a declared conductor). The last two are the *unknown* states — findings, never a pass. |
| `erc_findings[].device_markers` | array\<string\> | (issue #8931) `erc.supply_domain` only: the deck's device-recognition markers drawn over the instance, as `"<PDK layer name> <layer>/<datatype>"` (e.g. `"Dualgate 55/0"`, `"Schottky_diode 241/0"`); `[]` for a bare n+ tie. |
| `erc_finding_count` | integer      | `len(erc_findings)`.                                                                              |
| `erc_status`     | string          | (issue #2179) The **connectivity** half's own roll-up, graded on `erc_findings` and the `nets[]`/`ties[]` work actually declared (`erc_coverage`), independently of any antenna table: `"violations"` if `erc_finding_count > 0`, else `"clean_partial"` if any requested connectivity work was skipped (a degenerate `ties[]` declaration — a degenerate tap, issue #2199, or a degenerate well assertion, issue #2255), else `"clean"`. Antenna violations never appear here — see "Two verdicts: `status` (antenna) vs. `erc_status` (connectivity)" above for which field to gate on. Vocabulary is the shared rollup one, so `"not_checked"` is a reachable token a reader must accept, but only an `--antenna-only` run (issue #12120) reports it. |
| `erc_coverage`   | object          | (issue #2179) `erc_status`'s own checked-work block, `scope: "connectivity"` — see "Checked-work coverage" below. Additionally carries `layers_in_stream_without_declaration` (issue #2389), the drawn-but-undeclared layer disclosure, which grades nothing. |
| `ties_disclosure` | object \| null | (issues #2234, #2247, #2541) The spec's top-level `ties_disclosure`, echoed verbatim (`{"reason": <string>}`, plus `"kind": "unexpressible"\|"tool_limitation"` and `"undeclared_classes": [<string>, …]` when the spec declared them); `null` when the spec did not declare one. Prose for a human reader — the machine-readable channel is `erc_coverage`, which carries one `inapplicable` entry per disclosed class. See "A tie with no distinguishing marker layer at all", "When the obstacle is the build, not the stream", and "Disclosing one class while declaring another" above. |
| `status`         | string          | (issue #1968; `"clean_partial"` added by #2115) `"violations"` if any connectivity/antenna finding exists; otherwise, per the [common rollup rule](../coverage-contract.md) (#2109) applied to `coverage`: `"not_checked"` if no antenna level was graded (known zero checked work), `"clean_partial"` if every graded level passed but some requested antenna work was skipped (e.g. a full sky130 stack whose met3-5 roles have no antenna-ratio limit), else `"clean"`. A roll-up of both independent violation signals this envelope carries, mirroring `klt drc`'s own `"clean"`/`"violations"` split. This is what `klt signoff` reads as this command's pass/fail verdict — `"clean_partial"` is not signoff's unconditional pass. |
| `provenance`     | object          | (issue #1968) The shared reproducibility block — see [`docs/json-contract.md`](../json-contract.md)'s "Shared `provenance` block". `provenance.input.content_hash` is `<file>`'s own hash; `provenance.pdk` is populated (`{"name": <pdk>, "source": "built-in", "version": null}`) only when `--pdk` was given, `null` otherwise — see that section's `klt erc` exception note on why `source`/`version` differ from every other verb's PDK-resolution-backed `provenance.pdk`. `provenance.deck` (issue #2204) is populated the same `{name, content_hash, released}` way every other `--deck`-taking verb populates it, only when `--deck` was given; `null` otherwise (and always `null` before issue #2204, since `klt erc` applied no rule/model deck at all until then). `provenance.spec.content_hash` (issue #2036) is `<spec>`'s own hash, in the same `sha256:`-prefixed form — the extra key `klt erc` carries because its verdict depends on two inputs, not one, and a report pinning only the layout can't be re-verified against the declarations it was actually run with. `provenance.spec.canonical_content_hash` (issue #12244) hashes the parsed spec without its `_comment` annotations. |
| `provenance.devices` | array\<object\> | (issue #2183) One entry per `devices[]` declaration, in spec order — `{"name", "body_layer", "on", "body_area_um2"}`, where `body_area_um2` is the area this declaration **actually** subtracted from `on`'s conductor region — `area(marker ∩ on's own drawn region)`, **not** the marker layer's own area (issue #2226), since a device-body marker is conventionally drawn with enclosure past the conductor it marks. `0.0` therefore means this declaration changed nothing at all: its marker layer carries no geometry in this layout, is drawn on a different datatype, or does not touch the role it was declared `on` (that last case also warns on stderr). `[]` when the spec declares no `devices` and no `--deck` was selected. A carve-out changes which nets exist, and therefore which `erc.supply_short`/`erc.unconnected_net` findings are possible, so it has to be readable from the report rather than only from the spec. When `--deck` selects a curated deck (issue #2204), every entry — hand-declared and deck-detected alike — additionally carries `source` (`"declared"` \| `"deck"`) and `superseded_by` (`string` \| `null`, the hand-declared device name that pre-empted a deck-detected match for the same role); the deck's own matches are appended after the spec's declared entries, and a deck match whose conducting-body layer names no declared role appears with `"on": null`. For a deck-detected entry `body_area_um2` is the recognised body's own area (`body & marker`, narrowed by `requires`/`excludes`) and never the severed terminal-enclosure band — a per-layer result shared by every resistor on the role, which changes connectivity but is not attributable to one entry (issue #11508; see "Terminal-enclosure bands" above). Both keys are omitted entirely when `--deck` was not given — see "Deck-driven device-marker auto-detection" above. |
| `provenance.net_exclusions` | array\<object\> | (issue #2524) One entry per `nets[]` entry that declared `unlabelled_allowed_boxes`, in spec order — `{"net", "boxes", "excluded_islands", "excluded_area_um2"}`, where `boxes` echoes the declaration verbatim (micrometre `[left, bottom, right, top]`) and the two `excluded_*` values are what it **actually** removed from the unlabelled remainder `erc.unlabelled_conductor` is graded on. `[]` when no declared net asked for one. The same auditability contract `provenance.devices` establishes one level down: a declaration that *suppresses a finding* has to be readable from the report, or two runs of the same layout disagree about `erc.unlabelled_conductor` with nothing in either payload to say why. `excluded_islands: 0` with a non-zero `excluded_area_um2` is the per-island rule working as intended (a box that bit into an island without covering it); both zero means the declaration changed nothing at all — a box over empty space, a mis-transcribed coordinate — distinguishable from one that bit, exactly as `provenance.devices[].body_area_um2 == 0.0` is. |
| `provenance.label_layers` | array\<object\> | (issue #2415) One entry per `stackup` role that declares a `label_layer`, in stackup order — `{"name", "label_layer", "label_text_count"}`, where `name` is the role name, `label_layer` the normalized `"<layer>/<datatype>"` string, and `label_text_count` a non-negative integer: the number of text objects on that layer in the analysed top-cell hierarchy, before any conductor-overlap filtering — the same collection the label is registered onto the connectivity graph from. It counts **occurrences**, not unique strings: a label drawn twice, or a labelled child cell instantiated three times, counts each copy. Roles with no `label_layer` produce no entry; `[]` when no role declares one. Two roles sharing one label layer each keep their own entry (with the same count). Measured once on the primary connectivity graph, so declaring `ties[]` never duplicates entries, and a `--findings-only` run reports the same array as a full one. `0` is exactly the condition the stderr warning names (issue #2401): no text was present — which usually means a mis-transcribed layer/datatype, but does not prove it. A positive count does **not** establish that the labels touch the intended conductor. This is evidence, not a finding: it changes no `erc_findings`, `status`, coverage or exit code. Reports predating issue #2415 lack the key; read its absence as "this evidence was not recorded", **not** as `[]`. |

## Checked-work coverage

The [common v1 coverage contract](../coverage-contract.md) is additive to
this command's existing envelope. This command reports **two** scopes,
because it performs two independent bodies of checked work (issue #2179):

With `--pdk`, ERC matches non-gate stackup names to the antenna rule table
case-insensitively. Reports keep the spelling from the spec, and a spec's
layer-specific limit takes precedence. If none of the names match, ERC prints
one warning to stderr listing the stackup names and the PDK table's keys.

`coverage.scope` is `antenna`. Checked IDs name each gate/non-gate level
actually compared against a limit. Levels with no limit (no `--pdk` and no spec `antenna_limits` entry, or a
`--pdk` table lacking the role) are skipped
(`missing_antenna_pdk`/`missing_antenna_limit`), as is every non-gate level
of a `--findings-only` run (`findings_only`, issue #2219 — the caller
declined the accumulation, the same shape of caller-side skip as omitting
`--pdk`); the gate reference level is inapplicable unless the spec's
`gate_antenna` requests its rule, when it is checked or skipped like any other
(skips whose reason differs from the run's group under id
`antenna:["gate_levels"]`). A cell with no gate at all
(passive-only, issue #2896) records one inapplicable entry, id `antenna:[]`,
reason `no_gates` -- independent of `--pdk`/`--findings-only`.

When at least one antenna level is graded, `coverage.skipped` groups the
ungraded gate/level pairs by skip reason and `coverage.inapplicable` groups
the gate reference levels separately. Each group's `count` gives its units
of work. Checked IDs and `gates[].levels[]` keep the per-gate results.

A gate net that is a declared supply (issue #9453) is **inapplicable**, not
skipped: one record per exempt gate, id `antenna:["<gate_id>"]`, reason
`supply_net`, `count` = that gate's `levels[]` length (less its gate level
under `gate_antenna`, which is checked or skipped), in every mode — beside
the grouped reference levels of the graded gates, whose own
`gate_reference_level` count leaves the exempt ones out. An exemption is
never a requested skip, so it cannot make the scope partial; a run in which
every gate is exempt has known-zero checked work and reports
`nothing_checked_reasons: ["supply_net"]`. See "Declared-supply gate nets
are exempt" above.

`erc_coverage.scope` is `connectivity`, and grades the `erc_findings` rules,
which need no `--pdk` at all. One checked ID per subject actually checked:
per discovered gate (`erc.floating_gate`), per declared `nets[]` entry
(`erc.net_connectivity` — the `erc.unconnected_net`/
`erc.multiply_driven_net`/`erc.supply_short`/`erc.expected_short_missing`/
`erc.unlabelled_conductor`
rules all key off the same declaration), and per declared `ties[]` entry (`erc.missing_tie`). A spec
that declares no `nets`/`ties` asked for none of that work, so those rules
are recorded as **inapplicable** (`no_nets_declared`/`no_ties_declared`,
or — when the spec's top-level `ties_disclosure` was given — one of
`ties_disclosed_unexpressible` (issue #2234) / `ties_disclosed_tool_limitation`
(issue #2247, `kind: "tool_limitation"`) in place of `no_ties_declared`),
never skipped —
an undeclared rule must not make this scope partial, and the distinction is
what lets a consumer tell "no supply was declared, so `erc.supply_short`
was never computed" from "the declared supplies came back clean" off the
envelope alone. A passive-only cell (issue #2896: poly resistors, MoM/MiM
capacitors, no transistor gate -- including a gate-poly body excluded by
`active_layer` or a `--deck` device carve-out) with `nets[]`/`ties[]`
declared runs the connectivity rules as usual and reports `gate_count: 0`,
`gates: []`; the antenna scope then carries one **inapplicable** entry
with reason `no_gates` (never skipped: no antenna work was requested that
failed to run). Top-level `status` is then `not_checked`/exit 4 (zero
antenna levels graded, the shared rollup), or `violations` if a
connectivity finding exists; read `erc_status`/`erc_coverage` for the
connectivity verdict. A run with no gate and no declared `nets[]`/`ties[]`
asked for nothing gradable and is exit 1, not a zero-coverage report.

**Gating on ties (issue #4915).** `erc_coverage.missing_tie_checked` is an
always-present boolean: `true` iff at least one `erc.missing_tie:*` identity is
in `checked`. It is `false` when the spec declares no `ties[]` (with or without
`ties_disclosure`) and when every declared tie was skipped as degenerate. A gate
that counts `erc.missing_tie` findings must require `missing_tie_checked ==
true` before reading zero findings as a pass; `erc_status: clean` alone does
not imply the tie check ran. For a PDK whose library has no tap/endcap cells,
declare `ties_disclosure` (`kind: "unexpressible"`) so the inapplicable reason
is `ties_disclosed_unexpressible` rather than `no_ties_declared`. The field is
additive and moves no verdict.

A disclosure that names `undeclared_classes` (issue #2541) additionally
records one `erc.missing_tie:["<class>"]` **inapplicable** entry per named
class, carrying the same reason token, whether or not `ties` is empty —
the only way a *partial* declaration (one well class declared and checked,
another honestly inexpressible) can state that considered omission in the
envelope rather than only in the prose `ties_disclosure` echo. Inapplicable
rather than skipped for the same reason the empty-`ties` disclosure is, so
it never moves `erc_status`.

A declared `ties[]` entry is the one case this scope records as **skipped**:
work that was requested and could not be performed. Five reasons today —
`degenerate_tap_declaration` (issue #2199: the declared tap region is
indistinguishable from an ordinary source/drain contact),
`degenerate_well_assertion` (issue #2255: a caller-asserted substrate region
is indistinguishable from the whole top-cell extent),
`degenerate_well_selection` (issue #2339: a declared well-side class
selection — marker layers, or issue #2540's literal-geometry
`well_requires_boxes`/`well_excludes_boxes`, one test for all four — kept every
merged shape of the drawn `well_layer`, or none of
them), `empty_well_region` (issue #2377: a *drawn* `well_layer` that
draws no geometry at all in this stream — a typo'd layer/datatype, a PDK
whose tub layer number changed, a GDS written without the tub layer; never
applicable to an asserted `well_boxes` region, which cannot be empty after
spec validation), and `degenerate_connect_target` (issue #7419: a
through-less tie whose `connect_to` stackup role interacts with none of
its tap sites anywhere in the stream — no tap site of this tie touches
`connect_to`, so the tie cannot pass; check the stackup declares the
conductor path the PDK uses, e.g. LISD for ASAP7. The findings stand: a
genuinely untied block can legitimately carry both this skip and the
per-well findings, which is the residual ambiguity the skip exists to
name). The well tests are applied first when more than one would
hold, since the tap narrowing is measured inside the well region, and the
connect-target test last, after the tap test. Any of
them is a requested skip, so it does make the scope partial — see "A
degenerate tie is reported as skipped, not as a pass", "A block with no
drawn well at all", and "One well layer, two bias classes" above.

**Supply-domain work (issue #8931).** A spec that declares `rail_bindings`
adds `erc.supply_domain` entries to the three work lists; a spec that does
not adds none, byte-identically.

- `checked` carries `erc.supply_domain:["<foundry row>","<bound rail>"]` for
  each bound row with at least one decided instance — an instance that is
  the confirmed allowed supply, or a finding.
- `skipped` carries the row's identity with `contact_layer_not_declared`
  when the stackup declares no role on the layer that contacts NCOMP, and
  one `erc.supply_domain:["<foundry row>","instance","<instance>"]` record
  per NCOMP under a marked 10 V device with `mv_device_unresolved`, whose
  `missing` names the markers. Either makes `erc_status` `clean_partial`.
- `inapplicable` carries `erc.supply_domain:["<foundry row>","<bound rail>"]`
  with `no_checkable_geometry` for a bound row whose predicate selects
  nothing in this stream, and `erc.supply_domain:["<foundry row>"]` with
  `rail_not_bound` when NCOMP of a row the spec left unbound exists. Neither
  moves `erc_status`.

**No new coverage list for a well-side selection.** `well_requires`/
`well_excludes` narrow *drawn* geometry, exactly as `tap_requires` does, so
a tie graded through one is an ordinary geometrically-derived pass and
appears only in `checked`. Their literal-geometry counterparts
(`well_requires_boxes`/`well_excludes_boxes`, issue #2540) add no list either
— but they *do* land the tie in the existing `checked_by_well_assertion`, since
the partition they express is the caller's word rather than something the
stream draws. The two lists below exist because a caller *assertion* is not
corroborated by the stream; a marker-layer selection is.

`erc_coverage` additionally carries two assertion lists, both subsets of
`checked`, both `[]` when unused, and both purely informational — additive
to the four common-contract lists, so a consumer that only reads
`checked`/`skipped`/`inapplicable` sees an asserted tie exactly as it sees
any other checked, non-degenerate tie:

- `checked_by_assertion` (array\<string\>, issue #2234) — the work
  identities whose **tap** region was derived (at least in part) from a
  caller assertion (`ties[].tap_boxes`) rather than pure PDK-marker
  narrowing — or (issue #9067) whose **net** was named by one
  (`ties[].anchor`) rather than resolved through label text.
- `checked_by_well_assertion` (array\<string\>, issues #2255 and #2540) — the
  work identities whose **well side** depends on a region or bias-class
  selection declared by the caller. For `ties[].well_layer: null`, the caller
  supplies coordinates in `ties[].well_boxes`, names the drawn layers in
  `ties[].well_complement_of`, or both. For a drawn well, the caller can select the
  bias class with `ties[].well_requires_boxes` or `ties[].well_excludes_boxes`.
  The spec identifies which form was used. A tie can also appear in
  `checked_by_assertion` when its tap was caller-named.

`erc_coverage` carries one further key that is not a work-item list at all:

- `layers_in_stream_without_declaration` (array\<string\>, issue #2389) —
  the `"<layer>/<datatype>"` pairs this layout draws that the spec declares
  nowhere, sorted by `(layer, datatype)`, `[]` when every drawn layer is
  declared. Pure disclosure, mirroring `klt drc`'s
  `coverage.layers_in_stream_without_rules`: it is not an input to
  `erc_status` (nor `status`), emits no finding, and is narrowed to the
  curated deck's conducting layers when `--deck` is given, except that an
  undeclared layer carrying text shapes is always named (an undeclared label
  purpose otherwise reads as absent labels). See "Layers this
  stream draws that the spec never declared" above.
- `well_assertion_coverage` (array\<object\>, issue #2427) — one entry per
  non-degenerate tie that asserted its substrate region (`well_layer: null` +
  `well_boxes`), sorted by `id`, `[]` when no tie used that form. Each entry:
  `id` (the tie's `erc.missing_tie` work identity), `tap_layer`
  (`"<layer>/<datatype>"`), `drawn_tap_area_um2` (merged drawn area of that
  layer outside every drawn well a sibling `ties[]` entry names — the
  substrate side, issue #9344 — and outside this tie's own
  `well_complement_of` layers, before any `tap_requires`/`tap_boxes`
  narrowing), `uncovered_tap_area_um2` (the part of it outside every asserted
  polygon), `uncovered_tap_fraction` (their ratio, `null` when no such tap
  geometry is drawn) and `extent_uncovered_fraction` (the share of the
  top-cell extent the assertion leaves out — the quantity the degeneracy test
  thresholds; it is about the extent, not the tap layer). It
  makes an assertion that has gone *stale* — devices added outside it since it
  was written, which `erc.missing_tie` then never examines — visible as a
  number trending upward across revisions instead of as silence. What the
  fraction is a fraction *of* is "A substrate assertion beside a drawn well"
  above. Pure disclosure, like `layers_in_stream_without_declaration`: no
  threshold, no skip, no finding, no effect on `erc_status`/`status`.
  Additive; absent from evidence produced before it existed.
- `well_selection_coverage` (array\<object\>, issue #9357) — one entry per
  drawn `"<layer>/<datatype>"` that at least one `ties[]` entry selects on
  (`well_requires`/`well_excludes`, `well_requires_boxes`/
  `well_excludes_boxes`, `well_requires_cells`/`well_excludes_cells`), sorted
  by `(layer, datatype)`, `[]` when no tie declares a selection. Each entry:
  `well_layer`, `drawn_area_um2` (the merged drawn area of that layer),
  `uncovered_area_um2` and `uncovered_shape_count` (the area and merged-polygon
  count outside the union of **every** entry's selected well region on that
  layer — selected or not, since an unselected entry claims every shape, and
  graded or skipped, since a skipped entry still runs the per-well loop) and
  `uncovered_fraction` (their ratio, `null` when the layer draws nothing). A
  non-zero count is drawn well geometry that no `erc.missing_tie` per-well
  loop visited: an incomplete box or marker partition, which the per-entry
  `degenerate_well_selection` test cannot see and `erc_status` does not
  reflect. A tie asserting its region (`well_layer: null`) has no layer to
  measure and emits no entry. Pure disclosure, exactly like
  `well_assertion_coverage`: no threshold, no skip, no finding, no effect on
  `erc_status`/`status`. Additive; absent from evidence produced before it
  existed. See "A two-class tub with no marker layer to separate them" above.
- `tap_class_coverage` (array\<object\>, issue #10122) — one entry per
  checked well of a `ties[]` entry whose verdict rests on `tap_is_dedicated`
  alone (not skipped, and no narrowing removed anything from the drawn
  `tap_layer` inside the well), where the well's own positive-area tap sites
  show more than one tap class. Sorted by `(id, well_bbox, reason)`, `[]`
  when nothing is disclosed. Each entry: `id` (the tie's `erc.missing_tie`
  work identity), `well_bbox` (the merged well polygon, database units, a
  finding's `bbox` shape), a stable `reason` and its evidence —
  `foreign_tap_class` (the sites overlap the implant class the extraction
  deck says is foreign inside a well of this kind; `intended_tap_class` and
  `foreign_tap_class` name both, `null` where the deck declares no such
  implant), `distinct_tap_classes` (the sites overlap
  two or more known classes; `tap_classes` lists them) or `distinct_nets`
  (the sites reach labels for two or more declared `nets[]` entries,
  excluding `extractor_global` declarations and counting each
  `same_net_as` group once; `nets`). A known class is `{"source": "deck",
  "marker": "tap_nplus" | "tap_pplus", "layers": [...]}` or `{"source":
  "spec", "marker": "tap_requires" | "tap_excludes", "tie": ...,
  "layers": [...]}`. Pure disclosure, exactly like
  `well_selection_coverage`: no threshold, no skip, no finding, no effect on
  `erc_status`/`status`. Nothing is inferred from a layer no deck or spec
  names, nor from a tie's name. Additive; absent from evidence produced
  before it existed. See "A dedicated tap layer shared by two tap classes"
  above.

`status` is derived by applying the [common rollup rule](../coverage-contract.md)
(#2109) to `coverage`, with any connectivity/antenna finding reported as
`failed` ahead of coverage, per that rule's precedence (#2115): any
finding/antenna violation yields `violations` and exit 3; otherwise known
zero graded antenna levels yields `not_checked` and exit 4; otherwise a
nonempty `coverage.skipped` (some requested antenna work — a level whose PDK
role has no antenna-ratio limit — was never graded) yields `clean_partial`
and exit 0; a fully-graded clean run yields `clean` and exit 0. `clean_partial`
is a real, successful result — it is simply not this command's unconditional
success token, and `klt signoff` grades it accordingly (see
[coverage-contract.md](../coverage-contract.md)'s "Signoff qualification").
Existing per-gate `pass_partial` (`gates[].antenna_verdict`, #1997) verdicts
are retained unchanged; this paragraph is about the top-level `status` only.

`erc_status` uses the same rule with `erc_coverage` and `erc_finding_count`
alone (#2179). For example, a floating gate puts `erc.floating_gate` in
`erc_findings`, so both statuses are `violations` (exit `3`), even if every
level graded against spec `antenna_limits` passed. An antenna violation
alone can give `status: "violations"` alongside `erc_status: "clean"`.
With no findings or violations, `status` is `not_checked` (exit `4`) if
zero levels were graded. If at least one passed, that run exits `0` with
`clean` or `clean_partial` according to antenna coverage, including when the
spec supplied the limits without `--pdk`.

Completed refusal/failure reports remain on stdout; actual invocation errors
retain exit 1 and the stderr error envelope.

## `--check` / `--rerun`

Same contract as [`klt drc --check`](drc.md) / [`klt lvs --check`](lvs.md)
(shared core: `klayout_tools/_report_verify.py`): verify that a committed
`klt erc --format json` report still corresponds to the committed inputs,
without hand-rolling a hash comparison.

```
klt erc --check erc-report.json
klt erc --check erc-report.json --layout ignored/basic.gds
klt erc --check erc-report.json --rerun
```

`--check` is mutually exclusive with the positional `<file>`/`<spec>` (exit 2).
`--layout` and `--rerun` each require `--check` and cannot be combined
(exit 1). A missing or invalid report also exits 1.

**Cheap mode (default)** compares the layout and spec hashes with
`provenance.input.content_hash` and `provenance.spec.content_hash`. When the
run used `--deck`, it also checks `provenance.deck.content_hash`. This runs
no ERC analysis and leaves the saved report untouched.

**Use `--layout PATH` for a Git-ignored or external layout** (issue #12520).
The saved report records `file` as `{"path": null, "scope": "external"}`.
Without an override its layout check has `actual: null` and reports
`drifted` (exit 3). With `--layout`, the check hashes the supplied bytes
even if the recorded path still resolves. A relative override resolves
from the current working directory. The result is `match` (exit 0) only if
all hashes agree. Different bytes produce `drifted` (exit 3) with their
digest in `actual`. An unavailable input or missing recorded hash also
produces `drifted`. If reading a file fails, its JSON check includes
`actual: null` and an `error` message. The other checks still run.

By default, a repo-scoped `file` resolves against the Git root of the
checkout containing the *report*. A relative `spec` always resolves from
the current working directory (issue #10218).

A missing file at a recorded or supplied path adds an `input_not_found`
block to its `checks[]` entry. As in `klt drc --check`, the block contains
`path`, `resolved`, `found_relative_to_report`, `resolved_against` and `hint`.
Only `klt lvs --check` adds `resolved_repo_root`. When the file exists beside
the report, the `hint` suggests running `--check` from that directory and
names both roots. For a layout it also suggests `--layout PATH`. The `hint`
is `null` for an absolute path that is missing from the report's directory
and for a repo-scoped `file` whose checkout exists
but does not hold the recorded file (`path` and `resolved` are then the
absolute path looked for under it). A repo-scoped `file` whose report sits
outside every checkout resolves to no path at all; that line is diagnosed
too (`resolved` is the recorded path, `resolved_against` is `null`) with a
hint to run `--check` on a report kept inside the checkout, rather than
left as a bare `actual: null` that reads as drift. The deck line
(`provenance.deck.content_hash`, `--deck` runs) carries no such block; it
resolves packaged decks by name. `--format text` prints each as `actual:
None (input not found: <path>)`, followed by a `note:` line saying where the
file is when it sits beside the report and otherwise giving the hint, if any.

```json
{
  "schema_version": 1,
  "mode": "check",
  "report": "erc-report.json",
  "status": "match",
  "checks": [
    {"field": "provenance.input.content_hash", "expected": "sha256:…", "actual": "sha256:…", "match": true},
    {"field": "provenance.spec.content_hash", "expected": "sha256:…", "actual": "sha256:…", "match": true}
  ],
  "advisories": []
}
```

`advisories` lists `provenance.klt_version` / `provenance.klayout_version`
differences between the report and the running build. It is informational: it
never affects `status` or the exit code.

**Full mode (`--rerun`)** re-runs ERC from the report's echoed
`file`/`spec`/`pdk`/`top`/`findings_only`/`antenna_only`/`antenna_tables_omitted` (and
`provenance.deck.name`, when there is one) and diffs the fresh report against the committed one, excluding
`provenance.klt_version`, `provenance.klt_git_commit`,
`provenance.klt_reinstall_spec`, `provenance.klayout_version` and
`provenance.pdk.version`. The payload is `{"mode": "rerun", "status", "drift":
[{"field", "committed", "fresh"}, …], "fresh": {…}}`; every drifted field is
named.

**Outside every checkout** (a source export, a tarball, a copied directory)
a `scope: "repo"` `file` has a path but no root to join it to. Cheap mode
reports it as the missing input described above and still exits `3`.
`--rerun` exits `1` with the usual error envelope (issue #12427), in the
words `klt drc --check --rerun` uses: `cannot resolve the input '<path>'
recorded by committed report <report>: the recorded path is repo-scoped
(scope: "repo")
and resolves against the checkout containing the report, but no git checkout
contains the report's directory (<dir>); run --rerun on a report kept inside
the checkout`. It never reports the entry as a missing `'file'` field; that
error is reserved for an entry that names no path (no field, `scope:
"external"`/`"absent"`, or a repo scope with no path). A report inside a
checkout whose layout is gone is not this case either: its path resolves, and
the error names the file that was looked for. `klt erc --check` takes no
positional input, so the remedy is the one the message names: keep the
report inside the checkout, where `--rerun` is unchanged.

`erc_coverage.inapplicable` is build-dependent by design and is deliberately
**not** excluded from the rerun diff: it is verdict-adjacent coverage
disclosure (a newer build may disclose more, e.g. `erc.supply_short` with
`substrate_isolation_undecidable`), and excluding it would let a rerun hide a
coverage regression. Grade a report with the same-or-newer build that produced
it, or pin the producing version (`uvx --from "klayout-tools==X" klt erc
--check … --rerun`). A cross-build exit `3` limited to
`provenance.klt_git_commit`/`klt_reinstall_spec` (an older grader that predates
their exclusion) or to a new `erc_coverage.inapplicable` entry is a tool-version
signal, not layout drift.

When rerunning an earlier ERC report with a build that emits counted antenna
records, the coverage lists may differ in representation. The rerun diff
reports that change even when the antenna verdicts agree.

Earlier reports without `top` replay using automatic cell selection.
A single-top stream can still match. Replaying an older report against a
multi-top stream requires a new report that records the selected cell.

A report written before `gate_population` existed (issue #10423) replays as
before: the field is left out of its diff, so the fresh report carrying it
is not drift. A report that does carry it is diffed on it. The reverse
direction is the cross-build case above: a build that predates the field
replaying a report that has it reads `gate_population` as drifted.
`same_net_groups` (issue #11204) is left out of a predating report's diff
the same way.

**Exit codes:** `0` — `status: "match"`; `3` — `status: "drifted"`; `1` —
failed to verify (missing/invalid report, or the rerun itself errored); `2` —
usage error. These are the `--check` meanings only; a normal run keeps the
table in "Exit codes" below.

## `--validate-spec` (issue #4034)

Check a spec file on its own, before any layout exists:

```
klt erc --validate-spec spec.json
```

It runs exactly the schema and cross-reference checks a normal run performs
before it opens a layout (the same code path: unknown keys, `stackup`/`vias`/
`nets`/`ties`/`ties_disclosure`/`devices`/`rail_bindings` shape, and role
references such as `vias[].between`, `ties[].connect_to`, `nets[].same_net_as`
and `devices[].on`). It reads no layout, produces no `status`/`erc_status`
verdict, and emits no label-layer warning. A defect is the same exit-1
field-path error a normal run gives.

`--validate-spec` is mutually exclusive with the positional `<file>` and with
`--check` (argparse usage error, exit 2). The layout-only flags `--output`,
`--top`, `--pdk`, `--deck`, `--findings-only`, `--antenna-only`,
`--omit-antenna-tables`,
`--compact`, `--rerun` and `--progress` are rejected with a clean exit-1
error rather than ignored.

```json
{
  "schema_version": 1,
  "mode": "validate_spec",
  "status": "valid",
  "spec": "spec.json",
  "counts": {"stackup": 4, "vias": 3, "nets": 0, "ties": 0, "devices": 0}
}
```

`status` is always `"valid"` on success (a spec that fails to validate exits
`1` with the error envelope instead). **Exit codes:** `0` valid; `1` invalid
or unreadable spec, or a conflicting flag; `2` usage error.

## Progress output (`--progress`, issue #10717)

A dense routed layout can keep `klt erc` busy for many minutes with nothing
on stderr, which a caller cannot tell from a hang. Under `--progress` each
phase is announced on entry and on exit, all on stderr:

```
klt erc: run started (0s total)
klt erc: connectivity_extraction started (0s total)
klt erc: l2n_extract_netlist started (2s total) -- no further output until it returns
klt erc: l2n_extract_netlist finished in 5.1s (7s total)
klt erc: connectivity_extraction finished in 9.6s (10s total)
klt erc: gate_loop started (10s total)
klt erc: gate_loop still running (30s in stage, 40s total) -- 12034/20053 nets
klt erc: gate_loop finished in 45.3s (55s total) -- 20053/20053 nets
klt erc: net_findings started (55s total)
klt erc: net_findings finished in 0.6s (56s total)
klt erc: tie_extraction started (56s total)
klt erc: l2n_extract_netlist started (58s total) -- no further output until it returns
klt erc: l2n_extract_netlist finished in 4.9s (63s total)
klt erc: tie_extraction finished in 7.2s (63s total)
klt erc: substrate_pass started (64s total)
klt erc: substrate_pass finished in 0.4s (64s total)
klt erc: run finished in 64.9s (65s total)
```

- `run` encloses the whole run, so the heartbeat also covers the work no
  other stage names: reading the layout and assembling the report.
- `connectivity_extraction` builds the net graph. `l2n_extract_netlist`
  inside it is KLayout's own `LayoutToNetlist.extract_netlist()` call, which
  holds the interpreter lock for most or all of its run, so the heartbeat
  may print nothing meanwhile. Its `started` line says so: no output is
  expected until the matching `finished` line, and that silence is not a
  hang signal — a `finished` line that never arrives is (as for `klt
  extract`, issue #8469).
- `gate_loop` is the per-gate loop, and its count is of **extracted nets**,
  not gates: the total is every net the loop visits, including one it skips
  for having no gate-role area, so `finished` reads `total/total nets` even
  when `gate_count` is smaller. The count is printed on the heartbeat and on
  the `finished` line only, never once per net.
- `net_findings` is the `nets[]`-driven connectivity rules. An
  `--antenna-only` run opens none of `net_findings`, `tie_extraction` or
  `substrate_pass`.
- `tie_extraction` (the separate tie graph, with its own
  `l2n_extract_netlist` call) and `substrate_pass` appear only when the spec
  declares `ties`.

In the default heartbeat-only mode the `started`/`finished` lines are
omitted and only the heartbeat prints, naming whichever stage is open, count
included; a run that ends before the first 30 s heartbeat prints nothing.
`--no-progress` prints nothing. stdout is the pure report under every
setting, and the report itself, JSON schema included, does not change.

Progress never changes how a run ends. If whatever reads stderr has gone, or
has stopped reading and the pipe is full, the lines it cannot take are
dropped: the run neither fails nor waits, and stdout and the exit code are
those of a run whose stderr is read. Lines resume once there is room again.
`klt extract` and `klt lvs` stage lines share this behaviour (issue #10747).

## Exit codes

| Exit code | Meaning                                                                                              |
| --------- | ------------------------------------------------------------------------------------------------------ |
| `0` | At least one antenna level was graded against a PDK or spec limit, all graded levels passed, and there are no `erc_findings`. Full antenna coverage gives `status: "clean"`. A run that skipped some requested antenna work gives `status: "clean_partial"` (#2115). |
| `1`       | Failed to run: layout/spec file not found or unreadable, a malformed `stackup`/`vias`/`nets`/`ties` declaration, an unrecognised `--pdk` name, `--findings-only` together with `--pdk` or `--antenna-only`, an ambiguous top cell (pass `--top`), or no gate net (no gate-role geometry overlapping `active_layer`, after `--deck` carve-outs, or a wrong gate-poly layer number) **and** no `nets[]`/`ties[]` declared to check instead. A passive-only cell that does declare `nets[]`/`ties[]` is not an error (issue #2896). Also an imported `klayout` module below the supported floor, for any run that reads a layout, `--check <report> --rerun` included (issue #10842; see [Engine version compatibility](../design/klayout-engine-version-pin.md#engine-version-compatibility)); `--validate-spec`, `--pnr-response` and a cheap `--check` read no layout and are unaffected. |
| `2`       | Usage error (argparse) — missing/invalid arguments.                                                    |
| `3` | Antenna or connectivity violations. |
| `4` | `status: "not_checked"` means zero antenna levels were graded and there are no `erc_findings`. Examples include a layout with no applicable PDK or spec limits, a passive row with no gates, and a `--findings-only` run, each with no findings. |

**Gate on `status`, not the exit code.** These codes are additive — a
future release may add a new one above `4` — and the exit code is only a
shortcut derived from the payload's own `status` field, which is
authoritative. See [`docs/json-contract.md`](../json-contract.md#exit-codes)'s
"Exit codes" section.

A spec can supply `antenna_limits` without `--pdk` (see "Caller-supplied
antenna limits" above). Any antenna violation or connectivity finding
takes precedence and gives exit `3`, including a connectivity finding
under `--findings-only`. With no findings or violations, the run exits
`4` if no level was graded or `0` if at least one level passed.

For a connectivity-only check, gate on `erc_status` in the payload (see
"Two verdicts" above). At exit `4`, this field still reports connectivity
coverage and results. Treating exit `4` as success would also accept a run
with zero connectivity coverage.

## Cross-checked against klayout's own built-in antenna engine

`klayout.db.LayoutToNetlist.antenna_check` is klayout's own, independently
implemented (C++ core) per-net antenna check — a genuinely separate
engine from this module's own manual `polygons_of_net`/area-accumulation
arithmetic. `tests/test_erc.py`'s
`test_antenna_verdict_agrees_with_klayout_builtin_antenna_check` runs it
directly against every golden violate/pass fixture (li1/met1/met2, both
outcomes) alongside `klt erc`'s own verdict and asserts agreement.

The epic's named corpus for this cross-check, the Tiny Tapeout corpus
([#520](https://github.com/2AMLogic/klayout-tools/issues/520)), is **not
usable yet**: #520 is itself an unimplemented, `loom:operator-only` epic —
no ingestion harness exists, and no Tiny Tapeout GDS is cached anywhere in
this repo (verified 2026-08-12). This is a documented discrepancy, not a
silently-skipped acceptance criterion: the golden-fixture cross-check
above against klayout's own antenna engine is what this repo can do
headlessly today; re-running it against the real #520 corpus once its
ingestion harness exists is a natural follow-on.

## See also

- [#713](https://github.com/2AMLogic/klayout-tools/issues/713) — the parent
  antenna + ERC signoff epic.
- [#859](https://github.com/2AMLogic/klayout-tools/issues/859) — Phase 1a,
  the `klt erc` interface and layer-by-layer connectivity model this
  document's "Connectivity model" section describes.
- [#860](https://github.com/2AMLogic/klayout-tools/issues/860) — Phase 1b,
  the per-gate antenna-ratio check ("Antenna-ratio verdict" above) this
  module's connectivity model feeds.
- [#861](https://github.com/2AMLogic/klayout-tools/issues/861) — Phase 1c,
  the core ERC finding list ("ERC finding checks" above).
- [#908](https://github.com/2AMLogic/klayout-tools/issues/908) — Phase 3,
  antenna-violation fix guidance ("Antenna-violation fix guidance" above).
- [#1968](https://github.com/2AMLogic/klayout-tools/issues/1968) — the
  top-level `status` and shared `provenance` block ("JSON schema" above).
- [#1979](https://github.com/2AMLogic/klayout-tools/issues/1979) — the
  optional `stackup[0].active_layer` `poly ∩ diff` gate-area fix ("Gate
  area: `poly ∩ diff` vs. raw poly area" above).
- [#2179](https://github.com/2AMLogic/klayout-tools/issues/2179) — the
  connectivity roll-up `erc_status` and its `erc_coverage` scope ("Two
  verdicts: `status` (antenna) vs. `erc_status` (connectivity)" above),
  shipped in this document's current form.
- [#2180](https://github.com/2AMLogic/klayout-tools/issues/2180) — the
  documented diffusion/well-continuity false-positive risk for
  `erc.unconnected_net` ("Known false-positive: diffusion/well continuity
  is not modeled" above).
- [#2192](https://github.com/2AMLogic/klayout-tools/issues/2192) — the
  well/substrate-tap continuity design spike,
  [`docs/design/erc-well-tap-connectivity-spike.md`](../design/erc-well-tap-connectivity-spike.md):
  why no net-merging well conductor is added, and the reporting-only
  follow-up it recommends.
- [#520](https://github.com/2AMLogic/klayout-tools/issues/520) — the Tiny
  Tapeout corpus epic named as this feature's cross-check corpus; not yet
  implemented (see "Cross-checked against klayout's own built-in antenna
  engine" above).
- [`docs/cli/power.md`](power.md) — `klt power`, the sibling Phase 1a
  connectivity-only verb this command's spec-file/phase-scope conventions
  deliberately mirror.
- [`docs/cli/drc.md`](drc.md)'s `"antenna"` check kind — a purely
  geometric, whole-cell (not net-aware) approximation of an antenna check
  that predates this connectivity model; `klt erc` is the net-aware
  successor this document's "Coverage" section anticipates.

See also [`klt tap-distance`](tap-distance.md) for a Euclidean distance bound from subject geometry to qualifying taps (latch-up / tie spacing), which `ties[]` does not express.

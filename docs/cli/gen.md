# `klt gen`

Run a named layout generator against a JSON `params` object and a PDK
reference, producing a GDS/OASIS stream plus a structured report. Phase 1 of
Epic #152 landed the request/response contract and a thin
[KLayout PCell](https://www.klayout.de/doc/programming/pcell.html) harness,
proven end-to-end with one reference generator (`resistor_strip`). Phase 2
adds the four analog primitive generators the accepted spike scopes:
`mos_array`, `res_array`, `guard_ring`, and `diff_pair`. Phase 4 (Epic #152)
adds `bjt_array`, a matched vertical-bipolar (PNP/BJT) array. Issue #568
adds `bond_pad`, the first generator covering the chip *boundary* rather
than a core analog device. Issue #1421 (this document's current state) adds
`well_island`, a family-3 sibling of `guard_ring` that binds its tie to a
caller-named net and isolates its well from a caller-named set of other
wells. See
[`docs/design/layout-generator-spike.md`](../design/layout-generator-spike.md)
section 2 for the contract this command implements, and section 4 for the
four phase-2 families' scope; see
[`docs/design/gen-bjt-array-spike.md`](../design/gen-bjt-array-spike.md) for
the phase-4 mechanism-choice decision behind `bjt_array`.

```
klt gen --list [--format text|json]
klt gen --list-pdk-pcells [--pdk <variant>] [--pdk-root <dir>]
                     [--format text|json]
klt gen <generator> [--params <path-or-inline>] [--pdk <variant>]
                     [--pdk-root <dir>] [--cell-name <name>] [-o/--output <path>]
                     [--format text|json]
klt gen --pdk-pcell <library>/<cell> [--params <path-or-inline>] [--pdk <variant>]
                     [--pdk-root <dir>] [--cell-name <name>] [-o/--output <path>]
                     [--format text|json]
```

- `--list` — enumerate available generators and their `params` schema, then exit.
- `--list-pdk-pcells` — enumerate the PCell libraries the **resolved PDK
  itself** ships (issue #1535), then exit. See
  [PDK-shipped PCells](#pdk-shipped-pcells---list-pdk-pcells----pdk-pcell).
- `--pdk-pcell <library>/<cell>` — instantiate a PCell from the resolved PDK's
  own library instead of a klt built-in generator. Mutually exclusive with
  `--list`, `--list-pdk-pcells`, and a positional `<generator>`.
- `<generator>` — which generator to run (e.g. `resistor_strip`).
- `--params` — either a path to a JSON file, or an inline JSON object (e.g.
  `--params '{"num": 8}'`). Omit to use every parameter's default. A value
  that resolves to an existing file path is read as a file; otherwise it is
  parsed as inline JSON.
- `--pdk`/`--pdk-root` — the **same** flags `klt pdk find` accepts
  ([`docs/cli/pdk.md`](pdk.md)); `klt gen` resolves its PDK reference through
  that one resolver, never a private lookup. Omitting both falls back to
  `$PDK`/`$PDK_ROOT`, same as `klt pdk find` with no flags.
- `--cell-name` — name for the generated top cell (default: `<generator>_0`).
  For generators that emit a PCell child — every generator except
  `asap7_finfet` and `asap7_tap` (which flatten their output into the top
  cell and carry no child) and `bjt_array` on sg13g2 (which instantiates the
  PDK's own HBT cell under its PDK name, independent of `--cell-name`) —
  that child is named `<cell-name>__core` (since v0.9.0, issue #4251;
  earlier releases left it as the library cell name, e.g. `mos_array`). The
  suffix keeps the children of streams generated under different
  `--cell-name`s from merging when they are read into one `Layout`. This
  naming is part of `klt gen`'s documented output: a change to it is a
  CHANGELOG-recorded event, since structure names are written into the
  stream.
  Under `--pdk-pcell` the child is **not** renamed: it keeps the vendor
  PCell's own name (e.g. `cap_mim`), independent of `--cell-name`, so streams
  generated under different `--cell-name`s share that child name (issue
  #5933; pinned by `tests/test_gen_pdk_pcell_vendor_name.py`).
  A `--cell-name` equal to the vendor PCell's own name is refused before
  writing the stream because the top and child would share a name (#6128).
- `-o`/`--output` — output GDS/OASIS path (default: `<cell_name>.gds`, written
  to the current directory). Format (`.gds`/`.oas`) is inferred from the
  extension, matching `klt render`'s auto-detection posture. The containing
  directory must already exist.
- `--format` — `text` (default, a human-readable summary) or `json`.

The command runs fully headless via KLayout's native
`pya.PCellDeclarationHelper` — a PCell parameter-declaration + `produce_impl()`
class, the same substrate KLayout's own GUI PCell panel uses, invoked here
through `Layout.add_pcell_variant()` with no GUI, no Qt, and no PCell library
GUI panel involved — safe to run in CI.

## Generators

`klt gen --list` reports every generator's `params` schema as structured
data (see below) — the tables in this section are never hand-maintained
separately from the PCell declarations that back them
(`src/klayout_tools/gen.py`).

`cmos_row` is the exception to the rest of this page. It takes a SPICE subcircuit rather
than PCell params, needs no PDK install and prints a
`klt.cmos_row.report/1` document instead of the response below. See
[`klt gen cmos_row`](gen-cmos-row.md).

### `resistor_strip` (phase 1 reference generator)

A row of parametrized rectangles standing in for a unit-resistor string
([spike section 4.2](../design/layout-generator-spike.md#4-scope-proposal-first-generators)'s
family). It exists to prove the request → PCell → response loop end to end —
it has **no** well/tap/contact logic and is **not** claimed to be DRC-clean on
any PDK; it is also the only generator that is PDK-agnostic (its drawing
layer is a fixed placeholder, not resolved against a PDK family — see the
PDK-family note below). `res_array` (below) is its phase-2, DRC-clean
successor.

| `params` field | Type   | Default | Description                          |
| --------------- | ------ | ------- | ------------------------------------- |
| `length_um`      | double | `2.0`   | Unit resistor length (µm). Must be `> 0`. |
| `width_um`       | double | `0.42`  | Unit resistor width (µm). Must be `> 0`.  |
| `spacing_um`     | double | `0.42`  | Spacing between unit resistors (µm). Must be `>= 0`. |
| `num`            | int    | `4`     | Number of unit resistors. Must be `>= 1`. |

### PDK-family support (phase 2 generators)

`mos_array`, `res_array`, `cap_array`, `guard_ring`, `well_island`,
`diff_pair`, `esd_device`, `bond_pad`, and `bjt_array` (every generator except
`resistor_strip`, the deliberately PDK-agnostic phase-1 reference generator)
draw on their resolved PDK's own curated-DRC-deck layers (the same
layer/datatype pairs `klt drc --deck sky130`/`--deck gf180mcu`/`--deck
sg13g2` check — see [`klt drc`](drc.md)), so each one only supports the PDK
families whose curated deck it has been verified against — see the
per-generator table below. Any other resolved PDK family (or a family a
given generator has not been wired up for) is an application error (exit
code `1`) — including a family `klt pdk find`/`list`/`env` themselves
resolve successfully, since PDK *resolution* and generator layer-role
*support* are independent: the resolver is generic across families, but each
generator's layer lookup is a hardcoded per-family table (see "Adding a
third PDK family" below). Every generator's **documented default `params`**
are chosen to pass `klt drc --deck <family>` clean on every family listed for
it below; a non-default `params` set is not guaranteed to (see each
generator's "advisory, not authoritative" `drc_hints.notes` behaviour below).

**"yes" means `klt drc --deck <family>` clean, not necessarily signoff-clean
(issue #1575).** `klt drc --deck <family>` runs *this repo's own* curated
deck for that family — a deliberately partial starter subset of the PDK's
real design rule manual, not a drop-in replacement for the PDK's own
foundry-authored signoff deck (e.g. open_pdks' `run_drc.py`); see
[`klt drc`](drc.md)'s "Coverage" section for exactly which rule ids each
curated deck does and does not transcribe. A "yes" cell below is therefore a
narrower claim than "verified against the target PDK's own signoff tooling"
— no generator/family pair in this table has been checked against a PDK's
own official deck end to end, and the gap is not always benign: see the
`gf180mcu`/`mos_array` note immediately after the table for a documented,
concrete instance where curated-deck-clean output has real, reproducible
violations under gf180mcu's own signoff deck, and the
`sg13g2`/`cap_array` note after it (issue #2576) for a second instance of
the same shape — a drawn dimension 0.1µm short of a foundry rule the
curated `sg13g2` deck transcribed no counterpart of, so `klt drc --deck
sg13g2` reported `clean` throughout. (That second one has since been closed
from the deck side too: issue #2581 transcribed `MIM.c`/`MIM.d`, so the
dimension is now independently checkable — see the note itself.)

| Generator | `sky130` | `gf180mcu` | `sg13g2` | `sg13cmos5l` |
| --------- | :------: | :--------: | :------: | :----------: |
| `mos_array` | yes | yes | yes | yes |
| `res_array` | yes | yes | yes | yes |
| `cap_array` | yes | yes | yes | no |
| `guard_ring` | yes | yes | yes | no |
| `well_island` | yes | yes | no | no |
| `diff_pair` | yes | yes | yes | no |
| `esd_device` | yes | yes | no | no |
| `bond_pad` | yes | yes | no | no |
| `bjt_array` | yes | yes | yes (HBT, PDK cell) | no |
| `diode` | yes | yes | no | no |
| `spiral_inductor` | yes | yes | yes | yes |
| `pdk_cell` | yes | yes | yes | yes (family-agnostic, reads `libs.ref`) |

**Vendor PCell library (`--pdk-pcell`) availability, per family (issue
#8620).** The table covers klt's built-in generators.
[`pdk_cell`](#pdk_cell-any-pdk-fixed-gds-cell-issue-5290) places fixed vendor
GDS, and on `sg13g2`, `bjt_array` instantiates a PDK HBT. Both work
independently of the vendor Python PCell library. For `klt gen --pdk-pcell`,
use [`klt pdk pcell-check`](pdk.md#klt-pdk-pcell-check) to check library
availability on your install and `--list-pdk-pcells` to list the cells.

- **`sky130` (sky130A): not reachable in a stock klt environment.** The
  vendor `cells` package imports `gdsfactory` (and `kfactory`), which klt does
  not depend on. `--list-pdk-pcells` then reports no loaded libraries (still
  exit `0`), `klt pdk pcell-check` exits `5`, and `--pdk-pcell` fails with an
  application error (exit `1`) naming the missing module. The Phase-1 table
  below records this for the volare install; it was also reported on open_pdks
  `f6eeac7dad08`. The built-in fallbacks `mos_array` and `res_array` draw
  klt's own device geometry. Installing the named modules into the environment is
  the documented route to the vendor library; it has not been verified end to
  end here.
- **`gf180mcu`: depends on the install and on the package.** open_pdks builds
  ship PCell packages (`gf180mcuC`: under `libs.tech/klayout/tech/pymacros/`),
  each imported separately — a package that fails to import lands in
  `unavailable` while the rest still load. In a reported probe of open_pdks
  `gf180mcuD` (`f6eeac7dad08`), one package was `unavailable`, yet
  `gf180mcu_klayoutapi` (31 cells) and `gf180mcu_sealring` (1 cell) loaded and
  the vendor seal ring generated and read back. The volare `gf180mcuD` build
  ships no PCell directory at all (`--list-pdk-pcells` enumerates empty, exit
  `0`). `klayout_api_cells` reads the `USER` environment variable when it is
  imported; a service or CI environment that sets none still loads it,
  because klt supplies the account name for the load (issue #10500, see
  [`unavailable[].reason`](#--list-pdk-pcells-json)).
- **`sg13g2` (`ihp-sg13g2`): reachable on a fully provisioned install only.**
  The PDK's own `pycell4klayout-api` submodule must be populated; on a release
  tarball or an uninitialized submodule the packages that need that shim are
  reported `unavailable` (missing `cni`), so do not assume `--pdk-pcell` works
  on an unprovisioned install.
- **`sg13cmos5l`:** the Phase-1 table has no row for it, so nothing is claimed
  here — run `klt pdk pcell-check --pdk ihp-sg13cmos5l` on the install in
  hand.

**Reading `pcell-check` exit `5`.** The probe reported at least one
unavailable PCell package or library. In the JSON output, check
`unavailable[].reason` for the cause and `libraries[]` for the libraries you
can use. Both lists can contain entries, as in the open_pdks `gf180mcuD`
example above. See the [JSON fields](#--list-pdk-pcells-json) and
[Phase 1 scope](#phase-1-scope-packages-that-import-with-no-extra-compat-layer)
for details on probe results and vendor dependencies.

**gf180mcu — `mos_array`'s unit-device geometry was margined against the
six-rule signoff gap (issue #1577), but this remains an *unverified*
best-effort fix (issue #1575's gap is not confirmed closed).** #1575
originally found that `mos_array`'s documented default `params` pass `klt
drc --deck gf180mcu` clean, but running gf180mcu's own official signoff DRC
deck (open_pdks `gf180mcuD`, `libs.tech/klayout/drc/run_drc.py`, table
`main`, via the standalone KLayout application binary) against that same
default output found real violations of six rule ids: `DF.6_LV` ("COMP
extend beyond gate" / source-drain overhang, 0.24 µm minimum), `PL.4_LV`
(Poly2 extension beyond COMP / gate endcap, 0.22 µm minimum), `PL.5a_LV`/
`PL.5b_LV` (field Poly2 to unrelated/related COMP spacing, 0.10 µm minimum
each), `CO.7` (COMP contact to Poly2-on-COMP spacing, 0.15 µm minimum), and
`DF.12` (COMP not covered by Nplus/Pplus is forbidden — a coverage rule, not
a distance). All six rule ids were, at the time, DRM rules this repo's
curated `gf180mcu` deck (`klayout_tools/decks/gf180mcu.py`) did not
transcribe — see [`klt drc`](drc.md)'s "Coverage" section, which lists
exactly which `PL.*`/`DF.*`/`CO.*` rule ids from the DRM's "7.5 Comp", "7.7
Poly2", and "7.12 Contact" chapters *are* modeled (`PL.1`, `PL.3a`; `DF.1a`,
`DF.3a`, `DF.4d`; `CO.1`-`CO.4`, `CO.6`, `CO.7`) — so `klt drc --deck
gf180mcu` reporting `status: "clean"` never exercised any of the six, and
`mos_array`'s gf180mcu geometry was never actually margined against them.
`DF.12` (`comp.coverage.1`, #3587), `CO.7` (`contact.separation.poly2.1`,
#11308) and `DF.6`/`PL.4`/`PL.5a`/`PL.5b` (the gate Poly2/COMP rules, #12046;
see [`klt drc`](drc.md)) are checked by the curated deck now.

**What #1577 changed.** `mos_array`'s (and, since they compose the same
unit-device drawing, `diff_pair`'s/`esd_device`'s) gf180mcu geometry now
draws: a gate-pad clearance off the diffusion edge sized past
`PL.5a_LV`/`PL.5b_LV` (mirroring `sg13g2`'s own #1450 fix); a symmetric
bottom-edge gate endcap sized past `PL.4_LV`/`DF.6_LV` (the top edge already
cleared both via the #461 landing pad — only the bottom edge sat flush);
an extra S/D-contact-to-gate clearance floor sized past `CO.7` (now itself
checked by the curated deck's `contact.separation.poly2.1`, #11308); a
source/drain implant (`Nplus`/`Pplus`, selected by `flavor`) fully covering
every drawn unit device's `Comp` body, closing `DF.12`'s unconditional
coverage requirement; and (for `voltage_flavor: "medium_voltage"`) a wider
`Dualgate` marker box sized past `DV.6`/`DV.8`. Each margin was sized from
the DRM's own published rule values (the same values #1575's own
reproduction cited above), not re-derived from a live signoff-deck run —
**this sandbox has no real gf180mcu `run_drc.py` to verify the fix against**
(the same limitation that made #1575 a documentation-only fix in the first
place). `klt drc --deck gf180mcu` — this repo's own curated, partial-subset
deck — stays clean, which was already true before this fix; that check
alone cannot confirm or deny signoff-deck cleanliness either way, since it
transcribed none of the six rules at the time (it checks all six now, and the
generated devices clear them).

**What #1580 changed (guard/tap/collector-ring `Comp` coverage).** #1577's
source/drain implant only covers each unit device's own drawn `active` body
— it does not reach `guard_ring`'s (and, since they compose the same
ring-drawing code, `mos_array`'s/`diff_pair`'s/`bjt_array`'s/`esd_device`'s)
own guard/tap/collector ring, which on gf180mcu shares the identical `Comp`
mask (no distinct tap layer in this curated deck) and so needs the same
`DF.12` coverage. Issue #1580 closes that gap: every one of those
generators now draws a second implant ring exactly coincident with the
tap/collector ring itself (never a blanket over the enclosed array/pair/
well, which would re-dope whatever a caller places inside it), gated on a
`ring_implant_present`-style flag that resolves `None` — byte-for-byte
unchanged geometry — on every other family. The doping selected depends on
whether the ring encloses a well: a ring drawn inside an enclosing Nwell
(`guard_ring`'s own `add_well` default, or a `flavor="pfet"` well on
`mos_array`/`diff_pair`) reuses the same `"well_tap_implant"` role (Nplus)
`well_island` already reuses for its own ring (issue #1421's precedent); a
ring with no enclosing well (a bare substrate tie, or `bjt_array`'s
collector ring, which is always composed outside the shared base well's own
footprint) instead gets the opposite doping, a `"pplus"` role (the same p+
implant #1577 added for a `flavor="pfet"` unit device's own source/drain) —
reusing the well-tie implant there would misrepresent a bare substrate
contact as a well tie. Like #1577, this margin was sized from the DRM's own
published `DF.12` rule text, not re-derived from a live signoff-deck run —
**this sandbox has no real gf180mcu `run_drc.py` to verify the fix
against**, the same limitation #1575/#1577 both carry. `klt drc --deck
gf180mcu` stays clean, which cannot itself confirm or deny signoff-deck
cleanliness either way.

**What #2369 changed (ring implant *extension*, not just coverage).** #1580's
"exactly coincident" implant ring above is exactly the shape the same issue's
new `NP.5b`/`PP.5b` deck rules ("Extension beyond COMP", 0.16µm) forbid:
coincident means the implant extends *zero* past the diffusion it dopes, on
every edge of the band. `DF.12` — the only implant rule either #1421 or #1580
had to satisfy — is a coverage rule with no distance in it, so nothing caught
this until the implant layers got width/space/extension rules of their own.
Unlike #1575/#1577/#1580, this one was **not** sized from the DRM text alone:
`klt drc --deck gf180mcu` now transcribes the rule, reproduces the violation
on every ring-drawing generator's own documented defaults, and confirms it
gone afterwards (37 `tests/test_gen.py` cases). The implant ring now tracks
the tap/collector ring with `ring_implant_margin_um` (0.16µm on gf180mcu; the
value is per-family and resolves to `0.0`, i.e. byte-for-byte unchanged
geometry, on every family that draws no ring implant at all) of extension
beyond every edge of the band — outward past the outer edge and inward past
the inner edge by the same amount. #1580's invariant is preserved: it is
still a *ring*, never a blanket over the enclosed array/pair/well. A ring cut
by `ring_gap_side` keeps its opening in the implant too, inset by the same
margin at each end so the ring's two cut faces — ordinary `Comp` edges — get
their extension as well; an opening of `2 × margin` or less simply closes
over, which dopes only field oxide (there is no `Comp` under the opening) and
is the only shape that can satisfy the rule on both cut faces at once. No
extra headroom is added above the 0.16µm threshold on purpose: the inner
edge grows *toward* whatever the ring encloses, so every extra nanometre is
spent out of the clearance that enclosed device needs for `NP.3a`/`PP.3a`
(implant to opposite-type COMP, also 0.16µm). Because there is no headroom,
the extension is applied as a **dbu-quantized** growth rather than as float-µm
padding: the ring's own box is snapped to the grid first and then grown by
exactly `round(margin_um / dbu)` database units, so every edge of the drawn
implant sits exactly that many dbu from the drawn `Comp` edge it extends past,
at *any* `ring_padding_um`. Growing in µm and rounding each grown coordinate
independently is not equivalent — on a `ring_padding_um` that puts a ring edge
on a half-dbu coordinate (`0.5015`, `0.5045`, `0.5085`, …) the un-grown and
grown coordinates round the same direction and the extension comes out 159 dbu,
one short, which the zero-headroom margin turns straight into an
`NP.5b`/`PP.5b` violation. This is the same independent-rounding mechanism
issues #685/#1551 fixed for contact squares, applied to a box's growth rather
than its width; `ring_padding_um` is documented only as `>= 0` and is not
required to land on the grid, so off-grid values are a supported input, not an
edge case.

**sg13g2 — `cap_array`'s MiM bottom-plate enclosure was 0.1µm short of the
PDK's own `MIM.c` (issue #2576).** Every pre-#2576 `sg13g2` `cap_array`
stream drew its `Metal5` bottom plate exactly `0.5µm` past the `MIM` top
plate on all four sides — the generic `CAP_BOTTOM_PLATE_MARGIN_UM` default —
while IHP-Open-PDK's own signoff deck
(`libs.tech/klayout/tech/drc/rule_decks/beol/6_11_mim.drc`, rule `MIM.c`
"Min. Metal5 enclosure of MIM is 0.60 um", value `drc_rules['Mim_c']` = 0.6)
requires `0.6µm`. Because this repo's curated `sg13g2` deck transcribes **no
`MIM` rule group at all** — no plate-enclosure rule, no plate width/space
rule — `klt drc --deck sg13g2` reported `status: "clean"` on that
rule-violating output at every `plate_w_um`/`plate_h_um`; the only signal
anything was unchecked was the bare `MIM` layer pair appearing under
`coverage.layers_in_stream_without_rules`. #2576 fixes the *geometry*: the
family now carries its own `cap_bottom_plate_margin_min_um` floor of `0.6µm`
(`gen_layer_tables.py`'s `_PDK_CAP_GEOMETRY_MIN_UM`, the same per-family
mechanism `gf180mcu`'s own `1.06µm` MiM floor uses), applied as
`max(generic, floor)` so `sky130`/`gf180mcu`/`sg13cmos5l` geometry is
byte-for-byte unchanged. A
default-sized unit cell's bottom plate is therefore `5.0 + 2 × 0.6 = 6.2µm`
on a side, not the pre-fix `6.0µm`. Unlike #1575/#1577/#1580 — whose
gf180mcu margins had no reachable signoff deck to check them against — this
one **was** verified end to end against the PDK's own runset (IHP-Open-PDK
`libs.tech/klayout/tech/drc/ihp-sg13g2.drc`, `tables=main`, run under a
local KLayout batch binary against the `ihp-open-pdk` tree
`scripts/fetch-ihp-sg13g2.sh` fetches): the pre-fix stream reports **4
`MIM.c` violations** (one per plate edge) and the post-fix stream reports
**0 violations of any rule**, as does `cap_array`'s own documented default
output (`num: 3`). That run is not reproducible in CI — it needs both a
fetched multi-hundred-MB PDK tree and the KLayout *application* binary — so
#2576's own committed regression guard is therefore a direct bbox measurement
of the two drawn plates (`tests/test_gen.py`'s
`test_sg13g2_cap_array_bottom_plate_clears_mim_c_enclosure`), not a
clean-status assertion — at the time, `klt drc --deck sg13g2` could neither
confirm nor deny this dimension, since the curated deck carried no `MIM` rule
to check.

**The dimension is now independently checkable (issue #2581).** The curated
`sg13g2` deck transcribes `MIM.c` (`metal5.enclosing.mim.1`, 0.60 µm) and
`MIM.d` (`mim.enclosing.topvia1.1`, 0.36 µm) from that same
`6_11_mim.drc` group, so `klt drc --deck sg13g2` now answers this question
itself: a pre-#2576-shaped stream (0.50 µm margin) reports **4
`metal5.enclosing.mim.1` violations** — the same count, one per plate edge,
the PDK's own runset reported above — and `cap_array`'s current output
reports `clean`, asserted end to end by
`tests/test_gen.py`'s
`test_sg13g2_cap_array_output_is_clean_under_the_mim_rules` (the hand-built
violating reproducer lives in `tests/test_drc.py`). `MIM` (36/0) consequently
moved from `coverage.layers_in_stream_without_rules` to
`coverage.layers_checked`; `Vmim` (129/0) legitimately remains uncovered,
since neither rule reads that layer. The bbox guard is kept as the narrower,
deck-independent half. The rest of the `MIM` group — `MIM.a`/`MIM.b`/`MIM.e`/
`MIM.f`, which live only in IHP-Open-PDK's separate `sg13g2_maximal.drc`
runset, and the `RECOMMENDED`-gated whole-chip `MIM.gR` area budget — stays
untranscribed; see [`klt drc`](drc.md)'s "Coverage" section for the full
modeled/unmodeled split and the one documented residue in `MIM.c`'s
two-term construct.

**sg13g2 P-substrate tap (issue #5231).** `guard_ring` with `"add_well": false`
draws a P-substrate tap on `ihp-sg13g2`: the Activ ring plus a `pSD` (14/0)
implant extending 0.18 µm (`pSD.c`) beyond it, Cont and Metal1 as usual, no
NWell. Name the net with the ring's usual port naming. The default
(`add_well` true) stays an n-well tie. Use it to close `LU.b` (20 µm from
N+ Activ in PWell to a pSD-PWell tie); the caller sizes and places the ring.
Ring `Cont` is also snapped to the 5 nm grid (`cont.ongrid.1`, native
`cont_drw_Offgrid`).

**sg13g2 (IHP-Open-PDK, issues #1448/#1450/#1455).** `res_array`/`guard_ring`
(#1448), `mos_array`/`diff_pair` (#1450), and `cap_array` (#1455) are wired
up against this family's curated deck (`klayout_tools.decks.sg13g2`) today;
`esd_device`/`bond_pad`/`well_island` are not (`bjt_array` is, as a SiGe
HBT placed from the PDK's own cell — issue #4850, see its section below). For
the record, the old reason `bjt_array` was deferred: no recognised device class in this deck's
  `EXTRACTION_DECK` at all (it declares `nfet`/`pfet`/three drawn poly
  resistors/two junction diodes/two MiM capacitors only — see that module's
  own "Device-class coverage" note — no bipolars). `cap_array` was
  originally excluded here too (`EXTRACTION_DECK.capacitors` was empty), but
  issue #1454 populated it (`cap_cmim`/`rfcmim`, once #1243 extended this
  deck's own metals/vias stack up through `Metal5`/`TopMetal1`) and issue
  #1455 wired the generator's own `cap_top_plate`/`cap_bottom_plate`/
  `cap_top_via`/`cap_top_via_metal` layer roles up to match (`MIM`/`Metal5`/
  `Vmim`/`TopMetal1`) — the drawn output classifies as the base `cap_cmim`
  flavour (never `rfcmim`, this generator's own `flavor`-less first
  increment).
- `mos_array` (and, since it composes `mos_array`'s own unit-device drawing,
  `diff_pair`) initially failed a **real** DRC check on this family:
  `gatpoly.separation.activ.1` (`Gat.d`, "minimum GatPoly space to unrelated
  Activ", 0.07µm). The unit device's gate-poly landing pad (issue #461 — a
  `CONTACT_SIZE_UM + 2*ENCLOSURE_MARGIN_UM` square, wider than the gate
  stripe it sits on) overhangs the channel gate on both sides so a contact
  can land outside the channel; with the pad sitting flush on the diffusion,
  that overhang's own underside edge faced unrelated `Activ` at zero lateral
  distance. Neither `sky130` nor `gf180mcu` transcribes an equivalent
  poly-to-unrelated-active spacing rule in this repo's curated deck, so the
  overhang had never tripped a DRC check before. **Issue #1450 fixed the
  geometry**: on a family that declares a gate-pad clearance
  (`gen_layer_params.py`'s `_PDK_GATE_PAD_ACTIVE_CLEARANCE_UM` —
  `sg13g2`: 0.1µm, `gf180mcu`: 0.35µm, `sky130`: 0.15µm), the landing pad
  is lifted that far clear of the diffusion edge and the gap is bridged by
  a poly stem of exactly the gate length, so no poly edge faces `Activ` at
  zero distance.
  The reported `U<i>_G` port moves up by the family's clearance (its
  *width* is still the landing pad's, unchanged).

  > **sky130 note (issue #3115):** sky130 was `0` until this issue, so its
  > pad abutted the diffusion; for any gate length below the 0.42µm pad
  > width the PDK's own Magic `poly.4` (poly to unrelated diffusion,
  > 0.075µm — not in the curated deck, so `klt drc` never saw it) failed.
  > The landing pad, the `gate_contact` stack and the reported `U<i>_G`
  > ports now sit 0.15µm higher (which also satisfies `poly.8`'s 0.13µm
  > endcap on the top edge), and `core_h_um` grows by the same amount.
  > Likewise the nwell drawn around the n-tap guard ring of a
  > `flavor="pfet"` `mos_array`/`diff_pair`/`guard_ring` now extends 0.2µm
  > (was 0.15µm) past the ring on sky130, clearing `difftap.10` (0.18µm);
  > other families keep 0.15µm. `poly.4` remains unchecked by
  > `klt drc --deck sky130`; `difftap.10` is checked as
  > `tap.enclosed.nwell.1` since #9037.

**sky130 gate-poly endcap (issue #2936).** The sky130 unit device used to end
the gate poly flush with the diffusion: the bottom edge exactly at `y == 0`,
and the top edge only through the landing-pad neck (narrower than the gate
once `l_um` exceeds the 0.42µm pad). The PDK's `poly.8` ("min. poly extention
gate (endcap)", 0.13µm) rejects both, and the curated deck could not see it.
The deck now carries `poly.endcap.diff.1` ([`klt drc`](drc.md)), and
`mos_array`/`diff_pair`/`esd_device` draw a 0.15µm endcap on sky130 at both
ends along the full gate width: `gen_layer_params.py`'s
`_PDK_GATE_BOTTOM_ENDCAP_UM` gained a `sky130` entry, and the new
`_PDK_GATE_TOP_ENDCAP_UM` adds a stripe-width neck above the diffusion
before the landing pad widens (the
parallel-finger shape already runs its stripes up into the comb). The unit
device is therefore 0.15µm taller (`bbox` grows at the bottom; row pitch
follows), and the S/D ports are unchanged. Other families' geometry is
unchanged.

`esd_device`/`bond_pad`/`well_island` were simply not attempted for
`sg13g2` by issue #1448 (no citable curated passivation-opening layer for
`bond_pad`; no verification effort spent on the other two) — a documented
gap, not a discovered defect, and open to a future contribution the same way
the rest of this section describes. `esd_device` draws the same unit device
`mos_array` does and so would likely inherit #1450's fix for free, but it
also composes a ring/marker stack that was not verified on this family, so
it stays deferred rather than shipped untested. The resolved PDK-family *name* also
differs from every other family here: IHP-Open-PDK's own install-directory
name (the `pdk.variant` string `klt pdk find` reports for a real fetched
install) is `"ihp-sg13g2"`, not a `"sg13g2"`-prefixed string the way
`"sky130A"`/`"gf180mcuC"` are literal prefixes of their own family names —
see "Family key and resolution" below.

`res_array` exposes all three of this family's recognised poly-resistor
classes (issue #1451): `"generic"` (`rsil`, 7Ω/□), `"rppd"` (260Ω/□) and
`"rhigh"` (1360Ω/□) — see the `res_array` `flavor` description below for the
mask set each one draws. sky130's differently-named `"high"`/`"xhigh"` are
still rejected there, with an error naming this family's own flavours.
`guard_ring`'s tap ring is drawn on `sg13g2`'s `Activ` layer (it
declares no distinct tap mask, the same "shared with transistor active"
situation `gf180mcu`'s own `Comp` reuse documents) — DRC-clean, but not
itself recognised as a distinct tap/tie device by `klt extract --deck
sg13g2` (no currently-supported family's `guard_ring` output is). `cap_array`'s
default output round-trips through `klt extract --deck sg13g2` to the
`"cap_cmim"` device class (issue #1455); its top plate carries the PDK
`cmim` cut array under a `TopMetal1` cover (issue #11782), and `TopMetal1`'s
own coarse 1.64µm minimum-width DRC rule widens the escape pad past the
generic default for this family only (see the `cap_array` section above),
and `MIM.c`'s 0.60µm `Metal5`-enclosure-of-`MIM` minimum widens the drawn
bottom plate past the generic 0.5µm margin the same way (issue #2576 — see
the note above the start of this section for why `klt drc --deck sg13g2`
never caught the original shortfall, and for how issue #2581 made the same
dimension independently checkable afterwards).

**sg13cmos5l (IHP-Open-PDK's SG13G2_CMOS5L sibling, issue #1462).** Only
`mos_array`/`res_array` are wired up against this family's curated deck
(`klayout_tools.decks.sg13cmos5l`) — every other generator is deferred:

- `bjt_array`: this deck's `EXTRACTION_DECK` declares no bipolar device
  class at all (MOS and drawn poly resistors only), the identical gap
  `sg13g2`'s own entry documents.
- `guard_ring`/`diff_pair`/`well_island`/`esd_device`: this deck declares no
  distinct `tap` mask (like `sg13g2`), but unlike `sg13g2` — whose curated
  deck derives a well/substrate tie from plain `Activ ∩ nwell`, so an
  undoped tap ring is at least DRC-legal there — this deck's own tie
  derivation (`EXTRACTION_DECK.tap_nplus`/`.tap_pplus`) requires an
  `nSD`/`pSD` implant *on top of* the tap shape. Reusing `sg13g2`'s
  bare-`Activ` tap-ring pattern here unmodified would draw DRC-legal
  geometry that silently fails to extract as a recognised tie (an
  `unbiased_pmos_body_nets`/`device.body_unverified` surprise DRC would
  never catch). Issue #1462 does not attempt that geometry change — a
  follow-on issue that wires up any of these four generators for this
  family must add both a real `tap` role *and* the implant-covered tie
  geometry, then verify the result classifies as a tie under `klt extract
  --deck sg13cmos5l` rather than assuming parity with `sg13g2`'s simpler tap
  derivation. **`mos_array` itself was exactly this trap** (issue #1473):
  its own `flavor="pfet"` well shape drew a well with nothing tying it to a
  net, so `klt extract --deck sg13cmos5l` reported every generated PMOS
  body as unbiased. Fixed *without* adding a `tap` role — `mos_array` draws
  its own well-tie tap pad directly on the shared `active` role (see the
  `mos_array` section's own "Well-tie tap pad" note below) — so this list of
  four still-deferred generators, which *do* go through a `tap` role, is
  unaffected by that fix. `mos_array`'s own `add_guard_ring` (issue #1493)
  hits this identical `tap`-role gap, but — unlike the four generators
  above, which are unconditionally deferred for this family — only when a
  request actually sets `add_guard_ring: true`: every other `mos_array`
  request on this family (the overwhelming majority, since the param
  defaults `false`) never touches ring-layer resolution at all, so it is
  unaffected. A request that does set it gets this module's own clear
  `GenError` naming the family, not a crash.
- `cap_array`: this deck's module docstring states cmos5l has no MIM
  capacitor at all (a forbidden-layer requirement), so there is no
  `cap_top_plate`/`cap_bottom_plate` role for this generator to draw from.
- `bond_pad`: this deck cites no passivation-opening/pad-boundary layer, the
  identical `sg13g2` gap.

`mos_array`'s documented default `params` are DRC-clean against `klt drc
--deck sg13cmos5l` and re-extract to the `nfet`/`pfet` device class (this
deck also models an HV, `ThickGateOx`-gated MOS flavour, distinguished by
`sim.py`'s own MOS-model-binding table — `mos_array` does not draw that
marker itself, so its default output always extracts as the LV/default
pair). Unlike `sg13g2` (issue #1450), this deck transcribes no
`gatpoly.separation.activ.1`-shaped poly-to-unrelated-active spacing rule at
all, so `mos_array`'s unit device needs no per-family gate-pad clearance
here — verified against `klt drc --deck sg13cmos5l`, not assumed by analogy.
`res_array` exposes this family's three recognised poly-resistor classes —
`"generic"` (an alias of `"rsil"`, 7Ω/□, both spellings accepted and
resolving to the identical mask set), `"rppd"` (260Ω/□), and `"rhigh"`
(1360Ω/□) — transcribed byte-identically from `sg13g2`'s own table, since
cmos5l's resistor LVS rules are themselves symlinks into the pinned sibling
`ihp-sg13g2` checkout. The resolved PDK-family *name* also differs from
every other family here the same way `sg13g2`'s own does: the real
`ihp-sg13cmos5l` install's own directory name is `"ihp-sg13cmos5l"`, resolved
via a `PDK_VARIANT_FAMILY_ALIASES` entry rather than a literal-prefix match
— see "Family key and resolution" below.

#### Adding a third PDK family

There is no generator flag, config, or fallback to a PDK's own native PCell
library today — supporting a new family means contributing that family's
entry to `src/klayout_tools/gen.py`'s `PDK_ROLE_LAYERS` table (and, for
`res_array`'s poly-resistor flavours and `mos_array`'s/`diff_pair`'s
higher-voltage flavours, the companion `_PDK_RES_FLAVOR_LAYERS`/
`_PDK_VOLTAGE_FLAVOR_LAYERS` tables). Concretely:

- **Family key and resolution**: `pdk_family()` maps a resolved
  `pdk.variant` string to a family key in `PDK_ROLE_LAYERS` by delegating to
  `klayout_tools.pdk_families.pdk_variant_family()` (the package's single
  authoritative variant→family classifier — no module derives a family from
  a variant name itself) — a plain literal-prefix match against most variant
  strings (e.g. `"sky130A"` -> `"sky130"`, `"gf180mcuC"` -> `"gf180mcu"`),
  *or* an explicit `PDK_VARIANT_FAMILY_ALIASES` entry for a variant whose
  resolved name is not a prefix of its own family key at all
  (`"ihp-sg13g2"` -> `"sg13g2"`, the exact shape a standalone,
  non-open_pdks-style PDK clone like IHP-Open-PDK's SG13G2 or its sibling
  SG13CMOS5L produces — see `klt pdk find`'s own flat-layout resolution in
  [`klt pdk`](pdk.md)). A brand-new family needs a new
  `KNOWN_PDK_FAMILIES` entry in `pdk_families.py` (plus an alias there only
  if its resolved variant name isn't a literal prefix of the family key),
  not a change to `gen.py` itself.
- **Mandatory roles**: `active`, `poly`, `contact`, and `metal` are drawn by
  essentially every generator (the base MOS/resistor unit-device geometry)
  and must resolve to a real `(layer, datatype)` pair — a generator cannot
  produce a device at all without them.
- **Conditionally-required roles**: `well` (needed only when a generator
  draws a well-tap device, e.g. `guard_ring` or a `pfet`-flavoured
  `mos_array`/`diff_pair`), `tap` (substrate/well tap rings — always a real
  layer for every family a `guard_ring`-composing generator supports, even
  when it is the same physical layer as `active`, e.g. `gf180mcu`'s `Comp`
  or `sg13g2`'s `Activ`), `res_mark`/`bjt_mark` (device-class markers `klt
  extract`'s curated deck keys off of — omitting them means the drawn device
  extracts as a generic short/wire rather than its intended class),
  `metal_label` (the pin/label purpose of the `metal` role — `well_island`
  names its tie's net there) and `well_tap_implant` (only on a family whose
  well tie is drawn on the same layer as transistor active, so the implant
  is the only thing marking it as a tie — gf180mcu's `Nplus`; sky130 has a
  dedicated `tap` layer and needs none), and the routing-plane roles
  (`metal2`/`via1`, `metal3`/`via2`) `gen_compose`'s router resolves. Each
  role's purpose and the exact curated-deck citation it must match is
  documented inline as a comment on that role's entry in the existing
  `sky130`/`gf180mcu`/`sg13g2` blocks of `PDK_ROLE_LAYERS` — follow those
  comments' citation style (point at the specific `klayout_tools.decks.<family>`
  rule or `EXTRACTION_DECK` entry the number comes from, never an unverified
  guess).
- **Optional roles**: any role a family's curated deck has no equivalent
  layer for (e.g. sky130's `PDK_ROLE_LAYERS` entry has no `esd_mark`/
  `salicide_block`) may simply be omitted — `_role_layer_info()` already
  returns `None` for a missing key, and generators report the resulting
  "role not drawn on this family" state through `drc_hints.notes` rather
  than failing.
- **Family-specific *geometry*, not just layer numbers**: most generator
  geometry is deliberately family-agnostic (every shared margin constant in
  `gen.py` is sized to exceed *every* curated deck's equivalent rule), but a
  family whose deck checks a rule the others simply do not transcribe can
  need its own dimension. `_PDK_GATE_PAD_ACTIVE_CLEARANCE_UM` is the
  precedent (issue #1450): a small per-family table, defaulting to `0` — the
  pre-existing geometry byte-for-byte — for every family not listed, threaded
  to the PCell as a resolved hidden param exactly like
  `well_island`'s `well_margin_resolved_um`. Prefer that shape over changing
  a shared constant, which would move already-shipped families' drawn
  geometry and reported port coordinates for no DRC benefit on them.
- **A family entry does not have to support every generator on day one**:
  `_GENERATOR_FAMILY_DEFERRED` (plus a generator's own explicit missing-role
  check, e.g. `_cap_family_layers`'s/`_bond_pad_layer_params`'s) lets a
  specific generator reject a family that otherwise resolves fine —
  `sg13g2`'s own entry above is the precedent: a family can land with a
  strict subset of generators actually wired up, each one verified rather
  than assumed.
- **The bar for landing a generator against a family**: that generator's
  documented default `params` must pass `klt drc --deck <family>` clean, and
  — where the deck recognises a device class the generator's output should
  round-trip to — `klt extract --deck <family>` must recognise it as that
  class (`res_array`'s `sg13g2` support round-trips to `"rsil"`, mirroring
  `res_generic_po`/`ppolyf_u` on the other two families). A family/generator
  pair that does not clear this bar is deferred (see above), never shipped
  with an asterisk.

This is a scope statement for what a contribution needs to satisfy, not a
commitment that a fourth family or full `sg13g2` generator coverage is
currently planned or in progress.

#### Fixed-size cut/via layers (issue #2585)

Every generator lays its contacts and vias out around one PDK-generic cut
budget, `CONTACT_SIZE_UM` (0.22 µm): contact regions, landing pads, ring
bands and reported port widths are all `CONTACT_SIZE_UM + 2 *
ENCLOSURE_MARGIN_UM` wide. Widening that cut to a family's *minimum* (e.g.
gf180mcu's 0.26 µm vias) is always safe. Some foundry cut rules are
*fixed-size*, though — a minimum **and** a maximum — and 0.22 µm is over the
maximum on:

| Family | Cut layer | Fixed size | Upstream rule |
|---|---|---|---|
| `sky130` | `licon1` (66/44) | 0.17 µm | `licon.1` (issue #2594) |
| `sky130` | `mcon` (67/44) | 0.17 µm | `ct.1` / `ct.1_a` + `ct.1_b` (issue #2594) |
| `sky130` | `via` (68/44) | 0.15 µm | `via.1a_a` + `via.1a_b` |
| `sg13g2` | `Cont` (6/0) | 0.16 µm | `Cnt.a` |
| `sg13g2` | `Via1`–`Via4` (19/0, 29/0, 49/0, 66/0) | 0.19 µm | `V1.a`, `Vn.a` |

Sky130's two lowest cut layers (issue #2594) were in the same class as its
`via` all along and were missed by #2585's own scope: `licon.1` is
`licon.not(prec_resistor).drc(length != 0.17)` ("min/max. licon length :
0.17um") and `ct.1` is `mcon.edges.without_length(0.17)`
("minimum/maximum width of mcon : 0.17um"), both verified against
`sky130A_mr.drc` and `sky130.lydrc` at this repo's pinned open_pdks commit.
So before #2594 *every* sky130 generator output — every unit-device and ring
contact, and every `klt gen compose` li1↔met1 via drop — drew an oversized
cut. One upstream exemption is worth knowing because this per-layer clamp
cannot express it: a licon on a **precision poly resistor** (`rpm`/`urpm`,
i.e. `res_array`'s `flavor: "high"`/`"xhigh"`) is instead held to 0.19 µm /
2.0 µm edges by `licon.1b/c`. Since issue #2449 those two flavours draw
0.19 µm × 2.0 µm end contacts (long edge across the current flow) on
2.2 µm-tall poly and `li1` head pads, resolved per request from the flavour
rather than from the layer; `describe` reports the taller pad as the port
`width_um` and adds a note. Upstream `sky130A_mr.drc` exempts a licon from
`licon.1` only inside `(rpm | urpm) & psdm & poly.interacting(poly_rs)`, so
for those flavours `psdm` and `rpm`/`urpm` cover the whole unit including the
heads (0.11 µm / 0.2 µm enclosure, per `rpm.4` / `rpm.3`), grown to meet
neighbouring units so the masks merge rather than leave sub-spacing gaps.
The `poly.res` resistor-ID marker still covers only the body.

On those layers every drawn cut is clamped **down** to the fixed size, about
its own centre, *inside* the unchanged 0.22 µm-derived contact region —
`produce_impl` draws the generic layout and then clamps the cut layer
(`gen._clamp_cut_boxes`), and `klt gen compose` clamps its via-drop squares
the same way. The only geometry that changes is the cut itself: every other
layer, every port coordinate and every `bbox_um` is exactly what the generic
layout produced, and each cut's enclosure only grows. The per-layer size is
resolved by `gen_layer_params.cut_fixed_size_um` from the curated deck's own
`DrcRule.threshold_max_dbu` where the deck declares one (gf180mcu's
`contact`/`via1`–`via4`, already equal to what the generators draw) and
from `_PDK_CUT_FIXED_SIZE_UM` for the rules above, which the curated decks do
not yet bound from above.

### `mos_array` (family 1: matched transistor array)

> **gf180mcu note (issues #1575/#1577):** this generator's documented default
> `gf180mcu` output was margined against six real gf180mcu signoff-DRC rule
> ids `klt drc --deck gf180mcu` (this repo's own curated, partial-subset
> deck) does not check at all — but that margining is an **unverified**
> best-effort fix: this sandbox has no real gf180mcu `run_drc.py` to confirm
> it against. See the "gf180mcu — `mos_array`'s unit-device geometry was
> margined against the six-rule signoff gap" note in "PDK-family support"
> above for exactly what changed and what remains unverified.

On SG13G2 and SG13CMOS5L, each gate extends at least 0.18 µm past both
channel edges across its full length (`Gat.c`). The bottom endcap increases
the minimum row pitch by 0.18 µm for single-finger units. Use the reported
port coordinates when routing the array. Both families use 0.16 µm square
contacts and extend the HV ThickGateOx marker at least 0.27 µm past device
active (`TGO.a`). For SG13G2 PFETs, the generator warns about `LU.a` in text
and JSON. In the assembled layout, every portion of P+ active inside the NWell
must be within 20 µm of a contacted nSD/NWell tie.

A `rows` x `cols` grid of identical unit MOS-like devices (active/diffusion
strip + poly gate(s) + contact + local-metal source/drain pads), with
`dummy` extra unit-device columns flanking each side for etch/gradient
matching, and `dummy_rows` extra rows below and above (see "Dummy ring, and
dummies as LVS devices" below). On sky130, gf180mcu, SG13G2 and SG13CMOS5L, the
generator covers each dummy gate with the curated deck's `dummy` marker by
default. `klt extract` uses this marker to drop the dummy from the netlist.
Set `dummy_marker` to `false` to include it in extraction.
Dummy units report no ports by default, so their pads float and `klt extract`
lists them under `dead_metal`; set `dummy_ports: true` (issue #2904) to report
them as `D<k>_S`/`D<k>_D`/`D<k>_G` and tie them off through `klt gen-compose`.
For a single-finger unit device the (one) gate
finger carries a **poly landing pad** that extends one
`CONTACT_SIZE_UM + 2*ENCLOSURE_MARGIN_UM` (0.42 µm) square past the
diffusion's gate-side edge, so a contact can land on the gate *outside* the
channel — without it the gate poly shared the diffusion's exact extent and a
contact at the reported gate port straddled the diff edge
(`poly.enclosing.licon.1`/`diff.enclosing.licon.1`) with nowhere legal to sit
(issue #461). The reported `U<i>_G` port now sits at that pad's centre (its
`y_um` is offset past the diffusion edge, and its `width_um` reports the pad
width rather than `l_um`) — a JSON-contract-visible move of the gate port
coordinate. The opt-in `finger_topology: "series"` shape described below pads
every finger this way, not just the first (issue #781).

On a PDK family whose curated deck checks poly-to-*unrelated*-active spacing,
that pad is additionally stood off the diffusion edge by that family's
gate-pad clearance and the gap bridged by a poly stem of exactly `l_um` (see
"PDK-family support" above — `sg13g2`: 0.1 µm; `sky130`/`gf180mcu`: none, so
their geometry and `U<i>_G` are unchanged). The clearance is resolved from the
PDK, never a request param: a caller does not (and cannot) ask for it, but on
`sg13g2` the reported `U<i>_G` `y_um` includes it.

`gate_contact` (issue #492) finishes that stack rather than leaving it to the
caller: it draws a contact **and** a local-metal pad on the landing pad, and
reports `U<i>_G` on the `metal` role, symmetric with `U<i>_S`/`U<i>_D`. That
is what makes a gate reachable by [`klt gen-compose`](gen-compose.md)'s
router — a `connectivity[]` net naming a *bare-poly* gate port is rejected as
unroutable (no via in the metals stack lands on poly), so without it a gate
still has to be contacted by hand. **sky130 note (issue #11397):** whoever
lands that contact draws its `npc` cap too. sky130's `licon.15` asks `0.1` µm
of `npc` `(95, 20)` around every `licon` on `poly`, and the curated deck
enforces it as `licon.enclosed.npc.1`; the generator draws the cap around
every poly contact *it* draws — the `gate_contact` stack of `mos_array`,
`diff_pair` and `esd_device`, and every `res_array` end contact, whatever the
flavour — but a bare-poly landing pad
carries none, so a cut landed on it by hand is reported unless the lander
grows `npc` `0.1` µm past the cut as well (and keeps `npc.1`/`npc.2`: at
least `0.27` µm wide, and nearer shapes merged). `gate_contact: true` is the
way to leave that to the generator. (With the strapped `finger_topology:
"parallel"` shape below, the contact and pad land on the shared gate comb
instead of on a per-finger landing pad, already a full `0.4` µm clear of the
drain rail's metal; `gate_contacts`, described below, decides how many.)
Enabling `gate_contact` raises the landing pad's contact region `0.4` µm
clear of the diffusion edge before drawing on it: a
contact-enclosure metal square centred on the bare `#461` pad would share an
edge with the S/D local-metal pads either side and merge into one polygon,
shorting the gate to source/drain. The unit device (and, for `diff_pair`, its
automatically-sized guard ring) therefore grows taller, and `U<i>_G`'s `y_um`
moves with it. `gate_contact` defaults to `false`, which reproduces the
bare-poly gate byte-for-byte — a gate you intend to name with
`gen-compose`'s `pins[]` (on the `poly_label` layer) rather than route to
wants the default.

`fingers > 1` folds the unit device: `finger_topology` (issue #777) decides
what that means electrically. The default `"parallel"` draws the
conventional multi-finger device — the alternating source/drain segments are
strapped to a **source rail** below the diffusion and a **drain rail** above
it, and every gate stripe runs up past the drain rail into a shared **poly
comb**, so the unit is one device of width `fingers * w_um` (`klt extract`
reports `fingers` transistors between the same two S/D nets on one gate net,
which `klt lvs`'s
[`options.combine_devices`](lvs.md) folds into that single device). Every
rail, stub, and clearance uses the same `0.42` µm width / `0.4` µm spacing
budget the S/D pads use, so the strapping is DRC-clean on all curated decks;
the column pitch is unchanged and only the unit's height grows. The gate comb
crosses *under* the drain rail on `poly` — no contact, so no connection —
which is how a single-routing-metal generator gets both rails and a gate
terminal out of one cell.

`"series"` draws the pre-#777 bare stripes with no straps at all: `fingers`
transistors chained source-to-drain on `fingers` independent gate nets. Unlike
the pre-#781 shape, every finger is padded (the same #461 landing pad -- and,
with `gate_contact`, the same #492 contact + local-metal pad -- the first
finger always got) and every terminal is reported: with `fingers > 1` the unit
contributes `2 * fingers + 1` ports instead of three -- the `fingers + 1` S/D
segments as `U<i>_S<j>`/`U<i>_D<j>` (alternating west to east: segment `2j` is
`S<j>`, segment `2j + 1` is `D<j>`) and each finger's gate as `U<i>_G<j>`. The
two end segments keep the usual `180`/`0` `direction_deg` and the diffusion's
own width (`w_um`); the interior segments -- boxed in by a gate on either side,
so their only free approach is from below -- report `direction_deg: 270` and
the gate pad's own x-width (`CONTACT_SIZE_UM + 2 * ENCLOSURE_MARGIN_UM`, not
`w_um`). Choosing `"series"` still emits a `drc_hints.notes` entry describing
the chained-transistor shape (so it never surfaces as a surprise in an
extracted netlist or an LVS diff), but -- since every terminal is now
reachable -- no longer a `warnings[]` entry: for `fingers=3`,
`klt gen mos_array` reports exactly `U0_S0`, `U0_D0`, `U0_S1`, `U0_D1`,
`U0_G0`, `U0_G1`, `U0_G2`. `device_count` is `rows * cols * fingers` in this
mode (matching what `klt extract` reports back), not `rows * cols` --
`"parallel"` mode still folds `fingers` into one device per cell, so its
`device_count` is unaffected. `fingers=1` has nothing to strap or pad beyond
the first finger either way, so `finger_topology` does not move a single edge
or port there -- output stays the plain `U<i>_S`/`U<i>_D`/`U<i>_G` triple,
byte-for-byte identical under both topologies.

`gate_contacts` (issue #10573) decides how that `"parallel"` shape's gate
comb is contacted once `gate_contact` is set. The default `"single"` is the
original cell: one contact at the comb's centre, whatever the finger count,
so the gate current of an outer finger runs the whole comb. `"per_finger"`
puts one contact on the comb directly above every finger and stretches the
local-metal pad into one continuous strap enclosing all of them; the comb
grows under the strap's two ends so the outer contacts keep their poly
enclosure. On the issue's unit (`gf180mcuD`, `w_um: 1.0`, `l_um: 0.28`,
`fingers: 16`, one real device) `klt extract --deck gf180mcu --parasitics
--resistance-graph` reports 295 Ω between the two outermost gate faces with
`"single"` and 86 Ω with `"per_finger"`. The comb's centre, the unit's
extent, every pitch and the reported `U<i>_G` are identical in both modes,
the unit still extracts as one folded device, and the result is DRC-clean on
the curated `sky130`, `gf180mcu` and `sg13g2` decks. `"per_finger"` needs
`gate_contact: true`, `finger_topology: "parallel"` and `fingers` greater
than 1: a request without them, or naming any other mode, is rejected with
an error naming the accepted modes and the required settings. While it is in
effect the report carries a `drc_hints.notes` entry saying so.

Each unit device contributes three ports -- `U<i>_S`/`U<i>_D`
(local-metal) and `U<i>_G` (poly, or local-metal with `gate_contact`) -- in
`"parallel"` mode (any `fingers`) and in `"series"` mode with `fingers=1`; see
above for `"series"` with `fingers > 1`. `<i>` is the device's position in
the `topology`-selected numbering order — `"array"` numbers row-major;
`"common_centroid"` (the default) numbers nearest-center-first, pairing each
instance immediately with its point-reflection through the array center, so
a downstream matching/LVS consumer can pair index `2k`/`2k+1` as
centroid-symmetric partners. (Physical placement is the same uniform grid
either way — `topology` changes the *numbering*, not the layout; see
`diff_pair` below for a generator that physically interleaves two distinct
devices.) `flavor="pfet"` on `sg13cmos5l` additionally contributes one
shared `WELL_TAP` port (local-metal) for the whole array's well-tie tap pad
— see "Well-tie tap pad" below — never a per-unit `U<i>_B`, since one pad
ties the entire shared well every unit device in the array sits in.
`device_count` is `rows * cols` (dummies excluded) except for
`"series"` mode's `fingers > 1` case noted above.
`drc_hints.matched_group_id` is `"mos_array:<rows>x<cols>:<topology>"`
(`flavor` is not folded in — a matched group is always one generator call by
construction, so every instance in it already shares one `flavor`).

`flavor="pfet"` additionally encloses every unit device's (real and dummy)
active region in a single shared well shape, sized by `WELL_ENCLOSURE_MARGIN_UM`,
on PDK families whose curated deck checks a well layer (`sky130`, `gf180mcu`,
and `sg13cmos5l`, as of this generator's `flavor` support — see `guard_ring`
below for the layer numbers). `flavor="nfet"` (the default) draws no well
shape at all — output for the default case is unchanged.

**Well-tie tap pad (issue #1473, `sg13cmos5l` only).** A drawn well with
nothing tying it to a real net still leaves every PMOS body an anonymous,
floating net under `klt extract` (`unbiased_pmos_body_nets[]`) — an LVS
defect DRC never catches. On `sg13cmos5l` — whose curated deck has no
distinct tap mask but derives a well tie from `nSD`-covered `Activ`
diffusion *inside* `NWell` (`EXTRACTION_DECK.tap_nplus`) — `flavor="pfet"`
additionally draws one small well-tie tap pad (active + contact + local
metal, implanted with `nSD`, plus a fixed `"WELL_TAP"` net-name label so the
tied well is never KLayout's anonymous `$<n>` placeholder) clear of every
unit device's own diffusion by at least `MIN_SAME_LAYER_SPACING_UM`, and reports it
as a shared `WELL_TAP` port (`ports[]`) a caller can route externally —
`klt extract --deck sg13cmos5l` on the result reports an empty
`unbiased_pmos_body_nets[]`. This is deliberately scoped to `sg13cmos5l`
only: `gf180mcu`'s curated deck derives an equivalent well tie the identical
way (`Nplus`-covered `Comp` inside `Nwell`), and likely has the same latent
gap, but that was not verified by issue #1473 (its own friction report only
tested `sg13cmos5l`) — `gf180mcu`'s/`sky130`'s `flavor="pfet"` output stays
byte-for-byte unchanged (no `WELL_TAP` port, no tap-pad geometry) until a
follow-on issue verifies the equivalent fix there. `flavor="nfet"`'s own
substrate-tie gap (a `pSD`-covered tap outside every well, tying the NMOS
body) was not addressed by this issue either: unlike a PMOS body, an NMOS
body's terminal always falls back to the curated deck's synthesized
`substrate_net` global regardless of any drawn tie, so `klt extract` never
flags it as anonymous/unbiased the way it does a floating PMOS body — there
is no equivalent `unbiased_nmos_body_nets[]` check for `flavor="nfet"` to
satisfy.

`mos_cap` (issue #3283) draws each unit as a **MOS capacitor** instead of a
transistor: gate over diffusion with every source/drain segment tied into a
single local-metal strap, plus the PDK's MOS-capacitor marker layer drawn
over the array (`gf180mcu`: `MOS_CAP_MK`, `166/5`, matching the official
gf180mcu DRC deck's `mos_cap_mk = get_polygons(166, 5)`). Ports are `U<i>_SD` (the tied S/D strap, metal) and `U<i>_G` (gate
poly; with `fingers > 1` the gate pads are tied by a poly bar), and the body
tie is the guard ring's `TAP_*` ports, so `mos_cap` **requires
`add_guard_ring: true`** and does not support `gate_contact`.
`finger_topology` is ignored. The width floor is **not** the flat `0.42`
µm of a plain transistor: it is the deck's own COMP min-width rule for the
selected oxide *or* under the capacitor marker, whichever is larger. On
`gf180mcu` that is `comp.width.moscap.1` (`DF.1c`) = 1.0 µm (above
`comp.width.1` = 0.22 µm thin oxide and `comp.width.mv.1` = 0.30 µm with
`voltage_flavor: "medium_voltage"`), and a `w_um` below it is rejected with an
error naming the rule (issue #6170: the channel is `w_um` wide, so no S/D
geometry can pass a 1 µm width rule below that). The marker covers the unit
devices only, not the 0.42 µm guard ring. A `w_um` below the
contact-plus-enclosure width (reachable only on a family whose floor is lower
than that) grows a diffusion landing bump above the channel on each S/D
segment (channel width stays `w_um`) and lifts the gate landing pad
clear of it. A PDK family with no MOS-capacitor marker (everything but
`gf180mcu` today) is rejected with a `GenError`. Plain `mos_array`
(`mos_cap: false`, the default) is unchanged. `klt extract` does not yet
recognise the marker as a capacitor device class (#2919).

`voltage_flavor` (issue #1054) is a separate, orthogonal opt-in for a PDK's
**medium-voltage/thick-oxide transistor variant** — a common multi-voltage-
domain process feature distinct from `flavor`'s NMOS-vs-PMOS selection. The
default, an empty string, draws nothing (byte-for-byte unchanged geometry).
`voltage_flavor="medium_voltage"` on `gf180mcu` additionally draws that
family's `Dualgate` marker layer (`55/0`), sized to enclose every unit device
(real and dummy) the same shared box `flavor="pfet"`'s well shape already
encloses, and echoes the selection back in the response's
`drc_hints.voltage_flavor`/`drc_hints.voltage_flavor_mark_present` fields (see
below) so downstream tooling (`klt gen-compose`, `klt extract`, `klt lvs`)
doesn't have to re-derive it from raw geometry. `voltage_flavor="hv"` on
`ihp-sg13g2`/`ihp-sg13cmos5l` similarly draws that family's `ThickGateOx`
marker layer (`44/0`) — the same marker each curated deck's own
`EXTRACTION_DECK.mos_flavours` entry keys its thick-gate-oxide
`sg13_hv_nmos`/`sg13_hv_pmos` device class on, so a unit device drawn with
`voltage_flavor="hv"` extracts as that class instead of the default
thin-oxide `sg13_lv_nmos`/`sg13_lv_pmos`. `voltage_flavor="hvi"` on `sky130`
(issue #1912) similarly draws that family's `hvi.drawing` marker layer
(`75/20`) — the same marker `klayout_tools.decks.sky130`'s own curated
`EXTRACTION_DECK.mos_flavours` entry keys its thick-oxide
`sky130_fd_pr__nfet_g5v0d10v5`/`__pfet_g5v0d10v5` device class on, so a unit
device drawn with `voltage_flavor="hvi"` extracts as that class instead of
the default thin-oxide `sky130_fd_pr__nfet_01v8`/`__pfet_01v8`. An
unrecognised `voltage_flavor` name on a family that declares voltage flavours
fails cleanly (exit 1) naming the bad value, the resolved family, and its
accepted flavour names; the `drc_hints.notes` "no marker layer resolved"
entry is reserved for a family with no voltage-flavour table at all (issue
#8622). `voltage_flavor` is independent of `flavor`: requesting
both `flavor="pfet"` and `voltage_flavor="medium_voltage"`/`"hv"`/`"hvi"`
draws both the well and the marker with no conflict.

**sky130's low-Vt devices (`sky130_fd_pr__nfet_01v8_lvt` / `pfet_01v8_lvt`,
issue #5607).** `voltage_flavor="lvt"` on `sky130` draws `lvtn.drawing`
(125/44) alone over the device footprint — the marker the `sky130_lvt` deck's
`lvt` flavour keys on (no `hvi`, no `areaid_le`). Unlike `native`/`nvt` it is
valid for both `flavor="nfet"` and `flavor="pfet"` on `mos_array` and
`diff_pair`, and `klt extract --deck sky130` classifies the result as
`sky130_fd_pr__nfet_01v8_lvt` / `sky130_fd_pr__pfet_01v8_lvt`. The 5 V lvt
variants are not supported.

**sky130's native-Vt NMOS (`sky130_fd_pr__nfet_05v0_nvt`, issue #3600).**
`voltage_flavor="native"`/`"nvt"` on `sky130` draws **two** marker boxes over
the same footprint: `hvi` (75/20) and `lvtn` (125/44) — the pair the deck's
`nvt` flavour keys on (`ngate_nvt = ngate_high_voltage.and(lvtn)…`). A unit
device drawn this way extracts as `sky130_fd_pr__nfet_05v0_nvt`, and `klt lvs`
accepts that name in a `form: "subckt-call"` reference. `areaid_le` (81/60),
which upstream subtracts for the 5V native device, is never drawn; the 3v3
variant (`nfet_03v3_nvt`) is not supported. The device is NMOS-only:
`flavor="pfet"` with a native `voltage_flavor` fails with a `GenError`
(`mos_array` and `diff_pair`).

**Source/drain implant (issues #2580, #7531).** GF180mcu draws Nplus (32/0)
or Pplus (31/0) over each unit device. Sky130 uses nsdm or psdm.
On SG13G2, `mos_array` and `diff_pair` draw pSD (14/0) around the active of
every PFET, including dummies. The implant encloses the channel gate by at
least 0.30 µm for LV (`pSD.i`) or 0.40 µm for HV (`pSD.i1`). If rounding to the
output grid reduces this enclosure below the required minimum, generation
fails before writing the layout. Implant gaps below 0.31 µm are closed. NWell
encloses active by at least 0.31 µm for LV and 0.62 µm for HV.
If necessary, the generator increases `ring_padding_um`
to leave at least 0.03 µm between pSD and the NWell tap (`pSD.d1`). Reported
tap ports follow the drawn ring. Check `drc_hints.sd_implant_present`
for the unit-device implant and `drc_hints.notes` for a reported omission.

**SG13CMOS5L PFET implant (issue #12103).** `mos_array` covers each PFET unit's
active (including array dummies) with pSD (14/0), grown by 0.30 µm, or 0.40 µm
with `voltage_flavor: "hv"`, and joins implant islands across gaps below
0.31 µm. The channel ends on the active's edge, so these are the PDK's PFET-gate
enclosures `pSD.i`/`pSD.i1`, which only the PDK's maximal deck checks; both
also clear `pSD.c`'s 0.18 µm. NWell encloses the active by at least 0.31 µm
(0.62 µm for `hv`), and the `WELL_TAP` pad stays outside the pSD. With `hv` it
also stays 0.27 µm clear of ThickGateOx (`TGO.b`), 0.14 µm further out than
the `lv` pad. `flavor="nfet"` draws no implant. A clean curated deck is not a
PDK sign-off: the maximal deck reports other findings on this generator's
output that the curated deck does not check (e.g. `Gat.a4` when `hv` is drawn
with `l_um` below 0.40 µm).

**Marker over the ring's well (issues #6025, #6458).** With `add_guard_ring` on a
`flavor="pfet"` `mos_array` or `diff_pair` (`diff_pair`'s default is a ring), the
ring's own well tie is drawn around the device(s), so
the `voltage_flavor` marker box is grown to enclose that well too (extra
marker layer included; `mos_cap`'s mark is not touched) — sky130's
`nwell.enclosed.hvi.1` needs the whole nwell inside `hvi`. Ring-less requests,
`flavor="nfet"` rings (no well) and requests without `voltage_flavor` are
unchanged, as is `esd_device` (always NMOS-style, no ring well). sky130's
native-Vt flavours (`native`/`nvt`, which add an `lvtn` marker) are NFET-only,
so they never meet a ring well. The widening applies on every family that
draws a ring well: gf180mcu `medium_voltage` and sg13g2 `hv` PMOS ring variants
stay clean on the curated decks (their real signoff Dualgate/ThickGateOx rules
are not transcribed here and were *not* verified).

**Marker and well past the ring's final Comp edge (issue #6503).** gf180mcu
additionally resolves `voltage_flavor_ring_margin_um` (0.24 µm, the native
runset's `DV.6`): the marker grows past the guard ring's *final*
grid-snapped tap edge by that margin, and the ring's own
well is grown off that same snapped edge by an MV-gated 0.16 µm
(`DF.4d_MV`; a 3.3 V-only ring keeps the 0.15 µm default), so the native
`gf180mcu.drc` runset's `DF.4d_MV`/`DV.6`/`DV.3`/`DV.7` and
`nwell_OFFGRID` hold at every `ring_padding_um` — including the
1.05–1.28 µm rule-swapping window a core-anchored marker used to produce.
The same 0.16 µm well margin applies to ringless pfet tap pads: their
NCOMP also lies under `Dualgate` and is subject to `DF.4d_MV`. Their well
grows 0.01 µm per side; the core-anchored marker and the pads are unchanged.
An nfet MV ring also gets the marker enclosure, but still draws no Nwell.
Other families and requests without `voltage_flavor` are unchanged.

**`add_guard_ring` (issue #1493).** Encloses the array in an
automatically-sized tap/guard ring, composed the same way `diff_pair`'s own
`add_guard_ring` composes `guard_ring`'s ring-drawing (`ring_gap_side`/
`ring_gap_um`/`ring_gap_offset_um`/`ring_padding_um` are the identical
param set — see `guard_ring`'s "Ring routing openings" above and
`diff_pair`'s own row descriptions below). The ring is sized off the array's
own shared-footprint box (`well_box_um` — the same box `flavor="pfet"`'s
well shape and `voltage_flavor`'s marker already enclose) plus
`ring_padding_um`, so it always clears every real and dummy unit device
regardless of `flavor`. Reports `TAP_N`/`TAP_S`/`TAP_E`/`TAP_W` ports
(local-metal) when `add_guard_ring` is `true` (and a `GAP_<side>` marker when
the ring carries a routing opening). On `gf180mcu`, with `add_guard_ring` `false`, the generator draws contacted
well/substrate tap pads around the footprint (issue #3648, for `DF.13`/`DF.14`)
and reports each as a `TAP_PAD<k>` port (`net` `null`, local-metal, `x_um`/`y_um`
the pad centre, `width_um` the pad side, `direction_deg` the outward normal of its
side) so a route can avoid them; no `TAP_PAD*` port appears with a ring or on
other families. Unlike `diff_pair`'s `add_guard_ring`
(which defaults `true`, since a guard ring is that generator's own primary
composition), `mos_array`'s defaults to `false` — the ring is a strictly
additive, opt-in capability here, so a request that omits it draws
byte-for-byte identical geometry to every `mos_array` request that predates
this param. The ring's own well tie (independent of, and merging with, the
array's own `flavor="pfet"` well on the same well layer) is gated on
`flavor == "pfet"` exactly like `diff_pair`'s equivalent ring well tie — the
default `flavor="nfet"` never gets enclosed in a well by requesting a ring
alone. Because the ring composes directly into the block's own geometry
(rather than requiring a separately generated `guard_ring` block placed
inside the array's cavity), `klt gen-compose` can route a net between the
array's own device ports and its own ring's `TAP_*` ports as an ordinary
same-block self-net — no `gen-compose`-level change was needed for this
(issue #1493's own scope: a general declared-enclosure relationship for a
ring around a *separately*-generated block is an explicit non-goal, tracked
as a future follow-up if still needed).

**Tap pads on gf180mcu (issues #3648, #10166).** gf180mcu's default deck
enforces `DF.13_LV`/`DF.14_LV` (every active within 20 µm of a well/substrate
tap), so on that family a `mos_array` or `diff_pair` with `add_guard_ring:
false` still draws tap pads: 0.45 µm square tap/metal pads with one contact
and the tap implant each (Nplus inside the pfet well, Pplus for nfet), in the
band a ring would occupy (`ring_padding_um` outside the footprint). The pad
has its own size, not the 0.42 µm width of the ring band it stands in for:
0.45 µm is the smallest 0.005 µm-grid square that clears the PDK runset's
`DF.9` minimum COMP area of 0.2025 µm²
(`comp.not(otp_mk).with_area(nil, 0.2025.um)`); a 0.42 µm pad is
0.1764 µm² and draws one `DF.9` marker per pad. The curated deck does not
transcribe `DF.9`, so `klt drc --deck gf180mcu` stays `clean` on an
undersized pad — only the PDK's own deck (`--engine klayout`) reports it.
The pads sit at the footprint's top and bottom corners, plus evenly spaced
interior pads on any side longer than 20 µm, so the band stays open where
routes leave the block. Each is reported as a `TAP_PAD<k>` port (see
`add_guard_ring` above); `bbox_um` grows to enclose them (the pad band,
`ring_padding_um` + 0.45 µm, at the top and bottom). A footprint
deeper than about 17 µm from every side is out of reach of perimeter pads, as
it is of the ring, and still reports `comp.tap_distance.*`. With
`add_guard_ring: true` the ring is the tap and no pads are drawn. sky130 and
the other families draw no pads and are byte-for-byte unchanged.

**Migration: `TAP_PAD<k>` and custom routing clients (issue #10315).**
klt `v0.8.0` was the first release to draw these body-tap pads and report
them as `TAP_PAD<k>` ports. Only pre-release `main` builds between #3648
(which added the pads) and #4143 (which reported them) drew pads without
port entries. The reporting change itself left the geometry unchanged.

Each entry marks a body-tap **obstacle**. On Metal1 (`34/0`), the pad is a
square centred at `x_um`/`y_um` with side `width_um`. On output from those
intermediate builds, clients could recover the pads by treating every
Metal1 component containing no reported port as an obstacle. With the
`TAP_PAD<k>` entries present, that rule drops every pad from the obstacle
set. A route crossing a pad shorts its signal to the cell's own
substrate/well tie, so `klt extract` joins that signal net onto the supply
rail's net (`merged_net_labels[]` names the group, e.g.
`GND_DRV|x2_n4|x3_lockout`, `pin_count` drops below the label count, and
`klt lvs` splits `layout_only_pins`/`reference_only_pins` on the same
names). Migrate in either of two ways.

*Use the entries directly.* The `TAP_PAD<k>` ports are the obstacle set; no
`klt components` pass is needed:

```python
def tap_pad_boxes(report):
    """Cell-local (x0, y0, x1, y1) of every body-tap pad the cell draws."""
    pads = []
    for port in report.get("ports", []):
        if not port["name"].startswith("TAP_PAD"):
            continue
        half = port["width_um"] / 2.0
        pads.append(
            (
                port["x_um"] - half,
                port["y_um"] - half,
                port["x_um"] + half,
                port["y_um"] + half,
            )
        )
    return pads
```

*Keeping the inference: classify signal ports separately.* Exclude the
`TAP_PAD` prefix from the port points that claim a component, so an explicit
tap-pad entry no longer removes its own pad from the obstacle set. The
same filter works with the intermediate builds' reports, which lack tap-pad
entries. If the cell has dummies and `dummy_ports` is false, this rule
also keeps their unported source/drain metal as obstacles.

```python
signal_ports = [
    (p["x_um"], p["y_um"])
    for p in report.get("ports", [])
    if not p["name"].startswith("TAP_PAD")
]
```

Run `klt extract` on the migrated client's output. Check that `pin_count`
equals the expected number of distinct labelled nets and `merged_net_labels`
is `[]`. In the extracted SPICE, each `* pin` comment should name a single
label with no comma. A short between `SIG` and `VSS` appears as
`* pin SIG,VSS` in the comments and as a `SIG|VSS` pin on the `.SUBCKT` line.
`diff_pair` reports the same ports on `gf180mcu`, so both forms apply to it. (`klt
layout-plan execute` needs none of this: it binds a group's bulk net to its
own first `TAP_PAD<k>` pad itself -- see
[`layout-plan-execute.md`](layout-plan-execute.md).)

**Below `UNIT_MIN_W_UM`: `dogbone_terminals` (issue #4851).** Set
`"dogbone_terminals": true` to let `w_um` drop below `0.42` µm down to the
resolved PDK's own active min width (sg13g2 `activ.width.1`: 0.15 µm; smaller
still raises a `GenError` naming that rule). Each source/drain segment grows a
local active/contact/metal head `0.42` µm tall while the channel keeps `w_um`,
and the gate is offset from the head so poly never abuts unrelated active.
Works with `gate_contact`, `rows`/`cols`, `dummy`, `nfet`/`pfet` and series
multi-finger units; `finger_topology: "parallel"` with `fingers > 1` raises, and
`w_um >= 0.42` or `mos_cap` makes it a no-op. Default `false` is byte-for-byte
unchanged. `diff_pair` keeps its floor. The hand-drawn recipe below remains
for other cases.

**Below `UNIT_MIN_W_UM`: dog-bone terminals drawn by hand (issue #1574).**
`w_um` below `0.42` µm is rejected outright, with no override — that floor is
about the *contact*, not the target PDK's own diffusion-width minimum (sky130
`diff.width.1`: 0.15 µm; gf180mcu `comp.width.1`: 0.22 µm, both well below
`0.42`): at a uniform width that narrow, the enclosure margin a legally-placed
source/drain contact needs on both long edges no longer fits. A real
full-custom device below that floor — e.g. a narrow-and-long always-on weak
pull-up (`W` far under `0.42` µm, `L` tens of µm, kept narrow deliberately for
its channel resistance, not as a matched-array element) — still needs to be
drawn, just not through `mos_array`/`diff_pair` directly: draw it by hand as a
standard **dog-bone terminal** and place it in the same cell as your ordinary-
width `mos_array`/`diff_pair` output. Widen only the source/drain pads (to
`CONTACT_SIZE_UM + 2*ENCLOSURE_MARGIN_UM`, `0.42` µm — the exact pad size
`mos_array`'s own unit devices use) far enough to legally enclose a contact,
keep an unwidened "shoulder" of diffusion between each pad and the gate edge
so the width step lands clear of it, and draw the gate-crossing diffusion
segment itself — the channel a downstream `klt extract` reads `W` from — at
the requested narrow width, unchanged. `examples/dogbone-terminal/generate.py`
is a runnable, checked-in worked example of exactly this: it hand-draws one
such device with `klayout.db` on the same `active`/`poly`/`contact`/`metal`
role layers `mos_array` itself resolves to, places it beside a real `klt gen
mos_array` unit device in one cell, and verifies the result `klt drc`-clean on
both `sky130` and `gf180mcu` (`example_sky130.gds`/`example_gf180mcu.gds`,
with their `.drc.json` reports checked in alongside).

| `params` field | Type   | Default            | Description |
| -------------- | ------ | ------------------ | ----------- |
| `w_um`         | double | `0.42`             | Unit device width (µm). Must be `>= 0.42` (the smallest width that fits an enclosed contact -- a generator-side structural floor, not a target PDK's own diffusion-width minimum). |
| `l_um`         | double | `0.28`             | Gate length (µm). Must be `> 0`. Below `0.28`um the S/D local-metal pads are automatically padded away from the gate (issue #1187) so the S/D-pad-to-pad spacing stays clear of the target PDK's same-layer metal-spacing rule at any gate length, including a PDK's own minimum (e.g. sky130's `0.15`um) — `l_um` itself is drawn exactly as requested and may still violate the target PDK's own poly minimum-width rule, which is not checked here (flagged via `drc_hints.notes`, not rejected). |
| `fingers`      | int    | `1`                | Gate fingers per unit device. Must be `>= 1`. With `finger_topology: "parallel"` (the default) the unit device is one folded transistor of width `fingers * w_um`. |
| `finger_topology` | string | `"parallel"`    | How a `fingers > 1` unit is wired: `"parallel"` (alternating S/D segments strapped, every gate tied — one folded device) or `"series"` (bare stripes, no straps — every finger padded and every S/D/gate terminal reported as its own `U<i>_S<j>`/`U<i>_D<j>`/`U<i>_G<j>` port, `device_count` multiplied by `fingers`). Must be `"parallel"` or `"series"`. No effect when `fingers` is `1`. |
| `rows`/`cols`  | int    | `2`/`2`            | Array shape. Must each be `>= 1`. |
| `topology`     | string | `"common_centroid"`| `"array"` or `"common_centroid"` — see above. |
| `dummy`        | int    | `1`                | Dummy unit-device columns added on each side. Must be `>= 0`. |
| `dummy_rows`   | int    | `0`                | Dummy unit-device rows added below and above the array (issue #11783), each spanning the real and dummy columns, so `(rows + 2*dummy_rows) x (cols + 2*dummy)` units are drawn. Must be `>= 0`. `0` (the default) is byte-for-byte unchanged. |
| `dummy_marker` | bool   | `true`             | Cover each dummy unit's gate with the PDK's dummy-device marker, so `klt extract` drops it. `false` (issue #11783) leaves the marker off, so every dummy extracts as an ordinary device; `device_count` still counts `rows x cols` only. |
| `dummy_ports`  | bool   | `false`            | Also report each dummy unit's terminals (issue #2904) as `D<k>_S`/`D<k>_D`/`D<k>_G` (`finger_topology: "series"` with `fingers > 1`: `D<k>_S<n>`/`D<k>_D<n>`/`D<k>_G<n>`, matching the real units' naming), appended after every real-unit port. `k` counts dummies row by row from the bottom, left to right (`D0` is the leftmost dummy of the lowest row that has one: the bottom-left unit of the lowest dummy row when `dummy_rows > 0`, else row 0's leftmost dummy). Same layers, positions and directions as a real unit's ports, so `klt gen-compose` `connectivity[]` can tie dummy gates and S/D to a rail instead of leaving them floating (which `klt extract` reports as `dead_metal`). `false` (the default) leaves `ports[]` byte-for-byte unchanged. |
| `flavor`       | string | `"nfet"`           | Device flavor: `"nfet"` (no well drawn) or `"pfet"` (unit devices enclosed in a well on PDK families that check one, plus a `WELL_TAP` well-tie tap-pad port on `sg13cmos5l` — see above). Must be `"nfet"` or `"pfet"`. |
| `voltage_flavor` | string | `""`             | Optional medium-voltage/thick-oxide device-class marker: `""` (default, no marker drawn) or a name the resolved PDK family's voltage-flavour table recognises — `"medium_voltage"` on `gf180mcu` (its `Dualgate` layer), `"hv"` on `ihp-sg13g2`/`ihp-sg13cmos5l` (their shared `ThickGateOx` layer), or `"hvi"`/`"lvt"`/`"native"`/`"nvt"` on `sky130`. An unrecognised name on a family with a voltage-flavour table raises an error (exit 1) listing the accepted names; only a family with no table at all falls back to `drc_hints.notes`. |
| `gate_contact` | bool   | `false`            | Draw a contact + local-metal pad on each gate landing pad and report `U<i>_G` on the `metal` role instead of `poly` — see above. Grows the unit device by `0.4` µm to keep the gate metal clear of the S/D pads. |
| `gate_contacts` | string | `"single"`       | How a `finger_topology: "parallel"` unit's contacted gate comb is contacted (issue #10573): `"single"` (one contact at the comb's centre) or `"per_finger"` (one contact on the comb above each finger, all enclosed by one continuous local-metal strap; on the issue's 16-finger GF180 unit the extracted resistance between the outermost gate faces drops from 295 Ω to 86 Ω). Must be `"single"` or `"per_finger"`. `"per_finger"` requires `gate_contact: true`, `finger_topology: "parallel"` and `fingers` > 1; any other combination is rejected with an error naming the accepted modes and the required settings. Neither mode moves `U<i>_G` or the unit's extent. |
| `add_guard_ring` | bool | `false`           | Enclose the array in an automatically-sized tap/guard ring (issue #1493) — see above. Unlike `diff_pair`'s own param of the same name, defaults to `false`. |
| `ring_gap_side` | string | `""`              | Cut one routing opening through the guard ring on this side (`""`/`"N"`/`"S"`/`"E"`/`"W"`) — see `guard_ring`'s "Ring routing openings" above. |
| `ring_gap_um`  | double | `0.0`              | Length of that opening along its side (µm). Required (`>= 0.4`) with `ring_gap_side`, `0` otherwise. On `ihp-sg13g2` (nfet) the *drawn* pSD opening — the requested gap snapped to the manufacturing grid on the PCell's own drawing grid, then inset by the tap-ring implant margin at each cut face — must additionally clear the deck's `psd.space.1` (0.31 µm). Near ~0.67 µm the outcome depends on where the cut faces snap (offset 0: `0.66` draws 0.300 µm and is rejected, `0.665` draws 0.310 µm and is accepted), so a request is rejected exactly when its drawn opening is below the rule, with the drawn opening and the rule named (issue #6790). On gf180mcu MOS arrays, the drawn guard-ring implant opening must clear 0.40 µm for both NFETs (`pplus.space.1`) and PFETs (`nplus.space.1`). Each side extends the implant 0.16 µm into the cut. With the default gf180mcuD geometry, a centered 0.715 µm west cut leaves 0.400 µm. A 0.0025 µm offset leaves 0.395 µm and fails the check (issue #6827). |
| `ring_gap_offset_um` | double | `0.0`         | Slide the opening off its side's midpoint (µm) — e.g. onto the row of device ports a route needs to reach. |
| `ring_padding_um` | double | `0.5`            | Padding between the array's own shared-footprint box (`well_box_um`) and the guard ring's inner edge (µm), when `add_guard_ring` is set. Must be `>= 0`. On gf180mcu the top and bottom sides (and a ring-less array's top and bottom tap pads) move out where needed to keep ring or pad COMP at least `0.3` µm from the gate Poly2, counting the `well_box_um` margin already there (issue #12046). |
| `interior_channel_um` | double | `0.0`         | Extra gap (µm) reserved between adjacent rows/columns, on top of the fixed inter-device spacing, so an interior unit device's pin has a navigable path to the array's edge (issue #1531). Must be `>= 0`. `0.0` (the default) is a strict no-op — byte-for-byte identical geometry to every request that predates this param. A positive value widens `row_pitch`/`col_pitch` by that amount and reports the resulting inter-row/inter-column gap bands in the response's `navigable_regions` field (`{"x0_um", "y0_um", "x1_um", "y1_um"}` rectangles). `klt gen-compose` (issue #1835) subtracts a block's own declared `navigable_regions` from its obstacle bbox before its own overlap check runs, so a `waypoints_um` backbone that stays inside the declared channel is no longer rejected as crossing its own block. |
| `pitch_x_um`/`pitch_y_um` | double | `0.0`      | Override the column/row pitch (µm) between adjacent unit devices (issue #3299). Must be `>= 0`. `0.0` (the default) means no override — byte-for-byte identical geometry to every request that predates these params. The default pitch is already the legal minimum (unit extent + the fixed `0.4` µm same-layer spacing), so an override can only *widen* it: a value below that minimum is **clamped up** to it, never emitted as DRC-violating geometry. When either is set, `drc_hints.pitch` reports `col_pitch_um`/`row_pitch_um` (effective), `min_col_pitch_um`/`min_row_pitch_um` and `pitch_x_clamped`/`pitch_y_clamped`, and a clamp adds a `warnings` entry. Composes with `interior_channel_um`: the channel is added on top of the effective pitch. |
| `share_sd` | boolean | `false` | Abut horizontally adjacent unit devices so each pair shares one contacted S/D segment (issue #3551, Phase 2 of #3299): column pitch drops from `unit extent + 0.4` µm to `unit extent − one contact region`, and unit *c*'s drain segment **is** unit *c+1*'s source segment (identical drawn coordinates). **This changes electrical topology** — each row extracts as a series chain with `cols + 1` S/D nets instead of `2 × cols`. `U<i>_D`/`U<i+1>_S` stay reported, at the same position; `drc_hints.shared_sd_nodes` lists each shared pair. Dummy columns stay isolated at the normal pitch. Requires `topology: "array"` and `fingers: 1`, and is exclusive with `pitch_x_um`/`interior_channel_um`; any other combination is rejected with `GenError`. `false` (the default) is byte-for-byte identical to every request that predates it. |
| `mirror` | boolean | `false` | Mirror every odd real column about its vertical axis (issue #3552, Phase 3 of #3299) so facing terminals alternate S\|S / D\|D; the pitch and device count are unchanged. `U<i>_S`/`U<i>_D` ports follow the flipped geometry (a mirrored unit has D on its left, S on its right, with `direction_deg` swapped), and `drc_hints.mirror` reports `mirrored_columns` and each unit's `terminal_sides`. With `share_sd`, `drc_hints.shared_sd_nodes` lists the abutted pairs as `U0_D`/`U1_D`, `U1_S`/`U2_S`, … instead of `D`/`S`. Dummy columns stay unmirrored; columns only (no row mirroring). **Unrelated to `diff_pair`'s `params.mirror`** (current-mirror device labels). Requires `topology: "array"`, `fingers: 1` and no `mos_cap`; `common_centroid` is rejected with `GenError`. `false` (the default) is byte-for-byte identical to every request that predates it. |

#### Dummy ring, and dummies as LVS devices (issue #11783)

`dummy` alone flanks each real row. Add `dummy_rows` to close the ring:
`{"rows": 4, "cols": 4, "dummy": 1, "dummy_rows": 1}` draws 6 x 6 = 36 units,
corners included. The well, the guard ring, the tap pads and every device
mark are sized around the dummy rows too. Each dummy row repeats a real row's
x positions: under `share_sd` the units over the real columns abut and share
S/D segments as the real ones do (the dummy columns, corners included, stay
isolated), and under `mirror` they are flipped like their column. A shared
node between two dummy units is one node: `drc_hints.shared_sd_nodes` lists
the real units' pairs only.

By default the dummies carry the PDK's dummy-device marker and `klt extract`
drops them. Set `dummy_marker: false` to keep them as devices, so a schematic
can list each one and [`klt lvs`](lvs.md) checks that all are present and
tied as intended. For the request above with `w_um`/`l_um` of 5, on sky130:

| `dummy_marker`   | Extracted devices | `dummy_devices_dropped` | `device_count` |
|------------------|-------------------|-------------------------|----------------|
| `true` (default) | 16                | 20                      | 16             |
| `false`          | 36                | 0                       | 16             |

**With the marker off, extraction sees more devices than `device_count`
reports.** `device_count` and `drc_hints.matched_group_id` keep meaning the
real `rows x cols` array.

The generator does not route the dummies. Set `dummy_ports: true` and tie each
`D<k>_S`/`D<k>_D`/`D<k>_G` to its rail (for example through `klt
gen-compose` `connectivity[]`; `gate_contact: true` puts the gates on the
same metal as S/D), then list each dummy in the reference netlist with those
nets — `VSS VSS VSS VSS` for an NMOS dummy tied off to the substrate rail.

#### Tighter than the generator allows: draw your own primitives

`mos_array` places every unit device as a fully isolated cell, so its pitch
cannot go below the legal minimum above (no row mirroring yet — tracked
separately from #3299). When a design needs a denser
array than that, hand-draw the devices with `klayout.db` (the same Python API
`klt` uses), then run the same headless gates on the result:

```python
import klayout.db as db

layout = db.Layout()
layout.dbu = 0.001
top = layout.create_cell("DENSE_ARRAY")
# ... insert your own active/poly/contact/metal shapes, e.g.
#     top.shapes(layout.layer(<layer>, <datatype>)).insert(db.DBox(...))
layout.write("dense_array.gds")
```

Then check it with [`klt drc`](drc.md), [`klt extract`](extract.md) (confirm
the device count) and [`klt lvs`](lvs.md) against the schematic. DRC can pass
while connectivity is wrong when diffusion is shared, so treat extract/LVS as
the gate for any hand-abutted layout.

### `res_array` (family 2: resistor/capacitor array)

A row of `num` matched unit elements (poly body + contact + local-metal pads
at both ends) with `dummy` dummy elements at each end — the
`kb/entries/sky130-bandgap-reference.json` KB entry's resistor-array layout
idiom ("unit-resistor strings ... with dummy elements at both ends, matched
in orientation"), generalized here to also stand in for a unit MoM/MiM
capacitor cell footprint (neither curated DRC deck defines cap-specific
layers, so the footprint — not the layer stack — is what's shared). Each
real (non-dummy) unit gets two ports, `R<i>_A`/`R<i>_B`. `device_count` is
`num` (dummies excluded). `drc_hints.matched_group_id` is `"res_array:<num>"`
(unaffected by `rows`).

**Series strings (`series=true`, issue #2997).** Draws a jumper for each of the
`num - 1` joints between `R<i>_B` and `R<i+1>_A` — a horizontal bridge across
the effective `spacing_um` within a row, a vertical bridge across the fold gap
(`row_pitch_um - pad_height_um`) at a row transition — on the unit end pads'
layer (the local-metal role for a poly body; the body layer for
`metal_level > 0`), as wide as the pad is tall. Only the two outer terminals
are reported as ports, `R0_A` and `R<num-1>_B`; interior ports are omitted.
`device_count` stays `num` (`klt extract` reports the chain as `num` series
devices — merging them into one logical device is not done *there*; that is
the compare's job, below). `drc_hints.notes` states the joint count and
per-joint overhead.

**Folding one long resistor (issue #5555).** Two routes, by what the extracted
layout must be. For **one device** — the same single resistor the schematic
declares — use [`runs`](#single-body-serpentine-issue-8605): one continuous
poly body, two head contacts, extracted as one device of the requested `L`.
For a **matched chain** of `k` identical unit resistors, the series string is
the fold for a single logical resistor too long for the cell's other axis: to
draw one of total length `L`, request `length_um = L / k`, `num = k`,
`series: true`, and `rows >= 2` — the jumpers above chain the `k` segments
into `k` devices spanning `k` rows instead of one strip `L` long. Keep the
schematic netlist unmodified (one resistor sized for the full `L`) and
compare with [`klt lvs`](lvs.md) `options.combine_devices: true`, which folds
the chain back into one device and matches it (with `false`, the chain's `k`
layout devices mismatch the reference's 1 — see the
[`combine_devices` request field](lvs.md#request) for what combining does and
why it is opt-in). Three limits: `klt extract` alone still reports `k`
devices; the interior joints must stay unlabelled — the generator omits their
ports, and a label on a joint promotes it to a declared pin (see the declared
pin set, `--pins`, in [`klt extract`](extract.md)) and blocks the fold; and
the folded device has `k` head pairs where the schematic device has one,
which `klt lvs` discloses as a `device.series_fold_offset_absorbed` warning
(issue #3017) instead of a mismatch.

**Off-grid unit lengths (issue #9066).** `L / k` is rarely a whole multiple of
the layout dbu, and every unit's body edges are rounded to that grid
independently, so a series string can miss its requested total:
`length_um = 35.7125` (a 285.7 µm string over `k = 8`) draws each unit
35.712 µm long in a one-unit-per-row fold, so the chain is 285.696 µm, and an
LVS compare of the chain's `L` reports a parameter mismatch unless a
tolerance admits the 4 nm -- a tolerance spent on the generator's rounding,
not on the design. The remainder is not distributed over the units (that
would make the "matched" units differ); the report states what was drawn
instead. `drc_hints.length_drawn` carries the requested and
drawn unit lengths and, with `series: true`, the requested and drawn chain
totals, and `warnings[]` names the same numbers. Cite `drawn_total_um`
against the mismatch, or request a `length_um` on the dbu grid (pick `k` so
that `L / k` is a whole multiple of it).

#### Single-body serpentine (issue #8605)

`runs: 2k` (an even number) draws **one** continuous poly resistor body folded
into `2k` parallel runs, joined end to end by poly bridges that alternate
between the far and the near end, with a contacted head at each end of the
body — `R0_A` on the first run, `R0_B` on the last — so for an even `runs`
both ports face the same (west) side. The cell is the same device the
schematic declares: `klt extract` reports **one** device, no `combine_devices`
is needed, and `klt drc --deck sky130` is clean with no rule waived. Heads,
contacts and the flavour's implant/precision masks are the straight unit's;
the precision masks (`rpm`/`urpm`/`psdm`) enclose the whole body. As
everywhere in this table's "yes" cells, *clean* means this repo's **curated**
sky130 deck, not the foundry's signoff deck: the default run gaps are the
head-clearance and poly-spacing floors below, not a foundry-derived spacing
design, so pass a wider `spacing_um` where margin matters (a 4µm gap was
measured clean as well).

```json
{
  "generator": "res_array",
  "pdk": {"variant": "sky130A"},
  "params": {"flavor": "xhigh", "width_um": 1.41, "length_um": 600, "runs": 2},
  "options": {"output": "res_600.gds"}
}
```

- **`length_um` is the total body length**, not a per-run length — the same
  value the netlist `L` carries, so [`klt layout-plan`](layout-plan.md) needs
  no new binding: its group still takes `length_um`/`width_um` from the
  netlist and a `params.runs` on the group selects the fold.
- **Length is exact.** `klt extract` reads `L` from the recognised
  `poly.res` body as `(P + sqrt(P² − 16·A)) / 4` (`A` area, `P` perimeter),
  which for a constant-width strip is `sum(run lengths) + sum(gaps between
  runs)` however many bridges it has. The generator counts runs and gaps in
  manufacturing-grid steps (the poly `ongrid` step under `snap`, else the
  database unit): every run gets the same length and the gaps absorb the
  remainder (each gap is its own floor plus at most one step), so the drawn body
  length equals `length_um` and the extracted `L` equals it exactly. The
  achieved split is reported in `drc_hints.serpentine` (`runs`,
  `run_length_um`, `gaps_um`, `gap_floors_um`, `head_length_um`,
  `body_length_um`, `requested_length_um`, `bbox_um`); a body that differs from
  the request (only possible with `snap: false` and an off-grid `length_um`)
  also raises a `warnings[]` entry.
- **`spacing_um` is the run-to-run gap**, and the floor under each gap comes
  from the shapes facing it (issue #8651). `runs: 2` puts the two contacted
  heads — taller than the body on `high`/`xhigh` — face to face across the
  only gap, which is widened (and disclosed in `drc_hints.notes`) to keep
  them `0.4`µm apart: `1.19`µm at `xhigh`/`1.41`µm. A longer fold has each
  head facing a headless run across its two outer gaps, which keep the head
  pad `0.4`µm from that run (`0.795`µm at `xhigh`/`1.41`µm), while every
  interior gap is only floored at the curated deck's minimum poly spacing
  (`poly.space.1`, `0.21`µm). The same `600`µm `xhigh`/`1.41`µm body is
  therefore `8.23`µm high in four runs of `0.795`/`0.21`/`0.795`µm gaps
  rather than the `10.01`µm a uniform `1.19`µm gap gives.
  `drc_hints.min_spacing_um` reports the smallest floor used;
  `drc_hints.serpentine.gap_floors_um` reports every gap's.
- **Compare lengths.** `klt lvs` compares topology only by default; to verify
  `L`/`W` against the schematic request them with `options.compare_parameters`
  (for example `{"res_xhigh_po": ["L", "W"]}`), as for any resistor.
- **Restrictions**, each a `GenError` naming the conflict: `runs` odd
  (the heads would land on opposite sides — refused rather than relocated),
  `< 1`, or combined with an explicit `num != 1`, `dummy != 0`, `rows != 1`,
  `series: true` or `metal_level != 0`; a run shorter than twice the body
  width (`length_um` too small for `runs`); a PDK family other than sky130
  (gf180mcu, sg13g2 and sg13cmos5l are refused, never drawn straight).
  Several matched serpentines, dummies, guard structures and metal-body
  serpentines are not covered.

`rows` (default `1`, the original single-row layout) folds the `num` unit
resistors into that many parallel rows in boustrophedon ("snake") order —
row 0 runs left to right, row 1 right to left, and so on — instead of one
long row, mirroring how `mos_array`/`bjt_array` use `rows`/`cols` to keep an
array roughly square. `rows` folds the unit *count*; it does not fold one
unit's *length* — a single body that is too long is folded by `runs` (one
device) or `series: true` (a chain of units) instead (see "Single-body
serpentine" and "Series strings"). Without it, a resistor string with a
realistic unit-segment count (dummies and trim taps included) produces a
bounding box dominated by one axis, which can blow a floorplan's area budget
even though the drawn area itself is small (issue #415). Row-to-row pitch is
fixed (unit height plus the same `MIN_SAME_LAYER_SPACING_UM` margin
`mos_array` uses for its own row pitch), independent of `spacing_um`, which stays
scoped to within-row unit spacing. Port naming keeps the physically-adjacent pad
pair short across every row transition: on a right-to-left (odd) row, `R<i>_A`
and `R<i>_B` report the *opposite* physical pad from an even row (the unit's
own drawn geometry never mirrors), so `R<i>_B` stays next to `R<i + 1>_A` in
every row, not just even ones — the same short-hop connection a downstream
router closes between any two consecutive real units today.

Every unit (dummies included) has its resistive *body segment* — the middle
span between the two contacted end pads — covered by the target PDK's own
resistor-ID marker layer (sky130's `poly.res` `(66, 13)`; gf180mcu's
`RES_MK` `(110, 5)`, plus the `Pplus`/`SAB` layers its own `ppolyf_u`
device additionally requires; sg13g2's `PolyRes.drawing` `(128, 0)`, plus
the `EXTBlock`/`Res` layers its own `rsil` device additionally requires — see
below), so `klt gen res_array`'s output is directly recognised as a resistor
device by `klt extract --deck <pdk>` rather than being absorbed into ordinary
poly interconnect as a short (issue #369). On sg13g2 (issue #2679) and sg13cmos5l (issue #3094) the
poly layer (`GatPoly`) is drawn as only the two end heads, abutting the
`PolyRes` body with zero overlap, matching IHP's own `rsil`/`rppd`/`rhigh`
PCells (where `PolyRes` is the resistive body itself) rather than one
continuous poly bar under the marker. Neither curated *DRC* deck checks
any of these layers, so drawing them never affects `klt drc` status. On
sky130 (issue #491), gf180mcu (issue #2599), sg13g2 (issue #2590) and
sg13cmos5l (issue #2602), each *dummy* unit's body segment is additionally
covered by the curated `dummy` marker layer, so `klt extract`'s dummy-device
suppression (see "Dummy devices: the `dummy` marker layer" in
`docs/cli/extract.md`) drops it from the extracted netlist instead of
reporting it as a spurious unmatched device under `klt lvs`.

`flavor` selects which recognised poly-resistor *device class* the array
draws, by covering each body segment with the implant/precision-resistor
masks that class is keyed off in the curated extraction deck (issue #463).
In a straight array, masks that enclose the whole unit or its contacted heads
extend at least halfway across the column gap. The generator rounds their
outer edges outward to the mask layer's manufacturing grid. Where the curated
deck declares no grid for the layer (sky130 `urpm`; `pSD`, `nSD` and `EXTBlock`
on sg13g2 and sg13cmos5l), it uses the PDK's 0.005 µm grid. At a bar spacing of
`0.445` µm, facing gf180mcu high-sheet head implants each extend `0.225` µm
and overlap by `0.005` µm. The poly bars keep the requested spacing.

`"generic"` (the default) is each family's base, lowest-sheet-rho flavour —
sky130's `res_generic_po` (~48 Ω/□, marker only) and gf180mcu's `ppolyf_u`
(marker + `Pplus` + `SAB`). On sky130, `"high"` (`res_high_po`, ~320 Ω/□)
additionally draws the `psdm` P+ implant `(94, 20)` and the `rpm` mask
`(86, 20)`, and `"xhigh"` (`res_xhigh_po`, ~2 kΩ/□) draws `psdm` plus the
`urpm` mask `(79, 20)` — the higher-sheet-rho flavours a precision resistor
ladder uses to spend far fewer squares per ohm. The layer/purpose numbers
come straight from the same `klayout_tools.decks.sky130` extraction deck that
recognises them, so a `flavor="high"`/`"xhigh"` array round-trips through
`klt extract` to the matching device class rather than always reading
`res_generic_po`. One exception (issue #3077): on sky130 `"high"`/`"xhigh"`
also draw `npc` `(95, 20)`, which the curated extraction deck never requires
but the open_pdks Magic tech does — `sky130A.tech` forms its
`xhrpoly`/`uhrpoly` resistor only where `RPM|URPM & POLYRES & POLY & PSDM &
NPC`, so without it Magic sees no resistor at all (an independent Magic
`ext2spice` of the cell comes out empty). `rpm`/`urpm`, `psdm` and `npc` all
cover the whole unit, end heads included, at `0.2`/`0.11`/`0.095` µm
enclosure (`rpm.3`, `rpm.4`, and the 0.095 µm with which `sky130A.tech`'s
own `cifoutput` grows NPC around the resistor), so adjacent units' masks
abut and merge. Every flavour's end contacts are also capped with `npc`
(issue #11397, sky130 `licon.15`): `0.1` µm around each cut, so a plain
`res_generic_po` cell — which draws no whole-unit `npc` box — passes the
curated `licon.enclosed.npc.1` too, and a precision flavour's caps merge
into its whole-unit box. Other families draw no `npc` layer and are
unchanged. The contacted end heads themselves are drawn **2.16 µm**
long along the current-flow axis (issue #5704): `sky130A.tech`'s DRC
demands `extend xpc/a xhrpoly,uhrpoly 2160` — "poly contact extends poly
resistor by < 2.16um" (`licon.1c + li.5`, one violation per short head,
under Magic's default `drc(fast)` style as well as `drc(full)`) — and
2.16 µm is exactly what the foundry's own cells draw
(`res_to_endcont 1.985` + `end_contact_size/2` 0.095 + `poly_surround`
0.08). The generator resolves this from a per-(PDK, flavor) table with no
new request parameter, so a unit's total length grows by
2 × (2.16 − 0.39) = 3.54 µm versus releases before this change; the
recognised body span (and so the extracted `L`/`R`), the 0.19 × 2.0 µm
licon slots and the pad height are unchanged. With that, Magic's `extract
all` + `ext2spice` recognises
the cell as `sky130_fd_pr__res_high_po_<w>` / `res_xhigh_po_<w>`. Magic's
own DRC no longer reports the head-extension rule on these cells —
verified live (2026-11-17, Magic 8.3.683, open_pdks `c6d73a35f524`): the
reproducer cell below reported `licon.1c + li.5` twice per unit before the
change and `No errors found.` after, under both `drc(fast)` and
`drc(full)`, for both flavours; `rpm.1`'s minimum-width report cleared in
the same run (that marker rule is tracked separately by issue #5659). That
head-geometry attribution was measured, not assumed (2026-11-15: Magic
8.3.683, open_pdks sky130A `c6d73a35f524`, klt `0.9.3.dev3+gd5d57daf9a14`):
forcing the marker to a uniform 0.2 µm on all four sides (`spacing_um` <=
0.4) left the `rpm.1` verdict unchanged, while sweeping only the head
length cleared it — `rpm.1` gone from a 1.50 µm head, fully `drc(full)`-clean
from 2.08 µm. (The duplicated `poly.2` reports, “Distance between precision
resistors < 0.21um” and “poly spacing < 0.21um”, were length-specific in
the 2026-11-18 measurements for #6706. With Magic 8.3.683, open_pdks
sky130A `c6d73a35f524`, and klt `0.9.3.dev1789` and `0.9.3.dev1792`,
a `length_um: 9.765` body fired both rules for both `high` and `xhigh`.
The 9.77 and 10.0 µm bodies drew no `poly.2` report. A half-grid regrid
at the odd multiple of 5 nm is an **unverified** explanation. Magic also
printed “Input off lambda grid by 1/2” for the two clear lengths. Only
these three lengths were measured. The finding stays with the odd-5 nm
case below unless another length class reproduces it.) `klt drc --deck sky130` does not check the head rules (see
`docs/cli/drc.md`, "Precision-poly-resistor head rules are not checked"),
so use `klt drc --engine klayout` for the independent check. A reporter also saw Magic
(10 nm input scale) extract a body whose length is an odd multiple of 5 nm
(e.g. `length_um: 9.765`) as a generic `res_high_po` with both terminals
on one net when its left edge sat on the 10 nm grid, and correctly when
shifted by 5 nm; a 9.76 µm body worked at either offset. That is Magic's
input-scale rounding, not something the generator can correct without
changing the requested geometry, so it is documented rather than snapped:
when an independent Magic extraction matters, prefer body lengths that are
multiples of 10 nm or place the cell on a 5 nm offset. (Not reproduced when
re-measured: at the generator's own output placement, 9.76 and 9.765 µm
bodies were both recognised and extracted with the right length; only the
reporter's placement was seen to fail, so this note is as-reported.) On gf180mcu (issue #1550), `"1k"`/`"2k"`/`"3k"` each draw
`SAB` `(49, 0)` plus the `Resistor` high-sheet-rho marker `(62, 0)` over the
`RES_MK` body, and `Pplus` `(31, 0)` over the two contacted heads — never
over the body, which `ppolyf_u_1k`'s (and its `_2k`/`_3k` siblings') own
`requires` set neither needs nor excludes (issue #10214, below). All three
names draw *identical* geometry, since `ppolyf_u_1k`/`_2k`/`_3k` are distinguished
only by which `poly_res` value `klt extract --deck-option poly_res=<1k|2k|3k>`
selects at extraction time (1000/2000/3000 Ω/□ respectively), not by any
drawn layer — so a `res_array` built with `flavor="1k"` (or `"2k"`/`"3k"`)
must be paired with the matching `--deck-option poly_res=` value to extract
as that class rather than the default. sg13g2 exposes all three of its
recognised poly-resistor classes (issue #1451), each drawing that class's own
`requires` set from `klayout_tools.decks.sg13g2.EXTRACTION_DECK.resistors`:

On gf180mcu the `SAB` salicide block is not the body-only marker box (issue
#3000). The PDK runset's `sab.drc` needs it `0.15` µm from every contact
(`SB.4`) and running `0.22` µm past the poly body's long edges (`SB.9`/
`SB.10`). Both the generic and high-sheet native resistor rules increase
these clearances to `0.22` µm from the contact and `0.28` µm across the width
(see below). `SB.13` also needs every `SAB` polygon to be `2` µm² or larger
(issue #9085), and each unit meets that area on the body alone, `length_um` by
`width_um + 2 ×` the side extension. The generator therefore widens the side
extension, per request, to `(2 / length_um − width_um) / 2` µm plus one
`0.005` µm manufacturing-grid step, rounded up to that grid, wherever that
exceeds `0.28` µm; the minimum area itself is read from the deck's
`sab.area.1` rule. At the defaults (`length_um=2.0`, `width_um=0.42`) the
`SAB` of `1k`/`2k`/`3k` is `2.2` µm by `1.01` µm (`2.02` µm²
on the body), `0.295` µm past the body on each side. A longer or wider
body needs less, down to `0.28` µm. The body and `RES_MK` marker keep the
requested `length_um` along the current flow, so `klt extract` still reads
the same `L`. The high-sheet SAB extends a further `0.1` µm into each head.
Folded rows are `0.4` µm apart, so neighbouring rows' `SAB` overlap and merge. Against the PDK's own deck (`klt drc --engine klayout --pdk
gf180mcuD`, open_pdks `f6eeac7d`, KLayout 0.30.12, run 2026-12-06) the default
cell of every flavour (`generic`, `1k`, `2k`, `3k`) reports no `SB.*`
violation at `rows` 1 or 3. That run covers `SB.1`–`SB.16`; the rules with a
say on this cell are `SB.1`/`SB.2` (SAB width and space), `SB.4`,
`SB.9`/`SB.10`, `SB.12` (SAB-to-poly overlap) and `SB.13`. `klt drc --deck
gf180mcu` reports `clean` on the same cells. (Every flavour still reports the
deck's die-level density rules, as any bare cell does.) sky130 output is
unchanged; sg13g2's `SalBlock` follows rules of its own, described under the
sg13g2 flavour table below.

`generic` (`ppolyf_u`) draws `Pplus` over the whole unit, and the runset's
`PRES.*` rules measure the `Pplus`-covered poly (`pres.rb`: `Poly2 & Pplus` that interacts with `SAB` and `RES_MK`), so what `Pplus` covers decides
them. Issue #10168: the default cell failed `PRES.1`, `PRES.5`, `PRES.6` and
`PP.9`, and `PRES.7` was hidden because the heads carried no `Pplus`. It is now
drawn with:

| Rule | Needs | `generic` draws |
| ---- | ----- | --------------- |
| `PRES.1` | resistor poly at least `0.8` µm wide | `width_um` defaults to `0.8` (below) |
| `PRES.5` | `Pplus` `0.3` µm past the resistor poly | `Pplus` `0.3` µm past the whole unit on every side, contacted heads included |
| `PP.9` | `Pplus` `0.18` µm past unsalicided poly | met by the same `Pplus` |
| `PRES.6` | `SAB` `0.28` µm past the poly across the width | `SAB` `0.28` µm past the long edges (more where `SB.13`'s area needs it); along the current flow it still ends where the marked body does, so the heads stay outside it |
| `PRES.7` | contacts `0.22` µm from the `SAB` | heads `0.66` µm long (was `0.52`), contact edge to body `0.22` µm |

`1k`/`2k`/`3k` use the high-sheet `HRES` geometry below and keep the
`0.42` µm default width. Against the PDK's own deck (`klt drc --engine klayout --pdk gf180mcuD`, open_pdks
`f6eeac7d`, KLayout 0.30.12, run 2026-12-21, `--deck-var threads=2`) the
default `generic` cell (width omitted; six units; also at `rows` 3), the folded
`length_um: 10`, `width_um: 0.8`, `num: 4`, `rows: 2`, `dummy: 0` cell report
no `PRES.*`, `PP.9` or `SB.*` violation; the curated deck checks the `PRES.*`
rules itself since issue #11191 and reports none on the same cells (see
[`klt drc`](drc.md)). A `width_um` below `0.8` on `generic` is **not** refused or widened: the unit is
drawn as requested, `warnings[]` names `PRES.1`, and both decks report `PRES.1`
once per unit.

**gf180mcu high-sheet flavours — the native `HRES` stack (issue #10214).**
The `1k`/`2k`/`3k` body above used to carry no `Pplus` at all, and the PDK's
own deck never saw it: `rule_decks/hres.rb` selects a high-sheet resistor
with `poly2_drawn.interacting(pplus).interacting(sab).interacting(res_mk)`,
then `.interacting(resistor)`, and the foundry's own
`draw_ppolyf_u_high_Rs_res` puts Pplus over both contacted heads. With the
selector empty, no `HRES.*` rule evaluated the block and `klt drc --engine
klayout` called a resistor with five real `HRES` violations clean. A unit now
draws the same four enclosures as that foundry cell, turned to this
generator's end-contacted unit:

| Layer | Drawn per unit | Rule |
| ----- | -------------- | ---- |
| `Pplus` `(31, 0)` | over each contacted head, at least `0.18` µm past its poly on the three outward sides and ending exactly at the `RES_MK` edge | `HRES.7`, `HRES.10`, `HRES.12a` |
| `Resistor` `(62, 0)` | around the whole poly bar, heads included, at least `0.4` µm past it on every side | `HRES.4` |
| `SAB` `(49, 0)` | the body, `0.28` µm past its long edges and `0.1` µm into each head | `HRES.9`, `HRES.10` |
| `RES_MK` `(110, 5)` | the body alone: `poly AND NOT pplus AND sab` is exactly the `RES_MK` box | `HRES.12a` |

`HRES.8` wants the SAB `0.22` µm from every contact, so the head is
`0.86` µm long — `0.22 + 2 × 0.32`, the clearance plus the SAB's
`0.1` µm into the head. The generic flavour's head is `0.66` µm. A high-sheet
unit is therefore `0.68` µm longer than its former geometry. The body, `RES_MK` and so the extracted `L` and the `poly_res` class are
unchanged. On each axis, the outward `Pplus` and `Resistor` enclosures use
the larger of the table value and half the gap, including at the array
boundary and on a single unit, with the outer edges rounded outward to the
mask grid. This lets neighbouring masks merge and clears the `0.4` µm
spacing rules for `Pplus` (`PP.2`) and `Resistor` (`HRES.1`).
Against the PDK's own deck (`klt drc
--engine klayout --pdk gf180mcuD`, open_pdks `f6eeac7d`, KLayout 0.30.12,
run 2026-12-21) the 16-unit fold of the issue's reproduction (`width_um: 1`,
`length_um: 80`, `rows: 2`) reports no `HRES.*` marker and nothing but the
die-level density rules; all 16 bodies enter the selector (a copy with each
`RES_MK` body grown `0.1` µm into a head reports `HRES.12a` sixteen times).
`HRES.2` is a `1` µm minimum Poly2 resistor width: below it the native deck
reports every unit, `width_um` is never widened, and the request carries a
`warnings[]` entry saying so. `HRES.3` requires at least `0.4` µm of
space between neighbouring high-sheet Poly2 bars, including dummies. If a
drawn gap falls below the limit, `warnings[]` reports the smallest gap and
the number of HRES.3 markers (issue #10273). The check also measures across
folded rows, where rounding the two facing edges can turn a nominal `0.4` µm
clearance into `0.399` µm. Bars that abut form a single polygon for this check.
The 16-unit fold above has fourteen markers at `spacing_um: 0.395` and none
at `0.4`. The warning leaves the drawn geometry unchanged.
The curated deck checks the same `HRES.*` rules since issue #11185, so it
reports `HRES.2` below `1` µm too (see [`klt drc`](drc.md)). The generator
does not model `HRES.12b`'s `20` µm spacing between `RES_MK` marks larger than
15000 µm².

| `flavor` | sg13g2 device class | Sheet ρ | Masks drawn per unit |
| -------- | ------------------- | ------- | -------------------- |
| `"generic"` (default), or `"rsil"` (issue #5288) | `rsil` | 7 Ω/□ | `EXTBlock` `(111, 0)` + `Res` `(24, 0)` |
| `"rppd"` | `rppd` | 260 Ω/□ | `EXTBlock` + `pSD` `(14, 0)` + `SalBlock` `(28, 0)` |
| `"rhigh"` | `rhigh` | 1360 Ω/□ | `EXTBlock` + `pSD` + `nSD` `(7, 0)` + `SalBlock` |

Those classes' own `excludes` sets keep them mutually unambiguous — `rsil`
excludes `pSD`/`SalBlock`/`nSD` and `rppd` excludes `nSD`, so drawing exactly
one flavour's `requires` set can only ever extract as that flavour. Flavour
names are per-family: requesting a sky130-only name (`"high"`/`"xhigh"`) on
gf180mcu or sg13g2 — or an sg13g2-only name on sky130 — raises a clear error
listing the flavours that family does expose.

The masks do not all sit over the body alone (issue #9799). The PDK's
`sg13g2_maximal.drc` measures each resistor as `GatPoly | PolyRes` — end heads
*and* body — so `EXTBlock`, `pSD` and `nSD` cover the whole unit, heads
included, at no less than `0.18` µm enclosure (`Rsil.e`, `Rppd.b`/`Rppd.d`,
`Rhi.c`/`Rhi.e`, `pSD.n`), with `nSD` identical to `pSD` (`Rhi.b`); adjacent
units' masks abut and merge. `SalBlock` stays on the body, `0.20` µm past its
long edges (`Sal.c`), and each end contact sits *exactly* `0.20` µm from the
`SalBlock` end — `Sal.e` is the minimum and `Rppd.c`/`Rhi.d` the maximum — so
the `rppd`/`rhigh` end heads are `0.56` µm long (the PDK's fixed `0.16` µm
contact plus `0.20` µm either side) rather than `0.42` µm. The body, the
`PolyRes` marker and so the extracted `L`/`R` are unchanged, and `generic`
keeps its `0.42` µm head and only gains the `EXTBlock` enclosure. Against the
PDK's own decks (`klt drc --engine klayout`, IHP-Open-PDK `0.3.0`, KLayout
`0.30.12`, run 2026-12-11) a `4.0` × `1.0` µm stripe of each flavour reports no
violation on the main deck and on `sg13g2_maximal.drc`; before the change the
maximal deck reported `Rsil.e` ×2 (`generic`), `Rppd.b`/`pSD.n` ×4 each and
`Sal.c`/`Sal.e` ×2 each (`rppd`), and `Rhi.c`/`Sal.c`/`Sal.e` ×2 each
(`rhigh`). A `0.5` µm-wide body, a three-unit row, a folded 2 × 2 array with
dummies and `series=true` are clean there too, and `klt drc --deck sg13g2`
stays `clean`. `Rppd.c`/`Rhi.d` only see the contacts once the masks reach the
heads, so the old geometry never exercised them. A cell's `bbox_um` now
includes the mask halo (with the default spacing it starts at `-0.25`, `-0.20`
µm), as for sky130's precision flavours.

SG13CMOS5L supports the same three resistor classes and mask enclosures.
`"generic"` and `"rsil"` both select the silicided resistor with `EXTBlock`
and `RES`. Its 0.42 µm heads center a 0.16 µm square contact 0.13 µm from
`RES`, clearing the 0.12 µm minimum (`Rsil.b`). The `rppd` and `rhigh`
heads are 0.56 µm long, placing the same square cut exactly 0.20 µm from
`SalBlock`. For a single 4.0 × 1.0 µm stripe with no dummies, all three
flavors report zero violations on `sg13cmos5l_maximal.drc` (IHP-Open-PDK
`f7bca326`, KLayout 0.30.12, flat mode).

`metal_level` (issue #1639, default `0`) switches this generator entirely off
the poly-body path above: `1`..`5` on sky130 instead draws that level's
*drawn metal-layer* resistor — `res_generic_m1`..`res_generic_m5`
(`klayout_tools.decks.sky130.EXTRACTION_DECK.resistors`, added by issue
#1621) — with the body on `metN.drawing`, that level's own resistor-ID
marker (`metN.res`), and an end via/landing-pad stack connecting *down* to
the metal level immediately below (`li1` for `met1`; `met1`..`met4` for
`met2`..`met5`) instead of up through a contact to `li1` the way the poly
body's own end pads do — `metN` is already a routing metal, so `R<i>_A`/
`R<i>_B` are reported directly on it rather than on a separate landing
layer. `1`..`2` on sg13g2 (issue #1758) likewise draws `res_metal1`/
`res_metal2` (`klayout_tools.decks.sg13g2.EXTRACTION_DECK.resistors`, added
by issue #1235) — body on `Metal1`/`Metal2`, marker `Metal1.res`/
`Metal2.res` — but lands the opposite direction, *up* through `Via1`/`Via2`
to `Metal2`/`Metal3`: sg13g2 has no `li1`-equivalent metal below `Metal1` (its
`Cont` contact layer lands on poly/active, not on another routing metal), so
"down" isn't available the way it is on sky130. `1`..`4` on gf180mcu (issues
#1731, #8363) likewise draws `rm1`..`rm4`
(`klayout_tools.decks.gf180mcu.EXTRACTION_DECK.resistors`, added by issues
#1640/#8354) — body on `Metal1`..`Metal4`, marker `metal1_res`..`metal4_res`
— landing up through `Via1`..`Via4` to `Metal2`..`Metal5`, for the same
reason as sg13g2: gf180mcu's `Contact` layer lands `Metal1` on poly/active,
not on another routing metal, so there is no metal level below `Metal1`
either.

**`metal_level=4` (`rm4`) is valid on the 5LM stack only** — `gf180mcuC`
(9K) and `gf180mcuD` (11K). On `gf180mcuA` (3LM, no `Metal4` at all) and
`gf180mcuB` (4LM) the request is refused with an error naming the variant and
the 5LM requirement, before any output file is written: on the native 4LM
stack the *same* `Metal4` strip is the top metal and extracts as `tm11k`, not
`rm4` — one six-square strip measured 0.24 Ω as `tm11k` on 4LM/11K and 0.54 Ω
as `rm4` on 5LM (issue #8363) — so that case is not a supported way to draw
`rm4`, and no stack-selection parameter is added (the resolved `pdk.variant`
already says which stack applies). Levels `1`..`3` keep their geometry and
ports on every variant.

gf180mcu's own `tm6k`/`tm9k`/`tm11k`/`tm30k` top-metal thickness family (body
on `Metal5`) is not a level: unlike `rm1`..`rm4`, it is itself
caller-selectable via its own device flavour, which does not fit this
mechanical per-level table without a separate design decision, so `5` still
raises the "not a recognised metal-resistor level" error. `flavor` has no
effect while `metal_level` is non-zero (none of these three families' drawn
metal-resistor classes need an extra requires-mask, unlike the poly flavours
above). No other family exposes a drawn metal-resistor device class today
(nor do sg13g2's own `res_metal3`..`res_topmetal2`, still unrecognised by its
extraction deck, nor gf180mcu's `tm*` family, out of scope above), so a
non-zero `metal_level` on sg13cmos5l, `3`..`5` on sg13g2, or `5` on gf180mcu,
raises a clear error.

Every sky130 level but `met5` (sheet ρ 0.120/0.120/0.047/0.047/0.029 Ω/□ for
`met1`..`met5` respectively — met1/met2 and met3/met4 deliberately share a
sheet ρ) and both sg13g2 levels (sheet ρ 0.110/0.088 Ω/□ for `Metal1`/
`Metal2`) draw DRC-clean with `res_array`'s own generic contact/enclosure/
spacing constants, since sky130's own `mcon`/`via`/`via2`/`via3` and
sg13g2's own `Via1`/`Via2`, plus each family's enclosing metal rules, are all
looser than those constants. `met5` is the one sky130 exception — sky130's
top redistribution metal carries markedly coarser rules than every level
below it (`sky130A_mr.drc`'s `via4.1_a`/`m5.3`/`m5.2`), so a
`metal_level=5` request automatically draws a wider end via (0.8µm), wider
via enclosure (0.31µm), and wider unit-to-unit `spacing_um` (floored to
1.6µm, both within a row and across a `rows` fold, with a `drc_hints.notes`
entry when it widens the request) — every one of these is the generator's
own internal geometry, resolved from the target PDK, never a caller-facing
param. gf180mcu's four levels (`rm1`..`rm4`, sheet ρ 0.09 Ω/□ each) are
a narrower version of the same exception: gf180mcu's `Via1`..`Via4` size
rule (0.26µm, a fixed size) is itself stricter than the generic contact-size
floor (0.22µm), so every level automatically draws a wider end via (0.26µm)
than the generic default — no wider enclosure or spacing is needed at levels
`1`..`3`, so this is their only geometry difference from the generic case.

Level 4 adds one more, because its landing is `Metal5`, the 5LM *top* metal,
whose native `MT.*` rules the curated deck cannot express (it only carries
`metal5`'s generic 0.28µm width/space). On `gf180mcuC`/`gf180mcuD` each
`Metal5` landing is therefore drawn at least **0.75µm in both dimensions**
(the larger of native `MT.1`'s 0.44µm minimum width and the side of a square
meeting `MT.4`'s 0.5625µm² minimum area), the `Metal4` end pad grows with it,
the resistor body keeps the requested `width_um` (including 0.42µm), every pad
edge is drawn on the 0.005µm manufacturing grid (the pad is centred on the body
when the grid allows, otherwise its low edge rounds down — a 0.505µm body gets
a 0.75µm pad from −0.125µm to 0.625µm — so a half step never leaves an edge off
the grid or a pad under `MT.4`'s area). Neighbouring pads and folded rows
keep at least 0.46µm clearance (`MT.2a`). Within a row, `spacing_um` rounds up
to the next grid point when needed. For example, 0.5035µm draws a 0.505µm
gap between units, including dummies. `drc_hints.min_spacing_um` reports the
drawn gap, `drc_hints.notes` records any widening, and
`drc_hints.foreign_clearance_um` reports 0.46µm.

The Metal4 body must retain its requested dimensions on the 0.005µm grid.
An off-grid `length_um` or `width_um` raises an error before writing GDS.
The two pads of one unit also sit exactly `length_um` apart, so a length
below 0.46µm raises an `MT.2a` error. Reported ports sit at the centre of
each pad on `Metal4` and have the pad's drawn width.
The values are shared with `klt gen-compose`'s own top-metal landing floors
(`pdk_top_metal_floors`). Verify a level-4 array against the native
runset (`klt drc --engine klayout --pdk gf180mcuC --deck-var
decks=all,-density`), not the curated deck alone: a standalone cell also
draws native die-density findings, which `decks=all,-density` omits — and
which the report then grades `coverage_unknown` for exactly that reason.
`width_um` is the one exception across every family/level: like
`mos_array`'s `w_um`/`cap_array`'s `plate_w_um`, it is never auto-widened,
so a `met5` request under `met5.width.1`'s own 1.6µm minimum is instead
flagged via `drc_hints.notes`, not silently widened or rejected.

**Below `UNIT_MIN_W_UM`: per-flavour floors for PDK-native narrow primitives
(issue #2407).** `width_um`'s default floor, `0.42` µm (`UNIT_MIN_W_UM`), is the
same generator-wide *structural* constant `mos_array`'s `w_um` uses, and is
about the *contact*, not any target PDK's own poly-width minimum: it is the
narrowest body that keeps a legally-placed end contact (`CONTACT_SIZE_UM`,
`0.22` µm) clear of the poly edge by the generic, deliberately conservative
`ENCLOSURE_MARGIN_UM` (`0.1` µm) on both long edges. Some PDK-native resistor
flavours, though, ship a first-class fixed-width primitive *narrower* than that
generic floor, so applying it unconditionally put a real schematic device out of
`res_array`'s reach. Those exceptions are now declared per family and per
flavour (`_PDK_RES_FLAVOR_MIN_W_UM` in `gen_layer_params.py`, alongside the
`_PDK_RES_FLAVOR_LAYERS` flavour table the same section documents above):

| PDK family | `flavor` | Minimum `width_um` | Why |
| ---------- | -------- | ------------------ | --- |
| `sky130` | `"high"` | `0.35` | `sky130_fd_pr__res_high_po_0p35`, the narrowest of the five discrete fixed widths (0.35/0.69/1.41/2.85/5.73 µm) this class ships — cited by name in `klayout_tools.decks.sky130`'s own `res_high_po` `ResistorDevice.provenance` |
| `sky130` | `"xhigh"` | `0.35` | `sky130_fd_pr__res_xhigh_po_0p35`, the same five fixed widths, likewise cited in that deck's `res_xhigh_po` provenance |
| *everything else* | *any* | `0.42` (`UNIT_MIN_W_UM`) | No fixed-width PDK primitive narrower than the generic structural floor on record — includes sky130's own `"generic"`, every gf180mcu flavour (`"generic"`/`"1k"`/`"2k"`/`"3k"`), and every sg13g2/sg13cmos5l flavour (`"generic"`/`"rppd"`/`"rhigh"`, plus sg13cmos5l's own `"rsil"` alias) |

`0.35` µm is structurally safe under sky130's *real* curated-deck rule even
though it is under the generic margin: the drawn end contact still keeps
`(0.35 - 0.22) / 2 = 0.065` µm of poly enclosure on every side, above
`poly.enclosing.licon.1`'s actual `0.05` µm threshold
(`klayout_tools.decks.sky130`). It is also the width at which the *real*
`sky130.lvs` deck recognises these classes at all — upstream gates each of the
five SKUs on an exact drawn width (`poly_xhigh_0p35` and siblings), verified
against a real `sky130.lvs` in
`tests/test_lvs_native_extraction_cross_check.py`'s
`test_res_xhigh_po_r_matches_native_deck_at_native_width` — so `0.35` µm is the
width a native-deck round-trip actually needs, not merely one this generator now
tolerates. Anything narrower than the resolved
family/flavour's own floor is still rejected outright, with no override — same
as before, and same as `mos_array`'s `w_um` (see its "Below `UNIT_MIN_W_UM`:
dog-bone terminals drawn by hand" note above for the hand-drawn dog-bone escape
hatch that class of device needs instead).

The floor is checked in two stages, because `res_array`'s request-time
`validate()` runs before `--pdk`'s family is resolved (the same "PDK-agnostic"
constraint `guard_ring`'s own validation documents). That early stage can only
compare `width_um` against the *loosest* floor any family declares for the
requested `flavor` — a necessary, not sufficient, pre-check — so a
`flavor: "high"` request clears it at `0.35` µm on any `--pdk`, while
`flavor: "generic"` (no family overrides that name) is still rejected at
`0.42` µm immediately, before any PDK resolution or layout work happens:
`generator 'res_array': params.width_um must be >= 0.42`. The exact,
family-specific floor is then enforced once the family *is* known, in
`_resistor_layer_params`, whose error names the resolved family and flavour
(`params.width_um must be >= <floor> for flavor '<flavor>' on PDK family
'<family>'`). Today that second stage is a belt-and-braces backstop rather
than a path a caller can reach — only sky130 both declares an overridden floor
and exposes the `"high"`/`"xhigh"` flavour names, so requesting them elsewhere
is already rejected by the per-family flavour check — but it is where the
authoritative floor lives, so a second family declaring its own floor for a
shared flavour name would be enforced correctly without touching the early
check.

`metal_level` (drawn-metal-resistor) requests are unaffected — they keep the
original, unconditional `UNIT_MIN_W_UM` floor, since that mode's own per-level
geometry minimums are advisory (flagged via `drc_hints.notes`, not rejected —
see the `met5` discussion above) rather than sourced from this flavour table.

| `params` field | Type   | Default | Description |
| -------------- | ------ | ------- | ----------- |
| `length_um`    | double | `2.0`   | Unit resistor body length (µm). Must be `> 0`. |
| `width_um`     | double | `0.42` (`0.8` on gf180mcu `flavor` `"generic"`) | Unit resistor width (µm). Left out, gf180mcu's `"generic"` draws `0.8`, the runset's `PRES.1` minimum (issue #10168); every other family and flavour draws `0.42`. An explicit value below `0.8` there is still drawn and `warnings[]` names `PRES.1`. Must be `>= 0.42` (the smallest width that fits an end contact enclosed by the generic `ENCLOSURE_MARGIN_UM` -- a generator-side structural floor, not a target PDK's own poly-width minimum), **except** sky130's `flavor` `"high"`/`"xhigh"`, which accept `>= 0.35` to reach those classes' own narrowest PDK-native primitive (issue #2407) — see the per-flavour floor table above. Never auto-widened. |
| `spacing_um`   | double | `0.5`   | Spacing between unit resistors (µm). Must be `>= 0`; below `0.4`um risks violating a target PDK's minimum same-layer spacing rule (flagged via `drc_hints.notes`, not rejected) — floored under `metal_level`'s own minimum on sky130's `met5` (see above). This is an **intra-array pitch**, reported as `drc_hints.min_spacing_um`; the clearance the array needs from foreign geometry is `drc_hints.foreign_clearance_um` (#2638). A `spacing_um` that is not a whole multiple of the layout dbu is rounded **up** to it (issue #9076): the column pitch snaps up so every unit starts on the dbu grid — an on-dbu `length_um` then draws exactly on every unit — and the drawn gap is never narrower than requested; `drc_hints.min_spacing_um` reports the drawn value and `drc_hints.notes` names the widening. |
| `num`          | int    | `4`     | Number of matched unit resistors. Must be `>= 1`. |
| `dummy`        | int    | `1`     | Dummy unit resistors added at each end. Must be `>= 0`. |
| `rows`         | int    | `1`     | Fold the `num` unit resistors into this many parallel rows (boustrophedon order) instead of one long row. Must be `>= 1`. |
| `snap`         | bool   | `true`  | Poly body only: round `length_um` to the nearest multiple of the PDK manufacturing grid (deck `ongrid` rule; ties round up; no snap where the deck declares none) before drawing. The snap is reported in `drc_hints.length_snap` and a `warnings[]` entry. `false` draws verbatim and keeps the advisory #4203 warnings. Metal-level resistors are never snapped (issue #4666). A length that is not a whole multiple of the layout dbu -- after the snap, or drawn verbatim -- is reported in `drc_hints.length_drawn` (issue #9066). |
| `short_length` | string | `"refuse"` | Poly body only, when `snap` is true: what to do when the (snapped) length is below the deck's SAB/implant minimum mask width (gf180mcu). `"refuse"` fails with a `GenError` naming the floor; `"lengthen"` raises the length to the smallest on-grid value `>=` the floor and reports the delta (issue #4666). |
| `series`       | bool   | `false` | Join the `num` units end to end (`R<i>_B` to `R<i+1>_A`) with local-metal jumpers (issue #2997): one logical series resistor. Default `false` is byte-for-byte unchanged. See "Series strings" below. |
| `runs`         | int    | `1`     | Draw **one** continuous serpentine poly body of `runs` parallel runs joined by poly bridges, with a contacted head at each end of the body, instead of straight units (issue #8605). An even number `>= 2`; `1` (default) is the unchanged straight-unit path, byte for byte. `length_um` is then the **total body length** (the netlist `L`), `spacing_um` the requested run-to-run gap. sky130 poly flavours only; requires `num = 1`, `dummy = 0`, `rows = 1`, `series = false`, `metal_level = 0` (`num`/`dummy` default to that when `runs > 1` and they are not set). See "Single-body serpentine" below. |
| `flavor`       | string | `"generic"` | Poly-resistor flavour / recognised device class: `"generic"` (base sheet-rho — `res_generic_po` on sky130, `ppolyf_u` on gf180mcu, `rsil` on sg13g2/sg13cmos5l — also reachable on both as `"rsil"`); on sky130, `"high"` (`res_high_po`) / `"xhigh"` (`res_xhigh_po`); on gf180mcu, `"1k"` / `"2k"` / `"3k"` (`ppolyf_u_1k`/`_2k`/`_3k`, 1000/2000/3000 Ω/□ — pair with `klt extract --deck-option poly_res=<value>`); on sg13g2/sg13cmos5l, `"rppd"` (260 Ω/□) / `"rhigh"` (1360 Ω/□). Must be a flavour the resolved PDK family exposes. Ignored when `metal_level` is non-zero. |
| `metal_level`  | int    | `0`     | Draw a metal-layer resistor body instead of poly: `0` (default) draws the original poly-body resistor selected by `flavor`; `1`..`5` on sky130 draws that level's `res_generic_mN` device (`met1`..`met5`) instead (issue #1639); `1`..`2` on sg13g2 draws `res_metal1`/`res_metal2` (`Metal1`/`Metal2`) instead (issue #1758); `1`..`4` on gf180mcu draws `rm1`..`rm4` (`Metal1`..`Metal4`) instead (issues #1731, #8363) — level `4` (`rm4`, landing on `Metal5`) is valid on the 5LM variants `gf180mcuC`/`gf180mcuD` only and is refused on `gf180mcuA`/`gf180mcuB` before any output is written (on 4LM the same `Metal4` strip extracts as `tm11k`). Must be between `0` and `5`; a level a resolved PDK family does not expose (every non-zero value on sg13cmos5l, `3`..`5` on sg13g2, or `5` on gf180mcu, today) raises a clear error. |

### `cap_array` (MiM capacitor array, issue #1117)

A row of `num` matched unit MiM (Metal-Insulator-Metal) capacitor cells (or,
for a `connect: "parallel"` bank, a `sites` grid of them), each
a top-plate-metal-over-bottom-plate-metal stack (sky130's `capm` top-plate
mark over a `met3` bottom-plate conductor; sg13g2's `MIM` top-plate mark over
a `Metal5` bottom-plate conductor, issue #1455; gf180mcu's `FuseTop` top
plate over a `Metal4` bottom plate, issue #1555) with a top-plate via and
local-metal landing pad (sky130's `via3`/`met4`; sg13g2's `Vmim`/`TopMetal1`;
gf180mcu's `Via4`/`Metal5`),
plus a same-layer escape stub and second landing pad (issue #1494) reaching
past the unit cell's own bounding box — the capacitor sibling of `res_array`,
drawing the *same* layer/datatype numbers each family's own curated
`EXTRACTION_DECK.capacitors[0]` entry declares
(`klayout_tools.decks.sky130`'s `sky130_fd_pr__model__cap_mim`;
`klayout_tools.decks.sg13g2`'s `cap_cmim`; `klayout_tools.decks.gf180mcu`'s
`cap_mim_2f0_m4m5_noshield`), never a second, private layer map.
Each unit gets two ports: `C<i>_BOT` on the bottom-plate conductor, inset
half the bottom plate's left margin in from its left edge (`margin / 2`:
0.25 µm on sky130, 0.30 µm on sg13g2, 0.53 µm on gf180mcu — so a via-drop
landing pad centred on the port, half-width 0.245 µm / 0.21 µm / 0.21 µm,
stays inside the plate; on the edge itself half of it hung outside, which
the PDK's own `sky130A.lydrc` reports as `m3.3ab`, #8616), and `C<i>_TOP`
on the escape pad, due north of the unit cell
and clear of the bottom plate's own footprint — unlike the via/landing-pad
centre directly over the bottom plate, a via stack landed at `C<i>_TOP`
(following the family's own metal/via stack) does not touch, let alone
merge with, the bottom plate's layer/net. `direction_deg` for `C<i>_TOP` is
therefore a real, geometrically-derived `90` (due north), not a placeholder.
The escape pad's near edge sits 1.0 µm above the bottom plate's top edge on
sky130 (0.5 µm on the other families), so a via ladder landed on `C<i>_TOP`
keeps its `met3` pad more than 1.2 µm from the bottom plate the PDK's own
`sky130A_mr.drc` derives — its `capm.2b_a`, which the curated deck does not
model (#8914); `connect: "parallel"`'s `C_TOP` and `stack: 2`'s `C_MID` use
the same clearance.
(A family with plates but no top-plate-via-metal layer — not exercised by
any currently-supported family — falls back to the old, unroutable interior
centre with a fixed `direction_deg` and a `drc_hints.notes` warning, mirroring
`mos_array`'s interior gate-contact port.) `device_count` is `num`.
`drc_hints.matched_group_id` is `"cap_array:<num>"`.

Both ports are therefore reported on the MiM stack's **own** metal levels —
the bottom-plate conductor for `C<i>_BOT` and the top-plate landing metal for
`C<i>_TOP` — not on the base routing metal every other analog generator in
this family reports its terminals on. Landing either terminal on another
routing level takes no extra generator parameter and no hand-built riser: see
"Landing a terminal on another routing level" below.

`sky130`, `sg13g2` and `gf180mcu` are supported; requesting `cap_array` for
any other PDK family raises a clear application error (exit code `1`) rather
than silently drawing sky130's layer numbers onto the wrong stack. On
sg13g2, `TopMetal1`'s own coarse minimum-width DRC rule (1.64µm, vs.
sky130's `met4` at 0.3µm) widens the drawn escape pad (and its reported
`C<i>_TOP` port width) past the generic default for that family only, and the
top plate takes a grid of cuts (next section) — sky130 geometry is
byte-for-byte unchanged.

<a id="sg13g2-cmim-top-contact"></a>

**sg13g2 `cmim` top contact (issue #11782).** Each unit's top plate is
contacted the way IHP-Open-PDK v0.3.0's own `cmim` PCell
(`sg13g2_pycell_lib/ihp/cmim_code.py`) draws it, rather than through one
small cut. The geometry is authored in `klt`, so it needs neither the PDK's
Python nor the `cni` shim. It is the default, with no parameter to set.

- **Cuts:** 0.42µm square `Vmim` (129/0) cuts at 1.26µm pitch in both axes.
  Along a plate side `L` there are `floor((L + 0.12) / 1.26)` of them, centred
  with at least 0.36µm of `MIM` around the outer ones (the centring offset is
  floored to the 0.005µm grid, as the PCell does).
- **Cover:** one `TopMetal1` (126/0) rectangle enclosing the outer cuts by
  0.42µm, joined to the north escape stub and pad. A 7 × 6µm plate gets
  5 × 4 = 20 cuts under a 6.30 × 5.04µm cover.
- **Spacing:** the cover can overhang the `MIM` plate by up to 0.06µm a side
  (0.25µm when widened, below). Where that would put neighbouring units'
  `TopMetal1` closer than 1.64µm (`TM1.b`), `spacing_um` is widened and a
  `drc_hints.notes` entry says so. This does not happen for the default
  5 × 5µm plate or for 7 × 6µm.

| Unit plate side | What is drawn along that axis |
| --------------- | ----------------------------- |
| `>= 2.40µm` | two or more cuts; the cover is the PCell's own size |
| `1.14µm` to `< 2.40µm` | one cut; the PCell's 1.26µm cover would break `TopMetal1`'s 1.64µm minimum width (`TM1.a`), so the cover is widened to 1.64µm about the cut |
| `< 1.14µm` (either side) | the reference array cannot fit (1.14µm is also the PDK's `MIM.a` minimum plate width): the whole unit keeps one centred 0.22µm cut under a 1.64µm pad, and `warnings` says it is not a foundry-legal contact |

The curated `sg13g2` DRC deck has no rule that reads `Vmim`, so `klt drc`
does not check the cuts themselves; `tests/test_gen_cap_contact.py` measures
them from the written GDS.

**gf180mcu (issue #1555 — the follow-on #1117 deferred).** This family's MiM
stack needs three things beyond the four plate/via layer roles, all of them
per-family data in `gen.py`'s own tables rather than special-cased geometry
code — and every one of them is a hard DRC or device-recognition
requirement, not a style choice:

- **Recognition masks.** `cap_mim_2f0_m4m5_noshield` declares
  `top_plate_requires=(CAP_MK, MIM_L_MK)`, which `klt extract` applies as a
  mandatory AND, so the generator draws both masks exactly coincident with
  the drawn `FuseTop` plate (`_PDK_CAP_TOP_PLATE_REQUIRES`). Without them the
  drawn stack is geometrically plausible but extracts as **zero** capacitors.
- **The oversized "virtual bottom plate."** The DRM derives this family's
  bottom plate as `FuseTop.sized(1.06µm) & Metal4.interacting(FuseTop)` (per
  `CapacitorDevice.bottom_plate_oversize_um`), and requires `Metal4` to
  overlap `FuseTop` by at least 0.6µm (`mim.enclosing.fusetop.1`, MIMTM.3) —
  more than the generic 0.5µm bottom-plate margin draws. The generator draws
  `Metal4` at the full 1.06µm oversize, so the drawn shape *is* the derived
  virtual plate, and each extracted unit's `area_um2`/`c_f` matches its
  geometric top-plate area exactly.
- **Two coarser floors.** `Via4`'s own minimum size (0.26µm,
  `via4.width.1`) exceeds the generic contact size (0.22µm), and adjacent
  virtual bottom plates must stay 1.2µm apart (`mim.space.1`, MIMTM.1) —
  far more than this generator's 0.5µm default `spacing_um`. A `spacing_um`
  below that floor is **widened** to it rather than rejected: the effective
  value is what `drc_hints.min_spacing_um` reports, alongside a
  `drc_hints.notes` entry naming the widening. Both floors live in
  `_PDK_CAP_GEOMETRY_MIN_UM` and apply as `max(generic, floor)`, so no other
  family's geometry moves.

`cap_array`'s default output on this family is DRC-clean against `klt drc
--deck gf180mcu` and round-trips through `klt extract --deck gf180mcu` to the
`"cap_mim_2f0_m4m5_noshield"` device class (pair with `--deck-option
mim_cap=cap_mim_1f0_m4m5_noshield`/`...1f5...`, issue #1151, to read the same
drawn geometry at one of the PDK's other two MiM densities).

Neither `rows` folding (`res_array`'s own boustrophedon fold, issue #415) nor
`dummy` padding elements are implemented yet — both are natural `res_array`-
parity follow-ups, not correctness gaps for a first `cap_array` `num`-only
generator (two-dimensional placement exists for `connect: "parallel"` banks
only, through `sites` on sky130 and gf180mcuD, below). There is also no `flavor`
param (`res_array`'s own #463) — sky130's second MiM stack (`capm2`/`met4`) is
drawn alone with `level: 2` or over the first with `stack: 2`, both below,
and sg13g2's RF variant (`rfcmim`) is out of this generator's initial scope;
otherwise every family's drawn output classifies as its base flavour
(`sky130_fd_pr__model__cap_mim`/`cap_cmim`/`cap_mim_2f0_m4m5_noshield`), never
the RF variant.
gf180mcu's own three MiM *densities* need no `flavor` param at all — all
three are the identical drawn geometry, selected at extraction time with
`klt extract --deck-option mim_cap=…` (issue #1151).

| `params` field | Type   | Default | Description |
| -------------- | ------ | ------- | ----------- |
| `plate_w_um`   | double | `5.0`   | Unit top-plate width (µm). Minimum 0.42 µm, 1.06 µm for the gf180mcuD parallel bank, or 1.2 µm with `level: 2`. On sg13g2 the `cmim` contact array needs 1.14 µm ([above](#sg13g2-cmim-top-contact)). |
| `plate_h_um`   | double | `5.0`   | Unit top-plate height (µm). Minimum 0.42 µm, 1.06 µm for the gf180mcuD parallel bank, or 1.2 µm with `level: 2`. On sg13g2 the `cmim` contact array needs 1.14 µm ([above](#sg13g2-cmim-top-contact)). |
| `spacing_um`   | double | `0.5`   | Spacing between unit capacitors (µm). Must be `>= 0`; below `0.4`um risks violating a target PDK's minimum same-layer spacing rule (flagged via `drc_hints.notes`, not rejected). On a family with its own MiM-capacitor spacing rule (gf180mcu's `mim.space.1`, 1.2µm) a smaller value is widened to that rule instead — see the gf180mcu note above. On sg13g2 it is widened when the top-contact covers would break `TM1.b` ([above](#sg13g2-cmim-top-contact)). Independent `level: 2` units are widened to 1.2 µm (see `level: 2` below). The gf180mcuD parallel bank needs at least 1.34 µm for its Metal5 routing. `drc_hints.min_spacing_um` always reports the spacing actually drawn. This is an **intra-array pitch**: a deliberately wide value (to open a span for other blocks to sit between the units) is not a keep-out radius around the array — `drc_hints.foreign_clearance_um` reports that separately (#2638). |
| `num`          | int    | `4`     | Number of matched unit capacitors. Must be `>= 1`. With `sites` (gf180mcuD bank below, #8882) it defaults to the number of sites, and an explicit value must equal that count. |
| `connect`      | string | `"independent"` | `"independent"` draws `num` separate capacitors (the output described above, unchanged). `"parallel"` draws one capacitor of `num × C_unit` — see below (#3022). |
| `stack` | int | `1` | `1` draws one MiM level (unchanged). `2` (sky130 only, requires `connect: "parallel"`) stacks the `capm2`/met4 level over the `capm`/met3 one — see below (#3332). Other values and other families are rejected with a `GenError`. |
| `level` | int | `1` | Which MiM level is drawn. `1` is the PDK's base MiM (unchanged). `2` (sky130 only) draws the upper `capm2`/met4 level alone — see below (#11775). Rejected with a `GenError`: other values, `2` on another PDK family, or `level` given together with `stack: 2` (an explicit `1` included). |
| `top_via_pitch_um` | double | `0.0` | `connect: "parallel"` only: pitch (µm) of the top-plate via grid over each unit. `0.0` uses the PDK default. The default and minimum pitch are 0.44 µm on sky130 (1.6 µm with `level: 2`) and 0.76 µm on gf180mcuD. |
| `sites` | array\<array\<int\\>\\> | `[]` | `connect: "parallel"` with `stack: 1`, on sky130 (#11775) and on PDK variant `gf180mcuD` (#8882): the units' grid positions as `[column, row]` pairs of non-negative integers, one unit per site at a pitch of the unit's bottom-plate extent plus the effective spacing on each axis. The bounding grid can contain up to 4,096 positions including vacancies. `[]` (the default) places `num` units in a row. Rejected with a `GenError`: a malformed or negative pair, a duplicate site, a `num` that disagrees with the site count, or `sites` with `connect: "independent"`, with `stack: 2`, or on any other PDK. |

#### Landing a terminal on another routing level (#5556)

Both terminals sit on the MiM stack's **own** metal levels, one level apart,
while every sibling analog generator (`mos_array`, `diff_pair`, `res_array`,
`guard_ring`) reports its terminals on the base routing metal (sky130 li1
`67/20`, or poly `66/20` for a gate contact). Per family:

| family | `C<i>_BOT` — bottom-plate conductor | `C<i>_TOP` — top-plate landing metal |
| ------ | ----------------------------------- | ------------------------------------ |
| `sky130` | met3 `70/20` | met4 `71/20` |
| `gf180mcu` | Metal4 `46/0` | Metal5 `81/0` |
| `sg13g2` | Metal5 `67/0` | TopMetal1 `126/0` |

(On sky130, `level: 2` moves both up one: met4 `71/20` for `C<i>_BOT` and met5
`72/20` for `C<i>_TOP`. `connect: "parallel"` reports the same two levels as `C_BOT`/`C_TOP`;
`stack: 2` reports met5 `72/20` for `C_OUTER` and met4 `71/20` for `C_MID`.
The gf180mcuD separate-plate bank reports Metal5 `81/0` for **both**
`C_BOT` and `C_TOP` — see "gf180mcuD: separate-plate bank and `sites`"
below, #8882.)

**The supported way to land either terminal on another routing level is a
[`klt gen-compose`](gen-compose.md) `connectivity[]` net** — not a hand-built
riser in the caller's own geometry, and not a `cap_array` parameter (there is
none, deliberately: it would be a second implementation of a via stack this
repo already draws). Every level in the table above is a member of its
family's own `ExtractionDeck.metals` stack — the stack (paired with its
`.vias`) that `gen-compose`'s via ladder walks — so a backbone on a declared
`routing.layer_role` reaches the terminal by dropping the **full** ladder at
the pin's own composed-frame position: one via per hop, plus a landing pad on
every level in between, each pad sized against the resolved family's own DRC
deck (including the met3/met4 minimum-**area** rules, which bind well before
minimum width at these sizes). See [`gen-compose.md` § "Multi-level via-drop
(#1567)"](gen-compose.md#multi-level-via-drop-1567) for the ladder's own
contract, and § "Via-drop routing (metal2/via, #454)" for how a single hop is
drawn and sized.

A minimal sky130A request landing `C0_TOP` (met4) on an li1-level
transistor terminal. Both reports are `klt gen`'s **JSON** response, written
next to the request file (a relative `generator_report` path resolves against
the request's own directory):

```sh
klt gen cap_array --pdk sky130A -o caps.gds --format json \
  --params '{"num":1,"plate_w_um":7.07,"plate_h_um":7.07}' > caps.json
klt gen mos_array --pdk sky130A -o mos.gds --format json > mos.json
```

```json
{
  "pdk": { "variant": "sky130A" },
  "blocks": [
    { "id": "mos", "generator_report": "mos.json" },
    { "id": "caps", "generator_report": "caps.json" }
  ],
  "placement": {
    "strategy": "explicit",
    "order": ["mos", "caps"],
    "origins_um": {
      "mos": { "x": 0.0, "y": 0.0 },
      "caps": { "x": 10.0, "y": 0.0 }
    }
  },
  "connectivity": [
    {
      "net": "CTERM",
      "pins": [
        { "block": "mos", "port": "U0_D" },
        { "block": "caps", "port": "C0_TOP" }
      ]
    }
  ],
  "routing": { "layer_role": "metal", "width_um": 0.42 },
  "options": { "cell_name": "cap_tap", "output": "cap_tap.gds" }
}
```

`CTERM` comes back `status: "routed"` with `landed_on_block: true`, and the
composed top cell carries the whole li1→met4 ladder it drew — a via cut on
each of mcon `67/44`, via `68/44`, via2 `69/44` and via3 `70/44`, with a
landing pad on li1, met1, met2, met3 and met4. `klt drc --deck sky130` on the output reports
`violation_count: 0`, and `klt extract --deck sky130` returns the transistor's
drain and the `sky130_fd_pr__model__cap_mim` device's top plate as **one**
node, named `CTERM` — the connection is electrical, not just a clean stream
(a riser that misses the plate passes DRC and shows up only as an extra
dangling node in the extracted netlist). Naming `C0_BOT` (met3) instead does
the same with one hop fewer, landing on the capacitor's bottom plate and
leaving the top plate its own distinct node — the met3 landing pad sits
wholly inside the plate, since `C0_BOT` is inset `margin / 2` from its
edge (#8616). Both directions are pinned by
`test_compose_lands_cap_array_terminal_on_li1_via_ladder` in
`tests/test_gen_compose_cap_ladder.py`. Each identical landing-pad box is
inserted once per composed cell, however many ladder hops or legs share it
(#8616): the intermediate level two neighbouring hops both land is one
shape, not two, and a pin several legs land on carries one pad, not one
per leg.

**Verified end to end on sky130 only.** `gf180mcu`'s and `sg13g2`'s terminal
levels are members of their own decks' `metals` stacks too, so the same
resolution applies there by construction — but neither family's ladder onto a
MiM terminal is covered by a test, and neither has been checked for
DRC-cleanliness or extracted connectivity on those upper levels. Treat a
non-sky130 composition as unproven until it is.

**Mind the terminal's declared direction when placing the neighbour.**
`C<i>_BOT` faces `180` (due west, from just inside the bottom plate's left
edge) and `C<i>_TOP` faces `90` (due north, off the escape pad), so the neighbour has
to sit on the faced side with a channel wide enough for the backbone's
midpoint jog — hence `"explicit"` placement at a 10µm gap, rather than
a tight `"row"`. Crowding the capacitor instead gets the net rejected for
routing *topology* (approaching a pin from behind, threading the neighbour's
own drawn metal), which is a placement problem and not a layer-stack one; see
[`gen-compose.md`](gen-compose.md) § "Known limitations" and
[`layout-plan-execute.md`](layout-plan-execute.md)'s mixed-device routing
note.

#### `connect: "parallel"` — one capacitor from many units (#3022)

Draws a single shared bottom plate under all `num` units, keeps each unit's
own top plate, puts a grid of top-plate vias (`top_via_pitch_um`) over every
top plate, and straps them all with one top-plate-metal rectangle that also
runs a stub north to a landing pad clear of the bottom plate. The report then
has:

- **two ports**, `C_BOT` (the shared bottom plate, inset `margin / 2` from
  its left edge like `C<i>_BOT`) and `C_TOP` (the escape pad) instead of
  `C<i>_BOT`/`C<i>_TOP` per unit;
- `device_count: 1`; `drc_hints.matched_group_id` is still `cap_array:<num>`;
- an `expected` object: `capacitance_f` = `num × (area_cap · W · H +
  perim_cap · 2 · (W + H))` from the extraction deck's `CapacitorDevice`
  (`unit_capacitance_f`, `device_class`, `area_cap_f_um2`, `perim_cap_f_um`
  alongside). Absent in `"independent"` mode.

Verified on **sky130**: `klt drc --deck sky130` reports 0 violations and
`klt extract` returns `num` `sky130_fd_pr__model__cap_mim` devices (one per top
plate) all across the same two nets, whose `c_f` sum to `expected.capacitance_f`
(`klt lvs` with `options.combine_devices` folds them into one). On sky130 a
request is rejected with a `GenError` when `plate_w_um`/`plate_h_um` is outside
the characterised 2–30 µm unit range. `gf180mcuD` draws the separate-plate bank
of the next section instead of a shared plate; every other PDK is rejected. A
stacked two-level MiM is the separate `stack: 2` option below.

On **sky130**, `sites` places the units in two dimensions (#11775), at either
`level`. A 2 × 2 bank has four times the unit capacitance:

```sh
klt gen cap_array --pdk sky130A \
  --params '{"connect":"parallel","sites":[[0,0],[1,0],[0,1],[1,1]]}' -o bank.gds
```

The shared bottom plate spans the grid's bounding box and one top-plate-metal
rectangle spans every via grid, so the report keeps the same two ports: `C_BOT`
on the plate's west edge and `C_TOP` north of the bank. A position left vacant
inside the grid holds no unit but is still covered by the bottom plate (and, between
units, by the top metal), so it is noted in `drc_hints.notes` and is not listed
in `navigable_regions`. The top metal also crosses the gaps between units over
the bottom plate: a small parasitic between the same two nets, not included in
`expected`. `sites` with `stack: 2` is rejected.

#### `level: 2` — the upper MiM level alone (#11775)

On sky130, `level: 2` draws the upper MiM capacitor without the lower one:
`capm2` `97/44` over a `met4` bottom plate, `via4` and `met5`, with no `capm`
or `met3` shapes. `klt extract` reports
`sky130_fd_pr__model__cap_mim_m4` devices only, and `expected` (parallel mode)
is computed from that device. Both `connect` modes and `sites` work as on
level 1, with each terminal one metal level up (bottom met4, top met5). The
differences follow from the upper level's coarser rules:

- the `via4` is a fixed 0.8 µm cut, so each plate side must be at least 1.2 µm
  (`cap2m.4`), the landing metal is at least 1.6 µm wide, and the parallel
  via grid's default and minimum pitch is 1.6 µm;
- `independent` units have one met4 bottom plate each, which the PDK's
  `cap2m.2b_a` requires to be 1.2 µm apart. A smaller `spacing_um` (the
  default included) is widened to 1.2 µm and noted. A parallel bank shares one
  plate and is not widened;
- `drc_hints.foreign_clearance_um` is 1.6 µm, `met5`'s own spacing rule.

`cap2m.2b_a` is not in the curated `klt drc --deck sky130` deck; a clean
curated run alone does not show it is met in geometry drawn around this block.

#### gf180mcuD: separate-plate bank and `sites` (#8882)

On PDK variant `gf180mcuD`, `connect: "parallel"` does **not** share a bottom
plate. The GF180 DRM caps one connected MiM bottom plate at 10,000 µm²
(MIMTM.8b / MIMTM.11) and forbids `Via3` on it (MIMTM.10), so seven 40 × 40 µm
units — 11,200 µm² of `FuseTop` — could neither share one `Metal4` plate nor
land it from below. The bank keeps the independent layout's per-unit stack
(`Metal4` plate at the 1.06 µm virtual-bottom-plate oversize, `FuseTop` under
both recognition masks, the `Via4` grid over `FuseTop`) and ties the units on
`Metal5`:

- **`C_TOP`**: a `Metal5` strap over each top-contact grid and the plate's
  exposed `Metal4` ring north of it, running into a trunk in the corridor
  above its row. Every `C_TOP` trunk runs west to the `C_TOP` landing pad at
  the bank's north-west corner, through a west-side bus when the bank has more
  than one row.
- **`C_BOT`**: a `Metal5` tab inside each plate's south ring — the `Metal4`
  between the `FuseTop` edge and the plate edge — carrying one `Via4` up from
  the plate, dropping into a trunk in the corridor below its row. Every
  `C_BOT` trunk runs east to the `C_BOT` landing pad at the south-east corner,
  through an east-side bus.

The two networks never cross, and the trunks and buses stay in the corridors
between site rows and outside the site columns. Two requests, a row and an L
that leaves the upper-right site vacant:

```sh
klt gen cap_array --pdk gf180mcuD \
  --params '{"num":3,"connect":"parallel","plate_w_um":40,"plate_h_um":40,"spacing_um":1.2}' -o row.gds
klt gen cap_array --pdk gf180mcuD \
  --params '{"num":3,"connect":"parallel","plate_w_um":40,"plate_h_um":40,"spacing_um":1.2,"sites":[[0,0],[1,0],[0,1]]}' -o shaped.gds
```

The report has:

- exactly **two ports**, `C_BOT` (south-east, facing `270`) and `C_TOP`
  (north-west, facing `90`), both on `Metal5` `81/0` at 1.0 × 1.0 µm landing
  pads (as wide as the trunks once `spacing_um` reaches 2.46 µm). A parent
  contacts the whole bank once per terminal: extraction with a `Metal5` pin
  label (`81/10`) on each pad names every unit's two terminals. A
  `gen-compose` via ladder onto these pads is unverified (see "Landing a
  terminal on another routing level" above);
- `device_count: 1`, `drc_hints.matched_group_id` `cap_array:<num>` and the
  same `expected` object as the shared-plate bank;
- one `navigable_regions` rectangle per site left vacant inside the site grid
  — its unit footprint, which carries no bank geometry.

The site pitch is the unit's bottom-plate extent plus the effective spacing on
each axis. The effective spacing is the greater of `spacing_um` and 1.34 µm,
rounded up to the 0.005 µm manufacturing grid. Add it to `plate_w_um + 2 ×
1.06 µm` for the column pitch and to `plate_h_um + 2 × 1.06 µm` for the row
pitch. The bottom plate at `[column, row]` starts at
`((column − min column) × pitch_x, (row − min row) × pitch_y)`. Both examples
above have a 43.46 µm pitch and a 42.12 × 42.12 µm unit footprint. With
explicit sites, the bounding rectangle from the lowest to highest row and
column may contain up to 4,096 positions, counting occupied and vacant sites.
The generator checks this limit before drawing.

At minimum spacing, two 0.44 µm Metal5 trunks fit between rows with 0.46 µm
clearance (MT.1 and MT.2a). Each trunk or bus is half of
`effective spacing − 0.46 µm`, rounded down to 0.01 µm and capped at 2.0 µm.
The bottom-contact tab keeps the same clearance from the top strap.

The default and minimum top-via pitch is 0.76 µm. Each 0.26 µm cut has at
least 0.50 µm to its neighbor (MIMTM.9) and 0.40 µm of FuseTop enclosure
(MIMTM.4). The single bottom-contact cut sits 0.40 µm from both the Metal4
edge and FuseTop (MIMTM.2 and MIMTM.5). Both plate dimensions and an explicit
via pitch must lie on the 0.005 µm grid. Each FuseTop side must accommodate
one enclosed cut (1.06 µm), its area must be at least 25 µm² (MIMTM.8a), and
each Metal4 plate must fit within 10,000 µm².

On the row, L, seven-unit row, and a 5 × 5 µm unit, the GF180D native
KLayout checks for `decks=mim_b,metaltop,via4` reported zero violations
(open_pdks `f6eeac7d`, 25 rule categories). The curated extraction regression
labels the two Metal5 ports, checks that three equal devices share those nets,
and removes one bottom contact to verify that the affected unit disconnects.

#### `stack: 2` — stacked two-level MiM (#3332)

With `connect: "parallel"`, `stack: 2` draws sky130's two MiM levels over the
same footprint: met3 / `capm` / met4 / `capm2` / met5. met4 is the shared
**middle** plate (the `capm` level's via3 landing metal and the `capm2` level's
bottom plate), so "parallel" means the two **outer** plates (met3 and met5) are
tied together — by a met3 tab, via3, met4 pad, via4 and met5 pad stacked south
of the bank, clear of the capacitor footprint — and met4 is the other terminal.
The report has:

- **two ports**: `C_OUTER` (the met5 pad, facing south) and `C_MID` (the met4
  escape pad, facing north);
- `device_count: 2` (one per MiM level; `klt extract` returns `num` devices of
  each of `sky130_fd_pr__model__cap_mim` and `..._cap_mim_m4`, all across the
  same two nets);
- `expected.capacitance_f` = both levels summed (≈ 2× one level), with a
  per-level `levels` list.

The `capm2` via4 grid is fixed at the 0.8 µm cut on a 1.6 µm pitch
(`top_via_pitch_um` applies to the via3 grid only). Verified on sky130 only:
`klt drc --deck sky130` reports 0 violations at 2–30 µm units.

### `guard_ring` (family 3: substrate/well tap ring)

A tap ring (drawn as a single unbroken outer-box-minus-inner-box polygon, so
there is no same-layer spacing violation between "segments") with
`contacts_per_side` contacts evenly spaced along each side and a
local-metal ring on top, optionally enclosed by a well tie (`add_well`) on
PDK families whose curated deck checks a well layer (gf180mcu's `Nwell`
`(21, 0)`; sky130's `nwell.drawing` `(64, 20)`, matching
`klayout_tools.decks.sky130.EXTRACTION_DECK.nwell`; sg13g2's `NWell.drawing`
`(31, 0)`, matching `klayout_tools.decks.sg13g2.EXTRACTION_DECK.nwell`).
Every currently supported family draws the well tie by default — sky130's
and sg13g2's curated *DRC* decks both happen to check no rule against that
layer (so drawing it there never affects DRC status), which is different
from "the layer doesn't exist"; a family with neither a well layer nor a
well rule would still get the documented no-op, reported via
`drc_hints.notes`. The tap ring itself is drawn on the target PDK's own
`active` layer (gf180mcu's `Comp`, sg13g2's `Activ.drawing`) on the two
families with no separate, dedicated tap mask; sky130 has one (`tap.drawing`)
and uses it instead. Four ports —
`TAP_N`/`TAP_S`/`TAP_E`/`TAP_W` — sit at the midpoint of each ring side.
`device_count` is the number of tap contacts actually drawn
(`2 * (contacts_ns + contacts_ew)`, less any the ring opening below clipped
away, where `contacts_ns`/`contacts_ew` are `contacts_per_side_ns`/
`contacts_per_side_ew` when set, else `contacts_per_side` — see below).
**`drc_hints.matched_group_id` is always `null`** — a guard ring has no
matching concept (it is excluded from the matched-device generators: 1, 2,
and 4).

| `params` field          | Type   | Default | Description |
| ------------------------ | ------ | ------- | ----------- |
| `inner_width_um`         | double | `3.0`   | Width of the protected inner area (µm). Must be `> 0`. |
| `inner_height_um`        | double | `3.0`   | Height of the protected inner area (µm). Must be `> 0`. |
| `ring_width_um`          | double | `0.42`  | Tap ring thickness (µm). Must be `>= 0.42`. |
| `contacts_per_side`      | int    | `4`     | Tap contacts evenly spaced along each ring side, applied uniformly to all four sides unless overridden per-axis below. Must be `>= 1`. |
| `contacts_per_side_ns`   | int    | `0`     | Tap contacts on the N/S (top/bottom) sides, spaced along `inner_width_um`. `0` (the default) inherits `contacts_per_side`. Must be `>= 0`. |
| `contacts_per_side_ew`   | int    | `0`     | Tap contacts on the E/W (left/right) sides, spaced along `inner_height_um`. `0` (the default) inherits `contacts_per_side`. Must be `>= 0`. |
| `ring_gap_side`          | string | `""`    | Cut one routing opening through the ring on this side: `""` (a closed ring), `"N"`, `"S"`, `"E"` or `"W"`. See "Ring routing openings" below. |
| `ring_gap_um`            | double | `0.0`   | Length of the opening along its side (µm). With `ring_gap_side` set, the standalone GF180MCU minimum is `0.72` µm and the minimum on other families is `0.40` µm. Must be `0` for a closed ring. |
| `ring_gap_offset_um`     | double | `0.0`   | Slide the opening off its side's midpoint (µm): `+x` on `"N"`/`"S"`, `+y` on `"E"`/`"W"`. The opening must stay inside the side's straight run. |
| `add_well`               | bool   | `true`  | Enclose the ring in a well tie when the resolved PDK family checks one. |
| `voltage_flavor`         | string | `""`    | Optional device-class marker drawn over the ring's well tie (issue #6025), same names as `mos_array`'s (`"hvi"`/`"lvt"`/`"native"`/`"nvt"` on `sky130`, `"medium_voltage"` on `gf180mcu`, `"hv"` on `ihp-sg13g2`/`ihp-sg13cmos5l`) — so a ring abutting a flavour-marked device keeps sky130's `nwell.enclosed.hvi.1` satisfied. An unrecognised name on a family with a voltage-flavour table raises an error (exit 1) listing the accepted names; needs `add_well` on a family that checks a well (when there is no well to mark, or a family has no voltage-flavour table, nothing is drawn and `drc_hints.notes` explains why). Echoed as `drc_hints.voltage_flavor`/`voltage_flavor_mark_present`. `""` leaves the output unchanged. |

For each axis, a resolved contact count (`contacts_per_side_ns`/
`contacts_per_side_ew` when non-zero, else `contacts_per_side`) too large for
`inner_width_um`/`inner_height_um` on that axis — one that would produce
literally overlapping contacts — is rejected outright (`GenError`); this
check is PDK-agnostic (a structural error, not a DRC-adjacent one). A count
that fits but leaves less than `0.3um` between adjacent contacts on that
axis is *not* rejected — it is DRC-clean on sky130 (whose curated deck
checks no contact-spacing rule at all) but close enough to gf180mcu's real
`contact.space.1` limit (`>= 0.25um`) to be worth a caller's attention, so
`drc_hints.notes` flags it instead (per-axis) rather than rejecting a value
that may be perfectly legal on the resolved family — issue #685.

Independent per-axis contact counts (`contacts_per_side_ns`/
`contacts_per_side_ew`) let a caller sizing a ring around a strongly
non-square inner region target a pitch on the long axis that a single
scalar `contacts_per_side` cannot reach — a uniform count is capped by
whichever side is shorter. Before every `contacts_per_side` value the
generator accepted was also confirmed DRC-clean (issue #685): independently
rounding each contact box's four edges to the manufacturing grid could round
one edge up and the other down, silently drawing a contact 1 dbu narrower or
shorter than `CONTACT_SIZE_UM` and tripping gf180mcu's `contact.width.1` for
some individually-legal `contacts_per_side` values (e.g. `3` and `7` on a
`78.91 x 4.75um` inner region) while neighbouring values (`2`, `4`) stayed
clean. Contact boxes are now built by snapping the contact's centre to the
manufacturing grid first, so every accepted value draws a full-size,
DRC-clean contact.

#### Ring routing openings (`ring_gap_side`)

A closed ring encloses whatever it protects — which is the point, and also
why [`klt gen-compose`](gen-compose.md) refuses to route a signal net to a
non-tap port on a ringed block: the wire would cross the ring's own metal
loop and merge that net with the ring's tap net. `ring_gap_side` cuts **one**
opening through the ring's band so a route can pass through it instead:

- Only one side can be opened, so the ring stays a **single connected**
  (C-shaped) conductor — its remaining tap ports still describe one tap net.
  Two openings would split it into two electrically separate arcs, so a
  second one is not expressible.
- The opening is cut from **every** layer the ring is drawn on (the tap ring
  and the local-metal ring; `bjt_array`'s collector ring likewise on both its
  diffusion and metal roles). A well tie drawn under the ring (`add_well`) is
  *not* cut — the opening is a routing hole through the ring conductor, not
  through the well.
- Any tap contact the opening would clip is dropped, and the side's own
  `TAP_*`/`COLL_*` port is not reported when its midpoint lands in the
  opening (there is no metal left under it there). On standalone GF180MCU
  guard rings, the snapped Comp opening needs at least 0.72 µm to leave
  0.40 µm of Nplus or Pplus spacing after the implant extends 0.16 µm
  past each cut face. The generator rejects narrower widths before writing
  a layout and drops contacts that would have less than 0.07 µm of Comp
  enclosure at either face after grid snapping.
  The rings composed by `mos_array` and `diff_pair` judge contacts and tap
  ports against the same drawn (placed and grid-snapped) opening. On SG13G2
  they also drop contacts with less than 0.07 µm of Activ enclosure at either
  face (`Cnt.c`).
- The opening is reported as a `GAP_<side>` entry in `ports[]` on the layer a
  route would cross the ring on: `x_um`/`y_um` is the opening's centre on the
  ring's own centre line, **`width_um` is the opening's length along that
  side**, and `direction_deg` is the side's outward normal. A `GAP_*` entry
  marks the *absence* of metal, so it is a marker rather than a connectable
  port — `klt gen-compose` rejects any attempt to wire (`connectivity[]`) or
  label (`pins[]`) one.
- The same `GAP_<side>` entry carries `strap_window_um` (issue #5656) — the
  opening's own box inset **along the ring side** (never across it) by the
  resolved PDK deck's minimum same-layer spacing for the opening's layer
  (`{x0, y0, x1, y1}` in the cell's own origin-relative frame, like every
  port field, each coordinate rounded to 6 decimals so exact-equality
  comparison is safe). A hand drawn strap (`klt draw`, or a `rect_um` in a
  composed stream) whose
  extent **along the ring side** stays within the window is spacing-clean
  against the ring metal on both sides of the opening — so a caller can
  assert clearance up front, per sweep point, instead of discovering a
  violation in `klt drc` after the fact. That makes the window the
  DRC-clean envelope for a **hand-drawn** strap only, and deliberately
  wider than the clearance [`klt gen-compose`](gen-compose.md) requires
  of a *routed* crossing through the same opening: a `connectivity[]`
  route is held to the stricter per-cut-end clearance
  `width_um / 2 + drc_hints.min_spacing_um`, where `width_um` is the
  route's width. The ring's `drc_hints.min_spacing_um` comes from the
  generator's PDK-independent 0.4 µm spacing floor. For `guard_ring`,
  the strap window's inset at each cut end is 0.17 µm on sky130 `li1`,
  0.23 µm on gf180mcu `metal1`, and 0.18 µm on sg13g2 `metal1`. These
  smaller insets allow a hand-drawn strap to fit where a route of the
  same width would fail the crossing clearance.
  A crossing can use a different supported routing layer, whose own
  spacing rule may exceed the ring's fixed margin. For example, on
  sky130 the `top_metal` role selects `met5`, where `met5.space.1`
  requires 1.60 µm between shapes on that layer.
  The window's extent across the side is the ring band's full thickness
  (a strap crossing the ring is constrained only along it, so its
  footprint extends past the window across the side by construction).
  The field is `null` when the
  along-side extent is narrower than the layer's minimum width (or ≤ 0
  after the spacing inset) — no same-layer-legal strap fits, because a
  strap filling the window is only as wide as the window's along-side
  extent. So a non-null window means a strap at least the layer's minimum
  width wide fits: a window of exactly the minimum width still reports
  (issue #6425). The inset and the width floor are looked up from the same
  curated deck `klt drc` judges with (e.g. sky130's `li1.space.1` and
  `li1.width.1`, both 0.17 µm, so an opening reports a window only from
  0.51 µm up; gf180mcu's `metal1.space.1` and `metal1.width.1`, both
  0.23 µm, from 0.69 µm up — a standalone GF180MCU `guard_ring` already
  needs `ring_gap_um` ≥ 0.72 µm, so its reported windows clear that floor);
  when the family or a spacing rule for the
  layer cannot be resolved, the window degrades to the opening's own box
  (inset 0), and when the deck has no width rule for the layer no width
  floor applies, so the field is then `null` only when the extent is ≤ 0.
  The window stays in that cell-own frame even
  when the report is fed to [`klt gen-compose`](gen-compose.md): a compose
  consumer flips or turns the box by the block's `blocks[].orientation`
  (re-sorting the corners into min/max) and then adds its
  `blocks[].offset_um` from the compose response before comparing against
  composed coordinates — a bare translation is correct only under
  `orientation: "none"`.
- A `drc_hints.notes[]` entry records the opening (and that substrate
  isolation is interrupted there), or — when `ring_gap_side` is set on a
  block whose ring is switched off — that no opening was cut.

The same three params, with the same semantics, are accepted by `diff_pair`
(on its `add_guard_ring` ring), `bjt_array` (on its `add_collector_ring`
ring) and `well_island` (below). Openings are opt-in: omitting them draws
exactly the closed ring these generators always drew.

### `well_island` (family 3 sibling: named-net, isolated well/tap island)

`guard_ring`'s geometry — the same tap ring, contacts, local-metal ring and
enclosing well tie — with the two properties a *well island* needs and a
plain guard ring cannot express (issue #1421):

1. **The tie carries a caller-named net** (`net`). It is reported as every
   `TAP_*` port's `net` and as `drc_hints.well_net`, so a composition can
   route to it by name, and it is drawn into the layout as a text on the
   **ring metal's** label layer (`metal_label` role — sky130's `li1.pin`
   `(67, 5)`, gf180mcu's `Metal1` pin purpose `(34, 10)`).
2. **The island is isolated from a caller-named set of other wells**
   (`isolate_from` + `separation_um`). The generator either sizes itself to
   clear them or rejects the request outright — it never emits a well that
   silently merges with one of them.

On a PDK family whose well tie is drawn on the same layer as transistor
active (gf180mcu, whose `Comp` does double duty), the island also draws the
well-tie implant that makes it *recognisable* as a tie — `Nplus` `(32, 0)`,
the same layer `klayout_tools.decks.gf180mcu`'s `EXTRACTION_DECK.tap_nplus`
declares — as a ring tracking the tap ring with `NP.5b`'s own 0.16µm
extension beyond every edge of it (issue #2369, see "What #2369 changed"
above), never as a blanket over the enclosed area (which would re-dope
whatever the caller places inside it). Without it, gf180mcu extracts the
island's enclosed PMOS
bodies as anonymous nets. sky130 needs no implant: its `tap.drawing` layer
is already a tie by virtue of sitting inside `nwell`.

**Why this is not just `guard_ring` with a label.** On any PDK whose
extraction deck derives a well-flavour device's body from `active & well`
and names the well from the tap inside it, the only way to give two groups
of same-flavour devices two different body potentials is two physically
separate well islands with two separately-routed taps. `klt extract`'s
`unbiased_pmos_body_nets` being empty is *necessary but not sufficient*
evidence that you got it: a single well over everything, tied to one supply,
satisfies it too. The per-device `devices[].nets["b"]` names are what
distinguish two body domains from one — see the well-label note below.

| `params` field          | Type   | Default | Description |
| ------------------------ | ------ | ------- | ----------- |
| `inner_width_um`         | double | `3.0`   | Width of the enclosed inner area (µm). Must be `> 0`. |
| `inner_height_um`        | double | `3.0`   | Height of the enclosed inner area (µm). Must be `> 0`. |
| `ring_width_um`          | double | `0.42`  | Tap ring thickness (µm). Must be `>= 0.42`. |
| `contacts_per_side`      | int    | `4`     | Tap contacts evenly spaced along each ring side, applied uniformly unless overridden per-axis below. Must be `>= 1`. |
| `contacts_per_side_ns`   | int    | `0`     | Tap contacts on the N/S sides, spaced along `inner_width_um`. `0` inherits `contacts_per_side`. Must be `>= 0`. |
| `contacts_per_side_ew`   | int    | `0`     | Tap contacts on the E/W sides, spaced along `inner_height_um`. `0` inherits `contacts_per_side`. Must be `>= 0`. |
| `ring_gap_side`          | string | `""`    | Cut one routing opening through the ring: `""`, `"N"`, `"S"`, `"E"` or `"W"` — identical semantics to `guard_ring`'s (see "Ring routing openings" above). The opening is cut through the tap/metal/implant rings, never through the well. |
| `ring_gap_um`            | double | `0.0`   | Length of the opening along its side (µm). A GF180MCU opening must measure at least 0.72 µm before and after grid snapping to leave 0.40 µm between the implant ends. Contacts that would have less than 0.07 µm of Comp enclosure at a cut face are omitted from both the layout and the reported count. Other supported families accept openings from 0.40 µm. Use `0` for a closed ring. |
| `ring_gap_offset_um`     | double | `0.0`   | Slide the opening off its side's midpoint (µm). |
| `net`                    | string | `""`    | Net name the island's tie carries. Reported as every `TAP_*` port's `net` and drawn as a label on the ring metal. `""` (the default) draws no label and notes that the body net will extract anonymously. Must contain no whitespace and must not start with `$` (KLayout's own anonymous-net spelling). |
| `well_margin_um`         | double | `0.15`  | Well enclosure of the tap ring (µm). Must be `>= 0.15` (the enclosure the ring under it needs). Trimmed towards `0.15` when a larger value would violate the requested separation — see below. |
| `separation_um`          | double | `0.0`   | Required clearance (µm, **euclidian**) from every `isolate_from` well at a different potential. `0` (the default) uses the resolved PDK family's own different-potential well rule; a non-zero value *below* that rule is rejected. |
| `isolate_from`           | list   | `[]`    | Other well regions this island must stay clear of. Each entry is `[x0_um, y0_um, x1_um, y1_um]` or `[x0_um, y0_um, x1_um, y1_um, net]`, in **this cell's own coordinate frame** (the same frame `bbox_um`/`ports[]` use). An entry naming this island's own `net` is *equipotential*: no separation is required against it. |

Four ports — `TAP_N`/`TAP_S`/`TAP_E`/`TAP_W` — sit at the midpoint of each
ring side (less any the ring opening removed), each carrying `net`.
`device_count` is the number of tap contacts drawn.
**`drc_hints.matched_group_id` is always `null`.**

#### Well separation: which rule, and what happens when it cannot be met

| Family | Rule | Value |
| ------ | ---- | ----- |
| `sky130` | `nwell.2` — "Minimum spacing between N-well and N-well of different potential", the rule the PDK's own KLayout deck codes as `nwell.isolated(1.27, euclidian)` | `1.27µm` |
| `gf180mcu` | DRM 7.4 Nwell `NW.2b` — "Min. Nwell Space (Outside DNWELL) [Different potential]", 3.3V column | `1.4µm` |

Neither value is the one `klt drc` checks, and that is deliberate:

- This repo's **curated sky130 DRC deck transcribes no well-layer rule at
  all** (issue #1420), so `klt drc --deck sky130` cannot catch two islands
  that merged.
- The curated **gf180mcu** deck's `nwell.space.1` deliberately transcribes
  only the *equipotential* half of the `NW.2a`/`NW.2b` split (`0.6µm`),
  because a geometry-only checker cannot tell the two contexts apart. `klt
  gen` *can* — the caller names the potential — so it applies the strict
  half.

The generator is therefore the source of truth for the geometry it draws,
independent of whether the checker can confirm it. Behaviour, in order:

- **`separation_um` below the family's rule → `GenError`.** Honouring it
  would draw exactly the too-close pair of wells this generator exists to
  prevent.
- **A same-net `isolate_from` entry is equipotential.** No separation is
  required against it (the two wells are expected to tie together, not
  isolate); `drc_hints.notes` records that the different-potential rule was
  not applied to it.
- **A `well_margin_um` that does not clear every different-potential
  neighbour is trimmed** — down to, never below, the `0.15µm` the tap ring's
  own well enclosure needs — and both `drc_hints.notes` and `warnings`
  record the trim.
- **If even the minimum enclosure cannot clear a neighbour → `GenError`**,
  naming the offending rectangle, the gap actually achieved and the
  separation required. Never a silently merged well.
- A family with no well layer at all gets the same "no well shape was drawn"
  treatment `guard_ring`'s `add_well` already gives (a `drc_hints.notes`
  entry plus a top-level `warning`), not a hard failure.

The response reports the resulting geometry so a placer never has to
re-derive it:

| `drc_hints` field | Type | Description |
| ----------------- | ---- | ----------- |
| `well_net` | string \| null | The island's tie net (echo of `params.net`), or `null`. |
| `well_box_um` | object \| null | `{x0, y0, x1, y1}` — the well rectangle actually drawn, at the *resolved* (possibly trimmed) enclosure. `null` on a family with no well layer. |
| `well_separation_um` | number \| null | The clearance actually enforced. |
| `well_keepout_box_um` | object \| null | `well_box_um` grown by `well_separation_um` on every side — the region no *other* well may enter. Placing the next island's well exactly on this edge is the tightest legal placement. |

#### The well-label tautology (and why this generator avoids it)

It is tempting to name a well island by drawing a text on the deck's
**well-label** layer (sky130's `nwell.pin` `(64, 5)`). Don't: a text there
names the `nwell` polygon *directly*, so `klt extract` reports the intended
body net **even when the tap tie meant to bias the well is broken or
missing** — the verification becomes a tautology.

`well_island` never draws on the well-label layer. It names the ring's
**metal** instead, so the name can only reach the well through the physical
tie (`li1` → `licon1` → `tap` → `nwell`). Consequently
`devices[].nets["b"]` from [`klt extract`](extract.md) is real evidence that
the tie works: break the tie and the body net falls back to an anonymous
KLayout net and shows up in `unbiased_pmos_body_nets`. This is exercised
directly by the round-trip test in `tests/test_gen.py`
(`test_well_island_body_net_name_needs_the_real_tie_not_just_the_label`).

#### Worked example: two body domains

```bash
# Island A, tied to VBODY_A.
klt gen well_island --pdk sky130A --params '{"net": "VBODY_A"}' \
    --cell-name island_a -o island_a.gds --format json
# -> drc_hints.well_box_um     = {"x0": -0.15, ..., "x1": 3.99, "y1": 3.99}
#    drc_hints.well_keepout_box_um = {"x0": -1.42, ..., "x1": 5.26, "y1": 5.26}

# Island B, tied to VBODY_B, placed 5.41µm to the right of A (A's keepout
# edge). A's well, expressed in B's own frame, is handed over as the region
# B must stay clear of -- tagged with A's net, so the rule applied is the
# different-potential one.
klt gen well_island --pdk sky130A --cell-name island_b -o island_b.gds \
    --params '{"net": "VBODY_B",
               "isolate_from": [[-5.56, -0.15, -1.42, 3.99, "VBODY_A"]]}'
```

Place a `pfet`-flavoured `mos_array` inside each island (its own well merges
into the island's), and `klt extract` reports two distinct body nets:
`devices[].nets["b"]` is `VBODY_A` for the devices in A and `VBODY_B` for
those in B. Nudge island B one database unit closer and the second `klt gen`
call exits `1` instead of drawing a merged well.

### `diff_pair` (family 4: differential pair / current mirror cell)

Composes `mos_array`'s unit-device drawing and `guard_ring`'s ring drawing:
two matched devices, each split into `splits` sub-instances, interleaved in
a true common-centroid cross-quad checkerboard over a 2-row x
`splits`-column grid (`label(row, col) = "A"` if `row + col` is even, else
`"B"` — for `splits=2` this is exactly the classic "A B / B A"
differential-pair layout), optionally enclosed by an automatically-sized
guard ring (`add_guard_ring` — the ring's own thickness and contact count are
fixed; use the standalone `guard_ring` generator directly for a
fully-parametrized ring, or see `ring_padding_um`/`row_spacing_um` below to
grow the ring-to-core and inter-row bands themselves). Ports are
named `Q1_<n>_S`/`_D`/`_G` and `Q2_<n>_S`/`_D`/`_G` (or `M1_`/`M2_` when
`params.mirror` is `true`, for a current-mirror naming convention — geometry
is identical either way), plus `TAP_N`/`TAP_S`/`TAP_E`/`TAP_W` when
`add_guard_ring` is `true` (and a `GAP_<side>` marker when the ring carries a
routing opening — see `guard_ring`'s "Ring routing openings" above).
With `add_guard_ring` `false` on `gf180mcu` it reports one `TAP_PAD<k>` port per
contacted tap pad it draws (see `mos_array`).
`device_count` is `2 * splits`.
`drc_hints.matched_group_id` is `"diff_pair:pair:<splits>"` (or
`"diff_pair:mirror:<splits>"` with `params.mirror`; `flavor` is not folded in
— see `mos_array`'s equivalent note above).

**Both legs share one x column per terminal.** Every column of the 2-row
checkerboard holds exactly one `Q1` and one `Q2` sub-instance, and both rows
place their unit device at the same `x0 = col * col_pitch` — so `Q1_<n>_S`
and that column's `Q2_*_S` report **identical `x_um`**, differing only in
`y_um` by one row pitch (likewise `_D` and `_G`). Across the whole cell the
two legs' sets of port x values are equal, for every `splits`. A composed
floorplan in the **one-column-per-pin** style (one horizontal track per net,
reached by a single vertical routing column per pin) therefore cannot route
the two legs: their distinct nets would have to share a column. Route
the two rows out in opposite `y` directions instead — the `_S`/`_D` ports
face `direction_deg` `180`/`0` and the gates `90`; widen `row_spacing_um`
for the band between the rows and `ring_padding_um` for the band outside the
outermost active edge — or, if a one-column-per-net grid is mandatory, place
two independent `mos_array` singles side by side and give up the
common-centroid interleave.

**The two gate pads are not equally reachable from outside (#1904).** The same
interleave that shares an x column per terminal also places the two rows' gate
landing pads asymmetrically: the outer row's gate (`Q2_1_G` at `splits=1`) sits
at the block's own outer edge, reachable from directly outside the footprint
with no obstruction, while the inner row's (`Q1_1_G`) sits **sandwiched between
the two rows' own S/D metal columns** — reachable on the routing plane only by
threading the horizontal gap between them. That gap is generator-drawn geometry
sized by the unit device, not by anything the caller passes to
[`klt gen-compose`](gen-compose.md), and on a real deck it is narrower than the
target PDK's own minimum same-layer spacing once a route is laid down it (the
issue's reproduction: ~0.01µm of clearance against gf180mcu's 0.23µm
`metal1.space.1`). `klt gen-compose` rejects such a leg outright since #1904
(`routed: false`, a `legs[].reason` naming the deck rule) rather than drawing a
silent violation — so a composition that reaches `Q1_1_G` from outside on the
primary routing plane will report the net unroutable. Reach it on a second
plane instead (`connectivity[].layer_role`, or `routing.cross_block_layer_role`,
which that leg retries onto automatically), supply `waypoints_um` that approach
from a clear side, or floorplan the gate net around `Q2_1_G`. Widening
`row_spacing_um` does **not** help: it grows the band *between* the rows, not
the S-to-D gap inside a row that the approach actually threads.

This is inherent to common-centroid interleaving, not a fixable oversight,
and in particular it is *not* removable by a per-leg x offset: pushing one
leg off the shared column by a constant shifts that leg's x centroid
relative to the other's, which is precisely the gradient cancellation the
generator exists to provide. Nor is there a cleverer ordering in general —
placing `2 * splits` units at distinct multiples of one pitch and splitting
them into two halves with an equal x centroid requires the position sum
`splits * (2 * splits - 1)` to be even, which fails for every odd `splits`.

**Strapping the splits (`strap_splits`).** Unstrapped, the generator reports
one `Q<d>_<n>_S`/`_D`/`_G` triple *per sub-instance* — `splits=8` yields 48
ports for the two devices the netlist names — and a caller strapping the
sub-instances themselves must re-derive the per-row strap from the reported
port **x coordinates, never from list order**: the numbering ascends with x
in both rows, but the rows are *staggered by one column* (the checkerboard),
so a strap spanned from a row's first to last port *by name* leaves that
row's outermost sub-instance outside the strap — a quiet failure the stream
still DRC-passes and only the extracted device count catches. With
`strap_splits: true` the generator draws the strap itself: each device's
`splits` sub-instances are tied per terminal in-cell on the family's second
routing plane (sky130: met1 rails landed on each pad through mcon cuts, with
vertical trunks in the grown core's x margins), the gate landing pads grow
taller to host the gate tracks, and the report carries exactly one
`Q1_S`/`Q1_D`/`Q1_G`, `Q2_S`/`Q2_D`/`Q2_G` triple (`M1_*`/`M2_*` with
`mirror`), emitted device 1 first, each port sitting on its strap rail and
reporting the strap metal (`metal2`, met1 on sky130) as its layer.
Each rail extends 0.06 µm beyond its outermost `mcon` along the track to
satisfy `m1.5`. The left trunk margin includes this extension.
`device_count` stays `2 * splits`; the guard ring's `TAP_*` ports are
unaffected. The cell grows to fit the strap (the core widens by the trunk
margins, the rows grow by the gate-pad growth, and the automatically-sized
ring, tap pads and well box follow). Constraints, all enforced as clean
errors: `gate_contact` is required (the gate strap lands on the gate pads'
local metal — a bare-poly gate has nothing to strap onto), `w_um` must be at
least `0.42` µm (the unit's own structural floor — the smallest S/D pad that
encloses its contact; anything narrower has no legal landing and is refused),
and the family must be one the strapped geometry is verified on (`sky130` —
any other family is rejected before any geometry is drawn, never drawn
unverified). `splits=1` draws no
strap rails beyond the single pads it has but still reports the same
device-level names, so a caller's port list shape does not change with the
split count.

*Narrow devices (issue #8610).* At `w_um >= 2.35` µm the four S/D strap
tracks sit centred inside the S/D pads' height. Below `2.35` µm the four tracks
move into a 2.12 µm *channel* under each row's pads (row 0's at the bottom of
the core, row 1's in the inter-row band, clear of row 0's gate rails), and
every S/D pad grows an li1 stub down to its own rail, which carries that net's
mcon. The met1 rails cross the other nets' li1 stubs without connecting, the
track/lane assignment and port x anchors are the centred placement's, and
the report still carries the same six device-level ports; the cell is taller
by the two channels (the ring, tap pads and well box follow), and
`drc_hints.notes` says so. Measured on sky130A (gate contacts, HVI nfet,
`l_um=0.5`, `splits=2`, with and without the guard ring): `w_um` 0.42, 0.5,
1.0, 2.0 and 2.35 are each clean under the curated `sky130` DRC deck and
extract four devices on two legs with six distinct S/D/G nets; odd `splits`
and pfet are covered at 1.0 and 0.42 µm. `0.42` µm is therefore the floor —
the 0.5 µm case needs no special handling.
`layout-plan execute`'s automatic strapping uses the same `0.42` µm floor.

**Flanking dummy columns (`dummy`, `dummy_ports`; issue #8609).** `dummy: N`
adds `N` unit devices on each side of *both* rows, at the resolved column
pitch (`pitch_x_um` moves them with the active columns), so the outermost
active sub-instances see the same poly-etch and STI neighbourhood as the
inner ones. The active checkerboard, its relative spacing and the
`Q<d>_<n>`/`M<d>_<n>` numbering are unchanged; the core widens by
`N` pitches per side, and the guard ring (with its requested padding), the
`pfet` well, the S/D implant and any `voltage_flavor` marker enclose the
dummies too. Where the PDK's extraction deck defines a dummy-device marker
(sky130 `83/20`, as `mos_array` uses), each dummy gate is covered by it and
no active gate is, so `klt extract` drops the dummies
(`dummy_devices_dropped`) and still reports `device_count` (`2 * splits`)
real devices. `dummy_ports: true` additionally reports each dummy's terminals
as `D<k>_S`/`D<k>_D`/`D<k>_G` — `k` from `0` in row-major, left-to-right
order (row 0's left flank, then its right flank, then row 1), each on the
dummy's own drawn pad (gate on the `metal` role with `gate_contact`, `poly`
otherwise) — so a `gen-compose` request can tie them off; the generator
draws no tie-off itself. With `strap_splits`, the straps still connect only
the active devices: the dummies sit at the column pitch next to the active
columns, the strap trunks may pass over them on met1 (no mcon lands on a
dummy), and their `D<k>_*` ports stay on their own local-metal pads. `dummy:
0` (the default) is byte-for-byte unchanged under either `dummy_ports`
setting.

`flavor="pfet"` (composable with `mirror` — a mirror-labelled `pfet` pair is
a PMOS current mirror) encloses the device pair's own active footprint in a
well, independent of `add_guard_ring` (a PMOS pair with no automatic ring
still needs its own well). `flavor="nfet"` (the default) draws no additional
well shape — the default case's output is unchanged. Note that
`add_guard_ring`'s own well tie (see `guard_ring` above) is orthogonal to
`flavor`: on a PDK family whose curated deck checks a well layer, the
automatically-sized ring already draws its own well tie regardless of
`flavor`, same as the standalone `guard_ring` generator's `add_well` default.

`voltage_flavor` (issue #1054), same semantics as `mos_array`'s own param of
the same name: an opt-in, orthogonal-to-`flavor` medium-voltage/thick-oxide
device-class marker over the device pair's own footprint. The default, an
empty string, draws nothing; `voltage_flavor="medium_voltage"` on `gf180mcu`
draws its `Dualgate` marker layer, `voltage_flavor="hv"` on
`ihp-sg13g2`/`ihp-sg13cmos5l` draws their shared `ThickGateOx` marker layer
(extracting as `sg13_hv_nmos`/`sg13_hv_pmos` instead of the default
thin-oxide class), and `voltage_flavor="hvi"` on `sky130` (issue #1912) draws
its `hvi.drawing` marker layer (extracting as
`sky130_fd_pr__nfet_g5v0d10v5`/`__pfet_g5v0d10v5` instead of the default
thin-oxide class) — each echoes the selection in
`drc_hints.voltage_flavor`/`drc_hints.voltage_flavor_mark_present` (see
below); an unrecognised name on a family with a voltage-flavour table fails
cleanly (exit 1) listing the accepted names, while a family with no table at
all falls back to `drc_hints.notes`.

`w_um` below `0.42` µm is rejected the same way `mos_array`'s own `w_um` is —
see `mos_array`'s "Below `UNIT_MIN_W_UM`: dog-bone terminals drawn by hand"
above for why, and the hand-drawn-recipe workaround.

| `params` field    | Type   | Default | Description |
| ------------------ | ------ | ------- | ----------- |
| `w_um`             | double | `0.42`  | Unit device width (µm). Must be `>= 0.42` (the smallest width that fits an enclosed contact -- a generator-side structural floor, not a target PDK's own diffusion-width minimum). |
| `l_um`             | double | `0.28`  | Gate length (µm). Must be `> 0`. Composes `mos_array`'s unit device, so it inherits the same S/D-pad-to-gate padding (issue #1187) below `0.28`um — see `mos_array`'s own `l_um` row above. |
| `splits`           | int    | `2`     | Interleaved sub-instances per device (cross-quad splits). Must be `>= 1`. Every column holds one `Q1` and one `Q2` sub-instance at the same x, at any `splits` — see "Both legs share one x column per terminal" above before floorplanning a one-column-per-net grid around this generator. |
| `add_guard_ring`   | bool   | `true`  | Enclose the pair in an automatically-sized guard ring. |
| `ring_gap_side`    | string | `""`    | Cut one routing opening through the guard ring on this side (`""`/`"N"`/`"S"`/`"E"`/`"W"`) — see `guard_ring`'s "Ring routing openings" above. |
| `ring_gap_um`      | double | `0.0`   | Length of that opening along its side (µm). Required (`>= 0.4`) with `ring_gap_side`, `0` otherwise. On `ihp-sg13g2` an NFET ring must leave a drawn pSD opening of at least 0.310 µm (`psd.space.1`). With default geometry a centered 0.665 µm west gap meets the rule. A 0.0025 µm offset moves the cut faces and leaves only 0.305 µm after snapping. |
| `ring_gap_offset_um` | double | `0.0` | Slide the opening off its side's midpoint (µm) — e.g. onto the row of device ports a route needs to reach. |
| `ring_padding_um`  | double | `0.5`   | Padding between the device core and the guard ring's inner edge (µm), when `add_guard_ring` is set. Must be `>= 0`. On gf180mcu the ring (or ring-less tap pads) keeps at least `0.3` µm from the gate Poly2 above and below, which puts the bottom side at least `0.55` µm out (issue #12046). Widening this grows the band between the outermost active edge and the ring — the only room available for a gate contact's routing stub (issue #484). |
| `row_spacing_um`   | double | `0.4`   | Spacing between the two interleaved device rows (µm). Must be `>= 0`. On GF180MCU, the row pitch grows as needed to meet the Poly2-to-Poly2 and Poly2-to-COMP spacing rules. Increasing this parameter provides more room to route both devices' gate contacts (issue #484). |
| `pitch_x_um`       | double | `0.0`   | Override the inter-unit column pitch (µm) between adjacent sub-instances of a row (issue #5764). Must be `>= 0`. `0.0` (the default) means no override — byte-for-byte identical geometry to every request that predates this param. The default pitch is already the legal minimum (unit extent + the fixed `0.4` µm same-layer spacing), so an override can only *widen* it: a value below that minimum is **clamped up** to it, never emitted as DRC-violating geometry. When it is set, `drc_hints.pitch` reports `col_pitch_um` (effective), `min_col_pitch_um` and `pitch_x_clamped`, and a clamp adds a `warnings` entry. The override scales every column of *both* rows by the same step, so the legs' shared-x-column common-centroid property (above) is preserved. This is the room a [`gen-compose`](gen-compose.md) route needs for its own port stub plus via-drop landing pads when it wires two different nets to adjacent units of one row — on gf180mcu the default gap leaves ~0.19 µm where the deck demands 0.28 µm. |
| `mirror`           | bool   | `false` | Label devices `M1`/`M2` (current mirror) instead of `Q1`/`Q2` (differential pair) — naming only. |
| `flavor`           | string | `"nfet"`| Device flavor: `"nfet"` (no additional well drawn) or `"pfet"` (device pair enclosed in a well on PDK families that check one). Must be `"nfet"` or `"pfet"`. |
| `voltage_flavor`   | string | `""`    | Optional medium-voltage/thick-oxide device-class marker — same semantics as `mos_array`'s own `voltage_flavor` above. `"medium_voltage"` resolves on `gf180mcu`, `"hv"` resolves on `ihp-sg13g2`/`ihp-sg13cmos5l`, `"hvi"`/`"lvt"`/`"native"`/`"nvt"` resolve on `sky130`; an unrecognised name on a family with a voltage-flavour table raises an error (exit 1) listing the accepted names (a family with no table falls back to `drc_hints.notes`). |
| `gate_contact`     | bool   | `false` | Draw a contact + local-metal pad on each gate landing pad and report `*_G` on the `metal` role instead of `poly` — see `mos_array`'s equivalent note above. Grows each device row (and the automatically-sized guard ring with it) by `0.4` µm. |
| `strap_splits`     | bool   | `false` | Strap each device's `splits` sub-instances together in-cell on the second routing plane (met1 via mcon on sky130) and report one `S`/`D`/`G` port triple per device on the strap rails instead of one triple per sub-instance — see "Strapping the splits" above. Requires `gate_contact`, `w_um` >= 0.42 µm (below 2.35 µm the S/D rails ride a channel under the pads), and a verified family (`sky130`); anything else is rejected with a named error, never drawn unverified. |
| `dummy`            | int    | `0`     | Dummy unit-device columns on each side of both rows, at the resolved column pitch, gate-covered by the PDK dummy marker — see "Flanking dummy columns" above. Must be `>= 0`. |
| `dummy_ports`      | bool   | `false` | Report each dummy's terminals as `D<k>_S`/`D<k>_D`/`D<k>_G` (`k` from `0`, row-major, left to right). `false` reports only the active devices' ports. |

### `bjt_array` (phase 4: matched vertical-bipolar / PNP array)

A `rows` × `cols` common-centroid (or plain-`array`) grid of identical unit
vertical-bipolar devices, with `dummy` flanking columns each side. Each unit
device is an emitter diffusion pad beside a base-tie diffusion pad (each with
a contact and a covering local-metal pad, plus a `tap` shape over the
base-tie contact so `klt extract` resolves the base terminal to a real net
instead of a floating node); all units share **one** base well (drawn on both
`sky130` and `gf180mcu` — see `guard_ring` above for the well-layer numbers)
and are surrounded by a single collector guard ring. Every unit is
individually covered by a device-mark layer, drawn on every PDK family whose
*extraction* deck declares a bipolar marker (issue #432) — enclosing only
that unit's emitter pad, not the whole array or the base-tie pad next to it:

- **gf180mcu**: `DRC_BJT`, which its curated *DRC* deck's
  `bjt.separation.comp.1` / `BJT.3` rule also keys off.
- **sky130**: `pnp.drawing` — no curated *DRC* rule checks this layer, but
  `klt extract --deck sky130`'s device recognition does (mirrors `res_array`'s
  `res_mark`, issue #369).

> **sky130 note (issue #9050):** the base well extends 0.2µm past the units
> on sky130 (was 0.15µm; `gf180mcu` keeps 0.15µm). Each base-tie pad is a
> `tap` shape flush with the top and bottom of the units' footprint, and the
> PDK's `difftap.10` asks 0.18µm of Nwell around an n+ tap — checked by the
> curated deck as `tap.enclosed.nwell.1` since #9037, and unchecked when the
> shortfall was found. The well takes the same margin as a `guard_ring`'s well
> (see the note above).
> The collector ring does not move: it now sits 0.53µm outside the well
> instead of 0.58µm, and the `COLL_*`/`GAP_*` port positions are unchanged.

On sky130 (issue #491) and gf180mcu (issue #2599), each *dummy* unit's
device-mark footprint is
additionally covered by the curated `dummy` marker layer, so `klt extract`'s
dummy-device suppression (see "Dummy devices: the `dummy` marker layer" in
`docs/cli/extract.md`) drops it from the extracted netlist instead of
reporting it as a spurious unmatched device under `klt lvs`. These are the
only two families `bjt_array` runs on at all (see "PDK-family support"
above), so it always draws the marker where it is supported.

**sg13g2 — SiGe HBT (issue #4850).** On `sg13g2` the generator does not draw
from base layers. `params.flavor` selects `npn13G2` (default), `npn13G2l` or
`npn13G2v`, and the PDK's own cell of that name (`npn13G2`/`npn13G2L`/
`npn13G2V`) is read from `libs.ref/sg13g2_pr/gds/sg13g2_pr.gds` of the
resolved install and instantiated on a `rows` × `cols` grid (bbox pitch plus
a 2 µm gap). No PyCell shim is needed and no PDK data is vendored. Only
`flavor`, `rows`, `cols` apply; `emitter_um`, `topology`, `dummy`, `ratio`
and the collector ring are ignored (noted in `drc_hints.notes`). `flavor` on
any other family is an error. A missing/unreadable GDS or absent cell is an
application error (exit 1), never an empty cell. Ports are `Q<i>_E`/`_B`/`_C`
from the cell's pin labels. The report gains an additive `hbt` object
`{"flavor", "cell", "source_gds", "count"}`. Extraction/LVS recognition of
`npn13G2` is not claimed here (tracked by #4397). Against IHP-Open-PDK
v0.3.0, `klt drc --deck sg13g2` is clean for `npn13G2` and `npn13G2v`;
`npn13G2L` shows one `via1.width.1` violation per unit, identical to the bare
PDK cell.

Ports are named `Q<i>_E` (emitter) and `Q<i>_B` (base) per unit device, plus
`COLL_N`/`COLL_S`/`COLL_E`/`COLL_W` on the collector ring when
`add_collector_ring` is `true` (and a `GAP_<side>` marker when that ring
carries a routing opening — see `guard_ring`'s "Ring routing openings" above;
the `COLL_*` taps sit on the **`tap` role**, the `GAP_*` marker on the metal
role a route crosses the ring on). `device_count` is `rows * cols` (dummies
excluded). `drc_hints.matched_group_id` is
`"bjt_array:<rows>x<cols>:<topology>:ratio<ratio>"`.

The collector ring's own tie shape is drawn on the resolved family's `tap`
role — the same role `guard_ring`'s ring and each unit's own base-tie pad
already use — not on the bare `active`/diffusion role (issue #2312). That
role is what makes the ring a **recognised** substrate tie: `klt extract`
derives its substrate-tie region as `tap` outside every `nwell` and unifies
it with the deck's synthesized substrate net. Drawn on bare `active`, the
ring was an unrecognised diffusion island, so a `klt gen-compose` strap onto
a `COLL_*` port could be physically real *and* `klt drc`-clean and still
leave every device's collector on a separate, floating `vsubs` node in the
extracted netlist. On `sky130` this moves the ring from `diff.drawing`
(65/20) to `tap.drawing` (65/44); on `gf180mcu`, whose `tap` role *is* its
`active` role (`22/0`), the geometry is unchanged.

**This generator draws from base layers, not from a vendor library cell.** The
result is a DRC-clean, matching-faithful *floorplan* of the device (layer
stack + common-centroid/dummy arrangement), **not** a SPICE-model-exact
replacement for the PDK's characterized vertical PNP — emitter/base/collector
all draw on the one diffusion role. On gf180mcu, whose deck forbids Comp not
covered by an implant (`DF.12`), each emitter pad gets a Pplus implant and each
base-tie pad an Nplus implant (0.16 µm extension), and the collector ring sits
further out to keep implant spacing. See [`docs/design/gen-bjt-array-spike.md`](../design/gen-bjt-array-spike.md)
for why draw-from-scratch was chosen over vendor-cell instantiation, and the
fidelity limits that choice carries.

| `params` field       | Type   | Default            | Description |
| -------------------- | ------ | ------------------ | ----------- |
| `emitter_um`         | double | `0.6`              | Emitter diffusion side length (µm). Must be `>= 0.42`. |
| `rows`               | int    | `3`                | Array rows. Must be `>= 1`. |
| `cols`               | int    | `3`                | Array columns. Must be `>= 1`. |
| `topology`           | string | `common_centroid`  | `array` (row-major) or `common_centroid` (centroid-symmetric pairing, same order convention as `mos_array`). |
| `dummy`              | int    | `1`                | Dummy unit-device columns added on each side of the array. Must be `>= 0`. |
| `ratio`              | int    | `8`                | Intended emitter matching ratio (e.g. `8` for a bandgap's 8:1 group) — recorded in `matched_group_id`; a `drc_hints.notes` entry warns if the array is too small to realise it. Must be `>= 1`. |
| `add_collector_ring` | bool   | `true`             | Surround the array with a collector/substrate guard ring. |
| `ring_gap_side`      | string | `""`               | Cut one routing opening through the collector ring on this side (`""`/`"N"`/`"S"`/`"E"`/`"W"`) — see `guard_ring`'s "Ring routing openings" above. |
| `ring_gap_um`        | double | `0.0`              | Length of that opening along its side (µm). Required (`>= 0.4`) with `ring_gap_side`, `0` otherwise. |
| `ring_gap_offset_um` | double | `0.0`              | Slide the opening off its side's midpoint (µm) — e.g. onto the column of emitter ports a route needs to reach. |

### `cap_vpp_array` (PDK fixed-cell capacitor array, issue #3100)

A row of `num` instances of one of the PDK's **fixed, pre-drawn**
vertical-parallel-plate (interdigitated metal) capacitor cells — sky130's
`sky130_fd_pr__cap_vpp_*` (70 cells in `libs.ref/sky130_fd_pr/gds/sky130_fd_pr.gds`).
Unlike every other generator it draws no geometry of its own: the named cell
is copied from the resolved PDK's GDS at request time (never vendored) and
placed as drawn, with the first instance's bounding box at the origin.
sky130 only.

| Param      | Type   | Default | Meaning |
|------------|--------|---------|---------|
| `pdk_cell` | string | `sky130_fd_pr__cap_vpp_02p4x04p6_m1m2_noshield` | PDK cell to array. Named `pdk_cell`, not `cell`, because `cell` collides with the PCell helper's own target-cell attribute. An unknown name fails with the standard error envelope listing every available `cap_vpp_*` name. |
| `num`      | int    | `4`     | Instances in the row; must be `>= 1`. |
| `pitch_um` | double | `0.0`   | Centre-to-centre pitch. `0` abuts at the cell's bounding-box width; a non-zero pitch smaller than the cell width (with `num > 1`) is rejected rather than silently overlapping. |

**Ports** are derived from the cell's own pin labels (e.g. `C0`, `C1`, `SUB`),
reported per instance as `U<i>_<label>` with the label's layer/datatype, its
position, and an additive `bbox_um` — the smallest drawing-datatype shape
under the label, or `null` when none is found. A cell with no pin labels
(13 of sky130's 70, mostly the `pol1…` and `o2subcell` variants) reports no
ports and says so in `drc_hints.notes`; ports are never invented.

Terminals are **not** strapped between instances, and no matched/common-
centroid placement is done. The output passes `klt drc --deck sky130` without
a generator-introduced crash; whether `klt lvs` recognises `cap_vpp` as a
device depends on the sky130 deck and is not claimed here.

```bash
klt gen cap_vpp_array --pdk sky130A \
  --params '{"pdk_cell":"sky130_fd_pr__cap_vpp_02p4x04p6_m1m2_noshield","num":4,"pitch_um":3}' \
  -o caps.gds --format json
```

### `pdk_cell` (any PDK fixed GDS cell, issue #5290)

Places one of a PDK's **fixed, pre-drawn** GDS cells (bondpad, ESD diode, ...)
as drawn, for any PDK family — the generalisation of `cap_vpp_array`. The cell
is read from `libs.ref/<library>/gds/` of the resolved PDK at request time
(never vendored), and **no pcell library is imported**, so it works when a
family's pycell library is unavailable (e.g. `klt gen --list-pdk-pcells`
reporting `sg13g2_pycell_lib` unavailable on a release tarball).

| Param      | Type   | Default | Meaning |
|------------|--------|---------|---------|
| `library`  | string | — (required) | A `libs.ref/<library>` directory name holding a `gds/` folder (e.g. `sg13g2_io`). The GDS is `gds/<library>.gds`, or the only `.gds` there. An unknown library lists the available ones. |
| `pdk_cell` | string | — (required) | Cell name in that GDS. An unknown name fails with the standard error envelope listing every available cell. |
| `num`      | int    | `1`     | Instances in the row; must be `>= 1`. |
| `pitch_um` | double | `0.0`   | Same semantics as `cap_vpp_array`: `0` abuts at the cell's bbox width; a non-zero pitch below the cell width (with `num > 1`) is rejected. |

Ports, origin shift and notes follow `cap_vpp_array` exactly: pin labels
become `U<i>_<label>` ports (with an additive `bbox_um`), a cell without
labels reports no ports and says so. The report composes into `gen-compose`
like any other generator. As the compose-side alternative, a `gen-compose`
`blocks[].cell` entry with `ports_from_labels` (#2927) reads the same labels
without going through `klt gen`.

```bash
klt gen pdk_cell --pdk ihp-sg13g2 \
  --params '{"library":"sg13g2_io","pdk_cell":"<cell name>","num":2}' \
  -o pads.gds --format json
```

### `bond_pad` (chip-boundary bond pad, issue #568)

Every generator above draws a *core analog* device, on the shared `metal`
role (li1/Metal1) every one of them uses. `bond_pad` is the first generator
covering the chip **boundary** instead: a passivation opening (the `pad`
role) enclosed by the resolved PDK family's own **topmost** routing metal
(the new `top_metal` role — sky130's `met5.drawing` `(72, 20)`, gf180mcu's
`Metal5` `(81, 0)`), overlapping the opening by `enclosure_um` on every side.
That overlap is gf180mcu's *only* hard, DRC-coded bond-pad rule — DRM 9.1
"PAD.4" ("Top layer metal overlap of pad opening" → 2.0µm, transcribed at
`decks/gf180mcu.py`'s `pad.enclosing.metal5.1`) — so `enclosure_um`'s default
and hard floor (`PAD_TOP_METAL_ENCLOSURE_MIN_UM`) is `2.0`; a request below it
is rejected outright (`GenError`), the same treatment `guard_ring`'s
`ring_width_um` gets against its own structural floor. sky130's curated deck
has no equivalent hard rule (only an unrelated 1.27µm pad-to-pad *spacing*
check) — the same constant is applied to both families as a conservative
floor, binding only on gf180mcu today.

`bond_type` (`"wedge"` default, `"ball_cup"`, or `"bump"`) selects which of
gf180mcu's DRM 9.2 "PAD.1" **guideline** (not DRC-hard) minimum pad-opening
sizes `opening_um` is checked against — 40µm for `wedge`/`ball_cup`, 4µm for
`bump`. Unlike `enclosure_um`, this is only a guideline: a smaller
`opening_um` is flagged via `drc_hints.notes`, never rejected. sky130's
curated deck has no equivalent guideline table; the same values apply there
too.

**Known limitation — gf180mcu 6LM is out of scope.** gf180mcu ships both a
5-metal (5LM) and 6-metal (6LM) stack; 6LM's true top metal is `MetalTop`
`(53, 0)`, not `Metal5`. The resolved `pdk.variant` string (`gf180mcuA`-`D`)
names voltage/process options, never the metal-stack height, so this
generator's gf180mcu output **always** assumes 5LM and resolves `top_metal`
to `Metal5` — matching `pad.enclosing.metal5.1`'s own scoping note. A caller
on a real 6LM gf180mcu variant gets 5LM-shaped output; a `drc_hints.notes`
entry says so on every gf180mcu request. Widening this to a real
variant-selection mechanism is a documented follow-up, not silently punted.

**Known limitation — `down_to`/`via_style` are forward-looking.** A bond pad
in a real layout straps its top-metal pad down through a via/metal stack to
wherever the core circuit routes — but neither curated deck models a via
role between `top_metal` and any lower level this generator's sibling
generators already expose (`metal`/`metal2`/`metal3` for sky130, and — since
issue #1058 — the same `metal`/`metal2`/`metal3` for gf180mcu; see
`PDK_ROLE_LAYERS`'s `"top_metal"` entry).
`down_to` therefore supports only its default, `"top_metal"` (no via drawn);
any other value is rejected (`GenError`) rather than silently drawing a
DRC-illegal via between layers that were never meant to touch directly.
`via_style` (`"ring"` default — a peripheral ring of vias, or `"array"` — a
filled via array) is validated as a closed set but currently has no
geometric effect until `down_to` gains a supported lower level; a
`drc_hints.notes` entry says so on every request.

The pad reports exactly one port, `PAD`, on the `top_metal` role, centred at
the cell origin with `width_um` equal to `opening_um`. `device_count` is
always `1` (the pad itself). **`drc_hints.matched_group_id` is always
`null`** — a bond pad has no matching concept, the same as `guard_ring`.

| `params` field  | Type   | Default        | Description |
| --------------- | ------ | -------------- | ----------- |
| `opening_um`    | double | `40.0`         | Pad opening (passivation window) side length (µm). Must be `> 0`; below the `bond_type` guideline minimum is flagged via `drc_hints.notes`, not rejected. |
| `bond_type`     | string | `"wedge"`      | Bond process: `"wedge"` (wire bond without CUP), `"ball_cup"` (wire bond with CUP), or `"bump"` (gold bump) — selects the PAD.1 guideline minimum opening size. Must be one of these three. |
| `enclosure_um`  | double | `2.0`          | Top-metal overlap of the pad opening on every side (µm). Must be `>= 2.0` (gf180mcu's PAD.4 hard rule). |
| `down_to`       | string | `"top_metal"`  | Lowest metal level the pad straps to. Only `"top_metal"` is supported today — see "Known limitation" above. |
| `via_style`     | string | `"ring"`       | Via arrangement once `down_to` supports a level below `top_metal`: `"ring"` or `"array"`. Currently has no geometric effect — see "Known limitation" above. |

### `esd_device` (grounded-gate multi-finger ESD protection MOS)

Composes `mos_array`'s unit-device drawing and `guard_ring`'s ring drawing —
the same composition mechanism `diff_pair` already uses for families 1 and 3
(see `diff_pair` above): one multi-finger MOS unit device (`fingers` gate
stripes across a shared diffusion strip, the standard ggNMOS ESD-clamp
layout idiom), optionally enclosed by an automatically-sized tap ring
(`add_guard_ring` — the ring's own thickness and contact count are fixed,
same as `diff_pair`'s own automatic ring; use the standalone `guard_ring`
generator directly for a fully-parametrized ring). Always an NMOS-style
device — unlike `mos_array`/`diff_pair` there is no `flavor` option, and
unlike every other ring-composing generator here, **the tap ring itself
draws no well tie either**: a grounded-gate ESD clamp is conventionally
NMOS, and enclosing it in an Nwell the way `guard_ring`'s own `add_well`
default would silently misclassifies the device as `pfet` under `klt
extract`'s `active & nwell` test — the same well `diff_pair` already
suppresses for its own default `flavor="nfet"` case. Ports are named
`M1_S`/`M1_D`/`M1_G`, plus
`TAP_N`/`TAP_S`/`TAP_E`/`TAP_W` when `add_guard_ring` is `true` (and a
`GAP_<side>` marker when the ring carries a routing opening — see
`guard_ring`'s "Ring routing openings" above). `device_count` is always `1`.
`drc_hints.matched_group_id` is always `null` — a single ESD device has no
matching concept.

Two additional marker layers, neither DRC-checked by either curated deck:

- **`esd_mark`** — an unconditional device-class marker, drawn whenever the
  resolved PDK family cites one (mirrors `bjt_mark`'s own
  always-on-when-present precedent). **gf180mcu** reuses `Dualgate` `(55,
  0)` — the same layer the curated deck's junction-diode extraction already
  ties to the PDK's own ESD-clamp library ("the two 6V (`Dualgate`-marked,
  medium-voltage) flavours are the ones the PDK's own I/O library uses for
  its ESD clamps"). **sky130** cites no numbered layer for this role in this
  repo's curated deck (`sky130.lvs`'s own exclusion set names `hvtr`/`hvtp`
  only, with no transcribed layer/datatype pair) — the role is simply
  omitted there, reported via `drc_hints.notes` like every other
  role-absent case `guard_ring`'s `add_well` note documents.
- **`salicide_block`** (`params.salicide_block`, opt-in, default `false`) —
  a ballast-style unsalicided region drawn over the whole finger-array
  footprint (a "floorplan fidelity, not a process-exact cross-section"
  approximation, the same trade-off `bjt_array`'s own device draws from base
  layers rather than a vendor cell). **gf180mcu** reuses `SAB` `(49, 0)` —
  the *same* salicide-block layer `res_array`'s own `"generic"` flavour
  already cites, not a second private one. **sky130** cites none in this
  repo's curated deck; requesting it there is a documented no-op (via
  `drc_hints.notes`), not an error.

**gf180mcu clearances (issue #12046).** The gate landing pad stands `0.35` µm
off the diffusion, as `mos_array`'s and `diff_pair`'s does, and the tap ring
keeps at least `0.3` µm from the gate Poly2 above and below the finger array,
so its bottom side sits at least `0.55` µm out, past the `0.25` µm gate end cap
(the rings of `diff_pair` and `mos_array`, and their tap pads when they draw no
ring, follow the same `0.3` µm rule). Before, the pad abutted
`Comp` and, inside `Dualgate`, the end cap sat `0.25` µm from the ring — both
`PL.5a` violations. The default `l_um` is still below the foundry's 5V/6V gate
length minimum (`PL.2_MV`, not in the curated deck).

`finger_width_um`/`fingers` are validated against this generator's own
hardcoded, engineering-derived bounds (not a literal transcribed DRM rule id
— see `ESD_FINGER_WIDTH_MIN_UM`/`ESD_FINGER_WIDTH_MAX_UM`/
`ESD_MAX_FINGERS_PER_RING`'s own docstrings in `gen.py` for the full
provenance caveat, which mirrors the `bond_pad` sibling issue's
guideline-vs-DRC-coded-table finding): a finger narrower than
`ESD_FINGER_WIDTH_MIN_UM` (`0.42`µm, `UNIT_MIN_W_UM`) is a structural error
(no room for an enclosed contact); a finger wider than
`ESD_FINGER_WIDTH_MAX_UM` (`20.0`µm) or a `fingers` count above
`ESD_MAX_FINGERS_PER_RING` (`32`) risks the non-uniform per-finger
current-sharing an ESD pulse depends on avoiding.

| `params` field       | Type   | Default | Description |
| --------------------- | ------ | ------- | ----------- |
| `finger_width_um`    | double | `2.0`   | Width of each gate finger (µm). Must be `>= 0.42` and `<= 20.0`. |
| `l_um`               | double | `0.28`  | Gate length (µm). Must be `> 0`. |
| `fingers`            | int    | `4`     | Gate fingers. Must be `>= 1` and `<= 32`. |
| `add_guard_ring`     | bool   | `true`  | Enclose the device in an automatically-sized tap ring. |
| `ring_gap_side`      | string | `""`    | Cut one routing opening through the tap ring on this side (`""`/`"N"`/`"S"`/`"E"`/`"W"`) — see `guard_ring`'s "Ring routing openings" above. |
| `ring_gap_um`        | double | `0.0`   | Length of that opening along its side (µm). Required (`>= 0.4`) with `ring_gap_side`, `0` otherwise. |
| `ring_gap_offset_um` | double | `0.0`   | Slide the opening off its side's midpoint (µm). |
| `ring_padding_um`    | double | `0.5`   | Padding between the finger array and the tap ring's inner edge (µm), when `add_guard_ring` is set. Must be `>= 0`. On gf180mcu the ring keeps at least `0.3` µm from the gate Poly2 above and below, which puts the bottom side at least `0.55` µm out (issue #12046). |
| `gate_contact`       | bool   | `false` | Draw a contact + local-metal pad on the gate landing pad and report `M1_G` on the `metal` role instead of `poly` — see `mos_array`'s equivalent note above. |
| `salicide_block`     | bool   | `false` | Draw the PDK's salicide-block layer over the finger array on families that curate one (gf180mcu only — see above). |
| `voltage_flavor`     | string | `""`    | Thick-oxide / medium-voltage device-class marker, same values and semantics as `mos_array`'s. `"hvi"` on `sky130` draws `hvi.drawing` over the finger array so `klt extract` classifies the clamp as `sky130_fd_pr__nfet_g5v0d10v5`; `"medium_voltage"` on `gf180mcu` draws its `Dualgate` marker. An unrecognised value on a family with a voltage-flavour table raises an error (exit 1) listing the accepted names (a family with no table falls back to `drc_hints.notes`). Echoed as `drc_hints.voltage_flavor`/`voltage_flavor_mark_present`. |
| `total_width_um`     | double | `0.0`   | Total device width (µm); `0.0` means unset. When given, the generator picks the smallest finger count whose equal split is `<= 20.0` µm per finger (`21.5` → 2 × `10.75`) and sets `fingers`/`finger_width_um` itself. Cannot be combined with an explicit `fingers` or `finger_width_um`; must fit within the 32-finger limit. The derived `fingers`/`finger_width_um` are reported in `drc_hints`. The 20 µm per-finger cap is unchanged. |

The drain net has no param of its own: to name it (e.g. the pad net), run the
block through [`klt gen-compose`](gen-compose.md) and promote `M1_D` with a
`pins[]` entry (`{"net": "PAD", "block": "esd", "port": "M1_D"}`), which
writes the net label on the composed cell.

### `diode` (junction diode / pad ESD clamp primitive, issues #4300, #6614)

A single junction diode that extracts as the deck's own diode class.
**sky130 and gf180mcu** — other families (sg13g2, ...) raise a clear
`GenError` ("not yet supported by this generator"). `voltage_class` names the
PDK flavour, and each flavour belongs to one family, so it also selects the
layer stack (see below).

- `kind="n_psub"` — n+ diffusion in the p-substrate. The substrate is the
  anode; `ANODE` is a contacted p+ substrate tap beside the diode and
  `CATHODE` is the diffusion's local metal. Extracts as `diode_pw2nd_*`
  (sky130) / `diode_nd2ps_06v0` (gf180mcu).
- `kind="p_nwell"` — p+ diffusion in an nwell. `ANODE` is the diffusion's
  local metal; `CATHODE` is a contacted n+ well tap in the same well.
  Extracts as `diode_pd2nw_*` (sky130) / `diode_pd2nw_06v0` (gf180mcu).
- `voltage_class` — **sky130:** `"05v5"` (default) or `"11v0"`, which adds
  the `hvi` implant (covering the whole nwell for `p_nwell`, per `nwell.9`) so
  the device extracts as `*_11v0`. **gf180mcu:** `"06v0"`, its only flavour
  and the default there. An *omitted* `voltage_class` resolves to the PDK's
  own flavour; naming another family's flavour (`"05v5"`/`"11v0"` on gf180mcu,
  `"06v0"` on sky130) raises a `GenError` listing what that family accepts.

**sky130** draws the `areaid.diode` (81/23) recognition mark over the
junction. **`areaid.ed` (81/19) is never drawn**: the extraction deck treats
it as an exclusion, so an ESD-flagged diode would not extract as `diode_*`.
Ports are `ANODE`/`CATHODE` on `li1`. If a tap contact is closer than
0.12 µm to the strip end, the generator widens the tap to 0.41 µm around
the contact column to meet `licon.7` on its left and right.

**gf180mcu** draws the `diode_mk` (115/5) mark over the junction and one
`Dualgate` (55/0) box over the whole cell, which is what makes it the 6V
flavour. The deck also recognises the 3.3V flavours, so *without `Dualgate`
the diode extracts as `diode_nd2ps_03v3` / `diode_pd2nw_03v3`* rather than as
no device; the generator draws only the 6V flavour, and the deep-nwell
(`_dn`) flavours are not drawn.
`Nwell` is drawn for `p_nwell` only, and never `DNWELL`, `Poly2`, `RES_MK` or
`DRC_BJT` (the deck's exclusions). Ports are `ANODE`/`CATHODE` on `Metal1`.
`Dualgate` and `Nwell` margins beyond the diffusion (0.4 µm and 0.6 µm) are
conservative choices, **not deck-verified**: for these layers the curated deck
transcribes only `dualgate.width.1`/`dualgate.space.1` and the Nwell tap rule
`nwell.enclosing.comp.1`, and lists the 5V/6V `_MV` rules as unmodeled, so a `clean`
`klt drc --deck gf180mcu` verdict is not full 5V/6V coverage. The generator
adds a single tap beside the diffusion and does not cap the diffusion width;
the curated deck did not flag a 20 µm-wide diode, but the PDK's own 15 µm
5V/6V tap-distance rules are not verified against this geometry.

For both families `device_count` is `1` and `drc_hints.matched_group_id` is
`null`. `lvt`/`nvt`/`hvt` flavours, guard rings, arrays and matching are not
drawn.

| `params` field  | Type   | Default    | Description |
| --------------- | ------ | ---------- | ----------- |
| `kind`          | string | `"n_psub"` | `"n_psub"` or `"p_nwell"`. |
| `voltage_class` | string | PDK-native | sky130: `"05v5"` (default) or `"11v0"`. gf180mcu: `"06v0"` (default). |
| `width_um`      | double | `2.0`      | Junction diffusion width (µm). Must be `>= 0.4`. |
| `length_um`     | double | `2.0`      | Junction diffusion length (µm). Must be `>= 0.4`. |

The contact count is derived from the diffusion area. To verify against a
schematic, label the two ports' metal (`li1` on sky130, the `Metal1` pin
layer 34/10 on gf180mcu; positions are in `ports[]`), run `klt extract`, and
compare with a `D` element of the matching class under `klt lvs`. On
gf180mcu, `klt lvs` matched a reference with `ANODE`/`CATHODE` swapped, so that
comparison checks the device class and connectivity, not polarity.

### `spiral_inductor` (single-ended planar spiral inductor, issue #10068)

A single-ended planar spiral on the resolved PDK's top metal: a
constant-width winding runs from the `PLUS` terminal inward, its inner end
lands on a multi-cut via to a `MINUS` underpass one metal below, and that
underpass leaves straight down under the winding to the `MINUS` terminal.
Both terminals end on the cell's bottom edge (`y = 0`) and the cell's
bounding box is exactly `outer_diameter_um` square. **sky130, gf180mcu,
sg13g2 and sg13cmos5l** — every layer, minimum and grid is read from the
family's own curated decks (the extraction deck's metal/via ladder and the
DRC deck's `width`/`space`/`enclosing`/`enclosing_adjacent`/`ongrid` rules), and the documented
defaults pass `klt drc --deck <family>` clean on all four, in both shapes.

`topology` selects the winding: `"single"` (the default; the two-terminal
winding described next) or `"symmetric_ct"` — `"differential"` is accepted
for it and reported as `symmetric_ct` — the symmetric centre-tapped winding
with `PLUS`, `MINUS` and `CT` ports of the
[section below](#symmetric-centre-tapped-winding-topology-symmetric_ct-issue-10069).
Both topologies share every other parameter, the deck rule provenance and the
response's `inductor` object.

- `shape="square"` — the winding follows nested squares, each turn inset by
  `width_um + spacing_um` on every side; legs meet at 90° miters.
- `shape="octagonal"` — every corner is cut by a 45° leg, the regular
  octagon's share (`1 − 1/√2`) of the shortest leg, capped so every straight
  leg stays at least a width long. A cut corner fills in the inner side of
  its turn, so the **innermost leg is shortened**
  (`inductor.innermost_trim_um`) by just what keeps `spacing_um` between its
  end and the enclosing turn's corner. The cut is the same at every corner,
  which keeps consecutive turns' diagonals `pitch × √2` apart.

`turns` counts quarter turns (`1.0` .. `16.0`, multiples of `0.25`): one leg
of the winding is a quarter turn, so `3.0` ends on the innermost bottom leg
and `3.75` ends heading down the innermost right-hand side. The last leg
carries the via landing. Generation rejects a closed inner opening, an
innermost leg closer than `spacing_um` to the turn across the opening (the
leg before it must be at least `width_um + spacing_um` long), a reversed leg,
or a final leg too short to enclose a multi-cut landing.

**Winding, underpass and via.** `winding_metal`/`underpass_metal` are 1-based
levels in the resolved variant's own run of its family's extraction-deck
metal ladder (sky130 `li1` = 1 … `met5` = 6; sg13g2 `Metal1` = 1 …
`TopMetal2` = 7; gf180mcuD `Metal1` = 1 … `Metal5` = 5, while gf180mcuB stops
at `Metal4` = 4 and gf180mcuA at `Metal3` = 3); `0`, the default, is the top
metal of that stack and the level directly below it. A level the variant's
stack does not have is rejected naming the variant and the stack, and
gf180mcuA's Metal3 is refused outright: it is that variant's thick 30K
MetalTop, whose native `MT30.*` rules (`MT30.1a` 1.8 µm width, `MT30.2`
1.8 µm spacing, the `MT30.5`/`MT30.6` via enclosure and `MT30.8`'s 2 × 2 via
array) the curated deck does not carry, so neither this check nor `klt drc`
can hold a winding on it to them. On gf180mcuA name `winding_metal` 2 with
`underpass_metal` 1. The two must be adjacent: one via
layer joins them and no via stack is drawn. The landing is the largest
`n × n` array of the deck's fixed-size cuts (its own `space` rule, enclosed
by the largest `enclosing` or `enclosing_adjacent` rule either metal declares
for that via, plus one grid step) that fits inside the
last leg, centred half a width from its end. Every landing requires at least
2 × 2 cuts (`inductor.via_cuts_per_side`), so `width_um` must be at least
`2 × (2 × 2 array half-side + enclosure)`; a narrower request is rejected
before anything is written, naming the binding rule. The landing's four
margins are equal, so a two-adjacent-edges rule binds like a plain one: on
sky130 `met1.enclosing_adjacent.mcon.1`, `met1`/`met2.enclosing_adjacent.via.1`,
`met2.enclosing_adjacent.via2.1` and `met3.enclosing_adjacent.via3.1`
(0.06–0.09 µm) set the minimum width at winding levels 2, 3, 4 and 5 to
0.66, 0.65, 0.78 and 0.79 µm. Regenerating a sky130 level-2 (`met1`)
spiral changes its GDS even above the new 0.66 µm minimum. The `li1`
underpass landing uses the larger enclosure, and at 1.0 µm winding width
its `mcon` array changes from 3 × 3 to 2 × 2. Previously generated spirals
can fail `m1.5` when rechecked with the updated deck. sg13g2 and sg13cmos5l
declare no adjacent-edge enclosure rule on these vias.

On gf180mcu, `Vn.3d`/`Vn.4c` require 0.06 µm on the adjacent sides of a
via cut whenever the metal overlaps one side by less than 0.04 µm. The
generator leaves at least 0.04 µm on every side, including at the underpass
and the leads' far ends. The minimum width is 0.86 µm, and a 3 × 3 array
starts at 1.38 µm (#10298).

The winding is **one closed outline** with every vertex on the manufacturing
grid and every edge on a multiple of 45°. A 45° leg's sides are lines
`x ± y = c`, so its width differs from an axis leg's by at most one grid
step. That is the
single constant-width trace [`klt mom`](mom.md#windings-with-45-degree-segments-polygon-outlines)
reads as drawn (see the worked example below). Off-grid dimensions are
rejected rather than snapped, so `drc_hints.snapped_to_grid` is always
`false`.

**GF180MCU rules (both topologies).** Two native rules the curated `gf180mcu`
deck only approximates apply to every winding, single-ended or symmetric. A
via landing of 4 × 4 cuts or larger spaces its cuts 0.36 µm apart, the
foundry's large-array rule `Vn.2b`; smaller landings keep the ordinary
0.26 µm (`Vn.2a`). With the 0.04 µm side overlap, a 4 × 4 array starts at
2.20 µm. `klt drc --deck gf180mcu` checks only the 0.26 µm pitch,
so a clean run does not prove the wider one. The wider pitch holds fewer
cuts in a narrow `width_um` -- at 1.9 µm the single-ended landing drops
from 4 × 4 to 3 × 3 -- while the default 5 µm width still draws 8 × 8. On
gf180mcuC and gf180mcuD the default winding sits on Metal5, the top metal,
where the native `MT.2a` asks 0.46 µm between traces: a `spacing_um` below
it is rejected naming `MT.2a`, because the winding's own turns are separate
traces.

**Ports** are `PLUS` (the winding's outer end, on the winding layer) and
`MINUS` (the underpass exit, on the underpass layer), both on `y = 0`,
`width_um` wide, facing `270°`. To connect one in a schematic-driven flow,
label the terminal metal (`met5` for `PLUS`, `met4` for `MINUS` on sky130)
and run `klt extract`.

**Patterned ground shield.** Set `"shield": true` on either topology or shape
to add an isolated shield on metal level 1 (sky130 `li1`, Metal1 elsewhere).
The underpass must resolve to level 2 or higher. The last entry in `ports`
is `SHIELD`, on the centre finger at the bottom edge, facing 270°. Route
that port to ground externally. The generator draws no shield vias or labels.

Slots open toward all four sides to interrupt circulating eddy currents.
The fingers run perpendicular to the nearest side of the bounding square.
Four stepped diagonal spines join them at the centre, leaving one connected
conductor with no enclosed loops. The winding estimates and `klt mom`
describe only the signal metal. Shield capacitance, substrate loss and Q
are outside the model. The pattern follows the principle described by
C. P. Yue and S. S. Wong, *IEEE JSSC*, 1998. [Paper](https://doi.org/10.1109/4.668989)

Finger width is the greater of the bottom-metal minimum width and
`outer_diameter_um / 128`, rounded up to an even number of grid steps.
Slot width is the greater of the finger width and the bottom-metal minimum
spacing, rounded up to the grid. The shield fits inside the winding box.
Its side and centre round down to grid, and each finger extends at least
one width beyond its last joint. A diameter too small for this pattern
is rejected. The layer grid comes from the deck, including the 5 nm Metal1
grid in the pinned IHP runsets.
[sg13g2 grid rule](https://github.com/IHP-GmbH/IHP-Open-PDK/blob/5cccb161f7492697cfa52eb14dc03beb00bdca9e/ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/geometry/3_1_offgrid.drc),
[sg13cmos5l grid rule](https://github.com/IHP-GmbH/ihp-sg13cmos5l/blob/607e18d4bd9214a52575c194b4181ef449f9252f/libs.tech/klayout/tech/drc/rule_decks/geometry/3_1_offgrid.drc)

**Recognition (sky130, gf180mcu, sg13g2, sg13cmos5l; issue #10072).**
`recognition_marker=true` draws the `inductor2` device shapes of the
family's deck, every layer and label taken from its `InductorDevice` entry:
a marker over the winding, a pin on each lead at the marker's bottom edge,
the `LA`/`LB` pin labels and the `inductor2` device text at the marker's
centre. Recognition requires the top-metal pair the table below names and
is refused otherwise, naming the pair. The marker starts one trace width
above the cell's bottom edge. In that strip a second via array joins the
underpass-metal `MINUS` port to a winding-metal pad touching `LB`; the
winding-metal `PLUS` lead touches `LA`. Routes on the two advertised port
layers therefore reach terminals `A` (= `PLUS`) and `B` (= `MINUS`) after
`klt extract` cuts the winding. The third device terminal is the substrate
or well. Without the marker both leads form one metal net.

| Family | Winding / underpass | Marker | Pins | `LA`/`LB`/`LC` labels | Device text | Recognised by |
| ----- | -------------------- | ------ | ---- | --------------------- | ----------- | ------------- |
| sky130 | met5 72/20, met4 71/20 | `inductor.drawing` 82/24 | `inductor.term1` 82/26 | `inductor.label` 82/25 | `inductor.label` 82/25 | klt's convention on the PDK's `inductor.*` layers |
| gf180mcu | Metal5 81/0, Metal4 46/0 | `IND_MK` 151/5 | 151/6 | 151/10 | 151/10 | klt's convention on the PDK's `IND_MK` marker |
| sg13g2 | TopMetal2 134/0, TopMetal1 126/0 | `IND.drawing` 27/0 | `IND.pin` 27/2 | `IND.text` 27/25 | `TEXT.drawing` 63/0 | the PDK's own `ind_derivations.lvs` |
| sg13cmos5l | TopMetal1 126/0, Metal4 50/0 | `IND.drawing` 27/0 | `IND.pin` 27/2 | `IND.text` 27/25 | `TEXT.drawing` 63/0 | the PDK's own `ind_derivations.lvs` |

The recognition rule -- marker, edge pins, `LA`/`LB`/`LC` labels and the
family text -- is IHP's (`ind_derivations.lvs`, issues #6726 and #10071),
which sg13g2 and sg13cmos5l transcribe as they ship. sky130 and gf180mcu
have no LVS rule that recognises a spiral: sky130's LVS deck names its three
characterized `sky130_fd_pr__ind_*` coils by geometry with the extraction
commented out, and gf180mcu's reads `IND_MK` and extracts nothing from it.
On those two the rule is klt's own convention on the PDK's inductor layers,
so a generated winding is **not** one of the PDK's characterized devices:
sky130's three terminal layers `inductor.term1`/`term2`/`term3` are not
one-per-terminal here (every pin is drawn on `term1`, and the label names
the terminal), and gf180mcu's pin (151/6) and label (151/10) datatypes are
reserved by klt on the `IND_MK` layer number, which the PDK layer map
assigns only at datatype 5. `klt drc` checks no rule on any of these layers;
the native gf180mcu deck checks only `IND_MK`'s grid and angles and keeps
dummy fill 3 µm from it, which the axis-aligned marker passes. See
`klt extract`'s "Spiral inductor devices" for the rule itself.

**Estimates.** The response's additive `inductor` object reports the drawn
geometry and two DC estimates, each carrying its assumptions inline:

- `inductance.value_nh` — the *modified Wheeler* expression of S. S. Mohan,
  M. del Mar Hershenson, S. P. Boyd and T. H. Lee, "Simple Accurate
  Expressions for Planar Spiral Inductances", *IEEE Journal of Solid-State
  Circuits* **34**(10), October 1999, pp. 1419–1424:
  `L = K1 · μ0 · n² · d_avg / (1 + K2 · ρ)` with
  `ρ = (d_out − d_in) / (d_out + d_in)` and `K1`/`K2` = 2.34/2.75 (square)
  or 2.25/3.55 (octagonal). `d_out` is `outer_diameter_um`; `d_in` is
  `outer_diameter_um − 2 · (n · width + (n − 1) · spacing)`. A free-space,
  zero-loss estimate — no ground plane, substrate, parasitic capacitance or
  self-resonance — accurate with respect to a closed-loop measurement or
  field solve at the several-percent level. The `innermost_trim_um` of an
  octagonal winding is not subtracted from the turn count.
- `series_resistance` — each metal's `RESISTANCE RPERSQ`, read live from the
  resolved install's tech LEFs (the most resistive reading when several
  declare it; `sheet_resistance_agrees` says whether they agreed), times its
  squares (`centreline_length_um / width_um`, then the underpass's). The via
  landing's resistance and current crowding at the corners are not modelled.
  Every figure is `null` with a `note` when the install ships no tech LEF
  declaring the layer (a fabricated install, for instance).

| `params` field | Type | Default | Description |
| -------------- | ------ | ------- | ----------- |
| `topology` | string | `"single"` | `"single"` (`PLUS`/`MINUS`) or `"symmetric_ct"` (`"differential"` is accepted; `PLUS`/`MINUS`/`CT`). |
| `shape` | string | `"square"` | `"square"` or `"octagonal"`. |
| `outer_diameter_um` | double | `100.0` | Outer diameter, outer edge to outer edge (µm): the bounding-box side. Must be `> 0` and a multiple of the manufacturing grid. |
| `width_um` | double | `5.0` | Winding and underpass width (µm). Must be `>=` both metals' deck minimum width (sky130 `met5.width.1` 1.6 µm, sg13g2 `topmetal2.width.1` 2.0 µm) and an even multiple of the grid, so both winding edges land on grid. |
| `spacing_um` | double | `5.0` | Edge-to-edge spacing between turns (µm). Must be `>=` the winding layer's deck minimum spacing (sky130 `met5.space.1` 1.6 µm, sg13g2 `topmetal2.space.1` 2.0 µm; on gf180mcuC and gf180mcuD also the native Metal5 `MT.2a`, 0.46 µm) and a multiple of the grid. |
| `turns` | double | `3.0` | Turns in quarter turns, `1.0` .. `16.0`: the whole single-ended winding, or one half-winding for `symmetric_ct`. Rejected when the innermost leg would be too short for the via landing or closer than `spacing_um` to the turn across the opening. |
| `winding_metal` | int | `0` | Winding metal level, 1 = bottom metal; `0` = the top metal of the resolved variant's own stack (gf180mcuA 3 metals, gf180mcuB 4, gf180mcuC/D 5). A level the stack lacks is rejected naming the variant and stack, as is a winding on gf180mcuA's thick 30K Metal3. |
| `underpass_metal` | int | `0` | Underpass level, which must be the winding level minus one; `0` = that level. |
| `recognition_marker` | bool | `false` | Draw the family's `inductor2` recognition shapes and `MINUS` landing (sky130, gf180mcu, sg13g2, sg13cmos5l). Requires the top-metal pair of the recognition table above. |
| `shield` | bool | `false` | Draw a slotted ground shield on the bottom metal and append its `SHIELD` port. Requires an underpass above level 1. |

The `inductor` object (present only for this generator):

| Field | Type | Description |
| ----- | ---- | ----------- |
| `topology` | string | The canonical topology echoed: `single` or `symmetric_ct`. |
| `shape`, `turns`, `outer_diameter_um`, `width_um`, `spacing_um` | | Echoes of the request, as drawn. |
| `inductance.describes`, `series_resistance.describes` | string, object | The terminal pair each estimate describes (`total_ohm`: `PLUS` terminal to `MINUS` terminal). |
| `inner_diameter_um` | number | `outer_diameter_um − 2 · (turns · width + (turns − 1) · spacing)`, the modified-Wheeler `d_in`. |
| `corner_cut_um` | number | The octagonal corner cut; `0.0` for a square winding. |
| `innermost_trim_um` | number | How far the octagonal innermost leg was shortened to keep `spacing_um` at its end; `0.0` when not needed or square. |
| `winding_metal_level`, `underpass_metal_level` | integer | The resolved 1-based metal levels. |
| `winding_layer`, `underpass_layer`, `via_layer` | object | `{layer, datatype, name}` of the three drawn layers. |
| `via_cuts_per_side`, `via_cut_um` | integer, number | The via landing: `n × n` cuts of side `via_cut_um`. |
| `centreline_length_um` | number | Total centreline length of the winding (µm). |
| `underpass_length_um` | number | From the `MINUS` terminal to the via centre (µm). |
| `winding_area_um2`, `underpass_area_um2` | number | Drawn metal area of each (µm²). |
| `inductance` | object | `method: "modified_wheeler"`, `value_nh`, `k1`, `k2`, `reference`, `assumptions[]`. |
| `series_resistance` | object | `winding_sheet_resistance_ohm_per_sq`, `underpass_sheet_resistance_ohm_per_sq`, `winding_ohm`, `underpass_ohm`, `total_ohm`, `sheet_resistance_sources[]` (the tech LEFs read), `sheet_resistance_agrees[]`, `note`, `assumptions[]`. |
| `mom` | object | Whether [`klt mom`](mom.md) with `compute_inductance: true` can solve this winding's L/R — see "Supported `klt mom` range" below. `compatible` (bool); `shortest_leg_um` (the shortest centreline leg, axis or 45°); `max_thickness_um` (`shortest_leg_um / 3`, the thickest film a stackup may give the winding metal); `thickness_um` (the larger of the curated stackup film thickness and any tech-LEF `THICKNESS` readings for the winding metal); `width_deviation` (the largest relative width difference the solver measures, against its `0.01`); `issues[]` (actionable explanations, empty when `compatible`). Each issue is also a top-level `warnings[]` entry. When the outline has a collapsed corner and can no longer be read as paired legs, `shortest_leg_um`, `max_thickness_um` and `width_deviation` are `null`. |

#### Worked example: `klt mom` on a generated winding

```bash
$ klt gen spiral_inductor --pdk sky130A \
    --params '{"shape": "octagonal", "turns": 2.75}' -o output/ind.gds --format json
$ klt drc output/ind.gds --deck sky130

$ cat > output/ind.mom.json <<'EOF'
{
  "stackup_from_pdk": { "pdk": "sky130A", "layers": ["met5"] },
  "background_permittivity": 4.0,
  "panel_size_um": 10.0,
  "compute_inductance": true
}
EOF
$ klt mom output/ind.gds output/ind.mom.json --format json
```

Only layers named in the stackup are meshed, so naming `met5` alone makes
the winding the one conductor; the underpass and via stay out of the solve.
`compute_inductance: true` needs every conductor's `conductivity_S_per_m`,
which `stackup_from_pdk` resolves from the same tech-LEF sheet resistance
the `inductor` estimate reads (`klt pdk stackup --pdk sky130A` lists it), and
`background_permittivity` must be given because `met5` spans two dielectric
slabs; `panel_size_um` is raised from the 0.5 µm default because a 100 µm
winding's bounding box would otherwise discretise into more panels than the
capacitance solve allows. The winding satisfies the PEEC path's
bar-shaped-conductor restriction as one polygon with 45° legs, so
`inductance_matrix_nh[0][0]` and `resistance_ohm[0]` are its static partial
inductance and DC resistance. `resistance_ohm[0]` reproduces
`winding_sheet_resistance_ohm_per_sq × centreline_length_um / width_um` to a
few 1e-4 (the 45° legs' grid-rounded width), while the PEEC *partial*
inductance has no current-return path and so sits below the closed-loop
modified-Wheeler estimate: on this 100 µm, 2.75-turn octagonal winding,
measured 0.777 nH against 0.816 nH and 4.0685 Ω against 4.0698 Ω.

#### Supported `klt mom` range

The PEEC path reads the winding as one constant-width trace and refuses it
unless every leg is a bar and the width is constant. Generation applies the
solver's own tests to the drawn outline and reports the result in
`inductor.mom`, so a request outside the range is still drawn (it is
DRC-clean and a valid layout) but carries a warning naming what to change:

- **Bar-shaped legs.** Every centreline leg, the 45° corner legs included,
  must be longer than `3 × max(leg width, film thickness)`. An octagonal
  corner leg is `corner_cut_um × √2`, about 0.41 of the innermost turn's
  shortest leg, so it is the octagon's more turns, smaller
  `outer_diameter_um` or wider `width_um` that leave it outside: at the
  sky130A defaults (`width_um` and `spacing_um` 5 µm) a 4-turn octagon needs
  `outer_diameter_um ≥ 111.28` (at 100 µm its 10.35 µm corner legs are under
  3 × 5.006 µm), while 3 turns and the 2.75-turn example above are inside.
  Square windings only reach it through a very short innermost leg.
- **Constant width.** Each 45° leg's sides are rounded up to the grid, which
  widens it by up to `√2 × grid`; the solver allows 1 %. Octagonal windings
  at least `√2 × grid / 0.01` wide always pass (0.71 µm on the 5 nm sky130
  and gf180mcu grids, 0.15 µm on IHP's 1 nm grid); below that it depends on
  the width (on the 5 nm grid, 0.63 µm draws 0.6364 µm diagonals and fails,
  0.64 µm passes), and the warning names the next width that passes. The via
  landing requires at least 0.65 µm on sky130 and 0.86 µm on gf180mcu.
  Every width on their 5 nm grid from 0.65 µm up is inside the tolerance.
  Square windings have no 45° legs.
- **One polygon.** `recognition_marker: true` draws the `MINUS` pad on the
  winding metal as a second shape, which the solver refuses; solve the same
  request without the marker.
- **Facing sides.** A tight octagon can have a corner whose inner edge
  collapses to a point on the grid. The cleaned polygon has an unmatched
  outer edge, so the winding remains drawable but cannot be decomposed into
  constant-width legs by MoM. Increase `outer_diameter_um`, reduce `turns`
  or `width_um`, or select `shape: square`.

The tests use the larger of the curated film thickness used by
`stackup_from_pdk` and the install's tech-LEF film thickness readings; a
caller's stackup with a thicker film than
`inductor.mom.max_thickness_um` is refused even when `compatible` is true.

#### Symmetric centre-tapped winding (`topology: "symmetric_ct"`, issue #10069)

Two mirror-image half-windings on the winding metal, one either side of a
vertical channel about the cell's centre line. Each half is a rectangle
spiral -- nested rectangles inset by `width_um + spacing_um` a turn, `shape`
cutting every corner with the same uniform 45° leg as above -- winding inward
from its outer end. That outer end lands on a multi-cut via (the same
deck-sized array as the single-ended landing, as many cuts as fit) to a short
lead on the underpass metal ending at `y = 0`: the `PLUS` (bottom left) and
`MINUS` (bottom right) terminals. The two inner ends land on the same arrays
to a **bridge** on the underpass metal that crosses under the legs between
them; the bridge's midpoint carries a third landing up to the `CT` lead, which
runs on the winding metal down the channel to `y = 0`. The channel is the tap
lead plus `spacing_um` on either side, so the bridge and the tap landing are
the only crossovers: on each metal the three shapes are separate polygons
joined only through the five via landings, and the two terminal-to-tap paths
are mirror images of the same length. Every landing is the same `n × n`
array, `n` sized by the narrowest of them (`inductor.via_cuts_per_side`).
The GF180MCU large-array cut spacing (`Vn.2b`) and the `MT.2a` top-metal
spacing of the [single-ended section](#spiral_inductor-single-ended-planar-spiral-inductor-issue-10068)
apply to the symmetric winding as they do to the single-ended one.
Like the single-ended landing, all five give every cut side at least 0.04 µm
under `Vn.3d`/`Vn.4c` (#10298), so a 4 × 4 array starts at 2.20 µm.

- `turns` counts quarter turns of **one half-winding** (`1.0` .. `16.0`,
  multiples of `0.25`), so the series winding `PLUS`–`MINUS` has
  `2 × turns` turns. Each half must keep room for its inner opening and for
  the landing in its innermost leg: at the sky130A defaults the 100 µm
  footprint takes up to `1.75` turns octagonal and `2.0` square, the 150 µm
  one `3.25` in both shapes. A request beyond that is rejected naming the
  innermost leg or the opening. `outer_diameter_um` must be an even multiple
  of the manufacturing grid so the centre line lands on grid.
- **Ports.** `PLUS` and `MINUS` are on the underpass layer, `CT` on the
  winding layer: all `width_um` wide on `y = 0`, facing `270°`, at
  `x = width_um / 2`, `outer_diameter_um − width_um / 2` and
  `outer_diameter_um / 2`. The bounding box is `outer_diameter_um` square.
- **Recognition (sky130, gf180mcu, sg13g2, sg13cmos5l; issue #10072).**
  `recognition_marker=true` draws the `inductor3` device shapes of the
  family's deck from its `InductorDevice` entry, on the layers of the
  recognition table above: the marker one width above the bottom edge, three
  pins on its bottom edge, the `LA`/`LB`/`LC` pin labels -- `PLUS`→`LA`,
  `MINUS`→`LB`, `CT`→`LC` -- and the `inductor3` device text. The rule takes
  `LA`/`LB` from the underpass metal and `LC` from the winding metal
  (sg13g2's `ind_la_tm1`, `ind_lb_tm1`, `ind_lc_tm2`; the same split on the
  other three decks), which is exactly where the three leads leave, so
  recognition requires the table's top-metal pair and is refused otherwise.
  `klt extract` cuts the winding out and extracts one four-terminal
  `inductor3` (`A` = `PLUS`, `B` = `MINUS`, `C` = `CT`, `SUB`); a route on
  the underpass metal reaches `LA`/`LB` and a route on either metal reaches
  `LC`. The single-ended topology keeps drawing `inductor2` as above.

The `inductor` object keeps every single-ended field and reports the
symmetric winding through them plus these keys:

| Field | Type | Description |
| ----- | ---- | ----------- |
| `turns` | number | Quarter turns of one half-winding. |
| `inner_diameter_um` | number | Mean side length of the nominal inner rectangle used for the half-winding's modified-Wheeler `d_in`. |
| `centreline_length_um` | number | `PLUS` terminal to `MINUS` terminal through the centre landing: both outer leads, both half-windings and the bridge, landing to landing. The `CT` lead is not on this path. |
| `half_length_um` | number | Half of it: `PLUS` terminal to the centre landing. The `MINUS` half is its mirror image, the same length on the snapped grid. |
| `underpass_length_um` | number | Both outer leads and the whole bridge. |
| `segments` | object | The path in pieces: `outer_lead_um` (terminal to the outer landing, `2 × width_um`), `half_winding_um` (outer landing to inner landing), `bridge_um` (inner landing to the centre line), `tap_lead_um` (centre landing to the `CT` terminal). |
| `paths` | object | `series` and `half`, each `{length_um, describes}`: the terminal pairs the lengths belong to. |
| `landings` | object | The five via centres as `[x, y]`: `plus`, `minus`, `inner_plus`, `inner_minus`, `ct`. |
| `winding_area_um2`, `underpass_area_um2` | number | Drawn metal area: both half-windings and the `CT` lead; both outer leads and the bridge. |
| `inductance` | object | `value_nh` is the series `PLUS`-to-`MINUS` estimate, twice `half_value_nh`, the estimate for one half-winding alone (`PLUS`-to-`CT` with `MINUS` open). `turns_per_half`, `half_outer_diameter_um` and `half_inner_diameter_um` are the fit's inputs; `k1`, `k2`, `reference`, `describes` and `assumptions` as above. |
| `series_resistance` | object | The single-ended keys, with `total_ohm` the `PLUS`-to-`MINUS` path (`winding_ohm` both half-windings, `underpass_ohm` the leads and the bridge), `tap_lead_ohm` the `CT` lead, and `half_ohm` = `total_ohm / 2 + tap_lead_ohm`, the `PLUS`-to-`CT` terminal path. `describes` names the path of each. |
| `mom` | object | `compatible` is always `false`: the winding is three polygons on the winding metal. `segments[]` reports `plus_half`, `minus_half` and `ct_lead` each with the single-ended margins and `issues`, plus `length_um` (the centreline the solver integrates, end cap to end cap), `area_um2` and `bbox_um`. The scalar margins are the narrowest over the segments. |

**Estimates.** The halves are rectangle spirals, which the published fit does
not cover. The fit uses `n = turns` per half. For `d_out`, it averages the
half-winding's width and the full cell height to the terminal edge at `y = 0`.
In the 100 µm square example below, the PLUS polygon measures 42.5 × 92.5 µm.
Its outer lead extends to the terminal edge, giving a nominal rectangle of
42.5 × 100 µm and `d_out = 71.25 µm`. For `d_in`, the fit insets that rectangle
on every edge by `width_um + (turns − 1) × (width_um + spacing_um)` and
averages the two inner side lengths. `value_nh` for the series
path is twice the isolated half-winding estimate and omits mutual coupling.
A field solve can include coupling between the halves. Resistance counts
squares landing to landing along the terminal paths, including the sheet
resistance of the bridge and leads and omitting the via landings' resistance.
For ihp-sg13g2 at 100 µm and 1.5 turns, the report estimates 0.559 nH for
the series path, 2.17 Ω for `total_ohm` and 1.34 Ω for `half_ohm`.

**`klt mom`.** The solver reads one series trace from one polygon per
conductor, so it refuses the device as drawn and the response says so, naming
each winding-metal segment and whether it alone is inside the solver's range.
Solve a segment by clipping its `bbox_um` out of the winding and naming only
the winding metal (the half-windings' boxes exclude the tap lead and each
other):

```bash
$ klt gen spiral_inductor --pdk ihp-sg13g2 \
    --params '{"topology": "symmetric_ct", "turns": 1.5, "recognition_marker": true}' \
    -o output/ind3.gds --format json
$ klt drc output/ind3.gds --deck sg13g2
$ klt extract output/ind3.gds --deck sg13g2 -o output/ind3.spice   # one inductor3
$ klt clip output/ind3.gds --region '[0, 7.5, 42.5, 100]' -o output/plus_half.gds
$ klt clip output/ind3.gds --region '[47.5, 0, 52.5, 90]' -o output/ct_lead.gds
$ klt mom output/plus_half.gds output/ind.mom.json --format json
```

with a `stackup_from_pdk` naming `TopMetal2` and `compute_inductance: true`
as in the worked example above. Measured: the `plus_half` segment solves to
0.2223 nH and 0.9643 Ω (sheet estimate 0.9643 Ω), the `ct_lead` segment to
0.0654 nH and 0.2610 Ω (0.2610 Ω); the partial inductances have no current
return path, as above.

### `asap7_finfet` (ASAP7 FinFET nFET/pFET, issue #2762)

A multi-fin, multi-finger FinFET on the ASAP7 grids. **ASAP7 only** — it needs
a resolved `asap7` PDK tree (`klt pdk find`); any other family raises a clear
`GenError`. Width is quantized by fin count, not drawn in µm.

- Output database unit is `0.00025` µm; every coordinate is an integer dbu, so
  gates (20 nm wide, 54 nm pitch), fins (7 nm, 27 nm pitch), the active
  height (`nfin` × 27 nm) and S/D columns sit on the grids by construction.
- One dummy gate at each end, `nf` live gates, `nf + 1` S/D columns (even =
  source, odd = drain) with SDT/LISD/V0/M1, strapped on M1 so the fingers
  extract as one parallel device; one LIG/V0/M1 gate contact. GCut bands end
  the gates, as in the pinned ASAP7 standard cells.
- `device="pfet"` adds `Pselect` and the well; `vt="lvt"`/`"slvt"` add the
  matching VT marker (extracts as `*_lvt`/`*_slvt`).
- **`nfin` is fins per gate finger.** `klt extract` reports `nfin` as the
  total over parallel fingers, so the response's `expected` block gives
  `nfin_total = nfin * nf` to compare against.
- The output is a single flat cell (the FinFET extractor reads the top cell).
- Ports `S`, `D`, `G` on M1 (19/0). `device_count` is `1`.
- Verified DRC-clean under `asap7.drc` and extracting the requested
  `nfin * nf` / `nf` for a bounded sweep (`tests/test_gen_asap7.py`).
- **Not generated here:** SRAM/thick-oxide flavours, routing between devices.
  Substrate/well taps are the separate [`asap7_tap`](#asap7_tap-asap7-substratewell-tap-issue-4841) generator.

| `params` field | Type   | Default  | Description |
| -------------- | ------ | -------- | ----------- |
| `device`       | string | `"nfet"` | `"nfet"` or `"pfet"`. |
| `nfin`         | int    | `2`      | Fins per gate finger, `1..16`. |
| `nf`           | int    | `1`      | Gate fingers, `1..16`. |
| `vt`           | string | `"rvt"`  | `"rvt"`, `"lvt"` or `"slvt"`. |

```
klt gen asap7_finfet --pdk-root <lambdapdk>/asap7 \
  --params '{"device":"nfet","nfin":3,"nf":2}' -o nfet.gds --format json
```

### `asap7_tap` (ASAP7 substrate/well tap, issue #4841)

A gate-free ACTIVE tap that ties a body to its supply, on the same ASAP7 fin
(27 nm) and S/D column (54 nm) grids as `asap7_finfet`. **ASAP7 only**, same
PDK gate and `0.00025` µm output dbu.

- `device="ptap"`: p+ tap (`Pselect`) in the p-substrate, no WELL; ties an
  nFET body. `device="ntap"`: n+ tap (`Nselect`) inside a WELL; ties a pFET
  body.
- ACTIVE is `nfin` fins tall and spans `ncol` S/D columns; each column has
  SDT/LISD/V0/M1, joined by an M1 rail. Body port `B` on M1 (19/0).
- `ring=true` draws a rectangular ACTIVE ring: `nfin`-fin top/bottom bars,
  one-column left/right bars, `inner_nfin` fins of hole between the bars, with
  M1 straps tying both rails. A ring needs `ncol >= 2`.
- `nfin` starts at `2`: a one-column tap is 16 nm wide, so ACTIVE.A.1A
  (864 nm²) needs two fins.
- **Extraction caveat:** `klt extract` recognises no device for a tap and does
  not model substrate/WELL connectivity (`_NET_MODEL` in
  `decks/asap7_rules.py`), so the body tie is not visible to extraction. The
  tests assert the tap layers on the drawn geometry instead. The `expected`
  block names the tap type and the body it ties.
- Verified DRC-clean under `asap7.drc` for single taps (n and p, 2/3/5 fins,
  1/2/3 columns) and rings (`tests/test_gen_asap7_taps.py`).

| `params` field | Type   | Default  | Description |
| -------------- | ------ | -------- | ----------- |
| `device`       | string | `"ptap"` | `"ptap"` or `"ntap"`. |
| `nfin`         | int    | `2`      | Tap (bar) height in fins, `2..16`. |
| `ncol`         | int    | `1`      | S/D contact columns, `1..16`. |
| `ring`         | bool   | `false`  | Draw a tap ring. |
| `inner_nfin`   | int    | `2`      | Ring hole height in fins, `1..16`. |

```
klt gen asap7_tap --pdk-root <lambdapdk>/asap7 \
  --params '{"device":"ntap","nfin":2,"ncol":3,"ring":true}' -o tap.gds --format json
```

## Output database unit (dbu)

**Every generator writes its GDS at the resolved PDK's required *stream*
database unit** — the dbu a GDS/OASIS stream *for that PDK* must be written
at, reported as the response's `dbu_um`. For most PDKs that is the dbu its
tech LEF `DATABASE MICRONS` declaration resolves to (`0.001µm` for a PDK
declaring `DATABASE MICRONS 1000` (sky130), `0.0005µm` for one declaring
`DATABASE MICRONS 2000` (gf180mcu)). For a family whose own runset enforces
a specific dbu, that requirement wins: **gf180mcu's native DRC runset
contains an exact-equality rule — `extent.output('DBU', ...) if dbu !=
0.001` in its `rule_decks/geom.rb` — so every gf180mcu stream is written at
`0.001µm`, even though its tech LEF declares `DATABASE MICRONS 2000`
(0.0005)**. A stream at 0.0005 carries a whole-cell `DBU` marker under the
family's own deck; the LEF's 2000 is headroom nothing in the install uses —
every GDS the gf180mcu install itself ships is at 0.001, and every
generator's default `params` geometry sits on the 0.001µm grid, so the
coarser write is exact by construction.

The requirement can also run the other way. **asap7's packaged FinFET
extraction deck measures gate length and fin pitch at `0.00025µm` and
refuses any other dbu (`finfet_dbu_mismatch`)**, while the pinned
`asap7_tech.lef` declares `DATABASE MICRONS 1000` (0.001µm). An install that
ships that tech LEF therefore resolved its `klt gen` output at 0.001µm — a
stream the deck could not read — until the family declared its required
stream dbu (issue #12081); every asap7 stream, `klt gen`'s included, is now
written at `0.00025µm`, the grid the `asap7_finfet` and `asap7_tap`
generators already draw on.

The stream dbu and the tech-LEF dbu answer **different questions**, and the
toolkit keeps both:

- **Stream dbu** (this section — `pdk_output_dbu.resolve_output_dbu`): what `klt gen`
  and [`klt gen-compose`](gen-compose.md) *write* at.
- **Tech-LEF dbu** (`pdk.resolve_pdk_dbu`): the `DATABASE MICRONS` truth a
  DEF *reader* must use — [`klt place-and-route`](place-and-route.md)'s
  DEF→GDS merge reads DEF coordinates at it and keeps doing so. A DEF's
  coordinates for gf180mcu are in 1/2000µm units; re-interpreting them at
  0.001 would move geometry.

Before #1496 `klt gen` wrote at a fixed `0.001µm` regardless of the PDK;
#1496 made it follow the tech LEF; #5721 made the family's own stream
requirement win where the two disagree (gf180mcu).

Notes and guarantees:

- **Fallback.** A resolved PDK that declares no family requirement falls
  through to its tech-LEF dbu; one that additionally ships no readable tech
  LEF, or whose tech LEF declares no `DATABASE MICRONS`, falls back to
  `0.001µm` — the value `klt gen` has always used. Resolution never fails a
  request that previously succeeded.
- **Multiple tech LEFs.** The tech-LEF lookup is family-wide (every
  `libs.ref/<library>/techlef/*.tlef` under the resolved install). Real open
  PDKs declare one value across the whole family; if they ever disagreed, the
  **finest** declared dbu wins, so the answer does not depend on library
  naming.
- **Geometry is unchanged.** The output dbu changes only the integer grid
  the shapes are stored on, not the shapes: `bbox_um`,
  `ports[].x_um`/`y_um`, and every drawn polygon are identical in
  micrometres across every dbu a generator can resolve to, and every
  generator's documented default `params` stay `klt drc --deck gf180mcu`
  clean at each of them. sky130 output is unaffected either way (its LEF
  already declares `DATABASE MICRONS 1000`).
- **`dbu` is not a request parameter.** It is a property of the resolved
  PDK, not a caller knob — there is no `options.dbu`. To compose blocks at a
  given dbu, resolve them all against the same PDK; see
  [`klt gen-compose`](gen-compose.md)'s "Reconciling mismatched `dbu`s" for
  how blocks still sitting at another (evenly-related) dbu are reconciled.

## JSON schema (the contract)

**JSON is the API.** Human-readable text output is a courtesy; the JSON
schema below is the stable contract. Per the project's rules, **breaking
(renaming, removing, or retyping) a field is a breaking change**. New fields
may be added without breaking the contract, so consumers should ignore
unknown fields. See [`docs/json-contract.md`](../json-contract.md) for the
envelope shared across all `klt` commands (`schema_version`, error shape,
exit codes).

### Request

`klt gen` assembles a `klt.gen.request/1` request internally from its CLI
flags (there is no separate request-file flag at phase 1 — every field below
maps directly onto a flag):

```json
{
  "schema": "klt.gen.request/1",
  "generator": "resistor_strip",
  "pdk": { "variant": "sky130A", "root": null },
  "params": { "length_um": 2.0, "width_um": 0.42, "spacing_um": 0.42, "num": 4 },
  "options": { "cell_name": "res_strip_0", "output": "res_strip_0.gds" }
}
```

| Field | Type | Description |
| ----- | ---- | ----------- |
| `schema` | string | Contract identifier and major version. |
| `generator` | string | Which generator to run — the CLI's `<generator>` positional. |
| `pdk.variant`/`pdk.root` | string \| null | The exact fields `klt pdk find --pdk`/`--pdk-root` accept — passed straight through to `find_pdk()`. |
| `params` | object | Generator-specific parameter set — see the per-generator table above (or `klt gen --list`). |
| `options.cell_name` | string | Name for the generated top cell. Defaults to `<generator>_0` if omitted. |
| `options.output` | string | Path to write the GDS/OASIS stream. Defaults to `<cell_name>.gds`. |

**Deviation from the spike:** the spike's example request carries a
`pdk.name`/`pdk.variant` pair distinguishing a PDK family (`"sky130"`) from a
specific install variant (`"sky130A"`). `klt pdk find`'s resolver
([`klayout_tools.pdk.find_pdk`](../../src/klayout_tools/pdk.py)) has no family
concept — it resolves a single `variant` string against an install root — so
this command keeps that one-resolver contract instead of inventing a
family/variant split the resolver doesn't have. The response's
`pdk.name`/`pdk.variant` (below) both echo the *resolved* variant.

### Response

```json
{
  "schema_version": 1,
  "generator": "resistor_strip",
  "cell_name": "res_strip_0",
  "gds_path": "res_strip_0.gds",
  "pdk": { "name": "sky130A", "variant": "sky130A", "version": "open_pdks 0fe599b" },
  "dbu_um": 0.001,
  "bbox_um": { "x0": 0.0, "y0": 0.0, "x1": 9.68, "y1": 0.42 },
  "subcell_naming_scheme": "core-suffix-v1",
  "device_count": 4,
  "ports": [
    {
      "name": "P1",
      "net": null,
      "layer": { "layer": 67, "datatype": 20, "name": null },
      "x_um": 0.0,
      "y_um": 0.21,
      "width_um": 0.42,
      "direction_deg": 180
    },
    {
      "name": "P2",
      "net": null,
      "layer": { "layer": 67, "datatype": 20, "name": null },
      "x_um": 9.68,
      "y_um": 0.21,
      "width_um": 0.42,
      "direction_deg": 0
    }
  ],
  "drc_hints": {
    "min_spacing_um": 0.42,
    "matched_group_id": null,
    "snapped_to_grid": false,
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
| `schema_version` | integer | Version of this command's JSON shape (starts at `1`; per-command). |
| `generator` | string | Echo of the request's `generator`. |
| `cell_name` | string | Name of the top cell written into `gds_path`. |
| `gds_path` | string | Resolved output path (echoes `options.output`, or the computed default). |
| `pdk` | object | The resolved PDK reference, echoing `klt pdk find`'s own `variant`/`version` fields — see the request section's deviation note. |
| `dbu_um` | number | Database unit (µm) the output stream was written at — the PDK's **required stream dbu** when its family declares one (issue #5721: gf180mcu's `0.001`, its native runset's exact-equality `DBU` rule; asap7's `0.00025`, its FinFET deck's grid, issue #12081), else resolved from the PDK's tech LEF (`DATABASE MICRONS`) — see "Output database unit (dbu)" above. Every block handed to [`klt gen-compose`](gen-compose.md) must agree on this value (or sit at an exactly-related dbu `gen-compose` can reconcile). |
| `bbox_um` | object | Bounding box of the generated cell in micrometres — `_um` suffix per this repo's units-in-field-name convention (`dbu_um` in `klt layers`). |
| `device_count` | integer | Number of unit instances placed (`resistor_strip`'s `num`). |
| `ports` | array\<object\> | Named terminals for downstream connection — see below. |
| `drc_hints` | object | DRC-relevant metadata the generator itself already knows — see below. Advisory only; `klt drc` remains the actual authority on rule compliance. |
| `warnings` | array\<string\> | Non-fatal generator notes (e.g. a requested dimension was snapped to the technology grid). Always present, empty when there is nothing to report. `mos_array`/`diff_pair` also warn when `w_um`/`l_um` is not a multiple of the resolved family's manufacturing grid (read from the curated deck's `ongrid` rule; none for a family without one), naming the nearest representable values -- for `diff_pair` `splits` (and parallel `mos_array` `fingers`) the total width must be a multiple of `splits x grid` (issue #2933). `res_array` snaps a poly resistor's off-grid `length_um` by default (see `drc_hints.length_snap`). With `params.snap=false`, it draws the requested length and, if that length is off-grid, reports the nearest on-grid lengths below and above it. A `length_um` that is not a multiple of the layout dbu is also reported in `drc_hints.length_drawn`, with an entry naming the requested and drawn unit lengths and, for `series: true`, the chain's requested and drawn totals (issue #9066); that entry takes the place of the generic rounded-to-grid one, which stays for a `width_um` or `spacing_um` that was rounded. On gf180mcu it also warns when `length_um` is below the deck's minimum SAB/Pplus mask width (read from the deck rule, e.g. `sab.width.1`); advisory only, the geometry is unchanged (issue #4203). `diode` warns the same way, one entry per off-grid edge, when `width_um` or `length_um` (both diffusion extents) is not a multiple of that grid -- advisory only, `klt drc` stays the authority (issue #6643). |
| `inductor` | object | **`spiral_inductor` only** (issues #10068, #10069; absent for every other generator): the drawn winding's geometry, its modified-Wheeler inductance estimate (Mohan et al., *IEEE JSSC* 34(10), 1999) and a sheet-resistance estimate read from the install's tech LEFs, each with its assumptions and the terminal pair it describes -- see the [`spiral_inductor`](#spiral_inductor-single-ended-planar-spiral-inductor-issue-10068) section. Additive: no other response changes. |
| `provenance` | object | The shared `provenance` block (issue #2035) — see [`json-contract.md`](../json-contract.md#shared-provenance-block). A generator request involves no rule/model deck and no single input layout stream (the request is parameters, not a layout file), so `provenance.deck`/`provenance.input` are always `null`; `provenance.pdk` mirrors the top-level `pdk` field's identity. |

#### `ports[]` entries

| Field | Type | Description |
| ----- | ---- | ----------- |
| `name` | string | Stable port/pin name — see each generator's section above for its naming convention (`P1`/`P2` for `resistor_strip`, `U<i>_S`/`_D`/`_G` for `mos_array` (plus a shared `WELL_TAP` on `flavor="pfet"`, `sg13cmos5l` only — issue #1473), `Q<i>_E`/`_B` for `bjt_array`, `PAD` for `bond_pad`, `M1_S`/`_D`/`_G` for `esd_device`, `C<i>_TOP`/`_BOT` for `cap_array`, etc). |
| `net` | string \| null | The net this port carries. `null` for every generator except `well_island` (issue #1421), whose `TAP_*` ports carry its `params.net` — the one request field that feeds a port's net today. A `GAP_*` marker is never given one (it marks the *absence* of ring conductor). |
| `layer` | object | `{ layer, datatype, name }` — the same triple `klt layers` reports, resolved against the *actual* PDK-family layer for the four phase-2 generators (see `klayout_tools.gen.PDK_ROLE_LAYERS`); `resistor_strip` always reports its fixed placeholder. `name` is always `null` (no per-PDK layer-*name* lookup is wired up yet). |
| `x_um`/`y_um` | number | Port location in micrometres, relative to the cell origin. |
| `width_um` | number | Port width. |
| `direction_deg` | number | Outward-facing direction in degrees (`0`/`90`/`180`/`270`). |
| `strap_window_um` | object \| null | `GAP_*` markers only (issue #5656; absent on every other port): `{x0, y0, x1, y1}` — the ring opening's box inset along the ring side by the resolved deck's minimum same-layer spacing for the marker's layer, in the cell's own origin-relative frame (like the port's own `x_um`/`y_um`; a `gen-compose` consumer flips or turns it by the block's `orientation` and adds its `offset_um` before comparing against composed coordinates), each coordinate rounded to 6 decimals. A strap whose extent along the ring side stays within the window is spacing-clean against the ring metal on both sides of the opening; `null` when the along-side extent is narrower than the layer's minimum width (or ≤ 0 after the spacing inset) — no same-layer-legal strap fits the opening (issue #6425; a window of exactly the minimum width still reports). Degenerates to the opening's own box (inset 0) when no spacing rule for the layer can be resolved from the family's deck, and applies no width floor when the deck has no width rule for the layer. |

#### `drc_hints` fields

| Field | Type | Description |
| ----- | ---- | ----------- |
| `min_spacing_um` | number | The tightest design-rule spacing the generator actually used (or its own safe-margin constant, for a generator with no single caller-supplied spacing param — see each generator's section above). For a generator that takes an inter-unit `spacing_um` (`cap_array`, `res_array`) this is that **intra-array pitch** as actually drawn, which the caller may deliberately widen far past any rule — read `foreign_clearance_um` below, not this field, as a keep-out radius around the block. |
| `foreign_clearance_um` | number | **`cap_array`/`res_array` only** (issue #2638; absent on every other generator). The clearance this block needs from *unrelated, foreign* geometry — the thing `min_spacing_um` is **not** when that field reports a caller-chosen inter-unit pitch. Bounded by real rules rather than by the request: this family's or metal level's own spacing floor (gf180mcu's `mim.space.1`, sky130's `met5.space.1`), under the same `0.4µm` generic same-layer margin every other generator reports as its `min_spacing_um`. Absent from a generator whose `min_spacing_um` already *is* a genuine clearance (`guard_ring`'s enclosure, `mos_array`'s margin), so a consumer reads `foreign_clearance_um` when present and falls back to `min_spacing_um` otherwise — which is exactly what [`klt gen-compose`](gen-compose.md)'s `"explicit"`-placement clearance advisory does. Additive: the field is new, and `min_spacing_um`'s own meaning and value are unchanged. |
| `matched_group_id` | string \| null | Identifier tying together instances that must remain matched. Non-null for the array/matched-device generators (`mos_array`, `res_array`, `diff_pair`, `bjt_array`, `cap_array`); always `null` for `resistor_strip`, `guard_ring`, `well_island`, `bond_pad`, and `esd_device`, none of which has a matching concept. |
| `snapped_to_grid` | boolean | Whether any requested dimension was rounded to the technology grid (`true`) or used exactly as given (`false`). |
| `length_drawn` | object | **`res_array` only** (issue #9066; absent when `length_um` is a whole multiple of the layout dbu -- the unit `dbu_um` reports -- and from every other generator). A `length_um` that is not is rounded per unit, each body edge put on the dbu grid independently once the unit's placement offset is added, so the report states what was drawn rather than the request: `{requested_um, drawn_um, grid_um}`, where `requested_um` is the length the drawer was given (after any `length_snap`), `drawn_um` the body length every matched unit draws and `grid_um` the dbu. With `series: true`, `requested_total_um` (`num x requested_um`) and `drawn_total_um` (`num x drawn_um`) are added. A unit's edges land on the grid where its own column offset puts them, so units in different columns can draw different lengths (`length_um = 35.7125` on a 0.001 µm grid with `spacing_um = 0.6` draws 35.712 µm in some columns and 35.713 µm in others; the column pitch is rounded up onto the dbu, so the same length at `spacing_um = 0.5` draws every unit 35.712 µm): then `drawn_um` is replaced by `drawn_units_um`, one entry per matched unit in `R<i>` order, and `drawn_total_um` is the sum of those entries -- so a chain's drawn total depends on the fold (`rows`). Dummy units are not included. The column pitch is rounded up onto the dbu (issue #9076), so an off-grid `length_um` over an on-grid `spacing_um` also widens the drawn gap by a fraction of a dbu (`0.5` becomes `0.5005` for `35.7125`); `drc_hints.notes` names that widening and it adds no generic "rounded to the technology grid" warning beside this record's own. Advisory only, the geometry is unchanged: cite these values against an `L` that does not match, or request a `length_um` that is a multiple of the dbu. Additive, no `schema_version` bump. |
| `notes` | array\<string\> | Free-form, generator-specific DRC-adjacent notes — e.g. a `params` value that is legal but risks violating the target PDK's DRC deck (the spike's "advisory, not authoritative" semantics: such a value is *not* rejected, only flagged here). Always present, empty when there is nothing to report. |
| `voltage_flavor` | string \| null | `mos_array`/`diff_pair`/`guard_ring`/`esd_device` (issues #1054, #6025, #4299): echo of the request's `params.voltage_flavor`, or `null` when omitted/empty — lets a downstream tool (`klt gen-compose`, `klt extract`, `klt lvs`) see the requested device-class marker without re-deriving it from raw geometry. |
| `voltage_flavor_mark_present` | boolean | `mos_array`/`diff_pair`/`guard_ring`/`esd_device` (issues #1054, #6025, #4299, #8622): whether a real marker layer was drawn for `voltage_flavor` on the resolved PDK family. `false` when `voltage_flavor` is omitted/empty, when the resolved PDK family has no voltage-flavour table at all, or when `guard_ring` has no well tie to mark (see `notes` for the latter two cases; an unrecognised name on a family with a table is rejected before layout generation). |
| `sd_implant_present` | boolean | Whether the generator drew the device source/drain implant. Both flavors use drawn implants on gf180mcu and sky130. On SG13G2, `mos_array` and `diff_pair` draw pSD (14/0) for PFETs with at least 0.30 µm gate enclosure for LV or 0.40 µm for HV. The device NWell margin is 0.31 µm for LV and 0.62 µm for HV. A missing device implant is described in `notes`. |
| `well_net` | string \| null | `well_island` only (issue #1421): the net its tie carries (echo of `params.net`), or `null` when unnamed. |
| `well_box_um` | object \| null | `well_island` only: `{x0, y0, x1, y1}` of the well rectangle actually drawn, at the resolved (possibly trimmed) enclosure. `null` on a PDK family with no well layer. |
| `well_separation_um` | number \| null | `well_island` only: the well-to-well clearance actually enforced against `params.isolate_from` — the resolved family's own different-potential rule unless `params.separation_um` raised it. |
| `well_keepout_box_um` | object \| null | `well_island` only: `well_box_um` grown by `well_separation_um` on every side — the region no *other* well may enter. |

`subcell_naming_scheme` (issue #5808) is a stable id of how the written
stream names its sub-cells: `"core-suffix-v1"` (`<cell_name>__core`),
`"pdk-cell-v1"` (sg13g2 `bjt_array`: the PDK cell's own name) or `null`
(flattened output, no sub-cell). It changes whenever the naming changes, so a
caller committing GDS can compare it across klt versions instead of diffing
bytes.

### Semantics and guarantees

Same guarantees as every generator per the spike (section 2 "Semantics and
guarantees"): the contract is engine-neutral (nothing names `pya` or
`PCellDeclarationHelper`), `ports[].layer` reuses `klt layers`' own numbering,
`drc_hints` is advisory not authoritative, PDK resolution goes through the one
resolver, and the envelope is additive — new fields may be added without a
schema/`schema_version` bump; renaming, removing, or retyping an existing
field requires one.

**That guarantee covers the JSON envelope's *shape* only. Generator
*geometry* output is not guaranteed stable across `klt` releases before
`1.0`.** The GDS a generator draws for the same request can and does change
between releases — deliberately, as PDK-signoff-driven fixes land, not as
uncontrolled drift. Two concrete precedents from `CHANGELOG.md`'s `## 0.5.0
(2026-09-15)` section: `guard_ring`/`mos_array`/`diff_pair`/`bjt_array`/
`esd_device`'s `gf180mcu` geometry gained new implant coverage to close real
signoff-DRC gaps (issues #1577, #1580 — and, once `NP.5b`/`PP.5b` were
actually transcribed, grew that ring implant past the diffusion it dopes
rather than leaving it coincident with it, issue #2369), every
generator's output database
unit moved from a fixed `0.001um` to one resolved per-PDK from the tech LEF's
`DATABASE MICRONS` declaration (issue #1496), and the gf180mcu family's
output moved back to `0.001um` when its native runset's exact-equality
`DBU` rule showed the LEF-derived value was a stream a foundry deck rejects
(issue #5721) — each changed the exact bytes
of a generated GDS for affected PDK families without any generator `params`
or request shape changing.

A consumer that commits generated GDS as evidence and later re-runs the
generator to byte-compare against it should **not** treat a byte diff as
proof of an operator edit without first checking whether the two runs'
`provenance.klt_version`/`provenance.klayout_version` (the shared
`provenance` block — see
[`docs/json-contract.md`](../json-contract.md#shared-provenance-block))
differ, and if so, consulting `CHANGELOG.md` for whether that version range
includes a geometry-affecting change to the generator/PDK family in
question. Compare `provenance.klt_version` specifically, not a bare `klt
--version` string recorded out-of-band — the provenance field reflects the
exact build (including post-tag/`+g<sha>`/`.dirty` suffixes) that actually
drew the geometry, which a separately-noted package version string can miss.

This is deliberately not "generator output is stable" (item 1 of issue
#2246's original request): pinning geometry across releases would either
block legitimate DRC-margin fixes like the ones above or require an opt-in
legacy-geometry-profile escape hatch this project does not maintain.
`provenance.klt_version`/`klayout_version` (issue #2035) are judged
sufficient granularity for detecting *that* an upgrade happened; they are
coarser than a dedicated per-generator geometry-revision counter (they
don't say *which* generator's geometry a given upgrade touched), but the
manual CHANGELOG lookup that gap implies is a one-time, low-frequency check
against a short, dated list of "Changed"/"Fixed" entries — not a routine
per-run cost. No dedicated geometry-revision field is planned; see issue
#2246 for the analysis.

## `klt gen --list`

Enumerates every registered generator and its `params` schema — the same data
[the per-generator tables above](#generators) document by hand:

```json
{
  "schema_version": 1,
  "generators": [
    {
      "name": "resistor_strip",
      "summary": "Row of parametrized rectangles standing in for a unit-resistor string -- ...",
      "params": [
        { "name": "length_um", "type": "double", "default": 2.0, "description": "Unit resistor length (um)" },
        { "name": "width_um", "type": "double", "default": 0.42, "description": "Unit resistor width (um)" },
        { "name": "spacing_um", "type": "double", "default": 0.42, "description": "Spacing between unit resistors (um)" },
        { "name": "num", "type": "int", "default": 4, "description": "Number of unit resistors" }
      ]
    }
  ]
}
```

`params[].type` is one of `int`, `double`, `string`, `bool`, `list` (the
KLayout PCell parameter types this harness supports) or `object` (a JSON
object). Only [`cmos_row`](gen-cmos-row.md) has object parameters. Its required
`rails` and `bodies` show `null` in discovery. Its optional `pinned_order` and
`port_constraints` default to `{}`. A `list` param takes a
JSON array — `well_island`'s `isolate_from` is the only one today; its
element *shape* is that generator's own business, documented in its section
above and validated by it. Implementation-only
parameters a generator's PCell declares (e.g. `resistor_strip`'s drawing
layer) are never listed — `params` documents exactly the fields a request's
`params` object may set.

## PDK-shipped PCells (`--list-pdk-pcells` / `--pdk-pcell`)

Every generator documented above is one klt *authored* — a
`pya.PCellDeclarationHelper` subclass living in `src/klayout_tools/gen.py`. A
PDK also ships **its own** PCell library, the authoritative drawing of that
PDK's devices, as importable Python packages under
`libs.tech/klayout/python/<package>/`. These two flags (issue #1535) reach
those directly, so a caller never has to hand-transcribe a vendor PCell's
geometry into a klt generator — the exact drift-prone step this command exists
to avoid.

klt is a **thin passthrough** here, per
[`docs/ARCHITECTURE.md`](../ARCHITECTURE.md)'s "wrap the proven engine" rule:
it puts the PDK's own `python/` directory on `sys.path`, imports the vendor
package, lets the vendor's own `pya.Library` register itself under the
vendor's own name, and drives KLayout's own `Layout.add_pcell_variant()`
against the vendor's own declaration — the same sequence the PDK's own KLayout
autoload macro performs. klt never re-executes, re-implements, or
reinterprets vendor PCell code — the single sanctioned exception being the
post-draw correction the [gf180mcu 10 V cells](#gf180mcu-10-v-drain-extended-devices)
carry, which is reported in the response.

`klt pdk find`/`klt pdk list` carry a `has_pcell_library` boolean and a
`pcell_shim` state (`present`/`missing`/`not_required`; a `missing` vendored
compat shim, as on an ihp-sg13g2 release tarball, makes the `unavailable`
reason below name where to get it — issue #4236)
([`docs/cli/pdk.md`](pdk.md)) so a caller can discover PyCell availability
without invoking this command at all. As of issue #1610,
[`klt pdk pcell-check`](pdk.md#klt-pdk-pcell-check) goes one step further and
surfaces this very importability probe (the same `unavailable`/`libraries`
result `--list-pdk-pcells` computes below) directly from `klt pdk`, so
checking whether a PDK's own PyCell library actually *imports* here never
requires invoking `klt gen` at all.

### gf180mcu 10 V drain-extended devices

`mos_array`/`diff_pair`/`esd_device` draw only symmetric COMP + Poly2 devices.
The gf180mcu 10 V module's drain-extended (LDMOS) transistors are drawn with
the PDK's own PCells instead:
`klt gen --pdk-pcell gf180mcu_klayoutapi/nfet_10v0_asym` (or `pfet_10v0_asym`).
The result has no ports (`ports: []`, as for every `--pdk-pcell` result), and
the curated gf180mcu deck neither checks nor recognises it: `klt drc` lists
`226/0` and `210/0` under `coverage.layers_in_stream_without_rules`, and
`klt extract` reports the 226/0 marker in `unsupported_devices[]`
(`kind: "ldmos"`).

**Both cells are written through a klt substitute (issue #8839).** The PDK's
stock PCells draw the centre drain COMP exactly one contact wide, under
contacts just as wide, so every drain contact fails CO.4 (COMP overlap of
contact, 0.07 µm): 16 markers at W = 4 µm, 212 at W = 50 µm, under the
curated deck's `comp.enclosing.contact.1` and the native deck's `CO.4` alike.
The fix is filed upstream as
[fd_pr#59](https://github.com/fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pr/pull/59):
a post-draw step that moves every vertex either side of the drain centre line
out by 0.07 µm, so the drain COMP becomes 0.36 µm and nothing that does not
cross that line changes. Until that PR reaches a PDK release, klt applies the
same step itself — the one operator-approved exception (2026-12-03) to the
"wrap the proven engine" rule above.

The substitute retires itself. klt draws with the resolved PDK's own routine
first, measures the drain COMP under the centre drain contacts in the
layout's database units, and widens the drain when both COMP and contact
are 0.22 µm wide. A drain that already provides the required enclosure
passes through as stock. The report records the measurements and source.

```json
"pdk_pcell": {
  "library": "gf180mcu_klayoutapi", "cell": "nfet_10v0_asym", "package": "klayout_api_cells",
  "source": "klt-substitute",
  "substitute": {
    "summary": "klt substitute for nfet_10v0_asym: the stock PCell's 0.22 um drain COMP is narrower than the 0.36 um CO.4 needs, so klt applied fd_pr#59's widening after the vendor drew it (https://github.com/fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pr/pull/59)",
    "drain_comp_width_um": 0.22, "required_drain_comp_width_um": 0.36,
    "contact_width_um": 0.22, "shift_um": 0.07,
    "upstream": "fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pr#59",
    "upstream_url": "https://github.com/fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pr/pull/59"
  }
}
```

- `source` is `"klt-substitute"` or `"stock"`, and `substitute` is what klt
  measured. `source: "stock"` with a 0.36 µm `drain_comp_width_um` means the
  resolved PDK already provides the enclosure — fd_pr#59 has landed in it.
- The `summary` is appended to `drc_hints.notes`, and the text format prints
  it on a `source:` line under `pdk_pcell:`.
- A drain klt cannot measure (no COMP, no CON, or no contact centred on x = 0
  over COMP) is written as stock with a `warnings` entry. This also applies
  when the enclosure is too small and either measured width differs from
  0.22 µm. Only `gf180mcu_klayoutapi/{n,p}fet_10v0_asym`
  carry the correction; every other vendor PCell is opaque stock geometry as
  before.

Under the native deck (fd_pv at `2ff7c8a`, KLayout 0.30.12, variant D,
`all,-antenna,-density,-cup`) the substituted cells are clean at W/L = 4/0.6,
4.37/0.6, 10/1 and 50/20, except for the PFET's `DF.13_MV` x3 and `MDN.17` x6
— deck false positives the stock cell has too, which
[fd_pv#55](https://github.com/fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pv/pull/55)
clears without a layout change and which the substitute leaves alone. `klt
extract` reads the substitute as the same `nfet_10v0_asym` / `pfet_10v0_asym`
devices with the same wiring. For both polarities, each finger takes half
of the added drain diffusion. Widening the drain by 0.14 µm increases `AD`
by 0.07 µm × W and `PD` by 0.14 µm per finger.

Use the foundry LVS extraction for post-layout characterization of both
polarities. At the charge pump's W/L of 40/0.6 µm, `klt extract` and the
GF180D shuttle deck at `2fdf40d` agree on each finger. Drain area grows
from 34.8 to 37.6 µm² and perimeter from 41.74 to 41.88 µm. Source area
is 17.6 µm² and perimeter is 80.88 µm in both layouts.
[Charge-pump extraction measurements](https://github.com/2AMLogic/klayout-tools/issues/8839#issuecomment-7403124031).

**From Python**, import the routines with the PDK's own signatures, so a
generator that imports `klayout_api_cells.draw_fet` switches in one line:

```python
from klayout_tools.gf180mcu_ldmos import draw_nfet_10v0_asym, draw_pfet_10v0_asym

cell = draw_nfet_10v0_asym(layout, l, w)  # (layout, l, w), as the PDK's
cell = draw_pfet_10v0_asym(layout, l, w, dgr_en)  # dgr_en is the PCell's double_gr
```

Each returns the vendor's cell, widened if need be; which source was used is
logged at INFO on the `klayout_tools.gf180mcu_ldmos` logger. The install is
the first gf180mcu one in klt's search order whose `gf180mcu_klayoutapi`
library loads — pass `variant=` / `root=` to pin one, as for `--pdk` /
`--pdk-root`. If the session has already imported the vendor package from
another root, klt reports both paths. Start a fresh Python or KLayout process
with the desired root to draw from that install. The returned cell is valid only
while you hold a reference to `layout`.

### gf180mcu `diode_dw2ps` and `diode_pw2dw`: minimum `l` and `w`

`klt gen --pdk-pcell` refuses `gf180mcu_klayoutapi/diode_dw2ps` and
`gf180mcu_klayoutapi/diode_pw2dw` below a minimum size, with an application
error (exit `1`) and no file written. The vendor's draw never returns there:
it sizes a contact array as `l` or `w` minus fixed enclosures and truncates
the count toward zero, so below the minimum the count is negative, which
KLayout reads as a very large one. On open_pdks `gf180mcuD` revision
`f6eeac7`, a request at the defaults `--list-pdk-pcells` lists (`l=0.36` µm,
`w=0.22` µm) used to stay inside the vendor's draw routine at full CPU,
writing no file and printing nothing (issue #10532). klt sets no time limit
on a vendor draw, so it refuses the request before the draw starts:

| Cell | `volt` | Refused when |
| --- | --- | --- |
| `diode_dw2ps` | unset or `3.3V` | `l` ≤ 0.66 µm or `w` ≤ 1.60 µm |
| `diode_dw2ps` | `5/6V` | `l` ≤ 0.74 µm or `w` ≤ 1.68 µm |
| `diode_pw2dw` | unset or `3.3V` | `w` ≤ 0.60 µm (`l` has no limit) |
| `diode_pw2dw` | `5/6V` | `w` ≤ 0.68 µm (`l` has no limit) |

A parameter the request omits counts at the vendor's declared default. A
request with no `--params` is therefore refused for both cells, `{"l":5}` is
refused for both, `{"w":5}` is refused for `diode_dw2ps`, and `{"w":5}` still
draws `diode_pw2dw`. The error names `l` and `w`, the value used for each and
the limit that was missed:

```json
{ "schema_version": 1, "error": { "command": "gen", "message": "PDK PCell 'gf180mcu_klayoutapi/diode_dw2ps': the vendor's draw does not return for this size: l=0.36 um (vendor default), w=0.22 um (vendor default). It needs l > 0.66 um and w > 1.6 um with volt unset. At or below a limit the vendor's contact count goes negative and KLayout never comes back (issue #10532). Pass a larger size, e.g. --params '{\"l\":5,\"w\":5}'. A size above the limits is drawn, but is not necessarily a usable or DRC-clean diode" } }
```

Pass both dimensions. 5 µm × 5 µm is a tested example for each cell:

```bash
$ klt gen --pdk gf180mcuD --pdk-pcell gf180mcu_klayoutapi/diode_dw2ps \
    --params '{"l":5,"w":5}' -o diode_dw2ps.gds --format json
$ klt gen --pdk gf180mcuD --pdk-pcell gf180mcu_klayoutapi/diode_pw2dw \
    --params '{"l":5,"w":5}' -o diode_pw2dw.gds --format json
```

Each exits `0` in about a second. A size above the limits is drawn, but is
not necessarily a usable or a DRC-clean diode: just above a limit the
vendor's own contact columns overlap, and klt does not check the result. The
limits are klt's knowledge about this vendor code as shipped in open_pdks
`f6eeac7`, not a rule of the PDK. Of the library's other 29 cells, only
`nfet` and `pfet` have a [length
check](#non-positive-gate-length-on-gf180mcu-nfet-and-pfet-with-a-guard-ring).

### Phase 1 scope: packages that import with no extra compat layer

A PDK's PyCell package routinely imports third-party modules klt has no
dependency on. klt does **not** vendor or reimplement those. Verified against
the three real installs available when this landed (the open_pdks `gf180mcuD`
row is the exception: a later field report, issue #8620, not part of that
verification):

| Install | Ships `libs.tech/klayout/python/`? (or `tech/pymacros/`, probed second) | Shape | Loadable with klt's own dependencies? |
| --- | --- | --- | --- |
| `sky130A` (volare) | yes — `cells`, `import_netlist` | **plain `pya`** (`class pfet(pya.PCellDeclarationHelper)`, registered by `class sky130(pya.Library)`) — *not* Cadence-DLO/`cni`-based | no — its `__init__` chain reaches `import gdsfactory` (and `kfactory`), a genuine third-party PyPI dependency klt has no relationship to. The PDK's own `pymacros/sky130_pcells.lym` checks for exactly that import and disables the PCells when it is absent. |
| `ihp-sg13g2` | yes — `sg13g2_native_pcell_lib`, `sg13g2_pycell_lib`, … | `sg13g2_native_pcell_lib` is plain `pya`, but transitively imports `sg13g2_pycell_lib`, whose first statement is `from cni.tech import Tech` | **yes, on a fully-provisioned install** (issue #1630) — `cni` is not a third-party PyPI package but the `pycell4klayout-api` compat layer *the PDK itself vendors*, at `pycell4klayout-api/source/python/cni`, one level deeper than the `sys.path` entry klt adds for every other package. klt adds that extra, PDK-relative directory to `sys.path` for this specific package before importing it (see `_VENDOR_COMPAT_SHIMS` in `src/klayout_tools/_pdk_pcell_shims.py`), and works around an unrelated `tkinter`-presence crash inside that same shim's PCell-instantiation path. Still reported `unavailable` when `pycell4klayout-api` itself checked out empty (an uninitialized git submodule) — see the `reason` breakdown below. |
| `ihp-sg13cmos5l` | yes — `sg13cmos5l_pycell_lib`, `import_netlist` | imports `cni.tech`; registers the libraries `SG13_dev` and `SG13_native_pcell_lib` | **yes** (issue #11790) — handled like `ihp-sg13g2`. Its `pycell4klayout-api` is a symlink into the sibling `ihp-sg13g2` tree, so an install without that sibling reports the shim missing. |
| `gf180mcuC` (open_pdks) | no `python/`; packages `cells`, `klayout_api_cells`, `sealring_cells` under `libs.tech/klayout/tech/pymacros/` | PDK's `gf180mcu.lym` puts that dir on `sys.path` | per package; failures land in `unavailable` |
| `gf180mcuD` (open_pdks) | yes — libraries `gf180mcu_klayoutapi` and `gf180mcu_sealring` loaded in a reported probe (open_pdks `f6eeac7dad08`; which directory they sit in was not recorded) | — | per package: that probe also reported another package `unavailable`, yet those two loaded (31 cells and 1 cell). Not the same as the volare build below |
| `gf180mcuD` (volare) | **no** `python/` or `tech/pymacros/` | — | n/a (`--list-pdk-pcells` enumerates empty, exit `0`) |

**IHP's library and technology names** (issue #11790). `--pdk-pcell` takes the
*registered library* name, not the package name:

```bash
klt gen --pdk ihp-sg13cmos5l --pdk-pcell SG13_dev/cap_cmomi \
  --params '{"w":"30u","l":"30u"}' -o cap.gds --format json
```

IHP binds these libraries to the KLayout *technology* (`sg13cmos5l`, `sg13g2`)
rather than the install's variant name (`ihp-sg13cmos5l`, `ihp-sg13g2`). klt
selects a library bound to either, and skips one bound to any other technology.
Under one library name, a library bound to the variant wins over one bound to
the family, and either wins over an unbound one. No `PYTHONPATH` or layout
technology needs to be set.

`cni` must come from the selected install (a symlink to the same directory
counts). One found elsewhere, such as on `PYTHONPATH` or already imported from
another root, is reported `unavailable`; start a fresh Python process with the
PDK you want. klt loads every part of `cni` from that one directory, so a module
missing there is reported missing rather than taken from a later path, and a
refused shim directory is not left on `sys.path`.

Anything a vendor PCell package prints while loading or drawing (for example
IHP's `Python package 'psutil' not found!` warning) goes to **stderr**, so
`--format json` output on stdout stays parseable. `logging` handlers and levels
that existed before such a call are restored after it, and a handler the vendor
bound to the captured stream is removed, so your own later records still arrive.

Checked against IHP-Open-PDK `f7bca326` with its pinned submodules, both
processes: the libraries list, and every cell draws with its default
parameters. No drawn cell was run through DRC.

IHP's PCell wrapper catches its own draw errors and only prints them. A value
it rejects can therefore give an **empty cell with exit `0`** and the vendor
traceback on stderr, so check `bbox_um` (an empty cell has `x1 < x0`).

A package that cannot be imported here is reported, never guessed at:

- `--list-pdk-pcells` lists it under `unavailable` with the missing module
  **named**, and still reports every library that *did* load. One unloadable
  package must not hide the rest, and "this PDK ships PCells but needs `X`
  installed" is precisely what the enumeration exists to answer.
- `--pdk-pcell` fails with an **application error** (exit `1`) naming the
  missing module, since there it is fatal. Never a traceback.

For a genuine third-party PyPI dependency (sky130A's `gdsfactory`), the fix is
always to install the named module into the environment (per the PDK's own
setup docs), not for klt to ship a copy of it — klt does not vendor or
reimplement arbitrary vendor dependencies as a matter of course. A PDK-bundled
compat shim klt already knows how to reach (IHP's `cni`, above) is a
narrow, deliberate exception to that rule: it is a small, per-package-name
`sys.path` hint table, not a vendored copy of the shim itself. See
[`unavailable[].reason`](#--list-pdk-pcells-json) below for how the two cases
are told apart when a package still fails to load.

### `--list-pdk-pcells` JSON

```json
{
  "schema_version": 1,
  "pdk": { "name": "ihp-sg13g2", "variant": "ihp-sg13g2", "version": null },
  "pcell_lib_dir": "/…/ihp-sg13g2/libs.tech/klayout/python",
  "searched_dirs": ["/…/ihp-sg13g2/libs.tech/klayout/python", "/…/ihp-sg13g2/libs.tech/klayout/tech/pymacros"],
  "libraries": [
    {
      "library": "SG13_native_pcell_lib",
      "package": "sg13g2_native_pcell_lib",
      "description": "SG13G2 Native PCells",
      "cells": [
        {
          "name": "Via",
          "params": [
            { "name": "w", "type": "double", "default": 1.0, "description": "Width (um)", "hidden": false, "settable": true, "choices": [] }
          ]
        }
      ]
    }
  ],
  "unavailable": [
    { "package": "sg13g2_pycell_lib", "missing_dependency": "cni", "reason": "requires the PDK's own bundled compat shim 'cni' (normally vendored at 'pycell4klayout-api', next to 'sg13g2_pycell_lib'), but that directory is missing or appears empty in this install -- likely an uninitialized git submodule. This is a compat shim the PDK itself vendors, not a third-party PyPI dependency klt would need to add." }
  ]
}
```

The example above is the specific `ihp-sg13g2` case where `pycell4klayout-api`
checked out empty (a release tarball, or an uninitialized git submodule). On a
fully-provisioned install (`git submodule update --init --recursive`) `cni`
imports and `sg13g2_pycell_lib` loads instead — see the table above (issue
#1630). A genuinely missing third-party dependency (sky130A's `cells` needing
`gdsfactory`) keeps the original, simpler message:
`{ "package": "cells", "missing_dependency": "gdsfactory", "reason": "requires
Python module 'gdsfactory', which is not importable in this environment" }`.

- `pcell_lib_dir` — the first existing of `libs.tech/klayout/python` then
  `libs.tech/klayout/tech/pymacros`, or `null` when the PDK ships neither.
- `searched_dirs` — the candidate directories probed, in order (empty when the
  PDK has no `klayout` asset dir), so "not shipped" is distinguishable from
  "not found". The text output lists them when nothing matched. A PDK with no such directory returns
  `libraries: []`, `unavailable: []` and exit `0` — a successful "this PDK
  ships none", never an error.
- `library` — the name the vendor's own `pya.Library.register()` call used.
  This, not the Python package name, is the `<library>` half of
  `--pdk-pcell <library>/<cell>`. `package` reports which Python package it
  came from.
- `params[].type` — as for `--list` (`int`, `double`, `string`, `bool`,
  `list`), plus `layer`, `shape`, `callback`, and `none` for the KLayout PCell
  parameter types no klt built-in generator declares.
- `params[].settable` — `false` for a `shape`/`callback`/`none` parameter,
  which has no JSON spelling. Such a parameter cannot be set from `--params`
  (the vendor's default is used); setting one anyway is an application error.
- `params[].hidden` — the vendor's own `hidden` flag. Unlike `--list`, hidden
  parameters are **reported** rather than filtered: they are the vendor's
  implementation detail, not klt's, and a headless caller may still need to
  see them.
- `params[].default` — the vendor's default, rendered as JSON. A `layer`
  default becomes KLayout's own `"<layer>/<datatype>"` string (e.g. `"67/20"`),
  which is exactly the spelling `--params` accepts back.
- `params[].choices` — the values the vendor declaration offers for this
  parameter (KLayout's `choice_values()`), rendered as JSON; `[]` when it
  offers none. A `list` parameter with a non-empty `choices` is a **choice
  parameter**: `--params` selects a choice by passing that value itself, in
  the spelling `choices` lists it (`"volt": "6V"`), and accepts nothing else
  for it — see [Choice parameters](#choice-parameters). For every other type
  `choices` is reported for information only; the type check is unchanged.
- `unavailable[].reason` — distinguishes four causes, never the same generic
  import-error text:
  - a genuinely **missing third-party PyPI dependency** (issue #1535,
    `missing_dependency` non-`null`): `"requires Python module '<name>', which
    is not importable in this environment"` — klt does not vendor or
    reimplement it; install it per the PDK's own setup docs.
  - an **empty or near-empty vendored git-submodule directory** (issue
    #1610) nested inside the failing package's own directory tree (a
    subdirectory that exists but has no files, or whose only file is an
    empty/comment-only `__init__.py`-shaped stub — the on-disk signature of
    an uninitialized git submodule): `"vendored submodule directory
    '<package>[/<subpath>]' appears empty -- PDK was likely installed from a
    release tarball that does not include git submodule contents"`.
  - a **PDK-bundled compat shim that is missing or empty at its own,
    separate expected location** (issue #1630 — e.g. `sg13g2_pycell_lib`'s
    `pycell4klayout-api`, which sits *beside* the package rather than nested
    inside it): `"requires the PDK's own bundled compat shim '<module>'
    (normally vendored at '<path>', next to '<package>'), but that directory
    is missing or appears empty in this install -- likely an uninitialized
    git submodule. This is a compat shim the PDK itself vendors, not a
    third-party PyPI dependency klt would need to add."` — the fix here is
    the same re-fetch-with-submodules fix as the previous case, never a
    third-party `pip install`.
  - a **package that reads `USER` when it is imported, with no `USER` set
    and no account entry for the process's uid** (issue #10500 — open_pdks
    gf180mcu's `klayout_api_cells`, whose eFuse module evaluates
    `os.environ["USER"]` at module scope): `"KeyError: 'USER' -- the package
    reads the USER environment variable when it is imported, USER is unset,
    and no account name could be looked up for this process to supply one;
    set USER to the local service account name and retry"`. This is the
    fallback. When `USER` is unset, klt supplies the process's account name
    (Python's `getpass.getuser()`) while each vendor package loads and
    removes it again afterwards, so the library loads as it does in a login
    shell; the reason appears only where that lookup fails, such as a
    container running under a uid with no passwd entry. A `USER` the caller
    sets is passed through unchanged.

  See
  [`klt pdk pcell-check`'s "The `reason` string" section](pdk.md#the-reason-string-missing-dependency-vs-empty-vendored-directory)
  for the full breakdown and the fix for each case; both `--list-pdk-pcells`
  and `klt pdk pcell-check` render the identical `reason` text since they
  share the same underlying `list_pdk_pcells` function.

### `--pdk-pcell` response

The response is the **same envelope** a built-in generator emits (so an
existing [`klt gen-compose`](gen-compose.md) block consumer needs no change),
plus one additive `pdk_pcell` object:

```json
{
  "generator": "SG13_native_pcell_lib/Via",
  "pdk_pcell": { "library": "SG13_native_pcell_lib", "cell": "Via", "package": "sg13g2_native_pcell_lib" },
  "cell_name": "Via_0",
  "…": "as documented under `Response` above"
}
```

- `generator` is `"<library>/<cell>"`, and `cell_name` defaults to
  `<cell>_0`. A `--cell-name` equal to the vendor cell name is refused with
  an application error (exit `1`): the vendor child keeps its own name, so
  the top and the child would collide (issue #6128).
- `dbu_um` is the PDK's required *stream* dbu, resolved exactly as for a
  built-in generator (see "Output database unit (dbu)": gf180mcu writes
  `0.001` even though its tech LEF declares `DATABASE MICRONS 2000`, issue
  #8845; a family with no requirement uses its tech LEF's unit), so a
  `--pdk-pcell` block and a built-in block resolved against the same PDK
  agree by construction.
- `device_count` is always `1` and `ports` is always `[]`: a vendor PCell is
  instantiated as an **opaque** cell. klt does not interpret its geometry to
  infer devices or pins — doing so would be exactly the "transcribe a vendor
  artifact" step this feature removes. `drc_hints.notes` carries a line saying
  so; `drc_hints.min_spacing_um` and `matched_group_id` are `null` and
  `snapped_to_grid` is `false` for the same reason. The one exception is a
  cell with a klt-owned post-draw correction (the
  [gf180mcu 10 V cells](#gf180mcu-10-v-drain-extended-devices)), whose
  `pdk_pcell` object additionally carries `source` and `substitute`.
- `--params` names the *vendor's* parameters, type-checked against the
  vendor's own declaration. Every parameter the request does not name keeps
  the vendor's default, resolved by KLayout itself — klt never restates a
  vendor default. klt refuses three kinds of request on the vendor's behalf,
  all for gf180mcu draws that may never return: a [diode size below the
  measured limits](#gf180mcu-diode_dw2ps-and-diode_pw2dw-minimum-l-and-w), a
  [negative array or finger count](#negative-counts-on-gf180mcu-cells), and a
  [non-positive gate length on a guard-ring
  FET](#non-positive-gate-length-on-gf180mcu-nfet-and-pfet-with-a-guard-ring).
  The diode and gate-length checks read an omitted parameter at that default.
  The names are the vendor's as well, and one pair is easy to
  misread: every gf180mcu resistor PCell (`ppolyf_u_high_Rs_resistor`,
  `metal_resistor`, …) describes its `l` as "Width" and its `w` as "Length".
  The descriptions are the ones to follow: `ppolyf_u_high_Rs_resistor` with
  `{"l": 12, "w": 2}` extracts as a resistor 2 µm long and 12 µm wide, and
  with `{"l": 2, "w": 12}` as one 12 µm long and 2 µm wide. Check
  `--list-pdk-pcells`' `description` before sizing one.

### PDK-variant environment variable

A vendor PCell library is written to be loaded by the PDK's own KLayout
autoload macro, and that macro can set process state the PCells then read.
gf180mcu's `cap_mim` and `metal_resistor` read `GF_PDK_OPTION` — the
variant's option letter — while drawing, to refuse a stack option the variant
does not offer. The macro sets it; klt imports the packages without running
the macro, so with the variable unset those two cells used to fail with
`KeyError: 'GF_PDK_OPTION'`.

`--pdk-pcell` supplies the variable from the variant `--pdk` resolved (issue
#10492), so the caller exports nothing:

| Family | Variable | Value |
| --- | --- | --- |
| `gf180mcu` | `GF_PDK_OPTION` | the letter that ends the variant name: `D` for `gf180mcuD`, `A` for `gf180mcuA` |

- **Only when it is unset.** A value already in the environment is left alone
  and reaches the PCell unchanged. If it differs from the resolved variant's
  (`GF_PDK_OPTION=C` with `--pdk gf180mcuD`), the cell is still drawn for the
  exported option, and `warnings` carries one entry naming both values.
- **Only for the draw.** klt removes the value it supplied as soon as the
  vendor has drawn, so nothing stays in the process environment and a later
  draw for another variant gets that variant's own value.
- **Nothing is guessed.** A variant name that is not the family name plus one
  letter gets no value, and a PCell that reads the variable fails as before.
- **A failed draw names it.** When a gf180mcu PCell fails while drawing, the
  error message ends with the variable, the value the PCell saw and where
  that came from: `klt set GF_PDK_OPTION=A for this draw, from PDK variant
  'gf180mcuA'`, or the exported value next to the one the variant corresponds
  to. The vendor's own reason is the `ERROR:` line on stderr (`Current stack
  (A) doesn't allow this option`).
- **The vendor draws for it, or nothing is written.** KLayout keeps a
  library's PCell variant for as long as any layout in the process uses it,
  keyed by the PCell and its parameters only, and answers a matching request
  from that variant without running the vendor code again — so the variable
  is not read, whatever it holds. This only arises in one process that keeps
  a layout alive across requests (the Python API, an embedding application);
  one `klt gen` run holds none. There, a request that would reuse a live
  variant succeeds only if a live klt layout holds a validated draw for the
  same option and the proposed geometry matches its static copy of the cell
  hierarchy. Refreshing the vendor library can redraw the same cell under a
  different option. If klt cannot verify the geometry, it exits `1` with
  `… was not drawn …` before writing a file. Release the layout holding the
  shared variant or run the request in a fresh process.

The value is the resolved variant's, where the PDK's macro assumes `D`
whichever variant it was loaded for. Under `--pdk gf180mcuA` a `MIM-A`
`cap_mim` draws and a `MIM-B` one is refused; an assumed `D` would have done
the opposite. `--list-pdk-pcells` does not mark which cells read the variable
— klt does not inspect vendor code — and every gf180mcu draw gets it.

### Negative counts on gf180mcu cells

`klt gen --pdk-pcell` refuses a negative array or finger count on a
`gf180mcu_klayoutapi` cell with an application error (exit `1`), before the
vendor's draw starts and with no file written (issue #10730):

| Parameter | Cells |
| --- | --- |
| `array_x`, `array_y` | the 12 resistors, `metal_resistor` included, and `efuse` |
| `nf` | `nfet`, `pfet`, `nfet_06v0_nvt` |

The vendor's code hands these counts to KLayout, which reads a negative one as
a very large one: on the resistors and FETs the draw never returned and kept
allocating memory. (`efuse` fails on open_pdks `f6eeac7` whatever its
parameters.) The error names each negative parameter and its value:

```json
{ "schema_version": 1, "error": { "command": "gen", "message": "PDK PCell 'gf180mcu_klayoutapi/nplus_u_resistor': params.array_x=-1 must not be negative -- KLayout reads a negative count as a very large one, so the vendor's draw may never return (issue #10730)" } }
```

Counts of `0` and above are passed to the vendor unchanged. klt does not limit
how large a count may be, and does not check counts in other PCell libraries.

### Choice parameters

A vendor `list` parameter whose `--list-pdk-pcells` entry carries a non-empty
`choices` is a **choice parameter**. gf180mcu declares several this way —
`volt` and `bulk` on `nfet`/`pfet`, `volt` on the `cap_nmos_*` cells,
`res_type` on the resistors — as a `TypeList` plus `add_choice(...)`, and its
`produce_impl` compares the parameter against a choice value
(`if self.volt == "6V"`). KLayout forwards such a parameter to the vendor
unchecked, so `--params` selects a choice by passing **that value itself**:

```json
{ "volt": "6V" }
```

Anything else is an application error (exit `1`) naming the parameter and
listing its choices, and no GDS is written: the array a `list` parameter
otherwise takes (`{"volt": ["6V"]}`), a value that is not a choice
(`{"volt": "9V"}`), or a value of another JSON type. The array is refused
rather than forwarded because the vendor would receive a list that equals
none of its choices and would silently draw its **default-choice** device —
a 6 V `nfet` requested as `{"volt": ["6V"]}` came back with geometry
identical to the no-`volt` default, no `Dualgate` marker and
`"warnings": []` (issue #9390). A `list` parameter whose `choices` is `[]`
still takes a JSON array unchanged.

A request is matched against each choice **as `choices` lists it**, and a match
hands the vendor **its own declared value**, not your spelling of it:

- a choice that is not a JSON value is listed as a string and requested by that
  string — a layer choice `LayerInfo(9, 1)` is listed `"9/1"`, requested
  `{"mode": "9/1"}`, and the vendor receives the `LayerInfo`. A request for any
  *other* choice of that parameter is unaffected by it;
- numbers match by value and arrive in the declared type — `{"count": 5.0}`
  selects the declared integer `5` and the vendor receives the integer `5`;
- a JSON boolean is never a number, at any depth — `true` does not select the
  choice `1`, and `[true]` does not select `[1]`.

```bash
# What does this PDK ship, and what do those cells take?
$ klt gen --list-pdk-pcells --pdk ihp-sg13g2 --format json

# Instantiate one of them.
$ klt gen --pdk-pcell SG13_native_pcell_lib/Via --params '{"w": 1.5}' \
    --pdk ihp-sg13g2 -o output/via.gds --format json
```

### Non-positive gate length on gf180mcu `nfet` and `pfet` with a guard ring

`klt gen --pdk-pcell` refuses `gf180mcu_klayoutapi/nfet` and
`gf180mcu_klayoutapi/pfet` with an application error (exit `1`) when the
request has `bulk` set to `"Guard Ring"`, no `volt`, and `l` ≤ 0 — before the
vendor's draw starts and with no file written (issue #10768). The error names
`l` and its value:

```json
{ "schema_version": 1, "error": { "command": "gen", "message": "PDK PCell 'gf180mcu_klayoutapi/nfet': params.l=-2 um must be positive with bulk 'Guard Ring' and volt unset -- the vendor raises l to its minimum only when volt is set, and without that a non-positive l can turn its guard-ring contact count negative, which KLayout reads as a very large one, so the draw never returns (issue #10768). Pass a positive l, or set volt" } }
```

The vendor cell raises `l` to the cell's minimum only when `volt` names one
of its choices. With `volt` unset a non-positive `l` reaches the draw as
given, and the guard ring's horizontal contact count is derived from `l`. On
open_pdks `gf180mcuD` revision `f6eeac7`, a guard-ring `nfet` requested with
`l` = -2 µm and no `volt` stayed inside the vendor's draw routine at full
CPU, writing no file and printing nothing. Where that starts depends on the
other parameters (`nf` = 1 from `l` = -1.8 µm down, `nf` = 5 already at
`l` = -1 µm), so klt refuses every `l` ≤ 0 in this configuration; `l` = 0
and `l` = -1 at the default `nf` used to draw a file, which is not a device
either. klt sets no time limit on a vendor draw.

This length check lets these requests through:

| Request | Why |
| --- | --- |
| `l` > 0, or `l` omitted (the vendor's default is 0.28 µm) | a positive length |
| any `l` with `volt` set (`"3.3V"`, `"5V"` or `"6V"`) | the vendor raises `l` to the cell's minimum before drawing |
| any `l` with `bulk` `"Bulk Tie"` or `"None"`, or `bulk` omitted | the vendor draws no guard ring |

Apart from the [minimum diode
sizes](#gf180mcu-diode_dw2ps-and-diode_pw2dw-minimum-l-and-w), klt checks no
length or width on any other gf180mcu cell or in any other PCell library.

```bash
# Refused: exit 1, no file.
$ klt gen --pdk gf180mcuD --pdk-pcell gf180mcu_klayoutapi/nfet \
    --params '{"bulk":"Guard Ring","l":-2}' -o n.gds --format json

# Drawn: a positive length.
$ klt gen --pdk gf180mcuD --pdk-pcell gf180mcu_klayoutapi/nfet \
    --params '{"bulk":"Guard Ring","l":1}' -o n.gds --format json
```

## Text format

The default `text` format prints a short summary. It is intended for human
eyes and its exact layout is **not** part of the contract — parse the JSON
instead.

```
$ klt gen resistor_strip --pdk sky130A -o res_strip_0.gds
generator: resistor_strip
cell_name: resistor_strip_0
gds_path: res_strip_0.gds
pdk: sky130A (open_pdks 0fe599b)
dbu_um: 0.001
bbox_um: (0.0, 0.0) - (9.68, 0.42)
device_count: 4

ports:
  P1  x=0.0  y=0.21  width=0.42  dir=180
  P2  x=9.68  y=0.21  width=0.42  dir=0
```

## Exit codes and errors

| Exit code | Meaning |
| --------- | ------- |
| `0` | Generation succeeded (or `--list`/`--list-pdk-pcells` succeeded); `gds_path` was written and the report above is on stdout. |
| `1` | Application error — unknown generator name, a malformed (not `<library>/<cell>`) or unknown `--pdk-pcell` value, a PDK PCell package that cannot be imported in this environment, unresolvable PDK, invalid/out-of-range `params`, or the `options.output` directory does not exist. |
| `2` | Usage error — no generator name given and no mode flag passed, two mode flags at once (`--list`/`--list-pdk-pcells`/`--pdk-pcell`), a positional generator name alongside `--pdk-pcell`, or a bad `--format` value (from argparse or this command's own usage check). |

No third "partial success" code is defined at phase 1, unlike `klt drc`'s
`3` — a generator either produces a cell or it doesn't (see the spike's
"Proposed exit codes" section, which flags this as an open question for a
future phase if a generator family ever needs one).

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

On error, a concise message is written to **stderr** and nothing is written
to stdout (and no GDS/OASIS file is written). No Python traceback is printed.

- `--format text` (default): a plain-text line prefixed `klt gen:`.
- `--format json`: the documented JSON error envelope (see
  [`docs/json-contract.md`](../json-contract.md)):

  ```json
  { "schema_version": 1, "error": { "command": "gen", "message": "unknown generator 'bogus' -- available: resistor_strip (see `klt gen --list`)" } }
  ```

This applies to **this command's own** usage checks too (no generator name
with no mode flag; a generator name alongside `--pdk-pcell`): under
`--format json` they emit the same envelope, and still exit `2` rather than
`1` (issue #2029). Only argparse's usage errors — a bad `--format` value,
two mode flags at once — stay plain text in both formats, per the carve-out
in [`docs/json-contract.md`](../json-contract.md).

KLayout's stream reader also writes `Warning: ...` lines to file descriptor
1 when it warns about a PDK library — the `sg13g2` HBT library behind
`bjt_array`, the fixed-cell library behind `cap_vpp_array` and `pdk_cell`.
`klt gen` forwards them to **stderr** for the duration of the read (issue
#9539): they are diagnostics, not errors — the report on stdout and the
exit code are unchanged, and under `--format text` the same lines are on
stderr.

## Worked example

```bash
# What generators are available, and what do they take?
$ klt gen --list

# Generate a 3-unit resistor strip against an installed sky130A PDK:
$ klt gen resistor_strip --params '{"num": 3, "length_um": 1.5}' \
    --pdk sky130A -o output/res_strip.gds --format json

# A 2x2 common-centroid matched MOS array on sky130A, then verify it's
# DRC-clean:
$ klt gen mos_array --pdk sky130A -o output/mos_array.gds --format json
$ klt drc output/mos_array.gds --deck sky130

# Generate the same MOS array with default parameters on gf180mcu and check
# it with the gf180mcu deck:
$ klt gen mos_array --pdk gf180mcuC -o output/mos_array_gf180.gds
$ klt drc output/mos_array_gf180.gds --deck gf180mcu

# A guard-ringed differential pair, current-mirror-labelled:
$ klt gen diff_pair --params '{"mirror": true, "splits": 2}' \
    --pdk sky130A -o output/current_mirror.gds --format json

# A matched vertical-PNP array on gf180mcu (draws the DRC_BJT device mark),
# then verify it's DRC-clean including the bipolar mark-layer rule:
$ klt gen bjt_array --pdk gf180mcuD -o output/bjt_array.gds --format json
$ klt drc output/bjt_array.gds --deck gf180mcu

# A grounded-gate ESD clamp on gf180mcu (draws the Dualgate device mark and
# an unsalicided ballast region), then verify it's DRC-clean:
$ klt gen esd_device --params '{"fingers": 8, "salicide_block": true}' \
    --pdk gf180mcuD -o output/esd_device.gds --format json
$ klt drc output/esd_device.gds --deck gf180mcu
```

## See also

[`klt gen-compose`](gen-compose.md) places a set of already-generated `klt
gen` blocks (each block's own JSON response, from this command's `--format
json` output) into one composed cell — a single horizontal row, with
two-pin point-to-point routing between named ports, per
[`docs/design/gen-composition-spike.md`](../design/gen-composition-spike.md).
Verified end to end against a real sky130 5T OTA (a `diff_pair` +
`diff_pair` (`mirror: true`) + `mos_array` composition) through `klt
extract`/`klt lvs`/`klt sim` — see `gen-compose.md`'s worked example and
"Known limitations" section.

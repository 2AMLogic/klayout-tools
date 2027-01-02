# `klt mom`

Quasi-static **capacitance** extraction via the Method of Moments (MoM):
discretise conductor surfaces from a GDSII/OASIS layout, fill the
potential-coefficient matrix, and solve for the Maxwell capacitance matrix.
Phase 0/1 of the Method-of-Moments epic ([#701](https://github.com/2AMLogic/klayout-tools/issues/701)),
delivered by [#718](https://github.com/2AMLogic/klayout-tools/issues/718).
This command's own bar is "produces a numeric capacitance-matrix result".
How close those numbers are to the true answer is a separate question,
answered by [`docs/design/mom-validation.md`](../design/mom-validation.md)
([#719](https://github.com/2AMLogic/klayout-tools/issues/719)): the solver is
checked against the parallel-plate and coaxial closed forms and shown to
converge under mesh refinement. Read it before trusting a number from here —
in particular for what `panel_size_um` you need for a given accuracy.

`klt mom` can also, optionally (`compute_inductance: true` in the spec file),
extract **partial inductance and DC resistance** via PEEC (Partial Element
Equivalent Circuit) filaments — Phase 1a of the same epic, delivered by
[#797](https://github.com/2AMLogic/klayout-tools/issues/797). This is a
separate, opt-in solve path with its own (narrower) geometric scope — see
"PEEC inductance/resistance" below — validated the same way, against
closed-form straight-wire and two-wire-loop inductance oracles (see
`docs/design/mom-validation.md`'s "Inductance/resistance" section).

`klt mom` can additionally, optionally (a non-empty `frequencies_hz` in the
spec file), sweep a **frequency-domain, full-wave** solve — with a retarded
Green's function, rather than the quasi-static kernel the capacitance and
PEEC solves above use — reporting each conductor pair's complex partial
impedance at every requested frequency, plus (for the canonical
two-conductor case) the transmission-line segment's characteristic impedance
and propagation constant. This is Phase 2a of the same epic, delivered by
[#893](https://github.com/2AMLogic/klayout-tools/issues/893) — see
"Full-wave frequency sweep" below.

`klt mom` can further, optionally (a two-entry `ports` array in the spec
file, alongside `frequencies_hz`), report **de-embedded S-parameters** —
turning the full-wave solve's raw partial-impedance/characteristic-impedance
output into the standard RF two-port network representation, referenced to
a chosen pair of reference planes and reference impedances. This is Phase 2b
of the same epic, delivered by
[#894](https://github.com/2AMLogic/klayout-tools/issues/894) — see "Port
definition and de-embedding" below. On a lone series winding the same
`ports` array instead reports a **two-port winding result** — S-parameters,
port Q, its peak and the self-resonant frequency, from the series impedance
and the layered shunt combined — delivered by
[#10061](https://github.com/2AMLogic/klayout-tools/issues/10061); see
"Two-port winding result" below.

```
klt mom <file> <spec> [--top <cell>] [--format text|json] [--touchstone <path>]
```

- `<file>` — path to a GDSII (`.gds`) or OASIS (`.oas`) layout file.
- `<spec>` — path to a JSON **spec file** (see "Spec file" below): the
  stackup mapping GDS layers to electrical conductors, the background
  permittivity, and the discretisation panel size.
- `--top` — top cell to discretise when the stream has more than one
  (**required** in that case — unlike `klt layers`, which defaults to
  summing across every top cell, `klt mom` needs exactly one root to
  discretise and errors otherwise).
- `--format` — `text` (default, a human-readable matrix table) or `json`.
- `--touchstone <path>` — additionally write a standard 2-port Touchstone
  (`.s2p`) file to `<path>`, from the report's `full_wave_sweep`
  S-parameters (issue #1518). A courtesy side artifact independent of
  `--format`, same convention as `klt trajectory`'s `--plot`. Requires a
  two-entry `ports` array (and non-empty `frequencies_hz`) in the spec
  file — see "Exporting Touchstone (`.s2p`)" below.

The command is headless (`klayout.db` batch API only, no GUI) and safe to
run in CI, **except** that it additionally requires the `klt_mom_native`
Rust extension to be built and importable — see "Building the native
extension" below.

## Why Rust

This is the first Rust component in klayout-tools. Surface discretisation,
the dense potential-coefficient matrix fill, and its linear solve are
numerically hot in a way pure-Python is a poor fit for — the same rationale
`docs/ARCHITECTURE.md`'s "Rewrite rule" gives for moving hot paths to Rust
once they are a measured bottleneck. Unlike most of this repo's engines
(KLayout wrapped for geometry, `ngspice` wrapped for simulation), there is no
existing open-source engine being wrapped here: this is a fresh, purpose-built
BEM/MoM core, intended (per epic #701) to also serve as a second, independent
oracle to cross-check against the sibling [geode-fem](https://github.com/rjwalters/geode-fem)
FEM/DG solver once that integration lands.

## Architecture

- **`native/mom/`** — the Rust crate (`klt-mom-native`), built as a
  `maturin`-managed [pyo3](https://pyo3.rs/) extension module importable as
  `klt_mom_native`. It is a standalone Python project (its own
  `Cargo.toml` + `pyproject.toml`, `maturin` as its PEP 517 build backend)
  rather than folded into the top-level `pyproject.toml`'s `hatchling`
  build — every other `klt` command's packaging is unaffected by this
  change, and future Rust engines get the same `native/<engine>/`
  convention. The top-level `pyproject.toml` reaches it through a PEP 735
  `[dependency-groups] mom` group plus `[tool.uv.sources]`, so it is
  checkout-local and never lands in the published wheel's metadata (there is
  no `klt-mom-native` on PyPI to install).
- **`src/klayout_tools/mom.py`** — the Python library layer:
  `klayout.db`-based GDS layer extraction (per the spec file's stackup),
  building the request JSON `klt_mom_native.solve_mom_json` expects, and
  shaping its response into this command's documented payload (below).
- **`src/klayout_tools/cli/mom_cmd.py`** — the `klt mom` CLI wiring, through
  the shared `output.py` envelope helpers like every other verb.

### The native extension's own JSON interface

`klt_mom_native.solve_mom_json(request_json: str) -> str` is documented in
`native/mom/src/contract.rs`'s `MomRequest`/`MomResponse` structs. It is a
narrower, Rust-internal contract (axis-aligned box lists in micrometers —
plus, per conductor, the exact outlines of its non-box shapes
([#9434](https://github.com/2AMLogic/klayout-tools/issues/9434)) — and a
background permittivity and, optionally, the `dielectric_stack` of
"Dielectric and substrate layers" below, in; a capacitance matrix, out) —
the Python layer
above is what turns real GDS geometry into that request and wraps the
response into `klt`'s shared envelope (`docs/json-contract.md`). Consumers of
`klt mom` should use the CLI/`run_mom()` contract documented below, not call
the native extension directly.

## Building the native extension

`klt mom` requires the `klt_mom_native` extension to be built once per
environment (it is not (yet) published as a prebuilt wheel). Building it
needs a Rust toolchain (`cargo`/`rustc`) — which is exactly why it is
**optional** rather than a hard dependency: every other `klt` verb stays
installable with no Rust toolchain in sight.

### Checking availability

`klt mom --help` ends with a `native solver:` section that says whether
`klt_mom_native` is `available` or `unavailable` in the interpreter running
`klt`, and names that interpreter. It needs no layout or spec file and exits
`0` either way. When unavailable, it also shows why the import failed (missing
module, or a binary the loader rejects) and prints an install command using
the matching source.

### From an installed build

Building from source needs:

- a Rust toolchain (`cargo`/`rustc`, from <https://rustup.rs>) on `PATH`;
- `git` on `PATH` when fetching the source from GitHub. pip or uv fetches
  the source at the recorded commit and installs the `maturin` build backend.

When the build records a commit, run the command that `klt mom --help`
prints. It installs from that commit into the interpreter running `klt`.

```bash
/path/to/klt/python -m pip install --force-reinstall \
  "klt-mom-native @ git+https://github.com/2AMLogic/klayout-tools@<commit>#subdirectory=native/mom"
```

In an environment without pip, help prints the equivalent
`uv pip install --python /path/to/klt/python --reinstall-package klt-mom-native ...`
command. Both commands replace an existing installation whose binary fails
to load. Run `klt mom --help` again to confirm it reports `available`.

If the build has no recorded commit, unpack the source archive used to build
it and run the command printed by help from the archive root. The command
installs from `./native/mom`. If the matching source is unavailable, install
`klayout-tools` and the extension from the same known checkout or revision.

`uv tool upgrade` or `uv tool install --reinstall` rebuilds a tool
environment and can drop a package added that way. To record it as part of
the tool, or to use `uvx` (whose environments are cached and disposable),
pass the same requirement with `--with`. Take both values from one
`klt version --format json` report, so the two builds match: `<commit>` is its
`git_commit` and `<reinstall_spec>` is its `reinstall_spec`. This recipe
requires both fields to be populated. If either is missing, pick a known
revision for `<commit>` and use
`git+https://github.com/2AMLogic/klayout-tools@<commit>` as `<reinstall_spec>`.

```bash
uv tool install --reinstall "<reinstall_spec>" \
  --with "klt-mom-native @ git+https://github.com/2AMLogic/klayout-tools@<commit>#subdirectory=native/mom"

uvx --from "<reinstall_spec>" \
  --with "klt-mom-native @ git+https://github.com/2AMLogic/klayout-tools@<commit>#subdirectory=native/mom" \
  klt mom --help
```

To confirm the solver runs, save this as `plate.py`, run it with the same
interpreter, then solve the two plates it writes:

```python
import json

import klayout.db as kdb

layout = kdb.Layout()
cell = layout.create_cell("TOP")
for layer in (1, 2):  # two 10 um x 10 um plates
    cell.shapes(layout.layer(layer, 0)).insert(kdb.Box(0, 0, 10000, 10000))
layout.write("plates.gds")

stackup = [
    {"layer": "1/0", "conductor": "top", "z0_um": 1.0, "z1_um": 1.0},
    {"layer": "2/0", "conductor": "bottom", "z0_um": 0.0, "z1_um": 0.0},
]
with open("plates.mom.json", "w") as handle:
    json.dump({"background_permittivity": 3.9, "stackup": stackup}, handle)
```

```bash
/path/to/klt/python plate.py
klt mom plates.gds plates.mom.json
```

### From a repo checkout

```bash
# From a repo checkout, with a Rust toolchain installed. `mom` is a PEP 735
# dependency group in the top-level pyproject.toml, resolved from native/mom/
# via [tool.uv.sources]; uv drives maturin to compile and install it.
uv sync --extra dev --group mom
uv run klt mom plates.gds plates.mom.json
```

Equivalently, without uv:

```bash
pip install maturin   # or: uv tool install maturin
cd native/mom
maturin develop --release   # builds + installs into the active venv
```

> **Rebuilding after a Rust change**: the crate's version does not change
> when you edit its source, so `uv sync` will happily reuse the cached wheel
> and your edit will appear to have no effect. Force it with
> `uv sync --extra dev --group mom --reinstall-package klt-mom-native`, or
> use `maturin develop` (which always rebuilds).

> **macOS: don't strip the release build.** `native/mom/Cargo.toml`'s
> `[profile.release]` sets `debug = 1` deliberately. Without it, cargo adds
> `-C strip=debuginfo`, and on Apple `ld` `PROJECT:ld-27037.1` that strip
> produces a `.dylib` that links cleanly and then fails to import with
> `mis-aligned LINKEDIT string pool` (issue #2261). If you hit that error,
> you have overridden the profile — check for `CARGO_PROFILE_RELEASE_DEBUG=0`
> or a `RUSTFLAGS`/`.cargo/config.toml` `-C strip=…` in your environment
> rather than reinstalling the venv, which does not help. Same override, same
> reason, on every crate under [`native/`](../../native/README.md#release-profile-why-every-crate-sets-debug--1).

If `klt_mom_native` cannot be imported, a `klt mom` solve fails cleanly with
exit code `1` and a message pointing back to this section and to
`klt mom --help` — never a bare `ImportError` traceback.

### Running the Rust tests

```bash
cd native/mom
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo test
```

`cargo test` works from the same manifest as the maturin build because
`Cargo.toml` deliberately does **not** enable pyo3's `extension-module`
feature; `native/mom/pyproject.toml`'s `[tool.maturin] features` turns it on
for the wheel build only. (With it always on, the `cargo test` binary has no
interpreter to resolve Python's symbols against and fails to link.)

## Spec file

The spec file is a JSON object:

```json
{
  "background_permittivity": 3.9,
  "panel_size_um": 0.5,
  "stackup": [
    { "layer": "1/0", "conductor": "top",    "z0_um": 1.0, "z1_um": 1.0 },
    { "layer": "2/0", "conductor": "bottom", "z0_um": 0.0, "z1_um": 0.0 }
  ]
}
```

- `background_permittivity` (required unless derivable from
  `stackup_from_pdk`, number) — relative permittivity of the
  top half-space, or of the entire medium for a conductor-only spec. When omitted and
  `stackup_from_pdk` is set, it is derived — see "Deriving a `stackup` from
  an installed PDK" below.
- `panel_size_um` (optional, number, default `0.5`) — target discretisation
  panel edge length in micrometers. Smaller values give more panels (more
  accurate, more expensive); the solver rejects a request whose panel count
  would exceed an internal safety cap (see "Panel-count guard" below) rather
  than risk exhausting memory. **Keep it at or below the smallest
  conductor-to-conductor separation in the geometry** — a coarser value
  breaks the point-collocation fill down and is reported in `warnings` (see
  "Warnings" below).
- `compute_inductance` (optional, bool, default `false`) — opt into the PEEC
  partial-inductance/DC-resistance solve alongside capacitance. See "PEEC
  inductance/resistance" below for the (narrower) geometric scope this
  requires.
- `filament_size_um` (optional, number, default `1.0`) — target PEEC
  cross-section filament edge length in micrometers. Only consulted when
  `compute_inductance` is set; same "smaller is more accurate, more
  expensive" tradeoff as `panel_size_um`.
- `frequencies_hz` (optional, array of numbers, default empty) — opt into
  the frequency-domain full-wave partial-impedance sweep alongside
  capacitance. Each entry is a frequency in Hz (must be positive and
  finite). See "Full-wave frequency sweep" below for the (narrower)
  geometric scope this requires — the same bar-shaped-conductor restriction
  `compute_inductance` uses, independent of whether that is also set.
- `shunt_only` (optional, boolean, default `false`) — with dielectric entries,
  use `frequencies_hz` for the layered shunt sweep alone. This accepts the
  capacitance panel geometries and is incompatible with `ports`.
- `segment_size_um` (optional, number, default `5.0`) — target axial mesh
  segment edge length in micrometers for the full-wave solve. Only
  consulted when `frequencies_hz` is non-empty; same "smaller is more
  accurate, more expensive" tradeoff as `panel_size_um`/`filament_size_um`.
- `stackup` (required unless `stackup_from_pdk` is set, non-empty array) —
  each entry maps one GDS `(layer, datatype)` pair's shapes to an electrical
  conductor's z-extent. **Wins over `stackup_from_pdk` when both are
  present** — nothing already shipped changes.
  - `layer` (string, `"<layer>/<datatype>"`) — the GDS layer/datatype to
    read shapes from.
  - `conductor` (string) — the electrical node name. **Multiple entries may
    share the same `conductor` name** — their shapes merge into one
    electrical conductor. This is how a conductor spread across several GDS
    layers (e.g. a coax-style shield's four wall segments, each its own
    layer) is expressed as a single node; see "Worked example: coax" below.
    (`compute_inductance: true`/`frequencies_hz` can also merge several
    boxes into one PEEC-eligible conductor this way, *provided* every box
    shares one current-flow axis with every other box in the request — see
    "PEEC inductance/resistance"'s "bar-shaped-conductor MVP restriction".
    The coax shield's own four walls do not satisfy that — see "Worked
    example: coax" below.)
  - `z0_um`/`z1_um` (numbers) — the conductor's z-extent at this layer.
    `z0_um == z1_um` models an idealised zero-thickness flat plate (the
    common case for a simple parallel-plate test); `z1_um > z0_um` models a
    conductor with real thickness (all six faces of the resulting
    rectangular prism are discretised).
  - `conductivity_S_per_m` (optional, number) — the conductor's bulk
    conductivity, siemens per meter. **Required** (and used only) when
    `compute_inductance` is set, to compute this conductor's DC resistance.
    If several `stackup` entries share a `conductor` name, they must agree
    on this value everywhere it is set (a `conductor`'s conductivity cannot
    differ by layer).
  - An entry that names **no** `conductor` is not a conductor mapping at all
    but a dielectric layer of the substrate stack — see "Dielectric and
    substrate layers" below.

Every shape on a `stackup` entry's GDS layer, within the selected top cell,
contributes its **axis-aligned bounding box** to the capacitance solve — not
its exact outline. For that solve a non-rectangular or rotated shape is
discretised as its bbox, not its true footprint: a known simplification,
adequate for the rectangle-dominated MOM-cap and coax-approximation test
geometries (general-polygon capacitance discretisation is a follow-up — see
"Scope and limitations").

The PEEC inductance/resistance and full-wave paths read more: a shape that
is not an axis-aligned box (a polygon, or a path read as the polygon of its
outline) also carries its **exact outline**, and a single constant-width
polygon with 45-degree legs is read as drawn — see "Series windings (static
solve)" below ([#9434](https://github.com/2AMLogic/klayout-tools/issues/9434)).
A box is already exact as its bbox, so rectangle-drawn windings are
unaffected.

A `stackup` entry naming a layer absent from the given layout is not itself
an error (a shared spec can list layers a particular fixture doesn't use);
but every named `conductor` must end up with **at least one** matched shape,
or the command fails with a clear "matched no shapes" error.

### Unrecognised spec keys are rejected (issue #2243)

`klt mom` validates every spec-file object against the keys it recognises
and **rejects** anything else: a key it does not know is an error, not a
silent no-op. The run raises the verb's usual spec error naming the spec
filename and the complete field path (for example
`spec 'spec.json': unknown field 'ports[0].position'`), exits `1`, prints
no success report on stdout, and does so before the layout is read or any
analysis/solver runs. This applies to the top level and to every nested object
(`stackup[]` entries, `stackup_from_pdk`, `ports[]`); a `stackup[]` conductor entry and a
dielectric entry each have their own key set. A supplied
`stackup_from_pdk` is checked even when an explicit `stackup` makes it unused.
A key that is valid in a *different* section is still unknown in the section it
appears in.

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
  "_comment": ["two-plate test structure"],
  "stackup_from_pdk": {"_comment": "met1 from sky130A", "pdk": "sky130A",
                       "layers": ["met1"]},
  "ports": [{"_comment": "driven end", "position_um": 0.0},
            {"position_um": 1.0}]
}
```

The reason is version skew: a spec written against a newer `klt` that carries a
field this build predates would otherwise run green and report the older
semantics, indistinguishable from a spec that never asked for the field. Upgrade
`klt` to use such a field; do not rely on it being ignored. Optional supported
fields, their defaults, and the shape of the JSON report are unchanged.

### Deriving a `stackup` from an installed PDK

The `stackup[]` entries above do not have to be hand-authored: a spec can
instead set `stackup_from_pdk`, naming PDK conductors directly (issue
#1617), and `klt mom` resolves them from an installed PDK via
[`klayout_tools.pdk_stackup.stackup()`](pdk.md#klt-pdk-stackup) (the same
data `klt pdk stackup` itself reports — issue #1609) rather than requiring a
caller to transcribe elevations and conductivities into JSON by hand:

```json
{
  "stackup_from_pdk": {
    "pdk": "sky130A",
    "layers": ["met4", "met5"],
    "corner": "nom"
  }
}
```

- `pdk` (required, string) — the PDK variant to resolve (e.g. `"sky130A"`),
  matching `klt pdk stackup --pdk`'s own argument. PDK resolution otherwise
  uses `klayout_tools.pdk.find_pdk`'s own environment/store search (e.g.
  `$PDK_ROOT`) — there is deliberately no spec- or CLI-level root override
  here, so a `stackup_from_pdk` spec has exactly one way to name a PDK
  install, not two.
- `layers` (required, non-empty array of strings) — the PDK's own conductor
  names to include (e.g. `"met4"`, `"li1"` for sky130; `"Metal1"`,
  `"TopMetal1"`, `"TopVia1"` for IHP; `"M7"`, `"V8"` for asap7), each expanded
  into a `stackup[]` entry with that conductor's `gds_layer`, `z0_um`,
  `z1_um`, and (when the PDK reports one) `conductivity_S_per_m`. A name
  absent from the resolved PDK's stackup is a clear error, not a silently
  dropped entry.
  The inventory is the resolved **variant's** own ([variant
  resolution](pdk.md#variant-resolution-a-family-is-not-one-stack)): `met5`
  and `met4` do not exist on the three-metal `gf180mcuA` and are rejected,
  and `sky130B` contributes its ReRAM-shifted elevations, not `sky130A`'s.
- `corner` (optional, string, default `"nom"`) — the parasitic corner to
  resolve `conductivity_S_per_m` against, matching `klt pdk stackup
  --corner`'s own default. Recorded in the run's output (see below) so a
  re-run against a different corner is distinguishable. IHP stages one
  corner-invariant tech LEF, so an IHP install reports `available_corners:
  ["nom"]` and any other corner falls back to the curated resistance.

Thickness mode is always the curated (gap-free) one — `klt mom`'s panel
discretisation cannot represent the ~10 nm gaps `klt pdk stackup`'s
`--thickness tech-lef` mode introduces (they would mesh as opens), so that
mode is never exposed through this path at all.

`background_permittivity` is derived from this too, when the spec omits it:
a PDK-derived stackup uses the homogeneous model, so the resolved
dielectric slab every named conductor's z-extent sits inside must agree on
permittivity across every named conductor. Every curated family — sky130 and
gf180mcu (3.9 and 4.0), IHP `sg13g2`/`sg13cmos5l` (4.1) and asap7 (2.9), all
curated by [`klt pdk stackup`](pdk.md#klt-pdk-stackup) since issues #1616 and
#10062 — reports one uniform ε_r across every interlayer dielectric a
conductor sits in, so this derivation succeeds for every one of them today; a
PDK curated with per-slab ε_r that differs across the named conductors' slabs
raises a clear error instead of averaging or picking one — set an explicit
`background_permittivity` in that case. An explicit `background_permittivity`
in the spec is always honored over the derived value.

Where a family's tech LEF declares no resistance, `conductivity_S_per_m` comes
from the PDK's published table instead (asap7's 1× tech LEF is pure geometry,
so every asap7 conductor resolves this way), exactly as
[`klt pdk stackup`](pdk.md#klt-pdk-stackup) reports it under
`conductors[].resistance_source = "curated"`.

The resolved request is echoed back under a top-level `stackup_from_pdk`
object in the output (present only when it was actually used — an explicit
`stackup[]` always wins, per above) for reproducibility, since a re-run
against a different PDK release could resolve differently — see the JSON
schema below.

**The substrate is not part of this path.** `klt pdk stackup` reports the
wafer — the legacy homogeneous `substrate` block and, since issue #10062, the
additive bottom-to-top `substrate_layers` array, which is how IHP's 3.75 µm,
20 Ω·cm epitaxial layer on its 750 µm, 50 Ω·cm bulk is stated — but
`stackup_from_pdk` reads neither key: it is the conductor mapping and
`background_permittivity` derivation only. A substrate stack is stated
explicitly, with dielectric entries in the same `stackup` array (next
section); deriving them from `substrate_layers` is a follow-up.

### Dielectric and substrate layers

Issue
[#10058](https://github.com/2AMLogic/klayout-tools/issues/10058) (phase 1 of
the layered-substrate epic
[#10057](https://github.com/2AMLogic/klayout-tools/issues/10057)) lets the
same `stackup` array describe the stratified medium the conductors sit in —
an oxide over one or more finite-resistivity silicon layers, with an optional
ground plane — rather than introducing a second format. A `stackup` entry
that names no `conductor` is a **dielectric layer**:

```json
{
  "background_permittivity": 1.0,
  "frequencies_hz": [5e8, 2e9],
  "shunt_only": true,
  "stackup": [
    { "z0_um": -753.75, "z1_um": -3.75, "permittivity": 11.9, "resistivity_ohm_cm": 50.0, "ground_plane": true },
    { "z0_um": -3.75, "z1_um": 0.0, "permittivity": 11.9, "resistivity_ohm_cm": 20.0 },
    { "z0_um": 0.0, "z1_um": 2.0, "permittivity": 3.9 },
    { "layer": "1/0", "conductor": "top", "z0_um": 2.0, "z1_um": 2.0 }
  ]
}
```

- `z0_um`/`z1_um` (numbers, required) — the layer's z-extent in micrometres,
  on the same z axis as the conductor entries (z up, the wafer surface
  conventionally at 0). `z1_um > z0_um`.
- `permittivity` (number, required) — relative permittivity, finite and
  positive. Values between 0 and 1 are accepted by the quasi-static model.
- `conductivity_S_per_m` (number) **or** `resistivity_ohm_cm` (number) — the
  layer's conductivity in siemens per meter, or its resistivity in ohm
  centimetres (`sigma = 100 / rho`: 50 Ω·cm is 2 S/m). State at most one;
  neither means a lossless layer. This is the medium's conductivity and has
  nothing to do with a conductor's `conductivity_S_per_m` — the two live on
  different kinds of entry and neither key is accepted on the other.
- `ground_plane` (boolean, default `false`) — a perfect-conductor plane at
  the layer's bottom face (`z0_um`). Only the bottom-most layer may carry
  it; no conductor may lie at or below that plane. Conductors can lie within layers,
  on or across interfaces, and above the stack.

**Boundary conventions.** Layers may be listed in any order; they are sorted
by `z0_um` and must then tile a contiguous slab — each layer's `z1_um` is the
next layer's `z0_um` (to 1e-9 µm), so layers neither overlap nor leave a gap.
The half-space **above** the top layer is the `background_permittivity`
medium (air, or a passivation you choose to treat as one value). Below the
bottom layer there is nothing to describe: with `ground_plane: true` the
perfect conductor ends the medium, and without it the bottom layer's material
continues downward indefinitely (a thick wafer is effectively semi-infinite
at on-chip scales, so its `z0_um` is only the contiguity anchor).

**Reading the layered results.** Each entry of `shunt_sweep` carries
`frequency_hz` and four real-valued matrices in the order of `conductors`.
`capacitance_matrix_real_ff` and `capacitance_matrix_imag_ff` give the real
and imaginary parts of the complex Maxwell capacitance C* in femtofarads.
`admittance_matrix_real_s` and `admittance_matrix_imag_s` give the parts of
Y in siemens. With the `exp(+jωt)` convention, Y = jω C* for C* in farads.
Column k gives the currents for a 1 V drive on conductor k with all other
conductors at zero. The reference potential is zero on the ground plane
when present, or at infinity for an open stack. The branch admittance
between conductors i and j is −Y[i,j]. The row sum gives conductor i's
admittance to the reference.

The top-level `capacitance_matrix_ff` gives Re C* at the **first requested
frequency**. For a lossless stack it is the frequency-independent Maxwell
capacitance. A lossless stack with empty or omitted `frequencies_hz` returns
that matrix and `shunt_sweep: []`. A conductive stack requires at least one
explicit positive frequency because its complex permittivity contains σ/ω.
At very high conductivity or very low frequency, the resistive current can
dominate so strongly that Re C* (and the corresponding Im Y) loses precision
or rounds to zero.

By default a nonempty frequency list requests the existing full-wave sweep
as well. Set `shunt_only: true` for a plate or other capacitance-only
geometry. The sweep's own `impedance_matrix_*`, the derived line and port
quantities and the static PEEC matrices keep their homogeneous models,
including the homogeneous capacitance used in full-wave line and port
calculations.

**Substrate eddy-current correction** (issue
[#10060](https://github.com/2AMLogic/klayout-tools/issues/10060)). With a
stack, every `full_wave_sweep` entry also carries `substrate_impedance_real_ohm`
and `substrate_impedance_imag_ohm`: the partial self (`j == k`) and mutual
(`j != k`) series-impedance correction that the induced currents of the
conductive layers, or the image current of the ground plane, add to
conductors `j` and `k`, in the same order as `conductors`. It is
magneto-quasistatic (no retardation, no displacement current in the
substrate) and is meant to be **added** to `impedance_matrix_real_ohm` /
`impedance_matrix_imag_ohm`, or, divided by `j omega`, to
`inductance_matrix_nh` / `resistance_ohm` for the layered series impedance
that #10061 needs. The substrate-induced series resistance of a closed loop
is the signed sum of its entries; `imag / (2 pi frequency_hz)` is its
inductance shift in henries (negative over a ground plane: the image
current opposes the loop's flux). All zeros when the stack has no ground
plane and no conductive layer; the keys are absent when the spec has no
dielectric layers. Over a `1e4 S/m` wafer a 100 um square loop 5 um up
gains about `2.8e-8` ohm at 1 MHz, growing as `f^2`, and loses far less
reactance at that frequency. A single straight bar's own entry grows as
`sqrt(f sigma)` at low frequency; the `f^2` law is a property of a closed
loop. See [substrate eddy currents](../design/mom-validation.md#substrate-eddy-currents).

**Cell size and the image distance**
([#11944](https://github.com/2AMLogic/klayout-tools/issues/11944)). The
correction is integrated over each pair of axial cells, so it sets no
cell-size requirement: it does not move with `segment_size_um` (within
about 1e-4), however close the reflector is compared with the cell. The
sweep's own matrix keeps its requirement: cells must resolve the separation
of the runs that couple (see "Series windings in the frequency sweep").
Over a close reflector the layered inductance is the difference of two
larger numbers, which magnifies that error. For the 660 um benchmark spiral
with its image 8 um away over a ground plane (0.61 nH direct, -0.35 nH
correction), the sum at 1 GHz is 6.5% low with 60 um cells, 0.9% low with
30 um cells and within 0.4% with 15 um cells or shorter.

**Rejected, with the spec path and the entry named:** a dielectric entry
missing `z0_um`, `z1_um` or `permittivity`; a non-positive permittivity or
resistivity; a negative conductivity; both a conductivity and a resistivity;
`z1_um <= z0_um`; a non-boolean `ground_plane`; a ground plane on any layer
but the bottom one; layers that overlap or leave a gap; a conductor at or
below the ground plane; a swept request (not `shunt_only`) whose conductor
overlaps a conductive layer or carries its current along z, which the
eddy-current kernel does not describe; and any key outside this list on a dielectric entry
(`layer`, `conductor` and the conductor-only spelling `conductivity_S_per_m`
included) or a dielectric key on a conductor entry.

## JSON schema (the contract)

**JSON is the API.** See [`docs/json-contract.md`](../json-contract.md) for
the shared envelope (`schema_version`, error shape, exit codes).

```json
{
  "schema_version": 2,
  "file": "coupled_lines.gds",
  "spec": "coupled_lines.mom.json",
  "background_permittivity": 3.9,
  "panel_size_um": 0.5,
  "conductors": ["top", "bottom"],
  "capacitance_matrix_ff": [
    [0.386710, -0.184208],
    [-0.184208, 0.386710]
  ],
  "panel_count": 32,
  "warnings": []
}
```

| Field                     | Type              | Description                                                                                     |
| ------------------------- | ----------------- | ------------------------------------------------------------------------------------------------- |
| `schema_version`          | integer           | Version of this command's JSON shape. `1` = capacitance-only (#718/#719); `2` = adds the PEEC fields below, each present only when `compute_inductance` was set (#797). The full-wave fields below (#893) and the ports/S-parameter fields (#894) are added **without** a further bump — purely additive, each present only when `frequencies_hz` was non-empty / `ports` was set, respectively; see `docs/json-contract.md`'s envelope policy. |
| `file`                    | string            | The input layout path exactly as provided.                                                        |
| `spec`                    | string            | The spec file path exactly as provided.                                                           |
| `background_permittivity` | number            | Resolved from the spec (echoed for provenance).                                                   |
| `panel_size_um`           | number            | Resolved panel size — the spec's value, or the `0.5` default when omitted.                        |
| `conductors`              | array\<string\>   | Conductor names, in the same order as `capacitance_matrix_ff`'s (and, when present, `inductance_matrix_nh`'s / each `full_wave_sweep` entry's `impedance_matrix_*_ohm`'s) rows/columns (first-seen order in `stackup`). |
| `capacitance_matrix_ff`   | array\<array\<number\>\> | The Maxwell (short-circuit) capacitance matrix, in femtofarads. For a lossy stack this is Re C* at the first requested frequency. See "Reading the matrix" below. |
| `panel_count`             | integer           | Total discretisation panel count across every conductor (informational).                          |
| `warnings`                | array\<string\>   | Non-fatal physicality diagnostics — empty on a well-resolved solve. See "Warnings" below.          |
| `filament_size_um`        | number            | **Only present when `compute_inductance: true`.** Resolved PEEC filament size — the spec's value, or the `1.0` default. |
| `inductance_matrix_nh`    | array\<array\<number\>\> | **Only present when `compute_inductance: true`.** The PEEC partial-inductance matrix, in nanohenries — see "PEEC inductance/resistance" below. |
| `resistance_ohm`          | array\<number\>   | **Only present when `compute_inductance: true`.** Per-conductor DC resistance, in ohms, same order as `conductors`. |
| `filament_count`          | integer           | **Only present when `compute_inductance: true`.** Total PEEC filament count across every conductor (informational, mirrors `panel_count`). |
| `segment_size_um`         | number            | **Only present for a requested full-wave sweep.** Resolved full-wave axial segment size — the spec's value, or the `5.0` default. |
| `full_wave_segment_count` | integer           | **Only present for a requested full-wave sweep.** Total axial segment count across every conductor for the full-wave mesh (informational, mirrors `panel_count`/`filament_count`; identical at every swept frequency). |
| `full_wave_sweep`         | array\<object\>   | **Only present for a requested full-wave sweep.** One entry per requested frequency, in the same order — see "Full-wave frequency sweep" below. Each entry additionally gains an `s_parameters` field when `ports` is set — see "Port definition and de-embedding" below — and a `winding_two_port` field when `ports` addresses a lone series winding — see "Two-port winding result" below. |
| `ports`                   | array\<object\>   | **Only present when the spec sets a two-entry `ports` array.** Echoes the resolved port config (`position_um`/`reference_impedance_ohm`, defaults applied; `position_um` absent on a winding's terminal ports) — see "Port definition and de-embedding" and "Two-port winding result" below. |
| `winding_two_port_summary` | object           | **Only present when `ports` addresses a lone series winding** (see "Two-port winding result" below). `sweep_min_hz` and `sweep_max_hz` give the sweep's coverage; `port_q_peak`, `port_q_peak_frequency_hz`, `port_q_peak_bracket_hz`, `self_resonant_frequency_hz` and `self_resonant_bracket_hz` report the port-Q peak and the first `Im Z` crossing, each `null` (not extrapolated) when consecutive samples do not bracket it. |
| `stackup_from_pdk`        | object            | **Only present when the spec's `stackup_from_pdk` object actually drove the resolved stackup** (an explicit `stackup[]` wins and this stays absent). `{"pdk", "root", "corner", "conductors"}` — the resolved PDK variant, absolute install root, resolved corner, and the expanded per-conductor entries used, for reproducibility (#1617). See "Deriving a `stackup` from an installed PDK" above. |
| `shunt_only` | boolean | Present for a dielectric stack. Echoes the resolved sweep setting (default `false`). |
| `shunt_sweep` | array of objects | Present for a dielectric stack. Complex capacitance (fF) and admittance (S) per requested frequency, in input order. See "Dielectric and substrate layers" above. |
| `dielectric_stack` | object | **Only present when the spec's `stackup` has dielectric entries.** `{"layers": [...]}` — exactly the stack the native request carried, bottom to top: per layer `z0_um`, `z1_um`, `permittivity`, `conductivity_s_per_m` (S/m; a `resistivity_ohm_cm` converted with `100 / rho`) and `ground_plane`. The layered capacitance solve uses this stack. See "Dielectric and substrate layers" above. |

### Reading the matrix

`capacitance_matrix_ff[j][k]` is the charge (in femtofarads, i.e. per volt)
induced on conductor `j` when conductor `k` is held at 1V and every other
conductor is grounded — the standard multiconductor Maxwell capacitance
matrix (`Q_j = sum_k C_jk * V_k`). The matrix is symmetric
(`C_jk == C_kj`, up to solver floating-point noise) for this reciprocal
system. Diagonal entries are positive; off-diagonal entries are typically
**negative** — bringing one conductor to 1V induces opposite-sign charge on
a grounded neighbour. This is the raw solver output, not yet a SPICE
"coupling capacitance" convention (`C_coupling(j,k) = -C_jk`); a consumer
wiring this into a netlist should apply that sign flip itself.

### Warnings

A Maxwell capacitance matrix of any physical multiconductor system has a
**positive diagonal** and **non-positive off-diagonal** entries. When the
solve returns a matrix violating either property, `klt mom` still returns
the numbers (this command's bar is "produces a numeric result") but records
one entry in `warnings` per violation, naming the conductors involved and
the knob to change. Exit code stays `0` — a warning is a diagnostic, not a
failure.

The mesh diagnostic flags conductors separated by less than a panel width.
A constant-density panel cannot represent the charge that piles up on a surface
facing a gap narrower than the panel itself, so the coupling between such a
pair is structurally unreliable. The near-field quadrature kernel (#2061)
keeps the matrix's *sign structure* physical even in that regime — the old
failure mode, a sign-flipped mutual term, is gone — but no kernel can invent
resolution the mesh does not have, so the coarseness diagnostic names the
pair and the knob instead of staying silent. As a rule of thumb, keep
`panel_size_um` at or below the smallest gap you care about resolving, and
re-run with a smaller value to confirm the answer has stopped moving.

For a stack with a `ground_plane`, the solver also warns once per conductor
if any panel's gap to the plane is smaller than its equivalent width
(square root of panel area). A constant-density panel this wide cannot
follow the charge that piles up beside the plane, so the shunt entries run
low: at 1 µm panels the 8 × 8 µm pad of #10662 reads 0.3–1.2% below its
0.25 µm-panel result. The far larger error this regime used to show
(0.645 fF against 1.079 fF for one 1 µm panel on a 0.05 µm layer) was the
panel self term's, not the off-diagonal panel integrals': the plane's
image reaches a panel through a layer only in the numerically integrated
part of the layered kernel, which a fixed order-4 rule over a far wider
panel stepped over. That integral is now subdivided until converged. A
strongly conducting dielectric can produce a similar image at its
interface, even with no explicit ground plane. For such a layer, compare
the mesh to the conductor–interface gap and refine until the shunt entries
converge. The automatic ground-gap warning covers only an explicit plane.

Convergence-under-refinement is validated systematically in
[`docs/design/mom-validation.md`](../design/mom-validation.md) (#719), which
also measures what a given `panel_size_um`/gap ratio costs you in accuracy:
`panel_size_um = gap` lands within ~1% of the converged answer on a
parallel-plate fixture, `gap/2` within ~0.1%.

```
$ klt mom plates.gds coarse.mom.json
...
(femtofarads)

warnings:
  conductors "top" and "bottom" are separated by as little as 0.0100 um
  (panel-centroid scale) while discretised with panels up to 2.0000 um wide --
  a constant-density panel cannot resolve the charge facing a gap narrower
  than the panel, so their coupling should not be trusted; reduce
  panel_size_um and re-run
```

## PEEC inductance/resistance

Set `compute_inductance: true` in the spec file to also extract
**partial self/mutual inductance** and **DC resistance**, via PEEC (Partial
Element Equivalent Circuit) filaments — Ruehli's classical formulation
("Inductance Calculations in a Complex Integrated Circuit Environment", IBM
J. Res. Dev. 16(5), 1972). Unlike the capacitance solve (which discretises
each conductor's outer *surface* into panels), PEEC needs *volumetric*
current-carrying filaments, spanning each conductor's full length along its
current-flow axis. That requires a materially narrower geometric scope than
the capacitance solve's — read this section before turning it on.

### The bar-shaped-conductor MVP restriction

`compute_inductance: true` requires every *box*, of every conductor in the
request, to individually reduce to a well-defined current-flow "bar"; a
conductor built from several boxes may do so box by box, *provided* its own
boxes share one current-flow axis and axial extent:

- **Multi-box conductors are supported, as long as every box shares one
  axis.** A conductor merged from several `stackup` entries (e.g. a "go"
  rail spread across two GDS layers) is fine, *provided* every one of its
  boxes is individually bar-shaped (see below) and shares the same
  current-flow axis and axial extent as the conductor's other boxes —
  see "Worked example: multi-box conductor" below.
  ([#1841](https://github.com/2AMLogic/klayout-tools/issues/1841), PEEC
  increment (i).) **Mixed-axis geometry within one conductor stays out of
  scope**: the coax shield's four wall segments in "Worked example: coax"
  below sit on two *different* current-flow axes (north/south run along one
  axis, east/west along the perpendicular one), so that shape is still
  rejected — see the general Ruehli mesh note below. Coax-style (non-path)
  mixed-axis shapes stay rejected. (A *connected, non-branching winding* —
  an L/U trace or a square spiral — is the exception: see "Series windings"
  below.)
- **A true 3-D bar.** All three of a box's extents (x, y, z) must be
  non-zero — a flat, zero-thickness plate (fine for capacitance) has no
  cross-sectional area to carry current.
- **Bar-shaped, not cubic.** A box's longest extent (the current-flow
  axis — the MVP's simplest defensible choice: **current flows along the
  box's longest axis**, matching how bar/wire conductors are treated in
  introductory PEEC codes) must be at least 3x each of the other two
  extents. A conductor closer to square/cubic than that (e.g. a pad or a
  via) has no well-defined single current-flow direction under this MVP's
  model and is rejected — this mirrors how the capacitance solver's own
  "Scope and limitations" documents *its* MVP simplifications rather than
  silently returning a number that doesn't mean what it looks like it means.
- Every conductor must set `conductivity_S_per_m` (used for DC resistance;
  see "Spec file" above).

Conductors no longer need to share a current-flow axis or an axial extent
([issue #1842](https://github.com/2AMLogic/klayout-tools/issues/1842)) — the
mutual-inductance formula below now handles filament pairs of arbitrary
relative orientation and offset, not just the parallel/aligned/equal-length
special case. A rectangular loop, a single straight bar, an L-shaped trace
(two bars meeting at a right angle), an offset loop (two bars of different
length or axial position), and a multi-box conductor whose boxes share one
axis (e.g. a dual-strip rail — "Worked example: multi-box conductor" below)
all satisfy this scope; a coax shield (mixed-axis boxes within one
conductor, i.e. a non-path shape) or a pad (not elongated enough to have a
well-defined current-flow axis) do not. A connected, non-branching
mixed-axis winding is supported — see "Series windings" below.

### Method: filament bundle + Neumann's formula

Each PEEC-eligible conductor's cross-section is discretised into a grid of
filaments (target edge length `filament_size_um`), each spanning the full
bar length. The partial mutual inductance between two thin filaments of
**arbitrary relative orientation and offset**
([issue #1842](https://github.com/2AMLogic/klayout-tools/issues/1842),
generalising Grover's filament-pair result, "Inductance Calculations:
Working Formulas and Tables", Grover 1946) is the classical Neumann double
integral `M = (mu0/4*pi) * (u1 . u2) * integral integral ds dt / R(s,t)`,
evaluated by one of three closed forms depending on the pair's relative
direction:

- **Perpendicular** filaments (`u1 . u2 == 0`): exactly zero — the `dl1 . dl2`
  factor vanishes identically, so a corner of an L-shaped or spiral
  conductor contributes nothing between its two legs.
- **Parallel/antiparallel** filaments: the exact axial double antiderivative,
  valid for arbitrary axial offset and unequal lengths — the equal-length,
  zero-offset case of this is exactly the classical closed form used before
  #1842:

  ```
  M(l, d) = (mu0 / 2*pi) * l * [ asinh(l/d) - sqrt(1 + (d/l)^2) + d/l ]
  ```

- **Skew** filaments (everything else): the exact double antiderivative of
  `1/R` in the common-perpendicular coordinate frame (Grover's general
  filament-pair result).

Like the rest of this codebase's PEEC formulas, the general closed form is
**re-derived, not transcribed** from the literature, and checked
independently of any inductance formula (a finite-difference check that it
is the exact double antiderivative of the static `1/R` kernel, and a
brute-force numerical quadrature cross-check that shares no code with the
closed form) — see `native/mom/src/peec.rs`'s module docs for the full
derivation, and `docs/design/mom-validation.md`'s "Why re-derived, not
cited".

A filament's own self term is computed exactly, via Hoer & Love's closed
form for the partial inductance of a rectangular bar against itself (rather
than substituting an equivalent-circle self geometric mean distance into the
formula above, which over-predicted self inductance by a systematic ~0.3%
— see [issue #836](https://github.com/2AMLogic/klayout-tools/issues/836)).
A conductor's partial self inductance, and the partial mutual inductance
between two conductors, are each the plain average of every pairwise
filament term within (or between) their filament bundles — the standard
PEEC bundle-of-filaments technique. This combination reproduces two
independent textbook closed forms in the thin-wire limit (Rosa's
straight-wire self-inductance, and the classical two-wire transmission-line
loop inductance) — see `native/mom/src/peec.rs`'s module docs for the full
derivation and `docs/design/mom-validation.md`'s "Inductance/resistance"
section for the measured validation against both.

DC resistance needs no approximation: `R = length / (conductivity *
cross_sectional_area)` (Ohm's law), computed directly from the same bar
geometry.

### Series windings (static solve)

A single conductor whose boxes form one connected, non-branching open chain
of bars on different axes (an L- or U-shaped trace, the tiled two-turn
square spiral) is accepted as **one conductor** with `compute_inductance:
true`
([issue #2729](https://github.com/2AMLogic/klayout-tools/issues/2729),
building on the oriented-path classifier of
[#2728](https://github.com/2AMLogic/klayout-tools/issues/2728)). Its legs
are in **series**, not parallel branches: the terminal current flows through
every leg in turn, splitting only across a leg's own cross-section
filaments (by area). The inductance is `L = sum_i sum_j w_i w_j M_ij` with
signed Neumann terms `M_ij` — perpendicular legs contribute zero mutual,
antiparallel legs negative — i.e. exactly the signed-leg reduction
`sum s_i s_j L_ij` the earlier eight-conductor workaround computed outside
the solver. `inductance_matrix_nh[j][j]` is the winding's terminal-to-terminal
partial self inductance; the output shape is unchanged.

- **Resistance** is the series sum of the legs' Ohm's-law resistances over
  their electrical centreline lengths. **Corner convention:** each corner
  square of metal belongs to exactly one drawn box, while the electrical
  legs run centreline to centreline through the corner vertex, so total metal
  volume is conserved exactly. It is a 1-D model; a 3-D current solver sees
  the current cut corners slightly (measured 0.77% for the spiral below).
- **Orientation convention.** The positive current direction is the path's
  canonical traversal, starting at the lexicographically smaller terminal
  (x, then y, then z), independent of box order. Reversing the entire path
  leaves its self `L` and `R` unchanged; its mutual inductance to *another*
  conductor changes sign. Mutual terms between two conductors each use their
  own canonical direction.
- **Still rejected:** branches (T junctions), disconnected or overlapping
  boxes, closed loops, and ambiguous corner geometry (messages name the
  failing condition, after the mixed-axis diagnostic above). A winding
  together with `frequencies_hz` is accepted since
  [#2730](https://github.com/2AMLogic/klayout-tools/issues/2730) — see
  "Series windings in the frequency sweep" below.

### Windings with 45-degree segments (polygon outlines)

A winding need not be Manhattan. A conductor drawn as **one** polygon whose
legs alternate freely between the four axis directions and the two
45-degree diagonals — an octagonal spiral, a trace with one 45-degree jog —
is read from its exact outline and decomposed into axis-aligned and
diagonal legs joined end to end
([#9434](https://github.com/2AMLogic/klayout-tools/issues/9434)). Every
consumer treats a diagonal leg like an axis-aligned one: the same
cross-section filament grid (laid out across the rotated section), the same
signed Neumann terms (two legs meeting at 45 degrees couple through the
general skew-pair formula above; perpendicular legs still by exactly zero),
the same series `L` and `R`, and the same retarded sweep.

- **How it decomposes.** The outline of a constant-width trace is the
  mitered offset of its centreline: its edge directions read `d_1..d_n,
  cap, -d_n..-d_1, cap` around the contour. The solver pairs each leg's two
  side edges and takes every corner's electrical vertex as the midpoint of
  its outer and inner miter vertices — exact for a mitered corner of any
  turn angle. That is the centreline convention above, carried to 45-degree
  corners: `sum(length * width)` equals the outline's area, which the solver
  also checks. A Manhattan outline (the square spiral's eight boxes merged
  into one polygon) decomposes to exactly the centreline the box classifier
  finds, with the same numbers.
- **Oracles** (`tests/test_mom_polygon_winding.py`): the square spiral
  rotated by 45 degrees as one polygon gives the self `L` and `R` of the
  box-drawn spiral (measured: R +4.2e-5, L +4.7e-6 — a rotated 45-degree
  trace cannot place its diagonal sides on an integer database-unit grid, so
  its vertices move by up to half a database unit), and the octagonal
  spiral's `R` is `rho * centreline_length / (w * t)` (measured +1.2e-5).
  Both are asserted at a 1e-3 relative tolerance: 25x the measured `R`
  deviation and far below the ~1% corner-convention error of the 1-D model
  itself ("Series windings (static solve)"). The square spiral only has
  90-degree corners, where adjacent legs couple by exactly zero, so the
  45-degree joints get their own oracle: the octagonal spiral rotated by 45
  degrees (every axis-aligned leg becomes diagonal and vice versa, so each
  joint is solved on a different filament grid) keeps `L` and `R` (measured
  `L` -8e-6, `R` -7e-5), and a 90-degree rotation and a mirror keep them to
  round-off.
- **Read as drawn, never as a bbox that happens to fit.** A conductor that
  carries an outline takes this route *before* the box checks, so a long
  trace with one 45-degree jog is not mistaken for the bar its bbox
  resembles.
- **Refused, with the condition named:** a hole, or a closed ring (GDS has
  no holes; a ring comes back as one boundary with a zero-width cut, which
  the solver detects as the outline touching itself); an edge at any other
  angle than a multiple of 45 degrees (curved or arbitrary-angle polygons);
  a zero-width spike; varying width; a turn other than 45 or 90 degrees; an
  angled (non-perpendicular) end cap; an outline that is not two facing
  sides (a pad, a T); a leg too short to be a bar; and shapes outside the
  one-polygon-per-conductor form — a conductor mixing boxes with polygons,
  or drawn as several polygons, is refused rather than solved from its boxes
  alone: merge the shapes first, or draw the winding as boxes. Capacitance
  is unchanged in every case: it still discretises the bbox.

### Reading the inductance matrix

`inductance_matrix_nh[j][k]` is conductor `j`'s partial self inductance
(`j == k`) or the partial mutual inductance between conductors `j` and `k`
(`j != k`), in nanohenries, in the Ruehli PEEC sense — a **partial**
inductance has no implied current-return path; it becomes physically
meaningful once combined into a loop (e.g. `L_loop = L[0][0] + L[1][1] -
2*L[0][1]` for a two-conductor "go/return" loop). The matrix is symmetric.
`resistance_ohm[j]` is conductor `j`'s DC resistance in ohms.

## Full-wave frequency sweep

Set a non-empty `frequencies_hz` in the spec file to additionally sweep a
**frequency-domain, full-wave** solve — with a retarded (frequency-dependent)
free-space Green's function, `exp(-jkR)/(4*pi*R)`, rather than the
quasi-static `1/(4*pi*R)` kernel the capacitance and PEEC solves above use.
This is Phase 2a of the Method-of-Moments epic
([#893](https://github.com/2AMLogic/klayout-tools/issues/893)): the entry
point for RF/EM blocks and S-parameter extraction, moving `klt mom` from a
single static R/L/C matrix to genuine frequency-swept network parameters.

### The bar-shaped-conductor MVP restriction (shared with PEEC)

The full-wave solve requires the **exact same** bar-shaped-conductor
restriction as `compute_inductance` above — every box, of every conductor,
reduces to a well-defined bar (a true 3-D elongated shape), and a multi-box
conductor's own boxes share a common current-flow axis and axial extent —
see "The bar-shaped-conductor MVP restriction" above for the full detail
and why. This applies independent of whether `compute_inductance` is also
set in the same request. A multi-box conductor's several boxes are combined
into one equivalent thin wire (summed cross-sectional area, area-weighted
transverse centroid) before the retarded-kernel solve below.

A conductor that is a connected, non-branching mixed-axis winding is also
accepted — see "Series windings in the frequency sweep" below.

Since [issue #1842](https://github.com/2AMLogic/klayout-tools/issues/1842),
conductors no longer need to share a current-flow axis or axial extent for
the retarded impedance matrix itself — the same generalised Neumann-style
`dl . dl'` kernel PEEC's static solve uses (see "Method: filament bundle +
Neumann's formula" above) extends to the retarded kernel below. The derived
**characteristic impedance, propagation constant, and port/S-parameter**
quantities ("The canonical structure" and "Port definition and de-embedding"
below) remain gated on exactly two conductors that *do* share one axis and
one axial span — those quantities are only meaningful for a uniform
transmission line, which a cross-axis or axially-offset conductor pair is
not. A request outside that shared span still gets the raw partial-impedance
matrix, just not those derived fields.

### Method: retarded thin-wire partial impedance

Where PEEC's static solve discretises each conductor's *cross-section* into
a filament bundle, the full-wave solve keeps each conductor as a single
**equivalent thin wire** (radius `a_eff = sqrt(area / pi)`, the same
"equal-area circle" convention the PEEC oracles above use) and instead
refines the wire **axially**: each conductor's own axial extent is
subdivided into segments (target length `segment_size_um`), and each
conductor pair's partial impedance is the approximation of the classical
partial mutual/self impedance double integral, generalised from PEEC's
static Neumann-formula kernel to the retarded kernel:

```text
Z_pq(omega) = j*omega*mu0/(4*pi) * (u_p . u_q) * integral_0^l_p integral_0^l_q
              exp(-j*k*R(s,t)) / R(s,t) ds dt
```

`u_p . u_q` is the `dl . dl'` factor of the vector-potential double integral
— identically `1` under the pre-#1842 shared-axis restriction (which is why
it never appeared before), and identically `0` for perpendicular conductors
(so a corner of an L-shaped or spiral structure contributes nothing, exactly
as in PEEC's static kernel above).

for conductors `p`/`q` sharing axial length `l`, wavenumber
`k = omega * sqrt(background_permittivity) / c0`. As `omega -> 0`, this
reduces to exactly the same geometric double integral PEEC's static partial
inductance uses — see `native/mom/src/fullwave.rs`'s module docs for the
full derivation, the self-term "reduced kernel" thin-wire regularisation,
and the point-collocation approximation's own precedent
(`solver.rs`'s capacitance fill uses the identical technique for its
off-diagonal terms). Cells of *different* runs are evaluated by that
point-collocation rule; cells of one straight run by the **exact static
double integral** of the reduced kernel under the retarded phase
([#11726](https://github.com/2AMLogic/klayout-tools/issues/11726): the
midpoint rule overestimated a cell's self integral by `cell / a_eff`, so a
1.13 µm wire needed cells near its own radius).

### Reading the impedance matrix and the derived line quantities

Each `full_wave_sweep` entry is:

```json
{
  "frequency_hz": 1000000000.0,
  "impedance_matrix_real_ohm": [[0.0033, 0.0033], [0.0033, 0.0033]],
  "impedance_matrix_imag_ohm": [[3.637, 1.443], [1.443, 3.637]],
  "characteristic_impedance_real_ohm": 417.88,
  "characteristic_impedance_imag_ohm": -3.7e-8,
  "attenuation_np_per_m": 1.8e-9,
  "phase_rad_per_m": 21.0
}
```

`impedance_matrix_real_ohm[j][k]`/`impedance_matrix_imag_ohm[j][k]` is
conductor `j`'s partial self impedance (`j == k`) or the partial mutual
impedance between conductors `j` and `k` (`j != k`) at this frequency, in
the same Ruehli-PEEC sense as `inductance_matrix_nh` (no implied current
return path) — generalised to nonzero frequency. The matrix is symmetric.

`characteristic_impedance_real_ohm`/`_imag_ohm`
(`Z0 = sqrt(Z' / Y')`) and `attenuation_np_per_m`/`phase_rad_per_m`
(the real/imaginary parts of the propagation constant
`gamma = sqrt(Z' * Y') = alpha + j*beta`) are present **only when the
request has exactly two conductors** — the canonical transmission-line
case. They are derived from the per-unit-length series impedance
`Z' = (Z[0][0] + Z[1][1] - 2*Z[0][1]) / length` (the same "loop" combination
the PEEC worked example above uses for inductance) and the per-unit-length
**differential-mode line capacitance**
`C' = (capacitance_matrix_ff[0][0] - capacitance_matrix_ff[0][1]) / 2 / length`
— **not** simply `capacitance_matrix_ff[0][0]`: for an isolated
two-conductor system (no third, enclosing reference node), a meaningful
fraction of that self-capacitance's field lines terminate "at infinity"
rather than on the other conductor, so it alone over-counts the capacitance
the telegrapher-equation model needs. See
`native/mom/src/fullwave.rs`'s module docs for the full derivation.

### Series windings in the frequency sweep

A conductor that classifies as a series winding (see "Series windings
(static solve)" above) is accepted together with `frequencies_hz`
([issue #2730](https://github.com/2AMLogic/klayout-tools/issues/2730)). It
is **not** collapsed to one straight wire: each electrical leg
(centreline vertex to vertex) is meshed on its own, every cell carrying its
leg's signed unit direction, length and equal-area radius, and the double
integral above is summed over cell pairs with `u_p . u_q` and both lengths
evaluated per cell pair. Perpendicular legs — including the two meeting at
a turn — therefore couple by exactly zero, antiparallel legs subtract, and
the same unit terminal current flows through every leg (legs are in
series). `impedance_matrix_*_ohm[j][j]` is the winding's
terminal-to-terminal **partial self impedance**, and `[j][k]` its partial
mutual impedance to conductor `k`, both signed by the winding's canonical
traversal direction (the lexicographically smaller terminal first; reversing
a conductor flips the sign of its mutual terms, not of its self term). The
output shape is unchanged.

The terminal-impedance contract, in full:

- **Series impedance only.** `Z` is the retarded series impedance of the
  path. The shunt capacitance matrix (`capacitance_matrix_ff`) is the static
  Maxwell matrix of the drawn boxes and is reported next to it, but it is
  **not** folded into `Z`: no inter-turn or substrate capacitance, hence no
  self-resonance. Read a winding's `Z` only well below its first
  self-resonance.
- **Supported regime.** Electrically small to moderate structures: the
  path's total length should stay well under a wavelength in the background
  medium (`k * length` of order one at most; retardation is modelled, shunt
  coupling is not). A leg's self term is the exact static double integral
  ([#11726](https://github.com/2AMLogic/klayout-tools/issues/11726)), so
  `segment_size_um` no longer has to resolve the wire's radius: it has to
  resolve the *separation* of the runs that couple — a spiral's pitch —
  because inter-leg mutuals stay on the midpoint rule (measured on the
  660 µm benchmark spiral, 15 µm pitch: 60 µm cells land 2.8% from the
  converged series inductance and 30 µm cells 0.4%; before #11726 the same
  meshes gave 3.44 and 1.81 nH where the converged value is 0.607 nH).
  The converged answer is the thin-wire kernel's, which sits
  `mu0/(2*pi) * length * ln(a / GMD)` below the static PEEC series
  inductance (the retarded fill is a surface-current wire of radius `a`,
  PEEC a uniform-current square bar): 5.5% on the validation U, and it
  shrinks as the legs get longer relative to their width.
- **Corners** follow the static solver's volume-conserving centreline
  convention. Different legs of one winding use their true centre-to-centre
  distance; the thin-wire regularisation applies only inside a leg.
- **No line quantities; terminal ports instead.** A winding is not a
  uniform line, so no `characteristic_impedance_*`, `attenuation_np_per_m`
  or `phase_rad_per_m` are reported, and a line port's `position_um` has no
  meaning on it. A lone winding with `ports` takes the **two-port winding
  result** below (its terminals are its ports); a winding beside other
  conductors combined with `ports` is **rejected** with an explicit error,
  since the model takes one winding alone.

Validation: `native/mom/src/fullwave.rs` and
`native/mom/src/fullwave/tests/winding.rs` (L = sum of perpendicular legs;
U = signed-leg reduction; mutual-sign agreement; port rejection for a
winding beside other conductors; the exact same-run kernel and the benchmark
spiral's mesh convergence),
`tests/test_mom_fullwave_validation.py` (low-frequency limit against the
static series inductance of #2729, refinement convergence, the benchmark
spiral at the two-port example's meshes) and
`tests/test_mom_cross_validation.py` (bent-path driving-point impedance
against NEC2++); numbers in `docs/design/mom-validation.md` and
`docs/design/mom-cross-validation.md`.

### Two-port winding result

A lone series winding with a two-entry `ports` array — over a `stackup`
with dielectric layers — is **not** de-embedded like a line: its ports are
its two terminals, and `klt mom` reports a two-port network combining what
the frequency sweep, the substrate eddy correction and the layered shunt
each give for the winding
([#10061](https://github.com/2AMLogic/klayout-tools/issues/10061), phase 4
of the layered-substrate epic
[#10057](https://github.com/2AMLogic/klayout-tools/issues/10057)). The
model is `native/mom/src/two_port.rs`.

- **Terminals and reference planes.** A winding is one conductor with two
  terminals, the ends of its canonical traversal ("Series windings (static
  solve)" above). Port 1 is the terminal the traversal starts from, port 2
  the one it ends at; the terminals are the reference planes. A `ports`
  entry here takes only `reference_impedance_ohm` (default 50 Ω) and **no
  `position_um`**: there is no shared axis to offset along.
- **The network.** Between the terminals the series branch is
  `Zs = R_dc + Z_fw[0][0] + Z_sub[0][0]`: the winding's leg-by-leg DC
  resistance (the static solve's `resistance_ohm`, from
  `conductivity_S_per_m`), the retarded partial self impedance of the
  sweep and the substrate eddy-current correction ("Substrate eddy-current
  correction" above), which carries the ground-plane image. The winding's
  whole layered shunt admittance `Y = jωC*` (`shunt_sweep[*][0][0]`,
  "Reading the layered results" above) is **split equally between the two
  terminals** — the shunt-distribution model: the winding is one conductor,
  so its charge is solved on every drawn box's panel mesh and reported as
  one lumped admittance. That is the classic pi network — `Zs` between the
  ports, `Y/2` from each port to the reference node — where the reference
  node is the stack's ground plane, or the potential at infinity without
  one. S-parameters follow from the pi network's ABCD matrix by the same
  conversion the line ports use, at each port's own
  `reference_impedance_ohm`; the network is reciprocal and symmetric.
- **Port Q and self-resonance.** The one-port driving-point impedance is
  read with **port 2 grounded** — the winding's far terminal tied to the
  reference node, the one-terminal-grounded convention of inductor Q and
  SRF measurements: `Z = Zs / (1 + Zs Y / 2)`, the series branch in
  parallel with the near end's shunt half. `port_q = Im Z / Re Z`, positive
  and rising while the winding is inductive, negative above self-resonance.
  The **self-resonant frequency** is the first crossing of `Im Z` from
  positive to non-positive, linearly interpolated between its two
  bracketing samples; the **port-Q peak** is the interior sample whose
  `port_q` exceeds both neighbours and is the largest such, at that
  sample's frequency. Each is reported with the samples that bracket it,
  or `null` when the sweep does not bracket it — never an extrapolated
  value.
- **JSON.** Each `full_wave_sweep` entry gains `s_parameters` and a
  `winding_two_port` object (`series_impedance_real_ohm` /
  `series_impedance_imag_ohm`, `shunt_admittance_real_s` /
  `shunt_admittance_imag_s`, `driving_point_impedance_real_ohm` /
  `driving_point_impedance_imag_ohm`, `port_q`); the report gains
  `winding_two_port_summary`. No existing field or layout changes, and a
  sweep without `ports` is exactly as before.
- **Touchstone.** The `.s2p` option and data lines are unchanged in form.
  The leading comments additionally name the terminals and the termination,
  give the port Q at every swept frequency with the sweep's coverage, and
  report the Q peak and the SRF with units and brackets — or state that the
  sweep did not bracket them.
- **Refused, with the condition named:** no dielectric layers in the
  `stackup` (no shunt, no return path); no `conductivity_S_per_m` on the
  winding (no DC resistance, so no Q); a `position_um` on a terminal port;
  a port count other than two; a non-positive `reference_impedance_ohm`; a
  `frequencies_hz` list that is not strictly ascending (the Q peak and the
  SRF are read between neighbouring samples); a winding drawn with polygon
  outlines (its shunt would be charged on each outline's bounding box while
  its series path reads the outline — draw it as boxes); and a winding beside
  other conductors.
- **What it omits.** No skin effect (`R_dc` only), no distributed
  treatment along the path (the shunt is lumped at the two ends), no
  turn-to-turn capacitance beyond what the panel solve gives the winding
  as a whole, no retardation in the shunt or the substrate term, and no
  underpass or other conductor beside the winding. The mesh limits of the
  sweep and of the layered shunt still apply (the substrate correction adds
  none of its own). The lossy stack's shunt kernel is integrated per panel
  pair and per frequency, so a fine panel mesh over a conductive substrate
  is expensive.

Validation: `native/mom/src/two_port/tests/` (closed-form limits: the
low-frequency series element is `R_dc + jωL`; reciprocity and passivity
through the eigenvalues of `I − SᴴS`; a lossless substrate adds no loss;
the summary never extrapolates) and
`tests/test_mom_winding_two_port.py` (the two-turn benchmark spiral over
the `examples/em/substrate_eddy` wafer: finite S-parameters, an interior Q
maximum and a first reactance crossing, each bracketed; the refusals; the
Touchstone comments); numbers in `docs/design/mom-validation.md`.

**Accuracy against a full-wave FEM.** Both solvers drive the two-turn benchmark
spiral at (-30, -30) µm and ground its (0, 0) µm terminal. On the recorded
mesh study, `klt mom` puts the self-resonant frequency 8.4% below geode-fem
over the ground plane and 8.2% below it over the conductive wafer. Distributing
the shunt along the path reduces this difference. The Q peak is 7.4% high over
the ground plane and 2.9% high over the wafer. Its frequency is respectively
8.2% low and 4.5% high. The lumped shunt and the omission of conductor
current crowding partly offset one another in Q.
See the [comparison and numerical error estimates](../design/mom-validation.md#the-independent-solver-comparison-of-the-two-port-result),
the [shunt finding](https://github.com/2AMLogic/klayout-tools/issues/11946)
and the [loss finding](https://github.com/2AMLogic/klayout-tools/issues/12006).

### Worked example: two-wire transmission line

A rectangular loop — the same 4x4 µm, 60 µm-apart two-wire geometry as the
PEEC loop example above — additionally swept at 1 MHz and 1 GHz:

```json
{
  "background_permittivity": 1.0,
  "panel_size_um": 10.0,
  "frequencies_hz": [1.0e6, 1.0e9],
  "segment_size_um": 5.0,
  "stackup": [
    {
      "layer": "1/0", "conductor": "go",
      "z0_um": 0.0, "z1_um": 4.0
    },
    {
      "layer": "2/0", "conductor": "return",
      "z0_um": 0.0, "z1_um": 4.0
    }
  ]
}
```

The reported characteristic impedance should sit near the classical
two-wire-line closed form `Z0 = (eta0 / pi) * acosh(D / (2*a))` (`eta0` the
free-space wave impedance, `a` the equal-area-circle bar radius), and the
propagation constant near the lossless TEM identity `beta = omega *
sqrt(background_permittivity) / c0`, `alpha ~= 0` — see
`tests/test_mom_fullwave_validation.py` for the measured agreement and
tolerance, and `native/mom/src/fullwave.rs`'s own Rust-level unit tests for
the same checks against the native solver directly.

### Segment-count guard

The retarded-kernel fill is `O(n^2)` per swept frequency (a dense sum over
every axial segment pair, mirroring `solver.rs`'s dense potential-
coefficient fill), recomputed independently for every entry in
`frequencies_hz`. A request whose total axial segment count (across every
conductor) would exceed an internal 4000-segment cap is rejected with a
clear error before any work is attempted — the same role the panel-count
and filament-count guards play above. Increase `segment_size_um` to work
around it.

## Port definition and de-embedding

Set a two-entry `ports` array in the spec file to additionally report
**S-parameters**, de-embedded to a chosen pair of reference planes and
reference impedances — turning the raw partial-impedance/characteristic-
impedance output above into the standard RF two-port network
representation. This is Phase 2b of the Method-of-Moments epic
([#894](https://github.com/2AMLogic/klayout-tools/issues/894)): it builds
directly on the full-wave sweep above (`frequencies_hz` must be non-empty,
and the same two-conductor bar-shaped restriction applies) and needs no new
geometric scope of its own.

```json
{
  "position_um": 0.0,
  "reference_impedance_ohm": 50.0
}
```

- `position_um` (required on a transmission line's ports, number) — this
  port's reference-plane location, in micrometers, along the full-wave
  solve's shared current-flow axis. Must lie within `[axis_lo_um,
  axis_hi_um]` of the modeled bar span (the conductors' shared axial
  extent) — a port outside the modeled geometry has nothing to de-embed
  against. The two terminal ports of a lone series winding omit it ("Two-port
  winding result" above): their reference planes are the winding's own
  terminals, and a `position_um` there is rejected.
- `reference_impedance_ohm` (optional, number, default `50.0`) — this port's
  reference impedance, ohms (real, positive). The standard RF convention
  (50 ohm) if omitted.

`ports` must have **exactly two entries** — the MVP's canonical two-port
transmission-line case, matching the characteristic-impedance/propagation-
constant derivation's own restriction to exactly two conductors above.
`ports[0]`'s position must be strictly less than `ports[1]`'s (ports are
always read "near" then "far" along the axis).

### Method: ABCD cascade + de-embedding

The full-wave solve already treats the whole modeled structure as one
uniform transmission line (a single `Z0(omega)`/`gamma(omega)` pair, see
"Full-wave frequency sweep" above). De-embedding uses the standard ABCD
(chain-parameter) technique: model the total structure as three cascaded
uniform-line segments — `feed1` (`axis_lo_um` to `ports[0].position_um`),
the device-under-test ("DUT", `ports[0].position_um` to
`ports[1].position_um`), and `feed2` (`ports[1].position_um` to
`axis_hi_um`) — and recover the DUT's own ABCD matrix by cascading the
*inverse* of each feed segment's ABCD matrix around the total:

```text
ABCD_total = ABCD_feed1 * ABCD_dut * ABCD_feed2
ABCD_dut   = ABCD_feed1^-1 * ABCD_total * ABCD_feed2^-1
```

Each segment's ABCD matrix is the standard uniform-line chain matrix for
length `l` at this line's own `Z0`/`gamma`: `A = D = cosh(gamma*l)`, `B =
Z0*sinh(gamma*l)`, `C = sinh(gamma*l)/Z0`. `ABCD_dut` is then converted to
2-port S-parameters at each port's own (possibly distinct) real reference
impedance via the standard ABCD-to-S conversion (Pozar, *Microwave
Engineering*, Table 4.2). A port placed exactly at its corresponding axial
end has a zero-length (identity-matrix) feed segment, so de-embedding
reduces to a no-op automatically in that case — there is no special-cased
"no feed" branch. See `native/mom/src/fullwave.rs`'s "Ports and
de-embedding" module docs for the full derivation.

### Reading the S-parameters

Each `full_wave_sweep` entry gains an `s_parameters` field (present only
when the request set exactly two `ports`):

```json
{
  "frequency_hz": 1000000000.0,
  "s_parameters": {
    "s11_real": -3.2e-8, "s11_imag": -3.0e-6,
    "s12_real": 0.999945, "s12_imag": -0.010500,
    "s21_real": 0.999945, "s21_imag": -0.010500,
    "s22_real": -3.2e-8, "s22_imag": -3.0e-6
  }
}
```

`sJK_real`/`sJK_imag` is the complex S-parameter `S_JK` (port 1 = `ports[0]`,
port 2 = `ports[1]`) at this frequency — split into real/imaginary parts,
the same convention `impedance_matrix_real_ohm`/`impedance_matrix_imag_ohm`
already use, rather than a nested `{real, imag}` object. For a reciprocal
network (always true here, a passive linear structure) `S12 == S21`.

### Exporting Touchstone (`.s2p`)

`--touchstone <path>` writes the same S-parameters as a standard
[Touchstone](https://ibis.org/touchstone_ver2.1/touchstone_ver2_1.pdf) `.s2p`
file — the interchange format SPICE-family tools (ngspice, Xyce, ADS, …)
expect for N-port network data (issue #1518). It follows the
**Touchstone(R) File Format Specification, Rev 1.1** (IBIS Open Forum,
2002-04-24):

- The option line is `# HZ S RI R <z0>`: frequency unit `HZ` (matching
  `frequency_hz` directly, no unit conversion), parameter type `S`, data
  format `RI` (real/imaginary — matching `sJK_real`/`sJK_imag` directly,
  with no lossy magnitude/phase round-trip), reference resistance `R <z0>`.
- Each data line is `<freq> S11 S21 S12 S22` (each `S` an `re im` pair) —
  Touchstone's 2-port-specific "down the first column, then across" data
  order (**not** the row-major `S11 S12 / S21 S22` order N > 2-port files
  use).

**Reference impedance.** Touchstone v1.1's option line has exactly one
scalar `R <z0>` — it cannot represent two ports with genuinely *different*
real reference impedances. Touchstone v2.0 adds a per-port `[Reference]`
keyword, but v2.0 support across downstream tools is inconsistent. `klt mom`
therefore:

- Emits the v1.1 `# HZ S RI R <z0>` form when both ports share one
  `reference_impedance_ohm` — the common case (`klt mom`'s own worked
  example below uses 418.0 Ω on both ports, not the RF-conventional 50 Ω,
  but *matched* between the two ports).
- Raises a clear `MomError` (exit code 1) when the two ports' impedances
  differ, rather than silently averaging them (dropping precision) or
  emitting the inconsistently-supported v2.0 `[Reference]` syntax.

`--touchstone` also raises a clear `MomError` if the report has no
S-parameters at all — i.e. the spec file did not set `ports`.

For a two-port winding report ("Two-port winding result" above) the option
and data lines are the same; the leading comments additionally report the
port Q at every swept frequency, the Q peak and the self-resonant frequency
with units, brackets and the sweep's coverage — or say that the sweep did
not bracket them.

```console
$ klt mom loop.gds loop.mom.json --touchstone loop.s2p
...
$ cat loop.s2p
! klt mom Touchstone (.s2p) export -- issue #1518
! Touchstone Rev 1.1 -- frequency unit Hz, S-parameters, RI (real/imaginary) format
! file: loop.gds
! spec: loop.mom.json
# HZ S RI R 418.0
1000000000.0 -3.169707952906641e-08 -3.0185692383408514e-06 0.9999448690332805 -0.010500422994292971 0.9999448690332805 -0.010500422994292971 -3.169707952907307e-08 -3.0185692383414854e-06
```

### Worked example: matched two-wire transmission line

The same two-wire loop as the full-wave sweep's own worked example, with
ports placed at both physical ends and the reference impedance set near the
line's own characteristic impedance — the classical **matched line** case,
where `S11 == S22 == 0` (no reflection) and `S21 == S12 == exp(-gamma*L)`
(pure propagation delay/attenuation):

```json
{
  "background_permittivity": 1.0,
  "panel_size_um": 2.0,
  "frequencies_hz": [1.0e9],
  "segment_size_um": 5.0,
  "ports": [
    { "position_um": 0.0,   "reference_impedance_ohm": 418.0 },
    { "position_um": 500.0, "reference_impedance_ohm": 418.0 }
  ],
  "stackup": [
    { "layer": "1/0", "conductor": "go",     "z0_um": 0.0, "z1_um": 2.0 },
    { "layer": "2/0", "conductor": "return", "z0_um": 0.0, "z1_um": 2.0 }
  ]
}
```

Placing the ports **inward** from the physical ends (e.g.
`position_um: 100.0` and `position_um: 400.0` on a 500 µm bar) instead
exercises de-embedding: the reported S-parameters describe only the 300 µm
segment between the ports, with the two 100 µm feed stubs' own contribution
stripped out — see `tests/test_mom_ports_validation.py`'s
`test_de_embedding_matches_the_dut_alone_closed_form` for the measured
agreement (checked against the closed-form propagation phase over the DUT
length alone, not the full modeled length) and
`native/mom/src/fullwave.rs`'s own Rust-level unit tests
(`de_embedding_recovers_the_dut_alone_s_parameters`) for the same check
against the native solver directly.

### Port-related error paths

- **Wrong port count.** `ports` with anything other than exactly 0 or 2
  entries is rejected with a clear "exactly two ports" error.
- **Port outside the modeled span.** A `position_um` outside
  `[axis_lo_um, axis_hi_um]` is rejected — there is nothing to de-embed
  against beyond the modeled geometry.
- **Non-ascending ports.** `ports[1].position_um` must be strictly greater
  than `ports[0].position_um`.
- **`ports` without `frequencies_hz`.** S-parameters are only defined at a
  swept frequency; a spec setting `ports` but omitting (or emptying)
  `frequencies_hz` is rejected with a clear error.
- **More or fewer than two conductors.** Same restriction the
  characteristic-impedance/propagation-constant derivation already has —
  `ports` requires exactly two conductors, **or** a lone series winding,
  whose ports are its terminals ("Two-port winding result" above). A
  winding beside other conductors, a terminal port with a `position_um`, a
  winding without dielectric layers or without `conductivity_S_per_m`, and
  a winding drawn as polygon outlines are each rejected with the condition
  named.

## Worked example: parallel plate

```bash
klt mom plates.gds plates.mom.json --format json
```

with `plates.mom.json`:

```json
{
  "background_permittivity": 3.9,
  "panel_size_um": 0.5,
  "stackup": [
    { "layer": "1/0", "conductor": "top",    "z0_um": 1.0, "z1_um": 1.0 },
    { "layer": "2/0", "conductor": "bottom", "z0_um": 0.0, "z1_um": 0.0 }
  ]
}
```

`plates.gds` has two identical 2x2 um squares on layers `1/0` and `2/0`
(1 um vertically apart) — the two idealised flat plates. See
`tests/test_mom.py`'s `_parallel_plate_fixture` for the exact fixture this
example is built from.

## Worked example: coax (square-wall approximation)

The MVP's rectangle-only discretisation (see "Spec file" above) cannot
express a true circular/annular coax cross-section. A coax-style structure
is instead approximated as a square inner conductor surrounded by four
rectangular wall segments (north/south/east/west), each its own GDS layer,
all mapped to the same `conductor` name so they act as one electrical
shield:

```json
{
  "background_permittivity": 1.0,
  "panel_size_um": 0.5,
  "stackup": [
    { "layer": "5/0",  "conductor": "inner", "z0_um": 0.0, "z1_um": 0.5 },
    { "layer": "10/0", "conductor": "outer", "z0_um": 0.0, "z1_um": 0.5 },
    { "layer": "11/0", "conductor": "outer", "z0_um": 0.0, "z1_um": 0.5 },
    { "layer": "12/0", "conductor": "outer", "z0_um": 0.0, "z1_um": 0.5 },
    { "layer": "13/0", "conductor": "outer", "z0_um": 0.0, "z1_um": 0.5 }
  ]
}
```

See `tests/test_mom.py`'s `_coax_fixture` for the exact wall geometry. Note
that this particular shield is a **mixed-axis** multi-box conductor (the
north/south walls run along one current-flow axis, east/west along the
perpendicular one), so it stays out of scope for `compute_inductance`/
`frequencies_hz` even after the "Worked example: multi-box conductor"
relaxation below — see "The bar-shaped-conductor MVP restriction".

## Worked example: multi-box conductor

`compute_inductance: true`/`frequencies_hz` accept a conductor built from
more than one box, as long as the conductor's own boxes share one
current-flow axis and axial extent
([#1841](https://github.com/2AMLogic/klayout-tools/issues/1841)). Here
`"go"` is a dual-strip rail spread across two GDS layers, both 500 µm long
along the same axis as the single-box `"return"` conductor:

```json
{
  "background_permittivity": 1.0,
  "panel_size_um": 5.0,
  "compute_inductance": true,
  "filament_size_um": 0.5,
  "stackup": [
    {
      "layer": "1/0", "conductor": "go",
      "z0_um": 0.0, "z1_um": 2.0,
      "conductivity_S_per_m": 5.96e7
    },
    {
      "layer": "3/0", "conductor": "go",
      "z0_um": 0.0, "z1_um": 2.0,
      "conductivity_S_per_m": 5.96e7
    },
    {
      "layer": "2/0", "conductor": "return",
      "z0_um": 0.0, "z1_um": 2.0,
      "conductivity_S_per_m": 5.96e7
    }
  ]
}
```

`inductance_matrix_nh`/`resistance_ohm` still have one row/entry per
*conductor* (two, here: `"go"` and `"return"`), not per box — every filament
from `"go"`'s two boxes is attributed back to `"go"` for the PEEC solve. See
`tests/test_mom.py`'s `test_run_mom_peec_accepts_multi_box_conductor` for
the exact fixture.

## Worked example: straight wire and loop

`compute_inductance: true` on a single 100x2x2 µm bar (self-inductance and
resistance only):

```json
{
  "background_permittivity": 1.0,
  "panel_size_um": 5.0,
  "compute_inductance": true,
  "filament_size_um": 0.5,
  "stackup": [
    {
      "layer": "1/0", "conductor": "wire",
      "z0_um": 0.0, "z1_um": 2.0,
      "conductivity_S_per_m": 5.96e7
    }
  ]
}
```

A rectangular loop — two long, parallel, aligned 4x4 µm bars 60 µm apart,
`"go"` and `"return"` — additionally exercises the mutual term (the loop's
own inductance is `L[0][0] + L[1][1] - 2*L[0][1]`):

```json
{
  "background_permittivity": 1.0,
  "panel_size_um": 10.0,
  "compute_inductance": true,
  "filament_size_um": 0.5,
  "stackup": [
    {
      "layer": "1/0", "conductor": "go",
      "z0_um": 0.0, "z1_um": 4.0,
      "conductivity_S_per_m": 5.96e7
    },
    {
      "layer": "2/0", "conductor": "return",
      "z0_um": 0.0, "z1_um": 4.0,
      "conductivity_S_per_m": 5.96e7
    }
  ]
}
```

See `tests/test_mom.py`'s `_wire_fixture`/`test_run_mom_peec_loop`, and
`tests/test_mom_peec_validation.py` (which runs both against their closed-form
oracles), for the exact geometry and measured accuracy.

## Scope and limitations

- **Rectangular geometry only, for capacitance (MVP).** The capacitance
  solve discretises every conductor from the axis-aligned bounding box of
  each matched GDS shape, not its exact polygon outline: a non-rectangular
  or rotated shape is approximated by its bbox — a known, documented
  simplification, not a bug. The PEEC/full-wave path reads more
  ([#9434](https://github.com/2AMLogic/klayout-tools/issues/9434)): a single
  constant-width polygon with 45-degree legs from its exact outline, and
  anything else is refused for that path, never approximated. General
  polygon discretisation for capacitance is a natural follow-up once
  needed.
- **Layered substrate scope.** The quasi-static capacitance and shunt
  solve includes planar, piecewise-uniform dielectric permittivity and
  conductivity, an open top, and an optional perfect ground plane. The
  conductor geometry uses the same panel mesh as homogeneous capacitance.
  Resolve thin gaps and layer transitions with the panel size and check
  convergence under refinement. At each lossy frequency the solver fills
  O(N²) panel pairs, including layered Green's function integrals on cache
  misses, then solves the dense system in O(N³) time for N panels.
  Retardation and the combined substrate-aware two-port response are
  outside this shunt model. See [layered shunt validation](../design/mom-validation.md#layered-shunt-capacitance).
- **Substrate eddy-current scope.** With a stack and a frequency list, the
  sweep reports the magneto-quasistatic correction of the conductive
  layers and ground plane to every conductor pair's series impedance
  (`substrate_impedance_*`, see "Dielectric and substrate layers"), on the
  full-wave solve's axial mesh with the same bar and winding scope. It
  assumes every conductor is a horizontal current in lossless layers: a
  conductor overlapping a conductive layer, or a z-directed bar, is
  refused. It excludes conductor skin effect, the substrate's shunt
  admittance (reported separately), retardation, displacement current in
  the substrate (so it loses validity once the wafer's `sqrt(omega mu0 sigma)`
  or the layer thicknesses approach the wavelength scale), and the
  frequency dependence of the capacitance. The correction has closed-form
  checks and an independent edge-element FEM comparison for one square
  loop over a 1e4 S/m wafer. The validation guide gives the per-component
  mesh and box estimates and flags discrepancies. The text
  report does not print it; read the JSON. See [substrate eddy currents](../design/mom-validation.md#substrate-eddy-currents).
- **Constant-panel collocation BEM fill with a near-field/far-field split.**
  Off-diagonal potential-coefficient entries integrate the source panel
  properly (4-point-per-axis Gauss–Legendre quadrature of the potential at
  the target centroid, symmetrised across the pair) when the two panels'
  centroids are closer than a few panel widths; well-separated pairs keep
  the cheap point-charge kernel between centroids; the diagonal (self) term
  is the closed-form average potential of the panel's own rectangle at its
  centre, for the charge, its images and the layered remainder alike
  ([#10895](https://github.com/2AMLogic/klayout-tools/issues/10895); a
  square panel gives the classic `4 ln(1 + √2) / side`). A face's last row
  of panels is trimmed to fit, so a narrow conductor meshed at a larger
  `panel_size_um` carries long, thin panels; earlier releases gave those
  the self term of the equal-area square and read a 0.02 × 10 µm strip at
  0.079 fF instead of 0.230 fF. A layered stack adds its image charges in
  closed form over the same rectangle and integrates the kernel's remainder
  over it in polar coordinates, subdividing until converged.
  Measured against FastCap on a common mesh (#2015), the capacitance matrix
  agrees to within 0.6% on every fixture, closely spaced parallel plates
  included — see
  [`docs/design/fastcap-oracle.md`](../design/fastcap-oracle.md) and
  [`docs/design/mom-validation.md`](../design/mom-validation.md). One thing
  no kernel fixes: panels wider than the gap they face cannot resolve the
  gap-facing charge distribution, so such pairs are flagged by a coarseness
  diagnostic in `warnings` (see "Warnings") rather than trusted silently.
- **The capacitance and PEEC inductance/resistance solves are quasi-static**
  (DC/low-frequency) — no frequency dependence, no skin effect. The
  full-wave solve above adds a genuine frequency sweep for the *series*
  impedance, but still reuses the quasi-static capacitance matrix unchanged
  for the *shunt* capacitance (the standard "full-wave PEEC" approximation
  — see "Full-wave frequency sweep" above); a fully frequency-dependent
  (retarded) capacitance/potential-coefficient solve is a follow-up.
- **Ports/de-embedding are two-port-only (MVP).** Setting `ports` (see "Port
  definition and de-embedding" above) reports S-parameters for exactly the
  canonical two-port transmission-line case — the same two-conductor
  restriction the characteristic-impedance/propagation-constant derivation
  already has. A general N-port network (more than two conductors/ports) is
  not supported. A lone series winding with `ports` reports the two-port
  winding model instead of a de-embedded line ("Two-port winding result"
  above); a winding beside other conductors with `ports` is rejected with a
  diagnostic. Phase 2b of epic #701
  ([#894](https://github.com/2AMLogic/klayout-tools/issues/894)) delivered
  the two-port case.
- **Series-winding restrictions.** A connected, non-branching winding
  ("Series windings (static solve)", "Series windings in the frequency
  sweep" above) is accepted; branched, disconnected/overlapping, closed-loop
  and ambiguous-corner shapes and curved polygons are rejected. A winding
  with 45-degree legs is accepted when drawn as one polygon ("Windings with
  45-degree segments" above,
  [#9434](https://github.com/2AMLogic/klayout-tools/issues/9434)); for it,
  non-45-degree angles, varying width, angled end caps, and a conductor that
  mixes boxes with polygons are rejected. A winding never reports
  `Z0`/`gamma`. Its sweep alone gives series `Z` only (no shunt C or
  self-resonance); with terminal `ports` over a stackup, the two-port
  winding result ("Two-port winding result" above) covers one box-drawn
  winding with a DC resistance — its series `Z`, the substrate correction
  and the layered shunt as a pi network at the terminals, giving
  S-parameters, port Q, the Q peak and the SRF — and omits skin effect, a
  distributed path, inter-turn capacitance beyond the panel solve's whole-
  winding shunt, and any conductor beside the winding. The series sweep
  needs cells that resolve the pitch between turns (#11726) and carries
  the documented 5.5% thin-wire vs PEEC kernel offset. Read the series-only
  result well below self-resonance, with `k * length` of order 1 or less.
- **PEEC inductance/resistance and the full-wave solve are both
  bar-shaped-conductors-only (MVP).** See "PEEC inductance/resistance"
  above's "bar-shaped-conductor MVP restriction" — a materially narrower
  scope than the capacitance solve's (every box true 3-D and elongated; a
  conductor may contribute more than one box as long as its own boxes share
  one axis/extent, or form a connected, non-branching winding — a request
  mixing axes within one conductor in any other shape, e.g. a coax shield's
  wall segments, is rejected). A request that does not
  fit is rejected with a clear error naming which restriction it violates,
  not silently approximated. Since
  [issue #1842](https://github.com/2AMLogic/klayout-tools/issues/1842),
  conductors no longer need to share a current-flow axis or axial extent —
  a coiled/spiral winding or an L-shaped loop is in scope, provided every
  box is still a bar-shaped box and each conductor's own boxes either stay on
  one axis or form a connected, non-branching winding (see "Series
  windings" above). The full-wave solve's derived
  characteristic-impedance/propagation-constant
  fields are further restricted to exactly two conductors that *do* share
  one axis and axial span (the canonical transmission-line case); a request
  outside that still gets the raw partial-impedance matrix, just not those
  derived fields.
- **Full-wave solve keeps each conductor as a single equivalent thin wire.**
  Unlike PEEC's cross-section filament bundle, the full-wave solve does not
  discretise a conductor's cross-section — it uses one equal-area-circle
  effective radius per conductor (see "Method: retarded thin-wire partial
  impedance" above) and refines only along the axial direction. A general
  cross-section-resolved full-wave (true "full-wave PEEC" filament bundle,
  or a proper surface EFIE) is a follow-up once a use case needs it.

### Panel-count guard

The dense potential-coefficient matrix is `O(n^2)` in memory. A request whose
discretisation would exceed an internal 8000-panel cap is rejected with a
clear error before any allocation is attempted — most commonly triggered by a
`panel_size_um` sized for a small conductor being reused against a much
larger one in the same request (a scale mismatch). Increase `panel_size_um`,
or split the request, to work around it.

### The matrix solve

The solve step is preconditioned Conjugate Gradient (Jacobi/diagonal
preconditioner), not a direct (LU) factorisation — the potential-coefficient
matrix is symmetric positive definite by construction, and CG converges in
well under `n` iterations on the geometries this command targets, which is
materially cheaper at scale than the `O(n^3)` direct solve it replaced. See
[`docs/design/mom-iterative-solver.md`](../design/mom-iterative-solver.md)
([#799](https://github.com/2AMLogic/klayout-tools/issues/799)) for why CG
(not GMRES) is the solver appropriate to this system, the measured
convergence rate, and the solve-time comparison against the direct solve at a
larger-than-MVP conductor count.

### Filament-count guard

The PEEC mutual-inductance fill is `O(f^2)` in the total filament count `f`
across every conductor (cheaper than the capacitance solve's dense `O(n^3)`
solve, but still unbounded without a guard). A `compute_inductance: true`
request whose filament discretisation would exceed an internal 6000-filament
cap is rejected with a clear error before any allocation is attempted, the
same role the panel-count guard plays for capacitance. Increase
`filament_size_um` to work around it.

See "Segment-count guard" (above, in "Full-wave frequency sweep") for the
analogous cap on the full-wave solve's axial mesh.

## Exit codes

| Exit code | Meaning                                                                                   |
| --------- | ------------------------------------------------------------------------------------------ |
| `0`       | Success — the capacitance matrix (and, if requested, the PEEC inductance/resistance, the full-wave sweep, and/or de-embedded S-parameters) was computed and returned. |
| `1`       | Failed to run: layout/spec file not found or unreadable, a `stackup` entry matched no shapes, ambiguous top cell (pass `--top`), the `klt_mom_native` extension is not installed, or a solver-level failure (e.g. a singular potential-coefficient matrix, the panel-count guard above, a `compute_inductance: true`/full-wave conductor that does not satisfy the shared bar-shape scope, a missing `conductivity_S_per_m`, a non-positive `frequencies_hz` entry, an invalid or ambiguous dielectric layer (see "Dielectric and substrate layers" above), the filament-count/segment-count guards above, or (see "Port-related error paths" above) a `ports` array with other than exactly two entries, a port position outside the modeled bar span, non-ascending port positions, `ports` set without `frequencies_hz`, `ports` set on other than exactly two conductors, or a two-port winding request the model cannot represent — see "Two-port winding result" above); also `--touchstone` passed to a report with no S-parameters, differing per-port `reference_impedance_ohm` (see "Exporting Touchstone (`.s2p`)" above), or a `--touchstone` path that could not be written. |
| `2`       | Usage error (argparse) — missing/invalid arguments.                                        |

Per [`docs/json-contract.md`](../json-contract.md#exit-codes)'s additive
contract, a future release may still add a code above `2`; a consumer
should gate on the payload's own fields rather than assume the codes above
are exhaustive forever.

## See also

- [`docs/design/em-field-sim-spike.md`](../design/em-field-sim-spike.md) —
  the original E&M field-sim survey (issue #103) that ranked quasi-static
  capacitance extraction as a high-value use case and separately noted a
  lighter-weight alternative (reusing geode-fem's quasi-static solver mode)
  worth revisiting if the cost/accuracy tradeoff argues for it.
- [#701](https://github.com/2AMLogic/klayout-tools/issues/701) — the parent
  Method-of-Moments epic (later phases: ports/de-embedding, coupling,
  general PEEC mesh).
- [#797](https://github.com/2AMLogic/klayout-tools/issues/797) — delivered the
  PEEC inductance/resistance solve documented above.
- [#893](https://github.com/2AMLogic/klayout-tools/issues/893) — delivered
  the full-wave frequency sweep documented above (Phase 2a).
- [#894](https://github.com/2AMLogic/klayout-tools/issues/894) — delivered
  the port definition + de-embedding documented above (Phase 2b).
- [#895](https://github.com/2AMLogic/klayout-tools/issues/895) — delivered
  Phase 2c: cross-validation of the full-wave S-parameters above against an
  external MoM solver (NEC2++) on a shared benchmark — see
  [`docs/design/mom-cross-validation.md`](../design/mom-cross-validation.md).
- [`docs/design/mom-validation.md`](../design/mom-validation.md) — closed-form
  validation and convergence-under-refinement for both the capacitance solver
  ([#719](https://github.com/2AMLogic/klayout-tools/issues/719)) and the PEEC
  inductance/resistance solve (#797): the analytic oracles, the measured
  agreement, and the stated tolerances.
- [`docs/design/mom-cross-validation.md`](../design/mom-cross-validation.md) —
  cross-validation of the full-wave S-parameters (#893/#894) against an
  **external** MoM solver (NEC2++, via `PyNEC`) on a shared benchmark (#895,
  Phase 2c): why NEC2++, the license-handling (subprocess-only, never
  embedded — GPL-3.0), the benchmark, the tolerance/metric definitions, and
  the measured agreement.
- [`docs/design/fastcap-oracle.md`](../design/fastcap-oracle.md) —
  cross-validation of the **capacitance matrix** above against FastCap 2.0
  ([#2015](https://github.com/2AMLogic/klayout-tools/issues/2015), pairing #4
  of oracle tracking issue
  [#2007](https://github.com/2AMLogic/klayout-tools/issues/2007)): an
  independently implemented MoM capacitance solver — the very program
  `native/mom/src/solver.rs` cites as the method it implements — run over the
  same geometry and the same panel set. Why FastCap rather than Palace, the
  measured agreement (0.03% on a coupled-line pair, 0.32% on closely spaced
  parallel plates, after #2061's near-field kernel), where the two solvers
  disagree most and why, and the declared shared surface. The executable form
  is `tests/test_mom_capacitance_oracle.py`, provisioned by
  `scripts/install-fastcap.sh`.
- [`docs/design/mom-iterative-solver.md`](../design/mom-iterative-solver.md) —
  the iterative (preconditioned Conjugate Gradient) solve step
  ([#799](https://github.com/2AMLogic/klayout-tools/issues/799)): why CG over
  GMRES, the preconditioner, and the measured convergence rate and solve-time
  comparison against the direct solve it replaced.
- `tests/test_mom_fullwave_validation.py` — closed-form validation and
  convergence-under-refinement for the full-wave sweep (#893): the two-wire
  characteristic-impedance closed form and the TEM propagation-constant
  identity, the measured agreement, and the stated tolerances (mirroring
  `docs/design/mom-validation.md`'s role for the earlier solves).
- `tests/test_mom_ports_validation.py` — closed-form validation for port
  definition + de-embedding (#894): the matched-line S-parameter closed
  form, and the de-embedding-recovers-the-DUT-alone check, with the same
  measured-agreement/tolerance convention as its full-wave sibling above.
- `tests/test_mom_cross_validation.py` — cross-validation of the full-wave
  S-parameters (#893/#894) against the external NEC2++ MoM oracle (#895,
  Phase 2c), backed by `scripts/mom_nec_reference.py`'s subprocess-invoked
  reference solve — see `docs/design/mom-cross-validation.md` for the full
  methodology.
- `tests/test_mom_pypeec_cross_validation.py` — the same pattern for the
  PEEC inductance path: cross-validation of the spiral fixture's total
  partial inductance against the external PyPEEC oracle
  ([#1886](https://github.com/2AMLogic/klayout-tools/issues/1886), closing
  out [#1842](https://github.com/2AMLogic/klayout-tools/issues/1842)'s
  acceptance criterion 3), backed by `scripts/mom_pypeec_reference.py`'s
  subprocess-invoked reference solve. The measured comparison lives in
  [`docs/design/mom-validation.md`](../design/mom-validation.md); the oracle
  choice (and why FastHenry is permanently out) in
  [`docs/design/mom-cross-validation.md`](../design/mom-cross-validation.md).

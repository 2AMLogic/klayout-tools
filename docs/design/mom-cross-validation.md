# `klt mom` cross-validation against an external MoM solver

Phase 2c of the Method-of-Moments epic
([#701](https://github.com/2AMLogic/klayout-tools/issues/701)), delivered by
[#895](https://github.com/2AMLogic/klayout-tools/issues/895). Where
[`docs/design/mom-validation.md`](mom-validation.md) checks `klt mom`
against **analytic closed forms** (its own re-derivation of the textbook
answer), this document is a different, complementary check the epic's own
Phase 0 reality-grounding section explicitly calls for: "Cross-check against
an external MoM/FEM … on a shared benchmark." A closed-form check can be
fooled by a bug that happens to preserve the closed form's own symmetry (or
by a mistake shared between the code and the oracle formula, if the same
person derived both); an independently-implemented **external** solver has
no such correlated failure mode — it is a genuinely different codebase,
different discretisation, and different implementer.

The executable form of this document is `tests/test_mom_cross_validation.py`
(the gate) plus `scripts/mom_nec_reference.py` (the external solver's own
driver script). Values below were measured at the commit that introduced
this harness; re-run `pytest tests/test_mom_cross_validation.py -v
--capture=tee-sys` (after `uv sync --extra mom-cross-validation`) to reprint
them.

There are now **two** external oracles, one per solver path, each with its own
extra and its own pair of CI steps: **NEC2++** for the full-wave
S-parameter sweep (#895 — the benchmark, methodology, and measured results
that make up the bulk of this document), and **PyPEEC** for the PEEC
inductance path's spiral fixture ([#1886](https://github.com/2AMLogic/klayout-tools/issues/1886),
closing out [#1842](https://github.com/2AMLogic/klayout-tools/issues/1842)'s
acceptance criterion 3 — see "The spiral fixture's oracle" below for the
oracle choice and the FastHenry ruling, and
[`mom-validation.md`](mom-validation.md) for that fixture's measured
numbers).

## Picking the external oracle

Epic #701's own Phase 0 section, and `docs/design/em-field-sim-spike.md`'s
engine survey, name two candidate external oracles: **openEMS** (FDTD) and
**geode-fem** (FEM/DG, the sibling in-house solver `docs/cli/mom.md`'s "Why
Rust" section already commits to eventually cross-checking against once its
own full-wave block-S-parameter integration lands). Neither is a practical
fit for *this* issue's "reproducible in CI" acceptance criterion today:

- **geode-fem** is not yet wired into this repo at all — there is no `klt`
  verb or Python/Rust binding that invokes it (see
  `docs/design/em-field-sim-spike.md` section 4, "proposed", not shipped).
  It remains the intended long-term cross-check partner once that
  integration exists; this issue does not block on it.
- **openEMS** is GPL-3.0, built from C++ source (no prebuilt Python wheel),
  and its own survey entry above flags an unmeasured, plausibly-large
  headless-CI runtime cost (FDTD's grid-cell count scales unfavourably
  against IC-routing-scale sub-micron geometry). Standing up an openEMS
  build step in CI is a real, separate undertaking this issue's scope does
  not need to absorb to satisfy its own acceptance criteria.

Per this issue's own acceptance criteria text, when "a full external solver
isn't practical to install/run in CI," the fallback is "the lightest-weight
real external tool" that still satisfies the "external oracle" spirit. That
tool is **[NEC2++](https://github.com/tmolteno/nec2pp)** (`PyNEC` on PyPI):
a mature, independently-developed **thin-wire Method-of-Moments**
antenna/transmission-line solver — a genuine external MoM tool, not merely a
re-evaluation of a textbook formula — ported to C++ from the classical
Numerical Electromagnetics Code (NEC2, originally Lawrence Livermore
National Laboratory). It ships a **prebuilt manylinux wheel** (verified: `pip
download PyNEC` resolves a `cp312-manylinux` wheel with no source build
required), its only dependency is `numpy`, and it models exactly the
geometry class `klt mom`'s full-wave solve already restricts itself to (see
`native/mom/src/fullwave.rs`'s module docs): thin, bar/wire-shaped
conductors. This is the "lightest-weight real external tool" this issue's
acceptance criteria ask for — a genuine independent MoM implementation,
installable and runnable headlessly in CI with a single `pip install`, no
compiled-from-source engine, no GPU, no mesh generator.

### License: subprocess-only, never embedded

`PyNEC`'s own PyPI metadata declares `License-Expression: GPL-3.0-only` —
the same category `docs/design/em-field-sim-spike.md`'s openEMS survey entry
flags: "fine to invoke as a subprocess, forecloses in-process/library
embedding inside this repo's MIT surface." This repo's own code (`klt mom`,
`klayout_tools`, everything under `src/`) never imports `PyNEC`. Only
`scripts/mom_nec_reference.py` does — a standalone script, not part of the
installed package, always invoked as its **own subprocess**
(`subprocess.run([sys.executable, "scripts/mom_nec_reference.py"], ...)`) by
`tests/test_mom_cross_validation.py`, exchanging a JSON request/response over
stdin/stdout. This is the same "mere aggregation of independent processes"
pattern this repo already uses for every other GPL-adjacent external engine
it touches (`ngspice`, Yosys, Icarus Verilog, Verilator — all invoked as
`PATH` binaries via `subprocess`, never `import`ed). `PyNEC` is declared in
its own `pyproject.toml` extra (`mom-cross-validation`), never pulled in by
`dev`/`mom`/any default install path — a plain `pip install klayout-tools`
or `uv sync --extra dev` never touches it.

### The spiral fixture's oracle: PyPEEC (issue #1886)

The section above picks the oracle for the **full-wave** cross-check (#895).
A second, independent oracle covers the **PEEC inductance** path's spiral
fixture — [#1842](https://github.com/2AMLogic/klayout-tools/issues/1842)'s
generalized filament-pair formula, whose acceptance criterion 3 named
FastHenry and which [#1886](https://github.com/2AMLogic/klayout-tools/issues/1886)
closed out. It is a different tool for a genuinely different reason: NEC2++
is a thin-wire *full-wave* MoM solver and has no partial-inductance matrix to
compare against, while the quantity here is a DC/quasi-static partial
inductance.

**FastHenry is disqualified, permanently.** The operator ruling on #1886
(2026-09-18) resolved the licensing question this document's own
[`em-field-sim-spike.md`](em-field-sim-spike.md) source recorded as
"unresolved, and disqualifying until resolved", on two independent grounds:

1. **Unpackaged.** No `fasthenry` package exists in Debian/Ubuntu (`apt-get
   install fasthenry` → "No such package"), Homebrew, or PyPI, so the
   "install a distro package and invoke it as a subprocess oracle" framing
   #1886 was originally filed around never applied — CI would have had to
   build the sources itself.
2. **Not open source.** Those sources carry MIT RLE's 1990s research notice
   rather than an OSI license, in FastHenry's own core
   (`src/fasthenry/induct.h`, `mulGlobal.h`) and in the FastCap-derived
   `zbuf/` code in every mirror (`ediloren/FastHenry2`, `ediloren/FastCap2`,
   and the `fasthenry-3.0wr` tarball inside `wrcad/xictools`, whose
   Apache-2.0 wrapper explicitly does not override inherited terms):

   > Permission to use, copy and modify for internal, noncommercial purposes
   > is hereby granted. Any distribution of this program or any part thereof
   > is strictly prohibited without prior written consent of M.I.T. […]
   > LICENSEE agrees not to make any copies except for LICENSEE'S internal
   > noncommercial use.

   Unlike `PyNEC`'s GPL-3.0-only (a *known* category with a documented
   subprocess-only policy — see "License: subprocess-only, never embedded"
   above), this is not a copyleft question with a boundary to respect: the
   distribution clause forecloses redistribution of the code or any part of
   it, which rules out vendoring *and* any future clean port. **Never a
   dependency, never an oracle, never ported.**

**[PyPEEC](https://github.com/otvam/pypeec)** is the oracle instead: a 3-D
quasi-magnetostatic **PEEC** solver from Dartmouth College (MPL-2.0, JOSS
[10.21105/joss.06644](https://doi.org/10.21105/joss.06644), `pip install
pypeec` / conda-forge) that extracts terminal R/L from a voxelised conductor
geometry via an FFT-accelerated dense operator. It satisfies the same
"lightest-weight *real* external tool" bar `PyNEC` does for the full-wave
check:

- **Same method class, independent implementation.** PEEC — the same family
  as `native/mom/src/peec.rs` and as FastHenry — but a uniform voxel mesh
  with face currents and an FFT-circulant Green's operator, against this
  repo's per-bar filament bundles with Rosa's closed-form self terms and an
  analytic skew-filament mutual. Different discretisation, different
  codebase, different implementer: no correlated failure mode.
- **Installable and runnable headlessly.** A pure-Python wheel, no compiled
  engine to build, no GPU, no mesh generator; the CI solve takes ~2 seconds.
  Its voxel-grid restriction is harmless for a rectangular-section spiral
  whose every edge lands on a 1 µm grid line.
- **License: subprocess-only, same discipline.** MPL-2.0 is file-scoped weak
  copyleft, materially lighter than GPL-3.0-only, so this is a weaker
  constraint than `PyNEC`'s — but the handling is identical anyway. `klt mom`,
  `klayout_tools`, everything under `src/` never imports `pypeec`; only
  `scripts/mom_pypeec_reference.py` does, always invoked as its own
  subprocess exchanging JSON over stdin/stdout. It is declared in its own
  `mom-pypeec-cross-validation` extra, never pulled in by
  `dev`/`mom`/`mom-cross-validation` or any default install path (its
  declared dependencies drag in a plotting/GUI stack — `vtk`, `pyvista`,
  `pyside6`, with no extras to opt out of — so the install is ~1.6 GB: fine
  for one opt-in CI step, unacceptable anywhere else).

The fixture, the method (terminal impedance of the open spiral at a quasi-DC
frequency), the tolerances, and the measured numbers are documented where the
rest of the PEEC validation lives:
[`mom-validation.md`](mom-validation.md)'s "Generalized filament-pair formula
(issue #1842): a spiral fixture" section. Its executable form is
`tests/test_mom_pypeec_cross_validation.py` plus
`scripts/mom_pypeec_reference.py`, and it is wired into the same
`.github/workflows/ci.yml` mom leg as the NEC2++ check below, with the same
"assert the test actually ran (no silent skip)" companion step.

## The shared benchmark

The canonical two-wire (twin-lead) transmission line
`tests/test_mom_fullwave_validation.py` and
`tests/test_mom_ports_validation.py` already use for their own closed-form
checks: two long, parallel, 2×2 µm bars, 40 µm apart, 500 µm long, in
vacuum (`background_permittivity = 1.0`), swept at 1 GHz, with ports placed
at both physical ends (`position_um = 0.0` / `500.0`) referenced to the
standard 50 ohm — the classical **matched-line** case (no de-embedding
stubs). Reusing the existing fixture rather than inventing a new one is
deliberate: it is the geometry both this repo's own analytic validation
*and* this external cross-check treat as canonical, so a reader comparing
the two documents is comparing apples to apples.

**Scope note**: this benchmark exercises the full-wave solve (#893) and the
ports/S-parameter de-embedding math (#894) *at the identity reduction*
(ports at the physical ends, zero-length feed stubs — see
`native/mom/src/fullwave.rs`'s "no special-cased 'no feed' branch" note).
The de-embedding-with-nonzero-feed-stubs case is already covered by
`tests/test_mom_ports_validation.py`'s closed-form check
(`test_de_embedding_matches_the_dut_alone_closed_form`); reproducing that
scenario in NEC would need a second, more involved NEC model (three
electrically-distinct reference planes rather than two physical wire ends)
that this issue's scope does not require to satisfy its acceptance
criteria — a documented limitation, not an oversight.

## Methodology

### How NEC2++ reports a transmission line's `Z0`/`gamma`

NEC(2++) is a driven-antenna/scattering solver: for a given excitation and
geometry it reports feed-point impedance, not a two-port network's
S-parameters directly. `scripts/mom_nec_reference.py` derives the line's own
characteristic impedance `Z0` and propagation constant `gamma` via the
classical **open-circuit/short-circuit two-measurement technique** (the
NEC-modeling equivalent of open/short-terminated VNA calibration
measurements, standard in transmission-line theory — e.g. Pozar, *Microwave
Engineering*, section 2.2): the same geometry is solved twice, once with the
far end of the two conductors left unconnected (`Z_oc`) and once with a
short connecting wire added between them at the far end (`Z_sc`):

```text
Z0            = sqrt(Z_oc * Z_sc)
tanh(gamma*l) = sqrt(Z_sc / Z_oc)
```

`Z0`/`gamma` are then converted to S-parameters via the same ABCD
(chain-parameter) cascade `native/mom/src/fullwave.rs`'s own
`line_abcd`/`abcd_to_s` use (Pozar, Table 4.2) —
**reimplemented independently** in `scripts/mom_nec_reference.py` (not
imported from the Rust crate or its Python wrapper), so the two solvers'
code paths are disjoint end to end, not just their field solves.

### Geometry mapping

Both solvers model the same **effective thin-wire radius**:
`a_eff = sqrt(area / pi)` — the equal-area-circle substitution
`native/mom/src/fullwave.rs`'s own module docs already use for its
rectangular-bar cross-section, so both solvers see the same nominal
conductor, not merely the same box footprint. Axial discretisation is
matched as closely as each solver's own knob allows:
`segment_size_um = 5.0` (100 segments per conductor) on the `klt mom` side,
`segments_per_wire = 101` on the NEC side — chosen because NEC2++'s
thin-wire kernel becomes numerically ill-conditioned once segment length
approaches ~2x the wire radius (measured: `segments_per_wire >= 201` on this
benchmark drives NEC's own reported impedance to a clearly-nonphysical
result, `Z_oc`/`Z_sc` collapsing toward zero); 101 segments (≈4.95 µm/segment
against a ≈1.13 µm effective radius, a ≈4.4x margin) is the finest resolution
measured stable on this benchmark.

### Tolerance and metric

Two independently-discretised numerical solvers, each with its own MVP-level
approximation (`klt mom`'s exact same-run kernel with midpoint-rule mutuals
vs. NEC2++'s own segment-basis MoM), are not expected to agree to the precision
either agrees with the underlying analytic closed form individually — each
carries its own discretisation error budget, and those budgets can partially
cancel or partially add depending on sign. Three metrics, each with its own
tolerance definition (chosen to have ample margin over the measured values
below while still being tight enough to catch a genuinely broken solve):

- **`Z0` relative error, 20%.** `docs/design/mom-validation.md`'s and
  `tests/test_mom_fullwave_validation.py`'s own stated tolerance against the
  *analytic* closed form is 10% for either solver individually; 20% on the
  two solvers' pairwise difference is that same budget doubled (the
  worst-case sum of two independent 10% errors), not a separately
  rationalised number.
- **`|S21|` relative error, 5%.** Unlike `Z0` (which can be dominated by a
  small denominator effect at some geometries), `|S21|` for a near-lossless
  matched line is close to 1 for both solvers by construction — a tighter
  budget is appropriate and, as measured below, met with wide margin.
- **`phase(S21)` absolute error, 0.05 rad.** Compared in absolute radians,
  not relative error: both solvers' `S21` phase is small at this
  frequency/length (a near-zero quantity makes *relative* error an
  ill-defined/misleading metric — the same reasoning
  `tests/test_mom_ports_validation.py`'s own `S11`-near-zero checks use an
  absolute, not relative, bound for).

## Measured results

Two-wire loop, 500 µm × 2×2 µm bars, 40 µm separation, 1 GHz, ports at both
physical ends, 50 ohm reference:

| Quantity | `klt mom` | NEC2++ (external oracle) | Difference |
| -------- | --------- | ------------------------- | ---------- |
| `Z0` | 417.880 − j3.7e-8 ohm | 446.053 − j1.0e-8 ohm | 6.32% rel. |
| `S11` | 1.921e-3 + j4.317e-2 | 2.030e-3 + j4.444e-2 | both < 0.10 abs. |
| `S21` | 0.99808 − j0.04442 | 0.99797 − j0.04558 | |
| `\|S21\|` | 0.999066 | 0.999010 | 0.0056% rel. |
| `phase(S21)` | −0.04448 rad | −0.04564 rad | 0.00116 rad abs. |

All three metrics land inside their stated tolerances (`Z0`: 6.32% of a
20% budget; `|S21|`: 0.0056% of 5%; `phase(S21)`: 0.0012 rad of 0.05 rad).
The S-parameters, which ride on the loop's total series impedance, agree
better than before
[#11726](https://github.com/2AMLogic/klayout-tools/issues/11726) (0.029%
and 0.006 rad). `Z0` moved the other way, from 1.42% to 6.32%: that
closeness was two coarse-mesh errors of the same sign. `klt mom`'s midpoint
self term put its 5 µm-mesh `Z0` 8% above the model's own limit (452.37
ohm), toward NEC2++'s 446.05 ohm, which is itself 4.3% above the
infinite-line closed form at the finest segmentation its kernel tolerates
on this benchmark. With the self term exact, `klt mom`'s `Z0` is converged
at this mesh — 417.88 ohm, 2.3% under the closed form, which is the finite
bar's end effect (`mom-validation.md`'s "Characteristic impedance" section)
— so the pairwise difference now measures the oracle's own discretisation
error: the "Tolerance and metric" section's point that the two budgets can
add as well as cancel. Two different finite-length, finite-cross-section
models still agree on the S-parameters to 0.006% in magnitude, the kind of
independent-implementation agreement epic #701's Phase 0 section asks this
cross-check to demonstrate.

## Bent-path driving-point mode

The open/short technique above is valid only for a *uniform* line, so it
cannot validate an arbitrary bent winding (issue #3037, child of #2730).
`scripts/mom_nec_reference.py` therefore has a second, separate request mode,
`"mode": "bent_path_driving_point"`; requests without `mode` keep the legacy
straight-line schema and output unchanged.

**Request.** `signal_path_um` (near signal terminal → far signal terminal) and
`return_path_um` (far return terminal → near return terminal) are ordered 3-D
polylines in micrometres, plus `radius_um`, `frequency_hz` and
`segment_size_um` (optional `segments_per_leg`, an int or per-leg list).

**Closed loop, explicit return.** Each consecutive point pair is one NEC wire
leg, tagged `1..N` in traversal order: signal legs, a *far connector* (signal
path's last point → return path's first point), return legs, then a *near feed
stub* (return path's last point → signal path's first point). Free space has
no ground plane, and no implicit return: the return terminal is the explicit
return path.

**Terminal polarity.** The 1 V NEC source sits on the stub's single segment.
The stub is oriented return → signal, so the signal terminal is driven
positive with respect to the return terminal and the reported current is the
current entering the signal path.

**Effective radius.** One shared `radius_um` on every leg, using the same
equal-area-circle `a_eff = sqrt(area / pi)` convention as the legacy mode.

**Discretisation.** Each signal/return leg gets an odd segment count,
`ceil(length / segment_size_um)` bumped to odd (or the validated
`segments_per_leg`, which must be odd and no coarser than `segment_size_um`).
The connector and stub are single-segment wires. Keep segments well above
~2× the wire radius for NEC2++'s thin-wire kernel (see "Geometry mapping").

**Output.** `z_in_real_ohm` / `z_in_imag_ohm` — the near-terminal
*driving-point impedance* — plus `frequency_hz`, `radius_um`, `tool`
(`nec2++` via `PyNEC`, with version) and the realized `wires` (tag, role,
segments, endpoints) and `source`. No `Z0`, `gamma` or S-parameters are
reported: a bent, non-uniform loop is not a transmission line, and a
one-terminal-pair impedance of a closed loop is not a winding two-port
S-matrix (that would additionally need port definition and de-embedding,
out of scope here).

**Rejected inputs** (exit code 2, diagnostic on stderr naming the field or
leg): fewer than two points, non-numeric/non-finite coordinates, zero-length
legs (including a collapsed far connector or feed stub), signal/return paths
sharing a vertex, non-positive `radius_um` / `frequency_hz` /
`segment_size_um`, and bad `segments_per_leg`.

**Straight-control agreement (measured).** On the shared benchmark the
straightened control gives `Z_in = 1.63e-9 + 4.4488j` ohm against the legacy
short-circuit `Z_sc = 1.63e-9 + 4.5103j` ohm: **1.36%** relative difference
(CI, PyNEC). The cause was isolated by perturbing the *legacy* geometry:
directing its return wire far → near (as the bent contract's loop traversal
does) moves `Im(Z_sc)` by ~1.8% and reproduces this mode's value, while
giving this mode the legacy's return direction matches the legacy to ~1e-9.
So the mode's geometry is faithful; the residual is NEC2 orientation
sensitivity at junctions with a single 40 µm connector next to 5 µm
segments. The same instability shows in other knobs: changing the legacy
stub from 1 to 3 segments moves `Z_sc` by ~2.9%, and a last-ulp change in the
coordinates (`40e-6` vs `40*1e-6`) moves the control by ~0.3%. The control
test therefore asserts agreement within **3%** (not 1%), a bound NEC's own
discretisation noise stays under while a wrong connector/stub would not.
Refining the connectors does not help (thin-wire kernel breaks down once
segments approach the wire radius), so this is a limit of the oracle, not
something the mode can tighten.

**Tests.** `tests/test_mom_nec_bent_path.py` pins the translation with a fake
`PyNEC` (no NEC2++ needed); `tests/test_mom_cross_validation.py` runs a
straightened control (it must equal the legacy short-circuit `Z_sc`, same
geometry) and a bent fixture against real NEC2++.

### Winding comparison (issue #2730)

`tests/test_mom_cross_validation.py::test_bent_winding_driving_point_matches_nec_reference`
validates `klt mom`'s series-path winding sweep against this mode.

**Fixture.** Signal L `(0,0) → (200,0) → (200,100)` and return U
`(200,120) → (180,120) → (180,20) → (0,20)` µm, 2×2 µm sections on
`z ∈ [0, 2]` µm, vacuum, 1 GHz, equal-area radius `1.128379 µm`. NEC2++
(`PyNEC` 2.3.4) closes the loop with the 20 µm far connector and near feed
stub. `klt mom` models the same four bars as four conductors (signal winding,
return winding, connector, stub), the connector and stub shortened by 1.5 µm
at each end so no two conductors touch (17 µm electrical instead of 20 µm),
and forms `Z_in = sᵀ Z s` from the full impedance matrix, `s = (+1, −1, +1,
−1)` giving each conductor's current direction against its canonical
traversal (the return runs from the lexicographically larger terminal; the
stub carries the NEC source polarity: signal terminal positive).

**Segmentation.** The two solvers are each run at their own valid
discretisation, not at one shared segment length: `klt mom` at 1 µm cells
(converged, see `mom-validation.md` §3), NEC2++ at 10 and 20 µm. NEC2's
thin-wire kernel wants segments ≳ 8 wire radii (≈ 9 µm here); below that its
answer is not usable on this fixture (`Im Z_in` at 1 GHz for NEC segment
20/10/8/6/5/4/3/2.5/2 µm: 2.45, 2.26, 2.59, 2.73, 2.81, 3.35, 2.55, −3.27,
−40.6 Ω — the single-segment connector and stub sit next to ever finer
neighbours). The agreement is therefore limited by the oracle, and the
tolerance is set from its spread rather than from `klt mom`'s own
convergence.

| Quantity | `klt mom` | NEC2++ | rel. diff | Bound |
|---|---|---|---|---|
| `Z_in`, NEC segment 10 µm | 1.26e-10 + 2.2021j Ω | 1.54e-10 + 2.2596j Ω | **2.55%** | 15% |
| `Z_in`, NEC segment 20 µm | 1.26e-10 + 2.2021j Ω | 1.51e-10 + 2.4463j Ω | **9.99%** | 15% |
| control: return path co-directed (wrong polarity) | 5.0530j Ω | 2.2596j Ω | 124% | must exceed 45% |

The real parts are radiation resistance only (≲1e-9 Ω, both lossless) and are
asserted merely negligible against the reactance. The static PEEC loop
reactance of the same request (measured once, not asserted) is 2.388j Ω; `klt mom`'s 2.202j Ω sits 7.8%
below it for the thin-wire-kernel reason in `mom-validation.md` §3, and NEC2++
straddles the two. The control shows the comparison is not vacuous: a solver
that ignored the traversal direction (or mis-signed the antiparallel
coupling) lands far outside the bound.

## Reproducing this cross-check

```bash
# klt mom's own native extension (required for every mom test):
uv sync --extra dev --group mom

# The external oracle (Python >=3.11 only):
uv sync --extra dev --group mom --extra mom-cross-validation

uv run --extra dev --group mom --extra mom-cross-validation \
  pytest tests/test_mom_cross_validation.py -v --capture=tee-sys
```

Wired into CI in the `native` job of `.github/workflows/ci.yml`, so this
cross-check is reproduced on every push/PR, not only locally.

## See also

- [`docs/cli/mom.md`](../cli/mom.md) — the full `klt mom` command reference,
  including the full-wave sweep (#893) and ports/de-embedding (#894)
  sections this cross-check validates.
- [`docs/design/mom-validation.md`](mom-validation.md) — the sibling
  analytic-closed-form validation this document complements.
- [`docs/design/em-field-sim-spike.md`](em-field-sim-spike.md) — the
  original E&M engine survey naming openEMS and geode-fem as candidate
  external oracles, and the source of this document's license-handling
  precedent (GPL-3 tools: subprocess-only, never embedded).
- `tests/test_mom_cross_validation.py` — the executable form of this
  document.
- `scripts/mom_nec_reference.py` — the external NEC2++ solver's own driver
  script (always invoked as a subprocess — see its module docs).
- `tests/test_mom_pypeec_cross_validation.py` /
  `scripts/mom_pypeec_reference.py` — the same pairing for the PEEC spiral
  fixture's external oracle (#1886); the measured comparison lives in
  [`mom-validation.md`](mom-validation.md).

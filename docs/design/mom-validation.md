# `klt mom` numeric validation: closed-form oracles and convergence

Phase 1 (and Phase 2a) of the Method-of-Moments epic
([#701](https://github.com/2AMLogic/klayout-tools/issues/701)), delivered by
[#719](https://github.com/2AMLogic/klayout-tools/issues/719) (capacitance),
[#797](https://github.com/2AMLogic/klayout-tools/issues/797) (PEEC
inductance/resistance, Phase 1a), and
[#893](https://github.com/2AMLogic/klayout-tools/issues/893) (full-wave
frequency sweep, Phase 2a). Where
[#718](https://github.com/2AMLogic/klayout-tools/issues/718) set `klt mom`'s
bar at "produces a numeric capacitance-matrix result", this document records
what that result is actually *worth*: the analytic oracles it is checked
against, the tolerances chosen, and the measured numbers behind them.

The executable form of the capacitance sections below is
`tests/test_mom_validation.py`; the inductance/resistance section ("§
Inductance/resistance") is `tests/test_mom_peec_validation.py`; the
full-wave frequency sweep section ("§ Full-wave frequency sweep") is
`tests/test_mom_fullwave_validation.py`; the layered-media Green's function
section ("§ Layered-media Green's function") is `native/mom/src/layered/`
under `cargo test`. This file is the rationale, those files are the gate. Values below were measured on `native/mom` at the
commit that introduced each harness; re-run `pytest tests/test_mom_validation.py
tests/test_mom_peec_validation.py tests/test_mom_fullwave_validation.py -v
--capture=tee-sys` to reprint them.

## Why analytic oracles at all

`klt mom` is a fresh, purpose-built BEM/MoM core (see
[`docs/cli/mom.md`](../cli/mom.md#why-rust)), not a wrapper around a
pre-validated engine. Nothing else in the repo can tell you whether its
numbers are right. Electrostatics is unusually well served here: several
geometries have exact closed forms, so correctness is *checkable* rather than
asserted — which is the whole point of epic #701's Phase 1, "the
reality-grounding discipline".

## The oracles

### 1. Ideal parallel plate — `C = εr ε0 A / d`

The textbook infinite-plate result, with no fringing. For *finite* plates it
is a **strict lower bound**: the fringing field beyond the plate edges can
only add capacitance. Both halves of that statement are asserted — the solver
must never fall below the bound, and the excess must shrink as `d/L → 0`,
which is the closed form's own regime of validity.

Fixture: two coincident 10 × 10 µm zero-thickness plates, `panel_size_um =
d/2`, `εr = 1`.

| gap `d` | `L/d` | measured `−C01` | `ε0 A/d` | excess |
| ------- | ----- | --------------- | -------- | ------ |
| 2.00 µm | 5     | 0.535612 fF     | 0.442709 fF | +21.0% |
| 1.00 µm | 10    | 1.013580 fF     | 0.885419 fF | +14.5% |
| 0.50 µm | 20    | 1.935653 fF     | 1.770838 fF | +9.3%  |

Measured 2026-09-22 with the near-field quadrature kernel (#2061). The excess
is fringing, and it decays as expected. **Stated tolerance** at the
`L/d = 20` operating point: the measured value must lie in
`[1.00, 1.25] × ε0 A/d`. That band is deliberately one-sided-by-physics (the
lower edge is a real bound, not a fudge) with headroom over the measured
+9.3%.

Reaching a genuinely *tight* two-sided band against this oracle would need
`L/d ≳ 60`, i.e. `panel_size_um = d/2` over a 10 µm plate — well past the
solver's 8000-panel guard and its dense `O(n³)` solve. Hence the second
oracle below.

### 2. Parallel plate with fringing — Kirchhoff (1877)

For a circular-disk capacitor of radius `a` and separation `d`:

```
C = ε π a² / d · [ 1 + (d / (π a)) · ( ln(16 π a / d) − 1 ) ]
```

evaluated for the disk with the *same area* as the square fixture. This is a
**shape-substituted oracle**: a square has ~13% more perimeter than an
equal-area disk, so the true square value sits slightly *above* it. Its role
is to bound the fringing magnitude, not to be exact.

| gap `d` | `L/d` | measured / Kirchhoff |
| ------- | ----- | -------------------- |
| 2.00 µm | 5     | 0.8366               |
| 1.00 µm | 10    | 0.9069               |
| 0.50 µm | 20    | 0.9500               |

Measured 2026-09-22 with the near-field quadrature kernel (#2061) —
`panel_size_um = d/2` throughout. **Stated tolerance**: 6% at `L/d = 20`
(measured: 5.0% low).

Why the band widened from 5%, and why that is the *right* answer rather than
a relaxation: pre-#2061 the centroid point-charge kernel overstated
near-field coupling by a few percent, which happened to offset the
constant-density basis's own under-resolution of the charge piling up on the
gap-facing surfaces — the old 0.982 ratio was two errors cancelling. With
the kernel corrected, what remains is the discretisation's, and it is shared
by the whole method class: FastCap, run on this very fixture as a co-witness,
measures 0.952 of Kirchhoff at `panel_size_um = 0.25` and 0.957 at `0.125`
— converging toward the closed form from the same side, ~0.2% from this
solver at the same mesh. The closed form bounds the *continuum* answer;
both solvers are honest about the *discretised* one.

### 3. Square coaxial line — `C' = 2πε / ln(R_outer / R_inner)`

The coaxial closed form, with the two radii replaced by the **exact
conformal-mapping equivalent radii** of a square cross-section:

- **Inner** — the exterior logarithmic capacity (transfinite diameter) of a
  square of side `a`: `Γ(¼)² / (4 π^{3/2}) · a ≈ 0.590170 a`. This is the
  radius of the circular cylinder whose *external* field is asymptotically
  identical.
- **Outer** — the interior conformal radius, at its centre, of a square of
  side `b`: `4 √π / Γ(¼)² · b ≈ 0.539326 b`, from the Schwarz–Christoffel map
  `f(z) = ∫ dw / √(1 − w⁴)` of the unit disk onto a square (its prevertices
  map to the square's *corners*, so `|f'(0)| = 1` gives half-diagonal
  `Γ(¼)² / (4 √(2π))`).

The shape factor collapses to a constant:

```
R_outer / R_inner = (16 π² / Γ(¼)⁴) · (b / a) ≈ 0.913852 · b/a
```

— a square coax is within ~9% *inside the logarithm* of a circular coax with
the same side-to-diameter ratio. The mapping is asymptotically exact as `b/a`
grows; at the `b/a = 3` used here it dominates the oracle's own error budget,
which is why the stated tolerance is 3% rather than 0.1%.

**Extracting a per-unit-length quantity from a 3-D solve.** `klt mom` solves
the full 3-D electrostatic problem, not a 2-D cross-section, so a finite coax
carries end effects the 2-D closed form knows nothing about (the fixture's
shield is an open-ended tube). Those effects are length-*independent*, so
solving two lengths of the same cross-section and differencing cancels them:

```
C' = ( C(L₂) − C(L₁) ) / ( L₂ − L₁ )
```

Fixture: 1 µm square inner conductor, shield inner face 3 µm across, 0.5 µm
walls, axis along x, `εr = 1`, lengths 4 and 8 µm.

| `panel_size_um` | panels (both lengths) | measured `dC/dL` | vs closed form |
| --------------- | --------------------- | ---------------- | -------------- |
| 2.00 µm         | 204                   | 0.05027580 fF/µm | −8.85%         |
| 1.00 µm         | 540                   | 0.05235424 fF/µm | −5.09%         |
| 0.50 µm         | 1760                  | 0.05390826 fF/µm | −2.27%         |

Measured 2026-09-22 with the near-field quadrature kernel (#2061); the 2 µm
and 1 µm rows re-measured 2026-12-24 with the rectangular panel self term
([#10895](https://github.com/2AMLogic/klayout-tools/issues/10895)), which
the 0.5 µm row's all-square mesh is insensitive to.

Closed form: **0.05515975 fF/µm**. **Stated tolerance**: 3% at
`panel_size_um = 0.5` (measured: 2.27%). An independent finer run at
`panel_size_um = 0.25` lands at −0.68%, confirming the trend continues; it is
not in the test suite because that level costs tens of seconds (~7000 panels
across both lengths). The residual sits below the closed form for the same
reason the Kirchhoff band widened: the constant-density basis
under-resolves the corner-adjacent charge the inner conductor's edges
concentrate, and the pre-#2061 centroid kernel's over-coupling was
partly masking it.

### 4. Enclosure — `C_inner,inner = −C_inner,outer`

For a conductor fully surrounded by a shield, every field line from the inner
conductor terminates on the shield, so the Maxwell matrix's diagonal and
off-diagonal entries are equal and opposite. The fixture's tube is
open-ended, so the equality holds only up to end leakage — which must shrink
as the line lengthens:

| length | `1 + C01/C00` (leakage) |
| ------ | ----------------------- |
| 4 µm   | 4.90%                   |
| 8 µm   | 2.50%                   |

### 5. Permittivity linearity — `C(εr) = εr · C(1)`

The Laplace problem is linear in `ε`, so this is exact, and it is asserted at
`rel=1e-12` (round-off, not tolerance).

### 6. The near/far kernel-split boundary — an accepted discretisation artifact (#2323)

The near-field/far-field split (#2061) switches kernels at a hard distance
cutoff: pairs with centroid separation `d < 3·(r_i + r_j)` (panel
circumradii) get the Gauss-quadrature panel integral, everything farther out
gets the centroid point-charge kernel. The two kernels are different
approximations of the same potential coefficient, so a pair sitting exactly
at the cutoff gets a matrix entry that depends on which side of it the pair
lands: an **entry-level discontinuity** at the boundary, first probed during
PR #2322's review (issue #2323, reported as ~0.23%).

Measured (order-4 symmetrised collocation quadrature vs the centroid kernel,
for equal 1 µm square panels placed with centroid separation exactly at
`d = 3·(r_i + r_j)`; executable form:
`solver::tests::kernel_disagreement_at_the_threshold_stays_under_the_
documented_artifact_band`, re-run with
`cargo test -p klt-mom-native kernel_disagreement -- --nocapture`):

| pair shape at the boundary | kernel disagreement |
| -------------------------- | ------------------- |
| facing coaxial squares | 0.4585% |
| coplanar edge gap (the #2323 probe's pair) | 0.2303% |
| coplanar diagonal | 0.2360% |
| perpendicular (wall/floor) | 0.1141% |
| unequal sizes 2:1, facing | 0.5070% (worst) |

**Decision: document, don't blend.** The entry-level artifact is bounded by
**0.6%** (asserted band: measured worst 0.51%), but the entry level is not
what the oracles in this document gate — the solved capacitance matrix is.
Moving the threshold **±20%** (3.0 → 2.4 / 3.6) walks every panel pair
within that band of the boundary across it and re-solves, which is the
worst-case version of "a refinement sweep or geometry change moves entries
across the threshold" (executable form:
`threshold_perturbation_moves_the_solution_far_less_than_the_agreement_band`
in the default suite at 1.0 µm panels;
`threshold_perturbation_report -- --ignored --nocapture` in release mode at
the oracle's 0.5 µm operating point; measured with the #2061 kernel):

| fixture (0.5 µm panels) | panels | pairs switching (−20% / +20%) | worst solved-entry movement |
| ----------------------- | ------ | ----------------------------- | --------------------------- |
| parallel plates 10 × 10 µm, 1 µm gap | 800 | 15004 / 12852 | 0.1110% |
| coupled lines 20 × 2 × 0.6 µm, 1 µm gap | 816 | 9876 / 10052 | 0.0063% |
| shielded pair (the FastCap-oracle fixture) | 3068 | 69580 / 88352 | 0.0781% |

Even with up to ~88 000 pairs (≈1.9% of all pairs) forced across the
boundary at once, the solved matrix moves at most **0.111%** — a ~27×
margin under the 3% FastCap-oracle agreement band, and the flat-plate
band is the same 3%. The CG solve's charge redistribution damps the
entry-level kernel mismatch by another factor of several. A blended/ramped
transition band would add a third kernel regime (its own tuning knob, its
own boundary artifacts) to remove a mismatch that never reaches the
documented accuracy budget, so the hard cutoff stays and this section is
the record of why.

Two tests pin the artifact so it cannot grow silently: the boundary
predicate's strict-`<` semantics at exactly `d = 3·(r_i + r_j)`
(`near_field_predicate_is_strictly_less_at_the_threshold`), and the
kernel-disagreement and threshold-sensitivity bands above.

## Convergence under refinement

Two independent demonstrations, because they answer different questions.

### Against the solver's own extrapolated limit (parallel plate)

Standard three-mesh Richardson procedure: with `d₁ = v₀ − v₁`, `d₂ = v₁ − v₂`
and refinement ratio `r = 2`, the observed order is `p = ln|d₁/d₂| / ln r`
and the extrapolated limit is `v₂ + d₂ / (r^p − 1)`.

Fixture: 8 × 8 µm plates, `d = 1 µm`, `εr = 1`.

| `panel_size_um` | panels | `−C01` | rel. error vs limit |
| --------------- | ------ | ------- | ------------------- |
| 1.00 µm | 128  | 0.64184971 fF | 7.7547% |
| 0.50 µm | 512  | 0.66000137 fF | 5.1460% |
| 0.25 µm | 2048 | 0.67204672 fF | 3.4149% |

Measured 2026-09-22 with the near-field quadrature kernel (#2061).
**Observed order of convergence: p = 0.59**; Richardson limit
**0.69580754 fF**. With the kernel corrected, what the sequence converges at
is the constant-density basis's intrinsic rate against the plate-edge charge
concentration — no longer disguised by the old centroid kernel's
faster-shrinking over-coupling error. Two pieces of evidence that this is
the discretisation, not a kernel defect: FastCap, solving the same fixture
at `panel_size_um = 0.25`, measures 0.671246 fF — 0.12% from this solver's
finest level — and its own refinement (1.9400 → 1.9502 fF on the 10 µm
plates as `panel_size_um` halves 0.25 → 0.125) shows the same slow, ~half
order-of-convergence rate. The gate therefore asserts `p ≥ 0.4` for this
fixture — a floor set by co-witnessed measurement, not a fit — and still
rejects stagnant or diverging sequences outright.

### Against the analytic oracle (square coax)

The coax table in §3 *is* a convergence study with a known exact answer:
error 4.48% → 0.75% under one halving, i.e. an **observed order of 2.58**
measured against the closed form rather than against an extrapolation. This
is the stronger of the two statements — it rules out the failure mode where a
solver converges cleanly to the *wrong* number.

### A non-converging solver is not accepted

Issue #719 is explicit that the rate must be *gated*, not merely reported.
`ConvergenceReport.converged` requires both that successive refinements move
the answer strictly less each time and that the observed order reaches the
fixture's stated floor — first order by default, with the parallel-plate
fixture's FastCap-co-witnessed 0.4 floor as the one documented exception
(below). The gate is shown to fire three ways:

1. **On real solver output.** Run the same harness in the solver's documented
   breakdown regime — `panel_size_um` far larger than the plate gap, where a
   constant-density panel cannot resolve the charge facing a narrower gap
   (flagged by the discretisation warnings, #2061) — and refinement makes
   the answer move *more*, not less:

   | `panel_size_um` | `−C01` (10 × 10 µm plates, `d = 0.1 µm`) |
   | --------------- | ---------------------------------------- |
   | 4.0 µm | 2.706102 fF |
   | 2.0 µm | 4.318839 fF |
   | 1.0 µm | 7.022468 fF |

   Measured 2026-09-22 with the near-field quadrature kernel: observed order
   **−0.75**, and every solve carries a coarseness warning naming
   `panel_size_um`. `converged` is `False`. (The mutual term's *sign* — the
   old failure mode here, where the centroid kernel flipped it positive —
   survives the #2061 kernel fix, which is precisely why the coarseness
   diagnostic now carries this warning instead.)

2. **On synthetic sequences with known behaviour** — exactly first order,
   exactly second order (accepted); stagnant (`p = 0`), diverging (`p < 0`),
   and convergent-but-below-the-stated-floor (`p = 0.5` against the default
   first-order floor) (all rejected).

3. **By construction** — the estimator returns `p ≤ 0` for any sequence whose
   successive differences do not shrink, so there is no path by which a
   non-converging sequence reports "converged".

## Inductance/resistance

Phase 1a of the Method-of-Moments epic, delivered by
[#797](https://github.com/2AMLogic/klayout-tools/issues/797), which extends
`klt mom` to PEEC (Partial Element Equivalent Circuit) partial-inductance and
DC-resistance extraction alongside the capacitance solve above (see
[`docs/cli/mom.md`](../cli/mom.md#peec-inductanceresistance) for the method
and the bar-shaped-conductor MVP scope). The executable form of this section
is `tests/test_mom_peec_validation.py`; re-run
`pytest tests/test_mom_peec_validation.py -v --capture=tee-sys` to reprint
the numbers below.

### Why re-derived, not cited

Unlike the capacitance solver's oracles above (each a well-known closed
form, safely recalled and cross-checked against a second source), the
standard PEEC partial-inductance literature (Ruehli 1972; Hoer & Love 1965's
exact rectangular-bar formulas) has multi-term closed forms whose exact
coefficients #797's Curator review flagged as unsafe to transcribe from
memory. Live web search was not usable from the build environment either at
that time (queries came back with unrelated decoy results rather than a
clean failure). #797 shipped with the mutual-term Neumann double integral
**independently re-derived from first principles and numerically verified**
(symbolic integration via `sympy`), but paired it with an equal-area-circle
substitution for each filament's own self term (a circular cross-section's
self geometric mean distance, self-GMD, Monte-Carlo-verified rather than
transcribed) — safe to derive, but not exact for a rectangular filament: a
square's *true* self-GMD is ~1.7% larger than the equal-area circle's, which
systematically over-predicted self inductance by a measured ~0.3%
([#836](https://github.com/2AMLogic/klayout-tools/issues/836)).

#836 closed that gap by porting Hoer & Love's exact rectangular-bar closed
form for the self term specifically (`native/mom/src/peec.rs`'s
`self_partial_inductance_nh`), while keeping the mutual-term Neumann formula
above unchanged (filaments in `discretize_bars`'s grid never coincide, so the
thin-filament limit it assumes is accurate there). The same
transcription-trust problem #797 was worried about applies here too, so the
closed form is **not taken on trust**: it is defined by the property
`d^6 f / dx^2 dy^2 dz^2 = 1 / sqrt(x^2 + y^2 + z^2)`, and
`f_is_the_sixfold_antiderivative_of_the_static_kernel` checks exactly that by
sixth-order finite differencing, independently of any inductance formula — a
dropped term or sign error cannot survive it. The assembled self-inductance
is further cross-checked against the classical mean-distance asymptote for a
long straight bar, whose two constants (the cross-section's self geometric
and arithmetic mean distances) are themselves computed from their integral
definitions by quadrature, not transcribed. See `native/mom/src/peec.rs`'s
module docs for the full derivation of both the #797 mutual term and the
#836 self term.

[#1842](https://github.com/2AMLogic/klayout-tools/issues/1842) (increment
(ii) of `mom-general-conductor-geometry.md`'s two-increment plan) extends the
#797 mutual-term formula from parallel/aligned/equal-length filament pairs
to **arbitrary relative orientation and offset** — Grover's general
filament-pair result — which is what lets `classify_bars` (formerly
`classify_shared_axis_bars`) drop its shared-axis and shared-axial-span
checks, unlocking cross-axis and offset conductor geometry (an L-shaped
loop, a coiled/spiral winding). The same discipline applies again: the
general closed form is **re-derived, not transcribed**, and checked three
independent ways in `native/mom/src/peec.rs` —
`skew_antiderivative_is_the_double_antiderivative_of_the_static_kernel`
(the defining-property finite-difference check, the same technique
`f_is_the_sixfold_antiderivative_of_the_static_kernel` uses),
`skew_formula_matches_brute_force_quadrature` (a from-scratch 2-D
Gauss-Legendre quadrature over the raw double integral, sharing no code with
the closed form), and `skew_formula_reduces_to_the_parallel_closed_form`
(the required regression: the general formula reproduces the #797 closed
form exactly, in the parallel/aligned/equal-length degenerate case, to the
same `max_relative = 1e-6` that formula is already validated to).

### 0. Self-inductance closed form vs the mean-distance asymptote

The oracle #836 added, and the one that is *not* shape-substituted (unlike
Rosa's formula in §1 below): the classical mean-distance asymptote for the
partial self-inductance of a long straight bar,

```
Lp = (mu0 * l / 2*pi) * [ ln(2*l / GMD) - 1 + AMD/l + O((a/l)^2) ]
```

with `GMD`/`AMD` the cross-section's self geometric/arithmetic mean
distances — computed by 2-D quadrature straight from their `E[ln|r1-r2|]` /
`E[|r1-r2|]` definitions
(`self_gmd_of_a_square_matches_its_published_value`,
`self_mean_distance_of_a_square_matches_its_published_value`), reproducing
Rosa's published `GMD/a = 0.44705` (measured: `0.44704916`) and the classical
`AMD/a = 0.521405433` to `1e-8` relative. This is checked directly against
`self_partial_inductance_nh` (one filament, no bundle averaging), not
end-to-end through `klt mom`.

Fixture: 200 µm long, 0.25×0.25 µm square cross section (`l/(w+t) = 400`,
deep in the asymptote's regime — also the slender-bar geometry that a naive
port of the closed form without the far-field guard misfires 6.3% low on;
see `native/mom/src/peec.rs`'s "far-field branch" module docs).

| computed self-inductance | mean-distance asymptote | rel. error |
| ------------------------- | ------------------------ | ---------- |
| 0.287339648 nH             | 0.287339895 nH            | 8.598e-7   |

**Stated tolerance**: `5e-6` (measured: `8.6e-7`, ~6x headroom).

### 1. Straight-wire self-inductance — Rosa's formula

Rosa's classical DC (uniform current density) partial self-inductance of an
isolated straight round wire:

```
L = (mu0 * l / 2*pi) * (ln(2*l / a) - 3/4)
```

`klt mom`'s bar is rectangular, not round; the oracle's radius `a` is taken
as the equal-area circle's, `a = sqrt(width * height / pi)` — a
**shape-substituted oracle**, the same role the Kirchhoff-disk oracle plays
for the capacitance solver's square plates (§2 above). Because the oracle
itself is circular, the gap between it and `klt mom`'s (now-exact, per §0)
rectangular self term is the same ~1.7%-in-GMD, ~0.2%-in-inductance offset
regardless of #836's fix — this section is a shape-substituted end-to-end
pipeline sanity check, not the precision claim for the self term (§0 is).

Fixture: 2000 µm long, 4×4 µm square cross section (aspect ratio 500:1),
copper conductivity, `filament_size_um = 0.5`.

| measured `L₀₀` | Rosa oracle | rel. error | filaments |
| -------------- | ----------- | ---------- | --------- |
| 2.685629 nH    | 2.692048 nH | 0.2384%    | 64 (8×8)  |

**Stated tolerance**: 2% (measured: 0.24%, well inside — and in the expected
direction, slightly below the oracle, matching the theoretical circle-vs-
square GMD gap rather than solver imprecision).

### 2. Loop inductance — the two-wire transmission-line formula

For two identical parallel round wires of separation `D` (`a << D << l`):

```
L' = (mu0 / pi) * (ln(D/a) + 1/4)      [per unit length]
L_loop = 2 * (L_self - M(l, D))         [in the same asymptotic limit]
```

Fixture: 5000 µm long, 4×4 µm bars ("go"/"return"), 60 µm separation
(`l ≫ D ≫ a` throughout), `filament_size_um = 0.5`.

| measured `L_loop` | two-wire-line oracle | rel. error |
| ------------------ | --------------------- | ---------- |
| 7.007499 nH         | 7.060830 nH            | 0.7553%    |

**Stated tolerance**: 5% (measured: 0.76%) — looser than the straight-wire
check because the loop oracle compounds two asymptotic approximations
(`l ≫ a` *and* `l ≫ D`), each contributing its own residual (also a
shape-substituted, circular-radius oracle, same caveat as §1).

### 3. DC resistance — exact

`R = length / (conductivity * cross_sectional_area)` is Ohm's law for a
uniform bar — no approximation. Checked at `rel=1e-9` (round-off, not
tolerance), on a 200 µm × 2×2 µm copper bar.

### Convergence under filament refinement

Same fixture as §1 above (2000 µm, 4×4 µm bar), four filament-grid
refinement levels (1×1 → 2×2 → 4×4 → 8×8 filaments):

| `filament_size_um` | filaments | `L₀₀`         |
| ------------------- | --------- | ------------- |
| 4.00 (1×1)           | 1         | 2.68555391 nH |
| 2.00 (2×2)           | 4         | 2.68660626 nH |
| 1.00 (4×4)           | 16        | 2.68592860 nH |
| 0.50 (8×8)           | 64        | 2.68562896 nH |

Successive `|differences|`: `0.001052 → 0.000678 → 0.000300` nH — each step
strictly smaller than the last (the gate this test asserts, mirroring §"A
non-converging solver is not accepted" above). Post-#836 the self term no
longer contributes to this refinement signal at all (`self_partial_inductance_nh`
is exact for every filament regardless of grid), so what is left is purely
the bundle-of-filaments average's convergence as the mutual-term thin
-filament approximation is resolved on a finer cross-section grid — a
different (and, per the smaller absolute differences above, already tighter)
signal than pre-#836's coupled self-GMD-and-bundle convergence.

### 4. Systematic self-inductance error vs a square-bar geometry sweep

The five square-bar geometries #836 measured the pre-fix ~0.24–0.37%
over-prediction on, re-measured end-to-end through `klt mom` (`filament_size_um`
chosen for a 10×10 filament grid per bar) against the §0 mean-distance
asymptote:

| bar (`l × a × a`)      | pre-#836 (equal-area circle) | post-#836 (exact rectangle) | asymptote    |
| ------------------------ | ------------------------------ | ------------------------------ | ------------ |
| 100 × 1 × 1 µm            | 0.102501 nH (+0.32%)            | 0.102175 nH (+0.0028%)          | 0.102172 nH  |
| 20 × 1 × 1 µm              | 0.014132 nH (+0.37%)            | 0.014080 nH (+0.0041%)          | 0.014080 nH  |
| 10 × 1 × 1 µm              | 0.005723 nH (+0.30%)            | 0.005704 nH (+0.0306%)          | 0.005706 nH  |
| 200 × 0.25 × 0.25 µm      | 0.288027 nH (+0.24%)            | 0.287342 nH (+0.0006%)          | 0.287340 nH  |
| 50 × 2 × 2 µm              | 0.037519 nH (+0.37%)            | 0.037379 nH (+0.0013%)          | 0.037380 nH  |

The remaining residual (all `< 0.05%`, vs. the `~0.3%` before) is the
mutual-term bundle-averaging approximation and the asymptote's own
`O((a/l)^2)` remainder, not the self-GMD substitution #836 removed.

### 5. Generalized filament-pair formula (issue #1842): a spiral fixture

[#1842](https://github.com/2AMLogic/klayout-tools/issues/1842)'s stated
validation oracle was "FastHenry on a spiral fixture (2-3 turns) — a simple
2-3 turn square or octagonal spiral with known FastHenry-computed
inductance", since FastHenry is the classical reference filament-based PEEC
extractor for exactly this geometry class. **FastHenry is not that oracle,
and never will be** — the operator ruling on
[#1886](https://github.com/2AMLogic/klayout-tools/issues/1886) (2026-09-18)
resolved the licensing question
[`em-field-sim-spike.md`](em-field-sim-spike.md) had recorded as open, and it
resolved against FastHenry on two independent grounds:

1. **Unpackaged.** There is no `fasthenry` package in Debian/Ubuntu (`apt-get
   install fasthenry` → "No such package"), Homebrew, or PyPI. The earlier
   claim in this section that it "*is* packaged for Debian/Ubuntu" was
   wrong; CI would have had to build the sources itself.
2. **Not open source.** Those sources carry MIT RLE's 1990s research notice
   rather than an OSI license — present in FastHenry's own core
   (`src/fasthenry/induct.h`, `mulGlobal.h`) and in the FastCap-derived
   `zbuf/` code in every mirror (`ediloren/FastHenry2`,
   `ediloren/FastCap2`, and the `fasthenry-3.0wr` tarball inside
   `wrcad/xictools`, whose Apache-2.0 wrapper explicitly does not override
   inherited terms):

   > Permission to use, copy and modify for internal, noncommercial purposes
   > is hereby granted. Any distribution of this program or any part thereof
   > is strictly prohibited without prior written consent of M.I.T. […]
   > LICENSEE agrees not to make any copies except for LICENSEE'S internal
   > noncommercial use.

   The distribution clause forecloses not just vendoring but any future
   clean port of the code, so FastHenry is out permanently: **never a
   dependency, never an oracle, never ported.**

The criterion is instead closed out against
**[PyPEEC](https://github.com/otvam/pypeec)** (Dartmouth College, MPL-2.0,
JOSS [10.21105/joss.06644](https://doi.org/10.21105/joss.06644)) — the
modern, permissively-licensed solver in the same method class: 3-D
quasi-magnetostatic PEEC with an FFT-accelerated dense operator, extracting
terminal R/L from a voxelised geometry. Two independent checks now cover this
fixture:

- **In-repo, Rust**: `native/mom/src/peec.rs`'s
  `square_spiral_inductance_matches_independent_filament_oracle` validates
  the new capability against **the same method** — filament-based PEEC with
  Grover's general filament-pair formula — via a from-scratch second
  implementation that shares no code with `native/mom/src/peec.rs`'s
  production path: each spiral segment reduced to a single centreline
  filament (no cross-section bundle averaging), Rosa's closed-form self term
  (the same independent oracle §1 above already uses), and
  `brute_force_mutual_geom_um`'s 2-D Gauss-Legendre quadrature (not
  `mutual_geom_um`/`skew_antiderivative`) for every segment pair's mutual
  term. It is a genuine cross-check of the new physics (a real spiral corner
  turns axes; a real spiral's non-adjacent turns are parallel but offset and
  unequal in length — exactly what #1842 unlocks), but it is still this
  repo's own code, in the same language, by the same author.
- **External, Python**: `tests/test_mom_pypeec_cross_validation.py` +
  `scripts/mom_pypeec_reference.py` run PyPEEC on the same fixture in CI and
  compare — the genuinely-external check, with no correlated failure mode.
  See [`mom-cross-validation.md`](mom-cross-validation.md)'s "The spiral
  fixture's oracle" section for the methodology, and the measured numbers
  below.

Fixture: a 2-turn square spiral (8 segments), starting side 60 µm, 15 µm
pitch growth per turn, 2×2 µm cross-section, `filament_size_um = 1.0`
(2×2 filaments per segment). Each segment is modeled as its own PEEC
conductor (this fixture predates the series-path winding support of
[#2730](https://github.com/2AMLogic/klayout-tools/issues/2730), which models
a spiral as one conductor — see "Series-path winding" below); the total spiral inductance is the signed sum
`sum_i sum_j sign_i * sign_j * L[i][j]` over the full partial-inductance
matrix, `sign_i` correcting for the segments whose physical winding
direction runs opposite to `discretize_bars`' box-low-to-high filament
convention (the same external sign correction the two-wire "loop" fixtures
elsewhere in this document apply via `L[0][0] + L[1][1] - 2*L[0][1]`,
generalised to more than two segments).

| measured total (klt mom PEEC) | independent single-filament oracle | rel. error |
| ------------------------------ | ------------------------------------- | ---------- |
| 0.637718 nH                     | 0.638065 nH                            | 0.0542%    |

**Stated tolerance**: 2% (measured: 0.054%) — looser than the measured value
to leave headroom, the same convention every oracle in this document uses;
the residual is expected (the oracle's single-filament-per-segment
approximation skips the cross-section bundle averaging the production path
does).

That fixture's executable form is a **Rust** unit test — re-run `cargo test
-p klt-mom-native square_spiral_inductance -- --nocapture` from `native/mom`
to reprint the numbers above, not the `pytest
tests/test_mom_peec_validation.py` command this document's introduction gives
for the rest of this section.

#### The external PyPEEC comparison (issue #1886)

`tests/test_mom_pypeec_cross_validation.py` runs the same spiral through
`klt mom`'s Python entry point (`run_mom`, so the whole `klt mom` stack, not
just the Rust inductance kernel) and through PyPEEC as a subprocess, at
`voxel_pitch_um = 1.0` (2 voxels across the bar, 2 through it) and 100 MHz:

| quantity | klt mom PEEC | PyPEEC (external oracle) | rel. error |
| -------- | ------------ | ------------------------ | ---------- |
| total inductance | 0.637886 nH (32 filaments) | 0.635732 nH (2640 conductor voxels of 22684) | 0.339%     |
| DC resistance    | 2.887500 Ω                 | 2.865452 Ω                                   | 0.769%     |

**Stated tolerance**: 2% on the inductance (measured: 0.339%) — the same band
the Rust fixture states against its in-repo oracle, and for the same reason:
each solver carries its own discretisation error and the two budgets can add
rather than cancel. The resistance is a secondary metric with a deliberately
loose 10% band (measured: 0.769%): the two solvers model the **corners**
differently — `klt mom` reports the exact 1-D bar resistance summed over the
eight legs (`ρ · 660 µm / 4 µm²` = 2.8875 Ω, current strictly along each
leg's own axis) while PyPEEC solves the real 3-D distribution, in which the
current cuts each corner diagonally and so travels slightly less than the
full centreline length, which is why PyPEEC's value sits just below.

Two conditions were measured rather than assumed, since the comparison is
only meaningful if both hold:

- **Frequency independence** (the quasi-DC regime both solvers model — copper's
  skin depth at 100 MHz is ~6.6 µm, over 3× the bar's largest cross-sectional
  dimension): PyPEEC reports 0.635732 nH at 10 MHz, 0.635732 nH at 100 MHz,
  and 0.635730 nH at 500 MHz.
- **Convergence under voxel refinement**: halving the voxel pitch to 0.5 µm
  (21120 conductor voxels of 181472, ~9 s and ~230 MB vs. ~2 s at 1.0 µm)
  moves PyPEEC's answer to 0.636108 nH — +0.059%, i.e. *toward* `klt mom`'s
  value, and an order of magnitude inside the stated tolerance. CI uses the
  1.0 µm mesh.

The `klt mom` number here (0.637886 nH) differs slightly from the Rust
fixture's (0.637718 nH) because the two fixtures handle corner metal
differently, and deliberately so. The Rust fixture lets adjacent segment
boxes **overlap** by one 2×2 µm square at each corner (harmless there: it
calls the inductance path directly). The Python fixture cannot — it goes
through the full `run_mom`, whose capacitance solver rejects intersecting
conductors outright (coincident boundary panels make the
potential-coefficient matrix singular, and `klt mom` detects that and errors
rather than returning nonsense). Its eight boxes therefore **tile** the
trace: each end that meets another leg is pushed forward by half a width
along its own direction, so every corner square belongs to exactly one leg.
`scripts/mom_pypeec_reference.py` builds PyPEEC's voxel geometry from the
identical rule, independently implemented, so both solvers in *this*
comparison see exactly the same metal.

Re-run it with:

```bash
uv sync --extra dev --group mom --extra mom-pypeec-cross-validation
uv run --extra dev --group mom --extra mom-pypeec-cross-validation \
  pytest tests/test_mom_pypeec_cross_validation.py -v --capture=tee-sys
```

The test skips with an explicit reason when `pypeec` is not installed, and
`.github/workflows/ci.yml`'s mom leg carries a matching "no silent skip"
assertion step so a skip can never be the only thing CI sees — it greps the
tee'd pytest log for skip markers rather than re-asserting `import pypeec`
(issue #2307), which observes what pytest actually did instead of only one of
the module's two skip gates.

The module also carries a **falsifiability control**,
`test_the_comparison_can_actually_fail`, in the same role
`tests/test_mom_capacitance_oracle.py`'s control plays for the FastCap
pairing ([`fastcap-oracle.md`](fastcap-oracle.md)): it checks `klt mom`'s
clean-spiral answer against PyPEEC's answer for a *seeded-defect* spiral
(`start_side_um` 60 → 45 µm, the innermost side shrunk 25%) and requires the
result to land **outside** the 2% agreement band — measured **32.54%**,
versus 0.34% when the defect is removed. Without it, both agreement tests
above would pass just as happily if the oracle ignored the geometry it was
handed and re-solved a cached or default spiral, making "they agree" a
tautology rather than a falsifiable claim.

#### Single-conductor series winding (issue #2729)

The same two-turn spiral requested as **one** conductor (all eight tiled
boxes on one layer, `compute_inductance: true`) now solves directly as a
series path. Measured (`tests/test_mom_pypeec_cross_validation.py`, filament
1 µm, PyPEEC 5.8.0, 2640 conductor voxels, `scripts/mom_pypeec_reference.py`
run as its own subprocess; the module is asserted to run, not skip):

| Quantity | klt mom, one conductor | Comparison | rel. diff | Budget |
|---|---|---|---|---|
| L | 0.637718 nH | signed-leg reduction 0.637886 nH | 0.026% | 2% |
| L | 0.637718 nH | PyPEEC 0.635732 nH | 0.312% | 2% (unchanged) |
| R | 2.8875 ohm | PyPEEC 2.865452 ohm | 0.769% | 10% (unchanged) |

The one-conductor value equals the Rust-only overlapping-box fixture's
0.637718 nH to the printed digits (centreline legs, volume-conserving
corners); the 0.026% difference to the eight-conductor reduction is only the
legacy legs' drawn-box lengths versus vertex-to-vertex electrical lengths.
Native unit tests (`peec.rs`) add: analytic series resistance of an L and of
a U with unequal widths (exact), `L(L-path) = L_a + L_b` (perpendicular legs,
1e-12), a U with unequal leg widths equal to the signed-leg reduction
(1e-12), invariance to box order, collinear subdivision and whole-path
reversal (1e-12), mutual-sign agreement with the signed-leg reduction, and
refinement convergence within 1% (1 µm -> 0.5 µm filaments). FastHenry stays
excluded (#1886).

## Full-wave frequency sweep

Phase 2a of the Method-of-Moments epic, delivered by
[#893](https://github.com/2AMLogic/klayout-tools/issues/893), which extends
`klt mom` from the quasi-static solves above to a genuine frequency-domain,
full-wave sweep — a retarded free-space Green's function
(`exp(-jkR)/(4*pi*R)`) rather than the quasi-static `1/(4*pi*R)` kernel — for
the same bar-shaped-conductor geometry PEEC uses (see
[`docs/cli/mom.md`](../cli/mom.md#full-wave-frequency-sweep) for the method
and scope). The executable form of this section is
`tests/test_mom_fullwave_validation.py`; re-run
`pytest tests/test_mom_fullwave_validation.py -v --capture=tee-sys` to
reprint the numbers below.

### The oracles

- **Two-wire transmission-line characteristic impedance** — for two
  identical parallel round wires of radius `a` separated by `D` (`a << D`),
  `Z0 = (eta0 / pi) * acosh(D / (2*a))`, `eta0 = sqrt(mu0/eps0)` the
  free-space wave impedance. Same shape-substituted-oracle convention as the
  inductance/resistance section above (`a` is the equal-area-circle radius
  of the square bar cross-section).
- **TEM propagation** — in a homogeneous, lossless background medium, any
  uniform two-conductor transmission line's propagation constant is exactly
  `gamma = j*omega*sqrt(er)/c0` (`beta = omega*sqrt(er)/c0`, `alpha = 0`),
  independent of the line's cross-sectional geometry — the identity
  `L' * C' = er / c0^2` any TEM line satisfies. Unlike the `acosh` oracle
  above, this one is **not** shape-substituted: it holds exactly for this
  fixture's vacuum background regardless of the bar cross-section or
  separation, so it is the tighter of the two checks in principle (its
  measured error below is the solve's own MVP approximations — the
  equivalent-thin-wire shape substitution and the finite bar's end effects
  on `L'` and `C'` — not the oracle; the axial fill has been exact within a
  run since #11726).

### 1. Characteristic impedance vs the two-wire-line closed form

Fixture: 500 µm long, 2×2 µm bars ("go"/"return"), 40 µm separation,
`panel_size_um = 2.0`, `segment_size_um = 5.0`, 1 MHz (`k*length ~= 1.6e-5`,
deeply quasi-TEM).

| measured `Z0` | two-wire-line oracle | rel. error |
| -------------- | --------------------- | ---------- |
| 417.8798 ohm    | 427.7799 ohm           | 2.31% low  |

**Stated tolerance**: 10% (measured: 2.31%) — looser than the static
loop-inductance check's 5% (`docs/design/mom-validation.md`'s
"Inductance/resistance" section) because this measurement compounds three
independent MVP approximations rather than one: the capacitance solve's own
point-collocation discretisation error, the full-wave solve's
equivalent-thin-wire shape substitution, and the finite-length/end-effect
gap between a 500 µm finite bar and the oracle's infinite-line assumption.
None of the measured 2.31% is axial mesh: at the 5 µm test mesh the loop
inductance `L11 + L22 − 2 L12` is 0.698371 nH against the finite-wire
Neumann formula's 0.698390 nH (3e-5; the Rust gate
`two_wire_loop_inductance_matches_the_finite_wire_formula_at_coarse_cells`),
which is itself 2.1% under the infinite-line value for 500 µm of line 40 µm
apart, while the panel solve's `C'` is 2.6% over the infinite-line formula —
`sqrt(0.979 / 1.026) = 0.977`. Before
[#11726](https://github.com/2AMLogic/klayout-tools/issues/11726) the same
mesh gave 452.37 ohm, 5.75% *high*: the midpoint self term's +10% on the
self inductance happened to cancel the end effect.

### 2. Propagation constant vs the TEM identity

Same fixture, at 1 GHz (large enough to measure `beta` precisely).

| measured `beta`  | TEM oracle `omega/c0` | rel. error | measured `alpha` |
| ------------------ | ------------------------ | ---------- | ------------------- |
| 21.001 rad/m         | 20.958 rad/m               | 0.20%      | 1.8e-9 Np/m (~0)     |

**Stated tolerance**: 10% (measured: 0.20%), attenuation asserted `< 0.1%`
of the phase constant (effectively lossless, as expected for a vacuum
background with no loss mechanism modeled). The residual is the same MVP
approximation budget as §1 above, since `beta` is derived from the same
measured `Z'`/`C'` pair — and mostly cancels there, `beta` going as
`sqrt(L' * C')` while the two end effects pull `L'` and `C'` opposite ways
(before #11726 this read 22.647 rad/m, 8.06%).

### Convergence under axial mesh refinement

Same fixture as §1. The gate
`test_characteristic_impedance_converges_under_segment_refinement` sweeps
80 → 5 µm; the 160 µm row and the three finer rows are a manual run:

| `segment_size_um` | `Z0`          | from the 0.5 µm value |
| -------------------- | --------------- | --------------------- |
| 160.00                 | 380.306929 ohm  | 9.0%                  |
| 80.00                  | 411.841432 ohm  | 1.45%                 |
| 40.00                  | 417.438857 ohm  | 0.107%                |
| 20.00                  | 417.792230 ohm  | 0.022%                |
| 10.00                  | 417.862536 ohm  | 0.0055%               |
| 5.00                   | 417.879819 ohm  | 0.0014%               |
| 2.00                   | 417.884642 ohm  | 0.0002%               |
| 1.00                   | 417.885330 ohm  |                        |
| 0.50                   | 417.885502 ohm  |                        |

Successive `|differences|` over the gate's five levels: `5.597425 ->
0.353373 -> 0.070306 -> 0.017283` — each step strictly smaller than the
last (mirroring the "A non-converging solver is not accepted" discipline
above). Since #11726 the same-run kernel is the exact static double
integral, so a wire's self term no longer depends on the cell size (up to
the retarded phase across a cell, `k * cell`); what the mesh still moves is
the go-return mutual, 40 µm away, on the
midpoint rule — second order in `cell / separation`: the loop inductance is
2.1e-3 off the finite-wire formula at 40 µm cells and 2.8e-5 at 5 µm (the
Rust gate above). Before it the same sweep read 921.567 → 686.122 →
531.408 → 452.367 ohm (40 → 5 µm), and this section read the 5.75% gap to
the oracle as refinement not yet finished; the fill was in fact converging
8% *above* this model's own limit, the self term overestimated by
`cell / a` against `2 ln(2 cell / a) − 2`.

### Same-run kernel and the benchmark spiral (#11726)

The overestimate is a property of the midpoint rule alone: for two
collinear cells of length `delta` on a wire of radius `a` it puts
`delta^2 / sqrt(a^2 + d^2)` where the static double integral of the reduced
kernel `1 / sqrt(a^2 + s^2)` has a closed form (`collinear_pair_integral`,
checked against its diagonal and far-field limits and against Simpson
quadrature). The exact form is additive over a run's cells, so a straight
wire reproduces the whole-wire integral `2 (l asinh(l/a) − sqrt(a² + l²) +
a)` at any cell size (4000 µm wire, 400 → 5 µm cells: 1e-6), and it carries
the retarded phase of the pair's centre distance. Inter-leg mutuals stay on
the midpoint rule, so a winding's pitch, not its radius, now sets the cell
size. On the benchmark spiral of `tests/helpers/mom_winding_fixtures.py`
(two turns, 660 µm of 2 µm path, 15 µm pitch — the fixture #10061's
two-port winding result is built on), series `L` at 1 GHz by cell size, the gate
`test_spiral_series_inductance_is_mesh_converged_at_the_example_meshes`:

| `segment_size_um` | cells | `L`        | from converged |
| ----------------- | ----- | ---------- | -------------- |
| 60.0                | 12    | 0.5901 nH  | 2.8%           |
| 30.0                | 24    | 0.6047 nH  | 0.4%           |
| 10.0                | 68    | 0.6072 nH  |                |
| 2.5                 | 264   | 0.6069 nH  |                |

The finding of #11726 was this table reading 3.44 nH and 1.81 nH on its
first two rows — the self term, not the spiral. The Rust gates in
`native/mom/src/fullwave/tests/winding.rs` pin the same behaviour on a
smaller spiral (90 µm side, 10 µm pitch: 3.56 nH at 60 µm cells against
0.638 nH with the exact kernel) and on the validation U (32 µm cells within
2.8e-4 of the 0.5 µm value, where 4 µm cells used to be 8.9% off).

### 3. Series-path winding (issue #2730)

A single open U winding (centreline (0,100) → (0,0) → (120,0) → (120,100) µm,
2×2 µm section, three tiled legs) swept as **one** conductor: the retarded
fill meshes each leg with its own direction, length and radius instead of
collapsing the turns to one straight wire. The oracle for the low-frequency
limit is the static series-path PEEC solve of
[#2729](https://github.com/2AMLogic/klayout-tools/issues/2729) on the same
request; the independent full-wave oracle is NEC2++ (see
[`mom-cross-validation.md`](mom-cross-validation.md#bent-path-driving-point-mode)).
PyPEEC is a *static* oracle and is not used for any full-wave number.

| Check | Measured | Bound |
|---|---|---|
| `Im(Z)/ω` at 1 kHz (0.5 µm cells) vs static PEEC `L` (0.271445 nH) | 0.256556 nH, **5.49%** below | 7% |
| …after the analytic self-term offset (+0.014894 nH) | **0.0017%** | 1% |
| `Im Z` at 5 GHz, cells 32 → 16 → 8 → 4 → 2 → 1 → 0.5 µm | 8.05767 → 8.05939 → 8.05984 → 8.05993 → 8.05995 → 8.05996 → 8.05996 Ω | 32 µm cells within 5e-4 of the 0.5 µm value (2.8e-4), 16 µm cells within 1e-4 (7e-5); before #11726, 4 µm cells were 8.9% off |
| L-path vs sum of its two perpendicular legs (Rust) | equal to 1e-9 | exact structure |
| U-path vs signed-leg reduction `Σ s_i s_j Z_ij` (Rust) | equal to 1e-9 | exact structure |
| Mutual to a parallel bar vs signed-leg sum (Rust) | equal to 1e-9 | exact structure |

**The 5.48% is a kernel convention, not discretisation error.** The retarded
fill's reduced thin-wire kernel is a *surface-current* wire of the equal-area
radius `a` (self term `ln(2l/a) − 1`); PEEC's filament bundle is the
uniform-current square bar (`ln(2l/GMD) − 1`, `GMD = 0.44705 w`). Per leg the
static value therefore exceeds the full-wave limit by
`µ0/(2π) · l · ln(a/GMD)`; over the 320 µm of centreline that is 14.894 pH,
and adding it closes the gap to 0.0058%. Inter-leg mutuals agree between the
two solvers. The same offset is present for straight bars, so winding results should
be read as thin-wire-kernel numbers: for static-accurate inductance use
`compute_inductance`.

**Cell size resolves the pitch, not the wire (#11726).** Until #11726 the
self term was the midpoint rule, which overestimates a cell's self integral
by `cell / a` against `2 ln(2 cell / a) − 2` until cells are comparable to
the equivalent radius (4 µm cells on `a = 1.13 µm`: 8.9% off; 1 µm:
0.033%), so the default `segment_size_um` was too coarse for a narrow
winding. Same-run pairs now carry the exact static double integral, and
what the mesh still has to resolve is the separation between coupled runs —
a winding's pitch — because inter-leg mutuals stay on the midpoint rule
("Convergence under axial mesh refinement" above).

## Layered-media Green's function

Delivered by [#10058](https://github.com/2AMLogic/klayout-tools/issues/10058)
(phase 1 of the layered-substrate epic
[#10057](https://github.com/2AMLogic/klayout-tools/issues/10057)), in
`native/mom/src/layered/`. The kernel tests cover the quasi-static potential
of a unit point charge. The [layered shunt tests](#layered-shunt-capacitance)
below exercise the capacitance and admittance returned by `klt mom`.

### Equations and provenance

Published literature only, per the epic's constraint. Under the `e^{jωt}`
phasor convention a layer's complex relative permittivity is
`ε̃ = ε_r − j σ / (ω ε₀)` and the potential of a unit charge is the
Sommerfeld integral `G = (1/4π ε₀) ∫ G̃(k) J₀(kρ) dk`, with `G̃` satisfying
`(d²/dz² − k²) G̃ = −δ(z − z′)/ε̃ₛ` in the source layer, `G̃` and `ε̃ ∂G̃/∂z`
continuous at every interface and `G̃ = 0` on the ground plane: the
quasi-static limit of Michalski & Mosig, "Multilayered media Green's
functions in integral equation formulations", *IEEE Trans. Antennas Propag.*
**45**(3), 1997, and the electrostatic form in Chew, *Waves and Fields in
Inhomogeneous Media* (IEEE Press, 1995), ch. 2. `G̃` is assembled per layer
as direct + single + double reflection from the local coefficient
`γ = (ε̃₋ − ε̃₊)/(ε̃₋ + ε̃₊)` folded through the bounce factors `e^{−2kh}`
(`ru`/`rd` in `layered/mod.rs`) — the structure Chow, Yang & Howard, "Complex
images for electrostatic field computation in multilayered media", *IEEE
Trans. MTT* **39**(7), 1991, start from. Where they fit the Sommerfeld tail
to images, this kernel integrates it: each term `c(k) e^{−kL}` is split into
its closed-form image `c(∞)/√(ρ² + L²)` and a remainder `∫ (c(k) − c(∞))
e^{−kL} J₀(kρ) dk`. For cross-layer transmission, reflections from the
source layer's far face are separate terms with path lengths `L + 2u`
(upward, `u` the distance to the bottom face) or `L + 2v` (downward, `v`
the distance to the top face). Their high-wavenumber limits contribute
closed-form images even when the source lies very close to that face.
Only full-layer bounces `e^{−2kh}` remain in the coefficients. For a fixed
stack, the remainder integrand therefore decays as `O(e^{−kΛ})`, with
`Λ = min L + 2 h_min` and a prefactor depending on the material
contrasts and spectral coefficients. The remainder is 16-point Gauss–Legendre
on one flat panel, log-spaced panels
(width 2 in `ln k`) below the decay scale `1/Λ` — a 750 µm wafer's spectral
transition at `k ≈ 7e−4 µm⁻¹` is what a uniform grid steps over — then
panels no longer than two decay lengths and a half-period of `J₀(kρ)`, out
to `k = 30/Λ` (exponential factor below `9e−14` at truncation). `J₀` is its
power series below 16 and
the Hankel asymptotic series beyond, both to round-off. **Phasor
convention:** `1/ε̃ = (ε_r + j σ/ωε₀)/|ε̃|²` has a positive imaginary part,
so the potential of a positive charge does too; the Maxwell capacitance, its
inverse, has a negative imaginary part and `jωC` a positive real part — the
dissipative sign.

### Closed-form limits

| Check | Fixture | Measured | Tolerance |
| --- | --- | --- | --- |
| Homogeneous limit, kernel | identical lossless layers (ε_r = 3.9), no ground plane | `images = remainder = 0` exactly; `direct = 1/(ε_r r)` to the last bit | exact |
| Homogeneous limit, same mesh | two 10 × 10 µm plates 1 µm apart, 0.5 µm panels — the fixture and tolerance of `iterative_solve_matches_direct_lu_solve_through_the_public_api` | potential matrix **bitwise identical** to the production fill; worst capacitance-entry movement `0.0` | `rel 1e-8` |
| Grounded homogeneous limit, kernel | ground plane under ε_r = 3.9, as one layer and as three identical layers, 8 points | worst `2.1e-12` vs `(1/r − 1/r′)/ε_r` | `1e-11` |
| Grounded, same mesh | the same two plates at 1.0 µm (one layer) and 2.5 µm (ground seen through a layer bounce) panels | worst entry movement vs the closed-form image-charge fill: `2.4e-14` and `1.3e-15` | `1e-9` |
| Single interface | Si under oxide, source in the oxide, 4 lossless and 3 lossy (σ = 2 S/m, 1 GHz) points | `< 1e-13` vs `(1/r + K/r_image)/ε̃` with `K = (ε̃₊ − ε̃₋)/(ε̃₊ + ε̃₋)` | `1e-13` |
| Reciprocity | a ground plane under Si (5 µm), oxide (1 µm) and air: four specified cross-layer pairs, and a point on an interface seen from both sides | `< 1e-9` | `1e-9` |
| Quadrature refinement | 9 points incl. a 750 µm wafer under a 3.75 µm epi and a 2 µm oxide, and source/field at different heights | `< 1e-9` between the default grid and one with every panel halved, depth 32, tail `1e-6` | `1e-9` |

The homogeneous-limit comparison uses the production solver as the
reference through the shared post-fill sequence (`solver::solve_from_matrix`,
the same right-hand sides, PCG and femtofarad assembly the production solve
runs), with each potential matrix built through its own kernel path. The
grounded same-mesh check is what validates the harness itself: the layered
kernel reproduces the image-charge fill `1/r − 1/r_image` through the same
panel quadrature (self term in polar coordinates, near field symmetrised),
so the exactness of the homogeneous limit is not an artifact of a harness
that ignores its correction.

### The nontrivial layered case

**Against an analytic series.** A 2 µm oxide slab (ε_r = 3.9) between a
silicon half-space (11.9) and air: each geometric term of the slab's image
series is one physical bounce path (`r = −γ₁γ₂ = −0.30`, so 40 terms are
exact to `1e-21`). Source at the slab's bottom face, middle and top face;
field in the slab, the substrate and the air; `ρ` from 0 to 30 µm — 29
points. Worst relative error **`8.1e-14`** (tolerance `1e-8`).

**Near a source layer's far face.** Two analytic transmitted-field image
series check the cases in which a partial-layer bounce determines the
near-interface field. A grounded oxide slab (ε_r = 3.9, 0..6 µm) under air
has a source 0.01 or 0.1 µm above ground and a field at or above its top
face, at ρ = 0 or 100 µm. The second fixture is a 2 µm oxide slab between
lossy silicon (ε_r = 11.9, σ = 10 S/m) and air at 1 GHz, with the source
0.001 µm below the top face and field 0.01 µm into the silicon at ρ = 0
or 100 µm. Each reference sums 100 pairs of direct and reflected images
(the round-trip ratio has magnitude below 0.6). Both fixture series and
source/field reciprocity agree within relative tolerance 1e-8. Worst
relative image-series errors are 6.0e-11 (grounded) and 3.5e-13 (lossy),
and worst reciprocity errors are 1.1e-10 and 2.4e-15 respectively
(`layered/tests/cross_layer.rs`).

**Against the interface conditions, stated differently.** The reflection
recursion is checked term by term against a plain linear solve of the
spectral problem — per-layer coefficients solved from the half-space decay,
continuity of `G̃` and of `ε̃ dG̃/dz`, and the ground plane's zero potential
(`layered/spectral_check.rs`) — across six media (a single interface, the
slab, a ground plane at the bottom, five layers, a lossy epi) at four
wavenumbers for every source/field layer pair: 759 configurations, worst
`5.2e-10`.

**Against an independent method.** The kernel *is* the potential of a unit
point charge, so it can be computed without any spectral reasoning:
`layered/fd_cross_check.rs` discretises `div(ε grad φ) = −δ/ε₀` in
cylindrical coordinates about the source's axis with cell-centred finite
volumes (harmonic-mean face permittivities, a zero-potential ground face, a
dipole open boundary hundreds of micrometres out on a stretched grid) and
solves with Jacobi-preconditioned CG — a volumetric PDE method, the
different method class [`em-validation.md`](em-validation.md) relies on to
cross-check `klt em` with `klt mom`. geode-fem is not a like-for-like
reference for the kernel itself (it reports capacitances of meshed
conductors, the phase-2 quantity) and was not runnable on the builder host
(no `geode` binary or Gmsh), so the kernel comparison uses this in-crate oracle.

Fixture: ground plane at −7 µm | silicon 11.9 (−7..−2) | oxide 3.9 (−2..0) |
air above, unit charge 0.5 µm above the oxide surface (the cell centre
nearest it), probed at fixed micrometre positions; each grid reads its
nearest cell centre and the kernel is evaluated there. Lossless, so the
frequency does not enter. Relative error of the finite-volume potential:

| Probe (µm, about) | Δ = 0.25 µm | 0.125 µm | 0.0625 µm | 0.03125 µm |
| --- | --- | --- | --- | --- |
| (1.9, 0.4), air at the surface | 0.140 % | 0.048 % | 0.022 % | 0.015 % |
| (3.9, 0.4), air | 0.205 % | 0.081 % | 0.048 % | 0.039 % |
| (7.9, 0.4), air | 0.403 % | 0.266 % | 0.219 % | 0.201 % |
| (1.9, 1.4), air above | 0.260 % | 0.040 % | 0.010 % | 0.021 % |
| (1.9, −0.5), inside the oxide | 0.088 % | 0.041 % | 0.018 % | 0.011 % |
| (3.9, −3.5), inside the silicon | 0.045 % | 0.019 % | 0.032 % | 0.034 % |

Second order where the charge's own cell dominates the error (the first four
rows), flat near 0.03 % where the open boundary does (the last two, and the
far probe). The gate (`the_kernel_matches_an_independent_finite_volume_solve`,
`cargo test`) asserts every probe improves from 0.25 to 0.125 µm and the
0.125 µm worst stays under 1 %; the four-grid table is
`cargo test --release finite_volume_cross_check_report -- --ignored --nocapture`.

### What this does not yet validate

- **General lossy multi-layer stacks.** The complex-`K` closed form, the
  lossy slab image series and the fixed-wavenumber interface solve validate
  finite conductivity on their fixtures. The volumetric oracle is lossless.

## Layered shunt capacitance

The production fill uses the full complex layered kernel at the existing
near-field quadrature and far-field centroids. At a horizontal interface
the direct charge and any zero-length images share the panel self term.
Horizontal panels integrate finite-height image charges analytically over
the same rectangle as the homogeneous self term (#10895).
Elevation pairs and radial separations are memoized at each frequency
using their exact floating-point keys. The cache uses no interpolation. A
translated, rotated and reversed lossy cross-interface pair agrees with
direct point evaluation within `rel 1e-11`.
A less regular mesh can have fewer cache hits. The charge solve uses one
complex LU factorization for all conductor drives at a frequency.

**Closed-form limits.** The 10 × 10 µm two-plate fixture above (1 µm
gap, 0.5 µm panels, all layers and the background at εr = 3.9, open
bottom) gives the legacy matrix entry for entry, within `rel 1e-8`.
The production grounded solve differs from the polar-integrated
image-charge reference above by at most 0.00145% for a single grounded
layer and 0.00770% for the split layer, within the 0.01% test tolerance.
The reference and production rules integrate the self-image differently.

**Thin layer under the conductor ([#10662](https://github.com/2AMLogic/klayout-tools/issues/10662)).**
On a layer far thinner than a panel the ground plane, or a conducting
substrate, is seen through that layer: its image sits in the numerically
integrated remainder of the kernel and is only as wide as the layer. The
horizontal self term integrates the remainder in polar coordinates over
the panel's own rectangle, bisecting each of the arc's three analytic
pieces (order-8 Gauss–Legendre) until the halves agree with the whole to
`1e-10` of the singular self term, within a budget of 256 bisections; a
1 µm panel on the 0.02 µm oxide takes 17, a 0.5 × 2 µm one 28. The order-4
tensor rule it replaces stepped over that image. The references are closed-form image series of
each stack — the grounded slab seen from above and from inside, the single
complex image over a lossy half-space — with the self term as an exact
radial average and the mutual terms in the production discretisation
(`solver/tests/thin_layer.rs`). Femtofarads; the lossy rows are Re C*
at 1 GHz:

| Fixture | Order-4 self term | Production = image series | Series, exact mutual integrals |
| --- | ---: | ---: | ---: |
| One 1 µm panel on a 0.05 µm εr 6 layer over a PEC plane, air above | 0.645 | 1.078973 | 1.078973 |
| 8 × 8 µm pad, 1 µm panels, on that layer, air above | 41.02 | 68.302818 | 68.301818 |
| Same pad, εr 5.99 above | 54.93 | 69.840346 | 69.835465 |
| Same pad inside a 1 µm εr 6 layer, 0.05 µm above the plane | 69.31 | 69.312656 | 69.308033 |
| Pad on a 0.2 µm oxide (εr 3.9, also above) over silicon (εr 11.9, 1000 S/m) | 12.30 | 12.309844 | 12.307884 |
| Oxide 0.1 µm | 22.57 | 23.323838 | 23.321046 |
| Oxide 0.05 µm | 35.71 | 45.385083 | 45.381902 |
| Oxide 0.02 µm | 45.36 | 111.481915 | 111.478561 |
| Oxide 0.02 µm, silicon 10 S/m | 13.27 | 8.993415 | 8.988959 |

The worst relative error against the series on the production mesh is
`3e-9` (tests allow `1e-6`; the issue's acceptance band is 1%). Exact
mutual integrals in place of the production near/far rule move the
references by at most `5e-4` relative, so the mutual terms do not
contribute to the defect. The vertical-face self term keeps its order-4
rule: for boxes resting on and inside these layers with 1 µm panels it
moves by at most `3e-5` relative between that rule and a 32 × 32
composite, because such a sidewall panel's centre is half a panel from the
layer and the remainder's feature is that wide. A face crossing a thin
layer is not covered by this measurement. Reproduce the analytic column
with
`uv run --script examples/em/layered_capacitance/thin_layer_reference.py`.

**Lossy parallel-plate limit.** A 200 × 100 µm pad sits 1 µm above a
PEC plane inside material of εr = 6 and σ = 0.12 S/m. The upper surface
of the dielectric is at z = 10,000 µm, with εr = 3.9 above it. For
uniform normal current, Y = (σ + jωε₀εr) A/d. The one-panel pad gives
2.43465 + j3.38614 mS at 0.5 GHz and 2.43465 + j13.54456 mS at 2 GHz.
The infinite-plate predictions are 2.40000 + j3.33795 mS and
2.40000 + j13.35180 mS. On this finite pad the component differences
are 1.44% with one panel, 2.20% with eight and 2.87% with 32 as the
mesh resolves more edge charge. The 3% band tests the dominant bulk
current on this fixture. The independent finite-plate calculation below
checks the smaller mutual terms and uses lateral open boundaries.

**Independent lossy comparison.** Two aligned, 2 × 2 µm zero-thickness
square plates sit at z = 2 and 0 µm in a background of εr = 3.9. Below
them is a 1 µm slab (εr = 6, σ = 0.12 S/m) grounded at z = −1 µm.
Drive each conductor at 1 V in turn with its neighbour and the infinite
plane grounded. The finite-plate reference sums the slab's image series
and integrates every rectangular source analytically. For reflection
coefficient K = (εtop − εslab*)/(εtop + εslab*), the first image has
coefficient K and vertical separation z + z′. Image m ≥ 1 then has
coefficient (K² − 1)K^(m−1) and separation z + z′ + 2m µm. The series
stops when the next coefficient magnitude falls below 1e-14. The reference
uses a separate NumPy solve. This geometry admits the series with exactly
the same open lateral boundary and PEC plane as the production solver.

Same 16 × 16 panels per conductor in both solves. The entries below
are Re Y + j Im Y in **µS**, in conductor order [top, bottom].

| GHz | Entry | Production | Image series |
| ---: | --- | ---: | ---: |
| 0.5 | top, top | 0.011616 + j1.160988 | 0.011616 + j1.160445 |
| 0.5 | top, bottom | 0.007831 − j0.211609 | 0.007831 − j0.211297 |
| 0.5 | bottom, bottom | 0.916950 + j1.907126 | 0.916281 + j1.905864 |
| 2 | top, top | 0.015048 + j4.619911 | 0.015049 + j4.617742 |
| 2 | top, bottom | 0.010031 − j0.862245 | 0.010031 − j0.860996 |
| 2 | bottom, bottom | 0.918426 + j7.617623 | 0.917757 + j7.612575 |

The largest same-mesh component error is 0.148% (mutual susceptance).
The test allows 0.3% per real or imaginary component, including row sums
to ground, for the near/far panel approximation. Reciprocity holds within
`rel 1e-12`. At 0.5 GHz a 1 V peak top-plate drive dissipates 5.81 nW
(½ Re Y₁₁). Finite-mesh error is larger than the fill error. Doubling the
reference subdivisions from 16 to 32 moves mutual susceptance by about
2.1%. The same-mesh tolerance measures agreement between implementations.

Reproduce the reference and its refinement sequence with
`OPENBLAS_NUM_THREADS=1 uv run --script examples/em/layered_capacitance/image_reference.py`.
The GDS/spec fixture is `test_shunt_matches_grounded_slab_image_series` in
`tests/test_mom_layered.py`. Its native release solve took 0.17 s for
both frequencies and 512 panels on the Linux builder. Geode-fem was
unavailable on this worker.

## Substrate eddy currents

Phase 3 of the layered-substrate epic
([#10060](https://github.com/2AMLogic/klayout-tools/issues/10060), parent
[#10057](https://github.com/2AMLogic/klayout-tools/issues/10057)): the
reaction of a conductive substrate to a current, reported as an additive
correction to the series impedance. The executable form is
`native/mom/src/layered/tests/eddy.rs` and
`native/mom/src/layered/tests/eddy_spectral.rs` (kernel),
`native/mom/src/layered/tests/eddy_mesh.rs` (mesh path) and
`tests/test_mom_layered_eddy.py` (`klt mom` path).

### Equations and provenance

The correction is magneto-quasistatic: displacement current and retardation
are dropped, the regime of an on-chip passive below self-resonance. A
horizontal current's field splits into a TE part and a TM part; the TM part
carries the current's charge (the shunt model of #10059) and integrates to
nothing around a closed loop. Per lateral wavenumber `k` the TE field is one
scalar `G` with

```text
d^2G/dz^2 - gamma_j^2 G = -delta(z - z')    in the source layer
G and dG/dz continuous at every interface   (mu = mu0 everywhere)
G = 0 on the ground plane
gamma_j = sqrt(k^2 + j omega mu0 sigma_j)
```

and the correction is `Int_0^inf G~(k) J0(k rho) dk`, with `G~` the field
of the stack (scaled by `2k`) less the primary `exp(-k |z - z'|)` that the
full-wave kernel already has. Besides the reflected waves that keeps what
the direct-through wave differs from the primary by: the screening of a
conductive layer between the two points, and the repeated bounces between
reflectors on both sides of them. This is the
vector-potential formulation of a coil over layered conductors (Dodd &
Deeds, "Analytical solutions and characteristics of coil probes in the
inspection of conducting plates and cylinders", IEEE Trans. Instrum. Meas.
IM-17(4), 1968) and the transmission-line analogy for stratified media
(Wait, *Electromagnetic Waves in Stratified Media*, Pergamon 1962), with
the magnetic boundary condition `G, dG/dz` continuous in place of the
electrostatic `G, eps~ dG/dz`. The reflection recursion is the phase 1
one with `gamma_j` in every layer's exponentials and the local reflection
`(g[a-1] - g[a]) / (g[a-1] + g[a])`; for one conductive half-space it
reduces to `R(k) = (k - g) / (k + g)`. Literature only; no ASITIC source or
derivative was consulted.

The mutual correction of two axial mesh cells of the full-wave solve is
`j omega mu0 / (4 pi)` times `(û · v̂) ∫∫ G(ρ(s, t)) ds dt`. Here `û` and
`v̂` are the unit directions of the cells, and `s` and `t` measure length
along them. The kernel is the static Neumann kernel of `fullwave.rs` with
`exp(-kL)` replaced by the correction's spectrum. The fill integrates over
both cells ([#11944](https://github.com/2AMLogic/klayout-tools/issues/11944)).
The kernel varies on the image distance `L` of the two heights, which can be
far shorter than a cell. Cells no longer than a fifth of the distance
between them take two Gauss points each. Longer ones are integrated after
the substitution `s = s0 + L sinh(tau)` about the closest approach, one
integral over the axial separation for parallel cells and two nested ones
for inclined cells. An integrated kernel is tabulated once per height pair
and frequency, on eight Chebyshev nodes per 0.75 of `asinh(rho / L)`. The
kernel is integrated by 16-point Gauss-Legendre on
one flat panel below the lowest spectral transition, log-spaced panels
(`ln k` = 1/2) across the layer and skin-depth transitions, then linear
panels no longer than two decay lengths `1/L_min` and a half-period of
`J0(k rho)`, out to `k = 30 / L_min`. Behind a screening layer `L_min` can
be as short as the height difference of the two points.

### Closed-form limits

| Check | Result | Tolerance |
| --- | --- | --- |
| Every conductivity zero, no ground plane | correction exactly 0, same- and cross-layer, 1 MHz to 100 GHz | exact |
| Every conductivity zero, ground plane | `G = -1 / sqrt(rho^2 + L^2)`, the image current, same- and cross-layer | 1e-10 on the default and the refined grid; closed form exact |
| Plain linear solve of the interface conditions | the kernel's spectrum on six stacks (substrate, ground plane, cut dielectric, a conductive layer between two conductor levels, two cavities), every pair of lossless layers | 1e-9 |
| Magnetically uniform oxide entered as one dielectric layer or two | the same kernel, and the same mutual between bars on two levels (mesh path) | 1e-8 |
| Reciprocity and refinement across the six stacks | `G(z, z') = G(z', z)`; default grid against refined | 1e-9 and 1e-8 |
| Perfect conductor between the two points | the correction cancels the primary, `G = -1 / abs(r - r')` | 1e-4 |
| Ground plane and a perfect conductor above (cavity) | the two-plane image series | 1e-4 |
| One half-space, `sigma` 1 to 1e12 S/m | monotone from 0 to the image, `Re G < 0`, `Im G < 0` | at 1e15 S/m within 1e-4 of the image |
| Two identical conductive layers | equal one merged layer | 1e-9 |
| Circular filament loop, Dodd & Deeds integral | `dR = w^2 mu0^2 sigma pi a^3 C / 4`, `C = Int J1(x)^2 exp(-2 h x / a) / x^2 dx`, a pure resistance | 1e-3 for `sigma` 1 and 3 S/m at 1 and 4 MHz (a = 50 um, h = 0.5 um); reactance below 1e-3 of it |
| `C` at `h = 0` (Weber-Schafheitlin) | `4 / (3 pi)` | 1e-4 |
| Perfect conductor under the loop | pure inductance shift | resistance below 1e-3 of it |
| 3 um epi over a bulk, low frequency | bulk response of the bulk-only stack plus the epi layer's first-order sheet response | 1e-3 for (epi, bulk) = (1e4, 1e2), (1e2, 1e4), (1e3, 1e3), (300, 300) S/m at 1 MHz |
| Quadrature refinement (every panel halved, integral to 36 lengths) | default grid against refined | 1e-9 over 10 MHz to 100 GHz, `rho` 0 to 5000 um, same and cross layer |
| Bar over a lossless plane (mesh path) | parallel-filament `M(l, 2h)` at 1, 10, 20 and 40 cells | 1e-6 |
| Cells up to 120 times the image distance (mesh path) | self and offset mutual by the Neumann filament formula, 7.5 to 240 um cells over a lossless plane | 1e-6 |
| Long cells over the 1e4 S/m wafer (mesh path), image 8 um away | 30 and 60 um cells against a Simpson quadrature of the kernel along the bar, 17 and 37 GHz | 1e-4 (resistance 1e-3) |
| Cell-pair integral, parallel, inclined and crossing | a fine two-dimensional grid of the image kernel | 1e-4 |
| Tabulated kernel | the integrated kernel between the nodes, `rho` 0 to 700 um | 1e-5 |
| Square loop over 1e4 S/m (mesh path) | `dR > 0`, `dX < 0`; `dR(2 MHz) / dR(1 MHz)` | 4 within 0.05 |
| Same loop, 100 against 300 S/m | loop loss linear in `sigma` | 1 % |
| Same loop over a lossless plane | zero resistance exactly | exact |

Two facts worth knowing when reading a result. A single straight bar's own
entry is *not* linear in `sigma` at low frequency: it keeps the `k -> 0`
part of the spectrum, which scales as `sqrt(sigma)` and cancels only around
a closed loop (opposite sides carry antiparallel currents). And a half-space
is 0.7 % below its own linear law at 1e4 S/m and 1 MHz for the 50 um loop:
the `f^2 sigma` law is a low-frequency limit, good once `sqrt(w mu0 sigma)`
times the loop radius is well under 1.

On the `klt mom` path (`tests/test_mom_layered_eddy.py`): a spec without
dielectric layers carries no `substrate_impedance_*` keys; with a lossless
grounded stack the correction is a pure image (zero real part, every
self and parallel mutual negative, perpendicular bars exactly zero, the
loop inductance reduced) and matches the parallel-filament formula to 1e-6
for the self and a 98 um lateral mutual; over a 0.01 ohm cm wafer the
loop's loss grows by 4 within 5 % from 1 to 2 MHz; a vertical bar and a
bar inside a conductive layer are refused with the condition named.

### The independent solver comparison

The independent oracle is geode-fem `5ef7b05c` (0.10.0), a first-order
Nédélec edge-element FEM for the full-wave curl-curl equation with
`exp(+jωt)`. It uses a structured, geometrically graded tetrahedral mesh
and a COCG solve with AMS preconditioning to a relative residual of 1e-10.
The driver in `examples/em/substrate_eddy/geode_driver/` runs in a
scratch clone of geode-fem. The geometry, material stack, frequencies
and loop current match the MoM fixture. The mesh and field solve are
independent of the MoM cells, spectral Green's function and Sommerfeld
quadrature. `examples/em/substrate_eddy/results.json` records the solver
revision, parameters, mesh sizes, residuals, iterations and impedances.

**Fixture.** A square loop of four 2 x 2 um bars, 100 um outside. The
3 um epi (er 3.9) sits on the wafer surface. The bar bottoms are 2 um
above the epi, 5 um above the wafer surface. The 750 um 0.01 ohm cm
(1e4 S/m, er 11.9) wafer has a perfect ground plane at its back, with
er 3.9 above the loop, at
1 GHz and 10 GHz. `klt mom` carries a box's current between the centres of
its end faces, so each box here ends at the corner-square centres (1 and
99 um) and the four 98 um centrelines close. The mesh-path checks above use
abutting boxes, whose centrelines stop sqrt(2) um apart at each corner;
they are not this excitation. Adjacent closed-path boxes overlap, so
`compare.py` solves each pair of opposite sides separately and adds the two
signed sums (perpendicular currents do not couple in the correction), on a
0.25 um axial mesh. The correction integrates each pair of cells
([#11944](https://github.com/2AMLogic/klayout-tools/issues/11944)), so the
mesh does not matter: the 5 um default and the 1 um mesh are within 1e-7
of it. `compare.py` refuses to run a path whose ends do not meet. The FEM
prescribes the same
1 A loop current as a divergence-free volumetric impressed current in the
bars (lossless background, the reading the kernel gives its endpoints),
turning at the same corner-square centres, and takes its reaction with the
field it produces, `Z = Int J . E dV / I^2`, in a PEC box whose floor is the
ground plane at the wafer's back. The first cut of the driver fed the
corners a current with `div J != 0`; the deposited charge's curl-free field
scales as `1/w^2` and buried the inductive reaction by five orders of
magnitude, so the corners now route the current exactly (the driver's module
docs). Each side is compared as conductivity on minus off. The sigma-off
value is not zero on either side: on `klt mom` it is the image of the loop
in the ground plane at the back of the wafer, `-j3.34e-5` and `-j3.34e-4` ohm.
The subtraction removes it the same way from both.

**Mesh and box.** The four coarse boxes use the same cells in their shared
volume, with 2 µm initial lateral and depth steps; each larger one lands
its walls on grid planes of the smaller ones. The two fine runs keep the
496 µm box and start at 1.5 µm and then 1 µm in both directions. The growth
ratios are 2 laterally and above the loop and 1.9 into the wafer. The
nominal maximum steps are 64 µm and 80 µm, respectively. Every run uses the
same 750 µm wafer and constrains all tangential edges on the six PEC faces.

| Run | Lateral half-width, µm | Ceiling, µm | Initial step, µm | Interior dofs |
| --- | ---: | ---: | ---: | ---: |
| `box_304_coarse` | 304 | 261 | 2 | 141,371 |
| `box_368_coarse` | 368 | 325 | 2 | 168,748 |
| `box_496_coarse` | 496 | 389 | 2 | 225,381 |
| `box_496_fine` | 496 | 389 | 1.5 | 311,936 |
| `box_624_coarse` | 624 | 517 | 2 | 302,055 |
| `box_496_finer` | 496 | 389 | 1 | 331,698 |

`examples/em/substrate_eddy/mesh_axes.json` records every run's grid axes
from the driver's `--mesh-only` report. The 624 µm box adds two 64 µm
cells per side and two above the ceiling and changes no cell inside the
496 µm box. The 1 µm mesh does not refine every cell of the 1.5 µm mesh:
the initial step only starts the geometric sequences outside the loop, in
the upper wafer and in the epi. It takes the first lateral cell outside the
bars and the first cell above them from 1.5 to 1 µm (then 3 → 2, 6 → 4,
12 → 8, 24 → 16 and 48 → 32 µm), the epi from two 1.5 µm cells to three
1 µm cells and the wafer's first seven cells by 1.56× (1.43 → 0.92 µm
at the surface). The loop interior keeps its six cells per half-axis (0.76
to 24.4 µm), the bar its one 2 µm cell across and two 1 µm cells through
its thickness, the gap above the epi its two 1 µm cells and the far field
its 64 µm cells; the last cell before the side walls and the ceiling grows
from 31.5 to 63 µm. A change between the two meshes measures the error of
those refined cells only.

All 24 solves reached a relative residual of 1e-10 or better. The driver
also records the reaction from the Whitney moments as an independent
check on the reaction extracted from the assembled system.

**Result.** The loop impedance change is conductivity on minus off.
`dR` is the added series resistance and `d(ωL)` is the change in
reactance. A negative reactance change means the eddy currents reduce the
loop flux.

| Run | GHz | FEM `dR`, Ω | MoM `dR`, Ω | FEM `d(ωL)`, Ω | MoM `d(ωL)`, Ω |
| --- | ---: | ---: | ---: | ---: | ---: |
| `box_304_coarse` | 1 | 0.019683 | 0.020661 | -0.003112 | -0.004926 |
| `box_304_coarse` | 10 | 1.038770 | 1.038178 | -0.676736 | -0.702775 |
| `box_368_coarse` | 1 | 0.020297 | 0.020661 | -0.003748 | -0.004926 |
| `box_368_coarse` | 10 | 1.039824 | 1.038178 | -0.687942 | -0.702775 |
| `box_496_coarse` | 1 | 0.020657 | 0.020661 | -0.004432 | -0.004926 |
| `box_496_coarse` | 10 | 1.040244 | 1.038178 | -0.696035 | -0.702775 |
| `box_496_fine` | 1 | 0.020631 | 0.020661 | -0.004429 | -0.004926 |
| `box_496_fine` | 10 | 1.039446 | 1.038178 | -0.695095 | -0.702775 |
| `box_624_coarse` | 1 | 0.020739 | 0.020661 | -0.004719 | -0.004926 |
| `box_624_coarse` | 10 | 1.040410 | 1.038178 | -0.699264 | -0.702775 |
| `box_496_finer` | 1 | 0.020633 | 0.020661 | -0.004432 | -0.004926 |
| `box_496_finer` | 10 | 1.038595 | 1.038178 | -0.695257 | -0.702775 |
| `box_496_vacuum_wafer` | 1 | 0.020657 | 0.020661 | -0.004432 | -0.004926 |
| `box_496_vacuum_wafer` | 10 | 1.039847 | 1.038178 | -0.694928 | -0.702775 |

The MoM columns are the 0.25 µm segment size. `box_496_vacuum_wafer` is
`box_496_coarse` with the wafer's relative permittivity at 1; it enters no
estimate and is read below.

**Error and tolerance.** Three refinement sweeps estimate the error of each
frequency and impedance component: the PEC box (four coarse boxes), the
mesh (three meshes in the 496 µm box) and the `klt mom` segment size (5, 1,
0.5 and 0.25 µm). The `klt mom` reference is its 0.25 µm result. The FEM
reference is the largest box plus the mesh change of the 496 µm box from its
2 µm mesh to its 1 µm mesh, so that the box and the mesh are refined
independently and their corrections add. Each term of the estimate is the
last step of its sweep, in absolute value: for a sweep whose steps shrink by
at least half, the remaining error is below its last step. Each tolerance is
smaller than the corresponding conductivity correction.

The rule of #11547 took the 368 → 496 µm box step and the 2 → 1.5 µm mesh
step against the 496 µm box at 1.5 µm, and had no `klt mom` term. This rule
moves each sweep forward one step, adds that term and moves the reference to
the largest box. It applies to all four components.

| GHz | Component | Box change, Ω | Mesh change, Ω | `klt mom` change, Ω | FEM reference, Ω | FEM − MoM, Ω | FEM estimate, Ω | Estimate, Ω | Exceeds estimate |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | `dR` | +0.000082 | +0.000003 | +1.3e-13 | 0.020715 | +0.000054 | 0.000084 | 0.000084 | No |
| 1 | `d(ωL)` | -0.000287 | -0.000003 | +4.5e-14 | -0.004719 | +0.000207 | 0.000290 | 0.000290 | No |
| 10 | `dR` | +0.000167 | -0.000851 | -6.7e-12 | 1.038762 | +0.000584 | 0.001017 | 0.001017 | No |
| 10 | `d(ωL)` | -0.003229 | -0.000162 | -1.1e-11 | -0.698486 | +0.004289 | 0.003391 | 0.003391 | Yes |

The FEM estimate leaves out the `klt mom` term. Every signed step of the
sweeps, in mΩ:

| GHz | Component | Box 304 → 368 | 368 → 496 | 496 → 624 | Mesh 2 → 1.5 | 1.5 → 1 | `klt mom` 5 → 1 | 1 → 0.5 | 0.5 → 0.25 |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | `dR` | +0.614 | +0.360 | +0.082 | -0.026 | +0.003 | -0.0000 | +0.0000 | +0.0000 |
| 1 | `d(ωL)` | -0.636 | -0.684 | -0.287 | +0.004 | -0.003 | +0.0000 | +0.0000 | +0.0000 |
| 10 | `dR` | +1.055 | +0.419 | +0.167 | -0.797 | -0.851 | -0.0001 | +0.0000 | -0.0000 |
| 10 | `d(ωL)` | -11.206 | -8.093 | -3.229 | +0.940 | -0.162 | +0.0000 | -0.0000 | -0.0000 |

At 1 GHz the last step of every sweep is its smallest, and both
differences are within their estimates. At 10 GHz the resistance, the
component #11565 opened on, is now within its estimate too: 0.58 mΩ
against 1.02 mΩ, all of it from the FEM terms. Two facts qualify
that. The 10 GHz mesh sweep of
`dR` has not settled: its two steps are -0.80 and -0.85 mΩ, so the estimate
is one unsettled step, and in the 496 µm box the 1 µm mesh is 0.42 mΩ from
`klt mom` where the 2 µm mesh was 2.07 mΩ from it. The FEM approaches
`klt mom` with each mesh refinement; the sweep does not say where it stops.
And the 10 GHz reactance now exceeds its estimate, 4.29 mΩ against 3.39 mΩ
(0.6 % of the correction). Under the earlier rule it was within it, 7.69
against 9.03 mΩ: the difference fell by less than the box step, which is
now 496 → 624 µm instead of 368 → 496 µm. Its box steps shrink by 0.72 and
then 0.40, above the one half the last-step rule supposes, so that sweep
has not settled either. A 752 µm box and a 0.75 µm mesh in the 496 µm box
are the next steps.

**What was checked before attributing the rest to the kernel.**

- *`klt mom` discretization.* Each pair of cells is integrated
  ([#11944](https://github.com/2AMLogic/klayout-tools/issues/11944)), so the
  segment sweep has nothing left to converge: no step from 5 to 0.25 µm
  exceeds 0.0001 mΩ. When the kernel was sampled at the cell centres the
  10 GHz `dR` steps were -0.470, -0.015 and -0.004 mΩ.
- *Corner routing.* The FEM current crosses the inner triangle of each
  corner square, from the middle of the face it enters to the middle of the
  face it leaves, where the `klt mom` centrelines meet at the corner-square
  centre. The loop it encloses is 2 µm² smaller out of 9604 µm². Scaling the
  `klt mom` loop laterally by `sqrt(1 - 2 / 98²)` at the same height changes
  its 10 GHz `dR` by −0.247 mΩ and `d(ωL)` by +0.224 mΩ (1 GHz `dR` by
  −0.006 mΩ). Substituting the scaled MoM loop widens the 10 GHz FEM − MoM
  resistance gap from +0.584 to +0.831 mΩ. The original +1.247 mΩ gap
  was about five times the size of the shift. The current +0.584 mΩ gap
  is 2.36 times its size.
- *Bar cross-section.* The FEM carries current through a 2 × 2 µm
  cross-section. The MoM correction integrates along the bar centreline at +6 µm. The
  vertical round trip to the conducting wafer surface at 0 µm is 12 µm.
  With conductivity off, the image path to the ground plane at −750 µm and
  back is 1,512 µm. These lengths exceed the bar dimensions, but the
  cross-section effect remains unmeasured. An FEM run with
  `--bar-width-um 1 --bar-thickness-um 1` would probe it while also
  changing the mesh next to the bars.
- *Full wave against magneto-quasistatic.* The correction drops the
  displacement current and retardation; at 10 GHz the wafer's displacement
  current is `ωε / σ = 6.6e-4` of its conduction current and the retardation
  phase across a skin depth (50 µm) is 0.04 rad, but the FEM also carries
  the loop's TM (charge) field, which the correction leaves out as the part
  that integrates to nothing around a closed loop.
  `box_496_vacuum_wafer` puts the wafer's relative permittivity at 1 with
  the same conductivity: at 10 GHz that lowers the FEM `dR` by 0.40 mΩ
  (1.039847 against 1.040244 Ω) and raises `d(ωL)` by 1.11 mΩ; at 1 GHz
  nothing moves to a micro-ohm. The correction has the wafer's permittivity
  nowhere in it, so this is a full-wave effect the FEM carries and the
  correction does not, of the sign of the remaining 10 GHz `dR` gap and of
  its size. The run does not separate the polarization current from the TM
  coupling; a driver option that drops the displacement current would.

`tests/test_mom_layered_eddy.py` pins the recorded MoM values and checks
which differences exceed the estimates. Replay against the recorded FEM
runs with `uv run --group mom python examples/em/substrate_eddy/compare.py`.
Use `--fem --geode-fem-dir <checkout> --out replay.json` to regenerate the
FEM runs from the recorded solver revision; concurrent replays write
separate outputs, and `--adopt <output>` takes their FEM runs into the
file being written.

## Two-port winding result

The two-port winding model of
[#10061](https://github.com/2AMLogic/klayout-tools/issues/10061)
(`native/mom/src/two_port.rs`; `docs/cli/mom.md`'s "Two-port winding
result") combines three results validated above — the sweep's retarded
series impedance, the substrate eddy-current correction and the layered
shunt admittance — with the winding's DC resistance into a pi network at
its two terminals. The combination is checked against closed-form limits
first, then compared with an independent full-wave FEM below. The two differ
by more than their numerical error.

### The model

With `Zs = R_dc + Z_fw + Z_sub` between the terminals and half the shunt
admittance `Y` at each terminal, the pi network's ABCD matrix gives
`Z = B / D = Zs / (1 + Zs Y / 2)` for the driving-point impedance with port
2 grounded, and `port_q = Im Z / Re Z`. The self-resonant frequency is the
first crossing of `Im Z` from positive to non-positive between consecutive
samples; the Q peak is the largest interior sample of `port_q`.

### Closed-form limits (`native/mom/src/two_port/tests/`)

- **Low-frequency series element.** On the validation U at 1 kHz over a
  lossless half-space, the series branch is the PEEC leg-by-leg `R_dc` (to
  1e-9) plus the sweep's own matrix, exactly; `Z` is that branch to within
  the shunt's `R_dc C / (2 L)` relative reactance change (1.2e-5 on this
  fixture, asserted at 1e-4), and `port_q` is `omega L / R_dc` to 1e-4.
- **Reciprocal, symmetric and passive.** `S12 == S21` to 1e-12; with equal
  reference impedances `S11 == S22`; no eigenvalue of `I - SᴴS` below
  -1e-12, on a lossless stack and on the `1e4 S/m` wafer. Asymmetric
  reference impedances change the S-parameters and not `Z`.
- **A lossless substrate adds no loss.** Over a ground plane alone the
  substrate term is a pure image (exactly zero resistance, negative
  reactance), the shunt conductance is exactly zero, and the series
  resistance is `R_dc` plus the retarded kernel's own radiation resistance
  and nothing else.
- **The summary never extrapolates** (synthetic sweeps): the largest
  interior `port_q` maximum and the first `Im Z` sign change are reported
  with their brackets; a monotone, flat, two-point or never-inductive sweep
  reports `null` for what it does not bracket.

### A spiral over a conductive wafer

Fixture (`examples/em/spiral_two_port/`): the two-turn benchmark spiral of
`tests/helpers/mom_winding_fixtures.py` (660 um of 2 x 2 um path,
5.714e7 S/m), drawn as boxes at z = 3..5 um in a 5 um oxide (er = 3.9) over
the `substrate_eddy` wafer (750 um, `1e4 S/m`, er = 11.9, ground plane at
its back); terminal ports at 50 ohm. Both presets use 20 µm panels and the
same 12 log-spaced frequencies from 1 to 100 GHz. `coarse` uses 60 µm cells
(12), and `fine` uses 30 µm cells (24). Both presets limit the cost of
integrating the lossy stack's kernels per cell or panel pair and per
frequency.

| preset | Series L at 1 GHz | Q peak | at | bracketed by | SRF | bracketed by |
| --- | --- | --- | --- | --- | --- | --- |
| coarse (60 µm cells) | 0.588 nH | 5.36 | 8.11 GHz | 5.34, 12.33 GHz | 35.79 GHz | 28.48, 43.29 GHz |
| fine (30 µm cells) | 0.602 nH | 5.49 | 8.11 GHz | 5.34, 12.33 GHz | 36.14 GHz | 28.48, 43.29 GHz |

The inductance in the table is `Im Zs / (2πf)` and includes the substrate
correction. The exact same-run integral from
[#11726](https://github.com/2AMLogic/klayout-tools/issues/11726) removed the
large thin-wire self-term error at both meshes. The inter-turn mutual
still depends on the axial mesh. The substrate eddy correction does not,
since [#11944](https://github.com/2AMLogic/klayout-tools/issues/11944)
integrates it over each pair of cells. The shared
frequency grid isolates the effect of axial refinement on the sampled Q
peak and interpolated SRF. Establishing convergence of the two-port
response requires mesh refinement and denser sampling around the peak and
crossing.

Through `klt mom`, `tests/test_mom_winding_two_port.py` asserts on this
fixture that every S-parameter is finite, `S12 == S21` and `I - SᴴS` is
positive semidefinite (tolerance -1e-12); that the series branch is
`R_dc + Z_sub.re + Z_fw.re` exactly and `Z` is `B / D` of the reported
parts; that the Q peak is an interior sample above every other and its two
neighbours; that the first `Im Z` crossing lies between consecutive
samples with every earlier sample inductive; and, over a lossless ground
plane, that the substrate adds no loss. The test also checks the coarse
example's recorded 1 GHz series impedance against a live solve at the
same settings. The Rust suite runs the same shape checks
on the axis-aligned U (30 um cells, 8 um panels, 6 points over 1..300 GHz):
a spiral's cell separations are all distinct, so its eddy kernel is too
slow for the debug Rust suite.

### The independent solver comparison of the two-port result

`examples/em/spiral_two_port/compare.py` solves the fixture with `klt mom`
and with [geode-fem](https://github.com/rjwalters/geode-fem) at revision
`5ef7b05cf5139813aefa822c802340ef565c4f6f` (0.10.0): a full-wave 3-D
edge-element (Nedelec) driven solve that uses none of `klt mom`'s kernels
and no pi network. Every frequency sample of both solvers, the error terms
and the differences are in `comparison.json` in the same directory, and
`tests/test_mom_winding_two_port_comparison.py` replays that record without
a FEM solver.

Two stacks are compared:

- **`grounded_oxide`**: the winding over a perfect ground plane at `z = 0`,
  er = 3.9 everywhere above it. Both solvers represent the return path, so
  this is the closest match.
- **`wafer`**: the fixture of the table above. The FEM's ports need a return
  conductor that `klt mom` does not have: a perfectly conducting strap on the
  wafer surface joining the two port feet.

**Matched inputs**

| Input | Both solvers |
| --- | --- |
| Geometry | The fixture's boxes: 660 um of 2 x 2 um path at z = 3..5 um |
| Materials | er = 3.9 above z = 0; wafer 750 um, er = 11.9, `1e4 S/m`, perfect ground at its back (both read from `driver.STACKUP`) |
| Reference planes | The winding's two end faces (FEM: a sheet from z = 0 up to each terminal) |
| Driven port | Port 1 at (-30, -30) µm, the lexicographically smaller terminal. The FEM drives its 50 ohm lumped port sheet. |
| Termination | Port 2 at (0, 0) µm grounded. In the FEM its sheet is a perfect conductor. |
| Conductor loss | `5.714e7 S/m` DC resistance per length, no frequency dependence in the material (FEM: a surface resistance of 35 mohm/sq on the conductor walls, the same value for a uniform current) |
| Frequencies | One rule places both solvers' samples: 11 frequencies from 1 to 60 GHz, refined until the Q-peak neighbours are within 12 % and the SRF bracket within 2 % |
| Extraction | One function: Q = Im Z / Re Z, its peak from a parabola in `ln f`; the SRF from `Im(1/Z)` across the first `Im Z` sign change |

The FEM meshes the conductor as a cavity and records the input impedance at
the driven sheet. Each run stores its driven terminal coordinates in
`port1_um`. The replay checks these coordinates before combining runs.

**What cannot be matched.** `spiral_unmatched.py` estimates each from a
Neumann filament sum or a 2-D (TEM) solution of the cross-section, neither of
which uses either solver.

| Quantity | Ground plane | Wafer | Effect |
| --- | ---: | ---: | --- |
| Port sheets and, over the wafer, the return strap: conductors `klt mom` lacks | +1.8 pH | +33 pH | Raises the FEM's `L`; the SRF falls by about half the relative change |
| Thin equal-area wire against the square section, `L` | 8.9 pH | 5.9 pH | Raises `klt mom`'s `L` by this much |
| Current distribution round the section. `klt mom` holds `R_dc`; the FEM solves where the current flows, which crowds it toward the ground plane and the corners once `wL` passes `R` | loss x 1.29 | loss x 1.23 | Lowers the FEM's Q by up to this factor on the conductor's share of `Re Z` |
| Strap width, 2 um to 6 um (FEM) | — | Q -0.017, Q-peak +0.18 GHz, SRF +0.22 GHz, `L` -9.4 pH | Measured on the medium mesh |
| Perfectly conducting box in place of open space | in the estimate | in the estimate | The box sweep below |

Skin depth inside the conductor is modelled by neither.

**Reproduction.**

```bash
# Replay the record (no solver).
uv run python examples/em/spiral_two_port/compare.py
# klt mom.
uv run --extra dev --group mom python \
    examples/em/spiral_two_port/compare.py --mom
# FEM (a geode-fem clone and a Rust toolchain).
uv run --extra dev --with gmsh==5.0.0 --with numpy --with scipy --with mkl \
    python examples/em/spiral_two_port/compare.py --fem \
    --geode-fem-dir ~/GitHub/geode-fem
```

The FEM runs used gmsh 5.0.0, numpy 2.5.5, scipy 1.18.1 and MKL 2026.3.
geode-fem assembled the system and MKL PARDISO factorised it at each
frequency. On both medium meshes, geode-fem's own direct solve at 30 GHz
agreed with the PARDISO impedance to within 9e-12 relative.
The recorded `klt mom` samples include the substrate integration change of
[#11969](https://github.com/2AMLogic/klayout-tools/pull/11969). Each run
stores the source fingerprint of its `klt_mom_native` build. The replay
refuses a record that mixes builds, and saving a run from another build drops
the earlier ones.

Each run of either solver also records `inputs`: the stackup, with its
materials and return ground, and the winding's footprint. The replay refuses a
run whose inputs differ from the fixture's, and, because the FEM always grounds
its box floor, a stackup that declares no ground plane there. The wafer
recomposition takes `R_dc` from the same stackup's winding. The `inputs` of
runs solved before they were recorded were written from the unchanged fixture,
without re-solving. The two `shunt_only` runs are the exception: they were
carried over from the build before that change, which only touches the
substrate eddy correction a `shunt_only` solve never runs
(`reused_from_fingerprint`). The new build's direct 2.5 µm solve gives the
same shunt admittance at 9 GHz, and no recomputed shunt value changed.

The FEM samples predate the mesh generator reading its materials from the
stackup. All 13 meshes were byte-identical before and after that change, so
their `mesh_sha256` was updated without re-solving.

**Results.** "Estimate" is the sum of the numerical error terms below, and it
is the tolerance: a larger difference is a finding. The last two columns are
a diagnostic, not the shipped model: `klt mom`'s own `Zs` and `Y` spread
along the path as a transmission line shorted at port 2, without and with
`R_dc` scaled by the loss factor above.

| Stack | Quantity | FEM | `klt mom` | FEM - `klt mom` | Estimate | Exceeds | Line | Line, loss factor |
| --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| Ground plane | Q peak | 10.6 | 11.38 | -0.784 (-7.4 %) | 0.519 | **yes** | 13.15 | 10.23 |
| Ground plane | Q-peak frequency, GHz | 32.95 | 30.26 | +2.69 (+8.2 %) | 1.47 | **yes** | 34.03 | 34.14 |
| Ground plane | SRF, GHz | 57.88 | 53.01 | +4.86 (+8.4 %) | 0.284 | **yes** | 58.78 | 58.77 |
| Ground plane | `Im Z / w` at 1 GHz, nH | 0.2585 | 0.2596 | -0.0011 (-0.4 %) | 0.00191 | no | 0.2597 | 0.2596 |
| Wafer | Q peak | 5.498 | 5.655 | -0.157 (-2.9 %) | 0.0338 | **yes** | 5.821 | 5.263 |
| Wafer | Q-peak frequency, GHz | 9.44 | 9.863 | -0.423 (-4.5 %) | 0.0988 | **yes** | 10.58 | 11.67 |
| Wafer | SRF, GHz | 40.35 | 37.06 | +3.3 (+8.2 %) | 0.385 | **yes** | 41.52 | 41.49 |
| Wafer | `Im Z / w` at 1 GHz, nH | 0.6343 | 0.6046 | +0.0297 (+4.7 %) | 0.00221 | **yes** | 0.6045 | 0.6044 |

**Error estimates.** FEM: the three finest meshes, summed as the geometric
series their last two steps start when those shrink (the whole correction is
the error; otherwise the finest value with its last step); the change from
the 300 um to the 450 um box; and the sampling term. `klt mom`: the step in cell size (7.5 to 3.75 um), in
panel size (5 to 2.5 um), for the wafer in the substrate correction's cell
size (30 to 15 um, both interpolated from the same 8 frequencies) and in what
interpolating from those frequencies is worth, and the sampling term. The sampling term of a reference is
its change when every run it combines is read from wider-spaced samples (the
Q peak from the next samples out, the SRF by linear interpolation), so it
passes through the extrapolation and the box or panel correction.

| Stack | Quantity | FEM mesh | FEM box | FEM sampling | mom segment | mom panel | mom substrate | mom interpolation | mom sampling |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Ground plane | Q peak | 0.47 | 0.0062 | 0.013 | 0.0036 | 0.014 | — | — | 0.013 |
| Ground plane | Q-peak frequency, GHz | 0.74 | 0.023 | 0.38 | 0.0079 | 0.033 | — | — | 0.28 |
| Ground plane | SRF, GHz | 0.18 | 0.022 | 0.00036 | 0.015 | 0.066 | — | — | 0.0021 |
| Ground plane | `Im Z / w` at 1 GHz, nH | 0.0017 | 4.3e-05 | 0 | 0.00016 | 4.9e-07 | — | — | 0 |
| Wafer | Q peak | 0.023 | 0.0051 | 0.0014 | 0.0014 | 0.0012 | 1.2e-06 | 0.0016 | 3.6e-06 |
| Wafer | Q-peak frequency, GHz | 0.033 | 0.006 | 0.016 | 0.00041 | 0.0052 | 1.1e-06 | 0.029 | 0.0083 |
| Wafer | SRF, GHz | 0.31 | 0.015 | 0.00089 | 0.0055 | 0.049 | 1.2e-06 | 1.1e-05 | 0.00041 |
| Wafer | `Im Z / w` at 1 GHz, nH | 0.0018 | 0.00027 | 0 | 0.00016 | 5e-07 | 5.6e-10 | 0 | 0 |

Over the wafer the substrate correction costs most of a minute per
frequency, so it is solved at 12 (30 um cells) or 8 (15 um) anchor
frequencies and interpolated, and the model is recomposed from `klt mom`'s
own reported parts at each sample. Each composed run records the digests of
its anchors so that replay detects stale samples.

The two substrate error terms are derived from the `fine` run in replay, with
direct solves on the 30 um mesh at 21 frequencies, among them all 8 of the
15 um anchors'. The mesh term (`substrate_step`) takes the correction from the
30 um mesh interpolated from those 8, so only the mesh differs. The
interpolation term (`dense_anchors`) adds the change from interpolating the
substrate correction and the shunt conductance through all 21 instead. Against
the 13 other solves, interpolation from the 8 differs by at most 9.4e-4 of
`|Zs|` (at 2 GHz).

The wafer shunt conductance comes from the full solve at the preset mesh and
from `shunt_only` solves at 5 and 2.5 µm on the finer meshes. At 9 GHz those
two panel sizes give 5.253 and 5.227 µS. A direct two-port solve with 7.5 µm
cells and 2.5 µm panels gives `6.2025 + j34.9556` Ω at 9 GHz. The recomposed
`panel_fine` sample, which uses 15 µm cells for its substrate term, gives
`6.2025 + j34.9557` Ω, a 2e-7 relative difference in complex impedance. The record
includes the direct sample as `wafer/direct_panel_fine`.

**Sensitivities.** FEM mesh levels refine the cell on the conductor from 1.6
to 0.52 um; box half-width and ceiling run over 200, 300 and 450 um.
`klt mom`'s "preset" is the mesh of the table above (30 um cells, 20 um
panels) and "fine" is 3.75 um cells with 5 um panels.

| Stack | Run | Q peak | at, GHz | SRF, GHz | `L` at 1 GHz, nH |
| --- | --- | ---: | ---: | ---: | ---: |
| Ground plane | FEM `coarse` | 8.211 | 30.14 | 55.60 | 0.2329 |
| Ground plane | FEM `medium` | 9.136 | 31.39 | 56.87 | 0.2451 |
| Ground plane | FEM `fine` | 9.764 | 31.86 | 57.44 | 0.2538 |
| Ground plane | FEM `finer` | 10.121 | 32.19 | 57.68 | 0.2569 |
| Ground plane | FEM `box_small` | 9.146 | 31.41 | 56.88 | 0.2451 |
| Ground plane | FEM `box_large` | 9.142 | 31.42 | 56.89 | 0.2451 |
| Ground plane | `klt mom` `preset_mesh` | 10.526 | 28.22 | 49.37 | 0.2574 |
| Ground plane | `klt mom` `segment_step` | 11.372 | 30.22 | 52.93 | 0.2598 |
| Ground plane | `klt mom` `fine` | 11.368 | 30.23 | 52.95 | 0.2596 |
| Ground plane | `klt mom` `panel_fine` | 11.385 | 30.26 | 53.00 | 0.2598 |
| Wafer | FEM `coarse` | 5.146 | 9.31 | 37.66 | 0.5931 |
| Wafer | FEM `medium` | 5.311 | 9.37 | 39.10 | 0.6131 |
| Wafer | FEM `fine` | 5.436 | 9.41 | 39.74 | 0.6279 |
| Wafer | FEM `finer` | 5.480 | 9.45 | 40.06 | 0.6323 |
| Wafer | FEM `box_small` | 5.331 | 9.34 | 39.07 | 0.6117 |
| Wafer | FEM `box_large` | 5.306 | 9.37 | 39.08 | 0.6134 |
| Wafer | FEM `strap_wide` | 5.294 | 9.56 | 39.31 | 0.6036 |
| Wafer | `klt mom` `preset_mesh` | 5.558 | 9.59 | 34.29 | 0.6024 |
| Wafer | `klt mom` `segment_step` | 5.655 | 9.86 | 37.00 | 0.6047 |
| Wafer | `klt mom` `substrate_step` | 5.654 | 9.86 | 37.01 | 0.6046 |
| Wafer | `klt mom` `dense_anchors` | 5.655 | 9.89 | 37.01 | 0.6046 |
| Wafer | `klt mom` `fine` | 5.654 | 9.86 | 37.01 | 0.6046 |
| Wafer | `klt mom` `panel_fine` | 5.656 | 9.86 | 37.05 | 0.6047 |

**Findings.** A difference beyond the estimate is filed, not absorbed.

- **SRF: the lumped shunt
  ([#11946](https://github.com/2AMLogic/klayout-tools/issues/11946)).**
  The model's SRF is 8.4 % low over the ground plane and 8.2 % low over the
  wafer. Distributing the same `Zs` and `Y` along the path puts the line
  diagnostic 1.6 % and 2.9 % above the respective FEM values.
- **Q peak: two errors that partly cancel
  ([#12006](https://github.com/2AMLogic/klayout-tools/issues/12006)).** The
  shipped Q peak is 7.4 % high over the ground plane and 2.9 % high over the
  wafer. Both differences exceed the combined numerical estimates.
  Distributing the shunt alone raises Q to 13.15 and 5.82, respectively
  24 % and 5.9 % above the FEM. Applying the estimated conductor loss factors
  as well gives 10.23 and 5.26, both within 5 % of the FEM.
- **Q-peak frequency.** Over the ground plane `klt mom` is 8 % low, and the
  line diagnostic moves it toward the FEM. Over the wafer it is 4.5 % high,
  which neither diagnostic explains (both move it higher). Its cause is not
  isolated; it is recorded in #12006.
- **`L` at 1 GHz** agrees over the ground plane. Over the wafer the FEM is
  30 pH (4.7 %) higher: the port sheets and return strap (+33 pH) less the
  section (6 pH) account for all but 3 pH. That is a difference in what is
  modelled, not a solver finding.

**The preset mesh is not converged.** At the mesh of the table above the
adaptive sampling gives an SRF of 34.3 GHz over the wafer (the table's value
is interpolated across a 28 to 43 GHz bracket), against 37.0 GHz with
3.75 um cells and 5 um panels. Over the ground plane it gives 49.4 against
53.0 GHz, and a Q peak of 10.53 against 11.37. The 1 GHz `L` there is within
1 % (0.257 and 0.260 nH). The reference values here use meshes where these
effects are inside the listed steps.

## What is *not* validated here

- **Absolute accuracy of a general layout.** These are canonical fixtures
  with closed forms. Nothing here says what the solver does on a real
  extracted geometry with non-rectangular shapes — `klt mom` approximates
  every shape by its bounding box (see
  [`docs/cli/mom.md`](../cli/mom.md#scope-and-limitations)).
- **Cross-validation beyond the external-solver fixtures.** The full-wave
  sweep against NEC2++ ([#895](https://github.com/2AMLogic/klayout-tools/issues/895),
  [MoM cross-validation](mom-cross-validation.md)) and the spiral against
  PyPEEC ([#1886](https://github.com/2AMLogic/klayout-tools/issues/1886)) run
  in CI. The substrate loop test uses the recorded geode-fem values above.
  The other fixtures here use closed forms and in-repo implementations.
- **Geometry beyond bar boxes and series-path windings.** Multi-box
  conductors ([#1841](https://github.com/2AMLogic/klayout-tools/issues/1841))
  and connected, non-branching windings (#2728-#2730) are supported.
  Branching or coax-shield current distribution, curved polygons, and
  closed loops are rejected, not validated.
- **Winding terminals, ports and S-parameters.** A lone winding with
  terminal `ports` over a stackup reports the two-port winding result
  ("Two-port winding result" above): S-parameters, port Q, its peak and the
  SRF from a pi network at the terminals. That model is validated against
  closed-form limits, and against geode-fem on one spiral, where it does not
  agree within the numerical error: its SRF is low
  ([#11946](https://github.com/2AMLogic/klayout-tools/issues/11946)) and its
  Q ignores how the current spreads round the conductor
  ([#12006](https://github.com/2AMLogic/klayout-tools/issues/12006); "The
  independent solver comparison of the two-port result" above). It omits skin and
  proximity effect, a distributed path and any conductor beside the winding. A winding never reports `Z0`/`gamma`, and its sweep alone is
  series `Z` only. The series sweep needs cells that resolve the pitch
  between turns (#11726), carries the documented 5.5% thin-wire vs PEEC
  kernel offset, and applies with `k * length` well below 1.
- **Skin effect.** Frequency-dependent resistance/capacitance behavior
  remains out of scope.
- **Substrate eddy currents beyond one fixture.** The independent FEM
  comparison covers one square loop over a grounded 1e4 S/m wafer at 1 GHz
  and 10 GHz. The closed-form checks above cover additional limits.

## See also

- [`docs/cli/mom.md`](../cli/mom.md) — the command, its spec-file schema, and
  its JSON contract.
- [`em-field-sim-spike.md`](em-field-sim-spike.md) — the original E&M
  field-sim survey (#103) that ranked quasi-static capacitance extraction as
  a high-value use case and set the precedent for reporting a
  Richardson-extrapolated result against an analytic oracle.
- [`design-evidence-tiers.md`](../design-evidence-tiers.md) — where this kind
  of evidence sits on the repo's evidence ladder.
- `tests/test_mom_fullwave_validation.py` — the executable form of the
  "Full-wave frequency sweep" section above.
- [#893](https://github.com/2AMLogic/klayout-tools/issues/893) — delivered
  the full-wave frequency sweep (Phase 2a); [#894](https://github.com/2AMLogic/klayout-tools/issues/894)
  (port definition/de-embedding) and
  [#895](https://github.com/2AMLogic/klayout-tools/issues/895)
  (cross-validation against an external solver) are its delivered
  follow-ons.

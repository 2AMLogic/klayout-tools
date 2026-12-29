//! Series windings in the frequency sweep (issue #2730) and the exact
//! same-run kernel (#11726): the executable form of the winding rows of
//! `docs/design/mom-validation.md`'s "Full-wave frequency sweep" section.
//!
//! A child of `fullwave.rs`'s inline `mod tests` (the file-size ratchet caps
//! that file), sharing its `bar_conductor`/`wire_box` fixtures.

use num_complex::Complex64;

use super::{bar_conductor, port, wire_box};
use crate::contract::{BoxRequest, ConductorRequest};
use crate::fullwave::{
    build_mesh, collinear_pair_integral, impedance_matrix, solve_full_wave_sweep, C0_M_PER_S,
    MU0_H_PER_M,
};
use crate::geometry;

// --- series windings (issue #2730) ----------------------------------------

fn flat_box(x0: f64, y0: f64, x1: f64, y1: f64) -> BoxRequest {
    BoxRequest {
        x0_um: x0,
        y0_um: y0,
        x1_um: x1,
        y1_um: y1,
        z0_um: 0.0,
        z1_um: 2.0,
    }
}

/// Open U, 2 um legs (centrelines (0,100) -> (0,0) -> (120,0) -> (120,100)).
fn u_winding() -> ConductorRequest {
    ConductorRequest::from_boxes(
        "u".to_string(),
        vec![
            flat_box(-1.0, 1.0, 1.0, 100.0),
            flat_box(-1.0, -1.0, 121.0, 1.0),
            flat_box(119.0, 1.0, 121.0, 100.0),
        ],
        Some(5.8e7),
    )
}

/// Frequency-domain partial impedance matrix (ohms) for `conductors`.
fn z_ohm(
    conductors: &[ConductorRequest],
    segment_size_um: f64,
    frequency_hz: f64,
) -> Vec<Vec<Complex64>> {
    let layout = geometry::classify_full_wave_bars(conductors).unwrap();
    let meshes = build_mesh(&layout, segment_size_um).unwrap();
    let omega = 2.0 * std::f64::consts::PI * frequency_hz;
    let k_per_um = omega / C0_M_PER_S * 1e-6;
    let prefactor = Complex64::new(
        0.0,
        omega * MU0_H_PER_M / (4.0 * std::f64::consts::PI) * 1e-6,
    );
    impedance_matrix(&meshes, k_per_um)
        .unwrap()
        .into_iter()
        .map(|row| row.into_iter().map(|v| v * prefactor).collect())
        .collect()
}

#[test]
fn winding_is_classified_as_a_path_not_a_straight_wire() {
    let layout = geometry::classify_full_wave_bars(&[u_winding()]).unwrap();
    assert_eq!(layout.conductors[0].winding().unwrap().segments.len(), 3);
    assert!(layout.shared_axial_span.is_none());
    let meshes = build_mesh(&layout, 10.0).unwrap();
    // 100 + 120 + 100 um of centreline at 10 um cells.
    assert_eq!(meshes[0].cells.len(), 10 + 12 + 10);
    let runs: Vec<usize> = meshes[0].cells.iter().map(|c| c.run).collect();
    assert_eq!(runs.first(), Some(&0));
    assert_eq!(runs.last(), Some(&2));
}

#[test]
fn l_winding_equals_the_sum_of_its_perpendicular_legs() {
    // Perpendicular legs couple by exactly zero, so the L path's impedance
    // is the sum of its two legs' self impedances.
    let l = ConductorRequest::from_boxes(
        "l".to_string(),
        vec![
            flat_box(0.0, -1.0, 301.0, 1.0),
            flat_box(299.0, 1.0, 301.0, 200.0),
        ],
        None,
    );
    let legs = [
        bar_conductor("a", flat_box(0.0, -1.0, 300.0, 1.0)),
        bar_conductor("b", flat_box(299.0, 0.0, 301.0, 200.0)),
    ];
    let f = 1.0e9;
    let zw = z_ohm(&[l], 25.0, f)[0][0];
    let zs = z_ohm(&legs, 25.0, f);
    assert_eq!(zs[0][1], Complex64::new(0.0, 0.0));
    let sum = zs[0][0] + zs[1][1];
    assert!((zw - sum).norm() < 1e-9 * sum.norm(), "{zw:?} vs {sum:?}");
}

#[test]
fn u_winding_matches_the_signed_leg_reduction() {
    // The antiparallel vertical legs must subtract: the winding's Z is
    // sum_ij s_ij Z_ij over its three straight legs with the traversal
    // signs (-y, +x, +y) of the canonical orientation.
    let legs = [
        bar_conductor("l1", flat_box(-1.0, 0.0, 1.0, 100.0)),
        bar_conductor("l2", flat_box(0.0, -1.0, 120.0, 1.0)),
        bar_conductor("l3", flat_box(119.0, 0.0, 121.0, 100.0)),
    ];
    let signs = [-1.0, 1.0, 1.0];
    let f = 3.0e9;
    let zs = z_ohm(&legs, 5.0, f);
    let mut reduced = Complex64::new(0.0, 0.0);
    for i in 0..3 {
        for j in 0..3 {
            reduced += zs[i][j] * (signs[i] * signs[j]);
        }
    }
    let zw = z_ohm(&[u_winding()], 5.0, f)[0][0];
    assert!(
        (zw - reduced).norm() < 1e-9 * reduced.norm(),
        "{zw:?} vs {reduced:?}"
    );
    // Antiparallel coupling is genuinely in the sum.
    let uncoupled = zs[0][0] + zs[1][1] + zs[2][2];
    assert!((zw - uncoupled).norm() > 1e-3 * uncoupled.norm());
}

#[test]
fn winding_low_frequency_limit_matches_the_static_series_inductance() {
    use crate::geometry::discretize_bars;
    use crate::peec::solve_inductance_matrix_nh;

    let u = u_winding();
    let layout = discretize_bars(std::slice::from_ref(&u), 0.5).unwrap();
    let l_static_h = solve_inductance_matrix_nh(&layout, 1).unwrap()[0][0] * 1e-9;

    // 1 kHz: k * length ~ 1e-8, deeply quasi-static. 0.5 um cells match
    // the PEEC request's filament size; the answer no longer depends on
    // them (see the refinement test).
    let f = 1.0e3;
    let omega = 2.0 * std::f64::consts::PI * f;
    let l_dyn_h = z_ohm(std::slice::from_ref(&u), 0.5, f)[0][0].im / omega;
    let rel = (l_dyn_h - l_static_h).abs() / l_static_h;

    // The two kernels differ by a known, analytic convention: the
    // retarded fill's reduced thin-wire kernel is a *surface-current*
    // wire of the equal-area radius `a` (self term `ln(2l/a) - 1`), while
    // PEEC's filament bundle is the *uniform-volume-current* square bar
    // (`ln(2l/GMD) - 1`, `GMD = 0.44704916 * w` for a `w`-wide square --
    // see `peec::tests::self_gmd_of_a_square_matches_its_published_value`).
    // Inter-leg mutuals agree. Per leg the static value is therefore
    // larger by `mu0/(2*pi) * l * ln(a / GMD)`.
    let a_um = 2.0 / std::f64::consts::PI.sqrt();
    let gmd_um = 0.447_049_16 * 2.0;
    let total_length_um = 100.0 + 120.0 + 100.0;
    let convention_h = 2.0e-13 * total_length_um * (a_um / gmd_um).ln();
    let rel_corrected = (l_dyn_h + convention_h - l_static_h).abs() / l_static_h;
    println!(
        "U winding low-frequency L: static {l_static_h:e} H, full-wave {l_dyn_h:e} H \
         (rel {rel:e}); corrected for the self-term convention (+{convention_h:e} H): \
         rel {rel_corrected:e}"
    );
    assert!(
        rel < 0.07,
        "static {l_static_h:e} vs full-wave {l_dyn_h:e}, rel {rel:e}"
    );
    assert!(
        rel_corrected < 0.01,
        "convention-corrected rel {rel_corrected:e} (static {l_static_h:e}, full-wave \
         {l_dyn_h:e}, offset {convention_h:e})"
    );
}

#[test]
fn winding_impedance_converges_under_segment_refinement() {
    let f = 5.0e9;
    let u = [u_winding()];
    // Cells from 28 radii down to a half radius. Every self term is the
    // exact integral and the U's legs are perpendicular, so the answer
    // is mesh-independent up to the retarded phase across a cell.
    let v: Vec<Complex64> = [32.0, 16.0, 8.0, 4.0, 2.0, 1.0, 0.5]
        .iter()
        .map(|&d| z_ohm(&u, d, f)[0][0])
        .collect();
    println!("U winding Z(5 GHz) by cell size 32/16/8/4/2/1/0.5 um: {v:?}");
    let coarse = (v[0] - v[6]).norm() / v[6].norm();
    assert!(coarse < 5e-4, "32 um cells are {coarse:e} from the limit");
    let fine = (v[1] - v[6]).norm() / v[6].norm();
    assert!(fine < 1e-4, "16 um cells are {fine:e} from the limit");
}

// --- exact same-run kernel (#11726) --------------------------------------

/// Composite Simpson rule of `f` over `[lo, hi]` with `n` (even) panels.
fn simpson(f: impl Fn(f64) -> f64, lo: f64, hi: f64, n: usize) -> f64 {
    let h = (hi - lo) / n as f64;
    (0..=n)
        .map(|i| {
            let weight = if i == 0 || i == n {
                1.0
            } else if i % 2 == 1 {
                4.0
            } else {
                2.0
            };
            weight * f(lo + i as f64 * h)
        })
        .sum::<f64>()
        * h
        / 3.0
}

/// The static double integral of the reduced kernel over two collinear
/// cells, by quadrature on the exact one-dimensional reduction
/// `int (delta - |u - d|) / sqrt(a^2 + u^2) du` over `d ± delta`.
fn collinear_pair_quadrature(a: f64, delta: f64, d: f64) -> f64 {
    let kernel = |u: f64| (delta - (u - d).abs()) / (a * a + u * u).sqrt();
    let n = (delta / (a / 200.0)).ceil() as usize & !1;
    simpson(kernel, d - delta, d, n.max(2)) + simpson(kernel, d, d + delta, n.max(2))
}

#[test]
fn collinear_pair_integral_matches_closed_forms_and_quadrature() {
    for (a, delta) in [(1.13f64, 5.0f64), (2.26, 50.0), (0.3, 0.7)] {
        let diagonal = 2.0 * (delta * (delta / a).asinh() - (a * a + delta * delta).sqrt() + a);
        let got = collinear_pair_integral(a, delta, 0.0);
        assert!(
            (got - diagonal).abs() < 1e-12 * diagonal,
            "{got:e} vs {diagonal:e}"
        );
    }
    let (a, delta, d) = (1.13, 30.0, 3000.0);
    let far = collinear_pair_integral(a, delta, d);
    assert!((far / (delta * delta / d) - 1.0).abs() < 1e-4, "{far:e}");

    for (a, delta, d) in [
        (1.13f64, 60.0, 0.0),
        (1.13, 60.0, 30.0),
        (1.13, 60.0, 60.0),
        (2.26, 400.0, 0.0),
    ] {
        let got = collinear_pair_integral(a, delta, d);
        let reference = collinear_pair_quadrature(a, delta, d);
        assert!(
            (got - reference).abs() < 1e-6 * reference,
            "a={a} delta={delta} d={d}: {got:e} vs quadrature {reference:e}"
        );
    }
    // The magnitude the midpoint rule got wrong on the diagonal.
    let (a, delta) = (1.13, 60.0);
    assert!(delta * delta / a > 7.0 * collinear_pair_integral(a, delta, 0.0));
}

#[test]
fn straight_wire_inductance_is_mesh_independent_in_the_static_limit() {
    // The cells partition the wire and the double integral is additive
    // over them, so the exact kernel reproduces the whole-wire integral
    // at any cell size -- here 177 radii.
    let length_um = 4000.0;
    let bar = bar_conductor("wire", wire_box(length_um, 4.0, 4.0));
    let conductors = [bar];
    let a_um = (16.0 / std::f64::consts::PI).sqrt();
    let integral_um = 2.0
        * (length_um * (length_um / a_um).asinh() - (a_um * a_um + length_um * length_um).sqrt()
            + a_um);
    let f = 1.0e3;
    let omega = std::f64::consts::TAU * f;
    let l_exact_h = MU0_H_PER_M / (4.0 * std::f64::consts::PI) * integral_um * 1e-6;
    for segment_size_um in [400.0, 200.0, 50.0, 5.0] {
        let l_h = z_ohm(&conductors, segment_size_um, f)[0][0].im / omega;
        let rel = (l_h - l_exact_h).abs() / l_exact_h;
        assert!(
            rel < 1e-6,
            "{segment_size_um} um cells: L={l_h:e} H vs {l_exact_h:e} H ({rel:e})"
        );
    }
}

/// Two-turn square spiral, 10 um pitch, 2 um path, as a winding's
/// tiled boxes: horizontal legs own the corner squares.
fn spiral() -> ConductorRequest {
    let (s, p) = (45.0f64, 10.0f64);
    let v = [
        (s, -s),
        (s, s),
        (-s, s),
        (-s, -s),
        (s - p, -s),
        (s - p, s - p),
        (-s + p, s - p),
        (-s + p, -s + p),
        (s - 2.0 * p, -s + p),
    ];
    let legs = 8;
    let boxes = v
        .windows(2)
        .enumerate()
        .map(|(i, w)| {
            let ((x0, y0), (x1, y1)) = (w[0], w[1]);
            let (start_corner, end_corner) = (i > 0, i < legs - 1);
            if y0 == y1 {
                let (mut lo, mut hi) = (x0.min(x1), x0.max(x1));
                if start_corner {
                    if x0 < x1 {
                        lo -= 1.0
                    } else {
                        hi += 1.0
                    }
                }
                if end_corner {
                    if x1 > x0 {
                        hi += 1.0
                    } else {
                        lo -= 1.0
                    }
                }
                flat_box(lo, y0 - 1.0, hi, y0 + 1.0)
            } else {
                let (mut lo, mut hi) = (y0.min(y1), y0.max(y1));
                if start_corner {
                    if y0 < y1 {
                        lo += 1.0
                    } else {
                        hi -= 1.0
                    }
                }
                if end_corner {
                    if y1 > y0 {
                        hi -= 1.0
                    } else {
                        lo += 1.0
                    }
                }
                flat_box(x0 - 1.0, lo, x0 + 1.0, hi)
            }
        })
        .collect();
    ConductorRequest::from_boxes("spiral".to_string(), boxes, None)
}

#[test]
fn spiral_inductance_converges_at_cells_above_its_radius() {
    // The finding of #11726: at 60 um cells (53 radii) the midpoint
    // self term made this spiral 5.6x too inductive (3.56 nH), and 30 um
    // cells halved it (1.89 nH). With the exact kernel the legs' self
    // terms are converged; what still moves with the mesh is the
    // midpoint-rule mutual between neighbouring turns (10 um apart), so
    // the residual is under 4% at 60 um cells and under 1% at 30.
    let f = 1.0e9;
    let omega = std::f64::consts::TAU * f;
    let w = [spiral()];
    let l_nh = |segment_size_um: f64| z_ohm(&w, segment_size_um, f)[0][0].im / omega * 1e9;
    let (l60, l30, l20, l10) = (l_nh(60.0), l_nh(30.0), l_nh(20.0), l_nh(10.0));
    println!("spiral L(1 GHz) at 60/30/20/10 um cells: {l60:.4} {l30:.4} {l20:.4} {l10:.4} nH");
    let steps = [(l60 - l30).abs(), (l30 - l20).abs(), (l20 - l10).abs()];
    assert!(steps[0] > steps[1] && steps[1] > steps[2], "{steps:?}");
    assert!(
        (l60 - l10).abs() / l10 < 0.05,
        "60 um cells: {l60:.4} vs {l10:.4} nH"
    );
    assert!(
        (l30 - l10).abs() / l10 < 0.01,
        "30 um cells: {l30:.4} vs {l10:.4} nH"
    );
}

#[test]
fn winding_mutual_to_a_bar_follows_the_traversal_sign() {
    // A +y bar beside the U's third leg (also +y in the canonical
    // traversal): the coupling equals the signed-leg sum.
    let make_bar = || bar_conductor("bar", flat_box(150.0, 0.0, 152.0, 100.0));
    let legs = [
        bar_conductor("l1", flat_box(-1.0, 0.0, 1.0, 100.0)),
        bar_conductor("l2", flat_box(0.0, -1.0, 120.0, 1.0)),
        bar_conductor("l3", flat_box(119.0, 0.0, 121.0, 100.0)),
        make_bar(),
    ];
    let signs = [-1.0, 1.0, 1.0];
    let f = 1.0e9;
    let zs = z_ohm(&legs, 25.0, f);
    let reduced: Complex64 = (0..3).map(|i| zs[i][3] * signs[i]).sum();
    let zw = z_ohm(&[u_winding(), make_bar()], 25.0, f);
    assert!((zw[0][1] - reduced).norm() < 1e-9 * reduced.norm());
    assert!((zw[1][0] - zw[0][1]).norm() < 1e-12 * reduced.norm());
}

#[test]
fn winding_sweep_reports_the_matrix_but_no_line_quantities() {
    let conductors = [u_winding()];
    let (points, segments) =
        solve_full_wave_sweep(&conductors, 1.0, &[1.0e9, 2.0e9], 25.0, &[vec![1.0]], &[]).unwrap();
    assert!(segments > 0);
    assert_eq!(points.len(), 2);
    assert!(points[0].impedance_matrix_imag_ohm[0][0] > 0.0);
    assert!(points[0].characteristic_impedance_real_ohm.is_none());
    assert!(points[0].s_parameters.is_none());
}

#[test]
fn winding_with_ports_is_rejected_with_a_clear_error() {
    let ret = bar_conductor("ret", flat_box(0.0, 150.0, 120.0, 152.0));
    let cap = vec![vec![1.0, -0.5], vec![-0.5, 1.0]];
    let err = solve_full_wave_sweep(
        &[u_winding(), ret],
        1.0,
        &[1.0e9],
        25.0,
        &cap,
        &[port(0.0, 50.0), port(120.0, 50.0)],
    )
    .unwrap_err();
    assert!(
        err.contains("series winding") && err.contains("not supported"),
        "{err}"
    );
}

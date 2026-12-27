//! The spectral recursion against a plain linear solve of the interface
//! conditions -- the same physics stated differently.
//!
//! `LayeredMedium::terms` folds reflections into `ru`/`rd` by hand. Here the
//! per-layer coefficients of `G_l = alpha_l e^{-kz} + beta_l e^{kz}` are
//! solved for directly from the decay of the outer half-spaces (or the
//! ground plane's zero potential), continuity of `G` across every
//! interface, and continuity of `eps~ dG/dz`, with the source's own jump
//! carried by the direct term `e^{-k|z - z'|} / eps~_s` in layer `s`.

use num_complex::Complex64;

use super::{Layer, LayeredMedium};

/// `G~(k; z, z')` from the direct solve (see the module doc).
fn solve_direct(
    m: &LayeredMedium,
    eps: &[Complex64],
    k: f64,
    s: usize,
    zs: f64,
    i: usize,
    z: f64,
) -> Complex64 {
    let n = m.layers.len();
    let p = Complex64::new(1.0, 0.0) / eps[s];
    let direct = |zv: f64, layer: usize| {
        if layer == s {
            p * (-k * (zv - zs).abs()).exp()
        } else {
            Complex64::new(0.0, 0.0)
        }
    };
    // (1/k) d/dz of the direct term, on the `zv > zs` side or below it.
    let slope = |zv: f64, layer: usize| {
        direct(zv, layer) * Complex64::new(if zv > zs { -1.0 } else { 1.0 }, 0.0)
    };
    let mut a = vec![vec![Complex64::new(0.0, 0.0); 2 * n + 1]; 2 * n];
    let mut row = 0;
    if let Some(ground) = m.ground_z_um {
        a[row][0] = Complex64::new((-k * ground).exp(), 0.0);
        a[row][1] = Complex64::new((k * ground).exp(), 0.0);
        a[row][2 * n] = -direct(ground, 0);
    } else {
        // No ground plane: the bottom half-space's e^{-kz} part must vanish.
        a[row][0] = Complex64::new(1.0, 0.0);
    }
    row += 1;
    a[row][2 * (n - 1) + 1] = Complex64::new(1.0, 0.0); // top: e^{kz} part vanishes
    row += 1;
    for (hi, layer) in m.layers.iter().enumerate().skip(1) {
        let lo = hi - 1;
        let d = layer.z0_um;
        let (e1, e2) = (
            Complex64::new((-k * d).exp(), 0.0),
            Complex64::new((k * d).exp(), 0.0),
        );
        for (index, value) in [
            (2 * lo, e1),
            (2 * lo + 1, e2),
            (2 * hi, -e1),
            (2 * hi + 1, -e2),
        ] {
            a[row][index] = value;
        }
        a[row][2 * n] = direct(d, hi) - direct(d, lo);
        row += 1;
        for (index, value) in [
            (2 * lo, -eps[lo] * e1),
            (2 * lo + 1, eps[lo] * e2),
            (2 * hi, eps[hi] * e1),
            (2 * hi + 1, -eps[hi] * e2),
        ] {
            a[row][index] = value;
        }
        a[row][2 * n] = -(eps[lo] * slope(d, lo) - eps[hi] * slope(d, hi));
        row += 1;
    }
    let x = gauss(a);
    x[2 * i] * (-k * z).exp() + x[2 * i + 1] * (k * z).exp() + direct(z, i)
}

/// Gaussian elimination with partial pivoting on an augmented matrix.
pub(super) fn gauss(mut a: Vec<Vec<Complex64>>) -> Vec<Complex64> {
    let n = a.len();
    for col in 0..n {
        let pivot = (col..n).max_by(|r, c| a[*r][col].norm().total_cmp(&a[*c][col].norm()));
        let pivot = pivot.expect("non-empty");
        a.swap(col, pivot);
        let pivot_row = a[col].clone();
        for (r, row) in a.iter_mut().enumerate() {
            if r != col {
                let factor = row[col] / pivot_row[col];
                for c in col..=n {
                    row[c] -= factor * pivot_row[c];
                }
            }
        }
    }
    (0..n).map(|r| a[r][n] / a[r][r]).collect()
}

fn media() -> Vec<(LayeredMedium, f64)> {
    let layer = |z0: f64, z1: f64, eps: f64| Layer {
        z0_um: z0,
        z1_um: z1,
        permittivity: eps,
        conductivity_s_per_m: 0.0,
    };
    let inf = f64::INFINITY;
    vec![
        (
            LayeredMedium::new(vec![layer(-inf, 0.0, 11.9), layer(0.0, inf, 3.9)], false)
                .expect("valid"),
            0.0,
        ),
        (
            LayeredMedium::new(
                vec![
                    layer(-inf, 0.0, 11.9),
                    layer(0.0, 2.0, 3.9),
                    layer(2.0, inf, 1.0),
                ],
                false,
            )
            .expect("valid"),
            0.0,
        ),
        (
            LayeredMedium::new(
                vec![
                    layer(0.0, 5.0, 11.9),
                    layer(5.0, 6.0, 3.9),
                    layer(6.0, inf, 1.0),
                ],
                true,
            )
            .expect("valid"),
            0.0,
        ),
        (
            LayeredMedium::new(
                vec![
                    layer(-inf, 0.0, 1.0),
                    layer(0.0, 0.5, 3.9),
                    layer(0.5, 4.25, 11.9),
                    layer(4.25, inf, 3.9),
                ],
                false,
            )
            .expect("valid"),
            0.0,
        ),
        (
            LayeredMedium::new(
                vec![
                    layer(0.0, 1.0, 11.9),
                    layer(1.0, 3.0, 3.9),
                    layer(3.0, 6.0, 11.9),
                    layer(6.0, 6.3, 3.9),
                    layer(6.3, inf, 1.0),
                ],
                true,
            )
            .expect("valid"),
            0.0,
        ),
        // A lossy epi layer: the recursion must carry complex coefficients.
        (
            LayeredMedium::new(
                vec![
                    layer(0.0, 5.0, 11.9),
                    Layer {
                        conductivity_s_per_m: 2.0,
                        ..layer(5.0, 6.0, 11.9)
                    },
                    layer(6.0, inf, 1.0),
                ],
                true,
            )
            .expect("valid"),
            1.0e9,
        ),
    ]
}

#[test]
fn the_spectral_terms_match_a_direct_solve_of_the_interface_conditions() {
    let mut checked = 0;
    let mut worst = 0.0_f64;
    for (m, frequency_hz) in media() {
        let eps = m.complex_permittivities(frequency_hz.max(1.0));
        for k in [0.03, 0.2, 1.0, 2.0] {
            for s in 0..m.layers.len() {
                for (fa, fb) in [(0.3, 0.7), (0.6, 0.1), (0.95, 0.95)] {
                    let zs = fraction(&m, s, fa);
                    for i in 0..m.layers.len() {
                        let z = fraction(&m, i, fb);
                        if i == s && z == zs {
                            continue;
                        }
                        let terms = m.terms(&eps, Some(k), s, zs, i, z);
                        let recursion = (0..terms.len).fold(Complex64::new(0.0, 0.0), |sum, j| {
                            sum + terms.coef[j] * (-k * terms.path_um[j]).exp()
                        });
                        let direct = solve_direct(&m, &eps, k, s, zs, i, z);
                        // The e^{-kz} basis elements grow like e^{k |z|}:
                        // past 1e-7 the direct solve is only reporting its
                        // own round-off (about 1e-16 e^{k |z|}).
                        if direct.norm() < 1e-7 {
                            continue;
                        }
                        let error = (recursion - direct).norm() / direct.norm();
                        worst = worst.max(error);
                        assert!(
                            error < 1e-9,
                            "k = {k}, s = {s}, i = {i}: {recursion} vs {direct}"
                        );
                        checked += 1;
                    }
                }
            }
        }
    }
    println!("spectral recursion vs direct interface solve: {checked} configurations, worst relative error {worst:.2e}");
    assert!(checked > 400, "{checked} configurations checked");
}

/// A z strictly inside `layer`, at fraction `f` of its finite extent (a
/// half-space is sampled 0.5 or 4 um from its one finite face).
pub(super) fn fraction(m: &LayeredMedium, layer: usize, f: f64) -> f64 {
    let l = &m.layers[layer];
    match (l.z0_um.is_finite(), l.z1_um.is_finite()) {
        (true, true) => l.z0_um + f * (l.z1_um - l.z0_um),
        (true, false) => l.z0_um + 0.5 + 3.5 * f,
        (false, true) => l.z1_um - 0.5 - 3.5 * f,
        (false, false) => 0.0,
    }
}

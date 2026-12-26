//! The eddy-current kernel against a plain linear solve of the magnetic
//! interface conditions, and against exact limits that need every wave of
//! `eddy_waves`: cross-layer pairs, a screening layer and a cavity.

use num_complex::Complex64;

use super::eddy::{conductive, LOOP_SIGMA};
use super::{layer, medium, rel, LayeredMedium, EPS_OX};
use crate::layered::eddy::EddyQuadrature;
use crate::layered::spectral_check::{fraction, gauss};

/// `2 k G(k; z, zs) - exp(-k |z - zs|)`, the field of the stack minus the
/// primary, for points in lossless layers: the per-layer coefficients of
/// `a e^{-g (z - z0)} + b e^{-g (z1 - z)}` are solved for directly.
fn solve_direct(m: &LayeredMedium, k: f64, q: &[f64], zs: f64, z: f64) -> Complex64 {
    let n = m.layers.len();
    let (s, i) = (m.layer_of(zs), m.layer_of(z));
    let gamma: Vec<Complex64> = q.iter().map(|&q| Complex64::new(k * k, q).sqrt()).collect();
    let zero = Complex64::new(0.0, 0.0);
    // e^{-g d}, zero from a half-space's missing face.
    let decay = |l: usize, d: f64| {
        if d.is_finite() {
            (-gamma[l] * d).exp()
        } else {
            zero
        }
    };
    let source = |l: usize, d: f64| {
        if l == s {
            decay(s, (d - zs).abs())
        } else {
            zero
        }
    };
    let mut a = vec![vec![zero; 2 * n + 1]; 2 * n];
    if let Some(ground) = m.ground_z_um {
        a[0][0] = decay(0, ground - m.layers[0].z0_um);
        a[0][1] = decay(0, m.layers[0].z1_um - ground);
        a[0][2 * n] = -source(0, ground);
    } else {
        a[0][0] = Complex64::new(1.0, 0.0);
    }
    a[1][2 * n - 1] = Complex64::new(1.0, 0.0);
    for hi in 1..n {
        let (lo, d) = (hi - 1, m.layers[hi].z0_um);
        let (value, slope) = (2 * hi, 2 * hi + 1);
        for (l, sign) in [(lo, 1.0), (hi, -1.0)] {
            let up = decay(l, d - m.layers[l].z0_um) * sign;
            let down = decay(l, m.layers[l].z1_um - d) * sign;
            (a[value][2 * l], a[value][2 * l + 1]) = (up, down);
            (a[slope][2 * l], a[slope][2 * l + 1]) = (-gamma[l] * up, gamma[l] * down);
            let direct = source(l, d) * sign;
            a[value][2 * n] -= direct;
            a[slope][2 * n] -= -gamma[l] * direct * (d - zs).signum();
        }
    }
    let x = gauss(a);
    let scattered =
        x[2 * i] * decay(i, z - m.layers[i].z0_um) + x[2 * i + 1] * decay(i, m.layers[i].z1_um - z);
    if i == s {
        scattered
    } else {
        scattered - (-k * (z - zs).abs()).exp()
    }
}

/// Stacks that exercise every wave: a substrate, a ground plane, a cut
/// dielectric, a conductive layer between, and cavities.
fn media() -> Vec<LayeredMedium> {
    let inf = f64::INFINITY;
    let si = || conductive(-inf, 0.0, LOOP_SIGMA);
    let air = |z0: f64| layer(z0, inf, 1.0);
    vec![
        medium(vec![si(), layer(0.0, 2.0, EPS_OX), air(2.0)], false),
        medium(
            vec![layer(0.0, 6.0, EPS_OX), layer(6.0, 12.0, EPS_OX), air(12.0)],
            true,
        ),
        medium(
            vec![
                si(),
                layer(0.0, 3.0, 4.2),
                layer(3.0, 7.0, EPS_OX),
                air(7.0),
            ],
            false,
        ),
        // Screened: a conductive layer between two conductor levels.
        medium(
            vec![
                si(),
                layer(0.0, 4.0, EPS_OX),
                conductive(4.0, 5.0, 3e5),
                layer(5.0, 9.0, EPS_OX),
                air(9.0),
            ],
            false,
        ),
        // Cavities: reflectors on both sides of the conductor levels.
        medium(
            vec![
                layer(0.0, 4.0, EPS_OX),
                layer(4.0, 8.0, EPS_OX),
                conductive(8.0, 9.0, 1e5),
                air(9.0),
            ],
            true,
        ),
        medium(
            vec![
                si(),
                layer(0.0, 3.0, EPS_OX),
                layer(3.0, 6.0, EPS_OX),
                conductive(6.0, inf, 1e5),
            ],
            false,
        ),
    ]
}

/// The lossless layers of `m`, the only ones a conductor may sit in.
fn lossless(m: &LayeredMedium) -> Vec<usize> {
    (0..m.layers.len())
        .filter(|&l| m.layers[l].conductivity_s_per_m == 0.0)
        .collect()
}

#[test]
fn the_eddy_spectrum_matches_a_direct_solve_of_the_interface_conditions() {
    let mu0 = 4.0e-7 * std::f64::consts::PI;
    let mut checked = 0;
    for (index, m) in media().iter().enumerate() {
        for frequency_hz in [1e7, 1e9, 1e11] {
            let q: Vec<f64> = m
                .layers
                .iter()
                .map(|l| {
                    std::f64::consts::TAU * frequency_hz * mu0 * l.conductivity_s_per_m * 1e-12
                })
                .collect();
            for k in [1e-4, 0.03, 0.2, 1.0, 2.0] {
                for &s in &lossless(m) {
                    for &i in &lossless(m) {
                        for (fa, fb) in [(0.3, 0.7), (0.6, 0.1), (0.95, 0.95)] {
                            let (zs, z) = (fraction(m, s, fa), fraction(m, i, fb));
                            let actual = m.eddy_spectrum(k, &q, &m.eddy_waves(zs, z));
                            let expected = solve_direct(m, k, &q, zs, z);
                            assert!(
                                (actual - expected).norm() < 1e-9 * expected.norm() + 1e-12,
                                "stack {index}, k = {k}, {frequency_hz} Hz, zs = {zs}, z = {z}: \
                                 {actual} vs {expected}"
                            );
                            checked += 1;
                        }
                    }
                }
            }
        }
    }
    assert!(checked > 800, "{checked} configurations checked");
}

fn kernel(m: &LayeredMedium, frequency_hz: f64, zs: f64, z: f64, rho: f64) -> Complex64 {
    m.eddy_greens_function(frequency_hz, [0.0, 0.0, zs], [rho, 0.0, z])
        .expect("kernel")
}

#[test]
fn the_kernel_is_reciprocal_and_converged_across_layers() {
    // The mesh fill caches by (min z, max z, rho), so G(zs, z) = G(z, zs).
    for (index, m) in media().iter().enumerate() {
        let layers = lossless(m);
        for &s in &layers {
            for &i in &layers {
                let (zs, z) = (fraction(m, s, 0.3), fraction(m, i, 0.7));
                for (frequency_hz, rho) in [(1e7, 0.0), (1e9, 40.0), (1e11, 300.0)] {
                    let value = kernel(m, frequency_hz, zs, z, rho);
                    let swapped = kernel(m, frequency_hz, z, zs, rho);
                    let refined = m
                        .eddy_greens_numerical(
                            &EddyQuadrature::REFINED,
                            frequency_hz,
                            [0.0, 0.0, zs],
                            [rho, 0.0, z],
                        )
                        .expect("kernel");
                    let context = format!("stack {index}, zs = {zs}, z = {z}, rho = {rho}");
                    assert!(
                        (value - swapped).norm() <= 1e-9 * value.norm() + 1e-12,
                        "{context}: {value} vs {swapped}"
                    );
                    assert!(
                        (value - refined).norm() <= 1e-8 * refined.norm() + 1e-12,
                        "{context}: {value} vs refined {refined}"
                    );
                }
            }
        }
    }
}

#[test]
fn cutting_a_magnetically_uniform_region_does_not_move_the_kernel() {
    // Oxide 0..20 over the wafer as one layer, then as two.
    let inf = f64::INFINITY;
    let stack = |cuts: &[f64]| {
        let mut layers = vec![conductive(-inf, 0.0, LOOP_SIGMA)];
        layers.extend(cuts.windows(2).map(|w| layer(w[0], w[1], EPS_OX)));
        layers.push(layer(20.0, inf, 1.0));
        medium(layers, false)
    };
    let whole = stack(&[0.0, 20.0]);
    for cut in [4.0, 10.0, 16.0] {
        let split = stack(&[0.0, cut, 20.0]);
        for frequency_hz in [1e7, 1e9] {
            for (zs, z, rho) in [
                (1.5, 18.5, 0.0),
                (1.5, 18.5, 40.0),
                (18.5, 1.5, 40.0),
                (1.5, 1.5, 0.0),
                (18.5, 18.5, 10.0),
            ] {
                let (a, b) = (
                    kernel(&split, frequency_hz, zs, z, rho),
                    kernel(&whole, frequency_hz, zs, z, rho),
                );
                assert!(
                    rel(a, b) < 1e-8,
                    "cut at {cut}, zs = {zs}, z = {z}, rho = {rho}: {a} vs {b}"
                );
            }
        }
    }
}

#[test]
fn a_perfect_conductor_between_two_currents_cancels_the_primary() {
    // Nothing gets through, so the correction is the primary reversed.
    let m = medium(
        vec![
            layer(f64::NEG_INFINITY, 4.0, EPS_OX),
            conductive(4.0, 5.0, 1e18),
            layer(5.0, f64::INFINITY, EPS_OX),
        ],
        false,
    );
    for (zs, z, rho) in [
        (2.0_f64, 8.0_f64, 0.0_f64),
        (8.0, 2.0, 30.0),
        (3.0, 6.0, 100.0),
    ] {
        let value = kernel(&m, 1e9, zs, z, rho);
        let primary = 1.0 / rho.hypot(z - zs);
        assert!(
            (value + primary).norm() < 1e-4 * primary,
            "{value} vs {}",
            -primary
        );
    }
}

#[test]
fn a_cavity_between_two_perfect_conductors_matches_its_image_series() {
    // A ground plane at 0 and a perfect conductor from 8 um up.
    let height = 8.0;
    let m = medium(
        vec![
            layer(0.0, height, EPS_OX),
            conductive(height, f64::INFINITY, 1e18),
        ],
        true,
    );
    for (zs, z, rho) in [
        (3.0_f64, 3.0_f64, 0.0_f64),
        (2.0, 6.0, 5.0),
        (1.0, 7.0, 20.0),
    ] {
        // Images of the source at zs + 2 n H, of the opposite sign at -zs + 2 n H.
        let series: f64 = (-100_000_i32..=100_000)
            .map(|n| {
                let shift = 2.0 * f64::from(n) * height;
                let like = if n == 0 {
                    0.0
                } else {
                    1.0 / rho.hypot(z - zs + shift)
                };
                like - 1.0 / rho.hypot(z + zs + shift)
            })
            .sum();
        let value = kernel(&m, 1e9, zs, z, rho);
        assert!(
            (value - series).norm() < 1e-4 * series.abs(),
            "{value} vs {series} at zs = {zs}, z = {z}, rho = {rho}"
        );
    }
}

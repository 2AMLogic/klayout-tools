//! Closed-form limits of the layered Green's function (the executable form
//! of `docs/design/mom-validation.md`'s "Layered-media Green's function").

use num_complex::Complex64;

use super::sommerfeld::{bessel_j0, Quadrature};
use super::LayeredGreen;
use super::LayeredMedium;
use crate::layered::Layer;

mod cross_layer;
mod eddy;
mod eddy_cells;
mod eddy_mesh;
mod eddy_spectral;

const EPS_SI: f64 = 11.9;
const EPS_OX: f64 = 3.9;
const EPS_AIR: f64 = 1.0;
const F_HZ: f64 = 1.0e9;

fn layer(z0_um: f64, z1_um: f64, permittivity: f64) -> Layer {
    Layer {
        z0_um,
        z1_um,
        permittivity,
        conductivity_s_per_m: 0.0,
    }
}

fn medium(layers: Vec<Layer>, ground_plane: bool) -> LayeredMedium {
    LayeredMedium::new(layers, ground_plane).expect("valid medium")
}

fn kernel(m: &LayeredMedium, zs: f64, z: f64, rho: f64) -> Complex64 {
    m.greens_function(F_HZ, [0.0, 0.0, zs], [rho, 0.0, z])
        .expect("kernel")
        .total()
}

fn rel(a: Complex64, b: Complex64) -> f64 {
    (a - b).norm() / b.norm()
}

/// Si | oxide 0..2 | air: the substrate half-space, a 2 um oxide slab and
/// the air half-space.
fn slab() -> LayeredMedium {
    medium(
        vec![
            layer(f64::NEG_INFINITY, 0.0, EPS_SI),
            layer(0.0, 2.0, EPS_OX),
            layer(2.0, f64::INFINITY, EPS_AIR),
        ],
        false,
    )
}

#[test]
fn bessel_j0_matches_its_power_series() {
    // J0(x) = sum_m (-1)^m (x^2/4)^m / (m!)^2, evaluated to round-off for
    // x <= 16 (beyond that the alternating series loses digits).
    for x in [
        0.1_f64, 0.5, 1.0, 2.0, 4.0, 6.0, 7.9, 8.1, 10.0, 12.0, 14.0, 16.0,
    ] {
        let (mut term, mut sum, mut m) = (1.0, 1.0, 0_usize);
        while m < 200 {
            m += 1;
            term *= -(x * x / 4.0) / (m as f64 * m as f64);
            sum += term;
            if term.abs() < 1e-18 * sum.abs() && m as f64 > x {
                break;
            }
        }
        let error = ((bessel_j0(x) - sum) / sum).abs();
        assert!(error < 1e-7, "J0({x}): relative error {error:.2e}");
    }
}

#[test]
fn identical_lossless_layers_reproduce_the_homogeneous_kernel_exactly() {
    // The closed-form limit #10057 asks for first: with every layer at the
    // same permittivity and no ground plane there is nothing to reflect,
    // so the image and remainder parts are exactly zero and the kernel is
    // the homogeneous 1/(eps r) to the last bit.
    let m = medium(
        vec![
            layer(f64::NEG_INFINITY, -3.0, EPS_OX),
            layer(-3.0, 0.0, EPS_OX),
            layer(0.0, 1.5, EPS_OX),
            layer(1.5, f64::INFINITY, EPS_OX),
        ],
        false,
    );
    for (zs, z, rho) in [
        (1.0_f64, 1.0, 0.5),
        (0.0, 0.0, 2.0),
        (-1.0, 2.0, 1.0),
        (0.75, -2.0, 0.0),
    ] {
        let g = m
            .greens_function(F_HZ, [0.0, 0.0, zs], [rho, 0.0, z])
            .expect("kernel");
        assert_eq!(g.images, Complex64::new(0.0, 0.0), "({zs}, {z}, {rho})");
        assert_eq!(g.remainder, Complex64::new(0.0, 0.0), "({zs}, {z}, {rho})");
        let homogeneous = 1.0 / (EPS_OX * rho.hypot(z - zs));
        assert_eq!(g.direct, Complex64::new(homogeneous, 0.0));
    }
}

#[test]
fn grounded_identical_layers_match_the_image_charge_solution() {
    // A perfect-conductor plane under a homogeneous dielectric mirrors the
    // charge with opposite sign: G = (1/r - 1/r') / eps, r' measured from
    // the mirror image. One layer, and three layers that merely divide the
    // same dielectric, must both give it.
    for layers in [
        vec![layer(0.0, f64::INFINITY, EPS_OX)],
        vec![
            layer(0.0, 1.0, EPS_OX),
            layer(1.0, 2.5, EPS_OX),
            layer(2.5, f64::INFINITY, EPS_OX),
        ],
    ] {
        let m = medium(layers, true);
        for (zs, z, rho) in [
            (1.0_f64, 2.0_f64, 0.0_f64),
            (1.0, 2.0, 1.5),
            (0.3, 0.3, 5.0),
            (1.0, 1.0, 10.0),
        ] {
            // Dividing the oxide into identical layers leaves a remainder to
            // integrate (the ground seen through the layers), so the tail
            // truncated at e^{-30} shows up here; the last point is a 0.5%
            // difference of two nearly equal terms.
            let expected = (1.0 / rho.hypot(z - zs) - 1.0 / rho.hypot(z + zs)) / EPS_OX;
            let got = kernel(&m, zs, z, rho);
            let error = rel(got, Complex64::new(expected, 0.0));
            println!("grounded identical layers ({zs}, {z}, {rho}): rel error {error:.3e}");
            assert!(error < 1e-11, "({zs}, {z}, {rho}): {got} vs {expected}");
        }
    }
}

#[test]
fn a_single_interface_matches_the_image_charge_solution_lossy_or_not() {
    // One interface between eps_a (below) and eps_b (above) is the textbook
    // image charge: within the source medium G = (1/r + K/r_image)/eps_b
    // with K = (eps_b - eps_a)/(eps_b + eps_a), and the same K holds for
    // complex permittivities. The conductive half-space limit K -> -1 is
    // the perfect-conductor image.
    let lossless = medium(
        vec![
            layer(f64::NEG_INFINITY, 0.0, EPS_SI),
            layer(0.0, f64::INFINITY, EPS_OX),
        ],
        false,
    );
    let k = (EPS_OX - EPS_SI) / (EPS_OX + EPS_SI);
    for (zs, z, rho) in [
        (1.0_f64, 1.5_f64, 0.0_f64),
        (1.0, 1.0, 1.0),
        (1.0, 0.0, 2.0),
        (2.0, 0.5, 3.0),
    ] {
        let expected = (1.0 / rho.hypot(z - zs) + k / rho.hypot(z + zs)) / EPS_OX;
        assert!(rel(kernel(&lossless, zs, z, rho), Complex64::new(expected, 0.0)) < 1e-13);
    }
    let (omega_eps0, sigma) = (std::f64::consts::TAU * F_HZ * crate::solver::EPS0_SI, 2.0);
    let eps_si = Complex64::new(EPS_SI, -sigma / omega_eps0);
    let k = (Complex64::new(EPS_OX, 0.0) - eps_si) / (Complex64::new(EPS_OX, 0.0) + eps_si);
    let conductive = LayeredMedium::new(
        vec![
            Layer {
                conductivity_s_per_m: sigma,
                ..layer(f64::NEG_INFINITY, 0.0, EPS_SI)
            },
            layer(0.0, f64::INFINITY, EPS_OX),
        ],
        false,
    )
    .expect("valid medium");
    let points: &[(f64, f64, f64)] = &[(1.0, 1.5, 0.0), (1.0, 1.0, 1.0), (2.0, 0.5, 3.0)];
    for &(zs, z, rho) in points {
        let expected = (Complex64::new(1.0 / rho.hypot(z - zs), 0.0) + k / rho.hypot(z + zs))
            * Complex64::new(1.0 / EPS_OX, 0.0);
        let got = kernel(&conductive, zs, z, rho);
        assert!(
            rel(got, expected) < 1e-13,
            "({zs}, {z}, {rho}): {got} vs {expected}"
        );
    }
}

#[test]
fn the_phasor_convention_puts_loss_where_passivity_needs_it() {
    // Under e^{j omega t} a conductive layer has eps~ = eps_r - j sigma /
    // (omega eps0), so 1/eps~ = (eps_r + j sigma / (omega eps0)) / |eps~|^2
    // has a positive imaginary part and so does the potential of a positive
    // charge. The Maxwell capacitance is the inverse of the potential
    // coefficient: its imaginary part is negative and j omega C has a
    // positive real part -- the dissipative sign. Flipping the convention
    // would flip all three.
    let (sigma, eps_r) = (2.0, 11.9);
    let conductive = LayeredMedium::new(
        vec![Layer {
            conductivity_s_per_m: sigma,
            ..layer(f64::NEG_INFINITY, f64::INFINITY, eps_r)
        }],
        false,
    )
    .expect("valid medium");
    let eps_tilde = Complex64::new(
        eps_r,
        -sigma / (std::f64::consts::TAU * F_HZ * crate::solver::EPS0_SI),
    );
    let got = kernel(&conductive, 0.0, 1.0, 0.0);
    assert!(rel(got, Complex64::new(1.0, 0.0) / eps_tilde) < 1e-13);
    assert!(
        got.im > 0.0,
        "1/eps~ carries +j under e^{{j omega t}}: {got}"
    );
    let capacitance = 1.0 / got;
    assert!(capacitance.im < 0.0, "Im(C) < 0: {capacitance}");
    // A lossless stack does not depend on the frequency at all.
    let lossless = slab();
    for frequency in [1.0e3, 1.0e9, 1.0e12] {
        let g = lossless
            .greens_function(frequency, [0.0, 0.0, 1.0], [2.0, 0.0, 0.5])
            .expect("kernel")
            .total();
        assert_eq!(g.im, 0.0);
        assert!(rel(g, kernel(&lossless, 1.0, 0.5, 2.0)) < 1e-15);
    }
}

/// The dielectric slab's image series (substrate | slab 0..h | air): each
/// geometric term is one physical bounce path, with
/// `G1 = (eps_sub - eps_slab)/(eps_sub + eps_slab)`,
/// `G2 = (eps_slab - eps_air)/(eps_slab + eps_air)`, `r = -G1 G2`.
fn slab_image_series(zs: f64, z: f64, rho: f64) -> f64 {
    let (h, p) = (2.0, 1.0 / EPS_OX);
    let (g1, g2, r) = (
        (EPS_SI - EPS_OX) / (EPS_SI + EPS_OX),
        (EPS_OX - EPS_AIR) / (EPS_OX + EPS_AIR),
        -(EPS_SI - EPS_OX) * (EPS_OX - EPS_AIR) / ((EPS_SI + EPS_OX) * (EPS_OX + EPS_AIR)),
    );
    let mut total = 0.0;
    for n in 0..40 {
        let (rn, two_nh) = (r.powi(n), 2.0 * n as f64 * h);
        total += rn
            * if z < 0.0 {
                (1.0 / rho.hypot(zs - z + two_nh) + g2 / rho.hypot(2.0 * h - zs - z + two_nh))
                    * (1.0 - g1)
            } else if z > h {
                (1.0 / rho.hypot(z - zs + two_nh) - g1 / rho.hypot(z + zs + two_nh)) * (1.0 + g2)
            } else {
                1.0 / rho.hypot(z - zs + two_nh) - g1 / rho.hypot(z + zs + two_nh)
                    + g2 / rho.hypot(2.0 * h - z - zs + two_nh)
                    - g1 * g2 / rho.hypot(2.0 * h - z + zs + two_nh)
            };
    }
    p * total
}

#[test]
fn a_dielectric_slab_matches_its_image_series_in_every_region() {
    // The nontrivial layered case with an analytic answer: a source inside
    // the oxide slab (middle, and on either face) seen from the slab, the
    // substrate and the air. |r| = 0.30, so 40 terms are exact to 1e-21.
    let m = slab();
    for zs in [0.0_f64, 1.0, 2.0] {
        let points: &[(f64, f64)] = &[
            (zs.min(1.5), 0.0),
            (zs, 1.0),
            (zs, 5.0),
            (zs, 20.0),
            (1.0, 2.0),
            (0.0, 3.0),
            (-1.0, 1.0),
            (-3.0, 10.0),
            (3.0, 2.0),
            (0.5, 30.0),
        ];
        for &(z, rho) in points {
            if z == zs && rho == 0.0 {
                continue;
            }
            let expected = slab_image_series(zs, z, rho);
            let got = kernel(&m, zs, z, rho);
            let error = rel(got, Complex64::new(expected, 0.0));
            println!("slab (z' = {zs}, z = {z}, rho = {rho}): rel error {error:.3e}");
            assert!(
                error < 1e-8,
                "(z' = {zs}, z = {z}, rho = {rho}): {got} vs {expected}"
            );
        }
    }
}

#[test]
fn the_kernel_is_reciprocal_across_layers_and_continuous_on_interfaces() {
    // G(r, r') = G(r', r) for a reciprocal medium; between different layers
    // that pins the transmitted coefficients against the source-layer ones.
    let m = medium(
        vec![
            layer(0.0, 5.0, EPS_SI),
            layer(5.0, 6.0, EPS_OX),
            layer(6.0, f64::INFINITY, EPS_AIR),
        ],
        true,
    );
    let pairs: &[(f64, f64, f64)] = &[
        (2.0, 5.5, 1.0),
        (0.3, 9.0, 2.0),
        (5.0, 0.2, 4.0),
        (2.5, 20.0, 0.5),
    ];
    for &(a, b, rho) in pairs {
        let (forward, backward) = (kernel(&m, a, b, rho), kernel(&m, b, a, rho));
        assert!(
            rel(forward, backward) < 1e-9,
            "({a}, {b}, {rho}): {forward} vs {backward}"
        );
    }
    // A point exactly on an interface belongs to either layer.
    let (above, below) = (
        kernel(&m, 5.0, 5.0 + 1e-12, 2.0),
        kernel(&m, 5.0, 5.0 - 1e-12, 2.0),
    );
    assert!(rel(above, below) < 1e-9, "{above} vs {below}");
    assert!(rel(kernel(&m, 5.0, 5.0, 2.0), above) < 1e-9);
}

#[test]
fn the_remainder_is_converged_under_quadrature_refinement() {
    // Halving every panel and increasing the truncation depth must not move
    // the kernel: what the default quadrature reports is the integral, not
    // an artifact of its grid. A 750 um wafer under a 3.75 um epi and a
    // 2 um oxide is the scale separation the log-spaced grid exists for.
    let wafer = medium(
        vec![
            layer(-755.75, -5.75, EPS_SI),
            layer(-5.75, -2.0, EPS_SI),
            layer(-2.0, 0.0, EPS_OX),
            layer(0.0, f64::INFINITY, EPS_AIR),
        ],
        true,
    );
    let fine = Quadrature {
        log_panel: 1.0,
        decay_panel: 1.0,
        truncation_depth: 32.0,
        lower_tail_fraction: 1e-6,
    };
    let other = slab();
    let cases: [(&LayeredMedium, f64, f64, f64); 9] = [
        (&wafer, 0.0, 0.0, 2.0),
        (&wafer, 0.0, 0.0, 60.0),
        (&wafer, -4.0, 1.0, 5.0),
        (&other, 1.0, 1.0, 5.0),
        (&other, 0.5, 0.5, 40.0),
        // Source and field at different heights: the remainder decays on
        // the faster `1/(L + 2 h_min)` scale.
        (&other, 0.0, 3.0, 2.0),
        (&other, 0.0, 3.0, 0.0),
        (&other, 2.0, -1.0, 1.0),
        (&other, 0.3, 0.9, 12.0),
    ];
    for &(m, zs, z, rho) in &cases {
        let default = kernel(m, zs, z, rho);
        let refined = m
            .greens_function_with(&fine, F_HZ, [0.0, 0.0, zs], [rho, 0.0, z])
            .expect("kernel")
            .total();
        assert!(
            rel(default, refined) < 1e-9,
            "({zs}, {z}, {rho}): {default} vs {refined}"
        );
    }
}

#[test]
fn invalid_media_frequencies_and_points_are_rejected() {
    let top_half_space = |layers: Vec<Layer>| LayeredMedium::new(layers, false).unwrap_err();
    assert!(top_half_space(vec![]).contains("at least one layer"));
    assert!(top_half_space(vec![layer(0.0, 1.0, EPS_OX)]).contains("+infinity"));
    assert!(LayeredMedium::new(
        vec![
            layer(f64::NEG_INFINITY, 0.0, EPS_SI),
            layer(0.2, f64::INFINITY, EPS_OX),
        ],
        false,
    )
    .unwrap_err()
    .contains("must sit directly on"));
    assert!(LayeredMedium::new(
        vec![
            layer(f64::NEG_INFINITY, 0.0, EPS_SI),
            layer(0.0, f64::INFINITY, 0.0)
        ],
        false,
    )
    .unwrap_err()
    .contains("finite and positive"));
    assert!(LayeredMedium::new(
        vec![layer(0.0, 2.0, EPS_OX), layer(2.0, f64::INFINITY, EPS_OX)],
        true
    )
    .is_ok());
    assert!(LayeredMedium::new(
        vec![
            layer(f64::NEG_INFINITY, 0.0, EPS_SI),
            layer(0.0, f64::INFINITY, EPS_OX)
        ],
        true,
    )
    .unwrap_err()
    .contains("ground plane needs a finite bottom face"));

    let m = slab();
    assert!(m
        .greens_function(0.0, [0.0, 0.0, 1.0], [1.0, 0.0, 1.0])
        .unwrap_err()
        .contains("positive frequency"));
    assert!(m
        .greens_function(F_HZ, [0.0, 0.0, 1.0], [0.0, 0.0, 1.0])
        .unwrap_err()
        .contains("coincide"));
    let grounded = medium(vec![layer(-1.0, f64::INFINITY, EPS_OX)], true);
    assert!(grounded
        .greens_function(F_HZ, [0.0, 0.0, -1.0], [1.0, 0.0, 0.0])
        .unwrap_err()
        .contains("below the ground plane"));
    let green = LayeredGreen {
        direct: Complex64::new(1.0, 0.0),
        images: Complex64::new(2.0, 1.0),
        remainder: Complex64::new(3.0, -1.0),
    };
    assert_eq!(green.total(), Complex64::new(6.0, 0.0));
}

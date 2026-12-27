//! Closed-form limits of the substrate eddy-current kernel (the executable
//! form of `docs/design/mom-validation.md`'s "Substrate eddy currents").

use num_complex::Complex64;

use super::{layer, medium, rel, Layer, LayeredMedium, EPS_OX, EPS_SI};
use crate::layered::eddy::EddyQuadrature;

pub(super) const LOOP_SIGMA: f64 = 1e4;

pub(super) fn conductive(z0_um: f64, z1_um: f64, sigma: f64) -> Layer {
    Layer {
        z0_um,
        z1_um,
        permittivity: 11.9,
        conductivity_s_per_m: sigma,
    }
}

/// Si half-space | oxide 0..2 | air, the substrate at `sigma`.
pub(super) fn wafer(sigma: f64, ground_plane: bool) -> LayeredMedium {
    medium(
        vec![
            conductive(f64::NEG_INFINITY, 0.0, sigma),
            layer(0.0, 2.0, EPS_OX),
            layer(2.0, f64::INFINITY, 1.0),
        ],
        ground_plane,
    )
}

fn numerical(
    m: &LayeredMedium,
    quadrature: &EddyQuadrature,
    frequency_hz: f64,
    zs: f64,
    z: f64,
    rho: f64,
) -> Complex64 {
    m.eddy_greens_numerical(quadrature, frequency_hz, [0.0, 0.0, zs], [rho, 0.0, z])
        .expect("kernel")
}

fn kernel(m: &LayeredMedium, frequency_hz: f64, zs: f64, z: f64, rho: f64) -> Complex64 {
    m.eddy_greens_function(frequency_hz, [0.0, 0.0, zs], [rho, 0.0, z])
        .expect("kernel")
}

#[test]
fn zero_conductivity_without_a_ground_plane_is_exactly_zero() {
    let m = wafer(0.0, false);
    for frequency_hz in [1e6, 1e9, 1e11] {
        for (zs, z, rho) in [(3.0_f64, 3.0, 0.0), (3.0, 1.0, 40.0), (1.0, 1.0, 7.0)] {
            assert_eq!(
                kernel(&m, frequency_hz, zs, z, rho),
                Complex64::new(0.0, 0.0)
            );
            assert_eq!(
                numerical(&m, &EddyQuadrature::DEFAULT, frequency_hz, zs, z, rho),
                Complex64::new(0.0, 0.0)
            );
        }
    }
}

#[test]
fn lossless_closed_forms_validate_inputs_before_returning() {
    let point = [0.0, 0.0, 1.0];
    let ungrounded = wafer(0.0, false);
    let error = ungrounded
        .eddy_greens_function(0.0, point, point)
        .unwrap_err();
    assert!(error.contains("positive frequency"), "{error}");

    let grounded = medium(vec![layer(0.0, f64::INFINITY, EPS_OX)], true);
    let error = grounded
        .eddy_greens_function(1e9, point, [0.0; 3])
        .unwrap_err();
    assert!(
        error.contains("field point") && error.contains("ground plane"),
        "{error}"
    );
}

#[test]
fn lossless_ground_plane_matches_the_closed_form_image() {
    // One lossless layer over the plane at 0, then the same space cut at
    // 6 and 12 um so that pairs cross layers.
    let inf = f64::INFINITY;
    let whole = medium(vec![layer(0.0, inf, EPS_OX)], true);
    let cut = medium(
        vec![
            layer(0.0, 6.0, EPS_OX),
            layer(6.0, 12.0, EPS_OX),
            layer(12.0, inf, EPS_OX),
        ],
        true,
    );
    for (m, frequency_hz) in [&whole, &cut]
        .into_iter()
        .flat_map(|m| [1e6, 1e9, 1e11].map(|f| (m, f)))
    {
        let points: [(f64, f64, f64); 12] = [
            (3.0_f64, 9.0, 0.0),
            (1.0_f64, 9.0, 0.0),
            (1.0_f64, 11.0, 0.0),
            (5.0_f64, 7.0, 0.0),
            (1.0_f64, 9.0, 20.0),
            (13.0_f64, 1.0, 20.0),
            (0.5_f64, 0.5, 0.0),
            (0.5_f64, 2.5, 0.0),
            (0.5_f64, 2.5, 30.0),
            (2.5_f64, 2.5, 500.0),
            (0.5_f64, 2.5, 500.0),
            (0.05_f64, 0.05, 0.0),
        ];
        for (zs, z, rho) in points {
            // Opposite current mirrored in the plane, a distance 2z below.
            let image: f64 = -1.0 / rho.hypot(zs + z);
            let value = kernel(m, frequency_hz, zs, z, rho);
            assert_eq!(value.im, 0.0);
            assert!(
                (value.re - image).abs() < 1e-12 * image.abs(),
                "{value} vs {image}"
            );
            for quadrature in [&EddyQuadrature::DEFAULT, &EddyQuadrature::REFINED] {
                let value = numerical(m, quadrature, frequency_hz, zs, z, rho);
                assert!(
                    (value.re - image).abs() < 1e-10 * image.abs(),
                    "{value:?} vs {image} at rho = {rho}, z = {zs}..{z}"
                );
                assert!(value.im.abs() < 1e-12 * image.abs());
            }
        }
    }
}

#[test]
fn a_conductive_half_space_runs_from_no_reflection_to_the_pec_image() {
    let (zs, z, rho) = (5.0, 5.0, 0.0);
    let image = -1.0 / (zs + z);
    let mut previous = 0.0;
    for sigma in [1.0, 1e2, 1e4, 1e6, 1e9, 1e12] {
        let value = kernel(&wafer(sigma, false), 1e9, zs, z, rho);
        // Z = j omega (mu0 / 4 pi) G: with Im G < 0 the loop resistance
        // grows, with Re G < 0 its flux shrinks -- dissipation, no gain.
        assert!(
            value.re < 0.0 && value.im < 0.0,
            "{value} at sigma = {sigma}"
        );
        // The loss grows first; the flux shift catches up towards the image.
        assert!(value.im >= value.re, "{value} at sigma = {sigma}");
        assert!(value.re < previous, "{value} at sigma = {sigma}");
        previous = value.re;
        assert!(value.re >= image - 1e-9 * image.abs());
    }
    // sigma -> inf: R(k) -> -1 at every k, the image of a plane at the surface.
    let value = kernel(&wafer(1e15, false), 1e9, zs, z, rho);
    assert!(
        (value.re - image).abs() < 1e-4 * image.abs(),
        "{value} vs {image}"
    );
}

#[test]
fn endpoints_in_a_conductive_layer_are_refused_by_both_entry_points() {
    // The precondition `fill.rs` checks for a mesh is the kernel's own: a
    // direct call with either endpoint inside the wafer is an error naming
    // it, where a finite value came out before.
    let m = wafer(LOOP_SIGMA, false);
    let (frequency_hz, rho) = (1e9, 1.0);
    let both = |zs: f64, z: f64| {
        [
            m.eddy_greens_function(frequency_hz, [0.0, 0.0, zs], [rho, 0.0, z])
                .unwrap_err(),
            m.eddy_greens_numerical(
                &EddyQuadrature::DEFAULT,
                frequency_hz,
                [0.0, 0.0, zs],
                [rho, 0.0, z],
            )
            .unwrap_err(),
        ]
    };
    for (zs, z, endpoint, other) in [
        (-5.0_f64, -5.0, "source", "field"),
        (-5.0, 1.0, "source", "field"),
        (1.0, -5.0, "field", "source"),
    ] {
        for error in both(zs, z) {
            assert!(
                error.contains(&format!("{endpoint} point at z = "))
                    && !error.contains(&format!("{other} point"))
                    && error.contains("conductive layer z = -inf..0 um (10000 S/m)"),
                "({zs}, {z}): {error}"
            );
        }
    }
    // A point exactly on an interface belongs to the layer above: the wafer
    // surface is in the oxide, so one endpoint there evaluates and both
    // there remain the singular case.
    kernel(&m, frequency_hz, 0.0, 1.0, rho);
    numerical(&m, &EddyQuadrature::DEFAULT, frequency_hz, 0.0, 1.0, rho);
    assert!(both(0.0, 0.0).iter().all(|e| e.contains("singular")));

    // The bottom face of a conductive slab is the slab's, not the lossless
    // layer's below it, whichever endpoint sits there.
    let slab = medium(
        vec![
            layer(f64::NEG_INFINITY, 0.0, EPS_SI),
            conductive(0.0, 2.0, LOOP_SIGMA),
            layer(2.0, f64::INFINITY, 1.0),
        ],
        false,
    );
    for (zs, z, endpoint) in [(0.0_f64, -1.0, "source"), (-1.0, 0.0, "field")] {
        let (source, field) = ([0.0, 0.0, zs], [rho, 0.0, z]);
        for error in [
            slab.eddy_greens_function(frequency_hz, source, field)
                .unwrap_err(),
            slab.eddy_greens_numerical(&EddyQuadrature::DEFAULT, frequency_hz, source, field)
                .unwrap_err(),
        ] {
            assert!(
                error.contains(&format!("{endpoint} point at z = 0 um"))
                    && error.contains("conductive layer z = 0..2 um (10000 S/m)"),
                "({zs}, {z}): {error}"
            );
        }
    }
}

#[test]
fn identical_conductive_layers_reproduce_one_layer_exactly() {
    // 2 um at sigma over 3 um at sigma is 5 um at sigma.
    let split = medium(
        vec![
            conductive(f64::NEG_INFINITY, -753.0, LOOP_SIGMA),
            conductive(-753.0, -750.0, LOOP_SIGMA),
            layer(-750.0, -748.0, EPS_OX),
            layer(-748.0, f64::INFINITY, 1.0),
        ],
        false,
    );
    let merged = medium(
        vec![
            conductive(f64::NEG_INFINITY, -750.0, LOOP_SIGMA),
            layer(-750.0, -748.0, EPS_OX),
            layer(-748.0, f64::INFINITY, 1.0),
        ],
        false,
    );
    for frequency_hz in [1e7, 1e9, 3e10] {
        for (zs, z, rho) in [
            (-749.0_f64, -749.0, 0.0),
            (-749.0, -749.0, 60.0),
            (-749.0, -747.0, 200.0),
        ] {
            let (a, b) = (
                kernel(&split, frequency_hz, zs, z, rho),
                kernel(&merged, frequency_hz, zs, z, rho),
            );
            assert!(
                rel(a, b) < 1e-9,
                "{a} vs {b} at {frequency_hz} Hz, rho = {rho}"
            );
        }
    }
}

/// `J1(x)`: the power series below 16 and DLMF 10.17.3-4 beyond, as
/// `sommerfeld::bessel_j0` does, with `mu = 4` in the coefficients.
fn bessel_j1(x: f64) -> f64 {
    if x >= 16.0 {
        let (mut p, mut q, mut d) = (1.0, 0.0, 1.0);
        for k in 1..=12 {
            d *= (4.0 - (2 * k - 1) as f64 * (2 * k - 1) as f64) / (k as f64 * 8.0 * x);
            if k % 2 == 0 {
                p += if (k / 2) % 2 == 0 { d } else { -d };
            } else {
                q += if ((k - 1) / 2) % 2 == 0 { d } else { -d };
            }
        }
        let omega = x - 3.0 * std::f64::consts::FRAC_PI_4;
        return (2.0 / (std::f64::consts::PI * x)).sqrt() * (p * omega.cos() - q * omega.sin());
    }
    let (mut term, mut sum) = (x / 2.0, x / 2.0);
    for m in 1..60 {
        term *= -(x * x / 4.0) / (m as f64 * (m + 1) as f64);
        sum += term;
        if term.abs() < 1e-18 * sum.abs() {
            break;
        }
    }
    sum
}

/// A circular filament loop of radius `a` over the half-space: the Dodd &
/// Deeds (1968) integral `j omega pi mu0 a^2 Int K(k) J1(ka)^2 dk`, with
/// `K` this kernel's spectrum at the loop's height.
fn loop_impedance_ohm(m: &LayeredMedium, frequency_hz: f64, a_um: f64, h_um: f64) -> Complex64 {
    let waves = m.eddy_waves(h_um, h_um);
    let omega = std::f64::consts::TAU * frequency_hz;
    let mu0 = 4.0e-7 * std::f64::consts::PI;
    let q: Vec<f64> = m
        .layers
        .iter()
        .map(|l| omega * mu0 * l.conductivity_s_per_m * 1e-12)
        .collect();
    // Midpoint rule in ln k out to k a = 60, where J1^2 has decayed and
    // the spectrum is down by exp(-2 h k).
    let (k0, k1, n) = (1e-9, 60.0 / a_um, 400_000_usize);
    let step = (k1 / k0).ln() / n as f64;
    let mut total = Complex64::new(0.0, 0.0);
    for i in 0..n {
        let k = k0 * (step * (i as f64 + 0.5)).exp();
        let j1 = bessel_j1(k * a_um);
        total += m.eddy_spectrum(k, &q, &waves) * (j1 * j1 * k * step);
    }
    Complex64::new(0.0, omega) * PI_MU0 * a_um * a_um * 1e-12 * total * 1e6
}

const PI_MU0: f64 = std::f64::consts::PI * 4.0e-7 * std::f64::consts::PI;

/// `Int_0^inf J1(x)^2 exp(-b x) / x^2 dx` by the trapezoid rule.
fn loop_shape(b: f64) -> f64 {
    let (n, x_max) = (2_000_000_usize, 80.0_f64);
    let step = x_max / n as f64;
    let f = |x: f64| {
        let j1 = if x < 1e-9 { x / 2.0 } else { bessel_j1(x) };
        j1 * j1 * (-b * x).exp() / (x * x)
    };
    (1..n)
        .map(|i| f(i as f64 * step))
        .sum::<f64>()
        .mul_add(step, 0.25 * step)
}

#[test]
fn a_loop_over_a_half_space_obeys_the_dodd_deeds_low_frequency_law() {
    // While k^2 >> omega mu0 sigma, R ~ -j omega mu0 sigma / (4 k^2) and
    // the loop's loss is w^2 mu0^2 sigma pi a^3 C(2 h / a) / 4, a pure
    // resistance: closed form, no eddy term in the reactance at this order.
    let (a, h) = (50.0, 0.5);
    for sigma in [1.0, 3.0] {
        let m = wafer(sigma, false);
        for frequency_hz in [1e6, 4e6] {
            let z = loop_impedance_ohm(&m, frequency_hz, a, h);
            let omega = std::f64::consts::TAU * frequency_hz;
            let mu0 = 4.0e-7 * std::f64::consts::PI;
            let expected = omega
                * omega
                * mu0
                * mu0
                * sigma
                * std::f64::consts::PI
                * (a * 1e-6).powi(3)
                * loop_shape(2.0 * h / a)
                / 4.0;
            assert!(z.im.abs() < 1e-3 * expected, "{z} vs {expected}");
            assert!(
                (z.re - expected).abs() < 1e-3 * expected,
                "{z} vs {expected} at sigma = {sigma}, f = {frequency_hz}"
            );
        }
    }
    // Weber-Schafheitlin: Int J1^2 / x^2 = 4 / (3 pi) at h = 0.
    assert!((loop_shape(0.0) - 4.0 / (3.0 * std::f64::consts::PI)).abs() < 1e-4);
    // Perfect conductor: the loop and its image, a pure inductance shift.
    let z = loop_impedance_ohm(&wafer(1e15, false), 1e8, a, h);
    assert!(z.im < 0.0 && z.re.abs() < 1e-3 * z.im.abs(), "{z}");
}

#[test]
fn a_two_layer_substrate_superposes_in_the_low_frequency_limit() {
    // 3 um at 1e4 S/m over a 1e2 S/m bulk. While each layer is thin
    // against its skin depth and the loop is small against its wavelength,
    // the loss is first order in every conductivity: the epi layer is the
    // bulk response of its own depth range, the bulk the response from its
    // top down. Both pieces are single-layer closed forms.
    let (a, h, t) = (50.0, 0.5, 3.0);
    let loss = |epi: f64, bulk: f64| {
        let m = medium(
            vec![
                conductive(f64::NEG_INFINITY, -t, bulk),
                conductive(-t, 0.0, epi),
                layer(0.0, 2.0, EPS_OX),
                layer(2.0, f64::INFINITY, 1.0),
            ],
            false,
        );
        loop_impedance_ohm(&m, 1e6, a, h).re
    };
    // A unit-conductivity half-space whose surface is `depth` below the
    // wafer surface: its response is the integral of the thin layers in it.
    let half = |depth: f64| {
        let mut layers = vec![conductive(f64::NEG_INFINITY, -depth, 1.0)];
        if depth > 0.0 {
            layers.push(layer(-depth, 0.0, EPS_SI));
        }
        layers.extend([layer(0.0, 2.0, EPS_OX), layer(2.0, f64::INFINITY, 1.0)]);
        let m = medium(layers, false);
        loop_impedance_ohm(&m, 1e6, a, h).re
    };
    let (near, deep) = (half(0.0), half(t));
    assert!(near > deep && deep > 0.0, "{near} vs {deep}");
    for (epi, bulk) in [(1e4, 1e2), (1e2, 1e4), (1e3, 1e3), (3e2, 3e2)] {
        let expected = loss(0.0, bulk) + epi * (near - deep);
        let actual = loss(epi, bulk);
        // The bulk enters exactly (its own response is not linear in
        // sigma); the thin epi layer adds its first-order sheet response.
        assert!(
            (actual - expected).abs() < 1e-3 * expected,
            "{actual} vs {expected} at epi = {epi}, bulk = {bulk}"
        );
    }
}

#[test]
fn the_numerical_kernel_is_converged_under_quadrature_refinement() {
    // The 3 um / 5 um stack of the identical-layer test with an oxide
    // above it: a layer transition inside the skin-depth transition.
    let m = medium(
        vec![
            conductive(f64::NEG_INFINITY, -753.0, LOOP_SIGMA),
            conductive(-753.0, -750.0, 100.0),
            layer(-750.0, -748.0, EPS_OX),
            layer(-748.0, f64::INFINITY, 1.0),
        ],
        false,
    );
    for frequency_hz in [1e7, 1e9, 1e11] {
        for (zs, z, rho) in [
            (-749.0_f64, -749.0, 0.0),
            (-749.0, -749.0, 0.3),
            (-749.0, -749.0, 60.0),
            (-749.0, -749.0, 5000.0),
            (-749.0, -747.0, 200.0),
            (-747.0, -749.0, 0.0),
        ] {
            let reference = numerical(&m, &EddyQuadrature::REFINED, frequency_hz, zs, z, rho);
            let value = numerical(&m, &EddyQuadrature::DEFAULT, frequency_hz, zs, z, rho);
            assert!(
                rel(value, reference) < 1e-9,
                "{value} vs {reference} at {frequency_hz} Hz, rho = {rho}"
            );
            assert_eq!(kernel(&m, frequency_hz, zs, z, rho), value);
        }
    }
}

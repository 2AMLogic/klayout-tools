//! Closed-form limits of the substrate eddy-current kernel (the executable
//! form of `docs/design/mom-validation.md`'s "Substrate eddy currents").

use num_complex::Complex64;

use super::{layer, medium, rel, Layer, LayeredMedium, EPS_OX, EPS_SI};
use crate::contract::{BoxRequest, ConductorRequest, FullWavePoint};
use crate::layered::eddy::attach_sweep;
use crate::layered::eddy::EddyQuadrature;

const SIGMA_SI: f64 = 1e4;

fn conductive(z0_um: f64, z1_um: f64, sigma: f64) -> Layer {
    Layer {
        z0_um,
        z1_um,
        permittivity: 11.9,
        conductivity_s_per_m: sigma,
    }
}

/// Si half-space | oxide 0..2 | air, the substrate at `sigma`.
fn wafer(sigma: f64, ground_plane: bool) -> LayeredMedium {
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
fn lossless_ground_plane_matches_the_closed_form_image() {
    // Conductors 0..1 and 2..3 in one lossless layer over the plane at 0.
    let m = medium(vec![layer(0.0, f64::INFINITY, EPS_OX)], true);
    for frequency_hz in [1e6, 1e9, 1e11] {
        let points: [(f64, f64, f64); 6] = [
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
            let value = kernel(&m, frequency_hz, zs, z, rho);
            assert_eq!(value.im, 0.0);
            assert!(
                (value.re - image).abs() < 1e-12 * image.abs(),
                "{value} vs {image}"
            );
            for quadrature in [&EddyQuadrature::DEFAULT, &EddyQuadrature::REFINED] {
                let value = numerical(&m, quadrature, frequency_hz, zs, z, rho);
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
fn identical_conductive_layers_reproduce_one_layer_exactly() {
    // 2 um at sigma over 3 um at sigma is 5 um at sigma.
    let split = medium(
        vec![
            conductive(f64::NEG_INFINITY, -753.0, SIGMA_SI),
            conductive(-753.0, -750.0, SIGMA_SI),
            layer(-750.0, -748.0, EPS_OX),
            layer(-748.0, f64::INFINITY, 1.0),
        ],
        false,
    );
    let merged = medium(
        vec![
            conductive(f64::NEG_INFINITY, -750.0, SIGMA_SI),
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
            conductive(f64::NEG_INFINITY, -753.0, SIGMA_SI),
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

fn bar(name: &str, [x0, y0, z0, x1, y1, z1]: [f64; 6]) -> ConductorRequest {
    ConductorRequest::from_boxes(
        name,
        vec![BoxRequest {
            x0_um: x0,
            y0_um: y0,
            z0_um: z0,
            x1_um: x1,
            y1_um: y1,
            z1_um: z1,
        }],
        None,
    )
}

/// The correction at `frequencies_hz` through the production path.
fn sweep(
    m: &LayeredMedium,
    conductors: &[ConductorRequest],
    frequencies_hz: &[f64],
    segment_size_um: f64,
) -> Vec<Vec<Vec<Complex64>>> {
    let points: Vec<FullWavePoint> = frequencies_hz
        .iter()
        .map(|&frequency_hz| FullWavePoint {
            frequency_hz,
            impedance_matrix_real_ohm: vec![],
            impedance_matrix_imag_ohm: vec![],
            characteristic_impedance_real_ohm: None,
            characteristic_impedance_imag_ohm: None,
            attenuation_np_per_m: None,
            phase_rad_per_m: None,
            s_parameters: None,
            substrate_impedance_real_ohm: None,
            substrate_impedance_imag_ohm: None,
        })
        .collect();
    let mut points = points;
    attach_sweep(&mut points, m, conductors, segment_size_um).expect("sweep");
    points
        .iter()
        .map(|point| {
            point
                .substrate_impedance_real_ohm
                .as_ref()
                .expect("correction")
                .iter()
                .zip(
                    point
                        .substrate_impedance_imag_ohm
                        .as_ref()
                        .expect("correction"),
                )
                .map(|(re, im)| {
                    re.iter()
                        .zip(im)
                        .map(|(r, i)| Complex64::new(*r, *i))
                        .collect()
                })
                .collect()
        })
        .collect()
}

#[test]
fn a_bar_over_a_lossless_ground_plane_sees_its_image() {
    // The thin-wire loop the bar closes with its image: M(l, 2 h) by the
    // parallel-filament formula, up to the axial Riemann sum.
    let m = medium(vec![layer(0.0, f64::INFINITY, EPS_OX)], true);
    let (length, h) = (100.0, 5.0);
    let conductors = [bar("bar", [0.0, 0.0, h - 1.0, length, 2.0, h + 1.0])];
    let mu0 = 4.0e-7 * std::f64::consts::PI;
    let d = 2.0 * h;
    let closed_form = mu0 / (2.0 * std::f64::consts::PI)
        * length
        * 1e-6
        * ((length / d).asinh() - (1.0 + (d / length).powi(2)).sqrt() + d / length);
    let mut previous = 0.0;
    for cells in [10, 20, 40] {
        let z = sweep(&m, &conductors, &[1e9], length / cells as f64)[0][0][0];
        assert_eq!(z.re, 0.0);
        let inductance = -z.im / (std::f64::consts::TAU * 1e9) * 1e9;
        let closed_form = closed_form * 1e9;
        let error = (inductance - closed_form).abs() / closed_form;
        assert!(
            error < 0.02,
            "{inductance} vs {closed_form} at {cells} cells"
        );
        assert!(error < previous || cells == 10, "{error} vs {previous}");
        previous = error;
    }
}

#[test]
fn a_square_loop_over_a_substrate_gains_resistance_and_loses_inductance() {
    // Four 100 um bars in a square, 5 um above the wafer, driven clockwise.
    let (length, h, t) = (100.0, 5.0, 2.0);
    let conductors = [
        bar("south", [0.0, 0.0, h, length, t, h + t]),
        bar("east", [length - t, t, h, length, length - t, h + t]),
        bar("north", [0.0, length - t, h, length, length, h + t]),
        bar("west", [0.0, t, h, t, length - t, h + t]),
    ];
    let signs = [1.0, 1.0, -1.0, -1.0];
    let loop_impedance = |z: &[Vec<Complex64>]| {
        signs
            .iter()
            .enumerate()
            .map(|(p, &sp)| {
                signs
                    .iter()
                    .enumerate()
                    .map(|(q, &sq)| sp * sq * z[p][q])
                    .sum::<Complex64>()
            })
            .sum::<Complex64>()
    };
    // Over a lossless plane the loop sees only its image: no resistance.
    let plane = medium(vec![layer(0.0, f64::INFINITY, EPS_OX)], true);
    let z = loop_impedance(&sweep(&plane, &conductors, &[1e9], 5.0)[0]);
    assert_eq!(z.re, 0.0);
    assert!(z.im < 0.0, "{z}");
    // Over 1e4 S/m silicon at low frequency the loss grows as f^2 sigma.
    let mut previous = Complex64::new(0.0, 0.0);
    for frequency_hz in [1e6, 2e6] {
        let z =
            loop_impedance(&sweep(&wafer(SIGMA_SI, false), &conductors, &[frequency_hz], 5.0)[0]);
        // First order in sigma the eddy currents are in quadrature: loss,
        // with the inductance shift only entering at second order.
        assert!(z.re > 0.0 && z.im < 0.0, "{z} at {frequency_hz} Hz");
        assert!(z.im.abs() < z.re.abs(), "{z} at {frequency_hz} Hz");
        if frequency_hz > 1e6 {
            let ratio = z.re / previous.re;
            assert!((ratio - 4.0).abs() < 0.05, "f^2 law: ratio {ratio}");
        }
        previous = z;
    }
    // Where the second-order terms are negligible the loop's loss is linear
    // in sigma (a single bar's own entry is not: it keeps the k -> 0 part
    // that the loop cancels).
    let a = loop_impedance(&sweep(&wafer(100.0, false), &conductors, &[1e6], 5.0)[0]);
    let b = loop_impedance(&sweep(&wafer(300.0, false), &conductors, &[1e6], 5.0)[0]);
    assert!((3.0 * a.re - b.re).abs() < 0.01 * b.re, "{a} vs {b}");
}

#[test]
fn vertical_bars_and_conductors_inside_a_conductive_layer_are_refused() {
    let points = |frequency_hz: f64| FullWavePoint {
        frequency_hz,
        impedance_matrix_real_ohm: vec![],
        impedance_matrix_imag_ohm: vec![],
        characteristic_impedance_real_ohm: None,
        characteristic_impedance_imag_ohm: None,
        attenuation_np_per_m: None,
        phase_rad_per_m: None,
        s_parameters: None,
        substrate_impedance_real_ohm: None,
        substrate_impedance_imag_ohm: None,
    };
    let via = bar("via", [0.0, 0.0, 1.0, 2.0, 2.0, 11.0]);
    let grounded = medium(vec![layer(0.0, f64::INFINITY, EPS_OX)], true);
    let error = attach_sweep(&mut [points(1e9)], &grounded, &[via], 1.0).unwrap_err();
    assert!(
        error.contains("along z") && error.contains("via"),
        "{error}"
    );

    let poly = bar("poly", [0.0, 0.0, -0.5, 50.0, 1.0, 0.5]);
    let error =
        attach_sweep(&mut [points(1e9)], &wafer(SIGMA_SI, false), &[poly], 5.0).unwrap_err();
    assert!(
        error.contains("inside the conductive layer") && error.contains("poly"),
        "{error}"
    );
    // Touching the surface is fine; the kernel itself refuses the surface.
    let touching = bar("touching", [0.0, 0.0, 0.0, 50.0, 1.0, 1.0]);
    attach_sweep(
        &mut [points(1e9)],
        &wafer(SIGMA_SI, false),
        &[touching],
        5.0,
    )
    .expect("touching");
    assert!(wafer(SIGMA_SI, false)
        .eddy_greens_function(1e9, [0.0, 0.0, 0.0], [1.0, 0.0, 0.0])
        .unwrap_err()
        .contains("singular"));
}

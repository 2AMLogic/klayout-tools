//! Closed-form limits of the substrate eddy-current kernel (the executable
//! form of `docs/design/mom-validation.md`'s "Substrate eddy currents").

use num_complex::Complex64;

use super::{layer, medium, rel, Layer, LayeredMedium, EPS_OX};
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

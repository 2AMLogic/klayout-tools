//! Transmitted-field regressions against analytic slab image series.

use num_complex::Complex64;

use super::{kernel, layer, medium, rel, Layer, EPS_AIR, EPS_OX, EPS_SI, F_HZ};

#[test]
fn cross_layer_source_near_ground_matches_the_grounded_slab_image_series() {
    let h = 6.0;
    let m = medium(
        vec![layer(0.0, h, EPS_OX), layer(h, f64::INFINITY, EPS_AIR)],
        true,
    );
    // Air sees the transmitted charge and its negative PEC mirror, with
    // each round trip between the air interface and the ground multiplying
    // their strength by -r. |r| < 0.6, so 100 pairs suffice.
    let r = (EPS_OX - EPS_AIR) / (EPS_OX + EPS_AIR);
    for (zs, z, rho) in [
        (0.01_f64, h, 100.0_f64),
        (0.1, h + 1.0, 100.0),
        (0.01, h, 0.0),
    ] {
        let expected = (0..100)
            .map(|n| {
                let d = 2.0 * n as f64 * h;
                (-r).powi(n) * (1.0 / rho.hypot(z - zs + d) - 1.0 / rho.hypot(z + zs + d))
            })
            .sum::<f64>()
            * 2.0
            / (EPS_OX + EPS_AIR);
        let expected = Complex64::new(expected, 0.0);
        let forward = kernel(&m, zs, z, rho);
        let backward = kernel(&m, z, zs, rho);
        let error = rel(forward, expected);
        let reciprocity_error = rel(forward, backward);
        println!("cross-layer ({zs}, {z}, {rho}): image series {error:.3e}, reciprocity {reciprocity_error:.3e}");
        assert!(error < 1e-8, "{forward} vs {expected}");
        assert!(reciprocity_error < 1e-8, "{forward} vs {backward}");
    }
}

#[test]
fn cross_layer_source_near_top_face_matches_the_lossy_slab_image_series() {
    let sigma = 10.0;
    let h = 2.0;
    let m = medium(
        vec![
            Layer {
                conductivity_s_per_m: sigma,
                ..layer(f64::NEG_INFINITY, 0.0, EPS_SI)
            },
            layer(0.0, h, EPS_OX),
            layer(h, f64::INFINITY, EPS_AIR),
        ],
        false,
    );
    // Into the Si half-space, the oxide slab's direct and top-reflected
    // images share a transmission factor and repeat every 2h. Here the
    // bottom reflection and round-trip ratio are complex.
    let silicon = Complex64::new(
        EPS_SI,
        -sigma / (std::f64::consts::TAU * F_HZ * crate::solver::EPS0_SI),
    );
    let bottom = (EPS_OX - silicon) / (EPS_OX + silicon);
    let top = (EPS_OX - EPS_AIR) / (EPS_OX + EPS_AIR);
    for (zs, z, rho) in [(h - 0.001, -0.01_f64, 0.0_f64), (h - 0.001, -0.01, 100.0)] {
        let expected = (0..100)
            .map(|n| {
                let d = 2.0 * n as f64 * h;
                (bottom * top).powi(n)
                    * (1.0 / rho.hypot(zs - z + d) + top / rho.hypot(2.0 * h - zs - z + d))
            })
            .sum::<Complex64>()
            * 2.0
            / (EPS_OX + silicon);
        let forward = kernel(&m, zs, z, rho);
        let backward = kernel(&m, z, zs, rho);
        let error = rel(forward, expected);
        let reciprocity_error = rel(forward, backward);
        println!("cross-layer ({zs}, {z}, {rho}): image series {error:.3e}, reciprocity {reciprocity_error:.3e}");
        assert!(error < 1e-8, "{forward} vs {expected}");
        assert!(reciprocity_error < 1e-8, "{forward} vs {backward}");
    }
}

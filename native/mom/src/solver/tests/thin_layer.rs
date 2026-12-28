//! Image-series references for a conductor on a layer much thinner than a
//! panel (#10662).
//!
//! Each stack's Green's function is its closed-form image series: no
//! Sommerfeld integral, no remainder, so the reference never shares the
//! production self term. The self term is the exact radial average of the
//! series; the mutual terms keep the production discretisation (order-4
//! symmetrised near field, centroid far field), which isolates the
//! production self term in the comparison.
//! `examples/em/layered_capacitance/thin_layer_reference.py` is the fully
//! analytic form of the same references.

use std::collections::HashMap;

use num_complex::Complex64;

use super::layered_limit::square_arc;
use super::*;
use crate::layered::LayeredMedium;

fn relative_error(value: f64, reference: f64) -> f64 {
    (value - reference).abs() / reference.abs()
}

/// The complex relative permittivity `eps_r - j sigma / (omega eps0)` of a
/// conductive layer at `F_HZ`.
fn lossy(permittivity: f64, sigma: f64) -> Complex64 {
    Complex64::new(
        permittivity,
        -sigma / (std::f64::consts::TAU * F_HZ * EPS0_SI),
    )
}

/// A zero-thickness square pad of side `side` at `z`.
fn square_pad(side: f64, z: f64) -> ConductorRequest {
    ConductorRequest::from_boxes(
        "pad".to_string(),
        vec![BoxRequest {
            x0_um: 0.0,
            y0_um: 0.0,
            x1_um: side,
            y1_um: side,
            z0_um: z,
            z1_um: z,
        }],
        None,
    )
}

/// `Int f(rho) l(rho) d rho / area` over the square of half side `half`
/// (`l` = [`square_arc`]) by composite order-8 Gauss-Legendre on 512 pieces
/// of `[0, half]` and 512 of `[half, half sqrt 2]`: a fixed, uniform grid
/// forty times finer than the narrowest image of the fixtures below.
fn fine_radial_average(half: f64, f: &impl Fn(f64) -> Complex64) -> Complex64 {
    let piece = |a: f64, b: f64| -> Complex64 {
        let step = (b - a) / 512.0;
        (0..512)
            .map(|i| {
                let mid = a + step * (i as f64 + 0.5);
                GL8_NODES
                    .iter()
                    .zip(&GL8_WEIGHTS)
                    .map(|(x, w)| {
                        let rho = mid + 0.5 * step * x;
                        w * f(rho) * square_arc(half, rho)
                    })
                    .sum::<Complex64>()
                    * (0.5 * step)
            })
            .sum()
    };
    (piece(0.0, half) + piece(half, half * std::f64::consts::SQRT_2)) / (4.0 * half * half)
}

/// The production order-4 panel average of a radial `kernel` at `field`.
fn radial_average4(
    kernel: &impl Fn(f64) -> Complex64,
    field: [f64; 3],
    source: &Panel,
) -> Complex64 {
    let mut total = Complex64::default();
    for (w_xi, &xi) in GL4_WEIGHTS.iter().zip(&GL4_NODES) {
        for (w_eta, &eta) in GL4_WEIGHTS.iter().zip(&GL4_NODES) {
            total += w_xi * w_eta * kernel(distance(&field, &point_on_panel(source, xi, eta)));
        }
    }
    total / 4.0
}

/// The Maxwell capacitance in femtofarads of the one conductor made of the
/// horizontal `panels`, for a Green's function given as the image series
/// `images`: `(c, L)` adds `c / sqrt(rho^2 + L^2)`. The self term is the
/// exact radial average of the series; the mutual terms keep the production
/// discretisation (order-4 symmetrised near field, centroid far field), so
/// the comparison isolates the production self term.
fn image_series_capacitance(panels: &[Panel], images: &[(Complex64, f64)]) -> Complex64 {
    let kernel = |rho: f64| {
        images
            .iter()
            .map(|(c, l)| c / rho.hypot(*l))
            .sum::<Complex64>()
    };
    let mut diagonals: HashMap<u64, Complex64> = HashMap::new();
    let mut p = DMatrix::zeros(panels.len(), panels.len());
    for (i, a) in panels.iter().enumerate() {
        let [u, v] = a.side_vectors;
        assert!(
            (norm3(&u) - norm3(&v)).abs() <= 1e-12 * norm3(&u),
            "the radial reference integrates over the square: square panels only"
        );
        let half = 0.5 * a.area_um2.sqrt();
        p[(i, i)] = *diagonals
            .entry(half.to_bits())
            .or_insert_with(|| fine_radial_average(half, &kernel));
        for (j, b) in panels[..i].iter().enumerate() {
            let value = if panels_are_near_field(a, b) {
                0.5 * (radial_average4(&kernel, a.center, b)
                    + radial_average4(&kernel, b.center, a))
            } else {
                kernel(distance(&a.center, &b.center))
            };
            p[(i, j)] = value;
            p[(j, i)] = value;
        }
    }
    let ones = DVector::from_element(panels.len(), Complex64::new(1.0, 0.0));
    let q = p
        .lu()
        .solve(&ones)
        .expect("a nonsingular image series matrix");
    q.sum() * (4.0 * std::f64::consts::PI * EPS0_SI * 1e9)
}

/// The image series of a unit charge at `zs` in the half-space `eps_top`
/// over a slab `0..h` of `eps_slab` on a ground plane, seen at `z >= h`:
/// the spectral bottom reflection `(-r - E)/(1 + r E)` in powers of the
/// slab bounce `E = exp(-2 k h)`, `r = (eps_slab - eps_top)/(eps_slab +
/// eps_top)`. With `r = 5/7`, 100 bounces leave `2e-15`.
fn grounded_slab_images_from_above(
    eps_slab: f64,
    eps_top: f64,
    h: f64,
    zs: f64,
    z: f64,
) -> Vec<(Complex64, f64)> {
    let r = (eps_slab - eps_top) / (eps_slab + eps_top);
    let mut images = vec![(Complex64::new(1.0 / eps_top, 0.0), (z - zs).abs())];
    for n in 0..100 {
        let coefficient = if n == 0 {
            -r
        } else {
            (r * r - 1.0) * (-r).powi(n - 1)
        };
        images.push((
            Complex64::new(coefficient / eps_top, 0.0),
            zs + z - 2.0 * h + 2.0 * n as f64 * h,
        ));
    }
    images
}

/// The image series of a unit charge inside that slab (`0 < zs < h`), seen
/// at `z` inside it too: the ground image `-1`, the top reflection `r` and
/// their round trip `-r` repeat with every bounce `(-r)^n`.
fn grounded_slab_images_inside(
    eps_slab: f64,
    eps_top: f64,
    h: f64,
    zs: f64,
    z: f64,
) -> Vec<(Complex64, f64)> {
    let r = (eps_slab - eps_top) / (eps_slab + eps_top);
    let d = (z - zs).abs();
    let mut images = Vec::new();
    for n in 0..100 {
        let q = Complex64::new((-r).powi(n) / eps_slab, 0.0);
        let bounce = 2.0 * n as f64 * h;
        images.push((q, d + bounce));
        images.push((-q, z + zs + bounce));
        images.push((q * r, 2.0 * h - z - zs + bounce));
        images.push((-q * r, 2.0 * h - d + bounce));
    }
    images
}

/// A unit charge at `zs` in the oxide over a half-space of complex
/// permittivity `eps_below`: the textbook image
/// `K = (eps_ox - eps_below)/(eps_ox + eps_below)` at the mirror point.
fn half_space_images(eps_ox: f64, eps_below: Complex64, zs: f64, z: f64) -> Vec<(Complex64, f64)> {
    let eps_ox = Complex64::new(eps_ox, 0.0);
    vec![
        (1.0 / eps_ox, (z - zs).abs()),
        ((eps_ox - eps_below) / (eps_ox + eps_below) / eps_ox, z + zs),
    ]
}

#[test]
fn a_single_panel_on_a_thin_layer_over_a_plane_keeps_the_plane_in_its_self_term() {
    // #10662's one-panel case: a 1 um panel on a 0.05 um eps 6 layer over a
    // PEC plane, air above. The plane's image reaches the panel through
    // the layer, so it lives in the kernel's remainder, only as wide as
    // the layer; the self term must still integrate it. The reference is
    // the closed-form image series of the grounded slab. Before the fix the
    // order-4 rule stepped over the image and gave 0.645 fF.
    let panels = discretize(&[square_pad(1.0, 0.05)], 1.0).unwrap();
    let medium = LayeredMedium::new(
        vec![layer(0.0, 0.05, 6.0), layer(0.05, f64::INFINITY, 1.0)],
        true,
    )
    .expect("valid medium");
    let (production, _) = super::shunt::solve(&medium, &panels, 1, &[]).unwrap();
    let reference = image_series_capacitance(
        &panels,
        &grounded_slab_images_from_above(6.0, 1.0, 0.05, 0.05, 0.05),
    )
    .re;
    let error = relative_error(production[0][0], reference);
    println!(
        "one panel on a 0.05 um layer: production {:.9} fF, image series {reference:.9} fF, relative error {error:.3e}",
        production[0][0]
    );
    assert!(
        error < 1e-6,
        "production {:.9} vs image series {reference:.9} fF",
        production[0][0]
    );
    assert!(
        relative_error(production[0][0], 1.079) < 0.01,
        "the issue reports 1.079 fF"
    );
}

#[test]
fn a_pad_on_a_thin_layer_over_a_plane_matches_the_image_series_whatever_sits_above() {
    // The 8 x 8 um pad of #10662, 64 one-um panels 0.05 um above a PEC
    // plane, on top of the eps 6 layer: 41.02 fF in air and 54.93 fF under
    // eps 5.99 before the fix, against 68.30 and 69.84 fF.
    let panels = discretize(&[square_pad(8.0, 0.05)], 1.0).unwrap();
    assert_eq!(panels.len(), 64);
    for (label, eps_above, reported) in [("air", 1.0, 68.30), ("eps 5.99", 5.99, 69.84)] {
        let medium = LayeredMedium::new(
            vec![layer(0.0, 0.05, 6.0), layer(0.05, f64::INFINITY, eps_above)],
            true,
        )
        .expect("valid medium");
        let (production, _) = super::shunt::solve(&medium, &panels, 1, &[]).unwrap();
        let reference = image_series_capacitance(
            &panels,
            &grounded_slab_images_from_above(6.0, eps_above, 0.05, 0.05, 0.05),
        )
        .re;
        let error = relative_error(production[0][0], reference);
        println!(
            "8 um pad on a 0.05 um layer, {label} above: production {:.9} fF, image series {reference:.9} fF, relative error {error:.3e}",
            production[0][0]
        );
        assert!(
            error < 1e-6,
            "{label} above: production {:.9} vs image series {reference:.9} fF",
            production[0][0]
        );
        assert!(
            relative_error(production[0][0], reported) < 0.01,
            "{label} above: reported {reported} fF"
        );
    }
}

#[test]
fn a_pad_inside_the_layer_keeps_its_grounded_capacitance() {
    // The control of #10662: the same pad 0.05 um above the plane but
    // inside the 1 um layer sees the ground image on its own closed-form
    // path, so it never had the defect and must not move: 69.31 fF.
    let panels = discretize(&[square_pad(8.0, 0.05)], 1.0).unwrap();
    let medium = LayeredMedium::new(
        vec![layer(0.0, 1.0, 6.0), layer(1.0, f64::INFINITY, 1.0)],
        true,
    )
    .expect("valid medium");
    let (production, _) = super::shunt::solve(&medium, &panels, 1, &[]).unwrap();
    let reference = image_series_capacitance(
        &panels,
        &grounded_slab_images_inside(6.0, 1.0, 1.0, 0.05, 0.05),
    )
    .re;
    let error = relative_error(production[0][0], reference);
    println!(
        "8 um pad inside a 1 um layer: production {:.9} fF, image series {reference:.9} fF, relative error {error:.3e}",
        production[0][0]
    );
    assert!(
        error < 1e-6,
        "production {:.9} vs image series {reference:.9} fF",
        production[0][0]
    );
    assert!(
        relative_error(production[0][0], 69.31) < 0.01,
        "the issue reports 69.31 fF"
    );
}

#[test]
fn a_pad_on_a_thin_oxide_over_silicon_matches_the_lossy_image() {
    // #10662's lossy table: the pad on top of a `t` um oxide (eps 3.9, also
    // above) over silicon (eps 11.9, sigma) at 1 GHz. The substrate is one
    // interface, so the exact kernel is a single complex image `2 t` below
    // the pad; the production stack carries it through a layer bounce
    // instead. Before the fix the last three rows gave 35.71, 45.36 and
    // 13.27 fF. The 1% is the issue's acceptance band; its 8.99 fF for
    // 10 S/m is the eps 11.9 value (11.7 gives 8.97 fF).
    for (sigma, t, reported) in [
        (1000.0, 0.2, 12.31),
        (1000.0, 0.1, 23.32),
        (1000.0, 0.05, 45.38),
        (1000.0, 0.02, 111.48),
        (10.0, 0.02, 8.99),
    ] {
        let silicon = lossy(11.9, sigma);
        let panels = discretize(&[square_pad(8.0, t)], 1.0).unwrap();
        let medium = LayeredMedium::new(
            vec![
                Layer {
                    z0_um: f64::NEG_INFINITY,
                    z1_um: 0.0,
                    permittivity: 11.9,
                    conductivity_s_per_m: sigma,
                },
                layer(0.0, t, 3.9),
                layer(t, f64::INFINITY, 3.9),
            ],
            false,
        )
        .expect("valid medium");
        let (_, sweep) = super::shunt::solve(&medium, &panels, 1, &[F_HZ]).unwrap();
        let production = sweep[0].capacitance_matrix_real_ff[0][0];
        let reference =
            image_series_capacitance(&panels, &half_space_images(3.9, silicon, t, t)).re;
        let error = relative_error(production, reference);
        println!(
            "8 um pad on a {t} um oxide over sigma = {sigma} S/m Si: production Re C* {production:.9} fF, image {reference:.9} fF, relative error {error:.3e}",
        );
        assert!(
            error < 1e-6,
            "sigma {sigma}, t {t}: production {production:.9} vs image {reference:.9} fF"
        );
        assert!(
            relative_error(production, reported) < 0.01,
            "sigma {sigma}, t {t}: reported {reported} fF"
        );
    }
}

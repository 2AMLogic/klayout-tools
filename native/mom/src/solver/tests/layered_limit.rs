//! Same-mesh capacitance comparisons between the production homogeneous
//! fill and fills built on the layered Green's function (#10058).
//!
//! The layered fill is the production homogeneous fill in each source
//! panel's layer permittivity plus a correction (the layered kernel's image
//! charges and Sommerfeld remainder): panel-integrated with the production
//! order-4 rule and symmetrised in the near field, taken at centroids in the
//! far field, and averaged over the panel in polar coordinates for the self
//! term (the kernel is radial about the panel centre). Identical lossless
//! layers therefore reproduce the production matrix exactly -- the
//! closed-form limit #10057 asks for -- and a ground plane reproduces the
//! image-charge fill, which pins the correction quadrature itself.

use super::*;
use crate::layered::{Layer, LayeredMedium};

const F_HZ: f64 = 1.0e9;
const GL8_NODES: [f64; 8] = [
    -0.960_289_856_497_536_3,
    -0.796_666_477_413_626_7,
    -0.525_463_096_128_398_2,
    -0.183_434_642_495_649_8,
    0.183_434_642_495_649_8,
    0.525_463_096_128_398_2,
    0.796_666_477_413_626_7,
    0.960_289_856_497_536_3,
];
const GL8_WEIGHTS: [f64; 8] = [
    0.101_228_536_290_376_3,
    0.222_381_034_453_374_5,
    0.313_706_645_877_887_3,
    0.362_683_783_378_362,
    0.362_683_783_378_362,
    0.313_706_645_877_887_3,
    0.222_381_034_453_374_5,
    0.101_228_536_290_376_3,
];

fn layer(z0_um: f64, z1_um: f64, permittivity: f64) -> Layer {
    Layer {
        z0_um,
        z1_um,
        permittivity,
        conductivity_s_per_m: 0.0,
    }
}

/// The layered kernel's non-singular part (images + remainder) in the
/// as-if-metres potential units of [`build_potential_matrix`].
fn correction(medium: &LayeredMedium, source: [f64; 3], field: [f64; 3]) -> f64 {
    let g = medium.greens_function(F_HZ, source, field).expect("kernel");
    assert!(
        g.images.im == 0.0 && g.remainder.im == 0.0,
        "the real harness covers lossless media only: {g:?}"
    );
    (g.images.re + g.remainder.re) / (4.0 * std::f64::consts::PI * EPS0_SI)
}

/// The potential-coefficient matrix for panels in a medium whose relative
/// permittivity at `panel` is `permittivity(panel)`, plus the
/// `correction(field, source)` kernel -- the production homogeneous fill
/// (bitwise, when the permittivity is uniform and the correction zero).
fn fill_with_correction(
    panels: &[Panel],
    permittivity: &impl Fn(&Panel) -> f64,
    correction: &impl Fn([f64; 3], [f64; 3]) -> f64,
) -> DMatrix<f64> {
    let n = panels.len();
    let eps = |panel: &Panel| EPS0_SI * permittivity(panel);
    let greens = |panel: &Panel| 1.0 / (4.0 * std::f64::consts::PI * eps(panel));
    let mut p = DMatrix::<f64>::zeros(n, n);
    for i in 0..n {
        let a = &panels[i];
        p[(i, i)] = self_term_ln1p_sqrt2() / (std::f64::consts::PI * eps(a) * a.area_um2.sqrt())
            + polar_average(a, &|rho| {
                correction([a.center[0] + rho, a.center[1], a.center[2]], a.center)
            });
        for j in (i + 1)..n {
            let b = &panels[j];
            let near = panels_are_near_field(a, b);
            // Each side's centroid against the other panel, the other
            // panel's layer carrying its own permittivity.
            let direct = if near {
                greens(b) * panel_pair_near_field_kernel(a, b)
            } else {
                greens(b) * (1.0 / distance(&a.center, &b.center))
            };
            let layered = if near {
                0.5 * (average(correction, a.center, b) + average(correction, b.center, a))
            } else {
                correction(a.center, b.center)
            };
            p[(i, j)] = direct + layered;
            p[(j, i)] = direct + layered;
        }
    }
    p
}

/// The production order-4 panel average of a general `kernel` at `field`
/// over `source` (the collocation form of `panel_source_potential_average`
/// for a kernel other than `1/r`).
fn average(kernel: &impl Fn([f64; 3], [f64; 3]) -> f64, field: [f64; 3], source: &Panel) -> f64 {
    let mut total = 0.0;
    for (w_xi, &xi) in GL4_WEIGHTS.iter().zip(&GL4_NODES) {
        for (w_eta, &eta) in GL4_WEIGHTS.iter().zip(&GL4_NODES) {
            total += w_xi * w_eta * kernel(field, point_on_panel(source, xi, eta));
        }
    }
    total / 4.0
}

/// Average of a radial kernel `f(rho)` over the panel in polar
/// coordinates, `Int f(rho) l(rho) d rho / area`, with `l` the arc of the
/// circle of radius `rho` inside the equivalent square (a kink at half a
/// side, so two Gauss-Legendre pieces).
fn polar_average(panel: &Panel, f: &impl Fn(f64) -> f64) -> f64 {
    let side = panel.area_um2.sqrt();
    let arc = |rho: f64| {
        if rho <= 0.5 * side {
            std::f64::consts::TAU * rho
        } else {
            std::f64::consts::TAU * rho - 8.0 * rho * (0.5 * side / rho).acos()
        }
    };
    let piece = |a: f64, b: f64| {
        let half = 0.5 * (b - a);
        GL8_NODES
            .iter()
            .zip(&GL8_WEIGHTS)
            .map(|(x, w)| {
                let rho = a + half * (x + 1.0);
                w * f(rho) * arc(rho)
            })
            .sum::<f64>()
            * half
    };
    (piece(0.0, 0.5 * side) + piece(0.5 * side, panel_circumradius_um(panel))) / panel.area_um2
}

fn worst_relative(a: &[Vec<f64>], b: &[Vec<f64>]) -> f64 {
    a.iter()
        .flatten()
        .zip(b.iter().flatten())
        .map(|(x, y)| (x - y).abs() / y.abs())
        .fold(0.0, f64::max)
}

fn layered_fill(panels: &[Panel], medium: &LayeredMedium) -> DMatrix<f64> {
    fill_with_correction(
        panels,
        &|panel| medium.permittivity_at(panel.center[2]),
        &|source, field| correction(medium, source, field),
    )
}

#[test]
fn identical_layers_reproduce_the_homogeneous_capacitance_on_the_same_mesh() {
    // The closed-form limit #10057 asks for, at the solver level: a stack of
    // identical lossless layers without a ground plane must give the
    // homogeneous capacitance on the same panel mesh. Fixture and tolerance
    // are the existing ones of
    // `iterative_solve_matches_direct_lu_solve_through_the_public_api`
    // (two 10x10 um plates 1 um apart, 0.5 um panels, rel 1e-8).
    let conductors = vec![plate("top", 1.0), plate("bottom", 0.0)];
    let panels = discretize(&conductors, 0.5).unwrap();
    let reference = solve_capacitance_matrix_ff(&panels, 2, 3.9).unwrap();
    let medium = LayeredMedium::new(
        vec![
            layer(f64::NEG_INFINITY, 0.4, 3.9),
            layer(0.4, 0.6, 3.9),
            layer(0.6, f64::INFINITY, 3.9),
        ],
        false,
    )
    .expect("valid medium");
    let (production, sweep) = super::shunt::solve(&medium, &panels, 2, &[]).unwrap();
    assert!(sweep.is_empty());
    assert!(worst_relative(&production, &reference) < 1e-8);
    let layered = layered_fill(&panels, &medium);
    // Nothing to reflect: the layered fill is the production fill.
    assert_eq!(layered, build_potential_matrix(&panels, EPS0_SI * 3.9));
    let worst = worst_relative(&capacitance_from_matrix(&panels, 2, &layered), &reference);
    println!("identical layers vs homogeneous, same mesh: worst entry movement {worst:.3e}");
    assert!(worst < 1e-8, "worst entry movement {worst:.3e}");
}

#[test]
fn a_ground_plane_under_identical_layers_matches_the_image_charge_fill() {
    // The same harness on the grounded limit: the layered kernel must
    // reproduce the closed-form image-charge fill `1/r - 1/r_image` in the
    // same quadrature, which is what validates the correction's panel
    // integrals (self term in polar form, near field symmetrised). One
    // grounded layer first (its image is exact and needs no integration),
    // then the oxide split in two over the plane: the ground is then seen
    // through a layer bounce, so the correction carries a Sommerfeld
    // remainder too -- at 2.5 um panels, since every far pair integrates it.
    let image_fill = |panels: &[Panel]| {
        fill_with_correction(panels, &|_| 3.9, &|source, field| {
            let mirrored = [source[0], source[1], -2.0 - source[2]];
            -1.0 / (3.9 * 4.0 * std::f64::consts::PI * EPS0_SI * distance(&field, &mirrored))
        })
    };
    let conductors = vec![plate("top", 1.0), plate("bottom", 0.0)];
    for (label, panel_size, layers) in [
        (
            "one grounded layer",
            1.0,
            vec![layer(-1.0, f64::INFINITY, 3.9)],
        ),
        (
            "ground seen through a layer bounce",
            2.5,
            vec![
                layer(-1.0, 0.5, 3.9),
                layer(0.5, 1.5, 3.9),
                layer(1.5, f64::INFINITY, 3.9),
            ],
        ),
    ] {
        let panels = discretize(&conductors, panel_size).unwrap();
        let medium = LayeredMedium::new(layers, true).expect("valid medium");
        let (a, b) = (
            capacitance_from_matrix(&panels, 2, &layered_fill(&panels, &medium)),
            capacitance_from_matrix(&panels, 2, &image_fill(&panels)),
        );
        let (production, _) = super::shunt::solve(&medium, &panels, 2, &[]).unwrap();
        let production_error = worst_relative(&production, &b);
        println!("{label}: production vs polar-integrated image reference {production_error:.3e}");
        assert!(production_error < 1e-4);
        let worst = worst_relative(&a, &b);
        println!("{label}: layered kernel vs image-charge fill, same mesh, worst entry movement {worst:.3e}");
        assert!(worst < 1e-9, "{label}: worst entry movement {worst:.3e}");
        // The ground plane must actually matter, or the comparison pins
        // nothing.
        let ungrounded = solve_capacitance_matrix_ff(&panels, 2, 3.9).unwrap();
        assert!(worst_relative(&a, &ungrounded) > 0.1, "{label}");
    }
}

//! The self term of a long, narrow panel, over its own rectangle (#10895).
//!
//! The fill used to give every panel the self term of the square of equal
//! area, whose average potential is several times a long rectangle's, so a
//! strip meshed along its length kept a fraction of its charge. The
//! references here do not lean on the production closed form where they
//! check it: [`polar_reference`] integrates the same kernel in polar
//! coordinates, and the end-to-end fills take every entry from
//! [`rectangle_potential`], the corner formula for a charged rectangle.

use std::f64::consts::{FRAC_PI_2, PI, SQRT_2};

use approx::assert_relative_eq;
use num_complex::Complex64;

use super::*;
use crate::layered::LayeredMedium;
use crate::solver::{rectangle, shunt};

/// The order-8 Gauss-Legendre rule on `[lo, hi]`.
fn gl8(f: &impl Fn(f64) -> f64, lo: f64, hi: f64) -> f64 {
    let half = 0.5 * (hi - lo);
    GL8_NODES
        .iter()
        .zip(&GL8_WEIGHTS)
        .map(|(x, w)| w * f(lo + half * (x + 1.0)))
        .sum::<f64>()
        * half
}

/// `Int f` over `[lo, hi]`: the rule on each half once they agree with the
/// whole to `1e-14` relative.
fn gl8_adaptive(f: &impl Fn(f64) -> f64, lo: f64, hi: f64, depth: usize) -> f64 {
    let mid = 0.5 * (lo + hi);
    let (whole, left, right) = (gl8(f, lo, hi), gl8(f, lo, mid), gl8(f, mid, hi));
    let halves = left + right;
    if (halves - whole).abs() <= 1e-14 * whole.abs() || depth == 0 {
        halves
    } else {
        gl8_adaptive(f, lo, mid, depth - 1) + gl8_adaptive(f, mid, hi, depth - 1)
    }
}

/// The area average of `1 / sqrt(rho^2 + h^2)` over the rectangle of half
/// sides `a <= b`, in polar coordinates about its centre: the radial
/// integral out to the boundary is closed form, the angular one runs over
/// the first quadrant, which the other three repeat.
fn polar_reference(a: f64, b: f64, h: f64) -> f64 {
    let reach = |r: f64| r * r / ((r * r + h * h).sqrt() + h);
    let corner = (b / a).atan();
    (gl8_adaptive(&|theta| reach(a / theta.cos()), 0.0, corner, 60)
        + gl8_adaptive(&|theta| reach(b / theta.sin()), corner, FRAC_PI_2, 60))
        / (a * b)
}

/// `Int_0^x Int_0^y ds dt / sqrt(s^2 + t^2 + h^2)`, odd in each of `x`, `y`.
fn corner(x: f64, y: f64, h: f64) -> f64 {
    let (ax, ay) = (x.abs(), y.abs());
    let value = if ax == 0.0 || ay == 0.0 {
        0.0
    } else if h == 0.0 {
        ax * (ay / ax).asinh() + ay * (ax / ay).asinh()
    } else {
        let r = (ax * ax + ay * ay + h * h).sqrt();
        ax * (ay / ax.hypot(h)).asinh() + ay * (ax / ay.hypot(h)).asinh()
            - h * (ax * ay).atan2(h * r)
    };
    if (x < 0.0) != (y < 0.0) {
        -value
    } else {
        value
    }
}

/// The potential of unit charge spread uniformly over the panel's rectangle,
/// at `field`: the rectangle's pieces in the four quadrants about the field
/// point, each a corner sum of [`corner`], divided by the area.
fn rectangle_potential(panel: &Panel, field: [f64; 3]) -> f64 {
    let [u, v] = panel.side_vectors;
    let (lu, lv) = (norm3(&u), norm3(&v));
    let unit = |w: [f64; 3], l: f64| [w[0] / l, w[1] / l, w[2] / l];
    let (e1, e2) = (unit(u, lu), unit(v, lv));
    let e3 = [
        e1[1] * e2[2] - e1[2] * e2[1],
        e1[2] * e2[0] - e1[0] * e2[2],
        e1[0] * e2[1] - e1[1] * e2[0],
    ];
    let d = [
        field[0] - panel.center[0],
        field[1] - panel.center[1],
        field[2] - panel.center[2],
    ];
    let local = |e: [f64; 3]| d[0] * e[0] + d[1] * e[1] + d[2] * e[2];
    let (x, y, h) = (local(e1), local(e2), local(e3).abs());
    let halves = |c: f64, half: f64| match c - half < 0.0 && 0.0 < c + half {
        true => vec![(c - half, 0.0), (0.0, c + half)],
        false => vec![(c - half, c + half)],
    };
    halves(x, 0.5 * lu)
        .into_iter()
        .map(|(x0, x1)| {
            halves(y, 0.5 * lv)
                .into_iter()
                .map(|(y0, y1)| {
                    corner(x0, y0, h) + corner(x1, y1, h) - corner(x0, y1, h) - corner(x1, y0, h)
                })
                .sum::<f64>()
        })
        .sum::<f64>()
        / panel.area_um2
}

/// The Maxwell capacitance matrix (fF) in a medium of relative permittivity
/// `eps_r` when every potential coefficient is the exact area average of
/// `kernel` over its source panel, symmetrised across each pair as the
/// production fill symmetrises its near field.
fn exact_fill(
    panels: &[Panel],
    count: usize,
    eps_r: f64,
    kernel: &impl Fn(&Panel, [f64; 3]) -> f64,
) -> Vec<Vec<f64>> {
    let greens = 1.0 / (4.0 * PI * EPS0_SI * eps_r);
    let mut p = DMatrix::<f64>::zeros(panels.len(), panels.len());
    for (i, a) in panels.iter().enumerate() {
        p[(i, i)] = greens * kernel(a, a.center);
        for (j, b) in panels[..i].iter().enumerate() {
            let entry = greens * 0.5 * (kernel(b, a.center) + kernel(a, b.center));
            p[(i, j)] = entry;
            p[(j, i)] = entry;
        }
    }
    let q = solve_dense_lu(&p, &build_rhs(panels, count)).expect("a nonsingular exact fill");
    assemble_capacitance_matrix_ff(panels, count, &q).expect("finite charges")
}

/// `1 / r` in the medium and its negative image in the PEC plane at `z = 0`.
fn image_kernel(source: &Panel, field: [f64; 3]) -> f64 {
    rectangle_potential(source, field)
        - rectangle_potential(source, [field[0], field[1], -field[2]])
}

/// A flat strip `width` um wide and 10 um long along y, centred on `x`.
fn strip(name: &str, x: f64, width: f64, z: f64) -> ConductorRequest {
    box_conductor(name, x - width / 2.0, 0.0, x + width / 2.0, 10.0, z, z)
}

#[test]
fn the_closed_form_matches_a_polar_integral_over_rectangles() {
    // Squares next to the 100:1 panels of a 0.02 um strip meshed at 2 um,
    // from the panel's own plane to thirty times its long side away.
    for (a, b) in [(1.0, 1.0), (0.5, 1.0), (0.1, 1.0), (0.01, 1.0)] {
        for h in [0.0, 1e-3, 0.05, 0.3, 1.0, 3.0, 30.0] {
            let closed = rectangle::kernel_average(a, b, h);
            assert_relative_eq!(closed, polar_reference(a, b, h), max_relative = 1e-12);
        }
    }
}

#[test]
fn a_square_keeps_the_classic_self_term() {
    for side in [0.02, 0.1, 0.3, 0.5, 1.0, 2.5, 10.0] {
        let classic = 4.0 * (1.0 + SQRT_2).ln() / side;
        assert_relative_eq!(
            rectangle::kernel_average(side / 2.0, side / 2.0, 0.0),
            classic,
            max_relative = 1e-14
        );
    }
}

#[test]
fn the_radial_remainder_integral_follows_the_rectangle() {
    // The layered self term integrates the kernel's remainder along radii,
    // so its arc must be the rectangle's. The kernel is the one image whose
    // closed form the polar test pinned, from far narrower than the short
    // side to well beyond the long one.
    for (a, b) in [(0.5, 0.5), (0.25, 1.0), (0.05, 1.0), (0.01, 1.0)] {
        for h in [1e-3, 0.02, 0.2, 1.0] {
            let closed = rectangle::kernel_average(a, b, h);
            let average = shunt::radial_average(
                &mut |rho| Ok(Complex64::new(1.0 / rho.hypot(h), 0.0)),
                (a, b),
                1e-12 * closed * (4.0 * a * b),
            )
            .unwrap()
            .re;
            assert_relative_eq!(average, closed, max_relative = 1e-9, epsilon = 0.0);
        }
    }
}

#[test]
fn square_panels_solve_exactly_as_the_equal_area_square_did() {
    // On a square panel the rectangle closed form is the equal-area square
    // term the fill used to take, so a square mesh must not move: the
    // production solve against the same fill with the legacy diagonal
    // `ln(1 + sqrt 2) / (pi eps sqrt(area))` put back.
    let conductors = vec![plate("top", 1.0), plate("bottom", 0.0)];
    let panels = discretize(&conductors, 0.5).unwrap();
    let (eps, k) = (EPS0_SI * 3.9, conductors.len());
    let mut legacy = build_potential_matrix(&panels, eps);
    for (i, panel) in panels.iter().enumerate() {
        assert_eq!(
            panel.side_vectors[0][0].abs(),
            panel.side_vectors[1][1].abs()
        );
        legacy[(i, i)] = (1.0 + SQRT_2).ln() / (PI * eps * panel.area_um2.sqrt());
    }
    let (production, reference) = (
        solve_capacitance_matrix_ff(&panels, k, 3.9).unwrap(),
        capacitance_from_matrix(&panels, k, &legacy),
    );
    for row in 0..k {
        for column in 0..k {
            assert_relative_eq!(
                production[row][column],
                reference[row][column],
                max_relative = 1e-12
            );
        }
    }
}

#[test]
fn a_strip_meshed_along_its_length_keeps_the_capacitance_of_its_exact_fill() {
    // #10895's 0.1 x 10 um strip in eps 3.9. The mesh never resolves the
    // width: every panel is 0.1 um wide and as long as `panel_size_um`,
    // 10:1 at 1 um panels. `klt mom` read 0.286, 0.328, 0.354 and 0.365 fF
    // on these meshes against 0.374 fF at 0.05 um panels.
    let conductors = vec![strip("strip", 0.05, 0.1, 0.0)];
    for panel_size in [1.0, 0.5, 0.25, 0.1] {
        let panels = discretize(&conductors, panel_size).unwrap();
        let production = solve_capacitance_matrix_ff(&panels, 1, 3.9).unwrap()[0][0];
        let reference = exact_fill(&panels, 1, 3.9, &|source, field| {
            rectangle_potential(source, field)
        })[0][0];
        println!(
            "0.1 x 10 um strip, {panel_size} um panels: production {production:.4} fF, \
             exact fill {reference:.4} fF"
        );
        assert_relative_eq!(production, reference, max_relative = 0.02);
    }
}

#[test]
fn strips_over_a_ground_plane_match_their_image_charge_fill() {
    // The same strip 1 um above a PEC plane in eps 3.9, then #10895's pair
    // of strips at 0.2 um pitch there, at 1 um panels. The layered kernel
    // is then the closed-form image charge, so the exact fill is the
    // image-charge fill. The issue's independent reference puts the pair at
    // 0.6208 fF self and -0.2958 fF coupling; `klt mom` read 0.4042 and
    // -0.1399.
    let ground = LayeredMedium::new(vec![layer(0.0, f64::INFINITY, 3.9)], true).unwrap();
    for (label, conductors) in [
        ("strip", vec![strip("strip", 0.05, 0.1, 1.0)]),
        (
            "pair",
            vec![strip("a", 0.05, 0.1, 1.0), strip("b", 0.25, 0.1, 1.0)],
        ),
    ] {
        let k = conductors.len();
        let panels = discretize(&conductors, 1.0).unwrap();
        let (production, _) = shunt::solve(&ground, &panels, k, &[]).unwrap();
        let reference = exact_fill(&panels, k, 3.9, &image_kernel);
        println!("{label} over a PEC plane, 1 um panels: production {production:.4?} fF, exact image fill {reference:.4?} fF");
        for row in 0..k {
            for column in 0..k {
                assert_relative_eq!(
                    production[row][column],
                    reference[row][column],
                    max_relative = 0.05
                );
            }
        }
    }
    let conductors = vec![strip("a", 0.05, 0.1, 1.0), strip("b", 0.25, 0.1, 1.0)];
    let reference = exact_fill(
        &discretize(&conductors, 1.0).unwrap(),
        2,
        3.9,
        &image_kernel,
    );
    assert_relative_eq!(reference[0][0], 0.6208, max_relative = 0.01);
    assert_relative_eq!(reference[0][1], -0.2958, max_relative = 0.01);
}

#[test]
fn a_strip_over_a_plane_through_two_dielectrics_matches_the_independent_reference() {
    // #10895's first case: the 0.02 x 10 um strip 1 um above a PEC plane
    // on eps 3.9 with air above, meshed at 2 um into five 0.02 x 2 um
    // panels. The reference is the issue's independent solve, exact over
    // the real rectangle on the same five panels; `klt mom` read 0.0791 fF.
    let panels = discretize(&[strip("strip", 0.01, 0.02, 1.0)], 2.0).unwrap();
    assert_eq!(panels.len(), 5);
    let medium = LayeredMedium::new(
        vec![layer(0.0, 1.0, 3.9), layer(1.0, f64::INFINITY, 1.0)],
        true,
    )
    .unwrap();
    let (production, _) = shunt::solve(&medium, &panels, 1, &[]).unwrap();
    println!(
        "0.02 x 10 um strip on oxide over a PEC plane, 2 um panels: {:.4} fF",
        production[0][0]
    );
    assert_relative_eq!(production[0][0], 0.2301, max_relative = 0.02);
}

#[test]
fn a_thick_conductor_over_a_ground_plane_matches_the_image_charge_fill() {
    // A bar's side faces are meshed into rectangles too (0.5 x 0.3 um
    // here, and 0.14 x 0.5 um on top), and their self term removes the
    // singularity at the face centre before sampling the face, so the
    // rectangle has to reach that branch of the diagonal as well.
    let conductors = vec![box_conductor("bar", 0.0, 0.0, 0.14, 10.0, 1.0, 1.3)];
    let panels = discretize(&conductors, 0.5).unwrap();
    assert!(panels.iter().any(|p| p.side_vectors[1][2] != 0.0));
    let medium = LayeredMedium::new(vec![layer(0.0, f64::INFINITY, 3.9)], true).unwrap();
    let (production, _) = shunt::solve(&medium, &panels, 1, &[]).unwrap();
    let reference = exact_fill(&panels, 1, 3.9, &image_kernel);
    println!(
        "0.14 x 0.3 x 10 um bar 1 um over a PEC plane, 0.5 um panels: production {:.4} fF, exact image fill {:.4} fF",
        production[0][0], reference[0][0]
    );
    assert_relative_eq!(production[0][0], reference[0][0], max_relative = 0.02);
}

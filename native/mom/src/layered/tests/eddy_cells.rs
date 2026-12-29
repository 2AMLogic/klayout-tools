//! Cells long against their image distance (issue #11944), against references
//! the fill shares no code with: the Neumann filament formula over a ground
//! plane, and a fine one-dimensional quadrature of the kernel over a wafer.

use num_complex::Complex64;

use super::eddy::{conductive, LOOP_SIGMA as SIGMA_SI};
use super::eddy_mesh::{bar, sweep};
use super::{layer, medium, rel, EPS_OX};
use crate::fullwave::Cell;
use crate::layered::eddy::cells::{pair_integral, Profile};

const MU0: f64 = 4.0e-7 * std::f64::consts::PI;

/// `Int_{a0}^{a1} Int_{b0}^{b1} ds dt / sqrt((s - t)^2 + c^2)`, um: the
/// partial mutual of two parallel filaments `c` apart (Neumann), times
/// `4 pi / mu0`.
fn filaments([a0, a1]: [f64; 2], [b0, b1]: [f64; 2], c: f64) -> f64 {
    let f = |u: f64| u * (u / c).asinh() - u.hypot(c);
    f(a1 - b0) + f(a0 - b1) - f(a0 - b0) - f(a1 - b1)
}

#[test]
fn cells_far_longer_than_the_image_distance_reproduce_the_filament_formula() {
    // Centrelines 1 um above the plane, so each image is 2 um below its
    // wire. The midpoint rule put 60 um cells at many times the closed form.
    let m = medium(vec![layer(0.0, f64::INFINITY, EPS_OX)], true);
    let conductors = [
        bar("low", [0.0, 0.0, 0.5, 240.0, 1.0, 1.5]),
        bar("side", [100.0, 6.0, 0.5, 300.0, 7.0, 1.5]),
    ];
    let spans = [[0.0, 240.0], [100.0, 300.0]];
    let omega = std::f64::consts::TAU * 1e9;
    for segment_size_um in [240.0, 60.0, 30.0, 7.5] {
        let z = &sweep(&m, &conductors, &[1e9], segment_size_um)[0];
        for (p, q) in [(0, 0), (0, 1), (1, 1)] {
            let lateral: f64 = if p == q { 0.0 } else { 6.0 };
            let henry = -MU0 / (4.0 * std::f64::consts::PI)
                * filaments(spans[p], spans[q], lateral.hypot(2.0))
                * 1e-6;
            let value = z[p][q];
            assert_eq!(value.re, 0.0);
            assert!(
                (value.im / omega - henry).abs() < 1e-6 * henry.abs(),
                "[{p}][{q}] at {segment_size_um} um: {} vs {henry} H",
                value.im / omega
            );
        }
    }
}

#[test]
fn long_cells_over_a_conductive_wafer_match_a_fine_quadrature_of_the_kernel() {
    // The two-port fixture's stack: the image across the silicon surface is
    // 8 um away, under 30 and 60 um cells.
    let inf = f64::INFINITY;
    let m = medium(
        vec![
            conductive(-750.0, 0.0, SIGMA_SI),
            layer(0.0, 5.0, EPS_OX),
            layer(5.0, inf, 1.0),
        ],
        true,
    );
    let (length, z) = (240.0, 4.0);
    let conductors = [bar("bar", [0.0, 0.0, 3.0, length, 2.0, 5.0])];
    let frequencies = [1.7e10, 3.7e10];
    // The bar against itself by translation: `2 Int_0^l (l - u) G(u) du`,
    // Simpson's rule at 0.5 um.
    let steps = 480;
    let reference: Vec<Complex64> = frequencies
        .iter()
        .map(|&frequency_hz| {
            let h = length / steps as f64;
            let sum: Complex64 = (0..=steps)
                .map(|i| {
                    let u = h * i as f64;
                    let weight = if i == 0 || i == steps {
                        1.0
                    } else if i % 2 == 1 {
                        4.0
                    } else {
                        2.0
                    };
                    m.eddy_greens_function(frequency_hz, [0.0, 0.0, z], [u, 0.0, z])
                        .expect("kernel")
                        * (weight * (length - u))
                })
                .sum();
            let omega = std::f64::consts::TAU * frequency_hz;
            Complex64::new(0.0, omega * MU0 / (4.0 * std::f64::consts::PI) * 1e-6)
                * (sum * (2.0 * h / 3.0))
        })
        .collect();
    for segment_size_um in [60.0, 30.0] {
        let points = sweep(&m, &conductors, &frequencies, segment_size_um);
        for (point, &expected) in points.iter().zip(&reference) {
            let value = point[0][0];
            assert!(
                rel(value, expected) < 1e-4,
                "{value} vs {expected} at {segment_size_um} um"
            );
            assert!(
                (value.re - expected.re).abs() < 1e-3 * expected.re,
                "{value} vs {expected} at {segment_size_um} um"
            );
        }
    }
}

/// A horizontal cell of length `delta_um` centred at `(x, y)`, heading at
/// `degrees` from the x axis.
fn cell(x: f64, y: f64, degrees: f64, delta_um: f64) -> Cell {
    let (sin, cos) = degrees.to_radians().sin_cos();
    Cell {
        run: 0,
        center_um: [x, y, 0.0],
        direction: [cos, sin, 0.0],
        delta_um,
        a_eff_um: 1.0,
    }
}

/// The pair integral on a uniform grid far finer than `g` varies: two Gauss
/// points on each of 1000 pieces of each cell.
fn brute_force(a: &Cell, b: &Cell, g: impl Fn(f64) -> f64) -> f64 {
    let points = |c: &Cell| -> Vec<[f64; 2]> {
        let h = c.delta_um / 1000.0;
        (0..1000)
            .flat_map(|i| {
                [-1.0, 1.0].map(|side: f64| {
                    let s = h * (i as f64 + 0.5 + side * 0.5 / 3f64.sqrt()) - 0.5 * c.delta_um;
                    [
                        c.center_um[0] + s * c.direction[0],
                        c.center_um[1] + s * c.direction[1],
                    ]
                })
            })
            .collect()
    };
    let (pa, pb) = (points(a), points(b));
    let sum: f64 = pa
        .iter()
        .map(|p| {
            pb.iter()
                .map(|q| g((p[0] - q[0]).hypot(p[1] - q[1])))
                .sum::<f64>()
        })
        .sum();
    sum * (a.delta_um / 2000.0) * (b.delta_um / 2000.0)
}

#[test]
fn the_pair_integral_matches_a_fine_grid_at_any_angle() {
    // Image distance 2 um under cells of tens of um.
    let image = |rho: f64| 1.0 / rho.hypot(2.0);
    let a = cell(0.0, 0.0, 0.0, 60.0);
    for (name, b) in [
        ("itself", cell(0.0, 0.0, 0.0, 60.0)),
        ("antiparallel", cell(25.0, 3.0, 180.0, 40.0)),
        ("crossing at 45", cell(10.0, 5.0, 45.0, 40.0)),
        (
            "meeting at a 45 degree corner",
            cell(30.0 + 15.0 * 2f64.sqrt(), 15.0 * 2f64.sqrt(), 45.0, 60.0),
        ),
        ("inclined by 1 degree", cell(5.0, 0.5, 1.0, 50.0)),
        ("inclined and clear", cell(20.0, 40.0, 135.0, 30.0)),
        ("far", cell(400.0, 100.0, 45.0, 60.0)),
    ] {
        let value = pair_integral(&a, &b, 2.0, &|rho| image(rho).into());
        let expected = brute_force(&a, &b, image);
        assert!(
            (value.re - expected).abs() < 1e-4 * expected,
            "{name}: {} vs {expected}",
            value.re
        );
        let swapped = pair_integral(&b, &a, 2.0, &|rho| image(rho).into());
        assert!(rel(swapped, value) < 1e-6, "{name}: {swapped} vs {value}");
    }
}

#[test]
fn the_tabulated_kernel_matches_the_integrated_one() {
    let m = medium(
        vec![
            conductive(-750.0, 0.0, SIGMA_SI),
            layer(0.0, 5.0, EPS_OX),
            layer(5.0, f64::INFINITY, 1.0),
        ],
        true,
    );
    let kernel = |rho: f64| m.eddy_greens_function(3.7e10, [0.0, 0.0, 4.0], [rho, 0.0, 4.0]);
    let mut profile = Profile::tabulated(8.0);
    profile.cover(700.0, kernel).expect("table");
    for rho in [0.0, 0.3, 2.0, 5.5, 8.0, 17.0, 46.0, 130.0, 333.0, 700.0] {
        let (value, expected) = (profile.at(rho), kernel(rho).expect("kernel"));
        assert!(
            rel(value, expected) < 1e-5,
            "{value} vs {expected} at {rho} um"
        );
    }
}

#[test]
fn the_image_distance_is_the_shortest_path_by_way_of_a_reflector() {
    let inf = f64::INFINITY;
    let open = medium(vec![layer(-inf, inf, EPS_OX)], false);
    assert_eq!(open.image_distance_um(4.0, 6.0), None);
    let grounded = medium(vec![layer(0.0, inf, EPS_OX)], true);
    assert_eq!(grounded.image_distance_um(6.0, 4.0), Some(10.0));
    // A conductive substrate, a buried film at 10..11 um and a lid at 30 um.
    let stack = medium(
        vec![
            conductive(-inf, 0.0, SIGMA_SI),
            layer(0.0, 10.0, EPS_OX),
            conductive(10.0, 11.0, SIGMA_SI),
            layer(11.0, 30.0, EPS_OX),
            conductive(30.0, inf, SIGMA_SI),
        ],
        false,
    );
    // Below both, above both, and between them.
    assert_eq!(stack.image_distance_um(2.0, 3.0), Some(5.0));
    assert_eq!(stack.image_distance_um(8.0, 9.0), Some(3.0));
    assert_eq!(stack.image_distance_um(28.0, 29.0), Some(3.0));
    assert_eq!(stack.image_distance_um(8.0, 14.0), Some(6.0));
}

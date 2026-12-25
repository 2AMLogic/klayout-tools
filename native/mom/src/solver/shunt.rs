//! Complex Maxwell capacitance for a layered dielectric. All kernel values
//! below omit 1/(4 pi eps0), applied once to the solved charges.
use std::collections::HashMap;
use std::f64::consts::{PI, SQRT_2, TAU};

use nalgebra::DMatrix;
use num_complex::Complex64;

use super::{
    build_rhs, distance, panels_are_near_field, point_on_panel, self_term_ln1p_sqrt2,
    solve_capacitance_matrix_ff, EPS0_SI, GL4_NODES, GL4_WEIGHTS,
};
use crate::contract::ShuntPoint;
use crate::geometry::Panel;
use crate::layered::{LayeredGreen, LayeredMedium};

/// Gauss-Legendre 8-point rule on `[-1, 1]`, the same convention and the
/// same source (Abramowitz & Stegun, table 25.4) as the order-4 rule: the
/// pieces of the radial self-term integral, and the order-8 reference of
/// the near-field and layered-limit tests.
pub(super) const GL8_NODES: [f64; 8] = [
    -0.960_289_856_497_536_3,
    -0.796_666_477_413_626_7,
    -0.525_532_409_916_329,
    -0.183_434_642_495_649_8,
    0.183_434_642_495_649_8,
    0.525_532_409_916_329,
    0.796_666_477_413_626_7,
    0.960_289_856_497_536_3,
];
pub(super) const GL8_WEIGHTS: [f64; 8] = [
    0.101_228_536_290_376_3,
    0.222_381_034_453_374_5,
    0.313_706_645_877_887_3,
    0.362_683_783_378_362,
    0.362_683_783_378_362,
    0.313_706_645_877_887_3,
    0.222_381_034_453_374_5,
    0.101_228_536_290_376_3,
];

/// Tolerance of the radial self-term quadrature, relative to the panel's
/// singular self term.
const RADIAL_TOLERANCE: f64 = 1e-10;

/// Bisections the radial self-term quadrature may spend on one panel. A
/// 1 um panel on a 0.02 um oxide takes 17; the budget only bounds a kernel
/// the tolerance never satisfies.
const RADIAL_MAX_SPLITS: usize = 256;

struct Kernel<'a> {
    medium: &'a LayeredMedium,
    frequency: f64,
    // Planar translation and azimuthal symmetry. Cache exact separations;
    // the cap bounds memory for irregular grids with few repeated radii.
    values: HashMap<[u64; 3], LayeredGreen>,
}

impl Kernel<'_> {
    fn at(&mut self, source: [f64; 3], field: [f64; 3]) -> Result<LayeredGreen, String> {
        let rho = (source[0] - field[0]).hypot(source[1] - field[1]);
        let (lo, hi) = (source[2].min(field[2]), source[2].max(field[2]));
        let key = [lo.to_bits(), hi.to_bits(), rho.to_bits()];
        if let Some(value) = self.values.get(&key) {
            return Ok(*value);
        }
        let value = self
            .medium
            .greens_function(self.frequency, [0.0, 0.0, lo], [rho, 0.0, hi])?;
        if self.values.len() >= 65_536 {
            self.values.clear();
        }
        self.values.insert(key, value);
        Ok(value)
    }

    fn average(&mut self, source: &Panel, field: [f64; 3]) -> Result<Complex64, String> {
        panel_average(source, |point| Ok(self.at(point, field)?.total()))
    }

    fn diagonal(&mut self, panel: &Panel) -> Result<Complex64, String> {
        let images = self.medium.self_images(self.frequency, panel.center[2]);
        let singular: Complex64 = images
            .iter()
            .filter(|(_, h)| *h == 0.0)
            .map(|(c, _)| c)
            .sum();
        let direct = singular * (4.0 * self_term_ln1p_sqrt2() / panel.area_um2.sqrt());
        if panel.side_vectors.iter().all(|v| v[2] == 0.0) {
            // Keep the same equivalent-area square for the charge and its
            // images. With a rectangular panel, mixing the legacy square
            // self term and a rectangular image would leave a spurious
            // finite potential as the charge approaches a PEC plane.
            let side = panel.area_um2.sqrt();
            let half = side * 0.5;
            let reflected: Complex64 = images
                .iter()
                .filter(|(_, h)| *h > 0.0)
                .map(|(c, h)| {
                    // Area average of 1/sqrt(x²+y²+h²) on the square.
                    let r = half.hypot(half).hypot(*h);
                    c * (2.0 * half * (half / half.hypot(*h)).asinh()
                        - h * (half * half).atan2(h * r))
                        / (half * half)
                })
                .sum();
            // What reaches the panel through an adjacent layer (a ground
            // plane or a conducting substrate under a thin oxide) is only
            // in the remainder, as narrow as that layer.
            let z = panel.center[2];
            let mut remainder =
                |rho: f64| self.at([rho, 0.0, z], [0.0, 0.0, z]).map(|g| g.remainder);
            let tail = radial_average(
                &mut remainder,
                half,
                RADIAL_TOLERANCE * direct.norm() * panel.area_um2,
            )?;
            Ok(direct + reflected + tail)
        } else {
            // Sources on a vertical face can lie in different layers. Remove
            // only the local singularity, then sample the actual face in 3D.
            let correction = panel_average(panel, |point| {
                Ok(self.at(point, panel.center)?.total()
                    - singular / distance(&point, &panel.center))
            })?;
            Ok(direct + correction)
        }
    }
}

fn panel_average(
    panel: &Panel,
    mut kernel: impl FnMut([f64; 3]) -> Result<Complex64, String>,
) -> Result<Complex64, String> {
    let mut total = Complex64::default();
    for (&x, &wx) in GL4_NODES.iter().zip(&GL4_WEIGHTS) {
        for (&y, &wy) in GL4_NODES.iter().zip(&GL4_WEIGHTS) {
            total += wx * wy * kernel(point_on_panel(panel, x, y))?;
        }
    }
    Ok(total / 4.0)
}

/// Area average over the square of half side `half` of a kernel that is
/// radial about its centre: `Int kernel(rho) l(rho) d rho / area`, `l` the
/// arc of the circle of radius `rho` inside the square. `l` is analytic on
/// `(0, half)` and `(half, half sqrt 2)` with a corner at `half`, so each
/// piece is bisected until its halves agree with it within `tolerance`. The
/// kernel is bounded but keeps every feature of the layer stack, and one
/// narrower than the panel -- a ground plane seen through a thin layer --
/// is invisible to a fixed tensor rule on the panel.
fn radial_average(
    kernel: &mut impl FnMut(f64) -> Result<Complex64, String>,
    half: f64,
    tolerance: f64,
) -> Result<Complex64, String> {
    let mut integrand = |rho: f64| -> Result<Complex64, String> {
        let arc = if rho <= half {
            TAU * rho
        } else {
            TAU * rho - 8.0 * rho * (half / rho).acos()
        };
        Ok(arc * kernel(rho)?)
    };
    let mut splits = RADIAL_MAX_SPLITS;
    let total = bisect(&mut integrand, 0.0, half, 0.5 * tolerance, &mut splits)?
        + bisect(
            &mut integrand,
            half,
            half * SQRT_2,
            0.5 * tolerance,
            &mut splits,
        )?;
    Ok(total / (4.0 * half * half))
}

/// The order-8 Gauss-Legendre integral of `f` over `[a, b]`, or the sum of
/// its two halves for as long as they disagree with it by more than
/// `tolerance` and `splits` bisections remain.
fn bisect(
    f: &mut impl FnMut(f64) -> Result<Complex64, String>,
    a: f64,
    b: f64,
    tolerance: f64,
    splits: &mut usize,
) -> Result<Complex64, String> {
    let mid = 0.5 * (a + b);
    let whole = gl8(f, a, b)?;
    let left = gl8(f, a, mid)?;
    let right = gl8(f, mid, b)?;
    if (left + right - whole).norm() <= tolerance || *splits == 0 {
        return Ok(left + right);
    }
    *splits -= 1;
    Ok(bisect(f, a, mid, tolerance, splits)? + bisect(f, mid, b, tolerance, splits)?)
}

fn gl8(
    f: &mut impl FnMut(f64) -> Result<Complex64, String>,
    a: f64,
    b: f64,
) -> Result<Complex64, String> {
    let half = 0.5 * (b - a);
    let mut total = Complex64::default();
    for (x, w) in GL8_NODES.iter().zip(&GL8_WEIGHTS) {
        total += w * f(a + half * (x + 1.0))?;
    }
    Ok(total * half)
}

fn capacitance(
    medium: &LayeredMedium,
    panels: &[Panel],
    count: usize,
    frequency: f64,
) -> Result<DMatrix<Complex64>, String> {
    if let Some(eps) = medium.uniform_open_permittivity() {
        let c = solve_capacitance_matrix_ff(panels, count, eps)?;
        return Ok(DMatrix::from_fn(count, count, |i, j| c[i][j].into()));
    }
    let mut kernel = Kernel {
        medium,
        frequency,
        values: HashMap::new(),
    };
    let mut p = DMatrix::zeros(panels.len(), panels.len());
    for (i, a) in panels.iter().enumerate() {
        p[(i, i)] = kernel.diagonal(a)?;
        for (j, b) in panels[..i].iter().enumerate() {
            if a.center == b.center {
                return Err("layered potential matrix has coincident panel centres".into());
            }
            let value = if panels_are_near_field(a, b) {
                (kernel.average(a, b.center)? + kernel.average(b, a.center)?) * 0.5
            } else {
                kernel.at(a.center, b.center)?.total()
            };
            p[(i, j)] = value;
            p[(j, i)] = value;
        }
    }
    let rhs = build_rhs(panels, count).map(Complex64::from);
    let q = p
        .lu()
        .solve(&rhs)
        .ok_or("singular layered potential matrix")?;
    let c = rhs.transpose() * q * Complex64::from(4.0 * PI * EPS0_SI * 1e9);
    if c.iter().any(|v| !v.is_finite()) {
        return Err("non-finite layered capacitance".into());
    }
    Ok(c)
}

fn rows(c: &DMatrix<Complex64>, f: impl Fn(Complex64) -> f64) -> Vec<Vec<f64>> {
    c.row_iter()
        .map(|row| row.iter().map(|v| f(*v)).collect())
        .collect()
}

pub(crate) fn solve(
    medium: &LayeredMedium,
    panels: &[Panel],
    count: usize,
    frequencies: &[f64],
) -> Result<(Vec<Vec<f64>>, Vec<ShuntPoint>), String> {
    if frequencies.iter().any(|f| !f.is_finite() || *f <= 0.0) {
        return Err("layered shunt requires positive finite frequencies_hz".into());
    }
    let lossless = medium.is_lossless();
    if frequencies.is_empty() && !lossless {
        return Err(
            "lossy dielectric_stack requires an explicit positive frequency in frequencies_hz"
                .into(),
        );
    }
    // In a lossless stack epsilon is frequency independent. Any positive
    // kernel frequency therefore gives the electrostatic solution.
    let mut c = capacitance(
        medium,
        panels,
        count,
        frequencies.first().copied().unwrap_or(1.0),
    )?;
    let first = rows(&c, |v| v.re);
    let mut sweep = Vec::with_capacity(frequencies.len());
    for (index, &frequency_hz) in frequencies.iter().enumerate() {
        if index > 0 && !lossless {
            c = capacitance(medium, panels, count, frequency_hz)?;
        }
        let scale = (TAU * 1e-15) * frequency_hz;
        if c.iter().any(|v| !(v * scale).is_finite()) {
            return Err("non-finite layered admittance".into());
        }
        sweep.push(ShuntPoint {
            frequency_hz,
            capacitance_matrix_real_ff: rows(&c, |v| v.re),
            capacitance_matrix_imag_ff: rows(&c, |v| v.im),
            admittance_matrix_real_s: rows(&c, |v| -scale * v.im),
            admittance_matrix_imag_s: rows(&c, |v| scale * v.re),
        });
    }
    Ok((first, sweep))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::layered::Layer;

    #[test]
    fn gauss_legendre_rules_integrate_polynomials_exactly() {
        // An n-point Gauss-Legendre rule is exact through degree 2n - 1.
        // A misplaced node in the hand-copied table breaks that silently
        // (the 8-point table carried one for a while), so pin both tables
        // on the monomials they must integrate.
        for (label, nodes, weights) in [
            ("order 4", GL4_NODES.as_slice(), GL4_WEIGHTS.as_slice()),
            ("order 8", GL8_NODES.as_slice(), GL8_WEIGHTS.as_slice()),
        ] {
            for degree in 0..2 * nodes.len() {
                let integral: f64 = nodes
                    .iter()
                    .zip(weights)
                    .map(|(x, w)| w * x.powi(degree as i32))
                    .sum();
                let exact = if degree % 2 == 0 {
                    2.0 / (degree as f64 + 1.0)
                } else {
                    0.0
                };
                assert!(
                    (integral - exact).abs() < 1e-14,
                    "{label}: x^{degree} integrates to {integral}, not {exact}"
                );
            }
        }
    }

    /// The area average of `1/sqrt(rho^2 + l^2)` over a square of half side
    /// `half`.
    fn lamina_average(half: f64, l: f64) -> f64 {
        let r = half.hypot(half).hypot(l);
        (2.0 * half * (half / half.hypot(l)).asinh() - l * (half * half).atan2(l * r))
            / (half * half)
    }

    #[test]
    fn radial_average_resolves_an_image_narrower_than_the_panel() {
        // The self term's remainder keeps features as narrow as the thinnest
        // layer, and the panel can be a thousand times wider. On a unit
        // panel the order-4 tensor rule cannot see an image 0.01 um below
        // the charge (15% low); the radial bisection reaches the closed
        // form at every width, to within its tolerance.
        let half = 0.5;
        for l in [1e-3, 0.01, 0.05, 0.3, 1.0, 10.0] {
            let closed = lamina_average(half, l);
            let mut evaluations = 0;
            let average = radial_average(
                &mut |rho| {
                    evaluations += 1;
                    Ok(Complex64::new(1.0 / rho.hypot(l), 0.0))
                },
                half,
                1e-11 * closed * (4.0 * half * half),
            )
            .unwrap()
            .re;
            println!(
                "image {l} below a unit panel: radial {average} vs closed form {closed}, \
                 {evaluations} evaluations"
            );
            assert!(
                (average - closed).abs() < 1e-10 * closed,
                "l = {l}: {average} vs {closed}"
            );
        }
        let square = Panel {
            center: [0.0; 3],
            area_um2: 1.0,
            conductor_index: 0,
            side_vectors: [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
        };
        let tensor = panel_average(&square, |point| {
            Ok(Complex64::new(
                1.0 / point[0].hypot(point[1]).hypot(0.01),
                0.0,
            ))
        })
        .unwrap();
        assert!((tensor.re - lamina_average(half, 0.01)).abs() > 0.1 * lamina_average(half, 0.01));
    }

    #[test]
    fn radial_average_stops_at_its_split_budget() {
        // A kernel whose halves never agree (here: noise) must still
        // terminate, at the budget: three order-8 rules per bisection node
        // and two roots.
        let mut evaluations = 0;
        let mut state = 0_u64;
        let average = radial_average(
            &mut |_| {
                evaluations += 1;
                state = state
                    .wrapping_mul(6_364_136_223_846_793_005)
                    .wrapping_add(1);
                Ok(Complex64::new(
                    (state >> 11) as f64 / (1_u64 << 53) as f64,
                    0.0,
                ))
            },
            0.5,
            0.0,
        )
        .unwrap();
        assert!(average.is_finite());
        assert_eq!(evaluations, 24 * (2 + 2 * RADIAL_MAX_SPLITS));
    }

    #[test]
    fn radial_cache_stays_bounded_on_distinct_separations() {
        let medium = LayeredMedium::new(
            vec![Layer {
                z0_um: f64::NEG_INFINITY,
                z1_um: f64::INFINITY,
                permittivity: 1.0,
                conductivity_s_per_m: 0.0,
            }],
            false,
        )
        .unwrap();
        let mut kernel = Kernel {
            medium: &medium,
            frequency: 1e9,
            values: HashMap::new(),
        };
        for rho in 1..=65_537 {
            kernel.at([0.0; 3], [f64::from(rho), 0.0, 0.0]).unwrap();
        }
        assert!(kernel.values.len() <= 65_536);
        assert_eq!(
            kernel.at([0.0; 3], [1.0, 0.0, 0.0]).unwrap().total(),
            1.0.into()
        );
    }

    #[test]
    fn radial_cache_matches_the_point_kernel_across_a_lossy_interface() {
        let medium = LayeredMedium::new(
            vec![
                Layer {
                    z0_um: -1.0,
                    z1_um: 0.0,
                    permittivity: 6.0,
                    conductivity_s_per_m: 0.12,
                },
                Layer {
                    z0_um: 0.0,
                    z1_um: f64::INFINITY,
                    permittivity: 3.9,
                    conductivity_s_per_m: 0.0,
                },
            ],
            true,
        )
        .unwrap();
        let mut kernel = Kernel {
            medium: &medium,
            frequency: 5e8,
            values: HashMap::new(),
        };
        for (source, field) in [
            ([1.0, 2.0, -0.5], [4.0, 6.0, 2.0]),
            ([1.0, 2.0, 2.0], [-3.0, 5.0, -0.5]),
        ] {
            let direct = medium
                .greens_function(kernel.frequency, source, field)
                .unwrap()
                .total();
            let cached = kernel.at(source, field).unwrap().total();
            assert!((cached - direct).norm() < 1e-11 * direct.norm());
        }
        assert_eq!(kernel.values.len(), 1);
    }
}

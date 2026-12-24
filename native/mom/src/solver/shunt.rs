//! Complex Maxwell capacitance for a layered dielectric. All kernel values
//! below omit 1/(4 pi eps0), applied once to the solved charges.
use std::collections::HashMap;
use std::f64::consts::{PI, TAU};

use nalgebra::DMatrix;
use num_complex::Complex64;

use super::{
    build_rhs, distance, panels_are_near_field, point_on_panel, self_term_ln1p_sqrt2,
    solve_capacitance_matrix_ff, EPS0_SI, GL4_NODES, GL4_WEIGHTS,
};
use crate::contract::ShuntPoint;
use crate::geometry::Panel;
use crate::layered::{LayeredGreen, LayeredMedium};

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
            let square = Panel {
                side_vectors: [[side, 0.0, 0.0], [0.0, side, 0.0]],
                ..*panel
            };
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
            let tail = panel_average(&square, |point| Ok(self.at(point, panel.center)?.remainder))?;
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

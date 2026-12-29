//! The correction's double line integral over one pair of axial cells
//! (issue #11944): `Int Int G(rho(s, t)) ds dt` over two horizontal cells.
//!
//! `G` varies on the *image distance* of the two heights, which can be far
//! shorter than a cell (a wire 4 um above a ground plane under 60 um
//! cells). The midpoint rule then overestimates the reaction between a cell
//! and its own image several times over, so near pairs are integrated: the
//! substitution `s = s0 + L sinh(tau)` about the closest approach makes the
//! cost grow only with the logarithm of cell length over image distance.
//! The result does not depend on how the run is cut into cells.
//!
//! A near pair needs many values of `G` at one height pair, so an integrated
//! kernel is tabulated against `rho` ([`Profile`]) rather than evaluated at
//! each.

use num_complex::Complex64;

use super::super::sommerfeld::gl16;
use super::super::LayeredMedium;
use crate::fullwave::Cell;

/// Cells no longer than this fraction of the distance between them take two
/// Gauss points each, whose relative error there is below 1e-4.
const FAR_RATIO: f64 = 0.2;

/// The abscissae of the two-point rule, as fractions of a cell's length from
/// its centre: `+-1 / (2 sqrt(3))`.
const GAUSS_2: [f64; 2] = [-0.288_675_134_594_812_9, 0.288_675_134_594_812_9];

/// Longest quadrature panel in `tau`, where `s = s0 + L sinh(tau)`.
const GRADE_PANEL: f64 = 3.0;

/// Width of one interpolation panel in `asinh(rho / L)`: `G` is analytic for
/// `|Im rho| < L`, and eight nodes per panel then hold it to about 1e-6.
const TABLE_PANEL: f64 = 0.75;

/// Chebyshev nodes of the first kind on `[-1, 1]`, `cos((2m + 1) pi / 16)`.
const NODES: [f64; 8] = [
    0.980_785_280_403_230_4,
    0.831_469_612_302_545_2,
    0.555_570_233_019_602_2,
    0.195_090_322_016_128_28,
    -0.195_090_322_016_128_28,
    -0.555_570_233_019_602_2,
    -0.831_469_612_302_545_2,
    -0.980_785_280_403_230_4,
];

/// Their barycentric weights, `(-1)^m sin((2m + 1) pi / 16)`.
const WEIGHTS: [f64; 8] = [
    0.195_090_322_016_128_28,
    -0.555_570_233_019_602_2,
    0.831_469_612_302_545_2,
    -0.980_785_280_403_230_4,
    0.980_785_280_403_230_4,
    -0.831_469_612_302_545_2,
    0.555_570_233_019_602_2,
    -0.195_090_322_016_128_28,
];

impl LayeredMedium {
    /// The shortest path, um, from a current at height `a` to one at `b` by
    /// way of a magnetic reflector (the ground plane or a conductive layer):
    /// the image distance. Across a screening layer it is the height
    /// difference. `None` when nothing reflects.
    pub(in crate::layered) fn image_distance_um(&self, a: f64, b: f64) -> Option<f64> {
        let (lo, hi) = (a.min(b), a.max(b));
        let ground = self.ground_z_um.map(|g| (lo - g) + (hi - g));
        self.layers
            .iter()
            .filter(|layer| layer.conductivity_s_per_m > 0.0)
            .map(|layer| {
                if layer.z1_um <= lo {
                    (lo - layer.z1_um) + (hi - layer.z1_um)
                } else if layer.z0_um >= hi {
                    (layer.z0_um - lo) + (layer.z0_um - hi)
                } else {
                    hi - lo
                }
            })
            .chain(ground)
            .reduce(f64::min)
    }
}

/// `G` of one height pair against the horizontal separation `rho`, um.
pub(in crate::layered) struct Profile {
    /// The image distance: `G` varies no faster than on this length.
    pub(in crate::layered) scale_um: f64,
    /// `None` is the lossless ground plane's image,
    /// `-1 / hypot(rho, scale_um)`; otherwise the integrated kernel at the
    /// nodes of successive panels of `asinh(rho / scale_um)`.
    table: Option<Vec<[Complex64; 8]>>,
}

impl Profile {
    pub(in crate::layered) fn image(scale_um: f64) -> Self {
        Self {
            scale_um,
            table: None,
        }
    }

    pub(in crate::layered) fn tabulated(scale_um: f64) -> Self {
        Self {
            scale_um,
            table: Some(Vec::new()),
        }
    }

    /// Make [`Self::at`] valid out to `rho_um`, sampling `kernel` as needed.
    pub(in crate::layered) fn cover(
        &mut self,
        rho_um: f64,
        mut kernel: impl FnMut(f64) -> Result<Complex64, String>,
    ) -> Result<(), String> {
        let scale = self.scale_um;
        let Some(panels) = &mut self.table else {
            return Ok(());
        };
        let last = ((rho_um / scale).asinh() / TABLE_PANEL) as usize;
        while panels.len() <= last {
            let mid = panels.len() as f64 + 0.5;
            let mut values = [Complex64::new(0.0, 0.0); 8];
            for (value, node) in values.iter_mut().zip(NODES) {
                let tau = TABLE_PANEL * (mid + 0.5 * node);
                *value = kernel(scale * tau.sinh())?;
            }
            panels.push(values);
        }
        Ok(())
    }

    pub(in crate::layered) fn at(&self, rho_um: f64) -> Complex64 {
        let Some(panels) = &self.table else {
            let path = (rho_um * rho_um + self.scale_um * self.scale_um).sqrt();
            return Complex64::new(-1.0 / path, 0.0);
        };
        let position = (rho_um / self.scale_um).asinh() / TABLE_PANEL;
        let panel = (position as usize).min(panels.len() - 1);
        let x = 2.0 * (position - panel as f64) - 1.0;
        let (mut sum, mut norm) = (Complex64::new(0.0, 0.0), 0.0);
        for ((&value, node), weight) in panels[panel].iter().zip(NODES).zip(WEIGHTS) {
            if x == node {
                return value;
            }
            let term = weight / (x - node);
            sum += value * term;
            norm += term;
        }
        sum / norm
    }
}

/// `Int_lo^hi f(s) ds` for an `f` that varies no faster than on the length
/// `width` near `s0`, and on the distance from `s0` farther out.
fn graded(lo: f64, hi: f64, s0: f64, width: f64, f: &impl Fn(f64) -> Complex64) -> Complex64 {
    let mut total = Complex64::new(0.0, 0.0);
    if hi <= lo {
        return total;
    }
    let (a, b) = (((lo - s0) / width).asinh(), ((hi - s0) / width).asinh());
    let panels = ((b - a) / GRADE_PANEL).ceil().max(1.0) as usize;
    let step = (b - a) / panels as f64;
    for panel in 0..panels {
        let start = a + step * panel as f64;
        total += gl16(
            &|tau| f(s0 + width * tau.sinh()) * (width * tau.cosh()),
            start,
            start + step,
        );
    }
    total
}

/// `Int Int g(rho(s, t)) ds dt` over two horizontal cells, `rho` the
/// horizontal distance between their points and `scale_um` the length `g`
/// varies on. The caller multiplies by the dot product of the unit directions.
pub(in crate::layered) fn pair_integral(
    a: &Cell,
    b: &Cell,
    scale_um: f64,
    g: &impl Fn(f64) -> Complex64,
) -> Complex64 {
    let offset = [
        a.center_um[0] - b.center_um[0],
        a.center_um[1] - b.center_um[1],
    ];
    let (u, v) = (a.direction, b.direction);
    let reach = 0.5 * (a.delta_um + b.delta_um);
    let closest = (offset[0].hypot(offset[1]) - reach).max(0.0);
    if a.delta_um.max(b.delta_um) <= FAR_RATIO * closest.hypot(scale_um) {
        let mut sum = Complex64::new(0.0, 0.0);
        for s in GAUSS_2.map(|x| x * a.delta_um) {
            for t in GAUSS_2.map(|x| x * b.delta_um) {
                let x = offset[0] + s * u[0] - t * v[0];
                let y = offset[1] + s * u[1] - t * v[1];
                // Not `hypot`: this is the fill's inner loop.
                sum += g((x * x + y * y).sqrt());
            }
        }
        return sum * (0.25 * a.delta_um * b.delta_um);
    }
    let cross = |p: [f64; 2], q: [f64; 3]| p[0] * q[1] - p[1] * q[0];
    let sine = cross([u[0], u[1]], v);
    if sine.abs() < 1e-9 {
        // Parallel or antiparallel: one integral over the axial separation,
        // weighted by the length of each cell that is that far from the other.
        let along = offset[0] * u[0] + offset[1] * u[1];
        let across = cross(offset, u).abs();
        let width = across.hypot(scale_um);
        let plateau = a.delta_um.min(b.delta_um);
        let flat = 0.5 * (a.delta_um - b.delta_um).abs();
        let f = |s: f64| g(s.hypot(across)) * (reach - (s - along).abs()).clamp(0.0, plateau);
        let kinks = [along - reach, along - flat, along + flat, along + reach];
        return kinks
            .windows(2)
            .map(|k| graded(k[0], k[1], 0.0, width, &f))
            .sum();
    }
    // Inclined cells: for each point of `a`, the integral along `b` about
    // the foot of the perpendicular.
    let (half_a, half_b) = (0.5 * a.delta_um, 0.5 * b.delta_um);
    let inner = |s: f64| {
        let q = [offset[0] + s * u[0], offset[1] + s * u[1]];
        let foot = q[0] * v[0] + q[1] * v[1];
        let across = cross(q, v).abs();
        graded(-half_b, half_b, foot, across.hypot(scale_um), &|t| {
            g((t - foot).hypot(across))
        })
    };
    // The integral along `b` changes fastest where `a` passes one of its ends
    // or crosses its line.
    let end = |t: f64| (t * v[0] - offset[0]) * u[0] + (t * v[1] - offset[1]) * u[1];
    let mut features = [end(-half_b), end(half_b), -cross(offset, v) / sine];
    features.sort_by(f64::total_cmp);
    let mut total = Complex64::new(0.0, 0.0);
    let mut lo = -half_a;
    for (index, &s0) in features.iter().enumerate() {
        let hi = features
            .get(index + 1)
            .map_or(half_a, |&next| (0.5 * (s0 + next)).clamp(lo, half_a));
        total += graded(lo, hi, s0, scale_um, &inner);
        lo = hi;
    }
    total
}

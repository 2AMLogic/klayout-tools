//! The eddy-current correction on the full-wave mesh: what the kernel
//! describes and refuses, and the cell-pair fill.

use std::collections::HashMap;

use num_complex::Complex64;

use super::{EddyQuadrature, LayeredMedium, MU0_H_PER_M};
use crate::contract::{ConductorRequest, FullWavePoint};
use crate::fullwave::ConductorMesh;

impl LayeredMedium {
    /// Every conductor must be a horizontal current through lossless
    /// layers: the thin-wire cells of a current inside a conductive layer
    /// would need that layer's own current distribution.
    pub(crate) fn validate_eddy_conductors(
        &self,
        conductors: &[ConductorRequest],
    ) -> Result<(), String> {
        for conductor in conductors {
            let boxes = conductor
                .boxes
                .iter()
                .map(|b| (b.z0_um.min(b.z1_um), b.z0_um.max(b.z1_um)));
            let outlines = conductor
                .polygons
                .iter()
                .map(|p| (p.z0_um.min(p.z1_um), p.z0_um.max(p.z1_um)));
            for (z0, z1) in boxes.chain(outlines) {
                if let Some(layer) = self.layers.iter().find(|layer| {
                    layer.conductivity_s_per_m > 0.0 && z0 < layer.z1_um && z1 > layer.z0_um
                }) {
                    return Err(format!(
                        "conductor {:?} spans z = {z0}..{z1} um, inside the conductive layer \
                         z = {}..{} um ({} S/m): the substrate eddy-current kernel describes \
                         horizontal currents in lossless layers, not inside a conductor",
                        conductor.name, layer.z0_um, layer.z1_um, layer.conductivity_s_per_m
                    ));
                }
            }
        }
        Ok(())
    }
}

/// The substrate's correction to the partial-impedance matrix between
/// every conductor pair, filled into `points` (one per frequency, ohms,
/// additive to the full-wave impedance matrix): the same axial mesh as the
/// full-wave solve, with the retarded kernel replaced by the reflected
/// magnetic field.
pub(crate) fn attach_sweep(
    points: &mut [FullWavePoint],
    medium: &LayeredMedium,
    conductors: &[ConductorRequest],
    segment_size_um: f64,
) -> Result<(), String> {
    medium.validate_eddy_conductors(conductors)?;
    let layout = crate::geometry::classify_full_wave_bars(conductors)?;
    let meshes = crate::fullwave::build_mesh(&layout, segment_size_um)?;
    let names: Vec<&str> = conductors.iter().map(|c| c.name.as_str()).collect();
    for point in points.iter_mut() {
        let z = impedance_matrix(medium, &meshes, &names, point.frequency_hz, None)?;
        point.substrate_impedance_real_ohm = Some(rows(&z, |v| v.re));
        point.substrate_impedance_imag_ohm = Some(rows(&z, |v| v.im));
    }
    Ok(())
}

fn rows(z: &[Vec<Complex64>], part: impl Fn(Complex64) -> f64) -> Vec<Vec<f64>> {
    z.iter()
        .map(|row| row.iter().map(|v| part(*v)).collect())
        .collect()
}

/// `numerical` forces the integrated kernel on that grid (the tests'
/// reference); `None` takes the closed form wherever one exists.
pub(super) fn impedance_matrix(
    medium: &LayeredMedium,
    meshes: &[ConductorMesh],
    names: &[&str],
    frequency_hz: f64,
    numerical: Option<&EddyQuadrature>,
) -> Result<Vec<Vec<Complex64>>, String> {
    for (mesh, name) in meshes.iter().zip(names) {
        if mesh.cells.iter().any(|cell| cell.direction[2] != 0.0) {
            return Err(format!(
                "conductor {name:?} carries its current along z: the substrate eddy-current \
                 kernel describes horizontal currents only (a vertical current reaches the \
                 stack through its charge, which is the shunt model) -- drop the vertical bar \
                 from a sweep over a dielectric_stack"
            ));
        }
    }
    let omega = std::f64::consts::TAU * frequency_hz;
    // um-valued geometric sum -> SI ohms, as `fullwave.rs` does.
    let prefactor = Complex64::new(
        0.0,
        omega * MU0_H_PER_M * 1e-6 / (4.0 * std::f64::consts::PI),
    );
    let mut kernel = Kernel {
        medium,
        frequency_hz,
        numerical,
        values: HashMap::new(),
    };
    let n = meshes.len();
    let zero = Complex64::new(0.0, 0.0);
    let mut z = vec![vec![zero; n]; n];
    for (p, mesh_p) in meshes.iter().enumerate() {
        for (q, mesh_q) in meshes.iter().enumerate().skip(p) {
            let mut sum = zero;
            for ci in &mesh_p.cells {
                for cj in &mesh_q.cells {
                    let dot = ci.direction[0] * cj.direction[0] + ci.direction[1] * cj.direction[1];
                    if dot != 0.0 {
                        sum += kernel.at(ci.center_um, cj.center_um)?
                            * (dot * ci.delta_um * cj.delta_um);
                    }
                }
            }
            z[p][q] = prefactor * sum;
            z[q][p] = z[p][q];
        }
    }
    if z.iter().flatten().any(|v| !v.is_finite()) {
        return Err(
            "substrate eddy-current solve produced a non-finite value -- check for degenerate \
             conductor geometry"
                .into(),
        );
    }
    Ok(z)
}

/// Planar translation and azimuthal symmetry: cache exact separations.
struct Kernel<'a> {
    medium: &'a LayeredMedium,
    frequency_hz: f64,
    numerical: Option<&'a EddyQuadrature>,
    values: HashMap<[u64; 3], Complex64>,
}

impl Kernel<'_> {
    fn at(&mut self, source: [f64; 3], field: [f64; 3]) -> Result<Complex64, String> {
        let rho = (source[0] - field[0]).hypot(source[1] - field[1]);
        let (lo, hi) = (source[2].min(field[2]), source[2].max(field[2]));
        let key = [lo.to_bits(), hi.to_bits(), rho.to_bits()];
        if let Some(value) = self.values.get(&key) {
            return Ok(*value);
        }
        let (source, field) = ([0.0, 0.0, lo], [rho, 0.0, hi]);
        let value = match self.numerical {
            Some(quadrature) => {
                self.medium
                    .eddy_greens_numerical(quadrature, self.frequency_hz, source, field)?
            }
            None => self
                .medium
                .eddy_greens_function(self.frequency_hz, source, field)?,
        };
        if self.values.len() >= 65_536 {
            self.values.clear();
        }
        self.values.insert(key, value);
        Ok(value)
    }
}

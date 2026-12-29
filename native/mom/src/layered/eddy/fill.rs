//! The eddy-current correction on the full-wave mesh: what the kernel
//! describes and refuses, and the cell-pair fill.

use std::collections::hash_map::Entry;
use std::collections::HashMap;

use num_complex::Complex64;

use super::cells::{pair_integral, Profile};
use super::{EddyQuadrature, LayeredMedium, MU0_H_PER_M};
use crate::contract::{ConductorRequest, FullWavePoint};
use crate::fullwave::{Cell, ConductorMesh};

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
/// magnetic field and integrated over each pair of cells (`cells.rs`).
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
        profiles: HashMap::new(),
    };
    let n = meshes.len();
    let zero = Complex64::new(0.0, 0.0);
    let mut z = vec![vec![zero; n]; n];
    for (p, mesh_p) in meshes.iter().enumerate() {
        for (q, mesh_q) in meshes.iter().enumerate().skip(p) {
            let mut sum = zero;
            for (i, ci) in mesh_p.cells.iter().enumerate() {
                // A conductor against itself is symmetric in its cells.
                let first = if p == q { i } else { 0 };
                for (j, cj) in mesh_q.cells.iter().enumerate().skip(first) {
                    let dot = ci.direction[0] * cj.direction[0] + ci.direction[1] * cj.direction[1];
                    if dot != 0.0 {
                        let images = if p == q && j > i { 2.0 } else { 1.0 };
                        sum += kernel.cell_pair(ci, cj)? * (dot * images);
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

/// Planar translation and azimuthal symmetry leave the kernel a function of
/// the two heights and the horizontal separation: one [`Profile`] per pair of
/// heights.
struct Kernel<'a> {
    medium: &'a LayeredMedium,
    frequency_hz: f64,
    numerical: Option<&'a EddyQuadrature>,
    profiles: HashMap<[u64; 2], Profile>,
}

impl Kernel<'_> {
    /// The double line integral of the correction over two cells.
    fn cell_pair(&mut self, a: &Cell, b: &Cell) -> Result<Complex64, String> {
        let (za, zb) = (a.center_um[2], b.center_um[2]);
        let (lo, hi) = (za.min(zb), za.max(zb));
        let (medium, frequency_hz, numerical) = (self.medium, self.frequency_hz, self.numerical);
        let Some(scale) = medium.image_distance_um(lo, hi) else {
            return Ok(Complex64::new(0.0, 0.0));
        };
        let value = |rho: f64| {
            let (source, field) = ([0.0, 0.0, lo], [rho, 0.0, hi]);
            match numerical {
                Some(quadrature) => {
                    medium.eddy_greens_numerical(quadrature, frequency_hz, source, field)
                }
                None => medium.eddy_greens_function(frequency_hz, source, field),
            }
        };
        let profile = match self.profiles.entry([lo.to_bits(), hi.to_bits()]) {
            Entry::Occupied(entry) => entry.into_mut(),
            Entry::Vacant(entry) => {
                // The kernel's own endpoint checks, once per height pair.
                value(0.0)?;
                entry.insert(if numerical.is_none() && medium.is_lossless() {
                    Profile::image(scale)
                } else {
                    Profile::tabulated(scale)
                })
            }
        };
        let distance = (a.center_um[0] - b.center_um[0]).hypot(a.center_um[1] - b.center_um[1]);
        profile.cover(distance + 0.5 * (a.delta_um + b.delta_um), value)?;
        Ok(pair_integral(a, b, profile.scale_um, &|rho| {
            profile.at(rho)
        }))
    }
}

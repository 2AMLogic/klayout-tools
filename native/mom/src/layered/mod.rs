//! Quasi-static Green's function of a stratified (layered) medium (issue
//! #10058, phase 1 of the layered-substrate epic #10057).
//!
//! The homogeneous solver's kernel is `1/(4 pi eps0 eps_r r)`. This
//! module replaces the single `eps_r` with a stack of planar layers, each a
//! dielectric of relative permittivity `eps_r` and conductivity `sigma`, with
//! an optional perfect electric conductor (PEC) plane under the bottom layer
//! -- the oxide-over-silicon substrate an on-chip passive sits on.
//!
//! ## Formulation (published literature only)
//!
//! Under the `e^{j omega t}` phasor convention a layer's complex relative
//! permittivity is `eps~ = eps_r - j sigma / (omega eps0)` (its imaginary
//! part is negative for a passive medium, so a lossy capacitor's admittance
//! `j omega C` has a positive real part). The potential of a unit charge at
//! `(0, 0, z')` is the Sommerfeld integral
//!
//! ```text
//! G(rho, z; z') = 1/(4 pi eps0) * Int_0^inf G~(k; z, z') J0(k rho) dk
//! ```
//!
//! where the spectral kernel `G~` satisfies `(d^2/dz^2 - k^2) G~ =
//! -delta(z - z') / eps~_s` in the source layer `s`, is continuous with
//! `eps~ dG~/dz` continuous across every interface, and vanishes on the PEC
//! plane. That is the quasi-static (`k0 -> 0`) limit of the multilayer
//! Green's function of Michalski & Mosig, "Multilayered media Green's
//! functions in integral equation formulations", IEEE Trans. Antennas
//! Propag. 45(3), 1997; the electrostatic form is Chew, *Waves and Fields in
//! Inhomogeneous Media* (IEEE Press, 1995), ch. 2. The source-layer field as
//! direct + single + double reflection is the quasi-static complex-image
//! starting point of Chow, Yang & Howard, "Complex images for electrostatic
//! field computation in multilayered media", IEEE Trans. MTT 39(7), 1991 --
//! which fits the Sommerfeld tail to images; this kernel integrates it
//! numerically instead, so there is no fit to validate.
//!
//! ## Reflection coefficients
//!
//! With layers indexed bottom to top and interface `a` between layers `a-1`
//! and `a`, `gamma[a] = (eps~[a-1] - eps~[a]) / (eps~[a-1] + eps~[a])` is the
//! local reflection coefficient. `ru[a]` is what a wave in layer `a-1` sees
//! looking up across interface `a` and `rd[a]` what a wave in layer `a` sees
//! looking down across it, each folded with the bounces in the layer beyond:
//!
//! ```text
//! ru[a] = (gamma[a] + ru[a+1] E[a]) / (1 + gamma[a] ru[a+1] E[a])
//! rd[a] = (-gamma[a] + rd[a-1] E[a-1]) / (1 - gamma[a] rd[a-1] E[a-1])
//! ```
//!
//! with `E[l] = e^{-2 k h[l]}` the layer's bounce factor, `ru[n] = 0` (open
//! top) and `rd[0] = -1` under a ground plane, else `0`. This module's
//! tests check the assembled kernel term by term against a plain linear
//! solve of the interface conditions -- a different statement of the same
//! physics -- across ground planes at either end and five-layer stacks.

use num_complex::Complex64;

use crate::contract::{ConductorRequest, DielectricStackRequest};
use crate::geometry::Panel;
use crate::solver::EPS0_SI;

pub(crate) mod eddy;
#[cfg(test)]
mod fd_cross_check;
mod sommerfeld;
#[cfg(test)]
mod spectral_check;
#[cfg(test)]
mod tests;

/// Layers are contiguous when their faces agree to this tolerance (um) --
/// absorbs floating-point noise in hand-authored or PDK-derived stacks,
/// never a genuine gap.
const CONTIGUITY_TOL_UM: f64 = 1e-9;

/// One layer of a stratified medium (micrometres, S/m).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Layer {
    /// z of the bottom face; `-inf` for a bottom half-space.
    pub z0_um: f64,
    /// z of the top face; `+inf` for a top half-space.
    pub z1_um: f64,
    /// Relative permittivity (real, positive).
    pub permittivity: f64,
    /// Conductivity (zero for a lossless layer).
    pub conductivity_s_per_m: f64,
}

impl Layer {
    fn thickness_um(&self) -> f64 {
        self.z1_um - self.z0_um
    }

    fn validate_thickness(&self, index: usize) -> Result<(), String> {
        if self.z1_um > self.z0_um {
            return Ok(());
        }
        Err(format!(
            "dielectric stack: layers[{index}] must have z1_um > z0_um, got z0_um = {} \
             and z1_um = {}",
            self.z0_um, self.z1_um
        ))
    }
}

/// A stratified medium: layers bottom to top, the last one a half-space
/// extending to `+inf`, the first optionally a half-space extending to
/// `-inf`, and an optional PEC plane at the bottom face of `layers[0]`.
#[derive(Debug, Clone, PartialEq)]
pub struct LayeredMedium {
    layers: Vec<Layer>,
    ground_z_um: Option<f64>,
}

/// The layered Green's function split by singularity type, each part a
/// coefficient of `1/(4 pi eps0)` in the crate's as-if-metres convention
/// (evaluate with micrometre coordinates as if metres, see
/// `solver::solve_capacitance_matrix_ff`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LayeredGreen {
    /// The singular `1/(eps~ r)` part `c / |r - r'|`: `c = 1/eps~_s` in the
    /// source layer, and the corresponding limit of the transmitted wave
    /// between layers (`2/(eps~_above + eps~_below)` on an interface).
    pub direct: Complex64,
    /// Closed-form image charges `c_inf / sqrt(rho^2 + L^2)`; `1/rho`-
    /// singular only when source and field share an interface plane.
    pub images: Complex64,
    /// The bounded remainder of the numerical Sommerfeld integration.
    pub remainder: Complex64,
}

impl LayeredGreen {
    /// The full Green's function: `potential = charge / (4 pi eps0) * total`.
    pub fn total(&self) -> Complex64 {
        self.direct + self.images + self.remainder
    }
}

/// Up to four spectral terms `c_m(k) e^{-k L_m}` (direct, two single
/// reflections, one double reflection), also for transmission between layers.
#[derive(Debug, Clone, Copy)]
struct Terms {
    len: usize,
    coef: [Complex64; 4],
    /// Path lengths `L_m` in micrometres.
    path_um: [f64; 4],
}

impl Terms {
    fn new() -> Self {
        Self {
            len: 0,
            coef: [Complex64::new(0.0, 0.0); 4],
            path_um: [0.0; 4],
        }
    }

    fn push(&mut self, coef: Complex64, path_um: f64) {
        self.coef[self.len] = coef;
        self.path_um[self.len] = path_um;
        self.len += 1;
    }

    /// Keep the reflection off the source's far face on its own geometric
    /// path. Only full-layer bounces then remain in the coefficients.
    fn push_transmitted(
        &mut self,
        coef: Complex64,
        path_um: f64,
        reflection: Complex64,
        source_distance_um: f64,
    ) {
        self.push(coef, path_um);
        if source_distance_um.is_finite() {
            self.push(coef * reflection, path_um + 2.0 * source_distance_um);
        }
    }
}

impl LayeredMedium {
    /// Validate and assemble a stack. Layers must be ordered bottom to top
    /// and contiguous; the last must be a top half-space; without a ground
    /// plane the first must be a bottom half-space (nothing is defined
    /// below the stack then), with one it must have a finite bottom face.
    pub fn new(layers: Vec<Layer>, ground_plane: bool) -> Result<Self, String> {
        let Some(top) = layers.last() else {
            return Err("dielectric stack needs at least one layer".to_string());
        };
        if !top.z1_um.is_infinite() {
            return Err(
                "dielectric stack: the top layer must extend to +infinity (the background \
                 half-space above the stack)"
                    .to_string(),
            );
        }
        for (index, layer) in layers.iter().enumerate() {
            if !(layer.permittivity.is_finite() && layer.permittivity > 0.0) {
                return Err(format!(
                    "dielectric stack: layers[{index}].permittivity must be finite and \
                     positive, got {}",
                    layer.permittivity
                ));
            }
            if !(layer.conductivity_s_per_m.is_finite() && layer.conductivity_s_per_m >= 0.0) {
                return Err(format!(
                    "dielectric stack: layers[{index}].conductivity_s_per_m must be finite \
                     and non-negative, got {}",
                    layer.conductivity_s_per_m
                ));
            }
            layer.validate_thickness(index)?;
            if index > 0 {
                if let Some(error) = contiguity_error(&layers[index - 1], index, layer) {
                    return Err(error);
                }
            }
        }
        let ground_z_um = if ground_plane {
            let z0 = layers[0].z0_um;
            if !z0.is_finite() {
                return Err(
                    "dielectric stack: a ground plane needs a finite bottom face; the bottom \
                     layer cannot be a half-space"
                        .to_string(),
                );
            }
            Some(z0)
        } else {
            if layers[0].z0_um.is_finite() {
                return Err(
                    "dielectric stack: without a ground plane the bottom layer must extend to \
                     -infinity, since nothing is defined below the stack"
                        .to_string(),
                );
            }
            None
        };
        Ok(Self {
            layers,
            ground_z_um,
        })
    }

    /// Build the medium a `klt mom` request describes: the stack's layers
    /// plus the `background_permittivity` half-space above them.
    pub(crate) fn from_request(
        stack: &DielectricStackRequest,
        background_permittivity: f64,
    ) -> Result<Self, String> {
        if !(background_permittivity.is_finite() && background_permittivity > 0.0) {
            return Err(format!(
                "dielectric stack: background_permittivity must be finite and positive, got {background_permittivity}"
            ));
        }
        if stack.layers.is_empty() {
            return Err("dielectric stack needs at least one layer".to_string());
        }
        if stack.layers.iter().skip(1).any(|layer| layer.ground_plane) {
            return Err(
                "dielectric stack: ground_plane belongs on the bottom layer only -- a plane \
                 between layers would shield everything below it"
                    .to_string(),
            );
        }
        let ground_plane = stack.layers[0].ground_plane;
        let top = stack.layers.last().expect("non-empty").z1_um;
        let mut layers: Vec<Layer> = stack
            .layers
            .iter()
            .map(|layer| Layer {
                z0_um: layer.z0_um,
                z1_um: layer.z1_um,
                permittivity: layer.permittivity,
                conductivity_s_per_m: layer.conductivity_s_per_m,
            })
            .collect();
        if !ground_plane {
            // Validate the supplied slab before extending its material downwards.
            layers[0].validate_thickness(0)?;
            layers[0].z0_um = f64::NEG_INFINITY;
        }
        layers.push(Layer {
            z0_um: top,
            z1_um: f64::INFINITY,
            permittivity: background_permittivity,
            conductivity_s_per_m: 0.0,
        });
        Self::new(layers, ground_plane)
    }

    /// Every part of a conductor, including any exact winding outline, must
    /// lie strictly above the optional ground plane.
    pub(crate) fn validate_conductors(
        &self,
        conductors: &[ConductorRequest],
    ) -> Result<(), String> {
        let Some(ground) = self.ground_z_um else {
            return Ok(());
        };
        for conductor in conductors {
            let boxes = conductor.boxes.iter().map(|b| b.z0_um.min(b.z1_um));
            let outlines = conductor.polygons.iter().map(|p| p.z0_um.min(p.z1_um));
            if boxes.chain(outlines).any(|z| z <= ground) {
                return Err(format!(
                    "conductor {:?} lies at or below the ground plane at z = {ground} um",
                    conductor.name
                ));
            }
        }
        Ok(())
    }

    /// Warn once per conductor when a panel is wider than its gap to the PEC.
    pub(crate) fn ground_gap_warnings(&self, panels: &[Panel], names: &[String]) -> Vec<String> {
        let mut warnings = Vec::new();
        let Some(ground) = self.ground_z_um else {
            return warnings;
        };
        let mut warned = vec![false; names.len()];
        for panel in panels {
            let i = panel.conductor_index;
            let [u, v] = panel.side_vectors;
            let gap = (panel.center[2] - ground) - 0.5 * (u[2].abs() + v[2].abs());
            let width = panel.area_um2.sqrt();
            if gap < width && !warned[i] {
                warnings.push(format!(
                    "conductor {:?} has a {width:.4} um panel within {gap:.4} um of the \
                     ground_plane. Its capacitance to ground may be underestimated. \
                     Reduce panel_size_um and check convergence",
                    names[i]
                ));
                warned[i] = true;
            }
        }
        warnings
    }

    /// The layer containing `z`; a point exactly on an interface belongs to
    /// the layer above it (the Green's function is continuous there, so the
    /// choice does not change the value -- pinned by a test).
    fn layer_of(&self, z: f64) -> usize {
        self.layers
            .iter()
            .position(|layer| z < layer.z1_um)
            .unwrap_or(self.layers.len() - 1)
    }

    pub(crate) fn is_lossless(&self) -> bool {
        self.layers.iter().all(|l| l.conductivity_s_per_m == 0.0)
    }

    pub(crate) fn uniform_open_permittivity(&self) -> Option<f64> {
        let eps = self.layers[0].permittivity;
        (self.ground_z_um.is_none()
            && self.is_lossless()
            && self.layers.iter().all(|l| l.permittivity == eps))
        .then_some(eps)
    }

    /// High-wavenumber image coefficients and vertical distances for a
    /// source and field at the same elevation. Zero-length images share
    /// the panel's direct singularity at an interface.
    pub(crate) fn self_images(&self, frequency: f64, z: f64) -> Vec<(Complex64, f64)> {
        let layer = self.layer_of(z);
        let terms = self.terms(
            &self.complex_permittivities(frequency),
            None,
            layer,
            z,
            layer,
            z,
        );
        (0..terms.len)
            .map(|m| (terms.coef[m], terms.path_um[m]))
            .collect()
    }

    /// The real relative permittivity of the layer containing `z`.
    #[cfg(test)]
    pub(crate) fn permittivity_at(&self, z: f64) -> f64 {
        self.layers[self.layer_of(z)].permittivity
    }

    /// `eps~ = eps_r - j sigma / (omega eps0)` per layer at `frequency_hz`.
    fn complex_permittivities(&self, frequency_hz: f64) -> Vec<Complex64> {
        let omega = std::f64::consts::TAU * frequency_hz;
        self.layers
            .iter()
            .map(|layer| {
                Complex64::new(
                    layer.permittivity,
                    -layer.conductivity_s_per_m / (omega * EPS0_SI),
                )
            })
            .collect()
    }

    /// The spectral terms `sum_m c_m(k) e^{-k L_m}` at wavenumber `k`
    /// (1/um), or their `k -> inf` limit when `k` is `None`.
    fn terms(
        &self,
        eps: &[Complex64],
        k: Option<f64>,
        source_layer: usize,
        zs: f64,
        field_layer: usize,
        z: f64,
    ) -> Terms {
        let n = self.layers.len();
        let (s, i) = (source_layer, field_layer);
        let bounce: Vec<f64> = self
            .layers
            .iter()
            .map(|layer| match (k, layer.thickness_um()) {
                (Some(k), h) if h.is_finite() => (-2.0 * k * h).exp(),
                _ => 0.0,
            })
            .collect();
        let gamma: Vec<Complex64> = (0..n)
            .map(|a| {
                if 1 <= a && a < n {
                    (eps[a - 1] - eps[a]) / (eps[a - 1] + eps[a])
                } else {
                    Complex64::new(0.0, 0.0)
                }
            })
            .collect();
        let zero = Complex64::new(0.0, 0.0);
        let (mut ru, mut rd) = (vec![zero; n + 1], vec![zero; n + 1]);
        rd[0] = if self.ground_z_um.is_some() {
            Complex64::new(-1.0, 0.0)
        } else {
            Complex64::new(0.0, 0.0)
        };
        for a in (1..n).rev() {
            let x = ru[a + 1] * bounce[a];
            ru[a] = (gamma[a] + x) / (Complex64::new(1.0, 0.0) + gamma[a] * x);
        }
        for a in 1..n {
            let x = rd[a - 1] * bounce[a - 1];
            rd[a] = (-gamma[a] + x) / (Complex64::new(1.0, 0.0) - gamma[a] * x);
        }
        let one = Complex64::new(1.0, 0.0);
        let p = one / eps[s];
        let m = one - ru[s + 1] * rd[s] * bounce[s];
        let (dbot, dtop) = (self.layers[s].z0_um, self.layers[s].z1_um);
        let (u, v) = (zs - dbot, dtop - zs);
        let mut terms = Terms::new();
        if i == s {
            terms.push(p / m, (z - zs).abs());
            if u.is_finite() {
                terms.push(p * rd[s] / m, u + (z - dbot));
            }
            if v.is_finite() {
                terms.push(p * ru[s + 1] / m, v + (dtop - z));
            }
            if u.is_finite() && v.is_finite() {
                terms.push(
                    p * ru[s + 1] * rd[s] / m,
                    2.0 * self.layers[s].thickness_um() - (z - zs).abs(),
                );
            }
        } else if i > s {
            let mut amp = p / m;
            for a in s + 1..=i {
                amp = amp * (one + gamma[a]) / (one + gamma[a] * ru[a + 1] * bounce[a]);
            }
            terms.push_transmitted(amp, z - zs, rd[s], u);
            if self.layers[i].thickness_um().is_finite() {
                let d = self.layers[i].z1_um;
                terms.push_transmitted(amp * ru[i + 1], (d - zs) + (d - z), rd[s], u);
            }
        } else {
            let mut amp = p / m;
            for a in (i + 1..=s).rev() {
                amp = amp * (one - gamma[a]) / (one - gamma[a] * rd[a - 1] * bounce[a - 1]);
            }
            terms.push_transmitted(amp, zs - z, ru[s + 1], v);
            if self.layers[i].thickness_um().is_finite() {
                let d = self.layers[i].z0_um;
                terms.push_transmitted(amp * rd[i], (zs - d) + (z - d), ru[s + 1], v);
            }
        }
        terms
    }
}

/// The contiguity error for `layer` sitting on `below`, if any.
fn contiguity_error(below: &Layer, index: usize, layer: &Layer) -> Option<String> {
    if below.z1_um.is_finite() && (below.z1_um - layer.z0_um).abs() <= CONTIGUITY_TOL_UM {
        return None;
    }
    Some(format!(
        "dielectric stack: layers[{index}] (z0_um = {}) must sit directly on layers[{}] \
         (z1_um = {}): layers are ordered bottom to top and must neither overlap nor leave \
         a gap",
        layer.z0_um,
        index - 1,
        below.z1_um
    ))
}

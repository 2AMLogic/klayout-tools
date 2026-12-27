//! Substrate eddy currents in the series impedance (issue #10060, phase 3
//! of the layered-substrate epic #10057): the *magnetic* Green's function
//! of [`super::LayeredMedium`] for horizontal currents, and the correction
//! it adds to the partial-impedance matrix of `fullwave.rs`.
//!
//! [`super::LayeredMedium::greens_function`] is the scalar-potential kernel
//! -- a charge's potential, built from permittivity contrasts. A current
//! over a conductive substrate poses a different problem: its magnetic
//! field induces eddy currents in the conductive layers, and their field
//! changes the current's own flux. This module solves it in the
//! magneto-quasistatic limit (displacement current and retardation
//! neglected -- an on-chip passive below its self-resonance), from
//! published literature only: the vector-potential formulation of a coil
//! over layered conductors (Dodd & Deeds, "Analytical solutions and
//! characteristics of coil probes in the inspection of conducting plates
//! and cylinders", IEEE Trans. Instrum. Meas. IM-17(4), 1968) and the
//! transmission-line analogy for stratified media (Wait, *Electromagnetic
//! Waves in Stratified Media*, Pergamon 1962), with the magnetic boundary
//! condition in place of the electrostatic one.
//!
//! ## Formulation
//!
//! A horizontal current density `J_u` (unit vector `u` parallel to the
//! layers) splits into a TE part, transverse to the vertical plane through
//! `u`, and a TM part in that plane. The TM part carries the current's
//! charge: it is the shunt problem of #10059, and its line integral
//! vanishes around any closed current loop. The inductive reaction is
//! entirely TE, and the TE field is one scalar. Per lateral wavenumber
//! `k`, `G(k; z, z')` -- the spectral electric field along `u x z`, up to
//! the source's strength -- obeys
//!
//! ```text
//! d^2 G / dz^2 - gamma_j^2 G = -delta(z - z')      in the source layer j = s
//! G, dG/dz continuous at every interface            (mu = mu0 everywhere)
//! G = 0 on the ground plane, G decaying into open half-spaces
//! gamma_j = sqrt(k^2 + j omega mu0 sigma_j)        (Re gamma_j >= 0)
//! ```
//!
//! from Faraday's and Ampere's laws with the displacement current dropped.
//! The correction -- the field of the stack less the primary `exp(-k |z -
//! z'|)`, between points in any lossless layers -- is the Sommerfeld integral
//! `Int_0^inf G~(k; z, z') J0(k rho) dk`; the mutual impedance of two
//! horizontal current cells is `j omega mu0 / (4 pi)` times its double line
//! integral, exactly the static Neumann kernel with `exp(-kL)` replaced by
//! `G~`. With every conductivity zero `gamma_j = k`, no interface reflects
//! a magnetic field and only the ground plane's image survives
//! (`G~ = -exp(-k L)`, the closed-form PEC image). For one conductive
//! half-space `G~ = R(k) exp(-k L)` with `R = (k - g) / (k + g)`, `g` that
//! layer's `gamma`: `R -> 0` as `sigma -> 0`, `R -> -1` as `sigma -> inf`,
//! and `R ~ -j omega mu0 sigma / (4 k^2)` while `k^2 >> omega mu0 sigma`,
//! the `f^2 sigma` loss law of a closed loop at low frequency.
//!
//! ## Endpoints
//!
//! Both endpoints must lie in lossless layers: the source is a prescribed
//! current, and inside a conductor the current is the unknown eddy current
//! this formulation does not carry. Both entry points
//! ([`super::LayeredMedium::eddy_greens_function`] and its numerical
//! reference) reject an endpoint in a layer of positive conductivity with an
//! error naming it -- the condition `eddy/fill.rs` checks for a mesh before
//! any call. A point exactly on an interface belongs to the layer above it,
//! so the surface of a conductive substrate is admissible and the bottom
//! face of a conductive slab is not.
//!
//! ## Reflection coefficients
//!
//! Same recursion as the scalar kernel, with `gamma_j` in place of `k` in
//! every layer's exponentials and the local reflection `(g[a-1] - g[a]) /
//! (g[a-1] + g[a])` -- `G` and `dG/dz` continuous instead of `G` and
//! `eps~ dG/dz`. `tests::eddy_spectral` checks the assembled spectrum
//! against a plain linear solve of these interface conditions, and
//! `tests::eddy` the limits above.
//!
//! ## Quadrature
//!
//! `G~(k)` is analytic for real `k >= 0` (its branch points sit at `k^2 =
//! -j omega mu0 sigma_j`, off the real axis) and bounded by
//! `exp(-k L_min)`, `L_min` the shortest decay length of a wave. It is
//! integrated with 16-point Gauss-Legendre on one panel below the lowest spectral
//! transition (`sqrt(omega mu0 sigma_j)` of a layer, or `1 / (2 h_j)` of
//! its thickness), log-spaced panels of width `ln k` = 1/2 while those
//! transitions and the first zero of `J0(k rho)` are being crossed, then
//! linear panels no longer than two decay lengths `1/L_min` and a
//! half-period of `J0(k rho)`, out to `k = 30 / L_min`. Convergence under
//! refinement of every one of these is pinned by a test.

use num_complex::Complex64;

use super::sommerfeld::{bessel_j0, gl16, J0_FIRST_ZERO};
use super::{Layer, LayeredMedium};

mod fill;

pub(crate) use fill::attach_sweep;

/// Vacuum permeability, H/m -- see `peec.rs` for the pre-/post-2019-SI note.
const MU0_H_PER_M: f64 = 4.0 * std::f64::consts::PI * 1e-7;

/// The quadrature grid of the eddy Sommerfeld integral; [`Self::DEFAULT`]
/// is the validated set.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) struct EddyQuadrature {
    /// Width of one log-spaced panel in `ln k`.
    pub(super) log_panel: f64,
    /// Linear panels are at most this many decay lengths `1/L_min` long.
    pub(super) decay_panel: f64,
    /// The bound `exp(-k L_min)` ends the integration at `depth / L_min`.
    pub(super) truncation_depth: f64,
    /// The flat first panel ends at this fraction of the lowest spectral
    /// transition.
    pub(super) lower_fraction: f64,
}

impl EddyQuadrature {
    pub(in crate::layered) const DEFAULT: Self = Self {
        log_panel: 0.5,
        decay_panel: 2.0,
        truncation_depth: 30.0,
        lower_fraction: 1e-2,
    };

    /// `DEFAULT` with every panel halved and the integral extended.
    #[cfg(test)]
    pub(in crate::layered) const REFINED: Self = Self {
        log_panel: 0.25,
        decay_panel: 1.0,
        truncation_depth: 36.0,
        lower_fraction: 1e-3,
    };
}

/// What a reflected wave is multiplied by beyond its direct path.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Flip {
    /// Off the source layer's bottom face (`rd[s]`), or off the field
    /// layer's bottom face (`rd[i]`).
    Bottom,
    /// Off the source layer's top face (`ru[s+1]`), or off the field
    /// layer's top face (`ru[i+1]`).
    Top,
}

/// One wave: the layers it crosses, each with its path in um. `(None, None)`
/// is the direct-through wave, of which only the difference from the primary
/// belongs to the correction.
#[derive(Debug, Clone)]
pub(super) struct Wave {
    /// The bounce off the source layer's far face, if any.
    pub(super) source: Option<Flip>,
    /// The bounce off the field layer's far face, if any.
    pub(super) field: Option<Flip>,
    pub(super) segments: Vec<(usize, f64)>,
    /// `exp(-k decay_um)` bounds the wave.
    pub(super) decay_um: f64,
}

/// The waves from a source at `zs` (layer `s`) to `z` (layer `i`):
/// `sum_m c_m(k) prod_j exp(-gamma_j p_mj)`.
#[derive(Debug, Clone)]
pub(super) struct Waves {
    pub(super) source_layer: usize,
    pub(super) field_layer: usize,
    pub(super) waves: Vec<Wave>,
}

/// The spectral quantities of a stack at one wavenumber.
struct Reflections {
    gamma: Vec<Complex64>,
    bounce: Vec<Complex64>,
    local: Vec<Complex64>,
    ru: Vec<Complex64>,
    rd: Vec<Complex64>,
}

impl LayeredMedium {
    /// The stack's correction to the magnetic field of a horizontal current
    /// at `source` on one at `field` (um, both in lossless layers), at a
    /// positive finite
    /// `frequency_hz`: `Int_0^inf G~(k) J0(k rho) dk` in 1/um, the same
    /// as-if-metres convention as [`Self::greens_function`]. Its product
    /// with `j omega mu0 / (4 pi)` and a cell pair's `dl . dl'` is ohms.
    /// Zero without a ground plane or a conductive layer; the closed-form
    /// image when every layer is lossless; integrated numerically
    /// otherwise.
    ///
    /// An endpoint in a layer of positive conductivity is an error naming
    /// it, the precondition `fill.rs` checks for a mesh before any call. A
    /// point exactly on an interface belongs to the layer above it: the
    /// surface of a conductive substrate is admissible, the bottom face of
    /// a conductive slab is not.
    pub fn eddy_greens_function(
        &self,
        frequency_hz: f64,
        source: [f64; 3],
        field: [f64; 3],
    ) -> Result<Complex64, String> {
        self.eddy_check(frequency_hz, source, field)?;
        if self.ground_z_um.is_none() && self.is_lossless() {
            return Ok(Complex64::new(0.0, 0.0));
        }
        if !self.is_lossless() {
            return self.eddy_greens_numerical(
                &EddyQuadrature::DEFAULT,
                frequency_hz,
                source,
                field,
            );
        }
        // No dielectric interface reflects a magnetic field: one image.
        let ground = self
            .ground_z_um
            .expect("a lossless stack that reflects has a ground plane");
        let path = (source[2] - ground) + (field[2] - ground);
        let rho = (source[0] - field[0]).hypot(source[1] - field[1]);
        Ok(Complex64::new(-1.0 / rho.hypot(path), 0.0))
    }

    /// [`Self::eddy_greens_function`] always integrated on an explicit
    /// quadrature grid -- the reference the closed form and the default
    /// grid are checked against -- under the same endpoint checks.
    pub(super) fn eddy_greens_numerical(
        &self,
        quadrature: &EddyQuadrature,
        frequency_hz: f64,
        source: [f64; 3],
        field: [f64; 3],
    ) -> Result<Complex64, String> {
        self.eddy_check(frequency_hz, source, field)?;
        let (zs, z) = (source[2], field[2]);
        let rho = (source[0] - field[0]).hypot(source[1] - field[1]);
        let omega = std::f64::consts::TAU * frequency_hz;
        // omega mu0 sigma per layer, in 1/um^2.
        let q: Vec<f64> = self
            .layers
            .iter()
            .map(|layer| omega * MU0_H_PER_M * layer.conductivity_s_per_m * 1e-12)
            .collect();
        let waves = self.eddy_waves(zs, z);
        let shortest = waves
            .waves
            .iter()
            .map(|wave| wave.decay_um)
            .fold(f64::INFINITY, f64::min);
        if shortest == 0.0 {
            return Err(format!(
                "source or field point lies on the surface of a reflecting layer (z = {zs} um \
                 and z = {z} um): the eddy-current kernel is singular there"
            ));
        }
        let k_max = quadrature.truncation_depth / shortest;
        let half_period = if rho > 0.0 {
            std::f64::consts::PI / rho
        } else {
            f64::INFINITY
        };
        let linear = half_period.min(quadrature.decay_panel / shortest);
        let k_split = if rho > 0.0 {
            (J0_FIRST_ZERO / rho).min(k_max)
        } else {
            k_max
        };
        // Log panels resolve the layer transitions until their own width
        // in k outgrows the linear panel, or J0 starts to oscillate.
        let k_log = k_split.min(linear / (quadrature.log_panel.exp() - 1.0).max(1e-300));
        let lowest = self
            .layers
            .iter()
            .zip(&q)
            .filter_map(|(layer, &q)| {
                let thickness = layer
                    .thickness_um()
                    .is_finite()
                    .then(|| 1.0 / (2.0 * layer.thickness_um()));
                let skin = (q > 0.0).then(|| q.sqrt());
                match (thickness, skin) {
                    (Some(a), Some(b)) => Some(a.min(b)),
                    (a, b) => a.or(b),
                }
            })
            .fold(f64::INFINITY, f64::min);
        let k_lo = (quadrature.lower_fraction * lowest).min(k_log);
        let integrand =
            |k: f64| -> Complex64 { self.eddy_spectrum(k, &q, &waves) * bessel_j0(k * rho) };
        let mut total = gl16(&integrand, 0.0, k_lo);
        let (t_hi, t_lo) = (k_log.ln(), k_lo.ln());
        let panels = ((t_hi - t_lo) / quadrature.log_panel).ceil().max(0.0) as usize;
        let step = (t_hi - t_lo) / panels.max(1) as f64;
        for panel in 0..panels {
            let t_b = t_hi - step * panel as f64;
            total += gl16(&|t| integrand(t.exp()) * t.exp(), t_b - step, t_b);
        }
        let mut a = k_log;
        while a < k_max {
            let b = (a + linear).min(k_max);
            total += gl16(&integrand, a, b);
            a = b;
        }
        if total.is_finite() {
            Ok(total)
        } else {
            Err("non-finite eddy-current kernel -- check the layer stack and frequency".into())
        }
    }

    /// Errors for a non-positive frequency, non-finite points and points on
    /// or below the ground plane, as [`Self::greens_function_with`] does,
    /// and for an endpoint in a layer of positive conductivity: the
    /// magneto-quasistatic source is a prescribed current, which a
    /// conductor's own eddy current is not. An endpoint exactly on an
    /// interface belongs to the layer above it (`Self::layer_of`).
    fn eddy_check(
        &self,
        frequency_hz: f64,
        source: [f64; 3],
        field: [f64; 3],
    ) -> Result<(), String> {
        if !(frequency_hz.is_finite() && frequency_hz > 0.0) {
            return Err(
                "the eddy-current kernel needs an explicit positive frequency in Hz".to_string(),
            );
        }
        for (label, point) in [("source", source), ("field", field)] {
            if !point.iter().all(|c| c.is_finite()) {
                return Err(format!("{label} point must have finite coordinates"));
            }
            if let Some(ground) = self.ground_z_um.filter(|&ground| point[2] <= ground) {
                return Err(format!(
                    "{label} point at z = {} um lies on or below the ground plane at z = {ground} \
                     um",
                    point[2]
                ));
            }
            let layer = &self.layers[self.layer_of(point[2])];
            if layer.conductivity_s_per_m > 0.0 {
                return Err(format!(
                    "{label} point at z = {} um lies in the conductive layer z = {}..{} um ({} \
                     S/m): the eddy-current kernel describes horizontal currents in lossless \
                     layers, not inside a conductor",
                    point[2], layer.z0_um, layer.z1_um, layer.conductivity_s_per_m
                ));
            }
        }
        Ok(())
    }

    /// The waves of the correction: the reflections of `terms`, and what its
    /// direct term differs from the primary field (`fullwave.rs`'s own
    /// kernel) by.
    pub(super) fn eddy_waves(&self, zs: f64, z: f64) -> Waves {
        let (s, i) = (self.layer_of(zs), self.layer_of(z));
        let (dbot, dtop) = (self.layers[s].z0_um, self.layers[s].z1_um);
        let (u, v) = (zs - dbot, dtop - zs);
        let h = self.layers[s].thickness_um();
        // The layers strictly between the source's and the field's.
        let between = s.min(i) + 1..s.max(i);
        let mut waves = Vec::new();
        let mut push = |source: Option<Flip>, field: Option<Flip>, segments: Vec<(usize, f64)>| {
            waves.push(Wave {
                source,
                field,
                decay_um: segments.iter().map(|&(_, path)| path).sum(),
                segments,
            })
        };
        if i == s {
            if u.is_finite() {
                push(Some(Flip::Bottom), None, vec![(s, u + (z - dbot))]);
            }
            if v.is_finite() {
                push(Some(Flip::Top), None, vec![(s, v + (dtop - z))]);
            }
            if u.is_finite() && v.is_finite() {
                push(
                    Some(Flip::Bottom),
                    Some(Flip::Top),
                    vec![(s, 2.0 * h - (z - zs).abs())],
                );
            }
        } else {
            let up = i > s;
            // The source layer's exit face, and its far one.
            let (first, back) = if up { (v, u) } else { (u, v) };
            let source_flip = if up { Flip::Bottom } else { Flip::Top };
            let mut base = vec![(s, first)];
            base.extend(between.clone().map(|j| (j, self.layers[j].thickness_um())));
            let (below, above) = (z - self.layers[i].z0_um, self.layers[i].z1_um - z);
            let (near, beyond) = if up { (below, above) } else { (above, below) };
            let h_i = self.layers[i].thickness_um();
            let far = h_i.is_finite().then_some(h_i + beyond);
            let far_flip = if up { Flip::Top } else { Flip::Bottom };
            let mut flipped = base.clone();
            if back.is_finite() {
                flipped[0].1 += 2.0 * back;
                push(
                    Some(source_flip),
                    None,
                    [flipped.clone(), vec![(i, near)]].concat(),
                );
            }
            if let Some(far) = far {
                let field = Some(far_flip);
                push(None, field, [base, vec![(i, far)]].concat());
                if back.is_finite() {
                    push(Some(source_flip), field, [flipped, vec![(i, far)]].concat());
                }
            }
        }
        // The direct-through wave differs from the primary only behind a
        // conductive layer, or when reflectors on both sides of the source
        // layer make it bounce (`1 / M - 1`), which alone decays over a
        // further round trip.
        let conductive = |layer: &Layer| layer.conductivity_s_per_m > 0.0;
        let screened = between.clone().any(|j| conductive(&self.layers[j]));
        let cavity = self.layers[s + 1..].iter().any(conductive)
            && (self.ground_z_um.is_some() || self.layers[..s].iter().any(conductive));
        if screened || cavity {
            let (lo, hi) = (zs.min(z), zs.max(z));
            let through = (s.min(i)..=s.max(i)).map(|j| {
                let layer = &self.layers[j];
                (j, hi.min(layer.z1_um) - lo.max(layer.z0_um))
            });
            push(None, None, through.collect());
            if let Some(wave) = waves.last_mut().filter(|_| !screened) {
                wave.decay_um += 2.0 * h;
            }
        }
        Waves {
            source_layer: s,
            field_layer: i,
            waves,
        }
    }

    /// `sum_m c_m(k) prod_j exp(-gamma_j p_mj)` at wavenumber `k` (1/um);
    /// `q` is `omega mu0 sigma` per layer, in 1/um^2.
    pub(super) fn eddy_spectrum(&self, k: f64, q: &[f64], waves: &Waves) -> Complex64 {
        let r = self.eddy_reflections(k, q);
        let (s, i) = (waves.source_layer, waves.field_layer);
        let one = Complex64::new(1.0, 0.0);
        let m = one - r.ru[s + 1] * r.rd[s] * r.bounce[s];
        let mut amp = one / m;
        for a in s + 1..=i {
            let (g, x) = (r.local[a], r.ru[a + 1] * r.bounce[a]);
            amp *= (one + g) / (one + g * x);
        }
        for a in (i + 1..=s).rev() {
            let (g, x) = (r.local[a], r.rd[a - 1] * r.bounce[a - 1]);
            amp *= (one - g) / (one - g * x);
        }
        waves
            .waves
            .iter()
            .map(|wave| {
                let mut c = amp;
                match wave.source {
                    Some(Flip::Bottom) => c *= r.rd[s],
                    Some(Flip::Top) => c *= r.ru[s + 1],
                    None => {}
                }
                match wave.field {
                    Some(Flip::Bottom) => c *= r.rd[i],
                    Some(Flip::Top) => c *= r.ru[i + 1],
                    None => {}
                }
                let value = wave
                    .segments
                    .iter()
                    .fold(c, |value, &(j, path)| value * (-r.gamma[j] * path).exp());
                if wave.source.is_some() || wave.field.is_some() {
                    return value;
                }
                // Less the primary, which `fullwave.rs` already has.
                let path: f64 = wave.segments.iter().map(|&(_, path)| path).sum();
                value - (-k * path).exp()
            })
            .sum()
    }

    /// Per-layer `gamma_j`, bounce factors and the folded reflection
    /// coefficients `ru` (looking up) and `rd` (looking down).
    fn eddy_reflections(&self, k: f64, q: &[f64]) -> Reflections {
        let n = self.layers.len();
        let gamma: Vec<Complex64> = q.iter().map(|&q| Complex64::new(k * k, q).sqrt()).collect();
        let bounce: Vec<Complex64> = self
            .layers
            .iter()
            .zip(&gamma)
            .map(|(layer, g)| match layer.thickness_um() {
                h if h.is_finite() => (-2.0 * *g * h).exp(),
                _ => Complex64::new(0.0, 0.0),
            })
            .collect();
        let local: Vec<Complex64> = (0..n)
            .map(|a| {
                if 1 <= a && a < n {
                    (gamma[a - 1] - gamma[a]) / (gamma[a - 1] + gamma[a])
                } else {
                    Complex64::new(0.0, 0.0)
                }
            })
            .collect();
        let zero = Complex64::new(0.0, 0.0);
        let one = Complex64::new(1.0, 0.0);
        let (mut ru, mut rd) = (vec![zero; n + 1], vec![zero; n + 1]);
        rd[0] = if self.ground_z_um.is_some() {
            -one
        } else {
            zero
        };
        for a in (1..n).rev() {
            let x = ru[a + 1] * bounce[a];
            ru[a] = (local[a] + x) / (one + local[a] * x);
        }
        for a in 1..n {
            let x = rd[a - 1] * bounce[a - 1];
            rd[a] = (-local[a] + x) / (one - local[a] * x);
        }
        Reflections {
            gamma,
            bounce,
            local,
            ru,
            rd,
        }
    }
}

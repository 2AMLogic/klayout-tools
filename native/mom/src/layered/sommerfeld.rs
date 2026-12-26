//! Numerical evaluation of the layered Sommerfeld integral
//! `Int_0^inf G~(k) J0(k rho) dk` for [`super::LayeredMedium`].
//!
//! Every spectral term has the form `c(k) e^{-kL}` with `L >= 0` a path
//! length and `c(k)` a rational function of the layer bounce factors
//! `e^{-2 k h}`, so `c(k) -> c_inf` as `k -> inf`. The integral is split
//! into the closed-form image charges `c_inf / sqrt(rho^2 + L^2)` and a
//! remainder `Int (c(k) - c_inf) e^{-kL} J0(k rho) dk`. Reflections from the
//! source's far face in a cross-layer pair have their own paths (additional
//! length `2u` or `2v`), so the only exponentials in the coefficients are
//! full-layer bounces. For a fixed stack the remainder integrand decays as
//! `O(e^{-k Lambda})`, where `Lambda = min(L) + 2 h_min` over the finite
//! layers. The prefactor depends on the permittivities and the coefficients.
//! The remainder is integrated with 16-point Gauss-Legendre
//! on
//!
//! - one panel on `[0, k_lo]`, where `k_lo = 1e-4 / (2 h_max)` is far below
//!   the thickest layer's spectral transition (`k ~ 1/(2h)`), so the
//!   integrand is flat there;
//! - log-spaced panels of width `ln(k)` = 2 while `k` is below the decay
//!   scale `1/Lambda` -- a grid uniform in `k` and keyed to the thinnest
//!   layer would step straight over a 750 um wafer's abrupt transition at
//!   `k ~ 7e-4`, which is exactly the oxide-over-wafer scale separation
//!   this kernel exists for;
//! - linear panels no longer than two decay lengths `1/Lambda` (the
//!   `e^{-k Lambda}` fall-off is faster than any log panel once source and
//!   field sit at different heights), and in the oscillatory region no
//!   longer than a half-period of `J0(k rho)`, out to `k = 30 / Lambda`,
//!   where the exponential decay factor is below `9e-14`.
//!
//! Convergence under refinement of all of these is pinned by
//! `tests::the_remainder_is_converged_under_quadrature_refinement`.

use num_complex::Complex64;

use super::{Layer, LayeredGreen, LayeredMedium, Terms};

/// The quadrature grid; [`Quadrature::DEFAULT`] is the validated set.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Quadrature {
    /// Width of one log-spaced panel in `ln k`.
    pub log_panel: f64,
    /// Panels are at most this many decay lengths `1/Lambda` long.
    pub decay_panel: f64,
    /// The remainder bound `e^{-k Lambda}` ends the integration here.
    pub truncation_depth: f64,
    /// The integrand below `k_lo = lower_tail_fraction / (2 h_max)`
    /// contributes at most this fraction of the thickest layer's scale.
    pub lower_tail_fraction: f64,
}

impl Quadrature {
    /// `e^{-30} ~ 9e-14`: the exponential factor at the truncation point.
    pub const DEFAULT: Self = Self {
        log_panel: 2.0,
        decay_panel: 2.0,
        truncation_depth: 30.0,
        lower_tail_fraction: 1e-4,
    };
}

/// Where source and field sit relative to the stack: their layers, their
/// heights and their lateral separation.
#[derive(Debug, Clone, Copy)]
struct Separation {
    source_layer: usize,
    field_layer: usize,
    zs: f64,
    z: f64,
    rho: f64,
}

/// Gauss-Legendre 16-point rule on `[-1, 1]` (Abramowitz & Stegun, table
/// 25.4).
const GL16_NODES: [f64; 16] = [
    -0.989_400_934_991_649_9,
    -0.944_575_023_073_232_6,
    -0.865_631_202_387_831_8,
    -0.755_404_408_355_003,
    -0.617_876_244_402_643_8,
    -0.458_016_777_657_227_4,
    -0.281_603_550_779_258_9,
    -0.095_012_509_837_637_44,
    0.095_012_509_837_637_44,
    0.281_603_550_779_258_9,
    0.458_016_777_657_227_4,
    0.617_876_244_402_643_8,
    0.755_404_408_355_003,
    0.865_631_202_387_831_8,
    0.944_575_023_073_232_6,
    0.989_400_934_991_649_9,
];
const GL16_WEIGHTS: [f64; 16] = [
    0.027_152_459_411_754_095,
    0.062_253_523_938_647_89,
    0.095_158_511_682_492_78,
    0.124_628_971_255_533_87,
    0.149_595_988_816_576_73,
    0.169_156_519_395_002_54,
    0.182_603_415_044_923_6,
    0.189_450_610_455_068_5,
    0.189_450_610_455_068_5,
    0.182_603_415_044_923_6,
    0.169_156_519_395_002_54,
    0.149_595_988_816_576_73,
    0.124_628_971_255_533_87,
    0.095_158_511_682_492_78,
    0.062_253_523_938_647_89,
    0.027_152_459_411_754_095,
];

/// First zero of `J0`: where the integrand's oscillation starts.
pub(super) const J0_FIRST_ZERO: f64 = 2.404_825_557_695_773;

impl LayeredMedium {
    /// The quasi-static Green's function between `source` and `field`
    /// (um) at an explicit positive `frequency_hz`, on the validated default
    /// quadrature grid. Both points must be distinct, finite and above any
    /// ground plane.
    pub fn greens_function(
        &self,
        frequency_hz: f64,
        source: [f64; 3],
        field: [f64; 3],
    ) -> Result<LayeredGreen, String> {
        self.greens_function_with(&Quadrature::DEFAULT, frequency_hz, source, field)
    }

    /// [`Self::greens_function`] on an explicit quadrature grid.
    ///
    /// Conductive layers are lossy dielectrics here: their complex
    /// permittivity is undefined at DC, so the frequency must be positive
    /// and finite even for an all-lossless stack (where the result does
    /// not depend on it). Points on or below the ground plane, and the
    /// coincident source/field point, are errors.
    pub(super) fn greens_function_with(
        &self,
        quadrature: &Quadrature,
        frequency_hz: f64,
        source: [f64; 3],
        field: [f64; 3],
    ) -> Result<LayeredGreen, String> {
        if !(frequency_hz.is_finite() && frequency_hz > 0.0) {
            return Err(
                "layered Green's function needs an explicit positive frequency in Hz: a \
                 conductive layer's phasor permittivity eps~ = eps_r - j sigma / (omega eps0) \
                 is undefined at DC"
                    .to_string(),
            );
        }
        for (label, point) in [("source", source), ("field", field)] {
            if !point.iter().all(|c| c.is_finite()) {
                return Err(format!("{label} point must have finite coordinates"));
            }
            if let Some(ground) = self.ground_z_um.filter(|&ground| point[2] <= ground) {
                return Err(format!(
                    "{label} point at z = {} um lies on or below the ground plane at z = \
                     {ground} um",
                    point[2]
                ));
            }
        }
        let (zs, z) = (source[2], field[2]);
        let rho = ((source[0] - field[0]).powi(2) + (source[1] - field[1]).powi(2)).sqrt();
        if rho == 0.0 && zs == z {
            return Err(
                "source and field points coincide: the Green's function is singular there"
                    .to_string(),
            );
        }
        let eps = self.complex_permittivities(frequency_hz);
        let at = Separation {
            source_layer: self.layer_of(zs),
            field_layer: self.layer_of(z),
            zs,
            z,
            rho,
        };
        let infinity = self.terms(&eps, None, at.source_layer, zs, at.field_layer, z);
        let mut green = LayeredGreen {
            direct: Complex64::new(0.0, 0.0),
            images: Complex64::new(0.0, 0.0),
            remainder: Complex64::new(0.0, 0.0),
        };
        // The first term of every branch is the singular `1/|r - r'|` part
        // (continuous across interfaces, so also between different layers).
        green.direct = infinity.coef[0] / rho.hypot(infinity.path_um[0]);
        for m in 1..infinity.len {
            green.images += infinity.coef[m] / rho.hypot(infinity.path_um[m]);
        }
        green.remainder = self.remainder(quadrature, &eps, &infinity, &at);
        Ok(green)
    }

    /// `Int_0^inf sum_m (c_m(k) - c_m(inf)) e^{-k L_m} J0(k rho) dk`.
    fn remainder(
        &self,
        quadrature: &Quadrature,
        eps: &[Complex64],
        infinity: &Terms,
        at: &Separation,
    ) -> Complex64 {
        let Separation {
            source_layer: s,
            field_layer: i,
            zs,
            z,
            rho,
        } = *at;
        let zero = Complex64::new(0.0, 0.0);
        let finite: Vec<f64> = self
            .layers
            .iter()
            .map(Layer::thickness_um)
            .filter(|h| h.is_finite())
            .collect();
        if finite.is_empty() {
            // Two half-spaces: every coefficient is already its own limit.
            return zero;
        }
        let h_min = finite.iter().copied().fold(f64::INFINITY, f64::min);
        let h_max = finite.iter().copied().fold(0.0, f64::max);
        let lambda = (0..infinity.len)
            .map(|m| infinity.path_um[m] + 2.0 * h_min)
            .fold(f64::INFINITY, f64::min);
        let k_max = quadrature.truncation_depth / lambda;
        let k_split = k_max.min(if rho > 0.0 {
            J0_FIRST_ZERO / rho
        } else {
            k_max
        });
        let k_log = k_split.min(quadrature.decay_panel / lambda);
        let k_lo = k_log.min(quadrature.lower_tail_fraction / (2.0 * h_max));
        let integrand = |k: f64| -> Complex64 {
            let terms = self.terms(eps, Some(k), s, zs, i, z);
            (0..terms.len).fold(zero, |sum, m| {
                sum + (terms.coef[m] - infinity.coef[m]) * (-k * terms.path_um[m]).exp()
            }) * bessel_j0(k * rho)
        };
        // A medium whose spectral coefficients do not depend on k (identical
        // neighbouring permittivities, a bare ground plane) has an empty
        // remainder; three exact zeros say so without an integration pass.
        if [k_lo, (k_lo * k_log).sqrt(), k_log]
            .iter()
            .all(|&k| integrand(k) == zero)
        {
            return zero;
        }
        // One flat panel, then log-spaced panels while the integrand is
        // governed by the layer transitions (below the decay scale
        // `1/Lambda`), then linear panels no longer than `decay_panel`
        // decay lengths and no longer than a half-period of `J0(k rho)`:
        // past `1/Lambda` the e^{-k Lambda} fall-off is faster than any log
        // panel and must be resolved directly.
        let k_decay = quadrature.decay_panel / lambda;
        let k_log = k_split.min(k_decay);
        let mut total = gl16(&integrand, 0.0, k_lo);
        let (t_hi, t_lo) = (k_log.ln(), k_lo.ln());
        let panels = ((t_hi - t_lo) / quadrature.log_panel).ceil().max(0.0) as usize;
        let step = (t_hi - t_lo) / panels.max(1) as f64;
        for panel in 0..panels {
            let t_b = t_hi - step * panel as f64;
            total += gl16(&|t| integrand(t.exp()) * t.exp(), t_b - step, t_b);
        }
        let panel = if rho > 0.0 {
            k_decay.min(std::f64::consts::PI / rho)
        } else {
            k_decay
        };
        let mut a = k_log;
        while a < k_max {
            let b = (a + panel).min(k_max);
            total += gl16(&integrand, a, b);
            a = b;
        }
        total
    }
}

/// The 16-point Gauss-Legendre rule of `f` on `[a, b]`.
pub(super) fn gl16(f: &impl Fn(f64) -> Complex64, a: f64, b: f64) -> Complex64 {
    let half = 0.5 * (b - a);
    GL16_NODES
        .iter()
        .zip(&GL16_WEIGHTS)
        .fold(Complex64::new(0.0, 0.0), |sum, (x, w)| {
            sum + w * f(a + half * (x + 1.0))
        })
        * half
}

/// `J0(x)`: the exact power series `sum_m (-1)^m (x^2/4)^m / (m!)^2` below
/// `|x| < 16` (to round-off, with at most six digits of cancellation at
/// the top of the range), and the Hankel asymptotic series
/// `(2/(pi x))^0.5 [P cos(x - pi/4) + Q sin(x - pi/4)]`, `P = sum_j (-1)^j
/// c_{2j}`, `Q = sum_j (-1)^j c_{2j+1}`, `c_{k+1} = c_k (2k+1)^2 / ((k+1)
/// 8 x)` (DLMF 10.17.3-4), truncated after twelve terms beyond -- at
/// `x = 16` the thirteenth term is below `1e-13`.
pub(super) fn bessel_j0(x: f64) -> f64 {
    let ax = x.abs();
    if ax < 16.0 {
        let (mut term, mut sum) = (1.0, 1.0);
        for m in 1..60 {
            term *= -(x * x / 4.0) / (m as f64 * m as f64);
            sum += term;
            if term.abs() < 1e-18 * sum.abs() {
                break;
            }
        }
        return sum;
    }
    let (mut p, mut q, mut c) = (1.0, 0.0, 1.0);
    for k in 0..12 {
        c *= (2 * k + 1) as f64 * (2 * k + 1) as f64 / ((k + 1) as f64 * 8.0 * ax);
        if k % 2 == 0 {
            q += if (k / 2) % 2 == 0 { c } else { -c };
        } else {
            p += if ((k + 1) / 2) % 2 == 1 { -c } else { c };
        }
    }
    let omega = ax - std::f64::consts::FRAC_PI_4;
    (2.0 / (std::f64::consts::PI * ax)).sqrt() * (p * omega.cos() + q * omega.sin())
}

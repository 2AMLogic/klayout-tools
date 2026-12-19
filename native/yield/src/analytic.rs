//! The analytic cross-check's request and report shapes (issue #817): a
//! closed-form distribution the caller supplies, checked against a
//! measurement's empirical mean/stddev by `estimate`'s
//! `analytic_cross_check_report`.
//!
//! A sibling of `contract.rs` -- which imports both types -- so that file
//! stays within its per-file size ceiling, the way `sigma_target.rs` holds
//! the sigma target's own types.

use serde::{Deserialize, Serialize};

use crate::contract::Interval;

/// One closed-form distribution `klt yield` can check a measurement's
/// empirical mean/stddev against. Deliberately data-driven rather than a
/// PDK-specific model lookup: the caller supplies the physical parameters (or
/// the sigma itself), and this crate does the closed-form arithmetic and the
/// statistical comparison.
#[derive(Debug, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum AnalyticCrossCheckRequest {
    /// Thermal (`kT/C`) sampled-capacitor noise: `sigma = sqrt(kB * T / C)`,
    /// zero-mean unless `analytic_mean` overrides it (e.g. a known offset
    /// riding on top of the noise floor).
    KtcNoise {
        /// Sampling capacitance, in farads.
        capacitance_f: f64,
        /// Absolute temperature, in kelvin.
        #[serde(default = "default_temperature_k")]
        temperature_k: f64,
        #[serde(default)]
        analytic_mean: Option<f64>,
    },
    /// A mismatch-dominated offset/spread with a known sigma (e.g. a
    /// Pelgrom-model prediction the caller has already evaluated), in the
    /// measurement's own units.
    MismatchOffset {
        sigma: f64,
        #[serde(default)]
        mean: Option<f64>,
    },
}

fn default_temperature_k() -> f64 {
    300.0
}

/// The analytic model's prediction, the sample's own empirical mean/stddev,
/// and the discrepancy between them.
#[derive(Debug, Serialize)]
pub struct AnalyticCrossCheckReport {
    /// `"ktc_noise"` / `"mismatch_offset"`.
    pub kind: String,
    pub analytic_mean: f64,
    pub analytic_stddev: f64,
    pub empirical_mean: f64,
    pub empirical_stddev: f64,
    /// Confidence interval for the empirical stddev (same confidence level
    /// as the rest of the report), via the same asymptotic
    /// `Var(sigma_hat) = sigma^2/(2n)` approximation `yield.normal`'s
    /// delta-method interval uses.
    pub empirical_stddev_confidence_interval: Interval,
    /// Confidence interval for the empirical mean (`Var(mu_hat) = sigma^2/n`).
    pub empirical_mean_confidence_interval: Interval,
    /// `(empirical_stddev - analytic_stddev) / analytic_stddev`.
    pub stddev_relative_delta: f64,
    /// `empirical_mean - analytic_mean`, in the measurement's own units.
    pub mean_delta: f64,
    /// `"consistent"` when both the analytic mean and stddev fall inside
    /// their empirical confidence intervals; `"inconsistent"` otherwise.
    pub verdict: String,
}

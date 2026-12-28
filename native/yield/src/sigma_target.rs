//! The optional `limits.target_sigma` gate (issue #2873) and its per-corner
//! scope (issue #9408).
//!
//! The gate asks whether the sample mean +/- `k` sample standard deviations
//! lie inside `[min, max]` -- i.e. `capability.sigma_to_spec >= k` -- judged
//! on the **lower** confidence bound, never the point estimate. By default
//! that is one judgement on the pooled draw. A multi-corner Monte Carlo draw
//! is pooled, though, and pooling *averages* across corners: a corner whose
//! own sigma-to-spec is below `k` hides behind a pool that passes, and the
//! pool is not a bound on the worst corner. `limits.target_sigma_scope:
//! "per_corner"` therefore runs the same lower-bound rule once per
//! originating corner, on that corner's own draw at that corner's own sample
//! count, and the measurement passes only if every corner does.

use serde::{Deserialize, Serialize};

use crate::contract::{Capability, MeasurementRequest, SamplingRequest};
use crate::stats;

/// Which population [`Limits::target_sigma`] is judged on (issue #9408).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SigmaScope {
    /// One gate on the pooled draw -- the behaviour since issue #2873.
    #[default]
    Pooled,
    /// One gate per originating corner, on that corner's own draw.
    PerCorner,
}

impl SigmaScope {
    pub(crate) fn is_pooled(&self) -> bool {
        matches!(self, Self::Pooled)
    }
}

/// The parametric sigma-multiple qualification verdict (issue #2873).
#[derive(Debug, Serialize)]
pub struct SigmaTarget {
    /// The declared multiple `k`.
    pub k: f64,
    /// `capability.sigma_to_spec` (point estimate); `null` for a degenerate fit.
    pub sigma_to_spec: Option<f64>,
    /// Lower end of `capability.sigma_to_spec_confidence_interval`.
    pub lower_bound: Option<f64>,
    /// Which quantity `met` is judged on -- always `"lower_bound"`.
    pub gate: String,
    /// `lower_bound >= k`. Under `per_corner` scope (see `corners`) it is
    /// `false` if any corner is `false`, `null` if any corner is `null` and
    /// none is `false`, else `true`.
    pub met: Option<bool>,
    /// Why `met` is `null`: `"degenerate_fit"` / `"importance_sampled"` /
    /// `"insufficient_samples"` / `"attribution_missing"` (the reason of the
    /// first unevaluable corner, under `per_corner` scope).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
    /// Present only under `target_sigma_scope: "per_corner"` when the draw
    /// spans more than one corner (issue #9408): one entry per corner, in
    /// first-seen order. `sigma_to_spec`/`lower_bound` above stay the pooled
    /// figures -- what a failing corner hid behind.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub corners: Option<Vec<CornerSigmaTarget>>,
}

/// One corner's own sigma-multiple verdict under `target_sigma_scope:
/// "per_corner"` (issue #9408).
#[derive(Debug, Serialize)]
pub struct CornerSigmaTarget {
    pub corner: String,
    /// Usable samples attributed to this corner.
    pub n: u64,
    /// `null` when the corner was not evaluated (see `reason`).
    pub sigma_to_spec: Option<f64>,
    /// Lower end of this corner's own `sigma_to_spec` interval at `n` draws.
    pub lower_bound: Option<f64>,
    /// `lower_bound >= k`; `null` when not evaluable (see `reason`).
    pub met: Option<bool>,
    /// Why `met` is `null`: `"insufficient_samples"` (fewer draws than the
    /// request's `min_samples`) / `"degenerate_fit"` / `"importance_sampled"`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
}

/// Request-shape checks that belong to the gate: `sample_corners` must be
/// positional with `samples`, and a scope with no `target_sigma` to scope is
/// meaningless.
pub(crate) fn validate(m: &MeasurementRequest) -> Result<(), String> {
    let name = &m.name;
    if let Some(corners) = &m.sample_corners {
        if corners.len() != m.samples.len() {
            return Err(format!(
                "measurement '{name}' has {} sample_corners entries for {} samples: the \
                 per-sample corner list must have the same length and order as `samples`",
                corners.len(),
                m.samples.len()
            ));
        }
    }
    if m.limits.target_sigma.is_none() && m.limits.target_sigma_scope != SigmaScope::Pooled {
        return Err(format!(
            "measurement '{name}' declares limits.target_sigma_scope \"per_corner\" but no \
             limits.target_sigma: a scope with no target_sigma to scope is meaningless"
        ));
    }
    Ok(())
}

/// The declared `target_sigma` verdict for one measurement -- `None` when it
/// declared none -- pushing its warnings onto `warnings`. `pooled` is the
/// capability fitted over the whole draw.
pub(crate) fn evaluate(
    m: &MeasurementRequest,
    pooled: &Capability,
    confidence: f64,
    min_samples: usize,
    warnings: &mut Vec<String>,
) -> Option<SigmaTarget> {
    let name = &m.name;
    let k = m.limits.target_sigma?;
    // Always the pooled figures: under `per_corner` scope they are what the
    // corner entries are read against, and what hid a failing corner before.
    let sigma = pooled.sigma_to_spec;
    let lower = pooled.sigma_to_spec_confidence_interval.map(|i| i.low);
    let importance = matches!(&m.sampling, Some(SamplingRequest::Importance { .. }));
    let corners =
        gate_corners(m).map(|corners| corner_targets(m, &corners, k, confidence, min_samples));
    let (met, reason) = match &corners {
        Some(entries) => combine(entries),
        None if importance => (None, Some("importance_sampled".to_string())),
        None => match lower {
            Some(l) => (Some(l >= k), None),
            None => (None, Some("degenerate_fit".to_string())),
        },
    };
    match &corners {
        Some(entries) if entries.is_empty() => warnings.push(format!(
            "measurement '{name}': target_sigma {k} is scoped per_corner, but the draw was \
             pooled across {} corners with no per-sample corner attribution (sample_corners) \
             -- the per-corner gate could not be evaluated and the measurement cannot pass on it",
            m.source_corners.len()
        )),
        Some(entries) => {
            let unattributed = m
                .sample_corners
                .as_ref()
                .map_or(0, |c| c.iter().filter(|c| c.is_none()).count());
            for c in entries {
                if let Some(r) = &c.reason {
                    warnings.push(format!(
                        "measurement '{name}': corner '{}' target_sigma {k} could not be \
                         evaluated ({r}); the measurement cannot pass on it",
                        c.corner
                    ));
                } else if c.met == Some(false) {
                    warnings.push(format!(
                        "measurement '{name}': corner '{}' sigma_to_spec lower bound {:.4} is \
                         below target_sigma {k}",
                        c.corner,
                        c.lower_bound.unwrap_or(f64::NAN)
                    ));
                }
            }
            if unattributed > 0 {
                warnings.push(format!(
                    "measurement '{name}': {unattributed} of {} sample(s) carry no originating \
                     corner and count toward no per-corner sigma gate",
                    m.samples.len()
                ));
            }
        }
        None => {
            if let Some(r) = &reason {
                warnings.push(format!(
                    "measurement '{name}': target_sigma {k} could not be evaluated ({r}); the \
                     measurement cannot pass on it"
                ));
            } else if met == Some(false) {
                warnings.push(format!(
                    "measurement '{name}': sigma_to_spec lower bound {:.4} is below target_sigma {k}",
                    lower.unwrap_or(f64::NAN)
                ));
            }
        }
    }
    Some(SigmaTarget {
        k,
        sigma_to_spec: sigma,
        lower_bound: lower,
        gate: "lower_bound".to_string(),
        met,
        reason,
        corners: corners.filter(|entries| !entries.is_empty()),
    })
}

/// The corners a `per_corner` gate runs over, or `None` when it does not
/// apply: pooled scope, or a draw naming no more than one corner (the pooled
/// gate already is that corner's own). `source_corners` come first, then any
/// corner the per-sample attribution names that `source_corners` does not.
fn gate_corners(m: &MeasurementRequest) -> Option<Vec<String>> {
    if m.limits.target_sigma_scope != SigmaScope::PerCorner {
        return None;
    }
    let mut corners = m.source_corners.clone();
    for corner in m.sample_corners.iter().flatten().flatten() {
        if !corners.contains(corner) {
            corners.push(corner.clone());
        }
    }
    (corners.len() > 1).then_some(corners)
}

/// One entry per corner: that corner's own draw, judged by the pooled gate's
/// lower-bound rule at the corner's own `n` -- so a corner with few draws gets
/// the wide interval it has earned, never a free ride on the pool's. Fewer
/// draws than the request's `min_samples` is not evaluable. Empty when the
/// request carried no per-sample attribution at all.
fn corner_targets(
    m: &MeasurementRequest,
    corners: &[String],
    k: f64,
    confidence: f64,
    min_samples: usize,
) -> Vec<CornerSigmaTarget> {
    let Some(sample_corners) = &m.sample_corners else {
        return Vec::new();
    };
    let importance = matches!(&m.sampling, Some(SamplingRequest::Importance { .. }));
    corners
        .iter()
        .map(|corner| {
            let own: Vec<f64> = m
                .samples
                .iter()
                .zip(sample_corners)
                .filter(|(_, c)| c.as_deref() == Some(corner.as_str()))
                .map(|(x, _)| *x)
                .collect();
            let n = own.len();
            let evaluated = n >= min_samples;
            let (sigma, lower) = if evaluated {
                // `min_samples >= 2` is `analyze`'s own check; the fallback
                // only names the unreachable case (a zero spread is
                // `degenerate_fit` below).
                let stddev = stats::sample_stddev(&own).unwrap_or(0.0);
                let cap = crate::estimate::capability(
                    stats::mean(&own),
                    stddev,
                    n,
                    &m.limits,
                    confidence,
                );
                (
                    cap.sigma_to_spec,
                    cap.sigma_to_spec_confidence_interval.map(|i| i.low),
                )
            } else {
                (None, None)
            };
            let (met, reason) = match (importance, evaluated, lower) {
                (true, _, _) => (None, Some("importance_sampled")),
                (false, false, _) => (None, Some("insufficient_samples")),
                (false, true, Some(l)) => (Some(l >= k), None),
                (false, true, None) => (None, Some("degenerate_fit")),
            };
            CornerSigmaTarget {
                corner: corner.clone(),
                n: n as u64,
                sigma_to_spec: sigma,
                lower_bound: lower,
                met,
                reason: reason.map(str::to_string),
            }
        })
        .collect()
}

/// Fold the corner verdicts into the measurement's: any failing corner fails
/// it, otherwise an unevaluable one leaves it unevaluable (carrying that
/// corner's reason), otherwise it passes.
fn combine(entries: &[CornerSigmaTarget]) -> (Option<bool>, Option<String>) {
    if entries.is_empty() {
        (None, Some("attribution_missing".to_string()))
    } else if entries.iter().any(|c| c.met == Some(false)) {
        (Some(false), None)
    } else if let Some(c) = entries.iter().find(|c| c.met.is_none()) {
        (None, c.reason.clone())
    } else {
        (Some(true), None)
    }
}

#[cfg(test)]
#[path = "sigma_target_tests.rs"]
mod tests;

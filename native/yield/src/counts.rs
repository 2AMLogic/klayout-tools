//! Count entries: an operating point's binary counts, graded per named
//! criterion (issue #9989).
//!
//! A sample measurement expands a draw into `samples` and can therefore
//! grade only what the per-sample comparison expresses: `target_yield`'s
//! inclusive check of the lower confidence bound, and `exclusive_min` /
//! `exclusive_max` on individual samples. Two common specifications need
//! comparisons that shape cannot state -- a strict upper bound on an error
//! rate, and an inclusive ceiling on an observed loss fraction -- and
//! treating a completed point's rate as one sample would change `N` to the
//! number of operating points. A count entry instead supplies the counts the
//! caller's seeded simulation already produced (`numerator` events in
//! `denominator` trials), and each criterion names the statistic it compares
//! -- the observed fraction, or an endpoint of the two-sided exact binomial
//! interval -- with its comparator and its literal threshold. Criteria at one
//! operating point may count different events over different denominators.
//!
//! Every fraction here is the same `clopper_pearson` call the sample path's
//! `yield.empirical` runs, so a count grades to the exact interval of the
//! equivalent expanded binary sample. The comparison is made at full
//! precision: no tolerance in either direction, so a strict bound fails on
//! equality and an inclusive one passes on it.

use serde::{Deserialize, Serialize};

use crate::contract::{Estimate, Interval, SampleSize, YieldRequest};
use crate::stats;

/// Which number a count criterion compares against its threshold (issue
/// #9989).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum CountStatistic {
    /// The observed fraction `numerator / denominator`.
    Observed,
    /// The lower endpoint of the two-sided exact (Clopper-Pearson) interval.
    LowerBound,
    /// The upper endpoint of that interval.
    UpperBound,
}

/// How a count criterion's statistic is compared with its literal threshold.
/// Spelled as the operator itself in the JSON, so an input document, the
/// text report and a reader all show the same `<=`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
pub enum Comparator {
    #[serde(rename = "<")]
    Less,
    #[serde(rename = "<=")]
    LessOrEqual,
    #[serde(rename = ">")]
    Greater,
    #[serde(rename = ">=")]
    GreaterOrEqual,
}

impl Comparator {
    /// Whether `value comparator threshold` holds, compared exactly.
    pub fn satisfied(self, value: f64, threshold: f64) -> bool {
        match self {
            Self::Less => value < threshold,
            Self::LessOrEqual => value <= threshold,
            Self::Greater => value > threshold,
            Self::GreaterOrEqual => value >= threshold,
        }
    }
}

/// One named criterion of an operating point: a count pair with the statistic
/// to compare, its comparator and the literal threshold.
#[derive(Debug, Deserialize)]
pub struct CriterionRequest {
    pub name: String,
    /// What one trial is (e.g. `"packet"`, `"transaction"`).
    pub unit: String,
    /// The number of trials in which the counted event occurred.
    pub numerator: u64,
    /// The number of trials.
    pub denominator: u64,
    pub statistic: CountStatistic,
    pub comparator: Comparator,
    /// The literal threshold, a fraction in `[0, 1]`.
    pub threshold: f64,
}

/// A simulation seed, echoed back verbatim.
///
/// The variants are tried in order, so `Unsigned` only ever holds what
/// `Integer` cannot: the half of the unsigned 64-bit range above `i64::MAX`,
/// where a hash-derived seed often lands (issue #11110). A larger value is
/// still rejected as an integer and must be passed as a string.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
#[serde(untagged)]
pub enum Seed {
    Integer(i64),
    Unsigned(u64),
    Text(String),
}

/// How the simulation's trial sequence ended, echoed back verbatim.
#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct StopOutcome {
    /// By convention `"completed"`, `"stopped"` (a stopping rule fired) or
    /// `"capped"`; a free string, never graded.
    pub outcome: String,
    /// The cap on the number of trials the caller declared, when it did.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cap: Option<u64>,
}

/// A count entry's negative control: a second population with its own sample
/// unit and denominator, reported beside the criteria and never merged into
/// them.
#[derive(Debug, Deserialize)]
pub struct CountControlRequest {
    pub unit: String,
    pub numerator: u64,
    pub denominator: u64,
    #[serde(default)]
    pub description: Option<String>,
}

/// One count entry of the request: an operating point and its criteria.
#[derive(Debug, Deserialize)]
pub struct OperatingPointRequest {
    pub name: String,
    pub criteria: Vec<CriterionRequest>,
    #[serde(default)]
    pub seed: Option<Seed>,
    #[serde(default)]
    pub stop: Option<StopOutcome>,
    #[serde(default)]
    pub negative_control: Option<CountControlRequest>,
}

/// One operating point's report.
#[derive(Debug, Serialize)]
pub struct OperatingPointReport {
    pub name: String,
    pub seed: Option<Seed>,
    pub stop: Option<StopOutcome>,
    pub criteria: Vec<CriterionReport>,
    /// `null` when no control population was supplied.
    pub negative_control: Option<CountControlReport>,
    /// `"pass"` when every criterion passed, else `"fail"`.
    pub status: String,
    pub warnings: Vec<String>,
}

/// One criterion's verdict with everything it rests on, so a consumer can
/// re-check the comparison where it was specified.
#[derive(Debug, Serialize)]
pub struct CriterionReport {
    pub name: String,
    pub unit: String,
    pub numerator: u64,
    pub denominator: u64,
    pub statistic: CountStatistic,
    /// The selected statistic, at full precision: the observed fraction, or
    /// the interval endpoint `statistic` names.
    pub value: f64,
    pub comparator: Comparator,
    pub threshold: f64,
    /// `"pass"` / `"fail"`.
    pub verdict: String,
    /// The count's fraction with its exact interval, `n == denominator`.
    pub estimate: Estimate,
    /// The precision qualification, evaluated on this criterion's own
    /// denominator against the request's `target_ci_halfwidth`.
    pub sample_size: SampleSize,
}

#[derive(Debug, Serialize)]
pub struct CountControlReport {
    pub unit: String,
    pub numerator: u64,
    pub denominator: u64,
    pub description: Option<String>,
    pub estimate: Estimate,
}

/// Grade every operating point of `request`. An invalid count -- a zero
/// denominator, a numerator above it, a threshold outside `[0, 1]`, two
/// criteria with one name -- is an error, never a graded verdict.
pub fn analyze_operating_points(
    request: &YieldRequest,
) -> Result<Vec<OperatingPointReport>, String> {
    let confidence = request.confidence;
    let target = request.target_ci_halfwidth;
    let mut reports = Vec::with_capacity(request.operating_points.len());
    for op in &request.operating_points {
        let report = analyze_operating_point(op, confidence, target)?;
        for c in &report.criteria {
            guard_estimate(
                &c.estimate,
                &format!("criterion '{}' of '{}'", c.name, op.name),
            )?;
        }
        if let Some(nc) = &report.negative_control {
            let subject = format!("the negative control of '{}'", op.name);
            guard_estimate(&nc.estimate, &subject)?;
        }
        reports.push(report);
    }
    Ok(reports)
}

fn count_estimate(numerator: u64, denominator: u64, confidence: f64) -> Estimate {
    let (low, high) = stats::clopper_pearson(numerator, denominator, confidence);
    Estimate {
        method: "clopper-pearson".to_string(),
        estimate: numerator as f64 / denominator as f64,
        confidence,
        confidence_interval: Interval { low, high },
        n: denominator,
    }
}

/// The range rule every count pair must satisfy, named by `subject` in the
/// error: a positive denominator and a numerator no larger than it.
fn validate_count_pair(numerator: u64, denominator: u64, subject: &str) -> Result<(), String> {
    if denominator == 0 {
        return Err(format!(
            "{subject} has a zero denominator: a fraction needs at least one trial"
        ));
    }
    if numerator > denominator {
        return Err(format!(
            "{subject} has numerator {numerator} greater than its denominator {denominator}: \
             the counted events cannot exceed the trials"
        ));
    }
    Ok(())
}

fn analyze_operating_point(
    op: &OperatingPointRequest,
    confidence: f64,
    target_ci_halfwidth: f64,
) -> Result<OperatingPointReport, String> {
    let name = &op.name;
    if op.criteria.is_empty() {
        return Err(format!(
            "operating point '{name}' declares no criteria: a count entry needs at least one \
             criterion to grade"
        ));
    }
    let mut warnings = Vec::new();
    let mut reports: Vec<CriterionReport> = Vec::with_capacity(op.criteria.len());
    for c in &op.criteria {
        let subject = format!("operating point '{name}' criterion '{}'", c.name);
        if reports.iter().any(|r| r.name == c.name) {
            return Err(format!(
                "operating point '{name}' declares two criteria named '{}': criterion names \
                 must be unique within an operating point",
                c.name
            ));
        }
        validate_count_pair(c.numerator, c.denominator, &subject)?;
        if !(c.threshold.is_finite() && (0.0..=1.0).contains(&c.threshold)) {
            return Err(format!(
                "{subject} has threshold {}, which must be a fraction in [0, 1]",
                c.threshold
            ));
        }
        let estimate = count_estimate(c.numerator, c.denominator, confidence);
        let value = match c.statistic {
            CountStatistic::Observed => estimate.estimate,
            CountStatistic::LowerBound => estimate.confidence_interval.low,
            CountStatistic::UpperBound => estimate.confidence_interval.high,
        };
        // Precision only (`target_yield: None`): the claim half of a sample
        // measurement's verdict has no analog here, where the criterion
        // itself is the claim.
        let sample_size = crate::estimate::sample_size_verdict(
            c.numerator,
            c.denominator,
            confidence,
            target_ci_halfwidth,
            None,
            estimate.confidence_interval,
        );
        if sample_size.observed_ci_halfwidth > target_ci_halfwidth
            || c.denominator < sample_size.required_n
        {
            warnings.push(format!(
                "operating point '{name}' criterion '{}': N = {} resolves the fraction only to \
                 +/-{:.4} at {:.0}% confidence; {} trials are needed for the requested \
                 +/-{target_ci_halfwidth}",
                c.name,
                c.denominator,
                sample_size.observed_ci_halfwidth,
                confidence * 100.0,
                sample_size.required_n
            ));
        }
        let verdict = if c.comparator.satisfied(value, c.threshold) {
            "pass"
        } else {
            "fail"
        };
        reports.push(CriterionReport {
            name: c.name.clone(),
            unit: c.unit.clone(),
            numerator: c.numerator,
            denominator: c.denominator,
            statistic: c.statistic,
            value,
            comparator: c.comparator,
            threshold: c.threshold,
            verdict: verdict.to_string(),
            estimate,
            sample_size,
        });
    }

    let negative_control = match &op.negative_control {
        Some(nc) => {
            let subject = format!("operating point '{name}' negative_control");
            validate_count_pair(nc.numerator, nc.denominator, &subject)?;
            Some(CountControlReport {
                unit: nc.unit.clone(),
                numerator: nc.numerator,
                denominator: nc.denominator,
                description: nc.description.clone(),
                estimate: count_estimate(nc.numerator, nc.denominator, confidence),
            })
        }
        None => None,
    };
    let status = if reports.iter().any(|r| r.verdict == "fail") {
        "fail"
    } else {
        "pass"
    };
    Ok(OperatingPointReport {
        name: name.clone(),
        seed: op.seed.clone(),
        stop: op.stop.clone(),
        criteria: reports,
        negative_control,
        status: status.to_string(),
        warnings,
    })
}

/// The count side of `estimate::guard_no_bare_point_estimate`: a count's
/// fraction never travels without a usable interval and its denominator.
fn guard_estimate(estimate: &Estimate, subject: &str) -> Result<(), String> {
    if estimate.n == 0 || !estimate.confidence_interval.is_finite() {
        return Err(format!(
            "internal invariant violated: {subject} would have emitted a yield estimate ({}) \
             without a usable confidence interval [{}, {}] and sample count {} -- `klt yield` \
             does not publish a bare point estimate",
            estimate.estimate,
            estimate.confidence_interval.low,
            estimate.confidence_interval.high,
            estimate.n
        ));
    }
    Ok(())
}

#[cfg(test)]
#[path = "counts_tests.rs"]
mod tests;

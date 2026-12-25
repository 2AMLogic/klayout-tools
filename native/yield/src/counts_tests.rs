//! Unit tests for `counts.rs` -- the count-entry grading of issue #9989. Kept
//! in a sibling file (wired in from `counts.rs` via `#[cfg(test)] #[path =
//! "counts_tests.rs"] mod tests;`), not inline, like `sigma_target_tests.rs`,
//! so `counts.rs` stays within its per-file size ceiling.

use super::*;
use crate::contract::{Limits, MeasurementRequest, YieldRequest, YieldResponse};
use crate::estimate::analyze;
use Comparator::{GreaterOrEqual, Less, LessOrEqual};
use CountStatistic::{LowerBound, Observed, UpperBound};

fn criterion(
    name: &str,
    unit: &str,
    numerator: u64,
    denominator: u64,
    statistic: CountStatistic,
    comparator: Comparator,
    threshold: f64,
) -> CriterionRequest {
    CriterionRequest {
        name: name.to_string(),
        unit: unit.to_string(),
        numerator,
        denominator,
        statistic,
        comparator,
        threshold,
    }
}

fn point(criteria: Vec<CriterionRequest>) -> OperatingPointRequest {
    OperatingPointRequest {
        name: "tt".to_string(),
        criteria,
        seed: None,
        stop: None,
        negative_control: None,
    }
}

fn request(operating_points: Vec<OperatingPointRequest>) -> YieldRequest {
    YieldRequest {
        confidence: 0.95,
        target_ci_halfwidth: crate::contract::DEFAULT_TARGET_CI_HALFWIDTH,
        min_samples: None,
        measurements: vec![],
        operating_points,
    }
}

fn grade(criteria: Vec<CriterionRequest>) -> YieldResponse {
    analyze(&request(vec![point(criteria)])).unwrap()
}

fn one(response: &YieldResponse) -> &CriterionReport {
    &response.operating_points[0].criteria[0]
}

/// Issue #9989's first boundary case: for 1 error in 40 trials the strict
/// upper-endpoint criterion fails when its threshold equals the endpoint that
/// calculation emits, and passes once the threshold is above it.
#[test]
fn a_strict_upper_endpoint_fails_on_equality_and_passes_above_it() {
    let endpoint = stats::clopper_pearson(1, 40, 0.95).1;
    let strict = |threshold| criterion("error_rate", "trial", 1, 40, UpperBound, Less, threshold);

    let failing = grade(vec![strict(endpoint)]);
    assert_eq!(failing.status, "fail");
    let c = one(&failing);
    assert_eq!(c.value, endpoint);
    assert_eq!(c.verdict, "fail");

    let passing = grade(vec![strict(endpoint.next_up())]);
    assert_eq!(passing.status, "pass");
    assert_eq!(one(&passing).verdict, "pass");
}

/// Issue #9989's second boundary case: 2 losses in 100 attempted transactions
/// meet an observed loss ceiling of 0.02 on equality, and miss 0.019.
#[test]
fn an_observed_loss_ceiling_passes_on_equality_and_fails_below_it() {
    let ceiling = |limit, comparator| {
        grade(vec![criterion(
            "loss",
            "transaction",
            2,
            100,
            Observed,
            comparator,
            limit,
        )])
    };
    let met = ceiling(0.02, LessOrEqual);
    assert_eq!(met.status, "pass");
    assert_eq!(one(&met).value, 0.02);
    assert_eq!(ceiling(0.019, LessOrEqual).status, "fail");
    // The same ceiling made strict flips on the same equality.
    assert_eq!(ceiling(0.02, Less).status, "fail");
}

/// The count input is the same Clopper-Pearson calculation the sample-array
/// path runs, not a second estimator: 39/40 grades to the exact interval of
/// the expanded binary sample `[1; 39] ++ [0]` against `min: 1`.
#[test]
fn the_count_interval_equals_the_expanded_binary_sample_interval() {
    let mut samples = vec![1.0; 39];
    samples.push(0.0);
    let mut expanded = request(vec![]);
    expanded.measurements.push(MeasurementRequest {
        name: "m".to_string(),
        unit: None,
        samples,
        errored: 0,
        failed_unmeasurable: 0,
        censored: 0,
        inconclusive: 0,
        limits: Limits {
            min: Some(1.0),
            target_yield: Some(0.975),
            ..Default::default()
        },
        source_corners: vec![],
        sample_corners: None,
        negative_control: None,
        analytic_cross_check: None,
        sampling: None,
    });
    let expanded = analyze(&expanded).unwrap();
    let empirical = &expanded.measurements[0].yield_.empirical;

    let count = grade(vec![criterion(
        "delivery",
        "packet",
        39,
        40,
        LowerBound,
        GreaterOrEqual,
        0.975,
    )]);
    let c = one(&count);
    assert_eq!(
        c.estimate.confidence_interval.low,
        empirical.confidence_interval.low
    );
    assert_eq!(
        c.estimate.confidence_interval.high,
        empirical.confidence_interval.high
    );
    assert_eq!(c.estimate.estimate, empirical.estimate);
    assert_eq!(c.estimate.n, empirical.n);
    // And the verdict agrees with the sample-array claim beside it.
    assert_eq!(c.verdict, expanded.measurements[0].status);
    assert_eq!(c.verdict, "fail");
}

/// Criteria at one operating point may count different events over different
/// denominators; each is reported with the interval and the precision
/// qualification evaluated on its own denominator.
#[test]
fn criteria_at_one_point_carry_their_own_interval_and_precision() {
    let response = grade(vec![
        criterion(
            "delivery",
            "packet",
            39,
            40,
            LowerBound,
            GreaterOrEqual,
            0.975,
        ),
        criterion("loss", "transaction", 2, 100, Observed, LessOrEqual, 0.02),
    ]);
    let p = &response.operating_points[0];
    assert_eq!(p.status, "fail");
    let (delivery, loss) = (&p.criteria[0], &p.criteria[1]);
    assert_eq!(
        (
            delivery.numerator,
            delivery.denominator,
            delivery.unit.as_str()
        ),
        (39, 40, "packet")
    );
    assert_eq!(
        (loss.numerator, loss.denominator, loss.unit.as_str()),
        (2, 100, "transaction")
    );
    assert_eq!((delivery.sample_size.n, loss.sample_size.n), (40, 100));
    assert_eq!(delivery.sample_size.target_ci_halfwidth, 0.01);
    assert_eq!(loss.sample_size.target_ci_halfwidth, 0.01);
    assert!(delivery.sample_size.observed_ci_halfwidth > loss.sample_size.observed_ci_halfwidth);
    assert_eq!(delivery.sample_size.verdict, "insufficient");
    assert!(delivery.sample_size.required_n_for_target.is_none());
    assert!(loss.sample_size.required_n_for_target.is_none());
}

#[test]
fn a_failed_required_criterion_fails_the_run_and_all_passing_passes() {
    let failing = grade(vec![
        criterion("a", "trial", 39, 40, LowerBound, GreaterOrEqual, 0.86),
        criterion("b", "trial", 1, 40, UpperBound, Less, 0.01),
    ]);
    assert_eq!(failing.status, "fail");
    assert_eq!(failing.operating_points[0].status, "fail");
    let verdicts: Vec<&str> = failing.operating_points[0]
        .criteria
        .iter()
        .map(|c| c.verdict.as_str())
        .collect();
    assert_eq!(verdicts, ["pass", "fail"]);

    let passing = grade(vec![criterion(
        "a",
        "trial",
        39,
        40,
        LowerBound,
        GreaterOrEqual,
        0.86,
    )]);
    assert_eq!(passing.status, "pass");
    assert_eq!(passing.operating_points[0].status, "pass");
}

#[test]
fn every_criterion_estimate_carries_an_interval_and_its_denominator() {
    let response = grade(vec![
        criterion("zero", "trial", 0, 3, UpperBound, Less, 1.0),
        criterion("all", "trial", 3, 3, Observed, GreaterOrEqual, 1.0),
        criterion("one", "trial", 1, 1, Observed, GreaterOrEqual, 1.0),
    ]);
    for c in &response.operating_points[0].criteria {
        assert_eq!(c.estimate.method, "clopper-pearson");
        assert_eq!(c.estimate.confidence, 0.95);
        assert_eq!(c.estimate.n, c.denominator);
        assert!(c.estimate.confidence_interval.is_finite());
        assert!(
            c.estimate.confidence_interval.low <= c.value
                && c.value <= c.estimate.confidence_interval.high
        );
    }
    // The exact interval is defined from a single trial, so the sample
    // floor that exists for a *sample standard deviation* does not apply.
    assert_eq!(response.status, "pass");
}

#[test]
fn seed_stop_and_a_distinct_control_population_are_carried_through() {
    let mut op = point(vec![criterion(
        "delivery",
        "packet",
        39,
        40,
        LowerBound,
        GreaterOrEqual,
        0.86,
    )]);
    op.seed = Some(Seed::Integer(20261219));
    op.stop = Some(StopOutcome {
        outcome: "capped".to_string(),
        cap: Some(1000),
    });
    op.negative_control = Some(CountControlRequest {
        unit: "packet".to_string(),
        numerator: 0,
        denominator: 10,
        description: Some("ack gated off".to_string()),
    });
    let response = analyze(&request(vec![op])).unwrap();
    let p = &response.operating_points[0];
    assert_eq!(p.seed, Some(Seed::Integer(20261219)));
    assert_eq!(p.stop.as_ref().map(|s| s.outcome.as_str()), Some("capped"));
    assert_eq!(p.stop.as_ref().and_then(|s| s.cap), Some(1000));
    let nc = p.negative_control.as_ref().unwrap();
    assert_eq!(
        (nc.unit.as_str(), nc.numerator, nc.denominator),
        ("packet", 0, 10)
    );
    assert_eq!((nc.estimate.n, nc.estimate.estimate), (10, 0.0));
    assert_eq!(nc.estimate.confidence_interval.low, 0.0);
    assert_eq!(
        nc.estimate.confidence_interval.high,
        stats::clopper_pearson(0, 10, 0.95).1
    );
    // A control population counts as one for the run-level warning.
    assert!(!response
        .warnings
        .iter()
        .any(|w| w.contains("no measurement declared a negative_control")));

    // A string seed is carried verbatim too.
    let mut text = point(vec![criterion(
        "delivery",
        "packet",
        39,
        40,
        LowerBound,
        GreaterOrEqual,
        0.86,
    )]);
    text.seed = Some(Seed::Text("seed-42".to_string()));
    let carried = analyze(&request(vec![text]))
        .unwrap()
        .operating_points
        .remove(0)
        .seed;
    assert_eq!(carried, Some(Seed::Text("seed-42".to_string())));
}

#[test]
fn a_count_entry_suppresses_the_no_claim_warning() {
    let response = grade(vec![criterion(
        "delivery",
        "packet",
        39,
        40,
        LowerBound,
        GreaterOrEqual,
        0.86,
    )]);
    assert!(response
        .warnings
        .iter()
        .all(|w| !w.contains("no measurement declared a target_yield")));
    assert!(response
        .warnings
        .iter()
        .any(|w| w.contains("no measurement declared a negative_control")));
}

#[test]
fn invalid_counts_are_rejected_with_the_criterion_named() {
    let rejects = |criteria: Vec<CriterionRequest>, needle: &str| {
        let err = analyze(&request(vec![point(criteria)])).unwrap_err();
        assert!(err.contains(needle), "{err}");
    };
    rejects(vec![], "operating point 'tt' declares no criteria");
    rejects(
        vec![criterion("delivery", "packet", 39, 0, Observed, Less, 1.0)],
        "criterion 'delivery' has a zero denominator",
    );
    rejects(
        vec![criterion("delivery", "packet", 41, 40, Observed, Less, 1.0)],
        "has numerator 41 greater than its denominator 40",
    );
    rejects(
        vec![criterion("delivery", "packet", 39, 40, Observed, Less, 1.5)],
        "threshold 1.5, which must be a fraction in [0, 1]",
    );
    rejects(
        vec![criterion(
            "delivery", "packet", 39, 40, Observed, Less, -0.1,
        )],
        "which must be a fraction in [0, 1]",
    );
    rejects(
        vec![
            criterion("delivery", "packet", 39, 40, Observed, Less, 1.0),
            criterion("delivery", "frame", 39, 40, Observed, Less, 1.0),
        ],
        "two criteria named 'delivery'",
    );
}

#[test]
fn an_invalid_control_population_is_rejected() {
    let mut op = point(vec![criterion(
        "delivery", "packet", 39, 40, Observed, Less, 1.0,
    )]);
    op.negative_control = Some(CountControlRequest {
        unit: "packet".to_string(),
        numerator: 11,
        denominator: 10,
        description: None,
    });
    let err = analyze(&request(vec![op])).unwrap_err();
    assert!(
        err.contains("has numerator 11 greater than its denominator 10"),
        "{err}"
    );
}

#[test]
fn a_precision_shortfall_warns_without_failing_the_criterion() {
    let response = grade(vec![criterion(
        "delivery",
        "packet",
        39,
        40,
        LowerBound,
        GreaterOrEqual,
        0.86,
    )]);
    let p = &response.operating_points[0];
    assert_eq!(p.status, "pass");
    assert_eq!(response.status, "pass");
    assert_eq!(p.criteria[0].sample_size.verdict, "insufficient");
    assert!(p
        .warnings
        .iter()
        .any(|w| w.contains("criterion 'delivery': N = 40 resolves the fraction")));
}

/// One passing operating point whose only variable is its `seed`, spelled
/// as given so the caller controls the JSON token the parser sees.
fn json_point(seed: &str) -> String {
    format!(
        r#"{{"measurements":[],"operating_points":[{{"name":"tt","seed":{seed},
            "criteria":[{{"name":"loss","unit":"transaction","numerator":2,
                         "denominator":100,"statistic":"observed",
                         "comparator":"<=","threshold":0.02}}]}}]}}"#
    )
}

/// Issue #11110: a hash-derived seed is often an unsigned 64-bit value, so
/// an integer above `i64::MAX` must parse and be echoed as the very same
/// JSON integer -- not a string, not a rounded float. The seed checks above
/// build `Seed` values directly and never exercise the parser.
#[test]
fn seeds_across_the_signed_and_unsigned_64_bit_ranges_round_trip_exactly() {
    for seed in [
        "18446744073709551615",
        "17486152220014074650",
        "9223372036854775808",
        "9223372036854775807",
        "20261219",
        "0",
        "-1",
        "-9223372036854775808",
    ] {
        let response = crate::run_json(&json_point(seed))
            .unwrap_or_else(|err| panic!("{seed} was not accepted: {err}"));
        let parsed: serde_json::Value = serde_json::from_str(&response).unwrap();
        assert_eq!(parsed["operating_points"][0]["status"], "pass");
        assert!(
            response.contains(&format!(r#""seed":{seed},"#)),
            "{seed} was not echoed as that integer: {response}"
        );
    }
}

/// Above `u64::MAX` an integer seed is still rejected (arbitrary precision
/// is out of scope, #11110); the documented route is to pass it as a string.
#[test]
fn a_seed_above_the_unsigned_64_bit_range_is_passed_as_a_string() {
    let err = crate::run_json(&json_point("18446744073709551616")).unwrap_err();
    assert!(err.contains("untagged enum Seed"), "{err}");

    let as_text = crate::run_json(&json_point(r#""18446744073709551616""#)).unwrap();
    let parsed: serde_json::Value = serde_json::from_str(&as_text).unwrap();
    assert_eq!(
        parsed["operating_points"][0]["seed"],
        "18446744073709551616"
    );
}

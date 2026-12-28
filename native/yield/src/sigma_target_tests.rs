//! Unit tests for `sigma_target.rs`. Kept in a sibling file (wired in from
//! `sigma_target.rs` via `#[cfg(test)] #[path = "sigma_target_tests.rs"]
//! mod tests;`), not inline, so `sigma_target.rs` stays within its per-file
//! size ratchet ceiling.

use super::*;
use crate::contract::{Limits, YieldRequest, DEFAULT_TARGET_CI_HALFWIDTH};
use crate::estimate::analyze;
use crate::stats::norm_ppf;
use serde_json::Value;

const A: &str = "tt/1.800V/27C";
const B: &str = "ss/1.620V/125C";
const C: &str = "ff/1.950V/-40C";

/// `n` inverse-CDF-spaced draws from `N(mu, sigma)` -- the same
/// noise-free stand-in `estimate`'s tests use.
fn grid(n: usize, mu: f64, sigma: f64) -> Vec<f64> {
    (1..=n)
        .map(|i| mu + sigma * norm_ppf((i as f64 - 0.5) / n as f64))
        .collect()
}

fn limits(scope: SigmaScope) -> Limits {
    Limits {
        min: Some(-4.0),
        max: Some(4.0),
        target_sigma: Some(3.0),
        target_sigma_scope: scope,
        ..Default::default()
    }
}

/// A measurement over `draws` -- `(corner, its own samples)` -- with
/// every sample attributed to its corner.
fn request(draws: &[(&str, Vec<f64>)], limits: Limits, min_samples: Option<usize>) -> YieldRequest {
    let mut samples = Vec::new();
    let mut sample_corners = Vec::new();
    for (corner, own) in draws {
        for x in own {
            samples.push(*x);
            sample_corners.push(Some(corner.to_string()));
        }
    }
    YieldRequest {
        confidence: 0.95,
        target_ci_halfwidth: DEFAULT_TARGET_CI_HALFWIDTH,
        min_samples,
        measurements: vec![MeasurementRequest {
            name: "m".to_string(),
            unit: None,
            samples,
            errored: 0,
            failed_unmeasurable: 0,
            censored: 0,
            inconclusive: 0,
            limits,
            source_corners: draws.iter().map(|(c, _)| c.to_string()).collect(),
            sample_corners: Some(sample_corners),
            negative_control: None,
            analytic_cross_check: None,
            sampling: None,
        }],
        operating_points: vec![],
    }
}

/// `tt` is comfortably inside 3 sigma on its own, `ss` is outside it,
/// and the pool passes anyway -- the case the issue is about.
fn hiding_draws() -> Vec<(&'static str, Vec<f64>)> {
    vec![(A, grid(2000, 0.0, 0.5)), (B, grid(2000, 0.0, 1.6))]
}

fn corners(m: &crate::contract::MeasurementReport) -> &Vec<CornerSigmaTarget> {
    m.sigma_target.as_ref().unwrap().corners.as_ref().unwrap()
}

#[test]
fn per_corner_scope_fails_the_corner_the_pool_hid() {
    let resp = analyze(&request(
        &hiding_draws(),
        limits(SigmaScope::PerCorner),
        None,
    ))
    .unwrap();
    let m = &resp.measurements[0];
    let st = m.sigma_target.as_ref().unwrap();
    // The pooled bound clears k: that is the hiding.
    assert!(st.lower_bound.unwrap() >= 3.0);
    assert_eq!(st.met, Some(false));
    assert_eq!((m.status.as_str(), resp.status.as_str()), ("fail", "fail"));
    let c = corners(m);
    assert_eq!(
        (c[0].corner.as_str(), c[0].n, c[0].met),
        (A, 2000, Some(true))
    );
    assert_eq!(
        (c[1].corner.as_str(), c[1].n, c[1].met),
        (B, 2000, Some(false))
    );
    assert!(c[1].sigma_to_spec.unwrap() < 3.0);
    assert!(c[1].lower_bound.unwrap() < 3.0);
    assert!(m
        .warnings
        .iter()
        .any(|w| w.contains(&format!("corner '{B}'")) && w.contains("below target_sigma 3")));
}

#[test]
fn pooled_scope_is_the_default_and_emits_a_byte_identical_verdict() {
    // With and without per-sample attribution, a spec that did not opt
    // in serialises exactly as it did before the scope existed.
    let with = analyze(&request(&hiding_draws(), limits(SigmaScope::Pooled), None)).unwrap();
    let mut without = request(&hiding_draws(), limits(SigmaScope::Pooled), None);
    without.measurements[0].sample_corners = None;
    let bare = analyze(&without).unwrap();
    let m = &with.measurements[0];
    assert_eq!(m.sigma_target.as_ref().unwrap().met, Some(true));
    assert!(m.sigma_target.as_ref().unwrap().corners.is_none());
    assert_eq!(m.status, "pass");
    let a = serde_json::to_value(&with).unwrap();
    let b = serde_json::to_value(&bare).unwrap();
    assert_eq!(
        a["measurements"][0]["sigma_target"],
        b["measurements"][0]["sigma_target"]
    );
    assert!(a["measurements"][0]["limits"]
        .get("target_sigma_scope")
        .is_none());
    let explicit = analyze(&request(&hiding_draws(), limits(SigmaScope::Pooled), None)).unwrap();
    let v = serde_json::to_value(&explicit).unwrap();
    assert!(v["measurements"][0]["limits"]
        .get("target_sigma_scope")
        .is_none());
    assert!(v["measurements"][0]["sigma_target"]
        .get("corners")
        .is_none());
}

#[test]
fn a_single_corner_draw_is_judged_once_on_the_pooled_figure() {
    let draws = vec![(A, grid(2000, 0.0, 0.5))];
    let resp = analyze(&request(&draws, limits(SigmaScope::PerCorner), None)).unwrap();
    let m = &resp.measurements[0];
    assert_eq!(m.sigma_target.as_ref().unwrap().met, Some(true));
    assert!(m.sigma_target.as_ref().unwrap().corners.is_none());
    let v = serde_json::to_value(&resp).unwrap();
    assert_eq!(
        v["measurements"][0]["limits"]["target_sigma_scope"],
        "per_corner"
    );
}

#[test]
fn a_corner_below_min_samples_is_never_a_pass() {
    for (few, n) in [(vec![0.1], 1), (vec![], 0)] {
        let draws = vec![(A, grid(2000, 0.0, 0.5)), (B, few)];
        let resp = analyze(&request(&draws, limits(SigmaScope::PerCorner), None)).unwrap();
        let m = &resp.measurements[0];
        let st = m.sigma_target.as_ref().unwrap();
        assert_eq!(st.corners.as_ref().unwrap()[1].n, n);
        assert_eq!(st.corners.as_ref().unwrap()[1].met, None);
        assert_eq!(
            st.corners.as_ref().unwrap()[1].reason.as_deref(),
            Some("insufficient_samples")
        );
        assert!(st.corners.as_ref().unwrap()[1].sigma_to_spec.is_none());
        assert!(st.corners.as_ref().unwrap()[1].lower_bound.is_none());
        assert_eq!(st.corners.as_ref().unwrap()[0].met, Some(true));
        assert_eq!(st.met, None);
        assert_eq!(st.reason.as_deref(), Some("insufficient_samples"));
        assert_eq!(
            (m.status.as_str(), resp.status.as_str()),
            ("insufficient_evidence", "insufficient_evidence")
        );
        assert!(m
            .warnings
            .iter()
            .any(|w| w.contains(&format!("corner '{B}' target_sigma 3 could not"))));
    }
}

#[test]
fn min_samples_raises_the_per_corner_floor() {
    let draws = vec![(A, grid(500, 0.0, 0.5)), (B, grid(60, 0.0, 0.5))];
    let pass = analyze(&request(&draws, limits(SigmaScope::PerCorner), None)).unwrap();
    assert_eq!(pass.measurements[0].status, "pass");
    let short = analyze(&request(&draws, limits(SigmaScope::PerCorner), Some(100))).unwrap();
    let c = corners(&short.measurements[0]);
    assert_eq!((c[0].n, c[0].met), (500, Some(true)));
    assert_eq!((c[1].n, c[1].met), (60, None));
    assert_eq!(c[1].reason.as_deref(), Some("insufficient_samples"));
    assert_eq!(short.status, "insufficient_evidence");
}

#[test]
fn a_failing_corner_outranks_an_unevaluable_one() {
    let draws = vec![
        (A, grid(2000, 0.0, 0.5)),
        (B, vec![0.1]),
        (C, grid(2000, 0.0, 1.6)),
    ];
    let resp = analyze(&request(&draws, limits(SigmaScope::PerCorner), None)).unwrap();
    let st = resp.measurements[0].sigma_target.as_ref().unwrap();
    assert_eq!(st.met, Some(false));
    assert!(st.reason.is_none());
    let mets: Vec<Option<bool>> = corners(&resp.measurements[0])
        .iter()
        .map(|c| c.met)
        .collect();
    assert_eq!(mets, [Some(true), None, Some(false)]);
    assert_eq!(resp.status, "fail");
}

#[test]
fn a_degenerate_corner_is_unevaluable_on_its_own() {
    let draws = vec![(A, grid(2000, 0.0, 0.5)), (B, vec![1.0; 50])];
    let resp = analyze(&request(&draws, limits(SigmaScope::PerCorner), None)).unwrap();
    let st = resp.measurements[0].sigma_target.as_ref().unwrap();
    assert_eq!(
        corners(&resp.measurements[0])[1].reason.as_deref(),
        Some("degenerate_fit")
    );
    assert_eq!(st.met, None);
    assert_eq!(st.reason.as_deref(), Some("degenerate_fit"));
    assert_eq!(resp.status, "insufficient_evidence");
}

#[test]
fn importance_sampling_leaves_every_corner_unevaluable() {
    let n = 4000;
    let mut req = request(&hiding_draws(), limits(SigmaScope::PerCorner), None);
    req.measurements[0].sampling = Some(SamplingRequest::Importance {
        weights: vec![1.0; n],
    });
    let resp = analyze(&req).unwrap();
    let st = resp.measurements[0].sigma_target.as_ref().unwrap();
    assert_eq!(st.met, None);
    assert_eq!(st.reason.as_deref(), Some("importance_sampled"));
    for c in corners(&resp.measurements[0]) {
        assert_eq!(
            (c.met, c.reason.as_deref()),
            (None, Some("importance_sampled"))
        );
    }
}

#[test]
fn per_corner_scope_without_attribution_is_not_evaluable() {
    let mut req = request(&hiding_draws(), limits(SigmaScope::PerCorner), None);
    req.measurements[0].sample_corners = None;
    let resp = analyze(&req).unwrap();
    let m = &resp.measurements[0];
    let st = m.sigma_target.as_ref().unwrap();
    assert_eq!(st.met, None);
    assert_eq!(st.reason.as_deref(), Some("attribution_missing"));
    assert!(st.corners.is_none());
    assert_eq!(resp.status, "insufficient_evidence");
    assert!(m.warnings.iter().any(|w| w.contains("sample_corners")));
}

#[test]
fn each_corner_is_judged_at_its_own_sample_count() {
    let draws = vec![(A, grid(30, 0.0, 1.0)), (B, grid(30, 0.0, 1.0))];
    let resp = analyze(&request(&draws, limits(SigmaScope::PerCorner), None)).unwrap();
    let st = resp.measurements[0].sigma_target.as_ref().unwrap();
    for c in corners(&resp.measurements[0]) {
        assert_eq!(c.n, 30);
        assert!(c.lower_bound.unwrap() < st.lower_bound.unwrap());
    }
}

#[test]
fn corners_follow_source_corners_then_the_attribution() {
    let draws = vec![(B, grid(2000, 0.0, 0.5)), (A, grid(2000, 0.0, 0.5))];
    let mut req = request(&draws, limits(SigmaScope::PerCorner), None);
    req.measurements[0].samples.push(0.0);
    req.measurements[0]
        .sample_corners
        .as_mut()
        .unwrap()
        .push(Some("xc".to_string()));
    let resp = analyze(&req).unwrap();
    let names: Vec<&str> = corners(&resp.measurements[0])
        .iter()
        .map(|c| c.corner.as_str())
        .collect();
    assert_eq!(names, [B, A, "xc"]);
    assert_eq!(corners(&resp.measurements[0])[2].met, None);
    assert!(!resp.measurements[0]
        .warnings
        .iter()
        .any(|w| w.contains("carry no originating corner")));
}

#[test]
fn unattributed_samples_count_toward_no_corner_and_are_warned() {
    let mut req = request(&hiding_draws(), limits(SigmaScope::PerCorner), None);
    req.measurements[0].sample_corners.as_mut().unwrap()[0] = None;
    let resp = analyze(&req).unwrap();
    let m = &resp.measurements[0];
    let total: u64 = corners(m).iter().map(|c| c.n).sum();
    assert_eq!(total, m.n - 1);
    assert_eq!(corners(m)[0].n, 1999);
    assert!(m
        .warnings
        .iter()
        .any(|w| w.contains("1 of 4000 sample(s) carry no originating")));
}

#[test]
fn sample_corners_must_be_positional_with_samples() {
    let mut req = request(&hiding_draws(), limits(SigmaScope::Pooled), None);
    req.measurements[0].sample_corners.as_mut().unwrap().pop();
    let err = analyze(&req).unwrap_err();
    assert!(
        err.contains("3999 sample_corners entries for 4000 samples"),
        "{err}"
    );
}

#[test]
fn a_scope_with_no_target_sigma_is_an_error() {
    let mut bad = limits(SigmaScope::PerCorner);
    bad.target_sigma = None;
    let err = analyze(&request(&hiding_draws(), bad, None)).unwrap_err();
    assert!(
        err.contains("target_sigma_scope \"per_corner\" but no limits.target_sigma"),
        "{err}"
    );
}

#[test]
fn an_unknown_scope_variant_is_rejected_at_the_boundary() {
    let err = crate::run_json(
        r#"{"measurements":[{"name":"m","samples":[1.0,2.0,3.0],
            "limits":{"min":0.0,"max":4.0,"target_sigma":1.0,"target_sigma_scope":"per-corner"}}]}"#,
    )
    .unwrap_err();
    assert!(err.contains("unknown variant"), "{err}");
}

#[test]
fn the_pooling_warning_no_longer_calls_the_pool_a_bound() {
    let resp = analyze(&request(&hiding_draws(), limits(SigmaScope::Pooled), None)).unwrap();
    let warnings = &resp.measurements[0].warnings;
    assert!(warnings.iter().all(|w| !w.contains("worst-case envelope")));
    let warning = warnings
        .iter()
        .find(|w| w.contains("pooled across 2"))
        .unwrap();
    assert!(
        warning.contains("averages across them") && warning.contains("hide"),
        "{warning}"
    );
    assert!(warning.contains("target_sigma_scope"), "{warning}");
}

/// The object's keys, sorted -- the shape a consumer can rely on.
fn keys(o: &Value) -> Vec<&str> {
    let mut k: Vec<&str> = o.as_object().unwrap().keys().map(String::as_str).collect();
    k.sort_unstable();
    k
}

#[test]
fn corner_entries_serialize_to_the_documented_shape() {
    let draws = vec![
        (A, grid(2000, 0.0, 0.5)),
        (B, grid(2000, 0.0, 1.6)),
        (C, vec![0.1]),
    ];
    let resp = analyze(&request(&draws, limits(SigmaScope::PerCorner), None)).unwrap();
    let v = serde_json::to_value(&resp).unwrap();
    let st = &v["measurements"][0]["sigma_target"];
    assert_eq!(
        keys(st),
        [
            "corners",
            "gate",
            "k",
            "lower_bound",
            "met",
            "sigma_to_spec"
        ]
    );
    assert_eq!(st["corners"][0].as_object().unwrap().len(), 5);
    assert_eq!(st["corners"][2]["reason"], "insufficient_samples");
    assert_eq!(st["corners"][2]["sigma_to_spec"], Value::Null);
    let mut null_case = request(&draws[..2], limits(SigmaScope::PerCorner), None);
    null_case.measurements[0].sample_corners = None;
    let v = serde_json::to_value(analyze(&null_case).unwrap()).unwrap();
    let st = &v["measurements"][0]["sigma_target"];
    assert_eq!(
        keys(st),
        ["gate", "k", "lower_bound", "met", "reason", "sigma_to_spec"]
    );
    assert_eq!(st["met"], Value::Null);
}

#[test]
fn json_round_trip_names_the_failing_corner() {
    let mut samples = Vec::new();
    let mut corners_json = Vec::new();
    for (corner, own) in hiding_draws() {
        for x in own {
            samples.push(x);
            corners_json.push(format!("\"{corner}\""));
        }
    }
    let request_json = format!(
        r#"{{"measurements":[{{"name":"m","samples":{samples:?},
            "sample_corners":[{}],"source_corners":["{A}","{B}"],
            "limits":{{"min":-4.0,"max":4.0,"target_sigma":3.0,
                       "target_sigma_scope":"per_corner"}}}}]}}"#,
        corners_json.join(",")
    );
    let v: Value = serde_json::from_str(&crate::run_json(&request_json).unwrap()).unwrap();
    let st = &v["measurements"][0]["sigma_target"];
    assert_eq!(st["corners"][1]["corner"], B);
    assert_eq!(st["corners"][1]["met"], false);
    assert_eq!(st["met"], false);
    assert_eq!(v["status"], "fail");
}

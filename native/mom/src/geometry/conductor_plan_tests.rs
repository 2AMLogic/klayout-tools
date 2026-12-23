//! Test the conductor plan shared by the static and full-wave meshers.

use super::oriented_path::{
    classify_conductor_topology,
    tests::{bx, conductor, u_path},
};
use super::{
    classify_bars, classify_full_wave_bars, discretize_bars, plan_conductor, ConductorTopology,
    FullWaveConductorGeom,
};
use crate::contract::PolygonRequest;

fn rejection<T>(result: Result<T, String>) -> String {
    result.err().expect("expected an explicit rejection")
}

#[test]
fn bundle_span_tolerance_is_inclusive_at_both_endpoints() {
    // Put the endpoint being compared at zero so EPS_UM is represented exactly.
    for (lo, hi) in [(0.0, 100.0), (-100.0, 0.0)] {
        let walls = |delta| {
            let (lo2, hi2) = if lo == 0.0 { (delta, hi) } else { (lo, delta) };
            conductor(vec![bx(lo, 8.0, hi, 9.0), bx(lo2, -9.0, hi2, -8.0)])
        };
        assert!(matches!(
            plan_conductor(0, &walls(super::EPS_UM)),
            Ok(ConductorTopology::ParallelBundle(_))
        ));
        let err = rejection(plan_conductor(0, &walls(2.0 * super::EPS_UM)));
        assert!(err.contains("same length and axial alignment"), "{err}");
    }
}

#[test]
fn a_later_invalid_box_is_reported_before_an_earlier_span_mismatch() {
    let pad = bx(0.0, 40.0, 4.0, 43.0);
    let c = conductor(vec![
        bx(0.0, 8.0, 100.0, 9.0),
        bx(1.0, -9.0, 100.0, -8.0),
        pad,
    ]);
    let invalid_box = rejection(super::classify_bar(&c.name, &pad));
    let path_err = rejection(classify_conductor_topology(3, &c));
    assert_eq!(
        rejection(plan_conductor(3, &c)),
        format!("{invalid_box} (it is not a supported series winding either: {path_err})")
    );
}

#[test]
fn plan_conductor_tags_a_bundles_boxes_with_its_request_index_in_box_order() {
    // A two-wall coax shield placed at request index 4.
    let walls = conductor(vec![bx(0.0, 8.0, 100.0, 9.0), bx(0.0, -9.0, 100.0, -8.0)]);
    let ConductorTopology::ParallelBundle(bars) = plan_conductor(4, &walls).unwrap() else {
        panic!("expected a parallel bundle");
    };
    assert_eq!(bars.len(), 2);
    let indices: Vec<usize> = bars.iter().map(|(index, _, _)| *index).collect();
    assert_eq!(indices, [4, 4]);
    assert!(bars.iter().all(|(_, name, _)| *name == "winding"));
    // Request box order: the +y wall first, then the -y wall.
    assert_eq!(bars[0].2.transverse_um[0], (8.0, 9.0));
    assert_eq!(bars[1].2.transverse_um[0], (-9.0, -8.0));
    // A winding comes back as its path, carrying the same index.
    let ConductorTopology::OrientedPath(path) = plan_conductor(4, &conductor(u_path())).unwrap()
    else {
        panic!("expected an oriented path");
    };
    assert_eq!(path.conductor_index, 4);
}

#[test]
fn a_mixed_request_keeps_request_order_and_index_attribution_through_both_meshers() {
    // [winding, bundle, winding, two-wall bundle]: every bundle sits at a
    // nonzero request index.
    let bundle = || conductor(vec![bx(0.0, -30.0, 200.0, -28.0)]);
    let shield = || conductor(vec![bx(0.0, 30.0, 200.0, 32.0), bx(0.0, 34.0, 200.0, 36.0)]);
    let conductors = [conductor(u_path()), bundle(), conductor(u_path()), shield()];

    // 2x2 um cross-sections at 1 um: 4 filaments per box, each attributed
    // to its conductor's request index and sitting on that conductor.
    let layout = discretize_bars(&conductors, 1.0).unwrap();
    assert_eq!(layout.conductor_length_um.len(), 4);
    assert_eq!(layout.conductor_length_um[1], 200.0);
    assert_eq!(layout.conductor_length_um[3], 200.0);
    let on = |index: usize, y: std::ops::RangeInclusive<f64>| {
        layout
            .filaments
            .iter()
            .filter(|f| f.conductor_index == index)
            .inspect(|f| {
                assert!(
                    y.contains(&f.start_um[1]) && y.contains(&f.end_um[1]),
                    "{f:?}"
                );
            })
            .count()
    };
    assert_eq!(on(1, -30.0..=-28.0), 4);
    assert_eq!(on(3, 30.0..=36.0), 8);
    assert_eq!(
        on(0, -1.0..=40.0) + on(2, -1.0..=40.0),
        layout.filaments.len() - 12
    );
    let winding_legs: Vec<usize> = layout
        .series_segments
        .iter()
        .map(|s| s.conductor_index)
        .collect();
    assert_eq!(winding_legs, [0, 0, 0, 2, 2, 2]);

    let fw = classify_full_wave_bars(&conductors).unwrap();
    let is_winding: Vec<bool> = fw
        .conductors
        .iter()
        .map(|c| c.winding().is_some())
        .collect();
    assert_eq!(is_winding, [true, false, true, false]);
    let winding_indices: Vec<usize> = fw
        .conductors
        .iter()
        .filter_map(FullWaveConductorGeom::winding)
        .map(|p| p.conductor_index)
        .collect();
    assert_eq!(winding_indices, [0, 2]);
    // Each equivalent wire sits on its own conductor: the lone bundle's
    // centroid and area, and the shield's area-weighted centroid
    // (walls at y in [30, 32] and [34, 36] give y = 33).
    assert_eq!(fw.conductors.len(), 4);
    let wire = |index: usize| *fw.conductors[index].wire().unwrap();
    assert_eq!(wire(1).start_um[1], -29.0);
    assert_eq!(wire(1).area_um2, 4.0);
    assert_eq!(wire(3).start_um[1], 33.0);
    assert_eq!(wire(3).area_um2, 8.0);
    assert!(fw.shared_axial_span.is_none());
}

#[test]
fn the_common_span_is_the_first_conductors_first_box_span() {
    let span = |conductors: &[_]| {
        classify_full_wave_bars(conductors)
            .unwrap()
            .shared_axial_span
    };
    // Low endpoints sit at zero so EPS_UM is represented exactly.
    let eps = super::EPS_UM;
    let bar = |lo: f64, y: f64| conductor(vec![bx(lo, y, 100.0, y + 2.0)]);
    let shield =
        |lo: f64, lo2: f64| conductor(vec![bx(lo, 8.0, 100.0, 9.0), bx(lo2, -9.0, 100.0, -8.0)]);

    assert_eq!(span(&[bar(0.0, 20.0)]), Some((0.0, 100.0)));
    // Inclusive at EPS_UM against the first conductor, whose span is reported.
    assert_eq!(span(&[bar(0.0, 20.0), bar(eps, 30.0)]), Some((0.0, 100.0)));
    assert_eq!(span(&[bar(eps, 30.0), bar(0.0, 20.0)]), Some((eps, 100.0)));
    assert_eq!(span(&[bar(0.0, 20.0), bar(2.0 * eps, 30.0)]), None);
    // Every later conductor is compared to the first, not to its neighbour.
    let drifting = [bar(0.0, 20.0), bar(eps, 30.0), bar(2.0 * eps, 40.0)];
    assert_eq!(span(&drifting), None);
    // A bundle is represented by its first box, in request box order: the
    // last shield's second wall alone would be out of tolerance.
    let first_box = |c| span(&[c, bar(0.0, 20.0)]);
    assert_eq!(first_box(shield(0.0, eps)), Some((0.0, 100.0)));
    assert_eq!(first_box(shield(eps, 0.0)), Some((eps, 100.0)));
    assert_eq!(
        span(&[bar(0.0, 20.0), shield(eps, 2.0 * eps)]),
        Some((0.0, 100.0))
    );
    // A different axis leaves no common span, and neither does a winding
    // anywhere in the request, beside bars that share one without it.
    let cross = conductor(vec![bx(50.0, 200.0, 52.0, 300.0)]);
    assert_eq!(span(&[bar(0.0, 20.0), cross]), None);
    let pair = || [bar(0.0, 20.0), bar(0.0, 30.0)];
    assert_eq!(span(&pair()), Some((0.0, 100.0)));
    let [a, b] = pair();
    assert_eq!(span(&[a, b, conductor(u_path())]), None);
    let [a, b] = pair();
    assert_eq!(span(&[conductor(u_path()), a, b]), None);
    assert_eq!(span(&[conductor(u_path())]), None);
}

#[test]
fn a_conductor_that_is_neither_keeps_the_legacy_rejection_extended_for_both_meshers() {
    // A near-cubic pad: not a bar (the legacy `classify_bars` rejection)
    // and not a winding either. The legacy message leads, extended with
    // the reason it is not a winding -- from the adapter and, through it,
    // from both meshers, at any request position.
    let pad = || conductor(vec![bx(0.0, 0.0, 4.0, 3.0)]);
    let legacy = rejection(classify_bars(0, &pad()));
    let path_err = rejection(classify_conductor_topology(0, &pad()));
    assert!(legacy.contains("bar-shaped"), "{legacy}");
    assert!(path_err.contains("oriented-path segment"), "{path_err}");
    let expected = format!("{legacy} (it is not a supported series winding either: {path_err})");
    assert_eq!(rejection(plan_conductor(0, &pad())), expected);
    assert_eq!(
        rejection(discretize_bars(std::slice::from_ref(&pad()), 1.0)),
        expected
    );
    assert_eq!(
        rejection(classify_full_wave_bars(std::slice::from_ref(&pad()))),
        expected
    );
    // Behind a valid conductor, so the pad's request index is not 0.
    let bar = || conductor(vec![bx(0.0, -1.0, 100.0, 1.0)]);
    assert_eq!(rejection(discretize_bars(&[bar(), pad()], 1.0)), expected);
    assert_eq!(
        rejection(classify_full_wave_bars(&[bar(), pad()])),
        expected
    );
}

#[test]
fn a_failed_polygon_classification_is_reported_alone_by_both_meshers() {
    // A bar-shaped bbox whose outline is a ring. The boxes alone are a valid
    // bundle, but the outline is what is read -- never the bbox -- and a ring
    // is not an open trace. The rejection is the polygon classifier's alone
    // (no legacy `classify_bars` message leads it, since the boxes are valid),
    // and the adapter hands the same text to both meshers.
    let mut c = conductor(vec![bx(0.0, 0.0, 100.0, 20.0)]);
    c.polygons.push(PolygonRequest {
        points_um: vec![[0.0, 0.0], [100.0, 0.0], [100.0, 20.0], [0.0, 20.0]],
        holes_um: vec![vec![[10.0, 5.0], [90.0, 5.0], [90.0, 15.0], [10.0, 15.0]]],
        z0_um: c.boxes[0].z0_um,
        z1_um: c.boxes[0].z1_um,
    });
    assert!(classify_bars(0, &c).is_ok());
    let expected = rejection(classify_conductor_topology(0, &c));
    assert!(expected.contains("1 hole(s)"), "{expected}");
    assert_eq!(rejection(plan_conductor(0, &c)), expected);
    assert_eq!(
        rejection(discretize_bars(std::slice::from_ref(&c), 1.0)),
        expected
    );
    assert_eq!(
        rejection(classify_full_wave_bars(std::slice::from_ref(&c))),
        expected
    );
}

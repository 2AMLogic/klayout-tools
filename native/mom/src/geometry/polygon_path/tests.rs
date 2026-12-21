//! Tests for `polygon_path.rs` -- the decomposition of constant-width
//! 45-degree outlines into oriented paths (issue #9434).

use super::super::oriented_path::{
    classify_conductor_topology, classify_oriented_path, discretize_oriented_path,
    tests::rejection, tests::spiral_boxes_and_signs, tests::spiral_vertices, ConductorTopology,
    OrientedPath, PathOrientation,
};
use super::super::solid::CONTACT_TOL_UM;
use super::super::{classify_bars, classify_full_wave_bars, discretize_bars, plan_conductor};
use super::*;
use crate::contract::BoxRequest;
use crate::peec::resistance_ohm;

const Z: f64 = 2.0;
const C: f64 = std::f64::consts::FRAC_1_SQRT_2;

fn outline(points: &[[f64; 2]]) -> PolygonRequest {
    PolygonRequest {
        points_um: points.to_vec(),
        holes_um: vec![],
        z0_um: 0.0,
        z1_um: Z,
    }
}

/// A conductor whose every shape arrived as an outline, with the bbox of
/// each -- exactly what `mom.py` sends for a polygon-drawn winding.
fn conductor(polygons: Vec<PolygonRequest>) -> ConductorRequest {
    let boxes = polygons
        .iter()
        .map(|p| BoxRequest {
            x0_um: p.points_um.iter().map(|q| q[0]).fold(f64::MAX, f64::min),
            y0_um: p.points_um.iter().map(|q| q[1]).fold(f64::MAX, f64::min),
            x1_um: p.points_um.iter().map(|q| q[0]).fold(f64::MIN, f64::max),
            y1_um: p.points_um.iter().map(|q| q[1]).fold(f64::MIN, f64::max),
            z0_um: p.z0_um,
            z1_um: p.z1_um,
        })
        .collect();
    ConductorRequest {
        name: "winding".to_string(),
        boxes,
        conductivity_s_per_m: Some(5.8e7),
        polygons,
    }
}

fn decompose(points: &[[f64; 2]]) -> OrientedPath {
    match classify_polygon_conductor(0, &conductor(vec![outline(points)])).unwrap() {
        ConductorTopology::OrientedPath(path) => path,
        other => panic!("expected an oriented path, got {other:?}"),
    }
}

fn err(points: &[[f64; 2]]) -> String {
    classify_polygon_conductor(0, &conductor(vec![outline(points)]))
        .expect_err("expected an explicit rejection")
}

fn unit(d: [f64; 2]) -> [f64; 2] {
    let n = norm(d);
    [d[0] / n, d[1] / n]
}

fn left(d: [f64; 2]) -> [f64; 2] {
    [-d[1], d[0]]
}

/// The closed outline of a constant-width trace along `centerline`: both
/// sides offset by half the width with mitered (sharp) joins, square-cut
/// ends, counter-clockwise. The reference construction the decomposition
/// must invert.
fn mitered(centerline: &[[f64; 2]], width: f64) -> Vec<[f64; 2]> {
    let n = centerline.len() - 1;
    let dir = |i: usize| unit(sub(centerline[i + 1], centerline[i]));
    let side = |h: f64| -> Vec<[f64; 2]> {
        (0..=n)
            .map(|i| {
                let p = centerline[i];
                let d1 = dir(i.min(n - 1));
                if i == 0 || i == n {
                    let n1 = left(d1);
                    return [p[0] + h * n1[0], p[1] + h * n1[1]];
                }
                let (d0, n0, n1) = (dir(i - 1), left(dir(i - 1)), left(d1));
                let t = h * cross(sub(n1, n0), d1) / cross(d0, d1);
                [p[0] + h * n0[0] + t * d0[0], p[1] + h * n0[1] + t * d0[1]]
            })
            .collect()
    };
    let mut pts = side(-width / 2.0);
    let mut inner = side(width / 2.0);
    inner.reverse();
    pts.extend(inner);
    pts
}

fn q(v: f64) -> i64 {
    (v * 1e6).round() as i64
}

fn q3(p: [f64; 3]) -> [i64; 3] {
    [q(p[0]), q(p[1]), q(p[2])]
}

fn verts(path: &OrientedPath) -> Vec<[i64; 3]> {
    path.vertices_um().into_iter().map(q3).collect()
}

/// Every leg of a decomposed path: a straight, correctly directed bar of
/// the reference 2 x 2 um section (to 0.1%, the width a 1 nm-quantised
/// 45-degree outline can measure); `axis`/`transverse_um` present exactly
/// when it is axis-aligned.
fn assert_well_formed(path: &OrientedPath) {
    for s in &path.segments {
        assert_eq!(s.box_indices, vec![0]);
        let d = sub3(s.end_um, s.start_um);
        assert!((norm3(d) - s.length_um()).abs() < 1e-9);
        assert!((s.direction[0] * d[1] - s.direction[1] * d[0]).abs() < 1e-9);
        assert!((s.direction[2]).abs() < 1e-12);
        assert_eq!(s.start_um[2], 1.0);
        assert!((s.extent_um[0] / 2.0 - 1.0).abs() < 1e-3 && s.extent_um[1] == Z);
        assert!((s.area_um2() / 4.0 - 1.0).abs() < 1e-3);
        match s.axis {
            Some(_) => assert!(s.transverse_um.is_some()),
            None => {
                assert!(s.transverse_um.is_none());
                assert!((s.direction[0].abs() - C).abs() < 1e-3);
            }
        }
    }
}

/// The legs must sweep exactly the outline's area: the corner-volume
/// convention `OrientedPath` promises, carried to 45-degree corners.
fn assert_area_conserved(path: &OrientedPath, points: &[[f64; 2]]) {
    let swept: f64 = path
        .segments
        .iter()
        .map(|s| s.length_um() * s.extent_um[0])
        .sum();
    assert!(
        (swept - 0.5 * signed_area(points)).abs() < 1e-9 * swept,
        "swept {swept} vs area {}",
        0.5 * signed_area(points)
    );
}

// --- the Manhattan oracle ---------------------------------------------------

#[test]
fn mitered_manhattan_outline_reproduces_the_box_classifiers_centreline() {
    // The tiled two-turn spiral's boxes merge into exactly the mitered
    // outline of its centreline, so both classifiers must find the same
    // electrical path -- which is what makes a 45-degree rotation of it the
    // same winding to the solver.
    let (boxes, _): (Vec<_>, Vec<f64>) = spiral_boxes_and_signs().into_iter().unzip();
    let from_boxes = classify_oriented_path(0, &ConductorRequest::from_boxes("s", boxes, None))
        .expect("box classifier accepts the spiral");
    let from_outline = decompose(&mitered(&spiral_centreline(), 2.0));
    assert_well_formed(&from_outline);
    assert_eq!(verts(&from_outline), verts(&from_boxes));
    for (a, b) in from_outline.segments.iter().zip(&from_boxes.segments) {
        assert_eq!(a.axis, b.axis);
        assert!((a.length_um() - b.length_um()).abs() < 1e-9);
    }
}

// --- 45-degree legs ----------------------------------------------------------

#[test]
fn forty_five_degree_bend_vertex_is_the_miter_midpoint() {
    let points = mitered(&[[0.0, 0.0], [20.0, 0.0], [30.0, 10.0]], 2.0);
    let path = decompose(&points);
    assert_well_formed(&path);
    assert_eq!(
        verts(&path),
        vec![
            q3([0.0, 0.0, 1.0]),
            q3([20.0, 0.0, 1.0]),
            q3([30.0, 10.0, 1.0])
        ]
    );
    let [s0, s1] = [&path.segments[0], &path.segments[1]];
    assert_eq!((s0.axis, s0.direction), (Some(0), [1.0, 0.0, 0.0]));
    assert_eq!(s1.axis, None);
    assert!((s1.direction[0] - C).abs() < 1e-12 && (s1.direction[1] - C).abs() < 1e-12);
    assert!((s0.length_um() - 20.0).abs() < 1e-9);
    assert!((s1.length_um() - 200.0f64.sqrt()).abs() < 1e-9);
    assert_area_conserved(&path, &points);
    // The leg's solid is the bbox of its rotated rectangle: a 45-degree
    // leg of length 14.14 and width 2 spans 11.21 on both x and y.
    let span = s1.solid_hi_um[0] - s1.solid_lo_um[0];
    assert!((span - (200.0f64.sqrt() + 2.0) * C).abs() < 1e-9, "{span}");
}

#[test]
fn chamfered_corner_mixes_axis_and_diagonal_legs() {
    let points = mitered(&[[0.0, 0.0], [20.0, 0.0], [30.0, 10.0], [30.0, 30.0]], 2.0);
    let path = decompose(&points);
    assert_eq!(path.segments.len(), 3);
    assert_well_formed(&path);
    let axes: Vec<Option<usize>> = path.segments.iter().map(|s| s.axis).collect();
    assert_eq!(axes, vec![Some(0), None, Some(1)]);
    assert_eq!(path.segments[2].direction, [0.0, 1.0, 0.0]);
    assert_area_conserved(&path, &points);

    // The filament grid of a 45-degree leg: same count and areas as an
    // axis-aligned one, laid out across the rotated cross-section.
    let filaments = discretize_oriented_path(&path, 1.0).unwrap();
    assert_eq!(filaments.len(), 12);
    for s in &path.segments {
        let mine: Vec<_> = filaments
            .iter()
            .filter(|f| f.segment_index == s.segment_index)
            .collect();
        assert_eq!(mine.len(), 4);
        let area: f64 = mine.iter().map(|f| f.filament.area_um2).sum();
        assert!((area - 4.0).abs() < 1e-9);
        for f in mine {
            assert!((f.filament.length_um() - s.length_um()).abs() < 1e-9);
            assert_eq!(f.filament.extent_um, [1.0, 1.0]);
            // Every filament is offset from the centreline along the leg's
            // lateral normal and z, never along its own direction.
            let off = sub3(f.filament.start_um, s.start_um);
            assert!((off[0] * s.direction[0] + off[1] * s.direction[1]).abs() < CONTACT_TOL_UM);
        }
    }
}

#[test]
fn input_orientation_and_start_vertex_do_not_matter() {
    let points = mitered(&[[0.0, 0.0], [20.0, 0.0], [30.0, 10.0], [30.0, 30.0]], 2.0);
    let base = decompose(&points);
    let mut clockwise = points.clone();
    clockwise.reverse();
    let mut rotated = points.clone();
    rotated.rotate_left(3);
    let mut both = clockwise.clone();
    both.rotate_right(2);
    for variant in [clockwise, rotated, both] {
        let path = decompose(&variant);
        assert_eq!(path.orientation, PathOrientation::Canonical);
        assert_eq!(verts(&path), verts(&base));
    }
    // Canonical start: the lexicographically smaller terminal (0, 0), not
    // the far one (30, 30).
    assert_eq!(q3(base.start_terminal_um()), q3([0.0, 0.0, 1.0]));
    let back = base.reversed().segments[1].direction;
    assert!((back[0] + C).abs() < 1e-12 && (back[1] + C).abs() < 1e-12 && back[2] == 0.0);
}

// --- explicit rejections -----------------------------------------------------

#[test]
fn holes_non_45_edges_and_spikes_are_refused_by_name() {
    let mut ring = outline(&[[0.0, 0.0], [40.0, 0.0], [40.0, 40.0], [0.0, 40.0]]);
    ring.holes_um = vec![vec![[4.0, 4.0], [36.0, 4.0], [36.0, 36.0], [4.0, 36.0]]];
    let e = classify_polygon_conductor(0, &conductor(vec![ring]))
        .expect_err("a ring is not an open path");
    assert!(e.contains("1 hole(s)"), "{e}");

    let e = err(&[[0.0, -1.0], [20.0, -1.0], [21.0, 2.0], [0.0, 2.0]]);
    assert!(e.contains("edge at 71.57 degrees"), "{e}");

    let e = err(&[
        [0.0, -1.0],
        [20.0, -1.0],
        [20.0, 1.0],
        [10.0, 1.0],
        [10.0, 5.0],
        [10.0, 1.0],
        [0.0, 1.0],
    ]);
    assert!(e.contains("doubles back on itself"), "{e}");

    let e = err(&[[0.0, 0.0], [30.0, 0.0], [10.0, 10.0]]);
    assert!(e.contains("3 vertices"), "{e}");
    assert!(err(&[]).contains("0 distinct vertices"));
}

#[test]
fn varying_width_step_is_refused() {
    // A 2 um leg turning into a 4 um leg.
    let e = err(&[
        [0.0, -1.0],
        [22.0, -1.0],
        [22.0, 20.0],
        [18.0, 20.0],
        [18.0, 1.0],
        [0.0, 1.0],
    ]);
    assert!(e.contains("needs a constant width"), "{e}");
}

#[test]
fn non_path_outlines_are_refused() {
    // A square pad is an axis-aligned rectangle: the box route refuses it
    // as not elongated, exactly as a GDS box would be.
    let e = err(&[[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]]);
    assert!(e.contains("requires an elongated conductor"), "{e}");
    // An octagon drawn with 45-degree edges has no two facing sides.
    let e = err(&[
        [0.0, 3.0],
        [3.0, 0.0],
        [10.0, 0.0],
        [13.0, 3.0],
        [13.0, 10.0],
        [10.0, 13.0],
        [3.0, 13.0],
        [0.0, 10.0],
    ]);
    assert!(e.contains("two facing sides"), "{e}");
    // A T: three legs, one leaving the middle of another.
    let e = err(&[
        [0.0, 0.0],
        [30.0, 0.0],
        [30.0, 4.0],
        [20.0, 4.0],
        [20.0, 20.0],
        [16.0, 20.0],
        [16.0, 4.0],
        [0.0, 4.0],
    ]);
    assert!(e.contains("constant-width"), "{e}");
}

#[test]
fn angled_caps_short_bends_and_flat_outlines_are_refused() {
    // A straight 2 um trace whose start is cut at 45 degrees.
    let e = err(&[[-1.0, 1.0], [21.0, 1.0], [21.0, -1.0], [1.0, -1.0]]);
    assert!(e.contains("not perpendicular"), "{e}");
    // A 45-degree bend only 2.83 um long on a 2 um-wide trace.
    let e = err(&mitered(
        &[[0.0, 0.0], [20.0, 0.0], [22.0, 2.0], [22.0, 20.0]],
        2.0,
    ));
    assert!(e.contains("leg 1") && e.contains("not bar-shaped"), "{e}");
    let mut flat = outline(&mitered(&[[0.0, 0.0], [20.0, 0.0], [30.0, 10.0]], 2.0));
    flat.z1_um = 0.0;
    let e = classify_polygon_conductor(0, &conductor(vec![flat])).unwrap_err();
    assert!(e.contains("z0_um == z1_um"), "{e}");
}

// --- shape-level routing -----------------------------------------------------

#[test]
fn shape_counts_must_match_and_only_one_bent_outline_is_read() {
    let bent = mitered(&[[0.0, 0.0], [20.0, 0.0], [30.0, 10.0]], 2.0);
    let rect = [[0.0, 0.0], [100.0, 0.0], [100.0, 2.0], [0.0, 2.0]];
    let mut c = conductor(vec![outline(&bent)]);
    c.boxes.push(c.boxes[0]);
    let e = classify_polygon_conductor(0, &c).unwrap_err();
    assert!(e.contains("2 shape(s) are axis-aligned boxes and 1"), "{e}");

    let e = classify_polygon_conductor(0, &conductor(vec![outline(&bent), outline(&bent)]))
        .unwrap_err();
    assert!(
        e.contains("2 polygon shapes with non-axis-aligned edges"),
        "{e}"
    );

    let e = classify_polygon_conductor(0, &conductor(vec![outline(&bent), outline(&rect)]))
        .unwrap_err();
    assert!(
        e.contains("alongside 1 axis-aligned rectangle shape"),
        "{e}"
    );
}

#[test]
fn rectangle_outlines_keep_the_box_route() {
    // A single rectangle drawn as a 4-point polygon is its own bbox: a bar.
    let long = [[0.0, 0.0], [100.0, 0.0], [100.0, 2.0], [0.0, 2.0]];
    assert_eq!(
        classify_polygon_conductor(0, &conductor(vec![outline(&long)])).unwrap(),
        ConductorTopology::ParallelBundle
    );
    // The tiled U drawn as three rectangle polygons: the box classifier's
    // axis-aligned path, leg for leg.
    let u: Vec<PolygonRequest> = [
        [[-1.0, -1.0], [1.0, -1.0], [1.0, 40.0], [-1.0, 40.0]],
        [[1.0, -1.0], [51.0, -1.0], [51.0, 1.0], [1.0, 1.0]],
        [[49.0, 1.0], [51.0, 1.0], [51.0, 40.0], [49.0, 40.0]],
    ]
    .iter()
    .map(|p| outline(p))
    .collect();
    match classify_polygon_conductor(4, &conductor(u)).unwrap() {
        ConductorTopology::OrientedPath(path) => {
            assert_eq!(path.conductor_index, 4);
            assert_eq!(path.segments.len(), 3);
            assert!(path.segments.iter().all(|s| s.axis.is_some()));
            assert_eq!(q3(path.segments[1].start_um), q3([0.0, 0.0, 1.0]));
        }
        other => panic!("expected an oriented path, got {other:?}"),
    }
}

#[test]
fn a_bar_shaped_bbox_does_not_hide_a_jog() {
    // 60 um along x, a 45-degree jog, 8 um along y: the bbox is a 4.3:1
    // bar, so the box route would silently have read it. The outline wins.
    let c = conductor(vec![outline(&mitered(
        &[[0.0, 0.0], [60.0, 0.0], [66.0, 6.0], [66.0, 14.0]],
        2.0,
    ))]);
    let path = match classify_conductor_topology(7, &c).unwrap() {
        ConductorTopology::OrientedPath(path) => path,
        other => panic!("expected an oriented path, got {other:?}"),
    };
    assert_eq!(path.conductor_index, 7);
    assert_eq!(path.segments.len(), 3);
    assert_eq!(path.segments[1].axis, None);

    let layout = discretize_bars(std::slice::from_ref(&c), 1.0).unwrap();
    assert_eq!(layout.series_segments.len(), 3);
    let r = resistance_ohm(&layout, std::slice::from_ref(&c), 1).unwrap();
    let length = 60.0 + 6.0 * 2.0f64.sqrt() + 8.0;
    assert!((r[0] - length * 1e-6 / (5.8e7 * 4e-12)).abs() < 1e-9 * r[0]);
    let fw = classify_full_wave_bars(std::slice::from_ref(&c)).unwrap();
    assert!(fw.windings[0]
        .as_ref()
        .unwrap()
        .segments
        .iter()
        .any(|s| s.axis.is_none()));
    assert!(fw.shared_axial_span.is_none());
}

#[test]
fn a_failed_polygon_classification_is_reported_alone_by_both_meshers() {
    // A bar-shaped bbox whose outline is a ring. The boxes alone are a valid
    // bundle, but the outline is what is read -- never the bbox -- and a ring
    // is not an open trace. The rejection is the polygon classifier's alone
    // (no legacy `classify_bars` message leads it, since the boxes are valid),
    // and the adapter hands the same text to both meshers.
    let mut ring = outline(&[[0.0, 0.0], [100.0, 0.0], [100.0, 20.0], [0.0, 20.0]]);
    ring.holes_um = vec![vec![[10.0, 5.0], [90.0, 5.0], [90.0, 15.0], [10.0, 15.0]]];
    let c = conductor(vec![ring]);
    assert!(classify_bars(std::slice::from_ref(&c)).is_ok());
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

// --- what a layout round trip does to an outline ---------------------------

#[test]
fn closed_ring_with_a_zero_width_cut_is_refused() {
    // GDS has no holes: KLayout writes a ring as one boundary whose cut
    // edges overlap and reads it back that way. Its area is conserved, so
    // only the self-contact test tells it from an open trace.
    let ring = [
        [0.0, 0.0],
        [0.0, 36.0],
        [4.0, 36.0],
        [4.0, 4.0],
        [36.0, 4.0],
        [36.0, 36.0],
        [0.0, 36.0],
        [0.0, 40.0],
        [40.0, 40.0],
        [40.0, 0.0],
    ];
    let e = err(&ring);
    assert!(e.contains("touches itself"), "{e}");
}

#[test]
fn quantised_rotated_outline_reads_as_the_exact_one() {
    // A 45-degree trace cannot place its diagonal sides on an integer
    // database-unit grid: round every vertex to 1 nm, as the GDS write does.
    let rotate = |p: [f64; 2]| [C * (p[0] - p[1]), C * (p[0] + p[1])];
    let quantise = |p: [f64; 2]| [(p[0] * 1e3).round() / 1e3, (p[1] * 1e3).round() / 1e3];
    let outline: Vec<[f64; 2]> = mitered(&spiral_centreline(), 2.0)
        .into_iter()
        .map(|p| quantise(rotate(p)))
        .collect();
    let path = decompose(&outline);
    assert_well_formed(&path);
    assert!(path.segments.iter().all(|s| s.axis.is_none()));
    // The centreline is the rotated reference to within the quantisation.
    let mut reference: Vec<[i64; 3]> = spiral_vertices()
        .into_iter()
        .map(|v| {
            let r = rotate([v.0, v.1]);
            q3([r[0], r[1], 1.0])
        })
        .collect();
    reference.reverse();
    for (got, want) in verts(&path).into_iter().zip(reference) {
        for k in 0..3 {
            assert!((got[k] - want[k]).abs() <= 1500, "{got:?} vs {want:?}");
        }
    }
}

fn spiral_centreline() -> Vec<[f64; 2]> {
    spiral_vertices().into_iter().map(|v| [v.0, v.1]).collect()
}

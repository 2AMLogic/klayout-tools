//! Constant-width polygon outlines with 45-degree legs, read as drawn and
//! decomposed into the [`OrientedPath`] every series-winding consumer already
//! handles -- issue #9434.
//!
//! `klt mom` reads each GDS shape's bbox for capacitance, and the PEEC path
//! used to inherit that bbox: an octagonal spiral became overlapping
//! near-square boxes that were refused as non-bar. The Python layer now also
//! sends the exact outline of every non-box shape
//! (`ConductorRequest::polygons`), and this module turns the one shape a
//! constant-width winding can be into a path.
//!
//! - **What decomposes.** One hole-free outline, every edge along x, y or a
//!   45-degree diagonal, that is the mitered offset of an open centreline by
//!   a constant half-width, with square-cut ends. Legs alternate freely
//!   between the four axis and four diagonal directions (an octagonal spiral
//!   mixes them); a Manhattan outline (the square spiral's tiled boxes
//!   merged into one polygon) decomposes too, to the very centreline the box
//!   classifier finds.
//! - **How.** Such an outline's edge directions read `d_1..d_n, cap,
//!   -d_n..-d_1, cap` around the contour: one side lists the legs in order,
//!   the far cap, the other side lists them again reversed, the near cap.
//!   The split is found by matching that pattern at every rotation. The two
//!   sides' edges of leg `k` then face each other across the width, and
//!   corner `k` has one vertex on each side (`P_k`, `Q_k`). The electrical
//!   vertex is their midpoint -- exact for a mitered corner of any turn
//!   angle, because the outer and inner miter vertices lie at equal
//!   distances from the centreline vertex along its bisector -- and the
//!   terminals are the cap midpoints. The corner-volume convention of
//!   `oriented_path.rs` therefore carries over unchanged: the legs sweep
//!   exactly the outline's area, which is also the final validity check.
//! - **What is refused** (each with a message naming it): holes; an edge at
//!   any other angle than a multiple of 45 degrees (curved or
//!   arbitrary-angle polygons); a zero-width spike; varying width; a turn
//!   other than 45 or 90 degrees; a non-perpendicular end cap; an outline
//!   that is not two facing sides at all (a pad, a T, a closed shape); a leg
//!   too short to be a bar; and the shape-level mismatches of
//!   [`classify_polygon_conductor`]. Nothing here ever reads a bbox.

use super::oriented_path::{
    classify_box_conductor, lex_less, ConductorTopology, OrientedPath, PathOrientation, PathSegment,
};
use super::solid::CONTACT_TOL_UM;
use super::MIN_BAR_ASPECT_RATIO;
use crate::contract::{ConductorRequest, PolygonRequest};

mod outline;

use outline::{
    clean_outline, cross, direction_class, dot, mid, norm, self_contact, signed_area, sub,
};

/// Largest relative width variation that still reads as one constant-width
/// trace. The sides of a diagonal leg are lines `x - y = c` whose intercepts
/// are rounded to the layout's database unit, so its measured width can
/// differ from an axis-aligned leg's by a few 1e-3 of the width at a 1 nm
/// database unit; a real taper or width step is far larger.
const WIDTH_TOL: f64 = 0.01;

/// Largest relative mismatch between the area the legs sweep and the
/// outline's area that still reads as a mitered constant-width trace with
/// square-cut ends. Exact geometry conserves it to round-off, database-unit
/// rounding of 45-degree vertices perturbs it by ~1e-5, and one angled end
/// cap of a 2 um-wide trace already moves it by ~1e-3.
const AREA_TOL: f64 = 1e-4;

/// A decomposed trace: its centreline vertices, then each leg's width.
type Split = (Vec<[f64; 3]>, Vec<f64>);

/// Classify a conductor that carries exact polygon outlines (issue #9434).
/// Every such conductor arrives with as many outlines as boxes (the Python
/// layer sends one per non-box shape, plus the bbox of each): the outlines
/// are what is read. Outlines that are axis-aligned rectangles are exactly
/// their own bbox, so they keep the box route; otherwise exactly one
/// non-rectangular outline decomposes as a 45-degree winding.
pub(super) fn classify_polygon_conductor(
    conductor_index: usize,
    conductor: &ConductorRequest,
) -> Result<ConductorTopology<'_>, String> {
    let name = conductor.name.as_str();
    let (boxes, outlines) = (conductor.boxes.len(), conductor.polygons.len());
    if boxes != outlines {
        return Err(format!(
            "conductor {name:?}: {boxes} shape(s) are axis-aligned boxes and {outlines} are \
             polygons with non-axis-aligned edges -- a winding with 45-degree segments is read \
             from ONE polygon shape per conductor (axis-aligned rectangles keep the box route); \
             draw it as a single polygon, or as boxes"
        ));
    }
    let bent = (0..outlines)
        .filter(|&i| !is_rectangle(&conductor.polygons[i]))
        .count();
    let one = "a winding with 45-degree segments is read from ONE polygon shape per conductor; \
               merge the shapes into one polygon first";
    match (bent, outlines) {
        (0, _) => classify_box_conductor(conductor_index, conductor),
        (1, 1) => {
            let ((vertices, widths), thickness) = decompose_outline(name, &conductor.polygons[0])?;
            Ok(ConductorTopology::OrientedPath(build_path(
                conductor_index,
                vertices,
                widths,
                thickness,
            )))
        }
        (1, _) => Err(format!(
            "conductor {name:?}: one polygon with non-axis-aligned edges alongside {} \
             axis-aligned rectangle shape(s) -- {one}",
            outlines - 1
        )),
        (n, _) => Err(format!(
            "conductor {name:?}: {n} polygon shapes with non-axis-aligned edges -- {one}"
        )),
    }
}

/// Whether an outline is a hole-free axis-aligned rectangle: exactly its
/// own bbox, which the box route already reads.
fn is_rectangle(polygon: &PolygonRequest) -> bool {
    if !polygon.holes_um.is_empty() {
        return false;
    }
    let Ok(pts) = clean_outline("", &polygon.points_um) else {
        return false;
    };
    let m = pts.len();
    m == 4
        && (0..m).all(|i| {
            let e = sub(pts[(i + 1) % m], pts[i]);
            e[0].abs() <= CONTACT_TOL_UM || e[1].abs() <= CONTACT_TOL_UM
        })
}

/// Decompose one outline into its centreline vertices (at the outline's
/// mid-thickness z), each leg's width, and the thickness.
fn decompose_outline(name: &str, polygon: &PolygonRequest) -> Result<(Split, f64), String> {
    let holes = polygon.holes_um.len();
    if holes != 0 {
        return Err(format!(
            "conductor {name:?}: its polygon outline has {holes} hole(s) -- a winding with a \
             hole (a closed ring) is not an open series path"
        ));
    }
    let thickness = polygon.z1_um - polygon.z0_um;
    if thickness.abs() <= CONTACT_TOL_UM {
        return Err(format!(
            "conductor {name:?}: its polygon outline has z0_um == z1_um -- a true 3-D bar \
             needs a non-zero thickness to carry current"
        ));
    }
    let zc = 0.5 * (polygon.z0_um + polygon.z1_um);
    let pts = clean_outline(name, &polygon.points_um)?;
    if self_contact(&pts) {
        return Err(format!(
            "conductor {name:?}: its polygon outline touches itself (two edges that do not \
             share a vertex meet or cross) -- a closed ring, or a winding whose turns touch, \
             is not an open series path"
        ));
    }
    let m = pts.len();
    if m < 4 || m % 2 != 0 {
        return Err(format!(
            "conductor {name:?}: its polygon outline has {m} vertices -- not the two facing \
             sides of a constant-width trace (an even count of 4 or more; a pad, a branch or a \
             closed shape has no single series path)"
        ));
    }
    let (mut dirs, mut units) = (Vec::with_capacity(m), Vec::with_capacity(m));
    for i in 0..m {
        let (class, unit) = direction_class(name, pts[i], pts[(i + 1) % m])?;
        dirs.push(class);
        units.push(unit);
    }
    let area = 0.5 * signed_area(&pts);
    let (legs, mut found, mut why_not) = ((m - 2) / 2, None::<Split>, None);
    for r in 0..m {
        if !faces_at(&dirs, r, legs) {
            continue;
        }
        match legs_at(name, &pts, (&dirs, &units), r, legs, area, [zc, thickness]) {
            // The same trace read from its other terminal lists the legs
            // backwards; canonicalised, the two candidates coincide.
            Ok(split) => {
                let candidate = canonical(split);
                match &found {
                    None => found = Some(candidate),
                    Some(first) if same_split(first, &candidate) => {}
                    Some(_) => {
                        return Err(format!(
                            "conductor {name:?}: its polygon outline decomposes into a series \
                             path in two different ways -- ambiguous corner ownership"
                        ));
                    }
                }
            }
            Err(e) => {
                why_not.get_or_insert(e);
            }
        }
    }
    found.map(|split| (split, thickness)).ok_or_else(|| {
        why_not.unwrap_or_else(|| {
            format!(
                "conductor {name:?}: its polygon outline is not a constant-width trace: its \
                 edges do not form two facing sides joined by two end caps (a pad, a T or a \
                 branched polygon has no single series path)"
            )
        })
    })
}

/// The edge-direction pattern of a constant-width trace split at rotation
/// `r`: `n` side-A edges, a cap, the same `n` directions reversed, a cap.
fn faces_at(dirs: &[usize], r: usize, n: usize) -> bool {
    let m = dirs.len();
    (0..n).all(|j| dirs[(r + n + 1 + j) % m] == (dirs[(r + n - 1 - j) % m] + 4) % 8)
}

/// Build the legs for the split at rotation `r`: outline vertex `i` is
/// `v_{r + i}`; side A's edge `k` runs `P_k -> P_{k+1}` with `P_k = v_k`,
/// side B's runs `Q_{k+1} -> Q_k` with `Q_j = v_{2n + 1 - j}`; the far cap
/// is `P_n -> Q_n`, the near cap `Q_0 -> P_0`. `z` is `[mid-thickness,
/// thickness]`. Returns the centreline vertices and per-leg widths.
fn legs_at(
    name: &str,
    pts: &[[f64; 2]],
    (dirs, units): (&[usize], &[[f64; 2]]),
    r: usize,
    n: usize,
    area: f64,
    z: [f64; 2],
) -> Result<Split, String> {
    let (zc, thickness) = (z[0], z[1]);
    let m = pts.len();
    let p = |i: usize| pts[(r + i) % m];
    let q = |i: usize| pts[(r + 2 * n + 1 - i) % m];
    for k in 1..n {
        let turn = (dirs[(r + k) % m] + 8 - dirs[(r + k - 1) % m]) % 8;
        if turn == 3 || turn == 5 {
            return Err(format!(
                "conductor {name:?}: its polygon outline turns {} degrees at corner {k} -- \
                 only 45- and 90-degree turns are supported",
                if turn == 3 { 135 } else { 225 }
            ));
        }
    }
    let square_cut = |a: usize, b: usize| matches!((dirs[b] + 8 - dirs[a]) % 8, 2 | 6);
    if !square_cut((r + n + m - 1) % m, (r + n) % m) || !square_cut(r, (r + 2 * n + 1) % m) {
        return Err(format!(
            "conductor {name:?}: its polygon outline ends in a cap that is not perpendicular \
             to its leg -- a winding with 45-degree segments needs square-cut ends (angled or \
             mitered trace ends are not supported)"
        ));
    }

    let mut widths: Vec<f64> = Vec::with_capacity(n);
    for k in 0..n {
        let (a0, a1, b0, b1) = (p(k), p(k + 1), q(k + 1), q(k));
        let e = sub(a1, a0);
        let length = norm(e);
        let u = units[(r + k) % m];
        let (w0, w1) = (cross(u, sub(b0, a0)), cross(u, sub(b1, a1)));
        // Side B runs against `u`, so its axial projection is `[eb, sb]`.
        let (sb, eb) = (dot(sub(b0, a0), u), dot(sub(b1, a0), u));
        let facing = w0 > CONTACT_TOL_UM
            && w1 > CONTACT_TOL_UM
            && sb.min(length) - eb.max(0.0) > CONTACT_TOL_UM;
        if !facing {
            return Err(format!(
                "conductor {name:?}: the two side edges of leg {k} in its polygon outline do \
                 not face each other across the trace width (signed widths {w0:.4} and \
                 {w1:.4} um) -- the outline is not a constant-width trace"
            ));
        }
        let width = 0.5 * (w0 + w1);
        let first = widths.first().copied().unwrap_or(width);
        if (w0 - w1).abs() > WIDTH_TOL * width || (width - first).abs() > WIDTH_TOL * first {
            return Err(format!(
                "conductor {name:?}: leg {k} of its polygon outline is {w0:.4} um wide at one \
                 end and {w1:.4} um at the other, where the first leg is {first:.4} um -- a \
                 winding with 45-degree segments needs a constant width (a taper or width \
                 step is not supported)"
            ));
        }
        widths.push(width);
    }

    let vertices: Vec<[f64; 3]> = (0..=n)
        .map(|k| {
            let v = mid(p(k), q(k));
            [v[0], v[1], zc]
        })
        .collect();
    let mut swept = 0.0;
    for k in 0..n {
        let length = norm3(sub3(vertices[k + 1], vertices[k]));
        if length < MIN_BAR_ASPECT_RATIO * widths[k].max(thickness) {
            return Err(format!(
                "conductor {name:?}: leg {k} of its polygon outline is not bar-shaped ({length:.4} \
                 um long for a {:.4} x {:.4} um cross-section) -- a 45-degree bend too short \
                 to be a bar is not supported; its longest dimension must be at least \
                 {MIN_BAR_ASPECT_RATIO}x the others",
                widths[k], thickness
            ));
        }
        swept += length * widths[k];
    }
    if (swept - area).abs() > AREA_TOL * area {
        return Err(format!(
            "conductor {name:?}: its polygon outline encloses {area:.4} um^2 but its centreline \
             legs sweep {swept:.4} um^2 -- not a constant-width trace with mitered (sharp) \
             corners and square-cut ends"
        ));
    }
    Ok((vertices, widths))
}

/// Relative width agreement between a trace's two terminal readings below
/// which they are the same path. The readings measure each leg's width from
/// opposite side edges, whose quantised vertices differ, so they agree to
/// ~1e-5 -- far inside any real difference between two decompositions.
const READING_TOL: f64 = 1e-3;

/// Whether two decompositions describe the same path. The two terminals'
/// readings measure each leg's width from opposite side edges, so the
/// widths agree only to the outline's quantisation; the vertices agree to
/// round-off.
fn same_split(a: &Split, b: &Split) -> bool {
    a.0.len() == b.0.len()
        && a.0
            .iter()
            .flatten()
            .zip(b.0.iter().flatten())
            .all(|(x, y)| (x - y).abs() <= CONTACT_TOL_UM)
        && a.1
            .iter()
            .zip(&b.1)
            .all(|(x, y)| (x - y).abs() <= READING_TOL * x)
}

/// Canonical traversal order for a decomposition: the lexicographically
/// smaller terminal first (the box classifier's rule).
fn canonical(mut split: Split) -> Split {
    let (vertices, widths) = &mut split;
    if lex_less(&vertices[vertices.len() - 1], &vertices[0]) {
        vertices.reverse();
        widths.reverse();
    }
    split
}

/// Assemble an already-canonical decomposition into an [`OrientedPath`],
/// each leg owning the request box that carries its outline.
fn build_path(
    conductor_index: usize,
    vertices: Vec<[f64; 3]>,
    widths: Vec<f64>,
    thickness: f64,
) -> OrientedPath {
    let segments = vertices
        .windows(2)
        .zip(&widths)
        .enumerate()
        .map(|(segment_index, (w, &width))| {
            let (start_um, end_um) = (w[0], w[1]);
            let d = sub3(end_um, start_um);
            let length = norm3(d);
            let direction = [d[0] / length, d[1] / length, d[2] / length];
            let axis = (0..3).find(|&k| (direction[k].abs() - 1.0).abs() < 1e-9);
            let n = [-direction[1], direction[0]];
            let (mut lo, mut hi) = ([f64::MAX; 3], [f64::MIN; 3]);
            for base in [start_um, end_um] {
                for sign in [-1.0, 1.0] {
                    let c = [
                        base[0] + sign * width * n[0] / 2.0,
                        base[1] + sign * width * n[1] / 2.0,
                    ];
                    lo[0] = lo[0].min(c[0]);
                    hi[0] = hi[0].max(c[0]);
                    lo[1] = lo[1].min(c[1]);
                    hi[1] = hi[1].max(c[1]);
                }
            }
            lo[2] = start_um[2] - thickness / 2.0;
            hi[2] = start_um[2] + thickness / 2.0;
            // A leg that happens to run along an axis (a Manhattan outline
            // merged into one polygon) carries the same axis frame as a
            // box-drawn leg; only a 45-degree leg leaves it `None`.
            let extent_um = [width, thickness];
            let transverse_um = axis.map(|ax| {
                let others = match ax {
                    0 => [1, 2],
                    1 => [0, 2],
                    _ => [0, 1],
                };
                [
                    (
                        start_um[others[0]] - width / 2.0,
                        start_um[others[0]] + width / 2.0,
                    ),
                    (
                        start_um[others[1]] - thickness / 2.0,
                        start_um[others[1]] + thickness / 2.0,
                    ),
                ]
            });
            PathSegment {
                conductor_index,
                segment_index,
                box_indices: vec![0],
                direction,
                axis,
                start_um,
                end_um,
                transverse_um,
                extent_um,
                solid_lo_um: lo,
                solid_hi_um: hi,
            }
        })
        .collect();
    OrientedPath {
        conductor_index,
        orientation: PathOrientation::Canonical,
        segments,
    }
}

fn sub3(a: [f64; 3], b: [f64; 3]) -> [f64; 3] {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

fn norm3(a: [f64; 3]) -> f64 {
    (a[0] * a[0] + a[1] * a[1] + a[2] * a[2]).sqrt()
}

#[cfg(test)]
mod tests;

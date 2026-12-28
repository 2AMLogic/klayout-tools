//! Outline preprocessing for `polygon_path.rs` (issue #9434): the planar
//! vector helpers, and the steps every outline goes through before it is
//! decomposed -- canonicalisation (distinct, counter-clockwise, no collinear
//! vertices), classification of each edge as one of the eight 45-degree
//! directions, and the self-contact test that tells a closed ring from an
//! open trace.

use super::super::solid::CONTACT_TOL_UM;

/// Largest perpendicular distance (um) an edge's far endpoint may sit from
/// the nearest exact 0/45/90-degree line through its start, and still read
/// as that direction. It is a distance, not an angle, because that is how a
/// layout grid perturbs an outline: every vertex lands on a database unit,
/// so a rotated or mitered trace's edges miss the exact direction by up to
/// about one database unit whatever their length (0.001 um at a 1 nm grid,
/// 0.01 um at a 10 nm one). 0.02 um admits grids up to 25 nm; an edge that
/// is visibly not at 45 degrees (a 100 um edge half a degree off sits
/// 0.4 um off its line) does not pass.
const DIRECTION_TOL_UM: f64 = 0.02;

const QUARTER_TURN: f64 = std::f64::consts::PI / 4.0;

/// The exact unit vector of each of the eight directions, counter-clockwise
/// from +x (the sine and cosine of a multiple of 45 degrees carry a last-bit
/// error otherwise).
const UNITS: [[f64; 2]; 8] = {
    const C: f64 = std::f64::consts::FRAC_1_SQRT_2;
    [
        [1.0, 0.0],
        [C, C],
        [0.0, 1.0],
        [-C, C],
        [-1.0, 0.0],
        [-C, -C],
        [0.0, -1.0],
        [C, -C],
    ]
};
const DEG_PER_RAD: f64 = 180.0 / std::f64::consts::PI;

/// The outline as the decomposition reads it: distinct vertices in
/// counter-clockwise order, with every vertex lying on a straight run of its
/// neighbours removed.
pub(super) fn clean_outline(name: &str, raw: &[[f64; 2]]) -> Result<Vec<[f64; 2]>, String> {
    let mut pts: Vec<[f64; 2]> = Vec::with_capacity(raw.len());
    for &p in raw {
        if pts.last().is_none_or(|l| norm(sub(p, *l)) > CONTACT_TOL_UM) {
            pts.push(p);
        }
    }
    while pts.len() > 1 && norm(sub(pts[0], pts[pts.len() - 1])) <= CONTACT_TOL_UM {
        pts.pop();
    }
    let too_few = |n: usize| {
        format!("conductor {name:?}: its polygon outline has {n} distinct vertices -- not a trace")
    };
    if pts.len() < 3 {
        return Err(too_few(pts.len()));
    }
    if signed_area(&pts) < 0.0 {
        pts.reverse();
    }
    loop {
        let m = pts.len();
        let mut merge = None;
        for i in 0..m {
            let (a, b, c) = (pts[(i + m - 1) % m], pts[i], pts[(i + 1) % m]);
            let (e0, e1) = (sub(b, a), sub(c, b));
            if cross(e0, e1).abs() > DIRECTION_TOL_UM * norm(e0) {
                continue;
            }
            if dot(e0, e1) < 0.0 {
                return Err(format!(
                    "conductor {name:?}: its polygon outline doubles back on itself at vertex \
                     {i} (a zero-width spike) -- not a constant-width trace"
                ));
            }
            merge = Some(i);
            break;
        }
        match merge {
            Some(i) => {
                pts.remove(i);
            }
            None => break,
        }
    }
    if pts.len() < 3 {
        return Err(too_few(pts.len()));
    }
    Ok(pts)
}

/// Which of the eight 45-degree directions an edge runs along (multiples of
/// 45 degrees counter-clockwise from +x), with that direction's exact unit
/// vector. The caller measures the trace width against the exact vector,
/// not the edge's own: a quantised vertex tilts a long edge by ~1e-5 rad,
/// which across a leg-length lever arm would move the measured width far
/// more than the vertex itself moved.
pub(super) fn direction_class(
    name: &str,
    from: [f64; 2],
    to: [f64; 2],
) -> Result<(usize, [f64; 2]), String> {
    let e = sub(to, from);
    let angle = e[1].atan2(e[0]);
    let k = (angle / QUARTER_TURN).round();
    let snapped = k * QUARTER_TURN;
    let off_line = e[0] * (-snapped.sin()) + e[1] * snapped.cos();
    if off_line.abs() > DIRECTION_TOL_UM {
        return Err(format!(
            "conductor {name:?}: its polygon outline has an edge at {:.2} degrees from +x -- \
             every edge of a winding with 45-degree segments must run along x, y or a 45-degree \
             diagonal (curved or arbitrary-angle polygons are not supported)",
            angle * DEG_PER_RAD
        ));
    }
    let class = (k as i64).rem_euclid(8) as usize;
    Ok((class, UNITS[class]))
}

/// Whether the outline touches or crosses itself: two edges that do not
/// share a vertex come within [`CONTACT_TOL_UM`] of each other. A closed
/// ring written to GDS loses its hole and comes back as one boundary with a
/// zero-width cut, whose two cut edges overlap; a winding whose turns touch
/// looks the same. Neither is an open trace.
pub(super) fn self_contact(pts: &[[f64; 2]]) -> bool {
    let m = pts.len();
    (0..m).any(|i| {
        ((i + 2)..m).any(|j| {
            if i == 0 && j == m - 1 {
                return false;
            }
            edges_close(pts[i], pts[(i + 1) % m], pts[j], pts[(j + 1) % m])
        })
    })
}

fn edges_close(p1: [f64; 2], p2: [f64; 2], p3: [f64; 2], p4: [f64; 2]) -> bool {
    let side = |a, b, p| (sub(b, a)[0] * sub(p, a)[1] - sub(b, a)[1] * sub(p, a)[0]).signum();
    let crosses =
        side(p1, p2, p3) * side(p1, p2, p4) < 0.0 && side(p3, p4, p1) * side(p3, p4, p2) < 0.0;
    crosses
        || [
            point_segment_distance(p3, p4, p1),
            point_segment_distance(p3, p4, p2),
            point_segment_distance(p1, p2, p3),
            point_segment_distance(p1, p2, p4),
        ]
        .into_iter()
        .min_by(|a, b| a.total_cmp(b))
        .is_some_and(|d| d <= CONTACT_TOL_UM)
}

fn point_segment_distance(a: [f64; 2], b: [f64; 2], p: [f64; 2]) -> f64 {
    let ab = sub(b, a);
    let t = (dot(sub(p, a), ab) / dot(ab, ab)).clamp(0.0, 1.0);
    norm(sub(p, [a[0] + t * ab[0], a[1] + t * ab[1]]))
}

/// Twice the signed area of a closed polygon (positive when counter-clockwise).
pub(super) fn signed_area(pts: &[[f64; 2]]) -> f64 {
    pts.windows(2).map(|w| cross(w[0], w[1])).sum::<f64>() + cross(pts[pts.len() - 1], pts[0])
}

pub(super) fn sub(a: [f64; 2], b: [f64; 2]) -> [f64; 2] {
    [a[0] - b[0], a[1] - b[1]]
}

pub(super) fn dot(a: [f64; 2], b: [f64; 2]) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}

pub(super) fn cross(a: [f64; 2], b: [f64; 2]) -> f64 {
    a[0] * b[1] - a[1] * b[0]
}

pub(super) fn norm(a: [f64; 2]) -> f64 {
    dot(a, a).sqrt()
}

pub(super) fn mid(a: [f64; 2], b: [f64; 2]) -> [f64; 2] {
    [(a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0]
}

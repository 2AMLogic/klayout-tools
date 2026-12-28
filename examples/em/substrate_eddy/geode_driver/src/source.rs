//! Impressed loop current and its Whitney edge moments.
//!
//! `J` must be divergence-free everywhere, its normal component continuous
//! across every face: a source with `∇ · J ≠ 0` deposits charge, whose
//! curl-free field scales as `1/ω²` and swamps the inductive reaction (the
//! first cut of this driver did exactly that at the loop corners).
//! Straight bar cells carry the bar direction. Each corner square is one
//! mesh cell, cut by the diagonal that joins its two off-corner vertices, so
//! the triangle on the loop's inner vertex touches both the face the
//! current enters through and the one it leaves through: its tets carry
//! the sum of the two bar directions (flux `I` in, flux `I` out, nothing
//! through the outer faces or the diagonal plane) and the outer triangle's
//! tets carry nothing. That is why the bar is one cell wide on this mesh.

use std::collections::HashMap;

use faer::c64;
use geode_core::driven::solve::CurrentSource;
use geode_core::mesh::TetMesh;

use crate::Args;

pub(super) struct LoopSource {
    pub current: CurrentSource,
    pub moments: Vec<c64>,
    pub n_tets: usize,
    pub volume_um3: f64,
}

/// The four bars as `[x0, y0, x1, y1]` footprints with their unit current
/// direction; `z` within `[bar_bottom, bar_top]`.
fn bars(a: &Args) -> [([f64; 4], [f64; 2]); 4] {
    let (h, w) = (a.half_um, a.bar_width_um);
    [
        ([-h, -h, h, -h + w], [1.0, 0.0]),
        ([h - w, -h + w, h, h - w], [0.0, 1.0]),
        ([-h, h - w, h, h], [-1.0, 0.0]),
        ([-h, -h + w, -h + w, h - w], [0.0, -1.0]),
    ]
}

pub(super) fn build(args: &Args, mesh: &TetMesh, centroids: &[[f64; 3]]) -> LoopSource {
    let (h, w) = (args.half_um, args.bar_width_um);
    let (bar_bottom, bar_top) = (
        args.bar_height_um,
        args.bar_height_um + args.bar_thickness_um,
    );
    let j0 = 1.0 / (args.bar_width_um * args.bar_thickness_um);
    let bars = bars(args);

    // Divergence-free routing (module docs): corner squares first, then the
    // straight bars. In a corner square the tets on the loop's inner side
    // of the off-corner diagonal (`|x| + |y| < 2h - w`) carry the sum of
    // the two bar directions, `(-sy, sx)` at the corner `(sx, sy)`; the
    // rest carry nothing.
    let current = |c: [f64; 3]| -> Option<[f64; 2]> {
        if c[2] < bar_bottom - 1e-9 || c[2] > bar_top + 1e-9 {
            return None;
        }
        let (ax, ay) = (c[0].abs(), c[1].abs());
        if ax > h - w - 1e-9 && ax < h + 1e-9 && ay > h - w - 1e-9 && ay < h + 1e-9 {
            return if ax + ay < 2.0 * h - w {
                Some([-c[1].signum(), c[0].signum()])
            } else {
                None
            };
        }
        bars.iter()
            .find(|(b, _)| {
                c[0] > b[0] + 1e-9 && c[0] < b[2] - 1e-9 && c[1] > b[1] + 1e-9 && c[1] < b[3] - 1e-9
            })
            .map(|(_, d)| *d)
    };

    // Raw moments `m_i = ∫ N_i · J dV` over the Whitney basis
    // `N_ab = λ_a ∇λ_b − λ_b ∇λ_a` (`a < b`, the mesh edge order):
    // `∫_tet N_ab dV = (V/4)(∇λ_b − ∇λ_a)`.
    let edges = mesh.edges();
    let edge_index: HashMap<(u32, u32), usize> = edges
        .iter()
        .enumerate()
        .map(|(i, e)| ((e[0], e[1]), i))
        .collect();
    let mut moments = vec![c64::new(0.0, 0.0); edges.len()];
    const TET_EDGES: [[usize; 2]; 6] = [[0, 1], [0, 2], [0, 3], [1, 2], [1, 3], [2, 3]];
    let mut j_tet = vec![[c64::new(0.0, 0.0); 3]; mesh.n_tets()];
    let mut n_tets = 0;
    let mut volume_um3 = 0.0;
    for (t, &centroid) in centroids.iter().enumerate() {
        let Some(d) = current(centroid) else { continue };
        j_tet[t] = [
            c64::new(d[0] * j0, 0.0),
            c64::new(d[1] * j0, 0.0),
            c64::new(0.0, 0.0),
        ];
        let tet = mesh.tets[t];
        let j = &j_tet[t];
        let grad = barycentric_gradients(&mesh.nodes, &tet);
        let volume = tet_volume(&mesh.nodes, &tet);
        n_tets += 1;
        volume_um3 += volume;
        for [a, b] in TET_EDGES {
            let (lo, hi) = if tet[a] < tet[b] { (a, b) } else { (b, a) };
            let i = edge_index[&(tet[lo], tet[hi])];
            let dot = (grad[hi][0] - grad[lo][0]) * j[0].re
                + (grad[hi][1] - grad[lo][1]) * j[1].re
                + (grad[hi][2] - grad[lo][2]) * j[2].re;
            moments[i] += c64::new(volume / 4.0 * dot, 0.0);
        }
    }
    assert!(n_tets > 0, "no tet carries the loop current");
    LoopSource {
        current: CurrentSource { j_tet },
        moments,
        n_tets,
        volume_um3,
    }
}

/// Gradients of the four barycentric coordinates of a tet (any orientation).
fn barycentric_gradients(nodes: &[[f64; 3]], tet: &[u32; 4]) -> [[f64; 3]; 4] {
    let v = tet.map(|i| nodes[i as usize]);
    let e1 = sub(v[1], v[0]);
    let e2 = sub(v[2], v[0]);
    let e3 = sub(v[3], v[0]);
    let det = dot(e1, cross(e2, e3));
    let g1 = cross(e2, e3);
    let g2 = cross(e3, e1);
    let g3 = cross(e1, e2);
    [
        [
            -(g1[0] + g2[0] + g3[0]) / det,
            -(g1[1] + g2[1] + g3[1]) / det,
            -(g1[2] + g2[2] + g3[2]) / det,
        ],
        [g1[0] / det, g1[1] / det, g1[2] / det],
        [g2[0] / det, g2[1] / det, g2[2] / det],
        [g3[0] / det, g3[1] / det, g3[2] / det],
    ]
}

fn tet_volume(nodes: &[[f64; 3]], tet: &[u32; 4]) -> f64 {
    let v = tet.map(|i| nodes[i as usize]);
    (dot(sub(v[1], v[0]), cross(sub(v[2], v[0]), sub(v[3], v[0]))) / 6.0).abs()
}

fn sub(a: [f64; 3], b: [f64; 3]) -> [f64; 3] {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

fn cross(a: [f64; 3], b: [f64; 3]) -> [f64; 3] {
    [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]
}

fn dot(a: [f64; 3], b: [f64; 3]) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mesh;
    use geode_core::assembly::nedelec::tet_centroids;

    #[test]
    fn loop_current_has_no_charge_at_the_corners_or_along_the_bars() {
        let args = Args {
            half_um: 5.0,
            box_half_um: 12.0,
            box_top_um: 15.0,
            wafer_um: 12.0,
            ..Args::default()
        };
        let domain = mesh::build(&args);
        let mesh = &domain.mesh;
        let source = build(&args, mesh, &tet_centroids(mesh));

        // Four 6 x 2 straight bars and four half-filled 2 x 2 corner squares,
        // all 2 um thick.
        assert!((source.volume_um3 - 112.0).abs() < 1e-10);
        assert!(source.moments.iter().any(|m| m.re.abs() > 1e-3));

        // A nodal basis gradient is the signed sum of its incident Whitney
        // edges. Pairing it with J gives zero at every node for a closed loop.
        let mut nodal_flux = vec![0.0; mesh.n_nodes()];
        for ([lo, hi], moment) in mesh.edges().into_iter().zip(source.moments) {
            nodal_flux[lo as usize] -= moment.re;
            nodal_flux[hi as usize] += moment.re;
        }
        for (node, flux) in nodal_flux.iter().enumerate() {
            assert!(flux.abs() < 1e-12, "net flux {flux} at node {node}");
        }
    }
}

//! Graded mesh of the square loop and its enclosing PEC box.

use std::env;

use geode_core::analytic::waveguide::TriMesh;
use geode_core::mesh::{ExtrudedEdge, TetMesh, extrude_tri_mesh_layers};
use serde::Serialize;

use crate::Args;

pub(super) struct Domain {
    pub mesh: TetMesh,
    pub interior_mask: Vec<bool>,
    pub stats: GridStats,
}

#[derive(Serialize)]
pub(super) struct GridStats {
    pub n_nodes: usize,
    pub n_tets: usize,
    pub n_edges: usize,
    pub n_interior: usize,
    pub n_x: usize,
    pub n_y: usize,
    pub n_z: usize,
    pub min_step_um: f64,
    pub max_step_um: f64,
}

/// Cell sizes covering `length`, starting at `first`, growing by `growth`
/// up to `max_step`, rescaled so they sum to `length` exactly.
fn cell_sizes(length: f64, first: f64, growth: f64, max_step: f64) -> Vec<f64> {
    assert!(length > 0.0, "span must be positive");
    let mut sizes = Vec::new();
    let mut s = first;
    let mut sum = 0.0;
    while sum < length * (1.0 - 1e-12) {
        let size = s.min(max_step);
        sizes.push(size);
        sum += size;
        s *= growth;
    }
    let scale = length / sum;
    sizes.iter().map(|x| x * scale).collect()
}

/// At most `max_step` long, equal, summing to `length`.
fn uniform(length: f64, max_step: f64) -> Vec<f64> {
    assert!(length > 0.0, "span must be positive");
    let n = ((length / max_step).ceil() as usize).max(1);
    vec![length / n as f64; n]
}

/// Axis points from `start` through `sizes`, in direction `sign`.
fn points_from(start: f64, sizes: &[f64], sign: f64) -> Vec<f64> {
    let total: f64 = sizes.iter().sum();
    let mut axis = vec![start];
    let mut x = start;
    for (i, &s) in sizes.iter().enumerate() {
        x = if i + 1 == sizes.len() {
            start + sign * total
        } else {
            x + sign * s
        };
        axis.push(x);
    }
    axis
}

/// Merge ascending pieces, dropping coincident points.
fn merge(parts: Vec<Vec<f64>>) -> Vec<f64> {
    let mut all: Vec<f64> = parts.into_iter().flatten().collect();
    all.sort_by(|p, q| p.partial_cmp(q).unwrap());
    let mut out: Vec<f64> = Vec::with_capacity(all.len());
    for x in all {
        if out.last().is_none_or(|last| (x - last).abs() > 1e-9) {
            out.push(x);
        }
    }
    out
}

/// One lateral axis: a bar on `[inner, half]`, the loop interior graded
/// fine at the bar and coarse at the centre, the outside graded fine at the
/// bar and coarse at the ground wall of `box_half`.
fn lateral_axis(
    half: f64,
    bar_width: f64,
    box_half: f64,
    step: f64,
    growth: f64,
    max_step: f64,
) -> Vec<f64> {
    let inner = half - bar_width;
    let bar = vec![bar_width];
    let coarse_first: Vec<f64> = cell_sizes(inner, step, growth, max_step)
        .into_iter()
        .rev()
        .collect();
    let outside = cell_sizes(box_half - half, step, growth, max_step);
    let right_interior = points_from(0.0, &coarse_first, 1.0);
    let left_interior: Vec<f64> = right_interior.iter().rev().skip(1).map(|v| -v).collect();
    let mut left_outside = points_from(-half, &outside, -1.0);
    left_outside.reverse();
    let mut left_bar = points_from(-inner, &bar, -1.0);
    left_bar.reverse();
    merge(vec![
        left_outside,
        left_bar,
        left_interior,
        right_interior,
        points_from(inner, &bar, 1.0),
        points_from(half, &outside, 1.0),
    ])
}

/// The vertical axis: graded coarse with depth from the wafer surface,
/// uniform through the epi, the gap and the bar, graded fine at the bar top
/// and coarse at the ceiling.
fn vertical_axis(a: &Args) -> Vec<f64> {
    let depth = cell_sizes(
        a.wafer_um,
        a.depth_step_um,
        a.depth_growth,
        a.depth_max_step_um,
    );
    let (bottom, top) = (a.bar_height_um, a.bar_height_um + a.bar_thickness_um);
    let above = cell_sizes(a.box_top_um - top, a.step_um, a.growth, a.max_step_um);
    let mut parts = vec![points_from(0.0, &depth, -1.0)];
    if a.epi_um > 0.0 {
        let epi = uniform(a.epi_um, a.step_um);
        parts.push(points_from(0.0, &epi, 1.0));
    }
    if bottom > a.epi_um {
        let gap = uniform(bottom - a.epi_um, a.step_um);
        parts.push(points_from(a.epi_um, &gap, 1.0));
    }
    let bar = uniform(a.bar_thickness_um, a.step_um / a.bar_cells as f64);
    parts.push(points_from(bottom, &bar, 1.0));
    parts.push(points_from(top, &above, 1.0));
    merge(parts)
}

/// Structured `(x, y)` grid as two triangles per cell, cut along the
/// `(x_lo, y_lo) -> (x_hi, y_hi)` diagonal -- except in `corner_cells`,
/// cut along the other one so that the triangle on the loop's inner vertex
/// touches both faces the current enters and leaves through.
fn tri_mesh(x: &[f64], y: &[f64], corner_cells: &[(usize, usize)]) -> TriMesh {
    let nx1 = x.len();
    let mut nodes = Vec::with_capacity(nx1 * y.len());
    for &yy in y {
        for &xx in x {
            nodes.push([xx, yy]);
        }
    }
    let mut tris = Vec::with_capacity(2 * (nx1 - 1) * (y.len() - 1));
    for j in 0..y.len() - 1 {
        for i in 0..nx1 - 1 {
            let p00 = (i + j * nx1) as u32;
            let p10 = (i + 1 + j * nx1) as u32;
            let p01 = (i + (j + 1) * nx1) as u32;
            let p11 = (i + 1 + (j + 1) * nx1) as u32;
            if corner_cells.contains(&(i, j)) {
                tris.push([p00, p10, p01]);
                tris.push([p10, p11, p01]);
            } else {
                tris.push([p00, p10, p11]);
                tris.push([p00, p11, p01]);
            }
        }
    }
    TriMesh { nodes, tris }
}

pub(super) fn build(args: &Args) -> Domain {
    let x = lateral_axis(
        args.half_um,
        args.bar_width_um,
        args.box_half_um,
        args.step_um,
        args.growth,
        args.max_step_um,
    );
    // The loop and its box have identical lateral axes.
    let y = &x;
    let z = vertical_axis(args);

    // The four loop-corner squares, one cell each. Where the loop's inner
    // vertex is the cell's `(x_lo, y_lo)` or `(x_hi, y_hi)` corner (the
    // north-east and south-west squares) the default diagonal would run
    // through it, so those cells take the other diagonal.
    let (h, w) = (args.half_um, args.bar_width_um);
    let near = |a: f64, b: f64| (a - b).abs() < 1e-6;
    let spans_bar_width = |lo: f64, hi: f64| {
        (near(lo.abs(), h - w) && near(hi.abs(), h)) || (near(lo.abs(), h) && near(hi.abs(), h - w))
    };
    let corner_cells: Vec<(usize, usize)> = (0..x.len() - 1)
        .flat_map(|i| (0..y.len() - 1).map(move |j| (i, j)))
        .filter(|(i, j)| spans_bar_width(x[*i], x[*i + 1]) && spans_bar_width(y[*j], y[*j + 1]))
        .filter(|(i, j)| x[*i] * y[*j] > 0.0)
        .collect();
    assert_eq!(
        corner_cells.len(),
        2,
        "the loop's corner squares must be single grid cells"
    );

    let tri = tri_mesh(&x, y, &corner_cells);
    let ex = extrude_tri_mesh_layers(&tri, &z);
    let n_slabs = ex.n_slabs();

    // PEC: the six box faces. The side walls are the extruded rectangle
    // boundary; the floor and the ceiling are the horizontal edges of the
    // first and the last layer.
    let (x_min, x_max) = (x[0], x[x.len() - 1]);
    let (y_min, y_max) = (y[0], y[y.len() - 1]);
    let side = |p: [f64; 2]| -> Option<usize> {
        [
            (p[0] - x_min).abs() < 1e-9,
            (p[0] - x_max).abs() < 1e-9,
            (p[1] - y_min).abs() < 1e-9,
            (p[1] - y_max).abs() < 1e-9,
        ]
        .into_iter()
        .position(|b| b)
    };
    let pec_2d: Vec<bool> = ex
        .face_edges
        .iter()
        .map(|e| {
            match (
                side(tri.nodes[e[0] as usize]),
                side(tri.nodes[e[1] as usize]),
            ) {
                (Some(s), Some(t)) => s == t,
                _ => false,
            }
        })
        .collect();
    let mut pec_node = vec![false; ex.n_face_nodes];
    for (edge, &p) in ex.face_edges.iter().zip(&pec_2d) {
        if p {
            pec_node[edge[0] as usize] = true;
            pec_node[edge[1] as usize] = true;
        }
    }
    let mask = ex.pec_interior_mask_by(|k| match k {
        ExtrudedEdge::Horizontal { edge, layer } => layer == 0 || layer == n_slabs || pec_2d[edge],
        ExtrudedEdge::Diagonal { edge, .. } => pec_2d[edge],
        ExtrudedEdge::Vertical { node, .. } => pec_node[node],
    });
    let steps = x
        .windows(2)
        .chain(y.windows(2))
        .chain(z.windows(2))
        .map(|w| w[1] - w[0])
        .fold([f64::INFINITY, 0.0_f64], |[lo, hi], s| {
            [lo.min(s), hi.max(s)]
        });
    if env::var_os("SUBSTRATE_EDDY_AXES").is_some() {
        eprintln!("x: {:?}", x);
        eprintln!("z: {:?}", z);
    }

    let stats = GridStats {
        n_nodes: ex.mesh.n_nodes(),
        n_tets: ex.mesh.n_tets(),
        n_edges: mask.len(),
        n_interior: mask.iter().filter(|&&interior| interior).count(),
        n_x: x.len() - 1,
        n_y: y.len() - 1,
        n_z: z.len() - 1,
        min_step_um: steps[0],
        max_step_um: steps[1],
    };
    Domain {
        mesh: ex.mesh,
        interior_mask: mask,
        stats,
    }
}

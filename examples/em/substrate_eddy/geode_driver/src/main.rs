//! klayout-tools reproducibility-seam driver for issue #10060 (Epic #10057
//! phase 3) -- not part of [geode-fem](https://github.com/rjwalters/geode-fem)
//! upstream, and never committed there (the same "separate, already-built
//! checkout" seam as `examples/em/block_coupling/geode_driver/`).
//! `examples/em/substrate_eddy/compare.py` in the klayout-tools repo copies
//! this crate into a geode-fem checkout's `examples/` directory and runs it
//! there.
//!
//! An independent oracle for `klt mom`'s substrate eddy-current correction
//! (`native/mom/src/layered/eddy.rs`): a 3-D edge-element FEM solve of a
//! closed square loop over a conductive wafer, on a structured mesh this
//! driver owns. Nothing of the `klt mom` kernel is reused -- neither its
//! spectral Green's function and Sommerfeld quadrature nor its thin-wire
//! cells; the two share only the geometry, the stack and the excitation.
//!
//! ## Model
//!
//! Four 2 x 2 um bars form a square loop of 100 um outside, `--bar-height-um`
//! above the wafer surface `z = 0`, carrying one amp (clockwise seen from
//! above: +x on the south bar, +y on the east). The loop current is a
//! *volumetric impressed current density* `J`, piecewise constant on the
//! bar tets (geode-fem's `CurrentSource`); the bars are lossless background
//! in the solve, not conductors. That is the same reading `klt mom` gives
//! its correction -- the reaction of a prescribed horizontal current in a
//! lossless layer with the substrate's field -- so the loop impedance is the
//! reaction integral of that current with the field it produces, and a
//! lossless loop has `Im Z = ωL > 0` while an eddy loss makes `Re Z > 0`.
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
//!
//! Below `z = 0` a `--wafer-um` thick layer of `--sigma-s-per-m` carries the
//! eddy currents; the box floor under it is the perfect ground plane (the
//! `ground_plane: true` of `klt mom`'s bottom layer). A lossless epi layer
//! fills `0 .. --epi-um`. Every other box face is PEC too, far enough away
//! that only the loop's *own* image lives there.
//!
//! ## Compared quantity
//!
//! The same mesh is solved at every frequency with the conductivity on and
//! off; `z_on - z_off` is the substrate-induced change, and `z_off` still
//! carries the ground-plane image (it is not zero), exactly as `klt mom`'s
//! `substrate_impedance_*`. The discretisation error of the loop's own near
//! field is common to both solves and cancels in the difference to first
//! order, so the mesh only has to resolve the *eddy* field: fine cells at
//! the bars and at the wafer surface, geometric growth away from both
//! (`--step-um`, `--growth`, `--max-step-um`; `--depth-step-um`,
//! `--depth-growth`, `--depth-max-step-um`).
//!
//! ## Units
//!
//! geode-fem's driven solve runs in natural units (`c = μ0 = ε0 = 1`) on
//! whatever length unit the mesh uses. This driver meshes in micrometres:
//! `ω = 2π f / c[µm/s]`, `σ_nat = σ_SI · Z0 · 1e-6 m`, and an impressed
//! current density numerically equal to its SI value in A/m² -- which, with
//! `I_nat = ∫ J dA` in µm²·A/m², gives the loop impedance in ohms as
//! `Z = Z0 · (b · x) / (jω) / I_nat²`. geode-fem's strong form is
//! `∇×∇×E − ω²εE + jωσE = +jωJ`, the SI one is `= −jωμJ`, so its solution
//! is `-E_phys` and the minus sign of the reaction cancels. The reaction is
//! computed two ways and both are reported: as `xᵀ A x / (jω)` from the
//! operator's own matrix and RHS, and from a raw moment vector
//! `m_i = ∫ N_i · J dV` built here from the Whitney basis and dotted with
//! the solution.

use std::collections::HashMap;
use std::env;
use std::fs;
use std::path::PathBuf;
use std::time::Instant;

use faer::c64;
use geode_core::analytic::waveguide::TriMesh;
use geode_core::assembly::nedelec::tet_centroids;
use geode_core::driven::solve::{
    CurrentSource, DrivenBcs, DrivenMaterials, DrivenOperator, IterativeSettings, SolverMode,
};
use geode_core::mesh::{ExtrudedEdge, TetMesh, extrude_tri_mesh_layers};
use geode_core::testing::{TestBackend, test_device};
use serde::Serialize;

/// Impedance of free space, ohm.
const Z0_OHM: f64 = 376.730_313_668;
/// Speed of light in micrometres per second.
const C_UM_PER_S: f64 = 299_792_458.0e6;

struct Args {
    /// Half of the loop's outside width, um.
    half_um: f64,
    bar_width_um: f64,
    bar_thickness_um: f64,
    /// Height of the bar bottom above the wafer surface, um.
    bar_height_um: f64,
    epi_um: f64,
    epi_eps: f64,
    background_eps: f64,
    wafer_eps: f64,
    wafer_um: f64,
    /// Wafer conductivities to solve, S/m (0 = off).
    sigma_s_per_m: Vec<f64>,
    frequency_hz: Vec<f64>,
    box_half_um: f64,
    box_top_um: f64,
    /// Cell size next to the bar and above it, um.
    step_um: f64,
    /// Cells across each bar's thickness (the width is always one cell).
    bar_cells: usize,
    growth: f64,
    max_step_um: f64,
    /// Cell size at the wafer surface, um.
    depth_step_um: f64,
    depth_growth: f64,
    depth_max_step_um: f64,
    iterative: bool,
    /// Report the mesh and exit without solving.
    mesh_only: bool,
    out: Option<PathBuf>,
}

impl Args {
    fn parse() -> Self {
        let mut a = Args {
            half_um: 50.0,
            bar_width_um: 2.0,
            bar_thickness_um: 2.0,
            bar_height_um: 5.0,
            epi_um: 3.0,
            epi_eps: 3.9,
            background_eps: 3.9,
            wafer_eps: 11.9,
            wafer_um: 750.0,
            sigma_s_per_m: vec![0.0, 1.0e4],
            frequency_hz: vec![1.0e9, 1.0e10],
            box_half_um: 500.0,
            box_top_um: 400.0,
            step_um: 2.0,
            bar_cells: 1,
            growth: 1.5,
            max_step_um: 40.0,
            depth_step_um: 2.0,
            depth_growth: 1.5,
            depth_max_step_um: 60.0,
            iterative: false,
            mesh_only: false,
            out: None,
        };
        let argv: Vec<String> = env::args().collect();
        let mut i = 1;
        while i < argv.len() {
            let flag = argv[i].as_str();
            let mut next = || {
                i += 1;
                argv.get(i)
                    .unwrap_or_else(|| panic!("{flag} needs a value"))
                    .clone()
            };
            let mut f = || {
                next()
                    .parse::<f64>()
                    .unwrap_or_else(|_| panic!("bad {flag}"))
            };
            let list = |s: &str| -> Vec<f64> {
                s.split(',')
                    .map(|p| {
                        p.trim()
                            .parse()
                            .unwrap_or_else(|_| panic!("bad number {p:?}"))
                    })
                    .collect()
            };
            match flag {
                "--half-um" => a.half_um = f(),
                "--bar-width-um" => a.bar_width_um = f(),
                "--bar-thickness-um" => a.bar_thickness_um = f(),
                "--bar-height-um" => a.bar_height_um = f(),
                "--epi-um" => a.epi_um = f(),
                "--epi-eps" => a.epi_eps = f(),
                "--background-eps" => a.background_eps = f(),
                "--wafer-eps" => a.wafer_eps = f(),
                "--wafer-um" => a.wafer_um = f(),
                "--sigma-s-per-m" => a.sigma_s_per_m = list(&next()),
                "--frequency-hz" => a.frequency_hz = list(&next()),
                "--box-half-um" => a.box_half_um = f(),
                "--box-top-um" => a.box_top_um = f(),
                "--step-um" => a.step_um = f(),
                "--bar-cells" => a.bar_cells = next().parse().unwrap(),
                "--growth" => a.growth = f(),
                "--max-step-um" => a.max_step_um = f(),
                "--depth-step-um" => a.depth_step_um = f(),
                "--depth-growth" => a.depth_growth = f(),
                "--depth-max-step-um" => a.depth_max_step_um = f(),
                "--iterative" => a.iterative = true,
                "--mesh-only" => a.mesh_only = true,
                "--out" => a.out = Some(PathBuf::from(next())),
                other => panic!("unknown flag {other}"),
            }
            i += 1;
        }
        assert!(
            a.growth > 1.0 && a.depth_growth > 1.0,
            "growth ratios must exceed 1"
        );
        assert!(a.bar_cells >= 1, "--bar-cells must be at least 1");
        assert!(
            a.box_half_um > a.half_um && a.box_top_um > a.bar_height_um + a.bar_thickness_um,
            "the box must contain the loop"
        );
        assert!(
            a.epi_um <= a.bar_height_um && a.bar_width_um <= a.half_um,
            "the epi layer must end below the bars and the bars must fit the loop"
        );
        a
    }
}

#[derive(Serialize)]
struct Output {
    params: Params,
    mesh: MeshStats,
    solves: Vec<SigmaSolve>,
}

#[derive(Serialize)]
struct Params {
    half_um: f64,
    bar_width_um: f64,
    bar_thickness_um: f64,
    bar_height_um: f64,
    epi_um: f64,
    epi_eps: f64,
    background_eps: f64,
    wafer_eps: f64,
    wafer_um: f64,
    box_half_um: f64,
    box_top_um: f64,
    step_um: f64,
    bar_cells: usize,
    growth: f64,
    max_step_um: f64,
    depth_step_um: f64,
    depth_growth: f64,
    depth_max_step_um: f64,
    iterative: bool,
    z0_ohm: f64,
}

#[derive(Serialize)]
struct MeshStats {
    n_nodes: usize,
    n_tets: usize,
    n_edges: usize,
    n_interior: usize,
    n_x: usize,
    n_y: usize,
    n_z: usize,
    /// Smallest and largest cell edge, um.
    min_step_um: f64,
    max_step_um: f64,
    /// Tets carrying the loop current and their total volume, um^3.
    n_source_tets: usize,
    source_volume_um3: f64,
}

#[derive(Serialize)]
struct SigmaSolve {
    sigma_s_per_m: f64,
    /// The same conductivity in geode-fem's natural units (`σ · Z0 · 1 µm`).
    sigma_nat: f64,
    points: Vec<Point>,
}

#[derive(Serialize)]
struct Point {
    frequency_hz: f64,
    /// Loop impedance `[re, im]` in ohm: `Z0 · xᵀ A x / (jω)` for the unit
    /// loop current.
    z_loop_ohm: [f64; 2],
    /// The same from the Whitney moment vector `Z0 · m · x` (cross-check).
    z_loop_moments_ohm: [f64; 2],
    /// Relative residual `‖A x − b‖ / ‖b‖`.
    residual_rel: f64,
    /// COCG iterations (`0` on the direct path).
    iterations: usize,
    /// Wall time of the solve, seconds.
    seconds: f64,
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

fn main() {
    let args = Args::parse();
    let t0 = Instant::now();

    let x = lateral_axis(
        args.half_um,
        args.bar_width_um,
        args.box_half_um,
        args.step_um,
        args.growth,
        args.max_step_um,
    );
    let y = lateral_axis(
        args.half_um,
        args.bar_width_um,
        args.box_half_um,
        args.step_um,
        args.growth,
        args.max_step_um,
    );
    let z = vertical_axis(&args);
    let (n_x, n_y, n_z) = (x.len() - 1, y.len() - 1, z.len() - 1);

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

    let tri = tri_mesh(&x, &y, &corner_cells);
    let ex = extrude_tri_mesh_layers(&tri, &z);
    let mesh: &TetMesh = &ex.mesh;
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
    let n_interior = mask.iter().filter(|m| **m).count();

    // Materials from the tet centroid's layer; the impressed current from
    // the bar footprint. Grid planes sit on every interface and bar face,
    // so each tet is wholly on one side.
    let centroids = tet_centroids(mesh);
    let layer_eps = |c: [f64; 3]| {
        if c[2] < 0.0 {
            args.wafer_eps
        } else if c[2] < args.epi_um {
            args.epi_eps
        } else {
            args.background_eps
        }
    };
    let eps: Vec<c64> = centroids
        .iter()
        .map(|c| c64::new(layer_eps(*c), 0.0))
        .collect();
    let (bar_bottom, bar_top) = (
        args.bar_height_um,
        args.bar_height_um + args.bar_thickness_um,
    );
    let j0 = 1.0 / (args.bar_width_um * args.bar_thickness_um);
    let bars = bars(&args);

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
    let source_tets: Vec<usize> = (0..mesh.n_tets())
        .filter(|&t| current(centroids[t]).is_some())
        .collect();
    assert!(!source_tets.is_empty(), "no tet carries the loop current");
    let source_volume: f64 = source_tets
        .iter()
        .map(|&t| tet_volume(&mesh.nodes, &mesh.tets[t]))
        .sum();
    let mut j_tet = vec![[c64::new(0.0, 0.0); 3]; mesh.n_tets()];
    for &t in &source_tets {
        let d = current(centroids[t]).unwrap();
        j_tet[t] = [
            c64::new(d[0] * j0, 0.0),
            c64::new(d[1] * j0, 0.0),
            c64::new(0.0, 0.0),
        ];
    }
    let source = CurrentSource { j_tet };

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
    for &t in &source_tets {
        let tet = mesh.tets[t];
        let j = &source.j_tet[t];
        let grad = barycentric_gradients(&mesh.nodes, &tet);
        let volume = tet_volume(&mesh.nodes, &tet);
        for [a, b] in TET_EDGES {
            let (lo, hi) = if tet[a] < tet[b] { (a, b) } else { (b, a) };
            let i = edge_index[&(tet[lo], tet[hi])];
            let dot = (grad[hi][0] - grad[lo][0]) * j[0].re
                + (grad[hi][1] - grad[lo][1]) * j[1].re
                + (grad[hi][2] - grad[lo][2]) * j[2].re;
            moments[i] += c64::new(volume / 4.0 * dot, 0.0);
        }
    }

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
    eprintln!(
        "mesh: {} nodes, {} tets, {} edges ({} interior), {} x {} x {} cells, \
         steps {:.3}..{:.1} um, {} source tets; built in {:.1}s",
        mesh.n_nodes(),
        mesh.n_tets(),
        edges.len(),
        n_interior,
        n_x,
        n_y,
        n_z,
        steps[0],
        steps[1],
        source_tets.len(),
        t0.elapsed().as_secs_f64()
    );

    if args.mesh_only {
        println!(
            "{{\"n_nodes\":{},\"n_tets\":{},\"n_edges\":{},\"n_interior\":{},\"n_x\":{},\"n_y\":{},\"n_z\":{},\"min_step_um\":{},\"max_step_um\":{}}}",
            mesh.n_nodes(),
            mesh.n_tets(),
            edges.len(),
            n_interior,
            n_x,
            n_y,
            n_z,
            steps[0],
            steps[1]
        );
        return;
    }
    let bcs = DrivenBcs {
        pec_interior_mask: &mask,
    };
    let device = test_device();
    let mut solves = Vec::new();
    for &sigma in &args.sigma_s_per_m {
        let sigma_nat = sigma * Z0_OHM * 1e-6;
        let sigma_tet: Vec<f64> = centroids
            .iter()
            .map(|c| if c[2] < 0.0 { sigma_nat } else { 0.0 })
            .collect();
        let t1 = Instant::now();
        let op = DrivenOperator::assemble::<TestBackend>(
            mesh,
            DrivenMaterials::Scalar(&eps),
            Some(&sigma_tet),
            &bcs,
            &[],
            &[],
            &source,
            &device,
        )
        .expect("driven assembly failed");
        eprintln!(
            "sigma {:.3e} S/m (natural {:.6}): assembled in {:.1}s, {} interior dofs",
            sigma,
            sigma_nat,
            t1.elapsed().as_secs_f64(),
            op.n_interior()
        );

        let mut points = Vec::new();
        for &f in &args.frequency_hz {
            let omega = std::f64::consts::TAU * f / C_UM_PER_S;
            let t2 = Instant::now();
            let (sol, iterations) = if args.iterative {
                let settings = IterativeSettings::new(1e-10, 5000);
                let solver = op
                    .prepare_at::<TestBackend>(omega, SolverMode::Iterative(settings), &device)
                    .expect("iterative prepare failed");
                let (sol, report) = solver.solve().expect("iterative solve failed");
                (sol, report.iters)
            } else {
                (op.solve_at(omega).expect("direct solve failed"), 0)
            };
            let seconds = t2.elapsed().as_secs_f64();

            // Interior system `A(ω) x = b` with `b = jω m`: the reaction
            // is `xᵀ A x / (jω)`, here from the operator's own matrix.
            let mut x_int = vec![c64::new(0.0, 0.0); op.n_interior()];
            for (d, &v) in sol.e_edges.iter().enumerate() {
                if let Some(i) = op.interior_index(d) {
                    x_int[i] = v;
                }
            }
            let a = op.matrix_at(omega).expect("matrix_at failed");
            let mut ax = vec![c64::new(0.0, 0.0); x_int.len()];
            for t in a.triplet_iter() {
                ax[t.row] += *t.val * x_int[t.col];
            }
            let energy: c64 = x_int.iter().zip(&ax).map(|(v, w)| *v * *w).sum();
            let z = Z0_OHM * energy / (c64::new(0.0, 1.0) * omega);
            let zm = Z0_OHM
                * moments
                    .iter()
                    .zip(&sol.e_edges)
                    .map(|(m, v)| *m * *v)
                    .sum::<c64>();
            eprintln!(
                "  f = {:.3e} Hz: Z_loop = {:.6} {:+.6}j ohm (moments {:.6} {:+.6}j), \
                 residual {:.1e}, {} iters, {:.1}s",
                f, z.re, z.im, zm.re, zm.im, sol.residual_rel, iterations, seconds
            );
            points.push(Point {
                frequency_hz: f,
                z_loop_ohm: [z.re, z.im],
                z_loop_moments_ohm: [zm.re, zm.im],
                residual_rel: sol.residual_rel,
                iterations,
                seconds,
            });
        }
        solves.push(SigmaSolve {
            sigma_s_per_m: sigma,
            sigma_nat,
            points,
        });
    }

    let out = Output {
        params: Params {
            half_um: args.half_um,
            bar_width_um: args.bar_width_um,
            bar_thickness_um: args.bar_thickness_um,
            bar_height_um: args.bar_height_um,
            epi_um: args.epi_um,
            epi_eps: args.epi_eps,
            background_eps: args.background_eps,
            wafer_eps: args.wafer_eps,
            wafer_um: args.wafer_um,
            box_half_um: args.box_half_um,
            box_top_um: args.box_top_um,
            step_um: args.step_um,
            bar_cells: args.bar_cells,
            growth: args.growth,
            max_step_um: args.max_step_um,
            depth_step_um: args.depth_step_um,
            depth_growth: args.depth_growth,
            depth_max_step_um: args.depth_max_step_um,
            iterative: args.iterative,
            z0_ohm: Z0_OHM,
        },
        mesh: MeshStats {
            n_nodes: mesh.n_nodes(),
            n_tets: mesh.n_tets(),
            n_edges: edges.len(),
            n_interior,
            n_x,
            n_y,
            n_z,
            min_step_um: steps[0],
            max_step_um: steps[1],
            n_source_tets: source_tets.len(),
            source_volume_um3: source_volume,
        },
        solves,
    };
    let json = serde_json::to_string_pretty(&out).unwrap();
    match &args.out {
        Some(path) => {
            fs::write(path, json).unwrap();
            eprintln!("wrote {}", path.display());
        }
        None => println!("{json}"),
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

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
//! above the wafer surface `z = 0`, carrying one amp (counterclockwise seen from
//! above: +x on the south bar, +y on the east). The loop current is a
//! *volumetric impressed current density* `J`, piecewise constant on the
//! bar tets (geode-fem's `CurrentSource`); the bars are lossless background
//! in the solve, not conductors. That is the same reading `klt mom` gives
//! its correction -- the reaction of a prescribed horizontal current in a
//! lossless layer with the substrate's field -- so the loop impedance is the
//! reaction integral of that current with the field it produces, and a
//! lossless loop has `Im Z = ωL > 0` while an eddy loss makes `Re Z > 0`.
//!
//! The [source] module describes how the current turns each corner.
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
//! The [solve] module gives the unit conversions and reaction integrals.

mod mesh;
mod solve;
mod source;

use std::env;
use std::fs;
use std::path::PathBuf;
use std::time::Instant;

use geode_core::assembly::nedelec::tet_centroids;
use serde::Serialize;

#[derive(Serialize)]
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
    #[serde(skip)]
    sigma_s_per_m: Vec<f64>,
    #[serde(skip)]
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
    #[serde(skip)]
    mesh_only: bool,
    #[serde(skip)]
    out: Option<PathBuf>,
}

impl Default for Args {
    fn default() -> Self {
        Self {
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
        }
    }
}

impl Args {
    fn parse() -> Self {
        let mut a = Self::default();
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
struct Output<'a> {
    params: Params<'a>,
    mesh: MeshStats,
    solves: Vec<solve::SigmaSolve>,
}

#[derive(Serialize)]
struct Params<'a> {
    #[serde(flatten)]
    args: &'a Args,
    z0_ohm: f64,
}

#[derive(Serialize)]
struct MeshStats {
    #[serde(flatten)]
    grid: mesh::GridStats,
    n_source_tets: usize,
    source_volume_um3: f64,
}

fn main() {
    let args = Args::parse();
    let t0 = Instant::now();
    let domain = mesh::build(&args);
    let centroids = tet_centroids(&domain.mesh);
    let source = source::build(&args, &domain.mesh, &centroids);
    let grid = &domain.stats;
    eprintln!(
        "mesh: {} nodes, {} tets, {} edges ({} interior), {} x {} x {} cells, \
         steps {:.3}..{:.1} um, {} source tets; built in {:.1}s",
        grid.n_nodes,
        grid.n_tets,
        grid.n_edges,
        grid.n_interior,
        grid.n_x,
        grid.n_y,
        grid.n_z,
        grid.min_step_um,
        grid.max_step_um,
        source.n_tets,
        t0.elapsed().as_secs_f64()
    );

    if args.mesh_only {
        println!("{}", serde_json::to_string(grid).unwrap());
        return;
    }
    let solves = solve::sweep(&args, &domain, &centroids, &source);
    let out = Output {
        params: Params {
            args: &args,
            z0_ohm: solve::Z0_OHM,
        },
        mesh: MeshStats {
            grid: domain.stats,
            n_source_tets: source.n_tets,
            source_volume_um3: source.volume_um3,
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

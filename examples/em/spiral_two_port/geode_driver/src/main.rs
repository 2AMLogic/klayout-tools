//! klayout-tools reproducibility-seam driver for issue #10061 (Epic #10057
//! phase 4) -- not part of [geode-fem](https://github.com/rjwalters/geode-fem)
//! upstream, and never committed there (the same seam as
//! `examples/em/substrate_eddy/geode_driver/`).
//! `examples/em/spiral_two_port/compare.py` in the klayout-tools repo copies
//! this crate into a temporary geode-fem clone's `examples/` directory.
//!
//! An independent oracle for `klt mom`'s two-port winding result: a driven
//! 3-D edge-element (Nedelec) solve of the whole spiral. Nothing of the
//! `klt mom` model is reused -- no thin-wire cells, no spectral Green's
//! function, no lumped pi network. The FEM meshes the winding, the gap to
//! its reference conductor and the substrate, so the distributed
//! capacitance, the retardation and the substrate currents all come out of
//! one field solve.
//!
//! The mesh, its materials and its boundary faces come from `fem_mesh.py`
//! (gmsh); this binary only assembles and solves:
//!
//! - the winding is a cavity in the mesh whose walls carry a surface
//!   impedance (`--surface-resistance-ohm`, frequency independent);
//! - port 1 is geode-fem's uniform lumped port; its input impedance
//!   `Z = V / I` is the quantity compared;
//! - `pec_faces` (the box walls, the grounded port-2 sheet and any ground
//!   strap) have their edges eliminated.
//!
//! The operator is assembled once. `--export` writes the interior system for
//! the caller's sparse solver (`fem_solve.py`), which the frequency sweep
//! uses because faer's sparse LU costs tens of seconds per frequency on these
//! meshes. Frequencies, in Hz, read one per line from stdin are solved by
//! geode-fem's own direct path and answered with one JSON line each on stdout,
//! which checks that export and that solver.

use std::env;
use std::fs;
use std::io::{BufRead, BufWriter, Write};
use std::time::Instant;

use faer::c64;
use geode_core::driven::ports::{LumpedPort, assemble_port_flux};
use geode_core::driven::solve::{
    CurrentSource, DrivenBcs, DrivenMaterials, DrivenOperator, SurfaceImpedanceBc,
    SurfaceImpedanceModel,
};
use geode_core::mesh::TetMesh;
use geode_core::testing::{TestBackend, test_device};
use serde::{Deserialize, Serialize};

/// Impedance of free space, ohm.
const Z0_OHM: f64 = 376.730_313_668;
/// Speed of light in micrometres per second.
const C_UM_PER_S: f64 = 299_792_458.0e6;

/// The mesh file written by `fem_mesh.py` (lengths in micrometres).
#[derive(Deserialize)]
struct MeshFile {
    nodes: Vec<[f64; 3]>,
    tets: Vec<[u32; 4]>,
    /// Relative permittivity per tet.
    eps_r: Vec<f64>,
    /// Conductivity per tet, S/m.
    sigma_s_per_m: Vec<f64>,
    /// Walls of the winding cavity (surface impedance).
    conductor_faces: Vec<[u32; 3]>,
    /// The port-1 sheet.
    port_faces: Vec<[u32; 3]>,
    /// Perfect conductors.
    pec_faces: Vec<[u32; 3]>,
    /// Extent of the port sheet across the current, um.
    port_width_um: f64,
    /// Extent of the port sheet along the gap (the `z` direction), um.
    port_length_um: f64,
}

#[derive(Serialize)]
struct Ready {
    n_nodes: usize,
    n_tets: usize,
    n_edges: usize,
    n_interior: usize,
    assemble_seconds: f64,
}

#[derive(Serialize)]
struct Point {
    frequency_hz: f64,
    z_ohm: [f64; 2],
    residual_rel: f64,
    seconds: f64,
}

fn flag(argv: &[String], name: &str) -> String {
    let at = argv
        .iter()
        .position(|a| a == name)
        .unwrap_or_else(|| panic!("missing {name}"));
    argv.get(at + 1)
        .unwrap_or_else(|| panic!("{name} needs a value"))
        .clone()
}

/// The two frequencies, Hz, `export` evaluates `A(omega)` at. The operator
/// is `K - omega^2 M + j omega D` with real symmetric `K`, `M` and `D`
/// (lossless permittivity, real conductivity and surface resistance), so two
/// evaluations determine all three.
const EXPORT_HZ: [f64; 2] = [2.0e10, 1.0e11];

/// Write the interior system for an external linear solver, little-endian:
/// `n`, `nnz` (u64); `rows`, `cols` (u32 x nnz); for each of `EXPORT_HZ` the
/// natural `omega` (f64) and the values `[re, im]` (f64 x 2 nnz); then the
/// port flux functional `f` (f64 x n). With unit incident voltage the right
/// side is `2 j omega f / (R w)` and the port voltage `f . x / w`.
fn export(path: &str, op: &DrivenOperator, flux: &[f64]) {
    let mut out = BufWriter::new(fs::File::create(path).expect("cannot create the export"));
    let mut pattern: Option<Vec<(u32, u32)>> = None;
    for frequency_hz in EXPORT_HZ {
        let omega = std::f64::consts::TAU * frequency_hz / C_UM_PER_S;
        let a = op.matrix_at(omega).expect("matrix_at failed");
        let entries: Vec<(u32, u32)> = a
            .triplet_iter()
            .map(|t| (t.row as u32, t.col as u32))
            .collect();
        match &pattern {
            None => {
                out.write_all(&(op.n_interior() as u64).to_le_bytes())
                    .unwrap();
                out.write_all(&(entries.len() as u64).to_le_bytes())
                    .unwrap();
                for &(row, _) in &entries {
                    out.write_all(&row.to_le_bytes()).unwrap();
                }
                for &(_, col) in &entries {
                    out.write_all(&col.to_le_bytes()).unwrap();
                }
                pattern = Some(entries);
            }
            Some(first) => assert!(*first == entries, "the sparsity pattern changed"),
        }
        out.write_all(&omega.to_le_bytes()).unwrap();
        for t in a.triplet_iter() {
            out.write_all(&t.val.re.to_le_bytes()).unwrap();
            out.write_all(&t.val.im.to_le_bytes()).unwrap();
        }
    }
    for value in flux {
        out.write_all(&value.to_le_bytes()).unwrap();
    }
    out.flush().unwrap();
}

fn main() {
    let argv: Vec<String> = env::args().skip(1).collect();
    let path = flag(&argv, "--mesh");
    let number = |name: &str| -> f64 {
        let value: f64 = flag(&argv, name)
            .parse()
            .unwrap_or_else(|_| panic!("bad {name}"));
        assert!(
            value.is_finite() && value > 0.0,
            "{name} must be finite and positive"
        );
        value
    };
    let surface_resistance_ohm = number("--surface-resistance-ohm");
    let port_resistance_ohm = number("--port-resistance-ohm");

    let file: MeshFile =
        serde_json::from_str(&fs::read_to_string(&path).expect("cannot read the mesh"))
            .expect("bad mesh file");
    assert_eq!(file.eps_r.len(), file.tets.len(), "one eps_r per tet");
    assert_eq!(
        file.sigma_s_per_m.len(),
        file.tets.len(),
        "one conductivity per tet"
    );
    let mesh = TetMesh {
        nodes: file.nodes,
        tets: file.tets,
        ..TetMesh::default()
    };

    let t0 = Instant::now();
    let edges = mesh.edges();
    let mut pec = std::collections::HashSet::new();
    for face in &file.pec_faces {
        for (a, b) in [(0, 1), (0, 2), (1, 2)] {
            let (p, q) = (face[a], face[b]);
            pec.insert([p.min(q), p.max(q)]);
        }
    }
    let interior: Vec<bool> = edges
        .iter()
        .map(|&[p, q]| !pec.contains(&[p.min(q), p.max(q)]))
        .collect();

    let eps: Vec<c64> = file.eps_r.iter().map(|&e| c64::new(e, 0.0)).collect();
    // Natural units (c = mu0 = eps0 = 1) on a micrometre mesh.
    let sigma: Vec<f64> = file
        .sigma_s_per_m
        .iter()
        .map(|s| s * Z0_OHM * 1e-6)
        .collect();
    let port = LumpedPort {
        faces: &file.port_faces,
        e_hat: [0.0, 0.0, 1.0],
        resistance: port_resistance_ohm / Z0_OHM,
        width: file.port_width_um,
        length: file.port_length_um,
        v_inc: c64::new(1.0, 0.0),
    };
    let walls = SurfaceImpedanceBc {
        triangles: &file.conductor_faces,
        model: SurfaceImpedanceModel::Fixed(c64::new(surface_resistance_ohm / Z0_OHM, 0.0)),
    };
    let source = CurrentSource::from_centroids(&mesh, |_| [c64::new(0.0, 0.0); 3]);
    let device = test_device();
    let op = DrivenOperator::assemble::<TestBackend>(
        &mesh,
        DrivenMaterials::Scalar(&eps),
        Some(&sigma),
        &DrivenBcs {
            pec_interior_mask: &interior,
        },
        &[port],
        &[walls],
        &source,
        &device,
    )
    .expect("driven assembly failed");

    if argv.iter().any(|a| a == "--export") {
        let flux = assemble_port_flux(&mesh, &file.port_faces, [0.0, 0.0, 1.0], &edges);
        let mut interior_flux = vec![0.0_f64; op.n_interior()];
        for (dof, &value) in flux.iter().enumerate() {
            if let Some(i) = op.interior_index(dof) {
                interior_flux[i] = value;
            }
        }
        export(&flag(&argv, "--export"), &op, &interior_flux);
    }

    let stdout = std::io::stdout();
    let mut out = stdout.lock();
    let ready = Ready {
        n_nodes: mesh.n_nodes(),
        n_tets: mesh.n_tets(),
        n_edges: edges.len(),
        n_interior: op.n_interior(),
        assemble_seconds: t0.elapsed().as_secs_f64(),
    };
    writeln!(out, "{}", serde_json::to_string(&ready).unwrap()).unwrap();
    out.flush().unwrap();

    for line in std::io::stdin().lock().lines() {
        let line = line.expect("cannot read a frequency");
        if line.trim().is_empty() {
            continue;
        }
        let frequency_hz: f64 = line.trim().parse().expect("bad frequency");
        assert!(
            frequency_hz.is_finite() && frequency_hz > 0.0,
            "frequencies must be finite and positive"
        );
        let omega = std::f64::consts::TAU * frequency_hz / C_UM_PER_S;
        let t1 = Instant::now();
        let solution = op.solve_at(omega).expect("direct solve failed");
        let v = op.port_voltage(0, &solution.e_edges);
        let z = v / op.port_current(0, v) * Z0_OHM;
        let point = Point {
            frequency_hz,
            z_ohm: [z.re, z.im],
            residual_rel: solution.residual_rel,
            seconds: t1.elapsed().as_secs_f64(),
        };
        writeln!(out, "{}", serde_json::to_string(&point).unwrap()).unwrap();
        out.flush().unwrap();
    }
}

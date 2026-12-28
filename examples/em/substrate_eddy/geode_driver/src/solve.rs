//! Conductivity sweep and loop impedance from the field reaction.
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

use std::time::Instant;

use faer::c64;
use geode_core::driven::solve::{
    DrivenBcs, DrivenMaterials, DrivenOperator, IterativeSettings, SolverMode,
};
use geode_core::testing::{TestBackend, test_device};
use serde::Serialize;

use crate::{Args, mesh::Domain, source::LoopSource};

/// Impedance of free space, ohm.
pub(super) const Z0_OHM: f64 = 376.730_313_668;
/// Speed of light in micrometres per second.
const C_UM_PER_S: f64 = 299_792_458.0e6;

#[derive(Serialize)]
pub(super) struct SigmaSolve {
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

pub(super) fn sweep(
    args: &Args,
    domain: &Domain,
    centroids: &[[f64; 3]],
    source: &LoopSource,
) -> Vec<SigmaSolve> {
    // Grid planes sit on every material interface, so each tet is wholly in one layer.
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
    let bcs = DrivenBcs {
        pec_interior_mask: &domain.interior_mask,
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
            &domain.mesh,
            DrivenMaterials::Scalar(&eps),
            Some(&sigma_tet),
            &bcs,
            &[],
            &[],
            &source.current,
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
                * source
                    .moments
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
    solves
}

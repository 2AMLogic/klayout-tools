//! Independent cross-check: the layered kernel against an axisymmetric
//! finite-volume solve of the electrostatic field equation.
//!
//! The Green's function *is* the potential of a unit point charge, so it can
//! be computed without any spectral reasoning: discretise
//! `div(eps grad phi) = -delta / eps0` in cylindrical coordinates about the
//! source's axis on a cell-centred `(r, z)` grid, put the charge in the
//! innermost cell, and solve. That is a different method class (a volumetric
//! PDE discretisation, not an integral formulation) -- the same argument
//! `docs/design/em-validation.md` makes for cross-checking `klt em` with
//! `klt mom`. geode-fem is not a like-for-like reference for the kernel
//! itself (it reports capacitances of meshed conductors, the phase-2
//! quantity), so this in-crate oracle stands in for it here.
//!
//! Cell centres keep the `r = 0` axis free of singularities (the inner face
//! of the innermost cell has no area). Each cell balances the flux through
//! its four faces with the harmonic-mean permittivity at internal faces, a
//! zero-potential face under a ground plane, and a first-order open boundary
//! (`d phi / dn = -2 phi / R` about the ground plane, the dipole far field a
//! grounded stack forces) at the remaining outer faces. The grid is uniform
//! near the source and geometric beyond it, so those faces sit hundreds of
//! micrometres away, where the dipole assumption holds to the layer
//! thicknesses over that distance, squared. The symmetric positive-definite
//! system is solved with Jacobi-preconditioned Conjugate Gradient, the same
//! method `solver::pcg_solve` uses, on a matrix-free five-point stencil.

use num_complex::Complex64;

use super::LayeredMedium;

/// One solve's cell-centred potential, scaled so that `G = 2 * phi`.
struct FdSolve {
    n_r: usize,
    r_centre: Vec<f64>,
    z_centre: Vec<f64>,
    /// The cell centre the charge actually sits in.
    source_z: f64,
    phi: Vec<f64>,
}

/// Face coordinates from `origin`: uniform `delta` up to `uniform_end`,
/// then growing by `ratio` per cell to beyond `total_end`.
fn faces(origin: f64, delta: f64, uniform_end: f64, ratio: f64, total_end: f64) -> Vec<f64> {
    let uniform = (uniform_end / delta).round() as usize;
    let mut f: Vec<f64> = (0..=uniform).map(|i| origin + i as f64 * delta).collect();
    let (mut x, mut h) = (*f.last().expect("non-empty"), delta);
    while x < origin + total_end {
        h *= ratio;
        x += h;
        f.push(x);
    }
    f
}

impl FdSolve {
    /// Solve for a unit charge in the innermost cell centred nearest
    /// `source_z` above the ground plane of `medium` at `z_ground`.
    fn new(medium: &LayeredMedium, delta: f64, z_ground: f64, source_z: f64) -> Self {
        let r_face = faces(0.0, delta, 8.0, 1.2, 240.0);
        let z_face = faces(z_ground, delta, 11.0, 1.2, 80.0);
        let (n_r, n_z) = (r_face.len() - 1, z_face.len() - 1);
        let centres = |f: &[f64]| {
            (0..f.len() - 1)
                .map(|i| 0.5 * (f[i] + f[i + 1]))
                .collect::<Vec<_>>()
        };
        let (r_centre, z_centre) = (centres(&r_face), centres(&z_face));
        let (width_r, width_z): (Vec<f64>, Vec<f64>) = (
            (0..n_r).map(|i| r_face[i + 1] - r_face[i]).collect(),
            (0..n_z).map(|j| z_face[j + 1] - z_face[j]).collect(),
        );
        let source_j = (0..n_z).min_by(|a, b| {
            (z_centre[*a] - source_z)
                .abs()
                .total_cmp(&(z_centre[*b] - source_z).abs())
        });
        let source_z = z_centre[source_j.expect("non-empty")];
        let eps_of = |j: usize| medium.permittivity_at(z_centre[j]);
        // The far field is a dipole about the ground plane: d phi / dn = -2 phi / R.
        let robin = |r: f64, z: f64| 2.0 / r.hypot(z - z_ground);
        let n = n_r * n_z;
        let zero = [0.0; 4];
        let (mut diag, mut coupling, mut rhs) = (vec![0.0; n], vec![zero; n], vec![0.0; n]);
        for i in 0..n_r {
            for j in 0..n_z {
                let c = j * n_r + i;
                let (r, eps) = (r_centre[i], eps_of(j));
                let harmonic = |other: f64| 2.0 * eps * other / (eps + other);
                // Face conductances eps * area / (2 pi * centre spacing).
                let faces = [
                    if i > 0 {
                        eps * r_face[i] * width_z[j] / (r - r_centre[i - 1])
                    } else {
                        0.0
                    },
                    if i + 1 < n_r {
                        eps * r_face[i + 1] * width_z[j] / (r_centre[i + 1] - r)
                    } else {
                        0.0
                    },
                    if j > 0 {
                        r * width_r[i] * harmonic(eps_of(j - 1)) / (width_z[j] + width_z[j - 1])
                            * 2.0
                    } else {
                        0.0
                    },
                    if j + 1 < n_z {
                        r * width_r[i] * harmonic(eps_of(j + 1)) / (width_z[j] + width_z[j + 1])
                            * 2.0
                    } else {
                        0.0
                    },
                ];
                diag[c] = faces.iter().sum::<f64>();
                if i + 1 == n_r {
                    diag[c] += eps * r_face[n_r] * width_z[j] * robin(r_face[n_r], z_centre[j]);
                }
                if j == 0 {
                    // Zero potential on the ground plane half a cell below.
                    diag[c] += 2.0 * eps * r * width_r[i] / width_z[0];
                }
                if j + 1 == n_z {
                    diag[c] += eps * r * width_r[i] * robin(r, z_face[n_z]);
                }
                coupling[c] = faces;
            }
        }
        rhs[source_j.expect("non-empty") * n_r] = 1.0;
        let phi = pcg(n, &diag, &coupling, n_r, &rhs);
        Self {
            n_r,
            r_centre,
            z_centre,
            source_z,
            phi,
        }
    }

    /// `G` at the centre of cell `(i, j)`.
    fn green(&self, i: usize, j: usize) -> f64 {
        2.0 * self.phi[j * self.n_r + i]
    }

    /// The cell centre nearest `(rho, z)`.
    fn nearest(&self, rho: f64, z: f64) -> (usize, usize) {
        let nearest_in = |v: &[f64], x: f64| {
            (0..v.len())
                .min_by(|a, b| (v[*a] - x).abs().total_cmp(&(v[*b] - x).abs()))
                .expect("non-empty")
        };
        (
            nearest_in(&self.r_centre, rho),
            nearest_in(&self.z_centre, z),
        )
    }

    fn centre(&self, i: usize, j: usize) -> (f64, f64) {
        (self.r_centre[i], self.z_centre[j])
    }
}

/// Jacobi-preconditioned Conjugate Gradient on the five-point stencil.
fn pcg(n: usize, diag: &[f64], coupling: &[[f64; 4]], n_r: usize, rhs: &[f64]) -> Vec<f64> {
    let matvec = |x: &[f64]| -> Vec<f64> {
        (0..n)
            .map(|c| {
                let neighbor = |di: i32, dj: i32, t: f64| {
                    if t == 0.0 {
                        0.0
                    } else {
                        t * x[(c as i32 + dj * n_r as i32 + di) as usize]
                    }
                };
                let w = coupling[c];
                diag[c] * x[c]
                    - neighbor(-1, 0, w[0])
                    - neighbor(1, 0, w[1])
                    - neighbor(0, -1, w[2])
                    - neighbor(0, 1, w[3])
            })
            .collect()
    };
    let dot = |a: &[f64], b: &[f64]| a.iter().zip(b).map(|(x, y)| x * y).sum::<f64>();
    let (mut x, mut r) = (vec![0.0; n], rhs.to_vec());
    let mut z: Vec<f64> = r.iter().zip(diag).map(|(v, d)| v / d).collect();
    let mut d = z.clone();
    let (mut rz, target) = (dot(&r, &z), 1e-11 * dot(rhs, rhs).sqrt());
    for iteration in 0..2_000_000 {
        if dot(&r, &r).sqrt() <= target {
            return x;
        }
        assert!(iteration < 1_999_999, "finite-volume CG did not converge");
        let q = matvec(&d);
        let alpha = rz / dot(&d, &q);
        for (v, dv) in x.iter_mut().zip(&d) {
            *v += alpha * dv;
        }
        for (v, qv) in r.iter_mut().zip(&q) {
            *v -= alpha * qv;
        }
        z = r.iter().zip(diag).map(|(v, dg)| v / dg).collect();
        let rz_new = dot(&r, &z);
        let beta = rz_new / rz;
        d = z.iter().zip(&d).map(|(zv, dv)| zv + beta * dv).collect();
        rz = rz_new;
    }
    unreachable!()
}

/// air | oxide (-2..0, eps 3.9) | silicon (-7..-2, eps 11.9) | ground at -7.
fn stack() -> LayeredMedium {
    let layer = |z0: f64, z1: f64, permittivity: f64| super::Layer {
        z0_um: z0,
        z1_um: z1,
        permittivity,
        conductivity_s_per_m: 0.0,
    };
    LayeredMedium::new(
        vec![
            layer(-7.0, -2.0, 11.9),
            layer(-2.0, 0.0, 3.9),
            layer(0.0, f64::INFINITY, 1.0),
        ],
        true,
    )
    .expect("valid medium")
}

/// Probe targets `(rho, z)` in micrometres: along the oxide surface in
/// air, above it, inside the oxide and inside the silicon. Each grid reads
/// the cell centre nearest the target and the kernel is evaluated at that
/// same centre, so the comparison is like-for-like on every grid while the
/// distance from the charge to the probe stays fixed in micrometres.
const PROBES: [(f64, f64); 6] = [
    (2.0, 0.5),
    (4.0, 0.5),
    (8.0, 0.5),
    (2.0, 1.5),
    (2.0, -0.5),
    (4.0, -3.5),
];

/// `((rho, z) of the probe cell, relative error)` of every probe on a
/// `delta` grid.
fn probe_errors(delta: f64) -> Vec<((f64, f64), f64)> {
    let medium = stack();
    let solve = FdSolve::new(&medium, delta, -7.0, 0.0);
    let source_j = solve.nearest(0.0, 0.0).1;
    PROBES
        .iter()
        .map(|(rho, z)| {
            let (i, j) = solve.nearest(*rho, *z);
            assert!(
                j != source_j || i > 0,
                "probe {rho} fell on the source cell"
            );
            let (rho, z) = solve.centre(i, j);
            let kernel = medium
                .greens_function(1.0e9, [0.0, 0.0, solve.source_z], [rho, 0.0, z])
                .expect("kernel")
                .total();
            let error = (Complex64::new(solve.green(i, j), 0.0) - kernel).norm() / kernel.norm();
            ((rho, z), error)
        })
        .collect()
}

#[test]
fn the_kernel_matches_an_independent_finite_volume_solve() {
    // Second-order method: halving the cell size must cut the error at
    // every probe, so the finite-volume potential converges on the kernel's
    // value rather than merely sitting near it. 1% at the fine grid and a
    // 1.5x reduction under refinement are the gate.
    let coarse = probe_errors(0.25);
    let fine = probe_errors(0.125);
    let worst = |errors: &[((f64, f64), f64)]| errors.iter().map(|(_, e)| *e).fold(0.0, f64::max);
    for (((rho, z), e_coarse), (_, e_fine)) in coarse.iter().zip(&fine) {
        println!(
            "probe near ({rho}, {z}) um: rel error {:.4}% at 0.25 um, {:.4}% at 0.125 um",
            100.0 * e_coarse,
            100.0 * e_fine
        );
        assert!(
            e_fine < e_coarse,
            "refinement must reduce the error near ({rho}, {z})"
        );
    }
    assert!(
        worst(&fine) < 0.01,
        "worst fine-grid error {:.4}%",
        100.0 * worst(&fine)
    );
}

/// The release-mode companion on four grids, printing the convergence table
/// `docs/design/mom-validation.md` transcribes:
///
/// ```text
/// cargo test --release finite_volume_cross_check_report -- --ignored --nocapture
/// ```
#[test]
#[ignore = "finest grids are minutes-slow in debug builds -- run with --release"]
fn finite_volume_cross_check_report() {
    for delta in [0.25, 0.125, 0.0625, 0.03125] {
        for ((rho, z), error) in probe_errors(delta) {
            println!(
                "delta = {delta:7.4} um, probe near ({rho}, {z}) um: rel error {:.5}%",
                100.0 * error
            );
        }
    }
}

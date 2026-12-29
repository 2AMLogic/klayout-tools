//! The correction on the full-wave mesh, through the production path.

use num_complex::Complex64;

use super::eddy::{conductive, wafer, LOOP_SIGMA as SIGMA_SI};
use super::{layer, medium, LayeredMedium, EPS_OX};
use crate::contract::{BoxRequest, ConductorRequest, FullWavePoint};
use crate::layered::eddy::attach_sweep;

fn bar(name: &str, [x0, y0, z0, x1, y1, z1]: [f64; 6]) -> ConductorRequest {
    ConductorRequest::from_boxes(
        name,
        vec![BoxRequest {
            x0_um: x0,
            y0_um: y0,
            z0_um: z0,
            x1_um: x1,
            y1_um: y1,
            z1_um: z1,
        }],
        None,
    )
}

/// The correction at `frequencies_hz` through the production path.
fn sweep(
    m: &LayeredMedium,
    conductors: &[ConductorRequest],
    frequencies_hz: &[f64],
    segment_size_um: f64,
) -> Vec<Vec<Vec<Complex64>>> {
    let points: Vec<FullWavePoint> = frequencies_hz
        .iter()
        .map(|&frequency_hz| FullWavePoint {
            frequency_hz,
            impedance_matrix_real_ohm: vec![],
            impedance_matrix_imag_ohm: vec![],
            characteristic_impedance_real_ohm: None,
            characteristic_impedance_imag_ohm: None,
            attenuation_np_per_m: None,
            phase_rad_per_m: None,
            s_parameters: None,
            substrate_impedance_real_ohm: None,
            substrate_impedance_imag_ohm: None,
            winding_two_port: None,
        })
        .collect();
    let mut points = points;
    attach_sweep(&mut points, m, conductors, segment_size_um).expect("sweep");
    points
        .iter()
        .map(|point| {
            point
                .substrate_impedance_real_ohm
                .as_ref()
                .expect("correction")
                .iter()
                .zip(
                    point
                        .substrate_impedance_imag_ohm
                        .as_ref()
                        .expect("correction"),
                )
                .map(|(re, im)| {
                    re.iter()
                        .zip(im)
                        .map(|(r, i)| Complex64::new(*r, *i))
                        .collect()
                })
                .collect()
        })
        .collect()
}

#[test]
fn a_bar_over_a_lossless_ground_plane_sees_its_image() {
    // The thin-wire loop the bar closes with its image: M(l, 2 h) by the
    // parallel-filament formula, up to the axial Riemann sum.
    let m = medium(vec![layer(0.0, f64::INFINITY, EPS_OX)], true);
    let (length, h) = (100.0, 5.0);
    let conductors = [bar("bar", [0.0, 0.0, h - 1.0, length, 2.0, h + 1.0])];
    let mu0 = 4.0e-7 * std::f64::consts::PI;
    let d = 2.0 * h;
    let closed_form = mu0 / (2.0 * std::f64::consts::PI)
        * length
        * 1e-6
        * ((length / d).asinh() - (1.0 + (d / length).powi(2)).sqrt() + d / length);
    let mut previous = 0.0;
    for cells in [10, 20, 40] {
        let z = sweep(&m, &conductors, &[1e9], length / cells as f64)[0][0][0];
        assert_eq!(z.re, 0.0);
        let inductance = -z.im / (std::f64::consts::TAU * 1e9) * 1e9;
        let closed_form = closed_form * 1e9;
        let error = (inductance - closed_form).abs() / closed_form;
        assert!(
            error < 0.02,
            "{inductance} vs {closed_form} at {cells} cells"
        );
        assert!(error < previous || cells == 10, "{error} vs {previous}");
        previous = error;
    }
}

#[test]
fn a_square_loop_over_a_substrate_gains_resistance_and_loses_inductance() {
    // Four 100 um bars in a square, 5 um above the wafer, driven clockwise.
    let (length, h, t) = (100.0, 5.0, 2.0);
    let conductors = [
        bar("south", [0.0, 0.0, h, length, t, h + t]),
        bar("east", [length - t, t, h, length, length - t, h + t]),
        bar("north", [0.0, length - t, h, length, length, h + t]),
        bar("west", [0.0, t, h, t, length - t, h + t]),
    ];
    let signs = [1.0, 1.0, -1.0, -1.0];
    let loop_impedance = |z: &[Vec<Complex64>]| {
        signs
            .iter()
            .enumerate()
            .map(|(p, &sp)| {
                signs
                    .iter()
                    .enumerate()
                    .map(|(q, &sq)| sp * sq * z[p][q])
                    .sum::<Complex64>()
            })
            .sum::<Complex64>()
    };
    // Over a lossless plane the loop sees only its image: no resistance.
    let plane = medium(vec![layer(0.0, f64::INFINITY, EPS_OX)], true);
    let z = loop_impedance(&sweep(&plane, &conductors, &[1e9], 5.0)[0]);
    assert_eq!(z.re, 0.0);
    assert!(z.im < 0.0, "{z}");
    // Over 1e4 S/m silicon at low frequency the loss grows as f^2 sigma.
    let mut previous = Complex64::new(0.0, 0.0);
    for frequency_hz in [1e6, 2e6] {
        let z =
            loop_impedance(&sweep(&wafer(SIGMA_SI, false), &conductors, &[frequency_hz], 5.0)[0]);
        // First order in sigma the eddy currents are in quadrature: loss,
        // with the inductance shift only entering at second order.
        assert!(z.re > 0.0 && z.im < 0.0, "{z} at {frequency_hz} Hz");
        assert!(z.im.abs() < z.re.abs(), "{z} at {frequency_hz} Hz");
        if frequency_hz > 1e6 {
            let ratio = z.re / previous.re;
            assert!((ratio - 4.0).abs() < 0.05, "f^2 law: ratio {ratio}");
        }
        previous = z;
    }
    // Where the second-order terms are negligible the loop's loss is linear
    // in sigma (a single bar's own entry is not: it keeps the k -> 0 part
    // that the loop cancels).
    let a = loop_impedance(&sweep(&wafer(100.0, false), &conductors, &[1e6], 5.0)[0]);
    let b = loop_impedance(&sweep(&wafer(300.0, false), &conductors, &[1e6], 5.0)[0]);
    assert!((3.0 * a.re - b.re).abs() < 0.01 * b.re, "{a} vs {b}");
}

#[test]
fn vertical_bars_and_conductors_inside_a_conductive_layer_are_refused() {
    let points = |frequency_hz: f64| FullWavePoint {
        frequency_hz,
        impedance_matrix_real_ohm: vec![],
        impedance_matrix_imag_ohm: vec![],
        characteristic_impedance_real_ohm: None,
        characteristic_impedance_imag_ohm: None,
        attenuation_np_per_m: None,
        phase_rad_per_m: None,
        s_parameters: None,
        substrate_impedance_real_ohm: None,
        substrate_impedance_imag_ohm: None,
        winding_two_port: None,
    };
    let via = bar("via", [0.0, 0.0, 1.0, 2.0, 2.0, 11.0]);
    let grounded = medium(vec![layer(0.0, f64::INFINITY, EPS_OX)], true);
    let error = attach_sweep(&mut [points(1e9)], &grounded, &[via], 1.0).unwrap_err();
    assert!(
        error.contains("along z") && error.contains("via"),
        "{error}"
    );

    let poly = bar("poly", [0.0, 0.0, -0.5, 50.0, 1.0, 0.5]);
    let error =
        attach_sweep(&mut [points(1e9)], &wafer(SIGMA_SI, false), &[poly], 5.0).unwrap_err();
    assert!(
        error.contains("inside the conductive layer") && error.contains("poly"),
        "{error}"
    );
    // Touching the surface is fine; the kernel itself refuses the surface.
    let touching = bar("touching", [0.0, 0.0, 0.0, 50.0, 1.0, 1.0]);
    attach_sweep(
        &mut [points(1e9)],
        &wafer(SIGMA_SI, false),
        &[touching],
        5.0,
    )
    .expect("touching");
    assert!(wafer(SIGMA_SI, false)
        .eddy_greens_function(1e9, [0.0, 0.0, 0.0], [1.0, 0.0, 0.0])
        .unwrap_err()
        .contains("singular"));
}

#[test]
fn conductors_on_two_levels_ignore_a_cut_between_them() {
    // Bars at 1..2 and 18..19 um over the wafer, in oxide 0..20 um as one
    // dielectric entry and then as one entry per metal level.
    let inf = f64::INFINITY;
    let stack = |cuts: &[f64]| {
        let mut layers = vec![conductive(-inf, 0.0, SIGMA_SI)];
        layers.extend(cuts.windows(2).map(|w| layer(w[0], w[1], EPS_OX)));
        layers.push(layer(20.0, inf, 1.0));
        medium(layers, false)
    };
    let conductors = [
        bar("low", [0.0, 0.0, 1.0, 100.0, 2.0, 2.0]),
        bar("high", [0.0, 4.0, 18.0, 100.0, 6.0, 19.0]),
    ];
    let whole = sweep(&stack(&[0.0, 20.0]), &conductors, &[1e9], 10.0);
    let split = sweep(&stack(&[0.0, 16.0, 20.0]), &conductors, &[1e9], 10.0);
    for (a, b) in split[0].iter().flatten().zip(whole[0].iter().flatten()) {
        assert!((a - b).norm() < 1e-8 * b.norm(), "{a} vs {b}");
    }
}

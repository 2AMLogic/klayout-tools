use super::*;
use crate::contract::MomResponse;

const PORTS: &str = concat!(
    "\"ports\": [{\"reference_impedance_ohm\": 50.0}, ",
    "{\"reference_impedance_ohm\": 50.0}]"
);
/// A lossless half-space below the winding, no ground plane.
const LOSSLESS_STACK: &str = concat!(
    "\"dielectric_stack\": {\"layers\": [{\"z0_um\": -100.0, \"z1_um\": 0.0, ",
    "\"permittivity\": 1.0}]}"
);
/// A lossless 5 um slab with a ground plane at its bottom, 6 um below the
/// winding: the closed-form image, no numerical quadrature.
const GROUNDED_STACK: &str = concat!(
    "\"dielectric_stack\": {\"layers\": [{\"z0_um\": -5.0, \"z1_um\": 0.0, ",
    "\"permittivity\": 1.0, \"ground_plane\": true}]}"
);
/// The `examples/em/substrate_eddy` wafer under a 3 um oxide, with the
/// winding drawn *inside* the oxide 1 um above its lower face: its bottom
/// face is 1 um of oxide above the wafer. (A winding whose bottom face sits
/// on the wafer is in contact with a `1e4 S/m` conductor and reads as a
/// short: the shunt solve reports the contact, correctly.)
const WAFER_STACK: &str = concat!(
    "\"dielectric_stack\": {\"layers\": [",
    "{\"z0_um\": -750.0, \"z1_um\": 0.0, \"permittivity\": 11.9, ",
    "\"conductivity_s_per_m\": 1.0e4, \"ground_plane\": true}, ",
    "{\"z0_um\": 0.0, \"z1_um\": 3.0, \"permittivity\": 3.9}]}"
);
/// Panels for a full solve of the 320 um U: ~650 of them.
const FINE_PANEL_UM: f64 = 2.0;
/// Panels for the lossy-stack solves, whose kernel is integrated per pair
/// and per frequency: ~100 of them, so the debug test suite stays quick.
const COARSE_PANEL_UM: f64 = 8.0;

/// A 2 x `height` um box between z = 1 and z = 3 um.
fn box_json(x0: f64, y0: f64, x1: f64, y1: f64) -> String {
    format!(
        "{{\"x0_um\": {x0}, \"y0_um\": {y0}, \"x1_um\": {x1}, \"y1_um\": {y1}, \
         \"z0_um\": 1.0, \"z1_um\": 3.0}}"
    )
}

/// The validation U of `fullwave.rs` as request JSON: 2 um legs on a 320 um
/// centreline, centrelines (0,100) -> (0,0) -> (120,0) -> (120,100).
fn winding_json(sigma: Option<f64>) -> String {
    let sigma = sigma
        .map(|s| format!(", \"conductivity_s_per_m\": {s}"))
        .unwrap_or_default();
    format!(
        "\"conductors\": [{{\"name\": \"u\"{sigma}, \"boxes\": [{}, {}, {}]}}]",
        box_json(-1.0, 1.0, 1.0, 100.0),
        box_json(-1.0, -1.0, 121.0, 1.0),
        box_json(119.0, 1.0, 121.0, 100.0),
    )
}

fn u_winding(sigma: f64) -> ConductorRequest {
    serde_json::from_str(
        winding_json(Some(sigma))
            .trim_start_matches("\"conductors\": [")
            .trim_end_matches("]"),
    )
    .unwrap()
}

/// The whole `klt mom` pipeline on a request built from `parts`.
fn solve(parts: &[String], panel_size_um: f64) -> Result<MomResponse, String> {
    let mut json =
        format!("{{\"background_permittivity\": 1.0, \"panel_size_um\": {panel_size_um}");
    for part in parts {
        json.push_str(", ");
        json.push_str(part);
    }
    json.push('}');
    crate::solve(serde_json::from_str(&json).map_err(|e| e.to_string())?)
}

fn sweep(response: &MomResponse) -> &[FullWavePoint] {
    response.full_wave_sweep.as_ref().unwrap()
}

fn two_port(point: &FullWavePoint) -> WindingTwoPort {
    *point.winding_two_port.as_ref().unwrap()
}

fn s(point: &FullWavePoint) -> [Complex64; 4] {
    let s = point.s_parameters.as_ref().unwrap();
    [
        Complex64::new(s.s11_real, s.s11_imag),
        Complex64::new(s.s21_real, s.s21_imag),
        Complex64::new(s.s12_real, s.s12_imag),
        Complex64::new(s.s22_real, s.s22_imag),
    ]
}

/// The two eigenvalues of `I - S^H S`, a 2x2 Hermitian matrix: both are
/// non-negative for a passive network.
fn passivity_eigenvalues([s11, s21, s12, s22]: &[Complex64; 4]) -> [f64; 2] {
    let m00 = 1.0 - s11.norm_sqr() - s21.norm_sqr();
    let m11 = 1.0 - s12.norm_sqr() - s22.norm_sqr();
    let m01 = -(s11.conj() * s12 + s21.conj() * s22);
    let half = 0.5 * (m00 + m11);
    let radius = ((0.5 * (m00 - m11)).powi(2) + m01.norm_sqr()).sqrt();
    [half - radius, half + radius]
}

fn assert_reciprocal_and_passive(point: &FullWavePoint) {
    let [_, s21, s12, _] = s(point);
    assert!(
        (s21 - s12).norm() < 1e-12 * s21.norm(),
        "{s21:?} vs {s12:?}"
    );
    for eigenvalue in passivity_eigenvalues(&s(point)) {
        assert!(
            eigenvalue >= -1e-12,
            "I - S^H S has eigenvalue {eigenvalue:e} at {} Hz",
            point.frequency_hz
        );
    }
}

fn log_sweep(count: usize, lo_hz: f64, hi_hz: f64) -> String {
    let frequencies: Vec<String> = (0..count)
        .map(|i| lo_hz * (hi_hz / lo_hz).powf(i as f64 / (count - 1) as f64))
        .map(|f| format!("{f}"))
        .collect();
    format!("\"frequencies_hz\": [{}]", frequencies.join(", "))
}

fn strings(parts: &[&str]) -> Vec<String> {
    parts.iter().map(|p| p.to_string()).collect()
}

// --- the requests the model can and cannot represent ----------------------

#[test]
fn a_lone_winding_with_terminal_ports_gets_a_two_port_result() {
    let response = solve(
        &strings(&[
            &winding_json(Some(5.8e7)),
            LOSSLESS_STACK,
            PORTS,
            "\"frequencies_hz\": [1.0e9, 2.0e9]",
        ]),
        FINE_PANEL_UM,
    )
    .unwrap();
    assert_eq!(sweep(&response).len(), 2);
    for point in sweep(&response) {
        assert!(point.s_parameters.is_some());
        let w = two_port(point);
        assert!(w.series_impedance_imag_ohm > 0.0);
        assert!(w.shunt_admittance_imag_s > 0.0 && w.shunt_admittance_real_s == 0.0);
        assert!(w.port_q.is_finite() && w.port_q > 0.0);
    }
    let summary = response.winding_two_port_summary.as_ref().unwrap();
    assert_eq!(summary.sweep_min_hz, 1.0e9);
    assert_eq!(summary.sweep_max_hz, 2.0e9);
}

#[test]
fn a_winding_without_ports_keeps_the_series_only_result() {
    let response = solve(
        &strings(&[
            &winding_json(Some(5.8e7)),
            LOSSLESS_STACK,
            "\"frequencies_hz\": [1.0e9]",
        ]),
        FINE_PANEL_UM,
    )
    .unwrap();
    assert!(sweep(&response)[0].s_parameters.is_none());
    assert!(sweep(&response)[0].winding_two_port.is_none());
    assert!(response.winding_two_port_summary.is_none());
}

#[test]
fn unrepresentable_requests_name_the_condition() {
    let one = "\"frequencies_hz\": [1.0e9]";
    let cases: Vec<(Vec<String>, &str)> = vec![
        (
            strings(&[&winding_json(Some(5.8e7)), PORTS, one]),
            "dielectric_stack",
        ),
        (
            strings(&[&winding_json(None), LOSSLESS_STACK, PORTS, one]),
            "conductivity_s_per_m",
        ),
        (
            strings(&[
                &winding_json(Some(5.8e7)),
                LOSSLESS_STACK,
                one,
                "\"ports\": [{}]",
            ]),
            "exactly two ports",
        ),
        (
            strings(&[
                &winding_json(Some(5.8e7)),
                LOSSLESS_STACK,
                one,
                "\"ports\": [{\"position_um\": 0.0}, {\"position_um\": 50.0}]",
            ]),
            "take no position",
        ),
        (
            strings(&[
                &winding_json(Some(5.8e7)),
                LOSSLESS_STACK,
                one,
                concat!(
                    "\"ports\": [{\"reference_impedance_ohm\": -50.0}, ",
                    "{\"reference_impedance_ohm\": 50.0}]"
                ),
            ]),
            "reference_impedance_ohm must be positive",
        ),
    ];
    for (parts, expected) in &cases {
        let err = solve(parts, COARSE_PANEL_UM).unwrap_err();
        assert!(err.contains(expected), "expected {expected:?} in: {err}");
    }
}

#[test]
fn a_polygon_winding_is_refused_not_approximated() {
    // An L trace drawn as one Manhattan outline (2 um wide, 99 um legs):
    // the series path reads it as drawn, and the full-wave sweep accepts it.
    let outline = concat!(
        "{\"points_um\": [[0.0, 0.0], [100.0, 0.0], [100.0, 2.0], [2.0, 2.0], ",
        "[2.0, 100.0], [0.0, 100.0]], \"z0_um\": 1.0, \"z1_um\": 3.0}"
    );
    // As `mom.py` sends it: the outline, with the bbox the shunt charges.
    let conductor = format!(
        "\"conductors\": [{{\"name\": \"l\", \"conductivity_s_per_m\": 5.8e7, \
         \"boxes\": [{}], \"polygons\": [{outline}]}}]",
        box_json(0.0, 0.0, 100.0, 100.0)
    );
    let one = "\"frequencies_hz\": [1.0e9]";
    let swept = solve(
        &strings(&[&conductor, LOSSLESS_STACK, one]),
        COARSE_PANEL_UM,
    )
    .unwrap();
    assert!(swept.full_wave_sweep.as_ref().unwrap()[0]
        .winding_two_port
        .is_none());
    let err = solve(
        &strings(&[&conductor, LOSSLESS_STACK, PORTS, one]),
        COARSE_PANEL_UM,
    )
    .unwrap_err();
    assert!(err.contains("polygon outlines"), "{err}");
}

// --- limits ----------------------------------------------------------------

#[test]
fn low_frequency_series_element_is_the_dc_resistance_and_inductance() {
    use crate::geometry::discretize_bars;
    use crate::peec::resistance_ohm;

    let response = solve(
        &strings(&[
            &winding_json(Some(5.8e7)),
            LOSSLESS_STACK,
            PORTS,
            "\"frequencies_hz\": [1.0e3], \"segment_size_um\": 0.5",
        ]),
        FINE_PANEL_UM,
    )
    .unwrap();
    let point = &sweep(&response)[0];
    let w = two_port(point);

    // The DC resistance is the winding's: the leg-by-leg value PEEC reports
    // for the same conductor.
    let request = u_winding(5.8e7);
    let bars = discretize_bars(std::slice::from_ref(&request), 0.5).unwrap();
    let r_dc = resistance_ohm(&bars, &[request], 1).unwrap()[0];
    assert!(
        (w.series_impedance_real_ohm - r_dc).abs() < 1e-9 * r_dc,
        "{w:?} vs {r_dc}"
    );

    // The series branch is R_dc plus the sweep's own matrices, exactly.
    assert_eq!(
        w.series_impedance_imag_ohm,
        point.impedance_matrix_imag_ohm[0][0]
    );
    assert!(
        (w.series_impedance_real_ohm - r_dc - point.impedance_matrix_real_ohm[0][0]).abs()
            < 1e-12 * r_dc
    );

    // With the far terminal grounded, 1 kHz is far below self-resonance, so
    // the one-port impedance is the series branch and its Q is omega L /
    // R_dc. The near shunt half shunts R_dc by omega C / 2, a reactance
    // change of R_dc C / (2 L) relative -- 1.2e-5 here, independent of
    // frequency this far below resonance.
    let omega = std::f64::consts::TAU * 1.0e3;
    let (l_h, l_series_h) = (
        w.driving_point_impedance_imag_ohm / omega,
        w.series_impedance_imag_ohm / omega,
    );
    assert!(
        (l_h - l_series_h).abs() < 1e-4 * l_series_h,
        "{l_h:e} vs {l_series_h:e}"
    );
    assert!((w.driving_point_impedance_real_ohm - r_dc).abs() < 1e-9 * r_dc);
    assert!((w.port_q - omega * l_series_h / r_dc).abs() < 1e-4 * w.port_q);
}

#[test]
fn dc_resistance_is_the_peec_value_for_the_same_winding() {
    use crate::geometry::discretize_bars;
    use crate::peec::resistance_ohm;
    for sigma in [1.0e7, 5.8e7, 4.1e7] {
        let request = u_winding(sigma);
        let bars = discretize_bars(std::slice::from_ref(&request), 0.5).unwrap();
        let peec = resistance_ohm(&bars, &[request], 1).unwrap()[0];
        let layout = geometry::classify_full_wave_bars(&[u_winding(sigma)]).unwrap();
        let path = layout.conductors[0].winding().unwrap();
        assert!((dc_resistance_ohm(path, sigma) - peec).abs() < 1e-12 * peec);
    }
}

#[test]
fn with_zero_conductivity_the_substrate_adds_no_loss() {
    let response = solve(
        &strings(&[
            &winding_json(Some(5.8e7)),
            GROUNDED_STACK,
            PORTS,
            "\"frequencies_hz\": [1.0e8, 1.0e9]",
        ]),
        COARSE_PANEL_UM,
    )
    .unwrap();
    let r_dc = 320.0e-6 / (5.8e7 * 4.0e-12);
    for point in sweep(&response) {
        // A lossless stack: the substrate correction is a pure image --
        // nonzero, negative reactance and exactly no resistance.
        assert!(point.substrate_impedance_real_ohm.as_ref().unwrap()[0][0] == 0.0);
        assert!(point.substrate_impedance_imag_ohm.as_ref().unwrap()[0][0] < 0.0);
        let w = two_port(point);
        assert!(w.shunt_admittance_real_s == 0.0);
        // The series resistance is the conductor's DC resistance plus the
        // retarded kernel's own radiation resistance, and nothing else.
        assert!(
            (w.series_impedance_real_ohm - r_dc - point.impedance_matrix_real_ohm[0][0]).abs()
                < 1e-9 * r_dc
        );
        assert!(w.port_q > 0.0);
    }
}

#[test]
fn network_is_reciprocal_and_passive() {
    for stack in [LOSSLESS_STACK, WAFER_STACK] {
        let response = solve(
            &strings(&[
                &winding_json(Some(5.8e7)),
                stack,
                PORTS,
                "\"frequencies_hz\": [1.0e9, 1.0e10, 1.0e11], \"segment_size_um\": 10.0",
            ]),
            COARSE_PANEL_UM,
        )
        .unwrap();
        for point in sweep(&response) {
            assert_reciprocal_and_passive(point);
            // Symmetric network, equal reference impedances.
            assert!((s(point)[0] - s(point)[3]).norm() < 1e-12 * s(point)[0].norm());
        }
    }
}

/// The validation U over the `1e4 S/m` wafer, coarse enough to solve in a
/// test: 30 um cells (11 of them), 8 um panels, six log-spaced frequencies
/// over 1..300 GHz -- 1, 3.1, 9.8, 31, 97 and 300 GHz, which bracket the Q
/// peak near 30 GHz and the reactance crossing above 100 GHz. The axis-
/// aligned U repeats most cell separations, so the eddy kernel is integrated
/// a few dozen times per frequency; a spiral's all differ, and
/// `tests/test_mom_winding_two_port.py` sweeps one through `klt mom` instead.
fn winding_over_wafer() -> MomResponse {
    solve(
        &strings(&[
            &winding_json(Some(5.8e7)),
            WAFER_STACK,
            PORTS,
            &log_sweep(6, 1.0e9, 3.0e11),
            "\"segment_size_um\": 30.0",
        ]),
        COARSE_PANEL_UM,
    )
    .unwrap()
}

#[test]
fn a_winding_over_a_conductive_wafer_has_a_bracketed_q_peak_and_reactance_crossing() {
    let response = winding_over_wafer();
    let points = sweep(&response);
    let summary = response.winding_two_port_summary.as_ref().unwrap();
    let w = |p: &FullWavePoint| two_port(p);
    for p in points {
        assert_reciprocal_and_passive(p);
        assert!(w(p).port_q.is_finite());
        // The wafer's eddy loss is in the series branch at every point,
        // next to the conductor's DC resistance.
        let substrate = p.substrate_impedance_real_ohm.as_ref().unwrap()[0][0];
        assert!(substrate > 0.0, "eddy loss at {} Hz", p.frequency_hz);
        assert!(
            (w(p).series_impedance_real_ohm
                - 320.0e-6 / (5.8e7 * 4.0e-12)
                - substrate
                - p.impedance_matrix_real_ohm[0][0])
                .abs()
                < 1e-9
        );
    }

    // An interior Q maximum, above every other sample and its neighbours.
    let (peak, at) = (
        summary.port_q_peak.expect("a bracketed Q peak"),
        summary.port_q_peak_frequency_hz.unwrap(),
    );
    let index = points
        .iter()
        .position(|p| p.frequency_hz == at)
        .expect("the peak is a sample");
    assert!(index > 0 && index < points.len() - 1, "interior");
    assert_eq!(peak, w(&points[index]).port_q);
    assert!(w(&points[index - 1]).port_q < peak);
    assert!(w(&points[index + 1]).port_q < peak);
    assert!(peak > 1.0, "a useful inductor: Q peak {peak}");
    assert!(points.iter().all(|p| w(p).port_q <= peak));
    assert_eq!(
        summary.port_q_peak_bracket_hz,
        Some([
            points[index - 1].frequency_hz,
            points[index + 1].frequency_hz
        ])
    );

    // The first inductive-to-capacitive crossing of Im Z, bracketed too,
    // below it every sample is inductive, and the peak lies below it.
    let srf = summary
        .self_resonant_frequency_hz
        .expect("a bracketed crossing");
    let [f_lo, f_hi] = summary.self_resonant_bracket_hz.unwrap();
    assert!(f_lo < srf && srf <= f_hi);
    let lo = points
        .iter()
        .position(|p| p.frequency_hz == f_lo)
        .expect("the bracket's samples are in the sweep");
    assert_eq!(points[lo + 1].frequency_hz, f_hi);
    let reactance = |p: &FullWavePoint| w(p).driving_point_impedance_imag_ohm;
    assert!(reactance(&points[lo]) > 0.0);
    assert!(reactance(&points[lo + 1]) <= 0.0);
    assert!(points[..=lo].iter().all(|p| reactance(p) > 0.0));
    assert!(at < srf, "the Q peak lies below self-resonance");
    assert_eq!(
        (summary.sweep_min_hz, summary.sweep_max_hz),
        (1.0e9, 3.0e11)
    );
}

#[test]
fn a_sweep_that_misses_the_peak_and_the_crossing_reports_none() {
    // Far below both: Q rises monotonically and Z stays inductive, over
    // the closed-form ground-plane image (no quadrature).
    let response = solve(
        &strings(&[
            &winding_json(Some(5.8e7)),
            GROUNDED_STACK,
            PORTS,
            &log_sweep(4, 1.0e8, 8.0e8),
            "\"segment_size_um\": 40.0",
        ]),
        COARSE_PANEL_UM,
    )
    .unwrap();
    let points = sweep(&response);
    let q: Vec<f64> = points.iter().map(|p| two_port(p).port_q).collect();
    assert!(q.windows(2).all(|pair| pair[0] < pair[1]), "{q:?}");
    assert!(points
        .iter()
        .all(|p| two_port(p).driving_point_impedance_imag_ohm > 0.0));
    let summary = response.winding_two_port_summary.unwrap();
    assert_eq!(
        (summary.port_q_peak, summary.self_resonant_frequency_hz),
        (None, None)
    );
    assert_eq!(
        (
            summary.port_q_peak_bracket_hz,
            summary.self_resonant_bracket_hz
        ),
        (None, None)
    );
    assert_eq!((summary.sweep_min_hz, summary.sweep_max_hz), (1.0e8, 8.0e8));
}

// --- the summary on synthetic sweeps ---------------------------------------

fn synthetic(q: &[f64], reactance: &[f64]) -> WindingTwoPortSummary {
    let frequencies: Vec<f64> = (0..q.len()).map(|i| 1.0e9 * (i + 1) as f64).collect();
    let z: Vec<Complex64> = reactance.iter().map(|&x| Complex64::new(1.0, x)).collect();
    summarize(&frequencies, &z, q)
}

#[test]
fn summary_reports_a_bracketed_peak_and_crossing() {
    // Q rises to a peak at the 4th sample then falls; reactance changes sign
    // between the 5th and 6th samples, a quarter into the interval.
    let summary = synthetic(
        &[1.0, 4.0, 9.0, 16.0, 9.0, 4.0, 1.0],
        &[1.0, 2.0, 3.0, 2.0, 1.0, -3.0, -4.0],
    );
    assert_eq!(summary.port_q_peak, Some(16.0));
    assert_eq!(summary.port_q_peak_frequency_hz, Some(4.0e9));
    assert_eq!(summary.port_q_peak_bracket_hz, Some([3.0e9, 5.0e9]));
    assert_eq!(summary.self_resonant_bracket_hz, Some([5.0e9, 6.0e9]));
    assert!((summary.self_resonant_frequency_hz.unwrap() - 5.25e9).abs() < 1e-3);
    assert_eq!(summary.sweep_min_hz, 1.0e9);
    assert_eq!(summary.sweep_max_hz, 7.0e9);
}

#[test]
fn summary_takes_the_largest_of_several_peaks_and_the_first_crossing() {
    let summary = synthetic(
        &[1.0, 5.0, 2.0, 8.0, 3.0, 1.0],
        &[1.0, 1.0, -1.0, 1.0, -1.0, -2.0],
    );
    assert_eq!(summary.port_q_peak, Some(8.0));
    assert_eq!(summary.port_q_peak_frequency_hz, Some(4.0e9));
    assert_eq!(summary.self_resonant_bracket_hz, Some([2.0e9, 3.0e9]));
}

#[test]
fn summary_never_extrapolates() {
    // A peak or a crossing outside the sweep, a flat Q, a two-point sweep
    // and a sweep that never turns inductive: nothing is reported for it.
    let monotone = synthetic(&[1.0, 2.0, 3.0], &[1.0, 2.0, 3.0]);
    assert_eq!(
        (monotone.port_q_peak, monotone.self_resonant_frequency_hz),
        (None, None)
    );
    let falling = synthetic(&[3.0, 2.0, 1.0], &[-1.0, -2.0, -3.0]);
    assert_eq!(
        (falling.port_q_peak, falling.self_resonant_frequency_hz),
        (None, None)
    );
    assert_eq!(
        synthetic(&[2.0, 2.0, 2.0], &[1.0, 1.0, 1.0]).port_q_peak,
        None
    );
    let two = synthetic(&[1.0, 9.0], &[1.0, -1.0]);
    assert_eq!(two.port_q_peak, None);
    assert!((two.self_resonant_frequency_hz.unwrap() - 1.5e9).abs() < 1.0);
}

#[test]
fn a_sample_exactly_at_resonance_is_the_crossing() {
    let summary = synthetic(&[1.0, 2.0, 1.0, 0.5], &[1.0, 1.0, 0.0, -1.0]);
    assert_eq!(summary.self_resonant_frequency_hz, Some(3.0e9));
    assert_eq!(summary.self_resonant_bracket_hz, Some([2.0e9, 3.0e9]));
}

#[test]
fn reference_impedances_change_the_s_parameters_not_the_impedance() {
    let ports = concat!(
        "\"ports\": [{\"reference_impedance_ohm\": 50.0}, ",
        "{\"reference_impedance_ohm\": 75.0}]"
    );
    let sweep_json = "\"frequencies_hz\": [1.0e9, 1.0e10], \"segment_size_um\": 5.0";
    let response = solve(
        &strings(&[
            &winding_json(Some(5.8e7)),
            LOSSLESS_STACK,
            ports,
            sweep_json,
        ]),
        FINE_PANEL_UM,
    )
    .unwrap();
    let reference = solve(
        &strings(&[
            &winding_json(Some(5.8e7)),
            LOSSLESS_STACK,
            PORTS,
            sweep_json,
        ]),
        FINE_PANEL_UM,
    )
    .unwrap();
    for (a, b) in sweep(&response).iter().zip(sweep(&reference)) {
        assert_reciprocal_and_passive(a);
        // Symmetric network, asymmetric reference impedances: S11 != S22.
        assert!((s(a)[0] - s(a)[3]).norm() > 1e-3 * s(a)[0].norm());
        assert_ne!(s(a), s(b));
        // The grounded-port impedance is B / D: no reference impedance
        // enters it.
        assert_eq!(two_port(a), two_port(b));
    }
}

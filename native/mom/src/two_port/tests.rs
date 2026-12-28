use super::*;
use crate::contract::MomResponse;

mod limits;
mod summary;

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
            "port 1 sets position_um",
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
            "port 1's reference_impedance_ohm must be positive",
        ),
        (
            strings(&[
                &winding_json(Some(5.8e7)),
                LOSSLESS_STACK,
                one,
                concat!(
                    "\"ports\": [{\"reference_impedance_ohm\": 50.0}, ",
                    "{\"reference_impedance_ohm\": 0.0}]"
                ),
            ]),
            "port 2's reference_impedance_ohm must be positive",
        ),
        (
            strings(&[
                &winding_json(Some(5.8e7)),
                LOSSLESS_STACK,
                PORTS,
                "\"frequencies_hz\": [2.0e9, 1.0e9]",
            ]),
            "strictly ascending order (got 1000000000 after 2000000000)",
        ),
        (
            strings(&[
                &winding_json(Some(5.8e7)),
                LOSSLESS_STACK,
                PORTS,
                "\"frequencies_hz\": [1.0e9, 1.0e9]",
            ]),
            "strictly ascending order",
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

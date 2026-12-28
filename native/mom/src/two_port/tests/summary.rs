use super::*;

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

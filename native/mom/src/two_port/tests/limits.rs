use super::*;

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

#[test]
fn a_zero_real_impedance_is_refused_not_reported_as_a_null_q() {
    // Unreachable from a request today (R_dc > 0). Re Z = 0 leaves Im Z / Re Z
    // infinite, which serde_json would write as `null` into a field the
    // contract documents as a number.
    let (zs, y) = (Complex64::new(0.0, 1.0), Complex64::new(0.0, 1.0e-3));
    let err = grounded_port(zs, y).unwrap_err();
    assert!(err.contains("non-finite"), "{err}");
}

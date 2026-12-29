//! `klt_mom_native` -- the Rust core behind `klt mom` (2AMLogic/klayout-tools
//! issue #718, Phase 0/1 of the Method-of-Moments epic #701).
//!
//! This is the first Rust component in klayout-tools. It is packaged as a
//! standalone `maturin`-built pyo3 extension module (`native/mom/`, its own
//! `Cargo.toml` + `pyproject.toml`) rather than folding into the top-level
//! `pyproject.toml`'s `hatchling` build -- that keeps every other `klt`
//! command's packaging untouched while establishing where future Rust
//! engines live (`native/<engine>/`, per `docs/ARCHITECTURE.md`'s "Rewrite
//! rule"). See `docs/cli/mom.md` for the build/install instructions and the
//! full JSON contract this module implements.
//!
//! `solve_mom_json` is the single entry point exposed to Python: it accepts
//! and returns JSON strings (see `contract.rs`) so the Rust/Python boundary
//! stays a plain data contract, not a bespoke object graph -- consistent
//! with every other `klt` verb being JSON-contracted end to end
//! (`docs/json-contract.md`).

mod contract;
mod fullwave;
mod geometry;
pub mod layered;
mod peec;
mod solver;
mod two_port;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use contract::{
    MomRequest, MomResponse, DEFAULT_FILAMENT_SIZE_UM, DEFAULT_PANEL_SIZE_UM,
    DEFAULT_SEGMENT_SIZE_UM, RESPONSE_SCHEMA_VERSION,
};

/// Run the quasi-static capacitance solve end to end: parse `request_json`,
/// discretise every conductor's boxes into panels, fill the
/// potential-coefficient matrix, solve for the Maxwell capacitance matrix,
/// and return the response as a JSON string (see `contract::MomResponse`).
///
/// Raises `ValueError` (surfaced to Python as `klayout_tools.mom.MomError`)
/// for malformed input JSON or any solver-level failure (empty/degenerate
/// geometry, singular potential-coefficient matrix, non-finite result).
#[pyfunction]
fn solve_mom_json(request_json: &str) -> PyResult<String> {
    let request: MomRequest = serde_json::from_str(request_json)
        .map_err(|e| PyValueError::new_err(format!("invalid mom request JSON: {e}")))?;
    let response = solve(request).map_err(PyValueError::new_err)?;
    serde_json::to_string(&response)
        .map_err(|e| PyValueError::new_err(format!("failed to serialise mom response: {e}")))
}

/// The whole `klt mom` solve on a parsed request: the Rust tests' entry
/// point, so a test exercises the pipeline the Python layer calls.
fn solve(request: MomRequest) -> Result<MomResponse, String> {
    let medium = request
        .dielectric_stack
        .as_ref()
        .map(|stack| {
            let medium =
                layered::LayeredMedium::from_request(stack, request.background_permittivity)?;
            medium.validate_conductors(&request.conductors)?;
            Ok::<_, String>(medium)
        })
        .transpose()?;
    if request.shunt_only && medium.is_none() {
        return Err("shunt_only requires a dielectric_stack".to_string());
    }
    if request.shunt_only && !request.ports.is_empty() {
        return Err("shunt_only is incompatible with full-wave ports".to_string());
    }
    let panel_size_um = request.panel_size_um.unwrap_or(DEFAULT_PANEL_SIZE_UM);
    let panels = geometry::discretize(&request.conductors, panel_size_um)?;

    let conductor_count = request.conductors.len();
    let homogeneous = || {
        solver::solve_capacitance_matrix_ff(
            &panels,
            conductor_count,
            request.background_permittivity,
        )
    };
    let (capacitance_matrix_ff, shunt_sweep) = if let Some(medium) = &medium {
        let (cap, sweep) =
            solver::shunt::solve(medium, &panels, conductor_count, &request.frequencies_hz)?;
        (cap, Some(sweep))
    } else {
        (homogeneous()?, None)
    };

    let (inductance_matrix_nh, resistance_ohm, filament_count) = if request.compute_inductance {
        let filament_size_um = request.filament_size_um.unwrap_or(DEFAULT_FILAMENT_SIZE_UM);
        let bar_layout = geometry::discretize_bars(&request.conductors, filament_size_um)?;
        let inductance_matrix_nh = peec::solve_inductance_matrix_nh(&bar_layout, conductor_count)?;
        let resistance_ohm =
            peec::resistance_ohm(&bar_layout, &request.conductors, conductor_count)?;
        (
            Some(inductance_matrix_nh),
            Some(resistance_ohm),
            Some(bar_layout.filaments.len()),
        )
    } else {
        (None, None, None)
    };

    if !request.ports.is_empty() && request.frequencies_hz.is_empty() {
        return Err(
            "ports requires a non-empty frequencies_hz -- S-parameters are only defined at a \
             swept frequency"
                .to_string(),
        );
    }

    let mut winding_two_port_summary = None;
    let (full_wave_sweep, full_wave_segment_count) = if !request.frequencies_hz.is_empty()
        && !request.shunt_only
    {
        let segment_size_um = request.segment_size_um.unwrap_or(DEFAULT_SEGMENT_SIZE_UM);
        // The retarded model needs its own homogeneous C. A real projection
        // of the layered shunt at the first frequency is not that model.
        let full_wave_cap = if medium.is_some() {
            Some(homogeneous()?)
        } else {
            None
        };
        let (mut points, segment_count) = fullwave::solve_full_wave_sweep(
            &request.conductors,
            request.background_permittivity,
            &request.frequencies_hz,
            segment_size_um,
            full_wave_cap.as_ref().unwrap_or(&capacitance_matrix_ff),
            &request.ports,
        )?;
        // The stack's eddy-current correction rides on every point.
        if let Some(medium) = &medium {
            layered::eddy::attach_sweep(&mut points, medium, &request.conductors, segment_size_um)?;
        }
        // Ports on a lone series winding: the two-port winding model, on top
        // of both results above and the layered shunt (issue #10061).
        winding_two_port_summary = two_port::attach(
            &mut points,
            &request.conductors,
            &request.ports,
            medium.as_ref(),
            shunt_sweep.as_deref().unwrap_or(&[]),
        )?;
        (Some(points), Some(segment_count))
    } else {
        (None, None)
    };

    let conductors: Vec<String> = request.conductors.into_iter().map(|c| c.name).collect();
    let mut warnings = solver::physicality_warnings(&capacitance_matrix_ff, &conductors);
    warnings.extend(solver::discretisation_warnings(&panels, &conductors));
    if let Some(medium) = &medium {
        warnings.extend(medium.ground_gap_warnings(&panels, &conductors));
        warnings.push(
            "dielectric_stack drives quasi-static capacitance, shunt admittance and the \
             substrate eddy-current correction (full_wave_sweep[].substrate_impedance_*). \
             Static inductance_matrix_nh/resistance_ohm and the full-wave impedance matrix \
             themselves exclude substrate effects: add the correction for the layered series \
             impedance"
                .into(),
        );
    }

    let response = MomResponse {
        schema_version: RESPONSE_SCHEMA_VERSION,
        conductors,
        capacitance_matrix_ff,
        shunt_sweep,
        panel_count: panels.len(),
        warnings,
        inductance_matrix_nh,
        resistance_ohm,
        filament_count,
        full_wave_sweep,
        full_wave_segment_count,
        winding_two_port_summary,
    };
    Ok(response)
}

/// The `klt_mom_native` Python extension module.
#[pymodule]
fn klt_mom_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(solve_mom_json, m)?)?;
    // Build provenance (issue #1889): the FNV-1a-64 content fingerprint of
    // this crate's Rust sources at compile time, computed by `build.rs`. CI
    // recomputes it from the checkout (see
    // `scripts/native_source_fingerprint.py`) and fails loudly when they
    // differ, so a cached, stale wheel served by `uv sync` can never be
    // mistaken for a fresh build of this branch.
    m.add(
        "__source_fingerprint__",
        env!("KLT_NATIVE_SOURCE_FINGERPRINT"),
    )?;
    Ok(())
}

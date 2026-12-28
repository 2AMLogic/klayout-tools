//! Two-port result of a series winding over a layered stack (issue #10061,
//! phase 4 of the layered-substrate epic #10057): the winding's series
//! impedance, the layered shunt admittance and the conductor's DC resistance
//! combined into one two-port network, from which the S-parameters, the
//! driving-point impedance, its Q, the Q peak and the self-resonant frequency
//! follow.
//!
//! ## Terminals and the network
//!
//! A winding is one conductor with two terminals, the two ends of its
//! canonical traversal (`geometry::oriented_path`). Port 1 is the terminal
//! the traversal starts from and port 2 the one it ends at; those terminals
//! are the reference planes. Between them the series impedance is
//!
//! ```text
//! Zs(omega) = R_dc + Z_fw[w][w] + Z_sub[w][w]
//! ```
//!
//! `R_dc = sum over legs of length / (sigma * area)` is the same leg-by-leg
//! DC resistance `peec::resistance_ohm` reports for a winding, `Z_fw` the
//! retarded partial self impedance of the full-wave sweep (`fullwave.rs`),
//! and `Z_sub` the substrate eddy-current correction (`layered::eddy`), which
//! carries the ground-plane image. Each terminal carries half of the
//! winding's layered shunt admittance `Y = j omega C*` (`shunt_sweep`): the
//! whole winding is one conductor, so its charge is solved on the panel mesh
//! of every drawn box and reported as one lumped admittance, split equally
//! between the two ends. That is the shunt-distribution model. The reference
//! node of both halves is the stack's ground plane, or the potential at
//! infinity when the stack has none. Together, the classic pi model of a
//! series winding:
//!
//! ```text
//! port 1 --+----- Zs -----+-- port 2
//!        Y/2            Y/2
//!          |              |
//!         gnd            gnd
//!
//! ABCD = [ 1 + Zs Y / 2,           Zs          ]
//!        [ Y (1 + Zs Y / 4),  1 + Zs Y / 2     ]
//! ```
//!
//! S-parameters follow by the ABCD-to-S conversion of `fullwave.rs` at each
//! port's own reference impedance. The network is reciprocal (`S12 == S21`)
//! and symmetric (`S11 == S22` at equal reference impedances); with `Re Zs
//! >= 0` and `Re Y >= 0` it is passive, which the tests check through the
//! eigenvalues of `I - S^H S`.
//!
//! ## Driving-point impedance, port Q, self-resonance
//!
//! The one-port impedance is read with **port 2 grounded**: the winding's
//! far terminal tied to the reference node, the one-terminal-grounded
//! convention of inductor Q and self-resonance measurements. From the ABCD
//! matrix, `Z = B / D = Zs / (1 + Zs Y / 2)`: the series branch in parallel
//! with the near end's shunt half. `port_q = Im Z / Re Z`. Below
//! self-resonance `Z -> R_dc + j omega L` and `port_q -> omega L / R_dc`.
//!
//! The self-resonant frequency (SRF) is the first pair of consecutive
//! samples over which `Im Z` passes from positive to non-positive, found by
//! linear interpolation in that pair. The Q peak is the interior sample
//! whose `port_q` exceeds both neighbours and is the largest such; its
//! frequency is that sample's. Each is reported with the pair of samples
//! that brackets it, or `null` when the sweep does not bracket it: a peak
//! or crossing outside the sweep is never extrapolated.
//!
//! ## What the model omits
//!
//! No skin effect (`R_dc` only), no distributed treatment along the path
//! (the shunt is lumped at the two ends), no turn-to-turn capacitance beyond
//! what the panel solve of the drawn boxes gives the winding as a whole, no
//! retardation in the shunt or the substrate term, and no underpass or
//! other conductor beside the winding (rejected, not approximated). A
//! winding drawn as polygon outlines is rejected too: its shunt would be
//! charged on the outlines' bounding boxes while its series path reads the
//! outlines.

use num_complex::Complex64;
use serde::Serialize;

use crate::contract::{ConductorRequest, FullWavePoint, PortRequest, ShuntPoint};
use crate::geometry;
use crate::geometry::oriented_path::OrientedPath;
use crate::layered::LayeredMedium;

#[cfg(test)]
mod tests;

/// One frequency point of the two-port winding model (see module docs).
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct WindingTwoPort {
    /// Real part of the series branch `Zs`, ohms: the conductor's DC
    /// resistance plus the winding's `impedance_matrix_*_ohm[0][0]` and its
    /// `substrate_impedance_*_ohm[0][0]`.
    pub series_impedance_real_ohm: f64,
    /// Imaginary part of the series branch, ohms.
    pub series_impedance_imag_ohm: f64,
    /// Real part of the winding's whole layered shunt admittance, siemens
    /// (`shunt_sweep[].admittance_matrix_*_s[0][0]`); half of it sits at
    /// each terminal.
    pub shunt_admittance_real_s: f64,
    /// Imaginary part of the same admittance, siemens.
    pub shunt_admittance_imag_s: f64,
    /// Real part of the driving-point impedance with port 2 grounded, ohms.
    pub driving_point_impedance_real_ohm: f64,
    /// Imaginary part of the same impedance, ohms.
    pub driving_point_impedance_imag_ohm: f64,
    /// `Im Z / Re Z` of that impedance: positive and rising while the
    /// winding is inductive, negative above self-resonance.
    pub port_q: f64,
}

/// What the sweep bracketed of the two-port winding model (see module docs).
/// A `null` quantity was not bracketed by the sweep and is not extrapolated.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct WindingTwoPortSummary {
    /// Lowest sampled frequency, Hz.
    pub sweep_min_hz: f64,
    /// Highest sampled frequency, Hz.
    pub sweep_max_hz: f64,
    /// Largest `port_q` exceeding both neighbouring samples.
    pub port_q_peak: Option<f64>,
    /// The frequency of that sample, Hz.
    pub port_q_peak_frequency_hz: Option<f64>,
    /// The frequencies, Hz, of the two samples the peak lies between.
    pub port_q_peak_bracket_hz: Option<[f64; 2]>,
    /// First frequency at which `Im Z` reaches zero from above, Hz,
    /// linearly interpolated between its bracketing samples.
    pub self_resonant_frequency_hz: Option<f64>,
    /// The frequencies, Hz, of the two samples between which `Im Z` changed
    /// sign.
    pub self_resonant_bracket_hz: Option<[f64; 2]>,
}

/// The DC resistance of a winding, ohms: each leg's centreline length over
/// `sigma` times its cross-section, summed -- the value `peec::resistance_ohm`
/// reports for the same legs.
pub(crate) fn dc_resistance_ohm(path: &OrientedPath, sigma: f64) -> f64 {
    path.segments
        .iter()
        .map(|leg| leg.length_um() * 1e-6 / (sigma * leg.area_um2() * 1e-12))
        .sum()
}

/// The pi-model ABCD matrix of a series impedance with half the shunt
/// admittance at each end (see module docs).
fn pi_abcd(zs: Complex64, y: Complex64) -> [[Complex64; 2]; 2] {
    let a = 1.0 + zs * y / 2.0;
    [[a, zs], [y * (1.0 + zs * y / 4.0), a]]
}

/// The driving-point impedance with port 2 grounded, `B / D`, and its port Q.
/// Refused when anything is non-finite, so no JSON number turns into `null`.
fn grounded_port(zs: Complex64, y: Complex64) -> Result<(Complex64, f64), String> {
    let z = zs / (1.0 + zs * y / 2.0);
    let port_q = z.im / z.re;
    if !(zs.is_finite() && y.is_finite() && z.is_finite() && port_q.is_finite()) {
        return Err(
            "the two-port winding model produced a non-finite series impedance, shunt \
             admittance, driving-point impedance or port Q -- check for degenerate \
             conductor geometry"
                .to_string(),
        );
    }
    Ok((z, port_q))
}

/// The port's reference impedance, ohms; `number` is its 1-based port number.
fn reference_impedance(port: &PortRequest, number: usize) -> Result<f64, String> {
    let z0 = port
        .reference_impedance_ohm
        .unwrap_or(crate::contract::DEFAULT_PORT_REFERENCE_IMPEDANCE_OHM);
    if !z0.is_finite() || z0 <= 0.0 {
        return Err(format!(
            "port {number}'s reference_impedance_ohm must be positive and finite, got {z0}"
        ));
    }
    Ok(z0)
}

/// Fill the two-port winding model into a finished sweep. `points` carry the
/// full-wave impedance matrix and (with a stack) the substrate correction;
/// `shunt_sweep` is the layered shunt at the same frequencies.
///
/// Returns `Ok(None)` when `ports` does not address a lone series winding:
/// straight-line ports were resolved by `fullwave.rs`, which also rejected a
/// winding beside other conductors. Otherwise every point gains its
/// `s_parameters` and `winding_two_port`, and the summary is returned.
/// Errors (surfaced to Python as `ValueError`) name the condition the
/// request fails: no `dielectric_stack`, no `conductivity_s_per_m`, a
/// polygon-drawn winding, a port count other than two, a `position_um` on a
/// terminal port, an invalid reference impedance, or a sweep that is not
/// strictly ascending.
pub(crate) fn attach(
    points: &mut [FullWavePoint],
    conductors: &[ConductorRequest],
    ports: &[PortRequest],
    medium: Option<&LayeredMedium>,
    shunt_sweep: &[ShuntPoint],
) -> Result<Option<WindingTwoPortSummary>, String> {
    if ports.is_empty() || conductors.len() != 1 {
        // `fullwave.rs` resolved the straight-line ports and rejected a
        // winding beside other conductors; it also rejects ports on a lone
        // straight conductor, so a lone conductor reaching here is a winding.
        return Ok(None);
    }
    let conductor = &conductors[0];
    if ports.len() != 2 {
        return Err(format!(
            "the two-port winding model needs exactly two ports (got {}): port 1 is the \
             winding's start terminal and port 2 its end terminal",
            ports.len()
        ));
    }
    let mut z0_ohm = [0.0; 2];
    for (index, port) in ports.iter().enumerate() {
        let number = index + 1;
        if port.position_um.is_some() {
            return Err(format!(
                "port {number} sets position_um, but a winding's ports are its two terminals \
                 (port 1 the start of its traversal, port 2 its end) and take no position -- \
                 omit position_um"
            ));
        }
        z0_ohm[index] = reference_impedance(port, number)?;
    }
    if !conductor.polygons.is_empty() {
        return Err(format!(
            "conductor {:?} is drawn with polygon outlines: the two-port winding model \
             charges its shunt admittance on each outline's bounding box while its series \
             path reads the outlines, so it would combine two different geometries -- draw \
             the winding as boxes",
            conductor.name
        ));
    }
    let layout = geometry::classify_full_wave_bars(conductors)?;
    if layout.conductors[0].winding().is_none() {
        return Ok(None);
    }
    if medium.is_none() {
        return Err(
            "the two-port winding model needs a dielectric_stack: its shunt admittance and \
             return path are the stack's -- add the dielectric layers to the stackup (see \
             docs/cli/mom.md's \"Dielectric and substrate layers\")"
                .to_string(),
        );
    }
    let sigma = conductor.conductivity_s_per_m.ok_or_else(|| {
        format!(
            "conductor {:?}: the two-port winding model needs conductivity_s_per_m, which \
             sets its DC resistance and so its Q",
            conductor.name
        )
    })?;
    if !sigma.is_finite() || sigma <= 0.0 {
        return Err(format!(
            "conductor {:?}: conductivity_s_per_m must be positive, got {sigma}",
            conductor.name
        ));
    }
    // `summarize` reads neighbouring samples as neighbouring frequencies.
    if let Some(pair) = points
        .windows(2)
        .find(|pair| pair[1].frequency_hz <= pair[0].frequency_hz)
    {
        return Err(format!(
            "the two-port winding model needs frequencies_hz in strictly ascending order \
             (got {} after {}): its Q peak and self-resonance are read between neighbouring \
             samples",
            pair[1].frequency_hz, pair[0].frequency_hz
        ));
    }
    let path = layout.conductors[0]
        .winding()
        .expect("checked above: a lone winding");
    let r_dc_ohm = dc_resistance_ohm(path, sigma);
    let [z01, z02] = z0_ohm;

    const SHUNT_MISMATCH: &str =
        "the two-port winding model needs the layered shunt at every swept frequency";
    if points.len() != shunt_sweep.len() {
        return Err(SHUNT_MISMATCH.to_string());
    }
    let (mut frequencies_hz, mut grounded, mut qualities) = (Vec::new(), Vec::new(), Vec::new());
    for (point, shunt) in points.iter_mut().zip(shunt_sweep) {
        if point.frequency_hz != shunt.frequency_hz {
            return Err(SHUNT_MISMATCH.to_string());
        }
        let substrate = point
            .substrate_impedance_real_ohm
            .as_ref()
            .zip(point.substrate_impedance_imag_ohm.as_ref())
            .ok_or(
                "the two-port winding model needs the substrate correction at every swept \
                    frequency",
            )?;
        let zs = Complex64::new(
            r_dc_ohm + point.impedance_matrix_real_ohm[0][0] + substrate.0[0][0],
            point.impedance_matrix_imag_ohm[0][0] + substrate.1[0][0],
        );
        let y = Complex64::new(
            shunt.admittance_matrix_real_s[0][0],
            shunt.admittance_matrix_imag_s[0][0],
        );
        let (z, port_q) = grounded_port(zs, y)?;
        point.s_parameters = Some(crate::fullwave::abcd_to_s(&pi_abcd(zs, y), z01, z02));
        point.winding_two_port = Some(WindingTwoPort {
            series_impedance_real_ohm: zs.re,
            series_impedance_imag_ohm: zs.im,
            shunt_admittance_real_s: y.re,
            shunt_admittance_imag_s: y.im,
            driving_point_impedance_real_ohm: z.re,
            driving_point_impedance_imag_ohm: z.im,
            port_q,
        });
        frequencies_hz.push(point.frequency_hz);
        grounded.push(z);
        qualities.push(port_q);
    }
    Ok(Some(summarize(&frequencies_hz, &grounded, &qualities)))
}

/// The Q peak and self-resonance a sweep brackets (see module docs): the
/// largest `q` that exceeds both neighbours, and the first interval over
/// which `Im z` passes from positive to non-positive.
pub(crate) fn summarize(
    frequencies_hz: &[f64],
    z: &[Complex64],
    q: &[f64],
) -> WindingTwoPortSummary {
    let n = q.len();
    let mut peak: Option<usize> = None;
    for i in 1..n.saturating_sub(1) {
        if q[i].is_finite()
            && q[i] > q[i - 1]
            && q[i] > q[i + 1]
            && peak.is_none_or(|p| q[i] > q[p])
        {
            peak = Some(i);
        }
    }
    let resonance = (0..n.saturating_sub(1)).find(|&i| z[i].im > 0.0 && z[i + 1].im <= 0.0);
    WindingTwoPortSummary {
        sweep_min_hz: frequencies_hz.first().copied().unwrap_or(f64::NAN),
        sweep_max_hz: frequencies_hz.last().copied().unwrap_or(f64::NAN),
        port_q_peak: peak.map(|i| q[i]),
        port_q_peak_frequency_hz: peak.map(|i| frequencies_hz[i]),
        port_q_peak_bracket_hz: peak.map(|i| [frequencies_hz[i - 1], frequencies_hz[i + 1]]),
        self_resonant_frequency_hz: resonance.map(|i| {
            let (f0, f1) = (frequencies_hz[i], frequencies_hz[i + 1]);
            f0 + (f1 - f0) * (z[i].im / (z[i].im - z[i + 1].im))
        }),
        self_resonant_bracket_hz: resonance.map(|i| [frequencies_hz[i], frequencies_hz[i + 1]]),
    }
}

"""Two-port winding result of ``klt mom`` on a series winding (issue #10061).

The native solver (``native/mom/src/two_port.rs``) attaches the model to a
sweep whose ``ports`` address a lone series winding: each ``full_wave_sweep``
entry gains ``s_parameters`` and ``winding_two_port``, and the response gains
``winding_two_port_summary`` (the port-Q peak and the self-resonant frequency
the sweep brackets, or ``null`` for each when it does not). This module is
the contract's Python-side piece: the Touchstone comment lines that report
the port Q, its peak and the self-resonance with units and sweep coverage,
without touching the data layout. Kept out of ``mom.py``, which is at the
file-size ratchet's limit.
"""

from __future__ import annotations

from typing import Any

#: Significant digits of the quantities quoted in the comment lines. The
#: JSON carries the exact values; the comments are a courtesy.
_DIGITS = 6


def _coverage(summary: dict[str, Any], points: int) -> str:
    return (
        f"{summary['sweep_min_hz']:.{_DIGITS}g} to "
        f"{summary['sweep_max_hz']:.{_DIGITS}g} Hz, {points} points"
    )


def _reported(quantity: str, value: float, unit: str, bracket: list[float]) -> str:
    return (
        f"{quantity}: {value:.{_DIGITS}g} {unit}, bracketed by sweep samples at "
        f"{bracket[0]:.{_DIGITS}g} and {bracket[1]:.{_DIGITS}g} Hz"
    )


def _not_bracketed(quantity: str, coverage: str) -> str:
    return f"{quantity}: not bracketed by the sweep ({coverage}); not extrapolated"


def winding_touchstone_comments(report: dict[str, Any]) -> list[str]:
    """Touchstone comment lines for a two-port winding report (issue
    #10061); empty for every other report, whose text is unchanged.

    The lines name the terminals and the termination behind the one-port
    impedance, give the port Q at every swept frequency, and report the Q
    peak and the self-resonant frequency only where consecutive samples
    bracket them -- never an extrapolated value.
    """
    summary = report.get("winding_two_port_summary")
    if summary is None:
        return []
    points = [
        point
        for point in report.get("full_wave_sweep") or []
        if "winding_two_port" in point
    ]
    coverage = _coverage(summary, len(points))
    lines = [
        "winding two-port (issue #10061): port 1 is the winding's start terminal, "
        "port 2 its end terminal; Z is the driving-point impedance with port 2 "
        "grounded, port Q = Im Z / Re Z",
        f"port Q per frequency, dimensionless; sweep coverage {coverage}",
    ]
    lines += [
        f"port Q at {point['frequency_hz']:.{_DIGITS}g} Hz: "
        f"{point['winding_two_port']['port_q']:.{_DIGITS}g}"
        for point in points
    ]
    peak = summary["port_q_peak"]
    if peak is not None:
        lines.append(
            _reported(
                "port Q peak",
                peak,
                "dimensionless",
                summary["port_q_peak_bracket_hz"],
            )
        )
        lines.append(
            f"port Q peak frequency: "
            f"{summary['port_q_peak_frequency_hz']:.{_DIGITS}g} Hz"
        )
    else:
        lines.append(_not_bracketed("port Q peak", coverage))
    srf = summary["self_resonant_frequency_hz"]
    if srf is not None:
        lines.append(
            _reported(
                "self-resonant frequency (first Im Z crossing, inductive to "
                "capacitive)",
                srf,
                "Hz",
                summary["self_resonant_bracket_hz"],
            )
        )
    else:
        lines.append(_not_bracketed("self-resonant frequency", coverage))
    return lines

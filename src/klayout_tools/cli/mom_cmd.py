"""``klt mom`` command: serialise the Method-of-Moments capacitance report as
text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/mom.md`` for the full table):
    0 - solve succeeded, capacitance matrix returned
    1 - failed to run (bad file/spec, native extension not installed, a
        stackup entry matching no shapes, or a solver-level failure such as
        a singular potential-coefficient matrix); also returned when
        ``--touchstone`` is passed but the report has no S-parameters to
        export, or the destination path cannot be written -- returned by
        ``emit_error`` as ``output.ERROR_EXIT_CODE``
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand.)
"""

import argparse
import cmath

from ..mom import MomError, run_mom, write_touchstone_s2p
from .output import emit_error, emit_success


def run(args: argparse.Namespace) -> int:
    try:
        report = run_mom(args.file, args.spec, top=args.top)
    except MomError as exc:
        return emit_error("mom", str(exc), args.format)

    # Optional Touchstone (.s2p) export (issue #1518) -- a courtesy side
    # artifact independent of --format, same convention `klt trajectory`'s
    # --plot uses. A missing-S-parameters report or a write failure is an
    # application error, same exit code as any other MomError.
    if args.touchstone is not None:
        try:
            touchstone_text = write_touchstone_s2p(report)
        except MomError as exc:
            return emit_error("mom", str(exc), args.format)
        try:
            with open(args.touchstone, "w", encoding="utf-8") as handle:
                handle.write(touchstone_text)
        except OSError as exc:
            return emit_error(
                "mom",
                f"could not write Touchstone output to '{args.touchstone}': {exc}",
                args.format,
            )

    emit_success(report, args.format, lambda payload: _print_text(payload, args))
    return 0


def _print_matrix(conductors: list, matrix: list, name_width: int, unit: str) -> None:
    header = " " * name_width + "  " + "  ".join(name.rjust(12) for name in conductors)
    print()
    print(header)
    for name, row in zip(conductors, matrix, strict=True):
        cells = "  ".join(f"{value:12.6g}" for value in row)
        print(f"{name.ljust(name_width)}  {cells}")
    print(f"({unit})")


def _print_inductance(report: dict, conductors: list[str], name_width: int) -> None:
    if "inductance_matrix_nh" not in report:
        return
    print()
    print(f"filament_size_um: {report['filament_size_um']}")
    print(f"filament_count: {report['filament_count']}")
    _print_matrix(conductors, report["inductance_matrix_nh"], name_width, "nanohenries")
    print()
    print("resistance (ohms):")
    for name, r in zip(conductors, report["resistance_ohm"], strict=True):
        print(f"  {name.ljust(name_width)}  {r:.6g}")


def _print_full_wave_sweep(report: dict) -> None:
    if "full_wave_sweep" not in report:
        return
    print()
    print(f"segment_size_um: {report['segment_size_um']}")
    print(f"full_wave_segment_count: {report['full_wave_segment_count']}")
    print("full-wave sweep:")
    has_line = bool(report["full_wave_sweep"]) and (
        report["full_wave_sweep"][0].get("characteristic_impedance_real_ohm")
        is not None
    )
    for point in report["full_wave_sweep"]:
        line = f"  {point['frequency_hz']:.6g} Hz"
        if has_line:
            z0 = complex(
                point["characteristic_impedance_real_ohm"],
                point["characteristic_impedance_imag_ohm"],
            )
            line += (
                f"  Z0={z0.real:.6g}{z0.imag:+.6g}j ohm"
                f"  alpha={point['attenuation_np_per_m']:.6g} Np/m"
                f"  beta={point['phase_rad_per_m']:.6g} rad/m"
            )
        s = point.get("s_parameters")
        if s is not None:
            s11 = complex(s["s11_real"], s["s11_imag"])
            s21 = complex(s["s21_real"], s["s21_imag"])
            line += (
                f"  S11={abs(s11):.4g}∠{cmath.phase(s11):+.4g}rad"
                f"  S21={abs(s21):.4g}∠{cmath.phase(s21):+.4g}rad"
            )
        w = point.get("winding_two_port")
        if w is not None:
            line += f"  port_Q={w['port_q']:.6g}"
        print(line)
    summary = report.get("winding_two_port_summary")
    if summary is not None:
        # A two-port winding report (issue #10061): what the sweep bracketed.
        peak = _bracketed(summary["port_q_peak"], summary["port_q_peak_frequency_hz"])
        srf = _bracketed(summary["self_resonant_frequency_hz"], None)
        print(f"  port Q peak: {peak}")
        print(f"  self-resonant frequency: {srf}")


def _bracketed(value: float | None, frequency_hz: float | None) -> str:
    """One line of the two-port winding summary: the value and its frequency,
    or that the sweep did not bracket it (never an extrapolated value)."""
    if value is None:
        return "not bracketed by the sweep"
    if frequency_hz is None:
        return f"{value:.6g} Hz"
    return f"{value:.6g} at {frequency_hz:.6g} Hz"


def _print_text(report: dict, args: argparse.Namespace) -> None:
    print(f"file: {report['file']}")
    print(f"spec: {report['spec']}")
    print(f"background_permittivity: {report['background_permittivity']}")
    print(f"panel_size_um: {report['panel_size_um']}")
    print(f"panel_count: {report['panel_count']}")

    if "stackup_from_pdk" in report:
        derived = report["stackup_from_pdk"]
        print(
            f"stackup_from_pdk: pdk={derived['pdk']} corner={derived['corner']} "
            f"conductors={[c['conductor'] for c in derived['conductors']]}"
        )

    conductors = report["conductors"]
    matrix = report["capacitance_matrix_ff"]
    print(f"conductors: {len(conductors)}")
    if not conductors:
        return

    name_width = max(len("conductor"), max(len(name) for name in conductors))
    _print_matrix(conductors, matrix, name_width, "femtofarads")

    for point in report.get("shunt_sweep", []):
        print(f"\nlayered shunt at {point['frequency_hz']:.6g} Hz")
        for field, unit in (
            ("capacitance_matrix_real_ff", "Re C*, fF"),
            ("capacitance_matrix_imag_ff", "Im C*, fF"),
            ("admittance_matrix_real_s", "Re Y, S"),
            ("admittance_matrix_imag_s", "Im Y, S"),
        ):
            _print_matrix(conductors, point[field], name_width, unit)

    _print_inductance(report, conductors, name_width)

    if "ports" in report:
        print()
        print("ports:")
        for i, port in enumerate(report["ports"], start=1):
            # A winding's terminal ports (issue #10061) carry no position.
            position = port.get("position_um")
            where = (
                f"position_um={position:.6g}"
                if position is not None
                else "winding terminal"
            )
            print(
                f"  port {i}: {where}  "
                f"reference_impedance_ohm={port['reference_impedance_ohm']:.6g}"
            )

    _print_full_wave_sweep(report)

    warnings = report["warnings"]
    if warnings:
        print()
        print("warnings:")
        for warning in warnings:
            print(f"  {warning}")

    if args.touchstone is not None:
        print()
        print(f"touchstone written to {args.touchstone}")

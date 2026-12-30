"""Small place-and-route hint strings split out of ``place_and_route.py`` and
``place_and_route_request.py`` to keep those files' size ceilings from growing
(issue #4914, issue #5577), a few short route-stage Tcl emitters, and the
antenna-repair failure context of a route stage (issue #10015)."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from typing import Any

from ._tcl import tcl_literal
from .place_and_route_base import (
    _ANTENNA_CANDIDATES_BEGIN,
    _ANTENNA_CANDIDATES_END,
    _ANTENNA_CANDIDATES_FAILED,
    _CONGESTION_REPORT_VAR,
)
from .place_and_route_detour import detour_lines
from .place_and_route_progress import route_operation_lines
from .place_and_route_reports import parse_global_route_congestion


def null_unconstrained_fmax(entry: dict[str, Any]) -> None:
    """Null ``fmax_mhz`` in place when the design is unconstrained (#4914)."""
    if entry["timing_status"] == "unconstrained" and "fmax_mhz" in entry:
        entry["fmax_mhz"] = None


def make_tracks_lines(floorplan: dict[str, Any]) -> list[str]:
    tracks = floorplan.get("tracks")
    if not tracks:
        return ["make_tracks"]
    return [
        f"make_tracks {t['layer']} -x_offset {t['x_offset_um']} "
        f"-x_pitch {t['x_pitch_um']} -y_offset {t['y_offset_um']} "
        f"-y_pitch {t['y_pitch_um']}"
        for t in tracks
    ]


def _global_route_congestion_flags(
    iterations: int | None, allow_congestion: bool
) -> str:
    """Opt-in ``global_route`` congestion flags, each omitted by default
    (issue #4716). Returns a string with a leading space per flag, or ``""``."""
    flags = ""
    if iterations is not None:
        flags += f" -congestion_iterations {iterations}"
    if allow_congestion:
        flags += " -allow_congestion"
    return flags


def global_route_lines(
    output_dir: str,
    hdl_toplevel: str,
    critical_nets_percentage: int | None,
    congestion_iterations: int | None,
    allow_congestion: bool,
) -> list[str]:
    """Set the report path variable and emit the ``global_route`` call.

    ``-critical_nets_percentage`` (issue #939, native-routing survey section
    4.1; see ``place_and_route_script``'s module docstring, "Timing-driven
    global routing + bounded antenna-repair iteration") weights that
    percentage of worst-slack nets as timing-critical during
    congestion-removal; unset is ``global_route``'s own default. ``-verbose``
    (#2994) prints the per-layer congestion table and
    ``-congestion_report_file`` (#5313) the per-GCell violation list the
    response's ``congestion`` block scrapes; neither changes routing results.

    Issue #10015: the report path is passed as a Tcl *variable*, set on the
    first line, not as a literal command word.
    ``GlobalRouter::setCongestionReportFile`` (OpenROAD
    26Q3-1510-g6cb3f2b704, ``src/grt/src/GlobalRouter.cpp``) stores the
    argument's ``const char*`` without copying it, and every
    ``repair_antennas`` pass re-runs global routing incrementally and calls
    ``saveCongestion()``, which dereferences that pointer. A literal word is
    released once ``global_route`` returns, so the later read saw freed
    bytes: an empty path (no report written) or garbage (``[ERROR ODB-0269]
    Unable to open <bytes> to write markers``). A ``set`` variable holds the
    Tcl object, so the aliased string lives until the script ends.

    Issue #11564: the call, with its detour branch, sits between flushed
    boundaries naming ``global_route``.
    """
    flags = ""
    if critical_nets_percentage:
        flags += f" -critical_nets_percentage {critical_nets_percentage}"
    flags += _global_route_congestion_flags(congestion_iterations, allow_congestion)
    call = f"global_route -verbose -congestion_report_file ${_CONGESTION_REPORT_VAR}"
    report = tcl_literal(
        os.path.join(output_dir, f"{hdl_toplevel}_route_congestion.rpt")
    )
    return [
        f"set {_CONGESTION_REPORT_VAR} {report}",
        *route_operation_lines("global_route", detour_lines(call, flags)),
    ]


def grt_hint(stage: str, streams: str, stdout: str) -> str | None:
    """``None``, or a congestion summary for a ``GRT-0116`` route failure
    (issue #5122).

    Names the worst-overflow layer and the total overflow from the
    ``GRT-0096`` table when it is in the captured stdout; otherwise points
    at ``route_allow_congestion`` so the caller can get the per-layer table.
    """
    if stage != "route" or "GRT-0116" not in streams:
        return None
    congestion = parse_global_route_congestion(stdout)
    if congestion is None:
        return (
            "no per-layer congestion table was captured; retry with "
            "`route_allow_congestion: true` to get the per-layer overflow table"
        )
    layers = congestion["overflow_per_layer"]
    worst = max(layers, key=lambda name: layers[name]["total_overflow"])
    return (
        f"global-route congestion: total overflow {congestion['total_overflow']} "
        f"(max H {congestion['max_horizontal_overflow']} / "
        f"max V {congestion['max_vertical_overflow']}); worst layer {worst} "
        f"with overflow {layers[worst]['total_overflow']}"
    )


def pin_access_hint(stage: str, streams: str, warnings: Sequence[str]) -> str | None:
    """``None``, or the pre-flight's pin-access warning when a ``route``
    stage failed with ``DRT-0218`` and the pre-flight had flagged an
    excluded-access risk (issue #10010).

    Either alone is not a diagnosis -- an excluded pin shape does not prove
    a net fails to route, and ``DRT-0218`` has other causes -- so the hint
    is attached only when both pieces of evidence are present, and says
    "possible". ``warnings`` is the run's slice from
    :mod:`klayout_tools.place_and_route_pin_access`; with no risk flagged
    it is empty and the error message is byte-identical to a pre-#10010 one.
    """
    if stage != "route" or not warnings or "DRT-0218" not in streams:
        return None
    return f"possible DRT-0218 cause, flagged at pre-flight: {warnings[0]}"


#: The bare trailer a sourced OpenROAD script leaves once one of its commands
#: has failed, e.g. ``Error: pnr_top_route.tcl, 18 GRT-0232``: the script's
#: own file name, the 1-based line of the failing command and the engine's
#: error code. Verified live against OpenROAD 26Q3-1510-g6cb3f2b704, which
#: prints it on stdout; both streams are searched regardless.
_TCL_ERROR_LINE_RE = re.compile(r"^Error:\s*(\S+),\s*(\d+)\s+(\S+)", re.MULTILINE)

_REPAIR_PASS_LINE_RE = re.compile(
    r"^KLT_ANTENNA_REPAIR_PASS pass=(\d+) of (\d+)\s*$", re.M
)

#: One report header per antenna-violating net in `check_antennas -verbose`.
_CANDIDATE_NET_RE = re.compile(r"^Net: (\S+)\s*$", re.MULTILINE)

_CANDIDATE_COUNT_RE = re.compile(r"Found (\d+) net violations")

_REPAIR_STEP = "repair_antennas"
_REROUTE_STEP = "detailed_route"

#: Candidate nets named inline in the hint before ``(+N more)`` takes over.
_HINT_NET_LIMIT = 20


def _failing_script_line(stdout: str, stderr: str, script_name: str) -> int | None:
    """The 1-based line of the failing command in ``script_name``, from the
    last bare ``Error:`` trailer naming it on either stream; ``None`` without
    one. A trailer naming any other file (a nested Tcl proc's own) is not this
    script's line and is ignored."""
    trailers = [
        match
        for stream in (stdout, stderr)
        for match in _TCL_ERROR_LINE_RE.finditer(stream)
        if match[1] == script_name
    ]
    return int(trailers[-1][2]) if trailers else None


def _guarded_command_line(lines: list[str], reported: int, stdout: str) -> int:
    """OpenROAD can locate an error at the closing brace of a Tcl 'if'.
    Its last flushed boundary identifies a command only while it is active."""
    if not 1 <= reported <= len(lines) or lines[reported - 1] != "}":
        return reported
    boundaries = re.findall(r"^KLT_ROUTE_OP_(BEGIN|END) (\S+) t=\d+$", stdout, re.M)
    if boundaries and boundaries[-1][0] == "BEGIN":
        operation = boundaries[-1][1]
        marker = f'puts "KLT_ROUTE_OP_BEGIN {operation} t=[clock seconds]"'
        # route_operation_lines emits the marker, flush stdout, then the call.
        if marker in lines[:reported]:
            return lines.index(marker) + 3
    return reported


def _repair_loop_step(
    script_lines: list[str], line_number: int
) -> tuple[str, str, int, int] | None:
    """``(step, diode_cell, pass_index, pass_count)`` for the 1-based
    ``line_number`` of a route script when it is a call *inside* the
    antenna-repair loop -- a ``repair_antennas <diode> [-ratio_margin m]``
    call (``diode_cell`` is the cell alone, issue #11366), or the
    ``detailed_route`` reroute that follows one; ``None`` for every other
    line, so a failure elsewhere keeps its existing diagnostics."""
    if not 1 <= line_number <= len(script_lines):
        return None
    repairs = [line for line in script_lines if line.startswith(_REPAIR_STEP + " ")]
    if not repairs:
        return None
    command = script_lines[line_number - 1]
    passes_before = sum(
        1
        for line in script_lines[: line_number - 1]
        if line.startswith(_REPAIR_STEP + " ")
    )
    if command.startswith(_REPAIR_STEP + " "):
        ordinal = passes_before
        step = _REPAIR_STEP
    elif passes_before and command.startswith(_REROUTE_STEP + " "):
        ordinal = passes_before - 1
        step = _REROUTE_STEP
    else:
        return None
    # A checkpoint resume can begin at repair pass 2 or later.
    first = next(
        (
            int(m[1])
            for line in script_lines
            if (m := re.match(r'puts "KLT_ROUTE_OP_BEGIN repair_antennas:(\d+) ', line))
        ),
        1,
    )
    return step, repairs[ordinal].split()[1], first + ordinal, first + len(repairs) - 1


def _repair_candidates(
    stdout: str, pass_index: int
) -> tuple[list[str] | None, int | None]:
    """``(nets, violation_count)`` from the last ``check_antennas -verbose``
    candidates block of antenna-repair pass ``pass_index``: the nets in report
    order, deduplicated, and the engine's own ``Found N net violations``
    count. Both ``None`` when that pass left no block."""
    nets: list[str] | None = None
    count: int | None = None
    for chunk in stdout.split(_ANTENNA_CANDIDATES_BEGIN)[1:]:
        body = chunk.partition(_ANTENNA_CANDIDATES_END)[0]
        pass_line = _REPAIR_PASS_LINE_RE.search(body)
        if pass_line is None or int(pass_line[1]) != pass_index:
            continue
        if f"\n{_ANTENNA_CANDIDATES_FAILED}" in body:
            nets, count = None, None
            continue
        nets = list(dict.fromkeys(_CANDIDATE_NET_RE.findall(body)))
        count_line = _CANDIDATE_COUNT_RE.search(body)
        count = int(count_line[1]) if count_line else None
        if not nets and count != 0:
            nets = None
    return nets, count


def antenna_repair_failure(
    stage: str,
    script_lines: list[str] | None,
    script_path: str | None,
    completed: Any,
) -> dict[str, Any] | None:
    """The antenna-repair context of a route stage that exited nonzero inside
    its repair loop (issue #10015), else ``None``.

    OpenROAD's ``repair_antennas`` re-runs global routing incrementally and
    can fail there with an opaque error -- ``GRT-0232`` congestion, or
    ``ODB-0269`` from re-saving the congestion report -- that names neither
    the step nor a net. The failing step comes from the engine's own
    ``Error: <script>, <line> <code>`` trailer, mapped through the generated
    ``script_lines`` (``script_path`` names the script the trailer must
    name); the nets come from the ``check_antennas -verbose`` block that
    precedes each pass (:func:`antenna_candidate_lines`). The engine reports
    the *set* of antenna-violating nets entering the pass, never which one
    failed, so ``candidate_nets`` is evidence to narrow a fix, not a
    verdict: ``None`` when that pass left no block. Any other stage, or a
    failure outside the loop (initial ``global_route``/``detailed_route``),
    returns ``None`` and leaves the error envelope untouched.

    ``completed`` is the stage's ``OpenRoadResult``, duck-typed: only its
    ``stdout`` and ``stderr`` are read, so any object exposing them serves.
    """
    if stage != "route" or not script_lines or script_path is None:
        return None
    stdout, stderr = completed.stdout or "", completed.stderr or ""
    line_number = _failing_script_line(stdout, stderr, os.path.basename(script_path))
    if line_number is None:
        return None
    line_number = _guarded_command_line(script_lines, line_number, stdout)
    step = _repair_loop_step(script_lines, line_number)
    if step is None:
        return None
    failed_step, diode_cell, pass_index, pass_count = step
    nets, count = _repair_candidates(stdout, pass_index)
    return {
        "failed_step": failed_step,
        "pass_index": pass_index,
        "pass_count": pass_count,
        "diode_cell": diode_cell,
        "script_line": line_number,
        "command": script_lines[line_number - 1].strip(),
        "candidate_nets": nets,
        "candidate_violation_count": count,
    }


def antenna_repair_hint(context: dict[str, Any] | None) -> str | None:
    """The ``--`` clause naming a failed antenna-repair pass (issue #10015),
    or ``None`` without one."""
    if context is None:
        return None
    if context["failed_step"] == _REPAIR_STEP:
        where = f"`{context['command']}`, which re-runs global routing incrementally,"
    else:
        where = "the `detailed_route` reroute that closes the pass,"
    nets = context["candidate_nets"]
    if nets is None:
        named = "no pre-pass antenna check was captured"
    elif not nets:
        named = "the pre-pass antenna check reported no violating nets"
    else:
        shown = ", ".join(nets[:_HINT_NET_LIMIT])
        if len(nets) > _HINT_NET_LIMIT:
            shown += f" (+{len(nets) - _HINT_NET_LIMIT} more)"
        named = (
            "the antenna-violating nets entering the pass were (candidates; "
            f"the engine reports the set, not which one failed): {shown}"
        )
    return (
        f"antenna repair pass {context['pass_index']} of {context['pass_count']} "
        f"failed in {where} {named}; `max_antenna_repair_iterations: 0` skips "
        f"repair, leaving antenna violations in place"
    )


#: Appended to ``place_and_route_request.py``'s netlist-not-found error: how
#: ``klt synthesize`` lays out its netlist and the stable-path alternative.
NETLIST_HINT = (
    "klt synthesize writes its netlist under a per-run directory "
    ".klt/synthesize/<run_id>/ unless its request sets outputs.dir, "
    "which gives the netlist a stable path"
)

"""Which nets and pins violate antenna rules after the ``"route"`` stage
(issue #11119), and the repair pass's ratio margin (issue #11366).

The route script's final ``check_antennas`` -- after the repair loop -- writes
``-report_file``: one block per violating net, then per gate pin, then per
layer with an antenna rule. Without ``-verbose`` only violating nets are
written, but every checked ratio of such a net is, so only the lines marked
``(VIOLATED)`` become entries. Grammar as printed by OpenROAD
``26Q3-1510-g6cb3f2b704`` (``src/ant/src/AntennaChecker.cc``; fixtures under
``tests/fixtures/place_and_route/``)::

    Net: n1
      Pin:   u_t/A (sky130_fd_sc_hd__inv_1)
        Layer: met1
          Partial area ratio:  491.07
          Required ratio:  400.00 (Side area) (VIOLATED)

Parsing is strict: any line outside that grammar makes the whole list
``None``, because a partial list reads exactly like a complete one. The
report file itself is retained either way. ``check_antennas`` does not
evaluate a layer's cumulative-area ratio once its partial-area ratio has
failed, so the list carries the checks the engine ran, not all that could fail.
"""

from __future__ import annotations

import os
import re
from typing import Any

from ._jsonnum import is_int
from ._tcl import tcl_literal
from .place_and_route_base import (
    _ANTENNA_VIOLATIONS_BEGIN,
    _ANTENNA_VIOLATIONS_END,
    PlaceAndRouteError,
)
from .place_and_route_cell_libraries import _ANTENNA_DIODE_CELLS
from .place_and_route_detour import reroute_detour_lines
from .place_and_route_progress import route_operation_lines

#: The response keys this module produces, ``"route"`` stage onward.
RESPONSE_KEYS = (
    "antenna_violations",
    "antenna_violation_entry_count",
    "antenna_report_path",
)

#: Most entries the response lists inline; the report file holds every one.
ANTENNA_VIOLATION_LIMIT = 100

_NET_RE = re.compile(r"Net: (?P<net>\S.*?)\s*")
# Instance names may be hierarchical, so the pin is what follows the last `/`.
_PIN_RE = re.compile(r"  Pin:\s+(?P<instance>.+)/(?P<pin>[^/]+?) \([^()]+\)\s*")
_LAYER_RE = re.compile(r"    Layer: (?P<layer>\S+)\s*")
_RATIO_RE = re.compile(
    r"      (?:Partial|Cumulative) area ratio:\s*(?P<ratio>\d+(?:\.\d+)?)\s*"
)
_LIMIT_RE = re.compile(
    r"      Required ratio:\s*(?P<limit>\d+(?:\.\d+)?) \((?P<label>[^()]+)\)"
    r"\s*(?P<violated>\(VIOLATED\))?\s*"
)

#: The engine's label for a required ratio -> the response's ``check`` name.
_CHECKS = {
    "Gate area": "partial_area",
    "Side area": "partial_side_area",
    "Cumulative area": "cumulative_area",
    "Cumulative side area": "cumulative_side_area",
}


def antenna_report_path(output_dir: str, hdl_toplevel: str) -> str:
    """Where the route script writes the post-repair antenna report."""
    return os.path.join(output_dir, f"{hdl_toplevel}_route_antenna.rpt")


def antenna_check_lines(
    output_dir: str, hdl_toplevel: str, *, guarded: bool = False
) -> list[str]:
    """The ``"route"`` stage runs this right after `repair_antennas`'s own
    reroute -- reports the post-repair antenna-violation count via
    `check_antennas`'s own stdout summary line ("Found N net violations."),
    isolated the same `puts` marker way the setup/hold blocks are.
    `-report_file` writes the per-pin detail to
    :func:`antenna_report_path`, cleared first so a rerun cannot read
    yesterday's.

    ``--eco`` (issue #11829) runs it too, ``guarded``: a ``check_antennas``
    that raises is caught, so it leaves the count unmeasured instead of
    failing a repair whose artifacts are fine."""
    report = tcl_literal(antenna_report_path(output_dir, hdl_toplevel))
    check = f"check_antennas -report_file {report}"
    checked = [check]
    if guarded:
        checked = [
            "if {[catch {",
            f"  {check}",
            "} klt_antenna_msg]} {",
            '  puts "klt: check_antennas failed: $klt_antenna_msg"',
            "}",
        ]
    return [
        f"file delete -force {report}",
        f'puts "{_ANTENNA_VIOLATIONS_BEGIN}"',
        *checked,
        f'puts "{_ANTENNA_VIOLATIONS_END}"',
    ]


def _excess(entry: dict[str, Any]) -> float:
    return entry["ratio"] / entry["limit"] if entry["limit"] else float("inf")


def parse_antenna_report(text: str) -> list[dict[str, Any]] | None:
    """Every violated ratio in one ``check_antennas -report_file`` report,
    worst (largest ``ratio / limit``) first; ``[]`` for an empty report and
    ``None`` for one that is not entirely in the expected format."""
    entries: list[dict[str, Any]] = []
    # The block the cursor is in; each level resets the ones below it.
    net = layer = ""
    gate: dict[str, str] = {}
    ratio: float | None = None
    for line in text.splitlines():
        if not line.strip():
            continue
        if match := _NET_RE.fullmatch(line):
            net, gate, layer, ratio = match["net"], {}, "", None
        elif net and (match := _PIN_RE.fullmatch(line)):
            gate, layer, ratio = match.groupdict(), "", None
        elif gate and (match := _LAYER_RE.fullmatch(line)):
            layer, ratio = match["layer"], None
        elif layer and (match := _RATIO_RE.fullmatch(line)):
            ratio = float(match["ratio"])
        elif ratio is not None and (match := _LIMIT_RE.fullmatch(line)):
            if match["label"] not in _CHECKS:
                return None
            if match["violated"]:
                entries.append(
                    {
                        "net": net,
                        **gate,
                        "layer": layer,
                        "check": _CHECKS[match["label"]],
                        "ratio": ratio,
                        "limit": float(match["limit"]),
                    }
                )
            ratio = None
        else:
            return None
    entries.sort(
        key=lambda e: (
            -_excess(e),
            e["net"],
            e["instance"],
            e["pin"],
            e["layer"],
            e["check"],
        )
    )
    return entries


def _read_entries(
    path: str, violating_net_count: int | None
) -> list[dict[str, Any]] | None:
    """Every entry of the report at ``path``, or ``None`` when the report is
    unreadable or unparseable, or the nets it names do not number exactly
    ``violating_net_count`` (an unknown count included)."""
    try:
        with open(path, encoding="utf-8") as handle:
            entries = parse_antenna_report(handle.read())
    except (OSError, UnicodeDecodeError):
        return None
    if entries is not None and len({e["net"] for e in entries}) != violating_net_count:
        return None
    return entries


def violating_nets(
    output_dir: str, hdl_toplevel: str, violating_net_count: int | None
) -> list[str] | None:
    """Every violating net's name, sorted and never capped; ``None`` exactly
    when :func:`antenna_fields` lists no violations."""
    path = antenna_report_path(output_dir, hdl_toplevel)
    entries = _read_entries(path, violating_net_count)
    return None if entries is None else sorted({e["net"] for e in entries})


def antenna_fields(
    output_dir: str, hdl_toplevel: str, violating_net_count: int | None
) -> dict[str, Any]:
    """The route stage's ``antenna_violations``,
    ``antenna_violation_entry_count`` and ``antenna_report_path``.

    ``violating_net_count`` is ``antenna_violation_count``, read from the same
    ``check_antennas`` run. The list is ``None`` -- never ``[]`` or partial --
    when that count is unknown, the report is unreadable or unparseable, or
    the nets it names do not number exactly that count.
    """
    path = antenna_report_path(output_dir, hdl_toplevel)
    entries = _read_entries(path, violating_net_count)
    return {
        "antenna_violations": (
            None if entries is None else entries[:ANTENNA_VIOLATION_LIMIT]
        ),
        "antenna_violation_entry_count": None if entries is None else len(entries),
        "antenna_report_path": path if os.path.isfile(path) else None,
    }


def retained_artifacts(output_dir: str, stage: dict[str, Any]) -> list[str]:
    """Include the report in checkpoint validation before reusing its path."""
    path = stage.get("antenna_report_path")
    return [] if path is None else [os.path.relpath(path, output_dir)]


#: Upper bound on ``request.antenna_repair_ratio_margin``. OpenROAD's own
#: ``repair_antennas -ratio_margin`` accepts ``0 <= m < 100`` and otherwise
#: only *warns* (``GRT-215``) and runs on, so the request refuses it instead
#: (``src/grt/src/GlobalRouter.tcl``, ``26Q3-1510-g6cb3f2b704``).
RATIO_MARGIN_CAP = 99


def validate_ratio_margin(value: Any) -> int:
    """Optional ``request.antenna_repair_ratio_margin`` (issue #11366), the
    percentage by which each ``repair_antennas`` pass lowers every LEF
    antenna ratio limit before deciding which nets get a protection cell.
    ``None`` (omitted) is ``0``: no flag, the Tcl unchanged."""
    if value is None:
        return 0
    if not is_int(value):
        raise PlaceAndRouteError(
            "request.antenna_repair_ratio_margin must be an integer"
        )
    if not (0 <= value <= RATIO_MARGIN_CAP):
        raise PlaceAndRouteError(
            "request.antenna_repair_ratio_margin must be between 0 and "
            f"{RATIO_MARGIN_CAP}"
        )
    return value


def _antenna_diode_absent(library: dict[str, Any] | None) -> bool:
    """True when the request states ``library.antenna_diode: null`` (#4274)."""
    return library is not None and library.get("antenna_diode", ()) is None


def _route_diode_cell(cell_library: str, library: dict[str, Any] | None) -> str | None:
    """The antenna-repair diode master, or ``None`` when the library has none."""
    if _antenna_diode_absent(library):
        return None
    if library is not None and "antenna_diode" in library:
        return library["antenna_diode"][0]

    return _ANTENNA_DIODE_CELLS[cell_library][0]


def _repair_iterations(diode_cell: str | None, requested: int) -> int:
    """Antenna-repair iterations to emit: 0 when there is no diode to insert."""
    return 0 if diode_cell is None else requested


def final_pass(
    cell_library: str, library: dict[str, Any] | None, requested: int
) -> int:
    """The index of the route stage's last ``detailed_route`` pass: the
    number of repair reroutes it emits, ``0`` without a diode (issue #11979:
    what both the script and its checkpoint bookkeeping need)."""
    return _repair_iterations(_route_diode_cell(cell_library, library), requested)


def repair_antennas_call(diode_cell: str, ratio_margin: int) -> str:
    """The route script's ``repair_antennas`` line: the diode cell, then
    ``-ratio_margin`` when the request sets one (issue #11366)."""
    call = f"repair_antennas {diode_cell}"
    if ratio_margin:
        call += f" -ratio_margin {ratio_margin}"
    return call


def repair_pass_lines(diode_cell: str, ratio_margin: int, pass_index: int) -> list[str]:
    """Repair pass ``pass_index`` of the route script: the
    :func:`repair_antennas_call` between flushed boundaries naming it, then
    the detour recheck that precedes its reroute (issue #11564)."""
    return [
        *route_operation_lines(
            f"repair_antennas:{pass_index}",
            [repair_antennas_call(diode_cell, ratio_margin)],
        ),
        *reroute_detour_lines(),
    ]


def check_ratio_margin_repair(
    ratio_margin: int, repair_iterations: int, diode_absent: bool
) -> None:
    """Refuse a margin no ``repair_antennas`` pass could apply (issue
    #11366): a margin with ``max_antenna_repair_iterations: 0`` or with
    ``library.antenna_diode: null`` would otherwise be silently ignored."""
    if not ratio_margin or (repair_iterations and not diode_absent):
        return
    if diode_absent:
        why = (
            "request.library.antenna_diode is null (the library has no "
            "antenna diode), so repair_antennas is not called"
        )
    else:
        why = (
            "request.max_antenna_repair_iterations is 0, so no repair_antennas "
            "pass runs"
        )
    raise PlaceAndRouteError(
        f"request.antenna_repair_ratio_margin ({ratio_margin}) cannot be "
        f"applied: {why}; omit it, or make antenna repair run"
    )

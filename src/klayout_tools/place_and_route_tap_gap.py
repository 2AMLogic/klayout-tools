"""Tap-cell gap pre-flight for ``klt place-and-route`` (issue #10883).

A ``request.power`` run inserts its tap cells at the end of the ``floorplan``
stage, before anything is placed, and from then on they are fixed in every
row. The repair passes that follow -- ``repair_design``, ``repair_timing``
and ``clock_tree_synthesis`` -- may still select any master of the library,
but a master wider than the gap between two neighbouring tap cells no longer
fits between them. The legalizer can then end with ``[WARNING DPL-0701]
NegotiationLegalizer did not fully converge`` and ``check_placement`` shows
the cell overlapping a ``TAPCELL_`` instance; since #9782 that fails the run
at the ``place`` stage.

On both gf180mcu 5 V libraries the built-in ``tapcell -distance 15`` leaves
a 28 um gap. ``gf180mcu_fd_sc_mcu9t5v0`` has eight masters wider than it
(``buf_20``, ``bufz_16``, ``clkbuf_20``, ``invz_12``, ``invz_16``,
``oai222_4``, ``oai33_4``, ``sdffrsnq_4``) and ``gf180mcu_fd_sc_mcu7t5v0``
the same set plus ``sdffsnq_4``. A mapped netlist can already contain these
masters before any repair pass runs.

The gap mirrors OpenROAD's own ``Tapcell::placeTapcells``
(``openroad/tap/src/tapcell.cpp``, read at ``master`` on 2026-12-24). In
every row that is not on the core's top or bottom edge::

    pitch = tap_width * floor(2 * dist / tap_width)

with ``dist`` the ``-distance`` in database units and the floor taken over
integers, so the pitch is a whole number of tap-cell widths. Edge rows use
``floor(dist / tap_width)`` instead, a smaller pitch, so the interior-row
pitch is the widest gap any row has and the one that can clear a master. The
clear gap is ``pitch - tap_width``. The same arithmetic in database units
is kept here rather than micrometres, because the floor is what ``-distance
15`` on a 1.12 um tap turns into 26 (29.12 um), not 27.

Confirmed on the installed OpenROAD ``26Q3-1510-g6cb3f2b704`` by placing
real tap cells on a 300 um core and reading their positions back, 2026-12-24:

===========  =====  =====  ======  ===================  ==============
Library      Site   Tap    dist    Interior-row pitch   Edge-row pitch
===========  =====  =====  ======  ===================  ==============
gf180mcu 9t  0.56   1.12   15      29.12                14.56
gf180mcu 9t  0.56   1.12   14.55   28                   13.44
gf180mcu 9t  0.56   1.12   20      39.2                 19.04
gf180mcu 9t  0.56   1.12   29.68   59.36                29.12
gf180mcu 7t  0.56   1.12   15      29.12                14.56
gf180mcu 7t  0.56   1.12   30      59.36                29.12
sky130hd     0.46   0.46   14      27.6                 13.8
sky130hd     0.46   0.46   13.5    26.68                13.34
===========  =====  =====  ======  ===================  ==============

Every row of that table equals the formula above. Interior rows are
staggered by half the pitch and every other row is flipped, so read positions
back by instance bounding box: grouping by instance origin merges a flipped
row with the row above it and reads half the pitch.
``tests/test_place_and_route_tap_gap_live.py`` repeats the measurement. With
an end-cap master (both gf180mcu libraries) no row has a free span wider than
the gap. Without one (sky130hd) a staggered row starts with a span as wide as
the pitch. On the real LEFs of the
same open_pdks install (``f6eeac7dad08``) the pre-flight names exactly the
eight and nine masters above and, for sky130hd, none (no ``sky130_fd_sc_hd``
master is wider than its 27.14 um gap), so an unaffected request's
``warnings`` array is unchanged.

Deliberately **not** flagged:

- an uninstantiated master with no signal pin -- a ``PIN`` whose ``USE`` is ``POWER``,
  ``GROUND`` or ``NC``, or absent, which is ``SIGNAL``. Fillers, fill caps,
  tap and endcap cells have none, however wide: no repair pass selects a
  cell without a function, and ``filler_placement`` inserts a fill cell only
  where one fits. ``gf180mcu_fd_sc_mcu9t5v0__fill_64`` and
  ``gf180mcu_fd_sc_mcu9t5v0__fillcap_64`` (35.84 um each) are the widest
  such masters.
- a master a ``set_dont_use`` pattern excludes at every step (the library
  defaults plus ``request.library.dont_use``), unless the input netlist
  instantiates it. ASAP7's ``HB*`` default lifts only if the run reaches
  hold repair. A named ``library.cts_buffer`` can also put that master on
  the clock tree when CTS can run (issue #11927).
- a master exactly as wide as the gap. It fits.
- a request with no tap insertion (``request.power`` omitted, or a
  ``library.tapcell`` of ``null``), and any input this cannot read: no
  ``UNITS`` in the tech LEF, no ``SIZE`` for the tap master, a distance
  below half the tap width. OpenROAD's own diagnostics stay the authority
  there.

The pre-flight warns on stderr before the first stage and repeats the
warning in ``warnings[]`` on success. Under ``--format json`` a ``DPL-0701``
failure carries the risk in ``error.tap_gap_risk`` (issues #6935 and #11402).
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from graphlib import TopologicalSorter
from typing import Any

from . import _warn
from ._dont_use import (
    HOLD_REPAIR_ONLY_GLOBS,
    always_excluded_patterns,
    first_matching_glob,
)
from ._verilog_netlist_cells import gate_level_module_cells
from ._verilog_netlist_expr import VerilogNetlistError
from .lef_header import read_lef_header
from .place_and_route_base import format_warning_line
from .place_and_route_cell_libraries import _tapcell_masters
from .place_and_route_power_request import _effective_tapcell_distance
from .place_and_route_timing_repair import TimingRepairMargins

#: LEF pin ``USE`` values that never carry a signal: the supply rails and
#: never-wired pins. Any other value, and an absent ``USE`` (LEF's default
#: is ``SIGNAL``), makes the pin a signal pin of its master.
_NON_SIGNAL_USES = frozenset({"POWER", "GROUND", "NC"})

_WARNING = "tapcell gap warning (issue #10883): "
_DEFAULT_TIMING = TimingRepairMargins()


@dataclass(frozen=True)
class TapGapRisk:
    """What :func:`tap_gap_risk` found in a resolved cell LEF."""

    cell_library: str
    tap_master: str
    #: The effective ``tapcell -distance``, in micrometres.
    distance_um: float
    #: Which request field supplied ``distance_um``.
    distance_source: str
    #: OpenROAD's interior-row tap-to-tap pitch, in micrometres.
    pitch_um: float
    #: ``pitch_um`` less the tap master's width.
    gap_um: float
    #: Every over-wide selectable master as ``(full name, LEF width um)``,
    #: in LEF name order.
    masters: tuple[tuple[str, float], ...]
    #: Over-wide masters already present as (name, width in um, instance count).
    instantiated_masters: tuple[tuple[str, float, int], ...] = ()
    #: A listed hold buffer explicitly selected for CTS, if any.
    cts_buffer: str | None = None

    @property
    def dont_use(self) -> list[str]:
        """The request cannot exclude its own clock buffer."""
        return [name for name, _ in self.masters if name != self.cts_buffer]


def _um(value: float) -> str:
    """``28.0``/``29.12``/``100`` -> ``28``/``29.12``/``100``."""
    return f"{value:g}"


def _to_dbu(value: float | None, dbu_per_um: int) -> int | None:
    """A length in micrometres as OpenROAD holds it: the nearest database
    unit, the conversion ``-distance`` and every LEF ``SIZE`` go through."""
    if value is None:
        return None
    return math.floor(value * dbu_per_um + 0.5)


def _read_header(path: str | None) -> dict[str, Any] | None:
    """``read_lef_header`` of ``path``, or ``None`` when it cannot be read
    (an unreadable LEF is not this check's to report)."""
    if not path:
        return None
    try:
        return read_lef_header(path)
    except OSError:
        return None


def _has_signal_pin(macro: dict[str, Any]) -> bool:
    return any(
        (pin["use"] or "").upper() not in _NON_SIGNAL_USES for pin in macro["pins"]
    )


def _instantiated_masters(
    wide: list[dict[str, Any]], netlist_path: str | None, top: str | None
) -> tuple[tuple[str, float, int], ...]:
    """Count over-wide leaves under the requested top without flattening the design."""
    if not wide or not netlist_path or not top:
        return ()
    try:
        with open(netlist_path, encoding="utf-8") as handle:
            children = gate_level_module_cells(handle.read())
        order = tuple(TopologicalSorter(children).static_order())
    except (OSError, ValueError, VerilogNetlistError):
        # Best-effort diagnostic. A read/decode/parse failure or a cyclic
        # hierarchy (``CycleError`` is a ``ValueError``) leaves the library
        # advisory intact and the netlist to OpenROAD.
        return ()

    # Visit parents before their children so every path to a shared module
    # contributes before its multiplicity is propagated to its own instances.
    counts = Counter({top: 1})
    for parent in reversed(order):
        if parent in counts and children.get(parent):
            copies = counts.pop(parent)
            for child, per_parent in children[parent].items():
                counts[child] += copies * per_parent
    counts.pop(top, None)  # The top itself is never an instance.
    return tuple(
        (macro["name"], macro["width_um"], counts[macro["name"]])
        for macro in wide
        if counts[macro["name"]] and (macro["class"] or "CORE").upper() == "CORE"
    )


def _selectable_masters(
    wide: list[dict[str, Any]],
    cell_library: str,
    library: dict[str, Any] | None,
    target_stage: str,
    timing_margins: TimingRepairMargins,
) -> tuple[tuple[tuple[str, float], ...], str | None]:
    """Apply the repair exclusions and the explicit CTS override independently."""
    excluded = always_excluded_patterns(
        cell_library, library, hold_repair=timing_margins.reaches_repair(target_stage)
    )
    # CTS can run with resizer repair off. Registered fanout is checked by
    # OpenROAD at runtime, so the pre-flight must allow for a tree here.
    cts_enabled = timing_margins.constrained and target_stage in ("cts", "route")
    clock_buffer = (library or {}).get("cts_buffer") if cts_enabled else None
    hold_defaults = HOLD_REPAIR_ONLY_GLOBS.get(cell_library, ())
    masters = []
    cts_buffer = None
    for macro in wide:
        if not _has_signal_pin(macro):
            continue
        name = macro["name"]
        if name == clock_buffer and first_matching_glob(name, hold_defaults):
            cts_buffer = name
        elif first_matching_glob(name, excluded):
            continue
        masters.append((name, macro["width_um"]))
    return tuple(masters), cts_buffer


def tap_gap_risk(
    cell_library: str,
    library: dict[str, Any] | None,
    power: dict[str, Any] | None,
    cell_lef: str | None,
    tech_lef: str | None,
    *,
    netlist_path: str | None = None,
    hdl_toplevel: str | None = None,
    target_stage: str = "route",
    timing_margins: TimingRepairMargins = _DEFAULT_TIMING,
) -> TapGapRisk | None:
    """The over-wide masters the resolved ``cell_lef`` evidences under this
    request's effective tap configuration, or ``None``. Standalone callers
    default to a constrained run through route with repair enabled.

    ``None`` is also the answer whenever the evidence cannot support a claim:
    no tap insertion (``power`` is ``None`` or the library places no tap
    cells), a tech LEF without ``UNITS``, a tap master with no ``SIZE``, a
    distance below half the tap width (no pitch), or no instantiated or
    selectable master wider than the gap. ``power`` and ``library`` are
    the validated ``request.power`` and ``request.library`` blocks, so a
    ``power.tapcell.distance_um`` override, a supplied ``library.tapcell``
    master or pitch and ``library.dont_use`` each apply exactly as the
    generated Tcl applies them. As for every other ``_tapcell_masters``
    caller, a ``request.power`` for a library with no verified tap masters
    is rejected by request validation before this runs.
    """
    if power is None:
        return None
    tap_master, _endcap, table_distance_um = _tapcell_masters(cell_library, library)
    if tap_master is None:
        return None
    distance_um = _effective_tapcell_distance(power, table_distance_um)
    dbu_per_um = (_read_header(tech_lef) or {}).get("database_microns")
    macros = (_read_header(cell_lef) or {}).get("macros")
    if distance_um is None or not dbu_per_um or not macros:
        return None
    width_um = {macro["name"]: macro["width_um"] for macro in macros}
    tap_dbu = _to_dbu(width_um.get(tap_master), dbu_per_um)
    dist_dbu = _to_dbu(distance_um, dbu_per_um)
    if not tap_dbu or not dist_dbu:
        return None
    pitch_dbu = tap_dbu * (2 * dist_dbu // tap_dbu)
    if pitch_dbu <= 0:
        return None
    gap_dbu = pitch_dbu - tap_dbu
    wide = [
        macro
        for macro in macros
        if (_to_dbu(macro["width_um"], dbu_per_um) or 0) > gap_dbu
    ]
    instantiated = _instantiated_masters(wide, netlist_path, hdl_toplevel)
    masters, cts_buffer = _selectable_masters(
        wide, cell_library, library, target_stage, timing_margins
    )
    if not masters and not instantiated:
        return None
    # Names the branch _tapcell_masters / _effective_tapcell_distance took;
    # keep the order in step with theirs.
    if power.get("tapcell_distance_um") is not None:
        source = "request.power.tapcell.distance_um"
    elif library is not None and "tapcell" in library:
        source = "request.library.tapcell.distance_um"
    else:
        source = "the built-in per-library pitch"
    return TapGapRisk(
        cell_library=cell_library,
        tap_master=tap_master,
        distance_um=distance_um,
        distance_source=source,
        pitch_um=pitch_dbu / dbu_per_um,
        gap_um=gap_dbu / dbu_per_um,
        masters=masters,
        instantiated_masters=instantiated,
        cts_buffer=cts_buffer,
    )


def _selectable_warning(risk: TapGapRisk) -> str:
    widest_name, widest_um = max(
        risk.masters, key=lambda master: (master[1], master[0])
    )
    remedy = ""
    if risk.cts_buffer:
        remedy = (
            f"Choose a narrower request.library.cts_buffer instead of {risk.cts_buffer}"
        )
    if names := risk.dont_use:
        remedy += " and add the other masters" if risk.cts_buffer else "Add them"
        remedy += (
            f' to request.library.dont_use, e.g. ["{names[0]}", ...], '
            "so no repair pass selects them"
        )
    return (
        f"{len(risk.masters)} standard-cell masters of '{risk.cell_library}' "
        "that repair_design, repair_timing and clock_tree_synthesis may still "
        "select are wider than that gap, so they do not fit between two tap "
        "cells: "
        + ", ".join(name for name, _width_um in risk.masters)
        + f" (widest {widest_name}, {_um(widest_um)} um). "
        + remedy
        + ", or raise request.power.tapcell.distance_um / "
        "request.library.tapcell.distance_um until the gap covers the widest "
        "master; otherwise the place stage can fail with DPL-0701 "
        "(NegotiationLegalizer did not fully converge, cells overlapping the "
        "tap cells)."
    )


def tap_gap_warning(risk: TapGapRisk) -> str:
    """Describe the risk and remedy for existing instances and future selections."""
    findings = []
    if risk.instantiated_masters:
        instances = ", ".join(
            f"{name} ({count} {'instance' if count == 1 else 'instances'})"
            for name, _width_um, count in risk.instantiated_masters
        )
        findings.append(
            f"the input netlist already instantiates {instances}, wider than the gap. "
            "Repair may remove or replace these instances before legalization. "
            "If they remain, placement can fail with DPL-0701. Re-synthesize without "
            "these masters or increase request.power.tapcell.distance_um / "
            "request.library.tapcell.distance_um to fit them."
        )
    if risk.masters:
        findings.append(_selectable_warning(risk))
    return (
        f"{_WARNING}request.power fixes tapcell master {risk.tap_master} in "
        f"every row every {_um(risk.pitch_um)} um (distance_um "
        f"{_um(risk.distance_um)}, {risk.distance_source}), which leaves a "
        f"{_um(risk.gap_um)} um gap between tap cells; "
        + " ".join(findings)
        + " The run proceeds after this warning"
    )


def tap_gap_warnings(
    cell_library: str,
    library: dict[str, Any] | None,
    power: dict[str, Any] | None,
    cell_lef: str | None,
    tech_lef: str | None,
    *,
    netlist_path: str | None = None,
    hdl_toplevel: str | None = None,
    target_stage: str = "route",
    timing_margins: TimingRepairMargins = _DEFAULT_TIMING,
) -> list[str]:
    """The zero-or-one-element ``warnings[]`` slice of the tap-gap
    pre-flight, ``[]`` for an unaffected request."""
    risk = tap_gap_risk(
        cell_library,
        library,
        power,
        cell_lef,
        tech_lef,
        netlist_path=netlist_path,
        hdl_toplevel=hdl_toplevel,
        target_stage=target_stage,
        timing_margins=timing_margins,
    )
    return [tap_gap_warning(risk)] if risk is not None else []


def announce_tap_gap(warnings: list[str], corner: str | None = None) -> None:
    """Write each pre-flight tap-gap ``warnings`` entry to stderr now, before
    any OpenROAD stage runs.

    A legalizer that cannot converge fails the ``place`` stage before a
    response is assembled, so a caller may never see its ``warnings`` array.
    Emitted through :func:`klayout_tools._warn.warn`, so ``--format json``
    defers the lines (issue #6935): they are flushed beside a produced
    report, and dropped in favour of the error envelope -- which then
    carries the risk itself as ``error.tap_gap_risk``
    (:func:`tap_gap_details`, issue #11402).
    """
    for warning in warnings:
        _warn.warn(format_warning_line(warning, corner))


def tap_gap_details(risk: TapGapRisk | None) -> dict[str, Any]:
    """The ``error`` fields of a tap-gap risk (issue #11402): a
    ``tap_gap_risk`` object for one, ``{}`` for ``None``, so an unaffected
    request's failure envelope is unchanged.

    ``DPL-0701`` does not say which cell the legalizer could not place, so
    the object presents the pre-flight's finding as a risk detected for the
    request, never as the cause of the failure. ``message`` is the
    ``warnings[]`` string, and beside it: ``cell_library``, ``tap_master``,
    ``distance_um``, ``distance_source``, ``pitch_um`` and ``gap_um`` as
    :class:`TapGapRisk` holds them; ``masters``, every selectable over-wide
    master as ``{"name", "width_um"}`` in LEF name order; and ``dont_use``,
    those names except an active CTS buffer, ready to append to
    ``request.library.dont_use``. When present, ``instantiated_masters``
    names the existing masters with their widths and instance counts.
    A ``--format text`` run has already printed ``message`` ahead
    of the error line; under ``--format json`` the same line is dropped
    (issue #6935) and this object is where a caller reads it.
    """
    if risk is None:
        return {}
    details: dict[str, Any] = {
        "message": tap_gap_warning(risk),
        "cell_library": risk.cell_library,
        "tap_master": risk.tap_master,
        "distance_um": risk.distance_um,
        "distance_source": risk.distance_source,
        "pitch_um": risk.pitch_um,
        "gap_um": risk.gap_um,
        "masters": [
            {"name": name, "width_um": width_um} for name, width_um in risk.masters
        ],
        "dont_use": risk.dont_use,
    }
    if risk.instantiated_masters:
        details["instantiated_masters"] = [
            {"name": name, "width_um": width_um, "instance_count": count}
            for name, width_um, count in risk.instantiated_masters
        ]
    return {"tap_gap_risk": details}


def preflight_tap_gap(
    cell_library: str,
    library: dict[str, Any] | None,
    power: dict[str, Any] | None,
    cell_lef: str | None,
    tech_lef: str | None,
    corner: str | None = None,
    netlist_path: str | None = None,
    hdl_toplevel: str | None = None,
    *,
    target_stage: str = "route",
    timing_margins: TimingRepairMargins = _DEFAULT_TIMING,
) -> tuple[list[str], TapGapRisk | None]:
    """The orchestrator's one call (issue #10883): the tap-gap ``warnings``
    slice for the run, announced to stderr before any stage runs and
    returned for the response's ``warnings`` array, beside the
    :class:`TapGapRisk` it was composed from (``None`` for an unaffected
    request) for :func:`tap_gap_details` on a later ``place`` failure."""
    risk = tap_gap_risk(
        cell_library,
        library,
        power,
        cell_lef,
        tech_lef,
        netlist_path=netlist_path,
        hdl_toplevel=hdl_toplevel,
        target_stage=target_stage,
        timing_margins=timing_margins,
    )
    warnings = [tap_gap_warning(risk)] if risk is not None else []
    announce_tap_gap(warnings, corner)
    return warnings, risk

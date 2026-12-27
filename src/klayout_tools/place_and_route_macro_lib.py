"""Pre-flight on the hard-macro Liberty files a ``klt place-and-route`` run
reads from ``request.macros[].lib`` (issue #10204).

An output-pin ``timing()`` arc that states a delay table (``cell_rise`` /
``cell_fall``) and no matching transition table (``rise_transition`` /
``fall_transition``) is a legitimate thing for a view to say when the output
slew was never characterised -- and OpenROAD reads it without a word. The
floorplan stage passes. The ``place`` stage then ends in exit 139:
timing-driven global placement asks the macro's output arc for a drive
resistance, the arc has no transition table to answer from, and the
response's only hint is ``sta::GateTableModel::driveResistance`` in a stack
trace that names no file, cell or pin.

:func:`check_output_transition_tables` names them instead, before the engine
starts. It reads each resolved file with the shared Liberty reader
(:mod:`klayout_tools.liberty_parse`) and raises a request error listing every
delay-only output arc. A file that reader cannot parse is left alone: the
engine reads it exactly as it did before this check existed, so nothing
OpenROAD accepts becomes a new failure here.

``klt characterize`` made the same condition loud on the emitting side
(issue #7518); this module is the reading side.
"""

from __future__ import annotations

from collections.abc import Iterable

from .liberty_parse import Group, LibertyParseError, parse_liberty
from .place_and_route_base import PlaceAndRouteError

#: The transition table each delay table of an output arc needs beside it.
#: The same four table names ``klt characterize --compare-to`` reads
#: (:data:`klayout_tools.liberty_cells.TIMING_FIELDS`), paired rise with
#: rise and fall with fall; this module states its own copy rather than
#: import the characterize group's (import-boundaries.json).
_TRANSITION_FOR = {
    "cell_rise": "rise_transition",
    "cell_fall": "fall_transition",
}

_HEADER = (
    "request.macros[].lib has output-pin timing arcs with a delay table but no "
    "transition table: timing-driven placement asks every output arc for a drive "
    "resistance, read from its transition table, and OpenROAD crashes the place "
    "stage (exit 139) on an arc that has none"
)
_FOOTER = (
    "Add the missing transition table(s) to each arc above, or drop its delay "
    "tables -- see docs/cli/place-and-route.md, `macros[].lib`"
)


def delay_only_output_arc_findings(paths: Iterable[str]) -> list[str]:
    """One line per output arc in the Liberty files ``paths`` that states a
    delay table with no matching transition table, in file order -- what
    :func:`check_output_transition_tables` raises on. ``klt liberty check``
    does not report the condition, so the timing models ``klt
    place-and-route`` emits are checked with this (:func:`klayout_tools.
    place_and_route_macro_views.check_timing_model`).

    Each distinct path is read once, in order. A path the shared reader
    cannot parse is skipped: the engine reads it as it did before this
    check existed (the module docstring).
    """
    findings: list[str] = []
    for path in dict.fromkeys(paths):
        try:
            library = parse_liberty(path)
        except LibertyParseError:
            continue
        findings.extend(_delay_only_output_arcs(library, path))
    return findings


def check_output_transition_tables(paths: Iterable[str]) -> None:
    """Raise :class:`PlaceAndRouteError` naming every output arc in the
    Liberty files ``paths`` that states a delay table with no matching
    transition table; return quietly when there is none."""
    findings = delay_only_output_arc_findings(paths)
    if findings:
        raise PlaceAndRouteError("\n".join([_HEADER, *findings, _FOOTER]))


def _delay_only_output_arcs(library: Group, path: str) -> list[str]:
    """One line per delay-only output arc of ``library``, in file order."""
    findings: list[str] = []
    for cell in library.children("cell"):
        if not cell.args:
            continue
        for pin in cell.children("pin"):
            if not pin.args or pin.attributes.get("direction") != "output":
                continue
            for timing in pin.children("timing"):
                stated, missing = _missing_transitions(timing)
                if not missing:
                    continue
                related = timing.attributes.get("related_pin", "?")
                findings.append(
                    f"  '{path}' cell '{cell.args[0]}' output pin '{pin.args[0]}', "
                    f"arc '{related} -> {pin.args[0]}': "
                    f"{', '.join(stated)} stated; {', '.join(missing)} missing"
                )
    return findings


def _missing_transitions(timing: Group) -> tuple[list[str], list[str]]:
    """``(delay tables the arc states, transition tables they need and it
    lacks)``, each in ``cell_rise``, ``cell_fall`` order."""
    stated = [delay for delay in _TRANSITION_FOR if _states(timing, delay)]
    return stated, [
        _TRANSITION_FOR[delay]
        for delay in stated
        if not _states(timing, _TRANSITION_FOR[delay])
    ]


def _states(timing: Group, table: str) -> bool:
    """Whether arc ``timing`` states ``table``, as a table group or a scalar."""
    return table in timing.attributes or any(
        group.kind == table for group in timing.groups
    )

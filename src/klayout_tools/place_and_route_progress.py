"""Flushed entry and return boundaries around the route script's routing
operations (issue #11564).

The route stage runs ``global_route``, the initial ``detailed_route`` and
each ``repair_antennas``/reroute pair in one Tcl invocation. A caller that
kills ``klt`` before that invocation returns gets no response, and the
launch snapshot in ``invocation.json`` names only the script. The markers
written here name the operation the script had entered last, and whether
the one before it returned.

Each boundary is a ``puts`` followed by ``flush stdout``. Measured on
OpenROAD 26Q3-1510-g6cb3f2b704 with stdout redirected to a file: an
unflushed ``puts`` first reached the file at exit, and a flushed one landed
as it was emitted. The engine's own ``[INFO ...]`` lines use a separate,
block-buffered stream and still lag, so a transcript can show a boundary
before the engine output that preceded it.
"""

from __future__ import annotations

ROUTE_OPERATION_BEGIN = "KLT_ROUTE_OP_BEGIN"
ROUTE_OPERATION_END = "KLT_ROUTE_OP_END"


def route_operation_lines(operation: str, command: list[str]) -> list[str]:
    """``command`` between a flushed entry and return boundary naming
    ``operation``.

    ``operation`` is the engine command, with ``:<pass>`` appended to each
    pass of a repeated one: ``global_route``, ``detailed_route:0``, then
    ``repair_antennas:<i>`` and ``detailed_route:<i>`` for each repair pass.
    The ``t=`` value is the engine's wall-clock second at the boundary, so
    two of them give a completed operation's duration and an entry without
    a return gives the stalled operation's start.
    """
    return [
        *_boundary(ROUTE_OPERATION_BEGIN, operation),
        *command,
        *_boundary(ROUTE_OPERATION_END, operation),
    ]


def _boundary(kind: str, operation: str) -> list[str]:
    return [f'puts "{kind} {operation} t=[clock seconds]"', "flush stdout"]

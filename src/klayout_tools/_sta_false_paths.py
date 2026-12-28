"""``klt sta``'s false-path timing exceptions: ``constraints.false_path_from``
(issue #2968) and the edge-qualified ``constraints.false_path_edges``
(issue #10036), both emitted between the I/O delays and the multicycle /
report block of every analyzed corner, plus the top-level echo of every
false-path field -- the endpoint-restricted ``constraints.false_paths``
(issue #11551, :mod:`klayout_tools._sta_exceptions`) included, whose own
block joins the session later.

Born split out of :mod:`klayout_tools._sta_multicycle` (the per-file size
ratchet, issue #2766) when #10036 added the edge-qualified sibling: the
#2968 validator and ``set_false_path`` emitter moved here unchanged. Pure
functions and the shared ``PostRouteStaError`` -- no verb-module import at
load time -- so :mod:`klayout_tools.post_route_sta_io_constraints` (which
emits both) and :mod:`klayout_tools.post_route_sta` share one definition.

``false_path_from`` cuts every path an input port launches, both edges, so
it may not name the primary clock port (that would untime every register).
``false_path_edges`` cuts only the paths one edge (``rise`` | ``fall``) of
one top-level port launches -- ``set_false_path -rise_from`` /
``-fall_from`` on the checked literal port object -- so it *may* name the
clock port: a clock-as-data sampler whose data transition lands in the
capture window on one edge only gets that edge cut, and the opposite-edge
check stays timed.
"""

from __future__ import annotations

from typing import Any, Protocol

from ._sta_path_selectors import EDGES, selector_fields
from ._sta_request_diag import validate_name_list
from ._tcl import tcl_literal as _tcl_literal
from .post_route_sta_errors import PostRouteStaError

#: Entry keys of one ``constraints.false_path_edges`` row, in either order.
_FALSE_PATH_EDGE_KEYS = ("edge", "port")


def _validate_false_path_from(
    constraints: dict[str, Any], clock_port: str
) -> list[str] | None:
    """``constraints.false_path_from`` (issue #2968): optional list of unique
    literal input-port names (one scalar port or one bus bit, e.g.
    ``cfg[3]`` -- the same key rules as ``_validate_report_ports``) whose
    paths are excluded from timing with ``set_false_path -from``. Returns the
    list, or ``None`` when the field is omitted *or* empty (nothing is
    emitted, so the generated Tcl is byte-identical to a request without
    it). Existence and direction are verified inside the engine session
    (``_port_check_lines``); the clock port is rejected here."""
    return validate_name_list(
        constraints,
        "false_path_from",
        list_kind="input port",
        clock_port=clock_port,
        clock_reason="a false path from the clock would untime every register",
    )


def _false_path_lines(false_path_from: list[str] | None) -> list[str]:
    """``set_false_path -from`` per ``constraints.false_path_from`` port
    (issue #2968), emitted after the I/O-delay lines. Nothing when unset."""
    return [
        f"set_false_path -from [get_ports {_tcl_literal(port)}]"
        for port in false_path_from or ()
    ]


def _validate_edge_port(value: Any, field: str) -> str:
    """One literal port name under the rules ``validate_name_list`` applies
    to every ``false_path_from`` member: #10036 lifted only that field's
    clock-port rejection for ``false_path_edges``, not these."""
    if not isinstance(value, str) or not value or value != value.strip():
        raise PostRouteStaError(
            f"{field} must be a non-empty port-name string without "
            f"leading/trailing whitespace (got {value!r})"
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise PostRouteStaError(f"{field} {value!r} contains a control character")
    return value


def _validate_false_path_edge(entry: Any, index: int) -> dict[str, str]:
    field = f"constraints.false_path_edges[{index}]"
    if not isinstance(entry, dict):
        raise PostRouteStaError(f"{field} must be an object")
    unknown = sorted(set(entry) - set(_FALSE_PATH_EDGE_KEYS))
    if unknown:
        raise PostRouteStaError(
            f"{field} has unknown key(s): {', '.join(unknown)} "
            f"(allowed: {', '.join(_FALSE_PATH_EDGE_KEYS)})"
        )
    port = _validate_edge_port(entry.get("port"), f"{field}.port")
    edge = entry.get("edge")
    if edge not in EDGES:
        raise PostRouteStaError(f"{field}.edge must be 'rise' or 'fall' (got {edge!r})")
    return {"port": port, "edge": edge}


def _validate_false_path_edges(
    constraints: dict[str, Any],
) -> list[dict[str, str]] | None:
    """``constraints.false_path_edges`` (issue #10036): optional list of
    ``{"port": <name>, "edge": "rise" | "fall"}`` entries, each cutting only
    the paths that one edge of that top-level port launches. Returns the
    entries in request order, or ``None`` when the field is omitted *or*
    empty (nothing is emitted, so the generated Tcl is byte-identical to a
    request without it).

    Same literal-port rules as ``false_path_from`` and the same in-session
    existence/direction check, but a port may appear once per edge (both
    edges cut equals a plain ``false_path_from`` on it) and **the primary
    clock port is allowed** -- cutting one edge of the clock keeps the
    opposite-edge check timed, which is the point of the field. A repeated
    port+edge pair is a request error."""
    value = constraints.get("false_path_edges")
    if value is None:
        return None
    if not isinstance(value, list):
        raise PostRouteStaError(
            "constraints.false_path_edges must be a list of {port, edge} objects"
        )
    entries: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for index, entry in enumerate(value):
        row = _validate_false_path_edge(entry, index)
        pair = (row["port"], row["edge"])
        if pair in seen:
            raise PostRouteStaError(
                f"constraints.false_path_edges[{index}] repeats the port and edge "
                f"pair ({row['port']!r} {row['edge']})"
            )
        seen.add(pair)
        entries.append(row)
    return entries or None


def _false_path_edge_lines(
    false_path_edges: list[dict[str, str]] | None,
) -> list[str]:
    """Cut each requested edge using the exact port object checked earlier.

    Emit in request order after the plain false-path cuts (issue #10036).
    Nothing when unset.
    """
    return [
        f"set_false_path -{entry['edge']}_from "
        f"[dict get $klt_ports_by_name {_tcl_literal(entry['port'])}]"
        for entry in false_path_edges or ()
    ]


class _FalsePathConstraints(Protocol):
    """What :func:`_false_path_echo` reads off the ``klt sta`` constraints
    record (:class:`klayout_tools.post_route_sta._StaConstraints`, a frozen
    dataclass -- hence read-only properties)."""

    @property
    def false_path_from(self) -> list[str] | None: ...

    @property
    def false_path_edges(self) -> list[dict[str, str]] | None: ...

    @property
    def false_paths(self) -> list[dict[str, Any]] | None: ...


def _false_path_echo(constraints: _FalsePathConstraints) -> dict[str, Any]:
    """The corner-invariant echo of the three false-path request fields, each
    present only when the request named it (#2968, #10036, #11551): spliced
    into the top level of both response shapes, never repeated per corner.
    ``false_paths`` records carry their entry ``index`` and selector keys as
    requested (:mod:`klayout_tools._sta_exceptions`)."""
    echo: dict[str, Any] = {}
    if constraints.false_path_from:
        echo["false_path_from"] = list(constraints.false_path_from)
    if constraints.false_path_edges:
        echo["false_path_edges"] = [dict(row) for row in constraints.false_path_edges]
    if constraints.false_paths:
        echo["false_paths"] = [
            {
                "index": entry["index"],
                **selector_fields(entry, "from"),
                "through": entry["through"],
                **selector_fields(entry, "to"),
            }
            for entry in constraints.false_paths
        ]
    return echo

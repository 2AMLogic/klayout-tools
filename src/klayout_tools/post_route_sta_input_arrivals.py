"""Input ports without an arrival: the ``unconstrained_inputs`` policy (issue
#11277).

The third ``constraint_completeness`` check of ``klt sta``. An input port
with no ``set_input_delay`` never becomes a timing startpoint, so every path
it launches is simply untimed: ``port_paths`` reads ``no_paths`` for it, and
neither engine check notices. ``-unconstrained_endpoints`` fires only when no
clocked arrival reaches the endpoint, which a path from another, delayed
startpoint prevents, and ``-no_input_delay`` lists a port only when it has no
delay on either bound (verified on OpenROAD ``26Q3-1510-g6cb3f2b704``: a
``-min``-only entry is not listed) -- and lists a port whose paths a
``set_false_path -from`` cut exactly as readily as an undelayed one.

So the session does not ask the engine to decide. The completeness block
inventories ``[all_inputs]`` -- bit-level ports, ``inout`` included -- as one
``CHECK\\tinput_ports\\t<n>`` total and ``n`` uncapped ``ITEM`` rows
(:func:`inventory_lines`), and Python, which emitted every
``set_input_delay`` line of the session, says which of those ports lack an
arrival on which bound (:class:`InputArrivals`). Nothing about the request
travels into that Tcl, so a session's script stays a function of its clock
ports alone, as before; the record's parser is
:mod:`.post_route_sta_completeness`.

What counts as an arrival mirrors the emission in
:mod:`.post_route_sta_io_constraints`:

- the scalar ``input_delay_ns`` is the default for every input port
  **absent** from ``input_delays``, so such a port has both bounds; it is
  never applied to a mapped port;
- a mapped port has exactly the bounds its entry gives -- ``min_ns`` and/or
  ``max_ns``, whatever declared clock the entry is against -- and a derived
  ``after_port`` entry (issue #10952) both, since the session applies a
  ``-min`` and a ``-max`` delay for it;
- every port the session defines a clock on is a clock, not data: the
  primary, each ``clocks[].port`` and each ``generated_clocks[].port``;
- a port in ``false_path_from`` has every path cut, and a port with both
  edges in ``false_path_edges`` (issue #10036) has the same cut in two
  parts, so neither is reported; one cut edge leaves the other timed, so
  such a port is still checked.

Bus bits are inventoried one by one, so a ``b[3]`` entry constrains that
bit alone and its siblings fall back to the scalar rule each.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from ._sta_generated_clocks import session_clock_ports
from ._sta_io_delay_clock import IoDelayMap, entry_after_port
from .post_route_sta_clock_propagation import port_clocks

#: The inventory's name in the completeness block's rows: one
#: ``CHECK\tinput_ports\t<n>`` total, ``n`` ``ITEM\tinput_ports\t<port>``
#: rows, or one ``ERROR\tinput_ports\t<message>`` row when the engine could
#: not enumerate its inputs.
INVENTORY_CHECK = "input_ports"

#: ``(entry key, bound)`` of an ``input_delays`` entry, in report order.
_BOUNDS = (("min_ns", "min"), ("max_ns", "max"))
_BOTH = frozenset(bound for _key, bound in _BOUNDS)
_EDGES = frozenset({"rise", "fall"})


def inventory_lines() -> list[str]:
    """Tcl for the top level of the completeness block (before the engine's
    own checks, which can take the session down): every ``[all_inputs]``
    port's full name, one ``ITEM`` row each under a ``CHECK`` total of their
    number. ``catch``-wrapped like those checks, so an engine without
    ``all_inputs`` yields an ``ERROR`` row -- an ``unavailable`` record,
    never a fabricated zero. Tabs and newlines in a name are flattened to
    spaces so every row stays one tab-separated line."""
    flatten = "[string map [list \\n { } \\t { }] "
    return [
        "if {[catch {",
        "    set klt_cc_inputs {}",
        "    foreach klt_cc_port [all_inputs] {",
        "        lappend klt_cc_inputs [get_full_name $klt_cc_port]",
        "    }",
        f'    puts "CHECK\\t{INVENTORY_CHECK}\\t[llength $klt_cc_inputs]"',
        "    foreach klt_cc_input $klt_cc_inputs {",
        f'        puts "ITEM\\t{INVENTORY_CHECK}\\t{flatten}$klt_cc_input]"',
        "    }",
        "} klt_cc_error]} {",
        f'    puts "ERROR\\t{INVENTORY_CHECK}\\t{flatten}$klt_cc_error]"',
        "}",
    ]


@dataclass(frozen=True)
class InputArrivals:
    """Which top-level input ports carry an arrival in one session, and on
    which bound: ``default`` says whether the scalar ``input_delay_ns`` was
    applied, ``bounds`` the bounds each ``input_delays`` entry gives its
    port, and ``excluded`` the clock ports and the fully cut ports, which
    are never reported."""

    default: bool
    bounds: Mapping[str, frozenset[str]]
    excluded: frozenset[str]

    def missing(self, port: str) -> tuple[str, ...]:
        """The bounds ``port`` has no arrival on, in ``min, max`` order:
        both for an undelayed port, one for a one-bound entry, nothing for
        a constrained, clock or fully cut port."""
        if port in self.excluded:
            return ()
        has = self.bounds.get(port, _BOTH if self.default else frozenset())
        return tuple(bound for _key, bound in _BOUNDS if bound not in has)


class _ConstraintValues(Protocol):
    """What :func:`input_arrivals` reads off the ``klt sta`` constraints
    record (:class:`klayout_tools.post_route_sta._StaConstraints`, a frozen
    dataclass -- hence read-only properties)."""

    @property
    def input_delay_ns(self) -> float | None: ...

    @property
    def input_delays(self) -> IoDelayMap | None: ...

    @property
    def false_path_from(self) -> list[str] | None: ...

    @property
    def false_path_edges(self) -> list[dict[str, str]] | None: ...


def input_arrivals(
    clock_port: str,
    clock_extras: dict[str, Any] | None,
    constraints: _ConstraintValues,
) -> InputArrivals:
    """:class:`InputArrivals` for the sessions of one request -- the same
    for every corner, since only the bound *values* resolve per corner.

    ``clock_port`` and ``clock_extras`` are the request's; together they
    name every port a clock is defined on. ``constraints`` carries the
    validated I/O delays and false paths. Nothing here looks at the design:
    which of these ports exist is the inventory's half of the check."""
    edges: dict[str, set[str]] = {}
    for row in constraints.false_path_edges or ():
        edges.setdefault(row["port"], set()).add(row["edge"])
    cut = set(constraints.false_path_from or ())
    cut.update(port for port, sides in edges.items() if _EDGES <= sides)
    bounds = {
        port: _BOTH
        if entry_after_port(entry)
        else frozenset(bound for key, bound in _BOUNDS if key in entry)
        for port, entry in (constraints.input_delays or {}).items()
    }
    return InputArrivals(
        default=constraints.input_delay_ns is not None,
        bounds=bounds,
        excluded=frozenset(cut)
        | frozenset(port_clocks(clock_port, clock_extras))
        | frozenset(session_clock_ports(clock_extras)),
    )

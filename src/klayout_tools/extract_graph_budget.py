"""Per-net heartbeat and wall-time budget of the ``--resistance-graph`` pass
(issue #11175).

:func:`bounded_net_graph` wraps
:meth:`~klayout_tools.extract_graph_ports.ResistanceGraphCollector.attach`,
so one budget covers everything done for one net: the port geometry, every
graph build (ownership-grouped admission and the mesh fallback can build more
than once) and the solves. The budget is checked during the work and before
accepting the result (:mod:`klayout_tools._time_budget`). A net that runs out
keeps the legacy scalar and reports :data:`TIME_BUDGET_CODE`.

The same wrapper names the net on the progress heartbeat
(:func:`klayout_tools.extract_progress.stage_detail`), and
:func:`note_graph_size` adds the sizes as they become known.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from ._time_budget import TimeBudgetExceeded, time_budget
from .extract_network_mapping import _with_selected_resistance
from .extract_progress import stage_detail
from .extract_resistance_graph_caps import NET_SECONDS_KEY

#: The diagnostic ``code`` -- and so ``klt pex``'s ``fallback_reason`` -- of a
#: net that ran past ``--resistance-graph-max-net-seconds``.
TIME_BUDGET_CODE = "graph_time_budget_exceeded"

_net: ContextVar[str | None] = ContextVar("klt_resistance_graph_net", default=None)


def _describe(text: str) -> None:
    name = _net.get()
    if name is not None:
        stage_detail(f"resistance graph on net {name!r}: {text}")


def note_graph_size(terminals: int, nodes: int | None = None) -> None:
    """Add the current net's graph sizes to the heartbeat: the terminal count
    before a build, the node count too once it is built."""
    size = f"{terminals} terminals"
    _describe(size if nodes is None else f"{size}, {nodes} nodes")


def _over_budget_report(legacy_ohm: float, budget_s: float) -> dict[str, Any]:
    """The graph report of a net that ran out of time. Which step it was in
    depends on the host, so nothing about the unfinished graph is reported."""
    message = f"the net's graph was not solved within {budget_s:g} s"
    report = {
        "status": "unsupported",
        "terminals": [],
        "pair_resistance_ohm": [],
        "legacy_resistance_ohm": legacy_ohm,
        "nodes": 0,
        "edges": 0,
        "diagnostics": [
            {
                "code": TIME_BUDGET_CODE,
                "message": message,
                "detail": {NET_SECONDS_KEY: budget_s},
            }
        ],
    }
    return _with_selected_resistance(report)


def bounded_net_graph(
    attach: Callable[[Any, dict[str, Any], Any, float], None],
) -> Callable[[Any, dict[str, Any], Any, float], None]:
    """Decorate the collector's ``attach``: name the net on the heartbeat and
    hold its graph to the requested budget, if any."""

    @functools.wraps(attach)
    def wrapper(collector: Any, entry: dict[str, Any], net: Any, dbu: float) -> None:
        if not collector._enabled:
            return
        budget = (collector._caps or {}).get(NET_SECONDS_KEY)
        token = _net.set(entry["net"])
        try:
            _describe(f"{net.terminal_count()} device terminals")
            with time_budget(budget):
                attach(collector, entry, net, dbu)
        except TimeBudgetExceeded:
            if budget is None:  # Not this net's budget: the caller's to handle.
                raise
            entry["resistance_graph"] = _over_budget_report(
                entry["resistance_ohm"], float(budget)
            )
            entry.pop("_network_external_pins", None)
            entry.pop("_device_port_owners", None)
            if "_split_pins" in entry:
                # Keep the admitted labels for reporting, but discard any
                # completed split graph and release its candidate pin names.
                split = entry["_split_pins"]
                split.reason = TIME_BUDGET_CODE
                split.pins = ()
                split.graph = None
                split.owners = ()
        finally:
            _net.reset(token)
            stage_detail(None)

    return wrapper

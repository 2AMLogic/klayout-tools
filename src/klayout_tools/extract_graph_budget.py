"""Per-net heartbeat and wall-time budget of the ``--resistance-graph`` pass
(issue #11175).

:func:`bounded_net_graph` wraps
:meth:`~klayout_tools.extract_graph_ports.ResistanceGraphCollector.attach`,
so one budget covers everything done for one net: the port geometry, every
graph build (ownership-grouped admission and the mesh fallback can build more
than once) and the solves. The budget is checked during the work and before
accepting the result (:mod:`klayout_tools._time_budget`). A net that runs out
keeps the legacy scalar and reports :data:`TIME_BUDGET_CODE`.

``--resistance-network`` reduces and verifies the net's graph later, while the
netlist is written. :func:`bounded_network_plan` holds that step to what is left
of the net's budget, and running out there ends the same way. A direct
:func:`~klayout_tools.extract_graph_ports.resistance_graph_report` call gets the
same budget from :func:`bounded_graph_report`.

Which nets run out depends on the host. :func:`budget_decisions` records them,
so that ``klt pex --attach`` can repeat the submitted run's choices instead of
reading the clock again.

The same wrapper names the net on the progress heartbeat
(:func:`klayout_tools.extract_progress.stage_detail`), and
:func:`note_graph_size` adds the sizes as they become known.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import math
from collections.abc import Callable, Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from ._time_budget import TimeBudgetExceeded, time_budget, time_left
from .extract_network_mapping import _with_selected_resistance
from .extract_progress import stage_detail
from .extract_resistance_graph_caps import NET_SECONDS_KEY

#: The diagnostic ``code`` -- and so ``klt pex``'s ``fallback_reason`` -- of a
#: net that ran past ``--resistance-graph-max-net-seconds``.
TIME_BUDGET_CODE = "graph_time_budget_exceeded"

_net: ContextVar[str | None] = ContextVar("klt_resistance_graph_net", default=None)

#: Entry key carrying a solved net's remaining budget to the network reduction.
_ALLOWANCE_KEY = "_graph_time_allowance"

#: A net: its top cell and its extracted cluster id.
NetKey = tuple[str, int]


@dataclass
class BudgetDecisions:
    """Which nets ran out of time. With ``replay``, those nets and no others
    fall back, whatever the clock says."""

    replay: frozenset[NetKey] | None = None
    skipped: set[NetKey] = field(default_factory=set)

    def allowance(self, key: NetKey, budget_s: float) -> float | None:
        """The seconds net ``key`` gets; ``None`` sets no deadline."""
        if self.replay is None:
            return budget_s
        return -math.inf if key in self.replay else None


_decisions: ContextVar[BudgetDecisions | None] = ContextVar(
    "klt_resistance_graph_budget_decisions", default=None
)


@contextlib.contextmanager
def budget_decisions(
    replay: Iterable[Iterable[Any]] | None = None,
) -> Iterator[BudgetDecisions]:
    """Record the nets that run out of time in this block or, given
    ``replay`` (``(top, cluster id)`` pairs), repeat an earlier run's."""
    keys = None if replay is None else frozenset((str(t), int(i)) for t, i in replay)
    decisions = BudgetDecisions(keys)
    token = _decisions.set(decisions)
    try:
        yield decisions
    finally:
        _decisions.reset(token)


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
        "pair_sheet_resistance_ohm": [],
        "pair_cut_resistance_ohm": [],
        "terminal_details": [],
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


def _fall_back(entry: dict[str, Any], budget_s: float, key: NetKey) -> None:
    """Keep the net on the legacy model: report the expiry and discard what an
    unfinished graph or reduction left on ``entry``."""
    decisions = _decisions.get()
    if decisions is not None:
        decisions.skipped.add(key)
    entry["resistance_graph"] = _over_budget_report(entry["resistance_ohm"], budget_s)
    entry.pop(_ALLOWANCE_KEY, None)
    entry.pop("_network_mesh", None)
    entry.pop("_network_external_pins", None)
    entry.pop("_device_port_owners", None)
    entry.pop("_unverified_terminals", None)
    if "_split_pins" in entry:
        # Keep the admitted labels for reporting, but discard any
        # completed split graph and release its candidate pin names.
        split = entry["_split_pins"]
        split.reason = TIME_BUDGET_CODE
        split.pins = ()
        split.graph = None
        split.mesh.graph = None
        split.owners = ()
        split.written = False


@contextlib.contextmanager
def _named_net(name: str) -> Iterator[None]:
    """Name ``name`` on the heartbeat for the block."""
    token = _net.set(name)
    try:
        yield
    finally:
        _net.reset(token)
        stage_detail(None)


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
        allowance, key = budget, ("", 0)
        decisions = _decisions.get()
        if budget is not None:
            key = (net.circuit().name, net.cluster_id)
            if decisions is not None:
                allowance = decisions.allowance(key, budget)
        try:
            with _named_net(entry["net"]):
                _describe(f"{net.terminal_count()} device terminals")
                with time_budget(allowance):
                    attach(collector, entry, net, dbu)
                    left = time_left()
                    if left is not None and budget is not None:
                        entry[_ALLOWANCE_KEY] = (left, float(budget), key)
        except TimeBudgetExceeded:
            if budget is None:  # Not this net's budget: the caller's to handle.
                raise
            _fall_back(entry, float(budget), key)

    return wrapper


def bounded_network_plan(plan: Callable[..., Any]) -> Callable[..., Any]:
    """Decorate ``reduced_network_plan``: the reduction and its verification
    solve spend what the net's graph left of its budget."""

    @functools.wraps(plan)
    def wrapper(entry: dict[str, Any], terminal_refs: list[Any], **options: Any) -> Any:
        run = functools.partial(plan, entry, terminal_refs, **options)
        allowance = entry.pop(_ALLOWANCE_KEY, None)
        if allowance is None or not options["emit_resistance_network"]:
            return run()
        left, budget, key = allowance
        split = entry.get("_split_pins")
        # Size of the graph about to be reduced: the split-pin one, if solved.
        graph = (split and split.graph) or entry["resistance_graph"]
        try:
            with _named_net(entry["net"]), time_budget(left):
                note_graph_size(len(graph["terminals"]), graph["nodes"])
                return run()
        except TimeBudgetExceeded:
            _fall_back(entry, budget, key)
        return run()  # Stamps the legacy network on the replaced report.

    return wrapper


def bounded_graph_report(
    report: Callable[..., dict[str, Any]],
) -> Callable[..., dict[str, Any]]:
    """Decorate ``resistance_graph_report``: a direct call with a
    ``max_net_seconds`` cap is held to it too."""

    @functools.wraps(report)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        bound = signature.bind(*args, **kwargs).arguments
        budget = (bound.get("caps") or {}).get(NET_SECONDS_KEY)
        if budget is None:  # Leave any budget of the caller's in force.
            return report(*args, **kwargs)
        try:
            with time_budget(budget):
                return report(*args, **kwargs)
        except TimeBudgetExceeded:
            return _over_budget_report(bound["legacy_resistance_ohm"], float(budget))

    signature = inspect.signature(report)
    return wrapper

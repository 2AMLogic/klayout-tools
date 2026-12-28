"""The caller-settable resistance-graph limits: four build caps (issue #6964)
and a per-net time budget (issue #11175).

``klt extract --resistance-graph`` builds each net's resistor graph with
:func:`klayout_tools.extract_resistance_graph.build_resistance_graph`, whose
keyword-only ``max_terminals`` / ``max_cells`` / ``max_nodes`` / ``max_edges``
arguments were reachable from Python but from no CLI flag. A power rail with
65 or more terminals, or a poured polygon whose Manhattan decomposition needs
more than 4096 mesh cells, was ``graph_too_large`` and fell back to the
legacy series-sum scalar with nothing a caller could raise (``klt power`` got
its own ``max_decomposition_cells`` knob in #3124). The
``--resistance-graph-max-*`` flags on ``klt extract`` and ``klt pex`` expose
exactly those four arguments; nothing else about the builder changes.

None of the four bounds run time, so ``--resistance-graph-max-net-seconds``
(:data:`NET_SECONDS_KEY`) adds a wall-time budget per net. It is not a builder
keyword (:func:`size_caps` leaves it out of the build call) and
:mod:`klayout_tools.extract_graph_budget` enforces it, but it travels in the
same request mapping as the caps.

A request carries its caps as a :data:`ResistanceGraphCaps` mapping keyed by
the builder's own keyword and holding only what the caller set, so
``build_resistance_graph(..., **caps)`` applies the asked-for values and the
builder's own constants resolve every cap left out.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._jsonnum import is_finite_number, is_int
from .extract_resistance_graph import (
    DEFAULT_MAX_DECOMPOSITION_CELLS,
    MAX_GRAPH_EDGES,
    MAX_GRAPH_NODES,
    MAX_GRAPH_TERMINALS,
)
from .extract_spef import ExtractError

#: Builder keyword -> the flag that sets it, on both ``klt extract`` and
#: ``klt pex``. Every cap list a message names follows this order.
RESISTANCE_GRAPH_CAP_FLAGS: dict[str, str] = {
    "max_terminals": "--resistance-graph-max-terminals",
    "max_cells": "--resistance-graph-max-cells",
    "max_nodes": "--resistance-graph-max-nodes",
    "max_edges": "--resistance-graph-max-edges",
}

#: The mapping key of the per-net time budget, in seconds (issue #11175).
NET_SECONDS_KEY = "max_net_seconds"

#: Every key a request mapping may set -> its flag.
RESISTANCE_GRAPH_LIMIT_FLAGS: dict[str, str] = {
    **RESISTANCE_GRAPH_CAP_FLAGS,
    NET_SECONDS_KEY: "--resistance-graph-max-net-seconds",
}

#: Builder keyword -> the value :func:`build_resistance_graph` applies when
#: the cap is not given: the builder's own constants, never a second copy.
RESISTANCE_GRAPH_CAP_DEFAULTS: dict[str, int] = {
    "max_terminals": MAX_GRAPH_TERMINALS,
    "max_cells": DEFAULT_MAX_DECOMPOSITION_CELLS,
    "max_nodes": MAX_GRAPH_NODES,
    "max_edges": MAX_GRAPH_EDGES,
}

#: The explicit limits of one request: ``{builder keyword: positive integer}``,
#: plus :data:`NET_SECONDS_KEY` with a positive number of seconds.
ResistanceGraphCaps = Mapping[str, float]


def size_caps(caps: ResistanceGraphCaps | None) -> dict[str, Any]:
    """The entries of ``caps`` that are builder keywords."""
    return {
        key: value
        for key, value in (caps or {}).items()
        if key in RESISTANCE_GRAPH_CAP_FLAGS
    }


def _given_caps(caps: Mapping[Any, Any]) -> list[str]:
    """The limits ``caps`` sets, in :data:`RESISTANCE_GRAPH_LIMIT_FLAGS` order --
    never mapping iteration order, so a message cannot vary between runs."""
    return [key for key in RESISTANCE_GRAPH_LIMIT_FLAGS if key in caps]


def _reject_unknown_caps(caps: Mapping[Any, Any]) -> None:
    unknown = sorted(
        repr(key) for key in caps if key not in RESISTANCE_GRAPH_LIMIT_FLAGS
    )
    if unknown:
        raise ExtractError(
            f"unknown resistance graph cap {', '.join(unknown)}; expected one of "
            f"{', '.join(RESISTANCE_GRAPH_LIMIT_FLAGS)}"
        )


def _require_graph_for_caps(resistance_graph: bool, caps: Mapping[str, Any]) -> None:
    """Any set cap needs ``--resistance-graph``: without it there is no graph
    to apply the cap to, so a cap naming nothing is an error, not a no-op."""
    flags = [RESISTANCE_GRAPH_LIMIT_FLAGS[key] for key in _given_caps(caps)]
    if flags and not resistance_graph:
        verb = "requires" if len(flags) == 1 else "require"
        raise ExtractError(f"{', '.join(flags)} {verb} --resistance-graph")


def _validate_cap_values(caps: Mapping[str, Any]) -> None:
    """Every set cap is a positive integer (never a ``bool``, although
    ``True == 1``) and the time budget a positive finite number, checked in
    flag order so the first offender is named."""
    for key in _given_caps(caps):
        value = caps[key]
        if key == NET_SECONDS_KEY:
            valid, kind = is_finite_number(value) and value > 0, "number"
        else:
            valid, kind = is_int(value) and value >= 1, "integer"
        if not valid:
            raise ExtractError(
                f"{RESISTANCE_GRAPH_LIMIT_FLAGS[key]} must be a positive {kind} "
                f"(got {value!r})"
            )


def validate_resistance_graph_caps(resistance_graph: bool, caps: Any) -> None:
    """The ``--resistance-graph-max-*`` argument rules (issue #6964): ``caps``
    is ``None``, an empty mapping, or a mapping of builder keywords
    (:data:`RESISTANCE_GRAPH_CAP_FLAGS`) to positive integers and optionally
    :data:`NET_SECONDS_KEY` to a positive number, and is only meaningful
    together with ``resistance_graph``. Each rule lives in its own
    helper so this function and
    :func:`klayout_tools.extract_validate.validate_run_extract_args` both stay
    under the cyclomatic-complexity ratchet."""
    if caps is None:
        return
    if not isinstance(caps, Mapping):
        raise ExtractError(
            "resistance graph caps must be a mapping of builder keyword to "
            f"positive integer (got {type(caps).__name__}: {caps!r})"
        )
    _reject_unknown_caps(caps)
    _require_graph_for_caps(resistance_graph, caps)
    _validate_cap_values(caps)


def effective_resistance_graph_caps(
    caps: ResistanceGraphCaps | None,
) -> dict[str, float]:
    """All four caps a run applied: each explicit value, else the builder's
    default -- what a report echoes, in :data:`RESISTANCE_GRAPH_CAP_FLAGS`
    order. The time budget has no default, so it is added only when set."""
    effective = {
        key: (caps or {}).get(key, default)
        for key, default in RESISTANCE_GRAPH_CAP_DEFAULTS.items()
    }
    if NET_SECONDS_KEY in (caps or {}):
        effective[NET_SECONDS_KEY] = (caps or {})[NET_SECONDS_KEY]
    return effective

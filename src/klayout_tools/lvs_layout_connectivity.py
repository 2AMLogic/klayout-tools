"""Parse and replay connectivity options for inline LVS extraction."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .lvs_base import LvsError


def parse_join_same_named_nets(layout_spec: dict[str, Any]) -> bool:
    value = layout_spec.get("join_same_named_nets", False)
    if not isinstance(value, bool):
        raise LvsError("request.layout.join_same_named_nets must be a boolean")
    if value and not (layout_spec.get("file") and layout_spec.get("deck")):
        raise LvsError(
            "request.layout.join_same_named_nets requires inline extraction "
            "with request.layout.file and request.layout.deck"
        )
    return value


def parse_layout_hierarchical(layout_spec: Mapping[str, Any]) -> bool:
    """``request.layout.hierarchical`` (issue #11418): the opt-in that keeps
    the layout hierarchy through inline extraction and flattens afterwards,
    so a repeated device-bearing cell is extracted once per definition;
    default ``False`` (flat). Inline extraction only: ``true`` on the
    pre-extracted ``layout.netlist`` shape is an error, as for
    ``layout.def_net_names``."""
    value = layout_spec.get("hierarchical", False)
    if not isinstance(value, bool):
        raise LvsError("request.layout.hierarchical must be a boolean")
    if value and "netlist" in layout_spec:
        raise LvsError(
            "request.layout.hierarchical applies only to inline extraction "
            "(request.layout.file + request.layout.deck): a pre-extracted "
            "request.layout.netlist has already been extracted -- re-extract "
            "it with the opt-in by giving request.layout.file instead"
        )
    return value


def layout_connectivity_replay(committed: dict[str, Any]) -> dict[str, Any]:
    """Rebuild layout-side connectivity options from a committed report.

    ``join_same_named_nets`` and ``def_pins`` pass through verbatim, so a
    malformed recorded value is rejected by the request parsers on replay."""
    replay: dict[str, Any] = {}
    if "join_same_named_nets" in committed:
        replay["join_same_named_nets"] = committed["join_same_named_nets"]
    if committed.get("def_net_names") is True:
        replay["def_net_names"] = True
    if committed.get("hierarchical") is True:
        replay["hierarchical"] = True
    if committed.get("def_pins") is not None:
        replay["def_pins"] = committed["def_pins"]
    return replay

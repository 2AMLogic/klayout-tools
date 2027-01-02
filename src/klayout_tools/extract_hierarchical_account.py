"""How ``layout.hierarchical`` accounts for every request parameter (issue #11549).

Each parameter of
:func:`~klayout_tools.extract.extract_netlist_from_layout` is in exactly one
group below: forwarded to the hierarchical extractor, refused by name, shared
with the flat body, inert without a refused option, or a documented limit. The
refusal set is derived from the table here, and
``tests/test_extract_hierarchical_account.py`` fails on a parameter in none of
the groups.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

#: The parameters forwarded to
#: :func:`~klayout_tools.extract_hierarchical.extract_hierarchical_netlist`.
_HIERARCHICAL_PASSTHROUGH = (
    "apply_resistor_fixed_offset",
    "label_scope",
    "declared_pins",
    "rename_declared_pins",
    "tie_declared_pins",
    "dotted_renames_out",
    "extractor_out",
)


def _given(value: Any) -> bool:
    """Whether an optional request parameter was given."""
    return value is not None


_ABSTRACT_CELLS_FIELD = ("layout.abstract_cells and friends (--abstract-cells)", bool)
_RESISTANCE_GRAPH_FIELD = ("resistance_graph / emit_resistance_network", bool)

#: Every parameter ``layout.hierarchical`` refuses, in the order the error
#: names the first active one: each maps to the field it is named by and the
#: test of whether it is active. Parameters may share a field -- the three
#: ``abstract_cell_*`` inputs are one option, and so are the two resistance
#: graph switches.
_HIERARCHICAL_REFUSED: dict[str, tuple[str, Callable[[Any], bool]]] = {
    "top_cell_pins_only": ("top_cell_pins_only (--top-cell-pins)", bool),
    "def_net_names": ("def_net_names (--def-net-names)", bool),
    "def_pins": ("def_pins (--def-pins)", _given),
    "pin_source_cells": ("pin_source_cells (--pin-source-cells)", _given),
    "abstract_cell_patterns": _ABSTRACT_CELLS_FIELD,
    "abstract_cell_lef_paths": _ABSTRACT_CELLS_FIELD,
    "abstract_cell_pins": _ABSTRACT_CELLS_FIELD,
    "probes": ("probes (--probe)", bool),
    "parasitics_deck": ("parasitics", _given),
    "net_selectors": (
        "net_selectors (--critical-net, --parasitics-net, probe)",
        _given,
    ),
    "mom_net": ("mom_net (--mom-net)", _given),
    "substrate_spreading_net": (
        "substrate_spreading_net (--substrate-spreading)",
        _given,
    ),
    "hierarchical_cells": ("hierarchical_cells (--hierarchical-cells)", bool),
    "subcircuit_cell": ("subcircuit_cell (--subcircuit)", _given),
    "ignore_devices_in_cells": ("ignore_devices_in_cells", bool),
    "lvs_net_names": ("lvs_net_names (--net-names-from-lvs)", _given),
    "join_same_named_nets": ("join_same_named_nets", bool),
    "detect_dead_metal": ("detect_dead_metal", bool),
    "resistance_graph": _RESISTANCE_GRAPH_FIELD,
    "emit_resistance_network": _RESISTANCE_GRAPH_FIELD,
    "resistance_ports": ("resistance_ports", bool),
}

#: The parameters both paths read the same way, in the body around the
#: dispatch: the inputs it resolves (``path``, ``deck_name``, ``top``,
#: ``deck``, ``deck_options``, ``label_layers``), the dispatch itself, and
#: the diagnostics and out-parameters it fills after the extractor returns.
_HIERARCHICAL_SHARED: frozenset[str] = frozenset(
    {
        "path",
        "deck_name",
        "top",
        "deck",
        "deck_options",
        "label_layers",
        "hierarchical",
        "pdk_info",
        "layout_coverage",
        "missing_flavour_markers",
        "unsupported_devices",
    }
)

#: The parameters that only matter with one :data:`_HIERARCHICAL_REFUSED`
#: parameter, each mapped to that one: the flat extractor reads them only
#: inside the branch its option opens (``probe_results`` without ``probes``,
#: the parasitics selectors without ``parasitics_deck``), or the shared body
#: does (``subcircuit_info``, ``hierarchy_placements``). Refused with it.
#: ``lvs_net_names_out`` and ``ignored_device_cells_out`` are out-parameters:
#: the refusal fires on the input that fills them, so a list passed without
#: that input is accepted and stays empty.
_HIERARCHICAL_INERT: dict[str, str] = {
    "mom_background_permittivity": "mom_net",
    "probe_results": "probes",
    "critical_nets": "parasitics_deck",
    "parasitics_nets": "parasitics_deck",
    "parasitics_top_cell_only": "parasitics_deck",
    "parasitics_exclude_mom_cap_metal": "parasitics_deck",
    "resistance_graph_r_cut_ohm": "resistance_graph",
    "resistance_graph_caps": "resistance_graph",
    "subcircuit_info": "subcircuit_cell",
    "hierarchy_placements": "hierarchical_cells",
    "lvs_net_names_out": "lvs_net_names",
    "ignored_device_cells_out": "ignore_devices_in_cells",
    "abstract_contacts_out": "abstract_cell_patterns",
    "abstract_lefs_out": "abstract_cell_patterns",
}

#: The out-parameters the hierarchical path leaves unfilled, each with the
#: reason -- a documented limit, not an oversight. ``klt lvs`` creates a
#: ``LayoutNetLocations`` for every inline layout, and this path never binds
#: it: ``locate`` reads shapes back by ``Net.cluster_id``, unique across a
#: flat extraction only, so bound here it could report another occurrence's
#: box. Its report omits ``layout_locations`` and anchors every net
#: ``null`` (``docs/cli/lvs.md``, "No layout locations.").
_HIERARCHICAL_LIMITS: dict[str, str] = {
    "net_locations": (
        "never bound: cluster ids are not unique across a hierarchical "
        "extraction, so a location read back by one could be another "
        "occurrence's"
    ),
}


def _hierarchical_unsupported(**request: Any) -> dict[str, bool]:
    """The request fields ``layout.hierarchical`` refuses, mapped to whether
    each is active, in the order
    :func:`~klayout_tools.extract_hierarchical_preflight._validate_hierarchical_request`
    should name them.

    ``request`` holds the value of every :data:`_HIERARCHICAL_REFUSED`
    parameter by name, as the caller received it; the table says whether each
    is active and which field it is named by."""
    unsupported: dict[str, bool] = {}
    for name, (field, active) in _HIERARCHICAL_REFUSED.items():
        is_active = active(request[name])
        unsupported[field] = unsupported.get(field, False) or is_active
    return unsupported

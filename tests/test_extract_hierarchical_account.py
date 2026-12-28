"""How ``layout.hierarchical`` accounts for every request parameter (issue #11549).

Every ``extract_netlist_from_layout`` parameter is forwarded, refused by name,
shared with the flat body, inert without a refused option, or a documented
limit; these tests pin that account and the behaviour it claims.
"""

from __future__ import annotations

import inspect
import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

import klayout.db as kdb
import pytest

from _extract_hierarchical_support import (
    _write_layout,
    write_side4,
)
from klayout_tools.decks import get_parasitics_deck
from klayout_tools.extract import ExtractError, extract_netlist_from_layout
from klayout_tools.extract_declared_ports import ResistancePort
from klayout_tools.extract_hierarchical_account import (
    _HIERARCHICAL_INERT,
    _HIERARCHICAL_LIMITS,
    _HIERARCHICAL_PASSTHROUGH,
    _HIERARCHICAL_REFUSED,
    _HIERARCHICAL_SHARED,
    _hierarchical_unsupported,
)
from klayout_tools.extract_net_locations import LayoutNetLocations
from klayout_tools.extract_net_renames import LvsNetNames
from klayout_tools.extract_netselect import NetSelectors


@pytest.fixture
def side4(tmp_path: Path) -> str:
    return write_side4(tmp_path)


#: Every field the refusal table names, with one request that activates it.
#: The three ``abstract_cell_*`` inputs and the two resistance graph switches
#: share a field each, so each of their parameters has a case.
_REFUSED_CASES = [
    ({"top_cell_pins_only": True}, "top_cell_pins_only (--top-cell-pins)"),
    ({"def_net_names": True}, "def_net_names (--def-net-names)"),
    ({"def_pins": frozenset({"A"})}, "def_pins (--def-pins)"),
    (
        {"pin_source_cells": frozenset({"pmos"})},
        "pin_source_cells (--pin-source-cells)",
    ),
    (
        {"abstract_cell_patterns": ("pmos",)},
        "layout.abstract_cells and friends (--abstract-cells)",
    ),
    (
        {"abstract_cell_lef_paths": ("none.lef",)},
        "layout.abstract_cells and friends (--abstract-cells)",
    ),
    (
        {"abstract_cell_pins": {"pmos": {"A": [[67, 5, 100, 100]]}}},
        "layout.abstract_cells and friends (--abstract-cells)",
    ),
    ({"probes": ({"layer": "poly", "x": 0.35, "y": 0.6},)}, "probes (--probe)"),
    ({"parasitics_deck": get_parasitics_deck("sky130")}, "parasitics"),
    (
        {"net_selectors": NetSelectors()},
        "net_selectors (--critical-net, --parasitics-net, probe)",
    ),
    ({"mom_net": "vdd"}, "mom_net (--mom-net)"),
    (
        {"substrate_spreading_net": "vdd"},
        "substrate_spreading_net (--substrate-spreading)",
    ),
    (
        {"hierarchical_cells": ("pmos",)},
        "hierarchical_cells (--hierarchical-cells)",
    ),
    ({"subcircuit_cell": "pmos"}, "subcircuit_cell (--subcircuit)"),
    ({"ignore_devices_in_cells": ("pmos",)}, "ignore_devices_in_cells"),
    (
        {"lvs_net_names": LvsNetNames(rows=(), report_sha256=None)},
        "lvs_net_names (--net-names-from-lvs)",
    ),
    ({"join_same_named_nets": True}, "join_same_named_nets"),
    ({"detect_dead_metal": True}, "detect_dead_metal"),
    ({"resistance_graph": True}, "resistance_graph / emit_resistance_network"),
    (
        {"emit_resistance_network": True},
        "resistance_graph / emit_resistance_network",
    ),
    (
        {"resistance_ports": (ResistancePort("p", "A", "li1", edge="left"),)},
        "resistance_ports",
    ),
]


@pytest.mark.parametrize("kwargs, field", _REFUSED_CASES)
def test_unsupported_options_are_refused_by_name(side4, kwargs, field):
    with pytest.raises(ExtractError, match=re.escape(field)):
        extract_netlist_from_layout(
            side4,
            "sky130",
            hierarchical=True,
            **{"detect_dead_metal": False, **kwargs},
        )


def test_every_refused_parameter_is_refused_by_its_own_value():
    """The refusal table and the cases above name the same fields, and no
    parameter is refused by default: a parameter added to the table without
    a case (or vice versa) fails here."""
    inactive = _hierarchical_unsupported(**dict.fromkeys(_HIERARCHICAL_REFUSED))
    assert {field for _kwargs, field in _REFUSED_CASES} == set(inactive)
    assert not any(inactive.values())


def test_hierarchical_unsupported_requires_every_refused_parameter():
    """The call site passes every refused parameter by name: one the table
    lists and the call site forgot is a ``KeyError``, never a silent pass."""
    request = dict.fromkeys(_HIERARCHICAL_REFUSED)
    del request["probes"]
    with pytest.raises(KeyError, match="probes"):
        _hierarchical_unsupported(**request)


#: How the hierarchical path accounts for each ``extract_netlist_from_layout``
#: parameter: the group name -> the parameters it holds.
_ACCOUNT_GROUPS = {
    "forwarded": _HIERARCHICAL_PASSTHROUGH,
    "refused": _HIERARCHICAL_REFUSED,
    "shared": _HIERARCHICAL_SHARED,
    "inert": _HIERARCHICAL_INERT,
    "limit": _HIERARCHICAL_LIMITS,
}


def _unaccounted(parameters: Iterable[str]) -> set[str]:
    """The parameters no group lists."""
    listed = {name for names in _ACCOUNT_GROUPS.values() for name in names}
    return set(parameters) - listed


def test_every_parameter_is_accounted_for_on_the_hierarchical_path():
    """AC1 (issue #11549): forwarded, refused, shared with the flat body,
    inert without a refused option, or a documented limit -- nothing else.
    A parameter in two groups, or an inert one hanging off a parameter that
    is not refused, is as wrong as one in none."""
    parameters = inspect.signature(extract_netlist_from_layout).parameters
    assert _unaccounted(parameters) == set()
    listed = Counter(name for names in _ACCOUNT_GROUPS.values() for name in names)
    assert [name for name, count in listed.items() if count > 1] == []
    assert set(_HIERARCHICAL_INERT.values()) <= set(_HIERARCHICAL_REFUSED)


def test_an_unlisted_parameter_fails_the_account():
    """AC1: a parameter added to the signature and to no group is caught."""
    assert _unaccounted(["path", "hierarchical", "future_option"]) == {"future_option"}


def test_dotted_renames_out_is_filled_the_same_on_both_paths(tmp_path: Path):
    """AC3 (issue #11549): the hierarchical path ran the dotted-name rewrite
    for its warnings and dropped the triples; `dotted_renames_out` now gets
    the flat path's `(circuit, before, after)` list."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("pads")
    top.shapes(layout.layer(67, 20)).insert(kdb.Box(0, 0, 400, 400))
    top.shapes(layout.layer(67, 5)).insert(kdb.Text("XBIAS.vb1", 200, 200))
    path = _write_layout(tmp_path / "dotted.gds", layout)

    renames = {}
    for hierarchical in (False, True):
        out: list[tuple[str, str, str]] = []
        netlist = extract_netlist_from_layout(
            path,
            "sky130",
            detect_dead_metal=False,
            hierarchical=hierarchical,
            dotted_renames_out=out,
        )[0]
        renames[hierarchical] = list(out)
        names = {net.name for net in netlist.circuit_by_name("pads").each_net()}
        assert names == {"XBIAS_vb1"}
    assert renames[False] == [("pads", "XBIAS.vb1", "XBIAS_vb1")]
    assert renames[True] == renames[False]


def test_net_locations_is_a_documented_limit(side4):
    """AC2 (issue #11549): `LayoutNetLocations` reads shapes back by
    `cluster_id`, unique across a flat extraction only, so the hierarchical
    path leaves it unbound and `locate` answers `None` for every net --
    listed as a limit, with that reason, rather than silently dropped."""
    assert "cluster" in _HIERARCHICAL_LIMITS["net_locations"]
    locations = {False: LayoutNetLocations(), True: LayoutNetLocations()}
    for hierarchical, handle in locations.items():
        netlist = extract_netlist_from_layout(
            side4,
            "sky130",
            detect_dead_metal=False,
            hierarchical=hierarchical,
            net_locations=handle,
        )[0]
        nets = list(netlist.circuit_by_name("array").each_net())
        located = [handle.locate(net) for net in nets]
        if hierarchical:
            assert located == [None] * len(nets)
        else:
            assert any(located)
            assert all(
                found is None or set(found) == {"cell", "layer", "datatype", "bbox_um"}
                for found in located
            )

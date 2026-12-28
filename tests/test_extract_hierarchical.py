"""Opt-in hierarchical sky130 extraction (issue #11418).

The opt-in derives the deck's layers on a ``RecursiveShapeIterator`` so a
repeated device-bearing cell is extracted once per definition, then lifts
every probed occurrence into a net of its own before flattening. The
fixture is the ``scripts/sky130_hierarchical_extract_bench.py`` PMOS array
(side 4: 16 instances, two private diffusions per instance, a shared gate
column and well row per row and column).
"""

from __future__ import annotations

import importlib.util
import inspect
import re
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.decks import get_extraction_deck, get_parasitics_deck
from klayout_tools.extract import (
    _HIERARCHICAL_INERT,
    _HIERARCHICAL_LIMITS,
    _HIERARCHICAL_PASSTHROUGH,
    _HIERARCHICAL_REFUSED,
    _HIERARCHICAL_SHARED,
    ExtractError,
    _hierarchical_unsupported,
    extract_netlist_from_layout,
)
from klayout_tools.extract_declared_ports import ResistancePort
from klayout_tools.extract_hierarchical import (
    HIERARCHY_PROPERTY,
    OccurrenceResolver,
    bind_unbound_pins,
    extract_hierarchical_netlist,
)
from klayout_tools.extract_hierarchical_preflight import HIERARCHICAL_DECKS
from klayout_tools.extract_net_locations import LayoutNetLocations
from klayout_tools.extract_net_renames import LvsNetNames
from klayout_tools.extract_netselect import NetSelectors

_SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "scripts"
    / ("sky130_hierarchical_extract_bench.py")
)
_spec = importlib.util.spec_from_file_location("sky130_hierarchical_bench", _SCRIPT)
assert _spec is not None and _spec.loader is not None
bench = importlib.util.module_from_spec(_spec)
sys.modules["sky130_hierarchical_bench"] = bench
_spec.loader.exec_module(bench)

LEFT, RIGHT = (350, 600), (1650, 600)  # the two private diffusions of a row


@pytest.fixture
def side4(tmp_path: Path) -> str:
    path = tmp_path / "array.gds"
    bench.write_array(path, 4)
    return str(path)


def _counts(netlist: kdb.Netlist, top: str = "array") -> tuple[int, int]:
    circuit = netlist.circuit_by_name(top)
    return (
        sum(1 for _ in circuit.each_device()),
        sum(1 for _ in circuit.each_net()),
    )


def test_only_sky130_is_modelled():
    assert HIERARCHICAL_DECKS == frozenset({"sky130"})


def test_opt_in_keeps_hierarchy_through_native_extraction(side4):
    """AC1: the derived layers reach KLayout hierarchically (one circuit per
    cell definition, the array's 16 instances as subcircuits), and the
    flattened result is the flat baseline."""
    flat = extract_netlist_from_layout(side4, "sky130", detect_dead_metal=False)
    owners: list[kdb.LayoutToNetlist] = []
    deep = extract_netlist_from_layout(
        side4,
        "sky130",
        detect_dead_metal=False,
        hierarchical=True,
        extractor_out=owners,
    )
    assert _counts(flat[0]) == (16, 40)
    assert _counts(deep[0]) == (16, 40)
    assert deep[0].circuit_by_name("array").property(HIERARCHY_PROPERTY) == [2, 16, 0]
    assert flat[0].circuit_by_name("array").property(HIERARCHY_PROPERTY) is None
    assert sum(1 for _ in deep[0].each_circuit()) == 1


def test_opt_in_omitted_is_the_flat_path(side4):
    """AC1: the baseline request is unchanged -- no occurrence stage, no
    hierarchy property, one circuit straight out of the extractor."""
    owners: list[kdb.LayoutToNetlist] = []
    netlist = extract_netlist_from_layout(
        side4, "sky130", detect_dead_metal=False, extractor_out=owners
    )[0]
    assert sum(1 for _ in netlist.each_circuit()) == 1
    assert netlist.circuit_by_name("array").property(HIERARCHY_PROPERTY) is None


def test_hierarchical_cells_output_format_is_independent(side4):
    """AC1: `--hierarchical-cells` still reconstructs output hierarchy on the
    flat default, and is refused by name with the opt-in."""
    placements: dict[int, list[dict[str, object]]] = {}
    extract_netlist_from_layout(
        side4,
        "sky130",
        detect_dead_metal=False,
        hierarchical_cells=("pmos",),
        hierarchy_placements=placements,
    )
    assert len(placements) == 16
    with pytest.raises(ExtractError, match="hierarchical_cells"):
        extract_netlist_from_layout(
            side4,
            "sky130",
            detect_dead_metal=False,
            hierarchical=True,
            hierarchical_cells=("pmos",),
        )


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


def test_other_decks_are_refused(tmp_path: Path):
    path = tmp_path / "empty.gds"
    layout = kdb.Layout()
    layout.create_cell("top")
    layout.write(str(path))
    with pytest.raises(ExtractError, match="sky130"):
        extract_netlist_from_layout(
            str(path), "gf180mcu", detect_dead_metal=False, hierarchical=True
        )


def test_unmodelled_device_geometry_is_refused(tmp_path: Path):
    """A resistor marker switches on a device family this path does not
    transcribe: refused naming the layer, never extracted as a smaller
    netlist. An implant the flat path never reads is not a refusal."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("array")
    cell.shapes(layout.layer(93, 44)).insert(kdb.Box(0, 0, 100, 100))  # nsdm: ignored
    path = tmp_path / "implants.gds"
    layout.write(str(path))
    extract_netlist_from_layout(
        str(path), "sky130", detect_dead_metal=False, hierarchical=True
    )
    cell.shapes(layout.layer(66, 13)).insert(kdb.Box(0, 0, 100, 100))  # poly_res mark
    path = tmp_path / "resistor.gds"
    layout.write(str(path))
    with pytest.raises(ExtractError, match="66/13"):
        extract_netlist_from_layout(
            str(path), "sky130", detect_dead_metal=False, hierarchical=True
        )


def _hierarchical_extractor(layout: kdb.Layout, top: kdb.Cell):
    """The bench prototype's extractor: the derived layers, hierarchically."""
    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top, []))
    active, poly, well = (
        l2n.make_polygon_layer(layout.layer(*layer), name)
        for layer, name in (
            (bench.ACTIVE, "active"),
            (bench.POLY, "poly"),
            (bench.NWELL, "well"),
        )
    )
    p_active = active & well
    gate, sd = p_active & poly, p_active - poly
    l2n.register(gate, "gate")
    l2n.register(sd, "sd")
    l2n.extract_devices(
        kdb.DeviceExtractorMOS4Transistor("pfet"),
        {"SD": sd, "G": gate, "W": well},
    )
    for conductor in (sd, gate, poly, well):
        l2n.connect(conductor)
    l2n.connect(gate, poly)
    l2n.extract_netlist()
    return l2n, sd


def test_occurrence_naming_is_per_instance(side4):
    """AC2: two private diffusions share a leaf net and differ only in their
    instance path. Naming each through the occurrence-aware path keeps each
    name on its own coordinate after flattening; the shared gate columns and
    well rows stay connected."""
    layout = kdb.Layout()
    layout.read(side4)
    l2n, sd = _hierarchical_extractor(layout, layout.top_cell())
    netlist = l2n.netlist()
    top = netlist.circuit_by_name("array")
    path: list[kdb.SubCircuit] = []
    left = l2n.probe_net(sd, kdb.Point(*LEFT), path)
    right_path: list[kdb.SubCircuit] = []
    right = l2n.probe_net(sd, kdb.Point(*RIGHT), right_path)
    assert left is not None and right is not None
    assert left.circuit().name == "pmos"
    assert (left.circuit().name, left.cluster_id) == (  # one shared leaf net
        right.circuit().name,
        right.cluster_id,
    )
    assert [sc.id() for sc in path] != [sc.id() for sc in right_path]

    resolver = OccurrenceResolver(l2n, top)
    named_left = resolver.name_at(sd, kdb.Point(*LEFT), "LEFT")
    named_right = resolver.name_at(sd, kdb.Point(*RIGHT), "RIGHT")
    assert not left.name  # the shared leaf net itself is untouched
    assert len(resolver.lifted) == 2
    assert named_left.cluster_id != named_right.cluster_id

    netlist.flatten()
    flat = netlist.circuit_by_name("array")
    assert _counts(netlist) == (16, 40)
    names = {net.name: net for net in flat.each_net() if net.name}
    assert set(names) == {"LEFT", "RIGHT"}
    for point, name in ((LEFT, "LEFT"), (RIGHT, "RIGHT")):
        net = names[name]
        device = min(
            flat.each_device(),
            key=lambda d: (
                abs(d.trans.disp.x * 1000 - point[0])
                + abs(d.trans.disp.y * 1000 - point[1])
            ),
        )
        terminals = {device.net_for_terminal(t).cluster_id for t in range(2)}
        assert net.cluster_id in terminals

    # Four gate columns and four well rows, each spanning its four instances.
    fanout = Counter(sum(1 for _ in net.each_terminal()) for net in flat.each_net())
    assert fanout[4] == 8
    assert fanout[1] == 32


def test_routed_nets_cross_instance_boundaries(side4):
    """AC2: a conductor that genuinely leaves the cell is one net, pinned by
    the extractor, and resolves to the same top-circuit net from either side
    of the boundary -- never lifted into two."""
    layout = kdb.Layout()
    layout.read(side4)
    l2n, _sd = _hierarchical_extractor(layout, layout.top_cell())
    gate = l2n.layer_by_name("gate")
    resolver = OccurrenceResolver(l2n, l2n.netlist().circuit_by_name("array"))
    column_top = resolver.probe(gate, kdb.Point(650, 5000))
    column_bottom = resolver.probe(gate, kdb.Point(650, 500))
    assert column_top is not None and column_bottom is not None
    assert column_top.cluster_id == column_bottom.cluster_id
    assert resolver.lifted == []
    assert sum(1 for _ in column_top.each_subcircuit_pin()) == 4


def test_production_path_matches_flat_on_labelled_repeats(tmp_path: Path):
    """The label reconciliation by occurrence: a net labelled in the top cell
    and inside an instance gets the flat extractor's alphabetical join, and
    the net label positions land on the surviving nets."""
    path = tmp_path / "labelled.gds"
    layout = kdb.Layout()
    layout.dbu = 0.001
    leaf = layout.create_cell("unit")
    layer = lambda pair: layout.layer(*pair)  # noqa: E731
    leaf.shapes(layer(bench.ACTIVE)).insert(kdb.Box(200, 450, 1100, 850))
    leaf.shapes(layer(bench.POLY)).insert(kdb.Box(575, 0, 725, bench.PITCH))
    leaf.shapes(layer(bench.NWELL)).insert(kdb.Box(0, 150, bench.PITCH, 1150))
    leaf.shapes(layer((66, 44))).insert(kdb.Box(550, 500, 650, 600))
    leaf.shapes(layer((67, 20))).insert(kdb.Box(500, 500, 1500, 600))
    leaf.shapes(layer((67, 5))).insert(kdb.Text("zz_leaf", 550, 550))
    leaf.shapes(layer((67, 5))).insert(kdb.Text("", 560, 550))
    top = layout.create_cell("array")
    top.insert(
        kdb.CellInstArray(
            leaf.cell_index(),
            kdb.Trans(),
            kdb.Vector(bench.PITCH, 0),
            kdb.Vector(0, bench.PITCH),
            4,
            1,
        )
    )
    top.shapes(layer((67, 5))).insert(kdb.Text("aaa_top", 1400, 550))
    top.shapes(layer((67, 5))).insert(kdb.Text("mmm_top", 1200, 550))
    layout.write(str(path))

    flat = extract_netlist_from_layout(str(path), "sky130", detect_dead_metal=False)
    owners: list[kdb.LayoutToNetlist] = []
    deep = extract_netlist_from_layout(
        str(path),
        "sky130",
        detect_dead_metal=False,
        hierarchical=True,
        extractor_out=owners,
    )
    flat_top = flat[0].circuit_by_name("array")
    deep_top = deep[0].circuit_by_name("array")
    assert _counts(flat[0]) == _counts(deep[0])
    assert sorted(p.name() for p in flat_top.each_pin()) == sorted(
        p.name() for p in deep_top.each_pin()
    )
    assert "aaa_top,mmm_top,zz_leaf" in {p.name() for p in deep_top.each_pin()}
    assert flat[12]  # the flat path read label positions off its extractor
    flat_labels = sorted(
        sorted(e["text"] for e in entries) for entries in flat[12].values()
    )
    deep_labels = sorted(
        sorted(e["text"] for e in entries) for entries in deep[12].values()
    )
    assert flat_labels == deep_labels
    assert any("" in entries for entries in deep_labels)


def test_declared_pins_are_supported(side4):
    owners: list[kdb.LayoutToNetlist] = []
    netlist, _top, *_rest = extract_netlist_from_layout(
        side4,
        "sky130",
        detect_dead_metal=False,
        hierarchical=True,
        declared_pins=frozenset(),
        extractor_out=owners,
    )
    assert _counts(netlist) == (16, 40)


def test_extractor_contract_matches_flat_tuple_shape(side4):
    deck = get_extraction_deck("sky130")
    layout = kdb.Layout()
    layout.read(side4)
    result = extract_hierarchical_netlist(
        layout, layout.top_cell(), deck, deck_name="sky130"
    )
    assert len(result) == 14
    assert result[12] is None  # substrate_taps: no parasitics in this path


def _write_layout(path: Path, layout: kdb.Layout) -> str:
    layout.write(str(path))
    return str(path)


@pytest.mark.parametrize("below_top", [False, True])
def test_reserved_annotation_geometry_is_refused(tmp_path: Path, below_top: bool):
    """The flat path black-boxes what a 990-999 shape covers; this path does
    not, so it refuses rather than extracting the covered devices."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("array")
    target = top
    if below_top:
        target = layout.create_cell("unit")
        top.insert(kdb.CellInstArray(target.cell_index(), kdb.Trans()))
    target.shapes(layout.layer(990, 0)).insert(kdb.Box(0, 0, 100, 100))
    path = _write_layout(tmp_path / "reserved.gds", layout)
    with pytest.raises(ExtractError, match="reserved annotation .*990/0"):
        extract_netlist_from_layout(
            path, "sky130", detect_dead_metal=False, hierarchical=True
        )


def _both_modes(path: str, **kwargs):
    """``(netlist, label positions by net name)`` for flat, then hierarchical."""
    for hierarchical in (False, True):
        owners: list[kdb.LayoutToNetlist] = []
        result = extract_netlist_from_layout(
            path,
            "sky130",
            detect_dead_metal=False,
            hierarchical=hierarchical,
            extractor_out=owners,
            **kwargs,
        )
        circuit = next(result[0].each_circuit_top_down())
        positions = sorted(
            (
                circuit.net_by_cluster_id(cluster_id).expanded_name(),
                [(e["text"], e["x_um"], e["y_um"]) for e in entries],
            )
            for cluster_id, entries in result[12].items()
        )
        names = sorted(net.name for net in circuit.each_net() if net.name)
        yield names, positions


def test_label_positions_of_floating_pads_keep_their_net(tmp_path: Path):
    """The purge removes and recreates device-free pinned nets; each label
    position still belongs to the net it names."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("pads")
    for index in range(4):
        x = index * 1000
        top.shapes(layout.layer(67, 20)).insert(kdb.Box(x, 0, x + 400, 400))
        top.shapes(layout.layer(67, 5)).insert(kdb.Text(f"pad{index}", x + 200, 200))
    path = _write_layout(tmp_path / "pads.gds", layout)

    flat, deep = _both_modes(path)
    assert flat == deep
    assert [(name, entries[0][0]) for name, entries in deep[1]] == [
        (f"pad{index}", f"pad{index}") for index in range(4)
    ]


def test_shared_label_layer_names_every_connected_conductor(tmp_path: Path):
    """A ``label_layers`` override may give two conductor roles one layer: a
    text there names whichever of them it lies on -- and only those, not a
    conductor merely connected to one (a contacted li pad is not poly, a
    substrate tap is not the well)."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("t")

    def draw(pair: tuple[int, int], shape) -> None:
        top.shapes(layout.layer(*pair)).insert(shape)

    draw((66, 20), kdb.Box(0, 0, 1000, 200))  # poly under an uncontacted li
    draw((67, 20), kdb.Box(0, 0, 1000, 200))
    draw((67, 5), kdb.Text("both", 500, 100))
    draw((66, 20), kdb.Box(0, 1000, 200, 1200))  # bare poly
    draw((67, 5), kdb.Text("gate", 100, 1100))
    draw((65, 44), kdb.Box(2000, 0, 2200, 200))  # substrate tap, no well over it
    draw((64, 5), kdb.Text("subtap", 2100, 100))
    draw((64, 20), kdb.Box(5000, 0, 5200, 200))
    draw((67, 20), kdb.Box(3000, 0, 3200, 200))  # li contacted down to poly
    draw((66, 44), kdb.Box(3050, 50, 3150, 150))
    draw((66, 20), kdb.Box(3000, 0, 3100, 800))
    draw((67, 5), kdb.Text("pad", 3180, 100))
    path = _write_layout(tmp_path / "shared.gds", layout)

    flat, deep = _both_modes(path, label_layers={"poly": (67, 5)})
    assert flat == deep
    assert deep[0] == ["both", "both", "gate", "pad", "vsubs"]


def test_lifting_a_pin_binds_only_its_own_instances(side4):
    layout = kdb.Layout()
    layout.read(side4)
    l2n, sd = _hierarchical_extractor(layout, layout.top_cell())
    netlist = l2n.netlist()
    top = netlist.circuit_by_name("array")
    pmos = netlist.circuit_by_name("pmos")
    # Pin IDs are local to each circuit. Give an unrelated instance an
    # unbound pin with the same ID that the next lift will allocate.
    other = kdb.Circuit()
    other.name = "other"
    netlist.add(other)
    pin_id = pmos.pin_count()
    for i in range(pin_id + 1):
        other.create_pin(f"p{i}")
    unrelated = top.create_subcircuit(other)

    resolver = OccurrenceResolver(l2n, top)
    assert resolver.probe(sd, kdb.Point(*LEFT)) is not None
    assert all(ref.net_for_pin(pin_id) is not None for ref in pmos.each_ref())
    assert unrelated.net_for_pin(pin_id) is None
    bind_unbound_pins(netlist)
    assert unrelated.net_for_pin(pin_id) is not None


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

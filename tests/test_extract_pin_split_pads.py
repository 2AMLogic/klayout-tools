"""Nets with a label on a square pad in ``klt pex --resistance-network`` (#10739).

A label on metal with equal spans attaches at a 2 x 2 DBU point. The split
checks every terminal pair against bounds for 0.5 um square probes.
The independent references are four-neighbour sheet solutions with those
probes: 4.70 ohm for the routed pad and 0.1415 ohm for the pad alone (#10739).
"""

from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools import (
    _time_budget,
    extract_graph_mesh,
    extract_pin_split,
    extract_progress,
    extract_resistance_graph,
)
from klayout_tools import extract as extract_module
from klayout_tools.extract_graph_ports import PinSite
from klayout_tools.extract_network_mapping import TerminalMapping
from klayout_tools.extract_pin_split import (
    SplitPin,
    SplitPins,
    _point_reason,
    _probe_box,
    split_pin_plan,
)
from klayout_tools.extract_probe_bounds import POINT_TOLERANCE
from klayout_tools.extract_resistance_graph import RoleInput
from test_extract_pin_split import (
    DECK,
    METAL1,
    _draw,
    _label,
    _nmos,
    _Run,
    joined_deck,  # noqa: F401 (pytest fixture)
)
from test_extract_resistance_network_plates import _bottom_plate_bus

#: What the independent sheet solution gives for the routed pad, and for the
#: pad alone, with 0.5 um probes at the pad labels.
ROUTE_OHM, PAD_OHM = 4.70, 0.1415

_REDUCED = {"code": "spreading_mesh_reduced", "message": "", "detail": {}}


def _pad_and_wire(pad_height, *labels, wire_length=100000):
    """A 60 um wide bond pad, labelled in its centre, with a 2 um wide wire
    that leaves near the pad's lower edge, out of line with the label."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("tiny")
    _draw(top, METAL1, 0, 0, 60000, pad_height)
    end = 60000 + wire_length
    _draw(top, METAL1, 60000, 2000, end, 4000)
    for label in (("PAD", 30000, pad_height // 2), ("AIN", end - 1000, 3000), *labels):
        _label(top, *label)
    return layout


def _pad_only(dbu=0.001):
    """A 20 x 20 um Metal1 square, labelled 5 um in from either corner."""
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("tiny")
    edge = round(20 / dbu)
    _draw(top, METAL1, 0, 0, edge, edge)
    _label(top, "PAD", edge // 4, edge // 4)
    _label(top, "AIN", 3 * edge // 4, 3 * edge // 4)
    return layout


def test_a_short_route_stays_joined_when_both_coarse_solves_read_high(
    tmp_path, cross_check
):
    # A 0.5 um probe on the independent sheet gives 0.374 ohm. The point
    # and unrefined probe gave 0.701 and 0.629 ohm, agreeing to within 30%.
    run = _Run(tmp_path, _pad_and_wire(60000, wire_length=4000))
    assert run.ports == ["AIN|PAD"]
    assert run.labels("AIN|PAD")["reason"] == "point_label_spreading"
    _, probe = cross_check
    assert probe["pair_resistance_ohm"][0][1] == pytest.approx(0.374, rel=0.05)


def test_a_small_pad_stays_joined_at_50_nm_dbu(tmp_path, cross_check):
    # The same physical sheet and 0.5 um probe still give 0.1415 ohm.
    # The point had given 0.223 ohm at this coarser layout DBU.
    run = _Run(tmp_path, _pad_only(dbu=0.05))
    assert run.ports == ["AIN|PAD"]
    assert run.labels("AIN|PAD")["reason"] == "point_label_spreading"
    _, probe = cross_check
    assert probe["pair_resistance_ohm"][0][1] == pytest.approx(PAD_OHM, rel=0.05)


@pytest.mark.parametrize(
    ("make_layout", "sheet_ohm"),
    [
        pytest.param(lambda: _pad_only(dbu=1 / 6), 0.141520, id="three-dbu-probe"),
        pytest.param(
            lambda: _pad_and_wire(60000, wire_length=5000), 0.418966, id="5um-route"
        ),
    ],
)
@pytest.mark.parametrize("tied", [False, True], ids=["joined", "declared-tie"])
def test_reference_mesh_error_cannot_consume_the_physical_tolerance(
    tmp_path,
    cross_check,
    make_layout,
    sheet_ohm,
    tied,
    joined_deck,  # noqa: F811
):
    # Independent 0.09 ohm/square sheet with four neighbours per interior
    # cell, 0.5 um square pad probes and a full-width electrode at the wire
    # label. Refining from 0.125 to 0.0625 um cells gives the values above
    # from 0.144989 and 0.421051 ohm respectively. On the 5 um route the
    # upper bound alone would allow a split 32 % above the sheet reference.
    options = (
        dict(declared_pins=frozenset({"AIN", "PAD"}), tie_declared_pins=True)
        if tied
        else {}
    )
    run = _Run(tmp_path, make_layout(), **options)
    assert run.ports == (["AIN", "PAD"] if tied else ["AIN|PAD"])
    assert run.labels("AIN" if tied else "AIN|PAD") == {
        "labels": ["AIN", "PAD"],
        "separate_pins": False,
        "reason": "point_label_spreading",
        "pins": [],
    }
    assert run.ties() == ([["Rtie_PAD", "PAD", "AIN", "1u"]] if tied else [])
    assert run.deck == joined_deck(make_layout(), **options)
    candidate, upper, lower = (
        graph["pair_resistance_ohm"][0][1] for graph in cross_check
    )
    assert lower < sheet_ohm < upper
    assert (
        (1 + POINT_TOLERANCE) * sheet_ohm < candidate <= (1 + POINT_TOLERANCE) * upper
    )


def test_probe_lower_bound_must_fit_the_graph_cap(tmp_path, cross_check):
    run = _Run(
        tmp_path, _pad_and_wire(60000), resistance_graph_caps={"max_nodes": 2250}
    )
    assert run.ports == ["AIN|PAD"]
    pin_labels = run.labels("AIN|PAD")
    assert pin_labels["reason"] == "graph_too_large"
    candidate, upper, lower = cross_check
    assert candidate["status"] == upper["status"] == "ok"
    # The refused probe graph is discarded; the public block keeps its limit.
    (diagnostic,) = pin_labels["diagnostics"]
    assert diagnostic == lower["diagnostics"][0]
    assert diagnostic["code"] == "graph_too_large"
    assert diagnostic["detail"]["nodes"] > diagnostic["detail"]["max_nodes"] == 2250


def test_lower_probe_reports_its_own_size_and_uses_the_net_budget(
    tmp_path, monkeypatch
):
    now = 0.0
    monkeypatch.setattr(_time_budget, "clock", lambda: now)
    solve = extract_resistance_graph.terminal_resistance_matrix

    def slow_voltage_mesh(graph, **kwargs):
        nonlocal now
        if any(node.kind == "vertex" for node in graph.nodes):
            counts = f"{len(graph.terminals)} terminals, {len(graph.nodes)} nodes"
            assert extract_progress._active.get()._heartbeat_line().endswith(counts)
            now += 2.0
        return solve(graph, **kwargs)

    monkeypatch.setattr(
        extract_resistance_graph, "terminal_resistance_matrix", slow_voltage_mesh
    )
    run = _Run(
        tmp_path, _pad_and_wire(60000), resistance_graph_caps={"max_net_seconds": 1}
    )
    net = run.net("AIN|PAD")
    assert net["fallback_reason"] == "graph_time_budget_exceeded"
    assert net["selected_resistance_ohm"] == net["legacy_resistance_ohm"]
    assert run.ports == ["AIN|PAD"]
    assert run.labels("AIN|PAD") == {
        "labels": ["AIN", "PAD"],
        "separate_pins": False,
        "reason": "graph_time_budget_exceeded",
        "pins": [],
    }


def test_square_pad_stays_joined_when_probe_is_smaller_than_the_grid(tmp_path):
    run = _Run(tmp_path, _pad_only(dbu=5.0))
    assert run.ports == ["AIN|PAD"]
    assert run.labels("AIN|PAD")["reason"] == "point_probe_unavailable"


def test_probe_meshes_enclose_a_centred_five_dbu_square():
    metal = RoleInput(
        "metal0",
        0.09,
        (kdb.Polygon(kdb.Box(-20, -20, 20, 20)), kdb.Polygon(kdb.Box(20, -8, 80, -4))),
    )
    pad, wire = PinSite("PAD", "metal0", -10, 10), PinSite("AIN", "metal0", 60, -6)
    footprints = {}

    def build(*, add_pins, probe_bound):
        ports = []
        add_pins(ports, [metal])
        footprints[probe_bound] = [p.patches[0][1] for p in ports]
        return _solved(1.0), []

    assert _point_reason(build, (_solved(1.0), []), [pad, wire], 0.1, False) is None
    # The physical pad edges fall on half DBUs. The inner/outer squares
    # bracket them about the label. The wire's ideal section is inside its sleeve.
    assert footprints["upper"] == [kdb.Box(-12, 8, -8, 12), kdb.Box(60, -8, 60, -4)]
    assert footprints["lower"] == [kdb.Box(-13, 7, -7, 13), kdb.Box(59, -8, 61, -4)]
    with pytest.raises(extract_pin_split._StaysJoined, match="point_probe_unavailable"):
        _probe_box(PinSite("A", "metal0", -19, 10), 6, metal)


def test_a_long_route_cannot_hide_an_unresolved_device_to_pad_path(tmp_path):
    layout = _nmos(("PAD", 7000, 5500), ("AIN", 1020900, 500))
    top = layout.top_cell()
    _draw(top, METAL1, 1900, -9500, 21900, 10500)
    _draw(top, METAL1, 21900, 300, 1021900, 700)
    run = _Run(tmp_path, layout, resistance_graph_caps={"max_cells": 100})
    assert set(run.ports) == {"AIN|PAD", "G", "S", "vsubs"}
    assert run.labels("AIN|PAD")["reason"] == "spreading_mesh_reduced"


def test_unsolved_point_graph_preserves_the_solver_reason(tmp_path):
    run = _Run(
        tmp_path, _pad_and_wire(60000), resistance_graph_caps={"max_terminals": 1}
    )
    assert run.ports == ["AIN|PAD"]
    assert run.labels("AIN|PAD")["reason"] == "graph_too_large"


@pytest.fixture
def cross_check(monkeypatch):
    """Capture the candidate, followed by each probe bound built."""
    seen = []
    check = extract_pin_split._point_reason

    def recording_check(build, candidate, sites, dbu, tied):
        seen.append(candidate[0])

        def recording_build(**options):
            result = build(**options)
            seen.append(result[0])
            return result

        return check(recording_build, candidate, sites, dbu, tied)

    monkeypatch.setattr(extract_pin_split, "_point_reason", recording_check)
    return seen


@pytest.mark.parametrize(("length_um", "sheet_ohm"), [(19, 1.048966), (100, ROUTE_OHM)])
@pytest.mark.parametrize("tied", [False, True], ids=["ordinary", "declared-tie"])
def test_a_label_on_a_square_pad_is_a_pin(tmp_path, length_um, sheet_ohm, tied):
    """Junction grading brings even the 19 um route within 30 % of the
    independent 0.5 um probe, so its pins split and replace any declared tie."""
    options = (
        dict(declared_pins=frozenset({"AIN", "PAD"}), tie_declared_pins=True)
        if tied
        else {}
    )
    run = _Run(tmp_path, _pad_and_wire(60000, wire_length=1000 * length_um), **options)
    assert run.ports == ["AIN", "PAD"]
    assert run.ties() == []
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(sheet_ohm, rel=0.3)
    assert run.labels("AIN" if tied else "AIN|PAD") == {
        "labels": ["AIN", "PAD"],
        "separate_pins": True,
        "reason": None,
        "pins": [
            {
                "pin": "AIN",
                "labels": ["AIN"],
                "graph_terminal": f"pin:AIN@{60 + length_um - 1:.4f},3.0000",
            },
            {
                "pin": "PAD",
                "labels": ["PAD"],
                "graph_terminal": "pin:PAD@30.0000,30.0000",
            },
        ],
    }


def test_a_square_pad_on_a_cut_back_mesh_stays_joined(
    tmp_path, monkeypatch, cross_check
):
    """Without a budget to grade the mesh (``SPREAD_CELLS = 0``) the point
    reads 162 ohm. The netlist is the one written before labels could be
    separate pins, and a tie stays."""
    monkeypatch.setattr(extract_graph_mesh, "SPREAD_CELLS", 0)
    run = _Run(tmp_path, _pad_and_wire(60000))
    assert run.ports == ["AIN|PAD"]
    pin_labels = run.labels("AIN|PAD")
    (diagnostic,) = pin_labels.pop("diagnostics")
    assert diagnostic["code"] == "spreading_mesh_reduced"
    assert pin_labels == {
        "labels": ["AIN", "PAD"],
        "separate_pins": False,
        "reason": "spreading_mesh_reduced",
        "pins": [],
    }
    # The candidate's mesh budget was cut back to nothing.
    (graph,) = cross_check
    (note,) = graph["diagnostics"]
    assert (note["code"], note["detail"]["limits"]) == (
        "spreading_mesh_reduced",
        ["max_added_cells"],
    )
    assert (note["detail"]["max_added_cells"], note["detail"]["ungraded_polygons"]) == (
        0,
        1,
    )
    assert graph["pair_resistance_ohm"][0][1] > 20 * ROUTE_OHM

    before = tmp_path / "before"
    before.mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(extract_module, "pin_label_scope", lambda *_, **__: None)
        assert run.deck == _Run(before, _pad_and_wire(60000)).deck

    # A refusal keeps the ties, as before.
    tied = tmp_path / "tied"
    tied.mkdir()
    run = _Run(
        tied,
        _pad_and_wire(60000, ("MID", 100000, 3000)),
        declared_pins=frozenset({"AIN", "MID", "PAD"}),
        tie_declared_pins=True,
    )
    assert sorted(run.ports) == ["AIN", "MID", "PAD"]
    assert sorted(card[1:3] for card in run.ties()) == [["MID", "AIN"], ["PAD", "AIN"]]
    assert run.labels("AIN")["reason"] == "spreading_mesh_reduced"


def test_two_labels_on_a_small_square_pad_stay_joined(tmp_path, cross_check):
    """Both labels attach at points and solve 0.342 ohm on the full mesh.
    The 0.5 um probes give about 0.148 ohm (0.1415 ohm independently)."""
    run = _Run(tmp_path, _pad_only())
    assert run.ports == ["AIN|PAD"]
    assert run.labels("AIN|PAD") == {
        "labels": ["AIN", "PAD"],
        "separate_pins": False,
        "reason": "point_label_spreading",
        "pins": [],
    }
    graph, reference = cross_check
    point = graph["pair_resistance_ohm"][0][1]
    probe = reference["pair_resistance_ohm"][0][1]
    assert graph["diagnostics"] == []
    assert probe == pytest.approx(PAD_OHM, rel=0.05)
    assert point > 2 * PAD_OHM
    assert point - probe > POINT_TOLERANCE * probe


def _solved(apart, diagnostics=(), status="ok"):
    """A graph report that solved two pins ``apart`` ohm apart (``None``: not
    solved), on a mesh with ``diagnostics``."""
    return {
        "status": status,
        "terminals": ["pin:AIN", "pin:PAD"],
        "pair_resistance_ohm": [[0.0, apart], [apart, 0.0]],
        "diagnostics": list(diagnostics),
    }


@pytest.mark.parametrize(
    ("point", "probe", "diagnostics", "reason"),
    [
        (1.2, 1.0, (), None),
        (0.7, 1.0, (), None),
        (1.3, 1.0, (), None),
        (0.699, 1.0, (), "point_label_spreading"),
        (1.4, 1.0, (), "point_label_spreading"),
        (None, 1.0, (), "pair_resistance_unavailable"),
        (1.2, None, (), "pair_resistance_unavailable"),
        (float("nan"), 1.0, (), "pair_resistance_unavailable"),
        (1.0, -1.0, (), "pair_resistance_unavailable"),
        (27.7, 1.0, (_REDUCED,), "spreading_mesh_reduced"),
        (1.2, 1.0, (_REDUCED,), "spreading_mesh_reduced"),
    ],
    ids=[
        "within",
        "lower-edge",
        "upper-edge",
        "below",
        "beyond",
        "point-unsolved",
        "probe-unsolved",
        "point-nonfinite",
        "probe-negative",
        "cut-back",
        "cut-back-within",
    ],
)
def test_point_pairs_are_written_within_the_tolerance_of_the_probe(
    point, probe, diagnostics, reason
):
    def build(**_):
        return _solved(probe), []

    assert (
        _point_reason(build, (_solved(point, diagnostics), []), (), 0.001, False)
        == reason
    )


def test_point_check_preserves_a_probe_build_failure():
    def build(**_):
        return _solved(None, ({"code": "graph_too_large"},), "unsupported"), []

    assert (
        _point_reason(build, (_solved(1.2), []), (), 0.001, False) == "graph_too_large"
    )


def test_point_check_compares_device_pairs_even_when_pin_pair_agrees():
    terminals = ["device@1.0000,1.0000", "pin:AIN", "pin:PAD"]
    point = _solved(0.0)
    point.update(
        terminals=terminals,
        pair_resistance_ohm=[[0, 240, 38], [240, 0, 258], [38, 258, 0]],
    )

    def build(**_):
        probe = _solved(0.0)
        probe.update(
            terminals=terminals,
            pair_resistance_ohm=[[0, 223, 6.66], [223, 0, 226], [6.66, 226, 0]],
        )
        return probe, []

    assert (
        _point_reason(build, (point, []), (), 0.001, False) == "point_label_spreading"
    )


def test_point_split_stays_joined_if_emission_would_short_verified_paths(monkeypatch):
    # Two graph ports belong to the same card terminal and are 1 ohm apart.
    # Emission would short them and invalidate the comparison of raw pairs.
    monkeypatch.setattr(
        extract_pin_split,
        "map_report_terminals",
        lambda *_, **__: (TerminalMapping(((0, 1),), None), None),
    )
    pins = (SplitPin("AIN", ("AIN",), "pin:AIN"), SplitPin("PAD", ("PAD",), "pin:PAD"))
    graph = {
        "status": "ok",
        "terminals": ["device:0", "device:1", "pin:AIN", "pin:PAD"],
        "pair_resistance_ohm": [[0, 1, 2, 3], [1, 0, 1, 2], [2, 1, 0, 1], [3, 2, 1, 0]],
    }
    split = SplitPins(("AIN", "PAD"), pins=pins, graph=graph, pointed=True)
    assert split_pin_plan({"_split_pins": split}, []) == (None, None)
    assert split.reason == "point_probe_unavailable"


def test_a_label_on_a_nearly_square_pad_is_a_pin(tmp_path):
    run = _Run(tmp_path, _pad_and_wire(60100))
    assert run.ports == ["AIN", "PAD"]
    # 4.70 ohm by finite differences (0.25 um cells, a 0.5 um probe at PAD).
    # The mesh in the pad is coarse, so the network reads up to 30 % high.
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(4.70, rel=0.3)


@pytest.mark.parametrize(
    "plate_in_stack, reason",
    [(False, "terminal_mismatch"), (True, "sheet_resistance_unknown")],
    ids=["outside-stack", "unknown-sheet"],
)
def test_unattached_capacitor_plate_keeps_the_joined_pin(
    tmp_path, monkeypatch, plate_in_stack, reason
):
    """A plate that does not attach (#10577) must not be placed on a landing by
    distance just because its net's labels could be separate pins."""
    deck = extract_module.get_parasitics_deck(DECK)
    # A table ending below Metal4 gives the bottom plate no graph port. A
    # ``None`` Metal4 entry leaves the whole graph unsupported (#11236).
    metals = deck.metals[:3] + ((None, *deck.metals[4:]) if plate_in_stack else ())
    deck = replace(deck, metals=metals)
    monkeypatch.setattr(extract_module, "get_parasitics_deck", lambda name: deck)
    layout = _bottom_plate_bus()
    _label(layout.top_cell(), "AIN", 1000, 1650)
    run = _Run(tmp_path, layout)

    assert run.ports == ["AIN|G", "vsubs"]
    assert run.net("AIN|G")["network"]["written"] == "legacy"
    report = run.labels("AIN|G")
    assert report["separate_pins"] is False
    assert report["reason"] == reason

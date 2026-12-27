"""Nets with a label on a square pad in ``klt pex --resistance-network`` (#10739).

A label whose metal is exactly as wide as it is tall attaches to the resistance
graph at a 2 x 2 nm point. The labels are separate pins only where every solved
pair is within 30 % of the same graph solved with a 0.5 um square probe at each
point, about the smallest touch a contact makes. The independent references are
four-neighbour sheet solutions with those probes: 4.70 ohm for the routed pad and
0.1415 ohm for the pad alone (#10739). Elsewhere the net keeps its joined pin, as
does a net with a capacitor plate the graph cannot place.
"""

from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools import extract as extract_module
from klayout_tools import extract_graph_mesh, extract_pin_split
from klayout_tools.extract_pin_split import (
    POINT_TOLERANCE,
    SplitPin,
    _point_reason,
)
from test_extract_pin_split import DECK, METAL1, _draw, _label, _Run
from test_extract_resistance_network_plates import _bottom_plate_bus

#: What the independent sheet solution gives for the routed pad, and for the
#: pad alone, with 0.5 um probes at the pad labels.
ROUTE_OHM, PAD_OHM = 4.70, 0.1415

_REDUCED = {"code": "spreading_mesh_reduced", "message": "", "detail": {}}


def _pad_and_wire(pad_height, *labels):
    """A 60 um wide bond pad, labelled in its centre, with a 2 x 100 um wire
    that leaves near the pad's lower edge, out of line with the label."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("tiny")
    _draw(top, METAL1, 0, 0, 60000, pad_height)
    _draw(top, METAL1, 60000, 2000, 160000, 4000)
    for label in (("PAD", 30000, pad_height // 2), ("AIN", 159000, 3000), *labels):
        _label(top, *label)
    return layout


def _pad_only():
    """A 20 x 20 um Metal1 square, labelled 5 um in from either corner."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("tiny")
    _draw(top, METAL1, 0, 0, 20000, 20000)
    _label(top, "PAD", 5000, 5000)
    _label(top, "AIN", 15000, 15000)
    return layout


@pytest.fixture
def cross_check(monkeypatch):
    """What the cross-check saw, in order: the candidate's solved graph,
    then the pin-pair resistances with the point and with the probe. The
    graph itself, since a refusal clears it off the ``SplitPins``."""
    seen = []
    check, between = extract_pin_split._point_reason, extract_pin_split._between_pins

    def recording_between(graph, pins):
        seen.append(between(graph, pins))
        return seen[-1]

    def recording_check(build, graph, pins, sites, dbu, tied):
        seen.append(graph)
        return check(build, graph, pins, sites, dbu, tied)

    monkeypatch.setattr(extract_pin_split, "_between_pins", recording_between)
    monkeypatch.setattr(extract_pin_split, "_point_reason", recording_check)
    return seen


def test_a_label_on_a_square_pad_is_a_pin(tmp_path):
    """The point solves 5.02 ohm where the independent 0.5 um probe gives
    4.70 ohm: 7 % high, and within the 30 % the cross-check allows against
    its own 4.97 ohm probe solve."""
    run = _Run(tmp_path, _pad_and_wire(60000))
    assert run.ports == ["AIN", "PAD"]
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(ROUTE_OHM, rel=0.3)
    assert run.labels("AIN|PAD") == {
        "labels": ["AIN", "PAD"],
        "separate_pins": True,
        "reason": None,
        "pins": [
            {
                "pin": "AIN",
                "labels": ["AIN"],
                "graph_terminal": "pin:AIN@159.0000,3.0000",
            },
            {
                "pin": "PAD",
                "labels": ["PAD"],
                "graph_terminal": "pin:PAD@30.0000,30.0000",
            },
        ],
    }

    # Declared, the pins get the route instead of their tie.
    tied = tmp_path / "tied"
    tied.mkdir()
    run = _Run(
        tied,
        _pad_and_wire(60000),
        declared_pins=frozenset({"AIN", "PAD"}),
        tie_declared_pins=True,
    )
    assert run.ports == ["AIN", "PAD"]
    assert run.ties() == []
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(ROUTE_OHM, rel=0.3)


def test_a_square_pad_on_a_cut_back_mesh_stays_joined(
    tmp_path, monkeypatch, cross_check
):
    """Without a budget to grade the mesh (``SPREAD_CELLS = 0``) the point
    reads 162 ohm against the probe's 5.8 ohm. The netlist is the one written
    before labels could be separate pins, and a tie stays."""
    monkeypatch.setattr(extract_graph_mesh, "SPREAD_CELLS", 0)
    run = _Run(tmp_path, _pad_and_wire(60000))
    assert run.ports == ["AIN|PAD"]
    assert run.labels("AIN|PAD") == {
        "labels": ["AIN", "PAD"],
        "separate_pins": False,
        "reason": "spreading_mesh_reduced",
        "pins": [],
    }
    # The candidate's mesh budget was cut back to nothing.
    graph, point, probe = cross_check
    (note,) = graph["diagnostics"]
    assert (note["code"], note["detail"]["limits"]) == (
        "spreading_mesh_reduced",
        ["max_added_cells"],
    )
    assert (note["detail"]["max_added_cells"], note["detail"]["ungraded_polygons"]) == (
        0,
        1,
    )
    assert point[0] / probe[0] > 20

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
    """Both labels attach at points. The 0.5 um probe solves 0.173 ohm between
    them (0.1415 ohm independently); the points solve 0.342 ohm, 98 % above
    the probe, on a mesh that was not cut back. The spreading out of the
    points is most of what is solved, so the labels share one pin."""
    run = _Run(tmp_path, _pad_only())
    assert run.ports == ["AIN|PAD"]
    assert run.labels("AIN|PAD") == {
        "labels": ["AIN", "PAD"],
        "separate_pins": False,
        "reason": "point_label_spreading",
        "pins": [],
    }
    graph, point, probe = cross_check
    assert graph["diagnostics"] == []
    assert PAD_OHM < probe[0] < 1.3 * PAD_OHM
    assert point[0] > 2 * PAD_OHM
    assert point[0] - probe[0] > POINT_TOLERANCE * probe[0]


def _solved(apart, diagnostics=(), status="ok"):
    """A graph report that solved two pins ``apart`` ohm apart (``None``: not
    solved), on a mesh with ``diagnostics``."""
    return {
        "status": status,
        "terminals": ["pin:AIN", "pin:PAD"],
        "pair_resistance_ohm": [] if apart is None else [[0.0, apart], [apart, 0.0]],
        "diagnostics": list(diagnostics),
    }


_PINS = (SplitPin("AIN", ("AIN",), "pin:AIN"), SplitPin("PAD", ("PAD",), "pin:PAD"))


def _builds(apart, status="ok"):
    """A graph builder whose probe graph solves two pins ``apart`` ohm apart."""

    def build(**_):
        return _solved(apart, status=status), []

    return build


@pytest.mark.parametrize(
    ("point", "probe", "diagnostics", "reason"),
    [
        (1.2, 1.0, (), None),
        (1.4, 1.0, (), "point_label_spreading"),
        (None, 1.0, (), "point_label_spreading"),
        (1.2, None, (), "point_label_spreading"),
        (27.7, 1.0, (_REDUCED,), "spreading_mesh_reduced"),
        (1.2, 1.0, (_REDUCED,), None),
    ],
    ids=[
        "within",
        "beyond",
        "point-unsolved",
        "probe-unsolved",
        "cut-back",
        "cut-back-within",
    ],
)
def test_point_pairs_are_written_within_the_tolerance_of_the_probe(
    point, probe, diagnostics, reason
):
    check = _point_reason
    assert (
        check(_builds(probe), _solved(point, diagnostics), _PINS, (), 0.001, False)
        == reason
    )

    # A probe graph that did not solve verifies nothing.
    unsolved = check(
        _builds(probe, "unsupported"), _solved(point), _PINS, (), 0.001, False
    )
    assert unsolved == "point_label_spreading"


def test_a_label_on_a_nearly_square_pad_is_a_pin(tmp_path):
    run = _Run(tmp_path, _pad_and_wire(60100))
    assert run.ports == ["AIN", "PAD"]
    # 4.70 ohm by finite differences (0.25 um cells, a 0.5 um probe at PAD).
    # The mesh in the pad is coarse, so the network reads up to 30 % high.
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(4.70, rel=0.3)


def test_unattached_capacitor_plate_keeps_the_joined_pin(tmp_path, monkeypatch):
    """A plate that does not attach (#10577) must not be placed on a landing by
    distance just because its net's labels could be separate pins."""
    deck = extract_module.get_parasitics_deck(DECK)
    # Without a Metal4 sheet resistance the bottom plate gets no graph port.
    deck = replace(deck, metals=(*deck.metals[:3], None, *deck.metals[4:]))
    monkeypatch.setattr(extract_module, "get_parasitics_deck", lambda name: deck)
    layout = _bottom_plate_bus()
    _label(layout.top_cell(), "AIN", 1000, 1650)
    run = _Run(tmp_path, layout)

    assert run.ports == ["AIN|G", "vsubs"]
    assert run.net("AIN|G")["network"]["written"] == "legacy"
    report = run.labels("AIN|G")
    assert report["separate_pins"] is False
    assert report["reason"] == "terminal_mismatch"

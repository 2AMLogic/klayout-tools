"""Two pin labels on a gate with a face on poly past the channel in ``klt pex
--resistance-network`` (issue #11016).

That face reaches no other port (issue #10576), so the graph solved for the
pins has a row of ``null`` pairs. The ordinary path leaves the face out before
the reduction, but the pin-split path did not, and ``GA`` and ``GB`` stayed on
one pin with ``pair_resistance_unavailable``.

The layout is the issue's: one NMOS whose gate poly runs from below the
channel to 8 um above it, with ``GA`` 7 um up and ``GB`` at the channel's top
edge. The route between them is 6 um of 0.28 um wide poly at 7.3 ohm per
square.
"""

import klayout.db as kdb
import pytest

from klayout_tools.extract_pin_split import SplitPin, SplitPins, split_pin_plan
from test_extract_pin_split import (
    METAL1,
    _draw,
    _label,
    _Run,
    joined_deck,  # noqa: F401  (pytest fixture)
)
from test_extract_resistance_network_nodes import _ref

POLY_LABEL = (30, 10)
GA, GB = ("GA", 1200, 7000), ("GB", 1200, 1000)
POLY_OHM = 6 / 0.28 * 7.3
ISOLATED, FACE = "device@1.2000,0.0000", "device@1.2000,1.0000"
PIN = {"GA": "pin:GA@1.2000,7.0000", "GB": "pin:GB@1.2000,1.0000"}


def _gate_net(*poly_labels):
    """One NMOS whose 0.28 um gate poly (30,0) runs from 0.3 um below the
    channel to 8 um above it, labelled on (30,10) at each ``(name, x, y)``.

    The active (22,0) is 0..2400 x 0..1000 over N+ (32,0); the source and
    drain reach Metal1 (34,0) pads labelled ``S`` and ``D`` through (33,0)
    contacts."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("tiny")
    _draw(top, (22, 0), 0, 0, 2400, 1000)
    _draw(top, (32, 0), -200, -200, 2600, 1200)
    _draw(top, (30, 0), 1060, -300, 1340, 8000)
    for x, y in ((500, 500), (2010, 500)):
        _draw(top, (33, 0), x - 110, y - 110, x + 110, y + 110)
    for name, x, y in (("S", 500, 500), ("D", 2010, 500)):
        _draw(top, METAL1, x - 210, y - 210, x + 210, y + 210)
        _label(top, name, x, y)
    for name, x, y in poly_labels:
        _label(top, name, x, y, POLY_LABEL)
    return layout


def test_gate_labels_are_pins_with_the_poly_route_between_them(tmp_path):
    """The report keeps the raw matrix, with the face below the channel on
    its own; the written network reproduces every pair among the rest."""
    run = _Run(tmp_path, _gate_net(GA, GB))
    assert run.ports == ["D", "GA", "S", "vsubs", "GB"]
    (mos,) = [card for card in run.cards if card[0].startswith("M")]
    gate = mos[2]
    net = run.net("GA|GB")
    ports, pairs = net["terminals"], net["pair_resistance_ohm"]
    assert ports == [ISOLATED, FACE, PIN["GA"], PIN["GB"]]
    assert pairs[0] == [0.0, None, None, None]
    assert pairs[1][ports.index(PIN["GA"])] == pytest.approx(POLY_OHM, rel=1e-6)
    node_at = {FACE: gate, PIN["GA"]: "GA", PIN["GB"]: "GB"}
    solved = run.ohms(*node_at.values())
    for a, node_a in node_at.items():
        for b, node_b in node_at.items():
            assert solved[node_a, node_b] == pytest.approx(
                pairs[ports.index(a)][ports.index(b)], rel=1e-6
            )
    assert net["network"] == {
        "written": "reduced",
        "resistor_count": 2,
        "fallback_reason": None,
        "pin_labels": {
            "labels": ["GA", "GB"],
            "separate_pins": True,
            "reason": None,
            "pins": [
                {"pin": "GA", "labels": ["GA"], "graph_terminal": PIN["GA"]},
                {"pin": "GB", "labels": ["GB"], "graph_terminal": PIN["GB"]},
            ],
        },
    }
    integrity = run.extraction["parasitic_integrity"]
    assert integrity["nets_with_findings"] == integrity["open_nets"] == 0


def _gate_with_square_pad(other_label):
    """A 20 µm pad at the far end of the long gate wire. GA attaches at a point."""
    layout = _gate_net(("GA", 10000, 111000), other_label)
    top = layout.top_cell()
    _draw(top, (30, 0), 1060, 8000, 1340, 101000)
    _draw(top, (30, 0), 0, 101000, 20000, 121000)
    return layout


def test_square_pad_probe_accepts_connected_paths_with_an_isolated_gate_face(tmp_path):
    run = _Run(tmp_path, _gate_with_square_pad(("GB", 1200, 7000)))
    assert run.ports == ["D", "GA", "S", "vsubs", "GB"]
    graph = run.net("GA|GB")
    assert graph["network"]["pin_labels"]["separate_pins"] is True
    assert graph["terminals"] == [
        ISOLATED,
        FACE,
        "pin:GA@10.0000,111.0000",
        "pin:GB@1.2000,7.0000",
    ]
    pairs = graph["pair_resistance_ohm"]
    assert pairs[0] == [0.0, None, None, None]
    (mos,) = [card for card in run.cards if card[0].startswith("M")]
    solved = run.ohms(mos[2], "GA", "GB")
    assert solved[mos[2], "GB"] == pytest.approx(POLY_OHM)
    assert solved[mos[2], "GA"] == pytest.approx(pairs[1][2])
    assert solved["GA", "GB"] == pytest.approx(pairs[2][3])


@pytest.mark.parametrize(
    "layout_for",
    [lambda other: _gate_net(GA, other), _gate_with_square_pad],
    ids=["wire", "square-pad"],
)
def test_labels_on_poly_the_graph_keeps_apart_stay_on_one_pin(
    tmp_path,
    layout_for,
    joined_deck,  # noqa: F811
):
    """GB on the poly below the channel: the graph does not join it to GA."""
    below = ("GB", 1200, -150)
    run = _Run(tmp_path, layout_for(below))
    assert run.ports == ["D", "GA|GB", "S", "vsubs"]
    assert run.labels("GA|GB") == {
        "labels": ["GA", "GB"],
        "separate_pins": False,
        "reason": "pair_resistance_unavailable",
        "pins": [],
    }
    assert run.net("GA|GB")["network"]["written"] == "legacy"
    assert len(run.net("GA|GB")["terminals"]) == 2
    assert run.deck == joined_deck(layout_for(below))


def _plan(terminals, pairs):
    """``split_pin_plan`` on a hand-written matrix: one card that owns every
    device face, then the two pins."""
    graph = {
        "status": "ok",
        "resistance_source_reason": "terminal_count_not_two",
        "terminals": terminals,
        "pair_resistance_ohm": pairs,
    }
    pins = []
    for port in terminals:
        if port.startswith("pin:"):
            name = port.removeprefix("pin:").split("@")[0]
            pins.append(SplitPin(name, (name,), port))
    split = SplitPins(
        ("GA", "GB"),
        pins=tuple(pins),
        graph=graph,
        owners=[(0, 1, port) for port in terminals if port.startswith("device@")],
    )
    ordinary = {"terminals": [ISOLATED, FACE]}
    entry = {"net": "GA|GB", "resistance_graph": ordinary, "_split_pins": split}
    return split_pin_plan(entry, [_ref(0, 1.2)]), split, entry


@pytest.mark.parametrize(
    ("terminals", "pairs", "refused"),
    [
        pytest.param(
            [ISOLATED, FACE, PIN["GA"], PIN["GB"]],
            [
                [0.0, None, None, None],
                [None, 0.0, 156.01, 0.01],
                [None, 156.01, 0.0, 156.0],
                [None, 0.01, 156.0, 0.0],
            ],
            False,
            id="isolated_face",
        ),
        pytest.param(
            [FACE, PIN["GA"], "pin:GB@1.2000,0.0000"],
            [[0.0, 156.0, None], [156.0, 0.0, None], [None, None, 0.0]],
            True,
            id="isolated_pin",
        ),
        pytest.param(
            [ISOLATED, FACE, PIN["GA"], "pin:GB@1.2000,0.0000"],
            [
                [0.0, None, None, 4.0],
                [None, 0.0, 156.0, None],
                [None, 156.0, 0.0, None],
                [4.0, None, None, 0.0],
            ],
            True,
            id="two_groups",
        ),
    ],
)
def test_the_split_leaves_out_isolated_faces_but_never_a_pin(terminals, pairs, refused):
    (network, mapping), split, entry = _plan(terminals, pairs)
    assert split.written is not refused
    assert split.report(None)["separate_pins"] is not refused
    if refused:
        assert (network, mapping) == (None, None)
        assert split.reason == "pair_resistance_unavailable"
        assert entry["resistance_graph"] == {"terminals": [ISOLATED, FACE]}
    else:
        assert split.reason is None
        assert mapping.isolated_faces == (0,)
        assert mapping.pin_names == ("GA", "GB")
        assert sorted(
            sorted((r.terminal_a, r.terminal_b)) for r in network.resistors
        ) == [[1, 3], [2, 3]]
        assert entry["resistance_graph"] is split.graph

"""Issue #8191: the stack reduction itself, on hand-built netlists.

``options.normalize_stacks`` rewrites series chains, folds parallel stacks
and permutes series stages before the ``klt lvs`` compare. These tests drive
``normalise_stacks_pairs`` directly on ``kdb.Netlist`` circuits over the
extractor's own FinFET device class -- no PDK, no extraction -- so each rule
and each negative control is pinned on its own. The public ``run_lvs`` path
is covered by ``test_lvs_stack_normalise.py``, the pinned corpus by
``test_asap7_stack_normalise.py``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.extract_finfet import finfet_device_class
from klayout_tools.lvs_finfet import configure_finfet_comparison
from klayout_tools.lvs_pin_anchors import _apply_top_level_pin_anchors
from klayout_tools.lvs_stack_normalise import normalise_stacks_pairs

Card = tuple[str, str, str, str, str, float]  # name, model, D, G, S, nfin


def _build(
    pins: list[str], cards: list[Card], name: str = "TOP", *, labelled: bool = False
):
    """A one-circuit netlist of FinFET devices; every net named on a card
    exists, every pin sits on the net of its name. Internal nets are left
    anonymous the way extraction leaves them, so that a name only ever
    stands for a port (the layout side keys a labelled net by its name).
    ``labelled`` keeps the port names without creating pins: a cell placed
    under a top carries its pin labels as net names and no pin objects."""
    netlist = kdb.Netlist()
    classes: dict[str, object] = {}
    circuit = kdb.Circuit()
    circuit.name = name
    netlist.add(circuit)
    for model in {card[1] for card in cards}:
        cls = finfet_device_class(model)
        classes[model] = cls
        netlist.add(cls)
    for card_name, model, drain, gate, source, nfin in cards:
        cls = classes[model]
        device = circuit.create_device(cls, card_name)
        for terminal, net_name in zip(
            ("D", "G", "S", "B"), (drain, gate, source, "VSS"), strict=True
        ):
            net = circuit.net_by_name(net_name) or circuit.create_net(net_name)
            device.connect_terminal(cls.terminal_id(terminal), net)
        device.set_parameter("L", 0.02)
        device.set_parameter("W", 0.027 * nfin)
        device.set_parameter("NFIN", nfin)
        device.set_parameter("FINGERS", 1.0)
    for pin in () if labelled else pins:
        circuit.connect_pin(circuit.create_pin(pin), circuit.net_by_name(pin))
    for net in circuit.each_net():
        if net.name not in pins:
            net.name = ""
    return netlist


def _anchored_match(layout: kdb.Netlist, reference: kdb.Netlist) -> bool:
    """The compare ``run_lvs`` runs with ``anchor_top_level_pins``: every pin
    of the same name asserted to be the same node on both sides."""
    configure_finfet_comparison(layout, reference)
    comparer = kdb.NetlistComparer()
    layout_circuit = next(layout.each_circuit())
    reference_circuit = next(reference.each_circuit())
    comparer.same_circuits(layout_circuit, reference_circuit)
    _apply_top_level_pin_anchors(
        comparer, layout_circuit, reference_circuit, enabled=True
    )
    return comparer.compare(layout, reference)


def _devices(netlist: kdb.Netlist) -> list[tuple]:
    circuit = next(netlist.each_circuit())
    return sorted(
        (
            device.device_class().name,
            device.net_for_terminal(0).expanded_name()
            if device.net_for_terminal(0)
            else None,
            device.net_for_terminal(2).expanded_name()
            if device.net_for_terminal(2)
            else None,
            device.parameter("NFIN"),
        )
        for device in circuit.each_device()
    )


def _gates(netlist: kdb.Netlist) -> dict[str, set[str]]:
    """``{gate net: {source/drain nets}}`` of every device in the circuit."""
    found = {}
    for device in next(netlist.each_circuit()).each_device():
        cls = device.device_class()
        nets = {
            device.net_for_terminal(cls.terminal_id(name)).expanded_name()
            for name in ("S", "D")
        }
        found[device.net_for_terminal(cls.terminal_id("G")).expanded_name()] = nets
    return found


def _normalised(layout: kdb.Netlist, reference: kdb.Netlist) -> list[dict]:
    return normalise_stacks_pairs(layout, reference, "TOP", "TOP")


# Two series nFETs from VSS to Y, drawn in opposite orders (``_DRAWN_AB`` is
# the canonical one, A on VSS). The fin counts differ so the comparer cannot
# absorb the difference by swapping A and B.
_DRAWN_BA: list[Card] = [
    ("M0", "nmos_rvt", "Y", "A", "n", 6.0),
    ("M1", "nmos_rvt", "n", "B", "VSS", 3.0),
]
_DRAWN_AB: list[Card] = [
    ("M0", "nmos_rvt", "Y", "B", "m", 3.0),
    ("M1", "nmos_rvt", "m", "A", "VSS", 6.0),
]


def test_series_chain_is_reordered_by_gate_key():
    layout = _build(["A", "B", "VSS", "Y"], _DRAWN_BA)
    reference = _build(["A", "B", "VSS", "Y"], _DRAWN_AB)
    assert not _anchored_match(layout, reference)

    records = _normalised(layout, reference)

    assert _anchored_match(layout, reference)
    # VSS-A(6)-x-B(3)-Y on both sides: A is the device on VSS, B the one on Y.
    for netlist in (layout, reference):
        gates = _gates(netlist)
        assert "VSS" in gates["A"] and "Y" in gates["B"]
        assert gates["A"] & gates["B"] and not (gates["A"] & gates["B"]) & {"VSS", "Y"}
    # Only the layout drew the stack in the other order; the reference is
    # already canonical and is left exactly as drawn.
    assert [(r["side"], r["kind"], r["chains"]) for r in records] == [
        ("layout", "series-order", 1)
    ]
    assert records[0]["devices_before"] == records[0]["devices_after"] == 2


def test_parallel_series_stacks_fold_to_one_wider_stack():
    folded: list[Card] = [
        ("M0", "nmos_rvt", "Y", "A", "n1", 3.0),
        ("M1", "nmos_rvt", "n1", "B", "VSS", 3.0),
        ("M2", "nmos_rvt", "Y", "A", "n2", 3.0),
        ("M3", "nmos_rvt", "n2", "B", "VSS", 3.0),
    ]
    wide: list[Card] = [
        ("M0", "nmos_rvt", "Y", "A", "m", 6.0),
        ("M1", "nmos_rvt", "m", "B", "VSS", 6.0),
    ]
    layout = _build(["A", "B", "VSS", "Y"], folded)
    reference = _build(["A", "B", "VSS", "Y"], wide)
    assert not _anchored_match(layout, reference)

    records = _normalised(layout, reference)

    assert _anchored_match(layout, reference)
    for netlist in (layout, reference):
        gates = _gates(netlist)
        assert sorted(gates) == ["A", "B"]
        assert "VSS" in gates["A"] and "Y" in gates["B"]
        assert len(gates["A"]) == len(gates["B"]) == 2
    fins = sorted(
        device.parameter("NFIN") for device in next(layout.each_circuit()).each_device()
    )
    assert fins == [6.0, 6.0]
    (entry,) = [r for r in records if r["kind"] == "parallel-fold"]
    assert (
        entry["side"],
        entry["chains"],
        entry["devices_before"],
        entry["devices_after"],
    ) == (
        "layout",
        2,
        4,
        2,
    )


@pytest.mark.parametrize(
    ("widths", "matches"),
    [((4, 4, 2, 2), True), ((4, 2, 2, 4), False)],
    ids=["proportional-branches", "crossed-widths"],
)
def test_parallel_fold_preserves_width_at_each_position(widths, matches):
    pins = ["A", "B", "VSS", "Y"]
    branches = _build(
        pins,
        [
            ("M0", "nmos_rvt", "Y", "A", "n1", widths[0]),
            ("M1", "nmos_rvt", "n1", "B", "VSS", widths[1]),
            ("M2", "nmos_rvt", "Y", "A", "n2", widths[2]),
            ("M3", "nmos_rvt", "n2", "B", "VSS", widths[3]),
        ],
    )
    wide = _build(
        pins,
        [
            ("M0", "nmos_rvt", "Y", "A", "m", 6),
            ("M1", "nmos_rvt", "m", "B", "VSS", 6),
        ],
    )
    _normalised(branches, wide)
    assert _anchored_match(branches, wide) is matches


def test_series_stages_are_permuted_along_a_path_of_cuts():
    # Y - {B1,B2} - n - C - VSS against Y - C - m - {B1,B2} - VSS.
    layout = _build(
        ["B1", "B2", "C", "VSS", "Y"],
        [
            ("M0", "nmos_rvt", "Y", "B1", "n", 2.0),
            ("M1", "nmos_rvt", "Y", "B2", "n", 2.0),
            ("M2", "nmos_rvt", "n", "C", "VSS", 6.0),
        ],
    )
    reference = _build(
        ["B1", "B2", "C", "VSS", "Y"],
        [
            ("M0", "nmos_rvt", "Y", "C", "m", 6.0),
            ("M1", "nmos_rvt", "m", "B1", "VSS", 2.0),
            ("M2", "nmos_rvt", "m", "B2", "VSS", 2.0),
        ],
    )
    assert not _anchored_match(layout, reference)

    records = _normalised(layout, reference)

    assert _anchored_match(layout, reference)
    # Read from VSS the reference is already canonical ({B1,B2} next to
    # VSS, then C); only the layout's path is permuted.
    (entry,) = [r for r in records if r["kind"] == "series-order"]
    assert entry["stages"] == 1 and entry["chains"] == 0
    assert entry["side"] == "layout"


def test_a_pair_that_draws_its_stacks_alike_is_left_untouched():
    """Both sides drew VSS-B-A-Y: isomorphic already, so nothing is rewritten
    even though the order is not the canonical one."""
    layout = _build(["A", "B", "VSS", "Y"], _DRAWN_BA)
    reference = _build(["A", "B", "VSS", "Y"], _DRAWN_BA)
    before = _devices(layout), _devices(reference)

    assert _normalised(layout, reference) == []
    assert (_devices(layout), _devices(reference)) == before
    assert _anchored_match(layout, reference)


def test_latch_nodes_with_equal_signatures_are_never_folded_together():
    """Two cross-coupled stacks between the same rails whose gates are the
    two latch nodes: the nodes tie on signature but are different nets, so
    the stacks are not parallel copies and must stay apart."""
    latch: list[Card] = [
        ("M0", "nmos_rvt", "Z", "Q", "x", 3.0),
        ("M1", "nmos_rvt", "x", "QN", "VSS", 3.0),
        ("M2", "nmos_rvt", "Z", "QN", "y", 3.0),
        ("M3", "nmos_rvt", "y", "Q", "VSS", 3.0),
        ("M4", "nmos_rvt", "Q", "Z", "VSS", 3.0),
        ("M5", "nmos_rvt", "QN", "Z", "VSS", 3.0),
    ]
    layout = _build(["VSS", "Z"], latch)
    reference = _build(["VSS", "Z"], latch)

    records = _normalised(layout, reference)

    assert records == []
    assert len(_devices(layout)) == 6
    assert _anchored_match(layout, reference)


_PINS = ["A", "B", "VSS", "Y"]


@pytest.mark.parametrize(
    "layout_cards,reference_cards",
    [
        # (a) a series device omitted from the reference: the node it sat on
        # is shorted, so the stack has one device fewer.
        (
            _DRAWN_BA,
            [("M0", "nmos_rvt", "Y", "A", "VSS", 6.0)],
        ),
        # (b) gates swapped between non-commutative positions: ~(C & (A|B))
        # against ~(A & (B|C)).
        (
            [
                ("M0", "nmos_rvt", "Y", "C", "n", 6.0),
                ("M1", "nmos_rvt", "n", "A", "VSS", 3.0),
                ("M2", "nmos_rvt", "n", "B", "VSS", 3.0),
            ],
            [
                ("M0", "nmos_rvt", "Y", "A", "m", 3.0),
                ("M1", "nmos_rvt", "m", "B", "VSS", 3.0),
                ("M2", "nmos_rvt", "m", "C", "VSS", 6.0),
            ],
        ),
        # (b') the same stack drawn in the other order across a node that
        # carries an extra gate: the tapped node is not a chain node on
        # either side, so the swap survives.
        (
            _DRAWN_BA + [("M2", "nmos_rvt", "Y", "n", "VSS", 3.0)],
            _DRAWN_AB + [("M2", "nmos_rvt", "Y", "m", "VSS", 3.0)],
        ),
    ],
    ids=["omitted-device", "non-commutative-swap", "swap-across-a-tap"],
)
def test_negative_controls_still_mismatch(layout_cards, reference_cards):
    pins = _PINS + ["C"] * any(card[3] == "C" for card in layout_cards)
    layout = _build(pins, layout_cards)
    reference = _build(pins, reference_cards)

    _normalised(layout, reference)

    assert not _anchored_match(layout, reference)


def test_an_open_leg_of_a_folded_stack_is_not_folded_onto_the_whole_leg():
    """(c) of the negative controls: one of the two parallel legs lost its
    second device, so it is no longer a parallel copy."""
    layout = _build(
        ["A", "B", "VSS", "Y"],
        [
            ("M0", "nmos_rvt", "Y", "A", "n1", 3.0),
            ("M1", "nmos_rvt", "n1", "B", "VSS", 3.0),
            ("M2", "nmos_rvt", "Y", "A", "n2", 3.0),
        ],
    )
    reference = _build(
        ["A", "B", "VSS", "Y"],
        [
            ("M0", "nmos_rvt", "Y", "A", "m", 6.0),
            ("M1", "nmos_rvt", "m", "B", "VSS", 6.0),
        ],
    )

    records = _normalised(layout, reference)

    assert not _anchored_match(layout, reference)
    assert not [r for r in records if r["kind"] == "parallel-fold"]


def test_a_placed_cells_labelled_ports_are_keyed_by_name():
    """Under a block, extraction leaves a cell's ports as labelled nets with
    no pin objects. They must key by that name like the reference's pins, or
    the two sides would sort a chain by different keys."""
    layout = _build(["A", "B", "VSS", "Y"], _DRAWN_BA, labelled=True)
    reference = _build(["A", "B", "VSS", "Y"], _DRAWN_AB)
    assert next(layout.each_circuit()).pin_count() == 0

    records = _normalised(layout, reference)

    configure_finfet_comparison(layout, reference)
    assert kdb.NetlistComparer().compare(layout, reference)
    assert [(r["side"], r["kind"], r["chains"]) for r in records] == [
        ("layout", "series-order", 1)
    ]

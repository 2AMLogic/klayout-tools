"""Terminal evidence on a ``device.unmatched`` entry naming both devices (issue #11889).

``NetlistComparer`` hands ``device_mismatch`` both devices when a same-class
candidate's terminals do not all sit on equivalent nets. Such an entry now
says which terminal kept the devices apart instead of "no counterpart", with
each side's terminal nets in ``details``, and keeps its verdict. These are
the unit tests on real ``kdb`` devices with a hand-made pairing record; the
end-to-end gf180mcu case is ``tests/test_lvs_unmatched_terminals_gf180mcu.py``
(the per-file size ratchet keeps the two apart).
"""

from __future__ import annotations

from typing import Any

import klayout.db as kdb
import pytest

from klayout_tools.lvs_unmatched_terminals import (
    describe_unmatched_device,
    terminal_evidence,
)

_NO_COUNTERPART = "device has no counterpart on the other side"
_DEGRADED = (
    "device has no counterpart on the other side, but the circuit is too small "
    "for the comparer to pair it structurally -- the root cause is the "
    "parameter difference reported as 'device.property' on this same device "
    'pair (see docs/cli/lvs.md, "Negative controls")'
)


# --------------------------------------------------------------------------- #
# Unit: real devices, a hand-made pairing record
# --------------------------------------------------------------------------- #


class _Logger:
    """The three compare-logger records :func:`terminal_evidence` reads."""

    def __init__(self, matched=(), conflicted=(), scope: int = 1) -> None:
        self.device_mismatch_scopes = [scope]
        self.matched_net_keys = [((scope, a), (scope, b)) for a, b in matched]
        self.net_mismatch_keys = [((scope, a), (scope, b)) for a, b in conflicted]


def _device(
    circuit: kdb.Circuit, cls: kdb.DeviceClass, name: str, nets: dict
) -> kdb.Device:
    _ALIVE.append(cls)  # the devices keep a raw reference to their class
    device = circuit.create_device(cls, name)
    for definition in cls.terminal_definitions():
        net_name = nets.get(definition.name)
        if net_name is not None:
            existing = circuit.nets_by_name(net_name)
            net = existing[0] if existing else circuit.create_net(net_name)
            device.connect_terminal(definition.id(), net)
    return device


#: Netlists and device classes the unit tests build: KLayout objects hold raw
#: references to each other, so they must outlive the devices under test.
_ALIVE: list[Any] = []


def _pair(
    layout_nets: dict, reference_nets: dict, cls: kdb.DeviceClass | None = None
) -> tuple:
    netlist = kdb.Netlist()
    _ALIVE.append(netlist)  # the netlist owns its circuit and devices
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    cls = cls if cls is not None else kdb.DeviceClassResistorWithBulk()
    return (
        _device(circuit, cls, "A", layout_nets),
        _device(circuit, cls, "B", reference_nets),
    )


def test_differing_terminal_is_named_beside_each_sides_terminal_nets():
    a, b = _pair(
        {"A": "$1", "B": "OUT", "W": "sub"}, {"A": "D0", "B": "OUT", "W": "VSUBS"}
    )
    logger = _Logger(
        matched=[("$1", "G0"), ("OUT", "OUT")], conflicted=[("sub", "VSUBS")]
    )

    evidence = terminal_evidence(logger, 0, a, b)

    # `$1` is paired with G0, not with the reference's A net D0; the bulk
    # nets were paired despite their names, so W corresponds.
    assert evidence == {
        "terminal_nets": {
            "layout": {"A": "\\$1", "B": "OUT", "W": "sub"},
            "reference": {"A": "D0", "B": "OUT", "W": "VSUBS"},
        },
        "differing_terminals": ["A"],
    }


def test_no_differing_terminal_when_every_terminal_corresponds():
    a, b = _pair(
        {"A": "$1", "B": "OUT", "W": "sub"}, {"A": "G0", "B": "OUT", "W": "VSUBS"}
    )
    logger = _Logger(
        matched=[("OUT", "OUT")], conflicted=[("$1", "G0"), ("sub", "VSUBS")]
    )

    assert set(terminal_evidence(logger, 0, a, b)) == {"terminal_nets"}


def test_unpaired_nets_leave_the_entry_undecidable():
    """A terminal whose nets the comparer paired with nothing is not decided,
    so no differing terminal is named -- not even one that is."""
    a, b = _pair(
        {"A": "$1", "B": "OUT", "W": "sub"}, {"A": "$7", "B": "D0", "W": "VSUBS"}
    )
    logger = _Logger(matched=[("OUT", "OUT")], conflicted=[("sub", "VSUBS")])

    evidence = terminal_evidence(logger, 0, a, b)

    assert evidence["terminal_nets"]["reference"]["A"] == "\\$7"
    assert set(evidence) == {"terminal_nets"}


def test_reference_net_paired_with_another_layout_net_differs():
    a, b = _pair(
        {"A": "$1", "B": "OUT", "W": "sub"}, {"A": "X", "B": "OUT", "W": "VSUBS"}
    )
    logger = _Logger(
        matched=[("$1", "G0"), ("$2", "X"), ("OUT", "OUT")],
        conflicted=[("sub", "VSUBS")],
    )

    assert terminal_evidence(logger, 0, a, b)["differing_terminals"] == ["A"]


def test_unconnected_terminal():
    a, b = _pair(
        {"A": "$1", "B": None, "W": "sub"}, {"A": "$1", "B": None, "W": "VSUBS"}
    )
    logger = _Logger(conflicted=[("$1", "$1"), ("sub", "VSUBS")])
    assert set(terminal_evidence(logger, 0, a, b)) == {"terminal_nets"}

    b.connect_terminal(1, b.circuit().create_net("ONLY"))
    assert terminal_evidence(logger, 0, a, b)["differing_terminals"] == ["B"]
    description, _ = describe_unmatched_device(logger, 0, a, b, False, None)
    assert "(layout unconnected, reference ONLY)" in description


def test_scope_and_index_read_the_events_own_scope():
    a, b = _pair({"A": "n1", "B": "n2", "W": "n3"}, {"A": "n1", "B": "n2", "W": "n9"})
    logger = _Logger(matched=[("n1", "n1"), ("n2", "n2"), ("n3", "n3")], scope=4)
    logger.device_mismatch_scopes = [9, 4]

    assert terminal_evidence(logger, 1, a, b)["differing_terminals"] == ["W"]
    assert set(terminal_evidence(logger, 0, a, b)) == {"terminal_nets"}


def test_interchangeable_terminals_are_read_both_ways_round():
    """The reading with fewer differing terminals wins, because the comparer
    pairs a swapped passive or MOS either way: only what still differs is
    named."""
    a, b = _pair({"A": "n1", "B": "n2", "W": "sub"}, {"A": "n2", "B": "n1", "W": "S0"})
    logger = _Logger(matched=[("n1", "n1"), ("n2", "n2"), ("sub", "VSUBS")])
    assert terminal_evidence(logger, 0, a, b)["differing_terminals"] == ["W"]

    a, b = _pair(
        {"S": "s", "G": "g", "D": "d", "B": "b"},
        {"S": "d", "G": "g", "D": "s", "B": "x"},
        kdb.DeviceClassMOS4Transistor(),
    )
    logger = _Logger(matched=[("s", "s"), ("g", "g"), ("d", "d"), ("b", "b")])
    assert terminal_evidence(logger, 0, a, b)["differing_terminals"] == ["B"]


def test_a_class_without_interchangeable_terminals_is_read_straight():
    cls = kdb.DeviceClass()
    cls.name = "DIODE"
    for terminal_id, name in enumerate("AB"):
        definition = kdb.DeviceTerminalDefinition()
        definition.id = terminal_id
        definition.name = name
        cls.add_terminal(definition)
    a, b = _pair({"A": "n1", "B": "n2"}, {"A": "n2", "B": "n1"}, cls)
    logger = _Logger(matched=[("n1", "n1"), ("n2", "n2")])

    assert terminal_evidence(logger, 0, a, b)["differing_terminals"] == ["A", "B"]


def test_a_terminal_without_a_namesake_is_undecidable():
    a, b = _pair({"A": "n1", "B": "n2", "W": "n3"}, {"A": "n1", "B": "n2", "W": "n3"})
    two_terminal = _device(
        b.circuit(), kdb.DeviceClassResistor(), "C", {"A": "n1", "B": "n2"}
    )
    logger = _Logger(matched=[("n1", "n1"), ("n2", "n2"), ("n3", "n3")])

    assert set(terminal_evidence(logger, 0, a, two_terminal)) == {"terminal_nets"}


def test_several_differing_terminals_keep_the_class_order():
    a, b = _pair({"A": "n1", "B": "n2", "W": "n3"}, {"A": "n4", "B": "n5", "W": "n6"})
    logger = _Logger(matched=[("n1", "n1"), ("n2", "n2"), ("n3", "n3")])

    assert terminal_evidence(logger, 0, a, b)["differing_terminals"] == ["A", "B", "W"]


class _StandIn:
    """A device with a class but no nets, like ``tests/test_lvs.py``'s."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._class = kdb.DeviceClassResistor()

    def expanded_name(self) -> str:
        return self._name

    def device_class(self) -> kdb.DeviceClass:
        return self._class


def test_a_stand_in_without_nets_gives_no_evidence():
    a, b = _StandIn("A"), _StandIn("B")

    assert terminal_evidence(_Logger(), 0, a, b) == {}
    description, details = describe_unmatched_device(
        _Logger(), 0, a, b, degraded=False, details=None
    )
    assert description == (
        "the comparer did not pair these devices, and no differing terminal "
        "could be established"
    )
    assert details is None


# --------------------------------------------------------------------------- #
# Unit: the entry
# --------------------------------------------------------------------------- #


def _miswired_pair() -> tuple[_Logger, tuple]:
    logger = _Logger(
        matched=[("$1", "G0"), ("OUT", "OUT")], conflicted=[("sub", "VSUBS")]
    )
    return logger, _pair(
        {"A": "$1", "B": "OUT", "W": "sub"}, {"A": "D0", "B": "OUT", "W": "VSUBS"}
    )


@pytest.mark.parametrize("degraded", [False, True])
def test_one_sided_entry_keeps_its_wording_and_details(degraded: bool):
    logger, (a, b) = _miswired_pair()
    given = {"constituents": {"layout": [{"device": "\\$3"}]}}

    for layout, reference in ((a, None), (None, b)):
        description, details = describe_unmatched_device(
            logger, 0, layout, reference, degraded=degraded, details=given
        )
        assert details is given
        assert description == (_DEGRADED if degraded else _NO_COUNTERPART)


def test_both_named_entry_merges_the_evidence_into_the_details_it_was_given():
    logger, (a, b) = _miswired_pair()
    given = {
        "constituents": {"layout": [{"device": "\\$3"}]},
        "combined_parameters": {},
    }

    description, details = describe_unmatched_device(
        logger, 0, a, b, degraded=False, details=given
    )

    assert description == (
        "the comparer did not pair these devices: terminal A is on nets that do not "
        "correspond (layout \\$1, reference D0) -- see details.differing_terminals"
    )
    assert details == {
        **given,
        "terminal_nets": {
            "layout": {"A": "\\$1", "B": "OUT", "W": "sub"},
            "reference": {"A": "D0", "B": "OUT", "W": "VSUBS"},
        },
        "differing_terminals": ["A"],
    }
    assert given == {
        "constituents": {"layout": [{"device": "\\$3"}]},
        "combined_parameters": {},
    }


def test_undecided_entry_points_at_the_terminal_nets():
    logger, (a, b) = _miswired_pair()
    logger.matched_net_keys = [(("$1"), "D0"), ("OUT", "OUT")]
    logger.net_mismatch_keys = []

    description, details = describe_unmatched_device(
        logger, 0, a, b, degraded=False, details=None
    )

    assert description == (
        "the comparer did not pair these devices, and no differing terminal could be "
        "established -- see details.terminal_nets"
    )
    assert set(details) == {"terminal_nets"}


@pytest.mark.parametrize(
    ("differing", "wording"),
    [
        (
            ["A"],
            "terminal A is on nets that do not correspond (layout n0, reference r0)",
        ),
        (
            ["A", "B"],
            "terminals A and B are on nets that do not correspond "
            "(A: layout n0, reference r0; B: layout n1, reference r1)",
        ),
        (
            ["A", "B", "W"],
            "terminals A, B and W are on nets that do not correspond "
            "(A: layout n0, reference r0; B: layout n1, reference r1; "
            "W: layout n2, reference r2)",
        ),
    ],
)
def test_description_lists_every_differing_terminal(differing: list, wording: str):
    names = ("A", "B", "W")
    layout = {name: f"n{i}" for i, name in enumerate(names)}
    reference = {
        name: f"r{i}" if name in differing else f"n{i}" for i, name in enumerate(names)
    }
    a, b = _pair(layout, reference)
    logger = _Logger(
        matched=[
            (f"n{i}", f"other{i}" if name in differing else f"n{i}")
            for i, name in enumerate(names)
        ]
    )

    evidence = terminal_evidence(logger, 0, a, b)

    assert evidence["differing_terminals"] == differing
    description, _ = describe_unmatched_device(
        logger, 0, a, b, degraded=False, details=None
    )
    assert description == (
        f"the comparer did not pair these devices: {wording} -- see "
        "details.differing_terminals"
    )

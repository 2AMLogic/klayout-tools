"""Issue #8504: drawn-resistor ``X``-card recovery lives in its own leaf
module, ``klayout_tools.netlist_resistor_recovery``, and
``netlist_capacitor_recovery`` re-exports its deck-facing names unchanged.

Hermetic: a hand-written ``X`` card in the writer's own #1157 shape (``X<name>
a b w <class> r=<ohms> L=<um>U W=<um>U``) read through the recovery reader --
no PDK, no GDS, no deck resolution. The extraction-driven round trip stays in
``tests/test_lvs.py``.
"""

from __future__ import annotations

import types

import klayout.db as kdb
import pytest

from klayout_tools import netlist_capacitor_recovery, netlist_resistor_recovery
from klayout_tools.netlist_capacitor_recovery import (
    make_capacitor_class_recovery_reader,
)
from klayout_tools.netlist_resistor_recovery import (
    bulk_resistor_device_class,
    recover_resistor_x_card,
    resistor_classes_for_deck,
)

#: The table ``resistor_classes_for_deck`` builds for a deck declaring
#: ``res_high_po``, spelled the way the reader hands names to the delegate.
_LOOKUP = {"RES_HIGH_PO": "res_high_po"}


def _read(tmp_path, *cards: str, **reader_kwargs) -> kdb.Netlist:
    path = tmp_path / "resistors.spice"
    path.write_text(".SUBCKT RES RA RB vsubs\n" + "\n".join(cards) + "\n.ENDS RES\n")
    netlist = kdb.Netlist()
    netlist.read(str(path), make_capacitor_class_recovery_reader({}, **reader_kwargs))
    return netlist


def _devices_named(netlist: kdb.Netlist, class_name: str) -> list[kdb.Device]:
    return [
        device
        for circuit in netlist.each_circuit()
        for device in circuit.each_device()
        if device.device_class().name == class_name
    ]


def test_x_card_recovers_as_three_terminal_resistor_device(tmp_path):
    netlist = _read(
        tmp_path,
        "X$1 RA RB vsubs res_high_po r=1234.5 L=10U W=1U",
        resistor_classes=_LOOKUP,
    )
    devices = _devices_named(netlist, "res_high_po")
    assert len(devices) == 1
    device = devices[0]
    # The deck's canonical (lower-case) class name survives, on KLayout's own
    # bulk-bearing resistor class -- the shape a pre-#1157 3-net ``R`` card read.
    assert isinstance(device.device_class(), kdb.DeviceClassResistorWithBulk)
    assert device.parameter("R") == pytest.approx(1234.5)
    # The reader scales ``10U`` to ``1e-5``; recovery converts back to micrometres.
    assert device.parameter("L") == pytest.approx(10.0)
    assert device.parameter("W") == pytest.approx(1.0)
    terminal_ids = {
        terminal.name: terminal.id()
        for terminal in device.device_class().terminal_definitions()
    }
    assert set(terminal_ids) == {"A", "B", "W"}
    assert device.net_for_terminal(terminal_ids["A"]).name == "RA"
    assert device.net_for_terminal(terminal_ids["B"]).name == "RB"
    assert device.net_for_terminal(terminal_ids["W"]).name == "VSUBS"


def test_optional_l_and_w_default_when_the_card_omits_them(tmp_path):
    netlist = _read(
        tmp_path, "X$1 RA RB vsubs res_high_po r=99", resistor_classes=_LOOKUP
    )
    (device,) = _devices_named(netlist, "res_high_po")
    assert device.parameter("R") == pytest.approx(99)
    assert device.parameter("L") == pytest.approx(0.0)
    assert device.parameter("W") == pytest.approx(0.0)


def test_x_card_naming_an_unknown_model_is_left_to_klayout(tmp_path):
    """A model no lookup names is never claimed as a subcircuit, so KLayout's
    own default reading takes it -- the mangled abstract-circuit fallback,
    not a device."""
    netlist = _read(
        tmp_path, "X$1 RA RB vsubs not_a_class r=1", resistor_classes=_LOOKUP
    )
    assert _devices_named(netlist, "res_high_po") == []
    assert _devices_named(netlist, "not_a_class") == []
    assert [circuit.name for circuit in netlist.each_circuit()] == [
        "RES",
        "NOT_A_CLASS(R=1)",
    ]


@pytest.mark.parametrize(
    "card",
    [
        pytest.param("X$1 RA RB res_high_po r=1 L=10U W=1U", id="two-net-shape"),
        pytest.param("X$1 RA RB vsubs res_high_po L=10U W=1U", id="no-r-param"),
    ],
)
def test_claimed_card_without_the_writer_shape_is_not_recovered(tmp_path, card):
    """A card naming a deck class is claimed as a subcircuit by name alone, so
    ``recover_resistor_x_card`` reports it unhandled (never a zero-ohm or
    misconnected device) and the reader defers to KLayout's default
    ``element()``, which has no ``X`` handler and raises. That loud refusal is
    pre-#8504 behaviour, pinned here so the module split cannot soften it."""
    with pytest.raises(RuntimeError, match="Not a known element type: 'X'"):
        _read(tmp_path, card, resistor_classes=_LOOKUP)


def test_cards_naming_one_class_share_one_device_class_object(tmp_path):
    netlist = _read(
        tmp_path,
        "X$1 RA RB vsubs res_high_po r=10 L=1U W=1U",
        "X$2 RB RA vsubs res_high_po r=20 L=2U W=1U",
        resistor_classes=_LOOKUP,
    )
    assert len(_devices_named(netlist, "res_high_po")) == 2
    registered = [
        klass for klass in netlist.each_device_class() if klass.name == "res_high_po"
    ]
    assert len(registered) == 1


def test_resistor_classes_for_deck_lists_base_and_flavour_names():
    flavour = types.SimpleNamespace(name="ppolyf_u_1k")
    deck = types.SimpleNamespace(
        resistors=[types.SimpleNamespace(name="ppolyf_u", flavours=[flavour])]
    )
    assert resistor_classes_for_deck(deck) == {
        "PPOLYF_U": "ppolyf_u",
        "PPOLYF_U_1K": "ppolyf_u_1k",
    }
    assert resistor_classes_for_deck(None) == {}


def test_bulk_resistor_device_class_is_klayout_s_resistor_with_bulk():
    device_class = bulk_resistor_device_class("res_high_po")
    assert isinstance(device_class, kdb.DeviceClassResistorWithBulk)
    assert device_class.name == "res_high_po"
    assert [t.name for t in device_class.terminal_definitions()] == ["A", "B", "W"]


def test_capacitor_recovery_re_exports_resistor_names_unchanged():
    assert (
        netlist_capacitor_recovery.resistor_classes_for_deck
        is netlist_resistor_recovery.resistor_classes_for_deck
    )
    assert (
        netlist_capacitor_recovery.bulk_resistor_device_class
        is netlist_resistor_recovery.bulk_resistor_device_class
    )
    assert recover_resistor_x_card is netlist_resistor_recovery.recover_resistor_x_card

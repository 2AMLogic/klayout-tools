"""Issue #12562: a converted resistor card can be written without the
positional ``0`` placeholder, decided where the card is written so that a
native grounded-bulk card of the same class is never touched."""

from __future__ import annotations

import pytest

from klayout_tools.netlist_normalize import NormalizeError, convert_reference_netlist
from klayout_tools.netlist_value_slot import (
    resistor_placeholder,
    resistor_value_omitted,
)

GENERIC = "sky130_fd_pr__res_generic_po"
XHIGH = "sky130_fd_pr__res_xhigh_po_1p41"
DEVICE_MAP = {
    GENERIC: {"kind": "resistor", "class": GENERIC},
    XHIGH: {"kind": "resistor", "class": XHIGH, "width_um": 1.41},
    "sky130_fd_pr__cap_mim_m3_1": {
        "kind": "capacitor",
        "class": "sky130_fd_pr__model__cap_mim",
    },
}
SOURCE = f"""\
.subckt T a b c d sub
XR1 a b {GENERIC} L=10.8 W=2
XR2 c d sub {XHIGH} L=10
XR3 c d 0 {XHIGH} L=10
R4 c d 0 {XHIGH} L=10u W=1.41u
R5 a b sky130_fd_pr__res_generic_m1 W=0.14 L=1000
XC1 a b sky130_fd_pr__cap_mim_m3_1 W=10 L=5
.ends
"""


def _cards(text: str) -> dict[str, str]:
    return {line.split()[0]: line for line in text.splitlines() if line[:1] in "RC"}


def _convert(**kwargs) -> dict[str, str]:
    result = convert_reference_netlist(
        SOURCE, deck="sky130", device_map=DEVICE_MAP, **kwargs
    )
    return _cards(result.text)


def test_default_cards_keep_the_placeholder():
    assert _convert() == {
        "R1": f"R1 a b 0 {GENERIC} L=10.8U W=2U",
        "R2": f"R2 c d sub 0 {XHIGH} L=10U W=1.41U",
        "R3": f"R3 c d 0 0 {XHIGH} L=10U W=1.41U",
        "R4": f"R4 c d 0 {XHIGH} L=10u W=1.41u",
        "R5": "R5 a b 0 res_generic_m1 L=1000U W=0.14U",
        "C1": "C1 b a 0 sky130_fd_pr__model__cap_mim A=50P P=30U",
    }
    assert resistor_placeholder() == " 0"


def test_omitted_slot_leaves_only_nets_before_the_class():
    with resistor_value_omitted():
        cards = _convert()
    # Two terminals, a named bulk, and a bulk on node 0: the nodes as called.
    assert cards["R1"] == f"R1 a b {GENERIC} L=10.8U W=2U"
    assert cards["R2"] == f"R2 c d sub {XHIGH} L=10U W=1.41U"
    assert cards["R3"] == f"R3 c d 0 {XHIGH} L=10U W=1.41U"
    # A valueless foundry card the conversion rewrites is written the same way.
    assert cards["R5"] == "R5 a b res_generic_m1 L=1000U W=0.14U"
    # The capacitor slot is not this setting's to decide.
    assert cards["C1"] == "C1 b a 0 sky130_fd_pr__model__cap_mim A=50P P=30U"


def test_a_native_grounded_bulk_card_is_not_rewritten():
    """``R4`` carries the same tokens a converted ``R3`` ends up with. A pass
    over the converted text could not keep one and strip the other."""
    with resistor_value_omitted():
        cards = _convert()
    assert cards["R4"] == f"R4 c d 0 {XHIGH} L=10u W=1.41u"
    assert cards["R4"].split()[:5] == cards["R3"].replace("R3", "R4").split()[:5]


def test_the_classes_are_still_reported_as_placeholder_valued():
    with resistor_value_omitted():
        result = convert_reference_netlist(SOURCE, deck="sky130", device_map=DEVICE_MAP)
    assert result.placeholder_value_classes == {
        GENERIC: "resistor",
        XHIGH: "resistor",
        "res_generic_m1": "resistor",
        "sky130_fd_pr__model__cap_mim": "capacitor",
    }


def test_a_computed_value_is_kept():
    source = f".subckt T a b\nXR1 a b {GENERIC} L=10.8 W=2\n.ends\n"
    with resistor_value_omitted():
        text = convert_reference_netlist(
            source, deck="sky130", resistor_value_classes=["res_generic_po"]
        ).text
    card = _cards(text)["R1"].split()
    assert card[:3] == ["R1", "a", "b"] and card[4] == "res_generic_po"
    assert float(card[3]) > 0


def test_omit_false_keeps_the_default_shape():
    with resistor_value_omitted(False):
        assert _convert()["R1"] == f"R1 a b 0 {GENERIC} L=10.8U W=2U"


def test_the_setting_ends_with_the_block():
    with resistor_value_omitted():
        assert resistor_placeholder() == ""
        with resistor_value_omitted(False):
            assert resistor_placeholder() == " 0"
        assert resistor_placeholder() == ""
    assert resistor_placeholder() == " 0"
    assert _convert()["R1"] == f"R1 a b 0 {GENERIC} L=10.8U W=2U"


def test_the_setting_ends_when_the_conversion_raises():
    broken = ".subckt T a b\nXR1 a b no_such_device L=1 W=1\n.ends\n"
    with pytest.raises(NormalizeError), resistor_value_omitted():
        convert_reference_netlist(broken, deck="sky130")
    assert resistor_placeholder() == " 0"

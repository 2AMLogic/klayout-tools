"""A reference-stub pin an abstracted cell lacks is a ``klt lvs`` mismatch
(issue #9149)."""

from __future__ import annotations

import pytest

from klayout_tools.lvs_base import CATEGORY_PIN_UNMATCHED
from klayout_tools.lvs_pin_interface import _abstract_cell_pin_findings


def _pin_only_netlist(pins_by_circuit):
    """Pin-only circuits, the shape `--abstract-cells` writes for a cell."""
    import klayout.db as kdb

    netlist = kdb.Netlist()
    for name, pins in pins_by_circuit.items():
        circuit = kdb.Circuit()
        circuit.name = name
        for pin in pins:
            circuit.create_pin(pin)
        netlist.add(circuit)
    return netlist


def _findings(layout_pins, reference_pins, cells=("LEAF",)):
    return _abstract_cell_pin_findings(
        _pin_only_netlist(layout_pins),
        _pin_only_netlist(reference_pins),
        [{"cell": cell} for cell in cells],
    )


def _leaf(names):
    return next(name for name in names if name.upper() == "LEAF")


@pytest.mark.parametrize(
    ("layout_pins", "reference_pins", "absent"),
    [
        ({"LEAF": ("WL",)}, {"LEAF": ("WL", "EXTRA")}, ["EXTRA"]),
        ({"LEAF": ("WL", "EXTRA2")}, {"LEAF": ("WL",)}, []),
        ({"LEAF": ("WL", "X2")}, {"LEAF": ("WL", "EXTRA")}, []),
        ({"leaf": ("Wl", "Extra")}, {"LEAF": ("WL", "EXTRA")}, []),
        ({"LEAF": ("WL",)}, {"LEAF": ("WL", "WL")}, ["WL"]),
        ({"LEAF": ("WL", "X2")}, {"LEAF": ("WL", "A", "B")}, ["A", "B"]),
        ({"LEAF": ()}, {"LEAF": ("A",)}, ["A"]),
        (
            {"LEAF": ("WL",), "OTHER": ("A",)},
            {"LEAF": ("WL", "EXTRA"), "OTHER": ("A", "B")},
            ["EXTRA"],
        ),
    ],
    ids=[
        "extra-pin",
        "layout-only-extra-pin",
        "equal-count-renamed",
        "case-insensitive",
        "repeated-pin-name",
        "rename-plus-extra",
        "layout-cell-pinless",
        "only-abstracted-cells",
    ],
)
def test_findings_name_the_pins_the_layout_cell_lacks(
    layout_pins, reference_pins, absent
):
    """One ``pin.unmatched`` error per reference stub pin the abstracted
    cell's layout circuit lacks, by name and without regard to case. A
    layout cell declaring more pins, an equal count under other names, and a
    circuit the request did not abstract are all left alone."""
    findings = _findings(layout_pins, reference_pins)

    assert [
        (finding["category"], finding["severity"], finding["side"])
        for finding in findings
    ] == [(CATEGORY_PIN_UNMATCHED, "error", "reference")] * len(absent)
    assert [finding["net"] for finding in findings] == [
        {"layout": None, "reference": pin} for pin in absent
    ]
    assert [finding["circuit"] for finding in findings] == [
        {"layout": _leaf(layout_pins), "reference": _leaf(reference_pins)}
        for _ in absent
    ]
    assert [finding["details"] for finding in findings] == [
        {
            "layout_pins": list(layout_pins[_leaf(layout_pins)]),
            "reference_pins": list(reference_pins[_leaf(reference_pins)]),
        }
        for _ in absent
    ]


def test_findings_need_the_cell_on_both_sides():
    """Nothing is checked for a cell flattened away on either side, or for a
    request that abstracted nothing."""
    layout = _pin_only_netlist({"LEAF": ("WL",)})
    reference = _pin_only_netlist({"LEAF": ("WL", "EXTRA")})
    empty = _pin_only_netlist({})
    cells = [{"cell": "LEAF"}]

    assert _abstract_cell_pin_findings(layout, empty, cells) == []
    assert _abstract_cell_pin_findings(empty, reference, cells) == []
    assert _abstract_cell_pin_findings(layout, reference, []) == []

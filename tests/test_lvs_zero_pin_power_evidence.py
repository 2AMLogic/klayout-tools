"""Power-pin evidence from libraries with pinless cells (issue #8297)."""

from klayout_tools import lvs, lvs_power
from test_lvs import (
    _FAKE_CTS_LIBRARY_PIN_ORDERS,
    _fake_cts_gate_level_reference,
    _FakeCircuit,
    _FakeNetlist,
)


def test_gate_level_power_pin_evidence_skips_a_zero_pin_master():
    """Issue #8297: a library master the library declares with **zero** pins
    is no evidence and is skipped -- it neither empties the intersection nor
    appears in `masters`.

    A declared-zero-pin cell contributes `set()` to condition 2's
    intersection, so before the skip it collapsed the whole universe to
    empty: *declaring* the cell (the workaround a user reaches for when a
    reference instantiates a cell the library does not list) switched the
    power check off, while *not* declaring it left it on. The result with the
    zero-pin master instantiated must equal the result without it -- same
    universe, same `masters`, same `corroborated`, same (absent)
    `libraries`."""
    library = dict(_FAKE_CTS_LIBRARY_PIN_ORDERS, **{"mylib__test_cell": []})
    without = lvs._gate_level_power_pin_evidence_detail(
        _fake_cts_gate_level_reference(), _FAKE_CTS_LIBRARY_PIN_ORDERS
    )
    assert without == (
        frozenset({"VGND", "VNB", "VPB", "VPWR"}),
        ["MYLIB__CLKBUF_1", "MYLIB__DFXTP_1", "MYLIB__INV_1"],
        True,
        None,
    )
    reference = _FakeNetlist(
        [
            *_fake_cts_gate_level_reference().each_circuit(),
            _FakeCircuit("MYLIB__TEST_CELL", []),
        ]
    )
    assert lvs._gate_level_power_pin_evidence_detail(reference, library) == without
    assert lvs._gate_level_power_pin_evidence(reference, library) == without[:3]


def test_gate_level_power_pin_evidence_treats_blank_pin_names_as_zero_pins():
    """Issue #8297 edge: a declared pin list of only empty strings is a
    zero-pin declaration -- `declared` drops falsy pin names, so the master is
    skipped exactly like a `[]` declaration instead of emptying the
    intersection."""
    library = dict(_FAKE_CTS_LIBRARY_PIN_ORDERS, **{"mylib__test_cell": [""]})
    reference = _FakeNetlist(
        [
            *_fake_cts_gate_level_reference().each_circuit(),
            _FakeCircuit("MYLIB__TEST_CELL", []),
        ]
    )
    assert lvs._gate_level_power_pin_evidence_detail(reference, library) == (
        frozenset({"VGND", "VNB", "VPB", "VPWR"}),
        ["MYLIB__CLKBUF_1", "MYLIB__DFXTP_1", "MYLIB__INV_1"],
        True,
        None,
    )


def test_gate_level_power_pin_evidence_all_zero_pin_masters_is_no_evidence():
    """Issue #8297: when *every* instantiated library master declares zero
    pins there is no evidence at all, and it stays "no evidence" -- an empty
    universe (never `None`, so the derivation is still reported), no masters,
    `power_connectivity.status: "unchecked"` (never `match`), and a `reason`
    that does not claim the reference instantiates no library cell: it does,
    the cells simply declare nothing, which the reason must say instead."""
    library = {"mylib__test_cell": [], "mylib__blank_cell": [""]}
    reference = _FakeNetlist(
        [
            _FakeCircuit("TOP", ["IN", "OUT"]),
            _FakeCircuit("MYLIB__TEST_CELL", []),
            _FakeCircuit("MYLIB__BLANK_CELL", []),
        ]
    )
    assert lvs._gate_level_power_pin_evidence_detail(reference, library) == (
        frozenset(),
        [],
        False,
        None,
    )
    derivation = lvs_power._power_pins_derivation([], False)
    assert "zero pins" in derivation["reason"]
    assert "skipped" in derivation["reason"]
    report = lvs_power._power_connectivity_report(
        _FakeNetlist([]), reference, library, expected_nets=None
    )
    assert report["status"] == lvs.POWER_STATUS_UNCHECKED
    assert report["power_pins"] == []
    assert report["power_pins_derivation"] == derivation


def test_gate_level_power_pin_evidence_skips_a_zero_pin_master_per_library():
    """Issue #8297 under the per-library rule (issue #2707): the skip happens
    before the per-library grouping, so a zero-pin master attributed to a
    library neither empties that library's own intersection -- here a fully
    corroborated two-shape library -- nor is counted in its `libraries[]`
    record, its `master_count`, or the shapes behind its `corroborated`."""
    pins = {
        "mylib__inv_1": ["A", "VGND", "VNB", "VPB", "VPWR", "Y"],
        "mylib__clkbuf_1": ["A", "VGND", "VNB", "VPB", "VPWR", "X"],
        "mylib__test_cell": [],
        "sramlib__sram_1": ["A", "VCCD1", "VSSD1"],
    }

    def attributed(cells: dict[str, list[str]]) -> lvs._AttributedPinOrders:
        orders = lvs._AttributedPinOrders(cells)
        orders.cell_libraries.update(
            {cell.upper(): cell.split("__")[0] for cell in cells}
        )
        return orders

    circuits = [
        _FakeCircuit("TOP", ["CLK", "D0", "Q0"]),
        _FakeCircuit("MYLIB__INV_1", ["A"]),
        _FakeCircuit("MYLIB__CLKBUF_1", ["A"]),
        _FakeCircuit("SRAMLIB__SRAM_1", ["A"]),
    ]
    without = lvs._gate_level_power_pin_evidence_detail(
        _FakeNetlist(circuits),
        attributed({cell: pins[cell] for cell in pins if cell != "mylib__test_cell"}),
    )
    assert without == (
        frozenset({"VGND", "VNB", "VPB", "VPWR", "VCCD1", "VSSD1"}),
        ["MYLIB__CLKBUF_1", "MYLIB__INV_1", "SRAMLIB__SRAM_1"],
        False,
        [
            {
                "library": "mylib",
                "masters": ["MYLIB__CLKBUF_1", "MYLIB__INV_1"],
                "master_count": 2,
                "corroborated": True,
                "power_pins": ["VGND", "VNB", "VPB", "VPWR"],
            },
            {
                "library": "sramlib",
                "masters": ["SRAMLIB__SRAM_1"],
                "master_count": 1,
                "corroborated": False,
                "power_pins": ["VCCD1", "VSSD1"],
            },
        ],
    )
    with_zero_pin = lvs._gate_level_power_pin_evidence_detail(
        _FakeNetlist([*circuits, _FakeCircuit("MYLIB__TEST_CELL", [])]),
        attributed(pins),
    )
    assert with_zero_pin == without

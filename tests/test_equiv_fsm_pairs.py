"""What :mod:`klayout_tools.equiv_fsm_pairs` compares at the start of a
map-based ``klt equiv`` proof (issue #12421). No Yosys;
``tests/test_equiv_fsm_tie_cells_yosys.py`` runs the proofs themselves.
"""

from __future__ import annotations

import pytest

from klayout_tools.equiv_fsm_pairs import compare_as_assumed, pairing_lines

_GOLD = [2, 2, "0", "0"]
_GATE = [3, 3, "x", "x"]


def _cell(kind: str, **ports: list) -> dict:
    return {
        "type": kind,
        "port_directions": {
            port: "output" if port in ("Q", "Y") else "input" for port in ports
        },
        "connections": {port: [*bits] for port, bits in ports.items()},
    }


def _eqx(gold: list, gate: list) -> dict:
    return _cell("$eqx", A=gold, B=gate, Y=[9])


def _module(cells: dict, **wires: list) -> dict:
    return {
        "netnames": {name: {"bits": [*bits]} for name, bits in wires.items()},
        "cells": cells,
        "ports": {"out": {"direction": "output", "bits": []}},
    }


def _skipped(name: str, side: str, *bits: int) -> str:
    return "".join(
        f"  Skipping signal bit {name}_{side} [{bit}]: undriven on {side} side.\n"
        for bit in bits
    )


def _paired(*names: str) -> str:
    return "".join(
        f"Presumably equivalent wires: {name}_gold ({{ 2'x \\a }}), "
        f"{name}_gate ({{ 2'00 \\b }}) -> {name}\n"
        for name in names
    )


def _sides(cell: dict) -> tuple[list, list]:
    return cell["connections"]["A"], cell["connections"]["B"]


def _compared(module: dict, name: str = "cmp") -> list[tuple]:
    """``(gold, gate, exact)`` per bit of a comparison. ``exact`` is false where
    the gate side is ``gate``, but ``x`` while the gold is ``x``."""

    cells = module["cells"].values()
    is_x = {
        net: gold
        for cell in cells
        if cell["type"] == "$bweqx" and set(cell["connections"]["B"]) == {"x"}
        for gold, net in zip(
            cell["connections"]["A"], cell["connections"]["Y"], strict=True
        )
    }
    loose = {
        net: (gold, gate)
        for cell in cells
        if cell["type"] == "$bwmux"
        for gate, gold, select, net in zip(
            *(cell["connections"][port] for port in "ABSY"), strict=True
        )
        if is_x[select] == gold
    }
    found = []
    for gold, gate in zip(*_sides(module["cells"][name]), strict=True):
        if gate in loose:
            assert loose[gate][0] == gold
            found.append((*loose[gate], False))
        else:
            found.append((gold, gate, True))
    return found


def test_only_the_skipped_bits_leave_the_comparison():
    module = _module({"cmp": _eqx(_GOLD, _GATE)}, pad_gold=_GOLD, pad_gate=_GATE)

    # Bit 2 is skipped. Bit 3 is an explicit x, which stage 1 does pair.
    compare_as_assumed(module, _paired("pad") + _skipped("pad", "gate", 2), [])

    assert _compared(module) == [
        (2, 3, False),
        (2, 3, False),
        ("0", "0", True),
        ("0", "x", True),
    ]


def test_a_bit_undriven_on_the_gold_side_leaves_the_comparison():
    module = _module({"cmp": _eqx(_GATE, _GOLD)}, pad_gold=_GATE, pad_gate=_GOLD)

    compare_as_assumed(module, _paired("pad") + _skipped("pad", "gold", 2, 3), [])

    assert _compared(module) == [(3, 2, False)] * 2 + [("0", "0", True)] * 2


def test_an_output_port_with_the_same_bits_keeps_its_comparison():
    module = _module(
        {"first": _eqx(_GOLD, _GATE), "second": _eqx(_GOLD, _GATE)},
        pad_gold=_GOLD,
        pad_gate=_GATE,
        out_gold=_GOLD,
        out_gate=_GATE,
    )

    log = _paired("out", "pad") + _skipped("pad", "gate", 2, 3)
    compare_as_assumed(module, log, [])

    compared = [_sides(module["cells"][name]) for name in ("first", "second")]
    assert compared.count((_GOLD, _GATE)) == 1


def test_mapped_state_driven_bits_and_design_cells_are_left_alone():
    cells = {
        "cmp": _eqx(_GOLD, _GATE),
        "user_gold": _eqx(["0"], ["x"]),
        "state": _eqx(["x", 4], [5, 6]),
    }
    module = _module(
        cells,
        pad_gold=_GOLD,
        pad_gate=_GATE,
        one_gold=["0"],
        one_gate=["x"],
        state_gold=["x", 4],
        state_gate=[5, 6],
    )
    log = (
        _paired("one", "pad", "state")
        + _skipped("state", "gold", 0)
        + _skipped("one", "gate", 0)
        + _skipped("pad", "gate", 0)  # Driven in the export.
    )

    compare_as_assumed(module, log, ["state"])

    assert [(gold, gate) for gold, gate, _ in _compared(module)] == [
        *zip(_GOLD, _GATE, strict=True)
    ]
    assert _sides(cells["user_gold"]) == (["0"], ["x"])
    assert _sides(cells["state"]) == (["x", 4], [5, 6])


def test_a_paired_internal_wire_is_not_compared_while_the_gold_is_x():
    argument = "pick$func$/run/rtl.v:5$2.a"  # Left by an inlined function.
    gold, gate = [2, "x", "x", "0", 5, "1"], [3, "0", 4, "x", "0", 6]
    module = _module(
        {"cmp": _eqx(gold, gate), "other": _eqx([7], [8])},
        **{f"{argument}_gold": gold, f"{argument}_gate": gate},
        unpaired_gold=[7],
        unpaired_gate=[8],
    )

    # The analysis pairs twice, so the log names every pair twice.
    compare_as_assumed(module, _paired(argument, "gone") * 2, [])

    # Any gate value is compared with a gold bit that is always defined.
    assert _compared(module) == [
        (2, 3, False),
        ("x", "0", False),
        ("x", 4, False),
        ("0", "x", True),
        (5, "0", False),
        ("1", 6, True),
    ]
    assert _sides(module["cells"]["other"]) == ([7], [8])


def test_the_added_nets_are_new_and_each_has_one_driver():
    module = _module(
        {"a": _eqx([2, 3], [4, 5]), "b": _eqx([6], [90])},
        a_gold=[2, 3],
        a_gate=[4, 5],
        b_gold=[6],
        b_gate=[90],
    )

    compare_as_assumed(module, _paired("a", "b"), [])

    added = [
        net
        for cell in module["cells"].values()
        if cell["type"] in ("$bweqx", "$bwmux")
        for net in cell["connections"]["Y"]
    ]
    assert len(added) == len(set(added)) == 6
    assert min(added) > 90


@pytest.mark.parametrize(
    ("name", "recoded"), [("state", ["state"]), ("out", [])], ids=["mapped", "output"]
)
def test_mapped_state_and_output_ports_are_compared_exactly(name, recoded):
    gold, gate = [2, "x"], [3, "0"]
    wires = {f"{name}_gold": gold, f"{name}_gate": gate}
    module = _module({"cmp": _eqx(gold, gate)}, **wires)

    compare_as_assumed(module, _paired(name), recoded)

    assert _sides(module["cells"]["cmp"]) == (gold, gate)
    assert list(module["cells"]) == ["cmp"]


@pytest.mark.parametrize("kind", ["$eqx", "$nex", "$bweqx"])
def test_a_gate_that_sees_x_keeps_all_but_constants_compared_exactly(kind):
    gold, gate = ["x", "x", 2, 2], ["1", 3, "0", 4]
    reader = {**_eqx([3], ["x"]), "type": kind}
    module = _module(
        {"cmp": _eqx(gold, gate), "reader_gate": reader}, pad_gold=gold, pad_gate=gate
    )

    compare_as_assumed(module, _paired("pad"), [])

    assert _compared(module) == [
        ("x", "1", False),
        ("x", 3, True),
        (2, "0", False),
        (2, 4, True),
    ]


@pytest.mark.parametrize(
    "register",
    [
        _cell("$_DFF_PN0_", C=[20], D=[3], Q=[30], R=[31]),
        _cell("$dff", CLK=[20], D=[3], Q=[30]),
    ],
    ids=["gate-level", "word-level"],
)
def test_a_gate_bit_that_reaches_a_clock_is_compared_exactly(register):
    """Through a latch and a flip-flop, but not the data input of a register
    or the ``C`` input of a logic cell."""

    gold, gate = ["x", "x", "x", "x", "x", 2], [3, 4, 5, 6, "1", 20]
    cells = {
        "cmp": _eqx(gold, gate),
        "register_gate": register,
        "gating_gate": _cell("$_AND_", A=[21], B=[22], Y=[20]),
        "latch_gate": _cell("$_DLATCH_N_", D=[4], E=[23], Q=[21]),
        "divider_gate": _cell("$_DFF_P_", C=[23], D=[5], Q=[22]),
        "logic_gate": _cell("$_AOI3_", A=[24], B=[25], C=[6], Y=[26]),
        "register_gold": _cell("$_DFF_P_", C=[3], D=[6], Q=[27]),
    }
    module = _module(cells, pad_gold=gold, pad_gate=gate)

    compare_as_assumed(module, _paired("pad"), [])

    assert _compared(module) == [
        ("x", 3, False),
        ("x", 4, True),
        ("x", 5, True),
        ("x", 6, False),
        ("x", "1", False),
        (2, 20, True),
    ]


def test_a_loop_on_the_way_to_a_clock_ends():
    gold, gate = ["x"], [3]
    cells = {
        "cmp": _eqx(gold, gate),
        "divider_gate": _cell("$_DFF_P_", C=[4], D=[5], Q=[4]),
        "invert_gate": _cell("$_NAND_", A=[4], B=[3], Y=[5]),
    }
    module = _module(cells, pad_gold=gold, pad_gate=gate)

    compare_as_assumed(module, _paired("pad"), [])

    assert _compared(module) == [("x", 3, True)]


def test_both_pairings_take_the_same_options():
    first, _, second = pairing_lines("paired", "/run/names", "/run/fsm.enc")

    options = "-blacklist /run/names -encfile /run/fsm.enc gold gate"
    assert first == f"equiv_make {options} klt_pairs"
    assert second == f"equiv_make -make_assert {options} paired"

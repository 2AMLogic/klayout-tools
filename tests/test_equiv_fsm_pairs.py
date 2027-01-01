"""Which bits :mod:`klayout_tools.equiv_fsm_pairs` leaves out of the start of a
map-based ``klt equiv`` proof (issue #12421). No Yosys;
``tests/test_equiv_fsm_tie_cells_yosys.py`` runs the proofs themselves.
"""

from __future__ import annotations

from klayout_tools.equiv_fsm_pairs import drop_unpaired_bits, pairing_lines

_GOLD = [2, 2, "0", "0"]
_GATE = [3, 3, "x", "x"]


def _eqx(gold: list, gate: list) -> dict:
    return {"type": "$eqx", "connections": {"A": [*gold], "B": [*gate], "Y": [9]}}


def _module(cells: dict, **wires: list) -> dict:
    return {
        "netnames": {name: {"bits": [*bits]} for name, bits in wires.items()},
        "cells": cells,
    }


def _skipped(name: str, side: str, *bits: int) -> str:
    return "".join(
        f"  Skipping signal bit {name}_{side} [{bit}]: undriven on {side} side.\n"
        for bit in bits
    )


def _sides(cell: dict) -> tuple[list, list]:
    return cell["connections"]["A"], cell["connections"]["B"]


def test_only_the_skipped_bits_leave_the_comparison():
    module = _module({"cmp": _eqx(_GOLD, _GATE)}, pad_gold=_GOLD, pad_gate=_GATE)

    # Bit 2 is skipped. Bit 3 is an explicit x, which stage 1 does pair.
    drop_unpaired_bits(module, _skipped("pad", "gate", 2), [])

    assert _sides(module["cells"]["cmp"]) == ([2, 2, "0", "0"], [3, 3, "0", "x"])


def test_a_bit_undriven_on_the_gold_side_leaves_the_comparison():
    module = _module({"cmp": _eqx(_GATE, _GOLD)}, pad_gold=_GATE, pad_gate=_GOLD)

    drop_unpaired_bits(module, _skipped("pad", "gold", 2, 3), [])

    assert _sides(module["cells"]["cmp"]) == ([3, 3, "0", "0"], [2, 2, "0", "0"])


def test_an_output_port_with_the_same_bits_keeps_its_comparison():
    module = _module(
        {"wire": _eqx(_GOLD, _GATE), "port": _eqx(_GOLD, _GATE)},
        pad_gold=_GOLD,
        pad_gate=_GATE,
        out_gold=_GOLD,
        out_gate=_GATE,
    )

    drop_unpaired_bits(module, _skipped("pad", "gate", 2, 3), [])

    compared = [_sides(cell) for cell in module["cells"].values()]
    assert compared.count((_GOLD, _GATE)) == 1


def test_mapped_state_driven_bits_and_design_cells_are_left_alone():
    cells = {
        "cmp": _eqx(_GOLD, _GATE),
        "user_gate": _eqx(["0"], ["x"]),
        "state": _eqx(["x", 4], [5, 6]),
    }
    module = _module(
        cells,
        pad_gold=_GOLD,
        pad_gate=_GATE,
        one_gold=["0"],
        one_gate=["x"],
        state_gold=["x", 4],
        state_gate=[7],
    )
    log = (
        _skipped("state", "gold", 0)
        + _skipped("one", "gate", 0)
        + _skipped("pad", "gate", 0)  # Driven in the export.
    )

    drop_unpaired_bits(module, log, ["state"])

    assert _sides(cells["cmp"]) == (_GOLD, _GATE)
    assert _sides(cells["user_gate"]) == (["0"], ["x"])
    assert _sides(cells["state"]) == (["x", 4], [5, 6])


def test_both_pairings_take_the_same_options():
    first, _, second = pairing_lines("paired", "/run/names", "/run/fsm.enc")

    options = "-blacklist /run/names -encfile /run/fsm.enc gold gate"
    assert first == f"equiv_make {options} klt_pairs"
    assert second == f"equiv_make -make_assert {options} paired"

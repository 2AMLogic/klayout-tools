"""The register map and comparison circuit of the ``"yosys-sequential"``
engine's register-transition correspondence proof (issue #8185), as pure
functions over a Yosys JSON export: which names identify a register across
two netlists, when a map is refused, and what the comparison circuit shares
and asserts. No subprocess; see ``tests/test_equiv_transition.py`` for the
Yosys-driven verdicts.
"""

from __future__ import annotations

import pytest

from klayout_tools.equiv_transition_map import plan
from klayout_tools.equiv_transition_miter import build_miter

_CLK = {"direction": "input", "bits": [2]}


def _flip_flop(kind: str, q: int, d: int, clock: int, reset: int | None = None) -> dict:
    directions = {"C": "input", "D": "input", "Q": "output"}
    connections: dict = {"C": [clock], "D": [d], "Q": [q]}
    if reset is not None:
        directions["R"] = "input"
        connections["R"] = [reset]
    return {"type": kind, "port_directions": directions, "connections": connections}


def _module(cells: dict, names: dict, ports: dict | None = None) -> dict:
    netnames = {name: {"hide_name": 0, "bits": bits} for name, bits in names.items()}
    return {
        "ports": {"clk": _CLK} if ports is None else ports,
        "cells": cells,
        "netnames": netnames,
    }


def _document(gold: dict, gate: dict) -> dict:
    return {"modules": {"gold": gold, "gate": gate}}


def _dut(names: dict, q: int, d: int, clock: int, kind="$_DFF_P_", reset=None) -> dict:
    return _module({"ff": _flip_flop(kind, q, d, clock, reset)}, names)


def test_plan_pairs_registers_by_stable_names_only():
    gold = _dut({"ctrl._34_.IQ": [10], "state": [10], "_038_": [11]}, 10, 11, 2)
    gate = _dut({"ctrl._50_.IQ": [70], "state": [70], "_039_": [71]}, 70, 71, 62)
    gate["netnames"]["$0\\q"] = {"hide_name": 1, "bits": [70]}

    mapped = plan(_document(gold, gate))

    assert not isinstance(mapped, str)
    pairs = mapped[2]
    assert [(pair[0].q, pair[1].q, pair[2]) for pair in pairs] == [(10, 70, "state[0]")]
    assert pairs[0][0].keys == pairs[0][1].keys == {("state", 0)}


def test_plan_without_registers_is_an_empty_total_map():
    ports = {
        "a": {"direction": "input", "bits": [3]},
        "b": {"direction": "input", "bits": [4]},
        "y": {"direction": "output", "bits": [5]},
    }
    and_gate = {
        "type": "$_AND_",
        "port_directions": {"A": "input", "B": "input", "Y": "output"},
        "connections": {"A": [3], "B": [4], "Y": [5]},
    }
    gold = _module({"g": and_gate}, {"a": [3], "b": [4], "y": [5]}, ports)
    gate = _module({"g": and_gate}, {"a": [3], "b": [4], "y": [5]}, ports)

    mapped = plan(_document(gold, gate))

    assert not isinstance(mapped, str)
    assert mapped[2] == []
    miter, comparisons = build_miter(*mapped)
    assert sorted(miter["equiv_transition"]["ports"]) == ["in_a", "in_b"]
    assert [c.label for c in comparisons] == ["out.y[0]"]


@pytest.mark.parametrize(
    ("gold", "gate", "fragment"),
    [
        (
            _module(
                {
                    "a": _flip_flop("$_DFF_P_", 10, 11, 2),
                    "b": _flip_flop("$_DFF_P_", 12, 13, 2),
                },
                {"state": [10, 12]},
            ),
            _dut({"state": [70, 70]}, 70, 71, 62),
            "ambiguous register map: 2 gold and 1 gate registers share a stable name",
        ),
        (
            _dut({"state": [10]}, 10, 11, 2),
            _module(
                {
                    "c": _flip_flop("$_DFF_P_", 70, 71, 62),
                    "d": _flip_flop("$_DFF_P_", 72, 73, 62),
                },
                {"state": [70], "$mem": [72]},
            ),
            "incomplete register map: 1 of 1 gold and 2 gate registers are paired "
            "by a shared stable RTL name (1 carry no stable name at all)",
        ),
        (
            _dut({"state": [10]}, 10, 11, 2, "$_DFF_PP0_", reset=9),
            _dut({"state": [70]}, 70, 71, 62),
            "register state[0] is $_DFF_PP0_ in gold but $_DFF_P_ in gate",
        ),
        (
            _dut({"state": [10]}, 10, 11, 2),
            _module(
                {
                    "l": {
                        "type": "$_DLATCH_P_",
                        "port_directions": {"D": "input", "E": "input", "Q": "output"},
                        "connections": {"D": [71], "E": [72], "Q": [70]},
                    },
                    "c": _flip_flop("$_DFF_P_", 74, 73, 62),
                },
                {"state": [74]},
            ),
            "cell 'l' of type $_DLATCH_P_ is not modelled",
        ),
    ],
)
def test_plan_refuses_an_unusable_map(gold, gate, fragment):
    reason = plan(_document(gold, gate))

    assert isinstance(reason, str)
    assert fragment in reason


@pytest.mark.parametrize(
    ("gold_name", "gate_name"),
    [("gate", "right_state"), ("left_state", "gold"), ("left_state", "right_state")],
)
def test_plan_refuses_unmatched_register_names(gold_name, gate_name):
    gold = _dut({gold_name: [10]}, 10, 11, 2)
    gate = _dut({gate_name: [70]}, 70, 71, 62)

    assert plan(_document(gold, gate)) == (
        "incomplete register map: 0 of 1 gold and 1 gate registers are paired "
        "by a shared stable RTL name (0 carry no stable name at all)"
    )


def test_incomplete_map_names_added_state_only_when_the_gate_has_more():
    gold = _dut({"state": [10]}, 10, 11, 2)
    more = _module(
        {
            "c": _flip_flop("$_DFF_P_", 70, 71, 62),
            "d": _flip_flop("$_DFF_P_", 72, 73, 62),
        },
        {"state": [70], "$mem": [72]},
    )

    reason = plan(_document(gold, more))

    assert "the gate has more registers than gold" in reason
    assert "ROM's read port" in reason
    assert "request.synthesis.memory_nordff" in reason
    assert "FSM re-encoding" in reason
    renamed = _dut({"other": [70]}, 70, 71, 62)
    assert "more registers" not in plan(_document(gold, renamed))


def test_plan_refuses_incompatible_initial_values():
    gold = _dut({"state": [10]}, 10, 11, 2)
    gold["netnames"]["state"]["attributes"] = {"init": "1"}
    gate = _dut({"state": [70]}, 70, 71, 62)

    assert plan(_document(gold, gate)) == (
        "register state[0] has initial value ['1'] in gold but none in gate"
    )


def test_plan_accepts_matching_initial_values():
    gold = _dut({"state": [10]}, 10, 11, 2)
    gold["netnames"]["state"]["attributes"] = {"init": "0"}
    gate = _dut({"state": [70]}, 70, 71, 62)
    gate["netnames"]["state"]["attributes"] = {"init": "0"}

    assert not isinstance(plan(_document(gold, gate)), str)


def _two_registers(names: dict, base: int) -> dict:
    """Two ``$_DFF_P_`` cells with Q nets ``base`` and ``base + 2``, aliased
    by ``names``."""

    return _module(
        {
            "r0": _flip_flop("$_DFF_P_", base, base + 1, 2),
            "r1": _flip_flop("$_DFF_P_", base + 2, base + 3, 2),
        },
        names,
    )


@pytest.mark.parametrize("side_name", ["gold", "gate"])
@pytest.mark.parametrize(
    "names",
    [
        # Register 1 carries bit 0 of the net: the key equals register 0's node.
        {"a": [0], "SIDE": [1]},
        # Register 0 carries bit 1 of the net: the key equals register 1's node.
        {"SIDE": [None, 0], "b": [1]},
        # Both registers named by the net, each bit index equal to its own.
        {"SIDE": [0, 1]},
    ],
)
def test_plan_maps_registers_aliased_by_a_net_named_like_a_side(side_name, names):
    """A public net named exactly ``gold`` or ``gate`` is an ordinary stable
    name: its ``(name, bit)`` key must not be mistaken for a register node of
    the union-find (issue #8272)."""

    def aliases(base: int) -> dict:
        return {
            (side_name if name == "SIDE" else name): [
                99 if register is None else base + 2 * register
                for register in registers
            ]
            for name, registers in names.items()
        }

    gold = _two_registers(aliases(10), 10)
    gate = _two_registers(aliases(70), 70)

    mapped = plan(_document(gold, gate))

    assert not isinstance(mapped, str), mapped
    pairs = mapped[2]
    assert sorted((pair[0].q, pair[1].q) for pair in pairs) == [(10, 70), (12, 72)]
    expected = {
        f"{side_name if name == 'SIDE' else name}[{bit}]"
        for name, registers in names.items()
        for bit, register in enumerate(registers)
        if register is not None
    }
    assert {pair[2] for pair in pairs} <= expected


@pytest.mark.parametrize("side_name", ["gold", "gate"])
def test_plan_still_refuses_a_genuine_ambiguity_under_a_side_named_net(side_name):
    """Tagging the register nodes must not hide a real ambiguity: two gold
    registers and one gate register sharing one stable name stay refused."""

    gold = _two_registers({side_name: [10, 12]}, 10)
    gate = _dut({side_name: [70, 70]}, 70, 71, 62)

    assert plan(_document(gold, gate)) == (
        "ambiguous register map: 2 gold and 1 gate registers share a stable name"
    )


@pytest.mark.parametrize(
    "gate_ports",
    [
        {"clk": {"direction": "input", "bits": [62, 63]}},
        {"clk": {"direction": "inout", "bits": [62]}},
        {},
    ],
)
def test_plan_refuses_differing_primary_interfaces(gate_ports):
    gold = _module({}, {}, {"clk": _CLK})
    gate = _module({}, {}, gate_ports)

    assert isinstance(plan(_document(gold, gate)), str)


def test_build_miter_shares_nets_and_asserts_every_compared_bit():
    ports = {
        "clk": {"direction": "input", "bits": [2]},
        "d": {"direction": "input", "bits": [11]},
        "q": {"direction": "output", "bits": [10]},
    }
    gold = _module(
        {"ff": _flip_flop("$_DFF_P_", 10, 11, 2)},
        {"state": [10], "d": [11], "clk": [2]},
        ports,
    )
    gate = _module(
        {"ff": _flip_flop("$_DFF_P_", 70, 71, 62)},
        {"state": [70], "d": [71], "clk": [62]},
        {
            "clk": {"direction": "input", "bits": [62]},
            "d": {"direction": "input", "bits": [71]},
            "q": {"direction": "output", "bits": [70]},
        },
    )

    miter, comparisons = build_miter(*plan(_document(gold, gate)))

    module = miter["equiv_transition"]
    assert all(not c["type"].startswith("$_DFF") for c in module["cells"].values())
    assert [c.label for c in comparisons] == [
        "out.q[0]",
        "reg.state[0].C",
        "reg.state[0].D",
    ]
    assert module["ports"]["state_0"]["bits"] == [10]
    # Gate nets are shifted above the highest gold bit, then shared nets are
    # aliased back onto the gold id: both flip-flops' D nets are their side's
    # `d` input port, so the comparison reads the one shared bit 11 twice.
    eqx = module["cells"]["klt_eqx.reg.state[0].D"]
    assert eqx["type"] == "$eqx"
    assert eqx["connections"]["A"] == eqx["connections"]["B"] == [11]
    assert module["netnames"]["klt_cmp.reg.state[0].D"]["hide_name"] == 0

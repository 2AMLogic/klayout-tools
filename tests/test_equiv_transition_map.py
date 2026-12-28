"""The register map and comparison circuit of the ``"yosys-sequential"``
engine's register-transition correspondence proof (issue #8185), as pure
functions over a Yosys JSON export: which names identify a register across
two netlists, when a map is refused, and what the comparison circuit shares
and asserts. No subprocess; see ``tests/test_equiv_transition.py`` for the
Yosys-driven verdicts.
"""

from __future__ import annotations

import pytest

from klayout_tools.equiv_transition_map import Sharing, duplicate_groups, plan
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
    assert mapped.separator_normalised is False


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
    miter, comparisons = build_miter(mapped.gold, mapped.gate, mapped.pairs)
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


def _aliased_inits(module: dict, base: int, inits: dict[str, str]) -> dict:
    """``module`` with one more name per ``inits`` entry, each an alias of
    bit ``base`` carrying that ``init``; a ``$``-prefixed one is private."""

    for name, init in inits.items():
        module["netnames"][name] = {
            "hide_name": 1 if name.startswith("$") else 0,
            "bits": [base],
            "attributes": {"init": init},
        }
    return module


def test_plan_accepts_agreeing_inits_on_every_alias():
    gold = _aliased_inits(
        _dut({"state": [10]}, 10, 11, 2),
        10,
        {"state": "0", "mirror": "0", "$0\\q": "0"},
    )
    gate = _aliased_inits(_dut({"state": [70]}, 70, 71, 62), 70, {"state": "0"})

    assert not isinstance(plan(_document(gold, gate)), str)


@pytest.mark.parametrize(
    ("gold_inits", "gate_inits", "label", "after"),
    [
        # Aliases disagree on one side: refused like a gold/gate difference,
        # under the name the pair shares.
        ({"state": "0", "mirror": "1"}, {"state": "0"}, "state", "['0']"),
        # A private name identifies nothing across netlists, but its `init`
        # is still a value the net carries.
        ({"state": "0", "$0\\q": "1"}, {"state": "0"}, "state", "['0']"),
        # The same conflict on both sides is still not one initial value.
        (
            {"state": "0", "mirror": "1"},
            {"state": "0", "mirror": "1"},
            "mirror",
            "['0', '1']",
        ),
    ],
)
def test_plan_refuses_conflicting_inits_on_aliased_names(
    gold_inits, gate_inits, label, after
):
    """More than one ``init`` on a Q net's names is refused whatever the
    other side says, under the pair's own label."""

    gold = _aliased_inits(_dut({}, 10, 11, 2), 10, gold_inits)
    gate = _aliased_inits(_dut({}, 70, 71, 62), 70, gate_inits)

    assert plan(_document(gold, gate)) == (
        f"register {label}[0] has initial value ['0', '1'] in gold but {after} in gate"
    )


def test_plan_reads_one_bit_of_a_bus_alias_init():
    """A register's Q bit of a bus alias reads its own character of the
    bus's ``init`` (MSB first), beside whatever its other names say."""

    gold = _dut({"state": [10]}, 10, 11, 2)
    gold["netnames"]["bus"] = {
        "hide_name": 0,
        "bits": [9, 10],
        "attributes": {"init": "01"},
    }
    gate = _dut({"state": [70]}, 70, 71, 62)

    gate["netnames"]["state"]["attributes"] = {"init": "0"}
    assert not isinstance(plan(_document(gold, gate)), str)
    gate["netnames"]["state"]["attributes"] = {"init": "1"}
    assert plan(_document(gold, gate)) == (
        "register state[0] has initial value ['0'] in gold but ['1'] in gate"
    )
    # A bus ``init`` shorter than the bus leaves its high bits without one.
    gold["netnames"]["bus"]["attributes"] = {"init": "1"}
    assert plan(_document(gold, gate)) == (
        "register state[0] has initial value none in gold but ['1'] in gate"
    )


class _CountedNetnames(dict):
    """A ``netnames`` mapping that counts how often it is scanned."""

    def __init__(self, names: dict) -> None:
        super().__init__(names)
        self.scans = 0

    def items(self):
        self.scans += 1
        return super().items()

    def values(self):
        self.scans += 1
        return super().values()


def _netname_scans(count: int) -> tuple[int, int]:
    """``(gold scans, gate scans)`` of a ``plan`` over ``count`` register
    pairs, every register named on both sides and carrying an ``init``."""

    def module(base: int) -> tuple[dict, _CountedNetnames]:
        q_bits = [base + 2 * index for index in range(count)]
        netnames = _CountedNetnames(
            {
                f"r{index}": {
                    "hide_name": 0,
                    "bits": [bit],
                    "attributes": {"init": "0"},
                }
                for index, bit in enumerate(q_bits)
            }
        )
        cells = {
            f"r{index}": _flip_flop("$_DFF_P_", bit, bit + 1, 2)
            for index, bit in enumerate(q_bits)
        }
        return {"ports": {"clk": _CLK}, "cells": cells, "netnames": netnames}, netnames

    gold, gold_names = module(10)
    gate, gate_names = module(70)
    mapped = plan(_document(gold, gate))

    assert not isinstance(mapped, str), mapped
    assert len(mapped[2]) == count
    return gold_names.scans, gate_names.scans


def test_plan_indexes_init_values_once_per_module():
    """``netnames`` is scanned a fixed number of times per module however
    many register pairs there are (#10996): rescanning it for every pair
    made ``plan`` quadratic in the register count."""

    assert _netname_scans(2) == _netname_scans(50) == (2, 2)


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

    mapped = plan(_document(gold, gate))
    miter, comparisons = build_miter(mapped.gold, mapped.gate, mapped.pairs)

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


def _merged_pair() -> tuple[dict, dict]:
    """Gold with two registers under the stable names ``a`` and ``b``, gate
    with one flip-flop under both (issue #11227)."""

    return (
        _two_registers({"a": [10], "b": [12]}, 10),
        _dut({"a": [20], "b": [20]}, 20, 21, 2),
    )


def test_duplicate_groups_and_plan_share_the_one_group_a_proof_joins():
    """``duplicate_groups`` names what a proof could join; given a proof's
    ``Sharing`` the group is one state bit and the pair's own conditions
    apply to every member (the proof itself is the driver's job, see
    ``tests/test_equiv_transition_duplicate*.py``)."""

    document = _document(*_merged_pair())
    (groups,) = duplicate_groups(document, Sharing())

    assert [group.label for group in groups["gold"]] == ["a[0]"]
    assert [member.cell for member in groups["gold"][0].members] == ["r0", "r1"]
    assert "gate" not in groups  # one flip-flop on its own is nothing to prove
    sharing = Sharing()
    assert sharing.merge("gold", [10, 12])
    mapped = plan(document, sharing)

    assert not isinstance(mapped, str), mapped
    (pair,) = mapped[2]
    assert [member.q for member in pair[0].members] == [10, 12]
    assert pair[0].keys == {("a", 0), ("b", 0)}
    assert (pair[1].q, pair[2]) == (20, "a[0]")
    for name in ("a", "b"):
        document["modules"]["gold"]["netnames"][name]["attributes"] = {"init": "1"}
    assert plan(document, sharing) == (
        "register a[0] has initial value ['1'] in gold but none in gate"
    )


def test_plan_refuses_a_sharing_that_joins_unlike_flip_flops():
    gold, gate = _merged_pair()
    gold["cells"]["r1"] = _flip_flop("$_DFF_P_", 12, 13, 2, reset=9)
    sharing = Sharing()

    assert duplicate_groups(_document(gold, gate), Sharing()) == []
    sharing.merge("gold", [10, 12])
    assert plan(_document(gold, gate), sharing) == (
        "register a[0] joins gold flip-flops that are not duplicates"
    )

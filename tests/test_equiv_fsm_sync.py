"""The synchronous reset a map-based ``klt equiv`` proof starts from (issue
#10270), planned and scripted without Yosys: the minimal analysis export of
``tests/test_equiv_fsm_design.py``, with the plain flip-flops a synchronous
design has. ``tests/test_equiv_fsm_reset_contract_yosys.py`` runs the searches.
"""

from __future__ import annotations

from copy import deepcopy

from klayout_tools import equiv_fsm_sync
from klayout_tools.equiv_fsm_design import ProofPlan, plan_proof
from test_equiv_fsm_design import _paired

#: The gold register ``state`` (bit 2): a plain flip-flop on clock ``in10``,
#: reset by ``in6`` through a mux -- a synchronous reset as ``proc`` leaves it.
_DFF = {
    "type": "$dff",
    "port_directions": {"CLK": "input", "D": "input", "Q": "output"},
    "connections": {"CLK": [10], "D": [11], "Q": [2]},
    "parameters": {"CLK_POLARITY": "1"},
}
_MUX = {
    "type": "$mux",
    "port_directions": {"A": "input", "B": "input", "S": "input", "Y": "output"},
    "connections": {"A": [12], "B": ["0"], "S": [6], "Y": [11]},
}
_DECODE = {
    "type": "$not",
    "port_directions": {"A": "input", "Y": "output"},
    "connections": {"A": [5], "Y": [4]},
}


def _export(ports, cells=None) -> dict:
    """The paired design, with ``cells`` added: inputs ``in<bit>`` for each
    bit of ``ports``. A fresh document every time, for the tests that edit
    one."""

    return _paired(
        deepcopy(
            {"dff_gold": _DFF, "mux_gold": _MUX, "decode": _DECODE, **(cells or {})}
        ),
        ports=ports,
    )


def _planned(ports, cells=None) -> ProofPlan:
    """The plan of the export, completed by :func:`equiv_fsm_sync.plan`."""

    document = _export(ports, cells)
    plan = plan_proof(document, ("state",), ["state"])
    assert isinstance(plan, ProofPlan) and plan.synchronous
    completed = equiv_fsm_sync.plan(document, plan)
    assert isinstance(completed, ProofPlan)
    return completed


def test_a_pair_without_reset_or_initial_value_is_left_to_the_search():
    plan = plan_proof(_export([6, 10]), ("state",), ["state"])

    assert isinstance(plan, ProofPlan) and plan.synchronous
    assert plan.candidates == [] and plan.clock_nets == {}
    assert plan.reset_nets == {} and plan.edges == 0 and plan.start_step == 1


def test_the_search_is_planned_from_what_reaches_the_registers():
    """Only ``in6`` reaches the mapped register's next-state logic: ``in13``
    feeds another mux, and the clocks are ticked, never held as resets."""

    other = {**_MUX, "connections": {"A": [13], "B": ["1"], "S": [6], "Y": [14]}}
    gate_level = {
        "type": "$_DFF_N_",
        "connections": {"C": [17], "D": [11], "Q": [16]},
    }
    document = _export([6, 10, 13, 17], {"other": other, "late_gate": gate_level})

    plan = equiv_fsm_sync.plan(document, plan_proof(document, ("state",), ["state"]))

    assert isinstance(plan, ProofPlan)
    assert plan.candidates == [("klt_reset_0", "1", "in6"), ("klt_reset_0", "0", "in6")]
    assert plan.clock_nets == {"klt_clock_0": "1", "klt_clock_1": "0"}
    module = document["modules"]["equiv_reset"]
    assert module["netnames"]["klt_reset_0"]["bits"] == [6]
    assert module["netnames"]["klt_clock_1"]["bits"] == [17]


def test_an_input_behind_a_register_is_still_a_candidate():
    """A reset synchronised through ``rst_sync`` reaches the state machine an
    edge later; the planner looks that far."""

    synchroniser = {
        "type": "$dff",
        "port_directions": {"CLK": "input", "D": "input", "Q": "output"},
        "connections": {"CLK": [10], "D": [6], "Q": [15]},
        "parameters": {"CLK_POLARITY": "1"},
    }
    document = _export([6, 10], {"sync_gold": synchroniser})
    document["modules"]["equiv_reset"]["cells"]["mux_gold"]["connections"]["S"] = [15]

    plan = equiv_fsm_sync.plan(document, plan_proof(document, ("state",), ["state"]))

    assert isinstance(plan, ProofPlan)
    assert [name for _, _, name in plan.candidates] == ["in6", "in6"]


def test_a_register_no_input_reaches_is_no_start():
    """``state <= state``: nothing can drive it out of the unknown."""

    document = _export([6, 10])
    module = document["modules"]["equiv_reset"]
    module["cells"]["mux_gold"]["connections"].update({"A": [2], "S": ["0"]})

    status, reason = equiv_fsm_sync.plan(
        document, plan_proof(document, ("state",), ["state"])
    )

    assert status == "inconclusive" and reason == equiv_fsm_sync._NO_START


def test_one_net_clocked_on_both_edges_is_refused():
    opposite = {
        **_DFF,
        "connections": {"CLK": [10], "D": [11], "Q": [16]},
        "parameters": {"CLK_POLARITY": "0"},
    }
    document = _export([6, 10], {"other_gate": opposite})

    status, reason = equiv_fsm_sync.plan(
        document, plan_proof(document, ("state",), ["state"])
    )

    assert status == "inconclusive" and "opposite edges" in reason


def test_a_derived_clock_is_not_ticked():
    """A register clocked by another register's output has no input to hold;
    the window leaves it to the design."""

    source = {**_DFF, "connections": {"CLK": [10], "D": [6], "Q": [15]}}
    divided = {**_DFF, "connections": {"CLK": [15], "D": [11], "Q": [16]}}
    plan = _planned([6, 10], {"source_gold": source, "divided_gold": divided})

    assert list(plan.clock_nets) == ["klt_clock_0"]


def test_the_search_asks_for_an_undefined_start_at_every_edge_count():
    lines = equiv_fsm_sync.search_lines("design.json", _planned([6, 10]))

    assert lines[:5] == [
        "read_json design.json",
        "read_rtlil <<EOT",
        "autoidx 1000000000",
        "EOT",
        "clk2fflogic",
    ]
    assert len(lines) == 5 + 2 * equiv_fsm_sync.MAX_EDGES
    assert (
        "sat -seq 2 -set-init-undef -enable_undef -set-def-inputs -set klt_reset_0 1'b1"
        " -set-at 1 klt_clock_0 1'b0 -set-at 2 klt_clock_0 1'b1"
        " -set-any-undef-at 2 klt_states -show-ports equiv_reset" == lines[5]
    )
    assert "-seq 8" in lines[-1] and "-set klt_reset_0 1'b0" in lines[-1]


def test_the_window_ticks_the_clock_and_holds_the_reset():
    plan = ProofPlan(
        ["state"],
        {"rst": "1"},
        {"klt_reset_0": "1"},
        [],
        {},
        edges=2,
        clock_nets={"klt_clock_0": "0"},
    )

    assert equiv_fsm_sync.window(plan, 4) == (
        " -set-at 1 klt_clock_0 1'b1 -set-at 1 klt_reset_0 1'b1"
        " -set-at 2 klt_clock_0 1'b0 -set-at 2 klt_reset_0 1'b1"
        " -set-at 3 klt_clock_0 1'b1 -set-at 3 klt_reset_0 1'b1"
        " -set-at 4 klt_clock_0 1'b0 -set-at 4 klt_reset_0 1'b1"
    )
    assert equiv_fsm_sync.window(plan, 2, held=False) == (
        " -set-at 1 klt_clock_0 1'b1 -set-at 2 klt_clock_0 1'b0"
    )
    assert plan.start_step == 4


def test_the_first_candidate_that_drives_the_registers_at_the_fewest_edges_wins():
    plan = _planned([6, 10])
    queries = equiv_fsm_sync.search_queries(plan)
    assert queries[:2] == [
        (1, "klt_reset_0", "1", "in6"),
        (1, "klt_reset_0", "0", "in6"),
    ]
    assert queries[-1] == (equiv_fsm_sync.MAX_EDGES, "klt_reset_0", "0", "in6")

    status, settled, reason = equiv_fsm_sync.start(
        plan, [False, False, True] + [False] * (len(queries) - 3)
    )

    assert (status, reason) == ("ok", None)
    assert isinstance(settled, ProofPlan)
    assert settled.resets == {"in6": "1"} and settled.reset_nets == {"klt_reset_0": "1"}
    assert settled.edges == 2 and settled.start_step == 4 and settled.candidates == []


def test_a_search_that_finds_nothing_names_why():
    plan = _planned([6, 10])
    count = len(equiv_fsm_sync.search_queries(plan))

    status, settled, reason = equiv_fsm_sync.start(plan, [False] * count)
    assert (status, settled) == ("inconclusive", None)
    assert reason == equiv_fsm_sync._NO_START
    status, _, reason = equiv_fsm_sync.start(
        plan, [False, None] + [False] * (count - 2)
    )
    assert status == "inconclusive" and "no verdict" in reason
    status, _, reason = equiv_fsm_sync.start(plan, [True])
    assert status == "inconclusive" and "reported no verdict" in reason


def test_the_search_reads_a_timeout_as_no_verdict_and_a_failed_run_as_inconclusive():
    plan = _planned([6, 10])
    log = (
        "1. Executing SAT pass\nSAT solving finished - model found:\n"
        "2. Executing SAT pass\nInterrupted SAT solver: TIMEOUT!\n"
    )
    assert equiv_fsm_sync._forced(log) == [False, None]

    def failing(*args) -> tuple[str, str]:
        return "", "did not complete within 60s"

    status, settled, reason = equiv_fsm_sync.run_search(
        None, "/tmp/x", "design.json", plan, None, failing
    )

    assert (status, settled) == ("inconclusive", None)
    assert reason == "the search did not complete within 60s"

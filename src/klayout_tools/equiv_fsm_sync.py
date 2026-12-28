"""The synchronous reset a map-based ``"yosys-sequential"`` proof starts from
(issue #10270).

A synchronous reset is a term of the next-state logic, so nothing in the
paired design names it. :func:`plan` lists what it can be -- every primary
input that reaches the mapped gold registers within :data:`MAX_EDGES`
flip-flops -- and the search asks the solver which one is: with every clock
ticking and that input held, does any initial state leave a mapped register
undefined after each number of edges? ``clk2fflogic`` only clocks a toggling
input, so the window holds each clock inactive on odd steps and active on
even ones, and an edge lands on every second step.

The first input that leaves no start undefined, at the fewest edges, is the
reset :func:`start` settles the plan on. Whatever input passes is sound to
hold: the induction covers every later input from the state it drives both
designs to, a reset of the design's own included. The query is about the
gold registers under every resolution of the initial ``x``, with the other
inputs free, so it passes neither on ``x === x`` nor on one favourable
assignment to an ordinary input. :mod:`klayout_tools.equiv_fsm_reset` runs
the script, and a proof that repeats the query beside its own.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ._yosys_script import yosys_path_token
from .equiv_fsm_design import (
    MODULE,
    STATES,
    NoPlan,
    ProofPlan,
    _drivers,
    _inputs,
    _int_bits,
    _net_name,
    _netname,
    _port_bits,
)
from .equiv_yosys import _SAT_MODEL_RE, _SAT_NO_MODEL_RE, _SAT_PASS_RE

if TYPE_CHECKING:
    from .equiv_transition_budget import Budget

#: The search's Yosys script and log, ``<stem>.ys`` and ``<stem>.log``, beside
#: the reset check's own.
SEARCH = "equiv_seq_reset_search"

#: The most clock edges a synchronous reset may need to reach the mapped
#: registers: one for a reset the next-state logic reads directly, more
#: through a reset register on its way.
MAX_EDGES = 4

#: Flip-flops with a clock port (``$dff``, ``$dffe``, ``$sdff``, ...).
_CLOCKED = ("$dff", "$dffe", "$sdff", "$sdffe", "$sdffce")

#: The gate-level flip-flops a netlist's liberty cells leave after
#: ``flatten`` (``$_DFF_P_``, ``$_DFFE_PP_``, ...): after ``$_DFF`` comes
#: the clock's polarity, unlike the asynchronous-reset types.
_GATE_CLOCKED_RE = re.compile(r"^\$_DFFE?_(P|N)(?:P|N)?_$")

#: The level a clock is held to between its edges.
_IDLE = {"1": "0", "0": "1"}

#: Why no primary input is left to try, or none of them drove the registers.
_NO_START = (
    "no corresponding start can be established: no flip-flop has an "
    "asynchronous reset and no re-encoded register declares an initial value, "
    "and no primary input held active drives every mapped gold register to a "
    f"defined value within {MAX_EDGES} clock edges from every initial state (a "
    "synchronous reset that depends on another input, that is not a primary "
    "input, or that reaches the state machine later than that)"
)


def _clocks(module: dict) -> dict[int, str] | str:
    """``{bit id of a flip-flop clock net: its active edge level}``, or the
    reason the clocks of the pair cannot be read."""

    clocks: dict[int, str] = {}
    for cell in module["cells"].values():
        kind = cell["type"]
        if kind in _CLOCKED:
            port, level = "CLK", cell["parameters"]["CLK_POLARITY"][-1]
        else:
            match = _GATE_CLOCKED_RE.match(kind)
            if match is None:
                continue
            port, level = "C", "1" if match.group(1) == "P" else "0"
        bits = cell["connections"].get(port, [])
        if len(bits) == 1 and isinstance(bits[0], int):
            if clocks.setdefault(bits[0], level) != level:
                return "two flip-flops clock one net on opposite edges"
    return clocks


def _is_register(cell: dict) -> bool:
    return "D" in cell["connections"] and "Q" in cell["connections"]


def _next_state(module: dict, bits: list[int]) -> list[int]:
    """The ``D`` input bits of the flip-flops that drive register ``bits``."""

    drivers = _drivers(module)
    cells = [module["cells"][drivers[bit]] for bit in bits if bit in drivers]
    return [
        bit
        for cell in cells
        if _is_register(cell)
        for bit in _int_bits(cell["connections"]["D"])
    ]


def _ancestors(module: dict, roots: list[int], levels: int) -> set[int]:
    """The primary input bits that reach ``roots`` through combinational
    logic and at most ``levels`` flip-flops on the way."""

    drivers, inputs = _drivers(module), _inputs(module)
    found: set[int] = set()
    frontier = list(roots)
    for _ in range(levels + 1):
        pending, seen = list(frontier), set()
        frontier = []
        while pending:
            bit = pending.pop()
            if bit in seen:
                continue
            seen.add(bit)
            if bit in inputs:
                found.add(bit)
                continue
            name = drivers.get(bit)
            if name is None:
                continue
            cell = module["cells"][name]
            through = frontier if _is_register(cell) else pending
            through.extend(_port_bits(cell, "input"))
    return found


def plan(document: dict, plan: ProofPlan) -> ProofPlan | NoPlan:
    """Complete ``plan``, whose start is a synchronous reset: every clock of
    the pair and each candidate reset input, aliased in ``document``; or why
    there is nothing to try."""

    module = document["modules"][MODULE]
    clocks = _clocks(module)
    if isinstance(clocks, str):
        return "inconclusive", clocks
    inputs = _inputs(module)
    ticking = [bit for bit in inputs if bit in clocks]
    roots = [
        bit
        for signal in plan.signals
        for bit in _next_state(
            module, _int_bits(module["netnames"][f"{signal}_gold"]["bits"])
        )
    ]
    reach = _ancestors(module, roots, MAX_EDGES)
    held = [bit for bit in inputs if bit in reach and bit not in clocks]
    if not held:
        return "inconclusive", _NO_START
    for index, bit in enumerate(ticking):
        module["netnames"][f"klt_clock_{index}"] = _netname([bit])
    for index, bit in enumerate(held):
        module["netnames"][f"klt_reset_{index}"] = _netname([bit])
    return replace(
        plan,
        clock_nets={f"klt_clock_{i}": clocks[bit] for i, bit in enumerate(ticking)},
        candidates=[
            (f"klt_reset_{index}", level, _net_name(module, bit))
            for index, bit in enumerate(held)
            for level in ("1", "0")
        ],
    )


def search_queries(plan: ProofPlan) -> list[tuple[int, str, str, str]]:
    """``(clock edges, alias, active level, input)`` of every query the
    search runs, fewest edges first."""

    return [
        (edges, alias, level, name)
        for edges in range(1, MAX_EDGES + 1)
        for alias, level, name in plan.candidates
    ]


def window(plan: ProofPlan, steps: int, held: bool = True) -> str:
    """The ``-set-at`` options that tick every clock of the pair through
    ``steps`` steps -- inactive on odd ones, active on even ones -- holding
    the plan's reset input meanwhile when ``held``."""

    options = ""
    for step in range(1, steps + 1):
        for alias, level in plan.clock_nets.items():
            tick = level if step % 2 == 0 else _IDLE[level]
            options += f" -set-at {step} {alias} 1'b{tick}"
        if held:
            options += "".join(
                f" -set-at {step} {alias} 1'b{level}"
                for alias, level in plan.reset_nets.items()
            )
    return options


def search_lines(json_path: str, plan: ProofPlan) -> list[str]:
    """The search: one ``sat`` model query per candidate and number of edges,
    asking for a start the hold leaves undefined."""

    lines = [f"read_json {yosys_path_token(json_path)}", "clk2fflogic"]
    for edges, alias, level, _ in search_queries(plan):
        lines.append(
            f"sat -seq {2 * edges} -set-init-undef -enable_undef -set-def-inputs"
            f" -set {alias} 1'b{level}{window(plan, 2 * edges, held=False)}"
            f" -set-any-undef-at {2 * edges} {STATES} -show-ports {MODULE}"
        )
    return lines


def start(
    plan: ProofPlan, forced: list[bool | None]
) -> tuple[str, ProofPlan | None, str | None]:
    """``(status, plan, reason)`` of the search, given whether each of
    :func:`search_queries`' queries found no start undefined (``True``), a
    model (``False``) or no verdict (``None``): the plan settled on the
    first candidate that did, at the fewest edges; or why none did."""

    queries = search_queries(plan)
    if len(forced) != len(queries):
        return "inconclusive", None, "the search reported no verdict"
    for (edges, alias, level, name), yes in zip(queries, forced, strict=True):
        if yes:
            return (
                "ok",
                replace(
                    plan,
                    resets={name: level},
                    reset_nets={alias: level},
                    edges=edges,
                    candidates=[],
                ),
                None,
            )
    if None in forced:
        return (
            "inconclusive",
            None,
            "the solver gave no verdict on every primary input tried as a "
            "synchronous reset",
        )
    return "inconclusive", None, _NO_START


def _forced(stdout: str) -> list[bool | None]:
    """Whether each ``sat`` query of the search found no start undefined, a
    model, or no verdict."""

    verdicts: list[bool | None] = []
    for section in _SAT_PASS_RE.split(stdout)[1:]:
        if _SAT_NO_MODEL_RE.search(section):
            verdicts.append(True)
        elif _SAT_MODEL_RE.search(section):
            verdicts.append(False)
        else:
            verdicts.append(None)
    return verdicts


def run_search(
    report_ctx: Any,
    output_dir: str,
    json_path: str,
    plan: ProofPlan,
    budget: Budget,
    run: Callable[..., tuple[str, str | None]],
) -> tuple[str, ProofPlan | None, str | None]:
    """Run the search for ``plan``'s synchronous reset over the export at
    ``json_path``: ``(status, plan, reason)``. ``run`` is the reset check's
    own budgeted Yosys run, given the output directory, the script's stem,
    its lines, the budget and the stage's name."""

    stdout, failure = run(
        report_ctx, output_dir, SEARCH, search_lines(json_path, plan), budget, "search"
    )
    if failure is not None:
        return "inconclusive", None, f"the search {failure}"
    return start(plan, _forced(stdout))

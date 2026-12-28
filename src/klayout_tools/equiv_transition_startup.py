"""The two conditions a register join rests on beside the duplicate proof:
its state is represented from startup, and stays two-valued afterwards.

The duplicate proof establishes equal inputs under the proposed sharing.
If every member starts at the same defined bit, equal inputs preserve that
equality at every event. Otherwise the members may start independently.
One shared bit can still represent them if at most one Q is read: choose
that member's initial value. Substituting it for unread Qs changes neither
a primary output nor any cell input, including clock and enable inputs.
This sufficient condition needs no assumption about which clocks run.

The proofs take every state bit to be 0 or 1. Startup gives that, but a
register can load ``x`` on a later edge, a state induction over defined
states never visits. :func:`require_defined` closes the domain: no flip-flop
input is ``x`` for any defined state and input. Bit lowering picks 0 or 1
for an asynchronous reset to ``x``, hiding it from that assertion, so
:func:`reset_problem` reads the reset values before it.
"""

from __future__ import annotations

from typing import Any

from .equiv_transition_map import _init_index
from .equiv_transition_miter import (
    _EQX_PARAMETERS,
    MODULE,
    Comparison,
    Plan,
    StateBit,
    _assert_equal,
    _max_bit,
    _name_unused,
)

#: Label prefix of the assertions :func:`require_defined` adds.
_DEFINED = "defined."


def _read_bits(module: dict[str, Any]) -> set[int]:
    """Bits exposed at an output or consumed by a cell (including controls)."""
    bits = {
        bit
        for port in module["ports"].values()
        if port["direction"] == "output"
        for bit in port["bits"]
        if isinstance(bit, int)
    }
    for cell in module["cells"].values():
        for port, connected in cell["connections"].items():
            if cell.get("port_directions", {}).get(port) != "output":
                bits.update(bit for bit in connected if isinstance(bit, int))
    return bits


def _side_problem(module: dict[str, Any], joined: list[StateBit]) -> str | None:
    # plan() already checked that every member has the same init attributes.
    init = _init_index(module)
    unconstrained = [bit for bit in joined if init.get(bit.q) not in ({"0"}, {"1"})]
    if unconstrained:
        read = _read_bits(module)
        for state_bit in unconstrained:
            used = [member.label for member in state_bit.members if member.q in read]
            if len(used) > 1:
                return (
                    f"registers {', '.join(used)} can start independently and "
                    "more than one feeds a primary output or cell input"
                )
    return None


def startup_problem(plan: Plan) -> str | None:
    """Why a joined group's initial state cannot be represented by one bit."""
    for side, module, joined in (
        ("gold", plan.gold, [bit for bit, _, _ in plan.pairs if len(bit.members) > 1]),
        ("gate", plan.gate, [bit for _, bit, _ in plan.pairs if len(bit.members) > 1]),
    ):
        if joined:
            reason = _side_problem(module, joined)
            if reason:
                return f"ambiguous register map: {side} {reason}"
    return None


def unmapped_path(json_path: str) -> str:
    """Where the stored analysis exports its cells before ``simplemap``."""
    return json_path.removesuffix(".json") + "_unmapped.json"


def reset_problem(document: dict[str, Any]) -> str | None:
    """Why an asynchronous reset rules out the defined-state assumption."""
    sides = [
        side
        for side, module in document.get("modules", {}).items()
        if any(
            set("xz") & set(cell.get("parameters", {}).get("ARST_VALUE", ""))
            for cell in module["cells"].values()
        )
    ]
    if not sides:
        return None
    return f"an asynchronous reset loads an undefined value ({', '.join(sides)})"


def require_defined(circuit: dict[str, Any], comparisons: list[Comparison]) -> None:
    """Assert, in the comparison circuit, that each register pair's inputs are
    never ``x``, appending to ``comparisons``. Gold's representative stands for
    all: the circuit asserts gate's inputs equal to it, and a duplicate proof
    each member's. ``x ^ x`` is ``x``, so ``(b ^ b) === 0`` holds exactly for a
    defined ``b``."""
    module = circuit[MODULE]
    cells, netnames = module["cells"], module["netnames"]
    output = _max_bit(module) + 1
    for comparison in [c for c in comparisons if c.label.startswith("reg.")]:
        label = _DEFINED + comparison.label.removeprefix("reg.")
        cells[f"klt_xor.{label}"] = {
            "hide_name": 0,
            "type": "$xor",
            "parameters": _EQX_PARAMETERS,
            "port_directions": {"A": "input", "B": "input", "Y": "output"},
            "connections": {
                "A": [comparison.left],
                "B": [comparison.left],
                "Y": [output],
            },
        }
        comparisons.append(
            _assert_equal(cells, netnames, label, [output], ["0"], output + 1)
        )
        output += 2
    _name_unused(cells, netnames)


def undefined_reason(violations: list[str] | None) -> str | None:
    """Why a found model that loads ``x`` into a register proves nothing."""
    loads = [v.removeprefix(_DEFINED) for v in violations or [] if v[:8] == _DEFINED]
    if not loads:
        return None
    return (
        f"flip-flop inputs can be undefined ({', '.join(loads)}), so the "
        "register join's defined-state assumption does not hold"
    )

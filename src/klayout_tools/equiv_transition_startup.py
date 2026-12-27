"""Check that joining duplicate flip-flops preserves traces from startup.

The duplicate proof establishes equal inputs under the proposed sharing.
If every member starts at the same defined bit, equal inputs preserve that
equality at every event. Otherwise the members may start independently.
One shared bit can still represent them if at most one Q is read: choose
that member's initial value. Substituting it for unread Qs changes neither
a primary output nor any cell input, including clock and enable inputs.
This sufficient condition needs no assumption about which clocks run.
"""

from __future__ import annotations

from typing import Any

from .equiv_transition_map import _init_index
from .equiv_transition_miter import Plan, StateBit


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

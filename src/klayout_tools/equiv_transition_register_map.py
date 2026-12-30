"""``request.register_map`` of the ``"yosys-sequential"`` engine: a register
correspondence the request states, for flip-flops no stable name pairs
(issue #12115).

A flat standard-cell mapping can leave no stable RTL name on a state net, so
the register-transition check has nothing to pair by. The request then says
which is which, as ``{gate flip-flop: gold flip-flop}`` -- ``port_map``'s
direction. Each name in an entry is one of its side's flip-flops in the
analysis export, given as

- a net on the flip-flop's Q: ``name[index]``, ``index`` counted from the
  least significant end (as ``transition_check.mapping[].names`` spells it),
  or ``name`` alone for a one-bit net; or
- the hierarchical instance name of its cell (``_34_``, ``u_core._34_``),
  when that instance holds exactly one flip-flop.

A listed gate flip-flop is paired as its entries say and no longer by its own
names; every other one is still paired by name, or failing that by simulation
(issue #12065). An entry is a hint like a name
is: the map must still be total, each pair the same flip-flop type, ports and
``init``, and the SAT proof must still succeed, so a wrong entry proves
nothing. As for a name, two flip-flop types that differ in reset value alone
are one bit stored inverted, with complementary ``init`` (issue #12065), so an
entry can state such a pair. Inverted storage without a reset value cannot be
stated.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any

from ._report_verify import get_path
from .equiv_errors import EquivError
from .equiv_transition_miter import Register, StateBit

REGISTER_MAP_FIELD = "register_map"
REGISTER_MAP_ENGINE = "yosys-sequential"

#: The cell name ``flatten`` gives a cell of an instance, separator ``.`` or
#: ``/``: ``$flatten\u_a.\_34_.$auto$...``.
_FLATTENED_CELL_RE = re.compile(r"^\$flatten\\(.+?)[./]\$auto\$")

#: Most flip-flops of one side, or bad entries, a reason spells out.
_LISTED = 32
_SUGGESTED = 4

_SIDES = ("gold", "gate")


def resolve_register_map(
    request_doc: dict[str, Any], engine: str
) -> dict[str, str] | None:
    """``request.register_map``, or ``None`` when it is omitted, empty or,
    like ``transition_first``, ignored: the ``"yosys"`` engine has no
    register to map."""

    value = request_doc.get(REGISTER_MAP_FIELD)
    if value is None or engine != REGISTER_MAP_ENGINE:
        return None
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and k and v for k, v in value.items()
    ):
        raise EquivError(
            f"request.{REGISTER_MAP_FIELD} must be a JSON object of "
            "{gate_flip_flop: gold_flip_flop} string pairs"
        )
    return dict(value) or None


def with_register_map_echo(
    report: dict[str, Any], register_map: dict[str, str] | None
) -> dict[str, Any]:
    """``report`` with the request's map echoed after ``port_map``, or
    ``report`` itself when the request gave none."""

    if register_map is None:
        return report
    items = list(report.items())
    at = [key for key, _ in items].index("port_map") + 1
    items.insert(at, (REGISTER_MAP_FIELD, register_map))
    return dict(items)


def register_map_checks(
    committed: dict[str, Any], request_doc: dict[str, Any]
) -> list[dict[str, Any]]:
    """The cheap-mode ``--check`` entry for ``request.register_map``, a
    request value no content hash covers: none when neither the report nor
    the request has one."""

    requested = resolve_register_map(request_doc, request_doc.get("engine", "yosys"))
    recorded = get_path(committed, (REGISTER_MAP_FIELD,))
    if recorded is None and requested is None:
        return []
    return [
        {
            "field": REGISTER_MAP_FIELD,
            "expected": recorded,
            "actual": requested,
            "match": recorded == requested,
        }
    ]


def _instance(cell: str) -> str | None:
    """The hierarchical instance name a flattened cell came from, if any."""

    match = _FLATTENED_CELL_RE.match(cell)
    if match is None:
        return None
    path = match.group(1).replace("$flatten\\", "")
    return path.replace(".\\", ".").replace("/\\", "/")


def _instance_named_only(register: Register) -> bool:
    """Whether every name of a cell instance's flip-flop is one of its own
    pins (``count_reg_0_.IQ``): it has a name, but none from the RTL."""

    instance = _instance(register.cell)
    return instance is not None and all(
        name.startswith((f"{instance}.", f"{instance}/")) for name, _ in register.keys
    )


def _net_names(module: dict[str, Any], wanted: set[int]) -> dict[int, list[str]]:
    """``{bit id: [spellings]}`` of every public net on a ``wanted`` bit."""

    names: dict[int, list[str]] = {}
    for name, info in module["netnames"].items():
        if info.get("hide_name") or name.startswith("$"):
            continue
        for index, bit in enumerate(info["bits"]):
            if bit in wanted:
                spelled = names.setdefault(bit, [])
                spelled.append(f"{name}[{index}]")
                if len(info["bits"]) == 1:
                    spelled.append(name)
    return names


class _Side:
    """One module's flip-flops under every name a request can give them.
    ``shown`` prefers the gate's cell instance -- a netlist's own handle --
    and gold's stable name, as RTL declares it."""

    def __init__(
        self, side: str, module: dict[str, Any], registers: list[Register]
    ) -> None:
        self.side = side
        by_instance = side == "gate"
        nets = _net_names(module, {register.q for register in registers})
        self.table: dict[str, list[str]] = {}
        spellings: dict[str, list[str]] = {}
        for register in registers:
            stable = [f"{name}[{index}]" for name, index in sorted(register.keys)]
            instance = _instance(register.cell)
            own = [instance] if instance else []
            names = own + stable if by_instance else stable + own
            names += sorted(nets.get(register.q, []))
            spellings[register.cell] = list(dict.fromkeys(names))
            for name in spellings[register.cell]:
                self.table.setdefault(name, []).append(register.cell)
        #: ``{cell: the first of its names no other flip-flop has}``
        self.shown = {
            cell: next(
                (name for name in names if len(self.table[name]) == 1),
                "(unnamed flip-flop)",
            )
            for cell, names in spellings.items()
        }

    def problem(self, name: str) -> str:
        """Why ``name`` does not pick out one flip-flop of this side."""

        found = self.table.get(name, [])
        if found:
            return (
                f"{self.side} {name!r} names {len(found)} flip-flops; name one by a "
                "net on its Q"
            )
        longer = (f"{name}.", f"{name}/", f"{name}[")
        near = sorted(
            known
            for known, cells in self.table.items()
            if len(cells) == 1 and known.startswith(longer)
        )[:_SUGGESTED]
        hint = f" (did you mean {', '.join(map(repr, near))}?)" if near else ""
        return f"{self.side} {name!r} names no flip-flop{hint}"


def _listed(items: list[Any], spell: Callable[[Any], str] = str) -> str:
    """The first :data:`_LISTED` of ``items``, only those spelled out."""

    more = len(items) - _LISTED
    shown = ", ".join(map(spell, items[:_LISTED]))
    return shown + (f" and {more} more" if more > 0 else "")


@dataclass(frozen=True)
class RegisterNames:
    """What a request calls each side's flip-flops, and the pairs it states:
    ``stated`` is ``{gate cell: [gold cells]}``. The names cost a pass over
    each module, so they are only read once a map or a refusal needs them."""

    modules: tuple[dict[str, Any], dict[str, Any]]
    registers: tuple[list[Register], list[Register]]
    stated: dict[str, list[str]] = field(default_factory=dict)

    @cached_property
    def sides(self) -> tuple[_Side, _Side]:
        gold, gate = map(_Side, _SIDES, self.modules, self.registers)
        return gold, gate

    @property
    def shown(self) -> dict[str, dict[str, str]]:
        """``{side: {cell: the name to show it by}}``."""

        return {side.side: side.shown for side in self.sides}

    @property
    def shared_by(self) -> str:
        """What two registers of one ambiguous group share."""

        return "a stable name" + (
            " or a request.register_map target" if self.stated else ""
        )

    def paired(
        self, gold: list[Register], gate: list[Register]
    ) -> tuple[list[Register], list[Register]]:
        """``gold`` and ``gate`` keyed as the stated pairs say: a listed gate
        flip-flop takes the keys of its gold flip-flops in place of its own
        (and is marked ``stated_as`` itself), and a listed gold flip-flop with
        no stable name gets one."""

        if not self.stated:
            return gold, gate
        listed = {cell for cells in self.stated.values() for cell in cells}
        gold = [
            replace(r, keys=frozenset({(self.shown["gold"][r.cell], 0)}))
            if r.cell in listed and not r.keys
            else r
            for r in gold
        ]
        keys = {r.cell: r.keys for r in gold}
        gate = [
            replace(
                r,
                keys=frozenset().union(*(keys[c] for c in self.stated[r.cell])),
                stated_as=self.shown["gate"][r.cell],
            )
            if r.cell in self.stated
            else r
            for r in gate
        ]
        return gold, gate

    def incomplete(
        self,
        gold: list[Register],
        gate: list[Register],
        pairs: list[tuple[StateBit, StateBit, str]],
        hint: str,
    ) -> str:
        """Why the map is not total. With a flip-flop that has no name from
        the RTL, or a stated pair, it also lists what is left to pair, under
        names ``request.register_map`` accepts."""

        paired = [
            {member.cell for bit, _, _ in pairs for member in bit.members},
            {member.cell for _, bit, _ in pairs for member in bit.members},
        ]
        nameless = sum(1 for register in gold + gate if not register.keys)
        by = " or request.register_map" if self.stated else ""
        reason = (
            f"incomplete register map: {len(paired[0])} of {len(gold)} gold and "
            f"{len(gate)} gate registers are paired by a shared stable RTL "
            f"name{by} ({nameless} carry no stable name at all){hint}"
        )
        left = [
            [register for register in registers if register.cell not in done]
            for registers, done in zip((gold, gate), paired, strict=True)
        ]
        if not (nameless or self.stated or any(map(_instance_named_only, left[1]))):
            return reason
        for side, registers in zip(_SIDES, left, strict=True):
            names = sorted(self.shown[side][r.cell] for r in registers)
            if names:
                reason += f"; unpaired {side}: {_listed(names)}"
        return f"{reason}; pair them in request.register_map as {{gate: gold}}"


def identify(
    register_map: dict[str, str] | None,
    modules: tuple[dict[str, Any], dict[str, Any]],
    registers: tuple[list[Register], list[Register]],
) -> tuple[RegisterNames, str | None]:
    """The names of the ``(gold, gate)`` flip-flops with ``register_map``
    resolved against them, or why an entry of it cannot be."""

    names = RegisterNames(modules, registers)
    misfits: list[tuple[_Side, str]] = []
    for gate_name, gold_name in (register_map or {}).items():
        gold, gate = names.sides
        theirs, ours = gate.table.get(gate_name, []), gold.table.get(gold_name, [])
        if len(theirs) == 1 and len(ours) == 1:
            names.stated.setdefault(theirs[0], []).extend(ours)
            continue
        if len(theirs) != 1:
            misfits.append((gate, gate_name))
        if len(ours) != 1:
            misfits.append((gold, gold_name))
    if not misfits:
        return names, None
    said = _listed(misfits, lambda misfit: misfit[0].problem(misfit[1]))
    return names, (
        f"request.register_map does not fit the design: {said}; a flip-flop is "
        "named by its cell instance or by a net on its Q"
    )

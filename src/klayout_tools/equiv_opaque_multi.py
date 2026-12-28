"""Several named instances in one ``klt equiv`` opaque cut (issue #11639).

A string ``request.opaque_cut`` cuts one instance (issue #10869). A list cuts
every instance it names, of one declared module or of several: each gets the
single cut's validation and the prepared design exposes all of them. What a
per-instance check cannot see is a path between two cut macros, so the pins
they share are checked across the selection: an output of one cut macro may
reach another cut macro's input only by a direct wire that both sides draw
from the same source bit -- the rule a macro's own feedback follows.
"""

from __future__ import annotations

import re
from typing import Any

from .equiv_errors import EquivError
from .equiv_opaque_interface import Interface, _blackbox_ports, _load_modules
from .equiv_opaque_parameters import CUT_FIELD
from .equiv_opaque_pins import _downstream, _resolved, _transparent, _wire_sources

#: An ``opaque_cut`` element, matched with :meth:`fullmatch`: a *flattened*
#: instance name -- simple Verilog identifiers joined by ``.`` or ``/``, the
#: two ``flatten_separator`` values (``u_sram``, ``u_a/u_sram``) -- so the
#: value can carry neither a selection wildcard nor a command separator into
#: the ``expose -evert c:<name>`` line it is written to.
INSTANCE_NAME_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_$]*(?:[./][A-Za-z_][A-Za-z0-9_$]*)*$"
)

#: The two shapes ``request.opaque_cut`` takes, which is also the shape of
#: its report echo (:func:`cut_echo`).
STRING = "string"
LIST = "list"

#: The list-shaped echo's field: one ``{instance, module, ports}`` entry per
#: selected instance, in name order.
INSTANCES_FIELD = "instances"

SELECTION_MESSAGE = (
    f"{CUT_FIELD} must be the flattened instance name of one declared "
    "blackbox instance -- simple Verilog identifiers joined by '.' or '/' "
    '(for example "u_sram" or "u_a.u_sram") -- or a non-empty list of such '
    'names cutting each one (["u_mem_a", "u_mem_b"])'
)

#: ``{(instance, input, bit): (source instance, output, bit)}`` of the wires
#: from a selected macro's output bit to a selected macro's input bit.
Wires = dict[tuple[str, str, int], tuple[str, str, int]]


def normalize_selection(value: Any) -> tuple[str, list[str]]:
    """``(shape, names)`` of ``request.opaque_cut``: ``("string", [name])``
    keeps the single cut's meaning and report; ``("list", [...])`` is a
    non-empty list of distinct names in name order, so the proof and the
    report do not depend on how the request ordered it. Any other value is a
    request error raised before any proof is built."""
    if isinstance(value, str):
        _check_name(value)
        return STRING, [value]
    if not isinstance(value, list):
        raise EquivError(SELECTION_MESSAGE)
    for name in value:
        _check_name(name)
    if not value:
        raise EquivError(
            f"{CUT_FIELD} must name at least one instance: an empty list cuts "
            "nothing, so the proof would stop at every macro"
        )
    repeated = sorted({name for name in value if value.count(name) > 1})
    if repeated:
        raise EquivError(
            f"{CUT_FIELD} names '{repeated[0]}' more than once; name each instance once"
        )
    return LIST, sorted(value)


def _check_name(name: Any) -> None:
    if not isinstance(name, str) or not INSTANCE_NAME_RE.fullmatch(name):
        raise EquivError(SELECTION_MESSAGE)


def cut_echo(
    shape: str,
    names: list[str],
    gold: dict[str, Interface],
    ports: dict[str, dict[str, tuple[str, int]]],
) -> dict[str, Any]:
    """The report echo of a validated selection: the one cut's ``{instance,
    module, ports}`` for a string request (unchanged from issue #10869), or
    ``{instances: [...]}`` in name order for a list. Each entry names the
    module **both** sides instantiate and the ``ports`` both elaborate, at the
    instance's parameter values; either shape rests on the same-macro
    assumption."""
    cuts = [
        {
            "instance": name,
            "module": gold[name].module,
            "ports": {
                port: {"direction": direction, "width": width}
                for port, (direction, width) in sorted(ports[name].items())
            },
        }
        for name in names
    ]
    if shape == STRING:
        return {**cuts[0], "assumes_same_macro": True}
    return {INSTANCES_FIELD: cuts, "assumes_same_macro": True}


def selection_key(echo: Any) -> Any:
    """What the ``--resume`` fingerprint and ``--check`` compare for a cut
    echo: the instance name, or the list's names in name order whatever order
    the report spells them in; ``None`` for a report that carries no
    selection."""
    if not isinstance(echo, dict):
        return None
    if "instance" in echo:
        return echo["instance"]
    entries = echo.get(INSTANCES_FIELD)
    if not isinstance(entries, list):
        return None
    return sorted(
        (
            entry.get("instance") if isinstance(entry, dict) else None
            for entry in entries
        ),
        key=str,
    )


def request_key(value: Any) -> Any:
    """A request's ``opaque_cut`` as :func:`selection_key` spells the echo it
    would produce. A value no run would accept is compared as given, so it
    can only mismatch."""
    if isinstance(value, list) and all(isinstance(name, str) for name in value):
        return sorted(value)
    return value


def check_selection(
    json_path: str, top: str, interfaces: dict[str, Interface], label: str
) -> Wires:
    """The cross-instance wires of one elaborated side
    (:func:`check_cross_wires`), over the ``interfaces`` each selected
    instance read to -- so the top and its cells are known to be there."""
    modules = _load_modules(json_path, label)
    opaque = frozenset(n for n in modules if _blackbox_ports(modules, n) is not None)
    return check_cross_wires(
        modules[top],
        {name: iface.ports for name, iface in interfaces.items()},
        opaque,
        label,
    )


def check_cross_wires(
    top_module: dict[str, Any],
    ports: dict[str, dict[str, tuple[str, int]]],
    opaque: frozenset[str],
    label: str,
) -> Wires:
    """The direct wires from a selected macro's output bit to a selected
    macro's input bit, and a refusal of every other path between them.

    ``ports`` maps each selected instance to its ``{port: (direction,
    width)}``. The released-value refusal of a single cut
    (:func:`klayout_tools.equiv_opaque_pins.check_released`) follows one
    instance's outputs, so it stops at another macro's pins. Run once for
    each name it would miss an output of ``u_mem_a`` that reaches an input of
    ``u_mem_b``: the real ``u_mem_b`` may observe a released or unknown value
    there and act on it, which the two-state proof cannot compare, since it
    shares each macro's outputs instead of computing them. A direct wire
    preserves the value, so it is recorded here and matched between the
    sides (:func:`match_wires`); a path through logic or registers is refused
    as a macro's own feedback through logic is.
    """
    cells = top_module["cells"]
    roots = _wire_sources(list(cells.values()))
    resolved = {name: _resolved(cell, roots) for name, cell in cells.items()}
    sources = {
        bit: (instance, name, index)
        for instance, shapes in sorted(ports.items())
        for name, (direction, _) in sorted(shapes.items())
        if direction == "output"
        for index, bit in enumerate(resolved[instance].get(name, ()))
    }
    released = _downstream(_transparent(cells, roots, opaque), set(sources))
    wires: Wires = {}
    for instance, shapes in sorted(ports.items()):
        for name, (direction, _) in sorted(shapes.items()):
            if direction != "input":
                continue
            for index, bit in enumerate(resolved[instance].get(name, ())):
                source = sources.get(bit)
                if source is not None and source[0] == instance:
                    continue  # The instance's own feedback: check_released's.
                if source is not None:
                    wires[instance, name, index] = source
                elif bit in released:
                    raise EquivError(
                        f"{CUT_FIELD} '{instance}': on {label}, an output of a "
                        f"cut macro reaches input '{name}' bit {index} through "
                        "logic or a register. The macro may observe a released "
                        "('z') or unknown value there, which the two-state proof "
                        "cannot compare. Wire macro to macro directly, or remove "
                        "the cut"
                    )
    return wires


def match_wires(gold: Wires, gate: Wires) -> None:
    """A macro-to-macro wire must join the same output bit on both sides."""
    for key in sorted(gold.keys() | gate.keys()):
        if gold.get(key) != gate.get(key):
            instance, name, index = key
            raise EquivError(
                f"{CUT_FIELD} '{instance}': input '{name}' bit {index} is wired "
                f"to {_wired(gold.get(key))} on gold but {_wired(gate.get(key))} "
                "on gate -- the macros must observe the same value on both "
                "sides. Wire it to the same macro output bit on both sides or "
                "remove the cut"
            )


def _wired(source: tuple[str, str, int] | None) -> str:
    if source is None:
        return "no cut macro output"
    instance, name, index = source
    return f"output '{name}' bit {index} of '{instance}'"

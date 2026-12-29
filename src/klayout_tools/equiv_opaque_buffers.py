"""Liberty buffers on the direct macro wiring of a ``klt equiv`` opaque cut
(issue #11734).

The cut accepts a wire from a macro output to a macro input, and a Liberty
cell whose ``function`` only passes its input through reads as one. That
two-state ``function`` does not say what the physical cell does with a
released (``z``) macro output. Post-layout netlists carry such buffers, so the
verdict stands and the report states the assumption.

A flattened side shows a Liberty buffer and an assignment as the same
``$_BUF_`` cell, so the planner tags the buffers inside the modules
``read_liberty`` built before ``flatten`` inlines them.
"""

from __future__ import annotations

from typing import Any

from .equiv_opaque_parameters import CUT_FIELD

#: The diagnostic ``code`` of the disclosure.
CODE = "opaque_cut_liberty_buffer_assumed_wire"

_MODULE_TAG = "klt_opaque_cut_liberty"
_BUFFER_TAG = "klt_opaque_cut_liberty_buffer"

#: Tags every buffer inside a tagged module. Run after ``insbuf`` has turned
#: the module's connections into cells and before ``flatten``.
TAG_BUFFERS_LINE = f"setattr -set {_BUFFER_TAG} 1 A:{_MODULE_TAG}/t:$_BUF_"

#: How the read that builds logic from Liberty ``function`` strings starts;
#: the ``-lib`` (blackbox) read builds no cells.
_LOGIC_READ = "read_liberty -ignore_miss_func "


def tag_liberty_reads(commands: list[str]) -> list[str]:
    """``commands`` with each Liberty logic read tagging its modules."""
    tagged = f"read_liberty -setattr {_MODULE_TAG} -ignore_miss_func "
    return [
        tagged + command.removeprefix(_LOGIC_READ)
        if command.startswith(_LOGIC_READ)
        else command
        for command in commands
    ]


def assumed_wires(
    top_module: dict[str, Any],
    ports: dict[str, dict[str, tuple[str, int]]],
    label: str,
) -> list[dict[str, str]]:
    """One diagnostic for each selected instance's input port that the side
    ``label`` wires to a selected macro's output through a Liberty buffer.

    ``ports`` maps each selected instance to its ``{port: (direction,
    width)}``. Only direct wiring -- buffers all the way back to the macro's
    own output or another cut macro's -- is reported: a buffer on any other
    path is just part of that logic.
    """
    cells = top_module["cells"]
    buffers = {
        output: (cell["connections"]["A"][0], _BUFFER_TAG in cell.get("attributes", {}))
        for cell in cells.values()
        if cell["type"] == "$_BUF_"
        for output in cell["connections"]["Y"]
    }
    outputs = {
        bit
        for instance, shapes in ports.items()
        for name, (direction, _) in shapes.items()
        if direction == "output"
        for bit in cells[instance]["connections"].get(name, ())
    }
    found = []
    for instance, shapes in sorted(ports.items()):
        for name, (direction, _) in sorted(shapes.items()):
            if direction != "input":
                continue
            bits = []
            for index, bit in enumerate(cells[instance]["connections"].get(name, ())):
                source, liberty = _trace(bit, buffers)
                if liberty and source in outputs:
                    bits.append(str(index))
            if bits:
                plural = "s" if len(bits) > 1 else ""
                found.append(
                    {
                        "severity": "warning",
                        "code": CODE,
                        "message": f"{CUT_FIELD} '{instance}': on {label}, the "
                        f"direct macro wiring to input '{name}' bit{plural} "
                        f"{', '.join(bits)} passes through a Liberty buffer "
                        "cell, which the cut assumed to be a plain wire. Its "
                        "two-state 'function' does not say what the physical "
                        "cell does with a released ('z') macro output, so the "
                        "verdict does not cover that",
                    }
                )
    return found


def _trace(bit: Any, buffers: dict[Any, tuple[Any, bool]]) -> tuple[Any, bool]:
    """Where ``bit``'s buffer chain starts, and whether a Liberty buffer is on
    it. A cycle of buffers ends at one of its own bits."""
    liberty = False
    seen: set[Any] = set()
    while bit in buffers and bit not in seen:
        seen.add(bit)
        bit, tagged = buffers[bit]
        liberty = liberty or tagged
    return bit, liberty


def recorded_assumptions(*sides: dict[str, Any]) -> list[dict[str, str]]:
    """What each side's cut plan assumed, for the report's ``diagnostics``.
    A side without a cut assumed nothing."""
    return [
        diagnostic
        for side in sides
        for diagnostic in getattr(side.get("opaque_cut"), "assumptions", ())
    ]

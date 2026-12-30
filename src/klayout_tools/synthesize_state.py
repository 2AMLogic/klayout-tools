"""Which registers survive ``synth``: ``request.synthesis.memory_nordff``
(issue #11130) and ``request.synthesis.preserve_state`` (issue #12093).

``preserve_state`` keeps every flip-flop and latch ``proc`` infers, at the
RTL's state encoding. ``synth -nofsm`` stops FSM recoding, but that is not
enough: ``opt_dff`` removes a flip-flop with a constant ``D``, a constant
clock, an always-active reset or a ``D`` fed from its own ``Q``, ignoring
``keep`` (measured on Yosys 0.67), and no ``synth`` flag turns that off. So
the flip-flops are hidden from it instead:

1. Right after ``proc``, each is split into single-bit cells (``simplemap``)
   and retyped to a declared blackbox with the same ports, which no
   optimisation pass looks into. Ahead of that, one ``opt_clean`` drops the
   latches nothing reads: ``proc`` infers one for each temporary or loop
   variable assigned in only some branches of an ``always @*`` block.
2. After the last ``opt`` pass, and before ``dfflibmap``, each gets its
   ``$_DFF_*``/``$_DLATCH_*`` type back.

``keep`` covers the two removals that remain: on the cell against
``opt_merge`` (duplicate registers), and on its ``Q`` wire against ``clean``
(unread registers), because ``dfflibmap`` drops the cell's attribute.

Not hidden, because they are not registers of the design although ``proc``
gives them a flip-flop: function and task arguments, locals and results
(``nosync``), variables declared in a ``for`` header (``$fordecl_block$``), and
the frontend's own temporaries, such as a memory write's address, data and
enable (internal ``$`` names; a variable of an unnamed block is internally
named too but can hold state, so it is hidden). Memory arrays are out of
scope: their flip-flops appear only at ``memory_map``, inside ``synth``.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any

#: The ``warnings`` category saying ``preserve_state`` met an inferred memory.
MEMORY_WARNING_CATEGORY = "preserve_state_memory"

#: The word-level flip-flop and latch cells ``proc`` creates.
_FLIP_FLOPS = "$ff $dff $adff $aldff $dffsr".split()
_LATCHES = "$dlatch $adlatch $dlatchsr".split()

#: Selects the wires whose flip-flops are not registers of the design: internal
#: names less unnamed-block variables, then ``for``-header and ``nosync`` ones.
_TEMPORARY_WIRES = (
    "w:$* w:$unnamed_block$* %d w:*$fordecl_block$* %u w:* a:nosync %i %u"
)

#: ``(family, one alphabet per name-suffix letter, input ports)`` of every
#: single-bit cell ``simplemap`` turns those into (``$_DFF_PP0_`` and so on).
_GATE_FAMILIES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("FF", (), "D"),
    ("DFF", ("NP",), "C D"),
    ("DFF", ("NP", "NP", "01"), "C D R"),
    ("ALDFF", ("NP", "NP"), "C D L AD"),
    ("DFFSR", ("NP", "NP", "NP"), "C D S R"),
    ("DLATCH", ("NP",), "E D"),
    ("DLATCH", ("NP", "NP", "01"), "E D R"),
    ("DLATCHSR", ("NP", "NP", "NP"), "E D S R"),
)


def _gate_cells() -> list[list[tuple[str, str, str]]]:
    """Per family, ``(yosys type, placeholder type, input ports)`` rows."""
    families = []
    for family, alphabets, inputs in _GATE_FAMILIES:
        names = [
            "_".join(filter(None, (family, "".join(letters))))
            for letters in itertools.product(*alphabets)
        ]
        families.append(
            [(f"$_{name}_", f"__klt_state_{name}", inputs) for name in names]
        )
    return families


def _keep_registers(cells: list[str]) -> list[str]:
    """Save the registers among ``cells`` as ``klt_state``, and ``keep`` them."""
    types = " ".join(f"t:{cell}" for cell in cells)
    return [
        f"select -set klt_temporary {_TEMPORARY_WIRES}",
        f"select -set klt_state {types}",
        "select -set klt_state @klt_state @klt_temporary %ci1:+[Q] %d",
        "setattr -set keep 1 @klt_state",
        "setattr -set keep 1 @klt_state %co1:+[Q] w:* %i",
    ]


def _hide_script() -> list[str]:
    families = _gate_cells()
    lines = [
        # Cells the RTL instantiates from a library or a macro.
        "setattr -set keep 1 =A:blackbox %C",
        # Flip-flops are all kept first, then latches only if something reads
        # them: `opt_clean` drops the others.
        *_keep_registers(_FLIP_FLOPS),
        "opt_clean",
        *_keep_registers(_FLIP_FLOPS + _LATCHES),
        "simplemap @klt_state",
        "read_verilog -lib <<EOT",
    ]
    for _, placeholder, inputs in itertools.chain(*families):
        ports = ", ".join(f"input {port}" for port in inputs.split())
        lines.append(f"module {placeholder}({ports}, output Q); endmodule")
    lines.append("EOT")
    lines += [
        "chtype " + " ".join(f"-map {gate} {hidden}" for gate, hidden, _ in rows)
        for rows in families
    ]
    return lines


@dataclass(frozen=True)
class StateOptions:
    """The ``request.synthesis`` settings every ``synth`` script of one run
    (mapping, staged, trial and memory-evidence) carries. With both off, each
    method adds nothing and the script is unchanged."""

    #: ``synth -nordff``: the ``memory`` pass merges no flip-flop into a
    #: memory or ROM read port.
    memory_nordff: bool = False
    #: Keep every flip-flop and latch, and the RTL's state encoding.
    preserve_state: bool = False

    @property
    def synth_flags(self) -> str:
        return (" -nordff" if self.memory_nordff else "") + (
            " -nofsm" if self.preserve_state else ""
        )

    def hide_lines(self) -> list[str]:
        """Lines to run right after ``proc``."""
        return _hide_script() if self.preserve_state else []

    def restore_lines(self) -> list[str]:
        """Lines to run after the last ``opt`` pass."""
        if not self.preserve_state:
            return []
        return [
            "chtype " + " ".join(f"-map {hidden} {gate}" for gate, hidden, _ in rows)
            for rows in _gate_cells()
        ]

    def warnings(self, memory_mapping: dict[str, Any]) -> dict[str, str]:
        """The capability warning for a ``preserve_state`` run that may hold
        state in a memory array, which the option does not cover."""
        status = memory_mapping["status"]
        if not self.preserve_state or status == "none_detected":
            return {}
        return {
            MEMORY_WARNING_CATEGORY: (
                "request.synthesis.preserve_state does not cover memory arrays "
                f"(memory_mapping.status: '{status}'): Yosys may remove or "
                "reduce the registers of an inferred memory. A ROM built from "
                "a case table counts as a memory here and holds no state."
            )
        }


DEFAULT_STATE = StateOptions()

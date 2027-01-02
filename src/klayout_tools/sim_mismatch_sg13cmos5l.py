"""Read the instance gates on CMOS5L's shared IHP mismatch models (#12557).

The corner libraries link into a sibling SG13G2 install. Its revision
determines whether a model declares mm_ok and what the default is. Verify
both in the selected decks. This scan never rewrites a card.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from . import sim_mismatch_declarations
from ._spice_number import parse
from ._spice_tokens import split_card_assignments, split_spice_tokens
from .sim_include_expand import MAX_FILES, Card, DeckExpansion
from .sim_include_reader import ClosureReader
from .sim_mismatch_sg13g2 import _SG13G2_SECTION_FAMILIES, _sg13g2_section_activity

# Only these subcircuits share the section and mm_ok rules. In particular,
# CMOS5L's cap_cmomi and cap_cmomf are nominal even under cap_typ_mismatch.
_SHARED = {
    "sg13_lv_nmos": "mosfet",
    "sg13_lv_pmos": "mosfet",
    "sg13_hv_nmos": "mosfet",
    "sg13_hv_pmos": "mosfet",
    "rsil": "resistor",
    "rppd": "resistor",
    "rhigh": "resistor",
}


def _gate(pairs: list[tuple[str, str]]) -> str | None:
    return next((v for k, v in reversed(pairs) if k.lower() == "mm_ok"), None)


def _literal(value: str) -> float | None:
    return parse(value.strip("'\"{}"))


@dataclass
class _Definition:
    """One ``.subckt`` and the values its own cards give ``mm_ok``."""

    model: str
    nested: bool
    gates: set[float | None] = field(default_factory=set)


def _definitions(cards: Iterable[Card]) -> list[_Definition]:
    """Read header parameters (MOS) and subcircuit-local .param cards (poly)."""
    found: list[_Definition] = []
    stack: list[_Definition] = []
    for card in cards:
        code = card.code.lstrip()
        if not code.lower().startswith((".subckt", ".ends", ".param")):
            continue
        tokens = split_spice_tokens(code)
        directive = tokens[0].lower()
        if directive == ".subckt":
            name = tokens[1].lower() if len(tokens) > 1 else ""
            stack.append(_Definition(name, nested=bool(stack)))
            found.append(stack[-1])
        elif directive == ".ends" and stack:
            stack.pop()
            continue
        elif directive != ".param":
            continue
        if stack and stack[-1].model in _SHARED:
            pairs, _ = split_card_assignments(tokens[1:], unbraced_expressions=True)
            value = _gate(pairs)
            if value is not None:
                stack[-1].gates.add(_literal(value))
    return found


class Cmos5lCalls:
    """Distinct (model, override) pairs across all scanned design files."""

    def __init__(self, netlist_path: str, library_context: tuple[Any, ...]) -> None:
        self.netlist_path = netlist_path
        self.param_file, self.decks = sim_mismatch_declarations.deck_files(
            *library_context
        )
        self.calls: dict[str, set[tuple[str, str | None]]] = {}
        self.scanned: list[str] = []
        self.not_scanned: list[dict[str, str]] = []

    def design_lines(self) -> Iterator[str]:
        """Read the design on the same search as the declarations. Inline
        includes precede all .lib expansion, so all corners read these same
        calls. The parameter file contributes only search directories here.
        """
        walk = DeckExpansion(
            ClosureReader(expand_variables=True),
            max_files=2 * MAX_FILES,
            fold_backslashes=True,
        )
        param, design = walk.deck_reads(self.param_file, self.netlist_path)
        if self.param_file and (
            param is None or any(c.kind == "unresolved" for c in param)
        ):
            self.not_scanned.append(
                {"target": "models.param_file", "reason": "unresolved"}
            )
        if design is None:
            self.not_scanned.append({"target": "<netlist>", "reason": "unreadable"})
            return
        self.scanned = list(walk.body_files)
        for card in design:
            if card.kind == "unresolved":
                reason = "env_var" if "$" in card.target else "unresolved"
                target = card.target
                if os.path.isabs(target):
                    target = f"<external>/{os.path.basename(target)}"
                self.not_scanned.append({"target": target, "reason": reason})
            else:
                yield card.code

    def record(self, line: str) -> str | None:
        tokens = split_spice_tokens(line)[1:]
        if not tokens:
            return None
        pairs, name = split_card_assignments(tokens, unbraced_expressions=True)
        model = (name or tokens[-1]).lower()
        family = _SHARED.get(model)
        if family:
            self.calls.setdefault(family, set()).add((model, _gate(pairs)))
        return family

    @cached_property
    def _declared_defaults(self) -> dict[str, float | None]:
        """Only models declaring mm_ok in every deck accept overrides (#5487).

        A nested definition is local to its parent, and the first of several
        in one scope wins. The calls carry no scope, so a deck counts only if
        each definition of the model declares mm_ok and one is at top level.

        A present key with a None value still accepts an override, but its
        default is not a single verified literal across the selected decks.
        """
        declared = set(_SHARED)
        values: dict[str, set[float | None]] = {model: set() for model in _SHARED}
        for sections in self.decks:
            top_level: set[str] = set()
            for cards in sim_mismatch_declarations.deck_regions(
                self.netlist_path, self.param_file, sections, fold_backslashes=True
            ):
                for definition in _definitions(cards):
                    if not definition.nested:
                        top_level.add(definition.model)
                    if definition.gates:
                        values[definition.model] |= definition.gates
                    else:
                        declared.discard(definition.model)
            declared &= top_level
        return {
            model: next(iter(values[model])) if len(values[model]) == 1 else None
            for model in declared
            if values[model]
        }

    def _gate_result(self, family: str) -> tuple[bool | None, str]:
        enabled: set[bool] = set()
        defaults: set[float] = set()
        unknown: set[str] = set()
        for model, override in self.calls[family]:
            if model not in self._declared_defaults:
                unknown.add(
                    f"mm_ok declaration for {model} unverified in a selected deck"
                )
                continue
            if override is None:
                value = self._declared_defaults[model]
                if value is None:
                    unknown.add(f"no consistent literal mm_ok default for {model}")
                else:
                    defaults.add(value)
            else:
                value = _literal(override)
                if value is None:
                    unknown.add(f"nonliteral mm_ok override on {model}")
            if value is not None:
                enabled.add(value == 1)
        if unknown:
            return None, "Gate undetermined (" + ", ".join(sorted(unknown)) + ")."
        if len(enabled) > 1:
            return None, "The scanned calls have mixed mm_ok gate states."
        active = True in enabled
        state = "enabled" if active else "disabled"
        note = f"Draws are {state} on all recognised IHP calls in this family."
        if defaults:
            note += (
                " Model default "
                + ", ".join(f"mm_ok={v:g}" for v in sorted(defaults))
                + "."
            )
        return active, note

    def activity(
        self, family: str, sections: list[str] | None
    ) -> dict[str, Any] | None:
        section = _sg13g2_section_activity(family, sections)
        if not section or section["active"] is not True:
            return section
        spec = _SG13G2_SECTION_FAMILIES[family]
        own = sorted(
            {s for s in sections or () if s.lower().startswith(spec["prefix"])}
        )
        if self.not_scanned:
            active = None
            reason = "Gate undetermined because the design include scan is incomplete."
        else:
            active, reason = self._gate_result(family)
        return {
            "active": active,
            "note": (
                f"The selected {spec['label']} sections ({', '.join(own)}) provide "
                "per-instance mismatch draws only when mm_ok=1. Set mm_ok=1 or "
                "mm_ok=0 on the instance to override the model default. " + reason
            ),
        }

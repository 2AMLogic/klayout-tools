"""``request.netlist_source``: its recognised values, and the non-fatal
caveat for gate-level XSPICE decks that share the solver with analog
elements (issue #8340).

A single reporter observed (issue #8340) that an XSPICE ``d_genlut`` gate in a
timed-delay gate-level deck that shares the ngspice solver with an analog
partition lost its response to the second of two input transitions arriving
within the gate's delay. Every ``.meas`` resolved and the unit graded
``pass``. No reproducer is public and the cause is unconfirmed. ``klt sim``
cannot detect a lost transition. :func:`gate_level_caveat` only reports that a
run has the deck shape the report describes. It never changes a grade, a
status, an exit code or the engine pin.

The scan is textual and deliberately narrow:

* **gate models**: a ``.model`` card whose *type* token is ``d_genlut`` or
  ``d_dff``. A name in a comment, a ``.control`` block or a parameter value
  does not count.
* **analog elements**: a card instantiated outside any ``.subckt`` that is
  none of the following: an independent ``V``/``I`` source (an ordinary
  stimulus), an XSPICE ``A`` instance of a digital (``d_*``) or bridge
  (``adc_bridge``/``dac_bridge``) model, or an ``X`` call to a subcircuit
  defined in the scanned closure that itself holds no analog element. A
  resistor or capacitor counts. So does an ``X`` call to a subcircuit the
  closure does not define, because on sky130 a transistor is such a call
  into the PDK library.

Model names are resolved by SPICE scope: a ``.model`` inside a ``.subckt`` is
local to it. Gate models count only at the top level or in a subcircuit
reached from a top-level ``X`` call. Nested ``.subckt`` definitions are not
scoped separately (all subcircuit names are one flat namespace), so a nested
subcircuit does not see a model declared locally in its enclosing subcircuit.
Two failure directions follow. A missed advisory happens whenever a nested
``A`` card uses an analog model declared in an enclosing subcircuit: the scan
uses the top-level model of that name, or treats the card as non-analog if
there is none, so no name reuse is needed. An extra advisory needs name reuse:
the enclosing model is digital or a bridge and the top level declares an
analog model of the same name. Avoiding name reuse prevents only the extra
one; declare the model in the nested subcircuit itself or at the top level to
keep the advisory reliable. See ``docs/cli/sim.md``.

The netlist's ``.include`` closure is scanned with the same resolver as
``environment.device_multiplier``. The request's ``models_lib`` is not
scanned.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ._spice_text import logical_lines

#: Recognised values for the optional ``request.netlist_source`` field --
#: caller-declared provenance of ``request.netlist``: a pre-layout schematic
#: netlist (S6 in the stage graph), a post-layout extracted netlist (S9),
#: or a gate-level netlist (structural netlist plus timing library,
#: issue #5638). Mirrors the caller-declares-intent pattern already used
#: for ``engine``/``backend`` -- rather than auto-detecting provenance from
#: the netlist file itself (a schematic and an extracted netlist can look
#: syntactically identical). See docs/cli/sim.md and docs/design/design-pipeline.md.
SUPPORTED_NETLIST_SOURCES = ("schematic", "extracted", "gate-level")

#: The caveat's diagnostic ``code``. Additive under ``docs/json-contract.md``.
GATE_LEVEL_CAVEAT_CODE = "gate_level_mixed_signal_caveat"

#: Timed-delay XSPICE model types named by the issue #8340 report.
GATE_MODEL_TYPES = frozenset({"d_genlut", "d_dff"})

_BRIDGE_MODEL_TYPES = frozenset({"adc_bridge", "dac_bridge"})

#: Element letters that are analog solver elements by themselves. ``V``/``I``
#: (independent sources), ``A`` (decided by model type) and ``X`` (decided
#: by subcircuit body) are handled separately.
_ANALOG_LETTERS = frozenset("bcdefghjklmnopqrstuwyz")

_Card = tuple[str, "str | None"]


def _cards(text: str) -> list[str]:
    """Comment-stripped logical cards outside any ``.control``/``.endc``."""
    kept: list[str] = []
    in_control = False
    for card in logical_lines(text):
        lowered = card.lower()
        if lowered.startswith(".control"):
            in_control = True
        elif lowered.startswith(".endc"):
            in_control = False
        elif not in_control:
            kept.append(card)
    return kept


def _last_name(card: str) -> str | None:
    """The model or subcircuit name an ``A``/``X`` card references: its last
    token that is not a ``key=value`` parameter or the ``params:`` keyword."""
    names = [
        tok for tok in card.split()[1:] if "=" not in tok and tok.lower() != "params:"
    ]
    return names[-1].lower() if names else None


class _Deck:
    def __init__(self) -> None:
        #: ``.model`` cards by enclosing scope: ``""`` is the top level, any
        #: other key a subcircuit name (a ``.model`` inside a ``.subckt`` is
        #: local to it in ngspice).
        self.models: dict[str, dict[str, str]] = {"": {}}
        self.subckts: dict[str, list[_Card]] = {}
        self.top: list[_Card] = []

    def add(self, text: str, label: str | None) -> None:
        stack: list[str] = []
        for card in _cards(text):
            lowered = card.lower()
            if lowered.startswith(".subckt"):
                parts = lowered.split()
                stack.append(parts[1] if len(parts) > 1 else "")
                self.subckts.setdefault(stack[-1], [])
            elif lowered.startswith(".ends"):
                if stack:
                    stack.pop()
            elif lowered.startswith(".model"):
                tokens = re.split(r"[\s(]+", lowered, maxsplit=3)
                if len(tokens) >= 3:
                    scope = stack[-1] if stack else ""
                    self.models.setdefault(scope, {})[tokens[1]] = tokens[2]
            elif not lowered.startswith("."):
                (self.subckts[stack[-1]] if stack else self.top).append((card, label))

    def model_type(self, name: str, scope: str) -> str | None:
        """Resolve ``name`` in ``scope``'s local map, then the top level."""
        if scope and name in self.models.get(scope, {}):
            return self.models[scope][name]
        return self.models[""].get(name)

    def reached(self) -> set[str]:
        """Subcircuit names reachable from top-level ``X`` calls."""
        seen: set[str] = set()
        todo = [c for c, _ in self.top]
        while todo:
            card = todo.pop()
            if card[0].lower() != "x":
                continue
            name = _last_name(card)
            if name is None or name in seen or name not in self.subckts:
                continue
            seen.add(name)
            todo.extend(c for c, _ in self.subckts[name])
        return seen

    def gate_types(self) -> set[str]:
        scopes = {""} | self.reached()
        return {t for sc in scopes for t in self.models.get(sc, {}).values()}

    def is_analog(
        self, card: str, visiting: frozenset[str] = frozenset(), scope: str = ""
    ) -> bool:
        letter = card[0].lower()
        if letter in _ANALOG_LETTERS:
            return True
        if letter == "a":
            model_type = self.model_type(_last_name(card) or "", scope)
            return model_type is not None and not (
                model_type.startswith("d_") or model_type in _BRIDGE_MODEL_TYPES
            )
        if letter != "x":
            return False
        name = _last_name(card)
        if name is None or name in visiting:
            return False
        body = self.subckts.get(name)
        return body is None or any(
            self.is_analog(c, visiting | {name}, name) for c, _ in body
        )


def scan_gate_level_deck(
    sources: Mapping[str, tuple[str, str | None]],
) -> dict[str, Any] | None:
    """Scan ``{staged_name: (text, label)}``. Returns ``{gate_model_types,
    analog_element[, analog_element_file]}`` when the deck declares a gate
    model *and* instantiates an analog element outside every subcircuit;
    ``None`` otherwise."""
    deck = _Deck()
    for text, label in sources.values():
        deck.add(text, label)
    gates = sorted(deck.gate_types() & GATE_MODEL_TYPES)
    if not gates:
        return None
    for card, label in deck.top:
        if deck.is_analog(card):
            found: dict[str, Any] = {
                "gate_model_types": gates,
                "analog_element": card.split()[0],
            }
            if label is not None:
                found["analog_element_file"] = label
            return found
    return None


def caveat_diagnostic(
    found: dict[str, Any], not_scanned: list[dict[str, str]]
) -> dict[str, Any]:
    """The non-fatal top-level ``diagnostics[]`` entry for a scan hit."""
    entry: dict[str, Any] = {
        "severity": "warning",
        "code": GATE_LEVEL_CAVEAT_CODE,
        "message": (
            'netlist_source is "gate-level" and the deck declares XSPICE '
            f"{'/'.join(found['gate_model_types'])} model(s) beside analog "
            f"elements (e.g. '{found['analog_element']}'). Issue #8340 reports, "
            "from a single reporter with no public reproducer, that a d_genlut "
            "gate in a deck of this shape lost its response to the second of "
            "two input transitions within the gate's delay while every .meas "
            "resolved and the unit graded pass. The reporter stated the engine "
            "as ngspice-47, and the cause is unconfirmed. This warning does not "
            "mean this run lost a transition, and grades are unchanged. The "
            "reporter's standalone gate-level deck (same gate cards, PWL "
            "inputs, no analog partition) did not show the loss. See "
            'docs/cli/sim.md, "Gate-level decks beside an analog partition"'
        ),
        **found,
    }
    if not_scanned:
        entry["not_scanned"] = not_scanned
    return entry


def gate_level_caveat(
    request: dict[str, Any],
    netlist_path: str,
    engine: str,
    repo_root: str | None,
) -> dict[str, Any] | None:
    """The caveat entry for this run, or ``None``. Advisory: never raises.

    Only an ngspice run whose request declares ``netlist_source:
    "gate-level"`` is scanned."""
    if request.get("netlist_source") != "gate-level" or engine != "ngspice":
        return None
    from . import sim_environment_report as sim_env_report

    try:
        with open(netlist_path, encoding="utf-8") as handle:
            text = handle.read()
        # The device-multiplier lint's closure resolver (issue #6684).
        sources, not_scanned = sim_env_report._multiplier_sources(
            "netlist.cir", netlist_path, text, request, repo_root
        )
        found = scan_gate_level_deck(sources)
    except Exception:  # advisory only
        return None
    return None if found is None else caveat_diagnostic(found, not_scanned)

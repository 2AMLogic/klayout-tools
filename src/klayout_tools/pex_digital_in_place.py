"""``klt pex --digital-in-place``: the coupled post-layout run a
``mixed-signal`` block's T1 item 7 claim needs (issue #10244).

For a ``mixed-signal`` block the checklist reads the analog partition's item 7
"with the digital block in place": the analog spec suite re-run on parasitics
extracted with the routed digital partition placed, while the digital logic
switches. Before this module no ``klt`` verb produced that evidence, so a
manifest could only record the shortfall as a declared gap (#9559).

This is the enclosing-top route, and it adds no extraction engine:

- **Geometry.** The caller extracts one ``--top`` that contains both blocks
  (``klt pex`` suggests exactly that when inter-cell interconnect matters --
  ``docs/cli/pex.md``, "Several drawn cells in one testbench"). Nothing is
  added to the extraction; a repeated ``--top`` is refused, since nothing is
  modelled between tops.
- **Declaration.** ``--digital-in-place CELL`` names the routed digital cell
  and ``--digital-switch-source NAME`` (repeatable) the testbench sources that
  switch it. :func:`placement_count` checks the cell is instantiated under the
  extracted top, and :func:`switching_sources` that every testbench drives
  every named source with a time-varying card. Either failing is a
  :class:`~klayout_tools.pex_errors.PexError` before anything simulates.
- **Stimulus.** The same testbench runs on both legs -- the schematic DUT
  declares the enclosing top's pins and contains both blocks -- so the
  exactly-one-``.include`` rule is untouched and nothing is injected into the
  extracted leg alone. The report says which legs the stimulus applied to.
- **Disclosure.** :func:`report_block` writes the additive ``digital_in_place``
  block: the cell and its instance count, the source cards verbatim, and a
  modelled / not-modelled entry for each boundary path, with the parasitic
  model's own scope statement (``PARASITIC_MODEL_SCOPE``) quoted rather than
  restated.

**What the check proves.** A time-varying source on a digital input is a
declaration with a static check. It does not prove the logic toggled, and
``stimulus.verification`` says so in every report. ``klt signoff`` quotes the
block on an item-7 ``pex`` citation and, under the entry-level
``require_digital_in_place`` opt-in, refuses a report without one
(:mod:`klayout_tools.signoff_pex_disclosure`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ._layout import load_layout, resolve_top_cell
from ._spice_text import fold_spice_continuations
from ._spice_voltage_source import (
    TIME_VARYING_SOURCE_FUNCTIONS,
    is_switching_source_card,
    source_line,
    voltage_source_name,
)
from .extract_base import PARASITIC_MODEL_SCOPE
from .extract_subcircuit import cell_placement_count
from .netlist_block_wrapper import DeckScope
from .pex_errors import PexError

__all__ = [
    "DigitalInPlace",
    "STIMULUS_VERIFICATION",
    "TIME_VARYING_SOURCE_FUNCTIONS",
    "boundary_paths",
    "extraction_top",
    "placement_count",
    "report_block",
    "switching_sources",
    "validate_declaration",
]

#: What ``stimulus`` in the report establishes: every named source is a
#: time-varying card in every testbench. Whether the digital logic actually
#: toggled is not measured -- this value is in every report so a reader of a
#: committed record cannot mistake the one for the other.
STIMULUS_VERIFICATION = "source_cards_only"

_SUBCKT_ALIASES = {".macro": ".subckt", ".eom": ".ends"}
_CONDITIONAL = re.compile(r"^\.(if|endif)\b", re.IGNORECASE)

#: Why the shared supply/ground entry is ``modelled: false`` although every
#: net carries a series R: the R is per tap, and the star's centre is the pin
#: an ideal source drives, so nothing one block draws moves the other's taps.
_NO_SHARED_IMPEDANCE = (
    " -- so no shared supply or ground path is claimed: in the star model "
    "each tap's R ends at the net's own hub, which for a supply or ground pin "
    "is held by the testbench's ideal source, and the two blocks' taps share "
    "no impedance; a --distributed-rc ladder orders taps by a device-placement "
    "proxy, and this run does not establish that it shares a segment between "
    "the blocks; not a power-grid solve"
)

_SUBSTRATE_SCOPE = (
    "one synthesized substrate net with a DC tie per extraction; no substrate "
    "network between the blocks' taps. Every net's ground capacitance returns "
    "to that one node, so in transient it couples nets across the block "
    "boundary unless the tie holds it (at the default shunt it is capacitively "
    "floating; see --substrate-tie-ohms) -- a common-node artifact of the "
    "model, not a substrate prediction"
)


@dataclass(frozen=True)
class DigitalInPlace:
    """A validated ``--digital-in-place`` declaration: the placed digital
    cell and the testbench sources declared to switch it, in ``--top``-free,
    declaration order."""

    cell: str
    sources: tuple[str, ...]


def validate_declaration(
    cell: str | None,
    sources: Sequence[str] | None,
    *,
    multi_top: bool,
    measure_command: Sequence[str] | None,
    extract_only: bool,
) -> DigitalInPlace | None:
    """Normalise the declaration, refusing what cannot carry it, or ``None``
    when nothing was declared.

    Refused before any I/O, so a caller never pays for an extraction the
    declaration then invalidates:

    - one flag without the other (a placed cell nobody switches, or a
      switching source with no placed cell to switch);
    - a blank cell or source name;
    - two or more ``--top`` values: each top is extracted independently and
      nothing is modelled between them, so no boundary path exists to
      disclose (``docs/cli/pex.md``, "What it does *not* do");
    - ``--measure-command`` (no testbench carries the stimulus) and
      ``--extract-only`` (no leg runs at all).
    """
    if cell is None and not sources:
        return None
    if cell is None or not cell.strip():
        raise PexError(
            "--digital-switch-source requires --digital-in-place CELL: name "
            "the digital cell the declared sources switch"
        )
    if not sources:
        raise PexError(
            f"--digital-in-place {cell!r} requires --digital-switch-source "
            "NAME: name the testbench source that switches it"
        )
    if multi_top:
        raise PexError(
            "--digital-in-place needs exactly one --top: the enclosing cell "
            "that contains both blocks. Two or more --top values are each "
            "extracted independently, with nothing modelled between them"
        )
    if measure_command:
        raise PexError(
            "--digital-in-place cannot be combined with --measure-command: "
            "the switching stimulus is checked on the testbench cards, and "
            "that mode has no testbench"
        )
    if extract_only:
        raise PexError(
            "--digital-in-place cannot be combined with --extract-only: the "
            "digital block switches during the analog suite, and that mode "
            "runs no measurement leg"
        )
    named = tuple(dict.fromkeys(source.strip() for source in sources))
    if any(not name for name in named):
        raise PexError(
            "--digital-switch-source was given an empty source name: name the "
            "testbench's V-source card, e.g. --digital-switch-source Vclk"
        )
    return DigitalInPlace(cell=cell.strip(), sources=named)


def placement_count(
    layout_path: str, top: str | None, declaration: DigitalInPlace | None
) -> int:
    """How many times the declared digital cell is placed under the top this
    run extracts -- ``0`` when nothing was declared.

    Read off the layout hierarchy itself (``cell_placement_count``, every
    element of every array instance counted), since the extraction is flat and
    its netlist names no cell. Refuses a cell the top does not instantiate,
    and one naming the top itself: the digital block has to be *placed in*
    the extracted layout, which is the first thing the claim asserts.
    """
    if declaration is None:
        return 0
    layout = load_layout(layout_path, PexError)
    top_cell = resolve_top_cell(layout, top, PexError, path=layout_path)
    cell = declaration.cell
    if cell == top_cell.name:
        raise PexError(
            f"--digital-in-place {cell!r} names the extracted top itself -- "
            "name the digital cell placed under --top, not the enclosing top"
        )
    count = cell_placement_count(layout, top_cell, cell)
    if count == 0:
        raise PexError(
            f"--digital-in-place {cell!r} is not instantiated under top cell "
            f"'{top_cell.name}' in '{layout_path}' -- the cell is absent from "
            "the stream or not reachable from that top"
        )
    return count


def _source_cards(text: str, names: Sequence[str], bench: str) -> dict[str, str]:
    """Index the declared sources in unconditional, top-level circuit scope."""
    wanted = {voltage_source_name(name) for name in names}
    physical = (source_line(raw) for raw in text.splitlines())
    cards = fold_spice_continuations(
        [line for line in physical if line and not line.startswith("*")]
    )
    scope = DeckScope()
    conditional_depth = 0
    found: dict[str, str] = {}
    for card in cards:
        first = card.split(None, 1)[0].lower()
        kind = scope.step(_SUBCKT_ALIASES.get(first, card))
        if kind == "top_directive" and (match := _CONDITIONAL.match(card)):
            conditional_depth += 1 if match[1].lower() == "if" else -1
        if kind != "top_card" or first not in wanted:
            continue
        if conditional_depth or first in found:
            raise PexError(
                f"--digital-switch-source: '{bench}' must define {first!r} "
                "once at unconditional top level"
            )
        found[first] = card.rstrip()
    return found


def _stimulus_spec(card: str) -> str:
    """The first token of a ``V``-source card's stimulus -- what follows its
    two nodes -- so a refusal can name ``DC``, ``SIN(`` or a bare value."""
    tokens = card.split(maxsplit=3)
    return tokens[3].split()[0] if len(tokens) > 3 else ""


def switching_sources(
    declaration: DigitalInPlace | None,
    bodies: Sequence[tuple[str, str]],
) -> list[dict[str, Any]] | None:
    """``[{testbench, source, card}]`` for every declared source in every
    testbench -- ``bodies`` is ``(request path, body path)`` in argument
    order -- or ``None`` when nothing was declared.

    Each ``(testbench, source)`` pair is one entry, and ``testbench`` is the
    0-based index into the report's ``testbenches[]``, so the cards read in
    the same order as the benches. A source missing from any one testbench,
    or carried there without a time-varying function, is a
    :class:`~klayout_tools.pex_errors.PexError` naming the bench and the
    card: the claim covers the whole analog suite, so one bench that left
    the digital block quiescent would make the report overstate it.
    """
    if declaration is None:
        return None
    found: list[dict[str, Any]] = []
    for index, (request_path, body_path) in enumerate(bodies):
        with open(body_path, encoding="utf-8") as handle:
            cards = _source_cards(handle.read(), declaration.sources, request_path)
        for name in declaration.sources:
            card = cards.get(voltage_source_name(name))
            if card is None:
                raise PexError(
                    f"--digital-switch-source {name!r}: testbench "
                    f"'{request_path}' has no V-source by that name"
                )
            if not is_switching_source_card(card, name):
                raise PexError(
                    f"--digital-switch-source {name!r}: testbench "
                    f"'{request_path}' drives it with '{_stimulus_spec(card)}', "
                    f"not a {' or '.join(TIME_VARYING_SOURCE_FUNCTIONS)} card "
                    "-- a switching source must be time-varying"
                )
            found.append({"testbench": index, "source": name, "card": card})
    return found


def boundary_paths(
    *,
    lateral_coupling: bool,
    distributed_rc: bool,
    substrate_dc_tie: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    """A modelled / not-modelled entry for each path that crosses the block
    boundary, as the current parasitic model has it.

    Reported, never re-derived: the coupling and supply entries quote
    :data:`~klayout_tools.extract_base.PARASITIC_MODEL_SCOPE`, the one
    statement of the model's limits that ``extraction.model`` and the written
    netlist's header already carry, so this block cannot describe a different
    model than the extraction it rode in on.

    - ``inter_block_coupling`` -- modelled, because one extraction holds both
      blocks' nets: vertical-overlap coupling between any two of them is
      computed unconditionally, and ``lateral`` says whether the lateral pass
      was in scope at all (``true`` only when a ``--critical-net`` selector
      resolved to a net).
    - ``shared_supply_ground`` -- **not modelled**: every net has its own
      first-order series R, but the two blocks' taps on a supply pin share no
      impedance, so supply noise does not cross between them.
      ``distributed_rc`` says whether a ``--distributed-rc`` ladder was in
      scope.
    - ``substrate`` -- **not modelled**: one synthesized net with a DC tie,
      whose ``substrate_dc_tie`` is quoted so a reader sees the tie the
      blocks do share. That common node does couple the blocks in transient
      when it floats, which the scope says. A substrate network is its own
      capability.
    """
    return {
        "inter_block_coupling": {
            "modelled": True,
            "lateral": lateral_coupling,
            "scope": PARASITIC_MODEL_SCOPE["coupling"],
        },
        "shared_supply_ground": {
            "modelled": False,
            "distributed_rc": distributed_rc,
            "scope": PARASITIC_MODEL_SCOPE["resistance"] + _NO_SHARED_IMPEDANCE,
        },
        "substrate": {
            "modelled": False,
            "scope": _SUBSTRATE_SCOPE,
            "dc_tie": dict(substrate_dc_tie) if substrate_dc_tie else None,
        },
    }


def extraction_top(declaration: DigitalInPlace | None, top: str) -> dict[str, str]:
    """``{"top": <extracted top>}`` for the report's ``extraction`` block when
    a declaration was made, else ``{}`` (that block then byte-identical).

    ``klt signoff`` holds ``digital_in_place.top`` to it, so a statement about
    one top cannot ride on an envelope that does not say it extracted that one.
    """
    return {} if declaration is None else {"top": top}


def report_block(
    declaration: DigitalInPlace | None,
    *,
    top: str,
    instance_count: int,
    cards: Sequence[Mapping[str, Any]] | None,
    device_only_leg: bool,
    status: str = "pass",
    device_only_complete: bool = True,
    lateral_coupling: bool,
    distributed_rc: bool,
    substrate_dc_tie: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The report's ``digital_in_place`` block, or ``None`` when the run
    declared nothing (every other field then byte-identical to before this
    option existed).

    ``lateral_coupling`` and ``distributed_rc`` are the extraction's own
    ``parasitics.critical_nets`` / ``parasitics.distributed_rc`` reduced to
    booleans, so a ``--critical-net-pattern`` resolution counts exactly as a
    plain ``--critical-net`` does.

    ``stimulus.legs`` names every leg, the schematic leg included: the same
    testbench runs on each, so the digital inputs switch on the schematic
    leg too, which has no placed digital neighbour to compare against. The
    report says what each leg was given rather than leaving it to be
    inferred. For incomplete or failed runs, ``planned_legs`` records the
    requested configuration because some legs may have been skipped.
    """
    if declaration is None:
        return None
    leg_field = "legs" if status == "pass" else "planned_legs"
    legs = ["schematic", "extracted"]
    if device_only_leg and (status != "pass" or device_only_complete):
        legs.append("device-only")
    return {
        "top": top,
        "cell": declaration.cell,
        "instance_count": instance_count,
        "stimulus": {
            "sources": list(declaration.sources),
            "cards": [dict(card) for card in cards or []],
            leg_field: legs,
            "verification": STIMULUS_VERIFICATION,
        },
        "boundary_paths": boundary_paths(
            lateral_coupling=lateral_coupling,
            distributed_rc=distributed_rc,
            substrate_dc_tie=substrate_dc_tie,
        ),
    }

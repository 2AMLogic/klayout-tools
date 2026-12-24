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
  extracted top, and :func:`switching_sources` that every testbench's request
  is a readable transient (:func:`tran_stop_s`, issue #10445) and drives
  every named source with a time-varying card -- one that changes value
  before that transient's stop time (issue #10301). Either failing is a
  :class:`~klayout_tools.pex_errors.PexError` before anything simulates, so a
  declared run is never graded on a bench that could not switch.
- **Stimulus.** The same testbench runs on both legs -- the schematic DUT
  declares the enclosing top's pins and contains both blocks -- so the
  exactly-one-``.include`` rule is untouched and nothing is injected into the
  extracted leg alone. The report says which legs the stimulus applied to.
- **Disclosure.** :func:`report_block` writes the additive ``digital_in_place``
  block: the cell and its instance count, the source cards verbatim, and a
  modelled / not-modelled entry for each boundary path, with the parasitic
  model's own scope statement (``PARASITIC_MODEL_SCOPE``) quoted rather than
  restated. On the merged runset route (``--engine klayout-runset --deck``,
  issue #11089) the entries describe the cards that leg wrote instead
  (:func:`~klayout_tools.pex_boundary_paths.merged_boundary_paths`), read off
  its ``net_correspondence`` block.

**Which engines can carry it.** The plain runset leg has no parasitics, so no
boundary path exists to disclose and the declaration is refused by name. The
merged leg has them only when its correspondence attached at least one card:
a declared merged run that attached none makes no claim, and
:func:`require_parasitics` refuses it once the extraction has shown
that, before any leg simulates.

**What the check proves.** A time-varying source on a digital input is a
declaration with a static check. It does not prove the logic toggled, and
``stimulus.verification`` says so in every report. It reads the card and not
its nodes, so a source driving a node that never reaches the declared cell
passes it, and it evaluates no expression. ``klt signoff`` quotes the
block on an item-7 ``pex`` citation and, under the entry-level
``require_digital_in_place`` opt-in, refuses a report without one
(:mod:`klayout_tools.signoff_pex_disclosure`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import _spice_number
from ._layout import load_layout, resolve_top_cell
from ._spice_text import fold_spice_continuations
from ._spice_voltage_source import (
    TIME_VARYING_SOURCE_FUNCTIONS,
    is_switching_source_card,
    source_line,
    static_waveform_reason,
    voltage_source_name,
)
from .extract_subcircuit import cell_placement_count
from .netlist_block_wrapper import DeckScope
from .pex_boundary_paths import (
    boundary_paths,
    critical_net_reach,
    merged_boundary_paths,
)
from .pex_errors import PexError

__all__ = [
    "DigitalInPlace",
    "STIMULUS_VERIFICATION",
    "TIME_VARYING_SOURCE_FUNCTIONS",
    "boundary_paths",
    "extraction_top",
    "merged_boundary_paths",
    "placement_count",
    "report_block",
    "require_parasitics",
    "switching_sources",
    "tran_stop_s",
    "validate_declaration",
]

#: What ``stimulus`` in the report establishes: every named source is a
#: time-varying card in every testbench. Whether the digital logic actually
#: toggled is not measured -- this value is in every report so a reader of a
#: committed record cannot mistake the one for the other.
STIMULUS_VERIFICATION = "source_cards_only"

_SUBCKT_ALIASES = {".macro": ".subckt", ".eom": ".ends"}
_CONDITIONAL = re.compile(r"^\.(if|endif)\b", re.IGNORECASE)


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
    named: dict[str, str] = {}
    for source in sources:
        name = source.strip()
        if not name:
            raise PexError(
                "--digital-switch-source was given an empty source name: name the "
                "testbench's V-source card, e.g. --digital-switch-source Vclk"
            )
        named.setdefault(voltage_source_name(name), name)
    return DigitalInPlace(cell=cell.strip(), sources=tuple(named.values()))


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


def _window_stop_s(kind: object, args: object) -> float | None:
    """The stop time of one ``tran <tstep> <tstop> ...`` window in seconds,
    or ``None`` for another analysis or a stop that is not a plain number.
    A comma separates arguments as a space does, as ``ngspice`` reads them."""
    if not (isinstance(kind, str) and kind.lower() == "tran" and isinstance(args, str)):
        return None
    tokens = args.replace(",", " ").split()
    stop = _spice_number.parse(tokens[1]) if len(tokens) > 1 else None
    if stop is None or not math.isfinite(stop) or stop <= 0:
        return None
    return float(f"{stop:.12g}")  # `200n` as 2e-07, not its float product


def tran_stop_s(request: Mapping[str, Any] | None) -> float | None:
    """The transient stop time a switching card's first edge is held to
    (issue #10301): the longest window the request declares, in seconds --
    or ``None`` when the request states none this check can read, which a
    declared run refuses (issue #10445).

    Read off a scalar ``analysis`` of kind ``tran`` and every
    ``analysis_overrides`` rule, which replaces its ``args`` for the corners
    it selects. The longest one is the bound because the refusal has to hold
    for every corner: a first edge at or past it is static in all of them.
    ``None`` for any other analysis kind, an ``analysis_steps`` /
    ``commands`` / ``decks`` request (no single window), and a stop time or
    an override that is not readable. A declared run refuses such a request
    (issue #10445, :func:`switching_sources`), so this is ``None`` only for
    a bench no declared run carried.
    """
    if not isinstance(request, Mapping):
        return None
    analysis = request.get("analysis")
    overrides = request.get("analysis_overrides") or []
    if not isinstance(analysis, Mapping) or not isinstance(overrides, list):
        return None
    kind = analysis.get("kind")
    longest = _window_stop_s(kind, analysis.get("args"))
    for rule in overrides:
        args = rule.get("args") if isinstance(rule, Mapping) else None
        stop = _window_stop_s(kind, args)
        if longest is None or stop is None:
            return None
        longest = max(longest, stop)
    return longest


def switching_sources(
    declaration: DigitalInPlace | None,
    bodies: Sequence[tuple[str, str]],
    requests: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]] | None:
    """``[{testbench, source, card, tran_stop_s}]`` for every declared source
    in every testbench -- ``bodies`` is ``(request path, body path)`` in
    argument order, ``requests`` the loaded request of each -- or ``None``
    when nothing was declared.

    Each ``(testbench, source)`` pair is one entry, and ``testbench`` is the
    0-based index into the report's ``testbenches[]``, so the cards read in
    the same order as the benches. A source missing from any one testbench,
    or carried there without a time-varying function, is a
    :class:`~klayout_tools.pex_errors.PexError` naming the bench and the
    card: the claim covers the whole analog suite, so one bench that left
    the digital block quiescent would make the report overstate it.

    So is a card of the right form that provably never switches during the
    run (issue #10301, :func:`static_waveform_reason`): equal ``PULSE``
    levels, all-equal ``PWL`` values, or a first edge at or past
    ``tran_stop_s``, which each entry then carries so ``klt signoff`` can
    hold the quoted card to the same window.

    And so is a testbench whose request states no readable transient stop
    time (issue #10445), refused before its cards are read: an ``ac``,
    ``dc`` or ``op`` request holds a ``PULSE`` card at its initial value for
    the whole analysis, and a request with no single window -- a step
    sequence, a ``commands`` / ``decks`` list, a stop time that is not a
    plain positive number -- has nothing to hold a first edge against.
    Either way the bench cannot have switched the digital block, so a
    declared run carries transient benches only and every entry reports a
    numeric ``tran_stop_s``. The message names the request, so a mixed
    suite can be split: the transient benches under the declaration, the
    other analyses in a separate ordinary run. Without ``requests`` no stop
    time is known and only the levels are compared.
    """
    if declaration is None:
        return None
    found: list[dict[str, Any]] = []
    for index, (request_path, body_path) in enumerate(bodies):
        stop = tran_stop_s(requests[index]) if requests is not None else None
        if requests is not None and stop is None:
            raise PexError(
                f"--digital-in-place: testbench '{request_path}' states no "
                "readable transient stop time -- a declared bench requires a "
                "scalar `tran` analysis with a readable, finite, positive "
                "stop time (the longest `analysis_overrides` window when "
                "corners differ). An `ac`, `dc` or `op` request never "
                "switches the source, and `analysis_steps`, `commands` and "
                "`decks` requests state no single window: run such a bench "
                "in a separate `klt pex` without the declaration"
            )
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
            if (reason := static_waveform_reason(card, name, stop)) is not None:
                raise PexError(
                    f"--digital-switch-source {name!r}: testbench "
                    f"'{request_path}' drives it with a card that never "
                    f"switches during the run -- {reason}: {card}"
                )
            found.append(
                {"testbench": index, "source": name, "card": card, "tran_stop_s": stop}
            )
    return found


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
    parasitics: Mapping[str, Any],
    correspondence: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The report's ``digital_in_place`` block, or ``None`` when the run
    declared nothing (every other field then byte-identical to before this
    option existed).

    ``stimulus.legs`` names every leg, the schematic leg included: the same
    testbench runs on each, so the digital inputs switch on the schematic
    leg too, which has no placed digital neighbour to compare against. The
    report says what each leg was given rather than leaving it to be
    inferred. For incomplete or failed runs, ``planned_legs`` records the
    requested configuration because some legs may have been skipped.

    ``correspondence`` is a merged runset leg's ``net_correspondence``
    block; given, the boundary paths are that leg's own statement (issue
    #11089) rather than the curated engine's, which describes a network the
    merged writer did not write.
    """
    if declaration is None:
        return None
    matched, ladder = critical_net_reach(
        parasitics.get("critical_nets", []), parasitics.get("nets", [])
    )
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
        "boundary_paths": (
            merged_boundary_paths(correspondence)
            if correspondence is not None
            else boundary_paths(
                lateral_coupling=matched
                and parasitics.get("lateral_coupling") == "computed",
                distributed_rc=ladder,
                substrate_dc_tie=parasitics.get("substrate_dc_tie"),
            )
        ),
    }


def require_parasitics(
    declaration: DigitalInPlace | None, extract_report: Mapping[str, Any]
) -> None:
    """Refuse a declared merged run whose leg attached no parasitic card
    (issue #11089), before any leg simulates.

    The boundary-path statement is about the parasitic network the extracted
    leg carries; a merged leg with no cards has none, so there is no path to
    disclose and the block would describe a model the run did not run. Which
    nets matched is known only after the correspondence, so this runs once
    the extraction has returned, unlike the declaration refusals. Nothing is
    checked for a curated-engine report or an undeclared run; the plain
    runset leg never reaches here with a declaration, ``refuse_unsupported``
    having refused it.
    """
    if declaration is None:
        return
    correspondence = extract_report.get("net_correspondence")
    if correspondence is None:
        return
    if not correspondence.get("attached_card_count"):
        raise PexError(
            "--digital-in-place: the merged runset leg attached no parasitic "
            "card ("
            f"{len(correspondence.get('unmatched_runset_nets') or [])} runset "
            "net(s) unmatched, "
            f"{len(correspondence.get('disagreements') or [])} disagreement(s)"
            ") -- with no parasitics no boundary path between the blocks is "
            "modelled, so the digital-in-place claim cannot be made. The leg's "
            "netlist header names these counts; re-run without "
            "--digital-in-place for the device-level comparison, whose report "
            "lists the nets in extraction.net_correspondence"
        )

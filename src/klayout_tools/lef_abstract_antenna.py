"""Per-pin antenna areas for ``klt lef-abstract`` (issue #11330).

``--antenna`` asks the abstract to carry, per ``PIN``, the device areas a
router's antenna check needs for a net that reaches into the hard macro:
``ANTENNAGATEAREA`` (gate oxide on the pin's net), ``ANTENNADIFFAREA``
(source/drain and diode diffusion on the net, the channel excluded),
``ANTENNAPARTIALMETALAREA`` (internal metal per routing layer) and
``ANTENNAPARTIALMETALSIDEAREA`` (its sidewalls where the tech LEF limits
side area). Without the flag no ``ANTENNA*`` statement is written and
the LEF bytes are those of a run that predates this module.

The areas come from the net traced on the PDK extraction deck's electrical
layers (:mod:`klayout_tools.lef_abstract_antenna_trace`). Each ``PIN`` name
is probed at every drawn socket entry's declared point, so same-named entries
report one set of values with shared geometry counted once. Gate and
diffusion area are taken at every fabrication stage from the lowest ``PORT``
layer up, and are ``LAYER``-qualified when the stages differ: a diode reached
only through a higher metal must not be credited below it. The partial metal
area of each layer is the net's metal there *excluding* the pin's own
``PORT`` geometry, which a LEF reader already counts.

Validated against the shipped standard-cell LEFs of both supported
families -- sky130_fd_sc_hd (1763 of 1764 pin values exact) and
gf180mcu_fd_sc_mcu9t5v0 (837 of 837 within 5e-6 um^2); see
``docs/cli/lef-abstract.md``, "Antenna areas".
"""

from __future__ import annotations

import math
import re
from dataclasses import replace
from typing import Any

from .decks import UnknownExtractionDeckError, get_extraction_deck
from .decks.extraction import ExtractionDeck
from .lef_abstract_antenna_bodies import body_rules
from .lef_abstract_antenna_trace import AntennaStack, StageAreas
from .lef_abstract_write import ANTENNA_AREA_DECIMALS, antenna_statements
from .pdk_families import pdk_variant_family

#: PDK families whose extraction deck this model has been checked against
#: the family's own shipped ``ANTENNA*`` pin statements. A resolved variant
#: outside these reports ``unsupported_pdk``; extending the set needs the
#: same comparison first (the model assumes a planar process whose poly and
#: diffusion share one contact layer).
ANTENNA_DECKS = frozenset({"sky130", "gf180mcu"})

STATUS_COMPUTED = "computed"
STATUS_NOT_COMPUTED = "not_computed"

#: Why a pin's antenna areas were not computed. ``opt_in_off``: ``--antenna``
#: was not given. ``no_layout``: the layout-free ``--no-layout`` mode.
#: ``unsupported_pdk``: no deck in :data:`ANTENNA_DECKS` for the resolved
#: PDK family. ``port_missing``: every socket entry of the name resolved to
#: no routing LEF layer (no ``PORT``). ``port_synthesized``: every entry
#: with a ``PORT`` synthesized a placeholder -- nothing drawn to trace from.
#: ``no_net``: any drawn ``PORT`` whose declared point probed no net on the
#: deck's electrical layers (no partial totals are reported).
REASON_OPT_IN_OFF = "opt_in_off"
REASON_NO_LAYOUT = "no_layout"
REASON_UNSUPPORTED_PDK = "unsupported_pdk"
REASON_PORT_MISSING = "port_missing"
REASON_PORT_SYNTHESIZED = "port_synthesized"
REASON_NO_NET = "no_net"

_PIN_OPEN = re.compile(r"^\s*PIN\s+(\S+)\s*$")
_PIN_CLOSE = re.compile(r"^\s*END\s+(\S+)\s*$")


def resolve_antenna_deck(pdk_variant: str | None) -> ExtractionDeck | None:
    """The extraction deck ``--antenna`` computes from for a resolved PDK
    variant, or ``None`` when the variant's family has no checked deck."""
    family = pdk_variant_family(pdk_variant or "")
    if family not in ANTENNA_DECKS:
        return None
    try:
        if family == "gf180mcu":
            return _gf180_antenna_deck(pdk_variant)
        return get_extraction_deck(family)
    except UnknownExtractionDeckError:
        return None


def _gf180_antenna_deck(variant: str | None) -> ExtractionDeck | None:
    # The installed GF180 KLayout runset's options.rb selects option A for
    # the three-metal variant and option B for the four- and five-metal ones.
    if variant == "gf180mcuA":
        return get_extraction_deck("gf180mcu", {"mim_option": "A"})
    if variant not in ("gf180mcuB", "gf180mcuC", "gf180mcuD"):
        return None
    deck = get_extraction_deck("gf180mcu")
    if variant != "gf180mcuB":
        return deck
    # Option B uses the top two metals. The registered deck describes 5LM;
    # the 4LM runset places the same capacitor between Metal3 and Metal4.
    return replace(
        deck,
        capacitors=tuple(
            replace(
                capacitor,
                bottom_plate=deck.metals[2],
                top_plate_via=deck.vias[2],
                top_plate_via_metal=deck.metals[3],
            )
            for capacitor in deck.capacitors
        ),
    )


def not_computed(reason: str) -> dict[str, Any]:
    """The per-pin block for a pin whose antenna areas were not computed."""
    return {"status": STATUS_NOT_COMPUTED, "reason": reason}


def read_back_antenna_statements(lef_text: str) -> dict[str, list[str]]:
    """``{pin_name: [statement, ...]}`` for every ``ANTENNA*`` statement in
    each ``PIN`` block of LEF ``text`` read back from disk -- graded on the
    written bytes, like ``check_power_pins``, not on what the writer was
    handed."""
    statements: dict[str, list[str]] = {}
    current: str | None = None
    for raw in lef_text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        opened = _PIN_OPEN.match(line)
        if opened:
            current = opened.group(1)
            continue
        closed = _PIN_CLOSE.match(line)
        if closed:
            current = None
            continue
        if current is not None and line.startswith("ANTENNA") and line.endswith(";"):
            statements.setdefault(current, []).append(" ".join(line[:-1].split()))
    return statements


def annotate_read_back(
    pins_report: list[dict[str, Any]], lef_text: str, warnings: list[str]
) -> None:
    """Give every computed pin's ``antenna`` block its ``lef_statements`` as
    read back from the written LEF, and warn when they are not the
    statements :func:`antenna_statements` derives from the block's areas."""
    read_back = read_back_antenna_statements(lef_text)
    for pin in pins_report:
        block = pin.get("antenna")
        if not block or block.get("status") != STATUS_COMPUTED:
            continue
        written = read_back.get(pin["name"], [])
        block["lef_statements"] = written
        if written != antenna_statements(block):
            warnings.append(
                f"pin '{pin['name']}': ANTENNA statements read back from the "
                "LEF differ from the computed antenna areas"
            )


def _by_layer(stack: AntennaStack, values: dict[int, float]) -> list[dict[str, Any]]:
    """``[]`` when every stage in ``values`` (``{metal index: um^2}``) has the
    same written area; otherwise one ``{layer, area_um2}`` per stage for its
    metal and for the cut above it, made before the next metal exists."""
    if len({round(value, ANTENNA_AREA_DECIMALS) for value in values.values()}) == 1:
        return []
    entries: list[dict[str, Any]] = []
    for level, area in values.items():
        cut = stack.cut_names[level] if level < len(stack.cut_names) else None
        entries.extend(
            {"layer": name, "area_um2": area}
            for name in (stack.metal_names[level], cut)
            if name is not None
        )
    return entries


def _port_metal(stack: AntennaStack, entries: list[dict[str, Any]]) -> dict[int, Any]:
    """``{metal index: merged Region}`` of the ``PORT`` geometry the LEF
    emits for one pin name: rectangles, plus the polygons of a pin with no
    exact rectangular form (issue #10897)."""
    import klayout.db as kdb

    ports: dict[int, Any] = {}
    for entry in entries:
        level = stack.level_of(entry["lef_layer"])
        if level is not None:
            boxes = ports.setdefault(level, kdb.Region())
            for box in entry["port_dbu"]:
                boxes.insert(kdb.Box(*box))
            for polygon in entry.get("port_polygons_dbu", ()):
                boxes.insert(polygon)
    return {level: boxes.merged() for level, boxes in ports.items()}


def _measure(
    stack: AntennaStack,
    name: str,
    entries: list[dict[str, Any]],
    probes: list[tuple[int, tuple[int, int]]],
    warnings: list[str],
) -> dict[str, Any]:
    """The computed ``antenna`` block of a ``PIN`` whose every drawn entry is
    traced by ``probes`` (``(metal index, point)``)."""
    lowest = min(level for level, _ in probes)
    stages: dict[int, StageAreas] = {
        stage: stack.areas(stage, probes)
        for stage in range(lowest, len(stack.metal_layers))
    }
    ports = _port_metal(stack, entries)
    partial: list[dict[str, Any]] = []
    sides: list[dict[str, Any]] = []
    for level, (layer, datatype) in enumerate(stack.metal_layers):
        # Metal below the lowest PORT is on the net once that PORT exists.
        shapes = stages[max(level, lowest)].metal.get(level)
        if shapes is None:
            continue
        port = ports.get(level)
        internal = shapes if port is None else shapes - port
        area = stack.um2(internal.merged())
        if not area:
            continue
        metal = stack.metal_names[level]
        if metal is None:
            warnings.append(
                f"pin '{name}': ANTENNAPARTIALMETALAREA on GDS layer "
                f"{layer}/{datatype} is not reported -- the layer map names no "
                "routing LEF layer for it"
            )
            continue
        partial.append({"layer": metal, "area_um2": area})
        if metal not in stack.side_area_thickness_um:
            continue
        thickness = stack.side_area_thickness_um[metal]
        if thickness is None or not math.isfinite(thickness) or thickness <= 0:
            problem = "missing" if thickness is None else "invalid"
            warnings.append(
                f"pin '{name}': ANTENNAPARTIALMETALSIDEAREA on {metal} omitted "
                f"due to {problem} THICKNESS in the tech LEF"
            )
            sides.append(
                {"layer": metal, "area_um2": None, "reason": f"{problem}_thickness"}
            )
            continue
        sides.append(
            {"layer": metal, "area_um2": stack.side_area_um2(shapes, port, thickness)}
        )
    top = stages[len(stack.metal_layers) - 1]
    gate = {stage: areas.gate_um2 for stage, areas in stages.items()}
    diff = {stage: areas.diff_um2 for stage, areas in stages.items()}
    return {
        "status": STATUS_COMPUTED,
        "gate_area_um2": top.gate_um2,
        "diff_area_um2": top.diff_um2,
        "gate_area_by_layer": _by_layer(stack, gate),
        "diff_area_by_layer": _by_layer(stack, diff),
        "partial_metal_area_um2": partial,
        "partial_metal_side_area_um2": sides,
    }


def _pin_block(
    stack: AntennaStack,
    name: str,
    entries: list[dict[str, Any]],
    warnings: list[str],
) -> dict[str, Any]:
    """The ``antenna`` block of one ``PIN`` name over its ``pins_report``
    entries. Every drawn entry must trace to a net: totals over only some of
    a pin's ``PORT``s are withheld as ``no_net``."""
    sources = {entry["geometry_source"] for entry in entries}
    if sources == {"none"}:
        return not_computed(REASON_PORT_MISSING)
    if sources <= {"none", "synthesized"}:
        return not_computed(REASON_PORT_SYNTHESIZED)
    probes: list[tuple[int, tuple[int, int]]] = []
    untraced: list[str] = []
    for entry in entries:
        if entry["geometry_source"] != "drawn":
            continue
        level = stack.level_of(entry["lef_layer"])
        point = entry["point_dbu"]
        if level is None or stack.probe(level, level, point) is None:
            untraced.append(entry["lef_layer"])
        else:
            probes.append((level, point))
    if untraced:
        warnings.append(
            f"pin '{name}': ANTENNA areas not computed -- its drawn PORT on "
            f"{', '.join(untraced)} probed no net on the PDK's electrical layers"
        )
        return not_computed(REASON_NO_NET)
    return _measure(stack, name, entries, probes, warnings)


def pin_antenna(
    *,
    layout: Any | None,
    top_cell: Any | None,
    pins_report: list[dict[str, Any]],
    gds_to_lef: dict[tuple[int, int], str],
    routing_layers: dict[str, dict[str, Any]],
    cut_layers: set[str],
    pdk_variant: str | None,
    requested: bool,
    error: type[Exception],
    warnings: list[str],
) -> dict[str, dict[str, Any]]:
    """``{pin_name: antenna block}`` for every pin name in ``pins_report``
    (the resolved entries of :func:`klayout_tools.lef_abstract._resolve_pins`).

    Not requested, every pin reports ``opt_in_off`` and nothing is traced.
    Requested without a layout (``--no-layout``) or on a PDK family without
    a checked deck, every pin reports that reason and one ``warnings[]``
    entry names it -- the absence is never silent. Otherwise each name is
    probed and measured (:class:`AntennaStack`); a name whose socket entries
    all lack a drawn ``PORT`` reports ``port_missing`` or
    ``port_synthesized``, and any drawn entry that probes no net makes the
    name report ``no_net`` with a ``warnings[]`` entry. Raises ``error`` (the caller's
    exception class) when the connectivity extraction itself fails.
    """
    names = list(dict.fromkeys(pin["name"] for pin in pins_report))
    if not requested:
        return {name: not_computed(REASON_OPT_IN_OFF) for name in names}
    if layout is None or top_cell is None:
        warnings.append(
            "antenna areas not computed: there is no layout to trace a pin to "
            "its devices (--no-layout); no ANTENNA statement was written"
        )
        return {name: not_computed(REASON_NO_LAYOUT) for name in names}
    deck = resolve_antenna_deck(pdk_variant)
    if deck is None:
        warnings.append(
            f"antenna areas not computed: PDK variant '{pdk_variant}' (family "
            f"'{pdk_variant_family(pdk_variant or '')}') has no supported device "
            "deck for antenna tracing; no ANTENNA statement was written"
        )
        return {name: not_computed(REASON_UNSUPPORTED_PDK) for name in names}

    stack = AntennaStack(
        layout,
        top_cell,
        deck,
        gds_to_lef,
        routing_layers,
        cut_layers,
        error,
        body_rules(pdk_variant or ""),
    )
    return {
        name: _pin_block(
            stack,
            name,
            [pin for pin in pins_report if pin["name"] == name],
            warnings,
        )
        for name in names
    }

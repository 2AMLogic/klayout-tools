"""Per-pin antenna areas for ``klt lef-abstract`` (issue #11330).

``--antenna`` asks the abstract to carry, per ``PIN``, the device areas a
router's antenna check needs for a net that reaches into the hard macro:
``ANTENNAGATEAREA`` (gate oxide on the pin's net), ``ANTENNADIFFAREA``
(source/drain and diode diffusion on the net, the channel excluded) and
``ANTENNAPARTIALMETALAREA`` (the net's metal area inside the macro, per
routing layer). Without the flag no ``ANTENNA*`` statement is written and
the LEF bytes are those of a run that predates this module.

The areas come from one ``klayout.db.LayoutToNetlist`` graph over the top
cell, built from the PDK's own extraction deck
(:mod:`klayout_tools.decks`) rather than a second layer table:

- **poly** and **diffusion** are conductors. Diffusion is the deck's active
  layer minus every poly shape, plus its tap layer when it draws one
  (sky130 ``tap``): the channel (``poly ∩ active``) is not a wire, so the
  two sides of a transistor are separate nets. Resistor bodies the deck
  declares (marker on the body layer) are cut out, so a poly resistor
  joins neither of its terminal nets.
- the deck's **contact** (sky130 ``licon1``) joins poly, diffusion and the
  lowest metal; each deck **via** joins its two metals, which are the
  routing LEF layers the pin ``PORT``s live on.

Each ``PIN`` name is then probed at every socket entry's declared point on
its ``PORT`` layer, and the distinct nets found are measured: gate area is
``poly ∩ active`` of the net (not the whole poly), diffusion area is the
net's diffusion conductor, and metal area is the net's merged region per
routing LEF layer. Same-named socket entries therefore report one set of
values with shared geometry counted once.

Validated against the shipped standard-cell LEFs of both supported
families -- sky130_fd_sc_hd (1759 of 1761 pin values exact) and
gf180mcu_fd_sc_mcu9t5v0 (836 of 836 within the LEF's six decimals); see
``docs/cli/lef-abstract.md``, "Antenna areas".
"""

from __future__ import annotations

import re
from typing import Any

from ._layout import ActiveIndex, region
from .decks import UnknownExtractionDeckError, get_extraction_deck
from .decks.extraction import ExtractionDeck
from .lef_abstract_write import antenna_statements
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
#: ``no_net``: a drawn ``PORT`` whose declared point probed no net.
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
        return get_extraction_deck(family)
    except UnknownExtractionDeckError:
        return None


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


def _resistor_body_cuts(
    layout: Any, top_cell: Any, deck: ExtractionDeck
) -> dict[tuple[int, int], Any]:
    """``{body GDS layer: merged body region}`` for every resistor the deck
    declares: its marker selecting bodies on the conductor layer, narrowed
    by the deck's own ``requires``/``excludes`` marker layers."""
    import klayout.db as kdb

    cuts: dict[tuple[int, int], Any] = {}
    for resistor in deck.resistors:
        body = region(layout, top_cell, resistor.body) & region(
            layout, top_cell, resistor.marker
        )
        for required in resistor.requires:
            body = body & region(layout, top_cell, required)
        for excluded in resistor.excludes:
            body = body - region(layout, top_cell, excluded)
        body = body.merged()
        if not body.is_empty():
            cuts[resistor.body] = cuts.get(resistor.body, kdb.Region()) + body
    return cuts


def _metal_conductors(
    layout: Any,
    top_cell: Any,
    deck: ExtractionDeck,
    gds_to_lef: dict[tuple[int, int], str],
    routing_layers: dict[str, dict[str, Any]],
    cuts: dict[tuple[int, int], Any],
) -> dict[str, Any]:
    """``{LEF layer: merged Region}`` for every routing LEF layer a deck
    metal maps to -- the union over every GDS datatype that maps to that
    LEF layer, the same sibling set the ``PORT`` search reads -- with the
    resistor bodies drawn on the deck's own metal cut out."""
    import klayout.db as kdb

    conductors: dict[str, Any] = {}
    for pair in deck.metals:
        lef_layer = gds_to_lef.get(pair)
        if lef_layer is None or lef_layer not in routing_layers:
            continue
        merged = conductors.get(lef_layer, kdb.Region())
        for (layer, datatype), lef_name in gds_to_lef.items():
            if lef_name == lef_layer:
                merged = merged + region(layout, top_cell, (layer, datatype))
        if pair in cuts:
            merged = merged - cuts[pair]
        conductors[lef_layer] = merged.merged()
    return conductors


class _NetTracer:
    """The ``LayoutToNetlist`` graph over the top cell plus the per-net
    area measurements. Built once per run; every ``PIN`` name is probed on
    it."""

    def __init__(
        self,
        layout: Any,
        top_cell: Any,
        deck: ExtractionDeck,
        gds_to_lef: dict[tuple[int, int], str],
        routing_layers: dict[str, dict[str, Any]],
        error: type[Exception],
    ) -> None:
        import klayout.db as kdb

        cuts = _resistor_body_cuts(layout, top_cell, deck)
        active = region(layout, top_cell, deck.active)
        poly = (
            region(layout, top_cell, deck.poly) - cuts.get(deck.poly, kdb.Region())
        ).merged()
        diffusion = active - poly
        if deck.tap is not None:
            diffusion = diffusion + (region(layout, top_cell, deck.tap) - poly)
        conductors: dict[str, Any] = {
            "poly": poly,
            "diffusion": diffusion.merged(),
            **_metal_conductors(
                layout, top_cell, deck, gds_to_lef, routing_layers, cuts
            ),
        }

        self._l2n = kdb.LayoutToNetlist(top_cell.name, layout.dbu)
        self._index = {
            name: self._l2n.register(conductor, name)
            for name, conductor in conductors.items()
        }
        for conductor in conductors.values():
            self._l2n.connect(conductor)
        lef_of = [gds_to_lef.get(pair) for pair in deck.metals]
        contact = region(layout, top_cell, deck.contact)
        self._l2n.register(contact, "contact")
        for name in ("poly", "diffusion", lef_of[0] if lef_of else None):
            if name in conductors:
                self._l2n.connect(conductors[name], contact)
        for index, (via, lower, upper) in enumerate(
            zip(deck.vias, lef_of, lef_of[1:], strict=False)
        ):
            if lower not in conductors or upper not in conductors:
                continue
            via_region = region(layout, top_cell, via)
            self._l2n.register(via_region, f"via{index}")
            self._l2n.connect(conductors[lower], via_region)
            self._l2n.connect(via_region, conductors[upper])
        try:
            self._l2n.extract_netlist()
        except Exception as exc:  # KLayout raises a bare RuntimeError
            raise error(f"antenna connectivity extraction failed: {exc}") from exc

        self._dbu2_um2 = layout.dbu * layout.dbu
        self._active = ActiveIndex(active)
        self._conductor_for_lef = {
            gds_to_lef[pair]: conductors[gds_to_lef[pair]]
            for pair in deck.metals
            if gds_to_lef.get(pair) in conductors
        }

    def probe(self, lef_layer: str | None, point: tuple[int, int]) -> Any:
        """The net at ``point`` (dbu) on routing LEF layer ``lef_layer``, or
        ``None`` when the layer carries no conductor or the point is on no
        drawn shape."""
        import klayout.db as kdb

        conductor = self._conductor_for_lef.get(lef_layer) if lef_layer else None
        if conductor is None:
            return None
        return self._l2n.probe_net(conductor, kdb.Point(*point))

    def areas(self, nets: list[Any]) -> dict[str, Any]:
        """Gate, diffusion and per-layer metal areas (um^2) of the union of
        ``nets`` -- distinct nets share no geometry, so the union of their
        regions counts shared geometry once."""
        import klayout.db as kdb

        gate: Any = kdb.Region()
        diffusion: Any = kdb.Region()
        metal: dict[str, Any] = {}
        for net in nets:
            gate = gate + self._active.intersect(
                self._l2n.polygons_of_net(net, self._index["poly"])
            )
            diffusion = diffusion + self._l2n.polygons_of_net(
                net, self._index["diffusion"]
            )
            for lef_layer in self._conductor_for_lef:
                shapes = self._l2n.polygons_of_net(net, self._index[lef_layer]).merged()
                metal[lef_layer] = metal.get(lef_layer, kdb.Region()) + shapes
        return {
            "gate_area_um2": round(gate.merged().area() * self._dbu2_um2, 9),
            "diff_area_um2": round(diffusion.merged().area() * self._dbu2_um2, 9),
            "partial_metal_area_um2": [
                {
                    "layer": lef_layer,
                    "area_um2": round(metal[lef_layer].area() * self._dbu2_um2, 9),
                }
                for lef_layer in sorted(metal)
                if not metal[lef_layer].is_empty()
            ],
        }


def _pin_block(tracer: _NetTracer, entries: list[dict[str, Any]]) -> dict[str, Any]:
    """The ``antenna`` block of one ``PIN`` name over its ``pins_report``
    entries: the nets probed at every drawable entry's declared point,
    measured once."""
    sources = {entry["geometry_source"] for entry in entries}
    if sources == {"none"}:
        return not_computed(REASON_PORT_MISSING)
    if sources <= {"none", "synthesized"}:
        return not_computed(REASON_PORT_SYNTHESIZED)
    nets: list[Any] = []
    seen: set[int] = set()
    for entry in entries:
        point = entry.get("point_dbu")
        net = tracer.probe(entry["lef_layer"], point) if point else None
        if net is not None and net.cluster_id not in seen:
            seen.add(net.cluster_id)
            nets.append(net)
    if not nets:
        return not_computed(REASON_NO_NET)
    return {"status": STATUS_COMPUTED, **tracer.areas(nets)}


def pin_antenna(
    *,
    layout: Any | None,
    top_cell: Any | None,
    pins_report: list[dict[str, Any]],
    gds_to_lef: dict[tuple[int, int], str],
    routing_layers: dict[str, dict[str, Any]],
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
    probed and measured (:class:`_NetTracer`); a name whose socket entries
    all lack a drawn ``PORT`` reports ``port_missing`` or
    ``port_synthesized``, and a drawn entry that probes no net reports
    ``no_net`` with a ``warnings[]`` entry. Raises ``error`` (the caller's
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
            f"'{pdk_variant_family(pdk_variant or '')}') has no device deck "
            f"among {', '.join(sorted(ANTENNA_DECKS))}; no ANTENNA statement "
            "was written"
        )
        return {name: not_computed(REASON_UNSUPPORTED_PDK) for name in names}

    tracer = _NetTracer(layout, top_cell, deck, gds_to_lef, routing_layers, error)
    blocks: dict[str, dict[str, Any]] = {}
    for name in names:
        block = _pin_block(tracer, [pin for pin in pins_report if pin["name"] == name])
        if block.get("reason") == REASON_NO_NET:
            warnings.append(
                f"pin '{name}': ANTENNA areas not computed -- its drawn PORT "
                "probed no net on its routing layer"
            )
        blocks[name] = block
    return blocks

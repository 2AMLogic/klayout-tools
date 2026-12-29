"""The gate role's own perimeter antenna rule for ``klt erc`` (issue #11774).

``klt erc`` grades ``stackup[1:]`` on cumulative connected *area*. A PDK's
gate-layer rule measures something else, so ``stackup[0]`` is graded only when
the spec opts in with a top-level ``gate_antenna`` object, on

    ratio = perimeter x film thickness / gate area

and a ``--pdk`` run that leaves a known gate rule unevaluated says so in the
report's ``antenna_rules_not_evaluated``.

What is measured follows sky130's ``.poly.1`` ("poly perimeter area/gate
area"):

- **Each drawn gate-role polygon on its own.** When the gate layer is etched
  no contact or metal exists yet, so two polygons of one net that meet only
  through ``li1`` are two separate antennas. A gate reports the worst of the
  polygons holding its gate oxide, never their sum: summing would let a large
  gate elsewhere on the net dilute a failing polygon into a pass.
- **As drawn.** ``devices[]``/``--deck`` body carve-outs do not apply: a
  poly resistor body is etched in one piece with the poly it hangs from.
- **Perimeter outside ``active_layer``** (the field-poly outline), over the
  polygon's whole ``poly ∩ diff`` gate area -- what open_pdks' Magic check
  (``antenna poly sidewall 50``) counts, its transistor tiles being gate area
  rather than poly. Without ``active_layer`` neither side can be told apart,
  so the level is disclosed as not evaluated.

A leaf module: :mod:`klayout_tools.erc_antenna` imports from it.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from fractions import Fraction
from typing import Any

from ._jsonnum import is_finite_number
from ._layout import ActiveIndex, region
from ._paths import reject_unknown_keys
from .erc_antenna_ihp import SG13CMOS5L_ANTENNA_RUNSET_URL
from .erc_errors import ErcError

#: The spec's opt-in key, and the additive object on an opted-in ``levels[0]``.
GATE_KEY = "gate_antenna"

#: The report's disclosure of a known ``--pdk`` gate rule left unevaluated.
UNEVALUATED_KEY = "antenna_rules_not_evaluated"

_SPEC_KEYS = ("thickness_um", "max_ratio", "source")
_QUANTITY = "perimeter_area"

SKY130_ANTENNA_SOURCE_URL = (
    "https://github.com/google/skywater-pdk/blob/main/docs/rules/antenna/"
    "table-Ia-antenna-rules-s8d.csv"
)

#: sky130 ``.poly.1``: the "Max EA/A w/o diode" and "FLT" columns of that
#: table. Both are the same in tables Ia, Ib, Ic, Ie and Ig, and the row has
#: no diode factor or bonus.
SKY130_POLY_LIMIT: tuple[float, str] = (50.0, ".poly.1")
_SKY130_POLY_THICKNESS_UM = 0.180

#: PDKs whose gate-layer rule has no built-in here, as ``(rule, source)``.
#: gf180mcu counts the whole Poly2 outline. Both IHP rules use an area ratio.
_NOT_BUILT_IN: dict[str, tuple[str, str]] = {
    "gf180mcu": (
        "ANT.1",
        "https://github.com/google/gf180mcu-pdk/blob/"
        "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7/"
        "libs.tech/klayout/tech/drc/rule_decks/antenna.rb",
    ),
    "ihp-sg13g2": (
        "Ant.a",
        "https://github.com/IHP-GmbH/IHP-Open-PDK/blob/v0.3.0/ihp-sg13g2/"
        "libs.tech/klayout/tech/drc/rule_decks/antenna.drc",
    ),
    "ihp-sg13cmos5l": ("Ant.a", SG13CMOS5L_ANTENNA_RUNSET_URL),
}


def graded_levels(gate: dict[str, Any]) -> list[dict[str, Any]]:
    """The ``levels[]`` entries of ``gate`` an antenna verdict is owed on:
    every non-gate role, none of them on an exempt declared-supply gate, plus
    the gate role when the spec asked for its rule."""
    levels = gate["levels"]
    requested = levels[:1] if GATE_KEY in levels[0] else []
    return requested if "antenna_exemption" in gate else requested + levels[1:]


def antenna_verdict(levels: list[dict[str, Any]]) -> str:
    """One gate's aggregate ``antenna_verdict`` (issue #1997).

    Without ``gate_antenna`` the gate role is always ``"unchecked"`` by
    construction, and its presence must never, on its own, downgrade an
    otherwise fully-graded gate to ``"pass_partial"``. Among the graded
    levels: ``"violate"`` wins outright regardless of coverage; absent a
    violation, ``"pass_partial"`` reports that at least one graded level passed
    but at least one other was not compared (e.g. sky130's table has no met3-5
    entries, or a requested gate rule could not be evaluated); plain
    ``"pass"`` only when every graded level was compared against a limit and
    none violated; ``"unchecked"`` when none was compared at all (e.g.
    ``--pdk`` omitted, a ``findings_only`` run).
    """
    graded = levels if GATE_KEY in levels[0] else levels[1:]
    verdicts = {level["verdict"] for level in graded}
    if "violate" in verdicts:
        return "violate"
    if "pass" in verdicts:
        return "pass_partial" if "unchecked" in verdicts else "pass"
    return "unchecked"


def validate_gate_antenna(spec: dict[str, Any], spec_path: str) -> None:
    """The optional top-level ``gate_antenna`` spec object: ``{}`` opts in
    with the ``--pdk`` built-in values; ``thickness_um``/``max_ratio`` supply
    or override one, and then ``source`` must cite it. Omitted or ``null`` is
    no opt-in."""
    config = spec.get(GATE_KEY)
    if config is None:
        return
    where = f"spec '{spec_path}': {GATE_KEY}"
    if not isinstance(config, dict):
        raise ErcError(f"{where} must be a JSON object")
    reject_unknown_keys(config, _SPEC_KEYS, spec_path, GATE_KEY, ErcError)
    supplied = [key for key in ("thickness_um", "max_ratio") if key in config]
    for key in supplied:
        value = config[key]
        if not is_finite_number(value) or value <= 0:
            raise ErcError(f"{where}.{key} must be a finite number > 0 (got {value!r})")
    source = config.get("source")
    if not supplied and "source" in config:
        raise ErcError(f"{where}.source cites nothing: give thickness_um or max_ratio")
    if supplied and (not isinstance(source, str) or not source.strip()):
        raise ErcError(
            f"{where}.source must be a non-empty string citing where "
            f"{' and '.join(supplied)} comes from"
        )


def _resolve_rule(
    config: dict[str, Any], pdk: str | None, active_layer: Any
) -> dict[str, Any]:
    """The limit and thickness this run grades the gate role with, each with
    its citation, and why it cannot (``unavailable_reason``) when it cannot."""
    max_ratio, max_ratio_source, thickness, thickness_source = None, None, None, None
    if pdk == "sky130":
        max_ratio, rule_id = SKY130_POLY_LIMIT
        cited = f"{SKY130_ANTENNA_SOURCE_URL} rule {rule_id!r}"
        max_ratio_source = f"{cited}, 'Max EA/A w/o diode' column"
        thickness = _SKY130_POLY_THICKNESS_UM
        thickness_source = f"{cited}, 'FLT' column"
    spec_source = f"spec {GATE_KEY}: {config.get('source')}"
    if "max_ratio" in config:
        max_ratio, max_ratio_source = float(config["max_ratio"]), spec_source
    if "thickness_um" in config:
        thickness, thickness_source = float(config["thickness_um"]), spec_source

    if max_ratio is None:
        reason = "missing_antenna_pdk" if pdk is None else "missing_antenna_limit"
    elif thickness is None:
        reason = "missing_film_thickness"
    elif active_layer is None:
        reason = "missing_active_layer"
    else:
        reason = None
    return {
        "max_ratio": max_ratio,
        "max_ratio_source": max_ratio_source,
        "thickness_um": thickness,
        "thickness_source": thickness_source,
        "unavailable_reason": reason,
    }


class _DrawnPolygons:
    """A layer's merged drawn polygons, bbox-indexed so each gate visits only
    the geometry near it (the reason ``_layout.ActiveIndex`` exists)."""

    def __init__(self, drawn: Any) -> None:
        import klayout.db as kdb

        self._kdb = kdb
        self._layout = kdb.Layout()
        self._cell = self._layout.create_cell("DRAWN")
        self._layer = self._layout.layer(0, 0)
        self._cell.shapes(self._layer).insert(drawn.merged())

    def overlapping(self, probe: Any) -> Any:
        """The whole drawn polygons holding some of the probe's gate oxide."""
        nearby = self._cell.begin_shapes_rec_touching(self._layer, probe.bbox())
        return self._kdb.Region(nearby).overlapping(probe)


def _twice_area_dbu2(oxide: Any) -> int:
    """Twice the area in DBU², including the half units lost by Region.area()."""
    return sum(polygon.area2() for polygon in oxide.each_merged())


def _oxide_pieces(gate_region: Any, active: ActiveIndex) -> Iterator[Any]:
    """Clip each net polygon separately. A combined KLayout intersection can
    drop a half-DBU² triangle when there are other polygons on the net."""
    import klayout.db as kdb

    for piece in gate_region.each_merged():
        oxide = active.intersect(kdb.Region(piece))
        if not oxide.is_empty():
            yield oxide


def net_gate_area_dbu2(
    gate_region: Any, active: ActiveIndex | None, *, perimeter_rule: bool
) -> float:
    """Gate-population area. Keep the historical whole-DBU² accumulation
    unless the opt-in rule needs every positive poly/active overlap."""
    if active is None:
        return gate_region.area()
    if perimeter_rule:
        return (
            sum(_twice_area_dbu2(oxide) for oxide in _oxide_pieces(gate_region, active))
            / 2
        )
    return active.intersect(gate_region).area()


def _worst_polygon(
    polygons: _DrawnPolygons,
    active: ActiveIndex,
    gate_region: Any,
    thickness_dbu: Fraction,
    dbu: float,
) -> dict[str, Any]:
    """The highest-ratio drawn polygon among those holding the gate oxide of
    ``gate_region`` (one net's gate-role geometry). Queried piece by piece: a
    long net's overall box can span the chip."""
    import klayout.db as kdb

    holding: set[Any] = set()
    for oxide in _oxide_pieces(gate_region, active):
        holding.update(polygons.overlapping(oxide).each())
    measured = []
    for polygon in holding:
        single = kdb.Region(polygon)
        oxide = active.intersect(single)
        area2 = _twice_area_dbu2(oxide)
        # Edges.length() rounds diagonal lengths to whole database units.
        field_edges = single.edges() - oxide
        perimeter_dbu = math.fsum(
            math.hypot(edge.dx(), edge.dy()) for edge in field_edges.each_merged()
        )
        ratio = Fraction(perimeter_dbu) * thickness_dbu * 2 / area2
        measured.append((ratio, perimeter_dbu, area2))
    ratio, perimeter_dbu, area2 = max(measured)
    return {
        "ratio": ratio,
        "perimeter": perimeter_dbu * dbu,
        "gate_area": area2 / 2 * dbu * dbu,
        "count": len(measured),
        "role_area": gate_region.area() * dbu * dbu,
    }


def _gate_remedy(net: str | None, layer: str, ratio: float, limit: float) -> dict:
    """The gate level's ``remedy``. No diode and no jump of a metal level can
    help: both exist only after the gate layer has been etched."""
    net_desc = f"net {net!r}" if net is not None else "this unlabelled net"
    return {
        "type": "perimeter_reduction",
        "net": net,
        "layer": layer,
        "target_layer": None,
        "justification": (
            f"{net_desc} exceeds the gate-layer antenna limit at {layer!r} "
            f"(perimeter-area ratio {ratio} > {limit}) -- shorten the "
            f"{layer!r} run on this polygon (contact up to the next conductor "
            "closer to the gate) or enlarge its gate area; an antenna diode or "
            "a change of metal level cannot help, since neither is connected "
            f"when {layer!r} is etched"
        ),
    }


def _grade_level(
    gate: dict[str, Any], rule: dict[str, Any], measured: dict[str, Any] | None
) -> None:
    """Attach ``levels[0].gate_antenna`` and, when measured, the verdict."""
    level = gate["levels"][0]
    detail = {
        "quantity": _QUANTITY,
        "unavailable_reason": rule["unavailable_reason"],
        "perimeter_um": None,
        "thickness_um": rule["thickness_um"],
        "thickness_source": rule["thickness_source"],
        "sidewall_area_um2": None,
        "gate_area_um2": None,
        "polygon_count": None,
    }
    level[GATE_KEY] = detail
    if measured is None:
        return
    if level["step_area_um2"] is None:
        # An exempt gate was not accumulated; this level now has been.
        area = round(measured["role_area"], 9)
        level.update(step_area_um2=area, cumulative_area_um2=area)
    sidewall = measured["perimeter"] * rule["thickness_um"]
    detail.update(
        perimeter_um=round(measured["perimeter"], 9),
        sidewall_area_um2=round(sidewall, 9),
        gate_area_um2=round(measured["gate_area"], 9),
        polygon_count=measured["count"],
    )
    ratio = measured["ratio"]
    limit = rule["max_ratio"]
    violates = ratio > Fraction(str(limit))
    level.update(
        antenna_ratio=float(round(ratio, 6)),
        antenna_ratio_max=limit,
        antenna_ratio_source=rule["max_ratio_source"],
        verdict="violate" if violates else "pass",
        remedy=(
            _gate_remedy(gate["net"], level["layer"], float(ratio), limit)
            if violates
            else None
        ),
    )


def _unevaluated(
    pdk: str | None, gate_layer: str, opted_in: bool, gates: list[dict[str, Any]]
) -> dict[str, Any]:
    """``{antenna_rules_not_evaluated: [...]}`` when ``--pdk`` has a gate rule
    that the run's gates were not judged against, else ``{}``."""
    if not gates:
        return {}
    if pdk in _NOT_BUILT_IN:
        rule, source = _NOT_BUILT_IN[pdk]
        reason = "not_built_in"
    elif pdk == "sky130":
        rule = SKY130_POLY_LIMIT[1]
        source = SKY130_ANTENNA_SOURCE_URL
        reason = "not_requested"
        if opted_in:
            detail = gates[0]["levels"][0][GATE_KEY]
            reason = detail["unavailable_reason"]
    else:
        return {}
    if reason is None:
        return {}
    entry = {"pdk": pdk, "layer": gate_layer, "rule": rule, "source": source}
    return {UNEVALUATED_KEY: [{**entry, "reason": reason}]}


def grade_gate_antenna(
    config: dict[str, Any] | None,
    pdk: str | None,
    gates: list[dict[str, Any]],
    gate_regions: list[Any],
    layout: Any,
    top_cell: Any,
    stackup: list[dict[str, Any]],
) -> dict[str, Any]:
    """Grade every gate's ``levels[0]`` in place when the spec opts in, and
    return the report's additive top-level fields.

    ``findings_only`` measures nothing, so it ignores ``gate_antenna`` as it
    ignores ``antenna_limits``. A declared-supply gate is graded here too: its
    exemption rests on the rail's diffusion ties and conductor area, and
    neither is connected when poly is etched. Its metal levels stay exempt,
    and its ``antenna_verdict`` moves off ``"unchecked"`` only to report a
    violation.
    """
    if config is not None:
        active_layer = stackup[0]["active_layer"]
        rule = _resolve_rule(config, pdk, active_layer)
        if rule["unavailable_reason"] is None:
            polygons = _DrawnPolygons(region(layout, top_cell, stackup[0]["layer"]))
            active = ActiveIndex(region(layout, top_cell, active_layer))
            # Use the decimal unit scale for grading. Converting perimeter and
            # area to µm separately can turn an exact limit into a violation.
            thickness_dbu = Fraction(str(rule["thickness_um"])) / Fraction(
                str(layout.dbu)
            )
        for gate, gate_region in zip(gates, gate_regions, strict=True):
            measured = None
            if rule["unavailable_reason"] is None:
                measured = _worst_polygon(
                    polygons, active, gate_region, thickness_dbu, layout.dbu
                )
            _grade_level(gate, rule, measured)
            verdict = antenna_verdict(gate["levels"])
            if "antenna_exemption" in gate and verdict != "violate":
                verdict = "unchecked"
            gate["antenna_verdict"] = verdict
    return _unevaluated(pdk, stackup[0]["name"], config is not None, gates)

"""Overlay live tech-LEF measurements on curated stackup conductors."""

from __future__ import annotations

import math
from typing import Any

from ._text import read_text as _read_text
from .lef_header import parse_lef_header

#: Tolerance for calling two tech LEFs' values for the same field "equal".
#: Same rationale as :data:`klayout_tools.pdk_em._EM_VALUE_ABS_TOL`.
_VALUE_ABS_TOL = 1e-9

#: Tolerance for "the curated stack thickness and the tech LEF's declared
#: ``THICKNESS`` agree". Deliberately loose (1 nm) -- these are two different
#: published numbers for the same physical film (sky130's ``met1`` is 0.36 um
#: in open_pdks' magic tech file vs. 0.35 um in its tech LEFs), and the point
#: of the check is to *surface* that spread as a warning, not to hide it.
_THICKNESS_ABS_TOL = 1e-9


def _measure_tech_lefs(
    sources: list[dict[str, str]],
) -> dict[str, list[dict[str, Any]]]:
    """Parse every tech LEF in ``sources``, keyed by LEF layer name.

    Each value is one entry per source that declared the layer, carrying the
    live-derived fields this module reports: ``thickness_um``,
    ``resistance_rpersq`` (routing layers) and ``resistance_ohms`` (per cut,
    via layers).
    """
    measured: dict[str, list[dict[str, Any]]] = {}
    for source in sources:
        text = _read_text(source["tech_lef"])
        if text is None:
            continue
        for layer in parse_lef_header(text)["layers"]:
            measured.setdefault(layer["name"], []).append(
                {
                    "cell_library": source["cell_library"],
                    "corner": source["corner"],
                    "tech_lef": source["tech_lef"],
                    "thickness_um": layer["thickness_um"],
                    "resistance_rpersq": layer["resistance_rpersq"],
                    "resistance_ohms": layer["resistance_ohms"],
                }
            )
    return measured


def _reduce(
    entries: list[dict[str, Any]], field: str, *, pick: str
) -> tuple[float | None, bool | None]:
    """Reduce one live-derived field across every tech LEF that declared it.

    Returns ``(value, agrees)``. ``agrees`` is ``None`` when no source
    declared the field at all, ``True`` when every source that did agrees
    within :data:`_VALUE_ABS_TOL`, else ``False``.

    When sources within one corner disagree, ``pick`` selects the **more
    resistive** (pessimistic) reading, so a disagreement never silently
    flatters the resulting electrical model: ``"min"`` for a thickness (a
    thinner film is more resistive), ``"max"`` for a resistance. This mirrors
    :func:`klayout_tools.pdk_em._summarize_em_field`'s ``conservative`` pick,
    which likewise resolves cross-library disagreement in the safe direction
    rather than by file ordering. The disagreement itself is always reported
    (``agrees``, plus a top-level warning), never only papered over.
    """
    present = [entry[field] for entry in entries if entry[field] is not None]
    if not present:
        return None, None
    agrees = all(
        math.isclose(value, present[0], abs_tol=_VALUE_ABS_TOL) for value in present
    )
    return (min(present) if pick == "min" else max(present)), agrees


def _conductivity(
    sheet_resistance_ohm_per_sq: float | None, thickness_um: float | None
) -> float | None:
    """Bulk conductivity in S/m from a sheet resistance and the **emitted**
    thickness: ``sigma = 1 / (R_s * t)``.

    Deliberately paired with the ``thickness_um`` this command emits (not with
    the tech LEF's own declared thickness, when the two differ): a field
    solver meshes the emitted geometry, so pairing sigma with the emitted
    thickness is what makes the solved sheet resistance reproduce the PDK's
    own ``RESISTANCE RPERSQ``. ``None`` when either input is missing or zero.
    """
    if not sheet_resistance_ohm_per_sq or not thickness_um:
        return None
    return 1.0 / (sheet_resistance_ohm_per_sq * thickness_um * 1e-6)


def _resolve_resistance(
    table: dict[str, Any],
    lef_layer: str,
    sheet_resistance: float | None,
    via_resistance: float | None,
    *,
    name: str,
    corner: str,
    warnings: list[str],
) -> tuple[float | None, float | None, str | None]:
    """``(sheet_resistance, via_resistance, resistance_source)`` for one
    conductor: the tech-LEF readings whenever the LEF declared them, else the
    curated published figure the table states for ``lef_layer``.

    A tech LEF always wins (it is the install's own file, and it is the
    more pessimistic reading in practice: IHP's states the process
    specification's *max* sheet-resistance column where the ITF states the
    target). The curated fallback is never silent -- it appends a warning
    naming the LEF statement that was missing and the value reported.
    """
    if sheet_resistance is not None or via_resistance is not None:
        return sheet_resistance, via_resistance, "tech-lef"
    published = table.get("curated_resistance", {}).get(lef_layer)
    if published is None:
        return None, None, None
    if "sheet_resistance_ohm_per_sq" in published:
        sheet_resistance = published["sheet_resistance_ohm_per_sq"]
        value, statement, unit = sheet_resistance, "RESISTANCE RPERSQ", "ohm/sq"
    else:
        via_resistance = published["via_resistance_ohm"]
        value, statement, unit = via_resistance, "RESISTANCE", "ohm per cut"
    warnings.append(
        f"{name}: no tech LEF at corner '{corner}' declares {statement};"
        f" reporting the curated published value {value:g} {unit}"
    )
    return sheet_resistance, via_resistance, "curated"


def resolve_conductors(
    table: dict[str, Any],
    sources: list[dict[str, str]],
    *,
    corner: str,
    thickness: str,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Report every curated metal/via with the selected thickness and resistance."""
    measured = _measure_tech_lefs(sources)

    conductors: list[dict[str, Any]] = []
    for name, kind, lef_layer, gds_layer, material, z0, curated_t in table[
        "conductors"
    ]:
        entries = measured.get(lef_layer, []) if lef_layer else []
        lef_thickness, thickness_agrees = _reduce(entries, "thickness_um", pick="min")
        sheet_resistance, resistance_agrees = _reduce(
            entries, "resistance_rpersq", pick="max"
        )
        via_resistance, via_agrees = _reduce(entries, "resistance_ohms", pick="max")
        sheet_resistance, via_resistance, resistance_source = _resolve_resistance(
            table,
            lef_layer,
            sheet_resistance,
            via_resistance,
            name=name,
            corner=corner,
            warnings=warnings,
        )

        if thickness == "tech-lef" and lef_thickness is not None:
            effective_t, thickness_source = lef_thickness, "tech-lef"
        else:
            effective_t, thickness_source = curated_t, "curated"

        if lef_thickness is not None and not math.isclose(
            lef_thickness, curated_t, abs_tol=_THICKNESS_ABS_TOL
        ):
            warnings.append(
                f"{name}: tech LEF THICKNESS {lef_thickness:g} um differs from"
                f" the curated stack thickness {curated_t:g} um"
                + (
                    "; z1_um follows the tech LEF, so this level is not flush"
                    " with the next curated z0_um"
                    if thickness_source == "tech-lef"
                    else "; z1_um follows the curated (gap-free) value"
                )
            )
        for field, agrees in (
            ("THICKNESS", thickness_agrees),
            ("RESISTANCE RPERSQ", resistance_agrees),
            ("RESISTANCE", via_agrees),
        ):
            if agrees is False:
                warnings.append(
                    f"{name}: tech LEFs at corner '{corner}' disagree on"
                    f" {field}; the more resistive value is reported"
                )

        conductors.append(
            {
                "name": name,
                "kind": kind,
                "material": material,
                "lef_layer": lef_layer,
                "gds_layer": gds_layer,
                "z0_um": z0,
                "z1_um": z0 + effective_t,
                "thickness_um": effective_t,
                "thickness_source": thickness_source,
                "curated_thickness_um": curated_t,
                "lef_thickness_um": lef_thickness,
                "sheet_resistance_ohm_per_sq": sheet_resistance,
                "via_resistance_ohm": via_resistance,
                "resistance_source": resistance_source,
                "conductivity_S_per_m": _conductivity(sheet_resistance, effective_t),
                "agrees": {
                    "thickness_um": thickness_agrees,
                    "sheet_resistance_ohm_per_sq": resistance_agrees,
                    "via_resistance_ohm": via_agrees,
                },
            }
        )

    return conductors

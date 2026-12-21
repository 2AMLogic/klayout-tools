"""Electrical estimates for the ``spiral_inductor`` generator (issue #10068).

The inductance estimate is the *modified Wheeler* expression of Mohan, del
Mar Hershenson, Boyd and Lee, "Simple Accurate Expressions for Planar Spiral
Inductances", IEEE Journal of Solid-State Circuits 34(10), October 1999,
pp. 1419-1424 -- a closed-form fit to measured square, hexagonal and
octagonal spirals, accurate to a few percent over typical planar geometries.
It is a DC, zero-substrate-loss estimate: no parasitic capacitance, no
substrate or eddy loss, no current crowding at the corners.

The series resistance is a sheet-resistance estimate: squares of winding
times the metal's own ``RESISTANCE RPERSQ``, read live from the resolved
PDK install's tech LEF (the field :mod:`klayout_tools.pdk_stackup` also
derives its conductivity from), on both the open_pdks and the IHP-Open-PDK
install layouts. A family's tech-LEF routing-layer names are listed here in
its extraction deck's ``metals`` order; a test keeps the two the same length.
"""

from __future__ import annotations

import glob
import math
import os
from typing import Any

from .gen_spiral_inductor import SpiralRules, polygon_area, polyline_length

MOHAN_REFERENCE = (
    "S. S. Mohan, M. del Mar Hershenson, S. P. Boyd and T. H. Lee, 'Simple "
    "Accurate Expressions for Planar Spiral Inductances', IEEE Journal of "
    "Solid-State Circuits 34(10), October 1999, pp. 1419-1424"
)

#: Modified-Wheeler ``K1``/``K2`` per layout (Mohan et al., 1999).
WHEELER_COEFFICIENTS = {"square": (2.34, 2.75), "octagonal": (2.25, 3.55)}

#: Free-space permeability, in henry per metre.
MU0_H_PER_M = 4.0e-7 * math.pi

_TECH_LEF_CORNER = "nom"

#: Tech-LEF routing-layer names per family, in its extraction deck's
#: ``metals`` order (bottom first), as the installed tech LEFs declare them.
_LEF_METAL_NAMES = {
    "sky130": ("li1", "met1", "met2", "met3", "met4", "met5"),
    "gf180mcu": ("Metal1", "Metal2", "Metal3", "Metal4", "Metal5"),
    "sg13g2": (
        "Metal1",
        "Metal2",
        "Metal3",
        "Metal4",
        "Metal5",
        "TopMetal1",
        "TopMetal2",
    ),
    "sg13cmos5l": ("Metal1", "Metal2", "Metal3", "Metal4", "TopMetal1"),
}

_INDUCTANCE_ASSUMPTIONS = [
    "DC estimate with the winding in free space: no substrate, no ground "
    "plane, no parasitic capacitance, no self-resonance",
    "modified Wheeler fit, accurate to roughly 5-8 percent for square and "
    "octagonal planar spirals; a quarter-turn innermost leg is counted as a "
    "fraction of a turn",
    "outer and inner diameters are measured to the winding's outer and inner "
    "edges, the inner one being the outer diameter less two turns' worth of "
    "width and spacing",
    "the underpass adds no inductance; it is counted in series resistance only",
]

_RESISTANCE_ASSUMPTIONS = [
    "DC sheet-resistance estimate: a metal's tech-LEF RESISTANCE RPERSQ "
    "(the most resistive reading when several tech LEFs declare it) times "
    "the winding's squares, centreline length over width",
    "the via landing's resistance, contact resistance at the terminals and "
    "current crowding at the corners are not modelled",
]


def lef_metal_names(family: str) -> tuple[str, ...]:
    return _LEF_METAL_NAMES[family]


def modified_wheeler_nh(
    shape: str, turns: float, outer_um: float, inner_um: float
) -> float:
    """The modified Wheeler inductance of a planar spiral in nanohenries."""
    k1, k2 = WHEELER_COEFFICIENTS[shape]
    average_m = (outer_um + inner_um) / 2.0 * 1e-6
    fill = (outer_um - inner_um) / (outer_um + inner_um)
    return k1 * MU0_H_PER_M * turns * turns * average_m / (1.0 + k2 * fill) * 1e9


def tech_lefs(libs_ref: str | None) -> list[str]:
    """Tech LEFs of a resolved install: the nominal-corner ones of every
    open_pdks library that ships a ``techlef/`` directory, or the single
    process-named ``lef/*_tech.lef`` of an IHP-Open-PDK install."""
    from .pdk_em import discover_tech_lefs

    if not libs_ref or not os.path.isdir(libs_ref):
        return []
    sources = discover_tech_lefs(libs_ref)
    if sources:
        nominal = [s["tech_lef"] for s in sources if s["corner"] == _TECH_LEF_CORNER]
        return nominal or [s["tech_lef"] for s in sources]
    return sorted(glob.glob(os.path.join(libs_ref, "*", "lef", "*_tech.lef")))


def sheet_resistance_ohm_per_sq(libs_ref: str | None, lef_layer: str) -> dict[str, Any]:
    """``RESISTANCE RPERSQ`` (ohm per square) of routing layer ``lef_layer``
    across a resolved install's tech LEFs: the most resistive reading, the
    files read and whether they agree. ``value`` is ``None`` and ``note``
    set when no tech LEF declares the layer."""
    from .lef_header import parse_lef_header

    readings: list[tuple[str, float]] = []
    for path in tech_lefs(libs_ref):
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        for layer in parse_lef_header(text)["layers"]:
            if layer["name"] == lef_layer and layer["resistance_rpersq"] is not None:
                readings.append((path, layer["resistance_rpersq"]))
    if not readings:
        return {
            "value": None,
            "sources": [],
            "agrees": None,
            "note": (
                f"sheet resistance unavailable: no tech LEF under this "
                f"install's libs.ref declares RESISTANCE RPERSQ for {lef_layer}"
            ),
        }
    value = max(reading for _, reading in readings)
    return {
        "value": value,
        "sources": sorted({path for path, _ in readings}),
        "agrees": all(math.isclose(r, value, abs_tol=1e-9) for _, r in readings),
        "note": None,
    }


def _layer_ref(pair: tuple[int, int]) -> dict[str, Any]:
    return {"layer": pair[0], "datatype": pair[1], "name": None}


def _squares(length_um: float, width_um: float) -> float:
    return length_um / width_um


def inductor_report(
    params: dict[str, Any],
    layout: dict[str, Any],
    rules: SpiralRules,
    family: str,
    winding: int,
    underpass: int,
    libs_ref: str | None,
) -> dict[str, Any]:
    """The response's ``inductor`` block: geometry, the modified-Wheeler
    inductance and the sheet-resistance estimate, with their assumptions."""
    shape, turns = params["shape"], float(params["turns"])
    width, spacing = params["width_um"], params["spacing_um"]
    outer = params["outer_diameter_um"]
    inner = outer - 2.0 * (turns * width + (turns - 1.0) * spacing)
    names = lef_metal_names(family)
    winding_rs = sheet_resistance_ohm_per_sq(libs_ref, names[winding - 1])
    underpass_rs = sheet_resistance_ohm_per_sq(libs_ref, names[underpass - 1])
    length = polyline_length(layout["centreline"])
    underpass_length = layout["via_centre"][1] - layout["minus"][1]
    winding_r = (
        _squares(length, width) * winding_rs["value"]
        if winding_rs["value"] is not None
        else None
    )
    underpass_r = (
        _squares(underpass_length, width) * underpass_rs["value"]
        if underpass_rs["value"] is not None
        else None
    )
    return {
        "shape": shape,
        "turns": turns,
        "outer_diameter_um": outer,
        "inner_diameter_um": inner,
        "width_um": width,
        "spacing_um": spacing,
        "corner_cut_um": layout["corner_cut_um"],
        "innermost_trim_um": layout["innermost_trim_um"],
        "winding_metal_level": winding,
        "underpass_metal_level": underpass,
        "winding_layer": _layer_ref(rules.winding),
        "underpass_layer": _layer_ref(rules.underpass),
        "via_layer": _layer_ref(rules.via),
        "via_cuts_per_side": layout["via_cuts_per_side"],
        "via_cut_um": rules.via_cut_um,
        "centreline_length_um": length,
        "underpass_length_um": underpass_length,
        "winding_area_um2": polygon_area(layout["winding"]),
        "underpass_area_um2": polygon_area(layout["underpass"]),
        "inductance": {
            "method": "modified_wheeler",
            "value_nh": modified_wheeler_nh(shape, turns, outer, inner),
            "k1": WHEELER_COEFFICIENTS[shape][0],
            "k2": WHEELER_COEFFICIENTS[shape][1],
            "reference": MOHAN_REFERENCE,
            "assumptions": _INDUCTANCE_ASSUMPTIONS,
        },
        "series_resistance": {
            "winding_sheet_resistance_ohm_per_sq": winding_rs["value"],
            "underpass_sheet_resistance_ohm_per_sq": underpass_rs["value"],
            "winding_ohm": winding_r,
            "underpass_ohm": underpass_r,
            "total_ohm": (
                winding_r + underpass_r
                if winding_r is not None and underpass_r is not None
                else None
            ),
            "sheet_resistance_sources": sorted(
                set(winding_rs["sources"]) | set(underpass_rs["sources"])
            ),
            "sheet_resistance_agrees": [
                winding_rs["agrees"],
                underpass_rs["agrees"],
            ],
            "note": winding_rs["note"] or underpass_rs["note"],
            "assumptions": _RESISTANCE_ASSUMPTIONS,
        },
    }

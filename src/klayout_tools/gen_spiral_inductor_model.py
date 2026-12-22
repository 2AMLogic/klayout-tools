"""Electrical estimates for the ``spiral_inductor`` generator (issues #10068,
#10069).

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

#: The symmetric winding is estimated half by half: the halves are rectangle
#: spirals, which the published fit does not cover, and it deliberately leaves
#: out their mutual coupling.
_SYMMETRIC_INDUCTANCE_ASSUMPTIONS = [
    _INDUCTANCE_ASSUMPTIONS[0],
    "the modified Wheeler fit approximates each rectangular half-winding "
    "using the coefficients for the selected shape and turns per half",
    "d_out is the mean side length of a nominal rectangle spanning one "
    "half-winding's width and the full cell height down to the terminal edge, "
    "including the space below the winding polygon",
    "d_in is the mean side length after insetting that rectangle on each edge "
    "by width_um + (turns - 1) * (width_um + spacing_um)",
    "value_nh is twice the isolated half-winding estimate for the PLUS-to-MINUS "
    "series path, omitting mutual coupling; half_value_nh is the isolated "
    "PLUS-to-CT half-winding estimate with MINUS open",
    "the inductance estimate omits the bridge, outer leads and tap lead",
]

_SYMMETRIC_RESISTANCE_ASSUMPTIONS = [
    *_RESISTANCE_ASSUMPTIONS[:1],
    "squares are counted along the terminal paths from landing to landing: "
    "both half-windings on the winding metal, both outer leads and the whole "
    "bridge on the metal below; the CT lead is reported on its own",
    "the via landings' resistance, contact resistance at the terminals and "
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
    inductance and the sheet-resistance estimate, each with its assumptions
    and the terminal pair it describes."""
    shape, turns = params["shape"], float(params["turns"])
    width, spacing = params["width_um"], params["spacing_um"]
    outer = params["outer_diameter_um"]
    names = lef_metal_names(family)
    winding_rs = sheet_resistance_ohm_per_sq(libs_ref, names[winding - 1])
    underpass_rs = sheet_resistance_ohm_per_sq(libs_ref, names[underpass - 1])
    report: dict[str, Any] = {
        "topology": layout.get("topology", "single"),
        "shape": shape,
        "turns": turns,
        "outer_diameter_um": outer,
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
        "inductance": {
            "method": "modified_wheeler",
            "k1": WHEELER_COEFFICIENTS[shape][0],
            "k2": WHEELER_COEFFICIENTS[shape][1],
            "reference": MOHAN_REFERENCE,
        },
        "series_resistance": {
            "winding_sheet_resistance_ohm_per_sq": winding_rs["value"],
            "underpass_sheet_resistance_ohm_per_sq": underpass_rs["value"],
            "sheet_resistance_sources": sorted(
                set(winding_rs["sources"]) | set(underpass_rs["sources"])
            ),
            "sheet_resistance_agrees": [
                winding_rs["agrees"],
                underpass_rs["agrees"],
            ],
            "note": winding_rs["note"] or underpass_rs["note"],
        },
    }
    if report["topology"] == "symmetric_ct":
        _describe_symmetric(
            report,
            layout,
            shape,
            turns,
            width,
            winding_rs["value"],
            underpass_rs["value"],
        )
    else:
        _describe_single(
            report,
            layout,
            shape,
            turns,
            width,
            outer,
            winding_rs["value"],
            underpass_rs["value"],
        )
    return report


def _resistance(
    report: dict[str, Any],
    winding_ohm: float | None,
    underpass_ohm: float | None,
    **extra: Any,
) -> float | None:
    """Store the resistance figures; ``total_ohm`` is the PLUS-to-MINUS path."""
    total = (
        winding_ohm + underpass_ohm
        if winding_ohm is not None and underpass_ohm is not None
        else None
    )
    report["series_resistance"].update(
        {
            "winding_ohm": winding_ohm,
            "underpass_ohm": underpass_ohm,
            "total_ohm": total,
            **extra,
        }
    )
    return total


def _ohm(squares: float, sheet: float | None) -> float | None:
    return None if sheet is None else squares * sheet


def _describe_single(
    report: dict[str, Any],
    layout: dict[str, Any],
    shape: str,
    turns: float,
    width: float,
    outer: float,
    winding_sheet: float | None,
    underpass_sheet: float | None,
) -> None:
    """The single-ended reading (issue #10068): one winding, PLUS to MINUS."""
    inner = layout["inner_diameter_um"]
    length = polyline_length(layout["centreline"])
    underpass_length = layout["via_centre"][1] - layout["minus"][1]
    report.update(
        {
            "inner_diameter_um": inner,
            "centreline_length_um": length,
            "underpass_length_um": underpass_length,
            "winding_area_um2": polygon_area(layout["winding"]),
            "underpass_area_um2": polygon_area(layout["underpass"]),
        }
    )
    report["inductance"].update(
        {
            "describes": "PLUS terminal to MINUS terminal: the whole winding",
            "value_nh": modified_wheeler_nh(shape, turns, outer, inner),
            "assumptions": _INDUCTANCE_ASSUMPTIONS,
        }
    )
    _resistance(
        report,
        _ohm(_squares(length, width), winding_sheet),
        _ohm(_squares(underpass_length, width), underpass_sheet),
        describes={"total_ohm": "PLUS terminal to MINUS terminal"},
        assumptions=_RESISTANCE_ASSUMPTIONS,
    )


def _describe_symmetric(
    report: dict[str, Any],
    layout: dict[str, Any],
    shape: str,
    turns: float,
    width: float,
    winding_sheet: float | None,
    underpass_sheet: float | None,
) -> None:
    """The symmetric reading (issue #10069): two equal half-windings in
    series through the centre landing, each estimated on its nominal rectangle.
    ``total_ohm`` is that series path; the tap lead, which only the
    terminal-to-tap path uses, is ``tap_lead_ohm``."""
    segments = layout["segments"]
    half_outer = sum(layout["half_outer_um"]) / 2.0
    half_inner = sum(layout["half_inner_um"]) / 2.0
    half = modified_wheeler_nh(shape, turns, half_outer, half_inner)
    half_length = layout["half_length_um"]
    report.update(
        {
            "inner_diameter_um": half_inner,
            "centreline_length_um": 2 * half_length,
            "half_length_um": half_length,
            "underpass_length_um": 2 * segments["outer_lead_um"]
            + 2 * segments["bridge_um"],
            "segments": segments,
            "landings": {name: list(at) for name, at in layout["landings"].items()},
            "paths": {
                "series": {
                    "length_um": 2 * half_length,
                    "describes": "PLUS terminal to MINUS terminal through the "
                    "centre landing, outer leads and the bridge included; the "
                    "CT lead is not on this path",
                },
                "half": {
                    "length_um": half_length,
                    "describes": "PLUS terminal to the centre landing; the MINUS "
                    "half is its mirror image, the same length. Add "
                    "segments.tap_lead_um to reach the CT terminal",
                },
            },
            "winding_area_um2": sum(polygon_area(o) for o in layout["winding_shapes"]),
            "underpass_area_um2": sum(
                polygon_area(o) for o in layout["underpass_shapes"]
            ),
        }
    )
    report["inductance"].update(
        {
            "describes": "series PLUS-to-MINUS through CT: twice one half-winding "
            "estimated alone",
            "value_nh": 2 * half,
            "half_value_nh": half,
            "turns_per_half": turns,
            "half_outer_diameter_um": half_outer,
            "half_inner_diameter_um": half_inner,
            "assumptions": _SYMMETRIC_INDUCTANCE_ASSUMPTIONS,
        }
    )
    winding_ohm = _ohm(_squares(2 * segments["half_winding_um"], width), winding_sheet)
    underpass_ohm = _ohm(
        _squares(2 * segments["outer_lead_um"] + 2 * segments["bridge_um"], width),
        underpass_sheet,
    )
    tap_ohm = _ohm(_squares(segments["tap_lead_um"], width), winding_sheet)
    total = _resistance(
        report,
        winding_ohm,
        underpass_ohm,
        tap_lead_ohm=tap_ohm,
        describes={
            "total_ohm": "PLUS terminal to MINUS terminal through the centre "
            "landing, leads and bridge included; the CT lead is not on this path",
            "half_ohm": "PLUS terminal to CT terminal (the MINUS half is equal "
            "by symmetry): half the series path plus the CT lead",
            "winding_ohm": "both half-windings on the winding metal, landing to "
            "landing",
            "underpass_ohm": "both outer leads and the whole bridge on the metal below",
            "tap_lead_ohm": "the CT lead on the winding metal, from the centre "
            "landing to the CT terminal",
        },
        assumptions=_SYMMETRIC_RESISTANCE_ASSUMPTIONS,
    )
    report["series_resistance"]["half_ohm"] = (
        None if total is None else total / 2 + (tap_ohm or 0.0)
    )

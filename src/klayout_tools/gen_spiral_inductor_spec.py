"""``spiral_inductor`` registry entry and describe/validate callbacks (issue
#10068).

Split from ``gen.py`` (file-size ratchet) the way ``gen_pdk_cell.py`` holds
``pdk_cell``'s entry: :data:`SPIRAL_INDUCTOR_SPEC` is merged into
``GENERATOR_SPECS`` and the PCell factory lives in
:mod:`klayout_tools.gen_pcells.spiral_inductor`. The callbacks share the
pure geometry of :mod:`~klayout_tools.gen_spiral_inductor` with the PCell,
so what ``ports``/``inductor`` describe is exactly what is drawn.

Device recognition is a per-family table (:data:`_RECOGNITION`) so a further
PDK's convention is one more entry; today only sg13g2's ``inductor2`` is
curated. Every layer and label comes from the deck's own
:class:`~klayout_tools.decks.InductorDevice` entry, never restated here.
"""

from __future__ import annotations

from typing import Any

from .gen_base import GenError
from .gen_spec import _GeneratorSpec
from .gen_spiral_inductor import (
    MAX_TURNS,
    MIN_TURNS,
    SHAPES,
    TURNS_STEP,
    spiral_inductor_layout,
)
from .gen_spiral_inductor_model import inductor_report, lef_metal_names
from .gen_spiral_inductor_mom import film_thickness_um, mom_report, mom_warnings
from .gen_spiral_inductor_rules import check_request


def _ihp_inductor2() -> dict[str, Any]:
    """sg13g2's ``inductor2`` recognition: the deck's marker, pin, pin-label
    and device-text layers with the ``LA``/``LB`` labels and the device text
    its ``inductor2*`` glob accepts."""
    from .decks import get_extraction_deck

    entry = get_extraction_deck("sg13g2").inductors[0]
    return {
        "marker": entry.marker,
        "port_metal": entry.port_metal,
        "windings": entry.windings,
        "pin": entry.pin,
        "pin_label": entry.pin_label,
        "device_text_layer": entry.device_text,
        "device_text": entry.device_text_glob.rstrip("*"),
        "port_a_label": entry.port_a_label,
        "port_b_label": entry.port_b_label,
        "note": (
            "IND marker, LA/LB pins on IND.pin and the 'inductor2' device "
            "text are drawn to sg13g2's ind_derivations.lvs rule; klt extract "
            "then cuts the winding out of the metal stack and extracts it as "
            "a two-terminal `inductor` between the labelled terminal nets"
        ),
    }


#: PDK families whose spiral-inductor recognition this generator can draw.
_RECOGNITION = {"sg13g2": _ihp_inductor2}


def _turns_is_quarter(value: float) -> bool:
    quarters = value / TURNS_STEP
    return abs(quarters - round(quarters)) <= 1e-9


def spiral_inductor_validate(params: dict[str, Any]) -> None:
    if params["shape"] not in SHAPES:
        raise GenError(
            f"generator 'spiral_inductor': params.shape must be one of {list(SHAPES)}"
        )
    turns = params["turns"]
    if not MIN_TURNS <= turns <= MAX_TURNS:
        raise GenError(
            "generator 'spiral_inductor': params.turns must be between "
            f"{MIN_TURNS} and {MAX_TURNS}"
        )
    if not _turns_is_quarter(turns):
        raise GenError(
            f"generator 'spiral_inductor': params.turns {turns!r} must be a "
            f"multiple of {TURNS_STEP} (a quarter turn is one leg of the winding)"
        )
    for name in ("outer_diameter_um", "width_um"):
        if params[name] <= 0:
            raise GenError(f"generator 'spiral_inductor': params.{name} must be > 0")
    if params["spacing_um"] < 0:
        raise GenError("generator 'spiral_inductor': params.spacing_um must be >= 0")


def _recognition_params(family: str) -> dict[str, Any]:
    resolve = _RECOGNITION.get(family)
    if resolve is None:
        raise GenError(
            "generator 'spiral_inductor': params.recognition_marker is only "
            "drawn for PDK families with a curated spiral-inductor recognition "
            f"rule -- {sorted(_RECOGNITION)}, not {family}"
        )
    return resolve()


def spiral_inductor_layer_params(
    pdk_info: dict[str, Any], params: dict[str, Any]
) -> dict[str, Any]:
    """Hidden PCell params: the three drawing layers, the via landing's deck
    constants, and the recognition layers and labels when requested."""
    import klayout.db as kdb

    from .gen_layer_params import pdk_family

    family = pdk_family(pdk_info["variant"])
    rules, _, _ = check_request(family, params)
    # KLayout logs errors raised inside produce_impl and can write an empty cell.
    spiral_inductor_layout(params, rules)
    hidden: dict[str, Any] = {
        "winding_layer": kdb.LayerInfo(*rules.winding),
        "underpass_layer": kdb.LayerInfo(*rules.underpass),
        "via_layer": kdb.LayerInfo(*rules.via),
        "via_cut_um": rules.via_cut_um,
        "via_space_um": rules.via_space_um,
        "via_enclosure_um": rules.via_enclosure_um,
        "grid_um": rules.grid_um,
        "recognition": False,
        "marker_layer": kdb.LayerInfo(0, 0),
        "pin_layer": kdb.LayerInfo(0, 0),
        "pin_label_layer": kdb.LayerInfo(0, 0),
        "device_text_layer": kdb.LayerInfo(0, 0),
        "device_text": "",
        "port_a_label": "",
        "port_b_label": "",
    }
    if params["recognition_marker"]:
        recognition = _recognition_params(family)
        if (
            rules.winding != recognition["port_metal"]
            or rules.underpass not in recognition["windings"]
        ):
            raise GenError(
                f"generator 'spiral_inductor': {family} recognition_marker requires "
                "the TopMetal2 winding and TopMetal1 underpass"
            )
        hidden.update(
            {
                "recognition": True,
                "marker_layer": kdb.LayerInfo(*recognition["marker"]),
                "pin_layer": kdb.LayerInfo(*recognition["pin"]),
                "pin_label_layer": kdb.LayerInfo(*recognition["pin_label"]),
                "device_text_layer": kdb.LayerInfo(*recognition["device_text_layer"]),
                "device_text": recognition["device_text"],
                "port_a_label": recognition["port_a_label"],
                "port_b_label": recognition["port_b_label"],
            }
        )
    return hidden


def _port(name: str, layer: tuple[int, int], at: tuple[float, float], width: float):
    return {
        "name": name,
        "net": None,
        "layer": {"layer": layer[0], "datatype": layer[1], "name": None},
        "x_um": at[0],
        "y_um": at[1],
        "width_um": width,
        "direction_deg": 270,
    }


def spiral_inductor_describe(
    params: dict[str, Any], dbu: float, pdk_info: dict[str, Any]
) -> dict[str, Any]:
    from .gen_layer_params import pdk_family

    family = pdk_family(pdk_info["variant"])
    rules, winding, underpass = check_request(family, params)
    layout = spiral_inductor_layout(params, rules)
    width = params["width_um"]
    notes = [
        "PLUS is the outer end of the winding; the inner end lands on a "
        f"{layout['via_cuts_per_side']}x{layout['via_cuts_per_side']} via array "
        "to the underpass, which runs straight down under the winding to MINUS "
        "on the metal level below",
        "both terminals end on the cell's bottom edge; centreline pitch is "
        "width_um + spacing_um",
    ]
    if layout["innermost_trim_um"]:
        notes.append(
            "octagonal winding: the innermost leg is shortened by "
            f"{layout['innermost_trim_um']:g} um so its end keeps spacing_um "
            "from the enclosing turn's 45-degree corner"
        )
    if params["recognition_marker"]:
        notes.append(_recognition_params(family)["note"])
    libs_ref = pdk_info["assets"].get("libs_ref")
    inductor = inductor_report(
        params, layout, rules, family, winding, underpass, libs_ref
    )
    thickness = film_thickness_um(libs_ref, lef_metal_names(family)[winding - 1])
    inductor["mom"] = mom_report(params, layout, rules.grid_um, thickness)
    return {
        "device_count": 1,
        "ports": [
            _port("PLUS", rules.winding, layout["plus"], width),
            _port("MINUS", rules.underpass, layout["minus"], width),
        ],
        "drc_hints": {
            "min_spacing_um": params["spacing_um"],
            "matched_group_id": None,
            "snapped_to_grid": False,
            "notes": notes,
        },
        "warnings": mom_warnings(inductor["mom"]),
        "inductor": inductor,
    }


SPIRAL_INDUCTOR_SPEC = _GeneratorSpec(
    name="spiral_inductor",
    summary=(
        "Single-ended planar spiral inductor: a constant-width square or "
        "octagonal winding on the PDK's top metal from the PLUS terminal "
        "inward, its inner end landing on a multi-cut via to a MINUS underpass "
        "one metal below. Reports the modified-Wheeler inductance and a "
        "sheet-resistance estimate, and optionally draws sg13g2's inductor2 "
        "recognition shapes (issue #10068)."
    ),
    dbu=0.001,
    validate=spiral_inductor_validate,
    describe=spiral_inductor_describe,
    layer_params=spiral_inductor_layer_params,
)

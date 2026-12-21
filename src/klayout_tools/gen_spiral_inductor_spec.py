"""``spiral_inductor`` registry entry and describe/validate callbacks (issue
#10068).

Split from ``gen.py`` (file-size ratchet) the way ``gen_pdk_cell.py`` holds
``pdk_cell``'s entry: :data:`SPIRAL_INDUCTOR_SPEC` is merged into
``GENERATOR_SPECS`` and the PCell factory lives in
:mod:`klayout_tools.gen_pcells.spiral_inductor`. The callbacks share the
pure geometry of :mod:`~klayout_tools.gen_spiral_inductor` with the PCell,
so what ``ports``/``inductor`` describe is exactly what is drawn.

``topology`` picks the winding (issue #10069): ``single`` (the default, issue
#10068) or the symmetric centre-tapped ``symmetric_ct`` -- ``differential`` is
accepted for it -- with ``PLUS``/``MINUS``/``CT`` ports.

Device recognition is a per-family, per-topology table (:data:`_RECOGNITION`)
so a further PDK's convention is one more entry; today only sg13g2 is
curated, ``inductor2`` for the single-ended winding and ``inductor3`` for the
symmetric one. Every layer and label comes from the deck's own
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
from .gen_spiral_inductor_rules import check_request, shield_pattern
from .gen_spiral_inductor_symmetric import (
    TOPOLOGIES,
    TOPOLOGY_ALIASES,
)


def is_symmetric(params: dict[str, Any]) -> bool:
    return params["topology"] == "symmetric_ct"


def _ihp_layers(entry: Any) -> dict[str, Any]:
    """The recognition layers both IHP families share, from the deck."""
    return {
        "marker": entry.marker,
        "pin": entry.pin,
        "pin_label": entry.pin_label,
        "device_text_layer": entry.device_text,
        "device_text": entry.device_text_glob.rstrip("*"),
    }


def _ihp_inductor2() -> dict[str, Any]:
    """sg13g2's ``inductor2`` recognition: the deck's layers, the ``LA``/``LB``
    labels and the metal each terminal must leave on -- ``ind_connections.lvs``
    connects a pin on TopMetal2, and ``MINUS`` reaches it through its
    TopMetal2 pad, so its lead may be on either winding layer."""
    from .decks import get_extraction_deck

    entry = get_extraction_deck("sg13g2").inductors[0]
    return {
        **_ihp_layers(entry),
        "port_a_label": entry.port_a_label,
        "port_b_label": entry.port_b_label,
        "port_ct_label": "",
        "terminal_layers": ((entry.port_metal,), entry.windings),
        "requirement": "the TopMetal2 winding and TopMetal1 underpass",
        "note": (
            "IND marker, LA/LB pins on IND.pin and the 'inductor2' device "
            "text are drawn to sg13g2's ind_derivations.lvs rule; klt extract "
            "then cuts the winding out of the metal stack and extracts it as "
            "a two-terminal `inductor` between the labelled terminal nets"
        ),
    }


def _ihp_inductor3() -> dict[str, Any]:
    """sg13g2's ``inductor3`` recognition for the symmetric winding: the deck's
    layers, the ``LA``/``LB``/``LC`` labels and the metal each terminal must
    leave on (``ind_la_tm1``, ``ind_lb_tm1`` and ``ind_lc_tm2``)."""
    from .decks import get_extraction_deck

    entry = get_extraction_deck("sg13g2").inductors[1]
    return {
        **_ihp_layers(entry),
        "port_a_label": entry.port_a_label,
        "port_b_label": entry.port_b_label,
        "port_ct_label": entry.centre_tap_label,
        # Each terminal's lead must be on its own restricted layer; a deck
        # entry that leaves one unrestricted accepts any winding layer.
        "terminal_layers": tuple(
            (metal,) if metal is not None else entry.windings
            for metal in entry.port_metals
        ),
        "requirement": "the TopMetal2 winding and TopMetal1 underpass",
        "note": (
            "IND marker, LA/LB/LC pins on IND.pin and the 'inductor3' device "
            "text are drawn to sg13g2's ind_derivations.lvs rule; klt extract "
            "then cuts the winding out of the metal stack and extracts it as a "
            "three-terminal `inductor3` (A = PLUS, B = MINUS, C = CT) between "
            "the labelled terminal nets"
        ),
    }


#: PDK families whose spiral-inductor recognition this generator can draw,
#: per topology.
_RECOGNITION = {"sg13g2": {"single": _ihp_inductor2, "symmetric_ct": _ihp_inductor3}}


def _turns_is_quarter(value: float) -> bool:
    quarters = value / TURNS_STEP
    return abs(quarters - round(quarters)) <= 1e-9


def spiral_inductor_validate(params: dict[str, Any]) -> None:
    topology = TOPOLOGY_ALIASES.get(params["topology"], params["topology"])
    if topology not in TOPOLOGIES:
        raise GenError(
            f"generator 'spiral_inductor': params.topology must be one of "
            f"{list(TOPOLOGIES)} ('differential' is accepted for 'symmetric_ct')"
        )
    # Every later reader sees the canonical spelling.
    params["topology"] = topology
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


def _recognition_params(family: str, topology: str) -> dict[str, Any]:
    resolve = _RECOGNITION.get(family)
    if resolve is None:
        raise GenError(
            "generator 'spiral_inductor': params.recognition_marker is only "
            "drawn for PDK families with a curated spiral-inductor recognition "
            f"rule -- {sorted(_RECOGNITION)}, not {family}"
        )
    return resolve[topology]()


def spiral_inductor_layer_params(
    pdk_info: dict[str, Any], params: dict[str, Any]
) -> dict[str, Any]:
    """Hidden PCell params: the three drawing layers, the via landing's deck
    constants, and the recognition layers and labels when requested."""
    import klayout.db as kdb

    from .gen_layer_params import pdk_family

    family = pdk_family(pdk_info["variant"])
    rules, _, _ = check_request(pdk_info["variant"], params)
    # KLayout logs errors raised inside produce_impl and can write an empty cell.
    spiral_inductor_layout(params, rules)
    hidden: dict[str, Any] = {
        "winding_layer": kdb.LayerInfo(*rules.winding),
        "underpass_layer": kdb.LayerInfo(*rules.underpass),
        "via_layer": kdb.LayerInfo(*rules.via),
        "via_cut_um": rules.via_cut_um,
        "via_space_um": rules.via_space_um,
        "via_large_array_space_um": rules.via_large_array_space_um,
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
        "port_ct_label": "",
    }
    if params.get("shield"):
        layer, pattern = shield_pattern(family, params["outer_diameter_um"])
        hidden.update(
            shield_layer=kdb.LayerInfo(*layer),
            shield_grid_um=pattern.grid_um,
            shield_side_steps=pattern.side,
            shield_width_steps=pattern.width,
            shield_gap_steps=pattern.gap,
        )
    if params["recognition_marker"]:
        recognition = _recognition_params(family, params["topology"])
        # The metal each terminal's lead leaves on, in port order.
        terminal_layers = (
            (rules.underpass, rules.underpass, rules.winding)
            if (is_symmetric(params))
            else (rules.winding, rules.underpass)
        )
        if any(
            layer not in allowed
            for layer, allowed in zip(
                terminal_layers, recognition["terminal_layers"], strict=True
            )
        ):
            raise GenError(
                f"generator 'spiral_inductor': {family} recognition_marker requires "
                f"{recognition['requirement']}"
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
                "port_ct_label": recognition["port_ct_label"],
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
    rules, winding, underpass = check_request(pdk_info["variant"], params)
    layout = spiral_inductor_layout(params, rules)
    width = params["width_um"]
    symmetric = is_symmetric(params)
    count = layout["via_cuts_per_side"]
    notes = [
        (
            "PLUS and MINUS are the outer ends of two mirror-image "
            f"half-windings, each landing on a {count}x{count} via array to a "
            "lead on the metal level below; their inner ends land on the same "
            "arrays to an underpass bridge, whose midpoint is the CT landing; "
            "CT leaves on the winding metal down the channel between the halves"
            if symmetric
            else "PLUS is the outer end of the winding; the inner end lands on a "
            f"{count}x{count} via array "
            "to the underpass, which runs straight down under the winding to "
            "MINUS on the metal level below"
        ),
        "all three terminals end on the cell's bottom edge; turns counts "
        "quarter turns of one half-winding; centreline pitch is width_um + "
        "spacing_um"
        if symmetric
        else "both terminals end on the cell's bottom edge; centreline pitch is "
        "width_um + spacing_um",
    ]
    if layout["innermost_trim_um"]:
        notes.append(
            "octagonal winding: the innermost leg is shortened by "
            f"{layout['innermost_trim_um']:g} um so its end keeps spacing_um "
            "from the enclosing turn's 45-degree corner"
        )
    if params["recognition_marker"]:
        notes.append(_recognition_params(family, params["topology"])["note"])
    libs_ref = pdk_info["assets"].get("libs_ref")
    inductor = inductor_report(
        params, layout, rules, family, winding, underpass, libs_ref
    )
    thickness = film_thickness_um(pdk_info, lef_metal_names(family)[winding - 1])
    inductor["mom"] = mom_report(params, layout, rules.grid_um, thickness)
    ports = [
        _port(
            "PLUS",
            rules.underpass if symmetric else rules.winding,
            layout["plus"],
            width,
        ),
        _port("MINUS", rules.underpass, layout["minus"], width),
    ]
    if symmetric:
        ports.append(_port("CT", rules.winding, layout["ct"], width))
    min_spacing_um = params["spacing_um"]
    if params.get("shield"):
        layer, pattern = shield_pattern(family, params["outer_diameter_um"])
        ports.append(
            _port("SHIELD", layer, pattern.port, pattern.width * pattern.grid_um)
        )
        min_spacing_um = min(min_spacing_um, pattern.gap * pattern.grid_um)
        notes.append(
            "Bottom-metal shield fingers share a single SHIELD port. "
            "The winding estimates omit the shield."
        )
    return {
        "device_count": 1,
        "ports": ports,
        "drc_hints": {
            "min_spacing_um": min_spacing_um,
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
        "Planar spiral inductor: a constant-width square or octagonal winding "
        "on the PDK's top metal, single-ended (PLUS to a MINUS underpass one "
        "metal below, issue #10068) or symmetric centre-tapped (PLUS, MINUS "
        "and CT, issue #10069). Reports the modified-Wheeler inductance and a "
        "sheet-resistance estimate, and optionally draws sg13g2's inductor2 or "
        "inductor3 recognition shapes and a bottom-metal patterned ground shield."
    ),
    dbu=0.001,
    validate=spiral_inductor_validate,
    describe=spiral_inductor_describe,
    layer_params=spiral_inductor_layer_params,
)

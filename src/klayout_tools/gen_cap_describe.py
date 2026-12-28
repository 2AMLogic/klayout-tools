"""``cap_array``'s ``validate``/``describe`` pair (issues #1117, #8882).

Split out of :mod:`klayout_tools.gen_describe` (file-size ratchet) when
issue #8882 added the gf180mcuD separate-plate bank; ``gen_describe``
re-exports ``_cap_array_validate``/``_cap_array_describe``, so ``gen``'s
``from .gen_describe import _cap_array_validate, ...`` keeps working (the
``gen_snap.py`` pattern). :func:`validate_cap_sites` /
:func:`cap_sites_default_num` are the ``params.sites`` request checks and
:func:`cap_bank_ports` the separate-plate bank's two terminals.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_int
from .gen_base import (
    MIN_SAME_LAYER_SPACING_UM,
    RING_SIDE_DIRECTIONS,
    GenError,
)
from .gen_cap_bank import cap_bank_geometry
from .gen_cap_unit import cap_top_contact_array, cap_top_contact_warnings
from .gen_layer_params import (
    _PDK_CAP_STACK_GEOMETRY_UM,
    PDK_ROLE_LAYERS,
    UNIT_MIN_W_UM,
    _cap_family_layers,
    _cap_geometry_min_um,
    _check_cap_parallel_supported,
    _check_cap_stack_supported,
    pdk_family,
)
from .gen_snap import _grid_snapped

Site = tuple[int, int]
_MAX_SITE_GRID = 4096


def cap_sites_default_num(raw_params: dict[str, Any], resolved: dict[str, Any]) -> None:
    """Default ``num`` to the site count when ``sites`` is given.

    ``num`` (4) defaults to a row. A request that lists ``sites`` and says
    nothing about ``num`` means one unit per site; an explicit conflicting
    value is left for :func:`validate_cap_sites` to reject."""
    sites = resolved.get("sites") or []
    if sites and "num" not in raw_params:
        resolved["num"] = len(sites)


def _parse_sites(raw: list[Any]) -> set[Site]:
    sites: set[Site] = set()
    for index, entry in enumerate(raw):
        where = f"params.sites[{index}]"
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise GenError(
                f"generator 'cap_array': {where} must be a [column, row] pair "
                f"(got {entry!r})"
            )
        col, row = entry
        if not (is_int(col) and is_int(row)) or col < 0 or row < 0:
            raise GenError(
                f"generator 'cap_array': {where} must hold two non-negative "
                f"integers (got {entry!r})"
            )
        if (col, row) in sites:
            raise GenError(
                f"generator 'cap_array': params.sites lists site "
                f"[{col}, {row}] more than once"
            )
        sites.add((col, row))
    return sites


def validate_cap_sites(params: dict[str, Any]) -> None:
    """Request-shape checks for ``params.sites`` (PDK-agnostic, like the rest
    of ``_cap_array_validate``); a no-op when no sites are listed."""
    sites = params.get("sites") or []
    if not sites:
        return
    if params.get("connect", "independent") != "parallel":
        raise GenError(
            "generator 'cap_array': params.sites only applies to connect='parallel'"
        )
    if params.get("stack", 1) != 1:
        raise GenError("generator 'cap_array': params.sites requires stack=1")
    parsed = _parse_sites(sites)
    cols, rows = zip(*parsed, strict=True)
    if (max(cols) - min(cols) + 1) * (max(rows) - min(rows) + 1) > _MAX_SITE_GRID:
        raise GenError(
            f"generator 'cap_array': params.sites bounding grid may contain "
            f"at most {_MAX_SITE_GRID} positions, including vacancies"
        )
    count = len(parsed)
    if params["num"] != count:
        raise GenError(
            f"generator 'cap_array': params.num={params['num']} disagrees with "
            f"the {count} site(s) listed in params.sites -- omit num or set it "
            "to the site count"
        )


def _cap_array_validate(params: dict[str, Any]) -> None:
    if params["plate_w_um"] < UNIT_MIN_W_UM:
        raise GenError(
            f"generator 'cap_array': params.plate_w_um must be >= {UNIT_MIN_W_UM}"
        )
    if params["plate_h_um"] < UNIT_MIN_W_UM:
        raise GenError(
            f"generator 'cap_array': params.plate_h_um must be >= {UNIT_MIN_W_UM}"
        )
    if params["spacing_um"] < 0:
        raise GenError("generator 'cap_array': params.spacing_um must be >= 0")
    if params["num"] < 1:
        raise GenError("generator 'cap_array': params.num must be >= 1")
    if params["connect"] not in ("independent", "parallel"):
        raise GenError(
            "generator 'cap_array': params.connect must be 'independent' or 'parallel'"
        )
    if params["stack"] not in (1, 2):
        raise GenError("generator 'cap_array': params.stack must be 1 or 2")
    pitch = params["top_via_pitch_um"]
    if pitch < 0:
        raise GenError("generator 'cap_array': params.top_via_pitch_um must be >= 0")
    if pitch > 0 and params["connect"] != "parallel":
        raise GenError(
            "generator 'cap_array': params.top_via_pitch_um only applies to "
            "connect='parallel'"
        )
    validate_cap_sites(params)


def _vacant_regions(info: dict[str, Any]) -> list[dict[str, float]]:
    """Report each unused Metal4 footprint in the validated site grid, row-major."""
    occupied = {(c["col"], c["row"]) for c in info["cells"]}
    cols, rows = zip(*occupied, strict=True)
    ncols, nrows = max(cols) + 1, max(rows) + 1
    width, height = info["unit"]["total_w_um"], info["unit"]["total_h_um"]
    pitch_x, pitch_y = info["pitch_um"], height + info["spacing_um"]
    return [
        {
            "x0_um": round(col * pitch_x, 6),
            "y0_um": round(row * pitch_y, 6),
            "x1_um": round(col * pitch_x + width, 6),
            "y1_um": round(row * pitch_y + height, 6),
        }
        for row in range(nrows)
        for col in range(ncols)
        if (col, row) not in occupied
    ]


def _spacing_widened_reason(is_bank: bool, unit: dict[str, Any]) -> str:
    """Which rule raised the drawn unit spacing above the requested one."""
    if is_bank:
        return "to fit the Metal5 trunks and clearance on grid"
    if unit["min_spacing_um"] > 0.0:
        return (
            "to keep neighbouring units' top-contact metal at the PDK's "
            "minimum TopMetal1 space (TM1.b)"
        )
    return (
        "-- this PDK family's own minimum MiM capacitor spacing rule "
        "(gf180mcu's mim.space.1, between the oversized virtual bottom plates "
        "of adjacent units) binds above the requested value"
    )


def _cap_array_describe(
    params: dict[str, Any], dbu: float, pdk_info: dict[str, Any]
) -> dict[str, Any]:
    from .gen import _cap_array_layout

    family = pdk_family(pdk_info["variant"])
    layers = _cap_family_layers(family)
    _check_cap_stack_supported(family, params)
    _check_cap_parallel_supported(pdk_info["variant"], family, params)
    floors = _cap_geometry_min_um(family)
    bank_geometry = (
        cap_bank_geometry(pdk_info["variant"], params["stack"])
        if params["connect"] == "parallel"
        else None
    )
    info = _cap_array_layout(
        params["plate_w_um"],
        params["plate_h_um"],
        params["spacing_um"],
        params["num"],
        floors["cap_top_via_metal_min_w_um"],
        floors["cap_top_via_min_w_um"],
        floors["cap_bottom_plate_margin_min_um"],
        floors["cap_min_spacing_um"],
        params["connect"],
        params["top_via_pitch_um"],
        params["stack"],
        _PDK_CAP_STACK_GEOMETRY_UM.get(family),
        floors["cap_top_escape_clearance_min_um"],
        params.get("sites") or [],
        bank_geometry,
        cap_top_contact_array(family),
    )
    unit = info["unit"]
    bottom_pair = layers["cap_bottom_plate"]
    assert bottom_pair is not None  # guaranteed by _cap_family_layers
    bottom_layer = {"layer": bottom_pair[0], "datatype": bottom_pair[1], "name": None}
    # The top-plate port reports the via's own landing-metal layer (`met4`)
    # when one is configured -- the terminal a downstream router would
    # actually connect to -- falling back to the bare top-plate mark
    # (`capm`) layer for a family that declares plates but no top-plate via
    # (see `_cap_family_layers`'s docstring; not exercised by sky130 today).
    top_via_metal_pair = layers["cap_top_via_metal"] or layers["cap_top_plate"]
    assert top_via_metal_pair is not None  # guaranteed by _cap_family_layers
    top_layer = {
        "layer": top_via_metal_pair[0],
        "datatype": top_via_metal_pair[1],
        "name": None,
    }
    # Read straight off the landing pad `_cap_unit_layout` actually sized
    # (issues #1455/#1555) rather than recomputing its sizing rule here, so a
    # reported `C<i>_TOP` port width can never drift from the shape on the
    # layout as more per-family floors (via size, landing-pad width) are
    # added to :data:`_PDK_CAP_GEOMETRY_MIN_UM`.
    has_top_via_metal = layers["cap_top_via_metal"] is not None
    top_port_width_um = (
        unit["top_pad_w_um"] if has_top_via_metal else params["plate_w_um"]
    )

    notes = []
    ports = []
    parallel = info.get("parallel")
    stack = info.get("stack")
    bank = info.get("bank")
    vacant = _vacant_regions(info) if bank is not None and params.get("sites") else []
    if bank is not None:
        ports.extend(cap_bank_ports(bank, top_layer))
        notes.append(
            f"connect='parallel': {params['num']} unit(s) keep one bottom "
            "plate each; every plate's south-ring via reaches the C_BOT "
            "network and every top-plate via grid the C_TOP network, both on "
            "the landing metal (ports C_BOT/C_TOP)"
        )
        if vacant:
            notes.append(
                f"{len(vacant)} site(s) left vacant by "
                "params.sites carry no bank geometry and are reported in "
                "navigable_regions"
            )
    elif stack is not None:
        # Stacked bank (issue #3332): the outer plates (met3 + met5, tied
        # outside the footprint) and the shared met4 middle plate.
        outer_pair = PDK_ROLE_LAYERS[family]["cap2_top_via_metal"]
        assert outer_pair is not None  # guaranteed by _check_cap_stack_supported
        ports.append(
            {
                "name": "C_OUTER",
                "net": None,
                "layer": {
                    "layer": outer_pair[0],
                    "datatype": outer_pair[1],
                    "name": None,
                },
                "x_um": stack["outer_xy"][0],
                "y_um": stack["outer_xy"][1],
                "width_um": stack["outer_pad_w_um"],
                "direction_deg": RING_SIDE_DIRECTIONS["S"],
            }
        )
        ports.append(
            {
                "name": "C_MID",
                "net": None,
                "layer": top_layer,
                "x_um": stack["mid_xy"][0],
                "y_um": stack["mid_xy"][1],
                "width_um": stack["mid_pad_w_um"],
                "direction_deg": RING_SIDE_DIRECTIONS["N"],
            }
        )
        notes.append(
            f"stack=2: {params['num']} unit(s) with the met3/capm and "
            "met4/capm2 MiM levels over one footprint; the outer plates "
            "(met3 + met5) are strapped outside the footprint (port C_OUTER) "
            "and met4 is the shared middle plate (port C_MID)"
        )
    elif parallel is not None:
        # One bank, one device: exactly two terminals (issue #3022).
        ports.append(
            {
                "name": "C_BOT",
                "net": None,
                "layer": bottom_layer,
                "x_um": parallel["bot_xy"][0],
                "y_um": parallel["bot_xy"][1],
                "width_um": parallel["total_h_um"],
                "direction_deg": 180,
            }
        )
        ports.append(
            {
                "name": "C_TOP",
                "net": None,
                "layer": top_layer,
                "x_um": parallel["top_escape_xy"][0],
                "y_um": parallel["top_escape_xy"][1],
                "width_um": parallel["top_pad_w_um"],
                "direction_deg": RING_SIDE_DIRECTIONS["N"],
            }
        )
        notes.append(
            f"connect='parallel': {params['num']} unit(s) share one bottom "
            f"plate, each top plate carries {parallel['vias_per_unit']} "
            "top-plate via(s), and all are strapped into one capacitor "
            "(ports C_BOT/C_TOP)"
        )
    banked = parallel is not None or bank is not None
    for c in [] if banked else info["cells"]:
        idx = c["idx"]
        bot_xy = unit["bot_xy"]
        ports.append(
            {
                "name": f"C{idx}_BOT",
                "net": None,
                "layer": bottom_layer,
                "x_um": c["x0_um"] + bot_xy[0],
                "y_um": c["y0_um"] + bot_xy[1],
                "width_um": unit["total_h_um"],
                "direction_deg": 180,
            }
        )
        if has_top_via_metal:
            # Escape port (issue #1494): the landing pad past the bottom
            # plate's own bbox (`_cap_unit_layout`'s `top_escape_xy`), not
            # the interior centre directly over the bottom plate -- a via
            # stack landed here can step down through the family's own
            # metal/via stack without ever crossing the bottom plate's
            # footprint. It faces due north out of the unit cell, so
            # `direction_deg` is now the same geometrically-derived value
            # `RING_SIDE_DIRECTIONS["N"]` reports for an edge-side port, not
            # a fixed placeholder.
            top_xy = unit["top_escape_xy"]
            direction_deg = RING_SIDE_DIRECTIONS["N"]
        else:
            # No top-plate-via-metal layer configured for this family (not
            # exercised by any currently-supported family -- see
            # `_cap_family_layers`'s docstring): fall back to the legacy
            # interior centre, since there is no landing-metal layer to
            # escape on. There is no single geometrically-correct outward
            # direction for an interior point, so this reports a fixed
            # value, mirroring `mos_array`'s interior gate-contact port
            # (`_mos_unit_layout`'s own `g_xy`, always `270`).
            top_xy = unit["top_xy"]
            direction_deg = 90
            notes.append(
                f"C{idx}_TOP is reported at the unit's interior centre, "
                "directly over the bottom plate -- this PDK family has no "
                "top-plate-via-metal layer to draw a routable escape pad "
                "on; a via stack landed here may short the two plates "
                "together"
            )
        ports.append(
            {
                "name": f"C{idx}_TOP",
                "net": None,
                "layer": top_layer,
                "x_um": c["x0_um"] + top_xy[0],
                "y_um": c["y0_um"] + top_xy[1],
                "width_um": top_port_width_um,
                "direction_deg": direction_deg,
            }
        )

    # The effective spacing actually drawn -- the requested `spacing_um`,
    # floored under this family's own minimum (issue #1555; only gf180mcu
    # sets one today, so every other family's effective spacing is exactly
    # what was asked for).
    effective_spacing_um = info["spacing_um"]
    if effective_spacing_um > params["spacing_um"]:
        reason = _spacing_widened_reason(bank is not None, unit)
        notes.append(
            f"spacing_um was widened from {params['spacing_um']}um to "
            f"{effective_spacing_um}um {reason}"
        )
    elif 0 <= effective_spacing_um < MIN_SAME_LAYER_SPACING_UM:
        notes.append(
            "spacing_um is below the recommended "
            f"{MIN_SAME_LAYER_SPACING_UM}um margin -- may violate the target "
            "PDK's minimum same-layer spacing rule"
        )

    snapped = _grid_snapped(
        dbu, params["plate_w_um"], params["plate_h_um"], params["spacing_um"]
    )

    # #2638: same split as `_res_array_describe`'s own -- `min_spacing_um`
    # above is the *intra-array* inter-unit pitch actually drawn (caller's
    # choice, deliberately widened on a `num: 2` request meant to open a span
    # for other blocks); `foreign_clearance_um` is the clearance this block
    # needs from *unrelated* geometry, bounded by this family's own MiM
    # spacing rule (gf180mcu's `mim.space.1`) floored under the generic
    # same-layer margin every other generator reports.
    foreign_clearance_um = max(MIN_SAME_LAYER_SPACING_UM, floors["cap_min_spacing_um"])

    described: dict[str, Any] = {
        "device_count": (2 if stack is not None else 1 if banked else params["num"]),
        "ports": ports,
        "navigable_regions": vacant,
        "drc_hints": {
            "min_spacing_um": effective_spacing_um,
            "foreign_clearance_um": foreign_clearance_um,
            "matched_group_id": f"cap_array:{params['num']}",
            "snapped_to_grid": snapped,
            "notes": notes,
        },
        "warnings": (
            ["one or more dimensions were rounded to the technology grid"]
            if snapped
            else []
        )
        + cap_top_contact_warnings(family, params["plate_w_um"], params["plate_h_um"]),
    }
    if banked:
        described["expected"] = _cap_parallel_expected(family, params)
    return described


def _cap_parallel_expected(family: str, params: dict[str, Any]) -> dict[str, Any]:
    """Expected extracted capacitance (issue #3022) of a ``connect='parallel'``
    bank: ``num x (area_cap * W * H + perim_cap * 2 * (W + H))`` from the
    family's extraction-deck :class:`~klayout_tools.decks.CapacitorDevice`
    -- the same two-term law ``klt extract`` applies to each top plate."""
    from .decks import get_extraction_deck

    caps = get_extraction_deck(family).capacitors
    cap = caps[0]
    w, h = params["plate_w_um"], params["plate_h_um"]
    unit_f = cap.area_cap_f_um2 * w * h + cap.perim_cap_f_um * 2.0 * (w + h)
    if params["stack"] == 2:
        # Both MiM levels, each `num` units, between the same two nets.
        cap2 = caps[1]
        unit2_f = cap2.area_cap_f_um2 * w * h + cap2.perim_cap_f_um * 2.0 * (w + h)
        return {
            "capacitance_f": (unit_f + unit2_f) * params["num"],
            "unit_capacitance_f": unit_f + unit2_f,
            "device_class": cap.name,
            "area_cap_f_um2": cap.area_cap_f_um2,
            "perim_cap_f_um": cap.perim_cap_f_um,
            "levels": [
                {"device_class": c.name, "unit_capacitance_f": u}
                for c, u in ((cap, unit_f), (cap2, unit2_f))
            ],
        }
    return {
        "capacitance_f": unit_f * params["num"],
        "unit_capacitance_f": unit_f,
        "device_class": cap.name,
        "area_cap_f_um2": cap.area_cap_f_um2,
        "perim_cap_f_um": cap.perim_cap_f_um,
    }


def cap_bank_ports(
    bank: dict[str, Any], metal_layer: dict[str, Any]
) -> list[dict[str, Any]]:
    """``C_BOT`` / ``C_TOP`` at the two landing pads, both on the landing
    metal -- the bank's only two terminals."""
    return [
        {
            "name": "C_BOT",
            "net": None,
            "layer": dict(metal_layer),
            "x_um": bank["bot_xy"][0],
            "y_um": bank["bot_xy"][1],
            "width_um": bank["bot_pad_w_um"],
            "direction_deg": RING_SIDE_DIRECTIONS["S"],
        },
        {
            "name": "C_TOP",
            "net": None,
            "layer": dict(metal_layer),
            "x_um": bank["top_escape_xy"][0],
            "y_um": bank["top_escape_xy"][1],
            "width_um": bank["top_pad_w_um"],
            "direction_deg": RING_SIDE_DIRECTIONS["N"],
        },
    ]

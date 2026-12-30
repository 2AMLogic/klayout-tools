"""``diff_pair`` request validation and report description.

Split out of ``gen_describe.py`` (file-size ratchet), which re-exports the
moved names so ``gen``'s ``from .gen_describe import _diff_pair_validate,
_diff_pair_describe`` keeps working -- the same pattern ``gen_snap.py``
established. This module imports its ``gen``/``gen_layer_params``/
``gen_diff_pair`` dependencies lazily inside function bodies (never at
module scope), so ``gen`` can import this module at top level without an
import cycle -- and must not import ``gen_describe`` at module scope for
the same reason in reverse.

The strap additions (issue #5557) live here because this is where a
``diff_pair`` request is validated and its report built: ``strap_splits``
requires ``gate_contact`` (the gate strap lands on the gate pads' local
metal -- bare-poly gates have nothing to strap onto) and a device width at
least :data:`~klayout_tools.gen_diff_pair_strap.STRAP_CHANNEL_MIN_W_UM`
(the narrow-device floor, issue #8610 -- at or above the older
``STRAP_MIN_W_UM`` the S/D tracks sit inside the pads, below it they ride a
channel under them); with the strap active the report carries exactly one
``Q1_S``-style port triple per device, positioned on the drawn strap rails,
instead of one triple per sub-instance.
"""

from __future__ import annotations

from typing import Any


def _validate_strap_params(params: dict[str, Any]) -> None:
    from .gen_base import GenError
    from .gen_diff_pair_strap import STRAP_CHANNEL_MIN_W_UM

    if params["strap_splits"]:
        # Family coverage is rejected in `_diff_pair_layer_params` (it is the
        # hook that knows the resolved family); these two are family-agnostic.
        if not params["gate_contact"]:
            raise GenError(
                "generator 'diff_pair': params.strap_splits requires "
                "params.gate_contact -- the gate strap lands on the gate "
                "pads' local metal, and a bare-poly gate has no metal pad "
                "to land the strap's mcon on (issue #5557)"
            )
        if params["w_um"] < STRAP_CHANNEL_MIN_W_UM:
            raise GenError(
                f"generator 'diff_pair': params.strap_splits requires "
                f"params.w_um >= {STRAP_CHANNEL_MIN_W_UM} -- every S/D strap "
                "mcon lands on a local-metal stub below its S/D pad, so the "
                "pad itself must fit its enclosed contact, and w_um is "
                f"{params['w_um']}um (issue #8610)"
            )


def _mos_terminal_ports(
    unit: dict[str, Any],
    prefix: str,
    metal_layer: dict[str, Any],
    gate_layer: dict[str, Any],
    origin_um: tuple[float, float] = (0.0, 0.0),
    *,
    copy_layers: bool = False,
) -> list[dict[str, Any]]:
    """``<prefix>_S``/``<prefix>_D``/``<prefix>_G`` for one MOS unit device
    whose cell origin is ``origin_um`` -- the S, D, G order, unit-coordinate
    keys, reported widths and 180/0/90 directions the unstrapped ``diff_pair``
    cells, their flanking dummies and ``esd_device``'s ``M1`` all share
    (issue #8815). Each caller keeps its own cells and their order; this
    builds one triple. Ports share ``metal_layer``/``gate_layer`` by
    reference unless ``copy_layers`` gives each its own layer dict."""
    ox, oy = origin_um
    ports: list[dict[str, Any]] = []
    for suffix, xy_key, layer, width_key, direction in (
        ("S", "s_xy", metal_layer, "height_um", 180),
        ("D", "d_xy", metal_layer, "height_um", 0),
        ("G", "g_xy", gate_layer, "g_width_um", 90),
    ):
        px, py = unit[xy_key]
        ports.append(
            {
                "name": f"{prefix}_{suffix}",
                "net": None,
                "layer": dict(layer) if copy_layers else layer,
                "x_um": ox + px,
                "y_um": oy + py,
                "width_um": unit[width_key],
                "direction_deg": direction,
            }
        )
    return ports


def _dummy_ports(
    info: dict[str, Any], metal_layer: dict[str, Any], gate_layer: dict[str, Any]
) -> list[dict[str, Any]]:
    """``D<k>_S``/``D<k>_D``/``D<k>_G`` for each flanking dummy (issue
    #8609), ``k`` from 0 in row-major, left-to-right order -- the
    ``mos_array`` ``dummy_ports`` convention (#2904). Each port sits on the
    dummy's own drawn pad (never a strap rail), so a tie-off can land on it
    independently of the active devices' nets."""
    ordered = sorted(info["dummy_cells"], key=lambda c: (c["row"], c["col"]))
    ports: list[dict[str, Any]] = []
    for k, c in enumerate(ordered):
        ports.extend(
            _mos_terminal_ports(
                info["unit"],
                f"D{k}",
                metal_layer,
                gate_layer,
                (c["x0_um"], c["y0_um"]),
                copy_layers=True,
            )
        )
    return ports


def _diff_pair_validate(params: dict[str, Any]) -> None:
    from .gen import GenError, _auto_ring_inner_size_um
    from .gen_describe import UNIT_MIN_W_UM, _validate_ring_gap
    from .gen_diff_pair import _diff_pair_layout

    if params["w_um"] < UNIT_MIN_W_UM:
        raise GenError(
            f"generator 'diff_pair': params.w_um must be >= {UNIT_MIN_W_UM} "
            "(the smallest width that fits an enclosed contact with margin -- "
            "a generator-side structural floor, not the target PDK's own "
            "diffusion-width rule)"
        )
    if params["l_um"] <= 0:
        raise GenError("generator 'diff_pair': params.l_um must be > 0")
    if params["splits"] < 1:
        raise GenError("generator 'diff_pair': params.splits must be >= 1")
    if params["dummy"] < 0:
        raise GenError("generator 'diff_pair': params.dummy must be >= 0")
    if params["flavor"] not in ("nfet", "pfet"):
        raise GenError("generator 'diff_pair': params.flavor must be 'nfet' or 'pfet'")
    if params["ring_padding_um"] < 0:
        raise GenError("generator 'diff_pair': params.ring_padding_um must be >= 0")
    if params["row_spacing_um"] < 0:
        raise GenError("generator 'diff_pair': params.row_spacing_um must be >= 0")
    _validate_strap_params(params)
    if params["pitch_x_um"] < 0:
        raise GenError("generator 'diff_pair': params.pitch_x_um must be >= 0")

    # `gate_pad_clearance_um` is deliberately left at its default here: this
    # validator runs before the PDK family is resolved (the same PDK-agnostic
    # position `_guard_ring_validate` already documents), and a family that
    # does declare a clearance only makes the ring *taller* -- so validating
    # the caller's requested ring gap against the no-clearance inner height is
    # the conservative direction, never one that admits an unfittable gap.
    # The same holds for `strap_splits` (resolved family unknown here): the
    # strap only ever *grows* the core, so the unstrapped inner size is the
    # conservative direction for the ring-gap check below.
    inner_w_um, inner_h_um = _auto_ring_inner_size_um(
        _diff_pair_layout(
            params["w_um"],
            params["l_um"],
            params["splits"],
            True,
            ring_padding_um=params["ring_padding_um"],
            row_spacing_um=params["row_spacing_um"],
            gate_contact=params["gate_contact"],
            pitch_x_um=params["pitch_x_um"],
            dummy=params["dummy"],
        )
    )
    _validate_ring_gap(
        "diff_pair",
        params["ring_gap_side"],
        params["ring_gap_um"],
        params["ring_gap_offset_um"],
        inner_w_um,
        inner_h_um,
    )


def _strap_notes(info: dict[str, Any]) -> list[str]:
    """Describe the active strap rails and their optional S/D channel."""
    from .gen_diff_pair_strap import STRAP_MIN_W_UM

    if info["strap"] is None:
        return []
    notes = [
        "params.strap_splits is on -- each device's splits are strapped "
        "in-cell on met1 and ports[] carries one S/D/G triple per device "
        "on the strap rails (metal2 role), not one triple per sub-instance"
    ]
    if info["strap_sd_channel_um"] > 0.0:
        notes.append(
            f"params.w_um is below the centred S/D track floor ({STRAP_MIN_W_UM} "
            "um), so the S/D strap rails ride a channel under each row's "
            "pads, every S/D pad reaching its rail through a local-metal "
            "stub; the cell is taller by the two channels (issue #8610)"
        )
    return notes


def _diff_pair_describe(
    params: dict[str, Any], dbu: float, pdk_info: dict[str, Any]
) -> dict[str, Any]:
    from .gen import MIN_SAME_LAYER_SPACING_UM, _grid_snapped
    from .gen_describe import (
        _mfg_grid_warnings,
        _pitch_hints_and_warnings,
        _sd_implant_hints,
        _tap_reach_um,
        _voltage_flavor_hints,
    )
    from .gen_diff_pair import _diff_pair_layout, _diff_pair_row_poly_space_um
    from .gen_diff_pair_strap import _STRAP_RAIL_H_UM
    from .gen_layer_params import (
        PDK_ROLE_LAYERS,
        _contact_gate_extra_offset_um,
        _gate_bottom_endcap_um,
        _gate_pad_clearance_um,
        _gate_top_endcap_um,
        mfg_grid_um,
        pdk_family,
    )
    from .gen_ring_gap import _fit_ring_to_drawn_gap
    from .gen_ring_ports import _optional_guard_ring_report
    from .gen_tap_pads import _ring_clearance_params, _tap_pad_ports, _tap_pad_um

    family = pdk_family(pdk_info["variant"])
    # The strap geometry is drawn on the grid `_device_layer_params` threads
    # to the PCell (`pcell.mfg_grid_um`, resolved from the *contact* role),
    # and the ports reported here must sit on that drawn metal -- so this must
    # be the same source, not the metal2 role's own grid, which differs on
    # some families (sg13g2: contact 0.005, metal2 none).
    strap_grid_um = mfg_grid_um(family, PDK_ROLE_LAYERS[family].get("contact"))
    info = _diff_pair_layout(
        params["w_um"],
        params["l_um"],
        params["splits"],
        params["add_guard_ring"],
        params["ring_gap_side"],
        params["ring_gap_um"],
        params["ring_gap_offset_um"],
        params["ring_padding_um"],
        params["row_spacing_um"],
        params["gate_contact"],
        # See the equivalent note in `_mos_array_describe` (issue #1450).
        _gate_pad_clearance_um(family),
        # See the equivalent note in `_mos_array_describe` (issue #1577).
        _contact_gate_extra_offset_um(family),
        _gate_bottom_endcap_um(family),
        top_endcap_um=_gate_top_endcap_um(family),
        tap_reach_um=_tap_reach_um(family),
        tap_pad_um=_tap_pad_um(family),
        strap_splits=params["strap_splits"],
        strap_grid_um=strap_grid_um,
        pitch_x_um=params["pitch_x_um"],
        dummy=params["dummy"],
        row_poly_space_um=_diff_pair_row_poly_space_um(family),
        **_ring_clearance_params(family),
    )
    layer = _diff_pair_layer_params(pdk_info, params)
    info = _fit_ring_to_drawn_gap(
        info,
        layer["gap_contact_enclosure_um"],
        layer["mfg_grid_um"],
        layer["contact_fixed_size_um"],
    )
    unit = info["unit"]
    metal_pair = PDK_ROLE_LAYERS[family]["metal"]
    poly_pair = PDK_ROLE_LAYERS[family]["poly"]
    # `metal`/`poly` are the roles every supported family draws the device
    # on -- the table's `| None` values cover genuinely optional roles
    # (`well`, `metal2`, ...), not these two.
    assert metal_pair is not None and poly_pair is not None
    metal_layer = {"layer": metal_pair[0], "datatype": metal_pair[1], "name": None}
    poly_layer = {"layer": poly_pair[0], "datatype": poly_pair[1], "name": None}
    # #492 -- see the equivalent comment in `_mos_array_describe`.
    gate_layer = metal_layer if params["gate_contact"] else poly_layer
    prefix = "M" if params["mirror"] else "Q"

    ports = []
    strap = info["strap"]
    if strap is not None:
        # `strap_splits` (issue #5557): one S/D/G triple per *device*, each
        # port sitting on its terminal's met1 strap rail at the trunk lane
        # (the rail's outermost point, where a composer route can land
        # without crossing another strap). Port layer is the strap's own
        # metal (metal2/met1), not the unit pads' local metal. The optional
        # `metal2` role is only read here, under the strap guard -- an
        # unstrapped request never touches it -- and the strap cannot be
        # present unless the family's deck defines the layer it was drawn on.
        strap_metal_pair = PDK_ROLE_LAYERS[family]["metal2"]
        assert strap_metal_pair is not None
        strap_metal_layer = {
            "layer": strap_metal_pair[0],
            "datatype": strap_metal_pair[1],
            "name": None,
        }
        direction_by_terminal = {"S": 180, "D": 0, "G": 90}
        for entry in strap["ports"]:
            ports.append(
                {
                    "name": f"{prefix}{entry['device']}_{entry['terminal']}",
                    "net": None,
                    "layer": dict(strap_metal_layer),
                    "x_um": entry["x_um"],
                    "y_um": entry["y_um"],
                    "width_um": _STRAP_RAIL_H_UM,
                    "direction_deg": direction_by_terminal[entry["terminal"]],
                }
            )
    else:
        for c in info["cells"]:
            device_num = 1 if c["label"] == "A" else 2
            base = f"{prefix}{device_num}_{c['n']}"
            ports.extend(
                _mos_terminal_ports(
                    unit,
                    base,
                    metal_layer,
                    gate_layer,
                    (c["x0_um"], c["y0_um"]),
                )
            )

    if params["dummy_ports"]:
        ports.extend(_dummy_ports(info, metal_layer, gate_layer))

    ring_ports, notes = _optional_guard_ring_report(
        info, params, metal_layer, pdk_info["variant"]
    )
    ports.extend(ring_ports)

    # Contacted well/substrate tie pads a ring-less gf180mcu array draws (#4143).
    ports.extend(_tap_pad_ports(info["tap_pads"], metal_layer))

    if not params["add_guard_ring"]:
        notes.append(
            "no guard ring drawn (params.add_guard_ring is false) -- isolation from "
            "adjacent structures is the caller's responsibility"
        )
    if params["flavor"] == "pfet" and PDK_ROLE_LAYERS[family]["well"] is None:
        notes.append(
            f"params.flavor is 'pfet' but the resolved PDK family ('{family}') has "
            "no well layer checked by its curated DRC deck -- no well shape was drawn"
        )
    if info["dummy_cells"]:
        notes.append(
            f"params.dummy is {params['dummy']} -- "
            f"{len(info['dummy_cells'])} flanking dummy unit devices are drawn "
            "(not counted in device_count); tie their terminals off "
            + (
                "via the D<k>_* ports"
                if params["dummy_ports"]
                else "after setting params.dummy_ports to report them"
            )
        )
    notes.extend(_strap_notes(info))

    voltage_flavor_hints = _voltage_flavor_hints(family, params, notes)
    sd_implant_hints = _sd_implant_hints(family, params, notes)
    pitch_hints, pitch_warnings = _pitch_hints_and_warnings(params, info, axes=("x",))

    snapped = _grid_snapped(dbu, params["w_um"], params["l_um"])
    kind = "mirror" if params["mirror"] else "pair"
    # `flavor` is not folded into `matched_group_id` -- see the equivalent
    # comment in `_mos_array_describe`.
    matched_group_id = f"diff_pair:{kind}:{params['splits']}"

    return {
        "device_count": 2 * params["splits"],
        "ports": ports,
        "drc_hints": {
            "min_spacing_um": MIN_SAME_LAYER_SPACING_UM,
            "matched_group_id": matched_group_id,
            "snapped_to_grid": snapped,
            "notes": notes,
            **voltage_flavor_hints,
            **sd_implant_hints,
            **pitch_hints,
        },
        "warnings": (
            (
                ["one or more dimensions were rounded to the technology grid"]
                if snapped
                else []
            )
            + pitch_warnings
            + _mfg_grid_warnings(
                "diff_pair",
                family,
                params,
                multiple=params["splits"],
                multiple_label="params.splits",
            )
        ),
    }


def _diff_pair_layer_params(
    pdk_info: dict[str, Any], params: dict[str, Any]
) -> dict[str, Any]:
    """``diff_pair`` composes a unit-device array and an optional guard ring
    -- union of both their hidden layer params.

    With ``params.strap_splits`` set it also resolves the strap's second
    routing plane (``metal2``/``via1`` roles) -- and is the one pre-draw hook
    that knows the resolved PDK family, so it is where unverified families
    are rejected: ``strap_splits`` on anything but
    :data:`DIFF_PAIR_STRAP_FAMILIES` raises :class:`GenError` naming the
    family *before* any geometry exists (issue #5557's "never unverified
    geometry" bar), mirroring ``_reject_deferred_family``'s placement here.
    A family whose roles do not resolve at all is equally rejected in strap
    mode; unstrapped requests resolve them to the (0, 0) dummy exactly like
    every other ``*_present``-gated role and draw nothing.
    """
    import klayout.db as kdb

    from .gen import GenError
    from .gen_diff_pair import _diff_pair_row_poly_space_um
    from .gen_diff_pair_strap import DIFF_PAIR_STRAP_FAMILIES
    from .gen_layer_mv_ring import apply_hv_mark_margins
    from .gen_layer_params import (
        _device_layer_params,
        _reject_deferred_family,
        _ring_layer_params,
        _role_layer_info,
        pdk_family,
    )
    from .gen_tap_pads import _tap_pad_um

    family = pdk_family(pdk_info["variant"])
    _reject_deferred_family("diff_pair", family)
    strap_wanted = bool(params.get("strap_splits"))
    strap_metal = _role_layer_info(family, "metal2")
    strap_via = _role_layer_info(family, "via1")
    if strap_wanted:
        if family not in DIFF_PAIR_STRAP_FAMILIES:
            raise GenError(
                f"generator 'diff_pair': params.strap_splits is not supported on "
                f"PDK family '{family}' -- the strapped geometry is verified "
                f"DRC/extract-clean only on {sorted(DIFF_PAIR_STRAP_FAMILIES)}; "
                "refusing to draw unverified straps (issue #5557)"
            )
        if strap_metal is None or strap_via is None:
            raise GenError(
                f"generator 'diff_pair': params.strap_splits needs the family's "
                f"second routing plane, which '{family}' does not resolve "
                "(no metal2/via1 role layers)"
            )
    layer_params = _device_layer_params(pdk_info, params)
    layer_params.update(
        _ring_layer_params(pdk_info, params, generator_name="diff_pair")
    )
    layer_params["strap_metal_layer"] = (
        strap_metal if strap_metal is not None else kdb.LayerInfo(0, 0)
    )
    layer_params["strap_via_layer"] = (
        strap_via if strap_via is not None else kdb.LayerInfo(0, 0)
    )
    layer_params["tap_pad_um"] = _tap_pad_um(family)
    layer_params["row_poly_space_um"] = _diff_pair_row_poly_space_um(family)
    return apply_hv_mark_margins(layer_params, pdk_family(pdk_info["variant"]), params)

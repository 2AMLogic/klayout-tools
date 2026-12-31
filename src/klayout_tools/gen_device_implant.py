"""Unit-device source/drain implant and well-enclosure resolution.

Which implant mask a ``mos_array``/``diff_pair`` unit device draws, how far it
and the well extend past the active, and the matching ``drc_hints`` report, so
drawing and reporting cannot disagree. Split out of ``gen_layer_params.py`` and
``gen_describe.py`` (file-size ratchet, issue #12103).
"""

from __future__ import annotations

import math
from typing import Any

from .gen_base import WELL_ENCLOSURE_MARGIN_UM, GenError

#: Margin (um) :func:`_mos_unit_layout`/:func:`_mos_unit_strapped_layout`
#: grow a source/drain implant box beyond the unit device's own ``active``
#: box, on every side, when the resolved PDK family needs one (see
#: :func:`_device_layer_params`'s ``sd_implant_layer``/``sd_implant_present``
#: -- the family's ``"nplus"``/``"pplus"`` role, selected by ``flavor``).
#:
#: GF180mcu DF.12 requires an implant over every Comp body. The implant must
#: enclose the full-height gate by 0.23 µm (NP.5a/PP.5a) and extend past
#: Comp by 0.16 µm (NP.5b/PP.5b). The 0.25 µm margin clears both (#1577).
#: The IHP (SG13G2/SG13CMOS5L) PFET arrays resolve their device-specific pSD in
#: :func:`_device_implant`.
_PDK_SD_IMPLANT_MARGIN_UM: dict[str, float] = {
    "gf180mcu": 0.25,  # NP.5a/PP.5a (gate overlap) are 0.23um
    # sky130 (issue #2934): n/psdm.5a, "min. n/psdm enclosure diff except
    # butting edge", 0.125um (sky130A.lydrc, PDK c6d73a35).
    "sky130": 0.125,
}


#: Minimum same-layer spacing (um) between two separate source/drain implant
#: shapes, for a family whose implant boxes can land closer than that
#: between adjacent unit devices (issue #2934): sky130's ``nsdm.2``/``psdm.2``
#: is 0.38um, while the per-unit boxes (diff + 0.125um margin) sit only
#: ~0.15um apart in a ``mos_array``/``diff_pair`` row. Gaps below this are
#: closed (the shapes merge) in :func:`~klayout_tools.gen._close_implant_gaps`.
#: A family absent from this table is left untouched (``0.0``).
_PDK_SD_IMPLANT_MIN_SPACE_UM: dict[str, float] = {
    "sky130": 0.38,  # nsdm.2/psdm.2 (sky130A_mr.drc)
}


def _psd_gate_enclosure_um(voltage_flavor: str) -> float:
    return 0.40 if voltage_flavor == "hv" else 0.30


def _check_device_gate_enclosure(
    top: Any, generator: str, params: dict[str, Any], variant: str
) -> None:
    """Check the rescaled channel on grids that can consume the 5 nm allowance."""
    from .gen_layer_params import pdk_family
    from .gen_layer_tables import PDK_ROLE_LAYERS

    # Independent library rounding costs at most 1 nm of the 5 nm allowance.
    layout = top.layout()
    if (
        layout.dbu <= 0.004
        or generator not in ("mos_array", "diff_pair")
        or params["flavor"] != "pfet"
        or pdk_family(variant) != "sg13g2"
    ):
        return
    import klayout.db as kdb

    layers = PDK_ROLE_LAYERS["sg13g2"]

    def region(role: str) -> Any:
        pair = layers[role]
        assert pair is not None
        return kdb.Region(top.begin_shapes_rec(layout.layer(*pair)))

    required_um = _psd_gate_enclosure_um(params["voltage_flavor"])
    gates = region("active") & region("poly")
    # A fractional database unit of required enclosure needs a whole extra unit.
    required = math.ceil(required_um / layout.dbu)
    if not (gates.sized(required) - region("pplus")).is_empty():
        raise GenError(
            f"SG13G2 PFET pSD gate enclosure falls below {required_um} µm "
            f"on the {layout.dbu} µm output grid. Use a finer database unit."
        )


def _device_implant(
    family: str, flavor: str, voltage_flavor: str = ""
) -> tuple[Any, float, float]:
    """Drawing layer, active enclosure and inter-island spacing, in µm."""
    if family in ("sg13g2", "sg13cmos5l") and flavor == "pfet":
        import klayout.db as kdb

        # The channel ends on the active's edge, so this is also the gate
        # enclosure: pSD.i / pSD.i1 (ThickGateOx), both in the PDK's maximal
        # deck only, and both stricter than pSD.c (#12103, #12126).
        margin = _psd_gate_enclosure_um(voltage_flavor)
        if family == "sg13g2":
            # One 5 nm grid step of headroom for independently rounded implant
            # and gate edges.
            margin += 0.005
        return kdb.LayerInfo(14, 0), margin, 0.31  # pSD.b
    from .gen_layer_params import _role_layer_info

    role = "nplus" if flavor == "nfet" else "pplus"
    return (
        _role_layer_info(family, role),
        _sd_implant_margin_um(family),
        _sd_implant_min_space_um(family),
    )


def _device_well_enclosure_um(family: str, params: dict[str, Any]) -> float:
    if family in ("sg13g2", "sg13cmos5l") and params.get("flavor") == "pfet":
        return 0.62 if params.get("voltage_flavor") == "hv" else 0.31  # NW.c1 / NW.c
    return WELL_ENCLOSURE_MARGIN_UM


def _sd_implant_min_space_um(family: str) -> float:
    return _PDK_SD_IMPLANT_MIN_SPACE_UM.get(family, 0.0)


def _sd_implant_margin_um(family: str) -> float:
    """Return ``family``'s source/drain implant margin (see
    :data:`_PDK_SD_IMPLANT_MARGIN_UM`), or ``0.0`` for a family that declares
    none -- byte-for-byte unchanged geometry there (no implant drawn)."""
    return _PDK_SD_IMPLANT_MARGIN_UM.get(family, 0.0)


def _sd_implant_hints(
    family: str, params: dict[str, Any], notes: list[str]
) -> dict[str, Any]:
    """Report the same layer and active enclosure used by the drawing PCell."""
    flavor = params.get("flavor", "nfet")
    sd_implant_role = "nplus" if flavor == "nfet" else "pplus"
    layer, margin, _ = _device_implant(family, flavor, params.get("voltage_flavor", ""))
    present = layer is not None and margin > 0
    if not present:
        notes.append(
            f"family '{family}' declares no S/D implant role "
            f"('{sd_implant_role}') for flavor '{flavor}' -- no implant "
            "mask was drawn"
        )
    return {"sd_implant_present": present}

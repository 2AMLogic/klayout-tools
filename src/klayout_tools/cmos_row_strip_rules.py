"""Strip rules of a complementary CMOS row, in the input database units.

The values come from the curated DRC decks (``diff.width.1`` and
``diff.space.1``; gf180mcu's ``comp.*`` pair with its Dualgate column for the
devices of a 5V/6V model), the MOS unit constants of ``gen_base`` and
``gen_layer_tables`` (the contact region and ``SD_PAD_GATE_GAP_MIN_UM``) and
the per-family contact-to-gate floor and gate endcaps of
``gen_layer_params``. The field-poly clearance beside a taller S/D region is
a cited literal per family (``_FIELD_POLY_SPACE_UM``), the way the wide-metal
rule is in ``cmos_row_rules``. The handoffs are specified in
docs/design/cmos-row-contract.md.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from fractions import Fraction

from .cmos_row import RowDevice, RowError, RowInput
from .decks import get_deck, get_layer_names, get_nominal_dbu
from .gen_base import CONTACT_SIZE_UM, ENCLOSURE_MARGIN_UM
from .gen_layer_params import (
    _contact_gate_extra_offset_um,
    _gate_bottom_endcap_um,
    _gate_pad_clearance_um,
)
from .gen_layer_tables import PDK_ROLE_LAYERS, SD_PAD_GATE_GAP_MIN_UM
from .pdk_models import mos_flavour_for_subckt

_INPUT = "klt.cmos_row.input/1"
_POLARITIES = ("n", "p")
_PDK_RULES: dict[str, dict[str, str]] = {
    "sky130": {"width": "diff.width.1", "space": "diff.space.1"},
    "gf180mcu": {
        "width": "comp.width.1",
        "space": "comp.space.1",
        "mv_width": "comp.width.mv.1",
        "mv_space": "comp.space.mv.1",
    },
}
_MV_FLAVOURS = frozenset({"06v0", "06v0_nvt", "10v0_asym_n", "10v0_asym_p"})


class RowScheduleError(RowError):
    """A sizing failure with a stable, machine-readable code."""


#: Field-poly clearance to an adjoining S/D region, in micrometres, keyed by
#: the diffusion's voltage class. A channel lower than an adjoining region
#: leaves its gate's field part beside that region: sky130 ``poly.4`` (``poly
#: not(gate).separation(diff, 0.075, projection)``, sky130A.lydrc; Magic's
#: ``sky130A.tech`` holds 75 under the same id) asks 0.075 um there, more
#: than the pad-to-gate clearance :meth:`Rules.offset` reserves alone. The
#: sky130 column is published for both classes. gf180mcu's ``PL.5a`` and
#: ``PL.5b`` (field Poly2 to unrelated and related COMP; ``poly2.rb`` of the
#: foundry runset at open-pdks ``f6eeac7d``) ask 0.10 um for 3.3V and 0.30 um
#: under Dualgate, above the 0.08 um the contact-to-gate floor reserves.
_FIELD_POLY_SPACE_UM: dict[str, dict[bool, str]] = {
    "sky130": {False: "0.075", True: "0.075"},
    "gf180mcu": {False: "0.10", True: "0.30"},
}


@dataclass(frozen=True)
class Rules:
    """One family's strip rules at the input database unit.

    ``widths`` and ``spaces`` are keyed by whether the diffusion concerned is
    drawn under gf180mcu's Dualgate mark (``pdk_models._MOS_MODEL_FLAVOURS``
    flavours ``06v0*`` and ``10v0_asym_*``); sky130 has one column. ``field``
    is keyed the same way: the field-poly clearance a gate keeps from an
    adjoining S/D region taller than its channel.
    """

    dbu: Fraction
    contact_region: int
    gap: int
    endcap: int
    clearance: int
    layer: str
    widths: dict[bool, tuple[str, int]]
    spaces: dict[bool, int]
    field: dict[bool, int]
    makeup: Fraction
    extra: Fraction

    def offset(self, l_dbu: int) -> int:
        """Clearance between a gate of ``l_dbu`` and each adjoining S/D pad.

        The rule of ``gen._sd_pad_gate_offset_um`` evaluated exactly: the S/D
        pads either side of a gate stay ``SD_PAD_GATE_GAP_MIN_UM`` apart, and
        the family's contact-to-gate floor applies whatever the gate length.
        """
        makeup = max(Fraction(0), (self.makeup - l_dbu * self.dbu) / 2)
        return _unit(max(makeup, self.extra), self.dbu)

    def isolation(self, a: bool, b: bool) -> int:
        """Isolation gap between two segments of voltage classes ``a`` and ``b``.

        The 3.3V rule is a general Comp-to-Comp check on the LV region, so it
        binds every pair; the Dualgate rule measures within the MV set only.
        """
        return self.spaces[a and b]


@dataclass(frozen=True)
class Sized:
    """A device with the clearance its gate keeps on each side.

    ``mv`` is the class of its model until :func:`fit_segment` replaces it with
    the class of the diffusion segment it is drawn in.
    """

    device: RowDevice
    offset: int
    mv: bool

    def lead(self) -> int:
        """From a column reference to the near edge of its gate's clearance."""
        return self.device["l_dbu"] // 2 + self.offset

    def reach(self) -> int:
        """From a column reference to the far edge of its gate's clearance."""
        return self.device["l_dbu"] - self.device["l_dbu"] // 2 + self.offset


def _unit(um: Fraction, dbu: Fraction) -> int:
    """A micrometre minimum in database units, rounded up so it stays one."""
    return math.ceil(um / dbu)


def _decimal(value: float) -> Fraction:
    return Fraction(str(value))


def _field_poly(pdk: str, dbu: Fraction) -> dict[bool, int]:
    """The field-poly clearances of ``pdk`` in database units, rounded up."""
    table = _FIELD_POLY_SPACE_UM[pdk]
    return {mv: _unit(Fraction(um), dbu) for mv, um in table.items()}


def strip_rules(row: RowInput) -> tuple[str, Rules]:
    """Validate the input's family, scale and version; return its rules."""
    pdk = row.get("pdk") if isinstance(row, Mapping) else None
    if not isinstance(pdk, str) or pdk not in _PDK_RULES:
        raise RowScheduleError("unsupported_pdk", f"No CMOS row contract for {pdk!r}")
    dbu_um = row.get("dbu_um")
    if type(dbu_um) not in (int, float) or not 0 < dbu_um <= sys.float_info.max:
        raise RowScheduleError(
            "invalid_dimension", "dbu_um must be positive and finite"
        )
    if row.get("schema_version") != _INPUT:
        raise RowScheduleError("invalid_input", f"Expected schema_version {_INPUT}")
    deck = {rule.id: rule for rule in get_deck(pdk)}
    nominal = _decimal(get_nominal_dbu(pdk))
    dbu = Fraction(str(dbu_um))
    ids = _PDK_RULES[pdk]

    def scaled(key: str) -> tuple[str, int]:
        return ids[key], math.ceil(deck[ids[key]].threshold_dbu * nominal / dbu)

    lv_width, lv_space = scaled("width"), scaled("space")
    # The cut and each enclosure are whole database units of their own, so a
    # legal cut placement exists inside the region on any grid.
    region = _unit(_decimal(CONTACT_SIZE_UM), dbu) + 2 * _unit(
        _decimal(ENCLOSURE_MARGIN_UM), dbu
    )
    metal = PDK_ROLE_LAYERS[pdk]["metal"]
    endcap = _unit(_decimal(_gate_bottom_endcap_um(pdk)), dbu)
    clearance = _unit(_decimal(_gate_pad_clearance_um(pdk)), dbu)
    return pdk, Rules(
        dbu=dbu,
        contact_region=region,
        gap=region + clearance + endcap,
        endcap=endcap,
        clearance=clearance,
        layer=get_layer_names(pdk)[metal] if metal is not None else "",
        widths={
            False: lv_width,
            True: scaled("mv_width") if "mv_width" in ids else lv_width,
        },
        spaces={
            False: lv_space[1],
            True: scaled("mv_space")[1] if "mv_space" in ids else lv_space[1],
        },
        field=_field_poly(pdk, dbu),
        makeup=_decimal(SD_PAD_GATE_GAP_MIN_UM),
        extra=_decimal(_contact_gate_extra_offset_um(pdk)),
    )


def sized_devices(row: RowInput, pdk: str, rules: Rules) -> dict[str, Sized]:
    """Validate the devices and give each one its gate clearance."""
    devices = row.get("devices")
    if not isinstance(devices, list):
        raise RowScheduleError("invalid_input", "Expected a list of devices")
    result: dict[str, Sized] = {}
    seen: set[str] = set()
    for device in devices:
        if not _well_formed(device):
            raise RowScheduleError("invalid_input", f"Invalid device {device!r}")
        w, length = device.get("w_dbu"), device.get("l_dbu")
        if type(w) is not int or type(length) is not int or w <= 0 or length <= 0:
            raise RowScheduleError(
                "invalid_dimension",
                f"{device['id']}: w_dbu and l_dbu must be positive integers",
            )
        if device["id"].upper() in seen:
            raise RowScheduleError(
                "duplicate_device", f"Repeated instance {device['id']}"
            )
        seen.add(device["id"].upper())
        model = device.get("model")
        mv = isinstance(model, str) and mos_flavour_for_subckt(model) in _MV_FLAVOURS
        _width_floor(pdk, rules, device, mv)
        result[device["id"]] = Sized(device, rules.offset(length), mv)
    return result


def _well_formed(device: object) -> bool:
    """Whether ``device`` has the identity, polarity and terminal nets."""
    if not isinstance(device, Mapping):
        return False
    terminals = device.get("terminals")
    return (
        isinstance(terminals, Mapping)
        and device.get("polarity") in _POLARITIES
        and isinstance(device.get("id"), str)
        and all(isinstance(terminals.get(k), str) for k in "DGS")
    )


def _width_floor(
    pdk: str, rules: Rules, device: RowDevice, mv: bool, why: str = ""
) -> None:
    """Reject a channel below the diffusion width rule of its voltage class."""
    rule, minimum = rules.widths[mv]
    w = device["w_dbu"]
    if w < minimum:
        raise RowScheduleError(
            "narrow_width",
            f"{device['id']}: W {w} DBU is {minimum - w} DBU below {rule} ({pdk}){why}",
        )


def fit_segment(pdk: str, rules: Rules, segment: list[Sized]) -> list[Sized]:
    """Apply the rules that bind one continuous diffusion region as a whole.

    gf180mcu's Dualgate mark selects the whole ``Comp`` polygon, so one MV
    device puts every channel and the isolation of the segment in the MV
    column. A channel lower than both adjoining S/D regions leaves a notch as
    wide as the gate and its two clearances, so those clearances grow until the
    notch meets the diffusion spacing. A channel lower than either adjoining
    region also leaves its gate's field part beside that region, so each
    clearance grows to the family's field-poly clearance (sky130 ``poly.4``)
    wherever one is published.
    """
    marked = next((s.device["id"] for s in segment if s.mv), None)
    mv = marked is not None
    widths = [s.device["w_dbu"] for s in segment]
    heights = [
        max(rules.contact_region, a, b)
        for a, b in zip([0, *widths], [*widths, 0], strict=True)
    ]
    fitted = []
    for k, s in enumerate(segment):
        _width_floor(pdk, rules, s.device, mv, f"; it shares diffusion with {marked}")
        offset = s.offset
        if min(heights[k], heights[k + 1]) > widths[k]:
            notch = rules.spaces[mv] - s.device["l_dbu"]
            offset = max(offset, (notch + 1) // 2)
        if max(heights[k], heights[k + 1]) > widths[k]:
            offset = max(offset, rules.field[mv])
        fitted.append(replace(s, offset=offset, mv=mv))
    return fitted

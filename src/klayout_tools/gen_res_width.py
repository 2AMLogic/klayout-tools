"""The ``width_um`` a poly ``res_array`` draws and reports (issue #10168).

``res_array``'s PCell default ``width_um`` (:data:`UNIT_MIN_W_UM`, 0.42um) is a
generator-side structural floor -- the narrowest body that still fits an end
contact -- not a PDK rule. gf180mcu's runset measures a P+ poly resistor as
``Poly2 & Pplus`` under ``SAB`` and ``RES_MK`` (``pres.rb``) and wants it
0.8um wide (``PRES.1``), so every default ``generic`` unit was drawn below the
rule. :data:`_PDK_RES_FLAVOR_DEFAULT_W_UM` gives that flavour a wider default,
applied by :func:`_res_width_default` when a request leaves the width out; an
explicit narrower width is drawn as asked and :func:`_res_narrow_width_warnings`
reports it. Split out of :mod:`klayout_tools.gen_layer_params` and
``gen_describe`` while landing the issue so both fit the per-file size ratchet
(the ``gen_res_rounding`` pattern). This module imports nothing from ``gen``
or ``gen_describe`` at import time.
"""

from __future__ import annotations

from typing import Any

#: Per-family poly-resistor *flavour* -> the ``res_array`` ``params.width_um``
#: that is drawn when a request leaves the width out (issue #10168). Absent
#: entries keep the PCell's own 0.42um default, :data:`UNIT_MIN_W_UM`.
#:
#: gf180mcu's ``"generic"`` (``ppolyf_u``) is the one entry: the runset's
#: ``PRES.1`` wants 0.8um of resistor poly (``Poly2 & Pplus`` under SAB and
#: ``RES_MK``), so the generator-wide structural floor drew every default unit
#: below the rule. It is a *default*, not a floor: a narrower explicit request
#: is still drawn, as before, and :func:`_res_narrow_width_warnings` flags it.
#: ``1k``/``2k``/``3k`` draw no Pplus, so ``PRES.*`` never measures them.
_PDK_RES_FLAVOR_DEFAULT_W_UM: dict[str, dict[str, float]] = {
    "gf180mcu": {"generic": 0.8},  # PRES.1
}


def _res_width_default(
    raw_params: dict[str, Any], resolved: dict[str, Any], pdk_info: dict[str, Any]
) -> None:
    """Replace ``resolved["width_um"]`` with the resolved PDK family's
    :data:`_PDK_RES_FLAVOR_DEFAULT_W_UM` when the request left ``width_um``
    out. An explicit value, a ``metal_level`` request (``flavor`` is ignored
    there) and any other family/flavour are untouched."""
    from .gen_layer_params import _DEFAULT_RES_FLAVOR, pdk_family

    if "width_um" in raw_params or resolved.get("metal_level", 0):
        return
    default_um = _PDK_RES_FLAVOR_DEFAULT_W_UM.get(
        pdk_family(pdk_info["variant"]), {}
    ).get(resolved.get("flavor", _DEFAULT_RES_FLAVOR))
    if default_um is not None:
        resolved["width_um"] = default_um


def _res_narrow_width_warnings(family: str, params: dict[str, Any]) -> list[str]:
    """Advisory ``warnings[]`` entry when an explicit ``width_um`` is below the
    flavour's :data:`_PDK_RES_FLAVOR_DEFAULT_W_UM` (issue #10168): the unit is
    still drawn at the requested width and the native deck reports ``PRES.1``."""
    from .gen_layer_params import _DEFAULT_RES_FLAVOR

    flavor = params.get("flavor", _DEFAULT_RES_FLAVOR)
    rule_um = _PDK_RES_FLAVOR_DEFAULT_W_UM.get(family, {}).get(flavor)
    if params.get("metal_level", 0) or rule_um is None or params["width_um"] >= rule_um:
        return []
    return [
        f"generator 'res_array': params.width_um={params['width_um']:g} is below "
        f"the '{family}' runset's PRES.1 minimum resistor width ({rule_um:g}um) "
        f"for flavor '{flavor}' -- the unit is drawn as requested and the native "
        "deck will report PRES.1"
    ]

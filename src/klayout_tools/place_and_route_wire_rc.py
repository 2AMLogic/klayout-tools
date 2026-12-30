"""Wire RC models behind ``klt place-and-route``'s parasitic estimates.

OpenROAD keeps two RC models, and they do not feed each other (checked on
OpenROAD 26Q3-1510 against the IHP-Open-PDK v0.3.0 views, issue #12167):

* ``estimate_parasitics -placement`` (``place``, ``cts``) takes its wire RC
  from ``set_wire_rc``, and adds the pin via resistance ``set_layer_rc -via``
  declares.
* ``estimate_parasitics -global_routing`` (``route``, the corner sweep,
  ``--eco``, timing models) takes per-layer and per-via RC from
  ``set_layer_rc``, else from the tech LEF. ``set_wire_rc`` does not change it.

So a scalar ``request.library.wire_rc`` reaches only the first. For
``sg13g2_stdcell``, whose tech-LEF wire RC is far below the PDK's own fit,
both default to that fit: every estimating session declares it with
``set_layer_rc``, and ``set_wire_rc -layer`` then reads the fitted layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .place_and_route_base import STAGE_ORDER

#: The normalized ``request.library`` key carrying a built-in fit. Set by
#: :func:`_with_layer_rc`; it is not a request field.
_LAYER_RC_KEY = "layer_rc"


@dataclass(frozen=True)
class LayerRcFit:
    """A PDK's per-layer and per-via RC fit, in the units OpenROAD reads it
    in: kohm (the Liberty's ``pulling_resistance_unit``) and pF, per um of
    wire and per via cut."""

    model: str
    layers: tuple[tuple[str, float, float], ...]  # name, kohm/um, pF/um
    vias: tuple[tuple[str, float], ...]  # cut layer, kohm
    tech_lef_layers: tuple[str, ...]  # routing layers the fit leaves alone


#: ``LAYERS_RC``/``VIAS_R`` of IHP-Open-PDK v0.3.0
#: ``ihp-sg13g2/libs.tech/librelane/config.tcl``, which applies them to every
#: corner. It gives no ``TopMetal1``/``TopMetal2`` fit.
SG13G2_PDK_FIT = LayerRcFit(
    model="ihp-sg13g2-v0.3.0-fit",
    layers=(
        ("Metal1", 8.54576e-03, 1e-10),
        ("Metal2", 2.53519e-03, 1.69121e-04),
        ("Metal3", 1.54329e-03, 1.82832e-04),
        ("Metal4", 6.31424e-04, 1.66454e-04),
        ("Metal5", 6.84051e-04, 8.57431e-05),
    ),
    vias=(
        ("Cont", 2.2e-03),
        ("Via1", 2.0e-03),
        ("Via2", 2.0e-03),
        ("Via3", 2.0e-03),
        ("Via4", 2.0e-03),
        ("TopVia1", 0.4e-03),
        ("TopVia2", 0.22e-03),
    ),
    tech_lef_layers=("TopMetal1", "TopMetal2"),
)

_PDK_FITS = {"sg13g2_stdcell": SG13G2_PDK_FIT}


def _with_layer_rc(
    library: dict[str, Any] | None, cell_library: str
) -> dict[str, Any] | None:
    """The normalized ``request.library`` plus ``cell_library``'s built-in
    fit; ``library`` itself for a library with none."""
    fit = _PDK_FITS.get(cell_library)
    return library if fit is None else {**(library or {}), _LAYER_RC_KEY: fit}


def _layer_rc_lines(library: dict[str, Any] | None) -> list[str]:
    """``set_layer_rc`` for every fitted layer and via; ``[]`` without a fit."""
    fit = (library or {}).get(_LAYER_RC_KEY)
    if fit is None:
        return []
    layers = [
        f"set_layer_rc -layer {name} -resistance {res:g} -capacitance {cap:g}"
        for name, res, cap in fit.layers
    ]
    return layers + [
        f"set_layer_rc -via {name} -resistance {res:g}" for name, res in fit.vias
    ]


def _wire_rc_lines(
    io_spec: dict[str, Any], library: dict[str, Any] | None
) -> list[str]:
    """The layer fit, if any, then ``set_wire_rc``: the caller's
    ``request.library.wire_rc`` (issue #4086) as explicit signal/clock RC,
    else the RC of ``io.layer_v``."""
    lines = _layer_rc_lines(library)
    if library is not None and "wire_rc" in library:
        resistance, capacitance = library["wire_rc"]
        return lines + [
            f"set_wire_rc -{kind} -resistance {resistance:g} "
            f"-capacitance {capacitance:g}"
            for kind in ("signal", "clock")
        ]
    return [*lines, f"set_wire_rc -layer {io_spec['layer_v']}"]


def _placement_model(
    fit: LayerRcFit, io_spec: dict[str, Any], library: dict[str, Any]
) -> dict[str, Any]:
    """What ``set_wire_rc`` gave the placement estimate. The values are
    ``None`` when they come from the tech LEF, which is not read here."""
    layer: str | None = None
    rc: tuple[float | None, float | None] = (None, None)
    if "wire_rc" in library:
        model, rc = "request.library.wire_rc", library["wire_rc"]
    else:
        layer = io_spec["layer_v"]
        fitted = {name: (res, cap) for name, res, cap in fit.layers}
        model = fit.model if layer in fitted else "tech_lef"
        rc = fitted.get(layer, rc)
    return {
        "model": model,
        "layer": layer,
        "resistance_kohm_per_um": rc[0],
        "capacitance_pf_per_um": rc[1],
        "via_resistance_model": fit.model,
    }


def applied_wire_rc(
    library: dict[str, Any] | None,
    io_spec: dict[str, Any] | None,
    *,
    placement: list[str],
    global_routing: list[str],
) -> dict[str, Any]:
    """The response's ``applied.wire_rc`` for a library with a built-in fit,
    else ``{}``. ``placement``/``global_routing`` name the reported estimates
    each OpenROAD estimator produced; one that produced none is ``None``."""
    fit = (library or {}).get(_LAYER_RC_KEY)
    if library is None or fit is None:
        return {}
    block: dict[str, Any] = {"placement": None, "global_routing": None}
    if placement and io_spec is not None:
        block["placement"] = {
            "estimates": placement,
            **_placement_model(fit, io_spec, library),
        }
    if global_routing:
        block["global_routing"] = {
            "estimates": global_routing,
            "model": fit.model,
            "tech_lef_layers": list(fit.tech_lef_layers),
        }
    return {"wire_rc": block}


def stage_wire_rc_fields(
    library: dict[str, Any] | None,
    io_spec: dict[str, Any] | None,
    target_stage: str,
) -> dict[str, Any]:
    """:func:`applied_wire_rc` for a stage run that stops at ``target_stage``."""
    reached = STAGE_ORDER[: STAGE_ORDER.index(target_stage) + 1]
    return applied_wire_rc(
        library,
        io_spec,
        placement=[stage for stage in ("place", "cts") if stage in reached],
        global_routing=["route", "corners"] if "route" in reached else [],
    )


def eco_wire_rc_fields(library: dict[str, Any] | None) -> dict[str, Any]:
    """``--eco``'s ``applied`` entry, ``{}`` without a fit: that run estimates
    from global routing only, before and after the repair."""
    fields = applied_wire_rc(
        library,
        None,
        placement=[],
        global_routing=["eco.electrical_checks.before", "eco.electrical_checks.after"],
    )
    return {"applied": fields} if fields else {}

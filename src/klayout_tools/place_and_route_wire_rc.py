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

OpenROAD reads RC numbers in the session's command units, which the first
Liberty sets. The fit is a physical quantity, so each of its values is
converted in Tcl (``sta::resistance_sta_ui``/``sta::capacitance_sta_ui``). A
caller's ``wire_rc`` override stays in command units, and only its report is
converted.
"""

from __future__ import annotations

import gzip
import re
from dataclasses import dataclass
from typing import Any

from .place_and_route_base import STAGE_ORDER

#: The normalized ``request.library`` key carrying a built-in fit. Set by
#: :func:`_with_layer_rc`; it is not a request field.
_LAYER_RC_KEY = "layer_rc"

_RESISTANCE_UNIT_RE = re.compile(
    r'^\s*pulling_resistance_unit\s*:\s*"?\s*([0-9.]+)\s*([kK]?)ohm\b'
)
_CAPACITANCE_UNIT_RE = re.compile(
    r'^\s*capacitive_load_unit\s*\(\s*([0-9.]+)\s*,\s*"?\s*([fFpP])[fF]\b'
)


@dataclass(frozen=True)
class LayerRcFit:
    """A PDK's per-layer and per-via RC fit: physical values in kohm and pF,
    per um of wire and per via cut."""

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


def _ui_resistance(kohm: float) -> str:
    """``kohm`` as Tcl yielding it in the session's resistance unit."""
    return f"[sta::resistance_sta_ui {kohm * 1e3:g}]"


def _ui_capacitance(pf: float) -> str:
    """``pf`` as Tcl yielding it in the session's capacitance unit."""
    return f"[sta::capacitance_sta_ui {pf * 1e-12:g}]"


def _layer_rc_lines(library: dict[str, Any] | None) -> list[str]:
    """``set_layer_rc`` for every fitted layer and via; ``[]`` without a fit."""
    fit = (library or {}).get(_LAYER_RC_KEY)
    if fit is None:
        return []
    layers = [
        f"set_layer_rc -layer {name} -resistance {_ui_resistance(res)} "
        f"-capacitance {_ui_capacitance(cap)}"
        for name, res, cap in fit.layers
    ]
    return layers + [
        f"set_layer_rc -via {name} -resistance {_ui_resistance(res)}"
        for name, res in fit.vias
    ]


def route_estimate() -> list[str]:
    """The ``route`` stage's wire estimate, on the corner sweep's basis.

    The sweep estimates from the route guides saved in the checkpoint. The
    route session still holds its own global routes, and after
    ``repair_antennas`` or a CUGR detour those no longer match the pin
    positions, so some pins (``EST-0026``) lose their wire. Reading an empty
    segments file clears them, and ``estimate_parasitics`` then loads the saved
    guides as any later session does (issue #12633).
    """
    return [
        "read_global_route_segments /dev/null",
        "estimate_parasitics -global_routing",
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


def _liberty_units(liberty_path: str | None) -> tuple[float | None, float | None]:
    """``(kohm, pF)`` in one resistance and one capacitance unit of the Liberty
    at ``liberty_path``; ``None`` for one its header does not declare."""
    kohm: float | None = None
    pf: float | None = None
    if liberty_path is None:
        return kohm, pf
    opener = gzip.open if liberty_path.endswith(".gz") else open
    try:
        with opener(liberty_path, "rt", encoding="utf-8", errors="replace") as deck:
            for line in deck:
                if match := _RESISTANCE_UNIT_RE.match(line):
                    scale = 1.0 if match[2] else 1e-3
                    kohm = float(match[1]) * scale
                elif match := _CAPACITANCE_UNIT_RE.match(line):
                    scale = 1.0 if match[2].lower() == "p" else 1e-3
                    pf = float(match[1]) * scale
                elif line.lstrip().startswith("cell"):
                    break  # the unit declarations precede the first cell
    except OSError:
        pass
    return kohm, pf


def _override_rc(
    wire_rc: tuple[float, float], liberty_path: str | None, capacitance_in_pf: bool
) -> tuple[float | None, float | None]:
    """The override's values, given to OpenROAD in command units, as kohm/um
    and pF/um; ``None`` for a unit that is not known."""
    kohm, pf = _liberty_units(liberty_path)
    if capacitance_in_pf:
        pf = 1.0  # the session's `set_cmd_units -capacitance pF`
    resistance, capacitance = wire_rc
    return (
        None if kohm is None else resistance * kohm,
        None if pf is None else capacitance * pf,
    )


def _placement_model(
    fit: LayerRcFit,
    io_spec: dict[str, Any],
    library: dict[str, Any],
    liberty_path: str | None,
    capacitance_in_pf: bool,
) -> dict[str, Any]:
    """What ``set_wire_rc`` gave the placement estimate. The values are
    ``None`` when they come from the tech LEF, which is not read here."""
    layer: str | None = None
    rc: tuple[float | None, float | None] = (None, None)
    if "wire_rc" in library:
        model = "request.library.wire_rc"
        rc = _override_rc(library["wire_rc"], liberty_path, capacitance_in_pf)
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
    liberty_path: str | None = None,
    capacitance_in_pf: bool = True,
) -> dict[str, Any]:
    """The response's ``applied.wire_rc`` for a library with a built-in fit,
    else ``{}``. ``placement``/``global_routing`` name the reported estimates
    each OpenROAD estimator produced; one that produced none is ``None``.
    ``liberty_path`` and ``capacitance_in_pf`` give the command units an
    override was read in."""
    fit = (library or {}).get(_LAYER_RC_KEY)
    if library is None or fit is None:
        return {}
    block: dict[str, Any] = {"placement": None, "global_routing": None}
    if placement and io_spec is not None:
        block["placement"] = {
            "estimates": placement,
            **_placement_model(fit, io_spec, library, liberty_path, capacitance_in_pf),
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
    *,
    liberty_path: str,
    capacitance_in_pf: bool,
    swept: bool,
) -> dict[str, Any]:
    """:func:`applied_wire_rc` for a stage run that stops at ``target_stage``.
    ``swept``: the corner sweep returned results."""
    reached = STAGE_ORDER[: STAGE_ORDER.index(target_stage) + 1]
    routed = ["route", "corners"] if swept else ["route"]
    return applied_wire_rc(
        library,
        io_spec,
        placement=[stage for stage in ("place", "cts") if stage in reached],
        global_routing=routed if "route" in reached else [],
        liberty_path=liberty_path,
        capacitance_in_pf=capacitance_in_pf,
    )


def eco_wire_rc_fields(library: dict[str, Any] | None) -> dict[str, Any]:
    """``--eco``'s ``applied`` entry, ``{}`` without a fit: that run estimates
    from global routing only, before and after the repair."""
    fields = applied_wire_rc(
        library,
        None,
        placement=[],
        global_routing=[
            "eco.electrical_checks.before.global_routing_estimate",
            "eco.electrical_checks.after",
        ],
    )
    return {"applied": fields} if fields else {}

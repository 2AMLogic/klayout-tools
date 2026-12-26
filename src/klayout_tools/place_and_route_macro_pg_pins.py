"""Hard-macro supply pins for ``klt place-and-route`` (issue #11122).

pdngen reaches a macro's ``USE POWER``/``USE GROUND`` pin only with a via
stack from above (the macro PDN grid), so a boundary pin whose layer is
obstructed above and below cannot be connected that way. This module holds:

- the request side: the macro's supply pins and ``macros[].pg_pin_stubs``;
- :func:`stub_lines`, the Tcl that draws a same-layer stub after ``pdngen``
  (``place_and_route_macro_pg_pins.tcl``), and the parser of its report;
- the ``power.macro_pg_pins`` response block and its warnings. The contact
  check behind it is :mod:`.place_and_route_macro_pg_contact`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._tcl import tcl_literal
from .lef_header import read_lef_macro_pin_ports
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_macro_pg_contact import contact_report

_STUB_MARKER = "KLT_PG_STUB"
_WARNING = "macro P/G pin (issue #11122): "
#: Pins named by one warning before it points at the response field instead.
_WARNING_PINS = 10


def _supply_pins(pins: list[dict[str, Any]]) -> list[str]:
    return sorted(
        pin["name"]
        for pin in pins
        if (pin.get("use") or "").upper() in ("POWER", "GROUND")
    )


def _macro_power_ground_layers(
    lef_path: str, macro_cell_name: str, pins: list[dict[str, Any]]
) -> list[str]:
    """Every routing layer the macro's ``USE POWER``/``USE GROUND`` pins
    actually have ``PORT`` geometry on, in LEF declaration order (issue
    #2635).

    This is what :func:`_macro_pdn_grid_lines` needs to emit an
    ``add_pdn_connect`` for a macro PDN grid: pdngen rejects a macro grid
    that produces no shapes or vias at all (live-verified against OpenROAD
    26Q3: ``[WARNING PDN-0232] The grid "..." does not contain any shapes or
    vias`` followed by ``[ERROR PDN-0233] Failed to generate full power
    grid``), and the connection's lower layer is by definition the layer the
    macro exposes its own P/G pins on. Derived from the LEF rather than
    asked for in the request because the LEF is the authority on it and a
    caller restating it is a chance to restate it wrong.

    ``[]`` when the macro declares no P/G pin with a ``PORT`` at all -- a
    legitimate state (an analog block whose supplies are routed as ordinary
    signals), handled by the caller rather than treated as an error here.
    """
    pg_pin_names = set(_supply_pins(pins))
    if not pg_pin_names:
        return []
    ports = read_lef_macro_pin_ports(lef_path).get(macro_cell_name, {})
    layers: list[str] = []
    for pin_name, port_list in ports.items():
        if pin_name not in pg_pin_names:
            continue
        for port in port_list:
            if port["layer"] not in layers:
                layers.append(port["layer"])
    return layers


def macro_pg_record(
    lef_path: str,
    macro_cell_name: str,
    pins: list[dict[str, Any]],
    stubs: Any,
    label: str,
) -> dict[str, Any]:
    """The supply-pin fields of one validated ``request.macros[]`` record.

    ``stubs`` is the raw ``pg_pin_stubs`` value. Asking for stubs on a macro
    whose LEF gives no supply pin a ``PORT`` is an error: nothing could be
    connected.
    """
    if stubs is not None and not isinstance(stubs, bool):
        raise PlaceAndRouteError(f"{label}.pg_pin_stubs must be a boolean")
    layers = _macro_power_ground_layers(lef_path, macro_cell_name, pins)
    if stubs and not layers:
        raise PlaceAndRouteError(
            f"{label}.pg_pin_stubs needs a USE POWER/GROUND pin with PORT "
            f"geometry, and MACRO '{macro_cell_name}' in {lef_path} declares none"
        )
    return {
        "power_ground_layers": layers,
        "power_ground_pins": _supply_pins(pins),
        "pg_pin_stubs": bool(stubs),
    }


def check_stubs_have_power(
    macros: list[dict[str, Any]], power: dict[str, Any] | None
) -> None:
    """A stub starts at the PDN ``request.power`` builds, so it needs one."""
    for index, macro in enumerate(macros):
        if power is None and macro["pg_pin_stubs"]:
            raise PlaceAndRouteError(
                f"request.macros[{index}].pg_pin_stubs needs request.power: "
                "a stub starts at a strap of that power grid"
            )


def _requested(macros: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [
        (macro["instance"], pin)
        for macro in macros
        if macro.get("pg_pin_stubs")
        for pin in macro["power_ground_pins"]
    ]


def stub_lines(macros: list[dict[str, Any]]) -> list[str]:
    """Tcl run right after ``pdngen``: ``[]`` unless a macro asked for stubs,
    so every other request's script is unchanged."""
    requested = _requested(macros)
    if not requested:
        return []
    helpers = Path(__file__).with_suffix(".tcl").read_text(encoding="utf-8")
    arguments = " ".join(tcl_literal(value) for pair in requested for value in pair)
    return [*helpers.splitlines(), f"klt_pg_stubs [list {arguments}]"]


def parse_stub_report(stdout: str) -> list[dict[str, Any]]:
    """One entry per ``KLT_PG_STUB`` line of a floorplan stage's stdout."""
    entries = []
    for line in stdout.splitlines():
        marker, *fields = line.split("\t")
        if marker != _STUB_MARKER or len(fields) != 10:
            continue
        instance, pin, outcome, net, layer, *coords, reason = fields
        entries.append(
            {
                "instance": instance,
                "pin": pin,
                "outcome": outcome,
                "net": net or None,
                "layer": layer or None,
                "bbox_um": [float(c) for c in coords] if coords[0] else None,
                "reason": reason or None,
            }
        )
    return entries


def stub_fields(stage: str, completed: Any) -> dict[str, Any]:
    """The floorplan stage entry's ``macro_pg_stubs``, from its stdout; ``{}``
    for every other stage and every run that asked for no stubs.
    ``completed`` is duck-typed on ``stdout``."""
    entries = (
        parse_stub_report(completed.stdout or "") if stage == "floorplan" else None
    )
    return {"macro_pg_stubs": entries} if entries else {}


def _stub_entries(
    macros: list[dict[str, Any]], stages: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """One entry per requested pin. A pin the stage did not report is a
    failure, never an omission."""
    reported = {
        (entry["instance"], entry["pin"]): entry
        for entry in (stages[0].get("macro_pg_stubs", []) if stages else [])
    }
    return [
        reported.get((instance, pin))
        or {
            "instance": instance,
            "pin": pin,
            "outcome": "failed",
            "net": None,
            "layer": None,
            "bbox_um": None,
            "reason": "the floorplan stage reported no result for this pin",
        }
        for instance, pin in _requested(macros)
    ]


def attach(
    power_info: dict[str, Any],
    power: dict[str, Any] | None,
    macros: list[dict[str, Any]],
    stages: list[dict[str, Any]],
    def_path: str | None,
    tech_lef: str,
) -> None:
    """Set ``power_info["macro_pg_pins"]``: ``None`` without ``request.power``
    or without macros, else the contact check on ``def_path`` plus one
    ``stubs`` entry per pin ``pg_pin_stubs`` asked for."""
    power_info["macro_pg_pins"] = (
        None
        if power is None or not macros
        else {
            **contact_report(def_path, tech_lef, macros),
            "stubs": _stub_entries(macros, stages),
        }
    )


def _named(entries: list[dict[str, Any]], detail: str) -> str:
    """``instance.pin (<detail>)`` for the first few entries."""
    names = [
        f"{entry['instance']}.{entry['pin']}"
        + (f" ({entry[detail]})" if entry[detail] else "")
        for entry in entries[:_WARNING_PINS]
    ]
    if len(entries) > _WARNING_PINS:
        names.append(f"and {len(entries) - _WARNING_PINS} more")
    return "; ".join(names)


def response_warnings(power_info: dict[str, Any]) -> list[str]:
    """The ``warnings`` entries for ``power_info["macro_pg_pins"]``."""
    block = power_info.get("macro_pg_pins")
    if not block:
        return []
    warnings = []
    failed = [entry for entry in block["stubs"] if entry["outcome"] == "failed"]
    if failed:
        warnings.append(
            f"{_WARNING}pg_pin_stubs could not connect {_named(failed, 'reason')} "
            "(power.macro_pg_pins.stubs)"
        )
    if block["status"] == "unmeasured":
        warnings.append(
            f"{_WARNING}whether wiring touches the macro supply pins was not "
            f"measured: {block['reason']}"
        )
    elif block["untouched"]:
        warnings.append(
            f"{_WARNING}no wiring of its net touches "
            f"{_named(block['untouched'], 'net')} after the PDN run, so each is "
            "unpowered (power.macro_pg_pins.untouched)"
        )
    return warnings

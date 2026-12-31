"""Expose existing two-terminal signal nets at their placed macro pin."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ._tcl import tcl_literal
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_pins import pin_patterns_word


def _validate_entry(entry: Any, index: int) -> None:
    where = f"request.io.macro_pins[{index}]"
    if not isinstance(entry, dict) or set(entry) != {"port", "instance", "pin"}:
        raise PlaceAndRouteError(f"{where} requires exactly port, instance and pin")
    for key, value in entry.items():
        if not isinstance(value, str) or not value.strip():
            raise PlaceAndRouteError(f"{where}.{key} must be a non-empty string")


def _description(entry: dict[str, str]) -> str:
    return (
        f"io.macro_pins port '{entry['port']}' at '{entry['instance']}/{entry['pin']}'"
    )


def macro_pin_fields(io: dict[str, Any]) -> dict[str, Any]:
    """Validate declaration shape and uniqueness before linking the design."""
    entries = io.get("macro_pins", [])
    if not isinstance(entries, list):
        raise PlaceAndRouteError("request.io.macro_pins must be an array")
    ports: set[str] = set()
    for index, entry in enumerate(entries):
        _validate_entry(entry, index)
        port = entry["port"]
        if port in ports:
            raise PlaceAndRouteError(
                f"{_description(entry)}: port has multiple macro pin assignments"
            )
        ports.add(port)
    return {"macro_pins": entries} if entries else {}


def check_macro_targets(
    entries: list[dict[str, str]],
    macros: list[dict[str, Any]],
    floorplan: dict[str, Any],
) -> None:
    instances = {macro["instance"] for macro in macros}
    for entry in entries:
        if floorplan["method"] == "def":
            raise PlaceAndRouteError(
                f"{_description(entry)} conflicts with a supplied floorplan DEF"
            )
        if entry["instance"] not in instances:
            raise PlaceAndRouteError(
                f"{_description(entry)}: unknown request.macros instance"
            )


def check_port_geometry(
    entries: list[dict[str, str]], instance: str, port_less_pins: list[str]
) -> None:
    """Name the requested contact even when the netlist uses an internal net alias."""
    for entry in entries:
        if entry["instance"] == instance and entry["pin"] in port_less_pins:
            raise PlaceAndRouteError(
                f"{_description(entry)}: macro pin has no LEF PORT geometry"
            )


def macro_placement_lines(
    macros: list[dict[str, Any]], io_spec: dict[str, Any] | None
) -> list[str]:
    # place_macro expects a literal instance name (issues #4701, #4715).
    placement = [
        f"place_macro -macro_name {{{macro['instance']}}} "
        f"-location {{{macro['x_um']} {macro['y_um']}}} "
        f"-orientation {macro['orientation']} -exact"
        for macro in macros
    ]
    io = io_spec or {}
    entries = io.get("macro_pins")
    if not entries:
        return placement
    lines = Path(__file__).with_suffix(".tcl").read_text(encoding="utf-8").splitlines()
    lines.append("set klt_edge_ports {}")
    for edge in io.get("pin_constraints", []):
        names = pin_patterns_word(edge["pins"])
        lines.append(
            "lappend klt_edge_ports "
            f"{{*}}[ppl::parse_pin_names set_io_pin_constraint {names}]"
        )
    lines.append("set klt_macro_contacts {}")
    for entry in entries:
        args = " ".join(tcl_literal(entry[k]) for k in ("port", "instance", "pin"))
        lines.append(
            f"lappend klt_macro_contacts [klt_macro_contact {args} $klt_edge_ports]"
        )
    return [
        *lines,
        *placement,
        "foreach contact $klt_macro_contacts { klt_fix_macro_port {*}$contact }",
    ]

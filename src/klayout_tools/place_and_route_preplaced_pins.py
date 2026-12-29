"""Pre-placed top-level pins for ``klt place-and-route`` (issue #8293).

A ``floorplan.def_path`` DEF that already places every port makes PPL reject
``place_pins`` (``PPL-0107``), so the ``place`` stage omits
``set_io_pin_constraint``/``place_pins`` (:func:`place_pins_lines`) and
``io.pin_constraints`` becomes a request error
(:func:`check_preplaced_pin_constraints`). Split out of
``place_and_route_pins.py`` to keep both modules under the file-size limit.
"""

from __future__ import annotations

from typing import Any

from .place_and_route_base import PlaceAndRouteError
from .place_and_route_pins import (
    netlist_top_ports,
    pin_abutment,
    pin_constraint_lines,
    read_def_pins,
)


def def_pins_preplaced(
    floorplan: dict[str, Any], netlist_path: str, module_name: str
) -> bool:
    """``True`` when ``floorplan`` is ``method: "def"`` and the DEF at its
    ``def_path`` already places every port bit of ``module_name`` (issue
    #8293), so the ``place`` stage has nothing left for ``place_pins``.

    ``def_path`` is read as the very literal the stage script embeds in its
    ``read_def`` call -- never resolved against the request directory -- so
    this decision and the engine's own read always see the same file. Any
    unknown is ``False`` (keep ``place_pins``): a non-``"def"`` method, an
    unreadable DEF or netlist, a DEF without ``DIEAREA``, or a netlist with
    no ports at all.
    """
    if floorplan.get("method") != "def":
        return False
    pins = read_def_pins(floorplan["def_path"])
    ports = netlist_top_ports(netlist_path, module_name)
    if pins is None or not ports:
        return False
    placed = {pin["name"] for pin in pins}
    return all(port in placed for port in ports)


def check_preplaced_pin_constraints(
    floorplan: dict[str, Any],
    io_spec: dict[str, Any] | None,
    netlist_path: str,
    hdl_toplevel: str,
) -> None:
    """Issue #8293: ``io.pin_constraints`` on a DEF that already places every
    port is a request error. That DEF makes the ``place`` stage emit no
    ``set_io_pin_constraint``/``place_pins``, so the constraints could not
    take effect -- and silently ignoring them repeats #2473's failure class.
    """
    if not io_spec or not io_spec.get("pin_constraints"):
        return
    if def_pins_preplaced(floorplan, netlist_path, hdl_toplevel):
        raise PlaceAndRouteError(
            "request.io.pin_constraints cannot apply: the DEF at "
            f"request.floorplan.def_path ('{floorplan['def_path']}') already "
            "places every top-level port, so the 'place' stage runs no "
            "place_pins -- drop io.pin_constraints to continue from that DEF"
        )


def place_pins_lines(
    io_spec: dict[str, Any],
    floorplan: dict[str, Any],
    netlist_path: str,
    hdl_toplevel: str,
) -> list[str]:
    """The ``place`` stage's ``set_io_pin_constraint``/``place_pins`` lines.

    Issue #8293: ``[]`` when :func:`def_pins_preplaced` -- a ``floorplan.def_path``
    DEF that already places every port makes PPL reject ``place_pins``
    (``PPL-0107``). The decision is made in Python, so every other request's
    script stays byte-identical.
    """
    if def_pins_preplaced(floorplan, netlist_path, hdl_toplevel):
        return []
    lines = [
        *pin_constraint_lines(io_spec.get("pin_constraints", [])),
        f"place_pins -hor_layers {io_spec['layer_h']} -ver_layers {io_spec['layer_v']}",
    ]
    if io_spec.get("macro_pins"):
        # PPL skips fixed BPins. Avoid invoking it when every port is fixed.
        return [
            "foreach term [[ord::get_db_block] getBTerms] {",
            "  if {[$term getFirstPinPlacementStatus] in {FIRM LOCKED COVER}} continue",
            *["  " + line for line in lines],
            "  break",
            "}",
        ]
    return lines


def def_pin_fields(
    def_path: str | None, io_spec: dict[str, Any] | None, netlist: str, top: str
) -> dict[str, Any]:
    """Pin locations come from the DEF, assignments from the request."""
    if def_path is None:
        return {"pins": None, "pin_abutment": None}
    io = io_spec or {}
    pins = read_def_pins(def_path)
    macro_ports = {entry["port"] for entry in io.get("macro_pins", [])}
    for pin in pins or []:
        if pin["name"] in macro_ports:
            pin["edge"] = None
    return {
        "pins": pins,
        "pin_abutment": pin_abutment(
            io.get("pin_constraints"), netlist_top_ports(netlist, top), pins
        ),
    }

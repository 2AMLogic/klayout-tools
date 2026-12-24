"""Check that OpenROAD preserved renamed DEF port bindings in its route netlist."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from ._verilog_netlist_expr import VerilogNetlistError
from ._verilog_netlist_parse import gate_level_assignments
from .extract_spef_def import def_statements, def_tokens
from .lef_header import lef_bus_bounds, lef_bus_pin, read_lef_header
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_post_route import post_route_step


def _pin_section(def_path: str) -> str:
    """Read through the write_def PINS section, leaving routed geometry on disk."""
    with open(def_path, encoding="utf-8-sig") as stream:
        for line in stream:
            if re.match(r"^\s*PINS\b", line):
                break
        else:
            return ""
        lines = [line]
        for line in stream:
            lines.append(line)
            if line.strip() == "END PINS":
                break
    return "".join(lines)


def _renamed_pins(def_path: str) -> Iterator[tuple[str, str, str]]:
    statements = def_statements(_pin_section(def_path))
    if next(statements, None) is None:
        return

    for record in statements:
        if record == "END PINS":
            return
        tokens = list(def_tokens(record))
        if len(tokens) < 3 or tokens[0] != "-":
            raise PlaceAndRouteError(f"invalid DEF pin record: {record!r}")
        clauses = {
            key: value
            for plus, key, value in zip(tokens, tokens[1:], tokens[2:], strict=False)
            if plus == "+"
        }
        pin = tokens[1]
        net = clauses.get("NET", pin)
        if net != pin:
            yield pin, net, clauses.get("DIRECTION", "")
    raise PlaceAndRouteError("incomplete DEF PINS section")


#: A DEF bus bit, the one DEF name whose brackets are not part of the name:
#: a plain identifier and one trailing index (``b[0]7`` is a scalar net).
_DEF_BUS_BIT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*\[-?\d+\]")
_DEF_ESCAPE_RE = re.compile(r"\\(.)")
#: A DEF escape that keeps a bracket or backslash literal (``b\[0\]7``).
_DEF_LITERAL_RE = re.compile(r"\\[\[\]\\]")


def _def_name(name: str) -> str:
    r"""Spell a DEF name as the Verilog parser spells the same net.

    A DEF escape is dropped unless it guards a literal bracket or backslash,
    which stays escaped, the parser's own encoding of a literal name.
    OpenROAD's ``write_def`` leaves the brackets of a renamed net bare
    (``b[0]7``) where ``write_verilog`` escapes the identifier, so bare
    brackets are literal as well. Only a bus bit (``b[0]``) keeps them, which
    keeps it distinct from ``b\[0\]``.
    """
    plain = _DEF_ESCAPE_RE.sub(r"\1", name)
    if _DEF_LITERAL_RE.search(name) is None and _DEF_BUS_BIT_RE.fullmatch(plain):
        return plain
    return plain.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _is_bound(
    pin: str, net: str, direction: str, ports: dict[str, str], assigns: dict[str, str]
) -> bool:
    pin, net = _def_name(pin), _def_name(net)
    if direction not in {"INPUT", "OUTPUT"} or ports.get(pin) != direction.lower():
        return False
    sink, source = (net, pin) if direction == "INPUT" else (pin, net)
    seen: set[str] = set()
    while sink in assigns and sink not in seen:
        seen.add(sink)
        sink = assigns[sink]
        if sink == source:
            return True
    return False


def _lef_input_pins(pins: Iterable[dict[str, Any]]) -> set[str]:
    """Identify input pins and unambiguous all-input vectors."""
    directions: dict[str, str | None] = {}
    buses: dict[str, list[tuple[int, str]]] = {}
    for pin in pins:
        name = pin["name"]
        directions[name] = pin["direction"] if name not in directions else None
        if bit := lef_bus_pin(name):
            base, index = bit
            buses.setdefault(base, []).append((index, name))

    inputs = {name for name, direction in directions.items() if direction == "INPUT"}
    for base, bits in buses.items():
        indices = {index for index, _ in bits}
        if base in directions:
            inputs.discard(base)
        elif (
            len(indices) == len(bits)
            and lef_bus_bounds(indices) is not None
            and all(name in inputs for _, name in bits)
        ):
            inputs.add(base)
    return inputs


def _cell_inputs(lef_paths: Iterable[str]) -> dict[str, set[str]]:
    """Pins known to be loads in every loaded LEF definition of their cell."""
    inputs: dict[str, set[str]] = {}
    for path in lef_paths:
        for macro in read_lef_header(path)["macros"]:
            pins = _lef_input_pins(macro["pins"])
            name = macro["name"]
            if name in inputs:
                pins.intersection_update(inputs[name])
            inputs[name] = pins
    return inputs


@post_route_step("verilog_port_bindings")
def audit_verilog_port_bindings(
    def_path: str, verilog_path: str, top: str, cell_lefs: Iterable[str] = ()
) -> None:
    """Reject a routed artifact pair when a directional binding cannot be proved."""
    renamed = list(_renamed_pins(def_path))
    if not renamed:
        return
    reason = ""
    try:
        ports, assigns = gate_level_assignments(
            Path(verilog_path).read_text(encoding="utf-8"), top, _cell_inputs(cell_lefs)
        )
    except (OSError, UnicodeError, VerilogNetlistError) as exc:
        reason = f" ({exc})"
        unverified = renamed
    else:
        unverified = [
            binding for binding in renamed if not _is_bound(*binding, ports, assigns)
        ]
    if unverified:
        pairs = ", ".join(f"{pin} -> {net}" for pin, net, _ in unverified)
        raise PlaceAndRouteError(
            f"cannot verify DEF port-to-net bindings in routed Verilog: {pairs}{reason}"
        )

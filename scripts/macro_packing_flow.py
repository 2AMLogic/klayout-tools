"""The routing and project-check flow a case declares (#10005).

The second Phase 4 increment feeds the legal candidates a search keeps
(:mod:`macro_packing_candidates`) through the existing routing and
project-check flow: ``klt gen-compose`` routes ``connectivity[]`` with its
``routing`` object, then the declared project checks (``klt drc``, ``klt
lvs``) judge the routed stream. A case declares that flow beside its
geometry: :class:`Net`, a connection between two block ports, exactly as
``klt gen-compose`` ``connectivity[]`` names it; the ``router`` object the
candidates are routed with; and the ``checks`` to run on the routed stream.
:func:`load_flow` reads the three, or none of them when a case declares no
flow, so such a case keeps its previous behavior.

Standard library only, like the verifier: every failure to validate a
declaration raises :class:`InputError`, which carries the
``docs/json-contract.md`` error code. :mod:`macro_packing_route` is the
consumer; nothing here routes or checks anything.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from macro_packing_variants import _fail, _name, _need

#: The project checks the flow can run on a routed stream, by CLI verb.
CHECKS = ("drc", "lvs")
#: ``router`` keys every case may carry, beside the two it needs.
ROUTER_KEYS = ("cross_block_layer_role", "cross_block_width_um")


@dataclass(frozen=True)
class Net:
    """A connection to route: ``pins`` are ``(block, port)`` pairs."""

    name: str
    pins: tuple[tuple[str, str], ...]


def _number(value: Any, where: str, code: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(code, f"{where} must be a number, got {value!r}")
    if not math.isfinite(value) or value <= 0:
        _fail(code, f"{where} must be a positive finite number")
    return value


def _object(value: Any, where: str, code: str) -> dict:
    if not isinstance(value, dict):
        _fail(code, f"{where} must be an object")
    return value


def _keys(raw: dict, allowed: tuple[str, ...], where: str, code: str) -> None:
    unknown = sorted(set(raw) - set(allowed))
    if unknown:
        _fail(code, f"{where} has no field '{unknown[0]}'")


def _endpoint(raw: Any, where: str, footprints: dict) -> tuple[str, str]:
    """``{block, port}``: a known block and a port every variant of it declares."""
    entry = _object(raw, where, "invalid_connectivity")
    _keys(entry, ("block", "port"), where, "invalid_connectivity")
    block = _name(_need(entry, "block", where), f"{where}.block")
    port = _name(_need(entry, "port", where), f"{where}.port")
    if block not in footprints:
        _fail("invalid_connectivity", f"{where} names unknown footprint '{block}'")
    undeclared = [v.name for v in footprints[block].shapes if port not in ports_of(v)]
    if undeclared:
        _fail(
            "invalid_connectivity",
            f"{where}: variant '{undeclared[0]}' of '{block}' declares no port "
            f"'{port}'",
        )
    return block, port


def ports_of(variant) -> set[str]:
    """The names of the ports a rectangle declares."""
    return {p.name for p in variant.ports}


def _net(raw: Any, index: int, footprints: dict) -> Net:
    at = f"connectivity[{index}]"
    entry = _object(raw, at, "invalid_connectivity")
    _keys(entry, ("net", "pins"), at, "invalid_connectivity")
    raw_pins = _need(entry, "pins", at)
    if not isinstance(raw_pins, list) or len(raw_pins) < 2:
        _fail("invalid_connectivity", f"{at}.pins must name at least two block ports")
    return Net(
        _name(_need(entry, "net", at), f"{at}.net"),
        tuple(
            _endpoint(pin, f"{at}.pins[{n}]", footprints)
            for n, pin in enumerate(raw_pins)
        ),
    )


def load_connectivity(doc: dict, footprints: dict) -> tuple[Net, ...]:
    """``connectivity[]`` as the nets to route; empty when none is declared."""
    raw = doc.get("connectivity")
    if raw is None:
        return ()
    if not isinstance(raw, list):
        _fail("invalid_connectivity", "connectivity must be an array")
    nets = tuple(_net(entry, index, footprints) for index, entry in enumerate(raw))
    names = [net.name for net in nets]
    if len(set(names)) != len(names):
        repeated = sorted({n for n in names if names.count(n) > 1})[0]
        _fail("invalid_connectivity", f"connectivity repeats the net name '{repeated}'")
    return nets


def load_router(doc: dict, nets: tuple[Net, ...]) -> dict[str, Any] | None:
    """The ``klt gen-compose`` ``routing`` object, when the case declares one.

    A net needs a router to be routed and a router needs a net; a case that
    declares one without the other gives no verdict.
    """
    raw = doc.get("router")
    if raw is None:
        if nets:
            _fail("invalid_router", "connectivity needs a router to be routed")
        return None
    where = "router"
    entry = _object(raw, where, "invalid_router")
    _keys(entry, ("layer_role", "width_um", *ROUTER_KEYS), where, "invalid_router")
    if not nets:
        _fail("invalid_router", "a router needs connectivity to route")
    _name(_need(entry, "layer_role", where), f"{where}.layer_role")
    _number(_need(entry, "width_um", where), f"{where}.width_um", "invalid_router")
    for key in ROUTER_KEYS:
        if entry.get(key) is not None and key.endswith("width_um"):
            _number(entry[key], f"{where}.{key}", "invalid_router")
    if entry.get("cross_block_layer_role") is not None:
        _name(entry["cross_block_layer_role"], f"{where}.cross_block_layer_role")
    return entry


def _check(kind: str, raw: Any, nets: tuple[Net, ...]) -> dict[str, Any]:
    where = f"checks.{kind}"
    if not nets:
        _fail("invalid_checks", "checks run on a routed stream: declare connectivity")
    entry = _object(raw, where, "invalid_checks")
    _keys(entry, ("deck", "reference", "top"), where, "invalid_checks")
    _name(_need(entry, "deck", where), f"{where}.deck")
    if kind == "lvs":
        _name(_need(entry, "reference", where), f"{where}.reference")
    if entry.get("top") is not None:
        _name(entry["top"], f"{where}.top")
    return {"kind": kind, **entry}


def load_checks(doc: dict, nets: tuple[Net, ...]) -> dict[str, dict[str, Any]]:
    """``checks`` by name: the project checks to run on the routed stream."""
    raw = doc.get("checks")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        _fail("invalid_checks", "checks must be an object")
    unknown = sorted(set(raw) - set(CHECKS))
    if unknown:
        _fail("invalid_checks", f"checks has no check '{unknown[0]}'")
    return {kind: _check(kind, spec, nets) for kind, spec in raw.items()}


def load_flow(doc: dict, footprints: dict) -> tuple[tuple[Net, ...], dict | None, dict]:
    """``(connectivity, router, checks)`` as a case declares its flow."""
    nets = load_connectivity(doc, footprints)
    return nets, load_router(doc, nets), load_checks(doc, nets)

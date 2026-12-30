"""Normalize a flat, four-terminal complementary CMOS cell for row planning.

The versioned library handoffs are specified in docs/design/cmos-row-contract.md.
"""

from __future__ import annotations

import math
import re
import sys
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Literal, TypedDict

from ._spice_number import NUMBER_RE, suffix_scale
from ._spice_text import logical_lines
from ._spice_tokens import split_spice_tokens
from .netlist_normalize import split_params
from .pdk_models import (
    GEOMETRY_STYLE_BARE_UM,
    build_subckt_to_class_map,
    geometry_style_for_family,
)


class RowError(ValueError):
    """A normalization failure with a stable, machine-readable code."""

    def __init__(self, code: str, detail: str):
        self.code = code
        super().__init__(detail)


class RowDevice(TypedDict):
    id: str
    model: str
    polarity: str
    terminals: dict[str, str]
    w_um: float
    l_um: float
    w_dbu: int
    l_dbu: int


class PortConstraint(TypedDict, total=False):
    edge: str
    x_dbu: int


class RowInput(TypedDict):
    schema_version: Literal["klt.cmos_row.input/1"]
    cell: str
    pdk: str
    dbu_um: float
    devices: list[RowDevice]
    ports: list[str]
    rails: dict[str, str]
    bodies: dict[str, str]
    pinned_order: dict[str, list[str]]
    port_constraints: dict[str, PortConstraint]


class OrientedDevice(TypedDict):
    id: str
    left: Literal["D", "S"]
    right: Literal["D", "S"]


class GatePair(TypedDict):
    n: str
    p: str
    net: str


class RowPlan(TypedDict):
    schema_version: Literal["klt.cmos_row.plan/1"]
    rows: dict[str, list[OrientedDevice]]
    breaks_before: dict[str, list[str]]
    gate_pairs: list[GatePair]


_NAME = re.compile(r"[a-zA-Z0-9_.$!:/+<>\[\]-]+")
_M_CLASSES = {"nmos": "nfet", "pmos": "pfet", "nfet": "nfet", "pfet": "pfet"}
_EDGES = ("top", "bottom", "left", "right")


def _select_cell(text: str, top: str) -> tuple[list[str], list[str], set[str]]:
    # Source presence matters: the digest supplies default W/L and omits
    # subcircuit instances. Keep the original card IDs and port declaration.
    cells: dict[str, tuple[list[str], list[str]]] = {}
    active = ""
    cards = logical_lines(text)
    for index, line in enumerate(cards):
        words = line.split()
        card = words[0].lower()
        if card == ".subckt":
            if active or len(words) < 2 or words[1].upper() in cells:
                raise RowError(
                    "invalid_subcircuit", f"Invalid or duplicate header: {line}"
                )
            active = words[1].upper()
            cells[active] = (words[1:], [])
        elif card == ".ends":
            if not active or [w.upper() for w in words[1:]] not in ([], [active]):
                raise RowError("invalid_subcircuit", f"Unexpected {line}")
            active = ""
        elif line.lower() == ".end" and not active and index == len(cards) - 1:
            break
        elif not active or card.startswith("."):
            # Directives such as .global and .option scale can affect other cells.
            raise RowError("unsupported_connectivity", f"Unsupported card: {line}")
        else:
            cells[active][1].append(line)
    if active or top.upper() not in cells:
        raise RowError(
            "invalid_subcircuit", f"Missing or unterminated subcircuit for {top!r}"
        )
    header, lines = cells[top.upper()]
    return header, lines, set(cells)


def _dimension(raw: str, label: str, dbu: Fraction, bare_um: bool) -> tuple[float, int]:
    match = NUMBER_RE.fullmatch(raw)
    if not match:
        raise RowError(
            "invalid_dimension", f"{label} requires an explicit numeric literal"
        )
    mantissa, suffix = match.groups()
    # Reject overflow/underflow before building a rational with a huge exponent.
    value = float(mantissa)
    if not math.isfinite(value) or value <= 0:
        raise RowError("invalid_dimension", f"{label} must be positive and finite")
    um = Fraction(mantissa)
    if suffix or "e" in mantissa.lower() or not bare_um:
        um *= Fraction(str(suffix_scale(suffix))) * 1_000_000
    try:
        physical = float(um)
    except OverflowError as exc:
        raise RowError("invalid_dimension", f"{label} overflows micrometres") from exc
    units = round(um / dbu)
    if not units or not physical:
        raise RowError("invalid_dimension", f"{label} underflows or rounds to zero DBU")
    return physical, units


def _mos_class(
    kind: str, name: str, model: str, models: dict[str, str], cells: set[str]
) -> str:
    if kind == "X":
        if model not in models:
            raise RowError(
                "unsupported_device", f"{name} calls unsupported subcircuit {model!r}"
            )
        if model.upper() in cells:
            raise RowError(
                "ambiguous_model", f"{name}: {model!r} also names a local subcircuit"
            )
    device_class = models.get(model) or _M_CLASSES.get(model)
    if device_class is None:
        raise RowError(
            "ambiguous_model", f"{name}: unresolved MOS polarity for {model!r}"
        )
    return device_class


def _is_unit_count(raw: str) -> bool:
    match = NUMBER_RE.fullmatch(raw)
    if match is None:
        return False
    mantissa, suffix = match.groups()
    try:
        # Compare against the exact reciprocal so a near-unit value stays distinct.
        return Decimal(mantissa) == 1 / Fraction(str(suffix_scale(suffix)))
    except InvalidOperation:
        return False


def _device(
    line: str,
    models: dict[str, str],
    cells: set[str],
    nets: dict[str, str],
    dbu: Fraction,
    family_bare_um: bool,
) -> RowDevice:
    name, *args = split_spice_tokens(line)
    device_id = name.upper()
    kind = device_id[0]
    if kind not in ("M", "X"):
        raise RowError("unsupported_device", f"Unsupported row card {name}")
    positional, params = split_params(args)
    model = positional[-1].lower() if positional else ""
    device_class = _mos_class(kind, name, model, models, cells)
    if len(positional) != 5:
        raise RowError("unsupported_connectivity", f"{name} needs D G S B and a model")
    if not all(_NAME.fullmatch(token) for token in [name, *positional[:-1]]):
        raise RowError(
            "unsupported_connectivity", f"{name}: expected simple net and device names"
        )

    for key in sorted(params.keys() - {"w", "l"}):
        value = params[key]
        if key not in ("nf", "m", "mult") or not _is_unit_count(value):
            raise RowError(
                "unsupported_device", f"{name}: unsupported parameter {key}={value}"
            )
    bare_um = kind == "X" and family_bare_um
    w_um, w_dbu = _dimension(params.get("w", ""), f"{name}.W", dbu, bare_um)
    l_um, l_dbu = _dimension(params.get("l", ""), f"{name}.L", dbu, bare_um)
    terminals = {
        pin: nets.setdefault(net.upper(), net.upper())
        for pin, net in zip("DGSB", positional[:-1], strict=True)
    }
    return RowDevice(
        id=device_id,
        model=model,
        polarity={"nfet": "n", "pfet": "p"}[device_class],
        terminals=terminals,
        w_um=w_um,
        l_um=l_um,
        w_dbu=w_dbu,
        l_dbu=l_dbu,
    )


def _resolve_roles(
    roles: Mapping[str, str],
    expected: set[str],
    nets: dict[str, str],
) -> dict[str, str]:
    if set(roles) != expected:
        raise RowError(
            "unsupported_connectivity", f"Expected net roles {sorted(expected)}"
        )
    result = {}
    for role, net in roles.items():
        if not isinstance(net, str) or net.upper() not in nets:
            raise RowError(
                "unsupported_connectivity", f"Unknown net {net!r} for {role}"
            )
        result[role] = nets[net.upper()]
    return result


def _orders(
    pinned: Mapping[str, Sequence[str]],
    devices: list[RowDevice],
) -> dict[str, list[str]]:
    result = {}
    for polarity, order in pinned.items():
        expected = [d["id"] for d in devices if d["polarity"] == polarity]
        if isinstance(order, str) or not all(isinstance(i, str) for i in order):
            raise RowError("invalid_order", f"Expected a list of {polarity} device IDs")
        ids = [i.upper() for i in order]
        if polarity not in ("n", "p") or sorted(ids) != sorted(expected):
            raise RowError(
                "invalid_order", f"Expected a permutation of {expected}, got {ids}"
            )
        result[polarity] = ids
    return result


def _port_spellings(ports: Sequence[str]) -> dict[str, str]:
    if isinstance(ports, (bytes, str)) or not isinstance(ports, Sequence):
        raise RowError("invalid_port_constraint", "Expected a sequence of port names")
    spellings = {}
    for name in ports:
        if not isinstance(name, str) or not name or name.upper() in spellings:
            raise RowError(
                "invalid_port_constraint", f"Invalid or repeated port {name!r}"
            )
        spellings[name.upper()] = name
    return spellings


def normalize_port_constraints(
    constraints: Mapping[str, PortConstraint] | None,
    ports: Sequence[str],
) -> dict[str, PortConstraint]:
    """Validate boundary requests and key them by declared spelling."""
    spellings = _port_spellings(ports)
    if constraints is None:
        return {}
    if not isinstance(constraints, Mapping):
        raise RowError("invalid_port_constraint", "Expected a map of port constraints")
    result: dict[str, PortConstraint] = {}
    for name, request in constraints.items():
        port = spellings.get(name.upper()) if isinstance(name, str) else None
        if port is None or port in result:
            raise RowError(
                "invalid_port_constraint", f"Unknown or repeated port {name!r}"
            )
        if (
            not isinstance(request, Mapping)
            or not request
            or set(request) - {"edge", "x_dbu"}
        ):
            raise RowError(
                "invalid_port_constraint", f"{port}: expected edge and/or x_dbu"
            )
        if "edge" in request and request["edge"] not in _EDGES:
            raise RowError("invalid_port_constraint", f"{port}: unknown boundary edge")
        if "x_dbu" in request and type(request["x_dbu"]) is not int:
            raise RowError(
                "invalid_port_constraint", f"{port}: x_dbu must be an integer"
            )
        result[port] = request.copy()
    return result


def normalize_spice_row(
    path: str | Path | bytes,
    *,
    top: str,
    pdk: str,
    dbu_um: float,
    rails: Mapping[str, str],
    bodies: Mapping[str, str],
    pinned_order: Mapping[str, Sequence[str]] | None = None,
    port_constraints: Mapping[str, PortConstraint] | None = None,
) -> RowInput:
    """Read a named leaf into klt.cmos_row.input/1 from a path or UTF-8 bytes.

    Pass bytes when the caller needs to reuse the exact source snapshot. Raise
    RowError on invalid SPICE or row options.
    """
    if pdk not in ("sky130", "gf180mcu"):
        raise RowError("unsupported_pdk", f"No CMOS row contract for {pdk!r}")
    if type(dbu_um) not in (int, float) or not 0 < dbu_um <= sys.float_info.max:
        raise RowError("invalid_dimension", "dbu_um must be positive and finite")
    text = (
        path.decode("utf-8")
        if isinstance(path, bytes)
        else Path(path).read_text("utf-8")
    )
    header, lines, cells = _select_cell(text, top)
    cell, *ports = header
    nets = {p.upper(): p for p in ports}
    if (
        "PARAMS:" in nets
        or len(nets) != len(ports)
        or not all(_NAME.fullmatch(n) for n in header)
    ):
        raise RowError(
            "unsupported_connectivity", f"{cell}: invalid or repeated port name"
        )
    models = build_subckt_to_class_map(pdk)
    dbu = Fraction(str(dbu_um))
    bare_um = geometry_style_for_family(pdk) == GEOMETRY_STYLE_BARE_UM
    devices = sorted(
        (_device(line, models, cells, nets, dbu, bare_um) for line in lines),
        key=lambda d: d["id"],
    )
    ids = set()
    for device in devices:
        if device["id"] in ids:
            raise RowError("duplicate_device", f"Repeated instance {device['id']}")
        ids.add(device["id"])
    rail_nets = _resolve_roles(rails, {"vdd", "vss"}, nets)
    body_nets = _resolve_roles(bodies, {"n", "p"}, nets)
    if rail_nets["vdd"] == rail_nets["vss"]:
        raise RowError(
            "unsupported_connectivity", f"{cell} needs distinct supply rails"
        )
    if {d["polarity"] for d in devices} != {"n", "p"}:
        raise RowError("unsupported_connectivity", f"{cell} needs both MOS polarities")
    for d in devices:
        if d["terminals"]["B"] != body_nets[d["polarity"]]:
            raise RowError(
                "unsupported_connectivity", f"{d['id']}: B differs from declared body"
            )
    return RowInput(
        schema_version="klt.cmos_row.input/1",
        cell=cell,
        pdk=pdk,
        dbu_um=dbu_um,
        devices=devices,
        ports=ports,
        rails=rail_nets,
        bodies=body_nets,
        pinned_order=_orders(pinned_order or {}, devices),
        port_constraints=normalize_port_constraints(port_constraints, ports),
    )

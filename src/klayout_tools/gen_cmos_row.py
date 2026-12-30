"""``klt gen cmos_row``: a complementary CMOS row from a SPICE subcircuit.

:func:`generate_row` runs the row stages of docs/design/cmos-row-contract.md in
order (normalize, plan, schedule, complete, route) and publishes the GDS
together with its ``klt.cmos_row.report/1`` document: both or neither. The
command surface is documented in docs/cli/gen-cmos-row.md.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._layout import write_layout
from ._provenance import INPUT_ROLE_NETLIST, build_provenance
from .cmos_row import RowError, RowInput, RowPlan, normalize_spice_row
from .cmos_row_geometry import complete_row_geometry
from .cmos_row_plan import plan_row
from .cmos_row_router import route_row, routed_layout
from .cmos_row_schedule import schedule_row
from .pdk_families import pdk_variant_family
from .signoff_publish import publish_together

GENERATOR = "cmos_row"
REPORT_SCHEMA = "klt.cmos_row.report/1"
#: Database unit of the stream, of ``x_dbu`` requests and of every reported
#: coordinate, in micrometres.
DBU_UM = 0.001
_FAMILIES = ("sky130", "gf180mcu")
_SUFFIXES = (".gds", ".oas")
_SUMMARY = (
    "Complementary CMOS row (sky130, gf180mcu 3.3 V) placed and routed from a "
    "flat MOS SPICE subcircuit, with a klt.cmos_row.report/1 document"
)
#: ``(name, type, description)`` of every accepted ``params`` key.
_PARAMS = (
    (
        "netlist",
        "string",
        "SPICE file holding the subcircuit (required); relative to the --params "
        "file's directory, else to the working directory",
    ),
    ("top", "string", "name of the .subckt to lay out (required)"),
    ("rails", "object", "supply nets, {'vdd': net, 'vss': net} (required)"),
    ("bodies", "object", "body nets, {'n': net, 'p': net} (required)"),
    (
        "pinned_order",
        "object",
        "left-to-right device order, {'n': [instance, ...], 'p': [...]}",
    ),
    (
        "port_constraints",
        "object",
        "exact boundary requests, {port: {'edge': ..., 'x_dbu': ...}}",
    ),
    (
        "report",
        "string",
        "report path (default: the output path with its suffix replaced by .row.json)",
    ),
    ("max_nodes", "int", "planner and router search budget (default 100000)"),
)
_REQUIRED = ("netlist", "top", "rails", "bodies")
_STRINGS = ("netlist", "top", "report")
_OBJECTS = ("rails", "bodies", "pinned_order", "port_constraints")


@dataclass(frozen=True)
class RowOutputs:
    """The published pair: the report document and where the two files are."""

    report: dict[str, Any]
    gds_path: str
    report_path: str


def list_entry() -> dict[str, Any]:
    """This generator's ``klt gen --list`` entry."""
    return {
        "name": GENERATOR,
        "summary": _SUMMARY,
        "params": [
            {"name": name, "type": kind, "default": None, "description": text}
            for name, kind, text in _PARAMS
        ],
    }


def _check_params(params: Mapping[str, Any]) -> None:
    """The shape of ``params``; net, device and port names are the row's checks."""
    unknown = sorted(set(params) - {name for name, _, _ in _PARAMS})
    missing = [name for name in _REQUIRED if name not in params]
    if unknown or missing:
        raise RowError(
            "invalid_params",
            f"cmos_row params: unknown {unknown}, missing {missing}",
        )
    for name in _STRINGS:
        if name in params and not (isinstance(params[name], str) and params[name]):
            raise RowError("invalid_params", f"params.{name} must be a path or name")
    for name in _OBJECTS:
        if name in params and not isinstance(params[name], Mapping):
            raise RowError("invalid_params", f"params.{name} must be a JSON object")
    for order in params.get("pinned_order", {}).values():
        if not isinstance(order, list):
            raise RowError("invalid_order", "params.pinned_order values must be lists")


def _resolve_pdk(pdk: str | None) -> tuple[str, str | None]:
    """``--pdk`` as ``(family, variant)``; a bare family name has no variant."""
    if not pdk:
        raise RowError("invalid_params", "cmos_row needs --pdk (or $PDK)")
    family = pdk_variant_family(pdk)
    if family not in _FAMILIES:
        raise RowError(
            "unsupported_pdk",
            f"No CMOS row for {pdk!r}; supported families: {', '.join(_FAMILIES)}",
        )
    return family, None if pdk == family else pdk


def _normalize(netlist: str, family: str, params: Mapping[str, Any]) -> RowInput:
    try:
        return normalize_spice_row(
            netlist,
            top=params["top"],
            pdk=family,
            dbu_um=DBU_UM,
            rails=params["rails"],
            bodies=params["bodies"],
            pinned_order=params.get("pinned_order"),
            port_constraints=params.get("port_constraints"),
        )
    except RowError:
        raise
    except (OSError, ValueError) as exc:  # unreadable, or not UTF-8 text
        raise RowError(
            "unreadable_netlist", f"could not read netlist '{netlist}': {exc}"
        ) from exc


def _destinations(
    params: Mapping[str, Any],
    output: str | None,
    cell: str,
    inputs: tuple[str, ...],
) -> tuple[str, str]:
    """The GDS and report paths, checked before any layout work."""
    if output is None:
        if os.path.basename(cell) != cell:
            raise RowError("invalid_params", f"Cell {cell!r} needs an explicit -o path")
        output = f"{cell}.gds"
    stem, suffix = os.path.splitext(output)
    if suffix.lower() not in _SUFFIXES:
        raise RowError("invalid_params", f"Output must end in .gds or .oas: {output}")
    report = params.get("report") or f"{stem}.row.json"
    for path in (output, report):
        if not os.path.isdir(os.path.dirname(os.path.abspath(path))):
            raise RowError("write_failed", f"output directory does not exist: {path}")
    taken = {os.path.realpath(path) for path in inputs}
    written = {os.path.realpath(path) for path in (output, report)}
    if len(written) != 2 or written & taken:
        raise RowError(
            "invalid_params",
            f"output {output} and report {report} must be two files other than "
            "the inputs",
        )
    return output, report


def row_report(
    plan: RowPlan,
    geometry: Mapping,
    routing: Mapping,
    *,
    provenance: dict[str, Any],
) -> dict[str, Any]:
    """The ``klt.cmos_row.report/1`` document of one routed row.

    It holds no path and no time, so identical inputs give identical bytes
    wherever the outputs go.
    """
    left, _, right, _ = geometry["bounds_dbu"]
    return {
        "schema_version": REPORT_SCHEMA,
        "cell": geometry["cell"],
        "pdk": geometry["pdk"],
        "dbu_um": geometry["dbu_um"],
        "width_dbu": right - left,
        "break_counts": {pol: len(plan["breaks_before"][pol]) for pol in ("n", "p")},
        "orientations": plan["rows"],
        "gate_pairs": plan["gate_pairs"],
        "aligned_pair_count": len(plan["gate_pairs"]),
        "ports": routing["ports"],
        "provenance": provenance,
    }


def _build(
    row: RowInput, variant: str | None, params: Mapping[str, Any], cell: str
) -> tuple[RowPlan, dict[str, Any], Mapping]:
    """Plan, size, draw and route ``row`` under the top cell name ``cell``."""
    limits = {"max_nodes": params["max_nodes"]} if "max_nodes" in params else {}
    plan = plan_row(row, **limits)
    geometry = {
        **complete_row_geometry(row, schedule_row(row, plan)),
        "cell": cell,
    }
    routing = route_row(
        geometry,
        ports=row["ports"],
        port_constraints=row["port_constraints"],
        variant=variant,
        **limits,
    )
    return plan, geometry, routing


def _stream(geometry: Mapping, routing: Mapping, suffix: str) -> bytes:
    """The reproducible GDS or OASIS bytes of the routed row."""
    try:
        with tempfile.TemporaryDirectory(prefix="klt-cmos-row-") as scratch:
            path = os.path.join(scratch, f"row{suffix}")
            write_layout(routed_layout(geometry, routing), path, OSError)
            return Path(path).read_bytes()
    except OSError as exc:
        raise RowError("write_failed", f"could not render the layout: {exc}") from exc


def _publish(files: list[tuple[str, bytes]]) -> None:
    try:
        publish_together(files)
    except OSError as exc:
        raise RowError(
            "write_failed",
            f"could not write {exc.filename or 'the outputs'}: "
            f"{exc.strerror or exc}; no output was changed",
        ) from exc


def generate_row(
    params: Mapping[str, Any],
    *,
    pdk: str | None,
    cell_name: str | None = None,
    output: str | None = None,
    params_file: str | None = None,
) -> RowOutputs:
    """Generate one row and publish its GDS and report.

    ``pdk`` is a family (``sky130``, ``gf180mcu``) or variant name;
    ``cell_name`` defaults to the subcircuit's name and ``output`` to
    ``<cell>.gds``. ``params_file`` anchors a relative ``params.netlist``.
    Raise :class:`~klayout_tools.cmos_row.RowError` with a row stage's code, or
    ``invalid_params``, ``unreadable_netlist`` or ``write_failed``; a raise
    leaves every destination as it was.
    """
    _check_params(params)
    family, variant = _resolve_pdk(pdk)
    base = os.path.dirname(os.path.abspath(params_file)) if params_file else ""
    netlist = os.path.join(base, params["netlist"])
    row = _normalize(netlist, family, params)
    cell = cell_name or row["cell"]
    inputs = (netlist, params_file) if params_file else (netlist,)
    gds_path, report_path = _destinations(params, output, cell, inputs)
    plan, geometry, routing = _build(row, variant, params, cell)
    report = row_report(
        plan,
        geometry,
        routing,
        provenance=build_provenance(input_path=netlist, input_role=INPUT_ROLE_NETLIST),
    )
    document = json.dumps(report, indent=2) + "\n"
    stream = _stream(geometry, routing, os.path.splitext(gds_path)[1])
    _publish([(gds_path, stream), (report_path, document.encode("utf-8"))])
    return RowOutputs(report, gds_path, report_path)

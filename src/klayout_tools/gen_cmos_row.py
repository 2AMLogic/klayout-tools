"""``klt gen cmos_row``: a complementary CMOS row from a SPICE subcircuit.

:func:`generate_row` runs the row stages of docs/design/cmos-row-contract.md in
order (normalize, plan, schedule, complete, route) and publishes the GDS
together with its ``klt.cmos_row.report/1`` document: both or neither. The
command surface is documented in docs/cli/gen-cmos-row.md.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from ._file_directory import FileDirectory, pin_file
from ._layout import load_layout, write_layout
from ._provenance import INPUT_ROLE_NETLIST, build_provenance, content_hash_bytes
from .cmos_row import RowError, RowInput, RowPlan, normalize_spice_row
from .cmos_row_geometry import complete_row_geometry
from .cmos_row_plan import DEFAULT_MAX_NODES, plan_row
from .cmos_row_router import route_row, routed_layout
from .cmos_row_schedule import schedule_row
from .gen_params import ParamsFile
from .pdk_families import pdk_variant_family
from .signoff_publish import bind_publication_targets, publish_bound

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
#: Discovery type, default and description for each accepted parameter.
_PARAMS: dict[str, tuple[str, object, str]] = {
    "netlist": (
        "string",
        None,
        "SPICE file holding the subcircuit (required); relative to the --params "
        "file's directory, else to the working directory",
    ),
    "top": ("string", None, "name of the .subckt to lay out (required)"),
    "rails": ("object", None, "supply nets, {'vdd': net, 'vss': net} (required)"),
    "bodies": ("object", None, "body nets, {'n': net, 'p': net} (required)"),
    "pinned_order": (
        "object",
        {},
        "left-to-right device order, {'n': [instance, ...], 'p': [...]}",
    ),
    "port_constraints": (
        "object",
        {},
        "exact boundary requests, {port: {'edge': ..., 'x_dbu': ...}}",
    ),
    "report": (
        "string",
        None,
        "report path; null or omitted: the output path with its suffix replaced "
        "by .row.json",
    ),
    "max_nodes": ("int", DEFAULT_MAX_NODES, "planner and router search budget"),
}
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
            {"name": name, "type": kind, "default": default, "description": text}
            for name, (kind, default, text) in _PARAMS.items()
        ],
    }


def _check_params(params: Mapping[str, Any]) -> None:
    """The shape of ``params``; net, device and port names are the row's checks."""
    unknown = sorted(params.keys() - _PARAMS.keys())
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


def _normalize(
    files: ExitStack,
    netlist: str,
    family: str,
    params: Mapping[str, Any],
    directory: FileDirectory | None,
) -> tuple[RowInput, bytes, tuple[int, int]]:
    try:
        # Not through Path, which drops a trailing "/" or "/." from the spelling.
        if directory is not None:
            directory.check()
        with open(
            netlist, "rb", opener=directory.opener if directory else None
        ) as handle:
            identity = pin_file(files, handle.fileno())
            source = handle.read()
        row = normalize_spice_row(
            source,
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
    return row, source, identity


def _output_paths(
    params: Mapping[str, Any], output: str | None, cell: str
) -> tuple[str, str, str]:
    """The requested paths and the canonical suffix for the stream writer."""
    if output is None:
        if os.path.basename(cell) != cell:
            raise RowError("invalid_params", f"Cell {cell!r} needs an explicit -o path")
        output = f"{cell}.gds"
    stem, suffix = os.path.splitext(output)
    suffix = suffix.lower()
    if suffix not in _SUFFIXES:
        raise RowError("invalid_params", f"Output must end in .gds or .oas: {output}")
    return output, params.get("report", f"{stem}.row.json"), suffix


def _checked_destination(path: str) -> str:
    """Check the caller's spelling before resolving a file for publication."""
    candidate = path
    try:
        while True:
            parent, name = os.path.split(candidate)
            parent = parent or os.curdir
            # The kernel must traverse the original parent, including any "..".
            if not name or not stat.S_ISDIR(os.stat(parent).st_mode):
                raise OSError("expected a file in an existing directory")
            try:
                status = os.stat(candidate)
            except FileNotFoundError:
                # Publication writes through links. If the leaf is a dangling
                # link, its target must also be reachable as spelled.
                if os.path.islink(candidate):
                    candidate = os.path.join(parent, os.readlink(candidate))
                    continue
                return os.path.join(os.path.realpath(parent, strict=True), name)
            if not stat.S_ISREG(status.st_mode):
                raise OSError("not a regular file")
            return os.path.realpath(candidate, strict=True)
    except (OSError, ValueError) as exc:
        raise RowError("write_failed", f"could not write {path!r}: {exc}") from exc


def _file_identity(path: str) -> tuple[int, int] | str:
    """Use the filesystem's identity as soon as an entry exists."""
    try:
        status = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return os.path.realpath(path)
    return status.st_dev, status.st_ino


def _destinations(
    output: str, report: str, inputs: tuple[str, ...], read: set[tuple[int, int]]
) -> tuple[str, str]:
    """Keep the validated publish targets distinct from each other and the inputs:
    the files the input paths name now, and the ``read`` files, wherever they are."""
    stream_target = _checked_destination(output)
    report_target = _checked_destination(report)
    taken = read | {_file_identity(path) for path in inputs}
    written = {_file_identity(stream_target), _file_identity(report_target)}
    if len(written) != 2 or written & taken:
        raise RowError(
            "invalid_params",
            f"output {output} and report {report} must be two files other than "
            "the inputs",
        )
    return stream_target, report_target


def _check_destinations(
    paths: tuple[str, str],
    inputs: tuple[str, ...],
    read: set[tuple[int, int]],
    targets: tuple[str, str],
    params_directory: FileDirectory | None,
) -> None:
    """Verify the caller's spellings while the publication directories are held."""
    if params_directory is not None:
        params_directory.check()
    if _destinations(*paths, inputs, read) != targets:
        raise RowError(
            "write_failed",
            f"output {paths[0]} or report {paths[1]} changed during generation",
        )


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
    max_nodes = params.get("max_nodes", DEFAULT_MAX_NODES)
    plan = plan_row(row, max_nodes=max_nodes)
    geometry = {
        **complete_row_geometry(row, schedule_row(row, plan)),
        "cell": cell,
    }
    routing = route_row(
        geometry,
        ports=row["ports"],
        port_constraints=row["port_constraints"],
        variant=variant,
        max_nodes=max_nodes,
    )
    return plan, geometry, routing


def _stream(geometry: Mapping, routing: Mapping, suffix: str) -> bytes:
    """The reproducible GDS or OASIS bytes of the routed row."""
    try:
        with tempfile.TemporaryDirectory(prefix="klt-cmos-row-") as scratch:
            path = os.path.join(scratch, f"row{suffix}")
            write_layout(routed_layout(geometry, routing), path, OSError)
            cell = geometry["cell"]
            loaded = load_layout(path, OSError)
            names = [top.name for top in loaded.top_cells()]
            if names != [cell]:
                raise RowError(
                    "invalid_params",
                    f"Cell name {cell!r} does not round-trip in {suffix} output "
                    f"(read back {names!r})",
                )
            return Path(path).read_bytes()
    except OSError as exc:
        raise RowError("write_failed", f"could not render the layout: {exc}") from exc


def generate_row(
    params: Mapping[str, Any],
    *,
    pdk: str | None,
    cell_name: str | None = None,
    output: str | None = None,
    params_file: str | None = None,
    params_source: ParamsFile | None = None,
    deliver: Callable[[RowOutputs], None] | None = None,
) -> RowOutputs:
    """Generate one row and publish its GDS and report.

    ``pdk`` is a family (``sky130``, ``gf180mcu``) or variant name;
    ``cell_name`` defaults to the subcircuit's name and ``output`` to
    ``<cell>.gds``. ``params_file`` anchors a relative ``params.netlist``.
    The CLI supplies ``params_source``, the origin of the params file it read,
    and ``deliver``, which reports the result while it can still be undone: an
    ``OSError`` from it restores both files. Raise
    :class:`~klayout_tools.cmos_row.RowError` with a row stage's code, or
    ``invalid_params``, ``unreadable_netlist`` or ``write_failed``; a raise
    leaves every destination as it was.
    """
    # The advertised null report is the default: derived from the output path.
    if params.get("report", "") is None:
        params = {name: value for name, value in params.items() if name != "report"}
    _check_params(params)
    family, variant = _resolve_pdk(pdk)
    # Keep symlinks and ".." in the params directory for the filesystem to traverse.
    base = os.path.dirname(params_file) if params_file else ""
    netlist = os.path.join(base, params["netlist"])
    directory = params_source.directory if params_source else None
    name = params["netlist"] if directory else netlist
    with ExitStack() as files:
        row, source, identity = _normalize(files, name, family, params, directory)
        read = {identity}
        cell = cell_name or row["cell"]
        inputs: tuple[str, ...] = (netlist, params_file) if params_file else (netlist,)
        if params_source and params_file:
            read.add(params_source.identity)
            # Protect both the supplied names and the revision actually opened.
            inputs += (
                os.path.join(params_source.directory.path, params["netlist"]),
                os.path.join(
                    params_source.directory.path, os.path.basename(params_file)
                ),
            )
        gds_path, report_path, suffix = _output_paths(params, output, cell)
        paths = (gds_path, report_path)
        try:
            targets = _destinations(*paths, inputs, read)
            layout_target, report_target = bind_publication_targets(files, targets)
            plan, geometry, routing = _build(row, variant, params, cell)
            stream = _stream(geometry, routing, suffix)
            provenance = build_provenance()
            provenance["input"] = {
                "content_hash": content_hash_bytes(source),
                "role": INPUT_ROLE_NETLIST,
            }
            report = row_report(plan, geometry, routing, provenance=provenance)
            document = json.dumps(report, indent=2) + "\n"
            outputs = RowOutputs(report, gds_path, report_path)
            publish_bound(
                [(layout_target, stream), (report_target, document.encode("utf-8"))],
                check=partial(
                    _check_destinations, paths, inputs, read, targets, directory
                ),
                deliver=partial(deliver, outputs) if deliver else None,
            )
        except OSError as exc:
            raise RowError(
                "write_failed",
                f"could not write {exc.filename or 'the outputs'}: "
                f"{exc.strerror or exc}",
            ) from exc
    return outputs

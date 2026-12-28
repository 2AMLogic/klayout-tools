"""Standalone Liberty (``.lib``) validation behind ``klt liberty check``
(issue #9384).

Everything else in ``klt`` that touches Liberty needs more than the file:
``klt sta`` wants a placed design and a PDK, ``klt characterize`` writes
rather than reads, and ``klt synthesize`` / ``klt techmap`` read a library
only to map with it. A repo that *generates* a Liberty view therefore had
nothing in ``klt`` to check it with, and ended up hand-writing a parser or
starting OpenROAD only to ``read_liberty``. This module is that missing
check. It reads the file with the shared parser in its strict mode
(:mod:`klayout_tools.liberty_parse`), walks the group tree for the report
(:mod:`klayout_tools.liberty_check_tables` checks the tables), and
optionally compares each cell's physical pin set with a LEF ``MACRO`` -- the
ORD-2001 / ORD-2002 mismatch OpenROAD reports only on a linked design -- and,
opt-in, its ``area`` with the MACRO's ``SIZE``.

Pure: paths in, one JSON-serialisable report out -- no PDK, no design, no
external tool, no network; the inputs are only read. The report is a verdict
a caller can commit and re-check, so it carries no timestamp and no resolved
path: a file's ``path`` is its input exactly as given. The exit code (0 with
no finding, 1 otherwise) and the text rendering are the CLI layer's
(:mod:`klayout_tools.cli.liberty_cmd`).

What is deliberately *not* checked: full Liberty conformance and the advanced
models (CCS, ECSM, ...). A construct the shared reader does not know is
simply not reported, never a finding by itself.
"""

from __future__ import annotations

import math
import os
from decimal import Decimal
from typing import Any

from ._jsonnum import is_finite_number
from .lef_header import read_lef_header
from .liberty_check_tables import PIN_KINDS, Findings, Where, check_tables, finding
from .liberty_parse import (
    Group,
    LibertyParseError,
    bus_bit_indices,
    group_label,
    parse_liberty_text,
)

#: ``schema_version`` of the report, owned here so it travels with the payload.
SCHEMA_VERSION = 1

#: Relative tolerance of the opt-in area check: a cell's ``area`` is within
#: ``DEFAULT_AREA_TOLERANCE`` of its LEF ``MACRO``'s ``SIZE`` when it differs
#: from width x height by no more than this fraction of the LEF area.
DEFAULT_AREA_TOLERANCE = 0.01

#: The pin groups a ``timing()`` group can sit in.
_TIMING_HOSTS = PIN_KINDS - {"pg_pin"}

#: The groups whose member ``pin`` groups can hold ``timing()`` groups of
#: their own: ``bus(D)/pin(D[0])/timing()`` is one arc of a bus bit.
_MEMBER_HOSTS = frozenset({"bus", "bundle"})


class LibertyCheckError(ValueError):
    """Invalid options for a Liberty check."""


def check_liberty(
    paths: list[str], *, lef: str | None = None, area_tolerance: float | None = None
) -> dict[str, Any]:
    """Check every Liberty file in ``paths``, in order, and return the report.

    Each file gets its own record and its own findings; a file that cannot be
    read or parsed ends its own check and never suppresses another's. With
    ``lef``, every ``MACRO`` in that LEF is compared with the cell of the same
    name in each file. With ``lef`` and an ``area_tolerance``, each cell's
    ``area`` is also compared with its MACRO's ``SIZE`` (width x height) --
    a relative ``area_tolerance`` of the LEF area; opt-in, because a stock PDK
    library can disagree with its own LEF. Raises :class:`OSError` if the LEF
    cannot be read -- that is the one input every file shares, so there is no
    report to make. Raises :class:`LibertyCheckError` for a negative or
    non-finite tolerance.
    """
    if area_tolerance is not None and (
        not is_finite_number(area_tolerance) or area_tolerance < 0
    ):
        raise LibertyCheckError(
            "--area-tolerance must be a finite, non-negative fraction of the LEF area"
        )
    macros = read_lef_header(lef)["macros"] if lef is not None else None
    files: list[dict[str, Any]] = []
    findings: Findings = []
    for path in paths:
        record, found = _check_file(path, macros, lef or "", area_tolerance)
        files.append(record)
        findings.extend(found)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "fail" if findings else "pass",
        "lef": lef,
        "area_tolerance": area_tolerance,
        "file_count": len(files),
        "finding_count": len(findings),
        "files": files,
        "findings": findings,
    }


def _check_file(
    path: str,
    macros: list[dict[str, Any]] | None,
    lef: str,
    area_tolerance: float | None,
) -> tuple[dict[str, Any], Findings]:
    findings: Findings = []
    record: dict[str, Any] = {"path": path}
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        findings.append(
            finding(
                "unreadable", f"could not read '{path}': {exc.strerror or exc}", path
            )
        )
        return _finish(record, findings), findings
    try:
        library = parse_liberty_text(text, source=path, strict=True)
    except LibertyParseError as exc:
        where = _named_where(exc.group)
        detail = _detail(str(exc), path)
        findings.append(finding("syntax", detail, path, where, attribute=exc.attribute))
        return _finish(record, findings), findings
    root = group_label("library", library.args)
    record.update(_library_record(library, path, findings))
    if macros is not None:
        _lef_checks(record, library, macros, root, lef, findings, area_tolerance)
    return _finish(record, findings), findings


def _finish(record: dict[str, Any], findings: Findings) -> dict[str, Any]:
    return {
        **record,
        "finding_count": len(findings),
        "status": "fail" if findings else "pass",
    }


def _detail(message: str, path: str) -> str:
    """The parser's message without the ``'<path>'`` it names, which the
    finding carries as ``path`` instead."""
    for prefix in (f"'{path}': ", f"'{path}'"):
        stripped = message.removeprefix(prefix)
        if stripped != message:
            return stripped
    return message


def _named_where(group: str | None) -> Where | None:
    """The place a parse error names, its cell and pin read off the path."""
    if group is None:
        return None
    cell = pin = None
    for kind, _, args in (segment.partition("(") for segment in group.split("/")):
        if kind == "cell":
            cell = args.rstrip(")")
        elif kind in PIN_KINDS:
            pin = args.rstrip(")")
    return Where(group, cell, pin)


def _library_record(library: Group, path: str, findings: Findings) -> dict[str, Any]:
    """The record of a parsed library; appends the findings of its walk."""
    name = library.args[0] if library.args else ""
    stem = os.path.splitext(os.path.basename(path))[0]
    root = group_label("library", library.args)
    if name != stem:
        message = f"library '{name}' differs from the file stem '{stem}'"
        findings.append(
            finding(
                "library_name_mismatch",
                message,
                path,
                Where(root),
                library=name,
                file_stem=stem,
            )
        )
    types = {g.args[0]: g for g in library.children("type") if g.args}
    tables = check_tables(library, root, path, findings)
    return {
        "library": name,
        "file_stem": stem,
        "units": _prefixed(library, "", "_unit"),
        "nominal": _prefixed(library, "nom_", ""),
        "operating_conditions": _operating_conditions(library),
        "cells": [
            _cell_record(
                cell,
                f"{root}/{group_label('cell', cell.args)}",
                types,
                tables,
                path,
                findings,
            )
            for cell in library.children("cell")
            if cell.args
        ],
    }


def _prefixed(group: Group, prefix: str, suffix: str) -> dict[str, str]:
    """The attributes named ``prefix*suffix``, as declared: a simple
    attribute's string, or a complex one's arguments joined."""
    entries = [
        (k, v)
        for k, v in group.attributes.items()
        if k.startswith(prefix) and k.endswith(suffix)
    ]
    entries += [
        (k, ", ".join(v))
        for k, v in group.complex_attributes.items()
        if k.startswith(prefix) and k.endswith(suffix)
    ]
    return dict(sorted(entries))


def _operating_conditions(library: Group) -> dict[str, Any]:
    return {
        "default": library.attributes.get("default_operating_conditions"),
        "conditions": [
            {
                "name": g.args[0],
                "process": g.attributes.get("process"),
                "temperature": g.attributes.get("temperature"),
                "voltage": g.attributes.get("voltage"),
            }
            for g in library.children("operating_conditions")
            if g.args
        ],
    }


def _cell_record(
    cell: Group,
    path: str,
    types: dict[str, Group],
    tables: dict[int, dict[str, Any]],
    lib_path: str,
    findings: Findings,
) -> dict[str, Any]:
    pins: list[dict[str, Any]] = []
    timing: list[dict[str, Any]] = []
    for group in cell.groups:
        if group.args and group.kind in PIN_KINDS:
            label = f"{path}/{group_label(group.kind, group.args)}"
            where = Where(label, cell.args[0], group.args[0])
            pins.append(_pin_entry(group, types, lib_path, where, findings))
        if group.args and group.kind in _TIMING_HOSTS:
            label = f"{path}/{group_label(group.kind, group.args)}"
            timing.extend(_timing_records(group, label, tables))
    return {"name": cell.args[0], "pins": pins, "timing": timing}


def _pin_entry(
    group: Group,
    types: dict[str, Group],
    lib_path: str,
    where: Where,
    findings: Findings,
) -> dict[str, Any]:
    """The record of one ``pin`` / ``pg_pin`` / ``bus`` / ``bundle`` group."""
    name = group.args[0]
    if group.kind == "pin":
        return {
            "name": name,
            "kind": "pin",
            "direction": group.attributes.get("direction"),
        }
    if group.kind == "pg_pin":
        return {
            "name": name,
            "kind": "pg_pin",
            "pg_type": group.attributes.get("pg_type"),
        }
    if group.kind == "bus":
        return {
            "name": name,
            "kind": "bus",
            "direction": group.attributes.get("direction"),
            "bus_type": group.attributes.get("bus_type"),
            "bits": _bus_bits(group, types, lib_path, where, findings),
        }
    members = [
        member
        for member in (
            value.strip() for value in group.attributes.get("pins", "").split(",")
        )
        if member
    ]
    return {
        "name": name,
        "kind": "bundle",
        "direction": group.attributes.get("direction"),
        "members": members,
    }


def _bus_bits(
    group: Group, types: dict[str, Group], path: str, where: Where, findings: Findings
) -> list[str]:
    """``D[7]`` ... ``D[0]`` for a ``bus`` whose ``bus_type`` the library
    defines; ``[]`` and a finding when it does not."""
    name, bus_type = group.args[0], group.attributes.get("bus_type")
    spec = types.get(bus_type) if bus_type else None
    indices = bus_bit_indices(spec)
    if indices is not None:
        return [f"{name}[{bit}]" for bit in indices]
    if bus_type is None:
        why = "declares no bus_type"
    elif spec is None:
        why = f"names bus_type '{bus_type}', which the library does not define"
    else:
        why = f"names bus_type '{bus_type}', which has no usable bit range or width"
    message = f"bus '{name}' {why}; its bits cannot be expanded"
    findings.append(finding("undefined_bus_type", message, path, where))
    return []


def _timing_records(
    host: Group, path: str, tables: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    """One entry per ``timing()`` group under ``host``, in document order --
    two conditional arcs on one pin pair stay two entries. A ``bus`` or
    ``bundle`` host also yields the arcs under its member ``pin`` groups,
    each owned by that member (``D[0]``), as its table findings are."""
    records: list[dict[str, Any]] = []
    for group in host.groups:
        if group.kind == "timing":
            records.append(
                {
                    "pin": host.args[0],
                    "timing_type": group.attributes.get("timing_type"),
                    "timing_sense": group.attributes.get("timing_sense"),
                    "related_pin": group.attributes.get("related_pin"),
                    "when": group.attributes.get("when"),
                    "tables": [
                        tables[id(table)]
                        for table in group.groups
                        if id(table) in tables
                    ],
                }
            )
        elif host.kind in _MEMBER_HOSTS and group.kind == "pin" and group.args:
            member = f"{path}/{group_label(group.kind, group.args)}"
            records.extend(_timing_records(group, member, tables))
    return records


def _lef_checks(
    record: dict[str, Any],
    library: Group,
    macros: list[dict[str, Any]],
    root: str,
    lef: str,
    findings: Findings,
    area_tolerance: float | None,
) -> None:
    """Compare every LEF ``MACRO``'s pins with the Liberty cell of the same
    name, and -- when ``area_tolerance`` is given -- its ``SIZE`` with the
    cell's ``area``; appends the findings and the per-cell comparison."""
    if not macros:
        findings.append(
            finding(
                "lef_no_macro",
                f"LEF '{lef}' declares no MACRO",
                record["path"],
                lef=lef,
            )
        )
        return
    cells = {cell["name"]: cell for cell in record["cells"]}
    groups = {cell.args[0]: cell for cell in library.children("cell") if cell.args}
    for macro in macros:
        name = macro["name"]
        path = record["path"]
        where = Where(f"{root}/cell({name})", cell=name)
        cell = cells.get(name)
        if cell is None:
            message = f"LEF MACRO '{name}' has no cell in library '{record['library']}'"
            findings.append(finding("lef_cell_missing", message, path, where, lef=lef))
            continue
        liberty_names = _physical_names(cell)
        lef_names = {pin["name"] for pin in macro["pins"]}
        only_liberty = sorted(liberty_names - lef_names)
        only_lef = sorted(lef_names - liberty_names)
        cell["lef"] = {
            "macro": name,
            "liberty_only": only_liberty,
            "lef_only": only_lef,
        }
        for code, side, missing in (
            ("liberty_only_pins", "Liberty", only_liberty),
            ("lef_only_pins", "the LEF MACRO", only_lef),
        ):
            if missing:
                message = f"{where.label}: pins only in {side}: {', '.join(missing)}"
                findings.append(
                    finding(code, message, path, where, lef=lef, pins=missing)
                )
        if area_tolerance is not None:
            cell["lef"]["area"] = _area_check(
                groups[name], macro, path, where, lef, area_tolerance, findings
            )


def _area_check(
    cell: Group,
    macro: dict[str, Any],
    path: str,
    where: Where,
    lef: str,
    tolerance: float,
    findings: Findings,
) -> dict[str, Any]:
    """Compare the cell's ``area`` with the MACRO's ``SIZE`` (width x
    height); the record of both, with a finding when they differ by more
    than ``tolerance`` of the LEF area.

    Liberty states no area unit; the comparison holds when ``area`` is in
    square micrometres, as a LEF ``SIZE`` is. A side that is missing -- a
    cell with no ``area``, one that is not a finite number, a MACRO with no
    ``SIZE`` or one whose product is zero or non-finite -- is recorded as
    ``None`` and is never a match.
    """
    liberty_area = _finite_number(cell.attributes.get("area"))
    width, height = macro["width_um"], macro["height_um"]
    record = {"liberty": liberty_area, "lef": None}
    if not width or not height:
        return record

    # Use the decimal values of the parsed dimensions and area so the
    # inclusive tolerance boundary survives multiplication and subtraction.
    size = Decimal(str(width)) * Decimal(str(height))
    lef_area = float(size)
    if not lef_area or not math.isfinite(lef_area):
        return record
    record["lef"] = lef_area
    if liberty_area is None:
        return record

    delta = Decimal(str(liberty_area)) - size
    if abs(delta) <= abs(size) * Decimal(str(tolerance)):
        return record

    message = (
        f"{where.label}: area {liberty_area:g} differs from LEF MACRO "
        f"'{macro['name']}' SIZE {width:g} x {height:g} = {lef_area:g} um^2 "
        f"by {delta / size:+.2%} (tolerance {tolerance:.2%})"
    )
    findings.append(
        finding(
            "lef_area_mismatch",
            message,
            path,
            where,
            lef=lef,
            liberty_area=liberty_area,
            lef_area=lef_area,
        )
    )
    return record


def _finite_number(declared: str | None) -> float | None:
    """A declared attribute as a finite number; ``None`` when it is absent
    or is not one."""
    if declared is None:
        return None
    try:
        value = float(declared)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _physical_names(cell: dict[str, Any]) -> set[str]:
    """The pin names a LEF ``MACRO`` declares for this cell: ``pin`` and
    ``pg_pin`` names, and a bus's expanded bits. A bundle's members are
    already pins, so the bundle adds none."""
    names: set[str] = set()
    for pin in cell["pins"]:
        if pin["kind"] == "bus":
            names.update(pin["bits"])
        elif pin["kind"] != "bundle":
            names.add(pin["name"])
    return names

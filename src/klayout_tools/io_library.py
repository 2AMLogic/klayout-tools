"""The ``klt.io_library/1`` I/O library description and its loader (issue #11567).

An I/O library description holds what LEF, Liberty and the GDS do not: per
cell its role, pad terminal, core terminals, rail roles, breaker semantics,
ESD sub-cells and a curated current limit with citation. Everything those
views *do* carry -- cell size, site, symmetry, pin ``DIRECTION``/``USE``,
pin geometry, Liberty ``drive_current`` -- is read from them at load time and
never restated in a description. A description may state a derived fact only
as a claim the loader verifies (``source: "liberty"`` on a current means
"the Liberty file must agree, or the load fails").

:func:`load_io_library` is that loader. It resolves the description's
``source`` (a foundry library under a PDK install's ``libs.ref``, or a
project's own stream files), reads every cell's LEF, Liberty and GDS views,
and verifies every claim the description makes. A claim the views contradict
is a *finding* (``chip.*`` code, :func:`finding`), never an exception: the
caller (:mod:`klayout_tools.chip_check`) turns the findings into the stage's
``status: "fail"``. :class:`IoLibraryError` is reserved for what stops the
load before any claim can be checked -- an unreadable or invalid description,
a missing PDK, a library directory or view the install does not carry.

Contract: ``docs/design/chip-assembly.md`` sections 3.2, 5 and 6.1; the
published shape is ``docs/schemas/io-library.schema.json``.

The loader's halves, each a leaf this module orchestrates:
:mod:`klayout_tools.io_library_description` (the vocabulary and the
``checks[]`` rows), :mod:`klayout_tools.io_library_views`
(source resolution and the Liberty corner),
:mod:`klayout_tools.io_library_stream` (the metal-and-vias-only extractor
behind ``feeds``/``joins``), :mod:`klayout_tools.io_library_cells` (the
LEF-side checks per cell), :mod:`klayout_tools.io_library_companion` (a split
bond pad's companion cell) and :mod:`klayout_tools.io_library_cell_facts`
(the stream-, Liberty- and library-level checks, and the per-cell order).
The vocabulary and the hand validation are
:mod:`klayout_tools.io_library_description` and
:mod:`klayout_tools.io_library_description_rules`.
"""

from __future__ import annotations

import os
from typing import Any

from ._digest import content_hash as _content_hash
from ._layout import load_layout as _load_layout
from .io_library_cell_facts import check_library_policy, load_cell
from .io_library_cells import LoadContext
from .io_library_companion import Companions
from .io_library_description import (
    CHECKS,
    CURATED_LIMIT_KIND,
    IO_LIBRARY_REPORT_VERSION,
    IO_LIBRARY_SCHEMA,
    IO_TYPES,
    LIBERTY_LIMIT_KIND,
    PAD_ROLES,
    ROLES,
    SUPPLY_ROLES,
    IoLibraryError,
    checks_from_findings,
    finding,
)
from .io_library_description_rules import validate_io_library
from .io_library_stream import ConductorModel, conductor_model
from .io_library_views import (
    LibraryViews,
    current_unit_amps,
    drive_current_ma,
    liberty_corner_path,
    liberty_rail_names,
    parse_liberty_file,
    resolve_views,
)

__all__ = [
    "CHECKS",
    "CURATED_LIMIT_KIND",
    "IO_LIBRARY_REPORT_VERSION",
    "IO_LIBRARY_SCHEMA",
    "IO_TYPES",
    "LIBERTY_LIMIT_KIND",
    "PAD_ROLES",
    "ROLES",
    "SUPPLY_ROLES",
    "ConductorModel",
    "IoLibraryError",
    "LibraryViews",
    "conductor_model",
    "current_unit_amps",
    "drive_current_ma",
    "finding",
    "liberty_corner_path",
    "load_io_library",
    "resolve_views",
    "shipped_io_library_names",
    "shipped_io_library_path",
    "validate_io_library",
]


def _packaged_data_dir() -> str:
    return os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data", "io_libraries"
    )


def _checkout_data_dir() -> str:
    return os.path.normpath(
        os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..",
            "..",
            "data",
            "io_libraries",
        )
    )


def shipped_io_library_path(name: str) -> str | None:
    """The path of a description shipped with this install (``gf180mcu_fd_io``),
    or ``None`` when no such library ships.

    ``pyproject.toml`` force-includes ``data/io_libraries`` into the wheel
    the way the remote-sim AMI manifest is, so a packaged install finds it
    beside the module; a source checkout finds it under ``data/``.
    """
    relative = f"{name}.json"
    for directory in (_packaged_data_dir(), _checkout_data_dir()):
        candidate = os.path.join(directory, relative)
        if os.path.isfile(candidate):
            return candidate
    return None


def shipped_io_library_names() -> list[str]:
    """Names of the descriptions shipped with this install, sorted."""
    for directory in (_packaged_data_dir(), _checkout_data_dir()):
        if os.path.isdir(directory):
            return sorted(
                os.path.splitext(entry)[0]
                for entry in os.listdir(directory)
                if entry.endswith(".json")
            )
    return []


# --------------------------------------------------------------------------- #
# reading the views
# --------------------------------------------------------------------------- #


def _input(path: str, role: str) -> dict[str, Any]:
    """One ``inputs[]`` entry: the file's name and hash, and its location in
    the shared ``{path, scope}`` shape -- a PDK file is ``external`` with no
    path, so a home directory never leaks into committed evidence."""
    from .env_provenance_repo import repo_relative_path

    located = repo_relative_path(path)
    return {
        "role": role,
        "path": located["path"],
        "scope": located["scope"],
        "name": os.path.basename(path),
        "content_hash": _content_hash(path),
    }


def _read_lef(
    paths: tuple[str, ...], inputs: list[dict[str, Any]]
) -> tuple[dict, dict]:
    """Every LEF ``MACRO`` across ``paths``, as ``(header by name, text by
    name)``; a macro defined twice is an error naming both files."""
    from .lef_header import parse_lef_header

    macros: dict[str, dict[str, Any]] = {}
    headers: dict[str, str] = {}
    files: dict[str, str] = {}
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
        inputs.append(_input(path, "lef"))
        for macro in parse_lef_header(text)["macros"]:
            name = macro["name"]
            if name in macros:
                raise IoLibraryError(
                    f"LEF macro '{name}' is defined in both "
                    f"{os.path.basename(files[name])} and {os.path.basename(path)}"
                )
            macros[name], headers[name], files[name] = macro, text, path
    return macros, headers


def _declared_corner(description: dict[str, Any]) -> str | None:
    corners = {
        cell["pad_current"]["corner"]
        for cell in description["cells"]
        if "pad_current" in cell and cell["pad_current"]["source"] == "liberty"
    }
    if len(corners) > 1:
        raise IoLibraryError(
            "I/O library description declares liberty currents at several "
            f"corners ({', '.join(sorted(corners))}); name one corner"
        )
    return next(iter(corners), None)


def _read_liberty(
    views: LibraryViews,
    description: dict[str, Any],
    inputs: list[dict[str, Any]],
    findings: list[dict[str, Any]],
) -> tuple[Any, float, str | None]:
    """The parsed Liberty corner the description's liberty currents name, its
    ``current_unit`` in ampere and the corner's name -- ``(None, 0, None)``
    when no current names one."""
    corner = _declared_corner(description)
    pad_cells = [cell for cell in description["cells"] if cell["role"] in PAD_ROLES]
    if corner is None or not pad_cells:
        return None, 0.0, None
    if not views.liberty_paths:
        raise IoLibraryError(
            f"library '{views.library}' carries no Liberty files; "
            f"corner '{corner}' cannot be read"
        )
    path = liberty_corner_path(views.liberty_paths, corner, views.library)
    library = parse_liberty_file(path)
    inputs.append(_input(path, "liberty"))
    _check_liberty_rails(path, corner, description["rail_roles"], findings)
    return (
        library,
        current_unit_amps(library.attributes.get("current_unit"), path),
        corner,
    )


def _check_liberty_rails(
    path: str,
    corner: str,
    rail_roles: dict[str, str],
    findings: list[dict[str, Any]],
) -> None:
    """A corner that declares supply rails must declare every described one;
    a corner that declares none makes no claim to contradict."""
    declared = liberty_rail_names(path)
    if not declared:
        return
    for rail in rail_roles:
        if rail not in declared:
            findings.append(
                finding(
                    "chip.rail_unknown",
                    f"rail_roles.{rail} is not a supply rail of Liberty corner "
                    f"'{corner}' (it declares {', '.join(sorted(declared))})",
                    ("pin", rail),
                )
            )


def _check_declared_hash(views: LibraryViews, findings: list[dict[str, Any]]) -> None:
    if views.gds_declared_hash is None:
        return
    actual = _content_hash(views.gds_path)
    if actual != views.gds_declared_hash:
        findings.append(
            finding(
                "chip.input_hash_mismatch",
                "source.content_hash does not match the stream "
                f"({views.gds_declared_hash} declared, {actual} read)",
            )
        )


def _needs_model(description: dict[str, Any]) -> bool:
    """Whether any cell claims connectivity the stream has to show, or has a
    split pad whose companion's metal is read by layer."""
    return any(
        "joins" in cell
        or "feeds" in cell
        or cell.get("keeps")
        or (
            cell["role"] in PAD_ROLES
            and "companion" in (cell.get("bond_landing") or description["bond_landing"])
        )
        for cell in description["cells"]
    )


def _conductor_model(
    views: LibraryViews, description: dict[str, Any]
) -> ConductorModel | None:
    if not _needs_model(description):
        return None
    if views.pdk is None:
        raise IoLibraryError(
            "verifying 'feeds'/'joins'/'keeps' or a split pad's 'companion' against "
            "the stream needs the PDK's conductor model; set pdk.variant in the "
            "description or pass --pdk"
        )
    return conductor_model(views.pdk)


def load_io_library(
    description: dict[str, Any],
    *,
    base_dir: str = ".",
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    description_path: str | None = None,
) -> dict[str, Any]:
    """Load a validated description and verify every claim it makes.

    Returns ``{"io_library": <report block>, "findings": [...], "checks":
    [...], "inputs": [...], "input_paths": [...], "companions": {...}, "pdk":
    <find_pdk payload or None>}``. ``input_paths`` are the local view files,
    for a caller that must not overwrite one, and ``companions`` maps every
    split pad's companion cell to its file; neither is for publication. The
    report block's ``cells[]`` carry the LEF-derived size, site, symmetry and
    pins of every cell, its selected bond landing and core accesses, the
    Liberty-derived ``pad_current`` and the verified ``joins``/``esd``.

    Raises :class:`IoLibraryError` for what stops the load (see the class);
    a contradicted claim is a finding in ``findings``.
    """
    desc = validate_io_library(description)
    views = resolve_views(
        desc, base_dir=base_dir, pdk_variant=pdk_variant, pdk_root=pdk_root
    )
    findings: list[dict[str, Any]] = []
    inputs: list[dict[str, Any]] = []
    if description_path is not None:
        inputs.append(_input(description_path, "io_library"))
    _check_declared_hash(views, findings)

    macros, headers = _read_lef(views.lef_paths, inputs)
    liberty, liberty_unit, corner = _read_liberty(views, desc, inputs, findings)
    inputs.append(_input(views.gds_path, "gds"))
    companions = Companions(base_dir, views.gds_path)
    ctx = LoadContext(
        companions=companions,
        macros=macros,
        headers=headers,
        layout=_load_layout(views.gds_path, IoLibraryError),
        rail_roles=desc["rail_roles"],
        default_landing=desc["bond_landing"],
        model=_conductor_model(views, desc),
        liberty=liberty,
        liberty_unit_amps=liberty_unit,
        corner=corner,
        pad_label=_layer_pair(desc, "pad_label"),
        core_label=_layer_pair(desc, "core_label"),
        findings=findings,
    )
    report_cells = [load_cell(ctx, cell) for cell in desc["cells"]]
    check_library_policy(ctx, desc)
    inputs += [_input(path, "companion_gds") for path in companions.files()]
    return {
        "io_library": _library_report(desc, report_cells, views, base_dir),
        "findings": findings,
        "checks": checks_from_findings(findings),
        "inputs": inputs,
        "input_paths": _input_paths(views, desc, base_dir, description_path)
        + companions.files(),
        "companions": dict(companions.paths),
        "pdk": views.pdk,
    }


def _layer_pair(description: dict[str, Any], key: str) -> tuple[int, int] | None:
    value = description.get(key)
    return (value[0], value[1]) if value else None


def _input_paths(
    views: LibraryViews,
    description: dict[str, Any],
    base_dir: str,
    description_path: str | None,
) -> list[str]:
    spice = description["source"].get("spice_paths", ())
    paths = [views.gds_path, *views.lef_paths, *views.liberty_paths]
    paths += [os.path.join(base_dir, p) for p in spice]
    if description_path is not None:
        paths.append(description_path)
    return paths


def _public_path(path: str, resolved: str) -> str:
    """A declared path as a report states it: as written when relative and
    below the description's directory, else repo-relative inside the repo and
    the file name alone outside it."""
    from .env_provenance_repo import repo_relative_path

    climbs = os.path.normpath(path).split(os.sep)[0] == os.pardir
    if not (os.path.isabs(path) or climbs):
        return path
    return repo_relative_path(resolved)["path"] or os.path.basename(path)


def _report_landing(landing: dict[str, Any], base_dir: str) -> dict[str, Any]:
    """The library's ``bond_landing`` with a companion's path made public."""
    out = dict(landing)
    if "companion" in out:
        declared = out["companion"]["gds_path"]
        public = _public_path(declared, os.path.join(base_dir, declared))
        out["companion"] = {**out["companion"], "gds_path": public}
    return out


def _report_source(
    description: dict[str, Any], views: LibraryViews, base_dir: str
) -> dict[str, Any]:
    """The ``source`` block without local paths (:func:`_public_path`)."""
    source = {k: v for k, v in description["source"].items() if k != "content_hash"}
    if source["kind"] != "stream":
        return source

    declared = source["gds_path"]
    source["gds_path"] = _public_path(declared, views.gds_path)
    resolved_lists = {
        "lef_paths": views.lef_paths,
        "liberty_paths": views.liberty_paths,
    }
    for key, resolved in resolved_lists.items():
        if key in source:
            source[key] = [
                _public_path(p, r) for p, r in zip(source[key], resolved, strict=True)
            ]
    if "spice_paths" in source:
        source["spice_paths"] = [
            _public_path(p, os.path.join(base_dir, p)) for p in source["spice_paths"]
        ]
    return source


def _library_report(
    description: dict[str, Any],
    cells: list[dict[str, Any]],
    views: LibraryViews,
    base_dir: str,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "schema_version": IO_LIBRARY_REPORT_VERSION,
        "schema": IO_LIBRARY_SCHEMA,
        "name": description["name"],
        "source": _report_source(description, views, base_dir),
        "pdk": {"variant": (views.pdk or {}).get("variant")},
        "rail_roles": dict(description["rail_roles"]),
        "bond_landing": _report_landing(description["bond_landing"], base_dir),
        "cells": cells,
    }
    for key in ("pad_label", "core_label", "unused_cell", "filler_policy"):
        if key in description:
            report[key] = description[key]
    return report

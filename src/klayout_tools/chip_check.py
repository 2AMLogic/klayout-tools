"""``klt chip check``: the I/O library part of the chip-assembly ``check``
stage (issue #11567, Epic #11333 Phase 2a).

The design note (``docs/design/chip-assembly.md`` section 6.1) defines
``check`` as validating the request, the die file and the I/O library
description against each other and against every block's stream and socket.
This module ships the library part: given a ``klt.io_library/1`` document it
runs :func:`klayout_tools.io_library.load_io_library`, which reads every
cell's LEF, Liberty and GDS views and verifies every claim the description
makes, and wraps the result in the stage envelope of section 4::

    {
      "schema_version": 1, "stage": "check", "status": "pass" | "fail",
      "chip": <library name>,
      "inputs": [{"role", "path", "scope", "name", "content_hash"}, ...],
      "outputs": [],
      "findings": [{"code": "chip.*", "severity", "message", "location_um",
                    "subjects"}, ...],
      "stage_result": {"checks": [...],
                      "io_library": {"name", "source", "rail_roles", "cells": [...]}},
      "provenance": {...}
    }

The request-driven checks (assignments, block pins, supplies) join
``stage_result`` when the die file and request ship, without changing
anything here. Exit codes follow ``docs/json-contract.md``: ``0`` pass,
``1`` application error (no report), ``3`` the stage ran and ``status`` is
``fail``.
"""

from __future__ import annotations

import os
from typing import Any

from ._paths import load_request_json
from ._provenance import INPUT_ROLE_SOURCE, build_provenance
from .io_library import (
    IoLibraryError,
    load_io_library,
    shipped_io_library_names,
    shipped_io_library_path,
)

#: ``schema_version`` of the chip result envelope, versioned per stage.
CHIP_SCHEMA_VERSION = 1

#: The stage this module runs, as the envelope's ``stage`` field names it.
STAGE = "check"

#: The file a stage writes under ``--output <dir>`` (design note section 2).
REPORT_FILE_NAME = "check.json"

EXIT_PASS = 0
EXIT_FAIL = 3


def resolve_document(document: str) -> str:
    """The description file ``document`` names: a path, or the name of a
    description shipped with this install (``gf180mcu_fd_io``)."""
    if os.path.isfile(document):
        return document
    shipped = shipped_io_library_path(document)
    if shipped is not None:
        return shipped
    known = ", ".join(shipped_io_library_names())
    raise IoLibraryError(
        f"file not found: {document}"
        + (f"; or the name of a shipped I/O library ({known})" if known else "")
    )


def check_io_library(
    document: str,
    *,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    report_path: str | None = None,
) -> dict[str, Any]:
    """Run the library checks on the ``klt.io_library/1`` description
    ``document`` (a path or a shipped library name) and return the stage
    envelope. ``report_path`` is where the caller means to write it: a path
    that is one of the files read is refused, so no input is overwritten.

    Raises :class:`IoLibraryError` for an unreadable or invalid description,
    a PDK that does not resolve, or a view the install lacks -- everything
    that stops the stage before a verdict exists.
    """
    path = resolve_document(document)
    description = load_request_json(path, IoLibraryError)
    result = load_io_library(
        description,
        base_dir=os.path.dirname(os.path.abspath(path)),
        pdk_variant=pdk_variant,
        pdk_root=pdk_root,
        description_path=path,
    )
    if report_path is not None:
        _refuse_input_collision(report_path, result["input_paths"])
    findings = result["findings"]
    failed = any(f["severity"] == "error" for f in findings)
    return {
        "schema_version": CHIP_SCHEMA_VERSION,
        "stage": STAGE,
        "status": "fail" if failed else "pass",
        "chip": result["io_library"]["name"],
        "inputs": result["inputs"],
        "outputs": [],
        "findings": findings,
        "stage_result": {
            "checks": result["checks"],
            "io_library": result["io_library"],
        },
        "provenance": build_provenance(
            pdk=result["pdk"], input_path=path, input_role=INPUT_ROLE_SOURCE
        ),
    }


def _refuse_input_collision(report_path: str, input_paths: list[str]) -> None:
    if not os.path.exists(report_path):
        return
    for path in input_paths:
        if os.path.exists(path) and os.path.samefile(report_path, path):
            raise IoLibraryError(
                f"refusing to write the report to {report_path}: it is an input "
                "of this run; choose another --output directory"
            )


def exit_code_for(report: dict[str, Any]) -> int:
    """The exit code of a ``check`` envelope: ``status`` is the verdict of
    record, the code is its shortcut."""
    return EXIT_FAIL if report["status"] == "fail" else EXIT_PASS


__all__ = [
    "CHIP_SCHEMA_VERSION",
    "EXIT_FAIL",
    "EXIT_PASS",
    "REPORT_FILE_NAME",
    "STAGE",
    "check_io_library",
    "exit_code_for",
    "resolve_document",
]

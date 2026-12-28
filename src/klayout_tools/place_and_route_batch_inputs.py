"""Prepare a portable place-and-route batch request and its input archive."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from ._magic_input import refuse_magic_input
from .place_and_route_batch_job import declared_input_fields
from .place_and_route_request import PlaceAndRouteError, _resolve_netlist

BATCH_INPUT_TOO_LARGE_CODE = "batch_input_too_large"
BATCH_INPUT_OUTSIDE_TREE_CODE = "batch_input_outside_tree"

_NO_FALLBACK = "(no local fallback: OpenROAD was not run on this host)"

#: Directories under the request directory that are never uploaded.
_EXCLUDED_DIRS = frozenset({".klt", ".git"})


def _tree_files(request_dir: str) -> list[tuple[str, str]]:
    """``(absolute path, archive name)`` for every file under
    ``request_dir`` outside :data:`_EXCLUDED_DIRS`, sorted."""
    files: list[tuple[str, str]] = []
    for current, dirs, names in os.walk(request_dir):
        dirs[:] = sorted(d for d in dirs if d not in _EXCLUDED_DIRS)
        for name in sorted(names):
            path = os.path.join(current, name)
            if os.path.isfile(path):
                files.append((path, os.path.relpath(path, request_dir)))
    return files


def _declared_inputs(request: dict[str, Any], request_dir: str) -> list[str]:
    """Validate the netlist and resolve every declared input against the submit root."""
    _resolve_netlist(request["netlist"], request_dir)
    return [
        os.path.abspath(os.path.join(request_dir, owner[key]))
        for owner, key in declared_input_fields(request)
    ]


def _archive_member(path: str, root: str, request_dir: str) -> str:
    real = os.path.realpath(path)
    if os.path.commonpath([root, real]) != root:
        raise PlaceAndRouteError(
            f"batch backend: input '{path}' is outside the request "
            f"directory '{request_dir}', so it cannot be uploaded; move it "
            f"under the request directory {_NO_FALLBACK}",
            code=BATCH_INPUT_OUTSIDE_TREE_CODE,
        )
    return os.path.relpath(real, root)


def _stage_macro(raw: dict, resolved: dict, member: Callable[[str], str]) -> dict:
    """Stage macro files while keeping placement settings and Liberty field names."""
    macro = {**raw, "lef": member(resolved["lef"])}
    if resolved["gds"] is not None:
        # The worker merges this view, and its klt may predate the refusal.
        refuse_magic_input(resolved["gds"], PlaceAndRouteError)
        macro["gds"] = member(resolved["gds"])
    if resolved["lib"] is not None:
        key = "liberty" if raw.get("liberty") is not None else "lib"
        macro[key] = {corner: member(path) for corner, path in resolved["lib"].items()}
    return macro


def package_inputs(
    request: dict[str, Any], request_dir: str, macros: list[dict], max_bytes: int
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Use the macro files selected at preflight for both containment and upload."""
    root = os.path.realpath(request_dir)
    files = _tree_files(request_dir)
    members = {name: path for path, name in files}
    aliases: dict[str, str] = {}

    def macro_member(path: str) -> str:
        name = _archive_member(path, root, request_dir)
        if name not in members:
            raise PlaceAndRouteError(
                f"batch backend: macro input '{path}' is excluded from the "
                "request archive",
                code=BATCH_INPUT_OUTSIDE_TREE_CODE,
            )
        # On the worker these fields are parsed as request text again. Give
        # literal dollar signs a safe archive name under an excluded directory.
        if "$" in name:
            if name not in aliases:
                basename = os.path.basename(name).replace("$", "_")
                aliases[name] = f".klt/batch-inputs/{len(aliases)}/{basename}"
                files.append((members[name], aliases[name]))
            return aliases[name]
        return "./" + name if name.startswith("~") else name

    if macros:
        request = {
            **request,
            "macros": [
                _stage_macro(raw, resolved, macro_member)
                for raw, resolved in zip(request["macros"], macros, strict=True)
            ],
        }
    for path in _declared_inputs(request, request_dir):
        _archive_member(path, root, request_dir)
    total = sum(os.path.getsize(path) for path in members.values())
    if total > max_bytes:
        raise PlaceAndRouteError(
            f"batch backend: the request directory holds {total} bytes of "
            f"input files, above the {max_bytes}-byte upload cap; "
            f"move the request into a smaller directory {_NO_FALLBACK}",
            code=BATCH_INPUT_TOO_LARGE_CODE,
        )
    return request, files

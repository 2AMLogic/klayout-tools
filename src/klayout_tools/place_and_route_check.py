"""``klt place-and-route --check`` (cheap mode): verify a committed report
against the request still on disk, without invoking OpenROAD (issue #2224).

Moved out of ``place_and_route.py`` (issue #11141, that file's size ceiling)
and still importable from ``klayout_tools.place_and_route``. The full
``--rerun`` mode is :mod:`klayout_tools.place_and_route_rerun`.

The request loader and resolvers are reached through ``place_and_route``, so
the check reads a request exactly as a run does.
"""

from __future__ import annotations

import os
from typing import Any

from ._provenance import content_hash
from ._report_verify import (
    build_check_result,
    get_path,
    hash_check,
    load_committed_report,
)
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_corner_decks import (
    reaches_repair_stage,
    repair_corner_names,
    repair_stdcell_decks,
    requested_repair_corners,
)
from .place_and_route_macro_views import check_entries as macro_view_checks
from .place_and_route_request import _validate_target_stage


def _repair_deck_hashes(
    names: list[str], cell_library: str, pdk_info: dict[str, Any]
) -> dict[str, str | None]:
    """Re-resolve each secondary deck so a missing one has its own failed check."""
    hashes: dict[str, str | None] = {}
    for name in names:
        try:
            path = repair_stdcell_decks([name], cell_library, pdk_info)[name]
        except PlaceAndRouteError:
            hashes[name] = None
        else:
            hashes[name] = content_hash(path)
    return hashes


def _place_and_route_provenance_hashes(
    request_path: str,
    request: dict[str, Any],
    *,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    corner: str | None = None,
) -> tuple[str | None, str | None, dict[str, str | None]]:
    """Re-derive the netlist, nominal deck and repair deck hashes for the request
    at ``request_path`` **without invoking OpenROAD** -- the cheap half of
    :func:`check_place_and_route_report`.

    Mirrors :func:`run_place_and_route`'s own hashing step for step: the
    gate-level netlist resolves through the same :func:`_resolve_netlist` and
    is hashed as ``provenance.input`` (role ``netlist``), and the liberty
    resolves through the same :func:`_resolve_liberty` and is hashed as
    ``provenance.deck``. Each additional repair deck is re-resolved from the
    same PDK installation. Raises :class:`PlaceAndRouteError` for a request
    that cannot be read, validated, or resolved -- never a traceback.
    """
    from . import place_and_route  # lazy: place_and_route imports this module

    request_dir = os.path.dirname(os.path.abspath(request_path))
    netlist_path = place_and_route._resolve_netlist(request["netlist"], request_dir)

    pdk_spec = request["pdk"]
    if not isinstance(pdk_spec, dict):
        raise PlaceAndRouteError("request.pdk must be a JSON object")
    cell_library = pdk_spec.get("cell_library")
    if not isinstance(cell_library, str) or not cell_library:
        raise PlaceAndRouteError("request.pdk.cell_library is required")
    liberty_path, nominal, pdk_info = place_and_route._resolve_liberty(
        cell_library,
        corner if corner is not None else pdk_spec.get("corner"),
        variant=pdk_variant,
        root=pdk_root,
    )
    repair_decks = {}
    if names := requested_repair_corners(pdk_spec):
        target_stage = _validate_target_stage(request.get("target_stage", "route"))
        if reaches_repair_stage(target_stage):
            extras = repair_corner_names(names, nominal)[1:]
            repair_decks = _repair_deck_hashes(extras, cell_library, pdk_info)
    return content_hash(netlist_path), content_hash(liberty_path), repair_decks


def _repair_deck_checks(
    committed: dict[str, Any], current: dict[str, str | None]
) -> list[dict[str, Any]]:
    recorded = get_path(committed, ("provenance", "repair_decks"))
    if not isinstance(recorded, dict):
        recorded = {}
    return [
        hash_check(
            f"provenance.repair_decks[{name}]", recorded.get(name), current.get(name)
        )
        for name in sorted(recorded.keys() | current.keys())
    ]


def check_place_and_route_report(
    report_path: str,
    request_path: str,
    *,
    threads: int | str | None = None,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
) -> dict[str, Any]:
    """Compare committed netlist and Liberty digests to the current inputs, and
    the digests of the macro views the report records (issue #11141) to the
    files on disk.

    Each rebuilt corner has its own set. This engine-free check excludes thread
    count. See the ``--check`` / ``--rerun`` contract in
    ``docs/cli/place-and-route.md``.
    """
    from . import place_and_route  # lazy: place_and_route imports this module

    committed = load_committed_report(report_path, PlaceAndRouteError)
    request = place_and_route.load_request(request_path, threads=threads)
    rebuild_corners = place_and_route._validate_rebuild_corners(request)
    request_dir = os.path.dirname(os.path.abspath(request_path))
    stage_root = place_and_route._stage_root(request_dir, request)
    hdl_toplevel = str(request["hdl_toplevel"])
    if rebuild_corners is not None:
        # Issue #3507: a multi-corner request is verified per unit -- each
        # corner's recorded input/deck digests against a fresh re-hash.
        by_corner = {
            run.get("corner"): run
            for run in committed.get("corner_runs") or []
            if isinstance(run, dict)
        }
        unit_checks = []
        for name in rebuild_corners:
            input_hash, deck_hash, _ = _place_and_route_provenance_hashes(
                request_path,
                request,
                pdk_variant=pdk_variant,
                pdk_root=pdk_root,
                corner=name,
            )
            recorded = by_corner.get(name, {})
            unit_checks.append(
                hash_check(
                    f"corner_runs[{name}].input_content_hash",
                    recorded.get("input_content_hash"),
                    input_hash,
                )
            )
            unit_checks.append(
                hash_check(
                    f"corner_runs[{name}].deck_content_hash",
                    recorded.get("deck_content_hash"),
                    deck_hash,
                )
            )
            unit_checks += macro_view_checks(
                recorded,
                os.path.join(stage_root, name),
                hdl_toplevel,
                request_dir,
                prefix=f"corner_runs[{name}].",
            )
        return build_check_result(report_path=report_path, checks=unit_checks)
    input_hash, deck_hash, repair_decks = _place_and_route_provenance_hashes(
        request_path, request, pdk_variant=pdk_variant, pdk_root=pdk_root
    )
    checks = [
        hash_check(
            "provenance.input.content_hash",
            get_path(committed, ("provenance", "input", "content_hash")),
            input_hash,
        ),
        hash_check(
            "provenance.deck.content_hash",
            get_path(committed, ("provenance", "deck", "content_hash")),
            deck_hash,
        ),
    ]
    checks += _repair_deck_checks(committed, repair_decks)
    checks += macro_view_checks(committed, stage_root, hdl_toplevel, request_dir)
    return build_check_result(report_path=report_path, checks=checks)

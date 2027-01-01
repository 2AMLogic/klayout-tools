"""``klt sta --check`` / ``--rerun``: verify a committed ``klt sta`` report
still reproduces from the request that produced it (issue #5841).

The ``klt sta`` counterpart of :func:`place_and_route.check_place_and_route_report`
and :func:`place_and_route.rerun_place_and_route_report` (issue #2224), built
from the same :mod:`klayout_tools._report_verify` blocks. It lives beside
:mod:`klayout_tools.post_route_sta` rather than in it so the 4.6k-line analysis
module does not grow.

- **Cheap mode** (:func:`check_sta_report`): re-resolve the request's geometry
  source (``def`` or ``verilog``), standard-cell liberty(ies) and caller-supplied
  ``spef``, re-hash them and the request itself, and compare against the digests
  the committed report recorded -- no OpenROAD run. The request digest
  (``provenance.request_sha256``, issue #11143) covers what no file digest does:
  the constraints and every other field. A single-corner report records
  ``provenance.input.content_hash`` and ``provenance.deck.content_hash``; a
  multi-corner one (``pdk.corners`` or a map-form ``spef``) hoists
  ``provenance.input`` and carries one ``corners[].deck.content_hash`` per
  corner, so each corner is checked on its own and the drifted corner is named
  in the check's ``field``. A scalar ``spef`` adds one top-level
  ``spef_content_hash`` check; a map-form one adds a
  ``corners[<corner>,<axis>].spef_content_hash`` check per cell (issue #9588).
  A ``constraints.power_activity_file`` adds its digest against each report
  block's ``power_basis.activity_file.content_hash`` (issue #12032).
- **Full mode** (:func:`rerun_sta_report`): re-run ``run_sta`` and diff the
  verdict-bearing fields, excluding the version echoes
  (:data:`~._report_verify.VOLATILE_FLOW_PATHS`) and the run-scoped bookkeeping
  in :data:`RERUN_BOOKKEEPING_PATHS` (plus :data:`RELOCATED_OUTPUT_PATHS` for a
  ``--work-dir`` re-run, issue #10184).

The request stays positional: a ``klt sta`` report records its digest but does
not echo it (see ``_report_verify.py``'s module docstring).
"""

from __future__ import annotations

import os
from typing import Any

from . import _sta_spef_inputs, pdk_io_library
from ._digest import canonical_json_sha256, content_hash
from ._report_verify import (
    VOLATILE_FLOW_PATHS,
    build_check_result,
    build_rerun_result,
    get_path,
    hash_check,
    load_committed_report,
    strip_path_patterns,
)
from ._report_verify_exclude import LIST_ITEM
from ._sta_activity_file import activity_file_checks
from ._sta_artifact_inputs import StoredInputs
from .post_route_sta import (
    PostRouteStaError,
    _resolve_def,
    _resolve_liberty,
    _resolve_pdk_selection,
    _resolve_verilog,
    load_request,
    run_sta,
)

#: Run-scoped bookkeeping dropped from *both* sides of a ``--rerun`` diff.
#: ``engine_log`` is the whole object -- ``invocation_id`` (a fresh ``uuid4``
#: per OpenROAD invocation) and the retained log
#: ``directory``/``stdout_path``/``stderr_path``/``metadata_path`` named after
#: it -- so two identical runs never agree on it. The ``sdf`` digest was
#: dropped because OpenSTA's ``(DATE ...)`` header made it differ between two
#: runs of one request. The delivered header is fixed since issue #12499
#: (:mod:`.sdf_date`), but a report committed before that carries the digest
#: of a dated file, so comparing it is a separate decision and the exclusion
#: stands (``docs/cli/sta.md``, "Post-route SDF per corner"); only the digest
#: is dropped, ``sdf.path``/``scope`` are still compared.
#: Paths, never bare key names: the ``io_constraints`` maps are keyed by port
#: name, and a port called ``engine_log`` must still be compared.
RERUN_BOOKKEEPING_PATHS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("engine_log",),
        ("corners", LIST_ITEM, "engine_log"),
        ("sdf", "content_hash"),
        ("corners", LIST_ITEM, "sdf", "content_hash"),
    }
)


#: Extra path-keyed exclusions of a ``--rerun --work-dir`` (issue #10184): where
#: the files the run *wrote* ended up. The caller chose that directory for this
#: run, so against a report committed from another one (the default
#: ``.klt/sta/`` included) the location is bookkeeping, not evidence drift. Only
#: ``path``/``scope`` go: whether an ``sdf`` exists at all, its ``time_unit``,
#: and a derived LEF's or netlist copy's ``content_hash`` are still compared.
RELOCATED_OUTPUT_PATHS: frozenset[tuple[str, ...]] = frozenset(
    (*prefix, field)
    for prefix in (
        ("sdf",),
        ("corners", LIST_ITEM, "sdf"),
        ("engine_netlist",),
        ("provenance", "derived_macro_lefs", LIST_ITEM),
    )
    for field in ("path", "scope")
)


def _canonicalize_sta_report_for_rerun_diff(
    report: dict[str, Any], *, relocated: bool = False
) -> dict[str, Any]:
    """``report`` with the run-scoped bookkeeping removed -- the comparison
    view :func:`rerun_sta_report` diffs, never what it embeds as ``fresh``.
    ``relocated`` (a ``--work-dir`` re-run) drops :data:`RELOCATED_OUTPUT_PATHS`
    as well."""
    paths = RERUN_BOOKKEEPING_PATHS | (RELOCATED_OUTPUT_PATHS if relocated else set())
    return strip_path_patterns(report, paths)


def _sta_provenance_hashes(
    request: dict[str, Any],
    request_dir: str,
    stored: StoredInputs,
    *,
    pdk_variant: str | None,
    pdk_root: str | None,
) -> tuple[
    str | None,
    dict[tuple[str, str | None], str | None],
    dict[str | None, str],
    bool,
    dict[str, dict[str, str | None]],
]:
    """Re-derive ``(input_content_hash, {(liberty, interconnect): deck_content_hash},
    {interconnect: spef_content_hash}, multi_corner, {liberty: {io_filename:
    content_hash}})`` for the loaded request without invoking OpenROAD,
    mirroring :func:`post_route_sta.run_sta`'s own resolution. The last map is
    empty without ``pdk.io_library``.

    The SPEF digests are keyed as :func:`_sta_spef_inputs.attach_hashes` records
    them: ``None`` for a scalar ``spef``, the interconnect corner for a map-form
    one, empty for a request with no ``spef``. ``multi_corner`` indicates a
    ``corners[]`` report (``pdk.corners`` or a SPEF map). An ``artifact:``
    input (issue #10185) is fetched and verified
    through ``stored`` and hashed like any other file. Raises
    :class:`PostRouteStaError` for a request that cannot be resolved.
    """
    has_def = "def" in request
    has_verilog = "verilog" in request
    if has_def == has_verilog:
        raise PostRouteStaError(
            "request must include exactly one of 'def' or 'verilog'"
        )
    input_path = (
        stored.fetch("def", _resolve_def(request["def"], request_dir))
        if has_def
        else stored.fetch("verilog", _resolve_verilog(request["verilog"], request_dir))
    )

    cell_library, requested_corner, requested_corners = _resolve_pdk_selection(request)
    spef = request.get("spef")
    spef_hashes = _sta_spef_inputs.request_hashes(spef, request_dir, stored)
    multi_corner = requested_corners is not None or isinstance(spef, dict)
    axes: list[str | None] = list(spef) if isinstance(spef, dict) and spef else [None]
    names = requested_corners if requested_corners is not None else [requested_corner]

    selection = pdk_io_library.io_library(request["pdk"], PostRouteStaError)
    deck_hashes: dict[tuple[str, str | None], str | None] = {}
    io_hashes: dict[str, dict[str, str | None]] = {}
    for name in names:
        liberty_path, corner, info = _resolve_liberty(
            cell_library, name, variant=pdk_variant, root=pdk_root
        )
        digest = content_hash(liberty_path)
        for axis in axes:
            deck_hashes[corner, axis] = digest
        views = pdk_io_library.physical_views(selection, info, PostRouteStaError)
        io_corner = pdk_io_library.with_io_corner(
            {"name": corner}, views, PostRouteStaError
        )
        io_hashes[corner] = io_corner.get("io_liberty_hashes", {})
    input_hash = content_hash(input_path)
    return input_hash, deck_hashes, spef_hashes, multi_corner, io_hashes


def _spef_checks(
    committed: dict[str, Any],
    by_corner: dict[tuple[str, str | None], dict[str, Any]],
    deck_hashes: dict[tuple[str, str | None], str | None],
    spef_hashes: dict[str | None, str],
) -> list[dict[str, Any]]:
    """The ``spef_content_hash`` checks for a request that carries a ``spef``.

    A scalar ``spef`` is one top-level ``spef_content_hash`` entry, however many
    Liberty corners share it. A map-form ``spef`` is one entry per
    ``corners[<corner>,<axis>]`` cell the request declares (labelled like the
    deck entries), compared against that cell's own recorded digest; a cell
    missing from the report has no digest, so it never matches. A request with
    no ``spef`` adds nothing. Appended after the deck checks so every existing
    ``checks[]`` entry keeps its position.
    """
    if None in spef_hashes:
        return [
            hash_check(
                "spef_content_hash",
                get_path(committed, ("spef_content_hash",)),
                spef_hashes[None],
            )
        ]
    return [
        hash_check(
            f"corners[{corner},{axis}].spef_content_hash",
            get_path(by_corner.get((corner, axis), {}), ("spef_content_hash",)),
            spef_hashes[axis],
        )
        for corner, axis in deck_hashes
        if axis in spef_hashes
    ]


def _io_liberty_checks(
    entry: dict[str, Any], current: dict[str, str | None], prefix: str = ""
) -> list[dict[str, Any]]:
    """One check per pad Liberty that ``entry`` (the report or one of its
    ``corners[]``) recorded or the installation now selects, so a missing,
    added or changed model each reads as drift. Nothing without either."""
    recorded = get_path(entry, ("io_library", "liberty_content_hashes"))
    if not isinstance(recorded, dict):
        recorded = {}
    return [
        hash_check(
            f"{prefix}io_library.liberty_content_hashes[{name}]",
            recorded.get(name),
            current.get(name),
        )
        for name in sorted(recorded.keys() | current.keys())
    ]


def check_sta_report(
    report_path: str,
    request_path: str,
    *,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
) -> dict[str, Any]:
    """``klt sta <request> --check <report>`` (cheap mode, issue #5841):
    verify the committed report at ``report_path`` still reproduces from the
    request at ``request_path``, without invoking OpenROAD.

    Returns the shared ``--check`` payload
    (:func:`~._report_verify.build_check_result`): ``status: "match"`` when the
    geometry, every liberty hash (``pdk.io_library``'s pad models included),
    every SPEF hash and the request digest agree
    with the recorded digests, ``"drifted"`` naming which moved otherwise. A
    recorded hash that is itself ``None`` (or a corner absent from the report)
    never counts as a match -- so a report written before
    ``spef_content_hash`` existed reads ``drifted`` against a request that has a
    ``spef``, and one with no ``provenance.request_sha256`` always does.

    Raises :class:`PostRouteStaError` for a missing/unparseable report or an
    unresolvable request -- never a traceback.
    """
    committed = load_committed_report(report_path, PostRouteStaError)
    request = load_request(request_path)
    request_dir = os.path.dirname(os.path.abspath(request_path))
    # Issue #10185: a stored input is fetched to a temporary directory that is
    # gone again once it has been hashed -- `--check` alone keeps nothing.
    with StoredInputs() as stored:
        input_hash, deck_hashes, spef_hashes, multi_corner, io_hashes = (
            _sta_provenance_hashes(
                request,
                request_dir,
                stored,
                pdk_variant=pdk_variant,
                pdk_root=pdk_root,
            )
        )
    # Issue #12032: the activity file is an input the request digest does not
    # cover; empty unless the request names one.
    activity_checks = activity_file_checks(committed, request, request_dir)
    # Issue #11143: listed last, so every other entry keeps its position.
    request_check = hash_check(
        "provenance.request_sha256",
        get_path(committed, ("provenance", "request_sha256")),
        canonical_json_sha256(request),
    )
    checks = [
        hash_check(
            "provenance.input.content_hash",
            get_path(committed, ("provenance", "input", "content_hash")),
            input_hash,
        )
    ]
    entries = committed.get("corners")
    if not multi_corner:
        (deck_hash,) = deck_hashes.values()
        checks.append(
            hash_check(
                "provenance.deck.content_hash",
                get_path(committed, ("provenance", "deck", "content_hash")),
                deck_hash,
            )
        )
        if not isinstance(entries, list):
            (pad_hashes,) = io_hashes.values()
            checks.extend(_io_liberty_checks(committed, pad_hashes))
            checks.extend(_spef_checks(committed, {}, deck_hashes, spef_hashes))
            checks.extend(activity_checks)
            checks.append(request_check)
            return build_check_result(report_path=report_path, checks=checks)

    by_corner = {
        (entry["corner"], entry.get("interconnect_corner")): entry
        for entry in (entries if isinstance(entries, list) else [])
        if isinstance(entry, dict)
        and isinstance(entry.get("corner"), str)
        and isinstance(entry.get("interconnect_corner"), (str, type(None)))
    }
    # Include entries present on only one side when the request or report changes.
    for cell in dict.fromkeys([*by_corner, *deck_hashes]):
        corner, axis = cell
        label = corner if axis is None else f"{corner},{axis}"
        checks.append(
            hash_check(
                f"corners[{label}].deck.content_hash",
                get_path(by_corner.get(cell, {}), ("deck", "content_hash")),
                deck_hashes.get(cell),
            )
        )
        checks.extend(
            _io_liberty_checks(
                by_corner.get(cell, {}),
                io_hashes.get(corner, {}),
                prefix=f"corners[{label}].",
            )
        )
    checks.extend(_spef_checks(committed, by_corner, deck_hashes, spef_hashes))
    checks.extend(activity_checks)
    checks.append(request_check)
    return build_check_result(report_path=report_path, checks=checks)


def rerun_sta_report(
    report_path: str,
    request_path: str,
    *,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    work_dir: str | None = None,
) -> dict[str, Any]:
    """``klt sta <request> --check <report> --rerun`` (full mode, issue
    #5841): re-run the analysis the request declares and diff the fresh report
    against the committed one via :func:`~._report_verify.build_rerun_result`.

    Excludes :data:`~._report_verify.VOLATILE_FLOW_PATHS` (the klt/klayout/PDK
    version echoes plus ``engine_version``) and canonicalizes
    :data:`RERUN_BOOKKEEPING_PATHS` out of both sides first. Both sides carry
    the same ``{path, scope}`` envelopes (schema 2), so a committed report is
    compared as-is, never re-scrubbed.

    **Re-running rewrites** ``.klt/sta/`` next to the request, exactly as a
    normal ``klt sta`` run does -- or ``work_dir`` (``--work-dir``, issue
    #10184) when given, leaving the request's directory untouched; the diff
    then also ignores :data:`RELOCATED_OUTPUT_PATHS`. Raises
    :class:`PostRouteStaError` for a missing/unparseable report or any error
    the re-run raises -- and the re-run owns that directory while it runs, so
    a run already writing there refuses it with
    :class:`~klayout_tools.output_lock.OutputDirLockedError` (issue #10330).
    """
    committed = load_committed_report(report_path, PostRouteStaError)
    fresh = run_sta(
        request_path, pdk_variant=pdk_variant, pdk_root=pdk_root, work_dir=work_dir
    )
    relocated = work_dir is not None
    return build_rerun_result(
        report_path=report_path,
        committed=committed,
        fresh=fresh,
        exclude=VOLATILE_FLOW_PATHS,
        committed_for_diff=_canonicalize_sta_report_for_rerun_diff(
            committed, relocated=relocated
        ),
        fresh_for_diff=_canonicalize_sta_report_for_rerun_diff(
            fresh, relocated=relocated
        ),
    )

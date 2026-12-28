"""Opt-in `sta` evidence requirements for T1 item 5: ``require_annotation_complete``
(issue #3258, moved here from :mod:`.signoff`) and ``require_complete_constraints``
(issue #5234).

``require_complete_constraints`` grading:

``klt sta`` reports a per-session ``constraint_completeness`` block (issue
#2780) that is separate from ``timing_status``: a design can report finite
slack and still carry unconstrained endpoints, unclocked registers or inputs
without an arrival (issue #11277). An evidence entry citing a `sta` envelope
may set ``"require_complete_constraints": true``; item 5 then grades
``unmet`` when any graded corner's ``constraint_completeness.status`` is not
literal ``"complete"`` (missing, ``null``, malformed and ``unknown`` all fail
closed), and each shortfall names the three counts. Off by default, so
existing citations grade unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._jsonnum import is_int

_REASON_CHECK_FAILED = "check_failed"


def _scopes(envelope: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The corner set graded by ``_sta_timing_passed``: every ``corners[]``
    entry of a multi-corner response, or the flat envelope itself."""
    corners = envelope.get("corners")
    if isinstance(corners, list):
        return [c for c in corners if isinstance(c, dict)]
    return [envelope]


def _exception_endpoint(entry: dict[str, Any], side: str) -> dict[str, Any] | None:
    """Preserve one valid selector and its optional edge qualifier."""
    port_key = f"{side}_port"
    if (side in entry) == (port_key in entry):
        return None
    key = port_key if port_key in entry else side
    if not isinstance(entry[key], str) or not entry[key]:
        return None
    endpoint = {key: entry[key]}
    edge_key = f"{side}_edge"
    if edge_key in entry:
        if entry[edge_key] not in ("rise", "fall"):
            return None
        endpoint[edge_key] = entry[edge_key]
    return endpoint


def _exception_entry(entry: Any) -> dict[str, Any] | None:
    """Project a measured record onto the exception that the session applied."""
    if not isinstance(entry, dict):
        return None
    source = _exception_endpoint(entry, "from")
    target = _exception_endpoint(entry, "to")
    if source is None or target is None:
        return None
    through = entry.get("through")
    if through is not None and (not isinstance(through, str) or not through):
        return None
    if not is_int(entry.get("index")) or entry["index"] < 0:
        return None
    if not all(is_int(entry.get(key)) and entry[key] > 0 for key in ("setup", "hold")):
        return None
    return {
        "index": entry["index"],
        **source,
        "through": through,
        **target,
        "setup": entry["setup"],
        "hold": entry["hold"],
    }


def sta_exception_disclosure(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """The exception identities for the same corners that signoff grades."""
    corners = []
    for scope in _scopes(envelope):
        if "multicycle_paths" not in scope or scope["multicycle_paths"] == []:
            continue
        paths = scope["multicycle_paths"]
        records = (
            [_exception_entry(entry) for entry in paths]
            if isinstance(paths, list)
            else None
        )
        corners.append(
            {
                "corner": scope.get("corner"),
                "multicycle_paths": records
                if records is not None and None not in records
                else None,
            }
        )
    if not corners:
        return {}
    provenance = envelope.get("provenance")
    digest = provenance.get("request_sha256") if isinstance(provenance, dict) else None
    return {
        "applied_exceptions": {
            "request_sha256": digest if isinstance(digest, str) else None,
            "corners": corners,
        }
    }


def sta_clock_targets_disclosure(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """The clock periods the cited ``klt sta`` run was timed at (issue #9645).

    ``klt sta`` already echoes ``clock_targets`` (issue #4241) and, when a
    ``period_ns`` is a per-corner map (issue #5240), gives each ``corners[]``
    entry its own ``clock_targets`` with the periods resolved for that corner.
    Signoff grades each corner's slack at the period that corner was run
    with; this echoes those periods so the verdict shows what a ``met`` was
    graded at. Disclosed, never graded.

    Returns ``clock_targets`` (the envelope's top-level echo, which keeps the
    map form when per-corner) and, for a multi-corner envelope,
    ``corner_clock_targets`` (``{corner: clock_targets}``). A key is omitted
    when the envelope carries nothing for it, so an envelope written before
    the field existed renders exactly as it did before."""
    disclosure: dict[str, Any] = {}
    targets = envelope.get("clock_targets")
    if isinstance(targets, dict):
        disclosure["clock_targets"] = targets
    corners = envelope.get("corners")
    if isinstance(corners, list):
        per_corner = {
            corner["corner"]: corner["clock_targets"]
            for corner in corners
            if isinstance(corner, dict)
            and isinstance(corner.get("corner"), str)
            and isinstance(corner.get("clock_targets"), dict)
        }
        if per_corner:
            disclosure["corner_clock_targets"] = per_corner
    return disclosure


def sta_check_disclosure(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """The additive, never-graded disclosures every ``sta`` detail carries --
    the check's (aggregation mode) and the citation's (manifest mode): the
    effective clock targets (issue #9645) and any applied exceptions."""
    return {
        **sta_clock_targets_disclosure(envelope),
        **sta_exception_disclosure(envelope),
    }


def sta_citation_detail(kind: str, envelope: dict[str, Any]) -> dict[str, Any]:
    """Attach the STA disclosures to its own citation in a compound item: the
    envelope's ``geometry_source`` (issue #7711 -- always disclosed, never
    graded unless ``require_routed_geometry``) plus :func:`sta_check_disclosure`."""
    if kind != "sta":
        return {}
    return {
        "detail": {
            "geometry_source": envelope.get("geometry_source"),
            **sta_check_disclosure(envelope),
        }
    }


def sta_item_exception_detail(item_id: int, extra: dict[str, Any]) -> dict[str, Any]:
    """An item with one exception-backed STA report can name its request and corners."""
    if item_id != 5:
        return {}
    details = [
        {"applied_exceptions": c["detail"]["applied_exceptions"]}
        for c in extra.get("citations", [])
        if c.get("kind") == "sta" and "applied_exceptions" in c.get("detail", {})
    ]
    return details[0] if len(details) == 1 else {}


def _check_count(block: dict[str, Any], key: str) -> int | None:
    """One completeness check's ``count``; ``None`` when the check was
    ``unavailable`` (or malformed) -- never coerced to ``0``."""
    check = block.get(key)
    if not isinstance(check, dict) or check.get("status") != "ok":
        return None
    count = check.get("count")
    if not is_int(count):
        return None
    return count


def constraint_completeness_status(scope: Mapping[str, Any]) -> str | None:
    """A corner's ``constraint_completeness.status`` (``None`` if absent)."""
    block = scope.get("constraint_completeness")
    if not isinstance(block, dict):
        return None
    status = block.get("status")
    return status if isinstance(status, str) else None


def sta_constraint_shortfalls(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    """Corners whose ``constraint_completeness.status`` is not ``"complete"``,
    as ``{corner, status, unconstrained_endpoints, unclocked_registers,
    unconstrained_inputs}`` (counts only; ``None`` when that check was
    unavailable, and for an envelope written before issue #11277 added the
    input check)."""
    shortfalls: list[dict[str, Any]] = []
    # A multi-corner response with no usable entry proves nothing either.
    scopes = _scopes(envelope)
    if isinstance(envelope.get("corners"), list) and not scopes:
        return [
            {
                "corner": None,
                "status": None,
                "unconstrained_endpoints": None,
                "unclocked_registers": None,
                "unconstrained_inputs": None,
            }
        ]
    for scope in scopes:
        if constraint_completeness_status(scope) == "complete":
            continue
        block = scope.get("constraint_completeness")
        block = block if isinstance(block, dict) else {}
        shortfalls.append(
            {
                "corner": scope.get("corner"),
                "status": constraint_completeness_status(scope),
                "unconstrained_endpoints": _check_count(
                    block, "unconstrained_endpoints"
                ),
                "unclocked_registers": _check_count(block, "unclocked_registers"),
                "unconstrained_inputs": _check_count(block, "unconstrained_inputs"),
            }
        )
    return shortfalls


def sta_constraint_refusal(
    check_kind: str, spec: dict[str, Any], envelope: dict[str, Any]
) -> tuple[str, str, None, dict[str, Any]] | None:
    """The ``unmet`` grade for a cited `sta` envelope with incomplete
    constraints when the entry opted in; ``None`` when off, not ``sta``, or
    every graded corner is complete."""
    if check_kind != "sta" or spec.get("require_complete_constraints") is not True:
        return None
    shortfalls = sta_constraint_shortfalls(envelope)
    if not shortfalls:
        return None
    return (
        "unmet",
        _REASON_CHECK_FAILED,
        None,
        {"sta_constraints_incomplete": shortfalls},
    )


def sta_annotation_shortfalls(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    """The corners of a `klt sta` envelope whose ``spef_annotation`` block is
    present but does not report ``annotation_complete`` as literal ``True``
    (issue #3258), as ``{"corner", "annotation_complete",
    "annotation_warning"}`` entries.

    Graded over the same corner set as :func:`_sta_timing_passed` (every
    corner of a multi-corner response, or the flat envelope itself). A corner
    whose ``spef_annotation`` is absent or ``null`` (no SPEF supplied) is not
    a shortfall: the requirement cannot turn a no-SPEF run into a parasitics
    claim. A present block whose ``annotation_complete`` is missing, ``null``
    or non-boolean *is* one (fail-closed).
    """
    corners = envelope.get("corners")
    scopes = (
        [c for c in corners if isinstance(c, dict)]
        if isinstance(corners, list)
        else [envelope]
    )
    shortfalls: list[dict[str, Any]] = []
    for scope in scopes:
        block = scope.get("spef_annotation")
        if block is None:
            continue
        if not isinstance(block, dict):
            shortfalls.append(
                {
                    "corner": scope.get("corner"),
                    "annotation_complete": None,
                    "annotation_warning": None,
                }
            )
            continue
        if block.get("annotation_complete") is True:
            continue
        shortfalls.append(
            {
                "corner": scope.get("corner"),
                "annotation_complete": block.get("annotation_complete"),
                "annotation_warning": block.get("annotation_warning"),
            }
        )
    return shortfalls


def sta_annotation_refusal(
    check_kind: str, spec: dict[str, Any], envelope: dict[str, Any]
) -> tuple[str, str, None, dict[str, Any]] | None:
    """Issue #3258: the ``unmet`` grade for a cited `sta` envelope whose SPEF
    annotation was not fully applied, when the evidence entry opted in with
    ``require_annotation_complete``; ``None`` when the requirement is off, the
    kind is not ``sta``, or every annotated corner is complete. The offending
    corner(s)' ``annotation_warning`` ride along as the item's detail.
    """
    if check_kind != "sta" or spec.get("require_annotation_complete") is not True:
        return None
    shortfalls = sta_annotation_shortfalls(envelope)
    if not shortfalls:
        return None
    return (
        "unmet",
        _REASON_CHECK_FAILED,
        None,
        {"sta_annotation_incomplete": shortfalls},
    )

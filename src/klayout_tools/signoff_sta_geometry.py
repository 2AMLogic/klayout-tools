"""`sta` envelope-level grading for T1 item 5 (issue #7711): the top-level
``status`` guard, the baseline per-corner timing rule with the listing of the
corners that fail it (issue #10448), the opt-in ``require_routed_geometry``
requirement, and the opt-in ``require_measured_hold_slack`` requirement (issue
#9742).

``status`` (default behaviour):

``klt sta`` always reports ``status: "ok"`` -- a failed run never emits the
envelope (``docs/cli/sta.md``) -- so a present ``status`` that is anything
else can only come from a hand-edited or foreign envelope that declares its
own run not-ok. Such an envelope grades ``unmet``/``check_failed`` with
``detail.sta_status`` naming the value. An *absent* ``status`` is unchanged,
so an envelope written before the field existed is not failed retroactively.

``require_routed_geometry`` (opt-in):

``geometry_source`` is a caller-supplied label (``"routed"`` |
``"placement_estimate"`` | ``"netlist_estimate"``), surfaced on the citation
but **not** part of the default predicate: item 5 is the pre-layout
corner-timing item, and ``klt sta`` is documented for characterising pre-route
DEFs. An evidence entry citing a `sta` envelope may set
``"require_routed_geometry": true``; item 5 then grades ``unmet`` unless the
top-level ``geometry_source`` is the literal string ``"routed"`` (any other
string, missing, ``null`` and non-string all fail closed). Off by default, so
existing citations grade unchanged -- the same additive shape as
``require_annotation_complete`` (#3258) and ``require_complete_constraints``
(#5234).

``require_measured_hold_slack`` (opt-in, issue #9742):

The baseline timing rule (:func:`~.signoff._sta_timing_passed`) accepts a
corner's ``worst_hold_slack_ns`` of ``None`` -- no hold path to measure, e.g.
a purely combinational design -- so a corner whose hold slack was never
reported reads exactly like one whose hold slack was measured and clean, and
a setup-and-hold claim can rest its hold half on nothing. An evidence entry
citing a `sta` envelope may set ``"require_measured_hold_slack": true``;
every graded corner (the baseline rule's own corner set) must then report a
number. One that reports ``null``, nothing or a malformed value grades
``unmet``/``check_failed`` with ``detail.sta_hold_slack_unmeasured`` naming
each affected corner and the value it reported. A negative slack is still a
measurement, so the baseline rule alone fails it. Off by default, so a
combinational-only design grades as it always has.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._jsonnum import is_number
from .signoff_sta_constraints import (
    _scopes,
    sta_annotation_refusal,
    sta_constraint_refusal,
)

_REASON_CHECK_FAILED = "check_failed"

#: The boolean opt-in keys an evidence entry citing a `sta` envelope may set.
#: Each must be a real ``bool`` when present; a non-boolean value makes the
#: entry malformed (``invalid_evidence``) rather than silently reading as off.
STA_BOOL_OPTIONS = (
    "require_annotation_complete",
    "require_complete_constraints",
    "require_routed_geometry",
    "require_measured_hold_slack",
)


def sta_timing_shape(envelope: Mapping[str, Any]) -> bool:
    return "timing_status" in envelope or isinstance(envelope.get("corners"), list)


def sta_manifest_fields(
    spec: Mapping[str, Any], envelope: Mapping[str, Any]
) -> frozenset[str]:
    """Fields whose original values receive a specific STA manifest verdict."""
    fields = {"status"} if "status" in envelope else set()
    if spec.get("require_routed_geometry") is True:
        fields.add("geometry_source")
    return frozenset(fields)


def sta_status_ok(envelope: Mapping[str, Any]) -> bool:
    """Whether the envelope's own top-level ``status`` leaves it gradable: it
    is absent, or the literal string ``"ok"`` (``null`` and every other value
    mean the envelope declares its run not-ok)."""
    return "status" not in envelope or envelope["status"] == "ok"


def sta_status_detail(kind: str, envelope: Mapping[str, Any]) -> dict[str, Any]:
    """``{"sta_status": <value>}`` for a `sta` envelope that failed the
    :func:`sta_status_ok` guard; ``{}`` otherwise."""
    if kind != "sta" or sta_status_ok(envelope):
        return {}
    return {"sta_status": envelope["status"]}


def sta_geometry_refusal(
    check_kind: str, spec: Mapping[str, Any], envelope: Mapping[str, Any]
) -> tuple[str, str, None, dict[str, Any]] | None:
    """The ``unmet`` grade for a cited `sta` envelope whose ``geometry_source``
    is not literal ``"routed"`` when the entry opted in; ``None`` when off,
    not ``sta``, or routed."""
    if check_kind != "sta" or spec.get("require_routed_geometry") is not True:
        return None
    source = envelope.get("geometry_source")
    if isinstance(source, str) and source == "routed":
        return None
    return (
        "unmet",
        _REASON_CHECK_FAILED,
        None,
        {"sta_geometry_not_routed": {"geometry_source": source}},
    )


def _hold_slack_shortfall(scope: Mapping[str, Any], *, flat: bool) -> dict[str, Any]:
    """One corner whose ``worst_hold_slack_ns`` is not a number, carrying the
    value it reported (``None`` for an absent key, as for JSON ``null``).

    A flat envelope's single corner is identified as such when the envelope
    gives it no name, rather than left as an anonymous ``None``."""
    corner = scope.get("corner")
    shortfall = {
        "corner": corner,
        "worst_hold_slack_ns": scope.get("worst_hold_slack_ns"),
    }
    if flat and not (isinstance(corner, str) and corner):
        shortfall["single_corner"] = True
    return shortfall


def sta_hold_slack_shortfalls(envelope: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Corners of a `klt sta` envelope whose ``worst_hold_slack_ns`` is not a
    number, as ``{corner, worst_hold_slack_ns}`` entries in envelope order
    (issue #9742).

    Graded over the same corner set as the baseline timing rule: every
    ``corners[]`` entry of a multi-corner response, or the flat envelope
    itself. ``is_number`` is that rule's own test, so the two agree on what a
    measurement is: a negative value is one (the rule fails it; it is not
    listed), while a ``null``, absent or malformed value is listed -- the
    malformed ones on a citation the rule has already failed. A response with
    no usable ``corners[]`` entry has no corner to list.
    """
    flat = not isinstance(envelope.get("corners"), list)
    return [
        _hold_slack_shortfall(scope, flat=flat)
        for scope in _scopes(envelope)
        if not is_number(scope.get("worst_hold_slack_ns"))
    ]


def sta_corner_failed_checks(fields: Mapping[str, Any]) -> list[str]:
    """Which parts of the baseline timing rule one `klt sta` corner fails;
    ``[]`` when its timing counts as closed (issue #1959).

    Two conditions, in order:

    1. ``timing_status == "constrained"`` -- every slack value in this scope
       is a real measurement, not OpenSTA's unconstrained-design sentinel
       (``1e+39``, ``docs/cli/sta.md``: "Require ``timing_status ==
       'constrained'`` before reading any slack number"). The sentinel is a
       *positive* number, so skipping this check would report "timing
       closed" for a design that was never timed at all. A corner that fails
       it is ``["timing_status"]`` alone: its slacks are not read.
    2. ``"setup"``: ``worst_slack_ns`` is not a real number ``>= 0`` (a corner
       with no reported setup slack proves nothing). ``"hold"``:
       ``worst_hold_slack_ns`` is neither ``None`` (no hold path to measure --
       e.g. a purely combinational design, per ``docs/cli/sta.md``) nor a real
       number ``>= 0``. The entry-level opt-in ``require_measured_hold_slack``
       (#9742) refuses that ``None`` case.
    """
    if fields.get("timing_status") != "constrained":
        return ["timing_status"]

    failed = []
    setup = fields.get("worst_slack_ns")
    if not is_number(setup) or setup < 0:
        failed.append("setup")

    hold = fields.get("worst_hold_slack_ns")
    if hold is not None and not (is_number(hold) and hold >= 0):
        failed.append("hold")
    return failed


def sta_timing_failures(envelope: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Corners of a `klt sta` envelope that fail the baseline timing rule, in
    envelope order, each with the values that rule compares and the parts it
    failed (:func:`sta_corner_failed_checks`, issue #10448).

    A ``corners[]`` entry that is not an object fails the rule, so it is listed
    as a corner reporting nothing. A flat envelope's unnamed corner is marked
    ``single_corner``, as in :func:`sta_hold_slack_shortfalls`.
    """
    corners = envelope.get("corners")
    flat = not isinstance(corners, list)
    scopes = corners if isinstance(corners, list) else [envelope]
    failures = []
    for scope in scopes:
        fields = scope if isinstance(scope, Mapping) else {}
        failed = sta_corner_failed_checks(fields)
        if not failed:
            continue
        corner = fields.get("corner")
        entry = {
            "corner": corner,
            "timing_status": fields.get("timing_status"),
            "worst_slack_ns": fields.get("worst_slack_ns"),
            "worst_hold_slack_ns": fields.get("worst_hold_slack_ns"),
            "failed": failed,
        }
        if flat and not (isinstance(corner, str) and corner):
            entry["single_corner"] = True
        failures.append(entry)
    return failures


def sta_timing_failed_detail(
    check_kind: str, reason: str, envelope: Mapping[str, Any]
) -> dict[str, Any]:
    """``{"sta_timing_failed": [...]}`` for a `sta` citation refused as
    ``check_failed`` with a corner that fails the baseline rule; ``{}`` for
    another kind or reason, or when no corner does (a non-``ok`` ``status``
    over clean corners, an empty ``corners`` list)."""
    if check_kind != "sta" or reason != _REASON_CHECK_FAILED:
        return {}
    failures = sta_timing_failures(envelope)
    return {"sta_timing_failed": failures} if failures else {}


def sta_timing_failed_row_detail(
    reason: str, labels: list[str], details: list[Mapping[str, Any]]
) -> dict[str, Any]:
    """The ``sta_timing_failed`` of a list-graded ``check_failed`` row: every
    failed member's listing, in member order, since the row's ``detail`` is
    otherwise the first failed member's alone. ``labels`` and ``details``
    describe the failed members (``detail.failed_citations``); with more than
    one, each entry names its ``citation``."""
    if reason != _REASON_CHECK_FAILED:
        return {}
    failures = [
        {**entry, "citation": label} if len(labels) > 1 else entry
        for label, detail in zip(labels, details, strict=True)
        for entry in detail.get("sta_timing_failed", [])
    ]
    return {"sta_timing_failed": failures} if failures else {}


def drop_unrecorded_sta_timing_failed(
    committed: Mapping[str, Any], fresh: dict[str, Any]
) -> dict[str, Any]:
    """``fresh`` without each ``items[].detail.sta_timing_failed`` whose
    matching ``committed`` row carries none, so a tier report rendered before
    the key existed still reads ``match`` under ``--check`` (issue #10448). A
    committed listing is compared like any other field.

    Rows are matched by position, as the diff matches them; a fleet report has
    no ``items`` and is returned unchanged.
    """
    rows, old_rows = fresh.get("items"), committed.get("items")
    if not isinstance(rows, list) or not isinstance(old_rows, list):
        return fresh
    kept = list(rows)
    for index, (row, old) in enumerate(zip(rows, old_rows, strict=False)):
        detail = row.get("detail") or {}
        if "sta_timing_failed" not in detail:
            continue
        old_detail = old.get("detail") if isinstance(old, Mapping) else None
        if isinstance(old_detail, Mapping) and "sta_timing_failed" in old_detail:
            continue
        rest = {k: v for k, v in detail.items() if k != "sta_timing_failed"}
        kept[index] = {**row, "detail": rest}
    return {**fresh, "items": kept}


def sta_hold_slack_detail(
    check_kind: str, spec: Mapping[str, Any], envelope: Mapping[str, Any]
) -> dict[str, Any]:
    """``{"sta_hold_slack_unmeasured": [...]}`` for a cited `sta` envelope with
    an unmeasured corner when the entry opted in; ``{}`` when off, another
    kind, or every corner reports a number.

    Both of an `sta` citation's failure routes read this: the opt-in's own
    refusal (:func:`sta_hold_slack_refusal`) and the baseline rule's
    (:func:`sta_failure_detail`), so a malformed value that already fails that
    rule still names its corner.
    """
    if check_kind != "sta" or spec.get("require_measured_hold_slack") is not True:
        return {}
    shortfalls = sta_hold_slack_shortfalls(envelope)
    return {"sta_hold_slack_unmeasured": shortfalls} if shortfalls else {}


def sta_hold_slack_refusal(
    check_kind: str, spec: Mapping[str, Any], envelope: Mapping[str, Any]
) -> tuple[str, str, None, dict[str, Any]] | None:
    """The ``unmet`` grade for a cited `sta` envelope with an unmeasured hold
    slack when the entry opted in; ``None`` when off, not ``sta``, or every
    graded corner reports a number."""
    detail = sta_hold_slack_detail(check_kind, spec, envelope)
    if not detail:
        return None
    return "unmet", _REASON_CHECK_FAILED, None, detail


def sta_failure_detail(
    check_kind: str, spec: Mapping[str, Any], envelope: Mapping[str, Any]
) -> dict[str, Any]:
    """The `sta` fragments of a *non-passing* citation's failure ``detail``:
    the envelope's own non-``ok`` ``status`` (:func:`sta_status_detail`) and,
    under the opt-in, its unmeasured hold slack (:func:`sta_hold_slack_detail`).
    ``{}`` for every other kind."""
    return {
        **sta_status_detail(check_kind, envelope),
        **sta_hold_slack_detail(check_kind, spec, envelope),
    }


def sta_opt_in_refusal(
    check_kind: str, spec: dict[str, Any], envelope: dict[str, Any]
) -> tuple[str, str, None, dict[str, Any]] | None:
    """The first ``unmet`` grade among the `sta` opt-in requirements an
    evidence entry set: annotation, constraints, routed geometry, then
    measured hold slack."""
    return (
        sta_annotation_refusal(check_kind, spec, envelope)
        or sta_constraint_refusal(check_kind, spec, envelope)
        or sta_geometry_refusal(check_kind, spec, envelope)
        or sta_hold_slack_refusal(check_kind, spec, envelope)
    )

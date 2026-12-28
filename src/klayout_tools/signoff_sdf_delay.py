"""The SDF-annotation metadata of a `functional-verification` envelope, and
the opt-in item-7 requirement ``require_sdf_delay_complete`` (issue #9512).

Item 7 grants SDF-annotation credit on the literal
``environment.sdf.annotated: true`` alone (:func:`_is_sdf_annotated`), so by
default a run whose ``environment.sdf.dropped`` map names a class that omits
SDF module-path delay -- ``iopath_cond_expression``,
``iopath_cond_unsupported``, ``iopath_ifnone_edge_modpath``,
``iopath_bus_bit_modpath``, ``iopath_empty_delay`` -- grades exactly like one
whose ``dropped`` is ``{}``
or only the zero-delay classes. ``docs/cli/functional-verification.md``
sorts the classes for a reader; a consumer whose rule is "a citable pass may
rest only on the zero-delay classes" had no way to make `klt signoff` hold
it.

``require_sdf_delay_complete`` (opt-in):

An evidence entry citing a `klt functional-verification` envelope may set
``"require_sdf_delay_complete": true``; the citation then grades
``unmet``/``check_failed`` unless every key of ``dropped`` is in
:data:`SDF_ZERO_DELAY_DROPPED_CLASSES`, with ``detail.sdf_delay_dropped``
naming each offending class and its own ``count``. The check is an
allow-list, not a deny-list, so a dropped class this build has never heard
of fails closed. A ``dropped`` that is missing or not an object refuses too
(``detail.sdf_dropped_malformed`` says what was read). Off by default, so
existing citations grade unchanged -- the same additive shape as
``require_annotation_complete`` (#3258) and its sibling `sta` opt-ins.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._jsonnum import is_int

#: The evidence-entry key of the opt-in: a real ``bool`` when present. A
#: non-boolean value makes the entry malformed (``invalid_evidence``) rather
#: than silently reading as off -- an opt-in requirement must never fail open.
SDF_DELAY_COMPLETE_OPTION = "require_sdf_delay_complete"

#: The ``environment.sdf.dropped`` classes that cannot change a simulated
#: delay, so an opted-in citation tolerates exactly these: the simulator
#: implements no SDF ``TIMINGCHECK`` at all (``timingcheck``), and each
#: ``zero_delay_*_interconnect`` class counts entries removed only because
#: every min:typ:max value was zero. Every other class fails
#: :func:`sdf_delay_refusal` -- today the five ``iopath_*`` classes that omit
#: module-path delay and the requested ``iopath_interconnect_only`` mode
#: (``options.sdf.entries: "interconnect"`` sets aside every ``IOPATH``) --
#: and so does any class the producer adds later. The names are spelled out
#: rather than imported from the producer (no import edge, and the docs list
#: them the same way); a producer that renames a zero-delay class is refused
#: here, which is the safe direction for an allow-list.
SDF_ZERO_DELAY_DROPPED_CLASSES: frozenset[str] = frozenset(
    {
        "timingcheck",
        "zero_delay_alias_port_interconnect",
        "zero_delay_physical_only_interconnect",
        "zero_delay_bus_port_source_interconnect",
        "zero_delay_internal_bus_net_interconnect",
    }
)

#: Sentinels distinguishing "no such member on the object chain" from a
#: member that is literally ``null``, and a ``problem`` text per shape.
_MISSING = object()
_MISSING_PROBLEM = "environment.sdf.dropped is missing"
_NOT_OBJECT_PROBLEM = "environment.sdf.dropped is not an object"


def _sdf_metadata(envelope: dict[str, Any]) -> dict[str, Any]:
    """Read optional SDF metadata without trusting its container types."""
    environment = envelope.get("environment")
    if not isinstance(environment, dict):
        return {}
    sdf = environment.get("sdf")
    return sdf if isinstance(sdf, dict) else {}


def _is_sdf_annotated(envelope: dict[str, Any]) -> bool:
    """Whether a `klt functional-verification` envelope reports a run with
    back-annotated SDF timing (issue #1959).

    ``environment.sdf`` is ``null`` on an ordinary (zero-delay) run and an
    object carrying ``annotated: true`` on an annotated one -- per
    ``docs/cli/functional-verification.md``, "an annotated run is
    identifiable from the JSON alone", which is exactly the property item 7
    needs to tell a post-route gate-level re-simulation from the pre-layout
    regression its own checklist text excludes. Only literal JSON ``true``
    qualifies; missing or malformed optional metadata gives no annotation
    credit (issue #2131)."""
    return _sdf_metadata(envelope).get("annotated") is True


def _is_post_layout_evidence(kind: str, envelope: dict[str, Any]) -> bool:
    """Whether a passing, accepted-kind citation actually proves a
    **post-layout** run, for the items that require one
    (``signoff._ITEMS_REQUIRING_POST_LAYOUT_EVIDENCE``, issue #1959).

    - ``"functional-verification"``: only when the regression ran with
      back-annotated SDF timing (:func:`_is_sdf_annotated`) -- an
      unannotated run is the pre-layout zero-delay simulation item 7
      excludes. Whether the annotation *dropped* SDF delay is graded only by
      the entry-level ``require_sdf_delay_complete`` opt-in (issue #9512).
    - Every other kind: ``True``. ``"pex"`` re-simulates an extracted
      netlist by construction, so a passing `klt pex` report is post-layout
      evidence definitionally; kinds an item does not accept at all never
      reach this check (see :func:`_grade_evidence`), so they are not this
      function's problem to reject.
    """
    if kind == "functional-verification":
        return _is_sdf_annotated(envelope)
    return True


def _dropped(envelope: Mapping[str, Any]) -> Any:
    """``environment.sdf.dropped``, or :data:`_MISSING` when no such member
    exists on the ``environment`` -> ``sdf`` object chain."""
    environment = envelope.get("environment")
    if not isinstance(environment, Mapping):
        return _MISSING
    sdf = environment.get("sdf")
    if not isinstance(sdf, Mapping) or "dropped" not in sdf:
        return _MISSING
    return sdf["dropped"]


def _class_count(entry: Any) -> int | None:
    """A dropped class's own ``count``; ``None`` when absent or not a JSON
    integer -- never coerced to ``0``."""
    if not isinstance(entry, Mapping):
        return None
    count = entry.get("count")
    return count if is_int(count) else None


def sdf_dropped_offenders(dropped: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``{class, count}`` for every class outside
    :data:`SDF_ZERO_DELAY_DROPPED_CLASSES`, sorted by class name."""
    return [
        {"class": klass, "count": _class_count(dropped[klass])}
        for klass in sorted(dropped)
        if klass not in SDF_ZERO_DELAY_DROPPED_CLASSES
    ]


def _refusal(detail: dict[str, Any]) -> tuple[str, str, None, dict[str, Any]]:
    return ("unmet", "check_failed", None, detail)


def _malformed(dropped: Any, problem: str) -> dict[str, Any]:
    return {
        "sdf_delay_dropped": [],
        "sdf_dropped_malformed": {"dropped": dropped, "problem": problem},
    }


def sdf_delay_refusal(
    check_kind: str, spec: Mapping[str, Any], envelope: Mapping[str, Any]
) -> tuple[str, str, None, dict[str, Any]] | None:
    """The ``unmet`` grade for a cited `functional-verification` envelope
    whose ``environment.sdf.dropped`` names a class outside the zero-delay
    allow-list when the entry opted in; ``None`` when off, another kind, or
    complete.

    ``count`` is the class's own, ``None`` when absent or not an integer. A
    ``dropped`` that is missing or not an object refuses with an empty
    ``sdf_delay_dropped`` and ``sdf_dropped_malformed`` naming what was read
    (``null`` for an absent member). The caller orders this after its
    post-layout gate, so an unannotated run still renders
    ``not_post_layout`` on item 7 rather than this.
    """
    if check_kind != "functional-verification":
        return None
    if spec.get(SDF_DELAY_COMPLETE_OPTION) is not True:
        return None
    dropped = _dropped(envelope)
    if dropped is _MISSING:
        return _refusal(_malformed(None, _MISSING_PROBLEM))
    if not isinstance(dropped, Mapping):
        return _refusal(_malformed(dropped, _NOT_OBJECT_PROBLEM))
    offenders = sdf_dropped_offenders(dropped)
    if not offenders:
        return None
    return _refusal({"sdf_delay_dropped": offenders})

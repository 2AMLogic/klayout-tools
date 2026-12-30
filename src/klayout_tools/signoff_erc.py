"""How ``klt signoff`` reads a ``klt erc`` envelope's own verdict.

Split out of :mod:`klayout_tools.signoff` (issue #12120) so that the one
predicate every grading path shares -- envelope aggregation, numbered-citation
grading and T1 item 11 -- has a single home.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .coverage import REASON_ANTENNA_ONLY, coverage_state
from .signoff_unmet_reasons import _REASON_CHECK_FAILED, _REASON_PARTIAL_COVERAGE


def _erc_antenna_only(envelope: Mapping[str, Any]) -> bool:
    """Whether ``envelope`` is a ``klt erc --antenna-only`` report (issue
    #12120). No connectivity rule ran, so it is not an ``erc`` pass whatever
    its antenna ``status`` says.

    Either piece of evidence is enough: a top-level echo that is present and
    not literal ``false``, or an ``erc_coverage.skipped[]`` record naming this
    mode. The second holds even when the echo is missing or contradicts it."""
    if envelope.get("antenna_only", False) is not False:
        return True
    block = envelope.get("erc_coverage")
    skipped = block.get("skipped") if isinstance(block, dict) else None
    return isinstance(skipped, list) and any(
        isinstance(record, dict) and record.get("reason") == REASON_ANTENNA_ONLY
        for record in skipped
    )


def _erc_antenna_only_detail(kind: str, envelope: Mapping[str, Any]) -> dict[str, Any]:
    """The disclosure carried beside a refusal of such a report -- ``{}`` for
    every other envelope."""
    if kind == "erc" and _erc_antenna_only(envelope):
        return {"erc_antenna_only": True}
    return {}


def _erc_envelope_refusal(
    envelope: dict[str, Any],
) -> tuple[str, dict[str, Any]] | None:
    """Why T1 item 11 refuses a cited ERC part on the envelope alone, before
    reading the spec it names -- ``(reason, detail)``, or ``None``. A failing
    ``critical: true`` metric (issue #2094) outranks the antenna-only refusal."""
    from .signoff import _critical_metric_detail

    metric_detail = _critical_metric_detail(envelope)
    if metric_detail:
        return _REASON_CHECK_FAILED, metric_detail
    detail = _erc_antenna_only_detail("erc", envelope)
    return (_REASON_PARTIAL_COVERAGE, detail) if detail else None


def _erc_connectivity_state(envelope: dict[str, Any]) -> str | None:
    """The `klt erc` connectivity scope's own rollup row (issue #2179), or
    ``None`` when this envelope states no connectivity verdict at all.

    ``None`` for every envelope written before #2179 -- and for any that
    carries ``erc_status`` without the ``erc_coverage`` block backing it,
    or whose block is malformed/zero/unknown. That is the same "absence of
    the field is absence of evidence" rule
    :mod:`klayout_tools.coverage` applies everywhere else: an old `klt erc`
    report must keep grading byte-identically, so a *missing* connectivity
    scope can never be the thing that turns a refusal into a pass.

    The block is read through :func:`~klayout_tools.coverage.coverage_state`
    exactly as a top-level ``coverage`` block is, by handing it over as one
    -- so the second scope is validated by the same code as the first, and
    an unreadable one degrades to ``None`` rather than to a guess.
    """
    block = envelope.get("erc_coverage")
    if not isinstance(block, dict):
        return None
    state = coverage_state({"coverage": block})
    return state if state not in ("legacy", "malformed", "zero", "unknown") else None


def _erc_passed(envelope: dict[str, Any]) -> bool:
    """:func:`~klayout_tools.signoff._check_passed`'s ``"erc"`` branch (issue
    #2025/#2179).

    ``status == "clean"`` is the verdict this kind has always been graded
    on: it means both of the envelope's independent violation signals came
    back clean *and* at least one antenna level was actually graded. The one
    exception is a ``--antenna-only`` report (issue #12120), where the
    connectivity signal was never computed: it never passes.

    The second clause exists because that verdict is **structurally
    unreachable** on a PDK whose antenna-ratio limits `klt erc` does not
    carry -- every PDK but sky130 today, and every run that omits ``--pdk``
    (``docs/cli/erc.md``, "Sky130 antenna-ratio limits"). There, *every*
    level comes back ``"unchecked"`` for *every* layout, so the common
    rollup rule correctly refuses to call the antenna question a pass and
    ``status`` is ``"not_checked"`` no matter what the design does. Grading
    that as a plain failure would mean the connectivity rules
    (``erc.unconnected_net``/``erc.supply_short``/
    ``erc.multiply_driven_net``/``erc.floating_gate``/``erc.missing_tie``)
    -- which need no PDK at all, and are the only thing `klt erc` can
    report on such a PDK -- could never back a citation, however clean.

    So a ``"not_checked"`` envelope passes on its *connectivity* roll-up
    alone, and only when that roll-up is a real, positively-stated one:
    ``erc_status == "clean"`` **and** an ``erc_coverage`` block that reached
    a verdict of its own (:func:`_erc_connectivity_state`). What this is
    deliberately not: a way for an antenna *violation* to pass (that is
    ``status == "violations"``, which matches neither clause), and not a
    way for a pre-#2179 envelope to start passing (it states no
    connectivity verdict, so the second clause cannot fire).
    """
    if _erc_antenna_only(envelope):
        return False
    status = envelope.get("status")
    if status == "clean":
        return True
    if status != "not_checked":
        return False
    return (
        envelope.get("erc_status") == "clean"
        and _erc_connectivity_state(envelope) is not None
    )

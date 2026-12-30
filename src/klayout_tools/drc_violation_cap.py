"""The curated engine's finished violation list: roll-up, then cap.

Two pure steps :func:`klayout_tools.drc.run_drc` applies to the sorted,
post-waiver ``violations`` list once every count has been taken over it:

* :func:`source_cell_rollup` -- the per-``source_cell`` x rule roll-up
  (issue #4520), which must see the full list.
* :func:`cap_report_violations` -- ``--max-violations`` (issue #8215) or
  ``--max-violations-per-rule`` (issue #12294), which then decides what is
  *serialized*: the klayout engine's #4464 contract, extended to the curated
  engine.

:func:`cap_violations` is the selection both engines share, and
:func:`check_caps` the input check for the two options.

Split out of :mod:`klayout_tools.drc` to keep that module under its per-file
size ceiling, the same as :mod:`klayout_tools.drc_rerun_replay`.
"""

from __future__ import annotations

from collections import Counter
from typing import Any


def source_cell_rollup(
    violations: list[dict[str, Any]], waived: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Per-``source_cell`` x rule counts (issue #4520), sorted by cell (the
    unattributed ``None`` cell last) then rule. ``waived`` entries are counted
    in a separate ``waived_count`` so a policy decision on waiving a third-party
    macro can be made from the report alone."""
    counts: dict[tuple[str | None, str], list[int]] = {}
    for index, group in enumerate((violations, waived or [])):
        for entry in group:
            slot = counts.setdefault((entry.get("source_cell"), entry["rule"]), [0, 0])
            slot[index] += 1
    ordered = sorted(
        counts.items(), key=lambda kv: (kv[0][0] is None, kv[0][0] or "", kv[0][1])
    )
    return [
        {"source_cell": cell, "rule": rule, "count": kept, "waived_count": waived_n}
        for (cell, rule), (kept, waived_n) in ordered
    ]


def check_caps(
    max_violations: int | None,
    max_violations_per_rule: int | None,
    error_cls: type[Exception],
) -> None:
    """Refuse a negative cap, or both caps at once, as ``error_cls``. Called
    before any layout or deck work."""
    for flag, value in (
        ("--max-violations", max_violations),
        ("--max-violations-per-rule", max_violations_per_rule),
    ):
        if value is not None and value < 0:
            raise error_cls(f"{flag} must be >= 0 (got {value})")
    if max_violations is not None and max_violations_per_rule is not None:
        raise error_cls(
            "--max-violations and --max-violations-per-rule cannot be combined "
            "-- pass one violation cap"
        )


def _first_per_rule(
    violations: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    """The first ``limit`` entries of each ``rule``, in the list's own order."""
    seen: Counter[str] = Counter()
    kept = []
    for entry in violations:
        if seen[entry["rule"]] < limit:
            seen[entry["rule"]] += 1
            kept.append(entry)
    return kept


def cap_violations(
    violations: list[dict[str, Any]],
    max_violations: int | None,
    max_violations_per_rule: int | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The entries of a sorted ``violations`` list to serialize, and the
    report fields that describe what was left out.

    ``max_violations`` keeps the first N entries overall;
    ``max_violations_per_rule`` (issue #12294) keeps the first N of each rule,
    so a rule that sorts early cannot use up another rule's locations. The
    caller has already refused both at once (:func:`check_caps`).

    The fields are ``{}`` when nothing was omitted, else
    ``violations_truncated: True`` and ``violations_serialized`` (the length
    of the returned list), plus ``max_violations_per_rule`` for a per-rule
    cap: that list's length does not determine N, which ``--check --rerun``
    needs to replay the run.
    """
    if max_violations_per_rule is not None:
        kept = _first_per_rule(violations, max_violations_per_rule)
    else:
        kept = violations[:max_violations]  # `[:None]` keeps everything
    if len(kept) == len(violations):
        return violations, {}
    fields: dict[str, Any] = {
        "violations_truncated": True,
        "violations_serialized": len(kept),
    }
    if max_violations_per_rule is not None:
        fields["max_violations_per_rule"] = max_violations_per_rule
    return kept, fields


def cap_report_violations(
    report: dict[str, Any],
    max_violations: int | None,
    max_violations_per_rule: int | None = None,
) -> dict[str, Any]:
    """Apply a violation cap (issues #8215, #12294) to a finished curated report.

    ``report`` is :func:`klayout_tools.drc.run_drc`'s own, in which every
    count -- ``violation_count``, ``rule_counts``, ``metrics.drc__error__count``,
    the ``status``/exit code derived from it, ``coverage``, ``source_cell_rollup``
    and ``waived``/``waived_*`` -- was already taken over the full post-waiver
    list, so this only decides what is *serialized*: cap what is serialized,
    never what is counted, the contract the klayout engine has had since #4464.
    A waived marker has left ``violations`` by then, so it takes no part of
    either cap.

    Returns ``report`` itself, untouched, when the cap omits nothing --
    byte-identical to a run without the flag, and no cap fields. Otherwise
    ``violations`` holds :func:`cap_violations`' selection (the report's own
    sort order; ``0`` is summary-only) and its fields slide in directly ahead
    of ``violations``. Every other key keeps its position and value, so the
    curated key order (``violations`` before ``coverage``) is unchanged.

    The ``--negative-control`` run is never capped: :func:`run_drc` grades it
    on its full list and never passes the cap down. ``waived`` is not capped.
    A negative cap is refused by :func:`check_caps`, not here.
    """
    kept, fields = cap_violations(
        report["violations"], max_violations, max_violations_per_rule
    )
    if not fields:
        return report
    capped: dict[str, Any] = {}
    for key, value in report.items():
        if key == "violations":
            capped.update(fields)
            value = kept
        capped[key] = value
    return capped

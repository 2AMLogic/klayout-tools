"""The curated engine's finished violation list: roll-up, then cap.

Two pure steps :func:`klayout_tools.drc.run_drc` applies to the sorted,
post-waiver ``violations`` list once every count has been taken over it:

* :func:`source_cell_rollup` -- the per-``source_cell`` x rule roll-up
  (issue #4520), which must see the full list.
* :func:`cap_report_violations` -- ``--max-violations`` (issue #8215), which
  then decides what is *serialized*: the klayout engine's #4464 contract,
  extended to the curated engine.

Split out of :mod:`klayout_tools.drc` to keep that module under its per-file
size ceiling, the same as :mod:`klayout_tools.drc_rerun_replay`.
"""

from __future__ import annotations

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


def cap_report_violations(
    report: dict[str, Any], max_violations: int | None
) -> dict[str, Any]:
    """Apply ``--max-violations`` (issue #8215) to a finished curated report.

    ``report`` is :func:`klayout_tools.drc.run_drc`'s own, in which every
    count -- ``violation_count``, ``rule_counts``, ``metrics.drc__error__count``,
    the ``status``/exit code derived from it, ``coverage``, ``source_cell_rollup``
    and ``waived``/``waived_*`` -- was already taken over the full post-waiver
    list, so this only decides what is *serialized*: cap what is serialized,
    never what is counted, the contract the klayout engine has had since #4464.

    Returns ``report`` itself, untouched, when ``max_violations`` is ``None``
    or not below ``len(report["violations"])`` -- byte-identical to a run
    without the flag, and no cap fields. Otherwise ``violations`` keeps only
    its first ``max_violations`` entries (the report's own sort order; ``0``
    is summary-only) and the two flags the klayout engine already emits slide
    in directly ahead of ``violations``: ``violations_truncated: True`` and
    ``violations_serialized``. Every other key keeps its position and value,
    so the curated key order (``violations`` before ``coverage``) is unchanged.

    The ``--negative-control`` run is never capped: :func:`run_drc` grades it
    on its full list and never passes the cap down. ``waived`` is not capped.
    A negative ``max_violations`` is refused by the CLI (``drc_cmd``), not here.
    """
    violations = report["violations"]
    if max_violations is None or len(violations) <= max_violations:
        return report
    capped: dict[str, Any] = {}
    for key, value in report.items():
        if key == "violations":
            capped["violations_truncated"] = True
            capped["violations_serialized"] = max_violations
            value = violations[:max_violations]
        capped[key] = value
    return capped

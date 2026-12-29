"""Bound-check evidence for a cross-corner ``derive`` measurement (issue #7184).

``klt sim`` grades a ``measurements[].derive`` entry once per *group* of
corners, so its report's checked-work record carries one
``derived_limit:[name, group_id, key]`` identity per group and bound -- never
the per-corner ``limit`` identities the failed-envelope row credit of issue
#6027 looks for (:func:`klayout_tools.signoff_derived_rows._bounds_checked`).
:func:`derived_bounds_checked` is that check's ``derive`` counterpart,
:func:`grouped_limits_checked` its counterpart for a summarised block whose
per-corner checks were folded into sample groups (issue #11820), and
:func:`limit_work_names` reads the measurement names back out of every kind
of bound-check work id. They live in their own module to keep
``signoff_derived_rows`` under the per-file size ratchet.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from .coverage import work_id

#: ``(name index, accepted part counts)`` per bound-check domain -- the shapes
#: :func:`~.coverage.work_id` gives `klt sim`'s per-corner checks
#: (``limit:[corner_index, corner_id, name, key]``), its per-group ``derive``
#: checks (``derived_limit:[name, group_id, key]``, issue #7184) and the
#: summarised block's skip records (issue #11820:
#: ``limit_group:[name, key, reason]``). A *checked* sample group,
#: ``limit_group:[name, key]``, is not read back here --
#: :func:`grouped_limits_checked` matches it exactly.
_BOUND_ID_SHAPES = {
    "limit": (2, {4}),
    "derived_limit": (0, {3}),
    "limit_group": (0, {3}),
}


def limit_work_names(ids: Iterable[Any]) -> set[str]:
    """Measurement names behind the bound-check work ids in ``ids``."""
    names: set[str] = set()
    for raw in ids:
        if not isinstance(raw, str):
            continue
        domain, sep, payload = raw.partition(":")
        shape = _BOUND_ID_SHAPES.get(domain) if sep else None
        if shape is None:
            continue
        try:
            parts = json.loads(payload)
        except ValueError:
            continue
        index, widths = shape
        if (
            isinstance(parts, list)
            and len(parts) in widths
            and isinstance(parts[index], str)
        ):
            names.add(parts[index])
    return names


def derived_bounds_checked(
    measurement: dict[str, Any],
    record: tuple[set[str], set[str]] | None,
    keys: list[str],
) -> bool:
    """Whether every declared bound in ``keys`` was checked at every group of
    the ``derive`` rollup entry ``measurement``.

    ``record`` is ``(checked work ids, measurement names with a skipped
    bound)``; ``None`` is a counter-only report, taken at its word exactly as
    the per-corner check does. An entry without a non-empty ``groups`` list is
    no evidence either way, and a malformed group fails the check rather than
    raising."""
    groups = measurement["derive"].get("groups")
    if not isinstance(groups, list) or not groups:
        return False
    if record is None:
        return True
    checked, skipped = record
    if measurement["name"] in skipped:
        return False
    return all(
        isinstance(group, dict)
        and isinstance(group.get("group_id"), str)
        and all(
            work_id("derived_limit", measurement["name"], group["group_id"], key)
            in checked
            for key in keys
        )
        for group in groups
    )


def grouped_limits_checked(
    name: str, keys: list[str], checked: set[str], corners: list[Any]
) -> bool:
    """Whether a summarised block (issue #11820) shows every bound in ``keys``
    of ``name`` checked at every one of the report's ``corners``.

    A checked sample group, ``limit_group:[name, key]``, only proves that *at
    least one* sample applied the bound, and the block's skip records can be
    incomplete or belong to another run. So each reported corner must also
    carry its own graded result for ``name``. An unsummarised block never
    carries the domain, so this is ``False`` there and the per-corner check
    decides."""
    return all(work_id("limit_group", name, key) in checked for key in keys) and all(
        _graded_at(corner, name) for corner in corners
    )


def _graded_at(corner: Any, name: str) -> bool:
    """Whether ``corner`` shows ``name`` compared with its limits: a value
    graded ``pass``/``fail``, the producer's own test for a checked bound."""
    measurements = corner.get("measurements") if isinstance(corner, dict) else None
    if not isinstance(measurements, list):
        return False
    return any(
        isinstance(m, dict)
        and m.get("name") == name
        and m.get("value") is not None
        and m.get("status") in ("pass", "fail")
        for m in measurements
    )

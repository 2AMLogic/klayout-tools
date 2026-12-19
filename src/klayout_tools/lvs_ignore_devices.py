"""``request.layout.ignore_devices_in_cells`` for ``klt lvs`` (issue #9874).

Drop devices extracted inside pattern-matched layout cells (e.g. decap fill
cells) while preserving those cells' wiring, rails, and wells. Split out of
``lvs.py`` so the per-file size ratchet holds; imports nothing from ``lvs``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .lvs_abstract_cells import layout_str_list
from .lvs_base import LvsError
from .lvs_mismatch import _mismatch

#: Issue #9874: ``layout.ignore_devices_in_cells`` dropped extracted devices
#: inside pattern-matched cells while keeping their wiring. Always a warning;
#: names the matched cells and dropped device counts so an over-broad pattern
#: is visible.
CATEGORY_DEVICE_IGNORED_IN_CELLS = "device.ignored_in_cells"


def parse_ignore_devices_in_cells(layout_spec: dict[str, Any]) -> tuple[str, ...]:
    """Parse and validate ``request.layout.ignore_devices_in_cells``.

    Accepts a single non-empty glob string or a list of non-empty glob strings;
    absent, ``null``, or ``[]`` returns ``()``. Inline-extraction only: a
    non-empty value on the pre-extracted ``layout.netlist`` shape is rejected.
    """
    patterns = layout_str_list(layout_spec, "ignore_devices_in_cells")
    if any(not pattern for pattern in patterns):
        raise LvsError(
            "request.layout.ignore_devices_in_cells entries must be non-empty "
            "cell-name glob strings"
        )
    if patterns and "netlist" in layout_spec:
        raise LvsError(
            "request.layout.ignore_devices_in_cells applies only to inline "
            "extraction (request.layout.file + request.layout.deck): a "
            "pre-extracted request.layout.netlist has no cell hierarchy to "
            "match against -- give request.layout.file instead"
        )
    return tuple(patterns)


def ignore_devices_echo(
    patterns: Sequence[str], cells: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Top-level ``ignore_devices_in_cells`` and ``ignored_device_cells``
    report fields, or ``{}`` when the option was not set."""
    if not patterns:
        return {}
    return {
        "ignore_devices_in_cells": list(patterns),
        "ignored_device_cells": [dict(entry) for entry in cells],
    }


def ignore_devices_replay(committed: Mapping[str, Any]) -> dict[str, Any]:
    """Rebuild ``request.layout.ignore_devices_in_cells`` from a committed
    report for ``klt lvs --check --rerun``."""
    echoed = committed.get("ignore_devices_in_cells")
    if echoed is None:
        return {}
    return {"ignore_devices_in_cells": echoed}


def ignore_devices_warnings(
    patterns: Sequence[str], cells: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Return one warning disclosure when ``ignore_devices_in_cells`` dropped
    at least one device."""
    if not patterns:
        return []
    total_dropped = sum(int(entry["devices_dropped"]) for entry in cells)
    if total_dropped == 0:
        return []
    matched_with_drops = [entry for entry in cells if entry["devices_dropped"] > 0]
    summary = ", ".join(
        f"{entry['cell']}: {entry['devices_dropped']} device(s) "
        f"across {entry['instance_count']} instance(s)"
        for entry in matched_with_drops
    )
    pattern_list = ", ".join(repr(p) for p in patterns)
    return [
        _mismatch(
            CATEGORY_DEVICE_IGNORED_IN_CELLS,
            "warning",
            f"layout.ignore_devices_in_cells ({pattern_list}) dropped "
            f"{total_dropped} device(s) across {len(matched_with_drops)} "
            f"matched cell(s) ({summary}) while preserving their wiring -- a "
            "'match' verdict excludes those devices from comparison (see "
            "docs/cli/lvs.md, 'device.ignored_in_cells')",
            "layout",
            details={
                "patterns": list(patterns),
                "cells": [dict(entry) for entry in cells],
                "total_devices_dropped": total_dropped,
            },
        )
    ]

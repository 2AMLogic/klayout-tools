"""``--check --rerun`` refusal for a report that reconciled a reference
device class before the ``reference.device_bulk`` echo existed (issue #9362).

Split out of ``lvs_replay.py`` so that file stays under the per-file size
ratchet; ``lvs.py``'s ``rerun_lvs_report`` calls the guard before it
reconstructs the request.
"""

from __future__ import annotations

from typing import Any

from .lvs_base import CATEGORY_DEVICE_BULK_RECONCILED, LvsError


def _require_echoed_device_bulk(committed: dict[str, Any]) -> None:
    """Refuse to ``--rerun`` a report whose compare leaned on
    ``request.reference.device_bulk`` but that carries no echo of the map.

    Every class the option reconciles is disclosed as a
    :data:`CATEGORY_DEVICE_BULK_RECONCILED` entry and counted in
    ``category_counts`` -- a summary field, so the count survives
    ``--omit-mismatches`` blanking ``mismatches[]``. A report committed
    before issue #9362 has that count but no
    ``reference_conversion.device_bulk``, so the reconstructed request would
    silently compare *without* the reconciliation: a different compare, whose
    own outcome the rerun then reports as drift. The rerun fails here instead,
    naming the missing field. Only an object is accepted -- the one shape
    :func:`~klayout_tools.lvs_replay._reference_conversion_replay` re-asserts
    -- so a malformed echo is refused rather than dropped. A report that
    reconciled nothing never depended on the map and is untouched."""
    echoed = committed.get("reference_conversion")
    echoed_map = echoed.get("device_bulk") if isinstance(echoed, dict) else None
    counts = committed.get("category_counts")
    reconciled = isinstance(counts, dict) and counts.get(
        CATEGORY_DEVICE_BULK_RECONCILED
    )
    if reconciled and not isinstance(echoed_map, dict):
        raise LvsError(
            "cannot --rerun this report: it carries "
            f"'{CATEGORY_DEVICE_BULK_RECONCILED}' entries but no "
            "reference_conversion.device_bulk echo, so request.reference."
            "device_bulk cannot be reconstructed and the rerun would compare "
            "without the reconciliation; verify with klt lvs --check <report> "
            "(without --rerun), or re-commit the report with a current klt"
        )

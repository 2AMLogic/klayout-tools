"""The shape of one ``erc_findings[]`` entry and of its ``bbox``.

Moved verbatim out of :mod:`klayout_tools.erc`, which sits at its file-size
ratchet ceiling; ``erc`` re-imports both names, so ``klayout_tools.erc._finding``
and ``klayout_tools.erc._bbox_dict`` keep resolving for the leaf modules that
import them lazily.
"""

from __future__ import annotations

from typing import Any


def _bbox_dict(box: Any) -> dict[str, int]:
    """A violation-style ``bbox`` dict (raw database units, matching
    ``klt drc``'s own ``violations[].bbox`` convention -- see
    ``drc.py``'s ``run_drc`` docstring)."""
    return {"left": box.left, "bottom": box.bottom, "right": box.right, "top": box.top}


def _finding(
    rule: str,
    description: str,
    *,
    net: str | None = None,
    other_net: str | None = None,
    gate_id: str | None = None,
    layer: str | None = None,
    bbox: dict[str, int] | None = None,
    islands: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """One ``erc_findings[]`` entry (issue #861's finding shape, see
    :mod:`~klayout_tools.erc`'s docstring "ERC finding checks"): the 8-key
    dict shared verbatim by every rule id (``erc.floating_gate``,
    ``erc.unconnected_net``, ``erc.multiply_driven_net``,
    ``erc.supply_short``, ``erc.missing_tie``, issue #2463's
    ``erc.expected_short_missing``, and issue #2524's
    ``erc.unlabelled_conductor``) -- only which of
    ``net``/``other_net``/``gate_id``/``layer``/``bbox``/``islands`` are
    populated vs. left ``None`` varies per call site. Mirrors
    ``ring_check.py``'s own keyword-only ``_violation()`` helper for the
    equivalent ``klt drc``-shaped violation dict.

    ``islands`` (issue #2194) is populated only by the multi-island
    ``erc.unconnected_net`` call site -- the one rule whose subject is
    several distinct places in the layout rather than one -- and is
    ``None`` everywhere else, so the key set stays uniform across rules."""
    return {
        "rule": rule,
        "description": description,
        "net": net,
        "other_net": other_net,
        "gate_id": gate_id,
        "layer": layer,
        "bbox": bbox,
        "islands": islands,
    }

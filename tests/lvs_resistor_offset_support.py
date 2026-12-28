"""Hand-written SPICE fixtures for the ``res_high_po`` ``X``-card chain of
issue #9923 (``tests/test_lvs_resistor_offset_option.py`` and
``tests/test_lvs_deck_missing.py``).

Since #1157 a bulk-bearing drawn resistor is written as an ``X`` card, which
``klt lvs`` reads back as a resistor device only through ``layout.deck`` --
and that one field also switches the post-combine ``fixed_offset_ohm``
correction on (#585). The fixtures are in ``klt extract``'s own card shape, so
no extraction runs: ``r=`` per card either carries its own head term (a
default-extracted netlist) or does not (``klt extract
--defer-resistor-fixed-offset``).
"""

from __future__ import annotations

from pathlib import Path

from test_lvs import (
    _RES_HIGH_PO_FIXED_OFFSET_OHM,
    _RES_HIGH_PO_SHEET_RHO_OHM_SQ,
    _write,
    _write_request,
)

SHEET_RHO_OHM_SQ = _RES_HIGH_PO_SHEET_RHO_OHM_SQ
#: The deck's w=1um head term: ``fixed_offset_ohm + end_term_ohm_um / 1um``.
HEAD_OHM = _RES_HIGH_PO_FIXED_OFFSET_OHM
SEGMENT_L_UM = 10.0
BODY_OHM = SEGMENT_L_UM * SHEET_RHO_OHM_SQ
SEGMENTS = 3

#: What a contacted chain of ``SEGMENTS`` primitives physically carries: the
#: body plus one head term per separately contacted primitive.
CHAINED_OHM = SEGMENTS * (BODY_OHM + HEAD_OHM)
#: The deferred pairing's one-element reference: the body plus one head term.
ONE_HEAD_OHM = SEGMENTS * BODY_OHM + HEAD_OHM


def x_card_chain(segments: int, *, deferred: bool) -> str:
    """``segments`` series ``res_high_po`` ``X`` cards in ``klt extract``'s own
    shape. ``deferred`` leaves each card's ``r=`` body-only; the default adds
    one head term per card, the way a default extraction writes it."""
    r_ohm = BODY_OHM if deferred else BODY_OHM + HEAD_OHM
    nets = ["A"] + [f"m{i}" for i in range(1, segments)] + ["B"]
    cards = "".join(
        f"X${i + 1} {nets[i]} {nets[i + 1]} vsubs res_high_po "
        f"r={r_ohm:.6f} L={SEGMENT_L_UM:g}U W=1U\n"
        for i in range(segments)
    )
    return f".SUBCKT TOP A B vsubs\n{cards}.ENDS TOP\n"


def reference_card(r_ohm: float, segments: int = SEGMENTS) -> str:
    """A one-element ``res_high_po`` card stating ``r_ohm`` and the chain's
    folded geometry (so only ``r`` can discriminate the two pairings)."""
    return (
        ".SUBCKT TOP A B vsubs\n"
        f"R1 A B vsubs {r_ohm:.6f} res_high_po "
        f"L={segments * SEGMENT_L_UM:g}U W=1U\n.ENDS TOP\n"
    )


def run_fixture(
    tmp_path: Path,
    name: str,
    layout_text: str,
    reference_text: str,
    options: dict | None,
    *,
    layout_deck: str | None = "sky130",
    reference_deck: str | None = None,
) -> dict:
    """``run_lvs`` over two SPICE texts on the pre-extracted shape, each with
    the given side's deck (``None`` for none)."""
    from klayout_tools.lvs import run_lvs

    layout = {"netlist": _write(tmp_path / f"{name}_lay.spice", layout_text)}
    if layout_deck:
        layout["deck"] = layout_deck
    reference = {"netlist": _write(tmp_path / f"{name}_ref.spice", reference_text)}
    if reference_deck:
        reference["deck"] = reference_deck
    request = {"layout": layout, "reference": reference, "options": options or {}}
    return run_lvs(_write_request(tmp_path / f"{name}.json", request))


def entries(report: dict, category: str) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == category]


def fold_entries(report: dict) -> list[dict]:
    return entries(report, "device.series_fold_offset_absorbed")


def r_property(report: dict) -> dict:
    (entry,) = [
        m for m in entries(report, "device.property") if m["property"]["name"] == "r"
    ]
    return entry["property"]

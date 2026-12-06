"""sg13g2 parasitics on the shared sg13g2 inverter fixture
(`_make_sg13g2_inverter_layout` in `tests/helpers/extract_inverter_fixtures.py`):
`--parasitics` reports real RC for every curated metal level, and routing the
full seven-level stack leaves no coefficient gap.

These two sg13g2-only RC checks rode along in the former per-deck body-net
module; they keep their own home now that the derived-tap body-net tests are
parameterized across decks in `tests/test_extract_body_nets_derived_tap.py`.
"""

from __future__ import annotations

import klayout.db as kdb

from helpers.extract_inverter_fixtures import _make_sg13g2_inverter_layout
from klayout_tools.extract import run_extract
from test_extract import _write_gds


def test_sg13g2_parasitics_metal1_metal2_report_nonzero_rc(tmp_path):
    """Issue #1277 (extended to the full stack by #1281): with
    `sg13g2.PARASITICS.metals`/`metal_overlaps` curated for every declared
    metal level, `--parasitics` on a layout that actually routes Metal1/
    Metal2 no longer reports `r_count: 0, c_count: 0` (issue #1277's own
    repro) and no longer lists any metal level in
    `metals_without_coefficient` -- Metal3-TopMetal2 are now curated too
    (issue #1281), so the gap set is empty even though this fixture only
    routes Metal1/Metal2."""
    layout = _make_sg13g2_inverter_layout()
    top = layout.cell("TOP")

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    # Extend the NMOS drain ("Y") net up onto Metal2 through a Via1 cut, so
    # the net's parasitics span both curated metal levels.
    draw(19, 0, kdb.Box(1650, 250, 1950, 550))  # Via1.drawing (Metal1<->Metal2)
    draw(10, 0, kdb.Box(1600, 200, 2000, 1200))  # Metal2.drawing

    path = _write_gds(layout, tmp_path / "inv.gds")
    report = run_extract(
        path, "sg13g2", output=str(tmp_path / "inv.spice"), parasitics=True
    )

    para = report["parasitics"]
    assert para["r_count"] > 0
    assert para["c_count"] > 0
    assert para["total_resistance_ohm"] > 0.0
    assert para["total_capacitance_ff"] > 0.0

    gap_indices = {gap["metal_index"] for gap in para["metals_without_coefficient"]}
    assert 0 not in gap_indices  # Metal1 -- curated (issue #1277)
    assert 1 not in gap_indices  # Metal2 -- curated (issue #1277)
    # Metal3-TopMetal2 are now curated too (issue #1281) -- no gaps remain.
    assert gap_indices == set()


def test_sg13g2_parasitics_topmetal2_routing_reports_no_gaps(tmp_path):
    """Issue #1281: a layout routed all the way up through TopMetal2 (the
    top of `EXTRACTION_DECK.metals`' seven-level stack) no longer lists any
    metal level in `metals_without_coefficient` nor any adjacent pair in
    `overlap_pairs_without_coefficient` -- the acceptance criteria's own
    manual-verification scenario, extending `_make_sg13g2_inverter_layout()`
    up through every via/metal level."""
    layout = _make_sg13g2_inverter_layout()
    top = layout.cell("TOP")

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    # Stack the NMOS drain ("Y") net straight up from Metal1 through every
    # via/metal level to TopMetal2, so its parasitics span the full stack.
    stack = (
        (19, 0, 10, 0),  # Via1 (M1<->M2), Metal2
        (29, 0, 30, 0),  # Via2 (M2<->M3), Metal3
        (49, 0, 50, 0),  # Via3 (M3<->M4), Metal4
        (66, 0, 67, 0),  # Via4 (M4<->M5), Metal5
        (125, 0, 126, 0),  # TopVia1 (M5<->TopMetal1), TopMetal1
        (133, 0, 134, 0),  # TopVia2 (TopMetal1<->TopMetal2), TopMetal2
    )
    for via_layer, via_dt, metal_layer, metal_dt in stack:
        draw(via_layer, via_dt, kdb.Box(1650, 250, 1950, 550))
        draw(metal_layer, metal_dt, kdb.Box(1600, 200, 2000, 1200))

    path = _write_gds(layout, tmp_path / "inv.gds")
    report = run_extract(
        path, "sg13g2", output=str(tmp_path / "inv.spice"), parasitics=True
    )

    para = report["parasitics"]
    assert para["r_count"] > 0
    assert para["c_count"] > 0
    assert para["metals_without_coefficient"] == []
    assert para["overlap_pairs_without_coefficient"] == []

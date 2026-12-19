"""Coverage for SG13G2 implant-to-active rules on the #7640 and #9667 layouts."""

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.drc import run_drc


@pytest.mark.parametrize("psd_margin_nm", [None, 0, 179, 180])
def test_psd_coverage_tracks_drawn_implant(tmp_path: Path, psd_margin_nm: int | None):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    active = kdb.Box(0, 0, 1000, 1000)
    top.shapes(layout.layer(1, 0)).insert(active)
    top.shapes(layout.layer(31, 0)).insert(active.enlarged(500))
    if psd_margin_nm is not None:
        top.shapes(layout.layer(14, 0)).insert(active.enlarged(psd_margin_nm))
    path = tmp_path / "implant.gds"
    layout.write(str(path))

    report = run_drc(str(path), "sg13g2")
    assert report["status"] == "clean"
    unchecked = {
        item["rule"]
        for item in report["coverage"]["unchecked_rules"]
        if item["layer"] == "14/0"
    }
    expected = {"Cnt.g1", "Cnt.g2", "pSD.c", "pSD.c1", "pSD.d", "pSD.d1"}
    assert unchecked == (expected if psd_margin_nm is not None else set())


def _substrate_tie(psd_margin_nm: int | None) -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = 0.001
    tie = layout.create_cell("tie")
    active = kdb.Box(0, 0, 1500, 2500)
    tie.shapes(layout.layer(1, 0)).insert(active)
    if psd_margin_nm is not None:
        tie.shapes(layout.layer(14, 0)).insert(active.enlarged(psd_margin_nm))
    tie.shapes(layout.layer(8, 0)).insert(active.enlarged(50, 50))
    for y in (160, 2340):
        tie.shapes(layout.layer(6, 0)).insert(kdb.Box(670, y - 80, 830, y + 80))
    return layout


@pytest.mark.parametrize("psd_margin_nm", [None, 0, 35])
def test_cnt_g2_disclosed_on_substrate_tie(tmp_path: Path, psd_margin_nm: int | None):
    """Issue #9667: a Cont 0.08 um inside a pSD-coincident Activ clears
    `activ.enclosing.cont.1` (0.07 um) but has less pSD under it than
    `Cnt.g2`'s 0.09 um, so the tie reads clean and the rule is disclosed."""
    path = tmp_path / "tie.gds"
    _substrate_tie(psd_margin_nm).write(str(path))

    report = run_drc(str(path), "sg13g2")
    assert report["status"] == "clean"
    assert "Cnt.g2" not in report["coverage"]["rules_checked"]
    unchecked = {item["rule"]: item for item in report["coverage"]["unchecked_rules"]}
    if psd_margin_nm is None:
        assert "Cnt.g2" not in unchecked
    else:
        assert unchecked["Cnt.g2"]["layer"] == "14/0"
        assert "0.09 um" in unchecked["Cnt.g2"]["description"]


@pytest.mark.parametrize("psd_gap_nm", [None, 30, 180])
def test_cnt_g1_disclosed_on_nplus_tap_in_nwell(tmp_path: Path, psd_gap_nm: int | None):
    """Issue #9671: no transcribed rule puts pSD against a Cont on N+ Activ,
    so `Cnt.g1` (0.09 um) is disclosed whenever pSD is drawn, and only then."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    active = kdb.Box(0, 0, 1500, 1500)
    top.shapes(layout.layer(1, 0)).insert(active)
    top.shapes(layout.layer(31, 0)).insert(active.enlarged(500))
    top.shapes(layout.layer(8, 0)).insert(active.enlarged(50, 50))
    top.shapes(layout.layer(6, 0)).insert(kdb.Box(670, 670, 830, 830))
    if psd_gap_nm is not None:
        left = active.right + psd_gap_nm
        top.shapes(layout.layer(14, 0)).insert(kdb.Box(left, 0, left + 1000, 1500))
    path = tmp_path / "ntap.gds"
    layout.write(str(path))

    report = run_drc(str(path), "sg13g2")
    assert report["status"] == "clean"
    assert "Cnt.g1" not in report["coverage"]["rules_checked"]
    unchecked = {item["rule"]: item for item in report["coverage"]["unchecked_rules"]}
    if psd_gap_nm is None:
        assert "Cnt.g1" not in unchecked
    else:
        assert unchecked["Cnt.g1"]["layer"] == "14/0"
        assert "0.09 um" in unchecked["Cnt.g1"]["description"]

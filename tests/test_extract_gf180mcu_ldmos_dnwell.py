"""gf180mcu N-LDMOS and DNWELL (issue #8438): ``nfet_10v0_asym`` is derived
minus ``DNWELL`` (12/0), as the foundry runset's ``mos_derivations.lvs``
(lines 109-113) derives ``nd_ldmos``/``ns_ldmos``. MDN.14 forbids MVSD on
DNWELL, and there is no deep-well ``nfet_10v0_asym`` model.

Two separate boundaries are pinned here, matching the operator's foundry
runs on the issue:

- **Overlap** is subtracted from the device geometry: a partial overlap
  narrows or splits a finger, and a finger left without a gate adjacent to two
  distinct foundry-closed source/drain regions (a DNWELL stripe of 0.74 um or
  less across the gate) yields no device, with nothing falling through to
  ``nfet_06v0``/``nfet_03v3``. If every device under an LDMOS_XTOR shape is
  removed, the marker is reported in ``unsupported_devices[]``.
- **Spacing** under 6 um is a DRC violation (``mvsd.separation.dnwell.1``)
  only. DNWELL 5.995 um from MVSD leaves both devices extracted, as the
  foundry extractor does.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.gf180mcu_ldmos import make_ldmos_layout
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from test_extract_gf180mcu_ldmos import _pdk_root, _two_gate_shared_drain_layout

DNWELL = (12, 0)
MDN14 = "mvsd.separation.dnwell.1"
# `_two_gate_shared_drain_layout` geometry, in um (dbu 0.0005): MVSD spans
# x -0.87..0.87, the gates x -1.47..-0.27 and 0.27..1.47, the islands
# x -1.91..-0.47 (source), -0.11..0.11 (drain), 0.47..1.91 (source).
_MVSD_RIGHT_UM = 0.87


def _add_dnwell(layout: kdb.Layout, x0: float, y0: float, x1: float, y1: float):
    box = kdb.Box(*(round(v / layout.dbu) for v in (x0, y0, x1, y1)))
    layout.top_cell().shapes(layout.layer(*DNWELL)).insert(box)
    return layout


def _write(layout: kdb.Layout, tmp_path: Path, name: str) -> str:
    path = str(tmp_path / f"{name}.gds")
    layout.write(path)
    return path


def _run(layout: kdb.Layout, tmp_path: Path, name: str = "t", **kwargs) -> dict:
    path = _write(layout, tmp_path, name)
    return run_extract(
        path, "gf180mcu", output=str(tmp_path / f"{name}.spice"), **kwargs
    )


def _with_body_tie(layout: kdb.Layout) -> kdb.Layout:
    """LVPWELL over the device plus a labelled (`BIAS`) P+ tie, as in the
    operator's control: neither brings the device back."""
    top = layout.top_cell()

    def draw(layer: tuple[int, int], box: tuple[int, int, int, int]) -> None:
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*box))

    draw((204, 0), (-2000, -2000, 4500, 2500))  # LVPWELL
    draw((22, 0), (-1500, -1700, -1300, -1100))  # Comp
    draw((31, 0), (-1600, -1800, -1200, -1000))  # Pplus
    draw((33, 0), (-1480, -1650, -1320, -1150))  # Contact
    draw((34, 0), (-1550, -1600, -1250, -1200))  # Metal1
    top.shapes(layout.layer(34, 10)).insert(kdb.Text("BIAS", kdb.Trans(-1400, -1400)))
    return layout


@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize("body_tie", [False, True], ids=["bare", "lvpwell-bias"])
def test_ldnmos_covered_by_dnwell_extracts_no_device(tmp_path, mirrored, body_tie):
    layout = _add_dnwell(make_ldmos_layout("n", mirrored=mirrored), -2.5, -2.5, 5, 3)
    if body_tie:
        layout = _with_body_tie(layout)
    report = _run(
        layout, tmp_path, pdk_variant="gf180mcuA", pdk_root=_pdk_root(tmp_path)
    )
    # Zero MOS of any flavour: no `nfet_06v0`/`nfet_03v3` fall-through.
    assert report["device_counts"] == {}
    text = Path(report["netlist_path"]).read_text()
    assert not [line for line in text.splitlines() if line[:1] in ("M", "X")]
    (entry,) = report["unsupported_devices"]
    assert (entry["kind"], entry["marker"]) == ("ldmos", "226/0")
    assert any("ldmos" in w and "226/0" in w for w in report["warnings"])


@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize("dnwell", [False, True], ids=["absent", "20um-away"])
def test_ldnmos_clear_of_dnwell_still_extracts(tmp_path, mirrored, dnwell):
    layout = make_ldmos_layout("n", mirrored=mirrored)
    if dnwell:
        layout = _add_dnwell(layout, 22.5, -2.5, 30, 3)
    report = _run(layout, tmp_path)
    assert report["device_counts"] == {"nfet": 1}
    assert report["devices"][0]["nets"]["b"] == "vsubs"
    assert report["unsupported_devices"] == []


@pytest.mark.parametrize("mirrored", [False, True])
def test_ldpmos_in_dnwell_is_unchanged(tmp_path, mirrored):
    """`pfet_10v0_asym` lives in DNWELL by construction; it is not excluded."""
    report = _run(make_ldmos_layout("p", mirrored=mirrored), tmp_path)
    assert report["device_counts"] == {"pfet": 1}
    assert report["unsupported_devices"] == []


# DNWELL boxes (um) over the two-finger PCell shape, with the stock runset's
# device count for each (issue body, vendor leaf `nfet_10v0_asym`).
_PARTIAL = {
    "whole-cell": ((-4.0, -5.0, 4.0, 5.0), 0),
    "one-finger": ((-4.0, -5.0, 0.0, 5.0), 1),
    "bisects-left-gate": ((-4.0, -5.0, -0.9, 5.0), 1),
    "strip-between-gates": ((-0.05, -5.0, 0.05, 5.0), 2),
}


@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("case", sorted(_PARTIAL))
def test_partial_dnwell_overlap_matches_stock_device_count(tmp_path, case, mirror):
    box, expected = _PARTIAL[case]
    layout = _add_dnwell(_two_gate_shared_drain_layout(), *box)
    if mirror:
        layout.top_cell().transform(kdb.Trans(kdb.Trans.M90))
    report = _run(layout, tmp_path)
    assert sum(report["device_counts"].values()) == expected
    # A surviving finger keeps the foundry's `'W' => sub` body even where
    # its cut diffusion touches the DNWELL island's edge.
    assert all(d["nets"]["b"] == "vsubs" for d in report["devices"])
    kinds = [e["kind"] for e in report["unsupported_devices"]]
    assert kinds == (["ldmos"] if expected == 0 else [])


def _wide_ldmos(width_um: float, mirrored: bool) -> kdb.Layout:
    """`make_ldmos_layout("n")` stretched to channel width ``width_um`` (the
    helper draws W = 1 um): every shape reaching y >= 1 um moves up by the
    difference, so the vendor cell's 4 um channel is reproduced."""
    layout = make_ldmos_layout("n", mirrored=mirrored)
    extra = round((width_um - 1.0) / layout.dbu)
    one_um = round(1.0 / layout.dbu)
    for layer in (22, 30, 32, 55, 226, 210):
        shapes = layout.top_cell().shapes(layout.layer(layer, 0))
        for shape in list(shapes.each()):
            box = shape.box
            if box.top >= one_um:
                shapes.erase(shape)
                shapes.insert(kdb.Box(box.left, box.bottom, box.right, box.top + extra))
    return layout


# A DNWELL stripe *crossing* the gate (issue #8438, the operator's vendor-cell
# measurements): the foundry's `nsd_ldmos` closes the diffusion by +-0.37 um
# before taking extents, so a stripe of 0.74 um or less is bridged, source and
# drain become one polygon, and no device is derived. A wider stripe leaves two
# slabs (4 um channel, stripe's lower edge 1.5 um up it).
_CROSSING = {
    "0.735": (0.735, []),
    "0.740": (0.74, []),
    "0.745": (0.745, [1.5, 1.755]),
    "1.0": (1.0, [1.5, 1.5]),
}


@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("case", sorted(_CROSSING))
def test_thin_dnwell_stripe_crossing_gate_matches_stock(tmp_path, case, mirror):
    thickness, widths = _CROSSING[case]
    layout = _add_dnwell(_wide_ldmos(4.0, mirror), -2.0, 1.5, 5.0, 1.5 + thickness)
    report = _run(layout, tmp_path)
    assert sum(report["device_counts"].values()) == len(widths)
    assert sorted(d["params"]["w_um"] for d in report["devices"]) == pytest.approx(
        widths
    )
    assert all(d["nets"]["b"] == "vsubs" for d in report["devices"])
    kinds = [e["kind"] for e in report["unsupported_devices"]]
    assert kinds == ([] if widths else ["ldmos"])
    if not widths:
        assert report["unsupported_devices"][0]["marker"] == "226/0"


_BOTTOM_OVERLAPS = [(0.005, 3.995), (1.0, 3.0), (2.0, 2.0), (3.995, 0.005)]


@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize(("covered_um", "expected_w"), _BOTTOM_OVERLAPS)
def test_dnwell_over_bottom_narrows_the_finger(
    tmp_path, mirror, covered_um, expected_w
):
    layout = _add_dnwell(_wide_ldmos(4.0, mirror), -2.0, -1.0, 5.0, covered_um)
    report = _run(layout, tmp_path)
    assert sum(report["device_counts"].values()) == 1
    assert report["unsupported_devices"] == []
    assert [d["params"]["w_um"] for d in report["devices"]] == pytest.approx(
        [expected_w]
    )


# The operator's five controls (issue comment): only DNWELL's position
# changes. `None` is "absent"; a float is the MVSD-to-DNWELL gap in um.
_SPACING = {
    "absent": (None, 2, 0),
    "covering": ("cover", 0, None),
    "5.995um": (5.995, 2, 1),
    "6.000um": (6.000, 2, 0),
    "6.005um": (6.005, 2, 0),
}


def _spacing_layout(gap: float | str | None) -> kdb.Layout:
    layout = _two_gate_shared_drain_layout()
    if gap == "cover":
        return _add_dnwell(layout, -4.0, -5.0, 4.0, 5.0)
    if gap is not None:
        x0 = _MVSD_RIGHT_UM + gap
        _add_dnwell(layout, x0, -5.0, x0 + 5.0, 5.0)
    return layout


@pytest.mark.parametrize("case", list(_SPACING))
def test_spacing_violation_is_not_an_overlap(tmp_path, case):
    """A sub-6 um gap fails MDN.14 but removes no device; only overlap does.

    The curated MDN.14 rule implements the separation term only (the
    overlap term is a known gap, `gf180mcu.py`'s `mvsd.separation.dnwell.1`
    note), so the covering case's DRC count is not asserted here."""
    gap, devices, mdn14 = _SPACING[case]
    layout = _spacing_layout(gap)
    report = _run(layout, tmp_path, case)
    assert sum(report["device_counts"].values()) == devices
    if mdn14 is not None:
        drc = run_drc(
            _write(layout, tmp_path, f"{case}-drc"), "gf180mcu", rules=[MDN14]
        )
        assert drc["rule_counts"].get(MDN14, 0) == mdn14

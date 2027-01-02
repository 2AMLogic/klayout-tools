"""Connectivity of the slices a split gf180mcu DNWELL cuts from one tap or
diffusion (#12617).

A tap crossing an LVPWELL edge is one conductor per slice, as in the foundry
runset: cuts on two slices of it are joined only by metal. A source/drain
shared by channels in two wells is still one junction, divided once whatever
the shape of the gates.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.erc_substrate_fixtures import _box, _ptie, _run, _shorts, _spec
from helpers.erc_substrate_fixtures import _two_rails as _erc_two_rails
from klayout_tools.extract import run_extract
from test_extract import _write_gds
from test_extract_flavour_isolated_body import _draw
from test_extract_isolated_well_crossings import (
    _extract_and_lvs,
    _mirror,
    _separate_taps,
    _stack,
    mirrored,
)
from test_extract_isolated_wells import LVPWELL
from test_lvs_native_extraction_cross_check_gf180mcu import (
    _SKIP_NO_GF180MCU_LVS_CROSS_CHECK,
    _run_native,
)


def _remainder_pads(left=-900, pads=(0, 1), *, strapped=False, **kwargs) -> kdb.Layout:
    """:func:`_separate_taps`, each tap in ``pads`` extended into the DNWELL
    remainder under a contacted Metal1 pad that touches no other metal.
    ``strapped`` wires each pad to its tap's own landing and the landings
    together, so everything is S0."""
    layout = _separate_taps(left, **kwargs)
    top = layout.top_cell()
    for x in (0, 20000):
        _draw(top, (22, 0), kdb.Box(x - 1350, -700, x - 500, -100))
        _draw(top, (31, 0), kdb.Box(x - 1450, -800, x - 400, 0))
        _draw(top, (34, 0), kdb.Box(x - 1300, -700, x - 1000, -100))
    for index in pads:
        x = 20000 * index
        _draw(top, (33, 0), kdb.Box(x - 1270, -650, x - 1050, -150))
    if strapped:
        _draw(top, (34, 0), kdb.Box(-1300, -700, 20000 - 450, -500))
    return layout


@mirrored
@pytest.mark.parametrize("pads", [(), (0,), (0, 1)], ids=["none", "g0", "both"])
@pytest.mark.parametrize("left", [-900, -680, -600])
def test_remainder_cuts_cannot_join_the_wells_through_their_taps(
    tmp_path, left, pads, mirror
):
    """Each pad's cut ties the remainder. Neither the tap under it nor the
    well cut at its edge (-680) may carry that on into the well."""
    layout = _mirror(_remainder_pads(left, pads), mirror)
    bodies, _report, lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == {"G0": "S0", "G1": "vsubs_iso0" if mirror else "vsubs_iso1"}
    assert lvs["status"] == "mismatch"


@mirrored
@pytest.mark.parametrize("left", [-900, -680])
def test_remainder_cuts_preserve_independent_labels(tmp_path, left, mirror):
    layout = _mirror(_remainder_pads(left, labelled=True), mirror)
    bodies, _report, _lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == {"G0": "TIE0", "G1": "TIE1"}


@mirrored
@pytest.mark.parametrize("left", [-900, -680])
def test_metal_strap_still_joins_the_wells(tmp_path, left, mirror):
    layout = _mirror(_remainder_pads(left, strapped=True), mirror)
    bodies, _report, lvs = _extract_and_lvs(layout, tmp_path)
    assert bodies == {"G0": "S0", "G1": "S0"}
    assert lvs["status"] == "match"


@_SKIP_NO_GF180MCU_LVS_CROSS_CHECK
@mirrored
@pytest.mark.parametrize("strapped", [False, True], ids=["pads", "strapped"])
@pytest.mark.parametrize("left", [-900, -680])
def test_remainder_cuts_agree_with_the_native_runset(tmp_path, left, strapped, mirror):
    gds = tmp_path / "wells.gds"
    _mirror(_remainder_pads(left, strapped=strapped), mirror).write(str(gds))
    bodies = {d["nets"]["G"]: d["nets"]["B"] for d in _run_native(gds)["devices"]}
    assert bodies["G0"] == "S0"
    assert (bodies["G1"] == "S0") is strapped


_BENT = [(400, -300, 800, 950), (400, 550, 1400, 950), (1000, 550, 1400, 1500)]


@mirrored
@pytest.mark.parametrize("six_volt", [False, True], ids=["default", "dualgate"])
def test_bent_gate_shares_its_junction_once(tmp_path, mirror, six_volt):
    """G0's channel misses the centre of its own bounding box."""
    reports = []
    for name, wells in (
        ("one", [(-900, -900, 5900, 1900)]),
        ("two", [(-900, -900, 2400, 1900), (2600, -900, 5900, 1900)]),
    ):
        layout = _stack(wells, (six_volt, six_volt))
        poly = layout.top_cell().shapes(layout.layer(30, 0))
        for shape in list(poly.each()):
            if shape.bbox().left == 1000:
                poly.erase(shape)
        bent = kdb.Region([kdb.Box(*box) for box in _BENT]).merged()
        assert bent.interacting(kdb.Region(kdb.Box(899, 499, 901, 501))).is_empty()
        poly.insert(bent)
        gds = _write_gds(_mirror(layout, mirror), tmp_path / f"{name}.gds")
        reports.append(run_extract(gds, "gf180mcu", output=str(tmp_path / "x.spice")))
    one, two = (
        {d["nets"]["g"]: d["params"] for d in report["devices"]} for report in reports
    )
    assert one.keys() == two.keys() == {"G0", "G1"}
    for gate in one:
        assert two[gate] == pytest.approx(one[gate])
    area, perimeter = ("as_um2", "ps_um") if mirror else ("ad_um2", "pd_um")
    assert (two["G0"][area], two["G0"][perimeter]) == pytest.approx((1.265, 3.8))


@pytest.mark.parametrize("six_volt", [False, True], ids=["default", "dualgate"])
def test_ring_gate_shares_its_outer_junction_once(tmp_path, six_volt):
    """The centre of a ring gate is its inner diffusion."""
    params = []
    for wells in (
        [(-900, -900, 5900, 1900)],
        [(-900, -900, 2400, 1900), (2600, -900, 5900, 1900)],
    ):
        layout = _stack(wells, (six_volt, six_volt))
        poly = layout.top_cell().shapes(layout.layer(30, 0))
        for shape in list(poly.each()):
            if shape.bbox().left == 1000:
                poly.erase(shape)
        ring = kdb.Region(kdb.Box(600, 200, 1600, 800))
        poly.insert(ring - kdb.Region(kdb.Box(900, 400, 1300, 600)))
        gds = _write_gds(layout, tmp_path / "ring.gds")
        report = run_extract(gds, "gf180mcu", output=str(tmp_path / "ring.spice"))
        assert report["device_counts"] == {"nfet": 2}
        params.append(sorted(sorted(d["params"].items()) for d in report["devices"]))
    one, two = params
    for before, after in zip(one, two, strict=True):
        assert dict(after) == pytest.approx(dict(before))


@pytest.mark.parametrize("through", ["licon", None], ids=["cuts", "direct"])
@pytest.mark.parametrize("pads", [(0,), (0, 5)], ids=["one", "both"])
@pytest.mark.parametrize("left", [2.1, 2.3])
def test_erc_remainder_pads_cannot_short_two_wells(tmp_path, left, pads, through):
    """Each tap also lands on an isolated li1 pad over the remainder."""
    layout, top = _erc_two_rails()
    _box(top, layout, (12, 0), -1, -1, 21, 12)
    rails = top.shapes(layout.layer(3, 0))
    rails.clear()
    for y in (0, 5):
        _box(top, layout, LVPWELL, left, y - 0.5, 20.5, y + 1.5)
        _box(top, layout, (21, 0), 1.2, y + 0.2, 2.6, y + 0.8)
        _box(top, layout, (22, 0), 1, y, 2.8, y + 1)
        _box(top, layout, (2, 0), 2.1, y + 0.3, 2.5, y + 0.4)
        _box(top, layout, (3, 0), 2.05, y, 20, y + 1)
        name = "VSS2" if y else "VSS"
        top.shapes(layout.layer(3, 5)).insert(kdb.Text(name, 10000, y * 1000 + 500))
    for y in pads:
        _box(top, layout, (2, 0), 1.35, y + 0.3, 1.55, y + 0.4)
        _box(top, layout, (3, 0), 1.3, y, 1.6, y + 1)
    over = {"through": through} if through else {}
    ties = [_ptie("p1", "VSS", **over), _ptie("p2", "VSS2", **over)]
    report = _run(tmp_path, layout, _spec(ties))
    bodies = {b["id"]: b["ties"] for b in report["provenance"]["substrate_bodies"]}
    assert bodies["vsubs_iso0"] == ["p1"]
    assert bodies["vsubs_iso1"] == ["p2"]
    assert bodies.get("vsubs_iso2", []) == []
    assert _shorts(report) == []
    assert [f for f in report["erc_findings"] if f["rule"] == "erc.missing_tie"] == []

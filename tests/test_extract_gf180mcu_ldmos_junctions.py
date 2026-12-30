"""GF180D asymmetric junction parasitics on both sides of a shared drain."""

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.gf180mcu_ldmos import make_shared_drain_ldmos_layout
from klayout_tools._spice_number import parse
from klayout_tools._spice_text import logical_lines
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from test_lvs_native_extraction_cross_check_gf180mcu import (
    _SKIP_NO_GF180MCU_LVS_CROSS_CHECK,
    _run_native,
)

pytestmark = pytest.mark.parametrize("kind", ["n", "p"])
_SOURCE_FOR_GATE = {"GL": "SL", "GR": "SR"}


def _junctions(kind, widened, tmp_path, *, strap=None):
    layout = make_shared_drain_ldmos_layout(kind, widened=widened, strap=strap)
    path = tmp_path / "pair.gds"
    layout.write(str(path))
    ad, pd = (37.6, 41.88) if widened else (34.8, 41.74)
    return str(path), (ad, pd, 17.6, 80.88, 40.0, 0.6)


@pytest.mark.parametrize(
    ("widened", "strap"), [(False, None), (True, None), (False, "L"), (False, "R")]
)
def test_shared_ldmos_junctions(kind, widened, strap, tmp_path):
    path, expected = _junctions(kind, widened, tmp_path, strap=strap)
    (tmp_path / "gf180mcuD" / "libs.tech").mkdir(parents=True)
    report = run_extract(
        path,
        "gf180mcu",
        output=str(tmp_path / "pair.spice"),
        pdk_variant="gf180mcuD",
        pdk_root=str(tmp_path),
    )
    assert report["device_counts"] == {f"{kind}fet": 2}
    assert report["unsupported_devices"] == []
    lines = logical_lines(Path(report["netlist_path"]).read_text())
    cards = [line.split() for line in lines if line.startswith("X")]
    assert len(cards) == 2
    assert {card[2] for card in cards} == _SOURCE_FOR_GATE.keys()
    for card in cards:
        drain, gate, source, _body, model = card[1:6]
        assert (drain, source, model) == (
            "D",
            "D" if gate == f"G{strap}" else _SOURCE_FOR_GATE[gate],
            f"{kind}fet_10v0_asym",
        )
        params = dict(token.split("=") for token in card[6:])
        # SPICE lengths are in metres, areas in square metres.
        for key, target, scale in zip(
            ("AD", "PD", "AS", "PS", "W", "L"),
            expected,
            (1e-12, 1e-6, 1e-12, 1e-6, 1e-6, 1e-6),
            strict=True,
        ):
            assert parse(params[key]) == pytest.approx(target * scale, abs=0)


@_SKIP_NO_GF180MCU_LVS_CROSS_CHECK
@pytest.mark.parametrize("widened", [False, True], ids=["stock", "widened"])
def test_shared_ldmos_junctions_native(kind, widened, tmp_path):
    path, expected = _junctions(kind, widened, tmp_path)
    native = _run_native(path)
    assert native["device_count"] == 2
    assert {d["nets"]["G"] for d in native["devices"]} == _SOURCE_FOR_GATE.keys()
    for device in native["devices"]:
        assert device["class"].lower() == f"{kind}fet_10v0_asym"
        nets = device["nets"]
        # Older MOS4 runsets order S/D geometrically on the mirrored finger.
        drain, source = ("D", "S") if nets["D"] == "D" else ("S", "D")
        assert nets[drain] == "D"
        assert nets[source] == _SOURCE_FOR_GATE[nets["G"]]
        params = device["params"]
        assert tuple(
            params[k]
            for k in (f"A{drain}", f"P{drain}", f"A{source}", f"P{source}", "W", "L")
        ) == pytest.approx(expected)


def _remote_drain_layout(kind, *, strapped):
    layout = make_shared_drain_ldmos_layout(kind, strap="R")
    top = layout.top_cell()
    cuts = top.shapes(layout.layer(33, 0))
    drain_cut = next(
        cut for cut in cuts.each() if cut.bbox().center() == kdb.Point(0, 0)
    )
    drain_cut.transform(kdb.Trans(0, -22000))
    if not strapped:
        # Isolate the contacted COMP pad from the gate-side source. MOS4's
        # measurement rectangle still covers the pad, so its geometric D
        # sees the strap in both layouts.
        comp = top.shapes(layout.layer(22, 0))
        split = kdb.Region(comp) - kdb.Region(kdb.Box(1510, -400, 1910, 400))
        comp.clear()
        comp.insert(split)
        comp.insert(kdb.Box(1570, -200, 1870, 200))
    # Contact a separate COMP island on the same drain marker, beyond the
    # MOS4 junction-measurement polygon shared by the two fingers.
    marker = (210, 0) if kind == "n" else (11, 39)
    for layer, box in (
        (marker, kdb.Box(-200, -22360, 200, -19500)),
        ((32 if kind == "n" else 31, 0), kdb.Box(-210, -22350, 210, -21650)),
        ((22, 0), kdb.Box(-110, -22300, 110, -21700)),
        ((34, 0), kdb.Box(-190, -22190, 190, -19500)),
    ):
        top.shapes(layout.layer(*layer)).insert(box)
    return layout


@pytest.mark.parametrize("strapped", [True, False], ids=["strapped", "open"])
def test_remote_drain_strap_connectivity_and_lvs(kind, strapped, tmp_path):
    layout = _remote_drain_layout(kind, strapped=strapped)
    path = tmp_path / "remote.gds"
    layout.write(str(path))
    report = run_extract(str(path), "gf180mcu", output=str(tmp_path / "pair.spice"))
    nets = {d["nets"]["g"]: d["nets"] for d in report["devices"]}
    assert set(nets) == {"GL", "GR"}
    assert nets["GL"]["d"] == nets["GR"]["d"] == "D"
    assert nets["GL"]["s"] == "SL"
    assert (nets["GR"]["s"] == "D") == strapped

    body = "VSUBS" if kind == "n" else "well"
    ref = tmp_path / "ref.spice"
    ref.write_text(
        ".subckt TOP D GL GR SL\n"
        f"XL D GL SL {body} {kind}fet_10v0_asym W=40u L=0.6u\n"
        f"XR D GR D {body} {kind}fet_10v0_asym W=40u L=0.6u\n.ends\n"
    )
    request = {
        "layout": {"file": str(path), "top": "TOP", "deck": "gf180mcu"},
        "reference": {
            "netlist": str(ref),
            "top": "TOP",
            "deck": "gf180mcu",
            "form": "subckt-call",
        },
        "options": {"compare_mos_flavour": True},
    }
    result = run_lvs(json.dumps(request))
    expected_status = "match" if strapped else "mismatch"
    assert result["status"] == expected_status, result["mismatches"]


def test_mirrored_ldmos_without_source_diffusion_at_gate_is_open(kind, tmp_path):
    layout = make_shared_drain_ldmos_layout(kind, strap="R")
    top = layout.top_cell()
    # End COMP at the right gate edge. A separate marker-touching pad
    # still falls inside MOS4's closed measurement rectangle, across the gap.
    comp = top.shapes(layout.layer(22, 0))
    right = next(shape for shape in comp.each() if shape.bbox().left > 0)
    right.box = kdb.Box(470, -20000, 1470, 20000)
    comp.insert(kdb.Box(1600, -20000, 1910, 20000))
    marker = (210, 0) if kind == "n" else (11, 39)
    top.shapes(layout.layer(*marker)).insert(kdb.Box(1870, -20000, 1910, 20000))

    path = tmp_path / "gap.gds"
    layout.write(str(path))
    report = run_extract(str(path), "gf180mcu", output=str(tmp_path / "gap.spice"))
    nets = next(d["nets"] for d in report["devices"] if d["nets"]["g"] == "GR")
    assert nets["d"] == "D"
    assert nets["s"] is None

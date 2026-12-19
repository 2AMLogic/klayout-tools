"""GF180D asymmetric junction parasitics on both sides of a shared drain."""

from pathlib import Path

import pytest

from helpers.gf180mcu_ldmos import make_shared_drain_ldmos_layout
from klayout_tools._spice_number import parse
from klayout_tools._spice_text import logical_lines
from klayout_tools.extract import run_extract
from test_lvs_native_extraction_cross_check_gf180mcu import (
    _SKIP_NO_GF180MCU_LVS_CROSS_CHECK,
    _run_native,
)

pytestmark = pytest.mark.parametrize("kind", ["n", "p"])
_SOURCE_FOR_GATE = {"GL": "SL", "GR": "SR"}


@pytest.fixture(params=[False, True], ids=["stock", "widened"])
def junctions(request, kind, tmp_path):
    widened = request.param
    layout = make_shared_drain_ldmos_layout(kind, widened=widened)
    path = tmp_path / "pair.gds"
    layout.write(str(path))
    ad, pd = (37.6, 41.88) if widened else (34.8, 41.74)
    return str(path), (ad, pd, 17.6, 80.88, 40.0, 0.6)


def test_shared_ldmos_junctions(kind, junctions, tmp_path):
    path, expected = junctions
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
            _SOURCE_FOR_GATE[gate],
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
def test_shared_ldmos_junctions_native(kind, junctions):
    path, expected = junctions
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

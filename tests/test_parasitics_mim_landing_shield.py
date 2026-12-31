"""Issue #11781: the part of an SG13G2 MiM capacitor's TopMetal1 landing that
lies over the capacitor's own Metal5 plate does not see the substrate, so
``--parasitics`` must not charge it an area term to ground.

The fixtures are the issue's: a 24x24um Metal5 plate, a 20x20um ``MIM``
marker, and a TopMetal1 landing that either stays inside the marker or
overhangs both it and the plate. Expected values are hand-computed from the
nominal deck coefficients; the perimeter term is unchanged.
"""

from __future__ import annotations

from dataclasses import replace

import klayout.db as kdb
import pytest

from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools import extract
from klayout_tools.decks import sg13g2
from klayout_tools.extract import run_extract

_METAL5 = sg13g2.PARASITICS.metals[4]
_TOPMETAL1 = sg13g2.PARASITICS.metals[5]
_M5_TM1_OVERLAP = sg13g2.PARASITICS.metal_overlaps[4]
_TM1_TM2_OVERLAP = sg13g2.PARASITICS.metal_overlaps[5]

#: 20x20um of `cap_cmim`: 400um^2 x 1.5 fF/um^2 + 80um x 0.04 fF/um.
_DEVICE_C_F = 603.2e-15


def _ground(layer, area_um2: float, perimeter_um: float) -> float:
    return area_um2 * layer.cap_area_ff_um2 + perimeter_um * layer.cap_perim_ff_um


_BOTTOM_AREA, _BOTTOM_PERIMETER = 24.0 * 24.0, 4 * 24.0


def _um(x0, y0, x1, y1) -> kdb.Box:
    return kdb.Box(*(round(v * 1000) for v in (x0, y0, x1, y1)))


def _layout(
    *,
    landing_right: float = 18.0,
    marked: bool = True,
    pwell_block: bool = False,
    plate_right: float = 22.0,
    topmetal2: tuple[float, float] | None = None,
) -> kdb.Layout:
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer, datatype, shape):
        top.shapes(layout.layer(layer, datatype)).insert(shape)

    draw(67, 0, _um(-2, -2, plate_right, 22))  # Metal5 bottom plate
    draw(126, 0, _um(2, 2, landing_right, 18))  # TopMetal1 landing
    if marked:
        draw(36, 0, _um(0, 0, 20, 20))  # MIM
        for x in (5, 10, 15):
            for y in (5, 10, 15):
                draw(129, 0, _um(x, y, x + 0.42, y + 0.42))  # Vmim
    if pwell_block:
        draw(46, 21, _um(-3, -3, 23, 23))  # PWell.block: `rfcmim`
    draw(67, 25, kdb.Text("BOT", kdb.Trans(-1000, -1000)))
    draw(126, 25, kdb.Text("TOPP", kdb.Trans(3000, 3000)))
    if topmetal2 is not None:
        draw(134, 0, _um(topmetal2[0], 2, topmetal2[1], 18))
        draw(134, 25, kdb.Text("OVER", kdb.Trans(round(topmetal2[0] * 1000) + 1, 3000)))
    return layout


def _extract(tmp_path, layout: kdb.Layout, **options) -> tuple[dict, str]:
    path = str(tmp_path / "mim.gds")
    layout.write(path)
    spice = tmp_path / "mim.spice"
    report = run_extract(path, "sg13g2", output=str(spice), parasitics=True, **options)
    return report, spice.read_text()


def _nets(report) -> dict[str, dict]:
    return {entry["net"]: entry for entry in report["parasitics"]["nets"]}


def _shunt_farads(spice: str, net: str) -> float:
    (card,) = [line for line in spice.splitlines() if line.startswith(f"C{net} ")]
    return float(card.split()[-1])


def _coupled(entry) -> dict[str, float]:
    return {c["net"]: c["capacitance_ff"] for c in entry["coupled"]}


def _assert_ground_agrees(report, spice: str, expected: dict[str, float]) -> None:
    """The net total, the per-layer breakdown and the SPICE shunt agree."""
    nets = _nets(report)
    for name, value in expected.items():
        assert nets[name]["capacitance_ff"] == pytest.approx(value, abs=1e-6)
        assert sum(
            row["capacitance_ff"] for row in nets[name]["by_layer"]
        ) == pytest.approx(value, abs=1e-6)
        assert _shunt_farads(spice, name) == pytest.approx(value * 1e-15)
    assert report["parasitics"]["total_capacitance_ff"] == pytest.approx(
        sum(entry["capacitance_ff"] for entry in nets.values()), abs=1e-6
    )


@pytest.mark.parametrize(
    ("device", "pwell_block"), [("cap_cmim", False), ("rfcmim", True)]
)
@pytest.mark.parametrize(
    (
        "landing_right",
        "exposed_area",
        "landing_perimeter",
        "coupled_area",
        "bottom_area",
    ),
    [
        # Enclosed: all 256um^2 of landing is over the plate, under the marker.
        (18.0, 0.0, 64.0, 0.0, _BOTTOM_AREA),
        # Overhang: 288um^2 under the marker, 32um^2 over the plate outside it
        # (ordinary coupling), 64um^2 beyond the plate (exposed).
        (26.0, 64.0, 80.0, 32.0, _BOTTOM_AREA - 32.0),
    ],
    ids=["enclosed", "overhang"],
)
def test_bottom_plate_shields_the_landing(
    tmp_path,
    device,
    pwell_block,
    landing_right,
    exposed_area,
    landing_perimeter,
    coupled_area,
    bottom_area,
):
    report, spice = _extract(
        tmp_path, _layout(landing_right=landing_right, pwell_block=pwell_block)
    )

    assert report["device_counts"] == {device: 1}
    assert report["devices"][0]["params"]["c_f"] == pytest.approx(_DEVICE_C_F)
    _assert_ground_agrees(
        report,
        spice,
        {
            "TOPP": _ground(_TOPMETAL1, exposed_area, landing_perimeter),
            "BOT": _ground(_METAL5, bottom_area, _BOTTOM_PERIMETER),
        },
    )
    expected_coupling = coupled_area * _M5_TM1_OVERLAP
    assert report["parasitics"]["total_coupling_capacitance_ff"] == pytest.approx(
        expected_coupling, abs=1e-6
    )
    assert _coupled(_nets(report)["TOPP"]) == (
        {"BOT": pytest.approx(expected_coupling)} if coupled_area else {}
    )
    assert report["parasitics"]["model_revision"] == 6


def test_layout_without_capacitor_is_ordinary_coupling(tmp_path):
    report, spice = _extract(tmp_path, _layout(landing_right=26.0, marked=False))

    assert report["device_count"] == 0
    # 320um^2 of the 384um^2 landing is over the plate and moves to coupling.
    _assert_ground_agrees(
        report,
        spice,
        {
            "TOPP": _ground(_TOPMETAL1, 64.0, 80.0),
            "BOT": _ground(_METAL5, _BOTTOM_AREA - 320.0, _BOTTOM_PERIMETER),
        },
    )
    assert _coupled(_nets(report)["TOPP"]) == {
        "BOT": pytest.approx(320.0 * _M5_TM1_OVERLAP)
    }


def test_marker_overhanging_the_plate_shields_only_over_the_plate(tmp_path):
    # Metal5 stops at x=12: 160um^2 of the landing is over it, 96um^2 is not,
    # though all of it is under the MIM marker.
    report, _ = _extract(tmp_path, _layout(plate_right=12.0))

    assert _nets(report)["TOPP"]["capacitance_ff"] == pytest.approx(
        _ground(_TOPMETAL1, 96.0, 64.0), abs=1e-6
    )


def test_area_both_shielded_and_coupled_is_removed_once(tmp_path):
    # TopMetal2 over x=18..24 overlaps the shielded landing (x<=20), the
    # ordinary M5 coupling (20..22) and new area (22..24). Their union is
    # 22x16um of the 24x16um landing.
    report, _ = _extract(tmp_path, _layout(landing_right=26.0, topmetal2=(18.0, 24.0)))

    topp = _nets(report)["TOPP"]
    assert topp["capacitance_ff"] == pytest.approx(
        _ground(_TOPMETAL1, 32.0, 80.0), abs=1e-6
    )
    assert _coupled(topp)["OVER"] == pytest.approx(96.0 * _TM1_TM2_OVERLAP)


def test_shield_does_not_depend_on_the_bottom_net_being_measured(tmp_path):
    report, _ = _extract(tmp_path, _layout(), parasitics_nets=["TOPP"])

    assert [entry["net"] for entry in report["parasitics"]["nets"]] == ["TOPP"]
    assert _nets(report)["TOPP"]["capacitance_ff"] == pytest.approx(
        _ground(_TOPMETAL1, 0.0, 64.0), abs=1e-6
    )


def test_shield_survives_a_coefficient_file(tmp_path):
    """The shield is a property of the capacitor, not of the coefficient set."""
    coefficients = write_file(tmp_path, curated_document("sg13g2"))
    report, _ = _extract(tmp_path, _layout(), parasitics_file=str(coefficients))

    assert _nets(report)["TOPP"]["capacitance_ff"] == pytest.approx(
        _ground(_TOPMETAL1, 0.0, 64.0), abs=1e-6
    )


def test_other_devices_beside_the_capacitor_are_ignored(tmp_path):
    layout = _layout()
    top = layout.top_cell()
    # A `res_metal1` resistor well away from the capacitor.
    top.shapes(layout.layer(8, 0)).insert(_um(40, 0, 50, 1))
    top.shapes(layout.layer(8, 29)).insert(_um(43, 0, 47, 1))

    report, _ = _extract(tmp_path, layout)

    assert report["device_counts"] == {"cap_cmim": 1, "res_metal1": 1}
    assert _nets(report)["TOPP"]["capacitance_ff"] == pytest.approx(
        _ground(_TOPMETAL1, 0.0, 64.0), abs=1e-6
    )


def test_shorted_capacitor_landing_is_still_shielded(tmp_path):
    # The landing runs out to a TopVia1 down to a widened Metal5 plate, so
    # both plates are one net. 288um^2 of the 384um^2 landing is under the
    # marker; the rest keeps its area term (same-net overlap never couples).
    layout = _layout(landing_right=26.0, plate_right=30.0)
    layout.top_cell().shapes(layout.layer(125, 0)).insert(_um(24, 9, 24.42, 9.42))

    report, _ = _extract(tmp_path, layout)

    assert report["device_counts"] == {"cap_cmim": 1}
    (entry,) = report["parasitics"]["nets"]
    rows = {row["layer"]: row["capacitance_ff"] for row in entry["by_layer"]}
    assert rows == {
        "metal4": pytest.approx(
            _ground(_METAL5, 32.0 * 24.0, 2 * (32.0 + 24.0)), abs=1e-6
        ),
        "metal5": pytest.approx(_ground(_TOPMETAL1, 96.0, 80.0), abs=1e-6),
    }


def test_coefficient_table_without_the_landing_level(tmp_path, monkeypatch):
    # A table that stops at Metal5 measures no TopMetal1 to shield.
    short = replace(sg13g2.PARASITICS, metals=sg13g2.PARASITICS.metals[:5])
    monkeypatch.setattr(extract, "get_parasitics_deck", lambda *args, **kwargs: short)

    report, _ = _extract(tmp_path, _layout())

    assert _nets(report)["BOT"]["capacitance_ff"] == pytest.approx(
        _ground(_METAL5, _BOTTOM_AREA, _BOTTOM_PERIMETER), abs=1e-6
    )

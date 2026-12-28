"""A matched non-rectangular pin shape becomes PORT geometry that is exactly
the drawn metal, never its bounding box (issue #10897).

Split from ``test_lef_abstract.py`` to keep that file under its size ratchet;
the PDK fixture helpers are shared, not duplicated."""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

import test_lef_abstract as base

_run = base._run
_box_um = base._box_um
MET1_NET = base.MET1_NET
MET1_PIN = base.MET1_PIN
DBU_UM = base.DBU_UM


# --------------------------------------------------------------------------- #
# fixtures: one drawn pin conductor, the label point inside it, and a second,
# unconnected shape inside the conductor's bounding box but outside the
# conductor itself
# --------------------------------------------------------------------------- #


def _dumbbell() -> dict:
    """The issue's own reproduction: two 1 x 1 pads joined by an 8 x 0.32
    strap, 4.56 um^2 of metal inside a 10 um^2 bounding box."""
    metal = kdb.Region()
    metal.insert(_box_um(0.0, 0.0, 1.0, 1.0))
    metal.insert(_box_um(9.0, 0.0, 10.0, 1.0))
    metal.insert(_box_um(1.0, 0.34, 9.0, 0.66))
    return {
        "outline": {"x0": 0.0, "y0": 0.0, "x1": 10.0, "y1": 1.0},
        "metal": metal.merged(),
        "pin": {"name": "P", "layer": list(MET1_PIN), "x": 5.0, "y": 0.5},
        "intruder": (4.0, 0.8, 6.0, 1.0),
        "area_dbu": 4_560_000,
    }


def _l_shape() -> dict:
    metal = kdb.Region(
        kdb.Polygon(
            [
                kdb.Point(0, 0),
                kdb.Point(3000, 0),
                kdb.Point(3000, 1000),
                kdb.Point(1000, 1000),
                kdb.Point(1000, 3000),
                kdb.Point(0, 3000),
            ]
        )
    )
    return {
        "outline": {"x0": 0.0, "y0": 0.0, "x1": 3.0, "y1": 3.0},
        "metal": metal,
        "pin": {"name": "P", "layer": list(MET1_NET), "x": 0.5, "y": 0.5},
        "intruder": (1.5, 1.5, 2.5, 2.5),
        "area_dbu": 5_000_000,
    }


def _ring() -> dict:
    """A guard ring: one holed polygon whose bounding box is 6 x 2 um, of
    which the ring is two thirds metal. The outline sits away from the
    origin, so the PORT is checked in macro-local coordinates."""
    metal = kdb.Region(_box_um(10.0, 20.0, 16.0, 22.0)) - kdb.Region(
        _box_um(11.0, 20.5, 15.0, 21.5)
    )
    return {
        "outline": {"x0": 10.0, "y0": 20.0, "x1": 16.0, "y1": 22.0},
        "metal": metal.merged(),
        "pin": {"name": "P", "layer": list(MET1_NET), "x": 13.0, "y": 20.25},
        "intruder": (12.0, 20.8, 14.0, 21.2),
        "area_dbu": 8_000_000,
    }


def _angled() -> dict:
    """45-degree metal: no exact rectangular decomposition exists."""
    metal = kdb.Region(
        kdb.Polygon(
            [
                kdb.Point(0, 0),
                kdb.Point(2000, 0),
                kdb.Point(2000, 1000),
                kdb.Point(1000, 2000),
                kdb.Point(0, 2000),
            ]
        )
    )
    return {
        "outline": {"x0": 0.0, "y0": 0.0, "x1": 2.0, "y1": 2.0},
        "metal": metal,
        "pin": {"name": "P", "layer": list(MET1_NET), "x": 1.0, "y": 1.0},
        "intruder": (1.6, 1.6, 2.0, 2.0),
        "area_dbu": 3_500_000,
    }


_RECTILINEAR_CASES = [
    pytest.param(_dumbbell, id="dumbbell"),
    pytest.param(_l_shape, id="l_shape"),
    pytest.param(_ring, id="ring"),
]
_ALL_CASES = _RECTILINEAR_CASES + [pytest.param(_angled, id="forty_five")]


def _layout(
    case: dict, *, metal_layers: list[tuple[int, int]] | None = None
) -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = DBU_UM
    top = layout.create_cell("ANALOG_BLOCK")
    for layer in metal_layers or [MET1_NET]:
        for polygon in case["metal"].each_merged():
            top.shapes(layout.layer(*layer)).insert(polygon)
    if case.get("intruder") is not None:
        top.shapes(layout.layer(*MET1_NET)).insert(_box_um(*case["intruder"]))
    return layout


def _run_case(tmp_path, monkeypatch, case: dict, **kwargs) -> tuple[dict, list[str]]:
    descriptor = base._basic_descriptor(
        outline=dict(case["outline"]), pins=[dict(case["pin"])]
    )
    report = _run(
        tmp_path, monkeypatch, layout=_layout(case, **kwargs), descriptor=descriptor
    )
    assert report["self_check"]["status"] == "pass", report["self_check"]
    lef_text = Path(report["output"]).read_text(encoding="utf-8")
    return report, lef_text.splitlines()


# --------------------------------------------------------------------------- #
# LEF text <-> region helpers
# --------------------------------------------------------------------------- #


def _statements(lines: list[str], opening: str, closing: str) -> list[str]:
    start = lines.index(opening)
    block = lines[start : lines.index(closing, start)]
    return [
        line.strip() for line in block if line.strip().startswith(("RECT ", "POLYGON "))
    ]


def _rect_line(rect: list[float]) -> str:
    return "RECT " + " ".join(f"{value:.4f}" for value in rect) + " ;"


def _statements_region(statements: list[str]) -> kdb.Region:
    """The metal the ``RECT``/``POLYGON`` statements describe. The report's
    ``rects_um``/``polygons_um`` are compared with this, never trusted."""
    region = kdb.Region()
    for statement in statements:
        kind, *numbers = statement.split()
        values = [float(value) for value in numbers[:-1]]
        if kind == "RECT":
            region.insert(_box_um(*values))
        else:
            region.insert(
                kdb.Polygon(
                    [
                        kdb.Point(round(x / DBU_UM), round(y / DBU_UM))
                        for x, y in zip(values[0::2], values[1::2], strict=True)
                    ]
                )
            )
    return region.merged()


def _local(region: kdb.Region, case: dict) -> kdb.Region:
    """Shift a layout-frame region into the macro-local frame of ``case``."""
    outline = case["outline"]
    return region.transformed(
        kdb.Trans(
            kdb.Vector(-round(outline["x0"] / DBU_UM), -round(outline["y0"] / DBU_UM))
        )
    )


def _same(a: kdb.Region, b: kdb.Region) -> bool:
    return (a - b).is_empty() and (b - a).is_empty()


def _port_and_obs_metal(lines: list[str]) -> tuple[kdb.Region, kdb.Region]:
    port = _statements_region(_statements(lines, "  PIN P", "  END P"))
    obs = _statements_region(_statements(lines, "  OBS", "  END"))
    return port, obs


# --------------------------------------------------------------------------- #
# the PORT is the drawn metal
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", _RECTILINEAR_CASES)
def test_rectilinear_pin_port_is_the_drawn_metal(tmp_path, monkeypatch, case):
    data = case()
    report, lines = _run_case(tmp_path, monkeypatch, data)

    pin = report["pins"][0]
    assert pin["geometry_source"] == "drawn"
    assert pin["polygons_um"] == []
    statements = _statements(lines, "  PIN P", "  END P")
    assert statements == [_rect_line(rect) for rect in pin["rects_um"]]

    metal = _local(data["metal"], data)
    port = _statements_region(statements)
    assert _same(port, metal)
    assert port.area() == data["area_dbu"]


def test_non_rectilinear_pin_port_is_one_polygon_not_the_bounding_box(
    tmp_path, monkeypatch
):
    data = _angled()
    report, lines = _run_case(tmp_path, monkeypatch, data)

    pin = report["pins"][0]
    assert pin["geometry_source"] == "drawn"
    assert pin["rects_um"] == []
    assert len(pin["polygons_um"]) == 1
    statements = _statements(lines, "  PIN P", "  END P")
    assert len(statements) == 1
    assert statements[0].startswith("POLYGON ")

    port = _statements_region(statements)
    assert _same(port, data["metal"])
    assert port.area() == data["area_dbu"]
    assert port.area() < kdb.Region(data["metal"].bbox()).area()


@pytest.mark.parametrize("case", _ALL_CASES)
def test_pin_subtracts_only_the_drawn_metal_from_obs(tmp_path, monkeypatch, case):
    """The unconnected shape inside the PORT's bounding box stays obstructed,
    and PORT plus OBS are still every piece of metal on the layer."""
    data = case()
    report, lines = _run_case(tmp_path, monkeypatch, data)

    assert report["obs"] == [{"layer": "met1", "shape_count": 1}]
    assert report["obs_shape_count"] == 1
    port, obs = _port_and_obs_metal(lines)
    intruder = kdb.Region(_box_um(*data["intruder"]))
    assert _same(obs, _local(intruder, data))
    assert _same(obs + port, _local(data["metal"] + intruder, data))


def test_oversize_warning_uses_matched_polygon_extent(tmp_path, monkeypatch):
    """Two squares meeting at a corner: neither PORT rectangle exceeds the
    declared size, the matched polygon's extent does."""
    region = kdb.Region()
    region.insert(_box_um(0.0, 0.0, 1.0, 1.0))
    region.insert(_box_um(1.0, 1.0, 2.0, 2.0))
    layout = _layout({"metal": region.merged()})
    descriptor = base._basic_descriptor(
        outline={"x0": 0.0, "y0": 0.0, "x1": 2.0, "y1": 2.0},
        pins=[
            {
                "name": "P",
                "layer": list(MET1_NET),
                "x": 0.5,
                "y": 0.5,
                "width_um": 1.5,
                "height_um": 1.5,
            }
        ],
    )

    report = _run(tmp_path, monkeypatch, layout=layout, descriptor=descriptor)

    assert report["pins"][0]["rects_um"] == [
        [0.0, 0.0, 1.0, 1.0],
        [1.0, 1.0, 2.0, 2.0],
    ]
    assert any(
        "P" in warning and "larger than the declared" in warning
        for warning in report["warnings"]
    )


# --------------------------------------------------------------------------- #
# RECT and POLYGON statements share a PORT, each written once
# --------------------------------------------------------------------------- #


def test_polygon_pin_drawn_on_sibling_datatypes_is_written_once(tmp_path, monkeypatch):
    """The sibling-datatype search matches the polygon once per datatype it
    is drawn on; the PORT carries the statement once (issue #10113)."""
    data = _angled()
    report, lines = _run_case(
        tmp_path, monkeypatch, data, metal_layers=[MET1_NET, MET1_PIN]
    )

    assert len(report["pins"][0]["polygons_um"]) == 1
    assert report["duplicate_shapes_dropped"] == 1
    assert len(_statements(lines, "  PIN P", "  END P")) == 1


def test_rect_and_polygon_matched_together_share_one_port(tmp_path, monkeypatch):
    layout = _layout(_angled())
    layout.cell("ANALOG_BLOCK").shapes(layout.layer(*MET1_NET)).insert(
        _box_um(0.2, 0.2, 0.6, 0.9)
    )
    report = _run(
        tmp_path,
        monkeypatch,
        layout=layout,
        descriptor=base._basic_descriptor(
            outline={"x0": 0.0, "y0": 0.0, "x1": 2.0, "y1": 2.0},
            pins=[{"name": "P", "layer": list(MET1_NET), "x": 0.5, "y": 0.5}],
        ),
    )

    pin = report["pins"][0]
    assert pin["rects_um"] == [[0.2, 0.2, 0.6, 0.9]]
    assert len(pin["polygons_um"]) == 1
    lines = Path(report["output"]).read_text(encoding="utf-8").splitlines()
    statements = _statements(lines, "  PIN P", "  END P")
    assert statements[0] == "RECT 0.2000 0.2000 0.6000 0.9000 ;"
    assert statements[1].startswith("POLYGON ")


# --------------------------------------------------------------------------- #
# a plain rectangular pin is unchanged
# --------------------------------------------------------------------------- #


def test_plain_rectangular_pin_output_is_unchanged(tmp_path, monkeypatch):
    layout = _layout({"metal": kdb.Region(_box_um(0.2, 0.2, 0.6, 0.9))})

    report = _run(
        tmp_path,
        monkeypatch,
        layout=layout,
        descriptor=base._basic_descriptor(
            outline={"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0},
            pins=[{"name": "P", "layer": list(MET1_NET), "x": 0.4, "y": 0.5}],
        ),
    )

    pin = report["pins"][0]
    assert pin["geometry_source"] == "drawn"
    assert pin["rects_um"] == [[0.2, 0.2, 0.6, 0.9]]
    assert pin["polygons_um"] == []
    lines = Path(report["output"]).read_text(encoding="utf-8").splitlines()
    assert _statements(lines, "  PIN P", "  END P") == [
        "RECT 0.2000 0.2000 0.6000 0.9000 ;"
    ]
    assert report["obs"] == []
    assert report["duplicate_shapes_dropped"] == 0
    assert report["warnings"] == []

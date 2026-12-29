"""The IHP fill presets' density accounting: slits, which no density counts,
and a boundary with no area to divide by. Layouts and helpers are those of
:mod:`test_fill_ihp`.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from test_fill_ihp import _entry, _fill, _region, _um, _write


@pytest.mark.parametrize("pdk", ["ihp-sg13g2", "ihp-sg13cmos5l"])
def test_window_limits_do_not_count_slits(tmp_path, pdk):
    """Only the right window can take fill, and the chip minimum needs every
    tile its maximum allows once the slits are left out of it."""
    shapes = {
        (8, 0): [(0, 0, 10, 100), (100, 0, 115, 100)],
        (8, 24): [(104, 10, 107, 20), (104, 40, 107, 50)],
        (160, 0): [(0, 0, 100, 100)],
    }
    die = (0, 0, 200, 100)
    report, out = _fill(tmp_path, shapes, pdk=pdk, die=die, layers=[(8, 0)])
    entry = _entry(report, 8)
    metal = (_region(out, 8, 0) + _region(out, 8, 22)) - _region(out, 8, 24)
    metal.merge()
    right = metal & kdb.Region(kdb.Box(*_um(100, 0, 200, 100)))
    assert right.area() / 100000**2 == pytest.approx(0.6)
    assert metal.area() / (200000 * 100000) == pytest.approx(0.35)
    assert entry["global_density"]["before"] == 0.122
    assert entry["global_density"]["after"] == 0.35
    assert entry["global_density"]["min_reached"] is True
    # The window densities leave the slits out too.
    assert entry["density_before"]["max"] == pytest.approx(0.144)
    assert entry["density_after"]["max"] == pytest.approx(0.6)
    misses = [(m["missed"], m["density_after"]) for m in entry["misses"]]
    assert misses == [("min", 0.1)]


@pytest.mark.parametrize("pdk", ["ihp-sg13g2", "ihp-sg13cmos5l"])
@pytest.mark.parametrize("extent", ["0,0,0.0001,20", "0,0,20,0.0001"])
def test_extent_that_rounds_to_no_area_is_refused(tmp_path, capsys, pdk, extent):
    source = _write(tmp_path / "in.gds", {(8, 0): [(0, 0, 10, 10)]})
    output = tmp_path / "out.gds"
    argv = ["fill", source, "--pdk", pdk, "--extent", extent, "-o", str(output)]

    assert main([*argv, "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "fill"
    assert "no area at dbu 0.001 um" in error["message"]
    assert not output.exists()

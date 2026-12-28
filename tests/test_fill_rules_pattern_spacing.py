"""Keep-out distances and ``spacing_to`` neighbour spacing applied to
``patterns`` levels (issues #11053 and #11050). The process is invented.
"""

from __future__ import annotations

import pytest

pytest.importorskip("klayout.db")

from helpers.fill_rules_fixture import fill_in, region, rules, run, write
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import parse_fill_rules

DRAWN, FILL = (10, 0), (10, 4)
NEIGHBOUR, NEIGHBOUR_FILL = (30, 0), (30, 4)
MARKER = (90, 5)


def _pattern(**level):
    return {
        "pitch_um": [2.0, 2.0],
        "levels": [
            {"layer": list(DRAWN), "fill_layer": list(FILL), "spacing_um": 0.0, **level}
        ],
        "members": [{"fill_layer": list(FILL), "size_um": [1.0, 1.0]}],
    }


def _entry(**extra):
    return {
        "layer": list(NEIGHBOUR),
        "fill_layer": list(NEIGHBOUR_FILL),
        "spacing_um": 0.0,
        "fill_size_um": 1.0,
        "fill_gap_um": 1.0,
        **extra,
    }


def _fill(tmp_path, drawn, *entries, patterns):
    src = write(tmp_path / "in.gds", drawn)
    path = rules(tmp_path, *entries, patterns=patterns)
    out = tmp_path / "out.gds"
    report = run(src, path, out, extent_um=(0.0, 0.0, 10.0, 10.0))
    return report, out


def _shapes(path, lay):
    fill, _layout = fill_in(path, lay)
    return fill


def test_a_levels_keep_out_distance_holds_the_tile_off_the_marker(tmp_path):
    keep_out = {"layer": list(MARKER), "spacing_um": 1.5}
    report, out = _fill(
        tmp_path,
        [(MARKER, (4.0, 0.0, 5.0, 10.0))],
        patterns=[_pattern(exclude_layers=[keep_out])],
    )

    assert not _shapes(out, FILL).is_empty()
    assert (_shapes(out, FILL) & region(2.5, 0.0, 6.5, 10.0)).is_empty()
    (level,) = report["patterns"][0]["levels"]
    assert level["exclude_spacing_um"] == {"90/5": 1.5}
    assert "spacing_to" not in level


@pytest.mark.parametrize("fill_size", [1.0, [[2.0, 2.0], [1.0, 1.0]]])
def test_an_entrys_spacing_to_holds_between_its_fill_and_a_patterns(
    tmp_path, fill_size
):
    report, out = _fill(
        tmp_path,
        [
            (NEIGHBOUR, (8.0, 8.0, 9.0, 9.0)),
            (DRAWN, (0.0, 8.0, 1.0, 9.0)),
            (FILL, (6.0, 0.0, 7.0, 1.0)),
        ],
        _entry(
            spacing_to={"10/0": 0.5},
            fill_size_um=fill_size,
            fill_gap_um=1.0,
            grid_um=[3.0, 3.0],
            max_density=0.06,  # Room for one 2 x 2 tile and one 1 x 1 fallback.
        ),
        patterns=[_pattern()],
    )

    entry_fill, tile_fill = _shapes(out, NEIGHBOUR_FILL), _shapes(out, FILL)
    used = report["layers"][0]["fill_sizes_used"]
    expected_sizes = fill_size if isinstance(fill_size, list) else [[1.0, 1.0]]
    assert [size["fill_size_um"] for size in used] == expected_sizes
    assert not entry_fill.is_empty()
    assert report["patterns"][0]["placement_count"] > 0
    grown = entry_fill.sized(499)
    assert (tile_fill & grown).is_empty()
    assert (tile_fill & _shapes(out, NEIGHBOUR).sized(499)).is_empty()
    assert (entry_fill & _shapes(out, DRAWN).sized(499)).is_empty()
    assert (entry_fill & region(6.0, 0.0, 7.0, 1.0).sized(499)).is_empty()


def test_spacing_to_may_name_a_level_that_fills_on_its_drawing_layer():
    pattern = _pattern(fill_layer=list(DRAWN))
    pattern["members"][0]["fill_layer"] = list(DRAWN)
    rules = parse_fill_rules(
        {"layers": [_entry(spacing_to={"10/0": 0.5})], "patterns": [pattern]}
    )
    assert rules.layers[0].spacing_to == {DRAWN: 0.5}


def test_spacing_to_may_not_name_a_levels_separate_fill_layer():
    data = {
        "layers": [_entry(spacing_to={"10/4": 0.5})],
        "patterns": [_pattern()],
    }
    with pytest.raises(FillError, match=r"is the fill_layer of patterns\[0\]"):
        parse_fill_rules(data)


def test_a_level_takes_no_spacing_to_of_its_own():
    with pytest.raises(FillError, match="unknown key"):
        parse_fill_rules({"patterns": [_pattern(spacing_to={"30/0": 0.5})]})

"""``klt fill --rules``: a pattern unit of rectangles on several fill layers,
placed as one tile (issue #11053). A site takes the whole pattern or none of
it, each level keeps its own spacing, keep-outs and density limits, and a
``--layers`` filter never splits a tile. The process is invented
(``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import json

import pytest

from helpers.fill_rules_fixture import (
    FIN,
    FIN_FILL,
    GATE,
    GATE_FILL,
    NO_FILL,
    STRIPES,
    corners,
    entry,
    fill_in,
    level,
    member,
    pattern,
    rules,
    run,
    window,
    write,
)
from klayout_tools.cli import main
from klayout_tools.fill import FillError

#: A 5 x 5 um cell holding a 2 x 2 um rectangle on 10/4 and one on 20/4.
_CELL = (5.0, 5.0)
_A = member(FIN_FILL, offset_um=(0, 0), size_um=(2, 2))
_B = member(GATE_FILL, offset_um=(3, 0), size_um=(2, 2))
_TWO_WINDOWS = dict(extent_um=(0, 0, 10, 5), window_um=5)


def test_stripes_alternate_between_two_fill_layers_on_the_pitch(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, patterns=[STRIPES])
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 2, 8.4))

    [pat] = report["patterns"]
    assert report["layers"] == []
    assert pat["placement_count"] == 10
    assert pat["pitch_um"] == [0.4, 4.2]
    assert [
        (m["fill_layer"], m["offset_um"], m["size_um"]) for m in pat["members"]
    ] == [
        ("10/4", [0, 0], [0.2, 4]),
        ("20/4", [0.2, 0], [0.2, 4]),
    ]
    assert [
        (e["layer"], e["fill_layer"], e["fill_shape_count"]) for e in pat["levels"]
    ] == [("10/0", "10/4", 10), ("20/0", "20/4", 10)]
    sites = [(x, y) for y in (0, 4.2) for x in (0, 0.4, 0.8, 1.2, 1.6)]
    fin, gate = corners(out, FIN_FILL), corners(out, GATE_FILL)
    assert _rounded(fin) == _rounded(sorted((x, y, x + 0.2, y + 4) for x, y in sites))
    assert _rounded(gate) == _rounded(
        sorted((x + 0.2, y, x + 0.4, y + 4) for x, y in sites)
    )
    fin_region, _ = fill_in(out, FIN_FILL)
    gate_region, _ = fill_in(out, GATE_FILL)
    assert (fin_region.area(), gate_region.area()) == (8_000_000, 8_000_000)
    assert (fin_region & gate_region).area() == 0
    column = sorted(
        [(t[0], FIN_FILL) for t in fin if t[1] == 0]
        + [(t[0], GATE_FILL) for t in gate if t[1] == 0]
    )
    assert [lay for _x, lay in column] == [FIN_FILL, GATE_FILL] * 5


def test_the_lattice_is_counted_from_the_layout_origin(tmp_path):
    """Sites sit at ``i * pitch`` whatever the boundary: the boundary's
    corner is not one, and a site whose member would cross the right edge
    is no candidate at all, so no member is ever cut off."""
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, patterns=[STRIPES])
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0.1, 0, 1.1, 4))

    assert report["patterns"][0]["placement_count"] == 1
    assert corners(out, FIN_FILL) == [(0.4, 0, 0.6, 4)]
    assert corners(out, GATE_FILL) == [(0.6, 0, 0.8, 4)]


def test_a_member_may_sit_before_the_tile_origin(tmp_path):
    src = write(tmp_path / "in.gds")
    shifted = pattern(
        member(FIN_FILL, offset_um=(-0.5, 0), size_um=(1, 1)), pitch_um=(2, 2)
    )
    path = rules(tmp_path, patterns=[shifted])
    out = tmp_path / "out.gds"

    run(src, path, out, extent_um=(0, 0, 3, 1))

    assert corners(out, FIN_FILL) == [(1.5, 0, 2.5, 1)]


def test_one_member_kept_out_rejects_the_whole_tile_at_that_site(tmp_path):
    """A keep-out marker of one level blocks one member of the site at
    x = 0.4; neither of its members is written, and the free site at x = 0
    has both."""
    src = write(tmp_path / "in.gds", [(NO_FILL, (0.65, 0, 0.7, 1))])
    kept_out = dict(
        STRIPES,
        levels=[level(), level(GATE, GATE_FILL, exclude_layers=[list(NO_FILL)])],
    )
    path = rules(tmp_path, patterns=[kept_out])
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 0.8, 4))

    assert report["patterns"][0]["placement_count"] == 1
    assert corners(out, FIN_FILL) == [(0, 0, 0.2, 4)]
    assert corners(out, GATE_FILL) == [(0.2, 0, 0.4, 4)]


def test_a_drawing_layer_violation_on_one_level_rejects_the_whole_tile(tmp_path):
    """A drawn shape within the gate level's spacing of one member keeps the
    fin level's member of that site out too."""
    src = write(tmp_path / "in.gds", [(GATE, (0.8, 0, 0.9, 4))])
    spaced = dict(STRIPES, levels=[level(), level(GATE, GATE_FILL, spacing_um=0.05)])
    path = rules(tmp_path, patterns=[spaced])
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 1, 4))

    assert report["patterns"][0]["placement_count"] == 1
    assert corners(out, FIN_FILL) == [(0, 0, 0.2, 4)]
    assert corners(out, GATE_FILL) == [(0.2, 0, 0.4, 4)]


def test_an_exclusion_box_rejects_the_whole_tile(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, patterns=[STRIPES])
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 1, 4), exclude_um=[(0.65, 0, 0.7, 1)])

    assert report["patterns"][0]["placement_count"] == 1
    assert corners(out, FIN_FILL) == [(0, 0, 0.2, 4)]
    assert corners(out, GATE_FILL) == [(0.2, 0, 0.4, 4)]


def test_a_member_crossing_the_boundary_rejects_the_whole_tile(tmp_path):
    src = write(tmp_path / "in.gds")
    path = rules(tmp_path, patterns=[STRIPES])
    out = tmp_path / "out.gds"

    report = run(src, path, out, extent_um=(0, 0, 1, 4))

    assert report["patterns"][0]["placement_count"] == 2
    assert corners(out, FIN_FILL) == [(0, 0, 0.2, 4), (0.4, 0, 0.6, 4)]
    assert corners(out, GATE_FILL) == [(0.2, 0, 0.4, 4), (0.6, 0, 0.8, 4)]


def test_the_whole_tile_is_skipped_when_its_summed_area_would_pass_a_maximum(
    tmp_path,
):
    """Two disjoint 6 um^2 members on one level each fit a 10 x 10 um window
    capped at 10%, but not as the tile they form."""
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"
    alone = member(FIN_FILL, offset_um=(0, 0), size_um=(2, 3))
    both = pattern(
        alone,
        member(FIN_FILL, offset_um=(3, 0), size_um=(2, 3)),
        levels=[level(max_density=0.1)],
        pitch_um=_CELL,
    )
    one = pattern(alone, levels=[level(max_density=0.1)], pitch_um=_CELL)

    [skipped] = run(
        src,
        rules(tmp_path, patterns=[both]),
        out,
        extent_um=(0, 0, 10, 10),
        window_um=10,
    )["patterns"]
    assert (skipped["placement_count"], skipped["levels"][0]["fill_shape_count"]) == (
        0,
        0,
    )
    assert skipped["levels"][0]["density_after"] == {
        "min": 0.0,
        "max": 0.0,
        "mean": 0.0,
    }
    assert fill_in(out, FIN_FILL)[0].is_empty()

    [placed] = run(
        src,
        rules(tmp_path, patterns=[one]),
        out,
        extent_um=(0, 0, 10, 10),
        window_um=10,
    )["patterns"]
    assert (placed["placement_count"], placed["levels"][0]["fill_shape_count"]) == (
        1,
        1,
    )
    assert placed["levels"][0]["density_after"] == {
        "min": 0.06,
        "max": 0.06,
        "mean": 0.06,
    }
    assert corners(out, FIN_FILL) == [(0, 0, 2, 3)]


@pytest.mark.parametrize(("cap", "placed"), [(0.2, 1), (0.15, 0)])
def test_a_member_straddling_window_edges_counts_in_each_window(tmp_path, cap, placed):
    """A 4 x 4 um member at 3, 3 lies 2 x 2 um in each of the four 5 um
    windows: 16% each, which a 20% cap takes and a 15% one refuses."""
    src = write(tmp_path / "in.gds")
    straddling = pattern(
        member(FIN_FILL, offset_um=(3, 3), size_um=(4, 4)),
        levels=[level(max_density=cap)],
        pitch_um=(10, 10),
    )
    path = rules(tmp_path, patterns=[straddling])
    out = tmp_path / "out.gds"

    [pat] = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["patterns"]

    assert pat["placement_count"] == placed
    [e] = pat["levels"]
    assert e["fill_shape_count"] == placed
    after = {"min": 0.16 * placed, "max": 0.16 * placed, "mean": 0.16 * placed}
    assert e["density_after"] == after
    assert (e["misses"], e["target_reached"]) == ([], True)
    assert corners(out, FIN_FILL) == ([(3, 3, 7, 7)] if placed else [])


def test_a_maximum_on_any_level_holds_the_whole_tile(tmp_path):
    """10/4's cap refuses the site; 20/4, which has no cap, gets no tile
    there either."""
    src = write(tmp_path / "in.gds")
    tilted = pattern(
        _A, _B, levels=[level(max_density=0.1), level(GATE, GATE_FILL)], pitch_um=_CELL
    )
    path = rules(tmp_path, patterns=[tilted])
    out = tmp_path / "out.gds"

    [pat] = run(src, path, out, extent_um=(0, 0, 10, 10), window_um=5)["patterns"]

    assert pat["placement_count"] == 0
    assert fill_in(out, FIN_FILL)[0].is_empty()
    assert fill_in(out, GATE_FILL)[0].is_empty()


def test_a_rejected_site_leaves_density_capacity_for_the_next_tile(tmp_path):
    """Both sites use the same fin window. The gate cap rejects the first
    site, leaving room under the fin cap for the second site's tile."""
    src = write(tmp_path / "in.gds", [(GATE, (0, 3, 2, 5))])
    capped = pattern(
        _A,
        _B,
        levels=[level(max_density=0.2), level(GATE, GATE_FILL, max_density=0.2)],
        pitch_um=(3, 5),
    )
    path = rules(tmp_path, patterns=[capped])
    out = tmp_path / "out.gds"

    [pat] = run(src, path, out, **_TWO_WINDOWS)["patterns"]

    assert pat["placement_count"] == 1
    assert corners(out, FIN_FILL) == [(3, 0, 5, 2)]
    assert corners(out, GATE_FILL) == [(6, 0, 8, 2)]
    assert [entry["target_reached"] for entry in pat["levels"]] == [True, True]


def test_input_already_over_a_maximum_gets_no_tile_and_is_reported(tmp_path):
    """10/4 already covers 16% of the window at 5, 0, over its 10% cap: that
    site is refused and the window is a ``max`` miss, as for an ordinary
    entry. The free window takes its tile."""
    src = write(tmp_path / "in.gds", [(FIN_FILL, (8, 3, 10, 5))])
    small = pattern(
        member(FIN_FILL, size_um=(1, 1)),
        levels=[level(max_density=0.1)],
        pitch_um=_CELL,
    )
    path = rules(tmp_path, patterns=[small])
    out = tmp_path / "out.gds"

    [pat] = run(src, path, out, **_TWO_WINDOWS)["patterns"]

    assert pat["placement_count"] == 1
    [e] = pat["levels"]
    assert e["misses"] == [
        {"window_um": window(5, 0, 10, 5), "missed": "max", "density_after": 0.16}
    ]
    assert e["target_reached"] is False
    assert corners(out, FIN_FILL) == [(0, 0, 1, 1), (8, 3, 10, 5)]


def test_a_site_is_placed_while_any_level_with_a_minimum_still_lacks_it(tmp_path):
    """Both levels want 10%. The window at 5, 0 starts with 10/4 at 16% and
    20/4 at 0: its site is placed for 20/4's sake, and 10/4 goes to 32%."""
    src = write(tmp_path / "in.gds", [(FIN_FILL, (8, 3, 10, 5))])
    both = pattern(
        _A,
        _B,
        levels=[level(min_density=0.1), level(GATE, GATE_FILL, min_density=0.1)],
        pitch_um=_CELL,
    )
    path = rules(tmp_path, patterns=[both])
    out = tmp_path / "out.gds"

    [pat] = run(src, path, out, **_TWO_WINDOWS)["patterns"]

    assert pat["placement_count"] == 2
    assert corners(out, FIN_FILL) == [(0, 0, 2, 2), (5, 0, 7, 2), (8, 3, 10, 5)]
    assert corners(out, GATE_FILL) == [(3, 0, 5, 2), (8, 0, 10, 2)]
    fin, gate = pat["levels"]
    assert (fin["density_before"], fin["density_after"]) == (
        {"min": 0.0, "max": 0.16, "mean": 0.08},
        {"min": 0.16, "max": 0.32, "mean": 0.24},
    )
    assert (fin["misses"], fin["target_reached"]) == ([], True)
    assert (gate["misses"], gate["target_reached"]) == ([], True)


def test_a_site_is_skipped_where_every_level_with_a_minimum_is_met(tmp_path):
    """The window at 5, 0 starts with both levels at 16%, over their 10%
    minimums: no level needs the site, and the level without a minimum
    follows the pattern and gets no tile there either."""
    src = write(
        tmp_path / "in.gds", [(FIN_FILL, (8, 3, 10, 5)), (GATE_FILL, (5, 3, 7, 5))]
    )
    followed = pattern(
        _A, _B, levels=[level(min_density=0.1), level(GATE, GATE_FILL)], pitch_um=_CELL
    )
    path = rules(tmp_path, patterns=[followed])
    out = tmp_path / "out.gds"

    [pat] = run(src, path, out, **_TWO_WINDOWS)["patterns"]

    assert pat["placement_count"] == 1
    assert corners(out, FIN_FILL) == [(0, 0, 2, 2), (8, 3, 10, 5)]
    assert corners(out, GATE_FILL) == [(3, 0, 5, 2), (5, 3, 7, 5)]


def test_without_minimums_every_eligible_site_is_filled_subject_to_the_maximums(
    tmp_path,
):
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    for limits, placed in (({}, 5), ({"max_density": 0.01}, 0)):
        free = pattern(
            *STRIPES["members"],
            pitch_um=STRIPES["pitch_um"],
            levels=[level(**limits), level(GATE, GATE_FILL, **limits)],
        )
        path = rules(tmp_path, patterns=[free])

        [pat] = run(src, path, out, extent_um=(0, 0, 2, 4))["patterns"]

        assert pat["placement_count"] == placed
        assert len(corners(out, FIN_FILL)) == len(corners(out, GATE_FILL)) == placed
        assert [e["target_reached"] for e in pat["levels"]] == (
            [None, None] if not limits else [True, True]
        )


def test_a_window_that_cannot_reach_a_levels_minimum_is_a_miss(tmp_path):
    src = write(tmp_path / "in.gds")
    wanted = pattern(
        _A,
        _B,
        levels=[level(), level(GATE, GATE_FILL, min_density=0.3)],
        pitch_um=_CELL,
    )
    path = rules(tmp_path, patterns=[wanted])
    out = tmp_path / "out.gds"

    [pat] = run(src, path, out, **_TWO_WINDOWS)["patterns"]

    assert pat["placement_count"] == 2
    _, gate = pat["levels"]
    assert gate["misses"] == [
        {"window_um": window(0, 0, 5, 5), "missed": "min", "density_after": 0.16},
        {"window_um": window(5, 0, 10, 5), "missed": "min", "density_after": 0.16},
    ]
    assert gate["target_reached"] is False


def test_layers_never_splits_a_pattern(tmp_path):
    """A pattern runs when ``--layers`` names every drawing layer of its
    levels, or with no filter. Naming only some of them places none of it
    and leaves both fill layers as they were; an ordinary entry named
    alongside still runs."""
    src = write(tmp_path / "in.gds")
    path = rules(
        tmp_path,
        entry(layer=[30, 0], fill_layer=[[30, 4], [30, 5]]),
        patterns=[STRIPES],
    )
    out = tmp_path / "out.gds"
    extent = dict(extent_um=(0, 0, 2, 4.2))

    report = run(src, path, out, **extent)
    assert [e["layer"] for e in report["layers"]] == ["30/0"]
    assert report["layers"][0]["fill_counts"] == {"30/4": 4, "30/5": 4}
    assert report["patterns"][0]["placement_count"] == 5
    assert len(corners(out, FIN_FILL)) == len(corners(out, GATE_FILL)) == 5
    assert len(corners(out, (30, 4))) == len(corners(out, (30, 5))) == 4

    report = run(src, path, out, layers=[FIN, GATE], **extent)
    assert (report["layers"], report["patterns"][0]["placement_count"]) == ([], 5)
    assert len(corners(out, FIN_FILL)) == len(corners(out, GATE_FILL)) == 5

    for narrow in ([FIN], [GATE]):
        report = run(src, path, out, layers=narrow, **extent)
        assert (report["layers"], report["patterns"]) == ([], [])
        assert fill_in(out, FIN_FILL)[0].is_empty()
        assert fill_in(out, GATE_FILL)[0].is_empty()

    report = run(src, path, out, layers=[FIN, (30, 0)], **extent)
    assert [e["layer"] for e in report["layers"]] == ["30/0"]
    assert report["patterns"] == []
    assert len(corners(out, (30, 4))) == len(corners(out, (30, 5))) == 4
    assert (fill_in(out, FIN_FILL)[0] & fill_in(out, GATE_FILL)[0]).is_empty()
    assert fill_in(out, FIN_FILL)[0].is_empty()
    with pytest.raises(
        FillError, match=r"no --rules entry for drawing layer\(s\): 99/0"
    ):
        run(src, path, out, layers=[(99, 0)], **extent)


def _rounded(boxes):
    return [tuple(round(value, 6) for value in box) for box in boxes]


def _cli(*argv):
    return main(["fill", *argv])


def test_cli_reports_patterns_in_json_and_text(tmp_path, capsys):
    src = write(tmp_path / "in.gds", [(FIN_FILL, (8, 3, 10, 5))])
    capped = pattern(
        member(FIN_FILL, size_um=(1, 1)),
        levels=[level(max_density=0.1)],
        pitch_um=_CELL,
    )
    path = rules(tmp_path, patterns=[capped])
    out = tmp_path / "out.gds"
    argv = [
        str(src),
        "--rules",
        path,
        "--extent",
        "0,0,10,5",
        "--window",
        "5",
        "-o",
        str(out),
    ]

    assert _cli(*argv, "--format", "json") == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["layers"], data["patterns"][0]["placement_count"]) == ([], 1)
    assert corners(out, FIN_FILL) == [(0, 0, 1, 1), (8, 3, 10, 5)]

    assert _cli(*argv) == 0
    text = capsys.readouterr().out
    assert "Layer  Fill  Shapes  Mean before  Mean after  Target reached" in text
    assert "pattern 0: pitch_um=[5.0, 5.0] placements=1" in text
    assert "10/0   10/4       1       0.0800      0.1000  False" in text
    assert "miss: pattern 0 10/0 [5.0, 0.0, 10.0, 5.0] max density_after=0.16" in text

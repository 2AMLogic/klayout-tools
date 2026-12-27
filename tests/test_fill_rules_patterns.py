"""``klt fill --rules``: a pattern unit of rectangles on several fill layers,
placed as one tile (issue #11053). A site takes the whole pattern or none of
it, each level keeps its own spacing, keep-outs and density limits, and a
``--layers`` filter never splits a tile. The process is invented
(``tests/helpers/fill_rules_fixture.py``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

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
from klayout_tools import fill_rules_file
from klayout_tools.cli import main
from klayout_tools.fill import FillError
from klayout_tools.fill_rules_file import load_fill_rules

_REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "cli" / "fill.md"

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
    path = rules(tmp_path, entry(layer=[30, 0], fill_layer=[30, 4]), patterns=[STRIPES])
    out = tmp_path / "out.gds"
    extent = dict(extent_um=(0, 0, 2, 4.2))

    report = run(src, path, out, **extent)
    assert [e["layer"] for e in report["layers"]] == ["30/0"]
    assert report["patterns"][0]["placement_count"] == 5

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
    assert corners(out, (30, 4))
    assert (fill_in(out, FIN_FILL)[0] & fill_in(out, GATE_FILL)[0]).is_empty()
    assert fill_in(out, FIN_FILL)[0].is_empty()
    with pytest.raises(
        FillError, match=r"no --rules entry for drawing layer\(s\): 99/0"
    ):
        run(src, path, out, layers=[(99, 0)], **extent)


def _rounded(boxes):
    return [tuple(round(value, 6) for value in box) for box in boxes]


def _file(bad):
    return json.dumps({"patterns": [bad]})


_BAD_PATTERNS = [
    ([], "--rules patterns[0] must be a JSON object, got []"),
    ({"levels": [], "members": []}, "patterns[0]: missing pitch_um"),
    (dict(pattern(_A), grid_um=[1, 1]), "patterns[0]: unknown key(s) grid_um"),
    (pattern(_A, pitch_um=0), "patterns[0]: pitch_um must be > 0, got 0"),
    (pattern(_A, pitch_um=[0.5, -1]), "patterns[0]: pitch_um[1] must be > 0, got -1"),
    (
        pattern(_A, pitch_um="x"),
        "patterns[0]: pitch_um must be a finite number, got 'x'",
    ),
    (pattern(_A, levels=[]), "patterns[0]: levels must be a non-empty array"),
    (pattern(_A, levels=[7]), "patterns[0].levels[0] must be a JSON object, got 7"),
    (
        pattern(_A, levels=[{"layer": [10, 0]}]),
        "levels[0]: missing fill_layer, spacing_um",
    ),
    (
        pattern(_A, levels=[level(fill_size_um=1)]),
        "levels[0]: unknown key(s) fill_size_um",
    ),
    (
        pattern(_A, levels=[level(min_density=0.6, max_density=0.4)]),
        "levels[0]: min_density 0.6 is above max_density 0.4",
    ),
    (
        pattern(_A, levels=[level(exclude_layers=90)]),
        "levels[0]: exclude_layers must be an array",
    ),
    (
        pattern(_A, levels=[level(spacing_um=-1)]),
        "levels[0]: spacing_um must be >= 0, got -1",
    ),
    (pattern(levels=[level()]), "patterns[0]: members must be a non-empty array"),
    (pattern({"fill_layer": [10, 4]}), "members[0]: missing size_um"),
    (pattern(member(offset_um=1, extra=1)), "members[0]: unknown key(s) extra"),
    (pattern(member(size_um=0)), "members[0]: size_um must be > 0, got 0"),
    (
        pattern(member(size_um=[1])),
        "members[0]: size_um must be a finite number, got [1]",
    ),
    (pattern(member(size_um=[1, -1])), "members[0]: size_um[1] must be > 0, got -1"),
    (
        pattern(member(offset_um=[1, "a"])),
        "members[0]: offset_um[1] must be a finite number, got 'a'",
    ),
    (
        pattern(member(offset_um=[1])),
        "members[0]: offset_um must be a finite number, got [1]",
    ),
    (pattern({"fill_layer": [10, 4]}), "members[0]: missing size_um"),
    (
        pattern(member((12, 4), size_um=(2, 2)), levels=[level()]),
        "members[0]: fill_layer 12/4 is not a level of patterns[0]",
    ),
    (
        pattern(_A, levels=[level(), level(GATE, GATE_FILL)]),
        "levels[1]: fill layer 20/4 has no member",
    ),
    (
        pattern(member(FIN_FILL, size_um=(0.5, 4)), pitch_um=(0.4, 4.2)),
        "patterns[0]: pitch_um [0.4, 4.2] is too small: members[0] overlaps itself "
        "on fill layer 10/4 at lattice offset [-1, 0]",
    ),
    (
        pattern(member(FIN_FILL, size_um=(4, 0.5)), pitch_um=(4.2, 0.4)),
        "patterns[0]: pitch_um [4.2, 0.4] is too small: members[0] overlaps itself "
        "on fill layer 10/4 at lattice offset [0, -1]",
    ),
    (
        pattern(member(FIN_FILL, size_um=(4, 4)), pitch_um=(1e-9, 1e-9)),
        "patterns[0]: pitch_um [1e-09, 1e-09] is too small: members[0] overlaps "
        "itself on fill layer 10/4 at lattice offset [-3999999998, -3999999998]",
    ),
    (
        pattern(
            member(FIN_FILL, offset_um=(0, 0), size_um=(0.3, 4)),
            member(FIN_FILL, offset_um=(0.2, 0), size_um=(0.3, 4)),
            pitch_um=(1.0, 4.2),
        ),
        "patterns[0]: members[0] overlaps members[1] on fill layer 10/4",
    ),
    (
        pattern(
            member(FIN_FILL, offset_um=(0, 0), size_um=(0.2, 4)),
            member(FIN_FILL, offset_um=(0.25, 0), size_um=(0.2, 4)),
            pitch_um=(0.4, 4.2),
        ),
        "patterns[0]: pitch_um [0.4, 4.2] is too small: members[0] overlaps "
        "members[1] on fill layer 10/4 at lattice offset [-1, 0]",
    ),
]


@pytest.mark.parametrize(("bad", "message"), _BAD_PATTERNS)
def test_a_pattern_that_cannot_repeat_is_refused(tmp_path, bad, message):
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, rules(tmp_path, text=_file(bad)), out)
    assert not out.exists()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('{"patterns": []}', "--rules needs a non-empty 'patterns' array"),
        (
            '{"layers": [], "patterns": []}',
            "--rules needs a non-empty 'layers' array",
        ),
    ],
)
def test_an_empty_array_is_refused(tmp_path, text, message):
    with pytest.raises(FillError, match=re.escape(message)):
        load_fill_rules(rules(tmp_path, text=text))


def test_touching_members_and_replicas_are_legal_and_layers_may_overlap(tmp_path):
    """Members of one layer may touch each other and their own replicas, and
    members on different layers may overlap: only same-layer replicas with
    positive area in common are refused."""
    touching = pattern(
        member(FIN_FILL, offset_um=(0, 0), size_um=(0.2, 4)),
        member(FIN_FILL, offset_um=(0.2, 0), size_um=(0.2, 4)),
        member(GATE_FILL, offset_um=(0.1, 0), size_um=(0.2, 4)),
        pitch_um=(0.4, 4.2),
    )
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    [pat] = run(
        src, rules(tmp_path, patterns=[touching]), out, extent_um=(0, 0, 0.4, 4)
    )["patterns"]

    assert pat["placement_count"] == 1
    assert corners(out, FIN_FILL) == [(0, 0, 0.2, 4), (0.2, 0, 0.4, 4)]
    assert corners(out, GATE_FILL) == [(0.1, 0, 0.3, 4)]


@pytest.mark.parametrize(
    ("entries", "patterns", "message"),
    [
        (
            [entry()],
            [pattern(_A)],
            "--rules names fill layer 10/4 twice (layers[0] and patterns[0].levels[0])",
        ),
        (
            [],
            [pattern(_A), pattern(_A)],
            "--rules names fill layer 10/4 twice "
            "(patterns[0].levels[0] and patterns[1].levels[0])",
        ),
        (
            [],
            [pattern(_A, levels=[level(), level(GATE, FIN_FILL)])],
            "--rules names fill layer 10/4 twice "
            "(patterns[0].levels[0] and patterns[0].levels[1])",
        ),
        (
            [entry(fill_layer=[12, 4], exclude_layers=[[10, 4]])],
            [pattern(_A)],
            "layers[0]: exclude_layers[0] 10/4 is the fill_layer "
            "of patterns[0].levels[0]",
        ),
        (
            [entry(layer=[10, 4], fill_layer=[12, 4])],
            [pattern(_A)],
            "layers[0]: layer 10/4 is the fill_layer of patterns[0].levels[0]",
        ),
        (
            [entry(fill_layer=[12, 4])],
            [
                pattern(
                    member((10, 4), size_um=(2, 2)), levels=[level((12, 4), (10, 4))]
                )
            ],
            "patterns[0].levels[0]: layer 12/4 is the fill_layer of layers[0]",
        ),
        (
            [],
            [
                pattern(_A),
                pattern(
                    member((12, 4), size_um=(2, 2)),
                    levels=[level((11, 0), (12, 4), exclude_layers=[[10, 4]])],
                ),
            ],
            "patterns[1].levels[0]: exclude_layers[0] 10/4 is the fill_layer "
            "of patterns[0].levels[0]",
        ),
    ],
)
def test_no_entry_or_level_shares_a_fill_layer_with_another(
    tmp_path, entries, patterns, message
):
    """A pattern's level owns its fill layer as an ordinary entry does, so a
    pattern and an ordinary rule never both write one layer. Refused before
    anything is written."""
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, rules(tmp_path, *entries, patterns=patterns), out)
    assert not out.exists()


def test_a_level_may_name_its_own_fill_layer_and_share_a_drawing_layer(tmp_path):
    """Fill on the drawing layer itself involves no other entry's fill, and
    a drawing layer may be read by an ordinary entry and a level alike."""
    path = rules(
        tmp_path,
        entry(fill_layer=[12, 4]),
        patterns=[
            pattern(
                member(FIN_FILL, size_um=(2, 2)),
                levels=[level(FIN_FILL, FIN_FILL)],
                pitch_um=_CELL,
            )
        ],
    )
    loaded = load_fill_rules(path)

    assert [r.fill_layer for r in loaded.layers] == [(12, 4)]
    assert [lv.fill_layer for lv in loaded.patterns[0].levels] == [(10, 4)]
    report = run(write(tmp_path / "in.gds"), path, tmp_path / "out.gds", layers=[FIN])
    assert [e["fill_layer"] for e in report["layers"]] == ["12/4"]
    assert report["patterns"] == []


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (
            pattern(member(size_um=(0.0002, 0.5)), pitch_um=(0.0004, 1)),
            "--rules patterns[0]: pitch_um too small to represent at this dbu",
        ),
        (
            pattern(member(size_um=(0.0004, 1)), pitch_um=(1, 2)),
            "--rules patterns[0].members[0]: size_um too small "
            "to represent at this dbu",
        ),
    ],
)
def test_a_pattern_too_small_for_the_dbu_is_refused(tmp_path, bad, message):
    src = write(tmp_path / "in.gds")
    out = tmp_path / "out.gds"

    with pytest.raises(FillError, match=re.escape(message)):
        run(src, rules(tmp_path, patterns=[bad]), out)
    assert not out.exists()


def _reference_json(heading):
    """The first ``json`` block under ``heading`` in ``docs/cli/fill.md``."""
    section = _REFERENCE.read_text(encoding="utf-8").split(f"\n{heading}\n", 1)[1]
    return section.split("\n```json\n", 1)[1].split("\n```\n", 1)[0]


def test_the_documented_pattern_file_fills_as_its_report_example(tmp_path):
    """The window at 5, 0 of the example starts with 10/4 at 16%, so a tile
    there would pass its 30% cap: that site is skipped and the other is
    placed whole. The report is the documented one."""
    src = write(tmp_path / "in.gds", [(FIN_FILL, (8, 3, 10, 5))])
    path = rules(tmp_path, text=_reference_json("### Patterns"))

    report = run(src, path, tmp_path / "out.gds", **_TWO_WINDOWS)

    assert report["layers"] == []
    assert report["patterns"] == [
        json.loads(_reference_json("### Patterns in the report"))
    ]


def test_the_docstring_pattern_fills(tmp_path):
    examples = re.findall(r"::\n\n((?:    .*\n)+)", fill_rules_file.__doc__)
    assert len(examples) == 2
    src = write(tmp_path / "in.gds")

    report = run(
        src,
        rules(tmp_path, text=examples[1]),
        tmp_path / "out.gds",
        extent_um=(0, 0, 2, 4),
    )

    [pat] = report["patterns"]
    assert pat["placement_count"] == 5
    assert [(e["fill_layer"], e["fill_shape_count"]) for e in pat["levels"]] == [
        ("10/4", 5),
        ("11/4", 5),
    ]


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

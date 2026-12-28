"""Tests for `klt ring-check --holes` and `--enclose` (issue #11140).

Kept apart from `tests/test_ring_check.py`, which is at its size ceiling.
Fixtures are drawn with `klayout.db` on a 0.001 um grid, on layer 1/0 only.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.ring_check import RingCheckError, run_ring_check

_LAYER = (1, 0)
_LAYERS_ARG = "[[1,0]]"


def _box(left, bottom, right, top) -> kdb.Region:
    """A micrometre box as a Region on the 0.001 um grid."""
    return kdb.Region(kdb.Box(*(round(v * 1000) for v in (left, bottom, right, top))))


def _frame(left, bottom, right, top, wall=1.0) -> kdb.Region:
    return _box(left, bottom, right, top) - _box(
        left + wall, bottom + wall, right - wall, top - wall
    )


# A 20 x 10 um frame with 1 um walls, one vertical bar joining top and bottom,
# and a 2 um cut in the outer frame's right wall.
def _tie_bar_ring() -> kdb.Region:
    return _frame(0, 0, 20, 10) + _box(9.5, 0, 10.5, 10)


def _cut_tie_bar_ring() -> kdb.Region:
    return _tie_bar_ring() - _box(18, 4, 21, 6)


def _write(path, region: kdb.Region, tops: tuple[str, ...] = ("TOP",)) -> str:
    layout = kdb.Layout()
    layout.dbu = 0.001
    index = layout.layer(*_LAYER)
    merged = region.merged()
    for name in tops:
        cell = layout.create_cell(name)
        for polygon in merged.each():
            cell.shapes(index).insert(polygon)
    layout.write(str(path))
    return str(path)


def _check(path, **kwargs):
    return run_ring_check(path, [_LAYER], **kwargs)


def _kinds(report) -> list[str]:
    return [v["kind"] for v in report["violations"]]


def _dbu_box(left, bottom, right, top) -> dict[str, int]:
    return {
        "left": round(left * 1000),
        "bottom": round(bottom * 1000),
        "right": round(right * 1000),
        "top": round(top * 1000),
    }


# --- --holes -----------------------------------------------------------------


def test_tie_bar_ring_passes_only_with_matching_hole_count(tmp_path):
    path = _write(tmp_path / "tie.gds", _tie_bar_ring())

    default = _check(path)
    assert default["status"] == "broken"
    assert _kinds(default) == ["extra_holes"]
    assert default["holes"] == 1
    assert default["enclosures"] is None

    report = _check(path, holes=2)
    assert report["status"] == "continuous"
    assert report["violations"] == []
    assert report["holes"] == 2


def test_tie_bar_ring_with_cut_perimeter_is_broken(tmp_path):
    path = _write(tmp_path / "cut.gds", _cut_tie_bar_ring())

    report = _check(path, holes=2)

    assert report["status"] == "broken"
    assert _kinds(report) == ["missing_holes"]
    assert report["violations"][0]["hole_count"] == 1


def test_more_holes_than_expected_is_extra_holes(tmp_path):
    ring = _frame(0, 0, 20, 10) + _box(6, 0, 7, 10) + _box(13, 0, 14, 10)
    path = _write(tmp_path / "three.gds", ring)

    report = _check(path, holes=2)

    assert _kinds(report) == ["extra_holes"]
    assert "more than the expected 2" in report["violations"][0]["description"]


@pytest.mark.parametrize(
    ("region", "kind"),
    [
        (_frame(0, 0, 20, 10) - _box(18, 4, 21, 6), "gap"),
        (_box(0, 0, 20, 10), "no_hole"),
    ],
)
def test_zero_holes_keeps_its_kind_with_holes(tmp_path, region, kind):
    path = _write(tmp_path / "zero.gds", region)

    assert set(_kinds(_check(path, holes=2))) == {kind}


def test_holes_composes_with_ignore_enclosed_region_cells_and_top(tmp_path):
    # A device inside one half of the tie-bar ring, and a stray shape outside.
    drawn = _tie_bar_ring() + _box(3, 3, 5, 5) + _box(30, 0, 31, 1)
    path = _write(tmp_path / "composed.gds", drawn, tops=("A", "B"))

    report = _check(
        path,
        holes=2,
        ignore_enclosed=True,
        region_um=(-1, -1, 25, 12),
        cells=["A"],
        top="A",
    )

    assert report["status"] == "continuous"


# --- --enclose ---------------------------------------------------------------


def test_enclose_reports_each_box(tmp_path):
    path = _write(tmp_path / "ring.gds", _frame(0, 0, 20, 10))

    report = _check(path, enclose=[[2, 2, 4, 4], [30, 2, 32, 4], [18, 4, 19.5, 6]])

    assert report["status"] == "broken"
    assert report["holes"] is None
    assert [e["enclosed"] for e in report["enclosures"]] == [True, False, False]
    inside, outside, straddling = report["enclosures"]
    assert inside == {
        "box_um": [2.0, 2.0, 4.0, 4.0],
        "enclosed": True,
        "ring_bbox": _dbu_box(0, 0, 20, 10),
        "hole_bbox": _dbu_box(1, 1, 19, 9),
    }
    for entry in (outside, straddling):
        assert entry["ring_bbox"] is None
        assert entry["hole_bbox"] is None

    assert _kinds(report) == ["not_enclosed", "not_enclosed"]
    assert [v["bbox"] for v in report["violations"]] == [
        _dbu_box(18, 4, 19.5, 6),
        _dbu_box(30, 2, 32, 4),
    ]
    assert {v["rule"] for v in report["violations"]} == {"ring.continuity"}


def test_enclose_box_touching_the_ring_wall_is_enclosed(tmp_path):
    path = _write(tmp_path / "ring.gds", _frame(0, 0, 20, 10))

    report = _check(path, enclose=[[1, 1, 19, 9]])

    assert report["status"] == "continuous"


def test_enclose_inside_tie_bar_ring(tmp_path):
    path = _write(tmp_path / "tie.gds", _tie_bar_ring())

    report = _check(path, enclose=[[2, 2, 8, 8], [12, 2, 18, 8], [9, 2, 11, 8]])

    assert [e["enclosed"] for e in report["enclosures"]] == [True, True, False]
    assert report["enclosures"][0]["hole_bbox"] == _dbu_box(1, 1, 9.5, 9)
    assert report["enclosures"][1]["hole_bbox"] == _dbu_box(10.5, 1, 19, 9)


def test_enclose_picks_the_right_ring_among_neighbours(tmp_path):
    drawn = (
        _frame(0, 0, 10, 10)
        + _frame(20, 0, 30, 10)
        + _box(0, 15, 30, 16)  # a strap
        + _box(3, 3, 5, 5)  # device geometry inside the first ring
    )
    path = _write(tmp_path / "neighbours.gds", drawn)

    report = _check(path, enclose=[[23, 3, 25, 5], [3, 3, 5, 5]])

    assert report["status"] == "continuous"
    assert [e["ring_bbox"] for e in report["enclosures"]] == [
        _dbu_box(20, 0, 30, 10),
        _dbu_box(0, 0, 10, 10),
    ]


def test_enclose_nested_rings_reports_inner_then_outer(tmp_path):
    outer = _frame(0, 0, 40, 40)
    inner = _frame(10, 10, 30, 30)
    boxes = [[18, 18, 22, 22]]

    intact = _check(_write(tmp_path / "nested.gds", outer + inner), enclose=boxes)
    assert intact["status"] == "continuous"
    assert intact["enclosures"][0]["ring_bbox"] == _dbu_box(10, 10, 30, 30)
    assert intact["enclosures"][0]["hole_bbox"] == _dbu_box(11, 11, 29, 29)

    cut = outer + (inner - _box(28, 18, 31, 22))
    report = _check(_write(tmp_path / "inner_cut.gds", cut), enclose=boxes)
    assert report["status"] == "continuous"
    assert report["enclosures"][0]["ring_bbox"] == _dbu_box(0, 0, 40, 40)
    assert report["enclosures"][0]["hole_bbox"] == _dbu_box(1, 1, 39, 39)


def test_enclose_cut_in_the_only_ring_is_broken(tmp_path):
    cut = _frame(0, 0, 20, 10) - _box(18, 4, 21, 6)
    path = _write(tmp_path / "cut.gds", cut)

    report = _check(path, enclose=[[2, 2, 4, 4]])

    assert report["status"] == "broken"
    assert _kinds(report) == ["not_enclosed"]


def test_enclose_with_no_geometry_is_broken(tmp_path):
    path = _write(tmp_path / "ring.gds", _frame(0, 0, 20, 10))

    report = run_ring_check(path, [(9, 0)], enclose=[[2, 2, 4, 4]])

    assert _kinds(report) == ["not_enclosed"]


def test_enclose_composes_with_region_cells_and_top(tmp_path):
    drawn = _frame(0, 0, 20, 10)
    path = _write(tmp_path / "two_tops.gds", drawn, tops=("A", "B"))
    boxes = [[2, 2, 4, 4]]

    kept = _check(path, enclose=boxes, top="B", cells=["B"])
    assert kept["status"] == "continuous"

    clipped = _check(path, enclose=boxes, top="B", region_um=(0, 0, 10, 10))
    assert clipped["status"] == "broken"

    unscoped = _check(path, enclose=boxes, top="B", cells=["A"])
    assert unscoped["status"] == "broken"


# --- CLI ---------------------------------------------------------------------


def test_cli_holes(tmp_path, capsys):
    path = _write(tmp_path / "tie.gds", _tie_bar_ring())
    base = ["ring-check", path, "--layers", _LAYERS_ARG]

    assert main(base) == 3
    capsys.readouterr()
    assert main([*base, "--holes", "2"]) == 0
    out = capsys.readouterr().out
    assert "holes: 2" in out
    assert "status: continuous" in out


@pytest.mark.parametrize("from_file", [False, True])
def test_cli_enclose_inline_and_file(tmp_path, capsys, from_file):
    path = _write(tmp_path / "tie.gds", _tie_bar_ring())
    boxes = json.dumps([[2, 2, 8, 8], [30, 2, 32, 4]])
    if from_file:
        boxes_path = tmp_path / "boxes.json"
        boxes_path.write_text(boxes, encoding="utf-8")
        boxes = str(boxes_path)
    base = ["ring-check", path, "--layers", _LAYERS_ARG, "--enclose", boxes]

    assert main([*base, "--format", "json"]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert [e["enclosed"] for e in payload["enclosures"]] == [True, False]

    assert main(base) == 3
    out = capsys.readouterr().out
    assert "enclosed by hole (1000,1000)-(9500,9000)" in out
    assert "box_um [30.0, 2.0, 32.0, 4.0]: not enclosed" in out


def _assert_exit_one(args, capsys, message):
    assert main([*args, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "ring-check"
    assert message in error["message"]


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("[]", "is empty"),
        ("not json", "must be a path to a JSON file"),
        ('{"a": 1}', "must decode to a JSON array"),
        ("[1, 2, 3, 4]", "box 0 must be four finite numbers"),
        ("[[1, 2, 3]]", "box 0 must be four finite numbers"),
        ('[[1, 2, 3, "4"]]', "box 0 must be four finite numbers"),
        ("[[1, 2, 3, true]]", "box 0 must be four finite numbers"),
        ("[[NaN, 0, 1, 1]]", "box 0 must be four finite numbers"),
        ("[[0, 0, Infinity, 1]]", "box 0 must be four finite numbers"),
        ("[[2, 2, 4, 4], [4, 2, 4, 4]]", "box 1 must have right > left"),
        ("[[4, 2, 2, 4]]", "right > left and top > bottom"),
        ("[[2, 4, 4, 2]]", "right > left and top > bottom"),
        # Rounds to zero width, which every hole would vacuously "contain".
        ("[[2, 2, 2.0000001, 4]]", "degenerate"),
        ("[[0, 0, 1e300, 1]]", "coordinate range"),
    ],
)
def test_cli_bad_enclose_exit_one(tmp_path, capsys, value, message):
    path = _write(tmp_path / "ring.gds", _frame(0, 0, 20, 10))

    _assert_exit_one(
        ["ring-check", path, "--layers", _LAYERS_ARG, "--enclose", value],
        capsys,
        message,
    )


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--holes", "1"], "--enclose and --holes are mutually exclusive"),
        (["--ignore-enclosed"], "--ignore-enclosed are mutually exclusive"),
    ],
)
def test_cli_enclose_conflicts_exit_one(tmp_path, capsys, extra, message):
    path = _write(tmp_path / "ring.gds", _frame(0, 0, 20, 10))
    base = ["ring-check", path, "--layers", _LAYERS_ARG]

    _assert_exit_one([*base, "--enclose", "[[2,2,4,4]]", *extra], capsys, message)


@pytest.mark.parametrize("flag", [["--enclose", "[[2,2,4,4]]"], ["--holes", "1"]])
def test_cli_new_flags_with_pdk_exit_one(tmp_path, capsys, flag):
    path = _write(tmp_path / "ring.gds", _frame(0, 0, 20, 10))

    _assert_exit_one(
        ["ring-check", path, "--pdk", "sg13g2", *flag],
        capsys,
        "apply to --layers mode only",
    )


def test_cli_enclose_several_tops_needs_top(tmp_path, capsys):
    path = _write(tmp_path / "tops.gds", _frame(0, 0, 20, 10), tops=("A", "B"))
    base = ["ring-check", path, "--layers", _LAYERS_ARG, "--enclose", "[[2,2,4,4]]"]

    _assert_exit_one(base, capsys, "exactly one top cell")
    assert main([*base, "--top", "A"]) == 0


@pytest.mark.parametrize("holes", ["0", "-1"])
def test_cli_holes_below_one_exit_one(tmp_path, capsys, holes):
    path = _write(tmp_path / "ring.gds", _frame(0, 0, 20, 10))

    _assert_exit_one(
        ["ring-check", path, "--layers", _LAYERS_ARG, f"--holes={holes}"],
        capsys,
        "--holes must be an integer >= 1",
    )


@pytest.mark.parametrize(
    "kwargs",
    [{"holes": True}, {"holes": 1.5}, {"enclose": "[[0,0,1,1]]"}],
)
def test_library_rejects_wrong_types(tmp_path, kwargs):
    path = _write(tmp_path / "ring.gds", _frame(0, 0, 20, 10))

    with pytest.raises(RingCheckError):
        _check(path, **kwargs)

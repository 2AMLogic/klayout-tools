"""Tests for `klt tap-distance` and the `run_tap_distance` library function.

Fixtures are synthetic geometry generated with `klayout.db` inside the tests
(no PDK data), mirroring `tests/test_ring_check.py`.
"""

from __future__ import annotations

import json
import math

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.tap_distance import (
    POLYGON_SIDES,
    TapDistanceError,
    parse_layer_expr,
    run_tap_distance,
)

_DBU = 0.005
_SUBJECT = (1, 0)
_TAP = (2, 0)
_WELL = (3, 0)
_M1 = (10, 0)
_LABEL = (10, 1)


def _um(v: float) -> int:
    return round(v / _DBU)


def _box(x0, y0, x1, y1) -> kdb.Box:
    return kdb.Box(_um(x0), _um(y0), _um(x1), _um(y1))


def _write(path, layers: dict[tuple[int, int], list[kdb.Box]], texts=None) -> str:
    layout = kdb.Layout()
    layout.dbu = _DBU
    top = layout.create_cell("TOP")
    for (layer, dt), boxes in layers.items():
        idx = layout.layer(layer, dt)
        for box in boxes:
            top.shapes(idx).insert(box)
    for (layer, dt), items in (texts or {}).items():
        idx = layout.layer(layer, dt)
        for x, y, s in items:
            top.shapes(idx).insert(kdb.Text(s, _um(x), _um(y)))
    layout.write(str(path))
    return str(path)


def _run(path, max_um, **kw):
    return run_tap_distance(path, "1/0", "2/0", max_um, **kw)


def test_parse_layer_expr():
    assert parse_layer_expr("1/0 & 2/3 - 4/5", "--x") == [
        ("+", (1, 0)),
        ("&", (2, 3)),
        ("-", (4, 5)),
    ]
    with pytest.raises(TapDistanceError):
        parse_layer_expr("1/0 ^ 2/0", "--x")
    with pytest.raises(TapDistanceError):
        parse_layer_expr("", "--x")


def test_axis_distance_matches_analytic_within_bound(tmp_path):
    # Subject 0..10 wide; tap is 0..1; farthest subject point is x=10, so the
    # true worst distance is 9 um (y offsets are zero).
    path = _write(
        tmp_path / "a.gds",
        {_SUBJECT: [_box(0, 0, 10, 2)], _TAP: [_box(-1, 0, 1, 2)]},
    )
    report = _run(path, 12.0)
    m = report["measurement"]
    assert report["status"] == "pass"
    assert report["input_hash"].startswith("sha256:")
    # The tap spans the subject's full height, so the true worst distance is
    # the horizontal gap from x=10 to the tap edge x=1.
    true = 9.0
    assert m["lower_bound_um"] <= true <= m["measured_max_distance_um"]
    assert m["error_bound_um"] < 0.01 * true + 4 * _DBU


def test_verdict_flips_at_threshold_within_bound(tmp_path):
    path = _write(
        tmp_path / "b.gds",
        {_SUBJECT: [_box(0, 0, 10, 2)], _TAP: [_box(-1, 0, 1, 2)]},
    )
    true = 9.0
    assert _run(path, true * 1.01 + 0.05)["status"] == "pass"
    failing = _run(path, true * 0.98)
    assert failing["status"] == "fail"
    assert failing["violations"][0]["definite"] is True
    assert failing["violations"][0]["kind"] == "too_far"
    assert failing["islands"][0]["worst_locations"]


def test_euclidean_not_manhattan_diagonal(tmp_path):
    # Tap box 0..10; subject 20..21 square. Farthest subject corner (21,21)
    # to the tap corner (10,10): Euclid 11*sqrt2 = 15.556, Manhattan 22.
    path = _write(
        tmp_path / "c.gds",
        {_SUBJECT: [_box(20, 20, 21, 21)], _TAP: [_box(0, 0, 10, 10)]},
    )
    assert _run(path, 15.7)["status"] == "pass"
    assert _run(path, 15.3)["status"] == "fail"
    # A Manhattan metric would need >= 22 to pass; Euclid passes far below it.
    assert _run(path, 18.0)["status"] == "pass"


def test_bracket_holds_on_failing_diagonal_offset_layout(tmp_path):
    # Small subject, tap far off on the diagonal: the farthest subject corner
    # (0,0) is hypot(100,100) = 141.421 um from the tap corner (100,100). A
    # failing run (max below that) must still bracket the true distance.
    path = _write(
        tmp_path / "diag.gds",
        {_SUBJECT: [_box(0, 0, 1, 1)], _TAP: [_box(100, 100, 101, 101)]},
    )
    true = math.hypot(100, 100)
    report = _run(path, 10.0)
    m = report["measurement"]
    assert report["status"] == "fail"
    assert m["lower_bound_um"] <= true <= m["measured_max_distance_um"]
    island = report["islands"][0]
    assert island["lower_bound_um"] <= true <= island["measured_max_distance_um"]


def test_tap_overlapping_subject_is_zero_distance(tmp_path):
    path = _write(
        tmp_path / "d.gds",
        {_SUBJECT: [_box(0, 0, 4, 4)], _TAP: [_box(-1, -1, 5, 5)]},
    )
    report = _run(path, 0.5)
    assert report["status"] == "pass"
    assert report["measurement"]["measured_max_distance_um"] == 0.0


def test_subject_with_hole(tmp_path):
    # Ring subject around a tap island in its hole: the far side of the ring
    # is the worst point.
    outer = kdb.Region(_box(0, 0, 20, 20)) - kdb.Region(_box(8, 8, 12, 12))
    layout = kdb.Layout()
    layout.dbu = _DBU
    top = layout.create_cell("TOP")
    for poly in outer.each():
        top.shapes(layout.layer(*_SUBJECT)).insert(poly)
    top.shapes(layout.layer(*_TAP)).insert(_box(9, 9, 11, 11))
    path = str(tmp_path / "e.gds")
    layout.write(path)
    far = math.hypot(9.0, 9.0)  # corner (0,0) to the tap corner (9,9)
    assert _run(path, far + 0.2)["status"] == "pass"
    assert _run(path, far - 0.5)["status"] == "fail"


def test_island_partition_tap_in_other_island_does_not_count(tmp_path):
    path = _write(
        tmp_path / "f.gds",
        {
            _WELL: [_box(0, 0, 10, 10), _box(30, 0, 40, 10)],
            _SUBJECT: [_box(1, 1, 9, 9), _box(31, 1, 39, 9)],
            _TAP: [_box(1, 1, 2, 2)],  # only in well A
        },
    )
    report = _run(path, 100.0, island="3/0")
    assert report["status"] == "fail"
    kinds = {v["island"]: v["kind"] for v in report["violations"]}
    assert list(kinds.values()) == ["no_tap"]
    statuses = sorted(e["status"] for e in report["islands"])
    assert statuses == ["fail", "pass"]
    # Without partitioning, the far tap would satisfy a generous bound.
    assert _run(path, 100.0)["status"] == "pass"


def test_island_without_subject_is_not_a_failure(tmp_path):
    path = _write(
        tmp_path / "g.gds",
        {
            _WELL: [_box(0, 0, 10, 10), _box(30, 0, 40, 10)],
            _SUBJECT: [_box(1, 1, 9, 9)],
            _TAP: [_box(1, 1, 2, 2)],
        },
    )
    report = _run(path, 20.0, island="3/0")
    assert report["status"] == "pass"
    assert sorted(e["status"] for e in report["islands"]) == ["no_subject", "pass"]


@pytest.mark.parametrize(
    ("layers", "reason"),
    [
        ({_TAP: [_box(0, 0, 1, 1)]}, "subject_empty"),
        ({_SUBJECT: [_box(0, 0, 1, 1)]}, "taps_empty"),
    ],
)
def test_empty_layers_are_unsupported_never_pass(tmp_path, layers, reason):
    path = _write(tmp_path / "h.gds", layers)
    report = _run(path, 5.0)
    assert report["status"] == "unsupported"
    assert report["reason"] == reason
    assert report["violations"] == []


def test_empty_island_expression_is_unsupported(tmp_path):
    path = _write(
        tmp_path / "i.gds",
        {_SUBJECT: [_box(0, 0, 1, 1)], _TAP: [_box(0, 0, 1, 1)]},
    )
    assert _run(path, 5.0, island="9/9")["reason"] == "island_empty"


def _net_layout(tmp_path):
    # Two taps; the left one is wired to VSS via metal1 (label VSS), the right
    # one to a different label, VDD.
    return _write(
        tmp_path / "n.gds",
        {
            _SUBJECT: [_box(0, 0, 30, 2)],
            _TAP: [_box(0, 0, 2, 2), _box(28, 0, 30, 2)],
            _M1: [_box(0, 0, 2, 2), _box(28, 0, 30, 2)],
        },
        texts={_LABEL: [(1, 1, "VSS"), (29, 1, "VDD")]},
    )


def _spec(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "stackup": [{"name": "m1", "layer": "10/0", "label_layer": "10/1"}],
                "tap_connect_to": "m1",
            }
        )
    )
    return str(spec)


def test_net_filter_counts_only_wired_taps(tmp_path):
    path = _net_layout(tmp_path)
    spec = _spec(tmp_path)
    # Any tap: worst distance is ~14 um (mid-span); with VSS only: ~28.
    assert _run(path, 15.0)["status"] == "pass"
    assert _run(path, 15.0, tap_nets=["VSS"], net_spec=spec)["status"] == "fail"
    assert _run(path, 29.0, tap_nets=["VSS"], net_spec=spec)["status"] == "pass"


def test_net_not_found_is_unsupported(tmp_path):
    path = _net_layout(tmp_path)
    report = _run(path, 99.0, tap_nets=["NOPE"], net_spec=_spec(tmp_path))
    assert report["status"] == "unsupported"
    assert report["reason"] == "net_not_found"


def test_net_filter_without_spec_is_unsupported(tmp_path):
    path = _net_layout(tmp_path)
    report = _run(path, 99.0, tap_nets=["VSS"])
    assert report["status"] == "unsupported"
    assert report["reason"] == "no_extraction"


def test_hierarchical_layout(tmp_path):
    layout = kdb.Layout()
    layout.dbu = _DBU
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(*_SUBJECT)).insert(_box(0, 0, 4, 4))
    child.shapes(layout.layer(*_TAP)).insert(_box(0, 0, 1, 1))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(_um(100), _um(100))))
    path = str(tmp_path / "hier.gds")
    layout.write(path)
    report = _run(path, math.hypot(3, 3) + 0.2)
    assert report["status"] == "pass"
    assert _run(path, 3.0)["status"] == "fail"


def test_polygon_sides_error_bound_is_documented_constant():
    assert 1 - math.cos(math.pi / POLYGON_SIDES) < 0.002


def test_bad_inputs_raise(tmp_path):
    path = _write(tmp_path / "x.gds", {_SUBJECT: [_box(0, 0, 1, 1)]})
    with pytest.raises(TapDistanceError):
        run_tap_distance(path, "1/0", "2/0", 0)
    with pytest.raises(TapDistanceError):
        run_tap_distance(str(tmp_path / "missing.gds"), "1/0", "2/0", 1.0)
    with pytest.raises(TapDistanceError):
        run_tap_distance(path, "1/0", "2/0", 1.0, top="NOPE")


# --- CLI ---------------------------------------------------------------------


def _cli(argv, capsys):
    code = main(argv)
    return code, capsys.readouterr()


def test_cli_exit_codes_and_envelope(tmp_path, capsys):
    path = _write(
        tmp_path / "cli.gds",
        {_SUBJECT: [_box(0, 0, 10, 2)], _TAP: [_box(-1, 0, 1, 2)]},
    )
    base = [
        "tap-distance",
        path,
        "--subject",
        "1/0",
        "--taps",
        "2/0",
        "--format",
        "json",
    ]
    code, out = _cli([*base, "--max-distance-um", "12"], capsys)
    assert code == 0
    data = json.loads(out.out)
    assert data["schema_version"] == 1 and data["status"] == "pass"

    code, out = _cli([*base, "--max-distance-um", "5"], capsys)
    assert code == 3
    assert json.loads(out.out)["status"] == "fail"

    code, out = _cli(
        [
            "tap-distance",
            path,
            "--subject",
            "1/0",
            "--taps",
            "9/9",
            "--max-distance-um",
            "5",
            "--format",
            "json",
        ],
        capsys,
    )
    assert code == 4
    assert json.loads(out.out)["status"] == "unsupported"

    code, out = _cli([*base, "--max-distance-um", "5", "--subject", "bad"], capsys)
    assert code == 1
    assert json.loads(out.err)["error"]


# --- one caller-supplied bound, whatever marker the stream draws (#10385) ---

_SKY130_DIFF = (65, 20)
_SKY130_TAP = (65, 44)
_SKY130_AREAID_LD = (81, 14)  # sky130's low-tap-density waiver marker


def _waiver_fixture(tmp_path, *, marker: bool) -> str:
    """A 1 x 1 um diffusion 8 to 9 um from the one tap, optionally under the
    marker that waives sky130's 6 um tap-to-diffusion rule."""
    layers = {
        _SKY130_DIFF: [_box(0, 0, 1, 1)],
        _SKY130_TAP: [_box(9, 0, 10, 1)],
    }
    if marker:
        layers[_SKY130_AREAID_LD] = [_box(-1, -1, 11, 2)]
    return _write(tmp_path / f"waiver_{int(marker)}.gds", layers)


@pytest.mark.parametrize("marker", [False, True], ids=["unmarked", "areaid_ld"])
def test_max_distance_applies_inside_a_drawn_waiver_marker(tmp_path, capsys, marker):
    path = _waiver_fixture(tmp_path, marker=marker)
    base = ["tap-distance", path, "--subject", "65/20", "--taps", "65/44"]
    base += ["--format", "json"]

    code, out = _cli([*base, "--max-distance-um", "6"], capsys)
    failed = json.loads(out.out)
    assert code == 3 and failed["status"] == "fail"
    assert [v["kind"] for v in failed["violations"]] == ["too_far"]

    code, out = _cli([*base, "--max-distance-um", "15"], capsys)
    passed = json.loads(out.out)
    assert code == 0 and passed["status"] == "pass"

    for report in (failed, passed):
        assert report["max_distance_scope"] == "all_subject_geometry"
        # 8 um edge gap and a 1 um wide subject: its far edge is 9 um away.
        measurement = report["measurement"]
        assert measurement["lower_bound_um"] <= 9.0
        assert 9.0 <= measurement["measured_max_distance_um"] < 9.1


def test_subject_expression_selects_marker_geometry_without_a_net_filter(tmp_path):
    plain = run_tap_distance(
        _waiver_fixture(tmp_path, marker=False), "65/20", "65/44", 6
    )
    marked_path = _waiver_fixture(tmp_path, marker=True)
    marked = run_tap_distance(marked_path, "65/20", "65/44", 6)
    same = ("status", "violation_count", "measurement", "max_distance_scope")
    assert {k: marked[k] for k in same} == {k: plain[k] for k in same}

    # A marker-selected bound is the caller's to state, in --subject.
    outside = run_tap_distance(marked_path, "65/20 - 81/14", "65/44", 6)
    assert outside["status"] == "unsupported"
    assert outside["reason"] == "subject_empty"
    assert outside["max_distance_scope"] == "all_subject_geometry"
    inside = run_tap_distance(marked_path, "65/20 & 81/14", "65/44", 15)
    assert inside["status"] == "pass"


@pytest.fixture
def near_far_layout(tmp_path):
    """Only the near diffusion and its tap lie inside the marker."""
    return _write(
        tmp_path / "scope.gds",
        {
            _SKY130_DIFF: [_box(0, 0, 1, 1), _box(20, 0, 21, 1)],
            _SKY130_TAP: [_box(2, 0, 3, 1)],
            _SKY130_AREAID_LD: [_box(-1, -1, 4, 2)],
        },
    )


_POLICY_LINE = (
    "max_distance_um: 6.0 (one limit for the subject remaining after any region "
    "and island filters, with no automatic marker override)"
)


@pytest.mark.parametrize(
    ("subject", "taps", "code", "expected"),
    [
        ("65/20", "65/44", 3, "status: fail"),
        # A marker an expression names is read: it selects what is measured.
        ("65/20 & 81/14", "65/44", 0, "status: pass"),
        ("65/20 - 81/14", "65/44", 3, "status: fail"),
        # Nothing is measured here, so the line must not say a limit was applied.
        ("65/20", "99/0", 4, "reason: taps_empty"),
    ],
    ids=["plain", "inside_marker", "outside_marker", "unsupported"],
)
def test_cli_text_states_the_configured_policy(
    near_far_layout, capsys, subject, taps, code, expected
):
    argv = ["tap-distance", near_far_layout, "--subject", subject, "--taps", taps]
    got, out = _cli([*argv, "--max-distance-um", "6", "--format", "text"], capsys)
    assert got == code and expected in out.out
    assert _POLICY_LINE in out.out
    assert "marker layer is read" not in out.out and "applied" not in out.out


@pytest.mark.parametrize(
    ("options", "island", "region", "status", "code", "worst_um"),
    [
        ([], None, None, "fail", 3, 18.0),
        (["--island", "81/14"], "81/14", None, "pass", 0, 2.0),
        (["--region", "[-1,-1,4,2]"], None, [-1, -1, 4, 2], "pass", 0, 2.0),
        (
            ["--region", "[-1,-1,4,2]", "--island", "81/14"],
            "81/14",
            [-1, -1, 4, 2],
            "pass",
            0,
            2.0,
        ),
    ],
    ids=["unfiltered", "island", "region", "region_and_island"],
)
def test_cli_reports_scope_of_near_and_far_subject(
    near_far_layout, capsys, options, island, region, status, code, worst_um
):
    argv = ["tap-distance", near_far_layout, "--subject", "65/20", "--taps", "65/44"]
    argv += ["--max-distance-um", "6", *options]
    got, out = _cli([*argv, "--format", "json"], capsys)
    report = json.loads(out.out)
    assert (got, report["status"]) == (code, status)
    assert report["max_distance_scope"] == "all_subject_geometry"
    assert report["island"] == island
    assert report["region_um"] == region
    measurement = report["measurement"]
    upper_um = measurement["measured_max_distance_um"]
    assert measurement["lower_bound_um"] <= worst_um <= upper_um < worst_um + 0.1

    got, out = _cli([*argv, "--format", "text"], capsys)
    assert got == code
    lines = out.out.splitlines()
    assert f"status: {status}" in lines
    if island:
        assert "island: 81/14" in lines
    if region:
        assert "region_um: [-1.0, -1.0, 4.0, 2.0]" in lines
    assert _POLICY_LINE in lines


def test_cli_help_states_the_configured_policy(capsys):
    with pytest.raises(SystemExit):
        main(["tap-distance", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "subject remaining after any --region and --island filters" in help_text
    assert "including geometry in sky130 areaid.ld (81/14)" in help_text
    assert "No marker layer overrides it automatically" in help_text

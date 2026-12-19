"""``ring:<layer>/<datatype>.inner.<edge>`` lease selectors (issue #8992).

#8991's selectors reach child-instance and top-bbox edges only, so a lease
could not hold the clearance between a child and the *inside* of a top-level
perimeter ring. The main fixture is ``test_economy_leases._make_lease_layout``:
a 404 x 104 um ``TOP`` whose 4 um ring on 1/0 leaves a hole of x = 4..400 um
and y = 4..100 um, with children ``A[0]`` (x = 4..104 um) and ``C[0]``
(x = 300..400 um) touching the hole's left and right edges.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.economy import EconomyError, economy_report
from test_economy_leases import _block, _leases, _make_lease_layout

DBU = 0.001

RING_A = {
    "name": "ring|A",
    "between": ["ring:1/0.inner.left", "A[0].left"],
    "min_um": 0,
}


def _box(left, bottom, right, top):
    return kdb.Region(kdb.Box(left, bottom, right, top))


def _make_ring_layout(path, outer, inner, bars):
    """A ``TOP`` holding one non-square ring on 1/0, drawn either as four
    abutting boxes (``bars``) or as a single polygon with a hole."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    shapes = top.shapes(layout.layer(1, 0))
    if bars:
        left, bottom, right, top_um = outer
        ileft, ibottom, iright, itop = inner
        for box in (
            (left, bottom, right, ibottom),
            (left, itop, right, top_um),
            (left, ibottom, ileft, itop),
            (iright, ibottom, right, itop),
        ):
            shapes.insert(kdb.Box(*box))
    else:
        shapes.insert(_box(*outer) - _box(*inner))
    layout.write(str(path))
    return str(path)


def _make_ring_error_layout(path):
    """A ``TOP`` where, per layer: 2/0 is drawn only in child ``KID`` (the
    layer exists, the top cell has nothing on it); 3/0 is one solid box; 4/0
    is two separate rings; 5/0 is one polygon with two holes; 6/0 is a ring
    with a notch that opens its hole to the outside."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    kid = layout.create_cell("KID")
    kid.shapes(layout.layer(2, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    top.insert(kdb.CellInstArray(kid.cell_index(), kdb.Trans(0, 0)))
    top.shapes(layout.layer(3, 0)).insert(kdb.Box(0, 0, 10000, 10000))
    two = top.shapes(layout.layer(4, 0))
    two.insert(_box(0, 0, 100, 100) - _box(10, 10, 90, 90))
    two.insert(_box(200, 0, 300, 100) - _box(210, 10, 290, 90))
    top.shapes(layout.layer(5, 0)).insert(
        _box(0, 0, 300, 100) - _box(20, 20, 80, 80) - _box(160, 20, 240, 80)
    )
    top.shapes(layout.layer(6, 0)).insert(
        _box(0, 0, 100, 100) - _box(10, 10, 90, 90) - _box(85, 40, 120, 60)
    )
    layout.write(str(path))
    return str(path)


def test_ring_inner_edges_on_the_issue_fixture(tmp_path):
    """Expected values come from the fixture's own coordinates: the 4 um bars
    inside the 404 x 104 um TOP bound the hole at x = 4..400 um and
    y = 4..100 um; A[0] sits at x = 4..104 um and y = 4..104 um, C[0] at
    x = 300..400 um."""
    gds = _make_lease_layout(tmp_path / "top.gds")
    a_left = a_bottom = 4000
    c_right = 300000 + 100000
    inner_left, inner_right = 4000, 404000 - 4000
    inner_bottom, inner_top = 4000, 104000 - 4000
    leases = _leases(
        tmp_path,
        [
            RING_A,
            {
                "name": "C|ring",
                "between": ["C[0].right", "ring:1/0.inner.right"],
                "min_um": 0,
            },
            {
                "name": "ring|A_bottom",
                "between": ["ring:1/0.inner.bottom", "A[0].bottom"],
                "max_um": 0,
            },
            {
                "name": "hole",
                "between": ["ring:1/0.inner.left", "ring:1/0.inner.right"],
                "min_um": 390,
            },
            {
                "name": "hole_height",
                "between": ["ring:1/0.inner.bottom", "ring:1/0.inner.top"],
                "min_um": 90,
            },
        ],
    )
    block = _block(gds, leases)
    assert [row["measured_um"] for row in block["leases"]] == [
        (a_left - inner_left) * DBU,
        (inner_right - c_right) * DBU,
        (a_bottom - inner_bottom) * DBU,
        (inner_right - inner_left) * DBU,
        (inner_top - inner_bottom) * DBU,
    ]
    assert [row["status"] for row in block["leases"]] == ["pass"] * 5
    assert block["leases"][0]["between"] == ["ring:1/0.inner.left", "A[0].left"]
    assert block["leases"][1]["between"] == ["C[0].right", "ring:1/0.inner.right"]
    assert block["status"] == "pass"


@pytest.mark.parametrize(
    "kwargs",
    [{}, {"attribute": True}, {"attribute": True, "flatten_wrappers": True}],
)
def test_ring_selector_needs_nothing_from_attribute(tmp_path, kwargs):
    gds = _make_lease_layout(tmp_path / "top.gds")
    row = _block(gds, _leases(tmp_path, [RING_A]), **kwargs)["leases"][0]
    assert (row["between"], row["measured_um"], row["status"]) == (
        ["ring:1/0.inner.left", "A[0].left"],
        0.0,
        "pass",
    )


@pytest.mark.parametrize("bars", [True, False])
def test_bars_and_single_polygon_rings_agree(tmp_path, bars):
    outer, inner = (0, 0, 500000, 200000), (6000, 3000, 480000, 190000)
    gds = _make_ring_layout(tmp_path / "ring.gds", outer, inner, bars)
    left, bottom, right, top = inner
    leases = _leases(
        tmp_path,
        [
            {
                "name": "hole_width",
                "between": ["ring:1/0.inner.left", "ring:1/0.inner.right"],
                "min_um": 1,
            },
            {
                "name": "hole_height",
                "between": ["ring:1/0.inner.bottom", "ring:1/0.inner.top"],
                "min_um": 1,
            },
            {
                "name": "left_wall",
                "between": ["bbox.left", "ring:1/0.inner.left"],
                "max_um": 6,
            },
            {
                "name": "top_wall",
                "between": ["ring:1/0.inner.top", "bbox.top"],
                "max_um": 10,
            },
        ],
    )
    block = _block(gds, leases)
    assert [row["measured_um"] for row in block["leases"]] == [
        (right - left) * DBU,
        (top - bottom) * DBU,
        (left - outer[0]) * DBU,
        (outer[3] - top) * DBU,
    ]
    assert block["status"] == "pass"


def test_what_if_moves_the_instance_but_not_the_ring(tmp_path):
    gds = _make_lease_layout(tmp_path / "top.gds")
    tight = {"name": "ring|A", "between": RING_A["between"], "max_um": 0}
    leases = _leases(tmp_path, [tight])
    assert _block(gds, leases)["leases"][0]["measured_um"] == 0.0
    moves = tmp_path / "moves.json"
    moves.write_text(json.dumps({"moves": [{"instance": "A", "dx_um": 2}]}))
    row = _block(gds, leases, what_if=str(moves))["leases"][0]
    assert (row["measured_um"], row["status"]) == (2.0, "above_max")


def test_cli_text_echoes_the_ring_selector_as_written(tmp_path, capsys):
    gds = _make_lease_layout(tmp_path / "top.gds")
    leases = _leases(tmp_path, [RING_A])
    assert main(["economy", gds, "--leases", leases]) == 0
    out = capsys.readouterr().out
    assert (
        "  ring|A: ring:1/0.inner.left -> A[0].left  measured=0.000 um  [min=0]  pass"
        in out
    )
    assert main(["economy", gds, "--leases", leases, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["leases"]["leases"][0]["between"] == [
        "ring:1/0.inner.left",
        "A[0].left",
    ]


def test_dotted_cell_name_still_resolves(tmp_path):
    layout = kdb.Layout()
    layout.dbu = DBU
    li = layout.layer(1, 0)
    left = layout.create_cell("OTA.v2")
    left.shapes(li).insert(kdb.Box(0, 0, 1000, 1000))
    right = layout.create_cell("ring:guard")
    right.shapes(li).insert(kdb.Box(0, 0, 1000, 1000))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(left.cell_index(), kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(right.cell_index(), kdb.Trans(5000, 0)))
    gds = str(tmp_path / "dots.gds")
    layout.write(gds)
    leases = _leases(
        tmp_path,
        [
            {
                "name": "gap",
                "between": ["OTA.v2[0].right", "ring:guard[0].left"],
                "min_um": 4,
            }
        ],
    )
    block = _block(gds, leases)
    assert (block["leases"][0]["measured_um"], block["status"]) == (4.0, "pass")


def test_ring_on_reserved_annotation_layer_is_honoured(tmp_path):
    """A selector names its layer explicitly, so a ring on a reserved
    annotation layer -- excluded from the report's own geometry metrics --
    still resolves."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    hole = (4000, 4000, 100000, 100000)
    top.shapes(layout.layer(994, 0)).insert(_box(0, 0, 104000, 104000) - _box(*hole))
    child = layout.create_cell("KID")
    child.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 80000, 80000))
    top.insert(
        kdb.CellInstArray(child.cell_index(), kdb.Trans(hole[0] + 2000, hole[1]))
    )
    gds = str(tmp_path / "annot.gds")
    layout.write(gds)
    leases = _leases(
        tmp_path,
        [
            {
                "name": "ring|KID",
                "between": ["ring:994/0.inner.left", "KID[0].left"],
                "max_um": 2,
            }
        ],
    )
    report = economy_report(gds, leases=leases)
    assert report["annotation_layers_excluded"] == ["994/0"]
    assert (
        report["leases"]["leases"][0]["measured_um"],
        report["leases"]["status"],
    ) == (
        2.0,
        "pass",
    )


_NEED = "needs exactly one polygon with exactly one hole on layer"


@pytest.mark.parametrize(
    "selector, message",
    [
        ("ring:8/0.inner.left", "names layer 8/0, which the layout does not have"),
        (
            "ring:2147483648/0.inner.left",
            "names layer 2147483648/0, which the layout does not have",
        ),
        ("ring:2/0.inner.left", f"{_NEED} 2/0 in top cell 'TOP'; found 0 polygons"),
        (
            "ring:3/0.inner.top",
            f"{_NEED} 3/0 in top cell 'TOP'; found a polygon with no holes",
        ),
        ("ring:4/0.inner.right", f"{_NEED} 4/0 in top cell 'TOP'; found 2 polygons"),
        (
            "ring:5/0.inner.bottom",
            f"{_NEED} 5/0 in top cell 'TOP'; found a polygon with 2 holes",
        ),
        (
            "ring:6/0.inner.left",
            f"{_NEED} 6/0 in top cell 'TOP'; found a polygon with no holes",
        ),
    ],
)
def test_unresolvable_ring_names_the_lease(tmp_path, capsys, selector, message):
    gds = _make_ring_error_layout(tmp_path / "err.gds")
    other = "bbox.top" if selector.endswith((".top", ".bottom")) else "bbox.right"
    lease = {"name": "L", "between": [selector, other], "max_um": 1}
    leases = _leases(tmp_path, [lease])
    expected = f"lease 'L' (leases[0]): selector '{selector}' {message}"
    with pytest.raises(EconomyError) as excinfo:
        economy_report(gds, leases=leases)
    assert expected in str(excinfo.value)

    argv = ["economy", gds, "--leases", leases]
    assert main(argv + ["--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["message"].startswith(expected)
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert expected in captured.err


_HINT = "; to select a ring's inner edge, write ring:<layer>/<datatype>.inner.<edge>"


@pytest.mark.parametrize(
    "selector, message, hinted",
    [
        ("ring:1/0.inner.middle", "has an unknown edge 'middle'", False),
        ("ring:1/0.inner", "has an unknown edge 'inner'", False),
        ("ring:1/0.inner.left.extra", "has an unknown edge 'extra'", False),
        ("ring:1/0.left", "selector 'ring:1/0.left' matches no instance", True),
        ("ring:.inner.left", "matches no instance", True),
        ("ring:1.inner.left", "matches no instance", True),
        ("ring:1/0.inner..left", "matches no instance", True),
        ("ring:-1/0.inner.left", "matches no instance", True),
        ("ring:1/0/0.inner.left", "matches no instance", True),
        ("NOPE.left", "selector 'NOPE.left' matches no instance", False),
    ],
)
def test_malformed_ring_text_is_an_error(tmp_path, capsys, selector, message, hinted):
    """A ring selector is recognised by its whole form, so a mistyped one
    falls through to the unchanged instance grammar and fails there; only a
    text that begins with ``ring:`` is pointed at the ring form."""
    gds = _make_lease_layout(tmp_path / "top.gds")
    lease = {"name": "L", "between": [selector, "bbox.right"], "max_um": 1}
    argv = ["economy", gds, "--leases", _leases(tmp_path, [lease])]
    assert main(argv + ["--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]["message"]
    assert error.startswith("lease 'L' (leases[0])")
    assert repr(selector) in error
    assert message in error
    assert (_HINT in error) is hinted


def test_ring_selector_on_mixed_axis_pair_is_rejected(tmp_path, capsys):
    gds = _make_lease_layout(tmp_path / "top.gds")
    lease = {"name": "L", "between": ["ring:1/0.inner.left", "bbox.top"]}
    argv = ["economy", gds, "--leases", _leases(tmp_path, [lease])]
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        "'ring:1/0.inner.left' and 'bbox.top' are not on the same axis" in captured.err
    )

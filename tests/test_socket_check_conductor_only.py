"""``pins[].conductor_only`` in ``klt socket-check``: an entry that marks
drawn conductor and has no label at its position (issue #10916).

A supply on a long rail needs a second ``pins[]`` entry for ``klt
lef-abstract`` to write that rail as a second ``PORT`` of the supply ``PIN``.
``klt socket-check`` graded every entry by its text label, so the entry
failed ``pins`` although ``lef-abstract`` drew it. With ``conductor_only:
true`` the ``pins`` check instead requires a drawn polygon containing the
entry's point, and the ``power_ports`` label gate is skipped for the entry.

Fixtures mirror the issue's reproduction: a 100x10 um ``block`` with a
``VDD`` label on 36/10 over a Metal2 strap, and a Metal3 rail (42/0) across
the block. The ``power_ports`` side lives in
``test_socket_check_conductor_only_power_ports.py`` and the ``klt
lef-abstract`` side in ``test_lef_abstract_conductor_only.py``.
"""

from __future__ import annotations

import json

import jsonschema
import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.socket_check import SocketCheckError, run_socket_check
from test_socket_check import _load_schema, _write_layout, _write_socket

DBU = 0.001
M2, M2_LABEL, M3 = (36, 0), (36, 10), (42, 0)
STRAP = (0.0, 0.0, 0.42, 10.0)
RAIL = (0.0, 4.79, 100.0, 5.21)
LABEL_AT = (0.21, 5.0)
BLOCK_OUTLINE = (0.0, 0.0, 100.0, 10.0)

#: A 100x10 um polygon whose bbox covers the whole outline but whose
#: top-right quadrant (x > 50, y > 5) is not drawn.
NOTCHED = [
    kdb.Point(x, y)
    for x, y in (
        (0, 0),
        (100000, 0),
        (100000, 5000),
        (50000, 5000),
        (50000, 10000),
        (0, 10000),
    )
]


def _dbu(um: float) -> int:
    return round(um / DBU)


def _box(rect: tuple[float, float, float, float]) -> kdb.Box:
    x0, y0, x1, y1 = rect
    return kdb.Box(_dbu(x0), _dbu(y0), _dbu(x1), _dbu(y1))


def _centre(rect: tuple[float, float, float, float]) -> tuple[float, float]:
    return (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2


def _block(drawn=(), *, texts=(), vdd_label=True) -> kdb.Layout:
    """A layout whose only text is the ``VDD`` label on ``M2_LABEL``, unless
    ``texts`` (``(text, layer, (x, y))``) replaces it."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("block")
    for layer, shape in drawn:
        top.shapes(layout.layer(*layer)).insert(shape)
    if vdd_label:
        texts = [("VDD", M2_LABEL, LABEL_AT), *texts]
    for text, layer, (x, y) in texts:
        top.shapes(layout.layer(*layer)).insert(
            kdb.Text(text, kdb.Trans(kdb.Vector(_dbu(x), _dbu(y))))
        )
    return layout


def _repro_layout() -> kdb.Layout:
    return _block([(M2, _box(STRAP)), (M3, _box(RAIL))])


def _label_pin(**extra) -> dict:
    pin = {
        "name": "VDD",
        "layer": list(M2_LABEL),
        "x": LABEL_AT[0],
        "y": LABEL_AT[1],
        "direction": "INOUT",
        "use": "POWER",
    }
    pin.update(extra)
    return pin


def _rail_pin(x=50.0, y=5.0, layer=M3, **extra) -> dict:
    """A second VDD landing on the rail, as an ordinary (labelled) entry."""
    pin = {
        "name": "VDD",
        "layer": list(layer),
        "x": x,
        "y": y,
        "direction": "INOUT",
        "use": "POWER",
    }
    pin.update(extra)
    return pin


def _conductor_pin(x=50.0, y=5.0, layer=M3, **extra) -> dict:
    """The same landing marked as drawn conductor -- the flag under test."""
    return _rail_pin(x, y, layer, **{**extra, "conductor_only": True})


def _descriptor(pins=None, outline=BLOCK_OUTLINE, **extra) -> dict:
    x0, y0, x1, y1 = outline
    descriptor = {
        "schema": "klt.socket/1",
        "name": "block",
        "outline": {"x0": x0, "y0": y0, "x1": x1, "y1": y1},
        "pins": [_label_pin(), _conductor_pin()] if pins is None else pins,
    }
    descriptor.update(extra)
    return descriptor


def _run(tmp_path, layout=None, **descriptor) -> dict:
    layout_path = _write_layout(
        layout if layout is not None else _repro_layout(), tmp_path
    )
    socket_path = _write_socket(_descriptor(**descriptor), tmp_path)
    return run_socket_check(layout_path, socket_path)


def _check(report: dict, name: str) -> dict:
    return next(c for c in report["checks"] if c["name"] == name)


def _pins_reasons(report: dict) -> list[str]:
    """The ``pins`` check's violations, by reason. Every fixture's labelled
    entry passes, so each reason is a ``conductor_only`` entry's."""
    return [v["reason"] for v in _check(report, "pins")["violations"]]


NO_DRAWN = ["no_drawn_geometry"]


def _cli(tmp_path, capsys, **descriptor) -> tuple[int, dict]:
    exit_code = main(
        [
            "socket-check",
            _write_layout(_repro_layout(), tmp_path),
            "--socket",
            _write_socket(_descriptor(**descriptor), tmp_path),
            "--top",
            "block",
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    return exit_code, json.loads(captured.out or captured.err)


# ---------------------------------------------------------------------------
# the issue's reproduction
# ---------------------------------------------------------------------------


def test_issue_reproduction_passes_socket_check(tmp_path):
    report = _run(tmp_path)

    assert report["status"] == "pass", _check(report, "pins")
    assert _check(report, "pins")["violations"] == []


def test_without_the_flag_the_rail_entry_still_fails_as_a_label(tmp_path):
    """The reported friction, unchanged for a descriptor without the flag:
    the rail entry is graded by its text and lands on ``wrong_layer``."""
    report = _run(tmp_path, pins=[_label_pin(), _rail_pin()])

    assert report["status"] == "fail"
    (violation,) = _check(report, "pins")["violations"]
    assert violation["reason"] == "wrong_layer"
    assert violation["expected"]["layer"] == "42/0"
    assert "conductor_only" not in violation["expected"]


def test_cli_reproduction_exits_0(tmp_path, capsys):
    exit_code, payload = _cli(tmp_path, capsys)

    assert exit_code == 0
    assert payload["status"] == "pass"


def test_cli_no_drawn_geometry_exits_3(tmp_path, capsys):
    exit_code, payload = _cli(
        tmp_path, capsys, pins=[_label_pin(), _conductor_pin(50.0, 8.0)]
    )

    assert exit_code == 3
    assert payload["status"] == "fail"
    (violation,) = _check(payload, "pins")["violations"]
    assert violation["reason"] == "no_drawn_geometry"


# ---------------------------------------------------------------------------
# the pins check: a polygon on the entry's conductor layers contains the point
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "x", "y", "drawn"),
    [
        ("inside", 50.0, 5.0, True),
        ("on the bottom edge", 50.0, RAIL[1], True),
        ("on the top edge", 50.0, RAIL[3], True),
        ("on the outline's corner", 100.0, RAIL[3], True),
        ("1 nm outside", 50.0, 5.211, False),
        ("well outside", 50.0, 8.0, False),
    ],
)
def test_conductor_only_needs_a_polygon_on_its_layer_containing_the_point(
    tmp_path, case, x, y, drawn
):
    report = _run(tmp_path, pins=[_label_pin(), _conductor_pin(x, y)])

    assert _pins_reasons(report) == ([] if drawn else NO_DRAWN)
    assert report["status"] == ("pass" if drawn else "fail")


def test_another_layers_metal_under_the_point_does_not_count(tmp_path):
    """The strap (Metal2) is under (0.21, 5.0); the entry is declared on
    Metal3, which is not drawn there."""
    layout = _block([(M2, _box(STRAP))])

    report = _run(
        tmp_path, layout=layout, pins=[_label_pin(), _conductor_pin(0.21, 5.0)]
    )

    assert _pins_reasons(report) == NO_DRAWN


def test_conductor_drawn_in_a_child_cell_is_placed_before_the_test(tmp_path):
    """The rail is drawn in a child cell placed 2 um up: the entry's point is
    in top-cell coordinates, like every descriptor position."""
    layout = _block()
    rail = layout.create_cell("rail")
    rail.shapes(layout.layer(*M3)).insert(_box(RAIL))
    layout.cell("block").insert(
        kdb.CellInstArray(rail.cell_index(), kdb.Trans(kdb.Vector(0, _dbu(2.0))))
    )

    placed = _run(
        tmp_path, layout=layout, pins=[_label_pin(), _conductor_pin(50.0, 7.0)]
    )
    unplaced = _run(
        tmp_path, layout=layout, pins=[_label_pin(), _conductor_pin(50.0, 5.0)]
    )

    assert _pins_reasons(placed) == []
    assert _pins_reasons(unplaced) == NO_DRAWN


@pytest.mark.parametrize(
    ("case", "x", "y", "drawn"),
    [
        ("inside the bbox, in the notch", 75.0, 7.5, False),
        ("in the drawn arm", 25.0, 7.5, True),
        ("on the notch's inner edge", 50.0, 7.5, True),
    ],
)
def test_conductor_only_tests_the_polygon_itself_not_its_bbox(
    tmp_path, case, x, y, drawn
):
    layout = _block([(M3, kdb.Polygon(NOTCHED))])

    report = _run(tmp_path, layout=layout, pins=[_label_pin(), _conductor_pin(x, y)])

    assert _pins_reasons(report) == ([] if drawn else NO_DRAWN)


@pytest.mark.parametrize(
    ("case", "extra", "drawn"),
    [
        ("a sibling datatype", {}, True),
        ("an explicit metal_layer", {"metal_layer": [34, 0]}, True),
        ("nothing on an explicit metal_layer", {"metal_layer": [34, 3]}, False),
    ],
)
def test_conductor_only_searches_the_power_ports_layers(tmp_path, case, extra, drawn):
    """A rail drawn on 34/0 and an entry declared on the label datatype
    34/10: the conductor is looked up on ``layer`` then its sibling
    datatypes, or on ``metal_layer`` alone when one is declared."""
    layout = _block([((34, 0), _box(RAIL))])

    report = _run(
        tmp_path,
        layout=layout,
        pins=[_label_pin(), _conductor_pin(50.0, 5.0, (34, 10), **extra)],
    )

    assert _pins_reasons(report) == ([] if drawn else NO_DRAWN)


def test_no_drawn_geometry_violation_shape(tmp_path):
    report = _run(tmp_path, pins=[_label_pin(), _conductor_pin(50.0, 8.0)])

    assert _check(report, "pins")["violations"] == [
        {
            "pin": "VDD",
            "reason": "no_drawn_geometry",
            "expected": {
                "layer": "42/0",
                "x_um": 50.0,
                "y_um": 8.0,
                "tolerance_um": 0.0,
                "conductor_only": True,
            },
            "actual": [],
        }
    ]


@pytest.mark.parametrize("tolerance", [0, 0.0, None], ids=["0", "0.0", "null"])
def test_zero_or_null_tolerance_is_accepted(tmp_path, tolerance):
    report = _run(tmp_path, pins=[_label_pin(), _conductor_pin(tolerance_um=tolerance)])

    assert report["status"] == "pass", _check(report, "pins")


# ---------------------------------------------------------------------------
# validation: every refusal is a descriptor error, never a check result
# ---------------------------------------------------------------------------

#: ``(case, fields set on the rail entry, text of the error)``. Each row
#: spells the whole override: the helper above would force a well-formed
#: flag back on, which is exactly what the first three rows must not get.
REFUSALS = [
    ("a string", {"conductor_only": "true"}, "must be a boolean"),
    ("a number", {"conductor_only": 1}, "must be a boolean"),
    ("a list", {"conductor_only": []}, "must be a boolean"),
    ("a label", {"conductor_only": True, "label": "VDD"}, "label"),
    ("a tolerance", {"conductor_only": True, "tolerance_um": 0.01}, "tolerance_um"),
    (
        "a metal_layer on another GDS layer",
        {"conductor_only": True, "metal_layer": [36, 0]},
        "metal_layer",
    ),
]


@pytest.mark.parametrize(
    ("case", "fields", "message"), REFUSALS, ids=[row[0] for row in REFUSALS]
)
def test_invalid_conductor_only_is_a_descriptor_error(tmp_path, case, fields, message):
    with pytest.raises(SocketCheckError, match=r"pins\[1\]\.conductor_only") as excinfo:
        _run(tmp_path, pins=[_label_pin(), _rail_pin(**fields)])

    assert message in str(excinfo.value)


def test_metal_layer_on_the_same_gds_layer_number_is_accepted(tmp_path):
    report = _run(
        tmp_path,
        layout=_block([((34, 0), _box(RAIL))]),
        pins=[
            _label_pin(),
            _conductor_pin(50.0, 5.0, (34, 10), metal_layer=[34, 0]),
        ],
    )

    assert report["status"] == "pass", _check(report, "pins")


@pytest.mark.parametrize(
    ("case", "pins"),
    [
        ("the only entry of its name", [_conductor_pin()]),
        ("no labelled entry of that name", [_label_pin(name="vdd"), _conductor_pin()]),
        (
            "only conductor_only entries of that name",
            [_conductor_pin(), _conductor_pin(60.0)],
        ),
    ],
)
def test_conductor_only_needs_a_labelled_entry_of_the_same_name(tmp_path, case, pins):
    with pytest.raises(SocketCheckError, match=r"pins\[\d\]\.conductor_only.*'VDD'"):
        _run(tmp_path, pins=pins)


def test_cli_refusal_is_an_application_error_not_a_check_result(tmp_path, capsys):
    exit_code, payload = _cli(
        tmp_path, capsys, pins=[_label_pin(), _conductor_pin(label="VDD")]
    )

    assert exit_code == 1
    assert payload["error"]["command"] == "socket-check"
    assert "pins[1].conductor_only" in payload["error"]["message"]
    assert "checks" not in payload


@pytest.mark.parametrize("value", [None, False], ids=["null", "false"])
def test_null_and_false_behave_as_omitted(tmp_path, value):
    """A restated label entry with the flag off reports exactly what an
    entry without the field reports."""
    flagged = _rail_pin(*LABEL_AT, M2_LABEL, conductor_only=value)

    report = _run(tmp_path, pins=[_label_pin(), flagged])

    assert report == _run(tmp_path, pins=[_label_pin(), _rail_pin(*LABEL_AT, M2_LABEL)])
    assert report["status"] == "pass"


def test_schema_accepts_the_flag_and_rejects_a_non_boolean():
    jsonschema.validate(instance=_descriptor(), schema=_load_schema())

    broken = _descriptor()
    broken["pins"][1]["conductor_only"] = "yes"
    with pytest.raises(jsonschema.exceptions.ValidationError):
        jsonschema.validate(instance=broken, schema=_load_schema())

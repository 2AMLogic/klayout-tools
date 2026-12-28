"""`power_ports` facts on a PDK that splits a routing layer's drawing and
label datatypes (issue #9154).

``klt socket-check`` takes no PDK, so it cannot map a pin's declared label
datatype back to a LEF layer the way ``klt lef-abstract`` does. Before #9154
a supply pin declared on the label datatype came back ``geometry_source:
"none"`` -- a ``no_drawn_geometry`` violation against a drawn strap --
unless the descriptor spelled out ``metal_layer``. Now the conductor is
looked up on the declared layer first and then on the other datatypes of
the same GDS layer number, and the fact records where it was found in
``metal_layer_source``.

Fixtures mirror the issue's reproduction: a strap on `N/0`, its `VDD` text
on `N/10`, a descriptor pin declared on `[N, 10]` with no ``metal_layer``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.socket_check import run_socket_check
from test_socket_check import (
    MET1,
    MET1_LABEL,
    _basic_descriptor,
    _supply_descriptor,
    _supply_layout,
    _write_layout,
    _write_socket,
)

#: A routing layer that splits its purposes across datatypes (the gf180mcu
#: `Metal1` convention: drawing on 34/0, pin/label on 34/10).
STRAP = 34
DRAWING = (STRAP, 0)
LABEL = (STRAP, 10)

#: Touches the left outline edge: an edge-accessible port.
VDD_BOX = (0.0, 4.0, 1.0, 5.0)
#: Covers the label point but stays interior: not an edge-accessible port.
STRIPE = (0.4, 4.4, 5.0, 4.6)
VSS_BOX = (9.0, 4.0, 10.0, 5.0)

NO_DRAWN = {"pin": "VDD", "reason": "no_drawn_geometry", "use": "POWER"}


def _dbu(um: float) -> int:
    return round(um * 1000)


def _split_layout(
    vdd_boxes: dict[int, tuple[float, float, float, float]] | None = None,
) -> kdb.Layout:
    """A 10x10 um block: VDD's strap on ``{datatype: box}`` of GDS layer
    `STRAP` (default: one outline-touching box on the drawing datatype) and
    its ``VDD`` text on `LABEL` over that box's centre. VSS is drawn and
    labelled on MET1, the single-datatype convention."""
    boxes = {DRAWING[1]: VDD_BOX} if vdd_boxes is None else vdd_boxes
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for datatype, (x0, y0, x1, y1) in boxes.items():
        top.shapes(layout.layer(STRAP, datatype)).insert(
            kdb.Box(_dbu(x0), _dbu(y0), _dbu(x1), _dbu(y1))
        )
    label = kdb.Trans(kdb.Vector(_dbu(0.5), _dbu(4.5)))
    top.shapes(layout.layer(*LABEL)).insert(kdb.Text("VDD", label))
    x0, y0, x1, y1 = VSS_BOX
    top.shapes(layout.layer(*MET1)).insert(
        kdb.Box(_dbu(x0), _dbu(y0), _dbu(x1), _dbu(y1))
    )
    top.shapes(layout.layer(*MET1)).insert(
        kdb.Text("VSS", kdb.Trans(kdb.Vector(_dbu(9.5), _dbu(4.5))))
    )
    return layout


def _split_descriptor(
    *, vdd: dict | None = None, power_ports: dict | None = None
) -> dict:
    """VDD declared on `LABEL` -- with no ``metal_layer`` unless ``vdd`` adds
    one -- and VSS on MET1. The `power_ports` check is requested only when
    ``power_ports`` gives its parameters (``{}`` for the defaults)."""
    vdd_pin = {"name": "VDD", "layer": list(LABEL), "x": 0.5, "y": 4.5, "use": "POWER"}
    vdd_pin.update(vdd or {})
    vss_pin = {"name": "VSS", "layer": list(MET1), "x": 9.5, "y": 4.5, "use": "GROUND"}
    return _basic_descriptor(
        pins=[vdd_pin, vss_pin],
        reserved_layers=[],
        budgets=[],
        power_ports=power_ports,
    )


def _run(tmp_path, layout: kdb.Layout | None = None, **descriptor) -> dict:
    return run_socket_check(
        _write_layout(layout if layout is not None else _split_layout(), tmp_path),
        _write_socket(_split_descriptor(**descriptor), tmp_path),
    )


def _check(report: dict) -> dict:
    return next(c for c in report["checks"] if c["name"] == "power_ports")


def _vdd(report: dict) -> dict:
    return next(p for p in report["power_ports"]["ports"] if p["name"] == "VDD")


# ---------------------------------------------------------------------------
# the issue's reproduction
# ---------------------------------------------------------------------------


def test_label_datatype_pin_finds_conductor_on_the_drawing_datatype(tmp_path):
    """Strap on 34/0, `VDD` text on 34/10, the pin declared on `[34, 10]`
    with no `metal_layer`, and a `power_ports` object requesting the check:
    the strap is drawn and edge-accessible."""
    report = _run(tmp_path, power_ports={})

    assert report["status"] == "pass", _check(report)
    assert _check(report)["violations"] == []
    vdd = _vdd(report)
    assert vdd["layer"] == "34/10"
    assert vdd["metal_layer"] == "34/0"
    assert vdd["metal_layer_source"] == "sibling_datatype"
    assert vdd["geometry_source"] == "drawn"
    assert vdd["bbox_um"] == {"x0": 0.0, "y0": 4.0, "x1": 1.0, "y1": 5.0}
    assert vdd["edge_distance_um"] == {
        "left": 0.0,
        "bottom": 4.0,
        "right": 9.0,
        "top": 5.0,
    }
    assert vdd["channel_clear"]["left"] is True


def test_sky130_label_over_conductor_needs_no_metal_layer(tmp_path):
    """Labels on 68/5 over conductor on 68/20 -- the convention the older
    fixture spells `metal_layer` out for -- grades without it, and both
    supply pins resolve through the one sibling region."""
    pins = [
        {"name": "VDD", "layer": list(MET1_LABEL), "x": 0.5, "y": 4.5, "use": "POWER"},
        {"name": "VSS", "layer": list(MET1_LABEL), "x": 9.5, "y": 4.5, "use": "GROUND"},
    ]
    socket_path = _write_socket(
        _basic_descriptor(pins=pins, reserved_layers=[], budgets=[], power_ports={}),
        tmp_path,
    )
    report = run_socket_check(
        _write_layout(_supply_layout(label_layer=MET1_LABEL), tmp_path), socket_path
    )

    assert report["status"] == "pass", _check(report)
    for port in report["power_ports"]["ports"]:
        assert (port["layer"], port["metal_layer"]) == ("68/5", "68/20")
        assert port["metal_layer_source"] == "sibling_datatype"
        assert port["geometry_source"] == "drawn"


def test_cli_json_reports_the_resolved_layer(tmp_path, capsys):
    layout_path = _write_layout(_split_layout(), tmp_path)
    socket_path = _write_socket(_split_descriptor(power_ports={}), tmp_path)

    assert (
        main(["socket-check", layout_path, "--socket", socket_path, "--format", "json"])
        == 0
    )
    report = json.loads(capsys.readouterr().out)

    assert report["status"] == "pass"
    vdd = _vdd(report)
    assert (vdd["layer"], vdd["metal_layer"], vdd["metal_layer_source"]) == (
        "34/10",
        "34/0",
        "sibling_datatype",
    )


# ---------------------------------------------------------------------------
# where `metal_layer` came from
# ---------------------------------------------------------------------------


def test_conductor_on_the_declared_layer_is_used_as_before(tmp_path):
    report = run_socket_check(
        _write_layout(_supply_layout(), tmp_path),
        _write_socket(_supply_descriptor(power_ports={}), tmp_path),
    )

    assert report["status"] == "pass"
    for port in report["power_ports"]["ports"]:
        assert (port["layer"], port["metal_layer"]) == ("68/20", "68/20")
        assert port["metal_layer_source"] == "label_layer"
        assert port["geometry_source"] == "drawn"


@pytest.mark.parametrize(
    "metal_layer", [LABEL, (STRAP, 44)], ids=["label_datatype", "undrawn_datatype"]
)
def test_declared_metal_layer_is_never_overridden(tmp_path, metal_layer):
    """An explicit `metal_layer` names the one conductor layer: declared and
    empty stays `no_drawn_geometry` although a sibling datatype carries the
    strap."""
    report = _run(tmp_path, power_ports={}, vdd={"metal_layer": list(metal_layer)})

    assert _check(report)["violations"] == [NO_DRAWN]
    vdd = _vdd(report)
    assert vdd["metal_layer"] == f"{metal_layer[0]}/{metal_layer[1]}"
    assert vdd["metal_layer_source"] == "declared"
    assert vdd["geometry_source"] == "none"
    assert vdd["bbox_um"] is None


def test_no_conductor_on_any_datatype_of_the_layer_is_still_no_port(tmp_path):
    """The label alone, on a layer number nothing draws conductor on."""
    report = _run(tmp_path, power_ports={}, layout=_split_layout({}))

    assert _check(report)["violations"] == [NO_DRAWN]
    vdd = _vdd(report)
    assert vdd["geometry_source"] == "none"
    assert vdd["metal_layer"] == "34/10"
    assert vdd["metal_layer_source"] == "label_layer"
    assert vdd["bbox_um"] is None
    assert vdd["edge_distance_um"] is None


def test_sibling_conductor_away_from_the_label_is_not_a_port(tmp_path):
    """Conductor on the drawing datatype, but not under the label: nothing
    for the integrator to connect that label to."""
    report = _run(
        tmp_path,
        power_ports={},
        layout=_split_layout({DRAWING[1]: (4.0, 7.0, 6.0, 8.0)}),
    )

    assert _check(report)["violations"] == [NO_DRAWN]
    vdd = _vdd(report)
    assert vdd["geometry_source"] == "none"
    assert vdd["metal_layer"] == "34/10"
    assert vdd["metal_layer_source"] == "label_layer"


@pytest.mark.parametrize(
    ("other", "chosen"),
    [(16, 20), (16, 0)],
    ids=["drawing_datatype_20_preferred", "else_lowest_datatype"],
)
def test_first_interacting_sibling_prefers_datatype_20_then_ascending(
    tmp_path, other, chosen
):
    """Two sibling datatypes carry conductor under the label: datatype 20 is
    preferred, else the lowest. The outline-touching strap is drawn on the
    datatype expected to win, so the choice shows in the port's bounding box
    and in the verdict."""
    report = _run(
        tmp_path,
        power_ports={},
        layout=_split_layout({other: STRIPE, chosen: VDD_BOX}),
    )

    vdd = _vdd(report)
    assert vdd["metal_layer"] == f"{STRAP}/{chosen}"
    assert vdd["metal_layer_source"] == "sibling_datatype"
    assert vdd["bbox_um"] == {"x0": 0.0, "y0": 4.0, "x1": 1.0, "y1": 5.0}
    assert _check(report)["status"] == "pass"


# ---------------------------------------------------------------------------
# grading the resolved layer; facts without the check
# ---------------------------------------------------------------------------


def test_allowed_layers_grade_the_resolved_layer(tmp_path):
    both = [list(MET1)]

    allowed = _run(tmp_path, power_ports={"allowed_layers": [list(DRAWING), *both]})
    assert _check(allowed)["status"] == "pass", _check(allowed)

    disallowed = _run(tmp_path, power_ports={"allowed_layers": [[71, 20], *both]})
    assert _check(disallowed)["violations"] == [
        {"pin": "VDD", "reason": "layer_disallowed", "use": "POWER"}
    ]


def test_facts_report_the_sibling_without_the_check_requested(tmp_path):
    report = _run(tmp_path)

    assert report["status"] == "pass"
    assert _check(report)["status"] == "skipped"
    vdd = _vdd(report)
    assert vdd["geometry_source"] == "drawn"
    assert vdd["metal_layer"] == "34/0"
    assert vdd["metal_layer_source"] == "sibling_datatype"

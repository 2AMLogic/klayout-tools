"""T1 item 11 on a routed block `klt erc` and `klt lvs` both pass, but whose
grid facts do not hold (issue #11569): a strap that cannot be tied to its own
supply, a tap that is recorded but not placed, and a strap on a layer the ERC
stackup does not map. Each runs the public commands end to end.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.routed_def_pdn_fixtures import (
    _NO_TAP_PLACEMENTS,
    _build_env,
    _build_routed_env,
    _def_text,
    _report,
    kdb,
)
from test_signoff import _item_11
from test_signoff_routed_def_pdn_e2e import _grade, _grade_real_reports

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _without_rail_annotations(text: str, top, layout) -> str:
    """Each supply's via and M1 landing moved off its rail to an isolated pad,
    in DEF and GDS alike, with the optional FOLLOWPIN annotations removed."""
    for layer, datatype, half in ((68, 20, 30), (68, 44, 25)):
        shapes = top.shapes(layout.layer(layer, datatype))
        for shape in list(shapes.each()):
            box = shape.bbox()
            if box.width() == 2 * half:
                y = box.center().y
                shape.delete()
                shapes.insert(box.moved(0, 800 - y))
    for x, y in ((200, 2600), (1900, 100)):
        text = text.replace(f"( {x} {y} ) V1", f"( {x} 800 ) V1")
    return text.replace(" + SHAPE FOLLOWPIN", "")


def _borrowed_ground(text: str, top, layout) -> str:
    """VGND's record repeats VPWR's routing and the ground strap and cut are
    gone from the GDS, so one conductor would answer for both supplies."""
    head, rest = text.split("- VPWR\n", 1)
    power, rest = rest.split("  + USE POWER ;\n", 1)
    _, tail = rest.split("  + USE GROUND ;\n", 1)
    for layer, datatype in ((69, 20), (68, 44)):
        shapes = top.shapes(layout.layer(layer, datatype))
        for shape in list(shapes.each()):
            if shape.bbox().center().x == 1900:
                shape.delete()
    return (
        f"{head}- VPWR\n{power}  + USE POWER ;\n- VGND\n{power}  + USE GROUND ;\n{tail}"
    )


@pytest.mark.parametrize(
    "defect", [_without_rail_annotations, _borrowed_ground], ids=lambda f: f.__name__
)
def test_item_11_binds_each_strap_to_its_own_supply(
    tmp_path, monkeypatch, capsys, defect
):
    request, routed, gds, spec, lvs_request = _build_routed_env(tmp_path, monkeypatch)
    layout = kdb.Layout()
    layout.read(gds)
    top = layout.cell("top")
    Path(routed).write_text(defect(Path(routed).read_text(), top, layout))
    layout.write(gds)

    report = _report(capsys, request, routed, "--gds", gds)
    item = _grade_real_reports(tmp_path, capsys, report, gds, spec, lvs_request)

    assert report["from_def"]["gds"]["matches_def"] is True, report["from_def"]
    assert item["status"] == "unmet"
    assert item["reason"] == "no_pdn"
    assert item["detail"]["supplies_without_grid"] == ["VPWR", "VGND"]


def test_item_11_does_not_count_an_unplaced_tap_record(tmp_path, monkeypatch, capsys):
    unplaced = _def_text(taps=False).replace(
        "COMPONENTS 3 ;\n", "COMPONENTS 4 ;\n- tap1 tapcell + UNPLACED ;\n"
    )
    request_path, def_path, gds_path = _build_env(
        tmp_path, monkeypatch, def_text=unplaced, placements=_NO_TAP_PLACEMENTS
    )

    report = _report(capsys, request_path, def_path, "--gds", gds_path)
    item = _item_11(_grade(tmp_path, report, report["from_def"]["gds"]["content_hash"]))

    assert report["from_def"]["gds"]["matches_def"] is True, report["from_def"]
    assert report["power"]["placed"]["tapcells"] == 0
    assert item["reason"] == "no_tapcell_master"


def test_item_11_requires_the_stackup_to_map_the_drawn_strap_layer(
    tmp_path, monkeypatch, capsys
):
    request, routed, gds, spec, lvs_request = _build_routed_env(tmp_path, monkeypatch)
    document = json.loads(Path(spec).read_text())
    document["stackup"][-1]["layer"] = "70/20"
    Path(spec).write_text(json.dumps(document))

    report = _report(capsys, request, routed, "--gds", gds)
    item = _grade_real_reports(tmp_path, capsys, report, gds, spec, lvs_request)

    assert item["status"] == "unmet"
    assert item["reason"] == "supply_spec_incomplete"
    assert item["detail"]["strap_layers_outside_stackup"] == [
        {"layer": "M2", "gds_layer": "69/20"}
    ]

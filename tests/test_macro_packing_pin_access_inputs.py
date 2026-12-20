"""Manifest errors that must stop pin-access search and verification."""

import json

import pytest

from helpers import macro_packing_variants as fixtures


def _assert_input_error(case, placement, code, message):
    verified = fixtures.verify(case, placement)
    assert (verified.returncode, verified.stdout) == (2, "")
    error = json.loads(verified.stderr)["error"]
    assert error["code"] == code
    assert message in error["message"]

    searched = fixtures.run(fixtures.SEARCH, case, "--work-limit", 0, check=False)
    assert (searched.returncode, searched.stdout) == (2, "")
    assert message in searched.stderr


@pytest.mark.parametrize("shape_name", ["default", "up"])
@pytest.mark.parametrize("routing", ["absent", "null", "empty"])
def test_pin_access_on_any_rectangle_requires_depth(tmp_path, shape_name, routing):
    doc = fixtures.space()
    for shape in fixtures.shapes(doc, "ana"):
        if shape["name"] != shape_name:
            del shape["ports"][0]["access_sides"]
    if routing == "absent":
        del doc["routing"]
    else:
        doc["routing"] = None if routing == "null" else {}
    _assert_input_error(
        fixtures.manifest(tmp_path / "case.json", doc),
        fixtures.SPACE / "dense-placement.csv",
        "invalid_routing",
        "access_sides needs routing.access_nm",
    )


@pytest.mark.parametrize("shape_name", ["default", "up"])
@pytest.mark.parametrize("orientations", [["rotate_90"], ["none", "rotate_90"]])
def test_rigid_pin_window_requires_supported_orientations(
    tmp_path, shape_name, orientations
):
    doc = fixtures.space()
    block = doc["footprints"]["ana"]
    shape = block if shape_name == "default" else block["variants"][0]
    doc.update(
        footprints={"ana": block},
        core_nm=[0, 0, 10, 12],
        fixed_nm={"ana": [0, 2]},
        routing={"access_nm": 2},
    )
    placement = tmp_path / "placement.csv"
    placement.write_text(
        f"id,x_nm,y_nm,width_nm,height_nm,variant\nana,0,2,10,10,{shape_name}\n"
    )
    shape["orientations"] = ["none"]
    case = fixtures.manifest(tmp_path / "case.json", doc)
    assert fixtures.verify(case, placement).returncode == 0

    shape["orientations"] = orientations
    _assert_input_error(
        fixtures.manifest(case, doc),
        placement,
        "invalid_orientations",
        f"rectangle '{shape_name}' declares an orientation",
    )

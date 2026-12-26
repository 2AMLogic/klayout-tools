"""``device_correspondence[]`` of a layout ``klt lvs`` extracted from geometry
(issue #10568): each layout member is one device of ``klt extract`` on the same
layout, by name, class and placement. The netlist inputs, folds and replay are
covered by ``test_lvs_device_correspondence.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from klayout_tools.extract import run_extract
from klayout_tools.gen import generate
from klayout_tools.lvs import run_lvs
from test_asap7_finfet import _lvs
from test_extract import _make_nested_resistor_array_layout, _write_gds
from test_lvs_device_correspondence import _SCHEMA, _instances


def _inline(
    root: Path, gds: str, reference: str, options: dict[str, Any] | None = None
) -> dict[str, Any]:
    return run_lvs(
        json.dumps(
            {
                "layout": {"file": gds, "deck": "sky130"},
                "reference": {"netlist": reference},
                "options": options or {},
            }
        )
    )


def _two_finger_cells(root: Path) -> str:
    """Two placements of a generated two-finger NMOS cell under ``TOP``."""
    install = root / "pdk_install"
    make_install(install, "sky130A", assets=())
    unit = root / "u.gds"
    generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": "sky130A", "root": str(install)},
            "params": {
                "w_um": 1.0,
                "l_um": 0.28,
                "rows": 1,
                "cols": 1,
                "dummy": 0,
                "topology": "array",
                "finger_topology": "parallel",
                "fingers": 2,
            },
            "options": {"cell_name": "u", "output": str(unit)},
        }
    )
    layout = kdb.Layout()
    layout.read(str(unit))
    leaf = layout.cell("u")
    top = layout.create_cell("TOP")
    for x_um in (0.0, 40.0):
        top.insert(kdb.DCellInstArray(leaf.cell_index(), kdb.DTrans(x_um, 0.0)))
    return _write_gds(layout, root / "pair.gds")


@pytest.mark.parametrize("shape", ["folded-fingers", "nested-array"])
def test_each_layout_member_is_a_device_of_klt_extract(tmp_path, shape):
    folded = shape == "folded-fingers"
    gds = (
        _two_finger_cells(tmp_path)
        if folded
        else _write_gds(_make_nested_resistor_array_layout(), tmp_path / "nested.gds")
    )
    reference = str(tmp_path / "ref.spice")
    extracted = run_extract(gds, "sky130", output=reference)["devices"]
    report = _inline(tmp_path, gds, reference, {"combine_devices": folded})

    assert report["status"] == "match", report["mismatches"]
    rows = report["device_correspondence"]
    assert len(rows) == report["counts"]["devices"]["matched"]
    members = [member for row in rows for member in row["layout"]["members"]]
    if folded:
        assert [len(row["layout"]["members"]) for row in rows] == [2, 2]
    # Name, class and instance path are `devices[]`'s own, one for one.
    assert sorted(
        (m["name"], m["class"], m["placement"]["instance_path"]) for m in members
    ) == sorted((d["name"], d["class"], d["instance_path"]) for d in extracted)
    leaf = "u__core" if folded else "RESUNIT"
    assert {m["placement"]["cell"] for m in members} == {leaf}
    assert {tuple(m["source"].values()) for m in members} == {
        ("TOP", m["name"], None) for m in members
    }
    # The position is in top-cell micrometres: inside the leaf's placement.
    layout = kdb.Layout()
    layout.read(gds)
    boxes = kdb.DBox()
    for member in members:
        point = kdb.DPoint(member["placement"]["x_um"], member["placement"]["y_um"])
        assert layout.top_cell().dbbox().contains(point)
        boxes += point
    assert boxes.width() >= 40.0 - 1e-6 if folded else boxes.width() > 0
    # The reference is a netlist: it has cards, and no geometry.
    for row in rows:
        for member in row["reference"]["members"]:
            assert member["placement"] is None
            assert member["source"]["instance"][1:] == member["name"]
    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)


def test_finfet_reference_fingers_are_the_members_of_the_extracted_device(tmp_path):
    cards = "\n".join(f"M{k} D G S vsubs nmos_rvt w=54n l=20n nfin=2" for k in range(2))
    report = _lvs(tmp_path, cards, fins=2, fingers=2)

    assert report["status"] == "match"
    (row,) = report["device_correspondence"]
    assert _instances(row["reference"]) == ["M0", "M1"]
    (member,) = row["layout"]["members"]
    assert member["class"] == "nmos_rvt"
    assert member["placement"]["cell"] == "TOP"
    assert member["placement"]["instance_path"] == []

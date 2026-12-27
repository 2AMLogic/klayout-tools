"""Coincident layout texts in the label list of a metal supply short."""

import klayout.db as kdb

from klayout_tools import erc_short_location
from test_erc_short_location import (
    MET1,
    MET1_LABEL,
    _Canvas,
    _run,
    _short,
    _straps,
    _um,
)


def _straps_with_coincident_vdd():
    canvas = _Canvas()
    _straps(canvas)
    child = canvas.layout.create_cell("VDD_LABEL")
    child.shapes(canvas.layout.layer(*MET1_LABEL)).insert(kdb.Text("VDD", kdb.Trans()))
    canvas.top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(_um(1), _um(1))))
    return canvas


def test_coincident_endpoint_labels_are_each_reported(tmp_path):
    finding = _short(_run(tmp_path, _straps_with_coincident_vdd()))

    vdd = {"net": "VDD", "layer": "met1", "x": 1000, "y": 1000}
    vss = {"net": "VSS", "layer": "met1", "x": 99000, "y": 1000}
    assert finding["labels"] == [vdd, vdd, vss]
    assert len(finding["labels"]) == finding["label_count"] == 3


def test_only_one_endpoint_is_promoted_before_capping(tmp_path, monkeypatch):
    canvas = _straps_with_coincident_vdd()
    # This label sorts before the endpoint but is one shape farther from VSS.
    canvas.rect(MET1, -2, 0, 0, 2)
    canvas.label(MET1_LABEL, "VDD", -1, 1)
    monkeypatch.setattr(erc_short_location, "LABEL_CAP", 2)
    finding = _short(_run(tmp_path, canvas))

    assert [(row["net"], row["x"]) for row in finding["labels"]] == [
        ("VDD", 1000),
        ("VDD", -1000),
        ("VSS", 99000),
    ]
    assert finding["label_count"] == 4

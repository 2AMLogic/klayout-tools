"""Curated sky130 spacing measures transformed geometry in the top cell (#11248)."""

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main


@pytest.mark.parametrize(
    ("gap", "magnification", "angle", "rule_args", "bbox"),
    [
        pytest.param(
            15,
            11,
            0,
            [],
            {"left": 2200, "bottom": 0, "right": 2365, "top": 2200},
            id="scaled-full-deck",
        ),
        pytest.param(
            170,
            1,
            45,
            ["--rules", "li1.space.1"],
            {"left": 0, "bottom": 253, "right": 150, "top": 403},
            id="rotated-spacing-rule",
        ),
    ],
)
def test_curated_li1_spacing_in_transformed_instance(
    tmp_path, capsys, gap, magnification, angle, rule_args, bbox
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    li1 = layout.layer(67, 20)
    pair = layout.create_cell("PAIR")
    pair.shapes(li1).insert(kdb.Box(0, 0, 200, 200))
    pair.shapes(li1).insert(kdb.Box(200 + gap, 0, 400 + gap, 200))
    top = layout.create_cell("TOP")
    transform = kdb.ICplxTrans(magnification, angle, False, 0, 0)
    top.insert(kdb.CellInstArray(pair.cell_index(), transform))
    path = tmp_path / "pair.gds"
    layout.write(str(path))

    exit_code = main(
        ["drc", str(path), "--deck", "sky130", "--format", "json", *rule_args]
    )
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 3
    assert report["status"] == "violations"
    assert report["violation_count"] == 1
    (violation,) = report["violations"]
    assert violation["rule"] == "li1.space.1"
    assert violation["cell"] == "TOP"
    assert violation["bbox"] == bbox

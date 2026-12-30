"""The packaged ASAP7 DRC deck's verdict does not depend on the input's database
unit (issue #12232).

The deck writes "just over 34 nm" as ``34.25.nm`` and "one database unit" as
``0.25.nm``. On a coarser input grid those round away, so the deck checks on
the common grid of the input and 0.25 nm. Every test here runs the real deck
and is gated on the ``klayout`` application binary.
"""

from __future__ import annotations

import json
import shutil
from collections import defaultdict
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers import asap7_drc_fixtures as fx
from helpers import asap7_hierarchy_fixtures as hx
from klayout_tools.cli import main
from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine

pytestmark = [
    pytest.mark.usefixtures("real_build_identity_git"),
    pytest.mark.skipif(
        shutil.which("klayout") is None,
        reason="klayout binary is not installed on this machine",
    ),
]

Rect = tuple[float, float, float, float]


def _write(path: Path, dbu_um: float, boxes: dict[str, list[Rect]]) -> None:
    """Write ``{layer name: [(x1, y1, x2, y2) in nm]}`` at ``dbu_um``."""
    layout = kdb.Layout()
    layout.dbu = dbu_um
    top = layout.create_cell("TOP")
    per_nm = 0.001 / dbu_um
    for layer, rects in boxes.items():
        index = layout.layer(fx.LAYERS[layer], 0)
        for rect in rects:
            top.shapes(index).insert(kdb.Box(*(round(v * per_nm) for v in rect)))
    layout.write(str(path))


def _regrid(path: Path, dbu_um: float) -> None:
    """Rewrite a layout at another dbu without moving any geometry (the caller
    guarantees every coordinate lies on the new grid)."""
    layout = kdb.Layout()
    layout.read(str(path))
    layout.transform(kdb.ICplxTrans(layout.dbu / dbu_um))
    layout.dbu = dbu_um
    layout.write(str(path))


def _gate_pair(gap_nm: float) -> dict[str, list[Rect]]:
    """Two 20 x 100 nm GATE rectangles ``gap_nm`` apart edge to edge."""
    x = 20 + gap_nm
    return {"GATE": [(0, 0, 20, 100), (x, 0, x + 20, 100)]}


_OFF_PITCH = {"GATE.S.1": 1, "GATE.S.3": 2}


@pytest.mark.parametrize(
    ("dbu_um", "gap_nm", "expected"),
    [
        (dbu_um, gap_nm, expected)
        for dbu_um in (0.001, 0.00025)
        for gap_nm, expected in ((33, {"GATE.S.2": 1}), (34, {}), (35, _OFF_PITCH))
    ]
    # 0.1 nm is finer than 0.25 nm but does not subdivide it.
    + [(0.0001, 34, {}), (0.0001, 34.3, _OFF_PITCH)],
)
def test_klt_drc_gate_spacing_verdict_is_grid_independent(
    tmp_path, capsys, dbu_um, gap_nm, expected
):
    gds = tmp_path / "pitch.gds"
    _write(gds, dbu_um, _gate_pair(gap_nm))

    code = main(
        ["drc", str(gds), "--engine", "klayout", "--deck-file", str(DECK_PATH)]
        + ["--deck-var", "execution_mode=flat"]
        + ["--expect-rule-categories", "272", "--format", "json"]
    )
    report = json.loads(capsys.readouterr().out)

    assert report["rule_counts"] == expected
    assert (code, report["status"]) == ((3, "violations") if expected else (0, "clean"))
    # Markers stay in the input's own database units.
    assert report["dbu_um"] == pytest.approx(dbu_um)
    right = max((v["bbox"]["right"] for v in report["violations"]), default=None)
    if expected == _OFF_PITCH:
        assert right == round((40 + gap_nm) * 0.001 / dbu_um)


@pytest.mark.parametrize(
    ("boxes", "rule"),
    [
        # A 36 nm end edge is a "tip" (<= 36 nm): 25 nm to a long side.
        ({"M1": [(0, 0, 36, 200), (-200, 220, 200, 256)]}, "M1.S.2"),
        # ACTIVE's left edge coincides with NSELECT's.
        (
            {"ACTIVE": [(0, 0, 100, 54)], "NSELECT": [(0, -100, 300, 154)]},
            "ACTIVE.AUX.1",
        ),
    ],
    ids=["length-class", "coincident-edge"],
)
@pytest.mark.parametrize("dbu_um", [0.001, 0.00025])
def test_violations_a_1nm_grid_would_round_away_are_reported(
    tmp_path, dbu_um, boxes, rule
):
    gds = tmp_path / "case.gds"
    _write(gds, dbu_um, boxes)

    assert rule in run_drc_klayout_engine(str(gds), str(DECK_PATH))["rule_counts"]


def _whole_nm(case: fx.Case) -> bool:
    for shape in case.shapes:
        if len(shape) == 5:
            values = list(shape[1:])
        else:
            points = [*shape[1], *(p for hole in shape[2] for p in hole)]
            values = [v for point in points for v in point]
        if any(v != int(v) for v in values):
            return False
    return True


def test_every_whole_nm_fixture_trips_exactly_its_rules_on_a_1nm_grid(tmp_path):
    cases = [case for case in fx.all_cases() if _whole_nm(case)]
    gds = tmp_path / "cases.gds"
    fx.write_cases(str(gds), cases)
    _regrid(gds, 0.001)

    report = run_drc_klayout_engine(str(gds), str(DECK_PATH))

    assert report["dbu_um"] == pytest.approx(0.001)
    tripped: dict[int, set[str]] = defaultdict(set)
    for violation in report["violations"]:
        # One database unit is 1 nm here.
        slot = int(violation["bbox"]["left"] // fx.SLOT_NM)
        tripped[slot].add(violation["rule"])
    wrong = [
        (case.name, sorted(tripped[i]), sorted(case.expect))
        for i, case in enumerate(cases)
        if tripped[i] != set(case.expect)
    ]
    assert wrong == []


def test_hierarchical_mode_matches_flat_on_a_1nm_grid(tmp_path):
    gds = tmp_path / "repeated.gds"
    hx.write_repeated(gds)  # every coordinate is a whole nm
    _regrid(gds, 0.001)

    flat, missing, spurious, stdout = hx.compare_modes(gds, tmp_path)

    assert stdout == "asap7 execution_mode: hierarchical\n"
    assert flat
    assert (missing, spurious) == ([], [])

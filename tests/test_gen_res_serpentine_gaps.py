"""Per-gap run-gap floors of the ``res_array`` serpentine (issue #8651).

Split from ``test_gen_res_serpentine.py`` (file-size ratchet). Until #8651
one head-clearance floor (``pad_height - width + 0.4``) was applied to all
``runs - 1`` gaps, although only ``runs == 2`` puts two contacted heads face
to face. These tests pin the per-gap floors: the two-run gap is unchanged,
the two head-adjacent gaps of a longer fold clear the head pad by the 0.4um
margin, interior gaps only the curated deck's poly spacing minimum
(``poly.space.1``, 0.21um), the body length stays exact on the grid, and the
narrowed cells are DRC clean and extract as one device of the requested L.
"""

import math
import re
from pathlib import Path

import pytest

from klayout_tools import gen, pdk
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import generate
from klayout_tools.gen_base import MIN_SAME_LAYER_SPACING_UM
from klayout_tools.gen_layer_params import _PDK_ROLE_LAYERS
from klayout_tools.gen_res_serpentine import (
    _res_serpentine_layout,
    _res_serpentine_poly_min_space_um,
)

#: The issue's request, as the pure-geometry helper takes it: sky130 xhigh
#: end contact (0.19 x 2.0um -> a 2.2um-tall end pad), the 2.16um head and
#: the 0.005um poly manufacturing grid.
_XHIGH = {"width_um": 1.41, "end_contact_um": (0.19, 2.0), "head_len_um": 2.16}
_GRID_UM = 0.005
_POLY_MIN_SPACE_UM = 0.21  # decks/sky130.py `poly.space.1`

# (runs, gaps_um, run_length_um, bbox h x w) at length 600um, spacing 0.21um.
# The 2-run row is the pre-#8651 geometry, byte for byte; the 4-run row is
# the Curator's trial (8.230um high, 17.8% below the uniform-floor 10.010um).
_TABLE = [
    (2, [1.19], 299.405, (4.8, 301.565)),
    (4, [0.795, 0.21, 0.795], 149.55, (8.23, 151.71)),
    (6, [0.795, 0.21, 0.21, 0.21, 0.795], 99.63, (11.47, 101.79)),
]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Scrub PDK env vars and empty the host search space -- see test_gen.py."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return root


def _gen(tmp_path, pdk_root, **params):
    output = tmp_path / "cell.gds"
    report = generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": {
                "flavor": "xhigh",
                "width_um": _XHIGH["width_um"],
                "length_um": 600.0,
                **params,
            },
            "options": {"output": str(output), "cell_name": "serp"},
        }
    )
    return output, report


def _layout(length_um, runs, spacing_um):
    return _res_serpentine_layout(
        length_um,
        _XHIGH["width_um"],
        spacing_um,
        runs,
        _XHIGH["end_contact_um"],
        _XHIGH["head_len_um"],
        _GRID_UM,
        _POLY_MIN_SPACE_UM,
    )


def _box_distance_um(a, b):
    """Euclidean distance between two axis-aligned boxes (0 if they touch)."""
    dx = max(0.0, a[0] - b[2], b[0] - a[2])
    dy = max(0.0, a[1] - b[3], b[1] - a[3])
    return math.hypot(dx, dy)


@pytest.mark.parametrize(("runs", "gaps_um", "run_um", "bbox"), _TABLE)
def test_issue_table_gap_list_and_head_inclusive_bbox(runs, gaps_um, run_um, bbox):
    """The issue's two-, four- and six-run rows: actual gaps, equal run
    lengths and the head-inclusive bounding box, from the pure layout."""
    s = _layout(600.0, runs, 0.21)["serpentine"]
    assert s["gaps_um"] == pytest.approx(gaps_um)
    assert s["run_length_um"] == pytest.approx(run_um)
    assert runs * s["run_length_um"] + sum(s["gaps_um"]) == pytest.approx(600.0)
    b = s["bbox_um"]
    assert (b["y1"] - b["y0"], b["x1"] - b["x0"]) == pytest.approx(bbox)


@pytest.mark.parametrize(("runs", "gaps_um", "run_um", "bbox"), _TABLE)
def test_generated_poly_matches_the_reported_bbox(
    tmp_path, pdk_root, runs, gaps_um, run_um, bbox
):
    """The same cells generated through the PCell: the drawn poly bounding
    box is the head-inclusive one the report declares, DRC is clean with no
    waiver, and extraction finds one resistor of the requested L and W."""
    import klayout.db as kdb

    output, report = _gen(tmp_path, pdk_root, runs=runs, spacing_um=0.21)
    assert report["drc_hints"]["serpentine"]["gaps_um"] == pytest.approx(gaps_um)

    layout = kdb.Layout()
    layout.read(str(output))
    pair = gen._PDK_ROLE_LAYERS["sky130"]["poly"]
    box = kdb.Region(layout.top_cell().begin_shapes_rec(layout.layer(*pair))).bbox()
    assert (box.height() * layout.dbu, box.width() * layout.dbu) == pytest.approx(bbox)

    assert run_drc(str(output), "sky130")["status"] == "clean"
    extracted = run_extract(str(output), "sky130")
    assert extracted["device_counts"] == {"res_xhigh_po": 1}
    cards = Path(extracted["netlist_path"]).read_text()
    assert re.findall(r"L=([0-9.]+)U W=([0-9.]+)U", cards) == [("600", "1.41")]


@pytest.mark.parametrize("runs", [4, 6, 8])
def test_head_pads_clear_runs_and_bridges_by_the_margin_at_the_head_edge(runs):
    """Across each gap, measure the poly pieces that do not connect: each
    contacted head pad (it stands 0.395um past the body on both sides and
    ends at the head edge) to every run and bridge but its own, and every run
    to its neighbours. The head-adjacent gaps sit exactly at the 0.4um
    margin, interior gaps at the poly spacing minimum, and nothing at the
    head edge is closer than the margin."""
    info = _layout(600.0, runs, 0.21)
    s = info["serpentine"]
    poly = info["unit"]["boxes_um"]["poly"]
    runs_boxes, bridges = poly[:runs], poly[runs : 2 * runs - 1]
    pads = [b for b in poly if b[2] == s["head_length_um"]]
    assert len(pads) == 2  # the two contacted head pads, one per end of the body

    # Head pad A sits on run 0 and faces run 1 across gap 0; head pad B sits
    # on run `runs - 1` and faces run `runs - 2` across the last gap.
    for pad, facing in ((pads[0], runs_boxes[1]), (pads[1], runs_boxes[-2])):
        assert _box_distance_um(pad, facing) == pytest.approx(MIN_SAME_LAYER_SPACING_UM)
    for pad, own in ((pads[0], 0), (pads[1], runs - 1)):
        others = [b for i, b in enumerate(runs_boxes) if i != own] + bridges
        assert min(_box_distance_um(pad, b) for b in others) >= (
            MIN_SAME_LAYER_SPACING_UM - 1e-9
        )
    for k in range(runs - 1):
        distance = _box_distance_um(runs_boxes[k], runs_boxes[k + 1])
        assert distance == pytest.approx(s["gaps_um"][k])
        if 0 < k < runs - 2:
            assert distance == pytest.approx(_POLY_MIN_SPACE_UM)


@pytest.mark.parametrize(
    ("length_um", "gaps_um"),
    [(600.0, [0.795, 0.21, 0.795]), (600.005, [0.8, 0.21, 0.795])],
)
def test_grid_remainder_lands_as_one_step_on_one_gap(length_um, gaps_um):
    """A length that leaves a one-step grid remainder puts that step on one
    gap, above that gap's own floor, so the runs stay equal and the body
    length is exact (issue acceptance criterion 2)."""
    s = _layout(length_um, 4, 0.21)["serpentine"]
    assert s["gaps_um"] == pytest.approx(gaps_um)
    assert s["run_length_um"] == pytest.approx(149.55)
    assert 4 * s["run_length_um"] + sum(s["gaps_um"]) == pytest.approx(length_um)


def test_request_below_the_poly_minimum_is_floored_disclosed_and_clean(
    tmp_path, pdk_root
):
    """0.1um is under poly.space.1: the interior gap is raised to the deck's
    0.21um and the outer gaps to the head-pad floor, both disclosed, and the
    minimum spacing reported is the smallest floor actually used."""
    output, report = _gen(tmp_path, pdk_root, runs=4, spacing_um=0.1)
    hint = report["drc_hints"]["serpentine"]
    assert (
        hint["gap_floors_um"] == hint["gaps_um"] == pytest.approx([0.795, 0.21, 0.795])
    )
    assert report["drc_hints"]["min_spacing_um"] == pytest.approx(0.21)
    notes = " ".join(report["drc_hints"]["notes"])
    assert (
        "spacing_um widened from 0.1um to 0.795um at the 2 head-adjacent gaps" in notes
    )
    assert "and to 0.21um at the 1 interior gap(s) (the curated deck's minimum" in notes
    assert run_drc(str(output), "sky130")["status"] == "clean"


def test_explicit_wide_spacing_reaches_every_gap(tmp_path, pdk_root):
    """An explicit 4um is above every per-gap floor, so all three gaps get it
    verbatim (the two-run case is in test_gen_res_serpentine.py), the floors
    report it, and nothing is disclosed as widened."""
    _, report = _gen(tmp_path, pdk_root, runs=4, spacing_um=4.0)
    hint = report["drc_hints"]["serpentine"]
    assert hint["gaps_um"] == hint["gap_floors_um"] == [4.0, 4.0, 4.0]
    assert hint["run_length_um"] == pytest.approx(147.0)
    assert report["drc_hints"]["min_spacing_um"] == pytest.approx(4.0)
    assert not any("spacing_um widened" in n for n in report["drc_hints"]["notes"])


def test_only_the_outer_gaps_widening_is_reported_accurately(tmp_path, pdk_root):
    """The default 0.5um request: above the poly minimum, so only the two
    head-adjacent gaps rise (to a 0.795um floor; the two remainder steps land
    on the first two gaps). ``min_spacing_um`` reports the smallest floor
    (0.5um, the interior gap) and the note names the outer widening alone."""
    _, report = _gen(tmp_path, pdk_root, runs=4)
    hint = report["drc_hints"]["serpentine"]
    assert hint["gap_floors_um"] == pytest.approx([0.795, 0.5, 0.795])
    assert hint["gaps_um"] == pytest.approx([0.8, 0.505, 0.795])
    assert report["drc_hints"]["min_spacing_um"] == pytest.approx(0.5)
    notes = [n for n in report["drc_hints"]["notes"] if "spacing_um widened" in n]
    assert len(notes) == 1
    assert (
        "spacing_um widened from 0.5um to 0.795um at the 2 head-adjacent gaps"
        in notes[0]
    )
    assert "interior" not in notes[0]


def test_poly_minimum_comes_from_the_curated_deck():
    """The interior floor is read from the deck by layer (``poly.space.1``),
    not restated, so a deck-value change flows through to every family."""
    from klayout_tools.decks.plain_rules import largest_plain_rule_um

    assert _res_serpentine_poly_min_space_um("sky130") == _POLY_MIN_SPACE_UM
    assert largest_plain_rule_um("sky130", (66, 20), "space") == (
        pytest.approx(_POLY_MIN_SPACE_UM),
        "poly.space.1",
    )
    for family, roles in _PDK_ROLE_LAYERS.items():
        found = largest_plain_rule_um(family, roles.get("poly"), "space")
        expected = round(found[0], 9) if found else 0.0
        assert _res_serpentine_poly_min_space_um(family) == expected

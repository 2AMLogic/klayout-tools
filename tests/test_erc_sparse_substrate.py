"""Where a substrate-tie boundary comes from: a sparse drawn well still
defines one, and a cell's own extent does not (issue #9176).

``well_complement_of`` derives the substrate from the *selected* top cell's
extent. On a standard-cell row whose supply rail overhangs its n-well, that
extent gains a device-free strip above the well, cut off from the tapped
substrate by the well itself -- an ``erc.missing_tie`` the parent-level run
does not report, because there the substrate continues around the row (and
that run instead grades every supply island in the parent). The per-cell
answer is the existing ``well_boxes`` form: assert the substrate components
derived from the enclosing stream, run with ``--top ROW``, and keep the
per-cell supply-island check. ``docs/cli/erc.md`` section "A row boundary
that clips the substrate complement" quotes the ``_row_and_parent_layout``
fixture and the two ``_..._SUBSTRATE_BOXES`` lists below: the parent's
substrate components that overlap the row, in ROW-local micrometres, and
the same components once a closed n-well ring encloses an untapped pocket
inside the row (the first box splits around the ring; the pocket becomes a
component of its own). The section's ``json`` fences are read back out of
the doc, so an edit to a box in either fails the other.
"""

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.erc import run_erc
from test_erc import (
    _COMPLEMENT_ID,
    DBU,
    _complement_tie,
    _nets_spec,
    _run_complement,
    _um,
    _write_spec,
)

_DOC = Path(__file__).resolve().parent.parent / "docs" / "cli" / "erc.md"


@pytest.mark.parametrize("vss_tap", [True, False], ids=["connected", "untapped"])
def test_sparse_well_complement_checks_the_substrate_tie(tmp_path, vss_tap):
    def expand_extent(layout, top):
        top.shapes(layout.layer(99, 0)).insert(kdb.DBox(0, 0, 1000, 1000))

    report = _run_complement(
        tmp_path, "sparse", _complement_tie(), vss_tap=vss_tap, edit=expand_extent
    )
    coverage = report["erc_coverage"]
    assert _COMPLEMENT_ID in coverage["checked"]
    assert _COMPLEMENT_ID in coverage["checked_by_well_assertion"]
    assert coverage["skipped"] == []
    findings = [
        (finding["layer"], finding["net"])
        for finding in report["erc_findings"]
        if finding["rule"] == "erc.missing_tie"
    ]
    assert findings == ([] if vss_tap else [("substrate_tie", "VSS")])
    assert report["erc_status"] == ("clean" if vss_tap else "violations")


_ROW_SUBSTRATE_BOXES = [[0, 0, 45, 8], [20, 8, 45, 12], [0, 12, 45, 12.5]]

_POCKET_SUBSTRATE_BOXES = [
    [0, 0, 45, 1],
    [0, 5, 45, 8],
    [0, 1, 7, 5],
    [12, 1, 45, 5],
    [8, 2, 11, 4],
    [20, 8, 45, 12],
    [0, 12, 45, 12.5],
]


def _row_and_parent_layout(*, pocket=False):
    """A ``ROW`` cell placed at the origin of a ``PARENT``, in micrometres.

    ROW spans x = 0-20 and y = 0-12.5: its n-well (10/0) spans the full
    width from y = 8 to 12, the VDD rail (``li1``, y = 11-12.5) overhangs
    the well by 0.5 um, the VSS rail runs along y = 0-1, and a dedicated
    tap (11/0) on VSS sits below the well. PARENT adds a disjoint VDD rail
    from x = 22 to 45 on the same track, so its extent reaches x = 45.

    ``pocket=True`` also draws a closed n-well ring in ROW, outer bounds
    (7,1)-(12,5) and inner bounds (8,2)-(11,4), around an untapped pocket.
    """
    layout = kdb.Layout()
    layout.dbu = DBU
    li1 = layout.layer(3, 0)
    label = layout.layer(3, 5)
    nwell = layout.layer(10, 0)
    tap = layout.layer(11, 0)

    row = layout.create_cell("ROW")
    row.shapes(nwell).insert(kdb.Box.new(_um(0), _um(8), _um(20), _um(12)))
    row.shapes(li1).insert(kdb.Box.new(_um(0), _um(11), _um(20), _um(12.5)))
    row.shapes(label).insert(kdb.Text("VDD", kdb.Trans(_um(1), _um(12.25))))
    row.shapes(li1).insert(kdb.Box.new(_um(0), _um(0), _um(20), _um(1)))
    row.shapes(label).insert(kdb.Text("VSS", kdb.Trans(_um(1), _um(0.5))))
    row.shapes(tap).insert(kdb.Box.new(_um(2), _um(0.5), _um(2.6), _um(1.5)))
    if pocket:
        ring = kdb.Region(kdb.Box.new(_um(7), _um(1), _um(12), _um(5)))
        ring -= kdb.Region(kdb.Box.new(_um(8), _um(2), _um(11), _um(4)))
        row.shapes(nwell).insert(ring)

    parent = layout.create_cell("PARENT")
    parent.insert(kdb.CellInstArray(row.cell_index(), kdb.Trans()))
    parent.shapes(li1).insert(kdb.Box.new(_um(22), _um(11), _um(45), _um(12.5)))
    parent.shapes(label).insert(kdb.Text("VDD", kdb.Trans(_um(30), _um(12.25))))
    return layout


def _substrate_tie(**region):
    """ROW's substrate tie -- a dedicated tap reaching the VSS rail -- with
    ``region`` naming its well-side source (``well_complement_of`` or
    ``well_boxes``)."""
    tie = {
        "name": "substrate_tie",
        "well_layer": None,
        "tap_layer": "11/0",
        "tap_is_dedicated": True,
        "connect_to": "li1",
        "net": "VSS",
    }
    return tie | region


def _write_row(tmp_path, stem, tie, *, pocket=False):
    gds = tmp_path / f"{stem}.gds"
    _row_and_parent_layout(pocket=pocket).write(str(gds))
    spec = tmp_path / f"{stem}.erc.json"
    _write_spec(
        spec,
        _nets_spec(
            nets=[{"name": "VDD", "kind": "supply"}, {"name": "VSS", "kind": "supply"}],
            ties=[tie],
        ),
    )
    return gds, spec


def _run_row(tmp_path, stem, tie, *, top, pocket=False):
    gds, spec = _write_row(tmp_path, stem, tie, pocket=pocket)
    return run_erc(str(gds), str(spec), top=top)


def _missing_ties(report):
    return [f for f in report["erc_findings"] if f["rule"] == "erc.missing_tie"]


def _island_counts(report):
    return {entry["name"]: entry["matched_islands"] for entry in report["nets"]}


def _bbox_um(left, bottom, right, top):
    return {
        "left": _um(left),
        "bottom": _um(bottom),
        "right": _um(right),
        "top": _um(top),
    }


def test_substrate_complement_reports_the_row_strip_only_at_the_row_top(tmp_path):
    """The complement form, same stream at both tops. Clipped to ROW's own
    extent, the strip above the well is a substrate body with no tap; in
    PARENT the substrate continues around the row and clears it, but the
    disjoint VDD rail becomes an `erc.unconnected_net` finding -- the
    parent run answers a different continuity question."""
    tie = _substrate_tie(well_complement_of="10/0")

    row = _run_row(tmp_path, "row_top", tie, top="ROW")
    parent = _run_row(tmp_path, "parent_top", tie, top="PARENT")

    (strip,) = _missing_ties(row)
    assert strip["net"] == "VSS"
    assert strip["layer"] == "substrate_tie"
    assert "no 'substrate_tie' tap contact drawn inside it" in strip["description"]
    assert strip["bbox"] == _bbox_um(0, 12, 20, 12.5)
    assert _island_counts(row) == {"VDD": 1, "VSS": 1}

    assert _missing_ties(parent) == []
    (unconnected,) = [
        f for f in parent["erc_findings"] if f["rule"] == "erc.unconnected_net"
    ]
    assert unconnected["net"] == "VDD"
    assert _island_counts(parent) == {"VDD": 2, "VSS": 1}
    assert sorted(
        (island["bbox"] for island in unconnected["islands"]),
        key=lambda bbox: bbox["left"],
    ) == [_bbox_um(0, 11, 20, 12.5), _bbox_um(22, 11, 45, 12.5)]


def test_substrate_boxes_clear_the_row_strip_and_keep_the_per_cell_checks(
    tmp_path, capsys
):
    """The asserted-box form, run exactly as the guide does: the three
    parent-derived components merge into one body that holds the VSS tap,
    so there is no finding, the tie is checked (not skipped), and each
    supply still has exactly one island."""
    tie = _substrate_tie(well_boxes=_ROW_SUBSTRATE_BOXES)
    gds, spec = _write_row(tmp_path, "row_boxes", tie)

    code = main(["erc", str(gds), str(spec), "--top", "ROW", "--format", "json"])
    report = json.loads(capsys.readouterr().out)

    assert code == 4
    assert report["erc_findings"] == []
    assert report["erc_status"] == "clean"
    assert _island_counts(report) == {"VDD": 1, "VSS": 1}
    coverage = report["erc_coverage"]
    assert _COMPLEMENT_ID in coverage["checked"]
    assert _COMPLEMENT_ID in coverage["checked_by_well_assertion"]
    assert coverage["skipped"] == []
    (assertion,) = coverage["well_assertion_coverage"]
    assert assertion["id"] == _COMPLEMENT_ID
    assert assertion["extent_uncovered_fraction"] == 0.32


def test_substrate_pocket_with_rederived_boxes_reports_one_missing_tie(tmp_path):
    """A closed n-well ring around an untapped pocket, with the boxes
    rederived from that geometry: the pocket is its own asserted polygon,
    so it alone is reported -- at the ring's inner bounds -- and both
    supply island counts are unchanged."""
    tie = _substrate_tie(well_boxes=_POCKET_SUBSTRATE_BOXES)

    report = _run_row(tmp_path, "row_pocket", tie, top="ROW", pocket=True)

    (pocket,) = report["erc_findings"]
    assert pocket["rule"] == "erc.missing_tie"
    assert pocket["net"] == "VSS"
    assert pocket["bbox"] == _bbox_um(8, 2, 11, 4)
    assert _island_counts(report) == {"VDD": 1, "VSS": 1}
    coverage = report["erc_coverage"]
    assert _COMPLEMENT_ID in coverage["checked"]
    assert _COMPLEMENT_ID in coverage["checked_by_well_assertion"]
    assert coverage["skipped"] == []


def test_substrate_boxes_not_rederived_hide_the_enclosed_pocket(tmp_path):
    """The control behind "regenerate the boxes": the open-path boxes still
    cover the ring's footprint as substrate, so they hide the pocket and the
    run reads clean."""
    tie = _substrate_tie(well_boxes=_ROW_SUBSTRATE_BOXES)

    report = _run_row(tmp_path, "row_pocket_stale", tie, top="ROW", pocket=True)

    assert report["erc_findings"] == []
    assert report["erc_status"] == "clean"
    (assertion,) = report["erc_coverage"]["well_assertion_coverage"]
    assert assertion["extent_uncovered_fraction"] == 0.32


def _doc_json_fences():
    """The ```json fences of the guide's "A row boundary that clips the
    substrate complement" section, parsed: the complement-form tie, the
    ``well_boxes`` tie, and the rederived pocket boxes."""
    heading = "#### A row boundary that clips the substrate complement"
    section = re.search(
        rf"^{re.escape(heading)}[^\n]*\n(.*?)(?=^#### |\Z)",
        _DOC.read_text(encoding="utf-8"),
        flags=re.MULTILINE | re.DOTALL,
    )
    assert section is not None, f"{_DOC}: missing section {heading!r}"
    fences = re.findall(
        r"^```json[ \t]*\n(.*?)^```[ \t]*$",
        section[1],
        flags=re.MULTILINE | re.DOTALL,
    )
    assert len(fences) == 3, (
        f"{_DOC}: expected 3 json fences in {heading!r}, found {len(fences)}"
    )
    return [json.loads(fence) for fence in fences]


def test_doc_fences_are_the_test_fixtures():
    """The guide quotes this module's tie and box lists: an edit to a key
    or a box in either fails the other."""
    complement_tie, boxes_tie, pocket_boxes = _doc_json_fences()

    assert complement_tie == _substrate_tie(well_complement_of="10/0")
    assert boxes_tie == _substrate_tie(well_boxes=_ROW_SUBSTRATE_BOXES)
    assert pocket_boxes == _POCKET_SUBSTRATE_BOXES

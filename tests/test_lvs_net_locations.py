"""Layout locations and marker output for ``net.merged``/``net.split`` (issue #9502).

``klt lvs`` used to report a net merge/split as structural net ids only:
nothing said where in the layout the extra connection (or the break) is. An
inline-extraction run now attaches ``layout_locations`` to those two
categories -- the first drawn conductor shape of each layout net the pool's
own events tie to the entry, in top-cell coordinates -- and ``--markers
<path>`` writes them as a KLayout report database (``.lyrdb``) that opens on
the layout.

The repro is the filer's: a standalone cell of marked sky130 ``res_high_po``
resistors whose terminal nets a wide strap (wider than the resistor body,
reaching into the marked segment) merges, or whose middle wire is cut.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import lvs_cmd, main
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from klayout_tools.lvs_net_merge_split import write_net_mismatch_markers

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)

#: The drawn interconnect conductors the repros carry (poly, licon1, li1).
_CONDUCTOR_LAYERS = {(66, 20), (66, 44), (67, 20)}

_ANONYMOUS_NET = re.compile(r"\\\$\d+")

_RES_HIGH_PO_R_OHM = 3627.97760  # `tests/test_lvs.py`'s `l=10um`, `w=1um` value


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Seed a ``.git`` marker so ``tmp_path`` is this run's repo root: the
    report's ``layout`` then resolves as ``scope: "repo"``, the only shape
    ``--check --rerun`` can locate (the ``tests/test_lvs.py`` convention)."""
    (tmp_path / ".git").mkdir()
    return tmp_path


#: Reference for `_write_shorted_pair_gds`: two resistors whose left
#: terminals are the distinct internal nets ``RA`` and ``SENSE``.
_SHORTED_PAIR_REFERENCE = f"""
.subckt RES RB RC vsubs
R1 RA RB vsubs {_RES_HIGH_PO_R_OHM} res_high_po
R2 SENSE RC vsubs {_RES_HIGH_PO_R_OHM} res_high_po
.ends
"""

#: Reference for `_write_cut_series_gds`: two resistors sharing one middle
#: node ``MID``.
_CUT_SERIES_REFERENCE = f"""
.subckt RES RA RB vsubs
R1 RA MID vsubs {_RES_HIGH_PO_R_OHM} res_high_po
R2 MID RB vsubs {_RES_HIGH_PO_R_OHM} res_high_po
.ends
"""


def _draw_resistor(draw, label, x0, y0, left, right):
    """A ``w=1um`` sky130 ``res_high_po`` bar at ``(x0, y0)`` (database units;
    ``tests/test_lvs.py``'s ``_write_res_high_po_gds`` geometry): a 3um
    contacted head at each end around a 10um marked segment. ``left``/
    ``right`` name the end labels; ``None`` leaves that terminal's net
    anonymous."""
    head_nm, length_nm = 3000, 10000
    total_nm = length_nm + 2 * head_nm
    draw(66, 20, kdb.Box(x0, y0, x0 + total_nm, y0 + 1000))
    marked = kdb.Box(x0 + head_nm, y0, x0 + head_nm + length_nm, y0 + 1000)
    draw(66, 13, marked)
    draw(86, 20, marked.enlarged(200, 200))
    draw(94, 20, marked.enlarged(200, 200))
    for x, name in ((x0 + head_nm // 2, left), (x0 + total_nm - head_nm // 2, right)):
        draw(66, 44, kdb.Box(x - 100, y0 + 400, x + 100, y0 + 600))
        draw(67, 20, kdb.Box(x - 400, y0 + 200, x + 400, y0 + 800))
        if name is not None:
            label(67, 5, name, x, y0 + 500)


def _write_shorted_pair_gds(path: Path) -> kdb.Box:
    """The filer's repro. Two marked resistors (at ``y=0`` and ``y=4um``)
    whose left terminals one wide li1 strap shorts: 10um tall against each
    1um body, from 0.5um left of the bodies to 4um into their marked
    segments, so it covers both left heads, their contacts and pads. Returns
    the strap -- the overlap region every reported location falls inside."""
    layout = kdb.Layout()
    top = layout.create_cell("RES")

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    _draw_resistor(draw, label, 0, 0, None, "RB")
    _draw_resistor(draw, label, 0, 4000, None, "RC")
    strap = kdb.Box(-500, -2500, 7000, 7500)
    draw(67, 20, strap)
    layout.write(str(path))
    return strap


def _write_cut_series_gds(path: Path) -> kdb.Box:
    """Two marked resistors the reference wires through one ``MID`` node,
    drawn 4um apart so the layout's middle wire is open: two distinct
    anonymous nets where the reference has one. Returns the region holding
    both middle heads, which every reported location falls inside."""
    layout = kdb.Layout()
    top = layout.create_cell("RES")

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    _draw_resistor(draw, label, 0, 0, "RA", None)
    _draw_resistor(draw, label, 20000, 0, None, "RB")
    layout.write(str(path))
    return kdb.Box(12600, 0, 23400, 1000)


def _request(tmp_path: Path, gds: Path, reference: str) -> str:
    reference_path = tmp_path / "ref.spice"
    reference_path.write_text(reference)
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "layout": {"file": str(gds), "deck": "sky130"},
                "reference": {"netlist": str(reference_path), "top": "RES"},
            }
        )
    )
    return str(request_path)


def _to_dbu(bbox) -> kdb.Box:
    """A micrometre ``bbox_um`` dict or ``DBox`` in the repros' nm units."""
    if isinstance(bbox, dict):
        return kdb.Box(
            *(round(bbox[key] * 1000) for key in ("left", "bottom", "right", "top"))
        )
    return kdb.Box(
        *(
            round(value * 1000)
            for value in (bbox.left, bbox.bottom, bbox.right, bbox.top)
        )
    )


def _entries(report: dict, category: str) -> list[dict]:
    return [entry for entry in report["mismatches"] if entry["category"] == category]


def _assert_located_inside(entry: dict, region: kdb.Box) -> list[dict]:
    locations = entry["layout_locations"]
    assert locations, entry
    for location in locations:
        assert location["cell"] == "RES"
        assert (location["layer"], location["datatype"]) in _CONDUCTOR_LAYERS
        assert _to_dbu(location["bbox_um"]).inside(region), (location, region)
    return locations


def test_net_merged_entries_carry_layout_locations_inside_the_short(tmp_path):
    """The wide strap merges the two left-terminal nets into one layout net;
    the reference keeps ``RA`` and ``SENSE`` apart. The ``net.merged`` entry
    points at the layout net that swallowed the reference net, inside the
    strap -- the entry's own ``net.layout`` stays null by contract."""
    gds = tmp_path / "shorted.gds"
    strap = _write_shorted_pair_gds(gds)
    report = run_lvs(_request(tmp_path, gds, _SHORTED_PAIR_REFERENCE))

    assert report["status"] == "mismatch"
    (merged,) = _entries(report, "net.merged")
    assert [merged["net"][key] for key in ("layout", "reference")] == [None, "SENSE"]
    (located,) = _assert_located_inside(merged, strap)
    # Both left terminals share one anonymous layout net; its first shape in
    # deck stack order is R1's poly head.
    assert _ANONYMOUS_NET.fullmatch(located["net"])
    assert (located["layer"], located["datatype"]) == (66, 20)
    assert located["bbox_um"] == {"left": 0.0, "bottom": 0.0, "right": 3.0, "top": 1.0}


def test_net_split_entries_carry_layout_locations_at_the_open(tmp_path):
    """The layout's middle node is two nets where the reference has one. The
    ``net.split`` entry locates its own leftover fragment first, then the
    fragment the comparer did pair."""
    gds = tmp_path / "cut.gds"
    region = _write_cut_series_gds(gds)
    report = run_lvs(_request(tmp_path, gds, _CUT_SERIES_REFERENCE))

    assert report["status"] == "mismatch"
    (split,) = _entries(report, "net.split")
    assert split["net"]["reference"] is None
    own, paired = _assert_located_inside(split, region)
    assert own["net"] == split["net"]["layout"]
    assert _ANONYMOUS_NET.fullmatch(paired["net"])
    assert paired["net"] != own["net"]


def test_layout_locations_validate_against_the_shipped_schema(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")

    gds = tmp_path / "shorted.gds"
    _write_shorted_pair_gds(gds)
    report = run_lvs(_request(tmp_path, gds, _SHORTED_PAIR_REFERENCE))

    assert _entries(report, "net.merged")[0]["layout_locations"]
    jsonschema.validate(report, _SCHEMA, cls=jsonschema.Draft202012Validator)


def test_preextracted_layout_netlist_omits_layout_locations(tmp_path):
    """``layout.netlist`` reads no layout, so there is nothing to locate: the
    field is absent (not ``null``) on the merge it still reports."""
    layout_path = tmp_path / "layout.spice"
    layout_path.write_text(
        ".subckt buf2 A Y VPWR VGND\n"
        "M1 A A VGND VGND nfet W=0.65U L=0.15U\n"
        "M2 A A VPWR VPWR pfet W=1.0U L=0.15U\n"
        "M3 Y A VGND VGND nfet W=0.65U L=0.15U\n"
        "M4 Y A VPWR VPWR pfet W=1.0U L=0.15U\n"
        ".ends\n"
    )
    reference_path = tmp_path / "ref.spice"
    reference_path.write_text(
        ".subckt buf2 A Y VPWR VGND\n"
        "M1 MID A VGND VGND nfet W=0.65U L=0.15U\n"
        "M2 MID A VPWR VPWR pfet W=1.0U L=0.15U\n"
        "M3 Y MID VGND VGND nfet W=0.65U L=0.15U\n"
        "M4 Y MID VPWR VPWR pfet W=1.0U L=0.15U\n"
        ".ends\n"
    )
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": str(layout_path), "top": "buf2"},
                "reference": {"netlist": str(reference_path), "top": "buf2"},
            }
        )
    )

    report = run_lvs(str(request))

    (merged,) = _entries(report, "net.merged")
    assert [merged["net"][key] for key in ("layout", "reference")] == [None, "A"]
    assert "layout_locations" not in merged


def _load_markers(path: Path):
    rdb = pytest.importorskip("klayout.rdb")
    database = rdb.ReportDatabase("test")
    database.load(str(path))
    return database


def test_markers_writes_an_lyrdb_that_opens_on_the_layout(tmp_path):
    gds = tmp_path / "shorted.gds"
    strap = _write_shorted_pair_gds(gds)
    request = _request(tmp_path, gds, _SHORTED_PAIR_REFERENCE)
    markers = tmp_path / "out" / "markers.lyrdb"
    markers.parent.mkdir()

    code = main(["lvs", request, "--format", "json", "--markers", str(markers)])

    assert code == lvs_cmd.EXIT_MISMATCH
    database = _load_markers(markers)
    assert database.top_cell_name == "RES"
    (item,) = list(database.each_item())
    assert database.category_by_id(item.category_id()).name() == "net.merged"
    assert database.cell_by_id(item.cell_id()).name() == "RES"
    polygon, text = item.each_value()
    assert polygon.is_polygon()
    assert _to_dbu(polygon.polygon().bbox()).inside(strap)
    assert text.is_text()
    assert _ANONYMOUS_NET.fullmatch(text.text().string)


def test_markers_is_off_by_default(tmp_path):
    gds = tmp_path / "shorted.gds"
    _write_shorted_pair_gds(gds)
    request = _request(tmp_path, gds, _SHORTED_PAIR_REFERENCE)
    report = tmp_path / "report.json"

    assert main(["lvs", request, "--format", "json", "-o", str(report)]) == 3

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        ".git",
        "ref.spice",
        "report.json",
        "request.json",
        "shorted.gds",
    ]


def test_markers_is_rejected_with_check(tmp_path, capsys):
    report = tmp_path / "report.json"
    report.write_text("{}")

    code = main(["lvs", "--check", str(report), "--markers", str(tmp_path / "m.lyrdb")])

    assert code == 1
    assert "--markers cannot be combined with --check" in capsys.readouterr().err
    assert not (tmp_path / "m.lyrdb").exists()


def test_markers_unwritable_path_is_a_clean_error(tmp_path, capsys):
    gds = tmp_path / "shorted.gds"
    _write_shorted_pair_gds(gds)
    request = _request(tmp_path, gds, _SHORTED_PAIR_REFERENCE)
    markers = tmp_path / "missing" / "m.lyrdb"

    code = main(["lvs", request, "--format", "json", "--markers", str(markers)])

    assert code == 1
    assert f"could not write markers to '{markers}'" in capsys.readouterr().err
    assert not markers.exists()


def _committed_shorted_pair_report(tmp_path: Path) -> Path:
    """A committed ``klt lvs --format json`` report of the shorted pair, with
    its layout inside ``tmp_path`` so ``--check --rerun`` can replay it."""
    gds = tmp_path / "shorted.gds"
    _write_shorted_pair_gds(gds)
    report = tmp_path / "report.json"
    assert (
        main(
            ["lvs", _request(tmp_path, gds, _SHORTED_PAIR_REFERENCE), "-o", str(report)]
        )
        == lvs_cmd.EXIT_MISMATCH
    )
    return report


def test_rerun_tolerates_a_legacy_report_without_layout_locations(tmp_path, capsys):
    """A report committed before the locations existed must replay as
    ``match``: the field it never carried cannot itself have drifted."""
    report_path = _committed_shorted_pair_report(tmp_path)
    capsys.readouterr()  # the committing run's own text report
    report = json.loads(report_path.read_text())
    for entry in report["mismatches"]:
        entry.pop("layout_locations", None)
    report_path.write_text(json.dumps(report))

    code = main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload["status"], payload["drift"]) == ("match", [])
    assert _entries(payload["fresh"], "net.merged")[0]["layout_locations"]


def test_rerun_reports_a_changed_location_as_drift(tmp_path):
    """A report that does carry the locations compares them like any other
    field."""
    report_path = _committed_shorted_pair_report(tmp_path)
    report = json.loads(report_path.read_text())
    index, entry = next(
        (index, entry)
        for index, entry in enumerate(report["mismatches"])
        if entry["category"] == "net.merged"
    )
    entry["layout_locations"][0]["bbox_um"]["left"] = 9.0
    report_path.write_text(json.dumps(report))

    result = rerun_lvs_report(str(report_path))

    assert result["status"] == "drifted"
    assert f"mismatches.{index}.layout_locations.0.bbox_um.left" in [
        drift["field"] for drift in result["drift"]
    ]


def test_write_net_mismatch_markers_keeps_only_located_entries(tmp_path):
    """The database is built from the report alone, so a committed one can be
    turned into markers later: other categories, and merge/split entries with
    nothing to locate (a pre-extracted layout), produce no item; one item per
    located entry carries every location and the located net's name."""
    located = {
        "net": "\\$1",
        "cell": "TOP",
        "layer": 66,
        "datatype": 20,
        "bbox_um": {"left": 0.0, "bottom": 0.0, "right": 3.0, "top": 1.0},
    }
    split_location = {
        "net": "\\$3",
        "cell": "TOP",
        "layer": 67,
        "datatype": 20,
        "bbox_um": {"left": 14.1, "bottom": 0.2, "right": 14.9, "top": 0.8},
    }
    report = {
        "top": "TOP",
        "mismatches": [
            {"category": "net.unmatched", "layout_locations": [located]},
            {"category": "net.merged", "net": {"reference": "SENSE"}},
            {
                "category": "net.merged",
                "net": {"reference": "RA"},
                "layout_locations": [located],
            },
            {
                "category": "net.split",
                "net": {"layout": "\\$3"},
                "layout_locations": [split_location, located],
            },
        ],
    }
    path = tmp_path / "m.lyrdb"

    assert write_net_mismatch_markers(report, str(path)) == 2

    database = _load_markers(path)
    assert database.top_cell_name == "TOP"
    items = {
        database.category_by_id(item.category_id()).name(): item
        for item in database.each_item()
    }
    assert sorted(items) == ["net.merged", "net.split"]
    assert all(
        database.cell_by_id(item.cell_id()).name() == "TOP" for item in items.values()
    )
    assert items["net.merged"].comment == "reference net RA merged into layout net \\$1"
    assert items["net.split"].comment == "layout net \\$3 split from layout net \\$1"
    polygons = {
        name: sorted(
            tuple(
                round(getattr(value.polygon().bbox(), key), 6)
                for key in ("left", "bottom", "right", "top")
            )
            for value in item.each_value()
            if value.is_polygon()
        )
        for name, item in items.items()
    }
    assert polygons == {
        "net.merged": [(0.0, 0.0, 3.0, 1.0)],
        "net.split": [(0.0, 0.0, 3.0, 1.0), (14.1, 0.2, 14.9, 0.8)],
    }
    labels = sorted(
        value.text().string
        for item in items.values()
        for value in item.each_value()
        if value.is_text()
    )
    assert labels == ["\\$1", "\\$1", "\\$3"]


def test_locate_reports_nothing_without_a_bound_extraction():
    from klayout_tools.extract_net_locations import LayoutNetLocations

    assert LayoutNetLocations().locate(kdb.Net()) is None

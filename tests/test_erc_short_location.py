"""The location a metal ``erc.supply_short`` reports (issue #10716): the
merged island's extent and dominant role, the labels of each declared name on
it, and a shortest conductor path between the closest pair -- the fields
``klayout_tools.erc_short_location`` adds to the finding.

Fixtures are generated with ``klayout.db`` as ``tests/test_erc.py`` does, on
the same arbitrary small layer numbers: poly=1/0, li1=3/0, mcon=4/0,
met1=5/0 (labels 5/5), via1=6/0, met2=7/0 (labels 7/5), plus 100/0 for a
device-body marker.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools import erc_short_location
from klayout_tools.cli import main
from klayout_tools.cli.erc_short_text import print_short_location
from klayout_tools.erc import run_erc
from test_erc_output import _CONTROLS, _text_lines, _with_control

DBU = 0.001
MET1, MET1_LABEL = (5, 0), (5, 5)
MET2, MET2_LABEL = (7, 0), (7, 5)
VIA1 = (6, 0)
LI1, MCON, RESISTOR = (3, 0), (4, 0), (100, 0)

SUPPLIES = [{"name": "VDD", "kind": "supply"}, {"name": "VSS", "kind": "supply"}]

#: One expansion engine per value: ``0`` always walks the shape index (the
#: product is below any island), a huge ratio always grows the wavefront with
#: ``Region`` operations.
ENGINES = pytest.mark.parametrize("ratio", [0, 10**9], ids=["indexed", "region"])


def _um(value: float) -> int:
    return int(round(value / DBU))


class _Canvas:
    """One top cell and the two helpers that draw into it."""

    def __init__(self) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = DBU
        self.top = self.layout.create_cell("TOP")

    def rect(self, layer, left, bottom, right, top) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(
            kdb.Box.new(_um(left), _um(bottom), _um(right), _um(top))
        )

    def label(self, layer, text, x, y) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(
            kdb.Text(text, kdb.Trans(_um(x), _um(y)))
        )


def _write(tmp_path, canvas, *, nets=SUPPLIES, devices=()):
    gds, spec = tmp_path / "short.gds", tmp_path / "short.erc.json"
    canvas.layout.write(str(gds))
    spec.write_text(
        json.dumps(
            {
                "stackup": [
                    {"name": "poly", "layer": "1/0", "role": "gate"},
                    {"name": "li1", "layer": "3/0"},
                    {"name": "met1", "layer": "5/0", "label_layer": "5/5"},
                    {"name": "met2", "layer": "7/0", "label_layer": "7/5"},
                ],
                "vias": [
                    {"name": "mcon", "layer": "4/0", "between": ["li1", "met1"]},
                    {"name": "via1", "layer": "6/0", "between": ["met1", "met2"]},
                ],
                "nets": nets,
                "devices": list(devices),
            }
        )
    )
    return str(gds), str(spec)


def _run(tmp_path, canvas, **spec_options):
    gds, spec = _write(tmp_path, canvas, **spec_options)
    return run_erc(gds, spec)


def _short(report):
    shorts = [f for f in report["erc_findings"] if f["rule"] == "erc.supply_short"]
    assert len(shorts) == 1
    return shorts[0]


def _shape(layer, left, bottom, right, top):
    box = {
        "left": _um(left),
        "bottom": _um(bottom),
        "right": _um(right),
        "top": _um(top),
    }
    return {"layer": layer, "bbox": box}


def _straps(canvas):
    """Two met1 straps 0.3 um apart, joined by a 0.3 x 0.5 um bridge that
    fills the gap -- the layout of issue #10716."""
    canvas.rect(MET1, 0, 0, 70, 2.5)
    canvas.rect(MET1, 70.3, 0, 100, 2.5)
    canvas.rect(MET1, 70, 1, 70.3, 1.5)
    canvas.label(MET1_LABEL, "VDD", 1, 1)
    canvas.label(MET1_LABEL, "VSS", 99, 1)


def _resistor_and_bridge(canvas):
    """A VDD and a VSS rail of five abutting met1 segments, joined twice:
    through an li1 resistor body one hop from each label, and through a
    met1 bridge at the far end."""
    for i in range(5):
        canvas.rect(MET1, 20 * i, 0, 20 * (i + 1), 1)
        canvas.rect(MET1, 20 * i, 10, 20 * (i + 1), 11)
    canvas.rect(MET1, 99, 1, 100, 10)
    canvas.rect(LI1, 1, 0, 2, 11)
    canvas.rect(RESISTOR, 1, 4, 2, 7)
    canvas.rect(MCON, 1.2, 0.2, 1.4, 0.4)
    canvas.rect(MCON, 1.2, 10.2, 1.4, 10.4)
    canvas.label(MET1_LABEL, "VDD", 1, 0.5)
    canvas.label(MET1_LABEL, "VSS", 1, 10.5)


@ENGINES
def test_metal_short_reports_the_island_the_labels_and_the_path(
    tmp_path, monkeypatch, ratio
):
    """Both expansion engines give the same answer, and the bridge is the
    middle shape of a three-shape path."""
    monkeypatch.setattr(erc_short_location, "_INDEXED_COST_RATIO", ratio)
    canvas = _Canvas()
    _straps(canvas)
    finding = _short(_run(tmp_path, canvas))

    assert finding["via"] == "metal"
    assert finding["layer"] == "met1"
    assert finding["bbox"] == {"left": 0, "bottom": 0, "right": 100000, "top": 2500}
    assert finding["islands"] is None
    assert finding["label_count"] == 2
    assert finding["labels"] == [
        {"net": "VDD", "layer": "met1", "x": 1000, "y": 1000},
        {"net": "VSS", "layer": "met1", "x": 99000, "y": 1000},
    ]
    assert finding["path"] == [
        _shape("met1", 0, 0, 70, 2.5),
        _shape("met1", 70, 1, 70.3, 1.5),
        _shape("met1", 70.3, 0, 100, 2.5),
    ]
    assert finding["path_shape_count"] == 3
    assert finding["path_bbox"] == finding["bbox"]


def test_path_through_a_via_lists_the_via_shape(tmp_path):
    canvas = _Canvas()
    canvas.rect(MET1, 0, 0, 50, 2.5)
    canvas.rect(VIA1, 25, 1, 25.3, 1.3)
    canvas.rect(MET2, 20, 1, 30, 1.3)
    canvas.label(MET1_LABEL, "VDD", 5, 1)
    canvas.label(MET2_LABEL, "VSS", 28, 1.15)
    finding = _short(_run(tmp_path, canvas))

    assert finding["path"] == [
        _shape("met1", 0, 0, 50, 2.5),
        _shape("via1", 25, 1, 25.3, 1.3),
        _shape("met2", 20, 1, 30, 1.3),
    ]
    assert finding["layer"] == "met1"
    assert finding["labels"][1] == {
        "net": "VSS",
        "layer": "met2",
        "x": 28000,
        "y": 1150,
    }


def test_both_labels_on_one_polygon_is_a_one_shape_path(tmp_path):
    canvas = _Canvas()
    canvas.rect(MET1, 0, 0, 10, 2.5)
    canvas.label(MET1_LABEL, "VDD", 1, 1)
    canvas.label(MET1_LABEL, "VSS", 9, 1)
    finding = _short(_run(tmp_path, canvas))

    assert finding["path"] == [_shape("met1", 0, 0, 10, 2.5)]
    assert finding["path_shape_count"] == 1


def test_the_path_runs_between_the_closest_label_pair(tmp_path):
    """A second VDD label sits one shape further from VSS than the first:
    the path still starts at the nearer shape, whose label is listed first."""
    canvas = _Canvas()
    _straps(canvas)
    canvas.rect(MET1, 0, 2.5, 2, 3.5)
    canvas.label(MET1_LABEL, "VDD", 1, 3)
    finding = _short(_run(tmp_path, canvas))

    assert finding["path"][0] == _shape("met1", 0, 0, 70, 2.5)
    assert finding["path_shape_count"] == 3
    assert finding["label_count"] == 3
    vdd = [e["y"] for e in finding["labels"] if e["net"] == "VDD"]
    assert vdd == [1000, 3000]
    assert finding["bbox"]["top"] == 3500


def test_a_declared_device_body_keeps_the_path_off_the_body(tmp_path):
    canvas = _Canvas()
    _resistor_and_bridge(canvas)

    through_body = _short(_run(tmp_path, canvas))["path"]
    assert [s["layer"] for s in through_body] == ["met1", "mcon", "li1", "mcon", "met1"]
    assert through_body[2] == _shape("li1", 1, 0, 2, 11)

    cut = _short(_run(tmp_path, canvas, devices=[{"body_layer": "100/0", "on": "li1"}]))
    assert cut["path"][0] == _shape("met1", 0, 0, 20, 1)
    assert _shape("met1", 99, 1, 100, 10) in cut["path"]
    assert cut["path"][-1] == _shape("met1", 0, 10, 20, 11)
    assert {s["layer"] for s in cut["path"]} == {"met1"}
    assert cut["path_shape_count"] == len(cut["path"]) == 11


def test_no_short_runs_no_path_search(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the path search ran on a layout with no metal short")

    monkeypatch.setattr(erc_short_location, "_shortest_path", forbidden)
    canvas = _Canvas()
    canvas.rect(MET1, 0, 0, 10, 2.5)
    canvas.label(MET1_LABEL, "VDD", 1, 1)
    canvas.rect(MET1, 20, 0, 30, 2.5)
    canvas.label(MET1_LABEL, "VSS", 21, 1)
    report = _run(tmp_path, canvas)

    assert report["erc_findings"] == []
    assert report["erc_status"] == "clean"


def test_caps_are_disclosed_with_the_full_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(erc_short_location, "LABEL_CAP", 2)
    monkeypatch.setattr(erc_short_location, "PATH_CAP", 2)
    canvas = _Canvas()
    _straps(canvas)
    for x in (9, 5):
        canvas.label(MET1_LABEL, "VDD", x, 1)
    canvas.label(MET1_LABEL, "VSS", 75, 1)
    finding = _short(_run(tmp_path, canvas))

    assert [(e["net"], e["x"]) for e in finding["labels"]] == [
        ("VDD", 1000),
        ("VDD", 5000),
        ("VSS", 75000),
        ("VSS", 99000),
    ]
    assert finding["label_count"] == 5
    assert finding["path"] == [
        _shape("met1", 0, 0, 70, 2.5),
        _shape("met1", 70.3, 0, 100, 2.5),
    ]
    assert finding["path_shape_count"] == 3
    assert finding["path_bbox"] == finding["bbox"]


def test_a_path_that_cannot_be_walked_is_reported_as_absent(
    tmp_path, monkeypatch, capsys
):
    """A degenerate graph degrades to "no path" -- the island and the labels
    still locate the short -- rather than raising."""
    real = erc_short_location._labelled

    def vss_without_shapes(cluster, label_layers, name):
        found = real(cluster, label_layers, name)
        return found if name == "VDD" else found._replace(shapes={})

    monkeypatch.setattr(erc_short_location, "_labelled", vss_without_shapes)
    canvas = _Canvas()
    _straps(canvas)
    finding = _short(_run(tmp_path, canvas))

    assert finding["path"] is None
    assert finding["path_shape_count"] is None
    assert finding["path_bbox"] is None
    assert finding["bbox"] == {"left": 0, "bottom": 0, "right": 100000, "top": 2500}
    assert [e["net"] for e in finding["labels"]] == ["VDD", "VSS"]
    assert finding["label_count"] == 2
    gds, spec = _write(tmp_path, canvas)
    assert main(["erc", gds, spec]) == 3
    assert "path: none found between the labels" in capsys.readouterr().out


def test_a_location_that_cannot_be_computed_never_hides_the_short(
    tmp_path, monkeypatch, capsys
):
    """The location is evidence: a failure inside it is warned about and the
    finding reported without it, never raised."""

    def broken(self, cluster_id, net, other_net):
        raise RuntimeError("bad geometry")

    monkeypatch.setattr(erc_short_location._Locator, "_locate", broken)
    canvas = _Canvas()
    _straps(canvas)
    finding = _short(_run(tmp_path, canvas))

    assert finding["bbox"] is None and "labels" not in finding
    assert "could not locate the short of 'VDD' and 'VSS': bad geometry" in (
        capsys.readouterr().err
    )


def test_two_runs_report_the_same_location(tmp_path):
    canvas = _Canvas()
    _resistor_and_bridge(canvas)
    first = _short(_run(tmp_path, canvas))
    second = _short(_run(tmp_path, canvas))

    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_multiply_driven_net_keeps_its_null_location(tmp_path):
    canvas = _Canvas()
    canvas.rect(MET1, 0, 0, 10, 2.5)
    canvas.label(MET1_LABEL, "VSS", 1, 1)
    canvas.label(MET1_LABEL, "SIG", 9, 1)
    nets = [{"name": "VSS", "kind": "supply"}, {"name": "SIG"}]
    finding = _run(tmp_path, canvas, nets=nets)["erc_findings"][0]

    assert finding["rule"] == "erc.multiply_driven_net"
    assert finding["layer"] is None and finding["bbox"] is None
    assert "labels" not in finding and "path" not in finding


def test_text_output_prints_the_location(tmp_path, capsys):
    canvas = _Canvas()
    _straps(canvas)
    gds, spec = _write(tmp_path, canvas)

    assert main(["erc", gds, spec]) == 3
    out = capsys.readouterr().out
    assert "shorted island: (0,0)-(100000,2500)  layer=met1" in out
    assert "labels: VDD (1000,1000) on met1 -> VSS (99000,1000) on met1" in out
    assert "2 on the island" in out
    assert "path: 3 shapes over (0,0)-(100000,2500)" in out
    assert "met1 (70000,1000)-(70300,1500)" in out


def _box(i):
    return _shape("met1", i, 0, i + 1, 0.2)


@ENGINES
def test_the_path_is_in_order_when_both_ends_grow(tmp_path, monkeypatch, ratio):
    """Stubs on the first box make the VDD frontier the larger one, so the
    search walks most of the way from the VSS side: the shapes still run
    from VDD to VSS, and the end label is the one on the last shape, not the
    second VSS label further off."""
    monkeypatch.setattr(erc_short_location, "_INDEXED_COST_RATIO", ratio)
    canvas = _Canvas()
    for i in range(8):
        canvas.rect(MET1, i, 0, i + 1, 0.2)
    for i in range(4):
        canvas.rect(MET1, 0.2 * i, 0.2, 0.2 * i + 0.1, 0.4)
    canvas.rect(MET1, 7.5, 0.2, 7.7, 5.2)
    canvas.rect(MET1, -3, 5, 7.5, 5.2)
    canvas.label(MET1_LABEL, "VDD", 0.1, 0.1)
    canvas.label(MET1_LABEL, "VSS", 7.9, 0.1)
    canvas.label(MET1_LABEL, "VSS", -2.9, 5.1)
    finding = _short(_run(tmp_path, canvas))

    assert finding["path"] == [_box(i) for i in range(8)]
    assert finding["path_shape_count"] == 8
    assert [(e["net"], e["x"]) for e in finding["labels"]] == [
        ("VDD", 100),
        ("VSS", 7900),
        ("VSS", -2900),
    ]


@ENGINES
def test_abutting_via_shapes_conduct_to_each_other(tmp_path, monkeypatch, ratio):
    """``klt erc`` connects touching shapes of one ``vias[]`` role, so a short
    through two abutting vias -- one on each metal -- has a path."""
    monkeypatch.setattr(erc_short_location, "_INDEXED_COST_RATIO", ratio)
    canvas = _Canvas()
    canvas.rect(MET1, 0, 0, 10, 1)
    canvas.rect(VIA1, 9.9, 0.2, 10.2, 0.5)
    canvas.rect(VIA1, 10.2, 0.2, 10.5, 0.5)
    canvas.rect(MET2, 10.4, 0, 20, 1)
    canvas.label(MET1_LABEL, "VDD", 1, 0.5)
    canvas.label(MET2_LABEL, "VSS", 19, 0.5)
    finding = _short(_run(tmp_path, canvas))

    assert finding["path"] == [
        _shape("met1", 0, 0, 10, 1),
        _shape("via1", 9.9, 0.2, 10.2, 0.5),
        _shape("via1", 10.2, 0.2, 10.5, 0.5),
        _shape("met2", 10.4, 0, 20, 1),
    ]


@ENGINES
def test_a_box_touch_without_contact_is_not_a_step(tmp_path, monkeypatch, ratio):
    """A triangle's box covers a rail its drawn edges never reach: the path
    goes the long way round, not across the box."""
    monkeypatch.setattr(erc_short_location, "_INDEXED_COST_RATIO", ratio)
    canvas = _Canvas()
    canvas.top.shapes(canvas.layout.layer(*MET1)).insert(
        kdb.Polygon(
            [
                kdb.Point(0, 0),
                kdb.Point(0, _um(10)),
                kdb.Point(_um(10), 0),
            ]
        )
    )
    canvas.rect(MET1, 9, 9, 11, 11)
    canvas.rect(MET1, -2, 9, 0, 11)
    canvas.rect(MET1, -2, 11, 11, 13)
    canvas.rect(MET1, -2, 0, 0, 9)
    canvas.label(MET1_LABEL, "VDD", 1, 1)
    canvas.label(MET1_LABEL, "VSS", 10, 10)
    finding = _short(_run(tmp_path, canvas))

    assert _shape("met1", -2, 11, 11, 13) in finding["path"]
    assert finding["path_shape_count"] == 4


def test_each_shorted_island_is_located_on_itself(tmp_path):
    canvas = _Canvas()
    _straps(canvas)
    canvas.rect(MET1, 0, 20, 10, 21)
    canvas.label(MET1_LABEL, "VBB", 1, 20.5)
    canvas.label(MET1_LABEL, "VCC", 9, 20.5)
    nets = SUPPLIES + [
        {"name": "VBB", "kind": "supply"},
        {"name": "VCC", "kind": "supply"},
    ]
    findings = {
        f["net"]: f
        for f in _run(tmp_path, canvas, nets=nets)["erc_findings"]
        if f["rule"] == "erc.supply_short"
    }

    assert findings["VDD"]["path_shape_count"] == 3
    assert findings["VBB"]["path"] == [_shape("met1", 0, 20, 10, 21)]
    assert findings["VBB"]["bbox"]["bottom"] == _um(20)


@pytest.mark.parametrize(("control", "shown"), _CONTROLS)
def test_text_shows_the_location_names_escaped(tmp_path, capsys, control, shown):
    """The location rows print the spec's names -- the island's role, both
    nets, the label roles and each path shape's role, a via's included -- so a
    control character in one stays on its row, as in every other row (#10761)."""
    a, b = f"VDD{control}x", f"VSS{control}x"
    canvas = _Canvas()
    canvas.rect(MET1, 0, 0, 50, 2.5)
    canvas.rect(VIA1, 25, 1, 25.3, 1.3)
    canvas.rect(MET2, 20, 1, 30, 1.3)
    canvas.label(MET1_LABEL, a, 5, 1)
    canvas.label(MET2_LABEL, b, 28, 1.15)
    gds, spec = tmp_path / "short.gds", tmp_path / "short.erc.json"
    canvas.layout.write(str(gds))
    declared = {
        "stackup": [
            {"name": "po|ly", "layer": "1/0", "role": "gate"},
            {"name": "me|t1", "layer": "5/0", "label_layer": "5/5"},
            {"name": "me|t2", "layer": "7/0", "label_layer": "7/5"},
        ],
        "vias": [{"name": "vi|a1", "layer": "6/0", "between": ["me|t1", "me|t2"]}],
        "nets": [{"name": n, "kind": "supply"} for n in ("VDD|x", "VSS|x")],
    }
    spec.write_text(json.dumps(_with_control(declared, control)))

    lines = _text_lines(capsys, ["erc", str(gds), str(spec)], 3)

    for row in (
        "    shorted island: (0,0)-(50000,2500)  layer=me|t1",
        "    labels: VDD|x (5000,1000) on me|t1 -> VSS|x (28000,1150) on me|t2"
        "  (2 on the island)",
        "      me|t1 (0,0)-(50000,2500)",
        "      vi|a1 (25000,1000)-(25300,1300)",
        "      me|t2 (20000,1000)-(30000,1300)",
    ):
        assert row.replace("|", shown) in lines

    print_short_location(
        {"net": a, "other_net": b, "labels": [], "label_count": 0, "bbox": None}
    )
    assert capsys.readouterr().out == (
        "    labels: VDD|x (no label reached) -> VSS|x (no label reached)"
        "  (0 on the island)\n"
    ).replace("|", shown)

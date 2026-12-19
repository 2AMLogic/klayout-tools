"""GF180 black-box poly terminals can conduct through leaf-to-leaf abutments."""

import hashlib
import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from test_extract import _spice_circuits

#: The leaf's wordline pin text on the poly label layer.
_WORDLINE_LABEL = ("WL", 30, 10, 500, 250)

#: The same pin declared in a request (issue #9145) for a macro that
#: stripped its leaf texts: `[layer, datatype, x, y]`, cell-local database units.
_DECLARED_WORDLINE = [[30, 10, 500, 250]]


def _write_array(gds, mode, *, leaf_labels=(_WORDLINE_LABEL,), metal_pin=False):
    layout = kdb.Layout()
    layout.dbu = 0.001
    leaf = layout.create_cell("LEAF")
    top = layout.create_cell("PROBE")
    poly = layout.layer(30, 0)
    leaf.shapes(poly).insert(kdb.Box(0, 0, 1000, 500))
    for text, layer, datatype, x, y in leaf_labels:
        leaf.shapes(layout.layer(layer, datatype)).insert(kdb.Text(text, x, y))
    if metal_pin:
        # Two Metal1 pads of one pin; the parent routes to the second only.
        metal = layout.layer(34, 0)
        leaf.shapes(metal).insert(kdb.Box(100, 100, 300, 300))
        leaf.shapes(metal).insert(kdb.Box(700, 100, 900, 300))
    for index in range(4):
        x = index * 1000
        if mode == "gap" and index >= 2:
            x += 100
        if mode == "isolated":
            x += index * 100
        transform = kdb.Trans(x, 0)
        if mode == "mirrored" and index % 2:
            transform = kdb.Trans(kdb.Trans.M90, x + 1000, 0)
        top.insert(kdb.CellInstArray(leaf.cell_index(), transform))
    top.shapes(poly).insert(kdb.Box(-1000, 0, 4000 if mode == "strap" else 600, 500))
    top.shapes(layout.layer(30, 10)).insert(kdb.Text("BUS", -500, 250))
    if metal_pin:
        top.shapes(layout.layer(34, 0)).insert(kdb.Box(700, 100, 3700, 300))
        top.shapes(layout.layer(34, 10)).insert(kdb.Text("SEL", 2000, 200))
    layout.write(str(gds))


@pytest.mark.parametrize(
    "mode", ["abut", "gap", "isolated", "strap", "explicit", "mirrored"]
)
def test_poly_terminal_continuity_and_top_interface(tmp_path, capsys, mode):
    gds, spice = tmp_path / "array.gds", tmp_path / "array.sp"
    _write_array(gds, mode)
    args = [
        "extract",
        str(gds),
        "--deck",
        "gf180mcu",
        "--top",
        "PROBE",
        "--top-cell-pins",
        "--abstract-cells",
        "LEAF",
        "-o",
        str(spice),
        "--format",
        "json",
    ]
    if mode == "explicit":
        args.extend(["--pins", "BUS"])
    assert main(args) == 0
    report = json.loads(capsys.readouterr().out)
    circuit = _spice_circuits(str(spice))["PROBE"]
    assert circuit["pins"] == ["BUS"]
    nodes = [card[1] for card in circuit["cards"] if card[0].startswith("X")]
    assert len(nodes) == 4
    if mode == "gap":
        assert nodes.count("BUS") == 2
        assert len(set(nodes)) == 2
    elif mode == "isolated":
        assert nodes.count("BUS") == 1
        assert len(set(nodes)) == 4
        assert sum("left unconnected" in warning for warning in report["warnings"]) == 3
    else:
        assert nodes == ["BUS"] * 4
        assert not any("left unconnected" in warning for warning in report["warnings"])
    assert report["device_count"] == 0


def _write_reference(path, leaf_pins=("WL",), top_pins=("BUS",)):
    """Four leaves on one net per pin, each pin of the top also a leaf pin."""
    path.write_text(
        f".subckt LEAF {' '.join(leaf_pins)}\n.ends LEAF\n"
        f".subckt PROBE {' '.join(top_pins)}\n"
        + "".join(f"X{index} {' '.join(leaf_pins)} LEAF\n" for index in range(4))
        + ".ends PROBE\n"
    )
    return str(path)


def _array_request(gds, reference, **layout_fields):
    """`klt lvs` of the array with `LEAF` abstracted and its instances kept."""
    return {
        "layout": {
            "file": str(gds),
            "deck": "gf180mcu",
            "top": "PROBE",
            "top_cell_pins": True,
            "abstract_cells": ["LEAF"],
            **layout_fields,
        },
        "reference": {"netlist": reference, "top": "PROBE", "form": "subckt-call"},
        "options": {"flatten_reference": ["LEAF"]},
    }


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("declared", [False, True], ids=["labelled", "declared"])
@pytest.mark.parametrize(
    ("mode", "expected_status", "layout_nets"),
    [("abut", "match", 1), ("mirrored", "match", 1), ("gap", "mismatch", 2)],
)
def test_gds_to_lvs_with_abstract_leaf_stubs(
    tmp_path, mode, expected_status, layout_nets, declared
):
    """Four leaves share one wordline while their poly terminals abut, plain
    or mirrored; a physical gap splits it. Issue #9145: with the leaf text
    stripped, `layout.abstract_cell_pins` declares it instead. The stream on
    disk keeps its bytes, the report carries its digest, and `--check --rerun`
    replays the declaration. A declared leaf names the request as its pin
    source (issue #9929)."""
    (tmp_path / ".git").mkdir()
    gds = tmp_path / "array.gds"
    _write_array(gds, mode, leaf_labels=() if declared else (_WORDLINE_LABEL,))
    reference = _write_reference(tmp_path / "reference.spice")
    layout_fields = {}
    if declared:
        layout_fields["abstract_cell_pins"] = {"LEAF": {"WL": _DECLARED_WORDLINE}}
    request = _array_request(gds, reference, **layout_fields)
    before = _sha256(gds)

    report = run_lvs(json.dumps(request))

    assert report["status"] == expected_status
    assert report["counts"]["pins"]["layout"] == 1
    assert report["counts"]["nets"]["layout"] == layout_nets
    assert _sha256(gds) == before == report["environment"]["layout_sha256"]
    assert report["provenance"]["input"] == {
        "content_hash": f"sha256:{before}",
        "role": "layout",
    }
    (entry,) = report["abstracted_cells"]
    assert (entry["pin_count"], entry["resolution_source"]) == (
        1,
        "request" if declared else "in_cell_labels",
    )
    if not declared:
        assert "abstract_cell_pins" not in report
        return
    assert report["abstract_cell_pins"] == {"LEAF": {"WL": _DECLARED_WORDLINE}}
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps(report))
    result = rerun_lvs_report(str(report_path))
    assert result["drift"] == []
    assert result["fresh"]["status"] == expected_status
    assert result["fresh"]["abstract_cell_pins"] == {"LEAF": {"WL": _DECLARED_WORDLINE}}


#: `SEL` access points on the Metal1 label layer: the first sits on the leaf's
#: isolated pad, the second on the pad the parent's route lands on.
_ISOLATED_PAD = (34, 10, 200, 200)
_ROUTED_PAD = (34, 10, 800, 200)


@pytest.mark.parametrize(
    ("sel_points", "expected_status"),
    [
        ([_ISOLATED_PAD, _ROUTED_PAD], "match"),
        ([_ISOLATED_PAD], "mismatch"),
    ],
    ids=["route-reached", "isolated-pad-only"],
)
def test_declared_metal_pin_resolves_like_in_cell_labels(
    tmp_path, sel_points, expected_status
):
    """A metal pin with two access points binds through the one the parent
    route reaches, and a pin declared on the isolated pad alone stays
    unconnected. Declared points give the same verdict and counts as the
    same texts drawn in the leaf (#9145); only the pin source differs: the
    leaf still draws `WL`, so the report names the file and the request
    (issue #9929)."""
    gds = tmp_path / "array.gds"
    reference = _write_reference(
        tmp_path / "reference.spice", ("WL", "SEL"), ("BUS", "SEL")
    )
    reports = {}
    for source in ("labelled", "declared"):
        labels = [_WORDLINE_LABEL]
        if source == "labelled":
            labels += [("SEL", 34, 10, x, y) for _layer, _datatype, x, y in sel_points]
        _write_array(gds, "abut", leaf_labels=labels, metal_pin=True)
        layout_fields = {}
        if source == "declared":
            layout_fields["abstract_cell_pins"] = {
                "LEAF": {"WL": _DECLARED_WORDLINE, "SEL": [list(p) for p in sel_points]}
            }
        reports[source] = run_lvs(
            json.dumps(_array_request(gds, reference, **layout_fields))
        )

    declared, labelled = reports["declared"], reports["labelled"]
    assert declared["status"] == expected_status
    assert declared["counts"] == labelled["counts"]
    assert declared["mismatches"] == labelled["mismatches"]
    assert declared["abstracted_cells"] == [
        {**entry, "resolution_source": "in_cell_labels+request"}
        for entry in labelled["abstracted_cells"]
    ]


def test_declared_pin_label_creates_a_missing_label_layer_in_memory():
    from klayout_tools.extract_abstract_pins import insert_pin_labels

    layout = kdb.Layout()
    leaf = layout.create_cell("LEAF")
    assert layout.find_layer(34, 10) is None

    insert_pin_labels(
        layout, [(leaf.cell_index(), (34, 10), kdb.Text("SEL", 800, 200))]
    )

    texts = kdb.Texts(leaf.shapes(layout.find_layer(34, 10)))
    assert [(text.string, text.x, text.y) for text in texts.each()] == [
        ("SEL", 800, 200)
    ]


def _extract_with_declared_pins(gds, **fields):
    from klayout_tools.extract import extract_netlist_from_layout

    return extract_netlist_from_layout(
        gds,
        "gf180mcu",
        top="PROBE",
        top_cell_pins_only=True,
        abstract_cell_patterns=("LEAF",),
        detect_dead_metal=False,
        **fields,
    )


def test_extraction_takes_the_json_shaped_declaration(tmp_path):
    """`extract_netlist_from_layout` validates a declaration itself: the JSON
    shape (lists) is accepted as given, and a malformed pin or point is an
    `ExtractError` naming the entry rather than a traceback."""
    from klayout_tools.extract import ExtractError

    gds = str(tmp_path / "array.gds")
    _write_array(gds, "abut", leaf_labels=())
    netlist, *_rest = _extract_with_declared_pins(
        gds, abstract_cell_pins={"LEAF": {"WL": [[30, 10, 500, 250]]}}
    )
    assert [pin.name() for pin in netlist.circuit_by_name("LEAF").each_pin()] == ["WL"]

    for declared, message in [
        (
            {"LEAF": {"WL": []}},
            r"abstract_cell_pins\.LEAF\.WL must be a non-empty array",
        ),
        (
            {"LEAF": {"WL": "WL"}},
            r"abstract_cell_pins\.LEAF\.WL must be a non-empty array",
        ),
        (
            {"LEAF": {"WL": [[30, 10, 500]]}},
            r"abstract_cell_pins\.LEAF\.WL\[0\] must be a \[layer, datatype, x, y\]",
        ),
        (
            {"LEAF": {"WL": [[30, 10, 500.0, 250]]}},
            r"abstract_cell_pins\.LEAF\.WL\[0\] must be a \[layer, datatype, x, y\]",
        ),
        ({"LEAF": ["WL"]}, r"abstract_cell_pins\.LEAF must be a non-empty mapping"),
    ]:
        with pytest.raises(ExtractError, match=message):
            _extract_with_declared_pins(gds, abstract_cell_pins=declared)


def test_extraction_refuses_declared_pins_no_abstract_cells_select(tmp_path):
    """A declaration beside an empty `abstract_cell_patterns` is an error at
    the extraction API too, not a silent no-op."""
    from klayout_tools.extract import ExtractError, extract_netlist_from_layout

    gds = str(tmp_path / "array.gds")
    _write_array(gds, "abut", leaf_labels=(_WORDLINE_LABEL,))
    with pytest.raises(ExtractError, match=r"'LEAF'.*selects no instance of it.*none"):
        extract_netlist_from_layout(
            gds,
            "gf180mcu",
            top="PROBE",
            abstract_cell_pins={"LEAF": {"WL": [[30, 10, 500, 250]]}},
        )


def test_retained_poly_counts_as_a_declared_layer_landing():
    from klayout_tools.extract_abstract import _probe_single_abstract_pin_point

    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    poly_layer = layout.layer(1, 0)
    terminal_layer = layout.layer(2, 0)
    top.shapes(poly_layer).insert(kdb.Box(200, 200, 300, 300))
    top.shapes(terminal_layer).insert(kdb.Box(0, 0, 100, 100))
    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top, []))
    poly = l2n.make_layer(poly_layer, "poly")
    terminal = l2n.make_layer(terminal_layer, "abstract_terminal_poly")
    l2n.connect(poly)
    l2n.connect(terminal)
    l2n.extract_netlist()

    point = kdb.Point(50, 50)
    net, declared = _probe_single_abstract_pin_point(
        l2n, point, "poly", [("poly", poly), ("poly", terminal)]
    )
    assert net is not None and declared
    assert net.cluster_id == l2n.probe_net(terminal, point).cluster_id


def _stub_lvs(gds, tmp_path, leaf_pins, nodes):
    """`klt lvs` of the array with `LEAF` abstracted, against a reference
    whose `LEAF` stub declares ``leaf_pins`` and whose four instances each
    bind ``nodes`` to it."""
    reference = tmp_path / "reference.spice"
    reference.write_text(
        f".subckt LEAF {leaf_pins}\n.ends LEAF\n.subckt PROBE BUS\n"
        + "".join(f"X{index} {nodes}\n" for index in range(4))
        + ".ends PROBE\n"
    )
    request = tmp_path / "lvs.json"
    request.write_text(
        json.dumps(
            {
                "layout": {
                    "file": str(gds),
                    "deck": "gf180mcu",
                    "top": "PROBE",
                    "top_cell_pins": True,
                    "abstract_cells": ["LEAF"],
                },
                "reference": {
                    "netlist": str(reference),
                    "top": "PROBE",
                    "form": "subckt-call",
                },
                "options": {"flatten_reference": ["LEAF"]},
            }
        )
    )
    return run_lvs(str(request))


def _pin_errors(report):
    """The `pin.*` errors alone: the deck's unused-device-class warnings and
    any other non-pin finding may coexist with them."""
    return [
        m
        for m in report["mismatches"]
        if m["category"].startswith("pin.") and m["severity"] == "error"
    ]


@pytest.mark.parametrize(
    ("leaf_pins", "nodes", "expected_status", "absent"),
    [
        ("WL", "BUS LEAF", "match", []),
        ("WL EXTRA", "BUS BUS LEAF", "mismatch", ["EXTRA"]),
        ("", "LEAF", "match", []),
    ],
    ids=["control", "reference-stub-has-extra-pin", "layout-only-extra-pin"],
)
def test_reference_stub_pin_the_abstract_leaf_lacks(
    tmp_path, leaf_pins, nodes, expected_status, absent
):
    """Issue #9149: a reference stub pin the extracted `LEAF` does not declare
    is a `pin.unmatched` error attributed to `LEAF` and a mismatch, also when
    both stub terminals land on the same parent net. The one-pin control stays
    a match with no pin error, and so does a stub declaring fewer pins than
    the layout cell: only a pin the layout lacks is reported."""
    gds = tmp_path / "array.gds"
    _write_array(gds, "abut")

    report = _stub_lvs(gds, tmp_path, leaf_pins, nodes)

    assert report["status"] == expected_status
    errors = _pin_errors(report)
    assert [error["net"]["reference"] for error in errors] == absent
    if not absent:
        return
    (error,) = errors
    assert error["category"] == "pin.unmatched"
    assert error["side"] == "reference"
    assert error["net"] == {"layout": None, "reference": "EXTRA"}
    assert error["circuit"] == {"layout": "LEAF", "reference": "LEAF"}
    assert error["details"] == {
        "layout_pins": ["WL"],
        "reference_pins": ["WL", "EXTRA"],
    }
    assert error["description"] == (
        "abstracted cell 'LEAF': reference stub declares 2 pin(s) (WL, EXTRA) "
        "but the extracted layout cell declares 1 (WL); reference pin 'EXTRA' "
        "has no counterpart on the layout side"
    )
    assert report["category_error_counts"] == {"pin.unmatched": 1}
    assert report["error_count"] == 1

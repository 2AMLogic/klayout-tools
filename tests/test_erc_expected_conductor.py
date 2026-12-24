"""Label reachability and drawn conductor within per-net ERC footprints."""

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.erc import ErcError, run_erc, validate_erc_spec


def _spec(tmp_path, *, wire="wire", **net_fields):
    """A spec whose conductor the footprint is measured on is named ``wire``."""
    path = tmp_path / "spec.json"
    path.write_text(
        json.dumps(
            {
                "stackup": [
                    {
                        "name": "gate",
                        "role": "gate",
                        "layer": "1/0",
                        "active_layer": "4/0",
                    },
                    {"name": wire, "layer": "2/0", "label_layer": "2/5"},
                    {"name": "bridge", "layer": "3/0"},
                ],
                "vias": [{"name": "via", "layer": "5/0", "between": [wire, "bridge"]}],
                "nets": [{"name": "P", "kind": "supply", **net_fields}],
            }
        )
    )
    return str(path)


def _layout(tmp_path, *, severed, bridge=False, other_label=False):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    wire = top.shapes(layout.layer(2, 0))
    wire.insert(kdb.Box(0, 10, 20, 12))  # Independent unlabelled wire
    wire.insert(kdb.Box(0, 0, 5 if severed else 20, 2))
    if severed:
        wire.insert(kdb.Box(6, 0, 20, 2))
    labels = top.shapes(layout.layer(2, 5))
    labels.insert(kdb.Text("P", 2, 1))
    if other_label:
        labels.insert(kdb.Text("Q", 12, 1))
    if bridge:
        # Both vias land outside the measured window (x=2..18).
        top.shapes(layout.layer(3, 0)).insert(kdb.Box(0, 0, 20, 2))
        for x in (0, 19):
            top.shapes(layout.layer(5, 0)).insert(kdb.Box(x, 0, x + 1, 2))
    path = tmp_path / "fixture.gds"
    layout.write(str(path))
    return str(path)


@pytest.mark.parametrize("severed", [False, True])
def test_compact_cli_grades_only_expected_wire(tmp_path, capsys, severed):
    gds = _layout(tmp_path, severed=severed)
    spec = _spec(tmp_path, expected_conductor_boxes={"wire": [[0, 0, 0.020, 0.002]]})
    result = main(
        ["erc", gds, spec, "--findings-only", "--compact", "--format", "json"]
    )
    assert result == (3 if severed else 4)
    report = json.loads(capsys.readouterr().out)
    assert report["nets"][0]["matched_islands"] == 1
    assert report["erc_status"] == ("violations" if severed else "clean")
    assert [
        (f["rule"], f["net"], f["layer"], f["bbox"]) for f in report["erc_findings"]
    ] == (
        [
            (
                "erc.missing_conductor",
                "P",
                "wire",
                {"left": 5, "bottom": 0, "right": 6, "top": 2},
            ),
            (
                "erc.unreachable_conductor",
                "P",
                "wire",
                {"left": 6, "bottom": 0, "right": 20, "top": 2},
            ),
        ]
        if severed
        else []
    )


@pytest.mark.parametrize("bridge", [False, True])
def test_reachability_uses_full_graph_then_clips(tmp_path, bridge):
    gds = _layout(tmp_path, severed=True, bridge=bridge, other_label=True)
    # Overlapping boxes span the gap and only part of Q's conductor.
    footprint = {"wire": [[0.002, 0, 0.012, 0.002], [0.004, 0, 0.018, 0.002]]}
    report = run_erc(gds, _spec(tmp_path, expected_conductor_boxes=footprint))
    assert [
        (f["rule"], f["bbox"]["left"], f["bbox"]["right"])
        for f in report["erc_findings"]
    ] == (
        [("erc.missing_conductor", 5, 6)]
        if bridge
        else [("erc.missing_conductor", 5, 6), ("erc.unreachable_conductor", 6, 18)]
    )


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {},
        {"wire": []},
        {"via": [[0, 0, 1, 1]]},
        {"wire": [1, 2, 3, 4]},
        {"wire": [[0, 0, True, 1]]},
        {"wire": [[1, 0, 0, 1]]},
    ],
)
def test_invalid_footprint(tmp_path, value):
    with pytest.raises(ErcError, match=r"nets\[0\].expected_conductor_boxes"):
        validate_erc_spec(_spec(tmp_path, expected_conductor_boxes=value))


@pytest.mark.parametrize(
    "conflict",
    [
        {"roles": ["wire"]},
        {"unlabelled_allowed_boxes": []},
        {"unlabelled_allow_device_connected": False},
        {"extractor_global": True},
    ],
)
def test_footprint_conflicts(tmp_path, conflict):
    spec = _spec(
        tmp_path, expected_conductor_boxes={"wire": [[0, 0, 1, 1]]}, **conflict
    )
    with pytest.raises(ErcError, match="expected_conductor_boxes"):
        validate_erc_spec(spec)


def test_each_box_must_survive_grid_conversion(tmp_path):
    boxes = [[0, 0, 1, 1], [0, 0.0101, 1, 0.0102]]
    spec = _spec(tmp_path, expected_conductor_boxes={"wire": boxes})
    validate_erc_spec(spec)  # Grid size is only known when the layout is read.
    with pytest.raises(ErcError, match=r"expected_conductor_boxes.*wire.*\[1\].*grid"):
        run_erc(_layout(tmp_path, severed=False), spec)


@pytest.mark.parametrize("extent", [1e300, 1e12], ids=["1e300", "1e12"])
def test_out_of_range_box_exits_through_the_error_envelope(tmp_path, capsys, extent):
    """A finite coordinate the layout grid cannot hold is a spec error, not a
    traceback. KLayout reports ``1e300`` as a bare ``RuntimeError`` wrapping an
    ``OverflowError`` and ``1e12`` as a ``TypeError``; the former used to escape
    ``klt erc`` with an empty stdout and no envelope (issue #9835)."""
    gds = _layout(tmp_path, severed=False)
    spec = _spec(
        tmp_path, expected_conductor_boxes={"wire": [[0.0, 0.0, extent, extent]]}
    )
    assert main(["erc", gds, spec, "--format", "json"]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    envelope = json.loads(streams.err)
    assert "schema_version" in envelope
    assert envelope["error"]["command"] == "erc"
    message = envelope["error"]["message"]
    assert "expected_conductor_boxes.wire[0]" in message
    assert "exceeds the layout grid range" in message


def test_absent_conductors_report_each_missing_region_by_role(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP")
    gds = tmp_path / "empty.gds"
    layout.write(str(gds))
    boxes = {
        "wire": [[0, 0, 0.01, 0.01], [0.02, 0, 0.03, 0.01]],
        "bridge": [[0, 0, 0.03, 0.01]],
    }
    report = run_erc(str(gds), _spec(tmp_path, expected_conductor_boxes=boxes))
    assert report["nets"][0]["expected_conductor_boxes"] == boxes
    assert report["nets"][0]["matched_islands"] == 0
    assert sorted(
        (f["layer"], f["bbox"]["left"], f["bbox"]["right"])
        for f in report["erc_findings"]
        if f["rule"] == "erc.missing_conductor"
    ) == [("bridge", 0, 30), ("wire", 0, 10), ("wire", 20, 30)]
    assert [
        f["rule"]
        for f in report["erc_findings"]
        if f["rule"] != "erc.missing_conductor"
    ] == ["erc.unconnected_net"]


def test_footprint_reaches_all_matching_instances_in_top_coordinates(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.01
    top = layout.create_cell("TOP")
    child = layout.create_cell("SEGMENT")
    child.shapes(layout.layer(2, 0)).insert(kdb.Box(0, 0, 20, 2))
    child.shapes(layout.layer(2, 5)).insert(kdb.Text("P", 2, 1))
    for x in (-30, 30):
        top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(x, 10)))
    gds = tmp_path / "instances.gds"
    layout.write(str(gds))
    boxes = {"wire": [[-0.30, 0.10, -0.10, 0.12], [0.30, 0.10, 0.50, 0.12]]}
    report = run_erc(
        str(gds), _spec(tmp_path, islands=2, expected_conductor_boxes=boxes)
    )
    assert report["nets"][0]["matched_islands"] == 2
    assert report["erc_findings"] == []


#: A ``stackup[].name`` a spec may hold (issue #10818): an erase-line escape
#: code, a carriage return and two line breaks, each followed by a row a
#: reader of the error line could take for a report's own.
_FORGED = "wire\x1b[2K\r1\nerc_status: clean\nerc_findings: 0"

#: How the text error line shows ``_FORGED``: each control character as the
#: escape ``repr`` gives it.
_SHOWN = "wire\\x1b[2K\\r1\\nerc_status: clean\\nerc_findings: 0"

#: Each footprint the layout's grid refuses, and what the error then says
#: after the role's name.
_GRID_REFUSED = [
    pytest.param(
        [[0.0, 0.0, 1e12, 1e12]],
        "[0]: box [0.0, 0.0, 1000000000000.0, 1000000000000.0] um exceeds the "
        "layout grid range (dbu 0.001 um); shrink it to coordinates the layout "
        "can hold",
        id="overflow",
    ),
    pytest.param(
        [[0, 0, 1, 1], [0, 0.0101, 1, 0.0102]],
        "[1] collapses on the layout grid",
        id="collapse",
    ),
]


def _grid_error(wire: str, said: str) -> str:
    """The error for a box of the role ``wire`` the grid refuses."""
    return f"net 'P' expected_conductor_boxes.{wire}{said}"


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("mode", ["run", "--rerun"])
@pytest.mark.parametrize(("boxes", "said"), _GRID_REFUSED)
def test_box_the_grid_refuses_shows_the_role_escaped(
    tmp_path, capsys, monkeypatch, boxes, said, mode, fmt
):
    """An expected box the layout's grid cannot hold names the role as the
    spec wrote it. In text each control character in the name shows as one
    escape on the one line the error is printed on; the JSON message holds
    the name as the spec does. ``--rerun`` reaches the error through a
    committed report whose spec changed since to one the grid refuses."""
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    _layout(tmp_path, severed=False)
    if mode == "--rerun":
        _spec(tmp_path, expected_conductor_boxes={"wire": [[0, 0, 0.020, 0.002]]})
        # ``not_checked``: no gate in the cell, and a report is committed.
        assert main(["erc", "fixture.gds", "spec.json", "-o", "report.json"]) == 4
        capsys.readouterr()
    for wire, shown in (("wire", "wire"), (_FORGED, _SHOWN)):
        _spec(tmp_path, wire=wire, expected_conductor_boxes={wire: boxes})
        target = {
            "run": ["fixture.gds", "spec.json"],
            "--rerun": ["--check", "report.json", "--rerun"],
        }[mode]
        assert main(["erc", *target, "--format", fmt]) == 1
        streams = capsys.readouterr()
        assert streams.out == ""
        if fmt == "text":
            assert streams.err == f"klt erc: {_grid_error(shown, said)}\n"
        else:
            assert json.loads(streams.err) == {
                "schema_version": 1,
                "error": {"command": "erc", "message": _grid_error(wire, said)},
            }


@pytest.mark.parametrize(("boxes", "said"), _GRID_REFUSED)
def test_grid_error_carries_the_role(tmp_path, boxes, said):
    """A library caller gets the message as composed, and the error carries
    the role name it shows for the text error line."""
    gds = _layout(tmp_path, severed=False)
    spec = _spec(tmp_path, wire=_FORGED, expected_conductor_boxes={_FORGED: boxes})

    with pytest.raises(ErcError) as excinfo:
        run_erc(gds, spec)

    assert str(excinfo.value) == _grid_error(_FORGED, said)
    assert excinfo.value.carried == (_FORGED,)

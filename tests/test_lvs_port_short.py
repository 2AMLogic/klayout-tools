"""Two reference ports drawn on one layout conductor: ``pin.short`` (#11759).

The layout is the issue's routing-only sg13g2 cell: two TopMetal1 pads
labelled ``A`` and ``B``, optionally joined by a TopMetal2 strap and two vias,
against a reference subcircuit with ports and no devices.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools import lvs, lvs_port_short
from klayout_tools.cli import main
from klayout_tools.lvs_checkpoint import record_checkpoint_state
from klayout_tools.lvs_port_short import port_short_findings, stage_port_label_nets

PAD_METAL = (126, 0)
PAD_LABEL = (126, 25)
STRAP_METAL = (134, 0)
STRAP_VIA = (133, 0)

#: The pad labels of the issue's cell, as ``(text, x_um, y_um)``.
LABELS = (("A", 3, 4), ("B", 15, 4))


@pytest.fixture
def tmp_path(tmp_path):
    """A ``.git`` marker, so the report's repo-relative layout path replays."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _cell_request(
    tmp_path: Path,
    *,
    strapped: bool = True,
    labels: tuple[tuple[str, float, float], ...] = LABELS,
    child_labels: tuple[tuple[str, float, float], ...] = (),
    ports: str = "A B",
    label_layer: tuple[int, int] = PAD_LABEL,
    layout_options: dict | None = None,
    options: dict | None = None,
) -> Path:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")

    def box(cell, layer, x0, y0, x1, y1):
        shape = kdb.DBox(x0, y0, x1, y1).to_itype(layout.dbu)
        cell.shapes(layout.layer(*layer)).insert(shape)

    def text(cell, string, x, y):
        shape = kdb.DText(string, x, y).to_itype(layout.dbu)
        cell.shapes(layout.layer(*label_layer)).insert(shape)

    box(top, PAD_METAL, 0, 0, 6, 18)
    box(top, PAD_METAL, 12, 0, 18, 18)
    for label in labels:
        text(top, *label)
    if child_labels:
        child = layout.create_cell("child")
        for label in child_labels:
            text(child, *label)
        top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    if strapped:
        box(top, STRAP_METAL, 0, 9, 18, 15)
        box(top, STRAP_VIA, 2, 11, 4, 13)
        box(top, STRAP_VIA, 14, 11, 16, 13)
    layout.write(str(tmp_path / "cell.gds"))
    (tmp_path / "ref.spice").write_text(f".subckt top {ports}\n.ends\n")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.lvs.request/1",
                "engine": "klayout",
                "layout": {
                    "file": "cell.gds",
                    "deck": "sg13g2",
                    "top": "top",
                    **(layout_options or {}),
                },
                "reference": {"netlist": "ref.spice", "top": "top"},
                "options": options or {},
            }
        )
    )
    return request


def _set_options(request: Path, **options: bool) -> str:
    """Rewrite only the request's options: a rewritten GDS has a new header
    timestamp, so a new digest, and no checkpoint would stand for it."""
    content = json.loads(request.read_text())
    content["options"] = options
    request.write_text(json.dumps(content))
    return str(request)


def _shorts(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == "pin.short"]


def _assert_a_b_short(report: dict) -> None:
    assert report["status"] == "mismatch"
    (finding,) = _shorts(report)
    assert finding["severity"] == "error"
    assert finding["side"] == "layout"
    assert finding["net"]["layout"] == "A|B"
    assert finding["net"]["reference"] is None
    assert finding["details"] == {
        "ports": ["A", "B"],
        "labels": [
            {"text": "A", "x_um": 3.0, "y_um": 4.0},
            {"text": "B", "x_um": 15.0, "y_um": 4.0},
        ],
    }
    assert report["category_error_counts"]["pin.short"] == 1


@pytest.mark.parametrize(
    "options", [{}, {"supply_nets": []}, {"supply_nets": ["A", "B"]}]
)
def test_cli_reports_shorted_reference_ports(tmp_path, capsys, options):
    request = _cell_request(tmp_path, options=options)

    exit_code = main(["lvs", str(request), "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 3
    _assert_a_b_short(report)
    assert report["counts"]["nets"]["layout"] == 1


def test_unstrapped_ports_match_without_the_finding(tmp_path, capsys):
    request = _cell_request(tmp_path, strapped=False)

    exit_code = main(["lvs", str(request), "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["status"] == "match"
    assert not _shorts(report)


@pytest.mark.parametrize(
    "labels",
    [
        pytest.param((("A", 3, 4), ("A", 15, 4)), id="one-name-drawn-twice"),
        pytest.param((("A", 3, 4), ("a", 15, 4)), id="one-name-in-two-cases"),
        pytest.param((("A|B", 3, 4),), id="one-literal-joined-text"),
        pytest.param((("A", 3, 4), ("NOTE", 15, 4)), id="label-outside-port-set"),
    ],
)
def test_one_port_name_on_a_conductor_is_not_a_short(tmp_path, labels):
    report = lvs.run_lvs(str(_cell_request(tmp_path, labels=labels)))

    assert not _shorts(report)


def test_labels_match_ports_without_regard_to_case(tmp_path):
    request = _cell_request(tmp_path, labels=(("a", 3, 4), ("b", 15, 4)))

    (finding,) = _shorts(lvs.run_lvs(str(request)))

    assert finding["details"]["ports"] == ["A", "B"]
    assert [label["text"] for label in finding["details"]["labels"]] == ["a", "b"]


def test_only_labels_naming_reference_ports_are_listed(tmp_path):
    labels = (*LABELS, ("NOTE", 3, 8))

    (finding,) = _shorts(lvs.run_lvs(str(_cell_request(tmp_path, labels=labels))))

    assert finding["details"]["ports"] == ["A", "B"]
    assert [label["text"] for label in finding["details"]["labels"]] == ["A", "B"]


def test_a_sub_cell_label_does_not_trigger_routing_extraction(tmp_path, monkeypatch):
    # A and child label B share one extracted net. The other top label C is
    # on a separate net, so there is no pair of top labels to check.
    request = _cell_request(
        tmp_path,
        strapped=False,
        labels=(("A", 3, 4), ("C", 15, 4)),
        child_labels=(("B", 3, 6),),
        ports="A B C",
    )

    def unexpected_extraction(*args):
        pytest.fail("routing extraction ran without two top-cell labels on a net")

    monkeypatch.setattr(lvs_port_short, "_drawn_label_islands", unexpected_extraction)
    report = lvs.run_lvs(str(request))

    assert "A|B" in {
        row["layout"] for row in report["net_correspondence"] if row["layout"]
    }
    assert not _shorts(report)


def test_sub_cell_labels_do_not_hide_a_top_cell_short(tmp_path):
    request = _cell_request(tmp_path, child_labels=(("Y", 3, 6),))

    (finding,) = _shorts(lvs.run_lvs(str(request)))

    assert finding["details"]["ports"] == ["A", "B"]


def test_overridden_label_layers_are_read(tmp_path):
    request = _cell_request(
        tmp_path,
        label_layer=(126, 7),
        layout_options={"label_layers": {"metal5": [126, 7]}},
    )

    _assert_a_b_short(lvs.run_lvs(str(request)))


@pytest.mark.parametrize("hierarchical", [False, True])
def test_sky130_strap_shorts_ports_with_or_without_hierarchy(tmp_path, hierarchical):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    metal, label = layout.layer(68, 20), layout.layer(68, 5)
    top.shapes(metal).insert(kdb.Box(0, 0, 10000, 1000))
    top.shapes(label).insert(kdb.Text("A", kdb.Trans(500, 500)))
    top.shapes(label).insert(kdb.Text("B", kdb.Trans(9500, 500)))
    layout.write(str(tmp_path / "strap.gds"))
    (tmp_path / "ref.spice").write_text(".subckt top A B\n.ends\n")
    request = {
        "layout": {
            "file": str(tmp_path / "strap.gds"),
            "deck": "sky130",
            "hierarchical": hierarchical,
        },
        "reference": {"netlist": str(tmp_path / "ref.spice")},
    }

    (finding,) = _shorts(lvs.run_lvs(json.dumps(request)))

    assert finding["details"]["ports"] == ["A", "B"]


def test_poly_short_does_not_require_a_metal_stack(tmp_path, monkeypatch):
    # Keep the main extractor on its curated deck and exercise a metal-free
    # routing check, including any surplus via definitions.
    deck = lvs_port_short.get_extraction_deck("sky130")
    poly_only = replace(deck, metals=(), metal_labels=())
    monkeypatch.setattr(lvs_port_short, "get_extraction_deck", lambda *_: poly_only)
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    top.shapes(layout.layer(66, 20)).insert(kdb.Box(0, 0, 10000, 1000))
    labels = top.shapes(layout.layer(66, 5))
    labels.insert(kdb.Text("A", kdb.Trans(500, 500)))
    labels.insert(kdb.Text("B", kdb.Trans(9500, 500)))
    layout.write(str(tmp_path / "poly.gds"))
    (tmp_path / "ref.spice").write_text(".subckt top A B\n.ends\n")
    request = {
        "layout": {"file": str(tmp_path / "poly.gds"), "deck": "sky130"},
        "reference": {"netlist": str(tmp_path / "ref.spice")},
    }

    (finding,) = _shorts(lvs.run_lvs(json.dumps(request)))

    assert finding["details"]["ports"] == ["A", "B"]


def test_ports_joined_only_through_the_substrate_are_not_a_short(tmp_path):
    # Two labelled sky130 substrate taps: one extracted net, no wire between.
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    for name, x in (("A", 0), ("B", 10000)):
        for layer, box in (
            ((65, 44), kdb.Box(x, 0, x + 400, 400)),
            ((66, 44), kdb.Box(x + 100, 100, x + 300, 300)),
            ((67, 20), kdb.Box(x, 0, x + 400, 400)),
        ):
            top.shapes(layout.layer(*layer)).insert(box)
        label = kdb.Text(name, kdb.Trans(x + 50, 50))
        top.shapes(layout.layer(67, 5)).insert(label)
    layout.write(str(tmp_path / "taps.gds"))
    (tmp_path / "ref.spice").write_text(".subckt top A B\n.ends\n")
    request = {
        "layout": {"file": str(tmp_path / "taps.gds"), "deck": "sky130"},
        "reference": {"netlist": str(tmp_path / "ref.spice")},
    }

    report = lvs.run_lvs(json.dumps(request))

    assert report["counts"]["nets"]["layout"] == 1
    assert not _shorts(report)


def test_a_strap_drawn_inside_a_sub_cell_still_shorts_the_top_ports(tmp_path):
    request = _cell_request(tmp_path, strapped=False)
    layout = kdb.Layout()
    layout.read(str(tmp_path / "cell.gds"))
    strap = layout.create_cell("strap")
    for layer, box in (
        (STRAP_METAL, kdb.Box(0, 9000, 18000, 15000)),
        (STRAP_VIA, kdb.Box(2000, 11000, 4000, 13000)),
        (STRAP_VIA, kdb.Box(14000, 11000, 16000, 13000)),
    ):
        strap.shapes(layout.layer(*layer)).insert(box)
    top = layout.cell("top")
    top.insert(kdb.CellInstArray(strap.cell_index(), kdb.Trans()))
    layout.write(str(tmp_path / "cell.gds"))

    _assert_a_b_short(lvs.run_lvs(str(request)))


def test_ports_the_reference_ties_together_are_one_node():
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    tied, other = circuit.create_net("A"), circuit.create_net("C")
    for name, net in (("A", tied), ("B", tied), ("C", other)):
        circuit.connect_pin(circuit.create_pin(name), net)
    drawn = [{"text": name, "x_um": 0.0, "y_um": 0.0} for name in ("A", "B", "C")]

    assert not port_short_findings([{"net": "A|B", "labels": drawn[:2]}], circuit)
    (finding,) = port_short_findings([{"net": "A|B|C", "labels": drawn}], circuit)
    assert finding["details"]["ports"] == ["A", "B", "C"]


def test_a_tie_declared_on_the_reference_is_not_a_short(tmp_path):
    request = _cell_request(tmp_path)
    content = json.loads(request.read_text())
    content["hints"] = {"short_nets": {"nets": [["A", "B"]]}}
    request.write_text(json.dumps(content))

    report = lvs.run_lvs(str(request))

    assert report["status"] == "match"
    assert not _shorts(report)


def test_declared_pin_diagnostic_is_reported_beside_it(tmp_path):
    request = _cell_request(
        tmp_path,
        layout_options={"declared_pins": ["A", "B"], "rename_declared_pins": True},
    )

    report = lvs.run_lvs(str(request))

    assert len(_shorts(report)) == 1
    assert report["category_error_counts"]["pin.declared_short"] == 1


def test_a_resumed_extraction_keeps_the_finding(tmp_path):
    request = _cell_request(tmp_path, options={"keep_extracted": True})
    first = lvs.run_lvs(str(request))
    _assert_a_b_short(first)

    resumed = lvs.run_lvs(_set_options(request, resume_extract=True))

    assert resumed["layout_checkpoint"]["resumed"] is True
    assert resumed["status"] == "mismatch"
    assert _shorts(resumed) == _shorts(first)


def test_a_checkpoint_without_the_port_labels_is_extracted_again(tmp_path):
    request = _cell_request(tmp_path, options={"keep_extracted": True})
    lvs.run_lvs(str(request))
    sidecar = tmp_path / ".klt" / "lvs" / "top.spice.checkpoint.json"
    record = json.loads(sidecar.read_text())
    del record["state"]["port_label_nets"]
    sidecar.write_text(json.dumps(record))

    report = lvs.run_lvs(_set_options(request, resume_extract=True))

    assert report["layout_checkpoint"]["resumed"] is False
    assert "port labels" in report["layout_checkpoint"]["reason"]
    _assert_a_b_short(report)


def test_other_engines_read_no_port_labels():
    opts = SimpleNamespace(engine="netgen")

    assert stage_port_label_nets(None, {}, "", {}, opts, {}, None) == []


def test_port_labels_that_cannot_be_recorded_are_a_clean_error(tmp_path):
    with pytest.raises(lvs.LvsError, match="could not update the extraction"):
        record_checkpoint_state(str(tmp_path / "top.spice"), "port_label_nets", [])


def test_the_finding_replays_from_a_committed_report(tmp_path):
    report = lvs.run_lvs(str(_cell_request(tmp_path)))
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report))

    replay = lvs.rerun_lvs_report(str(saved))

    assert replay["mode"] == "rerun"
    assert replay["status"] == "match"  # the rerun reproduces the committed one

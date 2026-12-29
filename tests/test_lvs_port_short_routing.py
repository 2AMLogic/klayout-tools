"""``pin.short`` follows the extractor's own conductors (issue #11759).

Which conductor a label sits on, what counts as a wire, and what a retained
checkpoint or a timed-out compare says about the finding.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import klayout.db as kdb
import pytest

from klayout_tools import lvs, lvs_checkpoint
from klayout_tools.cli import main
from test_lvs_port_short import (
    PAD_LABEL,
    PAD_METAL,
    STRAP_METAL,
    _assert_a_b_short,
    _cell_request,
    _set_options,
    _shorts,
)


def test_a_concurrent_run_cannot_overwrite_the_recorded_port_labels(
    tmp_path, monkeypatch
):
    # Two requests in one directory, both with top cell `top`: the unstrapped
    # one publishes its checkpoint, then the strapped one runs start to finish
    # before the first goes on. Nothing the first does afterwards may reach the
    # second's sidecar.
    keep = {"keep_extracted": True}
    open_request = _cell_request(tmp_path, strapped=False, options=keep)
    content = json.loads(open_request.read_text())
    content["layout"]["file"] = "open.gds"
    (tmp_path / "cell.gds").rename(tmp_path / "open.gds")
    open_path = tmp_path / "open.json"
    open_path.write_text(json.dumps(content))
    strapped_request = _cell_request(tmp_path, options=keep)
    publish = lvs_checkpoint.checkpoint_destination
    interleaved = []

    @contextmanager
    def publish_then_interleave(path):
        with publish(path) as staged:
            yield staged
        if not interleaved:
            interleaved.append(None)
            interleaved[0] = lvs.run_lvs(str(strapped_request))

    monkeypatch.setattr(
        lvs_checkpoint, "checkpoint_destination", publish_then_interleave
    )
    assert lvs.run_lvs(str(open_path))["status"] == "match"
    _assert_a_b_short(interleaved[0])

    resumed = lvs.run_lvs(_set_options(strapped_request, resume_extract=True))

    assert resumed["layout_checkpoint"]["resumed"] is True
    _assert_a_b_short(resumed)


def test_coincident_labels_on_another_metal_stay_on_their_own_net(tmp_path):
    # The top cell labels only the TopMetal1 bar. A child draws an unconnected
    # TopMetal2 bar over it with the same labels at the same points, and one
    # more name.
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    child = layout.create_cell("child")
    for cell, metal, label, names in (
        (top, PAD_METAL, PAD_LABEL, (("A", 1000), ("B", 17000))),
        (
            child,
            STRAP_METAL,
            (134, 25),
            (("A", 1000), ("B", 17000), ("INNER", 9000)),
        ),
    ):
        cell.shapes(layout.layer(*metal)).insert(kdb.Box(0, 0, 18000, 4000))
        for name, x in names:
            text = kdb.Text(name, kdb.Trans(x, 2000))
            cell.shapes(layout.layer(*label)).insert(text)
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    layout.write(str(tmp_path / "stacked.gds"))
    (tmp_path / "ref.spice").write_text(".subckt top A B\n.ends\n")
    request = {
        "layout": {"file": str(tmp_path / "stacked.gds"), "deck": "sg13g2"},
        "reference": {"netlist": str(tmp_path / "ref.spice")},
    }

    (finding,) = _shorts(lvs.run_lvs(json.dumps(request)))

    assert finding["net"]["layout"] == "A|B"
    assert finding["details"]["ports"] == ["A", "B"]


@pytest.mark.parametrize("hierarchical", [False, True])
def test_a_strap_under_labels_on_child_metal_is_a_short(tmp_path, hierarchical):
    # The conductor is all in a sub-cell; only the port labels are the top's.
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    child = layout.create_cell("child")
    child.shapes(layout.layer(68, 20)).insert(kdb.Box(0, 0, 10000, 1000))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    for name, x in (("A", 500), ("B", 9500)):
        top.shapes(layout.layer(68, 5)).insert(kdb.Text(name, kdb.Trans(x, 500)))
    layout.write(str(tmp_path / "child.gds"))
    (tmp_path / "ref.spice").write_text(".subckt top A B\n.ends\n")
    request = {
        "layout": {
            "file": str(tmp_path / "child.gds"),
            "deck": "sky130",
            "hierarchical": hierarchical,
        },
        "reference": {"netlist": str(tmp_path / "ref.spice")},
    }

    (finding,) = _shorts(lvs.run_lvs(json.dumps(request)))

    assert finding["net"]["layout"] == "A|B"
    assert finding["details"]["ports"] == ["A", "B"]


def test_a_resistor_body_is_not_a_drawn_short(tmp_path):
    # A 0.72 ohm met1 resistor between ports A and B, under it nothing; over
    # it an isolated child met2 bar carrying both names at the same points.
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    child = layout.create_cell("child")
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(0, 0, 10000, 1000))
    top.shapes(layout.layer(68, 13)).insert(kdb.Box(2000, 0, 8000, 1000))
    child.shapes(layout.layer(69, 20)).insert(kdb.Box(0, 0, 10000, 1000))
    for name, x in (("A", 500), ("B", 9500)):
        text = kdb.Text(name, kdb.Trans(x, 500))
        top.shapes(layout.layer(68, 5)).insert(text)
        child.shapes(layout.layer(69, 5)).insert(text)
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    layout.write(str(tmp_path / "resistor.gds"))
    (tmp_path / "ref.spice").write_text(
        ".subckt top A B\nR1 A B 0.72 res_generic_m1\n.ends\n"
    )
    request = {
        "layout": {"file": str(tmp_path / "resistor.gds"), "deck": "sky130"},
        "reference": {"netlist": str(tmp_path / "ref.spice")},
    }

    report = lvs.run_lvs(json.dumps(request))

    assert not _shorts(report)
    assert report["status"] == "match"


def test_a_resistor_between_substrate_taps_is_not_a_drawn_short(tmp_path):
    # As the taps-only control below, plus a met1 resistor from tap to tap:
    # one extracted net through the substrate, two heads in the routing.
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    for name, x in (("A", 0), ("B", 10000)):
        for layer, box in (
            ((65, 44), kdb.Box(x, 0, x + 400, 400)),
            ((66, 44), kdb.Box(x + 100, 100, x + 300, 300)),
            ((67, 20), kdb.Box(x, 0, x + 400, 400)),
            ((67, 44), kdb.Box(x + 100, 100, x + 300, 300)),
        ):
            top.shapes(layout.layer(*layer)).insert(box)
        label = kdb.Text(name, kdb.Trans(x + 50, 50))
        top.shapes(layout.layer(67, 5)).insert(label)
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(0, 0, 10400, 400))
    top.shapes(layout.layer(68, 13)).insert(kdb.Box(2000, 0, 8000, 400))
    layout.write(str(tmp_path / "taps.gds"))
    (tmp_path / "ref.spice").write_text(".subckt top A B\n.ends\n")
    request = {
        "layout": {"file": str(tmp_path / "taps.gds"), "deck": "sky130"},
        "reference": {"netlist": str(tmp_path / "ref.spice")},
    }

    report = lvs.run_lvs(json.dumps(request))

    assert report["counts"]["devices"]["layout"] == 1
    assert report["counts"]["nets"]["layout"] == 1
    assert not _shorts(report)


def test_a_timed_out_compare_stays_inconclusive(tmp_path, capsys):
    request = _cell_request(tmp_path, options={"compare_timeout_s": 1e-9})

    exit_code = main(["lvs", str(request), "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 4
    assert report["status"] == "inconclusive"
    assert [m["category"] for m in report["mismatches"]] == ["compare.timeout"]

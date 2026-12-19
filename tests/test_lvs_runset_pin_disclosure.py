"""Issue #9438: the ``klayout-runset`` engine's zero-layout-pin disclosure,
end to end through ``run_lvs`` and the CLI.

Hermetic: the runset is the ``subprocess.run`` fake from
``helpers/lvs_runset_fixtures.py`` (it writes a real ``.lvsdb``). The
readers and the wording are unit-tested in
``tests/test_lvs_runset_label_layers.py`` (whose fixtures this module
reuses); the PDK-gated reproduction on the pinned IHP runset lives in
``tests/test_lvs_runset_pin_disclosure_pdk.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from helpers.lvs_runset_fixtures import SPICE_ONE, SPICE_PINNED
from klayout_tools.cli import main
from klayout_tools.lvs import run_lvs
from test_lvs_runset_label_layers import DECK, PORTS, _write_ihp_tree

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

SCHEMA = Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return fx.install_fake_klayout(monkeypatch, tmp_path)


def _request(deck: Path, gds: Path, sp: Path, **extra) -> str:
    return json.dumps(
        {
            "engine": "klayout-runset",
            "deck_file": str(deck),
            "layout": {"file": str(gds)},
            "reference": {"netlist": str(sp)},
            **extra,
        }
    )


# --- end to end through the engine ------------------------------------------


def _device_gds(tmp_path, texts) -> Path:
    """The fixture's one-NMOS stream (``fx.make_gds``) plus text labels."""
    gds = tmp_path / "l.gds"
    fx.make_gds(str(gds), 1)
    ly = kdb.Layout()
    ly.read(str(gds))
    top = ly.top_cell()
    for (layer, datatype), strings in texts.items():
        shapes = top.shapes(ly.layer(layer, datatype))
        for i, string in enumerate(strings):
            shapes.insert(kdb.Text(string, i * 1000, 3000))
    ly.write(str(gds))
    return gds


def _pinned_request(tmp_path, deck, texts, *, top=None, spice=SPICE_PINNED):
    gds = _device_gds(tmp_path, texts)
    sp = tmp_path / "ref.sp"
    sp.write_text(spice)
    layout = {"file": str(gds), **({"top": top} if top else {})}
    return _request(deck, gds, sp, layout=layout)


def test_engine_discloses_unread_pin_labels(tmp_path, fake_klayout):
    report = run_lvs(
        _pinned_request(
            tmp_path, _write_ihp_tree(tmp_path), {(8, 2): list(PORTS)}, top="TOP"
        )
    )
    assert report["status"] == "match"  # the #5664 verdict is untouched
    assert report["counts"]["pins"] == {"layout": 0, "reference": 4, "matched": 0}
    assert [m["severity"] for m in report["mismatches"]] == ["warning"] * 4
    assert report["mismatch_count"] == 4
    assert report["error_count"] == 0
    assert report["category_counts"] == {"pin.unmatched": 4}
    (warning,) = report["warnings"]
    assert warning.startswith("the runset extracted 0 pins on layout top 'TOP'")
    assert "8/25 Metal1.text" in warning
    assert "4 label(s) on 8/2 Metal1.pin ('B', 'D', 'G', 'S')" in warning
    assert "for layer 8 it reads 8/25 Metal1.text" in warning
    # The request's inputs are echoed as before; only the channel is new.
    assert report["provenance"]["runset"]["strict_top_port_mode"] is None


def test_engine_control_with_read_labels_carries_no_disclosure(tmp_path, fake_klayout):
    """The control: the layout's port names were read, so its nets carry them
    as pins and nothing is disclosed."""

    def make_pins(layout, reference):
        device = next(layout.top_circuit().each_device())
        for label, terminal in zip(PORTS, ("D", "G", "S", "B"), strict=True):
            device.net_for_terminal(terminal).name = label
        layout.make_top_level_pins()
        reference.make_top_level_pins()

    fake_klayout["netlist_options"]["configure_netlists"] = make_pins
    report = run_lvs(
        _pinned_request(
            tmp_path,
            _write_ihp_tree(tmp_path),
            {(8, 2): list(PORTS), (8, 25): list(PORTS)},
        )
    )
    assert report["status"] == "match"
    assert report["counts"]["pins"] == {"layout": 4, "reference": 4, "matched": 4}
    assert report["mismatches"] == []
    assert report["warnings"] == []


def test_engine_reads_the_top_pair_not_the_whole_pin_count(tmp_path, fake_klayout):
    """A pinless top under a hierarchy whose child *does* carry a layout pin:
    ``counts.pins.layout`` is 1, yet the top's port interface read nothing."""

    def configure(layout, reference):
        top = layout.top_circuit()
        child = kdb.Circuit()
        child.name = "CHILD"
        layout.add(child)
        layout_child = layout.circuit_by_name("CHILD")
        layout_child.connect_pin(
            layout_child.create_pin("C"), layout_child.create_net("CN")
        )
        top.create_subcircuit(layout_child, "X1")
        ref_child = reference.circuit_by_name("CHILD")
        ref_child.connect_pin(next(ref_child.each_pin()), ref_child.create_net("CN"))

    fake_klayout["netlist_options"]["configure_netlists"] = configure
    report = run_lvs(
        _pinned_request(
            tmp_path,
            _write_ihp_tree(tmp_path),
            {(8, 2): list(PORTS)},
            spice=".subckt CHILD C\n.ends\n.subckt TOP D G S B\n"
            "M1 D G S B NMOS L=0.2u W=0.4u\nX1 C CHILD\n.ends\n",
        )
    )
    assert report["counts"]["pins"] == {"layout": 1, "reference": 5, "matched": 1}
    (warning,) = report["warnings"]
    assert warning.startswith("the runset extracted 0 pins on layout top 'TOP'")


def test_engine_without_a_disclosure_still_carries_the_channel(tmp_path, fake_klayout):
    """A pinless reference declares nothing to cover: no disclosure, and the
    channel is still present (an empty list) so the shape is stable."""
    deck = tmp_path / "pdk.lvs"
    deck.write_text(DECK)
    report = run_lvs(
        _pinned_request(tmp_path, deck, {(8, 2): list(PORTS)}, spice=SPICE_ONE)
    )
    assert report["status"] == "match"
    assert report["counts"]["pins"] == {"layout": 0, "reference": 0, "matched": 0}
    assert report["warnings"] == []


def test_engine_stays_silent_when_the_top_is_not_paired(tmp_path, fake_klayout):
    """No circuit paired on both sides (the reference top is named
    differently): the unpaired-circuit ``topology`` error explains the
    failure, and a text-layer disclosure would misattribute it."""
    report = run_lvs(
        _pinned_request(
            tmp_path,
            _write_ihp_tree(tmp_path),
            {(8, 2): list(PORTS)},
            spice=SPICE_PINNED.replace("TOP", "OTHER"),
        )
    )
    assert report["counts"]["pins"] == {"layout": 0, "reference": 0, "matched": 0}
    assert report["status"] == "mismatch"
    assert "topology" in report["category_counts"]
    assert report["warnings"] == []


def test_cli_prints_the_disclosure(tmp_path, fake_klayout, capsys):
    """The text renderer prints each ``warnings`` entry as a ``warning:``
    notice, the same line the curated engine's coverage advisories use."""
    request = _pinned_request(
        tmp_path, _write_ihp_tree(tmp_path), {(8, 2): list(PORTS)}, top="TOP"
    )
    assert main(["lvs", request]) == 0
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if line.startswith("warning: ")]
    assert len(lines) == 1
    assert lines[0].startswith(
        "warning: the runset extracted 0 pins on layout top 'TOP'"
    )
    assert "8/2 Metal1.pin" in lines[0]


def test_report_warnings_conform_to_shipped_schema(tmp_path, fake_klayout):
    report = run_lvs(
        _pinned_request(tmp_path, _write_ihp_tree(tmp_path), {(8, 2): list(PORTS)})
    )
    assert all(isinstance(w, str) for w in report["warnings"])
    schema = json.loads(SCHEMA.read_text())
    jsonschema.validate(
        {"warnings": report["warnings"]},
        {"properties": {"warnings": schema["properties"]["warnings"]}},
    )

"""Runset-only passives on the merged coefficient-file PEX route (#11910)."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import test_extract_runset
from helpers.parasitics_file_fixtures import LABEL, METAL0, document, write_file
from klayout_tools.cli import main
from test_extract_runset import fake_klayout as fake_klayout


def _write_layout(path, middle_label):
    """Three separate metal0 strips of four squares each."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for i, name in enumerate(("IN", middle_label, "OUT")):
        x = 3000 * i
        top.shapes(layout.layer(METAL0, 0)).insert(kdb.Box(x, 0, x + 2000, 500))
        if name:
            top.shapes(layout.layer(METAL0, LABEL)).insert(
                kdb.Text(name, kdb.Trans(x + 1000, 250))
            )
    layout.write(str(path))


def _write_passive_lvsdb(gds, _schem, out, _extract, _extra_circuit):
    """Stand in for a runset that connects a resistor and capacitor in series."""
    layout = kdb.Layout()
    layout.read(gds)
    lvs = kdb.LayoutVsSchematic(
        kdb.RecursiveShapeIterator(layout, layout.top_cell(), [])
    )
    metal = lvs.make_layer(layout.layer(METAL0, 0), "metal0")
    lvs.connect(metal)
    lvs.connect(metal, lvs.make_text_layer(layout.layer(METAL0, LABEL), "labels"))
    lvs.extract_netlist()
    netlist = lvs.netlist()
    top = netlist.circuit_by_name("TOP")
    left, middle, right = (
        lvs.probe_net(metal, kdb.Point(x, 250)) for x in (1000, 4000, 7000)
    )
    for device_class, name, a, b, parameter, value in (
        (kdb.DeviceClassResistor(), "RES", left, middle, "R", 100.0),
        (kdb.DeviceClassCapacitor(), "CAP", middle, right, "C", 1e-12),
    ):
        device_class.name = name
        netlist.add(device_class)
        device = top.create_device(device_class, name + "1")
        device.set_parameter(parameter, value)
        device.connect_terminal("A", a)
        device.connect_terminal("B", b)
    lvs.write(out)


@pytest.mark.parametrize("middle_label", [None, "MID"])
def test_shielding_on_ports_and_probe_miss_on_internal_wire(
    tmp_path, capsys, monkeypatch, fake_klayout, middle_label
):
    gds = tmp_path / "passives.gds"
    _write_layout(gds, middle_label)
    deck = tmp_path / "passives.lvs"
    deck.write_text("# runset\n")
    monkeypatch.setattr(test_extract_runset, "_write_lvsdb", _write_passive_lvsdb)
    output = tmp_path / "out.spice"
    code = main(
        [
            "pex",
            str(gds),
            "--engine",
            "klayout-runset",
            "--deck-file",
            str(deck),
            "--parasitics-file",
            str(write_file(tmp_path, document())),
            "--device-param",
            "RES:R=r",
            "--device-param",
            "CAP:C=c",
            "--pins",
            "IN,OUT",
            "--extract-only",
            "--format",
            "json",
            "--output",
            str(output),
            "--outdir",
            str(tmp_path / "artifacts"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 4, captured.err  # extract-only
    corr = json.loads(captured.out)["extraction"]["net_correspondence"]
    (inner,) = corr["unmatched_runset_nets"]
    assert [(g["runset_net"], g["reason"]) for g in corr["incomplete_geometry"]] == [
        (inner, "unresolved_probe")
    ]
    assert sorted((row["runset"], row["curated"]) for row in corr["matched"]) == [
        ("IN", "IN"),
        ("OUT", "OUT"),
    ]
    if middle_label:
        assert inner == middle_label

    cards = [line.split() for line in output.read_text().splitlines() if line.strip()]
    assert [c for c in cards if c[0] == ".SUBCKT"] == [[".SUBCKT", "TOP", "IN", "OUT"]]
    assert sorted(c for c in cards if c[0].startswith("X")) == [
        ["XCAP1", inner, "OUT", "CAP", "c=1e-12"],
        ["XRES1", "IN", inner, "RES", "r=100"],
    ]

    rows = {row["runset"]: row for row in corr["series_resistance"]}
    assert set(rows) == {"IN", "OUT"}
    for port, device, terminal in (("IN", "RES1", "a"), ("OUT", "CAP1", "b")):
        row = rows[port]
        assert row["topology"] == "shielding"
        assert row["legs"] == []
        assert row["written_resistance_ohm"] == row["resistance_ohm"] == 4.0
        assert row["unmapped_terminals"] == [
            {
                "side": "runset",
                "device": device,
                "terminal": terminal,
                "reason": "no_curated_terminal",
                "candidates": [],
            }
        ]

    # Account for every parasitic card, including the substrate tie. Each
    # 2 × 0.5 µm strip gives 4 squares × 1 Ω/sq and (1 × 0.05 + 5 × 0.04) fF.
    in_hub, out_hub = rows["IN"]["hub"], rows["OUT"]["hub"]
    assert len({in_hub, out_hub, inner, "IN", "OUT", "vsubs", "0"}) == 7
    rc_cards = [
        (card[0][0], card[1], card[2], float(card[3]))
        for card in cards
        if card[0].startswith(("R", "C"))
    ]
    assert sorted(rc_cards) == sorted(
        [
            ("R", "IN", in_hub, 4.0),
            ("C", in_hub, "vsubs", 0.25e-15),
            ("R", "OUT", out_hub, 4.0),
            ("C", out_hub, "vsubs", 0.25e-15),
            ("R", "vsubs", "0", 1e12),
        ]
    )

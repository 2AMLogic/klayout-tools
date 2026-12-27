"""Netgen LVS regressions for full port names and historical replay."""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb

from klayout_tools import lvs
from klayout_tools.decks import deck_content_hash, get_extraction_deck
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from test_lvs import _INVERTER_SPICE, _SKIP_NO_NETGEN, _write
from test_lvs_netgen_top_cell_pins import (
    _GF_M1_LBL,
    _GF_M2_LBL,
    _gf_block_reference,
    _make_gf_block_layout,
    _run_block_lvs,
)


@_SKIP_NO_NETGEN
def test_netgen_swap_with_long_port_names(tmp_path: Path):
    prefix = "hierarchical_input_data_signal_on_MCPU32_port_"
    names = (prefix + "1", prefix + "2")
    intact = _run_block_lvs(tmp_path, engine="netgen", input_names=names)
    assert intact["status"] == "match"
    swapped = _run_block_lvs(
        tmp_path, engine="netgen", input_names=names, swap_inputs=True
    )
    assert swapped["status"] == "mismatch"
    finding = next(
        m for m in swapped["mismatches"] if m["category"] == lvs.CATEGORY_PIN_UNMATCHED
    )
    if swapped["environment"]["engine_version"] == "1.5.133":
        pairs = finding["details"]["swapped_pins"]
        first, second = (name.casefold() for name in names)
        assert {(p["layout"].casefold(), p["reference"].casefold()) for p in pairs} == {
            (first, second),
            (second, first),
        }


@_SKIP_NO_NETGEN
def test_netgen_pin_name_with_pipe_self_compare(tmp_path: Path):
    spice = _INVERTER_SPICE.replace(" A Y ", " A,Y A ").replace(" Y A ", " A A,Y ")
    layout_path = _write(tmp_path / "layout.spice", spice)
    reference_path = _write(tmp_path / "reference.spice", spice)
    report = run_lvs(
        json.dumps(
            {
                "engine": "netgen",
                "layout": {"netlist": layout_path, "top": "inv"},
                "reference": {"netlist": reference_path, "top": "inv"},
            }
        )
    )
    assert report["status"] == "match"
    assert report["mismatches"] == []


@_SKIP_NO_NETGEN
def test_legacy_inline_netgen_report_replays_without_top_cell_pins(tmp_path_factory):
    # Captured with Netgen 1.5.133 and klayout-tools source at 0043bc8e1,
    # with the child labels removed so the original unrestricted run matched.
    fixture = Path(__file__).with_name("fixtures") / "lvs-netgen-legacy-top-pins.json"
    saved = json.loads(fixture.read_text(encoding="utf-8"))
    assert "top_cell_pins" not in saved
    tmp = tmp_path_factory.mktemp("legacy_netgen_report")
    layout = _make_gf_block_layout()
    for cell in layout.each_cell():
        if cell.name != "MCPU_MINI":
            for layer in (_GF_M1_LBL, _GF_M2_LBL):
                cell.shapes(layout.layer(*layer)).clear()
    gds = tmp / "layout.gds"
    save_options = kdb.SaveLayoutOptions()
    save_options.gds2_write_timestamps = False
    layout.write(str(gds), save_options)
    reference = _write(tmp / "reference.spice", _gf_block_reference())

    replay = rerun_lvs_report(
        str(fixture), layout_path=str(gds), reference_path=reference
    )

    assert replay["fresh"]["top_cell_pins"] is False
    assert replay["fresh"]["counts"]["pins"] == saved["counts"]["pins"]
    assert replay["fresh"]["status"] == "match"
    expected_drift = [
        {
            "field": "device_classes",
            "committed": saved["device_classes"],
            "fresh": list(get_extraction_deck("gf180mcu").device_classes),
        },
        {
            "field": "provenance.deck.content_hash",
            "committed": saved["provenance"]["deck"]["content_hash"],
            "fresh": deck_content_hash("gf180mcu"),
        },
    ]
    saved_version = saved["environment"]["engine_version"]
    fresh_version = replay["fresh"]["environment"]["engine_version"]
    if fresh_version != saved_version:
        expected_drift.insert(
            1,
            {
                "field": "environment.engine_version",
                "committed": saved_version,
                "fresh": fresh_version,
            },
        )
    assert replay["drift"] == expected_drift

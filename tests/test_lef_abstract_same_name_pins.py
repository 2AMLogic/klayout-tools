"""Same-named socket pins in `klt lef-abstract` (issue #8336): a net tied at
two edges is declared as two socket entries with one name, and the LEF must
carry one `PIN <name>` holding one `PORT` per entry -- never a duplicate
`PIN` block. Split from `test_lef_abstract.py` to keep that file under its
size ratchet; the PDK fixture helpers are shared, not duplicated."""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lef_abstract as base
from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools.cli import main
from klayout_tools.lef_abstract import LefAbstractError

_run = base._run
_box_um = base._box_um
LI1_NET = base.LI1_NET
MET1_NET = base.MET1_NET


def _two_edge_vdd_layout(second_vdd_layer: tuple[int, int] = MET1_NET) -> kdb.Layout:
    """`_basic_layout` plus a second drawn VDD pad at the opposite edge."""
    layout = base._basic_layout()
    top = layout.top_cell()
    top.shapes(layout.layer(*second_vdd_layer)).insert(_box_um(4.8, 2.0, 5.0, 3.0))
    return layout


def _two_edge_vdd_descriptor(
    second_vdd_layer: tuple[int, int] = MET1_NET, **second_extra
) -> dict:
    return base._basic_descriptor(
        pins=[
            {"name": "VOUT", "layer": list(LI1_NET), "x": 2.5, "y": 0.1},
            {"name": "VDD", "layer": list(MET1_NET), "x": 0.1, "y": 2.5},
            {
                "name": "VDD",
                "layer": list(second_vdd_layer),
                "x": 4.9,
                "y": 2.5,
                **second_extra,
            },
        ]
    )


def _pin_block(lef_text: str, name: str) -> list[str]:
    lines = lef_text.splitlines()
    start = lines.index(f"  PIN {name}")
    return lines[start : lines.index(f"  END {name}", start) + 1]


def test_same_named_pins_merge_into_one_pin_with_two_ports(tmp_path, monkeypatch):
    report = _run(
        tmp_path,
        monkeypatch,
        layout=_two_edge_vdd_layout(),
        descriptor=_two_edge_vdd_descriptor(),
    )
    lef_text = Path(report["output"]).read_text(encoding="utf-8")

    assert lef_text.count("  PIN VDD\n") == 1
    assert _pin_block(lef_text, "VDD") == [
        "  PIN VDD",
        "    DIRECTION INOUT ;",
        "    USE POWER ;",
        "    PORT",
        "      LAYER met1 ;",
        "        RECT 0.0000 2.0000 0.2000 3.0000 ;",
        "    END",
        "    PORT",
        "      LAYER met1 ;",
        "        RECT 4.8000 2.0000 5.0000 3.0000 ;",
        "    END",
        "  END VDD",
    ]
    assert report["self_check"]["status"] == "pass"
    # The JSON report keeps one entry per socket entry (contract unchanged).
    assert [pin["name"] for pin in report["pins"]] == ["VDD", "VDD", "VOUT"]
    assert report["pin_count"] == 3
    # Both drawn pads are subtracted from OBS, so neither reappears there.
    assert "RECT 4.8000 2.0000 5.0000 3.0000" not in lef_text.split("  OBS")[-1]


def test_same_named_pins_on_different_layers_keep_own_port_layer(tmp_path, monkeypatch):
    report = _run(
        tmp_path,
        monkeypatch,
        layout=_two_edge_vdd_layout(LI1_NET),
        descriptor=_two_edge_vdd_descriptor(LI1_NET),
    )
    block = _pin_block(Path(report["output"]).read_text(encoding="utf-8"), "VDD")
    assert block.count("    PORT") == 2
    assert [line for line in block if "LAYER" in line] == [
        "      LAYER met1 ;",
        "      LAYER li1 ;",
    ]
    assert report["self_check"]["status"] == "pass"


def test_same_named_pins_with_conflicting_use_raise(tmp_path, monkeypatch):
    with pytest.raises(LefAbstractError, match=r"VDD.*USE.*POWER.*SIGNAL"):
        _run(
            tmp_path,
            monkeypatch,
            layout=_two_edge_vdd_layout(),
            descriptor=_two_edge_vdd_descriptor(use="SIGNAL"),
        )
    assert not (tmp_path / "out.lef").exists()


def test_same_named_pins_with_conflicting_direction_raise(tmp_path, monkeypatch):
    with pytest.raises(LefAbstractError, match=r"VDD.*DIRECTION.*INOUT.*INPUT"):
        _run(
            tmp_path,
            monkeypatch,
            layout=_two_edge_vdd_layout(),
            descriptor=_two_edge_vdd_descriptor(direction="INPUT"),
        )
    assert not (tmp_path / "out.lef").exists()


def test_same_named_unroutable_entry_reports_its_own_layer(tmp_path, monkeypatch):
    descriptor = base._basic_descriptor(
        pins=[
            {"name": "VDD", "layer": [99, 99], "x": 4.9, "y": 2.5},
            {"name": "VDD", "layer": list(MET1_NET), "x": 0.1, "y": 2.5},
        ]
    )
    report = _run(tmp_path, monkeypatch, descriptor=descriptor)
    assert report["unroutable_pins"] == [{"name": "VDD", "layer": [99, 99]}]
    block = _pin_block(Path(report["output"]).read_text(encoding="utf-8"), "VDD")
    assert block.count("    PORT") == 1  # the PORT-less entry adds no PORT
    assert report["self_check"]["status"] == "pass"


def _cli(tmp_path: Path, monkeypatch, descriptor: dict) -> tuple[int, Path]:
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    base._make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    layout_path = base._write_layout(_two_edge_vdd_layout(), tmp_path / "block.gds")
    socket_path = base._write_socket(descriptor, tmp_path / "socket.json")
    output = tmp_path / "out.lef"
    exit_code = main(
        [
            "lef-abstract",
            layout_path,
            "--socket",
            socket_path,
            "--macro-name",
            "analog_block",
            "--cell-library",
            "sky130_fd_sc_hd",
            "--output",
            str(output),
            "--format",
            "json",
        ]
    )
    return exit_code, output


def test_cli_same_named_pins_exit_0(tmp_path, monkeypatch, capsys):
    exit_code, output = _cli(tmp_path, monkeypatch, _two_edge_vdd_descriptor())
    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["self_check"]["status"] == "pass"
    assert output.read_text(encoding="utf-8").count("  PIN VDD\n") == 1


def test_cli_conflicting_same_named_pins_exit_1(tmp_path, monkeypatch, capsys):
    exit_code, output = _cli(
        tmp_path, monkeypatch, _two_edge_vdd_descriptor(use="SIGNAL")
    )
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["command"] == "lef-abstract"
    assert not output.exists()

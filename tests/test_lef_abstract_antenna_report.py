"""`klt lef-abstract --antenna` (issue #11330): the report that says what was
written or why nothing was, and the bytes on disk.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.lef_antenna_fixtures import (
    _MAP_WITH_MET2,
    _TECH_LEF_WITH_MET2,
    IN_GATE,
    IN_LI1,
    IN_PIN,
    MET1,
    OUT_PIN,
    POLY,
    _assert_block,
    _Block,
    _descriptor,
    _install,
    _pin,
    _run,
    _two_pin_block,
    _write_socket,
)
from klayout_tools import lef_abstract as lef_abstract_module
from klayout_tools import lef_abstract_antenna
from klayout_tools.cli import main
from klayout_tools.decks import UnknownExtractionDeckError
from klayout_tools.lef_abstract import (
    LefAbstractError,
    check_lef_structure,
    run_lef_abstract,
)
from klayout_tools.lef_abstract_antenna import (
    read_back_antenna_statements,
    resolve_antenna_deck,
)
from klayout_tools.lef_abstract_write import antenna_statements

_PWL_TECH_LEF = _TECH_LEF_WITH_MET2.replace(
    "END li1",
    """  THICKNESS 0.10 ;
  ANTENNADIFFSIDEAREARATIO PWL (
    ( 0 75 ) ( 0.0125 75 ) ( 0.0225 85.125 ) ( 22.5 10200 )
  ) ;
END li1""",
)


def test_pin_on_a_routing_layer_the_deck_does_not_stack_is_no_net(
    tmp_path, monkeypatch
):
    """A drawn PORT on a routing LEF layer no deck metal maps to probes no
    net: ``no_net``, with a ``warnings[]`` entry."""
    met9 = (90, 20)
    block = _Block()
    block.add(met9, (0.0, 0.5, 0.5, 1.5))
    report, lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor({"name": "IN", "layer": list(met9), "x": 0.25, "y": 1.0}),
        tech_lef=_TECH_LEF_WITH_MET2.replace(
            "END met2\n", "END met2\n\nLAYER met9\n  TYPE ROUTING ;\nEND met9\n"
        ),
        map_text=_MAP_WITH_MET2 + "met9    NET                      90  20\n",
    )
    assert _pin(report, "IN")["geometry_source"] == "drawn"
    assert _pin(report, "IN")["antenna"] == {
        "status": "not_computed",
        "reason": "no_net",
    }
    assert any("probed no net" in w for w in report["warnings"])
    assert "ANTENNA" not in lef


def test_pin_without_drawn_geometry_on_a_single_datatype_layer(tmp_path, monkeypatch):
    """A synthesized PORT on a LEF layer with one GDS datatype: the warning
    names that layer alone, and the pin is ``port_synthesized``."""
    met9 = (90, 20)
    report, lef = _run(
        tmp_path,
        monkeypatch,
        _Block(),
        _descriptor({"name": "IN", "layer": list(met9), "x": 0.25, "y": 1.0}),
        tech_lef=_TECH_LEF_WITH_MET2.replace(
            "END met2\n", "END met2\n\nLAYER met9\n  TYPE ROUTING ;\nEND met9\n"
        ),
        map_text=_MAP_WITH_MET2 + "met9    NET                      90  20\n",
    )
    pin = _pin(report, "IN")
    assert pin["geometry_source"] == "synthesized"
    assert any(
        "no drawn geometry found on layer 90/20" in w for w in report["warnings"]
    )
    assert pin["antenna"] == {
        "status": "not_computed",
        "reason": "port_synthesized",
    }
    assert "ANTENNA" not in lef


@pytest.mark.parametrize(
    "text",
    [
        "VERSION 1 ;\nMACRO\n  CLASS CORE ;\nEND LIBRARY\n",
        "VERSION 1 ;\nMACRO m\n  PIN\n  END m\nEND LIBRARY\n",
    ],
)
def test_self_check_reports_a_block_with_no_name(text):
    findings = check_lef_structure(text, {"m": []})["findings"]
    assert "missing_name" in {finding["code"] for finding in findings}


def test_invalid_symmetry_is_an_application_error(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    layout_path = tmp_path / "block.gds"
    _two_pin_block().layout.write(str(layout_path))
    socket_path = _write_socket(_descriptor(IN_PIN), tmp_path / "socket.json")
    with pytest.raises(LefAbstractError, match="symmetry must be a list"):
        run_lef_abstract(
            str(layout_path),
            socket_path,
            macro_name="analog_block",
            cell_library="sky130_fd_sc_hd",
            output_path=str(tmp_path / "out.lef"),
            symmetry=[""],
        )


def test_unregistered_checked_deck_is_unsupported(tmp_path, monkeypatch):
    def missing(_name):
        raise UnknownExtractionDeckError("unknown deck 'sky130'")

    monkeypatch.setattr(lef_abstract_antenna, "get_extraction_deck", missing)
    assert resolve_antenna_deck("sky130A") is None


def test_extraction_failure_is_an_application_error(tmp_path, monkeypatch):
    def fail(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(kdb.LayoutToNetlist, "extract_netlist", fail)
    with pytest.raises(
        LefAbstractError, match="antenna connectivity extraction failed"
    ):
        _run(tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN))


# --------------------------------------------------------------------------- #
# why nothing was computed
# --------------------------------------------------------------------------- #


def test_without_the_opt_in_no_antenna_statement_is_written(tmp_path, monkeypatch):
    report, lef = _run(
        tmp_path,
        monkeypatch,
        _two_pin_block(),
        _descriptor(IN_PIN, OUT_PIN),
        antenna=False,
    )
    assert "ANTENNA" not in lef
    for pin in report["pins"]:
        assert pin["antenna"] == {"status": "not_computed", "reason": "opt_in_off"}
    assert report["warnings"] == []
    with_rules, other_lef = _run(
        tmp_path,
        monkeypatch,
        _two_pin_block(),
        _descriptor(IN_PIN, OUT_PIN),
        antenna=False,
        tech_lef=_PWL_TECH_LEF,
    )
    assert other_lef == lef
    assert with_rules["pins"] == report["pins"]
    assert with_rules["warnings"] == []


def test_synthesized_and_missing_ports_are_not_computed(tmp_path, monkeypatch):
    synthesized = {"name": "SYNTH", "layer": list(MET1), "x": 5.5, "y": 4.5}
    missing = {"name": "NOPORT", "layer": [99, 99], "x": 1.0, "y": 1.0}
    report, lef = _run(
        tmp_path,
        monkeypatch,
        _two_pin_block(),
        _descriptor(synthesized, missing),
    )
    assert _pin(report, "SYNTH")["geometry_source"] == "synthesized"
    assert _pin(report, "SYNTH")["antenna"] == {
        "status": "not_computed",
        "reason": "port_synthesized",
    }
    assert _pin(report, "NOPORT")["geometry_source"] == "none"
    assert _pin(report, "NOPORT")["antenna"] == {
        "status": "not_computed",
        "reason": "port_missing",
    }
    assert "ANTENNA" not in lef


def test_same_name_group_is_computed_from_its_drawn_entry(tmp_path, monkeypatch):
    """One ``MIX`` entry is drawn on the gate's net, the other synthesizes a
    placeholder: the PIN reports the drawn entry's net."""
    placeholder = {"name": "MIX", "layer": list(MET1), "x": 5.5, "y": 4.5}
    report, _lef = _run(
        tmp_path,
        monkeypatch,
        _two_pin_block(),
        _descriptor({**IN_PIN, "name": "MIX"}, placeholder),
    )
    for entry in report["pins"]:
        _assert_block(entry, gate=IN_GATE, diff=0.0, metal={"li1": IN_LI1})


def test_unsupported_pdk_reports_the_reason_and_a_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(lef_abstract_antenna, "ANTENNA_DECKS", frozenset())
    report, lef = _run(tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN))
    for pin in report["pins"]:
        assert pin["antenna"] == {
            "status": "not_computed",
            "reason": "unsupported_pdk",
        }
    assert any(
        "antenna areas not computed" in w and "sky130A" in w for w in report["warnings"]
    )
    assert "ANTENNA" not in lef


def test_supported_decks_are_the_checked_families():
    assert resolve_antenna_deck("sky130A").poly == POLY  # type: ignore[union-attr]
    assert resolve_antenna_deck("gf180mcuC").active == (22, 0)  # type: ignore[union-attr]
    # sg13g2 has a deck but no recorded comparison against its shipped LEFs.
    assert resolve_antenna_deck("ihp-sg13g2") is None
    assert resolve_antenna_deck(None) is None


def test_gf180mcu_deck_traces_cont_to_poly_and_comp(tmp_path, monkeypatch):
    """The same model off the gf180mcu deck: COMP/POLY share ``CONT``,
    which lands on MET1 directly. Gate = POLY 0.2..0.5 over COMP 1.3..2.1."""
    gf_met1, gf_cont, gf_poly, gf_comp = (34, 0), (33, 0), (30, 0), (22, 0)
    block = _Block()
    for layer, rect in [
        (gf_met1, (0.0, 0.5, 0.5, 1.5)),  # port: 0.5 um^2
        (gf_cont, (0.2, 0.9, 0.4, 1.1)),
        (gf_poly, (0.2, 0.3, 0.5, 2.3)),
        (gf_comp, (0.0, 1.3, 1.6, 2.1)),  # gate 0.3 * 0.8 = 0.24 um^2
    ]:
        block.add(layer, rect)
    tech_lef = """
VERSION 5.7 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS

LAYER Metal1
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  PITCH 0.51 ;
  OFFSET 0.255 ;
  WIDTH 0.23 ;
END Metal1
"""
    pin = {"name": "IN", "layer": list(gf_met1), "x": 0.25, "y": 1.0}
    report, lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(pin),
        variant="gf180mcuC",
        cell_library="gf180mcu_fd_sc_mcu9t5v0",
        tech_lef=tech_lef,
        map_text="Metal1  NET,SPNET,VIA            34   0\n",
    )
    _assert_block(_pin(report, "IN"), gate=0.24, diff=0.0, metal={})
    assert "    ANTENNAGATEAREA 0.240000 ;" in lef
    assert "ANTENNAPARTIALMETALAREA" not in lef  # the pad is the PORT


def test_no_layout_library_run_reports_the_reason(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    socket_path = _write_socket(_descriptor(IN_PIN), tmp_path / "socket.json")
    output = tmp_path / "out.lef"
    report = run_lef_abstract(
        None,
        socket_path,
        macro_name="analog_block",
        cell_library="sky130_fd_sc_hd",
        output_path=str(output),
        antenna=True,
    )
    assert _pin(report, "IN")["antenna"] == {
        "status": "not_computed",
        "reason": "no_layout",
    }
    assert any("--no-layout" in w for w in report["warnings"])
    assert "ANTENNA" not in output.read_text(encoding="utf-8")


def test_no_layout_with_antenna_is_a_usage_error(tmp_path):
    argv = [
        "lef-abstract",
        "--no-layout",
        "--antenna",
        "--socket",
        "s.json",
        "--macro-name",
        "m",
        "--cell-library",
        "sky130_fd_sc_hd",
        "-o",
        str(tmp_path / "o.lef"),
    ]
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    assert not (tmp_path / "o.lef").exists()


# --------------------------------------------------------------------------- #
# the report and the bytes on disk
# --------------------------------------------------------------------------- #


def test_cli_antenna_json_and_text(tmp_path, monkeypatch, capsys):
    _install(tmp_path, monkeypatch, tech_lef=_PWL_TECH_LEF)
    block = _two_pin_block()
    layout_path = tmp_path / "block.gds"
    block.layout.write(str(layout_path))
    socket_path = _write_socket(_descriptor(IN_PIN, OUT_PIN), tmp_path / "socket.json")
    argv = [
        "lef-abstract",
        str(layout_path),
        "--socket",
        socket_path,
        "--macro-name",
        "analog_block",
        "--cell-library",
        "sky130_fd_sc_hd",
        "-o",
        str(tmp_path / "out.lef"),
        "--antenna",
    ]
    assert main([*argv, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert _pin(payload, "IN")["antenna"]["lef_statements"] == [
        "ANTENNAGATEAREA 0.240000",
        "ANTENNAPARTIALMETALAREA 0.391000 LAYER li1",
        "ANTENNAPARTIALMETALSIDEAREA 0.494000 LAYER li1",
    ]
    assert _pin(payload, "OUT")["antenna"]["lef_statements"] == [
        "ANTENNADIFFAREA 0.400000",
        "ANTENNAPARTIALMETALAREA 0.266900 LAYER li1",
        "ANTENNAPARTIALMETALSIDEAREA 0.348000 LAYER li1",
    ]
    assert payload["self_check"]["status"] == "pass"
    assert payload["warnings"] == []

    assert main(argv) == 0
    text = capsys.readouterr().out
    assert (
        "    antenna: gate=0.240000 um^2, diff=0.000000 um^2, "
        "metal=[li1=0.391000] um^2, side=[li1=0.494000] um^2" in text
    )
    assert (
        "    antenna: gate=0.000000 um^2, diff=0.400000 um^2, "
        "metal=[li1=0.266900] um^2, side=[li1=0.348000] um^2" in text
    )

    missing = _PWL_TECH_LEF.replace("THICKNESS 0.10 ;", "")
    _install(tmp_path, monkeypatch, tech_lef=missing)
    assert main(argv) == 0
    text = capsys.readouterr().out
    assert "side=[li1=unavailable (missing_thickness)]" in text
    assert "pin 'IN': ANTENNAPARTIALMETALSIDEAREA on li1" in text

    _install(tmp_path, monkeypatch)
    assert main(argv) == 0
    text = capsys.readouterr().out
    assert "metal=[li1=0.391000] um^2\n" in text
    assert "metal=[li1=0.266900] um^2\n" in text
    assert "side=[" not in text


def test_text_output_says_when_nothing_was_computed(tmp_path, monkeypatch, capsys):
    _install(tmp_path, monkeypatch)
    block = _two_pin_block()
    layout_path = tmp_path / "block.gds"
    block.layout.write(str(layout_path))
    socket_path = _write_socket(_descriptor(IN_PIN), tmp_path / "socket.json")
    assert (
        main(
            [
                "lef-abstract",
                str(layout_path),
                "--socket",
                socket_path,
                "--macro-name",
                "analog_block",
                "--cell-library",
                "sky130_fd_sc_hd",
                "-o",
                str(tmp_path / "out.lef"),
            ]
        )
        == 0
    )
    assert "    antenna: not computed (opt_in_off)" in capsys.readouterr().out


def test_read_back_mismatch_is_reported(tmp_path, monkeypatch):
    """The report's ``lef_statements`` are read from the bytes on disk: a
    writer that drops the statements leaves them empty and warns."""
    real_write = lef_abstract_module._write_lef

    def write(**kwargs):
        real_write(**kwargs)
        path = Path(kwargs["output_path"])
        kept = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if "ANTENNA" not in line
        ]
        path.write_text("\n".join(kept) + "\n", encoding="utf-8")

    monkeypatch.setattr(lef_abstract_module, "_write_lef", write)
    report, _lef = _run(tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN))
    pin = _pin(report, "IN")
    assert pin["antenna"]["gate_area_um2"] == pytest.approx(IN_GATE)
    assert pin["antenna"]["lef_statements"] == []
    assert any(
        "ANTENNA statements read back from the LEF differ" in w
        for w in report["warnings"]
    )


def test_read_back_antenna_statements_tolerates_layout_and_comments():
    lef = """\
MACRO m
  PIN A
    ANTENNAGATEAREA 0.100000 ; # gate
      ANTENNAPARTIALMETALAREA   0.200000   LAYER met1 ;
    PORT
      LAYER met1 ;
    END
  END A
  PIN B
    ANTENNADIFFAREA 0.300000 ;
  END B
  OBS
    LAYER met1 ;
  END
END m
ANTENNAGATEAREA 0.9 ;   # outside any PIN: ignored
END LIBRARY
"""
    assert read_back_antenna_statements(lef) == {
        "A": [
            "ANTENNAGATEAREA 0.100000",
            "ANTENNAPARTIALMETALAREA 0.200000 LAYER met1",
        ],
        "B": ["ANTENNADIFFAREA 0.300000"],
    }


def test_antenna_statements_omit_zero_and_uncomputed_areas():
    assert antenna_statements(None) == []
    assert antenna_statements({"status": "not_computed", "reason": "opt_in_off"}) == []
    block = {
        "status": "computed",
        "gate_area_um2": 0.0,
        "diff_area_um2": 0.123456789,
        "gate_area_by_layer": [],
        "diff_area_by_layer": [],
        "partial_metal_area_um2": [
            {"layer": "met1", "area_um2": 0.0},
            {"layer": "li1", "area_um2": 0.5},
        ],
    }
    assert antenna_statements(block) == [
        "ANTENNADIFFAREA 0.123457",
        "ANTENNAPARTIALMETALAREA 0.500000 LAYER li1",
    ]
    by_layer = {
        **block,
        "diff_area_by_layer": [
            {"layer": "li1", "area_um2": 0.0},
            {"layer": "met1", "area_um2": 0.25},
        ],
        "partial_metal_area_um2": [],
    }
    assert antenna_statements(by_layer) == ["ANTENNADIFFAREA 0.250000 LAYER met1"]

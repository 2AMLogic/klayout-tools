"""``request.latch_map`` pin validation (issue #9245): the cell and polarity
checks of issue #9215 said nothing about the entry's ``enable``, ``data`` and
``q``, so an entry naming pins the cell lacks, or has in another role, exited
``0`` and produced an undriven or miswired latch. Where the Liberty declares
the cell's pins, each is now checked before the techmap is written."""

from __future__ import annotations

import json
import os
import re
import subprocess

import pytest

from klayout_tools import synthesize, synthesize_driving_cell
from klayout_tools.cli import main
from klayout_tools.liberty_parse import parse_liberty
from klayout_tools.synthesize import SynthesizeError
from test_synthesize import (
    _GCD_RTL,
    _REAL_SKY130_VARIANT,
    _base_request,
    _isolate_pdk,
    _make_pdk_install,
    _write,
    _write_request,
)
from test_synthesize_arithmetic import requires_engine
from test_synthesize_latch_map import (
    _LATCH_CELLS,
    _POS,
    _run,
    requires_latch_engine,
)

# --------------------------------------------------------------------------- #
# Pin validation (issue #9245): pin names and roles are checked against the
# Liberty before the techmap is written
# --------------------------------------------------------------------------- #

#: A hand-written liberty (no PDK data) whose cells declare ``pin`` groups the
#: way the installed libraries do, and whose ``latch`` groups cover the forms
#: the pin checks must read -- sky130's ``enable : "!GATE_N"`` and ``"GATE_N'"``,
#: gf180mcu's ``data_in : "(!D)"`` (its state variable is the complement and
#: ``Q`` is ``IQN1``, as in the real ``latq_1``) -- and the ones they must
#: decline: compound expressions, a pin with no ``direction``, two latch groups
#: that disagree, no latch group, and a cell that declares no pins at all.
_PINS_LIBERTY = """\
library (pins) {
    cell ("SKY_N") {
        area : 1;
        latch ("IQ","IQ_N") { data_in : "D"; enable : "!GATE_N"; }
        pin (D) { direction : input; }
        pin (GATE_N) { direction : input; }
        pin (Q) { direction : output; function : "IQ"; }
    }
    cell (LAT_TICK) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; enable : "GATE_N'"; }
        pin (D) { direction : input; }
        pin (GATE_N) { direction : input; }
        pin (Q) { direction : output; }
    }
    cell (LAT_P) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; enable : "E"; }
        pin (D) { direction : input; }
        pin (E) { direction : input; }
        pin (Q) { direction : output; }
    }
    cell (GF_LAT) {
        area : 1;
        latch (IQ1, IQN1) { data_in : "(!D)"; enable : "E"; }
        pin (D) { direction : input; }
        pin (E) { direction : input; }
        pin (Q) { direction : output; function : "IQN1"; }
    }
    cell (LAT_WIDE) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; enable : "E"; }
        pin (D) { direction : input; }
        pin (E) { direction : input; }
        pin (F) { direction : input; }
        pin (Q) { direction : output; }
        pin (NQ) { direction : output; function : "IQ_N"; }
        pin (BIDI) { direction : inout; }
    }
    cell (LAT_COMPOUND) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; enable : "E&EN"; }
        pin (D) { direction : input; }
        pin (E) { direction : input; }
        pin (EN) { direction : input; }
        pin (Q) { direction : output; }
    }
    cell (LAT_COMPOUND_DATA) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D|DL"; enable : "E"; }
        pin (D) { direction : input; }
        pin (DL) { direction : input; }
        pin (E) { direction : input; }
        pin (Q) { direction : output; }
    }
    cell (LAT_DISAGREE) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; enable : "E"; }
        latch (IQ2, IQ_N2) { data_in : "D"; enable : "F"; }
        pin (D) { direction : input; }
        pin (E) { direction : input; }
        pin (F) { direction : input; }
        pin (Q) { direction : output; }
    }
    cell (LAT_NO_DIRECTION) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; enable : "E"; }
        pin (D) { }
        pin (E) { }
        pin (F) { }
        pin (Q) { }
    }
    cell (LAT_NO_LATCH) {
        area : 1;
        pin (D) { direction : input; }
        pin (G) { direction : input; }
        pin (Q) { direction : output; }
    }
    cell (DLAT) { area : 1; }
}
"""

#: The issue's Sky130 clock-gate entry, on the fixture's look-alike cell.
_SKY_N = {"cell": "SKY_N", "enable": "GATE_N", "data": "D", "q": "Q"}
#: The issue's malformed entries against the real ``sky130_fd_sc_hd__dlxtn_1``
#: -> the start of the error each must produce.
_SKY130_BAD_PINS = [
    (
        {
            **_LATCH_CELLS["negative"],
            "enable": "NOT_A_PIN",
            "data": "ALSO_NOT",
            "q": "NOPE",
        },
        "request.latch_map.negative.enable 'NOT_A_PIN' is not a pin of cell "
        "'sky130_fd_sc_hd__dlxtn_1'",
    ),
    (
        {**_LATCH_CELLS["negative"], "enable": "D", "data": "GATE_N"},
        "request.latch_map.negative.enable 'D' is not the enable pin of cell "
        "'sky130_fd_sc_hd__dlxtn_1'",
    ),
    (
        {**_LATCH_CELLS["negative"], "data": "Q", "q": "D"},
        "request.latch_map.negative.data 'Q' is not the data pin of cell "
        "'sky130_fd_sc_hd__dlxtn_1'",
    ),
]


def _pins(cell, enable="E", data="D", q="Q"):
    return {"cell": cell, "enable": enable, "data": data, "q": q}


def _check(latch_map, liberty):
    """The response's ``latch_map`` block, after the flow's own shape validation."""
    resolved = synthesize._resolve_latch_map({"latch_map": latch_map})
    return synthesize._validate_latch_map_against_liberty(resolved, liberty)


def _rejection(latch_map, liberty):
    with pytest.raises(SynthesizeError) as excinfo:
        _check(latch_map, liberty)
    return str(excinfo.value)


@pytest.fixture
def pins_liberty(tmp_path):
    return _write(tmp_path / "pins.lib", _PINS_LIBERTY)


@pytest.mark.parametrize(
    "expression, pin",
    [
        ("D", "D"),
        (" (D) ", "D"),
        ("(!D)", "D"),
        ("!D", "D"),
        ("D'", "D"),
        ("(D)&(DL)", None),
        ("D|DL", None),
        ("(D", None),
        ("", None),
    ],
)
def test_latch_data_pin_reads_a_single_pin_reference(expression, pin):
    assert synthesize_driving_cell.latch_data_pin(expression) == pin


def test_latch_role_pins_reads_the_fixture(pins_liberty):
    library = parse_liberty(pins_liberty)
    roles = {
        cell.args[0]: synthesize_driving_cell.latch_role_pins(library, cell.args[0])
        for cell in library.children("cell")
        if cell.args
    }
    assert roles == {
        "SKY_N": ("GATE_N", "D"),
        "LAT_TICK": ("GATE_N", "D"),
        "LAT_P": ("E", "D"),
        "GF_LAT": ("E", "D"),
        "LAT_WIDE": ("E", "D"),
        "LAT_COMPOUND": (None, "D"),
        "LAT_COMPOUND_DATA": ("E", None),
        "LAT_DISAGREE": (None, "D"),
        "LAT_NO_DIRECTION": ("E", "D"),
        "LAT_NO_LATCH": (None, None),
        "DLAT": (None, None),
    }


@pytest.mark.parametrize(
    "latch_map",
    [
        ({"negative": _SKY_N}),
        ({"negative": _pins("LAT_TICK", "GATE_N")}),
        ({"positive": _pins("LAT_P")}),
        ({"positive": _pins("GF_LAT")}),
        ({"positive": _pins("LAT_WIDE")}),
        ({"positive": _pins("LAT_WIDE", q="NQ")}),
        ({"positive": _pins("LAT_COMPOUND")}),
        ({"positive": _pins("LAT_COMPOUND", enable="EN")}),
        ({"positive": _pins("LAT_COMPOUND_DATA")}),
        ({"positive": _pins("LAT_COMPOUND_DATA", data="DL")}),
        ({"positive": _pins("LAT_DISAGREE")}),
        ({"positive": _pins("LAT_DISAGREE", enable="F")}),
        ({"positive": _pins("LAT_NO_DIRECTION")}),
        ({"positive": _pins("LAT_NO_DIRECTION", q="F")}),
        ({"positive": _pins("LAT_NO_LATCH", "G")}),
        ({"positive": _POS}),
    ],
)
def test_valid_and_undeterminable_pin_mappings_are_accepted(pins_liberty, latch_map):
    assert _check(latch_map, pins_liberty) == {
        "mapped": latch_map,
        "validated": True,
        "techmap_path": None,
    }


@pytest.mark.parametrize("key", ["enable", "data", "q"])
@pytest.mark.parametrize("bad", ["NOT_A_PIN", "ALSO_NOT", "NOPE"])
def test_unknown_pin_name_is_rejected(pins_liberty, key, bad):
    message = _rejection({"negative": {**_SKY_N, key: bad}}, pins_liberty)
    assert f"request.latch_map.negative.{key} '{bad}'" in message
    assert "cell 'SKY_N'" in message
    assert "pins.lib" in message
    assert "(its pins are D, GATE_N, Q)" in message


def test_issue_entry_with_three_unknown_pins_reports_the_first_field(pins_liberty):
    entry = {"cell": "SKY_N", "enable": "NOT_A_PIN", "data": "ALSO_NOT", "q": "NOPE"}
    assert _rejection({"negative": entry}, pins_liberty) == (
        "request.latch_map.negative.enable 'NOT_A_PIN' is not a pin of cell 'SKY_N' "
        "in the resolved liberty 'pins.lib' (its pins are D, GATE_N, Q)"
    )


@pytest.mark.parametrize(
    "polarity, entry, key, expected, attribute",
    [
        ("negative", _pins("SKY_N", "D", "GATE_N"), "enable", "GATE_N", "enable"),
        ("negative", _pins("LAT_TICK", "D", "GATE_N"), "enable", "GATE_N", "enable"),
        ("positive", _pins("LAT_P", "D", "E"), "enable", "E", "enable"),
        ("positive", _pins("LAT_COMPOUND_DATA", enable="DL"), "enable", "E", "enable"),
        ("positive", _pins("LAT_P", data="Q", q="D"), "data", "D", "data_in"),
        ("positive", _pins("LAT_WIDE", data="F"), "data", "D", "data_in"),
        ("positive", _pins("LAT_COMPOUND", data="EN"), "data", "D", "data_in"),
        ("positive", _pins("LAT_DISAGREE", data="F"), "data", "D", "data_in"),
    ],
)
def test_existing_pin_in_the_wrong_role_is_rejected(
    pins_liberty, polarity, entry, key, expected, attribute
):
    message = _rejection({polarity: entry}, pins_liberty)
    assert message == (
        f"request.latch_map.{polarity}.{key} '{entry[key]}' is not the {key} pin of "
        f"cell '{entry['cell']}' in the resolved liberty 'pins.lib' (its latch "
        f"{attribute} is '{expected}'); latch_map.{key} must name that pin"
    )


@pytest.mark.parametrize(
    "polarity, entry, direction",
    [
        ("positive", _pins("LAT_WIDE", q="F"), "input"),
        ("positive", _pins("LAT_WIDE", q="BIDI"), "inout"),
        ("positive", _pins("LAT_COMPOUND", q="EN"), "input"),
        ("positive", _pins("LAT_COMPOUND_DATA", q="DL"), "input"),
        ("positive", _pins("LAT_DISAGREE", q="F"), "input"),
    ],
)
def test_q_pin_with_a_non_output_direction_is_rejected(
    pins_liberty, polarity, entry, direction
):
    message = _rejection({polarity: entry}, pins_liberty)
    assert message == (
        f"request.latch_map.{polarity}.q '{entry['q']}' has direction '{direction}' "
        f"in cell '{entry['cell']}' in the resolved liberty 'pins.lib'; latch_map.q "
        "must name an output pin (expected direction 'output')"
    )


def test_unknown_cell_and_polarity_messages_are_unchanged(pins_liberty):
    assert _rejection({"negative": _pins("NOPE")}, pins_liberty) == (
        "request.latch_map.negative.cell 'NOPE' is not a cell in the resolved "
        "liberty 'pins.lib'"
    )
    # The polarity check still runs first: a bad enable pin does not mask it.
    assert _rejection(
        {"positive": {**_SKY_N, "enable": "NOT_A_PIN"}}, pins_liberty
    ).startswith("request.latch_map.positive.cell 'SKY_N' is an active-low-enable")


def test_cell_without_pins_skips_every_pin_check(tmp_path):
    liberty = _write(
        tmp_path / "cell_only.lib", "library (t) { cell (DLAT) { area : 1; } }\n"
    )
    assert _check({"positive": _POS}, liberty) == {
        "mapped": {"positive": _POS},
        "validated": True,
        "techmap_path": None,
    }


def test_unreadable_liberty_skips_pin_checks_too(tmp_path):
    entry = {"cell": "SKY_N", "enable": "NOT_A_PIN", "data": "ALSO_NOT", "q": "NOPE"}
    assert _check({"negative": entry}, str(tmp_path / "missing.lib")) == {
        "mapped": {"negative": entry},
        "validated": False,
        "techmap_path": None,
    }


def test_pin_rejection_writes_no_techmap(tmp_path):
    liberty = _write(tmp_path / "pins.lib", _PINS_LIBERTY)
    with pytest.raises(SynthesizeError, match="request.latch_map.negative.enable"):
        synthesize._prepare_latch_map(
            {"negative": _pins("SKY_N", "NOT_A_PIN", "ALSO_NOT", "NOPE")},
            liberty,
            str(tmp_path),
            "top",
        )
    assert not (tmp_path / "top_latch_map.v").exists()


def test_cli_unknown_pin_exits_one_before_any_yosys_run(
    tmp_path, monkeypatch, capsys, real_build_identity_git
):
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    liberty = (
        install_root
        / "sky130A"
        / "libs.ref"
        / "sky130_fd_sc_hd"
        / "lib"
        / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    )
    liberty.write_text(_PINS_LIBERTY, encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd.v", _GCD_RTL)
    entry = _pins("SKY_N", "NOT_A_PIN", "ALSO_NOT", "NOPE")
    request_path = _write_request(
        tmp_path / "request.json", _base_request(latch_map={"negative": entry})
    )
    yosys_runs: list = []
    real_run = subprocess.run

    def record(cmd, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] == "yosys":
            yosys_runs.append(cmd)
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(synthesize.subprocess, "run", record)

    exit_code = main(["synthesize", request_path, "--format", "json"])

    assert exit_code == 1
    err = json.loads(capsys.readouterr().err)
    assert err["error"]["command"] == "synthesize"
    assert err["error"]["message"] == (
        "request.latch_map.negative.enable 'NOT_A_PIN' is not a pin of cell 'SKY_N' "
        "in the resolved liberty 'sky130_fd_sc_hd__tt_025C_1v80.lib' (its pins are "
        "D, GATE_N, Q)"
    )
    assert yosys_runs == []
    assert not list((tmp_path / ".klt").rglob("*_latch_map.v"))


@requires_latch_engine
def test_real_sky130_latch_roles_name_existing_input_pins():
    # Every latch cell in the installed library: the enable and data pins the
    # validator infers are pins the liberty declares, with direction input,
    # and each cell has an output pin for ``q``.
    root, variant = _REAL_SKY130_VARIANT
    liberty = os.path.join(
        root,
        variant,
        "libs.ref",
        "sky130_fd_sc_hd",
        "lib",
        "sky130_fd_sc_hd__tt_025C_1v80.lib",
    )
    library = parse_liberty(liberty)
    latch_cells = [cell for cell in library.children("cell") if cell.children("latch")]
    assert latch_cells
    for cell in latch_cells:
        directions = {
            pin.args[0]: pin.attributes.get("direction")
            for pin in cell.children("pin")
            if pin.args
        }
        enable, data = synthesize_driving_cell.latch_role_pins(library, cell.args[0])
        assert directions.get(enable) == "input", cell.args[0]
        assert directions.get(data) == "input", cell.args[0]
        assert "output" in directions.values(), cell.args[0]


@requires_engine
@requires_latch_engine
def test_integration_valid_map_keeps_the_clock_gate_wiring(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, {"negative": _LATCH_CELLS["negative"]})
    assert report["latch_map"] == {
        "mapped": {"negative": _LATCH_CELLS["negative"]},
        "validated": True,
        "techmap_path": report["latch_map"]["techmap_path"],
    }
    (netlist,) = [
        path
        for path in (tmp_path / ".klt").rglob("*.v")
        if not path.name.endswith("_latch_map.v")
    ]
    latch = re.search(
        r"sky130_fd_sc_hd__dlxtn_1\s+\S+\s+\(([^;]*)\);", netlist.read_text()
    )
    assert latch is not None, netlist.read_text()
    assert dict(re.findall(r"\.(\w+)\((\w+)\)", latch.group(1))) == {
        "D": "en",
        "GATE_N": "clk",
        "Q": "en_l",
    }


@requires_engine
@requires_latch_engine
@pytest.mark.parametrize("entry, message", _SKY130_BAD_PINS)
def test_integration_real_sky130_bad_pins_are_rejected_before_mapping(
    tmp_path, monkeypatch, entry, message
):
    with pytest.raises(SynthesizeError) as excinfo:
        _run(tmp_path, monkeypatch, {"negative": entry})
    assert str(excinfo.value).startswith(message)
    assert not list((tmp_path / ".klt").rglob("*_latch_map.v"))

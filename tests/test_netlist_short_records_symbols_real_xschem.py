"""``klt netlist`` against real xschem, for a drawing or text record that is
short of its number fields in a symbol file (issue #10619).

The live half of ``test_netlist_short_records_symbols.py``, with the issue's
fixture and command: ``foo.sym`` with the record before pin ``Z``, ``foo.sch``
with ``iopin.sym`` ports, and ``block.sch`` placing the symbol. Each case
skips where xschem or its stock ``devices/`` library is not installed.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test modules)

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from test_netlist_short_records_real_xschem import (
    _CHILD_SYMBOL,
    _argv,
    _schematic,
    _without_the_gate,
    rcfile,  # noqa: F401  (a fixture)
)
from test_netlist_stock_library import stock_library  # noqa: F401  (a fixture)

# --------------------------------------------------------------------------- #
# A symbol file (issue #10619)
# --------------------------------------------------------------------------- #

#: Pin ``Z`` of ``foo.sym``, on the line after a case's record.
PIN_Z = "B 5 7.5 -2.5 12.5 2.5 {name=Z dir=inout}"
#: The issue's five records before the pin. For each, xschem 3.4.7 wrote
#: ``x1 net1 foo`` and ``.subckt foo A``: the port is gone from both.
_SYMBOL_SHORT = [
    "L 4 0 0 10",
    "B 4 0 0 10",
    "A 4 0 0 5 0",
    "P 4 2 0 0 10",
    "T {note} 0 0 0 0 0.4",
]
#: The issue's controls before the pin, each with whether xschem warned:
#: the complete line does not, the two that stop on their own line do. For
#: each, the card and the subcircuit line kept both pins.
_BOTH_PINS = ["x1 net1 net2 foo", ".subckt foo A Z"]
_SYMBOL_CONTROLS = [
    ("L 4 0 0 10 10 {}", False),
    ("L 4 0 0 10 {}", True),
    ("T {note} 0 0 0 0 0.4 {}", True),
]
_SHEET = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nS {}\nE {}\n"
#: ``foo.sch``: the two ports, and ``extra`` instances.
_FOO_SCH = (
    _SHEET + "C {devices/iopin.sym} 0 0 0 0 {name=pA lab=A}\n"
    "C {devices/iopin.sym} 100 0 0 0 {name=pZ lab=Z}\n"
)


def _symbol_fixture(tmp_path, record, kind="subcircuit", foo_sch_extra="") -> str:
    """The issue's fixture: ``foo.sym`` at the origin with ``record`` before
    pin ``Z``, ``foo.sch`` with ``iopin.sym`` ports ``A`` and ``Z``, and
    ``block.sch`` placing the symbol as ``x1``. Returns ``block.sch``."""
    _schematic(
        tmp_path,
        _CHILD_SYMBOL.replace("type=subcircuit", f"type={kind}")
        + f"{record}\n{PIN_Z}\n",
        "foo.sym",
    )
    _schematic(tmp_path, _FOO_SCH + foo_sch_extra, "foo.sch")
    return _schematic(tmp_path, _SHEET + "C {foo.sym} 0 0 0 0 {name=x1}\n")


def _cards_starting(deck: Path, *starts: str) -> list[str]:
    return [
        line
        for line in deck.read_text(encoding="utf-8").splitlines()
        if line.startswith(starts)
    ]


@pytest.mark.parametrize("record", _SYMBOL_SHORT)
def test_generate_and_check_reject_the_symbol_missing_pin_z(
    tmp_path, rcfile, capsys, monkeypatch, record
):
    """The issue's table: each short record takes pin ``Z`` with it, and the
    run used to report ``generated``."""
    schematic = _symbol_fixture(tmp_path, record)
    output = tmp_path / "block.spice"
    line = _CHILD_SYMBOL.count("\n") + 1
    finding = {
        "symbol": str(tmp_path / "foo.sym"),
        "line": line,
        "record": record,
        "discarded_line": line + 1,
        "discarded": PIN_Z,
    }

    # Obtain the exact, incomplete deck this xschem writes for this fixture.
    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        assert main(_argv(schematic, output, rcfile)) == 0
        assert _cards_starting(output, "x1", ".subckt foo") == [
            "x1 net1 foo",
            ".subckt foo A",
        ]
        capsys.readouterr()
        assert main(_argv(schematic, output, rcfile, "--check")) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "match"
    before = output.read_bytes()

    assert main(_argv(schematic, output, rcfile, "--check")) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "short_drawing_record"
    assert error["short_drawing_records"] == [finding]
    assert output.read_bytes() == before

    fresh = tmp_path / "new.spice"
    assert main(_argv(schematic, fresh, rcfile)) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "short_drawing_record"
    assert error["short_drawing_records"] == [finding]
    assert not fresh.exists()


@pytest.mark.parametrize(("record", "warns"), _SYMBOL_CONTROLS)
def test_the_symbol_controls_still_generate_both_pins(
    tmp_path, rcfile, capsys, record, warns
):
    """The issue's regression controls: the same warning, and both pins."""
    schematic = _symbol_fixture(tmp_path, record)
    output = tmp_path / "block.spice"

    assert main(_argv(schematic, output, rcfile)) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "generated"
    assert ("missing fields for" in document["diagnostics"]["stderr"]) is warns
    assert _cards_starting(output, "x1", ".subckt foo") == _BOTH_PINS
    assert main(_argv(schematic, output, rcfile, "--check")) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_a_primitive_symbol_is_rejected_with_no_sym_path_in_the_deck(
    tmp_path, rcfile, capsys, monkeypatch
):
    """A primitive's symbol leaves no ``** sym_path:`` comment, so only the
    instance's reference names the file."""
    schematic = _symbol_fixture(tmp_path, "L 4 0 0 10", kind="resistor")
    output = tmp_path / "block.spice"

    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        assert main(_argv(schematic, output, rcfile)) == 0
    assert "sym_path" not in output.read_text(encoding="utf-8")
    assert _cards_starting(output, "x1") == ["x1 net1 foo"]
    capsys.readouterr()

    assert main(_argv(schematic, output, rcfile)) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "short_drawing_record"
    (found,) = error["short_drawing_records"]
    assert (found["symbol"], found["record"]) == (
        str(tmp_path / "foo.sym"),
        "L 4 0 0 10",
    )


def test_an_unused_malformed_symbol_beside_the_sheet_leaves_the_export(
    tmp_path, rcfile, capsys
):
    """Only a symbol an instance loads is read."""
    schematic = _symbol_fixture(tmp_path, "L 4 0 0 10 10 {}")
    _schematic(
        tmp_path,
        _CHILD_SYMBOL + "L 4 0 0 10\nB 5 0 0 10 10 {name=Q dir=in}\n",
        "unused.sym",
    )
    output = tmp_path / "block.spice"

    assert main(_argv(schematic, output, rcfile)) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "generated"
    assert _cards_starting(output, "x1", ".subckt foo") == _BOTH_PINS


def test_a_symbol_only_a_subcircuit_sheet_loads_is_read(
    tmp_path, rcfile, capsys, monkeypatch
):
    """``foo.sch`` places a resistor whose symbol lost a pin. The deck names
    only ``foo.sym``; the resistor's file is found from the sub-sheet's
    instance."""
    resistor = (
        _CHILD_SYMBOL.replace("type=subcircuit", "type=resistor").replace(
            'format="@name @pinlist @symname"\ntemplate="name=x1"',
            'format="@name @pinlist @value" template="name=R1"',
        )
        + "L 4 0 0 10\nB 5 7.5 -2.5 12.5 2.5 {name=M dir=inout}\n"
    )
    _schematic(tmp_path, resistor, "bar.sym")
    schematic = _symbol_fixture(
        tmp_path,
        "B 5 0 0 10 10 {name=outline}",
        foo_sch_extra="C {bar.sym} 200 0 0 0 {name=R1 value=1k}\n",
    )
    output = tmp_path / "block.spice"

    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        assert main(_argv(schematic, output, rcfile)) == 0
    assert _cards_starting(output, "R1") == ["R1 net1 1k"]
    assert [
        line
        for line in output.read_text(encoding="utf-8").splitlines()
        if "sym_path" in line
    ] == [f"** sym_path: {tmp_path / 'foo.sym'}"]
    capsys.readouterr()

    assert main(_argv(schematic, output, rcfile)) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "short_drawing_record"
    (found,) = error["short_drawing_records"]
    assert (found["symbol"], found["record"]) == (
        str(tmp_path / "bar.sym"),
        "L 4 0 0 10",
    )
    assert found["discarded"] == "B 5 7.5 -2.5 12.5 2.5 {name=M dir=inout}"


@pytest.mark.parametrize(
    ("record", "report"),
    [
        ("L 9999 0 0 10", "l_s_d(): WARNING: wrong or missing line layer"),
        ("L 9999 0 0 10 20", "l_s_d(): WARNING: wrong or missing line layer"),
    ],
    ids=["short-after-the-layer", "all-coordinates-without-braces"],
)
def test_a_layer_the_symbol_loader_rejects_keeps_the_pin(
    tmp_path, rcfile, capsys, record, report
):
    """As in a schematic, the symbol loader stops a rejected layer on its own
    line, so the pin after it survives and the run passes."""
    schematic = _symbol_fixture(tmp_path, record)
    output = tmp_path / "block.spice"

    assert main(_argv(schematic, output, rcfile)) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "generated"
    assert report in document["diagnostics"]["stderr"]
    assert _cards_starting(output, "x1", ".subckt foo") == _BOTH_PINS

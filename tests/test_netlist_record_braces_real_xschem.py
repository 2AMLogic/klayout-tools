"""``klt netlist`` against real xschem, for a record that has no ``{...}``
(issue #10575).

The live half of ``test_netlist_record_braces.py``: the issue's fixture and
command, a subcircuit's sheet, a generated subcircuit, and every row of that
module's ``CASES`` table run through xschem itself. Each case skips where
xschem or its stock ``devices/`` library is not installed.
"""

# ruff: noqa: F811  (a fixture imported from a sibling test module)

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from klayout_tools import netlist as netlist_module
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from test_netlist_record_braces import (
    BARE,
    CASES,
    HEADER,
    R1,
    R2,
    WIRE,
    _schematic,
    _then_resistors,
)
from test_netlist_stock_library import stock_library  # noqa: F401  (a fixture)

_CHILD_SYMBOL = (
    "v {xschem version=3.4.7 file_version=1.2}\nG {}\n"
    'K {type=subcircuit\nformat="@name @pinlist @symname"\ntemplate="name=x1"}\n'
    "V {}\nS {}\nE {}\nB 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n"
)
_PIN = "C {devices/iopin.sym} 0 -30 0 0 {name=p1 lab=A}\n"


@pytest.fixture
def rcfile(tmp_path, stock_library) -> str:
    """An rc file that adds only the test's own directory. Skips where xschem
    or its stock devices are missing."""
    needed = ("res.sym", "iopin.sym")
    if not all((stock_library / "devices" / name).is_file() for name in needed):
        pytest.skip(f"this xschem install lacks one of {needed}")
    path = tmp_path / "rc"
    path.write_text(f"set XSCHEM_LIBRARY_PATH {{{tmp_path}}}\n", encoding="utf-8")
    return str(path)


def _argv(schematic: str, output: Path, rcfile: str, *extra: str) -> list[str]:
    """The issue's command."""
    argv = ["netlist", schematic, "--rcfile", rcfile, "--backend", "local"]
    return [*argv, "--block", "-o", str(output), "--format", "json", *extra]


def _cards(deck: Path) -> list[str]:
    text = deck.read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line[:1] in ("R", "x")]


def _without_the_gate(monkeypatch) -> None:
    monkeypatch.setattr(
        netlist_module, "check_no_record_without_braces", lambda *args: None
    )


@pytest.mark.parametrize("wire", [BARE, f"{BARE}\n# bias {{"], ids=["bare", "comment"])
def test_the_issue_fixture_fails_and_writes_nothing(tmp_path, rcfile, capsys, wire):
    schematic = _schematic(tmp_path, HEADER + _then_resistors(wire))
    Path(rcfile).write_text("", encoding="utf-8")  # the issue's empty rc file
    output = tmp_path / "block.spice"

    assert main(_argv(schematic, output, rcfile)) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == "record_without_braces"
    (found,) = error["records_without_braces"]
    assert (found["record"], found["consumed"]) == (BARE, R1)
    assert not output.exists()


@pytest.mark.parametrize("wire", [BARE, f"{BARE}\n# bias {{"], ids=["bare", "comment"])
def test_check_fails_on_the_deck_that_lost_the_instance(
    tmp_path, rcfile, capsys, monkeypatch, wire
):
    """The committed deck is what xschem writes for the same schematic, so
    without the gate the comparison says ``match``."""
    schematic = _schematic(tmp_path, HEADER + _then_resistors(wire))
    committed = tmp_path / "block.spice"
    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        assert main(_argv(schematic, committed, rcfile)) == 0
        assert _cards(committed) == ["R2 net2 net1 2k m=1"]
        capsys.readouterr()
        assert main(_argv(schematic, committed, rcfile, "--check")) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "match"
    before = committed.read_bytes()

    assert main(_argv(schematic, committed, rcfile, "--check")) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "record_without_braces"
    (found,) = error["records_without_braces"]
    assert (found["record"], found["consumed"]) == (BARE, R1)
    assert committed.read_bytes() == before


@pytest.mark.parametrize(
    "wire", [WIRE, f"{WIRE}\n# bias {{"], ids=["braced", "comment"]
)
def test_the_wire_with_braces_still_generates_both_resistors(
    tmp_path, rcfile, capsys, wire
):
    schematic = _schematic(tmp_path, HEADER + _then_resistors(wire))
    output = tmp_path / "block.spice"

    assert main(_argv(schematic, output, rcfile)) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "generated"
    assert _cards(output) == ["R1 net2 net1 1k m=1", "R2 net3 net1 2k m=1"]


@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_xschem_loses_what_the_table_says(tmp_path, rcfile, monkeypatch, case):
    """``CASES`` states what xschem does, so xschem has to agree with it.

    Two rows have a second fault that another gate refuses, so those gates are
    off too: ``three-coordinates`` (#10559) and ``empty-symbol-reference``
    (#10545).
    """
    _without_the_gate(monkeypatch)
    for gate in ("check_no_dropped_wire", "check_no_empty_symbol_reference"):
        monkeypatch.setattr(netlist_module, gate, lambda *args: None)
    schematic = _schematic(tmp_path, HEADER + case.text)
    output = tmp_path / "block.spice"

    run_netlist(schematic, str(output), rcfile=rcfile)

    drawn = set(re.findall(r"name=(R\d)", case.text))
    assert drawn - {card.split()[0] for card in _cards(output)} == case.lost


@pytest.mark.parametrize(
    "text",
    [
        f"N 0 -30 100 -30\n{WIRE}\n{R1}\n{R2}\n",
        f"{R1}\n{R2}\nN 0 -30 100 -30\n# bias {{\n{BARE}\n",
    ],
    ids=["wire-consumes-wire", "unclosed-brace-in-comment"],
)
def test_a_lost_wire_disconnects_the_resistors(tmp_path, rcfile, monkeypatch, text):
    """These ``CASES`` rows lose no resistor. They lose the node."""
    _without_the_gate(monkeypatch)
    output = tmp_path / "block.spice"

    run_netlist(_schematic(tmp_path, HEADER + text), str(output), rcfile=rcfile)

    first, second = (set(card.split()[1:3]) for card in _cards(output))
    assert len(first & second) == 1  # the top wire joins them, the lower is lost


@pytest.mark.parametrize(
    ("header", "wire"),
    [(HEADER, BARE), ("", BARE), (HEADER, f"{BARE}\n# bias {{")],
    ids=["version-record", "headerless", "comment"],
)
def test_a_subcircuit_sheet_fails_the_run(tmp_path, rcfile, monkeypatch, header, wire):
    _schematic(tmp_path, _CHILD_SYMBOL, "child.sym")
    child = _schematic(tmp_path, header + _PIN + _then_resistors(wire), "child.sch")
    top = _schematic(tmp_path, HEADER + "C {child.sym} 0 0 0 0 {name=x1}\n")
    output = tmp_path / "block.spice"
    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        run_netlist(top, str(tmp_path / "lost.spice"), rcfile=rcfile)
    assert [card[:2] for card in _cards(tmp_path / "lost.spice")] == ["x1", "R2"]

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(top, str(output), rcfile=rcfile)

    (found,) = excinfo.value.details["records_without_braces"]
    assert Path(found["schematic"]).samefile(child)
    assert (found["record"], found["consumed"]) == (BARE, R1)
    assert not output.exists()


@pytest.mark.parametrize("shebang", ["#!/bin/sh\n", ""], ids=["shebang", "none"])
def test_a_generated_subcircuit_still_netlists(tmp_path, rcfile, shebang):
    """The deck names the program. Read as a sheet, its text would fail."""
    _schematic(tmp_path, _CHILD_SYMBOL, "child.sym")
    sheet = HEADER + _PIN + _then_resistors(WIRE)
    program = f"{shebang}N=1\nG=2\ncat <<'END'\n{sheet}END\n"
    Path(_schematic(tmp_path, program, "gen.sh")).chmod(0o755)
    instance = "C {child.sym} 0 0 0 0 {name=x1 schematic=gen.sh(1)}\n"
    output = tmp_path / "block.spice"

    run_netlist(_schematic(tmp_path, HEADER + instance), str(output), rcfile=rcfile)

    assert "gen.sh\n" in output.read_text(encoding="utf-8")
    assert [card[:2] for card in _cards(output)] == ["x1", "R1", "R2"]

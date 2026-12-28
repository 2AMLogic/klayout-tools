"""``klt netlist`` fails on a wire record xschem drops for missing coordinate
fields (issue #10559).

xschem 3.4.7 reads four coordinates after a wire's ``N`` tag. A record with
fewer, such as ``N 0 30 100 {lab=MID}``, is dropped with ``WARNING:  missing
fields for WIRE object, ignoring`` on stderr, and the pins it joined end up on
separate nets. The run used to report ``generated``.

The stub cases extend ``test_netlist.py``'s stub-xschem contract (see its
module docstring): the stub writes the deck and the stderr text that real
xschem 3.4.7 produced for the same schematic. The live cases run real xschem
and skip where it or its stock ``devices/`` library is not installed.
``_RECORDS`` is one table for both: the scan that names a dropped record must
pick the records xschem itself drops.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test modules)

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import netlist as netlist_module
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_dropped_wires import (
    _incomplete_wire_records,
    check_no_dropped_wire,
)
from test_netlist import (  # noqa: F401  (argv_log is a fixture)
    _STUB_PREAMBLE,
    _write_stub,
    argv_log,
)
from test_netlist_stock_library import stock_library  # noqa: F401  (a fixture)

_HEADER = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
#: The issue's wire record, line 7 of its schematic, and its control.
_THREE_FIELDS = "N 0 30 100 {lab=MID}"
_FOUR_FIELDS = "N 0 30 100 30 {lab=MID}"
_RESISTORS = (
    "C {devices/res.sym} 0 0 0 0 {name=R1 value=1k m=1}\n"
    "C {devices/res.sym} 100 0 0 0 {name=R2 value=2k m=1}\n"
)

_WARNING = "WARNING:  missing fields for WIRE object, ignoring"
#: What xschem 3.4.7 printed for the issue's schematic, and the cards it wrote.
_DROPPED_STDERR = f"{_WARNING}\nSKIPPING |{{lab=MID}}|"
_DROPPED_CARDS = "R1 net1 net2 1k m=1\nR2 net3 net4 2k m=1"
#: The cards it wrote for the control.
_CONTROL_CARDS = "R1 net2 net1 1k m=1\nR2 net3 net1 2k m=1"

#: Prints ``$STUB_STDERR`` as xschem prints its warning, then netlists.
_STUB_WITH_STDERR = (
    _STUB_PREAMBLE
    + r"""
printf '%s\n' "$STUB_STDERR" >&2
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
exit 1
"""
)

#: Records after ``_HEADER`` (so the first is on line 7), and the lines of the
#: wires xschem 3.4.7 dropped. The live case below runs each row through it.
_RECORDS = {
    "three-fields": (f"{_THREE_FIELDS}\n", [7]),
    "no-fields": ("N {lab=MID}\n", [7]),
    "letter-for-a-coordinate": ("N 0 30 x 30 {lab=MID}\n", [7]),
    "crlf": (f"{_THREE_FIELDS}\r\n", [7]),
    "no-final-newline": ("N 0 30 100", [7]),
    "two-dropped-one-kept": (
        f"{_THREE_FIELDS}\n{_FOUR_FIELDS}\nN 0 -30 {{lab=B}}\n",
        [7, 9],
    ),
    # xschem looks for the fourth field on the next line and discards that line.
    "takes-the-next-record-with-it": (f"N 0 30 100\n{_THREE_FIELDS}\n", [7]),
    # Dropping the record leaves the rest of its attributes to be read as records.
    "attributes-over-two-lines": ("N 0 30 100 {lab=MID\nN 1 2}\n", [7, 8]),
    "after-a-comment-with-a-brace": (f"# bias {{\n{_THREE_FIELDS}\n", [8]),
    "after-a-brace-in-a-wire's-tail": (
        f"N 0 -30 100 -30 {{}} {{\n{_THREE_FIELDS}\n",
        [8],
    ),
    "after-an-unknown-record": (f"foo {{a\nb}} {{c}}\n{_THREE_FIELDS}\n", [9]),
    "four-fields": (f"{_FOUR_FIELDS}\n", []),
    "fourth-field-on-the-next-line": ("N 0 30 100\n30 {lab=MID}\n", []),
    "signs-points-and-exponents": ("N -0 3e1 1.E+2 +30. {lab=MID}\n", []),
    "wire-like-line-inside-a-text": (
        "T {a \\} b\nN 0 30 100\nc} 0 0 0 0 0.4 0.4 {}\n",
        [],
    ),
    "wire-like-line-inside-attributes": (
        "C {devices/res.sym} 200 0 0 0 {name=R3 value=3k m=1\nN 0 30 100\n}\n",
        [],
    ),
    "string-that-never-closes": ("N 0 30 100 30 {lab=MID\nN 0 30 100\n", []),
    "unknown-record-that-never-closes": ("foo {a\nN 0 30 100\n", []),
}


def _schematic(tmp_path: Path, records: str, name: str = "block.sch") -> str:
    path = tmp_path / name
    path.write_text(_HEADER + records, encoding="utf-8", newline="")
    return str(path)


def _netlist_argv(schematic: str, output: Path, *extra: str) -> list[str]:
    argv = ["netlist", schematic, "--backend", "local", "--block"]
    return [*argv, "-o", str(output), "--format", "json", *extra]


def _error(capsys) -> dict:
    return json.loads(capsys.readouterr().err)["error"]


def _nodes(deck: str) -> dict[str, set[str]]:
    """The two nodes of each resistor card, by name."""
    cards = [line.split() for line in deck.splitlines() if line.startswith("R")]
    return {card[0]: set(card[1:3]) for card in cards}


@pytest.fixture
def dropped(tmp_path, argv_log, monkeypatch) -> tuple[str, str]:
    """The issue's schematic, and a stub that answers as xschem 3.4.7 did."""
    schematic = _schematic(tmp_path, f"{_THREE_FIELDS}\n{_RESISTORS}")
    monkeypatch.setenv(
        "NETLIST_BODY",
        f"** sch_path: {schematic}\n**.subckt block\n{_DROPPED_CARDS}\n**.ends\n.end",
    )
    monkeypatch.setenv("STUB_STDERR", _DROPPED_STDERR)
    return schematic, _write_stub(tmp_path, _STUB_WITH_STDERR)


# --------------------------------------------------------------------------- #
# The gate, against the stub xschem
# --------------------------------------------------------------------------- #


def test_dropped_wire_exits_nonzero_and_writes_nothing(tmp_path, dropped, capsys):
    schematic, binary = dropped
    output = tmp_path / "block.spice"

    assert main(_netlist_argv(schematic, output, "--xschem-binary", binary)) == 1

    error = _error(capsys)
    assert error["code"] == "incomplete_wire_record"
    # One entry, though the deck's ``** sch_path:`` names the top sheet too.
    assert error["incomplete_wire_records"] == [
        {"schematic": schematic, "line": 7, "record": _THREE_FIELDS}
    ]
    assert error["incomplete_wire_record_count"] == 1
    assert error["xschem_warning_count"] == 1
    assert f"{schematic} line 7: '{_THREE_FIELDS}'" in error["message"]
    assert not output.exists()


def test_check_reports_the_error_and_preserves_the_deck(tmp_path, dropped, capsys):
    schematic, binary = dropped
    output = tmp_path / "block.spice"
    incomplete = f".subckt block\n{_DROPPED_CARDS}\n.ends\n".encode()
    output.write_bytes(incomplete)

    argv = _netlist_argv(schematic, output, "--check", "--xschem-binary", binary)

    assert main(argv) == 1
    assert _error(capsys)["code"] == "incomplete_wire_record"
    assert output.read_bytes() == incomplete


def test_xschem_s_warning_decides_not_the_scan(tmp_path, dropped, monkeypatch):
    """The control's stderr has no warning, so its deck is written. A record
    the scan would name does not fail a run xschem did not warn about."""
    schematic, binary = dropped
    monkeypatch.setenv("NETLIST_BODY", _CONTROL_CARDS)
    # xschem echoes what is left on a record's line; that echo is no warning.
    monkeypatch.setenv("STUB_STDERR", f"SKIPPING | {_WARNING}|")
    output = tmp_path / "block.spice"

    payload = run_netlist(schematic, str(output), xschem_binary=binary)

    assert payload["status"] == "generated"
    assert _CONTROL_CARDS in output.read_text(encoding="utf-8")


def test_a_warning_fails_the_run_when_no_record_is_located(tmp_path):
    """A generated subcircuit has no schematic on disk: its ``sch_path`` names
    the program. Neither that nor a file klt cannot read is scanned."""
    schematic = _schematic(tmp_path, f"{_FOUR_FIELDS}\n")
    generator = tmp_path / "gen.py"
    generator.write_text("#!/usr/bin/env python3\nN = 4\n", encoding="utf-8")
    (tmp_path / "block.spice").write_text(
        f"** sch_path: {generator}\n** sch_path: {tmp_path / 'absent.sch'}\n",
        encoding="utf-8",
    )
    # xschem does not start a line for its warning: text an rc file left on
    # stderr without a newline is in front of it.
    stderr = f"loading my rc{_WARNING}\n"

    with pytest.raises(NetlistError) as excinfo:
        check_no_dropped_wire(stderr, schematic, str(tmp_path), ["block.spice"])

    assert excinfo.value.code == "incomplete_wire_record"
    assert excinfo.value.details == {
        "incomplete_wire_records": [],
        "incomplete_wire_record_count": 0,
        "xschem_warning_count": 1,
    }
    assert f"klt located 0 of them in {schematic}. " in str(excinfo.value)


def test_more_than_twenty_records_are_counted_not_listed(tmp_path):
    schematic = _schematic(tmp_path, f"{_THREE_FIELDS}\n" * 23)

    with pytest.raises(NetlistError) as excinfo:
        check_no_dropped_wire(f"{_WARNING}\n" * 23, schematic, "", [])

    details = excinfo.value.details
    assert [found["line"] for found in details["incomplete_wire_records"]] == list(
        range(7, 27)
    )
    assert details["incomplete_wire_record_count"] == 23
    assert "; ... and 3 more" in str(excinfo.value)


@pytest.mark.parametrize("records, lines", _RECORDS.values(), ids=list(_RECORDS))
def test_scan_names_the_wires_xschem_drops(records, lines):
    found = _incomplete_wire_records((_HEADER + records).encode())

    assert [line for line, _ in found] == lines


def test_a_record_is_the_text_xschem_discarded_on_one_line():
    swallowed = f"N 0 30 100\n{_RESISTORS}"
    [(_, record)] = _incomplete_wire_records(swallowed.encode())
    assert record == " ".join(swallowed.splitlines()[:2])

    [(_, record)] = _incomplete_wire_records(f"N 0 {{lab={'x' * 400}}}\n".encode())
    assert record == f"N 0 {{lab={'x' * 400}"[:200]


def test_a_line_ended_by_a_carriage_return_alone_is_a_line():
    """A line ending is a line ending to xschem (issue #10588). The private
    reader this gate kept missed the wire with carriage returns alone and
    found it with CRLF; the shared reader finds both."""
    version = b"v {xschem version=3.4.7 file_version=1.2}"
    for ending in (b"\r", b"\r\n", b"\n"):
        records = version + ending + b"N 1 2 {}" + ending + b"N 1 2 3 4 {}" + ending

        assert _incomplete_wire_records(records) == [(2, "N 1 2 {}")]


# --------------------------------------------------------------------------- #
# Real xschem
# --------------------------------------------------------------------------- #


@pytest.fixture
def rcfile(tmp_path, stock_library) -> str:
    """An empty rc file, as in the issue's command."""
    if not (stock_library / "devices" / "res.sym").is_file():
        pytest.skip("this xschem install lacks devices/res.sym")
    path = tmp_path / "rc"
    path.write_text("", encoding="utf-8")
    return str(path)


def test_real_xschem_drops_the_wire_and_the_run_now_fails(
    tmp_path, rcfile, monkeypatch, capsys
):
    """The issue's fixture and command. Without the gate the run writes a deck
    whose resistors share no node; with it, that deck keeps its bytes."""
    schematic = _schematic(tmp_path, f"{_THREE_FIELDS}\n{_RESISTORS}")
    output = tmp_path / "block.spice"
    argv = _netlist_argv(schematic, output, "--rcfile", rcfile)

    assert main(argv) == 1
    assert _error(capsys)["incomplete_wire_records"] == [
        {"schematic": schematic, "line": 7, "record": _THREE_FIELDS}
    ]
    assert not output.exists()

    with monkeypatch.context() as before:
        before.setattr(netlist_module, "check_no_dropped_wire", lambda *_: None)
        assert main(argv) == 0
        assert main([*argv, "--check"]) == 0
    capsys.readouterr()
    incomplete = output.read_bytes()
    nodes = _nodes(incomplete.decode())
    assert not nodes["R1"] & nodes["R2"]

    assert main([*argv, "--check"]) == 1
    assert _error(capsys)["code"] == "incomplete_wire_record"
    assert output.read_bytes() == incomplete


def test_real_xschem_joins_the_resistors_with_all_four_fields(tmp_path, rcfile):
    schematic = _schematic(tmp_path, f"{_FOUR_FIELDS}\n{_RESISTORS}")
    output = tmp_path / "block.spice"

    payload = run_netlist(schematic, str(output), block=True, rcfile=rcfile)

    assert payload["status"] == "generated"
    nodes = _nodes(output.read_text(encoding="utf-8"))
    assert len(nodes["R1"] & nodes["R2"]) == 1


@pytest.mark.parametrize("records, lines", _RECORDS.values(), ids=list(_RECORDS))
def test_real_xschem_drops_the_wires_the_scan_names(tmp_path, rcfile, records, lines):
    schematic = _schematic(tmp_path, records)
    output = tmp_path / "block.spice"

    if not lines:
        payload = run_netlist(schematic, str(output), rcfile=rcfile)
        assert _WARNING not in payload["diagnostics"]["stderr"]
        return
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), rcfile=rcfile)

    details = excinfo.value.details
    assert details["xschem_warning_count"] == len(lines)
    assert [found["line"] for found in details["incomplete_wire_records"]] == lines


def test_real_xschem_drops_a_wire_in_a_subcircuit_schematic(tmp_path, rcfile):
    """xschem warns once though the child is used twice, and the error names
    the child's line."""
    child = _schematic(
        tmp_path,
        "C {devices/iopin.sym} 0 30 0 0 {name=p1 lab=A}\n"
        f"{_THREE_FIELDS}\n{_RESISTORS}",
        "child.sch",
    )
    (tmp_path / "child.sym").write_text(
        "v {xschem version=3.4.7 file_version=1.2}\nG {}\n"
        'K {type=subcircuit\nformat="@name @pinlist @symname"\ntemplate="name=x1"}\n'
        "V {}\nS {}\nE {}\nB 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n",
        encoding="utf-8",
    )
    Path(rcfile).write_text(
        f"set XSCHEM_LIBRARY_PATH {{{tmp_path}}}\n", encoding="utf-8"
    )
    schematic = _schematic(
        tmp_path, "C {child.sym} 0 0 0 0 {name=x1}\nC {child.sym} 100 0 0 0 {name=x2}\n"
    )

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(tmp_path / "block.spice"), rcfile=rcfile)

    assert excinfo.value.details == {
        "incomplete_wire_records": [
            {"schematic": child, "line": 8, "record": _THREE_FIELDS}
        ],
        "incomplete_wire_record_count": 1,
        "xschem_warning_count": 1,
    }

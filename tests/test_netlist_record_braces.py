"""``klt netlist`` fails on a record that has no ``{...}`` and so consumes the
record after it (issue #10575).

xschem 3.4.7 reads a record's ``{...}`` string by skipping to the next ``{``,
line breaks included. A wire written as ``N 0 30 100 30`` therefore takes the
symbol reference of the instance on the next line, and that instance is not
netlisted. The run used to report ``generated``.

The cases here extend ``test_netlist.py``'s stub-xschem contract (see its
module docstring). ``CASES`` is one table for two modules: here the scan must
report each row's records, and ``test_netlist_record_braces_real_xschem.py``
runs each row through real xschem and checks which resistors it loses.
"""

# ruff: noqa: F811  (a fixture imported from a sibling test module)

from __future__ import annotations

import json
from pathlib import Path
from typing import NamedTuple

import pytest

from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_record_braces import (
    _records_without_braces,
    check_no_record_without_braces,
)
from test_netlist import (  # noqa: F401  (argv_log is a fixture)
    _STUB_NONZERO_EXIT,
    _write_stub,
    argv_log,
)

#: Six lines, so a case's first record is on line 7.
HEADER = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
R1 = "C {devices/res.sym} 0 0 0 0 {name=R1 value=1k m=1}"
R2 = "C {devices/res.sym} 100 0 0 0 {name=R2 value=2k m=1}"
#: The issue's wire record, and the same wire with its ``{}``.
BARE = "N 0 30 100 30"
WIRE = "N 0 30 100 30 {}"

#: What xschem 3.4.7 writes for the issue's schematic: R1 is not there.
LOST_DECK = "**.subckt block\nR2 net2 net1 2k m=1\n**.ends\n.end"


class Case(NamedTuple):
    """The text after ``HEADER``, the ``(line, consumed line)`` of each record
    the gate reports, and the resistors xschem does not netlist."""

    text: str
    reported: list[tuple[int, int]]
    lost: set[str]


def _then_resistors(record: str) -> str:
    return f"{record}\n{R1}\n{R2}\n"


#: A record of each kind without its string, in front of R1 and R2.
_BARE_RECORDS = {
    "wire": BARE,
    "line": "L 4 0 0 10 0",
    "box": "B 5 0 0 10 10",
    "arc": "A 4 0 0 5 0 360",
    "polygon": "P 4 2 0 0 10 10",
    "polygon-negative-count": "P 4 -2",
    "text": "T {a} 0 0 0 0 .4 .4",
    "header": "G",
    "exponents": "N 0e0 3.e1 +1E2 0x1e",
}

CASES: dict[str, Case] = {
    **{
        f"bare-{kind}": Case(_then_resistors(record), [(7, 8)], {"R1"})
        for kind, record in _BARE_RECORDS.items()
    },
    "crlf": Case(_then_resistors(BARE).replace("\n", "\r\n"), [(7, 8)], {"R1"}),
    "number-on-its-own-line": Case(_then_resistors(f"{BARE}\n7"), [(7, 8)], {"R1"}),
    "comment-before-the-instance": Case(
        _then_resistors(f"{BARE}\n# the divider"), [(7, 9)], {"R1"}
    ),
    "brace-in-comment": Case(_then_resistors(f"{BARE}\n# bias {{"), [(7, 9)], {"R1"}),
    "brace-in-comment-after-text": Case(
        _then_resistors("T {note} 0 0 0 0 .4 .4\n#{"), [(7, 9)], {"R1"}
    ),
    "two-bare-records": Case(
        f"{BARE}\n{R1}\n{BARE}\n{R2}\n", [(7, 8), (9, 10)], {"R1", "R2"}
    ),
    # The wire that carries the shared node is lost, not a resistor.
    "wire-consumes-wire": Case(f"{BARE}\n{WIRE}\n{R1}\n{R2}\n", [(7, 8)], set()),
    "bare-records-to-the-end": Case(f"{R1}\n{R2}\n{BARE}\n{BARE}\n", [(9, 10)], set()),
    # The comment's string never closes, so xschem reads the last wire with it.
    "unclosed-brace-in-comment": Case(
        f"{R1}\n{R2}\n{BARE}\n# bias {{\n{BARE}\n", [(9, 11)], set()
    ),
    # An unknown record ends at its line, and a string may span lines in it.
    "after-unknown-records": Case(
        f"Z {{a\nb}} c\nZ\n{BARE}\n{R1}\n{R2}\n", [(10, 11)], {"R1"}
    ),
    "after-an-embedded-symbol": Case(
        f"[\nG {{}}\nL 4 0 0 10 0 {{}}\n]\n{BARE}\n{R1}\n{R2}\n", [(11, 12)], {"R1"}
    ),
    # Valid input, or a loss with another cause. The gate reports none.
    "braces": Case(_then_resistors(WIRE), [], set()),
    "brace-in-comment-after-complete-wire": Case(
        _then_resistors(f"{WIRE}\n# bias {{"), [], set()
    ),
    "braces-contained-in-comments": Case(
        _then_resistors(f"{BARE}\n# bias {{\n# end }}"), [], set()
    ),
    "brace-in-comment-before-wire-properties": Case(
        _then_resistors(f"{BARE}\n# bias {{\n{{}}"), [], set()
    ),
    "braces-on-their-own-line": Case(_then_resistors(f"{BARE}\n{{}}"), [], set()),
    "comment-before-the-braces": Case(
        _then_resistors(f"{BARE}\n# a note\n{{}}"), [], set()
    ),
    "coordinates-on-two-lines": Case(_then_resistors("N 0 30\n100 30 {}"), [], set()),
    "polygon-points-on-next-line": Case(
        _then_resistors("P 4 2\n0 0 10 10 {}"), [], set()
    ),
    "text-before-the-braces": Case(_then_resistors(f"{BARE} junk {{}}"), [], set()),
    "escaped-brace": Case(_then_resistors(f"{BARE} {{lab=a\\}}\nb}}"), [], set()),
    "bare-wire-inside-string-after-escaped-close": Case(
        _then_resistors(f"G {{a\\}}\n{BARE}\nL 4 0 0 10 0 {{x\\}}\n}}"), [], set()
    ),
    "bare-wire-inside-embedded-symbol": Case(
        _then_resistors(f"[\n{BARE}\nL 4 0 0 10 0 {{}}\n]"), [], set()
    ),
    "spaces-after-an-instance": Case(f"{WIRE}\n{R1}  \n{R2}\n", [], set()),
    "last-record": Case(f"{R1}\n{R2}\n{BARE}\n\n", [], set()),
    "last-record-before-a-comment": Case(f"{R1}\n{R2}\n{BARE}\n# bias {{\n", [], set()),
    "comment-and-floater-lines": Case(
        _then_resistors("# N 0 0 1 1\nF a label"), [], set()
    ),
    "empty-symbol-reference": Case(
        _then_resistors("C {} 0 0 0 0 {name=X1}"), [], set()
    ),
    "negative-layer": Case(_then_resistors("L -1 0 0 10 0"), [], set()),
    # xschem warns about this wire and discards the next line: issue #10559.
    "three-coordinates": Case(_then_resistors("N 0 0 10"), [], {"R1"}),
    # A string that never closes takes the rest of the file as its text.
    "unclosed-string": Case(f"{R1}\n{BARE} {{lab=a\nT", [], set()),
    "unclosed-string-on-its-own-line": Case(f"{R1}\n{BARE}\n{{lab=a\nT", [], set()),
    "unclosed-unknown-record": Case(f"{R1}\nZ {{a\nT", [], set()),
}


def _schematic(tmp_path: Path, text: str, name: str = "block.sch") -> str:
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return str(path)


def _deck(tmp_path: Path, *sheets: str, name: str = "block.spice") -> str:
    """An export that names ``sheets`` the way xschem names a subcircuit's."""
    lines = "".join(f"** sch_path: {sheet}\n" for sheet in sheets)
    (tmp_path / name).write_text(lines + ".end\n", encoding="utf-8")
    return name


def _failure(schematic: str, tmp_path: Path, *decks: str) -> NetlistError:
    with pytest.raises(NetlistError) as excinfo:
        check_no_record_without_braces(schematic, str(tmp_path), decks)
    assert excinfo.value.code == "record_without_braces"
    return excinfo.value


@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_scan_reports_each_record_that_consumes_later_text(case):
    data = (HEADER + case.text).encode("utf-8")
    lines = [
        (data.count(b"\n", 0, start) + 1, data.count(b"\n", 0, consumed) + 1)
        for start, _, consumed, _ in _records_without_braces(data)
    ]
    assert lines == case.reported


# --------------------------------------------------------------------------- #
# The run: nothing is written, compared or published
# --------------------------------------------------------------------------- #


def _argv(tmp_path: Path, schematic: str, output: Path, *extra: str) -> list[str]:
    binary = _write_stub(tmp_path, _STUB_NONZERO_EXIT)
    argv = ["netlist", schematic, "--block", "-o", str(output), "--format", "json"]
    return [*argv, "--xschem-binary", binary, *extra]


@pytest.fixture
def lost_deck(argv_log, monkeypatch) -> str:
    """The stub writes the deck real xschem wrote for the issue's schematic."""
    monkeypatch.setenv("NETLIST_BODY", LOST_DECK)
    return LOST_DECK


def test_generate_fails_and_names_both_records(tmp_path, lost_deck, capsys):
    schematic = _schematic(tmp_path, HEADER + _then_resistors(BARE))
    output = tmp_path / "block.spice"

    assert main(_argv(tmp_path, schematic, output)) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == "record_without_braces"
    assert error["records_without_braces"] == [
        {
            "schematic": schematic,
            "line": 7,
            "record": BARE,
            "consumed_line": 8,
            "consumed": R1,
        }
    ]
    assert error["record_without_braces_count"] == 1
    assert f"{schematic} line 7: {BARE!r} consumed line 8: {R1!r}" in error["message"]
    assert not output.exists()


def test_check_fails_and_leaves_the_committed_netlist_alone(
    tmp_path, lost_deck, capsys
):
    """The committed file is the deck that lost R1, which used to ``match``."""
    committed = tmp_path / "block.spice"
    good = _schematic(tmp_path, HEADER + _then_resistors(WIRE))
    assert main(_argv(tmp_path, good, committed)) == 0
    before = committed.read_bytes()
    capsys.readouterr()
    bad = _schematic(tmp_path, HEADER + _then_resistors(BARE))

    assert main(_argv(tmp_path, bad, committed, "--check")) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "record_without_braces"
    assert committed.read_bytes() == before


@pytest.mark.parametrize("wire", [BARE, f"{BARE}\n# bias {{"], ids=["bare", "comment"])
def test_output_dir_publishes_nothing(tmp_path, lost_deck, wire):
    schematic = _schematic(tmp_path, HEADER + _then_resistors(wire))
    destination = tmp_path / "split"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(
            schematic,
            output_dir=str(destination),
            xschem_binary=_write_stub(tmp_path, _STUB_NONZERO_EXIT),
        )

    assert excinfo.value.code == "record_without_braces"
    assert not destination.exists() or not list(destination.iterdir())


# --------------------------------------------------------------------------- #
# Which files are read
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("header", [HEADER, ""], ids=["version-record", "headerless"])
def test_a_subcircuit_sheet_in_any_deck_is_read_once(tmp_path, header):
    top = _schematic(tmp_path, HEADER, "top.sch")
    child = _schematic(tmp_path, header + _then_resistors(BARE), "child.sch")
    decks = [
        _deck(tmp_path, top, child),
        _deck(tmp_path, child, name="child.spice"),
    ]

    error = _failure(top, tmp_path, *decks)

    (found,) = error.details["records_without_braces"]
    assert (found["schematic"], found["record"]) == (child, BARE)


@pytest.mark.parametrize(
    ("text", "executable"),
    [("#!/bin/sh\nG\ncat {x}\n", False), ("G\ncat {x}\n", True)],
    ids=["shebang", "executable"],
)
def test_a_generator_program_is_not_read_as_a_schematic(tmp_path, text, executable):
    """xschem names the program in ``** sch_path:``. Its text would be a hit."""
    top = _schematic(tmp_path, HEADER, "top.sch")
    program = Path(_schematic(tmp_path, text, "gen.sh"))
    if executable:
        assert _records_without_braces(text.encode())
        program.chmod(0o755)

    check_no_record_without_braces(top, str(tmp_path), [_deck(tmp_path, str(program))])


def test_an_executable_sheet_with_a_version_record_is_read(tmp_path):
    top = _schematic(tmp_path, HEADER, "top.sch")
    child = _schematic(tmp_path, HEADER + _then_resistors(BARE), "child.sch")
    Path(child).chmod(0o755)

    error = _failure(top, tmp_path, _deck(tmp_path, child))

    assert error.details["record_without_braces_count"] == 1


def test_a_sheet_that_cannot_be_read_here_is_skipped(tmp_path):
    top = _schematic(tmp_path, HEADER, "top.sch")
    deck = _deck(tmp_path, str(tmp_path / "gone.sch"), "/a\0b.sch")

    check_no_record_without_braces(top, str(tmp_path), [deck])


def test_the_error_lists_twenty_records_and_counts_all(tmp_path):
    schematic = _schematic(tmp_path, HEADER + f"{BARE}\n{R1}\n" * 15)
    child = _schematic(tmp_path, HEADER + f"{BARE}\n{R1}\n" * 10, "child.sch")

    error = _failure(schematic, tmp_path, _deck(tmp_path, child))

    listed = error.details["records_without_braces"]
    assert [item["schematic"] for item in listed] == [schematic] * 15 + [child] * 5
    assert error.details["record_without_braces_count"] == 25
    assert str(error).startswith("25 record(s) have no {...} string")
    assert "; ... and 5 more" in str(error)


def test_long_text_is_cut(tmp_path):
    long = R1.replace("value=1k", "value=" + "9" * 400)
    schematic = _schematic(tmp_path, f"{HEADER}{BARE}\n{long}\n")

    (found,) = _failure(schematic, tmp_path).details["records_without_braces"]

    assert found["consumed"] == long[:200]

"""``klt netlist`` fails on a drawing or text record that is short of its
number fields and so takes the next line with it (issue #10586).

xschem 3.4.7 reads a fixed number of numbers after each drawing or text tag,
skipping line breaks to find them. ``L 4 0 0 10`` has three of its four
coordinates, so xschem looks for the fourth on the next line, does not find a
number, and discards the rest of that line -- the instance ``R1``. The run
used to report ``generated``.

The warning cannot decide: ``T {note} 0 0 0 0 0.4 {}`` prints the same one
and keeps ``R1``. So the warning triggers the gate and klt's own reading of
the schematic decides. The stub cases extend ``test_netlist.py``'s
stub-xschem contract (see its module docstring): the stub writes the deck
and the stderr text that real xschem 3.4.7 produced for the same schematic.
The cases for klt's reading alone are in ``test_netlist_short_records_scan.py``.
The live cases, which run real xschem, are in
``test_netlist_short_records_real_xschem.py``. ``CASES`` is one table for
both: what the scan reports has to agree with what xschem discards.

A symbol file is read by the same loader, and its cases are in
``test_netlist_short_records_symbols.py`` (issue #10619).
"""

# ruff: noqa: F811  (fixtures imported from the sibling test modules)

from __future__ import annotations

import json
from pathlib import Path
from typing import NamedTuple

import pytest

from klayout_tools import netlist_short_records as short_records
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_short_records import (
    check_no_short_record,
)
from test_netlist import (  # noqa: F401  (argv_log is a fixture)
    _STUB_PREAMBLE,
    _write_stub,
    argv_log,
)

#: Six lines, so a case's first record is on line 7.
HEADER = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
R1 = "C {devices/res.sym} 0 0 0 0 {name=R1 value=1k m=1}"
R2 = "C {devices/res.sym} 100 0 0 0 {name=R2 value=2k m=1}"
#: The issue's line record, and the issue's control.
LINE = "L 4 0 0 10"
CONTROL = "T {note} 0 0 0 0 0.4 {}"

#: What xschem 3.4.7 printed for the issue's schematic, and the deck it wrote.
LINE_WARNING = "WARNING:  missing fields for LINE object, ignoring"
DROPPED_STDERR = f"{LINE_WARNING}\nSKIPPING |{R1}|"
LOST_DECK = (
    "** sch_path: {schematic}\n**.subckt block\nR2 net1 net2 2k m=1\n**.ends\n.end"
)
#: What it printed and wrote for the control: the same kind of warning, and
#: both resistors.
TEXT_WARNING = "WARNING:  missing fields for TEXT object, ignoring"
CONTROL_STDERR = f"{TEXT_WARNING}\nSKIPPING |{{}}|"
CONTROL_CARDS = "R1 net1 net2 1k m=1\nR2 net3 net4 2k m=1"


class Case(NamedTuple):
    """The text after ``HEADER``, the ``(line, discarded line)`` of each record
    the gate reports, and the resistors xschem does not netlist."""

    text: str
    reported: list[tuple[int, int]]
    lost: set[str]


def _then_resistors(record: str) -> str:
    return f"{record}\n{R1}\n{R2}\n"


#: Each of the issue's five records, in front of R1 and R2.
_ISSUE_RECORDS = {
    "line": LINE,
    "box": "B 5 0 0 10",
    "arc": "A 4 0 0 5 0",
    "polygon": "P 4 2 0 0 10",
    "polygon-points": "P 4 3 0 0 10",
    "text": "T {note} 0 0 0 0 0.4",
}

#: A property with a ``]`` that starts a line. It does not end a definition
#: that xschem reads record by record.
BRACKET_TEXT = (
    'T {note} 0 0 0 0 0.4 0.4 {descr="Example array [\n  1\n]\nGeneral notes"}\n'
)


def _embedded(last: str = "", name: str = "R0") -> str:
    """A resistor whose symbol is embedded in the sheet, with ``last`` as the
    final record of the definition: 12 lines, plus those of ``last``."""
    return (
        f"C {{embed.sym}} 200 0 0 0 {{name={name} value=3k m=1 embed=true}}\n[\n"
        "v {xschem version=3.4.7 file_version=1.2}\n"
        'K {type=resistor format="@name @pinlist @value"'
        ' template="name=R0 value=3k"}\n'
        "B 5 -2.5 -32.5 2.5 -27.5 {name=P dir=inout}\n"
        "B 5 -2.5 27.5 2.5 32.5 {name=M dir=inout}\n"
        f"{last}]\n"
    )


#: One short record of each kind ``load_sym_def()`` reads. As the last record
#: of an embedded definition, it takes the ``]`` with it.
_EMBEDDED_RECORDS = {
    **_ISSUE_RECORDS,
    "wire": "N 0 0 10",
    "instance": "C {devices/res.sym} 0 0",
    "no-layer": "L",
}


CASES: dict[str, Case] = {
    **{
        f"short-{kind}": Case(_then_resistors(record), [(7, 8)], {"R1"})
        for kind, record in _ISSUE_RECORDS.items()
    },
    # A record with no layer number at all reports the layer instead, and
    # loses the instance the same way.
    **{
        f"no-{missing}": Case(_then_resistors(record), [(7, 8)], {"R1"})
        for missing, record in {
            "layer-line": "L",
            "layer-box": "B",
            "layer-arc": "A",
            "layer-polygon": "P",
            "point-count": "P 4",
        }.items()
    },
    "crlf": Case(_then_resistors(LINE).replace("\n", "\r\n"), [(7, 8)], {"R1"}),
    "blank-lines-before-the-instance": Case(
        f"{LINE}\n\n\n{R1}\n{R2}\n", [(7, 10)], {"R1"}
    ),
    "layer-on-the-next-line": Case(f"L\n4 0 0 10\n{R1}\n{R2}\n", [(7, 9)], {"R1"}),
    "second-instance-lost": Case(f"{R1} trailing\n{LINE}\n{R2}\n", [(8, 9)], {"R2"}),
    "after-a-comment-and-a-floater": Case(
        f"# a note\nF a label\n{LINE}\n{R1}\n{R2}\n", [(9, 10)], {"R1"}
    ),
    "brace-in-comment": Case(_then_resistors("# label {\n" + LINE), [(8, 9)], {"R1"}),
    "brace-in-floater": Case(_then_resistors("F label {\n" + LINE), [(8, 9)], {"R1"}),
    "hex-fraction": Case(_then_resistors("L 4 0 0 0x1.ap0"), [(7, 8)], {"R1"}),
    "after-negative-layer": Case(_then_resistors("L -1\nB 5 0 0 10"), [(8, 9)], {"R1"}),
    # load_polygon reads the point count before checking even a negative layer.
    "polygon-missing-count-on-negative-layer": Case(
        _then_resistors("P -1"), [(7, 8)], {"R1"}
    ),
    "after-an-unknown-record": Case(
        f"Z {{a\nb}} c\n{LINE}\n{R1}\n{R2}\n", [(9, 10)], {"R1"}
    ),
    "after-an-escaped-brace": Case(
        f"T {{a\\}} b}} 0 0 0 0 0.4 0.4 {{}}\n{LINE}\n{R1}\n{R2}\n", [(8, 9)], {"R1"}
    ),
    "after-an-embedded-symbol": Case(
        f"[\nG {{}}\nL 4 0 0 10 0 {{}}\n]\n{LINE}\n{R1}\n{R2}\n", [(11, 12)], {"R1"}
    ),
    # The definition is read record by record, so the string is read whole.
    "bracket-in-an-embedded-string": Case(
        _embedded(BRACKET_TEXT) + _then_resistors(LINE), [(18, 19)], {"R1"}
    ),
    # The discarded ``]`` leaves xschem in the definition: both are lost.
    **{
        f"embedded-short-{kind}": Case(
            _embedded(f"{record}\n") + f"{R1}\n{R2}\n", [(13, 14)], {"R1", "R2"}
        )
        for kind, record in _EMBEDDED_RECORDS.items()
    },
    "embedded-polygon-with-its-braces": Case(
        _embedded("P 4 2 0 0 10\n{}\n") + f"{R1}\n{R2}\n", [], set()
    ),
    "embedded-short-on-its-own-line": Case(
        _embedded(f"{CONTROL}\n") + f"{R1}\n{R2}\n", [], set()
    ),
    # A loaded symbol's definition is skipped by lines, records and all.
    "embedded-again-is-not-read": Case(
        _embedded() + _embedded(f"{LINE}\n", "R9") + f"{R1}\n{R2}\n", [], set()
    ),
    "after-a-wire": Case(f"N 0 0 10 0 {{}}\n{LINE}\n{R1}\n{R2}\n", [(8, 9)], {"R1"}),
    # glibc keeps the start of ``inf``/``nan`` it read for the missing number,
    # with the first character that did not continue the word: after ``N`` and
    # the line break, xschem discards the next line already.
    "inf-start-on-the-record's-line": Case(f"{LINE} N\n{R1}\n{R2}\n", [(7, 8)], {"R1"}),
    "nan-start-line": Case(f"{LINE}\ni\n{R1}\n{R2}\n", [(7, 9)], {"R1"}),
    "nan-start-and-a-letter": Case(f"{LINE}\nin\n{R1}\n{R2}\n", [(7, 9)], {"R1"}),
    # A sign in front of the word changes nothing: the line break still goes.
    "sign-and-nan-start": Case(_then_resistors(f"{LINE} +N"), [(7, 8)], {"R1"}),
    "sign-and-inf-start": Case(_then_resistors(f"{LINE} -in"), [(7, 8)], {"R1"}),
    "infinity-cut-short": Case(_then_resistors(f"{LINE} infi"), [(7, 8)], {"R1"}),
    # ``0x.`` converts whole, so the fourth number is sought on the next line.
    "hex-prefix-and-dot": Case(_then_resistors("L 4 0 0 0x."), [(7, 8)], {"R1"}),
    # glibc takes ``nan`` and leaves ``(0)`` for the next field to fail on.
    "nan-with-parentheses": Case(_then_resistors("L 4 0 0 nan(0)"), [], set()),
    "discards-a-wire": Case(f"{LINE}\nN 0 0 10 0 {{}}\n{R1}\n{R2}\n", [(7, 8)], set()),
    "letter-on-its-own-line": Case(f"{LINE}\nx\n{R1}\n{R2}\n", [(7, 8)], set()),
    "two-reported": Case(
        f"{LINE}\n{R1}\nT {{note}} 0 0 0 0 0.4\n{R2}\n", [(7, 8), (9, 10)], {"R1", "R2"}
    ),
    # The first record discards the second, so xschem warns once.
    "two-short-records": Case(f"{LINE}\nB 5 0 0 10\n{R1}\n{R2}\n", [(7, 8)], set()),
    # A line break is crossed, but what is discarded is no instance.
    "text-discards-a-lone-string": Case(
        f"T {{note}} 0 0 0 0 0.4\n{{}}\n{R1}\n{R2}\n", [(7, 8)], set()
    ),
    "layer-word-on-the-next-line": Case(f"L\nfoo\n{R1}\n{R2}\n", [(7, 8)], set()),
    # Nothing of another record is discarded. The gate reports none.
    "control": Case(_then_resistors(CONTROL), [], set()),
    "junk-on-the-record's-line": Case(_then_resistors(f"{LINE} junk"), [], set()),
    "layer-word-on-its-line": Case(_then_resistors("L x"), [], set()),
    "rotation-not-an-integer": Case(
        _then_resistors("T {note} 0 0 0.5 0 1 1 {}"), [], set()
    ),
    "comment-line-landing": Case(_then_resistors(f"{LINE}\n# a note"), [], set()),
    "indented-comment-line-landing": Case(
        _then_resistors(f"{LINE}\n   # a note"), [], set()
    ),
    "last-record": Case(f"{R1}\n{R2}\n{LINE}\n\n", [], set()),
    # A sign or a dot is kept and the next character put back: at a line
    # break, there is nothing to discard. A word that does not continue
    # ``inf`` or ``nan`` is read up to its mismatch.
    "sign-ending-a-line": Case(f"{LINE}\n-\n{R1}\n{R2}\n", [], set()),
    "dot-ending-a-line": Case(f"{LINE}\n.\n{R1}\n{R2}\n", [], set()),
    "nan-prefix-mismatch": Case(f"{LINE}\ninx\n{R1}\n{R2}\n", [], set()),
    "double-n": Case(f"{LINE}\nNN\n{R1}\n{R2}\n", [], set()),
    "fields-on-two-lines": Case(_then_resistors("L 4 0\n0 10 20 {}"), [], set()),
    "braces-on-their-own-line": Case(_then_resistors("L 4 0 0 10 20\n{}"), [], set()),
    "text-fields-on-two-lines": Case(
        _then_resistors("T {note} 0 0 0 0\n0.4 0.4 {}"), [], set()
    ),
    "complete-box": Case(_then_resistors("B 5 0 0 10 10 {}"), [], set()),
    "complete-arc": Case(_then_resistors("A 4 0 0 5 0 0 360 {}"), [], set()),
    "complete-polygon": Case(_then_resistors("P 4 2 0 0 10 10 {}"), [], set()),
    "numbers-the-c-library-converts": Case(
        _then_resistors("L 4 0 0 1e+ 0x1p3 {}"), [], set()
    ),
    "number-then-junk-on-its-line": Case(
        _then_resistors("L 4 0 0 5,5 0 {}"), [], set()
    ),
    # Another loss, with a cause that is not a missing number: a record with
    # all its numbers and no braces takes the next record's (issue #10575).
    "complete-without-braces": Case(_then_resistors("L 4 0 0 10 20"), [], {"R1"}),
    # A wire or an instance with missing fields is followed, not reported.
    "short-wire": Case(_then_resistors("N 0 30 100"), [], {"R1"}),
    # A string that never closes takes the rest of the file as its text.
    "unclosed-string": Case(f"{R1}\n{R2}\nL 4 0 0 10 20 {{a\nT\n", [], set()),
    "short-instance": Case(
        _then_resistors("C {devices/res.sym} 0 0 {name=X1}"), [], set()
    ),
    "empty-symbol-reference": Case(
        _then_resistors("C {} 0 0 0 0 {name=X1}"), [], set()
    ),
}

#: ``CASES`` rows that klt itself reads differently under another C library.
GLIBC_READING = {"infinity-cut-short", "hex-prefix-and-dot", "nan-with-parentheses"}


def _schematic(tmp_path: Path, text: str, name: str = "block.sch") -> str:
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return str(path)


#: Prints ``$STUB_STDERR`` as xschem prints its warning, then netlists.
_STUB_WITH_STDERR = (
    _STUB_PREAMBLE
    + r"""
printf '%s\n' "$STUB_STDERR" >&2
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
exit 1
"""
)


def _argv(tmp_path: Path, schematic: str, output: Path, *extra: str) -> list[str]:
    binary = _write_stub(tmp_path, _STUB_WITH_STDERR)
    argv = ["netlist", schematic, "--backend", "local", "--block"]
    return [
        *argv,
        "-o",
        str(output),
        "--format",
        "json",
        "--xschem-binary",
        binary,
        *extra,
    ]


def _error(capsys) -> dict:
    captured = capsys.readouterr()
    assert captured.out == ""
    return json.loads(captured.err)["error"]


def _failure(
    schematic: str, tmp_path: Path, *decks: str, stderr: str = DROPPED_STDERR
) -> NetlistError:
    """The gate's error for ``schematic``, with xschem's ``stderr``."""
    with pytest.raises(NetlistError) as excinfo:
        check_no_short_record(stderr, schematic, str(tmp_path), decks)
    assert excinfo.value.code == "short_drawing_record"
    return excinfo.value


@pytest.fixture
def lost_deck(tmp_path, argv_log, monkeypatch) -> Path:
    """The issue's schematic, and a stub that answers as xschem 3.4.7 did."""
    schematic = Path(_schematic(tmp_path, HEADER + _then_resistors(LINE)))
    monkeypatch.setenv("NETLIST_BODY", LOST_DECK.format(schematic=schematic))
    monkeypatch.setenv("STUB_STDERR", DROPPED_STDERR)
    return schematic


# --------------------------------------------------------------------------- #
# The scan
# --------------------------------------------------------------------------- #


def test_long_text_is_cut(tmp_path):
    long = R1.replace("value=1k", "value=" + "9" * 400)
    schematic = _schematic(tmp_path, HEADER + f"{LINE}\n{long}\n")

    error = _failure(schematic, tmp_path)

    (found,) = error.details["short_drawing_records"]
    assert found["discarded"] == long[:200]


# --------------------------------------------------------------------------- #
# The run: nothing is written, compared or published
# --------------------------------------------------------------------------- #


def test_generate_fails_names_the_record_and_writes_nothing(
    tmp_path, lost_deck, capsys
):
    output = tmp_path / "block.spice"

    assert main(_argv(tmp_path, str(lost_deck), output)) == 1

    error = _error(capsys)
    assert error["code"] == "short_drawing_record"
    assert error["short_drawing_records"] == [
        {
            "schematic": str(lost_deck),
            "line": 7,
            "record": LINE,
            "discarded_line": 8,
            "discarded": R1,
        }
    ]
    assert error["short_drawing_record_count"] == 1
    assert error["xschem_warning_count"] == 1
    assert f"{lost_deck} line 7: {LINE!r} discarded line 8: {R1!r}" in error["message"]
    assert not output.exists()


def test_check_reports_the_error_and_leaves_the_deck_as_it_was(
    tmp_path, lost_deck, capsys
):
    """The committed file is the deck that lacks R1, which used to ``match``."""
    output = tmp_path / "block.spice"
    incomplete = LOST_DECK.format(schematic=str(lost_deck)).encode()
    output.write_bytes(incomplete)

    assert main(_argv(tmp_path, str(lost_deck), output, "--check")) == 1

    assert _error(capsys)["code"] == "short_drawing_record"
    assert output.read_bytes() == incomplete


def test_output_dir_publishes_nothing(tmp_path, lost_deck):
    destination = tmp_path / "split"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(
            str(lost_deck),
            output_dir=str(destination),
            xschem_binary=_write_stub(tmp_path, _STUB_WITH_STDERR),
        )

    assert excinfo.value.code == "short_drawing_record"
    assert not destination.exists() or not list(destination.iterdir())


def test_the_control_prints_the_same_warning_and_still_generates(
    tmp_path, argv_log, monkeypatch, capsys
):
    """The issue's regression control: the warning alone is no verdict."""
    schematic = _schematic(tmp_path, HEADER + _then_resistors(CONTROL))
    monkeypatch.setenv("NETLIST_BODY", CONTROL_CARDS)
    monkeypatch.setenv("STUB_STDERR", CONTROL_STDERR)
    output = tmp_path / "block.spice"

    assert main(_argv(tmp_path, schematic, output)) == 0

    assert json.loads(capsys.readouterr().out)["status"] == "generated"
    assert CONTROL_CARDS in output.read_text(encoding="utf-8")


def test_no_warning_means_nothing_is_read(tmp_path, argv_log, monkeypatch):
    """xschem's warning says a record was dropped. Without it, a record the
    scan would name does not fail the run, and the scan is not even run."""
    schematic = _schematic(tmp_path, HEADER + _then_resistors(LINE))
    # xschem echoes what is left on a record's line; that echo is no warning.
    monkeypatch.setenv("STUB_STDERR", f"SKIPPING |{R1}|")
    monkeypatch.setenv("NETLIST_BODY", "**.subckt block\n**.ends\n.end")
    monkeypatch.setattr(
        short_records, "_short_records", lambda *args: pytest.fail("scan ran")
    )
    output = tmp_path / "block.spice"

    payload = run_netlist(
        schematic, str(output), xschem_binary=_write_stub(tmp_path, _STUB_WITH_STDERR)
    )

    assert payload["status"] == "generated"


def test_a_report_about_another_object_does_not_trigger_the_scan(tmp_path):
    """The scan would name the record, but xschem said it dropped something
    else: a symbol's drawing, a wire or an instance."""
    schematic = _schematic(tmp_path, HEADER + _then_resistors(LINE))
    others = (
        "sym_vs_sch_pins(): WARNING:  missing fields for LINE/BOX object, ignoring",
        "WARNING:  missing fields for WIRE object, ignoring",
        "WARNING: missing fields for INSTANCE object, ignoring.",
        "WARNING: wrong layer number for POLYGON object, ignoring.",
    )

    for warning in others:
        check_no_short_record(warning, schematic, str(tmp_path), [])


#: A record whose numbers ran out past a line break, and the one line xschem
#: printed for it (measured on 3.4.7): a missing layer reports the layer.
_REPORTED = {
    "L 4 0 0 10": LINE_WARNING,
    "B 5 0 0 10": "WARNING:  missing fields for xRECT object, ignoring",
    "A 4 0 0 5 0": "WARNING:  missing fields for ARC object, ignoring",
    "P 4 2 0 0 10": "WARNING: missing fields for POLYGON points, ignoring.",
    "P": "WARNING: missing fields for POLYGON object, ignoring.",
    "P 4": "WARNING: missing fields for POLYGON object, ignoring.",
    "T {note} 0 0 0 0 0.4": TEXT_WARNING,
    "L": "WARNING: Wrong or missing layer number for LINE object, ignoring",
    "B": "WARNING: wrong or missing layer number for xRECT object, ignoring.",
    "A": "WARNING: wrong or missing layer number for ARC object, ignoring.",
}


@pytest.mark.parametrize(("record", "report"), _REPORTED.items())
def test_the_report_a_record_s_failure_prints_names_it(tmp_path, record, report):
    """xschem ends a report with a newline but does not start one: text an rc
    file left on stderr without a newline is in front of it."""
    schematic = _schematic(tmp_path, HEADER + _then_resistors(record))

    error = _failure(schematic, tmp_path, stderr=f"loading rc{report}\r\n")

    assert error.details["xschem_warning_count"] == 1
    (found,) = error.details["short_drawing_records"]
    assert (found["line"], found["record"], found["discarded"]) == (7, record, R1)


def test_a_report_is_attributed_to_the_failure_that_prints_it(tmp_path):
    """A line whose layer xschem rejects prints a layer report and stops
    xschem at the layer. The numbers klt reads past it are not reported."""
    rejected = _schematic(tmp_path, HEADER + _then_resistors("L 9999 0 0"))
    layer_report = _REPORTED["L"]

    check_no_short_record(layer_report, rejected, str(tmp_path), [])
    # The other way round: a coordinate report does not name a missing layer.
    check_no_short_record(
        LINE_WARNING,
        _schematic(tmp_path, HEADER + _then_resistors("L")),
        str(tmp_path),
        [],
    )

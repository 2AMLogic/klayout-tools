"""``klt netlist`` fails on an instance record xschem drops for missing
placement fields (issue #10552).

xschem 3.4.7 reads four placement fields after an instance's symbol
reference. A record with fewer, such as ``C {devices/code_shown.sym} 0 0
{name=CODE ...}``, is dropped with ``WARNING: missing fields for INSTANCE
object, ignoring.`` on stderr. The export then has no trace of the instance,
and the run used to report ``generated``.

The cases here extend ``test_netlist.py``'s stub-xschem contract (see its
module docstring): the stub writes the deck and the stderr text that real
xschem 3.4.7 produced for the same schematic. The live cases, which run real
xschem, are in ``test_netlist_dropped_instances_real_xschem.py``. ``_RECORDS``
is one table for both: the scan that names a dropped record must pick the
records xschem itself drops. Which files that scan reads, and what the error
says about a generator, is in ``test_netlist_dropped_instances_sources.py``.

Split from ``test_netlist.py``, which is at its file-size ceiling.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import netlist as netlist_module
from klayout_tools import netlist_schematic_records as schematic_records
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_dropped_instances import (
    _incomplete_instance_records,
    check_no_dropped_instance,
)
from klayout_tools.netlist_schematic_records import _double_re, records
from test_netlist import (  # noqa: F401  (argv_log is a fixture)
    _STUB_NONZERO_EXIT,
    _STUB_PREAMBLE,
    _write_stub,
    argv_log,
)

_HEADER = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
_SYM = "C {devices/code_shown.sym}"
_ATTRS = '{name=CODE only_toplevel=false value=".param gain=7"}'
#: The issue's instance record: line 7 of ``_HEADER + _TWO_FIELDS``.
_TWO_FIELDS = f"{_SYM} 0 0 {_ATTRS}"
#: The issue's control: the same record with all four placement fields.
_FOUR_FIELDS = f"{_SYM} 0 0 0 0 {_ATTRS}"
_KEPT = f'{_SYM} 0 0 0 0 {{name=KEPT only_toplevel=false value=".param kept=3"}}'

_WARNING = "WARNING: missing fields for INSTANCE object, ignoring."
#: What xschem 3.4.7 printed for the issue's schematic.
_DROPPED_STDERR = f"{_WARNING}\nSKIPPING |{_ATTRS}|"
#: What xschem 3.4.7 writes for a top sheet whose only instance it dropped.
_DROPPED_DECK = "**.subckt block\n**.ends\n.end"
#: What it writes for the control.
_CONTROL_DECK = (
    "**.subckt block\n**** begin user architecture code\n\n.param gain=7\n\n"
    "**** end user architecture code\n**.ends\n.end"
)

#: Prints ``$STUB_STDERR`` the way xschem prints its warning, then netlists.
_STUB_WITH_STDERR = (
    _STUB_PREAMBLE
    + r"""
printf '%s\n' "$STUB_STDERR" >&2
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
exit 1
"""
)

#: The same, with a second deck that names a child schematic as xschem does
#: above a subcircuit it expands.
_STUB_SPLIT = (
    _STUB_PREAMBLE
    + r"""
printf '%s\n' "$STUB_STDERR" >&2
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
printf '** sch_path: %s\n.subckt child A\n.ends\n' "$CHILD_SCH" > "$out_dir/child.spice"
exit 1
"""
)

#: Records after ``_HEADER`` (so the first is on line 7), and the lines of
#: the ones xschem 3.4.7 dropped. Each row was run through real xschem; the
#: live case below runs them again.
_RECORDS = {
    "two-fields": (_TWO_FIELDS + "\n", [7]),
    "no-fields": (f"{_SYM} {_ATTRS}\n", [7]),
    "three-fields": (f"{_SYM} 0 0 0 {_ATTRS}\n", [7]),
    "letter-for-x": (f"{_SYM} a 0 0 0 {_ATTRS}\n", [7]),
    "fractional-rotation": (f"{_SYM} 0 0 0.5 0 {_ATTRS}\n", [7]),
    "rotation-and-flip-run-together": (f"{_SYM} 0 0 00 {_ATTRS}\n", [7]),
    "no-attributes": (f"{_SYM} 0 0\n", [7]),
    "no-final-newline": (f"{_SYM} 0 0", [7]),
    "crlf": (f"{_TWO_FIELDS}\r\n", [7]),
    "no-spaces": (f"C{{devices/code_shown.sym}}0 0 {_ATTRS}\n", [7]),
    "indented": (f"   {_TWO_FIELDS}\n", [7]),
    "reference-on-the-next-line": (
        f"C\n{{devices/code_shown.sym}} 0 0 {_ATTRS}\n",
        [7],
    ),
    "attributes-over-three-lines": (
        f'{_SYM} 0 0 {{name=CODE only_toplevel=false value="\n.param gain=7\n'
        f'.param b=2"}}\n{_KEPT}\n',
        [7],
    ),
    "escaped-braces-in-the-attributes": (
        f'{_SYM} 0 0 {{name=CODE only_toplevel=false value=".param g=7 \\}} \\{{ "}}\n'
        f"{_KEPT}\n",
        [7],
    ),
    "two-dropped-one-kept": (
        f"{_TWO_FIELDS}\n"
        f'{_SYM} 10 {{name=CODE2 only_toplevel=false value=".param k=2"}}\n'
        f"{_KEPT}\n",
        [7, 8],
    ),
    "title-block": (
        f"C {{devices/title.sym}} 0 0 {{name=l1 author=x}}\n{_FOUR_FIELDS}\n",
        [7],
    ),
    "spice-ignore": (
        f"{_SYM} 0 0 {{name=CODE only_toplevel=false spice_ignore=true "
        'value=".param gain=7"}\n',
        [7],
    ),
    "dropped-then-an-unclosed-reference": (
        f"{_TWO_FIELDS}\nC {{devices/code_shown.sym 0 0\n",
        [7],
    ),
    "comment-with-brace": (f"# bias {{\n{_TWO_FIELDS}\n", [8]),
    "floater-with-brace": (f"F {{\n{_TWO_FIELDS}\n", [8]),
    "brace-after-wire": (f"N 0 0 10 0 {{}} {{\n{_TWO_FIELDS}\n", [8]),
    "brace-after-text": (f"T {{a\nb}} 0 0 0 0 .4 .4 {{}} {{\n{_TWO_FIELDS}\n", [9]),
    "brace-after-instance": (f"{_FOUR_FIELDS} {{\n{_TWO_FIELDS}\n", [8]),
    "echoed-warning": (f"{_FOUR_FIELDS} {_WARNING}\n", []),
    "empty-reference-then-incomplete": (f"C {{}} 0 0 {{}}\n{_TWO_FIELDS}\n", [8]),
    "bare-tag-after-missing-fields": (
        f"{_SYM} 0 0\nC\n{_TWO_FIELDS}\n{_KEPT}\n",
        [7, 9],
    ),
    "attributes-on-next-line": (f"{_SYM} 0 0 0 0\nC {{props}}\n{_TWO_FIELDS}\n", [9]),
    "four-fields": (_FOUR_FIELDS + "\n", []),
    "fields-on-the-next-line": (f"{_SYM} 0 0\n0 0 {_ATTRS}\n", []),
    "tabs": (f"{_SYM}\t0\t0\t0\t0\t{_ATTRS}\n", []),
    "exponents-and-signs": (f"{_SYM} 1e1 -2.5E+1 +1 -0 {_ATTRS}\n", []),
    "x-with-two-points": (f"{_SYM} 1.5.5 0 0 {_ATTRS}\n", []),
    "hexadecimal-x": (f"{_SYM} 0x10 0 0 0 {_ATTRS}\n", []),
    "inf-and-nan": (f"{_SYM} inf nan 0 0 {_ATTRS}\n", []),
    "escaped-character-in-the-reference": (
        f"C {{devices/code\\_shown.sym}} 0 0 0 0 {_ATTRS}\n",
        [],
    ),
    "record-like-line-inside-a-text": (
        f"{_FOUR_FIELDS}\n"
        "T {line one\nC \\{devices/code_shown.sym\\} 0 0 \\{name=X\\}\nline three} "
        "0 0 0 0 0.4 0.4 {}\n",
        [],
    ),
    # The line is inside the text's second string, its properties.
    "record-like-line-inside-a-text's-properties": (
        f"{_FOUR_FIELDS}\n"
        "T {label} 0 0 0 0 0.4 0.4 {layer=4\n"
        "C {devices/code_shown.sym\\} 0 0 \\{name=X\\}\n}\n",
        [],
    ),
    "wire-with-three-fields": (f"{_FOUR_FIELDS}\nN 0 0 10 {{lab=A}}\n", []),
    "tag-with-no-reference": (f"{_FOUR_FIELDS}\nC 0 0 0 0\n", []),
    "unclosed-reference": (f"{_FOUR_FIELDS}\nC {{devices/code_shown.sym 0 0\n", []),
    "unclosed-attributes": (
        f'{_SYM} 0 0 0 0 {{name=CODE only_toplevel=false value=".param gain=7"\n',
        [],
    ),
    # The record is shown through an attribute string that never closes.
    "unclosed-attributes-after-missing-fields": (f"{_SYM} 0 0 {{name=CODE\n", [7]),
}


def _schematic(tmp_path: Path, text: str, name: str = "block.sch") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8", newline="")
    return str(path)


@pytest.fixture
def dropped(tmp_path, argv_log, monkeypatch) -> tuple[str, str]:
    """The issue's schematic, and a stub that answers as xschem 3.4.7 did."""
    schematic = _schematic(tmp_path, _HEADER + _TWO_FIELDS + "\n")
    monkeypatch.setenv("NETLIST_BODY", f"** sch_path: {schematic}\n{_DROPPED_DECK}")
    monkeypatch.setenv("STUB_STDERR", _DROPPED_STDERR)
    return schematic, _write_stub(tmp_path, _STUB_WITH_STDERR)


def _netlist_argv(schematic: str, output: Path, *extra: str) -> list[str]:
    return [
        "netlist",
        schematic,
        "--backend",
        "local",
        "--block",
        "-o",
        str(output),
        "--format",
        "json",
        *extra,
    ]


def _error(capsys) -> dict:
    return json.loads(capsys.readouterr().err)["error"]


# --------------------------------------------------------------------------- #
# The gate, against the stub xschem
# --------------------------------------------------------------------------- #


def test_dropped_instance_exits_nonzero_and_writes_nothing(tmp_path, dropped, capsys):
    """The first acceptance criterion: a nonzero exit, the record named in
    the JSON error, and no file at a new output path."""
    schematic, binary = dropped
    output = tmp_path / "block.spice"

    code = main(_netlist_argv(schematic, output, "--xschem-binary", binary))

    assert code == 1
    error = _error(capsys)
    assert error["code"] == "incomplete_instance_record"
    # One entry, though the deck's ``** sch_path:`` names the top sheet too.
    assert error["incomplete_instance_records"] == [
        {"schematic": schematic, "line": 7, "record": _TWO_FIELDS}
    ]
    assert error["incomplete_instance_record_count"] == 1
    assert error["xschem_warning_count"] == 1
    assert f"{schematic} line 7" in error["message"]
    assert "nothing was written" in error["message"]
    assert not output.exists()


def test_check_reports_the_error_and_preserves_the_incomplete_deck(
    tmp_path, dropped, monkeypatch, capsys
):
    """The second acceptance criterion. The incomplete deck is the one the
    run wrote before the gate existed, which ``--check`` then called a match."""
    schematic, binary = dropped
    output = tmp_path / "block.spice"
    with monkeypatch.context() as before:
        before.setattr(netlist_module, "check_no_dropped_instance", lambda *_: None)
        run_netlist(schematic, str(output), block=True, xschem_binary=binary)
        matched = run_netlist(
            schematic, str(output), block=True, check=True, xschem_binary=binary
        )
    assert matched["status"] == "match"
    incomplete = output.read_bytes()
    assert b".param gain=7" not in incomplete

    code = main(_netlist_argv(schematic, output, "--check", "--xschem-binary", binary))

    assert code == 1
    assert _error(capsys)["code"] == "incomplete_instance_record"
    assert output.read_bytes() == incomplete


def test_complete_record_still_generates(tmp_path, argv_log, monkeypatch):
    """The third acceptance criterion, against the stub: the control's
    stderr has no warning, so its deck is written as before."""
    monkeypatch.setenv("NETLIST_BODY", _CONTROL_DECK)
    schematic = _schematic(tmp_path, _HEADER + _FOUR_FIELDS + "\n")
    output = tmp_path / "block.spice"

    payload = run_netlist(
        schematic,
        str(output),
        block=True,
        xschem_binary=_write_stub(tmp_path, _STUB_NONZERO_EXIT),
    )

    assert payload["status"] == "generated"
    assert ".param gain=7" in output.read_text(encoding="utf-8").splitlines()


def test_the_warning_decides_not_the_scan(tmp_path, dropped, monkeypatch):
    """A record the scan would name does not fail a run xschem did not warn
    about: only xschem knows what it dropped."""
    schematic, binary = dropped
    monkeypatch.setenv("STUB_STDERR", "SKIPPING |  |")

    payload = run_netlist(
        schematic, str(tmp_path / "block.spice"), xschem_binary=binary
    )

    assert payload["status"] == "generated"


@pytest.mark.parametrize("in_front", ["loading my rc", "generating..."])
def test_text_in_front_of_the_warning_does_not_hide_it(
    tmp_path, dropped, monkeypatch, in_front
):
    """xschem does not start a line for its warning. An rc file or a
    generator that leaves text on stderr with no newline puts that text in
    front of it, and the device is as absent as when the warning stands alone.
    Both are measured with real xschem 3.4.7 in the live module."""
    schematic, binary = dropped
    monkeypatch.setenv("STUB_STDERR", in_front + _DROPPED_STDERR)
    output = tmp_path / "block.spice"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), block=True, xschem_binary=binary)

    assert excinfo.value.code == "incomplete_instance_record"
    assert excinfo.value.details == {
        "incomplete_instance_records": [
            {"schematic": schematic, "line": 7, "record": _TWO_FIELDS}
        ],
        "incomplete_instance_record_count": 1,
        "xschem_warning_count": 1,
    }
    assert not output.exists()


def test_each_warning_is_counted_once_wherever_its_line_starts(tmp_path):
    stderr = "\n".join(
        [
            _WARNING,
            "loading my rc" + _WARNING,
            _WARNING + "\r",
            # xschem's echo of a record's leftover text is not a warning.
            f"SKIPPING | {_WARNING}|",
            # The last line, with no newline after it.
            "generating..." + _WARNING,
        ]
    )

    with pytest.raises(NetlistError) as excinfo:
        check_no_dropped_instance(stderr, str(tmp_path / "absent.sch"), "", [])

    assert excinfo.value.details["xschem_warning_count"] == 4


def test_a_warning_fails_the_run_when_no_record_is_located(tmp_path, dropped):
    """The warning alone fails the run. Here the schematic changed under the
    stub, so the scan finds nothing and the error says where it looked."""
    schematic, binary = dropped
    Path(schematic).write_text(_HEADER + _FOUR_FIELDS + "\n", encoding="utf-8")
    output = tmp_path / "block.spice"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), xschem_binary=binary)

    assert excinfo.value.code == "incomplete_instance_record"
    assert excinfo.value.details == {
        "incomplete_instance_records": [],
        "incomplete_instance_record_count": 0,
        "xschem_warning_count": 1,
    }
    assert f"klt found no such record in {schematic}." in str(excinfo.value)
    assert not output.exists()


def test_a_record_in_a_subcircuit_schematic_is_named_and_nothing_is_published(
    tmp_path, argv_log, monkeypatch
):
    """xschem prints the same warning when it loads a subcircuit's schematic.
    The record is found through the ``** sch_path:`` comment of the deck
    xschem wrote for it, and a split export publishes no file."""
    schematic = _schematic(tmp_path, _HEADER + "C {child.sym} 0 0 0 0 {name=x1}\n")
    child = _schematic(
        tmp_path, _HEADER + _KEPT + "\n" + _TWO_FIELDS + "\n", "child.sch"
    )
    monkeypatch.setenv("NETLIST_BODY", f"** sch_path: {schematic}\nx1 net1 child")
    monkeypatch.setenv("STUB_STDERR", _DROPPED_STDERR)
    monkeypatch.setenv("CHILD_SCH", child)
    out_dir = tmp_path / "out"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(
            schematic,
            output_dir=str(out_dir),
            xschem_binary=_write_stub(tmp_path, _STUB_SPLIT),
        )

    assert excinfo.value.details["incomplete_instance_records"] == [
        {"schematic": child, "line": 8, "record": _TWO_FIELDS}
    ]
    assert not out_dir.exists() or not list(out_dir.iterdir())


def test_more_than_twenty_records_are_counted_not_listed(
    tmp_path, dropped, monkeypatch
):
    schematic, binary = dropped
    Path(schematic).write_text(_HEADER + (_TWO_FIELDS + "\n") * 23, encoding="utf-8")
    monkeypatch.setenv("STUB_STDERR", "\n".join([_DROPPED_STDERR] * 23))

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(tmp_path / "block.spice"), xschem_binary=binary)

    details = excinfo.value.details
    assert [found["line"] for found in details["incomplete_instance_records"]] == list(
        range(7, 27)
    )
    assert details["incomplete_instance_record_count"] == 23
    assert details["xschem_warning_count"] == 23
    assert "xschem dropped 23 instance record(s)" in str(excinfo.value)
    assert "; ... and 3 more." in str(excinfo.value)


def test_no_warning_reads_nothing(tmp_path):
    """Without the warning the gate returns before it opens any file."""
    check_no_dropped_instance(
        "SKIPPING |  |\n", str(tmp_path / "absent.sch"), str(tmp_path), ["absent.spice"]
    )


@pytest.mark.parametrize(
    "report",
    [
        # Printed while xschem loads a schematic as a symbol, and while it
        # compares a subcircuit's pins with its symbol's.
        "l_s_d(): WARNING: missing fields for COMPONENT object, ignoring",
        "sym_vs_sch_pins() WARNING: missing fields for INST object, filename=/x.sch",
        "WARNING:  missing fields for WIRE object, ignoring",
        f"SKIPPING | {_WARNING}|",
        f"SKIPPING |\v{_WARNING}\v|",
    ],
)
def test_other_missing_fields_reports_do_not_match(tmp_path, report):
    check_no_dropped_instance(report + "\n", str(tmp_path / "absent.sch"), "", [])


# --------------------------------------------------------------------------- #
# The scan that names the record
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "records, dropped_lines", _RECORDS.values(), ids=list(_RECORDS)
)
def test_scan_names_the_records_xschem_drops(records, dropped_lines):
    found = _incomplete_instance_records((_HEADER + records).encode())

    assert [line for line, _ in found] == dropped_lines


@pytest.mark.parametrize("allow_bare_exponent", [False, True])
def test_incomplete_exponent_among_other_dropped_records(
    monkeypatch, allow_bare_exponent
):
    """The shared reader scans numbers the way the host's C library does;
    glibc converts a dangling exponent, macOS rejects it."""
    monkeypatch.setattr(
        schematic_records, "_DOUBLE_RE", _double_re(allow_bare_exponent)
    )
    records = f"{_SYM} 1e+ 0 0 0 {_ATTRS}\n{_TWO_FIELDS}\n"
    found = _incomplete_instance_records((_HEADER + records).encode())

    assert [line for line, _ in found] == ([8] if allow_bare_exponent else [7, 8])


def test_scan_reports_the_record_on_one_line_and_cuts_it():
    records, _ = _RECORDS["attributes-over-three-lines"]
    [(_, record)] = _incomplete_instance_records((_HEADER + records).encode())
    assert record == (
        f"{_SYM} 0 0 "
        '{name=CODE only_toplevel=false value=" .param gain=7 .param b=2"}'
    )

    long = f'{_SYM} 0 0 {{name=CODE value="{"x" * 400}"}}\n'
    [(_, record)] = _incomplete_instance_records(long.encode())
    assert record == long[:200]


@pytest.mark.parametrize(
    ("text", "end"),
    [
        # A record ends at the first line break outside its strings, which
        # the shared reader stops before.
        ("T {a\nb} 0 0 0 0 0.4 0.4 {}\nN", len("T {a\nb} 0 0 0 0 0.4 0.4 {}")),
        (
            "T {a \\} \n b} 0 0 0 0 0.4 0.4 {}\nN",
            len("T {a \\} \n b} 0 0 0 0 0.4 0.4 {}"),
        ),
        # A string that never closes, and one that ends on a backslash.
        ("T {a\nb", len("T {a\nb")),
        ("T {a\\", len("T {a\\")),
    ],
)
def test_a_record_ends_at_the_first_newline_outside_a_string(text, end):
    record = next(iter(records(text.encode())))

    assert record.resume == end

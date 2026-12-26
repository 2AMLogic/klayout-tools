"""`klt netlist` warns when xschem could not open a symbol's include (issue #10785).

A symbol's ``spice_sym_def`` may include a file whose ``.subckt`` line gives
the pin order, so that the order follows the file and not the symbol. When
xschem cannot open the file it keeps the symbol's own pin order and says so
once on stdout:

    has_included_subcircuit: error opening file <name>: <Tcl error>

The export used to report ``generated`` with no ``warnings`` entry, so an
instance line could be wired to the wrong ports with nothing but
``diagnostics.stdout`` to show for it. It is a warning and not a failure: some
decks name an include that exists only where the simulation runs.

The stubs are the ones the issue asks for: a stub ``xschem`` that writes a
deck in the symbol's pin order and prints the report. The stub contract and
helpers are shared with ``test_netlist.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import netlist_unopened_include
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from test_netlist import _STUB_PREAMBLE, _write_schematic, _write_stub

CODE = "include_not_opened"

#: The include's name as xschem prints it.
INCLUDE = "/design/amp2.txt"

_REPORT_PREFIX = "has_included_subcircuit: error opening file "

#: The report on one line: the name, then ``": "`` and the Tcl error, which
#: repeats the name.
_ONE_LINE = (
    f"{_REPORT_PREFIX}{INCLUDE}: couldn't open "
    f'"{INCLUDE}": no such file or directory\n'
)

#: The name for a ``spice_sym_def`` whose include is followed by a second
#: line: xschem 3.4.7 takes the whole rest of the attribute as the file name.
_TWO_LINE_NAME = f"{INCLUDE}\n.param extra=1"

#: The same report for that name. It spans three lines.
_TWO_LINE = (
    f"{_REPORT_PREFIX}{_TWO_LINE_NAME}: couldn't open "
    f'"{_TWO_LINE_NAME}": no such file or directory\n'
)

#: A second file, reported after the first.
_OTHER = (
    f"{_REPORT_PREFIX}/design/other.txt: couldn't open "
    '"/design/other.txt": permission denied\n'
)

#: xschem's other report about an include, which is not read.
_NO_MATCHING_SUBCKT = (
    "has_included_subcircuit: amp2: no matching .subckt found in spice_sym_def. "
    "Ignore\n"
)

#: Six thousand bytes after the report, with no line break: more than the
#: ``diagnostics`` tail keeps, so the report is not in what the payload shows.
_AFTER_THE_TAIL = r"""head -c 6000 /dev/zero | tr '\0' x
"""

#: The top deck in the symbol's pin order: ``A`` then ``B``, on ``NA`` and ``NB``.
_TOP_DECK = r"""
printf '** sch_path: block.sch\nx1 NA NB amp2\n.end\n' > "$out_dir/$stem.spice"
"""

#: A split export: the top deck only instantiates ``amp2``, and the sibling
#: deck that ``-o`` omits is the one that carries the include.
_SPLIT_DECK = r"""
printf '.subckt top a\nx1 NA NB amp2\n.ends\n' > "$out_dir/$stem.spice"
printf '.include /design/amp2.txt\n.subckt amp2 A B\n.ends\n' > "$out_dir/amp.spice"
"""

#: The top deck with the marker of a symbol xschem could not load.
_MISSING_SYMBOL_DECK = r"""
printf '** sch_path: block.sch\n*  X1 -  no_such_device  IS MISSING !!!!\n.end\n' \
  > "$out_dir/$stem.spice"
"""


def _printing(stdout: str) -> str:
    """Stub lines that print ``stdout`` as xschem did."""
    return f"cat <<'XSCHEM_REPORT'\n{stdout}XSCHEM_REPORT\n"


def _stub(tmp_path: Path, deck: str, stdout: str = "") -> str:
    """A stub ``xschem`` that writes ``deck`` and then prints ``stdout``."""
    return _write_stub(tmp_path, _STUB_PREAMBLE + deck + stdout + "exit 1\n")


def _entries(report: dict, code: str = CODE) -> list[dict]:
    return [entry for entry in report.get("warnings", []) if entry["code"] == code]


def _inputs(tmp_path, monkeypatch, deck: str, stdout: str = "") -> tuple[str, str]:
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv"))
    return _write_schematic(tmp_path), _stub(tmp_path, deck, stdout)


def test_output_file_carries_the_warning(tmp_path, monkeypatch):
    schematic, binary = _inputs(tmp_path, monkeypatch, _TOP_DECK, _printing(_ONE_LINE))
    output = tmp_path / "block.spice"

    report = run_netlist(schematic, str(output), xschem_binary=binary)

    assert report["status"] == "generated"
    assert b"x1 NA NB amp2" in output.read_bytes()
    (entry,) = _entries(report)
    assert entry == {
        "code": CODE,
        "file": INCLUDE,
        "message": entry["message"],
    }
    assert INCLUDE in entry["message"]
    assert "symbol's own pin order" in entry["message"]


def test_report_across_two_lines_names_the_file_as_xschem_printed_it(
    tmp_path, monkeypatch
):
    schematic, binary = _inputs(tmp_path, monkeypatch, _TOP_DECK, _printing(_TWO_LINE))

    report = run_netlist(schematic, str(tmp_path / "block.spice"), xschem_binary=binary)

    (entry,) = _entries(report)
    assert entry["file"] == _TWO_LINE_NAME
    assert repr(_TWO_LINE_NAME) in entry["message"]
    assert "\n" not in entry["message"]


@pytest.mark.parametrize(
    "stdout", ["", _NO_MATCHING_SUBCKT], ids=["silent", "no_matching_subckt"]
)
def test_run_without_the_report_has_no_new_warning(tmp_path, monkeypatch, stdout):
    schematic, binary = _inputs(tmp_path, monkeypatch, _TOP_DECK, _printing(stdout))

    report = run_netlist(schematic, str(tmp_path / "block.spice"), xschem_binary=binary)

    assert "warnings" not in report


def test_report_is_read_from_the_whole_stdout_not_its_tail(tmp_path, monkeypatch):
    schematic, binary = _inputs(
        tmp_path, monkeypatch, _TOP_DECK, _printing(_ONE_LINE) + _AFTER_THE_TAIL
    )

    report = run_netlist(schematic, str(tmp_path / "block.spice"), xschem_binary=binary)

    assert report["diagnostics"]["stdout_truncated"] is True
    assert "has_included_subcircuit" not in report["diagnostics"]["stdout"]
    assert [entry["file"] for entry in _entries(report)] == [INCLUDE]


def test_check_carries_the_same_warning(tmp_path, monkeypatch):
    schematic, binary = _inputs(tmp_path, monkeypatch, _TOP_DECK, _printing(_ONE_LINE))
    output = tmp_path / "block.spice"
    run_netlist(schematic, str(output), xschem_binary=binary)
    committed = output.read_bytes()

    report = run_netlist(schematic, str(output), check=True, xschem_binary=binary)

    assert report["status"] == "match"
    assert [entry["file"] for entry in _entries(report)] == [INCLUDE]
    assert output.read_bytes() == committed


def test_cli_subckt_check_reports_an_include_from_an_omitted_sibling(
    tmp_path, monkeypatch, capsys
):
    schematic, binary = _inputs(
        tmp_path, monkeypatch, _SPLIT_DECK, _printing(_ONE_LINE)
    )
    output = tmp_path / "library.spice"
    output.write_text(".subckt top a\nx1 NA NB amp2\n.ends\n", encoding="utf-8")

    args = ["netlist", schematic, "-o", str(output), "--xschem-binary", binary]
    assert main([*args, "--block", "--check", "--subckt", "top"]) == 0

    captured = capsys.readouterr()
    assert "status: match" in captured.out
    assert "selection: .subckt top only" in captured.out
    assert f"klt netlist: warning: xschem could not open {INCLUDE!r}" in captured.err


def test_output_dir_carries_the_warning(tmp_path, monkeypatch):
    schematic, binary = _inputs(
        tmp_path, monkeypatch, _SPLIT_DECK, _printing(_ONE_LINE)
    )
    destination = tmp_path / "decks"

    report = run_netlist(
        schematic, None, output_dir=str(destination), xschem_binary=binary
    )

    assert report["status"] == "generated"
    assert report["produced_files"] == ["amp.spice", "block.spice"]
    assert [entry["file"] for entry in _entries(report)] == [INCLUDE]


def test_output_file_carries_the_warning_for_an_omitted_sibling(tmp_path, monkeypatch):
    schematic, binary = _inputs(
        tmp_path, monkeypatch, _SPLIT_DECK, _printing(_ONE_LINE)
    )
    output = tmp_path / "block.spice"

    report = run_netlist(schematic, str(output), xschem_binary=binary)

    assert b".include" not in output.read_bytes()
    codes = [entry["code"] for entry in report["warnings"]]
    assert codes.count("split_netlists_omitted") == 1
    assert codes.count(CODE) == 1


def test_each_file_is_reported_once_in_the_order_xschem_printed_it(
    tmp_path, monkeypatch
):
    schematic, binary = _inputs(
        tmp_path,
        monkeypatch,
        _TOP_DECK,
        _printing(_ONE_LINE + _OTHER + _ONE_LINE),
    )

    report = run_netlist(schematic, str(tmp_path / "block.spice"), xschem_binary=binary)

    assert [entry["file"] for entry in _entries(report)] == [
        INCLUDE,
        "/design/other.txt",
    ]


def test_an_unresolved_symbol_still_fails_the_run(tmp_path, monkeypatch):
    schematic, binary = _inputs(
        tmp_path, monkeypatch, _MISSING_SYMBOL_DECK, _printing(_ONE_LINE)
    )

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(tmp_path / "block.spice"), xschem_binary=binary)

    assert excinfo.value.code == "unresolved_symbol"
    assert not (tmp_path / "block.spice").exists()


def test_cli_prints_the_warning_in_both_formats(tmp_path, monkeypatch, capsys):
    schematic, binary = _inputs(tmp_path, monkeypatch, _TOP_DECK, _printing(_ONE_LINE))
    output = tmp_path / "block.spice"
    args = ["netlist", schematic, "-o", str(output), "--xschem-binary", binary]

    assert main([*args, "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert [entry["code"] for entry in json.loads(captured.out)["warnings"]] == [CODE]
    assert "klt netlist: warning:" in captured.err and INCLUDE in captured.err

    assert main(args) == 0
    captured = capsys.readouterr()
    assert "status: generated" in captured.out
    assert "klt netlist: warning:" in captured.err and INCLUDE in captured.err

    assert main([*args, "--check", "--format", "json"]) == 0
    captured = capsys.readouterr()
    checked = json.loads(captured.out)
    assert checked["status"] == "match"
    assert [entry["code"] for entry in checked["warnings"]] == [CODE]
    assert "klt netlist: warning:" in captured.err


@pytest.mark.parametrize(
    "stdout, expected",
    [
        ("", []),
        # The report does not need a line break before it.
        (f"loading rc file {_ONE_LINE}", [INCLUDE]),
        # A report without a reason ends at its line break.
        (f"{_REPORT_PREFIX}/design/a.txt\n{_ONE_LINE}", ["/design/a.txt", INCLUDE]),
        (_TWO_LINE, [_TWO_LINE_NAME]),
    ],
    ids=["silent", "mid-line", "no-reason", "two-line"],
)
def test_unopened_includes_read_each_name_as_printed(stdout, expected):
    assert netlist_unopened_include._unopened_includes(stdout) == expected

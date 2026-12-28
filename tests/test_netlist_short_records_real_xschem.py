"""``klt netlist`` against real xschem, for a drawing or text record that is
short of its number fields (issue #10586).

The live half of ``test_netlist_short_records.py``: the issue's fixture and
command, its ``--check`` case, its control, a subcircuit's sheet, and every
row of that module's ``CASES`` table run through xschem itself. Each case
skips where xschem or its stock ``devices/`` library is not installed. The
symbol-file cases (issue #10619) are in
``test_netlist_short_records_symbols_real_xschem.py``.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test modules)

from __future__ import annotations

import json
import platform
import re
from pathlib import Path

import pytest

from klayout_tools import netlist as netlist_module
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_diagnostics import EMPTY_SYMBOL_REFERENCE_CODE
from klayout_tools.netlist_dropped_instances import INCOMPLETE_INSTANCE_RECORD_CODE
from klayout_tools.netlist_dropped_wires import INCOMPLETE_WIRE_RECORD_CODE
from klayout_tools.netlist_record_braces import RECORD_WITHOUT_BRACES_CODE
from klayout_tools.netlist_symbol_content import EMPTY_SYMBOL_CODE
from test_netlist_short_records import (
    BRACKET_TEXT,
    CASES,
    CONTROL,
    CONTROL_CARDS,
    GLIBC_READING,
    HEADER,
    LINE,
    LINE_WARNING,
    R1,
    R2,
    _embedded,
    _schematic,
    _then_resistors,
)
from test_netlist_stock_library import stock_library  # noqa: F401  (a fixture)

_CHILD_SYMBOL = (
    "v {xschem version=3.4.7 file_version=1.2}\nG {}\n"
    'K {type=subcircuit\nformat="@name @pinlist @symname"\ntemplate="name=x1"}\n'
    "V {}\nS {}\nE {}\nB 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n"
)


#: ``CASES`` rows that another gate of ``klt netlist`` refuses, because the
#: record is that gate's: its name in ``netlist`` and its ``error.code``.
_OTHER_GATES = {
    "complete-without-braces": (
        "check_no_record_without_braces",
        RECORD_WITHOUT_BRACES_CODE,
    ),
    "short-instance": ("check_no_dropped_instance", INCOMPLETE_INSTANCE_RECORD_CODE),
    "short-wire": ("check_no_dropped_wire", INCOMPLETE_WIRE_RECORD_CODE),
    "empty-symbol-reference": (
        "check_no_empty_symbol_reference",
        EMPTY_SYMBOL_REFERENCE_CODE,
    ),
}
#: ``CASES`` rows that rest on what glibc's ``fscanf`` keeps of a number. For
#: the start of ``inf`` or ``nan``, macOS's C library keeps nothing, so xschem
#: keeps the next line there.
_GLIBC_ONLY = GLIBC_READING | {
    "sign-and-nan-start",
    "sign-and-inf-start",
    "inf-start-on-the-record's-line",
    "nan-start-line",
    "nan-start-and-a-letter",
}


@pytest.fixture
def rcfile(tmp_path, stock_library) -> str:
    """The issue's rc file -- xschem's stock library on the search path --
    with the test's own directory too, for a subcircuit's symbol. Skips where
    xschem, its stock devices or the probe that finds them are missing."""
    if not (stock_library / "devices" / "res.sym").is_file():
        pytest.skip("this xschem install lacks devices/res.sym")
    path = tmp_path / "rc"
    path.write_text(
        f"set XSCHEM_LIBRARY_PATH {{{tmp_path}:{stock_library}}}\n", encoding="utf-8"
    )
    return str(path)


def _argv(schematic: str, output: Path, rcfile: str, *extra: str) -> list[str]:
    """The issue's command."""
    argv = ["netlist", schematic, "--rcfile", rcfile, "--backend", "local"]
    return [*argv, "--block", "-o", str(output), "--format", "json", *extra]


def _cards(deck: Path) -> list[str]:
    return [
        line
        for line in deck.read_text(encoding="utf-8").splitlines()
        if line[:1] == "R"
    ]


def _without_the_gate(monkeypatch) -> None:
    monkeypatch.setattr(netlist_module, "check_no_short_record", lambda *args: None)


# Each fixture ends in the short record immediately before R1.
_SHORT_RECORDS = [
    LINE,
    "B 5 0 0 10",
    "A 4 0 0 5 0",
    "P 4 2 0 0 10",
    "T {note} 0 0 0 0 0.4",
    "# label {\n" + LINE,
    "F label {\n" + LINE,
    "L 4 0 0 0x1.ap0",
    "L -1\nB 5 0 0 10",
    "L 9999\nB 5 0 0 10",
    "L " + "0" * 24 + "9999\nB 5 0 0 10",
    pytest.param(
        "L 4294967300 0 0 10",
        marks=pytest.mark.skipif(
            platform.libc_ver()[0] != "glibc", reason="glibc %d narrowing"
        ),
        id="layer-converts-to-four",
    ),
    "P 9999 2\nB 5 0 0 10",
    *(
        pytest.param(
            record,
            marks=pytest.mark.skipif(
                platform.libc_ver()[0] != "glibc", reason="glibc %lf consumption"
            ),
            id=name,
        )
        for name, record in {
            "sign-and-nan-start": LINE + " +N",
            "hex-prefix-and-dot": "L 4 0 0 0x.",
        }.items()
    ),
]


@pytest.mark.parametrize("records", _SHORT_RECORDS)
def test_generate_and_check_reject_the_deck_missing_r1(
    tmp_path, rcfile, capsys, monkeypatch, records
):
    schematic = _schematic(tmp_path, HEADER + _then_resistors(records))
    output = tmp_path / "block.spice"
    line = 7 + records.count("\n")
    finding = {
        "schematic": schematic,
        "line": line,
        # A record is shown up to its last number.
        "record": records.splitlines()[-1].removesuffix(" +N"),
        "discarded_line": line + 1,
        "discarded": R1,
    }

    # Obtain the exact, incomplete deck this xschem writes for this fixture.
    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        assert main(_argv(schematic, output, rcfile)) == 0
        assert _cards(output) == ["R2 net1 net2 2k m=1"]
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


def test_a_bracket_in_an_embedded_string_does_not_end_the_scan(
    tmp_path, rcfile, capsys, monkeypatch
):
    text = HEADER + _embedded(BRACKET_TEXT) + _then_resistors(LINE)
    schematic = _schematic(tmp_path, text)
    output = tmp_path / "block.spice"
    finding = {
        "schematic": schematic,
        "line": 18,
        "record": LINE,
        "discarded_line": 19,
        "discarded": R1,
    }
    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        assert main(_argv(schematic, output, rcfile)) == 0
        assert [card.split()[0] for card in _cards(output)] == ["R0", "R2"]
        capsys.readouterr()
        assert main(_argv(schematic, output, rcfile, "--check")) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "match"
    before = output.read_bytes()

    fresh = tmp_path / "new.spice"
    for argv in (
        _argv(schematic, output, rcfile, "--check"),
        _argv(schematic, fresh, rcfile),
    ):
        assert main(argv) == 1
        error = json.loads(capsys.readouterr().err)["error"]
        assert error["code"] == "short_drawing_record"
        assert error["short_drawing_records"] == [finding]
    assert output.read_bytes() == before
    assert not fresh.exists()


@pytest.mark.parametrize("name", ["embed.sym", "other.sym"])
def test_a_subcircuit_sheet_skips_a_symbol_the_top_sheet_loaded(
    tmp_path, rcfile, monkeypatch, name
):
    """xschem keeps the top sheet's symbols while it reads a subcircuit's
    sheet, so there the same embedded definition is skipped by lines."""
    _schematic(tmp_path, _CHILD_SYMBOL, "child.sym")
    definition = _embedded(f"{LINE}\n").replace("embed.sym", name)
    _schematic(tmp_path, HEADER + definition + f"{R1}\n{R2}\n", "child.sch")
    top = _schematic(
        tmp_path, HEADER + _embedded() + "C {child.sym} 0 0 0 0 {name=x1}\n"
    )
    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        run_netlist(top, str(tmp_path / "deck.spice"), rcfile=rcfile)
    cards = [card.split()[0] for card in _cards(tmp_path / "deck.spice")]

    if name == "embed.sym":
        assert sorted(cards) == ["R0", "R0", "R1", "R2"]
        run_netlist(top, str(tmp_path / "block.spice"), rcfile=rcfile)
    else:
        assert sorted(cards) == ["R0", "R0"]
        with pytest.raises(NetlistError) as excinfo:
            run_netlist(top, str(tmp_path / "block.spice"), rcfile=rcfile)
        assert excinfo.value.code == "short_drawing_record"


def test_comment_before_short_line_prevents_split_publication(tmp_path, rcfile):
    schematic = _schematic(tmp_path, HEADER + _then_resistors("# label {\n" + LINE))
    destination = tmp_path / "split"

    with pytest.raises(NetlistError) as exc:
        run_netlist(schematic, output_dir=str(destination), rcfile=rcfile)

    assert exc.value.code == "short_drawing_record"
    assert not destination.exists() or not list(destination.iterdir())


@pytest.mark.parametrize(("layers", "line"), [(18, 8), (19, 7)])
def test_configured_layer_count_decides_which_record_is_short(
    tmp_path, rcfile, capsys, layers, line
):
    with open(rcfile, "a") as handle:
        handle.write(f"set cadlayers {layers}\n")
    box = "B 5 0 0 10"
    schematic = _schematic(tmp_path, HEADER + _then_resistors(f"L 18\n{box}"))
    output = tmp_path / "block.spice"

    assert main(_argv(schematic, output, rcfile)) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "short_drawing_record"
    (found,) = error["short_drawing_records"]
    assert (found["line"], found["discarded"]) == (line, R1 if line == 8 else box)
    assert not output.exists()


@pytest.mark.parametrize(
    ("layers", "code"), [(18, EMPTY_SYMBOL_CODE), (19, "short_drawing_record")]
)
def test_layer_and_symbol_probes_share_an_export(tmp_path, rcfile, layers, code):
    with open(rcfile, "a") as handle:
        handle.write(f"set cadlayers {layers}\n")
    (tmp_path / "empty.sym").write_text("", encoding="utf-8")
    records = "L 18\nL 4 0 0 10 {}\nC {empty.sym} 0 0 0 0 {name=M1}"
    schematic = _schematic(tmp_path, HEADER + _then_resistors(records))
    output = tmp_path / "block.spice"

    with pytest.raises(NetlistError) as exc:
        run_netlist(schematic, str(output), rcfile=rcfile, block=True)

    assert exc.value.code == code
    assert not output.exists()


def test_the_control_still_generates_both_resistors(tmp_path, rcfile, capsys):
    """The third acceptance criterion: the same warning, but no line lost."""
    schematic = _schematic(tmp_path, HEADER + _then_resistors(CONTROL))
    output = tmp_path / "block.spice"

    assert main(_argv(schematic, output, rcfile)) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "generated"
    assert (
        "missing fields for TEXT object, ignoring" in document["diagnostics"]["stderr"]
    )
    assert _cards(output) == CONTROL_CARDS.splitlines()


@pytest.mark.skipif(platform.libc_ver()[0] != "glibc", reason="glibc %lf consumption")
def test_nan_with_parentheses_keeps_both_resistors(tmp_path, rcfile, capsys):
    """xschem warns and discards ``(0)``, on the record's own line."""
    schematic = _schematic(tmp_path, HEADER + _then_resistors("L 4 0 0 nan(0)"))
    output = tmp_path / "block.spice"

    assert main(_argv(schematic, output, rcfile)) == 0

    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "generated"
    assert LINE_WARNING in document["diagnostics"]["stderr"]
    assert _cards(output) == CONTROL_CARDS.splitlines()
    assert main(_argv(schematic, output, rcfile, "--check")) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


@pytest.mark.parametrize(
    ("record", "report"),
    [
        ("L 9999 0 0", "Wrong or missing layer number for LINE object"),
        ("P 9999 2 0 0 10", "wrong layer number for POLYGON object"),
        ("L 9999 0 0\nL 4 0 0 10 {}", "Wrong or missing layer number for LINE object"),
        ("L 9999 0 0 10 20", "Wrong or missing layer number for LINE object"),
    ],
    ids=["line", "polygon", "same-tag-warning", "all-coordinates-without-braces"],
)
def test_a_layer_xschem_rejects_stops_it_at_the_layer(
    tmp_path, rcfile, capsys, record, report
):
    """A layer rejection alone keeps the instance after the drawing."""
    schematic = _schematic(tmp_path, HEADER + _then_resistors(record))
    output = tmp_path / "block.spice"

    assert main(_argv(schematic, output, rcfile)) == 0

    document = json.loads(capsys.readouterr().out)
    assert report in document["diagnostics"]["stderr"]
    assert _cards(output) == CONTROL_CARDS.splitlines()


@pytest.mark.parametrize("name", CASES)
def test_xschem_agrees_with_the_table(tmp_path, rcfile, monkeypatch, name):
    """``CASES`` states what xschem discards, so xschem has to agree: with the
    gate off, the deck lacks exactly ``lost``; with it on, the run fails on
    exactly ``reported``, and otherwise succeeds. A row in ``_OTHER_GATES``
    needs that gate off too for its deck, and fails with that gate's code."""
    if name in _GLIBC_ONLY and platform.libc_ver()[0] != "glibc":
        pytest.skip("this row states what xschem does on glibc")
    case = CASES[name]
    other_gate, other_code = _OTHER_GATES.get(name, (None, None))
    schematic = _schematic(tmp_path, HEADER + case.text)
    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        if other_gate:
            patch.setattr(netlist_module, other_gate, lambda *args: None)
        run_netlist(schematic, str(tmp_path / "deck.spice"), rcfile=rcfile)
    assert (
        set(re.findall(r"name=(R\d)", case.text))
        - {card.split()[0] for card in _cards(tmp_path / "deck.spice")}
        == case.lost
    )
    output = tmp_path / "block.spice"

    if other_code:
        with pytest.raises(NetlistError) as excinfo:
            run_netlist(schematic, str(output), rcfile=rcfile)
        assert excinfo.value.code == other_code
        assert not output.exists()
        return
    if not case.reported:
        assert (
            run_netlist(schematic, str(output), rcfile=rcfile)["status"] == "generated"
        )
        return
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), rcfile=rcfile)

    details = excinfo.value.details
    assert excinfo.value.code == "short_drawing_record"
    assert [
        (found["line"], found["discarded_line"])
        for found in details["short_drawing_records"]
    ] == case.reported
    assert details["xschem_warning_count"] >= 1
    assert not output.exists()


@pytest.mark.parametrize("header", [HEADER, ""], ids=["version-record", "headerless"])
def test_a_short_record_in_a_subcircuit_sheet_fails_the_run(
    tmp_path, rcfile, monkeypatch, header
):
    # Only --symbol-path can locate this child. Its drawing also needs the
    # layer count from --command to distinguish a rejected layer from a short line.
    library = tmp_path / "library"
    library.mkdir()
    _schematic(library, _CHILD_SYMBOL, "child.sym")
    records = "L 9999\n" + LINE
    child = _schematic(library, header + _then_resistors(records), "child.sch")
    top = _schematic(tmp_path, HEADER + "C {child.sym} 0 0 0 0 {name=x1}\n")
    output = tmp_path / "block.spice"
    with monkeypatch.context() as patch:
        _without_the_gate(patch)
        run_netlist(
            top, str(tmp_path / "lost.spice"), rcfile=rcfile, symbol_path=[str(library)]
        )
    assert [card[:2] for card in _cards(tmp_path / "lost.spice")] == ["R2"]

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(top, str(output), rcfile=rcfile, symbol_path=[str(library)])

    (found,) = excinfo.value.details["short_drawing_records"]
    assert Path(found["schematic"]).samefile(child)
    assert (found["line"], found["record"], found["discarded"]) == (
        8 if header else 2,
        LINE,
        R1,
    )
    assert not output.exists()


def test_a_generated_subcircuit_is_not_read_and_still_netlists(tmp_path, rcfile):
    """The deck names the program. Read as a sheet, its output would fail."""
    _schematic(tmp_path, _CHILD_SYMBOL, "child.sym")
    program = (
        "#!/bin/sh\n"
        "cat <<'END'\n"
        "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
        "C {devices/iopin.sym} 0 -30 0 0 {name=p1 lab=A}\n"
        f"{LINE}\n{R1}\n{R2}\n"
        "END\n"
    )
    Path(_schematic(tmp_path, program, "gen.sh")).chmod(0o755)
    instance = "C {child.sym} 0 0 0 0 {name=x1 schematic=gen.sh(1)}\n"
    output = tmp_path / "block.spice"

    run_netlist(_schematic(tmp_path, HEADER + instance), str(output), rcfile=rcfile)

    assert "gen.sh\n" in output.read_text(encoding="utf-8")
    assert [card[:2] for card in _cards(output)] == ["R2"]

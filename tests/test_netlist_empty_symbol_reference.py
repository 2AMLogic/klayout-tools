"""``klt netlist`` fails on an instance with an empty symbol reference
(issue #10545).

xschem 3.4.7 drops a record such as ``C {} 0 0 0 0 {name=M1 ...}`` while it
loads the schematic. The export then has no card and no comment for ``M1``,
and the run used to report ``generated``. The only stderr trace is
``SKIPPING |...|``, which xschem also prints for two spaces after a valid
instance, so the gate reads the schematic records instead.

The stub cases extend ``test_netlist.py``'s stub-xschem contract (see its
module docstring): the stub writes the deck and the stderr text that real
xschem 3.4.7 produced for the same schematic. The live cases run real xschem
on the issue's own fixtures and skip where it is not installed.

Split from ``test_netlist.py``, which is at its file-size ceiling.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test modules)

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import netlist as netlist_module
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_diagnostics import (
    _empty_symbol_references,
    check_no_empty_symbol_reference,
)
from test_netlist import (  # noqa: F401  (argv_log is a fixture)
    _STUB_PREAMBLE,
    _write_stub,
    argv_log,
)
from test_netlist_stock_library import stock_library  # noqa: F401  (a fixture)

_HEADER = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
#: The issue's instance record: line 7 of ``_HEADER + _M1``.
_M1 = (
    "C {} 0 0 0 0 {name=M1 model=nfet_03v3 L=0.5u W=2u m=3 "
    'format="@name @pinlist @model L=@L W=@W m=@m"}'
)
_CODE = (
    "C {devices/code_shown.sym} 0 0 0 0 "
    '{name=CODE only_toplevel=false value=".param gain=7"}'
)
#: The issue's regression control: a valid instance, then two spaces.
_CONTROL = _HEADER + _CODE + "  \n"

#: What xschem 3.4.7 writes for a top sheet whose only instance it dropped.
_DROPPED_DECK = "**.subckt block\n**.ends\n.end"
#: What it writes for the control.
_CONTROL_DECK = (
    "**.subckt block\n**** begin user architecture code\n\n.param gain=7\n\n"
    "**** end user architecture code\n**.ends\n.end"
)

#: Prints ``$STUB_STDERR`` the way xschem prints its ``SKIPPING`` report, then
#: netlists normally.
_STUB_WITH_STDERR = (
    _STUB_PREAMBLE
    + r"""
printf '%s\n' "$STUB_STDERR" >&2
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
exit 1
"""
)

#: A split export: the top deck, and a sibling deck naming a child schematic.
_STUB_SPLIT = (
    _STUB_PREAMBLE
    + r"""
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
printf '** sch_path: %s\n.subckt child A\n.ends\n' "$CHILD_SCH" > "$out_dir/child.spice"
exit 1
"""
)


def _schematic(tmp_path: Path, text: str, name: str = "block.sch") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.fixture
def dropped(tmp_path, argv_log, monkeypatch) -> tuple[str, str]:
    """The issue's schematic, and a stub that answers as xschem 3.4.7 did."""
    monkeypatch.setenv("NETLIST_BODY", _DROPPED_DECK)
    monkeypatch.setenv("STUB_STDERR", f"SKIPPING |{_M1.removeprefix('C {}')}|")
    return (
        _schematic(tmp_path, _HEADER + _M1 + "\n"),
        _write_stub(tmp_path, _STUB_WITH_STDERR),
    )


def _without_the_gate(monkeypatch) -> None:
    """Run as ``main`` did before the gate existed."""
    monkeypatch.setattr(
        netlist_module, "check_no_empty_symbol_reference", lambda *_: None
    )


# --------------------------------------------------------------------------- #
# The gate, against the stub xschem
# --------------------------------------------------------------------------- #


def test_empty_reference_exits_nonzero_and_writes_nothing(tmp_path, dropped, capsys):
    schematic, binary = dropped
    output = tmp_path / "block.spice"

    code = main(
        [
            "netlist",
            schematic,
            "--block",
            "-o",
            str(output),
            "--xschem-binary",
            binary,
            "--format",
            "json",
        ]
    )

    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == "empty_symbol_reference"
    assert error["empty_symbol_references"] == [
        {"schematic": schematic, "line": 7, "record": _M1}
    ]
    assert error["empty_symbol_reference_count"] == 1
    assert f"{schematic} line 7" in error["message"]
    assert not output.exists()


def test_check_reports_the_error_and_preserves_the_incomplete_deck(
    tmp_path, dropped, monkeypatch
):
    schematic, binary = dropped
    output = tmp_path / "block.spice"
    kwargs = {"block": True, "xschem_binary": binary}
    with monkeypatch.context() as before:
        _without_the_gate(before)
        assert run_netlist(schematic, str(output), **kwargs)["status"] == "generated"
        committed = output.read_bytes()
        assert b"M1" not in committed and b".subckt block" in committed
        # The false verdict the gate replaces.
        report = run_netlist(schematic, str(output), check=True, **kwargs)
        assert report["status"] == "match"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), check=True, **kwargs)

    assert excinfo.value.code == "empty_symbol_reference"
    assert output.read_bytes() == committed


def test_trailing_spaces_after_a_valid_instance_still_generate(
    tmp_path, argv_log, monkeypatch
):
    monkeypatch.setenv("NETLIST_BODY", _CONTROL_DECK)
    monkeypatch.setenv("STUB_STDERR", "SKIPPING |  |")
    schematic = _schematic(tmp_path, _CONTROL)
    binary = _write_stub(tmp_path, _STUB_WITH_STDERR)
    output = tmp_path / "block.spice"

    report = run_netlist(schematic, str(output), block=True, xschem_binary=binary)

    assert report["status"] == "generated"
    assert "SKIPPING |  |" in report["diagnostics"]["stderr"]
    assert ".param gain=7" in output.read_text(encoding="utf-8").splitlines()


def test_empty_reference_in_a_subcircuit_schematic_is_reported(
    tmp_path, argv_log, monkeypatch
):
    schematic = _schematic(tmp_path, _HEADER + "C {child.sym} 0 0 0 0 {name=x1}\n")
    child = _schematic(
        tmp_path,
        _HEADER + "# bias devices {\n" + _M1 + "\n",
        "child.sch",
    )
    monkeypatch.setenv(
        "NETLIST_BODY",
        f"** sch_path: {schematic}\n**.subckt block\nx1 net1 child\n**.ends\n\n"
        f"** sch_path: {child}\n.subckt child A\n*.iopin A\n.ends\n.end",
    )
    monkeypatch.setenv("STUB_STDERR", "")
    binary = _write_stub(tmp_path, _STUB_WITH_STDERR)
    output = tmp_path / "block.spice"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), xschem_binary=binary)

    assert excinfo.value.code == "empty_symbol_reference"
    assert excinfo.value.details["empty_symbol_references"] == [
        {"schematic": child, "line": 8, "record": _M1}
    ]
    assert not output.exists()


def test_split_export_reads_the_schematics_its_sibling_decks_name(
    tmp_path, argv_log, monkeypatch
):
    schematic = _schematic(tmp_path, _HEADER + "C {child.sym} 0 0 0 0 {name=x1}\n")
    child = _schematic(tmp_path, _HEADER + _M1 + "\n", "child.sch")
    monkeypatch.setenv("CHILD_SCH", child)
    binary = _write_stub(tmp_path, _STUB_SPLIT)
    destination = tmp_path / "decks"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, output_dir=str(destination), xschem_binary=binary)

    assert excinfo.value.code == "empty_symbol_reference"
    assert f"{child} line 7" in str(excinfo.value)
    assert not destination.exists()


# --------------------------------------------------------------------------- #
# Which records count
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(_HEADER + _M1 + "\n", [(7, _M1)], id="the-issue-fixture"),
        pytest.param(_HEADER + _M1, [(7, _M1)], id="no-final-newline"),
        pytest.param("C {}", [(1, "C {}")], id="only-empty-reference-at-eof"),
        pytest.param(_CONTROL, [], id="valid-instance-then-spaces"),
        pytest.param(_CONTROL + _M1 + "\n", [(8, _M1)], id="beside-a-valid-instance"),
        pytest.param(
            "C {}\n0 0 0 0 {name=M1}\n", [(1, "C {}")], id="fields-on-the-next-line"
        ),
        pytest.param(
            "v {x}\n\nC\n\n{} 0 0 0 0 {name=M1}\nC {r.sym} 0 0 0 0 {}\n"
            "C {} 1 1 0 0 {}\n",
            [(3, "C {} 0 0 0 0 {name=M1}"), (7, "C {} 1 1 0 0 {}")],
            id="reference-on-a-later-line-than-the-tag",
        ),
        pytest.param(
            "C\nC {r.sym} 0 0 0 0 {}\n", [], id="a-bare-tag-takes-the-next-string"
        ),
        pytest.param("N 0 0 1 1 {}\nC\n", [], id="a-bare-tag-at-the-end"),
        pytest.param(
            "C {} {name=M1}\n", [(1, "C {} {name=M1}")], id="no-placement-fields"
        ),
        pytest.param(
            "C{} 0 0 0 0 {}\n", [(1, "C{} 0 0 0 0 {}")], id="no-space-after-tag"
        ),
        pytest.param(
            "  C {} 0 0 0 0 {}\r\n", [(1, "C {} 0 0 0 0 {}")], id="indented-crlf"
        ),
        pytest.param(
            "T {a\nb} 0 0 0 0 0.4 0.4 {}\nC {} 0 0 0 0 {name=M1\n  L=1}\n"
            "N 0 0 1 1 {}\nC {} 5 5 0 0 {}\n",
            [(3, "C {} 0 0 0 0 {name=M1 L=1}"), (6, "C {} 5 5 0 0 {}")],
            id="lines-counted-through-multi-line-strings",
        ),
        pytest.param(
            "T {note:\nC \\{\\} 0 0 0 0 \\{name=M9\\}} 0 0 0 0 0.4 0.4 {}\n",
            [],
            id="escaped-braces-inside-a-text",
        ),
        pytest.param(
            "T {note:\nC {} 0 0 0 0 0.4 0.4 {}\n",
            [],
            id="a-text-ending-on-a-line-that-starts-like-one",
        ),
        pytest.param("{} 0 0 0 0 {name=M1}\n", [], id="no-instance-tag"),
        pytest.param("G {}\nK {}\n", [], id="empty-strings-of-other-records"),
        pytest.param("C { } 0 0 0 0 {}\n", [], id="blank-reference"),
        pytest.param("C {r.sym} 0 0 0 0 {}\n", [], id="named-reference"),
        pytest.param("C {r.sym} 0 0 0 0 {a\\", [], id="escape-at-end-of-file"),
        pytest.param("", [], id="empty-file"),
    ],
)
def test_which_records_have_an_empty_symbol_reference(text, expected):
    assert _empty_symbol_references(text.encode()) == expected


@pytest.mark.parametrize(
    "prefix",
    [
        "# bias devices {",
        "F {",
        "N 0 0 10 0 {} {",
        "K {} {",
        _CODE + " {",
        "T {label} 0 0 0 0 1 1 {} {",
    ],
)
def test_stray_open_brace_does_not_hide_the_next_instance(prefix):
    assert _empty_symbol_references((prefix + "\n" + _M1).encode()) == [(2, _M1)]


def test_escaped_close_brace_keeps_instance_like_text_inside_the_label():
    text = "T {note \\}\nC {}\nend} 0 0 0 0 1 1 {}\n" + _M1
    assert _empty_symbol_references(text.encode()) == [(4, _M1)]


def test_unterminated_string_consumes_the_rest_of_the_file():
    assert _empty_symbol_references(b"v {x}\nK {type=x\nC {}\n") == []


def test_instances_in_an_embedded_symbol_are_not_sheet_instances():
    embedded = "C {child.sym} 0 0 0 0 {embed=true}\n[\nK {}\nC {}\n]\n"
    assert _empty_symbol_references((embedded * 2 + _M1).encode()) == [(11, _M1)]


@pytest.mark.parametrize(
    ("reference", "dropped"),
    [
        (b"{\r}", True),
        (b"{\x00}", True),
        (b"{\r\n}", False),
        (b"{\n}", False),
    ],
)
def test_reference_as_read_from_disk(tmp_path, reference, dropped):
    schematic = tmp_path / "block.sch"
    schematic.write_bytes(b"C " + reference + b" 0 0 0 0 {name=M1}\r\n")
    if dropped:
        with pytest.raises(NetlistError, match="empty symbol reference"):
            check_no_empty_symbol_reference(str(schematic), str(tmp_path), [])
    else:
        check_no_empty_symbol_reference(str(schematic), str(tmp_path), [])


def test_a_long_record_is_reported_by_its_first_200_characters():
    record = "C {} 0 0 0 0 {name=M1 " + "x" * 400 + "}"

    assert _empty_symbol_references((record + "\n").encode()) == [(1, record[:200])]


def test_each_schematic_is_read_once_and_unreadable_paths_are_skipped(tmp_path):
    schematic = _schematic(tmp_path, _HEADER + _M1 + "\n")
    (tmp_path / "block.spice").write_bytes(
        b"** sch_path: " + schematic.encode() + b"\n"
        b"**   sch_path:   " + schematic.encode() + b"  \r\n"
        b"** sch_path: " + str(tmp_path / "gone.sch").encode() + b"\n"
        b"** sch_path: " + str(tmp_path).encode() + b"\n"
        b"** sch_path: nul\x00byte.sch\n"
        b"** sch_path: \xff.sch\n"
        b"** sch_path:\n"
    )

    with pytest.raises(NetlistError) as excinfo:
        check_no_empty_symbol_reference(schematic, str(tmp_path), ["block.spice"])

    assert excinfo.value.details == {
        "empty_symbol_references": [{"schematic": schematic, "line": 7, "record": _M1}],
        "empty_symbol_reference_count": 1,
    }


def test_the_report_lists_the_first_twenty_records_and_counts_the_rest(tmp_path):
    schematic = _schematic(tmp_path, _HEADER + "C {} 0 0 0 0 {}\n" * 25)

    with pytest.raises(NetlistError) as excinfo:
        check_no_empty_symbol_reference(schematic, str(tmp_path), [])

    details = excinfo.value.details
    assert [found["line"] for found in details["empty_symbol_references"]] == list(
        range(7, 27)
    )
    assert details["empty_symbol_reference_count"] == 25
    message = str(excinfo.value)
    assert "in 25 instance record(s)" in message and "... and 5 more" in message


# --------------------------------------------------------------------------- #
# Live: the issue's fixtures through real xschem
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("prefix", ["", "# note {\n", "F {\n", "N 0 0 10 0 {} {\n"])
def test_real_xschem_drops_the_instance_and_the_run_now_fails(
    tmp_path, stock_library, monkeypatch, prefix
):
    schematic = _schematic(tmp_path, _HEADER + prefix + _M1 + "\n")
    output = tmp_path / "block.spice"
    with monkeypatch.context() as before:
        _without_the_gate(before)
        report = run_netlist(schematic, str(output), block=True)
        # The premise: xschem reports success and the device is gone.
        assert report["status"] == "generated"
        assert "SKIPPING |" in report["diagnostics"]["stderr"]
        committed = output.read_bytes()
        assert b"M1" not in committed and b".subckt block" in committed
        check = run_netlist(schematic, str(output), check=True, block=True)
        assert check["status"] == "match"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), check=True, block=True)
    assert excinfo.value.code == "empty_symbol_reference"
    assert output.read_bytes() == committed

    fresh = tmp_path / "fresh.spice"
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(fresh), block=True)
    assert excinfo.value.details["empty_symbol_references"] == [
        {"schematic": schematic, "line": 7 + prefix.count("\n"), "record": _M1}
    ]
    assert not fresh.exists()


def test_real_xschem_control_with_trailing_spaces_generates(tmp_path, stock_library):
    schematic = _schematic(tmp_path, _CONTROL)
    output = tmp_path / "block.spice"

    report = run_netlist(schematic, str(output), block=True)

    assert report["status"] == "generated"
    assert "SKIPPING |  |" in report["diagnostics"]["stderr"]
    assert ".param gain=7" in output.read_text(encoding="utf-8").splitlines()


_GENERATED_CHILD = (
    _HEADER
    + "C {devices/iopin.sym} 0 0 0 0 {name=p1 lab=A}\n"
    + "C {devices/res.sym} 0 90 0 0 {name=R1 value=1k}\n"
)
_GENERATOR = (
    '#!/usr/bin/env python3\nCELL = "devices/res.sym"\nattrs = {}\n'
    + f"print({_GENERATED_CHILD!r})\n"
)


@pytest.mark.parametrize(
    "program",
    [_GENERATOR, "COLUMNS=1\noptions='{}'\ncat child.sch\n"],
    ids=["python-shebang", "shell-without-shebang"],
)
def test_generator_source_named_in_deck_is_skipped(tmp_path, program):
    schematic = _schematic(tmp_path, _HEADER)
    generator = _schematic(tmp_path, program, "gen.sch")
    Path(generator).chmod(0o755)
    (tmp_path / "block.spice").write_text(f"** sch_path: {generator}\n")
    check_no_empty_symbol_reference(schematic, str(tmp_path), ["block.spice"])


def test_an_executable_child_with_a_version_record_is_still_a_schematic(tmp_path):
    """An executable child is a schematic when it starts with the version
    record every schematic xschem saves has. One without it is a generator
    to every gate that reads the schematics, as
    ``test_netlist_schematic_records_sources.py`` states."""
    schematic = _schematic(tmp_path, _HEADER)
    child = _schematic(tmp_path, _HEADER + "# comment\n\n" + _M1, "child.data")
    Path(child).chmod(0o755)
    (tmp_path / "block.spice").write_text(f"** sch_path: {child}\n")
    with pytest.raises(NetlistError) as excinfo:
        check_no_empty_symbol_reference(schematic, str(tmp_path), ["block.spice"])
    assert excinfo.value.details["empty_symbol_references"] == [
        {"schematic": child, "line": 9, "record": _M1}
    ]


def test_real_xschem_keeps_the_generated_child(tmp_path, stock_library):
    (tmp_path / "child.sch").write_text(
        _HEADER + "C {devices/iopin.sym} 0 0 0 0 {name=p1 lab=A}\n"
    )
    (tmp_path / "gen.py").write_text(_GENERATOR)
    (tmp_path / "gen.py").chmod(0o755)
    (tmp_path / "child.sym").write_text(
        _HEADER.replace(
            "K {}",
            'K {type=subcircuit format="@name @pinlist @symname" template="name=x1"}',
        )
        + "B 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n"
    )
    schematic = _schematic(
        tmp_path, _HEADER + "C {child.sym} 0 0 0 0 {name=x1 schematic=gen.py(1)}\n"
    )
    output = tmp_path / "block.spice"

    rcfile = tmp_path / "xschemrc"
    rcfile.write_text(f"set XSCHEM_LIBRARY_PATH {{{tmp_path}}}\n")
    report = run_netlist(schematic, str(output), rcfile=str(rcfile))

    assert report["status"] == "generated"
    deck = output.read_text()
    assert f"** sch_path: {tmp_path}/gen.py" in deck
    assert ".subckt gen_py_1 A" in deck
    assert "R1 net1 net2 1k" in deck

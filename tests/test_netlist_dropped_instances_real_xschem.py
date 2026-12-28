"""``klt netlist`` against real xschem, for an instance record that lacks
placement fields (issue #10552).

The live half of ``test_netlist_dropped_instances.py``: the issue's fixture
and command, a hierarchy, and every row of that module's ``_RECORDS`` table
run through xschem itself. Each case skips where xschem or its stock
``devices/`` library is not installed.
"""

# ruff: noqa: F811  (a fixture imported from a sibling test module)

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import netlist as netlist_module
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from test_netlist_dropped_instances import (
    _ATTRS,
    _FOUR_FIELDS,
    _HEADER,
    _RECORDS,
    _SYM,
    _TWO_FIELDS,
    _WARNING,
    _error,
    _netlist_argv,
    _schematic,
)
from test_netlist_stock_library import stock_library  # noqa: F401  (a fixture)


@pytest.fixture
def real(tmp_path, stock_library) -> dict[str, str]:
    """``run_netlist`` arguments for real xschem with an empty rc file, as
    in the issue's command. Skips where xschem or its stock devices are
    missing."""
    needed = ("code_shown.sym", "title.sym", "iopin.sym")
    if not all((stock_library / "devices" / name).is_file() for name in needed):
        pytest.skip(f"this xschem install lacks one of {needed}")
    rcfile = tmp_path / "rc"
    rcfile.write_text("", encoding="utf-8")
    return {"rcfile": str(rcfile)}


def test_real_xschem_drops_the_instance_and_the_run_now_fails(
    tmp_path, real, monkeypatch, capsys
):
    """The issue's fixture and command. Without the gate the run reports
    ``generated`` and ``--check`` then reports ``match``; with it, both fail
    and the deck already at the output path keeps its bytes."""
    schematic = _schematic(tmp_path, _HEADER + _TWO_FIELDS + "\n")
    output = tmp_path / "block.spice"
    argv = _netlist_argv(schematic, output, "--rcfile", real["rcfile"])

    assert main(argv) == 1
    error = _error(capsys)
    assert error["code"] == "incomplete_instance_record"
    assert error["incomplete_instance_records"] == [
        {"schematic": schematic, "line": 7, "record": _TWO_FIELDS}
    ]
    assert error["xschem_warning_count"] == 1
    assert not output.exists()

    with monkeypatch.context() as before:
        before.setattr(netlist_module, "check_no_dropped_instance", lambda *_: None)
        written = run_netlist(schematic, str(output), block=True, **real)
        matched = run_netlist(schematic, str(output), block=True, check=True, **real)
    assert written["status"] == "generated"
    assert _WARNING in written["diagnostics"]["stderr"]
    assert matched["status"] == "match"
    incomplete = output.read_bytes()
    assert b".param gain=7" not in incomplete

    assert main([*argv, "--check"]) == 1
    assert _error(capsys)["code"] == "incomplete_instance_record"
    assert output.read_bytes() == incomplete


def test_real_xschem_netlists_the_record_with_all_four_fields(tmp_path, real):
    schematic = _schematic(tmp_path, _HEADER + _FOUR_FIELDS + "\n")
    output = tmp_path / "block.spice"

    payload = run_netlist(schematic, str(output), block=True, **real)

    assert payload["status"] == "generated"
    assert _WARNING not in payload["diagnostics"]["stderr"].splitlines()
    assert ".param gain=7" in output.read_text(encoding="utf-8").splitlines()


def _ungated_stderr(monkeypatch, schematic: str, output: Path, real) -> list[str]:
    """xschem's stderr lines for ``schematic``, from a run without the gate."""
    with monkeypatch.context() as ungated:
        ungated.setattr(netlist_module, "check_no_dropped_instance", lambda *_: None)
        payload = run_netlist(schematic, str(output), block=True, **real)
    return payload["diagnostics"]["stderr"].splitlines()


def test_real_xschem_warns_on_the_line_an_rc_file_left_open(
    tmp_path, real, monkeypatch
):
    """An rc file that leaves text on stderr with no newline. xschem prints
    its warning on that same line, and the run fails as it does without the
    text."""
    Path(real["rcfile"]).write_text(
        'puts -nonewline stderr "loading my rc"; flush stderr\n', encoding="utf-8"
    )
    schematic = _schematic(tmp_path, _HEADER + _TWO_FIELDS + "\n")
    output = tmp_path / "block.spice"
    stderr = _ungated_stderr(monkeypatch, schematic, tmp_path / "probe.spice", real)
    assert "loading my rc" + _WARNING in stderr
    assert _WARNING not in stderr

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), block=True, **real)

    assert excinfo.value.details == {
        "incomplete_instance_records": [
            {"schematic": schematic, "line": 7, "record": _TWO_FIELDS}
        ],
        "incomplete_instance_record_count": 1,
        "xschem_warning_count": 1,
    }
    assert not output.exists()


@pytest.mark.parametrize("row", list(_RECORDS))
def test_real_xschem_drops_the_records_the_scan_names(tmp_path, real, row):
    """Every row of ``_RECORDS`` against xschem itself: it warns once for
    each record the scan names, and for no other."""
    records, dropped_lines = _RECORDS[row]
    schematic = _schematic(tmp_path, _HEADER + records)
    output = tmp_path / "block.spice"

    if row == "wire-with-three-fields":
        # No instance is dropped, but the wire gate refuses the wire (#10559).
        with pytest.raises(NetlistError) as excinfo:
            run_netlist(schematic, str(output), block=True, **real)
        assert excinfo.value.code == "incomplete_wire_record"
        assert not output.exists()
        return
    if not dropped_lines:
        payload = run_netlist(schematic, str(output), block=True, **real)
        assert _WARNING not in payload["diagnostics"]["stderr"].splitlines()
        return
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), block=True, **real)

    details = excinfo.value.details
    assert details["xschem_warning_count"] == len(dropped_lines)
    assert [
        found["line"] for found in details["incomplete_instance_records"]
    ] == dropped_lines
    assert not output.exists()


@pytest.mark.parametrize("coordinate", ["1e", "1e+", "1e-"])
def test_real_xschem_incomplete_exponent(tmp_path, real, monkeypatch, coordinate):
    record = f"{_SYM} {coordinate} 0 0 0 {_ATTRS}"
    schematic = _schematic(tmp_path, _HEADER + record + "\n")
    output = tmp_path / "block.spice"
    with monkeypatch.context() as probe:
        probe.setattr(netlist_module, "check_no_dropped_instance", lambda *_: None)
        result = run_netlist(
            schematic, str(tmp_path / "probe.spice"), block=True, **real
        )

    if _WARNING in result["diagnostics"]["stderr"].splitlines():
        with pytest.raises(NetlistError) as excinfo:
            run_netlist(schematic, str(output), block=True, **real)
        assert excinfo.value.details["incomplete_instance_records"] == [
            {"schematic": schematic, "line": 7, "record": record}
        ]
        assert not output.exists()
    else:
        run_netlist(schematic, str(output), block=True, **real)
        assert ".param gain=7" in output.read_text().splitlines()


@pytest.fixture
def child_symbol(tmp_path, real):
    _schematic(
        tmp_path,
        "v {xschem version=3.4.7 file_version=1.2}\nG {}\n"
        'K {type=subcircuit\nformat="@name @pinlist @symname"\ntemplate="name=x1"}\n'
        "V {}\nS {}\nE {}\nB 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n",
        "child.sym",
    )
    Path(real["rcfile"]).write_text(
        f"set XSCHEM_LIBRARY_PATH {{{tmp_path}}}\n", encoding="utf-8"
    )


@pytest.mark.parametrize("bad_in_generator", [True, False])
def test_real_xschem_generated_schematic_has_no_source_line(
    tmp_path, real, child_symbol, bad_in_generator
):
    child = _HEADER + "C {devices/iopin.sym} 0 0 0 0 {name=p1 lab=A}\n"
    _schematic(tmp_path, child, "child.sch")
    generated = child + (_TWO_FIELDS if bad_in_generator else _FOUR_FIELDS)
    generator = tmp_path / "gen.py"
    generator.write_text(
        '#!/usr/bin/env python3\nCELL = "devices/res.sym"\nattrs = {}\n'
        f"print({generated!r})\n"
    )
    generator.chmod(0o755)
    top = _HEADER + "C {child.sym} 0 0 0 0 {name=x1 schematic=gen.py(1)}\n"
    schematic = _schematic(
        tmp_path, top if bad_in_generator else top + _TWO_FIELDS + "\n"
    )
    output = tmp_path / "block.spice"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), block=True, **real)

    expected = (
        []
        if bad_in_generator
        else [{"schematic": schematic, "line": 8, "record": _TWO_FIELDS}]
    )
    assert excinfo.value.details == {
        "incomplete_instance_records": expected,
        "incomplete_instance_record_count": len(expected),
        "xschem_warning_count": 1,
    }
    fixed_in_generator = "A record in generator output is fixed in the generator."
    if bad_in_generator:
        # The sheets klt read (the top one and child.sym's own), then the
        # generator whose output it cannot read.
        assert f"klt found no such record in {schematic}, " in str(excinfo.value)
        assert f". Check the generator output for {generator}. " in str(excinfo.value)
        assert str(excinfo.value).endswith(fixed_in_generator)
    else:
        assert "generator output" not in str(excinfo.value)
    assert not output.exists()


def test_real_xschem_warns_on_the_line_a_generator_left_open(
    tmp_path, real, child_symbol, monkeypatch
):
    """A generator that writes progress text to stderr with no newline, and
    prints a schematic with an incomplete record. xschem's warning follows
    the generator's text on the same line."""
    child = _HEADER + "C {devices/iopin.sym} 0 0 0 0 {name=p1 lab=A}\n"
    _schematic(tmp_path, child, "child.sch")
    generator = tmp_path / "gen.py"
    generator.write_text(
        "#!/usr/bin/env python3\nimport sys\n"
        'sys.stderr.write("generating...")\n'
        f"print({child + _TWO_FIELDS!r})\n"
    )
    generator.chmod(0o755)
    schematic = _schematic(
        tmp_path, _HEADER + "C {child.sym} 0 0 0 0 {name=x1 schematic=gen.py(1)}\n"
    )
    output = tmp_path / "block.spice"
    stderr = _ungated_stderr(monkeypatch, schematic, tmp_path / "probe.spice", real)
    assert "generating..." + _WARNING in stderr
    assert _WARNING not in stderr

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), block=True, **real)

    assert excinfo.value.details == {
        "incomplete_instance_records": [],
        "incomplete_instance_record_count": 0,
        "xschem_warning_count": 1,
    }
    assert f"Check the generator output for {generator}. " in str(excinfo.value)
    assert not output.exists()


def test_real_xschem_drops_a_record_in_a_subcircuit_schematic(
    tmp_path, real, child_symbol
):
    """A hierarchy whose child schematic holds the record: xschem warns once
    though the child is used twice, and the error names the child's line."""
    child = _schematic(
        tmp_path,
        _HEADER
        + "C {devices/iopin.sym} 0 0 0 0 {name=p1 lab=A}\n"
        + _TWO_FIELDS
        + "\n",
        "child.sch",
    )
    schematic = _schematic(
        tmp_path,
        _HEADER
        + "C {child.sym} 0 0 0 0 {name=x1}\nC {child.sym} 100 0 0 0 {name=x2}\n",
    )

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(tmp_path / "block.spice"), block=True, **real)

    assert excinfo.value.details == {
        "incomplete_instance_records": [
            {"schematic": child, "line": 8, "record": _TWO_FIELDS}
        ],
        "incomplete_instance_record_count": 1,
        "xschem_warning_count": 1,
    }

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
    _FOUR_FIELDS,
    _HEADER,
    _RECORDS,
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
    assert _WARNING not in payload["diagnostics"]["stderr"]
    assert ".param gain=7" in output.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    "records, dropped_lines", _RECORDS.values(), ids=list(_RECORDS)
)
def test_real_xschem_drops_the_records_the_scan_names(
    tmp_path, real, records, dropped_lines
):
    """Every row of ``_RECORDS`` against xschem itself: it warns once for
    each record the scan names, and for no other."""
    schematic = _schematic(tmp_path, _HEADER + records)
    output = tmp_path / "block.spice"

    if not dropped_lines:
        payload = run_netlist(schematic, str(output), block=True, **real)
        assert _WARNING not in payload["diagnostics"]["stderr"]
        return
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(schematic, str(output), block=True, **real)

    details = excinfo.value.details
    assert details["xschem_warning_count"] == len(dropped_lines)
    assert [
        found["line"] for found in details["incomplete_instance_records"]
    ] == dropped_lines
    assert not output.exists()


def test_real_xschem_drops_a_record_in_a_subcircuit_schematic(tmp_path, real):
    """A hierarchy whose child schematic holds the record: xschem warns once
    though the child is used twice, and the error names the child's line."""
    _schematic(
        tmp_path,
        "v {xschem version=3.4.7 file_version=1.2}\nG {}\n"
        'K {type=subcircuit\nformat="@name @pinlist @symname"\ntemplate="name=x1"}\n'
        "V {}\nS {}\nE {}\nB 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n",
        "child.sym",
    )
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

    # ``child.sym`` resolves through the rc file; klt appends the stock library.
    Path(real["rcfile"]).write_text(
        f"set XSCHEM_LIBRARY_PATH {{{tmp_path}}}\n", encoding="utf-8"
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

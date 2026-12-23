"""Loaded-symbol reports and missing-child diagnostics from the local netlist export."""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_symbol_content import (
    EMPTY_SYMBOL_CODE,
    MISSING_SCHEMATIC_CODE,
    check_no_missing_schematic,
    check_symbol_content,
    symbol_probe,
)
from test_netlist import (  # noqa: F401  (fixtures imported from the sibling module)
    _STUB_PREAMBLE,
    _write_stub,
    argv_log,
)

_HEADER = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
_GOOD_SYM = (
    "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {type=nmos\n"
    'format="@name @pinlist @model L=@L W=@W m=@m"\n'
    'template="name=M1 model=nfet_03v3 L=0.5u W=2u m=1"}\nV {}\nS {}\nE {}\n'
    "B 5 17.5 -32.5 22.5 -27.5 {name=D dir=inout}\n"
    "B 5 -22.5 -2.5 -17.5 2.5 {name=G dir=in}\n"
    "B 5 17.5 27.5 22.5 32.5 {name=S dir=inout}\n"
    "B 5 17.5 -2.5 22.5 2.5 {name=B dir=in}\n"
)
_CHILD_SYM = (
    "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {type=subcircuit\n"
    'format="@name @pinlist @symname"\ntemplate="name=x1"}\nV {}\nS {}\nE {}\n'
    "B 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n"
)
_FMT = 'format="@name @pinlist @model L=@L W=@W m=@m"'
_INSTANCE = "C {{{sym}}} 0 0 0 0 {{name=M1 model=nfet_03v3 L=0.5u W=2u m=3{fmt}}}"
_GOOD_CARD = "M1 net1 net2 net3 net4 nfet_03v3 L=0.5u W=2u m=3"
_SHORT_CARD = "M1 nfet_03v3 L=0.5u W=2u m=3"
_LOAD_FAILURE = "load_schematic(): unable to open file: {path}, ffname={path}"

#: Writes the deck the test chose, and whatever it chose for stderr.
_STUB_DECK_WITH_STDERR = (
    _STUB_PREAMBLE
    + r"""
if [ -n "$EMPTY_SYMBOL" ]; then
    mkdir -p "$out_dir/.klt"
    printf 'M1\000%s' "$EMPTY_SYMBOL" > "$out_dir/.klt/empty-symbol"
fi
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
if [ -n "$NETLIST_STDERR" ]; then printf '%s\n' "$NETLIST_STDERR" >&2; fi
exit 1
"""
)


def _sheet(directory: Path, *instances: str, name: str = "top.sch") -> Path:
    path = directory / name
    path.write_text(_HEADER + "\n".join(instances) + "\n", encoding="utf-8")
    return path


def _executable(path: Path, text: str = "#!/bin/sh\nexit 1\n") -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _stub_run(
    tmp_path,
    monkeypatch,
    deck: str,
    stderr: str = "",
    *,
    empty_symbol: str = "",
    **kwargs,
):
    monkeypatch.setenv("EMPTY_SYMBOL", empty_symbol)
    monkeypatch.setenv("NETLIST_BODY", deck)
    monkeypatch.setenv("NETLIST_STDERR", stderr)
    binary = _write_stub(tmp_path, _STUB_DECK_WITH_STDERR)
    sheet = _sheet(tmp_path)
    return sheet, dict(xschem_binary=binary, **kwargs)


def test_run_netlist_refuses_before_writing(tmp_path, argv_log, monkeypatch):
    sheet, kwargs = _stub_run(
        tmp_path, monkeypatch, _SHORT_CARD, empty_symbol="gen_fail.sh(1)"
    )
    output = tmp_path / "top.spice"
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(str(sheet), str(output), **kwargs)
    assert excinfo.value.code == EMPTY_SYMBOL_CODE
    assert not output.exists()


@pytest.mark.parametrize(
    ("empty_symbol", "deck", "stderr", "code"),
    [
        pytest.param(
            "gen_fail.sh(1)",
            f".subckt top\n{_SHORT_CARD}\n.ends\n",
            "",
            EMPTY_SYMBOL_CODE,
            id="card-without-terminals",
        ),
        pytest.param(
            "",
            ".subckt top\nx1 net1 child\n.ends\n"
            "** sch_path: /design/child.sch\n.subckt child A\n.ends\n",
            _LOAD_FAILURE.format(path="/design/child.sch"),
            MISSING_SCHEMATIC_CODE,
            id="missing-child",
        ),
    ],
)
def test_check_reports_the_error_and_leaves_the_file_alone(
    tmp_path, argv_log, monkeypatch, empty_symbol, deck, stderr, code
):
    """The wrong deck is already committed at the output path (what ``main``
    wrote): ``--check`` must not certify it as a ``match``."""
    sheet, kwargs = _stub_run(
        tmp_path, monkeypatch, deck, stderr, empty_symbol=empty_symbol, block=True
    )
    output = tmp_path / "top.spice"
    output.write_bytes(deck.encode())
    before = output.read_bytes()
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(str(sheet), str(output), check=True, **kwargs)
    assert excinfo.value.code == code
    assert output.read_bytes() == before


def test_report_preserves_names_and_bounds_the_message(tmp_path):
    report = tmp_path / ".klt/empty-symbol"
    report.parent.mkdir()
    name = "M" * 3000
    ref = "gen(α β)"
    report.write_text(f"{name}\0{ref}", encoding="utf-8")
    with pytest.raises(NetlistError) as err:
        check_symbol_content(str(tmp_path))
    assert err.value.details == {"instance": name, "symbol": ref}
    assert len(str(err.value)) < 500


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_missing_diagnostic_matches_only_a_called_empty_definition(tmp_path, stream):
    # A good redirect can coexist with an unused default at a missing path.
    # A bad redirect can give *two different names* the same missing path.
    diagnostics = (
        "prefix" + _LOAD_FAILURE.format(path="/a/child.sch") + "\n" + "z" * 8192
    )
    args = (diagnostics, "") if stream == "stdout" else ("", diagnostics)
    top = (
        b".control\nx1 A child\n.endc\n* x2 A child\n"
        b"** sch_path: /a/other.sch\n.subckt other A\nR1 A 0 1k\n.ends\n"
        b"** sch_path: /a/child.sch\n.subckt child A\n.ends\n"
    )
    sibling = tmp_path / "sibling.spice"
    sibling.write_text(
        "** sch_path: /a/child.sch\n.subckt ALIAS A\n* comment\n.ends\n",
        encoding="utf-8",
    )
    top_file = tmp_path / "top.spice"
    names = [top_file.name, sibling.name]
    top_file.write_bytes(top + b"X1 A other\n")
    check_no_missing_schematic(*args, str(tmp_path), names)
    top_file.write_bytes(top + b"X1 A\n+ alias params: gain = 7\n")
    with pytest.raises(NetlistError) as err:
        check_no_missing_schematic(*args, str(tmp_path), names)
    assert err.value.details == {"schematic": "/a/child.sch"}


@pytest.mark.parametrize(
    ("deck", "stderr"),
    [
        pytest.param("* x1 - lost IS MISSING !!!!", "", id="marker"),
        pytest.param(
            f".subckt top\n{_SHORT_CARD}\n.ends\n",
            "l_s_d(): Symbol not found: lost.sym\n",
            id="stderr-report",
        ),
    ],
)
def test_unresolved_symbol_precedes_loaded_symbol_error(
    tmp_path, argv_log, monkeypatch, deck, stderr
):
    sheet, kwargs = _stub_run(
        tmp_path, monkeypatch, deck, stderr, empty_symbol="gen_fail.sh(1)"
    )
    with pytest.raises(NetlistError) as exc:
        run_netlist(str(sheet), str(tmp_path / "t.spice"), **kwargs)
    assert exc.value.code == "unresolved_symbol"


@pytest.mark.parametrize(
    ("kind", "refused"),
    [
        ("empty", True),
        ("pins", False),
        ("drawing", False),
        ("logo", False),
        ("ignored", False),
        ("properties", False),
    ],
)
def test_probe_with_loaded_instances_without_xschem(tmp_path, kind, refused):
    """Exercise the startup hook in CI with Tcl's real trace and file I/O."""
    tcl = shutil.which("tclsh")
    if tcl is None:
        pytest.skip("tclsh is unavailable")
    harness = tmp_path / "loaded.tcl"
    harness.write_text(
        symbol_probe(str(tmp_path))
        + r"""
set kind [lindex $argv 0]
set netlist_dir .
proc xschem {args} {
    global kind
    switch -- $args {
        {get instances} {return 1}
        {getprop instance_notcl 0 cell::type} {
            return [expr {$kind eq "logo" ? "logo" : ""}]
        }
        {getprop instance_notcl 0 spice_ignore} {
            return [expr {$kind eq "ignored" ? "true" : ""}]
        }
        {instance_pins 0} {return [expr {$kind eq "pins" ? "A" : ""}]}
        {instance_bbox 0} {
            if {$kind eq "drawing"} {return {Instance: 0 0 0 5 Symbol: 0 0 0 5}}
            return {Instance: 0 0 0 0 Symbol: 0 0 0 0}
        }
        {getprop instance_notcl 0 cell::name} {return gen(1)}
        {getprop symbol gen(1)} {
            return [expr {$kind eq "properties" ? "format=custom" : ""}]
        }
        {getprop instance_notcl 0 name} {return M1}
        default {error "Unexpected xschem call: $args"}
    }
}
proc set_netlist_dir {mode} {return $::netlist_dir}
set_netlist_dir 2
set_netlist_dir 0
""",
        encoding="utf-8",
    )
    subprocess.run([tcl, str(harness), kind], check=True)
    if refused:
        with pytest.raises(NetlistError) as exc:
            check_symbol_content(str(tmp_path))
        assert exc.value.details == {"instance": "M1", "symbol": "gen(1)"}
    else:
        check_symbol_content(str(tmp_path))


def test_unreadable_split_deck_prevents_checking_the_hierarchy(tmp_path):
    with pytest.raises(NetlistError, match="Could not check sub.spice"):
        check_no_missing_schematic(
            "", _LOAD_FAILURE.format(path="child.sch"), str(tmp_path), ["sub.spice"]
        )

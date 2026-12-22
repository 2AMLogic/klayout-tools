"""A custom instance format can hide xschem's missing-symbol SPICE marker."""

import json
import shutil

import pytest

from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_diagnostics import DIAGNOSTICS_TAIL_BYTES
from test_netlist import _STUB_PREAMBLE, _write_schematic, _write_stub
from test_netlist_stock_library import stock_library  # noqa: F401 (pytest fixture)

_MISSING = "no_such_lib/nfet_03v3.sym"
_HEAD = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"


@pytest.mark.parametrize("check", [False, True], ids=["generate", "check"])
def test_cli_rejects_symbol_diagnostic_before_the_stderr_tail(
    tmp_path, monkeypatch, capsys, check
):
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.log"))
    monkeypatch.setenv("NETLIST_BODY", "M1 nfet_03v3 L=0.5u W=2u m=3\n.end")
    monkeypatch.setenv(
        "STUB_STDERR",
        f"l_s_d(): Symbol not found: {_MISSING}\n" + "x" * DIAGNOSTICS_TAIL_BYTES,
    )
    binary = _write_stub(
        tmp_path,
        _STUB_PREAMBLE
        + 'echo "$STUB_STDERR" >&2\n'
        + 'echo "$NETLIST_BODY" > "$out_dir/$stem.spice"\n',
    )
    rc = tmp_path / "xschemrc"
    rc.touch()
    output = tmp_path / "block.spice"
    args = [
        "netlist",
        _write_schematic(tmp_path),
        "-o",
        str(output),
        "--rcfile",
        str(rc),
        "--xschem-binary",
        binary,
        "--backend",
        "local",
        "--block",
        "--format",
        "json",
    ]
    if check:
        output.write_bytes(b"* committed\n")
        args.append("--check")

    assert main(args) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "unresolved_symbol"
    for detail in (_MISSING, f"--rcfile {rc}", "PDK_ROOT=", "PDK="):
        assert detail in error["message"]
    if check:
        assert output.read_bytes() == b"* committed\n"
    else:
        assert not output.exists()


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
@pytest.mark.parametrize("pins", ["@pinlist", "@@D @@G @@S @@B", None])
def test_real_xschem_unresolved_symbol(tmp_path, pins):
    fmt = f' format="@name {pins} @model L=@L W=@W m=@m"' if pins else ""
    schematic = tmp_path / "block.sch"
    schematic.write_text(
        _HEAD
        + f"C {{{_MISSING}}} 0 0 0 0 {{name=M1 model=nfet_03v3 L=0.5u W=2u m=3{fmt}}}\n"
    )
    rc = tmp_path / "xschemrc"
    rc.write_text("set XSCHEM_LIBRARY_PATH {}\n")
    output = tmp_path / "block.spice"
    with pytest.raises(NetlistError) as exc:
        run_netlist(str(schematic), str(output), rcfile=str(rc), block=True)
    assert exc.value.code == "unresolved_symbol"
    assert (_MISSING if pins else "IS MISSING") in str(exc.value)
    assert not output.exists()


@pytest.mark.usefixtures("stock_library")
def test_real_xschem_resolves_formatted_and_pinless_devices(tmp_path):
    schematic = tmp_path / "block.sch"
    schematic.write_text(
        _HEAD + "C {devices/res.sym} 0 0 0 0 {name=R1 value=1k "
        'format="@name @pinlist @value"}\n'
        + 'C {devices/code_shown.sym} 100 0 0 0 {name=s1 value=".param vdd=3.3"}\n'
    )
    rc = tmp_path / "xschemrc"
    rc.write_text("set XSCHEM_LIBRARY_PATH {}\n")
    output = tmp_path / "block.spice"
    report = run_netlist(str(schematic), str(output), rcfile=str(rc), block=True)
    assert report["status"] == "generated"
    cards = output.read_text().splitlines()
    assert "R1 net1 net2 1k" in cards
    assert ".param vdd=3.3" in cards

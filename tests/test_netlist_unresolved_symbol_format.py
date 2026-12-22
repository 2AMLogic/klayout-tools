"""A custom instance format can hide xschem's missing-symbol SPICE marker."""

import json
import shutil

import pytest

from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_diagnostics import DIAGNOSTICS_TAIL_BYTES
from klayout_tools.netlist_xschem import _build_argv, _launch_xschem
from test_netlist import _STUB_PREAMBLE, _write_schematic, _write_stub
from test_netlist_stock_library import stock_library  # noqa: F401 (pytest fixture)

_MISSING = "no_such_lib/nfet_03v3.sym"
#: xschem's report up to the symbol name, which can be empty.
_REPORT = "l_s_d(): Symbol not found: "
#: What the message says when no report names a symbol.
_NO_NAME = "printed no name"
_HEAD = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
#: A two-pin device: pins at (0, -30) and (0, 30), like ``devices/res.sym``.
_TWO_PIN_SYMBOL = (
    "v {xschem version=3.4.7 file_version=1.2}\nG {}\n"
    'K {type=resistor\nformat="@name @pinlist @value"\ntemplate="name=R1 value=1k"}\n'
    "V {}\nS {}\nE {}\n"
    "B 5 -2.5 -32.5 2.5 -27.5 {name=P dir=inout}\n"
    "B 5 -2.5 27.5 2.5 32.5 {name=M dir=inout}\n"
)


def _assert_true_for_an_ignored_instance(message: str) -> None:
    """The stderr-path message must hold when xschem netlists no such instance."""
    assert "could not load" in message
    assert "spice_ignore" in message
    assert "could not netlist the instance" not in message
    assert "the netlist has an unresolved symbol" not in message


def _refusal_message(tmp_path, monkeypatch, capsys, stderr: str, check: bool) -> str:
    """Run the CLI on a stub xschem that prints ``stderr`` and writes a card
    with no terminals. Assert that the run is refused and return the message.
    """
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv.log"))
    monkeypatch.setenv("NETLIST_BODY", "M1 nfet_03v3 L=0.5u W=2u m=3\n.end")
    monkeypatch.setenv("STUB_STDERR", stderr)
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
    for detail in (f"--rcfile {rc}", "PDK_ROOT=", "PDK="):
        assert detail in error["message"]
    _assert_true_for_an_ignored_instance(error["message"])
    if check:
        assert output.read_bytes() == b"* committed\n"
    else:
        assert not output.exists()
    return error["message"]


@pytest.mark.parametrize("check", [False, True], ids=["generate", "check"])
@pytest.mark.parametrize(
    "report",
    [
        f"generating{_REPORT}",
        "generatingl_s_d(): unable to open file to read schematic: ",
    ],
    ids=["symbol-not-found", "schematic-read"],
)
def test_cli_rejects_symbol_diagnostic_before_the_stderr_tail(
    tmp_path, monkeypatch, capsys, check, report
):
    # A generator wrote to stderr without a trailing newline before xschem.
    stderr = f"{report}{_MISSING}\n" + "x" * DIAGNOSTICS_TAIL_BYTES
    message = _refusal_message(tmp_path, monkeypatch, capsys, stderr, check)
    assert f"could not load {_MISSING!r}" in message
    assert _NO_NAME not in message


@pytest.mark.parametrize("name", ["", " "], ids=["empty", "space"])
@pytest.mark.parametrize("check", [False, True], ids=["generate", "check"])
def test_cli_rejects_symbol_diagnostic_without_a_name(
    tmp_path, monkeypatch, capsys, name, check
):
    """xschem prints the report three times, here with no symbol name in it."""
    stderr = f"{_REPORT}{name}\n" * 3
    message = _refusal_message(tmp_path, monkeypatch, capsys, stderr, check)
    assert _NO_NAME in message
    assert f"could not load {name!r}" not in message


def test_cli_names_the_symbol_reported_after_a_nameless_one(
    tmp_path, monkeypatch, capsys
):
    stderr = f"{_REPORT}\n{_REPORT}{_MISSING}\n"
    message = _refusal_message(tmp_path, monkeypatch, capsys, stderr, False)
    assert f"could not load {_MISSING!r}" in message
    assert _NO_NAME not in message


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


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
@pytest.mark.parametrize(
    "fmt", ["", ' format="@name @pinlist @model"'], ids=["no-format", "format"]
)
@pytest.mark.parametrize("check", [False, True], ids=["generate", "check"])
def test_real_xschem_ignored_instance_still_fails(tmp_path, fmt, check):
    """xschem reports the symbol of an ignored instance in the same words."""
    schematic = tmp_path / "block.sch"
    properties = f"name=M1 model=nfet_03v3 spice_ignore=true{fmt}"
    schematic.write_text(_HEAD + f"C {{{_MISSING}}} 0 0 0 0 {{{properties}}}\n")
    rc = tmp_path / "xschemrc"
    rc.write_text("set XSCHEM_LIBRARY_PATH {}\n")
    output = tmp_path / "block.spice"
    if check:
        output.write_bytes(b"* committed\n")
    with pytest.raises(NetlistError) as exc:
        run_netlist(
            str(schematic), str(output), rcfile=str(rc), block=True, check=check
        )
    assert exc.value.code == "unresolved_symbol"
    assert _MISSING in str(exc.value)
    _assert_true_for_an_ignored_instance(str(exc.value))
    if check:
        assert output.read_bytes() == b"* committed\n"
    else:
        assert not output.exists()


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
@pytest.mark.parametrize(
    "reference",
    ["@lib/nfet_03v3.sym", "@model.sym", "@sym", f"\n{_MISSING}"],
    ids=["token-path", "token-suffix", "token", "line-break"],
)
@pytest.mark.parametrize("check", [False, True], ids=["generate", "check"])
def test_real_xschem_nameless_report_still_fails(tmp_path, reference, check):
    """xschem reports these references without a symbol name.

    Each gives the card with no terminals. The instance sets ``lib`` and
    ``model``, and xschem still prints no name for ``@lib/...`` or
    ``@model.sym``.
    """
    schematic = tmp_path / "block.sch"
    properties = (
        "name=M1 model=nfet_03v3 lib=no_such_lib L=0.5u W=2u m=3 "
        'format="@name @pinlist @model L=@L W=@W m=@m"'
    )
    schematic.write_text(_HEAD + f"C {{{reference}}} 0 0 0 0 {{{properties}}}\n")
    rc = tmp_path / "xschemrc"
    rc.write_text("set XSCHEM_LIBRARY_PATH {}\n")
    output = tmp_path / "block.spice"
    if check:
        output.write_bytes(b"* committed\n")
    with pytest.raises(NetlistError) as exc:
        run_netlist(
            str(schematic), str(output), rcfile=str(rc), block=True, check=check
        )
    assert exc.value.code == "unresolved_symbol"
    assert _NO_NAME in str(exc.value)
    _assert_true_for_an_ignored_instance(str(exc.value))
    if check:
        assert output.read_bytes() == b"* committed\n"
    else:
        assert not output.exists()


def _resistor_nodes(schematic, rc, work_dir) -> dict[str, set[str]]:
    """``{name: nodes}`` of the R cards xschem writes, before any klt gate."""
    work_dir.mkdir()
    argv = _build_argv(
        xschem_binary="xschem",
        schematic=str(schematic),
        work_dir=str(work_dir),
        rcfile=str(rc),
    )
    _launch_xschem(argv, 60.0)
    cards = (work_dir / f"{schematic.stem}.spice").read_text().splitlines()
    return {
        card.split()[0]: set(card.split()[1:3]) for card in cards if card[:1] == "R"
    }


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
@pytest.mark.parametrize("mode", ["true", "open", "short"])
def test_real_xschem_missing_symbol_changes_a_shorted_instance(tmp_path, mode):
    """Why an ignored instance counts: ``short`` needs the symbol's pins.

    R1, R2 and R3 are in series and R2 is ignored. With R2's symbol loaded,
    ``spice_ignore=short`` joins R1 to R3. With it missing, xschem writes R1
    and R3 unconnected and no marker.
    """
    for library in ("always/parts", "optional/extra"):
        (tmp_path / library).mkdir(parents=True)
        (tmp_path / library / "res2.sym").write_text(_TWO_PIN_SYMBOL)
    schematic = tmp_path / "series.sch"
    schematic.write_text(
        _HEAD
        + "N 0 30 0 70 {}\nN 0 130 0 170 {}\n"
        + "C {parts/res2.sym} 0 0 0 0 {name=R1 value=1k}\n"
        + f"C {{extra/res2.sym}} 0 100 0 0 {{name=R2 value=2k spice_ignore={mode}}}\n"
        + "C {parts/res2.sym} 0 200 0 0 {name=R3 value=3k}\n"
    )
    loaded = tmp_path / "rc_loaded"
    loaded.write_text(
        f"set XSCHEM_LIBRARY_PATH {{{tmp_path}/always:{tmp_path}/optional}}\n"
    )
    missing = tmp_path / "rc_missing"
    missing.write_text(f"set XSCHEM_LIBRARY_PATH {{{tmp_path}/always}}\n")

    with_symbol = _resistor_nodes(schematic, loaded, tmp_path / "loaded")
    without_symbol = _resistor_nodes(schematic, missing, tmp_path / "missing")
    assert set(with_symbol) == set(without_symbol) == {"R1", "R3"}
    joined = bool(with_symbol["R1"] & with_symbol["R3"])
    assert joined == (mode == "short")
    assert not without_symbol["R1"] & without_symbol["R3"]

    output = tmp_path / "series.spice"
    with pytest.raises(NetlistError) as exc:
        run_netlist(str(schematic), str(output), rcfile=str(missing))
    assert exc.value.code == "unresolved_symbol"
    assert "extra/res2.sym" in str(exc.value)
    assert not output.exists()


@pytest.mark.usefixtures("stock_library")
def test_real_xschem_missing_pin_in_a_schematic_used_as_a_symbol(tmp_path):
    top = tmp_path / "top.sch"
    top.write_text(_HEAD + "C {child.sch} 0 0 0 0 {name=x1}\n")
    child = tmp_path / "child.sch"
    primitive = _HEAD.replace(
        "K {}", 'K {type=primitive format="@name @pinlist sub" template="name=x1"}'
    )
    sheet = (
        primitive
        + "C {devices/ipin.sym} 0 0 0 0 {name=p1 lab=A}\n"
        + "C {devices/opin.sym} 100 0 0 0 {name=p2 lab=B}\n"
    )
    child.write_text(sheet)
    rc = tmp_path / "xschemrc"
    rc.write_text(f"set XSCHEM_LIBRARY_PATH {{{tmp_path}}}\n")
    output = tmp_path / "top.spice"
    run_netlist(str(top), str(output), rcfile=str(rc))
    good_deck = output.read_bytes()
    assert b"x1 net1 net2 sub" in good_deck.splitlines()

    child.write_text(sheet.replace("devices/opin.sym", "missing/opin.sym"))
    with pytest.raises(NetlistError) as exc:
        run_netlist(str(top), str(output), rcfile=str(rc))
    assert exc.value.code == "unresolved_symbol"
    assert "missing/opin.sym" in str(exc.value)
    assert output.read_bytes() == good_deck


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

"""Caller-supplied child netlists, through the local CLI and real xschem."""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_subckt import omit_black_box_definitions
from test_netlist import _write_stub
from test_netlist_empty_symbol import (
    _CHILD_SYM,
    _LOAD_FAILURE,
    _STUB_DECK_WITH_STDERR,
    _sheet,
    _stub_run,
)
from test_netlist_stock_library import stock_library  # noqa: F401  (fixture)


@pytest.mark.parametrize("split", [False, True], ids=["one-deck", "split-decks"])
def test_real_child_symbol_generate_and_check(
    tmp_path,
    monkeypatch,
    capsys,
    split,
    stock_library,  # noqa: F811
):
    monkeypatch.setenv("HOME", str(tmp_path))
    library = tmp_path / "symbols"
    library.mkdir()
    symbol = library / "child.sym"
    symbol.write_text(_CHILD_SYM + "B 5 17.5 -2.5 22.5 2.5 {name=B dir=inout}\n")
    original_symbol = symbol.read_bytes()
    rc = tmp_path / "xschemrc"
    rc.write_text(f"set split_files {int(split)}\n")
    labels = [
        "C {child.sym} 0 0 0 0 {name=x1}",
        "C {devices/lab_pin.sym} 0 0 0 0 {name=p1 lab=na}",
        "C {devices/lab_pin.sym} 20 0 0 0 {name=p2 lab=nb}",
    ]
    top = _sheet(tmp_path, *labels)
    output = tmp_path / "top.spice"
    args = [
        "netlist",
        str(top),
        "--rcfile",
        str(rc),
        "--symbol-path",
        str(library),
        "--block",
        "-o",
        str(output),
        "--format",
        "json",
    ]

    assert main(args) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "missing_schematic"
    assert "--black-box child" in error["message"]
    assert not output.exists()

    args.extend(["--black-box", "CHILD"])
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "generated"
    generated = output.read_bytes()
    assert b".subckt top\nx1 na nb child\n.ends\n" in generated
    assert b".subckt child" not in generated.lower()
    assert main([*args, "--check"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    labels[-1] = labels[-1].replace("lab=nb", "lab=nc")
    _sheet(tmp_path, *labels)
    assert main([*args, "--check"]) == 3
    drift = json.loads(capsys.readouterr().out)
    assert drift["status"] == "drifted"
    assert "+x1 na nc child" in drift["drift"]["diff"]
    assert output.read_bytes() == generated
    assert symbol.read_bytes() == original_symbol


def test_only_declared_missing_children_are_external(tmp_path, monkeypatch, capsys):
    output = tmp_path / "top.spice"
    output.write_bytes(b"previously committed\n")
    deck = (
        "**.subckt top\n"
        "X1 na nb\n* continued model and parameters\n+ child PARAMS: w = 4\n"
        "X2 nc $nd other // instance 2\n**.ends\n"
        "** sch_path: /lib/child.sch\n.subckt child A B\n.ends\n"
        "** sch_path: /lib/other.sch\n.subckt other C D\n.ends\n.end"
    )
    monkeypatch.setenv("NETLIST_BODY", deck)
    monkeypatch.setenv(
        "NETLIST_STDERR",
        "\n".join(
            _LOAD_FAILURE.format(path=f"/lib/{name}.sch") for name in ("child", "other")
        ),
    )
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv"))
    binary = _write_stub(tmp_path, _STUB_DECK_WITH_STDERR)
    args = [
        "netlist",
        str(_sheet(tmp_path)),
        "-o",
        str(output),
        "--xschem-binary",
        binary,
        "--format",
        "json",
        "--black-box",
        "Child",
    ]
    assert main(args) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert (error["code"], error["schematic"]) == (
        "missing_schematic",
        "/lib/other.sch",
    )
    assert output.read_bytes() == b"previously committed\n"

    both = [*args, "--black-box", "OTHER"]
    assert main(both) == 0
    capsys.readouterr()
    exported = output.read_bytes()
    assert b"X2 nc $nd other // instance 2" in exported
    assert b".subckt child" not in exported and b".subckt other" not in exported
    assert main([*both, "--black-box", "chil"]) == 1
    assert (
        "'chil' matches no subcircuit call"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert output.read_bytes() == exported


def test_already_external_call_and_committed_duplicate(tmp_path, monkeypatch):
    monkeypatch.setenv("ARGV_LOG", str(tmp_path / "argv"))
    deck = "X1 gate 0 ext params: m=2\n.control\nX2 a b internal\n.endc"
    top, options = _stub_run(tmp_path, monkeypatch, deck)
    path = tmp_path / "top.spice"
    args = (str(top), str(path))
    run_netlist(*args, black_box=["ext"], **options)
    good = path.read_bytes()
    assert deck.encode() in good
    for absent in ("gate", "internal"):
        with pytest.raises(NetlistError, match="matches no subcircuit call"):
            run_netlist(*args, black_box=[absent], **options)
    assert path.read_bytes() == good

    path.write_bytes(good + b".subckt ext A B\n.ends\n")
    check = run_netlist(*args, check=True, black_box=["EXT"], **options)
    assert check["status"] == "drifted"


def test_black_box_preserves_unrelated_bytes_and_discards_a_complete_body():
    prefix = b"**.subckt top\r\nx1 b a TARGET\r\n**.ends\r\n* user comment\r\n"
    body = (
        b"* expanding   symbol:  target.sym # of pins=2\r\n"
        b"** sym_path: lib/target.sym\r\n** sch_path: lib/target.sch\r\n"
        b".SUBCKT Target A\r\n+ B\r\n.subckt inner A\r\n.ends\r\n"
        b".control\r\n.ends\r\n.endc\r\nR1 A B 1k\r\n.ends Target\r\n"
    )
    suffix = (
        b".subckt target_extra A B\r\n* byte \xff\r\n.ends\r\n.subckt\r\n.ends\r\n.end"
    )
    assert (
        omit_black_box_definitions(prefix + body + suffix, ["target"])
        == prefix + suffix
    )
    with pytest.raises(NetlistError, match="unterminated definition 'target'"):
        omit_black_box_definitions(prefix + b".subckt target A B", ["TARGET"])


@pytest.mark.parametrize(
    ("destination", "extra", "code", "message"),
    [
        ("-o", ["--backend", "batch"], 1, "--backend local"),
        ("--output-dir", [], 1, "--output-dir"),
        ("--render", [], 2, "--render"),
    ],
)
def test_incompatible_modes(tmp_path, capsys, destination, extra, code, message):
    path = tmp_path / "output"
    assert (
        main(
            [
                "netlist",
                str(tmp_path / "absent.sch"),
                destination,
                str(path),
                "--black-box",
                "child",
                "--format",
                "json",
                *extra,
            ]
        )
        == code
    )
    error = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "--black-box" in error and message in error
    assert not path.exists()

"""KLayout must only see device parameter syntax it can consume (#10554)."""

import json
from pathlib import Path
from unittest.mock import Mock

import klayout.db as kdb
import pytest

from klayout_tools._c_stdout import read_netlist
from klayout_tools.cli import main

_CONTROL = "M1 A B A A nfet_01v8 L=0.15U W=1U"
_REPORTED = [
    "M1 A B A A nfet_01v8 L=0.15U,W=1U",
    "R1 A B 0.72 mm L=6,W=1",
    "R1 A B 0.72 mm L=6 W=1 * L=9U",
]


def _netlist(card):
    return f"* t\n.subckt INV A B\n{card}\n.ends\n.end\n"


def _request(tmp_path, **cards):
    request = {}
    for side in ("layout", "reference"):
        path = tmp_path / f"{side}.spice"
        path.write_text(_netlist(cards.get(side, _CONTROL)))
        request[side] = {"netlist": str(path), "top": "INV", "deck": "sky130"}
    return json.dumps(request)


@pytest.mark.parametrize("card", _REPORTED)
@pytest.mark.parametrize("side", ["layout", "reference"])
def test_lvs_rejects_card_before_native_read(tmp_path, monkeypatch, capsys, side, card):
    native_read = kdb.Netlist.read

    def read_control(netlist, path, reader):
        if Path(path).read_text() != _netlist(_CONTROL):
            pytest.fail("unexpected device card reached the native reader")
        return native_read(netlist, path, reader)

    monkeypatch.setattr(kdb.Netlist, "read", read_control)
    request = _request(tmp_path, **{side: card})
    assert main(["lvs", request, "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert f"could not parse {side} netlist '{tmp_path / (side + '.spice')}'" in message
    assert card in message


def test_lvs_accepts_space_separated_parameters(tmp_path, capsys):
    assert main(["lvs", _request(tmp_path), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_guard_checks_continued_card_in_selected_library(tmp_path):
    path = tmp_path / "top.spice"
    path.write_text(".lib 'cells.lib' tt\n")
    (tmp_path / "cells.lib").write_text(".lib tt\nR1 A B 1k L=6,\n+ W = 1\n.endl\n")
    netlist = Mock()
    with pytest.raises(ValueError, match="R1 A B 1k"):
        read_netlist(netlist, str(path), object())
    netlist.read.assert_not_called()


def test_guard_leaves_other_punctuation_for_reader(tmp_path):
    path = tmp_path / "netlist.spice"
    path.write_text(
        "* full-line comment L=1,W=2\n"
        ".param expr='x * y'\n"
        ".lib inactive\n" + _REPORTED[0] + "\n.endl\n"
        "R1 a,b c 1k w={f(x,y) * z} l=1 ; parameters L=3,W=4\n"
        "X1 'net,a=1' cell X='a * b' Y=1\n"
    )
    netlist, reader = Mock(), object()
    read_netlist(netlist, str(path), reader)
    netlist.read.assert_called_once_with(str(path), reader)

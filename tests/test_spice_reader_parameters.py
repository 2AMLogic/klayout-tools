"""KLayout must only see device parameter syntax it can consume (#10554)."""

import json
from pathlib import Path
from unittest.mock import Mock

import klayout.db as kdb
import pytest

from klayout_tools._c_stdout import read_netlist
from klayout_tools.cli import main
from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_runset_findings import _declared_pins

_CONTROL = "M1 A B A A nfet_01v8 L=0.15U W=1U"
_REPORTED = [
    "M1 A B A A nfet_01v8 L=0.15U,W=1U",
    "R1 A B 0.72 mm L=6,W=1",
    "R1 A B 0.72 mm L=6 W=1 * L=9U",
    _CONTROL + " $ L=2,W=3",
    ".SUBCKT INV A B L=6,W=1",
]


def _netlist(card):
    if card.lower().startswith(".subckt"):
        return f"* t\n{card}\n{_CONTROL}\n.ends\n.end\n"
    return f"* t\n.subckt INV A B\n{card}\n.ends\n.end\n"


def _request(tmp_path, *, deck="sky130", **cards):
    request = {}
    for side in ("layout", "reference"):
        path = tmp_path / f"{side}.spice"
        path.write_text(_netlist(cards.get(side, _CONTROL)))
        request[side] = {"netlist": str(path), "top": "INV"}
        if deck:
            request[side]["deck"] = deck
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


def test_lvs_matches_spaced_multiplication_with_literal_width(tmp_path, capsys):
    card = _CONTROL.replace("W=1U", "W=0.5U * 2 M=1")
    request = _request(tmp_path, reference=card)
    assert main(["lvs", request, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_guard_checks_continued_card_in_selected_library(tmp_path):
    path = tmp_path / "top.spice"
    path.write_text(".lib 'cells.lib' tt\n")
    (tmp_path / "cells.lib").write_text(".lib tt\nR1 A B 1k L=6,\n+ W = 1\n.endl\n")
    netlist = Mock()
    with pytest.raises(ValueError, match=r"cells\.lib:2: .*R1 A B 1k"):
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
        "M2 A B A A nfet W = max(1U,2U)\tL = {x * (y == 1)}\n"
        ".subckt cell a b W='x ; y' L = 1\n"
        ".ends\n"
        ".option other=6,W=1\n"
    )
    netlist, reader = Mock(), object()
    read_netlist(netlist, str(path), reader)
    netlist.read.assert_called_once_with(str(path), reader)


def test_deckless_x_card_is_checked_before_advisory_parse(
    tmp_path, monkeypatch, capsys
):
    card = "X1 A B cell L=6,W=1"
    request = _request(tmp_path, deck=None, layout=card, reference=card)

    def unexpected(*args):
        pytest.fail("invalid X card reached a native parser")

    monkeypatch.setattr(kdb.NetlistSpiceReaderDelegate, "parse_element", unexpected)
    monkeypatch.setattr(kdb.Netlist, "read", unexpected)
    assert main(["lvs", request, "--format", "json"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "could not parse layout netlist" in message
    assert "layout.spice:3:" in message
    assert card in message


def test_declared_pins_checks_header_before_native_parse(tmp_path, monkeypatch):
    path = tmp_path / "pins.spice"
    path.write_text(".subckt INV A B L=6,W=1\n.ends\n")

    def unexpected(*args):
        pytest.fail("invalid header reached the native component parser")

    monkeypatch.setattr(
        kdb.NetlistSpiceReaderDelegate, "parse_element_components", unexpected
    )
    with pytest.raises(LvsError, match=r"pins\.spice:1: .*\.subckt INV"):
        _declared_pins(str(path), "INV")


@pytest.mark.parametrize(
    "parameters",
    [
        "L=6:W=1",
        "L=6/W=1",
        "L=6{W=1",
        "L=6*W=1",
        "L=6=W=1",
        "L=6\u00a0W=1",
        "L=6\u2003W=1",
        "L=6\x00W=1",
        "L= W=1",
        "L=6 , W=1",
        "L=",
    ],
)
def test_guard_requires_separate_assignments(tmp_path, parameters):
    path = tmp_path / "params.spice"
    path.write_text(f"R1 A B 1k {parameters}\n")
    netlist = Mock()
    with pytest.raises(ValueError, match=r"params\.spice:1: .*R1 A B"):
        read_netlist(netlist, str(path), object())
    netlist.read.assert_not_called()


def test_diagnostic_escapes_and_limits_card_excerpt(tmp_path):
    path = tmp_path / "long.spice"
    path.write_text("R1 A\x1b B 1k L=6,W=1 " + "x" * 4000)
    with pytest.raises(ValueError) as error:
        read_netlist(Mock(), str(path), object())
    message = str(error.value)
    assert r"\x1b" in message and "\x1b" not in message
    assert message.endswith("...")
    assert len(message) < len(str(path)) + 250


@pytest.mark.parametrize(
    "parameters",
    [
        "W=1 *L=2",
        "W=1* L=2",
        "W=1 * note L=2",
        "W=1 $ note L=2",
        "W=1; L=2",
        "W=1/ L=2",
        "W=1\u00a0 L=2",
        "W='unterminated L=2",
        "W=(1} L=2",
        "W={1 L=2",
        "W=1) L=2",
    ],
)
def test_invalid_expression_stops_before_reader(tmp_path, parameters):
    path = tmp_path / "params.spice"
    path.write_text(f"R1 A B 1k {parameters}\n")
    netlist = Mock()
    with pytest.raises(ValueError, match=r"params\.spice:1:"):
        read_netlist(netlist, str(path), object())
    netlist.read.assert_not_called()


@pytest.mark.parametrize("prefix", ["M1 A B A A model", ".subckt cell A B"])
@pytest.mark.parametrize(
    "assignment",
    [":L=1", "\u00a0L=1", ";L=1", " L-W=1", " L[0]=1", ' "L"=1'],
)
def test_first_assignment_needs_a_separate_name(tmp_path, prefix, assignment):
    path = tmp_path / "params.spice"
    path.write_text(f"{prefix}{assignment}\n")
    netlist = Mock()
    with pytest.raises(ValueError, match=r"params\.spice:1:"):
        read_netlist(netlist, str(path), object())
    netlist.read.assert_not_called()


@pytest.mark.parametrize(
    "card",
    [
        "M1 A B A A nfet W=0.5U * 2 M=1",
        "R1 A B 1k L=6 / 2 W=1",
        "X1 A B cell PARAMS: L=3 * (1 + 1) W=1",
        ".subckt cell n<1> a[1] L=6 * 2 W=1",
        "R1 A B 1k L=1==1 W=1>=2 M=1!=2",
        "R1 A B 1k $size.1=2\vL=1\fW=1",
    ],
)
def test_supported_assignment_reaches_reader_unchanged(tmp_path, card):
    path = tmp_path / "params.spice"
    path.write_text(card + "\n")
    netlist, reader = Mock(), object()
    read_netlist(netlist, str(path), reader)
    netlist.read.assert_called_once_with(str(path), reader)

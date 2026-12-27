"""``klt netlist --render`` against real xschem, with no display (issue #11345).

The live half of ``test_netlist_render.py``: the two committed fixtures drawn
by xschem itself, with ``DISPLAY`` and ``WAYLAND_DISPLAY`` unset and a
``HOME`` that holds no rc file of the host's. Each case skips where xschem or
its stock ``devices/`` library is not installed.
"""

# ruff: noqa: F811  (fixtures imported from sibling test modules)

from __future__ import annotations

import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from klayout_tools.cli import main
from test_netlist_stock_library import stock_library  # noqa: F401  (a fixture)

_FIXTURES = Path(__file__).parent / "data" / "netlist"
_SVG_NS = "{http://www.w3.org/2000/svg}"


@pytest.fixture
def display_free(tmp_path, monkeypatch) -> Path:
    """The issue's environment: no display variable, and a ``HOME`` with no
    ``~/.xschem/xschemrc`` for the host to differ by."""
    if shutil.which("xschem") is None:
        pytest.skip("xschem not on PATH")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return tmp_path


def _texts(image: Path) -> list[str]:
    root = ET.parse(image).getroot()
    assert root.tag == _SVG_NS + "svg"
    return [element.text or "" for element in root.iter(_SVG_NS + "text")]


def test_real_xschem_draws_the_fixture_with_no_display(display_free, capsys):
    """The acceptance criterion's own case: a fixture with known wires,
    symbols and labels becomes a fresh, valid image at the requested path,
    and the labels are visible in it."""
    image = display_free / "shorted_pins.svg"

    code = main(
        [
            "netlist",
            str(_FIXTURES / "shorted_pins.sch"),
            "--render",
            str(image),
            "--format",
            "json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rendered"
    assert payload["image"]["path"] == str(image)
    assert payload["image"]["format"] == "svg"
    assert payload["image"]["bytes"] == image.stat().st_size > 0
    assert "warnings" not in payload
    texts = _texts(image)
    assert "A" in texts
    assert "B" in texts
    svg = image.read_text(encoding="utf-8")
    # The wire, and both stock ipin symbols, drawn as outlines.
    assert svg.count("<path") >= 3
    assert "---MISSING SYMBOL---" not in svg


def test_a_symbol_behind_a_relative_project_rcfile_resolves_for_render_and_export(
    tmp_path, display_free, stock_library, monkeypatch, capsys
):
    """``badge.sym`` is reachable only through the project rc file. Given by
    a path relative to an unrelated working directory, the same ``--rcfile``
    draws the symbol in the image and netlists it for the export, so both
    entry points read the path alike."""
    project = tmp_path / "project"
    shutil.copytree(_FIXTURES / "render_project", project)
    monkeypatch.chdir(tmp_path)
    rcfile = "project/xschemrc"
    image = tmp_path / "sheet.svg"

    code = main(
        [
            "netlist",
            "project/sheet.sch",
            "--render",
            str(image),
            "--rcfile",
            rcfile,
            "--format",
            "json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rendered"
    assert "warnings" not in payload
    assert "MISSING SYMBOL" not in image.read_text(encoding="utf-8")
    texts = _texts(image)
    for label in ("VIN", "VOUT", "R9", "9k1"):
        assert label in texts

    deck = tmp_path / "sheet.spice"
    assert (
        main(["netlist", "project/sheet.sch", "-o", str(deck), "--rcfile", rcfile]) == 0
    )
    assert "R9 VIN VOUT 9k1" in deck.read_text(encoding="utf-8")


def test_symbol_path_without_an_rcfile_resolves_for_render_and_export(
    tmp_path, display_free, stock_library, capsys
):
    """``--symbol-path`` alone reaches ``badge.sym`` (issue #11138), for the
    image exactly as for the netlist."""
    sheet = str(_FIXTURES / "render_project" / "sheet.sch")
    symbols = str(_FIXTURES / "render_project" / "symbols")
    image = tmp_path / "sheet.svg"
    netlist = tmp_path / "sheet.spice"
    argv = ["netlist", sheet, "--symbol-path", symbols, "--format", "json"]

    assert main([*argv, "--render", str(image)]) == 0
    assert "warnings" not in json.loads(capsys.readouterr().out)
    assert "---MISSING SYMBOL---" not in _texts(image)
    assert "9k1" in _texts(image)

    assert main([*argv, "-o", str(netlist)]) == 0
    assert "R9 VIN VOUT 9k1" in netlist.read_text(encoding="utf-8")


def test_without_the_rcfile_the_badge_is_drawn_as_missing_and_reported(
    tmp_path, display_free, stock_library, capsys
):
    """The control for the case above: with no rc file the badge is the only
    thing xschem cannot load. It is drawn as its placeholder box, reported by
    name, and the stock pins still resolve through the forced Tcl."""
    image = tmp_path / "sheet.svg"

    code = main(
        [
            "netlist",
            str(_FIXTURES / "render_project" / "sheet.sch"),
            "--render",
            str(image),
            "--format",
            "json",
        ]
    )

    assert code == 0
    captured = capsys.readouterr()
    assert "badge.sym" in captured.err
    texts = _texts(image)
    assert "VIN" in texts
    assert texts.count("---MISSING SYMBOL---") == 1
    [warning] = json.loads(captured.out)["warnings"]
    assert warning["code"] == "missing_symbols"
    assert warning["count"] == 1
    assert warning["symbols"] == ["badge.sym"]


def test_a_png_destination_is_refused_before_real_xschem_runs(display_free, capsys):
    """xschem's PNG export needs X11, so ``.png`` is a usage refusal with the
    reason, not a run that exits 0 and writes nothing."""
    code = main(
        [
            "netlist",
            str(_FIXTURES / "shorted_pins.sch"),
            "--render",
            str(display_free / "shorted_pins.png"),
            "--format",
            "json",
        ]
    )

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "must end in .svg" in error["message"]
    assert not (display_free / "shorted_pins.png").exists()


def test_real_xschem_truncated_schematic_is_refused_and_an_empty_one_draws(
    display_free, stock_library, capsys
):
    """Real xschem exits 0 on a schematic cut off inside its last pin and
    draws the rest; that must not replace a good image. A valid empty sheet
    is a complete load and still renders."""
    whole = (_FIXTURES / "shorted_pins.sch").read_text(encoding="utf-8").rstrip()
    truncated = display_free / "truncated.sch"
    truncated.write_text(whole[:-8], encoding="utf-8")
    image = display_free / "sheet.svg"
    image.write_bytes(b"an image from an earlier run")

    assert main(["netlist", str(truncated), "--render", str(image)]) == 1

    assert "missing close brace" in capsys.readouterr().err
    assert image.read_bytes() == b"an image from an earlier run"

    empty = display_free / "empty.sch"
    empty.write_text(whole.split("\nN ")[0] + "\n", encoding="utf-8")

    assert main(["netlist", str(empty), "--render", str(image)]) == 0

    assert "A" not in _texts(image)


def test_real_xschem_frames_annotations_outside_the_wires_and_symbols(
    display_free, stock_library, capsys
):
    """xschem's own framing leaves standalone text out without an X server:
    a note beside, above or far from the circuit must still be in the image."""
    sheet = display_free / "noted.sch"
    sheet.write_text(
        (_FIXTURES / "shorted_pins.sch").read_text(encoding="utf-8")
        + "T {REVISION_A} 80 60 0 0 0.3 0.3 {}\n"
        + "T {FAR_TURNED} -600 -400 1 0 0.5 0.5 {}\n"
        + "T {FAR_FLIPPED} 900 500 0 1 0.4 0.4 {}\n",
        encoding="utf-8",
    )
    image = display_free / "noted.svg"

    assert main(["netlist", str(sheet), "--render", str(image)]) == 0

    texts = _texts(image)
    for label in ("A", "B", "REVISION_A", "FAR_TURNED", "FAR_FLIPPED"):
        assert label in texts
    for element in ET.parse(image).getroot().iter(_SVG_NS + "text"):
        x, y = element.get("transform").split("(")[1].split(")")[0].split(",")
        assert 0 <= float(x) <= 1000 and 0 <= float(y) <= 700


def test_real_xschem_failed_rcfile_keeps_the_last_good_image(
    display_free, stock_library, capsys
):
    """xschem carries on past an rc file it cannot execute and exits 0."""
    rcfile = display_free / "xschemrc"
    rcfile.write_text(f"source {display_free / 'gone.tcl'}\n", encoding="utf-8")
    image = display_free / "sheet.svg"
    image.write_bytes(b"an image from an earlier run")
    sheet = str(_FIXTURES / "shorted_pins.sch")

    code = main(["netlist", sheet, "--render", str(image), "--rcfile", str(rcfile)])

    assert code == 1
    assert "gone.tcl" in capsys.readouterr().err
    assert image.read_bytes() == b"an image from an earlier run"


def test_real_xschem_reports_hidden_unresolved_instances_and_only_those(
    display_free, stock_library, capsys
):
    """Both unresolved instances count, one of them showing no placeholder;
    a pin label that spells the placeholder's words does not."""
    sheet = display_free / "hidden.sch"
    sheet.write_text(
        (_FIXTURES / "shorted_pins.sch").read_text(encoding="utf-8")
        + "C {badge.sym} 150 -100 0 0 {name=x1 hide=true}\n"
        + "C {badge.sym} 150 -200 0 0 {name=x2}\n"
        + 'C {devices/ipin.sym} 300 0 0 0 {name=p3 lab="n: ---MISSING SYMBOL---"}\n',
        encoding="utf-8",
    )
    argv = ["netlist", str(sheet), "--render", str(display_free / "hidden.svg")]

    assert main([*argv, "--format", "json"]) == 0

    [warning] = json.loads(capsys.readouterr().out)["warnings"]
    assert (warning["count"], warning["symbols"]) == (2, ["badge.sym"])

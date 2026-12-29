"""``klt place-and-route --from-def --gds`` compares ``SPECIALNETS`` geometry
only (issue #11938).

A layer map that declares a routing layer's ``NET`` and ``PIN`` purposes on
separate lines makes KLayout draw top-level ``PINS`` rectangles even in the
routes-only read of one special net. A committed stream that carries signal
pins on the pin datatype only -- what ORFS ``def2stream.py`` writes -- must not
be asked for them as if they were grid geometry. The block is the synthetic one
of ``tests/helpers/routed_def_pdn_fixtures.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.routed_def_pdn_fixtures import (
    _LAYER_MAP,
    _M2,
    _build_env,
    _def_text,
    _report,
    kdb,
)

_M2_PIN = (20, 251)

#: ``NET`` and ``PIN`` on separate lines, plus a ``BLOCKAGE`` purpose.
_SPLIT_LAYER_MAP = _LAYER_MAP + "M2 PIN 20 251\nM2 BLOCKAGE 20 2\n"

#: A signal pin on M2, clear of every strap, via and rail of the grid.
_SIGNAL_PINS = (
    "PINS 1 ;\n"
    "- a + NET a + DIRECTION INPUT + USE SIGNAL\n"
    "  + PORT + LAYER M2 ( 0 -12 ) ( 60 12 ) + PLACED ( 0 2000 ) N ;\n"
    "END PINS\n"
)
_PIN_BOX = (0, 1988, 60, 2012)

_BLOCKAGES = (
    "BLOCKAGES 1 ;\n- LAYER M2 RECT ( 2000 2000 ) ( 2100 2100 ) ;\nEND BLOCKAGES\n"
)


def _pinned_def(extra: str = _SIGNAL_PINS) -> str:
    return _def_text().replace("SPECIALNETS 2 ;", f"{extra}SPECIALNETS 2 ;")


def _env(tmp_path: Path, monkeypatch, *, def_text: str):
    env = _build_env(tmp_path, monkeypatch, def_text=def_text)
    layer_map = tmp_path / "install/asap7/libs.tech/klayout/tech/asap7.map"
    layer_map.write_text(_SPLIT_LAYER_MAP, encoding="utf-8")
    return env


def _edit_top(gds_path: str, edit) -> None:
    layout = kdb.Layout()
    layout.read(gds_path)
    edit(layout, layout.cell("top"))
    layout.write(gds_path)


def _draw_pin(gds_path: str, layer: tuple[int, int]) -> None:
    _edit_top(
        gds_path,
        lambda layout, top: top.shapes(layout.layer(*layer)).insert(kdb.Box(*_PIN_BOX)),
    )


def _assert_grid_matches(report: dict) -> None:
    gds = report["from_def"]["gds"]
    assert gds["pdn_missing_layers"] == []
    assert gds["matches_def"] is True
    assert gds["verified_grid_nets"] == ["VPWR", "VGND"]


@pytest.mark.parametrize("pin_layer", [_M2_PIN, None], ids=["pin-datatype", "no-pin"])
def test_cli_signal_pins_are_not_required_as_grid_geometry(
    tmp_path, monkeypatch, capsys, pin_layer
):
    request, routed, gds_path = _env(tmp_path, monkeypatch, def_text=_pinned_def())
    if pin_layer is not None:
        _draw_pin(gds_path, pin_layer)

    report = _report(capsys, request, routed, "--gds", gds_path)

    _assert_grid_matches(report)
    # The merge itself still draws the pin on the conductor pair (#5700).
    merged = kdb.Layout()
    merged.read(str(tmp_path / "artifacts" / "top_from_def.gds"))
    index = merged.find_layer(*_M2)
    drawn = kdb.Region(merged.cell("top").shapes(index))
    # `_PIN_BOX` is in the fixtures' 0.001 units; the merge writes a finer dbu.
    pin = kdb.DBox(*(value * 0.001 for value in _PIN_BOX)).to_itype(merged.dbu)
    assert not (drawn & kdb.Region(pin)).is_empty()


def test_cli_routing_blockages_are_not_required_as_grid_geometry(
    tmp_path, monkeypatch, capsys
):
    request, routed, gds_path = _env(
        tmp_path, monkeypatch, def_text=_pinned_def(_BLOCKAGES)
    )

    _assert_grid_matches(_report(capsys, request, routed, "--gds", gds_path))


def test_cli_missing_grid_on_a_layer_with_pins_is_still_reported(
    tmp_path, monkeypatch, capsys
):
    request, routed, gds_path = _env(tmp_path, monkeypatch, def_text=_pinned_def())

    def drop_straps(layout, top):
        top.shapes(layout.layer(*_M2)).clear()
        top.shapes(layout.layer(*_M2)).insert(kdb.Box(*_PIN_BOX))

    _edit_top(gds_path, drop_straps)

    gds = _report(capsys, request, routed, "--gds", gds_path)["from_def"]["gds"]

    assert gds["matches_def"] is False
    assert "20/0" in gds["pdn_missing_layers"]
    assert gds["verified_grid_nets"] == []

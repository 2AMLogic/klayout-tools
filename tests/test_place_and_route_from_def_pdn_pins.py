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


def _inline_end(def_text: str, section: str) -> str:
    """``def_text`` with ``END <section>`` on the line of the last record."""
    inline = def_text.replace(f";\nEND {section}\n", f"; END {section}\n")
    assert inline != def_text
    return inline


#: One DEF per section the comparison opens or removes, each matching the
#: committed GDS of ``_build_env``.
_SECTION_DEFS = {
    "PINS": _pinned_def(),
    "BLOCKAGES": _pinned_def(_BLOCKAGES),
    "NETS": _def_text(),
    "SPECIALNETS": _def_text(),
}


@pytest.mark.parametrize("section", list(_SECTION_DEFS))
def test_cli_inline_section_end_matches_as_on_its_own_line(
    tmp_path, monkeypatch, capsys, section
):
    # Issue #12038: DEF is token-based, so where `END <section>` sits says nothing.
    def_text = _inline_end(_SECTION_DEFS[section], section)
    request, routed, gds_path = _env(tmp_path, monkeypatch, def_text=def_text)

    _assert_grid_matches(_report(capsys, request, routed, "--gds", gds_path))


def _one_line(def_text: str) -> str:
    return " ".join(def_text.split()) + "\n"


def _noisy(def_text: str) -> str:
    """Section keywords in comments and a quoted property string, where they
    open and close nothing."""
    note = (
        "PROPERTYDEFINITIONS\n"
        '  DESIGN note STRING "kept;\nEND SPECIALNETS\nSPECIALNETS 0 ;" ;\n'
        "END PROPERTYDEFINITIONS\n"
    )
    return def_text.replace("COMPONENTS ", f"{note}COMPONENTS ", 1).replace(
        "  + USE POWER ;\n",
        "  # END SPECIALNETS ;\n  + USE POWER ; # - VGND ; NETS 1 ;\n",
    )


def _end_named_words(def_text: str) -> str:
    """A component property and a net connection that read ``END <section>``
    inside a statement, where they are names."""
    definitions = (
        "PROPERTYDEFINITIONS\n  COMPONENT END STRING ;\nEND PROPERTYDEFINITIONS\n"
    )
    return (
        def_text.replace("COMPONENTS ", f"{definitions}COMPONENTS ", 1)
        .replace("+ PLACED", "+ PROPERTY END DESIGN + PLACED", 1)
        .replace("( inst2 A )", "( inst2 A ) ( END NETS )", 1)
    )


def _continued_string(quote: str):
    """A property string continued over a line by a trailing backslash, with
    section keywords on its second line."""

    def relayout(def_text: str) -> str:
        note = (
            "PROPERTYDEFINITIONS\n"
            f"  DESIGN note STRING {quote}first\\\n"
            f"second ; SPECIALNETS 0 ; END SPECIALNETS rest{quote} ;\n"
            "END PROPERTYDEFINITIONS\n"
        )
        return def_text.replace("COMPONENTS ", f"{note}COMPONENTS ", 1)

    return relayout


@pytest.mark.parametrize(
    "relayout",
    [
        lambda text: _inline_end(text, "SPECIALNETS"),
        lambda text: text.replace("END PINS\nSPECIALNETS", "END PINS SPECIALNETS"),
        lambda text: _noisy(_inline_end(text, "SPECIALNETS")),
        _one_line,
        _end_named_words,
        _continued_string('"'),
        _continued_string("'"),
    ],
    ids=[
        "inline-end",
        "header-after-end",
        "comments-and-strings",
        "one-line",
        "end-named-words",
        "continued-string",
        "continued-single-quoted-string",
    ],
)
@pytest.mark.parametrize("straps", [True, False], ids=["straps", "straps-removed"])
def test_cli_special_routing_is_compared_however_the_def_is_laid_out(
    tmp_path, monkeypatch, capsys, relayout, straps
):
    # A SPECIALNETS section that is not found skips the grid comparison, so a
    # GDS without its straps would match (issue #12038).
    request, routed, gds_path = _env(
        tmp_path, monkeypatch, def_text=relayout(_pinned_def())
    )
    if not straps:
        _edit_top(gds_path, lambda ly, top: top.shapes(ly.layer(*_M2)).clear())

    report = _report(capsys, request, routed, "--gds", gds_path)

    nets = report["power"]["placed"]["special_nets"]
    assert [(n["name"], n["stripe_segments"], n["vias"]) for n in nets] == [
        ("VPWR", 2, 1),
        ("VGND", 2, 1),
    ]
    if straps:
        _assert_grid_matches(report)
        return
    gds = report["from_def"]["gds"]
    assert gds["matches_def"] is False
    assert gds["pdn_missing_layers"] == ["20/0", "M2"]
    assert gds["verified_grid_nets"] == []

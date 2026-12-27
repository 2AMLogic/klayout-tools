"""``pins[].conductor_only`` through ``klt lef-abstract`` (issue #10916).

The flag exists so one descriptor can serve both verbs: the entry is a
``PORT`` of the supply ``PIN`` for ``lef-abstract``, and a drawn-conductor
check for ``socket-check``. ``lef-abstract`` must not read it -- the LEF it
writes is byte-identical with and without the flag -- but it shares the
descriptor validation, so an invalid ``conductor_only`` is still refused.

PDK fixtures are ``test_lef_abstract``'s fabricated open_pdks-layout
install, shared rather than duplicated.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import test_lef_abstract as base
from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools.cli import main
from klayout_tools.lef_abstract import LefAbstractError
from klayout_tools.socket_check import run_socket_check
from test_socket_check_conductor_only import NO_DRAWN, _pins_reasons

#: met1's dedicated label datatype in the fixture layer map: it resolves to
#: the same LEF layer as `MET1_NET` (68/20) but is a different GDS datatype.
MET1_PIN = base.MET1_PIN


def _two_edge_layout() -> kdb.Layout:
    """`_basic_layout` plus a second drawn VDD pad at the right edge -- the
    landing a ``conductor_only`` entry marks."""
    layout = base._basic_layout()
    layout.top_cell().shapes(layout.layer(*base.MET1_NET)).insert(
        base._box_um(4.8, 2.0, 5.0, 3.0)
    )
    return layout


def _two_edge_descriptor(rail_extra: dict | None = None) -> dict:
    rail = {"name": "VDD", "layer": list(base.MET1_NET), "x": 4.9, "y": 2.5}
    rail.update(rail_extra or {})
    return base._basic_descriptor(
        pins=[
            {"name": "VOUT", "layer": list(base.LI1_NET), "x": 2.5, "y": 0.1},
            {"name": "VDD", "layer": list(base.MET1_NET), "x": 0.1, "y": 2.5},
            rail,
        ]
    )


def _lef(tmp_path, monkeypatch, **kwargs) -> dict:
    """``base._run`` on the two-edge layout and descriptor unless overridden."""
    tmp_path.mkdir(exist_ok=True)
    kwargs.setdefault("layout", _two_edge_layout())
    kwargs.setdefault("descriptor", _two_edge_descriptor())
    return base._run(tmp_path, monkeypatch, **kwargs)


def _conductor_outcomes(tmp_path, monkeypatch, layout, entry):
    """Run both commands on the same files, with a valid labelled VDD landing."""
    labelled = {"name": "VDD", "layer": list(base.MET1_NET), "x": 0.1, "y": 2.5}
    layout.top_cell().shapes(layout.layer(*base.MET1_NET)).insert(
        kdb.Text("VDD", kdb.Trans(kdb.Vector(100, 2500)))
    )
    lef = base._run(
        tmp_path,
        monkeypatch,
        layout=layout,
        descriptor=base._basic_descriptor(pins=[labelled, entry]),
    )
    report = run_socket_check(
        str(tmp_path / "block.gds"), str(tmp_path / "socket.json")
    )
    (landing,) = [p for p in lef["pins"] if p["gds_layer"] == entry["layer"]]
    return _pins_reasons(report), landing["geometry_source"]


def test_lef_abstract_writes_identical_bytes_with_and_without_the_flag(
    tmp_path, monkeypatch
):
    without = _lef(tmp_path / "without", monkeypatch)
    with_flag = _lef(
        tmp_path / "with",
        monkeypatch,
        descriptor=_two_edge_descriptor({"conductor_only": True}),
    )

    with open(with_flag["output"], "rb") as handle:
        flagged = handle.read()
    with open(without["output"], "rb") as handle:
        assert flagged == handle.read()
    assert with_flag["pins"] == without["pins"]
    assert [pin["geometry_source"] for pin in with_flag["pins"]] == [
        "drawn",
        "drawn",
        "drawn",
    ]
    assert with_flag["self_check"]["status"] == "pass"
    assert with_flag["warnings"] == without["warnings"] == []


@pytest.mark.parametrize(
    ("case", "y", "drawn"),
    [("on the conductor", 1.25, True), ("1 nm outside it", 1.501, False)],
)
def test_both_verbs_agree_on_whether_the_entry_has_drawn_conductor(
    tmp_path, monkeypatch, case, y, drawn
):
    """An entry on met1's label datatype (68/16) over the fixture's met1
    obstruction: ``lef-abstract`` resolves its PORT through the layer map,
    ``socket-check`` through the sibling datatypes of GDS layer 68."""
    entry = {
        "name": "VDD",
        "layer": list(MET1_PIN),
        "x": 2.5,
        "y": y,
        "conductor_only": True,
    }
    reasons, geometry_source = _conductor_outcomes(
        tmp_path, monkeypatch, base._basic_layout(), entry
    )
    assert (geometry_source == "drawn") is drawn
    assert reasons == ([] if drawn else NO_DRAWN)


def test_lef_abstract_refuses_an_invalid_conductor_only_descriptor(
    tmp_path, monkeypatch
):
    with pytest.raises(LefAbstractError, match=r"pins\[2\]\.conductor_only"):
        _lef(
            tmp_path,
            monkeypatch,
            descriptor=_two_edge_descriptor({"conductor_only": True, "label": "VDD"}),
        )
    assert not (tmp_path / "out.lef").exists()


def test_cli_writes_one_pin_with_two_ports_and_exits_0(tmp_path, monkeypatch, capsys):
    _isolate_pdk(monkeypatch, tmp_path)
    base._make_pdk_install(tmp_path / "install", "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    layout_path = base._write_layout(_two_edge_layout(), tmp_path / "block.gds")
    socket_path = base._write_socket(
        _two_edge_descriptor({"conductor_only": True}), tmp_path / "socket.json"
    )
    output = tmp_path / "out.lef"

    exit_code = main(
        [
            "lef-abstract",
            layout_path,
            "--socket",
            socket_path,
            "--macro-name",
            "analog_block",
            "--cell-library",
            "sky130_fd_sc_hd",
            "--output",
            str(output),
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    lef_text = output.read_text(encoding="utf-8")

    assert exit_code == 0
    assert payload["self_check"]["status"] == "pass"
    assert lef_text.count("  PIN VDD\n") == 1
    assert lef_text.count("\n    PORT\n") == 3  # VOUT's and VDD's two


#: Appended to the fixture layer map: met1 also drawn on another GDS layer number.
_OTHER_NUMBER = (69, 20)


@pytest.mark.parametrize(
    ("declared", "metal_layer", "drawn_on", "socket_reasons", "geometry_source"),
    [
        pytest.param(
            (68, 16), None, (68, 44), [], "synthesized", id="unmapped-sibling"
        ),
        pytest.param(
            (68, 16), None, _OTHER_NUMBER, NO_DRAWN, "drawn", id="other-layer-number"
        ),
        pytest.param((68, 44), None, (68, 44), [], "drawn", id="unmapped-declared"),
        pytest.param((72, 44), None, (72, 44), [], "none", id="no-routing-layer"),
        pytest.param(
            (68, 16),
            (68, 20),
            (68, 44),
            NO_DRAWN,
            "synthesized",
            id="explicit-metal-layer",
        ),
    ],
)
def test_documented_search_differences_between_the_verbs(
    tmp_path,
    monkeypatch,
    declared,
    metal_layer,
    drawn_on,
    socket_reasons,
    geometry_source,
):
    """The cases both CLI guides describe (issue #11190): one polygon under a
    ``conductor_only`` entry, on a layer one verb or both verbs search."""
    monkeypatch.setattr(
        base,
        "_MAP_FILE_TEXT",
        base._MAP_FILE_TEXT + "met1    NET   {}  {}\n".format(*_OTHER_NUMBER),
    )
    entry = {
        "name": "VDD",
        "layer": list(declared),
        "x": 4.5,
        "y": 4.5,
        "conductor_only": True,
    }
    if metal_layer is not None:
        entry["metal_layer"] = list(metal_layer)
    layout = base._basic_layout()
    layout.top_cell().shapes(layout.layer(*drawn_on)).insert(
        base._box_um(4.4, 4.4, 4.6, 4.6)
    )
    assert _conductor_outcomes(tmp_path, monkeypatch, layout, entry) == (
        socket_reasons,
        geometry_source,
    )


@pytest.mark.parametrize(
    ("overlap", "socket_reasons"),
    [
        pytest.param(False, [], id="single-shape"),
        pytest.param(True, NO_DRAWN, id="overlap"),
    ],
)
def test_pin_on_sloping_edge_of_declared_layer(
    tmp_path, monkeypatch, overlap, socket_reasons
):
    layout = base._basic_layout()
    shapes = layout.top_cell().shapes(layout.layer(*MET1_PIN))
    shapes.insert(
        kdb.Polygon(
            [kdb.Point(2000, 2000), kdb.Point(2500, 3000), kdb.Point(3000, 2000)]
        )
    )
    if overlap:
        # The off-grid intersection rounds to (2833, 2333) in the merged
        # polygon. The pin (2600, 2800) is on the original edge only.
        shapes.insert(
            kdb.Polygon(
                [kdb.Point(2500, 2000), kdb.Point(3400, 2900), kdb.Point(3400, 2000)]
            )
        )
    entry = {
        "name": "VDD",
        "layer": list(MET1_PIN),
        "x": 2.6,
        "y": 2.8,
        "conductor_only": True,
    }
    assert _conductor_outcomes(tmp_path, monkeypatch, layout, entry) == (
        socket_reasons,
        "drawn",
    )

"""`post_route_spef` on a FinFET deck abstracts nothing (issue #10309).

`klt extract --deck asap7` refuses `--abstract-cells`, `--abstract-cell-lef`
and `--pdk` before it reads a device: its own recogniser has no cell-level
black-box mode. The pass handed it the macros' and the standard cells' LEFs
on every deck (#9312, #9324), so an ASAP7 route that reached
`post_route_spef` failed there instead of writing a SPEF or an SDF -- the
failure #9759's stubbed test recorded as not observed, because that stub
applied only the `--pdk` refusal.

Two tests, neither with a stub on `run_extract`:

- **The pass** (`_post_route_spef_metrics`) over a routed FinFET block with a
  hard macro and a cell LEF that both declare `PORT` boxes: the arguments it
  hands the real extractor carry no abstraction and no PDK, the extraction
  completes with both cells' interiors still searched, and the SPEF and SDF
  are written. `tests/test_place_and_route_asap7_spef_sdf.py` runs the whole
  flow on a real route; it skips without OpenROAD and the pinned PDK.
- **The control**: the arguments the pass built before -- both patterns, with
  their LEFs -- are refused by that same extractor, naming both options.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import extract as extract_module
from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools.place_and_route_clock import ClockConstraints
from test_asap7_finfet import _draw_device
from test_place_and_route import _stub_openroad_success_with_post_route_spef
from test_place_and_route_spef_macro import _write_macro_lef_with_ports
from test_place_and_route_spef_std_cells import _macro, _spef_connections

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ASAP7_LIBRARY = "asap7sc7p5t_rvt"
_ASAP7_INV = "INVx1_ASAP7_75t_R"
#: `M1` and its pin-label layer: the deck's own, and the fixture's top-level
#: wiring as the DEF->GDS merge draws it.
_ASAP7_M1 = (19, 0)
_ASAP7_M1_PIN = (19, 251)
#: The synthetic nFET's fin count. Its source pad sits at `M1` x 170..262,
#: y -160..-90 and its drain bar at x 168..264, y (108 + 216 x fins + 330)
#: .. (+ 400), database units (`test_asap7_finfet._draw_contacts`).
_ASAP7_FINS = 2
#: One `PORT` box per pin, in macro-local micrometres, each over the pad its
#: top-level wire lands on.
_ASAP7_PORTS = {"A": (0.04, -0.04, 0.07, -0.02), "Y": (0.04, 0.16, 0.07, 0.18)}
_ASAP7_M1_PORTS = {"A": "M1", "Y": "M1"}

_FINFET_FIXTURE_DEF = (
    "PINS 2 ;\n"
    "- in_a + NET in_a + DIRECTION INPUT + USE SIGNAL ;\n"
    "- out + NET out + DIRECTION OUTPUT + USE SIGNAL ;\n"
    "END PINS\n"
    "NETS 3 ;\n"
    "- in_a ( PIN in_a ) ( u_macro A ) + USE SIGNAL ;\n"
    "- net_y ( u_macro Y ) ( u_inv A ) + USE SIGNAL ;\n"
    "- out ( PIN out ) ( u_inv Y ) + USE SIGNAL ;\n"
    "END NETS\n"
)


def _make_routed_finfet_layout() -> kdb.Layout:
    """A `TOP` shaped like a routed ASAP7 block's DEF->GDS merge, written at
    the deck's own 0.25 nm dbu (the deck refuses to rescale any other): a hard
    macro (`macro_block`) and one standard cell (`_ASAP7_INV`), each a copy of
    the synthetic nFET `tests/test_asap7_finfet.py` draws, the inverter 1000
    dbu to the right, joined by top-level `M1` wiring -- `in_a` (a port to the
    macro's source pad), `net_y` (the macro's drain bar to the inverter's
    source pad, dropped and run across between the two cells so it touches
    neither drain bar's row) and `out` (the inverter's drain bar to a port).
    Every wire carries its DEF net name as GDS shape property 1 and each port
    an `M1` label, as the merge emits them."""
    layout = _draw_device(fins=_ASAP7_FINS)
    macro = layout.cell("TOP")
    macro.name = "macro_block"
    inverter = layout.create_cell(_ASAP7_INV)
    for index in layout.layer_indexes():
        if not macro.shapes(index).is_empty():
            inverter.shapes(index).insert(macro.shapes(index))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(macro.cell_index(), kdb.Trans(0, 0)))
    shift = 1000
    top.insert(
        kdb.CellInstArray(inverter.cell_index(), kdb.Trans(kdb.Vector(shift, 0)))
    )

    def wire(box, def_net_name):
        shape = top.shapes(layout.layer(*_ASAP7_M1)).insert(box)
        shape.set_property(1, def_net_name)

    def label(text, x, y):
        top.shapes(layout.layer(*_ASAP7_M1_PIN)).insert(kdb.Text(text, kdb.Trans(x, y)))

    drain_y = 108 + _ASAP7_FINS * 108
    wire(kdb.Box(-800, -140, 220, -110), "in_a")
    label("in_a", -600, -125)
    wire(kdb.Box(200, 0, 230, drain_y + 390), "net_y")
    wire(kdb.Box(200, 0, shift + 210, 30), "net_y")
    wire(kdb.Box(shift + 180, -140, shift + 210, 30), "net_y")
    wire(kdb.Box(shift + 200, drain_y + 340, shift + 900, drain_y + 390), "out")
    label("out", shift + 800, drain_y + 365)
    return layout


def _write_finfet_lefs(tmp_path: Path) -> tuple[Path, Path]:
    """The macro's LEF and a cell LEF declaring the inverter: the two pin
    sources that, on a planar deck, make the pass abstract both cells."""
    macro_lef = _write_macro_lef_with_ports(
        tmp_path / "macro_block.lef",
        "macro_block",
        _ASAP7_PORTS,
        layers=_ASAP7_M1_PORTS,
    )
    cell_lef = _write_macro_lef_with_ports(
        tmp_path / "cells.lef", _ASAP7_INV, _ASAP7_PORTS, layers=_ASAP7_M1_PORTS
    )
    return macro_lef, cell_lef


def test_post_route_spef_extracts_a_finfet_deck_flat_through_the_real_extractor(
    tmp_path, monkeypatch
):
    """Issue #10309: `klt extract` refuses every abstraction on a FinFET deck,
    so the pass gives it none. On the ASAP7 deck, with a hard macro and a cell
    LEF that each declare `PORT` boxes and a PDK the request resolved, the
    pass's own `run_extract` -- real, not stubbed -- is asked for nothing but
    the extraction, completes, and the SPEF and SDF are written: the three
    routed nets are there with their DEF-derived `*CONN` entries, and both
    cells' interiors are still searched for devices, the macro's included.
    This is the pass `klt 0.10.0` ran."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    gds_path = tmp_path / "TOP.gds"
    _make_routed_finfet_layout().write(str(gds_path))
    macro_lef, cell_lef = _write_finfet_lefs(tmp_path)
    def_path = tmp_path / "TOP.def"
    def_path.write_text(_FINFET_FIXTURE_DEF, encoding="utf-8")

    extractions = []
    real_run_extract = extract_module.run_extract

    def recording_run_extract(path, deck_name, **kwargs):
        result = real_run_extract(path, deck_name, **kwargs)
        extractions.append((deck_name, kwargs, result))
        return result

    monkeypatch.setattr(extract_module, "run_extract", recording_run_extract)
    _stub_openroad_success_with_post_route_spef(monkeypatch, writes_sdf=True)
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    spef_sta = pnr_sta._post_route_spef_metrics(
        output_dir=str(output_dir),
        hdl_toplevel="TOP",
        gds_path=str(gds_path),
        def_path=str(def_path),
        cell_library=_ASAP7_LIBRARY,
        liberty_path=str(tmp_path / "asap7sc7p5t_rvt__TT.lib"),
        clocks=ClockConstraints(port="clk", period_ns=1.1),
        checkpoint_in=str(tmp_path / "TOP_route.odb"),
        write_sdf=True,
        macros=[_macro(macro_lef)],
        # A root that resolves nothing: a forwarded PDK is refused by name.
        pdk_info={"variant": "asap7A", "root": str(tmp_path / "nowhere")},
        cell_lef=str(cell_lef),
    )

    ((deck_name, kwargs, extraction),) = extractions
    assert deck_name == "asap7"
    assert kwargs["abstract_cell_patterns"] == ()
    assert kwargs["abstract_cell_lef_paths"] == ()
    assert "pdk_variant" not in kwargs
    assert "pdk_root" not in kwargs
    assert extraction["pdk"] is None

    assert extraction["abstracted_cells"] == []
    assert extraction["instantiated_device_counts"] == {"nmos_rvt": 2}

    spef_text = Path(spef_sta["spef_path"]).read_text(encoding="utf-8")
    connections = _spef_connections(spef_text)
    assert list(connections) == ["in_a", "net_y", "out"]
    assert connections["net_y"] == ["*I u_macro:Y B", "*I u_inv:A B"]
    assert Path(spef_sta["sdf_path"]).is_file()


def test_extract_refuses_the_abstraction_on_a_finfet_deck(tmp_path):
    """The control for the test above, through the real extractor's front
    door: the arguments the pass built before #10309 -- the macro's and the
    library's patterns, with their two LEFs -- fail `klt extract --deck asap7`
    before a device is recognised, naming both options."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    macro_lef, cell_lef = _write_finfet_lefs(tmp_path)
    gds_path = tmp_path / "TOP.gds"
    _make_routed_finfet_layout().write(str(gds_path))

    with pytest.raises(
        extract_module.ExtractError, match="FinFET extraction deck"
    ) as excinfo:
        extract_module.run_extract(
            str(gds_path),
            "asap7",
            output=str(tmp_path / "out.spice"),
            top="TOP",
            parasitics=True,
            abstract_cell_patterns=("macro_block", _ASAP7_INV),
            abstract_cell_lef_paths=(str(macro_lef), str(cell_lef)),
        )

    assert "--abstract-cell-lef, --abstract-cells" in str(excinfo.value)

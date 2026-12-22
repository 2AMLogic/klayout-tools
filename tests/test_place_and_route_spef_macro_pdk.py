"""`post_route_spef` hands the macro's LEF layer roles the flow's own PDK
(issue #9323).

The sibling `tests/test_place_and_route_spef_macro_extraction.py` asserts the
abstraction itself on one routed-macro fixture (issue #9312); this module
asserts what the pass forwards to the **real** `run_extract` beside it, on
the shape #9323 reports -- a macro whose `PORT`s sit on an upper metal over
its own interior wiring -- and where it must forward nothing: no macro, and a
FinFET deck. The fixture runner is the sibling's `_run_real_spef_pass`.
"""

from __future__ import annotations

import re

import klayout.db as kdb
import pytest

from klayout_tools import extract as extract_module
from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools.extract_finfet import refuse_run_options
from klayout_tools.place_and_route_clock import ClockConstraints
from test_place_and_route import _stub_openroad_success_with_post_route_spef
from test_place_and_route_spef_macro import _write_macro_lef_with_ports
from test_place_and_route_spef_macro_extraction import (
    _run_real_spef_pass,
    _spef_block,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_MET1 = (68, 20)
_MET3 = (70, 20)
_MET3_LABEL = (70, 5)


def _make_routed_upper_metal_macro_layout() -> kdb.Layout:
    """The shape issue #9323 reports: a `macro_block` whose two ports sit on
    `met3` pads, with an interior `met1` rail that belongs to neither running
    under both `PORT` centres -- a foundry macro's own wiring, which
    abstraction keeps in the layout. Top-level `met3` wiring joins each pad to
    its DEF-named net. A pin probed bottom-up from its `PORT` centre lands on
    the rail first; one probed on its declared `met3` lands on its own net.
    The pads sit under `_write_macro_lef_with_ports`'s default pin boxes."""
    layout = kdb.Layout()

    def draw(cell, layer, box):
        cell.shapes(layout.layer(*layer)).insert(box)

    macro = layout.create_cell("macro_block")
    draw(macro, _MET1, kdb.Box(100, 450, 3900, 550))  # interior rail, on no DEF net
    draw(macro, _MET1, kdb.Box(3450, 550, 3550, 3900))  # ... bent up to pin Y
    draw(macro, _MET3, kdb.Box(200, 200, 800, 800))  # pad A
    draw(macro, _MET3, kdb.Box(3200, 3200, 3800, 3800))  # pad Y

    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(macro.cell_index(), kdb.Trans(0, 0)))

    def wire(box, def_net_name):
        shape = top.shapes(layout.layer(*_MET3)).insert(box)
        shape.set_property(1, def_net_name)

    wire(kdb.Box(-2000, 400, 500, 600), "in_a")
    wire(kdb.Box(3400, 3400, 6000, 3600), "net_y")
    top.shapes(layout.layer(*_MET3_LABEL)).insert(
        kdb.Text("in_a", kdb.Trans(-1500, 500))
    )
    return layout


_UPPER_METAL_FIXTURE_DEF = (
    "PINS 1 ;\n"
    "- in_a + NET in_a + DIRECTION INPUT + USE SIGNAL ;\n"
    "END PINS\n"
    "NETS 2 ;\n"
    "- in_a ( PIN in_a ) ( u_macro A ) + USE SIGNAL ;\n"
    "- net_y ( u_macro Y ) + USE SIGNAL ;\n"
    "END NETS\n"
)

_MET3_PORTS = {"A": "met3", "Y": "met3"}


def _make_sky130a_pdk_install(tmp_path) -> str:
    """A `find_pdk`-resolvable `sky130A` install whose one asset is the KLayout
    layer map, carrying the real `sky130A.map`'s own drawing lines for the
    metals these fixtures draw -- enough for the real `lef_layer_probe_roles`
    to translate a `PORT`'s `LAYER` into its deck metal with no staged PDK
    (CI's `test` job has a liberty-only `PDK_ROOT`)."""
    tech = tmp_path / "pdk_install" / "sky130A" / "libs.tech" / "klayout" / "tech"
    tech.mkdir(parents=True)
    (tech / "sky130A.map").write_text(
        "# <lef layer> <purposes> <gds layer> <gds datatype>\n"
        "li1     NET,SPNET,VIA            67  20\n"
        "met1    LEFPIN,NET,SPNET,PIN,VIA 68  20\n"
        "met3    LEFPIN,NET,SPNET,PIN,VIA 70  20\n",
        encoding="utf-8",
    )
    return str(tmp_path / "pdk_install")


def _macro_x_card(spice_text: str) -> str:
    """The macro instance's `X` card in the pass's by-product deck
    `<top>_route_parasitics.spice`."""
    (card,) = [
        line
        for line in spice_text.splitlines()
        if line.startswith("X") and line.endswith(" macro_block")
    ]
    return card


@pytest.mark.parametrize("pin_source", ["lef_boxes", "gds_labels_alone"])
def test_post_route_spef_hands_run_extract_the_pdk_for_a_macro_lef(
    tmp_path, monkeypatch, pin_source
):
    """Issue #9323: whenever a macro's LEF is a pin source -- its `PORT`
    boxes, or the box-less LEF of a macro settled from labels on its own GDS
    cell; either way `abstract_cell_lef_paths` names it -- the pass forwards
    its caller's PDK to `run_extract`, the install `_run_single_corner`
    already pinned the liberty and the LEFs to, and the extractor resolves
    it. That is the exact condition under which `run_extract` builds its LEF
    layer-role lookup."""
    (tmp_path / pin_source).mkdir()
    pdk_root = _make_sky130a_pdk_install(tmp_path / pin_source)

    kwargs, extraction, _sta, _spef, _lef, _spice = _run_real_spef_pass(
        tmp_path / pin_source,
        monkeypatch,
        pdk_info={"variant": "sky130A", "root": pdk_root},
        **{
            "lef_boxes": {},
            "gds_labels_alone": {"lef_shape": "PATH", "pin_labels": True},
        }[pin_source],
    )

    assert len(kwargs["abstract_cell_lef_paths"]) == 1
    assert kwargs["pdk_variant"] == "sky130A"
    assert kwargs["pdk_root"] == pdk_root
    assert extraction["pdk"]["variant"] == "sky130A"


@pytest.mark.parametrize("with_macro", [False, True], ids=["absent", "unresolvable"])
def test_post_route_spef_leaves_run_extract_pdk_less_without_a_macro_pin_source(
    tmp_path, monkeypatch, with_macro
):
    """Standard-cell LEF pins alone leave PDK binding disabled, including
    when a hard macro is present but has neither pin geometry nor labels.
    The root points nowhere, so a leaked PDK would fail the real extractor."""
    inverter = "sky130_fd_sc_hd__inv_1"
    cell_lef = _write_macro_lef_with_ports(
        tmp_path / "cells.lef",
        inverter,
        {"A": (0.85, 1.35, 1.15, 1.65), "Y": (1.6, 0.2, 2.0, 0.8)},
        layers={"A": "li1", "Y": "li1"},
    )
    kwargs, extraction, *_ = _run_real_spef_pass(
        tmp_path,
        monkeypatch,
        with_macro=with_macro,
        lef_shape="PATH",
        cell_lef=str(cell_lef),
        pdk_info={"variant": "sky130A", "root": str(tmp_path / "nowhere")},
    )

    assert kwargs["abstract_cell_patterns"] == (inverter,)
    assert kwargs["abstract_cell_lef_paths"] == (str(cell_lef),)
    assert "pdk_variant" not in kwargs
    assert "pdk_root" not in kwargs
    assert extraction["pdk"] is None
    assert [cell["cell"] for cell in extraction["abstracted_cells"]] == [inverter]


def test_post_route_spef_binds_upper_metal_macro_pins_to_their_def_nets(
    tmp_path, monkeypatch
):
    """Issue #9323, on the reported shape: a macro whose `PORT`s sit on `met3`
    over its own interior `met1` wiring. Given the PDK, the by-product deck
    binds each pin to its DEF net -- `lef_layer_probe_roles` (issue #2658)
    makes each `PORT`'s `LAYER` the metal it is probed on first. Without it
    the same pass probes bottom-up, lands on the interior rail and shorts
    both pins onto one synthesized net. The SPEF is right either way: its
    `*CONN` entries come from the DEF."""
    for case in ("with_pdk", "without_pdk"):
        (tmp_path / case).mkdir()
    fixture = dict(
        layout=_make_routed_upper_metal_macro_layout(),
        def_text=_UPPER_METAL_FIXTURE_DEF,
        lef_layers=_MET3_PORTS,
    )

    _, with_pdk, _, with_pdk_spef, _, with_pdk_spice = _run_real_spef_pass(
        tmp_path / "with_pdk",
        monkeypatch,
        pdk_info={
            "variant": "sky130A",
            "root": _make_sky130a_pdk_install(tmp_path / "with_pdk"),
        },
        **fixture,
    )
    _, without_pdk, _, without_pdk_spef, _, without_pdk_spice = _run_real_spef_pass(
        tmp_path / "without_pdk", monkeypatch, **fixture
    )

    # The same macro, abstracted from the same LEF both times; only the PDK
    # differs, and only the black box's pin binding with it.
    for report in (with_pdk, without_pdk):
        (abstracted,) = report["abstracted_cells"]
        assert (abstracted["cell"], abstracted["pin_count"]) == ("macro_block", 2)
    assert (with_pdk["pdk"] is not None) and (without_pdk["pdk"] is None)

    assert _macro_x_card(with_pdk_spice) == "Xmacro_block_0 in_a net_y macro_block"
    shorted = re.fullmatch(
        r"X\S+ (\S+) \1 macro_block", _macro_x_card(without_pdk_spice)
    )
    assert shorted and shorted.group(1) not in ("in_a", "net_y")

    # The SPEF's `*CONN` entries are the DEF's, never the black box's binding:
    # `in_a` keeps the macro's pin in both decks, and with the PDK `net_y`
    # carries its own. (Without the PDK `net_y` -- whose only terminal here is
    # the mis-bound pin -- drops out of the SPEF as dead metal; on the
    # reporter's design those nets had standard-cell terminals too.)
    for spef_text in (with_pdk_spef, without_pdk_spef):
        assert "*I u_macro:A B" in _spef_block(spef_text, "in_a")
    assert "*I u_macro:Y B" in _spef_block(with_pdk_spef, "net_y")


def test_post_route_spef_never_hands_a_finfet_deck_the_pdk(tmp_path, monkeypatch):
    """ASAP7 extraction is refused `--pdk` and any abstraction alike (issue
    #10309), so the pass hands it neither, with a macro and a standard-cell
    LEF both present. The stub applies the real FinFET `--pdk` refusal if the
    pass forwards its PDK; the abstraction's own refusal is what
    `tests/test_place_and_route_spef_finfet.py` runs through the real
    extractor."""
    with pytest.raises(extract_module.ExtractError, match="FinFET"):
        refuse_run_options("asap7", pdk_variant="asap7", pdk_root="/nonexistent")

    gds_path = tmp_path / "TOP.gds"
    _make_routed_upper_metal_macro_layout().write(str(gds_path))
    lef_path = _write_macro_lef_with_ports(
        tmp_path / "macro_block.lef",
        "macro_block",
        {"A": (0.2, 0.2, 0.8, 0.8), "Y": (3.2, 3.2, 3.8, 3.8)},
        layers=_MET3_PORTS,
    )
    inverter = "INVx1_ASAP7_75t_R"
    cell_lef = _write_macro_lef_with_ports(
        tmp_path / "cells.lef",
        inverter,
        {"A": (0.04, 0.06, 0.06, 0.10), "Y": (0.10, 0.12, 0.12, 0.16)},
        layers={"A": "M1", "Y": "M1"},
    )
    def_path = tmp_path / "TOP.def"
    def_path.write_text(_UPPER_METAL_FIXTURE_DEF, encoding="utf-8")
    calls = []

    def refusing_run_extract(path, deck_name, **kwargs):
        calls.append((deck_name, kwargs))
        refuse_run_options(
            deck_name,
            pdk_variant=kwargs.get("pdk_variant"),
            pdk_root=kwargs.get("pdk_root"),
        )
        return {"parasitics": {"nets": []}}

    monkeypatch.setattr(extract_module, "run_extract", refusing_run_extract)
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    pnr_sta._post_route_spef_metrics(
        output_dir=str(output_dir),
        hdl_toplevel="TOP",
        gds_path=str(gds_path),
        def_path=str(def_path),
        cell_library="asap7sc7p5t_rvt",
        liberty_path=str(tmp_path / "asap7_rvt.lib"),
        clocks=ClockConstraints(port="in_a", period_ns=1.1),
        checkpoint_in=str(tmp_path / "TOP_route.odb"),
        macros=[{"cell_name": "macro_block", "lef": str(lef_path)}],
        cell_lef=str(cell_lef),
        pdk_info={"variant": "asap7", "root": "/nonexistent"},
    )

    ((deck_name, kwargs),) = calls
    assert deck_name == "asap7"
    assert kwargs["abstract_cell_patterns"] == ()
    assert kwargs["abstract_cell_lef_paths"] == ()
    assert "pdk_variant" not in kwargs
    assert "pdk_root" not in kwargs

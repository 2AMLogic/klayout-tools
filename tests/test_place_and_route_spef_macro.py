"""`post_route_spef` abstracts every `request.macros` entry (issue #9312).

`_post_route_spef_metrics` calls `klt extract --parasitics` over the merged
routed GDS. A hard macro's GDS is a hierarchy of thousands of leaf cells, and
flattening it for device recognition does not complete in any practical
bound, so a digital block that carries one could get neither a SPEF nor the
SDF that depends on it. The pass now hands every `request.macros[]` entry
whose LEF gives a black box a pin to bind to `run_extract` as a cell-level
abstraction (`--abstract-cells <master>` / `--abstract-cell-lef <lef>`): the
macro's interior is never searched for devices, everything else is extracted
flat exactly as before, and the macro's pins reach the SPEF through the
routed DEF's own `NETS` section.

Two tiers:

- **Stubbed `run_extract`** tests assert the arguments the pass forwards
  (with macros, without any, and for a macro whose LEF gives a black box
  nothing to bind).
- **Real `run_extract` on a small routed-macro fixture** (one macro, one
  inverter, two top-level ports -- never the 50k-device case the issue
  reports) asserts the outcome: the macro in `abstracted_cells`, none of its
  interior devices in the extraction, and the SPEF still carrying the
  top-level nets and the macro's pins. The OpenSTA session that turns that
  SPEF into an SDF is stubbed, exactly as in `tests/test_place_and_route.py`.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import extract as extract_module
from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools._openroad_engine import write_sdf_line
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_spef_macros import abstract_cell_args
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
    _write_macro_lef,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_LI1 = (67, 20)
_LI1_LABEL = (67, 5)
_LICON1 = (66, 44)
_MCON = (67, 44)
_MET1 = (68, 20)


def _write_macro_lef_with_ports(path: Path, macro_name: str, pins: dict) -> Path:
    """A macro LEF whose every ``PIN`` carries a ``PORT`` ``RECT`` on ``li1``
    -- the pin source ``klt extract --abstract-cell-lef`` resolves a black
    box's pins from, in macro-local micrometres."""
    pin_blocks = "".join(
        f"  PIN {name}\n"
        "    DIRECTION INOUT ;\n"
        "    PORT\n"
        "      LAYER li1 ;\n"
        f"        RECT {x0} {y0} {x1} {y1} ;\n"
        "    END\n"
        f"  END {name}\n"
        for name, (x0, y0, x1, y1) in pins.items()
    )
    path.write_text(
        "VERSION 5.7 ;\n"
        f"MACRO {macro_name}\n"
        "  CLASS BLOCK ;\n"
        "  ORIGIN 0.000 0.000 ;\n"
        "  SIZE 4.000 BY 4.000 ;\n"
        f"{pin_blocks}"
        f"END {macro_name}\n"
        "END LIBRARY\n",
        encoding="utf-8",
    )
    return path


def _run_stubbed_spef_route(tmp_path, monkeypatch, **request_overrides) -> list:
    request_path = _setup_success_env(
        tmp_path, monkeypatch, post_route_spef=True, **request_overrides
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    extract_calls = _stub_run_extract_for_post_route_spef(monkeypatch)

    run_place_and_route(request_path)

    assert len(extract_calls) == 1
    return extract_calls


def test_post_route_spef_passes_every_macro_as_an_abstract_cell(tmp_path, monkeypatch):
    """Issue #9312: with `post_route_spef: true` and `request.macros`, the
    `klt extract --parasitics` call receives every macro's master name as an
    abstract-cell pattern and every macro's LEF as its abstract-cell LEF, in
    request order -- the two inputs `run_extract` already accepts and the
    caller already had in hand."""
    lef_a = _write_macro_lef_with_ports(
        tmp_path / "analog_block.lef",
        "analog_block",
        {"A": (0.2, 0.2, 0.8, 0.8), "Y": (1.6, 0.2, 2.0, 0.8)},
    )
    lef_b = _write_macro_lef_with_ports(
        tmp_path / "sram_8x8.lef",
        "sram_8x8",
        {"A0": (0.2, 0.2, 0.8, 0.8), "D0": (1.6, 0.2, 2.0, 0.8)},
    )

    extract_calls = _run_stubbed_spef_route(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 12.5,
                "y_um": 3.0,
            },
            {
                "instance": "u_sram",
                "cell": "sram_8x8",
                "lef": "sram_8x8.lef",
                "x_um": 40.0,
                "y_um": 3.0,
            },
        ],
    )

    call = extract_calls[0]
    assert call["abstract_cell_patterns"] == ("analog_block", "sram_8x8")
    assert call["abstract_cell_lef_paths"] == (str(lef_a), str(lef_b))
    # Every pre-existing argument of the pass's extraction call is unchanged.
    assert call["parasitics"] is True
    assert call["def_net_names"] is True


def test_post_route_spef_without_macros_passes_no_abstract_cells(tmp_path, monkeypatch):
    """With no `request.macros`, `run_extract` receives empty tuples --
    `abstract_cell_patterns`/`abstract_cell_lef_paths`' own defaults -- so
    the extraction call is exactly the pre-#9312 one."""
    extract_calls = _run_stubbed_spef_route(tmp_path, monkeypatch)

    assert extract_calls[0]["abstract_cell_patterns"] == ()
    assert extract_calls[0]["abstract_cell_lef_paths"] == ()


def test_post_route_spef_leaves_a_macro_without_lef_ports_flat(tmp_path, monkeypatch):
    """A macro whose LEF declares no `PORT` geometry gives a black box no
    pin to bind: `klt extract --abstract-cells` refuses such a cell type
    outright, which would turn a pass that used to complete (flat, slowly)
    into a hard failure with no request-level remedy. Such a macro is left
    out of the abstraction and extracted flat exactly as before."""
    _write_macro_lef(tmp_path / "analog_block.lef", "analog_block")

    extract_calls = _run_stubbed_spef_route(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 12.5,
                "y_um": 3.0,
            }
        ],
    )

    assert extract_calls[0]["abstract_cell_patterns"] == ()
    assert extract_calls[0]["abstract_cell_lef_paths"] == ()


def test_abstract_cell_args_escape_glob_metacharacters(tmp_path):
    """`abstract_cell_patterns` are `fnmatch` globs, but a macro master name
    is a literal: `bank[0]` unescaped is a character class that matches
    `bank0` and silently misses the real cell, which is the stall this issue
    fixes under another name."""
    lef = _write_macro_lef_with_ports(
        tmp_path / "bank.lef", "bank[0]", {"A": (0.2, 0.2, 0.8, 0.8)}
    )

    patterns, lef_paths = abstract_cell_args(
        [{"cell_name": "bank[0]", "lef": str(lef)}]
    )

    assert patterns == ("bank[[]0]",)
    assert lef_paths == (str(lef),)


def _make_routed_macro_layout() -> kdb.Layout:
    """A `TOP` cell shaped like a DEF->GDS merge's output: one hard macro
    (`macro_block`, an interior NMOS behind two `li1` pin pads and no label
    of its own), one standard-cell inverter (`_123_`), and top-level `li1`
    routing that joins the macro's pins to a top-level port and to the
    inverter -- each routed wire carrying its DEF net name as GDS shape
    property 1, and each top-level port a `li1` label, exactly as the merge
    emits them."""
    layout = kdb.Layout()

    def draw(cell, layer, box):
        cell.shapes(layout.layer(*layer)).insert(box)

    def label(cell, layer, text, x, y):
        cell.shapes(layout.layer(*layer)).insert(kdb.Text(text, kdb.Trans(x, y)))

    macro = layout.create_cell("macro_block")
    draw(macro, (65, 20), kdb.Box(1500, 2000, 2500, 2600))  # diffusion
    draw(macro, (66, 20), kdb.Box(1900, 1800, 2100, 2800))  # poly gate
    draw(macro, _LICON1, kdb.Box(1550, 2200, 1750, 2400))  # source
    draw(macro, _LICON1, kdb.Box(2250, 2200, 2450, 2400))  # drain
    draw(macro, _LICON1, kdb.Box(1950, 2620, 2050, 2780))  # gate
    draw(macro, _LI1, kdb.Box(1500, 2100, 1800, 2500))  # source pad
    draw(macro, _LI1, kdb.Box(2200, 2100, 2500, 2500))  # drain pad
    draw(macro, _LI1, kdb.Box(1900, 2600, 2100, 2800))  # gate pad
    # Pin A drives the interior gate; pin Y is driven by the interior drain.
    draw(macro, _LI1, kdb.Box(200, 200, 800, 800))
    draw(macro, _MCON, kdb.Box(500, 500, 700, 700))
    draw(macro, _MET1, kdb.Box(400, 500, 700, 2700))
    draw(macro, _MET1, kdb.Box(400, 2500, 2100, 2700))
    draw(macro, _MCON, kdb.Box(1950, 2600, 2050, 2700))
    draw(macro, _LI1, kdb.Box(3200, 3200, 3800, 3800))
    draw(macro, _MCON, kdb.Box(2300, 2200, 2400, 2300))
    draw(macro, _MET1, kdb.Box(2200, 2200, 2400, 3400))
    draw(macro, _MET1, kdb.Box(2200, 3300, 3500, 3500))
    draw(macro, _MCON, kdb.Box(3350, 3350, 3450, 3450))

    inverter = layout.create_cell("sky130_fd_sc_hd__inv_1")
    draw(inverter, (65, 20), kdb.Box(0, 0, 2000, 1000))  # NMOS diffusion
    draw(inverter, (65, 20), kdb.Box(0, 2000, 2000, 3000))  # PMOS diffusion
    draw(inverter, (64, 20), kdb.Box(-500, 1500, 2500, 3500))  # n-well
    draw(inverter, (66, 20), kdb.Box(800, -200, 1200, 3200))  # shared poly gate
    for y0 in (0, 2000):
        draw(inverter, _LICON1, kdb.Box(100, y0 + 300, 300, y0 + 700))
        draw(inverter, _LICON1, kdb.Box(1700, y0 + 300, 1900, y0 + 700))
        draw(inverter, _LI1, kdb.Box(0, y0 + 200, 400, y0 + 800))
        draw(inverter, _LI1, kdb.Box(1600, y0 + 200, 2000, y0 + 800))
    draw(inverter, _LICON1, kdb.Box(900, 1400, 1100, 1600))  # gate contact
    draw(inverter, _LI1, kdb.Box(850, 1350, 1150, 1650))
    label(inverter, _LI1_LABEL, "VGND", 200, 500)
    label(inverter, _LI1_LABEL, "Y", 1800, 500)
    label(inverter, _LI1_LABEL, "VPWR", 200, 2500)
    label(inverter, _LI1_LABEL, "Y", 1800, 2500)
    label(inverter, _LI1_LABEL, "A", 1000, 1500)

    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(macro.cell_index(), kdb.Trans(0, 0)))
    top.insert(
        kdb.CellInstArray(inverter.cell_index(), kdb.Trans(kdb.Vector(10000, 0)))
    )

    def wire(box, def_net_name):
        shape = top.shapes(layout.layer(*_LI1)).insert(box)
        shape.set_property(1, def_net_name)

    # in_a: top-level port -> macro pin A.
    wire(kdb.Box(-2000, 400, 500, 600), "in_a")
    label(top, _LI1_LABEL, "in_a", -1500, 500)
    # net_y: macro pin Y -> inverter input A.
    wire(kdb.Box(3400, 1400, 3600, 3400), "net_y")
    wire(kdb.Box(3400, 1400, 11000, 1600), "net_y")
    # out: inverter output Y -> top-level port.
    wire(kdb.Box(11900, 400, 14000, 600), "out")
    label(top, _LI1_LABEL, "out", 13500, 500)
    return layout


def _spef_block(text: str, net: str) -> str:
    start = text.index(f"*D_NET {net} ")
    return text[start : text.index("*END", start)]


def _device_cells(report: dict) -> list[str]:
    """The cell each extracted device sits in, sorted so the assertion does
    not depend on the extraction's own device ordering."""
    return sorted(
        entry["cell"]
        for device in report["devices"]
        for entry in device["instance_path"]
    )


def test_post_route_spef_abstracts_the_macro_and_keeps_its_pins_in_the_spef(
    tmp_path, monkeypatch
):
    """Issue #9312, on a small fixture: the macro lands in the extraction's
    `abstracted_cells` with its pins resolved from the request's own LEF,
    none of its interior devices is extracted (the inverter beside it still
    is -- everything else stays flat), and the SPEF still carries the
    top-level nets with the macro's pins among their `*CONN` entries. The SDF
    is written by the OpenSTA session that reads exactly this SPEF."""
    gds_path = tmp_path / "TOP.gds"
    _make_routed_macro_layout().write(str(gds_path))
    lef_path = _write_macro_lef_with_ports(
        tmp_path / "macro_block.lef",
        "macro_block",
        {"A": (0.2, 0.2, 0.8, 0.8), "Y": (3.2, 3.2, 3.8, 3.8)},
    )
    def_path = tmp_path / "TOP.def"
    def_path.write_text(
        "PINS 2 ;\n"
        "- in_a + NET in_a + DIRECTION INPUT + USE SIGNAL ;\n"
        "- out + NET out + DIRECTION OUTPUT + USE SIGNAL ;\n"
        "END PINS\n"
        "NETS 3 ;\n"
        "- in_a ( PIN in_a ) ( u_macro A ) + USE SIGNAL ;\n"
        "- net_y ( u_macro Y ) ( _123_ A ) + USE SIGNAL ;\n"
        "- out ( PIN out ) ( _123_ Y ) + USE SIGNAL ;\n"
        "END NETS\n",
        encoding="utf-8",
    )

    extractions = []
    real_run_extract = extract_module.run_extract

    def recording_run_extract(path, deck_name, **kwargs):
        result = real_run_extract(path, deck_name, **kwargs)
        extractions.append((kwargs, result))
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
        cell_library="sky130_fd_sc_hd",
        liberty_path=str(tmp_path / "sky130_fd_sc_hd__tt_025C_1v80.lib"),
        clocks=ClockConstraints(port="clk", period_ns=1.1),
        checkpoint_in=str(tmp_path / "TOP_route.odb"),
        write_sdf=True,
        macros=[{"cell_name": "macro_block", "lef": str(lef_path)}],
    )

    ((kwargs, extraction),) = extractions
    assert kwargs["abstract_cell_patterns"] == ("macro_block",)
    assert kwargs["abstract_cell_lef_paths"] == (str(lef_path),)
    assert extraction["abstracted_cells"] == [
        {
            "cell": "macro_block",
            "instance_count": 1,
            "pin_count": 2,
            "resolution_source": "lef_abstract",
            "lef_path": str(lef_path),
        }
    ]
    # Only the inverter's NMOS and PMOS: the macro's interior transistor is
    # never recognised, while the rest of the layout is still extracted flat.
    assert extraction["device_count"] == 2
    assert _device_cells(extraction) == [
        "sky130_fd_sc_hd__inv_1",
        "sky130_fd_sc_hd__inv_1",
    ]

    spef_text = Path(spef_sta["spef_path"]).read_text(encoding="utf-8")
    ports = spef_text.split("*PORTS\n", 1)[1].split("\n*D_NET", 1)[0]
    assert "in_a B" in ports.splitlines()
    assert "out B" in ports.splitlines()

    in_a = _spef_block(spef_text, "in_a")
    assert "*P in_a B" in in_a
    assert "*I u_macro:A B" in in_a
    net_y = _spef_block(spef_text, "net_y")
    assert "*I u_macro:Y B" in net_y
    assert "*I _123_:A B" in net_y
    out = _spef_block(spef_text, "out")
    assert "*P out B" in out
    assert "*I _123_:Y B" in out

    # The SDF is the product of the OpenSTA session that reads this SPEF:
    # `read_spef` immediately precedes `write_sdf` in the generated script.
    script = (output_dir / "pnr_TOP_route_spef.tcl").read_text(encoding="utf-8")
    lines = script.splitlines()
    read_spef = lines.index(f"read_spef {spef_sta['spef_path']}")
    assert lines[read_spef + 1] == write_sdf_line(spef_sta["sdf_path"])
    assert Path(spef_sta["sdf_path"]).read_text(encoding="utf-8") == "(DELAYFILE)\n"


def test_flat_extraction_of_the_macro_fixture_still_sees_its_interior(tmp_path):
    """The control for the test above: without the abstraction arguments the
    same fixture extracts the macro's interior transistor flat -- so the
    `device_count == 2` there is the abstraction's doing, not the fixture's."""
    gds_path = tmp_path / "TOP.gds"
    _make_routed_macro_layout().write(str(gds_path))

    report = extract_module.run_extract(
        str(gds_path), "sky130", output=str(tmp_path / "flat.spice")
    )

    assert report["abstracted_cells"] == []
    assert report["device_count"] == 3
    assert _device_cells(report) == [
        "macro_block",
        "sky130_fd_sc_hd__inv_1",
        "sky130_fd_sc_hd__inv_1",
    ]

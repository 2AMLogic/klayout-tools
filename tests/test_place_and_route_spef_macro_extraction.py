"""`post_route_spef`'s macro abstraction on a small routed-macro fixture
(issue #9312).

The stubbed argument-forwarding tests are
`tests/test_place_and_route_spef_macro.py`. This module asserts the outcome
on one fixture -- one macro, one inverter, two top-level ports, never the
50k-device case the issue reports:

- **Real `run_extract`** for each pin source `klt extract` resolves a black
  box from (the LEF's `PORT` boxes, labels on the macro's own GDS cell) and
  for a macro with neither: the macro in `abstracted_cells`, none of its
  interior devices in the extraction, and the SPEF still carrying the
  top-level nets and the macro's pins. The OpenSTA session that turns that
  SPEF into an SDF is stubbed, exactly as in `tests/test_place_and_route.py`.
- **A live OpenSTA lane test** (`post-route-sta-live`, `-m live_openroad`)
  runs the pass's real session on a real ODB of that fixture and asserts the
  SDF's `INTERCONNECT` endpoints.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import extract as extract_module
from klayout_tools import place_and_route_sta as pnr_sta
from klayout_tools import post_route_sta
from klayout_tools._openroad_engine import write_sdf_line
from klayout_tools.pdk import lef_files
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_spef_macros import abstract_cell_args
from test_place_and_route import _stub_openroad_success_with_post_route_spef
from test_place_and_route_spef_macro import _write_macro_lef_with_ports
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_LI1 = (67, 20)
_LI1_LABEL = (67, 5)
_LICON1 = (66, 44)
_MCON = (67, 44)
_MET1 = (68, 20)


def test_abstract_cell_args_reads_pin_labels_only_when_the_lef_gives_no_boxes(
    tmp_path,
):
    """A LEF with `PORT` boxes settles the macro without touching the GDS;
    one without (`PATH` ports) is kept only if the macro's *own* cell in the
    routed GDS carries a pin label. A missing or unreadable GDS, or none
    given, counts as no label -- the extraction reports the real read error."""
    boxed = _write_macro_lef_with_ports(
        tmp_path / "boxed.lef", "macro_block", {"A": (0.2, 0.2, 0.8, 0.8)}
    )
    pathed = _write_macro_lef_with_ports(
        tmp_path / "pathed.lef",
        "macro_block",
        {"A": (0.2, 0.2, 0.8, 0.8)},
        shape="PATH",
    )
    labelled = tmp_path / "labelled.gds"
    _make_routed_macro_layout(macro_pin_labels=True).write(str(labelled))
    plain = tmp_path / "plain.gds"
    _make_routed_macro_layout().write(str(plain))
    missing = tmp_path / "missing.gds"

    def args(lef, gds):
        macros = [{"cell_name": "macro_block", "lef": str(lef)}]
        return abstract_cell_args(macros, None if gds is None else str(gds), "sky130")

    assert args(boxed, missing) == (("macro_block",), (str(boxed),))
    assert args(pathed, labelled) == (("macro_block",), (str(pathed),))
    assert args(pathed, plain) == ((), ())
    assert args(pathed, missing) == ((), ())
    assert args(pathed, None) == ((), ())


def _make_routed_macro_layout(*, macro_pin_labels: bool = False) -> kdb.Layout:
    """A `TOP` cell shaped like a DEF->GDS merge's output: one hard macro
    (`macro_block`, an interior NMOS behind two `li1` pin pads), one
    standard-cell inverter (`_123_`), and top-level `li1` routing that joins
    the macro's pins to a top-level port and to the inverter -- each routed
    wire carrying its DEF net name as GDS shape property 1, and each
    top-level port a `li1` label, exactly as the merge emits them.

    The macro carries no pin label of its own, as a foundry macro does not,
    unless ``macro_pin_labels`` draws ``A`` and ``Y`` on its two pads -- the
    in-cell pin source ``klt extract`` resolves a black box from before it
    consults a LEF."""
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
    if macro_pin_labels:
        label(macro, _LI1_LABEL, "A", 500, 500)
        label(macro, _LI1_LABEL, "Y", 3500, 3500)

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


_FIXTURE_DEF = (
    "PINS 2 ;\n"
    "- in_a + NET in_a + DIRECTION INPUT + USE SIGNAL ;\n"
    "- out + NET out + DIRECTION OUTPUT + USE SIGNAL ;\n"
    "END PINS\n"
    "NETS 3 ;\n"
    "- in_a ( PIN in_a ) ( u_macro A ) + USE SIGNAL ;\n"
    "- net_y ( u_macro Y ) ( _123_ A ) + USE SIGNAL ;\n"
    "- out ( PIN out ) ( _123_ Y ) + USE SIGNAL ;\n"
    "END NETS\n"
)


def _run_real_spef_pass(
    tmp_path,
    monkeypatch,
    *,
    lef_shape="RECT",
    pin_labels=False,
    layout=None,
    def_text=_FIXTURE_DEF,
    lef_layers=None,
    with_macro=True,
    pdk_info=None,
    cell_lef=None,
):
    """`_post_route_spef_metrics` over the macro fixture with the **real**
    `run_extract` (recorded, not stubbed); only the OpenSTA session that
    turns the SPEF into an SDF is stubbed. Returns the arguments the pass
    gave `run_extract`, its report, the pass's `spef_sta` block and the
    written SPEF text. ``layout``/``def_text``/``lef_layers`` swap in another
    fixture. ``with_macro=False`` omits the hard macro from the request,
    ``cell_lef`` supplies the standard cells, and ``pdk_info`` is the caller's PDK."""
    gds_path = tmp_path / "TOP.gds"
    if layout is None:
        layout = _make_routed_macro_layout(macro_pin_labels=pin_labels)
    layout.write(str(gds_path))
    lef_path = _write_macro_lef_with_ports(
        tmp_path / "macro_block.lef",
        "macro_block",
        {"A": (0.2, 0.2, 0.8, 0.8), "Y": (3.2, 3.2, 3.8, 3.8)},
        shape=lef_shape,
        layers=lef_layers,
    )
    def_path = tmp_path / "TOP.def"
    def_path.write_text(def_text, encoding="utf-8")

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
        macros=[{"cell_name": "macro_block", "lef": str(lef_path)}]
        if with_macro
        else [],
        pdk_info=pdk_info,
        cell_lef=cell_lef,
    )

    ((kwargs, extraction),) = extractions
    spef_text = Path(spef_sta["spef_path"]).read_text(encoding="utf-8")
    spice_text = (output_dir / "TOP_route_parasitics.spice").read_text(encoding="utf-8")
    return kwargs, extraction, spef_sta, spef_text, lef_path, spice_text


def test_post_route_spef_abstracts_the_macro_and_keeps_its_pins_in_the_spef(
    tmp_path, monkeypatch
):
    """Issue #9312, on a small fixture: the macro lands in the extraction's
    `abstracted_cells` with its pins resolved from the request's own LEF,
    none of its interior devices is extracted (the inverter beside it still
    is -- everything else stays flat), and the SPEF still carries the
    top-level nets with the macro's pins among their `*CONN` entries. The SDF
    is written by the OpenSTA session that reads exactly this SPEF."""
    kwargs, extraction, spef_sta, spef_text, lef_path, _spice = _run_real_spef_pass(
        tmp_path, monkeypatch
    )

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
    _assert_macro_pins_in_spef(spef_text)

    # The SDF is the product of the OpenSTA session that reads this SPEF:
    # `read_spef` immediately precedes `write_sdf` in the generated script.
    script = (tmp_path / "out" / "pnr_TOP_route_spef.tcl").read_text(encoding="utf-8")
    lines = script.splitlines()
    read_spef = lines.index(f"read_spef {spef_sta['spef_path']}")
    marker, write = lines[read_spef + 1 : read_spef + 3]
    assert marker.startswith("catch {close [open ")  # #11743
    assert marker.endswith("/started w]}")
    assert write == write_sdf_line(spef_sta["sdf_path"])


def _assert_macro_pins_in_spef(spef_text: str) -> None:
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


def test_post_route_spef_abstracts_a_macro_whose_pins_are_gds_labels_only(
    tmp_path, monkeypatch
):
    """The pin sources are alternatives: `klt extract` resolves a black box's
    pins from labels on its own GDS cell *or* its LEF's `PORT` boxes. A macro
    whose LEF draws its ports as `PATH` (no box the LEF reader reads) but
    whose GDS cell is labelled `A`/`Y` must still be abstracted -- dropping it
    on the LEF alone left the macro flat, three devices extracted where the
    abstraction gives two, and the stall issue #9312 fixes."""
    kwargs, extraction, _spef_sta, spef_text, lef_path, _spice = _run_real_spef_pass(
        tmp_path, monkeypatch, lef_shape="PATH", pin_labels=True
    )

    assert kwargs["abstract_cell_patterns"] == ("macro_block",)
    assert kwargs["abstract_cell_lef_paths"] == (str(lef_path),)
    (abstracted,) = extraction["abstracted_cells"]
    assert abstracted["cell"] == "macro_block"
    assert abstracted["instance_count"] == 1
    assert abstracted["pin_count"] == 2
    assert abstracted["resolution_source"] == "in_cell_labels"
    assert extraction["device_count"] == 2
    assert _device_cells(extraction) == [
        "sky130_fd_sc_hd__inv_1",
        "sky130_fd_sc_hd__inv_1",
    ]
    _assert_macro_pins_in_spef(spef_text)


def test_post_route_spef_leaves_a_macro_with_no_resolvable_pins_flat(
    tmp_path, monkeypatch
):
    """The one case the pass still extracts flat: neither pin source resolves
    -- `PATH` ports in the LEF and no label on the macro's GDS cell. The real
    extractor would refuse to abstract it (after device recognition has run),
    so the pass leaves it out and completes as before this issue: the macro's
    interior transistor is extracted with the rest."""
    kwargs, extraction, _spef_sta, spef_text, _lef_path, _spice = _run_real_spef_pass(
        tmp_path, monkeypatch, lef_shape="PATH", pin_labels=False
    )

    assert kwargs["abstract_cell_patterns"] == ()
    assert kwargs["abstract_cell_lef_paths"] == ()
    assert extraction["abstracted_cells"] == []
    assert extraction["device_count"] == 3
    _assert_macro_pins_in_spef(spef_text)


@_LIVE_ONLY
def test_live_sdf_carries_the_top_level_port_and_macro_pin_interconnects(
    tmp_path, monkeypatch
):
    """Issue #9312, the SDF half of the small-fixture criterion, against the
    **real** timing writer: the pass's own OpenSTA session (`read_spef`, then
    `write_sdf`) over a real ODB of the fixture -- a macro with directed pins,
    one sky130 inverter, two top-level ports -- fed the SPEF the real
    abstracted extraction wrote. The SDF must carry an `INTERCONNECT` for each
    net's driver-to-load connection, the top-level port and both macro pins
    among the endpoints; a vacuous file (`(DELAYFILE)` and nothing else)
    carries none."""
    liberty_path, _corner, pdk_info = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", "tt_025C_1v80", variant="sky130A"
    )
    lefs = lef_files(
        "sky130_fd_sc_hd", variant=pdk_info["variant"], root=pdk_info["root"]
    )
    gds_path = tmp_path / "TOP.gds"
    _make_routed_macro_layout().write(str(gds_path))
    macro_lef = _write_macro_lef_with_ports(
        tmp_path / "macro_block.lef",
        "macro_block",
        {"A": (0.2, 0.2, 0.8, 0.8), "Y": (3.2, 3.2, 3.8, 3.8)},
        directions={"A": "INPUT", "Y": "OUTPUT"},
    )
    def_path = tmp_path / "TOP.def"
    def_path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        "DESIGN TOP ;\n"
        "UNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 20000 10000 ) ;\n"
        "COMPONENTS 2 ;\n"
        "- u_macro macro_block + PLACED ( 0 0 ) N ;\n"
        "- _123_ sky130_fd_sc_hd__inv_1 + PLACED ( 10000 0 ) N ;\n"
        "END COMPONENTS\n"
        f"{_FIXTURE_DEF}"
        "END DESIGN\n",
        encoding="utf-8",
    )

    # The "route" stage's checkpoint, built by the real engine from the same
    # LEFs and DEF the pass's session will link against.
    checkpoint = tmp_path / "TOP_route.odb"
    build = tmp_path / "build_checkpoint.tcl"
    build.write_text(
        f"read_lef {lefs['tech_lef']}\n"
        f"read_lef {lefs['cell_lef']}\n"
        f"read_lef {macro_lef}\n"
        f"read_def {def_path}\n"
        f"write_db {checkpoint}\n",
        encoding="utf-8",
    )
    built = subprocess.run(
        ["openroad", "-no_init", "-exit", str(build)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    assert checkpoint.is_file()

    abstracted = []
    real_run_extract = extract_module.run_extract

    def recording_run_extract(path, deck_name, **kwargs):
        result = real_run_extract(path, deck_name, **kwargs)
        abstracted.extend(result["abstracted_cells"])
        return result

    monkeypatch.setattr(extract_module, "run_extract", recording_run_extract)
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    spef_sta = pnr_sta._post_route_spef_metrics(
        output_dir=str(output_dir),
        hdl_toplevel="TOP",
        gds_path=str(gds_path),
        def_path=str(def_path),
        cell_library="sky130_fd_sc_hd",
        liberty_path=liberty_path,
        clocks=ClockConstraints(port="in_a", period_ns=1.1),
        checkpoint_in=str(checkpoint),
        write_sdf=True,
        macros=[{"cell_name": "macro_block", "lef": str(macro_lef)}],
        cell_lef=lefs["cell_lef"],
    )

    # The SDF below was written from the abstracted extraction's SPEF, and
    # that SPEF annotated every net of the linked design. The inverter is
    # abstracted too, from the real sky130 library LEF (issue #9324).
    assert [cell["cell"] for cell in abstracted] == [
        "macro_block",
        "sky130_fd_sc_hd__inv_1",
    ]
    assert spef_sta["annotation_complete"], spef_sta["annotation_warning"]
    assert spef_sta["design_nets_annotated"] == spef_sta["design_nets_total"] == 3

    sdf_text = Path(spef_sta["sdf_path"]).read_text(encoding="utf-8")
    connections = re.findall(r"\(INTERCONNECT (\S+) (\S+) ", sdf_text)
    assert connections == [
        ("in_a", "u_macro.A"),  # top-level port -> macro input pin
        ("u_macro.Y", "_123_.A"),  # macro output pin -> inverter input
        ("_123_.Y", "out"),  # inverter output -> top-level port
    ]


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

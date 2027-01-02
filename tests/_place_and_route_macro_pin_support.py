"""The routed fixture of ``test_place_and_route_macro_pin_connectivity.py``: one
hard macro and one standard cell, each on a wire, with stubbed OpenROAD output.
"""

import klayout.db as kdb

from klayout_tools import place_and_route_reports as reports
from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import (
    _setup_sg13g2_success_env,
    _stub_openroad_success,
    _write_tiny_cell_lef,
)
from test_place_and_route_congestion import _wrap_route_stdout

_TECH = """VERSION 5.8 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
LAYER Metal2
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  WIDTH 0.2 ;
  PITCH 0.4 ;
END Metal2
LAYER Via2
  TYPE CUT ;
END Via2
LAYER Metal3
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  WIDTH 0.2 ;
  PITCH 0.4 ;
END Metal3
LAYER Metal4
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  WIDTH 0.2 ;
  PITCH 0.4 ;
END Metal4
LAYER Via4
  TYPE CUT ;
END Via4
LAYER Metal5
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  WIDTH 0.2 ;
  PITCH 0.4 ;
END Metal5
VIA V23
  LAYER Metal2 ; RECT -0.1 -0.1 0.1 0.1 ;
  LAYER Via2 ; RECT -0.05 -0.05 0.05 0.05 ;
  LAYER Metal3 ; RECT -0.1 -0.1 0.1 0.1 ;
END V23
VIA V2
  LAYER Metal4 ; RECT -0.1 -0.1 0.1 0.1 ;
  LAYER Via4 ; RECT -0.05 -0.05 0.05 0.05 ;
  LAYER Metal5 ; RECT -0.1 -0.1 0.1 0.1 ;
END V2
END LIBRARY
"""
_MAP = """Metal2 LEFPIN,NET,SPNET,PIN,VIA 10 0
NAME Metal2/PIN 10 25
Via2 VIA 29 0
Metal3 LEFPIN,NET,SPNET,PIN,VIA 30 0
NAME Metal3/PIN 30 25
Metal4 LEFPIN,NET,SPNET,PIN,VIA 50 0
NAME Metal4/PIN 50 25
Via4 VIA 66 0
Metal5 LEFPIN,NET,SPNET,PIN,VIA 67 0
"""
_PORT = "LAYER Metal2 ; RECT 0 1 0.6 1.6 ;"
_LEF = """VERSION 5.8 ;
MACRO blk
  CLASS BLOCK ;
  {foreign}
  SIZE 2 BY 2 ;
  {before}
  PIN I
    DIRECTION INPUT ;
    PORT
      {port}
    END
  END I
  {after}
END blk
END LIBRARY
"""
_DEF = """VERSION 5.8 ;
DESIGN gcd ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 10000 10000 ) ;
COMPONENTS 2 ;
- u blk + FIXED ( 5000 2000 ) {orient} ;
- c logic + PLACED ( 5000 6000 ) N ;
END COMPONENTS
PINS 2 ;
- A + NET sig + DIRECTION INPUT
  + LAYER {layer} ( -100 -100 ) ( 100 100 ) + PLACED ( 1000 3200 ) N ;
- CTRL + NET CTRL + DIRECTION INPUT
  + LAYER Metal2 ( -100 -100 ) ( 100 100 ) + PLACED ( 1000 6050 ) N ;
END PINS
NETS 2 ;
- sig ( PIN A ) ( u I ) + ROUTED {layer} ( 1000 3200 ) ( {end} 3200 ) {extra} ;
- CTRL ( PIN CTRL ) ( c A ) + ROUTED Metal2 ( 1000 6050 ) ( {control} 6050 ) ;
END NETS
END DESIGN
"""


def _views(root, *, via_in_cell_lef):
    lib = root / "libs.ref/sg13g2_stdcell"
    cell_lef = lib / "lef/sg13g2_stdcell.lef"
    _write_tiny_cell_lef(cell_lef, "logic")
    cells = cell_lef.read_text().replace("met1", "Metal2")
    tech = _TECH
    if via_in_cell_lef:
        start, end = tech.index("VIA V23\n"), tech.index("VIA V2\n")
        cells = cells.replace("MACRO logic", tech[start:end] + "MACRO logic")
        tech = tech[:start] + tech[end:]
        assert "VIA V23\n" in cells
    (lib / "techlef/sg13g2_stdcell__nom.tlef").write_text(tech)
    cell_lef.write_text(cells)
    layout = kdb.Layout()
    cell = layout.create_cell("logic")
    cell.shapes(layout.layer(10, 0)).insert(kdb.Box(0, 0, 100, 100))
    cell.shapes(layout.layer(10, 25)).insert(kdb.Text("A", 50, 50))
    layout.write(str(lib / "gds/sg13g2_stdcell.gds"))
    tech = root / "libs.tech/klayout/tech"
    tech.mkdir(parents=True)
    (tech / "ihp-sg13g2C.map").write_text(_MAP)


def _macro_view(path, view):
    layout = kdb.Layout()
    cell = layout.create_cell("blk")
    metal = cell.shapes(layout.layer(10, 0))
    labels = cell.shapes(layout.layer(10, 25))
    if view != "missing":
        metal.insert(kdb.Box(0, 1000, 600, 1600))
    if view in ("labeled", "duplicate"):
        labels.insert(kdb.Text("I", 300, 1300))
    if view in ("missing", "split", "duplicate", "remote-label"):
        metal.insert(kdb.Box(1000, 1000, 1600, 1600))
    if view in ("duplicate", "remote-label"):
        labels.insert(kdb.Text("I", 1300, 1300))
    if view == "via":  # V23, apart from the first pad
        for layer, half in ((10, 100), (29, 50), (30, 100)):
            box = kdb.Box(1300 - half, 1300 - half, 1300 + half, 1300 + half)
            cell.shapes(layout.layer(layer, 0)).insert(box)
    if view == "stacked-vias":  # V23 and V2, with no cut between them
        for layer, half in ((10, 100), (29, 50), (30, 100), (50, 100), (66, 50)):
            box = kdb.Box(100 - half, 1200 - half, 100 + half, 1200 + half)
            cell.shapes(layout.layer(layer, 0)).insert(box)
        cell.shapes(layout.layer(67, 0)).insert(kdb.Box(0, 1100, 200, 1300))
    layout.write(str(path))


def _route(
    tmp_path,
    monkeypatch,
    *,
    view="abstract",
    foreign="",
    port=_PORT,
    orient="N",
    layer="Metal2",
    end=5100,
    control=5050,
    extra="",
    master="blk",
    lef_name="blk.lef",
    comment=b"",
    before="",
    after="",
    via_in_cell_lef=False,
    adjacent_lef=None,
    **options,
):
    macro = {"instance": "u", "cell": "blk", "lef": lef_name, "x_um": 5, "y_um": 2}
    lef = _LEF.replace("blk", master).format(
        foreign=foreign, port=port, before=before, after=after
    )
    (tmp_path / lef_name).write_bytes(comment + lef.encode())
    if adjacent_lef is not None:
        directory = tmp_path / ".klt/place-and-route"
        directory.mkdir(parents=True)
        (directory / "extra.lef").write_bytes(adjacent_lef)
    if view != "abstract":
        macro["gds"] = "blk.gds"
        _macro_view(tmp_path / "blk.gds", view)
    request = _setup_sg13g2_success_env(
        tmp_path, monkeypatch, macros=[macro], **options
    )
    _views(tmp_path / "install/ihp-sg13g2C", via_in_cell_lef=via_in_cell_lef)
    definition = _DEF.format(
        orient=orient, layer=layer, end=end, control=control, extra=extra
    )
    _stub_openroad_success(
        monkeypatch,
        def_text=definition,
        verilog_text="module gcd(A, CTRL); input A, CTRL; wire sig; assign sig = A; "
        "blk u(.I(sig)); logic c(.A(CTRL)); endmodule\n",
    )
    _wrap_route_stdout(
        monkeypatch,
        f"{reports.ROUTING_COMPLETENESS_BEGIN}\n"
        "KLT_ROUTING_COMPLETENESS signal_nets=2 unrouted=0\n"
        f"{reports.ROUTING_COMPLETENESS_END}",
        {},
    )
    report = run_place_and_route(request)
    comp = report["congestion"]["completeness"]
    return (
        report["status"],
        comp["partially_routed_net_count"],
        comp["pin_connectivity"],
    )

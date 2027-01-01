"""Hard-macro signal terminals in the real DEF-to-GDS route audit (#12518)."""

import klayout.db as kdb
import pytest

from klayout_tools import place_and_route_reports as reports
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_macro_pin_connectivity import _port_vias
from test_place_and_route import (
    _setup_sg13g2_success_env,
    _stub_openroad_success,
    _write_tiny_cell_lef,
)
from test_place_and_route_congestion import _wrap_route_stdout
from test_place_and_route_pin_connectivity import audit_process as audit_process

pytestmark = pytest.mark.usefixtures("real_build_identity_git", "audit_process")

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
# No WIDTH of its own: the technology LEF supplies 0.2 um.
_PATH = "LAYER Metal2 ; PATH 0.1 1.3 0.5 1.3 ;"
_OTHER_PIN = "PIN {0} DIRECTION INPUT ; PORT {1} ; END END {0}"
# A via of another pin, on the wire. V2 is at the same point, two layers up.
_OTHER_VIA = _OTHER_PIN.format("B", "VIA 0.1 1.2 V23")
# The macro LEF's own via. KLayout also names V23 with MASK 1 this way.
_LOCAL_VIA = b"""VIA V23_1_0_0
  LAYER Metal4 ; RECT -0.1 -0.1 0.1 0.1 ;
  LAYER Via4 ; RECT -0.05 -0.05 0.05 0.05 ;
  LAYER Metal5 ; RECT -0.1 -0.1 0.1 0.1 ;
END V23_1_0_0
"""
# Both on one point. With a FOREIGN the merge draws neither, so it accepts them.
_SAME_VIA_CELL = {
    "foreign": "FOREIGN blk 0 0 ;",
    "port": "VIA 0.1 1.2 V23_1_0_0 ;",
    "after": _OTHER_PIN.format("B", "VIA MASK 1 0.1 1.2 V23"),
    "comment": _LOCAL_VIA,
}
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


def _views(root):
    lib = root / "libs.ref/sg13g2_stdcell"
    (lib / "techlef/sg13g2_stdcell__nom.tlef").write_text(_TECH)
    cell_lef = lib / "lef/sg13g2_stdcell.lef"
    _write_tiny_cell_lef(cell_lef, "logic")
    cell_lef.write_text(cell_lef.read_text().replace("met1", "Metal2"))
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
    **options,
):
    macro = {"instance": "u", "cell": "blk", "lef": lef_name, "x_um": 5, "y_um": 2}
    lef = _LEF.replace("blk", master).format(
        foreign=foreign, port=port, before=before, after=after
    )
    (tmp_path / lef_name).write_bytes(comment + lef.encode())
    if view != "abstract":
        macro["gds"] = "blk.gds"
        _macro_view(tmp_path / "blk.gds", view)
    request = _setup_sg13g2_success_env(
        tmp_path, monkeypatch, macros=[macro], **options
    )
    _views(tmp_path / "install/ihp-sg13g2C")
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


@pytest.mark.parametrize("view", ["abstract", "unlabeled", "labeled"])
@pytest.mark.parametrize(
    "orient,foreign,end", [("N", "", 5100), ("FN", "FOREIGN blk 0 0 ;", 6500)]
)
def test_wire_reaches_edge_of_placed_port(
    tmp_path, monkeypatch, view, orient, foreign, end
):
    status, partial, check = _route(
        tmp_path, monkeypatch, view=view, orient=orient, foreign=foreign, end=end
    )
    assert check["status"] == "checked", check
    assert check["checked_net_count"] == 2
    assert not check.get("unresolved_nets")
    assert check["open_nets"] == []
    assert (status, partial) == ("ok", 0)


@pytest.mark.parametrize(
    "case",
    [
        {"view": "unlabeled", "end": 4000},
        {"view": "labeled", "end": 4000},
        {"view": "unlabeled", "layer": "Metal3"},
        # The only label proves a different pad than the LEF would suggest.
        {"view": "remote-label"},
        {"view": "unlabeled", "end": 4000, "comment": b"# \xa9 Vendor\n"},
        {"view": "unlabeled", "end": 4000, "lef_name": "blk.plef"},
        {"view": "unlabeled", "end": 4000, "lef_name": "blk.lef.txt"},
        {"view": "unlabeled", "end": 4000, "lef_name": "a" * 252},
        {"view": "unlabeled", "end": 4000, "foreign": "FOREIGN blk 0 0 ;"},
        {"view": "unlabeled", "end": 4000, "foreign": "FOREIGN blk ( 0 0 ) ;"},
        {"view": "unlabeled", "end": 4000, "foreign": "FOREIGN blk ( 0 0 ) n ;"},
        {"view": "unlabeled", "end": 4000, "port": _PATH},
        {"view": "unlabeled", "end": 4000, "port": "VIA 0.3 1.3 V23 ;"},
        {"view": "stacked-vias", "port": "VIA 0.1 1.2 V2 ;", "after": _OTHER_VIA},
        {"view": "stacked-vias", **_SAME_VIA_CELL},
    ],
    ids=[
        "gap",
        "labeled-gap",
        "wrong-layer",
        "prefer-label",
        "non-utf8-lef",
        "plef",
        "lef-txt",
        "long-lef-name",
        "foreign",
        "foreign-parentheses",
        "foreign-orientation",
        "default-width-path",
        "port-via",
        "port-via-above-another",
        "port-via-named-like-a-masked-one",
    ],
)
def test_isolated_drawn_pad_fails_route(tmp_path, monkeypatch, case):
    status, partial, check = _route(tmp_path, monkeypatch, **case)
    assert check["status"] == "open", check
    assert check["checked_net_count"] == 2
    (opened,) = check["open_nets"]
    assert opened["net"] == "sig"
    assert opened["affected_pins"] == [{"instance": "u", "pin": "I"}]
    assert (status, partial) == ("failed", 1)


@pytest.mark.parametrize("view", ["abstract", "unlabeled"])
@pytest.mark.parametrize(
    "lef", [{"comment": b"# \xa9 Vendor\n"}, {"lef_name": "blk.Lef"}]
)
def test_accepted_lef_resolves_connected_pin(tmp_path, monkeypatch, view, lef):
    status, partial, check = _route(tmp_path, monkeypatch, view=view, **lef)
    assert (status, partial, check["status"]) == ("ok", 0, "checked"), check
    assert check["checked_net_count"] == 2


def test_unusable_lef_geometry_names_file_and_error(tmp_path, monkeypatch):
    _, _, check = _route(
        tmp_path, monkeypatch, view="unlabeled", foreign="FOREIGN blk 0 0 E ;"
    )
    assert check["status"] == "unchecked"
    lef = tmp_path / "blk.lef"
    assert f"from '{lef}': rotated FOREIGN frame" in check["reason"]


def test_undefined_port_via_names_pin_and_via(tmp_path, monkeypatch):
    """The other contact is connected, but this one could be on another island."""
    _, _, check = _route(
        tmp_path,
        monkeypatch,
        view="unlabeled",
        port=_PORT + " VIA 1.3 1.3 NOPE ;",
        # Unused, so not a reason why a net is unresolved.
        after=_OTHER_PIN.format("B", "VIA 1 1 ALSO_UNDEFINED"),
    )
    assert check["status"] == "unchecked"
    lef = tmp_path / "blk.lef"
    assert f"from '{lef}': pin I: VIA '1.3 1.3 NOPE' was not placed" in check["reason"]
    assert "ALSO_UNDEFINED" not in check["reason"]


def test_port_vias_belong_to_their_own_pin():
    body = """
      PIN VIA DIRECTION INPUT ; PORT LAYER VIA ; RECT 0 0 1 1 ; END END VIA
      PIN A PORT LAYER VIA SPACING 1 ; via 1 2 V12 ; VIA ( 3 4 ) V23 ; END
        PORT VIA MASK 1 5 6 V12 ; VIA iterate mask 2 5 6 V12 DO 2 BY 1 STEP 1 0 ; END
      END A
      OBS VIA 7 8 V12 ; END
      PIN pin PORT LAYER M1 ; RECT 0 0 1 1 ; END END pin
      PIN B PORT VIA 9 9 V12 ; END END B
      PIN obs PORT VIA 1 1 V12 ; END END obs PIN C PORT VIA 2 2 V12;END END C
    """
    assert _port_vias(body) == [
        ("A", "1 2 V12"),
        ("A", "( 3 4 ) V23"),
        ("A", "5 6 V12"),
        ("A", "iterate 5 6 V12 DO 2 BY 1 STEP 1 0"),
        ("B", "9 9 V12"),
        ("obs", "1 1 V12"),
        ("C", "2 2 V12"),
    ]


@pytest.mark.parametrize("view", ["abstract", "unlabeled"])
def test_via_landing_on_pin_layer_counts(tmp_path, monkeypatch, view):
    status, partial, check = _route(
        tmp_path, monkeypatch, view=view, layer="Metal3", extra="V23"
    )
    assert (status, partial, check["status"]) == ("ok", 0, "checked")


@pytest.mark.parametrize(
    "case",
    [
        {"master": "vendor", "output_dbu_um": 0.0005},
        {
            "foreign": "FOREIGN blk 0 1 ; ORIGIN 0 0.8 ;",
            "port": "LAYER Metal2 ; RECT 0 0.2 0.6 0.8 ;",
        },
        {
            "foreign": "FOREIGN blk ( 0 1 ) ; ORIGIN 0 0.8 ;",
            "port": "VIA ( 0.1 0.4 ) V23 ;",
        },
        {"port": _PATH},
        # Connected by the upper landing of the PORT's own via.
        {"layer": "Metal3", "port": "VIA 0.1 1.2 V23 ;"},
        {"port": "VIA ITERATE MASK 1 0.1 1.2 V23 DO 3 BY 2 STEP 0.3004 0.2 ;"},
        {"port": "VIA ITERATE 0.1 1.2 V23 DO +1 BY 1 STEP 0 0 ;"},
        {
            "layer": "Metal4",
            "port": "VIA 0.1 1.2 V23_1_0_0 ;",
            "comment": _LOCAL_VIA,
        },
        {"port": "LAYER Metal2 ; POLYGON 0 1 0.6 1 0.6 1.2 0.2 1.2 0.2 1.6 0 1.6 ;"},
    ],
    ids=[
        "bound-lef-finer-dbu",
        "foreign-origin",
        "foreign-origin-via",
        "default-width-path",
        "via-upper-landing",
        "via-array",
        "via-array-signed-count",
        "via-defined-in-macro-lef",
        "polygon",
    ],
)
def test_placed_port_geometry(tmp_path, monkeypatch, case):
    status, partial, check = _route(tmp_path, monkeypatch, **case)
    assert (status, partial, check["status"]) == ("ok", 0, "checked")


@pytest.mark.parametrize(
    "case",
    [
        {"end": 4000},
        {"port": "LAYER Unmapped ; RECT 0 1 0.6 1.6 ;"},
        {"foreign": "FOREIGN blk 0 0 ; ORIGIN 0 0.8 ;"},
        {"foreign": "FOREIGN blk 0 0 E ;"},
        {"layer": "Metal3"},
        {"orient": "FN", "end": 5100},
        # The wire crosses the bounding box, in the polygon's empty notch.
        {"port": "LAYER Metal2 ; POLYGON 0 1.4 0.4 1.4 0.4 1 0.6 1 0.6 1.6 0 1.6 ;"},
        {"view": "missing"},
        {"view": "duplicate"},
        {"view": "split", "port": _PORT + " RECT 1 1 1.6 1.6 ;"},
        {"view": "split", "port": _PORT + " PATH 1.1 1.3 1.5 1.3 ;"},
        {"view": "via", "port": _PORT + " VIA 1.3 1.3 V23 ;"},
        {"view": "via", "port": "VIA ITERATE 0.3 1.3 V23 DO 2 BY 1 STEP 1 0 ;"},
        {
            "view": "via",
            "port": _PORT + " VIA 1.3 1.3 V23 ;",
            "before": _OTHER_PIN.format("pin", "LAYER Metal2 ; RECT 1.7 1.7 1.8 1.8"),
        },
        # The wire only reaches a via of something else.
        {"port": "VIA 0.1 1.2 V2 ;", "after": _OTHER_VIA},
        {"port": "VIA 0.1 1.2 V2 ;", "after": "OBS VIA 0.1 1.2 V23 ; END"},
        {"view": "unlabeled", "port": "VIA 0.1 1.2 V ; VIA 0.1 1.2 V23 ;"},
        _SAME_VIA_CELL,
        # Both segments are in the same DEF net and hit a single LEF RECT.
        {"extra": "NEW Metal2 ( 5500 3200 ) ( 5800 3200 )"},
    ],
    ids=[
        "gap",
        "unmapped",
        "shifted-gap",
        "unsupported-foreign-rotation",
        "wrong-layer",
        "mirror-gap",
        "polygon",
        "missing-pad",
        "duplicate-label",
        "disconnected-pads",
        "disconnected-path-pad",
        "disconnected-via-pad",
        "disconnected-via-array",
        "disconnected-via-after-pin-named-pin",
        "via-above-another-pin",
        "via-above-obstruction",
        "undefined-via-name-prefix",
        "via-named-like-a-masked-one",
        "disconnected-wires",
    ],
)
def test_unresolved_macro_keeps_other_confirmed_open(tmp_path, monkeypatch, case):
    status, partial, check = _route(tmp_path, monkeypatch, control=4000, **case)
    assert check["status"] == "unchecked", check
    assert "macro pin" in check["reason"]
    assert check["unresolved_nets"] == [
        {"net": "sig", "pins": [{"instance": "u", "pin": "I"}]}
    ]
    assert check["checked_net_count"] == 1
    (opened,) = check["open_nets"]
    assert opened["net"] == "CTRL"
    assert opened["affected_pins"] == [{"instance": "c", "pin": "A"}]
    assert (status, partial) == ("failed", None)

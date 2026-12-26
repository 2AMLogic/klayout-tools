"""A ``--abstract-cell-lef`` ``PORT`` on a substrate layer is a body
declaration, not a routing pad (issue #10174).

Since #9969 a role-less access point counts a cross-layer probe hit as a
landing when the abstracted instance draws its own conductor under the
point. A sky130 antenna diode's ``VNB`` declares two ``pwell`` boxes whose
centres lie over the cell's own ``DIODE`` pad and over its own ``VGND``
rail, so both probes landed and the join merged the protected net into the
ground rail. A pin whose every box is on a substrate layer is bound to the
substrate net without probing at all (issue #10972, covered in
``test_abstract_substrate_pin_binding.py``). In a pin that also declares a
routing box the substrate box is still probed: only the landing, and with
it the join, is withdrawn.
"""

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from test_abstract_lef_pin_layer import _instance_pin_nets
from test_extract import _write_gds

#: ``PORT`` rectangles of the substrate pin, as ``(LAYER, RECT arguments in
#: um)``. Both ``pwell`` box centres lie over the cell's own conductors: the
#: large one over the ``DIODE`` pad, the small one over the ``VGND`` rail.
_PWELL_OVER_DIODE = ("pwell", "0.025 0.065 0.915 1.015")
_PWELL_OVER_RAIL = ("pwell", "0.145 -0.085 0.315 0.065")

#: A routed port on the rail beside the substrate boxes: the pin then has a
#: box that is no body declaration, as nine ``sky130_fd_sc_hd`` ``VGND`` pins do.
_LI1_ON_RAIL = ("li1", "0.000 -0.085 0.200 0.085")

#: Enough of a KLayout LEF/DEF map for ``lef_layer_probe_roles`` to resolve.
_LI1_MAP_FILE = "li1 LEFPIN,NET,SPNET,PIN,VIA 67 20\n"


def _dio_lef(*ports: tuple[str, str]) -> str:
    """A ``MACRO SC_DIO`` whose only pin, ``VNB``, declares ``ports``."""
    body = "".join(
        f"    PORT\n      LAYER {layer} ;\n        RECT {rect} ;\n    END\n"
        for layer, rect in ports
    )
    return (
        "VERSION 5.7 ;\nMACRO SC_DIO\n  ORIGIN 0.000 0.000 ;\n"
        "  SIZE 0.920 BY 2.465 ;\n  PIN VNB\n    USE GROUND ;\n"
        f"{body}  END VNB\nEND SC_DIO\n"
    )


def _diode_like_layout() -> kdb.Layout:
    """A diode-like abstracted cell with no MOS body, beside a sink its
    ``DIODE`` pad reaches by a route that touches neither rail."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    dio = layout.create_cell("SC_DIO")
    sink = layout.create_cell("SC_SINK")
    li, label = layout.layer(67, 20), layout.layer(67, 5)
    dio.shapes(li).insert(kdb.Box(85, 255, 835, 2465))
    dio.shapes(li).insert(kdb.Box(0, -85, 920, 85))
    dio.shapes(label).insert(kdb.Text("DIODE", kdb.Trans(460, 1700)))
    dio.shapes(label).insert(kdb.Text("VGND", kdb.Trans(460, 0)))
    sink.shapes(li).insert(kdb.Box(-200, -200, 200, 200))
    sink.shapes(label).insert(kdb.Text("S", kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(dio.cell_index(), kdb.Trans()))
    top.insert(kdb.CellInstArray(sink.cell_index(), kdb.Trans(3000, 2000)))
    top.shapes(li).insert(kdb.Box(700, 1900, 3100, 2100))
    top.shapes(li).insert(kdb.Box(-2000, -85, 100, 85))
    top.shapes(label).insert(kdb.Text("VGND", kdb.Trans(-1500, 0)))
    return layout


@pytest.mark.parametrize("layer_map", [False, True], ids=["no-map", "mapped"])
def test_substrate_box_over_own_pads_does_not_join_the_signal_into_the_rail(
    tmp_path, layer_map
):
    """Both ``pwell`` probes hit the instance's own li1 -- the ``DIODE`` pad
    under the large box, the ``VGND`` rail under the small one -- which
    #9969's own-conductor test took as a landing on both sides. The ``li1``
    box keeps the pin a probed one."""
    path = _write_gds(_diode_like_layout(), tmp_path / "diode.gds")
    lef_path = tmp_path / "diode.lef"
    lef_path.write_text(_dio_lef(_PWELL_OVER_DIODE, _PWELL_OVER_RAIL, _LI1_ON_RAIL))
    pdk = {}
    if layer_map:
        tech = tmp_path / "pdk" / "sky130A" / "libs.tech" / "klayout" / "tech"
        tech.mkdir(parents=True)
        (tech / "sky130A.map").write_text(_LI1_MAP_FILE)
        pdk = {"pdk_variant": "sky130A", "pdk_root": str(tmp_path / "pdk")}
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "diode.spice"),
        abstract_cell_patterns=("SC_*",),
        abstract_cell_lef_paths=(str(lef_path),),
        **pdk,
    )
    dio = _instance_pin_nets(report, "SC_DIO", "SC_DIO_0")
    (sink,) = _instance_pin_nets(report, "SC_SINK", "SC_SINK_0").values()
    assert dio["VGND"] == "VGND"
    assert dio["DIODE"] != "VGND" and sink == dio["DIODE"]
    warnings = report["warnings"]
    assert not any("joined routed pads" in w and "SC_DIO_0.VNB" in w for w in warnings)
    (kept,) = [w for w in warnings if "kept separate" in w]
    assert "SC_DIO_0.VNB: VGND and " in kept

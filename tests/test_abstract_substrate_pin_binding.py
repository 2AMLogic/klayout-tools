"""A ``--abstract-cell-lef`` pin on a substrate layer is bound to the deck's
substrate global without probing, whatever the cell's body score (issue
#10972).

The no-probe binding of issue #4571 covered only the LEF-merged ``VNB`` of a
cell that draws an untapped substrate-formed MOS body
(``_abstract_cell_global_net_ports``). A fill cell draws no device and an
antenna diode's ``VNB`` box sits over its own signal pad, so both were still
probed and the pin landed on whatever conductor the probe met inside the
cell: one pin name on several nets in a routed block. The binding now also
covers a cell with a substrate tie of its own and a cell whose pins all come
from the LEF.
"""

import klayout.db as kdb

from klayout_tools.extract import run_extract
from test_abstract_lef_pin_layer import _instance_pin_nets
from test_abstract_substrate_pin_lef_merge import _LEF_WITH_VNB
from test_abstract_substrate_port_landing import (
    _PWELL_OVER_DIODE,
    _PWELL_OVER_RAIL,
    _dio_lef,
    _diode_like_layout,
)
from test_extract import _make_abstract_cells_layout, _write_gds

_FILL_LEF = """\
VERSION 5.7 ;
MACRO SC_FILL
  ORIGIN 0.000 0.000 ;
  SIZE 2.000 BY 2.000 ;
  PIN VPB
    PORT
      LAYER nwell ;
        RECT -0.200 1.100 2.200 2.200 ;
    END
  END VPB
  PIN VNB
    USE GROUND ;
    PORT
      LAYER pwell ;
        RECT 0.400 0.050 1.600 0.350 ;
    END
  END VNB
END SC_FILL
"""

#: The cell of ``test_abstract_cells_falls_back_to_lef_abstract``: an NMOS
#: with li1 pads and no label, so every pin comes from the LEF. ``VNB``'s
#: ``pwell`` box is the ``Y`` pad's own rectangle.
_LEF_ONLY_LEF = """\
VERSION 5.7 ;
MACRO LEF_BUF
  ORIGIN 0.000 0.000 ;
  SIZE 2.000 BY 1.000 ;
  PIN Y
    PORT
      LAYER li1 ;
        RECT 0.000 0.200 0.400 0.800 ;
    END
  END Y
  PIN A
    PORT
      LAYER li1 ;
        RECT 1.600 0.200 2.000 0.800 ;
    END
  END A
  PIN VNB
    USE GROUND ;
    PORT
      LAYER pwell ;
        RECT 0.000 0.200 0.400 0.800 ;
    END
  END VNB
END LEF_BUF
"""

#: ``_LEF_WITH_VNB`` with a routing box beside the ``pwell`` one: not a body
#: declaration.
_MIXED_VNB_LEF = _LEF_WITH_VNB.replace(
    "        RECT 0.210 0.105 1.140 1.015 ;\n",
    "        RECT 0.210 0.105 1.140 1.015 ;\n"
    "    END\n"
    "    PORT\n"
    "      LAYER li1 ;\n"
    "        RECT 0.000 0.200 0.400 0.800 ;\n",
)


def _run(tmp_path, tag, layout, lef, patterns=("SC_*",)):
    path = _write_gds(layout, tmp_path / f"{tag}.gds")
    lef_path = tmp_path / f"{tag}.lef"
    lef_path.write_text(lef)
    return run_extract(
        path,
        "sky130",
        output=str(tmp_path / f"{tag}.spice"),
        abstract_cell_patterns=patterns,
        abstract_cell_lef_paths=(str(lef_path),),
    )


def _fill_row() -> kdb.Layout:
    """Two ``SC_FILL`` instances, each on its own parent-named rails.

    The cell draws two labelled li1 rails and an n-well but no MOS body.
    Its LEF ``pwell`` box (centre ``(1000, 200)``) lies over its own
    ``VGND`` rail -- the ``sky130_fd_sc_hd__fill_1`` shape. A met1 landing
    on each rail names it in ``TOP``.
    """
    layout = kdb.Layout()
    fill = layout.create_cell("SC_FILL")
    li, text = layout.layer(67, 20), layout.layer(67, 5)
    fill.shapes(li).insert(kdb.Box(0, 0, 2000, 400))
    fill.shapes(text).insert(kdb.Text("VGND", kdb.Trans(1000, 200)))
    fill.shapes(li).insert(kdb.Box(0, 1600, 2000, 2000))
    fill.shapes(text).insert(kdb.Text("VPWR", kdb.Trans(1000, 1800)))
    fill.shapes(layout.layer(64, 20)).insert(kdb.Box(-200, 1100, 2200, 2200))
    top = layout.create_cell("TOP")
    for index in range(2):
        x = index * 3000
        top.insert(kdb.CellInstArray(fill.cell_index(), kdb.Trans(x, 0)))
        for net, y in ((f"GND{index}", 200), (f"PWR{index}", 1800)):
            top.shapes(layout.layer(67, 44)).insert(
                kdb.Box(x + 800, y - 100, x + 1200, y + 100)
            )
            top.shapes(layout.layer(68, 20)).insert(
                kdb.Box(x + 700, y - 200, x + 1300, y + 200)
            )
            top.shapes(layout.layer(68, 5)).insert(
                kdb.Text(net, kdb.Trans(x + 1000, y))
            )
    return layout


def _lef_only_layout() -> kdb.Layout:
    """``LEF_BUF`` -- an NMOS with li1 pads and no label -- routed to
    ``IN``/``OUT`` by the parent, so the LEF alone supplies its pins."""
    layout = kdb.Layout()
    leaf = layout.create_cell("LEF_BUF")
    for layer, datatype, box in (
        (65, 20, kdb.Box(0, 0, 2000, 1000)),
        (66, 20, kdb.Box(800, -200, 1200, 1200)),
        (66, 44, kdb.Box(100, 300, 300, 700)),
        (66, 44, kdb.Box(1700, 300, 1900, 700)),
        (67, 20, kdb.Box(0, 200, 400, 800)),
        (67, 20, kdb.Box(1600, 200, 2000, 800)),
    ):
        leaf.shapes(layout.layer(layer, datatype)).insert(box)
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(0, 0)))
    for layer, datatype, box in (
        (67, 44, kdb.Box(1700, 300, 1900, 700)),
        (68, 20, kdb.Box(1600, 200, 2000, 800)),
        (67, 44, kdb.Box(100, 300, 300, 700)),
        (68, 20, kdb.Box(0, 200, 400, 800)),
    ):
        top.shapes(layout.layer(layer, datatype)).insert(box)
    for net, x in (("IN", 1800), ("OUT", 200)):
        top.shapes(layout.layer(68, 5)).insert(kdb.Text(net, kdb.Trans(x, 500)))
    return layout


def _tied_layout() -> kdb.Layout:
    """The label-carrying NMOS cell with a substrate tie of its own: a tap
    below the transistor, contacted up to a labelled li1 pad (issue #1911's
    "draws its own tie" fixture)."""
    layout = _make_abstract_cells_layout()
    leaf = layout.cell("SC_BUF")
    leaf.shapes(layout.layer(65, 44)).insert(kdb.Box(0, -1200, 2000, -400))
    leaf.shapes(layout.layer(66, 44)).insert(kdb.Box(800, -1000, 1200, -600))
    leaf.shapes(layout.layer(67, 20)).insert(kdb.Box(700, -1100, 1300, -500))
    leaf.shapes(layout.layer(67, 5)).insert(kdb.Text("VB", kdb.Trans(1000, -800)))
    return layout


def _isolated_warning(report):
    return [
        w
        for w in report["warnings"]
        if "substrate-role pin" in w and "isolated node" in w
    ]


def test_fill_cell_without_a_device_body_binds_the_lef_substrate_pin(tmp_path):
    """AC: the ``pwell`` box lies over the cell's own ``VGND`` rail, where
    the probe bound the pin. It now reaches ``vsubs`` on every instance; the
    rail pins keep their parent nets and the pin count is unchanged."""
    report = _run(tmp_path, "fill", _fill_row(), _FILL_LEF)

    (entry,) = report["abstracted_cells"]
    assert entry["pin_count"] == 4
    assert entry["resolution_source"] == "in_cell_labels"
    assert entry["lef_path"] is not None
    for index, rails in enumerate((("GND0", "PWR0"), ("GND1", "PWR1"))):
        pins = _instance_pin_nets(report, "SC_FILL", f"SC_FILL_{index}")
        assert pins["VNB"] == "vsubs"
        assert (pins["VGND"], pins["VPWR"]) == rails
    # One pin name on one net: no tie, and no body port left unresolved.
    assert not [w for w in report["warnings"] if "tied" in w or "collapsed" in w]
    assert not [
        w
        for w in report["warnings"]
        if "resolve only through the deck's synthesized global net" in w
    ]
    # The binding count includes the newly bound instances.
    (bound,) = _isolated_warning(report)
    assert (
        "bound 2 substrate-role pin(s) (2 instances across 1 cell type: SC_FILL)"
        in bound
    )


def test_diode_shaped_cell_binds_the_substrate_pin_and_keeps_its_signal(tmp_path):
    """AC: both ``pwell`` boxes lie over the cell's own conductors -- the
    ``DIODE`` pad and the ``VGND`` rail -- where the probe bound the pin.
    ``VNB`` reaches ``vsubs``; the signal pin keeps its own net, apart from
    the rail."""
    report = _run(
        tmp_path,
        "diode",
        _diode_like_layout(),
        _dio_lef(_PWELL_OVER_DIODE, _PWELL_OVER_RAIL),
    )

    dio = _instance_pin_nets(report, "SC_DIO", "SC_DIO_0")
    (sink,) = _instance_pin_nets(report, "SC_SINK", "SC_SINK_0").values()
    assert dio["VNB"] == "vsubs"
    assert dio["VGND"] == "VGND"
    assert dio["DIODE"] != "VGND" and sink == dio["DIODE"]
    assert not [w for w in report["warnings"] if "SC_DIO_0.VNB" in w]


def test_cell_with_its_own_substrate_tie_binds_the_lef_substrate_pin(tmp_path):
    """AC: a tie of the cell's own scores no global-net port, so the merged
    ``VNB`` was probed and found no conductor at its box centre."""
    report = _run(tmp_path, "tied", _tied_layout(), _LEF_WITH_VNB, ("SC_BUF",))

    (entry,) = report["abstracted_cells"]
    assert entry["pin_count"] == 4
    assert entry["resolution_source"] == "in_cell_labels"
    for index in range(2):
        pins = _instance_pin_nets(report, "SC_BUF", f"SC_BUF_{index}")
        assert pins["VNB"] == "vsubs"
        assert (pins["A"], pins["Y"]) == (f"INST{index + 1}_A", f"INST{index + 1}_Y")
        assert pins["VB"] != "vsubs"
    assert not [w for w in report["warnings"] if "pin 'VNB'" in w]


def test_lef_only_cell_binds_its_substrate_layer_pin(tmp_path):
    """AC: no label of the cell names any pin, so nothing is "merged" and
    the binding used to see no candidate. ``VNB``'s box is the ``Y`` pad's
    own rectangle, where the probe bound it to ``OUT``."""
    report = _run(tmp_path, "lef_only", _lef_only_layout(), _LEF_ONLY_LEF, ("LEF_BUF",))

    (entry,) = report["abstracted_cells"]
    assert entry["pin_count"] == 3
    assert entry["resolution_source"] == "lef_abstract"
    pins = _instance_pin_nets(report, "LEF_BUF", "LEF_BUF_0")
    assert (pins["A"], pins["Y"], pins["VNB"]) == ("IN", "OUT", "vsubs")
    assert not [w for w in report["warnings"] if "tied" in w or "pin 'VNB'" in w]
    (bound,) = _isolated_warning(report)
    assert (
        "bound 1 substrate-role pin(s) (1 instance across 1 cell type: LEF_BUF)"
        in bound
    )


def test_substrate_box_beside_a_routing_box_stays_a_probed_pin(tmp_path):
    """A ``VNB`` that also declares an ``li1`` box is a routed pin by the
    LEF's own declaration: it is not bound, and the untapped body it does
    not carry keeps its warning (issue #1911)."""
    report = _run(
        tmp_path, "mixed", _make_abstract_cells_layout(), _MIXED_VNB_LEF, ("SC_BUF",)
    )

    for index in range(2):
        pins = _instance_pin_nets(report, "SC_BUF", f"SC_BUF_{index}")
        assert pins["VNB"] == pins["Y"] != "vsubs"
    (warning,) = [
        w
        for w in report["warnings"]
        if "resolve only through the deck's synthesized global net" in w
    ]
    assert "cell type 'SC_BUF'" in warning
    assert "1 port(s)" in warning
    assert _isolated_warning(report) == []

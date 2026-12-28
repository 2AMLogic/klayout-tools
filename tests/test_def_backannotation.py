"""GF180 hierarchical DEF back-annotation, checked on the reopened streams."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.gf180mcu_ppolyf_dw import Cell
from klayout_tools._layout import region
from klayout_tools.def_backannotation import backannotate_def
from klayout_tools.lvs import run_lvs

M1 = (34, 0)
CUT = (35, 0)
M2 = (36, 0)


def _lef(tmp, missing_cut):
    lef = tmp / "res.lef"
    cut = "" if missing_cut else "LAYER V1 ; RECT -0.1 -0.1 0.1 0.1 ;"
    lef.write_text(f"""VERSION 5.8 ;
UNITS
 DATABASE MICRONS 1000 ;
END UNITS
LAYER M1
 TYPE ROUTING ; DIRECTION HORIZONTAL ; WIDTH 0.4 ; PITCH 1 ;
END M1
LAYER V1
 TYPE CUT ;
END V1
LAYER M2
 TYPE ROUTING ; DIRECTION VERTICAL ; WIDTH 0.4 ; PITCH 1 ;
END M2
VIA FIRST DEFAULT
 LAYER M1 ; RECT -0.3 -0.3 0.3 0.3 ;
 {cut}
 LAYER M2 ; RECT -0.3 -0.3 0.3 0.3 ;
END FIRST
VIA V12 DEFAULT
 LAYER M1 ; RECT -0.3 -0.3 0.3 0.3 ;
 LAYER V1 ; RECT -0.1 -0.1 0.1 0.1 ;
 LAYER M2 ; RECT -0.3 -0.3 0.3 0.3 ;
END V12
MACRO RES
 CLASS BLOCK ; ORIGIN 0 0 ; SIZE 12 BY 4 ;
 PIN A
  DIRECTION INOUT ; PORT LAYER M1 ; RECT 0.6 1.6 1.4 2.4 ; END
 END A
 PIN B
  DIRECTION INOUT ; PORT LAYER M1 ; RECT 10.6 1.6 11.4 2.4 ; END
 END B
END RES
END LIBRARY
""")
    mapping = tmp / "layers.map"
    mapping.write_text("M1 NET,SPNET,VIA 34 0\nV1 VIA 35 0\nM2 NET,SPNET,VIA 36 0\n")
    return lef, mapping


def _place(parent, master, x, y, name):
    ref = parent.insert(kdb.CellInstArray(master.cell_index(), kdb.Trans(x, y)))
    ref.set_property(1, name)


def _series():
    # (source path, x, y) in parent coordinates for the DEF placements.
    devices = {
        "u1": (("pair", "one"), 20000, 10000),
        "u2": (("pair", "two"), 40000, 10000),
        "load": (("load",), 60000, 10000),
    }
    routes = {
        "IN": "( u1 A ) + ROUTED M1 ( 15000 12000 ) ( 21000 * )",
        "mid": "( u1 B ) ( u2 A ) + ROUTED M1 ( 31000 12000 ) ( 33000 * ) FIRST "
        "NEW M2 ( 33000 12000 ) ( 39000 * ) V12 NEW M1 ( 39000 12000 ) ( 41000 * )",
        "OUT": "( u2 B ) ( load A ) + ROUTED M1 ( 51000 12000 ) ( 61000 * )",
        "ENDPIN": "( load B ) + ROUTED M1 ( 71000 12000 ) ( 74000 * )",
    }
    ports = {
        "IN": [((), 15000, 12000), (("pair",), -5000, 2000)],
        "OUT": [((), 54000, 12000), (("pair",), 34000, 2000)],
        "ENDPIN": [((), 74000, 12000)],
    }
    return devices, routes, ports


def _shared():
    devices, routes, ports = {}, {}, {}
    for side, x in (("left", 20000), ("right", 45000)):
        for row, y in (("lo", 10000), ("hi", 30000)):
            name = side + row
            devices[name] = ((side, row), x, y)
            port = name.upper()
            routes[port] = (
                f"( {name} B ) + ROUTED M1 ( {x + 11000} {y + 2000} ) ( {x + 13000} * )"
            )
            ports[port] = [((), x + 13000, y + 2000), ((side,), 13000, y - 8000)]
    contacts = " ".join(f"( {name} A )" for name in devices)
    routes["VDD"] = (
        contacts + " + ROUTED M1 ( 21000 12000 ) ( * 5000 ) ( 46000 * ) ( * 12000 ) "
        "NEW M1 ( 21000 32000 ) ( * 39000 ) ( 46000 * ) ( * 32000 ) "
        "NEW M1 ( 36000 5000 ) ( * 39000 )"
    )
    ports["VDD"] = [
        ((), 36000, 20000),
        (("left",), 16000, 10000),
        (("right",), -9000, 10000),
    ]
    return devices, routes, ports


def _fixture(tmp, shared=False, missing_cut=False):
    devices, routes, ports = _shared() if shared else _series()
    source = Cell()
    source.resistor(0, ("A", "B"), False)
    # Native device terminals are unlabelled in this stream.
    source.top.shapes(source.layout.layer(34, 10)).clear()
    top = source.layout.create_cell("TOP")
    offsets = {"left": 20000, "right": 45000} if shared else {"pair": 20000}
    children = {}
    for name, x in offsets.items():
        children[name] = source.layout.create_cell(name.upper())
        _place(top, children[name], x, 10000, name)
    for path, x, y in devices.values():
        if len(path) == 1:
            _place(top, source.top, x, y, path[0])
        else:
            _place(
                children[path[0]], source.top, x - offsets[path[0]], y - 10000, path[1]
            )
    source.write(tmp / "placed.gds")
    lef, mapping = _lef(tmp, missing_cut)
    routed = tmp / "routed.def"
    components = "".join(
        f"- {name} RES + FIXED ( {x} {y} ) N ;\n" for name, (_, x, y) in devices.items()
    )
    nets = "".join(f"- {name} {body} ;\n" for name, body in routes.items())
    routed.write_text(f"""VERSION 5.8 ;
DESIGN TOP ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 80000 45000 ) ;
COMPONENTS {len(devices)} ;
{components}END COMPONENTS
NETS {len(routes)} ;
{nets}END NETS
END DESIGN
""")
    return dict(
        source_gds=tmp / "placed.gds",
        routed_def=routed,
        lefs=[lef],
        layer_map=mapping,
        output_gds=tmp / "result.gds",
        deck="gf180mcu",
        instances={name: path for name, (path, _, _) in devices.items()},
        pin_points={
            (name, pin): (M1, x, 2000)
            for name in devices
            for pin, x in (("A", 1000), ("B", 11000))
        },
        ports={
            (path, name): (name, M1, x, y)
            for name, group in ports.items()
            for path, x, y in group
        },
    )


def _read(path):
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _flat(args):
    opts = kdb.LoadLayoutOptions()
    cfg = opts.lefdef_config
    cfg.lef_files = [str(p) for p in args["lefs"]]
    cfg.map_file = str(args["layer_map"])
    flat = kdb.Layout()
    flat.read(str(args["routed_def"]), opts)
    flat.cell("RES").clear()
    return flat


def _baseline(tmp, args, flat):
    original = _read(args["source_gds"])
    top = original.top_cell()
    for layer in (M1, M2, CUT):
        top.shapes(original.layer(*layer)).insert(region(flat, flat.top_cell(), layer))
    for (path, name), (_, _, x, y) in args["ports"].items():
        if not path:
            top.shapes(original.layer(34, 10)).insert(kdb.Text(name, x, y))
    gds = tmp / "flat.gds"
    original.write(str(gds))
    return gds


def _status(tmp, gds, cell, ports, resistors):
    ref = tmp / f"{cell}.spice"
    cards = [
        f"XR{i} {a} {b} vsubs ppolyf_u_1k r_width=4e-6 r_length=4e-6 m=1"
        for i, (a, b) in enumerate(resistors)
    ]
    ref.write_text(f".subckt {cell} {ports} vsubs\n" + "\n".join(cards) + "\n.ends\n")
    request = {
        "layout": {
            "file": str(gds),
            "deck": "gf180mcu",
            "top": cell,
            "deck_options": {"poly_res": "1k"},
        },
        "reference": {
            "netlist": str(ref),
            "top": cell,
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "options": {"anchor_top_level_pins": True},
    }
    return run_lvs(json.dumps(request))["status"]


def _placements(cell):
    return sorted(
        str((r.cell.name, r.cplx_trans, r.a, r.b, r.na, r.nb, r.properties()))
        for r in cell.each_inst()
    )


def _check_geometry(args, flat):
    result, original = _read(args["output_gds"]), _read(args["source_gds"])
    assert result.dbu == original.dbu == flat.dbu
    assert {c.name for c in result.each_cell()} == {
        c.name for c in original.each_cell()
    }
    for cell in original.each_cell():
        assert _placements(result.cell(cell.name)) == _placements(cell)
    for layer in original.layer_infos():
        a = original.cell("RES").shapes(original.layer(layer))
        b = result.cell("RES").shapes(result.layer(layer))
        assert sorted(s.to_s() for s in a.each()) == sorted(s.to_s() for s in b.each())
    # Remove the device geometry to compare the routing alone, including cuts.
    result.cell("RES").clear()
    for layer in (M1, M2, CUT):
        assert (
            region(result, result.top_cell(), layer)
            ^ region(flat, flat.top_cell(), layer)
        ).is_empty()


def test_series(tmp_path):
    args = _fixture(tmp_path)
    path = args["routed_def"]
    path.write_text(
        path.read_text().replace(
            "NETS 4 ;",
            "SPECIALNETS 0 ;\nEND SPECIALNETS\nNETS\n 4 ; # signal routes",
        )
    )
    flat = _flat(args)
    baseline = _baseline(tmp_path, args, flat)
    series = [("IN", "mid"), ("mid", "OUT")]
    parent = [*series, ("OUT", "ENDPIN")]
    assert _status(tmp_path, baseline, "TOP", "IN OUT ENDPIN", parent) == "match"
    assert _status(tmp_path, baseline, "PAIR", "IN OUT", series) == "mismatch"

    backannotate_def(**args)
    gds = args["output_gds"]
    assert _status(tmp_path, gds, "PAIR", "IN OUT", series) == "match"
    assert _status(tmp_path, gds, "TOP", "IN OUT ENDPIN", parent) == "match"
    result = _read(gds)
    labels = result.cell("PAIR").shapes(result.layer(34, 10))
    assert {s.text.string for s in labels.each()} == {"IN", "OUT"}
    # The wire beyond OUT belongs to the parent load.
    assert (
        region(result, result.cell("PAIR"), M1)
        .interacting(kdb.Region(kdb.Box(37000, 1950, 37100, 2050)))
        .is_empty()
    )
    # Both full via enclosures and cuts survive standalone extraction.
    for x in (13000, 19000):
        enclosure = kdb.Region(kdb.Box(x - 300, 1700, x + 300, 2300))
        for layer in (M1, M2):
            assert (enclosure - region(result, result.cell("PAIR"), layer)).is_empty()
    _check_geometry(args, flat)


def _check_shared_lvs(tmp_path, gds):
    for child in ("LEFT", "RIGHT"):
        pins = [child + "LO", child + "HI"]
        assert (
            _status(
                tmp_path,
                gds,
                child,
                "VDD " + " ".join(pins),
                [("VDD", pin) for pin in pins],
            )
            == "match"
        )
    pins = ["LEFTLO", "LEFTHI", "RIGHTLO", "RIGHTHI"]
    assert (
        _status(
            tmp_path,
            gds,
            "TOP",
            "VDD " + " ".join(pins),
            [("VDD", pin) for pin in pins],
        )
        == "match"
    )


def test_shared_supply(tmp_path):
    args = _fixture(tmp_path, shared=True)
    backannotate_def(**args)
    result = _read(args["output_gds"])
    for child, x in (("LEFT", 16000), ("RIGHT", -9000)):
        trunk = kdb.Region(kdb.Box(x - 100, 8000, x + 100, 12000))
        assert (trunk - region(result, result.cell(child), M1)).is_empty()
    _check_shared_lvs(tmp_path, args["output_gds"])
    _check_geometry(args, _flat(args))


def test_missing_cut(tmp_path):
    args = _fixture(tmp_path, missing_cut=True)
    with pytest.raises(ValueError, match="mid"):
        backannotate_def(**args)
    assert not args["output_gds"].exists()


def test_repeated_master_rejects_unrouted_occurrence(tmp_path):
    args = _fixture(tmp_path)
    source = _read(args["source_gds"])
    _place(source.top_cell(), source.cell("PAIR"), 20000, 30000, "unrouted")
    source.write(str(args["source_gds"]))
    args["output_gds"].write_bytes(b"previous output")
    with pytest.raises(ValueError, match="incompatible") as error:
        backannotate_def(**args)
    assert all(name in str(error.value) for name in ("PAIR", "pair", "unrouted"))
    assert args["output_gds"].read_bytes() == b"previous output"


def test_parent_metal_cannot_complete_child_path(tmp_path):
    args = _fixture(tmp_path)
    path = args["routed_def"]
    path.write_text(
        path.read_text().replace(
            "( 33000 * ) FIRST", "( 31800 * ) NEW M1 ( 33000 12000 ) FIRST"
        )
    )
    source = _read(args["source_gds"])
    parent_bridge = kdb.Box(31700, 11900, 33000, 12100)
    source.top_cell().shapes(source.layer(*M1)).insert(parent_bridge)
    source.write(str(args["source_gds"]))
    with pytest.raises(ValueError, match="mid.*open.*pair"):
        backannotate_def(**args)


def test_special_supply_uses_physical_pin_regions(tmp_path):
    args = _fixture(tmp_path, shared=True)
    path = args["routed_def"]
    def_text, supply = path.read_text().split("- VDD ")
    supply = supply.split(" + ROUTED ", 1)[1].split(" ;", 1)[0]
    supply = supply.replace("M1 (", "M1 400 (")
    path.write_text(
        def_text.replace("NETS 5 ;", "NETS 4 ;")
        + "END NETS\n"
        + f"SPECIALNETS 1 ; # power routes\n- VDD ( * A ) + ROUTED {supply} ;\n"
        + "END SPECIALNETS\nEND DESIGN\n"
    )
    # A narrow native Metal1 strap joins the bound pin to a remote landing.
    source = _read(args["source_gds"])
    native = source.cell("RES")
    native.shapes(source.layer(*M1)).insert(kdb.Box(900, 1800, 3000, 2200))
    native.shapes(source.layer(34, 10)).insert(kdb.Text("A", 2900, 2000))
    source.write(str(args["source_gds"]))
    args["pin_points"] = {
        key: val for key, val in args["pin_points"].items() if key[1] == "B"
    }
    backannotate_def(**args)
    _check_geometry(args, _flat(args))
    _check_shared_lvs(tmp_path, args["output_gds"])


def test_compatible_mirrored_occurrences_share_one_routed_master(tmp_path):
    args = _fixture(tmp_path)
    source = _read(args["source_gds"])
    original = source.top_cell()
    original.name = "BLOCK"
    wrapper = source.create_cell("TOP")
    _place(wrapper, original, 0, 0, "first")
    mirrored = wrapper.insert(
        kdb.CellInstArray(original.cell_index(), kdb.Trans(kdb.Trans.M0, 0, 50000))
    )
    mirrored.set_property(1, "second")
    source.write(str(args["source_gds"]))
    path = args["routed_def"]
    header, tail = path.read_text().split("COMPONENTS 3 ;\n")
    components, tail = tail.split("END COMPONENTS\nNETS 4 ;\n")
    nets = tail.split("END NETS")[0]
    mirror_nets = nets.replace("12000", "38000")
    for name in args["instances"]:
        mirror_nets = mirror_nets.replace(f"( {name} ", f"( m_{name} ")
    path.write_text(
        header
        + "COMPONENTS 6 ;\n"
        + components
        + components.replace("- ", "- m_").replace("10000 ) N", "36000 ) FS")
        + "END COMPONENTS\nNETS 8 ;\n"
        + nets
        + mirror_nets.replace("- ", "- m_")
        + "END NETS\nEND DESIGN\n"
    )
    paths, points, ports = args["instances"], args["pin_points"], args["ports"]
    args["instances"] = {
        prefix + n: (owner, *p)
        for n, p in paths.items()
        for prefix, owner in (("", "first"), ("m_", "second"))
    }
    args["pin_points"] = {
        (prefix + n, pin): pt
        for (n, pin), pt in points.items()
        for prefix in ("", "m_")
    }
    args["ports"] = {
        ((owner, *p), pin): (prefix + net, layer, x, y)
        for (p, pin), (net, layer, x, y) in ports.items()
        for prefix, owner in (("", "first"), ("m_", "second"))
    }
    backannotate_def(**args)
    _check_geometry(args, _flat(args))


def test_native_pcell_context_survives_stream(tmp_path):
    class NativeRes(kdb.PCellDeclarationHelper):
        def __init__(self):
            super().__init__()
            self.param("tag", self.TypeInt, "Device tag", default=1)

        def produce_impl(self):
            primitive = Cell()
            primitive.resistor(0, ("A", "B"), False)
            primitive.top.shapes(primitive.layout.layer(34, 10)).clear()
            self.cell.copy_tree(primitive.top)
            self.cell.shapes(self.layout.layer(160, 0)).insert(
                kdb.Box(0, 0, self.tag, 10)
            )

    lib = kdb.Library()
    lib.layout().register_pcell("RES", NativeRes())
    lib.register("backannotation_test_resistors")
    try:
        args = _fixture(tmp_path)
        source = _read(args["source_gds"])
        old = source.cell("RES")
        old.name = "original"
        device = source.create_cell("RES", lib.name(), {"tag": 17})
        for parent in (source.cell("PAIR"), source.cell("TOP")):
            for ref in parent.each_inst():
                if ref.cell_index == old.cell_index():
                    ref.cell_index = device.cell_index()
        source.delete_cell(old.cell_index())
        source.write(str(args["source_gds"]))
        backannotate_def(**args)
        reopened = _read(args["output_gds"])
        emitted = reopened.cell("RES")
        assert emitted.library().name() == lib.name()
        assert emitted.pcell_parameters_by_name() == {"tag": 17}
        assert emitted.bbox_per_layer(emitted.layout().layer(160, 0)) == kdb.Box(
            0, 0, 17, 10
        )
    finally:
        lib.delete()


def test_off_grid_def_is_rejected_before_publishing(tmp_path):
    args = _fixture(tmp_path)
    tech = args["lefs"][0]
    tech.write_text(
        tech.read_text()
        .replace("DATABASE MICRONS 1000", "DATABASE MICRONS 2000")
        .replace("-0.1 -0.1 0.1 0.1", "-0.1005 -0.1 0.1 0.1")
    )
    with pytest.raises(ValueError, match="source GDS database grid"):
        backannotate_def(**args)
    assert not args["output_gds"].exists()

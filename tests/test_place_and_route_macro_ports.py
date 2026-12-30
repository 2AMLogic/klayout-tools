"""Top-level ports contacting a placed macro pin (issue #12117)."""

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_macro_ports import (
    check_macro_targets,
    macro_pin_fields,
    macro_placement_lines,
)
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_LEF = """VERSION 5.8 ;
MACRO sensor
  CLASS BLOCK ;
  ORIGIN 0 0 ;
  SIZE 20 BY 20 ;
  SYMMETRY X Y ;
  PIN A
    DIRECTION INPUT ;
    USE SIGNAL ;
    PORT
      LAYER met2 ;
        RECT 2 3 4 5 ;
    END
  END A
END sensor
END LIBRARY
"""

_NETLIST = """module top (probe, a, y);
  input probe, a;
  output y;
  wire n;
  sensor u_sensor (.A(probe));
  sky130_fd_sc_hd__inv_1 u0 (.A(a), .Y(n));
  sky130_fd_sc_hd__inv_1 u1 (.A(n), .Y(y));
endmodule
"""

_CONTACT = {"port": "probe", "instance": "u_sensor", "pin": "A"}

_COLLIDING_PORTS = r"""module top (probe, \probe[0] , y);
  input [1:0] probe;
  input \probe[0] ;
  output y;
  wire n;
  sensor u_sensor (.A({macro_net} ));
  sky130_fd_sc_hd__inv_1 u0 (.A({edge_net} ), .Y(n));
  sky130_fd_sc_hd__inv_1 u1 (.A(n), .Y(y));
endmodule
"""


def _request(work):
    (work / "top.v").write_text(_NETLIST)
    (work / "sensor.lef").write_text(_LEF)
    layout = kdb.Layout()
    cell = layout.create_cell("sensor")
    cell.shapes(layout.layer(69, 20)).insert(kdb.DBox(2, 3, 4, 5))
    cell.shapes(layout.layer(69, 5)).insert(kdb.DText("A", 3, 4))
    layout.write(str(work / "sensor.gds"))
    return {
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": ["tt_025C_1v80"],
        },
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, 100.28, 100.64],
            "core_area_um": [5.06, 5.44, 95.22, 95.2],
            "site": "unithd",
        },
        "macros": [
            {
                "instance": "u_sensor",
                "lef": "sensor.lef",
                "gds": "sensor.gds",
                "x_um": 40.48,
                "y_um": 40.8,
                "orientation": "MY",
            }
        ],
        "io": {
            "layer_h": "met3",
            "layer_v": "met2",
            "pin_constraints": [{"pins": ["y"], "edge": "west"}],
            "macro_pins": [_CONTACT],
        },
        "constraints": {"clock_period_ns": 20},
        "seed": 1,
        "outputs": {"dir": "out"},
    }


def _run(work, request):
    path = work / "request.json"
    path.write_text(json.dumps(request))
    return run_place_and_route(str(path), pdk_variant="sky130A")


@_LIVE_ONLY
def test_routed_macro_port(tmp_path):
    report = _run(tmp_path, _request(tmp_path))
    assert report["stage_reached"] == "route"
    assert report["status"] == "ok"
    definition = Path(report["def_path"]).read_text()
    # MY mirrors master x=[2,4] in a 20-um-wide block. Check the DEF
    # independently of both the response reader and OpenDB's contact report.
    assert re.search(r"- u_sensor sensor \+ FIXED \( 40480 40800 \) FN ;", definition)
    assert re.search(
        r"- probe \+ NET probe [^;]*?\+ LAYER met2 \( -1000 -1000 \) \( 1000 1000 \)"
        r"\s+\+ FIXED \( 57480 44800 \) N ;",
        definition,
    )
    (net,) = re.findall(r"^\s*- probe ([^;]+);", definition.split("END PINS")[1], re.M)
    terms, use = net.split("+")
    assert set(re.findall(r"\( (\S+ \S+) \)", terms)) == {"PIN probe", "u_sensor A"}
    assert use.strip() == "USE SIGNAL"  # no wire or via clauses
    assert report["congestion"]["completeness"]["abutted_nets"] == ["probe"]
    assert report["congestion"]["completeness"]["unrouted_net_count"] == 0
    (port,) = [pin for pin in report["pins"] if pin["name"] == "probe"]
    assert port == dict(name="probe", edge=None, layer="met2", x_um=57.48, y_um=44.8)
    assert next(p for p in report["pins"] if p["name"] == "y")["edge"] == "west"
    layout = kdb.Layout()
    layout.read(report["gds_path"])
    labels = [
        shape.dtext
        for shape in layout.cell("top").shapes(layout.layer(69, 5)).each()
        if shape.is_text() and shape.text.string == "probe"
    ]
    assert [(label.x, label.y) for label in labels] == [pytest.approx((57.48, 44.8))]


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("port", "macro_net", "edge_net"),
    [("probe[0]", "probe[0]", r"\probe[0]"), (r"probe\[0\]", r"\probe[0]", "probe[0]")],
    ids=["bit", "scalar"],
)
def test_macro_port_edge_distinguishes_same_display_name(
    tmp_path, port, macro_net, edge_net
):
    request = _request(tmp_path)
    netlist = _COLLIDING_PORTS.format(macro_net=macro_net, edge_net=edge_net)
    (tmp_path / "top.v").write_text(netlist)
    request["io"]["macro_pins"] = [{**_CONTACT, "port": port}]
    request["target_stage"] = "place"
    report = _run(tmp_path, request)
    assert report["stage_reached"] == "place"
    pins = [pin for pin in report["pins"] if pin["name"] == "probe[0]"]
    (interior,) = [pin for pin in pins if (pin["x_um"], pin["y_um"]) == (57.48, 44.8)]
    (boundary,) = [pin for pin in pins if pin is not interior]
    assert interior == dict(
        name="probe[0]", edge=None, layer="met2", x_um=57.48, y_um=44.8
    )
    assert boundary["edge"] in {"north", "east", "south", "west"}


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        (None, "must be an array"),
        ({}, "must be an array"),
        (["probe"], "requires exactly port, instance and pin"),
        ([{"port": "probe", "instance": "u_sensor"}], "requires exactly"),
        ([{**_CONTACT, "layer": "met3"}], "requires exactly"),
        ([{**_CONTACT, "port": " "}], "port must be a non-empty string"),
        ([{**_CONTACT, "instance": 1}], "instance must be a non-empty string"),
        ([{**_CONTACT, "pin": []}], "pin must be a non-empty string"),
    ],
)
def test_invalid_declaration_shape(entries, message):
    with pytest.raises(PlaceAndRouteError, match=message):
        macro_pin_fields({"macro_pins": entries})


@pytest.mark.parametrize(
    ("entries", "method", "message"),
    [
        (
            [{**_CONTACT, "instance": "absent"}],
            "explicit",
            "unknown request.macros",
        ),
        ([_CONTACT, _CONTACT], "explicit", "multiple macro pin assignments"),
        ([_CONTACT], "def", "supplied floorplan DEF"),
    ],
)
def test_invalid_assignment_names_both_ends(entries, method, message):
    macro = {"instance": "u_sensor"}
    with pytest.raises(PlaceAndRouteError, match=message) as exc:
        io = macro_pin_fields({"macro_pins": entries})
        check_macro_targets(io["macro_pins"], [macro], {"method": method})
    assert "port 'probe'" in str(exc.value)
    assert f"'{entries[-1]['instance']}/A'" in str(exc.value)


def test_empty_declaration_leaves_supplied_def_and_script_alone():
    io = macro_pin_fields({"macro_pins": []})
    check_macro_targets([], [], {"method": "def"})
    assert io == {}
    assert macro_placement_lines([], io) == []


def test_bus_bits_are_literal_words_in_macro_placement():
    macro = {"instance": "u_sensor", "x_um": 1, "y_um": 2, "orientation": "R0"}
    entry = {**_CONTACT, "port": "probe[0]"}
    io = macro_pin_fields({"macro_pins": [entry]})
    script = "\n".join(macro_placement_lines([macro], io))
    assert r"klt_macro_contact probe\[0\] u_sensor A" in script


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("port", "pin", "lef", "netlist", "message"),
    [
        ("missing", "A", _LEF, _NETLIST, "unknown top-level port"),
        ("probe", "missing", _LEF, _NETLIST, "unknown macro pin"),
        (
            "probe",
            "A",
            _LEF,
            _NETLIST.replace("u_sensor (", "other ("),
            "logical hard macro",
        ),
        ("a", "A", _LEF, _NETLIST, "same logical net"),
        (
            "probe",
            "A",
            _LEF,
            _NETLIST.replace("u0 (.A(a)", "u0 (.A(probe)"),
            "exactly one",
        ),
        (
            "probe",
            "A",
            _LEF.replace("LAYER met2", "LAYER via2"),
            _NETLIST,
            "routing-layer pin geometry",
        ),
    ],
    ids=["port", "pin", "logical_instance", "different_nets", "fanout", "cut_only"],
)
def test_linked_design_rejects_bad_contact(tmp_path, port, pin, lef, netlist, message):
    request = _request(tmp_path)
    request["target_stage"] = "floorplan"
    request["io"]["macro_pins"] = [{**_CONTACT, "port": port, "pin": pin}]
    (tmp_path / "top.v").write_text(netlist)
    (tmp_path / "sensor.lef").write_text(lef)
    with pytest.raises(PlaceAndRouteError) as exc:
        _run(tmp_path, request)
    assert f"port '{port}' at 'u_sensor/{pin}'" in str(exc.value)
    assert message in str(exc.value)


def test_lef_pin_without_port_names_the_requested_contact(tmp_path):
    request = _request(tmp_path)
    (tmp_path / "sensor.lef").write_text(
        re.sub(r"    PORT\n.*?    END\n", "", _LEF, flags=re.S)
    )
    (tmp_path / "top.v").write_text(
        _NETLIST.replace(
            "wire n;", "wire n, internal;\n  assign internal = probe;"
        ).replace(".A(probe)", ".A(internal)")
    )
    with pytest.raises(
        PlaceAndRouteError, match="port 'probe' at 'u_sensor/A'.*no LEF PORT"
    ):
        _run(tmp_path, request)


def _output_macro_request(work, verilog_port, db_port):
    request = _request(work)
    # Keep the same placed macro, with its one pin driving the top-level output.
    (work / "top.v").write_text(
        f"module top(output {verilog_port} );\n"
        f"  sensor u_sensor (.A({verilog_port} ));\nendmodule\n"
    )
    (work / "sensor.lef").write_text(
        _LEF.replace("DIRECTION INPUT", "DIRECTION OUTPUT")
    )
    request["io"].pop("pin_constraints")
    request["io"]["macro_pins"] = [{**_CONTACT, "port": db_port}]
    return request


@_LIVE_ONLY
def test_every_port_on_a_macro_skips_edge_placement(tmp_path):
    request = _output_macro_request(tmp_path, "result", "result")
    report = _run(tmp_path, request)
    assert report["status"] == "ok"
    (pin,) = report["pins"]
    assert pin == dict(name="result", edge=None, layer="met2", x_um=57.48, y_um=44.8)
    assert report["congestion"]["completeness"]["abutted_nets"] == ["result"]


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("verilog_port", "db_port", "pattern"),
    [("result", "result", "result*"), (r"\result[0]", r"result\[0\]", "result[*]")],
    ids=["ordinary", "escaped"],
)
def test_linked_edge_glob_rejects_macro_port(tmp_path, verilog_port, db_port, pattern):
    request = _output_macro_request(tmp_path, verilog_port, db_port)
    request["io"]["pin_constraints"] = [{"pins": [pattern], "edge": "north"}]
    with pytest.raises(PlaceAndRouteError) as exc:
        _run(tmp_path, request)
    assert f"port '{db_port}' at 'u_sensor/A'" in str(exc.value)
    assert "also has an io.pin_constraints edge" in str(exc.value)

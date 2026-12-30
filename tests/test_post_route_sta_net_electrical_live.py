"""``constraints.report_nets`` against a live OpenROAD + sky130A (issue #11998).

Each test is registered in the post-route-sta-live lane by ``_LIVE_ONLY``
(issue #7541) and skipped everywhere else.
"""

import subprocess
from pathlib import Path

from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import _LIVE_ONLY, _write, _write_request
from test_post_route_sta_net_electrical import _SELECTIONS

#: The worst setup path is the delay-cell chain ``ff_src`` -> ``ff_dst``. The
#: control net ``ctrl`` branches at ``u_root`` into a heavily loaded ``ctrl_a``
#: (ten ``inv_16``) and a lightly loaded ``ctrl_b``, neither on that path.
#: ``clk_b`` is ideal-clock fanout, ``tie_hi`` is constant, ``unused_in``
#: drives nothing, ``floating`` has no driver, ``contended`` has two, and
#: ``u_tie2/LO`` is left unconnected.
_CHAIN = 16
_HEAVY = 10
_NETLIST = "\n".join(
    [
        "module top (clk, ctrl, d, unused_in, q, ya, yb, yc, yz);",
        "  input clk, ctrl, d, unused_in;",
        "  output q, ya, yb, yc, yz;",
        "  wire c0, floating, contended;",
        "  sky130_fd_sc_hd__dfxtp_1 ff_src (.CLK(clk), .D(d), .Q(c0));",
        *(
            f"  sky130_fd_sc_hd__dlygate4sd3_1 dly{i} (.A(c{i}), .X(c{i + 1}));"
            for i in range(_CHAIN)
        ),
        f"  sky130_fd_sc_hd__dfxtp_1 ff_dst (.CLK(clk), .D(c{_CHAIN}), .Q(q));",
        "  sky130_fd_sc_hd__buf_4 u_root (.A(ctrl), .X(ctrl_root));",
        "  sky130_fd_sc_hd__buf_1 u_a (.A(ctrl_root), .X(ctrl_a));",
        "  sky130_fd_sc_hd__buf_2 u_b (.A(ctrl_root), .X(ctrl_b));",
        *(
            f"  sky130_fd_sc_hd__inv_16 load_a{i} (.A(ctrl_a), .Y(na{i}));"
            for i in range(_HEAVY)
        ),
        "  sky130_fd_sc_hd__buf_1 u_oa (.A(na0), .X(ya));",
        "  sky130_fd_sc_hd__inv_1 load_b (.A(ctrl_b), .Y(yb));",
        "  sky130_fd_sc_hd__clkbuf_1 u_cb (.A(clk), .X(clk_b));",
        "  sky130_fd_sc_hd__dfxtp_1 ff_c (.CLK(clk_b), .D(d), .Q(yc));",
        "  sky130_fd_sc_hd__conb_1 u_tie (.HI(tie_hi), .LO(tie_lo));",
        "  sky130_fd_sc_hd__conb_1 u_tie2 (.HI(tie2_hi));",
        "  sky130_fd_sc_hd__and2_1 u_and (.A(tie_hi), .B(floating), .X(yz));",
        "  sky130_fd_sc_hd__buf_1 u_m0 (.A(d), .X(contended));",
        "  sky130_fd_sc_hd__buf_1 u_m1 (.A(d), .X(contended));",
        "endmodule",
        "",
    ]
)
_HEAVY_LOADS = sorted(f"load_a{i}/A" for i in range(_HEAVY))
_CORNERS = ["tt_025C_1v80", "ss_100C_1v60"]


def _request(tmp_path: Path, pdk: dict, **constraints: object) -> str:
    _write(tmp_path / "top.v", _NETLIST)
    return _write_request(
        tmp_path / "request.json",
        {
            "verilog": "top.v",
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", **pdk},
            "constraints": {
                "clock_port": "clk",
                "clock_period_ns": 40.0,
                "input_delay_ns": 0.0,
                "output_delay_ns": 0.0,
                **constraints,
            },
        },
    )


def _direct_violators(
    tmp_path: Path, corner: str, *constraints: str
) -> dict[str, dict[str, tuple]]:
    """``{flag: {pin: (limit, value)}}`` of the design-wide
    ``report_check_types -violators``, from an OpenSTA session this test
    writes itself."""
    liberty, _, pdk_info = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", corner, variant="sky130A"
    )
    tech_lef, cell_lef = post_route_sta._resolve_lef("sky130_fd_sc_hd", pdk_info)
    script = tmp_path / f"direct_{corner}.tcl"
    _write(
        script,
        "\n".join(
            [
                f"read_liberty {liberty}",
                f"read_lef {tech_lef}",
                f"read_lef {cell_lef}",
                f"read_verilog {tmp_path / 'top.v'}",
                "link_design top",
                "create_clock -name clk -period 40.0 [get_ports clk]",
                "set_input_delay 0 -clock clk [get_ports {ctrl d unused_in}]",
                "set_output_delay 0 -clock clk [all_outputs]",
                *constraints,
                "set_cmd_units -time ns -capacitance pF",
                *(
                    f'puts "=={flag}"\nreport_check_types -{flag} -violators -digits 5'
                    for flag in ("max_slew", "max_capacitance")
                ),
                "",
            ]
        ),
    )
    completed = subprocess.run(
        ["openroad", "-no_init", "-exit", str(script)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=True,
    )
    found: dict[str, dict[str, tuple]] = {}
    flag = None
    for line in completed.stdout.splitlines():
        if line.startswith("=="):
            flag = line[2:]
            found[flag] = {}
        elif flag and line.rstrip().endswith("(VIOLATED)"):
            pin, limit, value = line.split()[:3]
            found[flag][pin] = (float(limit), float(value))
    return found


def _violators(check: dict) -> dict[str, tuple]:
    return {row["pin"]: (row["limit"], row["value"]) for row in check["violators"]}


@_LIVE_ONLY
def test_live_engine_report_nets_branches_at_two_corners(tmp_path):
    request_path = _request(tmp_path, {"corners": _CORNERS}, report_nets=_SELECTIONS)

    report = run_sta(request_path, pdk_variant="sky130A")

    assert [corner["corner"] for corner in report["corners"]] == _CORNERS
    heavy_slews = []
    for corner in report["corners"]:
        # The heavy branch is not on the worst timing path.
        worst = corner["worst_setup_path"]
        assert (worst["startpoint"], worst["endpoint"]) == ("ff_src/Q", "ff_dst/D")
        results = corner["net_electrical"]
        assert [r["index"] for r in results] == list(range(len(_SELECTIONS)))
        assert [r["selection"] for r in results] == _SELECTIONS
        heavy, light, port, clock, constant, unused = results[:6]

        assert (heavy["status"], heavy["driver_pin"], heavy["net"]) == (
            "measured",
            "u_a/X",
            "ctrl_a",
        )
        assert heavy["load_count"] == _HEAVY
        direct = _direct_violators(tmp_path, corner["corner"])
        on_net = {"u_a/X", *_HEAVY_LOADS}
        cap = heavy["max_capacitance"]
        assert (cap["status"], cap["violation_count"]) == ("violated", 1)
        assert _violators(cap) == {
            pin: row for pin, row in direct["max_capacitance"].items() if pin in on_net
        }
        assert heavy["capacitance_pf"] > cap["violators"][0]["limit"]
        assert round(heavy["capacitance_pf"], 5) == cap["violators"][0]["value"]
        slew = heavy["max_transition"]
        assert slew["status"] == "violated"
        assert slew["checked_pin_count"] == _HEAVY + 1
        assert slew["violation_count"] == _HEAVY + 1
        assert _violators(slew) == {
            pin: row for pin, row in direct["max_slew"].items() if pin in on_net
        }
        for edge in ("worst_rise_slew", "worst_fall_slew"):
            assert heavy[edge]["status"] == "measured"
            assert heavy[edge]["pin"] in on_net
            assert heavy[edge]["value_ns"] > light[edge]["value_ns"] > 0
        assert heavy["worst_rise_slew"]["value_ns"] == max(
            row["value"] for row in slew["violators"]
        )
        heavy_slews.append(heavy["worst_rise_slew"]["value_ns"])

        assert (light["driver_pin"], light["net"], light["load_count"]) == (
            "u_b/X",
            "ctrl_b",
            1,
        )
        assert light["max_capacitance"]["status"] == "met"
        assert light["max_capacitance"]["violators"] == []
        assert light["max_transition"]["status"] == "met"

        # An input port driver: sky130 gives it no limit of either class, and
        # its ideal input slew is a measured zero.
        assert (port["driver_pin"], port["load_count"]) == ("ctrl", 1)
        assert port["max_capacitance"]["status"] == "not_checked"
        assert port["max_capacitance"]["violators"] is None
        assert port["max_capacitance"]["violation_count"] is None
        assert port["max_capacitance"]["unlimited_pins"] == ["ctrl"]
        assert port["max_transition"]["status"] == "partial"
        assert port["max_transition"]["unlimited_pins"] == ["ctrl"]
        assert port["worst_rise_slew"]["status"] == "measured"

        # Ideal-clock fanout: the engine skips it, so nothing reads as zero.
        assert (clock["status"], clock["load_count"]) == ("measured", 1)
        assert clock["capacitance_pf"] > 0
        for edge in ("worst_rise_slew", "worst_fall_slew"):
            assert clock[edge] == {
                "status": "ideal_clock",
                "value_ns": None,
                "pin": None,
            }
        for key in ("max_capacitance", "max_transition"):
            assert clock[key]["status"] == "not_checked"
            assert clock[key]["violators"] is None
            assert {p["reason"] for p in clock[key]["skipped_pins"]} == {"ideal_clock"}

        assert constant["status"] == "measured"
        assert constant["worst_rise_slew"]["status"] == "constant"
        assert constant["max_capacitance"]["skipped_pins"] == [
            {"pin": "u_tie/HI", "reason": "constant"}
        ]

        # A measured zero.
        assert (unused["status"], unused["load_count"]) == ("measured", 0)
        assert unused["capacitance_pf"] == 0.0

        missing, load_pin, floating, contended, picked, open_pin = results[6:]
        assert [r["status"] for r in results[6:]] == [
            "not_found",
            "not_a_driver",
            "no_driver",
            "multiple_drivers",
            "measured",
            "unconnected",
        ]
        for result in (missing, load_pin, floating, contended, open_pin):
            assert result["load_count"] is None
            assert result["capacitance_pf"] is None
            assert result["max_transition"] is None
        assert picked["driver_pin"] == "u_m1/X"
    # The slow corner is slower: the two corners were measured separately.
    assert heavy_slews[1] > heavy_slews[0]


@_LIVE_ONLY
def test_live_engine_report_nets_driven_input_port_has_limits(tmp_path):
    """A driving cell gives a port limits, which the engine's ``-net`` table
    leaves out: here the port drives the ten ``inv_16`` itself."""
    corner = "tt_025C_1v80"
    request_path = _request(
        tmp_path,
        {"corner": corner},
        report_nets=[{"pin": "ctrl"}, {"net": "ctrl"}],
        driving_cells={"ctrl": {"cell": "sky130_fd_sc_hd__buf_1", "pin": "X"}},
    )
    _write(tmp_path / "top.v", _NETLIST.replace(".A(ctrl_a), .Y(na", ".A(ctrl), .Y(na"))

    results = run_sta(request_path, pdk_variant="sky130A")["net_electrical"]

    direct = _direct_violators(
        tmp_path,
        corner,
        "set_driving_cell -lib_cell sky130_fd_sc_hd__buf_1 -pin X [get_ports ctrl]",
    )
    on_net = {"ctrl", "u_root/A", *_HEAVY_LOADS}
    for result in results:
        assert (result["driver_pin"], result["load_count"]) == ("ctrl", _HEAVY + 1)
        for key, flag in (
            ("max_capacitance", "max_capacitance"),
            ("max_transition", "max_slew"),
        ):
            check = result[key]
            assert (check["status"], check["unlimited_pins"]) == ("violated", [])
            assert _violators(check) == {
                pin: row for pin, row in direct[flag].items() if pin in on_net
            }
            assert "ctrl" in _violators(check)


@_LIVE_ONLY
def test_live_engine_report_nets_capacitance_includes_wire_load(tmp_path):
    """Single-corner response; the wire-load estimate and a port load are part
    of the reported capacitance."""
    selections = [{"net": "ctrl_b"}, {"net": "yb"}]
    pdk = {"corner": "tt_025C_1v80"}
    bare = run_sta(
        _request(tmp_path, pdk, report_nets=selections), pdk_variant="sky130A"
    )
    loaded = run_sta(
        _request(
            tmp_path,
            pdk,
            report_nets=selections,
            wire_load_model="Small",
            wire_load_mode="top",
            output_loads={"yb": 0.25},
        ),
        pdk_variant="sky130A",
    )

    bare_b, bare_y = bare["net_electrical"]
    loaded_b, loaded_y = loaded["net_electrical"]
    assert loaded_b["capacitance_pf"] > bare_b["capacitance_pf"] > 0
    assert (bare_y["load_count"], bare_y["capacitance_pf"]) == (1, 0.0)
    assert loaded_y["load_count"] == 1
    assert loaded_y["capacitance_pf"] >= 0.25
    assert loaded_y["max_capacitance"]["status"] == "violated"


@_LIVE_ONLY
def test_live_engine_report_nets_omitted_adds_no_key(tmp_path):
    report = run_sta(
        _request(tmp_path, {"corner": "tt_025C_1v80"}), pdk_variant="sky130A"
    )

    assert "net_electrical" not in report
    scripts = list((tmp_path / ".klt" / "sta").glob("*.tcl"))
    assert scripts
    for script in scripts:
        assert "klt_net_" not in script.read_text()


#: A module boundary, a bus bit, and escaped identifiers holding characters
#: Tcl and ``get_nets`` patterns would otherwise read.
_NAMES_NETLIST = r"""module child (in_c, out_c);
  input in_c;
  output [1:0] out_c;
  wire local_n;
  sky130_fd_sc_hd__buf_1 b0 (.A(in_c), .X(local_n));
  sky130_fd_sc_hd__inv_1 i0 (.A(local_n), .Y(out_c[0]));
  sky130_fd_sc_hd__inv_1 i1 (.A(local_n), .Y(out_c[1]));
endmodule
module top (clk, ctrl, d, y, q);
  input clk, ctrl, d;
  output [1:0] y;
  output q;
  wire \esc{net$ ;
  child u_sub (.in_c(ctrl), .out_c(y));
  sky130_fd_sc_hd__buf_1 u_e (.A(d), .X(\esc{net$ ));
  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(clk), .D(\esc{net$ ), .Q(q));
  sky130_fd_sc_hd__buf_1 u_mk (.A(d), .X(\===KLT_STA_NET_ELECTRICAL_END=== ));
endmodule
"""


@_LIVE_ONLY
def test_live_engine_report_nets_resolves_names_literally(tmp_path):
    # A net named like the block's end marker must not cut off what follows.
    selections = [
        {"net": "===KLT_STA_NET_ELECTRICAL_END==="},
        {"net": "u_sub/local_n"},
        {"pin": "u_sub/b0/X"},
        {"net": "y[0]"},
        {"net": "esc{net$"},
        {"net": "y*"},
        {"pin": "u_sub/*"},
    ]
    request_path = _request(
        tmp_path, {"corner": "tt_025C_1v80"}, report_nets=selections
    )
    _write(tmp_path / "top.v", _NAMES_NETLIST)

    results = run_sta(request_path, pdk_variant="sky130A")["net_electrical"]

    marker, by_net, by_pin, bus_bit, escaped, glob_net, glob_pin = results
    assert (marker["status"], marker["driver_pin"]) == ("measured", "u_mk/X")
    for result in (by_net, by_pin):
        assert (result["driver_pin"], result["net"], result["load_count"]) == (
            "u_sub/b0/X",
            "u_sub/local_n",
            2,
        )
        assert result["max_transition"]["checked_pin_count"] == 3
    assert (bus_bit["driver_pin"], bus_bit["load_count"]) == ("u_sub/i0/Y", 1)
    assert bus_bit["max_transition"]["unlimited_pins"] == ["y[0]"]
    assert (escaped["driver_pin"], escaped["load_count"]) == ("u_e/X", 1)
    assert [glob_net["status"], glob_pin["status"]] == ["not_found", "not_found"]

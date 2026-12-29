"""`startpoint_register_net` / `endpoint_register_net` through `run_sta`
(issue #10689): the fields on every path record, and the real-engine checks of
the nets they name. The lookup's own Tcl and parser tests are in
`test_post_route_sta_register_nets.py`.

The offline half replays the boundary capture `test_post_route_sta.py` uses,
which predates the lookup, with a register-net block appended. The nets in
that block are the ones the captured netlist connects to each `Q`.
"""

from __future__ import annotations

from typing import Any

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools import post_route_sta_register_nets as register_nets
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _boundary_constraints,
    _setup_multi_corner_env,
    _setup_verilog_success_env,
    _stub_openroad_capture,
    _write,
    _write_request,
)
from test_post_route_sta_instance_paths import _direct_instance_rows, _ipath_block
from test_post_route_sta_port_paths import _live_request as _port_live_request
from test_post_route_sta_register_nets import _MARKER_CLOCK
from test_post_route_sta_selected_paths import _spath_block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_START, _END = register_nets.REGISTER_NET_FIELDS

#: What the engine names for the boundary netlist's four flops.
_BOUNDARY_NETS = {
    "ff_a/RESET_B": "q_a",
    "ff_a/D": "q_a",
    "ff_a/Q": "q_a",
    "ff_b/D": "q_b",
    "ff_bus1/D": "q_bus[1]",
}
_EVERY_QUERY = {
    "report_ports": ["a_in", "q_a"],
    "report_instances": ["ff_a"],
    "report_path_stages": True,
    "max_violating_endpoints": 5,
    "report_paths": [{"from": "ff_a", "to": "ff_b"}],
}


def _net_block(nets: dict[str, str]) -> str:
    rows = [f"NET\t{pin}\t{net}" for pin, net in nets.items()]
    return "\n".join(
        [register_nets.REGISTER_NETS_BEGIN, *rows, register_nets.REGISTER_NETS_END, ""]
    )


def _optional_blocks() -> str:
    """The stdout of the requested queries the boundary capture did not make."""
    no_arrival = "\t" * 5  # the arrival columns (issue #11786), all empty
    port_rows = [
        "DIR\ta_in\tinput",
        "PATH\ta_in\tmax\tsetup\t1.29511e-9\ta_in\tff_a/D" + no_arrival,
        "DIR\tq_a\toutput",
        "PATH\tq_a\tmax\toutput setup\t1.18789e-9\tff_a/Q\tq_a" + no_arrival,
    ]
    violating = [
        "VPATH\tmin\tremoval\t-2.9559e-10\trst_n\tff_a/RESET_B\tasynchronous",
        "VPATH\tmin\thold\t-1.7228e-10\tbus[1]\tff_bus1/D\tclk",
    ]
    return "\n".join(
        [
            "",
            post_route_sta._PORT_PATHS_BEGIN,
            *port_rows,
            post_route_sta._PORT_PATHS_END,
            "===KLT_STA_VIOLATING_ENDPOINTS_BEGIN===",
            *violating,
            "===KLT_STA_VIOLATING_ENDPOINTS_END===",
            _ipath_block(*_direct_instance_rows("ff_a", ["a_in", "rst_n"])),
            _spath_block(
                "SPATH\t0\tmax\tsetup\t1.1e-9\tff_a/Q\tff_b/D",
                "SPATH\t0\tmin\thold\t2.0e-10\tff_a/Q\tff_b/D",
            ),
        ]
    )


def _append_stdout(monkeypatch, text: str) -> None:
    """Make every stubbed engine run also print ``text`` on stdout."""
    inner = post_route_sta.subprocess.run

    def run(cmd, **kwargs):
        completed = inner(cmd, **kwargs)
        if completed.stdout and post_route_sta._WORST_PATHS_BEGIN in completed.stdout:
            completed.stdout += text
        return completed

    patch_openroad_run(monkeypatch, run)


def _path_records(value: Any) -> list[dict[str, Any]]:
    """Every object with a ``startpoint`` and an ``endpoint``, at any depth."""
    if isinstance(value, list):
        return [record for item in value for record in _path_records(item)]
    if not isinstance(value, dict):
        return []
    own = [value] if {"startpoint", "endpoint"} <= value.keys() else []
    return own + _path_records(list(value.values()))


def _without_net_fields(value: Any) -> Any:
    if isinstance(value, list):
        return [_without_net_fields(item) for item in value]
    if isinstance(value, dict):
        return {
            key: _without_net_fields(item)
            for key, item in value.items()
            if key not in (_START, _END)
        }
    return value


# -- response shape ----------------------------------------------------------- #


def _run_boundary(tmp_path, monkeypatch, nets: str) -> dict[str, Any]:
    tmp_path.mkdir(exist_ok=True)
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_boundary_constraints(**_EVERY_QUERY)
    )
    _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})
    _append_stdout(monkeypatch, _optional_blocks() + nets)
    return run_sta(request_path)


def _assert_every_record_names_its_nets(fields: dict[str, Any]) -> None:
    kinds = {
        "worst_setup_path": 1,
        "worst_hold_path": 1,
        "worst_paths_by_group": 4,
        "violating_endpoints": 2,
        "port_paths": 4,
        "instance_paths": 4,
        "selected_paths": 2,
    }
    for kind, count in kinds.items():
        records = _path_records({kind: fields[kind]})
        assert len(records) == count, kind
        for record in records:
            assert record[_START] == _BOUNDARY_NETS.get(record["startpoint"]), kind
            assert record[_END] == _BOUNDARY_NETS.get(record["endpoint"]), kind
        # Not vacuous: each kind has a record that names a register.
        assert any(record[_START] or record[_END] for record in records), kind


def test_every_record_kind_carries_both_fields(tmp_path, monkeypatch):
    report = _run_boundary(tmp_path, monkeypatch, _net_block(_BOUNDARY_NETS))

    _assert_every_record_names_its_nets(report)
    # The fields sit right after the pins they describe.
    keys = list(report["worst_hold_path"])
    at = keys.index("startpoint")
    assert keys[at : at + 4] == ["startpoint", "endpoint", _START, _END]
    # An output port the register drives is a port, not a register pin.
    launch = report["port_paths"]["q_a"]["setup"]
    assert (launch["startpoint"], launch["endpoint"]) == ("ff_a/Q", "q_a")
    assert (launch[_START], launch[_END]) == ("q_a", None)


def test_every_corner_entry_carries_its_own_fields(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_boundary_constraints(**_EVERY_QUERY)
    )
    _stub_openroad_capture(
        monkeypatch,
        {
            "tt_025C_1v80": "boundary_tt_025C_1v80",
            "ss_100C_1v60": "boundary_ss_100C_1v60",
        },
    )
    _append_stdout(monkeypatch, _optional_blocks() + _net_block(_BOUNDARY_NETS))

    report = run_sta(request_path)

    assert len(report["corners"]) == 2
    for entry in report["corners"]:
        _assert_every_record_names_its_nets(entry)


@pytest.mark.parametrize(
    "nets",
    ["", _net_block({}), _net_block({"ff_a/D": ""}), "NET\tff_a/D\tq_a\n"],
    ids=["absent", "empty", "malformed", "outside-the-block"],
)
def test_no_usable_net_output_changes_nothing_but_the_two_fields(
    tmp_path, monkeypatch, nets
):
    with_nets = _run_boundary(tmp_path / "a", monkeypatch, _net_block(_BOUNDARY_NETS))
    without = _run_boundary(tmp_path / "b", monkeypatch, nets)

    records = _path_records(without)
    assert len(records) == len(_path_records(with_nets)) == 18
    for record in records:
        assert (record[_START], record[_END]) == (None, None)
    for kind in (
        "worst_setup_path",
        "worst_hold_path",
        "worst_paths_by_group",
        "violating_endpoints",
        "port_paths",
        "instance_paths",
        "selected_paths",
    ):
        assert _without_net_fields(without[kind]) == _without_net_fields(
            with_nets[kind]
        )


def test_records_without_a_path_carry_null_fields(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(tmp_path, monkeypatch)
    _stub_openroad_capture(monkeypatch, {None: "unconstrained_tt_025C_1v80"})

    no_paths = run_sta(request_path)["worst_setup_path"]
    unavailable, _ = post_route_sta._worst_paths("no markers here", None, None)

    for record, status in ((no_paths, "no_paths"), (unavailable, "unavailable")):
        assert record["status"] == status
        assert (record[_START], record[_END]) == (None, None)


# -- live engine (openroad on PATH + PDK_ROOT with sky130A) -------------------- #

#: One register per case the rule distinguishes.
_CASES_NETLIST = """\
module sub (clk, d, dout);
  input clk, d;
  output dout;
  wire acc, acc_n;
  sky130_fd_sc_hd__dfxtp_1 r0 (.CLK(clk), .D(d), .Q(acc));
  sky130_fd_sc_hd__inv_1 i0 (.A(acc), .Y(acc_n));
  sky130_fd_sc_hd__dfxtp_1 r1 (.CLK(clk), .D(acc_n), .Q(dout));
endmodule
module top (clk, rst_n, en, din, flag, y_both, y_dang, y_qn, lat_q, icg_q, and_q);
  input clk, rst_n, en;
  input [1:0] din;
  output flag, y_both, y_dang, y_qn, lat_q, icg_q, and_q;
  wire [3:0] stage_a;
  wire set_q, both_q, both_qn, dang_q, dang_qn, only_qn, gclk, aclk, sum;
  sky130_fd_sc_hd__dfrtp_1 ff_rst (.CLK(clk), .D(din[0]), .RESET_B(rst_n), .Q(stage_a[0]));
  sky130_fd_sc_hd__dfstp_1 ff_set (.CLK(clk), .D(din[0]), .SET_B(rst_n), .Q(set_q));
  sky130_fd_sc_hd__and2_1 g0 (.A(stage_a[0]), .B(set_q), .X(stage_a[1]));
  sky130_fd_sc_hd__dfxtp_1 ff_flag (.CLK(clk), .D(stage_a[1]), .Q(flag));
  sky130_fd_sc_hd__dfxtp_1 ff_open (.CLK(clk), .D(din[1]), .Q());
  sky130_fd_sc_hd__dfxbp_1 ff_both (.CLK(clk), .D(din[1]), .Q(both_q), .Q_N(both_qn));
  sky130_fd_sc_hd__nand2_1 g1 (.A(both_q), .B(both_qn), .Y(y_both));
  sky130_fd_sc_hd__dfxbp_1 ff_dang (.CLK(clk), .D(din[1]), .Q(dang_q), .Q_N(dang_qn));
  sky130_fd_sc_hd__inv_1 g2 (.A(dang_q), .Y(y_dang));
  sky130_fd_sc_hd__dfxbp_1 ff_qn (.CLK(clk), .D(din[1]), .Q(), .Q_N(only_qn));
  sky130_fd_sc_hd__inv_1 g3 (.A(only_qn), .Y(y_qn));
  sky130_fd_sc_hd__dlxtp_1 lat (.GATE(clk), .D(din[0]), .Q(lat_q));
  sky130_fd_sc_hd__dlclkp_1 icg (.CLK(clk), .GATE(en), .GCLK(gclk));
  sky130_fd_sc_hd__dfxtp_1 ff_icg (.CLK(gclk), .D(din[0]), .Q(icg_q));
  sky130_fd_sc_hd__and2_1 cg_and (.A(clk), .B(en), .X(aclk));
  sky130_fd_sc_hd__dfxtp_1 ff_and (.CLK(aclk), .D(din[0]), .Q(and_q));
  sub u_sub (.clk(clk), .d(din[0]), .dout(sum));
  sky130_fd_sc_hd__dfxtp_1 ff_sink (.CLK(clk), .D(sum), .Q());
endmodule
"""  # noqa: E501 -- one netlist instance per line

#: instance -> the net its register pins must name.
_CASE_NETS = {
    "ff_rst": "stage_a[0]",
    "ff_set": "set_q",
    "ff_flag": "flag",
    "ff_open": None,
    "ff_both": None,
    "ff_dang": "dang_q",
    "ff_qn": "only_qn",
    "lat": "lat_q",
    "icg": None,
    "ff_icg": "icg_q",
    "cg_and": None,
    "ff_and": "and_q",
    "u_sub/r0": "u_sub/acc",
    # Declared `dout` inside the module; the engine names the parent's net.
    "u_sub/r1": "sum",
    "ff_sink": None,
}
_PORTS = ["rst_n", "en", "din[0]", "din[1]", "flag", "y_both", "lat_q"]


def _live_def(tmp_path) -> str:
    """The case netlist written as a DEF by the engine itself."""
    liberty_path, _corner, pdk_info = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", "tt_025C_1v80", variant="sky130A"
    )
    def_path = tmp_path / "cases.def"
    lefs = post_route_sta._resolve_lef("sky130_fd_sc_hd", pdk_info)
    script = _write(
        tmp_path / "write_def.tcl",
        "\n".join(
            [
                f"read_liberty {liberty_path}",
                *(f"read_lef {lef}" for lef in lefs),
                f"read_verilog {tmp_path / 'cases.v'}",
                "link_design top",
                "initialize_floorplan -die_area {0 0 100 100} "
                "-core_area {5 5 95 95} -site unithd",
                "make_tracks",
                "place_pins -hor_layers met3 -ver_layers met2",
                "global_placement -density 0.3",
                "detailed_placement",
                f"write_def {def_path}",
            ]
        )
        + "\n",
    )
    completed = post_route_sta.run_openroad(
        script, str(tmp_path / "write_def.json"), error_cls=PostRouteStaError
    )
    assert def_path.is_file(), completed.stdout + completed.stderr
    return str(def_path)


def _live_request(tmp_path, mode: str) -> str:
    _write(tmp_path / "cases.v", _CASES_NETLIST)
    if mode == "def":
        design = {"def": _live_def(tmp_path)}
    else:
        design = {"verilog": "cases.v", "hdl_toplevel": "top"}
    request = {
        **design,
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": {
            "clock_port": "clk",
            # Short enough that some setup paths violate.
            "clock_period_ns": 0.6,
            "input_delay_ns": 0.1,
            "output_delay_ns": 0.1,
            "report_ports": _PORTS,
            "report_instances": list(_CASE_NETS),
            "report_paths": [{"from": "ff_rst", "to": "ff_flag"}],
            "report_path_stages": True,
            "max_violating_endpoints": 100,
        },
    }
    return _write_request(tmp_path / "request.json", request)


@_LIVE_ONLY
@pytest.mark.parametrize("mode", ["verilog", "def"])
def test_live_engine_names_the_output_net_of_each_register(tmp_path, mode):
    """Each case of the rule against the real engine, and the same request
    with the lookup removed: every other value must be identical."""
    request_path = _live_request(tmp_path, mode)

    report = run_sta(request_path, pdk_variant="sky130A")

    records = _path_records(report)
    seen = set()
    for record in records:
        for pin_key, net_key in (("startpoint", _START), ("endpoint", _END)):
            pin = record[pin_key]
            # Pins are `<instance>/<pin>`; anything else is a port (or null).
            instance = pin.rpartition("/")[0] if pin else ""
            assert record[net_key] == _CASE_NETS.get(instance), (pin, record)
            seen.add(pin)
    # Every case was really on a reported path, from both ends.
    assert {
        *(f"{name}/D" for name in _CASE_NETS if name not in ("icg", "cg_and")),
        *("ff_rst/RESET_B", "ff_set/SET_B", "ff_rst/Q", "u_sub/r0/Q", "u_sub/r1/Q"),
        *("ff_flag/Q", "ff_dang/Q", "ff_qn/Q_N", "lat/Q", "icg/GATE", "cg_and/B"),
        *("din[0]", "din[1]", "rst_n", "en", "flag", "lat_q"),
    } <= seen
    assert {"ff_both/Q", "ff_both/Q_N"} & seen
    (selected,) = report["selected_paths"]
    for side in ("setup", "hold"):
        assert (selected[side][_START], selected[side][_END]) == ("stage_a[0]", "flag")
    assert report["violating_endpoints"]["setup"]
    # The unconnected outputs were skipped, not asked for a name and caught.
    invocation = report["engine_log"]["invocation_id"]
    (log_path,) = tmp_path.rglob(f"{invocation}/stdout.log")
    log = log_path.read_text(encoding="utf-8")
    assert register_nets.REGISTER_NETS_BEGIN in log
    assert "STA-2204" not in log


@_LIVE_ONLY
def test_live_engine_lookup_changes_no_other_field(tmp_path, monkeypatch):
    request_path = _live_request(tmp_path, "verilog")
    with_lookup = run_sta(request_path, pdk_variant="sky130A")
    monkeypatch.setattr(
        register_nets,
        "path_pin_note_setup_lines",
        lambda: ["proc klt_note_path_pins {path_end} {}"],
    )
    monkeypatch.setattr(register_nets, "register_net_lines", lambda: [])

    without = run_sta(request_path, pdk_variant="sky130A")

    assert all(r[_START] is r[_END] is None for r in _path_records(without))
    # `engine_log` describes the script, which differs. `engine_version` is a
    # separate probe that reads `None` when it times out on a loaded host.
    volatile = ("engine_log", "engine_version", "provenance")
    for key in with_lookup.keys() - set(volatile):
        assert _without_net_fields(with_lookup[key]) == _without_net_fields(
            without[key]
        ), key


@_LIVE_ONLY
def test_live_engine_marker_clock_keeps_register_nets_with_report_ports(tmp_path):
    """Enabling ``report_ports`` puts the launch clock into stdout; the
    register-net fields must not change with it."""

    def run(ports):
        delay = {"min_ns": 0.5, "max_ns": 0.5, "clock": _MARKER_CLOCK}
        request = _port_live_request(
            tmp_path,
            bounded=False,
            virtual_clocks=[{"name": _MARKER_CLOCK, "period_ns": 8.0}],
            input_delays={"a_in": delay},
            report_ports=ports,
            report_paths=[{"from": "ff_a", "to_port": "q_a", "max_paths": 1}],
        )
        return run_sta(request, pdk_variant="sky130A")

    def nets(report):
        (path,) = report["selected_paths"][0]["worst_paths"]["setup"]
        return path[_START], path[_END]

    without, enabled = run([]), run(["a_in", "q_a"])

    assert nets(without) == nets(enabled) == ("q_a", None)
    records = enabled["port_paths"]
    assert records["q_a"]["setup"][_START] == "q_a"
    assert records["a_in"]["setup"]["launch_clock"] == _MARKER_CLOCK
    assert records["a_in"]["setup"]["launch_clock_edge"] == "rise"

"""`klt place-and-route` refuses a netlist with an open input before any
stage runs (issue #11674): an instance input pin no connection names, or a
net cells read and nothing drives -- the same findings `klt synthesize`
reports on the netlist it writes, found here for a netlist that reached P&R
without them (an older `klt`, a hand-edited netlist). OpenROAD itself is
silent about both: the pin has no net, so every other net routes and the
report says nothing.
"""

from __future__ import annotations

import pytest

from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_open_inputs import reject_open_inputs
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write,
)

#: A cell LEF for the two cells the netlists below instantiate. `VPWR` is
#: a `USE POWER` pin: every netlist omits it, and it is never a finding.
_CELL_LEF = """\
VERSION 5.8 ;
MACRO sky130_fd_sc_hd__inv_2
  CLASS CORE ;
  PIN A
    DIRECTION INPUT ;
    USE SIGNAL ;
  END A
  PIN Y
    DIRECTION OUTPUT ;
    USE SIGNAL ;
  END Y
  PIN VPWR
    DIRECTION INPUT ;
    USE POWER ;
  END VPWR
END sky130_fd_sc_hd__inv_2
MACRO sky130_fd_sc_hd__nand2_1
  CLASS CORE ;
  PIN A
    DIRECTION INPUT ;
  END A
  PIN B
    DIRECTION INPUT ;
  END B
  PIN Y
    DIRECTION OUTPUT ;
  END Y
  PIN VPWR
    DIRECTION INPUT ;
    USE POWER ;
  END VPWR
END sky130_fd_sc_hd__nand2_1
END LIBRARY
"""

#: A hand-edited hierarchical netlist: `sub` omits `B` of its NAND, and
#: nothing in the file says so.
_OPEN_PIN_NETLIST = """\
module sub(input a, output y);
  wire n;
  sky130_fd_sc_hd__nand2_1 u0 (.A(a), .Y(n));
  sky130_fd_sc_hd__inv_2 u1 (.A(n), .Y(y));
endmodule
module gcd(input a, output y);
  sub u_sub (.a(a), .y(y));
endmodule
"""

#: The flat shape the issue filed: a net cells read and nothing drives.
_UNDRIVEN_NET_NETLIST = """\
module gcd(input a, output y);
  wire \\u_sub.n ;
  sky130_fd_sc_hd__nand2_1 u0 (.A(a), .B(\\u_sub.n ), .Y(n1));
  sky130_fd_sc_hd__inv_2 u1 (.A(n1), .Y(y));
endmodule
"""

_CLEAN_NETLIST = _OPEN_PIN_NETLIST.replace(".A(a), .Y(n));", ".A(a), .B(1'b0), .Y(n));")
_BOTH_NETLIST = _OPEN_PIN_NETLIST.replace(
    "  sky130_fd_sc_hd__inv_2 u1 (.A(n), .Y(y));",
    "  sky130_fd_sc_hd__nand2_1 u1 (.A(n), .B(\\lost ), .Y(y));",
)


def _lef(tmp_path) -> str:
    """`_setup_success_env`'s fabricated install, with its cell LEF
    replaced by one that declares pins; returns the LEF's path."""
    lef = (
        tmp_path
        / "install"
        / "sky130A"
        / "libs.ref"
        / "sky130_fd_sc_hd"
        / "lef"
        / "sky130_fd_sc_hd.lef"
    )
    lef.write_text(_CELL_LEF, encoding="utf-8")
    return str(lef)


def _setup(tmp_path, monkeypatch, netlist: str) -> tuple[str, str]:
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _write(tmp_path / "gcd_synth.v", netlist)
    return request_path, _lef(tmp_path)


def test_reject_names_the_omitted_pin_by_module_instance_and_line(
    tmp_path, monkeypatch
):
    _, lef = _setup(tmp_path, monkeypatch, _OPEN_PIN_NETLIST)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        reject_open_inputs(str(tmp_path / "gcd_synth.v"), "gcd", lef)

    message = str(excinfo.value)
    assert "has 1 input pin(s) with no connection" in message
    assert "undriven net(s)" not in message
    assert (
        "module 'sub', instance 'u0' ('sky130_fd_sc_hd__nand2_1'), port 'B' (line 3)"
        in message
    )
    assert "OpenROAD routes every other net" in message
    assert "`klt synthesize`" in message


def test_reject_names_an_undriven_net_by_name(tmp_path, monkeypatch):
    _, lef = _setup(tmp_path, monkeypatch, _UNDRIVEN_NET_NETLIST)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        reject_open_inputs(str(tmp_path / "gcd_synth.v"), "gcd", lef)

    message = str(excinfo.value)
    assert "has 1 undriven net(s) with live loads" in message
    assert "module 'gcd', net 'u_sub.n' (line 3)" in message


def test_reject_reports_both_kinds_in_one_message(tmp_path, monkeypatch):
    _, lef = _setup(tmp_path, monkeypatch, _BOTH_NETLIST)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        reject_open_inputs(str(tmp_path / "gcd_synth.v"), "gcd", lef)

    assert (
        "has 1 input pin(s) with no connection and 1 undriven net(s) with live loads"
    ) in str(excinfo.value)


def test_connected_pins_and_supply_pins_omitted_pass(tmp_path, monkeypatch):
    """`.B(1'b0)` is a tie, `VPWR` is supply the netlist never names, and
    an output left unconnected is fine: nothing to report."""
    _, lef = _setup(tmp_path, monkeypatch, _CLEAN_NETLIST)

    reject_open_inputs(str(tmp_path / "gcd_synth.v"), "gcd", lef)


def test_dead_alias_passes_preflight_until_it_feeds_an_output(tmp_path, monkeypatch):
    text = """\
module gcd(input a, output y);
  wire floating, unused_alias;
  assign unused_alias = floating;
  assign y = a;
endmodule
"""
    _, lef = _setup(tmp_path, monkeypatch, text)
    path = tmp_path / "gcd_synth.v"
    reject_open_inputs(str(path), "gcd", lef)

    _write(path, text.replace("y = a", "y = unused_alias"))
    with pytest.raises(PlaceAndRouteError, match="net 'floating'"):
        reject_open_inputs(str(path), "gcd", lef)


def test_macro_pins_come_from_the_macro_lef_under_the_request_cell_name(
    tmp_path, monkeypatch
):
    """A declared macro's pins are its LEF master's, keyed by the cell name
    the netlist instantiates (the two may differ)."""
    _setup_success_env(tmp_path, monkeypatch)
    macro_lef = tmp_path / "ram.lef"
    _write(
        macro_lef,
        "MACRO ram_master\n  PIN CLK\n    DIRECTION INPUT ;\n  END CLK\n"
        "  PIN Q\n    DIRECTION OUTPUT ;\n  END Q\nEND ram_master\n",
    )
    netlist = tmp_path / "gcd_synth.v"
    _write(netlist, "module gcd(q);\n  output q;\n  ram u_ram (.Q(q));\nendmodule\n")
    macros = [{"lef": str(macro_lef), "lef_master": "ram_master", "cell_name": "ram"}]

    with pytest.raises(
        PlaceAndRouteError, match="instance 'u_ram' \\('ram'\\), port 'CLK'"
    ):
        reject_open_inputs(str(netlist), "gcd", _lef(tmp_path), macros)


def test_a_cell_no_lef_describes_is_not_refused(tmp_path, monkeypatch):
    """Nothing can be known about a cell the LEFs do not describe, so its
    pins are not checked and the nets it touches are not judged."""
    _, lef = _setup(tmp_path, monkeypatch, "")
    netlist = tmp_path / "gcd_synth.v"
    _write(
        netlist,
        "module gcd(y);\n  output y;\n  mystery u (.A(1'b0), .Y(y));\nendmodule\n",
    )

    reject_open_inputs(str(netlist), "gcd", lef)


#: A cell LEF for the latch cells of issue #11883: IHP sg13g2's
#: `sg13g2_dllrq_1` (`enable : "!GATE_N"`, `clear : "!RESET_B"`), its tie
#: cell and a NAND, each with its Liberty pin directions.
_LATCH_LEF = """\
VERSION 5.8 ;
MACRO sg13g2_dllrq_1
  CLASS CORE ;
  PIN D
    DIRECTION INPUT ;
    USE SIGNAL ;
  END D
  PIN GATE_N
    DIRECTION INPUT ;
    USE SIGNAL ;
  END GATE_N
  PIN RESET_B
    DIRECTION INPUT ;
    USE SIGNAL ;
  END RESET_B
  PIN Q
    DIRECTION OUTPUT ;
    USE SIGNAL ;
  END Q
  PIN VPWR
    DIRECTION INPUT ;
    USE POWER ;
  END VPWR
END sg13g2_dllrq_1
MACRO sg13g2_tiehi
  CLASS CORE ;
  PIN L_HI
    DIRECTION OUTPUT ;
    USE SIGNAL ;
  END L_HI
END sg13g2_tiehi
MACRO sg13g2_nand2_1
  CLASS CORE ;
  PIN A
    DIRECTION INPUT ;
    USE SIGNAL ;
  END A
  PIN B
    DIRECTION INPUT ;
    USE SIGNAL ;
  END B
  PIN Y
    DIRECTION OUTPUT ;
    USE SIGNAL ;
  END Y
END sg13g2_nand2_1
END LIBRARY
"""

#: The netlist `klt synthesize` writes for issue #11883's reproducer once
#: `latch_map` ties the control: `sg13g2_tiehi.L_HI` drives `RESET_B`.
_TIED_LATCH_NETLIST = """\
module latch_demo(input gate_n, input d, output q);
  wire _0_;
  sg13g2_dllrq_1 _1_ (
    .D(d),
    .GATE_N(gate_n),
    .Q(q),
    .RESET_B(_0_)
  );
  sg13g2_tiehi _2_ (
    .L_HI(_0_)
  );
endmodule
"""
#: The same latch before the tie: no connection names `RESET_B`.
_UNTIED_LATCH_NETLIST = """\
module latch_demo(input gate_n, input d, output q);
  sg13g2_dllrq_1 _0_ (
    .D(d),
    .GATE_N(gate_n),
    .Q(q)
  );
endmodule
"""


def _latch_lef(tmp_path) -> str:
    return _write(tmp_path / "sg13g2_stdcell.lef", _LATCH_LEF)


def test_a_tied_latch_control_pin_passes_the_preflight(tmp_path, monkeypatch):
    """The `latch_map` tie of issue #11883 as `klt synthesize` writes it: the
    control pin is driven by the tie cell, so nothing is open."""
    _setup_success_env(tmp_path, monkeypatch)
    netlist = _write(tmp_path / "latch_demo_synth.v", _TIED_LATCH_NETLIST)

    reject_open_inputs(netlist, "latch_demo", _latch_lef(tmp_path))


def test_a_latch_control_pin_left_unconnected_is_still_named(tmp_path, monkeypatch):
    """The control: without the tie the pin is an open input, refused by pin
    -- the tie cleared the finding, it did not silence the check."""
    _setup_success_env(tmp_path, monkeypatch)
    netlist = _write(tmp_path / "latch_demo_synth.v", _UNTIED_LATCH_NETLIST)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        reject_open_inputs(netlist, "latch_demo", _latch_lef(tmp_path))

    assert "instance '_0_' ('sg13g2_dllrq_1'), port 'RESET_B' (line 2)" in str(
        excinfo.value
    )


def test_an_unrelated_omitted_input_is_still_refused_beside_a_tie(
    tmp_path, monkeypatch
):
    """The tie covers the one pin it names: a NAND missing its `B` in the
    same netlist is still refused, and only it."""
    _setup_success_env(tmp_path, monkeypatch)
    netlist = _write(
        tmp_path / "latch_demo_synth.v",
        _TIED_LATCH_NETLIST.replace(
            "endmodule",
            "  sg13g2_nand2_1 u_n (.A(d), .Y(q));\nendmodule",
        ),
    )

    with pytest.raises(PlaceAndRouteError) as excinfo:
        reject_open_inputs(netlist, "latch_demo", _latch_lef(tmp_path))

    message = str(excinfo.value)
    assert "has 1 input pin(s) with no connection" in message
    assert "instance 'u_n' ('sg13g2_nand2_1'), port 'B' (line 12)" in message
    assert "RESET_B" not in message


def test_unreadable_netlist_is_not_an_error(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, _CLEAN_NETLIST)

    reject_open_inputs(str(tmp_path / "absent.v"), "gcd", _lef(tmp_path))


def test_run_place_and_route_refuses_before_any_stage(tmp_path, monkeypatch, capsys):
    """Through `run_place_and_route`: the refusal is the error envelope,
    no OpenROAD subprocess runs, and the response is never an `ok`."""
    request_path, _ = _setup(tmp_path, monkeypatch, _OPEN_PIN_NETLIST)
    monkeypatch.setattr(
        "klayout_tools.place_and_route.run_stage",
        lambda *args, **kwargs: pytest.fail("a P&R stage ran"),
    )

    with pytest.raises(PlaceAndRouteError, match="port 'B' \\(line 3\\)"):
        run_place_and_route(request_path)
    assert main(["place-and-route", request_path, "--format", "json"]) == 1
    assert "port 'B'" in capsys.readouterr().err


def test_stubbed_route_still_succeeds_on_a_clean_netlist(tmp_path, monkeypatch):
    """The control: a netlist with every input connected routes as before
    under the stubbed engine -- the new pre-flight adds no refusal."""
    request_path, _ = _setup(tmp_path, monkeypatch, _CLEAN_NETLIST)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"

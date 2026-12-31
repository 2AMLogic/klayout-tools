"""The supply-pin counts of ``klt place-and-route`` (issue #10923).

A probe behind ``pdngen`` counts the instance supply pins that
``global_connect`` left without a net -- the population OpenROAD's own
``[WARNING PDN-0189]`` names -- and, separately, those on the opposite rail.
This module pins the probe's Tcl, the counts and their bounded samples in
the response, the warning a nonzero or unmeasured count earns, and the
opt-in that fails the floorplan stage, against the stubbed engine; the
probe's own logic also runs in ``tclsh`` over a stand-in database. The rules
that connect those pins are
``tests/test_place_and_route_power_connections.py``; the real-engine
counterpart of both is
``tests/test_place_and_route_power_connections_live.py``.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    _power_delivery_lines,
    _validate_power,
    run_place_and_route,
)
from klayout_tools.place_and_route_power_pins import rail_label_evidence
from klayout_tools.place_and_route_power_supplies import (
    _brace_unsafe_reason,
    parse_supply_report,
    supply_probe_lines,
    supply_warnings,
)
from test_place_and_route import _BASE_STRAPS, _setup_success_env
from test_place_and_route_power_connections import (
    _BEGIN,
    _END,
    _RULES,
    _floorplan,
    _probe_stdout,
    _stub_floorplan,
    _validated,
)

_PDNGEN_STDOUT = (
    "[WARNING PDN-0189] Supply pin u_sram/VDDMAC is not connected to any net.\n"
    "[WARNING PDN-0189] Supply pin u_sram/VSSMAC is not connected to any net.\n"
    "[INFO PDN-0001] Inserting grid: grid\n"
)

_MEASURED = {"count": 2, "sample": ["u_sram/VDDMAC", "u_sram/VSSMAC"], "reason": None}


def _supply_warnings(report) -> list[str]:
    return [w for w in report["warnings"] if w.startswith("unconnected supply pins")]


def test_probe_counts_supply_pins_without_a_net_after_pdngen():
    """The Tcl the engine runs, as verified live (issue #10923): signal type
    POWER/GROUND, ``getNet`` answering ``NULL``."""
    lines = _power_delivery_lines(_validated(), "sky130_fd_sc_hd", None)
    probe = "\n".join(lines[lines.index("pdngen") + 1 :])

    assert probe.startswith(f'puts "{_BEGIN}"\n')
    assert probe.endswith(f'puts "{_END}"')
    assert 'if {$klt_sig ne "POWER" && $klt_sig ne "GROUND"} continue' in probe
    assert 'if {$klt_net eq "NULL"} {' in probe
    assert "if {[$klt_net getName] ni $klt_rails} continue" in probe
    assert 'puts "KLT_UNCONNECTED_SUPPLY_COUNT [llength $klt_open]"' in probe
    assert 'puts "KLT_CROSSED_SUPPLY_COUNT [llength $klt_crossed]"' in probe
    assert (
        "if {[catch {klt_unconnected_supplies 20 [list {VDD}] [list {VSS}]} "
        "klt_supply_error]} {" in probe
    )


def test_probe_braces_balance_without_the_engine():
    """A stubbed engine never parses Tcl: an unbalanced brace reached the
    real one as ``[ERROR STA-0341] incomplete command at end of file``. The
    same counter that admits caller patterns must find the probe sound."""
    probe = " ".join(supply_probe_lines(_validated()))

    assert _brace_unsafe_reason(probe) is None
    assert (
        "klt_unconnected_supplies 3 [list {VDD}] [list {VSS}]} klt_supply_error"
        in " ".join(supply_probe_lines(_validated(), 3))
    )
    assert "KLT_UNCONNECTED_SUPPLIES_FAILED $klt_supply_error" in probe


def test_unconnected_supply_pins_are_counted_sampled_and_warned(
    tmp_path, monkeypatch, capsys
):
    """An unmatched supply pin does not fail the run: the response carries
    the count beside a bounded sample, and ``warnings`` names the pins."""
    _request, report = _floorplan(
        tmp_path,
        monkeypatch,
        _PDNGEN_STDOUT + _probe_stdout(2, _MEASURED["sample"]),
    )

    assert report["status"] == "ok"
    assert report["power"]["unconnected_supplies"] == _MEASURED
    assert report["stages"][0]["unconnected_supplies"] == _MEASURED
    (warning,) = _supply_warnings(report)
    assert (
        "2 instance supply pins have no net after global_connect and pdngen" in warning
    )
    assert "u_sram/VDDMAC, u_sram/VSSMAC" in warning
    assert "request.power.global_connections" in warning
    assert "does not strap" in warning
    assert "power.unconnected_supplies" in warning
    assert warning in capsys.readouterr().err


def test_connected_supplies_report_zero_and_add_no_warning(tmp_path, monkeypatch):
    _request, report = _floorplan(
        tmp_path, monkeypatch, _probe_stdout(0), global_connections=_RULES
    )

    assert report["power"]["unconnected_supplies"] == {
        "count": 0,
        "sample": [],
        "reason": None,
    }
    assert _supply_warnings(report) == []


def test_sample_is_bounded_and_the_warning_says_how_many_are_left_out(
    tmp_path, monkeypatch
):
    pins = [f"u_{i}/VDDMAC" for i in range(25)]
    _request, report = _floorplan(tmp_path, monkeypatch, _probe_stdout(25, pins))
    block = report["power"]["unconnected_supplies"]

    assert block["count"] == 25
    assert block["sample"] == pins[:20]
    (warning,) = _supply_warnings(report)
    assert "25 instance supply pins" in warning
    assert "u_19/VDDMAC, and 5 more" in warning
    assert "u_20/VDDMAC" not in warning


def test_one_unmatched_pin_is_reported_in_the_singular(tmp_path, monkeypatch):
    _request, report = _floorplan(
        tmp_path, monkeypatch, _probe_stdout(1, ["u_sram/VDDMAC"])
    )

    assert report["power"]["unconnected_supplies"]["count"] == 1
    (warning,) = _supply_warnings(report)
    assert "1 instance supply pin has no net" in warning


def test_failed_probe_reports_a_null_count_never_a_zero(tmp_path, monkeypatch):
    _request, report = _floorplan(
        tmp_path, monkeypatch, _probe_stdout(failed='invalid command name "x"')
    )

    assert report["status"] == "ok"
    assert report["power"]["unconnected_supplies"] == {
        "count": None,
        "sample": [],
        "reason": 'invalid command name "x"',
    }
    (warning,) = _supply_warnings(report)
    assert 'not measured: invalid command name "x"' in warning


def test_a_run_without_request_power_does_not_measure(tmp_path, monkeypatch):
    """Nothing connects supplies at the floorplan stage without
    ``request.power``, so there is no count to report."""
    request_path = _setup_success_env(tmp_path, monkeypatch, target_stage="floorplan")
    _stub_floorplan(monkeypatch, _probe_stdout(4))

    report = run_place_and_route(request_path)

    assert report["power"]["unconnected_supplies"] is None
    assert report["stages"][0]["unconnected_supplies"] is None
    assert _supply_warnings(report) == []


def test_warnings_are_replayed_from_the_floorplan_stage_entry():
    """A ``--resume``d run never re-runs the stage; its record carries it."""
    (warning,) = supply_warnings([{"unconnected_supplies": _MEASURED}])

    assert "u_sram/VDDMAC, u_sram/VSSMAC" in warning
    assert supply_warnings([]) == []
    assert supply_warnings([{}]) == []


@pytest.mark.parametrize(
    "stdout, expected",
    [
        ("", None),
        (_PDNGEN_STDOUT, None),
        (
            _PDNGEN_STDOUT + _probe_stdout(3, ["a/VDD", "b/VSS", "c/VDD"]),
            {"count": 3, "sample": ["a/VDD", "b/VSS", "c/VDD"], "reason": None},
        ),
        (
            _BEGIN + "\nengine chatter\nKLT_UNCONNECTED_SUPPLY_COUNT 2\n"
            "KLT_UNCONNECTED_SUPPLY a/P1\n[WARNING X-1] noise\n"
            "KLT_UNCONNECTED_SUPPLY a/P2\n" + _END + "\n",
            {"count": 2, "sample": ["a/P1", "a/P2"], "reason": None},
        ),
        (
            _probe_stdout(1, ["old/PIN"]) + _probe_stdout(9),
            {"count": 1, "sample": ["old/PIN"], "reason": None},
        ),
        (
            _BEGIN + "\n" + _END,
            {"count": None, "sample": [], "reason": "the engine printed no count"},
        ),
        (_probe_stdout(failed="boom"), {"count": None, "sample": [], "reason": "boom"}),
        (
            _probe_stdout(failed=""),
            {"count": None, "sample": [], "reason": "the engine reported no cause"},
        ),
        (
            _BEGIN + "\nKLT_UNCONNECTED_SUPPLY_COUNT oops\n" + _END,
            {"count": None, "sample": [], "reason": "the engine printed no count"},
        ),
    ],
)
def test_parse_supply_report(stdout, expected):
    assert parse_supply_report(stdout) == expected


def test_require_connected_supplies_fails_the_floorplan_stage_naming_the_pins(
    tmp_path, monkeypatch
):
    with pytest.raises(PlaceAndRouteError) as exc:
        _floorplan(
            tmp_path,
            monkeypatch,
            _probe_stdout(2, _MEASURED["sample"]),
            require_connected_supplies=True,
        )

    message = str(exc.value)
    assert message.startswith("request.power.require_connected_supplies")
    assert (
        "2 instance supply pins have no net after global_connect and pdngen" in message
    )
    assert "u_sram/VDDMAC, u_sram/VSSMAC" in message


def test_require_connected_supplies_passes_when_every_pin_has_a_net(
    tmp_path, monkeypatch
):
    _request, report = _floorplan(
        tmp_path,
        monkeypatch,
        _probe_stdout(0),
        global_connections=_RULES,
        require_connected_supplies=True,
    )

    assert report["status"] == "ok"
    assert report["power"]["unconnected_supplies"]["count"] == 0


def test_require_connected_supplies_fails_when_the_count_was_not_measured(
    tmp_path, monkeypatch
):
    """The gate cannot vouch for what it could not measure."""
    with pytest.raises(PlaceAndRouteError) as exc:
        _floorplan(
            tmp_path,
            monkeypatch,
            _probe_stdout(failed="boom"),
            require_connected_supplies=True,
        )

    message = str(exc.value)
    assert message.startswith("request.power.require_connected_supplies")
    assert "not measured" in message
    assert "boom" in message


def test_an_unmatched_pin_does_not_fail_a_run_that_did_not_opt_in(
    tmp_path, monkeypatch
):
    _request, report = _floorplan(
        tmp_path, monkeypatch, _probe_stdout(2, _MEASURED["sample"])
    )

    assert report["status"] == "ok"
    assert report["power"]["unconnected_supplies"]["count"] == 2


@pytest.mark.parametrize(
    "rule, labels",
    [
        (
            {"net_role": "power", "pin_pattern": "^VPWR$"},
            {"VPWR": "VDD", "VGND": "VSS"},
        ),
        (
            {"net_role": "ground", "pin_pattern": "^VSSMAC$"},
            {"VPWR": "VDD", "VGND": "VSS"},
        ),
        ({"net_role": "ground", "pin_pattern": "^VPWR$"}, None),
        ({"net_role": "power", "pin_pattern": "^V.*$"}, None),
        ({"net_role": "ground", "pin_pattern": "VPWR(?<n>)"}, None),
    ],
)
def test_a_rule_that_may_rerail_a_label_withdraws_its_evidence(rule, labels):
    """The library's VPWR/VGND evidence only holds while no caller rule can
    bind one of those labels to the other rail's net. A pattern Python
    cannot read is treated as one that might. An ambiguous table echoes
    ``null``, as an ambiguous library override already does."""
    power = _validate_power(
        {"straps": _BASE_STRAPS, "global_connections": [rule]},
        "sky130_fd_sc_hd",
        None,
    )
    power["power_net"], power["ground_net"] = "VDD", "VSS"

    assert rail_label_evidence(power, "sky130_fd_sc_hd", None) == {
        "library_rail_labels": labels
    }


_FAKE_ODB = """\
namespace eval ord {}
proc ord::get_db_block {} { return block }
proc block {method} { return {u0} }
proc u0 {method} {
  if {$method eq "getName"} { return u0 }
  return [dict keys $::pins]
}
foreach pin [dict keys $pins] {
  proc $pin {method} [string map [list PIN $pin] {
    lassign [dict get $::pins PIN] sig net
    switch $method {
      getSigType { return $sig }
      getNet { return $net }
      getMTerm { return mterm_PIN }
    }
  }]
  proc mterm_$pin {method} [list return $pin]
}
foreach net {VDD_A VSS_A other} {
  proc $net {method} [list return $net]
}
"""


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="requires a Tcl interpreter")
@pytest.mark.parametrize(
    "pins, unconnected, crossed",
    [
        ({"VDDMAC": ("POWER", "VDD_A"), "VSSMAC": ("GROUND", "VSS_A")}, [], []),
        (
            {"VDDMAC": ("POWER", "NULL"), "VSSMAC": ("GROUND", "NULL")},
            ["u0/VDDMAC", "u0/VSSMAC"],
            [],
        ),
        (
            {"VDDMAC": ("POWER", "VSS_A"), "VSSMAC": ("GROUND", "VDD_A")},
            [],
            ["u0/VDDMAC", "u0/VSSMAC"],
        ),
        (
            {"VDDMAC": ("POWER", "VSS_A"), "VSSMAC": ("GROUND", "VSS_A")},
            [],
            ["u0/VDDMAC"],
        ),
        ({"VDDIO": ("POWER", "other"), "A": ("SIGNAL", "VSS_A")}, [], []),
    ],
)
def test_probe_tells_an_open_pin_from_one_on_the_opposite_rail(
    pins, unconnected, crossed
):
    """The emitted probe, run in ``tclsh`` over a stand-in database: which
    net a supply pin has matters, not only whether it has one."""
    power = _validate_power(
        {"power_net": "VDD_A", "ground_net": "VSS_A", "straps": _BASE_STRAPS}
    )
    table = " ".join(f"{pin} {{{sig} {net}}}" for pin, (sig, net) in pins.items())
    script = [f"set pins {{{table}}}", _FAKE_ODB, *supply_probe_lines(power)]

    result = subprocess.run(
        ["tclsh"],
        input="\n".join(script) + "\n",
        text=True,
        capture_output=True,
        check=True,
        timeout=5,
    )

    for field, expected in (
        ("unconnected_supplies", unconnected),
        ("crossed_supplies", crossed),
    ):
        assert parse_supply_report(result.stdout, field) == {
            "count": len(expected),
            "sample": expected,
            "reason": None,
        }


def test_crossed_supply_pins_are_reported_apart_from_open_ones(
    tmp_path, monkeypatch, capsys
):
    crossed = ["u_sram/VDDMAC", "u_sram/VSSMAC"]
    _request, report = _floorplan(
        tmp_path, monkeypatch, _probe_stdout(0, crossed=crossed)
    )
    measured = {"count": 2, "sample": crossed, "reason": None}

    assert report["status"] == "ok"
    assert report["power"]["unconnected_supplies"]["count"] == 0
    assert report["power"]["crossed_supplies"] == measured
    assert report["stages"][0]["crossed_supplies"] == measured
    assert _supply_warnings(report) == []
    (warning,) = [w for w in report["warnings"] if w.startswith("crossed supply")]
    assert "2 instance supply pins sit on the opposite rail" in warning
    assert "u_sram/VDDMAC, u_sram/VSSMAC" in warning
    assert "net_role and pin_pattern" in warning
    assert "power.crossed_supplies" in warning
    assert warning in capsys.readouterr().err


def test_a_pin_claimed_by_both_roles_fails_the_gate_once_crossed(tmp_path, monkeypatch):
    """Request validation cannot tell which of two engine patterns binds a
    pin, so it accepts both; the engine's answer is what the gate reads."""
    rules = [
        {"net_role": "ground", "pin_pattern": "^V(DD|SS)MAC$"},
        {"net_role": "power", "pin_pattern": "^V(DD|SS)MAC$"},
    ]

    with pytest.raises(PlaceAndRouteError) as exc:
        _floorplan(
            tmp_path,
            monkeypatch,
            _probe_stdout(0, crossed=["u_sram/VDDMAC"]),
            global_connections=rules,
            require_connected_supplies=True,
        )

    message = str(exc.value)
    assert message.startswith("request.power.require_connected_supplies")
    assert "1 instance supply pin sits on the opposite rail" in message
    assert "u_sram/VDDMAC" in message
    assert "have no net" not in message


def test_the_gate_names_open_and_crossed_pins_together(tmp_path, monkeypatch):
    with pytest.raises(PlaceAndRouteError) as exc:
        _floorplan(
            tmp_path,
            monkeypatch,
            _probe_stdout(1, ["u0/VPP"], crossed=["u0/VDDMAC"]),
            require_connected_supplies=True,
        )

    message = str(exc.value)
    assert "1 instance supply pin has no net" in message
    assert "u0/VPP" in message
    assert "1 instance supply pin sits on the opposite rail" in message
    assert "u0/VDDMAC" in message


def test_an_unmeasured_probe_leaves_both_counts_null(tmp_path, monkeypatch):
    """No comparison was made, so ``crossed_supplies`` is no ``0`` either."""
    _request, report = _floorplan(tmp_path, monkeypatch, _probe_stdout(failed="boom"))

    unmeasured = {"count": None, "sample": [], "reason": "boom"}
    assert report["power"]["crossed_supplies"] == unmeasured
    assert any(
        w.startswith("crossed supply pins") and "not measured: boom" in w
        for w in report["warnings"]
    )

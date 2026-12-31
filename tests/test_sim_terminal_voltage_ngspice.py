"""Real-``ngspice`` tests for ``checks.terminal_voltage`` (issue #12146).

They skip when ngspice is not installed; validation, file reading and status
rules are covered without it in ``test_sim_terminal_voltage.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_checkpoint
from klayout_tools import sim_terminal_voltage as tv
from klayout_tools.sim_exit_reason import exit_reason_env

pytestmark = [pytest.mark.usefixtures("real_build_identity_git"), _SKIP_NO_NGSPICE]

_PAIR_NAMES = ("vgs", "vgd", "vds", "vgb", "vdb", "vsb")
_TRAN = {"kind": "tran", "args": "0.1n 10n"}


def _all(limit: float) -> dict[str, float]:
    return dict.fromkeys(_PAIR_NAMES, limit)


def _checks(limits: dict) -> dict:
    return {"terminal_voltage": {"limits": limits}}


def _write(tmp_path: Path, netlist: str, request: dict) -> Path:
    (tmp_path / "dut.cir").write_text(netlist)
    path = tmp_path / "request.json"
    path.write_text(json.dumps({"netlist": "dut.cir", "analysis": _TRAN, **request}))
    return path


def _devices(corner: dict) -> dict[str, dict]:
    return {d["instance"]: d for d in corner["terminal_voltage"]["devices"]}


def _peaks(device: dict) -> dict[str, float]:
    return {pair: entry["peak_v"] for pair, entry in device["pairs"].items()}


# Every terminal has its own waveform, all peaking at 5 ns; the gate's is a
# negative excursion and dominates. `st` peaks at t=0 and only falls.
_FIXTURE = """\
* terminal voltage fixture
.include cell.inc
.model hvn nmos level=1
.model lvn nmos level=1
.global vglob
.subckt half d g
M1 d g 0 0 lvn W=1u L=1u
M2 d gnd vglob 0 lvn W=1u L=1u
.ends
Vg g 0 PWL(0 0 5n -3 10n 0)
Vd d 0 PWL(0 0 5n 2 10n 0)
Vs s 0 PWL(0 0 5n 0.5 10n 0)
Vb b 0 PWL(0 0 5n -0.25 10n 0)
Vst st 0 PWL(0 2.5 3n 0 10n 0)
Vgl vglob 0 0.7
M1 d g s b hvn W=1u L=1u
M2 d g s b lvn W=1u L=1u
M3 d st 0 0 hvn W=1u L=1u
X1 d g 0 0 sky130_fd_pr__nfet_01v8
Xa d g half
Xb d s half
"""
_WRAPPER = """\
.subckt sky130_fd_pr__nfet_01v8 d g s b w=1u l=1u
Msky130 d g s b inner w={w} l={l}
.model inner nmos level=1
.ends
"""
_LIMITS = {
    "hvn": _all(6),
    "lvn": {**_all(6), "vgs": 3.3, "vds": 2},
    # Every one of these is met exactly: equality passes.
    "sky130_fd_pr__nfet_01v8": {
        "vgs": 3,
        "vgd": 5,
        "vds": 2,
        "vgb": 3,
        "vdb": 2,
        "vsb": 0,
    },
}


@pytest.fixture(scope="module")
def fixture_report(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("tv")
    (tmp_path / "cell.inc").write_text(_WRAPPER)
    path = _write(
        tmp_path,
        _FIXTURE,
        {
            "corners": {"temperature_c": [27, 125]},
            "measurements": [
                {
                    "name": "vd_max",
                    "spice": ".meas tran vd_max MAX v(d)",
                    "limits": {"max": 3},
                }
            ],
            "checks": _checks(_LIMITS),
        },
    )
    return sim.run_sim(str(path), backend="local")


def test_all_six_pairs_map_to_their_terminals(fixture_report):
    for corner in fixture_report["corners"]:
        device = _devices(corner)["M1"]
        assert _peaks(device) == pytest.approx(
            {
                "vgs": 3.5,
                "vgd": 5.0,
                "vds": 1.5,
                "vgb": 2.75,
                "vdb": 2.25,
                "vsb": 0.75,
            }
        )
        for entry in device["pairs"].values():
            assert entry["peak_time_s"] == pytest.approx(5e-9)
            assert entry["status"] == "pass"


def test_startup_samples_and_tied_terminals(fixture_report):
    device = _devices(fixture_report["corners"][0])["M3"]
    assert device["pairs"]["vgs"]["peak_v"] == pytest.approx(2.5)
    assert device["pairs"]["vgs"]["peak_time_s"] == 0.0
    assert device["pairs"]["vsb"]["peak_v"] == 0.0


@pytest.mark.parametrize(
    ("args", "peak", "reasons", "check_status", "run_status"),
    [
        ("0.1n 10n", 3.5, [], "fail", "fail"),
        ("0.1n 10n 2n", 3.5, ["late_start"], "fail", "fail"),
        ("0.1n 10n 6n", 0.0, ["late_start"], "incomplete", "inconclusive"),
    ],
)
def test_recording_window_and_startup_violation(
    tmp_path, args, peak, reasons, check_status, run_status
):
    netlist = (
        ".model nm nmos level=1\nVg g 0 PWL(0 0 5n 3.5 6n 0 10n 0)\nM1 0 g 0 0 nm\n"
    )
    path = _write(
        tmp_path,
        netlist,
        {
            "analysis": {"kind": "tran", "args": args},
            "checks": _checks({"nm": _all(3)}),
        },
    )
    report = sim.run_sim(str(path), backend="local")
    corner = report["corners"][0]
    block = corner["terminal_voltage"]
    assert _devices(corner)["M1"]["pairs"]["vgs"]["peak_v"] == pytest.approx(peak)
    assert block["reasons"] == reasons
    assert block["status"] == check_status
    assert corner["status"] == report["status"] == run_status


def test_terminal_voltage_uses_the_primary_transient_with_a_line_search(tmp_path):
    netlist = (
        "Vdrive gate 0 0.25\nM1 0 gate 0 0 nm\n.model nm nmos level=1\n"
        "R1 gate a 50\nT1 a 0 out 0 Z0=50 TD=1n\nR2 out 0 50\n"
    )
    search = {
        "source": "Vdrive",
        "lo": 0,
        "hi": 2,
        "tol": 0.01,
        "max_iter": 10,
        "analysis": _TRAN,
        "predicate": {"expr": "v(out) > 0.5", "at": "end"},
    }
    path = _write(
        tmp_path,
        netlist,
        {
            "measurements": [{"name": "trip", "search": search}],
            "checks": _checks({"nm": _all(0.5)}),
        },
    )
    report = sim.run_sim(str(path), backend="local")
    (corner,) = report["corners"]
    assert report["status"] == corner["terminal_voltage"]["status"] == "pass"
    assert _peaks(_devices(corner)["M1"])["vgs"] == pytest.approx(0.25)
    assert corner["measurements"][0]["value"] == pytest.approx(1.0, abs=0.01)


def test_every_kind_of_device_is_listed_once(fixture_report):
    for corner in fixture_report["corners"]:
        devices = _devices(corner)
        assert sorted(devices) == sorted(
            ["M1", "M2", "M3", "X1", "Xa.M1", "Xa.M2", "Xb.M1", "Xb.M2"]
        )
        assert devices["X1"]["model"] == "sky130_fd_pr__nfet_01v8"
        # Two calls of one subcircuit keep their own results.
        assert devices["Xa.M1"]["pairs"]["vgs"]["peak_v"] == pytest.approx(3.0)
        assert devices["Xb.M1"]["pairs"]["vgs"]["peak_v"] == pytest.approx(0.5)
        # `gnd` and a `.global` node inside a subcircuit are ngspice's nodes.
        assert devices["Xa.M2"]["nodes"]["gate"] == "0"
        assert devices["Xa.M2"]["nodes"]["source"] == "vglob"
        assert devices["Xa.M2"]["pairs"]["vsb"]["peak_v"] == pytest.approx(0.7)
        assert corner["terminal_voltage"]["unresolved"] == []
        assert corner["terminal_voltage"]["reasons"] == []


@pytest.mark.parametrize(
    ("limit", "reused", "status"), [(2.0, 1, "pass"), (0.5, 0, "fail")]
)
def test_resume_respects_terminal_voltage_ratings(
    tmp_path, monkeypatch, limit, reused, status
):
    netlist = ".model nm nmos level=1\nVg gate 0 1\nM1 0 gate 0 0 nm\n"
    path = _write(tmp_path, netlist, {"checks": _checks({"nm": _all(2.0)})})
    artifacts = str(tmp_path / "results")
    # Retain the completed corner as it would be after an interruption.
    with monkeypatch.context() as patch:
        patch.setattr(sim_checkpoint._Checkpoint, "clear", lambda self: None)
        first = sim.run_sim(
            str(path), backend="local", resume=True, artifacts_dir=artifacts
        )
    assert first["status"] == "pass"

    request = json.loads(path.read_text())
    request["checks"]["terminal_voltage"]["limits"]["nm"]["vgs"] = limit
    path.write_text(json.dumps(request))
    report = sim.run_sim(
        str(path), backend="local", resume=True, artifacts_dir=artifacts
    )
    assert report["environment"]["resume"]["resumed_corners"] == reused
    assert report["status"] == status
    assert _devices(report["corners"][0])["M1"]["pairs"]["vgs"]["limit_v"] == limit


def test_limits_follow_the_model_and_grade_the_corner(fixture_report):
    assert fixture_report["status"] == "fail"
    assert fixture_report["failed"] == 2
    for corner in fixture_report["corners"]:
        devices = _devices(corner)
        same_waveform = devices["M1"]["pairs"]["vgs"], devices["M2"]["pairs"]["vgs"]
        assert [e["status"] for e in same_waveform] == ["pass", "exceeds"]
        assert same_waveform[1]["limit_v"] == 3.3
        assert same_waveform[1]["margin_v"] == pytest.approx(-0.2)
        assert {e["status"] for e in devices["X1"]["pairs"].values()} == {"pass"}
        assert corner["terminal_voltage"]["status"] == "fail"
        assert corner["measurements"][0]["status"] == "pass"
        assert [d["code"] for d in corner["diagnostics"]] == [tv.EXCEEDED_CODE]
    assert fixture_report["coverage"]["skipped"] == []


def test_more_than_99_pairs_need_no_probe_expressions(tmp_path):
    lines = ["* many devices", ".model nm nmos level=1"]
    for i in range(40):
        lines.append(f"Vg{i} g{i} 0 PULSE(0 {1 + i / 100} 1n 1n 1n 3n 20n)")
        lines.append(f"Vd{i} d{i} 0 {2 + i / 100}")
        lines.append(f"M{i} d{i} g{i} 0 0 nm W=1u L=1u")
    path = _write(
        tmp_path, "\n".join(lines) + "\n", {"checks": _checks({"nm": _all(5)})}
    )
    report = sim.run_sim(str(path), backend="local")
    corner = report["corners"][0]
    assert report["status"] == "pass", corner["diagnostics"]
    assert report["coverage"]["nothing_checked"] is False
    devices = _devices(corner)
    assert len(devices) == 40
    pairs = {
        frozenset((device["nodes"][first], device["nodes"][second]))
        for device in devices.values()
        for _, first, second in tv.PAIRS
    }
    assert len(pairs) > 99
    assert devices["M39"]["pairs"]["vgd"]["peak_v"] == pytest.approx(2.39)
    assert "par_call_cap" not in json.dumps(report)


def test_unrated_and_undiscovered_devices_cannot_pass(tmp_path):
    # `.lib` content is outside what netlist discovery reads.
    (tmp_path / "hidden.lib").write_text(
        ".lib tt\n.subckt cell d g\nM1 d g 0 0 nm\n.model nm nmos level=1\n"
        ".ends\n.endl\n"
    )
    netlist = (
        f'.lib "{tmp_path / "hidden.lib"}" tt\n.model nm nmos level=1\n'
        "Vd d 0 1\nVg g 0 1\nM1 d g 0 0 nm\nX1 d g cell\n"
    )
    path = _write(
        tmp_path,
        netlist,
        {
            "measurements": [{"name": "v", "expr": "v(d)[0]", "limits": {"max": 2}}],
            "checks": _checks({"nm": {"vds": 5}}),
        },
    )
    report = sim.run_sim(str(path), backend="local")
    corner = report["corners"][0]
    block = corner["terminal_voltage"]
    assert (report["status"], corner["status"]) == ("inconclusive", "inconclusive")
    assert block["status"] == "incomplete"
    assert block["reasons"] == ["unresolved_devices", "unrated_pairs"]
    assert block["unresolved"] == [
        {"instance": "x1.m1", "model": "nm", "reason": "undiscovered_device"}
    ]
    pairs = _devices(corner)["M1"]["pairs"]
    assert pairs["vds"]["status"] == "pass"
    # An unrated pair still reports its peak, and no verdict.
    assert pairs["vgs"]["status"] == "unrated"
    assert pairs["vgs"]["peak_v"] == pytest.approx(1.0)
    assert pairs["vgs"]["limit_v"] is None
    # The measurement's own numbers are still trustworthy.
    assert report["measurements"][0]["status"] == "pass"
    assert [r["reason"] for r in report["coverage"]["skipped"]] == [tv.INCOMPLETE_CODE]


def test_unsaved_nodes_are_unavailable_not_passing(tmp_path):
    netlist = ".model nm nmos level=1\nVd d 0 1\nVg g 0 1\n.save v(d)\nM1 d g 0 0 nm\n"
    path = _write(
        tmp_path,
        netlist,
        {"options": {"save_mode": "netlist"}, "checks": _checks({"nm": _all(5)})},
    )
    corner = sim.run_sim(str(path), backend="local")["corners"][0]
    block = corner["terminal_voltage"]
    assert corner["status"] == "inconclusive"
    assert block["reasons"] == ["unavailable_waveform"]
    pairs = block["devices"][0]["pairs"]
    assert pairs["vds"]["status"] == "pass"
    assert pairs["vgs"]["status"] == "unavailable"
    assert pairs["vgs"]["peak_v"] is None


def test_disabled_report_shape_and_kept_artifacts(tmp_path):
    netlist = ".model nm nmos level=1\nVd d 0 1\nM1 d d 0 0 nm\n"
    options = {"keep_artifacts": True}
    off = sim.run_sim(
        str(_write(tmp_path, netlist, {"options": options})), backend="local"
    )
    on_path = _write(
        tmp_path, netlist, {"options": options, "checks": _checks({"nm": _all(5)})}
    )
    on = sim.run_sim(str(on_path), backend="local-parallel")
    assert set(on["corners"][0]) - set(off["corners"][0]) == {"terminal_voltage"}
    assert set(on) - set(off) == set()
    assert on["status"] == "pass"
    corner_dir = Path(on["corners"][0]["artifacts"]["deck"]).parent
    assert not list(corner_dir.glob("terminal_voltage.*"))
    dry = sim.run_sim(str(on_path), backend="local", dry_run=True)
    assert dry["warnings"] == []


@pytest.mark.parametrize(("limit", "status"), [(5, "pass"), (1, "fail")])
def test_waveform_capture_and_ratings_each_count_as_checked(tmp_path, limit, status):
    path = _write(
        tmp_path,
        ".model nm nmos level=1\nVd d 0 2\nM1 d 0 0 0 nm\n",
        {
            "options": {"capture_only": True, "waveforms": True},
            "checks": _checks({"nm": _all(limit)}),
        },
    )
    report = sim.run_sim(str(path), backend="local")
    assert report["status"] == status
    assert {row.rsplit("/", 1)[-1] for row in report["coverage"]["checked"]} == {
        "terminal_voltage",
        "waveform_capture",
    }


def test_dotted_net_names_are_not_read_as_ground_or_global(tmp_path):
    # `bias.gnd` and `local.bias` are ordinary nets, held apart from ground and
    # from the `.global bias`; so is `x.gnd` inside a subcircuit. The bare
    # names stay shared there, even over a port of the same name.
    netlist = """\
.model nm nmos level=1
.global bias
.subckt cell d bias
M1 d bias.x 0 0 nm
M2 d bias gnd 0 nm
Rx bias.x 0 1k
Ix 0 bias.x 4m
.ends
Vd d 0 0.5
Vg bias.gnd 0 3
Vl local.bias 0 2.5
Vb bias 0 0.2
Va a 0 1
M1 d bias.gnd 0 0 nm
M2 d local.bias 0 0 nm
Xa d a cell
"""
    path = _write(tmp_path, netlist, {"checks": _checks({"nm": _all(1)})})
    report = sim.run_sim(str(path), backend="local")
    corner = report["corners"][0]
    devices = _devices(corner)
    gates = {name: d["nodes"]["gate"] for name, d in devices.items()}
    assert gates == {
        "M1": "bias.gnd",
        "M2": "local.bias",
        "Xa.M1": "xa.bias.x",
        "Xa.M2": "bias",
    }
    assert devices["Xa.M2"]["nodes"]["source"] == "0"
    vgs = {name: d["pairs"]["vgs"]["peak_v"] for name, d in devices.items()}
    assert vgs == pytest.approx({"M1": 3, "M2": 2.5, "Xa.M1": 4, "Xa.M2": 0.2})
    assert corner["terminal_voltage"]["unresolved"] == []
    assert report["status"] == "fail"


def test_an_inactive_conditional_card_is_not_graded(tmp_path):
    netlist = """\
.model nm nmos level=1
.model high nmos level=1
Vd d 0 0.5
Va actual 0 0.3
Vi idle 0 4
.if (1)
M1 d actual 0 0 nm
.else
M1 d idle 0 0 high
.endif
"""
    limits = {"nm": _all(1), "high": _all(2)}
    path = _write(tmp_path, netlist, {"checks": _checks(limits)})
    report = sim.run_sim(str(path), backend="local")
    corner = report["corners"][0]
    assert report["status"] == "pass", corner["diagnostics"]
    (device,) = corner["terminal_voltage"]["devices"]
    assert (device["model"], device["nodes"]["gate"]) == ("nm", "actual")
    assert corner["terminal_voltage"]["unresolved"] == []


def test_an_ambiguous_conditional_wrapper_is_incomplete_not_failed(tmp_path):
    # A wrapper's inner nodes cannot say which of its two calls was simulated.
    (tmp_path / "cell.inc").write_text(_WRAPPER)
    netlist = """\
.include cell.inc
Vd d 0 0.5
Vi idle 0 4
.if (1)
X1 d d 0 0 sky130_fd_pr__nfet_01v8
.else
X1 d idle 0 0 sky130_fd_pr__nfet_01v8
.endif
"""
    limits = {"sky130_fd_pr__nfet_01v8": _all(1)}
    path = _write(tmp_path, netlist, {"checks": _checks(limits)})
    report = sim.run_sim(str(path), backend="local")
    block = report["corners"][0]["terminal_voltage"]
    assert report["status"] == "inconclusive"
    assert block["devices"] == []
    assert block["reasons"] == ["unresolved_devices"]
    assert [u["reason"] for u in block["unresolved"]] == ["ambiguous_instance"]


def test_a_violation_of_a_partly_rated_model_is_not_nothing_checked(tmp_path):
    netlist = ".model nm nmos level=1\nVd d 0 3\nM1 d 0 0 0 nm\n"
    path = _write(tmp_path, netlist, {"checks": _checks({"nm": {"vds": 1}})})
    report = sim.run_sim(str(path), backend="local")
    coverage = report["coverage"]
    assert report["status"] == "fail"
    assert coverage["nothing_checked"] is False
    assert [row.rsplit("/", 1)[-1] for row in coverage["checked"]] == ["rated_pairs"]
    assert [row["reason"] for row in coverage["skipped"]] == [tv.INCOMPLETE_CODE]
    exit_status = {"state": "failed", "exit_code": 3}
    message = exit_reason_env(exit_status, report)["exit_reason"]["message"]
    assert "terminal-voltage rating exceeded on 1 corner(s)" in message
    assert "nothing was checked" not in message

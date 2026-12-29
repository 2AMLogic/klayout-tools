"""Real-``ngspice`` tests for ``checks.terminal_voltage`` (issue #12146).

They skip when ngspice is not installed; validation, file reading and status
rules are covered without it in ``test_sim_terminal_voltage.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim
from klayout_tools import sim_terminal_voltage as tv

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
    for i in range(30):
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
    assert len(devices) == 30
    assert devices["M29"]["pairs"]["vgd"]["peak_v"] == pytest.approx(2.29)
    assert "par_call_cap" not in json.dumps(report)


def test_unrated_and_undiscovered_devices_cannot_pass(tmp_path):
    # `.lib` content is outside what netlist discovery reads.
    (tmp_path / "hidden.lib").write_text(
        ".lib tt\n.subckt cell d g\nM1 d g 0 0 nm\n.model nm nmos level=1\n"
        ".ends\n.endl\n"
    )
    netlist = (
        ".lib hidden.lib tt\n.model nm nmos level=1\n"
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

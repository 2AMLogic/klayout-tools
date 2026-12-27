"""Single-corner, local ngspice measurements with ``options.save_vectors``."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import sim

pytestmark = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="ngspice is not installed"
)

_BODY = (
    "Vdd vdd 0 DC 1.8\n"
    "Vclk clk 0 PULSE(0 1.8 0 1n 1n 99n 200n)\n"
    "R1 vdd p 10k\n"
    "C1 p 0 2p\n"
    "R2 p out 10k\n"
    "C2 out 0 2p\n"
)

_REQUEST = {
    "netlist": "body.spice",
    "backend": "local",
    "analysis": {"kind": "tran", "args": "1n 1u"},
    "measurements": [
        {
            "name": "p_avg",
            "unit": "W",
            "cycle_mean": {
                "signal": "v(p)",
                "align": "v(clk)-0.5*v(vdd)",
                "level": 0.0,
                "edge": "rise",
                "from": 0,
                "cycles": 4,
            },
        },
        {
            "name": "e_vdd",
            "unit": "J",
            "energy": {"source": "vdd", "voltage": "v(vdd)"},
        },
    ],
}


def _run(tmp_path: Path, name: str, options: dict) -> dict:
    (tmp_path / "body.spice").write_text(_BODY)
    request = tmp_path / f"{name}.json"
    request.write_text(json.dumps({**_REQUEST, "options": options}))
    report = sim.run_sim(
        str(request), artifacts_dir=str(tmp_path / name), backend="local"
    )
    assert isinstance(report, dict)
    return report["corners"][0]


def test_reproduce_request_matches_run_without_save_vectors(tmp_path):
    plain = _run(tmp_path, "plain", {})
    limited = _run(tmp_path, "limited", {"save_vectors": ["v(out)"]})

    assert [m["status"] for m in plain["measurements"]] == ["pass", "pass"]
    assert [m["status"] for m in limited["measurements"]] == ["pass", "pass"]
    for a, b in zip(plain["measurements"], limited["measurements"], strict=True):
        assert a["value"] == b["value"]


def test_stress_under_save_vectors_needs_only_the_named_nodes(tmp_path):
    request = {
        **_REQUEST,
        "measurements": [{"name": "s", "stress": {"a": "p", "b": "out"}}],
        "options": {"save_vectors": ["v(out)"]},
    }
    (tmp_path / "body.spice").write_text(_BODY)
    path = tmp_path / "stress.json"
    path.write_text(json.dumps(request))
    corner = sim.run_sim(
        str(path), artifacts_dir=str(tmp_path / "stress"), backend="local"
    )["corners"][0]
    assert [m["status"] for m in corner["measurements"]] == ["pass"]


def test_dc_find_saved_subcircuit_resistor_current(tmp_path):
    (tmp_path / "body.spice").write_text(
        """Vdrive in 0 0
Xload in 0 load
.subckt load p n
Rleg p n 1k
.ends load
"""
    )
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "dc", "args": "Vdrive 0 1 0.1"},
        "options": {"save_vectors": ["@r.xload.rleg[i]"]},
        "measurements": [
            {
                "name": "ileg",
                "unit": "A",
                "spice": ".meas dc ileg FIND @r.xload.rleg[i] AT=0.6",
            }
        ],
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    report = sim.run_sim(str(path), artifacts_dir=str(tmp_path / "dc"), backend="local")
    (measurement,) = report["corners"][0]["measurements"]
    assert measurement["status"] == "pass"
    assert measurement["unit"] == "A"
    assert measurement["value"] == pytest.approx(0.0006)


# --------------------------------------------------------------------------- #
# Unresolved explicit save selectors (issue #11331)
# --------------------------------------------------------------------------- #

#: The issue's PDK-free probe: a subcircuit `X1` wrapping a voltage source
#: and a MOSFET, driven by 1 V through the source into the transistor.
_PROBE = """Vdrive a 0 {vdrive}
X1 a 0 load
.subckt load p n
Vsense p d 0
M1 d p n n nmosmod W=10u L=1u
.ends load
.model nmosmod NMOS (LEVEL=1 VTO=0.4 KP=100u)
"""

_UNRESOLVED = "save_vector_unresolved"


def _run_probe(
    tmp_path: Path, save_vectors: list[str], vdrive: str = "1", **options
) -> dict:
    (tmp_path / "probe.spice").write_text(_PROBE.format(vdrive=vdrive))
    request = {
        "netlist": "probe.spice",
        "backend": "local",
        "analysis": {"kind": "tran", "args": "1n 10n"},
        "options": {
            "waveforms": True,
            "keep_artifacts": True,
            "save_vectors": save_vectors,
            **options,
        },
    }
    path = tmp_path / "probe.json"
    path.write_text(json.dumps(request))
    report = sim.run_sim(
        str(path), artifacts_dir=str(tmp_path / "probe"), backend="local"
    )
    return report["corners"][0]


def _column(corner: dict, name: str) -> list[float]:
    waveform = json.loads(Path(corner["artifacts"]["waveform"]).read_text())
    index = [v["name"] for v in waveform["variables"]].index(name)
    return [point[index] for point in waveform["points"]]


def _unresolved(corner: dict) -> list[str]:
    return [d["message"] for d in corner["diagnostics"] if d["code"] == _UNRESOLVED]


def test_transient_diagnoses_absent_and_placeholder_save_vectors(tmp_path):
    """The issue's request. ngspice drops `i(x1.vsense)` (no `v.` prefix)
    from the saved set without a log line and keeps `@x1.m1[id]` (no `m.`
    prefix) only as a zero-filled `dims=0` column; the native spellings
    carry the same ~180 uA drain current."""
    corner = _run_probe(
        tmp_path,
        ["v(a)", "@x1.m1[id]", "i(x1.vsense)", "@m.x1.m1[id]", "i(v.x1.vsense)"],
    )
    assert corner["status"] == "pass"
    assert corner["engine_exit_code"] == 0
    messages = _unresolved(corner)
    assert len(messages) == 2
    assert messages[0].startswith("options.save_vectors names i(x1.vsense),")
    assert "absent from waveform.raw" in messages[0]
    assert messages[1].startswith("options.save_vectors names @x1.m1[id],")
    assert "dims=0" in messages[1]
    for message in messages:
        assert "@m.x1.m1[id]" not in message
        assert "i(v.x1.vsense)" not in message
        assert "v(a)" not in message
    for column in ("i(@m.x1.m1[id])", "i(v.x1.vsense)"):
        assert max(_column(corner, column)) == pytest.approx(180e-6, rel=1e-3)
    assert _column(corner, "v(a)")[-1] == pytest.approx(1.0)


_ISSUE_SAVE = ["v(a)", "@x1.m1[id]", "i(x1.vsense)", "@m.x1.m1[id]", "i(v.x1.vsense)"]


def _labels(corner: dict) -> set[str]:
    waveform = json.loads(Path(corner["artifacts"]["waveform"]).read_text())
    return {v["name"] for v in waveform["variables"]}


@pytest.mark.parametrize("keyword", ["all", "alli"])
def test_class_export_that_ships_the_placeholder_is_diagnosed(tmp_path, keyword):
    corner = _run_probe(tmp_path, _ISSUE_SAVE, waveform_vectors=[keyword])
    assert "i(@x1.m1[id])" in _labels(corner)
    absent, empty = _unresolved(corner)
    assert absent.startswith("options.save_vectors names i(x1.vsense),")
    assert empty.startswith("options.save_vectors names @x1.m1[id],")


def test_named_subset_export_is_not_diagnosed(tmp_path):
    corner = _run_probe(tmp_path, _ISSUE_SAVE, waveform_vectors=["v(a)"])
    assert _labels(corner) == {"time", "v(a)"}
    assert _unresolved(corner) == []


def test_save_all_keyword_is_not_diagnosed(tmp_path):
    corner = _run_probe(tmp_path, ["all"])
    assert {"v(a)", "i(vdrive)", "i(v.x1.vsense)"} <= _labels(corner)
    assert _unresolved(corner) == []


def test_native_operands_are_captured_and_not_diagnosed(tmp_path):
    """Operands `save` accepts under another spelling than the column label."""
    corner = _run_probe(tmp_path, ["a", "vdrive#branch", "v(@m.x1.m1[gm])"])
    assert _unresolved(corner) == []
    assert _column(corner, "v(a)")[-1] == pytest.approx(1.0)
    assert _column(corner, "i(vdrive)")[-1] == pytest.approx(-180e-6, rel=1e-3)
    assert _column(corner, "@m.x1.m1[gm]")[-1] == pytest.approx(600e-6, rel=1e-3)


@pytest.mark.parametrize("selector", ["vdb(a)", "vp(a)"])
def test_derivative_operand_saves_the_node_itself(tmp_path, selector):
    corner = _run_probe(tmp_path, [selector])
    assert _unresolved(corner) == []
    assert _column(corner, "v(a)")[-1] == pytest.approx(1.0)


def test_current_wrapper_on_a_device_parameter_is_dropped(tmp_path):
    corner = _run_probe(tmp_path, ["v(a)", "i(@m.x1.m1[id])"])
    assert _labels(corner) == {"time", "v(a)"}
    (message,) = _unresolved(corner)
    assert message.startswith("options.save_vectors names i(@m.x1.m1[id]),")


def test_inductor_branch_current_is_saved_by_name(tmp_path):
    (tmp_path / "rl.spice").write_text("Vdrive a 0 1\nL1 a q 1n\nR1 q 0 1k\n")
    request = {
        "netlist": "rl.spice",
        "analysis": {"kind": "tran", "args": "1n 10n"},
        "options": {
            "waveforms": True,
            "keep_artifacts": True,
            "save_vectors": ["i(l1)"],
        },
    }
    path = tmp_path / "rl.json"
    path.write_text(json.dumps(request))
    corner = sim.run_sim(
        str(path), artifacts_dir=str(tmp_path / "rl"), backend="local"
    )["corners"][0]
    assert _unresolved(corner) == []
    assert _column(corner, "i(l1)")[-1] == pytest.approx(1e-3, rel=1e-3)


def test_transient_genuine_zero_current_is_not_flagged(tmp_path):
    """With no drive the same two currents are honestly zero, listed without
    `dims=0`, and must not read as empty vectors."""
    corner = _run_probe(
        tmp_path, ["v(a)", "@m.x1.m1[id]", "i(v.x1.vsense)"], vdrive="0"
    )
    assert corner["status"] == "pass"
    assert _unresolved(corner) == []
    assert set(_column(corner, "i(@m.x1.m1[id])")) == {0.0}
    assert set(_column(corner, "i(v.x1.vsense)")) == {0.0}


def test_transient_refused_write_names_the_device_parameter(tmp_path):
    """A misspelt device parameter nothing else resolved beside makes
    ngspice refuse the whole-plot write; the corner passes with no waveform
    and the log's own operand named."""
    corner = _run_probe(tmp_path, ["v(a)", "@m.m1[id]", "i(v.x1.vsense)"])
    assert corner["status"] == "pass"
    assert corner["artifacts"]["raw"] is None
    assert corner["artifacts"]["waveform"] is None
    (message,) = _unresolved(corner)
    assert message.startswith("options.save_vectors names @m.m1[id],")
    assert "wrote no waveform.raw" in message


def test_transient_top_level_devices_take_their_bare_name(tmp_path):
    """The naming the diagnostic's hint gives: inside a subcircuit a device
    is `@<type>.<instance>.<device>[param]`, at the top level `@<device>`."""
    (tmp_path / "top.spice").write_text(
        "Vdrive a 0 1\nR1 a 0 1k\nC1 a 0 1p\n"
        "M1 a a 0 0 nmosmod W=10u L=1u\n"
        ".model nmosmod NMOS (LEVEL=1 VTO=0.4 KP=100u)\n"
    )
    request = {
        "netlist": "top.spice",
        "backend": "local",
        "analysis": {"kind": "tran", "args": "1n 10n"},
        "options": {
            "waveforms": True,
            "save_vectors": ["v(a)", "@r1[i]", "@m.r1[i]"],
        },
    }
    path = tmp_path / "top.json"
    path.write_text(json.dumps(request))
    corner = sim.run_sim(
        str(path), artifacts_dir=str(tmp_path / "top"), backend="local"
    )["corners"][0]
    assert corner["status"] == "pass"
    (message,) = _unresolved(corner)
    assert message.startswith("options.save_vectors names @m.r1[i],")

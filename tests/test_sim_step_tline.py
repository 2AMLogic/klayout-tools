"""`analysis_steps[]` repeating `tran` over a lossless `T` line (issue #12201).

ngspice-47 can segfault on a second transient of one parsed circuit that holds
a lossless line, so `klt sim` refuses that combination before any engine launch
or off-host submission. The unaffected shapes -- one transient, independent
transients via `reset`, carried-forward `alter`s without a line -- also run on
the real engine here. PDK-free throughout.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_step_tline
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_plan import preflight_batch_request
from test_sim_batch import _launches, _unlaunch
from test_sim_batch_attach_recovery_gate import _never_launched
from test_sim_batch_attach_runner_gate import JOB_ID, _corner_world
from test_sim_batch_resume_attach_map import _fleet

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_LINE = "V1 in 0 1\nR1 in a 50\nT1 a 0 b 0 Z0=50 TD=15n\nR2 b 0 50\n"
_RESISTOR = "V1 in 0 1\nR1 in a 50\nRlink a b 1\nR2 b 0 50\n"
#: The same line one level down: a subcircuit in an included file.
_INCLUDED = '.include "line.inc"\nV1 in 0 1\nR1 in a 50\nX1 a b line\nR2 b 0 50\n'
_LINE_SUBCKT = ".subckt line p q\nt1 p 0 q 0 Z0=50 TD=15n\n.ends\n"
_CONTINUED = _LINE.replace(" Z0=", " " + r"\\" + "\n Z0=")


def _step(name: str, kind: str = "tran", **extra) -> dict:
    return {
        "name": name,
        "analysis": {"kind": kind, "args": "1p 20n" if kind == "tran" else ""},
        "measurements": [{"name": "vb", "expr": "v(b)[length(v(b))-1]"}],
        **extra,
    }


def _request(tmp_path: Path, netlist: str, steps: list[dict]) -> str:
    """A one-corner step request, with enough `batch` config to reach a submit."""
    (tmp_path / "body.spice").write_text(netlist)
    (tmp_path / "line.inc").write_text(_LINE_SUBCKT)
    script = tmp_path / "prov.sh"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    request = {
        "netlist": "body.spice",
        "analysis_steps": steps,
        "batch": {
            "bucket": "fake-batch-jobs-000000000000",
            "region": "us-east-1",
            "provision_script_path": str(script),
        },
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


@pytest.fixture
def no_dispatch(monkeypatch):
    """Fail on any engine spawn; return the (empty) list of batch calls made."""

    def explode(*args, **kwargs):
        raise AssertionError("no engine may be launched")

    monkeypatch.setattr(sim.subprocess, "run", explode)
    monkeypatch.setattr(sim.subprocess, "Popen", explode)
    for name in (sb.MAX_JOB_SECONDS_ENV, sb.PROVISION_SCRIPT_ENV, sb.BUCKET_ENV):
        monkeypatch.delenv(name, raising=False)
    calls: list[str] = []
    for name in ("submit_job", "launch_job", "poll_status", "collect_outputs"):
        monkeypatch.setattr(sb, name, lambda *a, _n=name, **k: calls.append(_n))
    return calls


@pytest.mark.parametrize(
    "netlist,card",
    [
        pytest.param(_LINE, "body.spice: lossless T line 'T1'", id="direct"),
        pytest.param(
            "T1 a 0 b 0 Z0=50 TD=15n\n",
            "body.spice: lossless T line 'T1'",
            id="first-card",
        ),
        pytest.param(_CONTINUED, "body.spice: lossless T line 'T1'", id="backslashes"),
        pytest.param(_INCLUDED, "line.inc: lossless T line 't1'", id="included"),
    ],
)
@pytest.mark.parametrize(
    "invoke",
    [
        pytest.param(lambda path: sim.run_sim(path, backend="local"), id="local"),
        pytest.param(lambda path: sim.run_sim(path, dry_run=True), id="dry-run"),
        pytest.param(lambda path: sim.run_sim(path, backend="batch"), id="batch"),
        pytest.param(
            lambda path: sim.run_sim(path, backend="batch", submit_only=True),
            id="submit-only",
        ),
        pytest.param(preflight_batch_request, id="batch-set-preflight"),
    ],
)
def test_repeated_tran_over_a_line_is_refused_before_dispatch(
    tmp_path, no_dispatch, invoke, netlist, card
):
    path = _request(tmp_path, netlist, [_step("s1"), _step("s2")])
    with pytest.raises(SimError) as raised:
        invoke(path)
    assert raised.value.code == "tline_repeated_tran"
    message = str(raised.value)
    assert "step 's2' runs 'tran' after step 's1'" in message
    assert card in message
    assert '"reset": true' in message
    assert no_dispatch == []


def test_repeated_tran_finds_a_line_after_the_include_budget(tmp_path, no_dispatch):
    includes = []
    for index in range(255):
        name = f"empty{index}.inc"
        (tmp_path / name).write_text("* comment\n")
        includes.append(f".include {name}\n")
    path = _request(tmp_path, "".join(includes) + _INCLUDED, [_step("s1"), _step("s2")])
    with pytest.raises(SimError, match="line.inc: lossless T line 't1'") as raised:
        sim.run_sim(path, dry_run=True)
    assert raised.value.code == "tline_repeated_tran"
    assert no_dispatch == []


def test_repeated_tran_finds_the_first_card_after_a_bom(tmp_path, no_dispatch):
    path = _request(
        tmp_path,
        '.include "line.inc"\n' + _LINE.replace("T1 a 0 b 0 Z0=50 TD=15n\n", ""),
        [_step("s1"), _step("s2")],
    )
    (tmp_path / "line.inc").write_text(
        "t1 a 0 b 0 Z0=50 TD=15n\n", encoding="utf-8-sig"
    )
    with pytest.raises(SimError, match="line.inc: lossless T line 't1'") as raised:
        sim.run_sim(path, dry_run=True)
    assert raised.value.code == "tline_repeated_tran"
    assert no_dispatch == []


def test_attach_collects_a_completed_job_from_an_older_client(tmp_path, monkeypatch):
    transport, path = _corner_world(
        tmp_path, monkeypatch, analysis=None, analysis_steps=[_step("s1"), _step("s2")]
    )
    (tmp_path / "body.spice").write_text(_LINE)
    report = sim.run_sim(str(path), attach_job_id=JOB_ID)
    assert [c["status"] for c in report["corners"]] == ["pass"]
    assert _launches(transport) == []


def test_attach_checks_only_a_shard_that_needs_a_launch(tmp_path, monkeypatch):
    world = _fleet(
        tmp_path, monkeypatch, analysis=None, analysis_steps=[_step("s1"), _step("s2")]
    )
    (tmp_path / "body.spice").write_text(_LINE.replace("V1", "Vdd"))
    with monkeypatch.context() as old_client:
        old_client.setattr(sim_step_tline, "validate_netlist", lambda *args: None)
        world.run(submit_only=True)
    job = _unlaunch(world.map_path, -1, "submitted")
    launches = _launches(world.runner)
    _never_launched(world, job)
    with pytest.raises(SimError, match="lossless T line 'T1'") as raised:
        world.run(attach_job_id=str(world.map_path))
    assert raised.value.code == "tline_repeated_tran"
    assert _launches(world.runner) == launches
    assert world.read_map()["shards"][-1]["state"] == "submitted"
    report = world.run(attach_job_id=str(world.map_path))
    assert all(c["status"] == "pass" for c in report["corners"])
    assert _launches(world.runner) == launches


def test_cli_emits_the_coded_error_envelope(tmp_path, capsys, no_dispatch):
    path = _request(tmp_path, _LINE, [_step("s1"), _step("s2")])
    assert main(["sim", path, "--dry-run", "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == sim_step_tline.TLINE_REPEATED_TRAN_CODE
    assert no_dispatch == []


@pytest.mark.parametrize(
    "netlist,steps",
    [
        pytest.param(_LINE, [_step("s1")], id="one-tran"),
        pytest.param(_LINE, [_step("s1"), _step("s2", reset=True)], id="reset"),
        pytest.param(
            _LINE,
            [_step("s1"), _step("dc", "op", reset=True), _step("s2")],
            id="reset-on-a-step-between",
        ),
        pytest.param(_LINE, [_step("dc", "op"), _step("s1")], id="op-then-tran"),
        pytest.param(_LINE, [_step("a", "op"), _step("b", "op")], id="no-tran"),
        pytest.param(_RESISTOR, [_step("s1"), _step("s2")], id="no-line"),
    ],
)
def test_unaffected_sequences_validate(tmp_path, no_dispatch, netlist, steps):
    path = _request(tmp_path, netlist, steps)
    assert sim.run_sim(path, dry_run=True)["status"] == "valid"


@pytest.mark.parametrize(
    "kinds,resets,expected",
    [
        (["tran", "tran", "tran"], [], [("s0", "s1"), ("s1", "s2")]),
        (["tran", "op", "tran"], [], [("s0", "s2")]),
        (["tran", "tran", "tran"], [1], [("s1", "s2")]),
        (["tran", "tran"], [0], [("s0", "s1")]),
        (["tran", "op", "tran"], [1], []),
    ],
)
def test_repeated_tran_steps(kinds, resets, expected):
    steps = [{"name": f"s{i}", "kind": kind} for i, kind in enumerate(kinds)]
    for index in resets:
        steps[index]["reset"] = True
    assert sim_step_tline.repeated_tran_steps(steps) == expected


@pytest.mark.parametrize(
    "card",
    [
        "T1 a 0 b 0 Z0=50 TD=15n",
        "tline a 0 b 0 ZO = 50 TD = 15n",
        "T1 a 0 b 0 z0 50 td 15n",
        "T1 a,0,b,0 Z0=50,TD=15n",
        "T1 a 0 b 0\n+ Z0={zc} F=100meg NL=1.5",
        "  T1 a 0 b 0 Z0=50 TD=15n ; comment",
    ],
)
def test_line_card_spellings_are_found(card):
    found = sim_step_tline.lossless_lines([("n.sp", card)])
    assert found == [("n.sp", card.split()[0])]


@pytest.mark.parametrize(
    "text",
    [
        "* T1 a 0 b 0 Z0=50 TD=15n",
        ".control\ntran 1p 2n z0=1\n.endc",
        "test bench for the output stage",
        "Transmission line demo, Zo = 50 ohm",
        "Tricky title line with z0=50\nR1 1 0 1k",
        "T1 z0 0 b 0 TD=15n",
        "R1 a b 50 ; T1 z0=50",
        "O1 a 0 b 0 lossy_line",
        ".model z0 ltra r=1",
    ],
)
def test_non_line_cards_are_ignored(text):
    assert sim_step_tline.lossless_lines([("n.sp", text)]) == []


def test_line_in_the_param_file_is_found(tmp_path):
    (tmp_path / "body.spice").write_text("V1 a 0 1\n")
    (tmp_path / "params.inc").write_text("T9 a 0 b 0 Z0=50 TD=1n\n")
    analysis = {
        "kind": "steps",
        "steps": [{"name": "a", "kind": "tran"}, {"name": "b", "kind": "tran"}],
    }
    with pytest.raises(SimError, match="lossless T line 'T9'"):
        sim_step_tline.validate_netlist(
            analysis,
            str(tmp_path / "body.spice"),
            param_file=str(tmp_path / "params.inc"),
        )


def test_long_lists_are_counted():
    repeats = [("s0", f"s{i}") for i in range(1, 13)]
    lines = [("n.sp", f"T{i}") for i in range(14)]
    message = sim_step_tline._message(repeats, lines)
    assert "... and 2 more" in message
    assert "... and 4 more" in message


# --------------------------------------------------------------------------- #
# Real engine
# --------------------------------------------------------------------------- #


def _run(tmp_path: Path, netlist: str, steps: list[dict]) -> list[float]:
    path = _request(tmp_path, netlist, steps)
    corner = sim.run_sim(path, backend="local")["corners"][0]
    assert [s["status"] for s in corner["steps"]] == ["ok"] * len(steps), corner[
        "diagnostics"
    ]
    return [m["value"] for m in corner["measurements"]]


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "netlist", [pytest.param(_LINE, id="direct"), pytest.param(_INCLUDED, id="sub")]
)
def test_real_ngspice_one_tran_over_a_line(tmp_path, netlist):
    assert _run(tmp_path, netlist, [_step("s1")]) == [pytest.approx(0.5)]


@_SKIP_NO_NGSPICE
def test_real_ngspice_resistor_control_carries_the_alter(tmp_path):
    values = _run(tmp_path, _RESISTOR, [_step("s1", alter={"V1": 2}), _step("s2")])
    assert values == [pytest.approx(100 / 101)] * 2


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "second,expected",
    [
        pytest.param({}, 0.5, id="netlist-value"),
        pytest.param({"alter": {"V1": 2}}, 1.0, id="alter-restated"),
    ],
)
def test_real_ngspice_reset_runs_independent_transients(tmp_path, second, expected):
    values = _run(
        tmp_path,
        _LINE,
        [_step("s1", alter={"V1": 2}), _step("s2", reset=True, **second)],
    )
    assert values == [pytest.approx(1.0), pytest.approx(expected)]

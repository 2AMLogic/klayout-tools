"""Job-verdict tests for `scripts/sky130_sram_spef_live_bench.py` (issue #9372).

The driver exits 0 only when the live run showed what the issue asks for, so
every way a step can fail must reach its exit code. These tests drive
`main()` with the steps that need a `klt`, a PDK or the fleet substituted by
recorded legs, and the verdict and job functions directly, one failing step
at a time -- a leg that times out or never routes, a control that did not
reuse the route, a SPEF or a parasitics report that moved, a wheel that
differs in more than the fixed module, a fleet submit without a commit. The
pure checks they build on are in `tests/test_sky130_sram_spef_live_bench.py`.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def _load(name: str):
    if name in sys.modules:  # the driver already imported this sibling
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


live = _load("_sky130_sram_spef_checks")
verdict = _load("_sky130_sram_spef_verdict")
venv, job = _load("_klt_wheel_venv"), _load("_sky130_sram_spef_job")
driver = _load("sky130_sram_spef_live_bench")

_STAGES = ["floorplan", "place", "cts", "route"]
_DNETS = {"clk": "a" * 64, "net_y": "b" * 64, "*PORTS": "c" * 64}


def _leg(
    name: str,
    *,
    parasitics_compute_s: float,
    outcome: str = "completed",
    resumed: list[str] | None = None,
    dnets: dict[str, str] | None = None,
    **files: str,
) -> dict:
    """A leg as the driver records it: the control leg is the resumed one."""
    hashes = {
        "top.def": "d" * 64,
        "top.gds": "g" * 64,
        "top_route.spef": "f" * 64,
        "spef_body": "s" * 64,
        "parasitics": "p" * 64,
        **files,
    }
    return {
        "outcome": outcome,
        "exit_code": 0 if outcome == "completed" else 1,
        "timeout": outcome == "timeout",
        "wall_s": 1.0,
        "resume_requested": name == "control",
        "klt": {"version": "0.10.10.dev1+g00000000000"},
        "extraction": {
            "timing": {
                "stages": {
                    "l2n_extract_netlist": 28.0,
                    "parasitics_compute": parasitics_compute_s,
                },
                "total_seconds": 28.0 + parasitics_compute_s,
                "unattributed_seconds": 0.0,
            },
            "wall_s": 28.0 + parasitics_compute_s,
            "report": {"device_count": 0, "net_count": 655, "abstracted_cells": []},
            "call": {"progress": True, "parasitics": True, "def_net_names": True},
        },
        "response": {
            "status": "ok",
            "stage_reached": "route",
            "resume": {"resumed_stages": resumed} if resumed is not None else None,
            "spef_sta": {"annotation_complete": True},
        },
        "warning_count": 3,
        "error": None,
        "stderr_tail": "",
        "files": hashes,
        "spef": {"dnet_count": 262, "conn_count": 361, "total_cap_fF": 12.5},
        "_dnets": dnets if dnets is not None else _DNETS,
    }


def _pair(**overrides):
    after = _leg("after", parasitics_compute_s=300.0, **overrides)
    control = _leg("control", parasitics_compute_s=1600.0, resumed=_STAGES, **overrides)
    return after, control


# -- compare_legs --------------------------------------------------------------


def test_two_completed_legs_on_one_design_compare_as_the_fix():
    comparison = verdict.compare_legs(*_pair())

    assert comparison["passed"] is True
    assert comparison["parasitics_compute_s"] == {"after": 300.0, "control": 1600.0}
    assert comparison["speedup"] == 5.33
    assert comparison["after_over_control"] == 0.1875
    assert comparison["after_over_baseline"] == round(300.0 / 1690.4, 4)
    assert all(comparison["checks"].values())
    assert comparison["control_resumed_stages"] == _STAGES


def _no_timing(leg):
    del leg["extraction"]["timing"]


def _no_gds(leg):
    del leg["files"]["top.gds"]


@pytest.mark.parametrize(
    ("leg_name", "breaks", "check"),
    [
        ("after", lambda leg: leg.update(outcome="timeout"), "both_legs_completed"),
        ("after", lambda leg: leg.update(outcome="failed"), "both_legs_completed"),
        ("after", _no_timing, "parasitics_compute_captured"),
        (
            "control",
            lambda leg: leg["response"]["resume"].update(resumed_stages=[]),
            "control_reused_the_route",
        ),
        (
            "control",
            lambda leg: leg["response"].pop("resume"),
            "control_reused_the_route",
        ),
        (
            "control",
            lambda leg: leg["files"].update(**{"top.gds": "other"}),
            "same_merged_gds",
        ),
        ("after", _no_gds, "same_merged_gds"),
        (
            "control",
            lambda leg: leg["files"].update(spef_body="other"),
            "same_spef_body",
        ),
        (
            "control",
            lambda leg: leg["files"].update(parasitics="other"),
            "same_parasitics_report",
        ),
    ],
    ids=[
        "timeout",
        "failed",
        "no_timing",
        "nothing_resumed",
        "not_a_resume",
        "another_gds",
        "no_gds",
        "another_spef",
        "another_report",
    ],
)
def test_compare_legs_fails_the_check_that_broke(leg_name, breaks, check):
    after, control = _pair()
    breaks({"after": after, "control": control}[leg_name])

    comparison = verdict.compare_legs(after, control)

    assert comparison["checks"][check] is False
    assert comparison["passed"] is False


@pytest.mark.parametrize(
    ("after_s", "control_s", "passed"),
    [
        (600.0, 800.0, False),  # below half the baseline only
        (900.0, 2000.0, False),  # below half the control only
        (845.2, 1690.4, True),  # exactly half of both
        (800.001, 1600.0, False),  # control ratio rounds down to 0.5
        (845.201, 2000.0, False),  # baseline ratio rounds down to 0.5
    ],
)
def test_after_must_be_at_most_half_of_both_timings(after_s, control_s, passed):
    after = _leg("after", parasitics_compute_s=after_s)
    control = _leg("control", parasitics_compute_s=control_s, resumed=_STAGES)

    assert verdict.compare_legs(after, control)["passed"] is passed


def test_a_leg_without_a_control_is_no_comparison():
    comparison = verdict.compare_legs(_leg("after", parasitics_compute_s=300.0), {})

    assert comparison["passed"] is False
    assert comparison["speedup"] is None


# -- job_verdict ---------------------------------------------------------------


_DEFAULT = object()


def _record(after, control, *, wheel_diff=_DEFAULT, route_only=False):
    return {
        "legs": {"after": after, "control": control},
        "wheel_diff": [live.WINDOWED_MODULE] if wheel_diff is _DEFAULT else wheel_diff,
        "route_only": route_only,
    }


def test_the_job_passes_only_when_the_fixed_module_alone_differs():
    after, control = _pair()

    assert verdict.job_verdict(_record(after, control), failure=None)["exit_code"] == 0

    for wheel_diff in (
        [live.WINDOWED_MODULE, "extract_parasitics.py"],
        [],
        None,
    ):
        result = verdict.job_verdict(
            _record(after, control, wheel_diff=wheel_diff), failure=None
        )

        assert result["checks"]["only_the_fixed_module_differs"] is False
        assert result["exit_code"] == 1


@pytest.mark.parametrize("leg", ["after", "control"])
@pytest.mark.parametrize(
    "duration",
    [0, -5, float("inf"), float("-inf"), float("nan"), True, False, "300", 10**400],
)
def test_job_rejects_invalid_stage_duration(leg, duration):
    record = _record(*_pair())
    stages = record["legs"][leg]["extraction"]["timing"]["stages"]
    stages["parasitics_compute"] = duration

    result = verdict.job_verdict(record, failure=None)

    assert result["checks"]["parasitics_compute_captured"] is False
    assert result["parasitics_compute_s"][leg] is None
    assert result["speedup"] is None
    assert result["exit_code"] == 1


def test_a_raised_step_fails_the_job():
    result = verdict.job_verdict(_record(*_pair()), failure="RuntimeError: boom")

    assert all(result["checks"].values())
    assert result["exit_code"] == 1


def test_route_only_passes_when_the_shape_routed_and_merged():
    after = _leg("after", parasitics_compute_s=300.0)
    record = _record(after, {"outcome": "not_requested"}, route_only=True)

    assert verdict.job_verdict(record, failure=None) == {
        "mode": "route_only",
        "routed": True,
        "exit_code": 0,
    }

    def _no_stage_reached(leg):
        leg["response"]["stage_reached"] = "cts"

    _no_stage_reached(after)
    assert verdict.job_verdict(record, failure=None)["exit_code"] == 1


# -- main(): the exit code -----------------------------------------------------


def _run_job(
    tmp_path,
    monkeypatch,
    *,
    after=None,
    control=None,
    route_only=False,
    wheel_diff=None,
    rs_commit="c" * 40,
    overrides=None,
):
    """`main()` with the steps that need a klt, a PDK or the fleet replaced by
    recorded legs (``overrides`` replaces a step by name); returns its exit
    code and the record it wrote."""
    after = after or _leg("after", parasitics_compute_s=300.0)
    control = control or _leg("control", parasitics_compute_s=1600.0, resumed=_STAGES)
    legs = {"after": after, "control": control}

    def _wheel(directory):
        return {
            "path": str(tmp_path / f"{directory.name}.whl"),
            "sha256": "w" * 64,
            "build": {"git_commit": rs_commit},
            "klayout_pin": "0.30.14",
        }

    def _install(work, record):
        for label in ("after", "control"):
            record["wheels"][label]["version"] = {"git_commit": rs_commit}
        return {label: tmp_path / label / "bin" / "python" for label in legs}

    def _leg_step(python, name, request, work, *, timeout, resume):
        leg = copy.deepcopy(legs[name])
        if "_dnets" in leg:
            dnets = leg.pop("_dnets")
            (work / "legs" / name).mkdir(parents=True, exist_ok=True)
            (work / "legs" / name / "spef_dnets.json").write_text(json.dumps(dnets))
        return leg

    steps = {
        "_wheel": _wheel,
        "_install": _install,
        "image_identity": lambda: {"openroad_version": "26Q4-1310-g98c6045c72"},
        "wheel_diff": lambda *_: (
            [live.WINDOWED_MODULE] if wheel_diff is None else wheel_diff
        ),
        "_pdk": lambda *_: {
            name: tmp_path / f"sram.{name}" for name in ("lef", "gds", "lib")
        },
        "_leg": _leg_step,
    }
    for name, step in {**steps, **(overrides or {})}.items():
        monkeypatch.setattr(driver, name, step)
    monkeypatch.setattr(job, "SNAPSHOT_DIR", None)
    monkeypatch.setattr(job, "EVIDENCE", [])
    monkeypatch.setenv("RS_COMMIT", rs_commit)
    monkeypatch.setenv("RS_SRC_SHA256", "a" * 64)
    record_path = tmp_path / "out" / "record.json"
    argv = [
        *("--wheel-dir", str(tmp_path / "dist")),
        *("--work-dir", str(tmp_path / "work")),
        *("--record", str(record_path)),
        *("--job-budget-s", "100000"),
        *(["--route-only"] if route_only else []),
    ]
    exit_code = driver.main(argv)
    return exit_code, json.loads(record_path.read_text())


def test_main_exits_zero_when_the_live_run_shows_the_fix(tmp_path, monkeypatch):
    exit_code, record = _run_job(tmp_path, monkeypatch)

    assert exit_code == 0
    assert record["verdict"]["exit_code"] == 0
    assert record["verdict"]["speedup"] == 5.33
    assert record["comparison"]["differing_dnet_blocks"] == []
    assert record["legs"]["control"]["response"]["resume"]["resumed_stages"] == _STAGES
    assert record["legs"]["after"]["files"]["top.gds"] == "g" * 64
    # the request the legs ran, and the netlist, are recorded and shipped
    assert record["request"]["post_route_spef"] is True
    assert record["netlist"]["masters"][live.SRAM] == 1
    assert record["job"]["rs_commit"] == "c" * 40
    assert "evidence/inputs/top.v" in [entry["name"] for entry in record["evidence"]]
    assert record["evidence"]


def test_main_names_the_nets_whose_spef_block_moved(tmp_path, monkeypatch):
    control = _leg(
        "control",
        parasitics_compute_s=1600.0,
        resumed=_STAGES,
        spef_body="other",
        dnets={**_DNETS, "net_y": "z" * 64},
    )

    exit_code, record = _run_job(tmp_path, monkeypatch, control=control)

    assert exit_code == 1
    assert record["comparison"]["differing_dnet_blocks"] == ["net_y"]


def _timed_out(leg):
    leg.clear()
    leg.update(outcome="timeout", exit_code=None, timeout=True)


def _not_routed(leg):
    leg.clear()
    leg.update(outcome="failed", exit_code=1, response={"status": "error"})


@pytest.mark.parametrize(
    "breaks",
    [_timed_out, _not_routed],
    ids=["timeout", "not_routed"],
)
def test_main_fails_when_the_after_leg_did_not_route(tmp_path, monkeypatch, breaks):
    after = _leg("after", parasitics_compute_s=300.0)
    breaks(after)

    exit_code, record = _run_job(tmp_path, monkeypatch, after=after)

    assert exit_code == 1
    assert record["legs"]["control"] == {
        "outcome": "skipped",
        "reason": "the after leg did not route",
    }


def test_main_fails_a_control_that_timed_out(tmp_path, monkeypatch):
    control = _leg("control", parasitics_compute_s=1600.0, resumed=_STAGES)
    _timed_out(control)

    exit_code, record = _run_job(tmp_path, monkeypatch, control=control)

    assert exit_code == 1
    assert record["verdict"]["checks"]["both_legs_completed"] is False


def test_main_fails_a_control_that_differs_in_more_than_the_fix(tmp_path, monkeypatch):
    extra = [live.WINDOWED_MODULE, "extract_parasitics.py"]

    exit_code, record = _run_job(tmp_path, monkeypatch, wheel_diff=extra)

    assert exit_code == 1
    assert record["verdict"]["checks"]["only_the_fixed_module_differs"] is False


def test_main_fails_a_fleet_job_submitted_without_a_commit(tmp_path, monkeypatch):
    exit_code, record = _run_job(tmp_path, monkeypatch, rs_commit="")

    assert exit_code == 1
    assert "without --commit" in record["failure"]


def test_main_fails_a_wheel_built_from_another_commit(tmp_path, monkeypatch):
    def _install(work, record):
        for label in ("after", "control"):
            record["wheels"][label]["version"] = {"git_commit": "0" * 40}
        return {label: tmp_path / label / "python" for label in ("after", "control")}

    exit_code, record = _run_job(
        tmp_path, monkeypatch, overrides={"_install": _install}
    )

    assert exit_code == 1
    assert "not the submitted commit" in record["failure"]


def test_main_fails_when_a_step_raises(tmp_path, monkeypatch):
    def broken(*_):
        raise RuntimeError("the leg blew up")

    exit_code, record = _run_job(tmp_path, monkeypatch, overrides={"_pdk": broken})

    assert exit_code == 1
    assert "the leg blew up" in record["failure"]
    assert record["legs"] == {}


def test_main_in_route_only_mode_claims_no_speedup(tmp_path, monkeypatch):
    after = _leg("after", parasitics_compute_s=1600.0)
    del after["response"]["resume"]

    exit_code, record = _run_job(tmp_path, monkeypatch, after=after, route_only=True)

    assert exit_code == 0
    assert record["verdict"]["mode"] == "route_only"
    assert "speedup" not in record["verdict"]
    assert record["legs"]["control"] == {"outcome": "not_requested"}
    assert "post_route_spef" not in record["request"]


def test_the_after_leg_s_record_is_on_disk_before_the_control_leg_runs(
    tmp_path, monkeypatch
):
    """A control leg that dies must not take the after leg's record with it:
    the record is written between the two legs."""
    seen: dict = {}

    def _leg_step(python, name, request, work, *, timeout, resume):
        if name == "control":
            path = tmp_path / "out" / "record.json"
            seen["before_control"] = json.loads(path.read_text())
            raise RuntimeError("the control leg blew up")
        return _leg("after", parasitics_compute_s=300.0)

    exit_code, record = _run_job(tmp_path, monkeypatch, overrides={"_leg": _leg_step})

    assert exit_code == 1
    assert "the control leg blew up" in record["failure"]
    assert seen["before_control"]["legs"]["after"]["outcome"] == "completed"
    # The record written last keeps the after leg and names what stopped it.
    assert "control" not in record["legs"]
    assert record["legs"]["after"]["extraction"]["timing"]["stages"] == {
        "l2n_extract_netlist": 28.0,
        "parasitics_compute": 300.0,
    }

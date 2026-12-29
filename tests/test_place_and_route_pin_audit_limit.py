"""The pin connectivity audit ends within a stated wall-clock limit (#11743).

Its reading, extraction and probing run in a forked child that is killed at
``request.pin_audit_timeout_s``; the audit is then ``unchecked`` with a
reason and a warning, never a pass.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from klayout_tools import _bounded_call
from klayout_tools import place_and_route as flow
from klayout_tools import place_and_route_pin_connectivity as connectivity
from klayout_tools import place_and_route_resume as resume
from klayout_tools.cli import main
from klayout_tools.place_and_route_post_route import PostRouteStepError, narrated
from klayout_tools.place_and_route_rerun import (
    canonicalize_place_and_route_report_for_rerun_diff,
)
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_pin_connectivity import DEFC, _audit, _stream

_FILES = {"def_bytes", "gds_bytes"}

pytestmark = [
    pytest.mark.usefixtures("real_build_identity_git"),
    pytest.mark.skipif(not _bounded_call.CAN_LIMIT, reason="needs os.fork"),
]


def _inputs(tmp_path) -> tuple[str, str, str, str, str]:
    definition, gds, lef = (tmp_path / n for n in ("gcd.def", "gcd.gds", "c.lef"))
    definition.write_text(DEFC)
    _stream(gds, connect=False)
    lef.write_text("")
    return str(definition), str(gds), "gcd", "sky130", str(lef)


def _stall(pid_file: Path, how: str = "sleep"):
    def stalled(*args, **kwargs):
        pid_file.write_text(str(os.getpid()))
        if how == "native":
            # One C call that keeps the interpreter out of its eval loop for far
            # longer than the test allows, as a long KLayout call does: only
            # killing the process ends it.
            sum(range(10**11))
        time.sleep(600)

    return stalled


def _assert_gone(pid_file: Path) -> None:
    pid = int(pid_file.read_text())
    assert pid != os.getpid()
    with pytest.raises(ProcessLookupError):  # killed and reaped
        os.kill(pid, 0)


@pytest.mark.parametrize(
    "stalls, how, doing, counts",
    [
        (
            "def_net_instance_pins",
            "sleep",
            "reading and extracting the merged GDS",
            _FILES,
        ),
        (
            "_Stream",
            "native",
            "reading and extracting the merged GDS",
            {*_FILES, "routed_signal_net_count", "terminal_count"},
        ),
        (
            "_measure",
            "sleep",
            "probing net terminals",
            {*_FILES, "routed_signal_net_count", "terminal_count", "instance_count"},
        ),
    ],
    ids=["def-read", "extraction", "probing"],
)
def test_audit_over_its_limit_is_unchecked_with_a_reason(
    tmp_path, monkeypatch, stalls, how, doing, counts
):
    pid_file = tmp_path / "pid"
    monkeypatch.setattr(connectivity, stalls, _stall(pid_file, how))

    started = time.monotonic()
    check = connectivity.audit_pin_connectivity(*_inputs(tmp_path), time_limit_s=2)
    took = time.monotonic() - started

    assert 2 <= took < 30
    assert check["status"] == "unchecked"
    assert check["time_limit_exceeded"] is True
    assert f"2 s time limit while {doing}" in check["reason"]
    assert (check["checked_net_count"], check["open_nets"]) == (0, [])
    assert check["time_limit_s"] == 2.0
    assert 2 <= check["elapsed_s"] <= took
    assert set(check["workload"]) == counts
    assert check["workload"].get("routed_signal_net_count", 1) == 1
    assert check["workload"].get("terminal_count", 3) == 3
    _assert_gone(pid_file)


def test_completed_audit_reports_its_workload_and_time(tmp_path):
    check = _audit(tmp_path, DEFC, connect=False)

    assert check["status"] == "open"  # detection is unchanged by the child
    assert "time_limit_exceeded" not in check
    assert check["time_limit_s"] == connectivity.DEFAULT_TIME_LIMIT_S
    assert 0 <= check["elapsed_s"] < connectivity.DEFAULT_TIME_LIMIT_S
    assert check["workload"] == {
        "def_bytes": os.path.getsize(tmp_path / "gcd.def"),
        "gds_bytes": os.path.getsize(tmp_path / "gcd.gds"),
        "routed_signal_net_count": 1,
        "terminal_count": 3,
        "instance_count": 2,
    }


def test_without_fork_the_audit_runs_here_and_states_no_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(_bounded_call, "CAN_LIMIT", False)
    monkeypatch.setattr(connectivity, "CAN_LIMIT", False)

    check = _audit(tmp_path, DEFC, connect=True)

    assert check["status"] == "checked"
    assert check["time_limit_s"] is None
    assert check["workload"]["instance_count"] == 2


@pytest.mark.parametrize(
    "failure, message",
    [
        (lambda *a: {}["gone"], "KeyError: 'gone'"),
        (lambda *a: os._exit(9), "ended without a result"),
    ],
    ids=["defect", "died"],
)
def test_a_failed_worker_is_an_error_not_an_evidence_gap(
    tmp_path, monkeypatch, failure, message
):
    monkeypatch.setattr(connectivity, "_measure", failure)

    with pytest.raises(PostRouteStepError, match=message) as caught:
        connectivity.audit_pin_connectivity(*_inputs(tmp_path))

    assert caught.value.step == "pin_connectivity_audit"


def _route_env(tmp_path, monkeypatch, **request_keys) -> str:
    request = _setup_success_env(tmp_path, monkeypatch, **request_keys)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    stub = flow._merge_def_to_gds

    def merge(**kwargs):
        info = stub(**kwargs)
        Path(kwargs["def_path"]).write_text(DEFC)
        _stream(kwargs["out_path"], connect=True)
        return info

    # As the real merge is wrapped, so the run has a post-route log.
    monkeypatch.setattr(flow, "_merge_def_to_gds", narrated(merge))
    return request


def test_route_over_the_limit_reports_the_gap_and_warns(tmp_path, monkeypatch, capsys):
    request = _route_env(tmp_path, monkeypatch, pin_audit_timeout_s=1)
    monkeypatch.setattr(connectivity, "_Stream", _stall(tmp_path / "pid"))

    assert main(["place-and-route", request, "--format", "json"]) == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    completeness = report["congestion"]["completeness"]
    check = completeness["pin_connectivity"]
    assert (check["status"], check["time_limit_s"]) == ("unchecked", 1.0)
    assert check["time_limit_exceeded"] is True
    assert completeness["partially_routed_net_count"] is None
    assert (
        report["congestion"]["null_reasons"]["completeness.partially_routed_net_count"]
        == check["reason"]
    )
    (warning,) = [w for w in report["warnings"] if "#11743" in w]
    assert check["reason"] in warning


def test_route_within_the_limit_adds_no_warning(tmp_path, monkeypatch, capsys):
    request = _route_env(tmp_path, monkeypatch, pin_audit_timeout_s=120)

    assert main(["place-and-route", request, "--format", "json"]) == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    check = report["congestion"]["completeness"]["pin_connectivity"]
    assert (check["status"], check["time_limit_s"]) == ("checked", 120.0)
    assert not [w for w in report["warnings"] if "#11743" in w]
    # A completed audit has counted the terminals. A timeout can precede that.
    note = (
        "pin_connectivity_audit reading and extracting the merged GDS: "
        "routed_signal_net_count=1, terminal_count=3"
    )
    assert captured.err.index(note) < captured.err.index(
        "pin_connectivity_audit finished"
    )


@pytest.mark.parametrize("value", [0, -1, True, "60", None])
def test_limit_must_be_a_positive_number(tmp_path, monkeypatch, value):
    request = _setup_success_env(tmp_path, monkeypatch, pin_audit_timeout_s=value)

    with pytest.raises(flow.PlaceAndRouteError, match="pin_audit_timeout_s must be"):
        flow.run_place_and_route(request)


def _audited_report(status: str, **audit) -> dict:
    block = {"status": status, "checked_net_count": 1, "open_nets": [], **audit}
    completeness = {"pin_connectivity": block}
    stages = [{"stage": "route", "congestion": {"completeness": completeness}}]
    echo = {"completeness": completeness}
    corners = [{"stages": stages, "congestion": echo}]
    return {"stages": stages, "congestion": echo, "corner_runs": corners}


def test_rerun_diff_ignores_the_run_scoped_audit_keys_only():
    canonical = canonicalize_place_and_route_report_for_rerun_diff
    # A report committed before these keys existed, and two runs' timings.
    before = _audited_report("checked")
    first = _audited_report(
        "checked", elapsed_s=1.0, time_limit_s=3600.0, workload={"gds_bytes": 1}
    )
    second = _audited_report(
        "checked", elapsed_s=2.0, time_limit_s=None, workload={"gds_bytes": 2}
    )

    assert canonical(first) == canonical(second) == canonical(before)
    assert canonical(_audited_report("unchecked")) != canonical(before)
    assert "elapsed_s" in str(first), "the input report is not modified"


def test_changing_the_limit_keeps_the_stage_records_reusable():
    """A resume after raising the limit must not route again."""
    assert "pin_audit_timeout_s" in resume._REQUEST_HASH_EXCLUDE

"""CLI handling of OpenROAD's progress and final legalization warnings."""

import json

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools.cli import main
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_with_pdk_layer_map,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_PROGRESS = (
    "[WARNING DPL-0700] Negotiation phase 1: violations stuck at 20 "
    "for 3 consecutive iterations.\n"
)
_NONCONVERGENCE = (
    "[WARNING DPL-0701] NegotiationLegalizer did not fully converge. "
    "Violations remain: 12\n"
)


def _run_with_warning(tmp_path, monkeypatch, stage, stream, diagnostic):
    (tmp_path / ".git").mkdir()
    request = _setup_success_env(tmp_path, monkeypatch, outputs={"dir": "artifacts"})
    _stub_openroad_success(monkeypatch)
    _stub_merge_with_pdk_layer_map(monkeypatch)
    base = place_and_route.subprocess.run

    def run(cmd, **kwargs):
        result = base(cmd, **kwargs)
        if cmd[-1].endswith(f"_{stage}.tcl"):
            setattr(result, stream, getattr(result, stream) + "\n" + diagnostic)
        return result

    patch_openroad_run(monkeypatch, run)
    return main(["place-and-route", request, "--format", "json"])


@pytest.mark.parametrize(("stage", "stream"), [("place", "stdout"), ("cts", "stderr")])
def test_nonconvergence_fails_before_stage_commit(
    tmp_path, monkeypatch, capsys, stage, stream
):
    code = _run_with_warning(
        tmp_path, monkeypatch, stage, stream, _PROGRESS + _NONCONVERGENCE
    )
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["stage"] == stage
    assert error["placement"]["remaining_violation_count"] == 12
    assert "tap_gap_risk" not in error  # issue #11402: the pre-flight flagged nothing
    diagnosis, _, raw_log = error["message"].partition(" -- openroad invocation: ")
    assert "DPL-0701" in diagnosis
    log = json.loads(raw_log)
    assert log["returncode"] == 0
    assert _NONCONVERGENCE in (tmp_path / log[f"{stream}_path"]["path"]).read_text()
    artifacts = tmp_path / "artifacts"
    assert not (artifacts / f"gcd_{stage}.commit.json").exists()
    next_stage = "cts" if stage == "place" else "route"
    assert not (artifacts / f"pnr_gcd_{next_stage}.tcl").exists()


def test_progress_warning_allows_recovery(tmp_path, monkeypatch, capsys):
    code = _run_with_warning(tmp_path, monkeypatch, "place", "stdout", _PROGRESS)
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"

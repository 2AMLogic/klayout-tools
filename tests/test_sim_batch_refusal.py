"""Capacity refusal diagnostics at the CLI, with a recorded fleet transport."""

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from test_sim_batch import (
    _CAP_REFUSAL,
    _CAPACITY_REFUSAL,
    _VCPU_REFUSAL,
    _FakeClock,
    _FakeRunner,
    _install_fake_batch_transport,
)
from test_sim_batch_async import _stderr_json
from test_sim_batch_capacity_exit import PROFILE_REFUSAL
from test_sim_batch_capacity_provenance import _on_clock
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request

_POOL_HEADER = "  pools that refused (this is diversification doing its job):"
_POOL_ROWS = f"""  attempt 1: 0 instance(s) — none
{_POOL_HEADER}
    InsufficientInstanceCapacity c7i.4xlarge/subnet-aaaaaaaa
    SpotInstanceCountLimitExceeded c7i.4xlarge/subnet-bbbbbbbb
  short by 1 — re-requesting in 5s
  attempt 2: 0 instance(s) — none
{_POOL_HEADER}
    InsufficientInstanceCapacity c7i.4xlarge/subnet-aaaaaaaa
    InsufficientInstanceCapacity m7i.4xlarge/subnet-aaaaaaaa
  unrelated output
    UnrelatedLine c7i.4xlarge/subnet-deadbeef
"""


@pytest.mark.parametrize(
    ("stderr", "status", "limit", "description"),
    [
        (_CAPACITY_REFUSAL, 1, "spot_pools", "no instance from the Spot pools"),
        (_VCPU_REFUSAL, 1, "shared_vcpu_budget", "shared vCPU budget"),
        (PROFILE_REFUSAL, 75, "profile_vcpu_slice", "profile vCPU slice"),
        (_CAP_REFUSAL, 75, "instance_cap", "fleet instance cap"),
        ("try again later", 75, "unidentified", "temporary refusal"),
    ],
)
def test_deck_launch_reports_profile_and_limit(
    tmp_path, monkeypatch, capsys, stderr, status, limit, description
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    request = _request(tmp_path, count=3)
    profile = "simlong" if limit == "profile_vcpu_slice" else "sim"
    if profile == "simlong":
        (tmp_path / "batch-fleet.env").write_text(
            "BATCH_SIMLONG_MAX_JOB_SECONDS=7200\n"
        )
        request["batch"]["image_profile"] = profile
    runner.queue("launch", fake_completed(stderr=stderr, returncode=status))
    path = write_request(tmp_path, request)

    assert main(["sim", str(path), "--wait-for-capacity", "0", "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == (
        "batch_concurrency_cap" if limit == "instance_cap" else "batch_no_capacity"
    )
    assert stderr in error["message"] and description in error["message"]
    assert f"image profile {profile}" in error["message"]
    assert error["image_profile"] == profile and error["limit"] == limit
    assert error["pool_error_counts"] == {}
    if limit == "spot_pools":
        assert "no per-pool error codes were printed" in error["message"]


def test_wait_reports_only_final_launch_pool_evidence(tmp_path, monkeypatch, capsys):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    _on_clock(monkeypatch, _FakeClock())
    runner.queue(
        "launch",
        fake_completed(
            f"{_POOL_HEADER}\n    FirstCallOnly c7i.4xlarge/subnet-aaaa",
            returncode=1,
            stderr=_CAPACITY_REFUSAL,
        ),
    )
    warning = "WARNING: stale image for profile=sim"
    runner.queue(
        "launch",
        fake_completed(
            _POOL_ROWS, returncode=1, stderr=f"{warning}\n{_CAPACITY_REFUSAL}"
        ),
    )
    path = write_request(tmp_path, _request(tmp_path, count=3))

    assert main(["sim", str(path), "--wait-for-capacity", "5", "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["code"] == "batch_no_capacity"
    assert error["image_profile"] == "sim" and error["limit"] == "spot_pools"
    assert error["pool_error_counts"] == {
        "InsufficientInstanceCapacity": 2,
        "SpotInstanceCountLimitExceeded": 1,
    }
    message = error["message"]
    assert warning in message and _CAPACITY_REFUSAL in message
    assert "capacity wait budget of 5s exhausted after 2 launch attempt(s)" in message
    assert (
        "InsufficientInstanceCapacity=2" in message
        and "SpotInstanceCountLimitExceeded=1" in message
    )
    assert "subnet-" not in message and "FirstCallOnly" not in message


def test_batch_set_member_keeps_refusal_fields(tmp_path, monkeypatch, capsys):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.queue("launch", fake_completed(stderr=_CAP_REFUSAL, returncode=75))
    path = write_request(tmp_path, _request(tmp_path, count=3))
    assert main(["sim", "--batch-set", str(path), "--format", "json"]) == 1
    (member,) = json.loads(capsys.readouterr().out)["requests"]
    assert member["error"]["code"] == "batch_concurrency_cap"
    assert member["error"]["image_profile"] == "sim"
    assert member["error"]["limit"] == "instance_cap"
    assert member["error"]["pool_error_counts"] == {}


def test_report_only_refusal_counts_rows_without_pool_identity(
    tmp_path, monkeypatch, capsys
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    rows = f"{_POOL_HEADER}\n    Capacity.Aggregate ?/?\n    Capacity.Aggregate ?/?"
    runner.queue("launch", fake_completed(rows, returncode=1, stderr=_CAPACITY_REFUSAL))
    path = write_request(tmp_path, _request(tmp_path, count=3, max_launch_attempts=1))
    assert main(["sim", str(path), "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert error["pool_error_counts"] == {"Capacity.Aggregate": 2}
    assert "launch report failed" in error["message"]
    assert len(runner.argvs_matching("launch")) == 1
    assert runner.argvs_matching("--apply") == []


def test_split_submit_reports_pool_counts_for_the_shard_supplying_the_code(
    tmp_path, monkeypatch, capsys
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    for _ in range(2):
        runner.queue(
            "launch", fake_completed(_POOL_ROWS, returncode=1, stderr=_CAPACITY_REFUSAL)
        )
    path = write_request(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))

    assert main(["sim", str(path), "--submit-only", "--format", "json"]) == 1
    error = _stderr_json(capsys)["error"]
    assert "shard 0" in error["message"] and "shard 1" in error["message"]
    assert error["code"] == "batch_no_capacity"
    assert error["image_profile"] == "sim" and error["limit"] == "spot_pools"
    assert error["pool_error_counts"]["InsufficientInstanceCapacity"] == 2


@pytest.mark.parametrize("written", ["out/report.json", "r.json"])
def test_shared_vcpu_refusal_saves_the_envelope_the_cli_emits(
    tmp_path, monkeypatch, capsys, written
):
    """Issue #11288: the refused run's file is the JSON document on stderr,
    refusal fields included, and the streams and exit are as they were."""
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.queue("launch", fake_completed(stderr=_VCPU_REFUSAL, returncode=1))
    path = write_request(tmp_path, _request(tmp_path, count=3))
    options = (
        ["-o", str(tmp_path / "out")]
        if written.endswith("report.json")
        else ["--report-out", str(tmp_path / "r.json")]
    )

    argv = ["sim", str(path), "--wait-for-capacity", "0", "--format", "json"]
    assert main([*argv, *options]) == 1
    document = capsys.readouterr().err
    document = document[document.index("{") :]
    saved = (tmp_path / written).read_text()
    assert saved == document
    error = json.loads(saved)["error"]
    assert error["command"] == "sim"
    assert error["code"] == "batch_no_capacity"
    assert error["image_profile"] == "sim" and error["limit"] == "shared_vcpu_budget"
    assert error["pool_error_counts"] == {}
    assert _VCPU_REFUSAL in error["message"]

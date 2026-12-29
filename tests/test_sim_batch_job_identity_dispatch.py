"""What a submit rewrites, resumes or routes elsewhere never changes the
identity ``--list-jobs`` matches a job by (issue #11675)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from helpers.batch_submit_fakes import ClientStopped, FakeBucket, install
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch import _batch_request, _write_body, _write_request
from test_sim_batch_job_identity import (  # noqa: F401 - fixtures among them
    _digest,
    _list,
    _live_fleet,
    _own,
    _stop_at_last_launch,
    _two_deck_requests,
    fleet_environment,
)
from test_sim_decks import batch_deck_request, write_request
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_blocking_retry import archived_fleet  # noqa: F401 - fixture

# --------------------------------------------------------------------------- #
# What a submit rewrites in the request never reaches its identity
# --------------------------------------------------------------------------- #


@pytest.fixture
def bucket(monkeypatch):
    return install(monkeypatch, FakeBucket())


def _voltage_bounds_request(tmp_path: Path) -> tuple[Path, list[str], int]:
    """Preparation copies the bounds into the voltage measurement."""
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"temperature_c": [0, 27]},
        measurements=[{"name": "vout", "expr": "v(out)", "unit": "V"}],
        options={"node_voltage_bounds": {"min": -0.5, "max": 2.5}},
    )
    return _write_request(tmp_path, request), ["--max-units-per-job", "1"], 2


def _capacity_retries_request(tmp_path: Path) -> tuple[Path, list[str], int]:
    [path, _] = _two_deck_requests(tmp_path)
    return path, ["--capacity-retries", "2"], 2


def _environment_fleet_request(tmp_path: Path) -> tuple[Path, list[str], int]:
    """No ``batch`` key: the wait flag leaves an emptied one behind."""
    request = batch_deck_request(tmp_path)
    settings = request.pop("batch")
    os.environ[sb.PROVISION_SCRIPT_ENV] = settings["provision_script_path"]
    os.environ[sb.BUCKET_ENV] = settings["bucket"]
    return write_request(tmp_path, request), ["--wait-for-capacity", "3"], 1


@pytest.mark.parametrize("submit_only", [False, True], ids=["blocking", "detached"])
@pytest.mark.parametrize(
    "make",
    [_voltage_bounds_request, _capacity_retries_request, _environment_fleet_request],
    ids=["voltage-bounds", "capacity-retries", "wait-without-batch"],
)
def test_a_rewritten_dispatch_request_is_still_listed_as_its_own(
    tmp_path, monkeypatch, bucket, capsys, make, submit_only
):
    path, flags, jobs = make(tmp_path)
    argv = ["sim", str(path), "--backend", "batch", "-o", str(tmp_path / "out")]
    argv += [*flags, "--format", "json"]
    if submit_only:
        assert main([*argv, "--submit-only"]) == 0
        capsys.readouterr()
    else:
        _stop_at_last_launch(monkeypatch, bucket, launches=jobs)
        with pytest.raises(ClientStopped):
            main(argv)
        capsys.readouterr()
    staged = sorted(bucket.jobs)
    assert len(staged) == jobs
    _live_fleet(bucket, *staged)

    result = _list(capsys, path)

    assert result["request_sha256"] == _digest(path)
    assert _own(result) == staged


def test_a_resumed_deck_job_keeps_its_request_identity(
    tmp_path,
    monkeypatch,
    archived_fleet,  # noqa: F811 - the fixture
):
    request = _request(tmp_path, count=4, max_units_per_job=2)
    shutil.copy(tmp_path / "deck.spice", tmp_path / "d3.spice")
    request["decks"][3]["deck"] = "d3.spice"
    staged: list[tuple[str | None, int]] = []
    submit = sb.submit_job

    def spy(config, job_id, spec, **kwargs):
        staged.append((config.request_listing_sha256, kwargs["unit_count"]))
        submit(config, job_id, spec, **kwargs)

    monkeypatch.setattr(sb, "submit_job", spy)
    assert _run(tmp_path, request)["status"] == "pass"
    digest = _digest(write_request(tmp_path, request))
    assert staged == [(digest, 2), (digest, 2)]

    with (tmp_path / "d3.spice").open("a") as handle:
        handle.write("* edited\n")
    staged.clear()
    assert _run(tmp_path, request, resume=True)["status"] == "pass"

    assert staged == [(digest, 1)]


def test_a_command_list_job_carries_its_request_identity(tmp_path, monkeypatch, bucket):
    unit = {"id": "u1", "argv": ["sh", "-c", "true"], "outputs": []}
    path = write_request(tmp_path, {"commands": [unit]})
    approval = {
        "id": "sh",
        "interpreter": "sh",
        "allowed_arguments": [["-c", "true"]],
    }
    approvals = tmp_path / "approvals.json"
    approvals.write_text(json.dumps({"schema_version": 1, "approvals": [approval]}))
    batch_deck_request(tmp_path)  # writes the provision script
    monkeypatch.setenv(sb.PROVISION_SCRIPT_ENV, str(tmp_path / "provision.sh"))
    monkeypatch.setenv(sb.BUCKET_ENV, "fake-bucket")
    _stop_at_last_launch(monkeypatch, bucket, launches=1)

    with pytest.raises(ClientStopped):
        sim.run_sim(str(path), backend="batch", command_approvals=str(approvals))

    [job] = bucket.jobs.values()
    assert job["metadata"]["request-sha256"] == _digest(path)
    assert job["metadata"]["unit-count"] == "1"

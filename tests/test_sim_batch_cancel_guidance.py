"""The text guidance ``klt sim --cancel`` prints for instances the fleet could
not terminate (issue #9169), when ``--cancel`` ran with a request file.

Split from ``test_sim_batch_cancel.py`` (the requestless warning cases live
there) to keep that module under the per-file size ceiling.
"""

from __future__ import annotations

import json
import shlex

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from klayout_tools.cli.sim_job_cancel import _print_job_cancel_text
from test_sim_batch import FAKE_BUCKET, _FakeRunner
from test_sim_batch_async import _setup
from test_sim_batch_fleet_status import inventory

JOB = "klt-sim-deadbeef"

_CANCELLED_STDOUT = (
    f"== cancel job {JOB} (us-east-1) ==\n"
    f"      terminating i-0fake\n"
    f"cancelled job {JOB}: 1 instance(s) terminated; "
    f"s3://{FAKE_BUCKET}/jobs/{JOB}/ left in place\n"
)


@pytest.fixture(autouse=True)
def fleet_job_store(tmp_path):
    (tmp_path / "batch-fleet.env").write_text(
        f"BATCH_JOB_BUCKET={FAKE_BUCKET}\nBATCH_JOBS_PREFIX=jobs\n"
    )


def test_cancel_warning_guidance_repeats_the_request_file(
    tmp_path, monkeypatch, capsys
):
    """``--list-jobs`` takes the fleet profile and region from a request, so
    the recovery command must repeat the request ``--cancel`` ran with: a bare
    ``klt sim --list-jobs`` would query the default fleet instead."""
    runner = _FakeRunner()
    runner.default = fake_completed(
        _CANCELLED_STDOUT, stderr="WARNING: could not terminate i-0fake"
    )
    path = _setup(tmp_path, monkeypatch, runner)
    request = json.loads(path.read_text())
    request["batch"].update(profile="fleet-west", region="eu-west-1")
    path.write_text(json.dumps(request))

    assert main(["sim", str(path), "--cancel", JOB, "--format", "text"]) == 0
    guidance = capsys.readouterr().out.splitlines()[-1]
    command = f"klt sim {shlex.quote(str(path))} --list-jobs"
    assert f"check `{command}` and manually terminate" in guidance
    fleet = ["--profile", "fleet-west", "--region", "eu-west-1"]
    assert runner.argvs_matching("cancel")[0][-4:] == fleet

    # Running the printed command reads the fleet the cancel just used.
    runner.calls.clear()
    runner.default = fake_completed(json.dumps(inventory()))
    assert main([*shlex.split(command)[1:], "--format", "json"]) == 0
    assert runner.calls[0][-4:] == fleet


def test_cancel_warning_guidance_quotes_the_request_path(capsys):
    payload = {
        "job_id": JOB,
        "job_uri": f"s3://{FAKE_BUCKET}/jobs/{JOB}",
        "unterminated_instances": ["i-0fake"],
    }
    _print_job_cancel_text(payload, "my request.json")
    assert "`klt sim 'my request.json' --list-jobs`" in capsys.readouterr().out

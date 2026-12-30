"""A split deck list's ``--submit-only`` that leaves shards ``launching`` says
how to recover them (issue #12192). The commands it prints collect what is
available, and after a ``--cancel`` the blocking ``--resume`` it describes
replaces the abandoned job alone. The interrupted submit itself is in
``test_sim_batch_launch_interrupt_paths.py``.
"""

from __future__ import annotations

import json
import re
import shlex

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_batch_fleet_status import inventory
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request
from test_sim_decks_split_submit import (
    _IDS,
    _MAP,
    _entries,
    _install,
    _no_host_fleet_config,  # noqa: F401  (pytest fixture, requested by pytestmark)
)

pytestmark = pytest.mark.usefixtures("_no_host_fleet_config")


def _install_cancel_and_inventory(monkeypatch, fleet):
    """Extend the deck fleet's transport with cancel, inventory and job metadata."""
    run = sb._run_subprocess

    def provision(argv, timeout_s):
        if argv[1] == "cancel":
            job = argv[2]
            state = fleet.statuses[job]["state"]
            if state == "done":
                return fake_completed(
                    returncode=1,
                    stderr=f"error: job {job} already finished ('done') — "
                    "its outcome stands, nothing cancelled, nothing written",
                )
            fleet.statuses[job] = {"state": "cancelled"}
            return fake_completed()
        if argv[1:3] == ["status", "--json"]:
            return fake_completed(json.dumps(inventory()))
        if "head-object" in argv and argv[-1].endswith("/job.json"):
            assert argv[-1].split("/")[-2] in fleet.specs
            return fake_completed("{}")
        return run(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", provision)


def _job_state(path, job, capsys):
    assert main(["sim", path, "--job-status", job, "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)["state"]


@pytest.mark.parametrize("paid_timeout", [False, True])
def test_the_printed_recovery_replaces_only_the_abandoned_job(
    tmp_path, monkeypatch, capsys, paid_timeout
):
    """``paid_timeout`` False is the row an interrupted client leaves; True is
    the row of a paid launch that timed out."""
    fleet, calls = _install(monkeypatch)
    _install_cancel_and_inventory(monkeypatch, fleet)
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_JOB_BUCKET=fake-bucket\nBATCH_JOBS_PREFIX=jobs\n"
    )
    request = _request(tmp_path)
    request["backend"] = "local"  # the partial attach needs the submit's override
    path = str(write_request(tmp_path, request, name="my request.json"))
    out = tmp_path / "out"
    args = ["sim", path, "--backend", "batch", "--max-units-per-job", "2"]
    args += ["-o", str(out), "--format", "json"]
    assert main([*args, "--submit-only"]) == 0
    document = json.loads((out / _MAP).read_text())
    jobs = [shard["job_id"] for shard in document["shards"]]
    abandoned, sibling, finished = jobs
    states = ["launching", "submitted", "launching"]
    for entry, state in zip(document["shards"], states, strict=True):
        entry["state"] = state
        if paid_timeout and state == "launching":
            entry["launch_outcome_unknown"] = True
    (out / _MAP).write_text(json.dumps(document))
    calls.clear()
    capsys.readouterr()

    assert main([*args, "--submit-only"]) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert calls == ["launch"]  # the eligible shard alone
    assert [e["state"] for e in _entries(out)] == [
        "launching",
        "launched",
        "launching",
    ]
    assert error["code"] == "batch_launch_unknown" and error["job_id"] == abandoned
    message = error["message"]
    assert f"Unconfirmed job(s): {abandoned}, {finished}." in message
    command = shlex.join(["klt", "sim", path])
    for job in (abandoned, finished):
        # The nested single-job error supplies the ID, but only the outer
        # split error supplies recovery commands.
        assert message.count(f"`{command} --job-status {job}`") == 1
        assert message.count(f"`{command} --cancel {job}`") == 1
    assert f"--cancel {sibling}" not in message
    assert f"`{command} --list-jobs`" in message
    assert "already finished" in message and "no live instance" in message
    for state in ("cancelled", "done", "failed", "timeout"):
        assert f"`{state}`" in message

    for job in (abandoned, finished):
        fleet.statuses[job] = {"state": "pending"}
        assert _job_state(path, job, capsys) == "pending"
    attach = shlex.split(
        re.search(r"Collect the available work with `([^`]+)`", message)[1]
    )
    assert attach[:5] == ["klt", "sim", path, "--attach", str(out / _MAP)]
    calls.clear()
    assert main(attach[1:]) == 4  # two unfinished shards in the partial report
    collected = json.loads((out / "report.json").read_text())
    remote = collected["environment"]["remote"]
    assert [s["job_id"] for s in remote["unfinished_shards"]] == [abandoned, finished]
    assert [s["job_id"] for s in remote["shards"] if s["state"] == "collected"] == [
        sibling
    ]
    assert "launch" not in calls
    capsys.readouterr()

    assert main(["sim", path, "--cancel", abandoned, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "cancelled"
    fleet.statuses[finished] = {"state": "done", "exit_code": "0"}
    assert main(["sim", path, "--cancel", finished, "--format", "json"]) == 1
    refusal = json.loads(capsys.readouterr().err)["error"]
    assert "already finished ('done')" in refusal["message"]

    assert _job_state(path, abandoned, capsys) == "cancelled"
    assert _job_state(path, finished, capsys) == "done"
    assert main(["sim", path, "--list-jobs", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["jobs"] == []
    calls.clear()

    assert main([*args, "--resume"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert [u["id"] for u in report["units"]] == _IDS and report["status"] == "pass"
    assert calls.count("launch") == 1 and calls.count("submit") == 1
    after = [e["job_id"] for e in _entries(out)]
    assert abandoned not in after and len(set(fleet.specs) - set(jobs)) == 1
    assert finished in [s["job_id"] for s in report["environment"]["remote"]["shards"]]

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
from test_sim_decks_batch_split import _request, _staged_ids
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
            return fake_completed('{"Metadata": {}}')
        return run(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", provision)


def _job_state(path, job, capsys):
    assert main(["sim", path, "--job-status", job, "--format", "json"]) == 0
    captured = capsys.readouterr()
    status = json.loads(captured.out)
    assert captured.err == ""
    assert "runner_klt_version" not in status
    return status["state"]


def _submit_with_unconfirmed_shards(
    tmp_path,
    monkeypatch,
    capsys,
    request,
    *,
    paid_timeout=False,
    flags=(),
    explicit_outdir=True,
):
    """Submit three shards, then rewrite the map so that the first and last are
    unconfirmed and the second is still to launch. ``paid_timeout`` False is the
    row an interrupted client leaves; True is the row of a paid launch that
    timed out. The transport log is left empty."""
    fleet, calls = _install(monkeypatch)
    _install_cancel_and_inventory(monkeypatch, fleet)
    (tmp_path / "batch-fleet.env").write_text(
        "BATCH_JOB_BUCKET=fake-bucket\nBATCH_JOBS_PREFIX=jobs\n"
    )
    request["backend"] = "local"  # the partial attach needs the submit's override
    path = str(write_request(tmp_path, request, name="my request.json"))
    out = tmp_path / ("out" if explicit_outdir else ".klt/sim")
    args = ["sim", path, "--backend", "batch", "--max-units-per-job", "2"]
    args += [*flags, "--format", "json"]
    if explicit_outdir:
        args += ["-o", str(out)]
    assert main([*args, "--submit-only"]) == 0
    document = json.loads((out / _MAP).read_text())
    jobs = [shard["job_id"] for shard in document["shards"]]
    states = ["launching", "submitted", "launching"]
    for entry, state in zip(document["shards"], states, strict=True):
        entry["state"] = state
        if paid_timeout and state == "launching":
            entry["launch_outcome_unknown"] = True
    (out / _MAP).write_text(json.dumps(document))
    calls.clear()
    capsys.readouterr()
    return fleet, calls, path, out, args, jobs


def _printed_attach(message):
    command = re.search(r"Collect the available work with `([^`]+)`", message)[1]
    return shlex.split(command)


@pytest.mark.parametrize("paid_timeout", [False, True])
def test_the_printed_recovery_replaces_only_the_abandoned_job(
    tmp_path, monkeypatch, capsys, paid_timeout
):
    fleet, calls, path, out, args, jobs = _submit_with_unconfirmed_shards(
        tmp_path, monkeypatch, capsys, _request(tmp_path), paid_timeout=paid_timeout
    )
    abandoned, sibling, finished = jobs

    assert main([*args, "--submit-only"]) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert calls == ["launch"]  # the eligible shard alone
    assert [e["state"] for e in _entries(out)] == [
        "launching",
        "launched",
        "launching",
    ]
    assert error["code"] == "batch_launch_unknown" and error["job_id"] == abandoned
    assert error["unconfirmed_job_ids"] == [abandoned, finished]
    message = error["message"]
    assert f"Unconfirmed job(s): {abandoned}, {finished}." in message
    command = shlex.join(["klt", "sim", path])
    for job in (abandoned, finished):
        # Only the split error supplies recovery commands.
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
    attach = _printed_attach(message)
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


def test_resume_resubmits_the_errored_deck_of_an_already_collected_job(
    tmp_path, monkeypatch, capsys
):
    """A job that failed before the printed partial attach is collected by it,
    so ``--resume`` pays for its errored deck again, and the message says so."""
    request = _request(tmp_path)
    (tmp_path / "bad.spice").write_text("* stub-exit: 1\n")
    request["decks"][4]["deck"] = "bad.spice"
    fleet, calls, path, out, args, jobs = _submit_with_unconfirmed_shards(
        tmp_path, monkeypatch, capsys, request
    )
    abandoned, _sibling, failed = jobs
    assert main([*args, "--submit-only"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "can start paid jobs" in message
    assert "a job already collected" in message
    assert "errored, timed out or incomplete ones again as new jobs" in message

    fleet.statuses[abandoned] = {"state": "pending"}
    fleet.statuses[failed] = {"state": "failed", "exit_code": "1"}
    assert main(_printed_attach(message)[1:]) == 4  # one shard is unfinished
    assert [e["state"] for e in _entries(out)] == [
        "launching",  # unconfirmed and still pending
        "collected",
        "collected",
    ]
    assert main(["sim", path, "--cancel", abandoned, "--format", "json"]) == 0
    capsys.readouterr()
    calls.clear()

    assert main([*args, "--resume"]) != 0  # the bad deck errors again

    report = json.loads(capsys.readouterr().out)
    assert [u["id"] for u in report["units"]] == _IDS
    assert [u["status"] for u in report["units"]] == ["pass"] * 4 + ["error"]
    assert report["environment"]["resume"]["resumed_ids"] == ["d2", "d3"]
    assert calls.count("launch") == 2 and calls.count("submit") == 2
    new = [_staged_ids(fleet.specs[job]) for job in set(fleet.specs) - set(jobs)]
    assert sorted(new) == [["d0", "d1"], ["d4"]]
    assert failed not in [
        s["job_id"] for s in report["environment"]["remote"]["shards"]
    ]


@pytest.mark.parametrize(
    ("field", "bad", "flags", "good"),
    [
        ("max_concurrent_jobs", 0, ["--max-concurrent-jobs", "3"], 3),
        ("capacity_wait_s", -1, ["--wait-for-capacity", "60"], 60),
    ],
)
def test_an_overridden_batch_field_needs_a_corrected_copy_for_the_job_commands(
    tmp_path, monkeypatch, capsys, field, bad, flags, good
):
    """``--job-status``, ``--cancel`` and ``--list-jobs`` take no submit
    override, so the message gives the corrected copy that works for them."""
    request = _request(tmp_path)
    request["batch"][field] = bad
    fleet, calls, path, out, args, jobs = _submit_with_unconfirmed_shards(
        tmp_path, monkeypatch, capsys, request, flags=flags
    )
    abandoned, _sibling, finished = jobs
    assert main([*args, "--submit-only"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "a copy of the request, saved beside it" in message

    for job in (abandoned, finished):
        fleet.statuses[job] = {"state": "pending"}
    assert main(_printed_attach(message)[1:]) == 4
    capsys.readouterr()
    job_commands = [["--job-status", abandoned], ["--cancel", abandoned]]
    job_commands.append(["--list-jobs"])
    for command in job_commands:
        assert main(["sim", path, *command, "--format", "json"]) == 1
        refusal = json.loads(capsys.readouterr().err)["error"]["message"]
        assert f"request.batch.{field}" in refusal

    original = json.loads((tmp_path / "my request.json").read_text())
    original["batch"][field] = good
    copy = str(write_request(tmp_path, original, name="recovery.json"))
    for command in job_commands:
        assert main(["sim", copy, *command, "--format", "json"]) == 0
        capsys.readouterr()
    assert fleet.statuses[abandoned] == {"state": "cancelled"}
    calls.clear()

    fleet.statuses[finished] = {"state": "done", "exit_code": "0"}
    assert main([*args, "--resume"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [u["id"] for u in report["units"]] == _IDS and report["status"] == "pass"
    assert calls.count("launch") == 1


def test_without_an_output_directory_the_partial_report_is_read_from_stdout(
    tmp_path, monkeypatch, capsys
):
    """The guide's way to see what ``--resume`` would pay for when the submit
    had no ``-o``: the attach writes no ``report.json``."""
    fleet, _calls, _path, out, args, jobs = _submit_with_unconfirmed_shards(
        tmp_path, monkeypatch, capsys, _request(tmp_path), explicit_outdir=False
    )
    assert main([*args, "--submit-only"]) == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    for job in (jobs[0], jobs[2]):
        fleet.statuses[job] = {"state": "pending"}

    attach = _printed_attach(message)
    assert "-o" not in attach
    assert main([*attach[1:], "--format", "json"]) == 4

    report = json.loads(capsys.readouterr().out)
    assert [u["id"] for u in report["units"]] == _IDS
    shards = report["environment"]["remote"]["shards"]
    assert [s["job_id"] for s in shards if s["state"] == "collected"] == [jobs[1]]
    assert not (out / "report.json").exists()

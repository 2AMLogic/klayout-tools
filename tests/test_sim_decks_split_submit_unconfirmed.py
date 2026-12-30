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

from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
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


@pytest.mark.parametrize("paid_timeout", [False, True])
def test_the_printed_recovery_replaces_only_the_abandoned_job(
    tmp_path, monkeypatch, capsys, paid_timeout
):
    """``paid_timeout`` False is the row an interrupted client leaves; True is
    the row of a paid launch that timed out."""
    fleet, calls = _install(monkeypatch)
    path = str(write_request(tmp_path, _request(tmp_path), name="my request.json"))
    out = tmp_path / "out"
    args = ["sim", path, "--backend", "batch", "--max-units-per-job", "2"]
    args += ["-o", str(out), "--format", "json"]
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

    assert main([*args, "--submit-only"]) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert calls == ["launch"]  # the eligible shard alone
    assert [e["state"] for e in _entries(out)] == [
        "launching",
        "launched",
        "launching",
    ]
    assert error["code"] == "batch_launch_unknown" and error["job_id"] == jobs[0]
    message = error["message"]
    assert f"Unconfirmed job(s): {jobs[0]}, {jobs[2]}." in message
    command = shlex.join(["klt", "sim", path])
    for job in (jobs[0], jobs[2]):
        # The nested single-job error supplies the ID, but only the outer
        # split error supplies recovery commands.
        assert message.count(f"`{command} --job-status {job}`") == 1
        assert message.count(f"`{command} --cancel {job}`") == 1
    assert f"--cancel {jobs[1]}" not in message
    assert f"`{command} --list-jobs`" in message

    observed = {jobs[1]: "done"}

    def read_status(config, job_id, runner):
        state = observed.get(job_id, "done" if job_id not in jobs else None)
        return {"state": state, "exit_code": "0"} if state else None

    monkeypatch.setattr(sb, "_read_status", read_status)
    attach = shlex.split(
        re.search(r"Collect the available work with `([^`]+)`", message)[1]
    )
    assert attach[:5] == ["klt", "sim", path, "--attach", str(out / _MAP)]
    calls.clear()
    main(attach[1:])
    collected = json.loads((out / "report.json").read_text())
    remote = collected["environment"]["remote"]
    assert [s["job_id"] for s in remote["unfinished_shards"]] == [jobs[0], jobs[2]]
    assert "launch" not in calls

    # The first job reads cancelled; the last one turns out to have run.
    observed.update({jobs[0]: "cancelled", jobs[2]: "done"})
    calls.clear()
    capsys.readouterr()

    assert main([*args, "--resume"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert [u["id"] for u in report["units"]] == _IDS and report["status"] == "pass"
    assert calls.count("launch") == 1 and calls.count("submit") == 1
    after = [e["job_id"] for e in _entries(out)]
    assert not set(after) & {jobs[0]} and len(set(fleet.specs) - set(jobs)) == 1
    assert jobs[2] in [s["job_id"] for s in report["environment"]["remote"]["shards"]]

"""Fleet evidence and staged job identities for batch-set retries (#9993)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_set
from test_sim_batch import _batch_request, _install_fake_batch_transport, _write_body
from test_sim_commands import _approvals, _unit_outputs
from test_sim_commands import _request as command_request
from test_sim_commands import fake as command_fleet  # noqa: F401 (pytest fixture)
from test_sim_decks import batch_deck_request, write_request, write_stub_engine
from test_sim_decks_batch_split import _install, _MultiFleet
from test_sim_set_stall_retry import _fleet_job_store, _NoStatusFleet, _shards


def test_command_capacity_refusal_retries_with_only_a_request_wait_budget(
    tmp_path,
    monkeypatch,
    command_fleet,  # noqa: F811
):
    path = Path(command_request(tmp_path))
    request = json.loads(path.read_text())
    request["batch"] = {"capacity_wait_s": 0.01}
    path.write_text(json.dumps(request))
    command_fleet.outputs = _unit_outputs()
    events = []
    refused = None

    def transport(argv, timeout):
        nonlocal refused
        if argv[1] == "launch":
            job = argv[3]
            if refused is None:
                refused = job
            events.append(("launch", job))
            if job == refused:
                return fake_completed(returncode=75, stderr="capacity refused")
        if argv[-2].endswith(f"/{refused}/status.json"):
            events.append(("confirm", refused))
            return fake_completed('{"state":"pending"}')
        return command_fleet(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    result = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        command_approvals=_approvals(tmp_path),
        capacity_retries=1,
        sleep=lambda _: None,
        cancel=lambda _, job: events.append(("cancel", job)),
    )

    (entry,) = result["requests"]
    assert entry["status"] == "pass" and entry["capacity_retries"] == 1
    assert entry["job_id"] != refused
    assert events[-3:] == [
        ("confirm", refused),
        ("cancel", refused),
        ("launch", entry["job_id"]),
    ]
    assert _shards(entry) == {refused: "cancelled", entry["job_id"]: "done"}


@pytest.mark.parametrize(
    "status_read",
    [fake_completed(returncode=1, stderr="AccessDenied"), fake_completed("incomplete")],
    ids=["access-denied", "malformed-json"],
)
def test_inconclusive_status_preserves_job_after_poll_timeout(
    tmp_path, monkeypatch, status_read
):
    monkeypatch.setattr(sim_set, "SET_POLL_INTERVAL_S", 0.01)
    runner = _NoStatusFleet(status_read)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    request["batch"].update(poll_timeout_s=0.3, poll_interval_s=0.01)
    path = write_request(tmp_path, request)
    _fleet_job_store(tmp_path)
    out = tmp_path / "out"

    result = sim_set.run_sim_set(
        [str(path)],
        outdir=str(out),
        capacity_wait_s=0.05,
        capacity_retries=1,
        sleep=lambda _: None,
    )

    (entry,) = result["requests"]
    assert runner.argvs_matching("cancel") == []
    (launch,) = runner.argvs_matching("launch", "--apply")
    assert entry["job_ids"] == [launch[3]]
    assert "capacity_retries" not in entry
    manifest = json.loads((out / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][0]["job_ids"] == [launch[3]]
    report = json.loads((out / "request" / "report.json").read_text())
    assert "batch_poll_timeout" in {
        d["code"] for d in report["corners"][0]["diagnostics"]
    }


def test_deck_member_withdraws_staged_job_before_replacement(tmp_path, monkeypatch):
    events = []

    class Fleet(_MultiFleet):
        def submit(self, config, job_id, spec, **kwargs):
            super().submit(config, job_id, spec, **kwargs)
            events.append(("staged", job_id))

        def launch(self, config, job_id, **kwargs):
            if len(self.specs) == 1:
                events.append(("refused", job_id))
                raise sb.BatchError("capacity full", code="batch_no_capacity")
            events.append(("launched", job_id))

    write_stub_engine(tmp_path)
    _install(monkeypatch, Fleet())
    path = write_request(tmp_path, batch_deck_request(tmp_path))
    result = sim_set.run_sim_set(
        [str(path)],
        capacity_retries=1,
        outdir=str(tmp_path / "out"),
        cancel=lambda _, job_id: events.append(("cancelled", job_id)),
        sleep=lambda _: None,
    )

    (entry,) = result["requests"]
    assert entry["status"] == "pass"
    old, fresh = events[0][1], entry["job_id"]
    assert old != fresh
    assert events == [
        ("staged", old),
        ("refused", old),
        ("cancelled", old),
        ("staged", fresh),
        ("launched", fresh),
    ]
    assert entry["capacity_retries"] == 1
    assert _shards(entry)[old] == "cancelled"


def test_split_decks_record_each_staged_shard_and_its_terminal_state(
    tmp_path, monkeypatch
):
    from test_sim_decks_batch_split import _request

    write_stub_engine(tmp_path)
    poll = sb.poll_status
    fleet = _MultiFleet()
    _install(monkeypatch, fleet)
    monkeypatch.setattr(sb, "poll_status", poll)
    transport = sb._run_subprocess

    def with_status(argv, timeout):
        if argv[-2].endswith("/status.json"):
            return fake_completed(json.dumps(fleet.status))
        return transport(argv, timeout)

    monkeypatch.setattr(sb, "_run_subprocess", with_status)
    path = write_request(tmp_path, _request(tmp_path, count=2, max_units_per_job=1))
    outdir = tmp_path / "out"
    result = sim_set.run_sim_set([str(path)], outdir=str(outdir), capacity_retries=1)
    (entry,) = result["requests"]
    assert entry["status"] == "pass"
    assert len(fleet.specs) == 2
    assert set(entry["job_ids"]) == set(fleet.specs)
    assert _shards(entry) == dict.fromkeys(fleet.specs, "done")
    manifest = json.loads((outdir / sim_set.MANIFEST_FILENAME).read_text())
    assert manifest["requests"][0]["job_ids"] == entry["job_ids"]

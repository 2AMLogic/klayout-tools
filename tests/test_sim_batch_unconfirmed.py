"""A blocking sharded run names every unconfirmed paid launch and the commands
that recover it (issue #12626).

A paid launch that times out with nothing to confirm it leaves its shard
``launching`` in the map. The run reports its other shards and exits 4, so the
report lists each such job and the CLI prints its ``--job-status`` and
``--cancel`` commands once. Every fleet call is faked.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_record, sim_batch_unconfirmed
from klayout_tools.cli import main
from test_sim_batch import (
    _SET_MEASUREMENT,
    FAKE_BUCKET,
    _batch_request,
    _FakeRunner,
    _grade_shard_reports,
    _install_fake_batch_transport,
    _split_runner,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_fleet_status import AT, instance, inventory
from test_sim_decks_batch_split import _request

_UNREADABLE = fake_completed(returncode=1, stderr="NoSuchKey")


class _Cloud:
    """Time out the paid launch of ``timeouts`` (of every job when ``None``).

    Such a job has no readable status until ``states`` names one, and the
    inventory lists only the jobs in ``listed``. A listed job reads ``done``
    after one unreadable status, so the inventory alone confirms its launch."""

    def __init__(self, monkeypatch, runner, timeouts=None):
        self.runner, self.timeouts = runner, timeouts
        self.forward = sb._run_subprocess
        self.states: dict[str, str] = {}
        self.listed: list[str] = []
        self.unknown: list[str] = []
        self.limits: list[float] = []
        monkeypatch.setattr(sb, "_run_subprocess", self)
        monkeypatch.setattr(sim_batch_launch_record, "_ATTACH_UNSTARTED_GRACE_S", 0)

    def __call__(self, argv, timeout_s):
        joined = " ".join(argv)
        paid = argv[1:3] == ["launch", "--job"] and "--apply" in argv
        if paid and (self.timeouts is None or argv[3] in self.timeouts):
            self.runner.calls.append(list(argv))
            self.unknown.append(argv[3])
            self.limits.append(timeout_s)
            raise subprocess.TimeoutExpired("provision", timeout_s)
        if "status --json" in joined:
            self.runner.calls.append(list(argv))
            rows = [instance(f"i-{job}", job, AT) for job in self.listed]
            return fake_completed(json.dumps(inventory(*rows)))
        status = re.search(r"/(klt-sim-[\w-]+)/status\.json", joined)
        if status and status[1] in self.unknown:
            self.runner.calls.append(list(argv))
            state = self.states.get(status[1])
            if state is None:
                if status[1] in self.listed:
                    self.states[status[1]] = "done"
                return _UNREADABLE
            return fake_completed(_status(state, job_id=status[1]))
        return self.forward(argv, timeout_s)

    def launched(self):
        return sorted(
            argv[3] for argv in self.runner.argvs_matching("launch --job", "--apply")
        )


def _folder(tmp_path, bucket):
    """The request's directory, its name holding a space, with the fleet's job
    store beside the provision script as ``--cancel`` requires."""
    folder = tmp_path / "my runs"
    folder.mkdir()
    (folder / "batch-fleet.env").write_text(
        f"BATCH_JOB_BUCKET={bucket}\nBATCH_JOBS_PREFIX=jobs\n"
    )
    return folder


def _corner_run(tmp_path, monkeypatch, temperatures, hosts, timeouts=None):
    runner, _ = _split_runner(monkeypatch)
    _grade_shard_reports(runner, monkeypatch)
    cloud = _Cloud(monkeypatch, runner, timeouts)
    folder = _folder(tmp_path, FAKE_BUCKET)
    _write_body(folder)
    request = _batch_request(
        folder,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": temperatures},
        measurements=[_SET_MEASUREMENT],
        remote={"hosts": hosts},
    )
    return cloud, _write_request(folder, request)


def _deck_run(tmp_path, monkeypatch, count):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    cloud = _Cloud(monkeypatch, runner)
    folder = _folder(tmp_path, "fake-bucket")
    request = _request(folder, count=count, max_units_per_job=1)
    return cloud, _write_request(folder, request)


def _name_jobs(monkeypatch):
    names = iter(["klt-sim-first", "klt-sim-second", "klt-sim-third"])
    monkeypatch.setattr(sb, "new_job_id", lambda: next(names))


def _args(path, out):
    flags = ["--wait-for-capacity", "600", "--format", "json"]
    return ["sim", str(path), "-o", str(out), *flags]


def _shards(out):
    return json.loads((out / sb.BATCH_SHARDS_FILENAME).read_text())["shards"]


def _unconfirmed_rows(out):
    """The map's ``launching`` rows as the report lists them."""
    return [
        {"index": row["index"], "job_id": row["job_id"]}
        for row in _shards(out)
        if row["state"] == "launching"
    ]


def _advice(err):
    """The recovery notice: its opening line, one line per job, the last."""
    lines = err.splitlines()
    (start,) = [n for n, line in enumerate(lines) if "unconfirmed paid launch" in line]
    assert all(line.startswith("klt sim: notice: ") for line in lines[start:])
    return lines[start:]


def _commands(line):
    return re.findall(r"`([^`]+)`", line)


@pytest.mark.parametrize("kind", ["corners", "decks"])
def test_every_unconfirmed_job_gets_its_status_and_cancel_commands(
    tmp_path, monkeypatch, capsys, kind
):
    if kind == "corners":
        cloud, path = _corner_run(tmp_path, monkeypatch, [0, 1, 2, 3, 4, 5], 6)
    else:
        cloud, path = _deck_run(tmp_path, monkeypatch, 6)
    out = tmp_path / "out dir"

    assert main(_args(path, out)) == 4

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    rows = _shards(out)
    jobs = [row["job_id"] for row in rows]
    assert len(set(jobs)) == 6
    assert all(
        (row["state"], row["launch_outcome_unknown"]) == ("launching", True)
        for row in rows
    )
    # One paid attempt per job under the default limit, and nothing cancelled.
    assert sorted(cloud.unknown) == sorted(jobs) == cloud.launched()
    assert cloud.limits == [900.0] * 6
    assert not cloud.runner.argvs_matching("cancel")
    units = report["corners" if kind == "corners" else "units"]
    code = "lost_shard" if kind == "corners" else "batch_launch_unknown"
    assert [unit["diagnostics"][0]["code"] for unit in units] == [code] * 6
    assert report["environment"]["remote"]["unconfirmed_launches"] == [
        {"index": index, "job_id": job} for index, job in enumerate(jobs)
    ]

    head, *per_job, tail = _advice(captured.err)
    assert head.startswith(
        "klt sim: notice: 6 batch job(s) of this run have an unconfirmed paid launch"
    )
    assert "Each may still start" in head
    assert "neither cancelled it nor launched it again" in head
    assert "checks each recorded job again" in head
    assert "--resume submits nothing in its place" in head
    request = shlex.quote(str(path))
    assert request != str(path)  # the space in the path needs quoting
    assert [_commands(line) for line in per_job] == [
        [
            f"klt sim {request} --job-status {job}",
            f"klt sim {request} --cancel {job}",
        ]
        for job in jobs
    ]
    assert "KLT_BATCH_MAX_LAUNCHES=1" in tail
    assert "one klt process runs at once" in tail
    assert "the members of one --batch-set share it" in tail
    assert "separate klt processes each have their own" in tail
    assert (
        "does not show that this host was short of CPU or that the fleet refused"
        in tail
    )

    # The commands run as printed, against the fleet the request names.
    job = jobs[2]
    status, cancel = (shlex.split(command) for command in _commands(per_job[2]))
    cloud.states[job] = "running"
    assert main([*status[1:], "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "running"
    cloud.runner.queue(
        f"cancel {job}",
        fake_completed(f"cancelled job {job}: 1 instance(s) terminated\n"),
    )
    assert main([*cancel[1:], "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["job_id"] == job
    (argv,) = cloud.runner.argvs_matching("cancel", "--apply")
    assert argv[1:4] == ["cancel", job, "--apply"]
    assert os.path.dirname(argv[0]) == str(path.parent)  # the request's own fleet


def test_one_unconfirmed_shard_is_advised_once_and_resume_keeps_its_job(
    tmp_path, monkeypatch, capsys
):
    _name_jobs(monkeypatch)
    cloud, path = _corner_run(
        tmp_path, monkeypatch, [0, 1, 2, 3], 2, timeouts={"klt-sim-second"}
    )
    out = tmp_path / "out dir"
    args = _args(path, out)

    assert main(args) == 4

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    # The sibling's result is kept, and only the affected job is named.
    assert {row["job_id"]: row["state"] for row in _shards(out)} == {
        "klt-sim-first": "collected",
        "klt-sim-second": "launching",
    }
    statuses = [corner["status"] for corner in report["corners"]]
    assert sorted(statuses) == ["error", "error", "pass", "pass"]
    (listed,) = report["environment"]["remote"]["unconfirmed_launches"]
    assert listed["job_id"] == "klt-sim-second"
    assert [listed] == _unconfirmed_rows(out)
    head, job_line, _ = _advice(captured.err)
    assert head.startswith("klt sim: notice: 1 batch job(s) of this run")
    assert "--cancel klt-sim-second`: that cancels this job only" in job_line
    # One cancel command in all: none for the sibling, none for the whole map.
    assert captured.err.count("--cancel") == 1
    assert not cloud.runner.argvs_matching("cancel")

    # --resume checks the recorded job and launches nothing in its place.
    assert main([*args, "--resume"]) == 4
    captured = capsys.readouterr()
    remote = json.loads(captured.out)["environment"]["remote"]
    # The resume planned the unfinished units again: the row keeps its job ID.
    assert remote["unconfirmed_launches"] == _unconfirmed_rows(out)
    assert [job["job_id"] for job in remote["unconfirmed_launches"]] == [
        "klt-sim-second"
    ]
    assert _commands(_advice(captured.err)[1]) == _commands(job_line)
    assert cloud.launched() == ["klt-sim-first", "klt-sim-second"]

    # Once the job is seen to have run, --resume collects it under its own ID.
    cloud.states["klt-sim-second"] = "done"
    assert main([*args, "--resume"]) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["passed"] == 4
    assert "unconfirmed_launches" not in report["environment"]["remote"]
    assert "unconfirmed paid launch" not in captured.err
    assert cloud.launched() == ["klt-sim-first", "klt-sim-second"]


@pytest.mark.parametrize("source", ["status", "inventory"])
def test_a_confirmed_timeout_is_collected_without_the_advice(
    tmp_path, monkeypatch, capsys, source
):
    _name_jobs(monkeypatch)
    cloud, path = _corner_run(
        tmp_path, monkeypatch, [0, 1, 2, 3], 2, timeouts={"klt-sim-second"}
    )
    if source == "status":
        cloud.states["klt-sim-second"] = "done"
    else:
        cloud.listed = ["klt-sim-second"]

    assert main(_args(path, tmp_path / "out dir")) == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["passed"] == 4
    assert "unconfirmed_launches" not in report["environment"]["remote"]
    assert "unconfirmed paid launch" not in captured.err
    assert "KLT_BATCH_MAX_LAUNCHES" not in captured.err
    assert cloud.unknown == ["klt-sim-second"]
    assert cloud.launched() == ["klt-sim-first", "klt-sim-second"]


def test_a_map_resume_refuses_is_continued_with_attach(tmp_path, monkeypatch, capsys):
    """``--resume`` refuses the map of a deck the worker partly reads for itself
    (#12042): the advice then names the attach, which never replaces a job."""
    runner, _ = _split_runner(monkeypatch)
    cloud = _Cloud(monkeypatch, runner)
    body = _write_body(tmp_path)
    body.write_text(body.read_text() + '.include "$PDK_ROOT/r.inc"\n')
    request = _batch_request(
        tmp_path,
        models={"pdk": "sky130A", "pdk_root": "/runner/only/pdks"},
        corners={"temperature_c": [0, 1, 2, 3]},
    )
    path = _write_request(tmp_path, request)
    out = tmp_path / "out"

    assert main([*_args(path, out), "--hosts", "2"]) == 4

    captured = capsys.readouterr()
    remote = json.loads(captured.out)["environment"]["remote"]
    assert remote["recovery_action"] == "attach_shard_map"
    assert remote["unconfirmed_launches"] == _unconfirmed_rows(out)
    assert len(cloud.unknown) == len(remote["unconfirmed_launches"]) == 2
    head, *per_job, tail = _advice(captured.err)
    assert "--resume refuses this run's shard map" in head
    assert "never submits a job in its place" in head
    assert "--resume submits" not in head + tail
    assert "--attach submits nothing for them" in tail
    assert [line.count("--cancel") for line in per_job] == [1, 1]


def test_text_output_carries_the_advice_with_control_characters_escaped(
    tmp_path, monkeypatch, capsys
):
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    _Cloud(monkeypatch, runner)
    folder = tmp_path / "a\x1bb"
    folder.mkdir()
    request = _request(folder, count=2, max_units_per_job=1)
    path = _write_request(folder, request)
    out = tmp_path / "out"

    assert main(["sim", str(path), "-o", str(out), "--format", "text"]) == 4

    captured = capsys.readouterr()
    _, *per_job, _ = _advice(captured.err)
    assert [line.count("a\\x1bb") for line in per_job] == [2, 2]
    assert "\x1b" not in captured.err
    assert [
        f"--cancel {row['job_id']}" in line
        for row, line in zip(_shards(out), per_job, strict=True)
    ] == [True, True]


def test_a_batch_set_member_lists_the_jobs_and_prints_no_second_notice(
    tmp_path, monkeypatch, capsys
):
    """The set names each uncollected job itself, with no cancel for one whose
    launch may have landed."""
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    _Cloud(monkeypatch, runner)
    request = _request(tmp_path, count=2, max_units_per_job=1)
    path = _write_request(tmp_path, request)
    out = tmp_path / "out"
    args = ["sim", "--batch-set", str(path), "-o", str(out), "--format", "json"]

    assert main([*args, "--wait-for-capacity", "0"]) == 4

    captured = capsys.readouterr()
    (member,) = json.loads(captured.out)["requests"]
    with open(member["report"]) as handle:
        remote = json.load(handle)["environment"]["remote"]
    rows = _shards(out / path.stem)
    assert [job["job_id"] for job in remote["unconfirmed_launches"]] == [
        row["job_id"] for row in rows
    ]
    assert "unconfirmed paid launch" not in captured.err
    assert "--cancel" not in captured.err


def test_a_map_without_an_unconfirmed_launch_adds_nothing():
    environment = {"capacity": "spot"}
    assert sim_batch_unconfirmed.unconfirmed_fields(None) == {}
    assert sim_batch_unconfirmed.resumable(environment, None) is environment
    rows = {
        "0": {"index": 0, "job_id": "klt-sim-a", "state": "launched"},
        # A launch in doubt only while its command runs: no timeout recorded.
        "1": {"index": 1, "job_id": "klt-sim-b", "state": "launching"},
    }
    manifest = sb._ShardManifest("unused", "fingerprint", 2, prior=rows)
    assert sim_batch_unconfirmed.resumable(environment, manifest) is environment

    rows["1"]["launch_outcome_unknown"] = True
    listed = {"unconfirmed_launches": [{"index": 1, "job_id": "klt-sim-b"}]}
    assert sim_batch_unconfirmed.resumable(None, manifest) == listed
    assert sim_batch_unconfirmed.resumable(environment, manifest) == {
        **environment,
        **listed,
    }


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"environment": None},
        {"environment": {"remote": None}},
        {"environment": {"remote": {"unconfirmed_launches": "klt-sim-a"}}},
        {"environment": {"remote": {"unconfirmed_launches": [None, {"index": 0}]}}},
    ],
)
def test_a_report_that_names_no_job_prints_nothing(capsys, report):
    sim_batch_unconfirmed.announce_unconfirmed(report, "request.json")
    assert capsys.readouterr().err == ""


def test_commands_quote_the_request_path_for_a_shell():
    request = "my runs/it's here.json"
    job = {"index": 3, "job_id": "klt-sim-a"}
    _, line, _ = sim_batch_unconfirmed.recovery_lines(request, [job])
    assert "batch job klt-sim-a (shard 3)" in line
    assert [shlex.split(command) for command in _commands(line)] == [
        ["klt", "sim", request, "--job-status", "klt-sim-a"],
        ["klt", "sim", request, "--cancel", "klt-sim-a"],
    ]

"""Fixtures for the batch instance-memory assessment tests (issue #8457).

The fleet's ``admission`` document and the EC2 memory table are shaped after
the maintainer's evidence in #8357: six admitted types, two at 32,768 MiB and
four at 65,536 MiB. Every helper feeds a ``_FakeRunner``
(``tests/test_sim_batch.py``), so no test reaches the real ``aws`` CLI, 2am's
provision script, or the network.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from helpers.batch_owner_fakes import FakeRecords
from helpers.subprocess_fakes import fake_completed, read_job_contract

OBSERVED_AT = "2026-12-01T14:00:00Z"
BUCKET = "fake-batch-jobs-000000000000"
#: The maintainer's #8357 evidence: two 32 GiB types, four 64 GiB types.
MEMORY = {
    "c7i.4xlarge": 32768,
    "c7i.8xlarge": 65536,
    "c6i.4xlarge": 32768,
    "c6i.8xlarge": 65536,
    "m7i.4xlarge": 65536,
    "m6i.4xlarge": 65536,
}
TYPES = list(MEMORY)
MEMORY_QUERY = "InstanceTypes[].{Type:InstanceType,Memory:MemoryInfo.SizeInMiB}"
#: Fragments of the messages the tests pin, spelled once.
DEMAND_40960 = (
    "batch memory demand 40960 MiB (options.mem_per_worker_mb 5120 MiB "
    "x 8 worker(s), from options.max_workers)"
)
DEMAND_70000 = (
    "batch memory demand 70000 MiB (options.mem_per_worker_mb 70000 MiB "
    "x 1 worker(s), from options.max_workers)"
)
DEMAND_80000 = (
    "batch memory demand 80000 MiB (options.mem_per_worker_mb 20000 MiB "
    "x 4 worker(s), from options.max_workers)"
)
DEMAND_70000_LOWER_BOUND = (
    "(options.mem_per_worker_mb 70000 MiB x 1 worker(s), options.max_workers "
    "unset: one worker, the lower bound)"
)
ADMITTED_SIX = (
    "6 instance types the fleet admits for this job (32768 to 65536 MiB "
    "installed, largest c7i.8xlarge at 65536 MiB)"
)
CAPACITY_REASON = (
    "1 instance(s) already running + 1 requested exceeds "
    "BATCH_MAX_CONCURRENT_INSTANCES=M"
)
AWS_DENIED = (
    "An error occurred (UnauthorizedOperation) when calling the "
    "DescribeInstanceTypes operation: denied"
)
INVALID_LOOKUP = "invalid ec2 describe-instance-types output"


def admission(*, status="admitted", reason=None, types=TYPES) -> str:
    """One ``batch-fleet-provision.sh admission`` document."""
    return json.dumps(
        {
            "status": status,
            "reason": reason,
            "instance_types": [{"type": t, "vcpu": 16} for t in types],
            "configured_types": TYPES,
            "image_profile": "sim",
            "capacity": "spot",
            "instances": 1,
            "observed_at": OBSERVED_AT,
        }
    )


def memory_rows(table=MEMORY) -> str:
    """The ``describe-instance-types --query`` answer for every type."""
    return json.dumps([{"Type": t, "Memory": m} for t, m in table.items()])


ADMITTED_DOCUMENT = admission()
ALL_MEMORY_ROWS = memory_rows()


def fleet(
    runner,
    *,
    admission_document=ADMITTED_DOCUMENT,
    exit_code=0,
    stderr="",
    rows=ALL_MEMORY_ROWS,
):
    """Answer the assessment's two reads: the admission document (exit
    ``exit_code``) and the EC2 memory table."""
    runner.queue(
        "admission",
        fake_completed(admission_document, returncode=exit_code, stderr=stderr),
    )
    runner.queue("describe-instance-types", fake_completed(rows))


def read_kinds(runner):
    """The fleet/EC2 reads in call order, as ``admission`` / ``ec2``."""
    kinds = []
    for argv in runner.calls:
        if "admission" in argv:
            kinds.append("admission")
        elif "describe-instance-types" in argv:
            kinds.append("ec2")
    return kinds


def s3_calls(runner):
    return [argv for argv in runner.calls if "s3" in argv]


def deck_fleet_read(argv, specs):
    """Answer admission and EC2 reads before the fake worker reads its job."""
    if len(argv) > 1 and argv[1] == "admission":
        return fake_completed(ADMITTED_DOCUMENT)
    if "describe-instance-types" in argv:
        return fake_completed(ALL_MEMORY_ROWS)
    return read_job_contract(argv, specs)


def _status_read(fleet, job_id):
    """One ``status.json`` read: the state the fleet's poll would see, absent
    for a job it never got."""
    from klayout_tools import sim_batch as sb

    if job_id not in fleet.specs:
        return fake_completed(returncode=1, stderr="NoSuchKey")
    try:
        status = fleet.poll(None, job_id)
    except sb.BatchJobInterrupted:
        status = {"state": "interrupted"}
    except sb.BatchPollTimeout as exc:
        if exc.last_state is None:
            return fake_completed(returncode=1, stderr="NoSuchKey")
        status = {"state": exc.last_state}
    return fake_completed(json.dumps(status))


def _inputs_read(fleet, job_id, local_dir):
    """A download of the ``inputs/`` a job uploaded. A job that has none
    leaves the directory empty and still succeeds, as the real CLI does."""
    spec = fleet.specs.get(job_id)
    for item in spec.inputs if spec else ():
        content = item.content
        if item.local_path is not None:
            content = Path(item.local_path).read_text(encoding="utf-8")
        (Path(local_dir) / item.name).write_text(content, encoding="utf-8")
    return fake_completed()


def install_fake_batch(monkeypatch, fleet):
    from klayout_tools import sim_batch as sb

    def submit(config, job_id, spec, **kwargs):
        with sb.sim_batch_observer.publication(job_id):
            fleet.submit(config, job_id, spec, **kwargs)

    def run(argv, _timeout_s):
        if str(argv[-2]).endswith("/status.json"):
            return _status_read(fleet, argv[-2].split("/")[-2])
        if str(argv[-2]).endswith("/outputs/runner_identity.json"):
            assert argv[-4:-2] == ["s3", "cp"] and argv[-1] == "-"
            return fake_completed(returncode=1, stderr="NoSuchKey")
        if "--recursive" in argv:
            source, local_dir = argv[argv.index("cp") + 1 :][:2]
            assert source.endswith("/inputs/")
            return _inputs_read(fleet, source.split("/")[-3], local_dir)
        if argv[1:3] == ["status", "--json"]:  # a missing job: nothing listed
            empty = '{"queue_depth": 0, "instances": []}'
            return subprocess.CompletedProcess(argv, 0, empty, "")
        return deck_fleet_read(argv, fleet.specs)

    monkeypatch.setattr(sb, "_run_subprocess", FakeRecords(run))
    monkeypatch.setattr(sb, "submit_job", submit)
    monkeypatch.setattr(sb, "launch_job", fleet.launch)
    monkeypatch.setattr(sb, "poll_status", fleet.poll)
    monkeypatch.setattr(sb, "collect_outputs", fleet.collect)
    return fleet


def stub_job_exists(monkeypatch, found):
    """Replace ``sim_batch.job_exists`` with ``found(job_id)`` under the real
    signature. Stub it through here: a re-attach forwards ``runner=`` (issue
    #10605), which a narrower ``lambda config, job_id:`` rejects."""
    from klayout_tools import sim_batch as sb

    def job_exists(config, job_id, *, runner=None):
        return found(job_id)

    monkeypatch.setattr(sb, "job_exists", job_exists)


CLIENT_TIMESTAMP_FIELDS = (
    "client_submitted_at",
    "client_launched_at",
    "client_status_terminal_at",
    "client_collected_at",
)


def assert_reattached_shards(original, attached):
    """The same shard facts, with fresh observations from the attaching client."""
    for before, after in zip(original, attached, strict=True):
        expected = before["remote"].copy()
        if "client_submitted_at" in expected:
            expected.update(client_submitted_at=None, client_launched_at=None)
            for key in ("client_status_terminal_at", "client_collected_at"):
                if expected[key] is not None:
                    assert isinstance(after["remote"][key], str)
                    expected[key] = after["remote"][key]
        assert after == {**before, "remote": expected}

"""The fleet's launch and completion ledger, for a faked batch transport
(issue #12524).

The bodies are the fleet's current record format: what ``report_record`` in
``2AMLogic/2am`` ``infra/aws/batch-fleet-provision.sh`` writes for a launch
(``start-<stamp>.json``, as amended once the fleet request returns) and for a
completion closed by ``reconcile`` (``end-start-<stamp>.json``). Every
identifying field a real record carries is here too -- instance, image,
region -- so a test can show that none of them reaches a report.
"""

from __future__ import annotations

import fnmatch
import os
import subprocess
from collections import defaultdict
from collections.abc import Callable

#: Identifiers a real record carries and a report must not.
INSTANCE_ID = "i-0a1b2c3d4e5f60718"
AMI_ID = "ami-0fedcba9876543210"
SWEEP_ID = "step-builder-fixture"
PRIVATE_VALUES = (INSTANCE_ID, AMI_ID, SWEEP_ID)

_HEAD = """{{
  "record_type": "ephemeral_compute",
  "event": "{event}",
  "job_id": "{job_id}",
  "fleet": "batch-runner",
  "component": "eda-batch-job",
  "region": "us-east-1",
  "instance_id": "{instance_id}",
  "ami_id": "{ami_id}",
  "spot": true,"""

_TAIL = """
  "cores_per_job": "1",
  "daily_budget_usd": "500",
  "emitted_at": "{emitted_at}",
  "emitted_by": "batch-fleet-provision.sh (2am#363)"
}}
"""


def _record(event: str, job_id: str, emitted_at: str, extras: list[str]) -> str:
    head = _HEAD.format(
        event=event, job_id=job_id, instance_id=INSTANCE_ID, ami_id=AMI_ID
    )
    body = "".join(f"\n  {extra}," for extra in extras)
    return head + body + _TAIL.format(emitted_at=emitted_at)


def start_record(job_id: str, stamp: str, *, instances: int | None = 1) -> str:
    """A launch record, amended with the instance the fleet returned."""
    extras = [] if instances is None else [f'"instances": {instances}']
    extras += [
        '"capacity": "spot"',
        '"instance_type": "c7i.2xlarge"',
        f'"sweep_id": "{SWEEP_ID}"',
    ]
    return _record("start", job_id, stamp, extras)


def end_record(
    job_id: str,
    stamp: str,
    *,
    wall: int | None = None,
    cost: str | None = None,
    outcome: str = "pass",
) -> str:
    """The completion record of the launch at ``stamp``. ``cost`` is the
    fleet's own ``%.4f`` text, written as a JSON number; ``None`` omits the
    field, as the fleet does for a span it could not price."""
    extras = [f'"ended_at": "{stamp}"', '"capacity": "spot"']
    if wall is not None:
        extras.append(f'"wall_clock_sec": {wall}')
    if cost is not None:
        extras.append(f'"estimated_cost_usd": {cost}')
    extras += ['"instance_type": "c7i.2xlarge"', f'"outcome": "{outcome}"']
    if outcome in ("pass", "fail"):
        extras += ['"exit_code": 0', '"cpu_busy_fraction": 0.93']
    return _record("end", job_id, "2027-01-01T06:00:00Z", extras)


class FleetLedger:
    """``<records>/<job-id>/`` in memory, answering the one read a report
    makes of each job's ledger."""

    def __init__(self) -> None:
        self.objects: dict[str, dict[str, str]] = defaultdict(dict)
        #: Job ids in the order their ledgers were read.
        self.reads: list[str] = []
        #: What a read of a job answers instead: a completed process, or an
        #: exception to raise.
        self.answers: dict[str, object] = {}
        #: Called with a job id the first time its ledger is read, to write
        #: the records of a job whose id the run chose.
        self.populate: Callable[[str], None] | None = None
        self._launches: dict[str, int] = defaultdict(int)

    def put(self, job_id: str, name: str, body: str) -> None:
        self.objects[job_id][name] = body

    def launch(
        self,
        job_id: str,
        *,
        wall: int | None = None,
        cost: str | None = None,
        outcome: str = "pass",
        closed: bool = True,
        instances: int | None = 1,
    ) -> str:
        """Record one launch of ``job_id`` and, when ``closed``, its
        completion; return the launch's stamp."""
        minute = self._launches[job_id]
        self._launches[job_id] += 1
        stamp = f"2027-01-01T00:{minute:02d}:00Z"
        self.put(
            job_id,
            f"start-{stamp}.json",
            start_record(job_id, stamp, instances=instances),
        )
        if closed:
            self.put(
                job_id,
                f"end-start-{stamp}.json",
                end_record(job_id, stamp, wall=wall, cost=cost, outcome=outcome),
            )
        return stamp

    @staticmethod
    def job_of(argv: list[str]) -> str | None:
        """The job whose ledger ``argv`` reads; ``None`` for any other call."""
        if "cp" not in argv or "--recursive" not in argv:
            return None
        source = argv[argv.index("cp") + 1]
        _, found, rest = source.partition("/_records/")
        return rest.strip("/") if found else None

    def read(self, argv: list[str]) -> subprocess.CompletedProcess:
        job_id = self.job_of(argv)
        assert job_id is not None
        self.reads.append(job_id)
        if self.populate is not None and job_id not in self.objects:
            self.populate(job_id)
        answer = self.answers.get(job_id)
        if isinstance(answer, BaseException):
            raise answer
        if answer is not None:
            return answer  # type: ignore[return-value]
        destination = argv[argv.index("cp") + 2]
        patterns = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--include"]
        for name, body in self.objects.get(job_id, {}).items():
            if any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns):
                with open(
                    os.path.join(destination, name),
                    "w",
                    encoding="utf-8",
                    errors="surrogateescape",
                ) as handle:
                    handle.write(body)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def serving(self, runner: Callable) -> Callable:
        """``runner`` with every ledger read answered from here."""

        def run(argv, timeout_s):
            if self.job_of(argv) is not None:
                return self.read(argv)
            return runner(argv, timeout_s)

        return run

"""A fake batch fleet that knows which launches were paid for (issue #10567).

Its jobs publish ``status.json`` only once launched, so a launch that never
happened reads as one, and its inventory lists the instances still booting.
"""

from __future__ import annotations

import json

from helpers.subprocess_fakes import fake_completed
from test_sim_batch import _FakeRunner, _sim_report, _status
from test_sim_batch_fleet_status import EARLY, instance, inventory


class PaidFleet(_FakeRunner):
    """A fleet that remembers which jobs an instance was paid for."""

    def __init__(self, corner_id: str) -> None:
        super().__init__()
        self.default = fake_completed(_status("done"))
        self.outputs = {"report.json": _sim_report(corner_ids=(corner_id,))}
        #: Job ids in launch order: one entry per paid launch.
        self.paid: list[str] = []
        #: What the next launches do instead: a completed process, an
        #: exception, or ``("paid", exception)`` once the fleet took it.
        self.launch_outcomes: list[object] = []
        #: Paid jobs whose instance is still booting: listed, no status yet.
        self.booting: set[str] = set()
        #: Jobs with a status whose instance is still up, so still listed.
        #: ``None`` stands for an instance without a job tag.
        self.up: set[str | None] = set()
        #: What the next ``status.json`` reads do instead: a completed process
        #: or an exception. ``None`` lets one through.
        self.status_reads: list[object] = []
        #: Jobs whose ``job.json`` the bucket no longer has.
        self.expired: set[str] = set()
        self.inventory_readable = True
        #: Called with the job id as each launch command arrives.
        self.on_launch = lambda job_id: None

    def __call__(self, argv, timeout_s):
        if argv[1:2] == ["launch"] and "--apply" in argv:
            self.calls.append(list(argv))
            return self._launch(argv[argv.index("--job") + 1])
        if argv[1:3] == ["status", "--json"]:
            self.calls.append(list(argv))
            return self._inventory()
        if "head-object" in argv and any(job in " ".join(argv) for job in self.expired):
            return fake_completed(
                "",
                returncode=255,
                stderr="An error occurred (404) when calling the HeadObject operation",
            )
        if argv[-1] == "-" and argv[-2].endswith("/status.json"):
            job_id = argv[-2].split("/")[-2]
            failure = self.status_reads.pop(0) if self.status_reads else None
            if failure is not None:
                self.calls.append(list(argv))
                if isinstance(failure, BaseException):
                    raise failure
                return failure
            if job_id not in self.paid or job_id in self.booting:
                self.calls.append(list(argv))
                return fake_completed("", returncode=1, stderr="404 Not Found")
        return super().__call__(argv, timeout_s)

    def _launch(self, job_id):
        self.on_launch(job_id)
        outcome = self.launch_outcomes.pop(0) if self.launch_outcomes else None
        paid = outcome is None
        if isinstance(outcome, tuple):
            paid, outcome = True, outcome[1]
        if paid:
            self.paid.append(job_id)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome or fake_completed(f"launched 1 instance(s) for job {job_id}\n")

    def _inventory(self):
        if not self.inventory_readable:
            return fake_completed("", returncode=1, stderr="error: throttled")
        listed = [*self.booting, *self.up]
        rows = [instance(f"i-{n}", job_id, EARLY) for n, job_id in enumerate(listed)]
        self.booting.clear()  # up by the time its status is read next
        return fake_completed(json.dumps(inventory(*rows)))

    @property
    def waited_s(self) -> float:
        """Time slept, less the milliseconds ``subprocess`` itself spins for."""
        return sum(seconds for seconds in self.sleeps if seconds >= 1.0)

    @property
    def submitted(self) -> set[str]:
        """Every job id whose ``job.json`` was uploaded (its object metadata,
        since #11675, follows the key on the command line)."""
        uploaded = []
        for argv in self.calls:
            keys = [arg for arg in argv if arg.endswith("/job.json")]
            if keys and "--only-show-errors" in argv:
                uploaded.append(keys[-1].split("/")[-2])
        return set(uploaded)

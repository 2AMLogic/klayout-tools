"""How a ``batch-service`` job is watched once its request is with the launch
service: the request read as the fleet's ``status.json``, the command-runner
seam :func:`klayout_tools.sim_batch._poll_and_collect` polls and collects
through.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from typing import TYPE_CHECKING, Any

from . import sim_probit_sigma, sim_report_rollup
from .sim_batch_contract import BatchError
from .sim_batch_failure import (
    BATCH_REPORT_INVALID_CODE,
    classify_collected_report,
    read_collected_report,
)
from .sim_batch_service_errors import (
    SERVICE_UNAVAILABLE_CODE,
    SERVICE_UNREACHABLE_CODE,
    ServiceError,
)
from .sim_batch_service_outcome import failed_by_its_own_exit, status_document
from .sim_batch_service_transfer import Transfers
from .sim_exit_reason import status_exit_code

if TYPE_CHECKING:
    from .sim_corner_point import CornerPoint

#: The ``klt sim`` exit code each completed report's own status stands for.
#: A passing report is absent: the harness marks a job ``failed`` on a
#: non-zero exit, which a pass does not explain.
_REPORT_EXIT_CODES = {"fail": 3, "error": 4, "inconclusive": 4, "not_checked": 4}


class _ServiceRunner:
    """The fleet reads :func:`sim_batch._poll_and_collect` makes, answered
    from the launch service instead of a subprocess.

    It takes the argv that function would hand the ``aws`` CLI and serves
    the two it sends -- the ``status.json`` read and the recursive
    ``outputs/`` copy. Anything else is refused: this backend has no other
    fleet command to run.

    What ended, and how, is :mod:`klayout_tools.sim_batch_service_outcome`'s to
    say. The mirrored status says only ``state``, and the fleet marks a job
    ``failed`` on any non-zero exit -- including a sweep that ran to the end
    and found a failing corner. So for a ``failed`` job with no exit code the
    outputs are fetched first, and a complete report among them says which
    ``klt sim`` exit it was."""

    def __init__(self, transfers: Transfers, document: dict[str, Any]) -> None:
        self._transfers = transfers
        self._outputs: tempfile.TemporaryDirectory[str] | None = None
        #: The transfer failure that kept the outputs from being read. The
        #: shared collector reads a failed job's outputs only to explain it
        #: and carries on without them, so its caller has to check this.
        self.unread: ServiceError | None = None
        self._inferred_from: str | None = None
        self.invalid_report = False
        self.last = document

    def close(self) -> None:
        """Remove the outputs fetched to read a failed job's result."""
        if self._outputs is not None:
            self._outputs.cleanup()
            self._outputs = None

    def _fetch(self) -> str:
        """The directory holding the job's outputs, fetched at most once."""
        if self.unread is not None:
            raise self.unread
        if self._outputs is None:
            self._outputs = tempfile.TemporaryDirectory(prefix="klt-batch-service-")
            try:
                self._transfers.download_outputs(self._outputs.name)
            except ServiceError as exc:
                self.close()
                self.unread = exc
                raise
        return self._outputs.name

    def _with_result(self, status: dict[str, Any]) -> dict[str, Any]:
        """``status`` with the exit code its job's own report stands for, when
        the service closed the request on that job's failure. The collector
        checks the exact units of these reports just as for a passing job."""
        if (
            not failed_by_its_own_exit(self.last)
            or status_exit_code(status) is not None
        ):
            return status
        outputs = self._fetch()
        try:
            report = read_collected_report(outputs)
        except BatchError as exc:
            self.invalid_report = exc.code == BATCH_REPORT_INVALID_CODE
            return status
        kind, _ = classify_collected_report(report)
        if kind != "report":
            self.invalid_report = kind == "unusable"
            return status
        verdict = str(report.get("status"))
        code = _REPORT_EXIT_CODES.get(verdict)
        if code is None:
            self.invalid_report = True
            return status
        self._inferred_from = verdict
        return {**status, "exit_code": str(code)}

    def check_result(
        self,
        corners: list[dict[str, Any]],
        points: list[CornerPoint],
        specs: list[dict[str, Any]],
        *,
        capture_only: bool,
        stats: dict[str, Any] | None,
    ) -> None:
        """Verify a job before its rows can contribute to the merged result.

        The normal rollup takes the first measurement of each name. Ambiguous
        rows must never reach it. An inferred nonzero exit also needs evidence
        in this job's own results, including any population-wide checks.
        """
        for row in corners:
            names = [m["name"].lower() for m in row["measurements"]]
            if len(set(names)) != len(names):
                raise BatchError(
                    "the batch report repeats a measurement in one corner",
                    code=BATCH_REPORT_INVALID_CODE,
                )
        if self._inferred_from is None:
            return
        measurements = sim_report_rollup.rollup_measurements(specs, corners, stats)
        grid = sim_probit_sigma.rollup(stats, points, corners)
        coverage = sim_report_rollup.build_coverage(
            measurements, corners, capture_only=capture_only, grid_stats=grid
        )
        grade = sim_report_rollup.grade_corners(corners, measurements + grid, coverage)
        if grade["status"] != self._inferred_from:
            raise BatchError(
                "the collected results do not explain the failed job's verdict",
                code=BATCH_REPORT_INVALID_CODE,
            )

    def __call__(
        self, argv: list[str], timeout_s: float
    ) -> subprocess.CompletedProcess[str]:
        del timeout_s
        copy = argv.index("cp") if "cp" in argv else None
        operands = argv[copy + 1 : copy + 3] if copy is not None else []
        if len(operands) == 2 and operands[0].endswith("/status.json"):
            return self._status(argv)
        if len(operands) == 2 and operands[0].endswith("/outputs/"):
            shutil.copytree(self._fetch(), operands[1], dirs_exist_ok=True)
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise BatchError("backend 'batch-service' cannot run this fleet command")

    def _status(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            self.last = self._transfers.read()
        except ServiceError as exc:
            if exc.code in (SERVICE_UNREACHABLE_CODE, SERVICE_UNAVAILABLE_CODE):
                # Unreadable this tick: the poll clock owns the wait.
                return subprocess.CompletedProcess(argv, 1, "", "")
            raise
        status = status_document(self.last)
        if status is None:
            return subprocess.CompletedProcess(argv, 1, "", "")
        if status.get("state") == "failed":
            status = self._with_result(status)
        return subprocess.CompletedProcess(argv, 0, json.dumps(status), "")

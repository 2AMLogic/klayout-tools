"""The runner/client ``klt`` version gate (#2851) and recovery preflight (#11251).

Split out of :mod:`klayout_tools.sim_batch` to keep that module under its
per-file size ratchet.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING, Any

from . import _warn, sim_batch_pdk
from .sim_batch_contract import BATCH_RUNNER_MISMATCH_CODE
from .sim_batch_contract_spec import _runner_gate_release
from .sim_batch_image import require_profile_carries_pdk, separate_image_profile
from .sim_errors import SimError
from .sim_remote import ShardResult, _lost_shard_corner

if TYPE_CHECKING:
    from .sim_batch import BatchConfig
    from .sim_corner_point import CornerPoint


@dataclass(frozen=True)
class RunnerGate:
    """Describe the operation the published runner checks can still stop."""

    prefix: str
    outcome: str
    verb: str
    action: str


SUBMISSION = RunnerGate(
    "backend 'batch' refused before submission",
    "the request was not submitted and no instance was launched",
    "submit",
    "submitting",
)
RECOVERY = RunnerGate(
    "backend 'batch' refused shard recovery before launch",
    "the shard was already submitted and no recovery instance was launched",
    "launch",
    "launching",
)


class RecoveryPreflight:
    """Check the request and the pointer once, when the first shard proves it
    needs a launch."""

    def __init__(
        self,
        request: dict[str, Any],
        config: BatchConfig,
        recovery_check: Callable[[], None] | None = None,
    ) -> None:
        self._request = request
        self._config = config
        self._recovery_check = recovery_check
        self._lock = Lock()
        self._checked = False
        self._error: SimError | None = None
        #: Set only once a shard that still needs its launch has been refused.
        self.refusal: SimError | None = None

    def admit(self, confirm_unstarted: Callable[[], None]) -> None:
        """Assess the request and then the pointer once, then probe this shard
        again: the read, or the wait for another shard's, outdates the earlier
        probe. A shard that started meanwhile leaves through
        ``confirm_unstarted`` to be collected, neither launched nor refused.
        A gated request with staged models (issue #11965), or a profile that
        lacks the PDK (issue #12105), is refused without a pointer read."""
        from .sim_batch import _check_published_runner

        with self._lock:
            if not self._checked:
                try:
                    if self._recovery_check is not None:
                        self._recovery_check()
                    sim_batch_pdk.require_gradable_launch(self._request)
                    require_profile_carries_pdk(self._request, RECOVERY.outcome)
                    _check_published_runner(self._request, self._config, RECOVERY)
                except SimError as exc:
                    self._error = exc
                self._checked = True
        confirm_unstarted()
        if self._error is not None:
            # Each such worker stops here. The fleet raises the original error
            # after the shard collector has joined the workers.
            self.refusal = self._error
            raise SimError(str(self._error), code=self._error.code)

    def raise_refusal(self) -> None:
        """Surface a request-level refusal after the collector joins the shards."""
        if self.refusal:
            raise self.refusal


#: For each :attr:`~klayout_tools.sim_batch_image.PointerRead.reason`, how
#: the pointer came to be unreadable and the remedy it leads with (issue
#: #11336). ``None`` is an ``unknown`` with no failed read behind it, so the
#: generic wording stands and with it the #9009 remedies.
_UNKNOWN_RUNNER_CAUSES: dict[str | None, tuple[str, str]] = {
    None: (
        "",
        "submit from a client of the runner's major.minor, or update the runner image",
    ),
    "timeout": (
        " because every attempt to read it timed out (a loaded client host "
        "is the usual cause)",
        "re-run the request once the client host is less loaded, or raise "
        "batch.image_pointer_timeout_s",
    ),
    "read_failed": (
        " because the read command failed (a non-zero exit or one that could "
        "not start; credential, profile and access errors included, so this "
        "is not proof that no pointer is published)",
        "check the submit profile, region and credentials, then re-run; or "
        "submit from a client of the runner's major.minor",
    ),
    "invalid": (
        " because the record it published is not a usable eda-batch-image/1 record",
        "update the runner image (which republishes the pointer), or submit "
        "from a client of the runner's major.minor",
    ),
}


def unknown_runner_warning(
    client: str, reason: str | None = None, *, timeout_s: float | None = None
) -> str | None:
    """The stderr line for an ``unknown`` published runner under
    ``runner_version_check: "enforce"`` (issue #9009): the client cannot
    compare versions before launch, so the rule the runner will apply is
    stated instead, with the client's major.minor named. The runner's
    version is unknown, so none is named for it.

    ``reason`` is :attr:`~klayout_tools.sim_batch_image.PointerRead.reason`
    of the read that found nothing (issue #11336): the line names that cause
    and leads with its own remedy -- a timed-out read is re-run (or given a
    larger ``timeout_s`` budget), a failed read command is a credentials
    or access problem to check, and only an invalid record points at the
    runner image. ``None`` keeps the generic wording.

    ``None`` when the client's own version has no major.minor: such a
    client cannot be pinned at all and the job command refuses it with its
    own error, whatever the runner runs.
    """
    release = _runner_gate_release(client)
    if release is None:
        return None
    cause, remedy = _UNKNOWN_RUNNER_CAUSES.get(reason, _UNKNOWN_RUNNER_CAUSES[None])
    if reason == "timeout" and timeout_s is not None:
        cause = (
            " because every attempt to read it timed out after "
            f"{timeout_s:g}s (a loaded client host is the usual cause)"
        )
        remedy += f" above {timeout_s:g}s"
    return (
        "klt sim: warning: the fleet runner's klt version could not be read "
        "from the published batch image pointer" + cause + ", so it cannot be "
        f"checked against this client (klt {client}) before launch; the "
        "runner-side gate requires the runner's klt major.minor to equal the "
        f"client's ({release}) and otherwise refuses the job with exit 87 "
        f"after the instance launches -- {remedy} (see docs/cli/sim.md)"
    )


def warn_unknown_runner(request: dict[str, Any], assessment: dict[str, Any]) -> None:
    """Warn once per request when the published runner's version is
    ``unknown`` under ``enforce``, then let the submission proceed as
    before: the runner-side preflight still decides on the job instance.

    Silent for a request whose PDK runs on a separate image profile: that
    is unknown by design (:func:`separate_image_profile`), the same silence
    as for ``match``, ``mismatch`` and under ``"warn"``.
    """
    if assessment["status"] != "unknown" or assessment["check"] != "enforce":
        return
    pdk = (request.get("models") or {}).get("pdk")
    if separate_image_profile(str(pdk) if pdk else None):
        return
    warning = unknown_runner_warning(
        assessment["client_klt_version"],
        assessment.get("reason"),
        timeout_s=assessment.get("pointer_timeout_s"),
    )
    if warning is not None:
        _warn.warn(warning)


def _enforce_published_runner_version(
    request: dict[str, Any], assessment: dict[str, Any], gate: RunnerGate = SUBMISSION
) -> None:
    """Refuse a known mismatch once per request under ``enforce``.

    Under ``warn`` the client warns and proceeds. An unknown runner under
    ``enforce`` also warns (#9009) and defers to the runner-side gate (#2719).
    """
    if assessment["status"] != "mismatch":
        warn_unknown_runner(request, assessment)
        return
    message = assessment["message"]
    if assessment["check"] == "enforce":
        raise SimError(
            f"{gate.prefix}: {message} -- {gate.outcome} (rebuild "
            "the runner image, use a client of the runner's major.minor, or "
            f'set request.batch.runner_version_check to "warn" to {gate.verb} '
            "anyway; see docs/cli/sim.md)",
            code=BATCH_RUNNER_MISMATCH_CODE,
        )
    _warn.warn(f"klt sim: warning: {message}; {gate.action} anyway")


class ShardHeldBack(Exception):
    """Dispatch stopped before the next submit or launch."""

    # launch_phase restores "submitted" if admission failed after "launching".
    not_launched = True


def held_back_corners(
    points: list[CornerPoint], measurements_spec: list[dict[str, Any]], reason: str
) -> list[dict[str, Any]]:
    rows = [_lost_shard_corner(point, measurements_spec, reason) for point in points]
    for row in rows:
        row["diagnostics"][0]["runner_code"] = BATCH_RUNNER_MISMATCH_CODE
    return rows


def newly_launched_version_refusal(result: ShardResult) -> str | None:
    """Return the confirmed refusal's remedy only for a launch by this client."""
    corners, _, remote = result
    if (
        not remote
        or not remote.get("client_launched_at")
        or remote.get("state") == "done"
    ):
        return None
    for corner in corners:
        for diagnostic in corner.get("diagnostics") or ():
            if (
                diagnostic.get("code") == "batch_job_failed"
                and diagnostic.get("runner_code") == BATCH_RUNNER_MISMATCH_CODE
            ):
                remedy = remote.get("runner_version_diagnostic") or {}
                return str(remedy.get("message") or diagnostic["message"])
    return None


class FleetVersionRefusal:
    """The first confirmed runner refusal in one synchronous shard dispatch."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._message: str | None = None

    def observe(self, index: int, result: ShardResult) -> None:
        remedy = newly_launched_version_refusal(result)
        remote = result[2]
        if remedy is None or remote is None:
            return
        with self._lock:
            if self._message is None:
                self._message = (
                    f"Held back after the runner refused shard {index} "
                    f"(job {remote['job_id']}). {remedy.rstrip('.')}. "
                    "Re-run with --resume using compatible client and runner versions."
                )

    @property
    def message(self) -> str | None:
        with self._lock:
            return self._message

    def admit(self, confirm_unstarted: Callable[[], None] | None = None) -> None:
        """This never waits, so the caller's probe holds and is not repeated."""
        message = self.message
        if message is not None:
            raise ShardHeldBack(message)

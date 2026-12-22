"""Launch-step failures of ``klt sim``'s ``batch`` backend.

How an exit of 2am's ``batch-fleet-provision.sh launch`` is classified, the
read-only launch report, and which refusals leave a submitted job safe to
launch again. The classification and the report moved here unchanged from
:mod:`klayout_tools.sim_batch_transport` (file-size ratchet); the reservation
refusal, its retry bound and the report's credential replay are issue #10485.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from . import remote_transport, sim_batch_transport
from .sim_batch_contract import (
    _BATCH_LAUNCH_TIMEOUT_S,
    BATCH_CONCURRENCY_CAP_CODE,
    BATCH_NO_CAPACITY_CODE,
    BatchError,
)
from .sim_batch_transport import (
    _RETRYABLE_LAUNCH_CODES,
    _TRANSIENT_CREDENTIAL_REASONS,
    BATCH_LAUNCH_CREDENTIALS_CODE,
    BATCH_RESERVATION_UNCONFIRMED_CODE,
    CREDENTIAL_RETRY_DELAYS,
    LAUNCH_LIMIT_EXHAUSTED,
    LAUNCH_LIMIT_UNSUPPORTED,
    BatchCredentialError,
    _classify_credential_reason,
    _run_checked,
)

if TYPE_CHECKING:
    from .sim_batch import BatchConfig


#: The fragment of 2am's ``batch-fleet-provision.sh launch`` refusal line
#: (``fail "no capacity in any of the N pools after K attempt(s) -- this is
#: the capacity-refusal case, ..."``) that identifies a Spot capacity refusal.
_CAPACITY_REFUSAL_MARKER = "no capacity in any of the"

#: The fragment of the same script's concurrency-cap refusal (``fail "N
#: instance(s) already running + K requested exceeds
#: BATCH_MAX_CONCURRENT_INSTANCES=M"``), checked before any launch record is
#: opened (issue #2917).
_CONCURRENCY_CAP_MARKER = "exceeds BATCH_MAX_CONCURRENT_INSTANCES"

#: The fragment of the same script's shared vCPU-budget refusal (``fail "N
#: vCPU already running + K instance(s) of up to M vCPU exceeds
#: BATCH_MAX_VCPU=V ... the spot quota is shared with ci-spot"``). Transient
#: shared-quota exhaustion, so it is classified with the Spot capacity refusal
#: (issue #4103).
_VCPU_BUDGET_MARKER = "exceeds BATCH_MAX_VCPU"

#: The launcher's own reservation refusal: its ``fail`` prints ``error: <text>``
#: on a line of its own and exits 1, and the reservation is written before any
#: fleet request. Only that line with that exit shows that the launch stopped
#: before asking for an instance. The same words as a warning, quoted inside a
#: later error, or beside any other exit (a signal included) leave the outcome
#: unknown, and a launch whose outcome is unknown is never made again.
_RESERVATION_REFUSAL_LINE = re.compile(
    r"^error: cannot confirm this launch's (?:vCPU )?reservation under "
    r"[^\n]*refusing to launch",
    re.MULTILINE,
)
_RESERVATION_REFUSAL_EXIT = 1

#: Re-launches of one job after unconfirmed reservations, per ``launch_job``
#: call. The script discards the failed write's own error, so the refusal
#: cannot tell a lookup that timed out from a write that will never be
#: allowed: the bound keeps the second kind from spending a long wait budget.
RESERVATION_RETRY_LIMIT = 3

#: What the refusal leaves out, appended to the error that ends the launch.
RESERVATION_HINT = (
    "The fleet does not report why that write failed. A timed-out EC2 instance "
    "metadata (IMDS) credential lookup on this host is a possible cause, as are "
    "S3 throttling and a denied write. Check host IMDS availability and "
    "consider raising AWS_METADATA_SERVICE_TIMEOUT or "
    "AWS_METADATA_SERVICE_NUM_ATTEMPTS (a launch sets both to 10 when unset). "
    "The refused launch requested no instance."
)


def _reservation_refused(stderr: str, returncode: int) -> bool:
    """Whether the launcher ended on its own reservation refusal, which is the
    only evidence that this launch requested no instance."""
    return returncode == _RESERVATION_REFUSAL_EXIT and bool(
        _RESERVATION_REFUSAL_LINE.search(stderr)
    )


def _classify_launch_failure(stderr: str, returncode: int) -> str | None:
    """Exit 76 is terminal. Known refusals keep their stderr-based codes,
    exit 75 covers temporary capacity refusals with unfamiliar wording, and
    identifiable credential/IMDS failures get :data:`BATCH_LAUNCH_CREDENTIALS_CODE`.

    An unconfirmed reservation is :data:`BATCH_RESERVATION_UNCONFIRMED_CODE`
    even beside a credential lookup that timed out, because the refusal itself
    places the stop before any fleet request. A permanent credential error
    beside it stays a credential failure: launching again cannot clear it.
    Reservation text that is not the launcher's own refusal
    (:func:`_reservation_refused`) gets no code of its own, so it is classified
    as it was before issue #10485 and is not launched again."""
    if returncode == 76:
        return LAUNCH_LIMIT_EXHAUSTED
    if _CAPACITY_REFUSAL_MARKER in stderr:
        return BATCH_NO_CAPACITY_CODE
    if _CONCURRENCY_CAP_MARKER in stderr:
        return BATCH_CONCURRENCY_CAP_CODE
    if _VCPU_BUDGET_MARKER in stderr or returncode == 75:
        return BATCH_NO_CAPACITY_CODE
    reason = _classify_credential_reason(stderr)
    if _reservation_refused(stderr, returncode) and (
        reason is None or reason in _TRANSIENT_CREDENTIAL_REASONS
    ):
        return BATCH_RESERVATION_UNCONFIRMED_CODE
    if reason is not None:
        return BATCH_LAUNCH_CREDENTIALS_CODE
    return None


def _verify_launch_limit(
    config: BatchConfig, argv: list[str], run: remote_transport.CommandRunner
) -> None:
    limit = config.max_launch_attempts
    if limit is None:
        return
    delays = iter(CREDENTIAL_RETRY_DELAYS)
    while True:
        try:
            report = _run_checked(
                run,
                argv,
                _BATCH_LAUNCH_TIMEOUT_S,
                "batch-fleet-provision.sh launch report",
                classify=_classify_launch_failure,
                redact=config.bucket,
            )
            break
        except (BatchError, UnicodeError) as exc:
            # The report launches nothing, so a lookup that timed out is replayed.
            transient = isinstance(exc, BatchCredentialError) and exc.transient
            delay = next(delays, None) if transient else None
            if delay is not None:
                sim_batch_transport.sleep(delay)
                continue
            if isinstance(exc, BatchError) and (
                exc.code in _RETRYABLE_LAUNCH_CODES
                or exc.code == BATCH_LAUNCH_CREDENTIALS_CODE
            ):
                raise
            raise BatchError(
                f"could not verify max_launch_attempts={limit}: {exc}",
                code=LAUNCH_LIMIT_UNSUPPORTED,
            ) from exc
    # The fleet can append a parenthesized explanation after the count.
    count = rf"launch attempts: [0-9]+ of {limit}(?: \(.*\))?"
    if not any(
        re.fullmatch(count, line.strip()) for line in (report.stdout or "").splitlines()
    ):
        raise BatchError(
            f"fleet launch report did not confirm max_launch_attempts={limit}",
            code=LAUNCH_LIMIT_UNSUPPORTED,
        )


class RefusalWait:
    """One ``launch_job`` call's wait for refusals that left its job unlaunched.

    A capacity refusal (:data:`_RETRYABLE_LAUNCH_CODES`) may be waited out for
    as long as ``config.capacity_wait_s`` allows. An unconfirmed reservation
    draws on the same budget and is also bound to
    :data:`RESERVATION_RETRY_LIMIT` re-launches. Any other failure, including
    a credential failure during the paid launch, ends the launch at once: it
    does not establish that the fleet requested nothing.
    """

    def __init__(
        self,
        config: BatchConfig,
        monotonic: Callable[[], float],
        on_phase: Callable[[str], None],
    ) -> None:
        self._budget_s = config.capacity_wait_s
        self._monotonic = monotonic
        self._on_phase = on_phase
        self._started = monotonic()
        self._unconfirmed = 0

    def remaining_s(self, exc: BatchError, attempts: int) -> float:
        """The budget left to sleep in before launching the same job again.

        ``attempts`` is the number of launches made so far. Raises ``exc``
        when it is not such a refusal or no wait was asked for, and ``exc``
        with the spent bound named once the budget or the reservation retry
        limit runs out. Every refusal reports ``launch_refused`` first, which
        returns a shard map entry to ``submitted``."""
        unconfirmed = exc.code == BATCH_RESERVATION_UNCONFIRMED_CODE
        if not unconfirmed and exc.code not in _RETRYABLE_LAUNCH_CODES:
            raise exc
        self._on_phase("launch_refused")
        hint = RESERVATION_HINT if unconfirmed else exc.recovery_hint
        if self._budget_s <= 0:
            if not unconfirmed:
                raise exc
            raise BatchError(exc.detail, code=exc.code, recovery_hint=hint) from exc
        self._unconfirmed += unconfirmed
        if self._unconfirmed > RESERVATION_RETRY_LIMIT:
            spent = f"retry limit of {RESERVATION_RETRY_LIMIT} reached"
        else:
            remaining = self._budget_s - (self._monotonic() - self._started)
            if remaining > 0:
                return remaining
            spent = f"capacity wait budget of {self._budget_s:g}s exhausted"
        raise BatchError(
            f"{exc.detail} ({spent} after {attempts} launch attempt(s))",
            code=exc.code,
            recovery_hint=hint,
        ) from exc

"""Checked fleet commands, sharded metadata env policy, and launch classification."""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import shlex
import subprocess
from collections.abc import Callable, Iterator, Mapping
from time import sleep
from typing import TYPE_CHECKING, Any

from . import remote_transport
from .sim_batch_contract import (
    _BATCH_AWS_TIMEOUT_S,
    _BATCH_LAUNCH_TIMEOUT_S,
    BATCH_CONCURRENCY_CAP_CODE,
    BATCH_NO_CAPACITY_CODE,
    BatchClientInterrupted,
    BatchError,
)

if TYPE_CHECKING:
    from .sim_batch import BatchConfig, BatchJobSpec


LAUNCH_LIMIT_UNSUPPORTED = "batch_launch_attempts_unsupported"
LAUNCH_LIMIT_EXHAUSTED = "batch_launch_attempts_exhausted"
BATCH_LAUNCH_CREDENTIALS_CODE = "batch_launch_credentials"
BATCH_COLLECT_CREDENTIALS_CODE = "batch_collect_credentials"
_RETRYABLE_LAUNCH_CODES = frozenset(
    {BATCH_NO_CAPACITY_CODE, BATCH_CONCURRENCY_CAP_CODE}
)

DEFAULT_AWS_METADATA_SERVICE_TIMEOUT = "10"
DEFAULT_AWS_METADATA_SERVICE_NUM_ATTEMPTS = "10"
BATCH_METADATA_ENV_DEFAULTS: dict[str, str] = {
    "AWS_METADATA_SERVICE_TIMEOUT": DEFAULT_AWS_METADATA_SERVICE_TIMEOUT,
    "AWS_METADATA_SERVICE_NUM_ATTEMPTS": DEFAULT_AWS_METADATA_SERVICE_NUM_ATTEMPTS,
}

_SHARDED_METADATA_ENV: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "klt_sim_batch_sharded_metadata_env", default=False
)
_SUBPROCESS_ENV_DEFAULTS: contextvars.ContextVar[Mapping[str, str] | None] = (
    contextvars.ContextVar("klt_sim_batch_subprocess_env_defaults", default=None)
)


def stage_job_inputs(spec: BatchJobSpec, staging: str) -> str:
    """Copy a job's inputs into its private upload tree and return the root."""
    root = os.path.join(staging, "inputs")
    for item in spec.inputs:
        try:
            item.materialize(root)
        except OSError as exc:
            raise BatchError(
                f"could not stage the {item.label} input for upload: {exc}"
            ) from exc
    return root


@contextlib.contextmanager
def scope_sharded_metadata_env() -> Iterator[None]:
    """Scope metadata timeout/attempt defaults for sharded upload/launch."""
    token = _SHARDED_METADATA_ENV.set(True)
    try:
        yield
    finally:
        _SHARDED_METADATA_ENV.reset(token)


@contextlib.contextmanager
def apply_sharded_metadata_env() -> Iterator[None]:
    """Activate :data:`BATCH_METADATA_ENV_DEFAULTS` when sharded dispatch scoped it."""
    if not _SHARDED_METADATA_ENV.get():
        yield
        return
    token = _SUBPROCESS_ENV_DEFAULTS.set(BATCH_METADATA_ENV_DEFAULTS)
    try:
        yield
    finally:
        _SUBPROCESS_ENV_DEFAULTS.reset(token)


def subprocess_env(base: Mapping[str, str] | None = None) -> dict[str, str] | None:
    """Child process environment for :func:`sim_batch._run_subprocess`.

    Returns ``None`` (inherit parent environment unchanged) unless a scoped
    default policy is active. When active, returns a copy of ``os.environ``
    (or ``base``) filling in only unset or blank policy keys so explicit caller
    overrides and AWS profile settings take precedence.
    """
    defaults = _SUBPROCESS_ENV_DEFAULTS.get()
    if not defaults:
        return None
    env = dict(os.environ if base is None else base)
    for key, value in defaults.items():
        if not env.get(key, "").strip():
            env[key] = value
    return env


_IMDS_NAME = r"(?:EC2 ?)?(?:instance[- ]?metadata(?: service)?|IMDS(?:v2)?)"
_IMDS_ENDPOINT = (
    r"""["']?https?://(?:169\.254\.169\.254|\[fd00:ec2::254\])(?::\d+)?(?=[/"'\s]|$)"""
)

# Batch uploads keep the local filename at the end of the S3 key. Match it
# there too so spaces in either path stay out of the diagnostic.
_UPLOAD_PATHS = re.compile(
    r"^(?:.*?: )?upload failed: (?:.*/)?(?P<filename>[^/]+?) to s3://"
    r"(?:.+?/(?P=filename)|\S+)\s+",
    re.IGNORECASE,
)
_DOWNLOAD_PATHS = re.compile(
    r"^(?:.*?: )?download failed: s3://.+?/(?P<filename>[^/]+?) to "
    r"(?:.*/)?(?P=filename)\s+",
    re.IGNORECASE,
)
_SERVICE_ERROR = re.compile(
    r"\bAn error occurred \((?P<code>[\w.-]+)\)(?= when calling\b|:|$)"
    r"(?: when calling (?:the )?(?P<operation>[\w.-]+))?",
    re.IGNORECASE,
)
_MESSAGE_START = re.compile(r"(?:^|:\s+)(?:botocore\.exceptions\.)?")

_CREDENTIAL_FAILURE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "imds",
        re.compile(
            # Tie metadata names and addresses to the operation that failed.
            r"\b(?:(?:connect|read) timeout on|could not connect to the) "
            rf"endpoint URL:\s*{_IMDS_ENDPOINT}"
            r"|\b(?:error when retrieving credentials from|"
            r"(?:failed|unable|could not) to (?:connect to|reach|access|contact|"
            r"(?:retrieve|fetch|obtain) credentials from)) (?:the )?"
            rf"{_IMDS_NAME}(?=[\s,:;)]|\.(?:\s|$)|$)"
            r"|\b(?:failed|unable|could not) to (?:get|fetch|retrieve|obtain|request) "
            rf"(?:an? )?{_IMDS_NAME} token\b"
            rf"|(?<![\w/.-]){_IMDS_NAME}(?: token)?(?: (?:request|endpoint))? "
            r"(?:failed|timed out|(?:is )?unavailable)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "profile",
        re.compile(
            r"\bthe config profile\b.*\bcould not be found\b|\bProfileNotFound(?=:|$)",
            re.IGNORECASE,
        ),
    ),
    (
        "expired_or_invalid",
        re.compile(
            r"\b(?:ExpiredToken(?:Exception)?|InvalidClientTokenId"
            r"|UnrecognizedClientException|InvalidAccessKeyId"
            r"|SignatureDoesNotMatch|AuthFailure|InvalidToken|InvalidIdentityToken"
            r"|TokenRefreshRequired|UnauthorizedSSOTokenError)(?=:|$)"
            r"|(?:the )?security token included in the request is (?:invalid|expired)\b"
            r"|(?:the )?provided token has expired\b"
            r"|Credentials were refreshed, but the refreshed credentials "
            r"are still expired\b"
            r"|(?:the )?SSO session associated with this profile has expired\b"
            r"|\bError loading SSO Token\b"
            r"|\bToken has expired and refresh failed\b",
            re.IGNORECASE,
        ),
    ),
    (
        "missing_process",
        re.compile(
            r"Error when retrieving credentials from custom-process:.*"
            r"(?:\bcommand not found\b|:\s*not found\s*$|"
            r"\[Errno 2\] No such file or directory\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "retrieval",
        re.compile(
            r"\bCredentialRetrievalError(?=:|$)"
            r"|\bNo credentials found in credential_source\b",
            re.IGNORECASE,
        ),
    ),
    (
        "unresolvable",
        re.compile(
            r"\bUnable to locate credentials\b"
            r"|\bNoCredentialsError(?=:|$)"
            r"|\bPartialCredentialsError(?=:|$)"
            r"|\bPartial credentials found\b"
            r"|\bError when retrieving credentials from\b"
            r"|\b(?:failed|unable|could not) (?:to )?"
            r"(?:retrieve|resolve|load|fetch|obtain|locate) (?:aws )?credentials\b"
            r"|\bNo credentials (?:found|available|could be loaded)\b",
            re.IGNORECASE,
        ),
    ),
)

_CREDENTIAL_FAILURE_DETAILS: dict[str, str] = {
    "missing_process": (
        "AWS could not run the configured credential process. Check the "
        "credential_process command for the configured AWS profile"
    ),
    "retrieval": "AWS could not retrieve credentials. Check the configured source",
    "imds": (
        "EC2 instance metadata (IMDS) request failed or timed out. Check host "
        "IMDS availability and consider raising AWS_METADATA_SERVICE_TIMEOUT or "
        "AWS_METADATA_SERVICE_NUM_ATTEMPTS"
    ),
    "profile": (
        "configured AWS profile was not found. Check your profile selection "
        "and AWS config"
    ),
    "expired_or_invalid": (
        "AWS credentials or session token are invalid or expired. Refresh the "
        "credentials for the configured AWS profile"
    ),
    "role": (
        "AWS role assumption was denied. Check the configured AWS profile, "
        "role trust policy, and permissions"
    ),
    "unresolvable": (
        "AWS credentials could not be resolved. Verify the AWS profile and "
        "credentials. If using EC2 instance metadata, check IMDS availability "
        "and its timeout and attempt settings"
    ),
}


def _aws_diagnostics(stderr: str) -> Iterator[tuple[str, str | None]]:
    for line in stderr.splitlines():
        detail = _DOWNLOAD_PATHS.sub("", _UPLOAD_PATHS.sub("", line.strip()))
        service_error = _SERVICE_ERROR.search(detail)
        # A credential provider can wrap a service error from its subprocess.
        # Inspect the outer diagnostic first, excluding the service's own prose.
        outer = detail[: service_error.start()] if service_error else detail
        for start in _MESSAGE_START.finditer(outer):
            yield outer[start.end() :], None
        if service_error:
            yield service_error["code"], service_error["operation"]


def _classify_credential_reason(stderr: str) -> str | None:
    reasons = set()
    denied = False
    for detail, operation in _aws_diagnostics(stderr):
        operation = (operation or "").casefold()
        if (
            operation == "getrolecredentials"
            and detail.casefold() == "unauthorizedexception"
        ):
            return "expired_or_invalid"
        if detail.casefold() == "accessdenied":
            if operation in {"assumerole", "assumerolewithwebidentity"}:
                return "role"
            denied = True
        for category, pattern in _CREDENTIAL_FAILURE_PATTERNS:
            if pattern.match(detail):
                reasons.add(category)
                break
    # A provider can wrap a permanent service error in CredentialRetrievalError.
    if denied and reasons:
        return "unresolvable"
    order = (
        "profile",
        "expired_or_invalid",
        "missing_process",
        "imds",
        "retrieval",
        "unresolvable",
    )
    return next((reason for reason in order if reason in reasons), None)


class BatchCredentialError(BatchError):
    """The AWS CLI could not obtain or use credentials for this operation."""


def _credential_error(
    label: str, returncode: int, category: str
) -> BatchCredentialError:
    detail = _CREDENTIAL_FAILURE_DETAILS[category]
    return BatchCredentialError(
        f"AWS credential resolution failed during {label} "
        f"(exit {returncode}): {detail}.",
        code=BATCH_LAUNCH_CREDENTIALS_CODE,
    )


def run_aws(
    runner: remote_transport.CommandRunner,
    argv: list[str],
    timeout_s: float,
    label: str,
    *,
    before_retry: Callable[[], None] | None = None,
    retry_delays: tuple[float, ...] = (1.0, 2.0),
) -> subprocess.CompletedProcess[str]:
    """Retry only credential retrieval on replayable AWS transfers and probes."""
    delays = iter(retry_delays)
    while True:
        result = runner(argv, timeout_s)
        if result.returncode == 0:
            return result
        category = _classify_credential_reason(result.stderr or "")
        if category is None:
            return result
        delay = next(delays, None)
        if delay is None or category not in {"imds", "retrieval"}:
            raise _credential_error(label, result.returncode, category)
        sleep(delay)
        if before_retry is not None:
            before_retry()


def _read_status(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
) -> dict[str, Any] | None:
    """One ``aws s3 cp <prefix>/status.json -`` read.

    Credential failures raise so a one-shot probe cannot infer absence.
    During polling, a credential failure leaves the status unreadable for this tick."""
    from .sim_batch import _aws_argv, job_uri

    argv = _aws_argv(config, "s3", "cp", f"{job_uri(config, job_id)}/status.json", "-")
    try:
        result = run_aws(
            run, argv, _BATCH_AWS_TIMEOUT_S, "aws s3 cp (status.json)", retry_delays=()
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    try:
        status = json.loads(result.stdout or "")
    except (TypeError, ValueError):
        return None
    return status if isinstance(status, dict) else None


@contextlib.contextmanager
def collecting_outputs(
    job_id: str, state: str | None, attach_target: str
) -> Iterator[None]:
    """Keep the remote completion and recovery command visible on download failure."""
    try:
        yield
    except BatchError as exc:
        if state != "done" or isinstance(exc, BatchClientInterrupted):
            raise
        code = exc.code
        if code == BATCH_LAUNCH_CREDENTIALS_CODE:
            code = BATCH_COLLECT_CREDENTIALS_CODE
        target = shlex.quote(attach_target)
        raise BatchError(
            f"Batch job {job_id} is done. Download failed: {exc}",
            code=code,
            recovery_hint=(
                "Collect its outputs with "
                f"`klt sim <request> --backend batch --attach {target}`."
            ),
        ) from exc


def _run_checked(
    runner: remote_transport.CommandRunner,
    argv: list[str],
    timeout_s: float,
    label: str,
    *,
    classify: Callable[[str, int], str | None] | None = None,
    redact: str | None = None,
    aws_transfer: bool = False,
    before_retry: Callable[[], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one transport command; any non-zero exit becomes a
    :class:`BatchError`. ``classify``, when given, maps the failed command's
    stderr and exit status to an optional machine-readable error code.
    ``redact`` (the bucket name) is replaced by ``<bucket>`` in the error
    message -- after classification, so ``classify`` sees the raw stderr --
    because the message can reach committed reports (issue #3890).
    A replayable AWS transfer opts into credential retries with ``aws_transfer``.
    Uploads use ``before_retry`` to recheck admission after each backoff.
    Credential failures never copy raw stderr into the error message.
    """
    try:
        if aws_transfer:
            result = run_aws(runner, argv, timeout_s, label, before_retry=before_retry)
        else:
            result = runner(argv, timeout_s)
    except subprocess.TimeoutExpired as exc:
        raise BatchError(f"{label} timed out after {timeout_s}s") from exc
    except OSError as exc:
        raise BatchError(f"{label} could not be spawned: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or "").strip()
        code = classify(detail, result.returncode) if classify is not None else None
        if code == BATCH_LAUNCH_CREDENTIALS_CODE:
            raise _credential_error(
                label,
                result.returncode,
                _classify_credential_reason(detail) or "unresolvable",
            )
        if redact:
            detail = detail.replace(redact, "<bucket>")
        raise BatchError(
            f"{label} failed (exit {result.returncode}): {detail}",
            code=code,
        )
    return result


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


def _classify_launch_failure(stderr: str, returncode: int) -> str | None:
    """Exit 76 is terminal. Known refusals keep their stderr-based codes,
    exit 75 covers temporary capacity refusals with unfamiliar wording, and
    identifiable credential/IMDS failures get :data:`BATCH_LAUNCH_CREDENTIALS_CODE`."""
    if returncode == 76:
        return LAUNCH_LIMIT_EXHAUSTED
    if _CAPACITY_REFUSAL_MARKER in stderr:
        return BATCH_NO_CAPACITY_CODE
    if _CONCURRENCY_CAP_MARKER in stderr:
        return BATCH_CONCURRENCY_CAP_CODE
    if _VCPU_BUDGET_MARKER in stderr or returncode == 75:
        return BATCH_NO_CAPACITY_CODE
    if _classify_credential_reason(stderr) is not None:
        return BATCH_LAUNCH_CREDENTIALS_CODE
    return None


def _verify_launch_limit(
    config: BatchConfig, argv: list[str], run: remote_transport.CommandRunner
) -> None:
    limit = config.max_launch_attempts
    if limit is None:
        return
    try:
        report = _run_checked(
            run,
            argv,
            _BATCH_LAUNCH_TIMEOUT_S,
            "batch-fleet-provision.sh launch report",
            classify=_classify_launch_failure,
            redact=config.bucket,
        )
    except (BatchError, UnicodeError) as exc:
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

"""Checked fleet commands, credential classification, and metadata env policy."""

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

from . import remote_transport, sim_batch_spawn
from .sim_batch_contract import (
    _BATCH_AWS_TIMEOUT_S,
    BatchClientInterrupted,
    BatchError,
)
from .sim_batch_refusal import capacity_error, capacity_limit
from .sim_batch_role_cache import empty_role_cache_diagnosis

if TYPE_CHECKING:
    from .sim_batch import BatchConfig, BatchJobSpec


LAUNCH_LIMIT_UNSUPPORTED = "batch_launch_attempts_unsupported"
LAUNCH_LIMIT_EXHAUSTED = "batch_launch_attempts_exhausted"
BATCH_LAUNCH_CREDENTIALS_CODE = "batch_launch_credentials"
BATCH_OUTPUTS_MISSING_CODE = "batch_outputs_missing"
BATCH_COLLECT_CREDENTIALS_CODE = "batch_collect_credentials"
BATCH_RESERVATION_UNCONFIRMED_CODE = "batch_reservation_unconfirmed"
#: Backoff before each replay of a step that only read, or re-sent the same bytes.
CREDENTIAL_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0)
#: Credential failures where the lookup itself failed, so a replay can succeed.
_TRANSIENT_CREDENTIAL_REASONS = frozenset({"imds", "retrieval"})

# Only the fleet's recognized refusal text is safe to copy to reports. If a
# path or suffix changes, the short marker still identifies the refusal.
_RESERVATION_DIAGNOSTIC = re.compile(
    r"(?:error: )?cannot confirm this launch's (?:vCPU )?reservation(?= under )"
    r"(?: under _records/_admission/inflight/ \(S3 error, access denial or throttling\)"
    r"(?: — refusing to launch under BATCH_MAX_VCPU=[0-9]+ "
    r"\(batch-fleet\.md §vCPU budget\)"
    r"|, so no other launch would count it while it is in flight and "
    r"BATCH_MAX_CONCURRENT_INSTANCES=[0-9]+ cannot be held across hosts — "
    r"refusing to launch: the instance cap refuses in both budget modes)?)?"
)

#: Appended when reservation text arrives without the launcher's own refusal.
RESERVATION_OUTCOME_UNKNOWN = (
    "(not the launcher's own refusal, so this launch may have requested an "
    "instance and is not repeated; check the job with `klt sim --job-status` "
    "before launching it again. Other launcher output is omitted)"
)


def _reservation_detail(detail: str, code: str | None) -> str:
    """The public detail of a launch failure that mentions the reservation:
    the recognized text only, never the provider output around it. Without the
    refusal's code the launch outcome is unknown, and the detail says so."""
    found = _RESERVATION_DIAGNOSTIC.search(detail)
    if code == BATCH_RESERVATION_UNCONFIRMED_CODE:
        return found[0] if found else "unconfirmed launch reservation"
    return f"{found[0]} {RESERVATION_OUTCOME_UNKNOWN}" if found else detail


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
def apply_launch_metadata_env() -> Iterator[None]:
    """Activate :data:`BATCH_METADATA_ENV_DEFAULTS` for a provisioner launch.

    Every launch, sharded or not: the script resolves credentials once per AWS
    call, and one lookup that times out fails the whole step (issue #10485)."""
    token = _SUBPROCESS_ENV_DEFAULTS.set(BATCH_METADATA_ENV_DEFAULTS)
    try:
        yield
    finally:
        _SUBPROCESS_ENV_DEFAULTS.reset(token)


@contextlib.contextmanager
def apply_sharded_metadata_env() -> Iterator[None]:
    """Activate the same defaults for an upload when sharded dispatch scoped it."""
    if not _SHARDED_METADATA_ENV.get():
        yield
        return
    with apply_launch_metadata_env():
        yield


def subprocess_env(base: Mapping[str, str] | None = None) -> dict[str, str] | None:
    """Child process environment for :func:`sim_batch._run_subprocess`.

    Returns ``None`` (inherit parent environment unchanged) unless a scoped
    default policy is active. When active, returns a copy of ``os.environ``
    (or ``base``) filling in only unset or blank policy keys so explicit caller
    overrides and AWS profile settings take precedence."""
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
    if diagnosis := empty_role_cache_diagnosis(stderr):
        return diagnosis  # names the file, so it is its own (permanent) reason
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

    #: The lookup itself failed or timed out; a replayable step may try again.
    transient = False


def _credential_detail(category: str) -> str:
    """Fixed wording for a classifier answer; a role cache diagnosis is its own."""
    return _CREDENTIAL_FAILURE_DETAILS.get(category, category)


def _credential_error(
    label: str, returncode: int, category: str
) -> BatchCredentialError:
    error = BatchCredentialError(
        f"AWS credential resolution failed during {label} "
        f"(exit {returncode}): {_credential_detail(category)}.",
        code=BATCH_LAUNCH_CREDENTIALS_CODE,
    )
    error.transient = category in _TRANSIENT_CREDENTIAL_REASONS
    return error


def run_aws(
    runner: remote_transport.CommandRunner,
    argv: list[str],
    timeout_s: float,
    label: str,
    *,
    before_retry: Callable[[], None] | None = None,
    retry_delays: tuple[float, ...] = CREDENTIAL_RETRY_DELAYS,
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
        if delay is None or category not in _TRANSIENT_CREDENTIAL_REASONS:
            raise _credential_error(label, result.returncode, category)
        sim_batch_spawn.backoff(delay, sleep)
        if before_retry is not None:
            before_retry()


def _read_status(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    *,
    retry_delays: tuple[float, ...] = (),
) -> dict[str, Any] | None:
    """One ``aws s3 cp <prefix>/status.json -`` read. Credential failures raise, so
    a one-shot probe cannot infer absence. In a poll the status stays unreadable for
    the tick: the poll clock owns that wait, so only a one-shot passes delays."""
    from .sim_batch import _aws_argv, job_uri

    argv = _aws_argv(config, "s3", "cp", f"{job_uri(config, job_id)}/status.json", "-")
    label = "aws s3 cp (status.json)"
    try:
        result = run_aws(
            run, argv, _BATCH_AWS_TIMEOUT_S, label, retry_delays=retry_delays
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


def missing_output_code(
    stderr: str, _returncode: int, *, report_uri: str
) -> str | None:
    """Only a missing report by itself proves a failed transfer is replaceable."""
    from .sim_batch_cancel import _status_object_missing

    _, marker, reason = stderr.partition(" An error occurred (")
    if (
        "\n" not in stderr
        and stderr.startswith(f"download failed: {report_uri} to ")
        and _status_object_missing(marker.lstrip() + reason, "")
    ):
        return BATCH_OUTPUTS_MISSING_CODE
    return None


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
    launch_profile: str | None = None,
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
    A launch with a submitted image profile includes its capacity refusal evidence.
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
        stderr = (result.stderr or "").strip()
        code = classify(stderr, result.returncode) if classify is not None else None
        if code == BATCH_LAUNCH_CREDENTIALS_CODE or (
            code is None and empty_role_cache_diagnosis(stderr)  # unclassified too
        ):
            raise _credential_error(
                label,
                result.returncode,
                _classify_credential_reason(stderr) or "unresolvable",
            )
        detail = stderr
        if classify is not None and code in (None, BATCH_RESERVATION_UNCONFIRMED_CODE):
            detail = _reservation_detail(stderr, code)
        if redact:
            detail = detail.replace(redact, "<bucket>")
        message = f"{label} failed (exit {result.returncode}): {detail}"
        if launch_profile is not None:
            limit = capacity_limit(stderr, result.returncode)
            if limit is not None:
                raise capacity_error(
                    message, launch_profile, limit, result.stdout or ""
                )
        raise BatchError(message, code=code)
    return result

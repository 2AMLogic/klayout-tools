"""Error vocabulary of ``klt sim``'s ``batch-service`` backend: the
``error.code`` values it reports and how a launch-service refusal becomes one.

A refusal is terminal unless the service itself says "not now" (see
:data:`klayout_tools.sim_batch_service_http.RETRYABLE_ERRORS`). Three say
exactly why, because the caller can act on each differently:

* ``batch_budget_exceeded`` -- the repo's monthly compute budget cannot cover
  the request's hold. No wait and no retry changes that before the month
  rolls over or the operator raises the limit, so it is never retried;
* ``batch_binding_no_live_dispatch`` -- the host has no live dispatch on the
  named issue, so the run cannot be charged to that repo;
* ``batch_binding_issue_not_found`` -- the named issue is not in that repo.

No message built here holds the key or a URL.
"""

from __future__ import annotations

from typing import Any

from .sim_batch_contract import BatchError

BACKEND = "batch-service"

#: ``error.code`` values of this backend. The budget refusal is terminal: no
#: wait and no retry can change it before the month rolls over or the
#: operator raises the limit.
BUDGET_EXCEEDED_CODE = "batch_budget_exceeded"
NO_LIVE_DISPATCH_CODE = "batch_binding_no_live_dispatch"
ISSUE_NOT_FOUND_CODE = "batch_binding_issue_not_found"
SERVICE_REFUSED_CODE = "batch_service_refused"
SERVICE_UNAVAILABLE_CODE = "batch_service_unavailable"
SERVICE_UNREACHABLE_CODE = "batch_service_unreachable"
SERVICE_UNCONFIGURED_CODE = "batch_service_unconfigured"
BAD_RESPONSE_CODE = "batch_service_bad_response"
UPLOAD_FAILED_CODE = "batch_service_upload_failed"
DOWNLOAD_FAILED_CODE = "batch_service_download_failed"
#: The request asks for something this backend does not serve yet.
UNSUPPORTED_CODE = "batch_service_unsupported"

_TEXT_LIMIT = 300


class ServiceError(BatchError):
    """A launch-service refusal or transport failure.

    ``status`` and ``error`` are the HTTP status and the service's error name
    when it answered; ``details`` is what the ``klt sim`` error envelope
    carries beside the code. The message never holds the key or a URL."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        status: int | None = None,
        error: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code)
        self.status = status
        self.error = error
        self.details = details


class TransferRejected(ServiceError):
    """The job store answered a presigned transfer with a refusal."""


def _text(value: Any) -> str:
    """A bounded, single-line rendering of a string the service sent."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:_TEXT_LIMIT]


_BUDGET_FIELDS = (
    "repo",
    "month",
    "limit_usd_micros",
    "month_to_date_usd_micros",
    "held_usd_micros",
    "settled_usd_micros",
)


def _budget_refusal(payload: dict[str, Any]) -> ServiceError:
    from .sim_batch_estimate import format_usd

    request = payload.get("request")
    request = request if isinstance(request, dict) else {}

    def money(key: str, source: dict[str, Any] = payload) -> str:
        value = source.get(key)
        known = isinstance(value, int) and not isinstance(value, bool)
        return format_usd(value if known else None)

    issue = request.get("issue")
    flagged = f" The refusal is recorded on issue #{issue}." if issue else ""
    details = {key: payload.get(key) for key in _BUDGET_FIELDS}
    details["request"] = {
        key: request.get(key) for key in ("id", "hold_usd_micros", "issue")
    }
    return ServiceError(
        f"the monthly compute budget of {_text(payload.get('repo'))} for "
        f"{_text(payload.get('month'))} is used up: "
        f"{money('month_to_date_usd_micros')} "
        f"of {money('limit_usd_micros')} is spent or held "
        f"({money('settled_usd_micros')} settled, {money('held_usd_micros')} held), "
        f"and this request would hold {money('hold_usd_micros', request)} "
        f"more. Nothing was launched.{flagged} Retrying cannot succeed before the "
        "month rolls over or the operator raises the limit.",
        code=BUDGET_EXCEEDED_CODE,
        status=402,
        error="budget_exceeded",
        details={"budget": details},
    )


_BINDING_REFUSALS = {
    "no_live_dispatch": (
        NO_LIVE_DISPATCH_CODE,
        "the launch service found no live dispatch of this host on the named "
        "issue (the lease check failed), so the request cannot be charged to "
        "that repo",
    ),
    "issue_not_found": (
        ISSUE_NOT_FOUND_CODE,
        "the launch service found no such issue or pull request in the named "
        "repo (the issue check failed)",
    ),
}


def refusal(status: int, payload: Any, what: str) -> ServiceError:
    """The service's ``{"error", ...}`` answer as a :class:`ServiceError`."""
    body = payload if isinstance(payload, dict) else {}
    error = body["error"] if isinstance(body.get("error"), str) else f"http_{status}"
    if status == 402 and error == "budget_exceeded":
        return _budget_refusal(body)
    if error in _BINDING_REFUSALS:
        code, text = _BINDING_REFUSALS[error]
        return ServiceError(
            f"{text}. Nothing was held or launched.",
            code=code,
            status=status,
            error=error,
            details={"check": error},
        )
    message = _text(body.get("message"))
    tail = f": {message}" if message else ""
    return ServiceError(
        f"the launch service refused to {what} (HTTP {status}): {_text(error)}{tail}",
        code=SERVICE_REFUSED_CODE,
        status=status,
        error=error,
        details={"service_status": status, "service_error": _text(error)},
    )

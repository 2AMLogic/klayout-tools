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

No message built here holds the key or a URL. The service's own free-form
``message`` is never repeated: only its error names and the figures below are,
each checked against the form the contract gives it.
"""

from __future__ import annotations

import re
from typing import Any

from ._jsonnum import is_int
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

#: The form of every error name, state and reason in the contract.
_WORD_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_MONTH_RE = re.compile(r"\d{4}-\d{2}")
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
_UNREADABLE = "unrecognized"


class ServiceError(BatchError):
    """A launch-service refusal or transport failure.

    ``status`` and ``error`` are the HTTP status and the service's error name
    when it answered; ``details`` is what the ``klt sim`` error envelope
    carries beside the code. The message never holds the key or a URL.
    ``unsettled`` says an earlier send of the same call may have taken effect
    although this answer refuses it."""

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
        self.unsettled = False


class TransferRejected(ServiceError):
    """The job store answered a presigned transfer with a refusal."""


def _safe(value: Any, form: re.Pattern[str]) -> str | None:
    return value if isinstance(value, str) and form.fullmatch(value) else None


def service_word(value: Any) -> str | None:
    """A state, reason or error name the service sent, for a message. ``None``
    stays ``None``; anything that is not a bare name is ``"unrecognized"``,
    so free-form text -- a signed URL above all -- is never repeated."""
    return None if value is None else _safe(value, _WORD_RE) or _UNREADABLE


def service_month(value: Any) -> str | None:
    """A ``YYYY-MM`` month the service sent, or ``None``."""
    return _safe(value, _MONTH_RE)


_BUDGET_FIGURES = (
    "limit_usd_micros",
    "month_to_date_usd_micros",
    "held_usd_micros",
    "settled_usd_micros",
)


def _budget_refusal(payload: dict[str, Any]) -> ServiceError:
    from .sim_batch_estimate import format_usd

    request = payload.get("request")
    request = request if isinstance(request, dict) else {}

    def figure(value: Any) -> int | None:
        return value if is_int(value) else None

    def money(key: str, source: dict[str, Any] = payload) -> str:
        return format_usd(figure(source.get(key)))

    repo = _safe(payload.get("repo"), _REPO_RE)
    month = service_month(payload.get("month"))
    issue = figure(request.get("issue"))
    flagged = f" The refusal is recorded on issue #{issue}." if issue else ""
    details: dict[str, Any] = {"repo": repo, "month": month}
    details.update({key: figure(payload.get(key)) for key in _BUDGET_FIGURES})
    details["request"] = {
        "id": _safe(request.get("id"), _ID_RE),
        "hold_usd_micros": figure(request.get("hold_usd_micros")),
        "issue": issue,
    }
    return ServiceError(
        f"the monthly compute budget of {repo or 'the repo'} for "
        f"{month or 'this month'} is used up: "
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
    name = service_word(error)
    return ServiceError(
        f"the launch service refused to {what} (HTTP {status}): {name}",
        code=SERVICE_REFUSED_CODE,
        status=status,
        error=error,
        details={"service_status": status, "service_error": name},
    )

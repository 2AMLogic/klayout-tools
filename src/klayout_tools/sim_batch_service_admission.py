"""One admission of a launch-service request (Stage 1, section 15.3).

A fresh submit can renew an expired request under the same job id. Only
that submit (or a fresh lookup by id) may select a new admission. Work
decided on an earlier one, including cleanup, must never follow it.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_int
from .sim_batch_contract import BatchError
from .sim_batch_service_errors import (
    BACKEND,
    BAD_RESPONSE_CODE,
    SERVICE_REFUSED_CODE,
    ServiceError,
    service_word,
)
from .sim_batch_service_http import ServiceClient
from .sim_batch_service_outcome import (
    REQUEST_TERMINAL,
    attempts,
    may_hide_an_admission,
    released,
)


def _admission_number(job_id: str, document: dict[str, Any]) -> int:
    if document.get("id") != job_id:
        raise ServiceError(
            "the launch service answered for a different request",
            code=BAD_RESPONSE_CODE,
        )
    number = document.get("admission")
    if not is_int(number) or number < 0:
        raise ServiceError(
            "the launch service returned no valid admission", code=BAD_RESPONSE_CODE
        )
    if document.get("state") not in ("staging", "queued", "active", *REQUEST_TERMINAL):
        raise ServiceError(
            "the launch service returned no valid request state", code=BAD_RESPONSE_CODE
        )
    for field, minimum in (
        ("hold_usd_micros", 0),
        ("estimate_usd_micros", 0),
        ("attempts_allowed", 1),
    ):
        value = document.get(field)
        if not is_int(value) or value < minimum:
            raise ServiceError(
                f"the launch service returned no valid {field}", code=BAD_RESPONSE_CODE
            )
    attempts(document)  # Refused here rather than in the middle of a decision.
    return number


class Admission:
    """The last request document and the precondition for changing it."""

    def __init__(
        self, client: ServiceClient, job_id: str, document: dict[str, Any]
    ) -> None:
        self._client = client
        self._job_id = job_id
        self._route = f"/v1/requests/{job_id}"
        self._number = _admission_number(job_id, document)
        self.document = document

    @property
    def number(self) -> int:
        return self._number

    @classmethod
    def current(cls, client: ServiceClient, job_id: str) -> Admission:
        document = client.call(
            "GET", f"/v1/requests/{job_id}", what="read the request"
        )[1]
        return cls(client, job_id, document)

    @classmethod
    def visible(cls, client: ServiceClient, job_id: str) -> Admission | None:
        """The last admission the service can show, even if expired."""
        try:
            return cls.current(client, job_id)
        except ServiceError as exc:
            if exc.error != "not_found":
                raise
            return None

    def confirmed(self) -> Admission | None:
        """Only a submit can settle a missing or expired row (§15.7)."""
        return None if may_hide_an_admission(self.document) else self

    def _changed(self, state: str | None, status: int | None = None) -> ServiceError:
        return ServiceError(
            f"job {self._job_id}: admission_changed (state {state or 'unknown'}). "
            "The request may still run and hold budget. Run the command again "
            "to act on the current admission",
            code=SERVICE_REFUSED_CODE,
            error="admission_changed",
            status=status,
            details={"service_error": "admission_changed", "service_status": status},
        )

    def _accept(self, document: dict[str, Any]) -> dict[str, Any]:
        if _admission_number(self._job_id, document) != self._number:
            raise self._changed(service_word(document.get("state")))
        self.document = document
        return document

    def read(self) -> dict[str, Any]:
        return self._accept(
            self._client.call("GET", self._route, what="read the request")[1]
        )

    def _change(
        self, action: str, body: dict[str, Any] | None, what: str
    ) -> dict[str, Any]:
        try:
            return self._client.call(
                "POST" if action else "DELETE",
                self._route + action,
                body,
                what=what,
                admission=self._number,
            )[1]
        except ServiceError as exc:
            if exc.status != 412 or exc.error != "admission_changed":
                raise
            # Re-read for the caller, but never replay a stale ready, upload
            # failure, output request or cancel against the new admission.
            try:
                current = Admission.current(self._client, self._job_id)
            except ServiceError:
                raise self._changed(None, exc.status) from None
            state = service_word(current.document.get("state"))
            raise self._changed(state, exc.status) from None

    def post(
        self, action: str, body: dict[str, Any] | None = None, *, what: str
    ) -> dict[str, Any]:
        return self._accept(self._change(f"/{action}", body, what))

    def cancel(self) -> None:
        """Require acknowledgement of this job's cancel."""
        answer = self._change("", None, "cancel the request")
        if answer.get("id") != self._job_id or answer.get("cancel") != "recorded":
            raise ServiceError(
                f"the launch service did not confirm that it recorded the cancel of "
                f"job {self._job_id}. The job may still run and hold budget",
                code=BAD_RESPONSE_CODE,
            )

    def withdraw(self) -> tuple[bool, str]:
        """Ask once, then read back whether this admission ended unrun."""
        try:
            self.cancel()
        except BatchError:
            known = "It could not be withdrawn"
        else:
            known = (
                "Its cancel is recorded, but the service has not confirmed "
                "that it ended"
            )
            try:
                if released(self.read()):
                    return True, "It was withdrawn and holds no budget"
            except BatchError:
                pass
        return False, (
            f"{known}, so it may still run and hold budget: run the same command "
            f"again to re-attach to it, or withdraw it with `klt sim --cancel "
            f"{self._job_id} --backend {BACKEND}`"
        )

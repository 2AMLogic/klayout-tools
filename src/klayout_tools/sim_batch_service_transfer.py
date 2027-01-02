"""Inputs up and outputs down for one ``batch-service`` request.

The launch service never carries a job's bytes. It relays presigned URLs the
fleet's launcher minted: one POST per input, bound to that input's exact key
and size, and one GET per output. Each is valid for a short time only, so the
two loops here share one rule: **a URL that has expired, or that the store
refuses, is replaced by asking the service again** -- never by retrying the
dead URL. A job with many inputs, or one input that takes longer to send than
a URL lives, therefore still completes.

Upload URLs come in numbered sets (``uploads_generation``). ``POST
.../uploads`` asks for a fresh set, and is also how a failed upload is
reported against the set it used; the service then drops that set and mints
the next one about a minute later. Every failure is reported, the last one
included, and a set that failed is never used again.

No URL is logged, printed or put in an error (see
:mod:`klayout_tools.sim_batch_service_http`).
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Any

from ._jsonnum import is_int
from .sim_batch_interrupt import RunStop
from .sim_batch_service_admission import Admission
from .sim_batch_service_errors import (
    BAD_RESPONSE_CODE,
    DOWNLOAD_FAILED_CODE,
    UPLOAD_FAILED_CODE,
    ServiceError,
    TransferRejected,
    service_word,
)
from .sim_batch_service_http import get_file, post_file
from .sim_batch_service_outcome import paid_attempts

#: A URL this close to its expiry is not started on: ask for a fresh one.
EXPIRY_MARGIN_S = 30.0
#: Attempts at one input before the upload is reported failed.
UPLOAD_ATTEMPTS = 4
#: Rounds of "ask for URLs, fetch what they cover" that may pass without one
#: more output arriving before the download is reported failed.
DOWNLOAD_STALLED_ROUNDS = 4
#: Reads of the request while waiting for the launcher to mint URLs, and how
#: often the ask is repeated meanwhile.
URL_POLLS = 120
REASK_EVERY = 10
#: The contract's form of a store error code in a failure report.
_AWS_CODE_RE = re.compile(r"[A-Za-z0-9.]{1,64}")
_POLL_MIN_S = 2.0
_POLL_MAX_S = 10.0


@dataclass(frozen=True)
class StagedInput:
    """One input as staged for upload: its name under ``inputs/``, the local
    file holding its bytes, and the size and digest declared to the service."""

    path: str
    file: str
    size: int
    sha256: str


def _utc_now() -> datetime:
    return datetime.now(UTC)


def expired(expires_at: Any, now: datetime, margin_s: float = EXPIRY_MARGIN_S) -> bool:
    """Whether a URL expiring at ``expires_at`` should no longer be started
    on. A timestamp that cannot be read counts as expired: asking again is
    always safe, using a dead URL is not."""
    if not isinstance(expires_at, str):
        return True
    try:
        moment = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if moment.tzinfo is None:
        return True
    return (moment - now).total_seconds() <= margin_s


def _entries(listing: Any, what: str) -> dict[str, dict[str, Any]]:
    """``path -> entry`` of a relayed ``uploads`` or ``outputs`` list."""
    if listing is None:
        return {}
    if not isinstance(listing, list) or not all(
        isinstance(entry, dict) and isinstance(entry.get("path"), str)
        for entry in listing
    ):
        raise ServiceError(
            f"the launch service relayed a malformed {what} list",
            code=BAD_RESPONSE_CODE,
        )
    return {entry["path"]: entry for entry in listing}


def _upload_set(document: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], int]:
    """The upload URLs of ``document`` and the number of the set they are."""
    offered = _entries(document.get("uploads"), "uploads")
    generation = document.get("uploads_generation")
    if not offered:
        return {}, 0
    if not is_int(generation) or generation < 1:
        raise ServiceError(
            "the launch service relayed upload URLs without their generation",
            code=BAD_RESPONSE_CODE,
        )
    return offered, generation


def _failure_report(generation: int, failure: ServiceError) -> dict[str, Any]:
    """The ``POST .../uploads`` body for a failed upload: codes only."""
    refused = isinstance(failure, TransferRejected)
    code = failure.error if refused else None
    return {
        "uploads_generation": generation,
        "failed": "s3_refused" if refused else "network",
        "http_status": failure.status if refused else None,
        "aws_code": code if code and _AWS_CODE_RE.fullmatch(code) else None,
    }


def output_destination(root: str, path: str) -> str:
    """Where output ``path`` lands under ``root``. A name that would leave
    ``root`` is refused: the listing is the fleet's, not the caller's."""
    segments = path.split("/")
    if (
        not path
        or "\\" in path
        or os.path.isabs(path)
        or any(segment in ("", ".", "..") for segment in segments)
    ):
        raise ServiceError(
            "the launch service listed an output outside the job's outputs",
            code=BAD_RESPONSE_CODE,
        )
    return os.path.join(root, *segments)


def _final_outputs(document: dict[str, Any]) -> Any:
    """A concurrent reader can ask for a reclaimed attempt's partial files.
    Only use URLs for the last paid attempt, including on refresh. A later
    attempt that never started an instance has no outputs to wait for."""
    listing = document.get("outputs")
    if listing is None:
        return None
    paid = paid_attempts(document)
    if not paid or paid[-1].get("state") != "released":
        return None
    reservation = paid[-1].get("reservation_id")
    if reservation and reservation == document.get("outputs_reservation_id"):
        return listing
    return None


class Transfers:
    """The upload and download loops of one request, ended by ``stop``."""

    def __init__(
        self,
        admission: Admission,
        *,
        interval_s: float,
        now: Callable[[], datetime] = _utc_now,
        post: Callable[..., None] | None = None,
        get: Callable[..., None] | None = None,
        stop: RunStop | None = None,
    ) -> None:
        self._admission = admission
        self._pause_s = min(max(interval_s, _POLL_MIN_S), _POLL_MAX_S)
        self._now = now
        self._stop = stop or RunStop()
        self._post = post or partial(post_file, check=self._stop.check)
        self._get = get or partial(get_file, check=self._stop.check)

    def _pause(self) -> None:
        self._stop.sleep(self._pause_s, time.sleep)

    def read(self) -> dict[str, Any]:
        """The request as the service holds it now."""
        return self._admission.read()

    # -- inputs ------------------------------------------------------------ #

    def ask_uploads(self, failure: dict[str, Any] | None = None) -> dict[str, Any]:
        """Ask for fresh upload URLs, reporting ``failure`` when one failed."""
        return self._admission.post("uploads", failure, what="ask for upload URLs")

    def _fresh_uploads(
        self, path: str, document: dict[str, Any], failed: int
    ) -> tuple[dict[str, dict[str, Any]], int]:
        """Wait for a URL set newer than ``failed`` with a live URL for
        ``path``, starting from ``document``, the answer to the ask."""
        for poll in range(1, URL_POLLS + 1):
            if document.get("state") != "staging":
                raise ServiceError(
                    "the request left staging before its inputs were uploaded "
                    f"(state {service_word(document.get('state'))})",
                    code=UPLOAD_FAILED_CODE,
                )
            offered, generation = _upload_set(document)
            entry = offered.get(path)
            if (
                entry is not None
                and generation > failed
                and not expired(entry.get("expires_at"), self._now())
            ):
                return offered, generation
            self._pause()
            document = self.ask_uploads() if poll % REASK_EVERY == 0 else self.read()
        raise ServiceError(
            "the launch service offered no upload URL for an input",
            code=UPLOAD_FAILED_CODE,
        )

    def upload_inputs(
        self, inputs: Sequence[StagedInput], document: dict[str, Any]
    ) -> None:
        """Send every input to its presigned URL, asking for a new set when a
        URL has expired or an upload failed."""
        offered, generation = _upload_set(document)
        failed = 0
        for item in inputs:
            for attempt in range(1, UPLOAD_ATTEMPTS + 1):
                entry = offered.get(item.path)
                if entry is None or expired(entry.get("expires_at"), self._now()):
                    offered, generation = self._fresh_uploads(
                        item.path, self.ask_uploads(), failed
                    )
                    entry = offered[item.path]
                fields = entry.get("fields")
                self._stop.check()
                try:
                    self._post(
                        entry.get("url"),
                        fields if isinstance(fields, dict) else {},
                        item.file,
                        item.size,
                    )
                    break
                except ServiceError as exc:
                    if exc.code != UPLOAD_FAILED_CODE:
                        raise  # a malformed URL or form: nothing was sent
                    failed = generation
                    answer = self.ask_uploads(_failure_report(generation, exc))
                    if attempt == UPLOAD_ATTEMPTS:
                        raise ServiceError(
                            f"input {item.path!r} could not be uploaded after "
                            f"{UPLOAD_ATTEMPTS} attempts: {exc.detail}",
                            code=UPLOAD_FAILED_CODE,
                            status=exc.status,
                            error=exc.error,
                        ) from None
                offered, generation = self._fresh_uploads(item.path, answer, failed)

    def ready(self, inputs: Sequence[StagedInput]) -> dict[str, Any]:
        """Tell the service every input is uploaded, with each one's digest."""
        body = {"inputs": [{"path": i.path, "sha256": i.sha256} for i in inputs]}
        return self._admission.post("ready", body, what="mark the inputs uploaded")

    # -- outputs ----------------------------------------------------------- #

    def _usable(self, listing: Any, done: set[str], dead: set[str]) -> Any:
        """The relayed ``outputs`` list, once every output still to fetch has
        a URL that is neither expired nor one the store already refused --
        the service goes on showing the old list until new URLs are minted."""
        if listing is None:
            return None
        offered = list(_entries(listing, "outputs").values())
        if not all(is_int(e.get("bytes")) and e["bytes"] >= 0 for e in offered):
            raise ServiceError(
                "the launch service relayed a malformed outputs list",
                code=BAD_RESPONSE_CODE,
            )
        now = self._now()
        for entry in offered:
            if entry["path"] in done:
                continue
            if entry.get("url") in dead or expired(entry.get("expires_at"), now):
                return None
        return offered

    def _ask_outputs(self, done: set[str], dead: set[str]) -> list[dict[str, Any]]:
        """Ask for output URLs and wait for the launcher's next pass to mint
        them. The ask is repeated while waiting: it is how a caller whose
        URLs expired gets new ones."""
        for poll in range(URL_POLLS):
            if poll:
                self._pause()
            if poll % REASK_EVERY == 0:
                document = self._admission.post("outputs", what="ask for the outputs")
            else:
                document = self.read()
            offered = self._usable(_final_outputs(document), done, dead)
            if offered is not None:
                return list(offered)
        raise ServiceError(
            "the launch service offered no usable output URLs",
            code=DOWNLOAD_FAILED_CODE,
        )

    def download_outputs(self, root: str) -> list[str]:
        """Fetch every output the job produced into ``root`` and return their
        names. A URL that expired or was refused ends the round; the next
        round asks again and resumes with the outputs still missing."""
        fetched: list[str] = []
        dead: set[str] = set()
        stalled = 0
        failure: ServiceError | None = None
        while stalled < DOWNLOAD_STALLED_ROUNDS:
            before = len(fetched)
            offered = self._ask_outputs(set(fetched), dead)
            url: Any = None
            try:
                for entry in offered:
                    if entry["path"] in fetched:
                        continue
                    if expired(entry.get("expires_at"), self._now()):
                        break
                    destination = output_destination(root, entry["path"])
                    os.makedirs(os.path.dirname(destination), exist_ok=True)
                    url = entry.get("url")
                    self._get(url, destination, entry["bytes"])
                    fetched.append(entry["path"])
                else:
                    return fetched
            except ServiceError as exc:
                if exc.code != DOWNLOAD_FAILED_CODE:
                    raise
                failure = exc
                if isinstance(exc, TransferRejected) and isinstance(url, str):
                    dead.add(url)
            stalled = 0 if len(fetched) > before else stalled + 1
        reason = failure.detail if failure else "the output URLs kept expiring"
        raise ServiceError(
            f"the job's outputs could not all be downloaded: {reason}",
            code=DOWNLOAD_FAILED_CODE,
        )

#!/usr/bin/env python3
"""The `gh api` client the history fetcher reads Actions through.

Extracted from `fetch_ci_wall_clock_history.py` when it grew a retry
(#6214): that script sits at its `file-size-baseline.json` ceiling, so
the growth landed here instead -- the same move `ci_wall_clock_steps.py`
(#5964) made for the step-measurement conventions both scripts share.

#6214's failure: one transient HTTP 502 during the history fetch (one
`gh api` attempt per path, no retry) silently swapped the wall-clock
gate from its rolling model to committed fixed ceilings ~2x below the
workload the repo actually runs, reddening an unrelated PR until someone
reran CI. `GhClient.get` therefore retries **transient** failures -- an
HTTP 5xx, a timeout, a dropped connection -- up to `RETRY_ATTEMPTS`
times with short geometric backoff. Permanent failures (4xx, rate
limits, non-JSON responses, a missing `gh`) raise on the first attempt,
exactly as before #6214.

Every attempt counts against the `max_calls` budget, so the step stays
bounded however often the API hiccups; a failure that survives its
retries is still an ordinary `FetchError`, which the fetcher turns into
an empty history and exit 0 -- never a red build.

`get_many` (#8490) issues several of those reads at once: the fetcher's
per-run `/jobs` reads are independent, and taken one after another they
made the budget job's fetch step a 34 s one. It keeps the serial contract
-- results in request order, a `FetchError` in its own slot -- and every
attempt is still charged to the client's budget, which `GhClient.get`'s
lock keeps exact however many threads are calling it. It also keeps the
serial *outcome* when that budget is short: it never lets a later read's
attempt take the slot an earlier read's retry would have used (#8499).

Standard library only, like the scripts it serves.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait

RETRY_ATTEMPTS = 3
RETRY_BACKOFF = 2.5

# Which failed-`gh` error texts are transient: a server 5xx, gh's own
# timeout phrasing, or a dropped connection. 4xx -- rate limits included
# -- never matches, and is never retried.
_TRANSIENT_ERROR = re.compile(r"HTTP 5\d\d|timed out|deadline exceeded|connection")


class FetchError(Exception):
    """Any reason the history could not be collected (never fatal)."""


class TransientError(FetchError):
    """A 5xx/timeout/connection failure worth one more attempt (#6214)."""


class GhClient:
    """A counted, timeout-bounded `gh api` caller with bounded retries."""

    def __init__(
        self, gh: str, timeout: int, max_calls: int, retry_sleep: float = 2.0
    ) -> None:
        self.gh = gh
        self.timeout = timeout
        self.max_calls = max_calls
        self.retry_sleep = retry_sleep
        self.calls = 0
        self._budget_lock = threading.Lock()

    def get(self, path: str) -> object:
        """One logical read: up to `RETRY_ATTEMPTS` attempts when the
        failure was transient (#6214), backing off geometrically by
        `retry_sleep` seconds (2 s then 5 s by default; no sleeping when
        it is 0). Every attempt is charged to the API-call budget, so
        exhausting that budget mid-retry raises exactly like any other
        over-budget call."""
        outcome, _ = self.read(path)
        if isinstance(outcome, FetchError):
            raise outcome
        return outcome

    def read(self, path: str) -> tuple[object | FetchError, int]:
        """`get` as a value: the payload, or the `FetchError` `get` would
        have raised, and how many attempts were charged to the budget for
        it (0 when the budget was already spent). `get_many` needs the
        count to know how much of the budget its reads still in flight can
        take."""
        for attempt in range(1, RETRY_ATTEMPTS + 1):
            with self._budget_lock:
                if self.calls >= self.max_calls:
                    exhausted = FetchError(
                        f"API call budget of {self.max_calls} exhausted"
                    )
                    return exhausted, attempt - 1
                self.calls += 1
            try:
                return self._attempt(path), attempt
            except TransientError as exc:
                if attempt == RETRY_ATTEMPTS:
                    return exc, attempt
                delay = self.retry_sleep * RETRY_BACKOFF ** (attempt - 1)
                if delay > 0:
                    time.sleep(delay)
            except FetchError as exc:
                return exc, attempt
        return FetchError("retry loop finished without a verdict"), RETRY_ATTEMPTS

    def _attempt(self, path: str) -> object:
        try:
            proc = subprocess.run(
                [self.gh, "api", "-H", "Accept: application/vnd.github+json", path],
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise TransientError(f"`{self.gh} api {path}` failed: {exc}") from exc
        except OSError as exc:
            raise FetchError(f"`{self.gh} api {path}` failed: {exc}") from exc
        if proc.returncode != 0:
            detail = proc.stderr.strip()[:200]
            error = TransientError if _TRANSIENT_ERROR.search(detail) else FetchError
            raise error(f"`{self.gh} api {path}` exited {proc.returncode}: {detail}")
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise FetchError(
                f"`{self.gh} api {path}` returned non-JSON: {exc}"
            ) from exc


def get_many(
    client: GhClient, paths: list[str], workers: int = 4
) -> list[object | FetchError]:
    """`client.get` for every path, `workers` at a time, in `paths` order.

    Results come back in request order whatever order the calls complete in,
    and a `FetchError` on one path is returned in that path's slot -- the
    caller decides what a missing read means -- instead of failing the
    batch, exactly as a serial loop with `except FetchError: continue`
    behaved.

    **The reads that survive a short budget are the serial loop's.** A
    serial fetch spends the budget on earlier paths first, retries
    included; issued naively at once, a later read's first attempt can take
    the slot an earlier read's retry needed, so a different run is kept
    (#8499). A read therefore starts only while every read in flight, and
    this one, could still make all `RETRY_ATTEMPTS` of its attempts inside
    what the budget has left when `get_many` began (`allowance`) -- so none
    can be refused for budget, whatever order the calls land in. When the
    allowance runs low the remaining reads go out one at a time, each
    against exactly the budget the serial loop would have left it, and
    the outcome (payloads, errors, `client.calls`) is the serial loop's.
    With room to spare the window stays full. Assumes `client` is not read
    from elsewhere while this runs.
    """
    allowance = client.max_calls - client.calls
    results: list[object] = [None] * len(paths)
    running: dict[Future[tuple[object | FetchError, int]], int] = {}
    spent = 0  # attempts charged by the reads that have finished
    queued = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while queued < len(paths) or running:
            covered = spent + RETRY_ATTEMPTS * (len(running) + 1) <= allowance
            if queued < len(paths) and (
                not running or (len(running) < workers and covered)
            ):
                running[pool.submit(client.read, paths[queued])] = queued
                queued += 1
                continue
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                index = running.pop(future)
                results[index], attempts = future.result()
                spent += attempts
    return results

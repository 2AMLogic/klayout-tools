"""A staged batch job its client stopped waiting for (issue #11334).

A launch the fleet refuses for capacity leaves the job it staged -- the
uploaded ``job.json`` and descriptor -- on the fleet, where it may still hold
a launch reservation. ``klt sim`` does not withdraw it on the way out: the
manual ``cancel`` verb also terminates an instance that had started, and the
queued-only ``cancel-queued`` is not on every provisioner (#10053). So the
client that stops waiting names the job on stderr instead -- a lone job's
launch whose ``--wait-for-capacity`` ran out (:func:`staged_job_message`,
printed by :func:`klayout_tools.sim_batch_capacity_watch.launch_single_job`),
or a set member whose capacity wait and retries are spent
(:func:`announce_staged_jobs`, from
:func:`klayout_tools.sim_set_member.run_with_capacity_retries`): its id, its
disposition as this client knows it, and the two commands that read and clear
it. The evidence is a submit that succeeded and a launch that was refused,
never a read of the fleet after the refusal, so a job last seen queued is
reported in qualified terms.

The module also holds the escaping of strings from outside ``klt`` that the
set's stderr notices share (issues #10741, #10770): a request path, a job id
or a state the fleet reported.
"""

from __future__ import annotations

import os
import shlex
from typing import Any

from ._broken_pipe import print_best_effort
from .sim_batch_contract import BATCH_TERMINAL_STATES


def _escaped(value: object) -> str:
    """``value`` with each control character as a visible escape, for a text
    row or notice that names a string from outside ``klt`` (issue #10741): a
    member file name, a job id or state the fleet reported, an error message.
    Imported on use: the ``cli`` package imports this module."""
    from .cli._stdout_encoding import escaped

    return escaped(value)


def _shell_arg(value: str) -> str:
    """Quote a recovery command's argument on one physical terminal line."""
    if _escaped(value) == value:
        return shlex.quote(value)
    # $'...' restores control bytes in the shell without printing them literally.
    text = os.fsencode(value).decode("latin-1").encode("unicode_escape").decode()
    return "$'" + text.replace("'", "\\'") + "'"


def _ids(job_ids: list[str]) -> str:
    """Job ids as a notice lists them, each fitted as :func:`_escaped` does
    (issue #10770): they are the fleet's strings, not ``klt``'s own."""
    return _escaped(", ".join(job_ids))


def staged_advice(request: str | None, job_ids: list[str]) -> str:
    """How to read and clear ``job_ids``: ``klt sim --job-status`` then
    ``klt sim --cancel``, with ``request`` -- a set member's file -- naming
    the fleet they resolve on. One job is named in both commands; several are
    read and cleared one at a time."""
    where = f" {_shell_arg(request)}" if request is not None else ""
    if len(job_ids) == 1:
        job = _shell_arg(job_ids[0])
        return (
            f"check it with klt sim{where} --job-status {job}; "
            f"cancel it with klt sim{where} --cancel {job}"
        )
    return (
        f"check each with klt sim{where} --job-status <job id>; "
        f"cancel each with klt sim{where} --cancel <job id>"
    )


def _disposition(queued: bool, many: bool) -> str:
    """What this client knows of the jobs it leaves: queued as far as it
    observed, or listed with an instance by the fleet."""
    if not queued:
        it = "they" if many else "it"
        return (
            f"left submitted and not collected by this client -- the fleet listed an "
            f"instance for {it}, so {it} may be running uncollected"
        )
    if many:
        return (
            "left submitted, not launched and not withdrawn by this client -- as "
            "far as it observed they are queued (pending) and may still hold "
            "launch reservations"
        )
    return (
        "left submitted, not launched and not withdrawn by this client -- as far "
        "as it observed the job remains queued (pending) and may still hold a "
        "launch reservation"
    )


def staged_job_message(job_id: str, code: str, reason: str) -> str:
    """The stderr line for a lone job whose launch ended in ``code`` after
    ``reason`` (why nothing more was waited for), naming the job it leaves."""
    job = _ids([job_id])
    return (
        f"klt sim: batch job {job}: launch refused [{code}] -- {reason}; "
        f"batch job {job} {_disposition(True, False)}; "
        f"{staged_advice(None, [job_id])}"
    )


def staged_jobs_message(
    request: str, job_ids: list[str], *, code: str, queued: bool
) -> str:
    """The stderr line for the jobs a set member leaves when it stops waiting
    with ``code``: each is queued as far as this client observed, or the
    fleet listed an instance for it (``queued`` false)."""
    return (
        f"klt sim: notice: {_escaped(request)}: batch job {_ids(job_ids)} ({code}) "
        f"{_disposition(queued, len(job_ids) > 1)}; "
        f"{staged_advice(request, job_ids)}"
    )


def left_on_fleet(tracker: Any) -> tuple[list[str], bool]:
    """The jobs a member that stopped waiting for capacity leaves on the
    fleet, and whether they are last seen queued: its outstanding jobs, or
    -- without a ``--capacity-retries`` pass, which holds none -- every job
    last seen ``pending``; those that reached a terminal state are not left.
    An outstanding job already named on stderr by an earlier notice is not
    named again: only the outstanding IDs are, and they alone."""
    states = {row["job_id"]: row["last_state"] for row in tracker.summary(None)}
    left = [
        job_id
        for job_id in (tracker.outstanding_jobs or list(states))
        if states.get(job_id) not in BATCH_TERMINAL_STATES
    ]
    return left, all(states.get(job_id) == "pending" for job_id in left)


def announce_staged_jobs(
    request: str, job_ids: list[str], queued: bool, *, code: str
) -> None:
    """Name on stderr the jobs ``request`` leaves on the fleet with ``code``."""
    if job_ids:
        print_best_effort(
            staged_jobs_message(request, job_ids, code=code, queued=queued)
        )

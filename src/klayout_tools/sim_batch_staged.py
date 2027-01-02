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
disposition as this client knows it, and how to inspect or clear it. The
submit and launch refusal alone establish only a qualified queued disposition;
an unknown launch outcome or evidence of an allocation needs a different
notice.

The module also holds the escaping of strings from outside ``klt`` that the
set's stderr notices share (issues #10741, #10770): a request path, a job id
or a state the fleet reported.
"""

from __future__ import annotations

from typing import Any

from ._broken_pipe import print_best_effort
from .sim_batch_refusal import LAUNCH_UNKNOWN, RETRYABLE_LAUNCH_CODES, shell_arg


def _escaped(value: object) -> str:
    """``value`` with each control character as a visible escape, for a text
    row or notice that names a string from outside ``klt`` (issue #10741): a
    member file name, a job id or state the fleet reported, an error message.
    Imported on use: the ``cli`` package imports this module."""
    from .cli._stdout_encoding import escaped

    return escaped(value)


def _ids(job_ids: list[str]) -> str:
    """Job ids as a notice lists them, each fitted as :func:`_escaped` does
    (issue #10770): they are the fleet's strings, not ``klt``'s own."""
    return _escaped(", ".join(job_ids))


def staged_advice(request: str | None, job_id: str, *, queued: bool = True) -> str:
    """Inspect on the original request's fleet; suggest cancel for queued jobs."""
    where = shell_arg(request) if request is not None else "'<request>'"
    job = shell_arg(job_id)
    advice = f"check it with klt sim {where} --job-status {job}"
    if queued:
        advice += f"; cancel it with klt sim {where} --cancel {job}"
    if request is None:
        advice += " (replace <request> with the original request file path)"
    return advice


_QUEUED = (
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
        f"batch job {job} {_QUEUED}; {staged_advice(None, job_id)}"
    )


def launch_evidence(job: dict[str, Any], code: str | None) -> str | None:
    """Why this tracked job may already run on an instance, or ``None``. The
    fleet's manual cancel would terminate that instance."""
    if job.get("allocation_confirmed"):
        return "the fleet confirmed an allocation"
    if job["last_state"] != "pending":
        return f"the last observed state was {_escaped(job['last_state'])}"
    if job.get("launch_acknowledged"):
        return "the launch was acknowledged but allocation is unconfirmed"
    if code == LAUNCH_UNKNOWN or job.get("launch_timed_out"):
        return "the paid launch timed out and the job may still start"
    return None


def staged_member_message(
    request: str, job_id: str, job: dict[str, Any], *, code: str | None
) -> str:
    """Describe one uncollected job using only its own launch and fleet evidence."""
    evidence = launch_evidence(job, code)
    if evidence is None and code not in RETRYABLE_LAUNCH_CODES:
        evidence = "the launch outcome is unconfirmed"
    disposition = (
        f"left submitted and not collected by this client -- {evidence}. "
        "The job may be running uncollected"
        if evidence
        else _QUEUED
    )
    label = f" ({_escaped(code)})" if code else ""
    return (
        f"klt sim: notice: {_escaped(request)}: batch job {_escaped(job_id)}{label} "
        f"{disposition}; {staged_advice(request, job_id, queued=evidence is None)}"
    )


def announce_staged_jobs(
    request: str, jobs: dict[str, dict[str, Any]], *, refusal: str | None = None
) -> None:
    """Only a lone job can inherit a refusal raised by the member itself."""
    fallback = refusal if len(jobs) == 1 else None
    for job_id, job in jobs.items():
        outcome = job.get("launch_error", fallback)
        print_best_effort(staged_member_message(request, job_id, job, code=outcome))

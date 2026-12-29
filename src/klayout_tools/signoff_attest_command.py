"""Running one declared ``klt signoff --attest`` command, plus the two
host-specific side-channels a run feeds (split out of :mod:`.signoff_attest`
for the file-size ratchet; issues #4848, #5817).

A check dict built by :mod:`.signoff_attest` carries only reproducible,
host-independent facts, because the envelope -- and its content hash -- must
be identical on every host. Two facts about a command run are therefore held
out of band here (never in a check dict built by an attestation builder), and
the CLI adds them to the *live* ``--format json`` result only, after any
``--output`` write and ``--check`` diff:

- a failing command's bounded output tail (``output_tail``, issue #4698);
- the observed wall time of every command that launched, passing, failing or
  timed-out alike (``duration_s``, issue #5817);
- which ledger entry served a command that was not launched at all
  (``reused``, issue #8481), plus the report of the ledger write for one
  that was -- the wrapper ``klt signoff --record-run`` reads that report,
  an attestation never does;
- why ``--retry-failed`` launched a command an earlier run had passed
  (``launched_again``, issue #11132);
- a warning a passing command printed (``warnings``, issue #10799): the
  whole merged output is read for it, where the tail above is kept for
  failures only;
- the batch jobs the command's child ``klt`` processes published
  (``batch_jobs``, issue #11686), read from the launch's batch job ledger
  (:mod:`.signoff_attest_env`) once the command ended, a timed-out one too.

None is ever written to an ``-o`` file, appears in a ``--check`` diff, or
is produced by an attestation builder: a wall-clock value never repeats, so
either inside the envelope would rewrite the committed bytes on every run and
read as permanent drift.
"""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from . import signoff_attest_ledger as ledger
from . import signoff_attest_retry as retry
from ._engine_proc import run_with_group_stop
from .signoff_attest_env import batch_job_ledger, command_env, scratch_argv
from .signoff_attest_warnings import printed_warnings
from .signoff_base import _COMMAND_EVIDENCE_TIMEOUT_S, using_checkout_index


@dataclass(frozen=True)
class CommandEvidence:
    """Host-specific live evidence for one command check occurrence."""

    duration_s: float | None = None
    output_tail: str = ""
    reused: dict[str, Any] | None = None
    carried: dict[str, Any] | None = None
    launched_again: dict[str, Any] | None = None
    warnings: tuple[dict[str, str], ...] = ()
    batch_jobs: tuple[dict[str, Any], ...] = ()


# Bounded tail of a failing command's captured output (issue #4698). Held out
# of band (never in a check dict built by an attestation builder) because it
# is host-specific and the envelope -- and its content hash -- must stay
# reproducible. The CLI adds it to the live ``--format json`` result via
# :func:`attach_output_tails`, after any ``--output`` write and ``--check``
# diff.
_OUTPUT_TAIL_MAX_LINES = 20
_OUTPUT_TAIL_MAX_BYTES = 2048
_failed_output: dict[tuple[tuple[str, ...], str], str] = {}
_last_evidence: CommandEvidence | None = None
_check_evidence: dict[int, tuple[Mapping[str, Any], CommandEvidence]] = {}


def _bound_evidence(check: Mapping[str, Any]) -> CommandEvidence | None:
    bound = _check_evidence.get(id(check))
    return bound[1] if bound is not None else None


def bind_check_evidence(check: dict[str, Any]) -> dict[str, Any]:
    """Bind the evidence of the command run that just produced ``check`` to
    this specific check occurrence, and mark ledger-sourced results in the
    envelope itself (``"ledger_sourced": True``), plus ``"carried"`` when
    ``--retry-failed`` took it from an earlier run.

    Preserving evidence per check occurrence avoids collisions when two
    checks share ``argv`` and ``cwd`` (different timeouts or nonadjacent
    runs after a checkout change)."""
    evidence = _last_evidence
    if evidence is not None:
        _check_evidence[id(check)] = (check, evidence)
        if evidence.reused is not None:
            check["ledger_sourced"] = True
        if evidence.carried is not None:
            check["carried"] = dict(evidence.carried)
    return check


def copy_check_evidence(
    source: Mapping[str, Any], target: dict[str, Any]
) -> dict[str, Any]:
    """Carry bound per-check evidence from ``source`` to ``target`` (used
    when :mod:`.signoff_candidate` re-emits a flagged check as
    ``candidate_mismatch``)."""
    bound = _check_evidence.get(id(source))
    if bound is not None:
        _check_evidence[id(target)] = (target, bound[1])
    return target


def _bounded_tail(text: str) -> str:
    lines = text.rstrip().splitlines()[-_OUTPUT_TAIL_MAX_LINES:]
    tail = "\n".join(lines)
    encoded = tail.encode("utf-8")
    if len(encoded) > _OUTPUT_TAIL_MAX_BYTES:
        tail = encoded[-_OUTPUT_TAIL_MAX_BYTES:].decode("utf-8", errors="replace")
    return tail


def failed_output_tail(check: Mapping[str, Any]) -> str:
    """Bounded tail of the captured stdout+stderr of the failing command
    ``check`` in the most recent attestation run, or ``""`` (a passing,
    skipped or unlaunchable check has none)."""
    bound = _bound_evidence(check)
    if bound is not None:
        return bound.output_tail
    if check.get("check") == "command" and _check_evidence:
        return ""
    return _failed_output.get(
        (tuple(check.get("argv") or ()), check.get("cwd", "")), ""
    )


def attach_output_tails(envelope: Mapping[str, Any]) -> None:
    """Add the additive ``output_tail`` string to each failing command check of
    ``envelope`` (in place). Live-result only: call after the envelope has
    been written or diffed, never before."""
    for check in (envelope.get("attestation") or {}).get("checks") or []:
        if check.get("check") == "command" and not check.get("passed"):
            tail = failed_output_tail(check)
            if tail:
                check["output_tail"] = tail


def reset_failed_output() -> None:
    """Forget every recorded output tail. Called at the start of each
    attestation build: a tail marks the run that produced it, so a later
    build in the same process -- one that skips or carries a check without
    re-running it -- must never serve this build's tail to a check that did
    not run (issue #6804). (The per-key ``pop`` in :func:`_run_command`
    alone cannot give that guarantee: a skipped command is never entered,
    so its key would keep the previous build's tail alive.)"""
    _failed_output.clear()


# Observed wall time of each command this run launched, in seconds rounded to
# one decimal (issue #5817). Held out of band exactly like ``_failed_output``
# above, and for the same reason -- see the module docstring. The CLI adds it
# to the live ``--format json`` result via :func:`attach_durations`, after any
# ``--output`` write and ``--check`` diff. Unlike the tail it attaches to
# passing checks too: a passing check drifting toward its declared budget is
# the failure this field exists to surface before the timeout does.
_durations: dict[tuple[tuple[str, ...], str], float] = {}


def reset_durations() -> None:
    """Forget every recorded wall time. Called at the start of each
    attestation build: a duration marks the run that produced it, so a later
    build in the same process -- one that skips or carries a check without
    re-running it -- must never serve this build's value to a check that did
    not run. (The per-key ``pop`` in :func:`_run_command` alone cannot give
    that guarantee: a skipped command is never entered, so its key would keep
    the previous build's value alive.)"""
    _durations.clear()


def record_duration(key: tuple[tuple[str, ...], str], started: float) -> float:
    """Record the wall time since ``started`` (a ``time.monotonic()`` reading)
    for the command run identified by ``key``. The timeout path records too:
    the observed time is the interesting number precisely when the budget was
    hit. Only a command that never launched (``OSError``) records nothing."""
    elapsed = round(time.monotonic() - started, 1)
    _durations[key] = elapsed
    return elapsed


def command_duration(check: Mapping[str, Any]) -> float | None:
    """Observed wall time in seconds of the command ``check`` in the most
    recent attestation run, or ``None`` (never launched, skipped, reused from
    the ledger, or carried from the committed envelope)."""
    bound = _bound_evidence(check)
    if bound is not None:
        return bound.duration_s
    if check.get("check") == "command" and _check_evidence:
        return None
    return _durations.get((tuple(check.get("argv") or ()), check.get("cwd", "")))


# The warnings each command this run launched printed (issue #10799): a
# passing command's included, since a warning that leaves the exit code alone
# is otherwise reported nowhere. Read from the whole merged output, unlike the
# tail above, and attached to passing and failing checks alike.
_warnings: dict[tuple[tuple[str, ...], str], tuple[dict[str, str], ...]] = {}


def command_warnings(check: Mapping[str, Any]) -> tuple[dict[str, str], ...]:
    """The ``{"code", "file"}`` warnings the command ``check`` printed in the
    most recent attestation run, or ``()``."""
    bound = _bound_evidence(check)
    if bound is not None:
        return bound.warnings
    if check.get("check") == "command" and _check_evidence:
        return ()
    return _warnings.get((tuple(check.get("argv") or ()), check.get("cwd", "")), ())


def attach_warnings(envelope: Mapping[str, Any]) -> None:
    """Add the additive ``warnings`` list to each command check of
    ``envelope`` that printed one (in place) -- a passing check included.
    Live-result only: call after the envelope has been written or diffed,
    never before."""
    for check in (envelope.get("attestation") or {}).get("checks") or []:
        if check.get("check") == "command":
            warnings = command_warnings(check)
            if warnings:
                check["warnings"] = [dict(warning) for warning in warnings]


def attach_durations(envelope: Mapping[str, Any]) -> None:
    """Add the additive ``duration_s`` float to each command check of
    ``envelope`` that this run actually launched (in place) -- passing,
    failing and timed-out alike. Live-result only: call after the envelope
    has been written or diffed, never before."""
    for check in (envelope.get("attestation") or {}).get("checks") or []:
        if check.get("check") == "command":
            duration = command_duration(check)
            if duration is not None:
                check["duration_s"] = duration


# The cross-process ledger (issue #8481, :mod:`.signoff_attest_ledger`). A
# command served from it launches nothing, so it records neither a tail nor
# a wall time above: the record's own outcome is replayed, and the fact that
# it was replayed -- which entry, the HEAD it is bound to, when it was
# written -- is held here and attached to the live ``--format json`` result
# only, like the two channels above. ``_recorded`` holds the report of the
# ledger write for a command this run launched; only the ``--record-run``
# wrapper reads it, and an attestation never does.
_reused: dict[tuple[tuple[str, ...], str], dict[str, Any]] = {}
_recorded: dict[tuple[tuple[str, ...], str], dict[str, Any]] = {}


def _key(check: Mapping[str, Any]) -> tuple[tuple[str, ...], str]:
    return (tuple(check.get("argv") or ()), check.get("cwd", ""))


def reset_reuse() -> None:
    """Forget every reuse and every ledger-write report. Called at the start
    of each attestation build, like the resets above (issues #5817, #6804):
    a later build in the same process must never serve an earlier build's
    evidence to a check that did not run."""
    _reused.clear()
    _recorded.clear()


def command_reuse(check: Mapping[str, Any]) -> dict[str, Any] | None:
    """Ledger-reuse evidence for ``check`` in the most recent attestation
    run, or ``None`` when the command was launched, skipped or carried."""
    bound = _bound_evidence(check)
    if bound is not None:
        return dict(bound.reused) if bound.reused is not None else None
    if check.get("check") == "command" and _check_evidence:
        return None
    evidence = _reused.get(_key(check))
    return dict(evidence) if evidence is not None else None


def attach_reuse(envelope: Mapping[str, Any]) -> None:
    """Add the additive ``reused`` object to each command check of
    ``envelope`` that this run served from the ledger instead of launching
    (in place). Live-result only: call after the envelope has been written or
    diffed, never before."""
    for check in (envelope.get("attestation") or {}).get("checks") or []:
        if check.get("check") == "command":
            evidence = command_reuse(check)
            if evidence is not None:
                check["reused"] = evidence


def attach_launched_again(envelope: Mapping[str, Any]) -> None:
    """Add the additive ``launched_again`` object to each command check of
    ``envelope`` that ``--retry-failed`` launched although an earlier run had
    passed it (in place). Live-result only, like :func:`attach_reuse`."""
    for check in (envelope.get("attestation") or {}).get("checks") or []:
        bound = _bound_evidence(check)
        if bound is not None and bound.launched_again is not None:
            check["launched_again"] = dict(bound.launched_again)


def attach_batch_jobs(envelope: Mapping[str, Any]) -> None:
    """Add the additive ``batch_jobs`` list to each command check of
    ``envelope`` whose launch published batch jobs (in place, issue #11686),
    passing, failing and timed-out alike; a skipped, carried or ledger-served
    check launched nothing and keeps no such field. Live-result only: call
    after the envelope has been written or diffed, never before."""
    for check in (envelope.get("attestation") or {}).get("checks") or []:
        bound = _bound_evidence(check)
        if bound is not None and bound.batch_jobs:
            check["batch_jobs"] = [dict(job) for job in bound.batch_jobs]


def recorded_run(check: Mapping[str, Any]) -> dict[str, Any] | None:
    """The ledger write for the command ``check`` in the most recent run --
    the evidence :func:`attach_reuse` describes, or ``{"error": <reason>}``
    when nothing could be written -- or ``None`` when the ledger is inert."""
    return _recorded.get(_key(check))


def reset_command_side_channels() -> None:
    """Start-of-build reset for every live side channel: forget every
    recorded output tail, wall time, ledger reuse and printed warning, so a
    later build in the same process cannot serve an earlier build's values to
    a check it did not run (issues #5817, #6804, #8481, #10799). Each
    attestation builder calls this once from its single reset line --
    :mod:`.signoff_attest` sits at its file-size ceiling, so the per-channel
    resets compose here rather than growing every call site."""
    global _last_evidence
    reset_failed_output()
    reset_durations()
    reset_reuse()
    _warnings.clear()
    retry.reset()
    _check_evidence.clear()
    _last_evidence = None


def _run_command(
    root: str, spec: Mapping[str, Any], *, reuse: bool = True
) -> CommandOutcome:
    """Run one declared command; return ``(exit_status, error)``. ``error``
    is ``"launch_failed"``/``"timeout"`` (stable tokens, not host-specific
    messages, so the envelope stays reproducible) or ``None``. A failing
    command's output tail is kept for :func:`failed_output_tail`; every
    launched command's wall time is kept for :func:`command_duration`, and
    the warnings it printed for :func:`command_warnings`.

    With ``$KLT_SIGNOFF_ATTEST_LEDGER`` set and ``reuse`` (issue #8481), a
    result klt recorded earlier in this job for the same command on a
    provably unchanged tree is served instead of launching, and every launch
    is recorded. ``reuse=False`` is the ``--record-run`` wrapper's form: it
    always launches. ``--retry-failed`` narrows what is served
    (:func:`~.signoff_attest_retry.screen`)."""
    global _last_evidence
    key = (tuple(spec["argv"]), spec["cwd"])
    for channel in (_failed_output, _durations, _reused, _recorded, _warnings):
        channel.pop(key, None)
    _last_evidence = CommandEvidence()
    if spec.get("takes_candidate") or using_checkout_index():
        # Neither the staged candidate nor the Git index is in the ledger's
        # fingerprint. A resolution must neither reuse nor seed a result for
        # an ordinary run that may use a different index.
        return _launch(root, spec, key)
    if not reuse:
        return _launch_and_record(root, spec, key)
    screened = retry.screen(root, spec, ledger.consult(root, spec))
    if screened.serve is not None:
        return _from_ledger(key, screened.serve, screened.carried)
    outcome = _launch_and_record(root, spec, key)
    _last_evidence = replace(_last_evidence, launched_again=screened.launched_again)
    return outcome


def _launch_and_record(
    root: str, spec: Mapping[str, Any], key: tuple[tuple[str, ...], str]
) -> CommandOutcome:
    outcome = _launch(root, spec, key)
    if ledger.ledger_directory() is not None:
        _recorded[key] = ledger.record(
            root, spec, outcome, _failed_output.get(key, ""), _warnings.get(key, ())
        )
        retry.note_recorded(_recorded[key])
    return outcome


def _launch(
    root: str, spec: Mapping[str, Any], key: tuple[tuple[str, ...], str]
) -> CommandOutcome:
    """The launch itself: the same one for a declared check and for the
    ``--record-run`` wrapper, so a record describes exactly what an
    attestation would have run.

    A ``{klt_scratch}`` token in ``argv`` is substituted here and only here
    (issue #11139); ``spec`` and ``key`` keep it verbatim. The batch job ledger
    (issue #11686) is read back however the launch ended."""
    global _last_evidence
    cwd = os.path.join(root, spec["cwd"]) if spec["cwd"] != "." else root
    started = time.monotonic()
    with batch_job_ledger() as ledger:
        try:
            with scratch_argv(root, spec["argv"]) as argv:
                completed = run_with_group_stop(  # issue #11165
                    argv,
                    cwd=cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=spec.get("timeout_s", _COMMAND_EVIDENCE_TIMEOUT_S),
                    check=False,
                    env=command_env(bool(spec.get("takes_candidate")), ledger),
                )
        except subprocess.TimeoutExpired:
            _last_evidence = CommandEvidence(
                duration_s=record_duration(key, started), batch_jobs=ledger.collect()
            )
            return None, "timeout"
        except OSError:
            _last_evidence = CommandEvidence(batch_jobs=ledger.collect())
            return None, "launch_failed"
    duration = record_duration(key, started)
    text = completed.stdout.decode("utf-8", errors="replace")
    tail = ""
    if completed.returncode != 0:
        tail = _bounded_tail(text)
        if tail:
            _failed_output[key] = tail
    warnings = tuple(printed_warnings(text))
    if warnings:
        _warnings[key] = warnings
    _last_evidence = replace(
        CommandEvidence(duration_s=duration, output_tail=tail, warnings=warnings),
        batch_jobs=ledger.jobs,
    )
    return completed.returncode, None


def _from_ledger(
    key: tuple[tuple[str, ...], str],
    recorded: ledger.Recorded,
    carried: dict[str, Any] | None,
) -> CommandOutcome:
    """Serve a ledger hit exactly as the launch that produced it reported
    it: same exit status and error token, for a failing command the same
    bounded tail, and the same warnings. No wall time is recorded -- nothing
    launched."""
    global _last_evidence
    tail = (
        recorded.output_tail
        if recorded.exit_status != 0 and recorded.output_tail
        else ""
    )
    if tail:
        _failed_output[key] = tail
    _reused[key] = recorded.evidence
    if recorded.warnings:
        _warnings[key] = recorded.warnings
    _last_evidence = CommandEvidence(
        output_tail=tail,
        reused=dict(recorded.evidence),
        carried=carried,
        warnings=recorded.warnings,
    )
    return recorded.exit_status, recorded.error


CommandOutcome = tuple[int | None, str | None]


def new_command_runner() -> Callable[[str, Mapping[str, Any]], CommandOutcome]:
    """Share consecutive matching launches within this attestation build.

    ``takes_candidate`` (issue #8413) is part of the match: a flagged command
    reads the staged candidate envelope and an unflagged one must never see
    it, so two declarations with equal ``argv`` but different flags are two
    launches, in either order."""
    reset_command_side_channels()
    previous: tuple[str, str, tuple[str, ...], float, bool] | None = None
    outcome: CommandOutcome = (None, None)
    cached_evidence: CommandEvidence | None = None

    def run(root: str, spec: Mapping[str, Any]) -> CommandOutcome:
        global _last_evidence
        nonlocal previous, outcome, cached_evidence
        key = (
            root,
            spec["cwd"],
            tuple(spec["argv"]),
            spec.get("timeout_s", _COMMAND_EVIDENCE_TIMEOUT_S),
            bool(spec.get("takes_candidate")),
        )
        if key != previous:
            outcome = _run_command(root, spec)
            cached_evidence = _last_evidence
            previous = key
        else:
            _last_evidence = cached_evidence
        return outcome

    return run

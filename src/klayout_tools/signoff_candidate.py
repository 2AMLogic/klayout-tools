"""The two-pass mint for a ``takes_candidate`` command (issue #8413).

A ``klt signoff --attest`` command check that audits the *committed*
baseline -- it re-hashes the committed envelope against the tree, or
re-derives a record that pins the envelope's ``status`` / ``passed_count`` --
can never pass while the envelope is being re-minted: the committed envelope
is stale until the new one is written, and the new one is written only when
that command passes. Re-attesting after an inventoried file changed therefore
had no supported order of operations.

The inventory marks such a command ``takes_candidate: true``, and this module
runs that mint in two passes over one assembly -- the ``assemble`` callable
:func:`~klayout_tools.signoff_attest.build_attestation` builds, which runs the
checks and returns the envelope, taking the per-spec ``command`` it calls for
each declared command:

- **Pass 1** runs every unflagged command and records each check by call
  ordinal (the order is deterministic for fixed inputs). A flagged command
  gets a passing placeholder and is not run; one that is carried (a
  ``local_only`` command under ``--check`` / ``--skip-local-only``) is carried
  as today. The envelope assembled here is the **candidate**: byte for byte
  what ``-o`` would write if every flagged command passed and nothing moved.
- **Staging.** The candidate's exact ``--output`` bytes are written to a
  run-scoped scratch file outside the repository, whose absolute path each
  flagged command reads as ``$KLT_ATTEST_CANDIDATE``
  (:mod:`.signoff_attest_env`). ``argv`` is unchanged, so the recorded check
  stays host-independent and the path never enters the envelope.
- **Pass 2** re-enters ``assemble`` twice. On the first re-entry every
  unflagged call replays its pass-1 check (nothing runs twice) and every
  flagged command really runs, once. Within one assembly the artifact
  measurements precede the commands, so the second re-entry replays
  everything -- the flagged checks as the first re-entry produced them -- and
  is the one that re-takes every non-command measurement: file hashes, git
  sources, the input binding, pins, all *after* the flagged commands
  finished. That is what makes a moved file visible. The envelope it
  assembles is the one compared, and the one returned.
- **Equality.** A flagged command that exited non-zero or timed out is an
  ordinary failure and its outcome stands. Otherwise the pass-2 envelope must
  render byte-identical to the candidate: if an inventoried file changed under
  the audit, one more replay re-emits every flagged check with ``exit_status:
  0``, ``passed: false`` and ``error: "candidate_mismatch"`` (a stable token,
  like ``timeout``), so ``status`` is ``fail`` and ``_self_check`` still sees
  a consistent envelope. A pass is only ever minted when the audit saw
  exactly the envelope that gets written.

Execution order moves -- flagged commands run after every unflagged one --
but declaration order inside the envelope does not. With no flagged command
the pass-1 envelope is returned untouched, so an inventory without the flag
mints the bytes it always did.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .signoff_attest import _command_check, _skipped_check, render_envelope
from .signoff_attest_command import (
    CommandOutcome,
    bind_check_evidence,
    copy_check_evidence,
)
from .signoff_attest_env import klt_shim_scope, stage_candidate
from .signoff_records import committed_view, lines_from_checks, render_records

#: The per-spec callable ``assemble`` calls for every declared command, and
#: the launcher a mint's one runner hands it: ``(exit_status, error)``.
Command = Callable[..., dict[str, Any]]
Runner = Callable[[str, Mapping[str, Any]], CommandOutcome]

#: A flagged command's pass-1 stand-in: the outcome of a command that has not
#: run yet, written as a pass.
_PLACEHOLDER = (0, None)

#: ``error`` token of a flagged command that passed while its own run moved
#: the envelope it audited.
MISMATCH = "candidate_mismatch"


def _runs_for_candidate(spec: Mapping[str, Any], carrying: bool) -> bool:
    """Whether this call is a flagged command that will really run against
    the candidate. A flagged ``local_only`` command under ``--check`` /
    ``--skip-local-only`` is carried, not run, so it takes no candidate."""
    return bool(spec.get("takes_candidate")) and not (
        carrying and spec.get("local_only")
    )


def _candidate_pass(
    assemble: Callable[[Command], dict[str, Any]],
    command: Command,
    carrying: bool,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[bool]]:
    """Pass 1: ``(candidate, every check by call ordinal, which of them stood
    in for a flagged command)`` -- see the module docstring."""
    recorded: list[dict[str, Any]] = []
    flagged: list[bool] = []

    def first(spec: Mapping[str, Any], role: str, **identity: Any) -> dict[str, Any]:
        takes = _runs_for_candidate(spec, carrying)
        flagged.append(takes)
        check = (
            _command_check(_PLACEHOLDER, spec, role, **identity)
            if takes
            else command(spec, role, **identity)
        )
        recorded.append(check)
        return check

    def stands_in(spec: Mapping[str, Any]) -> bool:
        return _runs_for_candidate(spec, carrying)

    first.silent_for = stands_in  # type: ignore[attr-defined]
    return assemble(first), recorded, flagged


def _replay(
    recorded: list[dict[str, Any]],
    flagged: list[bool],
    ran: dict[int, dict[str, Any]],
    command: Command,
    carrying: bool,
    mode: str,
) -> Command:
    """A later pass's ``command``. An unflagged call always replays its pass-1
    check. A flagged call in mode ``"run"`` really runs against the candidate
    and keeps its check in ``ran``; ``"replay"`` returns that check;
    ``"mismatch"`` re-emits it as ``candidate_mismatch``. Calls that launch
    nothing are marked for item 9's progress."""
    ordinals = iter(range(len(recorded)))

    def call(spec: Mapping[str, Any], role: str, **identity: Any) -> dict[str, Any]:
        index = next(ordinals)
        if not flagged[index]:
            return recorded[index]
        if mode == "run":
            ran[index] = command(spec, role, **identity)
        elif mode == "mismatch":
            previous = ran.get(index)
            updated = _command_check((0, MISMATCH), spec, role, **identity)
            ran[index] = (
                copy_check_evidence(previous, updated)
                if previous is not None
                else updated
            )
        return ran[index]

    def stands_in(spec: Mapping[str, Any]) -> bool:
        return mode != "run" or not _runs_for_candidate(spec, carrying)

    call.silent_for = stands_in  # type: ignore[attr-defined]
    return call


def _without_skipped(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """``candidate`` without the transient ``skipped`` marker of a carried
    command, which publication strips too
    (:func:`~.signoff_attest_carry.attest_carrying`)."""
    attestation = candidate["attestation"]
    checks = [
        {key: value for key, value in check.items() if key != "skipped"}
        for check in attestation["checks"]
    ]
    return {**candidate, "attestation": {**attestation, "checks": checks}}


def _stage(candidate: Mapping[str, Any]) -> None:
    """Stage what would be committed. In record format (issue #5945) that is
    two files: the judgment envelope and the records lines it names, which
    the repository does not hold until the audit has passed."""
    candidate = _without_skipped(candidate)
    if candidate["attestation"].get("record_format") is None:
        stage_candidate(render_envelope(candidate))
        return
    lines = lines_from_checks(candidate["attestation"]["checks"])
    stage_candidate(
        render_envelope(committed_view(candidate)),
        render_records(lines, candidate["source"]),
    )


def build_envelope(
    assemble: Callable[[Command], dict[str, Any]],
    run: Runner,
    root: str,
    committed_checks: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Mint the envelope inside one declared-command scope: pass 1 as is when
    nothing is flagged, otherwise the staged multi-pass mint (see the module
    docstring). ``run`` is the mint's one command launcher -- shared by every
    pass, since a fresh runner would erase the earlier passes' durations and
    output tails from the live result -- and ``committed_checks`` (the
    ``--check`` / ``--skip-local-only`` path) makes ``local_only`` commands
    carry instead of run."""
    carrying = committed_checks is not None

    def command(spec: Mapping[str, Any], role: str, **identity: Any) -> dict[str, Any]:
        if committed_checks is not None and spec.get("local_only"):
            return _skipped_check(spec, role, committed_checks, **identity)
        return bind_check_evidence(
            _command_check(run(root, spec), spec, role, **identity)
        )

    with klt_shim_scope():
        candidate, recorded, flagged = _candidate_pass(assemble, command, carrying)
        if not any(flagged):
            return candidate
        _stage(candidate)
        ran: dict[int, dict[str, Any]] = {}

        def replay(mode: str) -> Command:
            return _replay(recorded, flagged, ran, command, carrying, mode)

        assemble(replay("run"))
        envelope = assemble(replay("replay"))
        if all(check["passed"] for check in ran.values()) and (
            render_envelope(envelope) != render_envelope(candidate)
        ):
            envelope = assemble(replay("mismatch"))
        return envelope

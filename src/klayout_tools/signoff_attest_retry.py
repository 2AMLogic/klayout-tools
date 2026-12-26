"""``klt signoff --attest ... --retry-failed`` (issue #11132): resume an
attestation from the ledger (:mod:`.signoff_attest_ledger`).

Without the flag the ledger replays whatever it recorded, failures included
(issue #8481), and nothing here changes that. With it:

- a command whose recorded result is a failure (non-zero exit, ``timeout``,
  ``launch_failed``) is launched again;
- a recorded pass is carried only if the ledger would serve it anyway (same
  identity, same tree fingerprint) *and* the klt build that recorded it is the
  attesting one. A carried check says so, and when its result was recorded, in
  the envelope (``"carried": {"recorded_at": ...}``);
- a recorded pass that is *not* carried is reported in the live result
  (``launched_again``) and on stderr, so a resume that repeats everything
  says why.

A result this invocation observed itself is never one to retry or to carry:
the flag resumes an earlier run, it does not retry within one.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from . import signoff_attest_ledger as ledger
from ._broken_pipe import print_diagnostic

# Why an earlier pass was not carried: the ``launched_again.reason`` tokens.
TREE_CHANGED = "tree_changed"
HEAD_CHANGED = "head_changed"
TIMEOUT_CHANGED = "timeout_changed"
KLT_BUILD_DIFFERS = "klt_build_differs"
KLT_BUILD_UNRECORDED = "klt_build_unrecorded"
KLT_BUILD_UNIDENTIFIED = "klt_build_unidentified"


@dataclass(frozen=True)
class Screened:
    """What to do about one command: serve ``serve`` (``None``: launch it),
    mark the check ``carried``, or report it ``launched_again``."""

    serve: ledger.Recorded | None
    carried: dict[str, Any] | None = None
    launched_again: dict[str, Any] | None = None


_enabled = False
#: Ledger entries this attestation build wrote.
_written: set[str] = set()


def add_retry_failed_argument(parser: Any) -> None:
    """Register ``--retry-failed`` on the ``klt signoff`` parser."""
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help=(
            "with --attest (issue #11132): resume from the ledger named by "
            f"${ledger.LEDGER_ENV}, which must be set from the first attempt. "
            "Commands with a recorded failure run again; a recorded pass is "
            "carried only on an unchanged checkout and the same klt build. "
            "Refused with --check."
        ),
    )


def flag_problem(args: Any) -> str | None:
    """The refusal message for ``--retry-failed`` beside ``--check`` or
    without a ledger (``--attest`` presence is checked by the caller)."""
    if not getattr(args, "retry_failed", False):
        return None
    if getattr(args, "check", None) is not None:
        return (
            "--retry-failed cannot be combined with --check: --check replays a "
            "recorded failure as a failure and writes nothing"
        )
    if ledger.ledger_directory() is None:
        return (
            f"--retry-failed requires ${ledger.LEDGER_ENV}: the ledger "
            "directory the earlier attempt recorded into (set it from the "
            "first attempt; see docs/cli/signoff.md)"
        )
    return None


@contextmanager
def scope(enabled: bool) -> Iterator[None]:
    """Apply ``--retry-failed`` to every command launched inside."""
    global _enabled
    previous = _enabled
    _enabled = enabled
    try:
        yield
    finally:
        _enabled = previous


def reset() -> None:
    """Start-of-build reset: forget which entries an earlier build wrote."""
    _written.clear()


def note_recorded(report: Mapping[str, Any]) -> None:
    """Note a ledger write :func:`.signoff_attest_ledger.record` reported."""
    if "entry" in report:
        _written.add(report["entry"])


def screen(
    root: str, spec: Mapping[str, Any], recorded: ledger.Recorded | None
) -> Screened:
    """Decide what ``recorded`` -- :func:`.signoff_attest_ledger.consult`'s
    answer for ``spec`` -- is good for. Without the flag, exactly what it
    always was."""
    if not _enabled:
        return Screened(recorded)
    if recorded is None:
        screened = Screened(None, launched_again=_passed_over(root, spec))
    elif recorded.evidence["entry"] in _written:
        return Screened(recorded)
    elif (recorded.exit_status, recorded.error) != (0, None):
        return Screened(None)
    else:
        screened = _screen_pass(recorded)
    if screened.launched_again is not None:
        _announce(spec, screened.launched_again["reason"])
    return screened


def _screen_pass(recorded: ledger.Recorded) -> Screened:
    """Carry a pass the ledger would serve, unless the builds differ."""
    when = {"recorded_at": recorded.evidence["recorded_at"]}
    reason = _build_problem(recorded.klt_version)
    if reason is None:
        return Screened(recorded, carried=when)
    return Screened(None, launched_again={"reason": reason, **when})


def _build_problem(recorded: str | None) -> str | None:
    """Why the recording klt build is not the running one, or ``None``."""
    if recorded is None:
        return KLT_BUILD_UNRECORDED
    running = ledger.build_version()
    if not (_names_a_build(recorded) and _names_a_build(running)):
        return KLT_BUILD_UNIDENTIFIED
    return None if recorded == running else KLT_BUILD_DIFFERS


def _names_a_build(version: str) -> bool:
    """Whether equal ``version`` strings mean equal code. A dirty or unknown
    build's string is shared by any number of different ones."""
    return "+unknown" not in version and not version.endswith(".dirty")


def _passed_over(root: str, spec: Mapping[str, Any]) -> dict[str, Any] | None:
    """The ``launched_again`` report for a command the ledger served nothing
    for although an earlier run recorded it passing, else ``None``. A failure
    recorded under this very identity is not such a case: running that again
    is the point of the flag."""
    entries = [e for e in ledger.command_entries(root, spec) if e["id"] not in _written]
    passes = [e for e in entries if e["passed"]]
    if not passes:
        return None
    try:
        identity = ledger.identify(root, spec)
    except ledger.LedgerUnavailable:
        return None
    exact = [e for e in entries if e["id"] == identity.entry_id]
    if exact:
        if not exact[0]["passed"]:
            return None
        # Same identity, so only the tree check can have refused it.
        entry, reason = exact[0], TREE_CHANGED
    else:
        entry = max(passes, key=lambda e: e["recorded_at"])
        moved = entry.get("head") != identity.head
        reason = HEAD_CHANGED if moved else TIMEOUT_CHANGED
    return {"reason": reason, "recorded_at": entry["recorded_at"]}


def _announce(spec: Mapping[str, Any], reason: str) -> None:
    """Say on stderr, before a possibly long launch, that an earlier pass is
    being repeated. ``argv`` is the inventory author's: keep it on one line."""
    command = " ".join(spec["argv"]).encode("unicode_escape").decode("ascii")
    print_diagnostic(
        f"attest: launching again, earlier pass not carried ({reason}): {command}"
    )

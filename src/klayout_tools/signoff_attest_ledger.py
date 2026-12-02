"""Cross-process result ledger for ``klt signoff --attest`` commands (issue
#8481).

#8480 shares one launch between *adjacent* identical checks inside one
attestation build (:func:`~.signoff_attest_command.new_command_runner`). This
module is the other half: a suite a CI job already ran earlier in the same
job -- through the ``klt signoff --record-run -- ARGV`` wrapper
(:mod:`.cli.signoff_record_run_cmd`), or through an earlier ``klt signoff
--attest`` -- is not launched again by a later ``--attest --check`` that
names the same command.

The trust model, decided on the issue:

- **Opt-in and job-scoped.** Nothing here runs unless ``$KLT_SIGNOFF_ATTEST_LEDGER``
  names a directory. CI sets it once per job, so nothing leaks across jobs on
  a persistent host, and an unset variable is today's behaviour byte for byte.
- **klt is the producer.** Only a result klt itself launched and observed is
  ever written (:func:`record`); an exit code, JUnit file or marker some
  other script asserts is never read. Accepting one would move the trust to
  the CI script, which is exactly what an attestation exists not to do.
- **Fail closed.** :func:`consult` hands back a recorded result only when the
  checkout (real path and ``HEAD``), ``argv``, ``cwd``, ``timeout_s`` *and* a
  fingerprint of every file under the root -- tracked, untracked and
  gitignored alike -- all equal what was recorded after that launch. Any
  mismatch, an unreadable or corrupt entry, or any error at all means
  ``None``: the caller re-runs the command. Reuse is never reachable through
  an error path.
- **A recorded failure stays a failure.** The outcome is served exactly as
  the launch reported it -- ``exit_status``, ``error``, and a failing
  command's bounded ``output_tail`` -- so a recorded non-zero, timed-out or
  unlaunchable result fails every check that reuses it.
- **Evidence is live-result only.** Serving a record changes nothing a check
  dict carries, so the envelope and its content hash do not move; which entry
  was reused is attached to the live ``--format json`` result by
  :func:`~.signoff_attest_command.attach_reuse`.

The fingerprint is stat-based: the relative path, size and ``mtime_ns`` of
every file outside ``.git`` and the ledger directory, one ``stat`` per file
and no content read (about 10 us a file -- roughly 0.1 s for a 10 000-file
checkout, ``node_modules`` included). A file rewritten with both its size
and its mtime preserved therefore defeats it, and state outside the
repository root (the network, system packages, the clock) is not covered at
all; both are documented limits in ``docs/cli/signoff.md``, not holes to
patch with content hashing -- a declared attest command is a verification
command.

Nothing here raises into an attestation: :func:`consult` and :func:`record`
answer ``None`` / an ``{"error": ...}`` report for every failure, and only
:func:`identify` raises, so the wrapper can refuse *before* launching.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .signoff_base import _COMMAND_EVIDENCE_TIMEOUT_S

#: Names the job-scoped ledger directory. Unset or blank: the ledger is inert.
LEDGER_ENV = "KLT_SIGNOFF_ATTEST_LEDGER"

ENTRY_SCHEMA_VERSION = 1
ENTRY_KIND = "klt-signoff-attest-ledger-entry"

#: The one key a failed record reports under: why nothing was written.
RECORD_ERROR = "error"

#: ``git rev-parse HEAD`` output: one full object name (SHA-1, or SHA-256 in
#: a repository configured for it).
_HEAD_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")

#: The stable error tokens a launch can produce (``signoff_attest_command``).
_ERRORS = ("timeout", "launch_failed")

_GIT_TIMEOUT_S = 5
_GIT_DIR = ".git"

CommandOutcome = tuple[int | None, str | None]


class LedgerUnavailable(Exception):
    """The ledger cannot identify or fingerprint this command. ``consult``
    and ``record`` swallow it; ``identify`` raises it so the wrapper can
    refuse before launching anything."""


@dataclass(frozen=True)
class Identity:
    """What a recorded result is bound to: the checkout (real path and
    ``HEAD``) plus the command as an attestation names it."""

    root: str
    head: str
    argv: tuple[str, ...]
    cwd: str
    timeout_s: float

    def as_json(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "head": self.head,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "timeout_s": self.timeout_s,
        }

    @property
    def entry_id(self) -> str:
        """The entry's content-addressed file name (sans ``.json``): the
        identity itself, hashed -- so a lookup for another ``HEAD``, ``argv``,
        ``cwd`` or ``timeout_s`` simply finds no file."""
        canonical = json.dumps(self.as_json(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Recorded:
    """A ledger entry that matched at use time, as its launch reported it."""

    exit_status: int | None
    error: str | None
    output_tail: str
    evidence: dict[str, Any]


def ledger_directory() -> str | None:
    """The real path named by ``$KLT_SIGNOFF_ATTEST_LEDGER``, or ``None`` when
    the variable is unset or blank. Read at every use, never cached."""
    value = os.environ.get(LEDGER_ENV, "").strip()
    return os.path.realpath(value) if value else None


def identify(root: str, spec: Mapping[str, Any]) -> Identity:
    """The identity ``spec`` resolves to in ``root``. Raises
    :class:`LedgerUnavailable` when ``HEAD`` cannot be read -- not a git
    repository, no commit yet, git missing -- since a result that cannot be
    bound to a commit is neither recorded nor reused."""
    root = os.path.realpath(root)
    head = _git_head(root)
    if head is None:
        raise LedgerUnavailable(
            f"cannot read the HEAD of '{root}' (git rev-parse HEAD failed)"
        )
    return Identity(
        root,
        head,
        tuple(spec["argv"]),
        spec["cwd"],
        float(spec.get("timeout_s", _COMMAND_EVIDENCE_TIMEOUT_S)),
    )


def _git_head(root: str) -> str | None:
    """Stripped stdout of ``git -C root rev-parse HEAD`` when it names one
    full object name, else ``None``."""
    try:
        completed = subprocess.run(
            ["git", "-C", root, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    head = completed.stdout.strip()
    return head if completed.returncode == 0 and _HEAD_RE.fullmatch(head) else None


def tree_fingerprint(root: str, exclude: str | None) -> str:
    """sha256 over ``(relative path, size, mtime_ns)`` of every file under
    ``root``, ``.git`` and the ``exclude`` directory left out -- tracked,
    untracked and gitignored alike, since git never decides what a command
    reads. Directories contribute nothing (a created or removed file is
    itself a change); a symlink contributes its target's stat when the
    target resolves, else its own. Raises :class:`LedgerUnavailable` on any
    scan failure: a tree that cannot be listed cannot be proven unchanged."""
    digest = hashlib.sha256()
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            children = sorted(entries, key=lambda entry: entry.name)
        for entry in children:
            try:
                if entry.name == _GIT_DIR or _is_ledger(entry, exclude):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                    continue
                stat = _stat(entry)
            except OSError as exc:
                raise LedgerUnavailable(f"cannot stat '{entry.path}': {exc}") from exc
            relative = os.path.relpath(entry.path, root).replace(os.sep, "/")
            digest.update(
                f"{relative}\0{stat.st_size}\0{stat.st_mtime_ns}\0".encode(
                    "utf-8", "surrogateescape"
                )
            )
    return digest.hexdigest()


def _stat(entry: os.DirEntry[str]) -> os.stat_result:
    """The entry's own stat, or -- for a symlink -- its target's, so a
    retargeted link is a change; a link whose target does not resolve keeps
    its own."""
    try:
        return entry.stat(follow_symlinks=True)
    except OSError:
        return entry.stat(follow_symlinks=False)


def _is_ledger(entry: os.DirEntry[str], ledger: str | None) -> bool:
    """Whether ``entry`` is the ledger directory itself: by real path, so a
    symlink to it counts. ``root`` is a real path and the scan never follows
    a directory symlink, so ``entry.path`` is already real except for a
    link's last component."""
    if ledger is None:
        return False
    if entry.path == ledger:
        return True
    return entry.is_symlink() and os.path.realpath(entry.path) == ledger


def _directory_for(root: str) -> str | None:
    """The ledger directory, refused when it *is* ``root``: leaving it out of
    the fingerprint would then leave out everything, and the tree check
    would be vacuous."""
    directory = ledger_directory()
    if directory == root:
        raise LedgerUnavailable(
            f"${LEDGER_ENV} must not be the repository root '{root}' itself"
        )
    return directory


def consult(root: str, spec: Mapping[str, Any]) -> Recorded | None:
    """The recorded result for ``spec`` in ``root``, served only when every
    recorded fact still holds; ``None`` -- re-run -- on any mismatch or
    error. Never raises."""
    try:
        return _consult(root, spec)
    except (LedgerUnavailable, OSError, ValueError, RecursionError):
        return None


def _consult(root: str, spec: Mapping[str, Any]) -> Recorded | None:
    root = os.path.realpath(root)
    directory = _directory_for(root)
    if directory is None:
        return None
    identity = identify(root, spec)
    entry = _read_entry(_entry_path(directory, identity))
    if entry is None:
        return None
    outcome = _describes(entry, identity)
    if outcome is None:
        return None
    if entry["tree"] != tree_fingerprint(root, directory):
        return None
    return Recorded(*outcome, entry["output_tail"], _evidence(identity, entry))


def record(
    root: str,
    spec: Mapping[str, Any],
    outcome: CommandOutcome,
    output_tail: str,
) -> dict[str, Any]:
    """Write the entry for a launch of ``spec`` in ``root`` that just
    finished with ``outcome`` and a failing command's bounded
    ``output_tail``; return the evidence :func:`_evidence` describes, or
    ``{RECORD_ERROR: <reason>}`` when nothing could be written. Never
    raises: a ledger that cannot be written only costs a re-run later. The
    fingerprint is taken now, after the launch, so the entry describes the
    tree the command left behind and a later use on an unchanged tree
    matches it."""
    try:
        return _record(root, spec, outcome, output_tail)
    except (LedgerUnavailable, OSError, ValueError) as exc:
        return {RECORD_ERROR: str(exc)}


def _record(
    root: str,
    spec: Mapping[str, Any],
    outcome: CommandOutcome,
    output_tail: str,
) -> dict[str, Any]:
    root = os.path.realpath(root)
    directory = _directory_for(root)
    if directory is None:
        raise LedgerUnavailable(f"${LEDGER_ENV} is not set")
    identity = identify(root, spec)
    entry = {
        "schema_version": ENTRY_SCHEMA_VERSION,
        "kind": ENTRY_KIND,
        **identity.as_json(),
        "tree": tree_fingerprint(root, directory),
        "exit_status": outcome[0],
        "error": outcome[1],
        "output_tail": output_tail,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    os.makedirs(directory, exist_ok=True)
    _write_atomically(
        _entry_path(directory, identity),
        json.dumps(entry, indent=2, sort_keys=True) + "\n",
    )
    return _evidence(identity, entry)


def _entry_path(directory: str, identity: Identity) -> str:
    return os.path.join(directory, identity.entry_id + ".json")


def _evidence(identity: Identity, entry: Mapping[str, Any]) -> dict[str, Any]:
    """Which entry served or holds a result: its id, the ``HEAD`` it is bound
    to and when it was written -- live-result evidence only."""
    return {
        "entry": identity.entry_id,
        "head": identity.head,
        "recorded_at": entry["recorded_at"],
    }


def _write_atomically(path: str, text: str) -> None:
    """Temp file in the ledger directory plus ``os.replace``, so a reader
    never sees a half-written entry and a death mid-write leaves no
    truncated entry behind. Concurrent writers of one identity are
    last-writer-wins, which :func:`consult` re-checks on read."""
    fd, tmp = tempfile.mkstemp(
        dir=os.path.dirname(path), prefix=".entry-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        _discard(tmp)
        raise


def _discard(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _read_entry(path: str) -> dict[str, Any] | None:
    """The parsed entry at ``path`` when it is an object of this build's
    schema and kind, else ``None`` (missing, unreadable, not JSON,
    truncated)."""
    try:
        with open(path, "rb") as handle:
            entry = json.loads(handle.read())
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(entry, dict):
        return None
    current = entry.get("schema_version") == ENTRY_SCHEMA_VERSION
    return entry if current and entry.get("kind") == ENTRY_KIND else None


def _describes(entry: Mapping[str, Any], identity: Identity) -> CommandOutcome | None:
    """The outcome ``entry`` records when it is a well-formed record of
    exactly ``identity`` -- ``(exit_status, error)`` as a launch reports it
    -- else ``None``: a missing key, a wrong type, an outcome no launch
    could produce, or any identity field that differs is not a match."""
    try:
        if not (_same_identity(entry, identity) and _well_formed(entry)):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return _outcome(entry)


def _same_identity(entry: Mapping[str, Any], identity: Identity) -> bool:
    """``True`` when the entry's identity fields equal ``identity``'s, with
    ``timeout_s`` compared as a number (``60`` and ``60.0`` name one
    budget)."""
    timeout = entry.get("timeout_s")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
        return False
    recorded = {key: entry.get(key) for key in ("root", "head", "argv", "cwd")}
    return {**recorded, "timeout_s": float(timeout)} == identity.as_json()


def _well_formed(entry: Mapping[str, Any]) -> bool:
    """``True`` when the entry's non-identity fields have the types a record
    written by :func:`record` has (the outcome is checked separately)."""
    return (
        isinstance(entry["tree"], str)
        and bool(entry["tree"])
        and isinstance(entry["recorded_at"], str)
        and isinstance(entry["output_tail"], str)
    )


def _outcome(entry: Mapping[str, Any]) -> CommandOutcome | None:
    """``(exit_status, error)`` as a launch reports it, or ``None`` when the
    entry's is not one a launch could have produced: a status beside an
    error token, a token beside a non-null status, an unknown token, or a
    status that is not an integer."""
    status, error = entry.get("exit_status"), entry.get("error")
    if error is None:
        return (status, None) if _is_exit_status(status) else None
    return (None, error) if status is None and error in _ERRORS else None


def _is_exit_status(value: Any) -> bool:
    """An ``int`` that is not a ``bool``; negative is a death by signal."""
    return isinstance(value, int) and not isinstance(value, bool)

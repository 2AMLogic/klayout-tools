"""Cross-process result ledger for ``klt signoff --attest`` commands (issue
#8481).

#8480 shares one launch between *adjacent* identical checks inside one
attestation build (:func:`~.signoff_attest_command.new_command_runner`). This
module is the other half: a suite a CI job already ran earlier in the same
job -- through the ``klt signoff --record-run -- ARGV`` wrapper
(:mod:`.cli.signoff_record_run_cmd`), or through an earlier ``klt signoff
--attest`` -- is not launched again by a later ``--attest --check`` that
names the same command.

The trust model (trusted-storage contract, issue #8481):

- **Opt-in and job-scoped.** Nothing here runs unless ``$KLT_SIGNOFF_ATTEST_LEDGER``
  names a directory. CI sets it once per job, so nothing leaks across jobs on
  a persistent host, and an unset variable is today's behaviour byte for byte.
- **Trusted storage.** The ledger directory is trusted exactly as far as the
  CI job's own steps are, because anything that can write to that directory
  can already alter the job itself. Entries carry no separate cryptographic
  signature or out-of-band producer proof; klt writes only results it launched
  and observed (:func:`record`) and never reads exit codes, JUnit files or
  markers from other tools, while integrity rests on keeping the directory
  job-scoped and writable only by the job's own steps.
- **Fail closed.** :func:`consult` hands back a recorded result only when the
  checkout (real path and ``HEAD``), ``argv``, ``cwd``, ``timeout_s`` *and* a
  fingerprint of every entry under the root -- tracked, untracked and
  gitignored alike, including file type/permissions, directory presence and
  symlink targets -- all equal what was recorded after that launch. Any
  mismatch, an unreadable, incomplete or corrupt entry, or any error at all
  means ``None``: the caller re-runs the command. Reuse is never reachable
  through an error path.
- **A recorded failure stays a failure.** The outcome is served exactly as
  the launch reported it -- ``exit_status``, ``error``, a failing
  command's bounded ``output_tail`` and the ``warnings`` it printed (issue
  #10799) -- so a recorded non-zero, timed-out or unlaunchable result fails
  every check that reuses it. The one opt-out is
  ``--attest --retry-failed`` (:mod:`.signoff_attest_retry`, issue #11132),
  which launches such a command again, and additionally carries a pass only
  when the entry's recorded klt build is the running one.
- **Disclosed in the envelope and live result.** Every command check served
  from the ledger carries ``"ledger_sourced": true`` in the envelope itself
  (excluded from ``--check`` drift so direct and ledger-backed runs still
  match), and live-only ``reused`` metadata (entry id, ``HEAD``, timestamp)
  is attached to the live ``--format json`` result by
  :func:`~.signoff_attest_command.attach_reuse`.

The fingerprint is stat-based: relative path, type/permission bits
(``st_mode``), size and ``mtime_ns`` of every file, path and ``st_mode`` of
every directory, and link text plus target stat for symlinks, outside
``.git`` and the ledger directory -- one ``stat`` per entry and no content
read (about 10 us an entry -- roughly 0.1 s for a 10 000-file checkout,
``node_modules`` included). A file rewritten with its mode, size and mtime
all preserved therefore defeats it, and state outside the repository root
(the network, system packages, the clock) is not covered at all; both are
documented limits in ``docs/cli/signoff.md``, not holes to patch with content
hashing -- a declared attest command is a verification command.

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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ._jsonnum import is_finite_number, is_int
from .build_identity import build_version
from .signoff_attest_warnings import recorded as recorded_warnings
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
    #: The klt build that recorded it; ``None`` when the entry names none.
    klt_version: str | None = None
    #: The ``{"code", "file"}`` warnings its launch printed (issue #10799).
    warnings: tuple[dict[str, str], ...] = ()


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
    """sha256 over the type, permissions, size, mtime and symlink targets of
    every entry under ``root``, ``.git`` and the ``exclude`` directory left
    out -- tracked, untracked and gitignored alike, since git never decides
    what a command reads. Directories contribute their path and mode (not
    mtime, so writes inside an excluded ledger subdirectory never invalidate
    an ancestor); files contribute mode, size and ``mtime_ns``; symlinks
    contribute their link text plus target stat when the target resolves.
    Raises :class:`LedgerUnavailable` on any scan failure: a tree that cannot
    be listed cannot be proven unchanged."""
    digest = hashlib.sha256()
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                children = sorted(entries, key=lambda entry: entry.name)
        except OSError as exc:
            raise LedgerUnavailable(f"cannot list '{directory}': {exc}") from exc
        for entry in children:
            try:
                if entry.name == _GIT_DIR or _is_ledger(entry, exclude):
                    continue
                digest.update(_fingerprint_entry(entry, root))
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
            except OSError as exc:
                raise LedgerUnavailable(f"cannot stat '{entry.path}': {exc}") from exc
    return digest.hexdigest()


def _fingerprint_entry(entry: os.DirEntry[str], root: str) -> bytes:
    """One deterministic fingerprint record for ``entry``: kind, relative
    path, mode (type + permissions), plus size/mtime for files and link text
    plus target stat (when resolvable) for symlinks."""
    relative = os.path.relpath(entry.path, root).replace(os.sep, "/")
    lstat = entry.stat(follow_symlinks=False)
    if entry.is_dir(follow_symlinks=False):
        record = f"d\0{relative}\0{lstat.st_mode}\0"
    elif entry.is_symlink():
        target = os.readlink(entry.path)
        try:
            tstat = entry.stat(follow_symlinks=True)
        except OSError:
            record = f"l\0{relative}\0{lstat.st_mode}\0{target}\0\0"
        else:
            record = (
                f"l\0{relative}\0{lstat.st_mode}\0{target}\0"
                f"{tstat.st_mode}\0{tstat.st_size}\0{tstat.st_mtime_ns}\0"
            )
    else:
        record = (
            f"f\0{relative}\0{lstat.st_mode}\0{lstat.st_size}\0{lstat.st_mtime_ns}\0"
        )
    return record.encode("utf-8", "surrogateescape")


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
    build = entry.get("klt_version")
    return Recorded(
        *outcome,
        entry["output_tail"],
        _evidence(identity, entry),
        build if isinstance(build, str) and build else None,
        recorded_warnings(entry.get("warnings")) or (),
    )


def command_entries(root: str, spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The well-formed entries for this checkout, ``argv`` and ``cwd``,
    whatever ``HEAD``, budget or tree they are bound to, each with its ``id``
    and whether it ``passed``. Only for saying why a resume launched a command
    again: nothing here serves a result. Never raises."""
    try:
        root = os.path.realpath(root)
        directory = _directory_for(root)
        names = sorted(os.listdir(directory)) if directory is not None else []
    except (LedgerUnavailable, OSError):
        return []
    wanted = (root, list(spec["argv"]), spec["cwd"])
    found = []
    for name in names:
        if directory is None or not name.endswith(".json"):
            continue
        entry = _read_entry(os.path.join(directory, name))
        if entry is None:
            continue
        if (entry.get("root"), entry.get("argv"), entry.get("cwd")) != wanted:
            continue
        try:
            outcome = _outcome(entry) if _well_formed(entry) else None
        except KeyError:
            continue
        if outcome is not None:
            passed = outcome == (0, None)
            found.append({**entry, "id": name.removesuffix(".json"), "passed": passed})
    return found


def record(
    root: str,
    spec: Mapping[str, Any],
    outcome: CommandOutcome,
    output_tail: str,
    warnings: Sequence[Mapping[str, str]] = (),
) -> dict[str, Any]:
    """Write the entry for a launch of ``spec`` in ``root`` that just
    finished with ``outcome``, a failing command's bounded ``output_tail``
    and the ``warnings`` it printed; return the evidence
    :func:`_evidence` describes, or ``{RECORD_ERROR: <reason>}`` when
    nothing could be written. Never raises: a ledger that cannot be written
    only costs a re-run later. The fingerprint is taken now, after the
    launch, so the entry describes the tree the command left behind and a
    later use on an unchanged tree matches it."""
    try:
        return _record(root, spec, outcome, output_tail, warnings)
    except (LedgerUnavailable, OSError, ValueError) as exc:
        return {RECORD_ERROR: str(exc)}


def _record(
    root: str,
    spec: Mapping[str, Any],
    outcome: CommandOutcome,
    output_tail: str,
    warnings: Sequence[Mapping[str, str]],
) -> dict[str, Any]:
    root = os.path.realpath(root)
    directory = _directory_for(root)
    if directory is None:
        raise LedgerUnavailable(f"${LEDGER_ENV} is not set")
    identity = identify(root, spec)
    os.makedirs(directory, exist_ok=True)
    entry = {
        "schema_version": ENTRY_SCHEMA_VERSION,
        "kind": ENTRY_KIND,
        **identity.as_json(),
        "tree": tree_fingerprint(root, directory),
        "exit_status": outcome[0],
        "error": outcome[1],
        "output_tail": output_tail,
        "warnings": [dict(warning) for warning in warnings],
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "klt_version": build_version(),
    }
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
    version = entry.get("schema_version")
    current = is_int(version) and version == ENTRY_SCHEMA_VERSION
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
    if not is_finite_number(timeout):
        return False
    recorded = {key: entry.get(key) for key in ("root", "head", "argv", "cwd")}
    return {**recorded, "timeout_s": timeout} == identity.as_json()


def _well_formed(entry: Mapping[str, Any]) -> bool:
    """``True`` when the entry's non-identity fields have the types a record
    written by :func:`record` has (the outcome is checked separately); an
    entry from before issue #10799 names no ``warnings`` and reports none."""
    return (
        isinstance(entry["tree"], str)
        and bool(entry["tree"])
        and isinstance(entry["recorded_at"], str)
        and isinstance(entry["output_tail"], str)
        and recorded_warnings(entry.get("warnings")) is not None
    )


def _outcome(entry: Mapping[str, Any]) -> CommandOutcome | None:
    """``(exit_status, error)`` as a launch reports it, or ``None`` when the
    entry's is not one a launch could have produced: a missing key, a status
    beside an error token, a token beside a non-null status, an unknown token,
    or a status that is not an integer."""
    if "exit_status" not in entry or "error" not in entry:
        return None
    status, error = entry["exit_status"], entry["error"]
    if error is None:
        return (status, None) if is_int(status) else None
    return (None, error) if status is None and error in _ERRORS else None

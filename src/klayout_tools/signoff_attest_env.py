"""Declared-command environment for ``klt signoff --attest`` (#4192, #5565).

Split out of :mod:`klayout_tools.signoff_attest` to keep that module under
its file-size ceiling. Owns the environment every declared inventory command
(``cold_start.argv``, ``checks[].argv``) is launched with: the caller's own,
minus the tool venv's ``bin`` directory (#4192 -- a bare ``python3`` in an
``argv`` must resolve to the repo's interpreter, not the tool's), plus a
run-scoped shim directory holding a single ``klt`` symlink to the venv's
entry point (#5565), so the one name the stripping must not remove stays
reachable. The resulting invariant:

    ``klt`` on a declared command's ``PATH`` is always the ``klt`` running
    the attestation -- the venv's when attesting from a venv, the host's
    when not.

The shim is *prepended*, so it wins over a ``klt`` the caller placed earlier
on ``PATH``. When there is nothing to shim -- no ``klt`` beside
``sys.executable`` (e.g. ``python -m klayout_tools.cli``), or the shim
directory cannot be created -- the behaviour falls back to #4192's silently
rather than failing the attest. Only ``klt`` is re-exposed: ``python``,
``python3``, ``pip`` and every other name in the venv's ``bin`` still
resolve to the caller's. The shim is created at most once per attest run
(:func:`klt_shim_scope`) and removed when the run ends, so a run declaring
several commands leaves no residue in the tempdir; the per-run path never
enters the envelope.

The same scope also owns the **candidate envelope** of a ``takes_candidate``
command (issue #8413): a run that declares one stages the envelope it is
about to mint to a run-scoped scratch file outside the repository
(:func:`stage_candidate`), and :func:`command_env` hands its absolute path to
each flagged command as ``$KLT_ATTEST_CANDIDATE`` -- and to no other, which
never even inherits it. The file is removed with the shim when the run ends,
on success, failure and timeout alike; its path never enters the envelope. In
record format (issue #5945) the records lines about to be written are staged
beside it as ``$KLT_ATTEST_CANDIDATE_RECORDS``, under the same rules.

A declared ``argv`` may also name a per-launch scratch directory with the
literal token ``{klt_scratch}`` (issue #11139): :func:`scratch_argv` replaces
it at launch only, so the envelope, the ledger key and the ``--check`` diff
keep the token and the per-run path never enters them.

Each launch also gets one **batch job ledger** directory (issue #11686):
:func:`batch_job_ledger` makes it empty under the system temp directory,
:func:`command_env` hands its path to the command as ``$KLT_BATCH_JOB_LEDGER``
and every ``klt`` the command runs appends each batch job it publishes there
(:mod:`klayout_tools.sim_batch_ledger`). It is read back and removed however
the launch ends, so a wrapper that deletes the scratch directory holding its
``klt sim`` receipts cannot take the record of those jobs with it, and no
launch reads an earlier one's. The path never enters the envelope."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ._warn import warn
from .signoff_base import AttestationError, attestation_env
from .sim_batch_ledger import LEDGER_ENV
from .sim_batch_ledger import read as _read_jobs

#: The one name the shim directory re-exposes from the stripped venv ``bin``.
_KLT = "klt"

#: The environment variable a ``takes_candidate`` command reads: the absolute
#: path of this run's staged candidate envelope.
CANDIDATE_ENV = "KLT_ATTEST_CANDIDATE"

#: Its record-format companion (issue #5945): the staged records file.
CANDIDATE_RECORDS_ENV = "KLT_ATTEST_CANDIDATE_RECORDS"

#: The literal ``argv`` token, alone or inside a longer argument, that names a
#: launch's scratch directory (issue #11139).
SCRATCH_TOKEN = "{klt_scratch}"

#: Memoised shim directory for the current attest run: ``None`` until (and
#: unless) the first declared command needs it. Reset by
#: :func:`klt_shim_scope`; created once per run, never per command.
_shim_dir: str | None = None
_shim_decided = False

#: This run's staged candidate envelope (issue #8413): ``None`` until a run
#: declares a ``takes_candidate`` command. Reset by :func:`klt_shim_scope`.
_candidate_path: str | None = None
_candidate_records_path: str | None = None


def _entry_point() -> str | None:
    """Absolute path of the ``klt`` console script beside ``sys.executable``
    (the venv's entry point -- the same ``klt`` running this attestation),
    or ``None`` when there is none."""
    entry = os.path.join(os.path.dirname(sys.executable), _KLT)
    if os.path.isfile(entry) and os.access(entry, os.X_OK):
        return os.path.abspath(entry)
    return None


def _shim_directory() -> str | None:
    """The run-scoped shim directory, created and memoised on first use; or
    ``None`` when there is nothing to shim or it cannot be created -- both
    fall back to #4192's behaviour rather than failing the attest."""
    global _shim_dir, _shim_decided
    if _shim_decided:
        return _shim_dir
    _shim_decided = True
    entry = _entry_point()
    if entry is None:
        return None
    shim: str | None = None
    try:
        shim = tempfile.mkdtemp(prefix="klt-attest-shim-")
        os.symlink(entry, os.path.join(shim, _KLT))
    except OSError:
        if shim is not None:
            shutil.rmtree(shim, ignore_errors=True)
        return None
    _shim_dir = shim
    return shim


def discard_shim() -> None:
    """Remove the current run's shim directory (if any) and forget the
    memoised decision, so the next attest run builds a fresh one."""
    global _shim_dir, _shim_decided
    if _shim_dir is not None:
        shutil.rmtree(_shim_dir, ignore_errors=True)
        _shim_dir = None
    _shim_decided = False


def stage_candidate(rendered: str, records: str | None = None) -> None:
    """Write ``rendered`` -- the candidate envelope's exact ``--output``
    bytes -- to this run's scratch file outside the repository (issue #8413),
    replacing any staged earlier in the run, and ``records`` (record format,
    issue #5945: the records file's exact bytes) to a second one.
    :func:`command_env` hands their absolute paths to each flagged command.
    A scratch file that cannot be created or written is a refused attest, not
    a quiet degradation: a flagged command has nothing to audit without it."""
    global _candidate_path, _candidate_records_path
    discard_candidate()
    _candidate_path = _scratch()
    _fill(_candidate_path, rendered)
    if records is not None:
        _candidate_records_path = _scratch()
        _fill(_candidate_records_path, records)


def _scratch() -> str:
    try:
        descriptor, path = tempfile.mkstemp(prefix="klt-attest-candidate-")
        os.close(descriptor)
    except OSError as exc:
        raise AttestationError(
            f"could not stage the candidate envelope: {exc}"
        ) from exc
    return path


def _fill(path: str, text: str) -> None:
    try:
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
    except OSError as exc:
        raise AttestationError(
            f"could not stage the candidate envelope: {exc}"
        ) from exc


def discard_candidate() -> None:
    """Remove the current run's staged candidate files (if any) and forget
    them, so the next attest run stages fresh ones."""
    global _candidate_path, _candidate_records_path
    for path in (_candidate_path, _candidate_records_path):
        if path is not None:
            try:
                os.remove(path)
            except OSError:
                pass
    _candidate_path = _candidate_records_path = None


@contextmanager
def klt_shim_scope() -> Iterator[None]:
    """One attest run's declared-command sweep. Entering does nothing (the
    shim is built lazily by the first command that needs it); leaving
    retires the shim (:func:`discard_shim`) and the staged candidate
    (:func:`discard_candidate`), so a run declaring several commands shares
    one directory and one candidate and leaves nothing behind."""
    try:
        yield
    finally:
        discard_shim()
        discard_candidate()


@contextmanager
def scratch_argv(root: str, argv: Sequence[str]) -> Iterator[list[str]]:
    """``argv`` as one launch runs it: every :data:`SCRATCH_TOKEN` replaced by
    the absolute path of one new, empty directory outside the repository
    ``root``, removed with its contents when the block ends, however it ends.
    An ``argv`` without the token is yielded unchanged and creates nothing.

    Raises :class:`OSError` -- the caller's launch failure -- when no such
    directory can be made, including when the system temp directory
    (``TMPDIR``) lies inside ``root``."""
    if not any(SCRATCH_TOKEN in arg for arg in argv):
        yield list(argv)
        return
    with tempfile.TemporaryDirectory(
        prefix="klt-attest-scratch-", ignore_cleanup_errors=True
    ) as scratch:
        if Path(scratch).resolve().is_relative_to(Path(root).resolve()):
            message = (
                f"{SCRATCH_TOKEN} needs a temp directory outside the repository; "
                "point TMPDIR elsewhere"
            )
            warn(f"klt: warning: {message}")
            raise OSError(message)
        yield [arg.replace(SCRATCH_TOKEN, scratch) for arg in argv]


class BatchJobLedger:
    """One declared launch's batch job ledger (issue #11686): the directory
    handed to the command (``None`` when none could be made) and, once the
    launch ended, the jobs it held."""

    def __init__(self, path: str | None) -> None:
        self.path = path
        self.jobs: tuple[dict[str, Any], ...] = ()
        self._read = False

    def collect(self) -> tuple[dict[str, Any], ...]:
        """The jobs the ledger names, read now that the launch ended (once
        per ledger), and never a failure: one that cannot be read warns and
        reads as no job."""
        if not self._read:
            self._read = True
            if self.path is not None:
                try:
                    self.jobs = tuple(_read_jobs(self.path))
                except OSError as exc:
                    warn(f"klt: warning: could not read the batch job ledger: {exc}")
        return self.jobs


@contextmanager
def batch_job_ledger() -> Iterator[BatchJobLedger]:
    """One declared launch's ledger: a new, empty directory under the system
    temp directory, collected (:meth:`BatchJobLedger.collect`) and removed
    however the launch ends. One that cannot be made warns and yields a
    ledger with no path: the command then runs without the variable and
    records nothing."""
    path = None
    try:
        path = tempfile.mkdtemp(prefix="klt-attest-batch-")
    except OSError as exc:
        warn(f"klt: warning: could not create the batch job ledger: {exc}")
    ledger = BatchJobLedger(path)
    try:
        yield ledger
    finally:
        ledger.collect()
        if path is not None:
            shutil.rmtree(path, ignore_errors=True)


def command_env(
    takes_candidate: bool = False, ledger: BatchJobLedger | None = None
) -> dict[str, str]:
    """Environment for a declared command: the caller's, minus the tool
    venv's ``bin`` directory on ``PATH`` when running inside a venv (as under
    ``uvx``/pipx), so a bare ``python3`` resolves to the repo's interpreter
    rather than the tool's (#4192) -- plus the run-scoped ``klt``-only shim
    prepended, so a bare ``klt`` resolves to the entry point of the very
    ``klt`` running the attestation (#5565). Outside a venv the environment
    is unchanged, except for ``$KLT_ATTEST_CANDIDATE``: a ``takes_candidate``
    command (issue #8413) gets the staged candidate's absolute path, and
    every other command has the variable removed, so an inherited one (a
    nested attest) never reaches a command that did not ask for it. The
    same holds for ``$KLT_BATCH_JOB_LEDGER`` (issue #11686): it names
    ``ledger``'s directory, and without a ledger an inherited one is
    removed."""
    env = attestation_env()
    for name, path in (
        (CANDIDATE_ENV, _candidate_path),
        (CANDIDATE_RECORDS_ENV, _candidate_records_path),
    ):
        env.pop(name, None)
        if takes_candidate and path is not None:
            env[name] = path
    env.pop(LEDGER_ENV, None)
    if ledger is not None and ledger.path is not None:
        env[LEDGER_ENV] = ledger.path
    if sys.prefix == sys.base_prefix or "PATH" not in env:
        return env
    venv_bin = os.path.normcase(os.path.dirname(sys.executable))
    env["PATH"] = os.pathsep.join(
        entry
        for entry in env["PATH"].split(os.pathsep)
        if os.path.normcase(entry) != venv_bin
    )
    shim = _shim_directory()
    if shim is not None:
        env["PATH"] = shim + os.pathsep + env["PATH"]
    return env

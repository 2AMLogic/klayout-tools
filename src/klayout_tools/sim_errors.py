"""``SimError`` -- split out of sim.py so sim_validate can raise it without a
cycle -- and the small input helpers, free of that same cycle, that raise it."""

from __future__ import annotations

import errno
import os
import shutil
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, NoReturn

from ._broken_pipe import print_best_effort
from ._jsonnum import is_finite_number, is_number

#: Per-corner wall-clock budget when the request omits ``options.timeout_s``.
DEFAULT_TIMEOUT_S = 120

#: The strings of the requests read since :func:`keeping_request_strings`
#: began, or ``None`` when nothing asks for them.
_REQUEST_STRINGS: ContextVar[set[str] | None] = ContextVar(
    "_REQUEST_STRINGS", default=None
)


@contextmanager
def keeping_request_strings() -> Iterator[None]:
    """Keep the strings of every request read meanwhile, for the error line
    (issue #10770): see :func:`note_request`. Also usable as a decorator."""
    token = _REQUEST_STRINGS.set(set())
    try:
        yield
    finally:
        _REQUEST_STRINGS.reset(token)


def kept_request_strings() -> frozenset[str]:
    """Every key and string value :func:`note_request` has kept."""
    return frozenset(_REQUEST_STRINGS.get() or ())


def note_request(document: Any) -> Any:
    """Return ``document``, a request just read, keeping its strings.

    They are taken here, from the one read, because the path cannot be read
    twice: a pipe is empty the second time, a FIFO blocks, and a file may
    have changed. Walked with a stack, so a deeply nested document that
    decoded does not exhaust the interpreter's recursion here."""
    kept = _REQUEST_STRINGS.get()
    if kept is None:
        return document
    pending = [document]
    while pending:
        node = pending.pop()
        if isinstance(node, str):
            kept.add(node)
        elif isinstance(node, dict):
            pending.extend(node)
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return document


class SimError(Exception):
    """Raised when a corner sweep cannot even be attempted: a missing/malformed
    request file, an unresolvable netlist or model library, or an unsupported
    engine.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback. Distinct from a *corner* reporting ``status: "error"`` inside
    an otherwise-successful response -- that is a documented outcome, not an
    exception (see this module's docstring and docs/cli/sim.md).

    ``code`` is an optional machine-readable classification (issue #2721)
    the CLI emits as the error envelope's ``error.code`` -- e.g.
    ``"batch_no_capacity"`` for a retryable batch-fleet capacity refusal.
    ``None`` (every other error today) emits no ``code`` field at all.

    ``details`` (issue #10314) is an optional mapping of extra structured
    evidence the CLI merges into the envelope's ``error`` object beside
    ``code`` -- e.g. the ``diagnostics`` a selected pre-flight code emitted.
    ``None`` adds nothing, so every other error envelope is unchanged.

    ``carried`` (issue #10741) names the caller's strings the message
    interpolates verbatim -- a request file's name, its ``engine`` -- for the
    CLI's ``--format text`` error line to show each of their control
    characters as an escape (``emit_error(..., carried=...)``). ``str(exc)``
    and the JSON envelope's ``error.message`` are the message as composed.
    Empty for an error that names none; the text line also fits whatever the
    message holds of the request itself (:mod:`klayout_tools.cli.sim_error`).

    ``details`` (issue #10833) is an optional mapping of further fields the
    CLI emits under ``error`` beside ``code`` -- today the path of the deck
    report an ``engine_version`` pin refused and klt kept. ``None``, like an
    empty mapping, emits nothing.
    """

    def __init__(
        self,
        *args: object,
        code: str | None = None,
        carried: Sequence[str] = (),
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(*args)
        self.code = code
        self.carried = tuple(carried)
        self.details = details


class ShardDispatchClosed(SimError):
    """The set closed this member before its fleet command could start."""


class OutputsLeftInPlace(SimError):
    """A refusal that could move a batch job's collected outputs nowhere, so
    they are still in the scratch directory they were collected into:
    :class:`~klayout_tools.sim_scratch.ScratchDirectory` does not remove
    it."""


def refuse_missing(what: str, path: str) -> NoReturn:
    """Raise the ``<what> not found: <path>`` error for a file a request named.

    ``path`` is carried (issue #10770): it is the request's own string --
    ``models.lib`` or a corner section's ``lib``, joined to the request's
    directory or the PDK variant's, ``$VAR`` and ``~`` expanded -- and the
    message names the resolved path, which the request file's own spelling
    does not always contain."""
    raise SimError(f"{what} not found: {path}", carried=(path,))


def request_options(request: dict) -> dict:
    """The request's top-level ``options`` object, ``{}`` when omitted or null.

    Issue #7720: any other non-object raises a field-specific :class:`SimError`
    (the message PR #7608 uses for corner requests), so a falsey ``false``/
    ``[]``/``0`` is not run as the defaults and a truthy scalar never reaches a
    later ``.get()`` as an uncaught ``AttributeError``.
    """
    options = request.get("options")
    if options is None:
        return {}
    if not isinstance(options, dict):
        kind = type(options).__name__
        raise SimError(f"request.options must be an object (got {kind})")
    return options


def refuse_non_finite(value: Any, field: str) -> None:
    """Raise :class:`SimError` naming ``field`` when ``value`` is a number
    that is not finite (issue #10405).

    Python's ``json`` loader takes the ``NaN``, ``Infinity`` and ``-Infinity``
    literals bare, and they pass :func:`~klayout_tools._jsonnum.is_number`.
    Every comparison against ``nan`` is false, so a range rule written as
    ``value <= 0`` let it through; the report then echoed the bare token,
    which a strict JSON parser rejects, and a ``nan`` timeout left as an
    uncaught ``ValueError``. An integer too large for a ``float`` is refused
    with them, since it would otherwise escape later as an ``OverflowError``.

    Callers keep their own type and range checks. Use
    :func:`~klayout_tools._jsonnum.require_finite_number` for fields that
    require a number and consume it as a float.
    """
    if is_number(value) and not is_finite_number(value):
        raise SimError(f"{field} must be finite (got {value!r})")


#: The ``request.remote`` fields that take a number: the hourly cost ceiling
#: and the two SSH timeouts. ``remote.hosts`` is an integer with its own rule.
REMOTE_NUMBER_FIELDS = ("max_hourly_cost_usd", "ssh_ready_timeout_s", "ssh_timeout_s")


def refuse_non_finite_remote(request: dict) -> None:
    """:func:`refuse_non_finite` for each number of the request's ``remote``
    block, whichever backend runs the request.

    A ``nan`` ``remote.max_hourly_cost_usd`` compares false against every
    estimate, so the launch-time cost check never refused an instance, and a
    ``nan`` ``remote.ssh_ready_timeout_s`` gave the SSH-readiness wait a
    deadline it never reached. A ``remote`` that is not an object is left to
    the rules that read it.
    """
    remote = request.get("remote")
    if isinstance(remote, dict):
        for key in REMOTE_NUMBER_FIELDS:
            refuse_non_finite(remote.get(key), f"remote.{key}")


def refuse_non_finite_preflight(request: dict) -> None:
    """The finite checks the ``--batch-set`` preflight makes on each member:
    ``remote``, as ``run_sim`` does, and a command list's two timeouts, since
    the preflight does not plan the units whose planner checks them. Every
    other shape and field is left to the planner's rules."""
    refuse_non_finite_remote(request)
    if "commands" not in request or "decks" in request:
        return
    refuse_non_finite(
        request_options(request).get("timeout_s"), "request.options.timeout_s"
    )
    commands = request.get("commands")
    if isinstance(commands, list):
        for index, unit in enumerate(commands):
            if isinstance(unit, dict):
                field = f"request.commands[{index}].timeout_s"
                refuse_non_finite(unit.get("timeout_s"), field)


def lint_timeout_s(request: dict, op_lint: dict, default: float) -> Any:
    """The operating-point lint's engine timeout: ``op_lint.timeout_s`` when
    declared, else ``options.timeout_s``, else ``default``. The lint reads the
    request on its own path, so the sweep's finite check does not reach it
    (issue #10405); only the value that takes effect is judged."""
    if "timeout_s" in op_lint:
        value, field = op_lint["timeout_s"], "op_lint.timeout_s"
    else:
        options = request.get("options") or {}
        value, field = options.get("timeout_s", default), "options.timeout_s"
    refuse_non_finite(value, field)
    return value


def positive_seconds(value: Any, field: str, default: float | None = None) -> float:
    """``value`` as a positive, finite number of seconds; ``default`` (when
    one is given) for a ``None`` ``value``.

    The one rule behind ``options.wall_clock_budget_s`` and the deck-list and
    command-list timeouts, which each carried a copy of it that a ``nan`` or
    ``inf`` passed (:func:`refuse_non_finite`).
    """
    if value is None and default is not None:
        return float(default)
    refuse_non_finite(value, field)
    if not is_number(value) or value <= 0:
        raise SimError(f"{field} must be a positive number of seconds")
    return float(value)


def _plain_directory(path: str) -> bool:
    """Whether ``path`` is a directory and not a symbolic link to one."""
    return os.path.isdir(path) and not os.path.islink(path)


def _refuse_blocked(path: str, leftover: str) -> NoReturn:
    raise SimError(
        f"cannot create output directory {path!r}: {leftover} "
        "(remove it or choose another output directory)"
    )


def _ensure_replaceable(path: str) -> None:
    """Raise :class:`SimError` naming ``path`` when something is there that
    :func:`ensure_fresh_dir` could not replace: a regular file, or a
    symbolic link -- to a directory or to nothing. A plain directory, or
    nothing at all, is accepted."""
    if os.path.lexists(path) and not _plain_directory(path):
        _refuse_blocked(path, "a file or symbolic link is in its place")


def _ensure_writable(path: str) -> None:
    """Raise :class:`SimError` if a probe cannot be created and removed in ``path``.

    The creation in :func:`ensure_outdir` accepts an existing directory this
    identity cannot write into; the refusal would otherwise surface only
    once something is written there. Proven by a real creation -- a probe
    directory, removed again -- because mode bits alone do not establish it
    (``root`` writes through ``0o555``).
    """
    try:
        probe = tempfile.mkdtemp(prefix=".klt-probe-", dir=path)
    except OSError as exc:
        raise SimError(
            f"cannot create output directory {path!r}: the directory exists "
            f"but is not writable ({exc.strerror or exc})"
        ) from exc
    try:
        os.rmdir(probe)
    except OSError as exc:
        raise SimError(
            f"cannot create output directory {path!r}: could not remove "
            f"probe directory {probe!r} ({exc.strerror or exc})"
        ) from exc


def ensure_outdir(outdir: str, *, for_units: Sequence[str] = ()) -> None:
    """Create the output directory ``outdir`` when it is missing, or raise
    :class:`SimError` naming it when it cannot be (issue #9320).

    An existing directory, or a symlink to one, is left alone. A path that
    exists but is not a directory -- a regular file, or a symlink whose
    target is absent -- is refused: ``os.makedirs(..., exist_ok=True)``
    absorbs ``EEXIST`` only for a directory, and the ``FileExistsError`` it
    lets through otherwise reached the ``klt sim`` caller as a traceback
    instead of the error envelope. Every other ``OSError`` from the creation
    is reported the same way, with the cause preserved.

    With ``for_units``, the names of the unit directories a batch run will
    install under ``outdir``, the directory is also proven ready to receive
    them (issue #10311): a refusal at the install would come after the fleet
    job had run, and take its paid-for outputs with it. So ``outdir`` must
    be writable, and no unit's path may be taken by a file or a symbolic
    link. A unit directory an earlier run left is accepted; the install
    replaces it.
    """
    try:
        os.makedirs(outdir, exist_ok=True)
    except OSError as exc:
        detail = (
            "the path exists but is not a directory (a regular file, or a "
            "symlink whose target is missing)"
            if exc.errno == errno.EEXIST
            else exc.strerror or str(exc)
        )
        raise SimError(f"cannot create output directory {outdir!r}: {detail}") from exc
    if for_units:
        _ensure_writable(outdir)
        for name in for_units:
            _ensure_replaceable(os.path.join(outdir, name))


def _why_copy_failed(exc: OSError) -> str:
    """The cause of a failed ``shutil.copytree``, short enough for a message.

    It tries every entry and raises the failures together, as a list that
    can run to one per file on a full disk: the first one's reason stands
    for them, with a count of the rest."""
    failures = exc.args[0] if isinstance(exc, shutil.Error) and exc.args else None
    if isinstance(failures, list) and failures and isinstance(failures[0], tuple):
        more = len(failures) - 1
        return str(failures[0][-1]) + (f" (and {more} more)" if more else "")
    return str(exc)


def _copy_into(path: str, source: str) -> None:
    """Copy the contents of the directory ``source`` into the empty
    directory ``path``, or raise :class:`SimError` naming ``path`` and the
    cause.

    A copy that stops part-way (a full disk) leaves a directory that looks
    like a unit's outputs and is not. It is removed again, and the message
    says which of the two happened, removed or left."""
    try:
        shutil.copytree(source, path, dirs_exist_ok=True)
    except OSError as exc:
        shutil.rmtree(path, ignore_errors=True)
        state = (
            "the directory is incomplete and could not be removed"
            if os.path.lexists(path)
            else "the incomplete directory was removed"
        )
        raise SimError(
            f"cannot copy collected outputs into {path!r}: "
            f"{_why_copy_failed(exc)}; {state}"
        ) from exc


def _place_at(tree: str, claimed: str) -> None:
    """Put the directory ``tree`` at the empty directory ``claimed``:
    renamed over it, or -- on another filesystem -- copied into it. ``tree``
    is never removed here, so a copy that fails has lost nothing; one that
    succeeds leaves ``tree`` to the scratch directory that holds it."""
    try:
        os.rename(tree, claimed)
    except OSError:
        shutil.copytree(tree, claimed, symlinks=True, dirs_exist_ok=True)


def _keep_beside(tree: str, directory: str) -> tuple[str, bool]:
    """Take the directory ``tree`` out of the scratch directory holding it,
    to ``directory`` under its own name. Return how an error message names
    where the tree now is, and whether that is still the scratch directory.

    The name in ``directory`` is claimed by creating it. An entry already
    there is therefore never touched, and what this call removes is only
    what it made: a copy onto another filesystem that stopped part-way (a
    full disk), which would otherwise fill that disk and pass for the whole
    tree. Where even that cannot be removed, the returned text names it.

    An interrupt is re-raised, with the tree kept exactly once
    (issue #10566). The rename is atomic: either the tree is at the claimed
    name and stays there, or it never left the scratch directory -- and the
    claim, empty or part-way, is released again so that it passes for
    nothing. Only a name that was free before this call is released: one
    that was taken is not this call's, however the interrupt came.

    A tree that cannot be put into ``directory`` is left exactly where it
    is, which asks nothing of the filesystem. Moving it to a temporary
    directory of its own would need that directory created, and the full
    disk that refused the name in ``directory`` refuses a new one there too:
    the only complete copy would then go with the scratch directory."""
    beside = os.path.join(directory, os.path.basename(tree))
    taken = os.path.lexists(beside)
    try:
        try:
            os.mkdir(beside)
        except OSError:
            return repr(tree), True
        try:
            _place_at(tree, beside)
        except OSError:
            shutil.rmtree(beside, ignore_errors=True)
            left = f" (an incomplete copy was left in {beside!r})"
            return repr(tree) + (left if os.path.lexists(beside) else ""), True
    except KeyboardInterrupt:
        if not taken and os.path.isdir(tree):
            shutil.rmtree(beside, ignore_errors=True)
        raise
    return repr(beside), False


def ensure_fresh_dir(
    path: str, *, keep: str | None = None, source: str | None = None
) -> None:
    """Recreate ``path`` as an empty directory, or raise :class:`SimError`
    naming it.

    Whatever is at ``path`` is removed first, and that removal reports no
    error of its own -- so anything still there afterwards is refused rather
    than reused: an earlier run's directory (its results must never pass for
    this run's), a file, a symbolic link. The creation itself is
    :func:`ensure_outdir` (issue #10280).

    ``keep`` is the tree a batch job's outputs were collected into, when
    ``path`` is where part of it is installed (issue #10402), and ``source``
    is that part: a directory whose contents are copied into the fresh
    ``path``, or a path where nothing was collected and nothing is copied.
    The job has run by then, and the caller's scratch directory would take
    the tree with it as a refusal, or a copy that failed, unwinds. It is kept
    instead, and the error says where: beside ``path`` under its own name,
    or -- where that fails -- still in the scratch directory, with the error
    an :class:`OutputsLeftInPlace` so that the directory is not removed. The
    caller therefore holds ``keep`` in a
    :class:`~klayout_tools.sim_scratch.ScratchDirectory`.

    An interrupt during that install (issue #10566) is re-raised with
    ``path`` either complete or gone: what the copy wrote is removed, so
    that it cannot pass for the unit's outputs, and a line on stderr names
    it as incomplete where it cannot be. The outputs themselves are the
    scratch directory's to keep.
    """
    try:
        shutil.rmtree(path, ignore_errors=True)
        if os.path.lexists(path) and _plain_directory(path):
            _refuse_blocked(path, "an earlier directory could not be removed")
        _ensure_replaceable(path)
        ensure_outdir(path)
        if source is not None and os.path.isdir(source):
            _copy_into(path, source)
    except SimError as exc:
        if keep is None:
            raise
        where, in_place = _keep_beside(keep, os.path.dirname(path))
        raise (OutputsLeftInPlace if in_place else SimError)(
            f"{exc}; the batch job had already run, and its collected outputs "
            f"were kept in {where}",
            code=exc.code,
        ) from exc
    except KeyboardInterrupt:
        if keep is not None:
            shutil.rmtree(path, ignore_errors=True)
            if os.path.lexists(path):
                print_best_effort(
                    f"klt sim: interrupted; the directory {path!r} is incomplete "
                    "and could not be removed"
                )
        raise

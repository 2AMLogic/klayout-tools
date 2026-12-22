"""``SimError`` -- split out of sim.py so sim_validate can raise it without a
cycle -- and the small input helpers, free of that same cycle, that raise it."""

from __future__ import annotations

import errno
import os
import shutil
from typing import Any

from ._jsonnum import is_finite_number, is_number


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
    """

    def __init__(self, *args: object, code: str | None = None) -> None:
        super().__init__(*args)
        self.code = code


class ShardDispatchClosed(SimError):
    """The set closed this member before its fleet command could start."""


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

    Any other value passes, a non-number included: type and range stay each
    field's own rule, with that rule's own wording.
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


def ensure_outdir(outdir: str) -> None:
    """Create the output directory ``outdir`` when it is missing, or raise
    :class:`SimError` naming it when it cannot be (issue #9320).

    An existing directory, or a symlink to one, is left alone. A path that
    exists but is not a directory -- a regular file, or a symlink whose
    target is absent -- is refused: ``os.makedirs(..., exist_ok=True)``
    absorbs ``EEXIST`` only for a directory, and the ``FileExistsError`` it
    lets through otherwise reached the ``klt sim`` caller as a traceback
    instead of the error envelope. Every other ``OSError`` from the creation
    is reported the same way, with the cause preserved.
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


def ensure_fresh_dir(path: str) -> None:
    """Recreate ``path`` as an empty directory, or raise :class:`SimError`
    naming it.

    Whatever is at ``path`` is removed first, and that removal reports no
    error of its own -- so anything still there afterwards is refused rather
    than reused: an earlier run's directory (its results must never pass for
    this run's), a file, a symbolic link. The creation itself is
    :func:`ensure_outdir` (issue #10280).
    """
    shutil.rmtree(path, ignore_errors=True)
    if os.path.lexists(path):
        leftover = (
            "an earlier directory could not be removed"
            if os.path.isdir(path) and not os.path.islink(path)
            else "a file or symbolic link is in its place"
        )
        raise SimError(
            f"cannot create output directory {path!r}: {leftover} "
            "(remove it or choose another output directory)"
        )
    ensure_outdir(path)

"""Standalone KLayout application selection and ``klayout -v`` version probe,
shared by every verb that launches or records the standalone application
(issue #8726).

``klt drc --engine klayout`` (:mod:`.drc_klayout_app`), ``klt
env-provenance check-engine`` (:mod:`.env_provenance_check_engine`) and the
runset launcher (:mod:`.runset_launch`, used by ``klt lvs`` / ``klt
extract``) each used to carry their own copy of this logic, and the copies
drifted (probe budget, exit-status handling, output stream, version regex).
This module lives in the ``shared-core`` group of ``import-boundaries.json``,
so every verb group imports it without a cross-verb edge.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any

from . import _warn
from ._jsonnum import is_finite_number
from ._paths import resolve_tool_binary

__all__ = [
    "KLAYOUT_BINARY_ENV_VAR",
    "KLAYOUT_EXECUTABLE",
    "KLAYOUT_PROBE_TIMEOUT_ENV_VAR",
    "KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S",
    "KLAYOUT_VERSION_PROBE_TIMEOUT_S",
    "REPORTED_VERSION_RE",
    "klayout_app_version",
    "klayout_binary_source",
    "klayout_probe_timeout_s",
    "resolve_klayout_executable",
    "soft_probe_timeout_s",
]

KLAYOUT_EXECUTABLE = "klayout"

KLAYOUT_BINARY_ENV_VAR = "KLT_KLAYOUT_BINARY"
"""Environment override for the standalone KLayout application (issue
#4950), honoured by ``klt drc --engine klayout``, ``klt lvs --engine
klayout-runset``, ``klt extract`` runsets and ``klt env-provenance
check-engine`` alike."""

KLAYOUT_VERSION_PROBE_TIMEOUT_S = 15.0
"""Default wall-clock budget for the ``klayout -v`` version probe (issue
#2689); :func:`klayout_probe_timeout_s` resolves the budget actually used."""

KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S = 600.0
"""Upper bound on the probe budget (issue #8383): ten minutes is already far
beyond any healthy ``klayout -v``, so a larger value only hides a hang."""

KLAYOUT_PROBE_TIMEOUT_ENV_VAR = "KLT_KLAYOUT_PROBE_TIMEOUT_S"
"""Host-level override of the probe budget (issue #8383): unset or blank
keeps :data:`KLAYOUT_VERSION_PROBE_TIMEOUT_S`; otherwise a finite number
``> 0`` and ``<=`` :data:`KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S` (seconds). A
property of the *host*, not of the deck -- the budget is wall clock, so on
a loaded shared box it is a scheduling stall, not the binary, that trips it
-- hence an environment variable, the same shape as ``KLT_YOSYS_TIMEOUT_S``."""

REPORTED_VERSION_RE = re.compile(r"\d+(?:\.\d+)+")
"""The first dotted version token of ``klayout -v`` output (any number of
numeric components)."""


def resolve_klayout_executable(
    klayout_binary: str | None, *, error_cls: type[Exception]
) -> tuple[str, str | None]:
    """Return ``(executable, override_path)`` for the standalone KLayout app.

    Issue #4950: ``klayout_binary`` (CLI ``--klayout-binary``), then
    ``$KLT_KLAYOUT_BINARY``, then ``klayout`` on PATH -- via the shared
    :func:`resolve_tool_binary`, so a named-but-unrunnable override raises
    ``error_cls`` naming its source and never falls back to PATH.
    ``override_path`` is the resolved absolute path when an override was in
    force, else ``None`` (the executable is then the bare ``klayout``).
    Which of the three inputs won is :func:`klayout_binary_source`.
    """
    if not klayout_binary and not os.environ.get(KLAYOUT_BINARY_ENV_VAR):
        return KLAYOUT_EXECUTABLE, None
    resolved = resolve_tool_binary(
        "klayout",
        {"klayout_binary": klayout_binary},
        option_key="klayout_binary",
        option_label="--klayout-binary",
        env_var=KLAYOUT_BINARY_ENV_VAR,
        request_dir=os.getcwd(),
        fallback_names=(KLAYOUT_EXECUTABLE,),
        error_cls=error_cls,
        install_hint="Install the standalone KLayout application.",
    )
    assert resolved is not None
    return resolved, resolved


def klayout_binary_source(klayout_binary: str | None) -> str:
    """Which input selected the standalone KLayout application (issue #8133):
    ``"flag"`` for ``klayout_binary`` (CLI ``--klayout-binary``), ``"env"``
    for a nonempty ``$KLT_KLAYOUT_BINARY``, ``"path"`` for ``klayout`` on
    ``PATH`` -- the precedence :func:`resolve_klayout_executable` applies, so
    an empty flag or variable falls through to the next input exactly as
    resolution does. It names the input that won, never the executable: with
    every input naming one executable ``environment.klayout_binary`` cannot
    tell the runs apart, and only this can.
    """
    if klayout_binary:
        return "flag"
    if os.environ.get(KLAYOUT_BINARY_ENV_VAR):
        return "env"
    return "path"


def klayout_probe_timeout_s(*, error_cls: type[Exception]) -> float:
    """The wall-clock budget for one ``klayout -v`` probe, resolved afresh on
    every call from ``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` (issue #8383): unset or
    blank -> :data:`KLAYOUT_VERSION_PROBE_TIMEOUT_S`; else a finite number
    ``> 0`` and ``<=`` :data:`KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S`. An
    invalid value raises ``error_cls`` naming the variable, the accepted
    range and the value -- never silently ignored.
    """
    raw = os.environ.get(KLAYOUT_PROBE_TIMEOUT_ENV_VAR, "").strip()
    if not raw:
        return KLAYOUT_VERSION_PROBE_TIMEOUT_S
    value: Any = raw
    try:
        value = float(raw)
    except ValueError:
        pass
    if (
        not is_finite_number(value)
        or value <= 0
        or value > KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S
    ):
        raise error_cls(
            f"{KLAYOUT_PROBE_TIMEOUT_ENV_VAR} must be a finite number > 0 and "
            f"<= {KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S:g} (seconds), the "
            "wall-clock budget for the 'klayout -v' version probe (default "
            f"{KLAYOUT_VERSION_PROBE_TIMEOUT_S:g}); got {raw!r}"
        )
    return value


class _InvalidProbeBudget(ValueError):
    """Raised by :func:`klayout_probe_timeout_s` inside
    :func:`soft_probe_timeout_s`, which always catches it."""


def soft_probe_timeout_s() -> float:
    """:func:`klayout_probe_timeout_s` for the soft probe (no declared
    minimum version): an invalid ``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` falls back
    to the default budget with a warning instead of failing a run that would
    otherwise succeed. Emitted through :func:`klayout_tools._warn.warn`, so
    a ``--format json`` invocation defers the line (issue #6935).
    """
    try:
        return klayout_probe_timeout_s(error_cls=_InvalidProbeBudget)
    except _InvalidProbeBudget as exc:
        _warn.warn(
            f"klt: warning: {exc} -- ignored because this run declares no "
            "minimum KLayout version; the 'klayout -v' probe uses the "
            f"default {KLAYOUT_VERSION_PROBE_TIMEOUT_S:g}s budget."
        )
        return KLAYOUT_VERSION_PROBE_TIMEOUT_S


def klayout_app_version(binary: str) -> str | None:
    """The standalone KLayout application's own reported version token
    (``<binary> -v``, stdout then stderr, parsed with
    :data:`REPORTED_VERSION_RE`), or ``None`` if unresolvable -- never
    raises. Fails soft on every failure mode (missing, failed launch,
    non-zero exit, timed out, unparseable). The budget is
    ``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` as :func:`soft_probe_timeout_s`
    resolves it (issue #8383).
    """
    budget = soft_probe_timeout_s()
    try:
        probe = subprocess.run(
            [binary, "-v"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=budget,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if probe.returncode != 0:
        return None
    output = ((probe.stdout or "") + "\n" + (probe.stderr or "")).strip()
    match = REPORTED_VERSION_RE.search(output)
    return match.group(0) if match else None

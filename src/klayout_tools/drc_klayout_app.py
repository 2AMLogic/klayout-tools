"""Standalone KLayout application resolution and version preflight for the
native-deck DRC engine (split out of :mod:`.drc_klayout_engine`, issue #4950,
to keep that module under its file-size ceiling)."""

import os
import re
import shutil
import subprocess
from typing import Any

from . import _warn, build_identity
from ._digest import sha256_file
from ._jsonnum import is_finite_number
from ._paths import resolve_tool_binary
from .drc import CODE_KLAYOUT_UNAVAILABLE, CODE_KLAYOUT_VERSION_TOO_OLD, DrcError

_KLAYOUT_EXECUTABLE = "klayout"

KLAYOUT_BINARY_ENV_VAR = "KLT_KLAYOUT_BINARY"
"""Environment override for the standalone KLayout application (issue #4950),
the same variable ``klt lvs --engine klayout-runset`` honors."""


def _resolve_klayout_executable(
    klayout_binary: str | None,
) -> tuple[str, str | None]:
    """Return ``(executable, override_path)`` for the standalone KLayout app.

    Issue #4950: ``klayout_binary`` (CLI ``--klayout-binary``), then
    ``$KLT_KLAYOUT_BINARY``, then ``klayout`` on PATH -- via the shared
    :func:`resolve_tool_binary`, so a named-but-unrunnable override raises
    :class:`DrcError` naming its source and never falls back to PATH.
    ``override_path`` is the resolved absolute path when an override was in
    force, else ``None`` (the executable is then the bare ``klayout``, so a
    no-override run is unchanged).
    """
    if not klayout_binary and not os.environ.get(KLAYOUT_BINARY_ENV_VAR):
        return _KLAYOUT_EXECUTABLE, None
    resolved = resolve_tool_binary(
        "klayout",
        {"klayout_binary": klayout_binary},
        option_key="klayout_binary",
        option_label="--klayout-binary",
        env_var=KLAYOUT_BINARY_ENV_VAR,
        request_dir=os.getcwd(),
        fallback_names=(_KLAYOUT_EXECUTABLE,),
        error_cls=DrcError,
        install_hint="Install the standalone KLayout application.",
    )
    assert resolved is not None
    return resolved, resolved


def _recorded_klayout_binary(exe: str, override: str | None) -> str:
    """The value recorded as ``environment.klayout_binary`` (issues
    #4950/#5844): the resolved override path when one was in force, else the
    PATH-resolved absolute path of ``exe``, else ``exe`` itself (the bare
    name the deck launch will use, when nothing on PATH resolves). Every
    ``--engine klayout`` report records which binary ran -- a no-override
    run is no longer silent about it (#5844).
    """
    if override is not None:
        return override
    return shutil.which(exe) or exe


def _klayout_environment(exe: str, override: str | None) -> dict[str, str | None]:
    """The ``environment`` block of an ``--engine klayout`` report (issue
    #8141): ``klayout_binary`` as :func:`_recorded_klayout_binary` resolves
    it, plus ``klayout_binary_sha256`` -- the lowercase bare-hex SHA-256 of
    that file, or ``None`` when it is not a readable existing file (the
    bare-name fallback, an unreadable path), so a report never fails for
    want of it. Two builds of one version print the same ``-v``, so only the
    digest tells them apart. It hashes whatever the recorded path names: a
    wrapper script on ``PATH`` hashes the wrapper, not the application it
    launches.
    """
    recorded = _recorded_klayout_binary(exe, override)
    try:
        digest = sha256_file(recorded)
    except OSError:
        digest = None
    return {"klayout_binary": recorded, "klayout_binary_sha256": digest}


def _warn_binary_mismatch(provenance: dict[str, Any]) -> None:
    """The ``--engine klayout`` wording of the version-mismatch warning
    (issue #5660), printed by both klayout-engine call sites on the block
    :func:`klayout_tools._provenance.build_provenance` returned.

    ``build_provenance`` computes ``klayout_version_mismatch`` from the same
    binary-derived value (``klayout_version_override``) but suppresses its
    own warning for those runs: its ``--with klayout==<expected>`` remedy
    pins the pip wheel, which is *not* the engine here and would not
    reproduce the run. No-op unless the block says ``klayout_version_mismatch``.

    Emitted through :func:`klayout_tools._warn.warn`, so a ``--format
    json`` invocation defers (and, ahead of an application error, drops)
    this line rather than prefixing it to the error envelope (issue
    #6935); the wording itself is unchanged.
    """
    if not provenance.get("klayout_version_mismatch"):
        return
    actual = provenance.get("klayout_version")
    expected = build_identity.recorded_klayout_version_expected()
    _warn.warn(
        f"klt: warning: the standalone KLayout application that ran this "
        f"deck reports version {actual!r}, but this klayout-tools build/"
        f"commit was tested against KLayout {expected} -- DRC/LVS report "
        "counts (deck content hash, rules_skipped, category_counts, ...) "
        f"may differ from a report generated with KLayout {expected}, even "
        "though the verdict itself is unaffected. To reproduce the exact "
        "engine: point --klayout-binary/$KLT_KLAYOUT_BINARY at (or "
        f"install) a KLayout {expected} application "
        "(https://www.klayout.de/build.html); the pip `klayout` package is "
        "a separate install and does not pin this engine. See "
        "docs/cli/drc.md, 'Engine' -> 'klayout'."
    )


KLAYOUT_VERSION_PROBE_TIMEOUT_S = 15.0
"""Default wall-clock budget for the ``klayout -v`` version probe (issue
#2689); :func:`_klayout_probe_timeout_s` resolves the budget actually used."""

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

_REQUESTED_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")
_REPORTED_VERSION_RE = re.compile(r"\d+(?:\.\d+)+")


def _parse_requested_klayout_version(value: str) -> tuple[int, ...]:
    """Validate a caller-declared ``min_klayout_version`` (issue #2689): dotted
    decimal components only (``0.30.12``). Raises :class:`DrcError` otherwise."""
    text = value.strip() if isinstance(value, str) else value
    if not isinstance(text, str) or not _REQUESTED_VERSION_RE.match(text):
        raise DrcError(
            f"invalid minimum KLayout version {value!r}: expected dotted "
            "decimal components such as '0.30.12'"
        )
    return tuple(int(part) for part in text.split("."))


def _klayout_version_at_least(
    found: tuple[int, ...], required: tuple[int, ...]
) -> bool:
    """Numeric component-wise comparison (``0.30.12 > 0.30.9``); missing
    trailing components count as zero."""
    width = max(len(found), len(required))
    pad = lambda v: v + (0,) * (width - len(v))  # noqa: E731
    return pad(found) >= pad(required)


def _klayout_probe_timeout_s() -> float:
    """The wall-clock budget for one ``klayout -v`` probe, resolved afresh on
    every call from ``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` (issue #8383): unset or
    blank -> :data:`KLAYOUT_VERSION_PROBE_TIMEOUT_S`; else a finite number
    ``> 0`` and ``<=`` :data:`KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S`. An
    invalid value raises :class:`DrcError` naming the variable, the accepted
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
        raise DrcError(
            f"{KLAYOUT_PROBE_TIMEOUT_ENV_VAR} must be a finite number > 0 and "
            f"<= {KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S:g} (seconds), the "
            "wall-clock budget for the 'klayout -v' version probe (default "
            f"{KLAYOUT_VERSION_PROBE_TIMEOUT_S:g}); got {raw!r}"
        )
    return value


def _soft_probe_timeout_s() -> float:
    """:func:`_klayout_probe_timeout_s` for the soft probe (no declared
    minimum): an invalid ``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` falls back to the
    default budget with a warning instead of failing a run that would
    otherwise succeed. Emitted through :func:`klayout_tools._warn.warn`, so
    a ``--format json`` invocation defers the line (issue #6935).
    """
    try:
        return _klayout_probe_timeout_s()
    except DrcError as exc:
        _warn.warn(
            f"klt: warning: {exc} -- ignored because this run declares no "
            "--min-klayout-version; the 'klayout -v' probe uses the default "
            f"{KLAYOUT_VERSION_PROBE_TIMEOUT_S:g}s budget."
        )
        return KLAYOUT_VERSION_PROBE_TIMEOUT_S


def _host_load_clause() -> str:
    """`` (host 1-minute load average 91.20 on 16 logical CPUs)`` -- what
    tells a stalled host from a broken installation in a probe-timeout error
    (issue #8383): a ``klayout -v`` that spends ~0.2 s of CPU yet misses a
    wall-clock budget on a host whose load dwarfs its CPU count was starved,
    not broken. Each part is omitted where the platform does not provide it.
    """
    try:
        load = os.getloadavg()[0]
    except (AttributeError, OSError):
        return ""
    cpus = os.cpu_count()
    if cpus:
        return f" (host 1-minute load average {load:.2f} on {cpus} logical CPUs)"
    return f" (host 1-minute load average {load:.2f})"


def _preflight_klayout_version(executable: str, min_version: str | None) -> str | None:
    """Refuse to run a deck on a standalone ``klayout`` application older than
    the caller-declared minimum (issue #2689), and return the version the
    *same* executable reported from its ``-v`` probe (issue #5660) so the
    caller's provenance can name the binary that actually ran the deck.

    The probe runs on every call -- exactly once per run, shared by the
    floor check and provenance. With ``min_version`` declared, every failure
    mode is fatal exactly as before: :class:`DrcError` for an invalid
    minimum, an invalid ``$KLT_KLAYOUT_PROBE_TIMEOUT_S``, a
    missing/failed/timed-out/unparseable probe, or a detected version below
    the minimum. Never bypassed by ``allow_deck_errors`` or
    ``allow_missing_host_tools``; passing proves only the version, not that
    an arbitrary deck is compatible. Without a declared minimum the same
    probe fails *soft*: any failure returns ``None`` (recorded by the caller
    as ``klayout_version: null``) rather than failing a run that passed no
    floor and would otherwise succeed -- no new failure mode on the default
    path. Both probes spend the budget :func:`_klayout_probe_timeout_s`
    resolves.
    """
    if min_version is None:
        return _klayout_app_version(executable)
    required = _parse_requested_klayout_version(min_version)
    required_text = ".".join(str(c) for c in required)
    budget = _klayout_probe_timeout_s()
    try:
        probe = subprocess.run(
            [executable, "-v"],
            capture_output=True,
            text=True,
            timeout=budget,
        )
    except FileNotFoundError as exc:
        raise DrcError(
            f"cannot verify the minimum KLayout version ({required_text}): "
            f"{executable!r} binary not found on PATH. Install KLayout "
            f">= {required_text} (https://www.klayout.de/build.html) or omit "
            f"the minimum version. ({exc})",
            code=CODE_KLAYOUT_UNAVAILABLE,
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise DrcError(
            f"cannot verify the minimum KLayout version ({required_text}): "
            f"'{executable} -v' did not complete within {budget:g}s"
            f"{_host_load_clause()}. The budget is wall-clock, so a loaded "
            "host can stall the probe while the installation is fine: if "
            f"'{executable} -v' answers quickly when run by hand, raise "
            f"{KLAYOUT_PROBE_TIMEOUT_ENV_VAR} (default "
            f"{KLAYOUT_VERSION_PROBE_TIMEOUT_S:g}, max "
            f"{KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S:g}); otherwise check the "
            "installation."
        ) from exc
    except OSError as exc:
        raise DrcError(
            f"cannot verify the minimum KLayout version ({required_text}): "
            f"could not launch '{executable} -v' ({exc}). Check that the "
            f"binary is executable and install KLayout >= {required_text}.",
            code=CODE_KLAYOUT_UNAVAILABLE,
        ) from exc
    output = ((probe.stdout or "") + "\n" + (probe.stderr or "")).strip()
    if probe.returncode != 0:
        raise DrcError(
            f"cannot verify the minimum KLayout version ({required_text}): "
            f"'{executable} -v' exited with status {probe.returncode}. "
            f"Reinstall or update KLayout. Output:\n{output}"
        )
    match = _REPORTED_VERSION_RE.search(output)
    if match is None:
        raise DrcError(
            f"cannot verify the minimum KLayout version ({required_text}): "
            f"could not parse a version from '{executable} -v' output. "
            f"Check the installation. Output:\n{output}"
        )
    found = tuple(int(part) for part in match.group(0).split("."))
    if not _klayout_version_at_least(found, required):
        raise DrcError(
            f"the standalone KLayout application on PATH is version "
            f"{match.group(0)}, but this run requires >= {required_text}. "
            f"Install or update the KLayout application to {required_text} "
            "or newer (https://www.klayout.de/build.html); the pip `klayout` "
            "package is a separate install and is not used by --engine "
            "klayout. See docs/cli/drc.md, 'Engine' -> 'klayout'.",
            code=CODE_KLAYOUT_VERSION_TOO_OLD,
        )
    return match.group(0)


def _klayout_app_version(binary: str) -> str | None:
    """The standalone KLayout application's own reported version token
    (``<binary> -v``, parsed with :data:`_REPORTED_VERSION_RE`), or ``None``
    if unresolvable -- never raises. The issue #5660 counterpart of
    ``_provenance.yosys_version`` (issue #2423): ``--engine klayout``
    records this value as ``provenance.klayout_version`` so the envelope
    names the binary that ran the deck, never klt's own pip ``klayout``
    wheel. Fails soft on every failure mode (missing, failed, timed-out,
    unparseable) because it runs even when no ``--min-klayout-version``
    floor was declared. Sits here rather than beside ``yosys_version`` so
    it shares this module's regex and budget instead of importing them
    across the ``drc`` -> ``_provenance`` edge. The budget is the same
    ``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` the strict probe honours (issue #8383),
    resolved by :func:`_soft_probe_timeout_s`.
    """
    budget = _soft_probe_timeout_s()
    try:
        probe = subprocess.run(
            [binary, "-v"],
            capture_output=True,
            text=True,
            timeout=budget,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if probe.returncode != 0:
        return None
    output = ((probe.stdout or "") + "\n" + (probe.stderr or "")).strip()
    match = _REPORTED_VERSION_RE.search(output)
    return match.group(0) if match else None

"""Standalone KLayout application resolution, version preflight and
binary-derived report provenance (``environment`` and ``provenance``) for the
native-deck DRC engine (split out of :mod:`.drc_klayout_engine`, issue #4950,
to keep that module under its file-size ceiling)."""

import os
import re
import shutil
import subprocess
from typing import Any

from . import _warn, build_identity
from ._digest import sha256_file
from ._provenance import build_provenance
from .drc import CODE_KLAYOUT_UNAVAILABLE, CODE_KLAYOUT_VERSION_TOO_OLD, DrcError
from .klayout_app import KLAYOUT_BINARY_ENV_VAR as KLAYOUT_BINARY_ENV_VAR
from .klayout_app import (
    KLAYOUT_EXECUTABLE,
    KLAYOUT_PROBE_TIMEOUT_ENV_VAR,
    KLAYOUT_VERSION_PROBE_TIMEOUT_MAX_S,
    KLAYOUT_VERSION_PROBE_TIMEOUT_S,
    REPORTED_VERSION_RE,
    klayout_app_version,
    klayout_binary_source,
    klayout_probe_timeout_s,
    resolve_klayout_executable,
    soft_probe_timeout_s,
)

_KLAYOUT_EXECUTABLE = KLAYOUT_EXECUTABLE


def _resolve_klayout_executable(
    klayout_binary: str | None,
) -> tuple[str, str | None]:
    """Return ``(executable, override_path)`` for the standalone KLayout app:
    the shared-core :func:`klayout_tools.klayout_app.resolve_klayout_executable`
    (issues #4950/#8726) bound to :class:`DrcError`, so a named-but-unrunnable
    override is a DRC error naming its source and never falls back to PATH.
    """
    return resolve_klayout_executable(klayout_binary, error_cls=DrcError)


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


def _klayout_provenance(
    *,
    deck_file: str,
    pdk: dict[str, Any] | None,
    input_path: str,
    deck_vars: dict[str, str] | None,
    klayout_app_version: str | None,
    klayout_binary: str | None,
) -> dict[str, Any]:
    """The ``provenance`` block of an ``--engine klayout`` verdict report: the
    shared block with the binary-derived version pair (issue #5660 --
    ``klayout_version`` is the application's own ``-v``, the wheel moves to
    ``klayout_module_version``) plus ``klayout_binary_source`` (issue #8133):
    the input that selected the executable, ``flag``/``env``/``path`` as
    :func:`klayout_tools.klayout_app.klayout_binary_source` classifies it.
    Written whatever the probe answered and whether or not an override was in
    force -- ``environment`` says *which* binary ran, and this says *how* it
    was chosen, which the resolved path cannot show once the inputs agree.
    """
    provenance = build_provenance(
        deck_name=os.path.basename(deck_file),
        deck_path=deck_file,
        pdk=pdk,
        input_path=input_path,
        deck_options=deck_vars,
        include_klayout_version_mismatch=True,
        klayout_version_override=klayout_app_version,
        klayout_version_override_active=True,
    )
    provenance["klayout_binary_source"] = klayout_binary_source(klayout_binary)
    return provenance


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


_REQUESTED_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")
_REPORTED_VERSION_RE = REPORTED_VERSION_RE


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
    """:func:`klayout_tools.klayout_app.klayout_probe_timeout_s` bound to
    :class:`DrcError` (issue #8383): an invalid
    ``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` is a DRC error naming the variable."""
    return klayout_probe_timeout_s(error_cls=DrcError)


_soft_probe_timeout_s = soft_probe_timeout_s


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
    """The standalone KLayout application's own reported version token, or
    ``None`` if unresolvable -- never raises. The issue #5660 counterpart of
    ``_provenance.yosys_version``: ``--engine klayout`` records this value as
    ``provenance.klayout_version``. Delegates to the shared-core
    :func:`klayout_tools.klayout_app.klayout_app_version` (issue #8726), the
    same probe ``klt env-provenance check-engine`` and the runset launcher
    use, so all three honour ``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` alike."""
    return klayout_app_version(binary)

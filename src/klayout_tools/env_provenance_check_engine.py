"""Report-vs-environment KLayout engine check for ``klt env-provenance``:
``check-engine`` (issue #8511).

A sibling of :mod:`klayout_tools.env_provenance`, split out for the same
``file-size-baseline.json`` ratchet reason as
:mod:`klayout_tools.env_provenance_json_stream`;
:mod:`klayout_tools.cli.env_provenance_cmd` owns the CLI adapter.

``klayout-tools`` declares ``klayout>=0.30`` -- a floor, not a pin -- so a
pinned ``klayout-tools==X`` resolves whichever ``klayout`` wheel is newest on
the day, and a committed report's ``provenance.klayout_version`` cannot be
re-derived from the klt pin alone. ``provenance.klayout_version_mismatch``
does not answer this: it compares the running engine with the version klt
was *tested against*, not with the version a *report* recorded, and
``--rerun`` excludes the field as volatile. :func:`check_engine_files` is
the missing report-vs-environment check.

**Which recorded version is the engine depends on the report** -- the
binary-engine contract of ``docs/cli/drc.md`` (issue #5660):

- A report carrying ``provenance.klayout_module_version`` is
  *binary-backed* (``klt drc --engine klayout``): ``klayout_version`` is the
  standalone application's own ``-v``, ``klayout_module_version`` the pip
  wheel. Comparing ``klayout_version`` with the running wheel rejects the
  very environment that wrote the report and accepts one in which both
  components changed, so the engine comparison reads the *application*, and
  the wheel comparison is reported apart, under ``wheel``.
- Older standalone DRC reports record only the wheel. Their application
  version is unrecorded.
- For other reports the checker compares ``klayout_version`` with the wheel.

The application is selected and probed exactly as ``--engine klayout``
selects and probes it (``--klayout-binary``, ``$KLT_KLAYOUT_BINARY``,
``klayout`` on ``PATH``; ``<binary> -v``). That logic is mirrored here rather
than imported from :mod:`klayout_tools.drc_klayout_app` because
``import-boundaries.json`` keeps verb groups self-contained -- the reason
that module gives for not importing across the ``drc`` -> ``_provenance``
edge. ``tests/test_env_provenance_check_engine.py`` pins the mirror to the
original.

Fail closed: exit ``0`` only when every file's engine comparison is
``match``. A report that records no engine version (``unrecorded``) and a
current engine that cannot be determined (``unresolved``) both exit ``3`` --
a gate that passes when nothing could be compared is not a gate.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from . import build_identity
from ._paths import resolve_tool_binary
from .env_provenance import (
    LEAKS_FOUND_EXIT_CODE,
    SCHEMA_VERSION,
    EnvironmentProvenanceError,
    _load_json_envelope,
)

__all__ = ["check_engine_files"]

#: Exit code of ``klt env-provenance check-engine`` when the check ran and a
#: file did not match -- "ran and found something", the code ``scan`` and
#: ``lint-envelope`` share (``docs/json-contract.md``).
ENGINE_MISMATCH_EXIT_CODE = LEAKS_FOUND_EXIT_CODE

#: Per-file verdicts. ``match`` and ``mismatch`` are the compared answers;
#: ``unrecorded`` names a gap on the report's side and ``unresolved`` a gap
#: on the environment's, so the remedy text can say which side to fix.
MATCH = "match"
MISMATCH = "mismatch"
UNRECORDED = "unrecorded"
UNRESOLVED = "unresolved"

#: Aggregate precedence: the worst verdict any file received.
_SEVERITY = (MISMATCH, UNRECORDED, UNRESOLVED)

#: What a report's ``provenance.klayout_version`` names.
WHEEL_ENGINE = "wheel"
BINARY_ENGINE = "binary"

#: The override ``--engine klayout`` honours (mirrors
#: ``drc_klayout_app.KLAYOUT_BINARY_ENV_VAR``), so the application compared
#: here is the one a re-run would launch.
KLAYOUT_BINARY_ENV_VAR = "KLT_KLAYOUT_BINARY"

#: Mirrors ``drc_klayout_app.KLAYOUT_VERSION_PROBE_TIMEOUT_S`` and its
#: ``_REPORTED_VERSION_RE``: the first dotted version token of ``klayout -v``.
_PROBE_TIMEOUT_S = 15.0
_REPORTED_VERSION_RE = re.compile(r"\d+(?:\.\d+)+")


def _reinstall_spec() -> str | None:
    """The running build's ``klt_reinstall_spec`` -- the value
    ``provenance.klt_reinstall_spec`` carries (issue #4412) -- so the remedy
    re-obtains the build a report names."""
    ident = build_identity.identity()
    return build_identity.reinstall_spec(ident, build_identity.build_version())


def _wheel_pin(version: str) -> str:
    """The recorded-engine reconstruction recipe of ``docs/cli/version.md``
    -- never a fabricated command when the build is not reinstallable."""
    spec = _reinstall_spec()
    if spec is None:
        return (
            "this klayout-tools build is not reinstallable from a single spec "
            "(dirty working tree, or no recorded commit) -- the engine "
            f"constraint itself is `--with klayout=={version}`"
        )
    return f'uvx --from "{spec}" --with "klayout=={version}" klt ...'


def _selected_klayout_binary(klayout_binary: str | None) -> tuple[str, str | None]:
    """``(executable, override_path)`` -- the mirror of
    ``drc_klayout_app._resolve_klayout_executable``. No override in force
    means the bare ``klayout`` a deck launch looks up on ``PATH``; an override
    that is not runnable raises :class:`EnvironmentProvenanceError` naming
    its source and never falls back to ``PATH``."""
    if not klayout_binary and not os.environ.get(KLAYOUT_BINARY_ENV_VAR):
        return "klayout", None
    resolved = resolve_tool_binary(
        "klayout",
        {"klayout_binary": klayout_binary},
        option_key="klayout_binary",
        option_label="--klayout-binary",
        env_var=KLAYOUT_BINARY_ENV_VAR,
        request_dir=os.getcwd(),
        fallback_names=("klayout",),
        error_cls=EnvironmentProvenanceError,
        install_hint="Install the standalone KLayout application.",
    )
    assert resolved is not None
    return resolved, resolved


def _klayout_app_version(binary: str) -> str | None:
    """The standalone application's own reported version token
    (``<binary> -v``), or ``None`` if unresolvable -- never raises. The
    mirror of ``drc_klayout_app._klayout_app_version``, which records
    ``provenance.klayout_version`` for ``--engine klayout``."""
    try:
        probe = subprocess.run(
            [binary, "-v"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if probe.returncode != 0:
        return None
    output = ((probe.stdout or "") + "\n" + (probe.stderr or "")).strip()
    match = _REPORTED_VERSION_RE.search(output)
    return match.group(0) if match else None


def _version(value: Any) -> str | None:
    """A recorded version as a non-empty string, else ``None``: absent,
    ``null`` and a non-string are all "nothing was recorded", never a value
    to compare."""
    return value if isinstance(value, str) and value else None


class _RecordedEngines(NamedTuple):
    kind: str | None = None
    engine: str | None = None
    wheel: str | None = None
    legacy_drc: bool = False


def _recorded_engines(payload: Any) -> _RecordedEngines:
    provenance = payload.get("provenance") if isinstance(payload, Mapping) else None
    if not isinstance(provenance, Mapping):
        return _RecordedEngines()
    version = _version(provenance.get("klayout_version"))
    if "klayout_module_version" in provenance:
        return _RecordedEngines(
            BINARY_ENGINE, version, _version(provenance.get("klayout_module_version"))
        )
    # Released standalone DRC emitted either a violation report or a rule listing.
    # Wheel-backed LVS also says engine="klayout", but has neither DRC field.
    if payload.get("engine") == "klayout" and (
        "violation_count" in payload or payload.get("mode") == "list_rule_categories"
    ):
        return _RecordedEngines(BINARY_ENGINE, wheel=version, legacy_drc=True)
    if "klayout_version" in provenance:
        return _RecordedEngines(WHEEL_ENGINE, version)
    return _RecordedEngines()


def _verdict(recorded: str | None, actual: str | None) -> str:
    """``match``/``mismatch`` when both sides are known; the report's gap
    (``unrecorded``) is named before the environment's (``unresolved``)."""
    if recorded is None:
        return UNRECORDED
    if actual is None:
        return UNRESOLVED
    return MATCH if recorded == actual else MISMATCH


def _worst(verdicts: Iterable[str]) -> str:
    seen = tuple(verdicts)
    for token in _SEVERITY:
        if token in seen:
            return token
    return MATCH


def _mismatch_remedy(kind: str | None, recorded: str) -> str:
    if kind == BINARY_ENGINE:
        return (
            "to reproduce the engine that ran this deck: point "
            "--klayout-binary/$KLT_KLAYOUT_BINARY at (or install) a KLayout "
            f"{recorded} application (https://www.klayout.de/build.html); "
            "--with klayout== pins the pip wheel, which does not select "
            "this engine -- see docs/cli/drc.md, 'Pinning the KLayout "
            "application'"
        )
    return (
        "to re-run under the engine that wrote this report: "
        f"{_wheel_pin(recorded)} -- see docs/cli/version.md, 'Pinning the "
        "KLayout engine version'"
    )


def _unrecorded_remedy(kind: str | None) -> str:
    if kind is None:
        return "the document records no KLayout engine version"
    tail = (
        "; a null there means the application's -v probe failed when the "
        "report was written"
        if kind == BINARY_ENGINE
        else ""
    )
    return (
        "the report records no KLayout engine version "
        "(provenance.klayout_version is missing, null or not a string), so "
        "this environment cannot be confirmed against it -- re-run the "
        "check that produced the report to record it" + tail
    )


def _unresolved_remedy(kind: str | None, recorded: str, binary: str | None) -> str:
    if kind == BINARY_ENGINE:
        return (
            "the currently selected KLayout application "
            f"({binary!r}) did not report a version -- install it, or point "
            "--klayout-binary/$KLT_KLAYOUT_BINARY at a KLayout "
            f"{recorded} application"
        )
    return "the running klayout Python module reported no version"


def _engine_remedy(entry: Mapping[str, Any], binary: str | None) -> str | None:
    status = entry["status"]
    kind, recorded = entry["engine"], entry["recorded"]
    if status == MISMATCH:
        return _mismatch_remedy(kind, recorded)
    if status == UNRECORDED:
        return _unrecorded_remedy(kind)
    if status == UNRESOLVED:
        return _unresolved_remedy(kind, recorded, binary)
    return None


def _check_file(
    path: str,
    versions: _RecordedEngines,
    *,
    wheel_version: str | None,
    binary: str | None,
    binary_version: str | None,
) -> dict[str, Any]:
    """One ``files[]`` entry: the engine comparison decides ``status``; the
    wheel comparison of a binary-backed report rides along and only ever
    adds to ``remedy``."""
    binary_backed = versions.kind == BINARY_ENGINE
    actual = binary_version if binary_backed else wheel_version
    entry: dict[str, Any] = {
        "file": str(path),
        "engine": versions.kind,
        "recorded": versions.engine,
        "actual": actual,
        "status": _verdict(versions.engine, actual),
        "wheel": None,
    }
    if versions.legacy_drc:
        remedy: str | None = (
            "this DRC format records only the Python wheel version. Re-run the "
            "check with a current klayout-tools build to record the standalone "
            "application version"
        )
    else:
        remedy = _engine_remedy(entry, binary)
    if binary_backed:
        wheel_verdict = _verdict(versions.wheel, wheel_version)
        entry["wheel"] = {
            "recorded": versions.wheel,
            "actual": wheel_version,
            "status": wheel_verdict,
        }
        if wheel_verdict == MISMATCH and versions.wheel is not None:
            pin = (
                "to run klt itself under the recorded wheel: "
                f"{_wheel_pin(versions.wheel)}"
            )
            if remedy is None:
                remedy = f"the application matches; the pip wheel differs: {pin}"
            else:
                remedy = f"{remedy}; the pip wheel differs too: {pin}"
    entry["remedy"] = remedy
    return entry


def check_engine_files(
    paths: Iterable[str], *, klayout_binary: str | None = None
) -> dict[str, Any]:
    """Compare each committed JSON report in ``paths`` with the KLayout
    engine this environment would use (issue #8511).

    Returns ``{schema_version, status, wheel_status, environment, file_count,
    files[]}``. A ``files[]`` entry is ``{file, engine, recorded, actual,
    status, wheel, remedy}``: ``engine`` is ``"binary"`` or ``"wheel"`` (the
    kind of engine the report's ``provenance.klayout_version`` names) or
    ``None`` when it records none; ``status`` is the engine comparison --
    ``match``, ``mismatch``, ``unrecorded`` or ``unresolved``; ``wheel`` is
    the wheel comparison of a binary-backed report (``None`` otherwise) and
    never decides ``status``; ``remedy`` is ``None`` when everything
    matched. ``status`` and ``wheel_status`` aggregate their files by worst
    verdict.

    The application is probed only when a binary-backed report is in the
    batch, so a wheel-backed check never needs a ``klayout`` install; an
    override named by ``klayout_binary`` or ``$KLT_KLAYOUT_BINARY`` is
    validated either way. It raises :class:`EnvironmentProvenanceError` for
    an override that is not runnable and for a file that cannot be read or
    is not valid JSON -- never a silent verdict.
    """
    wheel_version = build_identity.klayout_version()
    recorded = [(path, _recorded_engines(_load_json_envelope(path))) for path in paths]
    needs_binary = any(versions.kind == BINARY_ENGINE for _, versions in recorded)

    binary: str | None = None
    binary_version: str | None = None
    if needs_binary or klayout_binary or os.environ.get(KLAYOUT_BINARY_ENV_VAR):
        executable, _override = _selected_klayout_binary(klayout_binary)
        if needs_binary:
            binary = shutil.which(executable) or executable
            binary_version = _klayout_app_version(executable)

    entries = [
        _check_file(
            path,
            versions,
            wheel_version=wheel_version,
            binary=binary,
            binary_version=binary_version,
        )
        for path, versions in recorded
    ]
    wheel_verdicts = [e["wheel"]["status"] for e in entries if e["wheel"] is not None]
    return {
        "schema_version": SCHEMA_VERSION,
        "status": _worst(e["status"] for e in entries),
        "wheel_status": _worst(wheel_verdicts) if wheel_verdicts else None,
        "environment": {
            "klayout_wheel_version": wheel_version,
            "klayout_binary": binary,
            "klayout_binary_version": binary_version,
        },
        "file_count": len(entries),
        "files": entries,
    }

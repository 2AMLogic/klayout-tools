"""Standalone KLayout runset launcher shared by the LVS and extract engines."""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any

from . import klayout_app
from ._magic_input import refuse_magic_input
from ._paths import resolve_tool_binary
from ._provenance import build_provenance, sha256_file
from .klayout_app import KLAYOUT_BINARY_ENV_VAR as KLAYOUT_BINARY_ENV_VAR
from .netlist_normalize_scan import check_spice_reader_parameters

_ERROR_LINE_RE = re.compile(r"^\s*ERROR\b", re.IGNORECASE)


def resolve_path(path: str, base_dir: str) -> str:
    expanded = os.path.expanduser(os.path.expandvars(path))
    return expanded if os.path.isabs(expanded) else os.path.join(base_dir, expanded)


def sha_prefixed(path: str | None) -> str | None:
    digest = sha256_file(path)
    return f"sha256:{digest}" if digest is not None else None


def resolve_klayout_binary(
    options: dict[str, Any], request_dir: str, *, error_cls: type[Exception]
) -> str:
    """Locate the standalone KLayout application for a runset request."""
    resolved = resolve_tool_binary(
        "klayout",
        options,
        option_key="klayout_binary",
        option_label="options.klayout_binary",
        env_var=KLAYOUT_BINARY_ENV_VAR,
        request_dir=request_dir,
        fallback_names=("klayout",),
        error_cls=error_cls,
        install_hint=(
            "Install the standalone KLayout application "
            "(https://www.klayout.de/build.html) -- the pip `klayout` package "
            "cannot run a PDK runset -- or use engine 'klayout' instead."
        ),
    )
    assert resolved is not None
    return resolved


def run_runset(
    *,
    binary: str,
    deck_file: str,
    layout: str,
    reference: str,
    top: str | None,
    deck_vars: dict[str, str],
    timeout_s: float,
    work_dir: str,
    error_cls: type[Exception],
    timeout_knob: str = "options.runset_timeout_s",
) -> tuple[str, subprocess.CompletedProcess[str]]:
    """Return the database path and process result, including non-zero exits
    that produced a database. Raise the caller's error on a Magic layout
    (issue #10749 -- the standalone application would read it at an unknown
    scale), a launch failure, a timeout, or a missing database.
    """

    # cwd=work_dir below: path arguments must not depend on klt's own cwd.
    binary = os.path.abspath(binary) if os.sep in binary else binary
    deck_file, layout, reference = (
        os.path.abspath(p) for p in (deck_file, layout, reference)
    )
    # The standalone runset reads its schematic without going through read_netlist.
    try:
        check_spice_reader_parameters(reference)
    except (OSError, ValueError) as exc:
        raise error_cls(
            f"could not parse reference netlist '{reference}': {exc}"
        ) from exc
    refuse_magic_input(layout, error_cls)
    report_path = os.path.join(work_dir, "report.lvsdb")
    cmd = [
        binary,
        "-b",
        "-r",
        deck_file,
        "-rd",
        f"input={layout}",
        "-rd",
        f"schematic={reference}",
        "-rd",
        f"report={report_path}",
    ]
    if top:
        cmd.extend(["-rd", f"top={top}", "-rd", f"topcell={top}"])
    for name, value in deck_vars.items():
        cmd.extend(["-rd", f"{name}={value}"])
    try:
        # cwd=work_dir catches only cwd-relative side files, not where
        # ``<top>_extracted.cir`` lands (#5481; see extract_runset.py).
        completed = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout_s, cwd=work_dir
        )
    except FileNotFoundError as exc:
        raise error_cls(
            f"could not launch klayout: '{binary}' could not be executed ({exc})"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise error_cls(
            f"the LVS runset did not complete within {timeout_s}s (raise "
            f"{timeout_knob} to allow more time)"
        ) from exc

    output = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0 and not os.path.isfile(report_path):
        raise error_cls(nonzero_exit_message(binary, completed))
    if not os.path.isfile(report_path):
        raise error_cls(
            "the LVS runset did not write an .lvsdb database -- it likely "
            "failed before comparing (klayout can exit 0 in that case). "
            f"klayout's own output:\n{output.strip()}"
        )
    return report_path, completed


def nonzero_exit_message(
    binary: str, completed: subprocess.CompletedProcess[str]
) -> str:
    """Error text for a runset that exited non-zero without a usable verdict."""
    output = (completed.stdout or "") + (completed.stderr or "")
    errors = error_lines(output)
    cause = f"last error: {errors[-1]}\n" if errors else ""
    app_version = application_version(binary) or "unknown"
    return (
        f"{cause}klayout exited with status {completed.returncode} while "
        f"running the LVS runset -- no trustworthy verdict (klayout "
        f"application {app_version}, pip klayout module "
        f"{module_version()}). klayout's own output:\n{output.strip()}"
    )


def error_lines(output: str) -> list[str]:
    return [ln.strip() for ln in output.splitlines() if _ERROR_LINE_RE.match(ln)]


def module_version() -> str:
    """Version of the pip ``klayout`` module (``unknown`` if unreadable)."""
    from importlib import metadata

    try:
        return metadata.version("klayout")
    except metadata.PackageNotFoundError:
        return "unknown"


def application_version(binary: str) -> str | None:
    """Version string of the standalone application (``klayout -v``), or
    ``None`` -- the shared-core probe ``klt drc --engine klayout`` records
    (issue #8726): ``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` budget, a non-zero exit
    is ``None``, stdout and stderr are both scanned, and every dotted
    component is kept."""
    return klayout_app.klayout_app_version(binary)


def runset_provenance(
    input_path: str, application_version: str | None, pdk: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The shared ``provenance`` block of a ``klayout-runset`` report (issue
    #9670). The runset runs under the standalone application, so
    ``klayout_version`` is that application's own ``-v`` -- the one
    ``application_version`` the caller probed once and also records as
    ``provenance.runset.klayout_application_version`` -- and the pip wheel
    moves to ``klayout_module_version``: the rule ``klt drc --engine klayout``
    follows since #5660, so one report never names two KLayouts. ``None`` (a
    failed probe) stays ``null``; the wheel is never passed off as the engine.
    ``pdk`` is a resolved ``find_pdk`` record to pin (issue #11284), or
    ``None``.
    """
    return build_provenance(
        input_path=input_path,
        pdk=pdk,
        klayout_version_override=application_version,
        klayout_version_override_active=True,
    )

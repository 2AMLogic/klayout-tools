"""Opt-in SDC drift check for ``klt sta`` (issue #5236).

A flow that keeps its constraints in a committed ``.sdc`` must duplicate them
into the ``klt sta`` request, and nothing noticed the two diverging. With
``request.sdc_check = {"path": "<file>.sdc"}`` the file is read with a small
**pure-Python** reader (:mod:`klayout_tools._sta_sdc_reader`) -- no Tcl is
executed, nothing reaches OpenSTA, the SDC is never a constraint source -- and
the supported commands (``create_clock``, ``set_input_delay``,
``set_output_delay``, ``set_clock_uncertainty`` and ``set_multicycle_path``)
are compared with the request here. Other commands and unsupported forms
appear by name in ``unchecked``. The response counts unchecked lines from
supported commands in ``unchecked_supported_count``. An unchecked command
suppresses inferred absences for that command alone. After this filtering, an
empty mismatch list gives ``status`` of ``match`` -- unless something the
request asked for could not be compared at all, which is named under
``not_compared`` and reads ``drift`` (issue #11037: an I/O-delay line whose
``-reference_pin`` form the reader cannot read).

Drift is data, not a gate: the response block is informational and the exit
code is unaffected. Split out of ``post_route_sta.py`` (per-file size ratchet,
issue #2766); validation raises the shared ``PostRouteStaError``.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from typing import Any

from . import _sta_io_delay_clock as _io_delay_clock
from . import env_provenance
from ._sta_clock_uncertainty import uncertainty_clock_names
from ._sta_io_delay_clock import (
    IoDelayMap,
    entry_bound,
    entry_clock,
    entry_reference_pin,
)
from ._sta_reference_pin import ECHO_KEY, reference_entries
from ._sta_sdc_multicycle import compare_multicycle
from ._sta_sdc_reader import (
    _SUPPORTED,
    REFERENCE_PIN_NOT_COMPARED,
    parse_sdc,
)
from .post_route_sta_errors import PostRouteStaError

_TOLERANCE = 1e-9


def resolve_sdc_check(field: Any, request_dir: str) -> str | None:
    """Validate ``request.sdc_check`` and return the absolute SDC path
    (``None`` when the field is omitted/null)."""
    if field is None:
        return None
    if not isinstance(field, dict) or set(field) != {"path"}:
        raise PostRouteStaError(
            'request.sdc_check must be an object {"path": "<file>.sdc"}'
        )
    given = field["path"]
    if not isinstance(given, str) or not given:
        raise PostRouteStaError("request.sdc_check.path must be a non-empty string")
    path = given if os.path.isabs(given) else os.path.join(request_dir, given)
    if not os.path.isfile(path):
        raise PostRouteStaError(f"sdc_check file not found: {given}")
    return os.path.abspath(path)


def _same(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= _TOLERANCE


def _mismatch(
    command: str, subject: Any, sdc: Any, request: Any, **extra: Any
) -> dict[str, Any]:
    return {
        "command": command,
        "subject": subject,
        "sdc_value": sdc,
        "request_value": request,
        **extra,
    }


def _compare_clocks(commands, clocks, out):
    sdc_by_name: dict[str, float] = {}
    for c in commands:
        if c["cmd"] != "create_clock":
            continue
        sdc_by_name[c["subject"]] = c["value"]
        req = next((k for k in clocks if k["port"] == c["subject"]), None)
        period = req["period_ns"] if req else None
        accepted = list(period.values()) if isinstance(period, dict) else [period]
        if not any(_same(c["value"], p) for p in accepted):
            out.append(
                _mismatch(
                    "create_clock", c["subject"], c["value"], period, line=c["line"]
                )
            )
    for k in clocks:
        if k["port"] not in sdc_by_name:
            out.append(_mismatch("create_clock", k["port"], None, k["period_ns"]))


def _compare_sdc_delays(commands, cmd, scalar, per_port, clock_port, clock_ports, out):
    """SDC -> request direction; returns the ``(subject, side, clock,
    reference_pin)`` values seen. Compare against the entry's clock or the
    primary (#7399), then its ``reference_pin``, ``null`` without one
    (#11037). Clock ports get no scalar default (#10687). Derived entries have
    no literal value and are reported under ``not_compared`` (#10952)."""
    seen: dict[tuple[str | None, str, str, str | None], float] = {}
    for c in commands:
        if c["cmd"] != cmd:
            continue
        for side in c["sides"]:
            sdc_clock = c["clock"]
            sdc_ref = c.get("reference_pin")
            seen[(c["subject"], side, sdc_clock, sdc_ref)] = c["value"]
            entry = None if c["subject"] is None else (per_port or {}).get(c["subject"])
            if _io_delay_clock.entry_after_port(entry):
                continue
            if entry is not None:
                request = entry_bound(entry, side)
            elif c["subject"] in clock_ports:
                request = None
            else:
                request = scalar
            expected_clock = entry_clock(entry, clock_port)
            expected_ref = entry_reference_pin(entry)
            if not _same(c["value"], request):
                out.append(
                    _mismatch(
                        cmd,
                        c["subject"] or "*",
                        c["value"],
                        request,
                        bound=side,
                        line=c["line"],
                    )
                )
            elif sdc_clock != expected_clock:
                out.append(
                    _mismatch(
                        cmd,
                        c["subject"] or "*",
                        c["value"],
                        request,
                        bound=side,
                        line=c["line"],
                        sdc_clock=sdc_clock,
                        request_clock=expected_clock,
                    )
                )
            elif sdc_ref != expected_ref:
                out.append(
                    _mismatch(
                        cmd,
                        c["subject"] or "*",
                        c["value"],
                        request,
                        bound=side,
                        line=c["line"],
                        sdc_reference_pin=sdc_ref,
                        request_reference_pin=expected_ref,
                    )
                )
    return seen


def _report_omitted_delay_bounds(commands, cmd, per_port, clock_ports, covered, out):
    """Report all-ports bounds missing from the session and any explicit port line."""
    entries = per_port or {}
    secondary = [(port, {}) for port in clock_ports[1:] if port not in entries]
    omitted = [
        (port, side)
        for port, entry in [*secondary, *sorted(entries.items())]
        if not _io_delay_clock.entry_after_port(entry)  # applied, so not omitted
        for side in ("min", "max")
        if (port, side) not in covered and entry_bound(entry, side) is None
    ]
    out.extend(
        _mismatch(cmd, port, c["value"], None, bound=side, line=c["line"])
        for c in commands
        if c["cmd"] == cmd and c["subject"] is None
        for port, side in omitted
        if side in c["sides"]
    )


def _compare_delays(commands, cmd, scalar, per_port, clock_port, out, clock_ports=()):
    seen = _compare_sdc_delays(
        commands, cmd, scalar, per_port, clock_port, clock_ports, out
    )
    covered = {(subject, side) for subject, side, _clock, _ref in seen}
    _report_omitted_delay_bounds(commands, cmd, per_port, clock_ports, covered, out)
    for side in ("min", "max"):
        if scalar is not None and (None, side) not in covered:
            out.append(_mismatch(cmd, "*", None, scalar, bound=side))
    for port, entry in sorted((per_port or {}).items()):
        expected_clock = entry_clock(entry, clock_port)
        expected_ref = entry_reference_pin(entry)
        for side in ("min", "max"):
            want = entry_bound(entry, side)
            if want is None:
                continue
            got = seen.get(
                (port, side, expected_clock, expected_ref),
                seen.get((None, side, expected_clock, expected_ref)),
            )
            if not _same(got, want):
                if got is None and (port, side) in covered:
                    continue  # the explicit port line already reported clock drift
                pins = (
                    {"sdc_reference_pin": None, "request_reference_pin": expected_ref}
                    if got is None and expected_ref is not None
                    else {}
                )
                out.append(_mismatch(cmd, port, got, want, bound=side, **pins))


def _compare_uncertainty(commands, uncertainty, clock_names, out):
    """Per clock (issue #10934): the request derates every clock the session
    creates, so an SDC line is compared with that value for the clock it
    names. A line naming no clock is read as the primary clock's, and a
    clock the request derates that no line covers is drift."""
    value = uncertainty or {}
    seen: set[tuple[str, str]] = set()
    for c in commands:
        if c["cmd"] != "set_clock_uncertainty":
            continue
        for side in c["sides"]:
            clock = c["subject"] or clock_names[0]
            request = value.get(f"{side}_ns") if clock in clock_names else None
            seen.add((clock, side))
            if not _same(c["value"], request):
                out.append(
                    _mismatch(
                        "set_clock_uncertainty",
                        clock,
                        c["value"],
                        request,
                        bound=side,
                        line=c["line"],
                    )
                )
    for clock in clock_names:
        for side in ("setup", "hold"):
            want = value.get(f"{side}_ns")
            if want is not None and (clock, side) not in seen:
                out.append(
                    _mismatch("set_clock_uncertainty", clock, None, want, bound=side)
                )


def sdc_drift_block(
    sdc_path: str,
    *,
    request_dir: str,
    clocks: list[dict[str, Any]],
    clock_port: str,
    input_delay_ns: float | None,
    output_delay_ns: float | None,
    input_delays: IoDelayMap | None,
    output_delays: IoDelayMap | None,
    clock_uncertainty: dict[str, float | None] | None,
    clock_extras: dict[str, Any] | None = None,
    multicycle: list[dict[str, Any]] | None = None,
    reference_objects: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Compare an SDC file against the request, including uncertainty for
    each clock in ``clock_extras``. Derived input delays (issue #10952) and an
    unreadable I/O-delay ``-reference_pin`` (issue #11037) are listed under
    ``not_compared`` and set the status to ``drift``. ``reference_objects``
    maps each reference pin to the kind of object the session resolved."""
    try:
        with open(sdc_path, "rb") as handle:
            raw = handle.read()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PostRouteStaError(
            f"could not read sdc_check file '{os.path.basename(sdc_path)}': {exc}"
        ) from exc
    objects = {
        entry.reference_pin: (reference_objects or {}).get(entry.reference_pin)
        for entry in reference_entries(input_delays, output_delays, clock_port)
    }
    commands, unchecked = parse_sdc(text, objects)
    mismatches: list[dict[str, Any]] = []
    # Declared clock ports, the primary first: the session applies the scalar
    # input delay to none of them (issue #10494), which the input comparison
    # mirrors (issue #10687).
    clock_ports = (clock_port, *(k["port"] for k in clocks if k["port"] != clock_port))
    _compare_clocks(commands, clocks, mismatches)
    _compare_delays(
        commands,
        "set_input_delay",
        input_delay_ns,
        input_delays,
        clock_port,
        mismatches,
        clock_ports,
    )
    _compare_delays(
        commands,
        "set_output_delay",
        output_delay_ns,
        output_delays,
        clock_port,
        mismatches,
    )
    derated = uncertainty_clock_names(clock_port, clock_extras)
    _compare_uncertainty(commands, clock_uncertainty, derated, mismatches)
    mismatches.extend(compare_multicycle(commands, multicycle))
    # An unreadable command may supply a requested constraint. Only a
    # missing SDC value relies on inferring absence from the parsed commands.
    # A requested reference pin is kept: no readable line established it, so
    # dropping it would read as a comparison that never happened (#11037).
    unchecked_commands = {entry["command"] for entry in unchecked}
    mismatches = [
        mismatch
        for mismatch in mismatches
        if mismatch["sdc_value"] is not None
        or mismatch.get("request_reference_pin") is not None
        or mismatch["command"] not in unchecked_commands
    ]
    not_compared = _io_delay_clock.derived_not_compared(input_delays) + [
        {"command": e["command"], "line": e["line"], "reason": e["reason"]}
        for e in unchecked
        if e["reason"] == REFERENCE_PIN_NOT_COMPARED
    ]
    envelope = env_provenance.repo_relative_path(
        sdc_path, repo_root=env_provenance.find_checkout_root(request_dir)
    )
    return {
        "path": {
            **envelope,
            "content_hash": f"sha256:{hashlib.sha256(raw).hexdigest()}",
        },
        "mismatches": mismatches,
        "unchecked": unchecked,
        "unchecked_supported_count": sum(
            entry["command"] in _SUPPORTED for entry in unchecked
        ),
        "status": "drift" if mismatches or not_compared else "match",
        **({"not_compared": not_compared} if not_compared else {}),
    }


def attach_sdc_drift(
    response: dict[str, Any], sdc_path: str | None, **kwargs: Any
) -> None:
    """Add ``response["sdc_drift"]`` when ``sdc_path`` is set (no-op otherwise)."""
    if sdc_path is not None:
        rows = response.get(ECHO_KEY, [])
        response["sdc_drift"] = sdc_drift_block(
            sdc_path,
            reference_objects={
                row["reference_pin"]: row["object"] for row in rows if "object" in row
            },
            **kwargs,
        )

"""Compare a parsed SDC with the ``klt sta`` request (issue #5236).

The comparison half of the ``sdc_check`` drift check: the supported
commands :mod:`._sta_sdc_check` reads (``create_clock``,
``set_input_delay``/``set_output_delay``, ``set_clock_uncertainty``)
against the request's clocks, I/O delays and clock uncertainty. Split out
of that module (per-file size ratchet, issue #2766). Every mismatch is a
record in the response's ``sdc_drift.mismatches``.
"""

from __future__ import annotations

from typing import Any

from ._sta_io_delay_clock import (
    entry_after_port,
    entry_bound,
    entry_clock,
    entry_reference_pin,
)

_TOLERANCE = 1e-9


def _same(sdc: float | None, request: Any) -> bool:
    """Equal within the tolerance. A per-corner ``{corner: value}`` map on
    the request side -- a clock period (issue #5240) or an I/O delay bound
    (issue #11280) -- accepts any of its values, so one committed SDC can
    stand for a multi-corner request."""
    if isinstance(request, dict):
        return any(_same(sdc, value) for value in request.values())
    return sdc is not None and request is not None and abs(sdc - request) <= _TOLERANCE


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
        if not _same(c["value"], period):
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
    reference_pin)`` values seen. Issue #7399: the SDC command's ``-clock``
    must equal the request's reference for that subject (the entry's ``clock``
    for a mapped port, else the primary) -- a clock disagreement is a mismatch,
    never a false ``match``. Issue #11037: its ``-reference_pin`` must likewise
    equal the entry's, ``None`` without one. Issue #10687: as in the session, a
    port of ``clock_ports`` gets the scalar only through an entry; without one
    the request's value is ``None``. Issue #11280: a mapped bound matches any
    corner's value, and reports the map as ``request_value``."""
    seen: dict[tuple[str | None, str, str, str | None], float] = {}
    for c in commands:
        if c["cmd"] != cmd:
            continue
        for side in c["sides"]:
            sdc_clock = c["clock"]
            sdc_ref = c.get("reference_pin")
            seen[(c["subject"], side, sdc_clock, sdc_ref)] = c["value"]
            entry = None if c["subject"] is None else (per_port or {}).get(c["subject"])
            if entry_after_port(entry):
                continue  # The reported not_compared entry covers this port.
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
        if not entry_after_port(entry)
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

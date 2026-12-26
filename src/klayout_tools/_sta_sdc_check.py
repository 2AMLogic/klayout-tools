"""Opt-in SDC drift check for ``klt sta`` (issue #5236).

A flow that keeps its constraints in a committed ``.sdc`` must duplicate them
into the ``klt sta`` request, and nothing noticed the two diverging. With
``request.sdc_check = {"path": "<file>.sdc"}`` this module reads the file with a
small **pure-Python** reader -- no Tcl is executed, nothing reaches OpenSTA, the
SDC is never a constraint source -- and compares the supported commands
(``create_clock``, ``set_input_delay``, ``set_output_delay``,
``set_clock_uncertainty`` and ``set_multicycle_path``) with the request. Other commands
and unsupported forms appear by name in ``unchecked``. The response counts
unchecked lines from supported commands in ``unchecked_supported_count``.
An unchecked command suppresses inferred absences for that command alone.
After this filtering, an empty mismatch list gives ``status`` of ``match``.

Drift is data, not a gate: the response block is informational and the exit
code is unaffected. Split out of ``post_route_sta.py`` (per-file size ratchet,
issue #2766); validation raises the shared ``PostRouteStaError``.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from typing import Any

from . import env_provenance
from ._sta_clock_uncertainty import uncertainty_clock_names
from ._sta_io_delay_clock import IoDelayMap, entry_bound, entry_clock
from ._sta_sdc_multicycle import compare_multicycle, parse_multicycle
from .post_route_sta_errors import PostRouteStaError

_TOLERANCE = 1e-9
# A bracket inside a literal name must index preceding text, e.g. mem[1][0].
_LITERAL_NAME = re.compile(r'(?!\[)(?:[^\s\[\]{}$;"\\]|\[-?[0-9]+\])+')
_TOKEN = re.compile(
    rf"\[\s*(?:get_ports|get_clocks)\s+{_LITERAL_NAME.pattern}\s*\](?=\s|$)|\S+"
)
_SUPPORTED = (
    "create_clock",
    "set_input_delay",
    "set_output_delay",
    "set_clock_uncertainty",
    "set_multicycle_path",
)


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


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """``(first line number, text)`` per command, joining ``\\`` continuations
    and dropping blank lines and comments."""
    out: list[tuple[int, str]] = []
    pending, start = "", 0
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if not pending:
            start = number
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        full = (pending + line).strip()
        pending = ""
        if full and not full.startswith("#"):
            out.append((start, full))
    if pending.strip() and not pending.strip().startswith("#"):
        out.append((start, pending.strip()))
    return out


def _num(token: str) -> float | None:
    try:
        value = float(token)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _names(token: str, getter: str) -> str | None:
    """A single port/clock name from ``[getter X]`` or a bare word."""
    if token.startswith("["):
        words = token[1:-1].split()
        return words[1] if len(words) == 2 and words[0] == getter else None
    return token if _LITERAL_NAME.fullmatch(token) else None


_VALUED = {
    "create_clock": {"-name", "-period"},
    "set_input_delay": {"-clock"},
    "set_output_delay": {"-clock"},
    "set_clock_uncertainty": set(),
}
# Each command reads only its own flag pair (the delays -min/-max, the clock
# uncertainty -setup/-hold). A flag of the other pair is outside the subset: it
# is rejected here, not accepted and then ignored by the command's parser.
_BOOLEAN = {
    "create_clock": frozenset[str](),
    "set_input_delay": frozenset({"-min", "-max"}),
    "set_output_delay": frozenset({"-min", "-max"}),
    "set_clock_uncertainty": frozenset({"-setup", "-hold"}),
}


def _scan_args(
    cmd: str, args: list[str]
) -> tuple[dict[str, str | bool], list[str]] | None:
    """Split ``args`` into option flags and positionals, or ``None`` when an
    option is outside the understood subset."""
    flags: dict[str, str | bool] = {}
    positional: list[str] = []
    valued = _VALUED[cmd]
    boolean = _BOOLEAN[cmd]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in valued:
            if i + 1 >= len(args) or not _LITERAL_NAME.fullmatch(args[i + 1]):
                return None
            flags[arg] = args[i + 1]
            i += 2
        elif arg in boolean:
            flags[arg] = True
            i += 1
        elif arg.startswith("-") and _num(arg) is None:
            return None  # -add_delay, -waveform, -rise, ... : not checked
        else:
            positional.append(arg)
            i += 1
    return flags, positional


def _parse_create_clock(
    flags: dict[str, str | bool], positional: list[str]
) -> dict[str, Any] | None:
    period = _num(str(flags.get("-period", "")))
    if period is None or len(positional) != 1:
        return None
    port = _names(positional[0], "get_ports")
    name = flags.get("-name", port)
    if port is None or not isinstance(name, str):
        return None
    return {"cmd": "create_clock", "subject": name, "value": period}


def _parse_uncertainty(
    flags: dict[str, str | bool], positional: list[str]
) -> dict[str, Any] | None:
    if len(positional) not in (1, 2) or ("-setup" in flags and "-hold" in flags):
        return None
    value = _num(positional[0])
    clock = _names(positional[1], "get_clocks") if len(positional) == 2 else None
    if value is None or (len(positional) == 2 and clock is None):
        return None
    sides = (
        ["setup"]
        if "-setup" in flags
        else ["hold"]
        if "-hold" in flags
        else ["setup", "hold"]
    )
    return {
        "cmd": "set_clock_uncertainty",
        "subject": clock,
        "value": value,
        "sides": sides,
    }


def _parse_delay(
    cmd: str, flags: dict[str, str | bool], positional: list[str]
) -> dict[str, Any] | None:
    if (
        len(positional) != 2
        or not isinstance(flags.get("-clock"), str)
        or ("-min" in flags and "-max" in flags)
    ):
        return None
    value = _num(positional[0])
    target = positional[1]
    all_token = "[all_inputs]" if cmd == "set_input_delay" else "[all_outputs]"
    port = None if target == all_token else _names(target, "get_ports")
    if value is None or (port is None and target != all_token):
        return None
    sides = (
        ["min"] if "-min" in flags else ["max"] if "-max" in flags else ["min", "max"]
    )
    return {
        "cmd": cmd,
        "subject": port,  # None == every port of that direction
        "clock": flags["-clock"],
        "value": value,
        "sides": sides,
    }


def _parse_command(words: list[str]) -> dict[str, Any] | None:
    """One supported command as a record, or ``None`` if its form is not
    understood (the caller then lists it as unchecked)."""
    cmd = words[0]
    scanned = _scan_args(cmd, words[1:])
    if scanned is None:
        return None
    flags, positional = scanned
    if cmd == "create_clock":
        return _parse_create_clock(flags, positional)
    if cmd == "set_clock_uncertainty":
        return _parse_uncertainty(flags, positional)
    return _parse_delay(cmd, flags, positional)


def parse_sdc(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(supported commands, unchecked entries)`` for the SDC text."""
    commands: list[dict[str, Any]] = []
    unchecked: list[dict[str, Any]] = []
    for line_no, line in _logical_lines(text):
        words = _TOKEN.findall(line)
        parsed = None
        reason = "command not in the checked subset"
        if words[0] in _SUPPORTED:
            reason = "unsupported option or argument form"
            if ";" not in line and "{" not in line and "$" not in line:
                if words[0] == "set_multicycle_path":
                    parsed = parse_multicycle(line)
                else:
                    parsed = _parse_command(words)
        if parsed is None:
            unchecked.append({"command": words[0], "line": line_no, "reason": reason})
        else:
            parsed["line"] = line_no
            commands.append(parsed)
    return commands, unchecked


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
    """SDC -> request direction; returns the ``(subject, side, clock)``
    values seen. Issue #7399: the SDC command's ``-clock`` must equal the
    request's reference for that subject (the entry's ``clock`` for a
    mapped port, else the primary) -- a clock disagreement is a mismatch,
    never a false ``match``. Issue #10687: as in the session, a port of
    ``clock_ports`` gets the scalar only through an entry; without one the
    request's value is ``None``."""
    seen: dict[tuple[str | None, str, str], float] = {}
    for c in commands:
        if c["cmd"] != cmd:
            continue
        for side in c["sides"]:
            sdc_clock = c["clock"]
            seen[(c["subject"], side, sdc_clock)] = c["value"]
            entry = None if c["subject"] is None else (per_port or {}).get(c["subject"])
            if entry is not None:
                request = entry_bound(entry, side)
            elif c["subject"] in clock_ports:
                request = None
            else:
                request = scalar
            expected_clock = entry_clock(entry, clock_port)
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
    return seen


def _left_out(commands, cmd, per_port, clock_ports, covered, out):
    """A bound an all-ports SDC line delays while the session sets none:
    every bound of a secondary clock port without an entry (issue #10687;
    ``clock_ports`` names the primary first), or a bound the port's entry
    omits (issue #10863). Each is reported per line that sets the bound,
    unless the SDC names the port for that bound too."""
    entries = per_port or {}
    ports = [p for p in clock_ports[1:] if p not in entries]
    left_out = [
        (port, side)
        for port in [*ports, *sorted(entries)]
        for side in ("min", "max")
        if port not in entries or entry_bound(entries[port], side) is None
    ]
    out.extend(
        _mismatch(cmd, port, c["value"], None, bound=side, line=c["line"])
        for c in commands
        if c["cmd"] == cmd and c["subject"] is None
        for port, side in left_out
        if side in c["sides"] and (port, side) not in covered
    )


def _compare_delays(commands, cmd, scalar, per_port, clock_port, out, clock_ports=()):
    seen = _compare_sdc_delays(
        commands, cmd, scalar, per_port, clock_port, clock_ports, out
    )
    covered = {(subject, side) for subject, side, _clock in seen}
    _left_out(commands, cmd, per_port, clock_ports, covered, out)
    for side in ("min", "max"):
        if scalar is not None and (None, side, clock_port) not in seen:
            if (None, side) not in covered:
                out.append(_mismatch(cmd, "*", None, scalar, bound=side))
    for port, entry in sorted((per_port or {}).items()):
        expected_clock = entry_clock(entry, clock_port)
        for side in ("min", "max"):
            want = entry_bound(entry, side)
            if want is None:
                continue
            got = seen.get(
                (port, side, expected_clock), seen.get((None, side, expected_clock))
            )
            if not _same(got, want):
                if got is None and (port, side) in covered:
                    continue  # the explicit port line already reported clock drift
                out.append(_mismatch(cmd, port, got, want, bound=side))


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
) -> dict[str, Any]:
    """The response's ``sdc_drift`` block: file identity + hash, each
    mismatch, every unchecked command, ``unchecked_supported_count`` (how
    many of those are a supported command the reader could not read) and
    ``status`` (``match``/``drift``). ``clock_extras`` names the secondary,
    virtual and generated clocks the request derates like the primary."""
    try:
        with open(sdc_path, "rb") as handle:
            raw = handle.read()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PostRouteStaError(
            f"could not read sdc_check file '{os.path.basename(sdc_path)}': {exc}"
        ) from exc
    commands, unchecked = parse_sdc(text)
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
    unchecked_commands = {entry["command"] for entry in unchecked}
    mismatches = [
        mismatch
        for mismatch in mismatches
        if mismatch["sdc_value"] is not None
        or mismatch["command"] not in unchecked_commands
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
        "status": "drift" if mismatches else "match",
    }


def attach_sdc_drift(
    response: dict[str, Any], sdc_path: str | None, **kwargs: Any
) -> None:
    """Add ``response["sdc_drift"]`` when ``sdc_path`` is set (no-op otherwise)."""
    if sdc_path is not None:
        response["sdc_drift"] = sdc_drift_block(sdc_path, **kwargs)

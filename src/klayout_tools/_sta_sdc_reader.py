"""The pure-Python SDC reader behind ``klt sta``'s ``sdc_check`` (issue #5236).

A flow that keeps its constraints in a committed ``.sdc`` duplicates them
into the ``klt sta`` request; :func:`parse_sdc` reads that file's text into
the commands :mod:`klayout_tools._sta_sdc_check` compares with the request.
No Tcl is executed, nothing reaches OpenSTA and the SDC is never a
constraint source. Split out of that module (per-file size ratchet) when
issue #11037 taught the reader ``-reference_pin``.

The understood subset is ``create_clock`` (``-name``, ``-period``,
``[get_ports X]``), ``set_input_delay`` / ``set_output_delay`` (``-clock``
as a bare name, ``-min``/``-max``, ``-reference_pin`` as a bare name,
``[get_pins instance/PIN]`` or ``[get_ports port]``, and ``[all_inputs]`` /
``[all_outputs]``, ``[get_ports X]`` or a bare port as the target) and
``set_clock_uncertainty`` (``-setup``/``-hold``, optional ``[get_clocks X]``).
Anything else -- other commands, or a checked command in a form outside this
subset -- is returned under ``unchecked`` with the reason it was left out.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

from ._sta_sdc_multicycle import parse_multicycle

# A bracket inside a literal name must index preceding text, e.g. mem[1][0].
_LITERAL_NAME = re.compile(r"(?!\[)(?:[^\s\[\]{}$;\"\\]|\[-?[0-9]+\])+")
# One ``[get_ports X]`` / ``[get_clocks X]`` / ``[get_pins X]`` getter is a
# single token, so a name with spaces inside it never splits.
_TOKEN = re.compile(
    rf"\[\s*(?:get_ports|get_clocks|get_pins)\s+{_LITERAL_NAME.pattern}\s*\]"
    r"(?=\s|$)|\S+"
)
#: The value ``-reference_pin`` may carry besides a bare name (issue #11037).
_GETTER = re.compile(rf"\[\s*(?:get_ports|get_pins)\s+{_LITERAL_NAME.pattern}\s*\]")
_SUPPORTED = (
    "create_clock",
    "set_input_delay",
    "set_output_delay",
    "set_clock_uncertainty",
    "set_multicycle_path",
)
_IO_DELAYS = ("set_input_delay", "set_output_delay")
#: The ``reason`` of an unchecked I/O-delay line carrying ``-reference_pin``
#: in a form the reader cannot read (a variable, several pins, braces): the
#: comparison names it under ``not_compared`` rather than letting a request
#: entry's reference pin go unchecked behind a ``match``.
REFERENCE_PIN_NOT_COMPARED = "-reference_pin form not understood (not compared)"

_VALUED = {
    "create_clock": {"-name", "-period"},
    "set_input_delay": {"-clock", "-reference_pin"},
    "set_output_delay": {"-clock", "-reference_pin"},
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
            value = args[i + 1] if i + 1 < len(args) else ""
            # Only `-reference_pin` takes a getter as its value (issue #11037).
            if not _LITERAL_NAME.fullmatch(value) and not (
                arg == "-reference_pin" and _GETTER.fullmatch(value)
            ):
                return None
            flags[arg] = value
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


def _pin_name(token: str, objects: Mapping[str, str | None]) -> str | None:
    """``X`` of a bare ``X``, ``[get_pins X]`` or ``[get_ports X]``; ``None``
    when the getter does not establish the object ``X`` names.

    *objects* holds the request's reference pins and the kind each resolved
    to in the engine (``port`` | ``pin``, ``None`` if unknown): a getter of
    the other kind resolves to nothing in OpenSTA, so it must not compare
    equal. A spelling says little by itself, since a port name may contain
    ``/``; only a name without one is known to be a port. Any other name is
    returned as is, and differs from every request pin."""
    if not token.startswith("["):
        return token
    getter, name = token[1:-1].split()
    wanted = "pin" if getter == "get_pins" else "port"
    kind = objects.get(name) or (None if "/" in name else "port")
    if kind is None:
        return None if name in objects else name
    return name if kind == wanted else None


def _parse_delay(
    cmd: str,
    flags: dict[str, str | bool],
    positional: list[str],
    objects: Mapping[str, str | None],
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
    delay: dict[str, Any] = {
        "cmd": cmd,
        "subject": port,  # None == every port of that direction
        "clock": flags["-clock"],
        "value": value,
        "sides": sides,
    }
    if "-reference_pin" in flags:
        pin = _pin_name(str(flags["-reference_pin"]), objects)
        if pin is None:
            return None
        delay["reference_pin"] = pin
    return delay


def _parse_command(
    words: list[str], objects: Mapping[str, str | None]
) -> dict[str, Any] | None:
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
    return _parse_delay(cmd, flags, positional, objects)


def parse_sdc(
    text: str, objects: Mapping[str, str | None] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(supported commands, unchecked entries)`` for the SDC text.
    *objects* is :func:`_pin_name`'s."""
    commands: list[dict[str, Any]] = []
    unchecked: list[dict[str, Any]] = []
    for line_no, line in _logical_lines(text):
        words = _TOKEN.findall(line)
        reason = "command not in the checked subset"
        parsed = None
        if words[0] in _SUPPORTED:
            reason = "unsupported option or argument form"
            if ";" not in line and "{" not in line and "$" not in line:
                if words[0] == "set_multicycle_path":
                    parsed = parse_multicycle(line)
                else:
                    parsed = _parse_command(words, objects or {})
        if parsed is None:
            if words[0] in _IO_DELAYS and "-reference_pin" in words:
                reason = REFERENCE_PIN_NOT_COMPARED
            unchecked.append({"command": words[0], "line": line_no, "reason": reason})
        else:
            parsed["line"] = line_no
            commands.append(parsed)
    return commands, unchecked

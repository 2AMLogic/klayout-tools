"""Independent voltage-source cards used as static switching evidence.

Two readers of one folded ``V`` card, shared by ``klt pex
--digital-switch-source`` and the ``klt signoff`` grader that re-reads the
cards a report quotes:

- :func:`is_switching_source_card` -- the card's *form*: a ``PULSE`` or
  ``PWL`` function after both nodes.
- :func:`static_waveform_reason` -- the card's *values* (issue #10301): why a
  card of that form still holds one value for the whole run. Only a provably
  static card gets a reason. A level or time written as an expression or a
  parameter name is never evaluated, so the card passes on that field.
"""

from __future__ import annotations

import math
import re

from . import _spice_number
from ._spice_tokens import split_spice_tokens

TIME_VARYING_SOURCE_FUNCTIONS = ("PULSE", "PWL")
# ngspice end-of-line comments terminate the physical line, even on a '+'
# continuation. Scope and waveform checks both consume the resulting code.
_COMMENT = re.compile(r";|(?<!\S)\$|//")
_FUNCTION = re.compile(r"(?:PULSE|PWL)\(\s*\S.*\)$", re.IGNORECASE)
_FUNCTION_SPACE = re.compile(r"\b(PULSE|PWL)\s+\(", re.IGNORECASE)
_PWL_DELAY = re.compile(r"td=(.+)", re.IGNORECASE)
#: Two spellings of one number (``200n`` / ``0.2u``, ``3300m`` / ``3.3``)
#: can differ in the last bit of their float product.
_SPELLING_TOLERANCE = 1e-9


def source_line(line: str) -> str:
    return _COMMENT.split(line, maxsplit=1)[0].strip()


def voltage_source_name(name: str) -> str:
    """Case-insensitive SPICE instance name, accepting an omitted leading V."""
    lower = name.lower()
    return lower if lower.startswith("v") else "v" + lower


def is_switching_source_card(card: str, name: str) -> bool:
    """Check a single folded V card and its transient function after both nodes."""
    if len(card.splitlines()) != 1 or source_line(card) != card:
        return False
    fields = split_spice_tokens(_FUNCTION_SPACE.sub(r"\1(", card))
    return (
        len(fields) >= 4
        and fields[0].lower() == voltage_source_name(name)
        and any(_FUNCTION.fullmatch(token) for token in fields[3:])
    )


def _function(card: str) -> tuple[str, list[str], list[str]]:
    """``(PULSE|PWL, its arguments, the card's later tokens)`` of a folded
    ``V`` card :func:`is_switching_source_card` accepted, which therefore
    carries such a token after both nodes."""
    fields = split_spice_tokens(_FUNCTION_SPACE.sub(r"\1(", card))
    index = next(i for i in range(3, len(fields)) if _FUNCTION.fullmatch(fields[i]))
    name, _, inner = fields[index][:-1].partition("(")
    args: list[str] = []
    for arg in split_spice_tokens(inner):
        # A comma separates values, except inside an expression.
        whole = any(mark in arg for mark in "{('\"")
        args.extend([arg] if whole else filter(None, arg.split(",")))
    return name.upper(), args, fields[index + 1 :]


def _same(first: str, second: str) -> bool:
    """Provably one value: equal numbers, or one expression written twice."""
    one, other = _spice_number.parse(first), _spice_number.parse(second)
    if one is None or other is None:
        return first.lower() == second.lower()
    return math.isclose(one, other, rel_tol=_SPELLING_TOLERANCE, abs_tol=0.0)


def _past_stop(start: str, shift: str | None, tran_stop_s: float | None) -> bool:
    """Whether a first edge that begins at ``start`` (plus ``shift``) is
    provably at or past the stop time; ``False`` for anything unreadable."""
    begins, shifted = _spice_number.parse(start), _spice_number.parse(shift or "0")
    if tran_stop_s is None or begins is None or shifted is None:
        return False
    return begins + shifted >= tran_stop_s * (1.0 - _SPELLING_TOLERANCE)


def _pulse_reason(args: list[str], tran_stop_s: float | None) -> str | None:
    """``PULSE(v1 v2 td ...)``: two levels, the first edge at ``td``."""
    if len(args) < 2:
        return "PULSE names one level"
    if _same(args[0], args[1]):
        return f"PULSE levels are both {args[0]}"
    if len(args) > 2 and _past_stop(args[2], None, tran_stop_s):
        return (
            f"PULSE delay {args[2]} is at or past the transient stop time "
            f"({tran_stop_s:g} s)"
        )
    return None


def _pwl_reason(
    args: list[str], rest: list[str], tran_stop_s: float | None
) -> str | None:
    """``PWL(t1 v1 t2 v2 ...) [td=...]``: the value holds ``v1`` until the
    point before the first one that may differ from it."""
    points = list(zip(args[0::2], args[1::2], strict=False))
    if len(points) < 2:
        return f"PWL names {'one' if points else 'no'} point"
    first = points[0][1]
    changed = next(
        (i for i, (_, value) in enumerate(points) if not _same(value, first)), None
    )
    if changed is None:
        return f"every PWL value is {first}"
    start = points[changed - 1][0]
    delay = next((m[1] for token in rest if (m := _PWL_DELAY.fullmatch(token))), None)
    if _past_stop(start, delay, tran_stop_s):
        shift = f" + td={delay}" if delay else ""
        return (
            f"PWL holds {first} until {start}{shift}, at or past the transient "
            f"stop time ({tran_stop_s:g} s)"
        )
    return None


def static_waveform_reason(
    card: str, name: str, tran_stop_s: float | None = None
) -> str | None:
    """Why a switching card provably holds one value for the whole run, or
    ``None`` (issue #10301).

    A reason is given for a ``PULSE`` whose two levels are equal, a ``PWL``
    whose values are all equal, either one that names a single level, and --
    when ``tran_stop_s`` is known -- one whose first edge begins at or past
    it. ``tran_stop_s`` is ``None`` when the run states no transient stop
    time; the levels are still compared.

    The rule for what cannot be evaluated: a level or time that is not a
    plain SPICE number (``{vdd}``, ``'2*t'``, ``tdelay``) is not compared,
    so nothing is refused on it -- except two identically written levels,
    which are one value whatever it evaluates to. ``None`` also for a card
    :func:`is_switching_source_card` rejects, whose refusal is that one's.
    """
    if not is_switching_source_card(card, name):
        return None
    kind, args, rest = _function(card)
    if kind == "PULSE":
        return _pulse_reason(args, tran_stop_s)
    return _pwl_reason(args, rest, tran_stop_s)

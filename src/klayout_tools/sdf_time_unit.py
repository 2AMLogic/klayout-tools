"""Rewrite a producer's SDF into an explicitly requested time unit (issue #8332).

OpenSTA's ``write_sdf`` has no time-unit option: the file's ``TIMESCALE`` is
the Liberty ``time_unit``, whatever ``set_cmd_units -time`` says (measured on
OpenROAD ``26Q3-1510-g6cb3f2b704``: ns, ps and us command units gave
byte-identical ``(TIMESCALE 1ps)`` files on ASAP7). On a ps-Liberty PDK whose
Verilog models are `` `timescale 1ns `` (public ASAP7), ``klt
functional-verification`` therefore refuses the producer's own export
(#7983). ``klt sta``'s ``sdf_time_unit`` and ``klt place-and-route``'s
``post_route_sdf_time_unit`` opt in to this rewrite instead.

The rewrite is exact: every time value is a decimal string whose decimal
point moves by the power of ten between the file's own ``TIMESCALE`` and the
requested unit (:class:`decimal.Decimal`, never ``float``), so ``4.418`` ps
becomes ``0.004418`` ns, digit for digit. Only the ``TIMESCALE`` header and
the numbers inside delay and timing-check value lists change. Names, quoted
strings, ``COND`` expressions, bus indices and the other header clauses
(``VOLTAGE``, ``PROCESS``, ``TEMPERATURE``, ``DATE``, ...) keep their bytes.

The walk is structural and fails closed: a clause this module does not know
to be time-free or how to scale (``PATHPULSE``, ``TIMINGENV``, ``LABEL``, an
unknown timing check, a value list it cannot read) raises
:class:`SdfTimeUnitError` naming it, before any file is delivered, rather than
passing a time-bearing number through unscaled.
"""

from __future__ import annotations

import decimal
import os
import re
import tempfile
from decimal import Decimal
from typing import Any

from . import sdf_date
from ._provenance import sha256_file
from .sdf_syntax import (
    TIMESCALE_RE,
    child_clauses,
    clause_end,
    file_clauses,
    interconnect_delays,
    mask_syntax,
    parse_time_unit,
)

#: The units a producer request may name. A multiplier other than 1 is not
#: offered: no consumer here needs it and every HDL model in reach uses 1.
SUPPORTED_UNITS = ("1ps", "1ns", "1us")


class SdfTimeUnitError(ValueError):
    """The SDF cannot be rewritten exactly; the message names the construct."""


#: Header clauses that carry no time value. ``TIMESCALE`` is handled apart.
_HEADER_KEYWORDS = frozenset(
    {
        "SDFVERSION",
        "DESIGN",
        "DATE",
        "VENDOR",
        "PROGRAM",
        "VERSION",
        "DIVIDER",
        "VOLTAGE",
        "PROCESS",
        "TEMPERATURE",
    }
)
#: Delay entries inside ``ABSOLUTE``/``INCREMENT``: ports, then value lists.
_DELAY_ENTRIES = frozenset({"IOPATH", "INTERCONNECT", "PORT", "DEVICE"})
#: Timing checks: port specs (optionally ``COND``-wrapped), then limits.
_TIMING_CHECKS = frozenset(
    {
        "SETUP",
        "HOLD",
        "SETUPHOLD",
        "RECOVERY",
        "REMOVAL",
        "RECREM",
        "SKEW",
        "WIDTH",
        "PERIOD",
        "NOCHANGE",
    }
)
#: First token of a port specification such as ``(posedge CLK)``.
_EDGES = frozenset({"POSEDGE", "NEGEDGE", "01", "10", "0Z", "Z1", "1Z", "Z0"})
#: Condition clauses inside a timing check: an expression, no time value.
_CHECK_CONDITIONS = frozenset({"COND", "SCOND", "CCOND"})

_KEYWORD = re.compile(r"\(\s*([A-Za-z0-9_]+)")
_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
#: An ``rvalue`` or ``rtriple`` body: ``()``, ``(4.4)``, ``(1:2:3)``, ``(::)``.
_VALUE_BODY = re.compile(
    rf"\s*({_NUMBER})?\s*(?::\s*({_NUMBER})?\s*:\s*({_NUMBER})?\s*)?"
)
_NUMBER_RE = re.compile(_NUMBER)
#: A value whose decimal exponent exceeds this is refused, not expanded.
_MAX_EXPONENT = 30


def validate_unit(
    value: object, export: str, enabled: bool, error_cls: type[Exception]
) -> str | None:
    """``<export>_time_unit``: ``None`` when omitted, else one of
    :data:`SUPPORTED_UNITS`. Raises ``error_cls`` for any other value, or for
    a unit requested while the ``export`` flag it applies to is off."""
    field = f"{export}_time_unit"
    if value is None:
        return None
    if not isinstance(value, str) or value not in SUPPORTED_UNITS:
        raise error_cls(
            f"{field} must be one of {', '.join(SUPPORTED_UNITS)} "
            f"(got {value!r}); omit it to keep the SDF in the Liberty time unit"
        )
    if not enabled:
        raise error_cls(
            f"{field} requires {export}: true -- it sets the time unit of the "
            "exported SDF, and none is exported"
        )
    return value


def deliver(
    path: str, unit: str, export: str, error_cls: type[Exception]
) -> dict[str, str]:
    """Convert the written SDF at ``path`` to ``unit`` in place and return
    the report fields ``{"time_unit", "converted_from"}``. A failure raises
    ``error_cls`` naming ``export`` and leaves no file at ``path``."""
    try:
        original = convert_sdf_file(path, unit)
    except SdfTimeUnitError as exc:
        raise error_cls(f"{export}_time_unit: {exc}") from exc
    return {"time_unit": unit, "converted_from": original}


def deliver_prefixed(
    path: str | None,
    unit: str | None,
    error_cls: type[Exception],
    export: str = "request.post_route_sdf",
) -> dict[str, str]:
    """:func:`deliver` as ``sdf_``-prefixed fields plus ``sdf_content_hash``
    of the delivered bytes, for a report that names the file ``sdf_path``;
    ``{}`` (the report unchanged) when no unit was requested."""
    if path is None or unit is None:
        return {}
    fields = deliver(path, unit, export, error_cls)
    fields["content_hash"] = f"sha256:{sha256_file(path)}"
    return {f"sdf_{key}": value for key, value in fields.items()}


def deliver_for_spef_sta(
    path: str | None, unit: str | None, error_cls: type[Exception]
) -> dict[str, Any]:
    """Every ``spef_sta`` field that describes the SDF ``sdf_path`` names:
    :func:`deliver_prefixed`'s, plus ``sdf_interconnect_delays`` (issue
    #11383) over the delivered file; neither when there is nothing to say.
    The file is first given the fixed header ``DATE`` of :mod:`.sdf_date`
    (issue #12499), whether or not a unit was requested.

    ``klt place-and-route``'s SPEF models every net as one lumped capacitance
    reached through zero ohms from each load pin, so the parasitics reach
    timing through the ``IOPATH`` delays and ``write_sdf`` can emit an
    ``INTERCONNECT`` population whose every ``min:typ:max`` triplet is zero.
    A downstream ``entries: "interconnect"`` simulation of such a file
    annotates no delay at all; the count shows that before it is launched.
    """
    if path is not None:
        sdf_date.deliver(path, "request.post_route_sdf", error_cls)
    fields: dict[str, Any] = dict(deliver_prefixed(path, unit, error_cls))
    counts = None if path is None else interconnect_delays([path])
    if counts is not None:
        fields["sdf_interconnect_delays"] = counts
    return fields


def _power_of_ten(source_fs: int, target_fs: int) -> int | None:
    """``k`` with ``source_fs == target_fs * 10**k``, or ``None``."""
    big, small = max(source_fs, target_fs), min(source_fs, target_fs)
    ratio, remainder = divmod(big, small)
    digits = str(ratio)
    if remainder or digits.rstrip("0") != "1":
        return None
    k = len(digits) - 1
    return k if source_fs >= target_fs else -k


class _Rewriter:
    """One structural pass over a masked SDF, collecting text edits."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.syntax = mask_syntax(text)
        self.exponent = 0
        self.edits: list[tuple[int, int, str]] = []

    def keyword(self, start: int) -> str:
        match = _KEYWORD.match(self.syntax, start)
        return match[1].upper() if match else ""

    def unsupported(self, start: int, end: int, why: str) -> SdfTimeUnitError:
        line = self.text.count("\n", 0, start) + 1
        snippet = " ".join(self.text[start:end].split())
        if len(snippet) > 80:
            snippet = snippet[:77] + "..."
        return SdfTimeUnitError(
            f"cannot convert the SDF's time unit: {why} (line {line}: "
            f"{snippet}); no SDF was delivered"
        )

    def body_start(self, start: int) -> int:
        """Just past the clause's own keyword (or its ``(`` when it has none)."""
        match = _KEYWORD.match(self.syntax, start)
        return match.end() if match else start + 1

    def clauses(self, start: int) -> list[tuple[int, int]]:
        """Direct child clauses of the clause opening at ``start``."""
        return list(child_clauses(self.syntax, self.body_start(start)))

    def value(self, start: int, end: int) -> bool:
        """Scale the ``rvalue``/``rtriple`` at ``[start:end]``; ``False``
        when the clause is not one."""
        match = _VALUE_BODY.fullmatch(self.syntax, start + 1, end - 1)
        if match is None:
            return False
        for group in (1, 2, 3):
            if match[group] is not None:
                self.scale(*match.span(group))
        return True

    def values(self, start: int, end: int) -> bool:
        """A ``delval``: one value list, or a parenthesized group of them
        (``((1:2:3) (0.5:0.6:0.7))``)."""
        if self.value(start, end):
            return True
        children = list(child_clauses(self.syntax, start + 1))
        if not children:
            return False
        bounds = [start + 1, *(edge for child in children for edge in child), end - 1]
        gaps = (
            self.syntax[lo:hi] for lo, hi in zip(bounds[::2], bounds[1::2], strict=True)
        )
        if any(gap.strip() for gap in gaps):
            return False
        return all(self.value(*child) for child in children)

    def scale(self, start: int, end: int) -> None:
        written = self.text[start:end]
        value = Decimal(written)
        exponent = value.as_tuple().exponent
        assert isinstance(exponent, int)  # the grammar admits no NaN/Infinity
        if abs(exponent) > _MAX_EXPONENT:
            raise self.unsupported(start, end, f"value {written!r} is out of range")
        with decimal.localcontext() as context:
            # Wide enough that moving the decimal point never rounds.
            context.prec = len(written) + abs(self.exponent) + _MAX_EXPONENT
            formatted = format(value.scaleb(self.exponent), "f")
        self.edits.append((start, end, formatted))

    def entry(self, start: int, end: int, *, check: bool) -> None:
        """A delay entry or timing check: port specs, then value lists."""
        children = self.clauses(start)
        for child_start, child_end in children:
            if self.values(child_start, child_end):
                continue
            keyword = self.keyword(child_start)
            if keyword in _EDGES or (check and keyword in _CHECK_CONDITIONS):
                continue  # a port or a condition: names, never times
            if keyword == "RETAIN":
                for value in self.clauses(child_start):
                    if not self.values(*value):
                        raise self.unsupported(*value, "unreadable RETAIN value")
                continue
            raise self.unsupported(
                child_start, child_end, "unrecognized clause in a delay entry"
            )
        # Every time value is parenthesized; a bare number between the
        # clauses is not a port name (none starts with a digit).
        cursor = self.body_start(start)
        for lo, hi in [*children, (end - 1, end)]:
            for token in self.syntax[cursor:lo].split():
                if _NUMBER_RE.fullmatch(token):
                    raise self.unsupported(
                        start, end, f"bare number {token!r} outside a value list"
                    )
            cursor = hi

    def delay_group(self, start: int, end: int) -> None:
        """``ABSOLUTE``/``INCREMENT``: delay entries, plain or ``COND``-wrapped."""
        for child_start, child_end in self.clauses(start):
            keyword = self.keyword(child_start)
            if keyword in _DELAY_ENTRIES:
                self.entry(child_start, child_end, check=False)
                continue
            if keyword in ("COND", "CONDELSE"):
                # ``(COND ["name"] expression (IOPATH ...))``: the condition
                # may itself be parenthesized; the path is the last clause.
                inner = self.clauses(child_start)
                if (
                    inner
                    and self.keyword(inner[-1][0]) == "IOPATH"
                    and (keyword == "COND" or len(inner) == 1)
                ):
                    self.entry(*inner[-1], check=False)
                    continue
            raise self.unsupported(
                child_start, child_end, f"unsupported delay entry {keyword or '()'}"
            )

    def cell(self, start: int, end: int) -> None:
        for child_start, child_end in self.clauses(start):
            keyword = self.keyword(child_start)
            if keyword in ("CELLTYPE", "INSTANCE"):
                continue
            if keyword == "DELAY":
                for group_start, group_end in self.clauses(child_start):
                    group = self.keyword(group_start)
                    if group not in ("ABSOLUTE", "INCREMENT"):
                        raise self.unsupported(
                            group_start, group_end, f"unsupported DELAY {group or '()'}"
                        )
                    self.delay_group(group_start, group_end)
            elif keyword == "TIMINGCHECK":
                for check_start, check_end in self.clauses(child_start):
                    check = self.keyword(check_start)
                    if check not in _TIMING_CHECKS:
                        raise self.unsupported(
                            check_start,
                            check_end,
                            f"unsupported timing check {check or '()'}",
                        )
                    self.entry(check_start, check_end, check=True)
            else:
                raise self.unsupported(
                    child_start, child_end, f"unsupported CELL clause {keyword or '()'}"
                )

    def top_level(
        self,
    ) -> tuple[tuple[int, int, str, int] | None, list[tuple[int, int]]]:
        """The ``TIMESCALE`` clause ``(start, end, unit, femtoseconds)`` and
        the ``CELL`` spans; any other clause must be a time-free header."""
        timescale: tuple[int, int, str, int] | None = None
        cells: list[tuple[int, int]] = []
        for start, end in file_clauses(self.syntax):
            keyword = self.keyword(start)
            if keyword == "CELL":
                cells.append((start, end))
            elif keyword == "TIMESCALE" and not cells and timescale is None:
                match = TIMESCALE_RE.fullmatch(self.syntax, start, end)
                parsed = parse_time_unit(match[1]) if match else None
                if parsed is None:
                    raise self.unsupported(start, end, "unreadable TIMESCALE")
                timescale = (start, end, *parsed)
            elif keyword not in _HEADER_KEYWORDS or cells:
                raise self.unsupported(
                    start, end, f"unsupported top-level clause {keyword or '()'}"
                )
        return timescale, cells

    def apply(self) -> str:
        pieces, cursor = [], 0
        for start, end, replacement in sorted(self.edits):
            pieces += [self.text[cursor:start], replacement]
            cursor = end
        pieces.append(self.text[cursor:])
        return "".join(pieces)


def convert_sdf_text(text: str, unit: str) -> tuple[str, str]:
    """``(converted text, the file's original unit)`` for ``text`` rewritten
    into ``unit`` (one of :data:`SUPPORTED_UNITS`). Raises
    :class:`SdfTimeUnitError` on anything the rewrite cannot place."""
    target = parse_time_unit(unit)
    assert target is not None and unit in SUPPORTED_UNITS, unit
    rewriter = _Rewriter(text)
    syntax = rewriter.syntax
    opening = re.match(r"\s*\(\s*DELAYFILE\b", syntax, re.IGNORECASE)
    if opening is None:
        raise SdfTimeUnitError(
            "cannot convert the SDF's time unit: the file does not start "
            "with (DELAYFILE; no SDF was delivered"
        )
    file_end = clause_end(syntax, syntax.index("("))
    if file_end is None or syntax[file_end:].strip():
        raise SdfTimeUnitError(
            "cannot convert the SDF's time unit: unbalanced parentheses; "
            "no SDF was delivered"
        )
    timescale, cells = rewriter.top_level()
    if timescale is None:
        raise SdfTimeUnitError(
            "cannot convert the SDF's time unit: the file has no TIMESCALE "
            "header to convert from; no SDF was delivered"
        )
    exponent = _power_of_ten(timescale[3], target[1])
    if exponent is None:
        raise rewriter.unsupported(
            timescale[0],
            timescale[1],
            f"{timescale[2]} is not a power of ten of {unit}",
        )
    rewriter.exponent = exponent
    rewriter.edits.append((timescale[0], timescale[1], f"(TIMESCALE {unit})"))
    for cell in cells:
        rewriter.cell(*cell)
    return rewriter.apply(), timescale[2]


def convert_sdf_file(path: str, unit: str) -> str:
    """Rewrite the SDF at ``path`` into ``unit`` in place (atomically) and
    return its original unit. On any failure the file is removed, so an
    unconverted export is never left where the converted one was promised."""
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            text = handle.read()
        converted, original = convert_sdf_text(text, unit)
        directory = os.path.dirname(path) or "."
        fd, scratch = tempfile.mkstemp(dir=directory, suffix=".sdf.tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(converted)
            os.replace(scratch, path)
        except BaseException:
            if os.path.exists(scratch):
                os.remove(scratch)
            raise
    except (SdfTimeUnitError, OSError, UnicodeDecodeError) as exc:
        try:
            os.remove(path)
        except OSError:
            pass
        if isinstance(exc, SdfTimeUnitError):
            raise
        raise SdfTimeUnitError(f"cannot convert the SDF's time unit: {exc}") from exc
    return original

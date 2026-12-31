"""Streaming VCD reader for ``klt sta``'s activity file (issue #12032)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from ._sta_activity_common import (
    ActivityFileError,
    FileActivity,
    canonical_name,
    flat_signals,
    scope_missing,
    timescale_ns,
)

#: ``$var`` types that do not carry logic signal activity.
_IGNORED_VARS = frozenset({"real", "realtime", "event", "string", "parameter"})

#: ``data[7:0]`` / ``data[3]``: base name, msb, optional lsb.
_RANGE_RE = re.compile(r"^(.*?)\[(-?\d+)(?::(-?\d+))?\]$")


class _Bit:
    """The running statistics of one tracked signal bit."""

    __slots__ = ("high", "known", "last", "since", "toggles", "value")

    def __init__(self) -> None:
        self.value: str | None = None  # "0", "1", or None for x/z
        self.last: str | None = None  # last known value
        self.known = False
        self.since = 0
        self.high = 0
        self.toggles = 0

    def change(self, value: str | None, time: int) -> bool:
        """Apply one value change; ``True`` for a rising (0 -> 1) toggle."""
        if self.value == "1":
            self.high += time - self.since
        self.value = value
        self.since = time
        if value is None:
            return False
        self.known = True
        toggled = self.last is not None and value != self.last
        self.last = value
        if toggled:
            self.toggles += 1
        return toggled and value == "1"

    def interrupt(self, time: int) -> None:
        """``$dumpoff``: close the high interval and forget the value."""
        self.change(None, time)
        self.last = None


class _VcdState:
    """The value-change section's clock, windows and per-identifier bits."""

    def __init__(
        self, bits: dict[str, list[_Bit]], clock: tuple[str, int] | None
    ) -> None:
        self.bits = bits
        self.clock = bits[clock[0]][clock[1]] if clock else None
        self.time = 0
        self.start: int | None = None
        self.off_since: int | None = None
        self.off_total = 0
        self.open_dump: str | None = None
        self.last_rise: int | None = None
        self.intervals: dict[int, int] = {}

    def advance(self, text: str) -> None:
        if not text.isdecimal() or (self.start is not None and int(text) < self.time):
            raise ActivityFileError(f"bad or decreasing timestamp '#{text}'")
        self.time = int(text)
        if self.start is None:
            self.start = self.time

    def scalar(self, ident: str, value: str) -> None:
        bits = self.bits.get(ident)
        if bits is not None:
            self._apply(bits[0], value)

    def vector(self, ident: str, digits: str) -> None:
        bits = self.bits.get(ident)
        if bits is None:
            return
        width = len(bits)
        if not digits or len(digits) > width or digits.strip("01xXzZ"):
            raise ActivityFileError(f"bad vector value 'b{digits}'")
        pad = "0" if digits[0] in "01" else digits[0]
        for bit, value in zip(bits, digits.rjust(width, pad), strict=True):
            self._apply(bit, value)

    def _apply(self, bit: _Bit, value: str) -> None:
        if self.off_since is not None:
            return  # the all-x block of a `$dumpoff`
        if self.start is None:
            self.start = 0
        rose = bit.change(value if value in "01" else None, self.time)
        if rose and bit is self.clock:
            if self.last_rise is not None:
                step = self.time - self.last_rise
                self.intervals[step] = self.intervals.get(step, 0) + 1
            self.last_rise = self.time

    def dump_off(self) -> None:
        if self.off_since is None:
            for bits in self.bits.values():
                for bit in bits:
                    bit.interrupt(self.time)
            self.off_since = self.time
            self.last_rise = None

    def dump_on(self) -> None:
        if self.off_since is not None:
            self.off_total += self.time - self.off_since
            self.off_since = None

    def finish(self) -> int:
        """Close every open interval; the recorded duration in time steps."""
        self.dump_on()
        for bits in self.bits.values():
            for bit in bits:
                bit.change(None, self.time)
        return self.time - (self.start or 0) - self.off_total

    def median_period(self) -> int | None:
        """The median interval between rising clock edges, so a reset phase or
        a stopped clock does not skew it."""
        middle = (sum(self.intervals.values()) + 1) // 2
        for step in sorted(self.intervals):
            middle -= self.intervals[step]
            if middle <= 0:
                return step
        return None


def _tokens(lines: Iterable[str]) -> Iterator[str]:
    for line in lines:
        yield from line.split()


def _block(tokens: Iterator[str]) -> list[str]:
    """The words of a ``$keyword ... $end`` block."""
    words: list[str] = []
    for token in tokens:
        if token == "$end":
            return words
        words.append(token)
    raise ActivityFileError("unterminated '$' block (truncated file?)")


def _var_bits(reference: str, width: int) -> list[str]:
    """The bit names a ``$var`` declares, most significant first."""
    match = _RANGE_RE.match(reference)
    if match:
        base, msb = match[1], int(match[2])
        lsb = msb if match[3] is None else int(match[3])
        if abs(msb - lsb) + 1 == width:
            step = 1 if lsb >= msb else -1
            return [f"{base}[{i}]" for i in range(msb, lsb + step, step)]
    if width == 1:
        return [reference]
    return [f"{reference}[{i}]" for i in range(width - 1, -1, -1)]


def _vcd_header(
    tokens: Iterator[str], scope: tuple[str, ...]
) -> tuple[float, dict[str, list[list[str]]], set[str]]:
    """The time step in ns, the tracked names per identifier and bit, and
    every declared identifier, including those outside ``scope``."""
    step_ns: float | None = None
    stack: list[str] = []
    seen: dict[tuple[str, ...], None] = {}
    idents: dict[str, list[list[str]]] = {}
    declared: set[str] = set()
    for token in tokens:
        if not token.startswith("$"):
            raise ActivityFileError(f"unexpected {token!r} in the VCD header")
        words = _block(tokens)
        if token == "$enddefinitions":
            break
        if token == "$timescale":
            step_ns = timescale_ns("".join(words))
        elif token in ("$scope", "$upscope"):
            _vcd_scope(token, words, stack)
            seen[tuple(stack)] = None
        elif token == "$var":
            _vcd_var(words, stack, scope, idents, declared)
    else:
        raise ActivityFileError("no '$enddefinitions' (truncated or not a VCD)")
    if step_ns is None:
        raise ActivityFileError("no '$timescale'")
    if scope not in seen:
        raise ActivityFileError(scope_missing(scope, [path for path in seen if path]))
    return step_ns, idents, declared


def _vcd_scope(keyword: str, words: list[str], stack: list[str]) -> None:
    """Apply one ``$scope``/``$upscope`` block to the scope stack."""
    if keyword == "$upscope":
        if not stack:
            raise ActivityFileError("'$upscope' without an open '$scope'")
        stack.pop()
    elif len(words) < 2:
        raise ActivityFileError("'$scope' without a name")
    else:
        stack.append(canonical_name(words[1]))


def _vcd_var(
    words: list[str],
    stack: list[str],
    scope: tuple[str, ...],
    idents: dict[str, list[list[str]]],
    declared: set[str],
) -> None:
    if len(words) < 4 or not words[1].isdecimal() or int(words[1]) < 1:
        raise ActivityFileError(f"malformed '$var {' '.join(words)}'")
    kind, size, ident, *reference_parts = words
    declared.add(ident)
    # Icarus can write a parameter-only $dumpall before recording begins.
    if kind in _IGNORED_VARS or tuple(stack[: len(scope)]) != scope:
        return
    width = int(size)
    reference = canonical_name("".join(reference_parts))
    names = idents.setdefault(ident, [[] for _ in range(width)])
    if len(names) != width:
        raise ActivityFileError(f"identifier {ident!r} declared with two widths")
    below = stack[len(scope) :]
    for slot, bit in zip(names, _var_bits(reference, width), strict=True):
        slot.append("/".join([*below, bit]))


def _find_bit(idents: dict[str, list[list[str]]], name: str) -> tuple[str, int] | None:
    for ident, names in idents.items():
        for index, aliases in enumerate(names):
            if name in aliases:
                return ident, index
    return None


def _value_identifier(ident: str | None, declared: set[str]) -> str:
    if ident is None:
        raise ActivityFileError("value without an identifier (truncated?)")
    if ident not in declared:
        raise ActivityFileError(f"value for undeclared identifier {ident!r}")
    return ident


def _vcd_changes(tokens: Iterator[str], state: _VcdState, declared: set[str]) -> None:
    for token in tokens:
        head, rest = token[0], token[1:]
        if head == "#":
            state.advance(rest)
        elif head in "01xXzZ" and rest:
            state.scalar(_value_identifier(rest, declared), head)
        elif head in "bBrRsS":
            ident = _value_identifier(next(tokens, None), declared)
            if head in "bB":
                state.vector(ident, rest)
        else:
            _vcd_keyword(token, tokens, state)
    if state.open_dump is not None:
        raise ActivityFileError(
            f"unterminated '{state.open_dump}' block (truncated file?)"
        )


def _vcd_keyword(token: str, tokens: Iterator[str], state: _VcdState) -> None:
    """A ``$`` keyword among the value changes."""
    if token == "$comment":
        _block(tokens)
        return
    if token == "$end":
        state.open_dump = None
        return
    if token not in ("$dumpvars", "$dumpall", "$dumpon", "$dumpoff"):
        raise ActivityFileError(f"unexpected {token[:40]!r} among value changes")
    if token != "$dumpall" and state.start is None:
        state.start = state.time
    if token == "$dumpoff":
        state.dump_off()
    elif token == "$dumpon":
        state.dump_on()
    state.open_dump = token


def read_vcd(lines: Iterable[str], scope: tuple[str, ...], clock: str) -> FileActivity:
    """Read a VCD's signals under ``scope``; ``clock`` names the clock signal."""
    tokens = _tokens(lines)
    step_ns, idents, declared = _vcd_header(tokens, scope)
    bits = {ident: [_Bit() for _ in names] for ident, names in idents.items()}
    state = _VcdState(bits, _find_bit(idents, clock))
    _vcd_changes(tokens, state, declared)
    duration = state.finish()
    if duration <= 0:
        raise ActivityFileError("the file records no simulated time")
    signals = flat_signals(
        (
            name,
            (bit.toggles / (duration * step_ns), bit.high / duration)
            if bit.known
            else None,
        )
        for ident, names in idents.items()
        for bit, aliases in zip(bits[ident], names, strict=True)
        for name in aliases
    )
    period = state.median_period()
    return FileActivity(
        format="vcd",
        duration_ns=duration * step_ns,
        signals=signals,
        clock_period_ns=None if period is None else period * step_ns,
        clock_toggles=0 if state.clock is None else state.clock.toggles,
    )

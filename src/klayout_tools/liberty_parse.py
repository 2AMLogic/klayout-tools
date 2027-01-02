"""The shared Liberty (``.lib``) text reader: groups, simple
``name : value ;`` attributes and complex ``name (a, b, ...) ;`` attributes.

Deliberately minimal -- those three constructs are all its callers need, and
all both IHP's vendor files and ``liberty_writer``'s output use. The Rust
reader in ``native/statime`` is not reachable from Python on its own (its
only pyo3 entry point runs a whole timing analysis), so this is not a
duplicate of something callable. One real parser serves every verb that reads
Liberty (issue #3709): ``klt characterize``'s ``--compare-to`` accuracy
harness, through :mod:`klayout_tools.liberty_cells`, and ``klt synthesize``'s
pin scan and dont-use validation (:mod:`klayout_tools.restructure`,
:mod:`klayout_tools.synthesize`, :mod:`klayout_tools.synthesize_driving_cell`).
:mod:`klayout_tools.liberty_compare` re-exports every public name here under
the module they were split out of (issue #8444).

The default mode is deliberately forgiving because those callers read a
file they already trust for the few fields they use. It tolerates missing
``;`` terminators and keeps the last value of a repeated attribute.
``klt liberty check`` and ``klt liberty merge`` use ``strict=True`` to check
terminators, repeated attributes and double quotes.

Stdlib-only, with no ``klayout_tools`` imports, so it sits in shared core
and any verb group may import it.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import NoReturn

#: Attributes Liberty lets appear more than once in one group; every other
#: attribute is a singleton within its group, and strict mode refuses its
#: repeat. A repeated attribute of either form keeps every value
#: (:meth:`_Parser._store`).
#:
#: Each name is one the Liberty reference lets repeat, listed by the group
#: that holds it. The set is checked against the open-PDK libraries (the
#: gf180mcu cell and I/O libraries repeat ``define``, ``voltage_map`` and
#: ``power_rail``); it is not a claim that no other attribute ever repeats --
#: a name that is missing makes strict mode refuse valid Liberty, so add it
#: here, with a case in ``tests/test_liberty_parse.py``, when one turns up.
REPEATABLE_ATTRIBUTES = frozenset(
    {
        # library: one per declared extension attribute / group / cell-area
        # resource, and one per supply voltage map
        "define",
        "define_group",
        "define_cell_area",
        "voltage_map",
        # power_supply and operating_conditions: one per power rail
        "power_rail",
        # wire_load: one per fanout; wire_load_selection: one per area band
        "fanout_length",
        "wire_load_from_area",
        # cell: one per pin pair, equivalent-pin set and rail connection
        "pin_opposite",
        "pin_equal",
        "rail_connection",
        # timing arc: one arc that is the same for several input pins; bundle:
        # its member pins
        "related_pin",
        "pins",
    }
)


class LibertyParseError(Exception):
    """Raised when a file cannot be read or parsed as Liberty: an unreadable
    file, no ``library()`` group, an unclosed group, or a malformed
    attribute. The parse never returns a partial tree.

    ``group`` is the ``/``-joined path of the group the error was found in
    (``library(x)/cell(A)``, ``None`` outside any group) and ``attribute``
    the offending attribute's name; both are there for a caller that
    reports structured findings, and neither is part of the message."""

    def __init__(
        self,
        message: str,
        *,
        group: str | None = None,
        attribute: str | None = None,
    ) -> None:
        super().__init__(message)
        self.group = group
        self.attribute = attribute


@dataclass
class Group:
    """One parsed Liberty group: ``kind (args) { ... }``."""

    kind: str
    args: list[str]
    attributes: dict[str, str] = field(default_factory=dict)
    complex_attributes: dict[str, list[str]] = field(default_factory=dict)
    groups: list[Group] = field(default_factory=list)

    def children(self, kind: str) -> list[Group]:
        return [group for group in self.groups if group.kind == kind]


_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|[(){}:;,]|[^\s(){}:;,"]+')
_COMMENT_RE = re.compile(r"/\*(?s:.*?)\*/")
# Match comments and complete strings before a lone quote. Only a backslash
# continuation lets a string reach the next line in strict mode.
_STRICT_COMMENT_OR_STRING_RE = re.compile(
    _COMMENT_RE.pattern + r'|"(?:[^"\\\r\n]|\\\r?\n|\\.)*"|"'
)
_BIT_RANGE_RE = re.compile(r"\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]")
_BIT_INDEX_RE = re.compile(r"-?[0-9]+")


def bus_bit_indices(bus_type: Group | None) -> range | None:
    """Bit indices in declaration order, or ``None`` for an unknown range."""
    if bus_type is None:
        return None
    attrs = bus_type.attributes
    first, last = attrs.get("bit_from", ""), attrs.get("bit_to", "")
    if _BIT_INDEX_RE.fullmatch(first) and _BIT_INDEX_RE.fullmatch(last):
        start, stop = int(first), int(last)
    elif match := _BIT_RANGE_RE.fullmatch(attrs.get("bit_range", "").strip()):
        start, stop = int(match[1]), int(match[2])
    else:
        width = attrs.get("bit_width", "").strip()
        if not width.isdecimal() or int(width) == 0:
            return None
        top = int(width) - 1
        start, stop = (top, 0) if attrs.get("downto") in ("true", "1") else (0, top)
    step = 1 if start <= stop else -1
    return range(start, stop + step, step)


def parse_liberty(path: str, *, strict: bool = False) -> Group:
    """Parse ``path`` into its top-level ``library`` :class:`Group`; see
    the module docstring for what is and is not read, and what ``strict``
    adds."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        raise LibertyParseError(f"could not read '{path}': {exc}") from exc
    return parse_liberty_text(text, source=path, strict=strict)


def parse_liberty_text(
    text: str, source: str = "<liberty text>", *, strict: bool = False
) -> Group:
    """Parse already-read Liberty ``text`` into its top-level ``library``
    :class:`Group`; ``source`` only names the text in error messages.

    The text entry point for callers that hold the file contents rather than
    a path (:func:`parse_liberty` itself reads the file, then calls this).
    Raises :class:`LibertyParseError` for text with no ``library()`` group
    or an unclosed group -- never returns a partial tree. With ``strict``,
    also for an unmatched double quote, a missing ``;`` after either attribute
    form or a repeated singleton attribute within one group.
    """
    if strict:
        return _parse_text(text, source, strict=True)
    try:
        return _parse_text_cached(text)
    except LibertyParseError:
        return _parse_text(text, source)  # re-parse so the error names ``source``


def _strip_comments_strict(text: str, source: str) -> str:
    """Check quotes before removing comments or folding line continuations."""

    def replace(match: re.Match[str]) -> str:
        token = match[0]
        if token == '"':
            line = text.count("\n", 0, match.start()) + 1
            raise LibertyParseError(
                f"'{source}': unmatched double quote on line {line}"
            )
        return token if token.startswith('"') else " "

    return _STRICT_COMMENT_OR_STRING_RE.sub(replace, text)


def _parse_text(text: str, source: str, *, strict: bool = False) -> Group:
    text = (
        _strip_comments_strict(text, source) if strict else _COMMENT_RE.sub(" ", text)
    )
    text = text.replace("\\\r\n", " ").replace("\\\n", " ")
    tokens = _TOKEN_RE.findall(text)
    return _Parser(tokens, source, strict=strict).library()


@functools.lru_cache(maxsize=2)
def _parse_text_cached(text: str) -> Group:
    """Parse once per distinct text: a run that reads the same ~13 MB library
    for several steps (restructure, dont_use validation, leakage) would
    otherwise re-parse it each time (~1.8 s per read). The returned tree is
    shared, so callers must treat it as read-only."""
    return _parse_text(text, "<liberty text>")


class _Parser:
    def __init__(self, tokens: list[str], path: str, strict: bool = False) -> None:
        self.tokens = tokens
        self.pos = 0
        self.path = path
        self.strict = strict
        #: The groups currently open, outermost first -- the error context.
        self.opened: list[Group] = []

    def _peek(self) -> str | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _next(self) -> str:
        if self.pos >= len(self.tokens):
            raise LibertyParseError(f"'{self.path}': unexpected end of file")
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def _fail(self, message: str, attribute: str | None = None) -> NoReturn:
        """Raise the parse error, located in the innermost open group."""
        raise LibertyParseError(
            f"'{self.path}': {message}",
            group=self._where() or None,
            attribute=attribute,
        )

    def _where(self) -> str:
        return "/".join(group_label(g.kind, g.args) for g in self.opened)

    def library(self) -> Group:
        """Find the first top-level ``library (name) { ... }`` group."""
        while self._peek() is not None:
            if self._next() == "library" and self._peek() == "(":
                self.pos += 1
                args = self._args()
                if self._peek() == "{":
                    self.pos += 1
                    group = Group(kind="library", args=args)
                    self.opened.append(group)
                    self.group_body(group)
                    return group
        raise LibertyParseError(f"'{self.path}' contains no library() group")

    def group_body(self, group: Group) -> None:
        while True:
            token = self._peek()
            if token is None:
                self._fail(
                    f"group {group_label(group.kind, group.args)} is never closed"
                )
            if token == "}":
                self.pos += 1
                self.opened.pop()
                return
            if token == ";":
                self.pos += 1
                continue
            name = self._next()
            follower = self._next()
            if follower == ":":
                self._simple_attribute(group, name)
            elif follower == "(":
                self._complex_attribute(group, name)
            else:
                self._fail(f"expected ':' or '(' after '{name}', got '{follower}'")

    def _simple_attribute(self, group: Group, name: str) -> None:
        value_tokens = self._attribute_value_tokens()
        unterminated = (
            f"attribute '{name}' in {self._where()} is missing its terminating ';'"
        )
        # A ':' inside the value belongs to the next attribute -- this one's
        # ';' was never written -- and only strict mode says so.
        if self.strict and ":" in value_tokens:
            self._fail(unterminated, attribute=name)
        if self._peek() == ";":
            self.pos += 1
        elif self.strict:
            self._fail(unterminated, attribute=name)
        self._store_simple(group, name, _unquote(" ".join(value_tokens)))

    def _complex_attribute(self, group: Group, name: str) -> None:
        args = self._args()
        if self._peek() == "{":
            self.pos += 1
            child = Group(kind=name, args=args)
            self.opened.append(child)
            self.group_body(child)
            group.groups.append(child)
            return
        if self._peek() == ";":
            self.pos += 1
        elif self.strict:
            self._fail(
                f"complex attribute '{name}' in {self._where()} is missing its "
                "terminating ';'",
                attribute=name,
            )
        self._store_complex(group, name, args)

    def _repeats(self, target: Mapping[str, object], name: str) -> bool:
        """Whether storing ``name`` into ``target`` is a repeat to merge.

        The check comes before the insertion: in strict mode a repeated
        singleton is refused before it can replace its predecessor, while
        lenient mode goes on replacing (the last value wins) as its callers
        rely on -- so it is never a repeat to merge. Only a name in
        :data:`REPEATABLE_ATTRIBUTES` is, in strict mode."""
        if name not in target or not self.strict:
            return False
        if name not in REPEATABLE_ATTRIBUTES:
            self._fail(
                f"duplicate attribute '{name}' in {self._where()}", attribute=name
            )
        return True

    def _store_simple(self, group: Group, name: str, value: str) -> None:
        """Record a simple attribute; a repeat keeps every value, comma-joined
        (``liberty_check`` splits a bundle's ``pins`` back on the comma)."""
        attributes = group.attributes
        if self._repeats(attributes, name):
            value = f"{attributes[name]}, {value}"
        attributes[name] = value

    def _store_complex(self, group: Group, name: str, args: list[str]) -> None:
        """Record a complex attribute; a repeat keeps every argument, appended
        to the earlier ones in order. The list is flat -- which occurrence an
        argument came from is not kept -- and stays a ``list[str]`` as
        :attr:`Group.complex_attributes` declares."""
        complex_attributes = group.complex_attributes
        if self._repeats(complex_attributes, name):
            args = [*complex_attributes[name], *args]
        complex_attributes[name] = args

    def _attribute_value_tokens(self) -> list[str]:
        """Read a simple attribute's value tokens, stopping at ``;``/``}``/``{``.

        On ``{`` (a missing ``;`` before a child group) the trailing
        ``name ( args )`` group header is handed back to the caller's next
        iteration rather than swallowed into the value.
        """
        value_tokens: list[str] = []
        value_start = self.pos
        while self._peek() not in (";", "}", "{", None):
            value_tokens.append(self._next())
        if self._peek() == "{":
            header = _trailing_group_header(value_tokens)
            if header:
                del value_tokens[-header:]
                self.pos = value_start + len(value_tokens)
        return value_tokens

    def _args(self) -> list[str]:
        args: list[str] = []
        current: list[str] = []
        depth = 0
        while True:
            token = self._next()
            if token == "(":
                depth += 1
                current.append(token)
            elif token == ")":
                if depth == 0:
                    if current:
                        args.append(_unquote(" ".join(current)))
                    return args
                depth -= 1
                current.append(token)
            elif token == "," and depth == 0:
                args.append(_unquote(" ".join(current)))
                current = []
            else:
                current.append(token)


def _trailing_group_header(tokens: list[str]) -> int:
    """Length of a trailing ``name ( args )`` run in ``tokens``, else 0."""
    if not tokens or tokens[-1] != ")":
        return 0
    for index in range(len(tokens) - 2, 0, -1):
        if tokens[index] == "(":
            return len(tokens) - index + 1
    return 0


def group_label(kind: str, args: list[str]) -> str:
    """One group as a reader recognises it: ``cell(inv)``, ``timing()``."""
    return f"{kind}({', '.join(args)})"


def _unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return text[1:-1]
    return text

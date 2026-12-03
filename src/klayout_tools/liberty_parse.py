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

Stdlib-only, with no ``klayout_tools`` imports, so it sits in shared core
and any verb group may import it.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field


class LibertyParseError(Exception):
    """Raised when a file cannot be read or parsed as Liberty: an unreadable
    file, no ``library()`` group, an unclosed group, or a malformed
    attribute. The parse never returns a partial tree."""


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
_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)


def parse_liberty(path: str) -> Group:
    """Parse ``path`` into its top-level ``library`` :class:`Group`; see
    the module docstring for what is and is not read."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        raise LibertyParseError(f"could not read '{path}': {exc}") from exc
    return parse_liberty_text(text, source=path)


def parse_liberty_text(text: str, source: str = "<liberty text>") -> Group:
    """Parse already-read Liberty ``text`` into its top-level ``library``
    :class:`Group`; ``source`` only names the text in error messages.

    The text entry point for callers that hold the file contents rather than
    a path (:func:`parse_liberty` itself reads the file, then calls this).
    Raises :class:`LibertyParseError` for text with no ``library()`` group
    or an unclosed group -- never returns a partial tree.
    """
    try:
        return _parse_text_cached(text)
    except LibertyParseError:
        return _parse_text(text, source)  # re-parse so the error names ``source``


def _parse_text(text: str, source: str) -> Group:
    text = _COMMENT_RE.sub(" ", text).replace("\\\r\n", " ").replace("\\\n", " ")
    tokens = _TOKEN_RE.findall(text)
    return _Parser(tokens, source).library()


@functools.lru_cache(maxsize=2)
def _parse_text_cached(text: str) -> Group:
    """Parse once per distinct text: a run that reads the same ~13 MB library
    for several steps (restructure, dont_use validation, leakage) would
    otherwise re-parse it each time (~1.8 s per read). The returned tree is
    shared, so callers must treat it as read-only."""
    return _parse_text(text, "<liberty text>")


class _Parser:
    def __init__(self, tokens: list[str], path: str) -> None:
        self.tokens = tokens
        self.pos = 0
        self.path = path

    def _peek(self) -> str | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _next(self) -> str:
        if self.pos >= len(self.tokens):
            raise LibertyParseError(f"'{self.path}': unexpected end of file")
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def library(self) -> Group:
        """Find the first top-level ``library (name) { ... }`` group."""
        while self._peek() is not None:
            if self._next() == "library" and self._peek() == "(":
                self.pos += 1
                args = self._args()
                if self._peek() == "{":
                    self.pos += 1
                    group = Group(kind="library", args=args)
                    self.group_body(group)
                    return group
        raise LibertyParseError(f"'{self.path}' contains no library() group")

    def group_body(self, group: Group) -> None:
        while True:
            token = self._peek()
            if token is None:
                raise LibertyParseError(
                    f"'{self.path}': group {group.kind}({', '.join(group.args)}) "
                    "is never closed"
                )
            if token == "}":
                self.pos += 1
                return
            if token == ";":
                self.pos += 1
                continue
            name = self._next()
            follower = self._next()
            if follower == ":":
                value_tokens = self._attribute_value_tokens()
                if self._peek() == ";":
                    self.pos += 1
                group.attributes[name] = _unquote(" ".join(value_tokens))
            elif follower == "(":
                args = self._args()
                if self._peek() == "{":
                    self.pos += 1
                    child = Group(kind=name, args=args)
                    self.group_body(child)
                    group.groups.append(child)
                else:
                    if self._peek() == ";":
                        self.pos += 1
                    group.complex_attributes[name] = args
            else:
                raise LibertyParseError(
                    f"'{self.path}': expected ':' or '(' after '{name}', got "
                    f"'{follower}'"
                )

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


def _unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return text[1:-1]
    return text

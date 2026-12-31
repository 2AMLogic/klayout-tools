"""The copy of a gate-level netlist that OpenROAD/OpenSTA can read (issue #11854).

OpenSTA's Verilog reader rejects instance parameter overrides
(``ram #(.P(4)) u0 (...)``) with a bare ``STA-0171 ... syntax error``. Yosys
writes exactly that for an instance of a parameterised black-box module, so
``klt sta``, ``klt place-and-route`` and ``klt synthesize``'s preplacement
repair hand the engine a derived copy with the ``#( ... )`` blocks removed.

The supplied netlist is never modified: it keeps the overrides, which are design
information that simulation and equivalence checking still need, and it stays
the file every report hashes. A netlist without overrides is not copied at all.

A netlist OpenROAD *writes* from such a copy has no overrides either. The
preplacement repair publishes one, so it puts them back with
:func:`restore_parameter_overrides` (issue #11877).

Only the ``#( ... )`` form on a module instantiation is rewritten. The text is
tokenised first, so ``#(`` inside a comment, string, attribute or escaped
identifier is never touched.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from typing import Any, NamedTuple

from ._digest import content_hash

_TOKEN_RE = re.compile(
    r"\s+"
    r"|//[^\n]*|/\*.*?\*/"
    # An attribute, `(* ... *)`; `@(*)` is not one.
    r'|\(\*(?!\s*\))(?:"(?:\\.|[^"\\])*"|(?!\*\))[^"])*\*\)'
    # A compiler directive line (`timescale, `define, ...).
    r"|`[^\n]*"
    r'|(?P<string>"(?:\\.|[^"\\\n])*")'
    r"|(?P<escaped>\\\S+)"
    r"|(?P<word>[A-Za-z_$][\w$]*)"
    r"|(?P<other>[\w']+|.)",
    re.DOTALL,
)

#: Keywords that may be followed by ``#(`` as a *delay*, not a parameter list.
_DELAY_KEYWORDS = frozenset(
    "and assign begin buf bufif0 bufif1 cmos else end fork join nand nmos nor not "
    "notif0 notif1 or pmos pulldown pullup rcmos rnmos rpmos rtran rtranif0 "
    "rtranif1 tran tranif0 tranif1 wire xnor xor".split()
)


class _Token(NamedTuple):
    kind: str
    text: str
    start: int
    end: int


def _tokens(text: str) -> list[_Token]:
    """The significant tokens of ``text``: no whitespace, comments, attributes
    or directives."""
    return [
        _Token(match.lastgroup, match.group(), match.start(), match.end())
        for match in _TOKEN_RE.finditer(text)
        if match.lastgroup is not None
    ]


def _name(token: _Token) -> str:
    """An identifier as the design spells it (an escape's backslash dropped)."""
    return token.text[1:] if token.kind == "escaped" else token.text


def _is_identifier(tokens: list[_Token], index: int) -> bool:
    return index < len(tokens) and tokens[index].kind in ("word", "escaped")


def _text_at(tokens: list[_Token], index: int) -> str:
    return tokens[index].text if index < len(tokens) else ""


def _closing(tokens: list[_Token], opening: int) -> int | None:
    """Index of the bracket that closes ``tokens[opening]``."""
    depth = 0
    for index in range(opening, len(tokens)):
        if tokens[index].text in ("(", "[", "{"):
            depth += 1
        elif tokens[index].text in (")", "]", "}"):
            depth -= 1
            if depth == 0:
                return index
    return None


def _instance_names(tokens: list[_Token], index: int) -> list[str]:
    """The names in ``u0 (...), u1 [3:0] (...)`` starting at ``tokens[index]``;
    empty when that is not an instance list."""
    names: list[str] = []
    while _is_identifier(tokens, index):
        name = _name(tokens[index])
        index += 1
        if _text_at(tokens, index) == "[":
            end = _closing(tokens, index)
            if end is None:
                break
            index = end + 1
        if _text_at(tokens, index) != "(":
            break
        end = _closing(tokens, index)
        if end is None:
            break
        names.append(name)
        if _text_at(tokens, end + 1) != ",":
            break
        index = end + 2
    return names


def _parameters(
    text: str, tokens: list[_Token], opening: int, closing: int
) -> list[dict[str, str | None]]:
    """``[{name, value}]`` for the list between ``tokens[opening]`` and
    ``tokens[closing]``. ``value`` is the source text as written; ``name`` is
    ``None`` for a positional override."""
    items: list[list[_Token]] = [[]]
    depth = 0
    for token in tokens[opening + 1 : closing]:
        if token.text in ("(", "[", "{"):
            depth += 1
        elif token.text in (")", "]", "}"):
            depth -= 1
        if token.text == "," and depth == 0:
            items.append([])
        else:
            items[-1].append(token)
    parameters: list[dict[str, str | None]] = []
    for item in items:
        if not item:
            continue
        name = None
        if len(item) >= 4 and item[0].text == "." and item[2].text == "(":
            name, item = _name(item[1]), item[3:-1]
        value = text[item[0].start : item[-1].end] if item else ""
        parameters.append({"name": name, "value": value})
    return parameters


def _override_blocks(tokens: list[_Token]) -> Iterator[tuple[str, int, int, list[str]]]:
    """``(module, hash, closing, instances)`` for each instantiation's
    ``#( ... )``. ``hash`` and ``closing`` index its first and last token, and
    ``tokens[hash - 1]`` is the cell."""
    module = ""
    for index, token in enumerate(tokens):
        if token.text in ("module", "macromodule") and _is_identifier(
            tokens, index + 1
        ):
            module = _name(tokens[index + 1])
        if (
            token.text != "#"
            or _text_at(tokens, index + 1) != "("
            or index == 0
            or not _is_identifier(tokens, index - 1)
            or tokens[index - 1].text in _DELAY_KEYWORDS
        ):
            continue
        closing = _closing(tokens, index + 1)
        if closing is None:
            continue
        if instances := _instance_names(tokens, closing + 1):
            yield module, index, closing, instances


def strip_parameter_overrides(text: str) -> tuple[str, list[dict[str, Any]]]:
    """``(new_text, removed)`` with every instantiation's ``#( ... )`` gone.

    ``removed`` has one ``{module, instance, cell, parameters}`` entry per
    affected instance, in netlist order, and is empty exactly when
    ``new_text`` is ``text``. Each removed block is replaced by a space plus
    the newlines it spanned, so an engine diagnostic's line number still
    points at the same line of the supplied netlist.
    """
    if "#" not in text:
        return text, []
    tokens = _tokens(text)
    removed: list[dict[str, Any]] = []
    pieces: list[str] = []
    copied = 0
    for module, index, closing, instances in _override_blocks(tokens):
        cell = _name(tokens[index - 1])
        parameters = _parameters(text, tokens, index + 1, closing)
        removed.extend(
            {
                "module": module,
                "instance": instance,
                "cell": cell,
                "parameters": parameters,
            }
            for instance in instances
        )
        start, end = tokens[index].start, tokens[closing].end
        pieces.append(text[copied:start])
        pieces.append(" " + "\n" * text.count("\n", start, end))
        copied = end
    if not removed:
        return text, []
    pieces.append(text[copied:])
    return "".join(pieces), removed


def parameter_override_blocks(text: str) -> dict[tuple[str, str], tuple[str, str]]:
    """``{(module, instance): (cell, "#( ... )")}``: every override of ``text``,
    each block exactly as written."""
    if "#" not in text:
        return {}
    tokens = _tokens(text)
    return {
        (module, instance): (
            _name(tokens[index - 1]),
            text[tokens[index].start : tokens[closing].end],
        )
        for module, index, closing, instances in _override_blocks(tokens)
        for instance in instances
    }


def restore_parameter_overrides(
    path: str,
    overrides: Mapping[str, tuple[str, str]],
    *,
    error_cls: type[Exception],
) -> None:
    """Put ``#( ... )`` blocks on the instances of the flat netlist at ``path``.

    ``overrides`` is ``{instance: (cell, block)}``. Each entry must name exactly
    one instance of ``cell``; otherwise ``error_cls`` is raised and the file is
    left as it was. With no overrides the file is not even read.
    """
    if not overrides:
        return
    try:
        with open(
            path, encoding="utf-8", errors="surrogateescape", newline=""
        ) as handle:
            text = handle.read()
        tokens = _tokens(text)
        # ``cell instance (``: where each instance name starts.
        places: dict[tuple[str, str], list[int]] = defaultdict(list)
        for index in range(1, len(tokens) - 1):
            if (
                tokens[index + 1].text == "("
                and _is_identifier(tokens, index)
                and _is_identifier(tokens, index - 1)
            ):
                key = (_name(tokens[index - 1]), _name(tokens[index]))
                places[key].append(tokens[index].start)
        inserts: list[tuple[int, str]] = []
        for instance, (cell, block) in overrides.items():
            found = places.get((cell, instance), [])
            if len(found) != 1:
                raise error_cls(
                    f"cannot restore the parameter override of instance "
                    f"'{instance}' ({cell}): '{path}' has {len(found)} such "
                    "instances"
                )
            inserts.append((found[0], block))
        pieces: list[str] = []
        copied = 0
        for start, block in sorted(inserts):
            pieces.extend((text[copied:start], block, " "))
            copied = start
        pieces.append(text[copied:])
        with open(
            path, "w", encoding="utf-8", errors="surrogateescape", newline=""
        ) as handle:
            handle.write("".join(pieces))
    except OSError as exc:
        raise error_cls(
            f"could not restore parameter overrides in the netlist '{path}': {exc}"
        ) from exc


class EngineNetlist(NamedTuple):
    """What OpenROAD reads for a supplied netlist, and what was left out."""

    path: str  # ``""`` only when there is no netlist at all
    removed: list[dict[str, Any]]  # empty when ``path`` is the supplied file

    def report_fields(
        self, envelope: Callable[[str], dict[str, Any]]
    ) -> dict[str, Any]:
        """``{"engine_netlist": {path, scope, content_hash,
        removed_parameter_overrides}}`` when a derived copy was read, else
        ``{}``. ``envelope`` turns the copy's path into ``{path, scope}``."""
        if not self.removed:
            return {}
        return {
            "engine_netlist": {
                **envelope(self.path),
                "content_hash": content_hash(self.path),
                "removed_parameter_overrides": self.removed,
            }
        }


def engine_netlist(
    netlist_path: str | None, directory: str, *, error_cls: type[Exception]
) -> EngineNetlist:
    """The netlist OpenROAD should read for ``netlist_path``.

    Without parameter overrides that is ``netlist_path`` itself. Otherwise it
    is ``<directory>/<stem>.engine.v``, written here; every other byte of the
    supplied file (line endings and undecodable bytes included) is kept.
    ``error_cls`` is raised when the netlist cannot be read or the copy written.
    """
    if netlist_path is None:
        return EngineNetlist("", [])
    try:
        with open(
            netlist_path, encoding="utf-8", errors="surrogateescape", newline=""
        ) as handle:
            text, removed = strip_parameter_overrides(handle.read())
        if not removed:
            return EngineNetlist(netlist_path, [])
        stem = os.path.splitext(os.path.basename(netlist_path))[0]
        path = os.path.join(directory, f"{stem}.engine.v")
        os.makedirs(directory, exist_ok=True)
        with open(
            path, "w", encoding="utf-8", errors="surrogateescape", newline=""
        ) as handle:
            handle.write(text)
    except OSError as exc:
        raise error_cls(
            f"could not prepare the netlist '{netlist_path}' for OpenROAD: {exc}"
        ) from exc
    return EngineNetlist(path, removed)

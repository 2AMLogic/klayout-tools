"""Runner-side ``$VAR``/``~`` expansion for `klt sim` deck units (issue #4881).

ngspice expands neither environment variables nor ``~`` in ``.include``,
``.lib <file> <section>`` or ``pre_osdi`` targets, so a deck naming a
runner-resident file as ``$PDK_ROOT/...`` is expanded here, on the
executing host, just before ngspice launches. The shipped deck bytes (and
their recorded ``deck_sha256``) are never modified.

Deck expansion raises the shared ``sim_errors.SimError``.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Sequence
from typing import Any, NamedTuple

from . import sim_staging
from ._spice_text import spice_directive_text
from .sim_errors import SimError
from .sim_staging_directives import _continuation

#: A ``pre_osdi <file>`` control command, classified like an include
#: target. The staged file is a binary shared library, so it is shipped but
#: never scanned for further directives.
_PRE_OSDI_RE = re.compile(r"^\s*pre_osdi\s+(?P<target>\S.*?)\s*$", re.IGNORECASE)

_EXPANDED_DECK_PREFIX = ".klt-expanded-"
_PDK_ROOT_RE = re.compile(r"\$(?:PDK_ROOT(?!\w)|\{PDK_ROOT\})", re.ASCII)


def pre_osdi_target(line: str) -> str | None:
    """The (unquoted) file a ``pre_osdi`` line names, else ``None``."""
    match = _PRE_OSDI_RE.match(line)
    return None if match is None else sim_staging._unquote(match.group("target"))


def _without_library_comment(tokens: list[str], *, first: bool) -> list[str]:
    """``tokens`` up to a comment the shared ``;``/``$`` rule leaves alone: a
    token that starts with ``//`` or with ``$``. ngspice 47 reads both as
    comments on a ``.lib`` card inside a library file (``$c``, ``//c`` and
    ``// c`` do; ``c//d`` and ``/c`` do not). ``first`` marks ``tokens[0]``
    as the card's first argument, where a leading ``$`` is a ``$VAR`` file
    reference the executing host expands, as it is outside a library."""
    for position, token in enumerate(tokens):
        if token.startswith("//") or (
            token.startswith("$") and not (first and position == 0)
        ):
            return tokens[:position]
    return tokens


def _lib_card_tokens(
    rest: str, *, library: bool, lines: Sequence[str], index: int
) -> list[str]:
    """The arguments of a ``.lib`` card, ``ValueError`` on an unbalanced
    quote. Outside a library file that is ``shlex.split(rest)`` and nothing
    else. Inside one, each physical line's arguments lose the library
    comment (:func:`_without_library_comment`), and a card with fewer than
    two arguments of its own takes what its ``+`` lines add
    (:func:`klayout_tools.sim_staging_directives._continuation`); a complete
    card takes nothing from them, as before."""
    own = shlex.split(rest)
    if not library:
        return own
    own = _without_library_comment(own, first=True)
    if len(own) >= 2:
        return own
    continuation = _continuation(lines, index)
    if continuation is None:
        return own
    return own + _without_library_comment(shlex.split(continuation), first=not own)


class DeckDirective(NamedTuple):
    """A file reference, or a .lib section definition with no target."""

    kind: str
    target: str | None
    section: str | None = None


def parse_deck_directive(
    line: str,
    *,
    where: str,
    library: bool = False,
    lines: Sequence[str] = (),
    index: int = 1,
) -> DeckDirective | None:
    """Parse a file reference or section definition, or return ``None``
    for any other line.

    ``.include``/``.inc`` always name one. ``.lib`` is two-faced (the same
    split ``sim_staging._Stager._parse_lib`` makes, #2668): one token is a
    section *definition* (``.lib tt`` ... ``.endl``) and names no file; two
    tokens are a file-bearing ``.lib <file> <section>`` reference -- the
    model-reference form PDK corner selection uses -- whose file must be
    staged, left to the executing host, or rejected exactly like an include
    target. Any other ``.lib`` shape is rejected by name rather than
    guessed at, so it cannot slip past the pre-launch check.

    Both directives are read without a trailing ``;``/``$`` comment
    (#10305), by the same quote-aware rule the stager gives a netlist
    (#10268), so ``.include x.inc $ c`` names ``x.inc`` and a quoted
    filename keeps its own ``;``/``$``. The deck still ships verbatim.

    Where a one-token ``.lib`` sits decides a comment on it (#10374).
    ``library`` is True for a line of a file that a ``.lib <file>
    <section>`` reference reaches: there ngspice reads a commented ``.lib
    tt`` as the section definition it is looking for (measured on ngspice
    46 and 47), so it names no file. There, and only there, the card is
    also read as ngspice's library reader reads it (#10528): a ``// c`` or
    ``$c`` comment ends it like ``; c`` and ``$ c`` do, and the section
    name may follow on ``+`` lines -- ``lines`` is the file the line is
    read from and ``index`` its 1-based number in it. Everywhere else --
    in the deck itself, or in a file no ``.lib`` reference reaches -- none
    of that applies: a trailing ``;``/``$`` comment on the definition is
    refused by name (at the deck's top level ngspice reads ``.lib tt $ c``
    as a reference to a library file named ``tt``), ``// c`` and a split
    definition are refused as unsupported forms, ``$c`` stays an argument,
    and the bare form is kept as the no-file line it always was.
    ``pre_osdi`` is a control command and is read as written."""
    directive = spice_directive_text(line)
    match = sim_staging._INCLUDE_RE.match(directive)
    if match is not None:
        return DeckDirective("`.include`", sim_staging._unquote(match.group("target")))
    osdi = pre_osdi_target(line)
    if osdi is not None:
        return DeckDirective("`pre_osdi`", osdi)
    lib_match = sim_staging._LIB_RE.match(directive)
    if lib_match is None:
        return None
    try:
        tokens = _lib_card_tokens(
            lib_match.group("rest"), library=library, lines=lines, index=index
        )
    except ValueError as exc:
        tokens = []
        problem = str(exc)
    else:
        problem = f"{len(tokens)} argument(s)"
    if len(tokens) == 1:
        if directive != line and not library:
            raise SimError(
                f"{where}: deck-list requests reject a trailing comment on the "
                f"`.lib {tokens[0]}` section definition outside a library file. "
                "Put the comment on a `*` line of its own"
            )
        return DeckDirective("`.lib`", None, tokens[0].lower())
    if len(tokens) == 2:
        return DeckDirective("`.lib`", tokens[0], tokens[1].lower())
    raise SimError(
        f"{where}: unsupported `.lib` directive form ({problem}) -- deck-list "
        "requests understand `.lib <section>` definitions and "
        "`.lib <file> <section>` references only"
    )


def closure_directive_target(
    line: str,
    *,
    where: str,
    library: bool = False,
    lines: Sequence[str] = (),
    index: int = 1,
) -> tuple[str, str] | None:
    """Return just the directive and target for lines that name a file."""
    card = parse_deck_directive(
        line, where=where, library=library, lines=lines, index=index
    )
    if card is None or card.target is None:
        return None
    return card.kind, card.target


def expand_directive_line(line: str, *, pdk_root: str | None = None) -> str:
    """Expand ``$VAR``/``~`` in one ``.include``/``.inc``/``.lib <file>
    <section>``/``pre_osdi`` target on the executing host. Only the target
    is replaced: a trailing ``;``/``$`` comment stays on the line, where
    ngspice reads it as one (#10305). A line with nothing to expand, or
    whose variable is unset (the engine then reports it), is returned as
    is."""
    ending = line[len(line.rstrip("\r\n")) :]
    body = line[: len(line) - len(ending)]
    try:
        found = closure_directive_target(body, where="")
    except SimError:  # malformed shapes are classified pre-launch
        return line
    if found is None:
        return line
    target = found[1]
    if "$" not in target and not target.startswith("~"):
        return line
    expanded = expand_target(target, pdk_root=pdk_root)
    if "$" in expanded or not expanded.strip():
        return line
    index = body.find(target)
    if index < 0:
        return line
    if any(ch.isspace() for ch in expanded):
        expanded = f'"{expanded}"'
        # the original may already be quoted: swallow its quotes
        if body[index - 1 : index] in "\"'" and body[index - 1 : index]:
            index -= 1
            target = body[index] + target + body[index]
    return body[:index] + expanded + body[index + len(target) :] + ending


def expand_target(target: str, *, pdk_root: str | None = None) -> str:
    """A directive target with ``$VAR`` and ``~`` expanded on this host: the
    form :func:`expand_directive_line` writes for the engine. One naming an
    unset variable keeps its ``$``. ``pdk_root``, when the request pins one,
    is what ``$PDK_ROOT`` stands for, whatever this process has set."""
    if pdk_root is not None:
        target = _PDK_ROOT_RE.sub(lambda _: pdk_root, target)
    return os.path.expanduser(os.path.expandvars(target))


def host_target_path(
    target: str, *, origin_dir: str, pdk_root: str | None = None
) -> str | None:
    """The file a host-resolved target (``$VAR``-bearing, or under the PDK
    root) names on *this* host -- what the engine reads in place, never a
    staged copy -- or ``None`` when it names none here, as an unset
    variable does. Resolved as the deck scan classified it
    (``sim_decks_closure._Closure``): an absolute path as written, a
    relative one against ``origin_dir``, the directory of the file carrying
    the directive."""
    expanded = expand_target(target, pdk_root=pdk_root)
    if "$" in expanded or not expanded.strip():
        return None
    if os.path.isabs(expanded):
        return os.path.abspath(expanded)
    return os.path.normpath(os.path.join(origin_dir, expanded))


def expand_text(text: str, *, pdk_root: str | None = None) -> str:
    if "$" not in text and "~" not in text:
        return text
    return "".join(
        expand_directive_line(ln, pdk_root=pdk_root)
        for ln in text.splitlines(keepends=True)
    )


def prepare_run_deck(unit: dict[str, Any], *, unit_dir: str) -> str:
    """The deck name ngspice is launched with. When the deck (or a staged
    include) names a runner-resident file through ``$VAR``/``~``, the
    executing host expands it here: staged includes in place (the resume
    key hashes the staging root, not these bytes) and the deck itself into
    a sidecar copy, so the shipped deck -- and its recorded ``deck_sha256``
    -- stay byte-for-byte as submitted."""
    pdk_root = unit.get("pdk_root")
    for ref in unit["includes"]:
        path = os.path.join(unit_dir, ref["name"])
        if not ref["name"].lower().endswith(".osdi"):
            rewrite_if_expanded(path, path, pdk_root=pdk_root)
    deck_name = unit["deck"]["name"]
    deck_path = os.path.join(unit_dir, deck_name)
    head, tail = os.path.split(deck_name)
    run_name = os.path.join(head, _EXPANDED_DECK_PREFIX + tail)
    run_path = os.path.join(unit_dir, run_name)
    if rewrite_if_expanded(deck_path, run_path, pdk_root=pdk_root):
        return run_name
    return deck_name


def rewrite_if_expanded(source: str, dest: str, *, pdk_root: str | None = None) -> bool:
    try:
        with open(source, "rb") as handle:
            raw = handle.read()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    expanded = expand_text(text, pdk_root=pdk_root)
    if expanded == text:
        return False
    with open(dest, "wb") as handle:
        handle.write(expanded.encode("utf-8"))
    return True

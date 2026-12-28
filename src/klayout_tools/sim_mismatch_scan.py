"""Library scan behind ``monte_carlo.mismatch_scale`` (issues #5486, #7671).

Reads the mismatch-sigma ``.param <name>_mm = <number>`` cards out of the
``.lib <section>`` block a ``*_mismatch`` process section selects, following
its ``.include`` / nested ``.lib <file> <section>`` closure and skipping
``.subckt`` bodies. Split out of :mod:`sim_mismatch_scale` so that module stays
under the per-file size ratchet; it resolves nothing itself -- the policy (which
sections, what to emit) stays there. Every card is followed to the file ngspice
loads for it, through the shared :class:`IncludeSearchPath` (issue #10657).
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from typing import Any

from ._spice_number import parse as _spice_literal
from ._spice_text import fold_spice_continuations
from .sim_errors import SimError
from .sim_include_reader import ClosureReader
from .sim_include_search import IncludeSearchPath

#: Suffix that marks a mismatch-sigma ``.param`` in a scanned library.
SIGMA_SUFFIX = "_mm"

_LIB_START_RE = re.compile(r"^\s*\.lib\s+(\S+)(?:\s+(\S+))?\s*$", re.IGNORECASE)
_LIB_END_RE = re.compile(r"^\s*\.endl\b", re.IGNORECASE)
_INCLUDE_RE = re.compile(r"^\s*\.inc(?:lude)?\s+(\S+)\s*$", re.IGNORECASE)
_PARAM_RE = re.compile(r"^\s*\.param\s+(.*)$", re.IGNORECASE)
_SUBCKT_RE = re.compile(r"^\s*\.subckt\b", re.IGNORECASE)
_SUBCKT_END_RE = re.compile(r"^\s*\.ends\b", re.IGNORECASE)
#: One ``<name> = <value>`` assignment of a ``.param`` card; a quoted or
#: braced right-hand side is consumed as one unit, so an ``agauss(...)``
#: expression that *mentions* a sigma is never rescanned as an assignment.
_ASSIGN_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*('[^']*'|\"[^\"]*\"|\{[^}]*\}|[^\s=]+)"
)
_COMMENT_RE = re.compile(r"'[^']*'|\"[^\"]*\"|\{[^}]*\}|([$;])")


def _read(field: str, path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read().splitlines()
    except OSError as exc:
        raise SimError(f"{field} cannot read model library {path}: {exc}") from exc


def _section_sigma_params(
    field: str, path: str, section: str, search: IncludeSearchPath | None = None
) -> dict[str, float]:
    """Every ``.param <name>_mm = <number>`` the ``.lib <section>`` block of
    ``path`` defines, following its ``.include`` / nested ``.lib`` closure.

    Each card names the file ngspice loads for it (:class:`IncludeSearchPath`,
    issue #10657): the library's cards are searched from the directories the
    deck read before it -- ``search``, :func:`sim_include_reader.deck_search`,
    which a caller supplies since nothing here sees the netlist -- then beside
    the library. A search this host cannot reproduce refuses the scan, rather
    than scaling a sigma another file defines.
    """
    reader = ClosureReader(SimError, strict=True, expand_variables=True, search=search)
    found: dict[str, float] = {}
    for params in _walk_section(field, path, section, reader, set()):
        found.update(params)
    return found


#: The ``.param`` cards of a region in the order ngspice applies them, so a
#: later card overrides an earlier one as it does in the deck.
_Params = list[dict[str, float]]
_Regions = list[_Params]


def _top_level(lines: Iterable[str]) -> Iterator[str]:
    """Only the lines outside every ``.subckt`` body: a parameter declared
    there is subcircuit-local, not the deck-level sigma."""
    depth = 0
    for line in lines:
        if _SUBCKT_RE.match(line):
            depth += 1
        elif _SUBCKT_END_RE.match(line):
            depth = max(depth - 1, 0)
        elif not depth:
            yield line


def _walk_section(
    field: str,
    path: str,
    section: str,
    reader: ClosureReader,
    seen: set[Any],
) -> _Params:
    """The selected ``.lib <section>`` block of library ``path`` and what it
    pulls in.

    ngspice reads the library's inline includes before it looks a nested
    ``.lib <file> <section>`` card's file up, and applies each where its card
    sits: so the nested cards are resolved once the includes are read, and
    their parameters keep their place in the order."""
    key = (os.path.realpath(path), section.lower())
    if key in seen:
        return []
    seen.add(key)
    origin = reader.open(path, library=True)
    directory = os.path.dirname(origin)
    chunks: _Regions = []
    nested: list[tuple[int, str, str]] = []  # chunk, file, section
    inside = False
    for line in _top_level(fold_spice_continuations(_read(field, path))):
        start = _LIB_START_RE.match(line)
        if start is not None and start.group(2) is None:
            if inside:
                # SPICE sections do not nest, so a one-argument `.lib` inside
                # an open section can only be an include form; reading it as
                # an opener would end the scan here and scale only the sigmas
                # before it (issue #7671).
                raise SimError(
                    f"{field} cannot scale mismatch-sigma parameters across "
                    f"{line.strip()!r} in {path}: a one-argument .lib inside "
                    f"the selected {section!r} section is ambiguous (a "
                    "section name or an include) -- refusing rather than "
                    "scaling only the parameters before it"
                )
            # `.lib <section>` opens a named block of this same file.
            inside = start.group(1).lower() == section.lower()
            continue
        if _LIB_END_RE.match(line):
            inside = False
            continue
        if not inside:
            continue
        include = _INCLUDE_RE.match(line)
        if include is not None:
            chunks.append(_walk_file(field, reader, directory, include.group(1), seen))
        elif start is not None:
            chunks.append([])
            nested.append((len(chunks) - 1, start.group(1), start.group(2)))
        else:
            chunks.append([_sigma_params(field, path, line)])
    for index, target, subsection in nested:
        hit = _require(
            field, reader.library(target, directory, library=origin), target, directory
        )
        chunks[index] = _walk_section(field, hit, subsection, reader, seen)
    return [params for chunk in chunks for params in chunk]


def _require(field: str, hit: str | None, target: str, directory: str) -> str:
    """The file a card of the selected mismatch section's closure names; a
    file this host cannot read refuses the scan rather than scaling the
    sigmas found so far."""
    if hit is None or not os.path.isfile(hit):
        raise SimError(
            f"{field} cannot read model library {target!r}, which a file in "
            f"'{directory}' names in the selected mismatch section, on this host"
        )
    return hit


def _walk_file(
    field: str, reader: ClosureReader, directory: str, target: str, seen: set[Any]
) -> _Params:
    """A whole ``.include``d file: its top-level sigma ``.param``s, plus the
    files it includes in turn. ``.subckt`` bodies are skipped -- a parameter
    declared there is subcircuit-local, not the deck-level sigma."""
    hit = _require(field, reader.include(target, directory), target, directory)
    key = (os.path.realpath(hit), None)
    if key in seen:
        return []
    seen.add(key)
    opened = os.path.dirname(reader.open(hit))
    chunks: _Regions = []
    for line in _top_level(fold_spice_continuations(_read(field, hit))):
        include = _INCLUDE_RE.match(line)
        if include is None:
            chunks.append([_sigma_params(field, hit, line)])
            continue
        chunks.append(_walk_file(field, reader, opened, include.group(1), seen))
        reader.finish(hit)  # ngspice has just read this include
    return [params for chunk in chunks for params in chunk]


def _strip_comment(body: str) -> str:
    """``body`` up to its first ngspice ``$``/``;`` comment outside a quoted
    or braced term, so a commented-out sigma is neither scaled nor refused."""
    for match in _COMMENT_RE.finditer(body):
        if match.group(1):
            return body[: match.start(1)]
    return body


def _sigma_params(field: str, path: str, line: str) -> dict[str, float]:
    """The ``<name>_mm = <number>`` assignments of one ``.param`` card.

    A sigma whose value is **not** a plain numeric literal raises rather
    than being skipped (issue #5486): skipping it would scale its siblings
    and leave it at nominal -- a partially scaled run that
    ``mismatch_scale: 0`` no longer makes a sigma=0 control, and that nothing
    downstream flags, ``mismatch_params`` listing only what was written.
    """
    match = _PARAM_RE.match(line)
    if match is None:
        return {}
    out: dict[str, float] = {}
    for name, value in _ASSIGN_RE.findall(_strip_comment(match.group(1))):
        if not name.lower().endswith(SIGMA_SUFFIX):
            continue
        number = _spice_literal(value)
        if number is None:
            raise SimError(
                f"{field} cannot scale mismatch-sigma parameter {name!r}, "
                f"defined as {value.strip()} (not a plain numeric literal) in "
                f"{path} -- refusing rather than scaling only its siblings"
            )
        out[name] = number
    return out

"""Read a staged netlist in ngspice's include and library expansion order.

A staged model closure has its own reader, :mod:`klayout_tools.sim_staging_models`:
the engine expands only the library sections a deck selects (issue #10324).
"""

from __future__ import annotations

import os
import re
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, replace

from ._spice_text import SPICE_WS, spice_lib_section, spice_lib_tokens
from .sim_staging import (
    _LIB_RE,
    MAX_STAGED_BYTES,
    IncludeStagingError,
    StagedFile,
    _Pending,
    _read_source,
    _Stager,
    _unquote,
)
from .sim_staging_data import stage_data_files
from .sim_staging_directives import _MODE_BINARY, _MODE_LIBRARY
from .sim_staging_worker_libs import unverified_libraries


@dataclass
class _FileRead:
    item: _Pending
    label: str
    lines: list[str]
    decodable: bool
    raw_bytes: bytes
    changed: bool = False

    def rewrite(self, stager: _Stager, index: int) -> _Pending | None:
        raw_line = self.lines[index]
        body = raw_line.rstrip("\r\n")
        ending = raw_line[len(body) :]
        rewritten = stager._rewrite_line(body, self.item, index + 1, self.decodable)
        if rewritten is not None:
            self.lines[index] = rewritten + ending
            self.changed = True
        child = stager.inline_pending
        stager.inline_pending = None
        return child

    def staged(self, capture_bytes: bool) -> StagedFile:
        return StagedFile(
            staged_name=self.item.staged_name,
            label=self.label,
            content="".join(self.lines) if self.changed else None,
            local_path=None if self.changed else self.item.local_path,
            source_path=self.item.local_path,
            source_bytes=self.raw_bytes if capture_bytes else None,
        )


@dataclass
class _Library:
    frame: _FileRead
    index: int
    target: re.Match[str]
    target_index: int
    section: str
    library: str | None = None  # the library this card is expanded from

    def rewrite(self, stager: _Stager, spelling: str) -> None:
        stager._require_decodable(
            self.frame.item,
            self.index + 1,
            self.frame.decodable,
            f".lib {self.target.group()}",
        )
        pos = self.target_index
        line = self.frame.lines[pos]
        self.frame.lines[pos] = (
            line[: self.target.start()] + f'"{spelling}"' + line[self.target.end() :]
        )
        self.frame.changed = True


@dataclass(frozen=True)
class _SectionBoundary:
    name: str | None  # The section opened by .lib, or None for .endl.
    hidden_from: str | None = None  # The library whose lookup misses this header.


_Directive = _Library | _SectionBoundary


def _named_as_written(line: str, section: str) -> bool:
    """Whether ngspice finds ``section`` on a library's first line. It looks
    that one line up with its comment still on it and no ``+`` line joined,
    unlike later lines and included files, so only the name may follow
    ``.lib``."""
    words = line.split(None, 1)
    return len(words) == 2 and section == spice_lib_section(
        words[1].strip(SPICE_WS + "\"'")
    )


def _first_sections(
    directives: list[_Directive], library: str
) -> dict[str, list[_Library]]:
    """Index the first definition of each section ngspice finds in ``library``,
    including empty ones."""
    sections: dict[str, list[_Library]] = {}
    cards: list[_Library] | None = None
    for directive in directives:
        if isinstance(directive, _SectionBoundary):
            cards = None
            name = directive.name
            if name and name not in sections and directive.hidden_from != library:
                cards = sections[name] = []
        elif cards is not None:
            cards.append(directive)
    return sections


def _netlist_lib_tokens(
    stager: _Stager, frame: _FileRead, index: int
) -> list[tuple[int, re.Match[str]]]:
    if stager.local_libraries:
        return spice_lib_tokens(frame.lines, index)
    tokens = spice_lib_tokens([frame.lines[index]], 0)
    if len(tokens) < 2 and not stager.design_only:
        stager._refuse_split_lib(
            [_unquote(token.group()) for _, token in tokens],
            item=frame.item,
            index=index + 1,
            lines=frame.lines,
        )
    if not tokens:
        continued = spice_lib_tokens(frame.lines, index)
        if len(continued) == 2:
            return continued
    return [(index, token) for _, token in tokens]


def _scan(
    stager: _Stager,
    item: _Pending,
    label: str,
    frames: list[_FileRead],
    directives: list[_Directive],
) -> Iterator[_Pending]:
    text, decodable, raw_bytes = _read_source(item.local_path)
    stager.search.visit(item.search_origin, shipped=item.depth > 0)
    frame = _FileRead(item, label, text.splitlines(keepends=True), decodable, raw_bytes)
    frames.append(frame)
    # `frames[0]` is the request's netlist: a filesource data file resolves
    # beside it (sim_staging_data).
    stage_data_files(
        stager, frame, os.path.dirname(os.path.abspath(frames[0].item.local_path))
    )
    for index, line in enumerate(frame.lines):
        if _LIB_RE.match(line.rstrip("\r\n")):
            tokens = _netlist_lib_tokens(stager, frame, index)
            # ngspice joins `+` lines before it looks a section header up.
            header = spice_lib_tokens(frame.lines, index)
            if len(header) == 1:
                section = spice_lib_section(header[0][1].group())
                unseen = index == 0 and not _named_as_written(line, section)
                hidden_from = item.staged_name if unseen else None
                directives.append(_SectionBoundary(section, hidden_from))
            elif len(tokens) == 2:
                row, target = tokens[0]
                directives.append(
                    _Library(
                        frame,
                        index,
                        target,
                        row,
                        spice_lib_section(tokens[1][1].group()),
                    )
                )
            elif tokens and stager.local_libraries:
                raise IncludeStagingError(
                    f"netlist '{item.local_path}' line {index + 1}: "
                    "unsupported .lib directive"
                )
            continue
        if line.lstrip().lower().startswith(".endl"):
            directives.append(_SectionBoundary(None))
        child = frame.rewrite(stager, index)
        if child is not None:
            yield child
            stager.search.finish_include(child.search_origin)


def _scan_tree(
    stager: _Stager,
    item: _Pending,
    label: str,
    frames: list[_FileRead],
    includes: dict[str, list[_Directive]],
    library: str | None = None,
) -> list[_Directive]:
    """Splice each inline include's library directives into the caller in read order."""
    stager.search.library = library
    directives: list[_Directive] = []
    stack: list[tuple[str, Iterator[_Pending], list[_Directive]]] = [
        (item.staged_name, _scan(stager, item, label, frames, directives), directives)
    ]
    active = {item.staged_name}
    while stack:
        name, reader, entries = stack[-1]
        child = next(reader, None)
        if child is None:
            includes[name] = entries
            active.remove(name)
            stack.pop()
            if stack:
                stack[-1][2].extend(entries)
            continue
        if child.staged_name in includes:
            entries.extend(includes[child.staged_name])
        elif child.staged_name not in active:
            nested: list[_Directive] = []
            reader = _scan(
                stager, child, f"include {child.staged_name}", frames, nested
            )
            stack.append((child.staged_name, reader, nested))
            active.add(child.staged_name)
    return [
        replace(entry, library=library) if isinstance(entry, _Library) else entry
        for entry in directives
    ]


def _expand_libraries(
    stager: _Stager,
    frames: list[_FileRead],
    deferred: deque[_Library],
    includes: dict[str, list[_Directive]],
) -> None:
    # Keep each file's sections until their first selection. Popping a section
    # before its nested cards run also terminates recursive selections.
    remaining: dict[str, dict[str, list[_Library]]] = {}
    rewritten: set[tuple[str, int]] = set()
    while deferred:
        entry = deferred.popleft()
        item = entry.frame.item
        card = (item.staged_name, entry.index)
        stager.search.library = entry.library
        if card in rewritten:
            stager.search.expanded_before(
                item.staged_name, item.local_path, entry.index + 1
            )
            continue
        rewritten.add(card)
        target = _unquote(entry.target.group())
        with stager.search.card(item.local_path, entry.index + 1, include=False):
            path, worker_name = stager.netlist_library(target, item, entry.index + 1)
        if path is None:
            if worker_name is not None:
                entry.rewrite(stager, worker_name)
            continue
        stager.search.record(item.local_path, entry.index + 1, copy=item.staged_name)
        name = stager._read_include(
            item,
            path,
            mode=_MODE_LIBRARY,
            where=f"library in '{item.local_path}' line {entry.index + 1}",
            written=os.path.realpath(path),
        )
        entry.rewrite(stager, name)
        child = stager.inline_pending
        stager.inline_pending = None
        if child is not None:
            directives = _scan_tree(
                stager, child, f"library {name}", frames, includes, child.search_origin
            )
            remaining[name] = _first_sections(directives, name)
        deferred.extendleft(reversed(remaining[name].pop(entry.section, [])))


def read_files(stager: _Stager, item: _Pending, *, label: str) -> StagedFile:
    """Read the initial file, all its inline includes, then its libraries.

    Library expansion itself reads a library's includes before processing its
    nested library directives. The explicit iterator stack also supports deep
    local closures without consuming Python call stack frames.
    """
    if item.mode == _MODE_BINARY:
        staged = StagedFile(
            staged_name=item.staged_name,
            label=label,
            local_path=item.local_path,
            source_path=item.local_path,
        )
        stager.read.append((item.depth, len(stager.read), item, staged))
        return staged

    frames: list[_FileRead] = []
    includes: dict[str, list[_Directive]] = {}
    directives = _scan_tree(stager, item, label, frames, includes)
    deferred = deque(card for card in directives if isinstance(card, _Library))
    # The deck is read: a corner's library cards resolve against what the
    # deck's own reads reached, before any library is expanded (#10324).
    stager.search.finish_include(item.search_origin)
    stager.inline_dirs = list(stager.search.dirs)
    _expand_libraries(stager, frames, deferred, includes)

    if not (stager.design_only or stager.local_libraries):
        # Inspect the bytes the worker will receive. Changing discovery order or
        # rewrites here would invalidate receipts and shard maps from older clients.
        stager.worker_libraries = unverified_libraries(
            item.staged_name,
            {frame.item.staged_name: frame.lines for frame in frames},
            MAX_STAGED_BYTES,
            ngspice_init=stager.ngspice_init,
            keyed_includes={
                t for kind, t, _ in stager.host_directives if kind == "include"
            },
        )
    files = [frame.staged(stager.capture_bytes) for frame in frames]
    for frame, staged in zip(frames, files, strict=True):
        stager.read.append((frame.item.depth, len(stager.read), frame.item, staged))
    return files[0]

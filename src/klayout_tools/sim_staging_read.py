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

from ._spice_text import spice_lib_tokens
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
    scope: str | None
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


def _in_scope(entries: list[_Library], scope: str | None) -> Iterator[_Library]:
    """A file included from inside a section carries its own top-level
    library cards into that section."""
    for entry in entries:
        if scope and entry.scope is None:
            yield replace(entry, scope=scope)
        else:
            yield entry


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
    deferred: list[_Library],
) -> Iterator[tuple[_Pending, str | None]]:
    scope = None
    text, decodable, raw_bytes = _read_source(item.local_path)
    stager.search.visit(item.search_origin, shipped=item.depth > 0)
    frame = _FileRead(item, label, text.splitlines(keepends=True), decodable, raw_bytes)
    frames.append(frame)
    for index, line in enumerate(frame.lines):
        if _LIB_RE.match(line.rstrip("\r\n")):
            tokens = _netlist_lib_tokens(stager, frame, index)
            if len(tokens) == 1:
                scope = tokens[0][1].group().lower()
            elif len(tokens) == 2:
                row, target = tokens[0]
                deferred.append(
                    _Library(
                        frame,
                        index,
                        scope,
                        target,
                        row,
                        tokens[1][1].group().lower(),
                    )
                )
            elif tokens and stager.local_libraries:
                raise IncludeStagingError(
                    f"netlist '{item.local_path}' line {index + 1}: "
                    "unsupported .lib directive"
                )
            continue
        if line.lstrip().lower().startswith(".endl"):
            scope = None
        child = frame.rewrite(stager, index)
        if child is not None:
            yield child, scope
            stager.search.finish_include(child.search_origin)


def _scan_tree(
    stager: _Stager,
    item: _Pending,
    label: str,
    frames: list[_FileRead],
    includes: dict[str, list[_Library]],
    library: str | None = None,
) -> list[_Library]:
    """Read inline includes depth-first, inheriting the section at each call site."""
    stager.search.library = library
    deferred: list[_Library] = []
    stack: list[
        tuple[str, Iterator[tuple[_Pending, str | None]], list[_Library], str | None]
    ] = [
        (item.staged_name, _scan(stager, item, label, frames, deferred), deferred, None)
    ]
    active = {item.staged_name}
    while stack:
        name, reader, entries, parent_scope = stack[-1]
        found = next(reader, None)
        if found is None:
            includes[name] = entries
            active.remove(name)
            stack.pop()
            if stack:
                stack[-1][2].extend(_in_scope(entries, parent_scope))
            continue
        child, scope = found
        if child.staged_name in includes:
            entries.extend(_in_scope(includes[child.staged_name], scope))
        elif child.staged_name not in active:
            nested: list[_Library] = []
            reader = _scan(
                stager, child, f"include {child.staged_name}", frames, nested
            )
            stack.append((child.staged_name, reader, nested, scope))
            active.add(child.staged_name)
    return [replace(entry, library=library) for entry in deferred]


def _expand_libraries(
    stager: _Stager,
    frames: list[_FileRead],
    deferred: deque[_Library],
    includes: dict[str, list[_Library]],
) -> None:
    # A library is read once, but different sections can request different
    # nested libraries. Inline includes were already read in textual order.
    by_file: dict[str, list[_Library]] = {}
    expanded: set[tuple[str, str]] = set()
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
            by_file[name] = _scan_tree(
                stager, child, f"library {name}", frames, includes, child.search_origin
            )
        selection = (name, entry.section)
        if selection not in expanded:
            expanded.add(selection)
            deferred.extendleft(
                nested
                for nested in reversed(by_file[name])
                if nested.scope == entry.section
            )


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
    includes: dict[str, list[_Library]] = {}
    deferred = deque(_scan_tree(stager, item, label, frames, includes))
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

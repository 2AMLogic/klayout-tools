"""Read a staged closure in ngspice's include and library expansion order."""

from __future__ import annotations

import os
import re
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

from ._spice_text import spice_lib_tokens
from .sim_staging import (
    _LIB_RE,
    _MODE_MODEL,
    _MODE_NETLIST,
    IncludeStagingError,
    StagedFile,
    _Pending,
    _read_source,
    _Stager,
    _unquote,
)
from .sim_staging_directives import _MODE_BINARY, _MODE_LIBRARY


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
        rewritten = stager._rewrite_line(
            body, self.item, index + 1, self.decodable, lines=self.lines
        )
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


_Deferred = tuple[_FileRead, int, str | None] | _Library


def _in_scope(entries: list[_Deferred], scope: str | None) -> Iterator[_Deferred]:
    for entry in entries:
        if scope and isinstance(entry, _Library) and entry.scope is None:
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
    deferred: list[_Deferred],
) -> Iterator[tuple[_Pending, str | None]]:
    scope = None
    text, decodable, raw_bytes = _read_source(item.local_path)
    stager.search.visit(item.search_origin, shipped=item.depth > 0)
    frame = _FileRead(item, label, text.splitlines(keepends=True), decodable, raw_bytes)
    frames.append(frame)
    for index, line in enumerate(frame.lines):
        if _LIB_RE.match(line.rstrip("\r\n")):
            if item.mode == _MODE_MODEL:
                deferred.append((frame, index, None))
            else:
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
    includes: dict[str, list[_Deferred]],
    library: str | None,
) -> list[_Deferred]:
    """Read inline includes depth-first, inheriting the section at each call site.

    ``library`` is the search origin when a ``.lib`` card reads ``item``."""
    stager.search.library = library
    deferred: list[_Deferred] = []
    stack: list[
        tuple[str, Iterator[tuple[_Pending, str | None]], list[_Deferred], str | None]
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
            nested: list[_Deferred] = []
            kind = "model" if child.mode == _MODE_MODEL else "include"
            reader = _scan(stager, child, f"{kind} {child.staged_name}", frames, nested)
            stack.append((child.staged_name, reader, nested, scope))
            active.add(child.staged_name)
    return [
        replace(entry, library=library)
        if isinstance(entry, _Library)
        else (*entry[:2], library)
        for entry in deferred
    ]


def _expand_libraries(
    stager: _Stager,
    frames: list[_FileRead],
    deferred: deque[_Deferred],
    includes: dict[str, list[_Deferred]],
) -> None:
    # A library is read once, but different sections can request different
    # nested libraries. Inline includes were already read in textual order.
    by_file: dict[str, list[_Deferred]] = {}
    expanded: set[tuple[str, str]] = set()
    rewritten: set[tuple[str, int]] = set()
    while deferred:
        entry = deferred.popleft()
        if not isinstance(entry, _Library):
            frame, index, stager.search.library = entry
            if stager.search.expanded_before(
                frame.item.staged_name, frame.item.local_path, index + 1
            ):
                continue
            child = frame.rewrite(stager, index)
            if child is not None:
                nested = _scan_tree(
                    stager,
                    child,
                    f"model {child.staged_name}",
                    frames,
                    includes,
                    child.search_origin,
                )
                deferred.extendleft(reversed(nested))
            continue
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
                if isinstance(nested, _Library) and nested.scope == entry.section
            )


def read_files(
    stager: _Stager,
    item: _Pending,
    *,
    label: str,
    after_includes: Callable[[], None] | None = None,
) -> StagedFile:
    """Read the initial file, all its inline includes, then its libraries.
    ``after_includes`` runs between the two, where the deck reads the files
    that follow this one.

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
    includes: dict[str, list[_Deferred]] = stager.deferred
    # The corner deck reads these two with `.include`, other models with `.lib`.
    included = item.mode == _MODE_NETLIST or item.field == "models.param_file"
    library = None if included else item.search_origin
    deferred = deque(_scan_tree(stager, item, label, frames, includes, library))
    if item.mode == _MODE_NETLIST:
        # The generated corner deck includes the request netlist.
        stager.search.finish_include(item.search_origin)
    if after_includes is not None:
        after_includes()
    _expand_libraries(stager, frames, deferred, includes)

    files = [frame.staged(stager.capture_bytes) for frame in frames]
    for frame, staged in zip(frames, files, strict=True):
        stager.read.append((frame.item.depth, len(stager.read), frame.item, staged))
    return files[0]

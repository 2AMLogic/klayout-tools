"""Read a staged closure in ngspice's include and library expansion order."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass

from .sim_staging import (
    _LIB_RE,
    _MODE_BINARY,
    _MODE_MODEL,
    StagedFile,
    _Pending,
    _read_source,
    _Stager,
)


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


def _scan(
    stager: _Stager,
    item: _Pending,
    label: str,
    frames: list[_FileRead],
    deferred: list[tuple[_FileRead, int]],
) -> Iterator[_Pending]:
    stager.search.visit(item.local_path)
    text, decodable, raw_bytes = _read_source(item.local_path)
    frame = _FileRead(item, label, text.splitlines(keepends=True), decodable, raw_bytes)
    frames.append(frame)
    for index, line in enumerate(frame.lines):
        if item.mode == _MODE_MODEL and _LIB_RE.match(line.rstrip("\r\n")):
            deferred.append((frame, index))
            continue
        child = frame.rewrite(stager, index)
        if child is not None:
            yield child


def _scan_tree(
    stager: _Stager, item: _Pending, label: str, frames: list[_FileRead]
) -> list[tuple[_FileRead, int]]:
    """Read inline includes depth-first, saving library directives for later."""
    deferred: list[tuple[_FileRead, int]] = []
    stack = [_scan(stager, item, label, frames, deferred)]
    while stack:
        child = next(stack[-1], None)
        if child is None:
            stack.pop()
        else:
            kind = "model" if child.mode == _MODE_MODEL else "include"
            stack.append(
                _scan(stager, child, f"{kind} {child.staged_name}", frames, deferred)
            )
    return deferred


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
    deferred = deque(_scan_tree(stager, item, label, frames))
    while deferred:
        frame, index = deferred.popleft()
        child = frame.rewrite(stager, index)
        if child is not None:
            nested = _scan_tree(stager, child, f"model {child.staged_name}", frames)
            deferred.extendleft(reversed(nested))

    files = [frame.staged(stager.capture_bytes) for frame in frames]
    for frame, staged in zip(frames, files, strict=True):
        stager.read.append((frame.item.depth, len(stager.read), frame.item, staged))
    return files[0]

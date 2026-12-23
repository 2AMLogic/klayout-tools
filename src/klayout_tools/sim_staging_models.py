"""Stage the request's model inputs as the engine expands them, one corner at
a time (issues #2668, #10324).

A deck's ``.lib <file> <section>`` card reads the library only when that
section is expanded, so a relative dependency resolves against the
directories *that corner* read before it -- never against a directory an
unselected section, or another corner, happens to reach. :class:`_ModelClosure`
walks each corner's selection in that order and rewrites each directive the
first time a corner meets it; a later corner that meets the same directive
must resolve it to the same file, or staging refuses the selection by name.
Whatever no corner selects is read last, so the whole closure still ships.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

from ._provenance import sha256_file_required
from .sim_netlist_includes import IncludeSearchPath, _split_include_target
from .sim_staging import (
    _LIB_RE,
    StagedFile,
    StagedModelAsset,
    StagedNetlist,
    StagedSimJob,
    _collect_model_roots,
    _ModelRoot,
    _osdi_forward_order,
    _Pending,
    _read_source,
    _rewrite_worker_request,
    _Stager,
    staged_input_sha256,
)
from .sim_staging_directives import (
    _INCLUDE_RE,
    _MODE_BINARY,
    _MODE_MODEL,
    ModelStagingError,
    _ModelHit,
)
from .sim_staging_read import _Card, _FileRead


def stage_model_closure(
    stager: _Stager,
    netlist: StagedNetlist,
    request: dict[str, Any],
    request_dir: str,
) -> StagedSimJob:
    """Stage the request's declared model inputs and their closure, each
    dependency resolved in the corner that reads it, and return the job:
    the staged files, their provenance and the worker request with every
    reference rewritten to a staged name."""
    roots = _collect_model_roots(request, request_dir)
    lib_names: dict[str, str] = {}
    staged_osdi: list[str] = []
    root_by_name: dict[str, _ModelRoot] = {}
    declared: list[tuple[_ModelRoot, str]] = []
    for root in roots:
        mode = _MODE_BINARY if root.kind == "osdi" else _MODE_MODEL
        name = stager.stage(
            root.path, mode=mode, field=root.field, where=f"declared by {root.field}"
        )
        root_by_name.setdefault(name, root)
        declared.append((root, name))
        if root.kind == "osdi":
            staged_osdi.append(name)
        else:
            lib_names[root.ref] = name
    # The roots stay queued: a library read takes its own off the queue as
    # it goes, exactly as a dependency does (`_Stager.dequeue`).
    queued = {item.staged_name: item for item in stager.pending}
    libraries = {
        root.ref: queued[name] for root, name in declared if root.kind != "osdi"
    }
    _read_libraries(
        stager, list(libraries.values()), libraries, model_selections(request)
    )
    for item in stager.drain():  # the binaries, after the text closure
        stager.process(item, label=f"model {item.staged_name}")

    model_files: list[StagedFile] = []
    assets: list[StagedModelAsset] = []
    for _, _, item, file in sorted(stager.read):
        owner = root_by_name.get(item.staged_name)
        model_files.append(file)
        assets.append(
            StagedModelAsset(
                name=item.staged_name,
                field=item.field,
                kind=owner.kind if owner is not None else "dependency",
                source_path=item.local_path,
                sha256=staged_input_sha256(file.content, file.local_path),
                rewritten=file.content is not None,
                source_sha256=sha256_file_required(item.local_path),
            )
        )
    osdi_names = _osdi_forward_order(request, request_dir, staged_osdi)
    worker = _rewrite_worker_request(request, lib_names, osdi_names)
    return StagedSimJob(
        netlist=netlist,
        request=worker,
        model_files=tuple(model_files),
        model_assets=tuple(assets),
    )


def _scan_model(stager: _Stager, item: _Pending, frames: list[_FileRead]) -> _FileRead:
    """Parse one model file. Each directive's section and written target
    are recorded here; the dependency itself is resolved when a corner first
    meets that section."""
    text, decodable, raw_bytes = _read_source(item.local_path)
    frame = _FileRead(
        item,
        f"model {item.staged_name}",
        text.splitlines(keepends=True),
        decodable,
        raw_bytes,
    )
    frames.append(frame)
    scope = None
    for index, line in enumerate(frame.lines):
        body = line.rstrip("\r\n")
        if _LIB_RE.match(body) is not None:
            tokens = stager._lib_card(body, item, index + 1, lines=frame.lines)[2]
            if len(tokens) == 1:
                scope = tokens[0].lower()
                continue
            frame.cards[index] = _Card("lib", scope, tokens[0], tokens[1].lower())
        elif line.lstrip().lower().startswith(".endl"):
            scope = None
        elif _INCLUDE_RE.match(body) is not None:
            match, _ = stager._include_card(body, item, index + 1)
            assert match is not None  # a model `.include` naming no file was refused
            frame.cards[index] = _Card(
                "include", scope, _split_include_target(match)[1]
            )
    return frame


def _scopes(frame: _FileRead) -> list[str | None]:
    """A model file's sections in textual order of first appearance; a
    directive outside every section belongs to the ``None`` scope."""
    scopes: list[str | None] = []
    for card in frame.cards.values():
        if card.scope not in scopes:
            scopes.append(card.scope)
    return scopes


def _process_cards(entry: Any, default: str | None) -> list[tuple[str | None, str]]:
    """``(library ref, section)`` per ``.lib`` card a process entry's deck
    carries, in declaration order: a bare string is one section of
    ``models.lib``; a bundle names each section, optionally against its own
    library (issue #2522). A fleet shard's wire entry (``_explicit_points[]``)
    carries those libraries in ``process_section_libs``."""
    if isinstance(entry, str):
        return [(None, entry)]
    if not isinstance(entry, dict):
        return []
    sections = entry.get("sections")
    libs: Any = []
    if sections is None:
        sections = entry.get("process_sections")
        if sections is None:
            return _process_cards(entry.get("process"), default)
        libs = entry.get("process_section_libs") or []
    cards = []
    for index, section in enumerate(sections if isinstance(sections, list) else []):
        lib = None
        if isinstance(section, dict):
            lib, section = section.get("lib"), section.get("section")
        elif index < len(libs):
            lib = libs[index]
        if isinstance(section, str) and section:
            cards.append((lib if isinstance(lib, str) and lib else None, section))
    return cards


def model_selections(request: dict[str, Any]) -> list[list[tuple[str, str | None]]]:
    """For every corner of ``request``, the ``.lib <file> <section>`` cards
    its deck carries, in deck order, as ``(library as declared, section)``
    with ``models.param_file`` (the deck's own ``.include``) leading: what
    the engine expands for that corner. Identical corners appear once, in
    declaration order; a request without a process axis has none."""
    models = request.get("models") or {}
    default = models.get("lib")
    param_file = models.get("param_file")
    lead: list[tuple[str, str | None]] = [(param_file, None)] if param_file else []
    explicit = request.get("_explicit_points")
    corners = request.get("corners") or {}
    entries = (
        explicit
        if isinstance(explicit, list)
        else [
            *(corners.get("process") or []),
            *(
                unit.get("process")
                for unit in corners.get("units") or []
                if isinstance(unit, dict)
            ),
        ]
    )
    selections: list[list[tuple[str, str | None]]] = []
    for entry in entries:
        cards: list[tuple[str, str | None]] = list(lead)
        for lib, section in _process_cards(entry, default):
            ref = lib or default
            if ref:
                cards.append((ref, section.lower()))
        if len(cards) > len(lead) and cards not in selections:
            selections.append(cards)
    return selections


def _read_libraries(
    stager: _Stager,
    roots: list[_Pending],
    libraries: dict[str, _Pending],
    selections: list[list[tuple[str, str | None]]],
) -> None:
    """Record the closure's text files in ``stager.read``, corner by corner.

    ``roots`` are the staged text inputs in declared order, ``libraries``
    maps a declared library reference to its staged file and ``selections``
    is :func:`model_selections` for the request.
    """
    frames: list[_FileRead] = []
    _ModelClosure(stager, frames, stager.inline_dirs).read(roots, libraries, selections)
    for frame in frames:
        staged = frame.staged(stager.capture_bytes)
        stager.read.append((frame.item.depth, len(stager.read), frame.item, staged))


class _ModelClosure:
    """Read a staged model closure as the engine expands it, one corner at a
    time (issue #10324).

    A deck's ``.lib <file> <section>`` card reads the library when that
    section is expanded -- the file, then its inline includes inside the
    section, then the section's nested cards, each before the next -- so a
    relative target is resolved against the directories read *before* it on
    that walk. A section no corner selects, or another corner, must not add
    a directory ahead of it: every corner starts from the directories the
    deck's own reads reached. Each directive is rewritten the first time a
    corner meets it; a later corner that meets it again must resolve it to
    the same file, or the one staged copy cannot stand for both. Whatever no
    corner selects is read last, so the whole closure still ships.
    """

    def __init__(
        self, stager: _Stager, frames: list[_FileRead], seed: list[str]
    ) -> None:
        self.stager = stager
        self.frames = frames
        self.by_name: dict[str, _FileRead] = {}
        self.seed = list(seed)
        self.dirs = list(seed)
        self.met: set[tuple[str, str | None]] = set()
        self.context: set[tuple[str, str | None]] = set()
        self.checking = True
        self.selecting = ""

    def read(
        self,
        roots: list[_Pending],
        libraries: dict[str, _Pending],
        selections: list[list[tuple[str, str | None]]],
    ) -> None:
        for cards in selections:
            self._begin(set())
            for ref, section in cards:
                self._select(self._file(libraries[ref]), section)
            self.met |= self.context
            for directory in self.stager.search.dirs:
                if directory not in self.dirs:
                    self.dirs.append(directory)
        self._rest(roots)

    def _begin(self, done: set[tuple[str, str | None]]) -> None:
        """Start a walk with its own search list: a corner's starts from the
        deck's reads and has nothing expanded yet; the last one starts from
        every directory any corner reached and skips what they met."""
        self.stager.search = IncludeSearchPath()
        self.stager.search.dirs = list(self.dirs if done else self.seed)
        self.context = set(done)

    def _file(self, item: _Pending) -> _FileRead:
        """The parsed frame of a staged model file, read on first use."""
        frame = self.by_name.get(item.staged_name)
        if frame is None:
            self.stager.dequeue(item.staged_name)
            frame = _scan_model(self.stager, item, self.frames)
            self.by_name[item.staged_name] = frame
        return frame

    def _select(self, frame: _FileRead, section: str | None) -> None:
        """Expand the deck's ``.lib <frame> <section>`` card: the library,
        then each nested card it meets, depth-first."""
        self.selecting = (
            f"'{frame.item.local_path}' is included by the deck"
            if section is None
            else f"section {section!r} of library '{frame.item.local_path}' is selected"
        )
        stack: list[tuple[_FileRead, list[tuple[_FileRead, int]]]] = []
        self._push(stack, frame, section)
        while stack:
            carrier, cards = stack[-1]
            if not cards:
                stack.pop()
                continue
            line, index = cards.pop(0)
            library = self._dependency(line, index, "`.lib`")
            self._push(stack, library, line.cards[index].section)

    def _push(
        self,
        stack: list[tuple[_FileRead, list[tuple[_FileRead, int]]]],
        frame: _FileRead,
        section: str | None,
    ) -> None:
        key = (frame.item.staged_name, section)
        if key not in self.context:
            self.context.add(key)
            stack.append((frame, self._read(frame, section, inherited=False)))

    def _read(
        self, frame: _FileRead, scope: str | None, *, inherited: bool
    ) -> list[tuple[_FileRead, int]]:
        """The engine reads ``frame`` under ``scope``: its directory joins
        the search list, each include line in scope is read the same way,
        and the ``.lib <file> <section>`` cards in scope come back in
        textual order. A file included from a section carries its top-level
        lines into it (``inherited``); a library read through a section
        contributes that section alone."""
        self.stager.search.visit(frame.item.local_path)
        cards: list[tuple[_FileRead, int]] = []
        active = {frame.item.staged_name}
        stack = [(frame, self._lines(frame, scope, inherited))]
        while stack:
            current, lines = stack[-1]
            found = next(lines, None)
            if found is None:
                stack.pop()
                active.remove(current.item.staged_name)
                continue
            index, card = found
            if card.kind == "lib":
                cards.append((current, index))
                continue
            child = self._dependency(current, index, "`.include`")
            if child.item.staged_name in active:
                continue  # an include cycle: the file is not re-entered
            active.add(child.item.staged_name)
            self.stager.search.visit(child.item.local_path)
            stack.append((child, self._lines(child, scope, True)))
        return cards

    @staticmethod
    def _lines(
        frame: _FileRead, scope: str | None, inherited: bool
    ) -> Iterator[tuple[int, _Card]]:
        for index, card in frame.cards.items():
            if card.scope == scope or (inherited and card.scope is None):
                yield index, card

    def _dependency(self, carrier: _FileRead, index: int, directive: str) -> _FileRead:
        """The file the directive on line ``index`` of ``carrier`` names
        here: rewritten the first time a corner meets it, re-checked after."""
        hit = carrier.hits.get(index)
        if hit is not None:
            if self.checking:
                self._verify(carrier, index, hit, directive)
            return self.by_name[hit.staged]
        pending = carrier.rewrite(self.stager, index)
        if pending is not None:
            return self._file(pending)
        return self.by_name[carrier.hits[index].staged]

    def _verify(
        self, carrier: _FileRead, index: int, hit: _ModelHit, directive: str
    ) -> None:
        """A line an earlier corner rewrote must name the same file in this
        corner too: the one staged copy of its carrier reads both."""
        now = self.stager._model_target_path(hit.target, carrier.item)
        if os.path.realpath(now) == os.path.realpath(hit.resolved):
            return
        raise ModelStagingError(
            f"{carrier.item.field}: {directive} {hit.target!r} in "
            f"'{carrier.item.local_path}' line {index + 1} resolves to '{now}' "
            f"when {self.selecting}, but an earlier selection staged it as "
            f"'{hit.resolved}' -- one staged copy of the file cannot read "
            "both. Name the dependency so it resolves the same way from every "
            "selected section (an absolute path, or a file that exists in only "
            "one searched directory), or stage the sections in separate requests"
        )

    def _rest(self, roots: list[_Pending]) -> None:
        """Read what no corner selects, so the whole closure still ships.
        Nothing here can move a corner's resolution: every directive a deck
        meets was resolved in its own corner, and a line already rewritten
        is left alone."""
        self._begin(self.met)
        self.checking = False
        seen: set[str] = set()
        stack: list[_FileRead] = []
        for frame in [*(self._file(item) for item in roots), *self.frames]:
            if frame.item.staged_name not in seen:
                seen.add(frame.item.staged_name)
                stack.append(frame)
        stack.reverse()
        while stack:
            frame = stack.pop()
            first = len(self.frames)
            for scope in _scopes(frame):
                self._select(frame, scope)
            stack.extend(reversed(self.frames[first:]))

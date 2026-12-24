"""Stage the complete model closure for a request (issues #2668, #10324).

For each corner, ngspice reads all inline includes in a library before
expanding nested library cards in the selected section. It opens a library by
its real path and an inline include by its written path. Corners share a staged
copy only when that copy preserves each selected circuit.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ._provenance import sha256_file_required
from .sim_netlist_includes import _split_include_target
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
)
from .sim_staging_read import _FileRead
from .sim_staging_shadow import refuse_shadowed_libraries


def stage_model_closure(
    stager: _Stager,
    netlist: StagedNetlist,
    request: dict[str, Any],
    request_dir: str,
) -> StagedSimJob:
    """Stage the declared model inputs and their closure, each dependency
    resolved in the corner that reads it, and return the job: the staged files,
    their provenance and the worker request rewritten to the staged names."""
    roots = _collect_model_roots(request, request_dir)
    lib_names: dict[str, str] = {}
    staged_osdi: list[str] = []
    root_by_name: dict[str, _ModelRoot] = {}
    for root in roots:
        mode = _MODE_BINARY if root.kind == "osdi" else _MODE_MODEL
        name = stager.stage(
            root.path, mode=mode, field=root.field, where=f"declared by {root.field}"
        )
        root_by_name.setdefault(name, root)
        if root.kind == "osdi":
            staged_osdi.append(name)
        else:
            lib_names[root.ref] = name
    frames: list[_ModelFile] = []
    _ModelClosure(stager, frames).read(lib_names, model_selections(request))
    for frame in frames:
        staged = frame.staged(stager.capture_bytes)
        stager.read.append((frame.item.depth, len(stager.read), frame.item, staged))
    for item in stager.drain():  # the binaries, after the text closure
        stager.process(item, label=f"model {item.staged_name}")
    refuse_shadowed_libraries(netlist, request, roots, stager.roots)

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


@dataclass(frozen=True)
class _Use:
    """A file one corner read at a directive, and the ``section`` it was still
    looking for there (``None`` once found). ``inside`` marks a directive whose
    text belongs to the selected section; any other include matters only if its
    file defines ``section``."""

    name: str
    section: str | None
    inside: bool


@dataclass
class _Card:
    """An original directive, its staged spelling and the scope that uses it."""

    scope: str | None
    target: str
    prefix: str
    suffix: str
    section: str | None = None  # file-bearing .lib card, otherwise .include
    staged: str | None = None
    uses: dict[_Use, str] = field(default_factory=dict)  # each with its selection


@dataclass
class _ModelFile(_FileRead):
    cards: dict[int, _Card] = field(default_factory=dict)
    sections: dict[str | None, int] = field(default_factory=dict)  # first lines
    left_open: bool = False  # its last section continues in the including file


def _scan_model(
    stager: _Stager, item: _Pending, frames: list[_ModelFile]
) -> _ModelFile:
    """Parse original directives once, retaining their targets across corners."""
    text, decodable, raw_bytes = _read_source(item.local_path)
    frame = _ModelFile(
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
            prefix, comment, tokens = stager._lib_card(
                body, item, index + 1, lines=frame.lines
            )
            if len(tokens) == 1:
                scope = tokens[0].lower()
                frame.sections.setdefault(scope, index)
                continue
            frame.cards[index] = _Card(
                scope,
                tokens[0],
                prefix + " ",
                " " + tokens[1] + comment + line[len(body) :],
                tokens[1].lower(),
            )
        elif line.lstrip().lower().startswith(".endl"):
            scope = None
        elif _INCLUDE_RE.match(body) is not None:
            match, comment = stager._include_card(body, item, index + 1)
            assert match is not None  # a model `.include` naming no file was refused
            frame.cards[index] = _Card(
                scope,
                _split_include_target(match)[1],
                match.group("lead"),
                match.group("tail") + comment + line[len(body) :],
            )
    frame.left_open = scope is not None
    return frame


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


class _ModelClosure:
    """Resolve selected circuits independently, then stage remaining library cards."""

    def __init__(self, stager: _Stager, frames: list[_ModelFile]) -> None:
        self.stager = stager
        self.frames = frames
        self.by_name: dict[str, _ModelFile] = {}
        self.dirs = list(stager.inline_dirs)
        self.last_include: str | None = None
        self.met: set[tuple[str, str | None]] = set()
        self.context: set[tuple[str, str | None]] = set()
        self.checking = True
        self.selecting = ""

    def read(
        self,
        libraries: dict[str, str],
        selections: list[list[tuple[str, str | None]]],
    ) -> None:
        for cards in selections:
            self._begin(set())
            if cards[0][1] is None:  # the parameter file precedes the netlist
                self._select(self._file(libraries[cards[0][0]]), None)
                cards = cards[1:]
            # At the first library expansion, the deck's netlist include has returned.
            self.last_include = next(iter(self.stager.inline_dirs), None)
            for ref, section in cards:
                self._select(self._file(libraries[ref]), section)
            self.met |= self.context
            for directory in self.search_dirs:
                if directory not in self.dirs:
                    self.dirs.append(directory)
        for frame in self.frames:
            for index, card in frame.cards.items():
                if card.uses:
                    self._bind(frame, index, self._shared_copy(frame, index))
        self._rest(libraries)

    def _begin(self, done: set[tuple[str, str | None]]) -> None:
        """Start a walk with its own search list: a corner's starts from the
        deck's reads and has nothing expanded yet; the last one starts from
        every directory any corner reached and skips what they met."""
        self.last_include = None
        self.search_dirs = list(self.dirs if done else self.stager.inline_dirs)
        self.context = set(done)

    def _visit(self, path: str, section: str | None) -> str:
        # A .lib opens its real file, an inline include keeps the spelling it used.
        opened = os.path.realpath(path) if section is not None else path
        directory = os.path.dirname(opened)
        if directory not in self.search_dirs:
            self.search_dirs.append(directory)
        return opened

    def _file(self, name: str) -> _ModelFile:
        """Parse a staged file the first time any corner reads it."""
        if name not in self.by_name:
            item = self.stager.dequeue(name)
            assert item is not None  # stage() queued the first read
            self.by_name[name] = _scan_model(self.stager, item, self.frames)
        return self.by_name[name]

    def _select(self, frame: _ModelFile, section: str | None) -> None:
        """Expand the deck's ``.lib <frame> <section>`` card: the library,
        then each nested card it meets, depth-first."""
        path = self._visit(frame.item.local_path, section)
        self.selecting = (
            f"'{frame.item.local_path}' is included by the deck"
            if section is None
            else f"section {section!r} of library '{frame.item.local_path}' is selected"
        )
        stack: list[tuple[str, list[tuple[_ModelFile, int]]]] = []
        self._push(stack, frame, path, section)
        while stack:
            origin, cards = stack[-1]
            if not cards:
                stack.pop()
                continue
            line, index = cards.pop(0)
            wanted = line.cards[index].section
            library, path = self._dependency(line, index, wanted, origin, inside=True)
            self._push(stack, library, path, wanted)

    def _push(
        self,
        stack: list[tuple[str, list[tuple[_ModelFile, int]]]],
        frame: _ModelFile,
        path: str,
        section: str | None,
    ) -> None:
        key = (frame.item.staged_name, section)
        if key not in self.context:
            self.context.add(key)
            stack.append((path, self._read(frame, path, section)))

    def _read(
        self, frame: _ModelFile, path: str, section: str | None
    ) -> list[tuple[_ModelFile, int]]:
        """Read every inline include depth-first, in textual order. An included
        file inherits its caller's scope. Only library cards in the selected
        scope expand after the inline reads finish."""
        cards: list[tuple[_ModelFile, int]] = []
        left_open = defined = False
        active = {frame.item.staged_name}
        stack: list[tuple[_ModelFile, str, Iterator[tuple[int, _Card]], str | None]] = [
            (frame, path, iter(frame.cards.items()), None)
        ]
        while stack:
            current, origin, lines, parent_scope = stack[-1]
            found = next(lines, None)
            if found is None:
                stack.pop()
                if stack or section is None:
                    self.last_include = os.path.dirname(origin)
                active.remove(current.item.staged_name)
                left_open = left_open or current.left_open
                defined = defined or section in current.sections
                continue
            index, card = found
            scope = parent_scope or card.scope
            if card.section is not None:
                if scope == section:
                    cards.append((current, index))
                continue
            # After a file that leaves its section open, any include may be in it.
            inside = scope == section or left_open
            # The engine takes the first definition of a section it finds.
            defined = defined or current.sections.get(section, index) < index
            wanted = None if defined else section
            child, opened = self._dependency(
                current, index, wanted, origin, inside=inside
            )
            if child.item.staged_name not in active:
                active.add(child.item.staged_name)
                stack.append((child, opened, iter(child.cards.items()), scope))
        return cards

    def _dependency(
        self,
        carrier: _ModelFile,
        index: int,
        section: str | None,
        origin: str,
        *,
        inside: bool,
    ) -> tuple[_ModelFile, str]:
        """Walk the file this corner actually reads. A corner's use is recorded,
        and :meth:`read` picks the staged copy once every corner is known."""
        card = carrier.cards[index]
        if not self.checking and card.staged is not None:
            child = self.by_name[card.staged]
            return child, self._visit(child.item.local_path, card.section)
        item = carrier.item
        directive = "`.lib`" if card.section is not None else "`.include`"
        path = self.stager._resolve_model_target(
            card.target,
            item=item,
            index=index + 1,
            directive=directive,
            directories=self.search_dirs,
            origin=origin,
            last_include=self.last_include if card.section is None else None,
        )
        self.stager._require_decodable(item, index + 1, carrier.decodable)
        name = self.stager.stage(
            path,
            mode=_MODE_MODEL,
            field=item.field,
            depth=item.depth + 1,
            where=f"{directive} in '{item.local_path}' line {index + 1}",
        )
        if self.checking:
            card.uses.setdefault(_Use(name, section, inside), self.selecting)
        else:
            self._bind(carrier, index, name)
        return self._file(name), self._visit(path, card.section)

    @staticmethod
    def _bind(carrier: _ModelFile, index: int, name: str) -> None:
        card = carrier.cards[index]
        card.staged = name
        carrier.lines[index] = f'{card.prefix}"{name}"{card.suffix}'
        carrier.changed = True

    def _shared_copy(self, carrier: _ModelFile, index: int) -> str:
        """The first file read at this directive that gives every corner its
        own circuit, or a refusal naming the first corner none can serve."""
        card = carrier.cards[index]
        uses = list(card.uses)
        chosen = uses[0].name
        for count, use in enumerate(uses, start=1):
            if self._serves(chosen, use):
                continue
            met = uses[:count]
            names = dict.fromkeys(earlier.name for earlier in met)
            shared = [n for n in names if all(self._serves(n, u) for u in met)]
            if not shared:
                item = carrier.item
                directive = "`.lib`" if card.section is not None else "`.include`"
                raise ModelStagingError(
                    f"{item.field}: {directive} {card.target!r} in "
                    f"'{item.local_path}' line {index + 1} resolves to "
                    f"'{self.by_name[use.name].item.local_path}' "
                    f"when {card.uses[use]}, but an earlier selection staged it as "
                    f"'{self.by_name[chosen].item.local_path}' -- one staged copy of "
                    "the file cannot read both. Name the dependency so it resolves "
                    "the same way from every selected section (an absolute path, or a "
                    "file that exists in only one searched directory), or stage the "
                    "sections in separate requests"
                )
            chosen = shared[0]
        return chosen

    def _serves(self, name: str, use: _Use) -> bool:
        """Whether a corner that read ``use.name`` measures the same circuit
        when the staged directive reads ``name`` instead."""
        if name == use.name:
            return True
        copy, read = self.by_name[name], self.by_name[use.name]
        if not copy.cards and not read.cards and copy.raw_bytes == read.raw_bytes:
            return True
        # The corner's own file and its replacement must both leave the section
        # undefined: a definition in either would decide what the engine reads.
        return not use.inside and not self._defines([name, use.name], use.section)

    def _defines(self, names: list[str], section: str | None) -> bool:
        """Whether any of ``names``, or a file one includes, defines ``section``."""
        pending, seen = list(names), set(names)
        while pending:
            frame = self.by_name[pending.pop()]
            if section in frame.sections:
                return True
            inline = [card for card in frame.cards.values() if card.section is None]
            found = {use.name for card in inline for use in card.uses} - seen
            seen |= found
            pending.extend(found)
        return False

    def _rest(self, libraries: dict[str, str]) -> None:
        """Read what no corner selects, so the whole closure still ships.
        Nothing here can move a corner's resolution: every directive a deck meets
        was resolved in its own corner, and a rewritten line is left alone."""
        self._begin(self.met)
        self.checking = False
        seen: set[str] = set()
        stack: list[_ModelFile] = []
        for frame in [*(self._file(name) for name in libraries.values()), *self.frames]:
            if frame.item.staged_name not in seen:
                seen.add(frame.item.staged_name)
                stack.append(frame)
        stack.reverse()
        while stack:
            frame = stack.pop()
            first = len(self.frames)
            for scope in dict.fromkeys(card.scope for card in frame.cards.values()):
                self._select(frame, scope)
            stack.extend(reversed(self.frames[first:]))

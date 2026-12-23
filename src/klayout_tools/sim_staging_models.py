"""Stage the complete model closure for a request (issues #2668, #10324).

For each corner, ngspice reads all inline includes in a library before
expanding the nested library cards in the selected section. Each file read
adds its directory to that corner's search path. The staged references must
reproduce the dependencies used by each selected circuit.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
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
)
from .sim_staging_read import _FileRead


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
    _read_libraries(stager, lib_names, model_selections(request))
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


@dataclass
class _Card:
    """An original directive, its staged spelling and the scope that uses it."""

    scope: str | None
    target: str
    prefix: str
    suffix: str
    section: str | None = None  # file-bearing .lib card, otherwise .include
    staged: str | None = None
    selected: bool = False


@dataclass
class _ModelFile(_FileRead):
    cards: dict[int, _Card] = field(default_factory=dict)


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
    return frame


def _scopes(frame: _ModelFile) -> list[str | None]:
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
    libraries: dict[str, str],
    selections: list[list[tuple[str, str | None]]],
) -> None:
    """Record the closure's text files in ``stager.read``, corner by corner.

    ``libraries`` maps declared library references to their staged names
    in declaration order and ``selections``
    is :func:`model_selections` for the request.
    """
    frames: list[_ModelFile] = []
    _ModelClosure(stager, frames, stager.inline_dirs).read(libraries, selections)
    for frame in frames:
        staged = frame.staged(stager.capture_bytes)
        stager.read.append((frame.item.depth, len(stager.read), frame.item, staged))


class _ModelClosure:
    """Resolve selected circuits independently, then stage remaining library cards."""

    def __init__(
        self, stager: _Stager, frames: list[_ModelFile], seed: list[str]
    ) -> None:
        self.stager = stager
        self.frames = frames
        self.by_name: dict[str, _ModelFile] = {}
        self.seed = list(seed)
        self.dirs = list(seed)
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
            for ref, section in cards:
                self._select(self._file(libraries[ref]), section)
            self.met |= self.context
            for directory in self.stager.search.dirs:
                if directory not in self.dirs:
                    self.dirs.append(directory)
        self._rest(libraries)

    def _begin(self, done: set[tuple[str, str | None]]) -> None:
        """Start a walk with its own search list: a corner's starts from the
        deck's reads and has nothing expanded yet; the last one starts from
        every directory any corner reached and skips what they met."""
        self.stager.search = IncludeSearchPath()
        self.stager.search.dirs = list(self.dirs if done else self.seed)
        self.context = set(done)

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
        self.stager.search.visit(frame.item.local_path)
        self.selecting = (
            f"'{frame.item.local_path}' is included by the deck"
            if section is None
            else f"section {section!r} of library '{frame.item.local_path}' is selected"
        )
        stack: list[tuple[_ModelFile, list[tuple[_ModelFile, int]]]] = []
        self._push(stack, frame, section)
        while stack:
            carrier, cards = stack[-1]
            if not cards:
                stack.pop()
                continue
            line, index = cards.pop(0)
            library = self._dependency(line, index, selected=True)
            self._push(stack, library, line.cards[index].section)

    def _push(
        self,
        stack: list[tuple[_ModelFile, list[tuple[_ModelFile, int]]]],
        frame: _ModelFile,
        section: str | None,
    ) -> None:
        key = (frame.item.staged_name, section)
        if key not in self.context:
            self.context.add(key)
            stack.append((frame, self._read(frame, section)))

    def _read(
        self, frame: _ModelFile, section: str | None
    ) -> list[tuple[_ModelFile, int]]:
        """Read every inline include depth-first, in textual order. An included
        file inherits its caller's scope. Only library cards in the selected
        scope expand after the inline reads finish."""
        cards: list[tuple[_ModelFile, int]] = []
        active = {frame.item.staged_name}
        stack: list[tuple[_ModelFile, Iterator[tuple[int, _Card]], str | None]] = [
            (frame, iter(frame.cards.items()), None)
        ]
        while stack:
            current, lines, parent_scope = stack[-1]
            found = next(lines, None)
            if found is None:
                stack.pop()
                active.remove(current.item.staged_name)
                continue
            index, card = found
            scope = parent_scope or card.scope
            if card.section is not None:
                if scope == section:
                    cards.append((current, index))
                continue
            # A top-level include can supply the section definition itself.
            child = self._dependency(current, index, selected=scope in (None, section))
            if child.item.staged_name not in active:
                active.add(child.item.staged_name)
                stack.append((child, iter(child.cards.items()), scope))
        return cards

    def _dependency(
        self, carrier: _ModelFile, index: int, *, selected: bool
    ) -> _ModelFile:
        """Walk the file this corner actually reads. An inactive include supplies
        a fallback spelling until a selected circuit needs this directive."""
        card = carrier.cards[index]
        if not self.checking and card.staged is not None:
            return self.by_name[card.staged]
        item = carrier.item
        directive = "`.lib`" if card.section is not None else "`.include`"
        path = self.stager._resolve_model_target(
            card.target, item=item, index=index + 1, directive=directive
        )
        self.stager._require_decodable(item, index + 1, carrier.decodable)
        name = self.stager.stage(
            path,
            mode=_MODE_MODEL,
            field=item.field,
            depth=item.depth + 1,
            where=f"{directive} in '{item.local_path}' line {index + 1}",
        )
        self.stager.search.visit(path)
        if selected and card.selected and card.staged != name:
            assert card.staged is not None
            earlier = self.by_name[card.staged].item.local_path
            raise ModelStagingError(
                f"{item.field}: {directive} {card.target!r} in "
                f"'{item.local_path}' line {index + 1} resolves to '{path}' "
                f"when {self.selecting}, but an earlier selection staged it as "
                f"'{earlier}' -- one staged copy of the file cannot read "
                "both. Name the dependency so it resolves the same way from every "
                "selected section (an absolute path, or a file that exists in only "
                "one searched directory), or stage the sections in separate requests"
            )
        if card.staged is None or selected:
            card.staged = name
            card.selected = selected
            carrier.lines[index] = f'{card.prefix}"{name}"{card.suffix}'
            carrier.changed = True
        return self._file(name)

    def _rest(self, libraries: dict[str, str]) -> None:
        """Read what no corner selects, so the whole closure still ships.
        Nothing here can move a corner's resolution: every directive a deck
        meets was resolved in its own corner, and a line already rewritten
        is left alone."""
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
            for scope in _scopes(frame):
                self._select(frame, scope)
            stack.extend(reversed(self.frames[first:]))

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

from ._provenance import sha256_file, sha256_file_required
from .sim_include_search import IncludeSearchPath
from .sim_netlist_includes import _split_include_target
from .sim_osdi_manifest import stage_manifests, staged_manifest
from .sim_param_file import model_selections, refuse_shadowed_targets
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
    copies: dict[tuple[str, str | None], str] = {}
    manifests: dict[str, tuple[str, str | None] | None] = {}  # by staged OSDI name
    for root in roots:
        mode = _MODE_BINARY if root.kind == "osdi" else _MODE_MODEL
        where = f"declared by {root.field}"
        if root.kind == "osdi":
            # The worker reads the sidecar beside the staged name, so one file
            # reached with different sidecars needs a name for each.
            manifest = staged_manifest(root.path, sha256_file(root.path))
            key = (os.path.realpath(root.path), manifest[0] if manifest else None)
            if key not in copies:
                stager.name_by_key.pop((key[0], mode), None)
                copies[key] = stager.stage(
                    root.path, mode=mode, field=root.field, where=where
                )
                manifests[copies[key]] = manifest
            name = copies[key]
            staged_osdi.append(name)
        else:
            name = stager.stage(root.path, mode=mode, field=root.field, where=where)
            lib_names[root.ref] = name
        root_by_name.setdefault(name, root)
    frames: list[_ModelFile] = []
    selections = model_selections(request)
    param_file = (request.get("models") or {}).get("param_file")
    if param_file and not selections:  # the deck includes it with no `.lib` card
        selections = [[(param_file, None)]]
    _ModelClosure(stager, frames, netlist).read(lib_names, selections)
    for frame in frames:
        staged = frame.staged(stager.capture_bytes)
        stager.read.append((frame.item.depth, len(stager.read), frame.item, staged))
    # _ModelClosure dequeues all text, including dependencies of unused sections.
    for item in stager.drain():
        assert item.mode == _MODE_BINARY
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
    stage_manifests(stager, model_files, assets, manifests)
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


class _ModelClosure:
    """Resolve selected circuits independently, then stage remaining library cards."""

    def __init__(
        self,
        stager: _Stager,
        frames: list[_ModelFile],
        netlist: StagedNetlist,
    ) -> None:
        self.stager = stager
        self.netlist = netlist
        self.frames = frames
        self.by_name: dict[str, _ModelFile] = {}
        self.dirs = list(netlist.search_dirs)
        self.search = IncludeSearchPath(ModelStagingError)
        self.met: set[tuple[str, str | None]] = set()
        self.context: set[tuple[str, str | None]] = set()
        self.unbound: dict[tuple[str, int], _ModelFile] = {}
        self.selecting = ""

    def read(
        self,
        libraries: dict[str, str],
        selections: list[list[tuple[str, str | None]]],
    ) -> None:
        for cards in selections:
            self.search.dirs.clear()
            self.search.last_include = None
            self.context.clear()
            if cards[0][1] is None:
                param = self._file(libraries[cards[0][0]])
                self._select(param, None, param_file=True)
                self.search.drop_empty_param_dirs()
                cards = cards[1:]
            else:
                self._read_netlist()
            for ref, section in cards:
                self._select(self._file(libraries[ref]), section)
            self.met |= self.context
            for directory in self.search.dirs:
                if directory not in self.dirs:
                    self.dirs.append(directory)
        self._bind_reads()
        self._rest(libraries)

    def _bind_reads(self) -> None:
        """Choose one copy per directive after comparing all its reads."""
        for (_, index), frame in self.unbound.items():
            self._bind(frame, index, self._shared_copy(frame, index))
        self.unbound.clear()

    def _read_netlist(self) -> None:
        """The deck includes the netlist after the parameter file and its
        includes, so their directories come first (issue #10637)."""
        self.search.drop_empty_param_dirs()
        refuse_shadowed_targets(self.netlist.targets, self.search.dirs)
        for directory in self.netlist.search_dirs:
            if directory not in self.search.dirs:
                self.search.dirs.append(directory)
        self.search.last_include = next(iter(self.netlist.search_dirs), None)

    def _visit(self, path: str, section: str | None) -> str:
        # A .lib opens its real file, an inline include keeps the spelling it used.
        opened = os.path.realpath(path) if section is not None else path
        self.search.visit(opened)
        return opened

    def _file(self, name: str) -> _ModelFile:
        """Parse a staged file the first time any corner reads it."""
        if name not in self.by_name:
            item = self.stager.dequeue(name)
            assert item is not None  # stage() queued the first read
            self.by_name[name] = _scan_model(self.stager, item, self.frames)
        return self.by_name[name]

    def _select(
        self,
        frame: _ModelFile,
        section: str | None,
        *,
        param_file: bool = False,
    ) -> None:
        """Expand the deck's ``.lib <frame> <section>`` card: the library,
        then each nested card it meets, depth-first. The deck reads its netlist
        between the parameter file's inline includes and its library cards."""
        path = self._visit(frame.item.local_path, section)
        self.selecting = (
            f"'{frame.item.local_path}' is included by the deck"
            if section is None
            else f"section {section!r} of library '{frame.item.local_path}' is selected"
        )
        stack: list[tuple[str, list[tuple[_ModelFile, int]]]] = []
        self._push(stack, frame, path, section)
        if param_file:
            self._read_netlist()
        while stack:
            origin, cards = stack[-1]
            if not cards:
                stack.pop()
                continue
            line, index = cards.pop(0)
            wanted = line.cards[index].section
            # A .lib card from the inline parameter file has no enclosing library.
            self.search.library = None if param_file and len(stack) == 1 else origin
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
                    self.search.finish_include(origin)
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
        if card.staged is not None:
            child = self.by_name[card.staged]
            return child, self._visit(child.item.local_path, card.section)
        item = carrier.item
        directive = "`.lib`" if card.section is not None else "`.include`"
        path = self.stager._resolve_model_target(
            card.target,
            item=item,
            index=index + 1,
            directive=directive,
            search=self.search,
            origin=origin,
            include=card.section is None,
        )
        self.stager._require_decodable(item, index + 1, carrier.decodable)
        name = self.stager.stage(
            path,
            mode=_MODE_MODEL,
            field=item.field,
            depth=item.depth + 1,
            where=f"{directive} in '{item.local_path}' line {index + 1}",
        )
        card.uses.setdefault(_Use(name, section, inside), self.selecting)
        self.unbound[(item.staged_name, index)] = carrier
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
        self.context = self.met.copy()
        # Include directories first visited by the request netlist's libraries.
        self.search.dirs = list(dict.fromkeys([*self.dirs, *self.netlist.library_dirs]))
        self.search.last_include = self.netlist.last_include_dir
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
                self._bind_reads()
            stack.extend(reversed(self.frames[first:]))

"""Resolve include paths in a netlist the way ngspice does, and relocate a
rewritten netlist copy (issue #10229).

:class:`IncludeSearchPath` is ngspice's rule for a relative ``.include``,
shared by the off-host stager (:mod:`klayout_tools.sim_staging`),
:func:`absolutize_closure` and the deck-list closure scan
(:mod:`klayout_tools.sim_decks_closure`), so every run of one request
loads the same files. The rest is the corner's own netlist-body work, the
``$VAR``/``~`` expansion (issue #2926) and the re-pointing a relocated deck copy needs.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace

from ._spice_text import SPICE_WS, spice_lib_section, spice_lib_tokens
from .sim_errors import SimError
from .sim_include_env import (
    engine_env,
    expand_leading_variable,
    unset_include_diagnostic,
)
from .sim_include_search import IncludeSearchPath, UnsearchedLibrary

_PDK_ROOT_VAR = re.compile(r"\$(?:\{PDK_ROOT\}|PDK_ROOT(?![a-zA-Z0-9_]))")

_NETLIST_INCLUDE_RE = re.compile(
    rf"^(?P<lead>\ufeff?\s*\.inc(?:lude)?[{SPICE_WS}]+)"
    rf"""(?P<target>"[^"]*"|'.*?'(?=[\s;$]|$)|[^{SPICE_WS};]+)(?P<tail>.*)$""",
    re.IGNORECASE,
)

_LIB_DIRECTIVE = re.compile(r"^\ufeff?\s*\.lib(?:\s|$)", re.IGNORECASE)


def _split_include_target(match: re.Match[str]) -> tuple[str, str]:
    """Return ``(quote, target)`` for an ``_NETLIST_INCLUDE_RE`` match."""
    raw = match.group("target")
    quote = raw[0] if raw[0] in "\"'" else ""
    return quote, (raw[1:-1] if quote else raw)


def _expand_include_line(
    line: str, number: int, netlist_path: str, pdk_root: str | None
) -> tuple[str | None, dict[str, str] | None]:
    """Expand ``$VAR``/``~`` in one line's ``.include`` target.

    Returns ``(rewritten_line, diagnostic)``: ``rewritten_line`` is ``None``
    when the line is left as written (not an include, nothing to expand, or
    an unset variable -- the latter also yields a diagnostic)."""
    match = _NETLIST_INCLUDE_RE.match(line)
    if match is None:
        return None, None
    quote, target = _split_include_target(match)
    if "$" not in target and not target.startswith("~"):
        return None, None
    # Expand other variables from the environment before inserting the pinned
    # root, which may itself contain a literal dollar sign.
    parts = _PDK_ROOT_VAR.split(target) if pdk_root is not None else [target]
    expanded_parts = [os.path.expandvars(part) for part in parts]
    unresolved = "".join(expanded_parts)
    if "$" in unresolved:
        return None, unset_include_diagnostic(netlist_path, number, target, unresolved)
    expanded = os.path.expanduser((pdk_root or "").join(expanded_parts))
    if not quote and any(ch.isspace() for ch in expanded):
        quote = '"'
    return (
        f"{match.group('lead')}{quote}{expanded}{quote}{match.group('tail')}",
        None,
    )


class IncludeRelocationError(SimError):
    """A rewritten netlist copy cannot keep the original's meaning: a relative
    include resolves to no file in any directory ngspice searches, or a file
    read twice names different files."""


def _quote(path: str, quote: str) -> str:
    """``path`` in ``quote``'s own quoting; an unquoted path is quoted only
    once it needs it."""
    if not quote and any(char.isspace() or char == ";" for char in path):
        quote = '"'
    return f"{quote}{path}{quote}"


def _read(path: str) -> str:
    with open(path, "rb") as handle:
        return handle.read().decode("utf-8", errors="surrogateescape")


@dataclass
class _Reference:
    """One directive naming a file: its line, spelling and resolved file."""

    index: int
    card_index: int
    line: str
    span: tuple[int, int]
    quote: str
    target: str
    hit: str
    written: str  # ``hit`` as ngspice opens it, which decides its search words

    def relocated(self, destinations: dict[str, str]) -> str:
        moved = destinations.get(os.path.realpath(self.hit))
        if moved is None and not self.relative:
            return self.line
        start, end = self.span
        return (
            self.line[:start]
            + _quote(moved or self.written, self.quote)
            + self.line[end:]
        )

    @property
    def spelling(self) -> str:
        return self.line[slice(*self.span)]

    @property
    def relative(self) -> bool:
        return not (self.target.startswith("~") or os.path.isabs(self.target))


@dataclass
class _Source:
    """One file of a closure, as read."""

    path: str
    lines: list[str]
    refs: list[_Reference]
    origin: str  # the path ngspice searches from
    strict: bool  # refuse a card whose file is in doubt
    missed: set[int] = field(default_factory=set)  # `.lib` cards not found once
    edited: bool = False

    def render(self, destinations: dict[str, str]) -> bytes:
        lines = list(self.lines)
        for ref in self.refs:
            lines[ref.index] = ref.relocated(destinations)
        return "\n".join(lines).encode("utf-8", errors="surrogateescape")


@dataclass
class _LibraryReference:
    source: _Source
    index: int
    card_index: int
    span: tuple[int, int]
    selected: str
    section: str | None
    library: str | None = None  # the library this card is expanded from


class _ClosureWalk:
    """Read includes inline, then expand the referenced library sections.

    ``env`` holds the variables the engine expands in a file below the netlist
    (:func:`~klayout_tools.sim_include_env.engine_env`). Without it a target
    there that starts with ``$`` is left unread."""

    def __init__(
        self,
        netlist_path: str,
        *,
        skip: Callable[[str], bool] | None = None,
        read_file: Callable[[str], str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.read_file = read_file or _read
        self.env = env or {}
        self.netlist_path = netlist_path
        self.search = IncludeSearchPath(IncludeRelocationError, skip, netlist_path)
        self.sources: dict[str, _Source] = {}
        self.inline_libraries: dict[str, list[_LibraryReference]] = {}

    def read(
        self, path: str, text: str, *, strict: bool, library: bool = False
    ) -> list[_LibraryReference]:
        """Scan a file and its inline includes with an explicit stack."""
        libs: list[_LibraryReference] = []
        # ngspice opens a library by its real path, an include as written.
        origin = os.path.realpath(path) if library else path
        self.search.library = origin if library else None
        stack = [self._scan(path, origin, text, strict, libs, None, library)]
        while stack:
            child = next(stack[-1], None)
            if child is None:
                stack.pop()
            else:
                ref, content, child_strict, section = child
                stack.append(
                    self._scan(
                        ref.hit, ref.written, content, child_strict, libs, section
                    )
                )
        if not library:
            self.search.finish_include(path)
        return [replace(entry, library=self.search.library) for entry in libs]

    def _scan(
        self,
        path: str,
        origin: str,
        text: str,
        strict: bool,
        libs: list[_LibraryReference],
        section: str | None,
        library: bool = False,
    ) -> Iterator[tuple[_Reference, str, bool, str | None]]:
        self.search.visit(origin, shipped=path not in self.search.left)
        source = _Source(path, text.split("\n"), [], origin, strict)
        key = os.path.realpath(path)
        self.sources[key] = source
        first = len(libs)
        for index, line in enumerate(source.lines):
            include = _NETLIST_INCLUDE_RE.match(line)
            if include is not None:
                child = self._follow(source, index, include, strict=strict)
                if child is not None:
                    ref, content, child_strict = child
                    yield ref, content, child_strict, section
                    self.search.finish_include(ref.written)
                elif source.refs and source.refs[-1].index == index:
                    ref = source.refs[-1]
                    self.search.finish_include(ref.written)
                    included = os.path.realpath(ref.hit)
                    libs.extend(
                        replace(entry, section=section)
                        for entry in self.inline_libraries.get(included, ())
                    )
                continue
            if _LIB_DIRECTIVE.match(line):
                tokens = spice_lib_tokens(source.lines, index)
                if len(tokens) == 2:
                    row, target = tokens[0]
                    libs.append(
                        _LibraryReference(
                            source,
                            row,
                            index,
                            target.span(),
                            spice_lib_section(tokens[1][1].group()),
                            section,
                        )
                    )
                elif library and len(tokens) == 1:
                    section = spice_lib_section(tokens[0][1].group())
            elif library and re.match(r"^\s*\.endl\b", line, re.IGNORECASE):
                section = None

        self.inline_libraries[key] = libs[first:]

    def resolve_libs(self, libs: list[_LibraryReference], *, strict: bool) -> None:
        """Library files read their includes before expanding nested libraries."""
        pending = list(reversed(libs))
        libraries: dict[str, list[_LibraryReference]] = {}
        expanded: set[tuple[str, str]] = set()
        while pending:
            entry = pending.pop()
            self.search.library = entry.library
            ref = self._reference(
                entry.source, entry.index, entry.card_index, entry.span
            )
            if ref is None or not os.path.isfile(ref.hit):
                entry.source.missed.add(entry.card_index)
            if ref is None or entry.card_index in entry.source.missed:
                continue  # ngspice stops at the first miss, so never pin it later
            self.search.record(entry.source.path, entry.card_index + 1)
            entry.source.refs.append(ref)
            if self._leaves(entry.source, ref):
                continue
            key = os.path.realpath(ref.hit)
            section = entry.selected
            if (key, section) in expanded:
                continue
            expanded.add((key, section))
            if key not in libraries:
                try:
                    content = self.read_file(ref.hit)
                except OSError:
                    if strict and ref.relative:
                        raise
                    continue
                libraries[key] = self.read(
                    ref.hit, content, strict=strict, library=True
                )
            pending.extend(
                child for child in reversed(libraries[key]) if child.section == section
            )

    def write_dependencies(self, dest_dir: str, top_name: str) -> dict[str, str]:
        """Write the dependencies whose meaning changes on relocation."""
        top_key = os.path.realpath(self.netlist_path)
        copied = _files_to_copy(self.sources, self.search) - {top_key}
        stem = os.path.splitext(top_name)[0]
        destinations = {top_key: os.path.join(dest_dir, top_name)}
        for number, key in enumerate((k for k in self.sources if k in copied), 1):
            name = f"{stem}.{number}_{os.path.basename(self.sources[key].path)}"
            destinations[key] = os.path.join(dest_dir, name)
        for key in copied:
            with open(destinations[key], "wb") as handle:
                handle.write(self.sources[key].render(destinations))
        return destinations

    def _reference(
        self, source: _Source, index: int, card_index: int, span: tuple[int, int]
    ) -> _Reference | None:
        """The file the directive names, or ``None`` when it is not klt's to
        resolve."""
        line = source.lines[index]
        raw = line[slice(*span)]
        quote = raw[0] if raw[0] in ("'", '"') else ""
        target = raw[1:-1] if quote else raw
        target = self._expand_target(source, target)
        if not target or "$" in target:
            return None
        include = _NETLIST_INCLUDE_RE.match(source.lines[card_index]) is not None
        try:
            with self.search.card(
                source.path,
                card_index + 1,
                include=include,
                strict=source.strict,
            ):
                hit = self.search.resolve(target, source.origin)
        except UnsearchedLibrary:
            return None  # left as written, so the engine reports it
        return _Reference(
            index,
            card_index,
            line,
            span,
            quote,
            target,
            hit,
            self.search.written if include else hit,
        )

    def _leaves(self, source: _Source, ref: _Reference) -> bool:
        return self.search.leaves(source.path, source.origin, ref.hit)

    def _expand_target(self, source: _Source, target: str) -> str:
        if source.path != self.netlist_path:
            return expand_leading_variable(target, self.env)
        return target if _PDK_ROOT_VAR.search(target) else os.path.expandvars(target)

    def _follow(
        self, source: _Source, index: int, match: re.Match[str], *, strict: bool
    ) -> tuple[_Reference, str, bool] | None:
        ref = self._reference(source, index, index, match.span("target"))
        if ref is None:
            return None
        # Never newly refuse a netlist over what an absolute include holds.
        strict = strict and ref.relative
        if not os.path.isfile(ref.hit):
            if strict:
                raise IncludeRelocationError(
                    f"netlist '{source.path}' line {index + 1}: .include target "
                    f"{ref.target!r} does not resolve to a readable file in any "
                    "directory ngspice searches (" + ", ".join(self.search.dirs) + ")"
                )
            return None
        source.refs.append(ref)
        key = os.path.realpath(ref.hit)
        self.search.record(source.path, index + 1, child=key)
        if key in self.sources:
            self.search.reread(key, ref.written, source.path, index + 1, source.strict)
            return None
        self.search.visit(ref.written)
        if self._leaves(source, ref):
            return None
        try:
            text = self.read_file(ref.hit)
        except OSError:
            if strict:
                raise
            return None
        return ref, text, strict


def _moves(source: _Source, ref: _Reference, dirs: list[str] | None) -> bool:
    """Whether ``ref`` could name another file once the netlist has moved: only
    a target found beside its carrier, and in no other searched directory,
    resolves the same from any deck."""
    if not ref.relative:
        return False
    own = os.path.abspath(os.path.join(os.path.dirname(source.origin), ref.target))
    if dirs is None or ref.hit != own:
        return True
    others = (os.path.join(directory, ref.target) for directory in dirs)
    return any(
        os.path.isfile(other) and not os.path.samefile(other, own) for other in others
    )


def _files_to_copy(sources: dict[str, _Source], search: IncludeSearchPath) -> set[str]:
    """Keys of the files that cannot be read where they lie: an edited one, one
    with a reference that :func:`_moves` or a later read displaced, or one that
    includes such a file."""
    dirs = search.relocation_dirs()
    copied = {
        key
        for key, source in sources.items()
        if source.edited
        or key in search.displaced
        or any(_moves(source, ref, dirs) for ref in source.refs)
    }
    while True:
        parents = {
            key
            for key, source in sources.items()
            if key not in copied
            and any(os.path.realpath(ref.hit) in copied for ref in source.refs)
        }
        if not parents:
            return copied
        copied |= parents


def absolutize_closure(
    netlist_path: str,
    top_text: str,
    dest_dir: str,
    *,
    top_name: str,
    strict: bool = True,
    env: Mapping[str, str] | None = None,
) -> str:
    """Relocate the rewritten top deck and any dependencies whose meaning would
    change in the new directory. Walk includes inline and libraries in section
    expansion order. In strict mode, refuse a missing relative include before
    dispatch. Otherwise, let the engine report it.
    """
    top_key = os.path.realpath(netlist_path)
    top_path = os.path.join(dest_dir, top_name)
    walk = _ClosureWalk(netlist_path, env=env)
    libs = walk.read(netlist_path, top_text, strict=strict)
    walk.resolve_libs(libs, strict=strict)
    destinations = walk.write_dependencies(dest_dir, top_name)
    with open(top_path, "wb") as handle:
        handle.write(walk.sources[top_key].render(destinations))
    return top_path


def expand_netlist_includes(
    netlist_path: str, corner_dir: str, pdk_root: str | None = None
) -> tuple[str, list[dict[str, str]]]:
    """Expand ``$VAR``/``~`` in the netlist body's own ``.include``/``.inc``
    targets on the *executing* host (issue #2926).

    ngspice expands only a ``$NAME`` that starts the path, not ``${NAME}`` or
    one further in, so such an include (off-host backends deliberately leave
    ``$PDK_ROOT`` for the executing host) would otherwise fail to load. Uses the
    same ``os.path.expandvars``/``expanduser`` semantics as
    ``sim_staging`` (an unset variable stays as ``$``). Returns
    ``(netlist_path_to_include, diagnostics)``: the original path unchanged
    when no include needs expanding; otherwise a rewritten copy under
    ``corner_dir`` that loads what the original would
    (:func:`absolutize_closure`). A target whose variable is unset is left as
    written and yields a ``missing_include`` diagnostic naming the file, line
    and variable.
    """
    try:
        with open(netlist_path, encoding="utf-8", errors="surrogateescape") as fh:
            text = fh.read()
    except OSError:
        return netlist_path, []
    if "$" not in text and "~" not in text:
        return netlist_path, []
    out: list[str] = []
    diagnostics: list[dict[str, str]] = []
    changed = False
    for number, line in enumerate(text.split("\n"), start=1):
        rewritten_line, diagnostic = _expand_include_line(
            line, number, netlist_path, pdk_root
        )
        if diagnostic is not None:
            diagnostics.append(diagnostic)
        if rewritten_line is None:
            out.append(line)
            continue
        out.append(rewritten_line)
        changed = True
    if not changed:
        return netlist_path, diagnostics
    rewritten = absolutize_closure(
        netlist_path,
        "\n".join(out),
        corner_dir,
        top_name="netlist.expanded.cir",
        strict=False,
        env=engine_env(pdk_root),
    )
    return rewritten, diagnostics

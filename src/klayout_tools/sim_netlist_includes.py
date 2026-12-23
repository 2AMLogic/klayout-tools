"""Resolve include paths in a netlist the way ngspice does, and relocate a
rewritten netlist copy (issue #10229).

:class:`IncludeSearchPath` is ngspice's rule for a relative ``.include``,
shared by the off-host stager (:mod:`klayout_tools.sim_staging`) and by
:func:`absolutize_closure`, so a local, a gated and a staged run of one
request load the same files. The rest of the module is the executing
corner's own netlist-body work: ``$VAR``/``~`` expansion (issue #2926) and
the re-pointing a deck copy written elsewhere needs.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

from ._spice_text import spice_lib_tokens

_PDK_ROOT_VAR = re.compile(r"\$(?:\{PDK_ROOT\}|PDK_ROOT(?![a-zA-Z0-9_]))")

_NETLIST_INCLUDE_RE = re.compile(
    r"^(?P<lead>\s*\.inc(?:lude)?\s+)"
    r"""(?P<target>"[^"]*"|'.*?'(?=[\s;$]|$)|[^\s;]+)(?P<tail>.*)$""",
    re.IGNORECASE,
)

_LIB_DIRECTIVE = re.compile(r"^\s*\.lib(?:\s|$)", re.IGNORECASE)

#: ngspice splits or rewrites a directory spelled with one of these, and stops
#: searching it once it has read the next file (issue #10634).
_SPLIT_DIRECTORY_RE = re.compile(r"[\t\n\r\x16\x1b &',;<>\\{]")


def _split_include_target(match: re.Match[str]) -> tuple[str, str]:
    """Return ``(quote, target)`` for an ``_NETLIST_INCLUDE_RE`` match."""
    raw = match.group("target")
    quote = raw[0] if raw[0] in "\"'" else ""
    return quote, (raw[1:-1] if quote else raw)


class IncludeSearchPath:
    """ngspice's include search, as klt reproduces it (issue #10229).

    Measured on ngspice-46 and ngspice-47 (``inp_read`` and
    ``inp_pathresolve_at``): the engine keeps a ``sourcepath`` list -- the
    directory of every file it has read so far, in first-appearance order,
    the top-level deck's first -- and resolves a relative ``.include``/
    ``.inc``/``.lib`` target by trying the working directory, then each
    list entry in order, loading the first file that exists. A file's
    directory joins the list when the file is read: an included file as its
    directive is met (so the order is the deck's textual, depth-first read
    order, and a directory met through an earlier sibling include is
    searched too), a ``.lib`` file when its section is expanded after the
    deck. The carrying file's own directory is one entry of that list, not
    a priority: the directory read first wins.

    ``klt sim`` starts the engine with its working directory and its
    top-level deck (the generated ``corner.cir``) in a klt-owned directory
    that holds no netlist file, so for a request netlist the list starts at
    the netlist's own directory.
    """

    def __init__(self) -> None:
        self.dirs: list[str] = []
        #: The file each relative target found, by its spelling.
        self.hits: dict[str, str] = {}
        #: Directories spelled as :data:`_SPLIT_DIRECTORY_RE`. ngspice keeps a
        #: ``..`` as written, so ``p,f/../q`` is one of them.
        self.split: set[str] = set()

    def visit(self, path: str) -> None:
        """The file ``path`` is being read: its directory joins the list."""
        directory = os.path.dirname(os.path.abspath(path))
        if _SPLIT_DIRECTORY_RE.search(directory):
            self.split.add(directory)
        if directory not in self.dirs:
            self.dirs.append(directory)

    def resolve(self, target: str, origin: str) -> str:
        """Find the first existing target, defaulting to the carrier for diagnostics."""
        expanded = os.path.expanduser(target)
        if os.path.isabs(expanded):
            return os.path.abspath(expanded)
        for directory in (*self.dirs, os.path.dirname(os.path.abspath(origin))):
            spelled = os.path.join(directory, expanded)
            candidate = os.path.abspath(spelled)
            if os.path.isfile(candidate):
                self.hits[expanded] = candidate
                found = os.path.dirname(candidate)
                if found not in self.dirs and (
                    directory in self.split
                    or _SPLIT_DIRECTORY_RE.search(os.path.dirname(spelled))
                ):
                    self.split.add(found)
                break
        return candidate


def _unset_include_diagnostic(
    netlist_path: str, number: int, target: str, expanded: str
) -> dict[str, str]:
    unset = sorted(set(re.findall(r"\$\{?(\w+)\}?", expanded)))
    return {
        "severity": "error",
        "code": "missing_include",
        "message": (
            f"{netlist_path} line {number}: .include target "
            f"{target!r} names environment variable(s) "
            f"{', '.join(unset) or '?'} that are not set on this "
            "host, so ngspice cannot load it"
        ),
    }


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
        return None, _unset_include_diagnostic(netlist_path, number, target, unresolved)
    expanded = os.path.expanduser((pdk_root or "").join(expanded_parts))
    if not quote and any(ch.isspace() for ch in expanded):
        quote = '"'
    return (
        f"{match.group('lead')}{quote}{expanded}{quote}{match.group('tail')}",
        None,
    )


class IncludeRelocationError(ValueError):
    """A relative ``.include``/``.inc`` in a netlist's closure resolves to no
    file in any directory ngspice searches, so a rewritten copy of the
    netlist cannot keep the original's meaning from another directory."""


def _quote(path: str, quote: str) -> str:
    """``path`` in ``quote``'s own quoting; an unquoted path is quoted only
    once it needs it."""
    if not quote and any(char.isspace() for char in path):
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

    def relocated(self, destinations: dict[str, str]) -> str:
        moved = destinations.get(os.path.realpath(self.hit))
        if moved is None and not self.relative:
            return self.line
        start, end = self.span
        return (
            self.line[:start] + _quote(moved or self.hit, self.quote) + self.line[end:]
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


class _ClosureWalk:
    """Read includes inline, then expand the referenced library sections."""

    def __init__(
        self,
        netlist_path: str,
        *,
        skip: Callable[[str], bool] | None = None,
        read_file: Callable[[str], str] | None = None,
    ) -> None:
        self.skip = skip
        self.read_file = read_file or _read
        self.netlist_path = netlist_path
        self.search = IncludeSearchPath()
        self.sources: dict[str, _Source] = {}
        self.inline_libraries: dict[str, list[_LibraryReference]] = {}

    def read(
        self, path: str, text: str, *, strict: bool, library: bool = False
    ) -> list[_LibraryReference]:
        """Scan a file and its inline includes with an explicit stack."""
        libs: list[_LibraryReference] = []
        stack = [self._scan(path, text, strict, libs, None, library)]
        while stack:
            child = next(stack[-1], None)
            if child is None:
                stack.pop()
            else:
                hit, content, child_strict, section = child
                stack.append(self._scan(hit, content, child_strict, libs, section))
        return libs

    def _scan(
        self,
        path: str,
        text: str,
        strict: bool,
        libs: list[_LibraryReference],
        section: str | None,
        library: bool = False,
    ) -> Iterator[tuple[str, str, bool, str | None]]:
        self.search.visit(path)
        source = _Source(path, text.split("\n"), [])
        key = os.path.realpath(path)
        self.sources[key] = source
        first = len(libs)
        for index, line in enumerate(source.lines):
            include = _NETLIST_INCLUDE_RE.match(line)
            if include is not None:
                child = self._follow(source, index, include, strict=strict)
                if child is not None:
                    hit, content, child_strict = child
                    yield hit, content, child_strict, section
                elif source.refs and source.refs[-1].index == index:
                    included = os.path.realpath(source.refs[-1].hit)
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
                            tokens[1][1].group().lower(),
                            section,
                        )
                    )
                elif library and len(tokens) == 1:
                    section = tokens[0][1].group().lower()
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
            ref = self._reference(
                entry.source, entry.index, entry.card_index, entry.span
            )
            if ref is None or not os.path.isfile(ref.hit):
                continue
            entry.source.refs.append(ref)
            if self.skip and self.skip(ref.hit):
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
        copied = _files_to_copy(self.sources, self.search.dirs) - {top_key}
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
        return _Reference(
            index,
            card_index,
            line,
            span,
            quote,
            target,
            self.search.resolve(target, source.path),
        )

    def _expand_target(self, source: _Source, target: str) -> str:
        if source.path == self.netlist_path and not _PDK_ROOT_VAR.search(target):
            return os.path.expandvars(target)
        return target

    def _follow(
        self, source: _Source, index: int, match: re.Match[str], *, strict: bool
    ) -> tuple[str, str, bool] | None:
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
        if os.path.realpath(ref.hit) in self.sources or (
            self.skip and self.skip(ref.hit)
        ):
            return None
        try:
            text = self.read_file(ref.hit)
        except OSError:
            if strict:
                raise
            return None
        return ref.hit, text, strict


def _moves(source: _Source, ref: _Reference, dirs: list[str]) -> bool:
    """Whether ``ref`` could name another file once the netlist has moved: only
    a target found beside its carrier, and in no other searched directory,
    resolves the same from any deck."""
    if not ref.relative:
        return False
    own = os.path.abspath(os.path.join(os.path.dirname(source.path), ref.target))
    if ref.hit != own:
        return True
    others = (os.path.join(directory, ref.target) for directory in dirs)
    return any(
        os.path.isfile(other) and not os.path.samefile(other, own) for other in others
    )


def _files_to_copy(sources: dict[str, _Source], dirs: list[str]) -> set[str]:
    """Keys of the files that cannot be read where they lie: one with a
    reference that :func:`_moves`, or one that includes such a file."""
    copied = {
        key
        for key, source in sources.items()
        if any(_moves(source, ref, dirs) for ref in source.refs)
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
) -> str:
    """Relocate the rewritten top deck and any dependencies whose meaning would
    change in the new directory. Walk includes inline and libraries in section
    expansion order. In strict mode, refuse a missing relative include before
    dispatch. Otherwise, let the engine report it.
    """
    netlist_path = os.path.abspath(netlist_path)
    top_key = os.path.realpath(netlist_path)
    top_path = os.path.join(dest_dir, top_name)
    walk = _ClosureWalk(netlist_path)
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

    ngspice does not expand environment variables in include paths, so a
    ``$PDK_ROOT/...`` include (which off-host backends deliberately leave
    verbatim for the executing host) would otherwise fail to load. Uses the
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
    )
    return rewritten, diagnostics

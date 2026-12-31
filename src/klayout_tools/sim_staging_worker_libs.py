"""Check library dependencies against the flat upload the batch worker reads.

The original staging order and rewrites identify jobs already submitted. Read
the staged lines to check reuse without changing that identity or opening
submitter-side files a second time (#10632).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Sequence
from functools import cache

from ._spice_text import SPICE_WS, spice_lib_section, spice_lib_tokens
from .sim_netlist_includes import _NETLIST_INCLUDE_RE, _split_include_target

# Ngspice matches directive prefixes, including .library and .incl.
_LIBRARY = re.compile(rf"^\ufeff?\s*\.lib[^{SPICE_WS}]*", re.IGNORECASE)
_INCLUDE = re.compile(rf"^\ufeff?\s*\.inc[^{SPICE_WS}]*", re.IGNORECASE)
_END = re.compile(r"^\ufeff?\s*\.endl", re.IGNORECASE)
_Call = tuple[str, str | None]
_LEADING_DOTS = re.compile(r"^(?:\./+)+")
_INIT_COMMAND = re.compile(r"""(?:[^;'"]|'[^']*'|"[^"]*")+""")
_INIT_ASSIGNMENT = re.compile(
    r"""([^\s=]+)(?:\s*=\s*("[^"]*"|'[^']*'|\([^)]*\)|[^\s,]+))?"""
)
_SET_COMMAND = re.compile(r"\s*(set|unset)\s+(.+)", re.IGNORECASE)
_INLINE_LIB_MODE = re.compile(r"^[^(,]*(?:ps|lt)", re.IGNORECASE)


class _IncompleteScan(Exception):
    """The staged bytes do not establish the file's dependencies."""


def _include_target(
    line: str, directive: re.Match[str], *, strict: bool = False
) -> str:
    match = _NETLIST_INCLUDE_RE.match(".include" + line[directive.end() :])
    if match is None:
        raise _IncompleteScan(f"cannot parse include {line.strip()!r}")
    quote, target = _split_include_target(match)
    if strict and quote and not match.group("target").endswith(quote):
        raise _IncompleteScan("unterminated include filename")
    return target


def _staged_name(target: str) -> str:
    # Strip only leading current-directory components. The upload is flat;
    # other directory components could resolve through worker-side symlinks.
    return _LEADING_DOTS.sub("", target)


def _inline_lines(
    top: str,
    files: dict[str, list[str]],
    sizes: dict[str, int],
    limit: int,
    *,
    inline_libraries: bool,
    keyed_includes: Collection[str],
) -> Iterator[str]:
    """Ngspice inlines includes *before* joining a library's continuations.
    A card may start inside an included file and end in its parent, or vice versa.
    """
    visiting: set[str] = set()

    def read(name: str) -> Iterator[str]:
        nonlocal limit
        visiting.add(name)
        for line in files[name]:
            match = _INCLUDE.match(line)
            if match is None and inline_libraries:
                match = _LIBRARY.match(line)
            if match is None:
                yield line
                continue
            target = _include_target(line, match)
            child = _staged_name(target)
            if child not in files and target in keyed_includes:
                # Existing closure nonces already guard these includes. Keep
                # scanning to detect any additional library dependencies.
                yield line
                continue
            limit -= sizes.get(child, 0)
            if child not in files or child in visiting or limit < 0:
                raise _IncompleteScan(f"cannot expand include {target!r}")
            yield from read(child)
        visiting.remove(name)

    yield from read(top)


def _join_backslash_lines(lines: Iterator[str]) -> Iterator[str]:
    """In a library, a trailing pair of backslashes joins the next line."""
    parts: list[str] = []
    for raw in lines:
        line = raw.rstrip(SPICE_WS)
        if not line:
            continue
        if not parts and line.lstrip(SPICE_WS).startswith(("*", "$")):
            yield line
            continue
        if line.endswith("\\\\"):
            parts.append(line[:-2])
        elif parts:
            yield " ".join((*parts, line))
            parts.clear()
        else:
            yield line
    if parts:
        raise _IncompleteScan("unterminated library continuation")


def _library_calls(
    lines: list[str], *, library: bool, strict: bool = False
) -> dict[str | None, list[_Call]]:
    """Index file calls after inline expansion, using ngspice's first definition
    for a strict provenance observation or the union for staged reuse checks."""
    scope: str | None = None
    calls: dict[str | None, list[_Call]] = {None: []}
    current = calls[None]
    for index, line in enumerate(lines):
        if _LIBRARY.match(line):
            args = spice_lib_tokens(lines, index, library=library)
            if not args or (strict and len(args) > 2):
                raise _IncompleteScan(f"cannot parse library {line.strip()!r}")
            target = args[0][1].group()
            if library and len(args) == 1:
                # A one-argument card can occur in a disabled conditional
                # inside the selected section. Only .endl closes that section.
                if scope is None:
                    scope = spice_lib_section(target)
                    # ngspice selects the first definition. The staged reuse
                    # check conservatively inspects calls in later ones too.
                    current = (
                        [] if strict and scope in calls else calls.setdefault(scope, [])
                    )
            else:
                section = (
                    spice_lib_section(args[1][1].group()) if len(args) > 1 else None
                )
                if target.startswith(("'", '"')):
                    target = target[1:-1]
                current.append((target, section))
        elif _END.match(line):
            scope = None
            current = calls[None]
    if strict and scope is not None:
        raise _IncompleteScan(f"unterminated section {scope!r}")
    return calls


def first_line_has_indented_star(entries: Sequence[str]) -> bool:
    """Whether a preceding line could change how ngspice reads the first one."""
    return bool(entries and re.match(r"[ \t\r]+\*", entries[0]))


def init_lines(ngspice_init: Sequence[str]) -> Iterator[str]:
    """The lines of a .spiceinit that ngspice executes.

    Ngspice 47 strips indentation before recognizing comments and the
    ``*#`` command prefix on every physical line after the first. On the
    first it passes an indented ``*#set`` to the interpreter literally.
    """
    lines = (line for entry in ngspice_init for line in entry.split("\n"))
    for index, line in enumerate(lines):
        if index:
            line = line.lstrip(" \t\r")
        line = line.removeprefix("*#")
        if not line.startswith("*"):
            yield line


def init_commands(ngspice_init: Sequence[str]) -> Iterator[str]:
    """The ``;``-separated commands of the :func:`init_lines`."""
    for line in init_lines(ngspice_init):
        yield from _INIT_COMMAND.findall(line)


def init_ngbehavior(ngspice_init: Sequence[str]) -> str:
    """The ``ngbehavior`` the direct .spiceinit settings leave, ``""`` if unset.

    Reads ``set``/``unset`` in the order ngspice executes them; it evaluates
    no control construct or variable.
    """
    mode = ""
    for text in init_commands(ngspice_init):
        command = _SET_COMMAND.match(text)
        if command is None:
            continue
        verb, args = command.groups()
        names = ("ngbehavior", "*") if verb.lower() == "unset" else ("ngbehavior",)
        # ngspice takes the first assignment to a variable on one set command.
        for name, value in _INIT_ASSIGNMENT.findall(args):
            if name.lower() in names:
                mode = "" if verb.lower() == "unset" else value
                break
    return mode


def _inline_library_mode(ngspice_init: Sequence[str]) -> bool:
    """Whether those settings make ngspice read ``.lib`` as an inline include."""
    return _INLINE_LIB_MODE.match(init_ngbehavior(ngspice_init)) is not None


def unverified_libraries(
    top: str,
    files: dict[str, list[str]],
    include_limit: int,
    *,
    ngspice_init: Sequence[str] = (),
    keyed_includes: Collection[str] = (),
) -> tuple[str, ...]:
    """Name unshipped dependencies or a library whose selection is unverifiable.

    Only the optional proof for reuse is bounded. Repeated includes can
    expand a small staged graph exponentially. The original stage (including
    the top deck) has already succeeded and can be submitted or collected.
    """
    # PSpice and LTspice compatibility read .lib as an inline include,
    # even if the card supplies an argument where a section would normally go.
    modes = {_inline_library_mode(ngspice_init)}
    if first_line_has_indented_star(ngspice_init):
        # Staging sees the request. A worker may prepend its thread pin,
        # which moves the first requested line past ngspice's exception.
        modes.add(_inline_library_mode(("", *ngspice_init)))
    unverified: dict[str, None] = {}
    for inline in sorted(modes):
        unverified.update(
            _unverified_in_mode(top, files, include_limit, inline, keyed_includes)
        )
    return tuple(unverified)


def _unverified_in_mode(
    top: str,
    files: dict[str, list[str]],
    include_limit: int,
    inline_libraries: bool,
    keyed_includes: Collection[str],
) -> dict[str, None]:
    sizes = {name: sum(map(len, lines)) for name, lines in files.items()}

    @cache
    def calls(name: str, library: bool) -> dict[str | None, list[_Call]]:
        lines = _inline_lines(
            name,
            files,
            sizes,
            include_limit,
            inline_libraries=inline_libraries,
            keyed_includes=keyed_includes,
        )
        return _library_calls(
            list(_join_backslash_lines(lines) if library else lines), library=library
        )

    pending: list[tuple[str, str | None]] = [(top, None)]
    visited: set[tuple[str, str | None]] = set()
    unverified: dict[str, None] = {}
    while pending:
        call = pending.pop()
        if call in visited:
            continue
        visited.add(call)
        target, section = call
        name = _staged_name(target)
        if name not in files:
            unverified[target] = None
            continue
        try:
            sections = calls(name, section is not None)
        except _IncompleteScan as exc:
            unverified[f"{name} ({exc})"] = None
            continue
        if section not in sections:
            unverified[f"{name} (cannot verify section {section!r})"] = None
            continue
        pending.extend(reversed(sections[section]))
    return unverified
